# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which tools a chat model is offered, from the model limits table."""

import ast
import inspect
import sys
import textwrap

import pytest

import gaia.config
from gaia import harness_modes
from gaia.agents.base.offered_tools import (
    FULL,
    PART_LABELS,
    SMALL_MODEL_WITHHELD,
    SPEECH_OUTPUT_TOOLS,
    ModelFeatures,
    features_for_model,
    platform_withheld_prompt,
    platform_withheld_tools,
    withheld_features_prompt,
    withheld_tools,
)
from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_NAME,
    LARGE_DEFAULT_MODEL_NAME,
    NPU_DEFAULT_MODEL_NAME,
)

SMALL = ModelFeatures(not_offered=frozenset({"pictures", "email"}), small=True)


@pytest.fixture(autouse=True)
def config_file(tmp_path, monkeypatch):
    """What a model is offered depends on this PC's RAM and the saved features."""
    path = tmp_path / "config.json"
    monkeypatch.setattr(gaia.config, "GAIA_CONFIG_FILE", path)
    monkeypatch.setenv(harness_modes.RAM_ENV, "64")
    return path


def test_gemma_is_offered_the_same_on_the_gpu_and_the_npu():
    assert features_for_model(DEFAULT_MODEL_NAME) == SMALL
    assert features_for_model(NPU_DEFAULT_MODEL_NAME) == SMALL


@pytest.mark.parametrize(
    "model_id", [LARGE_DEFAULT_MODEL_NAME, "some-model-gaia-does-not-list", None]
)
def test_larger_and_unlisted_models_get_every_feature(model_id):
    assert features_for_model(model_id) == FULL


def test_every_part_has_a_label_to_tell_the_user():
    """No part is off without the model being told to say so."""
    parts = {p for p in harness_modes.PARTS if "gaiapy" in harness_modes.APPLIES_TO[p]}
    # The model server's size changes no feature.
    assert parts - {"full_model_server"} == set(PART_LABELS)


def test_a_choice_is_respected_on_a_small_model(config_file):
    gaia.config.GaiaConfig.save_keys({"harness_mode": "full"})
    assert features_for_model(DEFAULT_MODEL_NAME) == ModelFeatures(small=True)
    # Still a short prompt, and nothing said to be missing on this model but the extras.
    block = withheld_features_prompt(features_for_model(DEFAULT_MODEL_NAME))
    assert PART_LABELS["pictures"] not in block and "TURNED OFF" not in block


@pytest.mark.parametrize("model", [LARGE_DEFAULT_MODEL_NAME, DEFAULT_MODEL_NAME])
@pytest.mark.parametrize("size", ["auto", *harness_modes.MODES])
def test_every_part_that_is_off_is_told_to_the_model(config_file, size, model):
    if size != "auto":
        gaia.config.GaiaConfig.save_keys({"harness_mode": size})
    setup = harness_modes.current(model)
    block = withheld_features_prompt(features_for_model(model))
    for part, label in PART_LABELS.items():
        if not setup.on(part):
            assert label in block, f"{part} is off at {size} without a message"


def test_a_part_the_user_turned_off_is_not_blamed_on_the_model(config_file):
    gaia.config.GaiaConfig.save_keys({"harness_parts": {"web": False}})
    features = features_for_model(LARGE_DEFAULT_MODEL_NAME)
    assert features.turned_off == {"web"} and not features.offers("web")
    block = withheld_features_prompt(features)
    assert "**TURNED OFF:**" in block and PART_LABELS["web"] in block
    assert (
        "Settings › Abilities › Features" in block and "NOT ON THIS MODEL" not in block
    )


def test_a_full_model_is_told_of_no_missing_feature():
    assert withheld_features_prompt(FULL) == ""


def test_a_small_model_is_told_what_it_lacks_and_to_say_so():
    block = withheld_features_prompt(SMALL)
    assert "The model in use isn't offered" in block
    for part in ("pictures", "email"):
        assert PART_LABELS[part] in block
    assert "scratchpad tables" in block and "skill library" in block
    assert "larger model" in block and "shell" in block


def test_full_withholds_nothing_and_small_withholds_its_parts_tools():
    assert withheld_tools(FULL) == frozenset()
    withheld = withheld_tools(SMALL)
    assert SMALL_MODEL_WITHHELD < withheld
    assert {
        "generate_image",
        "read_email",
        "calendar/create_calendar_event",
    } <= withheld


def test_a_small_model_keeps_every_memory_tool():
    """Withheld, "forget everything you know about me" runs no tool and the model
    claims memory was cleared while every fact stays on disk (#10933)."""
    memory_tools = {
        "remember",
        "recall",
        "update_memory",
        "forget",
        "forget_everything",
    }
    assert not withheld_tools(SMALL) & memory_tools


def test_the_email_part_names_every_email_tool():
    """A tool missed here stays on a small model that was meant to have no email."""
    from gaia.agents.tools import email_tools

    source = inspect.getsource(email_tools.EmailToolsMixin.register_email_tools)
    tree = ast.parse(textwrap.dedent(source))
    registered = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any("tool" in ast.unparse(d) for d in node.decorator_list)
    }
    assert registered, "found no @tool functions in register_email_tools"
    patterns = harness_modes.gaiapy_part_patterns("email")
    assert registered == {t for t in patterns if "/" not in t}


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_a_proven_platform_withholds_no_speech_tool(platform, monkeypatch):
    assert gaia.config.speech_output_unproven_reason(platform) is None
    monkeypatch.setattr(gaia.config, "_current_platform", lambda: platform)
    assert platform_withheld_tools() == {}
    assert platform_withheld_prompt() == ""


def test_a_mac_withholds_the_speech_tools_saying_why(monkeypatch):
    reason = gaia.config.speech_output_unproven_reason("darwin")
    assert "aren't offered on macOS" in reason
    assert "Windows and Linux" in reason and "issues/8831" in reason
    monkeypatch.setattr(gaia.config, "_current_platform", lambda: "darwin")
    assert platform_withheld_tools() == dict.fromkeys(SPEECH_OUTPUT_TOOLS, reason)


def test_a_mac_tells_the_model_speech_is_off_and_not_to_improvise_it(monkeypatch):
    monkeypatch.setattr(gaia.config, "_current_platform", lambda: "darwin")
    block = platform_withheld_prompt()
    # The reason the user is to be given, with where to follow the fix.
    assert gaia.config.speech_output_unproven_reason("darwin") in block
    assert "read aloud" in block and "dictate" in block
    assert "reply with that and stop" in block
    for banned in ("shell commands", "installs", "downloads", "other tools"):
        assert banned in block
    assert block.startswith("\n**") and block.endswith("\n")


@pytest.mark.speech_platform_gate
def test_this_machine_is_judged_by_its_real_platform():
    proven = sys.platform in gaia.config.GaiaConfig.TESTED_SPEECH_OUTPUT_PLATFORMS
    assert (gaia.config.speech_output_unproven_reason() is None) == proven


def test_a_claude_chat_gets_every_part_on_a_small_pc(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "16")
    features = features_for_model("claude-opus-5-6")
    assert not withheld_tools(features)
    assert not withheld_features_prompt(features)
