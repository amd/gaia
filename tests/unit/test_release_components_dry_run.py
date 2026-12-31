# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A dry run of release_components.yml must publish nothing.

The workflow runs from a feature branch with no environment and no approval
when dry_run is on, so the only thing standing between a dry run and a live
upload is each step's ``dry_run == 'false'`` guard. This reads the workflow and
fails if any step that touches a secret, uploads to a release or triggers
another workflow loses that guard, and if the publish job's environment stops
resolving to the approval-gated one on a real run.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release_components.yml"
GUARD = "needs.version.outputs.dry_run == 'false'"
PUBLISH_ENVIRONMENT = "agent-publish"

# Anything a step can do that leaves the runner.
_SIDE_EFFECTS = (
    re.compile(r"\$\{\{\s*secrets\."),
    re.compile(r"\bgh\s+release\s+upload\b"),
    re.compile(r"\bgh\s+workflow\s+run\b"),
    re.compile(r"\bwrangler\s+deploy\b"),
    re.compile(r"publish_to_r2\.py"),
)


@pytest.fixture(scope="module")
def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _text(value) -> str:
    if isinstance(value, dict):
        return "\n".join(_text(v) for v in value.values())
    return "" if value is None else str(value)


def _side_effect(step: dict) -> str | None:
    text = "\n".join(_text(step.get(k)) for k in ("run", "env", "with", "uses"))
    for pattern in _SIDE_EFFECTS:
        if pattern.search(text):
            return pattern.pattern
    return None


def unguarded_steps(workflow: dict) -> list[str]:
    """Every side-effecting step whose step and job conditions both lack the
    dry-run guard, as ``job/step: reason``."""
    found = []
    for job_id, job in workflow["jobs"].items():
        if GUARD in str(job.get("if", "")):
            continue
        for i, step in enumerate(job.get("steps", [])):
            reason = _side_effect(step)
            if reason and GUARD not in str(step.get("if", "")):
                found.append(f"{job_id}/{step.get('name', f'step {i}')}: {reason}")
    return found


def resolve_environment(job: dict, dry_run: str) -> str:
    """Evaluate the job's environment the way Actions would for one dry_run.

    Only the operators the expression uses are translated; anything else
    raises, so a rewrite into a shape this cannot read fails the test instead
    of passing it.
    """
    env = job.get("environment", "")
    if isinstance(env, dict):
        env = env.get("name", "")
    m = re.fullmatch(r"\$\{\{(.*)\}\}", str(env).strip())
    if not m:
        return str(env)
    expr = m.group(1).replace("needs.version.outputs.dry_run", repr(dry_run))
    if not re.fullmatch(r"[\s'a-z\-=&|()]*", expr):
        raise AssertionError(f"cannot evaluate environment expression: {env}")
    expr = expr.replace("&&", " and ").replace("||", " or ")
    return eval(expr, {"__builtins__": {}}, {})  # noqa: S307 - vetted above


def test_the_guard_scan_still_finds_the_steps_it_guards(workflow):
    """A scan that matched nothing would pass vacuously."""
    hits = [
        f"{job_id}/{step.get('name')}"
        for job_id, job in workflow["jobs"].items()
        for step in job.get("steps", [])
        if _side_effect(step)
    ]
    assert any(h.startswith("terminal-hub/") for h in hits), hits
    assert any(h.startswith("github-release-installers/") for h in hits), hits


def test_every_side_effecting_step_is_off_on_a_dry_run(workflow):
    assert unguarded_steps(workflow) == []


def test_removing_a_guard_is_caught(workflow):
    for job_id, step_name in (
        ("terminal-hub", "Publish to the Agent Hub (POST /publish)"),
        ("github-release-installers", "Attach the installers and their checksums"),
        ("github-release-installers", "Redeploy the website to show them"),
    ):
        broken = copy.deepcopy(workflow)
        step = next(
            s for s in broken["jobs"][job_id]["steps"] if s.get("name") == step_name
        )
        step["if"] = str(step.get("if", "")).replace(GUARD, "true")
        assert any(
            u.startswith(f"{job_id}/{step_name}") for u in unguarded_steps(broken)
        ), f"stripping the guard from {job_id}/{step_name} went unnoticed"


@pytest.mark.parametrize("job_id", ["terminal-hub", "github-release-installers"])
def test_publish_jobs_never_start_unguarded_on_a_dry_run(workflow, job_id):
    """The job condition may not force these jobs to publish on a dry run."""
    assert "dry_run == 'true'" not in str(workflow["jobs"][job_id].get("if", ""))


def test_a_real_run_publishes_under_the_approval_gated_environment(workflow):
    job = workflow["jobs"]["terminal-hub"]
    assert resolve_environment(job, "false") == PUBLISH_ENVIRONMENT
    # A dry run takes no environment: no approval prompt, no ref allowlist.
    assert resolve_environment(job, "true") == ""


def test_the_environment_check_reads_a_weakened_expression(workflow):
    broken = copy.deepcopy(workflow["jobs"]["terminal-hub"])
    broken["environment"] = (
        "${{ needs.version.outputs.dry_run == 'true' && 'agent-publish' || '' }}"
    )
    assert resolve_environment(broken, "false") != PUBLISH_ENVIRONMENT


def test_a_dispatch_never_waits_hours_for_a_missing_release(workflow):
    job = workflow["jobs"]["github-release-installers"]
    # Dispatch only: on a tag publish.yml attaches the installers itself.
    assert "github.event_name == 'workflow_dispatch'" in job["if"]
    find = next(s for s in job["steps"] if s.get("name") == "Find the GitHub release")
    assert "gh release view" in find["run"]
    assert "sleep" not in find["run"]
    assert "2>&1" not in find["run"]
    assert 'echo "exists=false"' not in find["run"]
    attach = next(
        s
        for s in job["steps"]
        if s.get("name") == "Attach the installers and their checksums"
    )
    assert "steps.release.outputs.exists == 'true'" in attach["if"]


@pytest.mark.skipif(shutil.which("jq") is None, reason="the release filters require jq")
@pytest.mark.parametrize("job", ["version", "github-release-installers"])
def test_only_a_published_final_counts_as_a_release(workflow, job):
    steps = workflow["jobs"][job]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "release")
    query = re.search(r"--jq\s+'([^']+)'", script)
    assert query, script

    def check(response):
        return subprocess.run(
            ["jq", "-r", query.group(1)],
            input=json.dumps(response),
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )

    for draft, prerelease, expected in [
        (True, False, "false"),
        (False, True, "false"),
        (False, False, "true"),
    ]:
        release = {"isDraft": draft, "isPrerelease": prerelease}
        if job == "version":
            release = {"data": {"repository": {"release": release}}}
        result = check(release)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == expected

    if job == "version":
        missing = check({"data": {"repository": {"release": None}}})
        assert missing.returncode == 0, missing.stderr
        assert missing.stdout.strip() == "false"
        assert check({"data": {"repository": None}}).returncode != 0


@pytest.mark.parametrize(
    "job, answer, status, expected",
    [
        ("version", "false", 0, "exists=false"),
        ("version", "true", 0, "exists=true"),
        ("version", "", 0, None),
        ("version", "false", 1, None),
        ("github-release-installers", "true", 0, "exists=true"),
        ("github-release-installers", "false", 0, None),
        ("github-release-installers", "true", 1, None),
    ],
)
def test_lookup_failures_never_become_a_skip_or_an_upload(
    workflow, tmp_path, job, answer, status, expected
):
    """Run the actual step with the filtered response and exit status of gh."""
    steps = workflow["jobs"][job]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "release")
    # The Windows system bash starts WSL. Use Git for Windows instead.
    bash = "bash"
    if sys.platform == "win32":
        bash = str(Path(os.environ["ProgramFiles"]) / "Git" / "bin" / "bash.exe")
    script = f"gh() {{ echo '{answer}'; return {status}; }}\n" + script
    result = subprocess.run(
        [bash, "--noprofile", "--norc", "-s"],
        cwd=tmp_path,
        input=script.encode(),
        env=dict(
            os.environ, TAG="v1.2.3", GITHUB_REPOSITORY="amd/gaia", GITHUB_OUTPUT="out"
        ),
        capture_output=True,
        timeout=15,
        check=False,
    )
    output = tmp_path / "out"
    if expected is None:
        assert result.returncode != 0, result.stdout
        assert not output.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert output.read_text(encoding="utf-8").strip() == expected


def test_preparing_the_hub_skips_every_installer_before_publication(workflow):
    version = workflow["jobs"]["version"]
    assert version["outputs"]["release_exists"] == "${{ steps.release.outputs.exists }}"

    check = next(step for step in version["steps"] if step.get("id") == "release")
    assert "gh api graphql" in check["run"]
    assert "workflow_dispatch" in check["if"]
    assert "isDraft" in check["run"]
    assert "isPrerelease" in check["run"]
    assert "set -euo pipefail" in check["run"]
    assert "2>&1" not in check["run"]

    for job_id in (
        "windows-setup",
        "windows-setup-missing",
        "github-release-installers",
    ):
        condition = str(workflow["jobs"][job_id].get("if", ""))
        assert (
            "needs.version.outputs.release_exists == 'true'" in condition
        ), f"{job_id} must not run before the GitHub release exists"

    summary = next(
        step
        for step in version["steps"]
        if step.get("name") == "Note the skipped installers"
    )
    assert "steps.release.outputs.exists != 'true'" in summary["if"]
    assert "GITHUB_STEP_SUMMARY" in summary["run"]
    assert "Windows" in summary["run"]
    assert "macOS" in summary["run"]
    assert "Linux" in summary["run"]

    hub = workflow["jobs"]["terminal-hub"]["if"]
    assert "needs.tui.outputs.binaries_ok == 'true'" in hub
    assert "release_exists" not in hub
    assert "installers_ok" not in hub
