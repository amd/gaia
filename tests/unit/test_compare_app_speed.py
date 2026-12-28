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
    "cold_reply_s": 20.0,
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
        ("cold_reply_s", 40.0, "up from 20 in the last release"),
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
    new = Leg(numbers={"app_start_s": 9.0}, missing={"cold_reply_s": "no such model"})
    (failure,) = speed.gaps("m/full", {"new": new})
    assert "cold_reply_s" in failure and "no such model" in failure


def test_a_step_only_the_release_can_do_fails():
    new = _leg()
    del new.numbers["large_result_s"]
    new.missing["large_result_s"] = "the model called no tool"
    (failure,) = speed.gaps("m/full", {"new": new, "old": _leg()})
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


def _done(content):
    return {**_event("done", 1, content), "stats": {"model": MODEL}}


def _tool(name, args, data):
    return [
        dict(_event("tool_args", 0.2), tool=name, args=args),
        dict(_event("tool_result", 0.5), tool=name, data=data, success=True),
        _event("chunk", 0.7, "Done."),
    ]


def test_the_timed_read_has_to_find_the_planted_file(tmp_path):
    speed._write_files(tmp_path)
    path = tmp_path / "launch.txt"
    events = _tool("read_file", {"path": str(path)}, {"content": speed.LAUNCH})
    assert speed.after_tool(events, path) == pytest.approx(0.2)
    for changed in [
        [events[0], dict(events[1], success=False), events[2]],
        [dict(events[0], args={"path": "other.txt"}), *events[1:]],
        _tool("read_file", {"path": str(path)}, {"content": "wrong"}),
        _tool("list_files", {}, {"content": speed.LAUNCH}),
        events + _tool("list_files", {}, {}),
        events[2:],
    ]:
        with pytest.raises(RuntimeError):
            speed.after_tool(changed, path)


def test_the_command_and_its_entire_output_have_to_match(tmp_path):
    command = speed._write_files(tmp_path)
    log = tmp_path / "build.log"
    expected = log.read_text(encoding="utf-8")
    assert len(expected) >= 80000
    args = {"command": command}
    data = {"exit_code": 0, "stdout": expected}
    valid = _tool("run_shell_command", args, data)
    assert speed.after_tool(valid, log, command) == pytest.approx(0.2)
    for changed in [
        _tool("run_shell_command", {"command": "echo done"}, data),
        _tool("run_shell_command", args, dict(data, exit_code=1)),
        _tool("run_shell_command", args, dict(data, stdout=expected[:100])),
        _tool("run_shell_command", args, dict(data, timed_out=True)),
        _tool("list_files", args, data),
    ]:
        with pytest.raises(RuntimeError):
            speed.after_tool(changed, log, command)


@pytest.mark.parametrize(
    "changed",
    [
        {"cancelled": True},
        {"failed": True},
        {"content": "No."},
        {"model": "other", "stats": {}},
        {"stats": {"model": MODEL, "measured_model": "wrong"}},
    ],
)
def test_a_fast_wrong_or_cancelled_turn_is_not_evidence(changed):
    done = _done("Lynx.")
    speed.check_reply([done], MODEL, "lynx")
    with pytest.raises(RuntimeError):
        speed.check_reply([{**done, **changed}], MODEL, "lynx")


def test_writing_speed_counts_characters_after_the_first_piece():
    count = [f"{i} " for i in range(1, 151)]
    events = [_event("chunk", i / 10, part) for i, part in enumerate(count)]
    assert speed.writing_speed(events) == pytest.approx(len("".join(count[1:])) / 14.9)
    with pytest.raises(RuntimeError, match="too few"):
        speed.writing_speed(events[:3])
    with pytest.raises(RuntimeError, match="incomplete"):
        speed.writing_speed(events[:125])
    with pytest.raises(RuntimeError, match="count from"):
        speed.check_reply([_done("1 2 3")], MODEL)


@pytest.fixture
def run(monkeypatch, tmp_path):
    """main() with each build's legs played from a list."""

    def play(new, old, *extra):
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
                *extra,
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
    assert code == speed.EXIT_REGRESSED == 3
    assert "one_word_turn_s" in record["failures"][0]
    assert "13.40" in summary and "one_word_turn_s" in summary


def test_the_record_says_where_the_numbers_came_from(run):
    _, record, _ = run([_leg()], [_leg()])
    for field in ("build", "date", "machine", "run"):
        assert record[field], field
    (case,) = record["results"]
    assert case.startswith(f"{MODEL}/")


@pytest.mark.parametrize("side", ["new", "old", "both"])
def test_no_baseline_or_shared_gap_is_incomplete_after_retries(run, side):
    partial = _leg()
    del partial.numbers["tool_step_s"]
    partial.missing["tool_step_s"] = "tool unavailable"
    new = _leg() if side == "old" else partial
    old = _leg() if side == "new" else partial
    code, record, summary = run([new] * 3, [old] * 3)
    assert code == speed.EXIT_NOT_MEASURED == 2
    assert not record["failures"]
    assert len(record["not_measured"]) == (2 if side == "both" else 1)
    assert "NOT MEASURED" in summary and "tool unavailable" in summary


def test_an_empty_baseline_is_retried_and_can_recover(run):
    code, record, _ = run(
        [_leg(), _leg()], [Leg(missing={"everything": "timeout"}), _leg()]
    )
    assert code == 0
    assert not record["not_measured"] and not record["failures"]


def test_a_regression_and_a_gap_are_both_reported(run):
    new = _leg(one_word_turn_s=13.4)
    del new.numbers["app_start_s"]
    code, record, _ = run([new] * 3, [_leg()] * 3)
    assert code == speed.EXIT_REGRESSED
    assert "one_word_turn_s" in record["failures"][0]
    assert "app_start_s" in record["not_measured"][0]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -0.5])
@pytest.mark.parametrize("metric", ["app_start_s", "writing_speed"])
def test_an_invalid_number_on_either_side_cannot_pass(run, bad, metric):
    broken = _leg(**{metric: bad})
    for new, old in [(broken, _leg()), (_leg(), broken)]:
        code, record, _ = run([new] * 3, [old] * 3)
        assert code == speed.EXIT_NOT_MEASURED
        assert metric in record["not_measured"][0]
        json.dumps(record, allow_nan=False)


def test_simultaneous_chunks_have_no_rate():
    with pytest.raises(RuntimeError, match="no time elapsed"):
        speed.writing_speed([_event("chunk", 1.0, "Foo")] * 20)


def test_a_request_for_zero_runs_must_not_pass(run):
    with pytest.raises(SystemExit) as exc:
        run([], [], "--runs", "0")
    assert exc.value.code == 2


def test_a_missing_third_message_keeps_a_measured_regression(
    monkeypatch, tmp_path, run
):
    app = speed.App(tmp_path / "app", tmp_path, tmp_path / "gaiacpp")
    monkeypatch.setattr(app, "start_backend", lambda **kwargs: None)
    monkeypatch.setattr(app, "new_chat", lambda: "fixture")
    monkeypatch.setattr(speed, "_unload", lambda state: None)
    monkeypatch.setattr(speed, "READING_S", 0)

    def send(_session, text):
        if not text.startswith("Reply with only"):
            raise RuntimeError("only timing the short turns")
        word = text.split()[-1]
        if word == "heron":
            raise RuntimeError("message 3 failed")
        done = _done(word)
        if word == "lynx":
            done["at"] = 13.4
        return [_event("chunk", 2.004 if word == "lynx" else 0.1, word), done]

    monkeypatch.setattr(app, "send", send)
    leg = speed.measure(app, {"port": 1}, MODEL, None)
    code, record, summary = run([leg] * 3, [_leg()] * 3)
    assert code == speed.EXIT_REGRESSED
    assert any("one_word_turn_s" in msg for msg in record["failures"])
    assert any("2.004" in msg for msg in record["failures"])
    assert "message-3" in summary and "message 3 failed" in summary


def test_only_the_selected_mode_can_use_the_registered_text_twin():
    full = "Qwen3.5-4B-GGUF"
    text = "user.Qwen3.5-4B-Text-GGUF"
    assert speed.selected_model(full, "light", text) == text
    assert speed.selected_model(full, "light", full) == full
    with pytest.raises(RuntimeError, match="backend selected"):
        speed.selected_model(full, "balanced", text)
    with pytest.raises(RuntimeError, match="backend selected"):
        speed.selected_model(full, "light", "user.Qwen3.5-2B-Text-GGUF")


def test_different_model_builds_are_incomplete_even_with_valid_times(run):
    new, old = _leg(app_start_s=25), _leg()
    new.selected, old.selected = "user.Qwen3.5-4B-Text-GGUF", "Qwen3.5-4B-GGUF"
    code, record, summary = run([new] * 3, [old] * 3)
    assert code == speed.EXIT_NOT_MEASURED
    assert not record["failures"]
    assert "different models" in summary
    assert speed.best([old, new]).numbers == {}
