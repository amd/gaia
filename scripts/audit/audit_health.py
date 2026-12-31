#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Name the proactive audits whose last rotation night did not finish.

The rotation confirms it STARTED tonight's audit, never that the audit finished.
The doc walkthrough failed every rotation night from September to December 2026
and nothing alerted until someone noticed by hand (#8575). This reads each
audit's newest completed rotation run, so the rotation can file one tracking
issue when a night fails and close it once every audit is green again.

Prints ``failed=`` (some audit's newest run did not succeed) and ``new=`` (one
of those finished since the previous nightly check, so it has not been reported
yet) for ``$GITHUB_OUTPUT``, and writes the issue body to ``--body-file``.

stdlib + gh only.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
# pylint: disable=wrong-import-position
from audit_history import (  # noqa: E402
    fetch_history,
    jobs_fetcher,
    parse_time,
    preloaded_jobs,
)
from audit_rotation import ROTATION  # noqa: E402

#: The rotation checks once a day, so a run newer than this was not seen by the
#: previous check. Over a day, so a check that starts late does not skip a night.
NEW_WITHIN = timedelta(hours=36)

History = Callable[[str], list[dict[str, Any]]]
JobsOf = Callable[[dict[str, Any]], list[dict[str, Any]]]


def newest_runs(history_of: History) -> list[tuple[str, str, dict[str, Any] | None]]:
    """``(workflow, description, newest completed rotation run or None)`` per audit."""
    out = []
    for workflow, description in ROTATION:
        runs = sorted(
            history_of(workflow),
            key=lambda r: parse_time(r["created_at"]),
            reverse=True,
        )
        out.append((workflow, description, runs[0] if runs else None))
    return out


def failures(
    newest: list[tuple[str, str, dict[str, Any] | None]],
) -> list[tuple[str, str, dict[str, Any]]]:
    """The audits whose newest rotation run ended in anything but success."""
    return [
        (workflow, description, run)
        for workflow, description, run in newest
        if run is not None and run["conclusion"] != "success"
    ]


def synthesized(run: dict[str, Any], jobs_of: JobsOf) -> bool:
    """Synthesis succeeded, so findings from completed lenses were filed."""
    return any(
        j.get("name") == "synthesize" and j.get("conclusion") == "success"
        for j in jobs_of(run)
    )


def is_new(run: dict[str, Any], now: datetime) -> bool:
    return now - parse_time(run["created_at"]) <= NEW_WITHIN


def issue_body(
    failed: list[tuple[str, str, dict[str, Any]]],
    runs_url: str,
    jobs_of: JobsOf = preloaded_jobs,
) -> str:
    filed = []
    unfiled = []
    for workflow, description, run in failed:
        line = (
            f"- **{description}** (`{workflow}`), {run['displayTitle']}: "
            f"{run['conclusion']} - {runs_url}/{run['id']}"
        )
        (filed if synthesized(run, jobs_of) else unfiled).append(line)

    lines = ["The last rotation run of these Claude audits did not finish:", ""]
    if unfiled:
        lines += ["Findings for these nights were not filed:", "", *unfiled, ""]
    if filed:
        lines += [
            "Synthesis filed findings for these nights, but one or more reviewers were cut off before finishing their sweep (their windows roll back next turn):",
            "",
            *filed,
            "",
        ]
    lines += [
        "**Action required:** open the failed run, fix the cause, and dispatch the "
        "audit again if a night matters. Each audit's next turn covers what a failed "
        "night missed (`scripts/audit/audit_history.py`). This issue closes itself "
        "once every audit's newest rotation run is green.",
        "",
        "cc @kovtcharov-amd",
    ]
    return "\n".join(lines) + "\n"


def main(
    argv: list[str] | None = None,
    history_of: History | None = None,
    now: datetime | None = None,
    jobs_of: JobsOf | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument(
        "--server", default="https://github.com", help="$GITHUB_SERVER_URL"
    )
    parser.add_argument("--body-file", required=True, help="Write the issue body here")
    args = parser.parse_args(argv)

    default_jobs = preloaded_jobs
    if history_of is None:
        history_of = lambda wf: fetch_history(args.repo, wf)
        default_jobs = jobs_fetcher(args.repo)
    jobs_of = jobs_of or default_jobs
    now = now or datetime.now(timezone.utc)

    failed = failures(newest_runs(history_of))
    if failed:
        Path(args.body_file).write_text(
            issue_body(failed, f"{args.server}/{args.repo}/actions/runs", jobs_of),
            encoding="utf-8",
        )
    print(f"failed={'true' if failed else 'false'}")
    print(f"new={'true' if any(is_new(run, now) for _, _, run in failed) else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
