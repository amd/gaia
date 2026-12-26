# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Guards the PR-review posting and outage-reporting contract in .github/workflows/.

Two failure modes, one file. Claude WRITES its review to a file and a workflow step
POSTS it: when the model was asked to run `gh pr comment` itself, a skipped final tool
call published nothing while the job stayed green — 50 PRs merged unreviewed before
anyone noticed. And when the review bot never reaches a model at all (spend cap,
rejected credential, install crash), the lane must say THAT rather than rendering like
a review that ran and failed — days went into telling those apart by hand (#4080).
These tests fail if either arrangement is reintroduced.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
REVIEW_JOBS = ("pr-review", "pr-rereview")
FILE_POSTING_JOBS = (*REVIEW_JOBS, "issue-handler")

# Verbatim from the failing `pr-review / run` lanes of PRs #4119 and #4120: the CLI
# returned in ~0.4s having billed nothing, so no model ever saw the diff.
OUTAGE_RESULT = {
    "type": "result",
    "subtype": "success",
    "is_error": True,
    "duration_ms": 394,
    "num_turns": 1,
    "total_cost_usd": 0,
    "permission_denials_count": 0,
    "modelUsage": {},
}

# `gh pr comment N --body-file X` / `gh issue comment ...` — the executable posting
# form. A bare "do NOT run `gh pr comment`" prohibition has no --body-file and is fine.
POSTING_CMD = re.compile(r"gh\s+(?:pr|issue)\s+comment\b[^\n]*--body-file")


def _load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def claude():
    return _load("claude.yml")


@pytest.fixture(scope="module")
def runner():
    return _load("claude-run.yml")


@pytest.mark.parametrize(
    "job,require",
    [("pr-review", True), ("pr-rereview", False), ("issue-handler", False)],
)
def test_review_jobs_delegate_posting_to_the_workflow(claude, job, require):
    """Both review jobs hand a file to claude-run.yml instead of posting inline."""
    with_ = claude["jobs"][job]["with"]
    assert with_.get("comment_file"), f"{job} must set comment_file"
    # pr-review: a review is mandatory, so no file is a failure. pr-rereview:
    # REVIEW.md makes silence correct, so no file is a legitimate no-op.
    assert with_.get("require_comment", False) is require


@pytest.mark.parametrize("job", FILE_POSTING_JOBS)
def test_review_prompts_never_tell_the_model_to_post(claude, job):
    """The model must not be handed a posting command — that path fails silently."""
    prompt = claude["jobs"][job]["with"]["prompt"]
    found = POSTING_CMD.search(prompt)
    assert found is None, (
        f"{job}'s prompt tells the model to post: {found.group(0)!r}. "
        "Posting belongs to claude-run.yml's 'Post Claude's comment' step; "
        "a model-issued post is invisible when it doesn't happen."
    )


def test_review_depth_and_delta(claude):
    jobs = claude["jobs"]
    assert "--effort high" in jobs["pr-review"]["with"]["claude_args"]
    for job in REVIEW_JOBS:
        assert "counterexample check" in jobs[job]["with"]["prompt"]
    prompt = jobs["pr-rereview"]["with"]["prompt"]
    assert "reviewed-sha" in prompt and "ancestor of HEAD" in prompt
    assert "full PR diff" in prompt


def test_runner_posts_and_is_gated_on_comment_file(runner):
    steps = runner["jobs"]["run"]["steps"]
    post = next((s for s in steps if s.get("name") == "Post Claude's comment"), None)
    assert post is not None, "claude-run.yml lost its posting step"
    assert "inputs.comment_file != ''" in post["if"], (
        "posting must be gated on comment_file so callers that still post inline "
        "(pr-comment, issue-triage) don't double-post"
    )
    assert POSTING_CMD.search(post["run"]), "posting step no longer posts anything"


def test_runner_declares_the_posting_inputs(runner):
    inputs = runner[True]["workflow_call"]["inputs"]  # PyYAML reads `on:` as True
    assert inputs["comment_file"]["default"] == ""
    assert inputs["require_comment"]["default"] is False


# --- "the bot never ran" must not render like "the bot reviewed and failed" ---


def _working_bash():
    """Resolve a bash that can actually run a script.

    CreateProcess searches System32 before PATH, and on Windows that is the WSL
    shim, which errors out when no distro is installed. Probe instead of assuming.
    """
    found = shutil.which("bash")
    if not found or not shutil.which("jq"):
        return None
    try:
        probe = subprocess.run(
            [found, "-c", "echo ok"], capture_output=True, text=True, timeout=30
        )
    except OSError:
        return None
    return found if probe.stdout.strip() == "ok" else None


BASH = _working_bash()
needs_shell = pytest.mark.skipif(
    BASH is None, reason="needs a working bash + jq (both present on the GitHub runner)"
)


def _step(runner, predicate):
    return next(
        (s for s in runner["jobs"]["run"]["steps"] if predicate(s.get("name") or "")),
        None,
    )


@pytest.fixture(scope="module")
def classify(runner):
    step = next(s for s in runner["jobs"]["run"]["steps"] if s.get("id") == "harness")
    return step


def test_the_run_is_classified_from_the_artifact_not_the_step_outcome(classify):
    """continue-on-error masks the outcome, so only execution_file can be trusted."""
    exec_file = classify["env"]["EXEC_FILE"]
    assert "steps.a1.outputs.execution_file" in exec_file
    assert (
        "steps.a2.outputs.execution_file" in exec_file
    ), "must cover the retry attempt"


def test_the_outage_verdict_keys_on_usage_not_on_wording(classify):
    """The rejection text moves (reset date, U+00B7, often absent); the numbers don't."""
    body = classify["run"]
    assert "modelUsage" in body and "total_cost_usd" in body and "is_error" in body
    # A pattern match on the refusal text must never be what decides "outage".
    verdict = body.split("status=$(")[1].split("')")[0]
    for wording in ("weekly", "limit", "quota", "spend"):
        assert wording not in verdict.lower(), (
            f"the status expression matches on {wording!r} — key on the measurable "
            "facts, not the rejection wording (#4080)"
        )


@pytest.mark.parametrize(
    "status,needle",
    [
        ("not_started", "never reached a model"),
        ("no_output", "crashed before starting"),
    ],
)
def test_each_outage_gets_its_own_named_failing_step(runner, status, needle):
    """The step NAME is what a reader sees in the checks list — the cause lives there."""
    step = _step(runner, lambda n: needle in n)
    assert step is not None, f"no step names the {status} outage"
    assert f"status == '{status}'" in step["if"]
    assert step.get("continue-on-error") is None, "the red must stay red"
    assert "exit 1" in step["run"], "an outage on a require_comment lane must fail"
    assert "NEVER RAN" in step["run"], "say the review never ran, not that it failed"


def test_every_verdict_has_exactly_one_named_step(runner):
    """Four verdicts, four names — a shared step would bury the cause in a log line."""
    named = {
        status: [
            s
            for s in runner["jobs"]["run"]["steps"]
            if f"status == '{status}'" in (s.get("if") or "")
        ]
        for status in ("ok", "errored", "not_started", "no_output")
    }
    assert {k: len(v) for k, v in named.items()} == dict.fromkeys(named, 1), named
    # An error that DID reach the model is a real finding, not an outage — saying
    # "never ran" there would swap the two disguises rather than remove them.
    errored = named["errored"][0]["run"]
    assert "NEVER RAN" not in errored
    assert "REACHED the model" in errored


def test_the_install_crash_is_only_blamed_when_there_is_no_log(runner):
    """#4119's disguise: a spend cap reported as 'the action crashed (ENOENT flake)'."""
    for step in runner["jobs"]["run"]["steps"]:
        if "ENOENT" not in (step.get("run") or ""):
            continue
        assert "no_output" in step["if"], (
            f"step {step.get('name')!r} blames an install crash without having "
            "established that no execution log exists"
        )


def test_the_no_log_verdict_does_not_commit_to_a_single_cause(runner):
    """A GitHub API rate limit dies before the CLI too — identical empty-log signature."""
    step = _step(runner, lambda n: "crashed before starting" in n)
    body = step["run"]
    assert "rate limit" in body.lower(), (
        "the no-log message names only ENOENT; a GitHub API rate limit produces an "
        "identical empty-log signature and would send the reader to the wrong fix"
    )


def test_posting_defers_to_the_named_outage_step(runner):
    """One cause, one failure — not the generic 'no review' error on top of it."""
    post = _step(runner, lambda n: n == "Post Claude's comment")
    assert "not_started|no_output" in post["run"]
    assert post["env"]["HARNESS_STATUS"] == "${{ steps.harness.outputs.status }}"


def _run_verdict_body(runner, step, tmp_path, extra_env):
    """Execute a named verdict step body with the job env it relies on."""
    script = tmp_path / "verdict.sh"
    script.write_text(step["run"], encoding="utf-8", newline="\n")
    env = {
        "PATH": os.environ["PATH"],
        "QUOTA_RE": runner["jobs"]["run"]["env"]["QUOTA_RE"],
        "TURNS": "1",
        "COST": "0",
        "MODELS": "claude-opus-5",
        "DETAIL": "",
        "KIND": "review",
        "TARGET": "PR #1",
        "RUN_URL": "https://example.invalid/run",
    }
    env.update(extra_env)
    env = {key: value for key, value in env.items() if value is not None}
    return subprocess.run(
        [BASH, script.as_posix()], env=env, capture_output=True, text=True, check=False
    )


@needs_shell
def test_not_started_fails_every_caller_regardless_of_require_comment(
    runner, claude, tmp_path
):
    """Never-started is a harness outage on every lane, not legitimate silence.

    pr-review passes require_comment true and the other claude-run.yml
    callers pass false or omit it. The old gate let those lanes warn and
    exit 0 on the same refusal payload, so a green check did not mean
    the model ran.
    """
    caller_values = {
        str(job["with"].get("require_comment", False)).lower()
        for job in claude["jobs"].values()
        if job.get("uses") == "./.github/workflows/claude-run.yml"
    }
    assert caller_values == {"true", "false"}
    step = _step(runner, lambda n: "never reached a model" in n)
    for value in sorted(caller_values):
        proc = _run_verdict_body(runner, step, tmp_path, {"REQUIRE_COMMENT": value})
        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert "::error" in proc.stdout
        assert "NEVER RAN" in proc.stdout
    assert "REQUIRE_COMMENT" not in step.get("env", {})
    assert "REQUIRE_COMMENT" not in step["run"]


@needs_shell
@pytest.mark.parametrize("require_comment", ["true", "false"])
def test_no_output_fails_every_lane(runner, tmp_path, require_comment):
    """A re-review that never ran went green for 3.5 days of fork PRs (#8570)."""
    step = _step(runner, lambda n: "crashed before starting" in n)
    proc = _run_verdict_body(
        runner, step, tmp_path, {"REQUIRE_COMMENT": require_comment}
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "::error" in proc.stdout
    assert "REQUIRE_COMMENT" not in step["run"]


@needs_shell
def test_no_output_names_a_spent_api_budget(runner, tmp_path):
    step = _step(runner, lambda n: "crashed before starting" in n)
    proc = _run_verdict_body(
        runner, step, tmp_path, {"RATE_LIMITED": "true", "RESET": "14:05:00"}
    )
    assert proc.returncode == 1
    assert "GitHub API budget was spent" in proc.stdout
    assert "14:05:00" in proc.stdout
    assert "ENOENT" not in proc.stdout


# --- A GitHub API rate limit is waited out, not retried into (#8570) ---------------

FAKE_GH_LIMITS = """#!/bin/sh
echo "$*" >> "$GH_LOG"
case "$1 $2" in
  "api graphql") printf "%s" "$FAKE_ISSUE" ;;
  "api --paginate") printf "%s" "$FAKE_COMMENTS" ;;
  "api rate_limit") [ -n "$FAKE_RATE_FAIL" ] && exit 1; printf "%s" "$FAKE_RESET" ;;
  "api repos/"*) printf "%s" "$FAKE_PERMISSION" ;;
  "pr comment"|"issue comment")
    n=$(cat "$TRIES" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$TRIES"
    if [ "$n" -le "$FAKE_LIMITED_TRIES" ]; then
      echo "$FAKE_POST_ERROR" >&2; exit 1
    fi ;;
esac
"""


def _run_with_fake_gh(step, tmp_path, extra_env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in (
        ("gh", FAKE_GH_LIMITS),
        ("sleep", '#!/bin/sh\necho "$1" >> "$SLEEPS"\n'),
    ):
        (bin_dir / name).write_text(body, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8", newline="\n")
    out = tmp_path / "gh_output"
    out.write_text("", encoding="utf-8")
    step_env = {k: v for k, v in step.get("env", {}).items() if "${{" not in str(v)}
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GH_LOG": str(tmp_path / "gh.log"),
        "TRIES": str(tmp_path / "tries"),
        "SLEEPS": str(tmp_path / "sleeps"),
        "GITHUB_OUTPUT": str(out),
        "FAKE_RESET": "",
        "FAKE_RATE_FAIL": "",
        "FAKE_LIMITED_TRIES": "0",
        "FAKE_POST_ERROR": "HTTP 403: API rate limit exceeded for installation",
        "FAKE_COMMENTS": "[[]]",
        **step_env,
        **extra_env,
    }
    proc = subprocess.run(
        [BASH, script.as_posix()], env=env, capture_output=True, text=True, check=False
    )
    sleeps = tmp_path / "sleeps"
    values = dict(
        line.split("=", 1)
        for line in out.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    return proc, values, sleeps.read_text().split() if sleeps.exists() else []


def test_the_post_retry_reads_the_graphql_budget(runner):
    post = _step(runner, lambda n: n == "Post Claude's comment")
    assert "graphql" in post["run"]


def test_attempt_2_waits_for_the_rate_limit_check(runner):
    ids = [s.get("id") for s in runner["jobs"]["run"]["steps"]]
    assert ids.index("a1") < ids.index("ratewait") < ids.index("a2")
    wait, a2 = _by_id(runner, "ratewait"), _by_id(runner, "a2")
    assert a2["if"] == wait["if"] + " && steps.ratewait.outputs.retry == 'true'"
    assert "rate_limit" in wait["run"] and "graphql" in wait["run"]


@needs_shell
def test_a_spent_budget_is_waited_out_before_attempt_2(runner, tmp_path):
    import time

    reset = int(time.time()) + 600
    proc, values, sleeps = _run_with_fake_gh(
        _by_id(runner, "ratewait"), tmp_path, {"FAKE_RESET": str(reset)}
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert values["rate_limited"] == "true" and values["retry"] == "true"
    assert 595 <= int(sleeps[0]) <= 606
    assert "budget spent" in proc.stdout


@needs_shell
def test_a_full_hour_with_the_pad_still_allows_attempt_2(runner, tmp_path):
    import time

    proc, values, sleeps = _run_with_fake_gh(
        _by_id(runner, "ratewait"),
        tmp_path,
        {"FAKE_RESET": str(int(time.time()) + 3600)},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert values["retry"] == "true"
    assert int(sleeps[0]) >= 3600


@needs_shell
def test_a_reset_past_the_bound_skips_attempt_2(runner, tmp_path):
    import time

    proc, values, sleeps = _run_with_fake_gh(
        _by_id(runner, "ratewait"),
        tmp_path,
        {"FAKE_RESET": str(int(time.time()) + 600), "MAX_WAIT_SECONDS": "60"},
    )
    assert proc.returncode == 0
    assert values["rate_limited"] == "true" and values["retry"] == "false"
    assert not sleeps


@needs_shell
@pytest.mark.parametrize("rate_fail", ["", "1"], ids=["budget-left", "unreadable"])
def test_no_spent_budget_still_backs_off_for_a_secondary_limit(
    runner, tmp_path, rate_fail
):
    proc, values, sleeps = _run_with_fake_gh(
        _by_id(runner, "ratewait"), tmp_path, {"FAKE_RATE_FAIL": rate_fail}
    )
    assert proc.returncode == 0
    assert values == {"rate_limited": "false", "retry": "true"}
    assert sleeps == ["60"]


@needs_shell
@pytest.mark.parametrize(
    "permission,allowed", [("read", "false"), ("none", "false"), ("write", "true")]
)
def test_a_commenter_without_write_access_is_a_named_skip(
    runner, tmp_path, permission, allowed
):
    """The action FAILS such a run with no log, which used to read as a crash."""
    proc, values, _ = _run_with_fake_gh(
        _by_id(runner, "actor"),
        tmp_path,
        {"FAKE_PERMISSION": permission, "ACTOR": "someone", "REPO": "amd/gaia"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert values["allowed"] == allowed


def test_the_permission_skip_replaces_the_crash_verdict(runner):
    check = _by_id(runner, "actor")
    assert check["if"] == (
        "inputs.allowed_non_write_users == '' && !endsWith(github.actor, '[bot]')"
    )
    assert _by_id(runner, "a1")["if"] == "steps.actor.outputs.allowed != 'false'"
    skip = _step(runner, lambda n: "has no write access" in n)
    assert "steps.actor.outputs.allowed == 'false'" in skip["if"]
    assert "exit 1" not in skip["run"]
    crash = _step(runner, lambda n: "crashed before starting" in n)
    assert "steps.actor.outputs.allowed != 'false'" in crash["if"]


@needs_shell
def test_a_clean_skip_by_the_action_is_named_not_blamed_on_a_crash(runner, tmp_path):
    step = _step(runner, lambda n: "crashed before starting" in n)
    proc = _run_verdict_body(runner, step, tmp_path, {"A1_OUTCOME": "success"})
    assert proc.returncode == 1
    assert "skipped by the action" in proc.stdout
    assert "allow_fork_prs" in proc.stdout
    assert "ENOENT" not in proc.stdout and "budget was spent" not in proc.stdout


def _post_env(tmp_path, **extra):
    comment = tmp_path / "review.md"
    comment.write_text("**Verdict: Approve**\n", encoding="utf-8")
    return {
        "COMMENT_FILE": comment.as_posix(),
        "REQUIRE_COMMENT": "true",
        "HARNESS_STATUS": "ok",
        "REVIEWED_SHA": "abc123",
        "IS_PR": "true",
        "COMMENT_MARKER": "",
        "NUMBER": "7",
        "RUN_URL": "https://example.invalid/run",
        **extra,
    }


@needs_shell
@pytest.mark.parametrize(
    "opening, login, body, posts",
    [
        (True, "github-actions[bot]", "<!-- gaia-issue-opening -->", False),
        (True, "reporter", "<!-- gaia-issue-opening -->", True),
        (True, "github-actions[bot]", "<!-- gaia-claude-reply -->", True),
        (False, "github-actions[bot]", "<!-- gaia-issue-opening -->", True),
    ],
)
def test_an_opening_replay_cannot_double_post_or_silence_a_followup(
    runner, tmp_path, opening, login, body, posts
):
    post = _step(runner, lambda n: n == "Post Claude's comment")
    issue = {"state": "OPEN", "closedByPullRequestsReferences": {"nodes": []}}
    env = _post_env(
        tmp_path,
        NUMBER="11592",
        OPENING_ISSUE=str(opening).lower(),
        IS_PR="false",
        REVIEWED_SHA="",
        COMMENT_MARKER="<!-- gaia-claude-reply -->",
        FAKE_ISSUE=json.dumps({"data": {"repository": {"issue": issue}}}),
        FAKE_COMMENTS=json.dumps([[], [{"user": {"login": login}, "body": body}]]),
    )
    proc, _, _ = _run_with_fake_gh(post, tmp_path, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = (tmp_path / "gh.log").read_text()
    assert ("issue comment 11592" in log) == posts
    if posts:
        sent = (tmp_path / "review.md").read_text()
        assert ("<!-- gaia-issue-opening -->" in sent) == opening
        assert "<!-- gaia-claude-reply -->" in sent


@needs_shell
def test_opening_reply_stops_if_comment_history_is_unavailable(runner, tmp_path):
    post = _step(runner, lambda n: n == "Post Claude's comment")
    issue = {"state": "OPEN", "closedByPullRequestsReferences": {"nodes": []}}
    env = _post_env(
        tmp_path,
        NUMBER="11592",
        OPENING_ISSUE="true",
        IS_PR="false",
        REVIEWED_SHA="",
        FAKE_ISSUE=json.dumps({"data": {"repository": {"issue": issue}}}),
        FAKE_COMMENTS="",
    )
    proc, _, _ = _run_with_fake_gh(post, tmp_path, env)
    assert proc.returncode != 0
    assert "issue comment 11592" not in (tmp_path / "gh.log").read_text()


@needs_shell
@pytest.mark.parametrize(
    "state, opening, posts",
    [("OPEN", True, False), ("MERGED", True, True), ("OPEN", False, True)],
)
def test_issue_11592_closing_pr_only_suppresses_opening_reply(
    runner, tmp_path, state, opening, posts
):
    post = _step(runner, lambda n: n == "Post Claude's comment")
    pr = {"state": state, "url": "https://github.com/amd/gaia/pull/11593"}
    issue = {"state": "OPEN", "closedByPullRequestsReferences": {"nodes": [pr]}}
    env = _post_env(
        tmp_path,
        NUMBER="11592",
        OPENING_ISSUE=str(opening).lower(),
        IS_PR="false",
        REVIEWED_SHA="",
        FAKE_ISSUE=json.dumps({"data": {"repository": {"issue": issue}}}),
    )
    proc, _, _ = _run_with_fake_gh(post, tmp_path, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = (tmp_path / "gh.log").read_text()
    assert ("api graphql -F number=11592" in log) == opening
    assert ("issue comment 11592" in log) == posts


@needs_shell
def test_a_rate_limited_post_is_retried_until_it_lands(runner, tmp_path):
    post = _step(runner, lambda n: n == "Post Claude's comment")
    proc, _, sleeps = _run_with_fake_gh(
        post, tmp_path, _post_env(tmp_path, FAKE_LIMITED_TRIES="2")
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (tmp_path / "tries").read_text().strip() == "3"
    assert sleeps == ["60", "120"]
    assert "Posted" in proc.stdout


@needs_shell
def test_a_post_rate_limited_on_every_try_fails_loudly(runner, tmp_path):
    post = _step(runner, lambda n: n == "Post Claude's comment")
    proc, _, _ = _run_with_fake_gh(
        post, tmp_path, _post_env(tmp_path, FAKE_LIMITED_TRIES="9")
    )
    assert proc.returncode == 1
    assert (tmp_path / "tries").read_text().strip() == "4"
    assert "::error title=Rate limited posting" in proc.stdout


@needs_shell
def test_a_post_that_fails_otherwise_is_not_retried(runner, tmp_path):
    post = _step(runner, lambda n: n == "Post Claude's comment")
    proc, _, sleeps = _run_with_fake_gh(
        post,
        tmp_path,
        _post_env(
            tmp_path, FAKE_LIMITED_TRIES="9", FAKE_POST_ERROR="HTTP 404: Not Found"
        ),
    )
    assert proc.returncode == 1
    assert (tmp_path / "tries").read_text().strip() == "1"
    assert not sleeps


@needs_shell
@pytest.mark.parametrize("require_comment", ["true", "false"])
def test_errored_after_starting_is_not_failed_by_the_startup_verdict(
    runner, tmp_path, require_comment
):
    """A run that reached the model already started, so this verdict warns only."""
    step = _step(runner, lambda n: "errored after reaching" in n)
    proc = _run_verdict_body(
        runner, step, tmp_path, {"REQUIRE_COMMENT": require_comment}
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "::warning" in proc.stdout
    assert "REACHED the model" in proc.stdout


@needs_shell
@pytest.mark.parametrize(
    "harness_status,needle",
    [
        ("ok", "silence is a valid outcome"),
        ("not_started", "named step below"),
    ],
)
def test_posting_passes_legitimate_silence_and_defers_outages(
    runner, tmp_path, harness_status, needle
):
    """Completed-run silence passes here; a never-started run fails at its named step."""
    post = _step(runner, lambda n: n == "Post Claude's comment")
    proc = _run_verdict_body(
        runner,
        post,
        tmp_path,
        {
            "COMMENT_FILE": (tmp_path / "missing.md").as_posix(),
            "REQUIRE_COMMENT": "false",
            "HARNESS_STATUS": harness_status,
            "REVIEWED_SHA": "",
            "IS_PR": "true",
            "COMMENT_MARKER": "",
            "NUMBER": "1",
        },
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert needle in proc.stdout
    assert "::error" not in proc.stdout


@needs_shell
@pytest.mark.parametrize(
    "name,records,expected",
    [
        ("real outage", [OUTAGE_RESULT], "not_started"),
        (
            "review that ran",
            [
                {
                    "type": "result",
                    "is_error": False,
                    "num_turns": 12,
                    "total_cost_usd": 0.42,
                    "modelUsage": {"claude-opus-5": {"in": 1}},
                }
            ],
            "ok",
        ),
        (
            # A Claude subscription bills nothing per request, so zero cost alone must
            # never read as an outage — only zero cost WITH an empty usage map does.
            "subscription run, zero cost",
            [
                {
                    "type": "result",
                    "is_error": False,
                    "num_turns": 5,
                    "total_cost_usd": 0,
                    "modelUsage": {"claude-opus-5": {"in": 1}},
                }
            ],
            "ok",
        ),
        (
            # The case zero-cost-alone would get wrong: a subscription run that DID
            # reach the model and then failed. Tokens were spent; only dollars weren't.
            "subscription run that errored",
            [
                {
                    "type": "result",
                    "is_error": True,
                    "num_turns": 7,
                    "total_cost_usd": 0,
                    "modelUsage": {"claude-opus-5": {"in": 9000}},
                    "result": "Error: max turns exceeded",
                }
            ],
            "errored",
        ),
        (
            "errored after reaching the model",
            [
                {
                    "type": "result",
                    "is_error": True,
                    "num_turns": 9,
                    "total_cost_usd": 0.31,
                    "modelUsage": {"claude-opus-5": {"in": 1}},
                    "result": "Error: tool use failed",
                }
            ],
            "errored",
        ),
        (
            # Billed something with no usage map: whatever happened, it wasn't a
            # refusal before any work. "No billable evidence of ANY kind" is the rule.
            "billed but no usage map",
            [
                {
                    "type": "result",
                    "is_error": True,
                    "num_turns": 3,
                    "total_cost_usd": 0.05,
                    "modelUsage": {},
                }
            ],
            "errored",
        ),
        (
            # A failed tool call also carries is_error; the CLI's result record wins.
            "tool error then outage",
            [
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "tool_result", "is_error": True}]},
                },
                OUTAGE_RESULT,
            ],
            "not_started",
        ),
        (
            # No result record at all — a tool error must not be read as the verdict.
            "tool error and nothing else",
            [
                {
                    "type": "assistant",
                    "message": {"content": [{"type": "tool_result", "is_error": True}]},
                }
            ],
            "no_output",
        ),
    ],
)
def test_the_classifier_reads_a_real_execution_log(
    classify, tmp_path, name, records, expected
):
    log = tmp_path / "execution.json"
    log.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
    assert _run_classify(classify, tmp_path, log)["status"] == expected, name


@needs_shell
@pytest.mark.parametrize("contents", [None, "", "not json at all"])
def test_an_unusable_log_is_a_crash_not_a_clean_review(classify, tmp_path, contents):
    log = tmp_path / "execution.json"
    if contents is not None:
        log.write_text(contents, encoding="utf-8")
    assert _run_classify(classify, tmp_path, log)["status"] == "no_output"


def _run_classify(classify, tmp_path, log):
    """Execute the step's real `run:` body and return its $GITHUB_OUTPUT."""
    script = tmp_path / "classify.sh"
    script.write_text(classify["run"], encoding="utf-8", newline="\n")
    out = tmp_path / "gh_output"
    out.touch()
    proc = subprocess.run(
        [BASH, script.as_posix()],
        env={
            "PATH": os.environ["PATH"],
            "EXEC_FILE": log.as_posix() if log.exists() else "",
            "GITHUB_OUTPUT": out.as_posix(),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return dict(
        line.split("=", 1)
        for line in out.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )


# --- a review written by a model the job did not pin must not pass as a review ---

_ARGS = "--max-turns 100\n--model claude-opus-5-6\n--allowedTools Read,Bash\n"


def _ok_step(runner):
    step = _step(runner, lambda n: n.startswith("Claude run completed"))
    assert step is not None, "claude-run.yml lost its `ok` verdict step"
    return step


def test_every_claude_run_caller_pins_a_model(claude):
    """The model check needs a --model to compare against; no pin, no proof."""
    callers = [
        (name, job)
        for name, job in claude["jobs"].items()
        if job.get("uses") == "./.github/workflows/claude-run.yml"
    ]
    assert callers, "no job calls claude-run.yml any more"
    for name, job in callers:
        assert re.search(
            r"--model\s+claude-\S+", job["with"].get("claude_args", "")
        ), f"{name} calls claude-run.yml without a --model"


@needs_shell
@pytest.mark.parametrize(
    "args,models,ok",
    [
        (_ARGS, "claude-haiku-4-5-20251001,claude-opus-5-6", True),
        (_ARGS, "claude-opus-5-6[1m]", True),
        # The CLI substituted another model: a review exists, but not the pinned one's.
        (_ARGS, "claude-haiku-4-5-20251001,claude-sonnet-4-6", False),
        # A shared prefix is not a match.
        (_ARGS, "claude-opus-5-60", False),
        (_ARGS, "", False),
        ("--max-turns 3\n", "claude-opus-5-6", False),
    ],
)
def test_the_ok_verdict_requires_the_pinned_model(runner, tmp_path, args, models, ok):
    script = tmp_path / "ok.sh"
    script.write_text(_ok_step(runner)["run"], encoding="utf-8", newline="\n")
    proc = subprocess.run(
        [BASH, script.as_posix()],
        env={
            "PATH": os.environ["PATH"],
            "CLAUDE_ARGS": args,
            "MODELS": models,
            "KIND": "review",
            "TARGET": "PR #1",
            "TURNS": "3",
            "COST": "0.1",
            "RUN_URL": "https://example.invalid/run",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert (proc.returncode == 0) is ok, proc.stdout + proc.stderr
    if not ok:
        assert "::error" in proc.stdout


# --- a refused account hands the job to the other account, in the same run ---
# Carried over from #6196: the failover must never post twice, so it retries only a
# call that never reached a model.

QUOTA_REFUSAL = {**OUTAGE_RESULT, "result": "You've hit your limit · resets 3pm (UTC)"}


def _by_id(runner, step_id):
    return next(s for s in runner["jobs"]["run"]["steps"] if s.get("id") == step_id)


def test_a_refused_call_runs_again_on_the_other_account(runner):
    a1, b1 = _by_id(runner, "a1"), _by_id(runner, "b1")
    assert b1["if"] == "!cancelled() && steps.quota.outputs.retry == 'true'"
    assert b1["with"]["claude_code_oauth_token"] == (
        "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN_SECONDARY }}"
    )
    # The same action, prompt and model as the first attempt; only the account moves.
    assert b1["uses"] == a1["uses"]
    for key in ("prompt", "claude_args", "allowed_non_write_users"):
        assert b1["with"][key] == a1["with"][key], key
    ids = [s.get("id") for s in runner["jobs"]["run"]["steps"]]
    assert ids.index("a2") < ids.index("quota") < ids.index("b1") < ids.index("harness")


def test_the_verdict_reads_the_failover_run_first(classify):
    exec_file = classify["env"]["EXEC_FILE"]
    assert exec_file.index("steps.b1.") < exec_file.index("steps.a1.")


def _run_quota(runner, tmp_path, records, has_secondary="true"):
    step = _by_id(runner, "quota")
    log = tmp_path / "execution.json"
    if records is not None:
        log.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
    script = tmp_path / "quota.sh"
    script.write_text(step["run"], encoding="utf-8", newline="\n")
    out = tmp_path / "gh_output"
    out.touch()
    job_env = runner["jobs"]["run"]["env"]
    proc = subprocess.run(
        [BASH, script.as_posix()],
        env={
            "PATH": os.environ["PATH"],
            "EXEC_FILE": log.as_posix() if log.exists() else "",
            "HAS_SECONDARY": has_secondary,
            "QUOTA_RE": job_env["QUOTA_RE"],
            "CREDENTIAL_RE": job_env["CREDENTIAL_RE"],
            "GITHUB_OUTPUT": out.as_posix(),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    values = dict(
        line.split("=", 1)
        for line in out.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    return values, proc.stdout


@needs_shell
def test_a_quota_refusal_before_any_model_work_fails_over(runner, tmp_path):
    values, stdout = _run_quota(runner, tmp_path, [QUOTA_REFUSAL])
    assert values == {"quota": "true", "retry": "true"}
    assert "retried once on the secondary account" in stdout


@needs_shell
def test_a_refusal_with_no_secondary_says_so_and_does_not_retry(runner, tmp_path):
    values, stdout = _run_quota(
        runner, tmp_path, [QUOTA_REFUSAL], has_secondary="false"
    )
    assert values == {"quota": "true", "retry": "false"}
    assert "CLAUDE_CODE_OAUTH_TOKEN_SECONDARY is not set" in stdout


@needs_shell
def test_quota_after_model_work_is_never_retried(runner, tmp_path):
    """pr-comment / issue-triage post through `gh` mid-run."""
    spent = {**QUOTA_REFUSAL, "total_cost_usd": 0.4, "modelUsage": {"m": {}}}
    values, stdout = _run_quota(runner, tmp_path, [spent])
    assert values == {"quota": "true", "retry": "false"}
    assert "could post twice" in stdout


@needs_shell
@pytest.mark.parametrize(
    "records",
    [
        None,  # crashed before writing a log: attempt 2 owns that
        [OUTAGE_RESULT],  # a bare refusal could be a bad token
        [{**OUTAGE_RESULT, "result": "Invalid API key · Please run /login"}],
        [{**OUTAGE_RESULT, "result": "API Error: 429 rate_limit_error"}],
        [{"type": "result", "is_error": False, "modelUsage": {"m": {}}}],
    ],
    ids=["no-log", "bare-refusal", "credential", "per-minute-429", "clean"],
)
def test_only_a_quota_refusal_fails_over(runner, tmp_path, records):
    values, _ = _run_quota(runner, tmp_path, records)
    assert values["retry"] == "false"
