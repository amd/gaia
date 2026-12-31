# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import json
import subprocess
import sys

import pytest

from ._scripts import FINETUNE, load

REFUSAL = (
    '{"error":"Not run: `python x.py` needs your approval, and this run can only '
    'approve commands that are safe to run unattended."}'
)


@pytest.fixture
def sr():
    return load("record/screen_rows.py")


def _row(*tail, user="count the rows"):
    return {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": user},
            *tail,
        ],
        "scenario": "s",
        "turn": 1,
    }


def _tool(content):
    return {"role": "tool", "content": content}


def _answer(text):
    return {"role": "assistant", "content": text}


def test_keeps_an_ordinary_row(sr):
    assert sr.drop_reason(_row(_tool("42 rows"), _answer("There are 42 rows."))) is None


def test_drops_a_row_recorded_against_a_refused_shell(sr):
    row = _row(_tool(REFUSAL), _answer("I read the file instead: 42 rows."))
    assert sr.drop_reason(row) == "refused shell in context"


def test_drops_a_claimed_check_with_no_tool_call(sr):
    row = _row(_answer("I verified that the total is 42."))
    assert sr.drop_reason(row) == "claims a check with no tool call this turn"


def test_keeps_a_claimed_check_backed_by_a_tool_call(sr):
    row = _row(_tool("42"), _answer("I ran the script and it printed 42."))
    assert sr.drop_reason(row) is None


def test_a_tool_call_in_an_earlier_turn_does_not_back_the_claim(sr):
    row = _row(
        _tool("42"),
        _answer("42."),
        {"role": "user", "content": "sure?"},
        _answer("Yes, I double-checked it."),
    )
    assert sr.drop_reason(row) == "claims a check with no tool call this turn"


def test_cli_merges_and_drops_duplicates(tmp_path):
    good = _row(_tool("42 rows"), _answer("There are 42 rows."))
    a, b, out = tmp_path / "a.jsonl", tmp_path / "b.jsonl", tmp_path / "out.jsonl"
    a.write_text(json.dumps(good) + "\n", encoding="utf-8")
    b.write_text(
        json.dumps(good) + "\n" + json.dumps(_row(_tool(REFUSAL), _answer("x"))) + "\n",
        encoding="utf-8",
    )
    run = subprocess.run(
        [
            sys.executable,
            str(FINETUNE / "record/screen_rows.py"),
            str(out),
            str(a),
            str(b),
        ],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1
    assert "duplicate" in run.stdout and "refused shell in context" in run.stdout


def test_cli_fails_when_nothing_is_kept(tmp_path):
    a, out = tmp_path / "a.jsonl", tmp_path / "out.jsonl"
    a.write_text(
        json.dumps(_row(_tool(REFUSAL), _answer("x"))) + "\n", encoding="utf-8"
    )
    run = subprocess.run(
        [sys.executable, str(FINETUNE / "record/screen_rows.py"), str(out), str(a)],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 1
    assert not out.exists()


def _calls(*names):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"type": "function", "function": {"name": n, "arguments": {}}}
            for n in names
        ],
    }


FAILED = '{"error": "File not found: data.csv"}'
OK = '{"rows": 42}'


def _screen(sr, tmp_path, rows):
    path = tmp_path / "rows.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    kept, counts = sr.screen([str(path)])
    return [len(r["messages"]) for r in kept], counts


@pytest.mark.parametrize(
    "content,bad",
    [
        (FAILED, True),
        ('{"exit_code": 2, "stdout": ""}', True),
        ('{"exit_code": 0, "stdout": "Traceback (most recent call last):\\n"}', True),
        ("Traceback (most recent call last):\n  File ...", True),
        ([{"type": "text", "text": FAILED}], True),
        (OK, False),
        ('{"exit_code": 0, "stdout": "done", "error": null}', False),
        ("42 rows", False),
    ],
)
def test_failed_reads_a_tool_result(sr, content, bad):
    assert sr.failed(content) is bad


def test_drops_a_call_that_all_failed_and_keeps_the_recovery(sr, tmp_path):
    first = _row(_calls("read_file"))
    recovery = _row(_calls("read_file"), _tool(FAILED), _calls("list_dir"))
    answer = _row(
        _calls("read_file"),
        _tool(FAILED),
        _calls("list_dir"),
        _tool(OK),
        _answer("There are 42 rows."),
    )
    kept, counts = _screen(sr, tmp_path, [first, recovery, answer])
    assert kept == [5, 7]
    assert counts["every tool call failed"] == 1


def test_keeps_a_call_that_only_partly_failed(sr, tmp_path):
    call = _row(_calls("read_file", "list_dir"))
    answer = _row(
        _calls("read_file", "list_dir"),
        _tool(FAILED),
        _tool(OK),
        _answer("There are 42 rows."),
    )
    kept, counts = _screen(sr, tmp_path, [call, answer])
    assert kept == [3, 6]
    assert "every tool call failed" not in counts


def test_judges_a_call_only_by_its_own_trajectory(sr, tmp_path):
    ours = _row(_calls("read_file"))
    other_run = _row(_calls("list_dir"), _tool(FAILED), _answer("No file."))
    kept, counts = _screen(sr, tmp_path, [ours, other_run])
    assert kept == [3, 5]
    assert counts["tool calls not judged: no later row"] == 1
