# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Qwen4-35B-A3B as the large default: registration, fit, window and thinking.

Every number here traces to the model or to llama.cpp, never to a guess:
- the Lemonade built-in entry (``src/cpp/resources/server_models.json`` at
  v2026.50.3: ``unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL`` + ``mmproj-F16.gguf``,
  37.1 GB);
- the model's ``config.json`` (40 layers, every 4th full attention, 2 KV heads x
  256 dims, a 128-dim sparse-attention indexer);
- llama.cpp b12973's ``llama_memory_hybrid_idx`` (indexer cache: one K head of
  raw + pooled 128-dim keys, no V) and the Qwen4 chat template.
"""

import json
from pathlib import Path

import pytest
import responses

from gaia.llm import lemonade_client as lc
from gaia.llm import model_fit
from gaia.llm.model_fit import capacity_from_system_info, check_fit

REPO_ROOT = Path(__file__).resolve().parents[2]
QWEN4 = lc.find_model_requirement(lc.LARGE_DEFAULT_MODEL_NAME)
QWEN36 = lc.find_model_requirement(lc.RETIRED_LARGE_DEFAULT_MODEL_NAME)


def _strix_halo_linux(ram_gb: float, carve_out_gb: float, gtt_gb: float) -> dict:
    return {
        "Physical Memory": f"{ram_gb} GB",
        "devices": {
            "amd_gpu": [
                {
                    "available": True,
                    "integrated": True,
                    "vram_gb": carve_out_gb,
                    "virtual_mem_gb": gtt_gb,
                }
            ]
        },
        "model_storage": {"free_bytes": 900e9},
    }


def _strix_halo_windows(ram_gb: float, carve_out_gb: float) -> dict:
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
        "model_storage": {"free_bytes": 900e9},
    }


def _dgpu(vram_gb: float) -> dict:
    return {
        "Physical Memory": "64 GB",
        "devices": {
            "amd_gpu": [{"available": True, "integrated": False, "vram_gb": vram_gb}]
        },
        "model_storage": {"free_bytes": 900e9},
    }


def _cpu_only(ram_gb: float) -> dict:
    return {
        "Physical Memory": f"{ram_gb} GB",
        "devices": {"amd_gpu": []},
        "model_storage": {"free_bytes": 900e9},
    }


def _recommend(info, version="2026.50.3", downloaded=()):
    class FakeClient:
        def get_system_info(self, timeout=None):
            return info

        def health_check(self):
            return {"version": version} if version else {}

        def check_model_available(self, model_id):
            return model_id in downloaded

    model_id, skipped, _ = lc.recommend_default_chat_model(FakeClient())
    return model_id, dict(skipped)


class TestOlderLemonade:
    """Qwen4 downloads only from Lemonade 2026.50.3 on; an older server keeps Gemma."""

    @pytest.mark.parametrize("version", ["2026.44.1", "2026.50.2", None])
    def test_an_older_server_is_not_offered_qwen4_and_is_told_why(self, version):
        model_id, skipped = _recommend(_strix_halo_windows(128, 96), version)
        assert model_id == lc.DEFAULT_MODEL_NAME
        why = skipped[lc.LARGE_DEFAULT_MODEL_NAME]
        assert "Lemonade 2026.50.3 or newer" in why
        assert (version or "reports no version") in why

    @pytest.mark.parametrize(
        "version", ["2026.50.3", "2026.51.0", "2026.50.3~2.abc1234"]
    )
    def test_a_server_from_2026_50_3_on_gets_it(self, version):
        assert (
            _recommend(_strix_halo_windows(128, 96), version)[0]
            == lc.LARGE_DEFAULT_MODEL_NAME
        )

    def test_models_below_qwen4_need_no_particular_version(self):
        assert lc.lemonade_too_old_for(object(), lc.DEFAULT_MODEL_NAME) is None


class TestRegistration:
    def test_is_the_lemonade_builtin_name(self):
        assert lc.LARGE_DEFAULT_MODEL_NAME == "Qwen4-35B-A3B-GGUF"
        assert QWEN4.model_id == lc.LARGE_DEFAULT_MODEL_NAME
        assert not QWEN4.model_id.startswith("user.")

    def test_builtin_carries_no_registration(self):
        """Lemonade 400s a recipe for a built-in (#1655); the projector is its own."""
        assert QWEN4.pull_kwargs() == {}
        assert (QWEN4.checkpoint, QWEN4.recipe, QWEN4.mmproj) == (None, None, None)

    @responses.activate
    def test_pull_body_is_the_name_alone(self, monkeypatch):
        """The request Lemonade receives, not just that a pull was made."""
        for name in ("LEMONADE_BASE_URL", "LEMONADE_API_KEY", "LEMONADE_PORT"):
            monkeypatch.delenv(name, raising=False)
        client = lc.LemonadeClient(host="localhost", port=13305, verbose=False)
        url = f"{client.base_url}/pull"
        responses.add(responses.POST, url, json={"status": "success"}, status=200)
        client.pull_model(lc.LARGE_DEFAULT_MODEL_NAME, **QWEN4.pull_kwargs())
        body = json.loads(responses.calls[-1].request.body)
        assert body == {"model_name": "Qwen4-35B-A3B-GGUF"}

    @responses.activate
    def test_a_user_prefixed_request_is_not_turned_into_a_registration(
        self, monkeypatch
    ):
        """A ``user.`` spelling must not invent a checkpoint for a built-in."""
        for name in ("LEMONADE_BASE_URL", "LEMONADE_API_KEY", "LEMONADE_PORT"):
            monkeypatch.delenv(name, raising=False)
        client = lc.LemonadeClient(host="localhost", port=13305, verbose=False)
        responses.add(
            responses.POST,
            f"{client.base_url}/pull",
            json={"status": "success"},
            status=200,
        )
        client.pull_model("user.Qwen4-35B-A3B-GGUF")
        body = json.loads(responses.calls[-1].request.body)
        assert "checkpoint" not in body and "recipe" not in body

    def test_takes_native_tool_calls(self):
        assert QWEN4.tool_calling
        assert lc.is_tool_calling_model(lc.LARGE_DEFAULT_MODEL_NAME)
        assert lc.is_tool_calling_model("user.Qwen4-35B-A3B-GGUF")

    def test_reads_images_itself(self):
        """Vision on the chat model means no second model is loaded for images."""
        from gaia.installer import model_choice

        assert lc.LARGE_DEFAULT_MODEL_NAME in lc.VISION_CHAT_MODELS
        assert model_choice.reads_images(lc.LARGE_DEFAULT_MODEL_NAME)

    def test_size_is_what_lemonade_lists(self):
        # 24,719,106,144 + 11,520,258,240 B of shards + 899,283,200 B projector.
        shards_and_projector = (24_719_106_144 + 11_520_258_240 + 899_283_200) / 1e9
        assert QWEN4.size_gb == pytest.approx(shards_and_projector, abs=0.05)

    def test_the_previous_default_stays_an_option_but_is_never_the_pick(self):
        """Qwen3.6 keeps its window, sampling and tool calls, and the pickers
        still offer it, but no ladder picks it as the default."""
        assert QWEN36 is not None and QWEN36.model_id == "Qwen3.6-35B-A3B-GGUF"
        assert QWEN36.pull_kwargs() == {}
        assert lc.is_tool_calling_model(lc.RETIRED_LARGE_DEFAULT_MODEL_NAME)
        assert lc.RETIRED_LARGE_DEFAULT_MODEL_NAME not in lc.DEFAULT_MODEL_LADDER
        assert lc.RETIRED_LARGE_DEFAULT_MODEL_NAME in lc.VERIFIED_MODELS
        assert lc.RETIRED_LARGE_DEFAULT_MODEL_NAME in lc.OPTIONAL_CHAT_MODELS

    def test_the_tui_picker_still_lists_the_previous_default(self):
        doc = json.loads(
            (
                REPO_ROOT / "tui" / "internal" / "lemonade" / "recommended_models.json"
            ).read_text(encoding="utf-8")
        )
        entry = next(m for m in doc["models"] if m["id"] == QWEN36.model_id)
        assert entry["note"].startswith("optional:")
        assert entry["size_gb"] == QWEN36.size_gb
        assert entry["kv_bytes_per_token"] == QWEN36.kv_bytes_per_token


class TestKvCache:
    def test_per_token_is_its_sparse_layers_plus_the_indexer(self):
        sparse_layers = 40 // 4
        kv = 2 * 256 * 2 * 2  # KV heads x head dim x K+V x f16
        indexer = 1 * 128 * 2 * 2  # one K head x 128 dims x raw+pooled x f16
        assert QWEN4.kv_bytes_per_token == sparse_layers * (kv + indexer) == 25600

    def test_costs_more_per_token_than_qwen3_6(self):
        """The indexer adds 25%; the card's smaller cache is against dense attention."""
        assert QWEN4.kv_bytes_per_token == QWEN36.kv_bytes_per_token * 5 // 4

    @pytest.mark.parametrize(
        "ctx, gb",
        [(65536, 1.68), (131072, 3.36), (262144, 6.71), (1048576, 26.84)],
    )
    def test_cache_at_each_window(self, ctx, gb):
        assert model_fit.kv_cache_gb(QWEN4.kv_bytes_per_token, ctx) == pytest.approx(
            gb, abs=0.01
        )

    def test_needs_about_42gb_at_its_64k_floor(self):
        kv = model_fit.kv_cache_gb(QWEN4.kv_bytes_per_token, QWEN4.min_ctx_size)
        need = model_fit.required_memory_gb(QWEN4.size_gb, kv)
        assert need == pytest.approx(41.6, abs=0.05)


class TestWindow:
    def test_floor_and_ceiling(self):
        assert QWEN4.min_ctx_size == lc.GPU_CTX_SIZE
        # Its native 1,048,576 window, wherever memory holds the cache.
        assert QWEN4.max_ctx_size == 1048576
        assert QWEN4.scales_with_memory

    @pytest.mark.parametrize(
        "info, window",
        [
            # 96 GB for models would hold 1M; Automatic stops at 256K.
            (_strix_halo_linux(128, 96, 15.8), lc.AUTOMATIC_MAX_CTX_SIZE),
            (_strix_halo_windows(128, 96), lc.AUTOMATIC_MAX_CTX_SIZE),
            (_strix_halo_windows(96, 48), lc.AUTOMATIC_MAX_CTX_SIZE),
            # 48 GB left once 16 GB is kept for apps: room for 72K of cache.
            (_strix_halo_linux(64, 48, 7.9), 73728),
            (_strix_halo_windows(64, 32), 73728),
            # A machine that cannot hold it still asks for no less than the floor.
            (_dgpu(32), lc.GPU_CTX_SIZE),
        ],
        ids=[
            "halo-128",
            "halo-128-win",
            "halo-96-win",
            "halo-64",
            "halo-64-win",
            "dgpu-32",
        ],
    )
    def test_window_per_machine(self, info, window):
        cap = capacity_from_system_info(info)
        assert lc.context_for_capacity(QWEN4, cap) == window

    def test_automatic_never_exceeds_its_ceiling_on_a_huge_machine(self):
        cap = capacity_from_system_info(_dgpu(400))
        assert lc.context_for_capacity(QWEN4, cap) == lc.AUTOMATIC_MAX_CTX_SIZE

    def test_a_user_can_still_pick_the_full_1m_where_it_fits(self):
        from gaia.llm.context_choice import context_range

        span = context_range(QWEN4.model_id, capacity_from_system_info(_dgpu(400)))
        assert span["automatic"] == lc.AUTOMATIC_MAX_CTX_SIZE
        assert span["max_fit"] == QWEN4.max_ctx_size
        assert QWEN4.max_ctx_size in span["options"]


class TestDefaultPick:
    @pytest.mark.parametrize(
        "info",
        [
            _strix_halo_linux(128, 96, 15.8),
            _strix_halo_windows(128, 96),
            _strix_halo_windows(96, 48),
            _strix_halo_linux(64, 48, 7.9),
            _strix_halo_windows(64, 32),
            _dgpu(48),
        ],
        ids=[
            "halo-128",
            "halo-128-win",
            "halo-96-win",
            "halo-64",
            "halo-64-win-32gb-carve-out",
            "dgpu-48",
        ],
    )
    def test_picked_where_a_gpu_holds_it(self, info):
        assert _recommend(info)[0] == lc.LARGE_DEFAULT_MODEL_NAME

    @pytest.mark.parametrize(
        "info",
        [_dgpu(32), _strix_halo_windows(64, 16)],
        ids=["dgpu-32", "halo-64-win-16gb-carve-out"],
    )
    def test_a_gpu_too_small_for_it_gets_gemma(self, info):
        """~42 GB does not fit 32 GB of VRAM, nor 40 GB once apps get theirs."""
        model_id, skipped = _recommend(info)
        assert model_id == lc.DEFAULT_MODEL_NAME
        assert "~42 GB" in skipped[lc.LARGE_DEFAULT_MODEL_NAME]
        assert lc.RETIRED_LARGE_DEFAULT_MODEL_NAME not in skipped

    def test_just_below_the_line_does_not_fit(self):
        need = model_fit.required_memory_gb(
            QWEN4.size_gb,
            model_fit.kv_cache_gb(QWEN4.kv_bytes_per_token, QWEN4.min_ctx_size),
        )
        below = model_fit.MachineCapacity(
            memory_gb=need - 0.01, memory_source="AMD GPU", disk_free_gb=None
        )
        at = model_fit.MachineCapacity(
            memory_gb=need, memory_source="AMD GPU", disk_free_gb=None
        )
        kv = lc.kv_cache_for(QWEN4, below)
        assert not check_fit(QWEN4.size_gb, below, kv).fits
        assert check_fit(QWEN4.size_gb, at, lc.kv_cache_for(QWEN4, at)).fits

    @pytest.mark.parametrize("ram", [32, 64, 128, 512])
    def test_never_the_default_on_a_cpu_only_pc(self, ram):
        """A product rule: it fits big RAM but decodes too slowly without a GPU."""
        model_id, skipped = _recommend(_cpu_only(ram))
        assert model_id != lc.LARGE_DEFAULT_MODEL_NAME
        assert "GPU" in skipped[lc.LARGE_DEFAULT_MODEL_NAME]

    def test_a_small_disk_rules_it_out(self):
        info = _strix_halo_linux(128, 96, 15.8)
        info["model_storage"] = {"free_bytes": 30e9}
        model_id, skipped = _recommend(info)
        assert model_id != lc.LARGE_DEFAULT_MODEL_NAME
        assert "disk" in skipped[lc.LARGE_DEFAULT_MODEL_NAME]

    def test_a_small_disk_keeps_it_when_already_downloaded(self):
        info = _strix_halo_linux(128, 96, 15.8)
        info["model_storage"] = {"free_bytes": 30e9}
        model_id, _ = _recommend(info, downloaded={lc.LARGE_DEFAULT_MODEL_NAME})
        assert model_id == lc.LARGE_DEFAULT_MODEL_NAME

    def test_ladder_is_largest_first(self):
        assert lc.DEFAULT_MODEL_LADDER[:2] == (
            lc.LARGE_DEFAULT_MODEL_NAME,
            lc.DEFAULT_MODEL_NAME,
        )
        sizes = [lc.find_model_requirement(m).size_gb for m in lc.DEFAULT_MODEL_LADDER]
        assert sizes == sorted(sizes, reverse=True)
        assert lc.above_gemma(lc.LARGE_DEFAULT_MODEL_NAME)
        assert not lc.above_gemma(lc.RETIRED_LARGE_DEFAULT_MODEL_NAME)


class TestThinking:
    def test_thinks_by_default_and_never_sends_an_effort(self, monkeypatch):
        """Its template raises on "medium" and on an effort that contradicts the switch."""
        monkeypatch.setenv("GAIA_REASONING_EFFORT", "medium")
        assert QWEN4.thinking is True and QWEN4.reasoning_effort is None
        assert lc.requested_thinking(lc.LARGE_DEFAULT_MODEL_NAME) is True
        assert lc.requested_reasoning_effort(lc.LARGE_DEFAULT_MODEL_NAME) is None

    def test_side_calls_switch_thinking_off(self):
        assert lc.no_thinking_kwargs(lc.LARGE_DEFAULT_MODEL_NAME) == {
            "chat_template_kwargs": {"enable_thinking": False}
        }
        assert lc.reasoning_headroom(lc.LARGE_DEFAULT_MODEL_NAME) == 0

    @pytest.mark.parametrize(
        "kwargs, thinking",
        [
            ({"reasoning_effort": "off"}, False),
            ({"reasoning_effort": "OFF "}, False),
            ({"reasoning_effort": "low"}, True),
            ({"reasoning_effort": "high"}, True),
            ({"reasoning_effort": "xhigh"}, True),
            # An explicit switch wins; the template then rejects the pair itself.
            ({"enable_thinking": False, "reasoning_effort": "high"}, False),
            ({"reasoning_effort": ""}, True),
            ({"reasoning_effort": None}, True),
            ({}, True),
        ],
    )
    def test_a_callers_effort_sets_a_switch_that_agrees(self, kwargs, thinking):
        assert lc.requested_thinking(lc.LARGE_DEFAULT_MODEL_NAME, kwargs) is thinking

    @pytest.mark.parametrize(
        "model_id",
        [lc.GPT_OSS_20B_MODEL_NAME, lc.MUSE_GLIMMER_MODEL_NAME, lc.DEFAULT_MODEL_NAME],
    )
    def test_models_without_the_switch_still_get_none(self, model_id):
        """An effort must not add enable_thinking to a template that lacks it."""
        assert lc.requested_thinking(model_id, {"reasoning_effort": "low"}) is None

    def test_mirrored_in_gaiacpp(self):
        probes = json.loads(
            (
                REPO_ROOT / "cpp" / "tests" / "fixtures" / "thinking_probes.json"
            ).read_text(encoding="utf-8")
        )["probes"]
        assert probes[lc.LARGE_DEFAULT_MODEL_NAME] is True
        assert probes["user." + lc.LARGE_DEFAULT_MODEL_NAME] is True


class TestSampling:
    def test_thinking_uses_the_cards_profile(self):
        assert lc.local_sampling_defaults(lc.LARGE_DEFAULT_MODEL_NAME, True) == {
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 0.0,
            "repeat_penalty": 1.0,
        }

    def test_non_thinking_uses_the_cards_profile(self):
        assert lc.local_sampling_defaults(lc.LARGE_DEFAULT_MODEL_NAME, False) == {
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.5,
            "repeat_penalty": 1.0,
        }

    def test_default_mode_is_thinking(self):
        assert lc.local_sampling_defaults(
            lc.LARGE_DEFAULT_MODEL_NAME
        ) == lc.local_sampling_defaults(lc.LARGE_DEFAULT_MODEL_NAME, True)

    def test_an_effort_of_off_samples_as_non_thinking(self):
        thinking = lc.requested_thinking(
            lc.LARGE_DEFAULT_MODEL_NAME, {"reasoning_effort": "off"}
        )
        assert lc.local_sampling_defaults(lc.LARGE_DEFAULT_MODEL_NAME, thinking)[
            "temperature"
        ] == pytest.approx(0.7)

    def test_the_retired_default_keeps_its_own_profile(self):
        assert lc.local_sampling_defaults(lc.RETIRED_LARGE_DEFAULT_MODEL_NAME, True)[
            "temperature"
        ] == pytest.approx(0.6)


class TestTuiCopy:
    @pytest.fixture(scope="class")
    def entry(self):
        doc = json.loads(
            (
                REPO_ROOT / "tui" / "internal" / "lemonade" / "recommended_models.json"
            ).read_text(encoding="utf-8")
        )
        local = [m for m in doc["models"] if m["provider"] == "local"]
        assert local[0]["id"] == lc.LARGE_DEFAULT_MODEL_NAME
        return local[0]

    def test_fit_inputs_match(self, entry):
        assert entry["size_gb"] == QWEN4.size_gb
        assert entry["min_ctx_size"] == QWEN4.min_ctx_size
        assert entry["kv_bytes_per_token"] == QWEN4.kv_bytes_per_token

    def test_pulled_by_name(self, entry):
        assert not {"register_as", "checkpoint", "recipe", "mmproj"} & set(entry)
