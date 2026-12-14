# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The flagship on a compact model: the features Gemma fails are gone, and nothing else."""

from __future__ import annotations

import contextlib

import pytest
from gaiapy import stdio
from gaiapy.agent import GaiaAgent, GaiaAgentConfig

from gaia.agents.base import model_switch  # noqa: E402
from gaia.agents.base.model_features import (
    COMPACT,
    FEATURE_TOOLS,
    FULL,
    TIER_ENV,
    withheld_tools,
)
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.session_tools import ORGANIZE_TOOL_NAMES
from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_NAME,
    LARGE_DEFAULT_MODEL_NAME,
    NPU_DEFAULT_MODEL_NAME,
    TINY_DEFAULT_MODEL_NAME,
)
from gaia.skills.errors import SkillUnavailableError

# Each needs a tool from one compact-withheld feature; calendar provides them.
SKILLS_ON_WITHHELD_TOOLS = (
    "calendar",
    "data-explore",
    "image-gen",
    "inbox-triage",
    "send-email",
)


def _core_withheld():
    """Withheld tools the agent registers itself; a skill's own (``x/y``) join
    only when it loads, and a compact model can't load that skill."""
    return {name for name in withheld_tools(COMPACT) if "/" not in name}


@contextlib.contextmanager
def _agent(model_id, dynamic_tools=False, **config):
    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("GAIA_MEMORY_DISABLED", "1")
            mp.setenv("GAIA_DYNAMIC_TOOLS", "1" if dynamic_tools else "0")
            mp.delenv("GAIA_FAST", raising=False)
            mp.delenv(TIER_ENV, raising=False)
            yield GaiaAgent(
                config=GaiaAgentConfig(silent_mode=True, model_id=model_id, **config)
            )
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


@pytest.fixture(scope="module")
def full_tools():
    with _agent(LARGE_DEFAULT_MODEL_NAME) as agent:
        return set(agent._tools_registry)


@pytest.fixture(params=[DEFAULT_MODEL_NAME, NPU_DEFAULT_MODEL_NAME], ids=["gpu", "npu"])
def gemma(request):
    with _agent(request.param) as agent:
        yield agent


def test_gemma_loses_exactly_the_compact_features_tools(gemma, full_tools):
    withheld = _core_withheld()
    # Every name in the table is a real tool, or the table is guarding nothing.
    assert withheld <= full_tools, sorted(withheld - full_tools)
    assert full_tools - set(gemma._tools_registry) == withheld
    skill_tools = withheld_tools(COMPACT) - withheld
    assert skill_tools and all(
        t.split("/")[0] in {"calendar", "send-email"} for t in skill_tools
    )


def test_gemma_keeps_installed_skills_and_documents(gemma):
    for name in ("load_skill", "list_skills", "capture_skill", "analyze_data_file"):
        assert name in gemma._tools_registry


def test_gemma_is_told_capture_still_works_when_the_hub_is_withheld(gemma, tmp_path):
    from gaia.skills.manager import SkillManager

    gemma._skill_manager = SkillManager(
        agent_skill_dirs=[], user_skills_root=tmp_path, claude_skill_dirs=[]
    )
    result = gemma._tools_registry["list_skills"]["function"]()

    assert result["count"] == 0
    assert "capture_skill" in result["hint"]
    assert "capture_skill" not in withheld_tools(COMPACT)


def test_gemma_is_not_told_about_withheld_features(gemma):
    prompt = gemma.system_prompt
    assert "DATA ANALYSIS WORKFLOW (Scratchpad)" not in prompt
    assert "**IMAGE GENERATION:** Not available in this session." in prompt


def test_gemma_catalog_hides_skills_it_cannot_run(gemma):
    catalog = gemma.get_skill_catalog_system_prompt()
    for name in SKILLS_ON_WITHHELD_TOOLS:
        assert f"- {name}:" not in catalog
    assert "- research-report:" in catalog


@pytest.mark.parametrize("name", SKILLS_ON_WITHHELD_TOOLS)
def test_gemma_refuses_to_load_a_skill_it_cannot_run(gemma, name):
    with pytest.raises(SkillUnavailableError, match="larger model"):
        gemma.load_skill(name)
    assert name not in gemma.loaded_skills


@pytest.mark.parametrize("model_id", [NPU_DEFAULT_MODEL_NAME, "gemma4-it-e2b-FLM"])
def test_npu_gemma_takes_native_tool_calls(model_id):
    # Tools in JSON text came back from E2B as a bare "```json" reply (#6008).
    with _agent(model_id) as agent:
        assert agent._uses_native_tool_calls()


def test_a_larger_model_lists_every_skill():
    with _agent(LARGE_DEFAULT_MODEL_NAME) as agent:
        catalog = agent.get_skill_catalog_system_prompt()
    for name in SKILLS_ON_WITHHELD_TOOLS:
        assert f"- {name}:" in catalog


def _switch(agent, model_id):
    stdio._apply_switch(
        agent,
        use_claude=False,
        model_id=model_id,
        claude_model=None,
        new_client=agent.chat.llm_client,
    )


def test_switching_gemma_to_a_larger_model_and_back(gemma, full_tools):
    _switch(gemma, LARGE_DEFAULT_MODEL_NAME)
    assert gemma.model_features is FULL
    assert set(gemma._tools_registry) == full_tools
    assert "DATA ANALYSIS WORKFLOW (Scratchpad)" in gemma.system_prompt
    assert gemma._scratchpad is not None
    catalog = gemma.get_skill_catalog_system_prompt()
    for name in SKILLS_ON_WITHHELD_TOOLS:
        assert f"- {name}:" in catalog

    _switch(gemma, DEFAULT_MODEL_NAME)
    assert gemma.model_features is COMPACT
    assert full_tools - set(gemma._tools_registry) == _core_withheld()
    assert "DATA ANALYSIS WORKFLOW (Scratchpad)" not in gemma.system_prompt


def test_a_larger_model_switched_to_gemma_loses_the_features(full_tools):
    with _agent(LARGE_DEFAULT_MODEL_NAME) as agent:
        _switch(agent, NPU_DEFAULT_MODEL_NAME)
        assert full_tools - set(agent._tools_registry) == _core_withheld()
        with pytest.raises(SkillUnavailableError, match="larger model"):
            agent.load_skill("image-gen")


def test_a_failed_switch_keeps_the_old_features(gemma):
    before = set(gemma._tools_registry)
    features = gemma.model_features

    def _boom():
        raise RuntimeError("prompt composition bug")

    gemma.rebuild_system_prompt = _boom
    with pytest.raises(RuntimeError, match="rolled back"):
        _switch(gemma, LARGE_DEFAULT_MODEL_NAME)
    assert gemma.model_features == features
    assert set(gemma._tools_registry) == before


@pytest.mark.parametrize("model_id", [DEFAULT_MODEL_NAME, NPU_DEFAULT_MODEL_NAME])
def test_gemma_with_dynamic_tools_selects_without_a_drift_error(model_id):
    with _agent(model_id, dynamic_tools=True) as agent:
        assert agent.tool_loader is not None
        agent.tool_loader.select = lambda *a, **k: []
        # Withheld tools are absent on purpose, not registry drift.
        agent._select_tools_for_turn("summarize my notes")
        with pytest.raises(ValueError, match="missing from the registry"):
            agent.tool_loader.validate_registry(agent._tools_registry)


def test_switching_to_gemma_unloads_a_skill_it_cannot_run(monkeypatch):
    with _agent(LARGE_DEFAULT_MODEL_NAME) as agent:
        agent.load_skill("data-explore")
        agent.load_skill("research-report")
        monkeypatch.setattr(
            model_switch,
            "_reachable_lemonade_models",
            lambda *a: (
                "http://localhost:13305/api/v1",
                {DEFAULT_MODEL_NAME: {"id": DEFAULT_MODEL_NAME}},
            ),
        )
        # A stand-in client: the switch must not reach a server.
        monkeypatch.setattr(model_switch, "create_client", lambda **k: object())
        statuses = []
        stdio._apply_local_switch(agent, DEFAULT_MODEL_NAME, statuses.append)
        assert statuses == [
            f"Unloaded data-explore: {DEFAULT_MODEL_NAME} isn't offered the tools "
            "they need. Switch to a larger model to use them."
        ]
        assert "data-explore" not in agent.loaded_skills
        assert "research-report" in agent.loaded_skills
        assert "create_table" not in agent.system_prompt


def test_a_switch_to_a_larger_model_unloads_nothing():
    with _agent(LARGE_DEFAULT_MODEL_NAME) as agent:
        agent.load_skill("data-explore")
        _switch(agent, LARGE_DEFAULT_MODEL_NAME)
        assert agent.unload_skills_needing_withheld_tools() == []
        assert "data-explore" in agent.loaded_skills


def test_a_session_started_on_claude_keeps_every_feature(monkeypatch, full_tools):
    # Gemma is this PC's default, but the session runs on Claude. The client is
    # built, never called, so a placeholder key is enough.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-placeholder")
    monkeypatch.setattr(
        "gaiapy.chat_agent.resolve_default_chat_model",
        lambda: DEFAULT_MODEL_NAME,
    )
    with _agent(None, use_claude=True, claude_model="claude-sonnet-5") as agent:
        assert agent.model_features is FULL
        assert "create_table" in agent._tools_registry
        assert set(agent._tools_registry) == full_tools


def test_session_tools_need_a_host_and_a_model_that_passed_their_eval():
    """They register only with a session host; Gemma passed their eval, the 2B didn't."""

    class _Host:
        """Never called: registration only checks that a host is present."""

    class _FilingHost(_Host):
        def chats(self):
            return []

    sessions = set(FEATURE_TOOLS["sessions"])
    with _agent(LARGE_DEFAULT_MODEL_NAME, session_host=_FilingHost()) as large:
        assert sessions <= set(large._tools_registry)
    with _agent(LARGE_DEFAULT_MODEL_NAME, session_host=_Host()) as plain:
        assert sessions - set(plain._tools_registry) == set(ORGANIZE_TOOL_NAMES)
    with _agent(DEFAULT_MODEL_NAME, session_host=_FilingHost()) as gemma:
        assert sessions <= set(gemma._tools_registry)
    with _agent(TINY_DEFAULT_MODEL_NAME, session_host=_FilingHost()) as tiny:
        assert not sessions & set(tiny._tools_registry)
    with _agent(LARGE_DEFAULT_MODEL_NAME) as hostless:
        assert not sessions & set(hostless._tools_registry)


@pytest.mark.parametrize("dynamic_tools", [False, True])
def test_a_model_without_side_chats_reads_the_same_prompt_and_tools_with_a_host(
    dynamic_tools,
):
    """A session host adds nothing for a model that withholds side chats."""

    class _FilingHost:
        def chats(self):
            return []

    with _agent(TINY_DEFAULT_MODEL_NAME, dynamic_tools) as without:
        prompt, tools = without._compose_system_prompt(), set(without._tools_registry)
    with _agent(
        TINY_DEFAULT_MODEL_NAME, dynamic_tools, session_host=_FilingHost()
    ) as with_host:
        assert with_host._compose_system_prompt() == prompt
        assert set(with_host._tools_registry) == tools
        assert "Side sessions" not in prompt


def test_gemma_with_a_session_host_is_told_about_side_sessions():
    class _FilingHost:
        def chats(self):
            return []

    with _agent(DEFAULT_MODEL_NAME, session_host=_FilingHost()) as gemma:
        assert "Side sessions" in gemma._compose_system_prompt()
        assert {"start_session", "wait_for_sessions"} <= set(gemma._tools_registry)
