# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which chat model a machine gets, and which models it may download.

The rule is shared with the TUI's model picker (Go), which carries its own copy
of the fit constants and the recommended-model registrations in
``tui/internal/lemonade/recommended_models.json``. The drift tests below are
the only thing that sees both sides.
"""

import copy
import json
from pathlib import Path

import pytest

from gaia.config import GaiaConfig
from gaia.llm import lemonade_client as lc
from gaia.llm import model_fit
from gaia.llm.model_fit import (
    MachineCapacity,
    ModelFitError,
    capacity_from_system_info,
    check_fit,
    pick_default_model,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
RECOMMENDED_JSON = (
    REPO_ROOT / "tui" / "internal" / "lemonade" / "recommended_models.json"
)

# Lemonade /system-info bodies, trimmed to what the fit check reads — the same
# shapes tui/internal/lemonade/catalog_test.go uses.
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
STRIX_HALO_64 = {
    "Physical Memory": "64 GB",
    "devices": {
        "amd_gpu": [
            {
                "available": True,
                "integrated": True,
                "vram_gb": 48.0,
                "virtual_mem_gb": 7.9,
            }
        ]
    },
    "model_storage": {"free_bytes": 900e9},
}
MAC_M4 = {
    "Physical Memory": "16 GB",
    "devices": {"amd_gpu": [], "metal": {"available": True, "vram_gb": 11.84}},
    "model_storage": {"free_bytes": 19.6e9},
}
CPU_ONLY = {"Physical Memory": "32 GB", "devices": {"amd_gpu": []}}
CPU_ONLY_64 = {"Physical Memory": "64 GB", "devices": {"amd_gpu": []}}
DGPU = {
    "Physical Memory": "64 GB",
    "devices": {"amd_gpu": [{"available": True, "integrated": False, "vram_gb": 24.0}]},
}

QWEN = lc.find_model_requirement(lc.LARGE_DEFAULT_MODEL_NAME)
FLASH = lc.find_model_requirement(lc.FLASH_OPTION_MODEL_NAME)
# Qwen4's KV cache at its 64K floor, the least it ever loads with.
QWEN_KV = model_fit.kv_cache_gb(QWEN.loaded_kv_bytes_per_token, QWEN.min_ctx_size)
# Flash Next's KV cache at the 64K window it always loads with.
FLASH_KV = model_fit.kv_cache_gb(FLASH.loaded_kv_bytes_per_token, FLASH.min_ctx_size)


class TestCapacity:
    def test_strix_halo_pool_is_vram_plus_shared_memory(self):
        cap = capacity_from_system_info(STRIX_HALO_128)
        assert cap.memory_source == "AMD iGPU"
        assert cap.memory_gb == pytest.approx(111.8)
        assert cap.disk_free_gb == pytest.approx(900)

    @pytest.mark.parametrize(
        "info,source,gb",
        [
            (MAC_M4, "Apple GPU", 11.84),
            (CPU_ONLY, "System RAM", 32),
            (DGPU, "AMD GPU", 24),
        ],
    )
    def test_other_machines(self, info, source, gb):
        cap = capacity_from_system_info(info)
        assert (cap.memory_source, cap.memory_gb) == (source, pytest.approx(gb))

    def test_no_memory_reported_fails_loudly(self):
        with pytest.raises(ModelFitError, match="Update Lemonade"):
            capacity_from_system_info({"devices": {}})


class TestFit:
    def test_qwen_fits_a_128gb_strix_halo(self):
        assert check_fit(
            QWEN.size_gb, capacity_from_system_info(STRIX_HALO_128), QWEN_KV
        ).fits

    def test_qwen_also_fits_a_64gb_strix_halo(self):
        # ~41 GB against a ~55.9 GB pool; Flash's 82.86 GB needs the 128 GB class.
        assert check_fit(
            QWEN.size_gb, capacity_from_system_info(STRIX_HALO_64), QWEN_KV
        ).fits

    @pytest.mark.parametrize(
        "gb, shown", [(0.5, "0.5"), (0.0, "0"), (1.0, "1"), (63.6, "64")]
    )
    def test_a_pool_under_1gb_never_reads_as_0gb(self, gb, shown):
        assert model_fit.format_gb(gb) == shown

    def test_qwen_does_not_fit_the_smallest_machines(self):
        verdict = check_fit(QWEN.size_gb, capacity_from_system_info(MAC_M4), QWEN_KV)
        assert not verdict.fits and "memory" in verdict.reason

    def test_qwen_fits_a_64gb_cpu_box_by_memory_alone(self):
        # It fits; the GPU-only product rule (TestDefaultFollowsTheGpu) is
        # what keeps a CPU-only PC on Gemma.
        cap = capacity_from_system_info(CPU_ONLY_64)
        assert check_fit(QWEN.size_gb, cap, QWEN_KV).fits

    def test_qwen_does_not_fit_a_32gb_cpu_box(self):
        verdict = check_fit(QWEN.size_gb, capacity_from_system_info(CPU_ONLY), QWEN_KV)
        assert not verdict.fits and "~41 GB" in verdict.reason

    def test_qwen_kv_cache_is_its_sparse_attention_layers_at_64k(self):
        # Only 10 of 40 layers are sparse attention; the 30 Gated DeltaNet layers
        # keep a fixed-size state the shared margin covers. Each sparse layer also
        # caches one 128-dim indexer key, raw and pooled. GAIA's q8_0 cache
        # takes 34 bytes per 32 values for K and V; the indexer stays f16.
        kv = 2 * 256 * 2 * 2  # KV heads x dims x K+V x f16
        indexer = 128 * 2 * 2  # dims x raw+pooled x f16
        assert QWEN.kv_bytes_per_token == 10 * (kv + indexer)
        per_token = 10 * (kv * 34 // 64 + indexer)
        assert QWEN_KV == pytest.approx(per_token * lc.GPU_CTX_SIZE / 1e9, abs=0.01)

    def test_qwen_needs_about_41gb(self):
        need = model_fit.required_memory_gb(QWEN.size_gb, QWEN_KV)
        assert need == pytest.approx(41.0, abs=0.05)

    def test_qwen_charges_its_kv_cache(self):
        # A 40.5 GB pool holds the weights and margin (~40 GB) but not the cache.
        assert QWEN_KV > 0
        cap = MachineCapacity(
            memory_gb=40.5, memory_source="AMD GPU", disk_free_gb=None
        )
        assert check_fit(QWEN.size_gb, cap).fits  # weights alone would pass
        verdict = check_fit(QWEN.size_gb, cap, QWEN_KV)
        assert not verdict.fits and "memory" in verdict.reason

    def test_flash_does_not_fit_a_64gb_strix_halo(self):
        # Flash's 82.86 GB (with the vision projector) still needs the full
        # 128 GB Strix Halo class — this is why it stays a manual opt-in
        # rather than something smaller machines get offered.
        verdict = check_fit(
            FLASH.size_gb, capacity_from_system_info(STRIX_HALO_64), FLASH_KV
        )
        assert not verdict.fits and "~89 GB" in verdict.reason

    def test_flash_fits_a_128gb_strix_halo_inside_its_gpu_carve_out(self):
        # ~89 GB fits the 96 GB carve-out alone, so the OS keeps its own RAM.
        need = model_fit.required_memory_gb(FLASH.size_gb, FLASH_KV)
        assert need == pytest.approx(88.9, abs=0.05) and need < 96.0
        assert check_fit(
            FLASH.size_gb, capacity_from_system_info(STRIX_HALO_128), FLASH_KV
        ).fits

    def test_flash_kv_cache_is_its_sparse_attention_layers_at_64k(self):
        # 12 of 48 layers are Qwen Sparse Attention; the rest are Gated DeltaNet.
        per_token = 12 * 2 * 256 * 2 * 2  # layers x KV heads x dims x K+V x f16
        assert FLASH.kv_bytes_per_token == per_token
        assert FLASH_KV == pytest.approx(0.86, abs=0.01)

    def test_flash_stays_at_its_floor_where_its_native_window_does_not_fit(self):
        # It declares its native 256K, but its 82.86 GB of weights leave a
        # 128 GB Strix Halo no room to grow the window past the 64K floor.
        assert FLASH.scales_with_memory and FLASH.max_ctx_size == 262144
        for info in (STRIX_HALO_128, DGPU):
            cap = capacity_from_system_info(info)
            assert lc.context_for_capacity(FLASH, cap) == lc.GPU_CTX_SIZE
            assert lc.kv_cache_for(FLASH, cap) == pytest.approx(FLASH_KV)

    def test_flash_grows_to_its_native_window_where_memory_holds_it(self):
        cap = MachineCapacity(memory_gb=256, memory_source="GPU", disk_free_gb=None)
        assert lc.context_for_capacity(FLASH, cap) == 262144

    def test_disk_is_part_of_fit(self):
        cap = MachineCapacity(memory_gb=112, memory_source="AMD iGPU", disk_free_gb=10)
        verdict = check_fit(QWEN.size_gb, cap)
        assert not verdict.fits and "disk" in verdict.reason

    def test_gemma_fits_the_mac(self):
        assert check_fit(5.97, capacity_from_system_info(MAC_M4)).fits


class TestDefaultPick:
    def test_largest_that_fits_wins(self):
        cap = capacity_from_system_info(STRIX_HALO_128)
        assert pick_default_model([("big", 81.96), ("floor", 0)], cap) == ("big", [])

    def test_floor_is_returned_with_why_the_big_one_was_skipped(self):
        cap = capacity_from_system_info(MAC_M4)
        model_id, skipped = pick_default_model([("big", 81.96), ("floor", 0)], cap)
        assert model_id == "floor"
        assert skipped[0][0] == "big" and "memory" in skipped[0][1]

    @pytest.mark.parametrize(
        "info,expected",
        [
            (STRIX_HALO_128, lc.LARGE_DEFAULT_MODEL_NAME),
            (STRIX_HALO_64, lc.LARGE_DEFAULT_MODEL_NAME),
            (MAC_M4, lc.SMALL_DEFAULT_MODEL_NAME),
        ],
    )
    def test_recommend_reads_lemonade(self, info, expected):
        class FakeClient:
            def get_system_info(self, timeout=None):
                return info

            def health_check(self):
                return {"version": "2026.50.3"}

        model_id, _, _ = lc.recommend_default_chat_model(FakeClient())
        assert model_id == expected


def _windows_laptop(ram_gb: float, carve_out_gb: float) -> dict:
    """An AMD APU laptop on Windows: Lemonade reports installed RAM."""
    return {
        "Physical Memory": f"{ram_gb} GB",
        "OS Version": "Windows 11 Pro",
        "devices": {
            "amd_gpu": [
                {
                    "available": True,
                    "integrated": True,
                    "vram_gb": carve_out_gb,
                    "virtual_mem_gb": (ram_gb - carve_out_gb) / 2,
                }
            ]
        },
        "model_storage": {"free_bytes": 500e9},
    }


def _fake_lemonade(info):
    class FakeClient:
        def get_system_info(self, timeout=None):
            return info

        def health_check(self):
            return {"version": "2026.50.3"}

    return FakeClient()


class TestTiers:
    """Which default each size of PC gets, from 8 GB to 128 GB."""

    @pytest.mark.parametrize(
        "info,expected",
        [
            (_windows_laptop(8, 0.5), lc.TINY_DEFAULT_MODEL_NAME),
            (_windows_laptop(12, 0.5), lc.TINY_DEFAULT_MODEL_NAME),
            (_windows_laptop(16, 0.5), lc.SMALL_DEFAULT_MODEL_NAME),
            (_windows_laptop(16, 4), lc.SMALL_DEFAULT_MODEL_NAME),
            (_windows_laptop(24, 1), lc.DEFAULT_MODEL_NAME),
            (_windows_laptop(32, 2), lc.DEFAULT_MODEL_NAME),
            (STRIX_HALO_64, lc.LARGE_DEFAULT_MODEL_NAME),
            (STRIX_HALO_128, lc.LARGE_DEFAULT_MODEL_NAME),
            ({"Physical Memory": "8 GB", "devices": {}}, lc.TINY_DEFAULT_MODEL_NAME),
            ({"Physical Memory": "16 GB", "devices": {}}, lc.SMALL_DEFAULT_MODEL_NAME),
            (CPU_ONLY, lc.DEFAULT_MODEL_NAME),
            (MAC_M4, lc.SMALL_DEFAULT_MODEL_NAME),
        ],
        ids=[
            "8GB-laptop",
            "12GB-laptop",
            "16GB-laptop",
            "16GB-laptop-4GB-carve-out",
            "24GB-laptop",
            "32GB-laptop",
            "64GB-strix-halo",
            "128GB-strix-halo",
            "8GB-cpu-only",
            "16GB-cpu-only",
            "32GB-cpu-only",
            "16GB-mac",
        ],
    )
    def test_default_per_machine(self, info, expected):
        model_id, _, _ = lc.recommend_default_chat_model(_fake_lemonade(info))
        assert model_id == expected

    def test_gemma_fits_a_16gb_laptop_but_is_passed_over_for_headroom(self):
        """It would load, but leave the OS and other apps too little."""
        info = _windows_laptop(16, 4)
        cap = capacity_from_system_info(info)
        gemma = lc.find_model_requirement(lc.DEFAULT_MODEL_NAME)
        assert check_fit(gemma.size_gb, cap, lc.kv_cache_for(gemma, cap)).fits
        _, skipped, _ = lc.recommend_default_chat_model(_fake_lemonade(info))
        reasons = dict(skipped)
        assert "once 10 GB is kept for other apps" in reasons[lc.DEFAULT_MODEL_NAME]
        # The 4B's ~5.9 GB at q8_0 fits the 6 GB left once apps get theirs.
        assert lc.SMALL_DEFAULT_MODEL_NAME not in reasons

    def test_a_12gb_card_with_16gb_of_ram_gets_gemma(self):
        """The model sits in the card's memory, so the RAM rule does not apply."""
        info = {
            "Physical Memory": "16 GB",
            "OS Version": "Windows 11 Pro",
            "devices": {
                "amd_gpu": [{"available": True, "integrated": False, "vram_gb": 12.0}]
            },
        }
        model_id, _, _ = lc.recommend_default_chat_model(_fake_lemonade(info))
        assert model_id == lc.DEFAULT_MODEL_NAME

    @pytest.mark.parametrize(
        "vram_gb, expected",
        [(6.0, lc.SMALL_DEFAULT_MODEL_NAME), (8.0, lc.DEFAULT_MODEL_NAME)],
    )
    def test_a_dgpu_too_small_for_gemma_gets_the_4b(self, vram_gb, expected):
        info = {
            "Physical Memory": "32 GB",
            "devices": {
                "amd_gpu": [
                    {"available": True, "integrated": False, "vram_gb": vram_gb}
                ]
            },
        }
        model_id, _, _ = lc.recommend_default_chat_model(_fake_lemonade(info))
        assert model_id == expected

    def test_unreadable_memory_keeps_the_old_default(self):
        model_id, skipped, cap = lc.recommend_default_chat_model(
            _fake_lemonade({"devices": {}})
        )
        assert model_id == lc.DEFAULT_MODEL_NAME and cap is None
        assert lc.DEFAULT_MODEL_NAME not in dict(skipped)

    def test_small_defaults_think_off_and_grow_to_their_native_window(self):
        for model_id in (lc.SMALL_DEFAULT_MODEL_NAME, lc.TINY_DEFAULT_MODEL_NAME):
            mr = lc.find_model_requirement(model_id)
            assert mr.thinking is False and mr.feature_tier == "compact"
            assert mr.scales_with_memory and mr.max_ctx_size == 262144
            cap = capacity_from_system_info(STRIX_HALO_128)
            assert lc.context_for_capacity(mr, cap) == 262144
            assert lc.no_thinking_kwargs(model_id) == {
                "chat_template_kwargs": {"enable_thinking": False}
            }
            assert lc.local_sampling_defaults(model_id, False)["temperature"] == 0.7


class TestInstalledRam:
    def test_windows_reports_installed_ram(self):
        cap = capacity_from_system_info(_windows_laptop(16, 4))
        assert cap.installed_ram_gb == 16

    def test_linux_adds_the_apu_carve_out_back(self):
        """Linux reports MemTotal, which the BIOS carve-out is already out of."""
        info = {
            "Physical Memory": "28 GB",
            "OS Version": "Ubuntu 24.04",
            "devices": {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": True,
                        "vram_gb": 4.0,
                        "virtual_mem_gb": 14.0,
                    }
                ]
            },
        }
        cap = capacity_from_system_info(info)
        assert cap.installed_ram_gb == 32
        model_id, _, _ = lc.recommend_default_chat_model(_fake_lemonade(info))
        assert model_id == lc.DEFAULT_MODEL_NAME

    def test_a_dgpu_keeps_its_whole_pool(self):
        """The model sits in the card's own memory, not the apps' RAM."""
        cap = capacity_from_system_info(DGPU)
        assert model_fit.app_reserve_gb(cap) == 0
        assert model_fit.with_app_headroom(cap) == cap


class TestAppHeadroom:
    """Where a model shares the PC's RAM, other apps keep max(10 GB, 25%)."""

    @pytest.mark.parametrize(
        "info,kept,budget",
        [
            (_windows_laptop(8, 0.5), 10, 0),
            (_windows_laptop(16, 4), 10, 6),
            (_windows_laptop(32, 2), 10, 17),
            ({"Physical Memory": "16 GB", "devices": {}}, 10, 6),
            ({"Physical Memory": "64 GB", "devices": {}}, 16, 48),
            (MAC_M4, 10, 6),
        ],
        ids=["8GB-laptop", "16GB-laptop", "32GB-laptop", "16GB-cpu", "64GB-cpu", "mac"],
    )
    def test_budget(self, info, kept, budget):
        cap = model_fit.with_app_headroom(capacity_from_system_info(info))
        assert cap.kept_for_apps_gb == pytest.approx(kept)
        assert cap.memory_gb == pytest.approx(budget)

    def test_applying_it_twice_changes_nothing(self):
        cap = model_fit.with_app_headroom(
            capacity_from_system_info(_windows_laptop(16, 4))
        )
        assert model_fit.with_app_headroom(cap) == cap

    def test_unknown_ram_keeps_the_pool(self):
        info = _windows_laptop(16, 4)
        del info["Physical Memory"]
        info["devices"]["amd_gpu"][0]["virtual_mem_gb"] = 6.0
        cap = capacity_from_system_info(info)
        assert model_fit.with_app_headroom(cap) == cap

    def test_a_window_grows_only_into_what_apps_can_spare(self):
        """Qwen4 on a 64 GB Windows Strix Halo: 48 GB once 16 GB is kept."""
        info = {**STRIX_HALO_64, "OS Version": "Windows 11 Pro"}
        cap = capacity_from_system_info(info)
        roomy = model_fit.with_app_headroom(cap)
        assert roomy.memory_gb == pytest.approx(48)
        window = lc.context_for_capacity(QWEN, cap)
        need = model_fit.required_memory_gb(QWEN.size_gb) + model_fit.kv_cache_gb(
            QWEN.loaded_kv_bytes_per_token, window
        )
        assert need <= roomy.memory_gb
        assert window == 114688 < QWEN.max_ctx_size

    def test_a_report_without_an_os_is_not_counted_twice(self):
        """Only Linux leaves the carve-out out of Physical Memory."""
        info = _windows_laptop(16, 4)
        del info["OS Version"]
        assert capacity_from_system_info(info).installed_ram_gb == 16
        model_id, _, _ = lc.recommend_default_chat_model(_fake_lemonade(info))
        assert model_id == lc.SMALL_DEFAULT_MODEL_NAME


class TestResolveDefault:
    @pytest.mark.parametrize(
        "saved,expected",
        [
            ("Qwen3.5-2B-GGUF", "Qwen3.5-2B-GGUF"),
            ("claude-sonnet-4-6", "Gemma-4-E4B-it-GGUF"),
            ("fireworks.glm-5p3-flash", "Gemma-4-E4B-it-GGUF"),
            (None, "Gemma-4-E4B-it-GGUF"),
        ],
    )
    def test_lemonade_only_callers_get_a_local_model(self, saved, expected):
        """A Claude or cloud default is not something Lemonade can load."""
        cfg = GaiaConfig()
        cfg.default_model = saved
        cfg.save()
        assert lc.resolve_local_chat_model() == expected

    def test_sdk_configs_default_to_the_local_model(self):
        from gaia.chat.sdk import AgentConfig
        from gaia.rag.sdk import RAGConfig

        cfg = GaiaConfig()
        cfg.default_model = lc.TINY_DEFAULT_MODEL_NAME
        cfg.save()
        assert AgentConfig().model == lc.TINY_DEFAULT_MODEL_NAME
        assert RAGConfig().model == lc.TINY_DEFAULT_MODEL_NAME
        cfg.default_model = "claude-sonnet-4-6"
        cfg.save()
        assert AgentConfig().model == lc.DEFAULT_MODEL_NAME

    def test_unset_config_is_gemma(self):
        assert lc.resolve_default_chat_model() == lc.DEFAULT_MODEL_NAME

    def test_config_default_model_wins(self):
        cfg = GaiaConfig()
        cfg.default_model = lc.LARGE_DEFAULT_MODEL_NAME
        cfg.save()
        assert lc.resolve_default_chat_model() == lc.LARGE_DEFAULT_MODEL_NAME


DGPU_32 = {
    "Physical Memory": "64 GB",
    "devices": {"amd_gpu": [{"available": True, "integrated": False, "vram_gb": 32.0}]},
    "model_storage": {"free_bytes": 900e9},
}
DGPU_48 = {
    "Physical Memory": "64 GB",
    "devices": {"amd_gpu": [{"available": True, "integrated": False, "vram_gb": 48.0}]},
    "model_storage": {"free_bytes": 900e9},
}


def _recommend(system_info):
    """What `gaia init` would pick as the chat model on this machine."""
    from unittest.mock import MagicMock

    client = MagicMock()
    client.get_system_info.return_value = system_info
    client.health_check.return_value = {"status": "ok", "version": "2026.50.3"}
    model_id, skipped, _ = lc.recommend_default_chat_model(client)
    return model_id, dict(skipped)


@pytest.mark.parametrize(
    "info",
    [
        STRIX_HALO_128,
        STRIX_HALO_64,
        CPU_ONLY,
        {
            "Physical Memory": "512 GB",
            "devices": {"amd_gpu": [{"available": True, "vram_gb": 400.0}]},
            "model_storage": {"free_bytes": 4000e9},
        },
    ],
)
def test_flash_is_never_picked_as_a_default(info):
    """Opt-in only: no capacity, however large, makes gaia init choose it."""
    model_id, skipped = _recommend(info)
    assert not lc._model_ids_match(model_id, lc.FLASH_OPTION_MODEL_NAME)
    assert lc.FLASH_OPTION_MODEL_NAME not in skipped
    assert lc.FLASH_OPTION_MODEL_NAME not in lc.DEFAULT_MODEL_LADDER


class TestMuseGlimmer:
    """Meta's dense 30B agent model: a built-in, opt-in, sized by memory."""

    GLIMMER = lc.find_model_requirement(lc.MUSE_GLIMMER_MODEL_NAME)

    def test_builtin_pulls_by_name_only(self):
        assert self.GLIMMER.pull_kwargs() == {}
        assert self.GLIMMER.tool_calling
        assert lc.is_tool_calling_model(lc.MUSE_GLIMMER_MODEL_NAME)

    def test_size_counts_the_projector_and_draft_lemonade_downloads(self):
        # Lemonade lists 19.9 GiB: UD-Q4_K_XL + BF16 mmproj + DFlash draft.
        assert self.GLIMMER.size_gb == pytest.approx(19.9 * 2**30 / 1e9, abs=0.02)

    def test_kv_cache_is_its_global_layers(self):
        # 13 of 52 layers are global; the rest slide over a 2048-token window.
        assert self.GLIMMER.kv_bytes_per_token == 13 * 2 * 128 * 2 * 2

    def test_needs_about_24gb_at_64k(self):
        kv = model_fit.kv_cache_gb(
            self.GLIMMER.loaded_kv_bytes_per_token, self.GLIMMER.min_ctx_size
        )
        need = model_fit.required_memory_gb(self.GLIMMER.size_gb, kv)
        assert need == pytest.approx(23.9, abs=0.05)

    @pytest.mark.parametrize(
        "info,window",
        [
            (STRIX_HALO_128, 131072),
            (STRIX_HALO_64, 131072),
            ({"devices": {"amd_dgpu": [{"available": True, "vram_gb": 32.0}]}}, 131072),
        ],
    )
    def test_window_grows_to_its_native_maximum(self, info, window):
        cap = capacity_from_system_info(info)
        assert lc.context_for_capacity(self.GLIMMER, cap) == window

    def test_a_20gb_gpu_is_too_small(self):
        kv = model_fit.kv_cache_gb(
            self.GLIMMER.loaded_kv_bytes_per_token, self.GLIMMER.min_ctx_size
        )
        info = {"devices": {"amd_dgpu": [{"available": True, "vram_gb": 20.0}]}}
        verdict = check_fit(self.GLIMMER.size_gb, capacity_from_system_info(info), kv)
        assert not verdict.fits and "memory" in verdict.reason

    @pytest.mark.parametrize("info", [STRIX_HALO_128, STRIX_HALO_64, DGPU_32])
    def test_is_never_picked_as_a_default(self, info):
        model_id, skipped = _recommend(info)
        assert model_id != lc.MUSE_GLIMMER_MODEL_NAME
        assert lc.MUSE_GLIMMER_MODEL_NAME not in skipped
        assert lc.MUSE_GLIMMER_MODEL_NAME not in lc.DEFAULT_MODEL_LADDER

    def test_samples_with_its_card_and_sends_no_reasoning_switch(self):
        assert lc.local_sampling_defaults(lc.MUSE_GLIMMER_MODEL_NAME) == {
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 64,
            "min_p": 0.0,
        }
        # Its template reads reasoning_strength, not either GAIA switch.
        assert lc.requested_thinking(lc.MUSE_GLIMMER_MODEL_NAME) is None
        assert lc.requested_reasoning_effort(lc.MUSE_GLIMMER_MODEL_NAME) is None

    def test_side_calls_ask_for_its_least_reasoning(self):
        """It cannot stop reasoning; "low" only shortens it."""
        assert lc.no_thinking_kwargs(lc.MUSE_GLIMMER_MODEL_NAME) == {
            "chat_template_kwargs": {"reasoning_strength": "low"}
        }
        assert lc.reasoning_headroom(lc.MUSE_GLIMMER_MODEL_NAME) >= 256
        assert lc.reasoning_headroom(lc.LARGE_DEFAULT_MODEL_NAME) == 0
        assert lc.reasoning_headroom(None) == 0

    def test_reads_images_itself(self):
        """Handing an image to Gemma would evict it and reload both; its own
        encoder answers without a swap."""
        from gaia.installer import model_choice

        assert lc.MUSE_GLIMMER_MODEL_NAME in lc.VISION_CHAT_MODELS
        assert model_choice.reads_images(lc.MUSE_GLIMMER_MODEL_NAME)

    @pytest.mark.parametrize(
        "info,offered",
        [
            (STRIX_HALO_128, True),
            (STRIX_HALO_64, True),
            (DGPU_32, True),
            # ~23.9 GB at q8_0 just fits a 24 GB card.
            (DGPU, True),
            ({"devices": {"amd_dgpu": [{"available": True, "vram_gb": 20.0}]}}, False),
        ],
    )
    def test_offered_for_download_only_where_it_fits(self, info, offered):
        fits = lc.optional_chat_models_that_fit(
            capacity_from_system_info(info), experimental=False
        )
        assert (lc.MUSE_GLIMMER_MODEL_NAME in fits) is offered


class TestDefaultFollowsTheGpu:
    """Qwen4 35B is the default on any PC whose GPU holds it; Gemma elsewhere."""

    @pytest.mark.parametrize("info", [STRIX_HALO_128, STRIX_HALO_64, DGPU_48])
    def test_a_gpu_that_holds_it_gets_qwen(self, info):
        assert _recommend(info)[0] == lc.LARGE_DEFAULT_MODEL_NAME

    @pytest.mark.parametrize("info", [DGPU_32, DGPU])
    def test_a_32gb_or_smaller_gpu_is_too_small(self, info):
        model_id, skipped = _recommend(info)
        assert model_id == lc.DEFAULT_MODEL_NAME
        assert "memory" in skipped[lc.LARGE_DEFAULT_MODEL_NAME]

    @pytest.mark.parametrize("info", [CPU_ONLY, CPU_ONLY_64])
    def test_a_cpu_only_pc_defaults_to_gemma_even_with_the_ram(self, info):
        model_id, skipped = _recommend(info)
        assert model_id == lc.DEFAULT_MODEL_NAME
        reason = skipped[lc.LARGE_DEFAULT_MODEL_NAME]
        assert "GPU" in reason and "gaia config set default_model" in reason


class TestRegistry:
    def test_user_prefix_is_tolerated_in_lookups(self):
        listed = lc.FLASH_OPTION_MODEL_NAME[len("user.") :]
        assert lc.find_model_requirement(listed) is FLASH
        # The listed id must still load at GAIA's 64K window, not the 32K floor.
        assert FLASH.min_ctx_size == lc.GPU_CTX_SIZE

    def test_builtin_pulls_by_name_only(self):
        # Passing recipe for a built-in 400s (#1655).
        gemma = lc.find_model_requirement(lc.DEFAULT_MODEL_NAME)
        assert gemma.pull_kwargs() == {}
        # The default is also a Lemonade built-in — same rule applies.
        assert QWEN.pull_kwargs() == {}

    def test_custom_model_carries_its_registration(self):
        kwargs = FLASH.pull_kwargs()
        assert kwargs["checkpoint"].startswith("unsloth/Qwen3.8-Flash-Next-GGUF:")
        assert kwargs["recipe"] == "llamacpp"
        assert kwargs["mmproj"] == "mmproj-F16.gguf"
        assert kwargs["vision"] is True and kwargs["reasoning"] is True


@pytest.fixture(scope="module")
def doc():
    return json.loads(RECOMMENDED_JSON.read_text(encoding="utf-8"))


class TestTuiDrift:
    """recommended_models.json is the TUI's copy of this rule."""

    def test_fit_constants_match(self, doc):
        assert doc["fit"]["memory_overhead_factor"] == model_fit.MEMORY_OVERHEAD_FACTOR
        assert doc["fit"]["memory_overhead_gb"] == model_fit.MEMORY_OVERHEAD_GB
        assert (
            doc["fit"]["windows_igpu_shared_ram_fraction"]
            == model_fit.WINDOWS_IGPU_SHARED_RAM_FRACTION
        )
        assert doc["fit"]["app_reserve_min_gb"] == model_fit.APP_RESERVE_MIN_GB
        assert doc["fit"]["app_reserve_fraction"] == model_fit.APP_RESERVE_FRACTION
        assert doc["fit"]["loom_runtime_fraction"] == model_fit.LOOM_RUNTIME_FRACTION

    def test_custom_registrations_match_the_python_registry(self, doc):
        custom = [m for m in doc["models"] if m.get("register_as")]
        assert custom, "the TUI must be able to register Qwen3.8 Flash"
        for entry in custom:
            mr = lc.find_model_requirement(entry["register_as"])
            assert mr is not None, f"{entry['register_as']} missing from MODELS"
            assert mr.model_id == entry["register_as"]
            assert entry["id"] == mr.model_id[len("user.") :]
            assert entry["checkpoint"] == mr.checkpoint
            assert entry["recipe"] == mr.recipe
            assert entry.get("mmproj") == mr.mmproj
            assert entry.get("vision", False) == mr.vision
            assert entry.get("reasoning", False) == mr.reasoning
            assert entry["size_gb"] == mr.size_gb
            assert "min_lemonade_version" not in entry

    def test_the_floor_is_marked_and_is_the_ladders_last(self, doc):
        floors = [m["id"] for m in doc["models"] if m.get("floor")]
        assert floors == [lc.DEFAULT_MODEL_LADDER[-1]]

    def test_every_default_is_recommended_in_ladder_order(self, doc):
        """Every tier's default is offered, largest first, as the ladder walks."""
        local = [m["id"] for m in doc["models"] if m["provider"] == "local"]
        assert all(m in local for m in lc.DEFAULT_MODEL_LADDER)
        positions = [local.index(m) for m in lc.DEFAULT_MODEL_LADDER]
        assert positions == sorted(positions)

    def test_fit_inputs_match_the_python_registry(self, doc):
        """The TUI's fit check must judge a model as Python does."""
        for entry in doc["models"]:
            mr = lc.find_model_requirement(entry.get("register_as") or entry["id"])
            if mr is not None:
                # The TUI charges the cache GAIA loads, not the f16 figure.
                assert (
                    entry.get("kv_bytes_per_token", 0) == mr.loaded_kv_bytes_per_token
                ), entry["id"]
                if mr.kv_bytes_per_token:
                    assert entry["min_ctx_size"] == mr.min_ctx_size, entry["id"]
                size = mr.size_gb
                assert entry.get("size_gb") == size, entry["id"]

    def test_the_default_leads_the_local_list(self, doc):
        local = [m["id"] for m in doc["models"] if m["provider"] == "local"]
        assert local[0] == lc.DEFAULT_MODEL_LADDER[0]

    def test_builtin_defaults_carry_no_registration(self, doc):
        """The TUI pulls a built-in by name; a checkpoint or recipe there 400s (#1655)."""
        by_id = {m["id"]: m for m in doc["models"] if m["provider"] == "local"}
        for model_id in (lc.LOOM_DEFAULT_MODEL_NAME, lc.LARGE_DEFAULT_MODEL_NAME):
            for field in ("register_as", "checkpoint", "recipe", "mmproj"):
                assert field not in by_id[model_id], (model_id, field)

    def test_the_tui_charges_an_engine_as_python_does(self, doc):
        """A built-in off llama.cpp names its engine, so the TUI adds its runtime."""
        for entry in doc["models"]:
            mr = lc.find_model_requirement(entry["id"])
            if mr is not None and mr.recipe and not mr.model_id.startswith("user."):
                assert entry.get("engine") == mr.recipe, entry["id"]

    def test_the_previous_default_is_an_option_not_the_first_pick(self, doc):
        local = [m["id"] for m in doc["models"] if m["provider"] == "local"]
        assert lc.RETIRED_LARGE_DEFAULT_MODEL_NAME in local[1:]

    def test_the_multimodal_alternative_is_recommended_and_known(self, doc):
        """Switchable to by name, and sized so the fit check can judge it."""
        local = {m["id"] for m in doc["models"] if m["provider"] == "local"}
        assert lc.FLASH_OPTION_MODEL_NAME[len("user.") :] in local
        assert FLASH is not None and FLASH.size_gb and FLASH.tool_calling


class TestAgentUiFollowsTheMachineDefault:
    def test_ui_default_is_the_configured_model(self):
        from gaia.ui.routers.system import _default_model_name

        assert _default_model_name() == lc.DEFAULT_MODEL_NAME
        cfg = GaiaConfig()
        cfg.default_model = lc.LARGE_DEFAULT_MODEL_NAME
        cfg.save()
        assert _default_model_name() == lc.LARGE_DEFAULT_MODEL_NAME

    def test_ui_matches_a_user_model_by_its_listed_id(self):
        from gaia.ui.routers.system import _norm_model_id

        assert _norm_model_id(lc.FLASH_OPTION_MODEL_NAME) == _norm_model_id(
            "Qwen3.8-Flash-Next-GGUF"
        )


HARDWARE = REPO_ROOT / "tests" / "fixtures" / "hardware"


def _fixture(name):
    return json.loads((HARDWARE / name).read_text(encoding="utf-8"))


class TestRealLemonadeReports:
    """Captured Lemonade 11 /system-info bodies, including ones without VRAM."""

    def test_linux_strix_halo_pool_is_carve_out_plus_gtt(self):
        cap = capacity_from_system_info(_fixture("lemonade11_amd_igpu_linux.json"))
        assert (cap.memory_source, cap.memory_gb) == ("AMD iGPU", pytest.approx(63.0))
        # The default Linux GTT limit (half of RAM) is too small for Flash's
        # 82.86 GB, but the ~27 GB default fits.
        assert not check_fit(FLASH.size_gb, cap).fits
        assert check_fit(QWEN.size_gb, cap, QWEN_KV).fits

    def test_macos_metal(self):
        cap = capacity_from_system_info(_fixture("lemonade11_metal_macos.json"))
        assert (cap.memory_source, cap.memory_gb) == ("Apple GPU", pytest.approx(51.84))

    def test_a_gpu_without_reported_memory_is_not_judged_on_system_ram(self):
        info = _fixture("lemonade11_amd_dgpu_windows.json")
        info["Physical Memory"] = "128 GB"  # would wrongly fit Qwen if used
        with pytest.raises(ModelFitError, match="not its memory"):
            capacity_from_system_info(info)

    _WINDOWS_STRIX_HALO = {
        "Physical Memory": "128.00 GB",
        "devices": {
            "amd_gpu": [
                {
                    "available": True,
                    "family": "gfx1151",
                    "integrated": True,
                    "name": "AMD Radeon(TM) 8060S Graphics",
                }
            ]
        },
    }

    def test_windows_igpu_is_sized_from_its_driver_carve_out(self, monkeypatch):
        """Lemonade 2026.40 on Windows reports this iGPU with no memory."""
        asked = []
        monkeypatch.setattr(
            model_fit,
            "_windows_adapter_memory_gb",
            lambda name: asked.append(name) or 64.0,
        )
        cap = capacity_from_system_info(self._WINDOWS_STRIX_HALO)

        assert asked == ["AMD Radeon(TM) 8060S Graphics"]
        # Lemonade's 128 GB is installed RAM: Windows sees 64 GB and shares half.
        assert (cap.memory_source, cap.memory_gb) == ("AMD iGPU", pytest.approx(96.0))
        assert check_fit(QWEN.size_gb, cap, QWEN_KV).fits

    def test_windows_igpu_from_the_driver_loads_qwen_at_its_native_window(
        self, monkeypatch
    ):
        # The driver's carve-out feeds the same sizing the load uses, not just the fit.
        info = self._WINDOWS_STRIX_HALO
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 64.0)
        monkeypatch.setattr(
            lc.LemonadeClient, "get_system_info", lambda self, timeout=None: info
        )
        monkeypatch.setattr(lc, "_CAPACITY_CACHE", {})
        monkeypatch.delenv("GAIA_CTX_SIZE", raising=False)

        url = "http://windows-strix-halo.test:13305/api/v1"
        assert lc.resolve_ctx_size(lc.LARGE_DEFAULT_MODEL_NAME, base_url=url) == 1048576

    def test_windows_igpu_with_no_recorded_memory_still_fails_loudly(self, monkeypatch):
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 0.0)
        with pytest.raises(ModelFitError, match="not its memory"):
            capacity_from_system_info(self._WINDOWS_STRIX_HALO)

    @staticmethod
    def _windows_igpu(physical):
        info = json.loads(json.dumps(TestRealLemonadeReports._WINDOWS_STRIX_HALO))
        if physical is None:
            del info["Physical Memory"]
        else:
            info["Physical Memory"] = physical
        return info

    @pytest.mark.parametrize(
        "carve_out, physical, pool",
        [
            # #5050: BIOS GPU memory on Auto reserves a token 512 MB.
            (0.5, "128.00 GB", 0.5 + 127.5 / 2),
            # #5050: an HP ZBook Ultra G1a reserves 4 GB.
            (4.0, "128.00 GB", 4.0 + 124.0 / 2),
            # A Strix Halo set to a 32 GB carve-out, as captured on hardware.
            (32.0, "128.00 GB", 32.0 + 48.0),
            # A fixed 96 GB carve-out leaves Windows 32 GB to share half of.
            (96.0, "128.00 GB", 96.0 + 16.0),
        ],
    )
    def test_windows_igpu_small_carve_out_still_fits_qwen(
        self, monkeypatch, carve_out, physical, pool
    ):
        monkeypatch.setattr(
            model_fit, "_windows_adapter_memory_gb", lambda name: carve_out
        )
        cap = capacity_from_system_info(self._windows_igpu(physical))
        assert (cap.memory_source, cap.memory_gb) == ("AMD iGPU", pytest.approx(pool))
        assert check_fit(QWEN.size_gb, cap, QWEN_KV).fits
        model_id, _ = pick_default_model(
            [(QWEN.model_id, QWEN.size_gb, QWEN_KV), (lc.DEFAULT_MODEL_NAME, 6.0)],
            cap,
        )
        assert model_id == QWEN.model_id

    def test_windows_igpu_on_a_16gb_pc_does_not_fit_qwen(self, monkeypatch):
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 0.5)
        cap = capacity_from_system_info(self._windows_igpu("16 GB"))
        assert cap.memory_gb == pytest.approx(0.5 + 15.5 / 2)
        verdict = check_fit(QWEN.size_gb, cap, QWEN_KV)
        assert not verdict.fits
        assert "this PC has 8 GB (AMD iGPU)" in verdict.reason

    def test_windows_igpu_never_fits_flash_on_its_shared_half(self, monkeypatch):
        # ~89 GB is more than 0.5 GB + half of 128 GB; it needs a big carve-out.
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 0.5)
        cap = capacity_from_system_info(self._windows_igpu("128.00 GB"))
        assert not check_fit(FLASH.size_gb, cap, FLASH_KV).fits

    def test_windows_igpu_never_counts_its_carve_out_twice(self, monkeypatch):
        # Installed RAM includes the carve-out; a carve-out at or above it
        # leaves nothing for Windows to share.
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 96.0)
        cap = capacity_from_system_info(self._windows_igpu("96 GB"))
        assert cap.memory_gb == pytest.approx(96.0)
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 64.0)
        cap = capacity_from_system_info(self._windows_igpu("128 GB"))
        assert cap.memory_gb < 128.0

    @pytest.mark.parametrize("physical", [None, "", "unknown", "0 GB", "1.2.3 GB"])
    def test_windows_igpu_carve_out_without_ram_fails_loudly(
        self, monkeypatch, physical
    ):
        """The carve-out alone is never the pool, at any size."""
        monkeypatch.setattr(model_fit, "_windows_adapter_memory_gb", lambda name: 4.0)
        with pytest.raises(ModelFitError) as err:
            capacity_from_system_info(self._windows_igpu(physical))
        assert "Physical Memory" in str(err.value)
        assert "gaia config set default_model" in str(err.value)

    def test_reported_vram_never_reads_the_registry(self, monkeypatch):
        monkeypatch.setattr(
            model_fit,
            "_windows_adapter_memory_gb",
            lambda name: pytest.fail("asked the registry with vram_gb reported"),
        )
        cap = capacity_from_system_info(STRIX_HALO_128)
        assert cap.memory_gb == pytest.approx(96.0 + 15.8)

    def test_a_discrete_gpu_never_reads_the_driver_carve_out(self, monkeypatch):
        monkeypatch.setattr(
            model_fit,
            "_windows_adapter_memory_gb",
            lambda name: pytest.fail("asked about a discrete GPU"),
        )
        with pytest.raises(ModelFitError, match="not its memory"):
            capacity_from_system_info(_fixture("lemonade11_amd_dgpu_windows.json"))

    def test_implausible_discrete_vram_is_not_a_model_capacity(self):
        """Do not turn a malformed byte count into an unsafe context window (#6148)."""
        info = {
            "Physical Memory": "16 GB",
            "devices": {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": False,
                        "name": "AMD Radeon RX 5700 XT",
                        "vram_gb": 17179869184.0,
                    }
                ]
            },
        }

        with pytest.raises(ModelFitError, match="not its memory"):
            capacity_from_system_info(info)

    @pytest.mark.parametrize(
        "raw", [float("nan"), float("inf"), -8.0, 1024.5, 17179869184, True]
    )
    def test_unusable_discrete_vram_never_sizes_a_model(self, raw):
        info = {
            "Physical Memory": "16 GB",
            "devices": {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": False,
                        "name": "GPU",
                        "vram_gb": raw,
                    }
                ]
            },
        }

        with pytest.raises(ModelFitError, match="not its memory"):
            capacity_from_system_info(info)

    def test_vram_of_1024_gib_is_still_believed(self):
        info = {
            "Physical Memory": "16 GB",
            "devices": {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": False,
                        "name": "GPU",
                        "vram_gb": 1024,
                    }
                ]
            },
        }

        assert capacity_from_system_info(info).memory_gb == pytest.approx(1024.0)

    def test_a_bogus_card_listed_first_does_not_hide_the_real_one(self):
        info = {
            "Physical Memory": "16 GB",
            "devices": {
                "amd_gpu": [
                    {
                        "available": True,
                        "integrated": False,
                        "name": "Bogus",
                        "vram_gb": 17179869184.0,
                    },
                    {
                        "available": True,
                        "integrated": False,
                        "name": "AMD Radeon RX 5700 XT",
                        "vram_gb": 8.0,
                    },
                ]
            },
        }

        assert capacity_from_system_info(info).memory_gb == pytest.approx(8.0)

    def test_legacy_amd_igpu_key_is_read(self):
        info = {
            "devices": {
                "amd_igpu": {"available": True, "vram_gb": 96, "virtual_mem_gb": 16}
            }
        }
        assert capacity_from_system_info(info).memory_gb == pytest.approx(112)

    def test_unknown_capacity_keeps_the_floor_model_and_says_why(self):
        info = _fixture("lemonade11_amd_dgpu_windows.json")

        class FakeClient:
            def get_system_info(self, timeout=None):
                return info

            def health_check(self):
                return {"version": "2026.50.3"}

        model_id, skipped, capacity = lc.recommend_default_chat_model(FakeClient())
        assert model_id == lc.DEFAULT_MODEL_NAME and capacity is None
        assert "not its memory" in skipped[0][1]


def test_flash_size_counts_the_vision_projector_lemonade_downloads():
    """Lemonade's own requirement for this checkpoint is 77.2 GiB (82.9 GB): the
    three shards plus mmproj. A smaller figure passes disks Lemonade then refuses."""
    cap = MachineCapacity(memory_gb=112, memory_source="AMD iGPU", disk_free_gb=82.5)
    verdict = check_fit(FLASH.size_gb, cap)
    assert not verdict.fits and "disk" in verdict.reason


def test_a_ladder_model_without_a_size_is_never_guessed_in(monkeypatch):
    """A size of 0 would fit every PC; a larger default must have a known size."""
    import dataclasses

    sizeless = dataclasses.replace(QWEN, size_gb=None)
    real = lc.find_model_requirement
    monkeypatch.setattr(
        lc,
        "find_model_requirement",
        lambda mid: sizeless if mid == lc.LARGE_DEFAULT_MODEL_NAME else real(mid),
    )

    class FakeClient:
        def get_system_info(self, timeout=None):
            return STRIX_HALO_128

        def health_check(self):
            return {"version": "2026.50.3"}

    model_id, skipped, _ = lc.recommend_default_chat_model(FakeClient())
    assert model_id == lc.DEFAULT_MODEL_NAME
    why = dict(skipped)[lc.LARGE_DEFAULT_MODEL_NAME]
    assert "size" in why


class TestQwenWindowFollowsMemory:
    """Qwen4 loads with the largest window this PC's memory holds, to 256K."""

    @pytest.mark.parametrize(
        "info,window",
        [
            # 96 GB carve-out + 15.8 GB GTT: the full 1M window.
            (STRIX_HALO_128, 1048576),
            # 48 GB once 16 GB is kept for apps: 43.2 GB usable - 40 GB weights
            # - 1.35 GB embedder leaves ~1.9 GB, ~115K of q8_0 KV.
            (STRIX_HALO_64, 114688),
            # 48 GB card: the same arithmetic on its own memory.
            (
                {"devices": {"amd_dgpu": [{"available": True, "vram_gb": 48.0}]}},
                114688,
            ),
            # 32 GB card: Qwen4 is not the default here; forced, it gets 64K.
            (DGPU_32, lc.GPU_CTX_SIZE),
        ],
    )
    def test_window_per_machine(self, info, window):
        cap = capacity_from_system_info(info)
        assert lc.context_for_capacity(QWEN, cap) == window

    def test_native_maximum_is_registered_next_to_the_floor(self):
        assert (QWEN.min_ctx_size, QWEN.max_ctx_size) == (lc.GPU_CTX_SIZE, 1048576)
        assert QWEN.kv_bytes_per_token == 10 * (2 * 256 * 2 * 2 + 128 * 2 * 2)

    def test_gemma_grows_to_its_native_window(self):
        gemma = lc.find_model_requirement(lc.DEFAULT_MODEL_NAME)
        assert gemma.scales_with_memory and gemma.max_ctx_size == 131072
        for info in (STRIX_HALO_128, DGPU, CPU_ONLY):
            cap = capacity_from_system_info(info)
            assert lc.context_for_capacity(gemma, cap) == 131072
        # A 16 GB Mac keeps the RAM other apps need: Gemma stays at its floor.
        cap = capacity_from_system_info(MAC_M4)
        assert lc.context_for_capacity(gemma, cap) == lc.GPU_CTX_SIZE

    def test_default_pick_charges_the_window_the_load_requests(self, monkeypatch):
        """A 48 GB card qualifies at the ~115K window it will load."""
        charged = []
        real = model_fit.check_fit

        def spy(size_gb, capacity, kv=0.0):
            charged.append(kv)
            return real(size_gb, capacity, kv)

        monkeypatch.setattr(model_fit, "check_fit", spy)
        info = {
            "devices": {"amd_dgpu": [{"available": True, "vram_gb": 48.0}]},
            "model_storage": {"free_bytes": 900e9},
        }

        class FakeClient:
            def get_system_info(self, timeout=None):
                return info

            def health_check(self):
                return {"version": "2026.50.3"}

        model_id, _, cap = lc.recommend_default_chat_model(FakeClient())
        assert model_id == lc.LARGE_DEFAULT_MODEL_NAME
        window = lc.context_for_capacity(QWEN, cap)
        assert window == 114688
        assert charged[0] == pytest.approx(
            model_fit.kv_cache_gb(QWEN.loaded_kv_bytes_per_token, window)
        )


def _with_loom(info, state):
    out = copy.deepcopy(info)
    out["recipes"] = {"loom": {"backends": {"hrx": {"state": state}}}}
    return out


@pytest.mark.parametrize(
    "info, loom_fits",
    [
        # Loom runs here and its ~49 GB fits beside other apps.
        (_with_loom(STRIX_HALO_128, "installable"), True),
        # Loom runs, but 48 GB is left once other apps get theirs.
        (_with_loom(STRIX_HALO_64, "installable"), False),
        # This GPU runs no Loom backend.
        (_with_loom(STRIX_HALO_128, "unsupported"), False),
        # A Lemonade that says nothing about Loom is no proof it runs.
        (STRIX_HALO_128, False),
    ],
)
def test_qwen4_on_loom_is_offered_where_it_runs_but_never_picked(info, loom_fits):
    class FakeClient:
        def get_system_info(self, timeout=None):
            return info

        def health_check(self):
            return {"version": "2026.50.10"}

    capacity = model_fit.capacity_from_system_info(info)
    fits, _ = lc.ladder_verdict(FakeClient(), lc.LOOM_DEFAULT_MODEL_NAME, capacity)
    assert fits is loom_fits
    model_id, skipped, _ = lc.recommend_default_chat_model(FakeClient())
    assert model_id == lc.LARGE_DEFAULT_MODEL_NAME
    assert any(
        m == lc.LOOM_DEFAULT_MODEL_NAME and why.startswith("experimental")
        for m, why in skipped
    )


def test_an_older_lemonade_never_gets_qwen4_on_loom():
    class FakeClient:
        def get_system_info(self, timeout=None):
            return _with_loom(STRIX_HALO_128, "installable")

        def health_check(self):
            return {"version": "2026.50.3"}

    assert (
        lc.recommend_default_chat_model(FakeClient())[0] == lc.LARGE_DEFAULT_MODEL_NAME
    )


def test_a_lemonade_that_stops_answering_rules_loom_out_and_says_why():
    class FakeClient:
        def get_system_info(self, timeout=None):
            raise lc.LemonadeClientError("connection reset")

        def health_check(self):
            return {"version": "2026.50.10"}

    capacity = model_fit.capacity_from_system_info(
        _with_loom(STRIX_HALO_128, "installable")
    )
    assert lc.ladder_verdict(FakeClient(), lc.LOOM_DEFAULT_MODEL_NAME, capacity) == (
        False,
        "Lemonade did not say whether this PC runs loom models: connection reset",
    )


def test_the_tui_tags_exactly_the_experimental_models(doc):
    """The TUI picker's Experimental tag follows EXPERIMENTAL_CHAT_MODELS."""
    tagged = {m["id"] for m in doc["models"] if m.get("experimental")}
    assert tagged == set(lc.EXPERIMENTAL_CHAT_MODELS)


def test_an_experimental_model_is_never_the_floor():
    assert lc.DEFAULT_MODEL_LADDER[-1] not in lc.EXPERIMENTAL_CHAT_MODELS
