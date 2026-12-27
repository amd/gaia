# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Judge a user-experience measurement against ``eval/ux_gates.json``.

The table is the only place a limit lives: each metric says what the user feels,
which check measures it, its limit per case, and why. A check measures a value and
hands it here::

    from util.ux_gates import gate

    gate("reread_tokens").check("ui/llamacpp/full/message-2", 61)

which raises :class:`UxGateFailure`, naming the metric, the value, the limit, what
the user would feel and how to run it again. Set ``UX_GATES_OUT`` to a file to keep
every measurement, one JSON line each: the spread of several runs comes from it.

A case is a path such as ``ui/loom/full/message-2``; a metric's ``limits`` map
patterns (``*`` matches anything) to limits, and the first that matches wins.

Print the table with ``python util/ux_gates.py``, or summarize a measurements file
with ``python util/ux_gates.py --measured measured.jsonl``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Dict, List, Optional

TABLE = Path(__file__).resolve().parents[1] / "eval" / "ux_gates.json"
OUT_ENV = "UX_GATES_OUT"


class UxGateFailure(AssertionError):
    """A measurement past its limit."""


def load(path: Path = TABLE) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Gate:
    """One metric of the table."""

    row: Dict[str, Any]
    rerun: str

    def limit(self, case: str) -> float:
        for pattern, limit in self.row["limits"].items():
            if fnmatchcase(case, pattern):
                return limit
        raise KeyError(
            f"{self.row['id']} has no limit for {case!r}: add one to {TABLE.name}, "
            "set from a measured run."
        )

    def known_issue(self, case: str) -> Optional[int]:
        """The open issue that makes *case* fail today, or None."""
        for known in self.row.get("expected_failures", []):
            if fnmatchcase(case, known["case"]):
                return known["issue"]
        return None

    def check(self, case: str, value: float) -> None:
        """Record *value* and raise when it is past the limit for *case*."""
        limit, unit = self.limit(case), self.row["unit"]
        if not math.isfinite(value) or (unit == "ms" and value < 0):
            raise UxGateFailure(
                f"Invalid measurement for {self.row['id']} [{case}]: {value}"
            )
        out = os.environ.get(OUT_ENV)
        if out:
            line = {"metric": self.row["id"], "case": case, "value": value}
            with open(out, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({**line, "limit": limit}) + "\n")
        if value > limit:
            raise UxGateFailure(
                f"{self.row['id']} [{case}] is {value:g} {unit}, past its limit of "
                f"{limit:g} {unit}.\n"
                f"  What the user feels: {self.row['feels']}\n"
                f"  Why this limit: {self.row['why']}\n"
                f"  Run it again: {self.rerun}\n"
                f"  Limits live in eval/{TABLE.name}; raise one only with a reason in the PR."
            )


def gate(metric: str) -> Gate:
    table = load()
    for row in table["metrics"]:
        if row["id"] == metric:
            return Gate(row, table["checks"][row["check"]]["rerun"])
    raise KeyError(f"no metric {metric!r} in {TABLE}")


def table_markdown(table: Dict[str, Any]) -> str:
    lines = ["| Metric | What the user feels | Check | Limits |", "|---|---|---|---|"]
    for row in table["metrics"]:
        limits = ", ".join(
            f"{'' if case == '*' else case + ': '}{limit:g} {row['unit']}"
            for case, limit in row["limits"].items()
        )
        lines.append(f"| `{row['id']}` | {row['feels']} | {row['check']} | {limits} |")
    return "\n".join(lines)


def measured_markdown(lines: List[Dict[str, Any]]) -> str:
    """Median and spread of each case in a measurements file."""
    cases: Dict[Any, List[Dict[str, Any]]] = {}
    for line in lines:
        cases.setdefault((line["metric"], line["case"]), []).append(line)
    out = ["| Metric | Case | Runs | Median | Min to max | Limit |", "|---|---|--:|--:|--:|--:|"]  # fmt: skip
    for (metric, case), rows in sorted(cases.items()):
        values = [r["value"] for r in rows]
        out.append(
            f"| {metric} | {case} | {len(values)} | {statistics.median(values):g} | "
            f"{min(values):g} to {max(values):g} | {rows[-1]['limit']:g} |"
        )
    return "\n".join(out)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--measured", type=Path, help=f"summarize a file {OUT_ENV} wrote"
    )
    args = parser.parse_args(argv)
    if args.measured is None:
        print(table_markdown(load()))
        return 0
    text = args.measured.read_text(encoding="utf-8")
    print(measured_markdown([json.loads(x) for x in text.splitlines() if x.strip()]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
