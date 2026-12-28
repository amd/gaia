# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A goal that can't be done stops, says why, and its runs are paid for (#7995).

A goal whose file did not exist was run again every minute on the cloud model
(17 times in 16 minutes), stayed "Queued" forever, and none of those runs
counted toward the monthly spending limit.
"""

import asyncio
import os
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import gaia.ui._chat_helpers as helpers
from gaia.agents.base.goal_store import GoalStore
from gaia.ui import spending
from gaia.ui.agent_loop import (
    GOAL_MAX_CHECK_BACKS,
    GOAL_MAX_TRIES,
    AgentLoop,
    AgentTrigger,
)
from gaia.ui.database import ChatDatabase

FLASH = "fireworks.glm-5p3-flash"
MISSING = r"Not found: Q:\no-such-drive\plan-b2.txt"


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
    db.set_setting("custom_model", FLASH)
    loop = AgentLoop()
    loop._db = db
    loop._app_state = SimpleNamespace(tunnel=None, session_locks={})
    yield loop
    db.close()


def _goal():
    return GoalStore().create_goal(
        r"Summarize Q:\no-such-drive\plan-b2.txt",
        "Open that exact path and summarize it.",
        source="user",
    )


def _tick(loop):
    async def run():
        loop._running_lock = asyncio.Lock()
        await loop._process_trigger(AgentTrigger("idle_tick", None))

    asyncio.run(run())


def _due_now(goal_id):
    """Skip the wait before the next try, as if it had passed."""
    store = GoalStore()
    with store._lock:
        store._get_conn().execute(
            "UPDATE goals SET retry_at = ? WHERE id = ?", (time.time() - 1, goal_id)
        )
        store._get_conn().commit()


def _sidecar(monkeypatch, answer=MISSING, directive=None):
    runs = []

    def relay(handler, prompt, **kwargs):
        runs.append(prompt)
        if kwargs.get("stats") is not None:
            kwargs["stats"].update(input_tokens=12_000, output_tokens=400)
        if directive is not None:
            handler.loop_state_directive = directive
        return answer

    monkeypatch.setattr(
        helpers,
        "_agent_registry",
        SimpleNamespace(get=lambda _id: SimpleNamespace(is_sidecar=True)),
    )
    monkeypatch.setattr(helpers, "relay_one_prompt", relay)
    return runs


def test_an_unfinished_goal_waits_before_it_is_tried_again(loop, monkeypatch):
    goal = _goal()
    runs = _sidecar(monkeypatch)

    _tick(loop)
    _tick(loop)

    assert len(runs) == 1
    waiting = GoalStore().get_goal(goal.id)
    assert waiting.status == "queued"
    assert waiting.attempts == 1
    assert waiting.retry_at > time.time()
    assert MISSING in waiting.progress_notes


def test_a_goal_that_never_finishes_fails_with_the_reason(loop, monkeypatch):
    goal = _goal()
    runs = _sidecar(monkeypatch)

    for _ in range(GOAL_MAX_TRIES):
        _tick(loop)
        _due_now(goal.id)
    _tick(loop)

    assert len(runs) == GOAL_MAX_TRIES
    failed = GoalStore().get_goal(goal.id)
    assert failed.status == "failed"
    assert f"{GOAL_MAX_TRIES} tries" in failed.progress_notes
    assert MISSING in failed.progress_notes


def test_the_agent_can_fail_a_goal_it_cannot_do(loop, monkeypatch):
    goal = _goal()
    _sidecar(
        monkeypatch,
        directive={"directive": "idle", "reason": MISSING, "goal_outcome": "failed"},
    )

    _tick(loop)

    failed = GoalStore().get_goal(goal.id)
    assert failed.status == "failed"
    assert MISSING in failed.progress_notes


def test_the_agent_can_finish_a_goal(loop, monkeypatch):
    goal = _goal()
    _sidecar(
        monkeypatch,
        answer="Summarized.",
        directive={"directive": "idle", "reason": "done", "goal_outcome": "done"},
    )

    _tick(loop)

    assert GoalStore().get_goal(goal.id).status == "completed"


def test_checking_back_later_is_not_a_failed_try(loop, monkeypatch):
    goal = _goal()
    _sidecar(
        monkeypatch,
        answer="Build still running.",
        directive={
            "directive": "scheduled",
            "wake_in_seconds": 60,
            "reason": "waiting for the build",
        },
    )

    _tick(loop)

    held = GoalStore().get_goal(goal.id)
    assert held.status == "queued" and held.attempts == 0
    assert held.check_backs == 1
    assert time.time() + 50 < held.retry_at < time.time() + 70


CHECK_BACK = {
    "directive": "scheduled",
    "wake_in_seconds": 60,
    "reason": "the export is still running",
}


def test_a_goal_that_only_checks_back_is_marked_stalled(loop, monkeypatch):
    # #8171: on a local model, or with no spending limit, only the hourly cap
    # stopped a goal that checked back forever.
    goal = _goal()
    runs = _sidecar(monkeypatch, answer="Still running.", directive=CHECK_BACK)

    for _ in range(GOAL_MAX_CHECK_BACKS):
        _tick(loop)
        _due_now(goal.id)
    _tick(loop)

    assert len(runs) == GOAL_MAX_CHECK_BACKS
    stalled = GoalStore().get_goal(goal.id)
    assert stalled.status == "failed"
    assert stalled.progress_notes.startswith("Stalled:")
    assert f"{GOAL_MAX_CHECK_BACKS} times in a row" in stalled.progress_notes
    assert "the export is still running" in stalled.progress_notes


def test_an_unfinished_run_ends_a_run_of_check_backs(gaia_home):
    store = GoalStore()
    goal = _goal()
    for _ in range(GOAL_MAX_CHECK_BACKS - 1):
        store.defer_goal(goal.id, 0, "waiting", max_check_backs=GOAL_MAX_CHECK_BACKS)

    store.record_unfinished_run(goal.id, "no answer", max_tries=3, first_wait_s=0)
    store.defer_goal(goal.id, 0, "waiting", max_check_backs=GOAL_MAX_CHECK_BACKS)

    held = store.get_goal(goal.id)
    assert held.status == "queued" and held.check_backs == 1


def test_queueing_a_stalled_goal_again_gives_it_its_check_backs_back(gaia_home):
    store = GoalStore()
    goal = _goal()
    for _ in range(GOAL_MAX_CHECK_BACKS):
        store.defer_goal(goal.id, 0, "waiting", max_check_backs=GOAL_MAX_CHECK_BACKS)
    assert store.get_goal(goal.id).status == "failed"

    requeued = store.update_goal_status(goal.id, "queued")

    assert requeued.check_backs == 0 and requeued.retry_at is None


def test_a_run_that_times_out_counts_as_a_try_and_says_so(loop, monkeypatch):
    import gaia.ui.agent_loop as agent_loop_mod

    goal = _goal()
    monkeypatch.setattr(agent_loop_mod, "_TICK_TIMEOUT", 0.3)

    def slow_relay(handler, prompt, **kwargs):
        time.sleep(0.6)
        return "late"

    monkeypatch.setattr(
        helpers,
        "_agent_registry",
        SimpleNamespace(get=lambda _id: SimpleNamespace(is_sidecar=True)),
    )
    monkeypatch.setattr(helpers, "relay_one_prompt", slow_relay)

    _tick(loop)

    waiting = GoalStore().get_goal(goal.id)
    assert waiting.status == "queued" and waiting.attempts == 1
    assert "timed out after 0.3 seconds" in waiting.progress_notes


def test_a_goal_run_counts_toward_cloud_spending(loop, monkeypatch):
    _goal()
    _sidecar(monkeypatch)

    _tick(loop)

    report = spending.month_report(loop._db)
    assert report["turns"] == 1
    [row] = report["by_model"]
    assert row["model"] == FLASH and row["usd"] > 0


def test_a_reached_limit_stops_goal_runs_and_says_so(loop, monkeypatch):
    goal = _goal()
    progress = "Read 3 of 5 files."
    GoalStore().update_goal_status(goal.id, "queued", progress_notes=progress)
    runs = _sidecar(monkeypatch)
    spending.set_limit(loop._db, 0.01)
    spending.record_turn(
        loop._db, FLASH, {"input_tokens": 1_000_000, "output_tokens": 100_000}
    )

    _tick(loop)
    _tick(loop)

    assert runs == []
    assert loop._calls_this_hour == 0
    assert not loop._db._conn.execute(
        "SELECT 1 FROM messages WHERE role='autonomous'"
    ).fetchone()
    held = GoalStore().get_goal(goal.id)
    assert held.status == "queued" and held.attempts == 0
    assert held.progress_notes.startswith(progress + "\n")
    assert held.progress_notes.count("monthly limit") == 1
    assert "Settings › Models › Model provider" in held.progress_notes

    spending.set_limit(loop._db, None)
    _tick(loop)
    assert len(runs) == loop._calls_this_hour == 1
    assert "monthly limit" not in GoalStore().get_goal(goal.id).progress_notes


@pytest.mark.parametrize("outage", [True, False])
def test_a_limit_note_expires_on_the_next_run(loop, monkeypatch, outage):
    store = GoalStore()
    goal = _goal()
    progress = "Read 3 files.\nNot run: the optional step."
    store.update_goal_status(goal.id, "queued", progress_notes=progress)
    _sidecar(monkeypatch)

    def relay(*_args, **_kwargs):
        if outage:
            raise helpers.ModelServerDownError("Offline")
        raise RuntimeError("Could not read file 4.")

    monkeypatch.setattr(helpers, "relay_one_prompt", relay)
    spending.set_limit(loop._db, 0.01)
    spending.record_turn(
        loop._db, FLASH, {"input_tokens": 1_000_000, "output_tokens": 100_000}
    )
    _tick(loop)
    spending.set_limit(loop._db, None)
    _tick(loop)
    goal = store.get_goal(goal.id)
    reason = (
        "Waiting for the model server: Offline"
        if outage
        else "The background run failed: Could not read file 4."
    )
    assert goal.progress_notes == f"{progress}\n{reason}"
    assert goal.status == ("queued" if outage else "failed")
    assert loop._calls_this_hour == 1


def test_a_blocked_goal_cannot_use_a_call_if_its_note_cannot_be_saved(
    loop, monkeypatch, caplog
):
    goal = _goal()
    runs = _sidecar(monkeypatch)
    loop._trigger_queue.put_nowait(AgentTrigger("idle_tick"))

    def locked(*_args):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(GoalStore, "record_spending_limit", locked)
    monkeypatch.setattr(spending, "limit_refusal", lambda *_: "Limit reached.")
    _tick(loop)

    assert "database is locked" in caplog.text
    assert not runs and loop._calls_this_hour == 0
    assert loop._trigger_queue.get_nowait().source == "idle_tick"
    assert GoalStore().get_goal(goal.id) == goal
    assert spending.month_report(loop._db)["turns"] == 0
    assert not loop._db._conn.execute(
        "SELECT 1 FROM messages WHERE role='autonomous'"
    ).fetchone()


def test_a_new_wait_replaces_only_an_actual_limit_notice(loop):
    store = GoalStore()
    goal = _goal()
    spending.set_limit(loop._db, 0.01)
    spending.record_turn(
        loop._db, FLASH, {"input_tokens": 1_000_000, "output_tokens": 100_000}
    )
    refusal = spending.limit_refusal(loop._db, FLASH)
    progress = (
        "Spending limit reached: paused the ad campaign.\n"
        "Not run: This month's cloud chats report still needs a review."
    )
    waiting = store.update_goal_status(
        goal.id, "queued", progress_notes=f"{progress}\nNot run: {refusal}"
    )
    store.record_run_error(waiting, "Offline", server_down=True)
    assert store.get_goal(goal.id).progress_notes == (
        f"{progress}\nWaiting for the model server: Offline"
    )


def test_an_existing_goal_list_gains_the_retry_columns(gaia_home):
    path = gaia_home / "goals.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE goals (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending_approval',
            source TEXT NOT NULL DEFAULT 'user',
            mode_required TEXT NOT NULL DEFAULT 'goal_driven',
            approved_for_auto INTEGER NOT NULL DEFAULT 0,
            priority TEXT NOT NULL DEFAULT 'medium',
            progress_notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO goals VALUES ('g1', 'Old', 'd', 'queued', 'user',
            'goal_driven', 1, 'medium', '', '2026-01-01', '2026-01-01');
        """)
    conn.commit()
    conn.close()

    [goal] = GoalStore(db_path=path).get_actionable_goals()

    assert goal.id == "g1" and goal.attempts == 0 and goal.retry_at is None
    assert goal.check_backs == 0


@pytest.mark.parametrize(
    "sent, kept", [("done", "done"), ("failed", "failed"), ("finished", ""), (None, "")]
)
def test_the_relay_carries_the_goal_outcome(sent, kept):
    from gaia.ui.sidecar.relay import _loop_state_directive

    args = {"state": "idle", "reason": "r"}
    if sent is not None:
        args["goal_outcome"] = sent
    assert _loop_state_directive(args)["goal_outcome"] == kept
