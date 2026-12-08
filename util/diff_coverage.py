#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Coverage of the Python lines a pull request adds or changes.

Reads the diff from ``--base`` to HEAD under ``src/gaia`` and ``hub/agents``,
keeps the executable lines, and looks each one up in ``coverage.xml`` from
the tests the PR's selection ran. A changed file the report doesn't hold
(no selected test imported it) counts every changed statement as uncovered.

    python util/diff_coverage.py --base HEAD^1 --coverage coverage.xml --min 80 [--enforce]

Below ``--min`` it prints a warning and exits 0, or fails with ``--enforce``.
A diff or report it can't read always fails.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from coverage_areas import read_cobertura  # noqa: E402

ROOTS = ("src/gaia", "hub/agents")
GIT_TIMEOUT_SECONDS = 120
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def changed_lines(base: str, root: Path) -> dict[str, set[int]]:
    """Map changed .py file -> added/modified line numbers in HEAD."""
    cmd = [
        "git",
        "diff",
        "--unified=0",
        "--no-color",
        "--no-ext-diff",
        "--diff-filter=AMR",
        base,
        "HEAD",
        "--",
        *ROOTS,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            f"`{' '.join(cmd)}` did not finish in {GIT_TIMEOUT_SECONDS}s; "
            "re-run the job, and check the runner if it repeats"
        ) from e
    if proc.returncode != 0:
        raise RuntimeError(f"`{' '.join(cmd)}` failed: {proc.stderr.strip()}")
    return parse_diff(proc.stdout)


def parse_diff(text: str) -> dict[str, set[int]]:
    files: dict[str, set[int]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("+++ "):
            name = line[4:].strip()
            current = name[2:] if name.startswith("b/") else None
            if current is not None and not current.endswith(".py"):
                current = None
        elif current is not None:
            m = HUNK.match(line)
            if m:
                start, count = int(m.group(1)), int(m.group(2) or "1")
                files.setdefault(current, set()).update(range(start, start + count))
    return {f: lines for f, lines in files.items() if lines}


def statements(path: Path):
    """Return (executable lines, first_line mapper) per coverage.py's parser."""
    from coverage.python import PythonParser

    parser = PythonParser(
        filename=str(path),
        exclude=r"#\s*(pragma|PRAGMA)[:\s]?\s*(no|NO)\s*(cover|COVER)",
    )
    parser.parse_source()
    return parser.statements, parser.first_line


def measure(
    changed: dict[str, set[int]], measured: dict[str, dict[int, int]] | None, root: Path
):
    """Return per-file (covered, total, uncovered lines)."""
    results = {}
    for name, lines in sorted(changed.items()):
        path = root / name
        stmts, first_line = statements(path)
        report = (measured or {}).get(name)
        executable = set(report) if report is not None else stmts
        hits = report or {}
        targets = {first_line(n) for n in lines} & executable
        if not targets:
            continue
        uncovered = sorted(n for n in targets if hits.get(n, 0) <= 0)
        results[name] = (len(targets) - len(uncovered), len(targets), uncovered)
    return results


def ranges(nums: list[int]) -> str:
    out, start, prev = [], None, None
    for n in nums + [None]:
        if start is None:
            start = prev = n
        elif n is not None and n == prev + 1:
            prev = n
        else:
            out.append(str(start) if start == prev else f"{start}-{prev}")
            start = prev = n
    return ", ".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument(
        "--base",
        required=True,
        help="commit to diff from, e.g. HEAD^1 on a PR merge commit",
    )
    ap.add_argument(
        "--coverage",
        type=Path,
        required=True,
        help="coverage.xml; may be absent when no test was selected",
    )
    ap.add_argument("--min", type=float, default=80.0)
    ap.add_argument(
        "--enforce", action="store_true", help="fail below --min instead of warning"
    )
    ap.add_argument("--root", type=Path, default=Path("."))
    args = ap.parse_args(argv)

    try:
        changed = changed_lines(args.base, args.root)
        measured = (
            read_cobertura(args.coverage, args.root)
            if args.coverage.is_file()
            else None
        )
        results = measure(changed, measured, args.root)
    except (RuntimeError, ValueError, OSError, SyntaxError) as e:
        print(f"::error title=Diff coverage::{e}")
        return 2

    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not results:
        msg = "Diff coverage: no executable Python line changed under src/gaia or hub/agents."
        print(msg)
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as f:
                f.write(f"## Diff coverage\n\n{msg}\n")
        return 0

    covered = sum(c for c, _, _ in results.values())
    total = sum(t for _, t, _ in results.values())
    pct = 100.0 * covered / total
    note = (
        ""
        if measured is not None
        else "\n\nNo selected test ran, so no changed line was covered.\n"
    )
    lines = [
        "## Diff coverage",
        "",
        f"**{pct:.1f}%** of {total} changed Python statements are run by the selected tests (minimum {args.min:g}%).{note}",
        "",
        "| File | Covered | Uncovered lines |",
        "| --- | ---: | --- |",
    ]
    for name, (c, t, unc) in results.items():
        lines.append(f"| `{name}` | {c}/{t} | {ranges(unc) or '—'} |")
    text = "\n".join(lines) + "\n"
    print(text)
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as f:
            f.write(text)

    if pct + 1e-9 >= args.min:
        return 0
    msg = f"{pct:.1f}% of the changed Python lines are tested (minimum {args.min:g}%). Add tests that run the lines listed in the job summary."
    if args.enforce:
        print(f"::error title=Diff coverage::{msg}")
        return 1
    print(f"::warning title=Diff coverage::{msg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
