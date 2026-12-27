# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The installed gaia doesn't offer commands its build can't run (#7337)."""

import sys

import pytest

from gaia import cli
from installer.core.smoke_test import BROKEN_START


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr("gaia.frozen.is_frozen", lambda: True)


@pytest.mark.parametrize(
    "argv",
    [
        ["youtube", "--download-transcript", "https://youtu.be/x"],
        ["youtube"],  # its required flag missing: still the plain answer
        ["perf-vis", "server.log"],
        ["--verbose", "perf-vis", "a.log", "b.log"],
    ],
)
def test_the_installed_gaia_refuses_in_one_line(frozen, argv):
    message = cli._source_only_message(argv)

    assert message is not None
    assert "\n" not in message
    assert "/docs/reference/dev" in message
    assert not any(mark in message for mark in BROKEN_START), message


@pytest.mark.parametrize("argv", [["chat"], ["init", "--check"], ["kill"], []])
def test_other_commands_are_not_refused(frozen, argv):
    assert cli._source_only_message(argv) is None


def test_a_source_install_still_runs_them():
    assert cli._source_only_message(["perf-vis", "server.log"]) is None
    assert cli._source_only_message(["youtube", "--download-transcript", "u"]) is None


def test_the_installed_gaia_hides_them_from_help(frozen, capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["-h"])
    usage = capsys.readouterr().out

    for command in cli.SOURCE_ONLY_COMMANDS:
        assert command not in usage


def test_a_source_install_lists_them_in_help(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["-h"])
    usage = capsys.readouterr().out

    for command in cli.SOURCE_ONLY_COMMANDS:
        assert command in usage


def test_main_exits_with_the_refusal(frozen, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["gaia", "perf-vis", "server.log"])
    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "isn't part of this GAIA install" in err
    assert "matplotlib" not in err


def test_agent_init_names_no_pip_in_the_installed_gaia(frozen, tmp_path, capsys):
    from argparse import Namespace

    from gaia import cli_agent

    cli_agent.cmd_init(
        Namespace(
            name="demo",
            language="python",
            output=str(tmp_path),
            layout="flat",
            force=False,
        )
    )
    out = capsys.readouterr().out

    assert "pip install" not in out
    assert "/docs/guides/custom-agent" in out
