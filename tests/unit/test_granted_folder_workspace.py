# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A folder allowed mid-chat becomes the working folder of a chat with none (#10295).

Only *where* the chat works moves. What it may reach stays the validator's, so
none of these tests may see a path become reachable that the user did not allow.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.tools.file_tools import FileSearchToolsMixin
from gaia.agents.tools.search_scope import search_roots
from gaia.agents.tools.shell_tools import ShellToolsMixin
from gaia.agents.tools.workspace_paths import _workspace_default, _workspace_target
from gaia.security import PathValidator


class _Console:
    def __init__(self, answer, full_access=False):
        self.answer = answer
        self.full_access = full_access
        self.asked = []

    def confirm_tool_execution(self, tool_name, args):
        self.asked.append(args)
        return self.answer


class _Bare(Agent, FileSearchToolsMixin, ShellToolsMixin):
    def _register_tools(self):
        pass


@pytest.fixture
def documents(tmp_path, monkeypatch):
    # tmp_path lives in the system temp dir, which is never askable.
    monkeypatch.setattr(
        "gaia.security._system_temp_roots", lambda: {str(tmp_path / "systemp")}
    )
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    gaia_home = tmp_path / "gaia_home"
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    folder = gaia_home / "documents"
    folder.mkdir(parents=True)
    return folder.resolve()


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / "main.py").write_text("def parse_updated():\n    pass\n")
    return folder.resolve()


def _agent(working_directory, answer=True, allowed=(), full_access=False):
    agent = object.__new__(_Bare)
    agent.console = _Console(answer, full_access=full_access)
    agent._turn_seq = 0
    agent._refused_paths = []
    agent._confirmation_wait_s = 0.0
    agent._shell_session = None
    agent._granted_workspace = None
    agent.config = SimpleNamespace(working_directory=working_directory)
    agent.path_validator = PathValidator(allowed_paths=[str(p) for p in allowed])
    agent._install_path_access_prompt()
    return agent


def _new_turn(agent, documents):
    """What the Agent UI does before each turn of a chat with no folder chip."""
    agent.config.working_directory = str(documents)
    agent._turn_seq += 1
    agent._keep_granted_folder()


def test_allowed_folder_becomes_where_search_and_shell_start(documents, project):
    agent = _agent(str(documents), allowed=[documents])

    assert agent.path_validator.is_path_allowed(str(project)) is True

    assert _workspace_default(agent) == str(project)
    assert _workspace_target(agent, "main.py") == project / "main.py"
    assert agent._search_roots()[0] == project
    assert Path(agent.shell_session.cwd).resolve() == project


def test_an_idle_shell_moves_to_the_allowed_folder(documents, project):
    agent = _agent(str(documents), allowed=[documents])
    assert Path(agent.shell_session.cwd).resolve() == documents

    assert agent.path_validator.is_path_allowed(str(project)) is True

    assert Path(agent.shell_session.cwd).resolve() == project


def test_a_shell_the_model_moved_stays_where_it_is(documents, project, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    agent = _agent(str(documents), allowed=[documents, elsewhere])
    assert agent.shell_session.set_cwd(str(elsewhere)) is True

    assert agent.path_validator.is_path_allowed(str(project)) is True

    assert Path(agent.shell_session.cwd).resolve() == elsewhere.resolve()


def test_the_next_turn_keeps_the_allowed_folder(documents, project):
    agent = _agent(str(documents), allowed=[documents])
    assert agent.path_validator.is_path_allowed(str(project)) is True

    _new_turn(agent, documents)

    assert _workspace_default(agent) == str(project)
    assert agent._search_roots()[0] == project


@pytest.mark.parametrize("withdraw", ["remove", "withhold"])
def test_a_withdrawn_folder_is_left_and_stays_out_of_reach(
    documents, project, withdraw
):
    agent = _agent(str(documents), allowed=[documents])
    assert agent.path_validator.is_path_allowed(str(project)) is True
    assert Path(agent.shell_session.cwd).resolve() == project

    if withdraw == "remove":
        agent.path_validator.remove_allowed_path(str(project))
    else:
        agent.path_validator.withhold_path(str(project))
    _new_turn(agent, documents)

    assert agent._granted_workspace is None
    assert _workspace_default(agent) == str(documents)
    assert project not in agent._search_roots()
    assert Path(agent.shell_session.cwd).resolve() == documents
    assert not agent.path_validator.is_path_allowed(str(project), prompt_user=False)


def test_a_withdrawn_folder_is_left_even_without_a_ui_reset(documents, project):
    agent = _agent(str(documents), allowed=[documents])
    assert agent.path_validator.is_path_allowed(str(project)) is True

    agent.path_validator.remove_allowed_path(str(project))
    agent._turn_seq += 1
    agent._keep_granted_folder()

    assert _workspace_default(agent) == str(documents)


def test_working_there_alone_grants_nothing(documents, project):
    agent = _agent(str(documents), allowed=[documents])

    # Adopted without the validator recording a grant, as if it were wrong.
    agent._adopt_granted_folder(project)

    assert not agent.path_validator.is_path_allowed(str(project), prompt_user=False)
    assert project not in search_roots(agent, project)
    assert agent._session_start_cwd() is None
    # And the next turn notices the folder was never allowed.
    _new_turn(agent, documents)
    assert agent._granted_workspace is None
    assert _workspace_default(agent) == str(documents)


def test_no_folder_allowed_leaves_the_chat_alone(documents):
    agent = _agent(str(documents), allowed=[documents])

    _new_turn(agent, documents)

    assert _workspace_default(agent) == str(documents)
    assert agent._granted_workspace is None


def test_a_chat_with_its_own_folder_keeps_it(documents, project, tmp_path):
    chip = tmp_path / "chip"
    chip.mkdir()
    agent = _agent(str(chip), allowed=[chip, documents])

    assert agent.path_validator.is_path_allowed(str(project)) is True

    assert agent.config.working_directory == str(chip)


def test_an_allowed_file_does_not_move_the_chat(documents, project):
    agent = _agent(str(documents), allowed=[documents])

    assert agent.path_validator.is_path_allowed(str(project / "main.py")) is True

    assert agent.config.working_directory == str(documents)


def test_a_declined_folder_does_not_move_the_chat(documents, project):
    agent = _agent(str(documents), answer=False, allowed=[documents])

    assert agent.path_validator.is_path_allowed(str(project)) is False

    assert agent.config.working_directory == str(documents)
    assert agent._granted_workspace is None


def test_full_access_grants_do_not_move_the_chat(documents, project):
    agent = _agent(str(documents), allowed=[documents], full_access=True)

    assert agent._confirm_path_access(project) is True

    assert agent.console.asked == []
    assert agent.config.working_directory == str(documents)


def test_the_home_folder_never_becomes_the_working_folder(documents):
    agent = _agent(str(documents), allowed=[documents])

    agent._adopt_granted_folder(Path.home())

    assert agent.config.working_directory == str(documents)
