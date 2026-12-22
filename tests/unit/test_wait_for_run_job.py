# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Windows setup starts once the desktop Windows installer exists."""

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "installer" / "tui"))

import wait_for_run_job as w  # noqa: E402

JOB = "Build windows installer"
CALLED = f"Build Desktop Installers / {JOB}"


def _workflow(name):
    return yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    )


@pytest.mark.parametrize("name", [JOB, CALLED])
def test_a_succeeded_job_is_ok_by_its_own_or_its_called_name(name):
    jobs = [{"name": name, "status": "completed", "conclusion": "success"}]
    assert w.verdict(jobs, JOB)[0] == "ok"


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", "timed_out"])
def test_anything_but_success_fails_at_once(conclusion):
    jobs = [{"name": CALLED, "status": "completed", "conclusion": conclusion}]
    state, detail = w.verdict(jobs, JOB)
    assert state == "failed"
    assert conclusion in detail


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting"])
def test_a_job_still_running_is_waited_for(status):
    jobs = [{"name": CALLED, "status": status, "conclusion": None}]
    assert w.verdict(jobs, JOB)[0] == "wait"


def test_a_job_not_started_yet_is_waited_for():
    jobs = [{"name": "Build Desktop Installers / Build linux installer"}]
    assert w.verdict(jobs, JOB)[0] == "wait"


@pytest.mark.parametrize(
    "name",
    [
        "Build Desktop Installers / Build windows installer (arm64)",
        "Build windows installer smoke",
        "XBuild windows installer",
    ],
)
def test_a_similar_name_is_not_the_job(name):
    jobs = [{"name": name, "status": "completed", "conclusion": "success"}]
    assert w.verdict(jobs, JOB)[0] == "wait"


def test_two_matching_jobs_are_an_error_not_a_guess():
    jobs = [
        {"name": CALLED, "status": "completed", "conclusion": "success"},
        {"name": f"Twin / {JOB}", "status": "completed", "conclusion": "failure"},
    ]
    state, detail = w.verdict(jobs, JOB)
    assert state == "failed"
    assert "more than one" in detail


def test_main_stops_at_the_deadline(monkeypatch):
    monkeypatch.setattr(w, "_jobs", lambda *_: [])
    monkeypatch.setattr(w.time, "sleep", lambda _s: None)
    argv = ["--repo", "r", "--run-id", "1", "--job", JOB, "--wait-minutes", "0"]
    assert w.main(argv) == 1


def test_main_gives_up_after_three_failed_listings(monkeypatch):
    calls = []

    def broken(*_):
        calls.append(1)
        raise RuntimeError("HTTP 502")

    monkeypatch.setattr(w, "_jobs", broken)
    monkeypatch.setattr(w.time, "sleep", lambda _s: None)
    argv = ["--repo", "r", "--run-id", "1", "--job", JOB, "--wait-minutes", "60"]
    assert w.main(argv) == 1
    assert len(calls) == 3


def test_main_returns_once_the_job_succeeds(monkeypatch):
    states = iter(
        [
            [{"name": CALLED, "status": "in_progress"}],
            [{"name": CALLED, "status": "completed", "conclusion": "success"}],
        ]
    )
    monkeypatch.setattr(w, "_jobs", lambda *_: next(states))
    monkeypatch.setattr(w.time, "sleep", lambda _s: None)
    argv = ["--repo", "r", "--run-id", "1", "--job", JOB, "--wait-minutes", "60"]
    assert w.main(argv) == 0


def test_publish_starts_the_setup_on_the_windows_build_alone():
    jobs = _workflow("publish.yml")["jobs"]
    setup = jobs["windows-setup"]
    assert "build-desktop-installers" not in setup["needs"]
    assert "core-check" in setup["needs"]
    assert "needs.core-check.result == 'success'" in setup["if"]
    assert setup["with"]["agent_ui_artifact"] == "windows-installer"
    assert setup["with"]["agent_ui_after_job"] == JOB
    # The name it waits for is the desktop build's Windows leg.
    build = _workflow("build-installers.yml")["jobs"]["build"]
    assert build["name"] == "Build ${{ matrix.platform }} installer"
    assert "windows" in [
        leg["platform"] for leg in build["strategy"]["matrix"]["include"]
    ]
    # A final still waits for every desktop smoke test before it publishes.
    assert "build-desktop-installers" in jobs["approve-publish"]["needs"]
    assert "build-desktop-installers" in jobs["github-release"]["needs"]


def test_the_setup_builds_only_after_the_wait_when_one_is_asked_for():
    jobs = _workflow("windows_setup.yml")["jobs"]
    wait = jobs["agent-ui-wait"]
    assert "inputs.agent_ui_after_job != ''" in wait["if"]
    assert "wait_for_run_job.py" in wait["steps"][-1]["run"]
    build = jobs["build"]
    assert "agent-ui-wait" in build["needs"]
    assert "needs.agent-ui-wait.result == 'success'" in build["if"]
    assert (
        "inputs.agent_ui_after_job == '' && needs.agent-ui-wait.result == 'skipped'"
        in build["if"]
    )


def test_a_rerun_waits_past_an_earlier_attempts_failure():
    jobs = [
        {
            "name": CALLED,
            "status": "completed",
            "conclusion": "failure",
            "run_attempt": 1,
        }
    ]
    assert w.verdict(jobs, JOB, attempt=2)[0] == "wait"
    assert w.verdict(jobs, JOB, attempt=1)[0] == "failed"


def test_a_rerun_counts_a_success_carried_over_from_an_earlier_attempt():
    jobs = [
        {
            "name": CALLED,
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
        }
    ]
    assert w.verdict(jobs, JOB, attempt=2)[0] == "ok"


def test_the_listing_goes_through_the_shared_rate_limit_helper(monkeypatch):
    seen = []

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(
        w.subprocess, "run", lambda cmd, **_: seen.append(cmd) or Done()
    )
    w._jobs("amd/gaia", 1)
    assert str(w.GH_RETRY) in seen[0] and w.GH_RETRY.is_file()
    assert "run_attempt" in seen[0][-1]
