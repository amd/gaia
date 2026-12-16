# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import json
import subprocess
import sys

import pytest

from ._scripts import FINETUNE, load


@pytest.fixture
def t2s():
    return load("record/traj_to_sft.py")


def _scorecard(path, turns):
    card = {
        "scenarios": [
            {
                "scenario_id": sid,
                "status": "PASS" if ok else "FAIL",
                "turns": [{"turn": 1, "user_message": msg, "pass": ok}],
            }
            for sid, msg, ok in turns
        ]
    }
    path.write_text(json.dumps(card), encoding="utf-8")
    return path


def _call(user_text, reply, status=200, thinking=False):
    return {
        "status": status,
        "request": {
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": user_text},
            ],
            "tools": [{"type": "function", "function": {"name": "read_file"}}],
            "chat_template_kwargs": {"enable_thinking": thinking},
        },
        "reply": reply,
    }


REPLY = {"content": "Done.", "finish_reason": "stop"}


def test_keeps_a_passed_turn_with_the_row_shape(t2s, tmp_path):
    idx = t2s.turn_index(
        [_scorecard(tmp_path / "s.json", [("sc1", "list files", True)])]
    )
    row, why = t2s.to_row(_call("<ctx>list files</ctx>", REPLY), idx, 4000)
    assert why is None
    assert set(row) == {"messages", "tools", "enable_thinking", "scenario", "turn"}
    assert row["messages"][-1] == {"role": "assistant", "content": "Done."}
    assert row["messages"][:-1] == _call("x", REPLY)["request"]["messages"][:1] + [
        {"role": "user", "content": "<ctx>list files</ctx>"}
    ]
    assert (row["scenario"], row["turn"], row["enable_thinking"]) == ("sc1", 1, False)


def test_drops_a_failed_turn_and_unmatched_calls(t2s, tmp_path):
    idx = t2s.turn_index(
        [_scorecard(tmp_path / "s.json", [("sc1", "list files", False)])]
    )
    assert t2s.to_row(_call("list files", REPLY), idx, 4000) == (None, "turn failed")
    assert t2s.to_row(_call("something else", REPLY), idx, 4000) == (
        None,
        "no matching turn",
    )


@pytest.mark.parametrize(
    "call,why",
    [
        (_call("go", REPLY, status=500), "http error"),
        (_call("go", {"content": "x", "finish_reason": "length"}), "cut off"),
        (_call("go", {"content": "  "}), "empty or bad arguments"),
        (
            _call(
                "go",
                {"tool_calls": [{"function": {"name": "f", "arguments": "{bad"}}]},
            ),
            "empty or bad arguments",
        ),
        (
            _call("go", {"content": "x", "reasoning_content": "r" * 11}, thinking=True),
            "reasoning too long",
        ),
    ],
)
def test_drop_reasons(t2s, tmp_path, call, why):
    idx = t2s.turn_index([_scorecard(tmp_path / "s.json", [("sc", "go", True)])])
    assert t2s.to_row(call, idx, 10) == (None, why)


def test_tool_call_arguments_are_parsed_and_reasoning_kept_only_when_thinking(t2s):
    reply = {
        "content": "",
        "reasoning_content": " why ",
        "tool_calls": [{"function": {"name": "f", "arguments": '{"a": 1}'}}],
    }
    msg = t2s.reply_message(reply, thinks=True)
    assert msg["tool_calls"] == [
        {"type": "function", "function": {"name": "f", "arguments": {"a": 1}}}
    ]
    assert msg["reasoning_content"] == "why"
    assert "reasoning_content" not in t2s.reply_message(reply, thinks=False)


def test_longest_matching_turn_wins(t2s, tmp_path):
    idx = t2s.turn_index(
        [
            _scorecard(
                tmp_path / "s.json",
                [("short", "files", False), ("long", "list files", True)],
            )
        ]
    )
    row, _ = t2s.to_row(_call("please list files now", REPLY), idx, 4000)
    assert row["scenario"] == "long"


def test_cli_writes_only_kept_rows(tmp_path):
    card = _scorecard(
        tmp_path / "s.json", [("ok", "alpha", True), ("bad", "beta", False)]
    )
    calls = tmp_path / "calls.jsonl"
    calls.write_text(
        "\n".join(json.dumps(_call(u, REPLY)) for u in ("alpha", "beta", "gamma"))
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "train.jsonl"
    res = subprocess.run(
        [
            sys.executable,
            str(FINETUNE / "record" / "traj_to_sft.py"),
            str(out),
            "--calls",
            str(calls),
            "--scorecards",
            str(card),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert [r["scenario"] for r in rows] == ["ok"]
    assert "kept 1 calls from 1 scenarios" in res.stdout
