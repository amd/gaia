# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The quarantine marker needs an issue, expires after 14 days, and never hides a test."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from tests.quarantine import MAX_DAYS, quarantine_problem

REPO_ROOT = Path(__file__).resolve().parents[2]
TODAY = date(2026, 12, 8)


def _since(days_ago: int) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


def test_valid_quarantine_passes():
    assert quarantine_problem({"issue": 10178, "since": _since(0)}, TODAY) == ""


def test_last_allowed_day_passes():
    assert quarantine_problem({"issue": 1, "since": _since(MAX_DAYS)}, TODAY) == ""


def test_one_day_past_the_limit_fails():
    problem = quarantine_problem({"issue": 1, "since": _since(MAX_DAYS + 1)}, TODAY)
    assert "15 days ago" in problem and "#1" in problem


@pytest.mark.parametrize(
    "kwargs",
    [
        {"since": "2026-12-08"},
        {"issue": 0, "since": "2026-12-08"},
        {"issue": -5, "since": "2026-12-08"},
        {"issue": "10178", "since": "2026-12-08"},
        {"issue": True, "since": "2026-12-08"},
        {"issue": None, "since": "2026-12-08"},
    ],
)
def test_missing_or_bad_issue_fails(kwargs):
    assert "issue=" in quarantine_problem(kwargs, TODAY)


@pytest.mark.parametrize(
    "since", [None, "", "yesterday", "2026-13-01", "08/12/2026", 20261208]
)
def test_missing_or_bad_date_fails(since):
    kwargs = {"issue": 1} if since is None else {"issue": 1, "since": since}
    assert "since=" in quarantine_problem(kwargs, TODAY)


def test_future_date_fails():
    assert "future" in quarantine_problem({"issue": 1, "since": "2026-12-09"}, TODAY)


def test_unknown_argument_fails():
    problem = quarantine_problem({"issue": 1, "since": _since(0), "days": 30}, TODAY)
    assert "unknown" in problem


def _run(
    tmp_path: Path, marker: str, *, nonblocking: bool
) -> subprocess.CompletedProcess:
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = --strict-markers\n")
    (tmp_path / "test_sample.py").write_text(
        "import pytest\n\n"
        f"{marker}\n"
        "def test_flaky():\n"
        "    assert False, 'still ran'\n\n"
        "def test_other():\n"
        "    pass\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "GAIA_QUARANTINE_NONBLOCKING"}
    env["PYTHONPATH"] = str(REPO_ROOT)
    if nonblocking:
        env["GAIA_QUARANTINE_NONBLOCKING"] = "1"
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "tests.quarantine",
            "-p",
            "no:cacheprovider",
            "-rA",
            "test_sample.py",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_quarantined_failure_does_not_block_in_the_pr_lane(tmp_path):
    today = date.today().isoformat()
    done = _run(
        tmp_path,
        f"@pytest.mark.quarantine(issue=10178, since='{today}')",
        nonblocking=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "XFAIL test_sample.py::test_flaky" in done.stdout
    assert "quarantined, issue #10178" in done.stdout


def test_quarantined_failure_still_fails_outside_the_pr_lane(tmp_path):
    today = date.today().isoformat()
    done = _run(
        tmp_path,
        f"@pytest.mark.quarantine(issue=10178, since='{today}')",
        nonblocking=False,
    )
    assert done.returncode == 1, done.stdout + done.stderr
    assert "FAILED test_sample.py::test_flaky" in done.stdout
    assert "still ran" in done.stdout


def test_expired_quarantine_fails_collection(tmp_path):
    old = (date.today() - timedelta(days=MAX_DAYS + 1)).isoformat()
    done = _run(
        tmp_path,
        f"@pytest.mark.quarantine(issue=10178, since='{old}')",
        nonblocking=True,
    )
    assert done.returncode == 4, done.stdout + done.stderr
    assert "test_sample.py::test_flaky: quarantined 15 days ago" in done.stderr


def test_quarantine_without_an_issue_fails_collection(tmp_path):
    done = _run(tmp_path, "@pytest.mark.quarantine", nonblocking=True)
    assert done.returncode == 4, done.stdout + done.stderr
    assert "needs issue=" in done.stderr
