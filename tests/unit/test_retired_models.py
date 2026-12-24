# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A saved cloud model its provider is removing moves to its replacement."""

import json
import re
from pathlib import Path

import pytest

from gaia import developer_mode
from gaia.config import GaiaConfig
from gaia.llm import pricing
from gaia.llm.fireworks_known_models import offered_models
from gaia.llm.recommended_models import RECOMMENDED_MODELS
from gaia.llm.retired_models import (
    RETIRED_MODELS,
    WITHDRAWN_FIREWORKS_MODELS,
    replacement,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
OLD = "fireworks.deepseek-v4p1-flash"
NEW = "fireworks.deepseek-v4p1-flash-1214"
LEAVING = {*RETIRED_MODELS, *(f"fireworks.{m}" for m in WITHDRAWN_FIREWORKS_MODELS)}


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    return tmp_path / "config.json"


def test_nothing_gaia_picks_or_offers_is_leaving():
    workflow = (REPO_ROOT / ".github/workflows/eval_swebench.yml").read_text(
        encoding="utf-8"
    )
    picked = {
        *(r.id for r in RECOMMENDED_MODELS),
        developer_mode.RECOMMENDED_MODEL,
        *developer_mode.CODER_MODELS,
        *(f"fireworks.{m}" for m in developer_mode.DEVELOPER_MODELS),
        *(f"fireworks.{m}" for m in offered_models()),
        re.search(r"^  SWE_MODEL: (\S+)", workflow, re.M)[1],
    }
    assert not picked & LEAVING
    assert NEW in picked and NEW.partition(".")[2] in offered_models()


def test_a_leaving_model_keeps_its_price_for_old_chats():
    assert all(pricing.rate_card(model) for model in LEAVING)
    assert pricing.rate_card(NEW) == (0.15, 0.003, 0.60)


@pytest.mark.parametrize(
    "saved", [OLD, "fireworks.accounts/fireworks/models/deepseek-v4p1-flash"]
)
def test_either_spelling_moves(saved):
    assert replacement(saved) == NEW


@pytest.mark.parametrize(
    "other",
    [
        "",
        NEW,
        "amd.DeepSeek-V4.1-Flash",
        "openrouter.deepseek-v4p1-flash",
        "fireworks.accounts/someone/models/deepseek-v4p1-flash",
    ],
)
def test_other_models_are_left_alone(other):
    assert replacement(other) == other


def test_every_saved_choice_moves_once_and_nothing_else_changes(config_file):
    saved = {
        "default_model": OLD,
        "last_model": OLD,
        "last_provider": "fireworks",
        "developer_coder_model": OLD,
        "hybrid_strong_model": OLD,
        "run_profiles": {"cloud": {"chat": OLD}, "local": {"chat": "Gemma"}},
        "thinking_levels": {OLD: "high"},
        "unknown_to_this_version": 1,
    }
    config_file.write_text(json.dumps(saved), encoding="utf-8")

    cfg = GaiaConfig.load()
    assert (cfg.last_model, cfg.default_model) == (NEW, NEW)
    assert OLD in config_file.read_text(encoding="utf-8").split(NEW)[0]

    assert GaiaConfig.move_retired_models() == [(OLD, NEW)]
    after = json.loads(config_file.read_text(encoding="utf-8"))
    assert after == json.loads(json.dumps(saved).replace(OLD, NEW))
    assert GaiaConfig.move_retired_models() == []


def test_a_setting_already_saved_for_the_replacement_wins(config_file):
    config_file.write_text(
        json.dumps({"context_sizes": {OLD: 32768, NEW: 65536}}), encoding="utf-8"
    )
    GaiaConfig.move_retired_models()
    assert json.loads(config_file.read_text(encoding="utf-8")) == {
        "context_sizes": {NEW: 65536}
    }


def test_no_config_file_is_not_created(config_file):
    assert GaiaConfig.move_retired_models() == []
    assert not config_file.exists()


@pytest.mark.parametrize(
    "path, start",
    [
        ("tui/internal/lemonade/retired.go", "RetiredModels = map[string]string{"),
        ("cpp/agents/gaiacpp/gaia_setup.cpp", "kRetiredModels[] = {"),
    ],
)
def test_the_other_programs_hold_the_same_table(path, start):
    text = (REPO_ROOT / path).read_text(encoding="utf-8")
    body = text[text.index(start) + len(start) :]
    body = body[: re.search(r"^\};?$", body, re.M).start()]
    assert dict(re.findall(r'"([^"]+)"\s*[:,]\s*"([^"]+)"', body)) == RETIRED_MODELS
