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

from gaia.llm import lemonade_client as lc

GEMMA = lc.DEFAULT_MODEL_NAME
QWEN = lc.LARGE_DEFAULT_MODEL_NAME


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
