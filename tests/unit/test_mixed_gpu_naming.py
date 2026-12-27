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
    FreeMemory,
    GpuMemoryUse,
    ModelFitError,
    OsMemory,
    capacity_from_system_info,
    free_memory,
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


def test_capacity_beside_an_igpu_is_the_discrete_card_llama_cpp_loads_on():
    # llama.cpp loads only on discrete GPUs when it finds one (#10116).
    capacity = capacity_from_system_info(_info())
    assert (capacity.memory_source, capacity.gpu_name) == ("AMD GPU", DGPU)
    assert capacity.memory_gb == pytest.approx(24.0)
    assert capacity.carve_out_gb == 0.0


@pytest.mark.parametrize("igpu_first", [True, False])
def test_report_order_does_not_change_which_gpu_is_sized(igpu_first):
    igpu, dgpu = _devices()["amd_gpu"]
    devices = {"amd_gpu": [igpu, dgpu] if igpu_first else [dgpu, igpu]}
    capacity = capacity_from_system_info(_info(devices))
    assert (capacity.gpu_name, capacity.memory_gb) == (DGPU, pytest.approx(24.0))


def test_discrete_card_under_its_own_key_wins_over_the_igpu():
    igpu, dgpu = _devices()["amd_gpu"]
    capacity = capacity_from_system_info(
        _info({"amd_igpu": [igpu], "amd_dgpu": [dgpu]})
    )
    assert (capacity.gpu_name, capacity.memory_gb) == (DGPU, pytest.approx(24.0))


def test_a_lone_igpu_is_still_sized_by_its_own_pool():
    igpu, _ = _devices()["amd_gpu"]
    capacity = capacity_from_system_info(_info({"amd_gpu": [igpu]}))
    assert (capacity.memory_source, capacity.gpu_name) == ("AMD iGPU", IGPU)
    assert capacity.memory_gb == pytest.approx(63.0)


def test_an_unavailable_discrete_card_leaves_the_igpu_sized():
    igpu, dgpu = _devices()["amd_gpu"]
    devices = {"amd_gpu": [igpu, {**dgpu, "available": False}]}
    capacity = capacity_from_system_info(_info(devices))
    assert (capacity.memory_source, capacity.gpu_name) == ("AMD iGPU", IGPU)


def test_a_discrete_card_without_its_memory_is_loud_not_the_igpu_pool():
    igpu, dgpu = _devices()["amd_gpu"]
    devices = {"amd_gpu": [igpu, {k: v for k, v in dgpu.items() if k != "vram_gb"}]}
    with pytest.raises(ModelFitError, match="RX 7900 XTX"):
        capacity_from_system_info(_info(devices))


def test_free_memory_beside_an_igpu_is_the_discrete_cards():
    # The iGPU has 62 GB of shared RAM free; none of it is the card's.
    os_memory = OsMemory(
        ram_total_gb=64.0,
        ram_available_gb=60.0,
        swap_free_gb=8.0,
        gpus=(GpuMemoryUse(24.0, 4.0, 0.0, 0.0), GpuMemoryUse(0.5, 0.1, 62.5, 1.0)),
    )
    free = free_memory(_info(), os_memory)
    assert free == FreeMemory(20.0, 20.0)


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
        monkeypatch.setattr(
            "gaia.llm.lemonade_client.LemonadeClient.get_system_info",
            lambda self, **_: routes.get("/system-info", {}),
        )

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
