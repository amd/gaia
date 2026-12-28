# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for util/compare_gaiacpp_release.py: the gates and the parsing, without a model."""

from __future__ import annotations

import importlib.util
import itertools
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[2] / "util" / "compare_gaiacpp_release.py"
_spec = importlib.util.spec_from_file_location("compare_gaiacpp_release", _PATH)
compare = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compare)


def _run(prompt_tokens=10000, ttft_s=2.0, tps=50.0):
    speeds = tps if isinstance(tps, list) else [tps] * compare.DECODES_PER_RUN
    return {"prompt_tokens": prompt_tokens, "ttft_s": ttft_s, "tps": speeds}


def _results(old, new):
    return {"Gemma-4-E4B-it-GGUF": {"old": old, "new": new}}


def _judge(results):
    return compare.judge(
        results, max_prompt_growth=0.05, max_ttft_growth=0.20, max_tps_drop=0.10
    )


def test_a_build_like_the_release_passes():
    assert _judge(_results([_run(), _run()], [_run(10200, 2.2, 48.0), _run()])) == []


def test_the_rc10_prompt_growth_fails():
    # v0.28.0 against v0.28.1-rc10 on the full tool set: the growth this gate exists for.
    failures = _judge(_results([_run(11925)], [_run(15986)]))
    assert len(failures) == 1
    assert "grew from 11925 to 15986 tokens (+34%)" in failures[0]


def test_a_slower_first_token_fails_but_small_noise_does_not():
    assert _judge(_results([_run(ttft_s=0.4)], [_run(ttft_s=0.9)])) == []
    failures = _judge(_results([_run(ttft_s=4.0)], [_run(ttft_s=6.0)]))
    assert failures and "time to first token rose from 4.00 s to 6.00 s" in failures[0]


def test_slower_decoding_fails():
    failures = _judge(_results([_run(tps=50.0)], [_run(tps=40.0)]))
    assert failures and "decoding fell from 50.0 to 40.0" in failures[0]


def _sampled(old, new):
    """Compare two builds whose decode replies run at these speeds, repeated in order."""
    speeds = {"old": itertools.cycle(old), "new": itertools.cycle(new)}

    def measure(leg):
        return _run(
            tps=[next(speeds[leg]) for _ in range(compare.DECODES_PER_RUN)],
        )

    legs = compare.compare_model("m", measure, runs=2, max_runs=5, max_tps_drop=0.10)
    results = {"m": legs}
    return legs, _judge(results), compare.unstable(results, 0.10)


@pytest.mark.parametrize("speeds", [[92, 108], [67, 67, 67, 73.7]])
def test_only_more_than_ten_percent_from_the_build_median_needs_extra_runs(speeds):
    legs, failures, unstable = _sampled(speeds, speeds)
    assert len(legs["old"]) == len(legs["new"]) == 2
    assert not failures and not unstable


@pytest.mark.parametrize("odd", [2, 3])
def test_at_most_a_tenth_of_the_replies_may_still_be_odd(odd):
    legs, failures, unstable = _sampled([85], [44] * odd + [85] * (20 - odd))
    assert len(legs["old"]) == len(legs["new"]) == 5
    assert not failures
    assert bool(unstable) == (odd > 2)


def test_a_steady_ten_percent_drop_fails():
    legs, failures, unstable = _sampled([100.0, 101.0, 99.0], [90.0, 91.0, 89.0])
    assert failures and "decoding fell from 100.0 to 90.0" in failures[0]
    assert not unstable
    assert len(legs["new"]) == 2, "steady builds need no extra runs"


@pytest.mark.parametrize("slow_first", [True, False])
def test_a_slowdown_in_a_third_of_the_replies_is_reported(slow_first):
    new = [44.0, 85.0, 86.0] if slow_first else [85.0, 86.0, 44.0]
    legs, failures, unstable = _sampled([86.0, 87.0], new)
    assert len(legs["old"]) == len(legs["new"]) == 5
    assert failures == []
    assert "44.0" in unstable["m"] and "(median 85.0)" in unstable["m"]


def test_one_slow_reply_is_outvoted_after_more_runs():
    new = [44.3] + [85.1] * 19
    legs, failures, unstable = _sampled([86.0], new)
    assert len(legs["new"]) == 5
    assert failures == [] and unstable == {}


def test_a_real_drop_with_one_odd_reply_still_fails():
    _, failures, unstable = _sampled([86.0], [95.0] + [70.0] * 19)
    assert failures and "decoding fell from 86.0 to 70.0" in failures[0]
    assert unstable == {}


def test_a_busy_machine_is_unstable_not_a_regression():
    speeds = [62.9, 91.8, 67.7, 73.5]
    _, failures, unstable = _sampled(speeds, speeds[::-1])
    assert failures == [] and "release 62.9" in unstable["m"]


def test_an_unstable_speed_still_judges_the_prompt():
    new = [_run(16000, tps=[44.0, 85.0, 86.0, 44.0])]
    failures = _judge(_results([_run(12000)], new))
    assert len(failures) == 1 and "first-turn prompt grew" in failures[0]


def test_an_unstable_speed_ends_as_not_measured(monkeypatch, tmp_path, capsys):
    for name in ("old", "new"):
        (tmp_path / name).write_bytes(b"")
    speeds = itertools.cycle([44.0, 85.0, 86.0])

    def measure(_base, binary, _model, _home):
        slow = binary.endswith("new")
        return _run(tps=[next(speeds) if slow else 86.0 for _ in range(4)])

    monkeypatch.setattr(compare, "measure", measure)
    argv = ["--old", str(tmp_path / "old"), "--new", str(tmp_path / "new")]
    argv += ["--models", "m", "--base-url", "http://127.0.0.1:1"]
    assert compare.main(argv) == compare.EXIT_NOT_MEASURED
    assert "decode speed is unstable" in capsys.readouterr().err


def test_the_median_hides_one_bad_run():
    old = [_run(ttft_s=2.0)] * 3
    new = [_run(ttft_s=2.0), _run(ttft_s=9.0), _run(ttft_s=2.1)]
    assert _judge(_results(old, new)) == []


def test_every_model_is_judged_on_its_own():
    results = {
        "Gemma-4-E4B-it-GGUF": {"old": [_run()], "new": [_run()]},
        "Qwen4-35B-A3B-GGUF": {"old": [_run(12000)], "new": [_run(16000)]},
    }
    failures = _judge(results)
    assert len(failures) == 1 and failures[0].startswith("Qwen4-35B-A3B-GGUF:")


def _call(**changes):
    return {
        "kind": "llm",
        "input_tokens": 10944,
        "cached_tokens": 0,
        "output_tokens": 300,
        "ttft_s": 3.1,
        "wall_s": 8.1,
        **changes,
    }


def _stream(*lines, **result):
    done = {"type": "result", "is_error": False, **result}
    return "\n".join(["warming up", *map(json.dumps, [*lines, done])]) + "\n"


def test_parse_calls_reads_the_model_calls_among_other_lines():
    out = _stream(_call(), {"kind": "tool", "name": "x"}, _call(input_tokens=11000))
    calls = compare.parse_calls(out, "gaiacpp", "m", 0, "")
    assert [c["input_tokens"] for c in calls] == [10944, 11000]


def test_parse_calls_refuses_an_error_or_no_result():
    with pytest.raises(RuntimeError, match="answered with an error"):
        out = _stream(_call(output_tokens=0), is_error=True, result="no model")
        compare.parse_calls(out, "gaiacpp", "m", 1, "")
    with pytest.raises(RuntimeError, match="printed no JSON result"):
        compare.parse_calls("crashed", "gaiacpp", "m", 3, "boom")
    with pytest.raises(RuntimeError, match="reported no model call"):
        compare.parse_calls(_stream(), "gaiacpp", "m", 0, "")


def test_a_wrong_answer_is_still_timed(capsys):
    out = _stream(_call(), is_error=True, result="says it saved a file, but no")
    assert len(compare.parse_calls(out, "gaiacpp", "m", 1, "")) == 1
    assert "says it saved a file" in capsys.readouterr().out


def test_a_warm_first_call_is_refused_not_measured():
    with pytest.raises(RuntimeError, match="not a cold one"):
        compare.cold_numbers("m", [_call(cached_tokens=9000)], [[_call()]])


@pytest.mark.parametrize(
    "first, decode",
    [
        (_call(ttft_s=None), _call()),
        (_call(ttft_s=float("nan")), _call()),
        (_call(), _call(wall_s=float("inf"))),
        (_call(), _call(ttft_s=None)),
        (_call(), _call(output_tokens=0)),
    ],
)
def test_missing_timings_are_refused(first, decode):
    with pytest.raises(RuntimeError, match="gave no .* timing"):
        compare.cold_numbers("m", [first], [[decode]])


def test_the_gate_uses_unrounded_speeds_at_the_ten_percent_boundary():
    def run(seconds):
        call = _call(output_tokens=343, ttft_s=1, wall_s=1 + seconds)
        return compare.cold_numbers("m", [_call()], [[call]] * compare.DECODES_PER_RUN)

    # 343 / 4.5 rounds to 76.2. Judging 68.6 against that would pass a 10% drop.
    assert _judge(_results([run(4.5)], [run(5.0)]))
    assert not _judge(_results([run(4.5)], [run(4.999)]))


@pytest.mark.parametrize("bad_turn", [1, 2])
def test_a_bad_turn_stops_the_run_before_the_next_reply(monkeypatch, bad_turn):
    prompts = []

    def run(_base, _binary, _model, prompt, _home):
        prompts.append(prompt)
        if len(prompts) == bad_turn:
            return [_call(ttft_s=0 if bad_turn == 1 else 8.1)]
        return [_call()]

    monkeypatch.setattr(compare, "unload", lambda *_: None)
    monkeypatch.setattr(compare, "_run", run)
    with pytest.raises(RuntimeError, match="gave no .* timing"):
        compare.measure("http://x/api/v1", "gaiacpp", "m", "home")
    assert len(prompts) == bad_turn


def test_a_missing_prompt_size_is_refused():
    with pytest.raises(RuntimeError, match="reported no prompt size"):
        compare.cold_numbers("m", [_call(input_tokens=0)], [[_call()]])


def test_a_turn_with_a_second_call_is_measured_by_its_first(monkeypatch, capsys):
    # The second call reads the prompt the first one cached.
    second = _call(input_tokens=11000, cached_tokens=10900, ttft_s=0.2, wall_s=0.4)
    runs = {
        compare.FIRST_TURN_PROMPT: [_call(), second],
        compare.DECODE_PROMPT: [_call(output_tokens=5, wall_s=3.2), _call()],
    }
    monkeypatch.setattr(compare, "unload", lambda *_: None)
    monkeypatch.setattr(compare, "_run", lambda _b, _x, _m, prompt, _h: runs[prompt])
    got = compare.measure("http://x/api/v1", "gaiacpp", "m", "home")
    assert got == {"prompt_tokens": 10944, "ttft_s": 3.1, "tps": [60.0] * 4}
    assert "took 2 model calls; measuring the first" in capsys.readouterr().out


def test_base_url_needs_a_lemonade(monkeypatch):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    with pytest.raises(SystemExit, match="LEMONADE_BASE_URL"):
        compare.base_url(None)
    assert compare.base_url("http://127.0.0.1:13305") == "http://127.0.0.1:13305/api/v1"
    assert (
        compare.base_url("http://127.0.0.1:13305/api/v1/")
        == "http://127.0.0.1:13305/api/v1"
    )


def test_main_refuses_a_missing_binary(tmp_path, capsys):
    code = compare.main(
        [
            "--new",
            str(tmp_path / "nope.exe"),
            "--old",
            str(tmp_path / "old.exe"),
            "--models",
            "m",
        ]
    )
    assert code == 2
    assert "is not a file" in capsys.readouterr().err


def test_gaiacpp_is_pointed_at_the_server_being_measured(monkeypatch, tmp_path):
    # env.ps1's marker makes gaiacpp drop LEMONADE_BASE_URL and find no server in the scratch home.
    monkeypatch.setenv("GAIA_LEMONADE_EMBEDDED", "1")
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:1/api/v1")
    monkeypatch.setenv("LEMONADE_API_KEY", "key")
    seen = {}

    def run(_argv, env, **_kwargs):
        seen.update(env)
        return compare.subprocess.CompletedProcess([], 0, _stream(_call()), "")

    monkeypatch.setattr(compare.subprocess, "run", run)
    compare._run("http://127.0.0.1:61953/api/v1", "gaiacpp", "m", "hi", str(tmp_path))
    assert "GAIA_LEMONADE_EMBEDDED" not in seen
    assert seen["LEMONADE_BASE_URL"] == "http://127.0.0.1:61953/api/v1"
    assert seen["LEMONADE_API_KEY"] == "key"
    assert seen["GAIA_HOME"].startswith(str(tmp_path))


def _main(monkeypatch, tmp_path, measure):
    """Run main() on models a and b with ``measure(leg, model)`` standing in for gaiacpp."""
    for name in ("old", "new"):
        (tmp_path / name).touch()
    monkeypatch.setattr(
        compare,
        "measure",
        lambda _base, binary, m, _home: measure(Path(binary).name, m),
    )
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary.md"))
    code = compare.main(
        ["--new", str(tmp_path / "new"), "--old", str(tmp_path / "old")]
        + ["--models", "a", "b", "--base-url", "http://x"]
        + ["--out", str(tmp_path / "out.json")]
    )
    return code, json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("no server"),
        compare.subprocess.TimeoutExpired("gaiacpp", 900),
        compare.urllib.error.URLError("refused"),
    ],
)
def test_a_broken_setup_is_not_measured_never_a_regression(
    monkeypatch, tmp_path, capsys, error
):
    def broken(_leg, _model):
        raise error

    code, out = _main(monkeypatch, tmp_path, broken)
    assert code == compare.EXIT_NOT_MEASURED
    assert out["failures"] == [] and len(out["not_measured"]) == 2
    assert "NOT MEASURED: a:" in capsys.readouterr().err
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "Not measured: a:" in summary and "No regressions" not in summary


def test_an_unusable_reply_keeps_finished_runs_without_judging_them(
    monkeypatch, tmp_path
):
    calls = []

    def measure(leg, model):
        if model == "a":
            calls.append(leg)
            if len(calls) == 4:
                raise RuntimeError("no decode timing")
            return _run(tps=40 if leg == "new" else 80)
        return _run()

    code, out = _main(monkeypatch, tmp_path, measure)
    assert calls == ["old", "new", "new", "old"]
    assert code == compare.EXIT_NOT_MEASURED
    assert out["failures"] == [] and "no decode timing" in out["not_measured"][0]
    assert set(out["results"]) == {"b"}
    assert out["partial_runs"] == {
        "a": {"old": [_run(tps=80)], "new": [_run(tps=40)] * 2}
    }
    summary = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "Not measured: a:" in summary and "| a |" not in summary


def test_a_regression_is_reported_even_when_another_model_was_not_measured(
    monkeypatch, tmp_path
):
    def measure(leg, model):
        if model == "a":
            raise RuntimeError("no server")
        return _run(16000 if leg == "new" else 12000)

    code, out = _main(monkeypatch, tmp_path, measure)
    assert code == compare.EXIT_REGRESSED
    assert out["failures"][0].startswith("b:") and out["not_measured"][0] == (
        "a: no server"
    )


def test_matching_builds_exit_zero(monkeypatch, tmp_path):
    code, _ = _main(monkeypatch, tmp_path, lambda _leg, _model: _run())
    assert code == 0


def test_the_workflow_calls_only_the_regression_code_a_regression():
    text = (
        Path(__file__).parents[2] / ".github" / "workflows" / "eval_flagship.yml"
    ).read_text(encoding="utf-8")
    checks = [
        line.strip()
        for line in text.split("util/compare_gaiacpp_release.py --new")[1].splitlines()[
            1:3
        ]
    ]
    assert checks[0].startswith(
        f'if ($LASTEXITCODE -eq {compare.EXIT_REGRESSED}) {{ throw "gaiacpp regressed'
    )
    assert checks[1].startswith('if ($LASTEXITCODE -ne 0) { throw "Not measured')


def _http_error(code):
    return compare.urllib.error.HTTPError("http://x/unload", code, "err", {}, None)


def test_unload_of_a_model_that_is_not_loaded_is_fine(monkeypatch):
    def not_loaded(*_args, **_kwargs):
        raise _http_error(404)

    monkeypatch.setattr(compare, "_request", not_loaded)
    compare.unload("http://x/api/v1", "m")


def test_any_other_unload_failure_stops_the_run(monkeypatch):
    def broken(*_args, **_kwargs):
        raise _http_error(500)

    monkeypatch.setattr(compare, "_request", broken)
    with pytest.raises(RuntimeError, match="refused to unload m: HTTP 500"):
        compare.unload("http://x/api/v1", "m")
