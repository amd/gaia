# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""When a running daemon should exit on its own.

A daemon whose home folder or ``instance.json`` is gone can no longer be found
by any client, so nothing will ever ask it to stop: it would poll forever
against state that no longer exists. :class:`LifetimeWatch` notices that and
asks the server to shut down through its normal, graceful path.

``GAIA_DAEMON_EXIT_WITH_PID`` additionally ties the daemon to one process. It is
opt-in, set by the test suite so a daemon a test started cannot outlive a test
run that was killed before its teardown ran. Production never sets it.

``GAIA_APP_PATH`` ties the daemon to the desktop app that started it: the app's
executable, or on Linux the ``.AppImage`` file. Dragging the macOS app to the
Trash or deleting the AppImage runs no uninstall step, so the daemon exits once
that path is gone, stopping its sidecars on the way out.

A daemon that has served a GAIA app (the desktop app, ``npx @amd-gaia/agent-ui``
or the TUI) exits :data:`APPS_CLOSED_GRACE_SECONDS` after the last app has
gone, once nothing else uses it: no ``gaia`` command, request to GAIA's model
server, busy sidecar, model-slot lease, scheduled job, active automation,
Discord bridge or Slack bridge. Each app's lease names its processes, so one that was killed
rather than closed counts as gone too. A daemon only ``gaia`` commands have used
keeps the rules below.

A daemon also exits once ``instance.json`` records another daemon: no client
can reach it any more, and two daemons would each run the home's agents and
scheduled work.

A daemon for any home but ``~/.gaia`` (a scratch ``GAIA_HOME``, an eval or demo
home) also exits after :data:`DEFAULT_IDLE_EXIT_MINUTES` with no client, no busy
sidecar and no pending scheduled job; the next client starts a fresh one. The
default home's daemon is the machine's always-on one and never idles out.
``GAIA_DAEMON_IDLE_EXIT_MINUTES`` changes the limit; ``0`` turns it off.
"""

from __future__ import annotations

import os
import threading
from typing import Callable, Optional

from gaia.config import default_gaia_home
from gaia.daemon import paths
from gaia.daemon.errors import DaemonStartError
from gaia.daemon.instance import DaemonInstance, is_live, pid_alive, read_instance
from gaia.logger import get_logger

logger = get_logger(__name__)

EXIT_WITH_PID_ENV = "GAIA_DAEMON_EXIT_WITH_PID"
APP_PATH_ENV = "GAIA_APP_PATH"
IDLE_EXIT_ENV = "GAIA_DAEMON_IDLE_EXIT_MINUTES"
DEFAULT_IDLE_EXIT_MINUTES = 120

#: Seconds a daemon that served an app stays up, unused, after the last app
#: went: long enough for a relaunch to find it, short enough that quitting
#: GAIA leaves nothing running for long.
APPS_CLOSED_GRACE_SECONDS = 30.0

#: Seconds between checks. Each one is two stats (and a pid check when tied).
CHECK_SECONDS = 5.0


def exit_with_pid_from_env() -> Optional[int]:
    """The pid named by ``GAIA_DAEMON_EXIT_WITH_PID``, or None when unset.

    Raises:
        DaemonStartError: The variable is set to something that is not a pid.
    """
    raw = os.environ.get(EXIT_WITH_PID_ENV, "").strip()
    if not raw:
        return None
    message = (
        f"{EXIT_WITH_PID_ENV}={raw!r} is not a process id. Unset it, or set it "
        "to the pid of the process the daemon should exit with."
    )
    try:
        pid = int(raw)
    except ValueError as e:
        raise DaemonStartError(message) from e
    if pid <= 0:
        raise DaemonStartError(message)
    return pid


def app_path_from_env() -> Optional[str]:
    """The app named by ``GAIA_APP_PATH``, or None when unset.

    Raises:
        DaemonStartError: The path is relative, or already gone: the app that
            launched this daemon was removed before it started.
    """
    raw = os.environ.get(APP_PATH_ENV, "").strip()
    if not raw:
        return None
    if not os.path.isabs(raw):
        raise DaemonStartError(
            f"{APP_PATH_ENV}={raw!r} is not an absolute path. Unset it, or set it "
            "to the full path of the GAIA app the daemon should exit with."
        )
    if not os.path.exists(raw):
        raise DaemonStartError(
            f"{APP_PATH_ENV} names {raw}, which does not exist: the GAIA app that "
            "launched this daemon was removed. Reinstall the app, or unset "
            f"{APP_PATH_ENV} to run the daemon on its own."
        )
    return raw


def idle_exit_seconds_from_env() -> Optional[float]:
    """The idle limit for a non-default home, or None when it is turned off.

    Raises:
        DaemonStartError: ``GAIA_DAEMON_IDLE_EXIT_MINUTES`` is not a whole number
            of minutes, or is negative.
    """
    raw = os.environ.get(IDLE_EXIT_ENV, "").strip()
    if not raw:
        return DEFAULT_IDLE_EXIT_MINUTES * 60.0
    try:
        minutes = int(raw)
    except ValueError as e:
        raise DaemonStartError(
            f"{IDLE_EXIT_ENV}={raw!r} is not a whole number of minutes. Unset it "
            f"for the default ({DEFAULT_IDLE_EXIT_MINUTES}), or set 0 to never idle out."
        ) from e
    if minutes < 0:
        raise DaemonStartError(
            f"{IDLE_EXIT_ENV}={raw!r} is negative. Use 0 to never idle out."
        )
    return minutes * 60.0 if minutes else None


def serving_daemon(own_pid: int) -> Optional[DaemonInstance]:
    """Another daemon that already serves this home, or None.

    Read before a new daemon binds its port: ``start_or_attach`` only spawns
    one when none answers, but a second start (``python -m gaia.daemon`` by
    hand, or a client that gave up waiting on a slow start) would otherwise
    overwrite ``instance.json`` and leave the first daemon running unseen.
    """
    inst = read_instance()
    if inst is None or inst.pid == own_pid:
        return None
    return inst if is_live(inst) else None


def is_default_home() -> bool:
    """True for the machine's own daemon home, ``~/.gaia/host``."""
    return paths.host_dir().resolve() == (default_gaia_home() / "host").resolve()


def exit_reason(
    exit_with_pid: Optional[int] = None,
    idle_seconds: Optional[float] = None,
    idle_limit: Optional[float] = None,
    app_path: Optional[str] = None,
    *,
    own_pid: Optional[int] = None,
    apps_closed_seconds: Optional[float] = None,
) -> Optional[str]:
    """Why this daemon should exit now, or None while it should keep running.

    *idle_seconds* is how long nothing has used the daemon (None while
    something does); it counts against *idle_limit* only outside the default
    home. *app_path* is the app that started it (``GAIA_APP_PATH``).
    *own_pid* is this daemon's pid, which ``instance.json`` must still record.
    *apps_closed_seconds* is how long nothing has used it since the last GAIA
    app went (None while one runs, something else uses it, or none ever did).
    """
    home = paths.host_dir()
    if not home.is_dir():
        return f"its home {home} no longer exists"
    # On Windows a deleted home can linger, held open by the daemon's own log.
    state = paths.instance_path()
    if not state.is_file():
        return f"its state file {state} no longer exists"
    if own_pid is not None:
        recorded = read_instance(state)
        if recorded is not None and recorded.pid != own_pid:
            return (
                f"{state} now records another daemon (pid {recorded.pid}), so "
                "no GAIA client can reach this one"
            )
    if exit_with_pid is not None and not pid_alive(exit_with_pid):
        return f"process {exit_with_pid} ({EXIT_WITH_PID_ENV}) has exited"
    if app_path is not None and not os.path.exists(app_path):
        return f"the GAIA app that started it ({app_path}) was removed"
    if (
        apps_closed_seconds is not None
        and apps_closed_seconds >= APPS_CLOSED_GRACE_SECONDS
    ):
        return (
            "the last GAIA app closed and nothing has used it for "
            f"{apps_closed_seconds:.0f}s"
        )
    if (
        idle_limit is not None
        and idle_seconds is not None
        and idle_seconds >= idle_limit
        and not is_default_home()
    ):
        return (
            f"nothing has used it for {idle_seconds / 60:.0f} minutes "
            f"({IDLE_EXIT_ENV}={idle_limit / 60:g})"
        )
    return None


class DaemonIdle:
    """Seconds since anything last used the daemon, or None while something does.

    Use is a connected client or busy sidecar (*clients_idle* is None while
    there is one), a model-slot lease (*slots_idle*: None while one is held or
    queued, else seconds since the last, ``math.inf`` if there never was one),
    or, once the time passes *limit*, a scheduled job waiting to fire
    (*jobs_pending*, read only then so the scheduler is not queried every check).
    """

    def __init__(
        self,
        *,
        clients_idle: Callable[[], Optional[float]],
        slots_idle: Callable[[], Optional[float]],
        jobs_pending: Callable[[], bool],
        limit: Optional[float],
    ) -> None:
        self._clients_idle = clients_idle
        self._slots_idle = slots_idle
        self._jobs_pending = jobs_pending
        self._limit = limit

    def __call__(self) -> Optional[float]:
        slots = self._slots_idle()
        if slots is None:
            return None
        clients = self._clients_idle()
        if clients is None:
            return None
        idle = min(clients, slots)
        if self._limit is None or idle < self._limit:
            return idle
        return None if self._jobs_pending() else idle


class LifetimeWatch:
    """Calls *on_exit* once, from a background thread, when :func:`exit_reason`
    says the daemon should stop.

    Args:
        on_exit: Starts the daemon's graceful shutdown. Receives the reason.
        exit_with_pid: Also exit once this process is gone.
        idle: Seconds since anything last used the daemon, or None while
            something does.
        idle_limit: Exit once *idle* reaches this, outside the default home.
        app_path: Also exit once this app is removed.
        own_pid: Also exit once ``instance.json`` records another daemon.
        apps_closed: Seconds nothing has used the daemon since the last GAIA
            app went, or None (see :func:`exit_reason`).
        interval: Seconds between checks.
    """

    def __init__(
        self,
        on_exit: Callable[[str], None],
        *,
        exit_with_pid: Optional[int] = None,
        idle: Optional[Callable[[], Optional[float]]] = None,
        idle_limit: Optional[float] = None,
        app_path: Optional[str] = None,
        own_pid: Optional[int] = None,
        apps_closed: Optional[Callable[[], Optional[float]]] = None,
        interval: float = CHECK_SECONDS,
    ) -> None:
        if not 0 < interval <= threading.TIMEOUT_MAX:
            raise ValueError(
                f"interval must be > 0 and <= {threading.TIMEOUT_MAX:g}, got {interval}"
            )
        self._on_exit = on_exit
        self._exit_with_pid = exit_with_pid
        self._idle = idle
        self._idle_limit = idle_limit
        self._app_path = app_path
        self._own_pid = own_pid
        self._apps_closed = apps_closed
        self._interval = interval
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        """Start watching. Idempotent while running."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="gaia-daemon-lifetime", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop watching. Safe before :meth:`start` and from ``on_exit``."""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=min(self._interval + 1, threading.TIMEOUT_MAX))

    @staticmethod
    def _probe(probe: Optional[Callable[[], Optional[float]]]) -> Optional[float]:
        if probe is None:
            return None
        try:
            return probe()
        except Exception:  # pylint: disable=broad-exception-caught
            # A failed probe only delays an idle exit; the home checks must keep running.
            logger.exception("daemon: idle check failed; will retry")
            return None

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            reason = exit_reason(
                self._exit_with_pid,
                self._probe(self._idle),
                self._idle_limit,
                self._app_path,
                own_pid=self._own_pid,
                apps_closed_seconds=self._probe(self._apps_closed),
            )
            if reason is None:
                continue
            logger.warning(
                "daemon: shutting down because %s (daemon home %s)",
                reason,
                paths.host_dir(),
            )
            self._on_exit(reason)
            return


__all__ = [
    "APP_PATH_ENV",
    "APPS_CLOSED_GRACE_SECONDS",
    "CHECK_SECONDS",
    "DaemonIdle",
    "DEFAULT_IDLE_EXIT_MINUTES",
    "EXIT_WITH_PID_ENV",
    "IDLE_EXIT_ENV",
    "LifetimeWatch",
    "app_path_from_env",
    "exit_reason",
    "exit_with_pid_from_env",
    "idle_exit_seconds_from_env",
    "is_default_home",
    "serving_daemon",
]
