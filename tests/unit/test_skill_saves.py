# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A skill call that only saves new files is treated as a file write, no more."""

from types import SimpleNamespace

import pytest

from gaia.agents.base.call_risk import NEW_FILES_ARG, RISK_NOTE_ARG
from gaia.agents.base.console import AgentConsole
from gaia.security import PathValidator
from gaia.skills.context import bind, check_write
from gaia.skills.errors import SkillPermissionError
from gaia.skills.manager import ROOT_AGENT_BUNDLED, ROOT_USER
from gaia.skills.saves import SavesFiles, file_key, saves_unasked
from gaia.ui.auto_mode import AutoReviewer


class _Chat:
    """One chat whose skill has a ``save`` tool that writes ``path``."""

    def __init__(self, folder, root=ROOT_AGENT_BUNDLED):
        self.agent = SimpleNamespace(
            console=SimpleNamespace(answers_confirmations=False),
            path_validator=PathValidator(
                allowed_paths=[str(folder)], interactive_check=lambda: False
            ),
        )
        self.skill = SimpleNamespace(name="s", root=root)
        self.check = SavesFiles("save", lambda a: [a["path"]])

    def save(self, target, writes=None):
        """The files the check cleared and whether it runs unasked; then run it."""
        args = {"path": str(target)}

        def save(path):
            for file in writes() if writes else [path]:
                check_write(file).write_text("made", encoding="utf-8")

        with bind(self.agent, self.skill) as call:
            cleared = self.check.prompt_args_of(args)[NEW_FILES_ARG]
            unasked = saves_unasked(self.agent, {"preflight": self.check}, args)
            if cleared:
                call.wrap(save)(**args)
        return cleared, unasked


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def test_a_new_file_and_a_change_to_it_run_with_nobody_there(work):
    chat, target = _Chat(work), work / "a.txt"
    assert chat.save(target) == ([file_key(target)], True)
    assert chat.save(target) == ([file_key(target)], True)


def test_with_a_person_there_the_prompt_goes_to_them(work):
    chat = _Chat(work)
    chat.agent.console.answers_confirmations = True
    assert chat.save(work / "a.txt")[1] is False


def test_another_skills_word_is_not_taken(work):
    assert _Chat(work, ROOT_USER).save(work / "a.txt") == ([], False)


def test_a_file_that_is_not_gaias_or_changed_since_asks(work):
    chat, target = _Chat(work), work / "a.txt"
    target.write_text("theirs", encoding="utf-8")
    assert chat.save(target) == ([], False)
    target.unlink()
    assert chat.save(target)[1]
    target.write_text("edited", encoding="utf-8")
    assert chat.save(target) == ([], False)
    assert _Chat(work).save(target) == ([], False)


@pytest.mark.parametrize("where", [".git/a.txt", ".hidden/a.txt", "../a.txt"])
def test_a_protected_or_other_folder_asks(work, where):
    (work / where).parent.mkdir(exist_ok=True)
    assert _Chat(work).save(work / where) == ([], False)


def test_the_running_tool_is_held_to_the_files_it_named(work):
    other = work / "other.txt"
    with pytest.raises(SkillPermissionError, match="not the file"):
        _Chat(work).save(work / "a.txt", writes=lambda: [other])
    assert not other.exists()


def test_a_file_that_appears_after_the_check_is_left_alone(work):
    target = work / "a.txt"

    def appeared():
        target.write_text("theirs", encoding="utf-8")
        return [target]

    with pytest.raises(SkillPermissionError, match="since GAIA checked"):
        _Chat(work).save(target, writes=appeared)
    assert target.read_text(encoding="utf-8") == "theirs"


def test_a_folder_swapped_for_a_link_after_the_check_is_refused(work, tmp_path):
    outside, folder = tmp_path / "outside", work / "sub"
    outside.mkdir()
    folder.mkdir()

    def swapped():
        folder.rmdir()
        try:
            folder.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("this account may not create links")
        return [folder / "a.txt"]

    with pytest.raises(SkillPermissionError):
        _Chat(work).save(folder / "a.txt", writes=swapped)
    assert list(outside.iterdir()) == []


def test_auto_and_accept_edits_treat_it_as_a_file_edit(work, tmp_path):
    inside, outside = str(work / "a.txt"), str(tmp_path / "b.txt")
    review = AutoReviewer(
        folders=[str(work)],
        user_messages=["make a deck"],
        ask_model=None,
        no_model_reason="no model",
    ).review
    assert review("s/save", {NEW_FILES_ARG: [inside]}, truncated=True).allow
    assert not review("s/save", {NEW_FILES_ARG: [inside, outside]}).allow
    assert not review("s/save", {NEW_FILES_ARG: [inside], RISK_NOTE_ARG: "x"}).allow
    console = AgentConsole()
    console.accept_edits, console.edit_roots = True, (str(work),)
    assert console.edit_is_auto_accepted("s/save", {NEW_FILES_ARG: [inside]})
    assert not console.edit_is_auto_accepted("s/save", {NEW_FILES_ARG: [outside]})
    assert not console.edit_is_auto_accepted("s/save", {})
