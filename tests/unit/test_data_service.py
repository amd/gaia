# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private analysis service receives the authorized snapshot, never a file handle."""

import base64

import pytest

from gaia.data_service import analyze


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
