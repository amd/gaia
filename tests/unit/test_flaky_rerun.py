# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/flaky_rerun.py: name failing tests from CI logs, plan re-runs, classify."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import flaky_rerun as fr  # noqa: E402

TS = "2026-12-07T10:11:12.1234567Z "


def _log(*lines: str) -> str:
    return "\n".join(TS + line for line in lines)


# --- log parsing -----------------------------------------------------------


def test_pytest_ids_from_xdist_and_summary_lines():
    log = _log(
        "[gw2] [ 40%] FAILED tests/unit/test_a.py::test_one ",
        "[gw0] [ 41%] PASSED tests/unit/test_a.py::test_two ",
        "FAILED tests/unit/test_a.py::test_one - AssertionError: boom",
        "ERROR tests/mcp/test_stdio_hung_server.py::TestX::test_y[case-1] - TimeoutError",
    )
    _, ids = fr.parse_failures(log, "test_unit.yml", "Unit Tests (Linux, py3.12)")
    assert ids == [
        "tests/unit/test_a.py::test_one",
        "tests/mcp/test_stdio_hung_server.py::TestX::test_y[case-1]",
    ]


def test_gotest_ids_belong_to_the_failing_package():
    log = _log(
        "=== RUN   TestOk",
        "--- PASS: TestOk (0.00s)",
        "ok  \tgithub.com/amd/gaia/tui/internal/cli\t1.2s",
        "=== RUN   TestRace",
        "    --- FAIL: TestRace/sub (0.01s)",
        "--- FAIL: TestRace (0.01s)",
        "--- FAIL: TestOther (0.02s)",
        "FAIL",
        "FAIL\tgithub.com/amd/gaia/tui/internal/ui\t3.4s",
        "panic: runtime error",
        "FAIL\tgithub.com/amd/gaia/tui/internal/daemon\t0.5s",
        "FAIL\tgithub.com/amd/gaia/tui/internal/broken [build failed]",
    )
    framework, ids = fr.parse_failures(log, "build_tui.yml", "Test (ubuntu-latest)")
    assert framework == "gotest"
    assert ids == [
        "github.com/amd/gaia/tui/internal/ui.TestRace",
        "github.com/amd/gaia/tui/internal/ui.TestOther",
        "github.com/amd/gaia/tui/internal/daemon",
    ]


def test_ctest_ids_from_the_failed_block_only():
    log = _log(
        " 12/40 Test #12: GaiaAgentTest.SystemInfoFiguresAreInRangeOnThisOs ...***Failed    0.20 sec",
        "95% tests passed, 2 tests failed out of 40",
        "The following tests FAILED:",
        "\t 12 - GaiaAgentTest.SystemInfoFiguresAreInRangeOnThisOs (Failed)",
        "\t 30 - GaiacppSidecar.DetachingTheOnlyAttachedImageDoesNotOpenHome (SEGFAULT)",
        "Errors while running CTest",
    )
    _, ids = fr.parse_failures(log, "build_cpp.yml", "C++ (macos-latest)")
    assert ids == [
        "GaiaAgentTest.SystemInfoFiguresAreInRangeOnThisOs",
        "GaiacppSidecar.DetachingTheOnlyAttachedImageDoesNotOpenHome",
    ]


def test_vitest_ids_with_and_without_a_test_name():
    log = _log(
        " FAIL  src/components/Chat.test.tsx > Chat > scrolls to the end",
        " FAIL  src/components/Chat.test.tsx > Chat > scrolls to the end",
        " FAIL  src/lib/broken.test.ts [ src/lib/broken.test.ts ]",
        " FAIL  src/lib/empty.test.ts",
    )
    framework, ids = fr.parse_failures(
        log, "test_electron.yml", "Test Agent UI Components (Vitest)"
    )
    assert framework == "vitest"
    assert ids == [
        "src/components/Chat.test.tsx > Chat > scrolls to the end",
        "src/lib/empty.test.ts",
    ]


def test_jest_ids_carry_their_file():
    log = _log(
        "PASS ./test_ok.js",
        "FAIL ./dev-servers.test.cjs (5.1 s)",
        "  ● dev servers › quit stops every server and clears the ledger",
        "  ● Console",
        "FAIL test_broken.js",
        "  ● Test suite failed to run",
    )
    framework, ids = fr.parse_failures(
        log, "test_electron.yml", "Test Electron Framework"
    )
    assert framework == "jest"
    assert ids == [
        "dev-servers.test.cjs > dev servers > quit stops every server and clears the ledger",
        "dev-servers.test.cjs",
        "test_broken.js",
    ]


def test_ansi_colour_does_not_hide_a_failure():
    log = TS + "\x1b[31mFAILED\x1b[0m tests/unit/test_a.py::test_one - boom"
    assert fr.parse_pytest(fr.clean_lines(log)) == ["tests/unit/test_a.py::test_one"]


@pytest.mark.parametrize(
    "line",
    [
        "E: Failed to fetch http://ppa.launchpadcontent.net/x  503  Service Unavailable",
        "##[error]Unable to download artifact(s): timeout",
        "##[error]The runner has received a shutdown signal.",
        "RuntimeError: llama-server failed to start",
    ],
)
def test_infrastructure_signals(line):
    assert fr.infra_signal(
        _log("setup", line, "##[error]Process completed with exit code 1.")
    )


def test_a_test_assertion_is_not_infrastructure():
    log = _log(
        "FAILED tests/unit/test_a.py::test_one - AssertionError",
        "##[error]Process completed with exit code 1.",
    )
    assert fr.infra_signal(log) == ""


# --- collect ---------------------------------------------------------------


class FakeApi:
    """Serve canned GitHub API responses keyed by path prefix."""

    def __init__(self, routes: dict[str, object]):
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, path: str) -> str:
        self.calls.append(path)
        for prefix, body in self.routes.items():
            if path.startswith(prefix):
                return body if isinstance(body, str) else json.dumps(body)
        if "/runs?" in path:
            return json.dumps({"workflow_runs": []})
        raise AssertionError(f"unexpected API call {path}")


def _run(**over):
    run = {
        "id": 900,
        "run_attempt": 2,
        "event": "pull_request",
        "status": "completed",
        "conclusion": "failure",
        "head_branch": "feat/x",
        "head_sha": "a" * 40,
        "created_at": "2026-12-07T09:00:00Z",
        "head_repository": {"full_name": "amd/gaia", "owner": {"login": "amd"}},
    }
    run.update(over)
    return run


def _job(
    job_id, conclusion, name="Unit Tests (Linux, py3.12)", labels=("ubuntu-latest",)
):
    return {
        "id": job_id,
        "name": name,
        "conclusion": conclusion,
        "labels": list(labels),
        "html_url": f"https://x/job/{job_id}",
    }


SINCE = datetime(2026, 12, 7, tzinfo=timezone.utc)
UNIT_RUNS = "repos/amd/gaia/actions/workflows/test_unit.yml/runs"
MERGE = "c" * 40
FAIL_LOG = _log(
    f"git fetch --depth=1 origin +{MERGE}:refs/remotes/pull/7/merge",
    "FAILED tests/unit/test_a.py::test_one - boom",
)


def test_collect_reads_every_attempt_and_spots_a_hand_rerun_pass():
    api = FakeApi(
        {
            UNIT_RUNS: {"workflow_runs": [_run()]},
            "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
                "jobs": [_job(1, "failure")]
            },
            "repos/amd/gaia/actions/runs/900/attempts/2/jobs": {
                "jobs": [_job(2, "success")]
            },
            "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=5)
    [rec] = plan["records"]
    assert rec["test_id"] == "tests/unit/test_a.py::test_one"
    assert rec["run_attempt"] == 1 and rec["rerun_by_hand"] is True
    [group] = plan["groups"]
    assert group["framework"] == "pytest" and group["runner"] == "ubuntu-latest"
    assert group["tests"] == ["tests/unit/test_a.py::test_one"]


def test_collect_skips_approval_runs_and_other_branches():
    api = FakeApi(
        {
            UNIT_RUNS: {
                "workflow_runs": [
                    _run(id=1, conclusion="action_required"),
                    _run(id=2, event="push", head_branch="release/x"),
                    _run(id=3, run_attempt=1, conclusion="success"),
                ]
            }
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=5)
    assert plan["records"] == [] and not any(
        "/runs/1/" in c or "/runs/2/" in c for c in api.calls
    )


def test_fork_pull_request_by_an_outsider_is_not_rerun():
    run = _run(
        run_attempt=1,
        head_repository={"full_name": "someone/gaia", "owner": {"login": "someone"}},
    )
    api = FakeApi(
        {
            UNIT_RUNS: {"workflow_runs": [run]},
            "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
                "jobs": [_job(1, "failure")]
            },
            "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
            "repos/amd/gaia/pulls?": [{"user": {"login": "someone"}}],
            "repos/amd/gaia/collaborators/someone/permission": {"permission": "read"},
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=5)
    assert plan["groups"] == []
    assert plan["records"][0]["reason"] == "fork pull request: not re-run"


def test_fork_pull_request_by_a_member_is_rerun():
    run = _run(
        run_attempt=1,
        head_repository={"full_name": "member/gaia", "owner": {"login": "member"}},
    )
    api = FakeApi(
        {
            UNIT_RUNS: {"workflow_runs": [run]},
            "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
                "jobs": [_job(1, "failure")]
            },
            "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
            "repos/amd/gaia/pulls?": [{"user": {"login": "member"}}],
            "repos/amd/gaia/collaborators/member/permission": {"permission": "write"},
        }
    )
    [group] = fr.collect("amd/gaia", SINCE, api, max_groups=5)["groups"]
    assert group["sha"] == MERGE  # the merge commit CI tested, not the PR head


def test_fork_pull_request_by_a_trusted_author_is_rerun():
    run = _run(
        run_attempt=1,
        head_repository={"full_name": "me/gaia", "owner": {"login": "me"}},
    )
    api = FakeApi(
        {
            UNIT_RUNS: {"workflow_runs": [run]},
            "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
                "jobs": [_job(1, "failure")]
            },
            "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
            "repos/amd/gaia/pulls?": [{"user": {"login": "me"}}],
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, 5, frozenset({"me"}))
    assert len(plan["groups"]) == 1


def test_pull_request_without_a_merge_commit_in_the_log_is_not_rerun():
    api = FakeApi(
        {
            UNIT_RUNS: {"workflow_runs": [_run(run_attempt=1)]},
            "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
                "jobs": [_job(1, "failure")]
            },
            "repos/amd/gaia/actions/jobs/1/logs": _log("FAILED tests/a.py::t - x"),
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=5)
    assert plan["groups"] == []
    assert "merge commit" in plan["records"][0]["reason"]


def test_push_run_reruns_its_own_commit():
    run = _run(run_attempt=1, event="push", head_branch="main")
    log = _log("FAILED tests/a.py::t - x")
    assert fr.tested_sha(run, log) == "a" * 40


def test_self_hosted_and_mass_failures_are_not_rerun():
    many = _log(
        f"git fetch origin +{MERGE}:refs/remotes/pull/7/merge",
        *[
            f"FAILED tests/unit/test_a.py::test_{i} - x"
            for i in range(fr.MAX_TESTS_PER_JOB + 1)
        ],
    )
    api = FakeApi(
        {
            UNIT_RUNS: {"workflow_runs": [_run(run_attempt=1)]},
            "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
                "jobs": [
                    _job(1, "failure", name="STX", labels=("self-hosted", "stx")),
                    _job(2, "failure"),
                ]
            },
            "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
            "repos/amd/gaia/actions/jobs/2/logs": many,
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=5)
    assert plan["groups"] == []
    reasons = {r["reason"] for r in plan["records"]}
    assert "self-hosted runner: not re-run" in reasons
    assert any("a real break" in r for r in reasons)


def test_budget_caps_groups_and_build_errors_are_ignored():
    api = FakeApi(
        {
            UNIT_RUNS: {
                "workflow_runs": [
                    _run(id=1, run_attempt=1, event="push", head_branch="main"),
                    _run(id=2, run_attempt=1),
                ]
            },
            "repos/amd/gaia/actions/runs/1/attempts/1/jobs": {
                "jobs": [_job(1, "failure")]
            },
            "repos/amd/gaia/actions/runs/2/attempts/1/jobs": {
                "jobs": [_job(2, "failure"), _job(3, "failure", name="lint")]
            },
            "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
            "repos/amd/gaia/actions/jobs/2/logs": FAIL_LOG,
            "repos/amd/gaia/actions/jobs/3/logs": _log(
                "error: black would reformat x.py"
            ),
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=1)
    assert len(plan["groups"]) == 1
    assert plan["ignored_jobs"] == 1
    assert "budget" in plan["records"][1]["reason"]


# --- rerun -----------------------------------------------------------------


def test_rerun_commands_select_only_the_failed_tests():
    go = fr.rerun_commands(
        {
            "framework": "gotest",
            "tests": [
                "github.com/amd/gaia/tui/internal/ui.TestA",
                "github.com/amd/gaia/tui/internal/ui.TestB",
                "github.com/amd/gaia/tui/internal/daemon",
            ],
        },
        1,
    )
    assert (
        go[0][0][2] == "./internal/ui"
        and go[0][0][-1] == "^(TestA|TestB)$"
        and go[0][1] == "tui"
    )
    assert "-run" not in go[1][0]
    [(ctest, _, _)] = fr.rerun_commands({"framework": "ctest", "tests": ["A.B"]}, 1)
    assert ctest[-1] == r"^(A\.B)$"
    [(vitest, cwd, out)] = fr.rerun_commands(
        {"framework": "vitest", "tests": ["src/a.test.tsx > x", "src/a.test.tsx > y"]},
        2,
    )
    assert (
        vitest.count("src/a.test.tsx") == 1
        and cwd == "src/gaia/apps/webui"
        and out == "js-report-2.json"
    )


def test_outcome_parsers():
    pytest_out = "PASSED tests/a.py::t1\nFAILED tests/a.py::t2 - boom\nSKIPPED [1] tests/a.py:3: why\n"
    assert fr.outcomes_pytest(pytest_out) == {
        "tests/a.py::t1": "pass",
        "tests/a.py::t2": "fail",
    }
    ctest_out = (
        "1/2 Test #3: A.B ..............   Passed    0.01 sec\n"
        "2/2 Test #4: C.D ..............***Exception: SegFault  0.10 sec\n"
    )
    assert fr.outcomes_ctest(ctest_out) == {"A.B": "pass", "C.D": "fail"}
    go_out = "\n".join(
        json.dumps(e)
        for e in [
            {"Action": "fail", "Package": "p", "Test": "TestA/sub"},
            {"Action": "pass", "Package": "p", "Test": "TestA"},
            {"Action": "fail", "Package": "p"},
        ]
    )
    assert fr.outcomes_gotest(go_out) == {"p.TestA": "pass", "p": "fail"}
    report = {
        "testResults": [
            {
                "name": str(REPO_ROOT / "x" / "a.test.tsx"),
                "status": "failed",
                "assertionResults": [
                    {
                        "ancestorTitles": ["Chat"],
                        "title": "scrolls",
                        "status": "passed",
                    },
                    {"ancestorTitles": [], "title": "skipped", "status": "pending"},
                ],
            }
        ]
    }
    assert fr.outcomes_js(report, REPO_ROOT) == {
        "x/a.test.tsx": "fail",
        "x/a.test.tsx > Chat > scrolls": "pass",
    }


# --- report ----------------------------------------------------------------


def _record(**over):
    rec = fr.Record(
        day="2026-12-07",
        run_id=1,
        run_attempt=1,
        workflow="Unit Tests",
        job="j",
        test_id="t",
        outcome="fail",
        group="g",
    ).to_json()
    rec.update(over)
    return rec


@pytest.mark.parametrize(
    "over, runs, expected",
    [
        ({}, [{"t": "fail"}, {"t": "pass"}, {"t": "pass"}], "flaky"),
        ({}, [{"t": "fail"}, {"t": "fail"}, {"t": "fail"}], "consistent"),
        ({"rerun_by_hand": True, "group": ""}, None, "flaky"),
        (
            {"test_id": "", "group": "", "reason": "E: 503  Service Unavailable"},
            None,
            "infrastructure",
        ),
        (
            {
                "test_id": "",
                "group": "",
                "rerun_by_hand": True,
                "reason": "E: 503  Service Unavailable",
            },
            None,
            "infrastructure",
        ),
        ({"group": "", "reason": "self-hosted runner: not re-run"}, None, "unverified"),
        (
            {"group": "", "reason": "llama-server failed to start"},
            None,
            "infrastructure",
        ),
        ({}, [{}, {}, {}], "unverified"),
    ],
)
def test_classify(over, runs, expected):
    assert fr.classify(_record(**over), runs)["class"] == expected


def test_report_schema_and_summary(tmp_path):
    plan = {
        "since": "2026-12-07T00:00:00Z",
        "ignored_jobs": 2,
        "groups": [],
        "records": [
            _record(),
            _record(test_id="u", group="", reason="fork pull request: not re-run"),
        ],
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    results = tmp_path / "results"
    results.mkdir()
    (results / "g.json").write_text(
        json.dumps(
            {"group": "g", "runs": [{"t": "fail"}, {"t": "pass"}, {"t": "fail"}]}
        )
    )
    summary = tmp_path / "summary.md"
    assert (
        fr.main(
            [
                "report",
                "--plan",
                str(tmp_path / "plan.json"),
                "--results",
                str(results),
                "--out",
                str(tmp_path / "r.json"),
                "--summary",
                str(summary),
            ]
        )
        == 0
    )
    report = json.loads((tmp_path / "r.json").read_text())
    assert report["schema_version"] == 1
    keys = {
        "day",
        "run_id",
        "workflow",
        "job",
        "test_id",
        "outcome",
        "attempts",
        "class",
    }
    assert all(keys <= set(r) for r in report["records"])
    assert report["records"][0]["attempts"] == ["fail", "pass", "fail"]
    text = summary.read_text()
    assert (
        "**1** flaky" in text
        and "| flaky | `t` |" in text
        and "fork pull request" in text
    )


def test_an_echoed_script_is_not_an_infrastructure_error():
    script = (
        TS + "\x1b[36;1m$load = [regex]::Match($log, 'Failed to load model')\x1b[0m"
    )
    assert fr.infra_signal(script + "\n" + _log("##[error]Process completed")) == ""


class _Unreadable(FakeApi):
    def __call__(self, path):
        if path.endswith("/logs"):
            raise fr.ApiError(f"gh api {path} failed: HTTP 403")
        return super().__call__(path)


def test_aggregator_jobs_are_skipped_and_unreadable_logs_are_counted():
    api = _Unreadable(
        {
            UNIT_RUNS: {"workflow_runs": [_run(run_attempt=1)]},
            "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
                "jobs": [
                    _job(1, "failure"),
                    _job(2, "failure", name="Unit Tests Result"),
                ]
            },
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=5)
    assert plan["unreadable_logs"] == 1 and plan["records"] == []
    assert not any("/jobs/2/logs" in c for c in api.calls)


def test_a_hung_rerun_counts_as_a_failed_attempt(monkeypatch):
    calls = iter([("PASSED tests/a.py::t\n", "", False), ("", "", True)])
    monkeypatch.setattr(fr, "run_captured", lambda argv, cwd: next(calls))
    result = fr.rerun_group(
        {"id": "g", "framework": "pytest", "tests": ["tests/a.py::t"]}, 2
    )
    assert result["runs"] == [{"tests/a.py::t": "pass"}, {"tests/a.py::t": "fail"}]
