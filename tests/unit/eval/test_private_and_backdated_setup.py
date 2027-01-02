# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A scenario can open a private chat and plant a memory from the past.

The eval MCP tools are called as the simulated user calls them, against the real
backend routes and a throwaway store.
"""

import sys
import types
from datetime import datetime, timedelta

import pytest
import requests

from gaia.mcp.servers.agent_ui_mcp import create_agent_ui_mcp


class _RecordingServer:
    """Stands in for ``mcp.server.MCPServer``, which the unit job doesn't install."""

    def __init__(self, name):
        self.tools = {}

    def tool(self):
        def register(fn):
            self.tools[fn.__name__] = fn
            return fn

        return register


@pytest.fixture
def store(monkeypatch, tmp_path):
    from gaia.agents.base.memory_store import MemoryStore
    from gaia.ui.routers import memory as memory_router

    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home" / ".gaia"))
    store = MemoryStore(db_path=tmp_path / "memory.db")
    monkeypatch.setattr(memory_router, "_store", store)
    yield store
    store.close()


@pytest.fixture
def tools(monkeypatch, store):
    from fastapi.testclient import TestClient

    from gaia.ui.server import create_app

    monkeypatch.setenv("GAIA_MEMORY_ADMIN", "1")
    monkeypatch.setenv("GAIA_MEMORY_MCP_ALWAYS", "1")
    fake = types.ModuleType("mcp.server")
    fake.MCPServer = _RecordingServer
    monkeypatch.setitem(sys.modules, "mcp", types.ModuleType("mcp"))
    monkeypatch.setitem(sys.modules, "mcp.server", fake)
    client = TestClient(create_app(db_path=":memory:"))

    def post(url, json=None, headers=None, **_kwargs):
        sent = client.post(
            url.replace("http://backend", ""), json=json, headers=headers
        )
        response = requests.Response()
        response.status_code = sent.status_code
        response._content = sent.content
        return response

    monkeypatch.setattr(requests, "post", post)
    return create_agent_ui_mcp("http://backend").tools


def _rows(store):
    return store.get_all_knowledge(limit=100)["items"]


def test_create_session_can_open_a_private_chat(tools):
    assert tools["create_session"]("Eval", private=True)["private"] is True
    assert tools["create_session"]("Eval")["private"] is False


def test_a_backdated_memory_is_found_by_the_week_it_was_saved(tools, store):
    now = datetime.now().astimezone()
    last_week = (now - timedelta(days=7)).date().isoformat()
    seeded = tools["memory_seed"](
        [
            {"content": "The bike is at Northside Cycles", "created_at": last_week},
            {"content": "The laptop is at Pinewood Tech"},
        ]
    )
    assert seeded["count"] == 2

    rows = {row["id"]: row for row in _rows(store)}
    bike, laptop = (rows[kid] for kid in seeded["ids"])
    midnight = datetime.fromisoformat(last_week).astimezone().isoformat()
    # updated_at is shown as "last confirmed", so it must not say today.
    assert bike["created_at"] == bike["updated_at"] == midnight
    assert datetime.fromisoformat(laptop["created_at"]) >= now

    found = store.search(
        "Northside Pinewood",
        time_from=(now - timedelta(days=8)).isoformat(),
        time_to=(now - timedelta(days=1)).isoformat(),
    )
    assert [row["id"] for row in found] == [bike["id"]]


@pytest.mark.parametrize(
    "given", ["2026-03-10T09:30:00", "2026-03-10T09:30:00+09:00", "2026-03-10"]
)
def test_created_at_is_stored_in_local_time(tools, store, given):
    """Rows are compared as text, so all of them need the same time zone."""
    assert tools["memory_seed"]([{"content": "A fact", "created_at": given}])["count"]
    [row] = _rows(store)
    assert row["created_at"] == datetime.fromisoformat(given).astimezone().isoformat()


def test_created_at_can_end_in_z_on_python_3_10(tools, store, monkeypatch):
    class Python310Datetime(datetime):
        @classmethod
        def fromisoformat(cls, value):
            if value.endswith("Z"):
                raise ValueError(f"Invalid isoformat string: {value!r}")
            return super().fromisoformat(value)

    monkeypatch.setattr("gaia.agents.base.memory_store.datetime", Python310Datetime)
    seeded = tools["memory_seed"](
        [{"content": "A fact", "created_at": "2026-03-10T09:30:00Z"}]
    )
    assert seeded.get("count") == 1, seeded
    [row] = _rows(store)
    utc = datetime.fromisoformat("2026-03-10T09:30:00+00:00")
    assert row["created_at"] == utc.astimezone().isoformat()


@pytest.mark.parametrize(
    "bad, reason",
    [
        ("last week", "valid ISO 8601"),
        ("", "valid ISO 8601"),
        ("2026-02-30", "valid ISO 8601"),
        ("0001-01-01T00:00:00+14:00", "valid ISO 8601"),
        ("9999-12-31T23:59:59-12:00", "item[1].created_at must"),
        (1767225600, "valid string"),
        ("2999-01-01", "must not be in the future"),
    ],
)
def test_a_bad_created_at_plants_nothing(tools, store, bad, reason):
    result = tools["memory_seed"](
        [{"content": "A good row"}, {"content": "A bad row", "created_at": bad}]
    )
    assert result["status"] == "error"
    assert reason in result["detail"]
    assert _rows(store) == []
