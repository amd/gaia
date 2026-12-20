# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Installed Python entry points share the native engine and credentials stay scoped."""

import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient


def test_direct_imports_reexport_the_client(monkeypatch):
    monkeypatch.setitem(sys.modules, "gaia_reference", None)
    import gaia_agent.agent
    from gaiapy import GaiaAgent, GaiaAgentConfig, entry, stdio
    from gaiapy.agent import GaiaAgent as Direct
    from gaiapy.chat_agent import ChatAgent, ChatAgentConfig

    from gaia import gaiacpp_client

    assert Direct is GaiaAgent is ChatAgent is gaiacpp_client.GaiaAgent
    assert gaia_agent.agent.GaiaAgent is GaiaAgent
    assert ChatAgentConfig is GaiaAgentConfig is gaiacpp_client.GaiaAgentConfig
    assert stdio.main is entry.main


@pytest.fixture
def bridge(monkeypatch):
    from gaiapy import caller_auth

    previous = caller_auth.get_config()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.setenv(caller_auth.TOKEN_ENV_VAR, "test-bridge")
    from gaiapy import server

    monkeypatch.setattr(
        server,
        "acquire_handle",
        lambda agent_id: SimpleNamespace(
            api_version="2.27", agent_version="native-test"
        ),
    )
    try:
        with TestClient(server.build_app(), base_url="http://127.0.0.1") as client:
            yield client
    finally:
        if previous is None:
            caller_auth.reset()
        else:
            caller_auth.configure(previous)


def test_asgi_uses_native_version_and_rejects_other_agents(bridge):
    assert bridge.get("/version").json()["apiVersion"] == "2.27"
    assert bridge.get("/v1/gaia/version").json()["version"] == "native-test"
    assert bridge.post("/v1/gaia/query").status_code == 401
    headers = {"Authorization": "Bearer test-bridge"}
    assert bridge.post("/v1/email/query", headers=headers).status_code == 404
    assert (
        bridge.post(
            "/v1/gaia/query", headers={**headers, "Origin": "https://outside.invalid"}
        ).status_code
        == 403
    )


def test_asgi_forwards_authenticated_query_to_daemon(bridge, monkeypatch):
    import httpx

    from gaia.api import agent_proxy

    async def daemon():
        return SimpleNamespace(base_url="http://127.0.0.1:1234", token="daemon-only")

    async def receive(_client, request, **kwargs):
        assert str(request.url) == "http://127.0.0.1:1234/v1/gaia/query"
        assert request.headers["Authorization"].endswith("daemon-only")
        return httpx.Response(200, json={"answer": "native"})

    monkeypatch.setattr(agent_proxy, "_acquire_daemon", daemon)
    monkeypatch.setattr(httpx.AsyncClient, "send", receive)
    result = bridge.post(
        "/v1/gaia/query",
        headers={"Authorization": "Bearer test-bridge"},
        json={"query": "hello"},
    )
    assert result.json() == {"answer": "native"}


def test_historical_agent_helpers_are_outside_the_installed_harness():
    from importlib.util import find_spec

    for name in (
        "engineering_tools",
        "memory_dump",
        "profiles",
        "python_jobs",
        "research",
        "session",
        "session_index",
        "tool_requests",
    ):
        assert find_spec(f"gaiapy.{name}") is None
        assert find_spec(f"gaia_reference.{name}") is not None
