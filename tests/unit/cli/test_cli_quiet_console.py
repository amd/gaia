# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A one-shot command prints its own messages; log lines go to the log file."""

import json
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
    saved = (handler.stream, handler.level, handler.formatter)
    handler.stream = sys.stderr
    handler.setLevel(logging.NOTSET)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    log_manager.set_log_file(tmp_path / "gaia.log")
    yield tmp_path / "gaia.log"
    handler.stream = saved[0]
    handler.setLevel(saved[1])
    handler.setFormatter(saved[2])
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
        (["talk", "--index", "missing.pdf"], True),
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
            cause = requests.exceptions.ConnectionError(
                "HTTPConnectionPool", ConnectionRefusedError()
            )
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
        cause = requests.exceptions.ConnectionError(
            "HTTPConnectionPool", ConnectionRefusedError()
        )
        raise LemonadeClientError(f"Request failed: {cause}") from cause

    monkeypatch.setattr(cli.GaiaCliClient, "get_stats", refused)
    assert _main(monkeypatch, ["stats", "--no-lemonade-check"]) == 1
    err = capsys.readouterr().err
    assert "isn't running" in err and "HTTPConnectionPool" not in err


@pytest.mark.parametrize(
    "flags,level",
    [
        (["--logging-level", "INFO"], logging.INFO),
        (["--logging-level", "DEBUG"], logging.DEBUG),
        (["--debug"], logging.DEBUG),
    ],
)
def test_custom_chat_honors_requested_log_level(
    monkeypatch, capsys, console, flags, level
):
    def run(*args):
        get_logger(f"gaia.agents.sample.{level}").log(level, "chat detail")
        print("answer")
        return 0

    monkeypatch.setattr(cli, "_registry_with_agent", lambda _: object())
    monkeypatch.setattr(cli, "_run_registered_agent", run)
    argv = ["chat", "--agent", "sample", "-q", "hi", "--no-lemonade-check"]
    assert _main(monkeypatch, [*argv, *flags]) == 0
    out, err = capsys.readouterr()
    assert out == "answer\n"
    assert "chat detail" in err


def test_skill_recovery_notice_stays_out_of_json(
    monkeypatch, capsys, console, tmp_path
):
    from gaia.skills import cli as skills_cli
    from gaia.skills.install import _remove_staging

    def report(args):
        _remove_staging(tmp_path, tmp_path / "skill", tmp_path / "previous", True)
        print("[]")
        return 0

    monkeypatch.setattr(skills_cli, "_handle_list", report)
    assert _main(monkeypatch, ["skill", "list", "--json"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out) == []
    assert "Move it back by hand" in err and "previous" in err


def test_agent_export_warns_when_skipping_legacy_agent(
    monkeypatch, capsys, console, tmp_path
):
    agents = tmp_path / "home" / "agents"
    for name, file in [("sample", "agent.py"), ("legacy", "agent.yaml")]:
        (agents / name).mkdir(parents=True)
        (agents / name / file).write_text("# sample\n", encoding="utf-8")
    argv = ["agent", "export"]
    monkeypatch.setattr(sys, "argv", ["gaia", *argv])
    cli.main(argv)
    out, err = capsys.readouterr()
    assert "Exported 1 agent(s)" in out
    assert "skipping legacy YAML-only agent" in err


@pytest.mark.parametrize(
    "cause",
    [
        requests.exceptions.SSLError("certificate rejected"),
        requests.exceptions.ProxyError("proxy unreachable"),
        requests.exceptions.ConnectTimeout("connection timed out"),
        requests.exceptions.ReadTimeout("read timed out"),
        requests.exceptions.ConnectionError(ConnectionResetError("connection reset")),
        requests.exceptions.ConnectionError("remote host closed the connection"),
    ],
)
def test_stats_and_model_keep_transport_failures(monkeypatch, capsys, console, cause):
    class Client:
        def get_system_info(self):
            raise LemonadeClientError(f"Request failed: {cause}") from cause

    monkeypatch.setattr(cli.GaiaCliClient, "get_stats", Client.get_system_info)
    monkeypatch.setattr(custom_models_cli, "_client", Client)
    assert _main(monkeypatch, ["stats", "--no-lemonade-check"]) == 1
    out, err = capsys.readouterr()
    assert not out and str(cause) in err
    assert "isn't running" not in err
    argv = ["model", "check", "test/model"]
    assert _main(monkeypatch, argv) == 2
    out, err = capsys.readouterr()
    assert not out and str(cause) in err
    assert "daemon start" not in err
    assert _main(monkeypatch, [*argv, "--json"]) == 2
    out, _ = capsys.readouterr()
    assert str(cause) in json.loads(out)["error"]
