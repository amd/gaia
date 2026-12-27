# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A blocking call a tool can walk away from when the user presses Stop."""

import logging
import threading
import time

import pytest

from gaia.tool_cancellation import (
    AbandonedWorkerLogFilter,
    ToolCancelled,
    run_cancellable,
    set_tool_cancel_event,
    tool_cancelled,
)


@pytest.fixture
def cancel():
    event = threading.Event()
    set_tool_cancel_event(event)
    yield event
    set_tool_cancel_event(None)


def test_with_no_cancellation_it_is_a_plain_call():
    assert (
        run_cancellable(lambda: threading.current_thread())
        is threading.current_thread()
    )


def test_the_result_comes_back(cancel):
    assert run_cancellable(lambda: 42) == 42


def test_an_error_comes_back_as_itself(cancel):
    def fail():
        raise ValueError("bad input")

    with pytest.raises(ValueError, match="bad input"):
        run_cancellable(fail)


def test_stop_abandons_the_call_at_once(cancel):
    release = threading.Event()

    def blocked():
        cancel.set()
        release.wait(30)

    started = time.monotonic()
    try:
        with pytest.raises(ToolCancelled):
            run_cancellable(blocked)
    finally:
        release.set()

    assert time.monotonic() - started < 5


def test_already_cancelled_skips_starting_work(cancel):
    cancel.set()
    ran = []

    with pytest.raises(ToolCancelled):
        run_cancellable(lambda: ran.append(True))

    assert ran == []


def test_abandoned_worker_inherits_cancel_event_for_log_filter(cancel):
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Capture()
    handler.addFilter(AbandonedWorkerLogFilter())
    logger = logging.getLogger("gaia.test.run_cancellable")
    logger.setLevel(logging.INFO)
    logger.handlers = [handler]
    logger.propagate = False

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    seen_cancelled = []

    def blocked():
        started.set()
        release.wait(5)
        seen_cancelled.append(tool_cancelled())
        logger.info("should be dropped by AbandonedWorkerLogFilter")
        finished.set()

    def trigger_cancel():
        started.wait(5)
        cancel.set()

    canceller = threading.Thread(target=trigger_cancel, daemon=True)
    canceller.start()
    try:
        with pytest.raises(ToolCancelled):
            run_cancellable(blocked, poll_seconds=0.02)
    finally:
        release.set()
        canceller.join(timeout=5)
        assert finished.wait(timeout=5)
        logger.handlers.clear()

    assert seen_cancelled == [True]
    assert records == []
