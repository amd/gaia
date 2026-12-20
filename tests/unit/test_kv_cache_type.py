# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Memory figures charge the KV cache GAIA loads with, not llama.cpp's f16 default (#9989)."""

import json
from pathlib import Path

import pytest

from gaia import harness_modes
from gaia.llm import lemonade_client as lc
from gaia.llm import model_fit

REPO_ROOT = Path(__file__).resolve().parents[2]
QWEN4 = lc.find_model_requirement(lc.LARGE_DEFAULT_MODEL_NAME)
GEMMA = lc.find_model_requirement(lc.DEFAULT_MODEL_NAME)


class TestCacheTypeFactor:
    def test_no_cache_flags_is_f16(self):
        assert model_fit.kv_cache_type_factor("--parallel 1") == 1.0

    @pytest.mark.parametrize(
        "args",
        [
            "--cache-type-k q8_0 --cache-type-v q8_0",
            "-ctk q8_0 -ctv q8_0",
        ],
    )
    def test_q8_0_is_34_bytes_per_32_values(self, args):
        assert model_fit.kv_cache_type_factor(args) == pytest.approx(34 / 64)

    def test_k_and_v_are_charged_separately(self):
        factor = model_fit.kv_cache_type_factor("-ctk q8_0")
        assert factor == pytest.approx((34 / 32 + 2) / 4)

    def test_an_unknown_cache_type_raises(self):
        with pytest.raises(ValueError, match="KV_CACHE_TYPE_BYTES"):
            model_fit.kv_cache_type_factor("-ctk q3_k -ctv q3_k")


class TestGaiasChatFlags:
    @pytest.mark.parametrize(
        "args", [lc.CHAT_LLAMACPP_ARGS, harness_modes.COMPACT_LLAMACPP_ARGS]
    )
    def test_the_factor_is_the_one_both_flag_sets_load(self, args):
        assert model_fit.kv_cache_type_factor(args) == lc.LLAMACPP_KV_CACHE_FACTOR

    def test_the_chat_flags_load_q8_0(self):
        assert lc.LLAMACPP_KV_CACHE_FACTOR == pytest.approx(34 / 64)


class TestLoadedFigure:
    def test_a_llamacpp_model_is_charged_its_q8_0_cache(self):
        assert GEMMA.loaded_kv_bytes_per_token == 16384 * 34 // 64

    def test_qwen4s_indexer_keys_stay_at_f16(self):
        indexer = 10 * 128 * 2 * 2
        assert QWEN4.kv_f16_only_bytes_per_token == indexer
        assert QWEN4.loaded_kv_bytes_per_token == (25600 - indexer) * 34 // 64 + indexer

    def test_an_npu_model_keeps_its_own_figure(self):
        npu = lc.find_model_requirement(lc.NPU_DEFAULT_MODEL_NAME)
        assert npu.kv_bytes_per_token
        assert npu.loaded_kv_bytes_per_token == npu.kv_bytes_per_token

    def test_qwen4_on_a_128gb_strix_halo_needs_about_57gb_not_72(self, monkeypatch):
        """The figure #9989 reported: 71.7 GB with an f16 cache at its 1M window."""
        monkeypatch.setattr(lc, "co_resident_reserve_gb", lambda capacity: 0.0)
        monkeypatch.setattr(
            "gaia.llm.context_choice.capped", lambda max_ctx, floor: max_ctx
        )
        halo = model_fit.MachineCapacity(
            memory_gb=96.0,
            memory_source="AMD iGPU",
            disk_free_gb=None,
            installed_ram_gb=128.0,
        )
        assert lc.context_for_capacity(QWEN4, halo) == QWEN4.max_ctx_size
        need = model_fit.required_memory_gb(QWEN4.size_gb, lc.kv_cache_for(QWEN4, halo))
        assert need == pytest.approx(56.7, abs=0.05)

    def test_the_tui_charges_the_same_cache(self):
        doc = json.loads(
            (
                REPO_ROOT / "tui" / "internal" / "lemonade" / "recommended_models.json"
            ).read_text(encoding="utf-8")
        )
        entry = next(m for m in doc["models"] if m["id"] == QWEN4.model_id)
        assert entry["kv_bytes_per_token"] == QWEN4.loaded_kv_bytes_per_token == 16000
