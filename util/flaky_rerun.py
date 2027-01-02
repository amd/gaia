# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Re-run yesterday's failed tests and say which ones are flaky.

The nightly ``flaky_rerun.yml`` workflow drives this in three steps:

    collect  read the last day's failed jobs of the test workflows (main and
             pull requests, every run attempt), name the failing tests from
             each job log, and write a re-run plan plus one record per failure
    rerun    on a runner like the failing job's, re-run one plan group (one
             test framework, one OS, one commit) up to N times
    report   join the records with the re-run results, classify each failure,
             and write ``flaky-report.json`` and a Markdown summary

A failure is *flaky* when the test passed on any re-run of the same commit
(ours, or a person's re-run attempt of the same job), *consistent* when every
re-run failed, *infrastructure* when the job failed on runner setup, the
network or a model server rather than a test, and *unverified* when it could
not be re-run (a self-hosted runner, a job on another Python than the re-run's,
a fork pull request, too many failures in one job to be a flake, or the night's
budget ran out).

Only commits from this repository or from a pull request opened by a member or
collaborator are re-run: the re-run executes the commit's code in a scheduled
run, which shares the default branch's Actions cache. This tool never edits,
skips or retries a test inside CI; it only reports.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from functools import cache, partial
from pathlib import Path
from typing import Callable, Iterable

SCHEMA_VERSION = 1

#: Workflow file → display name. The test framework comes from the job log.
WORKFLOWS = {
    "test_unit.yml": "Unit Tests",
    "build_cpp.yml": "C++ Build & Test",
    "build_tui.yml": "TUI Build & Test",
    "test_electron.yml": "Test Electron Framework and Apps",
}

#: Runner labels a re-run can use. Anything else (self-hosted) is not re-run.
HOSTED_RUNNERS = {
    "ubuntu-latest": "ubuntu-latest",
    "ubuntu-24.04": "ubuntu-latest",
    "ubuntu-22.04": "ubuntu-latest",
    "windows-latest": "windows-latest",
    "windows-2022": "windows-latest",
    "windows-2025": "windows-latest",
    "macos-latest": "macos-latest",
    "macos-14": "macos-latest",
    "macos-15": "macos-latest",
}

#: The Python flaky_rerun.yml sets up. A pass on it says nothing about a failure
#: in a job named for another version, such as "Unit Tests (Linux, py3.13)".
RERUN_PYTHON = "3.12"
_JOB_PYTHON = re.compile(r"\bpy(3\.\d+)\b")

#: More failing tests than this in one job is a real break, not a flake.
MAX_TESTS_PER_JOB = 25

CLASSES = ("flaky", "consistent", "infrastructure", "unverified")

#: Jobs that only gather other jobs' results; their failure names nothing new.
_AGGREGATOR = re.compile(r"\b(result|summary)\b", re.IGNORECASE)

_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ?")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

#: Signs a job failed on the runner, the network or a model server, not a test.
INFRA_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"503\s+Service Unavailable",
        r"502\s+Bad Gateway",
        r"Temporary failure (in name )?resolv",
        r"Could not resolve host",
        r"Failed to fetch https?://",
        r"E: Unable to fetch some archives",
        r"Unable to download artifact",
        r"Failed to (download|upload) artifact",
        r"The runner has received a shutdown signal",
        r"lost communication with the server",
        r"No space left on device",
        r"API rate limit exceeded",
        r"llama-server failed to start",
        r"model_load_error",
        r"Failed to load model",
        r"Lemonade Server (is )?not reachable",
        r"EAI_AGAIN",
    )
]

# --- log parsing -----------------------------------------------------------


def clean_lines(log: str) -> list[str]:
    """Strip the Actions timestamp and colour codes from every log line."""
    return [_ANSI.sub("", _TIMESTAMP.sub("", line)) for line in log.splitlines()]


_PYTEST_FAIL = re.compile(r"(?:^|\s)(?:FAILED|ERROR) (\S+?\.py::\S+?)(?: - |\s*$)")
_GO_TEST_FAIL = re.compile(r"^--- FAIL: (\S+)")
_GO_PKG_FAIL = re.compile(r"^FAIL\s+(\S+)\s+[\d.]+s")
_GO_PKG_FAIL_BUILD = re.compile(r"^FAIL\s+(\S+)\s+\[(?:build|setup) failed\]")
_GO_PKG_OK = re.compile(r"^ok\s+(\S+)\s")
_CTEST_HEADER = re.compile(r"The following tests FAILED:")
_CTEST_LINE = re.compile(r"^\s*\d+ - (\S+) \(([^)]*)\)")
_VITEST_FAIL = re.compile(
    r"^\s*FAIL\s+(\S+\.(?:test|spec)\.[cm]?[jt]sx?)(?: > (.+?))?\s*$"
)
_JEST_FILE = re.compile(r"^\s*FAIL\s+(\S+\.[cm]?[jt]sx?)\s*(?:\(.*\))?\s*$")
_JEST_TEST = re.compile(r"^\s*● (.+?)\s*$")
_JEST_NOT_A_TEST = ("Console", "Test suite failed to run")


def parse_pytest(lines: Iterable[str]) -> list[str]:
    ids = []
    for line in lines:
        match = _PYTEST_FAIL.search(line)
        if match and match.group(1) not in ids:
            ids.append(match.group(1))
    return ids


def parse_gotest(lines: Iterable[str]) -> list[str]:
    """Return ``<package>.<TopLevelTest>`` ids; a bare package when none named.

    ``go test ./...`` prints each package's output in one block, so the failed
    tests seen since the previous package result belong to the next ``FAIL``.
    """
    ids: list[str] = []
    pending: list[str] = []
    for line in lines:
        test = _GO_TEST_FAIL.match(line)
        if test:
            top = test.group(1).split("/", 1)[0]
            if top not in pending:
                pending.append(top)
            continue
        if _GO_PKG_OK.match(line):
            pending = []
            continue
        if _GO_PKG_FAIL_BUILD.match(line):
            pending = []
            continue
        pkg = _GO_PKG_FAIL.match(line)
        if pkg:
            names = [f"{pkg.group(1)}.{t}" for t in pending] or [pkg.group(1)]
            ids.extend(n for n in names if n not in ids)
            pending = []
    return ids


def parse_ctest(lines: Iterable[str]) -> list[str]:
    ids: list[str] = []
    in_block = False
    for line in lines:
        if _CTEST_HEADER.search(line):
            in_block = True
            continue
        if in_block:
            match = _CTEST_LINE.match(line)
            if match:
                if match.group(1) not in ids:
                    ids.append(match.group(1))
                continue
            if line.strip():
                in_block = False
    return ids


def parse_vitest(lines: Iterable[str]) -> list[str]:
    ids: list[str] = []
    for line in lines:
        match = _VITEST_FAIL.match(line)
        if not match:
            continue
        test_id = (
            match.group(1)
            if not match.group(2)
            else f"{match.group(1)} > {match.group(2)}"
        )
        if test_id not in ids:
            ids.append(test_id)
    return ids


def parse_jest(lines: Iterable[str]) -> list[str]:
    ids: list[str] = []
    current = None
    for line in lines:
        file_match = _JEST_FILE.match(line)
        if file_match:
            current = file_match.group(1).removeprefix("./")
            continue
        test = _JEST_TEST.match(line)
        if test and current:
            name = test.group(1).replace(" › ", " > ")
            if name.startswith(_JEST_NOT_A_TEST):
                name = ""
            test_id = f"{current} > {name}" if name else current
            if test_id not in ids:
                ids.append(test_id)
    return ids


def parse_failures(log: str, workflow: str, job: str) -> tuple[str, list[str]]:
    """Return the job's test framework and its failing test ids."""
    lines = clean_lines(log)
    if workflow == "build_cpp.yml":
        return "ctest", parse_ctest(lines)
    if workflow == "build_tui.yml":
        return "gotest", parse_gotest(lines)
    if workflow == "test_electron.yml":
        if "vitest" in job.lower():
            return "vitest", parse_vitest(lines)
        return "jest", parse_jest(lines)
    return "pytest", parse_pytest(lines)


def infra_signal(log: str) -> str:
    """Return the first infrastructure error near the failure, or ``""``."""
    # A step's own script is echoed in cyan; a pattern in it is not an error.
    raw = [line for line in log.splitlines() if "\x1b[36;1m" not in line]
    lines = clean_lines("\n".join(raw))
    tail = lines[-200:] + [line for line in lines if "##[error]" in line]
    for line in tail:
        for pattern in INFRA_PATTERNS:
            if pattern.search(line):
                return line.strip()[:200]
    return ""


# --- collect ---------------------------------------------------------------


@dataclass
class Record:
    """One failed test (or failed job, when no test is named) in one CI attempt."""

    day: str
    run_id: int
    run_attempt: int
    workflow: str
    job: str
    test_id: str
    outcome: str
    attempts: list[str] = field(default_factory=list)
    cls: str = "unverified"
    reason: str = ""
    framework: str = ""
    os: str = ""
    sha: str = ""
    event: str = ""
    branch: str = ""
    url: str = ""
    group: str = ""
    rerun_by_hand: bool = False

    def to_json(self) -> dict:
        data = asdict(self)
        data["class"] = data.pop("cls")
        return data


Fetch = Callable[[str], str]


GH_TIMEOUT = 300


class ApiError(RuntimeError):
    """A GitHub API call failed."""


_TRANSIENT = re.compile(
    r"HTTP 5\d\d|rate limit|timed? ?out|connection reset", re.IGNORECASE
)


@cache
def _gh_allows_escapes() -> bool:
    """True when this gh has ``api --allow-escape-sequences``."""
    done = subprocess.run(
        ["gh", "api", "--help"],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=True,
    )
    return "--allow-escape-sequences" in done.stdout


def gh_api(path: str, retries: int = 0) -> str:
    """GET one GitHub API path through ``gh`` (it follows the log redirect).

    ``retries`` re-tries a 5xx, rate-limit or timeout error that many times.
    """
    argv = ["gh", "api", "-H", "Accept: application/vnd.github+json", path]
    if _gh_allows_escapes():
        # Job logs carry colour codes; newer gh refuses to print them without this.
        argv.insert(2, "--allow-escape-sequences")
    for attempt in range(retries + 1):
        try:
            done = subprocess.run(
                argv,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=GH_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            error = f"timed out after {GH_TIMEOUT}s"
        else:
            if done.returncode == 0:
                return done.stdout
            error = done.stderr.strip()
        if attempt == retries or not _TRANSIENT.search(error):
            break
        time.sleep(10 * 3**attempt)
    raise ApiError(f"gh api {path} failed: {error}")


def _pages_list(fetch: Fetch, path: str) -> list[dict]:
    """Every item of a paginated endpoint that returns a bare JSON array."""
    items: list[dict] = []
    page = 1
    while True:
        batch = json.loads(fetch(f"{path}?per_page=100&page={page}"))
        items.extend(batch)
        if len(batch) < 100:
            return items
        page += 1


def _pages(fetch: Fetch, path: str, key: str) -> list[dict]:
    items: list[dict] = []
    sep = "&" if "?" in path else "?"
    page = 1
    while True:
        data = json.loads(fetch(f"{path}{sep}per_page=100&page={page}"))
        batch = data[key]
        items.extend(batch)
        if len(batch) < 100:
            return items
        page += 1


def runner_for(labels: list[str]) -> str:
    """Return the hosted runner to re-run on, or ``""`` for a self-hosted job."""
    if "self-hosted" in labels:
        return ""
    for label in labels:
        if label in HOSTED_RUNNERS:
            return HOSTED_RUNNERS[label]
    return ""


WRITE_PERMISSIONS = {"admin", "maintain", "write"}


def _can_write(
    login: str, repo: str, fetch: Fetch, trusted_authors: frozenset[str], seen: dict
) -> bool:
    """True only when ``login`` is listed or GitHub says it can write here."""
    if not login:
        return False
    if login in trusted_authors:
        return True
    if login not in seen:
        try:
            perm = json.loads(fetch(f"repos/{repo}/collaborators/{login}/permission"))
            seen[login] = perm.get("permission") in WRITE_PERMISSIONS
        except (ApiError, ValueError, AttributeError) as e:
            print(f"::warning::treating {login} as untrusted: {e}", file=sys.stderr)
            seen[login] = False
    return seen[login]


def is_trusted(
    run: dict,
    repo: str,
    fetch: Fetch,
    trusted_authors: frozenset[str] = frozenset(),
    pr_number: int = 0,
    seen: dict | None = None,
) -> bool:
    """True when the run's commit may run in a scheduled job here. Fails closed.

    This repository's own branches are trusted: pushing to one takes write
    access. A fork pull request is trusted only when PR ``pr_number`` really is
    this run's (same head repository, and the run's head commit is one of its
    commits; the number comes from a log the PR's own workflow wrote), and its
    author and the author of every one of its commits can write here or is in
    ``trusted_authors``. Any lookup that errors, a deleted (ghost) author or an
    unlinked commit author makes it untrusted.
    """
    seen = {} if seen is None else seen
    head = (run.get("head_repository") or {}).get("full_name", "")
    if head == repo:
        return True
    if run.get("event") != "pull_request" or pr_number <= 0:
        return False
    try:
        pull = json.loads(fetch(f"repos/{repo}/pulls/{pr_number}"))
        commits = _pages_list(fetch, f"repos/{repo}/pulls/{pr_number}/commits")
    except (ApiError, ValueError) as e:
        print(
            f"::warning::not re-running pull request #{pr_number}: {e}", file=sys.stderr
        )
        return False
    pull_head = ((pull.get("head") or {}).get("repo") or {}).get("full_name")
    if pull_head != head or run.get("head_sha") not in {c.get("sha") for c in commits}:
        print(
            f"::warning::pull request #{pr_number} is not run {run.get('id')}'s",
            file=sys.stderr,
        )
        return False
    logins = [(pull.get("user") or {}).get("login", "")]
    logins += [(c.get("author") or {}).get("login", "") for c in commits]
    if not commits or "ghost" in logins:
        return False
    return all(
        _can_write(login, repo, fetch, trusted_authors, seen) for login in logins
    )


def merge_commit_ok(run: dict, repo: str, fetch: Fetch, sha: str) -> bool:
    """True when ``sha`` is a merge of the run's head commit into main.

    The SHA comes from a log the pull request's own workflow wrote, so it is
    checked here: two parents, the second the run's head commit, the first a
    commit on main. Any lookup error means no.
    """
    try:
        commit = json.loads(fetch(f"repos/{repo}/commits/{sha}"))
        parents = [p.get("sha") for p in commit.get("parents") or []]
        if len(parents) != 2 or parents[1] != run.get("head_sha"):
            return False
        compare = json.loads(fetch(f"repos/{repo}/compare/{parents[0]}...main"))
    except (ApiError, ValueError, AttributeError) as e:
        print(f"::warning::could not verify merge commit {sha}: {e}", file=sys.stderr)
        return False
    return compare.get("status") in ("ahead", "identical")


_MERGE_SHA = re.compile(r"\+([0-9a-f]{40}):refs/remotes/pull/(\d+)/merge")


def tested_sha(run: dict, log: str) -> tuple[str, int]:
    """The commit CI tested and its pull request number (0 when not a PR).

    For a pull request that is the merge commit its checkout fetched; ``""``
    when the log names none.
    """
    if run.get("event") != "pull_request":
        return run["head_sha"], 0
    match = _MERGE_SHA.search(log)
    return (match.group(1), int(match.group(2))) if match else ("", 0)


def wanted(run: dict) -> bool:
    """A failed or re-run main, merge-queue or pull-request run.

    A first-attempt success has nothing to re-run, and an approval-pending
    fork run (action_required) is not a failure.
    """
    if run.get("status") != "completed" or run.get("conclusion") == "action_required":
        return False
    if run.get("conclusion") != "failure" and int(run.get("run_attempt", 1)) < 2:
        return False
    if run.get("event") in ("pull_request", "merge_group"):
        return True
    return run.get("head_branch") == "main"


def collect(
    repo: str,
    since: datetime,
    fetch: Fetch,
    max_groups: int,
    trusted_authors: frozenset[str] = frozenset(),
) -> dict:
    """Build the re-run plan and one record per failure."""
    records: list[Record] = []
    groups: dict[str, dict] = {}
    ignored = 0
    log_errors: list[str] = []
    trust_cache: dict[tuple[int, int], bool] = {}
    permissions: dict[str, bool] = {}
    for workflow in WORKFLOWS:
        runs = _pages(
            fetch,
            f"repos/{repo}/actions/workflows/{workflow}/runs?created=%3E%3D{since:%Y-%m-%dT%H:%M:%SZ}",
            "workflow_runs",
        )
        for run in runs:
            if not wanted(run):
                continue
            jobs_by_attempt = {}
            for attempt in range(1, int(run.get("run_attempt", 1)) + 1):
                jobs_by_attempt[attempt] = _pages(
                    fetch,
                    f"repos/{repo}/actions/runs/{run['id']}/attempts/{attempt}/jobs",
                    "jobs",
                )
            for attempt, jobs in jobs_by_attempt.items():
                for job in jobs:
                    if job.get("conclusion") != "failure" or _AGGREGATOR.search(
                        job["name"]
                    ):
                        continue
                    later_pass = any(
                        j.get("name") == job["name"]
                        and j.get("conclusion") == "success"
                        for a, js in jobs_by_attempt.items()
                        if a > attempt
                        for j in js
                    )
                    try:
                        log = fetch(f"repos/{repo}/actions/jobs/{job['id']}/logs")
                    except ApiError as e:
                        log_errors.append(str(e))
                        print(f"::warning::{e}", file=sys.stderr)
                        continue
                    framework, tests = parse_failures(log, workflow, job["name"])
                    sha, pr_number = tested_sha(run, log)
                    infra = infra_signal(log)
                    if not tests and not infra and not later_pass:
                        ignored += 1
                        continue
                    base = dict(
                        day=run["created_at"][:10],
                        run_id=run["id"],
                        run_attempt=attempt,
                        workflow=WORKFLOWS[workflow],
                        job=job["name"],
                        outcome="fail",
                        framework=framework,
                        os=",".join(job.get("labels", [])),
                        sha=sha or run["head_sha"],
                        event=run["event"],
                        branch=run.get("head_branch") or "",
                        url=job.get("html_url", ""),
                        rerun_by_hand=later_pass,
                    )
                    if not tests:
                        reason = infra or "no failing test named in the log"
                        records.append(Record(test_id="", reason=reason, **base))
                        continue
                    runner = runner_for(job.get("labels", []))
                    if (run["id"], pr_number) not in trust_cache:
                        trust_cache[(run["id"], pr_number)] = is_trusted(
                            run, repo, fetch, trusted_authors, pr_number, permissions
                        )
                    group_key = f"{framework}-{runner}-{sha[:12]}"
                    python = _JOB_PYTHON.search(job["name"])
                    why_not = ""
                    if not runner:
                        why_not = "self-hosted runner: not re-run"
                    elif python and python.group(1) != RERUN_PYTHON:
                        why_not = f"failed on Python {python.group(1)}, re-runs use {RERUN_PYTHON}: not re-run"
                    elif not sha:
                        why_not = "merge commit not in the log: not re-run"
                    elif run["event"] == "pull_request" and not merge_commit_ok(
                        run, repo, fetch, sha
                    ):
                        why_not = "merge commit not verified: not re-run"
                    elif not trust_cache[(run["id"], pr_number)]:
                        why_not = "fork pull request: not re-run"
                    elif len(tests) > MAX_TESTS_PER_JOB:
                        why_not = f"{len(tests)} tests failed in one job: a real break, not re-run"
                    elif group_key not in groups and len(groups) >= max_groups:
                        why_not = "the night's re-run budget was spent"
                    if not why_not:
                        group = groups.setdefault(
                            group_key,
                            {
                                "id": group_key,
                                "framework": framework,
                                "runner": runner,
                                "sha": sha,
                                "tests": [],
                            },
                        )
                        group["tests"].extend(
                            t for t in tests if t not in group["tests"]
                        )
                    for test in tests:
                        records.append(
                            Record(
                                test_id=test,
                                reason=why_not or infra,
                                group="" if why_not else group_key,
                                **base,
                            )
                        )
    return {
        "since": f"{since:%Y-%m-%dT%H:%M:%SZ}",
        "groups": list(groups.values()),
        "records": [r.to_json() for r in records],
        "ignored_jobs": ignored,
        "unreadable_logs": len(log_errors),
    }


# --- rerun -----------------------------------------------------------------


def _alternation(names: list[str]) -> str:
    return "^(" + "|".join(re.escape(n) for n in names) + ")$"


GO_MODULE = "github.com/amd/gaia/tui"


def split_go_id(test_id: str) -> tuple[str, str]:
    """``<pkg>.<Test>`` → ``(pkg, Test)``; a bare package → ``(pkg, "")``."""
    head, dot, name = test_id.rpartition(".")
    if dot and "/" in head and name.startswith(("Test", "Example", "Fuzz")):
        return head, name
    return test_id, ""


def rerun_commands(group: dict, attempt: int) -> list[tuple[list[str], str, str]]:
    """Return ``(argv, cwd, report_file)`` for one attempt of a group."""
    framework, tests = group["framework"], group["tests"]
    if framework == "pytest":
        argv = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-rA", "-q"]
        argv += ["--timeout=600"]
        return [(argv + tests, ".", "")]
    if framework == "ctest":
        argv = [
            "ctest",
            "--test-dir",
            "cpp/build",
            "-C",
            "Release",
            "--timeout",
            "900",
            "-R",
            _alternation(tests),
        ]
        return [(argv, ".", "")]
    if framework == "gotest":
        by_pkg: dict[str, list[str]] = {}
        for test in tests:
            pkg, name = split_go_id(test)
            by_pkg.setdefault(pkg, [])
            if name:
                by_pkg[pkg].append(name)
        cmds = []
        for pkg, names in by_pkg.items():
            rel = pkg
            if pkg.startswith(GO_MODULE + "/"):
                rel = "./" + pkg[len(GO_MODULE) + 1 :]
            argv = ["go", "test", rel, "-count=1", "-race", "-json", "-timeout=15m"]
            if names:
                argv += ["-run", _alternation(names)]
            cmds.append((argv, "tui", ""))
        return cmds
    files = sorted({t.split(" > ", 1)[0] for t in tests})
    out = f"js-report-{attempt}.json"
    if framework == "vitest":
        argv = [
            "npx",
            "vitest",
            "run",
            *files,
            "--reporter=json",
            f"--outputFile={out}",
        ]
        return [(argv, "src/gaia/apps/webui", out)]
    argv = ["npx", "jest", *files, "--json", f"--outputFile={out}", "--forceExit"]
    return [(argv, "tests/electron", out)]


_PYTEST_RESULT = re.compile(
    r"^(PASSED|FAILED|ERROR|XPASS|XFAIL|SKIPPED) (\S+?\.py::\S+?)(?: - |\s*$)"
)
_CTEST_RESULT = re.compile(r"Test\s+#\d+: (\S+) \.+\s*(\S.*?)\s+[\d.]+ sec")


def outcomes_pytest(output: str) -> dict[str, str]:
    result = {}
    for line in clean_lines(output):
        match = _PYTEST_RESULT.match(line)
        if match:
            status = match.group(1)
            if status == "SKIPPED":
                continue
            result[match.group(2)] = (
                "pass" if status in ("PASSED", "XPASS", "XFAIL") else "fail"
            )
    return result


def outcomes_ctest(output: str) -> dict[str, str]:
    result = {}
    for line in clean_lines(output):
        match = _CTEST_RESULT.search(line)
        if match:
            result[match.group(1)] = "pass" if match.group(2) == "Passed" else "fail"
    return result


def outcomes_gotest(output: str) -> dict[str, str]:
    result = {}
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        action = event.get("Action")
        if action not in ("pass", "fail"):
            continue
        pkg, test = event.get("Package", ""), event.get("Test")
        if test and "/" in test:
            continue
        key = f"{pkg}.{test}" if test else pkg
        result[key] = action
    return result


def outcomes_js(report: dict, cwd: Path) -> dict[str, str]:
    result = {}
    for suite in report.get("testResults", []):
        try:
            rel = Path(suite["name"]).resolve().relative_to(cwd.resolve()).as_posix()
        except ValueError:
            rel = Path(suite["name"]).name
        result[rel] = "pass" if suite.get("status") == "passed" else "fail"
        for case in suite.get("assertionResults", []):
            if case.get("status") not in ("passed", "failed"):
                continue
            name = " > ".join([*case.get("ancestorTitles", []), case.get("title", "")])
            result[f"{rel} > {name}"] = "pass" if case["status"] == "passed" else "fail"
    return result


RERUN_TIMEOUT = 1800


def _text(data: str | bytes | None) -> str:
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data or ""


def run_captured(argv: list[str], cwd: str) -> tuple[str, str, bool]:
    """Run one re-run command; return its stdout, stderr and whether it hung."""
    try:
        done = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=RERUN_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        return _text(e.stdout), _text(e.stderr), True
    return done.stdout, done.stderr, False


def rerun_group(group: dict, attempts: int) -> dict:
    """Run a group ``attempts`` times; return per-test outcomes per attempt."""
    runs: list[dict[str, str]] = []
    for attempt in range(1, attempts + 1):
        seen: dict[str, str] = {}
        timed_out = False
        for argv, cwd, report in rerun_commands(group, attempt):
            print(f"::group::attempt {attempt}: {' '.join(argv)}", flush=True)
            stdout, stderr, hung = run_captured(argv, cwd)
            print(stdout[-20000:])
            print(stderr[-5000:], file=sys.stderr)
            print("::endgroup::", flush=True)
            framework = group["framework"]
            if framework == "pytest":
                seen.update(outcomes_pytest(stdout))
            elif framework == "ctest":
                seen.update(outcomes_ctest(stdout))
            elif framework == "gotest":
                seen.update(outcomes_gotest(stdout))
            else:
                path = Path(cwd) / report
                if path.is_file():
                    seen.update(
                        outcomes_js(
                            json.loads(path.read_text(encoding="utf-8")), Path(cwd)
                        )
                    )
            if hung:
                print(f"::warning::attempt {attempt} hung past {RERUN_TIMEOUT}s")
                timed_out = True
        if timed_out:
            for test in group["tests"]:
                seen.setdefault(test, "timeout")
        runs.append({test: seen[test] for test in group["tests"] if test in seen})
    return {"group": group["id"], "runs": runs}


# --- report ----------------------------------------------------------------


def classify(record: dict, runs: list[dict[str, str]] | None) -> dict:
    """Fill ``attempts`` and ``class`` on one record from its group's re-runs."""
    record = dict(record)
    if runs is not None and record["test_id"]:
        record["attempts"] = [
            r[record["test_id"]] for r in runs if record["test_id"] in r
        ]
    tries = record["attempts"]
    infra = any(p.search(record["reason"]) for p in INFRA_PATTERNS)
    if not record["test_id"] and infra:
        record["class"] = "infrastructure"
    elif record["rerun_by_hand"] or "pass" in tries:
        record["class"] = "flaky"
        if not tries:
            record["reason"] = "passed when the job was re-run by hand"
    elif "fail" in tries:
        record["class"] = "consistent"
    elif tries:
        record["class"] = "unverified"
        record["reason"] = f"every re-run hung past {RERUN_TIMEOUT}s"
    elif infra:
        record["class"] = "infrastructure"
    else:
        record["class"] = "unverified"
        if record["group"] and not record["reason"]:
            record["reason"] = "the re-run did not report this test"
    return record


def build_report(plan: dict, results: list[dict], generated: datetime) -> dict:
    runs_by_group = {r["group"]: r["runs"] for r in results}
    records = [
        classify(rec, runs_by_group.get(rec["group"]) if rec["group"] else None)
        for rec in plan["records"]
    ]
    for rec in records:
        if rec["group"] and rec["group"] not in runs_by_group and not rec["attempts"]:
            rec["reason"] = rec["reason"] or "the re-run job did not finish"
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": f"{generated:%Y-%m-%dT%H:%M:%SZ}",
        "since": plan["since"],
        "ignored_jobs": plan["ignored_jobs"],
        "unreadable_logs": plan.get("unreadable_logs", 0),
        "records": records,
    }


def summary_markdown(report: dict) -> str:
    counts = {c: 0 for c in CLASSES}
    for rec in report["records"]:
        counts[rec["class"]] += 1
    lines = [
        f"## Flaky test re-run (failures since {report['since']})",
        "",
        " · ".join(f"**{counts[c]}** {c}" for c in CLASSES),
        "",
    ]
    if report["unreadable_logs"]:
        lines.append(
            f"**{report['unreadable_logs']} failed job log(s) could not be read**; "
            "their tests are missing from this report.\n"
        )
    if report["ignored_jobs"]:
        lines.append(
            f"{report['ignored_jobs']} failed job(s) named no test and showed no "
            "infrastructure error (build, lint or type errors); not counted.\n"
        )
    shown = [r for r in report["records"] if r["class"] != "unverified"]
    shown.sort(key=lambda r: CLASSES.index(r["class"]))
    if shown:
        lines += [
            "| Class | Test | Workflow / job | Run | Re-runs |",
            "|---|---|---|---|---|",
        ]
        for r in shown:
            test = (r["test_id"] or r["reason"]).replace("|", "\\|")
            tries = " ".join(r["attempts"]) or (
                "by hand" if r["rerun_by_hand"] else "—"
            )
            link = (
                f"[{r['run_id']}#{r['run_attempt']}]({r['url']})"
                if r["url"]
                else str(r["run_id"])
            )
            lines.append(
                f"| {r['class']} | `{test}` | {r['workflow']} / {r['job']} | {link} | {tries} |"
            )
    unverified = [r for r in report["records"] if r["class"] == "unverified"]
    if unverified:
        lines += ["", "<details><summary>Unverified (not re-run)</summary>", ""]
        lines += [f"- `{r['test_id'] or r['job']}`: {r['reason']}" for r in unverified]
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


# --- CLI -------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--repo", required=True)
    c.add_argument("--hours", type=int, default=24)
    c.add_argument("--max-groups", type=int, default=12)
    c.add_argument(
        "--api-retries",
        type=int,
        default=0,
        help="re-try a 5xx, rate-limit or timeout API error this many times",
    )
    c.add_argument(
        "--trusted-authors",
        default="",
        help="comma-separated logins whose fork pull requests may be re-run",
    )
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--github-output", type=Path)
    r = sub.add_parser("rerun")
    r.add_argument("--plan", type=Path, required=True)
    r.add_argument("--group", required=True)
    r.add_argument("--attempts", type=int, default=3)
    r.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("report")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument(
        "--results", type=Path, required=True, help="directory of rerun results"
    )
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--summary", type=Path)
    args = parser.parse_args(argv)
    # Test output carries any character; a cp1252 console must not crash on it.
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")

    if args.cmd == "collect":
        since = datetime.now(timezone.utc) - timedelta(hours=args.hours)
        fetch = partial(gh_api, retries=args.api_retries)
        trusted = frozenset(a for a in args.trusted_authors.split(",") if a)
        plan = collect(args.repo, since, fetch, args.max_groups, trusted)
        failed = plan["unreadable_logs"]
        if failed and failed == failed + plan["ignored_jobs"] + len(plan["records"]):
            raise SystemExit(f"none of the {failed} failed job logs could be read")
        args.out.write_text(json.dumps(plan, indent=2), encoding="utf-8")
        matrix = [
            {k: g[k] for k in ("id", "framework", "runner", "sha")}
            for g in plan["groups"]
        ]
        vitest = [m for m in matrix if m["framework"] == "vitest"]
        other = [m for m in matrix if m["framework"] != "vitest"]
        print(
            f"{len(plan['records'])} failure record(s), {len(matrix)} re-run group(s)"
        )
        if args.github_output:
            with args.github_output.open("a", encoding="utf-8") as fh:
                fh.write(f"matrix={json.dumps(other)}\ncount={len(other)}\n")
                fh.write(
                    f"vitest_matrix={json.dumps(vitest)}\nvitest_count={len(vitest)}\n"
                )
        return 0
    if args.cmd == "rerun":
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        group = next((g for g in plan["groups"] if g["id"] == args.group), None)
        if group is None:
            raise SystemExit(f"group {args.group} is not in {args.plan}")
        result = rerun_group(group, args.attempts)
        args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")
        return 0
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    results = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(args.results.glob("*.json"))
    ]
    report = build_report(plan, results, datetime.now(timezone.utc))
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    markdown = summary_markdown(report)
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as fh:
            fh.write(markdown)
    print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
