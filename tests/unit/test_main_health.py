# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The watch on main: what counts as failing, what counts as no result, and what
it must never do when it could not look."""

import importlib.util
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
STALE = timedelta(hours=4)

_spec = importlib.util.spec_from_file_location(
    "main_health", REPO / "util" / "main_health.py"
)
mh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mh)


def _run(hours_ago: float, conclusion, *, name="Unit Tests"):
    """One API run; a None conclusion is one still queued or running."""
    created = NOW - timedelta(hours=hours_ago)
    return {
        "id": int(hours_ago * 100),
        "name": name,
        "status": "completed" if conclusion else "queued",
        "conclusion": conclusion,
        "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "head_sha": f"{int(hours_ago * 100):040x}",
        "html_url": f"https://github.com/amd/gaia/actions/runs/{int(hours_ago * 100)}",
    }


def _api(by_file, jobs=("Linux",)):
    def api(path):
        if "/jobs?" in path:
            return {
                "jobs": [{"name": j, "conclusion": "failure"} for j in jobs]
                + [{"name": "Fine", "conclusion": "success"}]
            }
        assert "branch=main&event=push" in path
        return {"workflow_runs": by_file[path.split("/workflows/")[1].split("/")[0]]}

    return api


def _look(by_file, **kw):
    return mh.look(_api(by_file, **kw), "amd/gaia", list(by_file), NOW, STALE)


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_failed_newest_run_is_failing(conclusion):
    title, body = _look({"lint.yml": [_run(1, conclusion, name="Lint")]})
    assert title == "main is not green: Lint fails"
    assert "| Linux |" in body and "Fine" not in body


def test_a_cancelled_or_running_run_never_hides_the_failure_before_it():
    runs = [_run(0.1, None), _run(1, "cancelled"), _run(2, "failure")]
    assert mh.judge(runs, NOW, STALE)["failing"]["latest"] == runs[2]


def test_the_first_failure_since_the_last_green_run_is_named():
    runs = [
        _run(1, "failure"),
        _run(2, "cancelled"),
        _run(3, "failure"),
        _run(5, "success"),
        _run(6, "failure"),
    ]
    assert mh.judge(runs, NOW, STALE)["failing"]["first"] == runs[2]


def test_a_later_green_run_clears_an_old_failure():
    runs = [_run(1, "success"), _run(2, "failure")]
    assert mh.judge(runs, NOW, STALE) == {"failing": None, "waiting": None}


def test_pushes_that_keep_cancelling_each_other_are_no_result():
    # build_cpp.yml on 2026-12-24: every run cancelled by the next push.
    runs = [_run(h, "cancelled") for h in (1, 3, 5, 9)] + [_run(12, "success")]
    title, body = _look({"build_cpp.yml": runs})
    assert title == "main is not green: Unit Tests has no result"
    assert "| 4 | 2026-12-25T03:00:00Z | success," in body


def test_a_recent_push_still_running_is_not_overdue():
    runs = [_run(3.9, None), _run(30, "success")]
    assert mh.judge(runs, NOW, STALE)["waiting"] is None


def test_a_quiet_main_is_green_however_old_its_last_run():
    assert _look({"test_unit.yml": [_run(400, "success")]})[0] == ""


def test_skipped_runs_are_not_waited_for():
    runs = [_run(9, "skipped"), _run(12, "success")]
    assert mh.judge(runs, NOW, STALE)["waiting"] is None


def test_a_check_that_never_finished_at_all_says_so():
    title, body = _look({"test_unit.yml": [_run(5, None), _run(9, "cancelled")]})
    assert "has no result" in title and "none seen" in body


def test_only_the_named_checks_must_finish():
    assert _look({"docs.yml": [_run(9, "cancelled")]})[0] == ""


def test_a_workflow_that_never_ran_is_not_a_problem():
    assert _look({"test_unit.yml": []})[0] == ""


def test_the_title_stays_short_when_much_is_broken():
    title, body = _look(
        {f"w{i}.yml": [_run(1, "failure", name=f"W{i}")] for i in range(9)},
        jobs=[f"j{i}" for i in range(12)],
    )
    assert title == "main is not green: W0 fails, W1 fails and 7 more"
    assert "and 7 more |" in body and body.count("| W") == 9


def _main(tmp_path, monkeypatch, api):
    out, github = tmp_path / "report.md", tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(github))
    code = mh.main(["--out", str(out)], api=api)
    return code, out, github.read_text(encoding="utf-8") if github.exists() else ""


def test_green_and_broken_are_told_to_the_workflow(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    good = {**_run(1, "success"), "created_at": now}
    code, out, output = _main(
        tmp_path, monkeypatch, lambda path: {"workflow_runs": [good]}
    )
    assert code == 0 and output == "state=green\ntitle=\n" and out.read_text()


@pytest.mark.parametrize(
    "error",
    [RuntimeError("HTTP 502"), subprocess.TimeoutExpired("gh", 60)],
)
def test_a_look_that_failed_says_no_state_so_no_issue_is_closed(
    tmp_path, monkeypatch, capsys, error
):
    def api(path):
        raise error

    code, out, output = _main(tmp_path, monkeypatch, api)
    assert code == 1 and output == "" and not out.exists()
    assert "::error::" in capsys.readouterr().out


def test_gh_failing_raises_with_its_own_words(monkeypatch):
    failed = subprocess.CompletedProcess(
        [], 1, stdout="", stderr="HTTP 403: rate limit"
    )
    monkeypatch.setattr(mh.subprocess, "run", lambda *a, **k: failed)
    with pytest.raises(RuntimeError, match="rate limit"):
        mh.gh_api("repos/amd/gaia")


def test_it_watches_every_workflow_that_runs_on_pushes_to_main():
    files = mh.main_workflows()
    assert len(files) > 30 and set(mh.MUST_FINISH) <= set(files)
    # Tag-only workflows never run on main.
    assert "publish.yml" not in files and "main_health.yml" not in files


def _workflow(name):
    return yaml.safe_load(
        (REPO / ".github" / "workflows" / name).read_text(encoding="utf-8")
    )


@pytest.mark.parametrize("name", mh.MUST_FINISH)
def test_a_check_main_needs_is_not_cancelled_by_the_next_push(name):
    cancel = _workflow(name)["concurrency"]["cancel-in-progress"]
    assert cancel == "${{ github.event_name == 'pull_request' }}"


def test_only_the_issue_job_can_write_and_only_for_main():
    jobs = _workflow("main_health.yml")["jobs"]
    assert jobs["look"]["permissions"] == {"contents": "read", "actions": "read"}
    issue = jobs["issue"]
    assert issue["permissions"] == {"contents": "read", "issues": "write"}
    for guard in (
        "needs.look.result == 'success'",
        "github.event_name != 'pull_request'",
        "inputs.dry_run != true",
        "github.ref == 'refs/heads/main'",
    ):
        assert guard in issue["if"]
    states = {s["if"]: s["with"] for s in issue["steps"] if "if" in s}
    assert {k: v["mode"] for k, v in states.items()} == {
        "needs.look.outputs.state == 'broken'": "report",
        "needs.look.outputs.state == 'green'": "resolve",
    }
    assert len({v["key"] for v in states.values()}) == 1
