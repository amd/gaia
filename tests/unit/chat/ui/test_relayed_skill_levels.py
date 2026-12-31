# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A chat's own skill levels are kept with it and reach the agent each turn."""

from __future__ import annotations

import functools
import sqlite3
from types import SimpleNamespace

import pytest

import gaia.ui._chat_helpers as helpers
from gaia.daemon.sidecars import fetch
from gaia.daemon.sidecars.errors import SidecarError
from gaia.ui import session_environment
from gaia.ui.database import ChatDatabase
from gaia.ui.models import ChatRequest
from gaia.ui.sidecar import daemon_client
from gaia.ui.sse_handler import SSEOutputHandler

TAKES = {"skill_access": {"chat_levels": True}}


class _Proxy:
    agent_id = "gaia"

    def __init__(self, capabilities=TAKES, on_start=None, fails=False):
        self.bodies, self.sent, self.decisions = [], [], []
        self._capabilities, self._on_start, self._fails = capabilities, on_start, fails

    def capabilities(self):
        return self._capabilities

    def init(self):
        return 200, {}

    def query_stream(self, body, read_timeout, on_response):
        self.bodies.append(dict(body))
        if self._on_start:
            self._on_start()
        return iter([{"type": "final", "answer": "ok"}])

    def set_skill_levels(self, session_id, levels):
        if self._fails:
            raise SidecarError("gone")
        self.sent.append((session_id, dict(levels)))

    def list_grants(self, _session_id):
        return {"grants": []}

    def set_internet(self, *_):
        pass

    def set_bypass(self, *_):
        pass

    def cancel_query(self, _rid):
        pass

    def tool_decision(self, run_id, decision, confirm_id):
        self.decisions.append((decision, confirm_id))


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture
def chat(db):
    return db.create_session(title="t")["id"]


def _turn(monkeypatch, db, chat, proxy, native=True):
    handle = SimpleNamespace(api_version="2.27", proxy=lambda: proxy)
    monkeypatch.setattr(daemon_client, "acquire_handle", lambda _id: handle)
    monkeypatch.setattr(helpers, "_replay_cloud_key_for_relay", lambda *_a: True)
    monkeypatch.setattr(
        helpers,
        "_turn_program",
        lambda _t: fetch.NATIVE_FLAGSHIP if native else "gaia-agent",
    )
    for reader in ("_relayed_vision_model", "_relayed_thinking_level"):
        if hasattr(helpers, reader):
            empty = (None, None) if "vision" in reader else None
            monkeypatch.setattr(helpers, reader, lambda *_a, _e=empty: _e)
    monkeypatch.setattr(helpers, "_relayed_ctx_size", lambda *_a: None)
    handler = SSEOutputHandler()
    helpers._dispatch_sidecar_query(
        handler,
        ChatRequest(session_id=chat, message="hi", agent_type="gaia"),
        [],
        None,
        "gaia",
        session_id=chat,
        hold_skill_levels=functools.partial(
            session_environment.held_skill_levels, db, chat
        ),
    )
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return [e["content"] for e in events if e and e["type"] == "agent_error"]


def test_levels_are_kept_with_the_chat(db, chat):
    set_level = functools.partial(session_environment.set_skill_level, db, chat)
    assert set_level("acme", "off") == {"acme": "off"}
    assert set_level("other", "read-only") == {"acme": "off", "other": "read-only"}
    # The folders and the Internet switch are saved separately.
    db.set_session_environment(chat, folders=["/a"], withheld=[], internet_off=True)
    assert set_level("acme", None) == {"other": "read-only"}
    assert db.get_session_environment(chat)["internet_off"] is True


def test_every_turn_carries_them(monkeypatch, db, chat):
    proxy = _Proxy()
    assert _turn(monkeypatch, db, chat, proxy) == []
    assert proxy.bodies[0]["skill_levels"] == {}
    session_environment.set_skill_level(db, chat, "acme", "off")
    assert _turn(monkeypatch, db, chat, proxy) == []
    assert proxy.bodies[1]["skill_levels"] == {"acme": "off"}


def test_a_level_set_while_the_turn_starts_still_lands(monkeypatch, db, chat):
    proxy = _Proxy(
        on_start=lambda: session_environment.set_skill_level(db, chat, "acme", "off")
    )
    assert _turn(monkeypatch, db, chat, proxy) == []
    assert proxy.sent == [(chat, {"acme": "off"})]


@pytest.mark.parametrize("native, capabilities", [(True, {}), (False, TAKES)])
def test_an_agent_that_cannot_apply_them_is_not_used(
    monkeypatch, db, chat, native, capabilities
):
    proxy = _Proxy(capabilities)
    assert _turn(monkeypatch, db, chat, proxy, native) == []
    assert "skill_levels" not in proxy.bodies[0]
    session_environment.set_skill_level(db, chat, "acme", "off")
    [error] = _turn(monkeypatch, db, chat, proxy, native)
    assert "acme" in error
    assert len(proxy.bodies) == 1, "the turn never started"


@pytest.fixture
def running(chat):
    handler = SSEOutputHandler()
    handler.active_relay_proxy = _Proxy()
    handler.active_relay_run_id = "run-1"
    handler.active_relay_skill_session = chat
    helpers._active_sse_handlers[chat] = handler
    yield handler
    helpers._active_sse_handlers.pop(chat, None)


def test_a_running_turn_is_told_and_its_waiting_card_closed(db, chat, running):
    running.set_relay_confirmation("c-1", skill={"name": "acme"})
    session_environment.set_skill_level(db, chat, "other", "off")
    assert running.relay_confirmation_pending("c-1")
    session_environment.set_skill_level(db, chat, "acme", "read-only")
    proxy = running.active_relay_proxy
    assert proxy.sent[-1] == (chat, {"other": "off", "acme": "read-only"})
    assert proxy.decisions == [("deny", "c-1")]


def test_a_turn_that_cannot_be_told_is_ended(db, chat, running):
    running.active_relay_proxy = _Proxy(fails=True)
    with pytest.raises(session_environment.RelayedSwitchError):
        session_environment.set_skill_level(db, chat, "acme", "off")
    assert running.cancelled.is_set()
    assert db.get_session_skill_levels(chat) == {"acme": "off"}


def test_a_database_from_before_this_gets_the_column(tmp_path):
    path = tmp_path / "chat.db"
    ChatDatabase(str(path)).close()
    with sqlite3.connect(path) as raw:
        raw.execute("ALTER TABLE session_environment DROP COLUMN skill_levels")
    raw.close()
    database = ChatDatabase(str(path))
    chat = database.create_session(title="t")["id"]
    database.set_session_skill_levels(chat, {"acme": "off"})
    assert database.get_session_skill_levels(chat) == {"acme": "off"}
    database.close()


def test_the_route(db, chat):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gaia.ui.dependencies import get_db
    from gaia.ui.routers.environment import router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app, client=("127.0.0.1", 5000))
    url = f"/api/sessions/{chat}/environment/skills"
    done = client.put(url, json={"skill": "acme", "level": "off"})
    assert done.json()["skill_levels"] == {"acme": "off"}, done.text
    assert client.get(url).json()["skill_levels"] == {"acme": "off"}
    assert client.put(url, json={"skill": "acme"}).json()["skill_levels"] == {}
    assert client.put(url, json={"skill": "a", "level": "x"}).status_code == 422
    assert client.get("/api/sessions/nope/environment/skills").status_code == 404
