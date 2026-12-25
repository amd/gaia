# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Lemonade's two Q4 builds of Qwen4 for Loom are one model to GAIA.

``Qwen4-35B-A3B-UD-Q4_K_XL-Loom`` is the build GAIA offers on a Strix Halo;
``Qwen4-35B-A3B-Loom`` (Q4_K_M) is offered on a Radeon gfx120X and keeps working
wherever it is already used.
"""

import json
from unittest.mock import patch

import pytest
import responses

from gaia import config as config_mod
from gaia.installer.model_choice import memory_fit
from gaia.llm import lemonade_client as lc
from gaia.llm import model_fit
from gaia.llm.model_fit import GpuMemoryUse, OsMemory
from gaia.llm.providers.lemonade import LemonadeProvider
from gaia.llm.thinking_choice import save_thinking_level
from gaia.ui import local_models
from gaia.ui import setup_plan as sp
from gaia.ui.local_models import friendly_name
from gaia.ui.routers import providers

UD = "Qwen4-35B-A3B-UD-Q4_K_XL-Loom"
Q4_K_M = "Qwen4-35B-A3B-Loom"
Q6 = "Qwen4-35B-A3B-UD-Q6_K_XL-Loom"
GGUF = lc.LARGE_DEFAULT_MODEL_NAME
BUILDS = [UD, Q4_K_M]
URL = "http://localhost:13305/api/v1"

LOOM_RUNS = {"loom": {"backends": {"hrx": {"state": "installable"}}}}
STRIX_HALO = {
    "Physical Memory": "128 GB",
    "devices": {
        "amd_gpu": [
            {
                "available": True,
                "integrated": True,
                "family": "gfx1151",
                "vram_gb": 96.0,
                "virtual_mem_gb": 15.8,
            }
        ]
    },
    "model_storage": {"free_bytes": 900e9},
    "recipes": LOOM_RUNS,
}
RADEON = {
    **STRIX_HALO,
    "devices": {
        "amd_gpu": [
            {"available": True, "family": "", "name": "AMD Radeon(TM) Graphics"},
            {
                "available": True,
                "family": "gfx120X",
                "name": "AMD Radeon AI PRO R9700",
                "vram_gb": 32.0,
            },
        ]
    },
}
UNNAMED_GPU = {
    **STRIX_HALO,
    "devices": {
        "amd_gpu": [
            {k: v for k, v in STRIX_HALO["devices"]["amd_gpu"][0].items()}
            | {"family": ""}
        ]
    },
}


@pytest.fixture(autouse=True)
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", path)
    return path


# ── what is sent ──────────────────────────────────────────────────────────


def _chat_body(model, **kwargs):
    responses.add(
        responses.POST,
        f"{URL}/chat/completions",
        json={"id": "0", "choices": [{"message": {"content": "hi"}}]},
    )
    provider = LemonadeProvider(model=model, base_url=URL)
    with patch.object(lc.LemonadeClient, "_ensure_model_loaded"):
        provider.chat([{"role": "user", "content": "hi"}], model=model, **kwargs)
    return json.loads(responses.calls[-1].request.body)


@responses.activate
@pytest.mark.parametrize("model", BUILDS)
def test_a_chat_is_sampled_and_thinks_as_the_model_card_says(model):
    body = _chat_body(model)
    sent = {k: body.get(k) for k in ("temperature", "top_p", "top_k")}
    assert sent == {"temperature": 1.0, "top_p": 0.95, "top_k": 20}
    assert body["chat_template_kwargs"]["enable_thinking"] is True


@responses.activate
@pytest.mark.parametrize("model", BUILDS)
def test_a_short_side_call_turns_thinking_off(model):
    body = _chat_body(model, **lc.no_thinking_kwargs(model))
    assert body["chat_template_kwargs"]["enable_thinking"] is False


@responses.activate
@pytest.mark.parametrize("model", BUILDS)
def test_a_thinking_level_can_be_saved_and_is_sent(model):
    save_thinking_level(model, "low")
    assert _chat_body(model)["reasoning_effort"] == "low"


@responses.activate
def test_the_larger_builds_are_left_alone():
    assert lc.find_model_requirement(Q6) is None
    assert lc.no_thinking_kwargs(Q6) == {}
    assert "chat_template_kwargs" not in _chat_body(Q6)


# ── the load ──────────────────────────────────────────────────────────────


@pytest.mark.real_free_memory
@pytest.mark.parametrize("model", BUILDS)
def test_a_load_with_too_little_free_memory_is_refused(monkeypatch, model):
    # Another program holds most of the GPU.
    gpu = GpuMemoryUse(
        vram_total_gb=96, vram_used_gb=80, gtt_total_gb=16, gtt_used_gb=0
    )
    monkeypatch.setattr(lc, "_CAPACITY_CACHE", {})
    monkeypatch.setattr(
        model_fit,
        "read_os_memory",
        lambda: OsMemory(
            ram_total_gb=32, ram_available_gb=16, swap_free_gb=0, gpus=(gpu,)
        ),
    )
    monkeypatch.setattr(
        lc.LemonadeClient, "get_system_info", lambda self, **_: STRIX_HALO
    )
    monkeypatch.setattr(
        lc.LemonadeClient, "health_check", lambda self, **_: {"all_models_loaded": []}
    )
    client = lc.LemonadeClient(base_url="http://127.0.0.1:13305/api/v1", verbose=False)
    with pytest.raises(lc.InsufficientMemoryError):
        client._check_free_memory(model, None)


@pytest.mark.parametrize("model, size, need", [(UD, 39.2, 68.3), (Q4_K_M, 38.2, 51.6)])
def test_each_build_is_charged_the_memory_it_was_measured_to_take(model, size, need):
    mr = lc.find_model_requirement(model)
    capacity = model_fit.capacity_from_system_info(STRIX_HALO)
    assert (mr.size_gb, mr.min_ctx_size, mr.recipe) == (size, 65536, "loom")
    charged = model_fit.required_memory_gb(size, lc.kv_cache_for(mr, capacity))
    assert charged == pytest.approx(need, abs=0.05)
    gauge = providers._memory_view(STRIX_HALO, model, None)
    assert gauge["model_gb"] == pytest.approx(need, abs=0.05)


def test_an_unmeasured_loom_build_keeps_the_estimate():
    assert model_fit.runtime_extra_gb("loom", 55.1) == pytest.approx(55.1 * 0.2)


def test_leaving_the_build_gives_back_only_what_it_surely_holds():
    # 52 GiB just after loading, so counting its peak would overfill the GPU.
    assert lc._footprint_gb(lc.find_model_requirement(UD), 65536) < 52


def _halo(ram, carve_out):
    """A Windows Strix Halo, whose GPU also reaches half the remaining RAM."""
    gpu = STRIX_HALO["devices"]["amd_gpu"][0]
    shared = (ram - carve_out) / 2
    return {
        **STRIX_HALO,
        "OS Version": "Windows 11 Pro",
        "Physical Memory": f"{ram} GB",
        "devices": {
            "amd_gpu": [{**gpu, "vram_gb": carve_out, "virtual_mem_gb": shared}]
        },
    }


@pytest.mark.parametrize(
    "ram, carve_out, fits, tight",
    [
        (128, 96, True, False),
        (128, 64, True, False),
        (128, 32, True, False),
        (128, 0.5, False, False),
        (96, 64, True, False),
        (96, 48, True, False),
        (96, 32, False, False),
        (64, 48, False, False),
    ],
)
def test_which_strix_halo_pcs_hold_it(ram, carve_out, fits, tight):
    info = _halo(ram, carve_out)
    capacity = model_fit.capacity_from_system_info(info)
    setup = memory_fit(UD, 39.2, capacity, "loom")
    assert (setup["fits"], setup["tight"]) == (fits, tight)
    row = {"id": UD, "recipe": "loom", "size_gb": 39.2, "downloaded": False}
    assert (local_models._fit(row, 39.2, capacity) == "") == fits
    if fits:
        assert local_models._tight(row, 39.2, capacity) == tight


# ── what is offered ───────────────────────────────────────────────────────


@pytest.fixture
def pc(monkeypatch):
    """A PC whose Lemonade lists both builds; returns a setter."""

    def set_pc(info, downloaded=()):
        entries = [
            {"id": i, "recipe": r, "size": s, "labels": ["chat", "vision"]}
            | {"downloaded": i in downloaded}
            for i, r, s in (
                (UD, "loom", 39.2),
                (Q4_K_M, "loom", 38.2),
                (Q6, "loom", 55.1),
                (GGUF, "llamacpp", 37.1),
                (lc.DEFAULT_MODEL_NAME, "llamacpp", 5.6),
            )
        ]

        class Fake:
            base_url = "http://192.0.2.1:13305/api/v1"

            def health_check(self, **_):
                return {"status": "ok", "version": "2026.51.5"}

            def check_model_available(self, model_id):
                return model_id in downloaded

            def get_system_info(self, **_):
                return info

            def list_models(self, show_all=False):
                return {"data": [dict(e) for e in entries]}

        fake = Fake()
        mode = {"mode": "gaia", "url": "http://127.0.0.1:9/api/v1"}
        monkeypatch.setattr(sp, "_lemonade", lambda: mode)
        monkeypatch.setattr(sp, "_client", lambda url: fake)
        monkeypatch.setattr(
            providers,
            "_lemonade",
            lambda method, path, *a, **kw: (
                200,
                fake.list_models() if path.startswith("models") else info,
            ),
        )
        monkeypatch.setattr(providers, "_read_hardware", lambda: info)

    return set_pc


def _loom_rows():
    """``(setup, Settings)``: each picker's Loom rows by model id."""
    setup = {e["id"]: e for e in sp.build_plan()["catalog"]}
    settings = {m["id"]: m for m in providers._list_models("local")}
    return [
        {i: r for i, r in rows.items() if "Loom" in i} for rows in (setup, settings)
    ]


@pytest.mark.parametrize(
    "info, downloaded, saved, want",
    [
        (STRIX_HALO, (), {}, {UD}),
        (UNNAMED_GPU, (), {}, {UD}),
        (RADEON, (), {}, {Q4_K_M}),
        (STRIX_HALO, (Q4_K_M,), {}, {UD, Q4_K_M}),
        (STRIX_HALO, (Q4_K_M,), {"default_model": Q4_K_M}, {UD, Q4_K_M}),
        (STRIX_HALO, (), {"last_model": Q4_K_M}, {UD, Q4_K_M}),
    ],
    ids=["halo", "gpu-unnamed", "radeon", "kept", "kept-default", "chosen-last"],
)
def test_each_pc_is_offered_the_build_its_gpu_runs(
    pc, config_file, info, downloaded, saved, want
):
    config_file.write_text(json.dumps(saved))
    pc(info, downloaded)
    for rows in _loom_rows():
        assert set(rows) == want
        for row in rows.values():
            assert row["experimental"] is True
            assert row["backend_untested"] is False


def test_the_older_build_stays_gaias_own_and_is_named_apart(pc):
    pc(STRIX_HALO, (Q4_K_M,))
    setup, _ = _loom_rows()
    assert setup[Q4_K_M]["gaia_model"] and setup[Q4_K_M]["chat_choice"]
    assert friendly_name(UD) == setup[UD]["name"] == "Qwen4 35B A3B on Loom"
    assert setup[Q4_K_M]["name"] == "Qwen4 35B A3B on Loom (Q4_K_M)"


@pytest.mark.parametrize("info, build", [(STRIX_HALO, UD), (RADEON, Q4_K_M)])
def test_setup_lists_that_build_and_never_picks_it(pc, info, build):
    pc(info)
    client = sp._client("")
    capacity = model_fit.capacity_from_system_info(info)
    options = [o["id"] for o in sp._options(client, capacity)]
    assert [o for o in options if "Loom" in o] == [build]
    picked, skipped, _ = lc.recommend_default_chat_model(client)
    assert picked not in BUILDS
    assert (build, lc.EXPERIMENTAL_PASSED_OVER) in skipped


def test_a_saved_older_build_is_never_migrated(pc, config_file):
    from gaia.installer.init_command import resolve_init_chat_model

    config_file.write_text(json.dumps({"default_model": Q4_K_M}))
    pc(STRIX_HALO, (Q4_K_M,))
    choice = resolve_init_chat_model(
        sp._client(""), reset_corrupt=False, enforce_fit=False
    )
    assert (choice.model_id, choice.user_set) == (Q4_K_M, True)
    assert json.loads(config_file.read_text()) == {"default_model": Q4_K_M}
