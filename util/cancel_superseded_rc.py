# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Cancel the Publish Release runs of older RCs that a new RC supersedes.

An older RC already stops before publishing (approve-publish-rc), but its
builds keep running for half an hour. This cancels those runs as soon as the
newer tag's run starts, and never one that has begun to publish: a pre-release
on its way out is left to finish rather than left half attached.

Usage (publish.yml, release candidates only):
    python util/cancel_superseded_rc.py --repo amd/gaia --tag v1.2.3-rc4 --run-id 123
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterable, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

from release_tag import parse_tag, superseded_by  # noqa: E402

# A run whose job by one of these names has started has begun to publish.
PUBLISHING_JOBS = ("Approve Publishing", "Publish to", "GitHub Release", "Attach")
ACTIVE = ("queued", "in_progress", "waiting", "requested", "pending")


def has_started_publishing(jobs: Iterable[dict]) -> bool:
    for job in jobs:
        if not str(job.get("name", "")).startswith(PUBLISHING_JOBS):
            continue
        if job.get("status") == "in_progress" or job.get("conclusion") == "success":
            return True
    return False


def runs_to_cancel(
    runs: Iterable[dict],
    tag: str,
    run_id: int,
    jobs_of: Callable[[int], list[dict]],
) -> list[dict]:
    """The active runs of older RCs of ``tag``'s version that may be cancelled."""
    if not parse_tag(tag).is_rc:
        return []
    out = []
    for run in runs:
        if run.get("id") == run_id or run.get("status") not in ACTIVE:
            continue
        other = str(run.get("head_branch") or "")
        try:
            parse_tag(other)
        except ValueError:
            continue
        if superseded_by(other, [tag]) is None:
            continue
        if has_started_publishing(jobs_of(run["id"])):
            print(
                f"{other} (run {run['id']}) has begun to publish; left to finish.",
                file=sys.stderr,
            )
            continue
        out.append(run)
    return out


def _gh_json(args: Sequence[str]) -> object:
    done = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("gh_retry.py"))]
        + ["--max-wait-seconds", "600", "--", "gh", "api", *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )
    if done.returncode != 0:
        raise RuntimeError(
            f"gh api {' '.join(args)} failed: {(done.stderr or done.stdout).strip()}"
        )
    return json.loads(done.stdout) if done.stdout.strip() else None


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--run-id", type=int, required=True)
    ap.add_argument("--workflow", default="publish.yml")
    args = ap.parse_args(argv)

    runs: list[dict] = []
    for status in ("queued", "in_progress", "waiting"):
        page = _gh_json(
            [
                f"repos/{args.repo}/actions/workflows/{args.workflow}/runs"
                f"?status={status}&per_page=50"
            ]
        )
        runs.extend(page.get("workflow_runs", []))

    def jobs_of(run: int) -> list[dict]:
        page = _gh_json([f"repos/{args.repo}/actions/runs/{run}/jobs?per_page=100"])
        return page.get("jobs", [])

    doomed = runs_to_cancel(runs, args.tag, args.run_id, jobs_of)
    for run in doomed:
        _gh_json(["-X", "POST", f"repos/{args.repo}/actions/runs/{run['id']}/cancel"])
        print(
            f"cancelled {run['head_branch']} (run {run['id']}): {args.tag} supersedes it"
        )
    if not doomed:
        print(f"no older run of {args.tag}'s release to cancel")
    return 0


if __name__ == "__main__":
    sys.exit(main())
