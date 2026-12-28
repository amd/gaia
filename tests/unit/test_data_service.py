# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private analysis service receives the authorized snapshot, never a file handle."""

import base64
import csv
import io
from datetime import date, time, timedelta

import pytest

from gaia.agents.tools import file_tools
from gaia.credential_shapes import redact_file_content
from gaia.data_service import analyze
from tests.unit.test_native_service import ask


def _params(path, data, **options):
    return {
        "path": str(path),
        "snapshot": base64.b64encode(data).decode(),
        "options": options,
    }


@pytest.mark.parametrize("ext,sep", [("csv", ","), ("tsv", "\t")])
def test_analysis_uses_only_supplied_bytes(tmp_path, ext, sep):
    path = tmp_path / f"sales.{ext}"
    path.write_text("secret\nonly-on-disk\n")
    data = "Date,Category,Amount\n2025-01-02,Paper,44\n2025-02-10,Paper,22\n"
    params = _params(
        path, data.replace(",", sep).encode(), analysis_type="full", group_by="Category"
    )
    result = analyze("analyze_data_file", params)
    assert result["group_by_results"][0]["Amount_total"] == 66
    assert "trends_analysis" in result
    assert "spending_analysis" in result
    assert "only-on-disk" not in str(result)


def test_rejects_unknown_method_and_analysis_type(tmp_path):
    params = _params(tmp_path / "missing.csv", b"", analysis_type="unknown")
    with pytest.raises(ValueError, match="operation"):
        analyze("read_file", params)
    with pytest.raises(ValueError, match="Expected summary"):
        analyze("analyze_data_file", params)


def test_oversized_table_fails_without_partial_totals(tmp_path):
    params = _params(tmp_path / "large.csv", b"Amount,Name\n" + b"1,A\n" * 100_001)
    result = analyze("analyze_data_file", params)
    assert result["status"] == "error"
    assert "100,000 rows" in result["error"]


@pytest.mark.parametrize("analysis_type", ["summary", "spending", "trends", "full"])
def test_the_helper_answers_for_a_workbook_with_real_dates(tmp_path, analysis_type):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.append(["Date", "Start", "Spent", "Category", "Amount"])
    for month in (11, 12):
        book.active.append(
            [date(2026, month, 1), time(9, 30), timedelta(hours=2), "Food", 44]
        )
    data = io.BytesIO()
    book.save(data)
    params = _params(
        tmp_path / "budget.xlsx", data.getvalue(), analysis_type=analysis_type
    )
    (reply,) = ask(["-m", "gaia.data_service"], ("analyze_data_file", params))
    assert reply["result"]["status"] == "success", reply
    if analysis_type in ("summary", "full"):
        assert reply["result"]["sample_rows"][1]["Date"].startswith("2026-12-01")


RECEIPTS = [
    ["Date", "What", "Paid with", "EUR"],
    *[[f"2026-12-{d:02d}", f"Item {d}", "My card", 10 + d] for d in range(1, 10)],
]


def _table(tmp_path, ext, rows, **options):
    """What the helper answers for *rows* saved as *ext*."""
    if ext == "xlsx":
        openpyxl = pytest.importorskip("openpyxl")
        book, data = openpyxl.Workbook(), io.BytesIO()
        for row in rows:
            book.active.append(row)
        book.save(data)
        raw = data.getvalue()
    else:
        out = io.StringIO()
        csv.writer(out, delimiter="\t" if ext == "tsv" else ",").writerows(rows)
        raw = out.getvalue().encode()
    return analyze("analyze_data_file", _params(tmp_path / f"t.{ext}", raw, **options))


def _rows_size(result):
    return sum(file_tools._json_bytes(row) + 2 for row in result["sample_rows"])


@pytest.mark.parametrize("ext", ["csv", "tsv", "xlsx"])
@pytest.mark.parametrize("analysis_type", ["summary", "full"])
def test_a_small_table_comes_back_whole(tmp_path, ext, analysis_type):
    result = _table(tmp_path, ext, RECEIPTS, analysis_type=analysis_type)
    assert [r["What"] for r in result["sample_rows"]] == [
        f"Item {d}" for d in range(1, 10)
    ]
    assert result["rows_shown"] == "sample_rows is complete: all 9 rows."


def test_the_limit_is_the_size_of_the_rows(tmp_path):
    def table(last):
        rows = [["n", "text"], *[[i, "é" * 100] for i in range(20)], [20, "x" * last]]
        return _table(tmp_path, "xlsx", rows)

    room = file_tools._MAX_ROWS_BYTES - _rows_size(table(1)) + 1
    fits = table(room)
    assert _rows_size(fits) == file_tools._MAX_ROWS_BYTES
    assert len(fits["sample_rows"]) == 21
    over = table(room + 1)
    assert len(over["sample_rows"]) == 5
    assert "the first 5 of 21 rows" in over["rows_shown"]


def test_rows_never_push_the_result_past_what_gaiacpp_sends_whole(tmp_path):
    rows = [[f"c{i}" for i in range(12)]]
    for size in range(1, 40):
        rows.append([f"{size}-{i}-" + "v" * 9 for i in range(12)])
        result = _table(tmp_path, "csv", rows)
        if len(result["sample_rows"]) == size > 5:
            assert file_tools._json_bytes(result) < 16_000
    assert len(result["sample_rows"]) == 5


def test_a_wide_table_is_whole_only_when_it_is_small(tmp_path):
    header = [f"c{i}" for i in range(60)]
    small = _table(tmp_path, "csv", [header, ["1"] * 60])
    assert len(small["sample_rows"][0]) == 60
    wide = [header, ["v" * 200] * 60]
    result = _table(tmp_path, "csv", wide)
    assert len(result["sample_rows"][0]) == 21  # 20 columns and a note
    assert "20 of 60 columns for all 1 row" in result["rows_shown"]
    narrowed = _table(tmp_path, "csv", wide, columns="c58, c59")
    assert narrowed["sample_rows"] == [{"c58": "v" * 200, "c59": "v" * 200}]
    assert "complete for the requested columns" in narrowed["rows_shown"]


@pytest.mark.parametrize("padding", [1, 800])
def test_a_partial_column_match_names_what_is_missing(tmp_path, padding):
    rows = [["ID", "note"], *[[i, "x" * padding] for i in range(9)]]
    result = _table(tmp_path, "csv", rows, columns="id, amount")

    assert result["unmatched_columns"] == ["amount"]
    assert "complete for the requested columns" not in result["rows_shown"]
    assert [str(row["ID"]) for row in result["sample_rows"]] == list(map(str, range(9)))


def test_a_long_sample_uses_the_requested_columns_even_after_column_20(tmp_path):
    header = [f"c{i}" for i in range(24)]
    rows = [header, *[[f"{i}-{j}-" + "x" * 80 for j in range(24)] for i in range(50)]]
    result = _table(tmp_path, "csv", rows, columns="c23, c22")

    assert result["sample_rows"] == [
        {"c23": row[23], "c22": row[22]} for row in rows[1:6]
    ]
    assert "first 5 of 50 rows" in result["rows_shown"]
    assert "20 of 24" not in result["rows_shown"]


@pytest.mark.parametrize("huge_row", [1, 9])
def test_one_huge_cell_does_not_bring_the_other_rows_with_it(tmp_path, huge_row):
    rows = [["id", "note"], *[[i, "ok"] for i in range(1, 10)]]
    rows[huge_row][1] = "x" * 50_000
    result = _table(tmp_path, "csv", rows)
    assert len(result["sample_rows"]) == 5
    assert "too long to show whole" in result["rows_shown"]
    narrowed = _table(tmp_path, "csv", rows, columns="id")
    assert [r["id"] for r in narrowed["sample_rows"]] == [str(i) for i in range(1, 10)]


def test_a_date_range_can_make_a_long_table_fit(tmp_path):
    rows = [["Date", "EUR"]]
    rows += [[f"{2000 + i // 12}-{i % 12 + 1:02d}-01", i] for i in range(300)]
    whole = _table(tmp_path, "csv", rows)
    assert whole["sample_rows"] == [
        {"Date": f"2000-0{i + 1}-01", "EUR": str(i)} for i in range(5)
    ]
    year = _table(tmp_path, "csv", rows, date_range="2010")
    assert len(year["sample_rows"]) == 12
    assert year["rows_shown"] == "sample_rows is complete: all 12 rows in 2010."


def test_an_empty_sheet_claims_no_rows(tmp_path):
    result = _table(tmp_path, "xlsx", [])
    assert result["row_count"] == 0 and "sample_rows" not in result


def test_every_row_of_the_sheet_read_and_a_note_about_the_other(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book, data = openpyxl.Workbook(), io.BytesIO()
    book.active.title = "Receipts"
    for row in RECEIPTS:
        book.active.append(row)
    book.create_sheet("Rates").append(["EUR", "USD"])
    book.save(data)
    params = _params(tmp_path / "two.xlsx", data.getvalue())
    result = analyze("analyze_data_file", params)
    assert len(result["sample_rows"]) == 9
    assert "'Receipts' only" in result["other_sheets_note"]


def test_a_key_in_a_late_row_is_masked_like_one_in_the_first(tmp_path):
    key = "ghp_" + "a1B2" * 9
    rows = [["id", "note"], *[[i, "ok"] for i in range(8)], [8, f"token {key}"]]
    result = _table(tmp_path, "csv", rows)
    assert key in str(result["sample_rows"][8])
    assert "per_group_totals" not in result
    assert "note" in result["per_group_totals_not_computed"]
    masked = redact_file_content(result)
    assert key not in str(masked) and len(masked["sample_rows"]) == 9


@pytest.mark.parametrize("ext", ["csv", "tsv", "xlsx"])
def test_columns_that_share_a_name_are_both_kept(tmp_path, ext):
    rows = [
        ["Item", "Amount", "Amount (2)", "Amount"],
        ["Paper", 10, 1, 200],
        ["Ink", 20, 2, 300],
    ]
    result = _table(tmp_path, ext, rows)
    assert result["columns"] == ["Item", "Amount", "Amount (2)", "Amount (3)"]
    assert result["summary"]["Amount"]["sum"] == 30
    assert result["summary"]["Amount (2)"]["sum"] == 3
    assert result["summary"]["Amount (3)"]["sum"] == 500
    assert len(result["sample_rows"][0]) == 4
    assert "More than one column is named 'Amount'." in result["header_note"]


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_different_column_names_get_no_note(tmp_path, ext):
    assert "header_note" not in _table(tmp_path, ext, RECEIPTS)


def test_many_columns_with_one_name_are_numbered_in_order():
    names, note = file_tools._number_repeats(["A"] * 50_000 + ["", " ", "B"])
    assert names[:3] == ["A", "A (2)", "A (3)"]
    assert names[-4:] == ["A (50000)", "", "(2)", "B"]
    assert len(set(names)) == len(names)
    assert "More than one column is named 'A'." in note


@pytest.mark.parametrize("ext", ["csv", "tsv"])
def test_empty_unnamed_columns_do_not_use_up_the_row_budget(tmp_path, ext):
    blank = [""] * 8
    rows = [["Item", "Amount", *blank], *[[f"Item {i}", i, *blank] for i in range(60)]]
    result = _table(tmp_path, ext, rows)
    assert result["columns"] == ["Item", "Amount"]
    assert len(result["sample_rows"]) == 60
    assert set(result["sample_rows"][0]) == {"Item", "Amount"}
    assert result["rows_shown"] == "sample_rows is complete: all 60 rows."


@pytest.mark.parametrize("ext", ["csv", "tsv"])
def test_an_unnamed_column_with_a_value_is_kept(tmp_path, ext):
    rows = [["Item", "", "", ""], ["Paper", "", "", ""], ["Ink", "", "blue", ""]]
    result = _table(tmp_path, ext, rows)
    assert result["columns"] == ["Item", "(2)"]
    assert [row["(2)"] for row in result["sample_rows"]] == ["", "blue"]
