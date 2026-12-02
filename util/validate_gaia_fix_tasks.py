#!/usr/bin/env python
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Prove every ``gaia-fixes`` (or ``gaia-features``) task can be failed and passed.

For each task: check out the commit before the fix, write the fix's test files
over it and run them (they must fail), then apply the real fix and run them
again (they must pass). A task that passes before the fix measures nothing; one
that fails after it can never be solved.

    python util/validate_gaia_fix_tasks.py                 # every task
    python util/validate_gaia_fix_tasks.py --tasks gf-8137 # some
    python util/validate_gaia_fix_tasks.py --suite gaia-features
    python util/validate_gaia_fix_tasks.py --gaia-url /path/to/a/clone

Exits 1 when any task is invalid.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Tuple

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from gaia.eval import flagship_tasks  # noqa: E402
from gaia.eval.bench import config as bench_config  # noqa: E402
from gaia.eval.bench import gaiafix, therock  # noqa: E402


def _apply(workdir: Path, diff: str, already_there: List[str]) -> None:
    """Apply the fix, leaving out the test files the grader has already written."""
    skip = [f"--exclude={name}" for name in already_there]
    proc = subprocess.run(
        ["git", "apply", "--whitespace=nowarn", *skip, "-"],
        cwd=workdir,
        input=diff,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        raise gaiafix.GaiaFixError(
            f"the fix does not apply to its own base: {proc.stderr.strip()[:300]}"
        )


def check(task: flagship_tasks.Task, url: str, work_root: Path) -> Tuple[bool, str]:
    block = task.gaiafix
    with tempfile.TemporaryDirectory(prefix=f"gaia-fix-check-{task.id}-") as tmp:
        workdir = Path(tmp) / "gaia"
        therock.checkout(workdir, url, block["base"], block["merge"], work_root)
        passes_before, before = gaiafix.grade(workdir, url, block)
        if passes_before:
            return False, "its tests already pass before the fix"
        fix = therock.reference_diff(url, block["base"], block["merge"])
        _apply(workdir, fix, block["tests"])
        passes_after, after = gaiafix.run_tests(workdir, block["tests"])
        if not passes_after:
            return False, f"its tests fail with the real fix applied: {after}"
        return True, f"fails before ({before}); passes after"


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--suite",
        default=gaiafix.SUITE,
        choices=sorted(gaiafix.SUITE_TIERS),
        help=f"Which suite's tasks to check (default: {gaiafix.SUITE})",
    )
    parser.add_argument("--tasks", help="Comma-separated task ids (default: all)")
    parser.add_argument(
        "--gaia-url",
        default=None,
        help="Where to fetch GAIA's commits from (default: $GAIA_BENCH_GAIA_URL "
        f"or {bench_config.DEFAULT_GAIA_URL})",
    )
    parser.add_argument("--work-root", default=None, help="Where checkouts are cached")
    args = parser.parse_args(argv)

    config = bench_config.resolve(gaia_url=args.gaia_url, work_root=args.work_root)
    only = [t.strip() for t in args.tasks.split(",")] if args.tasks else None
    tasks = flagship_tasks.select(flagship_tasks.load_suite(args.suite), only)
    config.work_root.mkdir(parents=True, exist_ok=True)
    bad = 0
    for task in tasks:
        try:
            ok, why = check(task, config.gaia_url, config.work_root)
        except (gaiafix.GaiaFixError, therock.TheRockError) as exc:
            ok, why = False, str(exc)
        bad += not ok
        print(f"{'ok ' if ok else 'BAD'} {task.id}: {why}", flush=True)
    print(f"{len(tasks) - bad} of {len(tasks)} tasks are valid")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
