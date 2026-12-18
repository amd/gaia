# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Settings › Computer use over HTTP: read, lower, and follow. Never raise."""

from __future__ import annotations

import asyncio
import itertools

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

import gaia.config as config_mod
from gaia import harness_modes as hm
from gaia.computer import store as store_mod
from gaia.computer.errors import ComputerError
from gaia.computer.gate import LOCK_ENV, CapabilityStore
from gaia.computer.model import Level
from gaia.config import GaiaConfig
from gaia.daemon.sidecars import fetch
from gaia.mcp.servers import computer_mcp
from gaia.ui.routers import computer_use as router
from gaia.ui.routers import harness as harness_router
from gaia.ui.server import create_app

LOCAL_PEER = ("127.0.0.1", 50000)
FULL_MODEL = "Qwen3.6-35B-A3B-GGUF"
COMPACT_MODEL = "Gemma-4-E4B-it-GGUF"
ORDER = [Level.OFF, Level.SYSTEM, Level.APPS]


class FakeStore(CapabilityStore):
    """Stands in for the OS credential store, and records every write."""

    def __init__(self, level: Level = Level.OFF) -> None:
        self.level = level
        self.writes = []

    def load(self) -> Level:
        return self.level

    def save(self, level: Level) -> None:
        self.writes.append(level)
        self.level = level


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(router, "_restart_pending", False)
    monkeypatch.delenv(LOCK_ENV, raising=False)
    monkeypatch.delenv("GAIA_COMPUTER_BACKEND", raising=False)
    monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)


@pytest.fixture
def saved(monkeypatch):
    fake = FakeStore()
    monkeypatch.setattr(store_mod, "saved_store", lambda: fake)
    return fake


@pytest.fixture
def host(monkeypatch):
    """A Windows PC running gaiacpp on a full-tier model, with nothing answering."""
    from gaia.computer import providers

    state = {"busy": False, "model": FULL_MODEL, "harness": "gaiacpp"}
    monkeypatch.setattr(providers, "supported", lambda: True)
    monkeypatch.setattr(fetch, "saved_flagship", lambda: state["harness"])
    monkeypatch.setattr(router, "_chat_model", lambda db: state["model"])
    monkeypatch.setattr(router, "_busy", lambda: state["busy"])
    return state


@pytest.fixture
def restarts(monkeypatch):
    from gaia.ui import _chat_helpers
    from gaia.ui.sidecar import daemon_client

    calls = []
    monkeypatch.setattr(daemon_client, "stop_sidecar", calls.append)
    monkeypatch.setattr(_chat_helpers, "evict_all_session_agents", lambda: 0)
    return calls


@pytest.fixture
def client(saved, host, restarts):
    app = create_app(db_path=":memory:")
    return TestClient(app, client=LOCAL_PEER, headers={"X-Gaia-UI": "1"})


def _switch() -> bool:
    return hm.current_switches()[router.SWITCH]


def _switch_on() -> None:
    GaiaConfig.save_keys({"harness_switches": {router.SWITCH: True}})


# ------------------------------------------------------------------ reading


def test_off_by_default(client):
    body = client.get("/api/computer-use").json()
    assert body == {
        "level": "off",
        "in_chat": False,
        "unavailable": None,
        "chat_model": harness_router._display_name(FULL_MODEL),
        "busy": False,
        "restart_pending": False,
    }


@pytest.mark.parametrize("level", ORDER)
def test_the_saved_level_is_shown(client, saved, level):
    saved.level = level
    assert client.get("/api/computer-use").json()["level"] == level.value


def test_not_offered_off_windows(client, monkeypatch):
    from gaia.computer import providers

    monkeypatch.setattr(providers, "supported", lambda: False)
    assert client.get("/api/computer-use").json()["unavailable"] == "unsupported"


def test_locked_off_says_so(client, monkeypatch):
    monkeypatch.setenv(LOCK_ENV, "off")
    assert client.get("/api/computer-use").json()["unavailable"] == "locked"


def test_not_offered_on_the_python_agent(client, host):
    host["harness"] = "gaiapy"
    assert client.get("/api/computer-use").json()["unavailable"] == "agent"


def test_not_offered_on_a_compact_model(client, host):
    host["model"] = COMPACT_MODEL
    body = client.get("/api/computer-use").json()
    assert body["unavailable"] == "compact_model"
    assert body["chat_model"] == harness_router._display_name(COMPACT_MODEL)


def test_reading_writes_nothing(client, saved):
    saved.level = Level.SYSTEM
    client.get("/api/computer-use")
    assert saved.writes == [] and not _switch()


# ----------------------------------------------- nothing over HTTP raises it


def _router_posts():
    return sorted(
        route.path
        for route in router.router.routes
        if isinstance(route, APIRoute) and route.methods - {"GET", "HEAD"}
    )


def test_the_routes_under_test_are_all_of_them():
    # A new write route must be added to the sweep below.
    assert _router_posts() == ["/api/computer-use/lower", "/api/computer-use/sync"]


@pytest.mark.parametrize(
    "start,path,asked",
    list(
        itertools.product(
            ORDER,
            ["/api/computer-use/lower", "/api/computer-use/sync"],
            ["off", "system", "apps", "APPS", "everything", ""],
        )
    ),
)
def test_no_request_raises_the_level(client, saved, start, path, asked):
    saved.level = start
    client.post(path, json={"level": asked})
    assert ORDER.index(saved.level) <= ORDER.index(start)
    assert all(ORDER.index(w) <= ORDER.index(start) for w in saved.writes)
    # Chat never asks for the tools on a request's say-so while the level is off.
    if start is Level.OFF:
        assert not _switch()


@pytest.mark.parametrize(
    "start,asked", [("off", "system"), ("off", "apps"), ("system", "apps")]
)
def test_a_raise_is_refused_and_says_who_can(client, saved, start, asked):
    saved.level = Level(start)
    r = client.post("/api/computer-use/lower", json={"level": asked})
    assert r.status_code == 403
    assert r.json()["detail"]["status"] == "computer_use_person_only"
    assert saved.writes == []


def test_the_harness_route_cannot_set_the_switch(client, saved):
    r = client.put(
        "/api/harness", json={"mode": "full", "overrides": {router.SWITCH: True}}
    )
    assert r.status_code == 422
    assert not _switch()


def test_the_switch_alone_starts_nothing(saved, monkeypatch):
    """With chat asking for the tools and the level off, the server refuses."""
    _switch_on()
    monkeypatch.setenv(computer_mcp.MCP_SWITCH_ENV, "1")
    with pytest.raises(computer_mcp.ComputerMCPDisabled, match="computer use is off"):
        computer_mcp.build_computer(saved)


# ------------------------------------------------------------------ lowering


def test_off_clears_the_level_and_the_switch(client, saved, restarts):
    saved.level = Level.APPS
    _switch_on()
    body = client.post("/api/computer-use/lower", json={"level": "off"}).json()
    assert (body["level"], body["in_chat"]) == ("off", False)
    assert saved.writes == [Level.OFF] and not _switch()
    assert restarts == ["gaia"]


def test_apps_drops_to_system_and_stays_in_chat(client, saved, restarts):
    saved.level = Level.APPS
    _switch_on()
    body = client.post("/api/computer-use/lower", json={"level": "system"}).json()
    assert (body["level"], body["in_chat"]) == ("system", True)
    assert restarts == ["gaia"]


def test_unreadable_level_never_looks_like_a_successful_disable(
    client, saved, monkeypatch
):
    saved.level = Level.APPS

    def unreadable():
        raise ComputerError("Credential store unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(saved, "read_saved", unreadable)
        assert client.get("/api/computer-use").status_code == 500
        response = client.post("/api/computer-use/lower", json={"level": "off"})
        assert response.status_code == 500
        assert response.json()["detail"]["status"] == "computer_use_unreadable"
    assert client.get("/api/computer-use").json()["level"] == "apps"


def test_pending_restart_runs_once_after_leaving_settings(
    client, saved, host, restarts
):
    saved.level = Level.SYSTEM
    host["busy"] = True
    client.post("/api/computer-use/lower", json={"level": "off"}).raise_for_status()
    host["busy"] = False
    asyncio.run(router.apply_pending_restart())
    asyncio.run(router.apply_pending_restart())
    assert restarts == ["gaia"]
    assert not router._restart_pending


def test_the_same_level_changes_nothing(client, saved, restarts):
    saved.level = Level.SYSTEM
    r = client.post("/api/computer-use/lower", json={"level": "system"})
    assert r.status_code == 200
    assert saved.writes == [] and restarts == []


def test_off_is_saved_at_once_while_a_chat_answers(client, saved, host, restarts):
    saved.level = Level.SYSTEM
    _switch_on()
    host["busy"] = True
    body = client.post("/api/computer-use/lower", json={"level": "off"}).json()
    assert saved.level is Level.OFF and not _switch()
    # The answer is not cut off; the agent restarts once it ends.
    assert restarts == [] and body["restart_pending"] is True
    host["busy"] = False
    assert client.get("/api/computer-use").json()["restart_pending"] is False
    assert restarts == ["gaia"]


def test_an_unknown_level_is_refused(client, saved):
    r = client.post("/api/computer-use/lower", json={"level": "everything"})
    assert r.status_code == 422
    assert r.json()["detail"]["status"] == "computer_use_invalid"


def test_a_failed_save_is_loud(client, saved, monkeypatch):
    saved.level = Level.SYSTEM

    def broken(level):
        raise ComputerError("Could not save the computer-use level: locked.")

    monkeypatch.setattr(saved, "save", broken)
    r = client.post("/api/computer-use/lower", json={"level": "off"})
    assert r.status_code == 500
    assert r.json()["detail"]["status"] == "computer_use_save_failed"


@pytest.mark.parametrize(
    "peer,extra",
    [
        (LOCAL_PEER, {"X-Forwarded-For": "203.0.113.7"}),
        (("192.168.1.20", 50000), {}),
    ],
)
@pytest.mark.parametrize("path", ["/api/computer-use/lower", "/api/computer-use/sync"])
def test_changes_only_from_this_pc(saved, host, restarts, peer, extra, path):
    saved.level = Level.SYSTEM
    app = create_app(db_path=":memory:")
    c = TestClient(app, client=peer, headers={"X-Gaia-UI": "1", **extra})
    r = c.post(path, json={"level": "off"})
    assert r.status_code == 403
    assert saved.writes == [] and not _switch()


# ------------------------------------------------------------------ following


def test_sync_puts_a_saved_level_in_chat(client, saved, restarts):
    saved.level = Level.SYSTEM
    body = client.post("/api/computer-use/sync").json()
    assert body["in_chat"] is True and _switch()
    assert saved.writes == [] and restarts == ["gaia"]


def test_sync_with_the_level_off_takes_it_out_of_chat(client, saved, restarts):
    _switch_on()
    body = client.post("/api/computer-use/sync").json()
    assert body["in_chat"] is False and not _switch()
    assert restarts == ["gaia"]


def test_sync_with_everything_off_does_nothing(client, saved, restarts):
    client.post("/api/computer-use/sync")
    assert not _switch() and restarts == []


def test_sync_waits_for_a_chat_that_is_answering(client, saved, host, restarts):
    saved.level = Level.SYSTEM
    host["busy"] = True
    r = client.post("/api/computer-use/sync")
    assert r.status_code == 409
    assert r.json()["detail"]["status"] == "computer_use_chat_busy"
    assert not _switch() and restarts == []


def test_sync_keeps_the_other_switches(client, saved, monkeypatch):
    monkeypatch.setattr(hm, "SWITCHES", (router.SWITCH, "another"))
    monkeypatch.setattr(
        hm, "current_switches", lambda: {router.SWITCH: False, "another": True}
    )
    written = {}
    monkeypatch.setattr(GaiaConfig, "save_keys", written.update)
    saved.level = Level.SYSTEM
    client.post("/api/computer-use/sync")
    assert written == {"harness_switches": {router.SWITCH: True, "another": True}}
