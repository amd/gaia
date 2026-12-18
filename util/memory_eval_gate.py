# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Fail a memory benchmark run whose pass rate fell below its baseline.

    python util/memory_eval_gate.py --baseline-dir DIR --results-dir eval-out \\
        --category gaia_memory [--category memory]

For each category, the pass rate over the scenarios this run scored is compared
with the baseline's pass rate over the same scenarios. The run fails when it is
more than ``memory.max_pass_rate_drop`` (eval/ci_tiers.json) below, when a
category has no scorecard, or when there is no baseline to compare with: an
unchecked run must not read as a pass.

The margin is there because a scenario run once on a real model can flip on
noise; a real regression moves several. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TIERS_FILE = REPO_ROOT / "eval" / "ci_tiers.json"


@dataclass
class Verdict:
    category: str
    ok: bool
    message: str
    regressed: list = field(default_factory=list)
    improved: list = field(default_factory=list)


def _statuses(scorecard: dict) -> dict:
    return {
        s["scenario_id"]: s.get("status", "")
        for s in scorecard.get("scenarios") or []
        if s.get("scenario_id")
    }


def _rate(statuses: dict, ids: list) -> float:
    return sum(statuses[i] == "PASS" for i in ids) / len(ids)


def judge(category: str, baseline: dict, current: dict, max_drop: float) -> Verdict:
    """Compare one category's scorecards; pure, so tests can drive it."""
    base, now = _statuses(baseline), _statuses(current)
    shared = sorted(set(base) & set(now))
    if not shared:
        return Verdict(
            category,
            False,
            f"{category}: none of the {len(now)} scenarios this run scored is in the "
            "baseline, so nothing was checked. Capture a new baseline from a "
            "memory-full run.",
        )
    before, after = _rate(base, shared), _rate(now, shared)
    regressed = [i for i in shared if base[i] == "PASS" and now[i] != "PASS"]
    improved = [i for i in shared if base[i] != "PASS" and now[i] == "PASS"]
    drop = before - after
    line = (
        f"{category}: {after:.0%} pass now vs {before:.0%} in the baseline, over the "
        f"{len(shared)} scenarios both scored (allowed drop {max_drop:.0%})"
    )
    # A hair of slack so 0.1 - 0.1 never fails on float rounding.
    return Verdict(category, drop <= max_drop + 1e-9, line, regressed, improved)


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"::error::cannot read {path}: {exc}") from exc


def max_drop_from(tiers_file: Path) -> float:
    drop = (_read(tiers_file).get("memory") or {}).get("max_pass_rate_drop")
    if not isinstance(drop, (int, float)) or isinstance(drop, bool):
        raise SystemExit(
            f"::error::{tiers_file} has no memory.max_pass_rate_drop; "
            "util/eval_tiers.py check says what the memory block needs."
        )
    return float(drop)


def run(baseline_dir: Path, results_dir: Path, categories: list, max_drop: float):
    verdicts = []
    for category in categories:
        current = results_dir / category / "scorecard.json"
        baseline = baseline_dir / f"scorecard_{category}.json"
        if not current.is_file():
            verdicts.append(
                Verdict(
                    category,
                    False,
                    f"{category}: this run produced no scorecard ({current}), so its "
                    "memory threshold was not checked. The eval step's log says why.",
                )
            )
            continue
        if not baseline.is_file():
            verdicts.append(
                Verdict(
                    category,
                    False,
                    f"{category}: NOT CHECKED, no baseline at {baseline}. Dispatch "
                    "eval_flagship.yml with tier=memory-full, then commit its "
                    f"scorecard for {category} unedited as {baseline.name}.",
                )
            )
            continue
        verdicts.append(judge(category, _read(baseline), _read(current), max_drop))
    return verdicts


def summary(verdicts: list) -> str:
    lines = [
        "### Memory threshold",
        "",
        "| Category | Result | Detail |",
        "|---|---|---|",
    ]
    for v in verdicts:
        lines.append(f"| {v.category} | {'pass' if v.ok else 'FAIL'} | {v.message} |")
    for v in verdicts:
        if v.regressed:
            lines.append(f"\nPASS→FAIL in {v.category}: {', '.join(v.regressed)}")
        if v.improved:
            lines.append(f"\nFAIL→PASS in {v.category}: {', '.join(v.improved)}")
    return "\n".join(lines) + "\n"


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline-dir", required=True, type=Path)
    parser.add_argument("--results-dir", required=True, type=Path)
    parser.add_argument("--category", action="append", required=True)
    parser.add_argument("--tiers-file", type=Path, default=TIERS_FILE)
    args = parser.parse_args(argv)
    verdicts = run(
        args.baseline_dir,
        args.results_dir,
        args.category,
        max_drop_from(args.tiers_file),
    )
    text = summary(verdicts)
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
    failed = [v for v in verdicts if not v.ok]
    for v in failed:
        print(f"::error title=Memory threshold::{v.message}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
