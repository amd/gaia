# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The auto-fix job either opens a PR or says why not; it never ends silently.

Runs that ended green with no PR, no comment and no record were the failure seen on
main, so these tests run the outcome check itself against a stand-in ``gh``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CLAUDE_YML = ROOT / ".github" / "workflows" / "claude.yml"


@pytest.fixture(scope="module")
def job():
    return yaml.safe_load(CLAUDE_YML.read_text(encoding="utf-8"))["jobs"]["auto-fix"]


def step(job, name):
    return next(s for s in job["steps"] if s.get("name") == name)


def prompt(job):
    return next(s for s in job["steps"] if s.get("id") == "claude")["with"]["prompt"]


def test_an_existing_fix_stops_every_step_that_could_push(job):
    steps = job["steps"]
    # The egress block runs first, before anything that reads outside text.
    assert steps[0]["name"] == "Block network egress outside the allowlist"
    # The check runs main's util/, so only a plain checkout may come before it.
    assert steps[1]["uses"].startswith("actions/checkout@")
    assert steps[2].get("id") == "existing"
    assert "util/autofix_existing_fix.py" in steps[2]["run"]
    for s in steps[3:]:
        if s["name"] in (
            "Check that Claude followed no injection",
            "Check the auto-fix outcome",
            "Notify on auto-fix failure",
            "Upload the execution transcript",
        ):
            continue
        if s["name"] in ("Package the fix", "Upload the fix"):
            # Only reachable through the outcome step, which needs Claude to have run.
            assert (
                s.get("if")
                == "!cancelled() && steps.exfil.outcome == 'success' && steps.outcome.outputs.outcome == 'A'"
            ), s["name"]
            continue
        assert s.get("if") == "steps.existing.outputs.fix == ''", s["name"]


def test_the_outcome_is_checked_before_the_failure_notice(job):
    names = [s["name"] for s in job["steps"]]
    assert names.index("Check the auto-fix outcome") < names.index(
        "Notify on auto-fix failure"
    )
    check = step(job, "Check the auto-fix outcome")
    # A failed Claude step must still be read: it may have stated its outcome
    # before it stopped. The execution file, not the step result, gates this.
    assert "steps.claude.outputs.execution_file" in check["if"]
    assert "steps.claude.outcome == 'success'" not in check["if"]
    assert check["env"]["OUTCOME_FILE"] in prompt(job)


def test_the_transcript_is_uploaded_on_failed_runs(job):
    upload = step(job, "Upload the execution transcript")
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["with"]["path"] == "${{ steps.claude.outputs.execution_file }}"
    assert "!cancelled()" in upload["if"]
    assert "steps.claude.outputs.execution_file" in upload["if"]
    assert upload["with"]["retention-days"] == 7
    assert upload["with"]["if-no-files-found"] == "warn"
    names = [s["name"] for s in job["steps"]]
    assert (
        names.index("Check the auto-fix outcome")
        < names.index("Upload the execution transcript")
        < names.index("Notify on auto-fix failure")
    )


def test_the_prompt_runs_no_command_that_writes_git_config(job):
    text = prompt(job)
    assert "git branch -D autofix" not in text
    assert "Run no git command that writes `.git/config`" in text


def test_issue_text_never_reaches_a_run_script(job):
    for s in job["steps"]:
        assert "github.event.issue.title" not in s.get("run", "")
        assert "github.event.issue.body" not in s.get("run", "")


needs_bash = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="runs the step's bash with a stand-in gh on PATH",
)


FAKE_GH = """#!/bin/sh
[ -n "$GH_LOG" ] && echo "$*" >> "$GH_LOG"
[ -n "$FAIL_GH" ] && { echo "HTTP 502" >&2; exit 1; }
case "$1" in
  pr) printf "%s" "${FAKE_PR:-[]}" ;;
  issue) printf "%s" "$FAKE_LINKED" ;;
  api)
    case "$*" in
      *rate_limit*) echo '{"remaining": 4000, "reset": 0}' ;;
      *graphql*) echo '{"data": {"repository": {"issue": {"closedByPullRequestsReferences": {"nodes": []}}}}}' ;;
      *timeline*) printf "%s" "$FAKE_TIMELINE" ;;
      */comments*) printf "%s" "${FAKE_COMMENTS:-[[]]}" ;;
      *) printf "%s" "$FAKE_ISSUE" ;;
    esac ;;
esac
"""


@pytest.fixture
def run_step(job, tmp_path):
    """Run one of the job's bash steps with a stand-in gh and an instant sleep."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("gh", FAKE_GH), ("sleep", "#!/bin/sh\nexit 0\n")):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    outcome = tmp_path / "outcome.md"
    summary = tmp_path / "summary.md"
    output = tmp_path / "output"

    def run(
        name,
        content=None,
        open_pr="",
        linked="",
        fail_gh=False,
        exec_file="",
        cwd=ROOT,
        timeline=(),
        comments=((),),
    ):
        if content is not None:
            outcome.write_text(content, encoding="utf-8")
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_PR": open_pr,
            "FAKE_LINKED": linked,
            "FAKE_ISSUE": json.dumps({"state": "open", "user": {"login": "someone"}}),
            "FAKE_TIMELINE": json.dumps([list(timeline)]),
            "FAKE_COMMENTS": json.dumps([list(page) for page in comments]),
            "GH_LOG": str(tmp_path / "gh.log"),
            "FAIL_GH": "1" if fail_gh else "",
            "ISSUE_NUMBER": "42",
            "REPO": "amd/gaia",
            "OUTCOME_FILE": str(outcome),
            "HANDOVER_DIR": str(tmp_path / "handover"),
            "EXEC_FILE": exec_file,
            "GITHUB_STEP_SUMMARY": str(summary),
            "GITHUB_OUTPUT": str(output),
        }
        result = subprocess.run(
            ["bash", "-e", "-c", step(job, name)["run"]],
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        written = summary.read_text(encoding="utf-8") if summary.exists() else ""
        outputs = output.read_text(encoding="utf-8") if output.exists() else ""
        return result, written, outputs

    return run


@pytest.fixture
def run_check(run_step):
    def run(content, open_pr="", linked="", fail_gh=False, exec_file=""):
        result, summary, _ = run_step(
            "Check the auto-fix outcome", content, open_pr, linked, fail_gh, exec_file
        )
        return result, summary

    return run


@needs_bash
def test_no_outcome_file_fails(run_check):
    result, _ = run_check(None)
    assert result.returncode == 1
    assert "without an outcome" in result.stdout


@needs_bash
def test_a_decline_passes_and_says_why_in_the_summary(run_check):
    result, summary = run_check("Outcome: C\nA feature request, not a bug.\n")
    assert result.returncode == 0
    assert "A feature request, not a bug." in summary


@needs_bash
def test_a_fix_is_handed_to_packaging(run_step):
    result, summary, outputs = run_step(
        "Check the auto-fix outcome", "Outcome: A\nFixed it.\n"
    )
    assert result.returncode == 0
    assert "outcome=A" in outputs
    assert "package" in result.stdout
    assert "Fixed it." in summary


@needs_bash
def test_the_outcome_check_needs_no_github_access(run_check):
    # The agent can't open a PR, so the check never asks GitHub for one.
    result, _ = run_check("Outcome: A\nFixed it.\n", fail_gh=True)
    assert result.returncode == 0


@needs_bash
def test_an_abandoned_fix_warns_without_a_second_comment(run_check):
    result, summary = run_check("Outcome: FAILED\ntests broke\n")
    assert result.returncode == 0
    assert "::warning" in result.stdout
    assert "tests broke" in summary


@needs_bash
@pytest.mark.parametrize("content", ["Outcome: maybe\n", "A\n", "Outcome: A B\n"])
def test_an_unreadable_outcome_fails(run_check, content):
    result, _ = run_check(content)
    assert result.returncode == 1
    assert "unreadable" in result.stdout


@needs_bash
def test_crlf_outcome_line_is_read(run_check):
    result, _ = run_check("Outcome: C\r\nduplicate\r\n")
    assert result.returncode == 0


@needs_bash
def test_model_text_never_reaches_stdout(run_check):
    result, summary = run_check("Outcome: C\n::error::injected\n")
    assert result.returncode == 0
    assert "injected" not in result.stdout
    assert "::error::injected" in summary


def test_bug_label_for_fix_branches():
    config = yaml.safe_load((ROOT / ".github/labeler.yml").read_text(encoding="utf-8"))
    patterns = config["bug"][0]["head-branch"]
    for branch in ("fix/docx-equations", "autofix/issue-11592", "hotfix/startup"):
        assert any(re.search(pattern, branch) for pattern in patterns)
    for branch in ("prefix/other", "feature/fix/docs", "autofix/issue-x"):
        assert not any(re.search(pattern, branch) for pattern in patterns)


def test_a_bug_label_from_triage_reaches_auto_fix():
    handoff = yaml.safe_load(CLAUDE_YML.read_text(encoding="utf-8"))["jobs"][
        "triage-autofix-handoff"
    ]
    assert handoff["needs"] == "issue-triage"
    assert handoff["permissions"] == {"issues": "read", "actions": "write"}
    # The bug template's label already started auto-fix from the `opened` event.
    assert "!contains(github.event.issue.labels.*.name, 'bug')" in handoff["if"]
    assert "gh workflow run claude.yml" in handoff["steps"][0]["run"]


@pytest.fixture
def run_handoff(tmp_path):
    jobs = yaml.safe_load(CLAUDE_YML.read_text(encoding="utf-8"))["jobs"]
    script = jobs["triage-autofix-handoff"]["steps"][0]["run"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    fake_gh = bin_dir / "gh"
    fake_gh.write_text(
        '#!/bin/sh\necho "$*" >> "$CALLS"\n'
        'case "$1" in issue) printf "%s" "$FAKE_LABELS" ;; esac\n',
        encoding="utf-8",
    )
    fake_gh.chmod(0o755)

    def run(labels):
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "CALLS": str(calls),
            "FAKE_LABELS": labels,
            "ISSUE_NUMBER": "42",
            "REPO": "amd/gaia",
            "REF": "main",
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        }
        result = subprocess.run(
            ["bash", "-e", "-c", script],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return result, calls.read_text(encoding="utf-8") if calls.exists() else ""

    return run


@needs_bash
def test_triage_bug_label_dispatches_auto_fix_for_that_issue(run_handoff):
    result, calls = run_handoff("p2,bug,tests")
    assert result.returncode == 0
    assert (
        "workflow run claude.yml --repo amd/gaia --ref main -f issue_number=42" in calls
    )


@needs_bash
@pytest.mark.parametrize("labels", ["", "enhancement", "bugfix,debug"])
def test_no_bug_label_dispatches_nothing(run_handoff, labels):
    result, calls = run_handoff(labels)
    assert result.returncode == 0
    assert "workflow run" not in calls


def _open_pr_mention(number):
    return {
        "event": "cross-referenced",
        "actor": {"login": "maint"},
        "source": {
            "issue": {
                "number": number,
                "state": "open",
                "html_url": f"https://github.com/amd/gaia/pull/{number}",
                "user": {"login": "maint"},
                "author_association": "MEMBER",
                "pull_request": {"merged_at": None},
            }
        },
    }


@needs_bash
def test_an_existing_fix_skips_the_run_and_says_so_on_the_issue(run_step, tmp_path):
    result, summary, outputs = run_step(
        "Skip if the issue already has a fix", timeline=[_open_pr_mention(77)]
    )
    assert result.returncode == 0, result.stderr
    assert "fix=PR #77 by @maint is open" in outputs
    assert "did not run" in summary
    log = (tmp_path / "gh.log").read_text(encoding="utf-8")
    assert "issue comment 42 --repo amd/gaia" in log
    assert "PR #77 by @maint is open and mentions this issue" in log
    assert "re-add" not in log


@needs_bash
def test_a_skip_already_said_on_the_issue_is_not_said_again(run_step, tmp_path):
    said = {
        "user": {"login": "github-actions[bot]"},
        "body": "<!-- autofix-deferred: PR #77 by @maint is open and mentions it -->",
    }
    result, _, outputs = run_step(
        "Skip if the issue already has a fix",
        timeline=[_open_pr_mention(77)],
        comments=[[said]],
    )
    assert result.returncode == 0, result.stderr
    assert "fix=PR #77" in outputs
    assert "issue comment" not in (tmp_path / "gh.log").read_text(encoding="utf-8")


@needs_bash
def test_no_existing_fix_lets_the_run_start(run_step):
    result, _, outputs = run_step("Skip if the issue already has a fix")
    assert result.returncode == 0, result.stderr
    assert outputs.strip() == "fix="


@needs_bash
def test_a_failing_lookup_stops_the_run_before_it_can_push(run_step):
    result, _, _ = run_step("Skip if the issue already has a fix", fail_gh=True)
    assert result.returncode != 0


def test_publish_rechecks_with_the_same_lookup(job, publish):
    assert (
        "util/autofix_existing_fix.py"
        in step(job, "Skip if the issue already has a fix")["run"]
    )
    recheck = step(publish, "Re-check for a fix that landed meanwhile")
    assert "util/autofix_existing_fix.py" in recheck["run"]
    assert (
        step(publish, "Push the branch and open the PR")["if"]
        == "steps.recheck.outputs.fix == ''"
    )


@needs_bash
def test_a_dropped_fix_says_on_the_issue_what_it_deferred_to(publish, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    log, output = tmp_path / "gh.log", tmp_path / "output"
    result = subprocess.run(
        [
            "bash",
            "-e",
            "-c",
            step(publish, "Re-check for a fix that landed meanwhile")["run"],
        ],
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "GH_LOG": str(log),
            "FAKE_ISSUE": '{"state": "closed"}',
            "FAKE_TIMELINE": "[[]]",
            "ISSUE_NUMBER": "42",
            "REPO": "amd/gaia",
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        },
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "fix=the issue is closed" in output.read_text(encoding="utf-8")
    calls = log.read_text(encoding="utf-8")
    assert "issue comment 42 --repo amd/gaia" in calls
    assert "this issue was closed meanwhile, so no PR was opened" in calls


def test_a_stalled_fix_is_handed_to_a_maintainer(job):
    notify = step(job, "Notify on auto-fix failure")
    assert notify["if"] == (
        "(failure() || steps.outcome.outputs.outcome == 'FAILED')"
        " && steps.exfil.outputs.flagged != 'true'"
    )
    assert step(job, "Check the auto-fix outcome")["id"] == "outcome"
    assert job["permissions"]["issues"] == "write"


@needs_bash
def test_the_outcome_is_published_for_the_notice(run_step):
    _, _, outputs = run_step("Check the auto-fix outcome", "Outcome: FAILED\nlint\n")
    assert "outcome=FAILED" in outputs


@pytest.fixture
def run_notify(job, tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    (bin_dir / "gh").write_text(
        '#!/bin/sh\necho "$*" >> "$CALLS"\n'
        'case "$1 $2" in "label create"|"issue edit") exit "$LABEL_EXIT";; esac\n',
        encoding="utf-8",
    )
    (bin_dir / "gh").chmod(0o755)

    def run(
        exec_file,
        outcome,
        label_fails=False,
        failure_kind="agent",
        failure_subtype="success",
        claude_outcome="success",
    ):
        env = {
            **os.environ,
            "LABEL_EXIT": "1" if label_fails else "0",
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "CALLS": str(calls),
            "ISSUE_NUMBER": "42",
            "REPO": "amd/gaia",
            "EXEC_FILE": exec_file,
            "OUTCOME": outcome,
            "CLAUDE_OUTCOME": claude_outcome,
            "FAILURE_KIND": failure_kind,
            "FAILURE_SUBTYPE": failure_subtype,
        }
        result = subprocess.run(
            ["bash", "-e", "-c", step(job, "Notify on auto-fix failure")["run"]],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return result, calls.read_text(encoding="utf-8") if calls.exists() else ""

    return run


@needs_bash
@pytest.mark.parametrize("outcome, comments", [("", True), ("FAILED", False)])
def test_a_stalled_fix_gets_needs_human(run_notify, outcome, comments):
    result, calls = run_notify("/tmp/exec.json", outcome)
    assert result.returncode == 0, result.stderr
    assert "issue edit 42 --repo amd/gaia --add-label needs-human" in calls
    assert ("issue comment 42" in calls) is comments


@needs_bash
@pytest.mark.parametrize("outcome, comments", [("", True), ("FAILED", False)])
def test_a_failed_label_still_comments_and_fails_loudly(run_notify, outcome, comments):
    result, calls = run_notify("/tmp/exec.json", outcome, label_fails=True)
    assert result.returncode != 0
    assert "::error title=needs-human label failed::" in result.stdout
    assert ("issue comment 42" in calls) is comments
    if comments:
        assert "could not be added" in calls


@needs_bash
def test_an_abort_before_claude_ran_stays_silent(run_notify):
    result, calls = run_notify("", "")
    assert result.returncode == 0
    assert calls == ""


@needs_bash
def test_an_infrastructure_stop_stays_silent_on_the_issue(run_notify):
    result, calls = run_notify(
        "/tmp/exec.json", "", failure_kind="infra", failure_subtype="error_max_turns"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ""
    assert "infrastructure" in result.stdout
    assert "error_max_turns" in result.stdout


@needs_bash
@pytest.mark.parametrize("outcome", ["B", "C"])
def test_a_recorded_decision_is_not_reported_as_a_failure(run_notify, outcome):
    result, calls = run_notify(
        "/tmp/exec.json",
        outcome,
        failure_kind="infra",
        failure_subtype="error_max_turns",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == ""
    assert "Auto-fix failed" not in result.stdout


@needs_bash
def test_a_recorded_fix_still_gets_its_label_on_an_infrastructure_stop(run_notify):
    # A is finished work stranded behind the stop: no comment, but the label
    # stays so a maintainer picks the fix up instead of it vanishing.
    result, calls = run_notify(
        "/tmp/exec.json",
        "A",
        failure_kind="infra",
        failure_subtype="error_during_execution",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "issue edit 42 --repo amd/gaia --add-label needs-human" in calls
    assert "issue comment 42" not in calls
    assert "infrastructure" in result.stdout


@needs_bash
def test_a_recorded_fix_with_a_failed_later_step_still_notifies(run_notify):
    # The B|C early exit does not cover A: a packaging failure after a committed
    # fix must still label and comment rather than vanish.
    result, calls = run_notify("/tmp/exec.json", "A")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "issue edit 42 --repo amd/gaia --add-label needs-human" in calls
    assert "issue comment 42" in calls


@needs_bash
@pytest.mark.parametrize("outcome", ["A", "B", "C"])
def test_a_decision_is_silent_only_when_the_claude_step_succeeded(run_notify, outcome):
    # A committed fix followed by a turn-limit stop never reaches publish, so
    # the issue must still be labelled and told, not left with a quiet A.
    result, calls = run_notify("/tmp/exec.json", outcome, claude_outcome="failure")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "issue edit 42 --repo amd/gaia --add-label needs-human" in calls
    assert "issue comment 42" in calls


def test_the_notice_reads_the_classification_from_the_outcome_step(job):
    notify = step(job, "Notify on auto-fix failure")
    assert notify["env"]["FAILURE_KIND"] == "${{ steps.outcome.outputs.failure_kind }}"
    assert (
        notify["env"]["FAILURE_SUBTYPE"]
        == "${{ steps.outcome.outputs.failure_subtype }}"
    )


def test_a_second_start_queues_instead_of_cancelling(job):
    assert job["concurrency"]["cancel-in-progress"] is False
    # The template's own `labeled` event starts the run; `opened` would be a second one.
    assert "'opened'" not in job["if"]
    assert "github.event.label.name == 'bug'" in job["if"]


# --- Claude ends a run with the outcome in its reply but no file (#8186, #8226) ---

sys.path.insert(0, str(ROOT / "util"))
import autofix_outcome  # noqa: E402  pylint: disable=wrong-import-position


def transcript(*texts, result=None):
    msgs = [{"type": "system", "subtype": "init"}]
    msgs += [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}}
        for t in texts
    ]
    msgs.append({"type": "result", "subtype": "success", "result": result})
    return json.dumps(msgs)


def test_every_stop_in_the_prompt_writes_the_outcome_first(job):
    text = prompt(job)
    assert "last action on every path is writing `/tmp/autofix-outcome.md`" in text
    assert "Then stop." not in text
    assert "- Exit." not in text
    assert "Exit without an issue" not in text
    assert "`Outcome: FAILED`), then stop" in text
    assert "`Outcome: A`), then stop" in text
    assert "`Outcome: C`, no details), then stop" in text


@pytest.mark.parametrize(
    "line",
    ["Outcome: C", "**Outcome: C**", "> Outcome: C", "`Outcome: C`", "Outcome: C."],
)
def test_a_stated_outcome_is_recovered_however_it_is_marked_up(line):
    texts = autofix_outcome.replies(
        transcript(f"Done.\n\n{line}\n**An LLM-behaviour issue.**")
    )
    assert (
        autofix_outcome.stated_outcome(texts) == "Outcome: C\nAn LLM-behaviour issue.\n"
    )


def test_the_newest_outcome_wins():
    texts = autofix_outcome.replies(
        transcript(
            "Plan: Outcome: A if it reproduces.\nOutcome: A\nmaybe",
            result="Outcome: C\nfeature",
        )
    )
    assert autofix_outcome.stated_outcome(texts).startswith("Outcome: C\n")


@pytest.mark.parametrize(
    "text",
    [
        "The outcome is C.",
        "Outcome: D\nnope",
        "Outcome: A and B",
        "I would pick Outcome: C",
    ],
)
def test_no_outcome_is_invented(text):
    assert (
        autofix_outcome.stated_outcome(autofix_outcome.replies(transcript(text)))
        is None
    )


def test_an_outcome_without_a_reason_still_says_so():
    out = autofix_outcome.stated_outcome(["Outcome: B"])
    assert out.startswith("Outcome: B\n") and "no reason" in out


def test_one_message_per_line_transcripts_are_read():
    raw = "\n".join(
        json.dumps(m) for m in json.loads(transcript("x", result="Outcome: C\nwhy"))
    )
    assert (
        autofix_outcome.stated_outcome(autofix_outcome.replies(raw))
        == "Outcome: C\nwhy\n"
    )


def test_no_outcome_puts_the_last_reply_in_the_summary(tmp_path):
    exec_file, outcome, summary = (tmp_path / n for n in ("exec.json", "o.md", "s.md"))
    exec_file.write_text(
        transcript("::error::looked", result="I could not reproduce it.")
    )
    rc = autofix_outcome.main(["x", str(exec_file), str(outcome), str(summary)])
    assert rc == 0 and not outcome.exists()
    assert "> I could not reproduce it." in summary.read_text(encoding="utf-8")


def result_transcript(subtype, is_error, text="", usage=None):
    msgs = [
        {
            "type": "assistant",
            "message": {"content": [{"type": "text", "text": "working"}]},
        }
    ]
    msgs.append(
        {
            "type": "result",
            "subtype": subtype,
            "is_error": is_error,
            "result": text,
            "modelUsage": usage or {},
            "total_cost_usd": 0 if usage is None else 1.5,
        }
    )
    return json.dumps(msgs)


@pytest.mark.parametrize(
    "raw, expected",
    [
        (result_transcript("success", False, "Looked around."), ("agent", "success")),
        # The agent ran out of road, not the harness: still the agent's stop.
        (
            result_transcript("error_max_turns", True, "", {"m": {}}),
            ("agent", "error_max_turns"),
        ),
        (
            result_transcript("error_during_execution", True, "", {"m": {}}),
            ("infra", "error_during_execution"),
        ),
        # Refused before reaching a model: an error result with a success subtype.
        (result_transcript("success", True, ""), ("infra", "success")),
        # Cut off before the CLI wrote any result record.
        (
            json.dumps(
                [
                    {
                        "type": "assistant",
                        "message": {"content": [{"type": "text", "text": "working"}]},
                    }
                ]
            ),
            ("infra", "no_result"),
        ),
    ],
)
def test_the_final_result_classifies_the_stop(raw, expected):
    assert autofix_outcome.classify_transcript(raw) == expected


def test_the_classify_command_prints_only_the_classification(tmp_path, capsys):
    exec_file = tmp_path / "exec.json"
    exec_file.write_text(
        result_transcript("error_during_execution", True, "", {"m": {}})
    )
    assert autofix_outcome.main(["x", "classify", str(exec_file)]) == 0
    assert capsys.readouterr().out == "infra error_during_execution\n"


@needs_bash
def test_an_infrastructure_stop_is_classified_by_the_outcome_check(run_step, tmp_path):
    exec_file = tmp_path / "exec.json"
    exec_file.write_text(
        result_transcript("error_during_execution", True, "still working", {"m": {}})
    )
    result, _, outputs = run_step(
        "Check the auto-fix outcome", exec_file=str(exec_file)
    )
    assert result.returncode == 1
    assert "failure_kind=infra" in outputs
    assert "failure_subtype=error_during_execution" in outputs


@needs_bash
def test_a_clean_stop_with_no_outcome_is_classified_as_the_agents(run_step, tmp_path):
    exec_file = tmp_path / "exec.json"
    exec_file.write_text(result_transcript("success", False, "Nothing to do."))
    result, _, outputs = run_step(
        "Check the auto-fix outcome", exec_file=str(exec_file)
    )
    assert result.returncode == 1
    assert "failure_kind=agent" in outputs
    assert "failure_subtype=success" in outputs


@needs_bash
def test_a_decline_stated_before_the_turn_ceiling_is_recovered(run_step, tmp_path):
    exec_file = tmp_path / "exec.json"
    msgs = [
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "text", "text": "Outcome: C\nA feature request."}]
            },
        },
        {
            "type": "result",
            "subtype": "error_max_turns",
            "is_error": True,
            "result": "",
            "modelUsage": {"m": {}},
            "total_cost_usd": 1.5,
        },
    ]
    exec_file.write_text(json.dumps(msgs))
    result, summary, outputs = run_step(
        "Check the auto-fix outcome", exec_file=str(exec_file)
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "outcome=C" in outputs
    assert "A feature request." in summary


def test_an_unreadable_transcript_writes_nothing(tmp_path):
    exec_file = tmp_path / "exec.json"
    exec_file.write_text("{not json")
    out = tmp_path / "o.md"
    assert (
        autofix_outcome.main(["x", str(exec_file), str(out), str(tmp_path / "s.md")])
        == 0
    )
    assert not out.exists()


@needs_bash
def test_a_decline_stated_only_in_the_reply_passes(run_check, tmp_path):
    exec_file = tmp_path / "exec.json"
    exec_file.write_text(
        transcript(result="Outcome: C\n::error::LLM behaviour, not a code bug.")
    )
    result, summary = run_check(None, exec_file=str(exec_file))
    assert result.returncode == 0
    assert "LLM behaviour" in summary
    assert "::error::LLM" not in result.stdout


@needs_bash
def test_a_reply_with_no_outcome_still_fails_and_shows_the_reply(run_check, tmp_path):
    exec_file = tmp_path / "exec.json"
    exec_file.write_text(transcript(result="Looked around, nothing to do."))
    result, summary = run_check(None, exec_file=str(exec_file))
    assert result.returncode == 1
    assert "without writing" in result.stdout
    assert "nothing to do" in summary


@needs_bash
def test_an_open_pr_is_not_taken_as_an_outcome(run_check):
    result, _ = run_check(None, open_pr="77")
    assert result.returncode == 1
    assert "without an outcome" in result.stdout


@needs_bash
def test_a_fix_stated_only_in_the_reply_goes_to_packaging(run_step, tmp_path):
    exec_file = tmp_path / "exec.json"
    exec_file.write_text(transcript(result="Outcome: A\nCommitted the fix."))
    result, _, outputs = run_step(
        "Check the auto-fix outcome", exec_file=str(exec_file)
    )
    assert result.returncode == 0
    assert "outcome=A" in outputs


# --- the agent never holds a write token; the job that does runs no LLM -----------


@pytest.fixture(scope="module")
def jobs():
    return yaml.safe_load(CLAUDE_YML.read_text(encoding="utf-8"))["jobs"]


def uses_claude(s):
    return "claude-code-action" in s.get("uses", "")


def test_no_job_hands_claude_a_contents_write_token(jobs):
    for name, j in jobs.items():
        if any(uses_claude(s) for s in j.get("steps", [])):
            assert j.get("permissions", {}).get("contents") != "write", name


def test_the_agent_job_is_read_only_and_keeps_no_checkout_credential(job):
    assert job["permissions"]["contents"] == "read"
    assert job["permissions"]["pull-requests"] == "read"
    assert step(job, "Checkout repository")["with"]["persist-credentials"] is False


def test_the_base_is_recorded_before_claude_runs(job):
    names = [s.get("id") for s in job["steps"]]
    assert names.index("base") < names.index("claude")
    assert "steps.base.outputs.sha" in step(job, "Package the fix")["env"]["BASE_SHA"]


def test_the_prompt_never_asks_the_agent_to_push_or_open_the_pr(job):
    text = prompt(job)
    assert "git push origin" not in text
    assert "gh pr create \\" not in text
    assert "do NOT push or run `gh pr create`" in text
    for name in ("pr-title.txt", "pr-body.md", "issue-comment.md"):
        assert f"/tmp/autofix/{name}" in text
    assert "/tmp/autofix/draft" not in text


def test_packaging_reads_what_the_prompt_writes(job):
    assert "--meta-dir /tmp/autofix" in step(job, "Package the fix")["run"]


@pytest.fixture(scope="module")
def publish(jobs):
    return jobs["auto-fix-publish"]


def test_publish_runs_only_after_a_fix_and_runs_no_llm(publish):
    assert publish["needs"] == "auto-fix"
    assert publish["if"] == "success() && needs.auto-fix.outputs.outcome == 'A'"
    assert not any(uses_claude(s) for s in publish["steps"])
    assert publish["permissions"]["contents"] == "write"


def test_publish_checks_out_main_and_never_the_fix(publish):
    checkout = step(publish, "Checkout main")
    assert checkout["with"]["ref"] == "main"
    for s in publish["steps"]:
        run = s.get("run", "")
        assert "git checkout" not in run and "git switch" not in run, s["name"]
        assert "pip install" not in run and "pytest" not in run, s["name"]


def test_publish_checks_the_fix_before_pushing(publish):
    names = [s["name"] for s in publish["steps"]]
    assert names.index("Check the fix") < names.index("Push the branch and open the PR")
    assert "autofix_publish.py verify" in step(publish, "Check the fix")["run"]
    assert "--main-ref origin/main" in step(publish, "Check the fix")["run"]


def test_publish_failure_is_handed_to_a_maintainer(publish):
    assert step(publish, "Notify on publish failure")["if"] == "failure()"


FAKE_GH_PUBLISH = """#!/bin/sh
echo "$*" >> "$GH_LOG"
case "$1 $2" in
  "pr list")
    case "$*" in
      *"--state closed"*) printf "%s" "$FAKE_CLOSED_PR" ;;
      *) printf "%s" "$FAKE_PR" ;;
    esac ;;
  "pr create") echo "https://github.com/amd/gaia/pull/901" ;;
  "issue comment")
    while [ $# -gt 0 ]; do
      [ "$1" = "--body-file" ] && cp "$2" "$COMMENT_OUT"
      shift
    done ;;
esac
"""


@pytest.fixture
def run_publish(publish, tmp_path):
    """Run the push-and-PR step against a real local remote and a stand-in gh."""

    def git(cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()

    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    repo = tmp_path / "repo"
    git(tmp_path, "clone", "-q", str(remote), str(repo))
    for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
        git(repo, "config", key, value)
    (repo / "a.py").write_text("a = 1\n", encoding="utf-8")
    git(repo, "add", "a.py")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", "autofix/issue-42")
    (repo / "a.py").write_text("a = 2\n", encoding="utf-8")
    git(repo, "commit", "-qam", "fix")
    git(repo, "checkout", "-q", "main")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH_PUBLISH, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    fix = tmp_path / "fix"
    fix.mkdir()
    log, comment = tmp_path / "gh.log", tmp_path / "comment.md"

    def run(open_pr="", closed_pr=""):
        for name, value in (
            ("pr-title.txt", "fix(app): guard a\n"),
            ("pr-body.md", "Fixes it.\n\nCloses #42\n"),
            ("issue-comment.md", "**What was fixed:** a.\n"),
        ):
            (fix / name).write_text(value, encoding="utf-8")
        env = {
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "FAKE_PR": open_pr,
            "FAKE_CLOSED_PR": closed_pr,
            "GH_LOG": str(log),
            "COMMENT_OUT": str(comment),
            "ISSUE_NUMBER": "42",
            "REPO": "amd/gaia",
            "FIX_DIR": str(fix),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
        }
        result = subprocess.run(
            [
                "bash",
                "-e",
                "-c",
                step(publish, "Push the branch and open the PR")["run"],
            ],
            env=env,
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        pushed = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "refs/heads/autofix/issue-42"],
            cwd=remote,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        calls = log.read_text(encoding="utf-8") if log.exists() else ""
        posted = comment.read_text(encoding="utf-8") if comment.exists() else ""
        return result, pushed, calls, posted

    return run


@needs_bash
def test_publish_pushes_opens_the_pr_and_links_it_on_the_issue(run_publish):
    result, pushed, calls, posted = run_publish()
    assert result.returncode == 0, result.stderr
    assert pushed
    create = next(line for line in calls.splitlines() if line.startswith("pr create"))
    assert "--head autofix/issue-42" in create and "--base main" in create
    assert "--label bug" in create
    assert "--draft" not in create
    assert posted.startswith(
        "A fix is ready for review in PR #901.\n\n**What was fixed:**"
    )
    assert posted.rstrip().endswith("<!-- gaia-fix-pr: 901 -->")


@needs_bash
def test_publish_pushes_nothing_when_a_fix_pr_opened_meanwhile(run_publish):
    result, pushed, calls, _ = run_publish(open_pr="55")
    assert result.returncode == 0
    assert not pushed
    assert "pr create" not in calls
    assert "#55" in result.stdout


@needs_bash
def test_publish_rerun_after_a_failed_pr_create_opens_the_pr(run_publish, tmp_path):
    subprocess.run(
        ["git", "push", "-q", "origin", "autofix/issue-42"],
        cwd=tmp_path / "repo",
        check=True,
        capture_output=True,
    )
    result, pushed, calls, _ = run_publish()
    assert result.returncode == 0, result.stderr
    assert pushed
    assert "pr create" in calls


@needs_bash
def test_publish_names_a_leftover_branch_instead_of_a_bare_push_failure(
    run_publish, tmp_path
):
    # A different commit on origin's branch, e.g. from an earlier, closed fix PR.
    subprocess.run(
        ["git", "push", "-q", "origin", "main:refs/heads/autofix/issue-42"],
        cwd=tmp_path / "repo",
        check=True,
        capture_output=True,
    )
    result, _, calls, _ = run_publish()
    assert result.returncode == 1
    assert "already on origin" in result.stdout
    assert "pr create" not in calls


@needs_bash
def test_publish_rerun_never_reopens_a_closed_fix(run_publish, tmp_path):
    subprocess.run(
        ["git", "push", "-q", "origin", "autofix/issue-42"],
        cwd=tmp_path / "repo",
        check=True,
        capture_output=True,
    )
    result, _, calls, _ = run_publish(closed_pr="88")
    assert result.returncode == 1
    assert "#88" in result.stdout and "not reopened" in result.stdout
    assert "pr create" not in calls


# --- Claude commits a fix but forgets the outcome file ---------------------------


@pytest.fixture
def fix_repo(tmp_path):
    """A scratch repo; ``branch=True`` adds a committed autofix/issue-42 branch."""

    def make(branch=True, title=True):
        repo = tmp_path / "scratch"
        repo.mkdir()
        run = lambda *a: subprocess.run(  # noqa: E731
            ["git", *a], cwd=repo, check=True, capture_output=True
        )
        run("init", "-q", "-b", "main")
        run(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@x",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "base",
        )
        if branch:
            run("branch", "autofix/issue-42")
        if title:
            (tmp_path / "handover").mkdir()
            (tmp_path / "handover" / "pr-title.txt").write_text(
                "fix(x): y\n", encoding="utf-8"
            )
        return repo

    return make


@needs_bash
def test_a_committed_fix_without_an_outcome_file_is_outcome_a(run_step, fix_repo):
    result, summary, outputs = run_step("Check the auto-fix outcome", cwd=fix_repo())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "outcome=A" in outputs
    assert "no outcome file" in summary


@needs_bash
@pytest.mark.parametrize("branch, title", [(False, True), (True, False)])
def test_half_a_handover_is_not_taken_as_a_fix(run_step, fix_repo, branch, title):
    repo = fix_repo(branch=branch, title=title)
    result, _, outputs = run_step("Check the auto-fix outcome", cwd=repo)
    assert result.returncode == 1
    assert "without an outcome" in result.stdout
    assert "outcome=A" not in outputs


@needs_bash
def test_a_stated_outcome_beats_a_leftover_branch(run_step, fix_repo):
    result, _, outputs = run_step(
        "Check the auto-fix outcome", "Outcome: C\nDuplicate.\n", cwd=fix_repo()
    )
    assert result.returncode == 0
    assert "outcome=C" in outputs
