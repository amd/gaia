# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the chat list needs from the backend (#5221): which chats wait on
the user, how each last turn ended, unread, pin, and eval/scheduled kind."""

import sqlite3
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from gaia.ui import _chat_helpers as helpers
from gaia.ui.database import ChatDatabase, session_kind_for_title
from gaia.ui.routers import chat
from gaia.ui.run_activity import RunActivity
from gaia.ui.run_manager import RunManager
from gaia.ui.server import create_app
from gaia.ui.sse_handler import SSEOutputHandler


@pytest.fixture
def client():
    return TestClient(create_app(db_path=":memory:"))


# ── Kind ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "title,kind",
    [
        ("Eval: rag_quality_01", "eval"),
        ("Schedule: morning brief", "scheduled"),
        ("Plan my trip", "chat"),
        (None, "chat"),
        ("My Eval: notes", "chat"),
    ],
)
def test_kind_follows_the_runner_title_prefix(title, kind):
    assert session_kind_for_title(title) == kind
    db = ChatDatabase(":memory:")
    assert db.create_session(title=title)["kind"] == kind


def test_explicit_kind_wins_and_unknown_kind_is_refused():
    db = ChatDatabase(":memory:")
    assert db.create_session(title="Nightly", kind="scheduled")["kind"] == "scheduled"
    with pytest.raises(ValueError, match="Unknown session kind"):
        db.create_session(title="x", kind="robot")


def test_existing_eval_and_scheduled_chats_are_backfilled(tmp_path):
    path = tmp_path / "chat.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL,
            created_at TEXT, updated_at TEXT, model TEXT NOT NULL DEFAULT 'm',
            system_prompt TEXT);
        INSERT INTO sessions (id, title, model) VALUES
            ('e', 'Eval: one', 'm'), ('s', 'Schedule: two', 'm'), ('c', 'Mine', 'm');
        """)
    conn.commit()
    conn.close()

    db = ChatDatabase(str(path))
    kinds = {s["id"]: s["kind"] for s in db.list_sessions()}
    assert kinds == {"e": "eval", "s": "scheduled", "c": "chat"}
    db.close()


# ── Pin / unread / last run ──────────────────────────────────────────────


def test_pin_and_read_endpoints_leave_the_chats_place_alone(client):
    sid = client.post("/api/sessions", json={"title": "Mine"}).json()["id"]
    before = client.get(f"/api/sessions/{sid}").json()
    assert before["pinned"] is False and before["unread"] is False
    assert before["kind"] == "chat" and before["last_run_status"] is None

    pinned = client.put(f"/api/sessions/{sid}/pin", json={"pinned": True}).json()
    assert pinned["pinned"] is True
    assert pinned["updated_at"] == before["updated_at"]
    assert (
        client.put(f"/api/sessions/{sid}/pin", json={"pinned": False}).json()["pinned"]
        is False
    )

    db = client.app.state.db
    db.finish_session_run(sid, "failed")
    listed = {s["id"]: s for s in client.get("/api/sessions").json()["sessions"]}
    assert listed[sid]["unread"] is True
    assert listed[sid]["last_run_status"] == "failed"

    read = client.post(f"/api/sessions/{sid}/read").json()
    assert read["unread"] is False
    assert read["last_run_status"] == "failed"


def test_pin_and_read_404_for_a_missing_chat(client):
    assert (
        client.put("/api/sessions/nope/pin", json={"pinned": True}).status_code == 404
    )
    assert client.post("/api/sessions/nope/read").status_code == 404


def test_unknown_run_status_is_refused():
    db = ChatDatabase(":memory:")
    sid = db.create_session()["id"]
    with pytest.raises(ValueError, match="Unknown run status"):
        db.finish_session_run(sid, "maybe")


@pytest.mark.parametrize(
    "frames,status",
    [
        (['data: {"type":"done","message_id":1,"content":"hi"}\n\n'], "done"),
        (['data: {"type":"done","message_id":1,"cancelled":true}\n\n'], "stopped"),
        # A turn a model failure ended carries its explanation, not a result.
        (['data: {"type":"done","message_id":1,"failed":true}\n\n'], "failed"),
        # A voice turn GAIA declined is a plain refusal, not a failure.
        (
            [
                'data: {"type":"agent_error","content":"x","failure":"voice_unavailable"}\n\n',
                'data: {"type":"done","message_id":1,"failed":true,"failure":"voice_unavailable"}\n\n',
            ],
            "done",
        ),
        (['data: {"type":"done","message_id":1,"failed":true,"failure":"model_server_down"}\n\n'], "failed"),
        # A voice turn GAIA declined is a plain refusal, not a failure.
        (
            [
                'data: {"type":"agent_error","content":"x","failure":"voice_unavailable"}\n\n',
                'data: {"type":"done","message_id":1,"failed":true,"failure":"voice_unavailable"}\n\n',
            ],
            "done",
        ),
        (['data: {"type":"done","message_id":1,"failed":true,"failure":"model_server_down"}\n\n'], "failed"),
        (['data: {"type":"error","content":"boom"}\n\n'], "failed"),
        (['data: {"type":"status","message":"x"}\n\n: ' + "x" * 40 + "\n\n"], "failed"),
        ([": keepalive xxx\n\n"], "failed"),
    ],
)
def test_run_outcome_is_read_off_the_emitted_events(frames, status):
    outcome = helpers._RunOutcome()
    for f in frames:
        outcome.observe(f)
    assert outcome.status() == status


def test_a_malformed_frame_fails_loudly():
    with pytest.raises(ValueError, match="malformed SSE frame"):
        helpers._RunOutcome().observe("data: {not json\n\n")


# ── Non-streamed turns ───────────────────────────────────────────────────


def _send_plain(client, sid):
    return client.post(
        "/api/chat/send", json={"session_id": sid, "message": "hi", "stream": False}
    )


def test_a_plain_api_turn_records_done_and_unread(client):
    sid = client.post("/api/sessions", json={"title": "Mine"}).json()["id"]
    with patch("gaia.ui.server._get_chat_response", return_value="ok"):
        assert _send_plain(client, sid).status_code == 200
    after = client.get(f"/api/sessions/{sid}").json()
    assert after["last_run_status"] == "done" and after["unread"] is True


def test_a_plain_api_turn_that_raises_records_failed(client):
    sid = client.post("/api/sessions", json={"title": "Mine"}).json()["id"]
    with patch(
        "gaia.ui.server._get_chat_response", side_effect=RuntimeError("model died")
    ):
        with pytest.raises(RuntimeError, match="model died"):
            _send_plain(client, sid)
    assert client.get(f"/api/sessions/{sid}").json()["last_run_status"] == "failed"


def test_a_plain_api_turn_stopped_before_it_ran_records_nothing():
    from gaia.ui.turn_queue import TurnCancelled, TurnQueue

    app = create_app(db_path=":memory:")
    sid = app.state.db.create_session(title="Mine")["id"]
    queue = TurnQueue()

    async def _stopped_in_line(owner, *args, **kwargs):  # noqa: ARG001
        raise TurnCancelled(owner)

    with (
        patch("gaia.ui.routers.chat.turn_queue", queue),
        patch.object(queue, "acquire", _stopped_in_line),
    ):
        assert _send_plain(TestClient(app), sid).status_code == 409
    row = app.state.db.get_session(sid)
    assert row["last_run_status"] is None and not row["unread"]


def test_a_db_error_recording_the_outcome_does_not_fail_the_answer(client):
    sid = client.post("/api/sessions", json={"title": "Mine"}).json()["id"]
    with (
        patch("gaia.ui.server._get_chat_response", return_value="ok"),
        patch.object(
            ChatDatabase,
            "finish_session_run",
            side_effect=sqlite3.OperationalError("database is locked"),
        ),
    ):
        resp = _send_plain(client, sid)
    assert resp.status_code == 200 and resp.json()["content"] == "ok"


# ── Waiting on the user ──────────────────────────────────────────────────


def test_handler_reports_what_the_turn_waits_on():
    h = SSEOutputHandler()
    assert h.waiting_on() is None
    h._confirm_id = "c1"
    assert h.waiting_on() == "permission"
    h._confirm_id = None
    h.set_relay_confirmation("r1")
    assert h.waiting_on() == "permission"
    h.set_relay_confirmation(None)
    h._user_input_events["q1"] = threading.Event()
    assert h.waiting_on() == "question"


def test_a_relayed_question_waits_on_the_user_until_the_run_moves_on():
    from gaia.ui.sidecar.relay import _dispatch_one

    h = SSEOutputHandler()
    _dispatch_one(
        h, {"type": "needs_input", "request_id": "q7", "question": "Allow it once?"}
    )
    assert h.waiting_on() == "question"
    assert h.awaiting_user_input()
    # Any later event means the sidecar stopped waiting on it.
    _dispatch_one(h, {"type": "status", "message": "Reading file"})
    assert h.waiting_on() is None


def test_answering_a_relayed_question_clears_it():
    class _Proxy:
        def respond_query(self, run_id, request_id, value):
            self.sent = (run_id, request_id, value)

    h = SSEOutputHandler()
    h.active_relay_proxy, h.active_relay_run_id = _Proxy(), "run-1"
    h.set_relay_question("q7")
    assert h.resolve_relay_input("q7", "Don't run it")
    assert h.active_relay_proxy.sent == ("run-1", "q7", "Don't run it")
    assert h.waiting_on() is None


def test_answering_an_older_question_leaves_a_newer_one_pending():
    class _Proxy:
        def respond_query(self, run_id, request_id, value):
            pass

    h = SSEOutputHandler()
    h.active_relay_proxy, h.active_relay_run_id = _Proxy(), "run-1"
    h.set_relay_question("q8")
    assert h.resolve_relay_input("q7", "late answer")
    assert h.waiting_on() == "question"


class _SlowBackOnTheModel:
    """A turn slot whose way back onto the model waits until released."""

    def __init__(self):
        self.in_line = threading.Event()
        self.admit = threading.Event()

    def step_away(self):
        return True

    def come_back(self, cancelled):  # noqa: ARG002
        self.in_line.set()
        return self.admit.wait(5)


def _answered_while_in_line(ask, answer):
    """Run *ask* on a worker, answer it, and report waiting_on() while in line."""
    h = SSEOutputHandler()
    h.turn_slot = _SlowBackOnTheModel()
    result = {}
    worker = threading.Thread(target=lambda: result.setdefault("r", ask(h)))
    worker.start()
    for _ in range(200):
        if h.waiting_on():
            break
        threading.Event().wait(0.01)
    assert h.waiting_on() is not None, "the prompt never registered"
    answer(h)
    assert h.turn_slot.in_line.wait(5)
    seen = h.waiting_on()
    h.turn_slot.admit.set()
    worker.join(5)
    assert not worker.is_alive()
    return seen, result["r"], h


def test_an_answered_permission_is_not_needs_you_while_waiting_in_line():
    seen, approved, h = _answered_while_in_line(
        lambda h: h.confirm_tool_execution("write_file", {"file_path": "x"}, 30),
        lambda h: h.resolve_tool_confirmation(True, confirm_id=h._confirm_id),
    )
    assert seen is None and approved is True and h.waiting_on() is None


def test_an_answered_question_is_not_needs_you_while_waiting_in_line():
    def answer(h):
        with h._user_input_lock:
            rid = next(iter(h._user_input_events))
        assert h.resolve_user_input(rid, "blue")

    seen, reply, h = _answered_while_in_line(
        lambda h: h.request_user_input_blocking("Colour?", timeout_seconds=30),
        answer,
    )
    assert seen is None and reply == "blue" and h.waiting_on() is None


def test_a_second_question_still_waiting_keeps_the_chat_needing_you():
    h = SSEOutputHandler()
    answered, pending = threading.Event(), threading.Event()
    answered.set()
    h._user_input_events.update({"q1": answered, "q2": pending})
    assert h.waiting_on() == "question"


@pytest.mark.asyncio
async def test_active_runs_name_the_chats_waiting_on_the_user():
    manager = RunManager()
    asking, working, starting = SSEOutputHandler(), SSEOutputHandler(), None
    asking._confirm_id = "c1"
    manager._runs = {
        "a": SimpleNamespace(handler=asking, activity=RunActivity()),
        "b": SimpleNamespace(handler=working, activity=RunActivity()),
        "c": SimpleNamespace(handler=starting, activity=RunActivity()),
    }
    with patch.object(chat, "run_manager", manager):
        active = await chat.list_active_runs()
    assert active["session_ids"] == ["a", "b", "c"]
    assert active["awaiting_user"] == {"a": "permission"}
    assert active["queued"] == []
