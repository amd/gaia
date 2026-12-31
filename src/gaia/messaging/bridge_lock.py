# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The OS lock a chat bridge holds while it runs.

It is the authority on "running": the OS drops it when the process dies, so a
file a crash left behind cannot claim a live bridge.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional


class BridgeAlreadyRunning(RuntimeError):
    """Another bridge to the same chat app holds the lock on this machine."""


class BridgeLock:
    """Exclusive, process-lifetime lock: at most one holder per machine."""

    def __init__(self, path: Path, app: str) -> None:
        self._path = path
        self._app = app
        self._fd: Optional[int] = None

    def acquire(self) -> "BridgeLock":
        from gaia.daemon.lock import try_lock

        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._path), os.O_RDWR | os.O_CREAT, 0o600)
        if not try_lock(fd):
            os.close(fd)
            raise BridgeAlreadyRunning(
                f"A {self._app} bridge is already running on this machine."
            )
        self._fd = fd
        return self

    def release(self) -> None:
        if self._fd is None:
            return
        from gaia.daemon.lock import unlock

        try:
            unlock(self._fd)
        finally:
            os.close(self._fd)
            self._fd = None

    def held(self) -> bool:
        """True while some process holds this lock."""
        try:
            self.acquire()
        except BridgeAlreadyRunning:
            return True
        self.release()
        return False

    def __enter__(self) -> "BridgeLock":
        return self.acquire()

    def __exit__(self, *exc: Any) -> None:
        self.release()
