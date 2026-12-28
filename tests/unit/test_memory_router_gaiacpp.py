# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The native flagship and its compatibility wrapper share one memory.

The router runs against a real temp store. Asking the daemon for gaiacpp is
an error here: the page never needs the agent to read or change memory.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import gaia.ui.routers.memory as memory_router_mod
from gaia.agents.base.memory_store import MemoryStore
from gaia.config import GaiaConfig
from gaia.ui.sidecar import daemon_client

FACT = "The user's dog is called Rex"


@pytest.fixture
def store(tmp_path):
    s = MemoryStore(db_path=tmp_path / "memory.db")
    s.store(category="fact", content=FACT, source="user")
    yield s
    s.close()


@pytest.fixture
def client(store, monkeypatch):
    from gaia.ui.database import ChatDatabase
    from gaia.ui.dependencies import get_db

    def _no_daemon(agent_id):
        raise AssertionError(f"the daemon was asked for {agent_id!r}")

    monkeypatch.setattr(daemon_client, "acquire_handle", _no_daemon)
    app = FastAPI()
    app.include_router(memory_router_mod.router)
    memory_router_mod._store = store
    db = ChatDatabase(":memory:")
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app, headers={"X-Gaia-UI": "1"}) as c:
        yield c
    memory_router_mod._store = None
    db.close()


def _use(monkeypatch, agent):
    monkeypatch.setattr(GaiaConfig, "load", lambda: GaiaConfig(flagship_agent=agent))


@pytest.mark.parametrize("agent", ["gaiacpp", "gaiapy"])
def test_store_resolves_pre_upgrade_names_to_the_native_engine(
    client, monkeypatch, agent
):
    _use(monkeypatch, agent)
    assert client.get("/api/memory/store").json() == {
        "agent": "gaiacpp",
        "supports": {"goals": True},
    }


def test_gaiacpp_selected_lists_and_counts_the_shared_memory(client, monkeypatch):
    _use(monkeypatch, "gaiacpp")
    resp = client.get("/api/memory/knowledge", params={"about_user": True})
    assert resp.status_code == 200
    assert [i["content"] for i in resp.json()["items"]] == [FACT]
    assert resp.json()["items"][0]["source"] == "user"
    assert client.get("/api/memory/stats").json()["knowledge"]["total"] == 1


def test_gaiacpp_selected_adds_a_reminder_edits_and_forgets_in_the_shared_memory(
    client, monkeypatch, store
):
    _use(monkeypatch, "gaiacpp")
    created = client.post(
        "/api/memory/knowledge",
        json={
            "content": "Dentist on Friday",
            "category": "reminder",
            "due_at": "2026-12-04T09:00:00+00:00",
        },
    )
    assert created.status_code == 200, created.text
    kid = created.json()["knowledge_id"]
    assert store.get_item(kid)["due_at"].startswith("2026-12-04")

    edited = client.put(
        f"/api/memory/knowledge/{kid}", json={"category": "note", "sensitive": True}
    )
    assert edited.status_code == 200, edited.text
    row = store.get_item(kid)
    assert (row["category"], bool(row["sensitive"])) == ("note", True)

    assert client.delete(f"/api/memory/knowledge/{kid}").status_code == 200
    assert store.get_item(kid) is None


@pytest.mark.parametrize(
    "path",
    [
        "/api/memory/activity",
        "/api/memory/entities",
        "/api/memory/tools",
        "/api/memory/conversations",
        "/api/memory/conversations/search?query=dog",
        "/api/memory/upcoming",
        "/api/memory/embedding-coverage",
    ],
)
def test_advanced_reads_work_while_gaiacpp_is_the_agent(client, monkeypatch, path):
    _use(monkeypatch, "gaiacpp")
    resp = client.get(path)
    assert resp.status_code == 200, resp.text
