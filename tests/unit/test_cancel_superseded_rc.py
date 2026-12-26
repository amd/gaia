# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A new RC cancels older RC runs of its version that have not begun to publish."""

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import cancel_superseded_rc as csr  # noqa: E402


def _run(run_id, tag, status="in_progress"):
    return {"id": run_id, "head_branch": tag, "status": status}


def _no_jobs(_run_id):
    return []


def test_an_older_rc_of_the_same_version_is_cancelled():
    runs = [_run(1, "v1.2.0-rc3"), _run(2, "v1.2.0-rc4")]
    doomed = csr.runs_to_cancel(runs, "v1.2.0-rc4", 2, _no_jobs)
    assert [r["id"] for r in doomed] == [1]


@pytest.mark.parametrize(
    "other",
    [
        "v1.2.0-rc5",  # newer than this run's tag
        "v1.2.0",  # a final is never superseded
        "v1.1.0-rc3",  # another release
        "v1.3.0-rc1",
        "main",  # not a tag run
        "",
    ],
)
def test_nothing_else_is_cancelled(other):
    runs = [_run(1, other)]
    assert csr.runs_to_cancel(runs, "v1.2.0-rc4", 2, _no_jobs) == []


def test_a_final_cancels_nothing():
    runs = [_run(1, "v1.2.0-rc9")]
    assert csr.runs_to_cancel(runs, "v1.2.0", 2, _no_jobs) == []


def test_this_run_and_finished_runs_are_left_alone():
    runs = [
        _run(2, "v1.2.0-rc3"),  # this run, even under an older name
        _run(1, "v1.2.0-rc2", status="completed"),
    ]
    assert csr.runs_to_cancel(runs, "v1.2.0-rc3", 2, _no_jobs) == []


@pytest.mark.parametrize(
    "job",
    [
        {"name": "Approve Publishing (release candidate)", "status": "in_progress"},
        {
            "name": "Publish to PyPI (release candidate)",
            "status": "completed",
            "conclusion": "success",
        },
        {"name": "GitHub Release", "status": "in_progress"},
        {"name": "Attach terminal installers", "status": "in_progress"},
    ],
)
def test_a_run_that_has_begun_to_publish_is_never_cancelled(job):
    runs = [_run(1, "v1.2.0-rc3")]
    doomed = csr.runs_to_cancel(runs, "v1.2.0-rc4", 2, lambda _: [job])
    assert doomed == []


@pytest.mark.parametrize(
    "job",
    [
        # The superseded check stopped it: nothing went out.
        {
            "name": "Approve Publishing (release candidate)",
            "status": "completed",
            "conclusion": "failure",
        },
        {
            "name": "Publish to npm (release candidate)",
            "status": "completed",
            "conclusion": "skipped",
        },
        {"name": "Approve Publishing (release candidate)", "status": "queued"},
        {"name": "Build Desktop Installers", "status": "in_progress"},
    ],
)
def test_a_run_still_building_is_cancelled(job):
    runs = [_run(1, "v1.2.0-rc3")]
    doomed = csr.runs_to_cancel(runs, "v1.2.0-rc4", 2, lambda _: [job])
    assert [r["id"] for r in doomed] == [1]


def test_publish_runs_it_for_an_rc_only_and_nothing_waits_on_it():
    jobs = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/publish.yml").read_text(encoding="utf-8")
    )["jobs"]
    job = jobs["cancel-superseded-rcs"]
    assert job["needs"] == "validate"
    assert "needs.validate.outputs.is_rc == 'true'" in job["if"]
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert "cancel_superseded_rc.py" in job["steps"][-1]["run"]
    for name, other in jobs.items():
        needs = other.get("needs", [])
        assert "cancel-superseded-rcs" not in (
            [needs] if isinstance(needs, str) else needs
        ), name
