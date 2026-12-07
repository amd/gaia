# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Deleting or resending a message also deletes its turn from Memory.

A chat delete already did; a single-message delete left the turn searchable
from other chats.
"""

import sqlite3
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from gaia.agents.base.memory_store import MemoryStore
from gaia.ui.routers import memory as memory_router
from gaia.ui.server import create_app
from tests.unit.chat.ui.test_delete_chat_memory import _chat_turn


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.delenv("GAIA_MEMORY_DISABLED", raising=False)
    store = MemoryStore(db_path=tmp_path / "memory.db")
    original = memory_router._store
    memory_router._store = store
    yield store
    memory_router._store = original
    store.close()


@pytest.fixture
def client(store):
    return TestClient(create_app(db_path=":memory:"))


def _turn(client, store, sid, user, answer):
    """One turn as the app stores it: chat messages plus the memory turns."""
    db = client.app.state.db
    uid = db.add_message(sid, "user", user)
    aid = db.add_message(sid, "assistant", answer)
    _chat_turn(store, sid, user, answer)
    return uid, aid


def _memory(store, sid=None):
    sql = "SELECT role, content FROM conversations"
    args = ()
    if sid:
        sql += " WHERE session_id = ?"
        args = (sid,)
    return [tuple(r) for r in store._conn.execute(sql + " ORDER BY id", args)]


def test_deleting_a_message_deletes_its_memory_turn(client, store):
    sid = client.post("/api/sessions", json={}).json()["id"]
    uid, _ = _turn(client, store, sid, "my locker code is 2231", "Noted.")
    _turn(client, store, sid, "what's the weather?", "Sunny.")

    assert client.delete(f"/api/sessions/{sid}/messages/{uid}").status_code == 200

    assert ("user", "my locker code is 2231") not in _memory(store)
    assert ("assistant", "Noted.") in _memory(store)
    assert ("user", "what's the weather?") in _memory(store)
    assert store.search_conversations("locker") == []


def test_resending_deletes_that_turn_and_everything_below(client, store):
    sid = client.post("/api/sessions", json={}).json()["id"]
    _turn(client, store, sid, "first question", "first answer")
    uid, _ = _turn(client, store, sid, "second question", "second answer")
    _turn(client, store, sid, "third question", "third answer")

    resp = client.delete(f"/api/sessions/{sid}/messages/{uid}/and-below")

    assert resp.status_code == 200
    assert _memory(store, sid) == [
        ("user", "first question"),
        ("assistant", "first answer"),
    ]


def test_a_repeated_message_takes_only_its_own_turn(client, store):
    sid = client.post("/api/sessions", json={}).json()["id"]
    _turn(client, store, sid, "hi", "Hello!")
    uid, _ = _turn(client, store, sid, "hi", "Hello again!")

    client.delete(f"/api/sessions/{sid}/messages/{uid}")

    assert [c for r, c in _memory(store, sid) if r == "user"] == ["hi"]


def test_another_chat_with_the_same_words_keeps_its_turn(client, store):
    gone = client.post("/api/sessions", json={}).json()["id"]
    kept = client.post("/api/sessions", json={}).json()["id"]
    uid, _ = _turn(client, store, gone, "same words", "same answer")
    _turn(client, store, kept, "same words", "same answer")

    client.delete(f"/api/sessions/{gone}/messages/{uid}/and-below")

    assert _memory(store, gone) == []
    assert _memory(store, kept) == [
        ("user", "same words"),
        ("assistant", "same answer"),
    ]


def test_a_masked_credential_turn_is_still_found(client, store):
    """The memory copy has the secret masked; the chat copy does not."""
    sid = client.post("/api/sessions", json={}).json()["id"]
    secret = "my api key is sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
    uid, _ = _turn(client, store, sid, secret, "I won't store that.")
    assert _memory(store, sid)[0][1] != secret

    client.delete(f"/api/sessions/{sid}/messages/{uid}")

    assert [r for r, _ in _memory(store, sid)] == ["assistant"]


def test_a_message_with_no_memory_turn_still_deletes(client, store):
    """A private chat or memory-off turn stored nothing to match."""
    sid = client.post("/api/sessions", json={}).json()["id"]
    uid = client.app.state.db.add_message(sid, "user", "never stored")

    assert client.delete(f"/api/sessions/{sid}/messages/{uid}").status_code == 200
    assert client.app.state.db.count_messages(sid) == 0


def test_an_unknown_message_is_404_and_touches_no_memory(client, store):
    sid = client.post("/api/sessions", json={}).json()["id"]
    _turn(client, store, sid, "keep me", "kept")

    assert client.delete(f"/api/sessions/{sid}/messages/99999").status_code == 404
    assert len(_memory(store, sid)) == 2


def test_a_memory_failure_keeps_the_message_and_says_so(client, store):
    sid = client.post("/api/sessions", json={}).json()["id"]
    uid, _ = _turn(client, store, sid, "delete me", "ok")

    with patch.object(
        MemoryStore,
        "delete_turns",
        side_effect=sqlite3.OperationalError("database is locked"),
    ):
        resp = client.delete(f"/api/sessions/{sid}/messages/{uid}")

    assert resp.status_code == 500
    assert "was not deleted" in resp.json()["detail"]
    assert client.app.state.db.count_messages(sid) == 2

    assert client.delete(f"/api/sessions/{sid}/messages/{uid}").status_code == 200
    assert ("user", "delete me") not in _memory(store, sid)
