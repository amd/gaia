# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for util/compare_gaiacpp_release.py: the gates and the parsing, without a model."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[2] / "util" / "compare_gaiacpp_release.py"
_spec = importlib.util.spec_from_file_location("compare_gaiacpp_release", _PATH)
compare = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(compare)


def _run(prompt_tokens=10000, ttft_s=2.0, tps=50.0):
    return {"prompt_tokens": prompt_tokens, "ttft_s": ttft_s, "tps": tps}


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


def test_parse_result_reads_the_json_line_after_other_output():
    out = "warming up\n" + json.dumps({"input_tokens": 9000, "is_error": False}) + "\n"
    assert compare.parse_result(out, "gaiacpp", "m", 0, "")["input_tokens"] == 9000


def test_parse_result_refuses_an_error_or_no_result():
    with pytest.raises(RuntimeError, match="answered with an error"):
        compare.parse_result(
            json.dumps({"is_error": True, "result": "no model"}), "gaiacpp", "m", 1, ""
        )
    with pytest.raises(RuntimeError, match="printed no JSON result"):
        compare.parse_result("crashed", "gaiacpp", "m", 3, "boom")


def test_a_warm_first_turn_is_refused_not_measured():
    with pytest.raises(RuntimeError, match="not a cold one"):
        compare.cold_numbers(
            "m",
            {"input_tokens": 10000},
            {"cache_tokens": 9000, "time_to_first_token": 0.2},
            {"tokens_per_second": 50},
        )


def test_missing_timings_are_refused():
    with pytest.raises(RuntimeError, match="gave no timing"):
        compare.cold_numbers(
            "m", {"input_tokens": 10000}, {"cache_tokens": 0}, {"tokens_per_second": 50}
        )
    with pytest.raises(RuntimeError, match="reported a prompt size"):
        compare.cold_numbers("m", {}, {}, {})


def test_cold_numbers_takes_the_prompt_size_from_gaiacpp():
    got = compare.cold_numbers(
        "m",
        {"input_tokens": 10944},
        {"cache_tokens": 0, "time_to_first_token": 3.1},
        {"tokens_per_second": 61.5},
    )
    assert got == {"prompt_tokens": 10944, "ttft_s": 3.1, "tps": 61.5}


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
        return compare.subprocess.CompletedProcess([], 0, '{"input_tokens": 9}', "")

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
