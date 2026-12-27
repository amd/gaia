# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""On-disk locations for the daemon's single-instance state (design §0.26).

Everything lives under ``~/.gaia/host/``, or ``$GAIA_HOME/host`` when
``GAIA_HOME`` is set. ``GAIA_DAEMON_HOME`` overrides the directory (used by tests so a run never clobbers the user's real daemon, and so
concurrent tests stay isolated). The override is read on every call — not cached —
so a subprocess spawned with a different env resolves its own directory.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
import weakref
from contextlib import nullcontext
from pathlib import Path

from gaia.home import default_gaia_home, env_path
from gaia.logger import get_logger

logger = get_logger(__name__)
HOME_ENV_VAR = "GAIA_DAEMON_HOME"


def host_dir() -> Path:
    """Directory holding instance.json, the start lock, and the daemon log."""
    override = env_path(os.environ.get(HOME_ENV_VAR))
    if override:
        return override
    # GAIA_HOME isolates the whole runtime; a daemon outside it would manage
    # another home's Lemonade.
    gaia_home = env_path(os.environ.get("GAIA_HOME"))
    if gaia_home:
        return gaia_home / "host"
    return default_gaia_home() / "host"


def instance_path() -> Path:
    """The single-instance registry file (pid + port + client token)."""
    return host_dir() / "instance.json"


def lock_path() -> Path:
    """Advisory lock serializing daemon start (so two callers spawn one daemon)."""
    return host_dir() / "instance.lock"


def log_path() -> Path:
    """Daemon stdout/stderr log (what ``gaia daemon logs`` tails)."""
    return host_dir() / "daemon.log"


def sidecars_ledger_path() -> Path:
    """The sidecar spawn ledger (pids the daemon must reap after a hard crash)."""
    return host_dir() / "sidecars.json"


def custody_db_path() -> Path:
    """The daemon-owned custody SQLite file (``/host/v1/*`` memory/sessions/audit/RAG).

    A single store under ``host_dir()`` so custody survives a UI/browser session
    (it belongs to the always-on daemon, not the tab) and an agent uninstall
    (audit rows must persist — §0.19). WAL sidecar files (``-wal``/``-shm``) sit
    alongside it. ``gaia uninstall --purge`` deliberately deletes it with the
    rest of ``host_dir()``: a full product purge removes all user data.
    """
    return host_dir() / "custody.db"


def ensure_host_dir() -> Path:
    """Create ``host_dir()`` if missing (``0700`` on POSIX, first-touch only)
    and return it.

    The directory holds instance.json's client token, the sidecar ledger, and
    (via ``scheduler_db_path()``) will eventually hold job recipients/subjects —
    hardened at the point of creation for every caller, not re-chmod'd on
    every call, so a directory a user deliberately loosened afterward isn't
    silently re-tightened underneath them the next time any daemon path helper
    runs.
    """
    d = host_dir()
    existed = d.exists()
    d.mkdir(parents=True, exist_ok=True)
    if not existed and os.name != "nt":
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- private dir mode 0o700 by design
        os.chmod(d, 0o700)
    return d


def scheduler_db_path() -> Path:
    """The daemon-owned scheduler SQLite file (single clock's job store, #2379).

    Hardened beyond its sibling ``custody_db_path()``: this store will
    eventually hold recipients and subjects (email job payloads), so the file
    is created ``0600`` on first touch — mirroring the
    ``atomic_write_json(mode=0o600)`` precedent above. Mode bits are
    meaningless on Windows and skipped there.
    """
    d = ensure_host_dir()
    path = d / "scheduler.db"
    if not path.exists():
        try:
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
    return path


_WINDOWS_REPLACE_ATTEMPTS = 5
_WINDOWS_REPLACE_INITIAL_DELAY = 0.05
_publish_guard = threading.Lock()
_publish_locks = weakref.WeakValueDictionary()


def _is_windows() -> bool:
    return os.name == "nt"


def _publication_lock(path: Path):
    """Windows can deny simultaneous renames even from distinct temp files."""
    if not _is_windows():
        return nullcontext()
    key = os.path.normcase(os.path.abspath(path))
    # Only concurrent writers keep a destination's lock alive. Never wait
    # for another writer while holding the lock on the table itself.
    with _publish_guard:
        return _publish_locks.setdefault(key, threading.Lock())


def _replace_with_retry(source: Path, target: Path) -> None:
    """Replace *target* with *source*, retrying transient Windows share violations."""
    if not _is_windows():
        os.replace(str(source), str(target))
        return

    for attempt in range(_WINDOWS_REPLACE_ATTEMPTS):
        try:
            os.replace(str(source), str(target))
            return
        except PermissionError:
            if attempt == _WINDOWS_REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_WINDOWS_REPLACE_INITIAL_DELAY * (2**attempt))


def _replace_file(source: Path, target: Path, *, mode: int | None = None) -> None:
    """Publish a file, optionally reasserting its mode before the next writer."""
    with _publication_lock(target):
        _replace_with_retry(source, target)
        if mode is None:
            return
        # The daemon created its temp with this mode, so reapplying it is
        # best-effort. Log any failure after releasing the destination lock.
        try:
            os.chmod(str(target), mode)
        except OSError as exc:
            error_number = exc.errno
        else:
            return
    logger.debug(
        "Could not reapply permissions after saving JSON (errno %s)", error_number
    )


def atomic_write_json(path: Path, payload, mode: int = 0o600) -> None:
    """Atomically persist *payload* as JSON at *path*, default file mode 0600.

    Shared by ``instance.py`` and ``sidecars/ledger.py`` — one copy of a
    secrets-adjacent write routine, not two that drift. Writes a uniquely-named
    temp file in the same directory (so ``os.replace`` is a same-filesystem
    atomic rename), fsyncs it, then renames it over the target. The temp file
    is created ``O_EXCL`` at *mode* so it is never briefly world-readable.
    On Windows, threads take turns publishing to the same path. A reader or
    another process can still hold it open, so the rename retries briefly
    on ``PermissionError``. Persistent failures still raise.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Not tempfile.mkstemp: on Windows (Python <= 3.12) it retries a refused
    # create up to 10,000 times when os.access() ignores ACLs (#5469).
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload, indent=2))
            f.flush()
            os.fsync(f.fileno())
        _replace_file(tmp, path, mode=mode)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
