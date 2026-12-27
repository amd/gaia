# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
A pull request from a fork must never run on the self-hosted lab runners.

Those machines are AMD lab hardware, shared with jobs that hold secrets. GitHub
asks for approval only on a contributor's first PR, so without a guard anyone
with one merged PR could run their own code there. Every job that a
``pull_request`` can reach and that runs on a self-hosted runner must require
the PR to come from this repository.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
GUARD = "github.event.pull_request.head.repo.full_name == github.repository"


def _triggers(workflow: dict) -> set[str]:
    # PyYAML reads the bare key `on` as the boolean True.
    on = workflow.get(True, workflow.get("on"))
    if isinstance(on, str):
        return {on}
    return set(on or ())


def _is_self_hosted(job: dict) -> bool:
    runs_on = job.get("runs-on", "")
    if isinstance(runs_on, list):
        return "self-hosted" in runs_on
    # An expression that can resolve to a self-hosted label set.
    return "self-hosted" in str(runs_on)


def _keeps_forks_out(condition) -> bool:
    cond = " ".join(str(condition or "").split())
    if GUARD in cond:
        return True
    # A job that names the events it runs on, none of them a pull request.
    return "github.event_name ==" in cond and "pull_request" not in cond


def _unguarded_jobs() -> list[str]:
    found = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        if "pull_request" not in _triggers(workflow):
            continue
        for name, job in (workflow.get("jobs") or {}).items():
            if _is_self_hosted(job) and not _keeps_forks_out(job.get("if")):
                found.append(f"{path.name}:{name}")
    return found


def test_no_self_hosted_job_runs_a_fork_pull_request():
    assert _unguarded_jobs() == [], (
        "these jobs run on a self-hosted runner and a fork PR can reach them; "
        f"add `{GUARD}` to their `if:`"
    )


def test_the_scan_finds_the_self_hosted_pull_request_jobs():
    """Guards against the scan passing because it matched nothing."""
    seen = 0
    for path in WORKFLOWS.glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        if "pull_request" in _triggers(workflow):
            jobs = (workflow.get("jobs") or {}).values()
            seen += sum(_is_self_hosted(job) for job in jobs)
    assert seen >= 10


@pytest.mark.parametrize(
    "condition,safe",
    [
        (None, False),
        ("github.event.pull_request.draft == false", False),
        (
            "github.event_name != 'pull_request' || "
            "github.event.pull_request.draft == false",
            False,
        ),
        (f"github.event_name != 'pull_request' || ({GUARD} && true)", True),
        ("github.event_name == 'schedule' || github.event_name == 'push'", True),
    ],
)
def test_what_counts_as_keeping_forks_out(condition, safe):
    assert _keeps_forks_out(condition) is safe
