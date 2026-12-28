# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Each parsing stage behind the report-from-sources tools, on its own.

Period labels, cell numbers, the CSV/JSON/xlsx readers, layout detection,
label matching, file-name vintages and the bounded-memory paths on a large
generated file. All data is generated here.
"""

from __future__ import annotations

import csv
import json
import time
from datetime import date, datetime

import pytest

pytest.importorskip("openpyxl")

from tests.fixtures.report_from_sources_data import (  # noqa: E402
    library_call,
    skill_lib,
)

P = skill_lib("periods")
S = skill_lib("series")
T = skill_lib("tables")


@pytest.fixture(autouse=True)
def _in_a_skill_call():
    with library_call():
        yield


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text,label",
    [
        ("2026Q2", "2026Q2"),
        ("2026 Q2", "2026Q2"),
        ("2026-Q2", "2026Q2"),
        ("Q2 2026", "2026Q2"),
        ("Q2-26", "2026Q2"),
        ("Q2'26", "2026Q2"),
        ("2Q26", "2026Q2"),
        ("2Q 2026", "2026Q2"),
        ("Second quarter 2026", "2026Q2"),
        ("2nd quarter of 2026", "2026Q2"),
        ("2026Q2(p)", "2026Q2"),
        ("2026Q2*", "2026Q2"),
        ("Jun-2026", "2026-06"),
        ("June 2026", "2026-06"),
        ("Jun 26", "2026-06"),
        ("Sept. 2025", "2025-09"),
        ("2026-06", "2026-06"),
        ("2026/06", "2026-06"),
        ("2026M06", "2026-06"),
        ("06/2026", "2026-06"),
        ("2026-06-30", "2026-06-30"),
        ("2026-06-30T00:00:00Z", "2026-06-30"),
        ("06/30/2026", "2026-06-30"),
        ("30/06/2026", "2026-06-30"),
        ("30 Jun 2026", "2026-06-30"),
        ("June 30, 2026", "2026-06-30"),
        ("FY2026", "FY2026"),
        ("FY26", "FY2026"),
        ("FY 2025/26", "FY2026"),
        ("FY2025-2026", "FY2026"),
        ("2025-26", "FY2026"),
        ("2025/2026", "FY2026"),
        ("Fiscal year 2026", "FY2026"),
        ("FY26 Q1", "FY2026Q1"),
        ("Q3 FY2026", "FY2026Q3"),
        ("H1 2026", "2026H1"),
        ("2026H2", "2026H2"),
        ("1H26", "2026H1"),
        ("2026", "2026"),
        ("CY2026", "2026"),
    ],
)
def test_period_labels(text, label):
    period = P.parse_period(text)
    assert period is not None, text
    assert period.label == label


@pytest.mark.parametrize(
    "text",
    ["foo", "Q5 2026", "2026-13", "13/13/2026", "2025-27", "12ab", "", "Revenue 2026"],
)
def test_non_periods(text):
    assert P.parse_period(text) is None


def test_bare_numbers_are_years_only_when_asked():
    assert P.parse_period(2026) is None
    assert P.parse_period(2026, bare_year_numbers=True).label == "2026"
    assert P.parse_period(2026.5, bare_year_numbers=True) is None
    assert P.parse_period(datetime(2026, 6, 30)).label == "2026-06-30"
    assert P.parse_period(date(2026, 6, 30)).label == "2026-06-30"


def test_positions_order_across_frequencies():
    q2 = P.parse_period("2026Q2")
    jun = P.parse_period("Jun 2026")
    year = P.parse_period("2026")
    q4 = P.parse_period("Q4 2026")
    assert q2.position == jun.position
    assert year.position == q4.position
    assert P.parse_period("2025Q4").sort_key < q2.sort_key < year.sort_key


def test_axis_day_month_order_is_decided_once():
    periods, notes = P.parse_axis(["03/04/2026", "13/04/2026", "20/04/2026"])
    assert [p.label for p in periods] == ["2026-04-03", "2026-04-13", "2026-04-20"]
    periods, notes = P.parse_axis(["03/04/2026", "04/04/2026"])
    assert any("month-first" in n for n in notes)


def test_axis_harmonizes_mixed_month_formats():
    values = [datetime(2024, 1, 1), "2024-02-28", "Mar 2024", "04/15/2024", "May 2024"]
    periods, notes = P.parse_axis(values)
    assert [p.label for p in periods] == [
        "2024-01",
        "2024-02",
        "2024-03",
        "2024-04",
        "2024-05",
    ]
    assert notes


def test_axis_reads_month_start_dates_as_months_and_quarter_ends_as_quarters():
    periods, _ = P.parse_axis(["2025-01-01", "2025-02-01", "2025-03-01"])
    assert [p.label for p in periods] == ["2025-01", "2025-02", "2025-03"]
    periods, _ = P.parse_axis(["2025-03-31", "2025-06-30", "2025-09-30"])
    assert [p.label for p in periods] == ["2025Q1", "2025Q2", "2025Q3"]
    daily, _ = P.parse_axis(["2025-01-01", "2025-01-02", "2025-01-03"])
    assert [p.label for p in daily] == ["2025-01-01", "2025-01-02", "2025-01-03"]


@pytest.mark.parametrize(
    "spec,kind",
    [
        ("last 5", "last"),
        ("5", "last"),
        (5, "last"),
        ("all", "all"),
        ("2024Q1:2026Q2", "range"),
        ("2023..2025", "range"),
        ("2025Q4, 2026Q1", "list"),
        (["2025Q4"], "list"),
        ("", "last"),
    ],
)
def test_period_specs(spec, kind):
    assert P.parse_period_spec(spec).kind == kind


@pytest.mark.parametrize("spec", ["last banana", "0", "Q9:2026"])
def test_bad_period_specs_say_what_is_accepted(spec):
    with pytest.raises(P.PeriodSpecError):
        P.parse_period_spec(spec)


def test_select_periods():
    avail = [
        P.parse_period(f"{y}Q{q}") for y in (2024, 2025, 2026) for q in (1, 2, 3, 4)
    ]
    picked, _ = P.select_periods(avail, P.parse_period_spec("last 3"))
    assert [p.label for p in picked] == ["2026Q2", "2026Q3", "2026Q4"]
    picked, _ = P.select_periods(avail, P.parse_period_spec("2025Q3:2026Q1"))
    assert [p.label for p in picked] == ["2025Q3", "2025Q4", "2026Q1"]
    picked, _ = P.select_periods(avail, P.parse_period_spec("2025..2025"))
    assert [p.label for p in picked] == ["2025Q1", "2025Q2", "2025Q3", "2025Q4"]
    picked, missing = P.select_periods(avail, P.parse_period_spec("2026Q1, 2027Q1"))
    assert [p.label for p in picked] == ["2026Q1"] and missing == ["2027Q1"]


# --------------------------------------------------------------------------- #
# Cell numbers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "raw,value,marker",
    [
        (123.4, 123.4, None),
        (7, 7, None),
        ("123.4", 123.4, None),
        ("123.4(a)", 123.4, "(a)"),
        ("123.4 (b)", 123.4, "(b)"),
        ("123.4*", 123.4, "*"),
        ("123.4p", 123.4, "p"),
        ("1,234.5", 1234.5, None),
        ("(12.5)", -12.5, None),
        ("-3", -3, None),
        ("−3.5", -3.5, None),
        ("$1,200", 1200, None),
        ("4.5%", 4.5, None),
        ("1.5e3", 1500.0, None),
    ],
)
def test_read_number(raw, value, marker):
    num = T.read_number(raw)
    assert num.value == value and type(num.value) is type(value)
    assert num.marker == marker


@pytest.mark.parametrize(
    "raw", [None, "", "-", "..", "n/a", "NA", "x", "—", float("nan")]
)
def test_blank_cells(raw):
    num = T.read_number(raw)
    assert num.value is None and num.blank


@pytest.mark.parametrize("raw", ["abc", "(12.5", "Q2 2026", True, "12ab"])
def test_text_is_not_a_number(raw):
    assert T.read_number(raw).value is None


def test_percent_and_scale_suffix_are_reported_not_applied():
    assert T.read_number("4.5%").percent
    num = T.read_number("12.3bn")
    assert num.value == 12.3 and num.scale_suffix == "bn"


@pytest.mark.parametrize(
    "units,scale",
    [
        ("$ millions", 1e6),
        ("USD '000", 1e3),
        ("thousands of people", 1e3),
        ("bn", 1e9),
        ("%", None),
        (None, None),
    ],
)
def test_units_scale(units, scale):
    assert T.units_scale(units) == scale


# --------------------------------------------------------------------------- #
# Readers
# --------------------------------------------------------------------------- #


def _rows(path):
    with T.open_tables(path) as tables:
        return [(n, list(v)) for n, v in tables[0].rows()]


def test_csv_with_bom_crlf_and_unicode(tmp_path):
    path = tmp_path / "données.csv"
    path.write_bytes(
        "﻿date,série,value\r\n2026-01,Café,1.5\r\n2026-02,Café,2.5\r\n".encode("utf-8")
    )
    rows = _rows(path)
    assert rows[0] == (1, ["date", "série", "value"])
    assert rows[2] == (3, ["2026-02", "Café", "2.5"])


def test_csv_semicolon_and_cp1252(tmp_path):
    path = tmp_path / "eu.csv"
    path.write_bytes(
        "Monat;Umsatz\r\nJan 2026;10\r\nFeb 2026;12\r\nMär;x\r\n".encode("cp1252")
    )
    rows = _rows(path)
    assert rows[1][1] == ["Jan 2026", "10"]
    assert rows[3][1][0] == "Mär"


def test_tsv_and_multiline_quoted_cell(tmp_path):
    path = tmp_path / "t.tsv"
    path.write_bytes(b'period\tnote\tvalue\n2026Q1\t"two\nlines"\t3\n2026Q2\tok\t4\n')
    rows = _rows(path)
    assert rows[1][1] == ["2026Q1", "two\nlines", "3"]
    assert rows[2][1][2] == "4"


def test_empty_files(tmp_path):
    (tmp_path / "empty.csv").write_text("", encoding="utf-8")
    assert _rows(tmp_path / "empty.csv") == []
    with T.open_tables(tmp_path / "empty.csv") as tables:
        assert T.analyze_layout(tables[0]).kind == "unknown"
    inv = S.inventory_folder(tmp_path)
    assert inv["data_files"][0]["sheets"][0]["layout"] == "unknown"


def test_unreadable_formats_say_what_to_do(tmp_path):
    (tmp_path / "old.xls").write_bytes(b"\xd0\xcf\x11\xe0")
    with pytest.raises(T.DataFileError, match="save it as .xlsx"):
        with T.open_tables(tmp_path / "old.xls"):
            pass
    (tmp_path / "broken.xlsx").write_bytes(b"not a zip")
    with pytest.raises(T.DataFileError):
        with T.open_tables(tmp_path / "broken.xlsx"):
            pass
    inv = S.inventory_folder(tmp_path)
    errors = {f["file"]: f.get("error") for f in inv["data_files"]}
    assert errors["old.xls"] and errors["broken.xlsx"]


def test_json_shapes(tmp_path):
    records = tmp_path / "r.json"
    records.write_text(
        json.dumps(
            {"data": [{"month": "2026-01", "v": 1}, {"month": "2026-02", "v": 2}]}
        ),
        encoding="utf-8",
    )
    assert _rows(records)[0][1] == ["month", "v"]
    mapping = tmp_path / "m.json"
    mapping.write_text(
        json.dumps({"Sales": {"2025": 1, "2026": 2}, "Costs": {"2025": 3, "2026": 4}}),
        encoding="utf-8",
    )
    result = S.extract_series(mapping, ["Costs"], periods="all")
    assert result["series"][0]["values"] == [3, 4]
    bad = tmp_path / "scalar.json"
    bad.write_text("42", encoding="utf-8")
    with pytest.raises(T.DataFileError, match="not a table"):
        list(T._JsonTable(bad).rows())


def test_json_lines_skips_and_reports_malformed_lines(tmp_path):
    path = tmp_path / "obs.jsonl"
    lines = [json.dumps({"date": f"2026-0{m}-01", "value": m}) for m in range(1, 7)]
    lines.insert(2, "{not json")
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
    result = S.extract_series(path, ["value"], periods="last 3")
    assert result["periods"] == ["2026-04", "2026-05", "2026-06"]
    assert result["series"][0]["values"] == [4, 5, 6]
    assert any("line 3" in n for n in result["notes"])


def test_xlsx_row_numbers_survive_missing_rows(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws["A1"] = "Series"
    ws["B1"] = "2025"
    ws["C1"] = "2026"
    ws["A9"] = "Output"
    ws["B9"] = 1.0
    ws["C9"] = 2.0
    wb.save(tmp_path / "gap.xlsx")
    result = S.extract_series(tmp_path / "gap.xlsx", ["Output"], periods="all")
    assert result["series"][0]["cells"] == ["B9", "C9"]


def test_merged_ranges_are_read_from_the_sheet_xml(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.merge_cells("B1:E1")
    ws.merge_cells("A10:C12")
    wb.save(tmp_path / "m.xlsx")
    with T.open_tables(tmp_path / "m.xlsx") as tables:
        assert sorted(tables[0].merged) == [(1, 1, 1, 4), (10, 0, 12, 2)]


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #


def _sheet(tmp_path, rows, merges=(), name="t.xlsx"):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "S"
    for row in rows:
        ws.append(row)
    for m in merges:
        ws.merge_cells(m)
    wb.save(tmp_path / name)
    return tmp_path / name


def _layout(path):
    with T.open_tables(path) as tables:
        return T.analyze_layout(tables[0])


def test_wide_with_year_row_over_quarters(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Title"],
            [],
            [None, 2025, None, None, None, 2026, None],
            ["Item", "Q1", "Q2", "Q3", "Q4", "Q1", "Q2"],
            ["A", 1, 2, 3, 4, 5, 6],
        ],
        merges=["B3:E3", "F3:G3"],
    )
    lay = _layout(path)
    assert lay.kind == "wide"
    assert lay.header_rows == [3, 4]
    assert [p.label for _, p in sorted(lay.period_cols.items())] == [
        "2025Q1",
        "2025Q2",
        "2025Q3",
        "2025Q4",
        "2026Q1",
        "2026Q2",
    ]
    assert lay.merged_header_cells == 2


def test_wide_year_written_once_without_merge(tmp_path):
    path = _sheet(
        tmp_path,
        [
            [None, "2025", None, "2026", None],
            [None, "H1", "H2", "H1", "H2"],
            ["x", 1, 2, 3, 4],
        ],
    )
    lay = _layout(path)
    assert [p.label for _, p in sorted(lay.period_cols.items())] == [
        "2025H1",
        "2025H2",
        "2026H1",
        "2026H2",
    ]


def test_wide_annual_total_columns_are_kept_apart(tmp_path):
    path = _sheet(
        tmp_path, [["Item", "2025Q3", "2025Q4", "2025", "2026Q1"], ["A", 1, 2, 3, 4]]
    )
    lay = _layout(path)
    assert lay.freq == "Q"
    assert [p.label for p in lay.other_period_cols.values()] == ["2025"]
    result = S.extract_series(path, ["A"], periods="all")
    assert result["periods"] == ["2025Q3", "2025Q4", "2026Q1"] and result["series"][0][
        "values"
    ] == [1, 2, 4]
    # Asking for the year reads the annual column the sheet already has.
    annual = S.extract_series(path, ["A"], periods="2025")
    assert annual["periods"] == ["2025"] and annual["series"][0]["values"] == [3]


def test_columns_layout(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Monthly report"],
            ["Month", "Sales", "Costs"],
            ["Jan 2026", 1, 2],
            ["Feb 2026", 3, 4],
            ["Mar 2026", 5, 6],
        ],
    )
    lay = _layout(path)
    assert lay.kind == "columns" and lay.period_col == 0
    assert lay.title_lines == ["Monthly report"]
    assert sorted(lay.column_headers.values()) == ["Costs", "Sales"]


def test_stacked_layout_needs_filters_when_split(tmp_path):
    rows = [["date", "region", "metric", "value"]]
    for m in (1, 2, 3):
        for region in ("East", "West"):
            rows.append(
                [
                    f"2026-{m:02d}-01",
                    region,
                    "Sales",
                    m * (10 if region == "East" else 1),
                ]
            )
    path = _sheet(tmp_path, rows)
    assert _layout(path).kind == "stacked"
    with pytest.raises(S.SeriesLookupError, match="filters"):
        S.extract_series(path, ["Sales"], periods="all")
    result = S.extract_series(path, ["Sales"], periods="all", filters="region=West")
    assert result["series"][0]["values"] == [1, 2, 3]


def test_units_row_column_and_title(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Output ($ millions)"],
            ["Item", "Units", "2025", "2026"],
            [None, None, "$m", "$m"],
            ["A", "index", 1, 2],
        ],
    )
    lay = _layout(path)
    assert lay.units_row == 3 and lay.units == "$m" and lay.units_col == 1
    result = S.extract_series(path, ["A"], periods="all")
    assert result["series"][0]["units"] == "index"


def test_notes_and_footnotes(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Item", "2025", "2026"],
            ["A", "1.5(a)", 2],
            [],
            ["Notes:"],
            ["(a) Revised."],
            ["Source: survey"],
        ],
    )
    lay = _layout(path)
    assert lay.footnotes == {"a": "Revised."}
    result = S.extract_series(path, ["A"], periods="all")
    assert result["series"][0]["flags"][0]["footnote"] == "Revised."


# --------------------------------------------------------------------------- #
# Label matching
# --------------------------------------------------------------------------- #


def _cands(*labels, section=None):
    return [
        S.Candidate("S", lab, "row", section=section, row=i + 1, col=0)
        for i, lab in enumerate(labels)
    ]


def test_normalize_label():
    assert S.normalize_label("Net revenue ($ millions)(a)") == "net revenue"
    assert S.normalize_label("Core inflation (ex food)") == "core inflation ex food"
    assert S.normalize_label("R&D") == "r and d"


def test_exact_beats_contains():
    match, _ = S.resolve_label("Net sales", _cands("Net sales", "Net sales, adjusted"))
    assert match.candidate.label == "Net sales" and match.how == "exact"


def test_two_contains_are_ambiguous():
    match, problem = S.resolve_label("sales", _cands("Net sales", "Gross sales"))
    assert match is None and problem["status"] == "ambiguous"
    assert {c["label"] for c in problem["candidates"]} == {"Net sales", "Gross sales"}


def test_one_contains_is_taken():
    match, _ = S.resolve_label("revenue", _cands("Total revenue", "Costs"))
    assert match.candidate.label == "Total revenue" and match.how == "contains"


def test_fuzzy_needs_a_clear_winner():
    match, _ = S.resolve_label(
        "Manufacturng output", _cands("Manufacturing output", "Services output")
    )
    assert match.candidate.label == "Manufacturing output" and match.how == "fuzzy"
    match, problem = S.resolve_label("Headcount", _cands("Net sales", "Costs"))
    assert match is None and problem["status"] == "not_found" and problem["nearest"]


def test_section_path_resolves_duplicates():
    cands = _cands("Total", section="Revenue") + _cands("Total", section="Costs")
    match, problem = S.resolve_label("Total", cands)
    assert match is None and "Name the section" in problem["hint"]
    match, _ = S.resolve_label("Costs > Total", cands)
    assert match.candidate.section == "Costs"


# --------------------------------------------------------------------------- #
# Vintage
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "stem,period,key",
    [
        ("regional-output-second-quarter-2025", "2025Q2", "regional output"),
        ("regional_output_2026Q2", "2026Q2", "regional output"),
        ("Regional Output Q2 2026", "2026Q2", "regional output"),
        ("sales_2024_q3", "2024Q3", "sales"),
        ("trade_monthly_202603", None, "trade monthly"),
        ("report-jun2026", "2026-06", "report"),
        ("budget_FY26_final", "FY2026", "budget"),
        ("prices_20260630", "2026-06-30", "prices"),
    ],
)
def test_filename_vintage(stem, period, key):
    got, _, got_key = S.filename_vintage(stem)
    assert (got.label if got else None) == period
    assert got_key == key


def test_revision_words_rank():
    assert S.filename_vintage("pack_v3")[1] == ("v3", 13)
    assert S.filename_vintage("pack_final")[1][0] == "final"
    assert (
        S.filename_vintage("pack_draft")[1][1] < S.filename_vintage("pack_final")[1][1]
    )


def test_content_as_of_beats_name_when_coverage_ties(tmp_path):
    for name, asof in (
        ("kpi_v2.xlsx", "As of March 31, 2026"),
        ("kpi_v1.xlsx", "As of June 30, 2026"),
    ):
        _sheet(
            tmp_path,
            [
                [asof],
                ["Item", "2025Q4", "2026Q1"],
                ["A", 1, 2],
                ["B", 3, 4],
                ["C", 5, 6],
            ],
            name=name,
        )
    inv = S.inventory_folder(tmp_path)
    ds = inv["datasets"][0]
    assert ds["newest"] == "kpi_v1.xlsx"
    assert "same periods" in ds["note"] and "as-of" in ds["note"]


def test_unrelated_files_are_not_merged(tmp_path):
    _sheet(
        tmp_path,
        [["Item", "2025", "2026"], ["Rainfall", 1, 2]],
        name="weather_2026.xlsx",
    )
    _sheet(
        tmp_path,
        [["Item", "2025", "2026"], ["Revenue", 1, 2]],
        name="finance_2025.xlsx",
    )
    inv = S.inventory_folder(tmp_path)
    assert len(inv["datasets"]) == 2 and all("note" not in d for d in inv["datasets"])


def test_inventory_lists_documents_and_skips_lock_files(tmp_path):
    (tmp_path / "memo.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "~$book.xlsx").write_bytes(b"lock")
    (tmp_path / "image.png").write_bytes(b"png")
    inv = S.inventory_folder(tmp_path)
    assert inv["narrative_sources"][0]["file"] == "memo.pdf"
    assert inv["not_read"][0]["file"] == "~$book.xlsx"
    assert inv["other_files"] == ["image.png"]


def test_inventory_of_an_empty_folder(tmp_path):
    inv = S.inventory_folder(tmp_path)
    assert (
        inv["data_files"] == []
        and inv["datasets"] == []
        and "No data files" in inv["message"]
    )


# --------------------------------------------------------------------------- #
# Large input
# --------------------------------------------------------------------------- #


def test_large_long_csv_streams(tmp_path):
    """300k rows (12 series x 25k days): inventory and lookup stream it."""
    path = tmp_path / "big.csv"
    start = date(1960, 1, 1).toordinal()
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["day", "sensor", "reading"])
        for i in range(25_000):
            d = date.fromordinal(start + i).isoformat()
            for s in range(12):
                w.writerow([d, f"sensor {s:02d}", (i * 7 + s) % 1000 / 10])
    t0 = time.monotonic()
    inv = S.inventory_folder(tmp_path)
    sheet = inv["data_files"][0]["sheets"][0]
    assert sheet["layout"] == "stacked" and sheet["data_rows"] == 300_000
    assert sheet["periods"]["last"] == date.fromordinal(start + 24_999).isoformat()
    result = S.extract_series(path, ["sensor 07"], periods="last 3")
    assert result["series"][0]["values"] == [
        ((24_997 + k) * 7 + 7) % 1000 / 10 for k in range(3)
    ]
    assert time.monotonic() - t0 < 120


# --------------------------------------------------------------------------- #
# Headers that are not periods, and periods that are not unique
# --------------------------------------------------------------------------- #

BUDGET = [
    ["Category", "Jan", "Feb", "Mar", "Apr"],
    ["Rent", 1200, 1200, 1250, 1250],
    ["Salaries", 1950, 2000, 2050, 2100],
]


def test_a_year_like_data_row_is_not_taken_as_the_header(tmp_path):
    path = _sheet(tmp_path, BUDGET)
    result = S.extract_series(path, ["Salaries", "Rent"])
    assert result["periods"] == ["Jan", "Feb", "Mar", "Apr"]
    assert [e["values"] for e in result["series"]] == [
        [1950, 2000, 2050, 2100],
        [1200, 1200, 1250, 1250],
    ]
    # Month names alone are periods, and the result says the year is not stated.
    assert any("does not state the year" in n for n in result["notes"])


def test_a_year_like_data_row_in_a_csv_is_not_the_header(tmp_path):
    path = tmp_path / "budget.csv"
    path.write_text(
        "Category,Jan 2025,Feb 2025\nSalaries,1950,2000\nBonus,2010,2020\n",
        encoding="utf-8",
    )
    result = S.extract_series(path, ["Salaries", "Bonus"], periods="all")
    assert result["periods"] == ["2025-01", "2025-02"]
    assert [e["values"] for e in result["series"]] == [[1950, 2000], [2010, 2020]]


def test_year_numbers_beside_other_numbers_are_data(tmp_path):
    path = _sheet(tmp_path, [["Site", "A", "B", "C"], ["North", 1990, 2005, 31.5]])
    lay = _layout(path)
    assert lay.kind == "unknown" and "read as data" in lay.reason


@pytest.mark.parametrize(
    "above",
    [
        [],  # nothing above
        [["Sales report", None, None]],  # a title
        [["Sales report", "Sales report", "Sales report"]],  # a merged title
        [[None, "Actual", "Forecast"]],  # a banner over the years
    ],
)
def test_bare_years_still_head_a_table(tmp_path, above):
    path = _sheet(tmp_path, above + [["Item", 2024, 2025], ["Revenue", 10, 12]])
    result = S.extract_series(path, ["Revenue"], periods="all")
    assert result["periods"] == ["2024", "2025"]
    assert result["series"][0]["values"] == [10, 12]


def test_order_ids_are_not_annual_periods(tmp_path):
    rows = [["order_id", "amount"]] + [[2000 + i, 10 * i] for i in range(20)]
    path = _sheet(tmp_path, rows)
    with pytest.raises(S.SeriesLookupError, match="time series only") as err:
        S.extract_series(path, ["amount"])
    assert "header does not say so" in str(err.value)
    # The same numbers under a header that says "year" are periods.
    rows[0][0] = "Fiscal year"
    named = _sheet(tmp_path, rows, name="years.xlsx")
    assert S.extract_series(named, ["amount"], periods="last 2")["periods"] == [
        "2018",
        "2019",
    ]


def test_two_labels_for_one_row_both_return_its_values(tmp_path):
    path = _sheet(
        tmp_path,
        [["Item", "2025Q4", "2026Q1"], ["Total revenue", 1.5, 2.5], ["Costs", 1, 1]],
    )
    result = S.extract_series(path, ["Total revenue", "total revenues"])
    assert [e["matched_label"] for e in result["series"]] == ["Total revenue"] * 2
    assert [e["values"] for e in result["series"]] == [[1.5, 2.5], [1.5, 2.5]]
    assert len(result["chart_input"]["series"]) == 2


BANNER_OVER = [
    [None, "Actual", "Actual", "Budget"],
    ["Item", 2023, 2024, 2024],
    ["Revenue", 90, 110, 120],
]
BANNER_UNDER = [
    ["Item", 2023, 2024, 2024],
    [None, "Actual", "Actual", "Budget"],
    ["Revenue", 90, 110, 120],
]


@pytest.mark.parametrize("rows", [BANNER_OVER, BANNER_UNDER])
def test_one_period_over_two_columns_is_ambiguous_not_mixed(tmp_path, rows):
    path = _sheet(tmp_path, rows)
    with pytest.raises(S.SeriesLookupError, match="more than one column for 2024") as e:
        S.extract_series(path, ["Revenue"])
    assert e.value.payload["status"] == "ambiguous"
    assert e.value.payload["choices"] == ["Actual", "Budget"]
    assert "filters='header=Actual'" in str(e.value)
    actual = S.extract_series(path, ["Revenue"], filters="header=Actual")
    assert actual["periods"] == ["2023", "2024"]
    assert actual["series"][0]["values"] == [90, 110]
    budget = S.extract_series(path, ["Revenue"], filters="scenario=budget")
    assert budget["periods"] == ["2024"] and budget["series"][0]["values"] == [120]
    by_letter = S.extract_series(path, ["Revenue"], filters="column=D")
    assert by_letter["series"][0]["cells"] == ["D3"]
    with pytest.raises(S.SeriesLookupError, match="'Actual', 'Budget'"):
        S.extract_series(path, ["Revenue"], filters="header=Forecast")


def test_fiscal_year_totals_use_their_merged_scenario_headers(tmp_path):
    periods = ["2025Q1", "2025Q2", "2025Q3", "2025Q4", "FY2025"]
    path = _sheet(
        tmp_path,
        [
            [None, "Actual", None, None, None, None, "Budget"],
            ["Item", *periods, *periods],
            ["Revenue", 1, 2, 3, 4, 10, 11, 12, 13, 14, 50],
        ],
        merges=["B1:F1", "G1:K1"],
    )
    with pytest.raises(S.SeriesLookupError, match="header=Actual") as exc:
        S.extract_series(path, ["Revenue"], periods="FY2025")
    assert exc.value.payload["choices"] == ["Actual", "Budget"]
    for group, cell, value in [("Actual", "F3", 10), ("Budget", "K3", 50)]:
        result = S.extract_series(
            path, ["Revenue"], periods="FY2025", filters=f"header={group}"
        )
        assert result["periods"] == ["FY2025"]
        assert result["series"][0]["values"] == [value]
        assert result["series"][0]["cells"] == [cell]
        mixed = S.extract_series(
            path, ["Revenue"], periods="2025Q1, FY2025", filters=f"header={group}"
        )
        assert mixed["periods"] == ["2025Q1", "FY2025"]
        assert mixed["series"][0]["values"] == [1 if group == "Actual" else 11, value]


@pytest.mark.parametrize("headers_above", [True, False])
def test_scenario_names_can_label_only_the_fiscal_totals(tmp_path, headers_above):
    periods = ["Item", "2025Q1", "2025Q2", "2025Q3", "2025Q4", "FY2025", "FY2025"]
    groups = [None, None, None, None, None, "Actual", "Budget"]
    header = [groups, periods] if headers_above else [periods, groups]
    path = _sheet(tmp_path, [*header, ["Revenue", 1, 2, 3, 4, 10, 50]])
    result = S.extract_series(
        path, ["Revenue"], periods="FY2025", filters="header=Budget"
    )
    assert result["series"][0]["values"] == [50]
    assert S.extract_series(path, ["Revenue"])["series"][0]["values"] == [1, 2, 3, 4]


def test_explicit_calendar_and_fiscal_years_keep_their_own_totals(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Item", "2025Q1", "2025Q2", "2025Q3", "2025Q4", "FY2025", "2025"],
            ["Revenue", 1, 2, 3, 4, 9, 10],
        ],
    )
    result = S.extract_series(path, ["Revenue"], periods="FY2025,2025")
    assert dict(zip(result["periods"], result["series"][0]["values"])) == {
        "FY2025": 9,
        "2025": 10,
    }


def test_duplicate_period_columns_with_no_header_ask_for_a_column(tmp_path):
    path = _sheet(tmp_path, [["Item", "2023", "2024", "2024"], ["Revenue", 9, 11, 12]])
    with pytest.raises(S.SeriesLookupError, match="filters='column=C'") as e:
        S.extract_series(path, ["Revenue"])
    assert e.value.payload["status"] == "ambiguous"


def test_filters_on_a_plain_wide_sheet_are_reported_as_ignored(tmp_path):
    path = _sheet(tmp_path, [["Item", "2024", "2025"], ["Revenue", 110, 120]])
    result = S.extract_series(path, ["Revenue"], filters="region=East")
    assert any("filters do not apply" in n for n in result["notes"])


# --------------------------------------------------------------------------- #
# Formulas with no stored result
# --------------------------------------------------------------------------- #


def _set_formula_results(path, results):
    """Model a recalculated file. openpyxl itself only writes empty <v>."""
    from xml.etree import ElementTree as ET
    from zipfile import ZipFile

    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(path) as source:
        entries = {name: source.read(name) for name in source.namelist()}
    key = "xl/worksheets/sheet1.xml"
    sheet = ET.fromstring(entries[key])
    for coord, result in results.items():
        cell = sheet.find(f".//{ns}c[@r='{coord}']")
        assert cell.find(ns + "f") is not None
        value = cell.find(ns + "v")
        if result is None:
            cell.remove(value)
        else:
            cell.set("t", "str" if isinstance(result, str) else "n")
            value.text = str(result)
    entries[key] = ET.tostring(sheet)
    with ZipFile(path, "w") as dest:
        for name, data in entries.items():
            dest.writestr(name, data)


def test_formula_gap_keeps_the_period_and_the_stored_results(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Month", "Rent", "Food", "Total"],
            ["Jan 2026", 0, 0, "=B2+C2"],
            ["Feb 2026", 900, 303, "=B3+C3"],
            ["Mar 2026", 900, 304, "=B4+C4"],
            ["Apr 2026", 900, 305, '=""'],
            ["May 2026", 900, 306, None],
        ],
    )
    _set_formula_results(path, {"D2": 0, "D3": None, "D4": 1204, "D5": ""})
    result = S.extract_series(path, ["Total"])
    assert result["periods"] == ["2026-01", "2026-02", "2026-03"]
    series = result["series"][0]
    assert series["values"] == [0, None, 1204]
    assert series["cells"] == ["D2", "D3", "D4"]
    assert series["flags"] == [
        {
            "period": "2026-02",
            "cell": "D3",
            "raw": "=B3+C3",
            "meaning": "formula has no saved result",
        }
    ]
    assert result["chart_input"]["series"]["Total"] == [0, None, 1204]
    note = " ".join(result["notes"])
    assert "2026-02" in note and "S!D3" in note and "no saved result" in note
    assert "Excel or LibreOffice" in note
    assert result["periods_available"]["count"] == 2
    recent = S.extract_series(path, ["Total"], periods="last 2")
    assert recent["series"][0]["values"] == [0, None, 1204]
    assert "notes" not in S.extract_series(path, ["Total"], periods="last 1")
    assert "notes" not in S.extract_series(path, ["Rent"])
    assert "notes" not in S.extract_series(path, ["Total"], periods="2026-03")
    feb = S.extract_series(path, ["Total"], periods="2026-02")
    assert "not in the file" not in " ".join(feb["notes"])


@pytest.mark.parametrize("formula_row", [3, 4])
def test_formula_and_blank_in_a_repeated_month_keep_the_formula(tmp_path, formula_row):
    formula = f"=B{formula_row}+C{formula_row}"
    rows = [
        ["Month", "Rent", "Food", "Total"],
        ["Jan 2026", 900, 302, 1202],
        ["Feb 2026", 900, 303, None],
        ["Feb 2026", 900, 303, None],
        ["Mar 2026", 900, 304, 1204],
    ]
    rows[formula_row - 1][3] = formula
    result = S.extract_series(_sheet(tmp_path, rows), ["Total"])
    assert result["periods"] == ["2026-01", "2026-02", "2026-03"]
    series = result["series"][0]
    assert series["values"] == [1202, None, 1204]
    assert series["cells"][1] == f"D{formula_row}"
    assert series["flags"][0]["raw"] == formula
    assert f"S!D{formula_row}" in " ".join(result["notes"])


def test_competing_formulas_in_a_repeated_month_are_ambiguous(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Month", "Rent", "Food", "Total"],
            ["Jan 2026", 900, 302, 1202],
            ["Feb 2026", 900, 303, "=B3+C3"],
            ["Feb 2026", 950, 303, "=B4+C4"],
            ["Mar 2026", 900, 304, 1204],
        ],
    )
    with pytest.raises(S.SeriesLookupError, match="no saved result") as exc:
        S.extract_series(path, ["Total"])
    assert exc.value.payload["status"] == "duplicate_periods"
    assert all(text in str(exc.value) for text in ("2026-02", "D3", "D4"))


def test_repeated_annual_columns_are_checked_when_the_year_is_requested(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Item", "2025Q1", "2025Q2", "2025Q3", "2025Q4", "2025", "2025"],
            ["Revenue", 1, 2, 3, 4, "=SUM(B2:E2)", None],
            ["Costs", 1, 1, 1, 2, 5, 7],
        ],
    )
    quarterly = S.extract_series(path, ["Revenue"])
    assert quarterly["series"][0]["values"] == [1, 2, 3, 4]
    with pytest.raises(S.SeriesLookupError) as exc:
        S.extract_series(path, ["Revenue"], periods="2025")
    assert exc.value.payload["status"] == "ambiguous"
    assert exc.value.payload["choices"] == ["F", "G"]
    costs = S.extract_series(path, ["Costs"], periods="2025", filters="column=G")
    assert costs["series"][0]["values"] == [7]
    with pytest.raises(S.SeriesLookupError, match="no saved result") as missing:
        S.extract_series(path, ["Revenue"], periods="2025", filters="column=F")
    assert missing.value.payload["cell"] == "F2"
    assert missing.value.payload["formula"] == "=SUM(B2:E2)"


def test_formula_gap_after_the_last_numeric_column(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Item", "2024", "2025"],
            ["North", 10, 12],
            ["South", 5, 6],
            ["Total", 15, "=C2+C3"],
        ],
    )
    result = S.extract_series(path, ["Total"])
    assert result["periods"] == ["2024", "2025"]
    assert result["series"][0]["values"] == [15, None]
    assert result["series"][0]["flags"][0]["raw"] == "=C2+C3"
    assert "S!C4" in " ".join(result["notes"])
    recent = S.extract_series(path, ["Total"], periods="last 1")
    assert recent["series"][0]["values"] == [15, None]
    assert "notes" not in S.extract_series(path, ["Total"], periods="2024")


def test_stored_blank_and_text_are_not_uncalculated_formulas(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Item", "2024", "2025"],
            ["North", 10, 12],
            ["South", 5, 6],
            ["Optional", '=""', '="deferred"'],
            ["Revenue", 15, '="deferred"'],
        ],
    )
    _set_formula_results(path, {"B4": "", "C4": "deferred", "C5": "deferred"})
    with pytest.raises(S.SeriesLookupError) as exc:
        S.extract_series(path, ["Optional"])
    assert exc.value.payload["problems"][0]["status"] == "not_found"
    result = S.extract_series(path, ["Revenue"], periods="2024:2025")
    assert result["series"][0]["flags"][0]["raw"] == "deferred"
    assert "notes" not in result


def test_a_formula_row_never_calculated_is_named_not_reported_missing(tmp_path):
    # openpyxl writes formulas without results; Excel has never opened this file.
    path = _sheet(
        tmp_path,
        [
            ["Item", "2024", "2025"],
            ["North", 10, 12],
            ["South", 5, 6],
            ["Total", "=B2+B3", "=C2+C3"],
        ],
    )
    with pytest.raises(S.SeriesLookupError, match="never been calculated") as e:
        S.extract_series(path, ["Total"])
    problem = e.value.payload["problems"][0]
    assert problem["status"] == "formulas_not_calculated" and problem["cell"] == "A4"
    assert "Excel or LibreOffice" in str(e.value) and "Nearest" not in str(e.value)
    # The input rows are still readable, and a label that is really absent still says so.
    assert S.extract_series(path, ["North"])["series"][0]["values"] == [10, 12]
    with pytest.raises(S.SeriesLookupError, match="is not in t.xlsx"):
        S.extract_series(path, ["Headcount"])


def test_a_close_label_never_stands_in_for_an_uncalculated_row(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Item", "2024", "2025"],
            ["Total costs", 10, 12],
            ["Total", "=B2*2", "=C2*2"],
        ],
    )
    with pytest.raises(S.SeriesLookupError, match="never been calculated"):
        S.extract_series(path, ["Total"])


def test_a_formula_column_never_calculated_is_named(tmp_path):
    path = _sheet(
        tmp_path,
        [
            ["Month", "Sales", "Costs", "Margin"],
            ["Jan 2026", 10, 4, "=B2-C2"],
            ["Feb 2026", 12, 5, "=B3-C3"],
            ["Mar 2026", 15, 6, "=B4-C4"],
        ],
    )
    with pytest.raises(S.SeriesLookupError, match="never been calculated"):
        S.extract_series(path, ["Margin"])


def test_a_sheet_of_uncalculated_formulas_says_so(tmp_path):
    path = _sheet(
        tmp_path,
        [["Item", "2024", "2025"], ["Total", "=1+1", "=2+2"], ["Net", "=B2", "=C2"]],
    )
    with pytest.raises(S.SeriesLookupError, match="never been calculated"):
        S.extract_series(path, ["Total"])


# --------------------------------------------------------------------------- #
# CSV conventions
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_utf16_csv_is_read(tmp_path, encoding):
    # Excel's "Unicode Text" export: UTF-16, tab-separated.
    path = tmp_path / "export.csv"
    text = "Month\tSales\r\nJan 2026\t10\r\nFeb 2026\t12\r\nMar 2026\t15\r\n"
    path.write_bytes(text.encode(encoding))
    result = S.extract_series(path, ["Sales"])
    assert result["periods"] == ["2026-01", "2026-02", "2026-03"]
    assert result["series"][0]["values"] == [10, 12, 15]


def test_semicolon_csv_with_decimal_commas(tmp_path):
    path = tmp_path / "eu.csv"
    path.write_bytes(
        (
            "Monat;Umsatz;Kosten\r\nJan 2026;1.234,56;-12,5\r\n"
            "Feb 2026;1.300,00;13,25\r\nMar 2026;1.234;14\r\n"
        ).encode("cp1252")
    )
    result = S.extract_series(path, ["Umsatz", "Kosten"])
    # "1.234" in a decimal-comma file is one thousand two hundred and thirty-four.
    assert result["series"][0]["values"] == [1234.56, 1300.0, 1234]
    assert result["series"][1]["values"] == [-12.5, 13.25, 14]
    assert any("decimal commas" in n and "semicolon" in n for n in result["notes"])
    sheet = S.inventory_folder(tmp_path)["data_files"][0]["sheets"][0]
    assert "decimal commas" in sheet["read_as"][0]


def test_a_decimal_point_csv_is_left_alone(tmp_path):
    path = tmp_path / "us.csv"
    path.write_text(
        'month,sales\n2026-01,"1,234.50"\n2026-02,12.5\n2026-03,1.234\n',
        encoding="utf-8",
    )
    result = S.extract_series(path, ["sales"])
    assert result["series"][0]["values"] == [1234.5, 12.5, 1.234]
    assert "notes" not in result


def test_a_csv_that_does_not_settle_the_decimal_convention_says_so(tmp_path):
    path = tmp_path / "either.csv"
    path.write_text(
        "month;sales\n2026-01;1.234\n2026-02;2.500\n2026-03;3.125\n", encoding="utf-8"
    )
    result = S.extract_series(path, ["sales"])
    assert result["series"][0]["values"] == [1.234, 2.5, 3.125]
    assert any("either decimal convention" in n for n in result["notes"])


@pytest.mark.parametrize(
    "text,plain",
    [
        ("1.234,56", "1234.56"),
        ("-12,5", "-12.5"),
        ("(1.000)", "(1000)"),
        ("12,5%", "12.5%"),
        ("1 234,5", "1234.5"),
        ("31.12.2025", "31.12.2025"),  # a date
        ("Q1", "Q1"),
        ("2026", "2026"),
    ],
)
def test_decimal_comma_numbers_are_rewritten_and_nothing_else(text, plain):
    assert T._decimal_comma_to_point(text) == plain


# --------------------------------------------------------------------------- #
# Time series only
# --------------------------------------------------------------------------- #


def test_a_table_by_category_says_what_to_use_instead(tmp_path):
    path = tmp_path / "regions.csv"
    path.write_text("Region,Revenue\nEast,10\nWest,12\nNorth,9\n", encoding="utf-8")
    with pytest.raises(S.SeriesLookupError, match="time series only") as e:
        S.extract_series(path, ["Revenue"])
    assert "run_python" in str(e.value) and "data-explore" in str(e.value)


def test_row_level_records_say_what_to_use_instead(tmp_path):
    path = tmp_path / "orders.csv"
    rows = "".join(f"2026-01-{d:02d},{d}\n2026-01-{d:02d},{d * 2}\n" for d in (1, 2, 3))
    path.write_text("date,amount\n" + rows, encoding="utf-8")
    with pytest.raises(S.SeriesLookupError, match="single records") as e:
        S.extract_series(path, ["amount"])
    assert e.value.payload["status"] == "duplicate_periods"
    assert "run_python" in str(e.value) and "time series only" in str(e.value)


# --------------------------------------------------------------------------- #
# Periods returned
# --------------------------------------------------------------------------- #


def test_default_is_the_last_twelve_periods_and_says_how_many_exist(tmp_path):
    quarters = [f"{y}Q{q}" for y in range(2016, 2026) for q in range(1, 5)]
    path = _sheet(tmp_path, [["Item"] + quarters, ["Revenue"] + list(range(40))])
    result = S.extract_series(path, ["Revenue"])
    assert result["periods"] == quarters[-12:]
    assert result["periods_available"] == {
        "count": 40,
        "first": "2016Q1",
        "last": "2025Q4",
    }
    assert S.extract_series(path, ["Revenue"], periods="all")["periods"] == quarters


def test_chart_input_uses_the_field_names_a_chart_slide_takes(tmp_path):
    path = _sheet(tmp_path, [["Item", "2024", "2025"], ["Revenue", 10, 12]])
    result = S.extract_series(path, ["Revenue"], periods="all")
    assert result["chart_input"] == {
        "categories": ["2024", "2025"],
        "series": {"Revenue": [10, 12]},
        "source": result["provenance"],
    }


# --------------------------------------------------------------------------- #
# Inventory size and order
# --------------------------------------------------------------------------- #

_WORDS_A = ["alpha", "bravo", "cedar", "delta", "ember"]
_WORDS_B = ["north", "south", "east", "west", "metro"]


def _size(result):
    # As the agent measures a tool result before cutting one.
    return len(json.dumps(result, ensure_ascii=False))


def test_inventory_of_300_csvs_fits_the_budget_and_names_every_newest_copy(tmp_path):
    names = [
        f"{a}_{b}_{c}" for a in _WORDS_A for b in _WORDS_B for c in ("x", "y", "z", "w")
    ]
    for name in names:
        for year in (2023, 2024, 2025):
            rows = "".join(f"{year}-{m:02d},{m}\n" for m in range(1, 13))
            (tmp_path / f"{name}_{year}.csv").write_text(
                "month,units\n" + rows, encoding="utf-8"
            )
    inv = S.inventory_folder(tmp_path)
    assert len(names) * 3 == 300
    assert _size(inv) <= S.INVENTORY_BUDGET_CHARS
    newest = {d["newest"]: d for d in inv["datasets"]}
    assert set(newest) == {f"{name}_2025.csv" for name in names}
    assert all(
        d["data_through"] == "2025-12" and d["copies"] == 3 for d in newest.values()
    )
    # Nothing is cut silently, and the notice comes before the lists.
    keys = list(inv)
    assert keys.index("truncated") < keys.index("summary") < keys.index("datasets")
    assert (
        inv["truncated"]["cut_to_fit"]
        and "subfolder" in inv["truncated"]["how_to_get_it"]
    )


def test_inventory_drops_series_names_before_anything_else(tmp_path):
    for i, name in enumerate(_WORDS_A + _WORDS_B):
        rows = [["Item", "2024Q1", "2024Q2", "2024Q3"]]
        rows += [
            [f"{name} measure number {k} of the pack", k, k + 1, k + 2]
            for k in range(15)
        ]
        _sheet(tmp_path, rows, name=f"{name}_pack.xlsx")
    full = S.inventory_folder(tmp_path, budget=10**9)
    assert "truncated" not in full and "series" in full["data_files"][0]["sheets"][0]
    budget = _size(full) - 1000
    inv = S.inventory_folder(tmp_path, budget=budget)
    assert _size(inv) <= budget
    assert inv["truncated"]["cut_to_fit"][-1].startswith("series names")
    sheet = inv["data_files"][0]["sheets"][0]
    assert "series" not in sheet and sheet["series_count"] == 15
    assert sheet["periods"]["last"] == "2024Q3"


def test_inventory_leads_with_summary_and_datasets(tmp_path):
    _sheet(tmp_path, [["Item", "2024", "2025"], ["A", 1, 2]], name="kpi_2025.xlsx")
    _sheet(tmp_path, [["Item", "2023", "2024"], ["A", 1, 2]], name="kpi_2024.xlsx")
    inv = S.inventory_folder(tmp_path)
    assert list(inv)[:5] == ["status", "folder", "summary", "datasets", "data_files"]
    assert "truncated" not in inv
    # The file to use is listed before its older copy.
    assert [f["file"] for f in inv["data_files"]] == ["kpi_2025.xlsx", "kpi_2024.xlsx"]
    assert inv["datasets"][0]["data_through"] == "2025"


def test_inventory_of_one_file_keeps_its_detail(tmp_path):
    keep = _sheet(tmp_path, [["Item", "2024", "2025"], ["A", 1, 2]], name="a.xlsx")
    _sheet(tmp_path, [["Item", "2024", "2025"], ["B", 1, 2]], name="b.xlsx")
    inv = S.inventory_folder(tmp_path, only=[keep])
    assert [f["file"] for f in inv["data_files"]] == ["a.xlsx"]
    assert inv["data_files"][0]["sheets"][0]["series"] == ["A"]


def test_inventory_stops_walking_a_folder_with_too_many_files(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "MAX_WALK_FILES", 5)
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    for i in range(4):
        (tmp_path / f"note{i}.log").write_text("x", encoding="utf-8")
        (deep / f"more{i}.log").write_text("x", encoding="utf-8")
    # Not recursive: four files, under the cap; unlisted types are only named.
    inv = S.inventory_folder(tmp_path)
    assert inv["other_files"] == [f"note{i}.log" for i in range(4)]
    with pytest.raises(T.DataFileError, match="Narrow the folder"):
        S.inventory_folder(tmp_path, recursive=True)


def test_inventory_reports_a_file_it_may_not_read(tmp_path):
    _sheet(tmp_path, [["Item", "2024", "2025"], ["A", 1, 2]], name="a.xlsx")
    _sheet(tmp_path, [["Item", "2024", "2025"], ["B", 1, 2]], name="b.xlsx")
    inv = S.inventory_folder(tmp_path, may_read=lambda p: p.name != "b.xlsx")
    assert [f["file"] for f in inv["data_files"]] == ["a.xlsx"]
    assert inv["not_read"] == [
        {"file": "b.xlsx", "reason": "outside the folders this agent may read"}
    ]
