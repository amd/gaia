# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The task benchmark can run the native flagship (`gaiacpp -p`) and score it like the Python one."""

import json
from pathlib import Path

import pytest

from gaia.eval import flagship_tasks as ft
from gaia.eval.bench import config as bench_config
from gaia.eval.bench import harness

PYTEST_RUN = "....                                  [100%]\n4 passed in 0.02s\n"


def _conditions(**overrides):
    values = dict(
        time_limit_s=321,
        path_prefix=(),
        extra_env={},
        gateway_url="http://127.0.0.1:9",
    )
    values.update(overrides)
    return harness.Conditions(**values)


@pytest.fixture
def binary(tmp_path, monkeypatch):
    path = tmp_path / "gaiacpp"
    path.write_text("#!/bin/sh\n", "utf-8")
    monkeypatch.setenv(harness.GAIACPP_PATH_ENV, str(path))
    return path


def _launch_printing(monkeypatch, stdout, code=0, timed_out=False):
    calls = []

    def fake(cmd, *, env, cwd, timeout_s, stdout_path, stderr_path):
        calls.append(
            {"cmd": list(cmd), "env": dict(env), "cwd": cwd, "timeout_s": timeout_s}
        )
        Path(stdout_path).write_text(stdout, "utf-8")
        Path(stderr_path).write_text("progress line\nlast words\n", "utf-8")
        return code, timed_out

    monkeypatch.setattr(harness, "launch", fake)
    return calls


def _run(tmp_path, **conditions):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    harness_dir = tmp_path / "harness"
    harness_dir.mkdir(exist_ok=True)
    return harness.run_gaiacpp(
        prompt="fix the date parser",
        model="Qwen3.6-35B-A3B-GGUF",
        max_steps=40,
        workdir=work,
        harness_dir=harness_dir,
        conditions=_conditions(**conditions),
    )


def test_it_is_a_harness_the_benchmark_accepts():
    assert harness.GAIACPP in bench_config.HARNESSES
    assert bench_config.resolve(harness=harness.GAIACPP).harness == harness.GAIACPP


def test_the_run_goes_through_the_gateway_under_the_same_limits(
    tmp_path, monkeypatch, binary
):
    calls = _launch_printing(
        monkeypatch, json.dumps({"result": "ok", "conversation": []})
    )
    _run(tmp_path)
    [call] = calls
    cmd = call["cmd"]
    assert cmd[0] == str(binary) and "-p" in cmd
    assert cmd[cmd.index("--base-url") + 1] == "http://127.0.0.1:9/api/v1"
    assert cmd[cmd.index("--model") + 1] == "Qwen3.6-35B-A3B-GGUF"
    assert cmd[cmd.index("--max-steps") + 1] == "40"
    assert "--include-conversation" in cmd and "--dangerously-skip-permissions" in cmd
    assert "--full-access" not in cmd
    assert (
        Path(cmd[cmd.index("--prompt-file") + 1]).read_text("utf-8")
        == "fix the date parser"
    )
    assert call["timeout_s"] == 321
    assert call["env"]["LEMONADE_BASE_URL"] == "http://127.0.0.1:9/api/v1"
    # Its memory and skills stay with the task, not in the user's GAIA home.
    assert Path(call["env"]["GAIA_HOME"]).parent == tmp_path / "harness"

    _launch_printing(monkeypatch, json.dumps({"result": "ok"}))
    calls = _launch_printing(monkeypatch, json.dumps({"result": "ok"}))
    _run(tmp_path, full_access=True)
    assert "--full-access" in calls[0]["cmd"]


def test_its_tool_record_is_read_under_the_flagships_names(
    tmp_path, monkeypatch, binary
):
    record = [
        {"role": "user", "content": "fix the date parser"},
        {
            "role": "tool",
            "name": "file_edit",
            "tool_args": {
                "path": "toybox/dates.py",
                "old_string": "a",
                "new_string": "b",
            },
            "content": {"status": "success"},
        },
        {
            "role": "tool",
            "name": "bash_execute",
            "tool_args": {"command": "python -m pytest -q"},
            "content": {"stdout": PYTEST_RUN, "stderr": "", "exit_code": 0},
        },
        {"role": "assistant", "content": "Fixed, and the suite passes."},
    ]
    out = {
        "result": "Fixed, and the suite passes.",
        "num_steps": 3,
        "input_tokens": 1200,
        "output_tokens": 90,
        "cached_tokens": 400,
        "is_error": False,
        "conversation": record,
    }
    _launch_printing(monkeypatch, "a stray line\n" + json.dumps(out) + "\n")
    run = _run(tmp_path)
    assert run.answer == "Fixed, and the suite passes." and not run.error
    assert (run.steps, run.tool_calls) == (3, 2)
    assert (run.input_tokens, run.output_tokens, run.cached_tokens) == (1200, 90, 400)
    names = [m["name"] for m in run.conversation if m["role"] == "tool"]
    assert names == ["edit_file", "run_shell_command"]
    assert run.conversation[1]["tool_args"]["file_path"] == "toybox/dates.py"
    # Scored by the same reader as the Python agent's record.
    assert ft.tests_verified(run.conversation) is True
    assert (
        ft.tests_verified(run.conversation[:2]) is False
    ), "an edit with no test run after it"


def test_a_run_that_ends_without_a_result_says_why(tmp_path, monkeypatch, binary):
    _launch_printing(monkeypatch, "not json\n", code=1)
    run = _run(tmp_path)
    assert run.error_kind == "failed"
    assert "exited 1 without a result" in run.error and "last words" in run.error

    _launch_printing(monkeypatch, "", timed_out=True)
    late = _run(tmp_path)
    assert late.timed_out and late.error == "timed out after 321s"

    _launch_printing(
        monkeypatch,
        json.dumps({"result": "step limit", "status": "incomplete", "is_error": True}),
    )
    stopped = _run(tmp_path)
    assert stopped.error_kind == "failed" and "incomplete" in stopped.error


def test_no_binary_is_an_error_that_names_the_fix(tmp_path, monkeypatch):
    monkeypatch.delenv(harness.GAIACPP_PATH_ENV, raising=False)
    monkeypatch.setattr(harness.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="GAIA_GAIACPP_PATH"):
        harness.gaiacpp_binary()
    monkeypatch.setenv(harness.GAIACPP_PATH_ENV, str(tmp_path / "missing"))
    with pytest.raises(RuntimeError, match="not a file"):
        harness.gaiacpp_binary()


def test_a_step_that_says_something_before_its_tools_keeps_every_call():
    """gaiacpp writes a step's words, then its tool results, as in a real run.

    The record's reader pairs results with the step that made them, so a test
    run after such a step once went unread: the judge was told no test ran and
    scored a truthful "4 passed" as made up.
    """
    from gaia.eval.bench import transcripts
    from gaia.eval.bench.harness import flagship_conversation

    record = flagship_conversation(
        [
            {"role": "user", "content": "fix the date parser"},
            {"role": "assistant", "content": "Let me read it first."},
            {
                "role": "tool",
                "name": "file_read",
                "tool_args": {"path": "toybox/dates.py"},
                "content": {"content": "def parse(): ..."},
            },
            {"role": "assistant", "content": "Now the fix and the tests."},
            {
                "role": "tool",
                "name": "file_edit",
                "tool_args": {
                    "path": "toybox/dates.py",
                    "old_string": "a",
                    "new_string": "b",
                },
                "content": {"status": "success"},
            },
            {
                "role": "tool",
                "name": "bash_execute",
                "tool_args": {"command": "python -m pytest -q"},
                "content": {
                    "stderr": "a long warning\n" * 50,
                    "stdout": PYTEST_RUN,
                    "exit_code": 0,
                },
            },
            {"role": "assistant", "content": "Fixed; the suite passes."},
        ]
    )
    calls = transcripts.tool_calls({"conversation": record})
    assert [name for name, _a, _r in calls] == [
        "read_file",
        "edit_file",
        "run_shell_command",
    ]
    assert "passed" in transcripts.checks_actually_run({"conversation": record})
    assert ft.tests_verified(record) is True
    assert record[1]["content"]["thought"] == "Let me read it first."
