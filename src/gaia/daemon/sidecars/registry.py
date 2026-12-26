# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``SidecarRegistry`` — one :class:`AgentSidecarManager` per agent_id, plus the
policy the daemon enforces around it (#2142 D-4): atomic get-or-create, the
live-sidecar cap, the resolved-mode conflict check, and stop with a post-kill
liveness verification (D-4b).
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Optional

from gaia.daemon.instance import pid_alive
from gaia.daemon.sidecars import platform as plat
from gaia.daemon.sidecars.errors import (
    CapacityError,
    DevSrcDirResolutionError,
    ModeConflictError,
    ProgramBusyError,
    ProgramConflictError,
    SidecarError,
    SidecarInhibitedError,
    SidecarNotRunningError,
    StopFailedError,
)
from gaia.daemon.sidecars.manager import AgentSidecarManager
from gaia.daemon.sidecars.spec import (
    AgentSidecarSpec,
    dev_mode_applies,
    repo_root_from_agent_binary_lock_path,
    repo_root_from_agent_dev_src_dir,
    spec_for,
)
from gaia.logger import get_logger

logger = get_logger(__name__)

# Hard cap on concurrently-running sidecars. No eviction on overflow — the
# idle reaper is V2-15's; an in-flight long-running clock inside a sidecar
# must never be silently killed to make room.
MAX_LIVE_SIDECARS = 3

# Test-only hold on sidecar spawn (#2539): the daemon's normal resilience is
# to spawn-or-attach a stopped agent on the next `ensure`, which is exactly
# what makes "agent not running" un-testable — the first probe after
# `stop-agent` silently heals it. Setting this env var to a comma-separated
# list of agent ids (or "*" for all) makes `ensure()` refuse to spawn those
# ids instead, so the stopped state holds still long enough for the
# preflight gate's messaging to be exercised. Unset in every normal
# install/run — nothing in the non-test code paths ever sets it.
INHIBIT_SIDECAR_ENV_VAR = "GAIA_TEST_INHIBIT_SIDECAR"


def _inhibited_sidecar_ids() -> "set[str]":
    raw = os.environ.get(INHIBIT_SIDECAR_ENV_VAR, "")
    return {part.strip() for part in raw.split(",") if part.strip()}


def _raise_if_inhibited(agent_id: str) -> None:
    inhibited = _inhibited_sidecar_ids()
    if not inhibited:
        return
    if "*" in inhibited or agent_id in inhibited:
        raise SidecarInhibitedError(
            f"agent '{agent_id}' is held down by {INHIBIT_SIDECAR_ENV_VAR} "
            f"(test-only hook, current value {os.environ.get(INHIBIT_SIDECAR_ENV_VAR)!r}). "
            f"Unset {INHIBIT_SIDECAR_ENV_VAR} (or remove '{agent_id}' from it) and "
            "re-ensure to let it start."
        )


# Long enough to wait out an agent's stop; an install or start is not waited out.
OPEN_TURN_TIMEOUT = 10.0


class SidecarRegistry:
    def __init__(
        self,
        specs: "dict[str, AgentSidecarSpec]",
        max_live: int = MAX_LIVE_SIDECARS,
        *,
        on_spawn: Optional[Callable[[str, AgentSidecarManager], None]] = None,
        on_stop: Optional[Callable[[str, Optional[int]], None]] = None,
        on_started: Optional[Callable[[str, AgentSidecarManager], None]] = None,
        custody_auth=None,
        custody_base_url: Optional[str] = None,
        keychain_auth=None,
    ):
        self._specs = dict(specs)
        self.max_live = max_live
        self._on_spawn = on_spawn
        self._on_stop = on_stop
        # Fires AFTER a fresh start() succeeds (sidecar healthy + version-gated),
        # NOT on attach to an already-running sidecar. The daemon wires this to
        # the OAuth forward-out on-spawn push (#2154) — forwarding must happen
        # once the sidecar's intake route can answer, i.e. post-health, unlike
        # ``on_spawn`` which fires at Popen for the crash-reap ledger.
        self._on_started = on_started
        # Delegated-custody wiring (#2153). When both are set, the registry mints
        # a per-agent custody secret at manager construction (the mint point) and
        # hands the manager the /host/v1 URL + secret to inject on spawn. The
        # binding is revoked when the sidecar stops/reaps so a rotated-out secret
        # stops resolving. Left None → sidecars run without delegated custody
        # (they fall back to their own embedded provider).
        self._custody_auth = custody_auth
        self._custody_base_url = custody_base_url
        self._keychain_auth = keychain_auth
        # agent_id -> (manager, per-agent lock). The registry lock guards this
        # map (atomic get-or-create); the per-agent lock serializes the slow
        # is_running-check + start() so N concurrent first ensures spawn ONE
        # process without blocking ensures of OTHER agents.
        self._managers: "dict[str, tuple]" = {}
        self._lock = threading.Lock()
        # Agents that reserved a live slot but have not finished start() yet.
        # Counted by the cap check so two DIFFERENT agents racing past it
        # cannot overshoot max_live (the reservation closes the TOCTOU).
        self._starting: "set[str]" = set()
        # Injection seam for tests: constructs the manager for a spec.
        self._manager_factory = AgentSidecarManager
        # Turns the daemon is relaying to an agent right now; the daemon wires
        # in its relay's count, so a terminal's answer is seen before a switch.
        self.relayed_turns: Callable[[str], int] = lambda _agent_id: 0

    def _spec(self, agent_id: str) -> AgentSidecarSpec:
        return spec_for(self._specs, agent_id)

    def _resolve_mode(self, spec: AgentSidecarSpec, mode: Optional[str]) -> str:
        return mode or os.environ.get(spec.mode_env_var) or "user"

    def _running_ids(self) -> "list[str]":
        return [aid for aid, (m, _) in self._managers.items() if m.is_running]

    def _new_manager(self, agent_id: str, spec: AgentSidecarSpec, mode):
        manager = self._manager_factory(
            spec, mode=mode, expected_api_version=spec.expected_api_major
        )
        # Ledger hooks ride the manager's own lifecycle callbacks so the spawn
        # is recorded the moment Popen returns — NOT after the (up-to-30s)
        # health wait, during which a kill-9'd daemon would otherwise leave an
        # unreapable orphan with no ledger entry.
        if self._on_spawn is not None:
            manager.on_process_spawned = (
                lambda pid, port, argv, _m=manager: self._on_spawn(agent_id, _m)
            )

        # A single reaped hook fires both the ledger removal and the custody
        # revoke so a crashed/killed sidecar's secret stops resolving the moment
        # its process is confirmed gone. It names the reaped pid so an earlier
        # spawn that outlived its shutdown keeps its ledger entry.
        def _on_reaped(_aid=agent_id, _m=manager) -> None:
            if self._on_stop is not None:
                self._on_stop(_aid, _m.pid)
            self._revoke_custody(_aid)

        manager.on_process_reaped = _on_reaped
        # Mint the custody secret at construction (the mint point) and hand the
        # manager the wiring it injects on spawn (#2153). Binding it here — not
        # per-request — is what makes the daemon resolve the caller's identity
        # from the secret rather than trusting a request-supplied agent id.
        if self._custody_auth is not None and self._custody_base_url:
            manager.custody_url = self._custody_base_url
            manager.custody_secret = self._custody_auth.mint(agent_id)
            if self._keychain_auth is not None and spec.daemon_owns_keychain:
                manager.mint_keychain_secret = lambda: self._keychain_auth.mint(
                    agent_id
                )
        return manager

    def _revoke_custody(self, agent_id: str) -> None:
        """Drop *agent_id*'s custody secret binding (idempotent)."""
        if self._custody_auth is not None:
            self._custody_auth.revoke(agent_id)
        if self._keychain_auth is not None:
            self._keychain_auth.revoke(agent_id)

    def ensure(
        self,
        agent_id: str,
        mode: Optional[str] = None,
        dev_src_dir: Optional[str] = None,
        binary_lock_sha256: Optional[str] = None,
        binary_lock_path: Optional[str] = None,
        program: Optional[str] = None,
        replace_program: bool = False,
    ) -> dict:
        """Spawn-or-attach *agent_id*'s sidecar; return its fields + token.

        *program* (the GAIA agent only, ``gaiapy`` or ``gaiacpp``) is the
        program the caller talks to. With *replace_program* the agent is
        started on it, restarting one running on the other, and pinned to it
        (``fetch.pin_flagship``), so a stop, a crash or a daemon restart
        brings it back on that program. Without it, an agent running on, or
        set to start on, another program is a ``ProgramConflictError`` and
        nothing changes: a client never talks to a program it doesn't expect.

        *dev_src_dir* is the caller's own belief about which checkout it is
        asking for (issue #2588) — it is COMPARED against ``spec.dev_src_dir``,
        never executed. The daemon always spawns from its own configured
        source; a caller in a different checkout gets a loud refusal instead
        of silently being served the daemon's checkout (or, in the attach
        case, whatever checkout is already running).

        *binary_lock_sha256* is the user-mode mirror (issue #2596): the digest
        of the caller's own ``binaries.lock.json``, compared against the
        daemon's lock. *binary_lock_path* only names the caller's file in the
        refusal; the daemon never reads it. A checked ensure echoes the
        daemon's digest as ``binary_lock_sha256``.
        """
        spec = self._spec(agent_id)
        program = check_program(agent_id, program)
        with self._lock:
            holder = self._managers.get(agent_id)
            if holder is None:
                holder = (
                    self._new_manager(agent_id, spec, mode),
                    threading.Lock(),
                )
                self._managers[agent_id] = holder
        manager, agent_lock = holder
        with agent_lock:
            self._check_dev_src_dir(agent_id, spec, mode, dev_src_dir)
            lock_digest = self._check_binary_lock(
                agent_id, spec, mode, manager, binary_lock_sha256, binary_lock_path
            )
            if manager.is_running and manager.uses_ignored_lemonade:
                # GAIA's own was chosen over the LEMONADE_BASE_URL it got.
                logger.info(
                    "daemon: restarting agent '%s' on GAIA's own Lemonade", agent_id
                )
                self._stop_locked(agent_id, manager)
            running = getattr(manager, "program", None)
            if not manager.is_running:
                running = None
            pinned = _pinned_program(agent_id)
            if program and not replace_program:
                _check_expected_program(program, running, pinned)
            if program and running and running != program:
                _check_idle(manager, running, program, self.relayed_turns(agent_id))
                logger.info(
                    "daemon: restarting agent '%s' on %s (was %s)",
                    agent_id,
                    program,
                    running,
                )
                self._stop_locked(agent_id, manager)
            if program and replace_program:
                from gaia.daemon.sidecars import fetch

                fetch.pin_flagship(program)
                pinned = None
            if manager.is_running:
                # Attaching without an explicit mode is not a mode request —
                # only an explicit, differing mode conflicts (compared against
                # the mode CAPTURED at spawn, never the live env). gaiacpp has
                # no dev variant, so no mode conflicts with it.
                if (
                    mode is not None
                    and not getattr(manager, "mode_agnostic", False)
                    and mode != manager.resolved_mode
                ):
                    raise ModeConflictError(
                        f"agent '{agent_id}' is already running in "
                        f"'{manager.resolved_mode}' mode but '{mode}' was "
                        f"requested. Stop it first (`gaia daemon stop-agent "
                        f"{agent_id}`), then re-ensure in the new mode."
                    )
                return self._ensured(agent_id, manager, lock_digest)
            _raise_if_inhibited(agent_id)
            with self._lock:
                # Cap counts running AND starting: the reservation closes the
                # window where two different agents both pass at max_live-1.
                active = set(self._running_ids()) | self._starting
                if len(active) >= self.max_live:
                    raise CapacityError(
                        f"sidecar capacity reached (max {self.max_live}); "
                        f"running: {', '.join(sorted(active))}. Stop one "
                        "(`gaia daemon stop-agent <id>`) before starting another."
                    )
                self._starting.add(agent_id)
            try:
                requested = self._resolve_mode(spec, mode)
                if mode is not None and self._manager_mode(manager) != requested:
                    # A stopped manager built for another mode: replace it so
                    # the explicit request wins (fresh token, fresh state).
                    manager = self._new_manager(agent_id, spec, mode)
                    with self._lock:
                        self._managers[agent_id] = (manager, agent_lock)
                manager.requested_program = program if replace_program else pinned
                manager.start()
                self._fire_started(agent_id, manager)
                return self._ensured(agent_id, manager, lock_digest)
            finally:
                with self._lock:
                    self._starting.discard(agent_id)

    def _fire_started(self, agent_id: str, manager) -> None:
        """Run the post-start hook (OAuth forward-out push, #2154).

        Best-effort by design: the sidecar is already healthy, so a forwarding
        hiccup must not fail an otherwise-good spawn. It is NOT silent — an
        unexpected failure is logged loudly with context, and the sidecar's own
        credential resolver raises a loud, actionable error at mailbox-use time
        if no token ever arrived. The forwarder handles its own per-provider
        grant/mint errors internally; this guard only catches the unexpected.
        """
        if self._on_started is None:
            return
        try:
            self._on_started(agent_id, manager)
        except Exception:  # noqa: BLE001 - never fail a healthy spawn on a hook
            logger.warning(
                "registry: post-start hook for '%s' raised; the sidecar is "
                "healthy but credential forward-out may be incomplete — it will "
                "surface loudly at mailbox-use time",
                agent_id,
                exc_info=True,
            )

    @staticmethod
    def _manager_mode(manager) -> str:
        return manager.mode

    def _check_dev_src_dir(
        self,
        agent_id: str,
        spec: AgentSidecarSpec,
        mode: Optional[str],
        dev_src_dir: Optional[str],
    ) -> None:
        """Refuse BEFORE the attach/spawn branch if *dev_src_dir* names a
        different checkout than the daemon can actually serve (issue #2588).

        Runs ahead of every path into ``ensure()`` — attach, fresh spawn, and
        stopped-manager reuse alike — because all three previously let a
        caller's mismatched checkout through silently. The daemon NEVER
        executes *dev_src_dir*; this is a comparison, nothing else.

        No "stop the sidecar first" alternative is offered here (unlike the
        mode-conflict message below): stopping a sidecar does not change
        ``spec.dev_src_dir`` — a checkout mismatch is neither fixed nor
        helped by it, only by restarting the daemon itself (which stops the
        sidecar anyway).
        """
        if dev_src_dir is None or spec.dev_src_dir is None:
            return
        if self._resolve_mode(spec, mode) != "dev" or not dev_mode_applies(agent_id):
            return
        caller_path = Path(dev_src_dir)
        if not caller_path.is_absolute():
            raise DevSrcDirResolutionError(
                f"dev_src_dir must be an absolute path; got '{dev_src_dir}'."
            )
        caller_resolved = caller_path.expanduser().resolve()
        daemon_resolved = Path(spec.dev_src_dir).expanduser().resolve()
        if caller_resolved == daemon_resolved:
            return
        # The remedy names a REPO ROOT (what a Python environment is rooted
        # at, and what the daemon's own parents[4] anchor depends on) — never
        # the agent source dir above, restarting from which changes nothing.
        caller_repo_root = repo_root_from_agent_dev_src_dir(caller_resolved, agent_id)
        raise ModeConflictError(
            f"agent '{agent_id}' dev mode would be served from {daemon_resolved} "
            f"(the daemon's own checkout), not the caller's checkout at "
            f"{caller_resolved}. The daemon never runs code from a path a "
            "caller sends it — restart the daemon from a Python "
            f"environment/editable install rooted at {caller_repo_root}."
        )

    def _check_binary_lock(
        self,
        agent_id: str,
        spec: AgentSidecarSpec,
        mode: Optional[str],
        manager,
        caller_sha256: Optional[str],
        caller_path: Optional[str],
    ) -> Optional[str]:
        """Refuse a user-mode ensure whose caller pins a different binary than
        the daemon's own ``binaries.lock.json`` (issue #2596).

        Returns the daemon's lock digest when the check ran and matched, else
        ``None``. Only digests are compared; *caller_path* is message text.
        Like the dev-mode check, an attach compares against the lock on disk
        now, not the pin the running sidecar was spawned from.
        """
        if caller_sha256 is None or self._resolve_mode(spec, mode) != "user":
            return None
        daemon_lock = Path(manager.lock_path or plat.default_lock_path(agent_id))
        try:
            daemon_sha256 = hashlib.sha256(daemon_lock.read_bytes()).hexdigest()
        except FileNotFoundError:
            daemon_sha256 = None
        if daemon_sha256 is not None and daemon_sha256 == caller_sha256.lower():
            return daemon_sha256
        if caller_path is not None:
            caller_root = repo_root_from_agent_binary_lock_path(
                Path(caller_path), agent_id
            )
            caller_desc = caller_path
            remedy = (
                "restart the daemon from a Python environment/editable install "
                f"rooted at {caller_root}"
            )
        else:
            caller_desc = "your checkout's binaries.lock.json"
            remedy = "restart the daemon from your checkout's Python environment"
        daemon_desc = (
            f"pins a different binary in {daemon_lock}"
            if daemon_sha256 is not None
            else f"has no binaries.lock.json (looked for {daemon_lock})"
        )
        raise ModeConflictError(
            f"agent '{agent_id}' user mode would not run the binary pinned in "
            f"{caller_desc}: the daemon {daemon_desc}, and it never reads a "
            f"lock file a caller sends it. To run your pin, {remedy}. To run "
            "the daemon's pin instead, start the agent from the daemon's "
            "checkout."
        )

    def _ensured(self, agent_id: str, manager, lock_digest: Optional[str]) -> dict:
        entry = self._entry(agent_id, manager, include_token=True)
        if lock_digest is not None:
            entry["binary_lock_sha256"] = lock_digest
        return entry

    def connection(self, agent_id: str) -> "tuple[str, str]":
        """``(base_url, bearer token)`` for *agent_id*'s RUNNING sidecar.

        The relay's single server-side token source (#2150): the sidecar bearer
        never has to travel through a client to reach proxied calls. Raises
        :class:`UnknownAgentError` (unregistered id),
        :class:`SidecarNotRunningError` (registered but not running) or
        :class:`SidecarUnresponsiveError` (alive but no longer serving) so the
        HTTP layer can map them to distinct loud 404/503 responses.

        The responsiveness probe runs here because this is the one place every
        relayed request passes through, and a process-alive check cannot tell a
        serving sidecar from a wedged one.
        """
        self._spec(agent_id)
        with self._lock:
            holder = self._managers.get(agent_id)
        manager = holder[0] if holder is not None else None
        if manager is None or not manager.is_running or not manager.base_url:
            raise SidecarNotRunningError(
                f"agent '{agent_id}' has no running sidecar to relay to. "
                f"Start it first (`gaia daemon start-agent {agent_id}` or "
                f"POST /daemon/v1/agents/{agent_id}/ensure), then retry."
            )
        manager.check_responsive()
        return manager.base_url, manager.auth_token

    def restart_if_crashed(self, agent_id: str) -> bool:
        """Start *agent_id*'s sidecar again if its process died on its own.

        Returns ``False`` for one that was never started or was stopped on
        purpose; those are the caller's to start. Start failures raise as from
        :meth:`ensure`.
        """
        self._spec(agent_id)
        with self._lock:
            holder = self._managers.get(agent_id)
        if holder is None or not holder[0].exited_unexpectedly:
            return False
        logger.warning(
            "daemon: agent '%s' sidecar pid %s exited unexpectedly; starting it "
            "again",
            agent_id,
            holder[0].pid,
        )
        self.ensure(agent_id)
        return True

    def authenticate_callback(self, credential: str) -> Optional[str]:
        """Return the agent_id of the RUNNING sidecar whose launch token equals
        *credential*, or ``None`` if no live sidecar owns it.

        The daemon's callback plane (``/host/v1/*``) authenticates a sidecar by
        the per-session launch token the manager minted for it (#1706) — the
        same token the relay swaps in server-side. Compared in constant time so
        a token guess cannot be timed. A stopped sidecar's token never matches
        (its slot claim is gone), so a reaped agent cannot keep leasing.
        """
        import secrets

        if not credential:
            return None
        with self._lock:
            holders = list(self._managers.items())
        for agent_id, (manager, _) in holders:
            if not manager.is_running:
                continue
            token = manager.auth_token
            if token and secrets.compare_digest(credential, token):
                return agent_id
        return None

    def running_connections(self) -> "list[tuple[str, str, str]]":
        """``(agent_id, base_url, bearer)`` for every RUNNING sidecar that has a
        base_url — the enumeration the re-forward timer (#2388) iterates so it
        never has to reach into the registry's private manager map."""
        with self._lock:
            holders = list(self._managers.items())
        return [
            (agent_id, manager.base_url, manager.auth_token)
            for agent_id, (manager, _) in holders
            if manager.is_running and manager.base_url
        ]

    def list_agents(self) -> "list[dict]":
        """One entry per registered spec, running or not. NEVER includes tokens."""
        with self._lock:
            managers = dict(self._managers)
        entries = []
        for agent_id in sorted(self._specs):
            holder = managers.get(agent_id)
            manager = holder[0] if holder is not None else None
            if manager is not None and manager.is_running:
                entries.append(self._entry(agent_id, manager, include_token=False))
            else:
                entries.append(
                    {
                        "agent_id": agent_id,
                        "state": "stopped",
                        "mode": None,
                        "pid": None,
                        "port": None,
                        "base_url": None,
                        "api_version": None,
                        "agent_version": None,
                        "started_at": None,
                        "program": None,
                        # No manager is running, so nothing IS being served in
                        # dev mode -- unconditionally None (see _entry() for
                        # the running case), never the spec's default (issue
                        # #2588 AC-3: one field must not carry two meanings).
                        "dev_src_dir": None,
                    }
                )
        return entries

    def stop(self, agent_id: str, switch_to: Optional[str] = None) -> dict:
        """Tree-kill *agent_id*'s sidecar and VERIFY the pid is gone (D-4b).

        The manager's ``shutdown()`` never raises — every kill error is
        swallowed there. This post-kill liveness check is what turns a silent
        survivor into a loud failure the caller can act on.

        *switch_to* (the GAIA agent only) makes this a switch to that program:
        the agent is pinned to it, left running when it already runs it, and
        never stopped while a relayed turn or one its ``/health`` counts is
        open (``ProgramBusyError``). An agent that doesn't count its turns is
        stopped once nothing is relayed: the caller vouches for its own.
        """
        self._spec(agent_id)
        switch_to = check_program(agent_id, switch_to)
        with self._lock:
            holder = self._managers.get(agent_id)
        if holder is None:
            _pin_switch(switch_to)
            return {"agent_id": agent_id, "state": "stopped"}
        manager, agent_lock = holder
        if not switch_to and not manager.is_running and not manager.exited_unexpectedly:
            return {"agent_id": agent_id, "state": "stopped"}
        with agent_lock:
            running = getattr(manager, "program", None) if manager.is_running else None
            if switch_to and manager.is_running and running != switch_to:
                _check_switchable(
                    manager,
                    running or "another program",
                    switch_to,
                    self.relayed_turns(agent_id),
                )
            _pin_switch(switch_to)
            if switch_to and running == switch_to:
                return {"agent_id": agent_id, "state": "running"}
            if not manager.is_running and not manager.exited_unexpectedly:
                return {"agent_id": agent_id, "state": "stopped"}
            if not manager.is_running and manager.exited_unexpectedly:
                # Reaps the crashed one, so restart_if_crashed leaves it stopped.
                manager.shutdown()
            self._stop_locked(agent_id, manager)
        return {"agent_id": agent_id, "state": "stopped"}

    def _stop_locked(self, agent_id: str, manager) -> None:
        """Kill + verify, with *agent_id*'s per-agent lock already held."""
        if not manager.is_running:
            return
        pid = manager.pid
        manager.shutdown()
        # pid_alive, not pid_exists: a killed sidecar the OS has not reaped yet is
        # a zombie, and pid_exists calls that alive — a 500 for a process that is
        # already gone.
        if pid is not None and pid_alive(pid):
            raise StopFailedError(
                f"agent '{agent_id}' sidecar pid {pid} survived the "
                "tree-kill and is still alive. Inspect the process and "
                "kill it manually before retrying."
            )
        if manager.is_running:
            raise StopFailedError(
                f"agent '{agent_id}' sidecar pid {pid} exited but a child in "
                f"its process group {pid} survived the tree-kill. Kill that "
                "process group manually before retrying."
            )

    @contextmanager
    def hold_for_mutation(self, agent_id: str):
        """Stop the sidecar and keep it stopped for the body of the ``with``.

        Install/uninstall rewrite the very directory the sidecar runs from, so
        stopping it once at t=0 is not enough: an ``ensure`` arriving mid-download
        would respawn the process and the installer would then replace a live
        binary (silently on POSIX, as a locked-file error on Windows). Holding
        the per-agent lock makes ``ensure``/``stop`` of THIS agent wait until the
        mutation finishes — other agents are unaffected.

        Raises:
            UnknownAgentError: no spec for *agent_id*.
            StopFailedError: the pid survived the tree-kill — the caller MUST
                abort rather than mutate a live process's directory.
        """
        spec = self._spec(agent_id)
        _, agent_lock = self._holder(agent_id, spec)
        with agent_lock:
            # Re-read under the lock. ``ensure(mode=...)`` REPLACES the manager
            # for a stopped agent, so the one captured a moment ago can be a
            # stale object whose is_running is False while the manager that
            # replaced it is live — stopping the stale one would leave a running
            # sidecar and let the caller mutate its directory anyway.
            manager, _ = self._holder(agent_id, spec)
            self._stop_locked(agent_id, manager)
            yield

    def _holder(self, agent_id: str, spec: AgentSidecarSpec) -> tuple:
        """The ``(manager, lock)`` pair for *agent_id*, creating it if needed.

        The lock object is stable for an agent id's lifetime (``ensure`` reuses
        it when it swaps the manager), which is what makes re-reading the
        manager under that lock safe.
        """
        with self._lock:
            holder = self._managers.get(agent_id)
            if holder is None:
                holder = (self._new_manager(agent_id, spec, None), threading.Lock())
                self._managers[agent_id] = holder
            return holder

    def process_ids(self) -> "set[int]":
        """The pid the daemon started for each running sidecar."""
        with self._lock:
            managers = [manager for manager, _ in self._managers.values()]
        return {m.pid for m in managers if m.is_running and m.pid is not None}

    def open_turn(
        self,
        agent_id: str,
        opened: Callable[[], None],
        timeout: float = OPEN_TURN_TIMEOUT,
    ) -> None:
        """Call *opened* under *agent_id*'s lock.

        Paired with :meth:`stop_idle`'s *busy*: a turn counted here is either
        seen by a stop that follows, or arrives after that stop has finished.

        Raises:
            SidecarNotRunningError: The lock stayed held for *timeout* seconds:
                the agent is being started, stopped or installed.
        """
        self._spec(agent_id)
        with self._lock:
            holder = self._managers.get(agent_id)
        if holder is None:
            opened()
            return
        if not holder[1].acquire(timeout=timeout):
            raise SidecarNotRunningError(
                f"agent '{agent_id}' is being started, stopped or installed "
                "right now. Send the request again in a moment."
            )
        try:
            opened()
        finally:
            holder[1].release()

    def stop_idle(self, busy: Callable[[], bool] = lambda: False) -> "list[str]":
        """Stop every running sidecar that is not being started, stopped or
        installed right now; return the ids stopped.

        Never waits on an agent's lock: whoever holds it wants that agent.
        Stops nothing once *busy* says a turn is open, checked under each
        agent's lock (see :meth:`open_turn`).

        Raises:
            StopFailedError: A sidecar survived its tree-kill. The others are
                still stopped first.
        """
        with self._lock:
            holders = list(self._managers.items())
        stopped, failures = [], []
        for agent_id, (_, agent_lock) in holders:
            if not agent_lock.acquire(blocking=False):
                continue
            try:
                if busy():
                    logger.info("registry: a turn opened; not stopping %s", agent_id)
                    continue
                with self._lock:
                    manager = self._managers[agent_id][0]
                if not manager.is_running:
                    continue
                logger.info("registry: stopping idle %s sidecar", agent_id)
                self._stop_locked(agent_id, manager)
                stopped.append(agent_id)
            except StopFailedError as e:
                failures.append(str(e))
            finally:
                agent_lock.release()
        if failures:
            raise StopFailedError(" ".join(failures))
        return stopped

    def shutdown_all(self) -> None:
        """Tree-kill every running sidecar (daemon shutdown path)."""
        with self._lock:
            managers = list(self._managers.items())
        for agent_id, (manager, _) in managers:
            if manager.is_running:
                logger.info("registry: shutting down %s sidecar", agent_id)
                manager.shutdown()

    def _dev_src_dir(self, agent_id: str) -> Optional[str]:
        spec = self._specs[agent_id]
        return str(spec.dev_src_dir) if spec.dev_src_dir is not None else None

    def _entry(self, agent_id: str, manager, *, include_token: bool) -> dict:
        entry = {
            "agent_id": agent_id,
            "state": "running" if manager.is_running else "stopped",
            "mode": manager.resolved_mode,
            "pid": manager.pid,
            "port": manager.port,
            "base_url": manager.base_url,
            "api_version": manager.api_version,
            "agent_version": manager.agent_version,
            "started_at": manager.started_at,
            "program": getattr(manager, "program", None),
            # Only a dev-mode manager is actually serving from this path
            # (issue #2588 AC-3) -- a user-mode entry reporting it would
            # advertise a source it isn't running.
            "dev_src_dir": (
                self._dev_src_dir(agent_id) if manager.resolved_mode == "dev" else None
            ),
        }
        if include_token:
            entry["token"] = manager.auth_token
        return entry


def check_program(agent_id: str, program: Optional[str]) -> Optional[str]:
    """Raise ``ValueError`` unless *program* is ``None`` or a flagship program for the flagship."""
    from gaia.daemon.sidecars import fetch

    if program is None:
        return
    if agent_id != fetch.FLAGSHIP_AGENT_ID:
        raise ValueError(
            f"program is only for the '{fetch.FLAGSHIP_AGENT_ID}' agent, not '{agent_id}'"
        )
    if program not in (fetch.PYTHON_FLAGSHIP, fetch.NATIVE_FLAGSHIP):
        raise ValueError(
            f"program must be {fetch.PYTHON_FLAGSHIP} or {fetch.NATIVE_FLAGSHIP}, "
            f"not {program!r}"
        )
    return fetch.NATIVE_FLAGSHIP


def _pinned_program(agent_id: str) -> Optional[str]:
    from gaia.daemon.sidecars import fetch

    return fetch.pinned_flagship() if agent_id == fetch.FLAGSHIP_AGENT_ID else None


def _pin_switch(switch_to: Optional[str]) -> None:
    if switch_to:
        from gaia.daemon.sidecars import fetch

        fetch.pin_flagship(switch_to)


def _check_switchable(manager, running: str, program: str, relayed: int) -> None:
    """Raise if the agent on *running* is answering; an agent that doesn't say counts as idle."""
    if relayed:
        raise ProgramBusyError(
            f"GAIA is answering in a terminal window with {running}, and switching "
            f"to {program} now would cut that answer off. Nothing was changed. "
            "Let it finish or stop it, then switch."
        )
    try:
        counted = manager.active_runs()
    except SidecarError as e:
        # A hung agent could never be switched otherwise; relayed turns were checked.
        logger.warning("daemon: switching an agent that can't report its turns: %s", e)
        counted = None
    if counted:
        raise ProgramBusyError(
            f"GAIA is answering with {running} in another window, and switching "
            f"to {program} now would cut that answer off. Nothing was changed. "
            "Let it finish or stop it, then switch."
        )


def _check_idle(manager, running: str, program: str, relayed: int = 0) -> None:
    """Raise unless the agent on *running* has no turn to cut off."""
    busy = relayed or manager.active_runs()
    if busy == 0:
        return
    if busy is None:
        raise ProgramBusyError(
            f"The GAIA agent is running on {running}, which doesn't say whether "
            f"it is answering, so it was not restarted on {program}. Switch from "
            "the window using it (Settings in the Agent UI), or stop it with "
            "`gaia daemon stop-agent gaia` once nothing is answering."
        )
    raise ProgramBusyError(
        f"The GAIA agent is running on {running} and another window is "
        f"answering with it, so it was not restarted on {program}. Try again "
        "when that answer finishes, or switch from that window."
    )


def _check_expected_program(
    program: str, running: Optional[str], pinned: Optional[str]
) -> None:
    """Raise unless the GAIA agent runs, or would start, on *program*."""
    from gaia.daemon.sidecars import fetch

    actual = running or pinned or fetch.saved_flagship()
    if actual == program:
        return
    state = f"running on {actual}" if running else f"set to start on {actual}"
    raise ProgramConflictError(
        f"The GAIA agent is {state}, not {program}: it was switched elsewhere "
        "(Settings in the Agent UI, or another terminal). Nothing was changed."
    )


def _now() -> float:  # pragma: no cover - trivial seam
    return time.time()
