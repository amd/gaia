# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Local vision-label routing in ``vision_reader()`` and ``resident_vision_model()``.

When chatting on a downloaded local model outside ``VISION_CHAT_MODELS`` whose
Lemonade catalog entry carries the ``vision`` label (and no ``vision_model``
is pinned in ``GaiaConfig``), ``vision_reader()`` and ``resident_vision_model()``
keep that model for reading images instead of evicting it for Gemma.

No Lemonade server required.
"""

from unittest.mock import MagicMock, patch

import pytest

from gaia.llm import lemonade_client as lc

GEMMA = lc.DEFAULT_MODEL_NAME
QWEN = lc.LARGE_DEFAULT_MODEL_NAME
LOCAL_VISION = "Qwen3.8-27B-GGUF"
CUSTOM_VISION = "user.Qwen4-35B-A3B-UD-IQ4_XS-GGUF"
TEXT_ONLY = "Qwen3-0.6B-GGUF"
NPU_TEXT_ONLY = "qwen3-4b-FLM"
NPU_UNTESTED_VISION = "gemma4-it-e2b-FLM"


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
    ("chat_model", "labels"),
    [
        (LOCAL_VISION, ["chat", "vision"]),
        (CUSTOM_VISION, ["chat", "custom", "vision"]),
    ],
)
def test_local_vision_labeled_chat_model_routes_directly(config, chat_model, labels):
    config(vision_model=None)
    client = _mock_client(
        {"id": chat_model, "labels": labels, "downloaded": True},
        {"id": GEMMA, "labels": ["chat", "vision"], "downloaded": True},
    )

    model, reason = lc.vision_reader(chat_model, client)

    assert model == chat_model
    assert reason is None


def test_local_text_only_chat_model_falls_back_to_gemma(config):
    config(vision_model=None)
    client = _mock_client(
        {"id": TEXT_ONLY, "labels": ["chat"], "downloaded": True},
        {"id": GEMMA, "labels": ["chat", "vision"], "downloaded": True},
    )

    model, reason = lc.vision_reader(TEXT_ONLY, client)

    assert model == GEMMA
    assert reason is None


def test_undownloaded_local_vision_model_falls_back_to_downloaded_reader(config):
    config(vision_model=None)
    client = _mock_client(
        {"id": LOCAL_VISION, "labels": ["chat", "vision"], "downloaded": False},
        {"id": GEMMA, "labels": ["chat", "vision"], "downloaded": True},
    )

    model, reason = lc.vision_reader(LOCAL_VISION, client)

    assert model == GEMMA
    assert reason is None


def test_npu_text_only_model_keeps_vision_off(config, monkeypatch):
    config(default=NPU_TEXT_ONLY, vision_model=None)
    client = _mock_client(
        {"id": NPU_TEXT_ONLY, "labels": ["chat"], "downloaded": True},
        {"id": GEMMA, "labels": ["chat", "vision"], "downloaded": True},
    )
    monkeypatch.setattr(lc, "LemonadeClient", lambda **_k: client)

    model, reason = lc.vision_reader(NPU_TEXT_ONLY, client)

    assert model is None
    assert reason is not None


def test_untested_npu_model_labeled_vision_keeps_vision_off(config, monkeypatch):
    config(default=NPU_UNTESTED_VISION, vision_model=None)
    assert NPU_UNTESTED_VISION not in lc.VISION_CHAT_MODELS
    client = _mock_client(
        {"id": NPU_UNTESTED_VISION, "labels": ["chat", "vision"], "downloaded": True},
        {"id": GEMMA, "labels": ["chat", "vision"], "downloaded": True},
    )
    monkeypatch.setattr(lc, "LemonadeClient", lambda **_k: client)

    model, reason = lc.vision_reader(NPU_UNTESTED_VISION, client)

    assert model is None
    assert reason is not None


def test_tested_npu_vision_model_reads_its_own_images(config, monkeypatch):
    npu = lc.NPU_DEFAULT_MODEL_NAME
    config(default=npu, vision_model=None)
    assert npu in lc.VISION_CHAT_MODELS
    client = _mock_client(
        {"id": npu, "labels": ["chat", "vision"], "downloaded": True},
        {"id": GEMMA, "labels": ["chat", "vision"], "downloaded": True},
    )
    monkeypatch.setattr(lc, "LemonadeClient", lambda **_k: client)

    model, reason = lc.vision_reader(npu, client)

    assert model == npu
    assert reason is None


def test_resident_vision_model_ignores_loaded_untested_npu_vision_model(config):
    config(vision_model=None)
    client = _mock_client(
        {"id": NPU_UNTESTED_VISION, "labels": ["chat", "vision"], "downloaded": True},
        loaded=(NPU_UNTESTED_VISION,),
    )

    assert lc.resident_vision_model(GEMMA, client=client) == GEMMA


@pytest.mark.parametrize("pinned", [GEMMA, QWEN])
def test_explicit_vision_model_pin_overrides_local_vision_chat_model(config, pinned):
    config(vision_model=pinned)
    client = _mock_client(
        {"id": LOCAL_VISION, "labels": ["chat", "vision"], "downloaded": True},
        {"id": pinned, "labels": ["chat", "vision"], "downloaded": True},
    )

    model, reason = lc.vision_reader(LOCAL_VISION, client)

    assert model == pinned
    assert reason is None


def test_resident_vision_model_keeps_loaded_untested_vision_model(config):
    config(vision_model=None)
    client = _mock_client(
        {"id": LOCAL_VISION, "labels": ["chat", "vision"], "downloaded": True},
        loaded=(LOCAL_VISION,),
    )

    assert lc.resident_vision_model(GEMMA, client=client) == LOCAL_VISION


def test_resident_vision_model_honors_explicit_vision_pin(config):
    config(vision_model=GEMMA)
    client = _mock_client(
        {"id": LOCAL_VISION, "labels": ["chat", "vision"], "downloaded": True},
        loaded=(LOCAL_VISION,),
    )

    assert lc.resident_vision_model(GEMMA, client=client) == GEMMA


def test_resident_vision_model_ignores_loaded_non_vision_model(config):
    config(vision_model=None)
    client = _mock_client(
        {"id": "LFM2-8B-A1B-GGUF", "labels": ["chat"], "downloaded": True},
        loaded=("LFM2-8B-A1B-GGUF",),
    )

    assert lc.resident_vision_model(GEMMA, client=client) == GEMMA


def test_resident_vision_model_handles_catalog_error_cleanly(config):
    config(vision_model=None)
    client = _mock_client(loaded=(LOCAL_VISION,))
    client.list_models.side_effect = lc.LemonadeClientError("catalog offline")

    with patch.object(lc.log, "warning") as warned:
        assert lc.resident_vision_model(GEMMA, client=client) == GEMMA

    assert warned.called


def test_resident_vision_model_ignores_loaded_cloud_vision_model(config):
    config(vision_model=None)
    cloud = "fireworks.deepseek-v4"
    client = _mock_client(
        {"id": cloud, "recipe": "cloud", "labels": ["cloud", "vision"]},
    )
    client.health_check.return_value = {
        "all_models_loaded": [{"model_name": cloud, "type": "llm", "recipe": "cloud"}]
    }

    assert lc.resident_vision_model(GEMMA, client=client) == GEMMA


def test_resident_vision_model_honors_pin_even_when_tested_model_is_loaded(config):
    config(vision_model=GEMMA)
    client = _mock_client(
        {"id": QWEN, "labels": ["chat", "vision"], "downloaded": True},
        loaded=(QWEN,),
    )

    assert lc.resident_vision_model(GEMMA, client=client) == GEMMA


def test_vision_reader_fetches_catalog_once_on_fallback(config):
    config(vision_model=None)
    client = _mock_client(
        {"id": TEXT_ONLY, "labels": ["chat"], "downloaded": True},
        {"id": "LFM2-8B-A1B-GGUF", "labels": ["chat"], "downloaded": True},
        {"id": GEMMA, "labels": ["chat", "vision"], "downloaded": True},
        loaded=("LFM2-8B-A1B-GGUF",),
    )

    model, reason = lc.vision_reader(TEXT_ONLY, client)

    assert model == GEMMA
    assert reason is None
    client.list_models.assert_called_once_with(show_all=True)
