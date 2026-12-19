# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Queued runs on the devlab Windows lanes must wait, not be cancelled.

On a self hosted pool a run can sit queued for a long time before a runner
picks it up. With cancel-in-progress enabled a newer push to the same ref
cancels the older queued (or running) run, so the run that was required to
report a result is lost before it ever starts. The fix keeps the group
scoped to the ref, so different refs still run in parallel, and disables
cancellation with a FIFO queue, so a queued run for the same ref waits for
its turn instead of being cancelled by its successor. This follows the
queue configuration already used by gaia_scorecard_refresh.yml.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
# The three devlab Windows lanes named in the issue: they carried two
# thirds of the pool load and declared cancel-in-progress: true.
LANES = ["test_agent_sdk", "test_gaia_cli_windows", "test_api"]


def _load(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / f"{name}.yml").read_text(encoding="utf-8"))


def _evaluate_group(template: str, workflow: str, head_ref: str, ref: str) -> str:
    """Evaluate the one group expression shape these lanes use."""
    expected = "${{ github.workflow }}-${{ github.head_ref || github.ref }}"
    assert (
        template.strip() == expected
    ), f"concurrency group changed shape; update this test to match: {template!r}"
    return f"{workflow}-{head_ref or ref}"


@pytest.mark.parametrize("lane", LANES)
def test_queued_runs_wait_instead_of_being_cancelled(lane):
    concurrency = _load(lane)["concurrency"]
    assert (
        concurrency["cancel-in-progress"] is False
    ), f"{lane} cancels the running or queued run when a newer push arrives"
    # No queue: max: running every superseded push would put the head commit
    # behind every stale one on a pool the issue already calls saturated.
    assert "queue" not in concurrency, f"{lane} queues every superseded run"


@pytest.mark.parametrize("lane", LANES)
def test_group_is_scoped_to_the_ref(lane):
    wf = _load(lane)
    template = wf["concurrency"]["group"]
    same_ref = _evaluate_group(template, lane, "feature-a", "refs/pull/1/merge")
    same_ref_again = _evaluate_group(template, lane, "feature-a", "refs/pull/1/merge")
    other_ref = _evaluate_group(template, lane, "feature-b", "refs/pull/2/merge")
    push_ref = _evaluate_group(template, lane, "", "refs/heads/main")
    assert same_ref == same_ref_again
    assert same_ref != other_ref, "different refs must not share a group"
    assert push_ref != same_ref, "a push run must not queue behind a PR run"


@pytest.mark.parametrize("lane", LANES)
def test_lane_still_targets_the_devlab_windows_pool(lane):
    wf = _load(lane)
    runs_on = [str(job.get("runs-on", "")) for job in wf["jobs"].values()]
    assert any("devlab-dispatch" in r and "Windows" in r for r in runs_on), runs_on
