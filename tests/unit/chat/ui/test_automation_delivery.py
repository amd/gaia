# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A due automation reaches the user inside the app, once, with or without Discord."""

import asyncio
import time

import pytest

from gaia.automations import daemon_tick, outbox, runner, store, tick
from gaia.messaging.discord import state
from gaia.messaging.slack import state as slack_state
from gaia.ui import automation_delivery
from gaia.ui._chat_helpers import model_context_messages
from gaia.ui.automation_delivery import AutomationDelivery
from gaia.ui.database import ChatDatabase


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))


@pytest.fixture
def db(tmp_path):
    database = ChatDatabase(str(tmp_path / "chat.db"))
    yield database
    database.close()


def _delivery(db, answer="3 new", held=False):
    asked = []

    async def run(prompt):
        asked.append(prompt)
        if isinstance(answer, Exception):
            raise answer
        return answer

    made = AutomationDelivery(db, run, turns_held=lambda: held)
    made.asked = asked
    return made


def _run(delivery):
    async def go():
        await delivery.deliver()
        if delivery._turn is not None:
            await delivery._turn

    asyncio.run(go())


def _reminder(due, session_id="", say="Stretch"):
    return store.add(
        store.Automation(
            "",
            say,
            store.KIND_REMINDER,
            say=say,
            next_at=due,
            session_id=session_id,
        )
    )


def _summary(due, **extra):
    return store.add(
        store.Automation(
            "",
            "Digest",
            extra.pop("kind", store.KIND_SUMMARY),
            prompt="What merged?",
            every_seconds=3600,
            next_at=due,
            **extra,
        )
    )


def _automation_rows(db, session_id):
    return [m for m in db.get_messages(session_id) if m["automation"]]


def test_a_reminder_lands_in_the_chat_it_came_from(db):
    chat = db.create_session(title="Work")["id"]
    due = time.time() - 1
    _reminder(due, chat)
    _run(_delivery(db))
    (row,) = _automation_rows(db, chat)
    assert (row["role"], row["content"]) == ("system", "Stretch")
    assert row["automation"] == {
        "name": "Stretch",
        "kind": "reminder",
        "due_at": pytest.approx(due),
        "late": False,
    }
    assert db.get_session(chat)["unread"]
    assert outbox.pending() == []


@pytest.mark.parametrize("chat", ["", "deleted-chat"])
def test_without_its_chat_it_is_a_notification(db, chat):
    _reminder(time.time() - 1, chat)
    _run(_delivery(db))
    (row,) = db.automation_deliveries()
    assert (row["session_id"], row["text"]) == (None, "Stretch")


def test_due_while_the_app_was_closed_it_shows_on_open_and_is_late(db):
    chat = db.create_session(title="Work")["id"]
    due = time.time() - 3600
    _reminder(due, chat)
    daemon_tick.AutomationsTick()(due + 5)  # the daemon ran it on time
    assert _automation_rows(db, chat) == []
    _run(_delivery(db))
    (row,) = _automation_rows(db, chat)
    assert row["automation"]["late"] is True


def test_a_restart_never_shows_one_twice(db, monkeypatch):
    chat = db.create_session(title="Work")["id"]
    _reminder(time.time() - 1, chat)
    with monkeypatch.context() as crash:
        # Killed after saving the message, before clearing the queue.
        crash.setattr(outbox, "remove", lambda _id: False)
        _run(_delivery(db))
    assert len(outbox.pending()) == 1
    _run(_delivery(db))
    _run(_delivery(db))
    assert len(_automation_rows(db, chat)) == 1
    assert outbox.pending() == []


def test_with_discord_paired_the_app_shows_one_and_leaves_discord_its_own(db):
    state.save_config(
        state.BridgeConfig(
            bot_id="900",
            owner_id="111",
            owner_name="me",
            dm_channel_id="222",
            instance_id="a" * 16,
        )
    )
    assert state.load_config().paired
    chat = db.create_session(title="Work")["id"]
    _reminder(time.time() - 1, chat)
    _run(_delivery(db))
    _run(_delivery(db))
    assert len(_automation_rows(db, chat)) == 1
    assert [d.to for d in outbox.pending()] == [outbox.TO_DISCORD]


def test_the_app_leaves_the_tick_to_a_running_daemon(db):
    assert tick.claim(tick.OWNER_DAEMON, time.time())
    _reminder(time.time() - 1)
    _run(_delivery(db))
    assert len(store.load()) == 1
    assert db.automation_deliveries() == []


def test_a_summary_is_run_and_its_answer_shown_once(db):
    chat = db.create_session(title="Work")["id"]
    _summary(time.time() - 1, session_id=chat)
    delivery = _delivery(db)
    _run(delivery)
    _run(delivery)
    (asked,) = delivery.asked
    assert asked.startswith("What merged?")
    (row,) = _automation_rows(db, chat)
    assert (row["content"], row["automation"]["kind"]) == ("3 new", "summary")
    assert not row["automation"]["late"], "a long run is not a late one"


def test_an_alert_with_no_news_says_nothing(db):
    _summary(time.time() - 1, kind=store.KIND_ALERT)
    _run(_delivery(db, answer=runner.NOTHING))
    assert db.automation_deliveries() == []
    assert outbox.pending() == []


def test_a_failure_is_said_once_not_every_hour(db):
    now = time.time()
    _summary(now - 1)
    delivery = _delivery(db, answer=RuntimeError("Model is not downloaded"))
    _run(delivery)
    (item,) = store.load()
    outbox.enqueue(
        outbox.Delivery(
            "again",
            item.id,
            "Digest",
            outbox.KIND_TURN,
            "What merged?",
            repeats=True,
            due_at=now,
            to=outbox.TO_EITHER,
            automation_kind="summary",
        )
    )
    _run(delivery)
    assert len(delivery.asked) == 2
    (row,) = db.automation_deliveries()
    assert (row["text"], row["failed"]) == ("Model is not downloaded", 1)


def test_prompts_wait_while_a_tunnel_is_up_and_reminders_do_not(db):
    _summary(time.time() - 1)
    _reminder(time.time() - 1)
    delivery = _delivery(db, held=True)
    _run(delivery)
    assert delivery.asked == []
    assert [d.kind for d in outbox.pending()] == [outbox.KIND_TURN]
    assert [r["text"] for r in db.automation_deliveries()] == ["Stretch"]


def test_a_connected_discord_bridge_runs_the_prompts(db, monkeypatch):
    monkeypatch.setattr(automation_delivery, "_discord_runs_turns", lambda: True)
    _summary(time.time() - 1)
    delivery = _delivery(db)
    _run(delivery)
    assert delivery.asked == []
    assert len(outbox.pending()) == 1


def test_a_running_slack_bridge_runs_the_prompts_and_a_stopped_one_does_not(db):
    slack_state.save_config(slack_state.BridgeConfig("U1", "T1"))
    _summary(time.time() - 1)
    delivery = _delivery(db)
    with slack_state.bridge_lock():
        _run(delivery)
    assert delivery.asked == []
    _run(delivery)
    assert len(delivery.asked) == 1
    assert [r["text"] for r in db.automation_deliveries()] == ["3 new"]
    (copy,) = outbox.pending()
    assert (copy.to, copy.text) == (outbox.TO_SLACK, "🗓️ **Digest**\n3 new")


def test_closing_the_app_mid_run_runs_it_again_next_time(db):
    _summary(time.time() - 1)

    async def go():
        started = asyncio.Event()

        async def slow(_prompt):
            started.set()
            await asyncio.sleep(60)

        delivery = AutomationDelivery(db, slow, poll_seconds=60)
        delivery.start()
        await asyncio.wait_for(started.wait(), 10)
        await delivery.stop()

    asyncio.run(go())
    (turn,) = outbox.pending()
    assert turn.claimed_by == ""
    _run(_delivery(db))
    assert [r["text"] for r in db.automation_deliveries()] == ["3 new"]


def test_one_announcement_across_windows(db):
    _reminder(time.time() - 1)
    _run(_delivery(db))
    (row,) = db.automation_deliveries()
    assert db.mark_automation_delivery(row["id"], "announced")
    assert not db.mark_automation_delivery(row["id"], "announced")
    assert db.automation_deliveries()[0]["announced"] == 1
    db.mark_automation_delivery(row["id"], "dismissed")
    assert db.automation_deliveries() == []


def test_the_model_reads_it_as_a_turn_and_keeps_the_question_with_its_answer(db):
    chat = db.create_session(title="Work")["id"]
    db.add_message(chat, "user", "What is 2+2?")
    _reminder(time.time() - 1, chat)
    _run(_delivery(db))
    db.add_message(chat, "assistant", "4")
    context = model_context_messages(db, chat)
    assert [m["role"] for m in context] == ["user", "assistant", "user", "assistant"]
    assert [m["content"] for m in context][1] == "4"
    assert context[3]["content"] == "Stretch"
    plain = model_context_messages(db, chat, automations=False)
    assert [m["content"] for m in plain] == ["What is 2+2?", "4"]


def test_asking_again_keeps_the_reminder(db):
    chat = db.create_session(title="Work")["id"]
    asked = db.add_message(chat, "user", "Hi")
    answered = db.add_message(chat, "assistant", "Hello")
    _reminder(time.time() - 1, chat)
    _run(_delivery(db))
    assert db.latest_message_id(chat) == answered
    db.delete_messages_from(chat, asked)
    assert [m["content"] for m in db.get_messages(chat)] == ["Stretch"]
