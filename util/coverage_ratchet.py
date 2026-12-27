#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Hold per-area coverage at or above its recorded baseline.

``check`` compares a ``coverage-areas-<lang>.json`` (util/coverage_areas.py)
with ``tests/coverage-baseline.json`` and fails when an area fell more than
the baseline's ``tolerance`` points, naming the area and the commits since
the baseline was measured. It also fails when the baseline has no entry for
the language, or an area in the baseline is missing from the report: missing
data never passes.

``raise`` writes risen areas (and new ones) into the baseline, never lowering
one; CI opens a bot pull request with the result.

    python util/coverage_ratchet.py check --baseline tests/coverage-baseline.json \\
        --current coverage-areas-python.json --head "$GITHUB_SHA"
    python util/coverage_ratchet.py raise --baseline tests/coverage-baseline.json \\
        --current coverage-areas-python.json --commit "$GITHUB_SHA" --run-id "$GITHUB_RUN_ID"
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

DEFAULT_TOLERANCE = 0.1


def percent(lines: int, covered: int) -> float:
    return 100.0 * covered / lines if lines else 100.0


def load_current(path: Path) -> dict[str, dict[str, dict]]:
    """Read an areas file into {lang: {area: entry}}."""
    if not path.is_file():
        raise ValueError(f"{path} does not exist; the coverage step did not produce it")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError(f"{path} holds no coverage areas")
    out: dict[str, dict[str, dict]] = {}
    for e in data:
        try:
            lang, area, lines, covered = (
                e["lang"],
                e["area"],
                int(e["lines"]),
                int(e["covered"]),
            )
        except (KeyError, TypeError, ValueError) as err:
            raise ValueError(f"{path}: malformed entry {e!r}") from err
        out.setdefault(lang, {})[area] = {
            "lines": lines,
            "covered": covered,
            "percent": percent(lines, covered),
        }
    return out


def load_baseline(path: Path) -> dict:
    if not path.is_file():
        return {"tolerance": DEFAULT_TOLERANCE, "langs": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("tolerance", DEFAULT_TOLERANCE)
    data.setdefault("langs", {})
    return data


def compare(baseline: dict, current: dict) -> tuple[list[dict], list[tuple[str, str]]]:
    """Return per-area rows and the problems that fail the check."""
    tol = float(baseline["tolerance"])
    rows, problems = [], []
    for lang, areas in sorted(current.items()):
        base = baseline["langs"].get(lang)
        if base is None:
            problems.append(
                (
                    lang,
                    f"tests/coverage-baseline.json has no '{lang}' section, so nothing can be compared",
                )
            )
            base = {"areas": {}}
        for area in sorted(set(base["areas"]) | set(areas)):
            b = base["areas"].get(area)
            c = areas.get(area)
            row = {
                "lang": lang,
                "area": area,
                "baseline": b and b["percent"],
                "current": c and c["percent"],
                "lines": c and c["lines"],
                "status": "ok",
            }
            if c is None:
                row["status"] = "missing"
                problems.append(
                    (lang, f"{area}: in the baseline but not in this run's report")
                )
            elif b is None:
                row["status"] = "new"
            else:
                delta = c["percent"] - b["percent"]
                if delta < -tol:
                    row["status"] = "dropped"
                    problems.append(
                        (
                            lang,
                            f"{area}: {c['percent']:.2f}% is {-delta:.2f} points below the baseline "
                            f"{b['percent']:.2f}% (allowed {tol})",
                        )
                    )
                elif delta > tol:
                    row["status"] = "rose"
            rows.append(row)
    return rows, problems


def markdown(rows: list[dict], title: str) -> str:
    out = [
        f"## {title}",
        "",
        "| Lang | Area | Baseline | Now | Change | Lines |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    marks = {"dropped": " ❌", "rose": " ⬆️", "new": " (new)", "missing": " ❌ missing"}
    for r in rows:
        b = "—" if r["baseline"] is None else f"{r['baseline']:.2f}%"
        c = "—" if r["current"] is None else f"{r['current']:.2f}%"
        d = (
            "—"
            if r["baseline"] is None or r["current"] is None
            else f"{r['current'] - r['baseline']:+.2f}"
        )
        n = "—" if r["lines"] is None else str(r["lines"])
        out.append(
            f"| {r['lang']} | {r['area']}{marks.get(r['status'], '')} | {b} | {c} | {d} | {n} |"
        )
    return "\n".join(out) + "\n"


def write_summary(text: str, summary: Path | None) -> None:
    print(text)
    if summary:
        with summary.open("a", encoding="utf-8") as f:
            f.write(text + "\n")


def cmd_check(args) -> int:
    try:
        baseline = load_baseline(args.baseline)
        current = load_current(args.current)
    except (ValueError, json.JSONDecodeError) as e:
        print(f"::error::{e}")
        return 1
    rows, problems = compare(baseline, current)
    write_summary(markdown(rows, "Coverage by area"), args.summary)
    if not problems:
        print("Coverage held in every area.")
        return 0
    if args.report_only:
        for lang, p in problems:
            print(f"::warning title=Coverage (report only)::{lang} {p}")
        return 0
    for lang in sorted({lang for lang, _ in problems}):
        since = baseline["langs"].get(lang, {}).get("commit")
        if since and args.head:
            where = f"https://github.com/{args.repo}/compare/{since}...{args.head}"
            write_summary(
                f"Commits since the {lang} baseline: {since[:10]}..{args.head[:10]} ({where})",
                args.summary,
            )
    for lang, p in problems:
        print(f"::error title=Coverage dropped::{lang} {p}")
    print(
        "Add tests for the code that lost coverage. If the drop is intended (code removed with its tests), "
        "lower that area in tests/coverage-baseline.json in a reviewed PR."
    )
    return 1


def cmd_raise(args) -> int:
    try:
        baseline = load_baseline(args.baseline)
        current = load_current(args.current)
    except (ValueError, json.JSONDecodeError) as e:
        print(f"::error::{e}")
        return 1
    tol = float(baseline["tolerance"])
    raised = []
    for lang, areas in sorted(current.items()):
        base = baseline["langs"].setdefault(
            lang, {"commit": "", "run_id": 0, "areas": {}}
        )
        changed = False
        for area, c in sorted(areas.items()):
            b = base["areas"].get(area)
            if b is None or c["percent"] - b["percent"] > tol:
                old = None if b is None else b["percent"]
                base["areas"][area] = {
                    "percent": round(c["percent"], 2),
                    "lines": c["lines"],
                    "covered": c["covered"],
                }
                raised.append((lang, area, old, base["areas"][area]["percent"]))
                changed = True
        if changed:
            base["commit"] = args.commit
            base["run_id"] = args.run_id
            base["areas"] = dict(sorted(base["areas"].items()))
    baseline["langs"] = dict(sorted(baseline["langs"].items()))
    if raised:
        args.baseline.write_text(
            json.dumps(baseline, indent=2) + "\n", encoding="utf-8"
        )
    lines = [
        f"- {lang} `{area}`: {'new' if old is None else f'{old:.2f}%'} to {new:.2f}%"
        for lang, area, old, new in raised
    ]
    body = "\n".join(lines) if lines else "No area rose."
    print(body)
    if args.body:
        args.body.write_text(body + "\n", encoding="utf-8")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"changed={'true' if raised else 'false'}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "raise"):
        p = sub.add_parser(name)
        p.add_argument("--baseline", type=Path, required=True)
        p.add_argument("--current", type=Path, required=True)
    chk = sub.choices["check"]
    chk.add_argument(
        "--head", default="", help="commit this run measured, for the compare link"
    )
    chk.add_argument(
        "--report-only",
        action="store_true",
        help="print the table and warnings; never fail on a drop",
    )
    chk.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "amd/gaia"))
    chk.add_argument(
        "--summary",
        type=Path,
        default=(
            Path(os.environ["GITHUB_STEP_SUMMARY"])
            if os.environ.get("GITHUB_STEP_SUMMARY")
            else None
        ),
    )
    rse = sub.choices["raise"]
    rse.add_argument("--commit", required=True)
    rse.add_argument("--run-id", type=int, required=True)
    rse.add_argument("--body", type=Path, help="write the list of raised areas here")
    args = ap.parse_args(argv)
    return cmd_check(args) if args.cmd == "check" else cmd_raise(args)


if __name__ == "__main__":
    sys.exit(main())
