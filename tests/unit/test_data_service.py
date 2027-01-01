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


@pytest.mark.parametrize("ext", ["csv", "tsv", "xlsx"])
def test_an_invoice_total_is_compared_without_changing_the_source_rows(tmp_path, ext):
    rows = [
        ["Item", "Quantity", "Amount"],
        ["Paper", 2, 10],
        ["Pencils", 3, 15],
        ["Grand Total", 5, 25],
    ]
    result = _table(tmp_path, ext, rows, analysis_type="full")
    assert result["row_count"] == 3
    assert result["summary"]["Amount"]["sum"] == 50
    note = result["summary"]["Amount"]["total_note"]
    assert "other 2 rows add up to 25.00" in note
    assert "reported total is 25.00" in note
    assert "agree" in note
    assert result["total_check"]["other_rows"] == 2
    assert result["total_check"]["columns"]["Amount"] == {
        "reported": 25,
        "sum_of_other_rows": 25,
        "reported_minus_other_rows": 0,
    }
    assert result["total_check"]["columns"]["Quantity"]["sum_of_other_rows"] == 5
    assert result["sample_rows"][-1]["Item"] == "Grand Total"


def test_compare_a_total_between_records_even_when_its_label_is_not_requested(tmp_path):
    rows = [
        ["Period", "Region", "Sales", "Units"],
        ["Jan", "West", "$80.10", 1],
        ["ALL", "Reported total - provisional", "$180", 4],
        ["Feb", "East", "$75", 2],
        ["Mar", "North", "($5.10)", 1],
    ]
    result = _table(tmp_path, "csv", rows, columns="Sales")
    assert result["total_check"]["columns"] == {
        "Sales": {
            "reported": 180,
            "sum_of_other_rows": 150,
            "reported_minus_other_rows": 30,
        }
    }
    assert result["summary"]["Sales"]["sum"] == 330
    note = result["summary"]["Sales"]["total_note"]
    assert "other 3 rows add up to 150.00" in note
    assert "reported total is 180.00" in note
    assert "30.00 higher" in note


@pytest.mark.parametrize(
    "label", ["Total Eclipse", "Total Energy", "Total - Energy", "ALL", 0]
)
def test_an_ordinary_name_or_status_is_not_a_total(tmp_path, label):
    rows = [["Product", "Status", "Count"], [label, "new", 2], ["B", "Total", 3]]
    result = _table(tmp_path, "csv", rows)
    assert "total_check" not in result
    assert result["summary"]["Count"]["sum"] == 5
    assert "total_note" not in result["summary"]["Count"]


@pytest.mark.parametrize(
    "label",
    [
        "Subtotal",
        "North subtotal",
        "Subtotal: North",
        "Subtotal - North",
        "Subtotal for North",
        "Sub-total North",
        "Subtotal (North)",
        "North Total",
        "North Total:",
        "Total for North",
        "Grand Total",
    ],
)
def test_multiple_summary_rows_do_not_produce_a_second_inflated_total(tmp_path, label):
    rows = [["Item", "Amount"], ["A", 10], [label, 10], ["B", 15], ["Total", 25]]
    result = _table(tmp_path, "csv", rows)
    assert "columns" not in result["total_check"]
    assert "multiple" in result["total_check"]["note"].lower()
    assert "total_note" not in result["summary"]["Amount"]
    assert result["row_count"] == 4


def test_a_business_name_is_still_a_record_beside_a_grand_total(tmp_path):
    rows = [
        ["Customer", "Amount"],
        ["Total Energy", 10],
        ["B", 15],
        ["Grand total", 25],
    ]
    result = _table(tmp_path, "csv", rows)
    assert result["total_check"]["columns"]["Amount"]["sum_of_other_rows"] == 25
    assert "agree" in result["summary"]["Amount"]["total_note"]


def test_check_uses_all_rows_even_beyond_the_displayed_sample(tmp_path):
    rows = [["Item", "Amount"]] + [[f"item {i}", 1] for i in range(600)]
    rows.insert(300, ["Grand total", 550])
    result = _table(tmp_path, "csv", rows)
    assert len(result["sample_rows"]) < 600
    assert (
        result["total_check"]["columns"]["Amount"]["reported_minus_other_rows"] == -50
    )
    assert "50.00 lower" in result["summary"]["Amount"]["total_note"]


def test_a_single_record_and_total_use_the_precision_shown_in_the_note(tmp_path):
    rows = [["Item", "Amount"], ["Paper", 1.004], ["Total", 1.006]]
    result = _table(tmp_path, "csv", rows)
    note = result["summary"]["Amount"]["total_note"]
    assert "the other row adds up to 1.00" in note
    assert "reported total is 1.01" in note
    assert "0.01 higher" in note
    assert (
        result["total_check"]["columns"]["Amount"]["reported_minus_other_rows"] == 0.01
    )


def test_a_date_filter_does_not_compare_against_a_total_it_excluded(tmp_path):
    rows = [["Month", "Amount"], ["2026-01", 5], ["2026-02", 10], ["Total", 15]]
    result = _table(tmp_path, "csv", rows, date_range="2026")
    assert result["row_count"] == 2
    assert result["summary"]["Amount"]["sum"] == 15
    assert "total_check" not in result


def test_missing_amounts_do_not_turn_into_zeroes_in_a_total_check(tmp_path):
    rows = [
        ["Item", "Amount", "Count"],
        ["A", 10, 3],
        ["B", "", 1],
        ["Total", 20, 4],
    ]
    result = _table(tmp_path, "csv", rows)
    assert set(result["total_check"]["columns"]) == {"Count"}


def test_missing_formula_results_are_unknown_in_groups_and_spending(tmp_path):
    rows = [
        ["Month", "Rent", "Food", "Total"],
        ["Jan", 900, 302, "=B2+C2"],
        ["Feb", 900, 303, "=B3+C3"],
        ["Sum", "=SUM(B2:B3)", "=SUM(C2:C3)", "=SUM(D2:D3)"],
    ]
    result = _table(tmp_path, "xlsx", rows, analysis_type="full", group_by="Month")
    groups = {row["Month"]: row for row in result["group_by_results"]}
    assert groups["Sum"]["Rent_total"] is None
    assert groups["Sum"]["Food_total"] is None
    assert groups["Jan"]["Rent_total"] == 900
    spending = result["spending_analysis"]
    assert spending["total_transactions"] == 0
    assert "Total" in spending["message"]
    for field in (
        "net",
        "total_spending",
        "total_income",
        "avg_transaction",
        "largest_expense",
        "largest_income",
    ):
        assert spending[field] is None


@pytest.mark.parametrize(
    "ext, missing", [("xlsx", "=1+2"), ("csv", "N/A"), ("tsv", "NaN"), ("csv", "")]
)
def test_missing_totals_sort_last_and_keep_mixed_values(tmp_path, ext, missing):
    rows = [
        ["Team", "Date", "Amount", "Units"],
        ["Unknown", "2026-01-01", missing, 7],
        ["Mixed", "2026-02-01", -8, None],
        ["Mixed", "2026-02-02", None, 4],
        ["Zero", "2026-03-01", 0, 8],
        ["Charge", "Q2 2026", -4, 9],
        ["Pending", "Q3 2026", None, None],
    ]
    result = _table(tmp_path, ext, rows, analysis_type="full", group_by="Team")
    groups = result["group_by_results"]
    assert [g["Amount_total"] for g in groups] == [0, -4, -8, None, None]
    assert result["top_1"]["Team"] == "Zero"
    assert groups[2]["row_count"] == 2 and groups[2]["Units_total"] == 4
    assert groups[3]["Units_total"] == 7 and groups[4]["Units_total"] is None

    spending = result["spending_analysis"]
    assert spending["total_transactions"] == 3 and spending["net"] == -12
    assert spending["monthly_breakdown"] == [
        {"month": "2026-01", "net": None, "spending": None, "income": None},
        {"month": "2026-02", "net": -8, "spending": 8, "income": 0},
        {"month": "2026-03", "net": 0, "spending": 0, "income": 0},
    ]
    assert spending["quarterly_breakdown"] == [
        {"quarter": "2026-Q2", "net": -4, "spending": 4, "income": 0},
        {"quarter": "2026-Q3", "net": None, "spending": None, "income": None},
    ]


def test_split_debit_and_credit_totals_require_numbers_independently(tmp_path):
    rows = [["Team", "Debit", "Credit"], ["A", "=C2", 0], ["B", None, 5]]
    result = _table(tmp_path, "xlsx", rows, analysis_type="spending")
    spending = result["spending_analysis"]
    assert spending["total_debits"] is None
    assert spending["total_credits"] == 5
    assert spending["net"] is None

    rows = [["Team", "Debit", "Credit"], ["A", 0, "=B2"], ["B", None, None]]
    result = _table(tmp_path, "xlsx", rows, analysis_type="spending")
    spending = result["spending_analysis"]
    assert spending["total_debits"] == 0
    assert spending["total_credits"] is None
    assert spending["total_transactions"] == 1
    assert spending["net"] == spending["avg_transaction"] == 0
    assert spending["total_income"] == spending["total_spending"] == 0
    assert "message" not in spending


def test_an_unmeasured_column_has_no_top_group(tmp_path):
    rows = [["Team", "Amount"], ["A", "NaN"], ["B", "NaN"]]
    result = _table(tmp_path, "csv", rows, analysis_type="full", group_by="Team")
    assert "top_1" not in result
    assert [g["Amount_total"] for g in result["group_by_results"]] == [None, None]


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
