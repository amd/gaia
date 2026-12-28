# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check the shared automatic cases against the model saved for a real chat."""

import json
from pathlib import Path

import pytest

from gaia import config
from gaia import harness_modes as hm

CASES = Path(__file__).parents[1] / "fixtures" / "harness_auto_cases.json"
CLOUD = ("claude-sonnet-5", "fireworks.deepseek-v4p1-flash-1214", "fireworks.x")
LOCAL = ("some-unlisted-model", "user.Qwen3.5-2B-Text-GGUF")


@pytest.fixture(autouse=True)
def small_pc(mock_home, monkeypatch):
    monkeypatch.setattr(config, "GAIA_CONFIG_FILE", mock_home / "config.json")
    monkeypatch.setenv(hm.RAM_ENV, "16")
    monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)


@pytest.mark.parametrize("model", CLOUD + LOCAL)
def test_automatic_matches_the_saved_chat_model(model):
    # The Go test receives the cloud bit. Here the actual model ID must decide it.
    config.GaiaConfig.save_keys({"run_mode": "local", "last_model": model})
    setup = hm.current()
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    rows = {c["ram_gb"]: c for c in cases if c["model"] == model}
    assert set(rows) == {None, 16, 24, 32, 64}
    case = rows[16]
    assert case["cloud"] == hm.runs_in_the_cloud("local", model) == (model in CLOUD)
    assert setup.auto
    assert case["mode"] == setup.mode == ("full" if model in CLOUD else "light")
    assert case["why"] == setup.auto_reason == ("cloud" if model in CLOUD else "ram")
    assert case["off"] == [part for part in hm.PARTS if not setup.on(part)]
    assert case["model_off"] == list(setup.model_off)
    assert case["gaiacpp_flags"] == list(hm.gaiacpp_flags(setup))
    if model in CLOUD:
        assert setup.is_full and not setup.model_off and not hm.gaiacpp_flags(setup)


@pytest.mark.parametrize("model", CLOUD)
def test_a_cloud_model_respects_an_explicit_size_or_part(model):
    config.GaiaConfig.save_keys({"last_model": model, "harness_mode": "light"})
    setup = hm.current()
    assert not setup.auto and setup.mode == "light" and not setup.on("memory")

    config.GaiaConfig.save_keys(
        {"harness_mode": "auto", "harness_parts": {"memory": False}}
    )
    setup = hm.current()
    assert setup.auto and setup.mode == "full" and not setup.on("memory")
    assert hm.gaiacpp_flags(setup) == (hm.GAIACPP_DECIDED_FLAG, "--no-memory")
