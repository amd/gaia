# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A caller that names no vision model reads images with the saved one (#4241).

Telegram photos, ``LemonadeProvider.vision``, ``StructuredVLMExtractor`` and
``init_vlm()`` used to load Gemma whatever the settings said.

No Lemonade server required.
"""

from unittest.mock import MagicMock, patch

import pytest

from gaia.config import GaiaConfig
from gaia.llm import lemonade_client as lc
from gaia.llm.providers.lemonade import LemonadeProvider
from gaia.llm.vlm_client import VLMClient, VLMExtractionError
from gaia.messaging.ingest import ingest_image_to_vlm
from gaia.vlm import StructuredVLMExtractor, VLMToolsMixin
from tests.unit.image_bytes import PNG

GEMMA = lc.DEFAULT_MODEL_NAME
QWEN = lc.LARGE_DEFAULT_MODEL_NAME
PICKED = "Qwen3-VL-4B-Instruct-GGUF"
# An NPU model that reads no images.
NPU = "qwen3-4b-FLM"
CLOUD = "fireworks.kimi-k2p6"
# A cloud provider GAIA knows only from Lemonade's catalog.
GATEWAY = "opencode.big-model"
GATEWAY_FLM = "opencode.big-model-FLM"
_OK = {"choices": [{"message": {"content": "a red square"}}]}


@pytest.fixture
def backend():
    server = MagicMock(base_url="http://127.0.0.1:59993/api/v1")
    server.list_models.return_value = {
        "data": [{"id": name, "downloaded": True} for name in (GEMMA, QWEN, PICKED)]
    }
    server.health_check.return_value = {"all_models_loaded": []}
    server.chat_completions.return_value = _OK
    with patch("gaia.llm.lemonade_client.LemonadeClient", return_value=server):
        yield server


@pytest.fixture
def photo(tmp_path):
    path = tmp_path / "photo.png"
    path.write_bytes(PNG)
    return str(path)


def _telegram(photo):
    ingest_image_to_vlm(photo)


def _provider(_photo):
    LemonadeProvider().vision([PNG], "What is this?")


def _extractor(_photo):
    StructuredVLMExtractor().vlm.extract_from_image(PNG)


def _image_tools(photo):
    host = VLMToolsMixin()
    host.init_vlm()
    host._analyze_image(photo)


CALLERS = pytest.mark.parametrize(
    "read", [_telegram, _provider, _extractor, _image_tools]
)


@CALLERS
@pytest.mark.parametrize(
    "saved,expected",
    [
        ({}, GEMMA),
        ({"default_model": QWEN}, QWEN),
        ({"default_model": QWEN, "vision_model": PICKED}, PICKED),
    ],
    ids=["nothing-saved", "default-model", "vision-model"],
)
def test_images_are_read_with_the_saved_model(backend, photo, read, saved, expected):
    GaiaConfig(**saved).save()
    read(photo)
    assert backend.chat_completions.call_args.kwargs["model"] == expected


def test_a_named_model_still_wins(backend):
    GaiaConfig(default_model=QWEN).save()
    assert VLMClient(vlm_model=GEMMA).vlm_model == GEMMA


def test_an_agent_reads_images_with_the_model_it_chats_on(backend):
    host = VLMToolsMixin()
    host.model_id = QWEN
    host.init_vlm()
    assert host.vlm_model == QWEN


@pytest.fixture
def cloud_catalog(backend, monkeypatch):
    """Cloud models are known only once the catalog was read; each test starts before that."""
    monkeypatch.setattr(lc, "_CLOUD_MODELS", {})
    monkeypatch.setattr(lc, "_CLOUD_PROVIDERS", frozenset())
    monkeypatch.setattr(lc, "_LISTED_LOCAL", frozenset())
    catalog = {
        "data": [
            *backend.list_models.return_value["data"],
            *(
                {"id": name, "recipe": "cloud", "labels": ["vision"]}
                for name in (CLOUD, GATEWAY, GATEWAY_FLM)
            ),
        ]
    }

    def list_models(**_kwargs):
        lc.record_cloud_models(catalog)
        return catalog

    backend.list_models.side_effect = list_models
    return list_models


def _models_asked(backend):
    return [c.kwargs["model"] for c in backend.chat_completions.call_args_list]


def _client(_photo):
    VLMClient().extract_from_image(PNG)


def _provider_on_a_local_model(_photo):
    LemonadeProvider(model=QWEN).vision([PNG], "What is this?")


def _agent_on_a_cloud_model(photo):
    host = VLMToolsMixin()
    host.model_id = CLOUD
    host.init_vlm()
    host._analyze_image(photo)


@pytest.mark.parametrize("cloud", [CLOUD, GATEWAY])
@pytest.mark.parametrize("key", ["last_model", "default_model"])
@pytest.mark.parametrize(
    "read",
    [
        _telegram,
        _client,
        _provider,
        _provider_on_a_local_model,
        _extractor,
        _image_tools,
        _agent_on_a_cloud_model,
    ],
)
def test_pictures_stay_local_when_chat_runs_on_a_cloud_model(
    backend, photo, cloud_catalog, read, key, cloud
):
    """Two in a row: the first one reads the catalog that names the cloud models."""
    GaiaConfig(**{"default_model": QWEN, key: cloud}).save()
    read(photo)
    read(photo)
    expected = QWEN if key == "last_model" else GEMMA
    assert _models_asked(backend) == [expected, expected]


def test_a_gateway_id_that_looks_like_an_npu_model_gets_no_pictures(
    backend, photo, cloud_catalog
):
    """Such an id reads the catalog while the model is being picked."""

    def is_cloud(model):
        cloud_catalog()
        return lc.is_cloud_model(model)

    backend._is_cloud_model.side_effect = is_cloud
    GaiaConfig(default_model=GATEWAY_FLM).save()
    _telegram(photo)
    assert _models_asked(backend) == [GEMMA]


def test_a_cloud_model_the_user_picked_to_read_images_is_used(
    backend, photo, cloud_catalog
):
    GaiaConfig(default_model=QWEN, vision_model=CLOUD).save()
    _telegram(photo)
    assert _models_asked(backend) == [CLOUD]


def test_the_last_app_model_on_the_npu_does_not_turn_photos_off(backend, photo):
    GaiaConfig(default_model=QWEN, last_model=NPU).save()
    _telegram(photo)
    assert _models_asked(backend) == [QWEN]


def test_the_reason_images_are_off_is_looked_up_with_the_callers_key(backend):
    def client(api_key=None, **_kwargs):
        if api_key != "test-key":
            backend.list_models.side_effect = lc.LemonadeClientError("401")
        return backend

    GaiaConfig(default_model=NPU).save()
    with patch("gaia.llm.lemonade_client.LemonadeClient", side_effect=client):
        with pytest.raises(VLMExtractionError, match="runs on the NPU"):
            VLMClient(api_key="test-key")


def test_an_npu_chat_that_reads_no_images_says_why(backend, photo):
    GaiaConfig(default_model=NPU).save()
    with pytest.raises(VLMExtractionError, match="runs on the NPU"):
        VLMClient()
    result = ingest_image_to_vlm(photo)
    assert result["status"] == "error"
    assert "runs on the NPU" in result["error"]
    host = VLMToolsMixin()
    host.init_vlm()
    assert "runs on the NPU" in host._analyze_image(photo)["error"]
    backend.chat_completions.assert_not_called()
