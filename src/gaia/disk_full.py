# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Recognise a full disk, however it surfaces, and say so in one plain sentence.

SQLite, Python and Windows each report it differently, and a relayed agent only
sends text. Callers at a boundary (the HTTP handler, a chat turn's end, a
document's index) ask here instead of matching errors themselves.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Iterator, Optional

from gaia.home import gaia_home

#: The error kind every surface uses for it, as setup's downloads do.
DISK_FULL = "disk_full"

_SQLITE_FULL = 13
_FULL_ERRNOS = frozenset(
    code for code in (errno.ENOSPC, getattr(errno, "EDQUOT", None)) if code is not None
)
# ERROR_HANDLE_DISK_FULL, ERROR_DISK_FULL
_FULL_WINERRORS = frozenset({39, 112})

_DISK_FULL_RE = re.compile(
    r"no space left|no (?:free|disk) space|disk (?:is )?full|not enough (?:disk|space)|insufficient disk|enospc"
    r"|winerror 112\b",
    re.IGNORECASE,
)
_QUOTED_PATH_RE = re.compile(r"'((?:[A-Za-z]:[\\/]|/)[^']*)'")


class DiskFullError(RuntimeError):
    """Work stopped because a disk is full; its message is for the user."""

    kind = DISK_FULL

    def __init__(self, drive: str):
        super().__init__(disk_full_message(drive))
        self.drive = drive


# utils/diskFull.core.ts matches both sentences to translate them; a test keeps
# them in step.
def disk_full_message(drive: str) -> str:
    return (
        f"The disk is full ({drive}), so GAIA couldn't save this; free some "
        "space on it and you can carry on."
    )


def unsaved_answer_message(drive: str) -> str:
    return (
        f"The disk is full ({drive}), so GAIA couldn't save this answer; copy it "
        "if you need it, then free some space and you can carry on."
    )


def says_disk_full(text: Optional[str]) -> bool:
    """True when an error's *text* reports a full disk."""
    return bool(text and _DISK_FULL_RE.search(text))


def _chain(exc: Optional[BaseException]) -> Iterator[BaseException]:
    seen: set = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)


def _is_full(exc: BaseException) -> bool:
    if isinstance(exc, DiskFullError):
        return True
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, "sqlite_errorcode", None)  # Python 3.11+
        if code is not None:
            return code & 0xFF == _SQLITE_FULL
        return "disk is full" in str(exc)
    if isinstance(exc, OSError):
        return (
            exc.errno in _FULL_ERRNOS
            or getattr(exc, "winerror", None) in _FULL_WINERRORS
        )
    return False


def is_disk_full(exc: Optional[BaseException]) -> bool:
    """True when *exc*, or an error it was raised from, is a full disk."""
    return any(_is_full(e) for e in _chain(exc))


def _drive_of(path: Path) -> str:
    """The drive letter (``C:``), or on Linux and macOS the mount point."""
    path = Path(os.path.abspath(path))
    if path.drive:
        return path.drive
    while not os.path.ismount(path) and path != path.parent:
        path = path.parent
    return str(path)


def _free_bytes(path: Path) -> float:
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return float("inf")


def full_drive(exc: Optional[BaseException] = None, text: Optional[str] = None) -> str:
    """Which drive is full: the one the error names, else the fuller of the two
    GAIA writes to (its home and the temp folder)."""
    for e in _chain(exc):
        if isinstance(e, DiskFullError):
            return e.drive
        if isinstance(e, OSError) and _is_full(e) and isinstance(e.filename, str):
            return _drive_of(Path(e.filename))
    named = _QUOTED_PATH_RE.search(text or "")
    if named:
        return _drive_of(Path(named.group(1)))
    # SQLite and a failed write() name no file.
    return _drive_of(min((gaia_home(), Path(tempfile.gettempdir())), key=_free_bytes))
