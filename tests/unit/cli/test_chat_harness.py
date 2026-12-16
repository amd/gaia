# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""`gaia chat` runs gaiacpp, and refuses what the chosen agent can't honor."""

from pathlib import Path

import pytest

from gaia import cli, harness_cli, print_mode
from gaia.daemon.sidecars import fetch

GAIACPP = Path("/opt/gaia/gaiacpp")


class _Started:
    """The gaiacpp command `gaia chat` ran, and how it was set up."""

    argv = None
    server = None


@pytest.fixture
def started(monkeypatch, tmp_path):
    seen = _Started()

    def start_server(model, base_url, preload=True):
        assert preload is False, "gaiacpp loads its own model"
        seen.server = (model, base_url)
        return "http://127.0.0.1:9/api/v1"

    def run_program(argv):
        seen.argv = list(argv)
        return 0

    monkeypatch.setenv("GAIA_CONFIG_FILE", str(tmp_path / "config.json"))
    monkeypatch.delenv("GAIA_BASE_URL", raising=False)
    monkeypatch.setattr(harness_cli, "resolve_gaiacpp", lambda *_: GAIACPP)
    monkeypatch.setattr(harness_cli, "run_program", run_program)
    monkeypatch.setattr(harness_cli, "_vision_flags", lambda *_: [])
    monkeypatch.setattr(harness_cli, "_at_terminal", lambda: False)
    monkeypatch.setattr(print_mode, "_start_server", start_server)
    monkeypatch.setattr(cli, "_warn_if_default_model_unavailable", lambda _m: None)
    monkeypatch.setattr(
        fetch,
        "native_flagship_flags",
        lambda _b: frozenset({"--index", "--watch", "--ask"}),
    )
    return seen


def _chat(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["gaia", "chat", *argv])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    return exit_info.value.code


def test_plain_chat_opens_gaiacpps_own_session(started, monkeypatch):
    assert _chat(monkeypatch) == 0
    assert started.argv == [str(GAIACPP)]
    assert started.server == (None, None), "gaiacpp only reaches the model server"


def test_every_flag_gaiacpp_has_reaches_it(started, monkeypatch):
    code = _chat(
        monkeypatch,
        *["--model", "M", "--index", "a.pdf", "b.docx", "--watch", "docs"],
        *["--allowed-paths", "notes", "--max-steps", "7"],
        *["--no-learned-skills", "--debug", "-q=--what is it?"],
    )
    assert code == 0
    assert started.argv == [
        *[str(GAIACPP), "--model", "M", "--index", "a.pdf", "--index", "b.docx"],
        *["--watch", "docs", "--allow-dir", "notes", "--max-steps", "7"],
        *["--no-learned-skills", "--debug", "-p", "--", "--what is it?"],
    ]


def test_one_question_at_a_terminal_can_ask_before_a_change(started, monkeypatch):
    monkeypatch.setattr(harness_cli, "_at_terminal", lambda: True)
    _chat(monkeypatch, "-q", "hi")
    assert started.argv == [str(GAIACPP), "--ask", "-p", "--", "hi"]
    _chat(monkeypatch, "-q", "hi", "--dangerously-skip-permissions")
    assert "--ask" not in started.argv
    assert "--dangerously-skip-permissions" in started.argv
    _chat(monkeypatch)
    assert started.argv == [str(GAIACPP)], "an interactive session already asks"


@pytest.mark.parametrize(
    "flags",
    [
        ["--use-claude"],
        ["--stats"],
        ["--show-prompts"],
        ["--trace"],
        ["--list-tools"],
        ["--chunk-size", "900"],
        ["--max-chunks", "9"],
        ["--max-indexed-files", "9"],
        ["--max-total-chunks", "9"],
        ["--mcp-tool-limit", "9"],
        ["--device", "cpu"],
    ],
)
def test_a_flag_gaiacpp_lacks_is_refused_by_name(started, monkeypatch, capsys, flags):
    assert _chat(monkeypatch, *flags) == 2
    err = capsys.readouterr().err
    assert flags[0] in err and "gaia chat --harness gaiapy" in err
    assert started.argv is None


@pytest.mark.parametrize("flag", ["--full-access", "--dangerously-skip-permissions"])
def test_a_flag_the_python_agent_lacks_is_refused_too(
    started, monkeypatch, capsys, flag
):
    assert _chat(monkeypatch, "--harness", "gaiapy", flag) == 2
    assert flag in capsys.readouterr().err


def test_the_python_agent_runs_only_when_asked_for(started, monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "run_cli", lambda action, **kw: ran.append(action))
    monkeypatch.setattr("sys.argv", ["gaia", "chat", "--harness", "gaiapy", "-q", "hi"])
    try:
        cli.main()
    except SystemExit as e:
        assert not e.code
    assert ran == ["chat"] and started.argv is None


def test_gaiacode_is_refused_not_replaced(started, monkeypatch, capsys):
    assert _chat(monkeypatch, "--harness", "gaiacode") == 1
    err = capsys.readouterr().err
    assert "gaiacode isn't available" in err and "gaia chat --harness gaiapy" in err
    assert started.argv is None


def test_an_older_gaiacpp_is_named_instead_of_a_usage_error(
    started, monkeypatch, capsys
):
    monkeypatch.setattr(
        fetch, "native_flagship_flags", lambda _b: frozenset({"--model"})
    )
    assert _chat(monkeypatch, "--index", "a.pdf", "-q", "hi") == 1
    err = capsys.readouterr().err
    assert "too old for --index" in err and "Update it" in err
    assert started.argv is None


def test_npu_picks_the_npu_model_and_a_named_model_wins(started, monkeypatch):
    from gaia.llm.lemonade_client import NPU_DEFAULT_MODEL_NAME

    class _Client:
        def __init__(self, **_kw):
            pass

        def get_system_info(self):
            return {"devices": {"amd_npu": {"available": True}}}

    monkeypatch.setattr(cli, "LemonadeClient", _Client)
    _chat(monkeypatch, "--device", "npu")
    assert started.argv == [str(GAIACPP), "--model", NPU_DEFAULT_MODEL_NAME]
    _chat(monkeypatch, "--device", "npu", "--model", "Mine")
    assert started.argv == [str(GAIACPP), "--model", "Mine"]


def test_the_relay_never_answers_for_the_python_agent_with_gaiacpp(monkeypatch, capsys):
    monkeypatch.setattr(fetch, "saved_flagship", lambda: "gaiacpp")
    monkeypatch.setattr(
        "gaia.daemon.agent_query.run_query",
        lambda *a, **k: pytest.fail("another agent answered"),
    )
    assert cli._gaia_chat_relay({"query": "hi"}) == 1
    assert "set to run gaiacpp" in capsys.readouterr().err


def _print(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["gaia", "-p", *argv])
    with pytest.raises(SystemExit) as exit_info:
        cli.main()
    return exit_info.value.code


def test_gaia_p_asks_at_a_terminal_and_only_there(started, monkeypatch):
    _print(monkeypatch, "hi")
    assert "--ask" not in started.argv
    monkeypatch.setattr(harness_cli, "_at_terminal", lambda: True)
    _print(monkeypatch, "hi")
    assert started.argv[-3:] == ["--ask", "--", "hi"]
    for skips in ("--dangerously-skip-permissions", "--full-access", "--yolo"):
        _print(monkeypatch, "hi", skips)
        assert "--ask" not in started.argv, skips


def test_gaia_p_still_runs_on_a_gaiacpp_that_cannot_ask(started, monkeypatch):
    monkeypatch.setattr(harness_cli, "_at_terminal", lambda: True)
    monkeypatch.setattr(fetch, "native_flagship_flags", lambda _b: frozenset({"--yes"}))
    assert _print(monkeypatch, "hi") == 0
    assert "--ask" not in started.argv


def test_a_dotenv_file_never_grants_gaiacpp_tool_approval(monkeypatch):
    import gaia

    name = "GAIA_AUTO_APPROVE_TOOLS"
    monkeypatch.setenv(name, "1")  # as load_dotenv leaves it
    monkeypatch.setattr(gaia, "_PRE_DOTENV_ENVIRON", {})
    assert name not in harness_cli._program_env()
    monkeypatch.setattr(gaia, "_PRE_DOTENV_ENVIRON", {name: "1"})
    assert harness_cli._program_env()[name] == "1"


@pytest.mark.parametrize(
    "flags",
    [["--harness", "gaiapy"], ["--full-access"], ["--dangerously-skip-permissions"]],
)
def test_the_agent_ui_never_drops_a_run_flag_quietly(
    started, monkeypatch, capsys, flags
):
    monkeypatch.setattr(
        cli, "_launch_agent_ui", lambda **_k: pytest.fail("the flag was dropped")
    )
    assert _chat(monkeypatch, "--ui", *flags) == 2
    assert flags[0] in capsys.readouterr().err


def test_a_model_server_that_refuses_the_device_check_is_one_line(
    started, monkeypatch, capsys
):
    from gaia.llm.lemonade_client import LemonadeClientError

    class _Client:
        def __init__(self, **_kw):
            pass

        def get_system_info(self):
            raise LemonadeClientError("Request failed with status 401: bad key")

    monkeypatch.setattr(cli, "LemonadeClient", _Client)
    assert _chat(monkeypatch, "--device", "npu") == 1
    assert "bad key" in capsys.readouterr().err
    assert started.argv is None
