# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A background goal run that fails stops, and its goal says why (#5840).

A failed tick left its goals actionable, so the loop reran it at once until
the hourly budget was gone, and the goal sat at "queued" with no reason. On
the desktop app, where the flagship runs as a sidecar, every tick failed.
"""

import asyncio
import os
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import gaia.ui._chat_helpers as helpers
import gaia.ui.agent_loop as agent_loop
from gaia.agents.base.goal_store import GoalStore
from gaia.llm.lemonade_client import LemonadeServerDownError
from gaia.ui import spending
from gaia.ui.agent_loop import AgentLoop, AgentTrigger
from gaia.ui.database import ChatDatabase
from gaia.ui.turn_queue import turn_queue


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


def test_outages_keep_progress_until_an_ordinary_failure(loop, monkeypatch):
    store = GoalStore()
    goal = _queued_goal()
    progress = "Opened notes.\nRead 3 of 5 files."
    store.update_goal_status(goal.id, "queued", progress_notes=progress)
    errors = iter(
        [
            helpers.ModelServerDownError("Server unavailable.\n\nReport 1"),
            helpers.ModelServerDownError("Server unavailable.\n\nReport 2"),
            RuntimeError("Could not read file 4."),
        ]
    )

    def relay(handler, prompt, **kwargs):
        raise next(errors)

    _sidecar_flagship(monkeypatch, relay)
    for report in (1, 2):
        _run_followup(loop)
        waiting = store.get_goal(goal.id)
        assert waiting.status == "queued"
        assert waiting.progress_notes.startswith(progress + "\n")
        assert waiting.progress_notes.count("Waiting for the model server:") == 1
        assert waiting.progress_notes.count("Report ") == 1
        assert f"Report {report}" in waiting.progress_notes
        _pause_over(loop)

    _run_followup(loop)
    failed = store.get_goal(goal.id)
    assert failed.status == "failed"
    assert failed.progress_notes == (
        f"{progress}\nThe background run failed: Could not read file 4."
    )


@pytest.mark.parametrize("outage", [True, False])
def test_error_keeps_progress_updated_during_the_run(loop, monkeypatch, outage):
    store = GoalStore()
    goal = _queued_goal()

    def relay(handler, prompt, **kwargs):
        store.update_goal_status(goal.id, "in_progress", progress_notes="Read file 4.")
        if outage:
            raise helpers.ModelServerDownError("Server unavailable.")
        raise RuntimeError("Unable to read file 5.")

    _sidecar_flagship(monkeypatch, relay)
    _run_followup(loop)
    current = store.get_goal(goal.id)
    if outage:
        assert current.status == "in_progress"
        assert current.progress_notes == "Read file 4."
    else:
        assert current.status == "failed"
        assert current.progress_notes == (
            "Read file 4.\nThe background run failed: Unable to read file 5."
        )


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


def test_skipped_followup_leaves_an_independent_idle_tick_due(loop, monkeypatch):
    goal = _queued_goal()
    chat = loop._db.create_session(private=True)
    sources, seen = [], []

    def relay(handler, prompt, **kwargs):
        seen.append(sources[-1])
        handler.loop_state_directive = {"directive": "idle", "goal_outcome": "done"}
        return "Done."

    async def consume():
        loop._running_lock = asyncio.Lock()
        loop._stop_event = asyncio.Event()
        process = loop._process_trigger

        async def until_marker(trigger):
            if trigger.source == "scheduled_wake":
                loop._stop_event.set()
                return
            sources.append(trigger.source)
            await process(trigger)

        monkeypatch.setattr(loop, "_process_trigger", until_marker)
        loop.notify_user_message(chat["id"])
        loop._trigger_queue.put_nowait(AgentTrigger("idle_tick"))
        loop._trigger_queue.put_nowait(AgentTrigger("scheduled_wake"))
        await asyncio.wait_for(loop._loop(), timeout=5)

    _sidecar_flagship(monkeypatch, relay)
    asyncio.run(consume())
    assert seen == ["idle_tick"]
    assert GoalStore().get_goal(goal.id).status == "completed"


@pytest.mark.parametrize(
    "error, expected",
    [(TimeoutError(), "failed"), (helpers.ModelServerDownError(), "queued")],
)
def test_an_error_without_text_still_pauses_the_queue(
    loop, monkeypatch, error, expected
):
    first, *siblings = _three_goals()

    def relay(handler, prompt, **kwargs):
        raise error

    _sidecar_flagship(monkeypatch, relay)
    _run_followup(loop)
    _run_followup(loop)

    store = GoalStore()
    goal = store.get_goal(first.id)
    assert goal.status == expected
    assert goal.attempts == 0
    assert goal.progress_notes
    assert loop._calls_this_hour == 1
    assert [store.get_goal(g.id) for g in siblings] == siblings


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


@pytest.mark.parametrize(
    "failure",
    [helpers.ModelServerDownError("Server unavailable."), RuntimeError("Run failed.")],
    ids=["outage", "failed"],
)
def test_cancel_after_worker_finishes_beats_error_settlement(
    loop, monkeypatch, failure
):
    store = GoalStore()
    first, *others = _three_goals()
    save = loop._db.add_message

    def cancel_during_save(*args, **kwargs):
        # The API can commit a cancellation after the worker stops listening.
        result = save(*args, **kwargs)
        if kwargs.get("role") == "autonomous":
            store.cancel_goal(first.id)
            loop.cancel_goal(first.id)
        return result

    def relay(handler, prompt, **kwargs):
        raise failure

    monkeypatch.setattr(loop._db, "add_message", cancel_during_save)
    _sidecar_flagship(monkeypatch, relay)
    _run_followup(loop)

    cancelled = store.get_goal(first.id)
    assert cancelled.status == "cancelled"
    assert not cancelled.progress_notes
    assert store.get_actionable_goals() == others


@pytest.mark.parametrize("cancel_first", [True, False])
def test_cancellation_while_waiting_for_a_chat(loop, monkeypatch, cancel_first):
    first, second, last = _three_goals()
    cancelled = first if cancel_first else second
    store = GoalStore()
    prompts = []

    def relay(handler, prompt, **kwargs):
        prompts.append(prompt)
        handler.loop_state_directive = {"directive": "idle", "goal_outcome": "done"}
        return "Done."

    async def wait_for_chat():
        chat = loop._db.create_session()
        await turn_queue.acquire(chat["id"])
        try:
            trigger = AgentTrigger("user_message_followup", chat["id"])
            pending = asyncio.create_task(loop._run_step(trigger))
            await asyncio.sleep(0)
            assert not pending.done()
            store.cancel_goal(cancelled.id)
            loop.cancel_goal(cancelled.id)
            loop._trigger_queue.put_nowait(AgentTrigger("idle_tick"))
        finally:
            turn_queue.release()
        await asyncio.wait_for(pending, timeout=5)

    _sidecar_flagship(monkeypatch, relay)
    asyncio.run(wait_for_chat())
    assert not loop._active_goal_ticks
    assert store.get_goal(cancelled.id).status == "cancelled"
    if cancel_first:
        assert not prompts
        assert loop._calls_this_hour == 0
        assert loop._trigger_queue.get_nowait().source == "idle_tick"
        assert store.get_actionable_goals() == [second, last]
    else:
        assert len(prompts) == loop._calls_this_hour == 1
        assert first.title in prompts[0] and second.title not in prompts[0]
        assert store.get_goal(first.id).status == "completed"
        assert store.get_actionable_goals() == [last]


def test_recheck_cannot_consume_a_call_if_the_goal_store_becomes_busy(
    loop, monkeypatch
):
    goal = _queued_goal()
    read = GoalStore.get_actionable_goals

    def read_until_dispatch(store):
        if goal.id in loop._active_goal_ticks:
            raise sqlite3.OperationalError("database is locked")
        return read(store)

    monkeypatch.setattr(GoalStore, "get_actionable_goals", read_until_dispatch)
    loop._trigger_queue.put_nowait(AgentTrigger("idle_tick"))
    _run_followup(loop)
    assert "database is locked" in loop.goal_store_error
    assert not loop._active_goal_ticks
    assert loop._calls_this_hour == 0
    assert loop._trigger_queue.get_nowait().source == "idle_tick"


def test_cancelling_a_sibling_does_not_mask_the_attempted_goals_failure(
    loop, monkeypatch
):
    first, sibling, last = _three_goals()
    store = GoalStore()

    def relay(handler, prompt, **kwargs):
        store.cancel_goal(sibling.id)
        loop.cancel_goal(sibling.id)
        raise RuntimeError("Could not finish the first goal.")

    _sidecar_flagship(monkeypatch, relay)
    _run_followup(loop)
    assert store.get_goal(sibling.id).status == "cancelled"
    assert store.get_goal(last.id) == last
    assert store.get_goal(first.id).status == "failed"
    _pause_over(loop)


@pytest.mark.parametrize(
    "cancel_first, preparation",
    [
        (True, "load_environment"),
        (True, "model_context_messages"),
        (True, "_chat_upload_paths"),
        (False, "load_environment"),
    ],
)
def test_cancellation_during_setup_records_only_a_real_attempt(
    loop, monkeypatch, cancel_first, preparation
):
    first, sibling, last = _three_goals()
    store = GoalStore()
    loop._db.set_setting("custom_model", "fireworks.glm-5p3-flash")
    loop._trigger_queue.put_nowait(AgentTrigger("idle_tick"))
    module = agent_loop if preparation == "load_environment" else helpers
    load = getattr(module, preparation)
    prompts = []

    def cancel_during_setup(*args, **kwargs):
        goal = first if cancel_first else sibling
        store.cancel_goal(goal.id)
        loop.cancel_goal(goal.id)
        return load(*args, **kwargs)

    def relay(handler, prompt, **kwargs):
        prompts.append(prompt)
        # A failed request still counts when the provider reported usage.
        kwargs["stats"].update(input_tokens=100, output_tokens=5)
        raise RuntimeError("Attempt failed.")

    monkeypatch.setattr(module, preparation, cancel_during_setup)
    _sidecar_flagship(monkeypatch, relay)
    _run_followup(loop)
    saved = loop._db._conn.execute(
        "SELECT content FROM messages WHERE role='autonomous'"
    ).fetchall()
    assert [row[0] for row in saved] == prompts
    assert store.get_goal(last.id) == last
    assert spending.month_report(loop._db)["turns"] == len(prompts)
    assert loop._calls_this_hour == len(prompts)
    if cancel_first:
        assert not prompts
        assert store.get_goal(first.id).status == "cancelled"
        assert store.get_goal(sibling.id) == sibling
        assert loop._trigger_queue.get_nowait().source == "idle_tick"
    else:
        [prompt] = prompts
        assert first.title in prompt
        assert sibling.title not in prompt and last.title not in prompt
        assert store.get_goal(sibling.id).status == "cancelled"
        assert store.get_goal(first.id).status == "failed"
        assert loop._trigger_queue.empty()
        _pause_over(loop)


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("limit", [1, 3])
def test_cancel_between_read_and_retry_update_wins(gaia_home, scheduled, limit):
    goal = _queued_goal()
    worker, user = GoalStore(), GoalStore()
    cancelled = []

    def cancel_at_write(sql):
        # SQLite starts the write transaction after the run reads the counter.
        if sql.startswith("BEGIN"):
            cancelled.append(user.cancel_goal(goal.id))

    conn = worker._get_conn()
    conn.set_trace_callback(cancel_at_write)
    try:
        if scheduled:
            worker.defer_goal(goal.id, 60, "Checking later.", max_check_backs=limit)
        else:
            worker.record_unfinished_run(
                goal.id, "Trying again.", max_tries=limit, first_wait_s=60
            )
        assert len(cancelled) == 1
        assert worker.get_goal(goal.id) == cancelled[0]
    finally:
        conn.set_trace_callback(None)
        worker.close()
        user.close()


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
