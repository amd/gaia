# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Time every computer-use verb against this PC's real providers.

Read-only by default. ``--changes`` also times set and undo on a few harmless
settings and restores each one. Prints a table and exits non-zero when a verb
is over its budget, so it can gate a release.

    python util/bench_computer_use.py            # reads only
    python util/bench_computer_use.py --changes  # reads, plus set and undo
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from typing import Callable, Dict, List, Tuple

from gaia.computer import Computer, Gate, Level, PersonApproval
from gaia.computer.errors import ComputerError
from gaia.computer.providers import platform_providers

#: Budgets in milliseconds: (warm median, cold first call).
BUDGETS: Dict[str, Tuple[float, float]] = {
    "find": (150.0, 1500.0),
    "get": (50.0, 500.0),
    "set": (300.0, 800.0),
    "undo": (300.0, 800.0),
    "save": (50.0, 300.0),
    "restore": (300.0, 800.0),
}


def timed(fn: Callable[[], object]) -> Tuple[float, object]:
    start = time.perf_counter()
    try:
        out = fn()
    except ComputerError as e:
        out = e
    return (time.perf_counter() - start) * 1000, out


def measure(
    label: str, verb: str, fn: Callable[[], object], runs: int, rows: List[tuple]
) -> None:
    cold, out = timed(fn)
    warm = [timed(fn)[0] for _ in range(runs)]
    median = statistics.median(warm) if warm else cold
    budget_warm, budget_cold = BUDGETS[verb]
    failed = isinstance(out, ComputerError)
    over = median > budget_warm or cold > budget_cold
    rows.append(
        (label, cold, median, max(warm) if warm else cold, budget_warm, failed, over)
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--changes", action="store_true", help="also time set and undo")
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()

    start = time.perf_counter()
    providers = platform_providers()
    gate = Gate()
    gate.set_level(Level.SYSTEM, PersonApproval("benchmark"), keep=False)
    computer = Computer(providers, gate=gate)
    startup_ms = (time.perf_counter() - start) * 1000
    rows: List[tuple] = []

    for kind in computer.kinds():
        if any(
            p.level is Level.APPS for p in computer._by_kind[kind]
        ):  # pylint: disable=protected-access
            continue
        measure(
            f"find {kind}", "find", lambda k=kind: computer.find(k), args.runs, rows
        )
        first = computer.find(kind, limit=1)["results"]
        if first:
            address = first[0]["address"]
            measure(
                f"get  {kind}",
                "get",
                lambda a=address: computer.get(a),
                args.runs,
                rows,
            )
    measure(
        "find setting 'dark'",
        "find",
        lambda: computer.find("setting", "dark"),
        args.runs,
        rows,
    )
    measure(
        "find app 'note'", "find", lambda: computer.find("app", "note"), args.runs, rows
    )
    measure("save layout", "save", lambda: computer.save("layout"), args.runs, rows)
    handle = computer.save("layout").get("handle")
    if handle:
        measure(
            "restore layout (nothing moved)",
            "restore",
            lambda: computer.restore(handle),
            2,
            rows,
        )

    if args.changes:
        for address, flip in (
            ("setting:mute", None),
            ("setting:volume", "37"),
            ("setting:transparency", None),
        ):
            try:
                current = computer.get(address, "value")["value"]
            except ComputerError:
                continue
            new = flip or (
                "off" if str(current).lower() in ("on", "true", "1") else "on"
            )
            try:
                ms, _ = timed(lambda a=address, v=new: computer.set(a, "value", v))
                rows.append(
                    (
                        f"set  {address}",
                        ms,
                        ms,
                        ms,
                        BUDGETS["set"][0],
                        False,
                        ms > BUDGETS["set"][1],
                    )
                )
            finally:
                ms, out = timed(lambda: computer.restore("last"))
                rows.append(
                    (
                        f"undo {address}",
                        ms,
                        ms,
                        ms,
                        BUDGETS["undo"][0],
                        isinstance(out, ComputerError),
                        ms > BUDGETS["undo"][1],
                    )
                )

    computer.close()
    print(
        f"\nstart-up (load and probe {len(providers)} providers): {startup_ms:.0f} ms"
        + (
            f"   withdrawn: {', '.join(computer.unavailable)}"
            if computer.unavailable
            else ""
        )
    )
    print(f"\n{'operation':34} {'first':>8} {'median':>8} {'worst':>8} {'budget':>8}")
    for label, cold, median, worst, budget, failed, over in rows:
        flag = "  ERROR" if failed else ("  OVER BUDGET" if over else "")
        print(
            f"{label:34} {cold:7.0f}  {median:7.0f}  {worst:7.0f}  {budget:7.0f}{flag}"
        )
    bad = [r for r in rows if r[5] or r[6]]
    print(f"\n{len(rows) - len(bad)}/{len(rows)} within budget")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
