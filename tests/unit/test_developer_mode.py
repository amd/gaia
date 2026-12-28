# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Developer mode: who asks for it, and which chats it runs in."""

import json
from pathlib import Path

import pytest

from gaia import developer_mode
from gaia.config import GaiaConfig

#: Shared with ``tui/internal/ui/developer/gate_test.go`` so the two gates agree.
CASES = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "tui/internal/ui/developer/testdata/developer_models.json"
    ).read_text(encoding="utf-8")
)


@pytest.fixture(autouse=True)
def _private_config(monkeypatch, tmp_path):
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv(developer_mode.ENV_VAR, raising=False)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["model"] or "empty")
def test_only_deepseek_on_fireworks_is_a_developer_model(case):
    assert developer_mode.is_developer_model(case["model"]) is case["developer"]


def test_the_recommended_model_passes_its_own_gate():
    assert developer_mode.is_developer_model(developer_mode.RECOMMENDED_MODEL)


def test_off_until_someone_turns_it_on():
    assert developer_mode.requested() == (False, False)


def test_the_saved_switch_asks_for_it():
    GaiaConfig.save_key("developer_mode", True)
    assert developer_mode.requested() == (True, False)


@pytest.mark.parametrize("value,asked", [("1", True), ("0", False)])
def test_the_environment_wins_and_locks_the_switch(monkeypatch, value, asked):
    GaiaConfig.save_key("developer_mode", not asked)
    monkeypatch.setenv(developer_mode.ENV_VAR, value)
    assert developer_mode.requested() == (asked, True)


def test_a_mistyped_environment_value_is_refused(monkeypatch):
    monkeypatch.setenv(developer_mode.ENV_VAR, "true")
    with pytest.raises(ValueError, match="must be 1 .on. or 0 .off."):
        developer_mode.requested()


def test_a_mistyped_environment_value_is_not_echoed(monkeypatch):
    marker = "SYNTHETIC_MARKER_9f3c7a1b"
    monkeypatch.setenv(developer_mode.ENV_VAR, marker)
    with pytest.raises(ValueError) as excinfo:
        developer_mode.requested()
    message = str(excinfo.value)
    assert marker not in message
    assert "must be 1 (on) or 0 (off)" in message
    assert "Unset it to use the Developer mode switch in Settings." in message


def test_it_runs_on_the_native_agent_with_a_developer_model():
    state = developer_mode.resolve(developer_mode.RECOMMENDED_MODEL, asked=True)
    assert state.active and state.blocked_by == ""


def test_another_model_blocks_it_and_says_so():
    state = developer_mode.resolve("Gemma-4-E4B-it-GGUF", asked=True)
    assert not state.active
    assert state.blocked_by == developer_mode.BLOCKED_BY_MODEL


def test_frozen_launch_requires_an_explicit_engineering_interpreter(monkeypatch):
    monkeypatch.setattr(developer_mode.sys, "frozen", True, raising=False)
    monkeypatch.delenv("GAIA_ENGINEERING_PYTHON", raising=False)
    state = developer_mode.resolve(
        developer_mode.RECOMMENDED_MODEL, "gaiacpp", asked=True
    )
    assert not state.active
    assert state.blocked_by == developer_mode.BLOCKED_BY_HARNESS


def test_switched_off_is_never_active():
    assert not developer_mode.resolve(developer_mode.RECOMMENDED_MODEL).active


def test_the_saved_coder_is_gaia_until_one_is_chosen(monkeypatch, tmp_path):
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    assert developer_mode.saved_coder() == "gaia"


def test_the_saved_coder_is_read_back(monkeypatch, tmp_path):
    from gaia.config import GaiaConfig

    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    GaiaConfig.save_key(developer_mode.CODER_CONFIG_KEY, "claude-code")
    assert developer_mode.saved_coder() == "claude-code"


def test_a_coder_gaia_cannot_run_is_named_not_replaced(monkeypatch, tmp_path):
    from gaia.config import GaiaConfig

    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    with pytest.raises(Exception, match="developer_coder must be one of"):
        GaiaConfig.save_key(developer_mode.CODER_CONFIG_KEY, "cursor")
    (tmp_path / "config.json").write_text('{"developer_coder": "cursor"}')
    with pytest.raises(ValueError, match="gaia, claude-code"):
        developer_mode.saved_coder()


def test_the_coder_models_match_the_terminal_ui_list():
    shared = json.loads(
        (
            Path(__file__).resolve().parents[2]
            / "tui/internal/ui/developer/testdata/coder_models.json"
        ).read_text(encoding="utf-8")
    )
    assert list(developer_mode.CODER_MODELS) == shared
    assert developer_mode.RECOMMENDED_MODEL in developer_mode.CODER_MODELS


def test_unset_repair_route_uses_ultrafast_without_changing_chat():
    fast = "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast"
    standard = "fireworks.deepseek-v4p1-flash-1214"
    assert developer_mode.saved_coder_model() == fast
    assert developer_mode.RECOMMENDED_MODEL == standard
    assert GaiaConfig.load().developer_coder_model is None
    for model in (standard, fast):
        GaiaConfig.save_key("developer_coder_model", model)
        assert developer_mode.saved_coder_model() == model
