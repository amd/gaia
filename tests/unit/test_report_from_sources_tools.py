# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The report-from-sources skill's tools.py: manifest contract, registration, path rules.

The tools run through an agent, as they do for a user, so the agent's allowed
folders apply: a path outside them is refused, a folder approved this session
works.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from unittest.mock import patch

import pytest

pytest.importorskip("openpyxl")

from gaia.agents.base.agent import Agent  # noqa: E402
from gaia.agents.base.tools import _TOOL_REGISTRY  # noqa: E402
from gaia.security import PathValidator  # noqa: E402
from gaia.skills.audit import audit_skill  # noqa: E402
from gaia.skills.format import parse_skill_file  # noqa: E402
from gaia.skills.loader import (  # noqa: E402
    register_skill_tools,
    unregister_skill_tools,
)
from gaia.skills.manager import SkillManager  # noqa: E402

SKILL_DIR = (
    Path(__file__).resolve().parents[2] / "hub" / "skills" / "report-from-sources"
)
TOOLS = ("inventory_data_files", "series_from_workbook", "chart_into_workbook")


class _HostAgent(Agent):
    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        pass

    def _create_console(self):
        from gaia.agents.base.console import AgentConsole

        return AgentConsole()


@pytest.fixture()
def data(tmp_path):
    """The folder the agent may use."""
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


@pytest.fixture()
def agent(tmp_path, data, monkeypatch):
    """An agent allowed into ``data`` only, with the skill loaded as bundled."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    root = tmp_path / "bundled"
    shutil.copytree(SKILL_DIR, root / SKILL_DIR.name)
    with patch("gaia.agents.base.agent.AgentSDK"):
        built = _HostAgent(silent_mode=True, skip_lemonade=True)
    validator = PathValidator(allowed_paths=[str(data)])
    validator.set_access_prompt(lambda path: False)  # the user says no
    built.path_validator = validator
    built._instance_tools = {}
    manager = SkillManager(
        agent_skill_dirs=[root],
        user_skills_root=tmp_path / "no-user-skills",
        include_claude_roots=False,
    )
    built.load_skill(SKILL_DIR.name, manager=manager)
    # The user allows the chart; the folder rules below still apply to it.
    monkeypatch.setattr(
        built.console,
        "confirm_tool_execution",
        lambda tool, args: tool == f"{SKILL_DIR.name}/chart_into_workbook",
    )
    yield built
    for name in list(built.loaded_skills):
        built.unload_skill(name)


@pytest.fixture()
def tools(agent):
    """Each tool as the agent calls it, by its bare name."""

    def call(name):
        return lambda *args, **kwargs: agent._execute_tool(
            f"{SKILL_DIR.name}/{name}", _named(name, args, kwargs)
        )

    return {name: call(name) for name in TOOLS}


def _named(name, args, kwargs):
    import inspect

    from gaia.agents.base.tools import _TOOL_REGISTRY as registry

    fn = registry[f"{SKILL_DIR.name}/{name}"]["function"]
    return dict(inspect.signature(fn).bind_partial(*args, **kwargs).arguments)


def test_manifest_matches_tools_py_and_registers_namespaced():
    skill = parse_skill_file(SKILL_DIR)
    assert tuple(skill.tool_names) == TOOLS
    before = dict(_TOOL_REGISTRY)
    try:
        registered = register_skill_tools(skill)
        assert sorted(registered) == sorted(f"report-from-sources/{t}" for t in TOOLS)
        for t in TOOLS:
            assert t not in _TOOL_REGISTRY, "skill tools must only appear namespaced"
    finally:
        unregister_skill_tools(skill.name)
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(before)


def test_skill_body_leads_with_the_tools():
    skill = parse_skill_file(SKILL_DIR)
    body = skill.body
    rules = body.split("## Procedure")[0]
    assert "Call `inventory_data_files(folder)` first" in rules
    assert "key-facts ledger" in rules and "Every number is sourced" in rules
    assert "series_from_workbook" in body and "chart_into_workbook" in body
    assert len(body) // 4 <= 1200
    refs = re.findall(r"`(references/[\w-]+\.md)`", body)
    assert len(refs) >= 5
    for ref in refs:
        assert (SKILL_DIR / ref).is_file(), ref
    inventory = (SKILL_DIR / "references" / "inventory.md").read_text(encoding="utf-8")
    assert "Fallback when the tool can't parse" in inventory
    checks = (SKILL_DIR / "references" / "coverage-checks.md").read_text(
        encoding="utf-8"
    )
    assert "def deliverable_lines" in checks and "UNTRACED" in checks


def _book(path: Path) -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Item", "2025Q4", "2026Q1", "2026Q2"])
    ws.append(["Revenue", 1.5, 2.5, 3.5])
    wb.save(path)
    return path


def test_relative_paths_are_refused(tools):
    out = tools["series_from_workbook"]("data.xlsx", ["Revenue"])
    assert out["status"] == "error"


def test_paths_outside_the_allowed_folders_are_refused(tools, data, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    src = _book(outside / "book.xlsx")
    out = tools["series_from_workbook"](str(src), ["Revenue"])
    assert out["status"] == "error" and "not in allowed paths" in out["error"]
    out = tools["inventory_data_files"](str(outside))
    assert out["status"] == "error" and "not in allowed paths" in out["error"]
    ok = _book(data / "book.xlsx")
    assert tools["series_from_workbook"](str(ok), ["Revenue"])["status"] == "success"
    refused = tools["chart_into_workbook"](
        str(outside / "c.xlsx"), str(ok), ["Revenue"]
    )
    assert refused["status"] == "error" and not (outside / "c.xlsx").exists()


def test_a_folder_approved_this_session_works(tools, agent, tmp_path):
    approved = tmp_path / "approved"
    approved.mkdir()
    src = _book(approved / "book.xlsx")
    agent.path_validator.add_allowed_path(str(approved))

    assert tools["inventory_data_files"](str(approved))["status"] == "success"
    assert tools["series_from_workbook"](str(src), ["Revenue"])["status"] == "success"
    out = tools["chart_into_workbook"](str(approved / "c.xlsx"), str(src), ["Revenue"])
    assert out["status"] == "success" and (approved / "c.xlsx").is_file()


def test_the_audit_allows_the_skill():
    assert audit_skill(SKILL_DIR).verdict == "ALLOW"


def test_inventory_skips_secret_files(tools, data):
    _book(data / "book.xlsx")
    (data / "credentials.json").write_text('{"data": [{"k": 1}]}', encoding="utf-8")
    out = tools["inventory_data_files"](str(data))
    assert [f["file"] for f in out["data_files"]] == ["book.xlsx"]
    assert any(n["file"] == "credentials.json" for n in out["not_read"])


def test_chart_tool_never_writes_the_source(tools, data):
    src = _book(data / "book.xlsx")
    before = src.read_bytes()
    out = tools["chart_into_workbook"](str(src), str(src), ["Revenue"])
    assert out["status"] == "error" and src.read_bytes() == before
    out = tools["chart_into_workbook"](str(data / "chart.csv"), str(src), ["Revenue"])
    assert out["status"] == "error"


def test_chart_keeps_a_gap_when_a_formula_has_no_saved_result(tools, data):
    from openpyxl import load_workbook

    src = _book(data / "book.xlsx")
    wb = load_workbook(src)
    wb.active["C2"] = "=B2+1"
    wb.save(src)
    before = src.read_bytes()
    result = tools["series_from_workbook"](str(src), ["Revenue"])
    assert result["series"][0]["values"] == [1.5, None, 3.5]
    dest = data / "chart.xlsx"
    chart = tools["chart_into_workbook"](str(dest), str(src), ["Revenue"])
    assert chart["status"] == "success"
    assert "Sheet!C2" in " ".join(chart["notes"])
    sheet = load_workbook(dest).active
    assert sheet["A3"].value == "2026Q1" and sheet["B3"].value is None
    assert "no saved result" in sheet["A6"].value
    empty = data / "empty.xlsx"
    missing = tools["chart_into_workbook"](
        str(empty), str(src), ["Revenue"], periods="2026Q1"
    )
    assert missing["status"] == "error" and "Sheet!C2" in missing["error"]
    assert not empty.exists()
    assert src.read_bytes() == before


def test_chart_tool_round_trip_cites_the_source(tools, data):
    src = _book(data / "book.xlsx")
    out = tools["chart_into_workbook"](
        str(data / "chart.xlsx"),
        str(src),
        ["revenue"],
        periods="last 2",
        title="Revenue",
    )
    assert out["status"] == "success" and out["verified"]
    assert out["read_back"] == {"Revenue": [2.5, 3.5]}
    assert out["source"]["series"][0]["cell_range"] == "C2:D2"
    assert out["source"]["provenance"].startswith("Source: book.xlsx")


def test_lookup_errors_come_back_as_structured_results(tools, data):
    src = _book(data / "book.xlsx")
    out = tools["series_from_workbook"](str(src), ["Headcount"])
    assert out["status"] == "error" and out["problems"][0]["status"] == "not_found"
    out = tools["series_from_workbook"](str(src), ["Revenue"], periods="sometime")
    assert out["status"] == "error" and "last 12" in out["error"]
    out = tools["series_from_workbook"](str(data / "missing.xlsx"), ["Revenue"])
    assert "does not exist" in out["error"]
    # A string instead of a list still works: semicolons separate labels.
    out = tools["series_from_workbook"](str(src), "Revenue")
    assert out["status"] == "success"


@pytest.mark.parametrize(
    "orientation, ok",
    [
        ("periods_in_columns", True),
        (" Periods_In_Columns ", True),
        ("auto", True),
        ("", True),
        ("periods_in_rows", False),
        ("sideways", False),
    ],
)
def test_chart_tool_takes_the_same_orientation_as_the_reader(
    tools, data, orientation, ok
):
    src = _book(data / "book.xlsx")
    out_path = data / "chart.xlsx"
    read = tools["series_from_workbook"](str(src), ["Revenue"], orientation=orientation)
    charted = tools["chart_into_workbook"](
        str(out_path), str(src), ["Revenue"], orientation=orientation
    )
    assert read["status"] == charted["status"] == ("success" if ok else "error")
    assert out_path.is_file() == ok
    if not ok:
        assert charted["error"] == read["error"]
    if orientation == "sideways":
        assert "periods_in_rows" in charted["error"]


def test_tool_docstrings_state_the_scope_and_the_default():
    skill = parse_skill_file(SKILL_DIR)
    before = dict(_TOOL_REGISTRY)
    try:
        register_skill_tools(skill)
        docs = {
            t: _TOOL_REGISTRY[f"{SKILL_DIR.name}/{t}"]["function"].__doc__
            for t in TOOLS
        }
    finally:
        unregister_skill_tools(skill.name)
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(before)
    for name in TOOLS:
        assert "time series" in docs[name] or "time-series" in docs[name], name
    assert 'periods: Default "last 12"; also "all"' in docs["series_from_workbook"]
    assert 'default "last 12"' in docs["chart_into_workbook"]


def test_skill_body_has_a_short_path_and_bounds_the_reading():
    skill = parse_skill_file(SKILL_DIR)
    procedure = skill.body.split("## Procedure")[1]
    # The short path is the first thing in the procedure.
    assert procedure.strip().startswith(
        "**One or two sources and a small ask: do steps 1, 3 and 5 only.**"
    )
    assert (
        "do not page a long PDF to the end unless the ask covers the whole"
        in " ".join(procedure.split())
    )
    assert skill.gaia.pairs_with == ["office-docs", "slide-decks"]
    assert skill.description.endswith(
        "Pairs with office-docs and slide-decks, which write the file."
    )
    assert [d for d in skill.gaia.requirements.dependencies] == ["openpyxl>=3.1"]
    assert not (SKILL_DIR / "report_from_sources_lib" / "pptx_chart.py").exists()


def test_inventory_tool_puts_what_to_read_first(tools, data):
    _book(data / "kpi_2025.xlsx")
    out = tools["inventory_data_files"](str(data))
    assert list(out)[:5] == ["status", "folder", "summary", "datasets", "data_files"]
    assert out["datasets"][0]["newest"] == "kpi_2025.xlsx"
    # One data file instead of a folder: that file, in full.
    (data / "other.csv").write_text("month,v\n2026-01,1\n2026-02,2\n2026-03,3\n")
    one = tools["inventory_data_files"](str(data / "kpi_2025.xlsx"))
    assert [f["file"] for f in one["data_files"]] == ["kpi_2025.xlsx"]


def test_series_tool_reports_how_many_periods_exist(tools, data):
    src = _book(data / "book.xlsx")
    out = tools["series_from_workbook"](str(src), ["Revenue"], periods="last 2")
    assert out["periods"] == ["2026Q1", "2026Q2"]
    assert out["periods_available"]["count"] == 3
    assert set(out["chart_input"]) == {"categories", "series", "source"}


@pytest.mark.parametrize("quarter_columns", [True, False])
def test_years_align_across_wide_and_long_sheets(tools, data, quarter_columns):
    from openpyxl import Workbook

    wb = Workbook()
    wide = wb.active
    long = wb.create_sheet("Costs")
    long.append(["Period", "Expenses"])
    labels, values = ["Item"], ["Revenue"]
    for factor, year in enumerate(["2024", "2025"], start=1):
        for q in range(1, 5):
            period = f"{year}Q{q}"
            if quarter_columns:
                labels.append(period)
                values.append(10 * factor * q)
            long.append([period, factor * q])
        labels.append(year)
        values.append(100 * factor)
        long.append([year, 10 * factor])
    wide.append(labels)
    wide.append(values)
    src = str(data / "annual.xlsx")
    wb.save(src)
    names = ["Revenue", "Expenses"]
    result = tools["series_from_workbook"](src, names, periods="2025")
    assert result["periods"] == ["2025"]
    assert result["chart_input"]["series"] == {"Revenue": [200], "Expenses": [20]}
    assert result["series"][1]["cells"] == ["B11"]
    chart = tools["chart_into_workbook"](
        str(data / "chart.xlsx"), src, names, periods="2024:2025"
    )
    assert chart["status"] == "success" and chart["verified"]
    assert chart["read_back"] == {"Revenue": [100, 200], "Expenses": [10, 20]}


def test_mixed_period_list_returns_the_totals_without_combining_chart_axes(tools, data):
    from openpyxl import Workbook

    wb = Workbook()
    wb.active.append(["Item", "2025Q1", "2025Q2", "2025Q3", "2025Q4", "2025"])
    wb.active.append(["Revenue", 10, 20, 30, 40, 100])
    rows = wb.create_sheet("Costs")
    rows.append(["Period", "Expenses"])
    for i in range(1, 5):
        rows.append([f"2025Q{i}", i])
    rows.append(["2025", 10])
    src = str(data / "mixed.xlsx")
    wb.save(src)
    names = ["Revenue", "Expenses"]
    periods = "2025Q1, 2025"
    result = tools["series_from_workbook"](src, names, periods=periods)
    assert result["periods"] == ["2025Q1", "2025"]
    revenue, expenses = result["series"]
    assert revenue["values"] == [10, 100] and revenue["cells"] == ["B2", "F2"]
    assert expenses["values"] == [1, 10] and expenses["cells"] == ["B2", "B6"]
    assert result["frequency"] == "mixed" and "chart_input" not in result
    dest = data / "chart.xlsx"
    chart = tools["chart_into_workbook"](str(dest), src, names, periods=periods)
    assert chart["status"] == "error" and "separate charts" in chart["error"]
    assert not dest.exists()


def test_year_range_never_charts_quarters_as_annual_totals(tools, data):
    from openpyxl import Workbook

    wb = Workbook()
    quarters = [f"2024Q{i}" for i in range(1, 5)]
    wb.active.append(["Item", *quarters, "2024"])
    wb.active.append(["Revenue", 10, 20, 30, 40, 100])
    rows = wb.create_sheet("Costs")
    rows.append(["Period", "Expenses"])
    for i, quarter in enumerate(quarters, start=1):
        rows.append([quarter, i])
    src = str(data / "annual.xlsx")
    wb.save(src)
    names = ["Revenue", "Expenses"]
    read = tools["series_from_workbook"]
    result = read(src, names, periods="2024:2024")
    assert result["periods"] == ["2024"]
    assert result["chart_input"]["series"] == {"Revenue": [100], "Expenses": [None]}
    dest = data / "chart.xlsx"
    chart = tools["chart_into_workbook"](str(dest), src, names, periods="2024:2024")
    assert chart["status"] == "error" and not dest.exists()
    assert "Expenses" in chart["error"]
    assert read(src, names, periods="all")["periods"] == quarters
    assert read(src, ["Expenses"], periods="2024")["periods"] == quarters
    mixed = read(src, ["Expenses"], periods="2024Q1, 2024")
    assert mixed["periods"] == ["2024Q1"]
    assert "not in the file: 2024" in mixed["notes"]


def test_scenario_columns_come_back_ambiguous_through_the_tools(tools, data):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append([None, "Actual", "Actual", "Budget"])
    ws.append(["Item", 2023, 2024, 2024])
    ws.append(["Revenue", 90, 110, 120])
    wb.save(data / "plan.xlsx")
    src = str(data / "plan.xlsx")
    out = tools["series_from_workbook"](src, ["Revenue"])
    assert out["status"] == "ambiguous" and out["choices"] == ["Actual", "Budget"]
    charted = tools["chart_into_workbook"](str(data / "c.xlsx"), src, ["Revenue"])
    assert charted["status"] == "ambiguous" and not (data / "c.xlsx").exists()
    charted = tools["chart_into_workbook"](
        str(data / "c.xlsx"), src, ["Revenue"], filters="header=Actual"
    )
    assert charted["status"] == "success"
    assert charted["read_back"] == {"Revenue": [90, 110]}


def test_overwrite_is_asked_only_after_the_series_are_found(tools, agent, data):
    src = _book(data / "book.xlsx")
    out_path = data / "chart.xlsx"
    assert (
        tools["chart_into_workbook"](str(out_path), str(src), ["Revenue"])["status"]
        == "success"
    )
    before = out_path.read_bytes()
    asked = []
    answer = {"yes": False}

    def prompt(path, size):
        asked.append(path)
        return answer["yes"]

    agent.path_validator._prompt_overwrite = prompt
    # A lookup that fails never reaches the question.
    out = tools["chart_into_workbook"](str(out_path), str(src), ["Headcount"])
    assert out["status"] == "error" and asked == []
    out = tools["chart_into_workbook"](
        str(out_path), str(src), ["Revenue"], chart_type="pie3d"
    )
    assert out["status"] == "error" and asked == []
    # Asked once; "no" leaves the workbook as it was.
    out = tools["chart_into_workbook"](str(out_path), str(src), ["Revenue"])
    assert out["status"] == "error" and "declined" in out["error"]
    assert len(asked) == 1 and out_path.read_bytes() == before
    answer["yes"] = True
    out = tools["chart_into_workbook"](str(out_path), str(src), ["Revenue"])
    assert out["status"] == "success" and len(asked) == 2
    assert out_path.read_bytes() != before
