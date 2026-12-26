# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One long-lived thread for Windows COM work.

Tool calls arrive on short-lived worker threads, but COM objects (audio
endpoints, UI Automation elements) belong to the thread that created them.
Each COM-backed provider runs its calls through a :class:`ComThread` so
those objects are always used where they were made.
"""

from __future__ import annotations

import queue
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any, Callable, Optional

from gaia.computer.errors import ComputerError
from gaia.logger import get_logger

logger = get_logger(__name__)

DEFAULT_TIMEOUT = 15.0


class ComThread:
    """Runs callables on a dedicated, COM-initialised thread."""

    def __init__(
        self, name: str = "gaia-computer-com", *, single_flight: bool = False
    ) -> None:
        self._single_flight = single_flight
        self._pending: Optional[Future] = None
        self._name = name
        self._queue: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()

    def _submit(self, fn: Callable[[], Any], future: Future) -> None:
        with self._lock:
            # A timed-out COM call can still be running. Do not grow a queue
            # or start replacement apartments behind a stalled shell extension.
            if self._pending is not None and not self._pending.done():
                raise ComputerError(
                    "The previous Windows request is still running. Try again shortly."
                )
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._loop, args=(self._queue,), name=self._name, daemon=True
                )
                self._thread.start()
            if self._single_flight:
                self._pending = future
                future.add_done_callback(self._finished)
            self._queue.put((fn, future))

    def _finished(self, future: Future) -> None:
        with self._lock:
            if self._pending is future:
                self._pending = None

    def _loop(self, jobs: queue.Queue) -> None:
        initialized = False
        try:
            while True:
                item = jobs.get()
                if item is None:
                    return
                fn, future = item
                if not future.set_running_or_notify_cancel():
                    continue
                if not initialized:
                    try:
                        import comtypes

                        comtypes.CoInitialize()
                        initialized = True
                    except Exception as exc:  # pylint: disable=broad-exception-caught
                        future.set_exception(
                            ComputerError(f"Windows COM initialization failed: {exc}")
                        )
                        continue
                try:
                    future.set_result(fn())
                except (
                    BaseException
                ) as e:  # noqa: BLE001 — handed to the caller's thread
                    future.set_exception(e)
                finally:
                    # Do not retain a private inventory while waiting for the next job.
                    del item, fn, future
        finally:
            if initialized:
                comtypes.CoUninitialize()

    def call(self, fn: Callable[[], Any], timeout: float = DEFAULT_TIMEOUT) -> Any:
        """Run *fn* on the COM thread and return its result.

        Raises :class:`ComputerError` when *fn* does not finish in *timeout*
        seconds: a hung app must not hang the agent.
        """
        if threading.current_thread() is self._thread:
            return fn()
        future: "Future[Any]" = Future()
        self._submit(fn, future)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as e:
            if future.done():
                return future.result()
            if not future.cancel():
                raise ComputerError(
                    "Windows timed out during an operation. It may still finish. "
                    "Check the result before repeating the action."
                ) from e
            raise ComputerError(
                f"Windows did not answer within {timeout:.0f} s. The app being read may "
                "be busy or not responding; try again, or try a different app."
            ) from e

    def close(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                self._queue.put(None)
                # A new worker must never consume the old worker's sentinel.
                self._queue = queue.Queue()
            self._thread = None


#: Shared by Windows providers except for the isolated app inventory.
COM = ComThread()
