# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/compare_app_speed.py: what it reads from a turn, and what fails a release."""

from __future__ import annotations

import json

import pytest

from util import compare_app_speed as speed
from util.compare_app_speed import Leg

MODEL = "Qwen4-35B-A3B-Loom"
GOOD = {
    "app_start_s": 10.0,
    "model_switch_s": 20.0,
    "first_word_s/message-1": 0.5,
    "first_word_s/message-2": 0.5,
    "first_word_s/message-3": 0.5,
    "one_word_turn_s": 1.0,
    "tool_step_s": 0.5,
    "large_result_s": 5.0,
    "writing_speed": 200.0,
}


def _leg(**changed):
    return Leg(
        numbers={**GOOD, **{k.replace("__", "/"): v for k, v in changed.items()}}
    )


def _event(kind, at, content=""):
    return {"type": kind, "at": at, "content": content}


def test_a_build_like_the_release_passes():
    assert speed.judge("m/full", _leg(app_start_s=11.0), _leg()) == []


@pytest.mark.parametrize(
    "name, value, said",
    [
        ("first_word_s/message-2", 5.6, "past its limit of 2 s"),
        ("one_word_turn_s", 13.4, "past its limit of 6 s"),
        ("tool_step_s", 5.6, "past its limit of 5 s"),
        ("large_result_s", 85.0, "past its limit of 30 s"),
        ("app_start_s", 20.0, "up from 10 in the last release"),
        ("model_switch_s", 40.0, "up from 20 in the last release"),
        ("first_word_s/message-1", 3.0, "up from 0.5 in the last release"),
        ("writing_speed", 150.0, "down from 200 in the last release"),
    ],
)
def test_each_wait_fails_the_release_on_its_own(name, value, said):
    new = Leg(numbers={**GOOD, name: value})
    (failure,) = speed.judge("m/full", new, _leg())
    assert name.split("/")[0] in failure and said in failure
    assert "What the user feels" in failure and "speed_sizes" in failure


def test_a_ceiling_holds_with_no_release_to_compare_with():
    assert speed.judge("m/full", _leg(one_word_turn_s=13.4), None)
    assert speed.judge("m/full", _leg(app_start_s=60.0), None) == []


def test_a_model_nothing_could_time_is_not_a_pass():
    new = Leg(numbers={"app_start_s": 9.0}, missing={"model_switch_s": "no such model"})
    (failure,) = speed.judge("m/full", new, None)
    assert "NOT MEASURED" in failure and "no such model" in failure


def test_a_step_only_the_release_can_do_fails():
    new = _leg()
    del new.numbers["large_result_s"]
    new.missing["large_result_s"] = "the model called no tool"
    (failure,) = speed.judge("m/full", new, _leg())
    assert "large_result_s" in failure and "called no tool" in failure


def test_the_best_run_counts_and_a_step_any_run_timed_is_measured():
    slow = _leg(one_word_turn_s=9.0, writing_speed=90.0)
    failed = Leg(missing={"tool_step_s": "timed out", "email": "never worked"})
    out = speed.best([slow, _leg(), failed])
    assert out.numbers == GOOD
    assert out.missing == {"email": "never worked"}


def test_thinking_counts_as_the_first_sign_and_blank_text_does_not():
    events = [_event("chunk", 0.1, " "), _event("thinking", 0.4, "Hm"), _event("chunk", 2, "Hi")]  # fmt: skip
    assert speed.first_sign(events) == 0.4


def test_a_tool_step_runs_from_the_last_result():
    events = [
        _event("thinking", 0.4, "Hm"),
        _event("tool_result", 3.0),
        _event("tool_result", 5.0),
        _event("chunk", 5.5, "It says marigold."),
    ]
    assert speed.after_tool(events) == pytest.approx(0.5)
    with pytest.raises(RuntimeError, match="called no tool"):
        speed.after_tool(events[:1])


def test_writing_speed_counts_characters_after_the_first_piece():
    events = [_event("chunk", i / 10, "12345") for i in range(21)]
    assert speed.writing_speed(events) == pytest.approx(50)
    with pytest.raises(RuntimeError, match="too few"):
        speed.writing_speed(events[:3])


@pytest.fixture
def run(monkeypatch, tmp_path):
    """main() with each build's legs played from a list."""

    def play(new, old):
        legs = {"new": iter(new), "old": iter(old)}
        for name in ("new.exe", "old.exe", "state.json"):
            (tmp_path / name).write_text("{}", encoding="utf-8")
        (tmp_path / "src").mkdir(exist_ok=True)

        def once(_root, build, *_args):
            return next(legs["new" if build[1].name == "new.exe" else "old"])

        monkeypatch.setattr(speed, "_run_once", once)
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
        out = tmp_path / "speed.json"
        code = speed.main(
            [
                *("--new", str(tmp_path / "new.exe")),
                *("--old", str(tmp_path / "old.exe")),
                *("--old-src", str(tmp_path / "src")),
                *("--state", str(tmp_path / "state.json")),
                *("--models", MODEL, "--out", str(out)),
            ]
        )
        summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
        return code, json.loads(out.read_text(encoding="utf-8")), summary

    return play


def test_a_lone_slow_run_is_measured_again(run):
    code, record, _ = run([_leg(one_word_turn_s=9.0), _leg()], [_leg(), _leg()])
    assert code == 0 and record["failures"] == []


def test_a_slow_build_fails_every_round(run):
    slow = [_leg(one_word_turn_s=13.4)] * 3
    code, record, summary = run(slow, [_leg()] * 3)
    assert code == 1
    assert "one_word_turn_s" in record["failures"][0]
    assert "13.40" in summary and "one_word_turn_s" in summary


def test_the_record_says_where_the_numbers_came_from(run):
    _, record, _ = run([_leg()], [_leg()])
    for field in ("build", "date", "machine", "run"):
        assert record[field], field
    (case,) = record["results"]
    assert case.startswith(f"{MODEL}/")
