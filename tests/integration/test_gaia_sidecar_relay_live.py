# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise the Agent UI relay against a real native sidecar (#4161).

Build gaiacpp in cpp/build or point GAIA_TEST_GAIACPP at the executable.
Only the model backend is scripted. A private HTTP server makes the full
readiness and streamed query contracts testable without a downloaded model.
"""

import json
import os
from pathlib import Path

import psutil
import pytest

from gaia import config
from gaia.daemon.sidecars.manager import AgentSidecarManager
from gaia.daemon.sidecars.spec import builtin_specs
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME
from gaia.ui.sidecar.profiles import GAIA_PROFILE, api_version_supported
from gaia.ui.sidecar.proxy import SidecarProxy
from gaia.ui.sidecar.relay import relay_query
from gaia.ui.sse_handler import SSEOutputHandler
from tests.fixtures.fake_lemonade import ANSWER, FakeLemonade
from tests.integration.harness_contract.world import gaiacpp_binary


@pytest.fixture
def model_server(request):
    models = (DEFAULT_MODEL_NAME,) if getattr(request, "param", True) else ()
    with FakeLemonade(downloaded=models) as server:
        yield server


@pytest.fixture
def live_gaia_proxy(isolated_gaia_home, model_server, monkeypatch, tmp_path):
    binary = gaiacpp_binary()
    if binary is None:
        pytest.fail("Build gaiacpp under cpp/build or set GAIA_TEST_GAIACPP.")
    home = Path(os.environ["GAIA_HOME"])
    home.mkdir()
    settings = home / "config.json"
    settings.write_text(
        json.dumps({"default_model": DEFAULT_MODEL_NAME, "harness_mode": "full"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "GAIA_CONFIG_DIR", home)
    monkeypatch.setattr(config, "GAIA_CONFIG_FILE", settings)
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(home))
    monkeypatch.setenv("GAIA_CONFIG_FILE", str(settings))
    monkeypatch.setenv("GAIA_DAEMON_HOME", str(home / "host"))
    monkeypatch.setenv("GAIA_GAIACPP_PATH", str(binary))
    monkeypatch.setenv("LEMONADE_BASE_URL", model_server.base_url)
    monkeypatch.chdir(tmp_path)
    for name in (
        "GAIA_MODEL_ID",
        "GAIA_BASE_URL",
        "GAIA_CPP_BASE_URL",
        "GAIA_API_KEY",
        "LEMONADE_API_KEY",
        "GAIA_LEMONADE_EMBEDDED",
    ):
        monkeypatch.delenv(name, raising=False)

    with AgentSidecarManager(builtin_specs()["gaia"], mode="user") as manager:
        assert manager.program == "gaiacpp"
        assert Path(psutil.Process(manager.pid).exe()).samefile(binary)
        yield SidecarProxy(
            manager.base_url,
            agent_id="gaia",
            auth_token=manager.auth_token,
            timeout=60.0,
        )


def test_health_is_the_flagship_not_email(live_gaia_proxy):
    assert live_gaia_proxy.health()["service"] == "gaia-agent-gaia"


def test_shipped_contract_clears_the_profile_floor(live_gaia_proxy):
    """Guards a floor set above what is actually published — which would
    refuse every install with an 'update it from the Hub' message that no
    update can satisfy."""
    api_version = live_gaia_proxy.version()["apiVersion"]
    assert api_version_supported(GAIA_PROFILE, api_version), (
        f"the sidecar ships contract {api_version} but GAIA_PROFILE requires "
        f"{GAIA_PROFILE.min_api_version} — no released binary would be accepted"
    )


@pytest.mark.parametrize("model_server", [True, False], indirect=True)
def test_init_answers_the_readiness_contract(live_gaia_proxy, model_server):
    """200 or 503 with a body either way; a 503 is "not ready", not a fault,
    and must never reach the caller as an exception."""
    status_code, body = live_gaia_proxy.init()
    assert status_code == (200 if model_server.downloaded else 503), body
    assert body["ready"] is bool(model_server.downloaded)
    assert body["model"]["id"] == DEFAULT_MODEL_NAME
    assert not model_server.downloads
    if status_code == 503:
        assert body.get("hint"), "a not-ready answer must say what to do next"


def test_query_relays_to_a_terminal_answer(live_gaia_proxy, model_server):
    """The whole path: the body the relay builds is accepted, the SSE frames
    parse, and the run ends with exactly one terminal UI event."""
    handler = SSEOutputHandler()
    relay_query(
        handler,
        live_gaia_proxy,
        query="Say hello.",
        context=[],
        profile=GAIA_PROFILE,
        session_id="live-relay-test",
        read_timeout=60.0,
    )

    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    types = [e["type"] for e in events]
    assert "agent_error" not in types, events
    terminals = [t for t in types if t == "answer"]
    assert len(terminals) == 1, f"expected exactly one answer, got {types}"
    assert events[-1]["content"].strip() == ANSWER
    assert model_server.chats == [DEFAULT_MODEL_NAME]
    assert not model_server.downloads


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
