# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Notice a model stream that has gone quiet, and end it.

A socket read timeout cannot tell a slow local prefill from a dead stream: both
send nothing. So a stream gets two limits on how long it may stay silent:

* **Before its first output chunk.** A local model is prefilling the prompt,
  which on a long document legitimately takes many minutes, so it gets the
  request budget (``request_budget_seconds()``). A hosted model prefills in
  seconds, so it gets the idle limit.
* **After its first output chunk**, any model gets the idle limit
  (``GAIA_LLM_STREAM_IDLE_TIMEOUT``, 120 s by default).

Silence is measured from the last *byte* received, not the last parsed chunk,
so a server that trickles keep-alives or a slow SSE frame is never cut off.

The stream is read on a worker thread and handed over through a queue, so the
consumer regains control on a stall (or on Stop) even while the socket read is
still blocked. The worker's reads wait in short slices, so once the stream is
abandoned it stops within one slice and closes its own connection, unless it
is drained instead (see :func:`watch_stream`).
"""

from __future__ import annotations

import contextvars
import queue
import threading
from dataclasses import dataclass
from typing import Callable, Iterable, Iterator, Optional, TypeVar

from gaia.llm.retry import (
    StreamCancelledError,
    StreamStalledError,
    current_cancel_check,
    stream_idle_timeout,
)
from gaia.logger import get_logger
from gaia.utils import awake_clock

T = TypeVar("T")

logger = get_logger(__name__)

#: Longest stretch between two checks of Stop, or of an abandoned reader's flag.
_POLL_INTERVAL = 0.25
#: Seconds the HTTP client's own read timeout runs past the stall limit, so the
#: watchdog, with its actionable message, is always the one that fires.
STREAM_READ_BACKSTOP = 30
#: Longest a stream left early is read on before it is cut off after all, so a
#: long reply cannot hold the model for minutes after Stop.
DRAIN_LIMIT_S = 60.0


@dataclass(frozen=True)
class StallLimits:
    """Seconds of silence a stream may have before it counts as stalled."""

    #: Before the first output chunk.
    first_output: float
    #: After it.
    idle: float
    #: The model is hosted (proxied by Lemonade), not run on this machine.
    remote: bool


def stall_limits(*, remote: bool, request_budget: float) -> StallLimits:
    """The limits for one stream; *request_budget* is the request's timeout."""
    idle = min(stream_idle_timeout(), float(request_budget))
    return StallLimits(
        first_output=idle if remote else float(request_budget),
        idle=idle,
        remote=remote,
    )


class ByteActivity:
    """When a stream last received anything, and how to cut it off.

    Times are read from *clock*, by default :func:`awake_clock.monotonic`, so
    time the PC spends asleep never counts as silence.
    """

    def __init__(self, clock: Optional[Callable[[], float]] = None):
        self.clock = clock or awake_clock.monotonic
        self.last = self.clock()
        self._aborted = threading.Event()

    def touch(self) -> None:
        self.last = self.clock()

    @property
    def aborted(self) -> bool:
        return self._aborted.is_set()

    def abort(self) -> None:
        """Make every read on this stream's connections give up.

        Readers wait on the socket in short slices and check this between
        them, because no cross-thread socket call wakes a blocked read on
        every OS (``shutdown`` does not on macOS). The reader then closes its
        own socket, so a descriptor is never freed under a read in flight.
        """
        self._aborted.set()


_ITEM, _ERROR, _DONE = "item", "error", "done"


def watch_stream(
    produce: Callable[[], Iterable[T]],
    *,
    limits: StallLimits,
    activity: ByteActivity,
    is_output: Callable[[T], bool],
    drain_on_abandon: bool = False,
    on_drain: Optional[Callable[[], Callable[[], None]]] = None,
) -> Iterator[T]:
    """Yield from ``produce()``, raising :class:`StreamStalledError` once it
    has been silent longer than *limits* allow, and
    :class:`StreamCancelledError` when Stop is pressed while it is silent.

    *activity* must be the one fed by the connection ``produce`` reads from;
    every item ``produce`` yields counts as activity too. Silence is measured
    on *activity*'s clock, so time the PC spends asleep is not counted.

    With *drain_on_abandon*, a stream the consumer leaves early (Stop, close,
    an exception) is read to its end on the worker thread instead of being cut
    off, for up to ``DRAIN_LIMIT_S``; a stalled one is still cut off.
    *on_drain* is called when such a drain starts and returns the callback that
    is run once it has ended.
    """
    handoff: "queue.Queue[tuple]" = queue.Queue()
    stop = threading.Event()
    drain_guard = threading.Lock()
    drain_ends: list = []
    worker_done = False
    cut_off_timer: Optional[threading.Timer] = None

    def run() -> None:
        nonlocal worker_done
        try:
            for item in produce():
                activity.touch()
                if not stop.is_set():
                    handoff.put((_ITEM, item))
                elif not drain_on_abandon:
                    return
        except BaseException as error:  # noqa: BLE001 - re-raised by the consumer
            handoff.put((_ERROR, error))
        else:
            handoff.put((_DONE, None))
        finally:
            with drain_guard:
                worker_done = True
                timer = cut_off_timer
                ends = list(drain_ends)
            if timer is not None:
                timer.cancel()
            for end in ends:
                end()

    context = contextvars.copy_context()
    worker = threading.Thread(
        target=context.run, args=(run,), name="gaia-model-stream", daemon=True
    )
    activity.touch()
    worker.start()
    is_cancelled = current_cancel_check()
    seen_output = False
    finished = False
    stalled = False
    clock = activity.clock
    try:
        while True:
            try:
                kind, value = handoff.get_nowait()
            except queue.Empty:
                if is_cancelled is not None and is_cancelled():
                    raise StreamCancelledError(
                        "Stopped while waiting for the model to respond."
                    ) from None
                limit = limits.idle if seen_output else limits.first_output
                remaining = limit - (clock() - activity.last)
                if remaining <= 0:
                    stalled = True
                    raise StreamStalledError(
                        limit=limit,
                        remote=limits.remote,
                        before_output=not seen_output,
                    ) from None
                try:
                    kind, value = handoff.get(timeout=min(remaining, _POLL_INTERVAL))
                except queue.Empty:
                    continue
            if kind == _ITEM:
                if not seen_output and is_output(value):
                    seen_output = True
                yield value
            elif kind == _ERROR:
                finished = True
                raise value
            else:
                finished = True
                return
    finally:
        stop.set()
        if not finished and worker.is_alive():
            if drain_on_abandon and not stalled:
                logger.info(
                    "Model stream left before its end; reading the rest so the "
                    "server is not cut off mid-reply"
                )
                if on_drain is not None:
                    end = on_drain()
                else:
                    end = None
                with drain_guard:
                    ended = worker_done
                    if not ended:
                        if end is not None:
                            drain_ends.append(end)
                        cut_off_timer = _cut_off_after(DRAIN_LIMIT_S, worker, activity)
                if ended and end is not None:
                    end()
            else:
                activity.abort()


def _cut_off_after(
    seconds: float, worker: threading.Thread, activity: ByteActivity
) -> threading.Timer:
    """Abort *activity* if *worker* is still reading it *seconds* from now."""

    def cut_off() -> None:
        if worker.is_alive():
            logger.warning(
                "Model stream still running %.0fs after it was left; cutting it off",
                seconds,
            )
            activity.abort()

    timer = threading.Timer(seconds, cut_off)
    timer.daemon = True
    timer.start()
    return timer
