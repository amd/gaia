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


@pytest.mark.parametrize("ext", ["csv", "tsv"])
@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_line_breaks_keep_group_names_distinct(tmp_path, ext, newline):
    region = f"North{newline}East"
    rows = [["Region", "Amount"], [region, 40], ["NorthEast", 30], ["West", 60]]
    result = _table(tmp_path, ext, rows, group_by="Region")

    assert result["row_count"] == 3
    assert result["sample_rows"][0]["Region"] == region
    totals = {r["Region"]: r["Amount_total"] for r in result["group_by_results"]}
    assert totals == {region: 40, "NorthEast": 30, "West": 60}
    assert result["top_1"]["Region"] == "West"


@pytest.mark.parametrize("ext", ["csv", "tsv", "xlsx"])
@pytest.mark.parametrize("amount", ["10\n20", "1\n234,50"])
def test_digits_on_separate_lines_are_not_one_amount(tmp_path, ext, amount):
    rows = [
        ["Region", "Amount"],
        ["North", 30],
        ["South", amount],
        ["East", 20],
        ["West", 10],
    ]
    result = _table(tmp_path, ext, rows, group_by="Region")

    assert result["sample_rows"][1]["Amount"] == amount
    summary = result["summary"]["Amount"]
    assert summary["sum"] == 60
    assert summary["count"] == 3
    assert summary["cells_without_number"] == 1
    assert result["top_1"]["Region"] == "North"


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


def _analyze_text(text, **options):
    return analyze("analyze_data_file", _params("ledger.csv", text.encode(), **options))


@pytest.mark.parametrize(
    "cells,total",
    [
        (["1.234,50", "89,90", "2.500,00"], 3824.4),
        (["12,50", "1.234"], 1246.5),
        (["1.234.567,50", "1.000.000"], 2234567.5),
        (["1 234,50", "1\u00a0000,25", "1\u202f000"], 3234.75),
        (["€ 1.234,50", "-89,90 €", "(1.000,00)"], 144.6),
        (["0,125", "0,250"], 0.38),
        # Decimal points, as before.
        (["1,234.50", "89.90", "2,500.00"], 3824.4),
        (["45,000", "1,234"], 46234),
        (["012,345", "01,234"], 13579),
        (["012,345", "12,5"], 12357.5),
        (["0,500", "000,123"], 0.62),
        (["1,234,567", "45,000"], 1279567),
        (["12,34,567", "500"], 1235067),
        (["1,234.", "950.", "1,500.25", "12,34,567."], 1238251.25),
        # Each cell says which style it uses.
        (["1.234,50", "1,234.50"], 2469),
        # Comma thousands stay thousands beside a lone "12,5".
        (["45,000", "30,000", "12,5"], 75012.5),
        (["1,234", "500", "89,90"], 1823.9),
        (["45,000", "12,3456"], 45012.35),
        # A cell that proves the decimal comma settles "45,000".
        (["45,000", "12,5", "1.234,50"], 1292),
        (["45,000", "12,5", "0,500"], 58),
        (["89,90", "12,50"], 102.4),
        # In a mixed column the majority settles the cells that fit both styles.
        (["12,50", "1.234,50", "89,90", "7.25", "1.234"], 2578.15),
        (["12,50", "1,250", "89,90", "7,25"], 110.9),
        # "0,750" is zero-led, so "1,250" is no vote against the comma.
        (["0,750", "1,250", "2,500", "12,50", "7.25"], 24.25),
        # "1.234,50" is not zero-led, so "45,000" keeps its vote.
        (["45,000"] * 10 + ["1,234.50", "1.234,50", "2.500,75"], 454969.75),
        # "0,75" has two decimals, so it says nothing about "45,000".
        (["45,000"] * 10 + ["1,234.50", "0,75", "0,50"], 451235.75),
        (["12.50", "1,234.50", "89.90", "7,25", "1,250"], 2594.15),
        (["12.50", "89.90", "7,25", "1.234"], 110.88),
        # A tie keeps the decimal point, and "45,000" counts for it.
        (["12,50", "7.25", "1.234"], 20.98),
        (["45,000", "30,000", "1,234.50", "12,5", "89,90"], 76336.9),
    ],
)
def test_amounts_are_read_in_their_columns_decimal_style(cells, total):
    text = "Item;Betrag\n" + "".join(f"Row {i};{c}\n" for i, c in enumerate(cells))
    summary = _analyze_text(text)["summary"]["Betrag"]
    assert summary["sum"] == total
    assert summary["count"] == len(cells)


def _german_ledger(**options):
    return _analyze_text(
        "Datum;Posten;ID;Betrag\n"
        "01.02.2026;Item-1;1001;1.234,50\n"
        "03.02.2026;Item-2;1002;89,90\n"
        "10.02.2026;Item-400;1003;2.500,00\n"
        "01.03.2026;Item-401;1004;-12,50\n",
        **options,
    )


def test_ledger_distinguishes_dates_and_item_labels():
    result = _german_ledger()
    expected = {"Datum": "date", "Posten": "text", "ID": "numeric", "Betrag": "numeric"}
    assert result["column_types"] == expected
    assert {k: v["type"] for k, v in result["summary"].items()} == expected
    assert result["summary"]["Betrag"]["sum"] == 3811.90


@pytest.mark.parametrize("month,count", [("2026-02", 3), ("2026-04", 0)])
def test_ledger_filters_on_datum(month, count):
    result = _german_ledger(date_range=month)
    assert result["status"] == "success"
    assert result["date_column"] == "Datum"
    assert result["numeric_date_order"] == {"Datum": "day-first"}
    assert result["row_count"] == count
    if count:
        assert result["summary"]["Betrag"]["sum"] == 3824.40


@pytest.mark.parametrize(
    "date,amount", [("Date", "Amount"), ("DATUM", "Betrag (EUR)"), ("Date", "Betrag")]
)
def test_ledger_ignores_format_and_amount_type(date, amount):
    result = _analyze_text(
        f"Datumsformat;{date};Betragsart;{amount}\n"
        "ISO;2026-02-01;Soll;-12,50\n"
        "ISO;2026-03-01;Haben;39,90\n",
        date_range="2026-02",
        analysis_type="full",
    )
    assert result["date_column"] == date
    assert result["row_count"] == 1
    spending = result["spending_analysis"]
    assert spending["date_column"] == date
    assert spending["primary_amount_column"] == amount
    assert spending["net"] == -12.50
    month = result["trends_analysis"]["monthly"][0]
    assert (month["period"], month["total"]) == ("2026-02", -12.50)


@pytest.mark.parametrize(
    "header,extra",
    [
        ("Datum;Sample Date;Cost", "NAD83"),
        ("Betrag Fremdwährung;Booking Date;Amount", "250"),
    ],
)
def test_english_columns_win_over_german_names(header, extra):
    result = _analyze_text(
        f"{header}\n{extra};2026-02-01;10\n{extra};2026-03-01;20\n",
        date_range="2026-02",
        analysis_type="full",
    )
    _, date, amount = header.split(";")
    assert result["date_column"] == date
    assert result["row_count"] == 1
    assert result["spending_analysis"]["primary_amount_column"] == amount
    month = result["trends_analysis"]["monthly"][0]
    assert (month["period"], month["total"]) == ("2026-02", 10)


@pytest.mark.parametrize(
    "other,value,date,amount",
    [
        ("CUSTOMERID", "98501", "POSTINGDATE", "GROSSAMOUNT"),
        ("paymentid", "98501", "orderdate", "netamount"),
        ("Balance", "98501", "Date", "Payment"),
        ("Fee", "3", "Date", "Payments"),
        ("Payment Date", "2025-12-31", "Date", "Amount"),
        ("Payment Number", "98501", "Date", "Units"),
        ("Payment #", "98501", "Date", "Units"),
        ("PaymentID", "98501", "ProcessingDate", "Amount"),
        ("Payment ID", "98501", "Booking Date", "Amount"),
        ("Payment Reference", "758013", "Date", "Amount"),
        ("Transaction ID", "710029", "Date", "Amount"),
        ("Last Updated", "2026-01-30", "Date", "Amount"),
        ("Candidate", "Sky", "Posting Date", "Payment"),
        ("Runtime Hours", "4", "Expense Date", "Cost"),
        ("Time", "14:30", "Booking Date", "Cost"),
        ("paymentref", "122", "Date", "Rent"),
        ("paymentreference", "122", "Date", "Rent"),
        ("amountkey", "122", "Date", "Rent"),
        ("Internet Plan", "12", "Date", "Amount"),
        ("Payment Method", "card", "Date", "Amount"),
        ("Amount Code", "1220", "Date", "Amount"),
        ("Amount Type", "single", "Date", "Amount"),
        ("Payment ID", "12885", "Datum", "Betrag"),
        ("Transaction ID", "0293", "Datum", "Betrag (EUR)"),
        ("PaymentID", "110", "Booking_Date", "GrossAmount"),
        ("Payment_Method", "cash", "PaymentDate", "Transaction Amount"),
        ("Balance", "1800", "Timestamp", "Amount (USD)"),
        ("Sales Rep ID", "870", "OrderDate", "Total"),
    ],
)
def test_ledger_reports_agree_with_the_filtered_amount(other, value, date, amount):
    text = (
        f"{other};{date};{amount}\n"
        f"{value};2026-02-01;10\n"
        f"{value};2026-03-01;20\n"
    )
    result = _analyze_text(text, analysis_type="full", date_range="2026-02")
    assert result["status"] == "success"
    assert result["date_column"] == date
    assert result["row_count"] == 1
    assert result["summary"][amount]["sum"] == 10
    spending = result["spending_analysis"]
    assert spending["primary_amount_column"] == amount
    assert spending["date_column"] == date
    assert spending["net"] == 10
    trends = result["trends_analysis"]
    assert trends["amount_column"] == amount
    assert trends["date_column"] == date
    assert [(r["period"], r["total"]) for r in trends["monthly"]] == [("2026-02", 10)]


def test_ledger_header_posted_amount_wins_over_balance():
    result = _analyze_text(
        "Date;Shop;Units;Posted Amount;Balance\n"
        "2026-02-01;A;10;1;1000\n"
        "2026-02-02;B;1;10;900\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["net"] == 11
    assert result["trends_analysis"]["monthly"][0]["total"] == 11
    assert result["top_1"]["Shop"] == "B"


@pytest.mark.parametrize("side", ["Debit", "Debits", "DEBITS"])
def test_ledger_header_split_amounts_keep_both_sides(side):
    result = _analyze_text(
        f"Date;{side};Credits;Balance\n"
        "2026-02-01;5;0;1000\n"
        "2026-02-02;0;20;1020\n",
        analysis_type="full",
    )
    spending = result["spending_analysis"]
    assert (spending["total_debits"], spending["total_credits"]) == (5, 20)
    assert spending["net"] == 15
    assert result["trends_analysis"]["monthly"][0]["total"] == 15
    assert spending["monthly_breakdown"][0]["net"] == 15


@pytest.mark.parametrize("order", ["Debit;Credit", "Credit;Debit"])
def test_ledger_header_split_daily_values_are_not_netted_before_spending(order):
    first, second = ("-5;20", ";6") if order.startswith("Debit") else ("20;-5", "6;")
    text = f"Date;Shop;{order}\n" f"2026-02-01;A;{first}\n" f"2026-02-02;B;{second}\n"
    result = _analyze_text(text, analysis_type="full")
    spending = result["spending_analysis"]
    assert spending["total_spending"] == 5
    assert spending["total_income"] == 26
    assert spending["net"] == 21
    assert spending["monthly_breakdown"] == [
        {"month": "2026-02", "net": 21, "spending": 5, "income": 26}
    ]
    trends = _analyze_text(text, analysis_type="trends")["trends_analysis"]
    assert trends["monthly"][0]["total"] == 21
    assert (trends["debit_column"], trends["credit_column"]) == ("Debit", "Credit")


@pytest.mark.parametrize(
    "other",
    [
        "Credit Limit",
        "Credit Balance",
        "Credit Fee",
        "Fee Amount",
        "Credit Fee Amount",
        "Balance Amount",
    ],
)
def test_ledger_header_split_uses_the_actual_credit(other):
    result = _analyze_text(
        f"Date;{other};Debit;Credit\n2026-02-01;1000;5;20\n",
        analysis_type="full",
    )
    spending = result["spending_analysis"]
    assert spending["credit_column"] == "Credit"
    assert spending["net"] == 15
    assert result["trends_analysis"]["monthly"][0]["total"] == 15


def test_ledger_header_limit_alone_is_not_a_credit():
    result = _analyze_text(
        "Date;Debit;Credit Limit\n2026-02-01;-10;5000\n", analysis_type="full"
    )
    assert "separate_columns_detected" not in result["spending_analysis"]
    assert result["spending_analysis"]["net"] == -10


@pytest.mark.parametrize("unreadable", ["=5+5", "N/A"])
def test_ledger_header_missing_debit_is_not_a_zero_transaction(tmp_path, unreadable):
    rows = [
        ["Date", "Debit", "Credit"],
        ["2026-01-01", unreadable, 0],
        ["2026-02-01", -10, 0],
    ]
    result = _table(tmp_path, "xlsx", rows, analysis_type="full")
    spending = result["spending_analysis"]
    assert spending["total_transactions"] == 1
    assert spending["avg_transaction"] == -10
    assert spending["monthly_breakdown"][0]["net"] is None
    assert [r["period"] for r in result["trends_analysis"]["monthly"]] == ["2026-02"]


@pytest.mark.parametrize("other", ["Balance", "Fee Amount", "Balance Amount"])
def test_ledger_header_group_ranking_uses_payment_before_balance(other):
    result = _analyze_text(
        f"Shop;{other};Payment\nA;900;1\nB;100;10\n", group_by="Shop"
    )
    assert result["group_by_sort_column"] == "Payment"
    assert result["top_1"]["Shop"] == "B"


@pytest.mark.parametrize("heading", ["Number of Orders", "Order Count"])
def test_ledger_header_group_ranking_keeps_counts(heading):
    result = _analyze_text(
        f"Shop;{heading}\nA;1\nB;20\n", group_by="Shop", columns=heading
    )
    assert result["group_by_sort_column"] == heading
    assert result["top_1"]["Shop"] == "B"


def test_payment_date_is_not_a_payment_amount():
    result = _analyze_text(
        "Payment Date;Amount\n2026-02-01;10\n2026-03-01;20\n",
        analysis_type="full",
    )
    spending = result["spending_analysis"]
    assert spending["detected_amount_columns"] == ["Amount"]
    assert spending["net"] == 30
    trends = result["trends_analysis"]
    assert [row["total"] for row in trends["monthly"]] == [10, 20]


def test_a_payment_identifier_is_not_a_fallback_amount():
    result = _analyze_text(
        "Payment ID;Year\n98501;2026\n98502;2027\n", analysis_type="full"
    )
    assert result["summary"]["Payment ID"]["count"] == 2
    assert result["spending_analysis"]["detected_amount_columns"] == []
    assert "net" not in result["spending_analysis"]
    assert "monthly" not in result["trends_analysis"]


@pytest.mark.parametrize("code", ["Amount Code", "Sales ID", "Revenue_ID"])
def test_group_ranking_uses_the_amount_instead_of_a_code(code):
    result = _analyze_text(f"Shop;{code};Amount\nA;900;1\nB;100;10\n", group_by="Shop")
    assert result["group_by_sort_column"] == "Amount"
    assert result["top_1"]["Shop"] == "B"
    assert result["group_by_results"][0][code + "_total"] == 100


@pytest.mark.parametrize(
    "date", ["duedate", "shipdate", "transdate", "Dates", "posting_date"]
)
@pytest.mark.parametrize(
    "amount", ["Subtotal", "grandtotal", "totalcost", "amountpaid"]
)
def test_ledger_header_compact_date_and_money(date, amount):
    text = f"{date};Shop;Qty;{amount}\n2026-02-01;A;8;1\n2026-02-02;B;1;10\n"
    result = _analyze_text(
        text, analysis_type="full", date_range="2026-02", group_by="Shop"
    )
    assert result["date_column"] == date
    assert result["group_by_sort_column"] == amount
    assert result["top_1"]["Shop"] == "B"
    assert result["spending_analysis"]["net"] == 11
    assert result["trends_analysis"]["monthly"][0]["total"] == 11


@pytest.mark.parametrize(
    "extra",
    [
        "Tax Amount",
        "VAT Amount",
        "Discount Amount",
        "Total Tax",
        "VAT Total",
        "TaxTotal",
    ],
)
@pytest.mark.parametrize("primary", ["Total", "Total incl. Tax", "Price", "Payment"])
def test_ledger_header_qualified_amount_does_not_displace_total(extra, primary):
    result = _analyze_text(
        f"Date;Shop;{primary};{extra}\n2026-02-01;A;10;4\n2026-02-02;B;15;2\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["net"] == 25
    assert result["trends_analysis"]["monthly"][0]["total"] == 25
    assert result["top_1"]["Shop"] == "B"


@pytest.mark.parametrize(
    "primary",
    ["Total", "Amount (USD)", "Total incl. Tax", "Total including VAT", "Payment"],
)
@pytest.mark.parametrize(
    "part", ["Subtotal", "Sub Total", "Total Tax", "VAT Total", "Total Discount"]
)
def test_ledger_header_final_total_outranks_earlier_component(part, primary):
    result = _analyze_text(
        f"Date;Shop;{part};Tax Amount;{primary}\n2026-02-01;A;100;20;120\n2026-02-02;B;99;25;124\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["net"] == 244
    assert result["trends_analysis"]["monthly"][0]["total"] == 244
    assert result["group_by_sort_column"] == primary
    assert result["top_1"]["Shop"] == "B"


@pytest.mark.parametrize("blank", ["-", "$ -", "—", "€ –"])
def test_ledger_header_accounting_dash_is_empty_on_the_opposite_side(blank):
    result = _analyze_text(
        f"Date;Debit;Credit;VAT Amount\n2026-02-01;20;{blank};4\n2026-02-02;{blank};45;9\n",
        analysis_type="full",
    )
    spending = result["spending_analysis"]
    assert (spending["total_debits"], spending["total_credits"]) == (20, 45)
    assert spending["net"] == 25
    assert "cells_without_number" not in spending
    assert result["trends_analysis"]["monthly"][0]["total"] == 25
    assert "cells_without_number" not in result["trends_analysis"]


@pytest.mark.parametrize(
    "measure",
    ["Credit Limit", "Number Sold", "Year Total", "Month Total", "Order Value"],
)
def test_ledger_header_group_metrics_are_ranked(measure):
    result = _analyze_text(
        f"Region;Units;{measure}\nA;90;1\nB;10;20\n",
        group_by="Region",
        columns=measure if measure in ("Credit Limit", "Number Sold") else None,
    )
    assert result["group_by_sort_column"] == measure
    assert result["top_1"]["Region"] == "B"


@pytest.mark.parametrize("date", ["createddate", "txndate", "invoicedate", "paiddate"])
def test_ledger_header_joined_dates_are_available_as_a_last_choice(date):
    text = f"Candidate;Update;{date};Amount\nSam;1;2026-02-01;10\nJo;2;2026-03-02;12\n"
    result = _analyze_text(text, analysis_type="full", date_range="2026-02")
    assert result["date_column"] == date
    assert result["spending_analysis"]["net"] == 10
    assert result["trends_analysis"]["monthly"][0]["total"] == 10


@pytest.mark.parametrize(
    "extra",
    [
        "Total Hours",
        "Total Items",
        "Total Orders",
        "Total Units",
        "Total Quantity",
        "Total Transactions",
        "Total Qty",
    ],
)
def test_ledger_header_counts_do_not_replace_a_cost_or_split_entry(extra):
    result = _analyze_text(
        f"Date;Shop;Cost;{extra}\n2026-02-01;A;10;20\n2026-02-02;B;20;1\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["net"] == 30
    assert result["trends_analysis"]["monthly"][0]["total"] == 30
    assert result["group_by_sort_column"] == "Cost"
    assert result["top_1"]["Shop"] == "B"
    split = _analyze_text(
        f"Date;Debit;Credit;{extra}\n2026-02-01;15;25;89\n", analysis_type="full"
    )
    assert split["spending_analysis"]["net"] == 10
    assert split["trends_analysis"]["monthly"][0]["total"] == 10


@pytest.mark.parametrize("debit_sign", [-1, 1])
@pytest.mark.parametrize("credit_sign", [-1, 1])
def test_ledger_header_infers_signs_before_filtering(debit_sign, credit_sign):
    text = (
        f"Date;Debit;Credit\n2026-01-01;{100 * debit_sign};{500 * credit_sign}\n"
        f"2026-01-02;{50 * debit_sign};\n2026-02-01;{-20 * debit_sign};\n"
    )
    result = _analyze_text(text, analysis_type="full")
    spending = result["spending_analysis"]
    assert (spending["net"], spending["total_spending"]) == (370, 130)
    assert (spending["total_debits"], spending["total_credits"]) == (130, 500)
    assert spending["largest_expense"] == -100
    assert [m["total"] for m in result["trends_analysis"]["monthly"]] == [350, 20]
    feb = _analyze_text(text, analysis_type="full", date_range="2026-02")
    assert feb["spending_analysis"]["net"] == 20
    assert feb["trends_analysis"]["monthly"][0]["total"] == 20


@pytest.mark.parametrize("refunds", [("-1000.00", "-0.30"), ("-0.30", "-1000.00")])
def test_ledger_header_balanced_debits_do_not_flip_when_refunds_change_order(refunds):
    text = (
        "Date;Debit;Credit\n2026-01-01;0.30;0\n2026-01-02;1000.00;0\n"
        f"2026-02-01;{refunds[0]};0\n2026-02-02;{refunds[1]};0\n"
    )
    result = _analyze_text(text, analysis_type="full", date_range="2026-01")
    assert result["spending_analysis"]["net"] == -1000.30
    assert result["trends_analysis"]["monthly"][0]["total"] == -1000.30


@pytest.mark.parametrize("sign", [1, -1])
def test_ledger_header_signed_amount_resolves_refund_majority(sign):
    text = (
        f"Date;Amount;Debit;Credit\n2026-01-01;-100;{100 * sign};0\n"
        f"2026-02-01;10;{-10 * sign};0\n2026-02-02;20;{-20 * sign};0\n"
        f"2026-01-01;200;0;{200 * sign}\n"
        f"2026-02-03;-1;0;{-1 * sign}\n2026-02-04;-2;0;{-2 * sign}\n"
    )
    for month, expected in [(None, (127, 70, 197)), ("2026-02", (27, -30, -3))]:
        result = _analyze_text(text, analysis_type="full", date_range=month)
        spending = result["spending_analysis"]
        assert (
            spending["net"],
            spending["total_debits"],
            spending["total_credits"],
        ) == expected
        assert "Amount" in spending["separate_columns_note"]


def test_ledger_header_reports_inconsistent_amount_and_components():
    text = "Date;Amount;Debit;Credit\n2026-01-01;-100;20;0\n2026-01-02;50;0;10\n"
    spending = _analyze_text(text, analysis_type="full")["spending_analysis"]
    assert spending["net"] == -50
    assert "do not match" in spending["separate_columns_note"]


def test_ledger_header_reversals_on_credits_and_tied_signs():
    text = "Date;Debit;Credit\n2026-01-01;-100;-500\n2026-02-01;20;150\n"
    result = _analyze_text(text, analysis_type="full")
    spending = result["spending_analysis"]
    assert spending["net"] == 270
    assert (spending["total_debits"], spending["total_credits"]) == (80, 350)
    assert [m["total"] for m in result["trends_analysis"]["monthly"]] == [400, -130]
    assert "tie" in spending["net_calculation"]


def test_ledger_header_mixed_signs_preserve_reversals_after_filtering():
    text = "Date;Debit;Credit\n2026-01-01;100;30\n2026-02-01;-20;-5\n"
    result = _analyze_text(text, analysis_type="full")
    spending = result["spending_analysis"]
    assert (spending["total_debits"], spending["total_credits"]) == (80, 25)
    assert (spending["total_spending"], spending["total_income"]) == (80, 25)
    assert spending["net"] == -55
    assert [m["total"] for m in result["trends_analysis"]["monthly"]] == [-70, 15]
    feb = _analyze_text(text, analysis_type="full", date_range="2026-02")
    assert feb["spending_analysis"]["net"] == 15
    assert feb["spending_analysis"]["largest_expense"] == 0
    assert feb["spending_analysis"]["largest_income"] == 0


@pytest.mark.parametrize(
    "month, matched", [("2026-02", 360), ("2026-03", 40), ("2026-04", 0)]
)
def test_ledger_header_filtered_count_is_distinct_from_file_total(month, matched):
    text = "Date;Reference;Amount\n" + "".join(
        f"2026-0{2 if i % 10 else 3}-01;Item-{i};10\n" for i in range(400)
    )
    result = _analyze_text(text, date_range=month)
    assert result["row_count"] == matched
    assert result["source_row_count"] == 400
    assert result["date_rows_outside_range"] == 400 - matched
    assert "date_rows_blank" not in result
    if matched == 360:
        assert "every matching row" in result["rows_shown"]


def test_ledger_header_date_filter_accounts_for_empty_and_unreadable_dates():
    result = _analyze_text(
        "Date;Amount\n2026-02-01;20\n;5\nsoon;7\n2026-03-04;3\n",
        date_range="2026-02",
    )
    assert result["row_count"] == result["date_rows_outside_range"] == 1
    assert result["date_rows_blank"] == result["date_rows_unreadable"] == 1
    assert result["source_row_count"] == 4


@pytest.mark.parametrize(
    "total", ["Total Amount", "Amount (USD)", "Transaction Amount"]
)
def test_ledger_header_net_amount_beats_unit_price(total):
    result = _analyze_text(
        f"Date;Shop;Unit Price;Qty;{total}\n2026-02-01;A;5;10;50\n2026-02-02;B;10;1;10\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["net"] == 60
    assert result["trends_analysis"]["monthly"][0]["total"] == 60
    assert result["top_1"]["Shop"] == "A"


def test_ledger_header_posted_debit_and_credit_are_amounts():
    result = _analyze_text(
        "Date;Posted Debit;Posted Credit\n2026-02-01;20;45\n", analysis_type="full"
    )
    assert result["spending_analysis"]["net"] == 25
    assert result["trends_analysis"]["monthly"][0]["total"] == 25


@pytest.mark.parametrize("measure", ["Number Sold", "Credit Limit"])
def test_ledger_header_group_priority_ignores_payment_id(measure):
    result = _analyze_text(
        f"Region;Payment ID;{measure}\nA;101;2\nB;10;100\n",
        group_by="Region",
        analysis_type="full",
    )
    assert result["group_by_sort_column"] == measure
    assert result["top_1"]["Region"] == "B"
    assert "net" not in result["spending_analysis"]


@pytest.mark.parametrize(
    "first,second",
    [
        ("Payment", "Total Interest"),
        ("Cost", "Total Miles"),
        ("Payment", "Amount Due"),
        ("Payment", "Running Total"),
        ("Gross", "Net Amount"),
        ("Price", "Total Cost"),
        ("Cost", "Amount"),
    ],
)
def test_ledger_equivalent_payments_follow_file_order(first, second):
    result = _analyze_text(
        f"Date;{first};{second}\n2026-02-01;1000;295\n",
        analysis_type="full",
    )
    assert result["spending_analysis"]["primary_amount_column"] == first
    assert result["spending_analysis"]["net"] == 1000
    assert result["trends_analysis"]["monthly"][0]["total"] == 1000


@pytest.mark.parametrize(
    "other,payment",
    [
        ("Qty", "Amount (no VAT)"),
        ("Qty", "Amount (without Tax)"),
        ("quantity", "totalsales"),
        ("Menge", "Nettobetrag"),
        ("Cantidad", "Costo"),
        ("Qty", "totalprice"),
        ("Payment ID", "coste"),
        ("quantity", "linetotal"),
        ("qty", "listprice"),
        ("qty", "amountusd"),
        ("Qty", "Total (Pounds)"),
        ("Qty", "AMOUNTEUR"),
        ("Quantita", "Totale"),
        ("hours", "netpay"),
        ("hours", "grosspay"),
        ("qty", "lineamount"),
        ("qty", "linecost"),
        ("Total Miles", "Cost"),
        ("Running Total", "Payment"),
        ("Total Interest", "Payment"),
    ],
)
def test_ledger_preserves_qualified_and_joined_amounts(other, payment):
    result = _analyze_text(
        f"Date;{other};{payment}\n2026-02-01;5;30\n2026-03-01;2;20\n",
        analysis_type="full",
        date_range="2026-02",
    )
    assert result["spending_analysis"]["primary_amount_column"] == payment
    assert result["spending_analysis"]["net"] == 30
    assert result["trends_analysis"]["monthly"][0]["total"] == 30


@pytest.mark.parametrize("sub", ["Subtotal", "Sub Total", "Line Subtotal"])
@pytest.mark.parametrize("fee_first", [False, True])
def test_ledger_keeps_subtotal_ahead_of_delivery_fee(sub, fee_first):
    headings, a, b = (
        (f"Delivery Fee;{sub}", "2;100", "15;10")
        if fee_first
        else (f"{sub};Delivery Fee", "100;2", "10;15")
    )
    result = _analyze_text(
        f"Date;Shop;{headings}\n2026-02-01;A;{a}\n2026-02-02;B;{b}\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["primary_amount_column"] == sub
    assert result["spending_analysis"]["net"] == 110
    assert result["trends_analysis"]["monthly"][0]["total"] == 110
    assert result["top_1"]["Shop"] == "A"


@pytest.mark.parametrize("fee_first", [False, True])
def test_ledger_ranks_fees_above_tax_in_both_orders(fee_first):
    headings, a, b = (
        ("Course Fee;Tax Amount", "100;2", "10;15")
        if fee_first
        else ("Tax Amount;Course Fee", "2;100", "15;10")
    )
    result = _analyze_text(
        f"Date;Shop;{headings}\n2026-02-01;A;{a}\n2026-02-02;B;{b}\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["primary_amount_column"] == "Course Fee"
    assert result["spending_analysis"]["net"] == 110
    assert result["trends_analysis"]["monthly"][0]["total"] == 110
    assert result["top_1"]["Shop"] == "A"


@pytest.mark.parametrize(
    "period,feb,march,date",
    [
        ("Month", "2", "3", "Order Date"),
        ("Month", "February", "March", "Order Date"),
        ("Year", "2025", "2025", "Order Date"),
        ("Quarter", "Q1", "Q1", "Invoice Date"),
        ("Quarter", "2025-Q1", "2025-Q1", "Invoice Date"),
        ("Month", "", "", "Order Date"),
        ("Period", " ", " ", "Posted"),
        ("Fiscal Year", "2025", "2025", "Invoice Date"),
        ("Period", "2", "3", "Posted"),
        ("Year", "2025", "2025", "Datum"),
        ("Fiscal Year", "FY 2025", "FY 2025", "Transaction Date"),
        ("Month", "2", "3", "Posted"),
        ("Quarter", "1", "1", "Datum"),
        ("Year", "2025", "2025", "Timestamp"),
    ],
)
@pytest.mark.parametrize("period_first", [True, False])
def test_ledger_prefers_dates_to_period_labels_for_monthly_totals(
    period, feb, march, date, period_first
):
    headings, a, b = (
        (f"{period};{date}", f"{feb};2025-02-10", f"{march};2025-03-20")
        if period_first
        else (f"{date};{period}", f"2025-02-10;{feb}", f"2025-03-20;{march}")
    )
    result = _analyze_text(
        f"{headings};Amount\n{a};100\n{b};7\n",
        analysis_type="full",
    )
    spending = result["spending_analysis"]
    trends = result["trends_analysis"]
    assert spending["date_column"] == trends["date_column"] == date
    expected = [("2025-02", 100), ("2025-03", 7)]
    assert [(r["month"], r["net"]) for r in spending["monthly_breakdown"]] == expected
    assert [(r["period"], r["total"]) for r in trends["monthly"]] == expected


@pytest.mark.parametrize(
    "first,second",
    [
        ("Month", "Export Date"),
        ("Period", "Created Date"),
        ("Year", "Report Date"),
        ("Created Date", "Period"),
        ("Export Date", "Month"),
    ],
)
def test_ledger_preserves_date_and_period_order(first, second):
    result = _analyze_text(
        f"{first};{second};Amount\n"
        "2026-02-10;2026-04-01;100\n2026-03-20;2026-02-01;7\n",
        analysis_type="full",
        date_range="2026-02",
    )
    assert result["date_column"] == first
    assert result["spending_analysis"]["net"] == 100
    assert result["trends_analysis"]["monthly"][0]["total"] == 100
    # Both columns carry complete dates. Filtering and the breakdown
    # should agree even if the export was in another month.
    assert result["trends_analysis"]["date_column"] == first
    assert result["trends_analysis"]["monthly"][0]["period"] == "2026-02"
    assert result["spending_analysis"]["monthly_breakdown"][0]["month"] == "2026-02"


def test_ledger_blank_period_does_not_move_february_to_export_month():
    result = _analyze_text(
        "Month;Amount;Export Date\n2026-02;50;2026-04-01\n;7;2026-04-01\n",
        analysis_type="full",
        date_range="2026-02",
    )
    assert result["spending_analysis"]["net"] == 50
    assert result["spending_analysis"]["monthly_breakdown"][0]["month"] == "2026-02"
    assert result["trends_analysis"]["monthly"][0]["period"] == "2026-02"


@pytest.mark.parametrize("filter_month", [None, "2026-02"])
@pytest.mark.parametrize(
    "jan,feb",
    [
        ("2026-01", "2026-02"),
        ("2026-01-20", "2026-02-10"),
        ("January 2026", "February 2026"),
        ("01/2026", "02/2026"),
    ],
)
def test_ledger_dated_period_before_an_export_date(jan, feb, filter_month):
    result = _analyze_text(
        f"Month;Amount;Export Date\n{jan};100;2026-04-01\n{feb};50;2026-04-01\n",
        analysis_type="full",
        date_range=filter_month,
    )
    expected = [("2026-02", 50)]
    if not filter_month:
        expected.insert(0, ("2026-01", 100))
    spending = result["spending_analysis"]
    trends = result["trends_analysis"]
    assert spending["date_column"] == trends["date_column"] == "Month"
    assert [(r["month"], r["net"]) for r in spending["monthly_breakdown"]] == expected
    assert [(r["period"], r["total"]) for r in trends["monthly"]] == expected


@pytest.mark.parametrize(
    "component", ["Tax", "Tax Amount", "VAT Amount", "Discount", "Discount Amount"]
)
@pytest.mark.parametrize(
    "estimate", ["Estimated Cost", "Budget Amount", "Forecast Sales Total"]
)
@pytest.mark.parametrize("estimate_first", [True, False])
def test_ledger_estimate_before_tax_or_discount(component, estimate, estimate_first):
    headings, a, b = (
        (f"{estimate};{component}", "100;2", "10;3")
        if estimate_first
        else (f"{component};{estimate}", "2;100", "3;10")
    )
    result = _analyze_text(
        f"Date;Shop;{headings}\n2026-02-01;A;{a}\n2026-02-02;B;{b}\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["primary_amount_column"] == estimate
    assert result["spending_analysis"]["net"] == 110
    assert result["trends_analysis"]["monthly"][0]["total"] == 110
    assert result["top_1"]["Shop"] == "A"


@pytest.mark.parametrize(
    "payment",
    [
        "retailprice",
        "laborcost",
        "totalrevenue",
        "Total Payment Volume",
        "Payment per Month",
        "Payment per Period",
        "Monthly Payment",
        "monthlypayment",
        "monthlycost",
        "servicecharge",
    ],
)
def test_ledger_recognizes_joined_and_qualified_payments(payment):
    result = _analyze_text(
        f"Date;Shop;Payment ID;Guests;{payment}\n"
        "2026-02-01;A;100;2;100\n2026-02-02;B;900;15;10\n",
        analysis_type="full",
        group_by="Shop",
        date_range="2026-02",
    )
    assert result["group_by_sort_column"] == payment
    assert result["top_1"]["Shop"] == "A"
    assert result["spending_analysis"]["net"] == 110
    assert result["trends_analysis"]["monthly"][0]["total"] == 110


@pytest.mark.parametrize(
    "payment,other",
    [
        ("Cost", "Budget Amount"),
        ("Cost", "Total Budget"),
        ("Cost", "Budget Amount in EUR"),
        ("Cost", "Amount in Budget"),
        ("Cost", "Budget Total Amount"),
        ("Cost", "Forecast Order Amount"),
        ("Cost", "Planned Sales Total"),
        ("Cost", "Tax Amount After Discount"),
        ("Course Fee", "Discount Amount After Tax"),
        ("Sales Total", "Projected Revenue Amount"),
        ("Invoice Total", "Forecast Sales Total"),
        ("Course Fee", "Budget Amount"),
        ("Price", "Estimated Amount"),
        ("Price", "Quoted Amount"),
        ("Cost", "Maximum Amount"),
        ("Cost", "Total in kg"),
        ("Cost", "Amount in liters"),
        ("Cost", "Proposed Total"),
        ("Cost", "Projected Revenue Amount"),
        ("Cost", "Stock Amount"),
        ("Cost", "Amount in Stock"),
        ("Cost", "Total in Stock"),
        ("Cost", "Amount in kg"),
        ("Cost", "Total in Pounds Shipped"),
        ("Cost", "Amount Budget"),
        ("Cost", "Planned Amount"),
        ("Price", "Forecast Amount"),
        ("Course Fee", "Tax Amount"),
        ("Course Fee", "Discount Amount"),
    ],
)
@pytest.mark.parametrize("other_first", [False, True])
def test_ledger_keeps_actual_spending_ahead_of_estimates_and_components(
    payment, other, other_first
):
    headings, a, b = (
        (f"{other};{payment}", "2;100", "15;10")
        if other_first
        else (f"{payment};{other}", "100;2", "10;15")
    )
    result = _analyze_text(
        f"Date;Shop;Units;{headings}\n2026-02-01;A;10;{a}\n2026-02-02;B;1;{b}\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == payment
    assert result["top_1"]["Shop"] == "A"
    assert result["spending_analysis"]["net"] == 110
    assert result["trends_analysis"]["monthly"][0]["total"] == 110


@pytest.mark.parametrize(
    "date",
    [
        "Reference Date",
        "Status Date",
        "REF_DATE",
        "dateadded",
        "datepaid",
        "Date1",
        "Months",
        "fiscalyear",
        "statementmonth",
        "MonTH",
    ],
)
def test_ledger_date_qualifier_is_not_an_identifier(date):
    result = _analyze_text(
        f"Date ID;{date};Payment No;Payment\n"
        "19001;2026-02-01;92551;30\n19002;2026-03-01;92552;90\n",
        analysis_type="full",
        date_range="2026-02",
    )
    assert result["date_column"] == date
    assert result["row_count"] == 1
    assert result["spending_analysis"]["net"] == 30
    assert result["trends_analysis"]["monthly"][0]["total"] == 30


@pytest.mark.parametrize(
    "heading", ["Count", "Total Orders", "Number of Items", "Number"]
)
def test_ledger_count_only_table_still_has_trends(heading):
    result = _analyze_text(
        f"Date;Payment ID;{heading}\n2026-02-01;810;4\n2026-03-01;811;7\n",
        analysis_type="full",
    )
    assert "net" not in result["spending_analysis"]
    trends = result["trends_analysis"]
    assert trends["amount_column"] == heading
    assert [m["total"] for m in trends["monthly"]] == [4, 7]


@pytest.mark.parametrize("blank", ["N/A", "n/a"])
def test_split_statement_with_na_on_the_unused_side(blank):
    result = _analyze_text(
        f"Date;Debit;Credit\n2026-02-01;15;{blank}\n2026-02-02;{blank};25\n",
        analysis_type="full",
    )
    spending = result["spending_analysis"]
    assert spending["net"] == 10
    assert spending["total_transactions"] == 2
    assert result["trends_analysis"]["monthly"][0]["total"] == 10


@pytest.mark.parametrize(
    "period",
    [
        "Payment Month",
        "Payment Period",
        "Payment Year",
        "Periode",
        "Periodo",
        "Période",
        "Período",
        "yearmonth",
        "monthyear",
    ],
)
def test_payment_period_is_not_an_amount(period):
    result = _analyze_text(
        f"{period};Amount\n2026-02;30\n2026-03;50\n",
        date_range="2026-02",
        analysis_type="full",
    )
    assert result["date_column"] == period
    assert result["row_count"] == 1
    assert result["spending_analysis"]["net"] == 30


@pytest.mark.parametrize("extra", ["Sales Rep", "Revenue Source"])
def test_description_column_is_not_a_payment(extra):
    result = _analyze_text(
        f"Date;{extra};Amount\n2026-02-01;Sam;30\n", analysis_type="full"
    )
    assert result["spending_analysis"]["net"] == 30
    assert result["trends_analysis"]["monthly"][0]["total"] == 30


@pytest.mark.parametrize(
    "header", ["Amount (USD)", "Net Amount", "Amount", "Total Amount"]
)
def test_ledger_signed_amount_after_split_columns(header):
    result = _analyze_text(
        f"Date;Debit;Credit;{header}\n"
        "2026-02-01;100;0;-100\n2026-02-02;-10;0;10\n2026-02-03;-20;0;20\n",
        analysis_type="full",
    )
    assert result["spending_analysis"]["primary_amount_column"] == header
    assert result["spending_analysis"]["net"] == -70
    assert result["trends_analysis"]["monthly"][0]["total"] == -70


@pytest.mark.parametrize("other", ["Running Total", "Total Interest"])
def test_ledger_grouping_and_monthly_payments_agree(other):
    result = _analyze_text(
        f"Date;Shop;{other};Payment\n2026-02-01;A;900;1\n2026-02-02;B;100;10\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["net"] == 11
    assert result["group_by_sort_column"] == "Payment"
    assert result["top_1"]["Shop"] == "B"


@pytest.mark.parametrize("other", ["Amount Due", "Prior Amount", "Total Amount"])
@pytest.mark.parametrize("first", [True, False])
def test_ledger_split_uses_exact_amount_even_with_qualified_amounts(other, first):
    headers, values = (
        (f"{other};Debit;Credit", "900;100;0")
        if first
        else (f"Debit;Credit;{other}", "100;0;900")
    )
    result = _analyze_text(
        f"Date;{headers};Amount\n2026-02-01;{values};-100\n",
        analysis_type="full",
    )
    assert result["spending_analysis"]["primary_amount_column"] == "Amount"
    assert result["spending_analysis"]["net"] == -100
    assert result["trends_analysis"]["monthly"][0]["total"] == -100


@pytest.mark.parametrize(
    "quantity, total",
    [
        ("Qty", "Total"),
        ("Qty", "Amount"),
        ("Quantity", "Line Total"),
        ("Units", "Total incl. VAT"),
        ("Qty", "Transaction Amount"),
        ("Qty", "Grand Total"),
        ("Qty", "Total Sales"),
        ("Units", "Total Revenue"),
        ("Qty", "Total Value"),
        ("Quantity", "Sales Amount"),
        ("Qty", "Order Total"),
        ("Qty", "Amount Paid"),
        ("Qty", "Invoice Total"),
        ("Qty", "Item Total"),
        ("Qty", "Purchase Amount"),
        ("Qty", "Sale Total"),
        ("Qty", "Extended Amount"),
        ("Qty", "Final Total"),
        ("Qty", "Amount Spent"),
        ("Qty", "Amount Charged"),
        ("Qty", "Amount Received"),
        ("Qty", "Total Billed"),
        ("Qty", "Receipt Total"),
        ("Qty", "Paid Amount"),
        ("Qty", "Amount Collected"),
        ("Qty", "Total Payable"),
        ("Qty", "Cart Total"),
        ("Qty", "Billing Amount"),
        ("Qty", "Amount After Discount"),
        ("Qty", "Sales Total"),
        ("Qty", "Total Payment"),
        ("Qty", "Settlement Amount"),
        ("Qty", "Shipment Total"),
        ("Qty", "Total incl. Tax"),
        ("Qty", "Order Amount"),
        ("Qty", "Total Excluding VAT"),
        ("Qty", "Total per Order"),
        ("Qty", "Amount (USD)"),
        ("Qty", "Total Amount"),
        ("Qty", "linetotal"),
        ("Quantità", "Totale"),
        ("Qty", "Total Volume Cost"),
        ("Qty", "Total Weight Charge"),
        ("Qty", "Total Weight Charges"),
        ("Qty", "Total (Pounds)"),
        ("Quantity", "Total Pounds Sterling"),
        ("Qty", "Total in British Pounds"),
        ("Qty", "Amount in EUR"),
        ("Units", "Total in US Dollars"),
        ("Qty", "Total Shipped Cost (Pounds)"),
        ("Qty", "Total Volume Costs"),
        ("Units", "Total Distance Prices"),
        ("Quantity", "Total Package Amounts"),
    ],
)
@pytest.mark.parametrize("unit", ["Price", "Cost"])
def test_ledger_ranks_shops_by_sales_instead_of_price(quantity, total, unit):
    result = _analyze_text(
        f"Date;Shop;{quantity};{unit};{total}\n"
        "2026-02-01;A;10;10;100\n2026-02-02;B;1;50;50\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == total
    assert result["top_1"]["Shop"] == "A"
    assert result["spending_analysis"]["net"] == 150
    assert result["trends_analysis"]["monthly"][0]["total"] == 150


@pytest.mark.parametrize(
    "measure",
    [
        "Total Weight (kg)",
        "Total Weight (pounds)",
        "Total lbs",
        "Total lb",
        "Total Pounds Shipped",
        "Total Pounds (Shipped)",
        "Total Pounds of Grain",
        "Total Volume",
        "Total Distance",
        "Total Minutes",
        "Total Duration",
        "Total Length",
        "Total kg",
        "Total Packages",
    ],
)
@pytest.mark.parametrize("first", [False, True])
def test_ledger_physical_totals_do_not_replace_costs(measure, first):
    headings, a, b = (
        (f"{measure};Cost", "2;100", "15;10")
        if first
        else (f"Cost;{measure}", "100;2", "10;15")
    )
    result = _analyze_text(
        f"Date;Shop;Qty;{headings}\n2026-02-01;A;10;{a}\n2026-02-02;B;1;{b}\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == "Cost"
    assert result["top_1"]["Shop"] == "A"
    assert result["spending_analysis"]["net"] == 110
    assert result["trends_analysis"]["monthly"][0]["total"] == 110


@pytest.mark.parametrize(
    "extra", ["Total Interest", "Running Total", "Amount Due", "Total Tax"]
)
@pytest.mark.parametrize("unit", ["Price", "Cost"])
def test_ledger_keeps_price_when_total_is_a_component(extra, unit):
    result = _analyze_text(
        f"Date;Shop;Qty;{unit};{extra}\n"
        "2026-02-01;A;10;10;100\n2026-02-02;B;1;50;50\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == unit
    assert result["top_1"]["Shop"] == "B"
    assert result["spending_analysis"]["net"] == 60


@pytest.mark.parametrize(
    "balance",
    [
        "Amount Due",
        "Due Amount",
        "Amount Outstanding",
        "Unpaid Amount",
        "Open Amount",
        "Amount Open",
        "unpaidamount",
        "openamount",
        "Prior Amount",
        "Remaining Amount",
        "Previous Amount",
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_ledger_balance_does_not_replace_the_net_of_a_split_statement(balance, first):
    headers, payment, refund = (
        (f"{balance};Debit;Credit", "900;100;", "850;;50")
        if first
        else (f"Debit;Credit;{balance}", "100;;900", ";50;850")
    )
    result = _analyze_text(
        f"Date;{headers}\n2026-02-01;{payment}\n2026-02-02;{refund}\n",
        analysis_type="full",
    )
    spending = result["spending_analysis"]
    assert spending["net"] == -50
    assert spending["total_debits"] == 100
    assert spending["total_credits"] == 50
    assert result["trends_analysis"]["monthly"][0]["total"] == -50
    assert result["summary"][balance]["sum"] == 1750


@pytest.mark.parametrize("price", ["Sales Price", "Sale Price", "Item Price"])
def test_ledger_qualified_price_is_still_per_item(price):
    result = _analyze_text(
        f"Date;Shop;Qty;{price};Total\n"
        "2026-02-01;A;10;10;100\n2026-02-02;B;1;50;50\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == "Total"
    assert result["top_1"]["Shop"] == "A"
    assert result["spending_analysis"]["net"] == 150
    assert result["trends_analysis"]["monthly"][0]["total"] == 150


@pytest.mark.parametrize("first", [True, False])
def test_ledger_amount_due_still_beats_a_tax_component(first):
    headings, values = (
        ("Amount Due;Total Tax", "105;5")
        if first
        else ("Total Tax;Amount Due", "5;105")
    )
    result = _analyze_text(
        f"Date;Shop;{headings}\n2026-02-01;A;{values}\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == "Amount Due"
    assert result["spending_analysis"]["net"] == 105
    assert result["trends_analysis"]["monthly"][0]["total"] == 105


@pytest.mark.parametrize("payment", ["Transaction Value", "Betrag", "Nettobetrag"])
def test_ledger_prior_amount_yields_to_transaction_value(payment):
    result = _analyze_text(
        f"Date;Shop;Prior Amount;{payment}\n2026-02-01;A;900;30\n2026-02-02;B;700;50\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == payment
    assert result["top_1"]["Shop"] == "B"
    assert result["spending_analysis"]["net"] == 80
    assert result["trends_analysis"]["monthly"][0]["total"] == 80


@pytest.mark.parametrize("heading", ["Amount Due", "Due Amount"])
def test_ledger_keeps_invoice_order_without_separate_bank_columns(heading):
    result = _analyze_text(
        f"Date;Shop;{heading};Total\n2026-02-01;A;9;199\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == heading
    assert result["spending_analysis"]["net"] == 9
    assert result["trends_analysis"]["monthly"][0]["total"] == 9


@pytest.mark.parametrize(
    "component",
    [
        "Total Tax Due",
        "Fee Amount Due",
        "Interest Amount Due",
        "VAT Amount Due",
        "Running Total Due",
    ],
)
@pytest.mark.parametrize("invoice", ["Total", "Amount Due"])
def test_ledger_tax_due_is_not_the_invoice_total(component, invoice):
    result = _analyze_text(
        f"Date;Shop;{component};{invoice}\n2026-02-01;A;5;105\n2026-02-02;B;7;80\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["group_by_sort_column"] == invoice
    assert result["top_1"]["Shop"] == "A"
    assert result["spending_analysis"]["net"] == 185
    assert result["trends_analysis"]["monthly"][0]["total"] == 185


def test_ledger_monthly_totals_use_amount_not_id():
    result = _german_ledger(analysis_type="full")
    spending = result["spending_analysis"]
    assert spending["primary_amount_column"] == "Betrag"
    assert spending["date_column"] == "Datum"
    assert spending["net"] == 3811.90
    expected = [("2026-02", 3824.40), ("2026-03", -12.50)]
    assert [(r["month"], r["net"]) for r in spending["monthly_breakdown"]] == expected
    monthly = result["trends_analysis"]["monthly"]
    assert [(r["period"], r["total"]) for r in monthly] == expected


@pytest.mark.parametrize(
    "value,kind",
    [
        ("ABC/123", "text"),
        ("team-2026-02", "text"),
        ("192.168.100.200", "text"),
        ("2026-02", "date"),
        ("2026-Q1", "date"),
        ("Q1 2026", "date"),
        ("99.02.01", "date"),
        ("2026-02-03T10:15:30Z", "date"),
        ("13.02.2026 10:15", "date"),
        ("2/13/26", "date"),
        ("03-Feb-2026", "date"),
        ("03-February-2026", "date"),
        ("Feb-03-2026", "date"),
        ("Jan-2026", "date"),
        ("2026-Feb-03", "date"),
        ("2026-Qtr1", "date"),
        ("first quarter of 2026", "date"),
        ("Q1 FY26", "text"),
        ("part-03-2026", "text"),
        ("12.50", "numeric"),
    ],
)
def test_summary_recognizes_date_shapes(value, kind):
    result = _analyze_text(f"Item;Value\nA;{value}\nB;{value}\n")
    assert result["column_types"]["Value"] == kind


def test_a_decimal_comma_reaches_every_total():
    result = _analyze_text(
        "Date;Category;Amount;Debit;Credit\n"
        "01.02.2026;Rent;-1.234,50;1.234,50;\n"
        "03.02.2026;Power;-89,90;89,90;\n"
        "10.02.2026;Pay;2.500,00;;2.500,00\n",
        analysis_type="full",
    )
    totals = result["per_group_totals"]["Category"]
    assert [totals[k]["Amount"] for k in ("Rent", "Power", "Pay")] == [
        -1234.5,
        -89.9,
        2500,
    ]
    spending = result["spending_analysis"]
    assert spending["total_spending"] == 1324.4
    assert spending["total_debits"] == 1324.4
    assert spending["total_credits"] == 2500
    assert spending["spending_by_category"][0] == {"category": "Rent", "total": 1234.5}
    assert spending["monthly_breakdown"] == [
        {"month": "2026-02", "net": 1175.6, "spending": 1324.4, "income": 2500}
    ]
    monthly = result["trends_analysis"]["monthly"]
    assert [(m["period"], m["total"]) for m in monthly] == [("2026-02", 1175.6)]
    assert "decimal comma" in result["decimal_note"]


def test_group_by_reads_a_decimal_comma():
    result = _analyze_text(
        "Shop;Amount\nA;89,90\nB;1.234,50\nA;0,10\n", group_by="Shop"
    )
    assert [(g["Shop"], g["Amount_total"]) for g in result["group_by_results"]] == [
        ("B", 1234.5),
        ("A", 90),
    ]


def test_a_comma_list_leaves_another_columns_amounts_alone():
    result = _analyze_text("Sizes;Amount\n1,3;45,000\n2,4;30,000\n")
    assert result["summary"]["Amount"]["sum"] == 75000


def test_a_date_range_keeps_the_columns_decimal_style():
    result = _analyze_text(
        "Date;Amount\n10.02.2026;1.234\n11.03.2026;89,90\n", date_range="2026-02"
    )
    assert result["summary"]["Amount"]["sum"] == 1234


@pytest.mark.parametrize(
    "cells,said",
    [
        (["1.234", "2.500"], "'1.234' is 1.234"),
        (["1.234,50", "12.5"], "mixed decimal commas"),
        (["45,000", "12,5"], "Tell the user to check them"),
        (["89,90", "12,5"], "read with a decimal comma"),
        (["1.234,50", "12.5", "89,90"], "('1.234', '1,234') with a decimal comma"),
        (["1.234,50", "12.5", "89.90"], "('1.234', '1,234') with a decimal point"),
        (["1,234.50", "12.5"], None),
        (["45,000", "30,000"], None),
    ],
)
def test_an_unsettled_decimal_style_is_reported(cells, said):
    text = "Item;Amount\n" + "".join(f"A;{cell}\n" for cell in cells)
    note = _analyze_text(text).get("decimal_note")
    assert note is None if said is None else said in note


@pytest.mark.parametrize(
    "cell",
    [
        "192.168.100.200",
        "001.002.003.004",
        "255.255.255.255",
        "0.000.000.000",
        "--90",
        "--1.234,50",
        "-+90",
        "- -90",
        "+-90",
    ],
)
def test_address_and_repeated_signs_do_not_inflate_a_decimal_comma_total(cell):
    result = _analyze_text(f"Item;Amount\nA;12,50\nB;5,00\nC;0,50\nD;2,00\nE;{cell}\n")
    summary = result["summary"]["Amount"]
    assert summary["count"] == 4
    assert summary["sum"] == 20


def test_invalid_signs_cannot_change_the_decimal_style_of_other_cells():
    cells = ["1.234", "42", "15", "10", "--90,50"]
    assert file_tools._decimal_style(cells) == "unclear"
    assert file_tools._read_number(cells[-1]) is None


def test_large_grouped_amounts_can_resemble_addresses():
    result = _analyze_text(
        "Item;Amount\nA;123.256.257.123\nB;123.456.789.123\nC;192.168.100.200,05\n"
    )
    assert result["summary"]["Amount"]["sum"] == 438881146446.05
    assert file_tools._read_number("123.256.257.123") == 123256257123


def test_ip_addresses_are_not_amounts():
    result = _analyze_text("Host;Address\na;192.168.100.200\nb;192.168.100.201\n")
    assert result["column_types"]["Address"] == "text"


@pytest.mark.parametrize(
    "dates,months",
    [
        (["01.02.2026", "10.02.2026"], ["2026-02"]),
        (["01/02/2026", "13/02/2026"], ["2026-02"]),
        (["01/02/2026", "01/13/2026"], ["2026-01"]),
        (["01.02.2026", "01.13.2026"], ["2026-01"]),
        (["01/02/2026", "01/03/2026"], ["2026-01"]),
        (["2026-02-01", "13.02.2026"], ["2026-02"]),
        (["99-02-01", "99-02-03"], ["1999-02"]),
        (["99.02.01", "99.02.03"], ["1999-02"]),
        (["99-02-01", "02-03-99"], ["1999-02"]),
        (["2026-02-01 10:00", "13.02.2026 10:00"], ["2026-02"]),
    ],
)
def test_numeric_dates_follow_their_columns_order(dates, months):
    text = "Date;Amount\n" + "".join(f"{d};5\n" for d in dates)
    monthly = _analyze_text(text, analysis_type="trends")["trends_analysis"]["monthly"]
    assert [m["period"] for m in monthly] == months


@pytest.mark.parametrize(
    "first,second,invalid,month",
    [
        ("01.02.2026", "13.02.2026", "02.30.2026", "2026-02"),
        ("01/02/2026", "01/03/2026", "31/04/2026", "2026-01"),
        ("01/02/2026", "01/03/2026", "29/02/2026", "2026-01"),
        ("01/02/2026", "01/03/2026", "00.01.2026", "2026-01"),
        ("01/02/2026", "01/03/2026", "31/04/2026 08:00", "2026-01"),
        ("01/02/2024", "29/02/2024", "02/30/2024", "2024-02"),
    ],
)
def test_bad_date_does_not_move_valid_rows(first, second, invalid, month):
    text = f"Date;Amount\n{first};1\n{invalid};4\n{second};2\n"
    result = _analyze_text(text, date_range=month)
    assert result["summary"]["Amount"]["sum"] == 3
    assert result["date_rows_unreadable"] == 1


@pytest.mark.parametrize("month", ["2026-01", "2026-02"])
def test_filter_explains_ambiguous_dates_even_without_matches(month):
    text = "Date;Amount\n01/02/2026;1\n01/03/2026;2\n31/04/2026;4\n"
    result = _analyze_text(text, date_range=month)
    assert result["numeric_date_order"] == {"Date": "month-first"}
    assert result["row_count"] == (2 if month == "2026-01" else 0)


@pytest.mark.parametrize("analysis", ["spending", "trends", "full"])
def test_skipped_amounts_reported_outside_summary(analysis):
    text = (
        "Date;Amount\n01.02.2026;45,000\n02.02.2026;12,5\n03.02.2026;1,2,3\n"
        "04.02.2026;10\n05.02.2026;\n13.02.2026;0\n"
    )
    result = _analyze_text(text, analysis_type=analysis)
    if analysis != "trends":
        spending = result["spending_analysis"]
        assert spending["net"] == 45022.5
        assert spending["cells_without_number"] == 1
    if analysis != "spending":
        trends = result["trends_analysis"]
        assert trends["monthly"][0]["total"] == 45022.5
        assert trends["cells_without_number"] == 1
    assert result["numeric_date_order"] == {"Date": "day-first"}


def test_iso_dates_and_valid_amounts_need_no_warning():
    result = _analyze_text(
        "Date;Amount\n2026-01-02;12\n2026-02-03;0\n", analysis_type="full"
    )
    assert "numeric_date_order" not in result
    for name in ("spending_analysis", "trends_analysis"):
        assert "cells_without_number" not in result[name]


def test_invalid_date_alone_cannot_establish_numeric_order():
    result = _analyze_text(
        "Date;Amount\n2026-01-02;12\n31/04/2026;7\n", date_range="2026-01"
    )
    assert result["date_rows_unreadable"] == 1
    assert "numeric_date_order" not in result


@pytest.mark.parametrize(
    "text",
    [
        "Debit;Credit\n10;5\n20;1,2,3\n",
        "Credit;Debit\n5;10\n1,2,3;20\n",
    ],
)
def test_spending_counts_invalid_cells_once_for_each_totaled_column(text):
    spending = _analyze_text(text, analysis_type="spending")["spending_analysis"]
    assert spending["total_debits"] == 30
    assert spending["total_credits"] == 5
    assert spending["cells_without_number"] == 1
    assert spending["cells_without_number_by_column"] == {"Credit": 1}


@pytest.mark.parametrize(
    "invalid", ["1,2,3", "(1,2,3)", "1,2,3.40", "1,,234", "1,234,"]
)
def test_bad_grouping_is_counted_as_unreadable(invalid):
    text = f"Item;Amount\nA;45,000\nB;12,5\nC;{invalid}\nD;10\n"
    summary = _analyze_text(text)["summary"]["Amount"]
    assert summary["sum"] == 45022.5
    assert summary["count"] == 3
    assert summary["cells_without_number"] == 1


@pytest.mark.parametrize(
    "first,invalid,total",
    [
        ("1.234", "1\n234,50", 31.23),  # The split cell cannot set the decimal style.
        ("12,50", "1\r234", 42.5),  # Even when a decimal comma is established.
        ("12,50", "1\u2028234", 42.5),  # Unicode line separator.
    ],
)
def test_line_breaks_never_group_thousands(first, invalid, total):
    text = f'Item;Amount\nA;{first}\nB;"{invalid}"\nC;20\nD;10\n'
    summary = _analyze_text(text)["summary"]["Amount"]
    assert summary["sum"] == total
    assert summary["cells_without_number"] == 1


@pytest.mark.parametrize(
    "amount,total", [("12,34,567", 1235891.4), ("1,23,456.70", 124781.1)]
)
def test_indian_grouping_alongside_decimal_commas(amount, total):
    text = f"Item;Amount\nA;1.234,50\nB;89,90\nC;{amount}\n"
    result = _analyze_text(text)
    assert result["summary"]["Amount"]["sum"] == total
    assert "mixed decimal commas" in result["decimal_note"]


def test_workbook_numbers_keep_their_value_in_a_decimal_comma_column():
    cells = [1.234, "1.234,50", 1000]
    assert file_tools._decimal_style(cells) == "comma"
    assert [file_tools._read_number(c, True) for c in cells] == [1.234, 1234.5, 1000]


@pytest.mark.parametrize("payment", ["Cost", "Price", "Course Fee"])
@pytest.mark.parametrize(
    "side",
    [
        "Refund Amount",
        "Total Refunds",
        "Refund Amount incl. Tax",
        "Tip Amount",
        "Shipping Amount",
        "Shipping Cost",
        "Delivery Total",
        "YTD Total",
        "YTD Amount",
    ],
)
@pytest.mark.parametrize("side_first", [False, True])
def test_ledger_side_amount_does_not_replace_the_cost(payment, side, side_first):
    headings, a, b = (
        (f"{side};{payment}", "2;100", "15;10")
        if side_first
        else (f"{payment};{side}", "100;2", "10;15")
    )
    result = _analyze_text(
        f"Date;Shop;Qty;{headings}\n2026-02-01;A;1;{a}\n2026-02-02;B;1;{b}\n",
        analysis_type="full",
        group_by="Shop",
    )
    assert result["spending_analysis"]["primary_amount_column"] == payment
    assert result["spending_analysis"]["net"] == 110
    assert result["trends_analysis"]["monthly"][0]["total"] == 110
    assert result["group_by_sort_column"] == payment


@pytest.mark.parametrize(
    "total",
    [
        "Total incl. Shipping",
        "Total incl. Tax and Shipping",
        "Total (Shipping Included)",
        "Amount After Refunds",
        "Amount with Tip",
        "Total Less Refunds",
    ],
)
def test_ledger_total_that_covers_side_amounts_still_wins(total):
    result = _analyze_text(
        f"Date;Qty;Price;{total}\n2026-02-01;10;10;100\n2026-02-02;1;50;50\n",
        analysis_type="full",
    )
    assert result["spending_analysis"]["primary_amount_column"] == total
    assert result["spending_analysis"]["net"] == 150


def test_ledger_refund_total_is_used_when_it_is_the_only_amount():
    result = _analyze_text(
        "Date;Qty;Refund Amount\n2026-02-01;1;20\n2026-02-02;2;5\n",
        analysis_type="full",
    )
    assert result["spending_analysis"]["net"] == 25


@pytest.mark.parametrize(
    "debit,credit",
    [
        ("Debito", "Credito"),
        ("Débito", "Crédito"),
        ("DEBITOS", "CREDITOS"),
        ("totaldebit", "totalcredit"),
        ("totaldebits", "totalcredits"),
        ("withdrawalamount", "depositamount"),
    ],
)
@pytest.mark.parametrize("extra", ["", ";Refund Amount"])
def test_ledger_pairs_joined_and_spanish_debit_and_credit(debit, credit, extra):
    cell = ";3" if extra else ""
    result = _analyze_text(
        f"Date;{debit};{credit}{extra}\n2026-02-01;100;{cell}\n2026-02-02;;30{cell}\n",
        analysis_type="full",
    )
    spending = result["spending_analysis"]
    assert (spending["debit_column"], spending["credit_column"]) == (debit, credit)
    assert (spending["total_debits"], spending["total_credits"]) == (100, 30)
    assert spending["net"] == -70
    assert result["trends_analysis"]["monthly"][0]["total"] == -70


def test_ledger_credit_card_heading_is_not_a_payment():
    result = _analyze_text(
        "Date;Tarjeta de credito;Amount\n2026-02-01;4421;30\n", analysis_type="full"
    )
    assert result["spending_analysis"]["primary_amount_column"] == "Amount"


@pytest.mark.parametrize("period", ["Month", "Period"])
@pytest.mark.parametrize("posted_first", [True, False])
def test_ledger_posted_date_and_period_keep_file_order(period, posted_first):
    headings, a, b = (
        (f"Posted;{period}", "2026-02-10;2026-04", "2026-03-20;2026-02")
        if posted_first
        else (f"{period};Posted", "2026-02;2026-03-10", "2026-04;2026-02-20")
    )
    result = _analyze_text(
        f"{headings};Amount\n{a};100\n{b};7\n",
        analysis_type="full",
        date_range="2026-02",
    )
    assert result["date_column"] == ("Posted" if posted_first else period)
    assert result["spending_analysis"]["net"] == 100
    assert result["trends_analysis"]["monthly"][0]["period"] == "2026-02"


@pytest.mark.parametrize("flags", [("yes", "no"), ("1", "0"), ("", "")])
def test_ledger_posted_flag_does_not_replace_the_period(flags):
    result = _analyze_text(
        f"Posted;Month;Amount\n{flags[0]};2026-02;100\n{flags[1]};2026-03;7\n",
        date_range="2026-02",
    )
    assert result["date_column"] == "Month"
    assert result["row_count"] == 1


@pytest.mark.parametrize("month", [None, "2026-02", "2024-01"])
@pytest.mark.parametrize(
    "dates,said",
    [
        (["13/02/2026", "02/14/2026", "03/04/2026"], "Mixed date orders"),
        (["02/14/2026", "13/02/2026"], "Mixed date orders"),
        (["26-01-15", "26-02-20"], "two-digit year"),
    ],
)
def test_ambiguous_numeric_dates_carry_a_note(dates, said, month):
    text = "Date;Amount\n" + "".join(f"{d};5\n" for d in dates)
    result = _analyze_text(text, analysis_type="full", date_range=month)
    assert said in result["date_order_note"]["Date"]


@pytest.mark.parametrize(
    "dates",
    [
        ["13/02/2026", "03/04/2026"],
        ["02/13/26", "03/04/26"],
        ["15-01-26", "03-02-26"],
        ["02/13/2026", "31/04/2026"],
        ["2026-02-01", "2026-02-13"],
    ],
)
def test_settled_numeric_dates_carry_no_note(dates):
    text = "Date;Amount\n" + "".join(f"{d};5\n" for d in dates)
    assert "date_order_note" not in _analyze_text(text, analysis_type="full")
