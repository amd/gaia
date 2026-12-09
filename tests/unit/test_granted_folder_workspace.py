"""A folder allowed mid-chat becomes the working folder of a chat that had none (#10295)."""

from types import SimpleNamespace

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.tools.search_scope import search_roots
from gaia.agents.tools.workspace_paths import _workspace_default, _workspace_target
from gaia.security import PathValidator


class _Console:
    full_access = False

    def __init__(self, answer):
        self.answer = answer
        self.asked = []

    def confirm_tool_execution(self, tool_name, args):
        self.asked.append(args)
        return self.answer


class _Bare(Agent):
    def _register_tools(self):
        pass


@pytest.fixture
def documents(tmp_path, monkeypatch):
    home = tmp_path / "gaia_home"
    monkeypatch.setenv("GAIA_HOME", str(home))
    folder = home / "documents"
    folder.mkdir(parents=True)
    return folder.resolve()


def _agent(working_directory, answer=True, allowed=()):
    agent = object.__new__(_Bare)
    agent.console = _Console(answer)
    agent._turn_seq = 0
    agent._refused_paths = []
    agent._confirmation_wait_s = 0.0
    agent.config = SimpleNamespace(working_directory=working_directory)
    agent.path_validator = PathValidator(allowed_paths=[str(p) for p in allowed])
    return agent


def test_allowed_folder_replaces_the_documents_default(documents, tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    agent = _agent(str(documents), allowed=[documents])

    assert agent._confirm_path_access(project) is True
    # As the validator records an approved path.
    agent.path_validator.allowed_paths.add(project.resolve())

    assert _workspace_default(agent) == str(project.resolve())
    assert _workspace_target(agent, "main.py") == project.resolve() / "main.py"
    assert search_roots(agent, project.resolve())[0] == project.resolve()


def test_a_chat_with_its_own_folder_keeps_it(documents, tmp_path):
    chip = tmp_path / "chip"
    chip.mkdir()
    project = tmp_path / "proj"
    project.mkdir()
    agent = _agent(str(chip), allowed=[chip, documents])

    assert agent._confirm_path_access(project) is True

    assert agent.config.working_directory == str(chip)


def test_an_allowed_file_does_not_move_the_chat(documents, tmp_path):
    note = tmp_path / "note.txt"
    note.write_text("x")
    agent = _agent(str(documents), allowed=[documents])

    assert agent._confirm_path_access(note) is True

    assert agent.config.working_directory == str(documents)


def test_a_declined_folder_does_not_move_the_chat(documents, tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    agent = _agent(str(documents), answer=False, allowed=[documents])

    assert agent._confirm_path_access(project) is False

    assert agent.config.working_directory == str(documents)
