# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which GAIA processes are using GAIA's Lemonade, and when to free its memory.

Every GAIA process that uses the local server leases it here: the Agent UI
backend (Electron app and ``npx @amd-gaia/agent-ui``), the TUI, each ``gaia``
command, and any process whose ``LemonadeClient`` is aimed at it, under any
``GAIA_HOME``. A lease names the processes it lives as long as and is renewed
every 30 seconds. It ends when they all exit, when the client releases it, or
when it goes :data:`LEASE_TTL` without a renewal.

The policy, in four rules:

1. **An app closes, the models go.** When an app (``kind="app"``: Agent UI or
   TUI) leaves and no other GAIA client remains, every model is unloaded from
   GAIA's server. The server keeps running, so the next launch skips the
   server start but reloads the model. The server can't unload a model that is
   still loading, so then the server is stopped too, unless another program is
   waiting for that load. A CLI command (``kind="cli"``) keeps the
   models resident while it runs but never unloads on its own exit, so a run of
   ``gaia llm`` calls does not reload the model every time.
2. **Nobody here, the server goes.** Once no lease has been held *and* the
   server has served no request for ``lemonade_idle_timeout_minutes``
   (``gaia config``; 0 turns it off), the idle sidecar agents and GAIA's
   server are stopped outright. The
   next client starts it again, and a client that finds it stopped mid-request
   restarts it and sends the request once more.

3. **Hidden and unused, the models go.** An app tells the daemon when its
   window is hidden (in the tray or minimised). Once every connected client is
   such an app and the server has served no request for
   ``hidden_idle_unload_minutes`` (``gaia config``; 15 by default, 0 turns it
   off), every model is unloaded: a GAIA left in the tray gives its memory
   back. The server and the agents keep running, and the next request loads
   the model again. An app whose window is showing, a terminal app and a
   running command each keep the models.

4. **Done with a voice or picture, that model goes.** A speech, transcription,
   image or sound model unused for :data:`MEDIA_IDLE_SECONDS` is unloaded even
   while an app is open: together they can hold over 10 GB, and each loads again
   on its next request. The chat model and the embedder are left alone.

Leases are not the only evidence of use. A process too old to lease still sends
its requests to this server, so every rule also reads the server's own
``/health``: a model marked busy, or a ``last_use`` that moved since the last
look, is traffic. No unload or stop happens while a request is in flight, and
each re-reads the server as its last step, so a request that lands mid-decision
wins.

A sidecar agent the daemon runs is not a client of its own: it serves the apps
and commands above, so the lease its own process takes is noted but held by
nobody. A turn relayed to it is: while one is open, neither rule acts. When the
last app leaves, the idle sidecars are stopped along with the models, and the
next turn starts them again. Neither rule ever touches a server
``LEMONADE_BASE_URL`` names -- that is the user's -- because both act only
through :class:`~gaia.daemon.lemonade.EmbeddedLemonadeOwner`.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Collection, Dict, List, Optional, Tuple

from gaia.logger import get_logger

if TYPE_CHECKING:
    from gaia.daemon.lemonade import LemonadeActivity, LoadedModel

logger = get_logger(__name__)

#: How often dead clients are noticed and the idle timeout is checked.
SWEEP_INTERVAL = 5.0

#: How long daemon shutdown waits for the sweep thread to finish.
STOP_JOIN_TIMEOUT = 1.0

#: How often rule 4 reads the server, and how long it lets a model sit unused.
MEDIA_CHECK_INTERVAL = 30.0
MEDIA_IDLE_SECONDS = 5 * 60.0

#: Lemonade's model types that do one job and are then done with.
MEDIA_KINDS = frozenset({"tts", "transcription", "image", "audio-generation", "video"})

CLIENT_KINDS = ("app", "cli")

#: A lease not renewed for this long is dropped. Clients renew every 30 s.
LEASE_TTL = 120.0

#: An unload put off because the server was serving someone else waits for
#: this long a quiet spell, so it does not land between that caller's requests.
UNLOAD_QUIET_SECONDS = 60.0

#: What :func:`secrets.token_urlsafe` produces, and nothing a log could abuse.
_CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")

#: ``(pid, create_time)`` -- a pid alone is reused by the OS.
ProcessIdentity = Tuple[int, float]


def process_identity(pid: int) -> Optional[ProcessIdentity]:
    """*pid* with its start time, or None when no such process runs."""
    import psutil

    try:
        return pid, psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        return None


def ancestor_pids(pid: int) -> List[int]:
    """The pids of *pid*'s parent, its parent's parent, and so on.

    ``psutil`` only names a parent started before the child, so a recycled
    Windows parent pid is never mistaken for the real one. A walk cut short
    keeps the ancestors found so far and is logged: a lease it misses holds
    the models as if a user held it.
    """
    import psutil

    found: List[int] = []
    try:
        proc = psutil.Process(pid).parent()
        while proc is not None:
            found.append(proc.pid)
            proc = proc.parent()
    except psutil.NoSuchProcess:
        pass
    except psutil.Error as e:
        logger.warning(
            "lemonade clients: could not read the parents of pid %d past %s: %s. "
            "If it runs inside a sidecar agent, its lease keeps the models "
            "loaded until it exits.",
            pid,
            found or "itself",
            e,
        )
    return found


def idle_timeout_seconds() -> Optional[float]:
    """The configured idle timeout, or None when it is turned off.

    Raises:
        GaiaConfigError: ``~/.gaia/config.json`` is unreadable or holds a
            value that is not a whole number of minutes.
    """
    from gaia.config import GaiaConfig

    minutes = GaiaConfig.load().lemonade_idle_timeout_minutes
    return minutes * 60.0 if minutes > 0 else None


def hidden_idle_unload_seconds() -> Optional[float]:
    """How long unused models stay loaded under hidden apps, or None for ever.

    Raises:
        GaiaConfigError: ``~/.gaia/config.json`` is unreadable or holds a
            value that is not a whole number of minutes.
    """
    from gaia.config import GaiaConfig

    minutes = GaiaConfig.load().hidden_idle_unload_minutes
    return minutes * 60.0 if minutes > 0 else None


@dataclass
class _Client:
    client_id: str
    kind: str
    name: str
    processes: List[ProcessIdentity]
    renewed_at: float = 0.0
    # Runs inside a sidecar agent, so it holds nothing open on its own.
    agent: bool = False
    # The app reported its window in the tray or minimised, and since when.
    hidden: bool = False
    hidden_since: Optional[float] = None

    def to_dict(self) -> dict:
        return {
            "client_id": self.client_id,
            "kind": self.kind,
            "name": self.name,
            "pids": [pid for pid, _ in self.processes],
            "agent": self.agent,
            "hidden": self.hidden,
        }


class ClientRejected(ValueError):
    """A registration names no usable process. The message says which."""


class LemonadeClients:
    """The GAIA clients of the daemon's Lemonade, and the two rules above.

    Args:
        owner: The :class:`~gaia.daemon.lemonade.EmbeddedLemonadeOwner` whose
            server this frees.
        busy: True while something outside this registry needs the server,
            e.g. a turn relayed to a sidecar agent.
        agent_pids: The pids of the sidecar agents the daemon runs. A lease
            taken from one of them, or a process under one, is the agent's.
        stop_agents: Stops the sidecar agents nobody is using. Called when the
            last app leaves, just before the models are unloaded.
        ancestors: Returns a process's ancestor pids.
        activity: Reads what the server is doing
            (:meth:`~gaia.daemon.lemonade.EmbeddedLemonadeOwner.activity`);
            None when it is not running. Defaults to the owner's.
        timeout: Returns the idle timeout in seconds, or None when it is off.
        hidden_idle: Returns how long unused models stay loaded while every
            app is hidden, in seconds, or None when they stay loaded.
        identity: Returns a process's identity, or None when it is gone.
        clock: Monotonic seconds.
    """

    def __init__(
        self,
        owner,
        *,
        busy: Callable[[], bool] = lambda: False,
        agent_pids: Callable[[], Collection[int]] = frozenset,
        stop_agents: Callable[[], None] = lambda: None,
        ancestors: Callable[[int], List[int]] = ancestor_pids,
        activity: Optional[Callable[[], Optional["LemonadeActivity"]]] = None,
        timeout: Callable[[], Optional[float]] = idle_timeout_seconds,
        hidden_idle: Callable[[], Optional[float]] = hidden_idle_unload_seconds,
        identity: Callable[[int], Optional[ProcessIdentity]] = process_identity,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._owner = owner
        self._busy = busy
        self._agent_pids = agent_pids
        self._stop_agents = stop_agents
        self._ancestors = ancestors
        self._activity = activity or owner.activity
        self._timeout = timeout
        self._hidden_idle = hidden_idle
        self._identity = identity
        self._clock = clock
        self._lock = threading.Lock()
        self._departing = threading.Lock()
        self._clients: Dict[str, _Client] = {}
        # Bumped by every registration; a decision to unload or stop is only
        # carried out if no client arrived since it was made.
        self._generation = 0
        # An app left while another client was still here; unload once the
        # last one goes.
        self._unload_pending = False
        # That unload was put off because the server was serving someone.
        self._unload_deferred = False
        # The generation that should check for an unfinished load after app close.
        self._load_left_behind: Optional[int] = None
        # The server's activity marker at the last look, and when it was last
        # seen working.
        self._marker: Optional[tuple] = None
        self._active_at: Optional[float] = None
        self._looked = False
        self._last_sweep = clock()
        self._empty_since: Optional[float] = clock()
        # Zero until the first app registers. Only another app supersedes
        # a check for a load left behind by the last one.
        self._last_app_generation = 0
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._timeout_error: Optional[str] = None
        # The models were unloaded for idleness and nothing has used the
        # server since.
        self._idle_unloaded = False
        # Rule 4: each media model's last use, and when that was first seen.
        self._media_seen: Dict[str, Tuple[str, float]] = {}
        self._media_checked: Optional[float] = None

    # -- registration ------------------------------------------------------

    def register(
        self,
        kind: str,
        pids: List[int],
        name: str = "",
        client_id: Optional[str] = None,
        hidden: Optional[bool] = None,
    ) -> dict:
        """Add a client that lives as long as every one of *pids*.

        Args:
            client_id: Re-register under this id. Clients repeat their
                registration periodically, so one registered with a daemon
                that has since restarted is known to the new one too.
            hidden: The app's window is in the tray or minimised. None, from
                a client that does not say, leaves what is known unchanged.

        Returns:
            ``client_id``, how many ``clients`` hold the server open (a sidecar
            agent's own lease is not one), and whether this call ``added`` the
            client (False when it was already registered).

        Raises:
            ClientRejected: *kind* or *client_id* is malformed, or a pid is not
                running.
        """
        if client_id is not None and not _CLIENT_ID.fullmatch(client_id):
            raise ClientRejected(f"Malformed client id {client_id!r}.")
        with self._lock:
            if client_id in self._clients:
                self._clients[client_id].renewed_at = self._clock()
                self._set_hidden(self._clients[client_id], hidden)
                return {
                    "client_id": client_id,
                    "clients": len(self._users()),
                    "added": False,
                }
        if kind not in CLIENT_KINDS:
            raise ClientRejected(
                f"Unknown client kind {kind!r}; expected one of {', '.join(CLIENT_KINDS)}."
            )
        if not pids:
            raise ClientRejected("A client must name at least one process id.")
        processes = []
        for pid in pids:
            ident = self._identity(int(pid))
            if ident is None:
                raise ClientRejected(
                    f"Process {pid} is not running, so it cannot hold GAIA's "
                    "Lemonade Server open."
                )
            processes.append(ident)
        client = _Client(
            client_id=client_id or secrets.token_urlsafe(12),
            kind=kind,
            name=name or kind,
            processes=processes,
            renewed_at=self._clock(),
            # Decided once: a sidecar's pid is known from its spawn, before it can lease.
            agent=self._in_agent([pid for pid, _ in processes]),
        )
        with self._lock:
            self._set_hidden(client, hidden)
            self._clients[client.client_id] = client
            if not client.agent:
                self._generation += 1
                self._empty_since = None
                if kind == "app":
                    self._last_app_generation = self._generation
                    self._load_left_behind = None
                elif self._load_left_behind is not None:
                    # A command vetoes the current stop, but unlike an app
                    # it won't trigger a fresh unload when it leaves.
                    self._load_left_behind = self._generation
            count = len(self._users())
        logger.info(
            "lemonade clients: %s registered (%s%s, pids %s); %d connected",
            client.name,
            kind,
            ", inside a sidecar agent" if client.agent else "",
            [p for p, _ in processes],
            count,
        )
        return {"client_id": client.client_id, "clients": count, "added": True}

    def release(self, client_id: str, *, wait: bool = True) -> dict:
        """Remove a client; unload the models if it was the last app.

        With ``wait=False`` the release is answered at once and the agents are
        stopped and the models unloaded on a background thread, so a quitting
        app isn't kept waiting on an agent's stop.

        Raises:
            KeyError: No such client (already released, or swept as dead).
        """
        with self._lock:
            client = self._clients.pop(client_id)
            if client.kind == "app" and not client.agent:
                self._unload_pending = True
            remaining = len(self._users())
        logger.info("lemonade clients: %s released", client.name)
        if wait:
            return self._after_departure()
        threading.Thread(
            target=self._after_departure_logged,
            name="lemonade-clients-release",
            daemon=True,
        ).start()
        return {"clients": remaining, "unloaded": False, "unloading": True}

    def _after_departure_logged(self) -> None:
        try:
            self._after_departure()
        except Exception:  # pylint: disable=broad-except
            # Nobody waits on this thread, so the log is where it shows.
            logger.exception("lemonade clients: freeing memory after a release failed")

    def sweep(self) -> None:
        """Drop clients whose processes exited or whose lease lapsed, then
        apply the rules."""
        now = self._clock()
        with self._lock:
            if now - self._last_sweep > LEASE_TTL / 2:
                # This daemon was not running (the machine slept): no client
                # could renew, so none has lapsed.
                for client in self._clients.values():
                    client.renewed_at = now
            self._last_sweep = now
            exited = [
                c
                for c in self._clients.values()
                if any(self._identity(pid) != (pid, t) for pid, t in c.processes)
            ]
            lapsed = [
                c
                for c in self._clients.values()
                if c not in exited and now - c.renewed_at > LEASE_TTL
            ]
            for client in exited + lapsed:
                del self._clients[client.client_id]
                if client.kind == "app" and not client.agent:
                    self._unload_pending = True
        for client in exited:
            logger.info(
                "lemonade clients: %s exited without releasing; dropped",
                client.name,
            )
        for client in lapsed:
            logger.info(
                "lemonade clients: %s stopped renewing its lease; dropped",
                client.name,
            )
        self._after_departure()
        self._recheck_load_left_behind()
        self._check_media_idle()
        self._check_idle()
        self._check_hidden_idle()

    def snapshot(self) -> dict:
        """The connected clients and the idle clock, for status routes."""
        with self._lock:
            clients = [c.to_dict() for c in self._clients.values()]
            empty_since = self._empty_since
            active_at = self._active_at
            app_seen = self._last_app_generation != 0
        now = self._clock()
        idle = None if empty_since is None else now - empty_since
        return {
            "clients": clients,
            "idle_seconds": idle,
            "app_seen": app_seen,
            "seconds_since_request": None if active_at is None else now - active_at,
            "idle_timeout_error": self._timeout_error,
        }

    def unused_seconds(self, limit: Optional[float] = None) -> Optional[float]:
        """Seconds with no client and no request, or None while a client is
        connected. A program that never leased still shows up as requests.

        Once the answer would reach *limit*, the server is read again first: a
        request that landed since the last sweep counts.
        """
        unused = self._unused()
        if unused is None or limit is None or unused < limit:
            return unused
        self._observe()
        # The lifetime watch can reach its limit between sweeps or while an
        # unload is deferred. A caller waiting on a load is absent from /health.
        with self._lock:
            checking = self._unload_pending or self._load_left_behind is not None
            generation = self._generation
        if checking:
            self._load_in_use(generation)
        return self._unused()

    def _unused(self) -> Optional[float]:
        with self._lock:
            if self._empty_since is None:
                return None
            return self._clock() - max(
                self._empty_since, self._active_at or self._empty_since
            )

    # -- the two rules -----------------------------------------------------

    def _users(self) -> List[_Client]:
        """The clients holding the server open. Call with the lock held."""
        return [c for c in self._clients.values() if not c.agent]

    def _set_hidden(self, client: _Client, hidden: Optional[bool]) -> None:
        """Record what *client* says of its window. Call with the lock held."""
        if hidden is None or hidden == client.hidden:
            return
        client.hidden = hidden
        client.hidden_since = self._clock() if hidden else None
        logger.info(
            "lemonade clients: %s window %s",
            client.name,
            "hidden" if hidden else "showing",
        )

    def _hidden_since(self) -> Optional[float]:
        """When the last app went out of sight, or None while any client is in
        use: a showing window, a terminal app or a command. Lock held."""
        users = self._users()
        if not users or not all(c.kind == "app" and c.hidden for c in users):
            return None
        return max(c.hidden_since or 0.0 for c in users)

    def _in_agent(self, pids: List[int]) -> bool:
        """Every one of *pids* is a sidecar agent or runs under one.

        A one-file frozen sidecar is a bootloader whose child does the work, so
        the pid that leases is the child of the one the daemon started.
        """
        agents = set(self._agent_pids())
        if not agents:
            return False
        return all(
            pid in agents or agents.intersection(self._ancestors(pid)) for pid in pids
        )

    def _stop_idle_agents(self, generation: int) -> None:
        """Stop the sidecar agents, unless someone arrived or a turn opened."""
        from gaia.daemon.sidecars.errors import SidecarError

        if not self._unchanged_since(generation) or self._busy():
            return
        try:
            self._stop_agents()
        except SidecarError as e:
            logger.error(
                "lemonade clients: last GAIA app closed, but a sidecar agent "
                "could not be stopped: %s",
                e,
            )

    def _observe(self) -> Optional["LemonadeActivity"]:
        """Read the server's activity, noting when it was last seen working."""
        seen = self._activity()
        now = self._clock()
        with self._lock:
            # The first look is a baseline; the idle clock already covers
            # everything before it.
            moved = self._looked and seen is not None and seen.marker != self._marker
            if seen is not None and (seen.busy or moved):
                self._active_at = now
                self._idle_unloaded = False
            self._marker = None if seen is None else seen.marker
            self._looked = True
        return seen

    def _still_quiet(self, marker: tuple) -> bool:
        """Nothing in flight, and no request since the server read *marker*."""
        seen = self._observe()
        return seen is None or (not seen.busy and seen.marker == marker)

    def _after_departure(self) -> dict:
        # A release answered early and the sweep can both get here.
        with self._departing:
            return self._depart()

    def _depart(self) -> dict:
        from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

        with self._lock:
            remaining = len(self._users())
            if remaining == 0 and self._empty_since is None:
                self._empty_since = self._clock()
            owed = remaining == 0 and self._unload_pending and not self._busy()
            deferred = self._unload_deferred
            generation = self._generation
        result = {"clients": remaining, "unloaded": False}
        if not owed:
            return result
        seen = self._observe()
        if seen is not None and seen.busy:
            with self._lock:
                if not self._unload_deferred:
                    logger.info(
                        "lemonade clients: last GAIA app closed, but Lemonade is "
                        "%s; unloading once it has been quiet for %gs",
                        seen.detail or "busy",
                        UNLOAD_QUIET_SECONDS,
                    )
                self._unload_deferred = True
            return result
        if deferred:
            with self._lock:
                quiet_for = self._clock() - (self._active_at or 0.0)
            if quiet_for < UNLOAD_QUIET_SECONDS:
                return result
        # First, so an agent left running cannot load a model straight back.
        self._stop_idle_agents(generation)
        vetoed = traffic = False

        def _still_wanted() -> bool:
            nonlocal vetoed, traffic
            if self._unchanged_since(generation):
                traffic = seen is not None and not self._still_quiet(seen.marker)
            # A command may arrive during the last health check itself.
            vetoed = traffic or self._busy() or not self._unchanged_since(generation)
            return not vetoed

        try:
            result["unloaded"] = self._owner.unload_models(still_wanted=_still_wanted)
        except EmbeddedLemonadeError as e:
            logger.error("lemonade clients: could not unload models: %s", e)
            result["unload_error"] = str(e)
            vetoed = False
        if result["unloaded"]:
            logger.info(
                "lemonade clients: last GAIA app closed; unloaded every model "
                "from GAIA's Lemonade Server"
            )
            self._stop_unfinished_load(generation)
        # Departures are serialized. Keep a vetoed unload for the next one,
        # but never retry an absent or failed server or undo a newer app close.
        with self._lock:
            if self._last_app_generation <= generation:
                self._unload_pending = vetoed
                self._unload_deferred = vetoed and traffic
        return result

    def _load_in_use(self, generation: int) -> bool:
        """A waiting program or open turn keeps the server and its daemon."""
        waiting = self._owner.awaited() or self._busy()
        with self._lock:
            # Either probe may have taken long enough for the app to reopen.
            if self._generation != generation or self._users():
                return True
            if waiting:
                self._active_at = self._clock()
                self._idle_unloaded = False
            return waiting

    def _stop_unfinished_load(self, generation: int) -> None:
        """Stop the server if a model was still loading when the last app closed.

        Not while a program waits for that load: a headless run holds no lease.
        The sweep asks again, as the closing app may still be hanging up.
        """
        from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

        try:
            if self._owner.still_loading():
                with self._lock:
                    # A command can arrive during the unload or backend probe.
                    if self._last_app_generation > generation:
                        return
                    self._load_left_behind = self._generation
                    if self._generation != generation:
                        return
                if self._load_in_use(generation):
                    return
                if not self._owner.stop(
                    reason="a model was still loading when the last GAIA app closed",
                    still_wanted=lambda: not self._load_in_use(generation),
                ):
                    return  # A late arrival can still leave before the next sweep.
        except EmbeddedLemonadeError as e:
            logger.error("lemonade clients: could not stop an unfinished load: %s", e)
        with self._lock:
            if self._load_left_behind == generation:
                self._load_left_behind = None

    def _recheck_load_left_behind(self) -> None:
        """Ask again about a load some program was waiting for."""
        with self._lock:
            generation = self._load_left_behind
            if generation is None or self._users():
                return
        seen = self._observe()
        if seen is not None and seen.models:
            # Loaded, for a program that may be between two requests: unload
            # once it has been quiet, like any model still in use at closing.
            with self._lock:
                if self._load_left_behind == generation:
                    self._load_left_behind = None
                    self._unload_pending = self._unload_deferred = True
                    self._active_at = self._clock()
            return
        self._stop_unfinished_load(generation)

    def _check_idle(self) -> None:
        from gaia.config import GaiaConfigError
        from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

        now = self._clock()
        with self._lock:
            if self._users():
                return
            if self._busy():
                self._empty_since = now
                return
        seen = self._observe()
        if seen is None:
            # Not running, or not GAIA's to stop: nothing to time out.
            return
        with self._lock:
            empty_since = self._empty_since
            active_at = self._active_at
            generation = self._generation
        try:
            timeout = self._timeout()
        except GaiaConfigError as e:
            if self._timeout_error != str(e):
                logger.error(
                    "lemonade clients: idle timeout is off until the config is "
                    "fixed: %s",
                    e,
                )
            self._timeout_error = str(e)
            return
        self._timeout_error = None
        if timeout is None or empty_since is None:
            return
        idle_since = max(empty_since, active_at or empty_since)
        if now - idle_since < timeout:
            return
        with self._lock:
            # Restart the clock either way, so a failed stop is not retried
            # every sweep.
            self._empty_since = now
        # An agent a command started would otherwise outlive the server; first,
        # so it can't load a model back.
        self._stop_idle_agents(generation)
        try:
            stopped = self._owner.stop(
                reason=(
                    "no GAIA client connected and no request served for "
                    f"{timeout / 60:g} minutes"
                ),
                still_wanted=lambda: self._unchanged_since(generation)
                and self._still_quiet(seen.marker),
            )
        except EmbeddedLemonadeError as e:
            logger.error("lemonade clients: idle stop failed: %s", e)
            return
        if stopped:
            logger.info("lemonade clients: idle timeout stopped GAIA's Lemonade")

    def _check_hidden_idle(self) -> None:
        """Rule 3: unload models nobody is using while every app is hidden."""
        from gaia.config import GaiaConfigError
        from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

        with self._lock:
            hidden_since = self._hidden_since()
        if hidden_since is None:
            return
        try:
            limit = self._hidden_idle()
        except GaiaConfigError:
            # _check_idle reports a broken config; this rule stays off with it.
            return
        if limit is None or self._busy():
            return
        seen = self._observe()
        if seen is None or seen.busy:
            return
        with self._lock:
            idle_since = max(self._active_at or 0.0, hidden_since)
            if self._idle_unloaded or self._clock() - idle_since < limit:
                return

        def _still_wanted() -> bool:
            # A window shown, a client arriving or a request mid-decision wins.
            with self._lock:
                if self._hidden_since() is None:
                    return False
            return not self._busy() and self._still_quiet(seen.marker)

        try:
            unloaded = self._owner.unload_models(still_wanted=_still_wanted)
        except EmbeddedLemonadeError as e:
            logger.error("lemonade clients: could not unload idle models: %s", e)
            return
        if unloaded:
            # The unload itself changes what the server reports; take that as
            # the new baseline so it is not read as someone using the server.
            self._observe()
            with self._lock:
                self._idle_unloaded = True
            logger.info(
                "lemonade clients: every GAIA app hidden and no request for %g "
                "minutes; unloaded every model from GAIA's Lemonade Server (the "
                "next request loads it again)",
                limit / 60,
            )

    def _check_media_idle(self) -> None:
        """Rule 4: unload speech, image and sound models nobody is using."""
        from gaia.llm.lemonade_embedded import EmbeddedLemonadeError

        now = self._clock()
        checked = self._media_checked
        if checked is not None and now - checked < MEDIA_CHECK_INTERVAL:
            return
        self._media_checked = now
        seen = self._observe()
        media = [m for m in seen.models if m.kind in MEDIA_KINDS] if seen else []
        last = self._media_seen
        self._media_seen = {}
        for model in media:
            use, since = last.get(model.name, ("", now))
            if model.busy or model.last_use != use:
                since = now
            self._media_seen[model.name] = (model.last_use, since)
            if model.pinned or now - since < MEDIA_IDLE_SECONDS:
                continue
            try:
                unloaded = self._owner.unload_model(
                    model.name, still_wanted=lambda m=model: self._still_loaded(m)
                )
            except EmbeddedLemonadeError as e:
                logger.error("lemonade clients: could not unload idle model: %s", e)
                # Wait a whole spell again rather than fail on every check.
                self._media_seen[model.name] = (model.last_use, now)
                continue
            if unloaded:
                del self._media_seen[model.name]
                self._forget_unloaded(model)
                logger.info(
                    "lemonade clients: unloaded %s, unused for %g minutes (its next "
                    "request loads it again)",
                    model.name,
                    (now - since) / 60,
                )

    def _still_loaded(self, model: "LoadedModel") -> bool:
        """*model* is as it was: loaded, not busy and not used since."""
        seen = self._observe()
        return seen is not None and model in seen.models

    def _forget_unloaded(self, model: "LoadedModel") -> None:
        """Take the server without *model* as the baseline, so that unloading it
        is not read as someone using the server."""
        after = self._activity()
        if after is None or after.busy:
            return
        with self._lock:
            if self._marker is None:
                return
            expected = {u for u in self._marker[1] if u[0] != model.name}
            if set(after.marker[1]) == expected:
                self._marker = after.marker

    def _unchanged_since(self, generation: int) -> bool:
        """No client registered since *generation*, and none is connected."""
        with self._lock:
            return self._generation == generation and not self._users()

    # -- background sweep --------------------------------------------------

    def start(self, interval: float = SWEEP_INTERVAL) -> None:
        """Sweep every *interval* seconds on a daemon thread until :meth:`stop`."""
        if self._thread is not None:
            return

        def _run() -> None:
            while not self._stop_event.wait(interval):
                try:
                    self.sweep()
                except Exception:  # pylint: disable=broad-except
                    # Keep sweeping: a dead sweeper would hold models forever.
                    logger.exception("lemonade clients: sweep failed")

        self._thread = threading.Thread(
            target=_run, name="lemonade-clients", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the sweep thread. Safe when it never started.

        Does not wait out a sweep mid-unload: shutdown stops the server anyway,
        and `gaia daemon stop`'s wait has no room for it.
        """
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=STOP_JOIN_TIMEOUT)
            self._thread = None
