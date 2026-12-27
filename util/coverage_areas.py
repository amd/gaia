#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Roll a coverage report up into per-area line counts.

Reads one report and writes ``coverage-areas-<lang>.json``: a list of
``{"lang", "area", "lines", "covered"}``, one entry per area the report
touches. ``util/coverage_ratchet.py`` compares that file with
``tests/coverage-baseline.json``, and the admin dashboard charts it.

    python util/coverage_areas.py cobertura coverage.xml --lang python --out a.json
    python util/coverage_areas.py go tui/coverage.out --lang go --out a.json
    python util/coverage_areas.py lcov coverage/lcov.info --lang vitest \\
        --base-dir src/gaia/apps/webui --out a.json

"lines" are executable lines for Cobertura and lcov, and statements for Go's
profile. A file outside every area is left out and named on stderr.

Stdlib only: it runs in CI jobs that install nothing else.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

# Python packages that get an area of their own; the rest of src/gaia is "other".
PYTHON_AREAS = ("agents", "ui", "llm", "installer", "rag")
GO_MODULE = "github.com/amd/gaia/tui"
GO_DIR = "tui"


def area_for(path: str) -> str | None:
    """Return the area a repo-relative POSIX path belongs to, or None."""
    p = path.replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    if p.startswith("src/gaia/apps/webui/src/"):
        return "webui/renderer"
    if p.startswith("src/gaia/apps/webui/"):
        return "webui/electron"
    if p.startswith("src/gaia/"):
        top = p[len("src/gaia/") :].split("/", 1)
        if len(top) == 2 and top[0] in PYTHON_AREAS:
            return f"src/gaia/{top[0]}"
        return "src/gaia/other"
    parts = p.split("/")
    if len(parts) >= 4 and parts[0] == "hub" and parts[1] == "agents":
        if parts[3] == "python":
            return f"hub/agents/{parts[2]}/python"
        return None
    if p.startswith("tui/third_party/"):
        return None
    if p.startswith("tui/internal/ui/"):
        return "tui/internal/ui"
    if p.startswith("tui/"):
        return "tui/other"
    if p.startswith("workers/"):
        return "workers"
    return None


def _repo_relative(path: str, root: Path) -> str | None:
    """Make an absolute path relative to root; None when it lies outside."""
    try:
        rel = Path(os.path.abspath(path)).relative_to(Path(os.path.abspath(root)))
    except ValueError:
        return None
    return rel.as_posix()


def _join(base: str, name: str) -> str:
    return str(PurePosixPath(base.replace("\\", "/")) / name.replace("\\", "/"))


def read_cobertura(report: Path, root: Path) -> dict[str, dict[int, int]]:
    """Map repo-relative file -> {line: hits} from a Cobertura XML (coverage.py)."""
    try:
        tree = ET.parse(report)
    except ET.ParseError as e:
        raise ValueError(f"{report} is not valid Cobertura XML: {e}") from e
    sources = []
    for s in tree.getroot().iter("source"):
        text = (s.text or "").strip()
        if not text:
            continue
        rel = _repo_relative(text, root) if os.path.isabs(text) else text
        if rel is not None:
            sources.append("" if rel == "." else rel)
    if not sources:
        sources = [""]
    files: dict[str, dict[int, int]] = {}
    for cls in tree.getroot().iter("class"):
        name = cls.get("filename", "")
        if os.path.isabs(name):
            rel = _repo_relative(name, root)
            candidates = [rel] if rel else []
        else:
            candidates = [_join(s, name) if s else name for s in sources]
        # Several sources: the file is under whichever one holds it.
        path = next((c for c in candidates if (root / c).is_file()), None)
        if path is None:
            if len(candidates) == 1:
                path = candidates[0]
            else:
                raise ValueError(
                    f"{report}: cannot tell which <source> holds {name!r} "
                    f"(none of {candidates} exists under {root})"
                )
        lines = files.setdefault(path, {})
        for line in cls.iter("line"):
            num = int(line.get("number", "0"))
            hits = int(line.get("hits", "0"))
            lines[num] = max(lines.get(num, 0), hits)
    return files


def read_lcov(report: Path, root: Path, base_dir: Path) -> dict[str, dict[int, int]]:
    """Map repo-relative file -> {line: hits} from an lcov tracefile."""
    files: dict[str, dict[int, int]] = {}
    totals: dict[str, tuple[int, int]] = {}
    current: str | None = None
    lf = lh = None
    for raw in report.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("SF:"):
            name = line[3:]
            full = name if os.path.isabs(name) else os.path.join(base_dir, name)
            current = _repo_relative(full, root)
            if current is None:
                print(
                    f"coverage_areas: {name} is outside {root}; skipped",
                    file=sys.stderr,
                )
            else:
                files.setdefault(current, {})
            lf = lh = None
        elif current is None:
            continue
        elif line.startswith("DA:"):
            num, hits = line[3:].split(",")[:2]
            lines = files[current]
            n = int(num)
            lines[n] = max(lines.get(n, 0), int(float(hits)))
        elif line.startswith("LF:"):
            lf = int(line[3:])
        elif line.startswith("LH:"):
            lh = int(line[3:])
        elif line == "end_of_record":
            # A record with totals but no DA lines still counts; its line
            # numbers are stand-ins, since only the counts are summed.
            if not files[current] and lf is not None and lh is not None:
                totals[current] = (lf, lh)
            current = None
    for path, (lf_, lh_) in totals.items():
        files[path] = {i: (1 if i <= lh_ else 0) for i in range(1, lf_ + 1)}
    return files


def read_go(
    report: Path, module: str = GO_MODULE, go_dir: str = GO_DIR
) -> dict[str, dict[str, int]]:
    """Map repo-relative file -> {block: statements, ...} hit status from a Go profile.

    ``-coverpkg=./...`` writes each block once per test binary, so a block is
    covered when any binary ran it and its statements count once.
    """
    text = report.read_text(encoding="utf-8").splitlines()
    if not text or not text[0].startswith("mode:"):
        raise ValueError(f"{report} is not a Go coverage profile (no 'mode:' line)")
    stmts: dict[tuple[str, str], int] = {}
    hit: dict[tuple[str, str], bool] = {}
    for raw in text[1:]:
        if not raw.strip():
            continue
        try:
            loc, n, count = raw.rsplit(" ", 2)
            name, block = loc.rsplit(":", 1)
        except ValueError as e:
            raise ValueError(f"{report}: bad profile line {raw!r}") from e
        if name.startswith(module + "/"):
            name = f"{go_dir}/{name[len(module) + 1:]}"
        key = (name, block)
        stmts[key] = int(n)
        hit[key] = hit.get(key, False) or int(count) > 0
    files: dict[str, dict[str, int]] = {}
    for (name, block), n in stmts.items():
        files.setdefault(name, {})[block] = n if hit[(name, block)] else -n
    return files


def summarize(lang: str, files: dict, statements: bool = False) -> list[dict]:
    """Roll per-file data up into sorted area entries."""
    areas: dict[str, list[int]] = {}
    skipped = []
    for path, data in files.items():
        area = area_for(path)
        if area is None:
            skipped.append(path)
            continue
        acc = areas.setdefault(area, [0, 0])
        if statements:
            acc[0] += sum(abs(v) for v in data.values())
            acc[1] += sum(v for v in data.values() if v > 0)
        else:
            acc[0] += len(data)
            acc[1] += sum(1 for h in data.values() if h > 0)
    if skipped:
        shown = ", ".join(sorted(skipped)[:5])
        more = f" and {len(skipped) - 5} more" if len(skipped) > 5 else ""
        print(
            f"coverage_areas: {len(skipped)} file(s) outside every area: {shown}{more}",
            file=sys.stderr,
        )
    return [
        {"lang": lang, "area": a, "lines": n, "covered": c}
        for a, (n, c) in sorted(areas.items())
        if n > 0
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("format", choices=["cobertura", "lcov", "go"])
    ap.add_argument("report", type=Path)
    ap.add_argument("--lang", required=True, help="python, go, jest or vitest")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--root", type=Path, default=Path("."), help="repository root")
    ap.add_argument(
        "--base-dir", type=Path, help="lcov: the directory relative SF paths start from"
    )
    args = ap.parse_args(argv)

    if not args.report.is_file():
        print(
            f"::error::coverage report {args.report} does not exist; the coverage run did not finish",
            file=sys.stderr,
        )
        return 1
    try:
        if args.format == "cobertura":
            entries = summarize(args.lang, read_cobertura(args.report, args.root))
        elif args.format == "lcov":
            entries = summarize(
                args.lang, read_lcov(args.report, args.root, args.base_dir or args.root)
            )
        else:
            entries = summarize(args.lang, read_go(args.report), statements=True)
    except ValueError as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1
    if not entries:
        print(
            f"::error::{args.report} covers no file in any area; check the report's paths against --root/--base-dir",
            file=sys.stderr,
        )
        return 1
    args.out.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    for e in entries:
        pct = 100.0 * e["covered"] / e["lines"]
        print(
            f"{e['lang']:8} {e['area']:28} {pct:6.2f}%  ({e['covered']}/{e['lines']})"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
