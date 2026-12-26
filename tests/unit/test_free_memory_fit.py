# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A model load is judged against the memory free now, not the machine's total.

A 16 GB Linux laptop OOM-killed GAIA on first launch: Gemma-4-E4B always asked
for a 64K window, nothing checked free memory before a load, and first launch
ran setup twice and preloaded the model while setup was still loading it. These
tests pin each half of the fix on mocked machines, asserting the decision (the
window asked for, the load refused or sent), never a real load.
"""

from __future__ import annotations

import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from gaia.llm import lemonade_client as lc
from gaia.llm import model_fit, windows_commit, windows_gpu
from gaia.llm.model_fit import FreeMemory, GpuMemoryUse, OsMemory
from gaia.version import LEMONADE_VERSION

pytestmark = pytest.mark.real_free_memory

REPO_ROOT = Path(__file__).resolve().parents[2]
URL = "http://127.0.0.1:13305/api/v1"
GEMMA = lc.DEFAULT_MODEL_NAME
NPU_GEMMA = lc.NPU_DEFAULT_MODEL_NAME
QWEN = lc.LARGE_DEFAULT_MODEL_NAME
EMBEDDER = lc.DEFAULT_EMBEDDING_MODEL

CPU_16 = {"Physical Memory": "16 GB", "devices": {"amd_gpu": []}}
CPU_64 = {"Physical Memory": "64 GB", "devices": {"amd_gpu": []}}
LINUX_IGPU_16 = {
    "Physical Memory": "16 GB",
    "devices": {
        "amd_gpu": [
            {
                "available": True,
                "integrated": True,
                "vram_gb": 0.5,
                "virtual_mem_gb": 7.8,
            }
        ]
    },
}
STRIX_HALO_128 = {
    "Physical Memory": "128 GB",
    "devices": {
        "amd_gpu": [
            {
                "available": True,
                "integrated": True,
                "vram_gb": 96.0,
                "virtual_mem_gb": 15.8,
            }
        ]
    },
    "model_storage": {"free_bytes": 900e9},
}
NVIDIA_24 = {
    "Physical Memory": "64 GB",
    "devices": {"nvidia_gpu": [{"available": True, "vram_gb": 24.0}]},
}


def _ram(total, available, swap=0.0, gpus=()):
    return OsMemory(
        ram_total_gb=total,
        ram_available_gb=available,
        swap_free_gb=swap,
        gpus=tuple(gpus),
    )


@pytest.fixture
def machine(monkeypatch):
    """Mock what Lemonade and the OS report; returns a setter."""
    monkeypatch.delenv("GAIA_CTX_SIZE", raising=False)
    monkeypatch.setattr(lc, "_CAPACITY_CACHE", {})

    def set_machine(info, os_memory, loaded=None, chat_slots=1):
        monkeypatch.setattr(model_fit, "read_os_memory", lambda: os_memory)
        monkeypatch.setattr(
            lc.LemonadeClient,
            "get_system_info",
            lambda self, verbose=False, timeout=None: info,
        )
        models = [
            {
                "model_name": name,
                "type": "embedding" if "embed" in name.lower() else "llm",
                "recipe_options": {"ctx_size": ctx},
            }
            for name, ctx in (loaded or {}).items()
        ]
        monkeypatch.setattr(
            lc.LemonadeClient,
            "health_check",
            lambda self, timeout=None: {
                "all_models_loaded": models,
                "max_models": {"llm": chat_slots},
            },
        )

    return set_machine


@pytest.fixture
def client(monkeypatch):
    """A client whose /load is recorded, never sent."""
    sent = []
    c = lc.LemonadeClient(base_url=URL, verbose=False)
    monkeypatch.setattr(c, "_model_recipe", lambda name: "llamacpp")
    monkeypatch.setattr(
        c,
        "_post_load_with_transient_retry",
        lambda url, data, *a, **k: sent.append(data) or {"status": "success"},
    )
    monkeypatch.setattr(
        c,
        "get_status",
        lambda **_: lc.LemonadeStatus(
            version=LEMONADE_VERSION, running=True, loaded_models=[]
        ),
    )
    monkeypatch.setattr(c, "get_model_max_context_window", lambda *a, **k: None)
    monkeypatch.setattr(
        c,
        "list_models",
        lambda show_all=False: {"data": [{"id": GEMMA, "downloaded": True}]},
    )
    c.sent = sent
    return c


# ── The window a load asks for ────────────────────────────────────────────


class TestWindow:
    def test_16gb_box_with_6gb_free_never_asks_for_64k(self, machine):
        machine(CPU_16, _ram(16, 6))
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == model_fit.MIN_CONTEXT_TOKENS

    def test_16gb_box_with_some_room_gets_a_smaller_window(self, machine):
        # 10.5 GB free - 1 GB headroom - 1.35 GB embedder still to load
        # - 7.27 GB of weights leaves ~0.9 GB of KV: 48K, not 64K.
        machine(CPU_16, _ram(16, 10.5))
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == 49152

    def test_64gb_box_grows_gemma_to_its_native_window(self, machine):
        machine(CPU_64, _ram(64, 40))
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == 131072

    def test_total_memory_alone_does_not_decide(self, machine):
        """Same 64 GB box; another app holds all but 9 GB of it."""
        machine(CPU_64, _ram(64, 9))
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) < lc.GPU_CTX_SIZE

    def test_another_lemonade_holding_the_igpu_is_counted(self, machine):
        """A user's own Lemonade has 6 GB of models in GTT: the OS sees it."""
        busy = GpuMemoryUse(
            vram_total_gb=0.5, vram_used_gb=0.4, gtt_total_gb=7.8, gtt_used_gb=6.0
        )
        machine(LINUX_IGPU_16, _ram(16, 9, gpus=[busy]))
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == model_fit.MIN_CONTEXT_TOKENS

    def test_a_resident_embedder_is_not_charged_twice(self, machine):
        machine(CPU_16, _ram(16, 10.5), loaded={EMBEDDER: 2048})
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == lc.GPU_CTX_SIZE

    def test_the_models_own_memory_counts_when_it_is_already_loaded(self, machine):
        """Loaded at 64K, little else free: re-resolving must not shrink it."""
        machine(CPU_16, _ram(16, 3.5), loaded={GEMMA: 65536, EMBEDDER: 2048})
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == lc.GPU_CTX_SIZE

    def test_the_chat_model_being_replaced_is_not_charged(self, machine):
        """NPU Gemma loaded, GPU Gemma picked: Lemonade unloads the first to
        load the second, so the memory it holds is the new model's to use."""
        machine(CPU_16, _ram(16, 3.5), loaded={NPU_GEMMA: 65536, EMBEDDER: 2048})
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == lc.GPU_CTX_SIZE

    def test_a_chat_model_that_stays_loaded_is_still_charged(self, machine):
        """A server that keeps several chat models does not unload the other."""
        machine(
            CPU_16,
            _ram(16, 3.5),
            loaded={NPU_GEMMA: 65536, EMBEDDER: 2048},
            chat_slots=4,
        )
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == model_fit.MIN_CONTEXT_TOKENS

    def test_an_npu_load_gets_back_only_what_an_npu_model_held(self):
        """A GPU model's memory is not all the RAM an NPU model loads into."""
        free = model_fit.FreeMemory(4.0, 4.0)
        npu = lc.find_model_requirement(NPU_GEMMA)

        leaving_gpu = lc._Resident({GEMMA: 65536})
        leaving_gpu.replaced_by_chat_load = (GEMMA,)
        assert lc._with_own_memory(free, leaving_gpu, npu) == free

    def test_a_gpu_load_gets_an_npu_models_ram_only_where_the_gpu_pool_counts_ram(
        self, machine
    ):
        """A discrete card's memory is not the RAM the NPU model gives back."""
        gpu = lc.find_model_requirement(GEMMA)
        machine(CPU_16, _ram(16, 3.5), loaded={NPU_GEMMA: 65536})
        free, resident = lc._free_memory_snapshot(URL)
        assert lc._with_own_memory(free, resident, gpu).limit_gb > free.limit_gb + 9

        # Another server: /system-info is read once per URL.
        machine(NVIDIA_24, _ram(64, 3.5), loaded={NPU_GEMMA: 65536})
        free, resident = lc._free_memory_snapshot("http://127.0.0.1:13306/api/v1")
        assert free is None and resident.free_without_npu_chat is None

    def test_the_window_holds_for_the_process(self, machine):
        """Free memory moving after the decision must not trigger a reload."""
        machine(CPU_16, _ram(16, 10.5))
        first = lc.resolve_ctx_size(GEMMA, base_url=URL)
        machine(CPU_16, _ram(16, 15))
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == first

    def test_a_new_process_keeps_the_window_setup_loaded(self, machine):
        """Setup loaded Qwen with less free; the first chat must not reload it (#9990)."""
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 524288, EMBEDDER: 2048})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 524288

    def test_a_resident_window_at_the_floor_is_kept(self, machine):
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: lc.GPU_CTX_SIZE})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == lc.GPU_CTX_SIZE

    @pytest.mark.parametrize("window", [4096, 32768, lc.GPU_CTX_SIZE - 1])
    def test_a_resident_window_below_the_floor_still_reloads(self, machine, window):
        """Another client's small load is not the window GAIA guarantees."""
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: window})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 1048576

    def test_a_resident_window_with_no_ctx_reported_is_not_kept(self, machine):
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 0})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 1048576

    def test_another_models_window_is_not_kept(self, machine):
        machine(STRIX_HALO_128, _ram(32, 20), loaded={GEMMA: 65536})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 1048576

    def test_a_resident_window_larger_than_asked_is_left_alone(self, machine):
        """Gemma never grows past its native 128K; a bigger load already serves it."""
        machine(CPU_64, _ram(64, 40), loaded={GEMMA: 262144})
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == 131072

    def test_a_kept_window_does_not_reload_on_the_next_turn(self, machine, client):
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 524288, EMBEDDER: 2048})
        client.get_status = lambda **_: lc.LemonadeStatus(
            version=LEMONADE_VERSION,
            running=True,
            loaded_models=[
                {
                    "id": QWEN,
                    "model_name": QWEN,
                    "type": "llm",
                    "recipe_options": {"ctx_size": 524288},
                }
            ],
        )
        client._ensure_model_loaded_locked(QWEN)
        assert client.sent == []

    def test_a_reload_asked_for_in_settings_grows_a_kept_window(self, machine):
        """Automatic chosen in Settings reloads at the automatic size (#10271)."""
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 65536})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 65536
        assert lc.resolve_ctx_size(QWEN, base_url=URL, keep_resident=False) == 1048576
        # The cached answer is replaced, so the next turn doesn't shrink it back.
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 1048576})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 1048576

    def test_a_window_grown_by_another_process_replaces_the_kept_one(
        self, machine, client
    ):
        """A sidecar sees the Agent UI's Settings reload and sizes history from it."""
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 65536})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 65536
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 1048576})
        client.get_status = lambda **_: lc.LemonadeStatus(
            version=LEMONADE_VERSION,
            running=True,
            loaded_models=[
                {
                    "id": QWEN,
                    "model_name": QWEN,
                    "type": "llm",
                    "recipe_options": {"ctx_size": 1048576},
                }
            ],
        )
        client._ensure_model_loaded_locked(QWEN)
        assert client.sent == []
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 1048576

    def test_a_larger_load_does_not_drop_a_window_that_was_measured(
        self, machine, client, monkeypatch
    ):
        """Only a kept window is re-measured, so a measured one costs no probe a turn."""
        machine(CPU_64, _ram(64, 40), loaded={GEMMA: 262144})
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == 131072
        client.get_status = lambda **_: lc.LemonadeStatus(
            version=LEMONADE_VERSION,
            running=True,
            loaded_models=[
                {
                    "id": GEMMA,
                    "model_name": GEMMA,
                    "type": "llm",
                    "recipe_options": {"ctx_size": 262144},
                }
            ],
        )
        probes = []
        monkeypatch.setattr(
            lc, "_free_memory_for", lambda *a: probes.append(a) or (None, {})
        )
        client._ensure_model_loaded_locked(GEMMA)
        assert client.sent == []
        assert probes == []

    def test_a_reload_asked_for_in_settings_still_fits_free_memory(self, machine):
        machine(CPU_16, _ram(16, 10.5))
        assert lc.resolve_ctx_size(GEMMA, base_url=URL, keep_resident=False) == 49152

    def test_a_settings_reload_sends_the_automatic_window(self, machine, client):
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 65536})
        client.get_status = lambda **_: lc.LemonadeStatus(
            version=LEMONADE_VERSION,
            running=True,
            loaded_models=[
                {
                    "id": QWEN,
                    "model_name": QWEN,
                    "type": "llm",
                    "recipe_options": {"ctx_size": 65536},
                }
            ],
        )
        client._ensure_model_loaded_locked(QWEN, force=True, resize=True)
        assert [d["ctx_size"] for d in client.sent] == [1048576]

    def test_a_size_chosen_in_settings_is_not_kept_back(self, machine):
        """A chosen size skips the free-memory fit, so the keep rule never applies."""
        from gaia import config as config_mod

        config_mod.GAIA_CONFIG_FILE.write_text(
            '{"context_sizes": {"%s": 131072}}' % QWEN, encoding="utf-8"
        )
        machine(STRIX_HALO_128, _ram(32, 20), loaded={QWEN: 65536})
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 131072

    def test_gaia_ctx_size_still_pins_the_window(self, machine, monkeypatch):
        machine(CPU_16, _ram(16, 6))
        monkeypatch.setenv("GAIA_CTX_SIZE", "65536")
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == 65536

    def test_a_remote_lemonade_is_not_judged_on_this_pcs_memory(self, machine):
        machine(CPU_16, _ram(16, 2))
        remote = "http://gpu-box.lan:13305/api/v1"
        assert lc.resolve_ctx_size(GEMMA, base_url=remote) == lc.GPU_CTX_SIZE

    def test_unreadable_system_info_does_not_shrink_on_a_guess(
        self, machine, monkeypatch
    ):
        machine(CPU_16, _ram(16, 2))

        def down(self, verbose=False, timeout=None):
            raise lc.LemonadeClientError("connection refused")

        monkeypatch.setattr(lc.LemonadeClient, "get_system_info", down)
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == lc.GPU_CTX_SIZE

    @pytest.mark.parametrize("wired", [True, False])
    def test_ensure_ready_does_not_reload_a_memory_sized_model(
        self, machine, monkeypatch, wired
    ):
        """LemonadeManager must not demand 64K of a model that got 48K."""
        from unittest.mock import MagicMock, patch

        from gaia.llm import lemonade_manager
        from gaia.llm.lemonade_manager import LemonadeManager

        # Loaded at 48K, and only 48K fits even counting its own memory back.
        machine(CPU_16, _ram(16, 2.4))
        if not wired:  # what ensure_ready did before: the profile's 64K
            monkeypatch.setattr(
                lemonade_manager, "fit_ctx_to_free_memory", lambda m, ctx, url: ctx
            )
        resident = {
            "id": GEMMA,
            "model_name": GEMMA,
            "type": "llm",
            "recipe_options": {"ctx_size": 49152},
        }
        manager_client = MagicMock()
        manager_client.base_url = URL
        manager_client.get_status.return_value = lc.LemonadeStatus(
            version=LEMONADE_VERSION,
            running=True,
            context_size=49152,
            loaded_models=[resident],
        )
        manager_client.get_model_max_context_window.return_value = None
        LemonadeManager.reset()
        try:
            with patch(
                "gaia.llm.lemonade_manager.LemonadeClient",
                return_value=manager_client,
            ):
                LemonadeManager.ensure_ready(quiet=True, base_url=URL, model=GEMMA)
        finally:
            LemonadeManager.reset()
        assert manager_client.load_model.called is not wired


class TestNpuWindow:
    """Why one NPU model got two windows after a restart, and what keeps one.

    The Agent UI loaded it at 128K with nothing else resident; the sidecar's
    warm-up then loaded the GPU model, and the user's turn sized the NPU model
    against the memory that model still held: 32K, so it reloaded at 32K.
    """

    NPU = lc.NPU_DEFAULT_MODEL_NAME
    WINDOWS_STRIX_HALO_NPU = {
        "Physical Memory": "128 GB",
        "devices": {
            "amd_gpu": [{"available": True, "integrated": True, "vram_gb": 64.0}],
            "amd_npu": {"available": True, "name": "AMD Ryzen AI NPU"},
        },
    }

    def test_nothing_else_loaded_gets_the_full_window(self, machine):
        machine(self.WINDOWS_STRIX_HALO_NPU, _ram(64, 40))
        assert lc.resolve_ctx_size(self.NPU, base_url=URL) == 131072

    def test_a_gpu_model_still_loaded_shrinks_it_to_the_floor(self, machine):
        machine(self.WINDOWS_STRIX_HALO_NPU, _ram(64, 13.8), loaded={GEMMA: 65536})
        assert (
            lc.resolve_ctx_size(self.NPU, base_url=URL) == model_fit.MIN_CONTEXT_TOKENS
        )

    def test_a_turn_on_the_resident_npu_model_asks_for_the_window_it_has(self, machine):
        machine(self.WINDOWS_STRIX_HALO_NPU, _ram(64, 13.8), loaded={self.NPU: 131072})
        assert lc.resolve_ctx_size(self.NPU, base_url=URL) == 131072


class TestStrixHaloUnchanged:
    """The baseline machines keep their windows and their default model."""

    def test_windows_igpu_with_no_recorded_carve_out_is_not_shrunk(
        self, machine, monkeypatch
    ):
        """Judging it on RAM alone would shrink a model its GPU holds."""
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 0.0)
        info = {
            "Physical Memory": "128.00 GB",
            "devices": {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": True,
                        "name": "AMD Radeon(TM) 8060S Graphics",
                    }
                ]
            },
        }
        machine(info, _ram(32, 6))
        assert model_fit.free_memory(info, _ram(32, 6)) is None
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == lc.GPU_CTX_SIZE

    def test_a_program_holding_gpu_memory_shrinks_the_window(self, machine):
        ram = replace(_ram(32, 8), windows_gpu_used=(("AMD Radeon", 60.0),))
        machine(STRIX_HALO_128, ram)
        qwen = lc.resolve_ctx_size(QWEN, base_url=URL)
        assert model_fit.MIN_CONTEXT_TOKENS <= qwen < 1048576

    def test_a_full_windows_memory_limit_shrinks_the_window(self, machine):
        machine(STRIX_HALO_128, replace(_ram(64, 40), commit_room_gb=62.0))
        window = lc.resolve_ctx_size(QWEN, base_url=URL)
        assert model_fit.MIN_CONTEXT_TOKENS < window < 1048576

    def test_windows_strix_halo_128(self, machine):
        machine(STRIX_HALO_128, _ram(32, 20))
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 1048576
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == 131072

    def test_linux_strix_halo_128_with_qwen_resident(self, machine):
        card = GpuMemoryUse(
            vram_total_gb=96.0, vram_used_gb=30.0, gtt_total_gb=15.8, gtt_used_gb=0.5
        )
        machine(
            STRIX_HALO_128,
            _ram(32, 25, gpus=[card]),
            loaded={QWEN: 262144, EMBEDDER: 2048},
        )
        # Loaded above its floor, so it keeps its window instead of reloading.
        assert lc.resolve_ctx_size(QWEN, base_url=URL) == 262144

    def test_default_model_is_still_qwen(self, machine):
        machine(STRIX_HALO_128, _ram(32, 20))

        class FakeClient:
            def get_system_info(self, timeout=None):
                return STRIX_HALO_128

            def health_check(self):
                return {"version": "2026.50.3"}

        model_id, _, _ = lc.recommend_default_chat_model(FakeClient())
        assert model_id == QWEN


# 48 GB of the 64 GB unified memory for the GPU: room for Qwen4's ~42 GB.
MAC_64 = {
    "devices": {
        "metal": {"available": True, "name": "Apple M4 Max", "vram_gb": 48.0},
    },
    "model_storage": {"free_bytes": 900e9},
}


class TestDefaultPickedByFreeMemory:
    """The default must load in the memory free now, or init downloads a model
    its own verify step then refuses (#5582)."""

    @pytest.fixture
    def recommend(self, machine, monkeypatch):
        def run(info, os_memory):
            machine(info, os_memory)
            monkeypatch.setattr(
                lc.LemonadeClient,
                "health_check",
                lambda self, timeout=None: {
                    "version": "2026.50.3",
                    "all_models_loaded": [],
                },
            )
            model_id, skipped, _ = lc.recommend_default_chat_model(
                lc.LemonadeClient(base_url=URL, verbose=False)
            )
            return model_id, dict(skipped)

        return run

    def test_a_busy_32gb_laptop_keeps_gemma(self, recommend):
        """Open apps never push a PC below Gemma: the pick is saved for good."""
        laptop = {
            "Physical Memory": "32 GB",
            "OS Version": "Windows 11 Pro",
            "devices": {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": True,
                        "vram_gb": 2.0,
                        "virtual_mem_gb": 15.0,
                    }
                ]
            },
        }
        model_id, _ = recommend(laptop, _ram(32, 3.0))
        assert model_id == GEMMA

    def test_a_mac_that_holds_qwen_but_has_little_free_gets_gemma(self, recommend):
        model_id, skipped = recommend(MAC_64, _ram(64, 30))
        assert model_id == GEMMA
        assert "free memory" in skipped[QWEN] and "30.0 GB" in skipped[QWEN]
        assert "model settings" in skipped[QWEN]

    def test_the_same_mac_with_room_free_gets_qwen(self, recommend):
        assert recommend(MAC_64, _ram(64, 60))[0] == QWEN

    def test_the_pick_agrees_with_the_load_guard(self, recommend, client):
        """Whatever is skipped for free memory, the load refuses too."""
        recommend(MAC_64, _ram(64, 30))
        with pytest.raises(lc.InsufficientMemoryError):
            client.load_model(QWEN, ctx_size=model_fit.MIN_CONTEXT_TOKENS)

    def test_unreadable_free_memory_keeps_the_floor_and_says_why(
        self, recommend, monkeypatch
    ):
        def unreadable(url):
            raise model_fit.ModelFitError("no memory reported")

        monkeypatch.setattr(lc, "_free_memory_snapshot", unreadable)
        model_id, skipped = recommend(MAC_64, _ram(64, 60))
        assert model_id == GEMMA
        assert "no memory reported" in skipped[QWEN]


class TestFinishedSetupKeepsItsPick:
    """A pick forced by free memory must outlive that moment, or the next launch
    expects the larger model and sends a working user back to a 37 GB download."""

    @pytest.fixture
    def on(self, machine, monkeypatch, tmp_path):
        monkeypatch.setenv("GAIA_HOME", str(tmp_path))

        def run(info, os_memory):
            machine(info, os_memory)
            monkeypatch.setattr(
                lc.LemonadeClient,
                "health_check",
                lambda self, timeout=None: {
                    "version": "2026.50.3",
                    "all_models_loaded": [],
                },
            )
            return lc.LemonadeClient(base_url=URL, verbose=False)

        return run

    @staticmethod
    def _finish_setup(client):
        from gaia.config import GaiaConfig
        from gaia.installer.init_command import InitCommand

        cmd = InitCommand(profile="gaia", yes=True)
        picked = cmd._chat_model(client)
        cmd._chat_model_ready = cmd._setup_verified = True
        GaiaConfig.update(cmd._record_chat_choice)
        return picked

    def test_more_memory_free_later_does_not_change_the_pick(self, on):
        from gaia.config import GaiaConfig
        from gaia.installer.init_command import resolve_init_chat_model

        assert self._finish_setup(on(MAC_64, _ram(64, 30))) == GEMMA
        assert GaiaConfig.load().default_model == GEMMA

        later = on(MAC_64, _ram(64, 60))
        chosen = resolve_init_chat_model(later, reset_corrupt=False, enforce_fit=False)
        assert chosen.model_id == GEMMA

    def test_gemma_picked_without_free_memory_forcing_it_is_not_pinned(self, on):
        """Every agent already falls back to Gemma, so there is nothing to save."""
        from gaia.config import GaiaConfig

        assert self._finish_setup(on(CPU_64, _ram(64, 48))) == GEMMA
        assert not GaiaConfig.load().default_model

    def test_a_16gb_pc_is_pinned_to_its_small_default(self, on):
        """Agents fall back to Gemma, so a small PC's pick must be saved."""
        from gaia.config import GaiaConfig
        from gaia.llm.lemonade_client import TINY_DEFAULT_MODEL_NAME

        assert self._finish_setup(on(CPU_16, _ram(16, 12))) == TINY_DEFAULT_MODEL_NAME
        assert GaiaConfig.load().default_model == TINY_DEFAULT_MODEL_NAME

    def test_a_small_pick_is_saved_even_when_verify_fails(self, on):
        """Agents would otherwise fall back to a Gemma this PC never downloaded."""
        from gaia.config import GaiaConfig
        from gaia.installer.init_command import InitCommand
        from gaia.llm.lemonade_client import TINY_DEFAULT_MODEL_NAME

        cmd = InitCommand(profile="gaia", yes=True)
        assert cmd._chat_model(on(CPU_16, _ram(16, 12))) == TINY_DEFAULT_MODEL_NAME
        cmd._chat_model_ready, cmd._setup_verified = True, False
        GaiaConfig.update(cmd._record_chat_choice)
        assert GaiaConfig.load().default_model == TINY_DEFAULT_MODEL_NAME

    def test_a_large_pick_is_not_saved_when_verify_fails(self, on):
        from gaia.config import GaiaConfig
        from gaia.installer.init_command import InitCommand

        cmd = InitCommand(profile="gaia", yes=True)
        cmd._chat_model(on(MAC_64, _ram(64, 30)))
        cmd._chat_model_ready, cmd._setup_verified = True, False
        GaiaConfig.update(cmd._record_chat_choice)
        assert not GaiaConfig.load().default_model

    def test_a_pick_that_was_not_forced_is_not_pinned(self, on):
        from gaia.config import GaiaConfig

        assert self._finish_setup(on(MAC_64, _ram(64, 60))) == QWEN
        assert GaiaConfig.load().default_model == QWEN


# ── The check before every load ────────────────────────────────────────────


class TestLoadGuard:
    def test_16gb_box_with_6gb_free_refuses_instead_of_loading(self, machine, client):
        machine(CPU_16, _ram(16, 6))
        with pytest.raises(lc.InsufficientMemoryError) as err:
            client._ensure_model_loaded(GEMMA)
        message = str(err.value)
        assert "7.8 GB" in message and "6.0 GB" in message
        assert "Close apps" in message and lc.FREE_MEMORY_HELP_URL in message
        assert client.sent == []

    def test_a_smaller_window_loads_when_it_fits(self, machine, client):
        machine(CPU_16, _ram(16, 10.5))
        client._ensure_model_loaded(GEMMA)
        assert [d["ctx_size"] for d in client.sent] == [49152]

    def test_64gb_box_loads_at_its_native_window(self, machine, client):
        machine(CPU_64, _ram(64, 40))
        client._ensure_model_loaded(GEMMA)
        assert [d["ctx_size"] for d in client.sent] == [131072]

    def test_free_swap_avoids_a_refusal_but_not_a_smaller_window(self, machine, client):
        # 6 GB of RAM is too little for a window above the floor, but with 4 GB
        # of free swap the floor load cannot run the machine out of memory.
        machine(CPU_16, _ram(16, 6, swap=4))
        client._ensure_model_loaded(GEMMA)
        assert [d["ctx_size"] for d in client.sent] == [model_fit.MIN_CONTEXT_TOKENS]

    def test_an_explicit_64k_pin_is_refused_not_shrunk(self, machine, client):
        machine(CPU_16, _ram(16, 8))
        with pytest.raises(lc.InsufficientMemoryError, match="65,536-token"):
            client.load_model(GEMMA, ctx_size=65536, prompt=False)
        assert client.sent == []

    @pytest.mark.parametrize(
        "info",
        ["<html>502</html>", {}, {"devices": {}}],
        ids=["not-json-object", "empty", "no-memory"],
    )
    def test_malformed_system_info_fails_loudly(self, machine, client, info):
        machine(info, _ram(16, 12))
        with pytest.raises(lc.LemonadeClientError) as err:
            client.load_model(GEMMA, ctx_size=65536, prompt=False)
        assert not isinstance(err.value, lc.InsufficientMemoryError)
        assert "fits in memory" in str(err.value)
        assert client.sent == []

    def test_missing_system_info_fails_loudly(self, machine, client, monkeypatch):
        machine(CPU_16, _ram(16, 12))

        def missing(self, verbose=False, timeout=None):
            raise lc.LemonadeClientError("404 Not Found: /system-info")

        monkeypatch.setattr(lc.LemonadeClient, "get_system_info", missing)
        with pytest.raises(lc.LemonadeClientError, match="Cannot read free memory"):
            client.load_model(GEMMA, ctx_size=65536, prompt=False)
        assert client.sent == []

    def test_a_discrete_gpu_without_a_free_vram_report_is_left_to_lemonade(
        self, machine, client
    ):
        machine(NVIDIA_24, _ram(64, 1))
        client.load_model(GEMMA, ctx_size=65536, prompt=False)
        assert len(client.sent) == 1

    def test_a_refusal_forgets_the_window_so_a_retry_measures_again(
        self, machine, client
    ):
        machine(CPU_16, _ram(16, 10.5))
        assert lc.resolve_ctx_size(GEMMA, base_url=URL) == 49152
        machine(CPU_16, _ram(16, 8))  # a browser opened since
        with pytest.raises(lc.InsufficientMemoryError, match="49,152-token"):
            client._ensure_model_loaded(GEMMA)
        client._ensure_model_loaded(GEMMA)  # the user retries
        assert [d["ctx_size"] for d in client.sent] == [model_fit.MIN_CONTEXT_TOKENS]

    def test_an_unreadable_sysfs_fails_loudly(self, machine, client, monkeypatch):
        machine(CPU_16, _ram(16, 12))

        def unreadable():
            raise model_fit.ModelFitError(
                "Cannot read GPU memory use from /sys/class/drm/card1/device/"
                "mem_info_gtt_used: Permission denied"
            )

        monkeypatch.setattr(model_fit, "read_os_memory", unreadable)
        with pytest.raises(lc.LemonadeClientError, match="Permission denied"):
            client.load_model(GEMMA, ctx_size=65536, prompt=False)
        assert client.sent == []

    def test_an_unknown_model_is_not_judged(self, machine, client):
        machine(CPU_16, _ram(16, 1))
        client.load_model("Some-Unlisted-Model-GGUF", ctx_size=4096, prompt=False)
        assert len(client.sent) == 1


# ── Free memory per kind of machine ────────────────────────────────────────


class TestFreeMemory:
    def test_cpu_only_is_available_ram(self):
        assert model_fit.free_memory(CPU_16, _ram(16, 6, swap=2)) == FreeMemory(6, 8)

    def test_linux_igpu_is_free_carve_out_plus_free_gtt(self):
        card = GpuMemoryUse(
            vram_total_gb=0.5, vram_used_gb=0.1, gtt_total_gb=7.8, gtt_used_gb=2.8
        )
        free = model_fit.free_memory(LINUX_IGPU_16, _ram(16, 12, gpus=[card]))
        assert free.free_gb == pytest.approx(0.4 + 5.0)

    def test_linux_igpu_shared_memory_is_capped_by_free_ram(self):
        card = GpuMemoryUse(
            vram_total_gb=0.5, vram_used_gb=0.0, gtt_total_gb=7.8, gtt_used_gb=0.0
        )
        free = model_fit.free_memory(LINUX_IGPU_16, _ram(16, 3, gpus=[card]))
        assert free.free_gb == pytest.approx(3.5)

    def test_windows_igpu_is_carve_out_plus_its_shared_part_of_available_ram(self):
        free = model_fit.free_memory(STRIX_HALO_128, _ram(32, 20))
        assert free.free_gb == pytest.approx(96 + 15.8)
        free = model_fit.free_memory(STRIX_HALO_128, _ram(32, 10))
        assert free.free_gb == pytest.approx(96 + 10)

    GPU = "AMD Radeon(TM) 8060S Graphics"

    def test_windows_igpu_memory_another_program_holds_is_not_free(self):
        in_use = replace(_ram(32, 20), windows_gpu_used=((self.GPU, 26.0),))
        free = model_fit.free_memory(STRIX_HALO_128, in_use)
        assert free.free_gb == pytest.approx(96 + 15.8 - 26)

    def test_windows_registry_igpu_memory_in_use_is_not_free(self, monkeypatch):
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 8.0)
        info = self._windows_registry_igpu("32 GB")
        other = ("NVIDIA GeForce RTX 5060", 3.0)
        in_use = replace(_ram(24, 10), windows_gpu_used=(other, (self.GPU, 6.0)))
        assert model_fit.free_memory(info, in_use).free_gb == pytest.approx(2.0 + 10)

    def test_two_windows_gpus_with_one_name_are_not_guessed_between(self, monkeypatch):
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 8.0)
        info = self._windows_registry_igpu("32 GB")
        twins = ((self.GPU, 6.0), (self.GPU, 1.0))
        in_use = replace(_ram(24, 10), windows_gpu_used=twins)
        assert model_fit.free_memory(info, in_use).free_gb == pytest.approx(18)

    def test_unreadable_windows_gpu_counters_are_logged(self, monkeypatch, caplog):
        def no_counters():
            raise windows_gpu.PdhStatusError("PdhAddEnglishCounter", 0xC0000BB8)

        monkeypatch.setattr(model_fit.sys, "platform", "win32")
        monkeypatch.setattr(windows_gpu, "gpu_memory_in_use", no_counters)
        with caplog.at_level("WARNING"):
            assert model_fit._windows_gpu_used() == ()
        assert "0xc0000bb8" in caplog.text

    def test_memory_in_use_is_summed_per_gpu_and_skips_the_npu(self):
        adapters = [
            windows_gpu.Adapter("0x00000000_0x0000a1b2", self.GPU, "gpu"),
            windows_gpu.Adapter("0x00000000_0x0000c3d4", "NPU Compute", "npu"),
        ]
        readings = [
            ("luid_0x00000000_0x0000A1B2_phys_0", 2 * 1024**3),
            ("luid_0x00000000_0x0000A1B2_phys_1", 1024**3),
            ("luid_0x00000000_0x0000C3D4_phys_0", 1024**3),
        ]
        in_use = windows_gpu.in_use_per_gpu(adapters, readings)
        assert in_use == ((self.GPU, pytest.approx(3.0)),)

    def test_windows_overall_limit_caps_the_window_but_not_the_refusal(self):
        """Graphics memory counts against it, so free graphics memory alone lies."""
        free = model_fit.free_memory(
            STRIX_HALO_128, replace(_ram(64, 40, swap=8), commit_room_gb=50.0)
        )
        assert free == FreeMemory(50.0 - 10, 96 + 15.8, kept_gb=10.0)
        assert free.total_free_gb == 50.0, "what a person is shown is what is free"

    def test_windows_overall_limit_caps_an_npu_model_too(self):
        free = model_fit.npu_free_memory({}, replace(_ram(32, 20), commit_room_gb=19.0))
        assert free == FreeMemory(19.0 - 10, 20.0, kept_gb=10.0)

    def test_room_to_spare_changes_nothing(self):
        roomy = replace(_ram(64, 40), commit_room_gb=500.0)
        free = model_fit.free_memory(STRIX_HALO_128, roomy)
        assert free.free_gb == free.total_free_gb == pytest.approx(96 + 15.8)

    @pytest.mark.parametrize(
        "max_gb, drive_gb, free_gb, expected",
        [
            (None, 2000, 500, 10 + 192 - 8),  # grows to 3x RAM
            (None, 400, 300, 10 + 50 - 8),  # but not past an eighth of the drive
            (None, 2000, 30, 10 + 20),  # nor into the disk's last 10 GB
            (None, 2000, 1, 10),  # a full disk: no growth
            (8, 2000, 500, 10),  # a fixed size stays where it is
        ],
    )
    def test_room_counts_how_far_the_paging_file_can_grow(
        self, max_gb, drive_gb, free_gb, expected
    ):
        gib = 1024**3
        file = windows_commit.PagingFile(
            None if max_gb is None else max_gb * gib, drive_gb * gib, free_gb * gib
        )
        room = windows_commit.room_left(
            ram_bytes=64 * gib,
            limit_bytes=72 * gib,
            used_bytes=62 * gib,
            paging_files=[file],
        )
        assert room == expected * gib

    def test_with_no_paging_file_ram_is_the_limit(self):
        room = windows_commit.room_left(
            ram_bytes=64, limit_bytes=64, used_bytes=60, paging_files=[]
        )
        assert room == 4

    @pytest.mark.parametrize(
        "setting, expected",
        [
            (r"?:\pagefile.sys", None),
            (r"c:\pagefile.sys 0 0", None),
            (r"c:\pagefile.sys 1024 4096", 4096 * 1024**2),
        ],
    )
    def test_the_configured_maximum_is_read(self, setting, expected):
        assert windows_commit.configured_maximum(setting) == expected

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
    def test_a_pc_without_a_paging_file_is_still_capped(self, monkeypatch):
        import winreg

        def missing(key, name):
            raise FileNotFoundError(name)

        monkeypatch.setattr(winreg, "QueryValueEx", missing)
        assert windows_commit._paging_files() == ()
        assert windows_commit.commit_room_gb() > 0

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows memory limit")
    def test_this_pcs_overall_limit_reads(self):
        assert windows_commit.commit_room_gb() > 0

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows counters")
    def test_this_pcs_gpu_memory_reads(self):
        try:
            readings = windows_gpu.gpu_memory_in_use()
        except windows_gpu.ResourceProbeError as e:
            pytest.skip(f"no GPU counters here: {e}")
        assert all(name and used >= 0 for name, used in readings)

    @staticmethod
    def _windows_registry_igpu(physical):
        info = {
            "devices": {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": True,
                        "name": "AMD Radeon(TM) 8060S Graphics",
                    }
                ]
            }
        }
        if physical is not None:
            info["Physical Memory"] = physical
        return info

    def test_windows_registry_igpu_shared_part_is_capped_at_half_of_ram(
        self, monkeypatch
    ):
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 0.5)
        info = self._windows_registry_igpu("128 GB")
        # 100 GB free RAM, but Windows shares only half of its 127.5 GB.
        free = model_fit.free_memory(info, _ram(128, 100, swap=8))
        assert free == FreeMemory(0.5 + 63.75, 0.5 + 63.75)
        # Less free RAM than the shared cap: free RAM is the limit.
        free = model_fit.free_memory(info, _ram(128, 20, swap=8))
        assert free == FreeMemory(0.5 + 20.0, 0.5 + 28.0)

    def test_windows_registry_igpu_without_ram_figure_is_unknown(self, monkeypatch):
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 4.0)
        info = self._windows_registry_igpu(None)
        assert model_fit.free_memory(info, _ram(128, 100)) is None

    def test_amd_dgpu_with_sysfs_is_free_vram(self):
        info = {"devices": {"amd_dgpu": [{"available": True, "vram_gb": 24.0}]}}
        card = GpuMemoryUse(
            vram_total_gb=24.0, vram_used_gb=20.0, gtt_total_gb=32.0, gtt_used_gb=0
        )
        assert model_fit.free_memory(info, _ram(64, 40, gpus=[card])) == FreeMemory(
            4.0, 4.0
        )

    def test_linux_sysfs_is_read_per_amdgpu_card(self, tmp_path, monkeypatch):
        monkeypatch.setattr(model_fit.sys, "platform", "linux")
        amd = tmp_path / "card1" / "device"
        amd.mkdir(parents=True)
        for name, value in (
            ("vram_total", 512e6),
            ("vram_used", 100e6),
            ("gtt_total", 7.8e9),
            ("gtt_used", 2.8e9),
        ):
            (amd / f"mem_info_{name}").write_text(f"{int(value)}\n")
        (tmp_path / "card0" / "device").mkdir(parents=True)  # not amdgpu
        (tmp_path / "card1-eDP-1").mkdir()  # a connector, not a card

        cards = model_fit._amdgpu_cards(tmp_path)
        assert cards == (
            GpuMemoryUse(
                vram_total_gb=0.512, vram_used_gb=0.1, gtt_total_gb=7.8, gtt_used_gb=2.8
            ),
        )

    def test_discrete_gpu_without_a_report_is_unknown(self):
        assert model_fit.free_memory(NVIDIA_24, _ram(64, 40)) is None

    def test_no_memory_named_fails_loudly(self):
        with pytest.raises(model_fit.ModelFitError, match="Update Lemonade"):
            model_fit.free_memory({"devices": {}}, _ram(16, 8))

    def test_window_steps_down_and_stops_at_the_floor(self):
        def window(free_gb):
            return model_fit.context_for_free_memory(
                size_gb=5.97, kv_bytes_per_token=16384, ctx=65536, free_gb=free_gb
            )

        assert window(20) == 65536
        assert window(9.0) % model_fit.CONTEXT_STEP_TOKENS == 0
        assert model_fit.MIN_CONTEXT_TOKENS <= window(9.0) < 65536
        assert window(8.5) is None

    def test_small_machines_load_on_demand(self):
        assert not model_fit.preloads_chat_model(15.6)
        assert model_fit.preloads_chat_model(31.2)


def test_gemma_size_and_kv_cache_match_its_architecture():
    gemma = lc.find_model_requirement(GEMMA)
    # Q4_K_M weights plus the F16 vision projector, as Lemonade lists them.
    assert gemma.size_gb == pytest.approx(4.98 + 0.99, abs=0.01)
    # 4 full-attention layers own KV: 2 KV heads x 512 dims x K+V x f16.
    assert gemma.kv_bytes_per_token == 4 * 2 * 512 * 2 * 2
    # From a 64K floor up to its native 128K, as memory allows.
    assert gemma.scales_with_memory and gemma.min_ctx_size == lc.GPU_CTX_SIZE
    assert gemma.max_ctx_size == 131072


# ── First launch ──────────────────────────────────────────────────────────


def test_the_installer_leaves_setup_to_the_app():
    """A model pulled during install is one the user never got to choose (#5629)."""
    source = (
        REPO_ROOT / "src/gaia/apps/webui/services/backend-installer.cjs"
    ).read_text(encoding="utf-8")
    calls = re.findall(r'\[\s*"init",[^\]]*\]', source)
    assert calls and all('"--agent-only"' in call for call in calls)


def test_warm_up_does_not_load_the_model_on_a_small_machine(monkeypatch):
    from gaia.ui import _chat_helpers, warmup

    monkeypatch.setattr(model_fit, "ram_total_gb", lambda: 15.6)

    def must_not_run(*args, **kwargs):
        raise AssertionError("warm-up built an agent or loaded a model")

    monkeypatch.setattr(_chat_helpers, "get_agent_registry", lambda: None)
    monkeypatch.setattr(_chat_helpers, "_build_create_kwargs", must_not_run)
    monkeypatch.setattr(_chat_helpers, "_maybe_load_expected_model", must_not_run)
    assert warmup._warm_new_chat_prefix(db=None) is None
    assert "16 GB" in warmup.preload_skip_reason()


def test_gaia_init_verifies_the_window_this_pc_can_hold(machine, monkeypatch):
    """`gaia init` on a tight 16 GB box must not demand a 64K load."""
    from unittest.mock import MagicMock, patch

    from gaia.installer.init_command import InitCommand

    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    machine(CPU_16, _ram(16, 10.5))
    cmd = InitCommand(profile="gaia", yes=True)
    cmd.console = MagicMock()
    init_client = MagicMock()
    init_client.base_url = URL
    init_client.health_check.return_value = {"status": "ok"}
    init_client.get_system_info.return_value = CPU_16
    with (
        patch("gaia.llm.lemonade_client.LemonadeClient", return_value=init_client),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.ensure_ready", return_value=True
        ) as ensure_ready,
        patch.object(cmd, "_chat_model", return_value=GEMMA),
        patch.object(cmd, "_prompt_yes_no", return_value=False),
    ):
        cmd._verify_setup()

    assert ensure_ready.call_args.kwargs["min_context_size"] == 49152


# ── Graphics memory another program holds (#11016) ─────────────────────────


class TestGraphicsMemoryAnotherProgramHolds:
    """A Strix Halo with a 64 GB carve-out, where the GPU may use the carve-out
    plus Windows' 32 GB shared budget of RAM, never all of free RAM."""

    GPU = "AMD Radeon(TM) 8060S Graphics"
    INFO = {
        "Physical Memory": "128 GB",
        "devices": {
            "amd_gpu": [
                {
                    "available": True,
                    "integrated": True,
                    "name": GPU,
                    "vram_gb": 64.0,
                    "virtual_mem_gb": 32.0,
                }
            ]
        },
    }

    def _held(self, dedicated, shared=0.0, available=50.0):
        return replace(
            _ram(64, available),
            windows_gpu_used=((self.GPU, dedicated),),
            windows_gpu_shared_used=((self.GPU, shared),),
        )

    def test_free_ram_beyond_the_shared_budget_is_not_graphics_memory(self):
        free = model_fit.free_memory(self.INFO, self._held(60.0))
        assert free == FreeMemory(4.0 + 32.0, 4.0 + 32.0, gpu_in_use_gb=60.0)

    def test_shared_memory_another_program_holds_is_not_free(self):
        free = model_fit.free_memory(self.INFO, self._held(0.0, shared=30.0))
        assert free.limit_gb == pytest.approx(64.0 + 2.0)
        assert free.gpu_in_use_gb == pytest.approx(30.0)

    def test_the_driver_reported_carve_out_has_its_shared_use_counted(
        self, monkeypatch
    ):
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 64.0)
        info = {
            "Physical Memory": "128 GB",
            "devices": {
                "amd_gpu": [{"available": True, "integrated": True, "name": self.GPU}]
            },
        }
        free = model_fit.free_memory(info, self._held(10.0, shared=12.0))
        assert free.limit_gb == pytest.approx(54.0 + 20.0)

    @pytest.mark.parametrize("model", [QWEN, lc.LOOM_DEFAULT_MODEL_NAME])
    def test_a_load_that_no_longer_fits_is_refused_naming_graphics_memory(
        self, machine, model
    ):
        machine(self.INFO, self._held(60.0))
        requirement = lc.find_model_requirement(model)
        verdict = lc.free_memory_verdict(URL, requirement, requirement.min_ctx_size)
        assert not verdict.fits
        assert "60.0 GB of graphics memory is already in use" in verdict.reason

    def test_the_load_guard_refuses_before_sending_the_load(self, machine, client):
        machine(self.INFO, self._held(60.0))
        with pytest.raises(lc.InsufficientMemoryError) as err:
            client._check_free_memory(QWEN, None)
        assert "60.0 GB of graphics memory is already in use" in str(err.value)

    def test_the_same_pc_with_its_graphics_memory_free_still_loads(self, machine):
        machine(self.INFO, self._held(0.5))
        requirement = lc.find_model_requirement(QWEN)
        verdict = lc.free_memory_verdict(URL, requirement, requirement.min_ctx_size)
        assert verdict.fits

    def test_a_reading_for_another_gpu_is_not_charged_and_is_logged(self, caplog):
        os_memory = replace(_ram(64, 50), windows_gpu_used=(("Other GPU", 60.0),))
        with caplog.at_level("WARNING"):
            free = model_fit.free_memory(self.INFO, os_memory)
        assert free.limit_gb == pytest.approx(64.0 + 32.0)
        assert "Other GPU" in caplog.text
