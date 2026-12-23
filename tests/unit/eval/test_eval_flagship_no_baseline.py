# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A dispatched flagship eval that compared nothing must not end green (#9020)."""

import re
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[3] / ".github/workflows/eval_flagship.yml"


def _compare_step() -> str:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    for job in doc["jobs"].values():
        for step in job.get("steps", []):
            if step.get("name", "").startswith("Compare each category against"):
                return step["run"]
    raise AssertionError("the compare step is gone from eval_flagship.yml")


def _no_baseline_branches(run: str) -> list:
    """The bodies of the two "nothing to compare against" branches."""
    starts = [
        run.index("if (-not (Test-Path $env:BASELINE_DIR)) {"),
        run.index("-Filter 'scorecard_*.json').Count -eq 0) {"),
    ]
    return [run[s : run.index("exit 0", s) + len("exit 0")] for s in starts]


def test_a_dispatch_that_is_not_a_full_sweep_must_compare():
    run = _compare_step()
    rule = re.search(r"\$mustCompare = (.+)", run).group(1)
    assert "$env:GITHUB_EVENT_NAME -eq 'workflow_dispatch'" in rule
    # A full sweep captures baselines; the memory tiers fail in their own
    # threshold step instead, with how to capture one.
    assert "$env:EVAL_TIER -notin @('full', 'memory', 'memory-full')" in rule


def test_both_no_baseline_branches_fail_a_dispatch_before_passing():
    for body in _no_baseline_branches(_compare_step()):
        fail = body.index("if ($mustCompare) { Write-Host $notChecked; exit 1 }")
        assert fail < body.rindex("exit 0"), body


def test_the_error_says_what_to_do():
    run = _compare_step()
    message = re.search(r'\$notChecked = "(.+)"', run).group(1)
    assert message.startswith("::error::")
    assert "tier=full" in message
    assert "eval/ci_tiers.json" in message


def test_the_model_marker_still_uploads_when_the_lanes_fail():
    """The default-model gate needs it; a failed no-baseline lane still measured."""
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = doc["jobs"]["aggregate"]["steps"]
    marker = next(s for s in steps if s.get("name") == "Upload the model marker")
    assert "needs.agent-eval.result == 'failure'" in marker["if"]
