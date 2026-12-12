# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A dispatched flagship run on another harness is published, not failed as a regression (#9377).

PR #9400 fixed dispatched runs recording ``unknown`` (the harness lookup now
sends the UI token). What remained: when a dispatched run genuinely records a
different harness than its baseline, the compare step refused with exit 3,
the workflow reported it as a model mismatch and failed the job, even though
the refusal is about comparability, not quality. The scorecards still must
never be diffed across harnesses.
"""

import json
from pathlib import Path

import pytest
import yaml

from gaia.eval.runner import (
    HarnessMismatchError,
    ScorecardMismatchError,
    compare_scorecards,
    harness_only_mismatch,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "eval_flagship.yml"
GEMMA = "Gemma-4-E4B-it-GGUF"
QWEN = "Qwen4-35B-A3B-GGUF"
JUDGE = "claude-sonnet-4-6"


def _card(path, harness=None, agent_model=GEMMA, judge=JUDGE):
    config = {"model": judge, "agent_model": agent_model}
    if harness is not None:
        config["harness"] = harness
    path.write_text(json.dumps({"config": config, "scenarios": []}))
    return path


def _baseline(tmp_path, harness="gaiapy"):
    base = tmp_path / "baseline"
    base.mkdir()
    (base / "meta.json").write_text(
        json.dumps({"model": GEMMA, "eval_model": JUDGE, "harness": harness})
    )
    return _card(base / "scorecard_tool_selection.json")


# --- the classification the workflow acts on ---------------------------------


def test_a_harness_only_difference_is_named_with_both_labels(tmp_path):
    baseline = _baseline(tmp_path)
    current = _card(tmp_path / "current.json", harness="gaiacpp")

    assert harness_only_mismatch(baseline, current) == ("gaiapy", "gaiacpp")


def test_an_unread_harness_is_a_harness_only_difference(tmp_path):
    baseline = _baseline(tmp_path)
    current = _card(tmp_path / "current.json", harness="unknown")

    assert harness_only_mismatch(baseline, current) == ("gaiapy", "unknown")


def test_compare_still_refuses_and_names_an_unread_harness_as_unread(tmp_path):
    baseline = _baseline(tmp_path)
    current = _card(tmp_path / "current.json", harness="unknown")

    with pytest.raises(HarnessMismatchError, match="could not be read") as err:
        compare_scorecards(baseline, current)
    assert err.value.baseline_harness == "gaiapy"
    assert err.value.current_harness == "unknown"
    # Still a ScorecardMismatchError, so the CLI keeps exiting 3 for it.
    assert isinstance(err.value, ScorecardMismatchError)


def test_a_matching_harness_is_not_a_mismatch(tmp_path):
    baseline = _baseline(tmp_path)
    current = _card(tmp_path / "current.json", harness="gaiapy")

    assert harness_only_mismatch(baseline, current) is None


def test_a_gaiacpp_baseline_matches_a_gaiacpp_run(tmp_path):
    baseline = _baseline(tmp_path, harness="gaiacpp")
    current = _card(tmp_path / "current.json", harness="gaiacpp")

    assert harness_only_mismatch(baseline, current) is None


def test_a_run_from_before_harnesses_were_recorded_counts_as_gaiapy(tmp_path):
    baseline = _baseline(tmp_path)
    current = _card(tmp_path / "current.json")

    assert harness_only_mismatch(baseline, current) is None


def test_a_loose_baseline_scorecard_names_its_own_harness(tmp_path):
    baseline = _card(tmp_path / "base.json", harness="gaiacpp")
    current = _card(tmp_path / "current.json", harness="gaiapy")

    assert harness_only_mismatch(baseline, current) == ("gaiacpp", "gaiapy")


def test_a_harness_difference_beside_a_model_change_is_not_harness_only(tmp_path):
    baseline = _baseline(tmp_path)
    current = _card(tmp_path / "current.json", harness="gaiacpp", agent_model=QWEN)

    assert harness_only_mismatch(baseline, current) is None


def test_a_harness_difference_beside_a_judge_change_is_not_harness_only(tmp_path):
    baseline = _baseline(tmp_path)
    current = _card(tmp_path / "current.json", harness="gaiacpp", judge="other")

    assert harness_only_mismatch(baseline, current) is None


def test_a_model_difference_alone_is_not_harness_only(tmp_path):
    baseline = _baseline(tmp_path)
    current = _card(tmp_path / "current.json", agent_model=QWEN)

    assert harness_only_mismatch(baseline, current) is None


def test_a_corrupt_baseline_meta_is_not_harness_only(tmp_path):
    baseline = _baseline(tmp_path)
    (baseline.parent / "meta.json").write_text("{not json")
    current = _card(tmp_path / "current.json", harness="gaiacpp")

    assert harness_only_mismatch(baseline, current) is None


# --- the dispatch path records the harness it was dispatched with ------------


def _workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _compare_step() -> str:
    for job in _workflow()["jobs"].values():
        for step in job.get("steps", []):
            if step.get("name", "").startswith("Compare each category against"):
                return step["run"]
    raise AssertionError("the compare step is gone from eval_flagship.yml")


def test_the_dispatch_harness_input_defaults_to_gaiapy():
    doc = _workflow()
    on = doc.get("on") or doc.get(True)
    harness = on["workflow_dispatch"]["inputs"]["harness"]
    assert harness["default"] == "gaiapy"
    assert harness["options"] == ["gaiapy", "gaiacpp"]


def test_the_dispatch_harness_reaches_the_scorecards_harness_pin():
    doc = _workflow()
    lanes_step = next(
        s for s in doc["jobs"]["lanes"]["steps"] if s.get("id") == "build"
    )
    assert lanes_step["env"]["EVAL_HARNESS"] == (
        "${{ github.event_name == 'workflow_dispatch' && inputs.harness || 'gaiapy' }}"
    )
    assert doc["jobs"]["agent-eval"]["env"]["EVAL_HARNESS"] == (
        "${{ needs.lanes.outputs.harness }}"
    )
    runs = "\n".join(
        step.get("run", "")
        for job in doc["jobs"].values()
        for step in job.get("steps", [])
    )
    assert "pin-harness --home $catHome --harness $env:EVAL_HARNESS" in runs


# --- what the compare step does with a harness-only refusal ------------------


def test_a_dispatched_report_run_reports_a_harness_mismatch_without_failing():
    run = _compare_step()
    assert "harness_only_mismatch" in run
    assert "$harnessMismatch += $category" in run
    # Report mode on a dispatch publishes the run's own scorecard instead of
    # failing; every other event, and enforce=true, stays a hard failure.
    assert "$env:GITHUB_EVENT_NAME -eq 'workflow_dispatch'" in run
    assert "$env:ENFORCE -ne 'true'" in run
    assert "not a baseline regression" in run
    assert "eval-$env:EVAL_LANE" in run


def test_the_hard_failure_paths_still_fail_compare():
    run = _compare_step()
    # The non-harness exit-3 path and the enforced or non-dispatched harness
    # path both keep $failedCompare, which exits 1 below regardless of mode.
    assert run.count("$failedCompare = $true") >= 2


def test_the_mismatch_is_named_in_the_job_summary():
    run = _compare_step()
    assert "HARNESS MISMATCH - not compared, not a regression" in run
    assert "GITHUB_STEP_SUMMARY" in run


def test_the_scorecard_upload_still_runs_always():
    doc = _workflow()
    upload = next(
        s
        for s in doc["jobs"]["agent-eval"]["steps"]
        if s.get("name", "").startswith("Upload this lane's scorecards")
    )
    assert upload["if"] == "always()"
