# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Say whether an issue already has a fix, so auto-fix doesn't open a second one.

    python3 util/autofix_existing_fix.py --repo amd/gaia --issue 8547

Prints what it found ("PR #8548 merged", ...) or nothing, and exits 0. A GitHub
lookup that fails, or stays rate limited past the bound, exits 1: the caller
must not push a fix it could not check.

A fix exists when any of these holds:
  * the issue is closed;
  * a PR in this repository that links or mentions the issue is open, or merged
    since the issue was last reopened;
  * the issue was filed by a maintainer who has since pushed a commit to this
    repository that mentions it (a branch they are fixing it on, no PR yet).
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


def existing_fix(repo: str, issue: dict, timeline: list[dict]) -> str | None:
    """What already fixes ``issue``, from its REST record and timeline events."""
    if issue.get("state") == "closed":
        return "the issue is closed"
    reopened = [e["created_at"] for e in timeline if e.get("event") == "reopened"]
    since = max(reopened, default="")
    pr_prefix = f"https://github.com/{repo}/pull/".lower()
    commit_prefix = f"https://api.github.com/repos/{repo}/commits/".lower()
    author = (issue.get("user") or {}).get("login")
    by_maintainer = issue.get("author_association") in MAINTAINERS
    for event in timeline:
        kind = event.get("event")
        if kind == "cross-referenced":
            source = (event.get("source") or {}).get("issue") or {}
            pull = source.get("pull_request")
            if not pull or not (source.get("html_url") or "").lower().startswith(
                pr_prefix
            ):
                continue
            if source.get("state") == "open":
                return f"PR #{source['number']} is open and mentions it"
            merged = pull.get("merged_at")
            if merged and merged > since:
                return f"PR #{source['number']} merged and mentions it"
        elif kind == "referenced" and by_maintainer:
            actor = (event.get("actor") or {}).get("login")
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
    timeline = [event for page in pages for event in page]
    return existing_fix(repo, issue, timeline)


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
