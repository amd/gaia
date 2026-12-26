# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""End the Agent UI backend when the app that started it is gone.

The desktop app stops the backend tree when it quits. When the app dies
without quitting (a crash, End Task, a killed session) nothing did, and the
backend, its MCP servers and its tunnel ran until the next launch. The app
passes its pid in ``GAIA_APP_PID``; this watches it and, once it is gone,
stops this process's own children and exits. GAIA's daemon and the model
server are left alone: they are shared, and the daemon exits on its own once
no app holds its lease.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from typing import Callable, Optional

logger = logging.getLogger(__name__)

#: How often the app's pid is checked.
POLL_SECONDS = 2.0
#: How long children get to exit after a terminate before they are killed.
CHILD_GRACE_SECONDS = 3.0

#: Shared servers this backend may have started but does not own. Mirrors
#: ``SHARED_SERVER_PATTERN`` in the app's ``services/process-tree.cjs``.
_SHARED_SERVER = re.compile(
    r"(?:-m\s+gaia\.daemon\b)|(?:\bgaia(?:\.exe)?[\"']?\s+daemon\b)"
    r"|(?:^|[\\/\"'\s])(?:lemonade|lemonade-server|lemonadeserver|lemonade-tray|lemond)"
    r"(?:\.exe)?(?=[\"'\s]|$)",
    re.IGNORECASE,
)


def app_pid_from_env() -> Optional[int]:
    """The pid in ``GAIA_APP_PID``, or None when no app started this backend."""
    from gaia.llm.lemonade_service import APP_PID_ENV

    raw = os.environ.get(APP_PID_ENV, "").strip()
    if not raw:
        return None
    try:
        pid = int(raw)
    except ValueError:
        logger.warning("Not watching the app: %s=%r is not a pid", APP_PID_ENV, raw)
        return None
    return pid if pid > 0 else None


def _is_shared_server(proc) -> bool:
    import psutil

    try:
        return bool(_SHARED_SERVER.search(" ".join(proc.cmdline())))
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def stop_own_children(root=None) -> int:
    """Terminate, then kill, every descendant of *root* (this process) except
    shared servers and their children; returns how many were stopped."""
    import psutil

    me = root or psutil.Process()
    every = me.children(recursive=True)
    keep = set()
    for s in (c for c in every if _is_shared_server(c)):
        keep.add(s.pid)
        try:
            keep.update(c.pid for c in s.children(recursive=True))
        except psutil.NoSuchProcess:
            pass
    doomed = [c for c in every if c.pid not in keep]
    for c in doomed:
        try:
            c.terminate()
        except psutil.NoSuchProcess:
            pass
    _, alive = psutil.wait_procs(doomed, timeout=CHILD_GRACE_SECONDS)
    for c in alive:
        try:
            c.kill()
        except psutil.NoSuchProcess:
            pass
    return len(doomed)


def _exit_backend() -> None:
    stopped = stop_own_children()
    logger.warning(
        "The GAIA app that started this backend is gone; stopped %d child "
        "process(es) and exiting",
        stopped,
    )
    logging.shutdown()
    os._exit(0)  # pylint: disable=protected-access


def watch_app(
    pid: int,
    on_gone: Callable[[], None] = _exit_backend,
    poll_seconds: float = POLL_SECONDS,
    stop: Optional[threading.Event] = None,
) -> Optional[threading.Thread]:
    """Run *on_gone* once process *pid* has exited; None if it is already gone.

    The process's start time is recorded first, so a new process that reuses
    the pid does not keep the backend alive.
    """
    import psutil

    from gaia.daemon.instance import pid_alive

    try:
        started = psutil.Process(pid).create_time()
    except psutil.NoSuchProcess:
        logger.warning("The GAIA app (pid %d) exited before the backend started", pid)
        on_gone()
        return None
    stop = stop or threading.Event()

    def alive() -> bool:
        try:
            return psutil.Process(pid).create_time() == started and pid_alive(pid)
        except psutil.NoSuchProcess:
            return False
        except psutil.AccessDenied:
            return True

    def run() -> None:
        while not stop.wait(poll_seconds):
            if not alive():
                on_gone()
                return

    thread = threading.Thread(target=run, name="gaia-app-watch", daemon=True)
    thread.start()
    return thread
