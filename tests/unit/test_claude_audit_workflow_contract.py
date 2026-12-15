# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The proactive Claude audits fail SILENTLY — assert the settings that stop that.

Every failure these tests pin has already happened at least once, and none of
them turned a run red at the time:

* The scheduled-actor gate rejected every run for five weeks and the runs stayed
  green, because ``allowed_bots`` omitted the bot that actors a post-release
  schedule event (#3059). The audit itself filed that bug, twice, and nothing
  pinned it either time.
* A completeness constant hand-synced to a job matrix by comment silently
  under-counted, letting a short SARIF clear real unfixed alerts (#3060).
* The doc walkthrough reported green when its judge wrote no findings at all, so
  a crash read as a pass (#3058).
* Dedup only searched the audit's own label, so one defect became many issues and
  a four-month-old issue was rediscovered 14 times in one night.

These are configuration assertions, not behaviour tests. They exist because the
workflow still runs and still goes green — it just stops auditing anything.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"

NIGHTLY_AUDIT = WORKFLOW_DIR / "claude-nightly-audit.yml"
DOC_WALKTHROUGH = WORKFLOW_DIR / "claude-weekly-doc-walkthrough.yml"
SECURITY_AUDIT = WORKFLOW_DIR / "claude-security-audit.yml"
GUIDE_DRIFT = WORKFLOW_DIR / "claude-guide-drift.yml"

ROTATION = WORKFLOW_DIR / "claude-audit-rotation.yml"
INSTALLER_SCRIPTS = REPO_ROOT / "installer" / "scripts"

#: Every scheduled Claude workflow that files or publishes findings.
PROACTIVE_WORKFLOWS = (NIGHTLY_AUDIT, DOC_WALKTHROUGH, SECURITY_AUDIT)

#: Every workflow the rotation dispatches. The guide-drift check opens a PR instead
#: of filing findings, so the findings/synthesis/read-only tests skip it and its own
#: tests below pin its write split.
ROTATED_WORKFLOWS = PROACTIVE_WORKFLOWS + (GUIDE_DRIFT,)

#: The read-only tool set; a step may grant less, never more.
READ_ONLY_TOOLS = {"Read", "Grep", "Glob", "Bash"}

#: The action whose actor gate rejects a bot-actored scheduled run.
CLAUDE_ACTION = "anthropics/claude-code-action"

#: The step that picks the run's Claude account, and stops the run if none answers.
CREDENTIAL_ACTION = "./.github/actions/claude-credential"

#: On a `schedule` event the actor is whoever last touched the default branch,
#: which in this repo is one of these two bots. Both must be allowed or the run
#: is rejected before Claude starts.
REQUIRED_BOTS = ("github-merge-queue", "github-actions")


def _load(path: Path) -> dict:
    assert path.is_file(), f"{path} is missing"
    # `on:` is parsed by PyYAML 1.1 rules as the boolean True, hence the lookup
    # helper below.
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(workflow: dict) -> dict:
    return workflow.get("on") or workflow.get(True)


def _steps(workflow: dict):
    for job in workflow["jobs"].values():
        for step in job.get("steps") or []:
            yield step


def _claude_steps(workflow: dict):
    return [s for s in _steps(workflow) if CLAUDE_ACTION in str(s.get("uses", ""))]


def _gate(workflow: dict) -> tuple[str, dict]:
    """The one job that picks the run's Claude account, and its pick step."""
    found = [
        (name, step)
        for name, job in workflow["jobs"].items()
        for step in job.get("steps") or []
        if step.get("uses") == CREDENTIAL_ACTION
    ]
    assert len(found) == 1, f"expected one account-picking gate job, found {found}"
    return found[0]


@pytest.fixture(scope="module")
def nightly() -> dict:
    return _load(NIGHTLY_AUDIT)


@pytest.fixture(scope="module")
def walkthrough() -> dict:
    return _load(DOC_WALKTHROUGH)


@pytest.fixture(scope="module")
def security() -> dict:
    return _load(SECURITY_AUDIT)


# ----------------------------------------------------------------------
# The scheduled-actor gate (#3059)
# ----------------------------------------------------------------------


@pytest.mark.parametrize("path", ROTATED_WORKFLOWS, ids=lambda p: p.name)
def test_every_scheduled_claude_step_allows_the_bots_that_actor_it(path: Path):
    """Without this the run is rejected before Claude starts — and reports green.

    #3059 is this bug, filed by the audit about itself: the allowlist named only
    `github-merge-queue`, so the first run after any release — where `claude.yml`
    pushes release notes to main as `github-actions[bot]` — was rejected.
    """
    workflow = _load(path)
    rotation = ROTATION.read_text(encoding="utf-8")
    assert "audit_rotation.py" in rotation and path.name in (
        REPO_ROOT / "scripts" / "audit" / "audit_rotation.py"
    ).read_text(
        encoding="utf-8"
    ), f"{path.name} is not dispatched by the audit rotation"
    steps = _claude_steps(workflow)
    assert steps, f"{path.name} declares no {CLAUDE_ACTION} step"
    for step in steps:
        allowed = str(step["with"].get("allowed_bots", ""))
        missing = [bot for bot in REQUIRED_BOTS if bot not in allowed]
        assert not missing, (
            f"{path.name} step {step.get('name', step.get('id'))!r} omits "
            f"{missing} from allowed_bots ({allowed!r}). A scheduled run actored "
            f"by that bot is rejected before Claude starts, and reports green."
        )


def test_every_audit_runs_one_claude_code_action_pin():
    """The pinned action bundles the CLI that resolves `--model`; lenses on two pins
    can disagree about which models exist, and only some of them fail."""
    pins = {}
    for path in ROTATED_WORKFLOWS:
        for step in _claude_steps(_load(path)):
            ref = str(step["uses"]).split("@", 1)[1]
            pins.setdefault(ref, []).append(
                f"{path.name}:{step.get('id') or step.get('name')}"
            )
    assert len(pins) == 1, (
        f"{CLAUDE_ACTION} is pinned to {len(pins)} versions across the audits: "
        f"{pins}. Bump every step together."
    )


# ----------------------------------------------------------------------
# A partial sweep must never read as a clean bill of health (#3058, #3060)
# ----------------------------------------------------------------------


@pytest.mark.parametrize("path", PROACTIVE_WORKFLOWS, ids=lambda p: p.name)
def test_a_lens_that_wrote_no_findings_fails_its_job(path: Path):
    """Every lens writes `{"findings": []}` when clean, so a missing file means
    the lens never ran. Uploading nothing must fail, not warn."""
    workflow = _load(path)
    uploads = [
        s
        for s in _steps(workflow)
        if "upload-artifact" in str(s.get("uses", ""))
        and "findings" in str(s.get("with", {}).get("path", ""))
    ]
    assert uploads, f"{path.name} uploads no findings artifact"
    for step in uploads:
        assert step["with"].get("if-no-files-found") == "error", (
            f"{path.name}: a missing findings file must fail the job — a silent "
            f"skip reads as 'audited, clean' (#3058)."
        )


def test_the_walkthrough_refuses_to_synthesize_a_partial_sweep(walkthrough: dict):
    """#3058's remaining half: the per-doc upload failing is not enough.

    The synthesize job runs on `!cancelled()`, so without a run-level gate a night
    where guides went unwalked still reached synthesis, found nothing to file, and
    called that a clean run.
    """
    steps = walkthrough["jobs"]["synthesize"]["steps"]
    gate = [s for s in steps if "reported in" in str(s.get("name", ""))]
    assert gate, (
        "the walkthrough's synthesize job needs a step checking the discovered "
        "docs produced findings"
    )
    run = gate[0]["run"]
    assert re.search(
        r'if \[ "\$got" -eq 0 \]; then\n[^\n]*\n\s*exit 1', run
    ), "a night where no guide reported must fail, not synthesize an empty sweep"


def test_the_walkthrough_hands_the_action_a_native_claude_binary(walkthrough: dict):
    """The action's SDK spawns this path without a shell, and Node refuses to spawn a
    ``.cmd`` that way (EINVAL). Pointing it at npm's ``claude.cmd`` shim killed every
    guide's executor and judge in under two seconds, on every run.
    """
    point = [s for s in _steps(walkthrough) if s.get("id") == "claude_cli"]
    assert len(point) == 1, "expected one step that resolves the claude binary"
    run = point[0]["run"]
    assert (
        r"@anthropic-ai\claude-code\bin\claude.exe" in run
    ), "point path_to_claude_code_executable at the package's native claude.exe"
    assert "claude.cmd" not in run, "a .cmd shim cannot be spawned by the action"
    for step in _claude_steps(walkthrough):
        exe = step.get("with", {}).get("path_to_claude_code_executable")
        if exe is not None:
            assert exe == "${{ steps.claude_cli.outputs.path }}"


def test_the_walkthrough_files_a_partial_night_and_names_the_missing_guides(
    walkthrough: dict,
):
    """Refusing the whole night because one guide failed let one always-failing guide
    stop every other guide from being recorded, so the rotation never moved on."""
    steps = walkthrough["jobs"]["synthesize"]["steps"]
    run = next(s for s in steps if "reported in" in str(s.get("name", "")))["run"]
    assert '-lt "$expected"' not in run, "a partial night must not be refused outright"
    assert "::error title=Doc walkthrough guide unverified::" in run
    assert "GITHUB_STEP_SUMMARY" in run


def test_the_rotation_reads_per_guide_history(walkthrough: dict):
    """Changed-first is judged per guide inside audit_history.py rotate; the run-wide
    changed-paths list kept the same guides 'changed' while the base never moved."""
    discover = walkthrough["jobs"]["discover"]
    body = "\n".join(str(s.get("run", "")) for s in discover["steps"])
    assert "audit_history.py rotate" in body
    assert "--changed-paths" not in body
    assert "--success-job synthesize" in body
    assert (
        discover["steps"][0]["with"]["fetch-depth"] == 0
    ), "the per-guide git diff needs full history"


@pytest.mark.parametrize("path", PROACTIVE_WORKFLOWS, ids=lambda p: p.name)
def test_synthesis_runs_only_after_the_quota_gate_passed(path: Path):
    """A refused probe fails the gate job; without this check synthesis still ran on
    `!cancelled()` and reported "the audit did not run" instead of the probe's reason.
    """
    workflow = _load(path)
    gate, _step = _gate(workflow)
    condition = str(workflow["jobs"]["synthesize"]["if"])
    assert (
        f"needs.{gate}.result == 'success'" in condition
    ), f"{path.name}: synthesize must require {gate} to have succeeded"


@pytest.mark.parametrize("path", ROTATED_WORKFLOWS, ids=lambda p: p.name)
def test_the_gate_hands_its_account_to_every_claude_job(path: Path):
    """One probe picks the account for the whole run, at run time. The repo
    variable it replaced needed a PAT nobody set to switch back, so the audits sat
    on an exhausted account while the other had quota."""
    workflow = _load(path)
    gate, step = _gate(workflow)
    assert step["id"] == "claude_account"
    assert step["with"]["primary-token"] == "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}"
    assert step["with"]["secondary-token"] == (
        "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN_SECONDARY }}"
    )
    assert workflow["jobs"][gate]["outputs"]["claude_account"] == (
        "${{ steps.claude_account.outputs.account }}"
    )
    label = f"needs.{gate}.outputs.claude_account"
    for name, job in workflow["jobs"].items():
        for claude in _claude_steps({"jobs": {name: job}}):
            token = claude["with"]["claude_code_oauth_token"]
            assert token.startswith(
                "${{ " + label + " == 'secondary'"
            ), f"{path.name}:{name} does not use the account the gate picked"
    assert "request-account-switch" not in workflow["jobs"]


def test_the_nightly_audit_refuses_to_synthesize_a_partial_sweep(nightly: dict):
    steps = nightly["jobs"]["synthesize"]["steps"]
    gate = [s for s in steps if "reported in" in str(s.get("name", ""))]
    assert gate and "exit 1" in gate[0]["run"]


@pytest.mark.parametrize(
    ("path", "job", "matrix_key", "count_output"),
    [
        (NIGHTLY_AUDIT, "audit", "dimension", "dimension_count"),
        (SECURITY_AUDIT, "audit", "lens", "lens_count"),
    ],
    ids=["nightly-dimensions", "security-lenses"],
)
def test_the_completeness_count_is_derived_from_the_matrix_not_hand_typed(
    path: Path, job: str, matrix_key: str, count_output: str
):
    """#3060: the expected-count constant used to be hand-synced by comment.

    Adding a lens without bumping it made the guard under-count and pass, which
    for the security audit means uploading a short SARIF that marks real unfixed
    alerts as FIXED.
    """
    workflow = _load(path)
    matrix = workflow["jobs"][job]["strategy"]["matrix"][matrix_key]
    assert "fromJSON" in str(matrix) and "preflight.outputs" in str(matrix), (
        f"{path.name}: the {matrix_key} matrix must come from the preflight output "
        f"that also feeds the completeness check, so the two cannot drift"
    )
    body = path.read_text(encoding="utf-8")
    assert re.search(rf"needs\.preflight\.outputs\.{count_output}", body), (
        f"{path.name}: the completeness check must read {count_output} from "
        f"preflight rather than a hand-typed constant (#3060)"
    )


# ----------------------------------------------------------------------
# Dedup: one issue per defect, searched against the whole backlog
# ----------------------------------------------------------------------


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, DOC_WALKTHROUGH), ids=lambda p: p.name)
def test_the_deterministic_dedup_pass_runs_before_anything_is_filed(path: Path):
    """Model-eyeballed dedup across ~900 open issues produced a 2.35x duplication
    ratio. The clustering + whole-backlog search has to be a real script."""
    workflow = _load(path)
    steps = workflow["jobs"]["synthesize"]["steps"]
    prep_index = next(
        (
            i
            for i, s in enumerate(steps)
            if "prepare_synthesis.py" in str(s.get("run", ""))
        ),
        None,
    )
    assert (
        prep_index is not None
    ), f"{path.name} must run scripts/audit/prepare_synthesis.py before filing"
    claude_index = next(
        i for i, s in enumerate(steps) if CLAUDE_ACTION in str(s.get("uses", ""))
    )
    assert prep_index < claude_index, "dedup must run BEFORE the filing step"


def test_the_dedup_script_exists():
    assert (REPO_ROOT / "scripts" / "audit" / "prepare_synthesis.py").is_file()


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, DOC_WALKTHROUGH), ids=lambda p: p.name)
def test_lenses_emit_a_root_cause_cluster_key(path: Path):
    """A file-scoped key files N issues for one N-file defect.

    `lemonade-server serve` became five issues in one night that way — one per
    doc walked, for a single fix spanning 163 occurrences.
    """
    body = path.read_text(encoding="utf-8")
    assert "cluster_key" in body, (
        f"{path.name}: findings must carry a root-cause `cluster_key` distinct "
        f"from the per-location `dedup_key`"
    )


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, DOC_WALKTHROUGH), ids=lambda p: p.name)
def test_synthesis_can_comment_on_an_existing_issue_instead_of_filing(path: Path):
    """The #1077 fix. Dedup that only searched its own label could not see a
    four-month-old milestoned issue, so it re-filed it 14 times in one night."""
    body = path.read_text(encoding="utf-8")
    assert "gh issue comment" in body, (
        f"{path.name}: synthesis must be able to comment on an existing backlog "
        f"issue rather than always filing a new one"
    )


# ----------------------------------------------------------------------
# Run receipts belong in the run, not the tracker
# ----------------------------------------------------------------------


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, DOC_WALKTHROUGH), ids=lambda p: p.name)
def test_the_run_summary_goes_to_the_job_summary_not_a_new_issue(path: Path):
    """19 bookkeeping issues accumulated at one per run, none actionable."""
    workflow = _load(path)
    steps = workflow["jobs"]["synthesize"]["steps"]
    publishes = [s for s in steps if "triage-report.md" in str(s.get("run", ""))]
    assert publishes, f"{path.name} must publish its run report to a step summary"
    assert any(
        "GITHUB_STEP_SUMMARY" in str(s.get("run", "")) for s in publishes
    ), f"{path.name}: the run report goes to $GITHUB_STEP_SUMMARY"

    body = path.read_text(encoding="utf-8")
    # The receipt title is only a problem when it is an ISSUE title. The same
    # words as a job-summary heading are exactly what should replace it, so match
    # the `gh issue create --title` shape rather than the words alone.
    receipt_issue = re.search(
        r"--title\s+\"(Nightly audit|Weekly audit|Doc walkthrough|Security audit)",
        body,
    )
    assert receipt_issue is None, (
        f"{path.name} still files a per-run receipt issue "
        f"({receipt_issue.group(0) if receipt_issue else ''!r}). A CI run's "
        f"bookkeeping belongs in the run, not the tracker — 19 such issues "
        f"accumulated with nothing actionable in any of them."
    )
    assert "NOT to an issue" in body, (
        f"{path.name}: the synthesis prompt must say explicitly that the run "
        f"report is a file for the job summary, not an issue"
    )


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, DOC_WALKTHROUGH), ids=lambda p: p.name)
def test_a_dry_run_mode_exists_so_dedup_can_be_validated_without_filing(path: Path):
    """Workflow changes are otherwise untestable without polluting the tracker."""
    workflow = _load(path)
    inputs = _triggers(workflow)["workflow_dispatch"]["inputs"]
    assert "dry_run" in inputs, f"{path.name} needs a dry_run dispatch input"
    body = path.read_text(encoding="utf-8")
    assert (
        "DRY RUN" in body
    ), f"{path.name}: the synthesis prompt must be told when the run is a dry run"


# ----------------------------------------------------------------------
# Cadence honesty and preserved invariants
# ----------------------------------------------------------------------


def test_the_rotation_is_the_only_scheduler_and_runs_at_2_to_4am_pacific():
    """One audit a night. A second cron anywhere runs an audit on another's night,
    which is how three nightly audits spent the weekly Claude cap mid-week.

    10:00-11:00 UTC is the only hour inside 2-4am Pacific in both PDT and PST.
    """
    for path in ROTATED_WORKFLOWS:
        assert "schedule" not in _triggers(_load(path)), f"{path.name} has its own cron"
    crons = [entry["cron"] for entry in _triggers(_load(ROTATION))["schedule"]]
    assert len(crons) == 1, crons
    minute, hour, *rest = crons[0].split()
    assert rest == ["*", "*", "*"], f"the rotation must fire every night: {crons[0]}"
    assert hour == "10", f"{crons[0]} is outside 2-4am Pacific in one of the seasons"
    assert int(minute) not in (0, 30), "the :00/:30 slots queue on the shared fleet"


def test_the_code_audit_keeps_its_filename_and_concurrency_group(nightly: dict):
    """The filename is referenced from docs, skills and tests; renaming breaks them."""
    assert NIGHTLY_AUDIT.name == "claude-nightly-audit.yml"
    assert nightly["concurrency"]["group"] == "claude-nightly-audit"


@pytest.mark.parametrize("path", ROTATED_WORKFLOWS, ids=lambda p: p.name)
def test_claude_is_probed_before_any_lens_starts(path: Path):
    """On the usage limit the run stops once, before spending runner time.

    October 2026: every lens of both daily audits was refused in under a second
    and the runs blamed a missing artifact; the walkthrough spent ~3 minutes of a
    Strix Point runner per guide being refused.
    """
    workflow = _load(path)
    gate, _step = _gate(workflow)
    for name, job in workflow["jobs"].items():
        if name == gate or not _claude_steps({"jobs": {name: job}}):
            continue
        needs = job.get("needs") or []
        needs = [needs] if isinstance(needs, str) else needs
        assert gate in needs, f"{path.name}: job {name!r} runs Claude without the gate"


def test_both_filing_jobs_share_one_concurrency_group():
    """Two syntheses reading the backlog at once each miss what the other files."""
    groups = {
        _load(path)["jobs"]["synthesize"]["concurrency"]["group"]
        for path in (NIGHTLY_AUDIT, DOC_WALKTHROUGH)
    }
    assert groups == {"claude-audit-issue-filing"}


@pytest.mark.parametrize("path", ROTATED_WORKFLOWS, ids=lambda p: p.name)
def test_no_run_script_carries_a_literal_backslash_n(path: Path):
    """`\\n` inside a `run:` block is not a line break: bash passes `n` as an
    argument. The walkthrough's dry-run watermark died on exactly that."""
    for step in _steps(_load(path)):
        assert not re.search(
            r"\\n\s{2,}--", str(step.get("run", ""))
        ), f"{path.name} step {step.get('name')!r} has a literal \\n continuation"


@pytest.mark.parametrize(
    "script", sorted(INSTALLER_SCRIPTS.glob("*.ps1")), ids=lambda p: p.name
)
def test_powershell_never_appends_to_a_github_command_file_with_redirection(
    script: Path,
):
    """Windows PowerShell 5.1 `>>` writes UTF-16. Run inside another action's step
    (the walkthrough's executor), it corrupts that step's output file and a
    finished walk is reported as a crash."""
    text = script.read_text(encoding="utf-8-sig")
    assert not re.search(r">>\s*\$env:GITHUB_(OUTPUT|ENV|PATH)", text), script.name


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, DOC_WALKTHROUGH), ids=lambda p: p.name)
def test_the_wontfix_suppression_mechanism_survives(path: Path):
    """Closing a finding with `audit-wontfix` must silence it forever. It is the
    only way a maintainer can permanently dismiss accepted debt."""
    body = path.read_text(encoding="utf-8")
    assert "audit-wontfix" in body
    prep = (REPO_ROOT / "scripts" / "audit" / "prepare_synthesis.py").read_text(
        encoding="utf-8"
    )
    assert (
        "audit-wontfix" in prep
    ), "the dedup pass must read the suppressed-forever key set"


@pytest.mark.parametrize("path", PROACTIVE_WORKFLOWS, ids=lambda p: p.name)
def test_the_claude_jobs_stay_read_only(path: Path):
    """Same rule as the claude.yml review jobs: report, never edit or run repo code."""
    for step in _claude_steps(_load(path)):
        args = str(step["with"].get("claude_args", ""))
        granted = re.search(r"--allowedTools\s+(\S+)", args)
        assert granted, f"{path.name}: a Claude step declares no --allowedTools"
        # Compared as a SET, not a substring: `Read,Grep,Glob,Bash,Edit` contains
        # `Read,Grep,Glob,Bash`, so a substring check waves Edit straight through.
        assert set(granted.group(1).split(",")) <= READ_ONLY_TOOLS, (
            f"{path.name} step {step.get('name', step.get('id'))!r} grants "
            f"{granted.group(1)} — an audit reports, it never edits or runs repo code"
        )


# ----------------------------------------------------------------------
# The guide-drift check writes, so its write split is pinned instead
# ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def guide_drift() -> dict:
    return _load(GUIDE_DRIFT)


def test_guide_drift_claude_job_cannot_push(guide_drift: dict):
    """The Claude job edits files but holds a read-only token, the auto-fix split:
    only the job without Claude may push or open the PR."""
    for name, job in guide_drift["jobs"].items():
        perms = job.get("permissions") or {}
        if _claude_steps({"jobs": {name: job}}):
            assert perms.get("contents") == "read", name
            assert (
                "write" not in perms.values()
            ), f"{name} runs Claude with a write token"
            checkout = next(s for s in job["steps"] if "checkout" in str(s.get("uses")))
            assert checkout["with"].get("persist-credentials") is False
        elif "write" in perms.values():
            assert name == "publish", f"{name} holds a write token"


def test_guide_drift_publish_rechecks_the_bundle_before_pushing(guide_drift: dict):
    """Model edits reach main's branch list only after guide_drift.py verify refuses
    anything but an existing guide page."""
    steps = guide_drift["jobs"]["publish"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    verify = next(i for i, r in enumerate(runs) if "guide_drift.py verify" in r)
    push = next(i for i, r in enumerate(runs) if "git push" in r)
    assert verify < push
    assert guide_drift["env"]["BRANCH"].startswith("guide-drift/")


def test_guide_drift_rebuilds_catalogs_outside_the_write_job(guide_drift: dict):
    """The generators import GAIA, so its packages are installed in a read-only job,
    and publish copies in only the files the generators write."""
    import util.build_app_guide as guide
    import util.build_app_help as app_help

    rebuild = guide_drift["jobs"]["rebuild"]
    assert rebuild["permissions"] == {"contents": "read"}
    runs = "\n".join(str(s.get("run", "")) for s in rebuild["steps"])
    assert runs.index("guide_drift.py verify") < runs.index("pip install")
    assert "build_app_help.py" in runs and "build_app_guide.py" in runs

    publish = "\n".join(
        str(s.get("run", "")) for s in guide_drift["jobs"]["publish"]["steps"]
    )
    assert "pip install" not in publish and "util/build_" not in publish

    written = {app_help.CATALOG, app_help.CPP_CATALOG, app_help.CASES, guide.BUNDLE}
    assert set(guide_drift["env"]["GENERATED"].split()) == {
        p.relative_to(REPO_ROOT).as_posix() for p in written
    }


def test_guide_drift_opens_one_pr_and_files_no_issues():
    """One PR for every gap, never an issue per gap; a second PR waits for the first."""
    body = GUIDE_DRIFT.read_text(encoding="utf-8")
    assert "gh issue create" not in body
    assert "gh pr create" in body
    assert (
        body.count('startswith("guide-drift/")') == 2
    ), "both the preflight and the push must check for an open guide-drift PR"
    assert "--success-job publish" in body, (
        "the window must move only when publish succeeded, so a held-back turn is "
        "covered by the next"
    )


def test_the_security_audit_never_files_a_public_issue(security: dict):
    """Findings go to the private code-scanning tab. A public issue would be
    disclosure."""
    body = SECURITY_AUDIT.read_text(encoding="utf-8")
    assert "gh issue create" not in body
    for job in security["jobs"].values():
        assert "issues" not in (
            job.get("permissions") or {}
        ), "no security-audit job may hold issues: write"


# ----------------------------------------------------------------------
# A lens that stops early (turn ceiling, spent quota, bad credential)
# ----------------------------------------------------------------------


def _lens_prompt(workflow: dict) -> str:
    return "\n".join(
        str(s.get("with", {}).get("prompt", "")) for s in _claude_steps(workflow)
    )


def test_nightly_lenses_write_findings_as_they_go(nightly: dict):
    """A lens that hit its turn ceiling used to hand over nothing: the prompt told
    it to write the file in its last few turns, and it cannot count turns. The
    `features` lens spent $3.85 investigating one night and filed nothing."""
    prompt = _lens_prompt(nightly)
    assert (
        '"complete": false' in prompt
    ), "lenses must create the file before investigating"
    assert '"complete": true' in prompt, "lenses must mark a finished sweep"


def test_nightly_names_a_lens_that_did_not_finish(nightly: dict):
    run = "\n".join(
        str(s.get("run", ""))
        for s in _steps(nightly)
        if s.get("name") == "Require every dimension to have reported in"
    )
    assert (
        '"complete"' in run
    ), "a partial sweep must be reported, not filed as a full one"


def test_the_security_audit_does_not_write_findings_incrementally(security: dict):
    """A partial security file would pass the lens count and upload a SARIF
    missing whatever the lens had not reached, clearing those alerts."""
    assert '"complete": false' not in _lens_prompt(security)


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, SECURITY_AUDIT), ids=lambda p: p.name)
def test_a_lens_that_stops_early_says_why(path: Path):
    """Quota, credential and turn-ceiling failures all showed as `is_error:true`;
    the weekly-limit outages read as an install flake."""
    steps = [
        s for s in _steps(_load(path)) if s.get("name") == "Say why Claude stopped"
    ]
    assert steps, f"{path.name} does not explain why a lens stopped"
    run = str(steps[0].get("run", ""))
    assert "error_max_turns" in run
    assert "classify_claude_probe.py" in run


# ----------------------------------------------------------------------
# The stop-reason step and the completeness gate, run for real
#
# Both shipped as inline Python inside a `run:` block, which no test could
# reach. These extract the snippet the workflow actually runs and execute it,
# so a regression fails here rather than at 3am in a nightly run.
# ----------------------------------------------------------------------

#: The `python3 -c '<code>' "$EXECUTION_FILE" "$RUNNER_TEMP/..."` call in the
#: stop-reason step, which reduces a transcript to its terminal result. The
#: snippet is shell-single-quoted, so it cannot itself contain a `'`.
_RESULT_EXTRACTOR = re.compile(
    r"python3 -c '(?P<code>[^']*)' \"\$EXECUTION_FILE\" \"\$RUNNER_TEMP", re.DOTALL
)

#: The `python3 - <<'EOF' ... EOF` heredoc in the completeness gate.
_HEREDOC = re.compile(r"python3 - <<'EOF'\n(?P<code>.*?)\nEOF", re.DOTALL)


def _stop_reason_run(path: Path) -> str:
    steps = [
        s for s in _steps(_load(path)) if s.get("name") == "Say why Claude stopped"
    ]
    assert steps, f"{path.name} has no 'Say why Claude stopped' step"
    return str(steps[0].get("run", ""))


def _run_snippet(
    code: str, *args: Path, tmp_path: Path
) -> "subprocess.CompletedProcess[str]":
    script = tmp_path / "snippet.py"
    script.write_text(code, encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(script), *(str(a) for a in args)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )


def _classify(reply_file: Path) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "util" / "classify_claude_probe.py"),
            "--exit-code",
            "1",
            "--format",
            "text",
            "--text-file",
            str(reply_file),
        ],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )


def _transcript(*entries: dict) -> str:
    """The shape claude-code-action writes: ONE pretty-printed JSON array.

    The stop-reason step once read this line by line, found no result record in an
    indented array, and handed the classifier an empty string on every failure.
    """
    return json.dumps(list(entries), indent=2)


def _transcript_jsonl(*entries: dict) -> str:
    return "\n".join(json.dumps(e) for e in entries)


#: Ordinary security-lens prose. Every credential trigger word the classifier
#: looks for appears here as the subject matter, not as a failure.
_AUTH_PROSE = {
    "type": "assistant",
    "message": {
        "content": [
            {
                "type": "text",
                "text": (
                    "The endpoint returns 403 when the token is missing and 401 "
                    "for an expired one, so an unauthorized caller never reaches "
                    "the billing path. Upstream rate limit responses (429) retry."
                ),
            }
        ]
    },
}

_GENERIC_CRASH = {
    "type": "result",
    "subtype": "error_during_execution",
    "is_error": True,
    "result": "Error: process exited unexpectedly",
}

_REAL_CREDENTIAL_FAILURE = {
    "type": "result",
    "subtype": "error_during_execution",
    "is_error": True,
    "result": 'API Error: 401 {"type":"error","error":{"type":"authentication_error"}}',
}

_EXIT_QUOTA = 2
_EXIT_CREDENTIAL = 3


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, SECURITY_AUDIT), ids=lambda p: p.name)
def test_a_lens_writing_about_auth_is_not_diagnosed_as_a_dead_credential(
    path: Path, tmp_path: Path
):
    """A security lens's whole job is writing about 401s and `unauthorized`.

    The classifier substring-matches those words, so handing it the transcript
    turned any mid-run crash on the security lens into "rotate the secrets" —
    paging the wrong owner with full confidence, which is the exact failure this
    tooling exists to end. Only the terminal result may be classified.
    """
    code = _RESULT_EXTRACTOR.search(_stop_reason_run(path))
    assert code, f"{path.name} no longer reduces the transcript to its result"

    execution = tmp_path / "execution.json"
    execution.write_text(_transcript(_AUTH_PROSE, _GENERIC_CRASH), encoding="utf-8")
    reply = tmp_path / "claude-result.txt"

    assert (
        _run_snippet(code["code"], execution, reply, tmp_path=tmp_path).returncode == 0
    )
    assert "unauthorized" not in reply.read_text(encoding="utf-8").lower()

    verdict = _classify(reply)
    assert verdict.returncode not in (_EXIT_QUOTA, _EXIT_CREDENTIAL), (
        "a crash on a lens that writes about auth was diagnosed from its prose: "
        + verdict.stdout
        + verdict.stderr
    )


@pytest.mark.parametrize(
    "encode", (_transcript, _transcript_jsonl), ids=("array", "jsonl")
)
@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, SECURITY_AUDIT), ids=lambda p: p.name)
def test_a_real_credential_rejection_is_still_named(path: Path, encode, tmp_path: Path):
    """The guard above must not be satisfied by classifying nothing at all."""
    code = _RESULT_EXTRACTOR.search(_stop_reason_run(path))
    assert code

    execution = tmp_path / "execution.json"
    execution.write_text(
        encode(_AUTH_PROSE, _REAL_CREDENTIAL_FAILURE), encoding="utf-8"
    )
    reply = tmp_path / "claude-result.txt"
    _run_snippet(code["code"], execution, reply, tmp_path=tmp_path)

    assert _classify(reply).returncode == _EXIT_CREDENTIAL


@pytest.mark.parametrize("path", (NIGHTLY_AUDIT, SECURITY_AUDIT), ids=lambda p: p.name)
def test_a_turn_ceiling_is_named_from_the_real_log_shape(path: Path, tmp_path: Path):
    """The snippet prints the terminal subtype the step compares to error_max_turns."""
    code = _RESULT_EXTRACTOR.search(_stop_reason_run(path))
    assert code

    execution = tmp_path / "execution.json"
    execution.write_text(
        _transcript(
            _AUTH_PROSE,
            {"type": "result", "subtype": "error_max_turns", "is_error": True},
        ),
        encoding="utf-8",
    )
    reply = tmp_path / "claude-result.txt"
    done = _run_snippet(code["code"], execution, reply, tmp_path=tmp_path)

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "error_max_turns"


def test_a_findings_file_truncated_mid_write_does_not_sink_the_audit(
    nightly: dict, tmp_path: Path
):
    """A lens killed mid-write (job timeout, cancelled runner) leaves half a JSON
    file. The gate runs under `set -euo pipefail`, so an uncaught decode error
    aborted it and every other lens's findings went unfiled — the all-or-nothing
    outcome this workflow exists to remove. It must name the lens and carry on.
    """
    step = [
        s
        for s in _steps(nightly)
        if s.get("name") == "Require every dimension to have reported in"
    ]
    assert step, "the completeness gate is gone"
    code = _HEREDOC.search(str(step[0].get("run", "")))
    assert code, "the completeness gate no longer reads the findings files"

    findings = tmp_path / "audit-findings"
    (findings / "a").mkdir(parents=True)
    (findings / "a" / "findings-features.json").write_text(
        '{"findings": [], "compl', encoding="utf-8"
    )
    (findings / "a" / "findings-security.json").write_text(
        '{"findings": [], "complete": true}', encoding="utf-8"
    )

    # The gate globs a relative `audit-findings`, so run it from tmp_path.
    script = tmp_path / "gate.py"
    script.write_text(code["code"], encoding="utf-8")
    done = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )

    assert done.returncode == 0, f"a truncated file aborted the gate: {done.stderr}"
    assert done.stdout.split() == ["features"], (
        "the truncated lens must be reported as unfinished, and a complete one "
        f"must not be: {done.stdout!r}"
    )
