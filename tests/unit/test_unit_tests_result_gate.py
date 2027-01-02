# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""When "Unit Tests Result" judges a run, and when it stays out of the way.

A pull_request run replaced by a newer one (a push, or any label, which re-runs
the workflow on the same commit) used to judge its own cancelled lanes and post a
red result beside the replacement's real one. It now skips; every other event,
and a lane that times out inside a live run, is still judged.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/test_unit.yml"

# Only the names this condition uses; anything else fails the translation loudly.
_TERMS = (
    ("contains(github.event.pull_request.labels.*.name, 'ready_for_ci')", "ready"),
    ("github.event.pull_request.draft", "draft"),
    ("github.event_name", "event"),
    ("github.repository", "repo"),
    ("!cancelled()", "(not cancelled)"),
    ("always()", "True"),
    ("&&", " and "),
    ("||", " or "),
    ("false", "False"),
)


def _gate() -> str:
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return jobs["unit-tests-result"]["if"]


def _runs(
    event: str,
    cancelled: bool,
    draft: bool = False,
    ready: bool = False,
    repo: str = "amd/gaia",
) -> bool:
    expr = " ".join(_gate().split())
    for term, py in _TERMS:
        expr = expr.replace(term, py)
    leftover = re.sub(
        r"'[^']*'|\b(event|repo|draft|ready|cancelled|not|and|or|True|False)\b|[()=! ]",
        "",
        expr,
    )
    assert not leftover, f"untranslated expression terms: {leftover!r} in {expr!r}"
    scope = {"event": event, "repo": repo, "draft": draft, "ready": ready}
    # eval is safe: the input is this repo's own workflow, vetted for stray terms above.
    return bool(eval(expr, {"__builtins__": {}}, {**scope, "cancelled": cancelled}))


def test_a_superseded_pull_request_run_posts_no_result():
    assert _runs("pull_request", cancelled=True) is False


def test_a_live_pull_request_run_is_judged():
    # A lane that hits timeout-minutes is cancelled, but the run is not.
    assert _runs("pull_request", cancelled=False) is True


@pytest.mark.parametrize(
    "event", ["push", "merge_group", "workflow_dispatch", "schedule"]
)
def test_every_other_event_is_judged_even_when_cancelled(event: str):
    assert _runs(event, cancelled=True) is True
    assert _runs(event, cancelled=False) is True


def test_draft_gating_is_unchanged():
    assert _runs("pull_request", cancelled=False, draft=True) is False
    assert _runs("pull_request", cancelled=False, draft=True, ready=True) is True


def test_a_fork_nightly_stays_off():
    assert _runs("schedule", cancelled=False, repo="someone/gaia") is False


def test_a_cancelled_lane_still_fails_the_check():
    run = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][
        "unit-tests-result"
    ]["steps"][0]["run"]
    # Only success, or a skip that was meant to happen, passes; cancelled is neither.
    assert (
        '[ "$result" = success ] || { [ "$result" = skipped ] && [ "$must_run" = false ]; }'
        in run
    )


def test_every_lane_the_check_waits_for_is_judged():
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"][
        "unit-tests-result"
    ]
    judged = re.search(r"for job in (.+); do", job["steps"][0]["run"]).group(1).split()
    assert ["select", *judged] == job["needs"]
    assert "unit-tests-py313" in judged


def test_the_py313_lane_may_skip_only_when_the_full_suite_was_not_picked():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    step = jobs["unit-tests-result"]["steps"][0]
    full = "needs.select.outputs.platform_full == 'true'"
    assert "unit-tests-py313) must_run=$PLATFORM_FULL ;;" in step["run"]
    assert step["env"]["PLATFORM_FULL"] == "${{ " + full + " }}"
    assert jobs["unit-tests-py313"]["if"].strip().endswith(full)
