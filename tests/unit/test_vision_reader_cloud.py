# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud vision routing in ``vision_reader()`` and ``resolve_default_vision_model()``.

When chatting on a cloud model whose Lemonade catalog entry carries the
``vision`` label and ``vision_model`` is not pinned in ``GaiaConfig``,
``vision_reader()`` (and ``resolve_default_vision_model()`` once the catalog
cache is warm) should return the active cloud chat model directly instead of
cold-loading a local VLM.

No Lemonade server required.
"""

from unittest.mock import MagicMock

import pytest

from gaia import config as config_mod
from gaia.llm import lemonade_client as lc

GEMMA = lc.DEFAULT_MODEL_NAME
QWEN = lc.LARGE_DEFAULT_MODEL_NAME

VENICE_PROVIDER = {
    "id": "venice",
    "name": "Venice",
    "base_url": "https://api.venice.ai/api/v1",
    "auth_header_name": "Authorization",
    "auth_header_prefix": "Bearer ",
}

OPENROUTER_PROVIDER = {
    "id": "openrouter",
    "name": "OpenRouter",
    "base_url": "https://openrouter.ai/api/v1",
    "auth_header_name": "Authorization",
    "auth_header_prefix": "Bearer ",
}

TOGETHER_PROVIDER = {
    "id": "together",
    "name": "Together",
    "base_url": "https://api.together.xyz/v1",
    "auth_header_name": "Authorization",
    "auth_header_prefix": "Bearer ",
}


@pytest.fixture(autouse=True)
def _stub_keyring(monkeypatch):
    monkeypatch.setattr("gaia.connectors.store.peek_secret", lambda _slot: None)


def _save_providers(*entries):
    import json

    config_mod.GAIA_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    config_mod.GAIA_CONFIG_FILE.write_text(
        json.dumps({"cloud_providers": list(entries)}), encoding="utf-8"
    )


def _mock_upstream_models(monkeypatch, payload, status_code=200):
    calls = []

    class _Resp:
        def __init__(self):
            self.status_code = status_code

        def json(self):
            return payload

    def fake_get(url, headers=None, timeout=None, allow_redirects=True, proxies=None):
        calls.append(
            {
                "url": url,
                "headers": headers,
                "timeout": timeout,
                "allow_redirects": allow_redirects,
            }
        )
        return _Resp()

    monkeypatch.setattr("requests.get", fake_get)
    return calls


@pytest.fixture
def config(monkeypatch):
    def use(default=GEMMA, last_model=None, vision_model=None):
        monkeypatch.setattr(lc, "resolve_default_chat_model", lambda: default)

        def load(cls):
            saved = cls()
            saved.vision_model = vision_model
            saved.last_model = last_model
            return saved

        monkeypatch.setattr("gaia.config.GaiaConfig.load", classmethod(load))

    use()
    return use


def _mock_client(*catalog_entries, loaded=()):
    client = MagicMock()
    client.base_url = "http://127.0.0.1:59993/api/v1"
    client.list_models.return_value = {"data": list(catalog_entries)}
    client.health_check.return_value = {
        "all_models_loaded": [{"model_name": name} for name in loaded]
    }
    return client


@pytest.mark.parametrize(
    "chat_model",
    [
        "fireworks.deepseek-v4",
        "fireworks.qwen3-vl",
        "amd.gpt-4o",
        "fireworks.custom-multimodal-1",
    ],
)
def test_cloud_model_with_catalog_vision_label_routes_directly(config, chat_model):
    config(vision_model=None)
    client = _mock_client(
        {"id": chat_model, "labels": ["cloud", "vision"], "downloaded": True}
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == chat_model
    assert reason is None
    client.list_models.assert_called_once_with(show_all=True)


@pytest.mark.parametrize(
    "chat_model",
    [
        "fireworks.kimi-k2-instruct",
        "fireworks.qwen3-coder-480b",
        "fireworks.glm-4p6",
        "fireworks.deepseek-v3p1",
    ],
)
def test_text_only_cloud_model_without_vision_label_falls_back_to_local_vlm(
    config, chat_model
):
    config(vision_model=None)
    client = _mock_client(
        {"id": chat_model, "labels": ["cloud"], "downloaded": True},
        {"id": GEMMA, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == GEMMA
    assert reason is None


def test_direct_anthropic_claude_id_falls_back_to_local_vlm(config):
    config(vision_model=None)
    client = _mock_client({"id": GEMMA, "downloaded": True})

    model, reason = lc.vision_reader("claude-sonnet-4-5", client)

    assert model == GEMMA
    assert reason is None


def test_explicit_vision_model_pin_is_respected(config):
    config(vision_model=QWEN)
    chat_model = "fireworks.deepseek-v4"
    client = _mock_client(
        {"id": chat_model, "labels": ["cloud", "vision"], "downloaded": True},
        {"id": QWEN, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == QWEN
    assert reason is None


def test_catalog_error_for_cloud_model_falls_back_cleanly(config):
    config(vision_model=None)
    chat_model = "fireworks.deepseek-v4"
    client = _mock_client()
    client.list_models.side_effect = lc.LemonadeClientError("catalog offline")

    model, reason = lc.vision_reader(chat_model, client)

    assert model == GEMMA
    assert reason is None


def test_resolve_default_vision_model_uses_cached_cloud_vision_label(config):
    config(vision_model=None)
    chat_model = "fireworks.deepseek-v4"
    lc.record_cloud_models(
        {
            "data": [
                {
                    "id": chat_model,
                    "recipe": "cloud",
                    "labels": ["cloud", "vision"],
                },
                {
                    "id": "fireworks.kimi-k2-instruct",
                    "recipe": "cloud",
                    "labels": ["cloud"],
                },
            ]
        }
    )
    try:
        assert lc.resolve_default_vision_model(chat_model) == chat_model
        assert lc.resolve_default_vision_model("fireworks.kimi-k2-instruct") == GEMMA
        config(vision_model=QWEN)
        assert lc.resolve_default_vision_model(chat_model) == QWEN
    finally:
        lc.record_cloud_models({"data": []})


def test_venice_supports_vision_routes_directly(config, monkeypatch):
    _save_providers(VENICE_PROVIDER)
    config(vision_model=None)
    chat_model = "venice.abliteration-abliterated-model-large-flash-v2"
    _mock_upstream_models(
        monkeypatch,
        {
            "data": [
                {
                    "id": "abliteration-abliterated-model-large-flash-v2",
                    "model_spec": {"capabilities": {"supportsVision": True}},
                }
            ]
        },
    )
    client = _mock_client(
        {"id": chat_model, "recipe": "cloud", "labels": ["cloud"], "downloaded": True},
        {"id": GEMMA, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == chat_model
    assert reason is None
    assert lc.resolve_default_vision_model(chat_model) == chat_model


def test_venice_supports_vision_false_falls_back_to_local_vlm(config, monkeypatch):
    _save_providers(VENICE_PROVIDER)
    config(vision_model=None)
    chat_model = "venice.qwen3-coder-480b"
    _mock_upstream_models(
        monkeypatch,
        {
            "data": [
                {
                    "id": "qwen3-coder-480b",
                    "model_spec": {"capabilities": {"supportsVision": False}},
                }
            ]
        },
    )
    client = _mock_client(
        {"id": chat_model, "recipe": "cloud", "labels": ["cloud"], "downloaded": True},
        {"id": GEMMA, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == GEMMA
    assert reason is None
    assert lc.resolve_default_vision_model(chat_model) == GEMMA


@pytest.mark.parametrize(
    ("provider", "chat_model", "upstream_entry"),
    [
        (
            OPENROUTER_PROVIDER,
            "openrouter.openai/gpt-4o",
            {
                "id": "openai/gpt-4o",
                "architecture": {"input_modalities": ["text", "image"]},
            },
        ),
        (
            TOGETHER_PROVIDER,
            "together.qwen-vl",
            {
                "id": "qwen-vl",
                "capabilities": {"vision": True},
            },
        ),
    ],
)
def test_openrouter_and_generic_capabilities_route_directly(
    config, monkeypatch, provider, chat_model, upstream_entry
):
    _save_providers(provider)
    config(vision_model=None)
    _mock_upstream_models(monkeypatch, {"data": [upstream_entry]})
    client = _mock_client(
        {"id": chat_model, "recipe": "cloud", "labels": ["cloud"], "downloaded": True},
        {"id": GEMMA, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == chat_model
    assert reason is None
    assert lc.resolve_default_vision_model(chat_model) == chat_model


def test_added_provider_with_lemonade_vision_label_skips_upstream_fetch(
    config, monkeypatch
):
    _save_providers(VENICE_PROVIDER)
    config(vision_model=None)
    calls = _mock_upstream_models(monkeypatch, {"data": []})
    chat_model = "venice.vl-model"
    client = _mock_client(
        {
            "id": chat_model,
            "recipe": "cloud",
            "labels": ["cloud", "vision"],
            "downloaded": True,
        },
        {"id": GEMMA, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == chat_model
    assert reason is None
    assert calls == []

    lc.record_cloud_models(
        {
            "data": [
                {
                    "id": chat_model,
                    "recipe": "cloud",
                    "labels": ["cloud", "vision"],
                }
            ]
        }
    )
    try:
        assert lc.resolve_default_vision_model(chat_model) == chat_model
        assert calls == []
    finally:
        lc.record_cloud_models({"data": []})


@pytest.mark.parametrize("chat_model", ["fireworks.kimi-k2-instruct", "amd.gpt-4o"])
def test_builtin_provider_without_vision_label_skips_upstream_fetch(
    config, monkeypatch, chat_model
):
    config(vision_model=None)
    calls = _mock_upstream_models(monkeypatch, {"data": []})
    client = _mock_client(
        {"id": chat_model, "recipe": "cloud", "labels": ["cloud"], "downloaded": True},
        {"id": GEMMA, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == GEMMA
    assert reason is None
    assert lc.resolve_default_vision_model(chat_model) == GEMMA
    assert calls == []


def test_explicit_vision_model_pin_wins_over_upstream_vision_capability(
    config, monkeypatch
):
    _save_providers(VENICE_PROVIDER)
    config(vision_model=QWEN)
    chat_model = "venice.abliteration-abliterated-model-large-flash-v2"
    calls = _mock_upstream_models(
        monkeypatch,
        {
            "data": [
                {
                    "id": "abliteration-abliterated-model-large-flash-v2",
                    "model_spec": {"capabilities": {"supportsVision": True}},
                }
            ]
        },
    )
    client = _mock_client(
        {"id": chat_model, "recipe": "cloud", "labels": ["cloud"], "downloaded": True},
        {"id": QWEN, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == QWEN
    assert reason is None
    assert lc.resolve_default_vision_model(chat_model) == QWEN
    assert calls == []
