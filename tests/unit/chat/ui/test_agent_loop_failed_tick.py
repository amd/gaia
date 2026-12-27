# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A background goal run that fails stops, and its goal says why (#5840).

A failed tick left its goals actionable, so the loop reran it at once until
the hourly budget was gone, and the goal sat at "queued" with no reason. On
the desktop app, where the flagship runs as a sidecar, every tick failed.
"""

import asyncio
import os
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import gaia.ui._chat_helpers as helpers
from gaia.agents.base.goal_store import GoalStore
from gaia.llm.lemonade_client import LemonadeServerDownError
from gaia.ui.agent_loop import AgentLoop, AgentTrigger
from gaia.ui.database import ChatDatabase


@pytest.fixture
def gaia_home(tmp_path):
    home = tmp_path / ".gaia"
    (home / "chat").mkdir(parents=True)
    (home / "chat" / "initialized").touch()
    with patch.dict(os.environ, {"GAIA_HOME": str(home)}):
        yield home


@pytest.fixture
def loop(gaia_home):
    db = ChatDatabase(":memory:")
    loop = AgentLoop()
    loop._db = db
    loop._app_state = SimpleNamespace(tunnel=None, session_locks={})
    yield loop
    db.close()


def _queued_goal():
    return GoalStore().create_goal("Tidy notes", "Sort my notes", source="user")


def _run_followup(loop, source="user_message_followup"):
    async def followup():
        loop._running_lock = asyncio.Lock()
        await loop._process_trigger(AgentTrigger(source, None))

    asyncio.run(followup())


def _pause_over(loop):
    """Skip the wait after a failed run, as if it had passed."""
    assert loop._next_run_at > time.monotonic()
    loop._next_run_at = 0.0


def _three_goals():
    store = GoalStore()
    return [
        store.create_goal(f"{p} goal", "Do it", source="user", priority=p)
        for p in ("high", "medium", "low")
    ]


def _sidecar_flagship(monkeypatch, relay):
    monkeypatch.setattr(
        helpers,
        "_agent_registry",
        SimpleNamespace(get=lambda _id: SimpleNamespace(is_sidecar=True)),
    )
    monkeypatch.setattr(helpers, "relay_one_prompt", relay)


def test_a_desktop_install_runs_the_tick_on_the_agent_binary(loop, monkeypatch):
    """The apps ship the agent as its own binary; goals run on it (#5840)."""
    goal = _queued_goal()
    prompts = []

    def relay(handler, prompt, **kwargs):
        prompts.append((prompt, kwargs["agent_type"]))
        # The agent called set_loop_state; the relay hands it to the loop.
        handler.loop_state_directive = {"directive": "idle", "reason": "done"}
        return "Sorted."

    _sidecar_flagship(monkeypatch, relay)
    _run_followup(loop)

    assert loop._calls_this_hour == 1
    [(prompt, agent_type)] = prompts
    assert "Tidy notes" in prompt and agent_type == "gaia"
    assert GoalStore().get_goal(goal.id).status != "failed"


def test_a_failed_tick_does_not_rerun_on_the_next_message(loop, monkeypatch):
    goal = _queued_goal()

    def fail(handler, prompt, **kwargs):
        raise RuntimeError("model server went away")

    _sidecar_flagship(monkeypatch, fail)
    _run_followup(loop)
    _run_followup(loop)

    assert loop._calls_this_hour == 1
    failed = GoalStore().get_goal(goal.id)
    assert failed.status == "failed"
    assert "model server went away" in failed.progress_notes


def test_a_failed_tick_leaves_the_goals_it_never_worked_on_queued(loop, monkeypatch):
    worked_on, *siblings = _three_goals()
    working = []

    def relay(handler, prompt, **kwargs):
        working.append(prompt)
        if len(working) == 1:
            raise RuntimeError("model server went away")
        handler.loop_state_directive = {"directive": "idle", "goal_outcome": "done"}
        return "Done."

    _sidecar_flagship(monkeypatch, relay)
    _run_followup(loop)

    assert len(working) == 1
    assert GoalStore().get_goal(worked_on.id).status == "failed"
    for goal in siblings:
        untouched = GoalStore().get_goal(goal.id)
        assert untouched.status == "queued"
        assert not untouched.progress_notes

    # Nothing runs right after a failure.
    _run_followup(loop)
    assert len(working) == 1

    # After the pause, the next goal runs with no one queueing it again.
    _pause_over(loop)
    _run_followup(loop)
    assert worked_on.title not in working[1]
    assert GoalStore().get_goal(siblings[0].id).status == "completed"
    assert GoalStore().get_goal(siblings[1].id).status == "queued"


@pytest.mark.parametrize(
    "outage",
    [
        helpers.ModelServerDownError("GAIA's model server isn't running."),
        LemonadeServerDownError("localhost:13305"),
    ],
    ids=["reported-by-the-agent", "before-the-agent-started"],
)
def test_an_outage_leaves_every_goal_queued(loop, monkeypatch, outage):
    first, *others = _three_goals()
    working = []
    server_up = False

    def relay(handler, prompt, **kwargs):
        working.append(prompt)
        if not server_up:
            raise outage
        handler.loop_state_directive = {"directive": "idle", "goal_outcome": "done"}
        return "Done."

    _sidecar_flagship(monkeypatch, relay)
    for tries in (1, 2):
        for _ in range(4):
            _run_followup(loop, "idle_tick")
        assert len(working) == tries
        assert first.title in working[-1]
        waiting = GoalStore().get_goal(first.id)
        assert waiting.status == "queued"
        assert str(outage) in waiting.progress_notes
        for goal in others:
            untouched = GoalStore().get_goal(goal.id)
            assert untouched.status == "queued"
            assert not untouched.progress_notes
        _pause_over(loop)

    server_up = True
    _run_followup(loop, "idle_tick")
    assert GoalStore().get_goal(first.id).status == "completed"
    assert [GoalStore().get_goal(g.id).status for g in others] == ["queued"] * 2


def test_ticks_that_queue_up_during_a_run_do_not_start_the_next_goal(loop, monkeypatch):
    first, *others = _three_goals()
    working = []

    async def consume():
        loop._trigger_queue = asyncio.Queue()
        loop._stop_event = asyncio.Event()
        loop._running_lock = asyncio.Lock()
        running = asyncio.get_running_loop()

        def relay(handler, prompt, **kwargs):
            working.append(prompt)
            for _ in range(3):
                running.call_soon_threadsafe(
                    loop._trigger_queue.put_nowait, AgentTrigger("idle_tick")
                )
            handler.loop_state_directive = {"directive": "idle", "goal_outcome": "done"}
            return "Done."

        _sidecar_flagship(monkeypatch, relay)
        loop._trigger_queue.put_nowait(AgentTrigger("idle_tick"))
        consumer = asyncio.create_task(loop._loop())
        quiet = 0
        deadline = time.monotonic() + 30
        while quiet < 5 and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
            busy = loop._running_lock.locked() or not loop._trigger_queue.empty()
            quiet = 0 if busy or not working else quiet + 1
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(consume())

    assert len(working) == 1
    assert GoalStore().get_goal(first.id).status == "completed"
    assert [GoalStore().get_goal(g.id).status for g in others] == ["queued"] * 2


def test_dropping_queued_ticks_keeps_the_other_triggers(loop):
    for source in ("idle_tick", "user_message_followup", "idle_tick", "scheduled_wake"):
        loop._trigger_queue.put_nowait(AgentTrigger(source))

    loop._drop_queued_ticks()

    left = [loop._trigger_queue.get_nowait().source for _ in range(2)]
    assert left == ["user_message_followup", "scheduled_wake"]
    assert loop._trigger_queue.empty()


def test_a_failure_keeps_the_progress_an_earlier_run_recorded(loop, monkeypatch):
    goal = _queued_goal()
    GoalStore().update_goal_status(
        goal.id, "queued", progress_notes="Read 3 of 5 files."
    )

    def relay(handler, prompt, **kwargs):
        raise RuntimeError("the GAIA agent could not be started")

    _sidecar_flagship(monkeypatch, relay)
    _run_followup(loop)

    failed = GoalStore().get_goal(goal.id)
    assert failed.status == "failed"
    assert failed.progress_notes.startswith("Read 3 of 5 files.\n")
    assert "the GAIA agent could not be started" in failed.progress_notes
    assert "pip install" not in failed.progress_notes


def test_cancelled_goal_and_queued_sibling_survive_a_stopped_tick(loop, monkeypatch):
    cancelled = _queued_goal()
    queued = _queued_goal()

    def cancel(handler, prompt, **kwargs):
        GoalStore().cancel_goal(cancelled.id)
        assert loop.cancel_goal(cancelled.id) is True
        assert handler.cancelled.is_set()
        raise RuntimeError("the request was cancelled")

    _sidecar_flagship(monkeypatch, cancel)
    _run_followup(loop)

    assert GoalStore().get_goal(cancelled.id).status == "cancelled"
    assert GoalStore().get_goal(queued.id).status == "queued"


@pytest.mark.parametrize(
    "args, directive",
    [
        ({"state": "scheduled", "wake_in_seconds": 5}, ("scheduled", 30)),
        ({"state": "paused", "reason": "need input"}, ("paused", 0)),
        ({"state": "nonsense"}, ("idle", 0)),
    ],
)
def test_a_relayed_set_loop_state_reaches_the_loop(args, directive):
    """Relayed, set_loop_state runs on the sidecar's console, so the relay
    hands its call to the tick's handler, checked as the tool checks it."""
    from gaia.ui.sidecar.relay import _loop_state_directive

    got = _loop_state_directive(args)
    assert (got["directive"], got["wake_in_seconds"]) == directive
