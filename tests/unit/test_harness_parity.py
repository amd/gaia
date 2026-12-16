# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The parity ledger: everything gaiapy does has a written outcome on the way to one harness.

Plan: docs/plans/harness-convergence.mdx.
"""

import ast
import json
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_LEDGER = _ROOT / "tests" / "fixtures" / "harness_parity.json"
_GAIACPP_TOOLS = _ROOT / "tests" / "fixtures" / "gaiacpp_tools.json"
_SIDECAR = _ROOT / "cpp" / "agents" / "gaiacpp" / "sidecar.cpp"
_MAIN = _ROOT / "cpp" / "agents" / "gaiacpp" / "main.cpp"
_GAIAPY = _ROOT / "hub" / "agents" / "gaia" / "python"
_OUTCOMES = {"ported", "twin", "port", "host", "retire"}
#: In order. From "converge" on nothing is owed and every retirement is approved.
_PHASES = ("ports", "converge", "delete")
_SECTIONS = (
    "tools",
    "skill_tools",
    "developer_tools",
    "features",
    "routes",
    "stdio_flags",
)
_FIX = "Give each a row in tests/fixtures/harness_parity.json (docs/plans/harness-convergence.mdx, section 5)."


def _ledger() -> dict:
    return json.loads(_LEDGER.read_text(encoding="utf-8"))


def _rows(doc: dict) -> dict:
    rows = {}
    for section in _SECTIONS:
        for name, row in doc[section].items():
            rows[f"{section}: {name}"] = row
    return rows


def _gaiacpp_tools() -> set:
    # Every tool gaiacpp registers is on this list (cpp/tests holds it to that),
    # so a name missing here is a tool gaiacpp does not have. The other
    # direction is HarnessParityLedger in cpp/tests/test_parity_guards.cpp.
    return set(json.loads(_GAIACPP_TOOLS.read_text(encoding="utf-8"))["tools"])


def _gaiapy_tools() -> set:
    from gaiapy import tool_bundles

    names = set(tool_bundles.FULL_CORE_TOOLS)
    for bundle in tool_bundles.FULL_BUNDLES:
        names |= set(bundle.members)
    return names


def _decorated_tools(path: Path) -> set:
    """Functions in *path* registered with ``@tool`` or ``@tool(...)``."""
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            target = dec.func if isinstance(dec, ast.Call) else dec
            label = getattr(target, "id", None) or getattr(target, "attr", None)
            if label == "tool":
                names.add(node.name)
    return names


def _same(found: set, ledger: set, what: str) -> None:
    assert not found - ledger, f"{what} with no row: {sorted(found - ledger)}. {_FIX}"
    assert (
        not ledger - found
    ), f"ledger rows for {what} that no longer exist: {sorted(ledger - found)}"


def test_every_gaiapy_tool_has_an_outcome():
    _same(_gaiapy_tools(), set(_ledger()["tools"]), "gaiapy tools")


def test_every_tool_a_skill_ships_has_an_outcome():
    found = {}
    for path in sorted((_ROOT / "hub" / "skills").glob("*/tools.py")):
        for name in _decorated_tools(path):
            found[name] = path.parent.name
    assert found, "no skill tools found: the scan is looking in the wrong place"
    rows = _ledger()["skill_tools"]
    _same(set(found), set(rows), "tools shipped by a skill")
    wrong = {n: s for n, s in found.items() if rows[n].get("skill") != s}
    assert not wrong, f"rows naming the wrong skill: {wrong}"


def test_every_developer_tool_has_an_outcome():
    found = _decorated_tools(_GAIAPY / "gaiapy" / "engineering_tools.py")
    assert found, "no developer tools found: the scan is looking in the wrong place"
    _same(found, set(_ledger()["developer_tools"]), "developer-mode tools")


def test_every_sidecar_route_has_an_outcome():
    spec = json.loads((_GAIAPY / "openapi.gaia.json").read_text(encoding="utf-8"))
    found = {
        f"{method.upper()} {path}"
        for path, methods in spec["paths"].items()
        for method in methods
    }
    rows = _ledger()["routes"]
    _same(found, set(rows), "gaiapy sidecar routes")
    sidecar = _SIDECAR.read_text(encoding="utf-8")
    missing = []
    for route, row in rows.items():
        if row["outcome"] != "ported":
            continue
        method, path = route.split(" ", 1)
        literal = re.sub(r"\{[a-z_]+\}", "([^/]+)", path)
        call = f"server_.{method.capitalize()}("
        if not any(
            call + quote + literal + close in sidecar
            for quote, close in (('"', '"'), ('R"(', ')"'))
        ):
            missing.append(route)
    assert not missing, f"the ledger credits gaiacpp with routes it lacks: {missing}"


def test_every_stdio_flag_has_an_outcome():
    stdio = (_GAIAPY / "gaiapy" / "stdio.py").read_text(encoding="utf-8")
    found = set(re.findall(r'add_argument\(\s*"(--[a-z-]+)"', stdio))
    rows = _ledger()["stdio_flags"]
    _same(found, set(rows), "gaiapy --stdio flags")
    main = _MAIN.read_text(encoding="utf-8")
    missing = []
    for flag, row in rows.items():
        theirs = {"ported": flag, "twin": row.get("gaiacpp")}.get(row["outcome"])
        if theirs and f'"{theirs}"' not in main:
            missing.append(f"{flag} -> {theirs}")
    assert not missing, f"the ledger credits gaiacpp with flags it lacks: {missing}"


def test_the_contract_versions_are_the_ones_in_the_source():
    contract = _ledger()["contract"]
    server = (_GAIAPY / "gaiapy" / "server.py").read_text(encoding="utf-8")
    gaiapy = re.search(r'^API_VERSION\s*=\s*"([^"]+)"', server, re.M).group(1)
    gaiacpp = re.search(
        r'kApiVersion\s*=\s*"([^"]+)"', _SIDECAR.read_text(encoding="utf-8")
    ).group(1)
    assert contract == {"gaiapy": gaiapy, "gaiacpp": gaiacpp}, (
        "a sidecar contract version changed. Give whatever the bump added a row "
        "in tests/fixtures/harness_parity.json, then record the new version there."
    )


def test_a_ported_feature_points_at_code_that_exists():
    missing = []
    for name, row in _ledger()["features"].items():
        if row["outcome"] != "ported":
            continue
        evidence = row.get("evidence") or {}
        path = _ROOT / evidence.get("file", "missing")
        if not path.is_file() or evidence.get("text", "\0") not in path.read_text(
            encoding="utf-8"
        ):
            missing.append(name)
    assert not missing, f"no such text in gaiacpp's source for: {missing}"


def test_every_row_is_well_formed():
    doc = _ledger()
    assert doc["phase"] in _PHASES
    for name, row in _rows(doc).items():
        assert row["outcome"] in _OUTCOMES, name
        if row["outcome"] == "twin":
            assert row.get("gaiacpp"), f"{name}: a twin names its gaiacpp tool"
        if row["outcome"] == "port":
            assert row.get("batch"), f"{name}: an owed port names its batch"
        if row["outcome"] in ("host", "retire"):
            assert row.get("reason"), f"{name}: {row['outcome']} needs a reason"
        assert row.get("via") in (None, "toolhost"), name


def test_gaiacpp_registers_what_the_ledger_says_it_has():
    cpp = _gaiacpp_tools()
    # Guards the scan itself: an empty or misdirected scan would pass the loop below.
    assert {"file_read", "bash_execute", "web_search"} <= cpp
    tools = _ledger()["tools"]
    missing = []
    for name, row in tools.items():
        if row["outcome"] == "ported" and name not in cpp:
            missing.append(name)
        if row["outcome"] == "twin" and row["gaiacpp"] not in cpp:
            missing.append(f"{name} -> {row['gaiacpp']}")
        covered = row.get("covered_by")
        if covered and covered not in cpp:
            # A retired tool may point at one that is itself still owed.
            if tools.get(covered, {}).get("outcome") != "port":
                missing.append(f"{name} covered by {covered}")
    assert (
        not missing
    ), f"the ledger credits gaiacpp with tools it does not register: {missing}"
    stale = sorted(n for n, r in tools.items() if r["outcome"] == "port" and n in cpp)
    assert not stale, f"gaiacpp has these; mark them ported: {stale}"


def test_nothing_is_owed_or_unapproved_once_converging_starts():
    doc = _ledger()
    if doc["phase"] == "ports":
        pytest.skip("features are still being ported")
    rows = _rows(doc)
    owed = sorted(n for n, r in rows.items() if r["outcome"] == "port")
    assert not owed, f"still owed to gaiacpp: {owed}"
    unapproved = sorted(
        n for n, r in rows.items() if r["outcome"] == "retire" and not r.get("approved")
    )
    assert not unapproved, (
        "a retirement is a product decision: link the maintainer's yes in "
        f"'approved' for {unapproved}"
    )
    unsigned = sorted(
        n for n, r in rows.items() if r.get("needs_signoff") and not r.get("signoff")
    )
    assert not unsigned, f"shipped without the review the row asks for: {unsigned}"
