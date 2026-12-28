# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Excel (.xlsx) extraction and the errors a user sees when a workbook can't be read.

The fixtures in ``tests/fixtures/xlsx/`` were saved by LibreOffice Calc, so
formulas carry cached values the way an Excel-saved file does:

- ``simple_labs.xlsx`` — one sheet, a header row and two readings
- ``lab_results.xlsx`` — a merged title row above the header, formulas,
  a merged note on a second sheet and an empty third sheet
- ``legacy_lab_results.xls`` — the same workbook in the old .xls format
"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

openpyxl = pytest.importorskip("openpyxl")

from gaia.rag import sdk  # noqa: E402
from gaia.rag.sdk import RAGSDK, RAGConfig, SpreadsheetReadError  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "xlsx"


@pytest.fixture
def rag(tmp_path: Path) -> RAGSDK:
    with patch("gaia.rag.sdk.AgentSDK"):
        return RAGSDK(
            RAGConfig(
                cache_dir=str(tmp_path / "cache"),
                allowed_paths=[str(tmp_path), str(FIXTURES)],
                show_stats=False,
                use_local_llm=False,
            )
        )


def _fake_encode(texts, show_progress=False, wait_callback=None):
    return np.ones((len(texts), 8), dtype="float32")


def _multiline_workbook(path):
    wb = openpyxl.Workbook()
    sheet = wb.active
    sheet.title = "Invoices"
    sheet.append(["Quarterly\rreport"])
    sheet.merge_cells("A1:C1")
    sheet.append(["Region", "Payment\r\nnotes", "Total"])
    sheet.append(["North", "Late\nPaid", 40])
    sheet.append(["South", "\n", 0])
    sheet.append(["East", "A  B\tC\r\nD", 8])
    wb.create_sheet("Raw").append(["No\nheader", 42])
    wb.save(path)


class TestExtraction:
    def test_cell_line_breaks_stay_inside_their_row(self, rag, tmp_path):
        path = tmp_path / "invoices.xlsx"
        _multiline_workbook(path)

        assert rag._extract_text_from_xlsx(str(path)).splitlines() == [
            "Sheet: Invoices",
            "Quarterly report",
            "Columns: Region, Payment notes, Total",
            "Region: North | Payment notes: Late Paid | Total: 40",
            "Region: South | Total: 0",
            "Region: East | Payment notes: A  B\tC D | Total: 8",
            "Sheet: Raw",
            "No header | 42",
        ]

    def test_simple_sheet_pairs_each_value_with_its_column(self, rag):
        text = rag._extract_text_from_xlsx(str(FIXTURES / "simple_labs.xlsx"))

        assert "Columns: Date, Test, Value, Unit" in text
        assert "Test: LDL | Value: 131 | Unit: mg/dL" in text

    def test_a_merged_title_row_is_not_taken_for_the_header(self, rag):
        text = rag._extract_text_from_xlsx(str(FIXTURES / "lab_results.xlsx"))

        assert "Lipid panel 2026\nColumns: Date, LDL, HDL, Ratio" in text
        assert "LDL: 131 | HDL: 48" in text
        assert "Lipid panel 2026: " not in text
        assert " | : " not in text

    def test_formulas_read_as_their_cached_values(self, rag):
        text = rag._extract_text_from_xlsx(str(FIXTURES / "lab_results.xlsx"))

        assert "Ratio: 2.729" in text
        assert "Date: Average LDL | LDL: 117.666" in text
        assert "=B3/C3" not in text

    def test_a_formula_with_no_saved_result_reads_as_the_formula(self, rag, tmp_path):
        wb = openpyxl.Workbook()
        wb.active.append(["Month", "Rent", "Food", "Total"])
        wb.active.append(["Jan", 900, 302, "=B2+C2"])
        wb.active.append(["Sum", "=SUM(B2:B2)", None, "=SUM(D2:D2)"])
        raw = wb.create_sheet("Raw")
        raw.append([1, "=A1*2"])
        raw.append([3, 4])
        path = tmp_path / "budget.xlsx"
        wb.save(path)

        assert rag._extract_text_from_xlsx(str(path)).splitlines() == [
            "Sheet: Sheet",
            "Columns: Month, Rent, Food, Total",
            "Month: Jan | Rent: 900 | Food: 302 | Total: =B2+C2 (not calculated)",
            "Month: Sum | Rent: =SUM(B2:B2) (not calculated)"
            " | Total: =SUM(D2:D2) (not calculated)",
            "Sheet: Raw",
            "1 | =A1*2 (not calculated)",
            "3 | 4",
        ]

    def test_every_sheet_is_read(self, rag):
        text = rag._extract_text_from_xlsx(str(FIXTURES / "lab_results.xlsx"))

        assert "Sheet: Cholesterol" in text
        assert "Sheet: Notes" in text
        assert "Doctor note | Target LDL under 100" in text

    def test_a_blank_header_cell_gets_a_column_number(self, rag, tmp_path):
        wb = openpyxl.Workbook()
        wb.active.append(["Test", None, "Unit"])
        wb.active.append(["LDL", 131, "mg/dL"])
        path = tmp_path / "gap.xlsx"
        wb.save(path)

        text = rag._extract_text_from_xlsx(str(path))

        assert "Test: LDL | Col2: 131 | Unit: mg/dL" in text

    def test_a_single_column_list_keeps_its_header(self, rag, tmp_path):
        wb = openpyxl.Workbook()
        for value in ["Medication", "Atorvastatin", "Ezetimibe"]:
            wb.active.append([value])
        path = tmp_path / "list.xlsx"
        wb.save(path)

        text = rag._extract_text_from_xlsx(str(path))

        assert "Columns: Medication" in text
        assert "Medication: Ezetimibe" in text

    def test_an_unmerged_title_above_labels_and_numbers_is_a_title(self, rag, tmp_path):
        wb = openpyxl.Workbook()
        for row in [["Lipid panel"], ["Date", "LDL"], ["2026-01-05", 131]]:
            wb.active.append(row)
        path = tmp_path / "titled.xlsx"
        wb.save(path)

        text = rag._extract_text_from_xlsx(str(path))

        assert "Lipid panel\nColumns: Date, LDL" in text
        assert "Date: 2026-01-05 | LDL: 131" in text

    def test_a_one_cell_header_above_text_rows_stays_the_header(self, rag, tmp_path):
        wb = openpyxl.Workbook()
        for row in [
            ["Medications"],
            ["Atorvastatin", "daily"],
            ["Ezetimibe", "weekly"],
        ]:
            wb.active.append(row)
        path = tmp_path / "meds.xlsx"
        wb.save(path)

        text = rag._extract_text_from_xlsx(str(path))

        assert "Medications: Atorvastatin" in text
        assert "Medications: Ezetimibe | Col2: weekly" in text
        assert "Columns: Atorvastatin" not in text

    def test_a_one_cell_header_above_numeric_rows_stays_the_header(self, rag, tmp_path):
        wb = openpyxl.Workbook()
        for row in [
            ["Patient", None, None],
            ["Ann", 131, "mg/dL"],
            ["Bob", 120, "mg/dL"],
        ]:
            wb.active.append(row)
        path = tmp_path / "patients.xlsx"
        wb.save(path)

        text = rag._extract_text_from_xlsx(str(path))

        assert "Patient: Ann | Col2: 131 | Col3: mg/dL" in text
        assert "Patient: Bob | Col2: 120" in text
        assert "Columns: Ann" not in text


class TestUnreadableWorkbooks:
    def test_a_file_that_is_not_a_workbook_is_corrupted(self, rag, tmp_path):
        path = tmp_path / "labs.xlsx"
        path.write_bytes(b"this is not a zip archive")

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "corrupted"
        assert "labs.xlsx" in str(exc_info.value)
        assert "save it again as .xlsx" in str(exc_info.value)

    def test_a_zip_that_is_not_a_workbook_is_corrupted(self, rag, tmp_path):
        path = tmp_path / "labs.xlsx"
        shutil.make_archive(str(tmp_path / "labs"), "zip", str(FIXTURES))
        (tmp_path / "labs.zip").rename(path)

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "corrupted"

    def test_a_legacy_xls_renamed_to_xlsx_says_to_resave_it(self, rag, tmp_path):
        path = tmp_path / "labs.xlsx"
        shutil.copy(FIXTURES / "legacy_lab_results.xls", path)

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "unsupported_workbook"
        assert "save a copy as .xlsx" in str(exc_info.value)

    @pytest.mark.parametrize(
        "content",
        [
            (FIXTURES / "simple_labs.xlsx").read_bytes(),
            b"<html><body><table><tr><td>LDL</td></tr></table></body></html>",
        ],
        ids=["xlsx-named-xls", "html-export"],
    )
    def test_any_xls_file_says_to_resave_it(self, rag, tmp_path, content):
        path = tmp_path / "labs.xls"
        path.write_bytes(content)

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "unsupported_workbook"
        assert "openpyxl" not in str(exc_info.value)

    def test_the_library_error_stays_out_of_the_message(self, rag, tmp_path):
        path = tmp_path / "labs.xlsx"
        path.write_bytes(b"this is not a zip archive")

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert "zip" not in str(exc_info.value).lower()

    def test_a_workbook_with_no_values_is_empty(self, rag, tmp_path):
        wb = openpyxl.Workbook()
        wb.create_sheet("Second")
        path = tmp_path / "blank.xlsx"
        wb.save(path)

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "empty_file"
        assert "blank.xlsx has no cell values" in str(exc_info.value)

    def test_a_missing_openpyxl_names_the_install(self, rag, monkeypatch):
        import builtins

        real_import = builtins.__import__

        def _no_openpyxl(name, *args, **kwargs):
            if name == "openpyxl":
                raise ImportError("No module named 'openpyxl'")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _no_openpyxl)

        with pytest.raises(ImportError) as exc_info:
            rag._extract_text_from_xlsx(str(FIXTURES / "simple_labs.xlsx"))

        assert "openpyxl is required" in str(exc_info.value)
        assert "openpyxl" in str(exc_info.value).split("required", 1)[1]


class TestIndexDocument:
    def test_a_real_workbook_indexes(self, rag):
        with (
            patch.object(rag, "_load_embedder", return_value=None),
            patch.object(rag, "_encode_texts", side_effect=_fake_encode),
        ):
            stats = rag.index_document(str(FIXTURES / "lab_results.xlsx"))

        assert stats["success"] is True, stats.get("error")
        assert stats["num_chunks"] > 0

    @pytest.mark.parametrize(
        "content, kind",
        [
            (b"this is not a zip archive", "corrupted"),
            (
                (FIXTURES / "legacy_lab_results.xls").read_bytes(),
                "unsupported_workbook",
            ),
        ],
    )
    def test_an_unreadable_workbook_reports_its_kind(
        self, rag, tmp_path, content, kind
    ):
        path = tmp_path / "labs.xlsx"
        path.write_bytes(content)

        stats = rag.index_document(str(path))

        assert stats["success"] is False
        assert stats["xlsx_status"] == kind
        assert "labs.xlsx" in stats["error"]


def _bomb(tmp_path: Path, unpacked: int) -> Path:
    """A real workbook whose sheet XML is padded to *unpacked* bytes of zeros.

    Deflate packs the padding a thousand to one, as a zip bomb does.
    """
    wb = openpyxl.Workbook()
    wb.active.append(["Test", "Value"])
    seed = tmp_path / "seed.xlsx"
    wb.save(seed)
    path = tmp_path / "bomb.xlsx"
    with (
        zipfile.ZipFile(seed) as src,
        zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename))
        dst.writestr("xl/media/padding.bin", b"\0" * unpacked)
    return path


class TestHostileWorkbooks:
    """A workbook that would unpack past the caps fails before openpyxl loads it."""

    def test_a_zip_bomb_is_refused_before_it_is_unpacked(
        self, rag, tmp_path, monkeypatch
    ):
        monkeypatch.setattr(sdk, "XLSX_MAX_UNCOMPRESSED_BYTES", 1024 * 1024)
        path = _bomb(tmp_path, 4 * 1024 * 1024)
        assert path.stat().st_size < 64 * 1024

        with (
            patch.object(
                openpyxl, "load_workbook", side_effect=AssertionError("unpacked")
            ),
            pytest.raises(SpreadsheetReadError) as exc_info,
        ):
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "workbook_too_large"
        message = str(exc_info.value)
        assert "bomb.xlsx" in message
        assert "MB unpacked" in message
        assert "Split it into smaller workbooks" in message

    def test_too_many_rows_are_refused(self, rag, tmp_path, monkeypatch):
        monkeypatch.setattr(sdk, "XLSX_MAX_ROWS", 50)
        wb = openpyxl.Workbook()
        for i in range(51):
            wb.active.append([f"row {i}"])
        path = tmp_path / "rows.xlsx"
        wb.save(path)

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "workbook_too_large"
        assert "over 50 rows" in str(exc_info.value)

    def test_too_many_cells_are_refused(self, rag, tmp_path, monkeypatch):
        monkeypatch.setattr(sdk, "XLSX_MAX_CELLS", 100)
        wb = openpyxl.Workbook()
        for i in range(11):
            wb.active.append([f"r{i}c{j}" for j in range(10)])
        path = tmp_path / "cells.xlsx"
        wb.save(path)

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "workbook_too_large"
        assert "over 100 cells" in str(exc_info.value)

    def test_two_far_apart_cells_are_refused(self, rag, tmp_path, monkeypatch):
        # Two stored cells, but reading walks every cell of the grid between them.
        monkeypatch.setattr(sdk, "XLSX_MAX_CELLS", 10_000)
        wb = openpyxl.Workbook()
        wb.active["A1"] = "start"
        wb.active["Z5000"] = "end"
        path = tmp_path / "sparse.xlsx"
        wb.save(path)

        with pytest.raises(SpreadsheetReadError) as exc_info:
            rag._extract_text_from_xlsx(str(path))

        assert exc_info.value.status == "workbook_too_large"
        assert "5,000 rows by 26 columns" in str(exc_info.value)

    def test_a_workbook_at_the_caps_still_reads(self, rag, tmp_path, monkeypatch):
        monkeypatch.setattr(sdk, "XLSX_MAX_ROWS", 3)
        monkeypatch.setattr(sdk, "XLSX_MAX_CELLS", 6)
        wb = openpyxl.Workbook()
        for row in (["Test", "Value"], ["LDL", 131], ["HDL", 48]):
            wb.active.append(row)
        path = tmp_path / "fits.xlsx"
        wb.save(path)

        assert "Test: HDL | Value: 48" in rag._extract_text_from_xlsx(str(path))

    def test_indexing_reports_its_kind(self, rag, tmp_path, monkeypatch):
        monkeypatch.setattr(sdk, "XLSX_MAX_UNCOMPRESSED_BYTES", 1024 * 1024)
        stats = rag.index_document(str(_bomb(tmp_path, 4 * 1024 * 1024)))

        assert stats["success"] is False
        assert stats["xlsx_status"] == "workbook_too_large"
