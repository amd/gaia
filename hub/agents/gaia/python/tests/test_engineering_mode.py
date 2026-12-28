# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Developer host gates and real permission UI behavior, without model inference."""

import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from gaia_reference.agent import GaiaAgent, GaiaAgentConfig
from gaia_reference.engineering_tools import (
    ENGINEERING_SKILL,
    ENGINEERING_TOOL_NAMES,
    EngineeringToolsMixin,
)
from gaia_reference.stdio import build_parser

from gaia.agents.base.console import OutputHandler
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.config import GaiaConfig
from gaia.skills.manager import SkillManager

_REGISTERED_TEST_TOOLS = {}


@pytest.fixture
def registered(tmp_path):
    saved = dict(_TOOL_REGISTRY)
    service = Mock()
    service.root = tmp_path
    console = Mock(spec=OutputHandler)
    console.auto_approve_confirmations_enabled.return_value = False
    console.call_is_granted.return_value = False
    console.confirm_tool_execution.return_value = True
    host = EngineeringToolsMixin()
    host.config = SimpleNamespace(developer_mode=True, developer_mode_pinned=True)
    host.model_id = DEVELOPER_MODEL
    host.console = console
    host._engineering = service
    _REGISTERED_TEST_TOOLS.update(host.register_engineering_tools())
    try:
        yield host, service, console
    finally:
        _REGISTERED_TEST_TOOLS.clear()
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


DEVELOPER_MODEL = "fireworks.deepseek-v4p1-flash-1214"


def call(name, **kwargs):
    return _REGISTERED_TEST_TOOLS[name]["function"](**kwargs)


def test_environment_and_stdio_are_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
    assert not GaiaAgentConfig().developer_mode
    assert not build_parser().parse_args(["--dev"]).developer_mode
    assert build_parser().parse_args(["--developer-mode"]).developer_mode
    # Without the flag the launch decides nothing; each agent reads the switch.
    assert build_parser().parse_args([]).developer_mode is None
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    assert GaiaAgentConfig().developer_mode
    assert not GaiaAgentConfig(developer_mode=False).developer_mode


def test_normal_mode_cannot_discover_or_load_with_custom_manager(monkeypatch, tmp_path):
    # Not this repo's root: its .claude/skills would ask a console-less agent about trust.
    monkeypatch.chdir(tmp_path)
    agent = object.__new__(GaiaAgent)
    agent.config = GaiaAgentConfig(developer_mode=False)
    assert ENGINEERING_SKILL not in agent.skill_manager.discover()
    custom = SkillManager(agent_skill_dirs=GaiaAgent.SKILL_DIRS)
    assert ENGINEERING_SKILL in custom.discover()
    with pytest.raises(PermissionError, match="developer-mode"):
        agent.load_skill(ENGINEERING_SKILL, manager=custom)


def test_disabled_host_cannot_access_service(registered):
    host, service, _ = registered
    host.config.developer_mode = False
    with pytest.raises(PermissionError):
        call(
            "share_engineering_context",
            backend="codex",
            summary="failure",
            context="trace",
        )
    service.share.assert_not_called()


@pytest.mark.parametrize("decision", [True, False])
def test_snapshot_sharing_requires_exact_human_decision(registered, decision):
    _, service, console = registered
    console.confirm_tool_execution.return_value = decision
    result = call(
        "share_engineering_context",
        backend="claude",
        summary="bad answer",
        context="selected trace",
    )
    name, shown = console.confirm_tool_execution.call_args.args
    assert name == "share_engineering_context"
    assert shown["backend"] == "claude"
    assert shown["summary"] == "response/feedback"
    assert "selected trace" not in str(shown) and "bad answer" not in str(shown)
    assert "synthetic" in shown["context"]
    if decision:
        service.share.assert_called_once_with(
            backend="claude", summary=shown["summary"], context=shown["context"]
        )
    else:
        assert result["status"] == "denied"
        service.share.assert_not_called()


@pytest.mark.parametrize("bypass, granted", [(True, False), (False, True)])
def test_unattended_or_prior_grant_never_shares(registered, bypass, granted):
    _, service, console = registered
    console.auto_approve_confirmations_enabled.return_value = bypass
    console.call_is_granted.return_value = granted
    assert (
        call(
            "share_engineering_context",
            backend="codex",
            summary="inbox bug",
            context="trace",
        )["status"]
        == "denied"
    )
    service.share.assert_not_called()
    console.confirm_tool_execution.assert_not_called()


def test_engineering_tools_cannot_create_always_grants():
    from gaia.ui.sse_handler import SSEOutputHandler

    console = SSEOutputHandler()
    for name in ENGINEERING_TOOL_NAMES:
        assert console.grant_call_for_session(name, {"job_id": "same-job"}) is None
    assert console.session_grants() == set()


def test_feedback_and_code_scope_each_require_new_confirmation(registered):
    _, service, console = registered
    service.status.return_value = {"backend": "codex"}
    console.confirm_tool_execution.return_value = False
    assert (
        call("append_engineering_context", job_id="job", context="inbox feedback")[
            "status"
        ]
        == "denied"
    )
    assert call("approve_engineering_code", job_id="job")["status"] == "denied"
    service.append.assert_not_called()
    service.approve_code.assert_not_called()
    assert console.confirm_tool_execution.call_count == 2
    call("revoke_engineering_context", job_id="job")
    service.revoke.assert_called_once_with("job")


def test_real_host_keeps_skill_resident_and_tools_out_of_normal_mode(monkeypatch):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
    monkeypatch.setattr(GaiaAgent, "_start_engineering_setup", lambda self: None)
    saved = dict(_TOOL_REGISTRY)
    try:
        developer = GaiaAgent(
            config=GaiaAgentConfig(
                silent_mode=True,
                developer_mode=True,
                model_id=DEVELOPER_MODEL,
                skip_lemonade=True,
            )
        )
        assert ENGINEERING_SKILL in developer.loaded_skills
        assert ENGINEERING_SKILL in developer._always_on_skill_names
        assert set(ENGINEERING_TOOL_NAMES) <= developer._tools_registry.keys()
        assert not set(ENGINEERING_TOOL_NAMES) & _TOOL_REGISTRY.keys()
        normal = GaiaAgent(
            config=GaiaAgentConfig(silent_mode=True, developer_mode=False)
        )
        assert ENGINEERING_SKILL not in normal.loaded_skills
        assert ENGINEERING_SKILL not in normal._always_on_skill_names
        assert not set(ENGINEERING_TOOL_NAMES) & normal._tools_registry.keys()
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def test_developer_mode_keeps_the_handoff_tools_on_the_list(monkeypatch):
    """They are in CORE, so reaching one is never a jump to the full list."""
    monkeypatch.setattr(GaiaAgent, "_project_map_root", lambda self: None)
    agent = object.__new__(GaiaAgent)
    agent.config = GaiaAgentConfig(developer_mode=True)
    assert agent._workspace_core_tools() == frozenset(ENGINEERING_TOOL_NAMES)
    agent.config.developer_mode = False
    assert agent._workspace_core_tools() == frozenset()


def test_setup_failure_is_visible_without_breaking_daily_host(registered, monkeypatch):
    import threading

    host, service, _ = registered
    finished = threading.Event()

    def fail():
        finished.set()
        raise RuntimeError("cache is not writable")

    service.setup.side_effect = fail

    # Execute only the background body synchronously to inspect its error record.
    class InlineThread:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    monkeypatch.setattr(
        "gaia_reference.engineering_tools.threading.Thread", InlineThread
    )
    host._start_engineering_setup()
    assert finished.is_set()
    assert call("engineering_status")["error"] == "cache is not writable"


def test_code_scope_approval_binds_the_displayed_revision(registered):
    _, service, console = registered
    service.status.return_value = {
        "id": "job",
        "revision": 7,
        "diagnosis": "fix harness",
    }
    call("approve_engineering_code", job_id="job")
    shown = console.confirm_tool_execution.call_args.args[1]
    assert shown["job"]["revision"] == 7
    service.approve_code.assert_called_once_with("job", expected_revision=7)


def test_overlapping_chat_construction_never_sees_developer_tools(monkeypatch):
    from gaia_reference.chat_agent import ChatAgent, ChatAgentConfig

    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    monkeypatch.setattr(GaiaAgent, "_start_engineering_setup", lambda self: None)
    original = ChatAgent._register_tools
    observed = []

    def overlap(self):
        if getattr(self.config, "developer_mode", False):
            # Deterministic scheduling point: developer tools have registered,
            # but the developer's own snapshot has not happened yet.
            ordinary = ChatAgent(config=ChatAgentConfig(silent_mode=True))
            observed.append(set(ordinary._tools_registry))
        return original(self)

    saved = dict(_TOOL_REGISTRY)
    try:
        monkeypatch.setattr(ChatAgent, "_register_tools", overlap)
        developer = GaiaAgent(
            config=GaiaAgentConfig(
                silent_mode=True,
                developer_mode=True,
                model_id=DEVELOPER_MODEL,
                skip_lemonade=True,
            )
        )
        assert observed
        assert not set(ENGINEERING_TOOL_NAMES) & observed[0]
        assert set(ENGINEERING_TOOL_NAMES) <= developer._tools_registry.keys()
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


@pytest.mark.parametrize(
    "model",
    ["Gemma-4-E4B-it-GGUF", "fireworks.glm-5p3-flash", "amd.DeepSeek-V4.1-Flash"],
)
def test_developer_mode_does_not_run_on_another_model(monkeypatch, model):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    monkeypatch.setattr(GaiaAgent, "_start_engineering_setup", lambda self: None)
    saved = dict(_TOOL_REGISTRY)
    try:
        agent = GaiaAgent(
            config=GaiaAgentConfig(
                silent_mode=True,
                developer_mode=True,
                model_id=model,
                skip_lemonade=True,
            )
        )
        assert not agent.config.developer_mode
        assert agent.developer_mode_state.requested
        assert agent.developer_mode_state.blocked_by == "model"
        assert ENGINEERING_SKILL not in agent.loaded_skills
        assert not set(ENGINEERING_TOOL_NAMES) & agent._tools_registry.keys()
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def test_the_tools_refuse_once_the_chat_leaves_the_developer_model(registered):
    host, service, _console = registered
    host.model_id = "Gemma-4-E4B-it-GGUF"
    with pytest.raises(
        PermissionError, match="this chat is now on Gemma-4-E4B-it-GGUF"
    ):
        call("revoke_engineering_context", job_id="job")
    with pytest.raises(PermissionError, match="runs only on DeepSeek on Fireworks"):
        call("share_engineering_context", backend="claude", summary="s", context="c")
    service.revoke.assert_not_called()
    service.share.assert_not_called()
    host.model_id = DEVELOPER_MODEL
    call("revoke_engineering_context", job_id="job")
    service.revoke.assert_called_once_with("job")


def test_a_chat_rebuilds_its_agent_when_the_switch_moves(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
    # The suite pins the tier through the environment, which outranks the setting.
    monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    saved = dict(_TOOL_REGISTRY)
    try:
        agent = GaiaAgent(config=GaiaAgentConfig(silent_mode=True, skip_lemonade=True))
        assert not agent.developer_mode_changed()
        GaiaConfig.save_key("developer_mode", True)
        assert agent.developer_mode_changed()
        assert agent.built_settings_changed()
        GaiaConfig.save_key("developer_mode", False)
        assert not agent.developer_mode_changed()
        assert not agent.built_settings_changed()
        GaiaConfig.save_keys({"developer_mode": True, "feature_tier": "full"})
        assert agent.feature_tier_changed()
        assert agent.built_settings_changed()
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def _wait_for(fix_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        done = call("gaia_fix_status", fix_id=fix_id)
        if done["status"] != "running":
            return done
        time.sleep(0.01)
    pytest.fail("repair never completed")


@pytest.mark.parametrize(
    "evidence, expected_status",
    [
        (
            [{"suite": "vitest", "status": "passed", "passed": 1, "failed": 0}],
            "verified",
        ),
        ([], "edited"),
    ],
)
def test_a_fix_starts_only_after_approval_and_reports_its_result(
    registered, monkeypatch, evidence, expected_status
):
    from gaia.engineering import checks, coder
    from gaia.engineering.findings import Finding
    from gaia.engineering.repairs import Repairs

    host, service, console = registered
    seen = []

    def fake_repair(manager, record, task, **kwargs):
        seen.append((task, record["coder"], kwargs["run_tests"]))
        manager.save(
            record,
            status="verified",
            revision="a" * 40,
            verified="a" * 40,
            verification_version=checks.VERIFICATION_VERSION,
            checks=evidence,
            changed=1,
            path="private-local-path",
        )

    monkeypatch.setattr(coder, "coder_command", lambda *a: ([], DEVELOPER_MODEL))
    monkeypatch.setattr(Repairs, "repair", fake_repair)
    monkeypatch.setattr(
        coder, "running_checkout", lambda: pytest.fail("installed build")
    )
    started = call("start_gaia_fix", problem="The chip is clipped for private-user.")
    assert started["status"] == "running"
    (asked_name, asked_args), _ = console.confirm_tool_execution.call_args
    assert asked_name == "start_gaia_fix"
    task = Finding("interface", "layout").task()
    assert asked_args["problem"] == task
    assert "private-user" not in str(asked_args)
    assert asked_args["coder"] == "gaia"
    done = _wait_for(started["fix_id"])
    assert seen == [(task, "gaia", True)]
    assert done["status"] == expected_status
    assert done["checks"] == evidence
    assert done["changed"] == 1
    listed = call("gaia_fix_status")["fixes"]
    assert done["fix_id"] == started["fix_id"]
    assert listed == [done]
    assert "private-" not in str([done, listed])
    assert all(
        "private-user" not in file.read_text() for file in service.root.rglob("*.json")
    )


def test_a_declined_fix_never_starts(registered, monkeypatch):
    from gaia.engineering import coder

    host, _, console = registered
    console.confirm_tool_execution.return_value = False
    monkeypatch.setattr(coder, "coder_command", lambda *a: ([], DEVELOPER_MODEL))
    monkeypatch.setattr(coder, "start_fix", lambda *a, **k: pytest.fail("started"))
    assert call("start_gaia_fix", problem="Inbox is wrong")["status"] == "denied"
    assert call("gaia_fix_status")["fixes"] == []
    assert host._repairs.pending is None


def test_a_fix_that_cannot_run_is_reported_without_private_failure_details(
    registered, monkeypatch
):
    from gaia.engineering import coder

    def refuse(*args, **kwargs):
        raise coder.CoderError("Cannot use /private-user/folder")

    monkeypatch.setattr(coder, "coder_command", lambda *a: ([], DEVELOPER_MODEL))
    monkeypatch.setattr(coder, "start_fix", refuse)
    started = call("start_gaia_fix", problem="Inbox is wrong")
    done = _wait_for(started["fix_id"])
    assert done["status"] == "failed"
    assert "prerequisites" in done["error"]
    assert "private-user" not in str(done)


def test_fix_tools_refuse_bad_input_and_another_model(registered):
    host, _service, console = registered
    assert (
        "coder must be one of"
        in call("start_gaia_fix", problem="x", coder="cursor")["error"]
    )
    assert call("start_gaia_fix", problem="  ")["error"] == "problem is empty"
    assert "No fix with that ID" in call("gaia_fix_status", fix_id="nope")["error"]
    console.confirm_tool_execution.assert_not_called()
    host.model_id = "Gemma-4-E4B-it-GGUF"
    with pytest.raises(PermissionError, match="runs only on DeepSeek on Fireworks"):
        call("start_gaia_fix", problem="x is wrong")
    with pytest.raises(PermissionError):
        call("gaia_fix_status")


def test_explicit_tool_registry_never_touches_global():
    from gaia.agents.base.tools import tool

    local = {}
    global_before = dict(_TOOL_REGISTRY)

    @tool(atomic=True, registry=local)
    def isolated_developer_test_tool(value: str) -> str:
        """Echo the value in an isolated registry."""
        return value

    assert local["isolated_developer_test_tool"]["function"]("x") == "x"
    assert (
        local["isolated_developer_test_tool"]["parameters"]["value"]["type"] == "string"
    )
    assert _TOOL_REGISTRY == global_before


def test_a_rebuilt_agent_follows_the_switch_and_stops_asking_to_rebuild(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
    monkeypatch.delenv("GAIA_FEATURE_TIER", raising=False)
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    saved = dict(_TOOL_REGISTRY)
    try:
        first = GaiaAgent(config=GaiaAgentConfig(silent_mode=True, skip_lemonade=True))
        GaiaConfig.save_key("developer_mode", True)
        assert first.developer_mode_changed()
        # The host rebuilds with no developer_mode of its own, as stdio now does.
        rebuilt = GaiaAgent(
            config=GaiaAgentConfig(silent_mode=True, skip_lemonade=True)
        )
        assert rebuilt.developer_mode_state.requested is True
        assert not rebuilt.developer_mode_changed()
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def test_a_launch_flag_is_never_a_reason_to_rebuild(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    monkeypatch.delenv("GAIA_DEVELOPER_MODE", raising=False)
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", tmp_path / "config.json")
    saved = dict(_TOOL_REGISTRY)
    try:
        agent = GaiaAgent(
            config=GaiaAgentConfig(
                silent_mode=True,
                skip_lemonade=True,
                developer_mode=True,
                developer_mode_pinned=True,
            )
        )
        assert not agent.developer_mode_changed(), "saved switch is off"
        GaiaConfig.save_key("developer_mode", True)
        assert not agent.developer_mode_changed()
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def test_a_fix_needs_a_known_scope_before_asking(registered):
    _, _, console = registered
    out = call("start_gaia_fix", problem="x is wrong for private-user")
    assert out["status"] == "error"
    assert "feature" in out["error"]
    assert "private-user" not in str(out)
    console.confirm_tool_execution.assert_not_called()
