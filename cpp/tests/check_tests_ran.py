#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Fail when a C++ test file's tests did not run, whatever ctest's exit code says.

ctest is green when a test file was never added to the build, and when every
test in it skipped itself: neither is a failure to ctest. This reads the tests
each ``cpp/tests/test_*.cpp`` declares and the JUnit report of the run
(``ctest --output-junit``), and fails when:

  * a test file has no test that ran (it is not linked into tests_mock, or all
    of its tests skipped);
  * a test in a strict file (the gaiacode suites and the undo recording they
    rely on) is missing from the report or was skipped. Those must run on every
    platform gaiacode ships on.

New test files are found by name, so nothing here lists them.

Usage::

    ctest --test-dir cpp/build -C Release --output-junit ctest-junit.xml
    python cpp/tests/check_tests_ran.py --junit cpp/build/ctest-junit.xml

Exit code 0 when the rules hold, 1 when one is broken, 2 on a usage error.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Set

TESTS_DIR = Path(__file__).resolve().parent
#: Every test these files declare must run, with no skips, on every platform.
STRICT = ("test_gaiacode*.cpp", "test_file_snapshots.cpp")
DECLARED = re.compile(r"^\s*(?:TEST|TEST_F|TEST_P)\(\s*(\w+)\s*,\s*(\w+)\s*\)")
#: A declaration whose arguments continue on the next line.
OPENED = re.compile(r"^\s*(?:TEST|TEST_F|TEST_P)\([^)]*$")


#: Platform macros this script can decide; a block on any other condition is not required.
PLATFORM_MACROS = {
    "_WIN32": sys.platform == "win32",
    "__APPLE__": sys.platform == "darwin",
    "__linux__": sys.platform.startswith("linux"),
}
CONDITION = re.compile(r"^\s*#\s*(ifdef|ifndef|if|elif|else|endif)\b(.*)$")
DEFINED = re.compile(r"^\s*(!?)\s*defined\s*\(?\s*(\w+)\s*\)?\s*$")


def _holds(directive: str, rest: str) -> Optional[bool]:
    """Whether the block is compiled here: True, False, or None when it can't be told."""
    rest = rest.split("//")[0].strip()
    if directive in ("ifdef", "ifndef"):
        known = PLATFORM_MACROS.get(rest)
        return None if known is None else known == (directive == "ifdef")
    match = DEFINED.match(rest)
    if not match or match.group(2) not in PLATFORM_MACROS:
        return None
    return PLATFORM_MACROS[match.group(2)] != bool(match.group(1))


def declared_tests(path: Path) -> List[str]:
    """``Suite.Name`` for each test the file compiles on this platform, in order.

    A test inside ``#ifndef _WIN32`` is not expected on Windows; one inside a
    condition this script can't decide is left out rather than demanded.
    """
    tests: List[str] = []
    stack: List[Optional[bool]] = []
    carried = ""
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = carried + line
        carried = line + " " if OPENED.match(line) else ""
        if carried:
            continue
        condition = CONDITION.match(line)
        if condition:
            directive, rest = condition.groups()
            if directive in ("if", "ifdef", "ifndef"):
                stack.append(_holds(directive, rest))
            elif directive == "else" and stack:
                stack[-1] = None if stack[-1] is None else not stack[-1]
            elif directive == "elif" and stack:
                stack[-1] = None
            elif directive == "endif" and stack:
                stack.pop()
            continue
        declared = DECLARED.match(line)
        if declared and all(state is True for state in stack):
            tests.append(f"{declared.group(1)}.{declared.group(2)}")
    return tests


def base_name(reported: str) -> str:
    """``Suite.Name`` from a reported name; parameterised tests add a prefix and an index."""
    parts = reported.split("/")
    for part in parts:
        if "." in part:
            return part
    return reported


def read_report(path: Path) -> Dict[str, Set[str]]:
    """Reported outcomes per ``Suite.Name``: any of ``ran`` and ``skipped``."""
    outcomes: Dict[str, Set[str]] = {}
    for case in ET.parse(path).getroot().iter("testcase"):
        skipped = case.find("skipped") is not None or case.get("status") in (
            "notrun",
            "disabled",
        )
        outcomes.setdefault(base_name(case.get("name", "")), set()).add(
            "skipped" if skipped else "ran"
        )
    return outcomes


def is_strict(file_name: str) -> bool:
    return any(fnmatch.fnmatch(file_name, pattern) for pattern in STRICT)


def check(tests_dir: Path, outcomes: Dict[str, Set[str]]) -> List[str]:
    """Every broken rule, as one line each; empty when the run covered the files."""
    problems: List[str] = []
    files = sorted(tests_dir.glob("test_*.cpp"))
    if not files:
        return [f"no test_*.cpp files under {tests_dir}"]
    for path in files:
        declared = declared_tests(path)
        if not declared:
            # Nothing it declares is compiled on this platform.
            continue
        ran = [t for t in declared if "ran" in outcomes.get(t, ())]
        if not ran:
            reported = [t for t in declared if t in outcomes]
            why = (
                "every one of its tests was skipped"
                if reported
                else "none of its tests is in the report: add the file to tests_mock in cpp/CMakeLists.txt"
            )
            problems.append(f"{path.name}: no test ran ({why})")
            continue
        if not is_strict(path.name):
            continue
        for test in declared:
            seen = outcomes.get(test)
            if not seen:
                problems.append(f"{path.name}: {test} is not in the report")
            elif "skipped" in seen:
                problems.append(
                    f"{path.name}: {test} was skipped; a gaiacode test must run on every platform"
                )
    return problems


def summary(tests_dir: Path, outcomes: Dict[str, Set[str]]) -> str:
    lines = ["| Test file | Declared | Ran | Skipped |", "|---|---|---|---|"]
    for path in sorted(tests_dir.glob("test_*.cpp")):
        if not is_strict(path.name):
            continue
        declared = declared_tests(path)
        ran = sum(1 for t in declared if outcomes.get(t) == {"ran"})
        skipped = sum(1 for t in declared if "skipped" in outcomes.get(t, ()))
        lines.append(f"| {path.name} | {len(declared)} | {ran} | {skipped} |")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--junit", required=True, help="ctest --output-junit report")
    parser.add_argument(
        "--tests-dir", default=str(TESTS_DIR), help="folder of test_*.cpp files"
    )
    args = parser.parse_args(argv)

    report = Path(args.junit)
    if not report.is_file():
        print(
            f"error: no JUnit report at {report}; run ctest with --output-junit",
            file=sys.stderr,
        )
        return 2
    outcomes = read_report(report)
    if not outcomes:
        print(f"error: {report} lists no tests", file=sys.stderr)
        return 2

    tests_dir = Path(args.tests_dir)
    table = summary(tests_dir, outcomes)
    print(table)
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write("### gaiacode tests in this run\n\n" + table + "\n")

    problems = check(tests_dir, outcomes)
    for problem in problems:
        print(
            f"::error::{problem}"
            if os.environ.get("GITHUB_ACTIONS")
            else f"error: {problem}"
        )
    if problems:
        return 1
    print(f"ok: every test file ran ({len(outcomes)} tests in the report)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
