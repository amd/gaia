# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A PC with an AMD iGPU and a discrete card: every GPU is listed, and a memory
figure is named after the GPU it belongs to, never the other one (#9934)."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gaia.llm.lemonade_manager import gpu_display_info, gpu_names
from gaia.llm.model_fit import (
    ModelFitError,
    capacity_from_system_info,
    reported_gpus,
)

FIXTURE = (
    Path(__file__).parents[1] / "fixtures" / "hardware" / "igpu_and_dgpu_linux.json"
)
IGPU = "AMD Radeon 8060S Graphics"
DGPU = "AMD Radeon RX 7900 XTX"


def _devices():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["devices"]


def _info(devices=None):
    return {
        "OS Version": "Linux",
        "Physical Memory": "64.0 GB",
        "devices": _devices() if devices is None else devices,
    }


def test_capacity_names_the_gpu_its_memory_belongs_to():
    capacity = capacity_from_system_info(_info())
    assert capacity.memory_source == "AMD iGPU"
    assert capacity.gpu_name == IGPU
    assert capacity.memory_gb == pytest.approx(63.0)


def test_capacity_on_a_discrete_card_names_that_card():
    capacity = capacity_from_system_info(
        _info({"amd_dgpu": [{"name": DGPU, "available": True, "vram_gb": 24}]})
    )
    assert (capacity.memory_source, capacity.gpu_name) == ("AMD GPU", DGPU)


@pytest.mark.parametrize("name", [None, "", "   "])
def test_an_unnamed_gpu_has_no_name_rather_than_a_blank_one(name):
    capacity = capacity_from_system_info(
        _info({"amd_dgpu": [{"name": name, "available": True, "vram_gb": 24}]})
    )
    assert capacity.gpu_name is None


def test_system_ram_has_no_gpu_name():
    capacity = capacity_from_system_info(_info({"cpu": {"available": True}}))
    assert capacity.gpu_name is None


def test_every_gpu_is_reported_with_its_own_memory():
    gpus = reported_gpus(_info())
    assert [(g.name, g.integrated, g.memory_gb) for g in gpus] == [
        (IGPU, True, pytest.approx(63.0)),
        (DGPU, False, 24.0),
    ]


def test_reported_gpus_skips_unavailable_and_keeps_unknown_memory():
    gpus = reported_gpus(
        _info(
            {
                "amd_dgpu": [{"name": DGPU, "available": True}],
                "nvidia_gpu": [{"name": "", "available": False}],
            }
        )
    )
    assert [(g.name, g.memory_gb) for g in gpus] == [(DGPU, None)]


def test_reported_gpus_rejects_a_non_object():
    with pytest.raises(ModelFitError):
        reported_gpus(["not", "a", "dict"])


def test_ui_gpu_list_names_every_gpu_discrete_first():
    assert gpu_names(_devices()) == [DGPU, IGPU]
    # The single name the UI shows stays the first of that list.
    assert gpu_display_info(_devices())[0] == gpu_names(_devices())[0]


def test_ui_gpu_list_leaves_out_unavailable_and_nameless_gpus():
    devices = {
        "amd_gpu": [
            {"name": DGPU, "available": True},
            {"name": "", "available": True},
            {"name": "Old card", "available": False},
        ]
    }
    assert gpu_names(devices) == [DGPU]
    assert gpu_names({}) == []


@pytest.fixture
def stub_lemonade(monkeypatch):
    import httpx

    class _Response:
        def __init__(self, payload, status_code=200):
            self._payload, self.status_code = payload, status_code

        def json(self):
            return self._payload

    class _Client:
        def __init__(self, routes):
            self._routes = routes

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

        async def get(self, url, **_kwargs):
            for suffix, payload in self._routes.items():
                if url.endswith(suffix):
                    return _Response(payload)
            return _Response({}, status_code=404)

    def apply(routes):
        monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: _Client(routes))

    return apply


@pytest.mark.allow_network
def test_system_status_lists_every_gpu(stub_lemonade):
    from gaia.ui.server import create_app

    stub_lemonade(
        {
            "/health": {"model_loaded": "Gemma-4-E4B-it-GGUF"},
            "/models": {"data": []},
            "/system-info": {"devices": _devices()},
        }
    )
    body = TestClient(create_app(db_path=":memory:")).get("/api/system/status").json()
    assert body["gpu_name"] == DGPU
    assert body["gpu_names"] == [DGPU, IGPU]


@pytest.mark.allow_network
def test_preflight_lists_every_gpu(stub_lemonade):
    from gaia.ui.server import create_app

    stub_lemonade({"/system-info": {"devices": _devices()}})
    body = (
        TestClient(create_app(db_path=":memory:"))
        .get("/api/onboarding/preflight")
        .json()
    )
    assert body["gpu_name"] == DGPU
    assert body["gpu_names"] == [DGPU, IGPU]
