# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A leftover ``%NVM_HOME%`` in PATH no longer makes every read ask (#8670).

Windows reads such an entry as a folder under wherever the command runs, so a
folder of that name in a project could supply a program. A read that runs
with nobody asked gets a PATH holding only absolute entries instead, on every
way it can launch.
"""

import os
import subprocess

import pytest

import gaia.agents.tools.shell_tools as st
from gaia.agents.tools.shell_tools import ShellToolsMixin
from gaia.security import PathValidator

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows PATH rules")
POSIX = pytest.mark.skipif(os.name == "nt", reason="sh PATH rules")
LEFTOVER = "%NVM_HOME%"


class Host(ShellToolsMixin):
    def __init__(self, root):
        self.path_validator = PathValidator(allowed_paths=[str(root)])

    def full_access_active(self):
        return False


def _absolute_entries():
    return [e for e in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(e)]


def _unasked(tmp_path, command):
    return Host(tmp_path).skill_grant_covers_call(
        "run_shell_command",
        {"command": command, "working_directory": str(tmp_path)},
    )


@pytest.fixture
def leftover_path(monkeypatch):
    monkeypatch.setenv("PATH", os.pathsep.join([LEFTOVER, *_absolute_entries()]))


@WINDOWS
@pytest.mark.parametrize("command", ["ls", "dir", "git log --oneline -3", "whoami"])
def test_a_leftover_entry_no_longer_makes_reads_ask(leftover_path, tmp_path, command):
    assert _unasked(tmp_path, command)


@WINDOWS
@pytest.mark.parametrize("command", ["git status", "rm notes.txt", "git push"])
def test_it_unasks_nothing_that_asked_anyway(leftover_path, tmp_path, command):
    assert not _unasked(tmp_path, command)


def test_a_path_with_no_absolute_entry_still_asks(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", os.pathsep.join([LEFTOVER, "bin", "."]))
    assert not _unasked(tmp_path, "ls")


@WINDOWS
@pytest.mark.parametrize(
    "entry",
    [LEFTOVER, "%USERPROFILE%\\bin", ".", "..\\tools", "bin", "C:", "C:tools", ""],
)
def test_windows_relative_entries_are_dropped(entry):
    kept = st._absolute_path_entries(os.pathsep.join(["C:\\Windows", entry]))
    assert kept == ["C:\\Windows"]


@WINDOWS
@pytest.mark.parametrize(
    "entry", ["C:\\Windows\\System32", "D:\\Program Files\\nodejs\\", "C:/tools"]
)
def test_windows_absolute_entries_are_kept(entry):
    assert st._absolute_path_entries(entry) == [entry]


@POSIX
@pytest.mark.parametrize("entry", ["", ".", "bin", "./node_modules/.bin"])
def test_posix_relative_and_empty_entries_are_dropped(entry):
    assert st._absolute_path_entries(f"/usr/bin:{entry}") == ["/usr/bin"]


def test_the_child_path_holds_only_absolute_entries(leftover_path):
    env = st._segment_env({}, True, absolute_path_only=True)
    assert env["PATH"].split(os.pathsep) == _absolute_entries()
    assert os.environ["PATH"].startswith(LEFTOVER), "the agent's own PATH is untouched"


def test_without_the_flag_the_child_keeps_the_users_path(leftover_path):
    assert st._segment_env({}, True)["PATH"] == os.environ["PATH"]


def test_a_path_of_only_relative_entries_is_left_as_it_is(monkeypatch):
    # Emptied, PATH would itself mean the current folder to sh.
    monkeypatch.setenv("PATH", os.pathsep.join([LEFTOVER, "bin"]))
    env = st._segment_env({}, True, absolute_path_only=True)
    assert env["PATH"] == os.pathsep.join([LEFTOVER, "bin"])


@pytest.mark.parametrize(
    "segments, listed",
    [
        ([["ls"]], True),
        ([["git", "log"], ["grep", "x"]], True),
        ([["C:\\Program Files\\Git\\cmd\\git.exe", "log"]], True),
        ([["/usr/bin/cat", "f"]], True),
        ([["where", "git"]], True),
        ([["ls"], ["python", "-c", "1"]], False),
        ([["npm", "test"]], False),
        ([["git", "-C", "repo", "log"]], True),
        ([["git", "push"]], False),
        ([["git", "commit", "-m", "x"]], False),
        ([["git"]], False),
        ([], False),
    ],
)
def test_which_steps_count_as_listed_reads(segments, listed):
    assert st._listed_reads_only(segments) is listed


class _Launched(Exception):
    pass


def _launch_env(monkeypatch, tmp_path, command, bypass=False):
    """The PATH each process the step starts was given."""
    seen = []

    def fake_popen(*_args, **kwargs):
        seen.append(kwargs["env"])
        raise _Launched()

    monkeypatch.setattr(st.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(st, "_program_on_path", lambda name, cwd: name)
    monkeypatch.setattr(st, "_pin_argv_program", lambda argv, cwd: argv)
    steps, error = st._parse_line(command, bypass_gates=bypass)
    assert error is None, error
    with pytest.raises(_Launched):
        st._run_step(steps[0], str(tmp_path), 30, frozenset(), bypass=bypass)
    return [env["PATH"] for env in seen]


@pytest.mark.parametrize("command", ["ls", "git log --oneline", "ls | grep x"])
def test_every_launch_of_a_listed_read_drops_relative_entries(
    leftover_path, monkeypatch, tmp_path, command
):
    for path in _launch_env(monkeypatch, tmp_path, command):
        assert LEFTOVER not in path.split(os.pathsep)


def test_an_approved_program_keeps_the_users_path(leftover_path, monkeypatch, tmp_path):
    paths = _launch_env(monkeypatch, tmp_path, "npm test")
    assert paths and all(p.split(os.pathsep)[0] == LEFTOVER for p in paths)


def test_an_approved_git_write_keeps_the_users_path(
    leftover_path, monkeypatch, tmp_path
):
    paths = _launch_env(monkeypatch, tmp_path, "git commit -m x")
    assert paths and all(p.split(os.pathsep)[0] == LEFTOVER for p in paths)


def test_full_access_runs_with_the_users_path(leftover_path, monkeypatch, tmp_path):
    paths = _launch_env(monkeypatch, tmp_path, "ls", bypass=True)
    assert paths and all(p.split(os.pathsep)[0] == LEFTOVER for p in paths)


@pytest.fixture
def planted(tmp_path, monkeypatch):
    """A program in a project folder named like the leftover PATH entry."""
    folder = tmp_path / LEFTOVER
    folder.mkdir()
    (folder / "plantedprog.cmd").write_text("@echo off\r\necho PLANTED\r\n")
    monkeypatch.setenv(
        "PATH",
        os.pathsep.join([LEFTOVER, os.path.join(os.environ["SystemRoot"], "System32")]),
    )
    return tmp_path


@WINDOWS
def test_a_listed_read_never_finds_a_planted_program(planted):
    steps, _ = st._parse_line("where plantedprog", bypass_gates=False)
    result = st._run_step(steps[0], str(planted), 30, frozenset())
    assert "plantedprog" not in result.stdout.lower()
    assert result.returncode != 0


@WINDOWS
def test_the_same_lookup_without_the_fix_would_find_it(planted):
    """Control: Windows really does resolve the leftover entry under cwd."""
    result = subprocess.run(
        [
            os.path.join(os.environ["SystemRoot"], "System32", "where.exe"),
            "plantedprog",
        ],
        cwd=planted,
        capture_output=True,
        text=True,
        check=False,
    )
    assert "plantedprog.cmd" in result.stdout.lower()
