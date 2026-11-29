# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Who does coding work: this agent, until it is handed to the coding agent.

One switch decides it, ``owns_coding`` on the coding agent's row of the harness
table. Letting users choose the coding agent (``runnable``) is an earlier step
that takes nothing from this agent. The tests run in all three states: today,
the coding agent selectable as a beta, and coding handed off.
"""

from __future__ import annotations

import dataclasses

import pytest
from gaiapy.agent import (
    CODING_SKILL,
    REPOSITORY_WORK_PROMPT,
    GaiaAgent,
    GaiaAgentConfig,
    coding_agent_note,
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


TODAY, BETA, HANDED_OFF = "today", "selectable-beta", "handed-off"


def _set_state(monkeypatch, state: str) -> None:
    """Set the coding agent's row in the one table every reader uses."""
    rows = tuple(
        (
            dataclasses.replace(
                h, runnable=state != TODAY, owns_coding=state == HANDED_OFF
            )
            if h.name == harnesses.CODING_HARNESS
            else h
        )
        for h in harnesses.HARNESSES
    )
    monkeypatch.setattr(harnesses, "HARNESSES", rows)


def _hand_off(monkeypatch, handed_off: bool) -> None:
    _set_state(monkeypatch, HANDED_OFF if handed_off else TODAY)


@pytest.fixture(params=[TODAY, BETA, HANDED_OFF])
def handed_off(request, monkeypatch):
    """True once coding is handed off; a selectable beta changes none of it."""
    _set_state(monkeypatch, request.param)
    return request.param == HANDED_OFF


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A git repository the session is working in."""
    root = tmp_path / "project"
    root.mkdir()
    (root / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (root / ".git").mkdir()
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
    assert harnesses.coding_handed_off() is False


def test_a_selectable_beta_adds_one_line_to_the_repository_rules(
    monkeypatch, repo, make_agent
):
    """It names the coding agent and its status, and says not to push it."""
    _set_state(monkeypatch, BETA)
    agent = make_agent(surface="agent_ui")
    work = agent.get_repository_work_system_prompt()
    assert work.startswith(REPOSITORY_WORK_PROMPT)
    note = work[len(REPOSITORY_WORK_PROMPT) :]
    assert note == "\n" + coding_agent_note("agent_ui")
    assert "gaiacode (beta)" in note and "Settings > Agent & model" in note
    assert "Do the work the user asked for yourself" in note
    assert "gaia config" not in note
    assert agent.get_coding_handoff_system_prompt() == ""


def test_the_beta_line_is_absent_today_and_outside_a_repository(
    monkeypatch, repo, make_agent
):
    _set_state(monkeypatch, TODAY)
    assert make_agent().get_repository_work_system_prompt() == REPOSITORY_WORK_PROMPT
    _set_state(monkeypatch, BETA)
    monkeypatch.delenv("GAIA_PROJECT_ROOT", raising=False)
    monkeypatch.chdir(repo.parent)
    assert "gaiacode" not in make_agent()._compose_system_prompt()


def test_code_search_is_registered_only_while_this_agent_codes(handed_off, make_agent):
    tools = set(make_agent()._tools_registry)
    if handed_off:
        assert not tools & CODE_SEARCH_TOOLS
    else:
        assert CODE_SEARCH_TOOLS <= tools


def test_handing_off_removes_code_search_and_nothing_else(monkeypatch, make_agent):
    # @tool registers process-wide, so each state builds in a registry of its own.
    _hand_off(monkeypatch, False)
    with isolated_registry():
        before = set(make_agent()._tools_registry)
    _hand_off(monkeypatch, True)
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
    _hand_off(monkeypatch, True)
    named = set().union(*(b.members for b in FULL_BUNDLES))
    assert CODE_SEARCH_TOOLS <= named
    agent = make_agent()
    sent = {s["function"]["name"] for s in agent._openai_tools}
    assert not sent & CODE_SEARCH_TOOLS


def test_the_coding_skill_is_listed_only_while_this_agent_codes(handed_off, make_agent):
    assert (CODING_SKILL in host_excluded_skills()) is handed_off
    assert ENGINEERING_SKILL in host_excluded_skills()
    assert ENGINEERING_SKILL not in host_excluded_skills(developer_mode=True)
    names = set(make_agent().skill_manager.reload())
    assert (CODING_SKILL in names) is not handed_off
    # Triage with the user's own gh CLI is not project coding; it stays.
    assert "github-triage" in names


def test_a_repository_gets_the_working_rules_or_the_hand_off(
    handed_off, repo, make_agent
):
    agent = make_agent()
    work = agent.get_repository_work_system_prompt()
    handoff = agent.get_coding_handoff_system_prompt()
    if handed_off:
        assert work == ""
        assert handoff == coding_handoff_prompt(None)
    else:
        assert work.startswith(REPOSITORY_WORK_PROMPT)
        assert handoff == ""
    prompt = agent._compose_system_prompt()
    assert ("WORKING IN A CODE REPOSITORY" in prompt) is not handed_off
    assert ("**CODING WORK**" in prompt) is handed_off
    if handed_off:
        for tool in CODE_SEARCH_TOOLS:
            assert tool not in prompt


def test_the_hand_off_is_said_outside_a_repository_too(monkeypatch, make_agent):
    """A coding request can arrive in any folder, so the rule is not repo-keyed."""
    _hand_off(monkeypatch, True)
    monkeypatch.delenv("GAIA_PROJECT_ROOT", raising=False)
    agent = make_agent()
    assert "**CODING WORK**" in agent._compose_system_prompt()


def test_fast_mode_has_nothing_to_hand_off(handed_off, make_agent):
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
        # `gaia -p` always runs this agent, so no setting is named for it.
        ("cli", "/agent gaiacode in the GAIA terminal app", "gaia config"),
        # The terminal UI's own agent names no front-end: both apps' controls.
        (None, "/agent gaiacode in the GAIA terminal app", "gaia config"),
        (None, "Settings > Agent & model in the GAIA desktop app", "gaia config"),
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
    _hand_off(monkeypatch, True)
    agent = make_agent(surface="agent_ui")
    assert agent.get_coding_handoff_system_prompt() == coding_handoff_prompt("agent_ui")


def test_a_repository_pins_the_shell_only_while_this_agent_codes(
    handed_off, repo, make_agent
):
    pinned = make_agent()._workspace_core_tools()
    assert pinned == (frozenset() if handed_off else frozenset({"run_shell_command"}))


def test_auto_index_starts_nothing_without_code_search(monkeypatch, repo, make_agent):
    """No index object is built for a tree this agent will never search."""
    _hand_off(monkeypatch, True)
    monkeypatch.setenv("GAIA_PROJECT_MAP_AUTO_INDEX", "1")
    agent = make_agent()
    monkeypatch.setattr(
        agent,
        "_get_code_index_sdk",
        lambda: pytest.fail("read the code index without code search"),
    )
    agent._maybe_start_background_index(agent.materialize_project_map())
    assert getattr(agent, "_project_map_index_state", "idle") == "idle"


HAND_OFF_REPLY = (
    "Fixing a failing test in a repository is work for gaiacode, GAIA's coding "
    "agent. Switch to it under Settings > Agent & model."
)
FIX_REQUEST = "The test in tests/test_calc.py fails. Fix the bug."


@pytest.fixture
def repo_with_test(repo):
    (repo / "tests").mkdir()
    (repo / "tests" / "test_calc.py").write_text("def test(): pass", encoding="utf-8")
    return repo


def _look_notes(agent, answer, executions=()):
    agent._turn_tool_executions = list(executions)
    agent._original_user_input = FIX_REQUEST
    return [f.note for f in agent._grounding_findings(answer, FIX_REQUEST, "")]


def test_a_hand_off_reply_is_not_sent_back_to_read_the_file(
    monkeypatch, repo_with_test, make_agent
):
    """The shared check asks for a named file to be read; a hand-off must not."""
    monkeypatch.chdir(repo_with_test)
    _hand_off(monkeypatch, True)
    agent = make_agent()
    assert _look_notes(agent, HAND_OFF_REPLY) == []
    # Only the "didn't read it" finding goes; a false "it doesn't exist" stays.
    missing = "tests/test_calc.py doesn't exist; switch to gaiacode for coding."
    assert _look_notes(agent, missing) != []
    # A reply that is not the hand-off is still held to it.
    assert _look_notes(agent, "The bug is an off-by-one in calc.py.") != []


def test_the_read_check_is_untouched_while_this_agent_codes(
    monkeypatch, repo_with_test, make_agent
):
    monkeypatch.chdir(repo_with_test)
    _set_state(monkeypatch, BETA)
    assert _look_notes(make_agent(), HAND_OFF_REPLY) != []


def test_only_a_hand_off_reply_declines_the_work(monkeypatch, make_agent):
    """The loop's look-first re-prompt asks this before sending an answer back."""
    _set_state(monkeypatch, BETA)
    assert make_agent()._answer_declines_the_work(HAND_OFF_REPLY) is False
    _hand_off(monkeypatch, True)
    agent = make_agent()
    assert agent._answer_declines_the_work(HAND_OFF_REPLY) is True
    assert agent._answer_declines_the_work("The bug is in calc.py.") is False
    # Naming the coding agent does not excuse a claim about a file.
    for claim in (
        "I read tests/test_calc.py and the bug is an off-by-one. Or use gaiacode.",
        "calc.py doesn't exist in this project; for coding use gaiacode.",
        "gaiacode is the coding agent. " + "The file says many things. " * 40,
    ):
        assert agent._answer_declines_the_work(claim) is False, claim
    assert agent._answer_declines_the_work(None) is False
    # Once a tool ran, the answer is about what it found, not a hand-off.
    agent._turn_tool_executions = [{"tool": "read_file"}]
    assert agent._answer_declines_the_work(HAND_OFF_REPLY) is False


def test_the_base_agent_never_skips_the_look_first_check():
    from gaia.agents.base.agent import Agent

    assert Agent._answer_declines_the_work(object(), "gaiacode") is False
