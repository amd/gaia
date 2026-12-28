# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Formulas with no saved result are shown, never read as silent blanks."""

import json
import zipfile

import pytest

openpyxl = pytest.importorskip("openpyxl")

from openpyxl.worksheet.formula import ArrayFormula  # noqa: E402

from gaia.agents.tools.document_text import (  # noqa: E402
    extract_document_text,
    workbook_overview,
)
from gaia.agents.tools.file_tools import analyze_tabular_file  # noqa: E402

BUDGET = [
    ["Month", "Rent", "Food", "Total"],
    ["Jan", 900, 302, "=B2+C2"],
    ["Feb", 900, 303, "=B3+C3"],
    ["Sum", "=SUM(B2:B3)", "=SUM(C2:C3)", "=SUM(D2:D3)"],
]


def _save(path, rows):
    wb = openpyxl.Workbook()
    for row in rows:
        wb.active.append(row)
    wb.save(path)
    return path


def _with_cell(path, old, new):
    """Rewrite part of the sheet XML openpyxl saved."""
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    sheet = parts["xl/worksheets/sheet1.xml"].decode()
    # openpyxl's empty tag differs with and without lxml.
    sheet = sheet.replace("<v></v>", "<v />").replace("<v/>", "<v />")
    assert old in sheet, sheet
    parts["xl/worksheets/sheet1.xml"] = sheet.replace(old, new).encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return path


@pytest.mark.parametrize("from_snapshot", [False, True])
def test_analysis_shows_formulas_and_keeps_them_out_of_totals(tmp_path, from_snapshot):
    path = _save(tmp_path / "budget.xlsx", BUDGET)
    snapshot = path.read_bytes() if from_snapshot else None

    result = analyze_tabular_file(
        path, analysis_type="full", group_by="Month", snapshot=snapshot
    )

    assert result["status"] == "success"
    assert result["formula_note"].startswith("5 formula cell(s) have no saved result")
    assert result["sample_rows"][0]["Total"] == "=B2+C2 (not calculated)"
    assert result["sample_rows"][2]["Rent"] == "=SUM(B2:B3) (not calculated)"
    # Two numbers in three rows: the formula must not turn the column into text.
    assert result["column_types"]["Rent"] == "numeric"
    assert result["column_types"]["Total"] == "uncalculated"
    assert result["summary"]["Rent"]["sum"] == 1800
    assert result["summary"]["Rent"]["cells_without_number"] == 1
    json.dumps(result)


def test_a_row_of_formulas_is_not_taken_for_the_header(tmp_path):
    path = _save(
        tmp_path / "years.xlsx",
        [["Dept", 2024, 2025], ["IT", 10, 20], ["Sum", "=SUM(B2:B2)", "=SUM(C2:C2)"]],
    )

    result = analyze_tabular_file(path)

    assert result["columns"] == ["Dept", "2024", "2025"]
    assert result["row_count"] == 2


def test_a_formula_column_is_not_offered_for_grouping(tmp_path):
    result = analyze_tabular_file(_save(tmp_path / "b.xlsx", BUDGET))

    groups = result["per_group_totals"]
    assert set(groups) == {"Month"}
    assert groups["Month"]["Jan"] == {"Rent": 900, "Food": 302}


def test_saved_results_are_read_with_no_note(tmp_path):
    path = _save(tmp_path / "saved.xlsx", BUDGET[:2])
    _with_cell(path, "<f>B2+C2</f><v />", "<f>B2+C2</f><v>1202</v>")

    result = analyze_tabular_file(path)

    assert result["sample_rows"][0]["Total"] == 1202
    assert "formula_note" not in result


def test_a_formula_whose_result_is_empty_text_stays_blank(tmp_path):
    path = _save(tmp_path / "blank.xlsx", BUDGET[:3])
    _with_cell(
        path, '<c r="D2"><f>B2+C2</f><v />', '<c r="D2" t="str"><f>B2+C2</f><v></v>'
    )

    result = analyze_tabular_file(path)
    text, meta = extract_document_text(str(path))

    assert result["sample_rows"][0]["Total"] is None
    assert result["formula_note"].startswith("1 formula cell(s)")
    assert text.splitlines()[-2:] == [
        "Jan | 900 | 302",
        "Feb | 900 | 303 | =B3+C3 (not calculated)",
    ]
    assert meta["warning"].startswith("1 formula cell(s)")


def test_array_formulas_and_absent_result_tags_are_shown(tmp_path):
    rows = [["A", "B"], [1, ArrayFormula("B2", "=SUM(A2:A2*2)")], [2, "=A3*2"]]
    path = _save(tmp_path / "array.xlsx", rows)
    _with_cell(path, "<f>A3*2</f><v />", "<f>A3*2</f>")

    text, _meta = extract_document_text(str(path))

    assert "1 | =SUM(A2:A2*2) (not calculated)" in text
    assert "2 | =A3*2 (not calculated)" in text


def test_the_overview_marks_a_clipped_formula(tmp_path):
    formula = "=" + "+".join(f"A{n}" for n in range(1, 40))
    path = _save(tmp_path / "long.xlsx", [["Name", "Total"], ["x", formula]])

    overview, _sheets = workbook_overview(str(path), 10_000)

    (line,) = [ln for ln in overview.splitlines() if ln.startswith("x | ")]
    assert line.startswith("x | =A1+A2")
    assert line.endswith("\u2026 (not calculated)")
    assert len(line) == len("x | ") + 40
