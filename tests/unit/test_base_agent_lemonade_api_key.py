# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Tests for the base Agent's Lemonade context-overflow health probe.

Issue #1139: the probe must carry ``Authorization: Bearer <key>`` when
``LEMONADE_API_KEY`` is set. Issue #2884: its loaded-context comparison must
use the active device profile, including when the agent resolves the device
from persisted configuration.

This probe runs in EVERY GAIA agent on context-overflow recovery — leaving
it unauthenticated would 401 against any remote authenticated Lemonade.
"""

import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def _minimal_agent():
    """Construct an Agent subclass with the abstract method stubbed.

    ``skip_lemonade=True`` avoids the LemonadeManager.ensure_ready call,
    so this fixture stays a pure unit test (no network, no subprocess).
    """
    from gaia.agents.base.agent import Agent

    class _StubAgent(Agent):
        def _register_tools(self):
            return None

    return _StubAgent(skip_lemonade=True, silent_mode=True)


@patch("httpx.get")
@patch("gaia.llm.lemonade_manager.LemonadeManager.get_base_url")
def test_is_loaded_ctx_too_small_sends_authorization_header_when_key_set(
    mock_get_base_url, mock_httpx_get, _minimal_agent
):
    mock_get_base_url.return_value = "http://localhost:13305/api/v1"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"all_models_loaded": []}
    mock_httpx_get.return_value = mock_resp

    with patch.dict(os.environ, {"LEMONADE_API_KEY": "abc-1139"}, clear=False):
        _minimal_agent._is_loaded_ctx_too_small()

    headers = mock_httpx_get.call_args.kwargs.get("headers")
    assert headers == {"Authorization": "Bearer abc-1139"}


@patch("httpx.get")
@patch("gaia.llm.lemonade_manager.LemonadeManager.get_base_url")
def test_is_loaded_ctx_too_small_omits_authorization_header_when_no_key(
    mock_get_base_url, mock_httpx_get, _minimal_agent
):
    mock_get_base_url.return_value = "http://localhost:13305/api/v1"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"all_models_loaded": []}
    mock_httpx_get.return_value = mock_resp

    env_no_key = {k: v for k, v in os.environ.items() if k != "LEMONADE_API_KEY"}
    with patch.dict(os.environ, env_no_key, clear=True):
        _minimal_agent._is_loaded_ctx_too_small()

    headers = mock_httpx_get.call_args.kwargs.get("headers")
    assert headers == {}, f"Expected empty headers dict, got {headers}"


@pytest.mark.parametrize(
    ("device", "loaded_ctx", "expected_too_small"),
    [
        ("npu", 32768, False),
        ("npu", 16384, True),
        ("gpu", 32768, False),
        (None, 16384, True),
    ],
)
@patch("httpx.get")
@patch("gaia.llm.lemonade_manager.LemonadeManager.get_base_url")
def test_is_loaded_ctx_too_small_judges_the_default_model_by_its_window(
    mock_get_base_url,
    mock_httpx_get,
    device,
    loaded_ctx,
    expected_too_small,
    monkeypatch,
):
    """No model_id: the default model's own window decides, not the device."""
    from gaia.agents.base.agent import Agent

    class _DeviceAgent(Agent):
        def _register_tools(self):
            return None

    agent = _DeviceAgent(skip_lemonade=True, silent_mode=True, device=device)
    monkeypatch.setattr(
        "gaia.agents.base.agent.resolve_default_chat_model",
        lambda: "gemma4-it-e2b-FLM",
    )
    mock_get_base_url.return_value = "http://localhost:13305/api/v1"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "all_models_loaded": [
            {
                "type": "llm",
                "model_name": "gemma4-it-e2b-FLM",
                "recipe_options": {"ctx_size": loaded_ctx},
            }
        ]
    }
    mock_httpx_get.return_value = mock_resp

    assert agent._is_loaded_ctx_too_small() is expected_too_small


@pytest.mark.parametrize(
    ("model_name", "loaded_ctx", "expected_too_small"),
    [
        ("gemma4-it-e2b-FLM", 32768, False),
        # A GGUF model on an NPU-profile machine is undersized at the FLM ceiling.
        ("Gemma-4-E4B-it-GGUF", 32768, True),
        ("Gemma-4-E4B-it-GGUF", 65536, False),
    ],
)
@patch("httpx.get")
@patch("gaia.llm.lemonade_manager.LemonadeManager.get_base_url")
def test_is_loaded_ctx_too_small_judges_each_model_by_its_own_window(
    mock_get_base_url, mock_httpx_get, model_name, loaded_ctx, expected_too_small
):
    from gaia.agents.base.agent import Agent

    class _DeviceAgent(Agent):
        def _register_tools(self):
            return None

    agent = _DeviceAgent(
        skip_lemonade=True, silent_mode=True, device="npu", model_id=model_name
    )
    mock_get_base_url.return_value = "http://localhost:13305/api/v1"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "all_models_loaded": [
            {
                "type": "llm",
                "model_name": model_name,
                "recipe_options": {"ctx_size": loaded_ctx},
            }
        ]
    }
    mock_httpx_get.return_value = mock_resp

    assert agent._is_loaded_ctx_too_small() is expected_too_small


@pytest.mark.parametrize("model", ["fireworks.gemma-4-31b-it", "amd.gemma-4-31b-it"])
def test_cloud_context_error_never_probes_local_model(
    monkeypatch, _minimal_agent, model
):
    probe = MagicMock()
    monkeypatch.setattr("httpx.get", probe)
    _minimal_agent.model_id = model

    assert _minimal_agent._is_loaded_ctx_too_small() is False
    probe.assert_not_called()


@pytest.mark.parametrize("model", ["fireworks.gemma-4-31b-it", "amd.gemma-4-31b-it"])
def test_cloud_startup_checks_server_without_loading_local_chat(monkeypatch, model):
    from gaia.agents.base.agent import Agent

    class CloudAgent(Agent):
        def _register_tools(self):
            return None

    health = MagicMock(return_value={"status": "ok"})
    local_init = MagicMock()
    monkeypatch.setattr("gaia.llm.lemonade_client.LemonadeClient.health_check", health)
    monkeypatch.setattr(
        "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready", local_init
    )

    agent = CloudAgent(model_id=model, silent_mode=True)

    assert agent.model_id == model
    health.assert_called_once()
    local_init.assert_not_called()


@pytest.mark.parametrize("warm_cache", [False, True])
def test_catalog_discovered_cloud_agent_skips_local_preload(monkeypatch, warm_cache):
    from gaia.agents.base.agent import CLOUD_MAX_OUTPUT_TOKENS, Agent
    from gaia.llm.lemonade_client import LemonadeClient, record_cloud_models

    class CloudAgent(Agent):
        def _register_tools(self):
            return None

    catalog = {"data": [{"id": "opencode.big-model", "recipe": "cloud"}]}
    health = MagicMock(return_value={"status": "ok"})
    local_init = MagicMock()
    listed = MagicMock()

    def list_models(self):
        listed()
        record_cloud_models(catalog)
        return catalog

    eviction_cloud = []

    def context_eviction(mode, model, *, cloud):
        eviction_cloud.append(cloud)
        return False

    monkeypatch.setattr(
        "gaia.agents.base.agent.resolve_context_eviction", context_eviction
    )
    monkeypatch.setattr(LemonadeClient, "list_models", list_models)
    monkeypatch.setattr(LemonadeClient, "health_check", health)
    monkeypatch.setattr(
        "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready", local_init
    )
    record_cloud_models(catalog if warm_cache else {"data": []})
    try:
        agent = CloudAgent(model_id="opencode.big-model", silent_mode=True)
        assert agent.model_id == "opencode.big-model"
        assert agent.chat.config.max_tokens == CLOUD_MAX_OUTPUT_TOKENS
        assert eviction_cloud == [True]
        assert listed.call_count == (0 if warm_cache else 1)
        health.assert_called_once()
        local_init.assert_not_called()
    finally:
        record_cloud_models({"data": []})


def test_cold_cloud_catalog_failure_never_falls_through_to_local_preload(monkeypatch):
    from gaia.agents.base.agent import Agent
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        LemonadeClientError,
        record_cloud_models,
    )

    class CloudAgent(Agent):
        def _register_tools(self):
            return None

    preload = MagicMock()
    monkeypatch.setattr(
        "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready", preload
    )

    def unavailable(self):
        raise LemonadeClientError("catalog unavailable")

    monkeypatch.setattr(LemonadeClient, "list_models", unavailable)
    record_cloud_models({"data": []})
    with pytest.raises(LemonadeClientError, match="opencode.big-model"):
        CloudAgent(model_id="opencode.big-model", silent_mode=True)
    # Starting a stopped server is allowed; loading the model locally is not.
    assert preload.call_count == 1
    assert preload.call_args.kwargs["preload"] is False


def test_unregistered_dotted_local_model_starts_lemonade_then_classifies(
    monkeypatch,
):
    """A stopped server is started before the catalog is asked a second time."""
    from gaia.agents.base.agent import Agent
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        LemonadeClientError,
        record_cloud_models,
    )

    class LocalAgent(Agent):
        def _register_tools(self):
            return None

    model = "Qwen3.5-35B-A3B-Unlisted-GGUF"
    started = []
    calls = []

    def ensure_ready(**kwargs):
        calls.append(kwargs)
        if kwargs.get("preload") is False:
            started.append(True)
        return True

    def list_models(self, **_kwargs):
        if not started:
            raise LemonadeClientError("connection refused")
        return {"data": [{"id": model, "recipe": "llamacpp"}]}

    monkeypatch.setattr(
        "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready", ensure_ready
    )
    monkeypatch.setattr(LemonadeClient, "list_models", list_models)
    record_cloud_models({"data": []})
    LocalAgent(model_id=model, silent_mode=True)
    assert [c.get("preload", True) for c in calls] == [False, True]
    assert calls[1]["model"] == model


def test_known_dotted_local_model_starts_before_catalog_classification(monkeypatch):
    """A registered dotted local id can start Lemonade before catalog lookup."""
    from gaia.agents.base.agent import Agent
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        LemonadeClientError,
        record_cloud_models,
    )

    class LocalAgent(Agent):
        def _register_tools(self):
            return None

    local_init = MagicMock(return_value=True)
    monkeypatch.setattr(
        "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready", local_init
    )
    monkeypatch.setattr(
        LemonadeClient,
        "_is_cloud_model",
        lambda self, _model: (_ for _ in ()).throw(
            LemonadeClientError("catalog unavailable")
        ),
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.find_model_requirement",
        lambda _model: SimpleNamespace(
            feature_tier="full", withheld_features=frozenset()
        ),
    )
    record_cloud_models({"data": []})
    try:
        LocalAgent(model_id="user.Llama-3.2-3B-GGUF", silent_mode=True)
        assert local_init.call_count == 1
        assert local_init.call_args.kwargs["model"] == "user.Llama-3.2-3B-GGUF"
        assert "preload" not in local_init.call_args.kwargs
    finally:
        record_cloud_models({"data": []})


def test_local_agent_hands_its_model_to_ensure_ready(monkeypatch):
    """A cloud ``default_model`` must not decide preload for a local agent."""
    from gaia.agents.base.agent import Agent

    class LocalAgent(Agent):
        def _register_tools(self):
            return None

    local_init = MagicMock(return_value=True)
    monkeypatch.setattr(
        "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready", local_init
    )

    LocalAgent(model_id="Gemma-4-E4B-it-GGUF", silent_mode=True)

    assert local_init.call_args.kwargs["model"] == "Gemma-4-E4B-it-GGUF"


def test_cloud_agent_without_url_uses_isolated_embedded_endpoint(monkeypatch, tmp_path):
    import json

    from gaia.agents.base.agent import Agent

    class CloudAgent(Agent):
        def _register_tools(self):
            return None

    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.delenv("LEMONADE_API_KEY", raising=False)
    (tmp_path / "lemonade").mkdir()
    (tmp_path / "lemonade" / "state.json").write_text(
        json.dumps({"port": 63209, "api_key": "isolated-key"})
    )
    checked = []

    def health(client):
        checked.append((client.base_url, client.api_key))
        return {"status": "ok"}

    monkeypatch.setattr("gaia.llm.lemonade_client.LemonadeClient.health_check", health)
    agent = CloudAgent(model_id="fireworks.gemma-4-31b-it", silent_mode=True)

    assert checked == [("http://localhost:63209/api/v1", "isolated-key")]
    assert agent.chat.config.base_url == "http://localhost:63209/api/v1"
