# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Who does coding work: this agent, until users can choose the coding agent.

One switch decides it, ``runnable`` on the coding agent's row of the harness
table. Every test here runs in both states, so offering the coding agent cannot
leave half of the flagship's coding surface behind, and merging this before
then cannot take any of it away.
"""

from __future__ import annotations

import dataclasses
import subprocess

import pytest
from gaiapy.agent import (
    CODING_SKILL,
    REPOSITORY_WORK_PROMPT,
    GaiaAgent,
    GaiaAgentConfig,
    coding_handoff_prompt,
    host_excluded_skills,
)
from gaiapy.engineering_tools import ENGINEERING_SKILL
from gaiapy.tool_bundles import FULL_BUNDLES
from registry_isolation import isolated_registry

import gaia.harnesses as harnesses
from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin

CODE_SEARCH_TOOLS = {
    "index_codebase",
    "search_code_index",
    "get_index_status",
    "clear_code_index",
}


def _offer_coding_agent(monkeypatch, offered: bool) -> None:
    """Set the coding agent's ``runnable`` in the one table every reader uses."""
    rows = tuple(
        (
            dataclasses.replace(h, runnable=offered)
            if h.name == harnesses.CODING_HARNESS
            else h
        )
        for h in harnesses.HARNESSES
    )
    monkeypatch.setattr(harnesses, "HARNESSES", rows)


@pytest.fixture(params=[False, True], ids=["not-offered", "offered"])
def offered(request, monkeypatch):
    _offer_coding_agent(monkeypatch, request.param)
    return request.param


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repository the session is working in."""
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_text("print('hi')\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.setenv("GAIA_PROJECT_ROOT", str(root))
    monkeypatch.setenv("GAIA_PROJECT_CONTEXT", "full")
    return root


@pytest.fixture
def make_agent(monkeypatch):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    monkeypatch.setattr(
        BrowserUseToolsMixin, "_pane_at_startup", lambda self: (True, True)
    )
    agents = []

    def build(**config):
        agent = GaiaAgent(config=GaiaAgentConfig(silent_mode=True, **config))
        agents.append(agent)
        return agent

    with isolated_registry():
        yield build
        for agent in agents:
            agent.close()


def test_todays_table_keeps_coding_in_this_agent():
    """The shipped state: nothing below changes for users until this flips."""
    assert harnesses.coding_agent_offered() is False


def test_code_search_is_registered_only_while_this_agent_codes(offered, make_agent):
    tools = set(make_agent()._tools_registry)
    if offered:
        assert not tools & CODE_SEARCH_TOOLS
    else:
        assert CODE_SEARCH_TOOLS <= tools


def test_handing_off_removes_code_search_and_nothing_else(monkeypatch, make_agent):
    # @tool registers process-wide, so each state builds in a registry of its own.
    _offer_coding_agent(monkeypatch, False)
    with isolated_registry():
        before = set(make_agent()._tools_registry)
    _offer_coding_agent(monkeypatch, True)
    with isolated_registry():
        after = set(make_agent()._tools_registry)
    assert before - after == CODE_SEARCH_TOOLS
    assert after <= before
    # A small script or config fix stays possible with the general tools.
    assert {"read_file", "edit_file", "run_python", "run_shell_command"} <= after


def test_no_turn_is_offered_a_code_search_tool_after_the_hand_off(
    monkeypatch, make_agent
):
    """The bundle table still names the tools; an unregistered one is never sent."""
    _offer_coding_agent(monkeypatch, True)
    named = set().union(*(b.members for b in FULL_BUNDLES))
    assert CODE_SEARCH_TOOLS <= named
    agent = make_agent()
    sent = {s["function"]["name"] for s in agent._openai_tools}
    assert not sent & CODE_SEARCH_TOOLS


def test_the_coding_skill_is_listed_only_while_this_agent_codes(offered, make_agent):
    assert (CODING_SKILL in host_excluded_skills()) is offered
    assert ENGINEERING_SKILL in host_excluded_skills()
    assert ENGINEERING_SKILL not in host_excluded_skills(developer_mode=True)
    names = set(make_agent().skill_manager.reload())
    assert (CODING_SKILL in names) is not offered
    # Triage with the user's own gh CLI is not project coding; it stays.
    assert "github-triage" in names


def test_a_repository_gets_the_working_rules_or_the_hand_off(offered, repo, make_agent):
    agent = make_agent()
    work = agent.get_repository_work_system_prompt()
    handoff = agent.get_coding_handoff_system_prompt()
    if offered:
        assert work == ""
        assert handoff == coding_handoff_prompt(None)
    else:
        assert work == REPOSITORY_WORK_PROMPT
        assert handoff == ""
    prompt = agent._compose_system_prompt()
    assert ("WORKING IN A CODE REPOSITORY" in prompt) is not offered
    assert ("**CODING WORK**" in prompt) is offered
    if offered:
        for tool in CODE_SEARCH_TOOLS:
            assert tool not in prompt


def test_the_hand_off_is_said_outside_a_repository_too(monkeypatch, make_agent):
    """A coding request can arrive in any folder, so the rule is not repo-keyed."""
    _offer_coding_agent(monkeypatch, True)
    monkeypatch.delenv("GAIA_PROJECT_ROOT", raising=False)
    agent = make_agent()
    assert "**CODING WORK**" in agent._compose_system_prompt()


def test_fast_mode_has_nothing_to_hand_off(offered, make_agent):
    assert make_agent(fast=True).get_coding_handoff_system_prompt() == ""


@pytest.mark.parametrize(
    "surface, says, never",
    [
        (
            "agent_ui",
            'Settings > Agent & model, where it is listed as "Coding"',
            "gaia config",
        ),
        ("tui", "/agent gaiacode", "gaia config"),
        ("cli", "gaia config set flagship_agent gaiacode", None),
        (None, "agent setting", "gaia config"),
    ],
)
def test_the_hand_off_names_the_switch_of_the_app_in_use(surface, says, never):
    """Inside an app the remedy is the app's own control, never a command."""
    text = coding_handoff_prompt(surface)
    assert "gaiacode is GAIA's coding agent" in text
    assert says in text
    if never:
        assert never not in text
    # Small self-contained jobs stay with this agent.
    assert "one script, one config file" in text


def test_the_agent_reads_its_surface_for_the_hand_off(monkeypatch, make_agent):
    _offer_coding_agent(monkeypatch, True)
    agent = make_agent(surface="agent_ui")
    assert agent.get_coding_handoff_system_prompt() == coding_handoff_prompt("agent_ui")


def test_the_cli_switch_names_a_real_setting():
    from gaia.config import GaiaConfig

    assert "flagship_agent" in {f.name for f in dataclasses.fields(GaiaConfig)}


def test_a_repository_pins_the_shell_only_while_this_agent_codes(
    offered, repo, make_agent
):
    pinned = make_agent()._workspace_core_tools()
    assert pinned == (frozenset() if offered else frozenset({"run_shell_command"}))
