# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Document indexing is bounded: in parallelism, by progress, and by Cancel.

Indexing a big PDF can extract and embed for many minutes. It must not take
over the event loop's shared thread pool (the chat stream loop needs it), only
a few documents index at once, a small upload never waits behind big ones,
Cancel stops the work, and an index that stops making progress ends with an
error while one that keeps moving runs to the end.
"""

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gaia.ui import _chat_helpers as helpers

pytestmark = pytest.mark.asyncio


class _SlowRag:
    """Indexes in steps, reporting progress like RAGSDK.index_document."""

    steps = 40
    step_seconds = 0.05
    elapsed = 0.0
    # Set to an event to go silent after the first step until it is set.
    stall = None
    # Paths that wait on this event before their first step (big documents).
    hold = None
    hold_suffix = "big.pdf"

    def __init__(self, _config):
        pass

    def index_document(self, path, progress_callback=None, heartbeat=None):
        cls = type(self)
        with cls.lock:
            cls.running += 1
            cls.peak = max(cls.peak, cls.running)
            cls.threads.append(threading.current_thread().name)
            cls.started.set()
        try:
            if cls.hold is not None and path.endswith(cls.hold_suffix):
                cls.hold.wait(10)
            for done in range(cls.steps):
                time.sleep(cls.step_seconds)
                cls.elapsed = (done + 1) * cls.step_seconds
                if done == 1 and cls.stall is not None:
                    cls.stall.wait(10)
                try:
                    if heartbeat is not None:
                        heartbeat()
                    if progress_callback is not None:
                        progress_callback(done, cls.steps)
                except BaseException:
                    cls.stopped_early += 1
                    raise
            return {"success": True, "num_chunks": cls.steps}
        finally:
            with cls.lock:
                cls.running -= 1


@pytest.fixture
def slow_rag(tmp_path):
    rag = type(
        "Rag",
        (_SlowRag,),
        {
            "running": 0,
            "peak": 0,
            "stopped_early": 0,
            "threads": [],
            "lock": threading.Lock(),
            "started": threading.Event(),
        },
    )
    doc = tmp_path / "doc.pdf"
    doc.write_bytes(b"%PDF-1.4")
    with patch("gaia.rag.sdk.RAGSDK", rag):
        yield rag, doc


async def _until_idle(rag):
    for _ in range(60):
        if rag.running == 0:
            return
        await asyncio.sleep(0.05)


async def test_only_a_few_documents_index_at_once_off_the_shared_pool(slow_rag):
    rag, doc = slow_rag
    rag.steps = 4

    counts = await asyncio.gather(*(helpers._index_document(doc) for _ in range(6)))

    assert counts == [4] * 6
    assert rag.peak <= 2
    assert all(name.startswith("gaia-index") for name in rag.threads)


async def test_cancel_stops_the_work(slow_rag):
    rag, doc = slow_rag
    rag.hold = threading.Event()
    rag.hold_suffix = doc.name
    task = asyncio.create_task(helpers._index_document(doc))
    try:
        assert await asyncio.to_thread(rag.started.wait, 5), "index did not start"
    finally:
        task.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            rag.hold.set()
            await _until_idle(rag)

    assert rag.running == 0, "the index kept running after Cancel"
    assert rag.stopped_early == 1


async def test_a_large_document_that_keeps_moving_is_not_stopped(slow_rag):
    rag, doc = slow_rag
    # Count only indexing time. Model discovery and worker scheduling on a
    # busy runner can take longer than the entire simulated document.
    rag.steps = 60
    clock = SimpleNamespace(monotonic=lambda: rag.elapsed, time=time.time)
    with (
        patch.object(helpers, "_INDEX_TIMEOUT_S", 1.5),
        patch.object(helpers, "_time", clock),
    ):
        assert await asyncio.wait_for(helpers._index_document(doc), 20) == 60
        assert rag.elapsed > helpers._INDEX_TIMEOUT_S


async def test_a_stalled_index_ends_with_an_error_and_stops(slow_rag):
    rag, doc = slow_rag
    rag.stall = threading.Event()
    # Setup before the indexer starts can outlast a short limit on a slow
    # runner, so the limit drops only once the indexer is running.
    with patch.object(helpers, "_INDEX_TIMEOUT_S", 60):
        task = asyncio.create_task(helpers._index_document(doc))
        try:
            assert await asyncio.to_thread(rag.started.wait, 5), "index did not start"
            with patch.object(helpers, "_INDEX_TIMEOUT_S", 0.3):
                with pytest.raises(RuntimeError, match="no progress"):
                    await asyncio.wait_for(task, 5)
        finally:
            rag.stall.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await _until_idle(rag)

    assert rag.running == 0
    assert rag.stopped_early == 1


async def test_a_small_upload_does_not_wait_behind_big_documents(slow_rag, tmp_path):
    rag, small = slow_rag
    rag.steps = 2
    rag.hold = threading.Event()
    big = tmp_path / "big.pdf"
    big.write_bytes(b"%PDF-1.4" + b"x" * 200)
    try:
        with patch.object(helpers, "_INDEX_SMALL_FILE_BYTES", 100):
            bigs = [asyncio.create_task(helpers._index_document(big)) for _ in range(3)]
            await asyncio.sleep(0.2)
            assert await asyncio.wait_for(helpers._index_document(small), 3) == 2
    finally:
        rag.hold.set()
    assert await asyncio.gather(*bigs) == [2, 2, 2]


async def test_time_waiting_for_a_worker_does_not_count(slow_rag):
    rag, doc = slow_rag
    # The watchdog reads a clock only this test moves, so a slow runner can't
    # trip it and the time spent in line is exactly what the test sets.
    clock = {"now": 0.0}
    release = threading.Event()
    beats = threading.Semaphore(0)

    def index_until_released(self, path, progress_callback=None, heartbeat=None):
        seen = None
        while not release.is_set():
            now = clock["now"]
            heartbeat()
            if now != seen:
                seen = now
                beats.release()
            time.sleep(0.005)
        return {"success": True, "num_chunks": 1}

    rag.index_document = index_until_released
    fake_time = SimpleNamespace(monotonic=lambda: clock["now"], time=time.time)
    with (
        patch.object(helpers, "_INDEX_TIMEOUT_S", 1.0),
        patch.object(helpers, "_time", fake_time),
    ):
        indexing = asyncio.gather(*(helpers._index_document(doc) for _ in range(4)))
        try:
            # Two documents take the workers; the other two wait in line.
            for _ in range(2):
                assert await asyncio.to_thread(beats.acquire, timeout=5)
            clock["now"] = 10 * helpers._INDEX_TIMEOUT_S
            # Hold the loop until both running documents report at the new
            # time, so no watchdog check reads their old progress as a stall.
            for _ in range(2):
                assert beats.acquire(timeout=5)
            await asyncio.sleep(3 * helpers._INDEX_POLL_S)
        finally:
            release.set()
        counts = await asyncio.wait_for(indexing, 10)
    assert counts == [1] * 4


async def test_waiting_in_line_for_the_embedder_counts_as_progress(slow_rag):
    from gaia.daemon import broker_client

    class _Clock:
        def __init__(self):
            self.now = 0.0

        def monotonic(self):
            return self.now

        def advance(self, seconds):
            self.now += seconds

        def __getattr__(self, name):
            return getattr(time, name)

    rag, doc = slow_rag
    rag.steps = 1
    real_index = rag.index_document
    clock = _Clock()

    def index_after_a_long_queue(self, path, progress_callback=None, heartbeat=None):
        # Advance well past the logical watchdog window. Each queue beat must
        # reset it; real sleeps only give the polling loop opportunities to run.
        for _ in range(15):
            clock.advance(0.3)
            broker_client.notify_wait({"event": "queued", "scope": "daemon"})
            time.sleep(0.1)
        return real_index(self, path, progress_callback, heartbeat)

    rag.index_document = index_after_a_long_queue
    with (
        patch.object(helpers, "_INDEX_TIMEOUT_S", 0.4),
        patch.object(helpers, "_time", clock),
    ):
        assert await asyncio.wait_for(helpers._index_document(doc), 10) == 1


async def test_cancel_reaches_an_index_waiting_in_line_for_the_model(slow_rag):
    from gaia.daemon import broker_client

    rag, doc = slow_rag
    left_the_queue = threading.Event()

    def queued_until_cancelled(self, path, progress_callback=None, heartbeat=None):
        # A broker wait: it reports and checks its cancel scope as it waits.
        try:
            rag.started.set()
            for _ in range(100):
                broker_client.notify_wait({"event": "queued", "scope": "daemon"})
                broker_client.check_cancelled("the model slot")
                time.sleep(0.05)
        finally:
            left_the_queue.set()
        return {"success": True, "num_chunks": 1}

    rag.index_document = queued_until_cancelled
    task = asyncio.create_task(helpers._index_document(doc))
    try:
        assert await asyncio.to_thread(rag.started.wait, 5), "index did not enter queue"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert await asyncio.to_thread(left_the_queue.wait, 1), "still waiting after Cancel"


@pytest.mark.parametrize("raw", ["nan", "inf", "-inf", "1e999", "0", "-5"])
async def test_index_timeout_rejects_unusable_values(monkeypatch, raw):
    monkeypatch.setenv("GAIA_INDEX_TIMEOUT", raw)
    with pytest.raises(ValueError, match="GAIA_INDEX_TIMEOUT.*finite positive number"):
        helpers._index_timeout_from_env()


async def test_index_timeout_reads_a_number_or_uses_the_default(monkeypatch):
    monkeypatch.setenv("GAIA_INDEX_TIMEOUT", " 1200 ")
    assert helpers._index_timeout_from_env() == 1200.0
    monkeypatch.delenv("GAIA_INDEX_TIMEOUT")
    assert helpers._index_timeout_from_env() == 600.0
