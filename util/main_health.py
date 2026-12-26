#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Say what is failing on main, and which key check has given no result lately.

Reads the GitHub runs of every workflow that runs on a push to main and reports:

  * **failing**: the newest finished run failed. A cancelled run says nothing, so
    the one before it counts;
  * **no result**: a check in ``MUST_FINISH`` has pushes waiting longer than
    ``--stale-hours`` and none of their runs finished, because each was cancelled,
    dropped for the next push, or never got a runner.

It only reads. ``main_health.yml`` files, updates or closes the one issue from the
``state`` and ``title`` outputs and the report file. An API failure exits non-zero
and writes no state, so a broken look never closes the issue.

    python util/main_health.py --repo amd/gaia --out report.md
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = REPO_ROOT / ".github" / "workflows"

#: The checks main can't go hours without: nothing else covers what they cover.
MUST_FINISH = ("test_unit.yml", "build_cpp.yml")
FAILED = {"failure", "timed_out", "startup_failure"}
#: The newest runs looked at per workflow, one API page.
RUNS = 50

Api = Callable[[str], Any]


def gh_api(path: str) -> Any:
    """One GET through ``gh``; raises with GitHub's own words when it fails."""
    done = subprocess.run(
        ["gh", "api", path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"gh api {path} failed: {done.stderr.strip()}")
    return json.loads(done.stdout)


def main_workflows(folder: Path = WORKFLOW_DIR) -> List[str]:
    """The workflow files that run on a push to main."""
    names = []
    for path in sorted(folder.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        # YAML 1.1 reads the bare key ``on`` as True.
        triggers = workflow.get("on", workflow.get(True))
        push = triggers.get("push") if isinstance(triggers, dict) else None
        if isinstance(push, dict) and "main" in (push.get("branches") or []):
            names.append(path.name)
    return names


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def judge(runs: List[Dict[str, Any]], now: datetime, stale: timedelta) -> Dict:
    """What one workflow's runs on main say; *runs* are newest first."""
    verdict: Dict[str, Any] = {"failing": None, "waiting": None}
    finished = [
        i
        for i, r in enumerate(runs)
        if r["status"] == "completed" and r["conclusion"] in FAILED | {"success"}
    ]
    if finished and runs[finished[0]]["conclusion"] in FAILED:
        first = runs[finished[0]]
        for i in finished:
            if runs[i]["conclusion"] == "success":
                break
            first = runs[i]
        verdict["failing"] = {"latest": runs[finished[0]], "first": first}
    # A skipped run had nothing to test, so it is not waited for.
    unfinished = [
        r
        for r in (runs[: finished[0]] if finished else runs)
        if r["conclusion"] not in ("skipped", "neutral")
    ]
    if unfinished and now - _when(unfinished[-1]["created_at"]) > stale:
        verdict["waiting"] = {
            "since": unfinished[-1],
            "runs": len(unfinished),
            "last": runs[finished[0]] if finished else None,
        }
    return verdict


def failed_jobs(api: Api, repo: str, run_id: int) -> List[str]:
    jobs = api(f"repos/{repo}/actions/runs/{run_id}/jobs?filter=latest&per_page=100")
    return [j["name"] for j in jobs["jobs"] if j["conclusion"] in FAILED]


def _run_link(run: Dict[str, Any]) -> str:
    return f"[{run['head_sha'][:10]}]({run['html_url']})"


def look(
    api: Api, repo: str, files: List[str], now: datetime, stale: timedelta
) -> tuple[str, str]:
    """The issue's title and body; an empty title when main is healthy."""

    def runs_of(name: str) -> List[Dict[str, Any]]:
        path = f"repos/{repo}/actions/workflows/{name}/runs?branch=main&event=push"
        return api(f"{path}&per_page={RUNS}")["workflow_runs"]

    failing, waiting = [], []
    with ThreadPoolExecutor(max_workers=8) as pool:
        found = list(pool.map(runs_of, files))
    for name, runs in zip(files, found):
        verdict = judge(runs, now, stale)
        title = runs[0]["name"] if runs else name
        if verdict["failing"]:
            latest, first = verdict["failing"]["latest"], verdict["failing"]["first"]
            jobs = failed_jobs(api, repo, latest["id"]) or ["(no failed job listed)"]
            failing.append((title, latest, first, jobs))
        if name in MUST_FINISH and verdict["waiting"]:
            waiting.append((title, verdict["waiting"]))
    if not failing and not waiting:
        return "", f"All {len(files)} checks that run on pushes to main are green.\n"

    lines = []
    if failing:
        lines += [
            "These checks fail on `main`, so every pull request that runs them may fail too.",
            "",
            "| Check | Failing since | Latest run | Failed jobs |",
            "|---|---|---|---|",
        ]
        for title, latest, first, jobs in failing:
            shown = ", ".join(jobs[:5]) + (
                f" and {len(jobs) - 5} more" if len(jobs) > 5 else ""
            )
            lines.append(
                f"| {title} | {_run_link(first)}, {first['created_at']} "
                f"| {_run_link(latest)} | {shown.replace('|', '/')} |"
            )
        lines += [
            "",
            "**Next step:** open the first failing run. Fix or revert that change, or "
            "re-run the job if its log shows a runner or network problem.",
            "",
        ]
    if waiting:
        hours = int(stale.total_seconds() // 3600)
        lines += [
            f"These checks have not finished on `main` for over {hours} hours, so a break "
            "there would go unseen.",
            "",
            "| Check | Pushes without a result | Waiting since | Last result |",
            "|---|---|---|---|",
        ]
        for title, wait in waiting:
            last = wait["last"]
            result = f"{last['conclusion']}, {_run_link(last)}" if last else "none seen"
            lines.append(
                f"| {title} | {wait['runs']} | {wait['since']['created_at']} | {result} |"
            )
        lines += [
            "",
            "**Next step:** re-run the newest run of each, and check that its runners are "
            "online.",
            "",
        ]
    lines.append(
        f"Checked {now:%Y-%m-%d %H:%M} UTC. This issue is updated in place and closes "
        "itself once everything above is green."
    )
    names = [f"{t} fails" for t, *_ in failing]
    names += [f"{t} has no result" for t, _ in waiting]
    more = f" and {len(names) - 2} more" if len(names) > 2 else ""
    return "main is not green: " + ", ".join(names[:2]) + more, "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None, api: Api = gh_api) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", maxsplit=1)[0])
    ap.add_argument("--repo", default="amd/gaia")
    ap.add_argument("--out", type=Path, required=True, help="write the report here")
    ap.add_argument("--stale-hours", type=float, default=4)
    args = ap.parse_args(argv)
    files = main_workflows()
    missing = set(MUST_FINISH) - set(files)
    if missing:
        print(f"::error::{sorted(missing)} no longer run on pushes to main")
        return 1
    try:
        title, body = look(
            api,
            args.repo,
            files,
            datetime.now(timezone.utc),
            timedelta(hours=args.stale_hours),
        )
    except (RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"::error::Could not read main's runs, so nothing was changed: {e}")
        return 1
    args.out.write_text(body, encoding="utf-8")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as f:
            f.write(f"state={'broken' if title else 'green'}\ntitle={title}\n")
    print(title or "main is green")
    print(body)
    return 0


if __name__ == "__main__":
    sys.exit(main())
