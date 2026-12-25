# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Score one finished demo job from the chat it ran in.

    python util/agent_ui_release/job_score.py --home C:/gaia-test/h-rc3 --approvals 1

Reads the last answer in the test home's chat database, read-only. GAIA doesn't save
how many approval cards it showed, so count them while the job runs and pass the number;
without it the row says "not counted", never 0.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sqlite3
import sys
from pathlib import Path

#: The same tool this many times in a row is worth reading in the trace.
REPEAT = 4


def last_answer(db: Path) -> tuple[list, dict]:
    """The steps and stats of the newest answer in *db*."""
    if not db.is_file():
        sys.exit(f"No chat database at {db}. Pass the test home the app ran on.")
    con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
    try:
        row = con.execute(
            "select agent_steps, inference_stats from messages "
            "where role = 'assistant' order by id desc limit 1"
        ).fetchone()
    finally:
        con.close()
    if row is None:
        sys.exit(f"No answer in {db} yet. Run the job first.")
    return json.loads(row[0] or "[]"), json.loads(row[1] or "{}") or {}


def score(steps: list, stats: dict, result_tool: str = "browser_open") -> dict:
    """The numbers for one job. *result_tool* is the step that shows the result."""
    tools = [s for s in steps if s.get("type") == "tool"]
    time = (stats.get("performance") or {}).get("time") or {}
    wall = time.get("wall_seconds")
    shown = next(
        (s for s in tools if s.get("tool") == result_tool and s.get("success")), None
    )
    result_at = None
    if shown and steps[0].get("timestamp") and shown.get("timestamp"):
        result_at = (shown["timestamp"] - steps[0]["timestamp"]) / 1000
    runs = [
        (k, len(list(g))) for k, g in itertools.groupby(t.get("tool") for t in tools)
    ]
    return {
        "wall_seconds": wall,
        "model_seconds": time.get("model_seconds"),
        "tool_seconds": time.get("tool_seconds"),
        "waiting_for_user_seconds": time.get("waiting_seconds"),
        "result_shown_after_seconds": result_at,
        "steps": len(tools),
        "failed": [t.get("tool") for t in tools if t.get("success") is False],
        "repeats": [f"{tool} x{n}" for tool, n in runs if n >= REPEAT],
    }


def _seconds(value) -> str:
    return "not recorded" if value is None else f"{value:.0f} s"


def table(name: str, s: dict, approvals: int | None) -> str:
    rows = [
        ("Approvals", "not counted" if approvals is None else str(approvals)),
        ("Whole job", _seconds(s["wall_seconds"])),
        ("Result on screen after", _seconds(s["result_shown_after_seconds"])),
        ("Model", _seconds(s["model_seconds"])),
        ("Tools", _seconds(s["tool_seconds"])),
        ("Waiting for the user", _seconds(s["waiting_for_user_seconds"])),
        ("Steps", str(s["steps"])),
        ("Failed steps", ", ".join(s["failed"]) or "none"),
        ("Repeats", ", ".join(s["repeats"]) or "none"),
    ]
    return "\n".join(
        [f"| {name} | |", "|---|---|", *(f"| {k} | {v} |" for k, v in rows)]
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    p.add_argument("--home", required=True, help="the test home the app ran on")
    p.add_argument("--approvals", type=int, help="approval cards you counted")
    p.add_argument("--name", default="Job", help="what to call the job in the table")
    p.add_argument(
        "--result-tool",
        default="browser_open",
        help="the tool whose first success puts the result on screen",
    )
    p.add_argument("--json", action="store_true")
    a = p.parse_args()
    s = score(
        *last_answer(Path(a.home) / ".gaia" / "chat" / "gaia_chat.db"), a.result_tool
    )
    if a.json:
        print(json.dumps({"name": a.name, "approvals": a.approvals, **s}))
    else:
        print(table(a.name, s, a.approvals))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
