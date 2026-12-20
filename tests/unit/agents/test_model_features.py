# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which features each model tier gets — the table, not an agent."""

import sys
from dataclasses import fields

import pytest

import gaia.config
from gaia.agents.base.model_features import (
    COMPACT,
    FEATURE_LABELS,
    FEATURE_TOOLS,
    FULL,
    SPEECH_OUTPUT_TOOLS,
    TIER_ENV,
    TIERS,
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
    MODELS,
    NPU_DEFAULT_MODEL_NAME,
)


@pytest.fixture(autouse=True)
def _follow_the_model(monkeypatch):
    monkeypatch.delenv(TIER_ENV, raising=False)


def test_gemma_gets_the_same_compact_tier_on_the_gpu_and_the_npu():
    assert features_for_model(DEFAULT_MODEL_NAME) is COMPACT
    assert features_for_model(NPU_DEFAULT_MODEL_NAME) is COMPACT


@pytest.mark.parametrize(
    "model_id", [LARGE_DEFAULT_MODEL_NAME, "some-model-gaia-does-not-list", None]
)
def test_larger_and_unlisted_models_get_every_feature(model_id):
    assert features_for_model(model_id) is FULL


def test_the_env_forces_a_tier_for_any_model(monkeypatch):
    monkeypatch.setenv(TIER_ENV, "full")
    assert features_for_model(DEFAULT_MODEL_NAME) is FULL
    monkeypatch.setenv(TIER_ENV, "Compact")
    assert features_for_model(LARGE_DEFAULT_MODEL_NAME) is COMPACT


def test_an_unknown_env_tier_fails_loudly(monkeypatch):
    monkeypatch.setenv(TIER_ENV, "tiny")
    with pytest.raises(ValueError, match="GAIA_FEATURE_TIER='tiny'"):
        features_for_model(DEFAULT_MODEL_NAME)


def test_every_listed_model_names_a_real_tier():
    bad = {k: m.feature_tier for k, m in MODELS.items() if m.feature_tier not in TIERS}
    assert not bad


def test_computer_use_is_a_full_tier_feature_with_every_computer_tool():
    from gaia.computer.names import ALL_TOOLS

    assert FULL.computer_use and not COMPACT.computer_use
    assert "controlling desktop apps" in withheld_features_prompt(COMPACT)
    assert FEATURE_TOOLS["computer_use"] == frozenset(ALL_TOOLS)
    assert frozenset(ALL_TOOLS) <= withheld_tools(COMPACT)
    assert not frozenset(ALL_TOOLS) & withheld_tools(FULL)


def test_every_feature_names_its_tools():
    assert set(FEATURE_TOOLS) == {f.name for f in fields(ModelFeatures)}


def test_every_feature_has_a_label_to_tell_the_user():
    assert set(FEATURE_LABELS) == {f.name for f in fields(ModelFeatures)}


def test_a_full_model_is_told_of_no_missing_feature():
    assert withheld_features_prompt(FULL) == ""


def test_a_compact_model_is_told_what_it_lacks_and_to_say_so():
    block = withheld_features_prompt(COMPACT)
    assert "The model in use isn't offered" in block
    for label in FEATURE_LABELS.values():
        assert label in block
    assert "larger model" in block
    assert "shell" in block


def test_full_withholds_nothing_and_compact_withholds_every_feature_tool():
    assert withheld_tools(FULL) == frozenset()
    assert withheld_tools(COMPACT) == frozenset().union(*FEATURE_TOOLS.values())


def test_compact_keeps_every_memory_tool():
    """Withheld, "forget everything you know about me" runs no tool and the model
    claims memory was cleared while every fact stays on disk (#10933)."""
    memory_tools = {
        "remember",
        "recall",
        "update_memory",
        "forget",
        "forget_everything",
    }
    assert not withheld_tools(COMPACT) & memory_tools


def test_the_email_feature_names_every_email_tool():
    """A tool missed here stays on a compact model that was meant to have no email."""
    import ast
    import inspect
    import textwrap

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
    assert registered == {t for t in FEATURE_TOOLS["email"] if "/" not in t}


def test_compact_withholds_every_registered_email_tool():
    assert FEATURE_TOOLS["email"] == frozenset(
        {
            "check_mailbox_access",
            "list_inbox",
            "search_email",
            "read_email",
            "list_mail_folders",
            "get_thread",
            "list_connected_mailboxes",
            "list_waiting_on_you",
            "send-email/list_drafts",
            "send-email/create_draft",
            "send-email/update_draft",
            "send-email/discard_draft",
            "send-email/send_draft",
            "send-email/send_now",
            "send-email/reply_to_message",
            "send-email/forward_message",
        }
    )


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


def test_a_saved_tier_is_used_when_the_environment_names_none(monkeypatch, tmp_path):
    from gaia.agents.base import model_features
    from gaia.config import GaiaConfig

    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv(model_features.TIER_ENV, raising=False)
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
    assert model_features.tier_override() == ("", False)
    GaiaConfig.save_key(model_features.TIER_CONFIG_KEY, "full")
    # A saved tier is a developer-mode setting: off, it changes nothing.
    assert model_features.tier_override() == ("", False)
    GaiaConfig.save_key("developer_mode", True)
    assert model_features.tier_override() == ("full", False)
    assert (
        model_features.features_for_model("Gemma-4-E4B-it-GGUF") is model_features.FULL
    )
    monkeypatch.setenv(model_features.TIER_ENV, "compact")
    assert model_features.tier_override() == ("compact", True)


def test_a_saved_tier_gaia_does_not_have_is_named_not_ignored(monkeypatch, tmp_path):
    import pytest

    from gaia.agents.base import model_features
    from gaia.config import GaiaConfig

    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv(model_features.TIER_ENV, raising=False)
    with pytest.raises(Exception, match="feature_tier must be one of"):
        GaiaConfig.save_key(model_features.TIER_CONFIG_KEY, "huge")
    (tmp_path / "config.json").write_text(
        '{"feature_tier": "huge", "developer_mode": true}'
    )
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
    with pytest.raises(ValueError, match="feature_tier in ~/.gaia/config.json"):
        model_features.features_for_model("Gemma-4-E4B-it-GGUF")
