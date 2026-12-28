# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia computer-use`: only a person at a terminal who types the word turns it on."""

from __future__ import annotations

import argparse
import sys

import pytest

import gaia.computer.store as store_module
from gaia import computer_use_cli
from gaia.computer.gate import CapabilityStore
from gaia.computer.model import Level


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
