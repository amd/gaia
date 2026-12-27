# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Settings › Abilities on the Python agent: parts that are off are not built or offered."""

import pytest
from gaia_reference.agent import GaiaAgent, GaiaAgentConfig
from registry_isolation import isolated_registry

import gaia.config as config_mod
from gaia.agents.base.memory import MEMORY_UNAVAILABLE_TURNED_OFF
from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin
from gaia.config import GaiaConfig


@pytest.fixture(autouse=True)
def _own_config(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.delenv("GAIA_MEMORY_DISABLED", raising=False)
    monkeypatch.setattr(
        BrowserUseToolsMixin, "_pane_at_startup", lambda self: (True, True)
    )


def _build(mode, parts=None):
    GaiaConfig.save_keys({"harness_mode": mode, "harness_parts": parts or {}})
    with isolated_registry():
        agent = GaiaAgent(config=GaiaAgentConfig(silent_mode=True, dynamic_tools=False))
        offered = set(agent.get_tools_info())
    return agent, offered


def test_light_withholds_documents_skills_and_media_but_keeps_the_core():
    agent, offered = _build("light")
    for tool in (
        "query_documents",
        "index_document",
        "load_skill",
        "generate_music",
        "dictate_document",
        "analyze_image",
    ):
        assert tool not in offered, tool
    for tool in (
        "read_file",
        "write_file",
        "run_shell_command",
        "search_web",
        "fetch_page",
    ):
        assert tool in offered, tool
    assert "query_documents" in agent.features_withheld


def test_light_never_starts_memory_and_says_where_to_turn_it_on():
    agent, _ = _build("light")
    assert agent._memory_store is None
    assert agent._memory_unavailable_reason == MEMORY_UNAVAILABLE_TURNED_OFF
    assert "Settings › Abilities" in agent.memory_unavailable_message()


def test_light_turns_off_skill_discovery_and_media_setup():
    agent, _ = _build("light")
    assert not agent.config.skill_discovery and not agent.config.dynamic_skills
    assert (
        not agent.config.enable_sd_tools
        and not agent.config.enable_audio_generation_tools
    )
    assert agent._learned_skills_enabled is False


def test_web_off_withholds_only_the_web():
    agent, offered = _build("full", {"web": False})
    assert "search_web" not in offered and "fetch_page" not in offered
    assert "query_documents" in offered and "load_skill" in offered
    assert not agent.config.enable_browser


def test_full_withholds_nothing():
    agent, _ = _build("full")
    assert agent.features_withheld == []


def test_light_has_a_shorter_prompt_than_full():
    full, _ = _build("full")
    light, _ = _build("light")
    assert len(light.system_prompt) < 0.8 * len(full.system_prompt)


def test_image_reading_off_withholds_only_the_image_tools():
    agent, offered = _build("full", {"image_reading": False})
    assert "analyze_image" not in offered
    assert "answer_question_about_image" not in offered
    assert "query_documents" in offered and "generate_music" in offered


def test_a_small_pc_builds_the_light_agent_without_anyone_choosing(
    monkeypatch, shipped_model_limits
):
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "16")
    with isolated_registry():
        agent = GaiaAgent(config=GaiaAgentConfig(silent_mode=True, dynamic_tools=False))
        offered = set(agent.get_tools_info())
    assert agent.features.auto and agent.features.mode == "light"
    assert agent._memory_store is None and "query_documents" not in offered
