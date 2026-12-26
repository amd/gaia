# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Keep a side request from making a chat outgrow the window they share.

llama.cpp's slots can share one window (``--kv-unified``), and two running
requests that together outgrow it both fail. So a side request (a title, a
permission check, a helper) runs beside a chat only when both fit at their
longest; otherwise it waits for the reply to end. A chat never waits behind a
waiting side request, only for one already running that it would not fit beside.

Each request is an empty file, ``<chat|side>-<tokens>-<pid>-<n>``, held under an
OS lock while the request runs, so every GAIA process on this PC sees it and a
crash frees it. gaiacpp (``cpp/src/window_share.cpp``) keeps the same files, and
``tests/unit/test_window_share.py`` holds the two to one layout.
"""

from __future__ import annotations

import errno
import itertools
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from gaia.daemon.lock import try_lock
from gaia.home import gaia_home

#: How long a side request waits when its caller set no limit of its own.
SIDE_WAIT_LIMIT_S = 120.0
#: How often a waiting request looks again.
POLL_S = 0.05

_GUARD_LIMIT_S = 10.0
_DIGITS = b"0123456789"
_OPEN_FLAGS = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
_count = itertools.count(1)


def tokens_at_most(payload: Any) -> int:
    """More tokens than *payload* is likely to be: two bytes each, and one for a
    digit, which many models count singly. Too high only makes a request wait;
    too low makes a chat fail."""
    text = json.dumps(payload, ensure_ascii=False, default=str)
    data = text.encode("utf-8", "replace")
    digits = len(data) - len(data.translate(None, _DIGITS))
    return digits + (len(data) - digits + 1) // 2


def folder_for(base_url: str, model: str) -> Path:
    """Where requests for *model* on *base_url*'s server are listed."""
    # The port alone names the server: "localhost" and "127.0.0.1" are one.
    port = urlsplit(base_url).port or 80
    name = f"{port}-{model.lower().removeprefix('user.')}"
    return gaia_home() / "run" / "window" / re.sub(r"[^a-z0-9.-]", "_", name)[:120]


class _Guard:
    """One look at the folder, or one change to it, at a time."""

    def __init__(self, folder: Path) -> None:
        self._path = folder / "guard.lock"

    def __enter__(self) -> "_Guard":
        self._fd = os.open(self._path, _OPEN_FLAGS | os.O_CREAT, 0o600)
        until = time.monotonic() + _GUARD_LIMIT_S
        while not try_lock(self._fd):
            if time.monotonic() >= until:
                os.close(self._fd)
                raise TimeoutError(f"another GAIA process kept {self._path} locked")
            time.sleep(0.002)
        return self

    def __exit__(self, *_exc) -> None:
        os.close(self._fd)  # drops the lock


class WindowShare:
    """One request's place in a window that all of a model's slots share."""

    def __init__(self, folder: Path, *, chat: bool, tokens: int, window: int) -> None:
        self._folder = folder
        self._chat = chat
        self._tokens = max(0, min(tokens, window))
        self._window = window
        kind = "chat" if chat else "side"
        self._path = folder / f"{kind}-{self._tokens}-{os.getpid()}-{next(_count)}"
        self._fd: Optional[int] = None

    def try_enter(self) -> bool:
        """Take the place if there is room for it now.

        Raises:
            OSError: The folder can't be used.
        """
        self._folder.mkdir(parents=True, exist_ok=True)
        with _Guard(self._folder):
            # A chat takes its place before it has room, so no new side request
            # goes ahead of it.
            if self._chat:
                self._take()
            largest_chat, sides = self._look()
            if self._chat:
                room = not sides or self._tokens + sum(sides) <= self._window
            else:
                room = (
                    largest_chat is None
                    or largest_chat + sum(sides) + self._tokens <= self._window
                )
            if room:
                self._take()
            return room

    def leave(self) -> None:
        """Give the place back; harmless when none was taken."""
        if self._fd is None:
            return
        os.close(self._fd)
        self._fd = None
        try:
            self._path.unlink()
        except OSError:
            pass  # left unlocked, so the next look removes it

    def _take(self) -> None:
        if self._fd is not None:
            return
        self._fd = os.open(self._path, _OPEN_FLAGS | os.O_CREAT, 0o600)
        if not try_lock(self._fd):
            raise OSError(errno.EDEADLK, "could not lock", str(self._path))

    def _look(self) -> tuple[Optional[int], list[int]]:
        """The largest chat (they take turns on one slot) and every side request
        but this one; files whose process has ended are removed."""
        largest: Optional[int] = None
        sides: list[int] = []
        for path in list(self._folder.iterdir()):
            kind, _, rest = path.name.partition("-")
            if kind not in ("chat", "side") or path == self._path:
                continue
            if self._ended(path):
                continue
            tokens = int(rest.partition("-")[0])
            if kind == "chat":
                largest = max(largest or 0, tokens)
            else:
                sides.append(tokens)
        return largest, sides

    @staticmethod
    def _ended(path: Path) -> bool:
        try:
            fd = os.open(path, _OPEN_FLAGS)
        except FileNotFoundError:
            return True
        except OSError:
            return False  # can't tell: count it
        try:
            ended = try_lock(fd)
        finally:
            os.close(fd)
        if ended:
            try:
                path.unlink()
            except OSError:
                pass  # the next look removes it
        return ended
