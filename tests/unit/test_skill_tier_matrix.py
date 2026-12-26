# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which hub skills a full and a small ("compact") model can run.

A small model (Gemma-4-E4B, the default on most PCs) is not offered some
tools, so a skill that needs one cannot load there. That is a product decision,
so the outcome is pinned here: a change to the model limits, or a skill gaining a withheld
tool, shows up as a failing diff instead of a skill quietly vanishing for most
users. The agent half checks the catalogue hides those skills and ``load_skill``
refuses them with a message the model can relay.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from gaia.agents.base.agent import _skill_tool_names
from gaia.agents.base.offered_tools import (
    FULL,
    features_for_model,
    withheld_tools,
)
from gaia.skills import parse_skill_file
from gaia.skills.errors import SkillUnavailableError
from gaia.skills.manager import SkillManager

COMPACT = features_for_model("Gemma-4-E4B-it-GGUF")
TIERS = {"full": FULL, "compact": COMPACT}

REPO_ROOT = Path(__file__).resolve().parents[2]
HUB_SKILLS = REPO_ROOT / "hub" / "skills"
SKILL_DIRS = sorted(d for d in HUB_SKILLS.iterdir() if (d / "SKILL.md").is_file())

#: Hub skills each tier cannot run. Change this only with model_limits or the skill.
UNAVAILABLE = {
    "full": set(),
    "compact": {"calendar", "data-explore", "image-gen", "inbox-triage", "send-email"},
}


def _unavailable(tier: str) -> set[str]:
    withheld = withheld_tools(TIERS[tier])
    return {
        d.name
        for d in SKILL_DIRS
        if set(_skill_tool_names(parse_skill_file(d))) & withheld
    }


def test_the_matrix_names_every_tier():
    assert set(UNAVAILABLE) == set(TIERS)


@pytest.mark.parametrize("tier", sorted(TIERS))
def test_tier_runs_the_pinned_set_of_hub_skills(tier: str):
    assert _unavailable(tier) == UNAVAILABLE[tier], (
        f"Hub skills the {tier!r} tier cannot run changed. If intended, update "
        f"UNAVAILABLE in {Path(__file__).name} and the compact-tier eval "
        "scenarios (requires_compact_tier) that cover them."
    )


@pytest.fixture
def manager(tmp_path: Path) -> SkillManager:
    root = tmp_path / "gaia-home" / "skills"
    root.mkdir(parents=True)
    for skill_dir in SKILL_DIRS:
        shutil.copytree(skill_dir, root / skill_dir.name)
    return SkillManager(user_skills_root=root, claude_skill_dirs=[tmp_path / "none"])


def _agent(manager: SkillManager, features):
    """The shipped load/catalogue methods bound to a stub with *features*."""
    from gaia.agents.base.agent import Agent

    class _StubAgent:
        REQUIRED_CONNECTORS: list = []
        SKILL_DIRS: list = []
        _instance_tools = None
        _loaded_skills = None
        _active_skill_filter = None
        _skill_catalog_enabled = True
        model_id = "Gemma-4-E4B-it-GGUF"

        skill_manager = Agent.skill_manager
        loaded_skills = Agent.loaded_skills
        granted_binaries = Agent.granted_binaries
        _tools_registry = Agent._tools_registry
        _format_tools_for_prompt = Agent._format_tools_for_prompt
        _note_skill_active = Agent._note_skill_active
        _pin_skill_body = Agent._pin_skill_body
        _lists_project_skills = Agent._lists_project_skills
        _catalog_skills = Agent._catalog_skills
        _installed_skills = Agent._installed_skills
        _installed_skills_listed = None
        load_skill = Agent.load_skill
        unload_skill = Agent.unload_skill
        get_skills_system_prompt = Agent.get_skills_system_prompt
        get_skill_catalog_system_prompt = Agent.get_skill_catalog_system_prompt

        def rebuild_system_prompt(self):
            return None

    agent = _StubAgent()
    agent._skill_manager = manager
    agent.model_features = features
    return agent


def _listed(agent) -> set[str]:
    """Skill names on the catalogue's ``- name: description`` lines."""
    catalog = agent.get_skill_catalog_system_prompt()
    return {
        line[2:].split(":", 1)[0]
        for line in catalog.splitlines()
        if line.startswith("- ")
    }


@pytest.mark.parametrize("tier", sorted(TIERS))
def test_catalogue_lists_exactly_the_skills_the_tier_can_run(manager, tier):
    listed = _listed(_agent(manager, TIERS[tier]))

    assert listed == {d.name for d in SKILL_DIRS} - UNAVAILABLE[tier]


@pytest.mark.parametrize("name", sorted(UNAVAILABLE["compact"]))
def test_compact_load_refuses_with_a_message_the_model_can_relay(manager, name):
    agent = _agent(manager, COMPACT)

    with pytest.raises(SkillUnavailableError, match="larger model"):
        agent.load_skill(name, manager=manager)
    assert name not in agent.loaded_skills


@pytest.fixture
def library_agent(tmp_path, monkeypatch):
    """A real agent with the skill-library tools, over the hub skills."""
    from unittest.mock import patch

    from gaia.agents.base.agent import Agent
    from gaia.agents.base.tools import _TOOL_REGISTRY
    from gaia.agents.tools.skill_library_tools import SkillLibraryToolsMixin

    class _LibraryAgent(Agent, SkillLibraryToolsMixin):
        def _get_system_prompt(self):
            return "skills"

        def _register_tools(self):
            self.register_skill_library_tools()

    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    monkeypatch.chdir(tmp_path)
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _LibraryAgent(silent_mode=True, skip_lemonade=True)
    agent._skill_manager = SkillManager(
        agent_skill_dirs=[HUB_SKILLS],
        user_skills_root=tmp_path / "user-skills",
        include_claude_roots=False,
    )
    yield agent
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


def test_compact_list_skills_says_installing_needs_a_larger_model(library_agent):
    library_agent.model_features = COMPACT

    payload = library_agent._execute_tool("list_skills", {})

    assert payload["count"] == len(SKILL_DIRS)
    assert "needs a larger model" in payload["hint"]
    assert "Settings > Abilities > Skills > Add skills" in payload["hint"]


def test_full_list_skills_has_no_hub_hint(library_agent):
    library_agent.model_features = TIERS["full"]

    payload = library_agent._execute_tool("list_skills", {})

    assert "hint" not in payload


def _name_hint(agent) -> str:
    return agent._tools_registry["load_skill"]["parameters"]["name"]["description"]


def test_compact_load_skill_does_not_point_at_install_skill(library_agent):
    from gaia.agents.base.agent import LOAD_SKILL_NAME_WITHOUT_INSTALL

    library_agent._snapshot_tools()
    library_agent._offer_features(COMPACT)

    assert "install_skill" not in library_agent._tools_registry
    assert _name_hint(library_agent) == LOAD_SKILL_NAME_WITHOUT_INSTALL
    assert "install_skill" not in _name_hint(library_agent)
    sent = library_agent._build_openai_tool_schemas(filter_to=["load_skill"])
    hint = sent[0]["function"]["parameters"]["properties"]["name"]["description"]
    assert hint == LOAD_SKILL_NAME_WITHOUT_INSTALL


def test_full_load_skill_points_at_install_skill(library_agent):
    library_agent._snapshot_tools()
    library_agent._offer_features(TIERS["full"])

    assert "Install it first with install_skill" in _name_hint(library_agent)


def test_switching_tiers_swaps_the_hint_both_ways(library_agent):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    library_agent._snapshot_tools()
    full_entry = _TOOL_REGISTRY["load_skill"]

    for _ in range(2):
        library_agent._offer_features(COMPACT)
        assert "install_skill" not in _name_hint(library_agent)
        library_agent._offer_features(TIERS["full"])
        assert library_agent._tools_registry["load_skill"] is full_entry

    # The shared registry entry is never edited in place.
    assert "install_skill" in full_entry["parameters"]["name"]["description"]


def test_compact_load_skill_still_runs_and_fits_the_budget(library_agent):
    from gaia.agents.base.tools import MAX_TOOL_PARAM_DESCRIPTION_CHARS

    library_agent._snapshot_tools()
    library_agent._offer_features(COMPACT)

    assert len(_name_hint(library_agent)) <= MAX_TOOL_PARAM_DESCRIPTION_CHARS
    payload = library_agent._execute_tool("load_skill", {"name": "no-such-skill"})
    assert payload["status"] == "error"


def test_an_agent_without_skill_tools_is_left_alone(library_agent):
    library_agent._snapshot_tools()
    library_agent._instance_tools.pop("load_skill")

    library_agent._offer_features(COMPACT)

    assert "load_skill" not in library_agent._tools_registry
