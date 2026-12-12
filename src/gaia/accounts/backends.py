# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One Agent UI backend per open account, so each account's work keeps running.

A backend serves exactly one account for its whole life (``GAIA_ACCOUNT``), so
nothing it holds in memory, nothing it spawns and no stream it sends can reach
another account. Switching accounts points the window at that account's
backend; the backend of the account left behind keeps its chats, schedules
and background work running.

Each backend records itself in ``<machine home>/backends/<account id>.json``
while it listens. A backend another one starts (:func:`ensure_backend`)
follows its owner, the desktop app or the terminal that started GAIA: it shuts
down when the owner exits (``GAIA_UI_OWNER_PID``).
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import requests

from gaia.home import ACCOUNT_ENV, check_account_id, machine_home
from gaia.utils.file_lock import file_lock, write_text_atomic

log = logging.getLogger(__name__)

OWNER_PID_ENV = "GAIA_UI_OWNER_PID"
BACKENDS_DIR_NAME = "backends"

#: How long a starting backend may take to answer /api/health.
START_TIMEOUT_S = 90.0
_HEALTH_TIMEOUT_S = 2.0


class BackendStartError(RuntimeError):
    """An account's backend didn't start; the message says where to look."""


def backends_dir() -> Path:
    return machine_home() / BACKENDS_DIR_NAME


def record_path(account_id: str) -> Path:
    return backends_dir() / f"{check_account_id(account_id)}.json"


def log_path(account_id: str) -> Path:
    return machine_home() / "logs" / f"agent-ui-{check_account_id(account_id)}.log"


def _pid_alive(pid: int) -> bool:
    from gaia.daemon.instance import pid_alive

    return pid_alive(pid)


def _healthy(port: int) -> bool:
    try:
        r = requests.get(
            f"http://127.0.0.1:{port}/api/health", timeout=_HEALTH_TIMEOUT_S
        )
    except requests.exceptions.RequestException:
        return False
    return r.status_code == 200


def read_record(account_id: str) -> Optional[dict]:
    path = record_path(account_id)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise BackendStartError(
            f"GAIA can't read {path} ({e}). Delete it; GAIA writes it again "
            "when the account opens."
        ) from e
    if not isinstance(doc, dict) or not isinstance(doc.get("port"), int):
        raise BackendStartError(f"{path} is damaged. Delete it and try again.")
    return doc


def register(account_id: str, port: int) -> None:
    """Record this process as *account_id*'s backend, listening on *port*."""
    backends_dir().mkdir(parents=True, exist_ok=True)
    write_text_atomic(
        record_path(account_id),
        json.dumps(
            {
                "pid": os.getpid(),
                "port": port,
                "started_at": time.time(),
                "owner_pid": _owner_pid(),
            }
        )
        + "\n",
    )


def unregister(account_id: str) -> None:
    """Drop the record, if it is still this process's."""
    path = record_path(account_id)
    with file_lock(path):
        record = read_record(account_id)
        if record is not None and record.get("pid") == os.getpid():
            path.unlink()


def _owner_pid() -> Optional[int]:
    raw = (os.environ.get(OWNER_PID_ENV) or "").strip()
    return int(raw) if raw.isdigit() else None


def running_port(account_id: str) -> Optional[int]:
    """The port of *account_id*'s backend if one is up and answering."""
    record = read_record(account_id)
    if record is None:
        return None
    pid = record.get("pid")
    if isinstance(pid, int) and _pid_alive(pid) and _healthy(record["port"]):
        return record["port"]
    return None


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _spawn(account_id: str, port: int, owner_pid: int) -> subprocess.Popen:
    env = dict(os.environ)
    env[ACCOUNT_ENV] = account_id
    env[OWNER_PID_ENV] = str(owner_pid)
    logfile = log_path(account_id)
    logfile.parent.mkdir(parents=True, exist_ok=True)
    argv = [
        sys.executable,
        "-m",
        "gaia.ui.server",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    with open(logfile, "ab") as out:
        return subprocess.Popen(  # pylint: disable=consider-using-with
            argv,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=str(machine_home()),
            **kwargs,
        )


def ensure_backend(account_id: str, *, owner_pid: Optional[int] = None) -> int:
    """Start *account_id*'s backend unless it runs; return its port.

    Blocking (up to :data:`START_TIMEOUT_S`); call it off the event loop.

    Raises:
        BackendStartError: it exited or never answered; the log is named.
    """
    check_account_id(account_id)
    with file_lock(record_path(account_id), timeout=START_TIMEOUT_S):
        port = running_port(account_id)
        if port is not None:
            return port
        owner = owner_pid or _owner_pid() or os.getpid()
        port = _free_port()
        process = _spawn(account_id, port, owner)
        deadline = time.monotonic() + START_TIMEOUT_S
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise BackendStartError(
                    f"The account's GAIA backend stopped while starting (exit "
                    f"{process.returncode}). Its log is {log_path(account_id)}."
                )
            if _healthy(port):
                return port
            time.sleep(0.25)
        process.terminate()
        raise BackendStartError(
            f"The account's GAIA backend didn't answer within "
            f"{int(START_TIMEOUT_S)} seconds. Its log is {log_path(account_id)}."
        )


def stop_backend(account_id: str, timeout: float = 15.0) -> None:
    """Stop *account_id*'s backend if it runs (it finishes its shutdown)."""
    record = read_record(account_id)
    if record is None:
        return
    pid = record.get("pid")
    if not isinstance(pid, int) or pid == os.getpid() or not _pid_alive(pid):
        record_path(account_id).unlink(missing_ok=True)
        return
    import psutil

    process = psutil.Process(pid)
    process.terminate()
    try:
        process.wait(timeout=timeout)
    except psutil.TimeoutExpired:
        log.warning(
            "accounts: backend of %s (pid %s) ignored terminate; killing it",
            account_id,
            pid,
        )
        process.kill()
    record_path(account_id).unlink(missing_ok=True)


def watch_owner(stop) -> None:
    """Call *stop* once the owner named by ``GAIA_UI_OWNER_PID`` has exited."""
    owner = _owner_pid()
    if owner is None:
        return
    import threading

    def _watch() -> None:
        while _pid_alive(owner):
            time.sleep(2.0)
        log.info("accounts: owner %s exited; stopping this backend", owner)
        stop()

    threading.Thread(target=_watch, name="account-owner-watch", daemon=True).start()
