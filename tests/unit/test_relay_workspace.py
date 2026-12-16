# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A relayed chat in Workspace mode: the desktop app's own agent.

A Hub-installed flagship runs as a daemon sidecar, so the chat's Workspace mode
has to reach it over ``/sessions/{id}/workspace`` (contract 2.35): before each
turn, on a mid-run switch, and when the chat's folders change mid-run. A turn
whose mode could not be set is stopped, and an agent that can't take the mode
is refused up front, saying which one it is.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.daemon.sidecars.errors import SidecarError
from gaia.ui import _chat_helpers as helpers
from gaia.ui import permissions as session_permissions
from gaia.ui import session_environment
from gaia.ui.database import ChatDatabase
from gaia.ui.models import ChatRequest
from gaia.ui.routers.chat import router as chat_router
from gaia.ui.sidecar import daemon_client as daemon_client_module
from gaia.ui.sidecar import grants as relayed_grants
from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import _NO_PROFILE, GAIA_PROFILE, workspace_supported
from gaia.ui.sse_handler import SSEOutputHandler

pytestmark = pytest.mark.allow_network


@pytest.fixture(autouse=True)
def _fresh_permissions():
    session_permissions.reset_all()
    yield
    session_permissions.reset_all()
    helpers._active_sse_handlers.clear()


# ── Which sidecars take the mode ───────────────────────────────────────────


@pytest.mark.parametrize(
    "version, expected",
    [("2.36", True), ("2.35", True), ("2.34", False), ("2.27", False), (None, False)],
)
def test_only_a_flagship_with_the_workspace_route_takes_it(version, expected):
    assert workspace_supported(GAIA_PROFILE, version) is expected


def test_a_profile_without_the_floor_never_takes_it():
    assert workspace_supported(_NO_PROFILE, "2.99") is False


# ── The dispatch reads the chat's mode and folders ─────────────────────────


class _FakeHandle:
    def __init__(self, api_version):
        self.api_version = api_version

    def proxy(self):
        class _Proxy:
            def init(self):
                return 200, {}

        return _Proxy()


def _dispatched(monkeypatch, api_version, mode, folders=("/w/proj",)):
    monkeypatch.setattr(
        daemon_client_module,
        "acquire_handle",
        lambda agent_id: _FakeHandle(api_version),
    )
    # Contract 2.35 also lists grants before a turn; not what is tested here.
    monkeypatch.setattr(relayed_grants, "reconcile", lambda proxy, session_id: None)
    calls = []
    monkeypatch.setattr(relay, "relay_query", lambda *a, **k: calls.append(k))
    session_permissions.seed_new_session("sess-1", mode)
    handler = SSEOutputHandler()
    request = ChatRequest(session_id="sess-1", message="hi", agent_type="gaia")
    helpers._dispatch_sidecar_query(
        handler, request, [], "m", "gaia", "sess-1", folders=list(folders)
    )
    [kwargs] = calls
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return kwargs, events


def test_a_workspace_chat_hands_the_agent_its_folders(monkeypatch):
    kwargs, events = _dispatched(
        monkeypatch, "2.35", session_permissions.MODE_WORKSPACE
    )
    assert kwargs["workspace_folders"] == ["/w/proj"]
    assert kwargs["full_access"] is False
    assert not [e for e in events if "isn't available" in str(e.get("message"))]


@pytest.mark.parametrize(
    "mode", [session_permissions.MODE_ASK, session_permissions.MODE_FULL_ACCESS]
)
def test_any_other_mode_turns_it_off_on_the_agent(monkeypatch, mode):
    kwargs, _ = _dispatched(monkeypatch, "2.35", mode)
    assert kwargs["workspace_folders"] == []


def test_an_older_agent_is_left_alone_and_the_chat_is_told(monkeypatch):
    kwargs, events = _dispatched(
        monkeypatch, "2.34", session_permissions.MODE_WORKSPACE
    )
    assert kwargs["workspace_folders"] is None
    assert any("asks before acting" in str(e.get("message")) for e in events)


# ── relay_query carries it on /query ───────────────────────────────────────


class _Proxy:
    agent_id = "gaia"

    def __init__(self, workspace_errors=()):
        self.calls: list = []
        self.bodies: list = []
        self._errors = list(workspace_errors)

    def set_bypass(self, session_id, enabled):
        self.calls.append(("bypass", session_id, enabled))
        return {}

    def set_workspace(self, session_id, folders):
        self.calls.append(("workspace", session_id, list(folders)))
        if self._errors:
            error = self._errors.pop(0)
            if error is not None:
                raise error
        return {}

    def query_stream(self, body, *, read_timeout, on_response):
        self.calls.append(("query",))
        self.bodies.append(dict(body))
        on_response(type("_Resp", (), {"close": lambda self: None})())
        proxy = self

        def _events():
            proxy.calls.append(("read",))
            yield {"type": "final", "answer": "done"}

        return _events()

    def cancel_query(self, run_id):
        self.calls.append(("cancel",))


def _relay(proxy, folders, full_access=False, session_id="sess-1"):
    handler = SSEOutputHandler()
    relay.relay_query(
        handler,
        proxy,
        query="hi",
        context=[],
        full_access=full_access,
        workspace_folders=folders,
        profile=GAIA_PROFILE,
        session_id=session_id,
    )
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return handler, events


@pytest.mark.parametrize("folders", [["/w/proj"], []])
def test_the_turn_itself_carries_it_so_its_first_tool_is_covered(folders):
    """On /query, applied by the sidecar before the turn: a brand-new sidecar
    session needs no second call, and there is no window where it asks."""
    proxy = _Proxy()
    _, events = _relay(proxy, folders)
    assert proxy.bodies[0]["workspace_folders"] == folders
    assert [c for c in proxy.calls if c[0] == "workspace"] == []
    assert events[-1] == {"type": "answer", "content": "done"}


def test_none_leaves_the_agent_alone():
    proxy = _Proxy()
    _relay(proxy, None)
    assert "workspace_folders" not in proxy.bodies[0]


def test_a_run_knows_its_session_so_a_mid_run_switch_reaches_it():
    seen = []

    class _Watching(_Proxy):
        def query_stream(self, body, *, read_timeout, on_response):
            seen.append(handler_ref[0].active_relay_workspace_session)
            return super().query_stream(
                body, read_timeout=read_timeout, on_response=on_response
            )

    handler_ref = []
    real_init = SSEOutputHandler.__init__

    def _capture(self, *a, **kw):
        real_init(self, *a, **kw)
        handler_ref.append(self)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(SSEOutputHandler, "__init__", _capture)
        handler, _ = _relay(_Watching(), ["/w/proj"])
    assert seen == ["sess-1"]
    # Cleared once the run ends, so a later switch doesn't aim at a dead run.
    assert handler.active_relay_workspace_session is None


# ── Routes: up-front refusal, mid-run switch, folder changes ───────────────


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
def relayed_chat(db, tmp_path, monkeypatch):
    monkeypatch.setattr(session_environment, "relayed", lambda session: True)
    monkeypatch.setattr(session_environment, "_require_folders", lambda agent: None)
    sid = db.create_session(agent_type="gaia")["id"]
    folder = tmp_path / "proj"
    folder.mkdir()
    session_environment.grant_folder(db, sid, str(folder))
    return sid, folder


def test_an_agent_that_cant_take_it_is_refused_by_name(
    client, relayed_chat, monkeypatch
):
    sid, _ = relayed_chat
    monkeypatch.setattr(
        session_environment,
        "workspace_refusal",
        lambda agent: "The installed GAIA agent is too old for Workspace access.",
    )
    resp = client.put(f"/api/chat/permissions/{sid}", json={"mode": "workspace"})
    assert resp.status_code == 409
    assert "too old" in resp.json()["detail"]
    assert session_permissions.for_session(sid).mode == session_permissions.MODE_ASK


def test_a_new_enough_agent_takes_it_mid_run(client, relayed_chat, monkeypatch):
    sid, folder = relayed_chat
    monkeypatch.setattr(session_environment, "workspace_refusal", lambda agent: None)
    proxy = _Proxy()
    handler = SSEOutputHandler()
    handler.active_relay_proxy = proxy
    handler.active_relay_mode_session = "side-1"
    handler.active_relay_workspace_session = "side-1"
    helpers._active_sse_handlers[sid] = handler

    resp = client.put(f"/api/chat/permissions/{sid}", json={"mode": "workspace"})
    assert resp.status_code == 200, resp.text
    assert ("workspace", "side-1", [str(folder.resolve())]) in proxy.calls

    resp = client.put(f"/api/chat/permissions/{sid}", json={"mode": "ask"})
    assert resp.status_code == 200, resp.text
    assert proxy.calls[-1] == ("workspace", "side-1", [])


def test_turning_it_off_that_cant_reach_the_run_stops_it(
    client, relayed_chat, monkeypatch
):
    sid, _ = relayed_chat
    monkeypatch.setattr(session_environment, "workspace_refusal", lambda agent: None)
    session_permissions.for_session(sid).set_mode(session_permissions.MODE_WORKSPACE)
    handler = SSEOutputHandler()
    handler.active_relay_proxy = _Proxy(workspace_errors=[SidecarError("gone")])
    handler.active_relay_workspace_session = "side-1"
    helpers._active_sse_handlers[sid] = handler

    resp = client.put(f"/api/chat/permissions/{sid}", json={"mode": "ask"})
    assert resp.status_code == 502
    assert handler.cancelled.is_set()


def test_a_folder_added_mid_run_reaches_the_agent(db, relayed_chat, tmp_path):
    sid, folder = relayed_chat
    session_permissions.for_session(sid).set_mode(session_permissions.MODE_WORKSPACE)
    proxy = _Proxy()
    handler = SSEOutputHandler()
    handler.active_relay_proxy = proxy
    handler.active_relay_workspace_session = "side-1"
    helpers._active_sse_handlers[sid] = handler

    other = tmp_path / "other"
    other.mkdir()
    session_environment.grant_folder(db, sid, str(other))
    assert proxy.calls[-1] == (
        "workspace",
        "side-1",
        [str(folder.resolve()), str(other.resolve())],
    )


def test_a_folder_added_mid_run_that_cant_reach_it_waits_for_the_next(
    db, relayed_chat, tmp_path
):
    sid, _ = relayed_chat
    session_permissions.for_session(sid).set_mode(session_permissions.MODE_WORKSPACE)
    handler = SSEOutputHandler()
    handler.active_relay_proxy = _Proxy(workspace_errors=[SidecarError("gone")])
    handler.active_relay_workspace_session = "side-1"
    helpers._active_sse_handlers[sid] = handler

    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(session_environment.RelayedSwitchError, match="next message"):
        session_environment.grant_folder(db, sid, str(other))
    assert len(session_permissions.for_session(sid).workspace_roots) == 2


@pytest.mark.parametrize(
    "version, native, expected",
    [
        ("2.35", False, None),
        ("2.34", False, "too old"),
        ("2.35", True, None),  # the native agent takes it since 2.35
        ("2.34", True, "too old"),
    ],
)
def test_the_refusal_names_why_the_agent_cant_take_it(
    monkeypatch, version, native, expected
):
    monkeypatch.setattr(
        daemon_client_module, "acquire_handle", lambda agent_id: _FakeHandle(version)
    )
    monkeypatch.setattr(helpers, "_native_flagship_chosen", lambda: native)
    refusal = session_environment.workspace_refusal("gaia")
    if expected is None:
        assert refusal is None
    else:
        assert expected in refusal


class TestCommandsAsk:
    """Why Workspace mode's commands still ask, as the chat's agent runs them."""

    @pytest.fixture(autouse=True)
    def _sandbox(self, monkeypatch):
        from gaia.agents.base import workspace_sandbox

        monkeypatch.setattr(workspace_sandbox, "unavailable_code", lambda: None)
        monkeypatch.delenv("GAIA_TOOLHOST_PYTHON", raising=False)

    def test_the_python_agent_runs_them_in_the_sandbox(self, monkeypatch):
        monkeypatch.setattr(helpers, "_native_flagship_chosen", lambda: False)
        assert session_environment.commands_ask() is None

    def test_the_native_agent_with_a_tool_host_does_too(self, monkeypatch):
        from gaia.gaiacpp_client import _binary

        monkeypatch.setattr(helpers, "_native_flagship_chosen", lambda: True)
        monkeypatch.setattr(_binary, "toolhost_python", lambda: "/usr/bin/python3")
        assert session_environment.commands_ask() is None

    def test_the_native_agent_without_one_asks_and_says_why(self, monkeypatch):
        from gaia.gaiacpp_client import _binary

        monkeypatch.setattr(helpers, "_native_flagship_chosen", lambda: True)
        monkeypatch.setattr(_binary, "toolhost_python", lambda: None)
        assert session_environment.commands_ask() == "no_toolhost"
        monkeypatch.setenv("GAIA_TOOLHOST_PYTHON", "/opt/py/bin/python")
        assert session_environment.commands_ask() is None

    def test_a_pc_without_a_sandbox_says_so_first(self, monkeypatch):
        from gaia.agents.base import workspace_sandbox

        monkeypatch.setattr(workspace_sandbox, "unavailable_code", lambda: "blocked")
        monkeypatch.setattr(helpers, "_native_flagship_chosen", lambda: True)
        assert session_environment.commands_ask() == "blocked"
