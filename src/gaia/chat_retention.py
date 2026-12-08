# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Delete chats and transcripts older than ``chat_retention_days``.

Off by default (0 keeps everything). The Agent UI deletes its own chats
(``gaia.ui.chat_retention``); this module removes the transcripts the TUI and
the messaging adapters keep under ``<TUI home>/history``. The TUI does the
same in Go (``tui/internal/sessionstore``).
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

from gaia.config import CHAT_RETENTION_MAX_DAYS as MAX_DAYS
from gaia.config import GaiaConfig
from gaia.home import gaia_home
from gaia.logger import get_logger

logger = get_logger(__name__)

_STEM = re.compile(r"^([0-9a-f]{8,64})\.(?:sqlite3(?:-wal|-shm)?|json|jsonl|lock)$")


class RetentionError(Exception):
    """Some expired chats or transcripts could not be deleted."""


def retention_days() -> int:
    """The saved ``chat_retention_days``; 0 keeps everything."""
    return GaiaConfig.load().chat_retention_days


def check_days(days: int) -> int:
    """*days* if it is a retention a person can choose, else a ValueError."""
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= MAX_DAYS:
        raise ValueError(
            f"chat_retention_days takes 0 (keep everything) or 1-{MAX_DAYS} days, "
            f"not {days!r}."
        )
    return days


def history_dir() -> Path:
    """Where the TUI and the messaging adapters keep transcripts."""
    home = os.environ.get("GAIA_TUI_HOME") or str(gaia_home() / "tui")
    return Path(home) / "history"


def _held(lock: Path) -> bool:
    """True while an agent holds *lock*, the way the TUI tests it (byte 0)."""
    try:
        f = open(lock, "a+b")  # noqa: SIM115 - released below
    except FileNotFoundError:
        return False
    try:
        if sys.platform == "win32":
            import msvcrt

            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        f.close()


def shred(path: Path) -> None:
    """Overwrite *path* with zeros, then remove it."""
    size = path.stat().st_size
    with open(path, "r+b") as f:
        chunk = b"\0" * min(size, 1 << 20)
        left = size
        while left > 0:
            n = min(left, len(chunk))
            f.write(chunk[:n])
            left -= n
        f.flush()
        os.fsync(f.fileno())
    path.unlink()


def prune_transcripts(
    days: int, directory: Optional[Path] = None, now: Optional[float] = None
) -> int:
    """Remove each transcript whose every file is older than *days*. Returns how many.

    A session an agent holds open is kept. Raises :class:`RetentionError`
    naming the files it could not remove, after removing the rest.
    """
    check_days(days)
    folder = directory or history_dir()
    if days == 0 or not folder.is_dir():
        return 0
    cutoff = (now if now is not None else time.time()) - days * 86400
    sessions: Dict[str, List[Path]] = {}
    for entry in folder.iterdir():
        match = _STEM.match(entry.name)
        if match and entry.is_file():
            sessions.setdefault(match.group(1), []).append(entry)
    removed, failed = 0, []
    for stem, files in sorted(sessions.items()):
        if max(f.stat().st_mtime for f in files) >= cutoff:
            continue
        if _held(folder / f"{stem}.lock"):
            continue
        try:
            for f in sorted(files, key=lambda p: p.suffix == ".lock"):
                shred(f)
        except OSError as e:
            failed.append(f"{stem} ({e})")
            continue
        removed += 1
    if removed:
        logger.info("Deleted %d transcript(s) older than %d days", removed, days)
    if failed:
        raise RetentionError(
            f"Could not delete {len(failed)} transcript(s) older than {days} days "
            f"in {folder}: {'; '.join(failed)}. Close GAIA windows that may have "
            "them open and try again."
        )
    return removed
