# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A one-path `gaia eval agent --compare` diffs only a baseline this machine saved."""

import json
import sys

import pytest

import gaia.eval.runner as runner
from gaia import cli
from gaia.eval.scorecard import build_scorecard

REPO = runner.REPO_ROOT


def _scorecard(path, run_id, status):
    result = {
        "scenario_id": "one",
        "category": "rag_quality",
        "status": status,
        "overall_score": 9.0 if status == "PASS" else 2.0,
        "cost_estimate": {"estimated_usd": 0.0},
    }
    path.write_text(json.dumps(build_scorecard(run_id, [result], {})))


def _compare(monkeypatch, tmp_path, current):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(runner, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(
        sys, "argv", ["gaia", "eval", "agent", "--compare", str(current)]
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    return exc.value.code


def test_no_committed_baseline_is_the_default():
    assert not (REPO / "eval" / "results" / "baseline.json").exists()


def test_missing_saved_baseline_fails_and_names_the_committed_ones(
    monkeypatch, tmp_path, capsys
):
    current = tmp_path / "current.json"
    _scorecard(current, "current", "PASS")
    assert _compare(monkeypatch, tmp_path, current) == 1
    err = capsys.readouterr().err
    assert "--save-baseline" in err
    assert "tests/fixtures/eval_baselines/gaia-flagship/" in err
    assert (REPO / "tests" / "fixtures" / "eval_baselines" / "gaia-flagship").is_dir()


def test_saved_baseline_is_compared(monkeypatch, tmp_path, capsys):
    (tmp_path / "results").mkdir()
    _scorecard(tmp_path / "results" / "baseline.json", "baseline", "PASS")
    current = tmp_path / "current.json"
    _scorecard(current, "current", "FAIL")
    assert _compare(monkeypatch, tmp_path, current) == 2


@pytest.mark.parametrize("extra", [[], ["--iterations", "2"]])
def test_baseline_needs_three_iterations(monkeypatch, capsys, extra):
    def _no_run(*_args, **_kwargs):
        raise AssertionError("refused before any scenario runs")

    monkeypatch.setattr(runner.AgentEvalRunner, "run", _no_run)
    monkeypatch.setattr(
        sys, "argv", ["gaia", "eval", "agent", "--save-baseline", *extra]
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "--iterations 3" in capsys.readouterr().err


def test_baseline_from_a_fix_run_is_refused(monkeypatch, capsys):
    def _no_run(*_args, **_kwargs):
        raise AssertionError("refused before any scenario runs")

    monkeypatch.setattr(runner.AgentEvalRunner, "run", _no_run)
    monkeypatch.setattr(
        sys, "argv", ["gaia", "eval", "agent", "--fix", "--save-baseline"]
    )
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 2
    assert "can't be used with --fix" in capsys.readouterr().err


def test_baseline_from_three_iterations_is_saved(monkeypatch, tmp_path):
    monkeypatch.setattr(runner, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(runner.AgentEvalRunner, "run", lambda *_a, **_k: {"ok": 1})
    monkeypatch.setattr(
        sys,
        "argv",
        ["gaia", "eval", "agent", "--save-baseline", "--iterations", "3"],
    )
    cli.main()
    assert json.loads((tmp_path / "baseline.json").read_text()) == {"ok": 1}
