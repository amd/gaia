# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia -p` and `gaia --cli` run gaiacpp; `--harness gaiapy` keeps gated tools off by default.

The binary is found by the same resolver the apps use, from a scratch
GAIA_HOME and GAIA_GAIACPP_PATH; only the process start is stubbed, and the
argv it gets is asserted whole, since gaiacpp rejects an option it doesn't know.
"""

import hashlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gaia import cli, harness_cli, print_mode
from gaia.daemon.sidecars import fetch, gaiacpp_fetch
from gaia.daemon.sidecars.errors import PlatformError


class _Proc:
    def __init__(self, code):
        self.code = code

    def wait(self, timeout=None):
        return self.code


@pytest.fixture
def home(tmp_path, monkeypatch):
    gaia_home = tmp_path / "gaia-home"
    gaia_home.mkdir()
    monkeypatch.setenv("GAIA_HOME", str(gaia_home))
    # Use a stable full profile for argv tests. The stand-in binary cannot
    # answer a --help probe on machines that auto-select a smaller profile.
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "64")
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.setenv("GAIA_CONFIG_FILE", str(gaia_home / "config.json"))
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_DIR", gaia_home)
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", gaia_home / "config.json")
    monkeypatch.delenv(fetch.NATIVE_FLAGSHIP_PATH_ENV, raising=False)
    monkeypatch.delenv("GAIA_MODEL_ID", raising=False)
    # `gaia -p --base-url` sets LEMONADE_BASE_URL itself; this puts it back.
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.delenv("GAIA_BASE_URL", raising=False)
    monkeypatch.delenv("GAIA_CPP_BASE_URL", raising=False)
    monkeypatch.setattr("gaia.frozen.is_frozen", lambda: False)
    return gaia_home


@pytest.fixture
def gaiacpp(home):
    """An installed gaiacpp in GAIA's bin dir, where a download puts it."""
    binary = home / "bin" / fetch.native_flagship_executable_name()
    binary.parent.mkdir()
    binary.write_bytes(b"native agent")
    binary.chmod(0o755)
    return binary


class _Started(list):
    """Every argv handed to a process start; the process exits with ``code``."""

    code = 0

    def popen(self, argv, *, env):
        for service in ("DATA", "MEDIA", "MAIL", "SKILL"):
            assert env[f"GAIA_{service}_PYTHON"] == sys.executable
        self.append(argv)
        return _Proc(self.code)


def _mock_launch(monkeypatch, popen):
    # platform.processor() may use subprocess on Linux. Only intercept GAIA's launch.
    monkeypatch.setattr(
        harness_cli,
        "subprocess",
        SimpleNamespace(
            Popen=popen, TimeoutExpired=harness_cli.subprocess.TimeoutExpired
        ),
    )


@pytest.fixture
def started(monkeypatch):
    calls = _Started()
    _mock_launch(monkeypatch, calls.popen)
    return calls


@pytest.fixture(autouse=True)
def server(monkeypatch):
    """GAIA's model-server start-up, as `gaia -p` asks for it before gaiacpp runs."""
    reached = MagicMock(return_value="http://127.0.0.1:1/api/v1")
    monkeypatch.setattr(print_mode, "_start_server", reached)
    return reached


class _Reader:
    """GAIA's image-reader pick, as ``vision_reader`` gives it."""

    def __init__(self):
        self.pick = None  # None: the chat model reads images itself
        self.asked = []

    def __call__(self, chat_model, client):
        self.asked.append((chat_model, client.base_url))
        if self.pick is None:
            from gaia.config import GaiaConfig
            from gaia.llm.lemonade_client import resolve_default_chat_model

            own = (
                chat_model
                or GaiaConfig.load().last_model
                or resolve_default_chat_model()
            )
            return own, None
        return self.pick


@pytest.fixture(autouse=True)
def reader(monkeypatch):
    from gaia.llm import lemonade_client

    pick = _Reader()
    monkeypatch.setattr(lemonade_client, "vision_reader", pick)
    monkeypatch.setattr(
        lemonade_client,
        "LemonadeClient",
        lambda base_url=None, verbose=True: MagicMock(base_url=base_url),
    )
    return pick


@pytest.fixture
def python_run(monkeypatch):
    run = MagicMock(return_value=0)
    monkeypatch.setattr(print_mode, "run", run)
    return run


def _main(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["gaia", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value.code


def test_p_runs_gaiacpp_with_every_flag_it_honors(
    monkeypatch, gaiacpp, started, python_run
):
    code = _main(
        monkeypatch,
        [
            "-p",
            "hi there",
            "--model",
            "Gemma-4-E4B-it-GGUF",
            "--base-url",
            "http://127.0.0.1:1/api/v1",
            "--output-format",
            "json",
            "--max-steps",
            "3",
            "--yes",
            "--no-web",
            "--no-skills",
            "--dangerously-skip-permissions",
        ],
    )
    assert code == 0
    assert started == [
        [
            str(gaiacpp),
            "-p",
            "--model",
            "Gemma-4-E4B-it-GGUF",
            "--base-url",
            "http://127.0.0.1:1/api/v1",
            "--output-format",
            "json",
            "--max-steps",
            "3",
            "--yes",
            "--no-web",
            "--no-skills",
            "--dangerously-skip-permissions",
            "--",
            "hi there",
        ]
    ]
    python_run.assert_not_called()


def test_a_plain_p_passes_nothing_gaiacpp_was_not_asked_for(
    monkeypatch, gaiacpp, started
):
    assert _main(monkeypatch, ["-p", "hi"]) == 0
    assert started == [[str(gaiacpp), "-p", "--", "hi"]]


def test_a_low_ram_launch_keeps_explicit_helper_limits(monkeypatch, gaiacpp, started):
    monkeypatch.setenv("GAIA_HARNESS_RAM_GB", "8")
    supported = {
        "--no-memory",
        "--no-documents",
        "--no-vision",
        "--no-skills",
        "--no-media",
        "--max-helpers",
        "--no-full-model-server",
    }
    monkeypatch.setattr(fetch, "native_flagship_flags", lambda binary: supported)
    assert _main(monkeypatch, ["-p", "hi", "--max-helpers", "2"]) == 0
    (argv,) = started
    assert argv[0] == str(gaiacpp) and argv[-2:] == ["--", "hi"]
    assert supported.issubset(argv)
    assert (
        argv.count("--max-helpers") == 1
        and argv[argv.index("--max-helpers") + 1] == "2"
    )


def test_the_model_server_is_started_first_without_loading_a_model(
    monkeypatch, gaiacpp, started, server
):
    _main(monkeypatch, ["-p", "hi", "--model", "m"])
    server.assert_called_once_with("m", None, preload=False)


def test_gaias_own_address_as_base_url_still_starts_the_model_server(
    monkeypatch, gaiacpp, started, server
):
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda base_url=None: True
    )
    _main(monkeypatch, ["-p", "hi", "--model", "m", "--base-url", "http://h:1/api/v1"])
    server.assert_called_once_with("m", "http://h:1/api/v1", preload=False)


def test_a_model_server_that_cannot_start_stops_the_run(
    monkeypatch, gaiacpp, started, server, capsys
):
    server.side_effect = print_mode.PrintModeError(
        "The model server could not be started."
    )
    assert _main(monkeypatch, ["-p", "hi"]) == 1
    assert "could not be started" in capsys.readouterr().err
    assert started == []


def test_a_model_server_that_cannot_start_reports_gaiacpps_json_fields(
    monkeypatch, gaiacpp, started, server, capsys
):
    server.side_effect = print_mode.PrintModeError(
        "The model server could not be started.", kind="model_unreachable"
    )
    assert _main(monkeypatch, ["-p", "hi", "--output-format", "json"]) == 1
    record = json.loads(capsys.readouterr().out)
    assert record["error_kind"] == "model_unreachable"
    assert record["result"] == "The model server could not be started."
    assert started == []


@pytest.mark.parametrize("code", [0, 1])
def test_gaiacpp_exit_code_is_gaias(monkeypatch, gaiacpp, started, code):
    started.code = code
    assert _main(monkeypatch, ["-p", "hi"]) == code


@pytest.mark.parametrize("output", ["text", "json", "stream-json"])
def test_older_engine_explains_how_to_update_without_retrying(
    monkeypatch, gaiacpp, started, capsys, output
):
    started.code = 2
    flags = MagicMock(return_value={"--model", "--output-format"})
    monkeypatch.setattr(fetch, "native_flagship_flags", flags)
    args = ["-p", "hi", "--harness", "gaiapy", "--output-format", output]
    assert _main(monkeypatch, args) == 2
    (argv,) = started
    assert "--deny-gated" in argv
    flags.assert_called_once_with(gaiacpp)
    captured = capsys.readouterr()
    for text in (
        str(gaiacpp),
        "--deny-gated",
        "gaia agent-program download",
        "GAIA_GAIACPP_PATH",
    ):
        assert text in captured.err
    if output == "text":
        assert not captured.out
    else:
        error = json.loads(captured.out)
        assert error["is_error"] and error["error_kind"] == "setup"
        assert "gaia agent-program download" in error["result"]


@pytest.mark.parametrize("code", [0, 1, 2])
def test_supported_engine_keeps_its_own_result(
    monkeypatch, gaiacpp, started, capsys, code
):
    started.code = code
    flags = MagicMock(return_value={"--deny-gated"})
    monkeypatch.setattr(fetch, "native_flagship_flags", flags)
    assert _main(monkeypatch, ["-p", "hi", "--harness", "gaiapy"]) == code
    assert len(started) == 1
    assert flags.call_count == int(code == 2)
    assert "gaia agent-program download" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "tail", [["--", "--deny-gated"], ["--model", "--deny-gated", "--", "hello"]]
)
def test_deny_gated_as_data_does_not_trigger_an_update_check(
    monkeypatch, gaiacpp, tail
):
    flags = MagicMock()
    monkeypatch.setattr(fetch, "native_flagship_flags", flags)
    assert harness_cli._print_update_hint([str(gaiacpp), "-p", *tail]) is None
    flags.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [
        PlatformError("could not read the engine options"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid byte"),
    ],
)
def test_failed_help_check_keeps_the_original_usage_error(
    monkeypatch, gaiacpp, started, capsys, failure
):
    started.code = 2
    flags = MagicMock(side_effect=failure)
    monkeypatch.setattr(fetch, "native_flagship_flags", flags)
    assert _main(monkeypatch, ["-p", "hi", "--harness", "gaiapy"]) == 2
    captured = capsys.readouterr()
    assert str(failure) in captured.err
    assert "gaia agent-program download" not in captured.err
    assert not captured.out and len(started) == 1


def test_full_access_also_skips_permissions_as_it_does_in_gaia(
    monkeypatch, gaiacpp, started
):
    _main(monkeypatch, ["-p", "hi", "--full-access"])
    argv = started[0]
    assert "--full-access" in argv and "--dangerously-skip-permissions" in argv
    assert argv[-2:] == ["--", "hi"]


def test_bare_p_leaves_stdin_to_gaiacpp(monkeypatch, gaiacpp, started):
    _main(monkeypatch, ["-p", "--output-format", "json"])
    assert started == [[str(gaiacpp), "-p", "--output-format", "json"]]


def test_a_dash_prompt_stays_the_prompt(monkeypatch, gaiacpp, started):
    _main(monkeypatch, ["--print=-rf everything"])
    assert started[0][-2:] == ["--", "-rf everything"]


def test_an_empty_prompt_is_refused_before_gaiacpp_starts(
    monkeypatch, gaiacpp, started, capsys
):
    assert _main(monkeypatch, ["-p", "  "]) == 1
    assert "empty prompt" in capsys.readouterr().err
    assert started == []


@pytest.mark.parametrize(
    "harness", [[], ["--harness", "gaiacpp"], ["--harness", "gaiapy"]]
)
@pytest.mark.parametrize("flags", [["--attempts", "2"], ["--model", "hybrid"]])
@pytest.mark.parametrize(
    "permission",
    [[], ["--deny-gated"], ["--dangerously-skip-permissions"], ["--full-access"]],
)
def test_routed_permissions_reach_every_native_turn(
    monkeypatch, gaiacpp, tmp_path, harness, flags, permission
):
    calls = []
    monkeypatch.delenv("GAIA_ALLOWED_PATHS", raising=False)
    monkeypatch.setattr(print_mode, "_route", lambda *a, **kw: ("m1", None, None))
    monkeypatch.setattr(print_mode, "_model_on_disk", lambda *a, **kw: "m1")

    def drafts(text, count, argv, *, piped=b""):
        calls.append(argv)
        scratch = tmp_path / "drafts"
        scratch.mkdir()
        return text, [], scratch

    def final(argv, **kw):
        assert argv[0] == str(gaiacpp)
        calls.append(argv)
        record = dict.fromkeys(print_mode._SUMMED, 0)
        return SimpleNamespace(record=record, exit_code=0, answer="ok")

    monkeypatch.setattr("gaia.attempts.run_attempts", drafts)
    monkeypatch.setattr("gaia.gaiacpp_client.oneshot.run_record", final)
    assert _main(monkeypatch, ["-p", "hi", *harness, *flags, *permission]) == 0
    assert len(calls) == (2 if "--attempts" in flags else 1)
    for argv in calls:
        grant = (
            "--full-access" in permission
            or "--dangerously-skip-permissions" in permission
        )
        assert argv.count("--deny-gated") == int(not grant)
        assert ("--dangerously-skip-permissions" in argv) == grant
        assert ("--full-access" in argv) == ("--full-access" in permission)
        if "--dangerously-skip-permissions" in permission:
            assert argv[argv.index("--allow-dir") + 1] == "."


@pytest.mark.parametrize("grant", ["--dangerously-skip-permissions", "--full-access"])
def test_routed_print_rejects_contradictory_grants(
    monkeypatch, gaiacpp, python_run, grant
):
    assert (
        _main(monkeypatch, ["-p", "hi", "--attempts", "2", "--deny-gated", grant]) == 2
    )
    python_run.assert_not_called()


@pytest.mark.parametrize("flags", [["--attempts", "2"], ["--model", "hybrid"]])
def test_routed_print_runs_native_and_preserves_restrictions(
    monkeypatch, gaiacpp, started, python_run, flags
):
    assert _main(monkeypatch, ["-p", "hi", "--no-web", "--max-steps", "4", *flags]) == 0
    options = python_run.call_args.kwargs
    assert options["binary"] == gaiacpp
    assert options["attempts"] == (2 if "--attempts" in flags else 1)
    assert options["model"] == ("hybrid" if "--model" in flags else None)
    assert options["no_web"] and options["max_steps"] == 4
    assert not options["full_access"] and not options["skip_permissions"]
    assert started == []


@pytest.mark.parametrize("flags", [["--attempts", "2"], ["--model", "hybrid"]])
def test_routed_print_keeps_quiet_and_stream_json(
    monkeypatch, gaiacpp, python_run, flags
):
    argv = [
        "-p",
        "hi",
        "--output-format",
        "stream-json",
        "--quiet",
        "--verbose",
        *flags,
    ]
    assert _main(monkeypatch, argv) == 0
    options = python_run.call_args.kwargs
    assert options["binary"] == gaiacpp
    assert options["quiet"] is True
    assert options["verbose"] is True
    assert options["output_format"] == "stream-json"


@pytest.mark.parametrize("fmt", ["json", "stream-json"])
def test_verbose_goes_to_native_json(monkeypatch, gaiacpp, started, fmt):
    assert _main(monkeypatch, ["-p", "hi", "--output-format", fmt, "--verbose"]) == 0
    assert started == [
        [str(gaiacpp), "-p", "--output-format", fmt, "--verbose", "--", "hi"]
    ]


_GAIACPP_ONLY = [
    ["--prompt-file", "task.md"],
    ["--cwd", "project"],
    ["--config", "settings.json"],
    ["--mcp-config", "mcp.json"],
    ["--api-key-env", "MY_KEY"],
    ["--native-tools", "always"],
]


def test_p_passes_gaiacpp_its_own_switches(monkeypatch, gaiacpp, started):
    flags = [word for flag in _GAIACPP_ONLY[1:] for word in flag]
    assert _main(monkeypatch, ["-p", "hi", *flags]) == 0
    assert started == [
        [
            str(gaiacpp),
            "-p",
            "--api-key-env",
            "MY_KEY",
            "--native-tools",
            "always",
            "--config",
            "settings.json",
            "--mcp-config",
            "mcp.json",
            "--cwd",
            "project",
            "--",
            "hi",
        ]
    ]


_GAIACPP_RUN_SWITCHES = [
    ["--temperature", "0"],
    ["--top-p", "0.9"],
    ["--top-k", "0"],
    ["--min-p", "0.05"],
    ["--repeat-penalty", "1.1"],
    ["--thinking", "off"],
    ["--library-document", "docs/price list.txt"],
    ["--enable-3d-tools"],
    ["--enable-sd-edit-tools"],
    ["--no-audio-generation"],
    ["--no-browser"],
    ["--browser-timeout", "9"],
    ["--browser-rate-limit-ms", "150"],
    ["--no-file-tools"],
    ["--no-image-generation"],
    ["--no-scratchpad"],
    ["--no-step-list"],
    ["--append-system-prompt", "Answer in French."],
    ["--append-system-prompt-file", "rules.md"],
    ["--resume", "20261208-abc"],
    ["--continue"],
    ["--no-session-persistence"],
    ["--json-schema", '{"type":"object"}'],
    ["--allowed-tools", "file_read"],
    ["--max-turn-tokens", "5000"],
]


@pytest.mark.parametrize("flag", _GAIACPP_RUN_SWITCHES, ids=lambda flag: flag[0])
def test_each_run_switch_reaches_gaiacpp_as_typed(monkeypatch, gaiacpp, started, flag):
    assert _main(monkeypatch, ["-p", "hi", *flag]) == 0
    assert started == [[str(gaiacpp), "-p", *flag, "--", "hi"]]


def test_run_switches_together_all_reach_gaiacpp_before_the_prompt(
    monkeypatch, gaiacpp, started
):
    flags = [
        "--config",
        "role.json",
        "--append-system-prompt",
        "Answer in French.",
        "--append-system-prompt-file",
        "rules.md",
        "--resume",
        "20261208-abc",
        "--no-session-persistence",
        "--json-schema",
        '{"type":"object"}',
        "--disallowed-tools",
        "search_web",
        "--allowed-tools",
        "file_*",
        "--time-limit",
        "90",
        "--max-turn-tokens",
        "20000",
    ]
    assert _main(monkeypatch, ["-p", "hi", *flags]) == 0
    assert len(started) == 1
    argv = started[0]
    assert argv[:2] == [str(gaiacpp), "-p"]
    assert argv[-2:] == ["--", "hi"]
    options = argv[2:-2]
    pairs = {
        "--config": "role.json",
        "--append-system-prompt": "Answer in French.",
        "--append-system-prompt-file": "rules.md",
        "--resume": "20261208-abc",
        "--json-schema": '{"type":"object"}',
        "--disallowed-tools": "search_web",
        "--allowed-tools": "file_*",
        "--time-limit": "90",
        "--max-turn-tokens": "20000",
    }
    for flag, value in pairs.items():
        assert options.count(flag) == 1, flag
        assert options[options.index(flag) + 1] == value, flag
    assert options.count("--no-session-persistence") == 1
    assert len(options) == 2 * len(pairs) + 1


def test_allowed_tools_reach_gaiacpp_as_one_list(monkeypatch, gaiacpp, started):
    flags = ["--allowed-tools", "file_read mcp_github_get_*", "--allowed-tools", "a,b"]
    assert _main(monkeypatch, ["-p", "hi", *flags]) == 0
    assert started == [
        [
            str(gaiacpp),
            "-p",
            "--allowed-tools",
            "file_read,mcp_github_get_*,a,b",
            "--",
            "hi",
        ]
    ]


def test_quiet_and_stream_json_reach_gaiacpp(monkeypatch, gaiacpp, started):
    argv = ["-p", "hi", "--output-format", "stream-json", "--quiet"]
    assert _main(monkeypatch, argv) == 0
    assert started == [
        [str(gaiacpp), "-p", "--output-format", "stream-json", "--quiet", "--", "hi"]
    ]


def test_time_limit_reaches_gaiacpp_as_its_own_time_limit(
    monkeypatch, gaiacpp, started
):
    assert _main(monkeypatch, ["-p", "hi", "--time-limit", "120"]) == 0
    assert started == [[str(gaiacpp), "-p", "--time-limit", "120", "--", "hi"]]


def test_max_turn_tokens_zero_reaches_gaiacpp_to_lift_a_settings_limit(
    monkeypatch, gaiacpp, started
):
    assert _main(monkeypatch, ["-p", "hi", "--max-turn-tokens", "0"]) == 0
    assert started == [[str(gaiacpp), "-p", "--max-turn-tokens", "0", "--", "hi"]]


@pytest.mark.parametrize("value", ["-1", "lots", "1.5"])
def test_a_bad_max_turn_tokens_is_a_usage_error(
    monkeypatch, gaiacpp, started, capsys, value
):
    assert _main(monkeypatch, ["-p", "hi", "--max-turn-tokens", value]) == 2
    assert "--max-turn-tokens" in capsys.readouterr().err
    assert started == []


def test_disallowed_tools_help_example_matches_native_tool_names(home):
    from fnmatch import fnmatchcase

    parser = cli.build_parser()
    option = next(
        a for a in parser._actions if "--disallowed-tools" in a.option_strings
    )
    example = re.search(r"'([^']+)'", option.help)
    assert example, option.help
    args = parser.parse_args(["-p", "hi", "--disallowed-tools", example.group(1)])
    catalog = Path(__file__).parents[1] / "fixtures" / "gaiacpp_tools.json"
    tools = json.loads(catalog.read_text(encoding="utf-8"))["tools"]
    assert args.print_disallowed_tools
    for pattern in args.print_disallowed_tools:
        assert any(fnmatchcase(name, pattern) for name in tools), pattern


def test_disallowed_tools_reach_gaiacpp_as_one_list(monkeypatch, gaiacpp, started):
    flags = ["--disallowed-tools", "search_web browser_*", "--disallowed-tools", "a,b"]
    assert _main(monkeypatch, ["-p", "hi", *flags]) == 0
    assert started == [
        [
            str(gaiacpp),
            "-p",
            "--disallowed-tools",
            "search_web,browser_*,a,b",
            "--",
            "hi",
        ]
    ]


def test_a_prompt_file_reaches_gaiacpp_in_place_of_a_prompt(
    monkeypatch, gaiacpp, started
):
    assert _main(monkeypatch, ["-p", "--prompt-file", "task.md"]) == 0
    assert started == [[str(gaiacpp), "-p", "--prompt-file", "task.md"]]


def test_a_prompt_file_with_a_prompt_is_a_usage_error(
    monkeypatch, gaiacpp, started, capsys
):
    assert _main(monkeypatch, ["-p", "hi", "--prompt-file", "task.md"]) == 2
    assert "--prompt-file can't be combined" in capsys.readouterr().err
    assert started == []


@pytest.mark.parametrize(
    "flag", _GAIACPP_ONLY + _GAIACPP_RUN_SWITCHES, ids=lambda flag: flag[0]
)
def test_legacy_alias_forwards_native_run_options(
    monkeypatch, gaiacpp, started, python_run, flag
):
    prompt = [] if flag[0] == "--prompt-file" else ["hi"]
    assert _main(monkeypatch, ["-p", *prompt, "--harness", "gaiapy", *flag]) == 0
    (argv,) = started
    assert argv[:2] == [str(gaiacpp), "-p"]
    assert argv.count("--deny-gated") == 1
    start = argv.index(flag[0])
    assert argv[start : start + len(flag)] == flag
    python_run.assert_not_called()


@pytest.mark.parametrize(
    "flag", _GAIACPP_ONLY + _GAIACPP_RUN_SWITCHES, ids=lambda flag: flag[0]
)
def test_a_gaiacpp_switch_without_p_is_a_usage_error(monkeypatch, capsys, flag):
    assert _main(monkeypatch, [*flag, "chat"]) == 2
    err = capsys.readouterr().err
    assert flag[0] in err and "only applies to -p" in err


def test_native_tools_takes_only_the_modes_gaiacpp_has(monkeypatch, started, capsys):
    assert _main(monkeypatch, ["-p", "hi", "--native-tools", "sometimes"]) == 2
    assert "--native-tools" in capsys.readouterr().err
    assert started == []


@pytest.mark.parametrize("setting", ["last_model", "default_model"])
def test_saved_hybrid_is_routed_before_the_native_turn(
    monkeypatch, home, gaiacpp, started, python_run, setting
):
    (home / "config.json").write_text(json.dumps({setting: "hybrid"}), "utf-8")
    assert _main(monkeypatch, ["-p", "hi"]) == 0
    assert python_run.call_args.kwargs["model"] == "hybrid"
    assert python_run.call_args.kwargs["binary"] == gaiacpp
    assert started == []


def test_model_flag_overrides_a_saved_hybrid_model(monkeypatch, home, gaiacpp, started):
    (home / "config.json").write_text(json.dumps({"last_model": "hybrid"}), "utf-8")
    assert _main(monkeypatch, ["-p", "hi", "--model", "m"]) == 0
    assert started[0][2:4] == ["--model", "m"]


def test_missing_gaiacpp_names_the_fix_and_never_runs_python(
    monkeypatch, home, started, python_run, capsys
):
    assert _main(monkeypatch, ["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert "gaiacpp" in err and "isn't installed" in err
    assert "gaia agent-program download" in err
    assert "gaia -p --harness gaiapy" not in err
    assert str(home / "bin") in err
    assert started == []
    python_run.assert_not_called()


def test_missing_gaiacpp_with_json_prints_one_error_record(
    monkeypatch, home, started, capsys
):
    assert _main(monkeypatch, ["-p", "hi", "--output-format", "json"]) == 1
    record = json.loads(capsys.readouterr().out)
    assert record["is_error"] is True
    assert "gaia agent-program download" in record["error"]


def test_a_pc_gaiacpp_is_not_built_for_says_so(
    monkeypatch, home, started, python_run, capsys
):
    def _no_build(platform_key=None):
        raise PlatformError("gaiacpp is not built for this kind of PC (linux-riscv)")

    monkeypatch.setattr(gaiacpp_fetch, "asset_name", _no_build)
    assert _main(monkeypatch, ["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert "isn't built for this kind of PC" in err
    assert "gaia -p --harness gaiapy" not in err
    assert started == []
    python_run.assert_not_called()


def test_a_gaiacpp_that_fails_its_checksum_never_runs(
    monkeypatch, gaiacpp, started, capsys
):
    record = gaiacpp.parent / fetch.NATIVE_INSTALL_RECORD_NAME
    record.write_text(
        json.dumps(
            {
                "version": "0.28.2",
                "sha256": hashlib.sha256(b"something else").hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    assert _main(monkeypatch, ["-p", "hi"]) == 1
    assert "Refusing to run it" in capsys.readouterr().err
    assert started == []


def test_a_gaiacpp_with_a_versionless_record_never_runs(
    monkeypatch, gaiacpp, started, capsys
):
    record = gaiacpp.parent / fetch.NATIVE_INSTALL_RECORD_NAME
    record.write_text(
        json.dumps({"sha256": hashlib.sha256(gaiacpp.read_bytes()).hexdigest()}),
        encoding="utf-8",
    )
    assert _main(monkeypatch, ["-p", "hi"]) == 1
    assert "has no version" in capsys.readouterr().err
    assert started == []


def test_gaiacpp_path_naming_this_program_is_refused(
    monkeypatch, home, started, capsys
):
    monkeypatch.setenv(fetch.NATIVE_FLAGSHIP_PATH_ENV, sys.executable)
    assert _main(monkeypatch, ["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert "this gaia program" in err
    assert fetch.NATIVE_FLAGSHIP_PATH_ENV in err
    assert started == []


def test_a_gaiacpp_that_cannot_start_says_why(monkeypatch, gaiacpp, capsys):
    def _refuse(argv, *, env):
        raise PermissionError("Access is denied")

    _mock_launch(monkeypatch, _refuse)
    assert _main(monkeypatch, ["-p", "hi"]) == 1
    err = capsys.readouterr().err
    assert f"could not start {gaiacpp}" in err and "Access is denied" in err


def test_harness_gaiapy_denies_gated_by_default(
    monkeypatch, gaiacpp, started, python_run
):
    assert _main(monkeypatch, ["-p", "hi", "--harness", "gaiapy"]) == 0
    assert started == [[str(gaiacpp), "-p", "--deny-gated", "--", "hi"]]
    python_run.assert_not_called()


def test_legacy_skip_permissions_keeps_folder_scope(monkeypatch, gaiacpp, started):
    monkeypatch.delenv("GAIA_ALLOWED_PATHS", raising=False)
    assert (
        _main(
            monkeypatch,
            ["-p", "hi", "--harness", "gaiapy", "--dangerously-skip-permissions"],
        )
        == 0
    )
    assert started == [
        [
            str(gaiacpp),
            "-p",
            "--dangerously-skip-permissions",
            "--allow-dir",
            ".",
            "--",
            "hi",
        ]
    ]


def test_chat_query_update_hint_names_chat(monkeypatch, gaiacpp, started, capsys):
    started.code = 2
    flags = MagicMock(return_value={"--model"})
    monkeypatch.setattr(fetch, "native_flagship_flags", flags)
    assert _main(monkeypatch, ["chat", "--query", "hello"]) == 2
    captured = capsys.readouterr()
    assert "gaia: The gaiacpp" in captured.err
    assert "gaia agent-program download" in captured.err
    assert "gaia -p:" not in captured.err and not captured.out
    assert len(started) == 1
    flags.assert_called_once_with(gaiacpp)


def test_chat_preserves_query_and_folders(monkeypatch, gaiacpp, started):
    assert (
        _main(
            monkeypatch,
            [
                "chat",
                "--model",
                "m",
                "--allowed-paths",
                "a",
                "b",
                "--no-lemonade-check",
                "--library-document",
                "price list.txt",
                "--library-document",
                "other.md",
                "--chunk-size",
                "60",
                "--chunk-overlap",
                "0",
                "--max-chunks",
                "3",
                "--query=--option",
            ],
        )
        == 0
    )
    assert started == [
        [
            str(gaiacpp),
            "--model",
            "m",
            "--allow-dir",
            "a",
            "--allow-dir",
            "b",
            "--library-document",
            "price list.txt",
            "--library-document",
            "other.md",
            "--chunk-size",
            "60",
            "--chunk-overlap",
            "0",
            "--max-chunks",
            "3",
            "-p",
            "--deny-gated",
            "--",
            "--option",
        ]
    ]


def test_chat_rejects_negative_or_ui_overlap(monkeypatch, gaiacpp, started):
    for args in (["-1"], ["0", "--ui"]):
        assert _main(monkeypatch, ["chat", "--chunk-overlap", *args]) == 2
    assert not started


@pytest.mark.parametrize("agent", ["chat", "chat-lite", "doc", "file", "gaia-lite"])
def test_retired_alias_runs_native_chat(monkeypatch, gaiacpp, started, agent):
    assert (
        _main(
            monkeypatch,
            [
                "chat",
                "--agent",
                agent,
                "--model",
                "m",
                "--no-lemonade-check",
                "--resume",
                "a",
            ],
        )
        == 0
    )
    assert started == [[str(gaiacpp), "--model", "m", "--resume", "a"]]


@pytest.mark.parametrize(
    "flag",
    [
        "--chunk-size",
        "--max-chunks",
        "--max-indexed-files",
        "--max-total-chunks",
        "--mcp-tool-limit",
    ],
)
def test_chat_rejects_invalid_native_limits(monkeypatch, gaiacpp, started, flag):
    for args in ([flag, "0"], [flag, "-1"], [flag, "10", "--ui"]):
        assert _main(monkeypatch, ["chat", *args]) == 2
    assert not started


@pytest.mark.parametrize("flag", ["--stats", "--show-stats"])
def test_chat_diagnostics_reach_the_native_agent(monkeypatch, gaiacpp, started, flag):
    argv = [
        "chat",
        "--model",
        "m",
        "--no-lemonade-check",
        flag,
        "--trace",
        "--show-prompts",
    ]
    assert _main(monkeypatch, argv) == 0
    assert started == [
        [str(gaiacpp), "--model", "m", "--show-prompts", "--stats", "--trace"]
    ]


@pytest.mark.parametrize("mode", ["--list-tools", "--ui"])
def test_chat_diagnostics_require_a_turn(monkeypatch, gaiacpp, started, capsys, mode):
    assert _main(monkeypatch, ["chat", mode, "--stats"]) == 2
    assert "--stats" in capsys.readouterr().err
    assert not started


def test_harness_gaiacode_is_refused_and_nothing_else_runs(
    monkeypatch, gaiacpp, started, python_run, capsys
):
    monkeypatch.delenv("GAIA_UNPROVEN_HARNESS", raising=False)
    assert _main(monkeypatch, ["-p", "hi", "--harness", "gaiacode"]) == 1
    err = capsys.readouterr().err
    assert "gaiacode isn't available in this version of GAIA yet" in err
    assert started == []
    python_run.assert_not_called()


def test_gaiacode_allowed_for_an_eval_still_cannot_start_from_the_cli(
    monkeypatch, gaiacpp, started, capsys
):
    monkeypatch.setenv("GAIA_UNPROVEN_HARNESS", "gaiacode")
    assert _main(monkeypatch, ["-p", "hi", "--harness", "gaiacode"]) == 1
    assert "can't be started from the command line" in capsys.readouterr().err
    assert started == []


def test_harness_without_p_or_cli_is_a_usage_error(monkeypatch, capsys):
    assert _main(monkeypatch, ["--harness", "gaiapy", "chat"]) == 2
    assert "--harness applies to -p and --cli" in capsys.readouterr().err


def test_cli_starts_gaiacpp_interactive(monkeypatch, gaiacpp, started):
    assert _main(monkeypatch, ["--cli", "--base-url", "http://127.0.0.1:1/api/v1"]) == 0
    assert started == [[str(gaiacpp), "--base-url", "http://127.0.0.1:1/api/v1"]]


def test_cli_without_gaiacpp_fails_and_never_runs_python(
    monkeypatch, home, started, capsys
):
    assert _main(monkeypatch, ["--cli"]) == 1
    assert "gaia agent-program download" in capsys.readouterr().err


def test_cli_harness_gaiapy_runs_native(monkeypatch, gaiacpp, started):
    assert _main(monkeypatch, ["--cli", "--harness", "gaiapy"]) == 0
    assert started == [[str(gaiacpp)]]


def test_resolution_is_by_path_never_a_bare_name(gaiacpp):
    assert Path(harness_cli.resolve_gaiacpp()) == gaiacpp
    assert Path(harness_cli.resolve_gaiacpp()).is_absolute()


_PASSED_ON = [
    [switch, "v1"] if takes_value else [switch]
    for switch, takes_value in harness_cli.GAIACPP_PRINT_SWITCHES.items()
]


@pytest.mark.parametrize("flag", _PASSED_ON, ids=lambda flag: flag[0])
def test_each_gaiacpp_switch_gaia_does_not_define_reaches_gaiacpp_as_typed(
    monkeypatch, gaiacpp, started, flag
):
    assert _main(monkeypatch, ["-p", "hi", *flag]) == 0
    assert started == [[str(gaiacpp), "-p", *flag, "--", "hi"]]


def test_passed_on_switches_keep_their_order_after_gaias_own(
    monkeypatch, gaiacpp, started
):
    argv = [
        "--no-memory",
        "-p",
        "hi",
        "--ctx-size",
        "4096",
        "--model",
        "m",
        "--allow-dir",
        "a",
        "--yolo",
        "--allow-dir",
        "b",
        "--no-web",
        "--api-key-header",
        "X-Api-Key",
    ]
    assert _main(monkeypatch, argv) == 0
    assert started == [
        [
            str(gaiacpp),
            "-p",
            "--model",
            "m",
            "--no-web",
            "--no-memory",
            "--ctx-size",
            "4096",
            "--allow-dir",
            "a",
            "--yolo",
            "--allow-dir",
            "b",
            "--api-key-header",
            "X-Api-Key",
            "--",
            "hi",
        ]
    ]


@pytest.mark.parametrize(
    "typed, sent",
    [
        (["--ctx-size=4096"], ["--ctx-size", "4096"]),
        (["--skill-set=-odd"], ["--skill-set", "-odd"]),
        (["--skill-set", "-odd"], ["--skill-set", "-odd"]),
        (["--api-key-header="], ["--api-key-header", ""]),
        (["--skill-manifest=a=b.yaml"], ["--skill-manifest", "a=b.yaml"]),
    ],
)
def test_a_passed_on_value_reaches_gaiacpp_as_its_own_word(
    monkeypatch, gaiacpp, started, typed, sent
):
    assert _main(monkeypatch, ["-p", "hi", *typed]) == 0
    assert started == [[str(gaiacpp), "-p", *sent, "--", "hi"]]


def test_a_passed_on_switch_missing_its_value_is_a_usage_error(
    monkeypatch, gaiacpp, started, capsys
):
    assert _main(monkeypatch, ["-p", "hi", "--ctx-size"]) == 2
    assert "--ctx-size needs a value" in capsys.readouterr().err
    assert started == []


def test_a_value_for_a_switch_that_takes_none_is_a_usage_error(
    monkeypatch, gaiacpp, started, capsys
):
    assert _main(monkeypatch, ["-p", "hi", "--yolo=1"]) == 2
    assert "--yolo takes no value" in capsys.readouterr().err
    assert started == []


@pytest.mark.parametrize("flag", _PASSED_ON, ids=lambda flag: flag[0])
def test_legacy_alias_forwards_a_passed_on_switch(
    monkeypatch, gaiacpp, started, python_run, flag
):
    prompt = [] if flag[0] == "--prompt-file" else ["hi"]
    assert _main(monkeypatch, ["-p", *prompt, "--harness", "gaiapy", *flag]) == 0
    (argv,) = started
    assert argv[:2] == [str(gaiacpp), "-p"]
    assert argv.count("--deny-gated") == 1
    start = argv.index(flag[0])
    assert argv[start : start + len(flag)] == flag
    python_run.assert_not_called()


@pytest.mark.parametrize("flag", _PASSED_ON, ids=lambda flag: flag[0])
def test_a_passed_on_switch_without_p_is_a_usage_error(monkeypatch, capsys, flag):
    assert _main(monkeypatch, [*flag, "chat"]) == 2
    err = capsys.readouterr().err
    assert f"{flag[0]} only applies to -p" in err


def test_a_switch_gaiacpp_does_not_have_is_still_refused(
    monkeypatch, gaiacpp, started, capsys
):
    assert _main(monkeypatch, ["-p", "hi", "--not-a-switch"]) == 2
    assert "unrecognized arguments: --not-a-switch" in capsys.readouterr().err
    assert started == []


@pytest.mark.parametrize("switch", sorted(harness_cli.GAIACPP_SWITCHES_NOT_FOR_PRINT))
def test_a_gaiacpp_switch_that_is_not_for_p_is_refused_by_name(
    monkeypatch, gaiacpp, started, capsys, switch
):
    assert _main(monkeypatch, ["-p", "hi", switch, "8200"]) == 2
    err = capsys.readouterr().err
    assert f"{switch} is a gaiacpp switch that `gaia -p` doesn't take" in err
    assert started == []


def test_time_limit_with_max_turn_seconds_reaches_gaiacpp_as_two_limits(
    monkeypatch, gaiacpp, started
):
    argv = ["-p", "hi", "--time-limit", "60", "--max-turn-seconds", "90"]
    assert _main(monkeypatch, argv) == 0
    assert started == [
        [
            str(gaiacpp),
            "-p",
            "--time-limit",
            "60",
            "--max-turn-seconds",
            "90",
            "--",
            "hi",
        ]
    ]


def test_max_turn_seconds_alone_reaches_gaiacpp_once(monkeypatch, gaiacpp, started):
    assert _main(monkeypatch, ["-p", "hi", "--max-turn-seconds", "1.5"]) == 0
    assert started == [[str(gaiacpp), "-p", "--max-turn-seconds", "1.5", "--", "hi"]]


@pytest.mark.parametrize(
    "argv",
    [
        ["chat", "--debug"],
        ["-p", "hi", "--append-system-prompt=--bare"],
        ["-p", "hi", "--model", "--yolo"],
        ["-p", "hi", "--", "--bare"],
        ["--ui", "--base-url", "--provider"],
    ],
)
def test_words_that_are_not_gaiacpp_switches_are_left_alone(argv):
    assert harness_cli.split_print_passthrough(argv, cli.build_parser()) == (argv, [])


def test_a_long_option_cut_short_still_keeps_its_value():
    left, passed = harness_cli.split_print_passthrough(
        ["--prin", "hi", "--mod", "--bare", "--bare"], cli.build_parser()
    )
    assert (left, passed) == (["--prin", "hi", "--mod", "--bare"], ["--bare"])


_REAL_START_SERVER = print_mode._start_server


@pytest.fixture
def server_step(monkeypatch):
    """The real server step, with the calls that reach outside this process counted."""
    monkeypatch.setattr(print_mode, "_start_server", _REAL_START_SERVER)
    daemon = MagicMock()
    monkeypatch.setattr("gaia.llm.lemonade_service.ensure_daemon_owns_lemonade", daemon)
    ready = MagicMock(return_value=True)
    monkeypatch.setattr("gaia.llm.lemonade_manager.LemonadeManager.ensure_ready", ready)
    return daemon, ready


_GATEWAY = "https://gateway.example/v1"


def _settings(tmp_path, text):
    path = tmp_path / "settings.json"
    path.write_text(text, encoding="utf-8")
    return ["--config", str(path)]


def _other_server_flags(case, tmp_path):
    if case == "base-url":
        return ["--base-url", _GATEWAY]
    if case == "config-baseUrl":
        return _settings(tmp_path, json.dumps({"baseUrl": _GATEWAY}))
    if case == "config-baseUrl-with-bom":
        return _settings(tmp_path, "﻿" + json.dumps({"baseUrl": _GATEWAY}))
    if case == "config-provider":
        return _settings(tmp_path, json.dumps({"provider": "fireworks"}))
    if case == "config-unreadable":
        return ["--config", str(tmp_path / "absent.json")]
    if case == "config-not-json":
        return _settings(tmp_path, "{not json")
    if case == "provider":
        return ["--provider", "fireworks"]
    return []


@pytest.mark.parametrize(
    "case",
    [
        "base-url",
        "GAIA_BASE_URL",
        "GAIA_CPP_BASE_URL",
        "config-baseUrl",
        "config-provider",
        "config-baseUrl-with-bom",
        "config-unreadable",
        "config-not-json",
        "provider",
    ],
)
def test_a_run_on_another_model_server_starts_nothing_of_gaias(
    monkeypatch, tmp_path, gaiacpp, started, server_step, case
):
    flags = _other_server_flags(case, tmp_path)
    if case in ("GAIA_BASE_URL", "GAIA_CPP_BASE_URL"):
        monkeypatch.setenv(case, _GATEWAY)
    daemon, ready = server_step
    assert _main(monkeypatch, ["-p", "hi", "--model", "m", *flags]) == 0
    daemon.assert_not_called()
    ready.assert_not_called()
    assert started == [[str(gaiacpp), "-p", "--model", "m", *flags, "--", "hi"]]


@pytest.mark.parametrize(
    "case", ["plain", "config-other-keys", "config-with-bom", "provider-lemonade"]
)
def test_a_run_on_gaias_model_server_still_starts_it(
    monkeypatch, tmp_path, gaiacpp, started, server_step, case
):
    flags = []
    if case == "config-other-keys":
        flags = _settings(tmp_path, json.dumps({"provider": "lemonade", "maxSteps": 5}))
    if case == "config-with-bom":
        # A byte-order mark (what Windows PowerShell 5.1 writes) is not a
        # reason to treat the file as unreadable.
        flags = _settings(tmp_path, "﻿" + json.dumps({"maxSteps": 5}))
    if case == "provider-lemonade":
        flags = ["--provider", "lemonade"]
    daemon, ready = server_step
    assert _main(monkeypatch, ["-p", "hi", "--model", "m", *flags]) == 0
    daemon.assert_called_once()
    ready.assert_called_once()
    assert ready.call_args.kwargs["model"] == "m"
    assert ready.call_args.kwargs["preload"] is False
    assert len(started) == 1


@pytest.mark.parametrize("name", ["GAIA_BASE_URL", "GAIA_CPP_BASE_URL"])
@pytest.mark.parametrize("entry", ["chat", "--cli"])
def test_an_interactive_run_uses_the_named_server(
    monkeypatch, gaiacpp, started, server, reader, name, entry
):
    monkeypatch.setenv(name, _GATEWAY)
    assert _main(monkeypatch, [entry]) == 0
    server.assert_not_called()
    assert reader.asked == []
    assert started[0][0] == str(gaiacpp)


def test_print_attempts_choose_the_same_server_as_the_cli(monkeypatch, server):
    attempts = MagicMock(return_value={"is_error": False, "result": "ok"})
    monkeypatch.setattr(print_mode, "_run_with_attempts", attempts)
    monkeypatch.setattr(print_mode, "read_piped_input", lambda: b"")

    def target(flag=None):
        assert (
            print_mode.run("q", attempts=2, model="m", base_url=flag, other_server=True)
            == 0
        )
        return attempts.call_args.kwargs["base_url"]

    monkeypatch.setenv("GAIA_CPP_BASE_URL", _GATEWAY)
    assert target() == _GATEWAY
    monkeypatch.setenv("GAIA_BASE_URL", "https://current.example/v1")
    assert target() == "https://current.example/v1"
    assert target("https://flag.example/v1") == "https://flag.example/v1"
    server.assert_not_called()


def test_base_url_wins_over_the_other_ways_to_name_a_server(
    monkeypatch, gaiacpp, started, server
):
    monkeypatch.setenv("GAIA_BASE_URL", _GATEWAY)
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda base_url=None: True
    )
    _main(monkeypatch, ["-p", "hi", "--base-url", "http://h:1/api/v1"])
    server.assert_called_once()


def _gaiacpp_switches(*, include_short=False):
    """Switches in gaiacpp's argument loop and whether they take a value."""
    source = Path(__file__).resolve().parents[2] / "cpp/agents/gaiacpp/main.cpp"
    text = source.read_text(encoding="utf-8")
    start = text.index("Cli parseArgs(int argc, char** argv) {")
    loop = text[start : text.index('else usageError("unknown argument', start)]
    tests = list(re.finditer(r'a == "(-[^"]*)"', loop))
    switches = {}
    group = []
    for at, test in enumerate(tests):
        group.append(test.group(1))
        end = tests[at + 1].start() if at + 1 < len(tests) else len(loop)
        branch = loop[test.end() : end]
        if branch.strip() == "||":
            continue
        for name in group:
            if name != "--" and (include_short or name.startswith("--")):
                switches[name] = "need(i, a)" in branch
        group = []
    return switches


def test_launch_settings_skip_the_same_operands_as_the_native_parser():
    from gaia.daemon.sidecars import native_launch

    switches = _gaiacpp_switches(include_short=True)
    assert switches["-m"] and switches["--append-system-prompt"]
    assert native_launch._TAKES_VALUE == {
        name for name, takes_value in switches.items() if takes_value
    }


def test_every_gaiacpp_switch_is_gaias_passed_on_or_left_out_on_purpose():
    theirs = _gaiacpp_switches()
    assert len(theirs) > 50, "gaiacpp's argument loop was not read: update this test"
    assert theirs["--ctx-size"] is True and theirs["--no-memory"] is False
    own = {
        option
        for action in cli.build_parser()._actions
        for option in action.option_strings
    }
    passed = harness_cli.GAIACPP_PRINT_SWITCHES
    left_out = harness_cli.GAIACPP_SWITCHES_NOT_FOR_PRINT
    where = "src/gaia/harness_cli.py"

    unplaced = sorted(set(theirs) - own - set(passed) - set(left_out))
    assert not unplaced, (
        f"gaiacpp takes {', '.join(unplaced)}, which `gaia -p` would refuse. Add "
        f"each to GAIACPP_PRINT_SWITCHES in {where} (True when it takes a value), "
        "or to GAIACPP_SWITCHES_NOT_FOR_PRINT with the reason it is not for -p."
    )
    wrong = sorted(s for s in passed if s in theirs and passed[s] != theirs[s])
    assert not wrong, (
        f"GAIACPP_PRINT_SWITCHES in {where} disagrees with gaiacpp on whether "
        f"{', '.join(wrong)} takes a value."
    )
    gone = sorted((set(passed) | set(left_out)) - set(theirs))
    assert not gone, (
        f"{', '.join(gone)}: listed in {where}, but gaiacpp no longer takes it. "
        "Remove it."
    )
    twice = sorted((set(passed) & own) | (set(passed) & set(left_out)))
    assert not twice, (
        f"{', '.join(twice)}: in GAIACPP_PRINT_SWITCHES in {where} and also "
        "gaia's own option or left out on purpose. Keep it in one place."
    )


# ── The model that reads pictures (#9960) ───────────────────────────────────

_CLOUD = "fireworks.deepseek-v4p1-flash"
_GEMMA = "Gemma-4-E4B-it-GGUF"


def test_a_chat_model_that_cannot_see_gets_gaias_image_reader(
    monkeypatch, gaiacpp, started, reader
):
    reader.pick = (_GEMMA, None)
    assert _main(monkeypatch, ["-p", "hi", "--model", _CLOUD]) == 0
    assert started == [
        [str(gaiacpp), "-p", "--model", _CLOUD, "--vision-model", _GEMMA, "--", "hi"]
    ]
    assert reader.asked == [(_CLOUD, "http://127.0.0.1:1/api/v1")]


def test_the_saved_chat_model_is_the_one_a_reader_is_picked_for(
    monkeypatch, home, gaiacpp, started, reader
):
    (home / "config.json").write_text(json.dumps({"last_model": _CLOUD}), "utf-8")
    reader.pick = (_GEMMA, None)
    assert _main(monkeypatch, ["-p", "hi"]) == 0
    assert started == [[str(gaiacpp), "-p", "--vision-model", _GEMMA, "--", "hi"]]
    assert reader.asked[0][0] is None, "vision_reader reads the saved model itself"


def test_a_chat_model_that_reads_images_itself_gets_no_flag(
    monkeypatch, gaiacpp, started, reader
):
    reader.pick = (_GEMMA, None)
    assert _main(monkeypatch, ["-p", "hi", "--model", _GEMMA]) == 0
    assert started == [[str(gaiacpp), "-p", "--model", _GEMMA, "--", "hi"]]


def test_with_no_reader_image_reading_is_turned_off_and_says_why(
    monkeypatch, capsys, gaiacpp, started, reader
):
    reader.pick = (None, "No model here reads images.")
    assert _main(monkeypatch, ["-p", "hi", "--model", _CLOUD]) == 0
    assert started == [
        [str(gaiacpp), "-p", "--model", _CLOUD, "--no-vision", "--", "hi"]
    ]
    assert "No model here reads images." in capsys.readouterr().err


@pytest.mark.parametrize(
    "flags",
    [
        ["--vision-model", "Qwen3-VL-4B-Instruct-GGUF"],
        ["--vision-model=Qwen3-VL-4B-Instruct-GGUF"],
        ["--no-vision"],
        ["--bare"],
        ["--config", "settings.json"],
    ],
)
def test_a_run_that_picks_its_own_reader_is_left_alone(
    monkeypatch, gaiacpp, started, reader, flags
):
    reader.pick = (_GEMMA, None)
    assert _main(monkeypatch, ["-p", "hi", "--model", _CLOUD, *flags]) == 0
    [argv] = started
    assert argv.count("--vision-model") <= 1
    assert _GEMMA not in argv
    assert reader.asked == []


def test_another_model_server_gets_no_reader_from_gaias_server(
    monkeypatch, gaiacpp, started, reader
):
    reader.pick = (_GEMMA, None)
    argv = ["-p", "hi", "--model", _CLOUD, "--base-url", "http://10.0.0.9:8000/v1"]
    assert _main(monkeypatch, argv) == 0
    assert "--vision-model" not in started[0]
    assert reader.asked == []


def test_claude_launches_native_without_starting_lemonade(
    monkeypatch, gaiacpp, started
):
    def unexpected(*args, **kwargs):
        pytest.fail("Claude mode must not start Lemonade")

    monkeypatch.setattr("gaia.print_mode._start_server", unexpected)
    flags = ["--use-claude", "--claude-model", "claude-haiku-4-5"]
    assert _main(monkeypatch, ["chat", *flags]) == 0
    assert started.pop() == [str(gaiacpp), *flags]
    assert _main(monkeypatch, ["-p", "hi", *flags]) == 0
    assert started.pop() == [str(gaiacpp), "-p", *flags, "--", "hi"]


def _busy_server(monkeypatch, server):
    from gaia.llm.lemonade_manager import LemonadeManager

    def reached(*_args, **_kwargs):
        LemonadeManager._busy_notice = "Lemonade Server at http://x is busy."
        return "http://127.0.0.1:1/api/v1"

    server.side_effect = reached
    monkeypatch.setattr(LemonadeManager, "_busy_notice", None)


def test_a_busy_model_server_skips_picking_a_reader_and_says_so(
    monkeypatch, capsys, gaiacpp, started, reader, server
):
    """#11230: each reader check would wait out its own timeout on a busy server."""
    _busy_server(monkeypatch, server)
    reader.pick = (_GEMMA, None)
    assert _main(monkeypatch, ["-p", "hi", "--model", _CLOUD]) == 0
    assert started == [[str(gaiacpp), "-p", "--model", _CLOUD, "--", "hi"]]
    assert reader.asked == []
    err = capsys.readouterr().err
    assert err.count("is busy") == 1
    assert "No image reader was chosen for this run" in err
    assert "Pass --vision-model <id> to choose one." in err


def test_a_busy_model_server_still_passes_the_users_reader(
    monkeypatch, capsys, gaiacpp, started, reader, server
):
    _busy_server(monkeypatch, server)
    argv = ["-p", "hi", "--model", _CLOUD, "--vision-model", _GEMMA]
    assert _main(monkeypatch, argv) == 0
    assert started == [
        [str(gaiacpp), "-p", "--model", _CLOUD, "--vision-model", _GEMMA, "--", "hi"]
    ]
    assert reader.asked == []
    err = capsys.readouterr().err
    assert err.count("is busy") == 1
    assert "--vision-model" not in err


def test_a_busy_model_server_keeps_stdout_for_the_answer(
    monkeypatch, capsys, gaiacpp, started, server
):
    _busy_server(monkeypatch, server)
    assert _main(monkeypatch, ["-p", "hi"]) == 0
    assert capsys.readouterr().out == ""
