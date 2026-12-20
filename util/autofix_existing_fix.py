# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Say whether an issue already has a fix, so auto-fix doesn't open a second one.

    python3 util/autofix_existing_fix.py --repo amd/gaia --issue 8547

Prints what it found ("PR #8548 is open and closes it", ...) or nothing, and
exits 0. A GitHub lookup that fails, or stays rate limited past the bound, exits
1: the caller must not push a fix it could not check.

A fix exists when any of these holds:
  * the issue is closed, which is what a merged closing PR does;
  * an open PR closes it: a closing keyword or a Development-sidebar link;
  * an open autofix/issue-N PR from this repository;
  * an open PR whose maintainer author mentioned the issue themselves, so a
    passing mention in someone else's comment or an outsider's PR doesn't count;
  * the issue was filed by a maintainer who has since pushed a commit to this
    repository that mentions it (a branch they are fixing it on, no PR yet).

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


class LookupFailed(RuntimeError):
    """A GitHub lookup failed for a reason other than a rate limit."""


def _gh_json(args: Sequence[str]):
    try:
        done = run_command(["gh", *args], MAX_WAIT_SECONDS, timeout=300)
    except RateLimitWaitExceeded as exc:
        raise LookupFailed(str(exc)) from exc
    if done.returncode != 0:
        raise LookupFailed(
            f"gh {' '.join(args)} failed ({done.returncode}): "
            f"{(done.stderr or done.stdout or '').strip()[:500]}"
        )
    return json.loads(done.stdout)


def existing_fix(
    repo: str,
    issue: dict,
    timeline: list[dict],
    closing_prs: Sequence[int] = (),
    autofix_prs: Sequence[int] = (),
) -> str | None:
    """What already fixes ``issue``.

    ``closing_prs`` are the open PRs set to close it, ``autofix_prs`` the open
    same-repository PRs from its autofix branch.
    """
    if issue.get("state") == "closed":
        return "the issue is closed"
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
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--issue", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        found = find(args.repo, args.issue)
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
