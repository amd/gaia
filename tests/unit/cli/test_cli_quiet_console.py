# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A one-shot command prints its own messages; log lines go to the log file."""

import logging
import sys

import pytest
import requests

from gaia import cli, harness_cli
from gaia.llm import custom_models_cli
from gaia.llm.lemonade_client import LemonadeClientError
from gaia.logger import configure, get_logger

log_manager = configure()


@pytest.fixture
def console(monkeypatch, tmp_path):
    """The console handler at its starting level, and a log file of the test's own."""
    handler, saved_file = log_manager.console_handler, log_manager.log_file
    saved = (handler.stream, handler.level)
    handler.stream = sys.stderr
    handler.setLevel(logging.NOTSET)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    log_manager.set_log_file(tmp_path / "gaia.log")
    yield tmp_path / "gaia.log"
    handler.stream = saved[0]
    handler.setLevel(saved[1])
    log_manager.set_log_file(saved_file)


def _main(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["gaia", *argv])
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    return stopped.value.code


@pytest.mark.parametrize(
    "extra,shown", [([], False), (["--attempts", "2"], False), (["--debug"], True)]
)
def test_a_failed_print_run_shows_only_its_own_line(
    monkeypatch, capsys, console, extra, shown
):
    def run(args, harness):
        get_logger("gaia.llm.lemonade_manager").error("HTTPConnectionPool refused")
        print("❌ gaia -p: The model server isn't answering.", file=sys.stderr)
        return 1

    monkeypatch.setattr(harness_cli, "run_print", run)
    assert _main(monkeypatch, ["-p", "hi", *extra]) == 1
    err = capsys.readouterr().err
    assert ("HTTPConnectionPool" in err) is shown
    assert "isn't answering" in err
    assert "HTTPConnectionPool refused" in console.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "argv,shown",
    [
        (["llm", "hi"], False),
        (["prompt", "hi"], False),
        (["chat", "-q", "hi"], False),
        (["download", "--list"], False),
        (["model", "list"], False),
        (["llm", "hi", "--logging-level", "INFO"], True),
        (["chat", "-q", "hi", "--debug"], True),
        (["chat", "--ui"], True),
        (["daemon", "start"], True),
        (["api", "start"], True),
        ([], True),
    ],
)
def test_who_shows_log_lines(argv, shown):
    args = cli.build_parser(argv).parse_args(argv)
    args.print_passthrough = []
    assert cli._shows_log_lines(args) is shown


def test_choosing_gaiapy_says_why_gaiacpp_was_saved(monkeypatch, capsys, console):
    argv = ["config", "set", "flagship_agent", "gaiapy"]
    monkeypatch.setattr(sys, "argv", ["gaia", *argv])
    cli.main(argv)
    out, err = capsys.readouterr()
    assert "Set flagship_agent = gaiacpp" in out
    assert "gaiapy is now part of gaiacpp" in out
    assert "Saved GAIA config" not in err


@pytest.mark.parametrize("refused", [True, False])
def test_model_check_keeps_the_connection_error_out_of_its_message(
    monkeypatch, refused
):
    class Client:
        def get_system_info(self):
            if not refused:
                raise LemonadeClientError("Request failed with status 500")
            cause = requests.exceptions.ConnectionError("HTTPConnectionPool")
            raise LemonadeClientError(f"Request failed: {cause}") from cause

    monkeypatch.setattr(custom_models_cli, "_client", Client)
    with pytest.raises(custom_models_cli._ServerError) as error:
        custom_models_cli._system_info()
    assert "HTTPConnectionPool" not in str(error.value)
    assert ("status 500" in str(error.value)) is not refused


def test_stats_keeps_the_connection_error_out_of_its_message(
    monkeypatch, capsys, console
):
    def refused(self):
        cause = requests.exceptions.ConnectionError("HTTPConnectionPool")
        raise LemonadeClientError(f"Request failed: {cause}") from cause

    monkeypatch.setattr(cli.GaiaCliClient, "get_stats", refused)
    assert _main(monkeypatch, ["stats", "--no-lemonade-check"]) == 1
    err = capsys.readouterr().err
    assert "isn't running" in err and "HTTPConnectionPool" not in err
