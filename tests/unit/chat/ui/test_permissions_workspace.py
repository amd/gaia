# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Workspace mode in the Agent UI: a chat's folders, without asking.

Covers the mode in :mod:`gaia.ui.permissions`, the permission routes that turn
it on, and how the chat's folders reach each turn's handler.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.agents.base import workspace_sandbox
from gaia.ui import permissions, session_environment
from gaia.ui.database import ChatDatabase
from gaia.ui.routers.chat import router as chat_router
from gaia.ui.sse_handler import SSEOutputHandler


@pytest.fixture(autouse=True)
def _fresh_registry():
    permissions.reset_all()
    yield
    permissions.reset_all()


@pytest.fixture(autouse=True)
def _in_process(monkeypatch):
    monkeypatch.setattr(session_environment, "relayed", lambda session: False)


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.include_router(chat_router)
    app.state.db = db
    app.state.session_locks = {}
    return TestClient(app, client=("127.0.0.1", 50000))


@pytest.fixture
def sid(db):
    return db.create_session()["id"]


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "proj"
    path.mkdir()
    return path


# ── SessionPermissions ─────────────────────────────────────────────────────


def test_workspace_hands_the_turn_its_folders_and_nothing_wider():
    perms = permissions.SessionPermissions(mode=permissions.MODE_WORKSPACE)
    perms.set_workspace_roots(["/a", "/b"])
    handler = SSEOutputHandler()
    perms.attach(handler)
    assert handler.workspace_access is True
    assert handler.edit_roots == ("/a", "/b")
    assert handler.full_access is False
    assert handler.auto_approve_gated_tools is False


def test_leaving_workspace_mid_turn_reaches_the_running_handler():
    perms = permissions.SessionPermissions(mode=permissions.MODE_WORKSPACE)
    handler = SSEOutputHandler()
    perms.attach(handler)
    perms.set_mode(permissions.MODE_ASK)
    assert handler.workspace_access is False
    perms.set_mode(permissions.MODE_FULL_ACCESS)
    assert handler.full_access is True
    assert handler.workspace_access is False


def test_a_folder_change_reaches_the_running_handler():
    perms = permissions.SessionPermissions(mode=permissions.MODE_WORKSPACE)
    handler = SSEOutputHandler()
    perms.attach(handler)
    perms.set_workspace_roots(["/new"])
    assert handler.edit_roots == ("/new",)


def test_full_access_keyword_still_starts_full_access():
    assert (
        permissions.SessionPermissions(full_access=True).mode
        == permissions.MODE_FULL_ACCESS
    )


def test_an_unknown_mode_is_refused_at_construction():
    with pytest.raises(ValueError, match="Unknown permission mode"):
        permissions.SessionPermissions(mode="yolo")


# ── Routes ─────────────────────────────────────────────────────────────────


def test_workspace_needs_a_folder_first(client, sid):
    resp = client.put(f"/api/chat/permissions/{sid}", json={"mode": "workspace"})
    assert resp.status_code == 409
    assert "Add a folder to this chat first" in resp.json()["detail"]
    assert permissions.for_session(sid).mode == permissions.MODE_ASK


def test_workspace_covers_the_chats_folders(client, db, sid, folder):
    session_environment.grant_folder(db, sid, str(folder))
    resp = client.put(f"/api/chat/permissions/{sid}", json={"mode": "workspace"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "workspace"
    assert body["workspace_folders"] == [str(folder.resolve())]
    assert body["commands_ask"] == workspace_sandbox.unavailable_code()
    assert permissions.for_session(sid).workspace_roots == (str(folder.resolve()),)


def test_commands_ask_names_why(client, db, sid, folder, monkeypatch):
    monkeypatch.setattr(
        workspace_sandbox,
        "_unavailable",
        lambda: (workspace_sandbox.NOT_INSTALLED, "x"),
    )
    session_environment.grant_folder(db, sid, str(folder))
    body = client.put(f"/api/chat/permissions/{sid}", json={"mode": "workspace"}).json()
    assert body["commands_ask"] == "not_installed"
    assert client.get(f"/api/chat/permissions/{sid}").json()["commands_ask"] == (
        "not_installed"
    )


def test_a_relayed_agent_that_cant_take_it_is_refused(
    client, db, sid, folder, monkeypatch
):
    monkeypatch.setattr(session_environment, "relayed", lambda session: True)
    monkeypatch.setattr(
        session_environment,
        "workspace_refusal",
        lambda agent, **kwargs: "The installed GAIA agent is too old for Workspace access.",
    )
    session_environment.grant_folder(db, sid, str(folder))
    resp = client.put(f"/api/chat/permissions/{sid}", json={"mode": "workspace"})
    assert resp.status_code == 409
    assert "too old" in resp.json()["detail"]
    assert permissions.for_session(sid).mode == permissions.MODE_ASK


def test_adding_and_removing_folders_moves_the_workspace(db, sid, tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    first.mkdir()
    second.mkdir()
    perms = permissions.for_session(sid)
    session_environment.grant_folder(db, sid, str(first))
    session_environment.grant_folder(db, sid, str(second))
    assert perms.workspace_roots == (str(first.resolve()), str(second.resolve()))
    session_environment.remove_folder(db, sid, str(first))
    assert perms.workspace_roots == (str(second.resolve()),)


def test_new_chats_cannot_default_to_workspace(client):
    resp = client.put("/api/chat/permissions", json={"mode": "workspace"})
    assert resp.status_code == 422
    assert "set per chat" in resp.json()["detail"]
    assert "Ask, Auto or Full access" in resp.json()["detail"]


def test_every_mode_but_workspace_can_be_the_default():
    assert set(permissions.DEFAULT_MODES) == set(permissions.MODES) - {
        permissions.MODE_WORKSPACE
    }


def test_settings_lists_every_chat_that_isnt_in_ask(client, db, sid, folder):
    """Settings is where a chat's mode is taken back, so a chat in Workspace is
    listed too, next to Auto and Full access ones; one in Ask is not."""
    auto, full, ask = (db.create_session()["id"] for _ in range(3))
    session_environment.grant_folder(db, sid, str(folder))
    for chat, mode in (
        (sid, "workspace"),
        (auto, "auto"),
        (full, "full_access"),
        (ask, "ask"),
    ):
        assert (
            client.put(f"/api/chat/permissions/{chat}", json={"mode": mode}).status_code
            == 200
        )
    listed = {
        s["session_id"]: s["mode"]
        for s in client.get("/api/chat/permissions").json()["sessions"]
    }
    assert listed == {sid: "workspace", auto: "auto", full: "full_access"}
