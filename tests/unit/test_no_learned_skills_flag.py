"""The native chat and Python SDK both honor learned skill settings."""

import sys
import types
from unittest.mock import patch

import pytest

from gaia.agents.base.agent import Agent
from gaia.cli import build_parser, run_cli


def test_parser_accepts_flag():
    args = build_parser().parse_args(["chat", "--no-learned-skills"])
    assert args.no_learned_skills is True


def test_parser_default_is_off():
    args = build_parser().parse_args(["chat"])
    assert args.no_learned_skills is False


@pytest.mark.allow_network
@pytest.mark.parametrize("disabled", [True, False])
def test_flag_reaches_the_native_chat(monkeypatch, tmp_path, disabled):
    from gaia import harness_cli

    monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda: tmp_path / "gaiacpp")
    with patch.object(harness_cli, "run_program", return_value=0) as launch:
        assert run_cli("chat", no_lemonade_check=True, no_learned_skills=disabled) == 0
    assert ("--no-learned-skills" in launch.call_args.args[0]) is disabled


def test_render_path_honours_the_disabled_flag():
    from gaia.agents.base.agent import effective_skill_body

    agent = types.SimpleNamespace(_learned_skills_enabled=False)
    agent._memory_store = object()
    agent._incognito = False
    agent.learned_skills_enabled = types.MethodType(Agent.learned_skills_enabled, agent)

    assert agent.learned_skills_enabled() is False
    skill = types.SimpleNamespace(name="demo", body="authored body")
    assert effective_skill_body(agent, skill) == "authored body"

    # Same agent, flag cleared: resolution now reaches the (stub) store.
    agent._learned_skills_enabled = True
    assert agent.learned_skills_enabled() is True


def test_ui_combination_fails_loudly(capsys, monkeypatch):
    """The UI builds its own agents, so the flag must not silently no-op."""
    from gaia import cli

    monkeypatch.setattr(sys, "argv", ["gaia", "chat", "--ui", "--no-learned-skills"])
    with patch.object(cli, "_launch_agent_ui") as launch:
        with pytest.raises(SystemExit) as exc:
            cli.main()

    assert exc.value.code == 1
    launch.assert_not_called()
    assert "--no-learned-skills" in capsys.readouterr().err


def test_the_env_var_reaches_agents_no_cli_flag_can(monkeypatch):
    from gaia.agents.base.agent import effective_skill_body

    agent = types.SimpleNamespace(_learned_skills_enabled=Agent._learned_skills_enabled)
    agent._memory_store = object()
    agent._incognito = False
    agent.learned_skills_enabled = types.MethodType(Agent.learned_skills_enabled, agent)

    assert agent._learned_skills_enabled is True
    assert agent.learned_skills_enabled() is True, "precondition: overlay is on"

    monkeypatch.setenv("GAIA_NO_LEARNED_SKILLS", "1")
    assert agent.learned_skills_enabled() is False
    skill = types.SimpleNamespace(name="demo", body="authored body")
    assert effective_skill_body(agent, skill) == "authored body"

    # An unset or falsy value must not disable it by accident.
    for value in ("0", "false", "no", "off", ""):
        monkeypatch.setenv("GAIA_NO_LEARNED_SKILLS", value)
        assert agent.learned_skills_enabled() is True, f"{value!r} disabled the overlay"

    monkeypatch.delenv("GAIA_NO_LEARNED_SKILLS")
    assert agent.learned_skills_enabled() is True
