# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Auto-fix stops when the issue already has a fix, checked again right before it pushes.

#8549 duplicated #8548: the bot checked at the start of its run, found nothing, and
pushed its own PR six minutes after a maintainer's. These tests feed the check the
shapes GitHub returns (taken from #8547) and assert what counts as a fix, and what
must not: a passing mention would block auto-fix for good.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "util"))
import autofix_existing_fix as fix  # noqa: E402  pylint: disable=wrong-import-position

REPO = "amd/gaia"
OPEN_ISSUE = {"state": "open", "user": {"login": "dev"}, "author_association": "NONE"}
BY_MAINTAINER = {**OPEN_ISSUE, "author_association": "MEMBER"}


def pr_mention(
    number,
    state="open",
    author="maint",
    association="MEMBER",
    mentioned_by=None,
    merged_at=None,
):
    """A PR's cross-reference to the issue, made by ``mentioned_by`` (its author)."""
    return {
        "event": "cross-referenced",
        "created_at": "2026-11-19T19:03:18Z",
        "actor": {"login": mentioned_by or author},
        "source": {
            "type": "issue",
            "issue": {
                "number": number,
                "state": state,
                "html_url": f"https://github.com/{REPO}/pull/{number}",
                "user": {"login": author},
                "author_association": association,
                "pull_request": {"merged_at": merged_at},
            },
        },
    }


def commit_ref(actor="dev", repo=REPO, at="2026-11-19T19:53:18Z"):
    return {
        "event": "referenced",
        "created_at": at,
        "actor": {"login": actor},
        "commit_id": "9d5f59fd1bc3b816ef0c3cababa736f9bd5407bc",
        "commit_url": f"https://api.github.com/repos/{repo}/commits/9d5f59fd1bc3",
    }


def reopened(at):
    return {"event": "reopened", "created_at": at}


def test_a_closed_issue_has_a_fix_the_8549_case():
    # #8548's merge closed #8547, so the publish-time re-check stops #8549.
    assert fix.existing_fix(REPO, {**OPEN_ISSUE, "state": "closed"}, []) == (
        "the issue is closed"
    )


def test_an_open_closing_pr_is_a_fix():
    # Closing keywords and Development-sidebar links both arrive here.
    assert fix.existing_fix(REPO, OPEN_ISSUE, [], closing_prs=[8548]) == (
        "PR #8548 is open and closes it"
    )


def test_an_open_autofix_branch_pr_is_a_fix():
    assert fix.existing_fix(REPO, OPEN_ISSUE, [], autofix_prs=[12]) == (
        "PR #12 is open from its autofix branch"
    )


def test_a_maintainers_open_pr_that_mentions_the_issue_is_a_fix():
    assert fix.existing_fix(REPO, OPEN_ISSUE, [pr_mention(8548)]) == (
        "PR #8548 by @maint is open and mentions it"
    )


@pytest.mark.parametrize(
    "event",
    [
        # "Refs #N" in a merged PR: partial work, or the issue was reopened.
        pr_mention(11144, state="closed", merged_at="2026-12-20T10:00:00Z"),
        pr_mention(8549, state="closed"),  # closed unmerged: a declined attempt
        # A bot's review comment naming the issue on an unrelated maintainer PR.
        pr_mention(9001, mentioned_by="github-actions[bot]"),
        # An outsider's fork PR that contains "#N".
        pr_mention(9002, author="outsider", association="CONTRIBUTOR"),
        {
            "event": "cross-referenced",
            "actor": {"login": "maint"},
            "source": {"issue": {"number": 8572, "state": "open"}},
        },  # an issue, not a PR
        commit_ref(),  # the issue author is not a maintainer
    ],
    ids=[
        "merged-mention",
        "closed-pr",
        "passing-mention",
        "fork-pr",
        "issue",
        "non-maintainer-commit",
    ],
)
def test_what_is_not_a_fix(event):
    assert fix.existing_fix(REPO, OPEN_ISSUE, [event]) is None


def test_a_maintainers_pushed_commit_is_a_fix_in_progress():
    found = fix.existing_fix(
        REPO, BY_MAINTAINER, [commit_ref()], landed=lambda sha: False
    )
    assert found == "@dev pushed commit 9d5f59fd1 that mentions it"


def test_a_landed_refs_commit_stops_blocking_auto_fix():
    # A maintainer files #N, then merges "Refs #N": that work is done, not in progress.
    seen = []
    found = fix.existing_fix(
        REPO, BY_MAINTAINER, [commit_ref()], landed=lambda sha: not seen.append(sha)
    )
    assert found is None
    assert seen == ["9d5f59fd1bc3b816ef0c3cababa736f9bd5407bc"]


@pytest.mark.parametrize(
    "status,pulls,is_landed",
    [
        ("identical", [], True),  # main's own commit
        ("behind", [], True),  # an older main commit
        ("diverged", [{"state": "closed"}], True),  # squash-merged or abandoned PR
        ("diverged", [{"state": "open"}], False),  # a PR still under review
        # PR A closed, then the same commit reopened as PR B, which never names it.
        ("diverged", [{"state": "closed"}, {"state": "open"}], False),
        ("ahead", [], False),  # a pushed branch with no PR yet
    ],
)
def test_find_judges_a_commit_landed_on_main_or_by_its_pr(status, pulls, is_landed):
    gh_json, calls = _fake_gh(
        timeline=[commit_ref()], compare=status, pulls=pulls, issue=BY_MAINTAINER
    )
    found = fix.find(REPO, 8547, gh_json)
    assert (found is None) is is_landed
    assert [
        "api",
        f"repos/{REPO}/compare/main...9d5f59fd1bc3b816ef0c3cababa736f9bd5407bc",
        "--jq",
        "{status: .status}",
    ] in calls


@pytest.mark.parametrize(
    "event",
    [
        commit_ref(actor="github-actions[bot]"),  # the bot's own earlier branch
        commit_ref(repo="dev/gaia"),  # a fork's commit
        commit_ref(at="2026-11-19T00:00:00Z"),  # before the last reopen
    ],
    ids=["other-actor", "fork", "before-reopen"],
)
def test_other_commits_are_not_a_maintainers_fix(event):
    timeline = [reopened("2026-11-19T12:00:00Z"), event]
    assert fix.existing_fix(REPO, BY_MAINTAINER, timeline) is None


def _fake_gh(
    closing=(), branch=(), timeline=(), compare="ahead", pulls=(), issue=OPEN_ISSUE
):
    calls = []

    def gh_json(args):
        calls.append(args)
        if "/compare/" in args[1]:
            if isinstance(compare, Exception):
                raise compare
            return {"status": compare}
        if args[1].endswith("/pulls"):
            return list(pulls)
        if args[:2] == ["api", "graphql"]:
            nodes = [
                {"number": n, "state": s, "url": f"https://github.com/{REPO}/pull/{n}"}
                for n, s in closing
            ]
            return {
                "data": {
                    "repository": {
                        "issue": {"closedByPullRequestsReferences": {"nodes": nodes}}
                    }
                }
            }
        if args[:2] == ["pr", "list"]:
            return [{"number": n, "isCrossRepository": c} for n, c in branch]
        if args[-1].endswith("/timeline"):
            return [[], list(timeline)]
        return issue

    return gh_json, calls


def test_find_counts_only_open_closing_prs():
    # The query lists merged closing PRs too (#8547 still lists #8548).
    gh_json, calls = _fake_gh(closing=[(8548, "MERGED"), (8600, "OPEN")])
    assert fix.find(REPO, 8547, gh_json) == "PR #8600 is open and closes it"
    gh_json, _ = _fake_gh(closing=[(8548, "MERGED")])
    assert fix.find(REPO, 8547, gh_json) is None
    assert ["api", "--paginate", "--slurp", f"repos/{REPO}/issues/8547/timeline"] in (
        calls
    )


def test_find_ignores_a_fork_branch_named_like_the_autofix_branch():
    gh_json, calls = _fake_gh(branch=[(77, True)])
    assert fix.find(REPO, 8547, gh_json) is None
    gh_json, _ = _fake_gh(branch=[(78, False)])
    assert fix.find(REPO, 8547, gh_json) == "PR #78 is open from its autofix branch"
    pr_list = next(c for c in calls if c[:2] == ["pr", "list"])
    assert "autofix/issue-8547" in pr_list


def test_find_reads_the_flattened_timeline():
    gh_json, _ = _fake_gh(timeline=[pr_mention(8548)])
    assert fix.find(REPO, 8547, gh_json) == "PR #8548 by @maint is open and mentions it"


def test_a_failed_lookup_exits_1_and_says_so(monkeypatch, capsys):
    def failing(cmd, max_wait_seconds, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, "", "HTTP 502: Bad Gateway")

    monkeypatch.setattr(fix, "run_command", failing)
    assert fix.main(["--repo", REPO, "--issue", "8547"]) == 1
    err = capsys.readouterr().err
    assert "::error title=Could not check for an existing fix::" in err
    assert "HTTP 502" in err


def test_a_lasting_rate_limit_exits_1(monkeypatch, capsys):
    def limited(cmd, max_wait_seconds, **kwargs):
        raise fix.RateLimitWaitExceeded("gh api was rate limited")

    monkeypatch.setattr(fix, "run_command", limited)
    assert fix.main(["--repo", REPO, "--issue", "8547"]) == 1
    assert "rate limited" in capsys.readouterr().err


def test_no_fix_prints_nothing(monkeypatch, capsys):
    monkeypatch.setattr(fix, "find", lambda repo, number: None)
    assert fix.main(["--repo", REPO, "--issue", "1"]) == 0
    assert capsys.readouterr().out == ""


# --- a deferral is said on the issue, once ---------------------------------------


def _comments(*bodies, login=fix.BOT):
    return [[{"user": {"login": login}, "body": b} for b in bodies]]


def test_issue_11592_links_the_contributors_pr_once():
    gh_json, _ = _fake_gh(closing=[(11593, "OPEN")])
    reason = fix.find(REPO, 11592, gh_json)
    posted = []
    for stage in ("start", "publish"):
        fix.tell_issue(
            REPO,
            11592,
            stage,
            reason,
            gh_json=lambda args: _comments(*posted),
            post=lambda repo, number, body: posted.append(body),
        )
    assert len(posted) == 1
    assert posted[0].splitlines()[0] == (
        "PR #11593 already proposes a fix. Please share any test results there."
    )


@pytest.mark.parametrize(
    "earlier, login, expect_post",
    [
        ("A fix is ready for review in PR #11593.\n\nHow to test.", fix.BOT, False),
        ("<!-- gaia-fix-pr: 11593 -->", fix.BOT, False),
        ("<!-- gaia-fix-pr: 115930 -->", fix.BOT, True),
        ("<!-- gaia-fix-pr: 11593 -->", "someone", True),
        ("<!-- gaia-fix-pr: 11593 -->", None, True),
        ("See #11593 for a related change.", fix.BOT, True),
        (
            "<!-- autofix-deferred: PR #11593 is open from its autofix branch -->",
            fix.BOT,
            False,
        ),
    ],
)
def test_publish_then_retry_only_announces_the_same_pr_once(
    earlier, login, expect_post
):
    posted = []
    assert (
        fix.tell_issue(
            REPO,
            11592,
            "start",
            "PR #11593 is open and closes it",
            gh_json=lambda _: [
                *_comments("Another comment"),
                *_comments(earlier, login=login),
            ],
            post=lambda repo, number, body: posted.append(body),
        )
        == expect_post
    )
    assert len(posted) == int(expect_post)
    if posted:
        assert posted[0].endswith("<!-- gaia-fix-pr: 11593 -->")


def test_a_skip_points_to_the_contributors_fix():
    posted = []
    told = fix.tell_issue(
        REPO,
        8547,
        "start",
        "PR #8548 is open and closes it",
        gh_json=lambda args: _comments(),
        post=lambda repo, number, body: posted.append(body),
    )
    assert told
    assert posted[0].startswith("PR #8548 already proposes a fix.")
    assert "re-add" not in posted[0]
    assert "<!-- autofix-deferred: PR #8548 is open and closes it -->" in posted[0]


def test_the_same_deferral_is_said_once():
    marker = "<!-- autofix-deferred: PR #8548 is open and closes it -->"
    posted = []
    told = fix.tell_issue(
        REPO,
        8547,
        "start",
        "PR #8548 is open and closes it",
        gh_json=lambda args: _comments(f"Auto-fix didn't start.\n\n{marker}"),
        post=lambda *a: posted.append(a),
    )
    assert not told and not posted


def test_a_marker_from_someone_else_does_not_silence_it():
    marker = "<!-- autofix-deferred: PR #8548 is open and closes it -->"
    posted = []
    fix.tell_issue(
        REPO,
        8547,
        "start",
        "PR #8548 is open and closes it",
        gh_json=lambda args: _comments(marker, login="someone"),
        post=lambda *a: posted.append(a),
    )
    assert posted


def test_a_closed_issue_is_not_told_at_start_but_is_at_publish():
    assert fix.deferral_comment("start", fix.CLOSED) is None
    assert "closed meanwhile" in fix.deferral_comment("publish", fix.CLOSED)
    assert fix.deferral_comment("publish", "PR #9 is open and closes it").startswith(
        "PR #9 already proposes a fix."
    )


def test_main_tells_the_issue_only_when_asked(monkeypatch, capsys):
    told = []
    monkeypatch.setattr(fix, "find", lambda repo, number: "PR #9 is open and closes it")
    monkeypatch.setattr(fix, "tell_issue", lambda *a: told.append(a))
    assert fix.main(["--repo", REPO, "--issue", "1"]) == 0
    assert not told
    assert fix.main(["--repo", REPO, "--issue", "1", "--tell-issue", "start"]) == 0
    assert told == [(REPO, 1, "start", "PR #9 is open and closes it")]
    assert capsys.readouterr().out == "PR #9 is open and closes it\n" * 2


def test_a_failed_comment_exits_1(monkeypatch, capsys):
    def gh(cmd, *args, **kwargs):
        if cmd[1:3] == ["issue", "comment"]:
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 403: Forbidden")
        return subprocess.CompletedProcess(cmd, 0, "[[]]", "")

    monkeypatch.setattr(fix, "find", lambda repo, number: "PR #9 is open and closes it")
    monkeypatch.setattr(fix, "run_command", gh)
    assert fix.main(["--repo", REPO, "--issue", "1", "--tell-issue", "start"]) == 1
    assert "HTTP 403" in capsys.readouterr().err


def test_a_commit_gone_from_the_repo_is_not_work_in_progress():
    # Force-pushed away and garbage-collected: the compare answers 404.
    gh_json, calls = _fake_gh(
        timeline=[commit_ref()],
        compare=fix.NotFound("gh: Not Found (HTTP 404)"),
        issue=BY_MAINTAINER,
    )
    assert fix.find(REPO, 8547, gh_json) is None
    assert not any(c[1].endswith("/pulls") for c in calls if len(c) > 1)


def test_any_other_compare_error_stays_loud():
    gh_json, _ = _fake_gh(
        timeline=[commit_ref()],
        compare=fix.LookupFailed("gh: Server Error (HTTP 502)"),
        issue=BY_MAINTAINER,
    )
    with pytest.raises(fix.LookupFailed, match="502"):
        fix.find(REPO, 8547, gh_json)


@pytest.mark.parametrize(
    "stderr,error",
    [
        ("gh: Not Found (HTTP 404)", fix.NotFound),
        ("gh: Server Error (HTTP 502)", fix.LookupFailed),
    ],
)
def test_only_a_404_is_reported_as_not_found(monkeypatch, stderr, error):
    monkeypatch.setattr(
        fix,
        "run_command",
        lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 1, "", stderr),
    )
    with pytest.raises(error) as raised:
        fix._gh_json(["api", "repos/amd/gaia/compare/main...abc"])
    assert type(raised.value) is error
