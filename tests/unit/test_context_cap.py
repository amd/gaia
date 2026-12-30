# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""``max_context_tokens``: an optional cap on every window GAIA picks itself.

Unset, each model gets its full window where memory allows. Set, it lowers a
local model's automatic window and the window cloud history is fitted to, but
never takes a local model below its floor, and says so when it can't apply.
"""

import json
import logging
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.agents.base import history
from gaia.config import (
    MAX_CONTEXT_TOKENS_MAX,
    MAX_CONTEXT_TOKENS_MIN,
    GaiaConfig,
    GaiaConfigError,
)
from gaia.llm import context_choice
from gaia.llm import lemonade_client as lc
from gaia.llm.lemonade_client import record_cloud_models
from gaia.llm.model_fit import MachineCapacity

CLOUD = "fireworks.deepseek-v4p1-flash"
GEMMA = lc.find_model_requirement(lc.DEFAULT_MODEL_NAME)
QWEN36 = lc.find_model_requirement(lc.RETIRED_LARGE_DEFAULT_MODEL_NAME)
BIG = MachineCapacity(memory_gb=112, memory_source="AMD iGPU", disk_free_gb=None)


def _cloud(window):
    record_cloud_models(
        {
            "data": [
                {
                    "id": CLOUD,
                    "recipe": "cloud",
                    "labels": ["tool-calling"],
                    "context_length": 4096,
                    "max_context_window": window,
                }
            ]
        }
    )


def _cap(tokens):
    GaiaConfig.save_key("max_context_tokens", tokens)


@pytest.fixture(autouse=True)
def cold_cache():
    record_cloud_models({"data": []})
    lc._CAP_BELOW_FLOOR_WARNED.clear()
    yield
    record_cloud_models({"data": []})
    lc._CAP_BELOW_FLOOR_WARNED.clear()


# ── Unset: every model gets its full window ───────────────────────────────


def test_no_cap_by_default():
    assert GaiaConfig.load().max_context_tokens == 0
    assert context_choice.context_cap() is None


def test_unset_gives_local_models_their_native_window():
    assert lc.context_for_capacity(GEMMA, BIG) == 131072
    assert lc.context_for_capacity(QWEN36, BIG) == 262144


def test_unset_gives_cloud_history_the_providers_whole_window():
    _cloud(10_000_000)
    assert history.cloud_context_window(CLOUD) == 10_000_000


# ── Set: local and cloud are both capped ──────────────────────────────────


def test_cap_lowers_the_local_automatic_window():
    _cap(98304)
    assert lc.context_for_capacity(QWEN36, BIG) == 98304
    assert lc.context_for_capacity(GEMMA, BIG) == 98304


def test_cap_above_the_native_window_changes_nothing():
    _cap(1048576)
    assert lc.context_for_capacity(GEMMA, BIG) == 131072


def test_cap_still_leaves_a_small_machine_at_what_fits():
    _cap(1048576)
    small = MachineCapacity(memory_gb=32, memory_source="AMD GPU", disk_free_gb=None)
    assert lc.context_for_capacity(QWEN36, small) < 1048576


@pytest.mark.parametrize("listed", [32768, 1048576, 10_000_000])
def test_cap_limits_cloud_history(listed):
    _cap(131072)
    _cloud(listed)
    assert history.cloud_context_window(CLOUD) == min(listed, 131072)
    assert history.relayed_history_budget(CLOUD, "hi", cloud=True) <= 131072 // 2


def test_cap_limits_a_cloud_model_the_catalogue_lists_no_window_for():
    _cap(65536)
    _cloud(None)
    assert history.cloud_context_window(CLOUD) == 65536


def test_cap_limits_claude():
    from gaia.llm.providers.claude import CLAUDE_CTX_SIZE

    _cap(65536)
    assert history.model_context_window("claude-x", claude=True) == 65536
    _cap(0)
    assert history.model_context_window("claude-x", claude=True) == CLAUDE_CTX_SIZE


def test_the_settings_range_reports_the_capped_automatic_size():
    _cap(98304)
    span = context_choice.context_range(lc.RETIRED_LARGE_DEFAULT_MODEL_NAME, BIG)
    assert span["automatic"] == 98304 and span["cap"] == 98304
    # A size chosen for one model still wins, so larger ones stay on offer.
    assert span["max_fit"] == 262144 and 262144 in span["options"]


# ── A model GAIA has no MODELS entry for ──────────────────────────────────

UNKNOWN = "Mystery-GGUF"


@pytest.fixture
def plain_load(monkeypatch):
    """Resolve a window as the full model server would, with no override."""
    monkeypatch.delenv("GAIA_CTX_SIZE", raising=False)
    monkeypatch.setattr(lc, "full_model_server_on", lambda: True)
    monkeypatch.setattr(lc, "_chosen_ctx_size", lambda model, url: None)


def test_unset_leaves_an_unregistered_model_at_the_flat_default(plain_load):
    assert lc.find_model_requirement(UNKNOWN) is None
    assert lc.resolve_ctx_size(UNKNOWN) == lc.GPU_CTX_SIZE


@pytest.mark.parametrize(
    "cap, expected", [(49152, 49152), (32768, 32768), (1048576, lc.GPU_CTX_SIZE)]
)
def test_cap_lowers_an_unregistered_model(plain_load, cap, expected):
    _cap(cap)
    assert lc.resolve_ctx_size(UNKNOWN) == expected


def test_cap_below_32k_leaves_an_unregistered_model_at_32k(plain_load):
    _cap(16384)
    assert lc.resolve_ctx_size(UNKNOWN) == context_choice.UNREGISTERED_MIN_CTX


def test_cap_lowers_an_unregistered_npu_model(plain_load, monkeypatch):
    monkeypatch.setattr(lc, "runs_on_npu", lambda model: True)
    _cap(16384)
    assert (
        lc.resolve_ctx_size("some-unknown-FLM") == context_choice.UNREGISTERED_MIN_CTX
    )


def test_the_settings_range_caps_an_unregistered_model():
    span = context_choice.context_range(UNKNOWN, BIG, trained_max=262144)
    assert span["automatic"] == lc.GPU_CTX_SIZE and span["cap"] is None
    _cap(49152)
    span = context_choice.context_range(UNKNOWN, BIG, trained_max=262144)
    assert span["automatic"] == 49152 and span["cap"] == 49152
    # A size chosen for one model still wins, so larger ones stay on offer.
    assert span["max_fit"] == 262144 and 262144 in span["options"]
    _cap(16384)
    span = context_choice.context_range(UNKNOWN, BIG, trained_max=262144)
    assert span["automatic"] == context_choice.UNREGISTERED_MIN_CTX


# ── Below a model's floor: the floor, said out loud ───────────────────────


def test_cap_below_the_floor_keeps_the_floor():
    _cap(16384)
    assert lc.context_for_capacity(GEMMA, BIG) == GEMMA.min_ctx_size


def test_cap_below_the_floor_is_explained():
    note = context_choice.cap_below_floor(16384, 65536, "Gemma 4 E4B")
    assert "16,384" in note and "65,536" in note and "Gemma 4 E4B" in note
    assert context_choice.cap_below_floor(65536, 65536, "Gemma 4 E4B") is None
    assert context_choice.cap_below_floor(None, 65536, "Gemma 4 E4B") is None


def test_a_load_below_the_floor_warns_once(monkeypatch, caplog):
    _cap(16384)
    monkeypatch.setattr(lc, "_model_ctx_size", lambda req, url: req.min_ctx_size)
    monkeypatch.setattr(lc, "fit_ctx_to_free_memory", lambda m, ctx, url, **_: ctx)
    with caplog.at_level(logging.WARNING):
        assert lc.resolve_ctx_size(lc.DEFAULT_MODEL_NAME) == 65536
        lc.resolve_ctx_size(lc.DEFAULT_MODEL_NAME)
    warned = [r for r in caplog.records if "smallest window" in r.getMessage()]
    assert len(warned) == 1


def test_describe_cap_names_the_models_that_keep_their_floor():
    lines = context_choice.describe_cap(16384)
    assert any("Gemma 4 E4B (Multimodal) at 65,536" in line for line in lines)
    assert context_choice.describe_cap(0) == [
        "No cap: each model gets its full window where memory allows."
    ]


# ── Invalid values are refused, never guessed at ──────────────────────────


@pytest.mark.parametrize(
    "value",
    ["abc", "-5", "1.5", "true", "4096", str(MAX_CONTEXT_TOKENS_MAX + 1)],
)
def test_invalid_values_are_refused(value):
    with pytest.raises(GaiaConfigError):
        GaiaConfig().set("max_context_tokens", value)


@pytest.mark.parametrize(
    "value", ["0", str(MAX_CONTEXT_TOKENS_MIN), "131072", str(MAX_CONTEXT_TOKENS_MAX)]
)
def test_valid_values_are_kept(value):
    cfg = GaiaConfig()
    cfg.set("max_context_tokens", value)
    assert cfg.max_context_tokens == int(value)


@pytest.mark.parametrize("value", [5, -1, "131072", True, 10**12])
def test_a_bad_value_in_the_file_fails_loudly(value):
    from gaia import config as config_mod

    config_mod.GAIA_CONFIG_FILE.write_text(
        json.dumps({"max_context_tokens": value}), encoding="utf-8"
    )
    with pytest.raises(GaiaConfigError, match="max_context_tokens"):
        GaiaConfig.load()


# ── gaia config set ───────────────────────────────────────────────────────


def _gaia(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["gaia"] + argv)
    from gaia.cli import main

    main()


def test_cli_set_below_the_floor_says_which_models_keep_it(monkeypatch, capsys):
    _gaia(["config", "set", "max_context_tokens", "16384"], monkeypatch)
    out = capsys.readouterr().out
    assert "max_context_tokens = 16384" in out
    assert "Gemma 4 E4B (Multimodal) at 65,536" in out
    assert GaiaConfig.load().max_context_tokens == 16384


def test_cli_set_zero_removes_the_cap(monkeypatch, capsys):
    _cap(65536)
    _gaia(["config", "set", "max_context_tokens", "0"], monkeypatch)
    assert "No cap" in capsys.readouterr().out
    assert context_choice.context_cap() is None


@pytest.mark.parametrize("value", ["-1", "lots", "100"])
def test_cli_refuses_an_invalid_cap(value, monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        _gaia(["config", "set", "max_context_tokens", value], monkeypatch)
    assert exc.value.code != 0
    assert "max_context_tokens" in capsys.readouterr().err
    assert GaiaConfig.load().max_context_tokens == 0


# ── Agent UI ──────────────────────────────────────────────────────────────


@pytest.fixture
def ui():
    from gaia.ui.routers import providers

    app = FastAPI()
    app.include_router(providers.router)
    return TestClient(app)


def test_ui_reads_no_cap_by_default(ui):
    body = ui.get("/api/providers/context-cap").json()
    assert body["max_context_tokens"] is None and body["note"] is None
    assert body["min"] == MAX_CONTEXT_TOKENS_MIN


def test_ui_saves_a_cap_and_says_when_the_model_keeps_its_floor(ui):
    resp = ui.put(
        "/api/providers/context-cap",
        json={"max_context_tokens": 16384, "model": lc.DEFAULT_MODEL_NAME},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["max_context_tokens"] == 16384
    assert "65,536" in body["note"]
    assert GaiaConfig.load().max_context_tokens == 16384


def test_ui_null_removes_the_cap(ui):
    _cap(65536)
    body = ui.put("/api/providers/context-cap", json={"max_context_tokens": None})
    assert body.json()["max_context_tokens"] is None


def test_ui_names_no_floor_for_a_cloud_model(ui):
    _cap(16384)
    body = ui.get("/api/providers/context-cap", params={"model": CLOUD}).json()
    assert body["max_context_tokens"] == 16384 and body["note"] is None


def test_ui_says_when_an_unregistered_model_keeps_32k(ui):
    _cap(16384)
    body = ui.get("/api/providers/context-cap", params={"model": UNKNOWN}).json()
    assert "16,384" in body["note"] and "32,768" in body["note"]
    _cap(49152)
    body = ui.get("/api/providers/context-cap", params={"model": UNKNOWN}).json()
    assert body["note"] is None


def test_reply_limit_independent_per_model_and_persistent(ui, monkeypatch):
    monkeypatch.delenv("GAIA_MAX_TOKENS", raising=False)
    url = "/api/providers/reply-limit"
    read = "/api/providers/context-cap"
    _cap(262144)
    before = ui.get(read, params={"model": CLOUD}).json()
    assert before["reply_limit"] is None and not before["reply_limit_locked"]
    saved = ui.put(url, json={"model": CLOUD, "reply_limit": 65536})
    assert saved.status_code == 200
    assert saved.json()["reply_limit"] == 65536
    assert GaiaConfig.load().reply_token_limits == {CLOUD: 65536}
    assert ui.get(read, params={"model": CLOUD.upper()}).json()["reply_limit"] == 65536
    assert ui.get(read, params={"model": "other"}).json()["reply_limit"] is None
    ui.put(url, json={"model": "other", "reply_limit": 8192}).raise_for_status()
    clear = ui.put(url, json={"model": CLOUD, "reply_limit": None})
    assert clear.json()["reply_limit"] is None
    assert GaiaConfig.load().reply_token_limits == {"other": 8192}
    assert GaiaConfig.load().max_context_tokens == 262144


def test_hybrid_uses_the_limit_of_each_serving_model(ui):
    model = " Hybrid "
    view = ui.get("/api/providers/context-cap", params={"model": model}).json()
    assert "max_context_tokens" in view
    assert "reply_limit" not in view and "reply_limit_locked" not in view
    result = ui.put(
        "/api/providers/reply-limit", json={"model": model, "reply_limit": 32768}
    )
    assert result.status_code == 422
    assert "each model" in result.json()["detail"]
    assert not GaiaConfig.load().reply_token_limits


def test_locked_reply_limit_is_visible_and_cannot_be_overwritten(ui, monkeypatch):
    monkeypatch.setenv("GAIA_MAX_TOKENS", "5000")
    view = ui.get("/api/providers/context-cap", params={"model": CLOUD}).json()
    assert view["reply_limit_locked"] and view["reply_limit"] == 5000
    result = ui.put(
        "/api/providers/reply-limit", json={"model": CLOUD, "reply_limit": 8192}
    )
    assert result.status_code == 409
    assert not GaiaConfig.load().reply_token_limits


@pytest.mark.parametrize("value", [-1, 0, 1.2, True, "8192", 2**31])
def test_reply_limit_rejects_invalid_values(ui, value):
    url = "/api/providers/reply-limit"
    assert ui.put(url, json={"model": CLOUD, "reply_limit": value}).status_code == 422
    assert ui.put(url, json={"model": CLOUD}).status_code == 422
    assert ui.put(url, json={"model": " ", "reply_limit": None}).status_code == 422
    assert not GaiaConfig.load().reply_token_limits


@pytest.mark.parametrize("value", [-5, 100, MAX_CONTEXT_TOKENS_MAX + 1])
def test_ui_refuses_an_invalid_cap(ui, value):
    resp = ui.put("/api/providers/context-cap", json={"max_context_tokens": value})
    assert resp.status_code == 422
    assert "max_context_tokens" in resp.json()["detail"]
    assert GaiaConfig.load().max_context_tokens == 0
