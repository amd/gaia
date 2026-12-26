# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Say whether an issue already has a fix, so auto-fix doesn't open a second one.

    python3 util/autofix_existing_fix.py --repo amd/gaia --issue 8547

Prints what it found ("PR #8548 is open and closes it", ...) or nothing, and
exits 0. With ``--tell-issue start|publish`` it also says so on the issue, once
per deferral, so a skipped run isn't silent. A GitHub call that fails, or stays
rate limited past the bound, exits 1: the caller must not push a fix it could
not check.

A fix exists when any of these holds:
  * the issue is closed, which is what a merged closing PR does;
  * an open PR closes it: a closing keyword or a Development-sidebar link;
  * an open autofix/issue-N PR from this repository;
  * an open PR whose maintainer author mentioned the issue themselves, so a
    passing mention in someone else's comment or an outsider's PR doesn't count;
  * the issue was filed by a maintainer who has since pushed a commit to this
    repository that mentions it (a branch they are fixing it on, no PR yet). A
    commit that reached main, or whose PR closed, is done, not in progress.

A merged PR that only mentions the issue ("Refs #N") is not a fix: it would
block auto-fix for good.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gh_retry import (  # noqa: E402  pylint: disable=wrong-import-position
    RateLimitWaitExceeded,
    run_command,
)

MAINTAINERS = ("OWNER", "MEMBER", "COLLABORATOR")
MAX_WAIT_SECONDS = 900
# PRs set to close the issue: closing keywords and Development-sidebar links. It
# lists merged ones too, which the issue's own state already covers.
CLOSING_PRS_QUERY = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) {
    issue(number: $number) {
      closedByPullRequestsReferences(first: 100) { nodes { number state url } }
    }
  }
}
"""


CLOSED = "the issue is closed"
BOT = "github-actions[bot]"


class LookupFailed(RuntimeError):
    """A GitHub call failed for a reason other than a rate limit."""


class NotFound(LookupFailed):
    """GitHub answered 404."""


def _gh_json(args: Sequence[str]):
    try:
        done = run_command(["gh", *args], MAX_WAIT_SECONDS, timeout=300)
    except RateLimitWaitExceeded as exc:
        raise LookupFailed(str(exc)) from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()
        error = NotFound if "(HTTP 404)" in detail else LookupFailed
        raise error(f"gh {' '.join(args)} failed ({done.returncode}): {detail[:500]}")
    return json.loads(done.stdout)


def existing_fix(
    repo: str,
    issue: dict,
    timeline: list[dict],
    closing_prs: Sequence[int] = (),
    autofix_prs: Sequence[int] = (),
    landed: Callable[[str], bool] | None = None,
) -> str | None:
    """What already fixes ``issue``.

    ``closing_prs`` are the open PRs set to close it, ``autofix_prs`` the open
    same-repository PRs from its autofix branch. ``landed(sha)`` says whether a
    commit is finished work: on main, or part of a PR that closed.
    """
    if issue.get("state") == "closed":
        return CLOSED
    if closing_prs:
        return f"PR #{min(closing_prs)} is open and closes it"
    if autofix_prs:
        return f"PR #{min(autofix_prs)} is open from its autofix branch"
    reopened = [e["created_at"] for e in timeline if e.get("event") == "reopened"]
    since = max(reopened, default="")
    pr_prefix = f"https://github.com/{repo}/pull/".lower()
    commit_prefix = f"https://api.github.com/repos/{repo}/commits/".lower()
    author = (issue.get("user") or {}).get("login")
    by_maintainer = issue.get("author_association") in MAINTAINERS
    for event in timeline:
        kind = event.get("event")
        actor = (event.get("actor") or {}).get("login")
        if kind == "cross-referenced":
            source = (event.get("source") or {}).get("issue") or {}
            if (
                source.get("pull_request")
                and source.get("state") == "open"
                and (source.get("html_url") or "").lower().startswith(pr_prefix)
                and source.get("author_association") in MAINTAINERS
                and actor == (source.get("user") or {}).get("login")
            ):
                return f"PR #{source['number']} by @{actor} is open and mentions it"
        elif kind == "referenced" and by_maintainer:
            if (
                actor == author
                and (event.get("commit_url") or "").lower().startswith(commit_prefix)
                and event.get("created_at", "") > since
            ):
                if landed is None:
                    raise TypeError("a maintainer commit needs landed() to judge it")
                if landed(event["commit_id"]):
                    continue
                return (
                    f"@{actor} pushed commit {event['commit_id'][:9]} that mentions it"
                )
    return None


def find(
    repo: str, number: int, gh_json: Callable[[Sequence[str]], object] = _gh_json
) -> str | None:
    issue = gh_json(["api", f"repos/{repo}/issues/{number}"])
    pages = gh_json(
        ["api", "--paginate", "--slurp", f"repos/{repo}/issues/{number}/timeline"]
    )
    owner, name = repo.split("/", 1)
    linked = gh_json(
        [
            "api",
            "graphql",
            "-f",
            f"query={CLOSING_PRS_QUERY}",
            "-F",
            f"owner={owner}",
            "-F",
            f"name={name}",
            "-F",
            f"number={number}",
        ]
    )
    closing = linked["data"]["repository"]["issue"]["closedByPullRequestsReferences"]
    branch = gh_json(
        [
            "pr",
            "list",
            "--repo",
            repo,
            "--head",
            f"autofix/issue-{number}",
            "--state",
            "open",
            "--json",
            "number,isCrossRepository",
        ]
    )
    pr_prefix = f"https://github.com/{repo}/pull/".lower()

    def landed(sha: str) -> bool:
        try:
            compare = gh_json(
                [
                    "api",
                    f"repos/{repo}/compare/main...{sha}",
                    "--jq",
                    "{status: .status}",
                ]
            )
        except NotFound:
            # Force-pushed away and garbage-collected: no work is in progress there.
            return True
        if compare["status"] in ("identical", "behind"):
            return True
        # A squash merge leaves the branch commit off main, so ask its PRs: finished
        # once it has some and none is still open (a closed PR may be reopened as another).
        pulls = gh_json(["api", f"repos/{repo}/commits/{sha}/pulls"])
        return bool(pulls) and not any(pr["state"] == "open" for pr in pulls)

    return existing_fix(
        repo,
        issue,
        [event for page in pages for event in page],
        closing_prs=[
            pr["number"]
            for pr in closing["nodes"]
            if pr["state"] == "OPEN" and pr["url"].lower().startswith(pr_prefix)
        ],
        autofix_prs=[pr["number"] for pr in branch if not pr["isCrossRepository"]],
        landed=landed,
    )


def _fix_pr(fix: str) -> str | None:
    """A closing link or our branch identifies a proposal. A mention alone does not."""
    if fix.endswith((" is open and closes it", " is open from its autofix branch")):
        return fix.split()[1].removeprefix("#")
    return None


def deferral_comment(stage: str, fix: str) -> str | None:
    """The issue comment for a run that deferred to ``fix``, or None for none."""
    if fix == CLOSED:
        if stage == "start":
            return None
        return (
            "An automated fix was ready, but this issue was closed meanwhile, "
            "so no PR was opened."
        )
    pr = _fix_pr(fix)
    if pr:
        return f"PR #{pr} already proposes a fix. Please share any test results there."
    return f"{fix.replace('mentions it', 'mentions this issue')}. We’ll hold off on a separate fix."


def _post_comment(repo: str, number: int, body: str) -> None:
    cmd = ["gh", "issue", "comment", str(number), "--repo", repo, "--body", body]
    try:
        done = run_command(cmd, MAX_WAIT_SECONDS, timeout=300)
    except RateLimitWaitExceeded as exc:
        raise LookupFailed(str(exc)) from exc
    if done.returncode != 0:
        raise LookupFailed(
            f"gh issue comment failed ({done.returncode}): "
            f"{(done.stderr or done.stdout or '').strip()[:500]}"
        )


def tell_issue(
    repo: str,
    number: int,
    stage: str,
    fix: str,
    gh_json: Callable[[Sequence[str]], object] = _gh_json,
    post: Callable[[str, int, str], None] = _post_comment,
) -> bool:
    """Comment on the issue that the run deferred to ``fix``, unless it already did."""
    body = deferral_comment(stage, fix)
    if body is None:
        return False
    marker = f"<!-- autofix-deferred: {fix} -->"
    # A rerun can now see a closing link for the PR the previous run published
    # or found by branch name. The PR number stays the same across those paths.
    pr = _fix_pr(fix)
    markers = {marker}
    if pr:
        proposal = f"<!-- gaia-fix-pr: {pr} -->"
        markers.update(
            {
                proposal,
                f"<!-- autofix-deferred: PR #{pr} is open and closes it -->",
                f"<!-- autofix-deferred: PR #{pr} is open from its autofix branch -->",
            }
        )
        marker += f"\n{proposal}"
    pages = gh_json(
        ["api", "--paginate", "--slurp", f"repos/{repo}/issues/{number}/comments"]
    )
    for page in pages:
        for comment in page:
            if (comment.get("user") or {}).get("login") != BOT:
                continue
            text = comment.get("body") or ""
            if any(m in text for m in markers) or (
                pr and text.startswith(f"A fix is ready for review in PR #{pr}.")
            ):
                return False
    post(repo, number, f"{body}\n\n{marker}")
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--issue", type=int, required=True)
    parser.add_argument(
        "--tell-issue",
        choices=("start", "publish"),
        help="also comment on the issue when a fix is found, naming it",
    )
    args = parser.parse_args(argv)
    try:
        found = find(args.repo, args.issue)
        if found and args.tell_issue:
            tell_issue(args.repo, args.issue, args.tell_issue, found)
    except LookupFailed as exc:
        print(
            f"::error title=Could not check for an existing fix::#{args.issue}: {exc}",
            file=sys.stderr,
        )
        return 1
    if found:
        print(found)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
