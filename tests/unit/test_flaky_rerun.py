# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/flaky_rerun.py: name failing tests from CI logs, plan re-runs, classify."""

from __future__ import annotations

import json
import re
import subprocess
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
        if path == f"repos/amd/gaia/commits/{MERGE}":
            return json.dumps({"parents": [{"sha": MAIN_TIP}, {"sha": HEAD}]})
        if path == f"repos/amd/gaia/compare/{MAIN_TIP}...main":
            return json.dumps({"status": "identical"})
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
HEAD = "a" * 40  # every _run()'s head_sha
MAIN_TIP = "d" * 40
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


def test_a_failure_on_another_python_is_not_rerun():
    # Re-runs use Python 3.12, so a break only 3.13 shows would pass as flaky.
    api = FakeApi(
        {
            UNIT_RUNS: {"workflow_runs": [_run(run_attempt=1)]},
            "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
                "jobs": [_job(1, "failure", name="Unit Tests (Linux, py3.13)")]
            },
            "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
        }
    )
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=5)
    assert plan["groups"] == []
    [rec] = plan["records"]
    assert rec["group"] == "" and "Python 3.13" in rec["reason"]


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


# --- trust: fail closed ----------------------------------------------------


class _Raising(FakeApi):
    """A FakeApi whose listed path prefixes raise ApiError."""

    def __init__(self, routes, failing=()):
        super().__init__(routes)
        self.failing = failing

    def __call__(self, path):
        if any(path.startswith(f) for f in self.failing):
            raise fr.ApiError(f"gh api {path} failed: HTTP 502")
        return super().__call__(path)


FORK_RUN = _run(
    run_attempt=1,
    head_repository={"full_name": "dev/gaia", "owner": {"login": "dev"}},
)
PULL = "repos/amd/gaia/pulls/7"


class Raw(str):
    """A permission response body sent as-is, not wrapped in JSON."""


def _trust_api(
    author="dev",
    commit_authors=("dev",),
    perms=None,
    failing=(),
    pr_head_repo="dev/gaia",
    pr_commit_shas=(HEAD,),
):
    shas = list(pr_commit_shas) + [f"{i:040x}" for i in range(len(commit_authors))]
    routes = {
        f"{PULL}/commits": [
            {"sha": sha, "author": None if a is None else {"login": a}}
            for sha, a in zip(shas, commit_authors)
        ],
        PULL: {
            "user": None if author is None else {"login": author},
            "head": {"repo": {"full_name": pr_head_repo}},
        },
    }
    for login, perm in (perms or {}).items():
        routes[f"repos/amd/gaia/collaborators/{login}/permission"] = (
            str(perm) if isinstance(perm, Raw) else {"permission": perm}
        )
    return _Raising(routes, failing)


def _trusted(api, authors=frozenset()):
    return fr.is_trusted(FORK_RUN, "amd/gaia", api, authors, pr_number=7)


def test_this_repos_own_branch_is_trusted_without_lookups():
    api = FakeApi({})
    assert fr.is_trusted(_run(), "amd/gaia", api)
    assert api.calls == []


@pytest.mark.parametrize("perm", ["write", "maintain", "admin"])
def test_fork_pr_whose_author_can_write_is_trusted(perm):
    assert _trusted(_trust_api(perms={"dev": perm}))


def test_fork_pr_by_a_listed_author_needs_no_permission_lookup():
    api = _trust_api()
    assert _trusted(api, frozenset({"dev"}))
    assert not any("collaborators" in c for c in api.calls)


@pytest.mark.parametrize(
    "api",
    [
        _trust_api(perms={"dev": "read"}),
        _trust_api(perms={"dev": "triage"}),
        _trust_api(perms={"dev": "superuser"}),
        _trust_api(perms={"dev": Raw("not json")}),
        _trust_api(perms={"dev": Raw("[]")}),
        _trust_api(failing=("repos/amd/gaia/collaborators/",)),
        _trust_api(failing=(PULL,)),
        _trust_api(failing=(f"{PULL}/commits",)),
        _trust_api(author="ghost", perms={"ghost": "write"}),
        _trust_api(author=None),
        _trust_api(commit_authors=()),
    ],
    ids=[
        "read",
        "triage",
        "unknown-role",
        "garbled-permission",
        "non-object-permission",
        "permission-lookup-errors",
        "pull-lookup-errors",
        "commit-lookup-errors",
        "ghost-author",
        "deleted-author",
        "no-commits",
    ],
)
def test_fork_pr_trust_fails_closed(api):
    assert not _trusted(api)


def test_a_commit_by_someone_without_write_access_untrusts_the_pr():
    api = _trust_api(
        commit_authors=("dev", "outsider"), perms={"dev": "write", "outsider": "read"}
    )
    assert not _trusted(api)


def test_an_unlinked_commit_author_untrusts_the_pr():
    assert not _trusted(
        _trust_api(commit_authors=("dev", None), perms={"dev": "write"})
    )


def test_a_rate_limited_lookup_is_untrusted():
    api = _Raising(
        {f"{PULL}/commits": [], PULL: {}}, failing=("repos/amd/gaia/pulls/",)
    )
    assert not _trusted(api)


def test_a_pr_without_a_number_or_a_non_pr_fork_run_is_untrusted():
    api = _trust_api(perms={"dev": "write"})
    assert not fr.is_trusted(FORK_RUN, "amd/gaia", api, pr_number=0)
    push = dict(FORK_RUN, event="push")
    assert not fr.is_trusted(push, "amd/gaia", api, pr_number=7)


def test_collect_reruns_a_trusted_fork_pr_on_its_merge_commit():
    api = _trust_api(perms={"dev": "write"})
    api.routes = {
        UNIT_RUNS: {"workflow_runs": [FORK_RUN]},
        "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
            "jobs": [_job(1, "failure")]
        },
        "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
        **api.routes,
    }
    [group] = fr.collect("amd/gaia", SINCE, api, max_groups=5)["groups"]
    assert group["sha"] == MERGE  # the merge CI tested, not the PR head


def test_collect_skips_an_untrusted_fork_pr():
    api = _trust_api(perms={"dev": "read"})
    api.routes = {
        UNIT_RUNS: {"workflow_runs": [FORK_RUN]},
        "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
            "jobs": [_job(1, "failure")]
        },
        "repos/amd/gaia/actions/jobs/1/logs": FAIL_LOG,
        **api.routes,
    }
    plan = fr.collect("amd/gaia", SINCE, api, max_groups=5)
    assert plan["groups"] == []
    assert plan["records"][0]["reason"] == "fork pull request: not re-run"


def test_tested_sha():
    push = _run(event="push", head_branch="main")
    assert fr.tested_sha(push, "") == ("a" * 40, 0)
    assert fr.tested_sha(_run(), FAIL_LOG) == (MERGE, 7)
    assert fr.tested_sha(_run(), _log("no checkout here")) == ("", 0)


# --- timeouts --------------------------------------------------------------


def test_a_hung_rerun_is_a_timeout_not_a_failure(monkeypatch):
    calls = iter([("PASSED tests/a.py::t\n", "", False), ("", "", True)])
    monkeypatch.setattr(fr, "run_captured", lambda argv, cwd: next(calls))
    group = {"id": "g", "framework": "pytest", "tests": ["tests/a.py::t"]}
    result = fr.rerun_group(group, 2)
    assert result["runs"] == [{"tests/a.py::t": "pass"}, {"tests/a.py::t": "timeout"}]


def test_only_hung_reruns_are_unverified_with_a_reason():
    rec = fr.classify(_record(), [{"t": "timeout"}] * 3)
    assert rec["class"] == "unverified" and "hung" in rec["reason"]
    assert (
        fr.classify(_record(), [{"t": "timeout"}, {"t": "fail"}])["class"]
        == "consistent"
    )
    assert fr.classify(_record(), [{"t": "timeout"}, {"t": "pass"}])["class"] == "flaky"


def test_run_captured_reports_a_hang(monkeypatch):
    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"], output=b"partial")

    monkeypatch.setattr(fr.subprocess, "run", hang)
    assert fr.run_captured(["x"], ".") == ("partial", "", True)


def test_a_hung_gh_call_is_retried_then_raises(monkeypatch):
    calls = []

    def hang(argv, **kwargs):
        calls.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(fr, "_gh_allows_escapes", lambda: True)
    monkeypatch.setattr(fr.subprocess, "run", hang)
    monkeypatch.setattr(fr.time, "sleep", lambda s: None)
    with pytest.raises(fr.ApiError, match="timed out"):
        fr.gh_api("repos/x", retries=1)
    assert calls == [fr.GH_TIMEOUT, fr.GH_TIMEOUT]


# --- the re-run jobs run untrusted-looking code: no caches, read-only ---------

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "flaky_rerun.yml"
RERUN_JOBS = ("rerun", "rerun-vitest")


def test_the_rerun_python_matches_the_workflow():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert set(re.findall(r"python-version: '([\d.]+)'", text)) == {fr.RERUN_PYTHON}


@pytest.fixture(scope="module")
def workflow():
    import yaml

    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


@pytest.mark.parametrize("job", RERUN_JOBS)
def test_rerun_jobs_are_read_only(workflow, job):
    perms = workflow["jobs"][job]["permissions"]
    assert perms and set(perms.values()) == {"read"}
    assert workflow["permissions"] == {}


@pytest.mark.parametrize("job", RERUN_JOBS)
def test_rerun_jobs_use_no_cache(workflow, job):
    steps = workflow["jobs"][job]["steps"]
    for step in steps:
        uses = step.get("uses", "")
        with_ = step.get("with") or {}
        assert not uses.startswith(("actions/cache", "astral-sh/setup-uv")), uses
        if uses.startswith("actions/setup-node"):
            assert with_.get("package-manager-cache") is False and "cache" not in with_
        if uses.startswith("actions/setup-go"):
            assert with_.get("cache") is False
        if uses.startswith("actions/setup-python"):
            assert "cache" not in with_
        if uses.startswith("actions/checkout"):
            assert with_.get("persist-credentials") is False


@pytest.mark.parametrize("job", RERUN_JOBS)
def test_tested_checkout_names_its_trust_gate(job):
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count("ref: ${{ matrix.sha }}") == len(RERUN_JOBS)
    for block in text.split("ref: ${{ matrix.sha }}")[:-1]:
        assert (
            "is_trusted"
            in block.rsplit("- uses: actions/checkout", 1)[0].rstrip().splitlines()[-1]
        )


# --- the log is written by the PR's own workflow: never trust it alone -------


def test_a_log_naming_another_prs_number_is_untrusted():
    """A fork's workflow echoes a trusted PR's merge ref; that PR isn't this run's."""
    api = _trust_api(pr_head_repo="trusted-dev/gaia", perms={"dev": "write"})
    assert not _trusted(api)


def test_a_pr_that_does_not_contain_the_runs_head_commit_is_untrusted():
    api = _trust_api(pr_commit_shas=("e" * 40,), perms={"dev": "write"})
    assert not _trusted(api)


def test_a_pr_whose_head_repo_is_missing_is_untrusted():
    api = _trust_api(pr_head_repo=None, perms={"dev": "write"})
    assert not _trusted(api)


def _merge_api(commit=None, compare=None, failing=()):
    routes = {}
    if commit is not None:
        routes[f"repos/amd/gaia/commits/{MERGE}"] = commit
    if compare is not None:
        routes[f"repos/amd/gaia/compare/{MAIN_TIP}...main"] = compare
    return _Raising(routes, failing)


def test_the_genuine_merge_commit_is_verified():
    assert fr.merge_commit_ok(_run(), "amd/gaia", FakeApi({}), MERGE)


@pytest.mark.parametrize(
    "api",
    [
        _merge_api(commit={"parents": [{"sha": MAIN_TIP}, {"sha": "e" * 40}]}),
        _merge_api(commit={"parents": [{"sha": HEAD}]}),
        _merge_api(commit={"parents": []}),
        _merge_api(
            commit={"parents": [{"sha": MAIN_TIP}, {"sha": HEAD}, {"sha": "f" * 40}]}
        ),
        _merge_api(compare={"status": "diverged"}),
        _merge_api(compare={"status": "behind"}),
        _merge_api(compare={}),
        _merge_api(failing=(f"repos/amd/gaia/commits/{MERGE}",)),
        _merge_api(failing=("repos/amd/gaia/compare/",)),
        _merge_api(commit=Raw("not json")),
        _merge_api(commit=Raw("[]")),
    ],
    ids=[
        "second-parent-is-not-the-head",
        "one-parent",
        "no-parents",
        "three-parents",
        "first-parent-off-main",
        "first-parent-ahead-of-main",
        "compare-says-nothing",
        "commit-lookup-errors",
        "compare-lookup-errors",
        "garbled-commit",
        "non-object-commit",
    ],
)
def test_a_merge_commit_that_does_not_check_out_is_rejected(api):
    assert not fr.merge_commit_ok(_run(), "amd/gaia", api, MERGE)


def _forged_collect(api_routes, log):
    api = _trust_api(perms={"dev": "write"})
    api.routes = {
        UNIT_RUNS: {"workflow_runs": [FORK_RUN]},
        "repos/amd/gaia/actions/runs/900/attempts/1/jobs": {
            "jobs": [_job(1, "failure")]
        },
        "repos/amd/gaia/actions/jobs/1/logs": log,
        **api_routes,
        **api.routes,
    }
    return fr.collect("amd/gaia", SINCE, api, max_groups=5)


def test_collect_never_reruns_a_forged_merge_sha():
    attacker = "9" * 40
    log = _log(
        f"git fetch origin +{attacker}:refs/remotes/pull/7/merge",
        "FAILED tests/unit/test_a.py::test_one - boom",
    )
    forged = {
        f"repos/amd/gaia/commits/{attacker}": {"parents": [{"sha": attacker}]},
    }
    plan = _forged_collect(forged, log)
    assert plan["groups"] == []
    assert plan["records"][0]["reason"] == "merge commit not verified: not re-run"


def test_collect_never_reruns_when_the_log_names_another_pr():
    log = _log(
        f"git fetch origin +{MERGE}:refs/remotes/pull/8/merge",
        "FAILED tests/unit/test_a.py::test_one - boom",
    )
    other = {
        "repos/amd/gaia/pulls/8/commits": [
            {"sha": "e" * 40, "author": {"login": "dev"}}
        ],
        "repos/amd/gaia/pulls/8": {
            "user": {"login": "dev"},
            "head": {"repo": {"full_name": "trusted/gaia"}},
        },
    }
    plan = _forged_collect(other, log)
    assert plan["groups"] == []
    assert plan["records"][0]["reason"] == "fork pull request: not re-run"
