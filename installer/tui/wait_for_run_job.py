# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Wait for one job of this workflow run to succeed.

A job can only `needs:` a whole reusable-workflow call. The Windows setup needs
just the desktop app's Windows installer, which its build job uploads minutes
before the call's other smoke tests (the Linux AppImage distro matrix among
them) finish. This waits for that one job instead, and fails as soon as it
fails, so the setup starts as early as its input exists.

Usage:
    python installer/tui/wait_for_run_job.py --repo amd/gaia --run-id 123 \
        --job "Build windows installer" --wait-minutes 60
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable, Sequence

# Each listing costs the run's shared API budget, which tag-triggered evals
# also draw on.
POLL_SECONDS = 60
GH_RETRY = Path(__file__).resolve().parents[2] / "util" / "gh_retry.py"


def verdict(jobs: Iterable[dict], job: str, attempt: int = 1) -> tuple[str, str]:
    """('ok' | 'failed' | 'wait', detail) for the job named ``job``.

    A job inside a reusable-workflow call is listed as "<caller> / <job>", so a
    name matches exactly or as that suffix. More than one match is an error:
    the caller named the job too loosely to know which one it waits for. On a
    re-run, a failure from an earlier attempt is waited past, while a success
    carried over from one counts.
    """
    matches = [
        j
        for j in jobs
        if j.get("name") == job or str(j.get("name", "")).endswith(f" / {job}")
    ]
    if len(matches) > 1:
        names = ", ".join(sorted(str(j.get("name")) for j in matches))
        return "failed", f"'{job}' names more than one job of this run: {names}"
    if not matches:
        return "wait", f"'{job}' has not started"
    found = matches[0]
    if found.get("status") != "completed":
        return "wait", f"'{found['name']}' is {found.get('status')}"
    if found.get("conclusion") == "success":
        return "ok", f"'{found['name']}' succeeded"
    if int(found.get("run_attempt") or attempt) < attempt:
        return "wait", f"'{found['name']}' failed in an earlier attempt; waiting"
    return "failed", f"'{found['name']}' finished with {found.get('conclusion')}"


def _jobs(repo: str, run_id: int) -> list[dict]:
    done = subprocess.run(
        [
            sys.executable,
            str(GH_RETRY),
            "--max-wait-seconds",
            "900",
            "--",
            "gh",
            "api",
            "--paginate",
            f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100",
            "--jq",
            ".jobs[] | {name, status, conclusion, run_attempt}",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=1200,
    )
    if done.returncode != 0:
        raise RuntimeError(
            f"could not list the jobs of run {run_id}: "
            f"{(done.stderr or done.stdout).strip()}"
        )
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--run-id", type=int, required=True)
    ap.add_argument("--job", required=True)
    ap.add_argument("--wait-minutes", type=int, required=True)
    ap.add_argument("--attempt", type=int, default=1)
    args = ap.parse_args(argv)

    deadline = time.monotonic() + args.wait_minutes * 60
    failures = 0
    while True:
        try:
            state, detail = verdict(
                _jobs(args.repo, args.run_id), args.job, args.attempt
            )
            failures = 0
        except RuntimeError as exc:
            # A listing can fail for a moment; three in a row is a real fault.
            failures += 1
            if failures >= 3:
                print(f"::error::{exc}", file=sys.stderr)
                return 1
            state, detail = "wait", str(exc)
        print(detail, flush=True)
        if state == "ok":
            return 0
        if state == "failed":
            print(
                f"::error::{detail}, so there is no desktop installer to build the "
                "setup from. Fix that job, then re-run the failed jobs.",
                file=sys.stderr,
            )
            return 1
        if time.monotonic() >= deadline:
            print(
                f"::error::waited {args.wait_minutes} minutes and {detail}. "
                "Check the run's queue, then re-run the failed jobs.",
                file=sys.stderr,
            )
            return 1
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
