# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaia eval coding: finds an ai-pc-evals checkout, builds the runner's command
and environment, and passes on its report. No model and no network: the
"checkout" here is a stand-in whose two tools print what the real ones print."""

import json
import os
import sys
from pathlib import Path

import pytest

from gaia.eval import coding_suites as suites

RUNNER = """import json, pathlib, sys
args = sys.argv[1:]
run = pathlib.Path(__file__).resolve().parents[1] / "runs" / "r1"
run.mkdir(parents=True, exist_ok=True)
(run / "kw-run.json").write_text(json.dumps({"suite": args[args.index("--suite") + 1], "argv": args}))
print("eval:       v0")
print(f"run:        {run}")
sys.exit(int((pathlib.Path(__file__).parent / "exit.txt").read_text()))
"""

REPORTER = """import json, pathlib, sys
args = sys.argv[1:]
if "--fail" in pathlib.Path(__file__).with_name("mode.txt").read_text():
    sys.exit("ERROR: no graded scorecard")
pathlib.Path(args[args.index("--html") + 1]).write_text("<html>report</html>", encoding="utf-8")
print(json.dumps([{"run": args[0], "totals": {"tasks": 2, "resolved": 1}}]))
"""


@pytest.fixture
def checkout(tmp_path):
    root = tmp_path / "ai-pc-evals"
    (root / "tools").mkdir(parents=True)
    (root / "tools" / "run_eval.py").write_text(RUNNER, encoding="utf-8")
    (root / "tools" / "coding_report.py").write_text(REPORTER, encoding="utf-8")
    (root / "tools" / "exit.txt").write_text("0", encoding="utf-8")
    (root / "tools" / "mode.txt").write_text("", encoding="utf-8")
    return root


def test_a_missing_or_wrong_checkout_says_how_to_get_one(tmp_path, checkout):
    with pytest.raises(
        suites.CodingEvalError, match="Clone https://github.com/amd/ai-pc-evals"
    ):
        suites.evals_dir(None, env={})
    with pytest.raises(suites.CodingEvalError, match="not an ai-pc-evals checkout"):
        suites.evals_dir(str(tmp_path))
    (checkout / "tools" / "coding_report.py").unlink()
    with pytest.raises(suites.CodingEvalError, match="predates"):
        suites.evals_dir(str(checkout))


def test_the_checkout_comes_from_the_flag_then_the_environment(checkout):
    assert suites.evals_dir(str(checkout), env={}) == checkout.resolve()
    assert (
        suites.evals_dir(None, env={suites.ENV_DIR: str(checkout)})
        == checkout.resolve()
    )


def test_gaiacode_has_a_default_model_and_the_others_must_name_one():
    assert suites.model_for("gaiacode", None) == "fireworks.deepseek-v4p1-flash"
    assert (
        suites.model_for("gaiacode", "Qwen3.6-35B-A3B-GGUF") == "Qwen3.6-35B-A3B-GGUF"
    )
    assert suites.model_for("claude-code", "sonnet") == "sonnet"
    with pytest.raises(
        suites.CodingEvalError, match="--model is required for --agent gaia"
    ):
        suites.model_for("gaia", None)


def test_the_command_names_the_agent_model_suite_and_filters():
    cmd = suites.run_command(
        "py", "gaiacode", "m", "coding-smoke", tasks="code-go-*", tag="kind:kernel"
    )
    assert cmd == [
        "py",
        "tools/run_eval.py",
        "--agent",
        "gaiacode",
        "--model",
        "m",
        "--suite",
        "coding-smoke",
        "--tasks",
        "code-go-*",
        "--tag",
        "kind:kernel",
    ]
    assert "--tasks" not in suites.run_command("py", "gaia", "m", "coding")


def test_the_environment_points_the_runner_at_gaiacode_and_this_checkout():
    env = suites.run_environment(
        {"PATH": "p"}, gaiacode_binary="/b/gaiacode", base_url="http://h/v1"
    )
    assert (
        env["GAIACODE_EXE"] == str(Path("/b/gaiacode").resolve())
        and env["KW_LOCAL_BASE_URL"] == "http://h/v1"
    )
    assert env["KW_GAIA_PYTHON"] == sys.executable and env["PYTHONUTF8"] == "1"
    # The agent's `python` is the one with GAIA's requirements: its folder leads PATH.
    assert env["PATH"].split(os.pathsep) == [str(Path(sys.executable).parent), "p"]
    assert Path(env["KW_CODING_URL_AMD_GAIA"]) == suites.CHECKOUT
    kept = suites.run_environment(
        {"KW_GAIA_PYTHON": "/mine", "KW_CODING_URL_AMD_GAIA": "/clone"}
    )
    assert (
        kept["KW_GAIA_PYTHON"] == "/mine" and kept["KW_CODING_URL_AMD_GAIA"] == "/clone"
    )
    assert "GAIACODE_EXE" not in kept and "KW_LOCAL_BASE_URL" not in kept


def test_relative_paths_mean_the_folder_the_command_was_typed_in(
    checkout, tmp_path, monkeypatch
):
    """The runner and the report tool start in the ai-pc-evals checkout, so a
    relative binary or output folder must not be read against that folder."""
    here = tmp_path / "gaia"
    (here / "build").mkdir(parents=True)
    (here / "build" / "gaiacode").write_text("", encoding="utf-8")
    monkeypatch.chdir(here)
    env = suites.run_environment({}, gaiacode_binary="build/gaiacode")
    assert Path(env["GAIACODE_EXE"]) == (here / "build" / "gaiacode").resolve()
    # A bare name is a program on PATH, not a file here.
    assert suites.run_environment({}, gaiacode_binary="gaiacode")["GAIACODE_EXE"] == (
        "gaiacode"
    )
    run_dir = checkout / "runs" / "r1"
    run_dir.mkdir(parents=True)
    written = suites.write_report(checkout, sys.executable, run_dir, Path("out"), {})
    assert written["report"] == (here / "out" / "report.html").resolve()
    assert written["report"].is_file() and written["results"].is_file()
    assert not (checkout / "out").exists()


def test_a_missing_gaiacode_binary_stops_the_run_before_any_task(tmp_path):
    with pytest.raises(suites.CodingEvalError, match="was not found. Build gaiacode"):
        suites.check_agent(
            "gaiacode", {"GAIACODE_EXE": str(tmp_path / "nope"), "PATH": ""}
        )
    suites.check_agent("gaiacode", {"GAIACODE_EXE": sys.executable, "PATH": ""})
    suites.check_agent("claude-code", {"PATH": ""})  # the runner checks its own agents


def test_a_run_is_passed_through_and_its_report_written(checkout, tmp_path):
    seen = []
    cmd = suites.run_command(sys.executable, "gaiacode", "m", "coding-smoke")
    code, output = suites.run(
        checkout, cmd, suites.run_environment({}), echo=seen.append
    )
    run_dir = suites.run_dir_of(output)
    assert (
        code == 0
        and seen[0] == "eval:       v0"
        and run_dir == checkout / "runs" / "r1"
    )
    assert json.loads((run_dir / "kw-run.json").read_text())["suite"] == "coding-smoke"
    written = suites.write_report(
        checkout, sys.executable, run_dir, tmp_path / "out", {}
    )
    assert (
        json.loads(written["results"].read_text(encoding="utf-8"))[0]["totals"][
            "resolved"
        ]
        == 1
    )
    assert written["report"].read_text(encoding="utf-8") == "<html>report</html>"


def test_the_runners_exit_code_and_a_failed_report_are_not_hidden(checkout, tmp_path):
    (checkout / "tools" / "exit.txt").write_text("3", encoding="utf-8")
    code, output = suites.run(
        checkout,
        suites.run_command(sys.executable, "gaia", "m", "coding"),
        {},
        echo=lambda _: None,
    )
    assert code == 3 and suites.run_dir_of("nothing prepared") is None
    (checkout / "tools" / "mode.txt").write_text("--fail", encoding="utf-8")
    with pytest.raises(
        suites.CodingEvalError, match="could not report .*no graded scorecard"
    ):
        suites.write_report(
            checkout, sys.executable, suites.run_dir_of(output), tmp_path / "out", {}
        )


def test_the_default_output_folder_is_safe_as_a_folder_name():
    out = suites.default_out("gaiacode", "fireworks.accounts/x:y", "coding")
    assert out.parent == Path("eval") / "results"
    assert out.name.startswith("coding-gaiacode-fireworks.accounts-x-y-")


def test_the_cli_parses_gaia_eval_coding(monkeypatch, checkout, tmp_path, capsys):
    """The subcommand exists with its documented defaults, and a bad checkout is one clear line."""
    from gaia import cli

    monkeypatch.setattr(
        sys,
        "argv",
        ["gaia", "eval", "coding", "--evals-dir", str(tmp_path / "missing")],
    )
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert "gaia eval coding:" in str(
        stop.value
    ) and "not an ai-pc-evals checkout" in str(stop.value)
