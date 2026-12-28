# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia computer-use`: only a person at a terminal who types the word turns it on."""

from __future__ import annotations

import argparse
import sys

import pytest

import gaia.computer.origin as origin
import gaia.computer.store as store_module
from gaia import computer_use_cli
from gaia.computer.gate import CapabilityStore
from gaia.computer.model import Level
from gaia.computer.origin import Process

OWN_TERMINAL = [
    Process("pwsh.exe", ["pwsh.exe"]),
    Process("WindowsTerminal.exe", None),
    Process("explorer.exe", None),
]


class FakeStore(CapabilityStore):
    saved: list = []
    level = Level.OFF

    def load(self) -> Level:
        return FakeStore.level

    def save(self, level: Level) -> None:
        FakeStore.saved.append(level)
        FakeStore.level = level


@pytest.fixture(autouse=True)
def fake_store(monkeypatch):
    FakeStore.saved = []
    FakeStore.level = Level.OFF
    monkeypatch.setattr(store_module, "saved_store", FakeStore)
    monkeypatch.delenv("GAIA_COMPUTER_USE", raising=False)
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    # The suite itself may run inside GAIA: each test says who started the command.
    monkeypatch.delenv(origin.AGENT_SHELL_ENV, raising=False)
    monkeypatch.setattr(origin, "read_chain", lambda: OWN_TERMINAL)
    monkeypatch.setattr(origin, "read_job_starters", lambda: [])
    return FakeStore


def _args(action, level="system"):
    return argparse.Namespace(computer_use_action=action, level=level)


def _tty(monkeypatch, is_tty: bool):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: is_tty, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: is_tty, raising=False)


def test_enable_refuses_without_a_terminal(monkeypatch, capsys):
    _tty(monkeypatch, False)
    monkeypatch.setattr("builtins.input", lambda _p: pytest.fail("must not ask"))
    assert computer_use_cli.handle(_args("enable")) == 2
    assert FakeStore.saved == []
    assert "interactive terminal" in capsys.readouterr().err


@pytest.mark.parametrize("level", ["system", "apps"])
def test_enable_saves_the_chosen_level_when_the_word_is_typed(monkeypatch, level):
    _tty(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda _p: " Enable ")
    assert computer_use_cli.handle(_args("enable", level)) == 0
    assert FakeStore.saved == [Level(level)]


@pytest.mark.parametrize("typed", ["", "yes", "y", "enabled"])
def test_anything_but_the_word_changes_nothing(monkeypatch, typed):
    _tty(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda _p: typed)
    assert computer_use_cli.handle(_args("enable")) == 1
    assert FakeStore.saved == []


def test_an_interrupted_prompt_changes_nothing(monkeypatch):
    _tty(monkeypatch, True)

    def interrupted(_p):
        raise EOFError

    monkeypatch.setattr("builtins.input", interrupted)
    assert computer_use_cli.handle(_args("enable")) == 1
    assert FakeStore.saved == []


def test_locked_off_refuses_enable(monkeypatch, capsys):
    _tty(monkeypatch, True)
    monkeypatch.setenv("GAIA_COMPUTER_USE", "off")
    monkeypatch.setattr("builtins.input", lambda _p: pytest.fail("must not ask"))
    assert computer_use_cli.handle(_args("enable")) == 1
    assert FakeStore.saved == []
    assert "locked off" in capsys.readouterr().err


def test_disable_saves_off_without_asking(monkeypatch):
    FakeStore.level = Level.APPS
    _tty(monkeypatch, False)
    assert computer_use_cli.handle(_args("disable")) == 0
    assert FakeStore.saved == [Level.OFF]


def test_status_reads_the_saved_level(capsys):
    FakeStore.level = Level.SYSTEM
    assert computer_use_cli.handle(_args("status")) == 0
    out = capsys.readouterr().out
    assert "Computer use: system" in out and "Action log:" in out
    assert FakeStore.saved == []


def test_the_cli_parses_both_commands():
    from gaia.cli import SOURCE_ONLY_COMMANDS, build_parser

    parser = build_parser()
    with pytest.raises(SystemExit) as missing:
        parser.parse_args(["computer-use"])
    assert missing.value.code == 2
    assert parser.parse_args(["computer-use", "status"]).computer_use_action == "status"
    args = parser.parse_args(["computer-use", "enable", "--level", "apps"])
    assert (args.action, args.computer_use_action, args.level) == (
        "computer-use",
        "enable",
        "apps",
    )
    assert parser.parse_args(["mcp", "computer"]).mcp_action == "computer"
    # The frozen app must offer both.
    assert "computer-use" not in SOURCE_ONLY_COMMANDS
    assert "mcp" not in SOURCE_ONLY_COMMANDS


def test_the_simulated_pc_reads_its_level_from_the_environment(monkeypatch, capsys):
    monkeypatch.undo()
    monkeypatch.delenv("GAIA_COMPUTER_USE", raising=False)
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    monkeypatch.setenv("GAIA_COMPUTER_SIM_LEVEL", "apps")
    assert computer_use_cli.handle(_args("status")) == 0
    assert "Computer use: apps" in capsys.readouterr().out
    assert computer_use_cli.handle(_args("disable")) == 1
    assert "GAIA_COMPUTER_SIM_LEVEL" in capsys.readouterr().err


def _refused_enable(monkeypatch, capsys) -> str:
    _tty(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda _p: pytest.fail("must not ask"))
    assert computer_use_cli.handle(_args("enable", "apps")) == 2
    assert FakeStore.saved == []
    err = capsys.readouterr().err
    assert "Nothing changed" in err
    assert "Settings > Safety and privacy > Computer use" in err
    assert "your own terminal, outside GAIA" in err
    return err


def test_enable_refuses_with_the_agent_shell_marker(monkeypatch, capsys):
    monkeypatch.setenv(origin.AGENT_SHELL_ENV, "1")
    assert origin.AGENT_SHELL_ENV in _refused_enable(monkeypatch, capsys)


@pytest.mark.parametrize(
    "ancestor",
    [
        Process("gaiacpp.exe", None),
        Process("gaia-agent.exe", ["gaia-agent.exe"]),
        Process("GAIA Agent UI.exe", None),
        Process("gaia-ui.exe", None),
        Process("gaia-cli.exe", ["gaia-cli.exe"]),
        Process("gaia.exe", ["gaia.exe", "chat", "--ui"]),
        Process("python.exe", ["python.exe", "-m", "gaia.ui.server"]),
        Process("python3.12.exe", ["python3.12.exe", "-m", "gaia.daemon"]),
        Process("python.exe", ["python.exe", r"C:\venv\Scripts\gaia.exe", "-p", "hi"]),
        Process("node.exe", ["node.exe", r"node_modules\@amd-gaia\agent\run.js"]),
    ],
)
def test_enable_refuses_when_gaia_started_it_at_any_depth(
    monkeypatch, capsys, ancestor
):
    chain = [Process("cmd.exe", ["cmd.exe"]), Process("pwsh.exe", None), ancestor]
    monkeypatch.setattr(origin, "read_chain", lambda: chain + OWN_TERMINAL)
    assert ancestor.name in _refused_enable(monkeypatch, capsys)


def test_enable_refuses_when_the_chain_cannot_be_read(monkeypatch, capsys):
    def unreadable():
        raise OSError("access denied")

    monkeypatch.setattr(origin, "read_chain", unreadable)
    err = _refused_enable(monkeypatch, capsys)
    assert "could not check" in err and "access denied" in err


def test_enable_refuses_when_an_interpreter_hides_what_it_runs(monkeypatch, capsys):
    chain = [Process("python.exe", None)] + OWN_TERMINAL
    monkeypatch.setattr(origin, "read_chain", lambda: chain)
    assert "could not check" in _refused_enable(monkeypatch, capsys)


def test_the_commands_own_launchers_are_not_its_caller(monkeypatch):
    tail = ["computer-use", "enable", "--level", "apps"]
    launchers = [
        Process("python.exe", ["python.exe", r"C:\venv\Scripts\gaia.exe"] + tail),
        Process("gaia.exe", ["gaia"] + tail),
    ]
    monkeypatch.setattr(sys, "argv", ["gaia"] + tail)
    monkeypatch.setattr(origin, "read_chain", lambda: launchers + OWN_TERMINAL)
    assert origin.started_inside_gaia() is None

    # The same launchers under an agent's shell are still refused.
    agent = [Process("sh.exe", ["sh.exe"]), Process("gaiacpp.exe", None)]
    monkeypatch.setattr(origin, "read_chain", lambda: launchers + agent)
    assert "gaiacpp.exe" in origin.started_inside_gaia()

    # A GAIA that hosts an agent does not end with this command's arguments.
    host = [Process("gaia.exe", ["gaia", "-p", "computer-use enable --level apps"])]
    monkeypatch.setattr(origin, "read_chain", lambda: host + OWN_TERMINAL)
    assert "gaia.exe" in origin.started_inside_gaia()


def test_a_python_that_is_not_gaia_is_someone_elses_program(monkeypatch):
    chain = [Process("python.exe", ["python.exe", "build.py"])] + OWN_TERMINAL
    monkeypatch.setattr(origin, "read_chain", lambda: chain)
    assert origin.started_inside_gaia() is None


def test_turning_it_off_works_from_inside_gaia(monkeypatch):
    FakeStore.level = Level.APPS
    monkeypatch.setenv(origin.AGENT_SHELL_ENV, "1")
    monkeypatch.setattr(origin, "read_chain", lambda: [Process("gaiacpp.exe", None)])
    assert computer_use_cli.handle(_args("disable")) == 0
    assert FakeStore.saved == [Level.OFF]


def test_the_real_chain_reads_on_this_machine():
    chain = origin.read_chain()
    assert chain and all(process.name for process in chain)


ENABLE = ["computer-use", "enable", "--level", "apps"]
EXPLORER = Process("explorer.exe", None)
PWSH = Process("pwsh.exe", ["pwsh.exe"])
VENV = r"C:\work\.venv\Scripts"

# Every way a person runs the command on Windows: none may be refused.
PERSON_STARTS = {
    "the installed gaia.exe, typed in PowerShell": [PWSH, EXPLORER],
    "pip's gaia.exe, which starts Python": [
        Process("gaia.exe", ["gaia"] + ENABLE),
        PWSH,
        Process("WindowsTerminal.exe", None),
        EXPLORER,
    ],
    "pip's gaia.exe in a virtual environment": [
        Process("python.exe", [VENV + r"\python.exe", VENV + r"\gaia.exe"] + ENABLE),
        Process("gaia.exe", [VENV + r"\gaia.exe"] + ENABLE),
        Process("cmd.exe", ["cmd.exe"]),
        EXPLORER,
    ],
    "python -m gaia.cli in a virtual environment": [
        Process("python.exe", ["python", "-m", "gaia.cli"] + ENABLE),
        PWSH,
        EXPLORER,
    ],
    "the py launcher": [
        Process("py.exe", ["py", "-m", "gaia.cli"] + ENABLE),
        PWSH,
        EXPLORER,
    ],
    "uv run": [
        Process("python.exe", [VENV + r"\python.exe", VENV + r"\gaia.exe"] + ENABLE),
        Process("gaia.exe", ["gaia"] + ENABLE),
        Process("uv.exe", ["uv", "run", "gaia"] + ENABLE),
        PWSH,
        EXPLORER,
    ],
    "VS Code's terminal": [
        Process("gaia.exe", ["gaia"] + ENABLE),
        PWSH,
        Process("Code.exe", None),
        Process("Code.exe", None),
        EXPLORER,
    ],
    "another Electron app's terminal": [
        PWSH,
        Process("electron.exe", [r"C:\apps\hyper\electron.exe", "."]),
        EXPLORER,
    ],
    "a shell a Python script opened": [
        PWSH,
        Process("python.exe", ["python.exe", r"tools\shell.py"]),
        EXPLORER,
    ],
}

# The same commands once GAIA is what started them.
GAIA_STARTS = {
    "the desktop app's terminal panel": [
        Process("gaia.exe", ["gaia"] + ENABLE),
        PWSH,
        Process("gaia-ui.exe", None),
        EXPLORER,
    ],
    "the desktop app's dev build": [
        PWSH,
        Process(
            "electron.exe",
            [
                r"C:\src\gaia\src\gaia\apps\webui\node_modules\electron\dist\electron.exe",
                ".",
            ],
        ),
        EXPLORER,
    ],
    "the native agent's shell": [
        Process("python.exe", [VENV + r"\python.exe", VENV + r"\gaia.exe"] + ENABLE),
        Process("gaia.exe", ["gaia"] + ENABLE),
        Process("bash.exe", ["bash", "-c", "gaia computer-use enable --level apps"]),
        Process("gaiacpp.exe", None),
        Process("gaia-cli.exe", ["gaia-cli.exe"]),
        PWSH,
    ],
    "the Agent UI backend's shell": [
        Process("gaia.exe", ["gaia"] + ENABLE),
        Process("cmd.exe", ["cmd.exe", "/c", "gaia computer-use enable --level apps"]),
        Process("python.exe", ["python.exe", "-m", "gaia.ui.server"]),
        PWSH,
    ],
    "a shell under gaia chat": [
        Process("cmd.exe", ["cmd.exe"]),
        Process("python.exe", [VENV + r"\python.exe", VENV + r"\gaia.exe", "chat"]),
        Process("gaia.exe", ["gaia", "chat"]),
        PWSH,
    ],
    "the terminal app's own shell": [
        Process("cmd.exe", ["cmd.exe"]),
        Process("gaia-cli.exe", ["gaia-cli.exe"]),
        PWSH,
    ],
    "an Electron that hides its path": [PWSH, Process("electron.exe", None), EXPLORER],
}


@pytest.mark.parametrize("name", sorted(PERSON_STARTS))
def test_every_way_a_person_runs_the_command_may_turn_it_on(monkeypatch, name):
    monkeypatch.setattr(sys, "argv", ["gaia"] + ENABLE)
    monkeypatch.setattr(origin, "read_chain", lambda: PERSON_STARTS[name])
    assert origin.started_inside_gaia() is None
    _tty(monkeypatch, True)
    monkeypatch.setattr("builtins.input", lambda _p: "enable")
    assert computer_use_cli.handle(_args("enable", "apps")) == 0
    assert FakeStore.saved == [Level.APPS]


@pytest.mark.parametrize("name", sorted(GAIA_STARTS))
def test_the_same_command_started_by_gaia_is_refused(monkeypatch, capsys, name):
    monkeypatch.setattr(sys, "argv", ["gaia"] + ENABLE)
    monkeypatch.setattr(origin, "read_chain", lambda: GAIA_STARTS[name])
    _refused_enable(monkeypatch, capsys)


def test_gaia_having_started_the_job_refuses_even_when_the_chain_was_cut(
    monkeypatch, capsys
):
    # Git Bash can leave a command with no parent above its shell.
    monkeypatch.setattr(origin, "read_chain", lambda: [Process("bash.exe", ["bash"])])
    monkeypatch.setattr(
        origin, "read_job_starters", lambda: [Process("gaiacpp.exe", None)]
    )
    assert "gaiacpp.exe" in _refused_enable(monkeypatch, capsys)


def test_a_job_someone_else_started_does_not_refuse(monkeypatch):
    starters = [Process("svchost.exe", None), Process("explorer.exe", None)]
    monkeypatch.setattr(origin, "read_job_starters", lambda: starters)
    assert origin.started_inside_gaia() is None


def test_a_virtual_environments_own_job_is_not_gaia_starting_it(monkeypatch):
    # A venv's python.exe runs the real one in a job, with the same arguments.
    launcher = Process("python.exe", ["python", "-m", "gaia.cli"] + ENABLE)
    monkeypatch.setattr(sys, "argv", ["cli.py"] + ENABLE)
    monkeypatch.setattr(origin, "read_chain", lambda: [launcher] + OWN_TERMINAL)
    monkeypatch.setattr(origin, "read_job_starters", lambda: [launcher])
    assert origin.started_inside_gaia() is None


def test_a_job_that_cannot_be_read_refuses(monkeypatch, capsys):
    def unreadable():
        raise OSError("QueryInformationJobObject failed")

    monkeypatch.setattr(origin, "read_job_starters", unreadable)
    assert "QueryInformationJobObject" in _refused_enable(monkeypatch, capsys)


PS_TABLE = """\
      PID    PPID    PGID     WINPID   TTY         UID    STIME COMMAND
    24485   24482   24482      23232  ?         197609 15:39:26 /usr/bin/bash
S   24509   24485   24482      54676  pty0      197609 15:39:49 /usr/bin/ps
    24482       1   24482      32144  ?         197609 15:39:26 /usr/bin/bash
"""


def test_git_bashs_own_list_says_who_started_a_shell_windows_lost_track_of():
    assert origin.msys_parent(PS_TABLE, 23232) == 32144
    assert origin.msys_parent(PS_TABLE, 54676) == 23232
    # The first shell has no one above it in that list.
    assert origin.msys_parent(PS_TABLE, 32144) is None
    with pytest.raises(LookupError):
        origin.msys_parent(PS_TABLE, 999)


def test_the_real_job_reads_on_this_machine():
    assert all(process.name for process in origin.read_job_starters())
