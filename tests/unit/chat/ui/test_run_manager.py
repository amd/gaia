# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for the per-session background chat-run registry (#1580).

These exercise ``RunManager``/``Run`` in isolation — no agent, no LLM, no
HTTP. The lifecycle coroutine is a stub that emits a few SSE strings, so we
can assert the registry's contract: runs outlive subscriber disconnects,
late subscribers get a full replay, completion closes subscribers and
deregisters the run, and overlapping starts are rejected.
"""

import asyncio
import threading

import pytest

from gaia.ui.run_manager import DONE, Run, RunManager


class _FakeHandler:
    """Minimal stand-in for SSEOutputHandler's cancel surface."""

    def __init__(self):
        import threading

        self.cancelled = threading.Event()
        self.relay_closed = False

    def close_active_relay_response(self):
        self.relay_closed = True


async def _drain(q: asyncio.Queue) -> list:
    """Drain a subscriber queue up to (and excluding) the DONE sentinel."""
    out = []
    while True:
        item = await q.get()
        if item is DONE:
            break
        out.append(item)
    return out


def _data_lines(frames: list) -> list:
    return [frame.split("\n", 1)[0] for frame in frames]


async def test_settings_refresh_waits_for_every_active_turn_and_blocks_reuse():
    mgr = RunManager()
    first, second = asyncio.Event(), asyncio.Event()
    started = threading.Event()
    allow_stop = threading.Event()
    calls = []

    def stop():
        started.set()
        assert allow_stop.wait(timeout=10)
        calls.append("stopped")

    a = mgr.start("a", lambda run: first.wait())
    b = mgr.start("b", lambda run: second.wait())
    await mgr.refresh_when_idle(lambda: calls.append("outdated"))
    await mgr.refresh_when_idle(stop)
    first.set()
    await a.task
    assert not started.is_set() and not calls
    second.set()
    assert await asyncio.to_thread(started.wait, 5)

    async def next_turn(run):
        calls.append("next")

    c = mgr.start("c", next_turn)
    await asyncio.sleep(0)
    assert not calls
    allow_stop.set()
    await asyncio.gather(b.task, c.task)
    assert calls == ["stopped", "next"]


async def test_run_completes_and_deregisters():
    mgr = RunManager()

    async def lifecycle(run: Run):
        run.handler = _FakeHandler()
        run.emit("data: a\n\n")
        run.emit("data: b\n\n")

    run = mgr.start("sess-1", lifecycle)
    assert mgr.is_running("sess-1")
    assert "sess-1" in mgr.active_sessions()

    q = run.subscribe()
    events = await _drain(q)

    assert events == ["data: a\n\n", "data: b\n\n"]
    await run.task  # ensure the lifecycle's finally has run
    assert not mgr.is_running("sess-1")
    assert run.done.is_set()


async def test_run_survives_subscriber_disconnect():
    """A run keeps emitting + completing after its only subscriber detaches."""
    mgr = RunManager()
    gate = asyncio.Event()

    async def lifecycle(run: Run):
        run.emit("data: first\n\n")
        await gate.wait()  # hold until the test detaches the subscriber
        run.emit("data: after-disconnect\n\n")

    run = mgr.start("sess-2", lifecycle)
    q = run.subscribe()
    assert await q.get() == "data: first\n\n"

    # Simulate the browser navigating away: drop the subscriber mid-run.
    run.unsubscribe(q)
    assert run.subscribers == []

    # The run must continue and finish regardless.
    gate.set()
    await run.task
    assert run.done.is_set()
    assert not mgr.is_running("sess-2")
    # The post-disconnect event still landed in the replay buffer.
    assert "data: after-disconnect\n\n" in run.buffer


async def test_late_subscriber_gets_full_replay():
    """Attaching after events were emitted replays history then live events."""
    mgr = RunManager()
    emitted_two = asyncio.Event()
    release = asyncio.Event()

    async def lifecycle(run: Run):
        run.emit("data: 1\n\n")
        run.emit("data: 2\n\n")
        emitted_two.set()
        await release.wait()
        run.emit("data: 3\n\n")

    run = mgr.start("sess-3", lifecycle)
    await emitted_two.wait()

    # Attach late — should replay 1 & 2, then receive live 3.
    q = run.subscribe()
    release.set()
    events = await _drain(q)

    # Replayed frames come back padded so the browser flushes them at once.
    assert _data_lines(events) == ["data: 1", "data: 2", "data: 3"]
    await run.task


async def test_subscribe_after_done_terminates_immediately():
    mgr = RunManager()

    async def lifecycle(run: Run):
        run.emit("data: only\n\n")

    run = mgr.start("sess-4", lifecycle)
    await run.task  # run fully finished before anyone subscribes

    q = run.subscribe()
    events = await _drain(q)
    assert _data_lines(events) == ["data: only"]
    # No lingering registration for a finished run.
    assert run.subscribers == []


async def test_overlapping_start_raises():
    mgr = RunManager()
    release = asyncio.Event()

    async def lifecycle(run: Run):
        await release.wait()

    mgr.start("sess-5", lifecycle)
    with pytest.raises(RuntimeError):
        mgr.start("sess-5", lifecycle)

    release.set()


async def test_cancel_sets_handler_flag():
    mgr = RunManager()
    started = asyncio.Event()
    release = asyncio.Event()

    async def lifecycle(run: Run):
        run.handler = _FakeHandler()
        started.set()
        await release.wait()

    run = mgr.start("sess-6", lifecycle)
    await started.wait()

    assert mgr.cancel("sess-6") is True
    assert run.handler.cancelled.is_set()
    assert run.handler.relay_closed

    release.set()
    await run.task

    # Cancelling an unknown / finished session is a safe no-op.
    assert mgr.cancel("nope") is False


async def test_active_sessions_reflects_lifecycle():
    mgr = RunManager()
    release = asyncio.Event()

    async def lifecycle(run: Run):
        await release.wait()

    mgr.start("a", lifecycle)
    mgr.start("b", lifecycle)
    assert set(mgr.active_sessions()) == {"a", "b"}

    release.set()
    await asyncio.gather(*(r.task for r in [mgr.get("a"), mgr.get("b")] if r))
    assert mgr.active_sessions() == []


async def test_resolved_permission_is_dropped_from_replay_and_notified_live():
    """Answering a prompt drops it from replay so reloads don't resurrect it."""
    import json

    mgr = RunManager()
    ready = asyncio.Event()
    release = asyncio.Event()

    async def lifecycle(run: Run):
        run.emit(
            f'data: {json.dumps({"type": "tool_start", "tool": "run_shell_command"})}\n\n'
        )
        run.emit(
            f'data: {json.dumps({"type": "permission_request", "tool": "run_shell_command", "confirm_id": "c-1"})}\n\n'
        )
        ready.set()
        await release.wait()

    run = mgr.start("sess-perm", lifecycle)
    await ready.wait()

    live = run.subscribe()
    # Drain the initial replay on the live subscriber.
    assert json.loads((await live.get()).split("\n", 1)[0][6:])["type"] == "tool_start"
    assert (
        json.loads((await live.get()).split("\n", 1)[0][6:])["type"]
        == "permission_request"
    )

    run.resolve_permission("c-1", approved=True)
    # Duplicate resolution (e.g. from handler queue after route) is deduplicated.
    run.resolve_permission("c-1", approved=True)

    # Live subscriber receives permission_resolved once.
    live_ev = json.loads((await live.get()).split("\n", 1)[0][6:])
    assert live_ev == {
        "type": "permission_resolved",
        "confirm_id": "c-1",
        "approved": True,
    }
    assert live.empty()

    # Re-attaching client sees tool_start only, never the resolved permission_request.
    reattached = run.subscribe()
    release.set()
    events = [json.loads(line[6:]) for line in _data_lines(await _drain(reattached))]
    assert [e["type"] for e in events] == ["tool_start"]
    await run.task


async def test_resolving_one_permission_keeps_another_pending():
    """Dropping confirm_id c-1 leaves a newer confirm_id c-2 intact."""
    import json

    mgr = RunManager()
    ready = asyncio.Event()
    release = asyncio.Event()

    async def lifecycle(run: Run):
        run.emit(
            f'data: {json.dumps({"type": "permission_request", "tool": "write_file", "confirm_id": "c-1"})}\n\n'
        )
        run.resolve_permission("c-1", approved=True)
        run.emit(
            f'data: {json.dumps({"type": "permission_request", "tool": "run_shell_command", "confirm_id": "c-2"})}\n\n'
        )
        ready.set()
        await release.wait()

    run = mgr.start("sess-perm-2", lifecycle)
    await ready.wait()

    reattached = run.subscribe()
    release.set()
    events = [json.loads(line[6:]) for line in _data_lines(await _drain(reattached))]
    assert [e.get("confirm_id") for e in events] == ["c-2"]
    await run.task
