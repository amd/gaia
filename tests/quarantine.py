# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``@pytest.mark.quarantine(issue=N, since="YYYY-MM-DD")`` for a known flaky test.

A quarantined test still runs and reports everywhere. Only where
``GAIA_QUARANTINE_NONBLOCKING=1`` (the pull-request lanes of Unit Tests) does its
failure count as an expected failure instead of failing the job.

Collection fails when a quarantine names no issue, has no valid ``since`` date,
or is older than :data:`MAX_DAYS` days: fix the test, or re-file it with a
fresh date on the issue's say-so. See "Flaky tests" in docs/reference/dev.mdx.
"""

from __future__ import annotations

import os
from datetime import date

import pytest

MAX_DAYS = 14
NONBLOCKING_ENV = "GAIA_QUARANTINE_NONBLOCKING"


def quarantine_problem(kwargs: dict, today: date) -> str:
    """Return why a quarantine marker is invalid, or ``""`` when it is fine."""
    unknown = set(kwargs) - {"issue", "since"}
    if unknown:
        return f"unknown argument(s) {sorted(unknown)}; use issue=N, since='YYYY-MM-DD'"
    issue = kwargs.get("issue")
    if isinstance(issue, bool) or not isinstance(issue, int) or issue <= 0:
        return "needs issue=<GitHub issue number> tracking the flake"
    since = kwargs.get("since")
    try:
        started = date.fromisoformat(since) if isinstance(since, str) else None
    except ValueError:
        started = None
    if started is None:
        return "needs since='YYYY-MM-DD', the day it was quarantined"
    if started > today:
        return f"since={since} is in the future"
    age = (today - started).days
    if age > MAX_DAYS:
        return (
            f"quarantined {age} days ago (limit {MAX_DAYS}); fix the test or "
            f"re-date it on issue #{issue}"
        )
    return ""


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "quarantine(issue, since): known flaky test tracked by a GitHub issue; "
        f"still runs, never blocks where {NONBLOCKING_ENV}=1, expires after "
        f"{MAX_DAYS} days",
    )


def pytest_collection_modifyitems(items):
    today = date.today()
    nonblocking = os.environ.get(NONBLOCKING_ENV) == "1"
    problems = []
    for item in items:
        marker = item.get_closest_marker("quarantine")
        if marker is None:
            continue
        problem = (
            "takes keyword arguments only"
            if marker.args
            else quarantine_problem(marker.kwargs, today)
        )
        if problem:
            problems.append(f"{item.nodeid}: {problem}")
            continue
        if nonblocking:
            item.add_marker(
                pytest.mark.xfail(
                    reason=f"quarantined, issue #{marker.kwargs['issue']}",
                    strict=False,
                )
            )
    if problems:
        raise pytest.UsageError(
            "Invalid quarantine marker(s) — see 'Flaky tests' in "
            "docs/reference/dev.mdx:\n  " + "\n  ".join(problems)
        )
