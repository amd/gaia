# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One long-lived thread for Windows COM work.

Tool calls arrive on short-lived worker threads, but COM objects (audio
endpoints, UI Automation elements) belong to the thread that created them.
Every COM-backed provider runs its calls through one :class:`ComThread` so
those objects are always used where they were made.
"""

from __future__ import annotations

import queue
import threading
from concurrent.futures import Future
from typing import Any, Callable, Optional

from gaia.computer.errors import ComputerError
from gaia.logger import get_logger

logger = get_logger(__name__)

DEFAULT_TIMEOUT = 15.0


class ComThread:
    """Runs callables on a dedicated, COM-initialised thread."""

    def __init__(self, name: str = "gaia-computer-com") -> None:
        self._name = name
        self._queue: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def _ensure(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._loop, name=self._name, daemon=True
            )
            self._thread.start()

    def _loop(self) -> None:
        import comtypes

        comtypes.CoInitialize()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    return
                fn, future = item
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(fn())
                except (
                    BaseException
                ) as e:  # noqa: BLE001 — handed to the caller's thread
                    future.set_exception(e)
        finally:
            comtypes.CoUninitialize()

    def call(self, fn: Callable[[], Any], timeout: float = DEFAULT_TIMEOUT) -> Any:
        """Run *fn* on the COM thread and return its result.

        Raises :class:`ComputerError` when *fn* does not finish in *timeout*
        seconds: a hung app must not hang the agent.
        """
        if threading.current_thread() is self._thread:
            return fn()
        self._ensure()
        future: "Future[Any]" = Future()
        self._queue.put((fn, future))
        try:
            return future.result(timeout=timeout)
        except TimeoutError as e:
            future.cancel()
            raise ComputerError(
                f"Windows did not answer within {timeout:.0f} s. The app being read may "
                "be busy or not responding; try again, or try a different app."
            ) from e

    def close(self) -> None:
        with self._lock:
            thread, self._thread = self._thread, None
        if thread is not None and thread.is_alive():
            self._queue.put(None)


#: Shared by every COM-backed Windows provider.
COM = ComThread()
