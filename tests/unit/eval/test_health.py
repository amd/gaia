# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia eval health`: which scenarios always pass, always fail or flip."""

import json
import shutil
import sys

import pytest

import gaia.eval.runner as runner
from gaia import cli
from gaia.eval.health import build_health, render
from gaia.eval.scorecard import build_scorecard


def _result(status, score=None, sid="one", category="rag_quality"):
    if score is None:
        score = {"PASS": 9.0, "FAIL": 3.0}.get(status)
    return {
        "scenario_id": sid,
        "category": category,
        "status": status,
        "overall_score": score,
    }


@pytest.fixture
def run(tmp_path):
    """Write one run directory holding *results* and return its path."""

    def write(name, *results, **config):
        config = {"agent_model": "local", "model": "judge", **config}
        run_dir = tmp_path / name
        run_dir.mkdir()
        card = build_scorecard(name, list(results), config)
        (run_dir / "scorecard.json").write_text(json.dumps(card), encoding="utf-8")
        return run_dir

    return write


def _flags(*args, **kwargs):
    return {
        s["scenario_id"]: s["flags"] for s in build_health(*args, **kwargs)["scenarios"]
    }


def _iterated(*statuses):
    return runner.summarize_attempts([_result(s) for s in statuses])


def test_saturated_passes_on_every_model_and_run(run):
    nightly = [run("n1", _result("PASS")), run("n2", _result("PASS"))]
    assert _flags(nightly) == {"one": ["saturated"]}

    weak_fails = run("w1", _iterated("FAIL", "FAIL"), agent_model="small")
    assert _flags(nightly, weak=weak_fails) == {"one": []}

    weak_passes = run("w2", _iterated("PASS", "PASS"), agent_model="small")
    assert _flags(nightly, weak=weak_passes) == {"one": ["saturated"]}


def test_always_fail_is_judged_on_the_strongest_model(run):
    nightly = [run("n1", _result("FAIL")), run("n2", _result("FAIL"))]
    assert _flags(nightly) == {"one": ["always-fail"]}

    strong = run("s", _iterated("PASS", "PASS"), agent_model="big")
    assert _flags(nightly, strong=strong) == {"one": []}


def test_inverted_when_the_weak_model_scores_higher(run):
    nightly = [run("n", _result("PASS", 9.5))]
    strong = run("s", _result("PASS", 7.0), agent_model="big")
    weak = run("w", _result("PASS", 8.0), agent_model="small")
    assert _flags(nightly, strong=strong, weak=weak) == {"one": ["inverted"]}
    assert _flags(nightly, weak=weak) == {"one": []}


@pytest.mark.parametrize("iterated", [True, False])
def test_flaky_within_a_run_or_across_runs(run, iterated):
    if iterated:
        runs = [run("n", _iterated("PASS", "FAIL"))]
    else:
        runs = [run("n1", _result("PASS")), run("n2", _result("FAIL"))]
    assert _flags(runs) == {"one": ["flaky"]}


@pytest.mark.parametrize(
    "commits, flag",
    [("aa", "flaky"), ("ab", "changed"), ((None, None), "flaky"), ("aba", "flaky")],
)
def test_a_flip_between_commits_is_changed_not_flaky(run, commits, flag):
    runs = [
        run(f"n{i}", {**_result(status), "commit": commit})
        for i, (status, commit) in enumerate(zip(("PASS", "FAIL", "FAIL"), commits))
    ]
    assert _flags(runs) == {"one": [flag]}
    report = render(build_health(runs))
    assert ("failed on another" in report) == (flag == "changed")


def test_models_that_disagree_are_not_flaky(run):
    nightly = [run("n", _iterated("PASS", "PASS"))]
    weak = run("w", _iterated("FAIL", "FAIL"), agent_model="small")
    assert _flags(nightly, weak=weak) == {"one": []}


def test_one_judged_attempt_is_too_few_to_flag(run):
    health = build_health([run("n", _result("PASS"), _result("FAIL", sid="two"))])
    assert all(s["flags"] == [] for s in health["scenarios"])
    assert "2 of 2 scenarios have fewer than 2 judged attempts" in render(health)


@pytest.mark.parametrize(
    "status", ["TIMEOUT", "INFRA_ERROR", "SKIPPED_NO_MODEL", "NOT_RUN"]
)
def test_a_run_without_a_measurement_is_not_a_failure(run, status):
    unmeasured = run("n1", _result(status), _result(status, sid="never"))
    judged = [run(n, _result("PASS")) for n in ("n2", "n3")]  # no "never" here
    health = build_health([unmeasured, *judged])
    flags = {s["scenario_id"]: s["flags"] for s in health["scenarios"]}
    assert flags == {"one": ["saturated"], "never": []}
    assert health["categories"]["rag_quality"]["judged_pass_rate"] == 1.0


def test_headroom_is_the_strongest_models_judged_pass_rate(run):
    nightly = [run("n", _result("FAIL"), _result("TIMEOUT", category="memory"))]
    strong = run(
        "s",
        _result("PASS"),
        _result("PASS", sid="two", category="memory"),
        _result("FAIL", sid="three", category="memory"),
        agent_model="big",
    )
    health = build_health(nightly, strong=strong)
    rates = {
        name: (c["judged_pass_rate"], c["low_headroom"])
        for name, c in health["categories"].items()
    }
    assert rates == {"rag_quality": (1.0, True), "memory": (0.5, False)}
    assert "| rag_quality | 1 | 100% | WARNING: above 95% |" in render(health)


def test_a_category_the_strongest_model_did_not_measure_has_no_pass_rate(run):
    nightly = [run("n", _result("TIMEOUT"))]
    weak = run("w", _result("PASS"), agent_model="small")
    health = build_health(nightly, weak=weak)
    assert health["categories"]["rag_quality"]["judged_pass_rate"] is None
    assert "Not measured on this model: rag_quality." in render(health)


def test_iterations_and_separate_runs_give_the_same_mean(run):
    attempts = [_result("PASS", 10.0), _result("FAIL", 5.0), _result("FAIL", 9.0)]
    separate = [run(f"n{i}", a) for i, a in enumerate(attempts)]
    folded = [run("folded", runner.summarize_attempts(attempts))]
    weak = run("w", _result("PASS", 7.9), agent_model="small")
    for runs in (separate, folded):
        [scenario] = build_health(runs, weak=weak)["scenarios"]
        assert scenario["models"]["runs"]["avg_score"] == 8.0
        assert scenario["flags"] == ["flaky"]


def test_inverted_comes_with_a_note_that_it_can_be_noise(run):
    weak = run("w", _result("PASS", 9.8), agent_model="small")
    nightly = [run("n", _result("PASS", 9.5))]
    assert "it can be noise" in render(build_health(nightly, weak=weak))
    assert "it can be noise" not in render(build_health(nightly))


def test_the_report_lists_what_needs_a_look_before_what_is_saturated(run):
    def results(flips):
        return [
            _result("PASS", 9.0, sid="a_saturated"),
            _result(flips, sid="b_flaky"),
            _result("PASS", 7.0, sid="c_saturated_inverted"),
            _result("FAIL", sid="d_always_fail"),
        ]

    nightly = [run("n1", *results("PASS")), run("n2", *results("FAIL"))]
    weak = run(
        "w",
        *(
            runner.summarize_attempts([_result("PASS", 8.0, sid=sid)] * 2)
            for sid in ("a_saturated", "c_saturated_inverted")
        ),
        agent_model="small",
    )
    report = render(build_health(nightly, weak=weak))
    counts = "4 scenarios: 1 always-fail, 1 inverted, 1 flaky, 0 changed, 2 saturated"
    assert report.splitlines()[2] == counts

    table, folded = report.split("<details>")
    rows = [line.split("`")[1] for line in table.splitlines() if line[:3] == "| `"]
    assert rows == ["d_always_fail", "c_saturated_inverted", "b_flaky"]
    assert "- rag_quality (2): `a_saturated`, `c_saturated_inverted`" in folded


@pytest.mark.parametrize("failed, low", [(5, False), (4, True)])
def test_the_headroom_warning_starts_above_95_percent(run, failed, low):
    results = [
        _result("FAIL" if i < failed else "PASS", sid=str(i)) for i in range(100)
    ]
    health = build_health([run("n", *results)])
    assert health["categories"]["rag_quality"]["low_headroom"] is low


def test_the_same_run_twice_or_copied_counts_once(run, tmp_path):
    nightly = run("n", _result("PASS"))
    copy = shutil.copytree(nightly, tmp_path / "copy")
    [scenario] = build_health([nightly, nightly, copy])["scenarios"]
    assert scenario["models"]["runs"]["attempts"] == 1


def test_parallel_lanes_that_share_a_run_id_both_count(run, tmp_path):
    for name, stamp in (("a", "2026-10-03T08:36:48"), ("b", "2026-10-03T08:36:49")):
        path = run(name, _result("PASS")) / "scorecard.json"
        card = {**json.loads(path.read_text("utf-8")), "run_id": "same"}
        path.write_text(json.dumps({**card, "timestamp": stamp}), encoding="utf-8")
    [scenario] = build_health([tmp_path / "a", tmp_path / "b"])["scenarios"]
    assert scenario["models"]["runs"]["attempts"] == 2


def test_reads_a_committed_baseline_directory(run, tmp_path):
    baseline = tmp_path / "baseline"
    baseline.mkdir()
    for category in ("memory", "rag_quality"):
        card = run(category, _result("PASS", category=category)) / "scorecard.json"
        card.rename(baseline / f"scorecard_{category}.json")
    assert set(build_health([baseline])["categories"]) == {"memory", "rag_quality"}


def test_runs_that_cannot_be_pooled_are_refused(run):
    one = run("n1", _result("PASS"))
    other_model = run("n2", _result("PASS"), agent_model="other")
    other_judge = run("n3", _result("PASS"), model="other-judge")
    with pytest.raises(runner.ScorecardMismatchError, match="different agent models"):
        build_health([one, other_model])
    with pytest.raises(runner.ScorecardMismatchError, match="different eval models"):
        build_health([one], weak=other_judge)
    no_model = run("n4", _result("PASS"), agent_model=None)
    with pytest.raises(runner.ScorecardMismatchError, match="local, unknown"):
        build_health([one, no_model])


def test_runs_that_all_lack_a_model_are_pooled(run):
    runs = [run(n, _result("PASS"), agent_model=None) for n in ("n1", "n2")]
    health = build_health(runs)
    assert health["models"]["runs"]["agent_model"] == "unknown"
    assert health["scenarios"][0]["flags"] == ["saturated"]


def test_a_run_that_measured_nothing_needs_no_model(run):
    runs = [run(n, _result("PASS")) for n in ("n1", "n2")]
    empty = run("n3", _result("INFRA_ERROR"), agent_model=None)
    health = build_health([*runs, empty])
    assert health["models"]["runs"]["agent_model"] == "local"
    assert health["scenarios"][0]["flags"] == ["saturated"]


def test_too_few_attempts_on_another_model_are_named(run):
    passes = [_result("PASS", sid=sid) for sid in ("one", "two", "bad")]
    nightly = [run(n, *passes) for n in ("n1", "n2")]
    assert "on another model" not in render(build_health(nightly))

    # One attempt on "one", none on "two"; "bad" failed, so it isn't saturated.
    weak = run("w", _result("PASS"), _result("FAIL", sid="bad"), agent_model="small")
    report = render(build_health(nightly, weak=weak))
    assert "0 saturated" in report
    assert (
        "2 scenario(s) never failed but have fewer than 2 judged attempts on "
        "another model, too few to call them saturated." in report
    )


def test_cli_prints_the_table_and_writes_health_json(
    run, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(runner, "RESULTS_DIR", tmp_path / "results")
    runs = [str(run(n, _result("FAIL"))) for n in ("n1", "n2")]
    monkeypatch.setattr(sys, "argv", ["gaia", "eval", "health", *runs])
    cli.main()
    assert (
        "| `one` | rag_quality | always-fail | 0/2 (3.0) |" in capsys.readouterr().out
    )
    saved = json.loads((tmp_path / "results" / "health.json").read_text("utf-8"))
    assert saved["scenarios"][0]["flags"] == ["always-fail"]


def test_cli_names_a_directory_without_a_scorecard(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["gaia", "eval", "health", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert f"No scenario scorecard under {tmp_path}" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["[]", "null", "{"])
def test_a_file_that_is_no_scorecard_is_named(tmp_path, text):
    (tmp_path / "scorecard.json").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="scorecard.json is not"):
        build_health([tmp_path])
