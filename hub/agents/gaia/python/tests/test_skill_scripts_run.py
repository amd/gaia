# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A loaded skill's bundled ``scripts/`` run in a scoped chat; nothing else does (#5143)."""

import pytest
from gaia_reference.chat_agent import ChatAgent, ChatAgentConfig

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.security import PathValidator


@pytest.fixture
def scoped(tmp_path, monkeypatch):
    workspace = tmp_path / "chat"
    skill = tmp_path / "skills" / "query-helper"
    workspace.mkdir()
    (skill / "scripts").mkdir(parents=True)
    (skill / "scripts" / "build.py").write_text("print('built')\n", encoding="utf-8")
    (skill / "helper.py").write_text("print('helper')\n", encoding="utf-8")
    monkeypatch.setattr(
        PathValidator, "_prompt_user_for_access", lambda self, path: False
    )
    saved = dict(_TOOL_REGISTRY)
    try:
        agent = ChatAgent(
            ChatAgentConfig(
                silent_mode=True,
                allowed_paths=[str(workspace)],
                working_directory=str(workspace),
            )
        )
        run = _TOOL_REGISTRY["execute_python_file"]["function"]
        yield agent, run, skill
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def test_a_skill_script_is_denied_until_its_folder_is_runnable(scoped):
    agent, run, skill = scoped
    script = str(skill / "scripts" / "build.py")
    agent.path_validator.add_read_only_path(str(skill))
    assert run(script)["status"] == "error"

    agent.path_validator.add_runnable_path(str(skill / "scripts"))
    result = run(script)
    assert result["status"] == "success", result
    assert "built" in result["stdout"]


def test_a_read_only_skill_file_outside_scripts_still_does_not_run(scoped):
    agent, run, skill = scoped
    agent.path_validator.add_read_only_path(str(skill))
    agent.path_validator.add_runnable_path(str(skill / "scripts"))
    result = run(str(skill / "helper.py"))
    assert result["status"] == "error"
    assert "helper" not in str(result.get("stdout", ""))


def test_withdrawing_the_grant_stops_the_script_running(scoped):
    agent, run, skill = scoped
    agent.path_validator.add_runnable_path(str(skill / "scripts"))
    agent.path_validator.remove_runnable_path(str(skill / "scripts"))
    assert run(str(skill / "scripts" / "build.py"))["status"] == "error"
