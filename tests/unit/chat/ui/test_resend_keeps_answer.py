# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Asking a question again never loses the answer it had.

The old answer, and every turn after it, leave the chat only once a new answer
has finished. A resend that is refused, fails, is stopped or is cut off by a
restart puts them back.
"""

import sqlite3
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from gaia.agents.base import file_snapshots
from gaia.agents.base.memory_store import MemoryStore
from gaia.agents.registry import AgentRegistration
from gaia.ui import _chat_helpers as helpers
from gaia.ui import spending
from gaia.ui.database import ChatDatabase
from gaia.ui.replaced_turns import forget_replaced_turns
from gaia.ui.restart_recovery import INTERRUPTED_TURN_NOTICE, recover_interrupted_work
from gaia.ui.routers import memory as memory_router
from gaia.ui.server import create_app
from gaia.utils import process_owner
from tests.unit.chat.ui.test_delete_chat_memory import _chat_turn

pytestmark = pytest.mark.allow_network

_TEST_AGENT = "resend-test"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("GAIA_MEMORY_DISABLED", raising=False)
    store = MemoryStore(db_path=tmp_path / "memory.db")
    monkeypatch.setattr(memory_router, "_store", store)
    yield store
    store.close()


@pytest.fixture
def db(tmp_path, store):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    yield db
    db.close()


def _chat(db):
    """A chat of two answered questions; returns its id and message ids."""
    sid = db.create_session(model="M-GGUF", agent_type=_TEST_AGENT)["id"]
    ids = [
        db.add_message(sid, "user", "List the planets"),
        db.add_message(
            sid,
            "assistant",
            "| Planet |\n|---|\n| Mars |",
            agent_steps=[{"id": 1, "type": "tool", "label": "x"}],
            inference_stats={"model": "M-GGUF", "output_tokens": 5},
            model_messages=[{"role": "user", "content": "List the planets"}],
        ),
        db.add_message(sid, "user", "Which is red?"),
        db.add_message(sid, "assistant", "Mars."),
    ]
    return sid, ids


def _rows(db, sid):
    return [
        dict(r)
        for r in db._conn.execute(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY id", (sid,)
        )
    ]


def _shown(db, sid):
    return [m["content"] for m in db.get_messages(sid)]


def _fail(db, sid, text="No connection."):
    return db.add_message(
        sid, "assistant", text, ends_turn=True, answered=False, no_answer=True
    )


ORIGINAL = ["List the planets", "| Planet |\n|---|\n| Mars |", "Which is red?", "Mars."]


def test_the_old_turns_are_out_of_the_model_history_while_it_runs(db):
    sid, ids = _chat(db)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    assert [m["content"] for m in db.get_context_messages(sid)] == ["List the planets"]


def test_a_finished_answer_takes_their_place(db):
    sid, ids = _chat(db)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    db.add_message(sid, "assistant", "New table", ends_turn=True)
    assert _shown(db, sid) == ["List the planets", "New table"]
    assert db.get_messages(sid)[0]["retry_of"] is None
    forget_replaced_turns(db)
    assert db._conn.execute("SELECT COUNT(*) FROM replaced_messages").fetchone()[0] == 0


def test_a_failed_resend_puts_back_every_row_as_it_was(db):
    sid, ids = _chat(db)
    before = _rows(db, sid)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    _fail(db, sid)
    assert _rows(db, sid)[:4] == before
    assert _shown(db, sid) == ORIGINAL + ["List the planets", "No connection."]
    assert db.get_messages(sid)[4]["retry_of"] == ids[0]


def test_an_edited_question_that_fails_keeps_both_wordings(db):
    sid, ids = _chat(db)
    db.begin_turn(sid, "Which is blue?", replace_from=ids[2])
    _fail(db, sid)
    assert _shown(db, sid) == ORIGINAL + ["Which is blue?", "No connection."]


def test_failing_again_and_again_leaves_one_failed_try(db):
    sid, ids = _chat(db)
    for n in range(3):
        db.begin_turn(sid, "List the planets", replace_from=ids[0])
        _fail(db, sid, f"No connection {n}")
    assert _shown(db, sid) == ORIGINAL + ["List the planets", "No connection 2"]
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    db.add_message(sid, "assistant", "New table", ends_turn=True)
    assert _shown(db, sid) == ["List the planets", "New table"]


def test_a_failed_first_question_is_not_doubled(db):
    sid = db.create_session()["id"]
    first = db.begin_turn(sid, "hi")
    _fail(db, sid, "one")
    db.begin_turn(sid, "hi", replace_from=first)
    _fail(db, sid, "two")
    assert _shown(db, sid) == ["hi", "two"]
    assert db.get_messages(sid)[0]["retry_of"] is None


def test_a_failed_try_that_ran_a_tool_is_kept(db):
    sid, ids = _chat(db)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    db.add_message(
        sid,
        "assistant",
        "Cut off",
        agent_steps=[{"id": 1, "type": "tool", "label": "edit_file"}],
        ends_turn=True,
        answered=False,
        no_answer=True,
    )
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    _fail(db, sid)
    assert _shown(db, sid) == ORIGINAL + [
        "List the planets",
        "Cut off",
        "List the planets",
        "No connection.",
    ]


def test_an_answer_kept_from_another_model_is_no_empty_try(db):
    sid, ids = _chat(db)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    refusal = _fail(db, sid)
    db.replace_answer(sid, refusal, "From another model", None, None)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    _fail(db, sid)
    assert "From another model" in _shown(db, sid)


def test_a_reminder_that_arrives_meanwhile_stays(db):
    sid, ids = _chat(db)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    db._conn.execute(
        "INSERT INTO messages (session_id, role, content, automation) "
        "VALUES (?, 'assistant', 'Stand up', '{\"name\": \"r\"}')",
        (sid,),
    )
    _fail(db, sid)
    assert "Stand up" in _shown(db, sid)
    assert set(ORIGINAL) <= set(_shown(db, sid))


def test_search_finds_the_kept_answer_once(db):
    sid, ids = _chat(db)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    _fail(db, sid)
    found, _more = db.search_sessions("Mars")
    assert [s["session_id"] for s in found] == [sid]


@pytest.mark.parametrize("partial", ["", "Mercury, Ven"])
def test_a_backend_killed_mid_turn_puts_them_back_on_the_next_start(
    db, tmp_path, partial
):
    sid, ids = _chat(db)
    question = db.begin_turn(sid, "List the planets", replace_from=ids[0])
    if partial:
        db.save_turn_partial(question, partial, [])
    assert _shown(db, sid) == ["List the planets"]

    restarted = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        with patch.object(process_owner, "_TOKEN", "the-next-server"):
            assert recover_interrupted_work(restarted)["turns"] == 1
        shown = _shown(restarted, sid)
    finally:
        restarted.close()
    assert shown[:5] == ORIGINAL + ["List the planets"]
    assert shown[5].startswith(partial) and shown[5].endswith(INTERRUPTED_TURN_NOTICE)


def test_a_live_servers_resend_is_left_alone(db, tmp_path):
    sid, ids = _chat(db)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    other = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        recover_interrupted_work(other)
    finally:
        other.close()
    assert _shown(db, sid) == ["List the planets"]


def test_messages_come_back_when_the_resent_question_is_deleted(db):
    sid, ids = _chat(db)
    question = db.begin_turn(sid, "List the planets", replace_from=ids[0])
    db.delete_message(sid, question)
    recover_interrupted_work(db)
    assert _shown(db, sid) == ORIGINAL


def test_deleting_the_chat_deletes_what_was_set_aside(db):
    sid, ids = _chat(db)
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    db.delete_session(sid)
    assert db._conn.execute("SELECT COUNT(*) FROM replaced_messages").fetchone()[0] == 0


def test_undo_still_belongs_to_the_kept_answer(db, tmp_path, monkeypatch):
    monkeypatch.setattr(file_snapshots, "snapshots_root", lambda: tmp_path / "undo")
    sid, ids = _chat(db)
    with file_snapshots.recording_turn(sid) as recorder:
        target = tmp_path / "a.txt"
        target.write_text("old", encoding="utf-8")
        recorder.capture(target)
        target.write_text("new", encoding="utf-8")
    recorder.link_message(ids[1])
    db.begin_turn(sid, "List the planets", replace_from=ids[0])
    _fail(db, sid)
    turns = file_snapshots.list_turns(sid)
    assert [t["message_id"] for t in turns] == [ids[1]]
    assert ids[1] in db.get_message_times(sid)


# ── Memory ──────────────────────────────────────────────────────────────────


def _memory(store, sid):
    return [
        r[0]
        for r in store._conn.execute(
            "SELECT content FROM conversations WHERE session_id = ? ORDER BY id", (sid,)
        )
    ]


def _remembered_turn(db, store, sid, user, answer):
    uid = db.add_message(sid, "user", user)
    db.add_message(sid, "assistant", answer)
    _chat_turn(store, sid, user, answer)
    return uid


def test_memory_keeps_the_old_turn_until_the_new_answer_is_in(db, store):
    sid = db.create_session()["id"]
    uid = _remembered_turn(db, store, sid, "List the planets", "Old table")
    db.begin_turn(sid, "List the planets", replace_from=uid)
    forget_replaced_turns(db)
    assert _memory(store, sid) == ["List the planets", "Old table"]
    _fail(db, sid)
    forget_replaced_turns(db)
    assert _memory(store, sid) == ["List the planets", "Old table"]


def test_memory_holds_only_the_new_turn_after_it(db, store):
    sid = db.create_session()["id"]
    uid = _remembered_turn(db, store, sid, "List the planets", "Old table")
    db.begin_turn(sid, "List the planets", replace_from=uid)
    db.add_message(sid, "assistant", "New table", ends_turn=True)
    _chat_turn(store, sid, "List the planets", "New table")
    forget_replaced_turns(db)
    assert _memory(store, sid) == ["List the planets", "New table"]


def test_a_memory_that_cannot_be_written_is_tried_again(db, store):
    sid = db.create_session()["id"]
    uid = _remembered_turn(db, store, sid, "List the planets", "Old table")
    db.begin_turn(sid, "List the planets", replace_from=uid)
    db.add_message(sid, "assistant", "New table", ends_turn=True)
    with patch.object(
        store, "delete_turns", side_effect=sqlite3.OperationalError("locked")
    ):
        forget_replaced_turns(db)
    assert _memory(store, sid) == ["List the planets", "Old table"]
    recover_interrupted_work(db)
    assert _memory(store, sid) == []


# ── Through the send route ──────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path, store):
    app = create_app(db_path=str(tmp_path / "app.db"))
    with (
        patch.object(helpers, "_maybe_update_session_title", AsyncMock()),
        patch.object(helpers, "_maybe_load_expected_model"),
        TestClient(app) as client,
    ):
        # These tests drive the same cached agent in both response modes.
        # The native flagship and its aliases only accept streamed turns.
        helpers.get_agent_registry()._register(
            AgentRegistration(
                id=_TEST_AGENT,
                name="Resend test",
                description="",
                source="installed",
                conversation_starters=[],
                factory=lambda **kw: pytest.fail("expected a cached agent"),
                agent_dir=None,
                models=[],
            )
        )
        yield client


class _Agent:
    """Runs *turn(console)* as the agent's whole turn."""

    model_id = "M-GGUF"

    def __init__(self, turn):
        self._turn = turn
        self.conversation_history = []
        self.indexed_files = set()
        self._cancel_event = None
        self.console = None

    def _register_tools(self):
        pass

    def process_query(self, _message):
        return self._turn(self)


def _resend(client, turn, replace=0, message="List the planets"):
    db = client.app.state.db
    sid, ids = _chat(db)
    helpers._store_agent(sid, "M-GGUF", [], _Agent(turn), _TEST_AGENT)
    resp = client.post(
        "/api/chat/send",
        json={"session_id": sid, "message": message, "replace_from": ids[replace]},
    )
    return db, sid, resp


def _cancel_self(agent):
    agent.console.cancelled.set()
    return ""


def _stop_with_text(agent):
    agent.console.print_streaming_text("Mercury, Ven")
    return _cancel_self(agent)


def _raise(_agent):
    raise ConnectionError("provider went away")


def _text_then_raise(agent):
    agent.console.print_streaming_text("Mercury, Ven")
    raise ConnectionError("provider went away")


@pytest.mark.parametrize(
    "turn, kept_text",
    [
        (_raise, None),
        (_text_then_raise, "Mercury, Ven"),
        (lambda _a: "", None),
        (_cancel_self, None),
        (_stop_with_text, "Mercury, Ven"),
    ],
    ids=["error", "error-with-text", "empty", "stopped", "stopped-with-text"],
)
@pytest.mark.parametrize("replace", [0, 2], ids=["middle", "last"])
def test_a_turn_without_a_finished_answer_keeps_the_old_ones(
    client, turn, kept_text, replace
):
    db, sid, resp = _resend(client, turn, replace)
    assert resp.status_code == 200
    shown = _shown(db, sid)
    assert shown[:4] == ORIGINAL
    assert len(shown) == 6 and shown[4] == "List the planets"
    if kept_text:
        assert shown[5].startswith(kept_text)


def test_a_finished_turn_replaces_them(client):
    db, sid, _resp = _resend(client, lambda _a: "New table")
    assert _shown(db, sid) == ["List the planets", "New table"]


def test_the_spend_limit_keeps_them(client, monkeypatch):
    monkeypatch.setattr(spending, "limit_refusal", lambda *_a: "Limit reached.")
    db, sid, _resp = _resend(client, lambda _a: "never asked")
    assert _shown(db, sid) == ORIGINAL + ["List the planets", "Limit reached."]
    messages = client.get(f"/api/sessions/{sid}/messages").json()["messages"]
    assert messages[4]["retry_of"] == messages[0]["id"]
    assert messages[5]["no_answer"] is True


@pytest.mark.parametrize("which", ["unknown", "an answer"])
def test_only_a_question_of_this_chat_can_be_replaced(client, which):
    db = client.app.state.db
    sid, ids = _chat(db)
    resp = client.post(
        "/api/chat/send",
        json={
            "session_id": sid,
            "message": "again",
            "replace_from": 99999 if which == "unknown" else ids[1],
        },
    )
    assert resp.status_code == 404
    assert _shown(db, sid) == ORIGINAL


@pytest.mark.parametrize("refused", [False, True])
def test_a_non_streamed_turn_replaces_them_only_when_answered(
    client, monkeypatch, refused
):
    if refused:
        monkeypatch.setattr(spending, "limit_refusal", lambda *_a: "Limit reached.")
    db = client.app.state.db
    sid, ids = _chat(db)
    helpers._store_agent(sid, "M-GGUF", [], _Agent(lambda _a: "New table"), _TEST_AGENT)
    response = client.post(
        "/api/chat/send",
        json={
            "session_id": sid,
            "message": "List the planets",
            "stream": False,
            "replace_from": ids[0],
        },
    )
    assert response.status_code == 200
    if refused:
        assert _shown(db, sid) == ORIGINAL + ["List the planets", "Limit reached."]
    else:
        assert _shown(db, sid) == ["List the planets", "New table"]


def test_a_non_streamed_failure_keeps_them(client):
    db = client.app.state.db
    sid, ids = _chat(db)

    async def fails(*_a, **_k):
        raise RuntimeError("model unreachable")

    with patch("gaia.ui.server._get_chat_response", fails):
        with pytest.raises(RuntimeError):
            client.post(
                "/api/chat/send",
                json={
                    "session_id": sid,
                    "message": "List the planets",
                    "stream": False,
                    "replace_from": ids[0],
                },
            )
    assert _shown(db, sid) == ORIGINAL + ["List the planets"]
