# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Agent UI installs must match the npm version Dependabot uses.

Dependabot writes `src/gaia/apps/webui/package-lock.json` with npm 11.
Workflows run Node >=26.15.1 <27 (bundled npm 11). Non-publish jobs keep
`npx -y npm@11` (`build-installers.yml` pins `npm@11.21.3`), and the two
publish jobs keep bare `npm ci --omit=dev --ignore-scripts`. The hardware setup
job uses bare `npm ci` too: on Windows, npm 11.21.3's `npx npm@11` can't start the
npm bundled with Node. GitHub's Windows runners set a separate npm prefix, so there
npx installs its own copy and works.
The headless installer journeys install the same lockfile from shell and
PowerShell scripts, so they are pinned here too.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

RELEASE_GATED_NPM = (
    "${{ !(github.ref_type == 'tag' || github.event_name == 'workflow_dispatch')"
    " && 'npm' || '' }}"
)

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"
JOURNEY_DIR = REPO_ROOT / "installer" / "headless"
TARGET = "src/gaia/apps/webui"
CACHE_PATH = f"{TARGET}/package-lock.json"
NPM_CI = re.compile(r"(?:^|\s)(?:npx\s+-y\s+)?npm(?:@[^\s]+)?\s+ci(?:\s|$)")

# workflow, job, node version, expected npm install command, npm cache path
CASES = [
    (
        ".github/workflows/build-installers.yml",
        "build",
        ">=26.15.1 <27",
        "npx -y npm@11.21.3 ci",
        CACHE_PATH,
    ),
    (
        ".github/workflows/build_core.yml",
        "freeze",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        CACHE_PATH,
    ),
    # Re-runs a failed Vitest test on its own commit; no cache, like a release build.
    (
        ".github/workflows/flaky_rerun.yml",
        "rerun-vitest",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        None,
    ),
    (
        ".github/workflows/publish.yml",
        "build-npm",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        None,
    ),
    (
        ".github/workflows/publish.yml",
        "publish-npm",
        ">=26.15.1 <27",
        "npm ci --omit=dev --ignore-scripts",
        None,
    ),
    (
        ".github/workflows/publish.yml",
        "publish-npm-rc",
        ">=26.15.1 <27",
        "npm ci --omit=dev --ignore-scripts",
        None,
    ),
    # The phone app type-checks against the Agent UI's source; it installs its own lockfile too.
    (
        ".github/workflows/test_mobile.yml",
        "test-phone-app",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        None,
    ),
    (
        ".github/workflows/pypi.yml",
        "build",
        ">=26.15.1 <27",
        "npx -y npm@11 ci --ignore-scripts",
        None,
    ),
    (
        ".github/workflows/release_train_dryrun.yml",
        "core-dist",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        None,
    ),
    # The generated-files check needs the webui dev dependency behind gen-api-types,
    # and the phone app's packages for its license notices.
    (
        ".github/workflows/generated_files.yml",
        "check",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        f"{CACHE_PATH}\nsrc/gaia/apps/mobile/package-lock.json\n",
    ),
    (
        ".github/workflows/test_electron.yml",
        "test-webui-vitest",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        CACHE_PATH,
    ),
    (
        ".github/workflows/test_electron.yml",
        "test-sigterm-quit",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        CACHE_PATH,
    ),
    (
        ".github/workflows/test_electron.yml",
        "test-covered-window",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        CACHE_PATH,
    ),
    (
        ".github/workflows/test_pane_agent.yml",
        "pane-agent",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        CACHE_PATH,
    ),
    (
        ".github/workflows/test_agent_ui_setup_hw.yml",
        "setup",
        ">=26.15.1 <27",
        "npm ci --ignore-scripts",
        None,
    ),
    (
        ".github/workflows/test_setup_journey.yml",
        "journey",
        ">=26.15.1 <27",
        "npx -y npm@11 ci",
        CACHE_PATH,
    ),
]

# workflow, job, journey script, expected install command, node version
JOURNEY_CASES = [
    (
        ".github/workflows/test_installers_headless.yml",
        "windows",
        "installer/headless/windows-journey.ps1",
        "& npx -y npm@11 ci --ignore-scripts",
        ">=26.15.1 <27",
    ),
    (
        ".github/workflows/test_installers_headless.yml",
        "posix",
        "installer/headless/posix-journey.sh",
        "npx -y npm@11 ci --ignore-scripts",
        ">=26.15.1 <27",
    ),
]


@pytest.fixture(scope="module")
def workflows():
    return {
        path.relative_to(REPO_ROOT).as_posix(): yaml.safe_load(
            path.read_text(encoding="utf-8")
        )
        for path in sorted(WORKFLOW_DIR.glob("*.yml"))
    }


def _setup_node(job):
    steps = [
        step
        for step in job.get("steps") or []
        if str(step.get("uses", "")).startswith("actions/setup-node@")
    ]
    assert len(steps) == 1
    return steps[0]


def _npm_ci_lines(text):
    if not isinstance(text, str):
        return []
    return [
        # A retry loop runs `<install> && break`; the install is what is pinned.
        line.strip().removesuffix(" && break")
        for line in text.splitlines()
        if NPM_CI.search(line)
    ]


def _installing_jobs(workflow):
    jobs = set()
    for job_name, job in (workflow.get("jobs") or {}).items():
        default_wd = ((job.get("defaults") or {}).get("run") or {}).get(
            "working-directory", ""
        )
        for step in job.get("steps") or []:
            working_directory = step.get("working-directory") or default_wd
            if working_directory != TARGET:
                continue
            if _npm_ci_lines(step.get("run")):
                jobs.add(job_name)
    return jobs


@pytest.mark.parametrize(
    ("workflow_path", "job_name", "node", "command", "cache_path"), CASES
)
def test_agent_ui_install_matches_dependabot_npm(
    workflows, workflow_path, job_name, node, command, cache_path
):
    job = workflows[workflow_path]["jobs"][job_name]
    setup = _setup_node(job)
    assert setup["with"]["node-version"] == node

    if cache_path is None:
        assert "cache" not in setup["with"]
        assert "cache-dependency-path" not in setup["with"]
    else:
        # Release builds switch the cache off (test_release_builds_no_cache.py).
        assert setup["with"]["cache"] in ("npm", RELEASE_GATED_NPM)
        assert setup["with"]["cache-dependency-path"] == cache_path

    default_wd = ((job.get("defaults") or {}).get("run") or {}).get(
        "working-directory", ""
    )
    installs = [
        lines
        for step in job["steps"]
        if (step.get("working-directory") or default_wd) == TARGET
        and (lines := _npm_ci_lines(step.get("run")))
    ]
    assert installs == [[command]]


# System32's bash.exe launches WSL. Actions uses Git Bash on Windows.
BASH = shutil.which("bash")
if os.name == "nt" and (git := shutil.which("git")):
    BASH = shutil.which("bash", path=str(Path(git).parents[1] / "bin"))


@pytest.mark.skipif(not BASH, reason="executes the CI Bash install step")
@pytest.mark.parametrize("failures", [0, 1, 2, 3])
def test_electron_retries_the_runtime_download_only(workflows, failures):
    jobs = workflows[".github/workflows/test_electron.yml"]["jobs"]
    steps = jobs["test-sigterm-quit"]["steps"]
    (install,) = [s for s in steps if _npm_ci_lines(s.get("run"))]
    assert install in jobs["test-covered-window"]["steps"]
    stub = """
    failures=$1
    npx() { echo install; }
    sleep() { :; }
    attempts=0
    node() { echo download; attempts=$((attempts+1)); test "$attempts" -gt "$failures"; }
    """
    result = subprocess.run(
        [BASH, "-eo", "pipefail", "-c", stub + install["run"], "bash", str(failures)],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.stdout.splitlines() == ["install"] + ["download"] * min(
        3, failures + 1
    ), result.stderr
    assert (result.returncode == 0) == (failures < 3)


def test_every_agent_ui_install_job_is_pinned(workflows):
    found = {
        (path, job)
        for path, workflow in workflows.items()
        for job in _installing_jobs(workflow)
    }
    expected = {(path, job) for path, job, *_ in CASES}
    assert found == expected


@pytest.mark.parametrize(
    ("workflow_path", "job_name", "script_path", "command", "node"), JOURNEY_CASES
)
def test_headless_journey_install_matches_dependabot_npm(
    workflows, workflow_path, job_name, script_path, command, node
):
    job = workflows[workflow_path]["jobs"][job_name]
    assert _setup_node(job)["with"]["node-version"] == node
    assert _npm_ci_lines((REPO_ROOT / script_path).read_text(encoding="utf-8")) == [
        command
    ]


def test_every_headless_journey_install_is_pinned():
    found = {
        path.relative_to(REPO_ROOT).as_posix()
        for path in sorted(JOURNEY_DIR.glob("*journey.*"))
        if _npm_ci_lines(path.read_text(encoding="utf-8"))
    }
    assert found == {case[2] for case in JOURNEY_CASES}
