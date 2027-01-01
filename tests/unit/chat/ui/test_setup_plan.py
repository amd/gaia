# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The first-run plan: which Lemonade, which chat model, and how much to download.

Lemonade is faked; the plan's decisions come from ``gaia init``'s own functions,
which these tests drive with a fake client rather than re-deriving.
"""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import gaia.config
from gaia.llm.gpu_memory import GB_PER_GIB
from gaia.llm.lemonade_client import (
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_MODEL_NAME,
    LARGE_DEFAULT_MODEL_NAME,
    NPU_LARGE_MODEL_NAME,
    SMALL_DEFAULT_MODEL_NAME,
    TINY_DEFAULT_MODEL_NAME,
    LemonadeClient,
    LemonadeClientError,
)
from gaia.llm.model_fit import DISK_RESERVE_GB, MachineCapacity
from gaia.ui import setup_plan as sp
from gaia.ui.database import ChatDatabase
from gaia.ui.routers import setup as setup_router

_REAL_LEMONADE = sp._lemonade

UI = {"X-Gaia-UI": "1"}
BIG_GPU = MachineCapacity(memory_gb=96, memory_source="AMD iGPU", disk_free_gb=500)
SMALL_GPU = MachineCapacity(memory_gb=12, memory_source="AMD iGPU", disk_free_gb=500)
# A 16 GB laptop with a 4 GB carve-out: 10 GB for models, 16 GB of RAM in all.
LAPTOP_16 = MachineCapacity(memory_gb=10, memory_source="AMD iGPU", disk_free_gb=500)


@pytest.fixture(autouse=True)
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr(gaia.config, "GAIA_CONFIG_FILE", path)
    monkeypatch.setattr(
        sp,
        "_lemonade",
        # A closed port, so a probe that escapes a fake can't reach a real server.
        lambda: {"mode": "gaia", "url": "http://127.0.0.1:9/api/v1"},
    )
    return path


class _FakeLemonade:
    """A running Lemonade on a PC with *capacity*; *downloaded* models are on disk."""

    def __init__(
        self, capacity, downloaded=(), version="2026.50.3", ram_gb=None, carve_out=None
    ):
        self.capacity = capacity
        self.downloaded = set(downloaded)
        self.version = version
        self.ram_gb = ram_gb if ram_gb is not None else capacity.memory_gb + 64
        # An iGPU's split: its carve-out plus the shared RAM that makes the pool.
        self.carve_out = carve_out

    def health_check(self):
        return {"status": "ok", "version": self.version}

    def check_model_available(self, model_id):
        return model_id in self.downloaded

    def get_system_info(self, timeout=None):
        return {
            "Physical Memory": f"{self.ram_gb:.2f} GB",
            "OS Version": "Windows 11 Pro",
            "devices": {
                (
                    "amd_dgpu"
                    if self.capacity.memory_source == "AMD GPU"
                    else "amd_igpu"
                ): (
                    {"available": True, "vram_gb": self.capacity.memory_gb}
                    if self.carve_out is None
                    else {
                        "available": True,
                        "vram_gb": self.carve_out,
                        "virtual_mem_gb": self.capacity.memory_gb - self.carve_out,
                    }
                ),
                "amd_npu": {"available": True},
            },
            "model_storage": {"free_bytes": self.capacity.disk_free_gb * 1e9},
        }

    def list_models(self, show_all=False):
        return {
            "data": [
                {"id": m, "downloaded": m in self.downloaded, "size": size}
                for m, size in (
                    (LARGE_DEFAULT_MODEL_NAME, 23.3),
                    (DEFAULT_MODEL_NAME, 5.6),
                    (SMALL_DEFAULT_MODEL_NAME, 3.58),
                    (TINY_DEFAULT_MODEL_NAME, 2.01),
                    (DEFAULT_EMBEDDING_MODEL.removeprefix("user."), 0.3),
                )
            ]
        }


@pytest.fixture
def running(monkeypatch):
    """Point the plan at a fake running server on *capacity*."""

    def use(capacity, downloaded=(), version="2026.50.3", ram_gb=None, carve_out=None):
        fake = _FakeLemonade(capacity, downloaded, version, ram_gb, carve_out)
        monkeypatch.setattr(sp, "_client", lambda url: fake)
        return fake

    return use


@pytest.fixture
def no_server(monkeypatch):
    """A PC with no model server yet: nothing answers, nothing real is probed."""

    def unreachable(self, timeout=None):
        raise LemonadeClientError("Connection refused")

    monkeypatch.setattr(sp, "_client", lambda url: None)
    monkeypatch.setattr(LemonadeClient, "get_system_info", unreachable)


def _plan_ids(plan):
    return [m["id"] for m in plan["models"]]


@pytest.mark.parametrize("warm_cache", [False, True])
def test_runtime_cloud_chat_is_not_planned_as_a_local_download(monkeypatch, warm_cache):
    from gaia.installer import model_choice
    from gaia.llm.lemonade_client import record_cloud_models

    catalog = {"data": [{"id": "opencode.big-model", "recipe": "cloud"}]}
    reads = []

    def list_models(self):
        reads.append(True)
        record_cloud_models(catalog)
        return catalog

    monkeypatch.setattr(LemonadeClient, "list_models", list_models)
    monkeypatch.setattr(sp, "_lemonade", lambda: {"mode": "gaia", "url": None})
    monkeypatch.setattr(
        "gaia.llm.lemonade_client.resolve_chat_model", lambda: "opencode.big-model"
    )
    record_cloud_models(catalog if warm_cache else {"data": []})
    try:
        assert sp._job_model(model_choice.ROLE_CHAT) is None
        assert sp.model_need(model_choice.ROLE_CHAT)["needed"] is False
        assert len(reads) == (0 if warm_cache else 1)
    finally:
        record_cloud_models({"data": []})


def test_registered_dotted_local_chat_model_does_not_need_catalog(
    no_server, monkeypatch
):
    from types import SimpleNamespace

    from gaia.installer import model_choice
    from gaia.llm import lemonade_client as lc

    monkeypatch.setattr(
        lc,
        "resolve_chat_model",
        lambda: "user.Llama-3.2-3B-GGUF",
    )
    monkeypatch.setattr(
        lc,
        "find_model_requirement",
        lambda model: (
            SimpleNamespace(feature_tier="full")
            if model == "user.Llama-3.2-3B-GGUF"
            else None
        ),
    )
    monkeypatch.setattr(
        lc.LemonadeClient,
        "list_models",
        lambda self, **kwargs: pytest.fail("catalog should not be queried"),
    )

    assert sp._job_model(model_choice.ROLE_CHAT) == "user.Llama-3.2-3B-GGUF"
    assert sp.model_need(model_choice.ROLE_CHAT)["needed"] is False


def test_unclassifiable_chat_model_is_a_plan_error_not_a_crash(no_server, monkeypatch):
    from gaia.installer import model_choice
    from gaia.llm import lemonade_client as lc

    monkeypatch.setattr(lc, "resolve_chat_model", lambda: "opencode.big-model")

    def unavailable(self, **_kwargs):
        raise lc.LemonadeClientError("catalog unavailable")

    monkeypatch.setattr(lc.LemonadeClient, "list_models", unavailable)
    lc.record_cloud_models({"data": []})
    with pytest.raises(sp.SetupPlanError, match="opencode.big-model"):
        sp.model_need(model_choice.ROLE_CHAT)


def test_cold_pc_names_the_starting_model_and_says_the_pick_comes_later(no_server):
    plan = sp.build_plan()
    assert plan["lemonade"]["reachable"] is False
    assert plan["chat_model"]["id"] == DEFAULT_MODEL_NAME
    assert plan["decided_after_server"] is True
    assert plan["chat_model"]["downloaded"] is None
    assert DEFAULT_EMBEDDING_MODEL in _plan_ids(plan)
    assert plan["download_gb"] and plan["download_gb"] > 5


def test_cold_pc_with_a_cloud_default_still_names_a_local_model(no_server, config_file):
    """A cloud default_model has nothing to download; setup's local model follows the PC."""
    config_file.write_text(json.dumps({"default_model": "fireworks.glm-5p3-flash"}))
    plan = sp.build_plan()
    assert plan["chat_model"]["id"] == DEFAULT_MODEL_NAME
    assert plan["chat_model"]["user_set"] is False


def test_cold_pc_after_picking_a_local_model_still_builds_a_plan(
    no_server, config_file
):
    """With no server, nobody can say the last local model is downloaded."""
    config_file.write_text(
        json.dumps({"last_provider": "local", "last_model": "gemma4-it-e4b-FLM"})
    )
    plan = sp.build_plan()
    assert plan["chat_model"]["id"] == DEFAULT_MODEL_NAME
    assert plan["decided_after_server"] is True


def test_cold_pc_with_a_local_default_names_it_and_skips_the_hardware_pick(
    no_server, config_file
):
    config_file.write_text(json.dumps({"default_model": LARGE_DEFAULT_MODEL_NAME}))
    plan = sp.build_plan()
    assert plan["chat_model"]["id"] == LARGE_DEFAULT_MODEL_NAME
    assert plan["decided_after_server"] is False
    # The user's own model replaces Gemma, exactly as gaia init does.
    assert DEFAULT_MODEL_NAME not in _plan_ids(plan)


def test_use_mine_on_a_big_pc_names_the_large_model_and_its_real_size(running):
    running(BIG_GPU)
    plan = sp.build_plan()
    chat = plan["chat_model"]
    assert chat == {
        "id": LARGE_DEFAULT_MODEL_NAME,
        "user_set": False,
        "size_gb": 23.3,
        "downloaded": False,
    }
    assert plan["decided_after_server"] is False
    assert plan["recommended_model"] == LARGE_DEFAULT_MODEL_NAME
    # The hardware's pick keeps Gemma beside it for images: what gaia init pulls.
    assert set(_plan_ids(plan)) >= {LARGE_DEFAULT_MODEL_NAME, DEFAULT_MODEL_NAME}
    assert plan["download_gb"] == pytest.approx(23.3 + 5.6 + 0.3)
    assert plan["memory_gb"] == round(96 * GB_PER_GIB)


def test_an_older_lemonade_on_a_big_pc_plans_gemma(running):
    running(BIG_GPU, version="2026.44.1")
    plan = sp.build_plan()
    assert plan["chat_model"]["id"] == DEFAULT_MODEL_NAME
    assert LARGE_DEFAULT_MODEL_NAME not in _plan_ids(plan)


def test_chat_on_a_cloud_model_plans_no_local_chat_download(running, config_file):
    """Settings must not arm a 23 GB download nobody chose while chat runs in the cloud."""
    running(BIG_GPU)
    config_file.write_text(
        json.dumps(
            {"last_provider": "fireworks", "last_model": "fireworks.deepseek-v3p2"}
        )
    )
    plan = sp.build_plan()
    assert _plan_ids(plan) == [DEFAULT_EMBEDDING_MODEL]
    assert [e["id"] for e in plan["catalog"] if e["selected"]] == [
        DEFAULT_EMBEDDING_MODEL
    ]
    # Setup's own run says what it downloads; choosing local there still plans it.
    assert LARGE_DEFAULT_MODEL_NAME in _plan_ids(sp.build_plan(skip_chat_model=False))


def test_an_already_downloaded_model_costs_nothing(running):
    running(BIG_GPU, downloaded={LARGE_DEFAULT_MODEL_NAME, DEFAULT_MODEL_NAME})
    plan = sp.build_plan()
    assert plan["chat_model"]["downloaded"] is True
    assert plan["download_gb"] == pytest.approx(0.3)


def test_options_say_which_models_fit(running):
    running(SMALL_GPU)
    options = {o["id"]: o for o in sp.build_plan()["options"]}
    assert options[LARGE_DEFAULT_MODEL_NAME]["fits"] is False
    assert "memory" in options[LARGE_DEFAULT_MODEL_NAME]["reason"]
    assert options[DEFAULT_MODEL_NAME]["fits"] is True


def test_options_show_the_size_settings_shows(running, monkeypatch):
    """A server that lists GiB (5.56, 34.59) still reads 5.97 and 37.1 GB here."""
    fake = running(BIG_GPU)
    gib = {LARGE_DEFAULT_MODEL_NAME: 34.59, DEFAULT_MODEL_NAME: 5.56}
    listed = fake.list_models
    monkeypatch.setattr(
        fake,
        "list_models",
        lambda show_all=False: {
            "data": [
                {**e, "size": gib.get(e["id"], e["size"])} for e in listed()["data"]
            ]
        },
    )
    options = {o["id"]: o for o in sp.build_plan()["options"]}
    assert options[DEFAULT_MODEL_NAME]["size_gb"] == 5.97
    assert options[LARGE_DEFAULT_MODEL_NAME]["size_gb"] == 37.1


def test_picking_the_smaller_model_saves_it_and_drops_the_large_download(
    running, config_file
):
    running(BIG_GPU)
    sp.choose_chat_model(DEFAULT_MODEL_NAME)
    assert json.loads(config_file.read_text())["default_model"] == DEFAULT_MODEL_NAME
    plan = sp.build_plan()
    assert plan["chat_model"]["id"] == DEFAULT_MODEL_NAME
    assert plan["chat_model"]["user_set"] is True
    assert LARGE_DEFAULT_MODEL_NAME not in _plan_ids(plan)


def test_a_16gb_laptop_gets_the_2b_and_keeps_10gb_for_other_apps(running):
    running(LAPTOP_16, ram_gb=16, carve_out=4)
    plan = sp.build_plan()
    by_id = {e["id"]: e for e in plan["catalog"]}
    # Apps never get the GPU's 4 GB carve-out, which here outweighs the model.
    held = max(by_id[TINY_DEFAULT_MODEL_NAME]["need_gb"], 4 * GB_PER_GIB)
    left = 16 * GB_PER_GIB - held
    assert plan["left_for_apps_gb"] == round(left, 1)
    assert plan["left_for_apps_gb"] > 10 * GB_PER_GIB
    assert plan["recommended_model"] == TINY_DEFAULT_MODEL_NAME
    assert plan["chat_model"]["id"] == TINY_DEFAULT_MODEL_NAME
    # It reads images itself, so the download is the model and the embedder.
    assert set(_plan_ids(plan)) == {TINY_DEFAULT_MODEL_NAME, DEFAULT_EMBEDDING_MODEL}
    assert plan["download_gb"] == round(2.01 + 0.3, 1)
    by_id = {e["id"]: e for e in plan["catalog"]}
    # Gemma and the 4B would load, but leave other apps too little: tight.
    for model_id in (DEFAULT_MODEL_NAME, SMALL_DEFAULT_MODEL_NAME):
        assert by_id[model_id]["fits"] is True and by_id[model_id]["tight"] is True
    assert by_id[TINY_DEFAULT_MODEL_NAME]["tight"] is False


@pytest.mark.parametrize(
    "ram, budget, pick, tight",
    [
        (8, 0, TINY_DEFAULT_MODEL_NAME, True),
        (12, 2, TINY_DEFAULT_MODEL_NAME, True),
        (16, 6, TINY_DEFAULT_MODEL_NAME, False),
        (24, 13, DEFAULT_MODEL_NAME, False),
    ],
)
def test_small_pc_plan_uses_the_budget_after_other_apps(
    client, running, config_file, ram, budget, pick, tight
):
    pool = 2 + (ram - 2) / 2
    running(MachineCapacity(pool, "AMD iGPU", 500), ram_gb=ram, carve_out=2)
    response = client.get("/api/setup/plan", headers=UI)
    assert response.status_code == 200
    plan = response.json()
    assert plan["chat_model"]["id"] == plan["recommended_model"] == pick
    assert plan["capacity_gb"] == round(budget * GB_PER_GIB, 1)
    entry = next(e for e in plan["catalog"] if e["id"] == pick)
    assert entry["fits"] is True and entry["tight"] is tight
    option = next(e for e in plan["options"] if e["id"] == pick)
    assert option["fits"] is not tight
    if tight:
        assert "kept for other apps" in option["reason"]
        body = {"model_id": pick}
        ask = client.post("/api/setup/chat-model", json=body, headers=UI)
        assert ask.status_code == 409
        assert "other apps" in ask.json()["detail"]["message"]
        assert ask.json()["detail"]["capacity_gb"] == plan["capacity_gb"]
        assert not config_file.exists()
        body["acknowledge_no_fit"] = True
        assert (
            client.post("/api/setup/chat-model", json=body, headers=UI).status_code
            == 200
        )
        assert json.loads(config_file.read_text())["default_model"] == pick
        cloud = client.get("/api/setup/plan?skip_chat_model=true", headers=UI)
        assert cloud.status_code == 200
        assert pick not in _plan_ids(cloud.json())


def test_full_server_counts_the_warm_2b_and_only_a_resident_embedder(
    running, config_file
):
    running(MachineCapacity(9, "AMD iGPU", 500), ram_gb=16, carve_out=2)

    def floor(mode, skipped=(), **parts):
        config_file.write_text(
            json.dumps(
                {
                    "harness_mode": mode,
                    "harness_parts": parts,
                    "skipped_models": skipped,
                }
            )
        )
        return _entry(sp.build_plan(), TINY_DEFAULT_MODEL_NAME)

    # The 64K, three-slot vision server peaked at 5,674 MiB, including its KV.
    full = floor("full")
    assert full["need_gb"] == round((5674 + 795) / 1024 * GB_PER_GIB, 1)
    assert full["fits"] and full["tight"]
    option = next(
        o for o in sp.build_plan()["options"] if o["id"] == TINY_DEFAULT_MODEL_NAME
    )
    assert option["fits"] is False
    assert "needs ~6.3 GB" in option["reason"]
    no_search = floor("full", document_search=False)
    assert no_search["need_gb"] == round(5674 / 1024 * GB_PER_GIB, 1)
    assert not no_search["tight"]
    skipped = floor("full", skipped=[DEFAULT_EMBEDDING_MODEL])
    assert skipped["need_gb"] == no_search["need_gb"]
    light = floor("light")
    assert not light["tight"]
    assert light["need_gb"] < no_search["need_gb"]
    balanced = floor("balanced")
    assert balanced["need_gb"] < full["need_gb"]
    assert floor("full", full_model_server=False)["need_gb"] == balanced["need_gb"]
    assert floor("full", image_reading=False)["need_gb"] < full["need_gb"]


@pytest.mark.parametrize("installed", [False, True])
def test_search_download_preview_respects_installed_embedder_and_never_saves(
    client, running, config_file, installed
):
    running(
        MachineCapacity(9, "AMD iGPU", 500),
        ram_gb=16,
        carve_out=2,
        downloaded=[DEFAULT_EMBEDDING_MODEL] if installed else [],
    )
    saved = json.dumps(
        {"harness_mode": "full", "skipped_models": [DEFAULT_EMBEDDING_MODEL]}
    )
    config_file.write_text(saved)

    def check(query, selected):
        response = client.get("/api/setup/plan" + query, headers=UI)
        assert response.status_code == 200
        plan = response.json()
        assert _entry(plan, DEFAULT_EMBEDDING_MODEL)["selected"] is selected
        tiny = _entry(plan, TINY_DEFAULT_MODEL_NAME)
        option = next(o for o in plan["options"] if o["id"] == tiny["id"])
        search = selected or installed
        assert tiny["need_gb"] == round(
            (5674 + (795 if search else 0)) / 1024 * GB_PER_GIB, 1
        )
        assert tiny["tight"] is search
        assert option["fits"] is not search

    check("", False)
    check("?skip_chat_model=false&skip_embedding_model=false", True)
    check("?skip_embedding_model=true", False)
    assert config_file.read_text() == saved
    if installed:
        ask = client.post(
            "/api/setup/chat-model",
            json={"model_id": TINY_DEFAULT_MODEL_NAME},
            headers=UI,
        )
        assert ask.status_code == 409
        assert "other apps" in ask.json()["detail"]["message"]
        assert config_file.read_text() == saved


def test_full_2b_peak_includes_reported_weights_and_never_caps_a_larger_load(
    config_file,
):
    from gaia.installer.model_choice import memory_fit

    config_file.write_text(json.dumps({"harness_mode": "full"}))
    cap = MachineCapacity(9, "AMD iGPU", 500, installed_ram_gb=16)
    small = memory_fit(TINY_DEFAULT_MODEL_NAME, 1.9, cap)
    assert small["need_gb"] == round((5674 + 795) / 1024 * GB_PER_GIB, 1)
    large = memory_fit(TINY_DEFAULT_MODEL_NAME, 4.5, cap)
    assert large["need_gb"] > small["need_gb"]
    card = MachineCapacity(9, "AMD GPU", 500, installed_ram_gb=16)
    assert memory_fit(TINY_DEFAULT_MODEL_NAME, 1.9, card)["need_gb"] < small["need_gb"]


def test_left_for_apps_never_counts_the_gpu_carve_out(running):
    """A 128 GB Strix Halo with 96 GB reserved for its GPU: apps get the other
    32 GB, not 128 GB less the model."""
    halo = MachineCapacity(memory_gb=111.8, memory_source="AMD iGPU", disk_free_gb=900)
    fake = running(halo, ram_gb=128)
    real = fake.get_system_info

    def with_carve_out(timeout=None):
        info = real(timeout)
        info["devices"] = {
            "amd_gpu": [
                {
                    "available": True,
                    "integrated": True,
                    "vram_gb": 96.0,
                    "virtual_mem_gb": 15.8,
                }
            ]
        }
        return info

    fake.get_system_info = with_carve_out
    plan = sp.build_plan()
    assert plan["recommended_model"] == LARGE_DEFAULT_MODEL_NAME
    assert plan["left_for_apps_gb"] == round((128 - 96) * GB_PER_GIB, 1)


def test_a_32gb_pc_gets_gemma_with_room_to_spare(running):
    running(SMALL_GPU, ram_gb=32)
    plan = sp.build_plan()
    assert plan["recommended_model"] == DEFAULT_MODEL_NAME
    gemma = next(e for e in plan["catalog"] if e["id"] == DEFAULT_MODEL_NAME)
    assert gemma["fits"] is True and gemma["tight"] is False


def test_a_discrete_gpu_keeps_nothing_back(running):
    """The model sits in the card's own memory, so no RAM is held back."""
    dgpu = MachineCapacity(memory_gb=8, memory_source="AMD GPU", disk_free_gb=500)
    running(dgpu, ram_gb=32)
    plan = sp.build_plan()
    assert plan["left_for_apps_gb"] is None


def test_choosing_gemma_on_a_16gb_laptop_asks_then_saves_it(running, config_file):
    running(LAPTOP_16, ram_gb=16, carve_out=4)
    with pytest.raises(sp.NeedsAcknowledgement) as asked:
        sp.choose_chat_model(DEFAULT_MODEL_NAME)
    message = asked.value.detail["message"]
    assert "would leave your other apps little memory" in message
    assert "may not run" not in message
    sp.choose_chat_model(DEFAULT_MODEL_NAME, acknowledge_no_fit=True)
    assert json.loads(config_file.read_text())["default_model"] == DEFAULT_MODEL_NAME
    plan = sp.build_plan()
    assert plan["chat_model"] == {
        "id": DEFAULT_MODEL_NAME,
        "user_set": True,
        "size_gb": 5.6,
        "downloaded": False,
    }
    assert TINY_DEFAULT_MODEL_NAME not in _plan_ids(plan)
    # Choosing the small model again saves it rather than handing it back:
    # with no default_model, every agent would fall back to the Gemma this PC
    # never downloaded.
    sp.choose_chat_model(TINY_DEFAULT_MODEL_NAME)
    saved = json.loads(config_file.read_text())["default_model"]
    assert saved == TINY_DEFAULT_MODEL_NAME
    from gaia.llm.lemonade_client import resolve_default_chat_model

    assert resolve_default_chat_model() == TINY_DEFAULT_MODEL_NAME


def test_picking_the_recommendation_again_hands_the_choice_back_to_setup(
    running, config_file
):
    running(BIG_GPU)
    sp.choose_chat_model(DEFAULT_MODEL_NAME)
    sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME)
    assert json.loads(config_file.read_text())["default_model"] is None
    assert sp.build_plan()["chat_model"]["user_set"] is False


def test_a_model_that_does_not_fit_asks_before_it_is_saved(running, config_file):
    running(SMALL_GPU)
    with pytest.raises(sp.NeedsAcknowledgement, match="may not run") as ask:
        sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME)
    assert ask.value.detail["acknowledge"] == "acknowledge_no_fit"
    assert not config_file.exists()
    sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME, acknowledge_no_fit=True)
    assert (
        json.loads(config_file.read_text())["default_model"] == LARGE_DEFAULT_MODEL_NAME
    )


@pytest.fixture
def free_gb(monkeypatch):
    """Set the memory free now on the fake server's PC, with *loaded* resident."""
    from gaia.llm import lemonade_client
    from gaia.llm.model_fit import FreeMemory

    def use(fake, gb, loaded=None):
        fake.base_url = "http://127.0.0.1:9/api/v1"
        monkeypatch.setattr(
            lemonade_client,
            "_free_memory_snapshot",
            lambda url: (FreeMemory(gb, gb), dict(loaded or {})),
        )

    return use


def test_a_busy_big_pc_shows_why_the_large_model_does_not_fit_now(running, free_gb):
    free_gb(running(BIG_GPU), 10)
    plan = sp.build_plan()
    assert plan["recommended_model"] == DEFAULT_MODEL_NAME
    large = next(o for o in plan["options"] if o["id"] == LARGE_DEFAULT_MODEL_NAME)
    assert large["fits"] is False and "free memory" in large["reason"]
    with pytest.raises(sp.NeedsAcknowledgement, match="free memory"):
        sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME)


def test_picking_the_large_model_on_a_busy_pc_is_kept_for_setup(
    running, free_gb, config_file
):
    """It matches the memory recommendation, but setup would pick by free memory."""
    from gaia.installer.init_command import resolve_init_chat_model

    fake = running(BIG_GPU)
    free_gb(fake, 10)
    sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME, acknowledge_no_fit=True)
    assert (
        json.loads(config_file.read_text())["default_model"] == LARGE_DEFAULT_MODEL_NAME
    )
    choice = resolve_init_chat_model(fake, reset_corrupt=False, enforce_fit=False)
    assert choice.model_id == LARGE_DEFAULT_MODEL_NAME
    assert choice.user_set is True


def test_picking_gemma_on_a_busy_pc_survives_a_later_idle_run(
    running, free_gb, config_file
):
    fake = running(BIG_GPU)
    free_gb(fake, 10)
    sp.choose_chat_model(DEFAULT_MODEL_NAME)
    free_gb(fake, 80)
    assert json.loads(config_file.read_text())["default_model"] == DEFAULT_MODEL_NAME
    plan = sp.build_plan()
    assert plan["recommended_model"] == LARGE_DEFAULT_MODEL_NAME
    assert plan["chat_model"]["id"] == DEFAULT_MODEL_NAME
    assert plan["chat_model"]["user_set"] is True


def test_a_loaded_model_is_named_as_what_may_hold_the_memory(running, free_gb):
    free_gb(running(BIG_GPU), 10, loaded={DEFAULT_MODEL_NAME: 65536})
    large = next(
        o for o in sp.build_plan()["options"] if o["id"] == LARGE_DEFAULT_MODEL_NAME
    )
    assert f"{DEFAULT_MODEL_NAME} loaded" in large["reason"]


def test_only_setups_own_models_can_be_picked(running):
    running(BIG_GPU)
    with pytest.raises(sp.SetupPlanError, match="Settings"):
        sp.choose_chat_model("some-other-model")


def test_picking_before_the_server_runs_says_to_start_setup(no_server):
    with pytest.raises(sp.SetupPlanError, match="Start setup"):
        sp.choose_chat_model(DEFAULT_MODEL_NAME)


# ── which server the plan asks ─────────────────────────────────────────────


@pytest.fixture
def lemonade_target(monkeypatch):
    """GAIA set to *mode*; GAIA's own runs at *embedded* (None: not running)."""
    from gaia.llm import lemonade_choice, lemonade_client

    def use(mode, base_url=None, embedded=None):
        monkeypatch.setattr(sp, "_lemonade", _REAL_LEMONADE)
        monkeypatch.setattr(
            lemonade_choice,
            "describe",
            lambda: {"mode": mode, "base_url": base_url},
        )
        monkeypatch.setattr(
            lemonade_client, "running_embedded_lemonade_url", lambda: embedded
        )

    return use


@pytest.mark.parametrize(
    "url, remote",
    [
        ("http://192.168.1.50:13305", True),
        ("http://gpu-box.lan:13305", True),
        ("http://127.0.0.1:13305", False),
        ("http://localhost:13305", False),
    ],
)
def test_the_plan_says_when_the_users_server_is_on_another_pc(
    lemonade_target, url, remote
):
    """Setup's "this PC" lines are wrong for a server on another PC (#10107)."""
    from gaia.llm import lemonade_choice

    lemonade_target(lemonade_choice.MODE_EXTERNAL, base_url=url)
    assert sp._lemonade()["remote"] is remote


def test_gaias_own_not_running_never_asks_the_default_port(
    lemonade_target, monkeypatch
):
    """Another Lemonade on :13305 has its own downloads; GAIA's own has none yet."""
    lemonade_target("gaia")
    monkeypatch.setattr(
        LemonadeClient,
        "health_check",
        lambda self: pytest.fail(f"asked {self.base_url}, not GAIA's own server"),
    )
    plan = sp.build_plan()
    assert plan["lemonade"] == {
        "mode": "gaia",
        "url": None,
        "reachable": False,
        "remote": False,
        "models_folder": None,
        "models_folder_missing": False,
    }
    assert plan["chat_model"]["downloaded"] is None
    assert plan["decided_after_server"] is True
    assert plan["download_gb"] and plan["download_gb"] > 5


def test_gaias_own_running_is_the_server_asked(lemonade_target, monkeypatch):
    lemonade_target("gaia", embedded="http://127.0.0.1:51234/api/v1")
    fake = _FakeLemonade(BIG_GPU, downloaded={LARGE_DEFAULT_MODEL_NAME})
    asked = []
    monkeypatch.setattr(sp, "_client", lambda url: asked.append(url) or fake)
    plan = sp.build_plan()
    assert asked == ["http://127.0.0.1:51234/api/v1"]
    assert plan["chat_model"]["downloaded"] is True


def test_use_mine_asks_the_users_server(lemonade_target, monkeypatch):
    lemonade_target("external", base_url="http://localhost:13305/api/v1")
    fake = _FakeLemonade(BIG_GPU, downloaded={LARGE_DEFAULT_MODEL_NAME})
    asked = []
    monkeypatch.setattr(sp, "_client", lambda url: asked.append(url) or fake)
    plan = sp.build_plan()
    assert asked == ["http://localhost:13305/api/v1"]
    assert plan["lemonade"]["url"] == "http://localhost:13305/api/v1"
    assert plan["chat_model"]["downloaded"] is True


def test_switching_to_gaias_own_changes_the_plan(lemonade_target, monkeypatch):
    """The plan the setup screen re-reads after "Use GAIA's own" must differ."""
    fake = _FakeLemonade(BIG_GPU, downloaded={LARGE_DEFAULT_MODEL_NAME})
    monkeypatch.setattr(sp, "_client", lambda url: fake if url else None)
    lemonade_target("external", base_url="http://localhost:13305/api/v1")
    mine = sp.build_plan()
    lemonade_target("gaia")
    own = sp.build_plan()
    assert mine["chat_model"]["downloaded"] is True
    assert own["chat_model"]["downloaded"] is None
    assert own["download_gb"] > mine["download_gb"]


def test_picking_a_model_before_gaias_own_runs_says_to_start_setup(lemonade_target):
    lemonade_target("gaia")
    with pytest.raises(sp.SetupPlanError, match="Start setup"):
        sp.choose_chat_model(DEFAULT_MODEL_NAME)


# ── endpoints ──────────────────────────────────────────────────────────────


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(setup_router.router)
    app.state.db = ChatDatabase(":memory:")
    # The test client is no real address; requests here stand for this PC's.
    app.dependency_overrides[setup_router.require_local_pc] = lambda: None
    return TestClient(app)


def test_plan_endpoint(client, running):
    running(BIG_GPU)
    r = client.get("/api/setup/plan", headers=UI)
    assert r.status_code == 200
    assert r.json()["chat_model"]["id"] == LARGE_DEFAULT_MODEL_NAME


def test_plan_endpoint_ticks_nothing_new_while_chat_runs_in_the_cloud(
    client, running, config_file
):
    running(BIG_GPU)
    config_file.write_text(json.dumps({"last_model": "fireworks.deepseek-v3p2"}))
    r = client.get("/api/setup/plan", headers=UI)
    assert r.status_code == 200
    assert _plan_ids(r.json()) == [DEFAULT_EMBEDDING_MODEL]


_CLOUD = {"last_provider": "fireworks", "last_model": "fireworks.deepseek-v3p2"}


def test_setup_screen_still_sees_what_a_local_setup_downloads(
    client, running, config_file
):
    """Run setup again from a cloud model and choose this PC: the plan shows the
    chat model the run will pull, not the cloud-mode plan."""
    running(BIG_GPU)
    config_file.write_text(json.dumps(_CLOUD))
    r = client.get("/api/setup/plan?skip_chat_model=false", headers=UI)
    assert r.status_code == 200
    planned = _plan_ids(r.json())
    assert LARGE_DEFAULT_MODEL_NAME in planned and DEFAULT_MODEL_NAME in planned
    # It matches what /api/setup/run downloads for the same choice.
    assert planned == _plan_ids(sp.build_plan(skip_chat_model=False))
    # An explicit true matches the cloud run, whatever chat ran on before.
    config_file.write_text(json.dumps({"last_model": DEFAULT_MODEL_NAME}))
    r = client.get("/api/setup/plan?skip_chat_model=true", headers=UI)
    assert _plan_ids(r.json()) == [DEFAULT_EMBEDDING_MODEL]


def test_switching_chat_back_to_a_local_model_plans_it_again(running, config_file):
    running(BIG_GPU)
    config_file.write_text(json.dumps(_CLOUD))
    assert LARGE_DEFAULT_MODEL_NAME not in _plan_ids(sp.build_plan())
    config_file.write_text(
        json.dumps({"last_provider": "lemonade", "last_model": DEFAULT_MODEL_NAME})
    )
    plan = sp.build_plan()
    assert LARGE_DEFAULT_MODEL_NAME in _plan_ids(plan)
    assert LARGE_DEFAULT_MODEL_NAME in [
        e["id"] for e in plan["catalog"] if e["selected"]
    ]


def test_a_local_chat_model_plans_exactly_what_it_did_before(running, config_file):
    running(BIG_GPU)
    config_file.write_text(json.dumps({"last_model": DEFAULT_MODEL_NAME}))
    assert sp.build_plan() == sp.build_plan(skip_chat_model=False)


def test_a_claude_chat_model_also_plans_no_local_chat_download(running, config_file):
    running(BIG_GPU)
    config_file.write_text(json.dumps({"last_model": "claude-sonnet-5"}))
    assert _plan_ids(sp.build_plan()) == [DEFAULT_EMBEDDING_MODEL]


def test_with_no_server_a_cloud_chat_model_reads_no_catalog(
    no_server, config_file, monkeypatch
):
    """Lemonade down: no catalog read to classify the model, and setup's plan stands."""
    import gaia.llm.lemonade_client as lc

    def no_read(*a, **k):
        raise AssertionError("classified the chat model with no server to ask")

    monkeypatch.setattr(lc, "is_cloud_model_with_catalog", no_read)
    config_file.write_text(json.dumps(_CLOUD))
    plan = sp.build_plan()
    assert plan["lemonade"]["reachable"] is False
    assert plan["chat_model"]["id"]


def test_choices_on_the_setup_screen_return_its_local_plan(
    client, running, config_file
):
    running(BIG_GPU)
    config_file.write_text(json.dumps(_CLOUD))
    r = client.post(
        "/api/setup/chat-model?skip_chat_model=false",
        json={"model_id": DEFAULT_MODEL_NAME},
        headers=UI,
    )
    assert r.status_code == 200
    assert DEFAULT_MODEL_NAME in _plan_ids(r.json())
    r = client.post(
        "/api/setup/vision-model?skip_chat_model=false",
        json={"model_id": None},
        headers=UI,
    )
    assert r.status_code == 200
    assert DEFAULT_MODEL_NAME in _plan_ids(r.json())


def test_a_models_folder_is_used_and_the_new_plan_returned(
    client, running, monkeypatch
):
    from gaia.llm import models_folder

    running(BIG_GPU, downloaded=[DEFAULT_MODEL_NAME])
    chosen = []
    monkeypatch.setattr(models_folder, "use_models_folder", chosen.append)
    r = client.post("/api/setup/models-folder", json={"path": "D:/hf/hub"}, headers=UI)
    assert r.status_code == 200
    assert chosen == ["D:/hf/hub"]
    assert DEFAULT_MODEL_NAME in _plan_ids(r.json())


def test_the_plan_says_when_the_chosen_folder_is_gone(
    client, running, lemonade_target, tmp_path
):
    from gaia.config import GaiaConfig

    running(BIG_GPU)
    lemonade_target("gaia")
    folder = tmp_path / "drive" / "models"
    GaiaConfig.save_keys({"lemonade_models_dir": str(folder)})
    lemonade = client.get("/api/setup/plan").json()["lemonade"]
    assert lemonade["models_folder"] == str(folder)
    assert lemonade["models_folder_missing"] is True
    folder.mkdir(parents=True)
    lemonade = client.get("/api/setup/plan").json()["lemonade"]
    assert lemonade["models_folder_missing"] is False


@pytest.mark.parametrize("busy", ["setup", "settings download"])
def test_the_models_folder_stays_put_while_something_downloads(
    client, running, monkeypatch, busy
):
    from gaia.llm import models_folder
    from gaia.ui.routers import system

    running(BIG_GPU)
    chosen = []
    monkeypatch.setattr(models_folder, "use_models_folder", chosen.append)
    if busy == "setup":
        monkeypatch.setattr(setup_router.runner, "busy", lambda: True)
    else:
        monkeypatch.setitem(system._download_progress, "m", {"state": "downloading"})
    r = client.post("/api/setup/models-folder", json={"path": "D:/hf"}, headers=UI)
    assert r.status_code == 409 and chosen == []
    assert "Wait for it or cancel it" in r.json()["detail"]


def test_choosing_a_models_folder_answers_only_this_pc(running):
    app = FastAPI()
    app.include_router(setup_router.router)
    app.state.db = ChatDatabase(":memory:")
    r = TestClient(app).post(
        "/api/setup/models-folder", json={"path": "D:/hf/hub"}, headers=UI
    )
    assert r.status_code == 403


def test_an_unusable_models_folder_is_422_saying_why(client, running, monkeypatch):
    from gaia.llm import models_folder

    def refuse(path):
        raise models_folder.ModelsFolderError("No Lemonade models are in D:/x.")

    running(BIG_GPU)
    monkeypatch.setattr(models_folder, "use_models_folder", refuse)
    r = client.post("/api/setup/models-folder", json={"path": "D:/x"}, headers=UI)
    assert r.status_code == 422
    assert r.json()["detail"] == "No Lemonade models are in D:/x."


def test_setup_screen_can_skip_the_local_chat_pick_while_chat_is_on_the_cloud(
    client, running, config_file
):
    running(BIG_GPU)
    config_file.write_text(json.dumps(_CLOUD))
    # Settings follows where chat runs: the local pick isn't planned, so no skip.
    unplanned = client.post(
        "/api/setup/models/skip", json={"model_id": DEFAULT_MODEL_NAME}, headers=UI
    )
    assert unplanned.status_code == 422
    r = client.post(
        "/api/setup/models/skip?skip_chat_model=false",
        json={"model_id": DEFAULT_MODEL_NAME},
        headers=UI,
    )
    assert r.status_code == 200
    assert r.json()["skipped_models"] == [DEFAULT_MODEL_NAME]
    assert DEFAULT_MODEL_NAME not in _plan_ids(r.json())


@pytest.mark.parametrize("value", ["maybe", "2", ""])
def test_plan_endpoint_refuses_a_skip_chat_model_that_is_not_a_bool(
    client, running, value
):
    running(BIG_GPU)
    r = client.get(f"/api/setup/plan?skip_chat_model={value}", headers=UI)
    assert r.status_code == 422


@pytest.mark.parametrize("skip_chat_model", [False, True])
def test_init_skip_model_keeps_its_own_choice_while_chat_is_on_the_cloud(
    running, config_file, skip_chat_model
):
    """`gaia init --skip-model` checks against what init downloads, not Settings' view,
    with or without --skip-chat-model, as it always has."""
    from types import SimpleNamespace

    from gaia import cli

    running(BIG_GPU)
    config_file.write_text(json.dumps(_CLOUD))
    args = SimpleNamespace(
        skip_model=[DEFAULT_MODEL_NAME],
        download_model=[],
        use_model=None,
        acknowledge_no_fit=False,
        plan=False,
        skip_chat_model=skip_chat_model,
        json=False,
    )
    assert cli._init_model_choices(args, sp.PROFILE) is None
    saved = json.loads(config_file.read_text())
    assert DEFAULT_MODEL_NAME in saved["skipped_models"]


def test_plan_endpoint_needs_the_ui_header(client, running):
    running(BIG_GPU)
    assert client.get("/api/setup/plan", headers={"X-Gaia-UI": ""}).status_code == 403


def test_chat_model_endpoint_returns_the_new_plan(client, running):
    running(BIG_GPU)
    r = client.post(
        "/api/setup/chat-model", json={"model_id": DEFAULT_MODEL_NAME}, headers=UI
    )
    assert r.status_code == 200
    assert r.json()["chat_model"]["id"] == DEFAULT_MODEL_NAME


def test_chat_model_endpoint_asks_to_confirm_a_model_that_may_not_fit(client, running):
    running(SMALL_GPU)
    body = {"model_id": LARGE_DEFAULT_MODEL_NAME}
    r = client.post("/api/setup/chat-model", json=body, headers=UI)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "no_fit"
    assert detail["capacity_gb"] == round(12 * GB_PER_GIB, 1)
    assert "may not run" in detail["message"]
    r = client.post(
        "/api/setup/chat-model",
        json={**body, "acknowledge_no_fit": True},
        headers=UI,
    )
    assert r.status_code == 200
    assert r.json()["chat_model"]["id"] == LARGE_DEFAULT_MODEL_NAME


def test_chat_model_endpoint_refuses_a_model_that_is_not_there(client, running):
    running(BIG_GPU)
    r = client.post("/api/setup/chat-model", json={"model_id": "nope-GGUF"}, headers=UI)
    assert r.status_code == 422


# ── the model catalog, skips, disk (#6226) ─────────────────────────────────

FLM = "gemma4-it-e2b-FLM"


class _LemonadeWithFlm(_FakeLemonade):
    """A Lemonade holding an FLM chat model, a speech model, and a stray."""

    def __init__(self, *args, free_gb=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.free_gb = free_gb
        self.deleted = []

    def get_system_info(self, timeout=None):
        info = super().get_system_info(timeout)
        if self.free_gb is not None:
            info["model_storage"] = {"free_bytes": self.free_gb * 1e9, "path": "D:/hub"}
        return info

    def list_models(self, show_all=False):
        data = super().list_models(show_all)["data"]
        data += [
            {
                "id": FLM,
                "downloaded": FLM in self.downloaded,
                "size": 3.4,
                "recipe": "flm",
                "labels": ["chat"],
            },
            {
                "id": "Whisper-Base",
                "downloaded": True,
                "size": 0.1,
                "recipe": "whispercpp",
                "labels": ["audio"],
            },
            {"id": "Never-Pulled-GGUF", "downloaded": False, "size": 1.0},
        ]
        return {"data": data}

    def delete_model(self, model_name, timeout=None):
        self.deleted.append(model_name)
        self.downloaded.discard(model_name)


class _LemonadeWithQwen4Npu(_FakeLemonade):
    """Lemonade 2026.51.5 with its NPU backend in: it lists Qwen4's NPU build."""

    def list_models(self, show_all=False):
        data = super().list_models(show_all)["data"]
        data.append(
            {
                "id": NPU_LARGE_MODEL_NAME,
                "downloaded": NPU_LARGE_MODEL_NAME in self.downloaded,
                "size": 25.0,
                "recipe": "flm",
                "labels": ["chat", "vision", "tool-calling"],
            }
        )
        return {"data": data}


def test_setup_offers_qwen4_npu_untested_and_never_picks_it(monkeypatch, config_file):
    config_file.write_text(json.dumps({"experimental_backends": True}))
    fake = _LemonadeWithQwen4Npu(BIG_GPU, version="2026.51.5")
    monkeypatch.setattr(sp, "_client", lambda url: fake)
    plan = sp.build_plan()
    qwen = _entry(plan, NPU_LARGE_MODEL_NAME)
    assert qwen["chat_choice"] and qwen["gaia_model"] and qwen["recipe"] == "flm"
    assert qwen["support"] == "untested" and qwen["backend_untested"]
    # GAIA's 45 GB download, not the 25 GB Lemonade lists.
    assert qwen["full_size_gb"] == 45.0 and qwen["size_gb"] == 45.0
    assert not (qwen["planned"] or qwen["recommended"] or qwen["selected"])


@pytest.mark.parametrize("downloaded", [False, True])
def test_setup_hides_qwen4_npu_with_experimental_backends_off(
    monkeypatch, config_file, downloaded
):
    """Unproven: not listed, and refused by name, until the user opts in."""
    fake = _LemonadeWithQwen4Npu(BIG_GPU, version="2026.51.5")
    if downloaded:
        fake.downloaded.add(NPU_LARGE_MODEL_NAME)
    monkeypatch.setattr(sp, "_client", lambda url: fake)
    assert NPU_LARGE_MODEL_NAME not in [e["id"] for e in sp.build_plan()["catalog"]]
    with pytest.raises(sp.UnknownModel, match="Experimental backends"):
        sp.choose_chat_model(NPU_LARGE_MODEL_NAME, acknowledge_no_fit=True)
    with pytest.raises(sp.UnknownModel):
        sp.check_extra_models([NPU_LARGE_MODEL_NAME])


@pytest.mark.parametrize("saved", ["default_model", "last_model"])
def test_a_saved_qwen4_npu_still_loads_with_experimental_backends_off(
    monkeypatch, config_file, saved
):
    config_file.write_text(json.dumps({saved: NPU_LARGE_MODEL_NAME}))
    fake = _LemonadeWithQwen4Npu(BIG_GPU, version="2026.51.5")
    fake.downloaded.add(NPU_LARGE_MODEL_NAME)
    monkeypatch.setattr(sp, "_client", lambda url: fake)
    qwen = _entry(sp.build_plan(), NPU_LARGE_MODEL_NAME)
    assert qwen["chat_choice"] and qwen["backend_untested"]


def test_setup_does_not_offer_qwen4_npu_a_lemonade_does_not_list(running, config_file):
    config_file.write_text(json.dumps({"experimental_backends": True}))
    running(BIG_GPU)
    assert NPU_LARGE_MODEL_NAME not in [e["id"] for e in sp.build_plan()["catalog"]]
    # This PC has an NPU, so the refusal must not say it has none.
    with pytest.raises(sp.CantRunHere) as raised:
        sp.choose_chat_model(NPU_LARGE_MODEL_NAME, acknowledge_no_fit=True)
    assert "Lemonade Server that lists it" in str(raised.value)
    assert "has none" not in str(raised.value)


@pytest.fixture
def flm_box(monkeypatch, config_file):
    """The user already chats on *FLM*, an NPU build GAIA hasn't proven."""

    def use(capacity=SMALL_GPU, downloaded=(FLM,), free_gb=None):
        fake = _LemonadeWithFlm(capacity, downloaded, free_gb=free_gb)
        monkeypatch.setattr(sp, "_client", lambda url: fake)
        config_file.write_text(json.dumps({"last_model": FLM}))
        return fake

    return use


def test_catalog_leaves_out_an_npu_build_gaia_has_not_proven(monkeypatch, config_file):
    """Settings' Default chat model offers what the model list does (#10947)."""
    fake = _LemonadeWithFlm(SMALL_GPU, (FLM,))
    monkeypatch.setattr(sp, "_client", lambda url: fake)
    for experimental in (False, True):
        config_file.write_text(json.dumps({"experimental_backends": experimental}))
        assert FLM not in [e["id"] for e in sp.build_plan()["catalog"]]
    with pytest.raises(sp.UnknownModel, match="NPU build GAIA hasn't tested"):
        sp.choose_chat_model(FLM)


@pytest.mark.parametrize("saved", ["default_model", "last_model"])
def test_catalog_keeps_an_unproven_npu_build_the_user_already_chose(
    monkeypatch, config_file, saved
):
    fake = _LemonadeWithFlm(SMALL_GPU, (FLM,))
    monkeypatch.setattr(sp, "_client", lambda url: fake)
    config_file.write_text(json.dumps({saved: FLM}))
    entry = _entry(sp.build_plan(), FLM)
    assert entry["chat_choice"] and entry["downloaded"]


def _entry(plan, model_id):
    return next(e for e in plan["catalog"] if e["id"] == model_id)


def test_catalog_offers_the_users_flm_model_but_not_speech_or_strays(flm_box):
    flm_box()
    plan = sp.build_plan()
    ids = [e["id"] for e in plan["catalog"]]
    assert FLM in ids
    assert "Whisper-Base" not in ids and "Never-Pulled-GGUF" not in ids
    flm = _entry(plan, FLM)
    assert flm["chat_choice"] and flm["downloaded"] and flm["size_gb"] == 0.0
    assert flm["recipe"] == "flm" and not flm["planned"]
    assert not _entry(plan, DEFAULT_EMBEDDING_MODEL)["chat_choice"]


def test_catalog_shows_settings_size_for_a_model_outside_setups_own(
    running, monkeypatch
):
    """Lemonade lists Muse Glimmer in GiB (19.9); Settings shows 21.4 GB."""
    from gaia.llm.lemonade_client import MUSE_GLIMMER_MODEL_NAME

    fake = running(BIG_GPU)
    listed = fake.list_models
    muse = {
        "id": MUSE_GLIMMER_MODEL_NAME,
        "downloaded": False,
        "size": 19.9,
        "recipe": "llamacpp",
        "labels": ["chat", "tool-calling"],
    }
    monkeypatch.setattr(
        fake, "list_models", lambda show_all=False: {"data": listed()["data"] + [muse]}
    )
    plan = sp.build_plan()
    shown = sp.model_choice.download_size_gb(MUSE_GLIMMER_MODEL_NAME, 19.9)
    assert shown == 21.36
    assert _entry(plan, MUSE_GLIMMER_MODEL_NAME)["full_size_gb"] == shown
    # Setup's own models show Settings' size too; the download the plan's
    # disk check sums stays the server's figure.
    gemma = _entry(plan, DEFAULT_MODEL_NAME)
    assert gemma["full_size_gb"] == 5.97
    assert gemma["size_gb"] == 5.6


def test_catalog_leaves_out_cloud_models_lemonade_lists_as_downloaded(
    flm_box, monkeypatch
):
    fake = flm_box()
    listed = fake.list_models
    cloud = {
        "id": "fireworks.deepseek-v4p1-flash",
        "downloaded": True,
        "recipe": "cloud",
        "labels": ["chat", "cloud"],
    }
    monkeypatch.setattr(
        fake, "list_models", lambda show_all=False: {"data": listed()["data"] + [cloud]}
    )
    ids = [e["id"] for e in sp.build_plan()["catalog"]]
    assert FLM in ids
    assert cloud["id"] not in ids


def _image_entry(model_id, downloaded, size):
    return {
        "id": model_id,
        "downloaded": downloaded,
        "size": size,
        "recipe": "sd-cpp",
        "labels": ["image"],
        "image_defaults": {"width": 512, "height": 512, "steps": 4},
    }


@pytest.fixture
def image_box(flm_box, monkeypatch):
    """A Lemonade with two image models on disk, one only offered, one an upscaler."""
    fake = flm_box()
    listed = fake.list_models
    images = [
        _image_entry("SD-Turbo", True, 4.86),
        _image_entry("SDXL-Base-1.0", True, 6.46),
        _image_entry("SD-1.5", False, 7.7),
        {**_image_entry("RealESRGAN", True, 0.1), "labels": ["image", "upscaling"]},
    ]
    monkeypatch.setattr(
        fake, "list_models", lambda show_all=False: {"data": listed()["data"] + images}
    )
    return fake


def test_catalog_lists_every_downloaded_image_model_for_settings(image_box):
    """Settings > Models > Image creation offers them, so Manage downloads must list them."""
    catalog = sp.build_plan()["catalog"]
    for model_id in ("SD-Turbo", "SDXL-Base-1.0"):
        row = next(e for e in catalog if e["id"] == model_id)
        assert row["downloaded"] and row["gaia_model"]
        assert row["roles"] == ["image_creation"] and row["support"] is None
        assert not row["chat_choice"] and not row["planned"]
    ids = [e["id"] for e in catalog]
    # Not downloaded, or not a picture maker: nothing to free, nothing to list.
    assert "SD-1.5" not in ids and "RealESRGAN" not in ids


def test_setup_offers_the_image_models_on_the_server_and_the_saved_choice(
    image_box, config_file
):
    """Setup offers them beside SDXL-Turbo, and starts on the one Settings saved."""
    config_file.write_text(json.dumps({"image_model": "SD-Turbo"}))
    plan = sp.build_plan()
    assert plan["image_model"] == "SD-Turbo"
    for model_id in ("SD-Turbo", "SDXL-Base-1.0"):
        assert _entry(plan, model_id)["image_choice"] is True
    sdxl = next((e for e in plan["catalog"] if e["id"] == "SDXL-Turbo"), None)
    assert sdxl is None or sdxl["image_choice"] is False
    assert not any(e["image_choice"] for e in plan["catalog"] if not e["downloaded"])


def test_a_listed_image_model_is_removed_like_any_other_model(
    client, image_box, config_file
):
    r = client.post(
        "/api/setup/models/remove", json={"model_id": "SDXL-Base-1.0"}, headers=UI
    )
    assert r.status_code == 200 and r.json()["freed_gb"] == 6.5
    assert image_box.deleted == ["SDXL-Base-1.0"]
    assert json.loads(config_file.read_text())["skipped_models"] == ["SDXL-Base-1.0"]


@pytest.mark.parametrize(
    "entry, kept",
    [
        ({"id": "fireworks.glm-5p3-flash", "labels": ["chat"]}, False),
        ({"id": "openrouter.some-model", "labels": ["chat", "cloud"]}, False),
        ({"id": "user.My-Local-GGUF", "labels": ["chat"], "device": "none"}, True),
        # Engines GAIA hasn't evaluated chat on are not offered (#10110)...
        (
            {"id": "Flint-Loom", "labels": ["chat"], "recipe": "loom"},
            False,
        ),
        # ...except a model GAIA's evals cover on that engine.
        (
            {
                "id": "Qwen4-35B-A3B-Loom",
                "labels": ["chat", "vision"],
                "recipe": "loom",
            },
            True,
        ),
        (
            {"id": "Some-Model-Hybrid", "labels": ["chat"], "recipe": "ryzenai-llm"},
            False,
        ),
        ({"id": "Some-Model-LLAMACPP", "labels": ["chat"], "recipe": "LlamaCpp"}, True),
    ],
)
def test_catalog_tells_a_local_model_from_a_cloud_one(
    flm_box, monkeypatch, entry, kept
):
    fake = flm_box()
    listed = fake.list_models
    row = {"downloaded": True, "recipe": "llamacpp", **entry}
    monkeypatch.setattr(
        fake, "list_models", lambda show_all=False: {"data": listed()["data"] + [row]}
    )
    ids = [e["id"] for e in sp.build_plan()["catalog"]]
    assert (row["id"] in ids) is kept


def test_catalog_says_what_each_planned_model_is_for_and_costs(flm_box):
    flm_box()
    plan = sp.build_plan()
    gemma = _entry(plan, DEFAULT_MODEL_NAME)
    assert gemma["roles"] == ["chat", "vision"] and gemma["recommended"]
    assert gemma["selected"] and gemma["size_gb"] == pytest.approx(5.6)
    assert "images" in gemma["if_skipped"]
    qwen = _entry(plan, LARGE_DEFAULT_MODEL_NAME)
    assert not qwen["recommended"] and not qwen["selected"]
    assert qwen["fits"] is False and qwen["capacity_gb"] == round(12 * GB_PER_GIB, 1)
    assert qwen["need_gb"] > 23
    # The sentence and capacity_gb read the same number.
    assert "this PC has 12.9 GB" in qwen["fit_reason"]


def test_big_pc_recommends_the_large_model_and_keeps_gemma_for_vision(running):
    running(BIG_GPU)
    plan = sp.build_plan()
    assert _entry(plan, LARGE_DEFAULT_MODEL_NAME)["recommended"]
    gemma = _entry(plan, DEFAULT_MODEL_NAME)
    assert gemma["roles"] == ["vision"] and gemma["recommended"]


def test_cold_pc_marks_fit_unknown_rather_than_guessing(
    no_server, tmp_path, monkeypatch
):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    plan = sp.build_plan()
    qwen = _entry(plan, LARGE_DEFAULT_MODEL_NAME)
    assert qwen["fits"] is None and qwen["need_gb"] is None
    assert qwen["downloaded"] is None
    assert plan["disk"]["source"] == "local"
    assert plan["disk"]["path"] == str(tmp_path / "hub")


def test_flm_user_picks_their_model_and_gemma_leaves_the_downloads(
    flm_box, config_file
):
    flm_box()
    sp.choose_chat_model(FLM)
    assert json.loads(config_file.read_text())["default_model"] == FLM
    plan = sp.build_plan()
    assert plan["chat_model"] == {
        "id": FLM,
        "user_set": True,
        "size_gb": 0.0,
        "downloaded": True,
    }
    assert [m["id"] for m in plan["models"]] == [DEFAULT_EMBEDDING_MODEL, FLM]
    assert plan["download_gb"] == pytest.approx(0.3)
    gemma = _entry(plan, DEFAULT_MODEL_NAME)
    assert not gemma["selected"] and "images" in gemma["if_skipped"]


def test_a_skipped_model_leaves_the_download_and_says_what_stops(flm_box):
    flm_box()
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)
    plan = sp.build_plan()
    assert plan["skipped_models"] == [DEFAULT_MODEL_NAME]
    assert DEFAULT_MODEL_NAME not in [m["id"] for m in plan["models"]]
    assert _entry(plan, DEFAULT_MODEL_NAME)["skipped"]
    assert plan["download_gb"] == pytest.approx(0.3)


def test_skip_for_now_records_gemma_on_disk_that_setup_no_longer_plans(
    flm_box, config_file
):
    """The user's own chat model drops Gemma from the plan, but it is on disk and
    setup would test it; Skip for now must be able to say no (#10110)."""
    flm_box(downloaded=(FLM, DEFAULT_MODEL_NAME))
    config_file.write_text(json.dumps({"default_model": FLM}))
    assert not _entry(sp.build_plan(), DEFAULT_MODEL_NAME)["planned"]
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)
    assert json.loads(config_file.read_text())["skipped_models"] == [DEFAULT_MODEL_NAME]
    assert _entry(sp.build_plan(), DEFAULT_MODEL_NAME)["skipped"]


def test_a_vision_model_not_on_disk_or_planned_is_not_skippable(flm_box, config_file):
    flm_box(downloaded=(FLM,))
    config_file.write_text(json.dumps({"default_model": FLM}))
    with pytest.raises(sp.UnknownModel):
        sp.set_model_skipped(DEFAULT_MODEL_NAME, True)


def test_picking_a_skipped_model_takes_it_off_the_skip_list(flm_box, config_file):
    flm_box(capacity=BIG_GPU)
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)
    sp.choose_chat_model(DEFAULT_MODEL_NAME)
    assert json.loads(config_file.read_text())["skipped_models"] == []


def test_disk_short_for_the_selection_is_a_warning_to_confirm(flm_box):
    flm_box(downloaded=(), free_gb=2.0)
    plan = sp.build_plan()
    assert plan["disk"] == {
        "path": "D:/hub",
        "free_gb": 2.0,
        "source": "lemonade",
        "reserve_gb": DISK_RESERVE_GB,
    }
    assert "Free 13.9 GB" in plan["disk_warning"]
    warning = sp.run_disk_warning()
    assert warning["drop"] == []
    assert warning["need_gb"] == plan["download_gb"]
    with pytest.raises(sp.NeedsAcknowledgement):
        sp.prepare_download(DEFAULT_MODEL_NAME)


def test_a_nearly_full_drive_warns_but_keeps_the_recommended_model(running):
    """The pick is saved for good; a full drive is not, so it only warns (#12032)."""
    running(MachineCapacity(memory_gb=96, memory_source="AMD iGPU", disk_free_gb=37.8))
    plan = sp.build_plan()
    assert plan["recommended_model"] == LARGE_DEFAULT_MODEL_NAME
    assert plan["chat_model"]["id"] == LARGE_DEFAULT_MODEL_NAME
    assert "leaves only" in plan["disk_warning"]


def test_remove_deletes_only_on_request_and_keeps_it_from_coming_back(
    flm_box, config_file
):
    fake = flm_box(downloaded=(FLM, DEFAULT_MODEL_NAME))
    assert sp.remove_model(DEFAULT_MODEL_NAME) == 5.6
    assert fake.deleted == [DEFAULT_MODEL_NAME]
    assert json.loads(config_file.read_text())["skipped_models"] == [DEFAULT_MODEL_NAME]
    with pytest.raises(sp.SetupPlanError, match="not downloaded"):
        sp.remove_model(DEFAULT_MODEL_NAME)
    assert fake.deleted == [DEFAULT_MODEL_NAME]


def test_skip_and_remove_endpoints(client, flm_box):
    flm_box(downloaded=(FLM, DEFAULT_MODEL_NAME))
    r = client.post(
        "/api/setup/models/skip",
        json={"model_id": DEFAULT_EMBEDDING_MODEL},
        headers=UI,
    )
    assert r.status_code == 200
    assert r.json()["skipped_models"] == [DEFAULT_EMBEDDING_MODEL]
    bad = client.post("/api/setup/models/skip", json={"model_id": FLM}, headers=UI)
    assert bad.status_code == 422
    r = client.post(
        "/api/setup/models/remove", json={"model_id": DEFAULT_MODEL_NAME}, headers=UI
    )
    assert r.status_code == 200 and r.json()["freed_gb"] == 5.6


def test_remove_endpoint_refuses_a_model_that_is_downloading(
    client, flm_box, monkeypatch
):
    fake = flm_box(downloaded=(FLM, DEFAULT_MODEL_NAME))
    monkeypatch.setattr(setup_router.runner, "busy_with", lambda m: True)
    r = client.post(
        "/api/setup/models/remove", json={"model_id": DEFAULT_MODEL_NAME}, headers=UI
    )
    assert r.status_code == 409 and fake.deleted == []


def test_download_endpoint_confirms_low_disk_then_pulls_and_unskips(
    client, flm_box, monkeypatch, config_file
):
    fake = flm_box(downloaded=(FLM,), free_gb=1.0)
    sp.set_model_skipped(DEFAULT_MODEL_NAME, True)
    started = []
    monkeypatch.setattr(
        setup_router.runner,
        "download_model",
        lambda c, m, keep: started.append((c, m, keep)) or {"state": "idle"},
    )
    body = {"model_id": DEFAULT_MODEL_NAME, "keep_trying": True}
    r = client.post("/api/setup/models/download", json=body, headers=UI)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "low_disk"
    assert started == []
    r = client.post(
        "/api/setup/models/download",
        json={**body, "acknowledge_low_disk": True},
        headers=UI,
    )
    assert r.status_code == 202
    assert started == [(fake, DEFAULT_MODEL_NAME, True)]
    assert json.loads(config_file.read_text())["skipped_models"] == []


@pytest.mark.parametrize(
    "downloaded, force, partial_gb, warn",
    [
        (False, False, 0, True),
        (False, False, 10, False),
        (True, False, 0, False),
        (True, True, 0, True),
    ],
)
def test_system_download_checks_the_model_drive_before_starting(
    flm_box, monkeypatch, downloaded, force, partial_gb, warn
):
    """Both the chat menu and Settings pull here, including interrupted files."""
    from gaia.installer import init_command
    from gaia.ui.routers import system

    model = "Local-Chat-GGUF"
    fake = flm_box(BIG_GPU, free_gb=37.5)
    entry = {"id": model, "downloaded": downloaded, "size": 37.4}
    monkeypatch.setattr(fake, "list_models", lambda **kw: {"data": [entry]})
    monkeypatch.setattr(
        init_command, "bytes_already_on_disk", lambda *a: {model: partial_gb * 1e9}
    )
    started = []

    async def pull(*args):
        started.append(args)

    monkeypatch.setattr(system, "_stream_lemonade_pull", pull)
    app = FastAPI()
    app.include_router(system.router)
    body = {"model_name": model, "force": force, "load_after": True}
    url = "/api/system/download-model"
    with TestClient(app) as web:
        response = web.post(url, json=body, headers=UI)
        if warn:
            assert response.status_code == 409
            warning = response.json()["detail"]
            assert warning["code"] == "low_disk"
            assert warning["need_gb"] == 37.4
            assert warning["free_gb"] == 37.5
            assert warning["free_up_gb"] == 9.9
            assert warning["reserve_gb"] == DISK_RESERVE_GB
            assert warning["path"] == "D:/hub"
            assert started == []
            body["acknowledge_low_disk"] = True
            response = web.post(url, json=body, headers=UI)
        assert response.status_code == 202
    assert started == [(model, force, True)]


def test_download_endpoint_refuses_a_model_nobody_has(client, flm_box):
    flm_box()
    r = client.post(
        "/api/setup/models/download", json={"model_id": "nope-GGUF"}, headers=UI
    )
    assert r.status_code == 422


def test_run_endpoint_asks_before_downloading_past_the_free_space(
    client, flm_box, monkeypatch
):
    flm_box(downloaded=(), free_gb=1.0)
    seen = []
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, chat_model_for, **k: seen.append(k) or {"state": "running"},
    )
    r = client.post("/api/setup/run", json={}, headers=UI)
    assert r.status_code == 409
    assert r.json()["detail"]["acknowledge"] == "acknowledge_low_disk"
    assert seen == []
    r = client.post("/api/setup/run", json={"acknowledge_low_disk": True}, headers=UI)
    assert r.status_code == 200
    assert seen == [
        {
            "allow_low_disk": True,
            "keep_trying": False,
            "extra_models": [],
            "server_only": False,
            "upgrade_embedded": False,
        }
    ]


def test_run_endpoint_pulls_ticked_extras_and_counts_them_against_the_disk(
    client, flm_box, monkeypatch
):
    flm_box(capacity=BIG_GPU, downloaded=(FLM, DEFAULT_MODEL_NAME), free_gb=11.0)
    seen = []
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, **k: seen.append(k) or {"state": "running"},
    )
    body = {"extra_models": [LARGE_DEFAULT_MODEL_NAME.lower()]}
    r = client.post("/api/setup/run", json=body, headers=UI)
    # Gemma is on disk; the ticked large model alone overflows 11 GB free.
    assert r.status_code == 409 and r.json()["detail"]["code"] == "low_disk"
    assert LARGE_DEFAULT_MODEL_NAME in r.json()["detail"]["drop"]
    r = client.post(
        "/api/setup/run", json={**body, "acknowledge_low_disk": True}, headers=UI
    )
    assert r.status_code == 200
    # Sent as the catalog names it, so `gaia init` matches it exactly.
    assert seen[0]["extra_models"] == [LARGE_DEFAULT_MODEL_NAME]


def test_run_endpoint_refuses_an_extra_model_nobody_has(client, flm_box, monkeypatch):
    flm_box()
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, **k: pytest.fail("must not start"),
    )
    r = client.post("/api/setup/run", json={"extra_models": ["nope-GGUF"]}, headers=UI)
    assert r.status_code == 422 and "nope-GGUF" in r.json()["detail"]


def test_a_failed_extras_check_is_not_a_422_and_leaks_nothing(client, monkeypatch):
    def broken(_ids):
        raise sp.SetupPlanError("secret path C:/Users/x/.gaia/config.json is broken")

    monkeypatch.setattr(sp, "check_extra_models", broken)
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, **k: pytest.fail("must not start"),
    )
    r = client.post(
        "/api/setup/run", json={"extra_models": [DEFAULT_MODEL_NAME]}, headers=UI
    )
    assert r.status_code == 503
    assert "secret path" not in r.json()["detail"]
    assert "couldn't work out the setup plan" in r.json()["detail"]


def test_server_only_run_skips_the_disk_check_and_takes_no_extras(
    client, flm_box, monkeypatch
):
    flm_box(downloaded=(), free_gb=0.1)
    seen = []
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, **k: seen.append(k) or {"state": "running"},
    )
    r = client.post("/api/setup/run", json={"server_only": True}, headers=UI)
    assert r.status_code == 200 and seen[0]["server_only"] is True
    r = client.post(
        "/api/setup/run",
        json={"server_only": True, "extra_models": [DEFAULT_MODEL_NAME]},
        headers=UI,
    )
    assert r.status_code == 422 and len(seen) == 1


def test_upgrade_embedded_run_uses_no_model_downloads(client, flm_box, monkeypatch):
    flm_box(downloaded=(DEFAULT_MODEL_NAME,), free_gb=0.1)
    seen = []
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, chat_model_for, **k: seen.append(k) or {"state": "running"},
    )
    r = client.post("/api/setup/run", json={"upgrade_embedded": True}, headers=UI)
    assert r.status_code == 200
    assert seen == [
        {
            "allow_low_disk": False,
            "keep_trying": False,
            "extra_models": [],
            "server_only": False,
            "upgrade_embedded": True,
        }
    ]


def test_setup_run_rejects_extra_models_during_embedded_upgrade(client, monkeypatch):
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, **k: pytest.fail("must not start"),
    )
    r = client.post(
        "/api/setup/run",
        json={"upgrade_embedded": True, "extra_models": [DEFAULT_MODEL_NAME]},
        headers=UI,
    )
    assert r.status_code == 422
    assert "no extra_models" in r.json()["detail"]


def test_setup_run_rejects_conflicting_server_only_and_upgrade(client, monkeypatch):
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, **k: pytest.fail("must not start"),
    )
    r = client.post(
        "/api/setup/run",
        json={"server_only": True, "upgrade_embedded": True},
        headers=UI,
    )
    assert r.status_code == 422
    assert "not both" in r.json()["detail"]


def test_catalog_separates_gaias_models_from_ones_only_in_lemonade(flm_box):
    flm_box()
    plan = sp.build_plan()
    assert _entry(plan, FLM)["gaia_model"] is False
    assert _entry(plan, DEFAULT_MODEL_NAME)["gaia_model"] is True
    assert _entry(plan, LARGE_DEFAULT_MODEL_NAME)["gaia_model"] is True
    assert _entry(plan, DEFAULT_EMBEDDING_MODEL)["gaia_model"] is True


def test_each_model_has_the_name_the_picker_and_sidebar_show(flm_box):
    from gaia.ui.local_models import friendly_name

    flm_box()
    for entry in sp.build_plan()["catalog"]:
        assert entry["name"] == friendly_name(entry["id"]), entry["id"]
    assert _entry(sp.build_plan(), DEFAULT_MODEL_NAME)["name"] == "Gemma 4 E4B"


def test_a_lemonade_only_chat_model_stays_in_the_lemonade_list(flm_box):
    flm_box()
    sp.choose_chat_model(FLM)
    plan = sp.build_plan()
    assert plan["chat_model"]["id"] == FLM
    entry = _entry(plan, FLM)
    # Now planned (it is the chat model), but still not one of GAIA's own.
    assert entry["planned"] is True and entry["gaia_model"] is False
    assert _entry(plan, DEFAULT_EMBEDDING_MODEL)["gaia_model"] is True
    assert _entry(plan, DEFAULT_MODEL_NAME)["gaia_model"] is True


def test_plan_counts_a_model_downloaded_beside_the_profile(flm_box):
    flm_box(capacity=BIG_GPU, downloaded=(FLM,))
    sp.choose_chat_model(FLM)
    plan = sp.build_plan(extra_models=[DEFAULT_MODEL_NAME])
    assert DEFAULT_MODEL_NAME in [m["id"] for m in plan["models"]]
    assert plan["download_gb"] == pytest.approx(5.6 + 0.3)


def test_without_a_server_each_action_says_what_it_could_not_do(no_server):
    with pytest.raises(sp.SetupPlanError, match="can't remove Gemma"):
        sp.remove_model(DEFAULT_MODEL_NAME)
    with pytest.raises(sp.SetupPlanError, match="can't download"):
        sp.prepare_download(DEFAULT_MODEL_NAME)


def test_plan_routes_never_send_exception_text(client, monkeypatch):
    def broken():
        raise sp.SetupPlanError("Cannot read C:/Users/secret/.gaia/config.json: boom")

    monkeypatch.setattr(sp, "_lemonade", broken)
    for method, path, body in (
        ("get", "/api/setup/plan", None),
        ("post", "/api/setup/chat-model", {"model_id": "x"}),
        ("post", "/api/setup/models/skip", {"model_id": "x"}),
        ("post", "/api/setup/models/remove", {"model_id": "x"}),
    ):
        r = getattr(client, method)(
            path, headers=UI, **({"json": body} if body else {})
        )
        assert r.status_code == 503, path
        assert "secret" not in r.json()["detail"] and "server log" in r.json()["detail"]


def test_a_server_that_is_not_running_gets_its_own_answer(client, no_server):
    r = client.post(
        "/api/setup/models/remove", json={"model_id": DEFAULT_MODEL_NAME}, headers=UI
    )
    assert r.status_code == 503 and "isn't running yet" in r.json()["detail"]


def test_unreadable_free_memory_is_fit_unknown_not_the_error_text(running, monkeypatch):
    from gaia.llm import lemonade_client

    def unreadable(url):
        raise lemonade_client.LemonadeClientError("socket error at C:/secret")

    fake = running(BIG_GPU)
    fake.base_url = "http://127.0.0.1:9/api/v1"
    monkeypatch.setattr(lemonade_client, "_free_memory_snapshot", unreadable)
    large = next(
        o for o in sp.build_plan()["options"] if o["id"] == LARGE_DEFAULT_MODEL_NAME
    )
    assert large["fits"] is None
    assert "secret" not in large["reason"] and "free memory" in large["reason"]


# ── units: the plan's memory numbers are decimal GB, verdicts unchanged ───


@pytest.mark.parametrize("memory_gib", [6, 8, 12, 16, 24, 27, 32, 48, 64, 96, 120])
@pytest.mark.parametrize(
    "model_id, size_gb",
    [
        (LARGE_DEFAULT_MODEL_NAME, 23.3),
        (DEFAULT_MODEL_NAME, 5.6),
        ("Qwen3-VL-4B-Instruct-GGUF", 3.3),
    ],
)
def test_decimal_numbers_keep_every_fit_verdict(memory_gib, model_id, size_gb):
    from gaia.installer import model_choice
    from gaia.llm.lemonade_client import find_model_requirement, kv_cache_for
    from gaia.llm.model_fit import check_fit

    capacity = MachineCapacity(memory_gib, "AMD iGPU", None)
    mr = find_model_requirement(model_id)
    kv = kv_cache_for(mr, capacity) if mr else 0.0
    before = check_fit(size_gb, capacity, kv).fits
    fit = model_choice.memory_fit(model_id, size_gb, capacity)
    assert fit["fits"] is before
    assert fit["capacity_gb"] == round(memory_gib * GB_PER_GIB, 1)
    # The numbers shown agree with the verdict shown (to the 0.1 they round to).
    if before:
        assert fit["need_gb"] <= fit["capacity_gb"] + 0.1
    else:
        assert fit["need_gb"] >= fit["capacity_gb"] - 0.1


class _IgpuLemonade(_FakeLemonade):
    """A Strix Halo-class iGPU reporting its carve-out and shared memory, in GiB."""

    def __init__(self, carve_gib, shared_gib):
        super().__init__(MachineCapacity(carve_gib + shared_gib, "AMD iGPU", 500))
        self.carve_gib, self.shared_gib = carve_gib, shared_gib

    def get_system_info(self, timeout=None):
        return {
            "Physical Memory": "128 GB",
            "devices": {
                "amd_igpu": {
                    "available": True,
                    "name": "AMD Radeon 8060S",
                    "vram_gb": self.carve_gib,
                    "virtual_mem_gb": self.shared_gib,
                }
            },
            "model_storage": {"free_bytes": 500e9},
        }


@pytest.mark.parametrize(
    "carve_gib, shared_gib", [(16, 0), (0.5, 15.5), (32, 31.5), (64, 0)]
)
def test_plan_memory_matches_the_gpu_memory_pane(
    running, monkeypatch, tmp_path, carve_gib, shared_gib
):
    from gaia.llm import gpu_memory

    fake = _IgpuLemonade(carve_gib, shared_gib)
    monkeypatch.setattr(sp, "_client", lambda url: fake)
    monkeypatch.setattr(gpu_memory, "_load_state", lambda: None)
    # The pane exists only on Windows and Linux; run it as Linux on any CI host.
    monkeypatch.setattr(gpu_memory, "_platform", lambda: "linux")
    (tmp_path / "meminfo").write_text(
        "MemTotal:       124500000 kB\n", encoding="ascii"
    )
    monkeypatch.setattr(gpu_memory, "PATHS", gpu_memory.SystemPaths(proc=tmp_path))
    monkeypatch.setattr(
        gpu_memory,
        "_linux_setup",
        lambda: gpu_memory._LinuxSetup(
            gpu_memory.METHOD_GUIDED, "", "ttm", "modprobe", None
        ),
    )
    plan = sp.build_plan()
    pane = gpu_memory.describe(fake.get_system_info())
    assert pane["applies"] is True
    # Settings shows both: the same machine must read the same number.
    assert plan["capacity_gb"] == pane["gpu_gb"]


def test_a_pc_with_an_npu_is_offered_gaias_npu_chat_model(running):
    """Lemonade lists no FLM model until its backend is in, so setup names it."""
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    running(MachineCapacity(96, "AMD iGPU", 500, npu_memory_gb=64))
    entry = next(
        (e for e in sp.build_plan()["catalog"] if e["id"] == NPU_DEFAULT_MODEL_NAME),
        None,
    )
    assert entry is not None and entry["chat_choice"]
    assert entry["support"] == "verified" and entry["fits"] is True
    # What the screen keys NPU on, though Lemonade doesn't list the model yet.
    assert entry["recipe"] == "flm" and entry["in_lemonade"] is False


def test_a_pc_without_an_npu_is_not_offered_one(running):
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    fake = running(BIG_GPU)
    report = fake.get_system_info

    def no_npu(timeout=None):
        info = report(timeout)
        info["devices"].pop("amd_npu")
        return info

    fake.get_system_info = no_npu
    ids = [e["id"] for e in sp.build_plan()["catalog"]]
    assert NPU_DEFAULT_MODEL_NAME not in ids


def test_an_unread_capacity_is_an_unchecked_npu_not_no_npu(no_server):
    """#7341: a capacity read that failed must not tell an NPU PC it has none."""
    assert sp._npu_status(None) is None
    assert sp.build_plan()["npu"] is None


def test_a_read_capacity_without_an_npu_says_none(running):
    no_npu = sp._npu_status(MachineCapacity(96, "AMD iGPU", 500))
    assert no_npu == {"present": False, "ready": False, "problems": []}
    running(MachineCapacity(96, "AMD iGPU", 500, npu_memory_gb=64))
    assert sp.build_plan()["npu"]["present"] is True


def _flm_backend(fake, state, message=None):
    """Lemonade sees the NPU, and reports its FastFlowLM backend in *state*."""
    report = fake.get_system_info

    def info(timeout=None):
        out = report(timeout)
        backend = {"state": state, **({"message": message} if message else {})}
        out["recipes"] = {"flm": {"backends": {"npu": backend}}}
        return out

    fake.get_system_info = info


def test_an_npu_model_fastflowlm_cant_run_here_does_not_fit_and_says_why(running):
    """An NPU with room is not enough: Settings checks the backend, and so must setup (#6632)."""
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    fake = running(MachineCapacity(96, "AMD iGPU", 500, npu_memory_gb=64))
    _flm_backend(fake, "unsupported", "FLM does not support this kernel")
    entry = _entry(sp.build_plan(), NPU_DEFAULT_MODEL_NAME)
    assert entry["fits"] is False and entry["fit_code"] == "npu"
    assert "Ryzen AI NPU" in entry["fit_reason"]
    assert "FLM does not support this kernel" in entry["fit_reason"]
    # Its memory numbers stay: the reason is the backend, not the size.
    assert entry["need_gb"] is not None


@pytest.mark.parametrize("state", ["installed", "installable", "update_required"])
def test_an_npu_model_whose_backend_runs_or_installs_still_fits(running, state):
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    fake = running(MachineCapacity(96, "AMD iGPU", 500, npu_memory_gb=64))
    _flm_backend(fake, state)
    entry = _entry(sp.build_plan(), NPU_DEFAULT_MODEL_NAME)
    assert entry["fits"] is True and entry["fit_code"] is None


def test_a_model_too_big_for_memory_says_memory(flm_box):
    flm_box()
    qwen = _entry(sp.build_plan(), LARGE_DEFAULT_MODEL_NAME)
    assert qwen["fits"] is False and qwen["fit_code"] == "memory"


def test_setup_offers_only_chat_models_that_fit_and_never_flash(running):
    from gaia.llm.lemonade_client import FLASH_OPTION_MODEL_NAME

    running(SMALL_GPU)
    plan = sp.build_plan()
    assert _entry(plan, LARGE_DEFAULT_MODEL_NAME)["setup_offer"] is False
    assert _entry(plan, DEFAULT_MODEL_NAME)["setup_offer"] is True
    running(BIG_GPU)
    plan = sp.build_plan()
    assert _entry(plan, LARGE_DEFAULT_MODEL_NAME)["setup_offer"] is True
    assert _entry(plan, FLASH_OPTION_MODEL_NAME)["setup_offer"] is False


def test_setup_keeps_offering_the_users_own_chat_model_even_when_it_does_not_fit(
    running,
):
    running(SMALL_GPU)
    sp.choose_chat_model(LARGE_DEFAULT_MODEL_NAME, acknowledge_no_fit=True)
    qwen = _entry(sp.build_plan(), LARGE_DEFAULT_MODEL_NAME)
    assert qwen["fits"] is False and qwen["setup_offer"] is True


def test_choosing_an_npu_model_that_cant_run_here_is_refused_not_confirmed(
    client, running
):
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    fake = running(MachineCapacity(96, "AMD iGPU", 500, npu_memory_gb=64))
    _flm_backend(fake, "unsupported")
    body = {"model_id": NPU_DEFAULT_MODEL_NAME, "acknowledge_no_fit": True}
    r = client.post("/api/setup/chat-model", json=body, headers=UI)
    assert r.status_code == 409
    assert "can't run on this PC" in r.json()["detail"]
    assert GaiaConfig.load().default_model is None


def test_setup_refuses_to_start_on_a_saved_npu_model_this_pc_cant_run(
    client, running, monkeypatch
):
    """`gaia init --profile npu` saved the NPU model; FastFlowLM can't run here (#6632)."""
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    GaiaConfig.save_key("default_model", NPU_DEFAULT_MODEL_NAME)
    GaiaConfig.save_key("last_model", NPU_DEFAULT_MODEL_NAME)
    fake = running(MachineCapacity(96, "AMD iGPU", 500, npu_memory_gb=64))
    _flm_backend(fake, "unsupported", "FLM does not support this kernel")
    started = []
    monkeypatch.setattr(
        setup_router.runner, "start", lambda *a, **k: started.append(k) or {}
    )
    # Acknowledging low disk confirms the disk, not a model nothing here runs.
    for body in ({}, {"acknowledge_low_disk": True}):
        r = client.post("/api/setup/run", json=body, headers=UI)
        assert r.status_code == 409
        detail = r.json()["detail"]
        assert "can't run on this PC" in detail
        assert "Ryzen AI NPU" in detail and "Choose another chat model" in detail
        assert "gaia " not in detail
    assert started == []


def test_a_cloud_setup_is_not_refused_for_a_saved_npu_model(
    client, running, monkeypatch
):
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    GaiaConfig.save_key("default_model", NPU_DEFAULT_MODEL_NAME)
    fake = running(MachineCapacity(96, "AMD iGPU", 500, npu_memory_gb=64))
    _flm_backend(fake, "unsupported")
    started = []
    monkeypatch.setattr(
        setup_router.runner,
        "start",
        lambda *a, **k: started.append(a) or {"state": "running"},
    )
    r = client.post("/api/setup/run", json={"skip_chat_model": True}, headers=UI)
    assert r.status_code == 200
    assert len(started) == 1


@pytest.mark.parametrize("bundled", [True, False])
def test_a_model_server_the_installer_carries_is_marked_bundled(
    monkeypatch, tmp_path, bundled
):
    """The row read "From included with GAIA"."""
    from gaia.llm import lemonade_embedded

    if bundled:
        monkeypatch.setenv(lemonade_embedded.BUNDLED_ARCHIVE_DIR_ENV, str(tmp_path))
    else:
        monkeypatch.delenv(lemonade_embedded.BUNDLED_ARCHIVE_DIR_ENV, raising=False)
    monkeypatch.setattr(
        lemonade_embedded.EmbeddedLemonade, "is_installed", lambda self: False
    )
    server = sp._components({"mode": "embedded"}, skip_models=True)[0]
    assert server["id"] == "server"
    assert server["bundled"] is bundled
    assert "included" not in server["source"]


def test_a_release_candidates_plan_names_its_own_pre_release_for_the_agent(
    running, monkeypatch
):
    from gaia import version
    from gaia.daemon.sidecars import gaiacpp_fetch

    running(BIG_GPU)
    monkeypatch.delenv(gaiacpp_fetch.ASSETS_URL_ENV, raising=False)

    def agent_source():
        return next(c for c in sp.build_plan()["components"] if c["id"] == "agent")[
            "source"
        ]

    monkeypatch.setattr(version, "__version__", "0.26.0")
    assert agent_source() == "github.com/amd/gaia/releases/tag/v0.26.0"
    monkeypatch.setattr(version, "__version__", "0.26.0rc32")
    assert agent_source() == "github.com/amd/gaia/releases/tag/v0.26.0-rc32"
    monkeypatch.setenv(
        gaiacpp_fetch.ASSETS_URL_ENV, "https://user:pass@mirror.invalid/gaia"
    )
    assert agent_source() == "mirror.invalid"
    monkeypatch.setenv(gaiacpp_fetch.ASSETS_URL_ENV, "file:///local/testing")
    assert agent_source() == "local files"


def test_every_plan_field_is_declared_in_the_agent_ui_and_tui(running):
    """A field the apps don't declare is dead on arrival: a rename must fail here."""
    import re
    from pathlib import Path

    repo = Path(__file__).resolve().parents[4]
    ts = (repo / "src/gaia/apps/webui/src/types/setup.ts").read_text(encoding="utf-8")
    go = (repo / "tui/internal/setupapi/types.go").read_text(encoding="utf-8")
    ts_keys = set(re.findall(r"^\s+(\w+)\??:", ts, re.M))
    go_keys = set(re.findall(r'json:"(\w+)', go))
    running(LAPTOP_16, ram_gb=16, carve_out=4)
    plan = sp.build_plan()
    for key in ("left_for_apps_gb", "recommended_model"):
        assert key in plan and key in ts_keys and key in go_keys, key
    entry = plan["catalog"][0]
    for key in ("tight", "fits", "fit_code", "reads_images", "setup_offer"):
        assert key in entry and key in ts_keys and key in go_keys, key


def test_plan_names_the_gpu_whose_memory_it_counts(running):
    """With an iGPU and a discrete card, llama.cpp loads on the card, so the plan
    counts the card's memory and names the card (#9934, #10116)."""
    fake = running(BIG_GPU, ram_gb=64)
    real = fake.get_system_info

    def mixed(timeout=None):
        info = real(timeout)
        info["devices"] = {
            "amd_gpu": [
                {
                    "available": True,
                    "integrated": True,
                    "name": "AMD Radeon 8060S Graphics",
                    "vram_gb": 0.5,
                    "virtual_mem_gb": 62.5,
                },
                {
                    "available": True,
                    "integrated": False,
                    "name": "AMD Radeon RX 7900 XTX",
                    "vram_gb": 24.0,
                },
            ]
        }
        return info

    fake.get_system_info = mixed
    plan = sp.build_plan()
    assert plan["memory_source"] == "AMD GPU"
    assert plan["gpu_name"] == "AMD Radeon RX 7900 XTX"


def test_plan_on_system_ram_names_no_gpu(no_server):
    assert sp.build_plan()["gpu_name"] is None


def test_choosing_an_npu_model_on_a_pc_without_one_says_it_needs_an_npu(running):
    """`gaia init --use-model <FLM>` on a GPU-only PC named no NPU before."""
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    fake = running(SMALL_GPU)
    report = fake.get_system_info

    def no_npu(timeout=None):
        out = report(timeout)
        out["devices"]["amd_npu"] = {"available": False}
        return out

    fake.get_system_info = no_npu
    with pytest.raises(sp.CantRunHere) as raised:
        sp.choose_chat_model(NPU_DEFAULT_MODEL_NAME, acknowledge_no_fit=True)
    assert "Ryzen AI NPU" in str(raised.value)
    assert "not a chat model GAIA knows" not in str(raised.value)


def test_a_download_asked_for_by_name_that_may_not_fit_is_warned_about(running):
    running(SMALL_GPU)
    warnings = sp.extra_model_fit_warnings(
        [LARGE_DEFAULT_MODEL_NAME, DEFAULT_MODEL_NAME]
    )
    assert len(warnings) == 1
    assert "may not fit this PC" in warnings[0]
    assert "asked for it by name" in warnings[0]
    assert sp.extra_model_fit_warnings([]) == []


def test_catalog_carries_lemonades_vision_label_without_trusting_it(flm_box):
    """A model Lemonade labels vision is not auto-trusted, but can be chosen."""
    fake = flm_box()
    listed = fake.list_models

    def with_vision_label(show_all=False):
        data = listed(show_all)["data"]
        for e in data:
            if e["id"] == FLM:
                e["labels"] = ["chat", "vision"]
        return {"data": data}

    fake.list_models = with_vision_label
    plan = sp.build_plan()
    flm = _entry(plan, FLM)
    assert flm["vision_label"] is True and flm["reads_images"] is False
    assert _entry(plan, DEFAULT_EMBEDDING_MODEL)["vision_label"] is False


def test_user_can_choose_untested_vision_labeled_model(running, config_file):
    """A downloaded model Lemonade labels vision can be chosen for images only with
    untested backends on."""
    from gaia.llm.lemonade_client import resolve_default_vision_model, vision_reader

    custom = "My-Custom-VLM-GGUF"
    fake = running(BIG_GPU)
    listed = fake.list_models

    def with_custom(show_all=False):
        data = listed(show_all)["data"]
        data.append(
            {
                "id": custom,
                "downloaded": True,
                "recipe": "llamacpp",
                "labels": ["chat", "vision"],
                "size": 5.0,
            }
        )
        return {"data": data}

    fake.list_models = with_custom
    plan = sp.build_plan()
    entry = _entry(plan, custom)
    assert entry["vision_label"] is True
    assert entry["reads_images"] is False
    assert plan["vision_model"] is None

    # Untested backends off: the untested model is refused.
    with pytest.raises(sp.UnknownModel):
        sp.choose_vision_model(custom)

    # Untested backends on: choosing it succeeds and saves vision_model.
    saved = json.loads(config_file.read_text()) if config_file.exists() else {}
    config_file.write_text(json.dumps({**saved, "experimental_backends": True}))
    sp.choose_vision_model(custom)
    assert sp.build_plan()["vision_model"] == custom
    assert resolve_default_vision_model(custom) == custom
    assert vision_reader(custom, fake) == (custom, None)

    # A model without reads_images, vision role, or vision_label is still rejected.
    with pytest.raises(sp.UnknownModel):
        sp.choose_vision_model(DEFAULT_EMBEDDING_MODEL)


def test_npu_chat_honors_explicit_self_vision_model_only(flm_box, config_file):
    """On NPU, an untested vision-labeled chat model works when explicitly chosen,
    while a different second model still never loads beside the NPU chat model."""
    from gaia.llm.lemonade_client import resolve_default_vision_model

    fake = flm_box()
    listed = fake.list_models

    def with_vision_label(show_all=False):
        data = listed(show_all)["data"]
        for e in data:
            if e["id"] == FLM:
                e["labels"] = ["chat", "vision"]
        return {"data": data}

    fake.list_models = with_vision_label
    saved = json.loads(config_file.read_text()) if config_file.exists() else {}
    config_file.write_text(json.dumps({**saved, "experimental_backends": True}))

    # Default (nothing chosen): untested NPU model is not auto-trusted.
    assert resolve_default_vision_model(FLM) is None

    # Explicitly choosing the NPU chat model itself is honored.
    sp.choose_vision_model(FLM)
    assert resolve_default_vision_model(FLM) == FLM

    # Explicitly choosing a different GPU model still does not load beside NPU chat.
    sp.choose_vision_model(DEFAULT_MODEL_NAME)
    assert resolve_default_vision_model(FLM) is None


def test_a_downloaded_large_model_needs_no_free_disk(running):
    """Qwen4 already on disk stays the pick on a nearly full drive."""
    full_disk = MachineCapacity(memory_gb=96, memory_source="AMD iGPU", disk_free_gb=16)
    running(full_disk, downloaded={LARGE_DEFAULT_MODEL_NAME})
    plan = sp.build_plan()
    assert plan["recommended_model"] == LARGE_DEFAULT_MODEL_NAME
    options = {o["id"]: o for o in plan["options"]}
    assert options[LARGE_DEFAULT_MODEL_NAME]["fits"] is True


def test_an_undownloaded_large_model_still_needs_free_disk(running):
    full_disk = MachineCapacity(memory_gb=96, memory_source="AMD iGPU", disk_free_gb=16)
    running(full_disk)
    plan = sp.build_plan()
    assert plan["recommended_model"] != LARGE_DEFAULT_MODEL_NAME
    options = {o["id"]: o for o in plan["options"]}
    assert "disk" in options[LARGE_DEFAULT_MODEL_NAME]["reason"]


class _CountedLemonade(_FakeLemonade):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.asked = []

    def health_check(self):
        self.asked.append("health")
        return super().health_check()

    def get_system_info(self, timeout=None):
        self.asked.append("system-info")
        return super().get_system_info(timeout)

    def list_models(self, show_all=False):
        self.asked.append(f"models {show_all}")
        return super().list_models(show_all)


def test_a_plan_asks_the_server_for_each_thing_once(monkeypatch):
    """A busy server takes seconds per answer, and every read delays the page."""
    fake = _CountedLemonade(BIG_GPU, downloaded=[LARGE_DEFAULT_MODEL_NAME])
    monkeypatch.setattr(sp, "_client", lambda url: fake)

    plan = sp.build_plan(skip_chat_model=False)
    assert plan["recommended_model"] == LARGE_DEFAULT_MODEL_NAME
    assert sorted(fake.asked) == ["health", "models True", "system-info"]

    # The next plan reads again: a download may have finished in between.
    fake.downloaded.add(DEFAULT_MODEL_NAME)
    again = {m["id"]: m["downloaded"] for m in sp.build_plan()["catalog"]}
    assert again[DEFAULT_MODEL_NAME] is True
