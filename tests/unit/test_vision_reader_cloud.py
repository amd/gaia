# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud vision routing in ``vision_reader()``.

When chatting on a vision-capable cloud model and ``vision_model`` is not
pinned in ``GaiaConfig``, ``vision_reader()`` should return the active cloud
chat model directly instead of cold-loading a local VLM.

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
        "claude-sonnet-4-5",
        "amd.gpt-4o",
        "amd.gpt-5",
        "amd.gemini-2.5-pro",
        "fireworks.qwen3-vl",
        "fireworks.kimi-k2",
        "fireworks.glm-4.5v",
        "fireworks.llama-4-maverick",
        "amd.pixtral-large",
    ],
)
def test_known_cloud_vision_family_routes_directly(config, chat_model):
    config(vision_model=None)
    client = _mock_client()

    model, reason = lc.vision_reader(chat_model, client)

    assert model == chat_model
    assert reason is None
    client.list_models.assert_not_called()


def test_cloud_model_with_catalog_vision_label_routes_directly(config):
    config(vision_model=None)
    chat_model = "fireworks.custom-multimodal-1"
    client = _mock_client(
        {"id": chat_model, "labels": ["cloud", "vision"], "downloaded": True}
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == chat_model
    assert reason is None


def test_explicit_vision_model_pin_is_respected(config):
    config(vision_model=QWEN)
    client = _mock_client({"id": QWEN, "downloaded": True})

    model, reason = lc.vision_reader("fireworks.deepseek-v4", client)

    assert model == QWEN
    assert reason is None


def test_non_vision_cloud_model_falls_back_to_local_vlm(config):
    config(vision_model=None)
    chat_model = "fireworks.deepseek-v3p1"
    client = _mock_client(
        {"id": chat_model, "labels": ["cloud"], "downloaded": True},
        {"id": GEMMA, "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == GEMMA
    assert reason is None


def test_catalog_error_for_unknown_cloud_model_falls_back_cleanly(config):
    config(vision_model=None)
    chat_model = "fireworks.deepseek-v3p1"
    client = _mock_client()
    client.list_models.side_effect = lc.LemonadeClientError("catalog offline")

    model, reason = lc.vision_reader(chat_model, client)

    assert model == GEMMA
    assert reason is None
