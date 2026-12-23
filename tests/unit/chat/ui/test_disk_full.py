# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""With no disk space left, the Agent UI says so and never loses an answer quietly.

SQLite's own page cap makes the real database return its real "database or disk
is full"; no drive is filled.
"""

import asyncio
import errno
import json
import sqlite3
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from gaia.disk_full import (
    DISK_FULL,
    disk_full_message,
    full_drive,
    is_disk_full,
    says_disk_full,
    unsaved_answer_message,
)
from gaia.ui import _chat_helpers as helpers
from gaia.ui.database import ChatDatabase
from gaia.ui.models import ChatRequest
from gaia.ui.run_manager import RunManager
from gaia.ui.server import create_app

UI = {"X-Gaia-UI": "1"}


@contextmanager
def full_disk(db):
    """Cap the database at its current size, so any write that grows it fails."""
    conn = db._conn
    conn.execute("VACUUM")
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    conn.execute(f"PRAGMA max_page_count = {pages}")
    try:
        yield
    finally:
        conn.execute("PRAGMA max_page_count = 1073741823")


@pytest.fixture
def client(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setenv("GAIA_HOME", str(home))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", home / "config.json")
    return TestClient(
        create_app(db_path=":memory:"),
        base_url="http://127.0.0.1",
        headers=UI,
        raise_server_exceptions=False,
    )


def _no_space(path="C:\\gaia\\file_audit.log"):
    return OSError(errno.ENOSPC, "No space left on device", path)


def _assert_disk_full(response):
    assert response.status_code == 507, response.text
    detail = response.json()["detail"]
    assert detail["status"] == DISK_FULL
    assert detail["drive"]
    assert detail["message"] == disk_full_message(detail["drive"])


# ── Recognising it ─────────────────────────────────────────────────────────


def _sqlite_full():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t (x)")
    conn.execute("PRAGMA max_page_count = 2")
    with pytest.raises(sqlite3.OperationalError) as caught:
        conn.execute("INSERT INTO t VALUES (?)", ("x" * 100_000,))
    return caught.value


def _windows_disk_full():
    error = OSError(errno.EINVAL, "There is not enough space on the disk")
    error.winerror = 112
    return error


@pytest.mark.parametrize("make", [_sqlite_full, _no_space, _windows_disk_full])
def test_each_way_a_full_disk_is_reported_is_recognised(make):
    error = make()
    assert is_disk_full(error)
    assert says_disk_full(str(error))
    try:
        try:
            raise error
        except Exception as inner:
            raise RuntimeError("Failed to index doc.txt") from inner
    except RuntimeError as wrapped:
        assert is_disk_full(wrapped)


@pytest.mark.parametrize(
    "error",
    [
        sqlite3.OperationalError("database is locked"),
        PermissionError(errno.EACCES, "Permission denied", "x"),
        RuntimeError("model out of memory"),
        None,
    ],
)
def test_other_errors_are_not_a_full_disk(error):
    assert not is_disk_full(error)


@pytest.mark.parametrize(
    "text",
    [
        "The file name must contain no spaces",
        "There must be no space before the colon",
        "",
        None,
    ],
)
def test_text_about_spaces_is_not_a_full_disk(text):
    assert not says_disk_full(text)


@pytest.mark.parametrize(
    "text",
    [
        "[Errno 28] No space left on device",
        "database or disk is full",
        "[WinError 112] There is not enough space on the disk",
        "no free space on C:",
        "download failed: ENOSPC",
    ],
)
def test_text_that_reports_a_full_disk_is_recognised(text):
    assert says_disk_full(text)


def test_the_drive_is_the_one_the_error_names(tmp_path):
    drive = full_drive(_no_space(str(tmp_path / "x.log")))
    assert drive and str(tmp_path).startswith(drive)
    raw = f"[Errno 28] No space left on device: {str(tmp_path / 'x.log')!r}"
    assert full_drive(text=raw) == drive
    # SQLite names no file, so the drive GAIA writes to is reported.
    assert full_drive(_sqlite_full())


# ── Over HTTP ──────────────────────────────────────────────────────────────


def test_starting_a_chat_says_the_disk_is_full_then_works_once_there_is_room(client):
    db = client.app.state.db
    kept = client.post("/api/sessions", json={"title": "before"}).json()["id"]
    with full_disk(db):
        for _ in range(200):
            response = client.post("/api/sessions", json={"title": "x" * 190})
            if response.status_code != 200:
                break
        _assert_disk_full(response)
    assert client.post("/api/sessions", json={"title": "after"}).status_code == 200
    assert client.get(f"/api/sessions/{kept}").json()["title"] == "before"


def test_settings_say_the_disk_is_full(client):
    with patch.object(ChatDatabase, "set_setting", side_effect=_sqlite_full()):
        response = client.put("/api/settings", json={"custom_model": "M-GGUF"})
    _assert_disk_full(response)


def test_memory_says_the_disk_is_full(client):
    from gaia.ui.routers import memory

    with patch.object(memory, "_get_store") as store:
        store.return_value.store.side_effect = _sqlite_full()
        response = client.post(
            "/api/memory/knowledge", json={"content": "I like tea", "category": "fact"}
        )
    _assert_disk_full(response)


def test_an_ordinary_error_keeps_its_own_status(client):
    response = client.get("/api/sessions/nope")
    assert response.status_code == 404
    assert response.json() == {"detail": "Session not found"}


def test_an_unindexed_document_says_the_disk_is_full(client, mock_home):
    from gaia.ui import server

    doc = mock_home / "doc.txt"
    doc.write_text("The mast code is osprey-31.")
    raw = RuntimeError("Failed to index doc.txt")
    raw.__cause__ = _no_space()
    with patch.object(server, "_index_document", AsyncMock(side_effect=raw)):
        response = client.post(
            "/api/documents/upload-path", json={"filepath": str(doc)}
        )
    row = response.json()
    assert row.get("indexing_status") == "failed", row
    assert row["error_kind"] == DISK_FULL
    assert row["last_error"] == disk_full_message(full_drive(raw))


def test_a_full_disk_reported_by_the_indexer_as_text_is_named(tmp_path):
    doc = tmp_path / "doc.txt"
    doc.write_text("hello")
    result = {"success": False, "error": str(_no_space())}
    with patch("gaia.rag.sdk.RAGSDK") as rag:
        rag.return_value.index_document.return_value = result
        with pytest.raises(RuntimeError) as caught:
            asyncio.run(helpers._index_document(doc))
    assert is_disk_full(caught.value)
    assert "Errno" not in str(caught.value)


# ── A chat turn ────────────────────────────────────────────────────────────


class _Agent:
    def __init__(self, act):
        self.model_id = "M-GGUF"
        self.conversation_history = []
        self.indexed_files = set()
        self._cancel_event = None
        self.console = None
        self.act = act

    def _register_tools(self):
        pass

    def process_query(self, _message):
        return self.act()


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    db = ChatDatabase(":memory:")
    helpers._agent_cache.clear()
    with (
        patch("gaia.ui.run_manager.run_manager", RunManager()),
        patch.object(helpers, "_agent_registry", None),
        patch.object(helpers, "_maybe_load_expected_model"),
        patch.object(helpers, "_maybe_update_session_title", AsyncMock()),
    ):
        yield db
    helpers._agent_cache.clear()
    db.close()


def _turn(db, act, relay=()):
    session = db.create_session(model="M-GGUF", agent_type="chat")

    def _act():
        handler = helpers._active_sse_handlers.get(session["id"])
        for event in relay:
            handler._emit(event)
        return act()

    helpers._store_agent(session["id"], "M-GGUF", [], _Agent(_act), "chat")
    db.begin_turn(session["id"], "Plan Lisbon", None)
    request = ChatRequest(session_id=session["id"], message="Plan Lisbon", stream=True)
    events = []

    async def consume():
        async for chunk in helpers._stream_chat_response(db, session, request):
            for line in chunk.splitlines():
                if line.startswith("data: "):
                    events.append(json.loads(line[len("data: ") :]))

    asyncio.run(asyncio.wait_for(consume(), timeout=30))
    return session["id"], events


ANSWER = "Fly to Lisbon on Friday. " * 2000


def test_an_answer_that_cannot_be_saved_is_kept_and_marked(runtime):
    caps = []

    def act():
        cap = full_disk(runtime)
        cap.__enter__()
        caps.append(cap)
        return {"result": ANSWER}

    try:
        _, events = _turn(runtime, act)
    finally:
        for cap in caps:
            cap.__exit__(None, None, None)
    assert not [e for e in events if e["type"] == "error"]
    done = [e for e in events if e["type"] == "done"]
    assert len(done) == 1
    assert done[0]["content"].strip() == ANSWER.strip()
    assert done[0]["not_saved"] == unsaved_answer_message(full_drive())
    assert "message_id" not in done[0]
    assert not done[0].get("failed")


@pytest.mark.parametrize("ask_again", [False, True], ids=["next", "again"])
def test_a_retry_that_cannot_be_saved_does_not_cost_the_old_answer(tmp_path, ask_again):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session(model="M-GGUF")["id"]
        asked = db.add_message(sid, "user", "Plan Lisbon")
        db.add_message(sid, "assistant", "Fly on Friday.")
        retry = db.begin_turn(sid, "Plan Lisbon", replace_from=asked)
        with full_disk(db), pytest.raises(sqlite3.Error):
            db.add_message(sid, "assistant", "x" * 200_000, ends_turn=True)

        db.begin_turn(sid, "And Porto?", replace_from=retry if ask_again else None)
        db.add_message(sid, "assistant", "By train.", ends_turn=True)

        shown = [m["content"] for m in db.get_messages(sid)]
        assert shown[:2] == ["Plan Lisbon", "Fly on Friday."]
        assert shown[-2:] == ["And Porto?", "By train."]
        gone = [m["content"] for m in db.replaced_for_good()]
        assert "Fly on Friday." not in gone
    finally:
        db.close()


def test_a_stored_cloud_answer_is_not_called_unsaved(runtime):
    """The cost is written after the reply; losing it loses no answer."""
    with (
        patch("gaia.ui.spending.cloud_provider", return_value="fireworks"),
        patch.object(
            ChatDatabase, "add_cloud_spend", side_effect=_sqlite_full()
        ) as spend,
    ):
        session_id, events = _turn(
            runtime,
            lambda: {"result": "Fly on Friday."},
            [
                {
                    "type": "answer",
                    "content": "Fly on Friday.",
                    "tokens": 5,
                    "input_tokens": 9,
                    "output_tokens": 5,
                }
            ],
        )
    spend.assert_called_once()
    stored = runtime.get_messages(session_id)[-1]
    assert stored["content"] == "Fly on Friday."
    done = [e for e in events if e["type"] == "done"]
    assert len(done) == 1
    assert done[0]["message_id"] == stored["id"]
    assert done[0]["content"] == "Fly on Friday."
    assert "not_saved" not in done[0]
    assert not done[0].get("failed")
    assert not [e for e in events if e["type"] == "error"]


def test_a_turn_a_full_disk_ended_names_it_and_not_the_model(runtime):
    def act():
        raise _no_space()

    session_id, events = _turn(runtime, act)
    message = disk_full_message(full_drive(_no_space()))
    done = events[-1]
    assert done["type"] == "done" and done["failed"]
    assert done["content"] == message
    assert done["failure"] == DISK_FULL
    assert runtime.get_messages(session_id)[-1]["content"] == message


def test_a_relayed_agents_raw_disk_error_is_worded(runtime):
    raw = f"Agent error: {_no_space()}"
    relay = [{"type": "agent_error", "content": raw, "fatal": True}]
    _, events = _turn(runtime, lambda: {"result": ""}, relay)
    assert "Errno" not in json.dumps(events)
    assert events[-1]["content"] == disk_full_message(full_drive(text=raw))
    assert events[-1]["failure"] == DISK_FULL


def test_a_message_that_cannot_be_saved_ends_the_stream_with_the_reason(client):
    session = client.post("/api/sessions", json={"title": "t"}).json()["id"]
    body = {"session_id": session, "message": "hello", "stream": True}
    with patch.object(ChatDatabase, "begin_turn", side_effect=_sqlite_full()):
        response = client.post("/api/chat/send", json=body)
    events = [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    assert events == [{"type": "error", "content": disk_full_message(full_drive())}]
    # The chat is free again: a second send isn't refused as already running.
    with patch.object(ChatDatabase, "begin_turn", side_effect=_sqlite_full()):
        assert client.post("/api/chat/send", json=body).status_code == 200


def test_a_full_disk_does_not_name_the_agent_as_what_failed():
    from gaia.daemon.sidecars import fetch

    with patch.object(helpers, "_turn_program", return_value=fetch.NATIVE_FLAGSHIP):
        assert helpers._failed_turn_program("gaia", "agent_failed") == "gaiacpp"
        assert helpers._failed_turn_program("gaia", DISK_FULL) is None
