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
import time
from pathlib import Path

HOME_ENV_VAR = "GAIA_DAEMON_HOME"


def host_dir() -> Path:
    """Directory holding instance.json, the start lock, and the daemon log."""
    override = os.environ.get(HOME_ENV_VAR)
    if override:
        return Path(override)
    # GAIA_HOME isolates the whole runtime; a daemon outside it would manage
    # another home's Lemonade. Expand ~ and $VARS like config/Lemonade do, or
    # an unexpanded value resolves relative to cwd instead of $HOME.
    gaia_home = os.environ.get("GAIA_HOME", "").strip()
    if gaia_home:
        return Path(os.path.expandvars(os.path.expanduser(gaia_home))) / "host"
    return Path.home() / ".gaia" / "host"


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


def _is_windows() -> bool:
    return os.name == "nt"


def _retry_share_violation(action):
    """Run *action*, retrying transient Windows share violations; the last one raises."""
    if not _is_windows():
        return action()

    for attempt in range(_WINDOWS_REPLACE_ATTEMPTS):
        try:
            return action()
        except PermissionError:
            if attempt == _WINDOWS_REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(_WINDOWS_REPLACE_INITIAL_DELAY * (2**attempt))


def _replace_file(source: Path, target: Path) -> None:
    """Replace *target* with *source*, retrying transient Windows share violations."""
    _retry_share_violation(lambda: os.replace(str(source), str(target)))


def _read_replaced_text(path: Path) -> str:
    """Read a UTF-8 file that ``_replace_file`` may be swapping: Windows refuses to open it then."""
    return _retry_share_violation(lambda: Path(path).read_text(encoding="utf-8"))


def atomic_write_json(path: Path, payload, mode: int = 0o600) -> None:
    """Atomically persist *payload* as JSON at *path*, default file mode 0600.

    Shared by ``instance.py`` and ``sidecars/ledger.py`` — one copy of a
    secrets-adjacent write routine, not two that drift. Writes a uniquely-named
    temp file in the same directory (so ``os.replace`` is a same-filesystem
    atomic rename), fsyncs it, then renames it over the target. The temp file
    is created ``O_EXCL`` at *mode* so it is never briefly world-readable.
    On Windows the rename is retried briefly on ``PermissionError`` (a reader
    or scanner holding the target open); persistent failures still raise.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    # O_EXCL: a leftover temp from a prior crashed writer must not be reused.
    if tmp.exists():
        tmp.unlink()
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload, indent=2))
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    try:
        _replace_file(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    # os.replace preserves the temp's mode; re-assert defensively for platforms
    # where the source mode is not carried across the rename.
    try:
        os.chmod(str(path), mode)
    except OSError:
        pass
