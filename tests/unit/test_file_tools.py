# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Unit tests for FileSearchToolsMixin from src/gaia/agents/tools/file_tools.py.

Tests cover:
- _format_file_list: path formatting into numbered dicts
- fnmatch glob pattern matching: the matching logic used by search_file
- _human_readable_size: byte-to-human-readable conversion
- _relative_time: datetime-to-relative-string conversion
- _read_tabular_file: CSV/TSV parsing into structured data
- Deduplication: merging search results by resolved path
"""

import csv
import fnmatch
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.file_tools import (
    FileSearchToolsMixin,
    _read_delimited_rows,
    _relative_time,
)
from gaia.utils.sizes import format_size
from gaia.utils.text_decoding import decode_text

# ---------------------------------------------------------------------------
# Fixture: minimal mixin instance with helpers extracted
# ---------------------------------------------------------------------------


class _StubMixin(FileSearchToolsMixin):
    """Minimal class inheriting FileSearchToolsMixin for testing."""

    pass


@pytest.fixture
def mixin():
    """Return a bare FileSearchToolsMixin instance for method-level tests."""
    return _StubMixin()


@pytest.fixture
def helpers():
    """The file-tool helpers under test, as one namespace: both are the real code.

    ``_relative_time`` is the module-level function, and sizes go through
    ``format_size`` with the two GB decimals file_tools asks for.
    """

    captured = {}

    def _human_readable_size(size_bytes: int) -> str:
        return format_size(size_bytes, gb_decimals=2)

    captured["human_readable_size"] = _human_readable_size
    captured["relative_time"] = _relative_time
    return types.SimpleNamespace(**captured)


# ===========================================================================
# 1. _format_file_list
# ===========================================================================


class TestFormatFileList:
    """Tests for FileSearchToolsMixin._format_file_list."""

    def test_empty_list(self, mixin):
        result = mixin._format_file_list([])
        assert result == []

    def test_single_file(self, mixin):
        result = mixin._format_file_list(["/home/user/report.pdf"])
        assert len(result) == 1
        entry = result[0]
        assert entry["number"] == 1
        assert entry["name"] == "report.pdf"
        assert entry["path"] == "/home/user/report.pdf"
        # Path("/home/user/report.pdf").parent == PosixPath("/home/user")
        assert "user" in entry["directory"] or "home" in entry["directory"]

    def test_multiple_files(self, mixin):
        paths = [
            "/docs/a.txt",
            "/docs/b.txt",
            "/other/c.pdf",
        ]
        result = mixin._format_file_list(paths)
        assert len(result) == 3
        # Numbering is 1-based and sequential
        assert [e["number"] for e in result] == [1, 2, 3]
        assert result[0]["name"] == "a.txt"
        assert result[2]["name"] == "c.pdf"

    def test_preserves_original_path_string(self, mixin):
        """The 'path' field should keep the string exactly as passed in."""
        raw = "C:\\Users\\test\\file.docx"
        result = mixin._format_file_list([raw])
        assert result[0]["path"] == raw

    def test_windows_path_separators(self, mixin):
        result = mixin._format_file_list(["C:\\Users\\admin\\data.csv"])
        assert result[0]["name"] == "data.csv"
        assert result[0]["number"] == 1

    def test_path_object_input(self, mixin):
        """_format_file_list accepts Path objects as well as strings."""
        p = Path("/tmp/test.md")
        result = mixin._format_file_list([p])
        assert result[0]["name"] == "test.md"
        assert result[0]["path"] == str(p)

    def test_directory_field(self, mixin):
        result = mixin._format_file_list(["/a/b/c/file.txt"])
        # Parent of /a/b/c/file.txt is /a/b/c
        parent = result[0]["directory"]
        assert parent.endswith("c") or "c" in parent


# ===========================================================================
# 2. fnmatch glob pattern matching
# ===========================================================================


class TestFnmatchGlobMatching:
    """
    The search_file tool uses:
        fnmatch.fnmatch(name.lower(), pattern.lower())
    for glob-style patterns (those containing * or ?).

    These tests exercise the exact same matching logic.
    """

    @staticmethod
    def _matches(filename: str, pattern: str) -> bool:
        """Replicate the matching logic from search_file."""
        return fnmatch.fnmatch(filename.lower(), pattern.lower())

    def test_star_pdf(self):
        assert self._matches("report.pdf", "*.pdf")
        assert self._matches("REPORT.PDF", "*.pdf")
        assert not self._matches("report.docx", "*.pdf")

    def test_star_txt(self):
        assert self._matches("notes.txt", "*.txt")
        assert self._matches("NOTES.TXT", "*.txt")
        assert not self._matches("notes.md", "*.txt")

    def test_prefix_glob(self):
        """Patterns like report*.docx should match report_2024.docx."""
        assert self._matches("report_2024.docx", "report*.docx")
        assert self._matches("Report_Final.docx", "report*.docx")
        assert not self._matches("annual_report.docx", "report*.docx")

    def test_question_mark_wildcard(self):
        """? matches exactly one character."""
        assert self._matches("file1.txt", "file?.txt")
        assert self._matches("fileA.txt", "file?.txt")
        assert not self._matches("file12.txt", "file?.txt")

    def test_exact_match(self):
        """An exact filename (no wildcards) still works with fnmatch."""
        assert self._matches("readme.md", "readme.md")
        assert self._matches("README.MD", "readme.md")
        assert not self._matches("readme.txt", "readme.md")

    def test_star_star_extension(self):
        """*.* matches anything with an extension."""
        assert self._matches("data.csv", "*.*")
        assert not self._matches("Makefile", "*.*")

    def test_case_insensitivity(self):
        """Both filename and pattern are lowered before matching."""
        assert self._matches("MyReport.PDF", "*.pdf")
        assert self._matches("myreport.pdf", "*.PDF")
        assert self._matches("MyReport.PDF", "my*.pdf")

    def test_no_extension(self):
        assert not self._matches("Makefile", "*.py")
        assert self._matches("Makefile", "Make*")

    def test_pattern_with_brackets(self):
        """fnmatch supports [seq] character ranges."""
        assert self._matches("file1.txt", "file[0-9].txt")
        assert not self._matches("fileA.txt", "file[0-9].txt")

    def test_is_glob_detection(self):
        """The source uses '*' in pattern or '?' in pattern to detect globs."""
        assert "*" in "*.pdf"
        assert "?" in "file?.txt"
        assert "*" not in "report" and "?" not in "report"


# ===========================================================================
# 3. _human_readable_size
# ===========================================================================


class TestHumanReadableSize:
    """Tests for the _human_readable_size helper."""

    def test_zero_bytes(self, helpers):
        assert helpers.human_readable_size(0) == "0 B"

    def test_small_bytes(self, helpers):
        assert helpers.human_readable_size(1) == "1 B"
        assert helpers.human_readable_size(512) == "512 B"
        assert helpers.human_readable_size(1023) == "1023 B"

    def test_exact_one_kb(self, helpers):
        result = helpers.human_readable_size(1024)
        assert result == "1.0 KB"

    def test_kilobytes(self, helpers):
        # 1536 bytes = 1.5 KB
        assert helpers.human_readable_size(1536) == "1.5 KB"
        # Just under 1 MB rounds up into MB rather than reading 1024.0 KB
        assert helpers.human_readable_size(1024 * 1024 - 1) == "1.0 MB"
        assert helpers.human_readable_size(1048524) == "1023.9 KB"

    def test_megabytes(self, helpers):
        assert helpers.human_readable_size(1024 * 1024) == "1.0 MB"
        assert helpers.human_readable_size(5 * 1024 * 1024) == "5.0 MB"

    def test_gigabytes(self, helpers):
        assert helpers.human_readable_size(1024 * 1024 * 1024) == "1.00 GB"
        result = helpers.human_readable_size(2 * 1024 * 1024 * 1024)
        assert result == "2.00 GB"

    def test_large_gigabytes(self, helpers):
        # 10.5 GB
        size = int(10.5 * 1024 * 1024 * 1024)
        result = helpers.human_readable_size(size)
        assert "GB" in result
        assert result.startswith("10.5")

    def test_boundary_kb_to_mb(self, helpers):
        """At exactly 1 MB boundary, should show MB."""
        assert helpers.human_readable_size(1024 * 1024) == "1.0 MB"

    def test_boundary_mb_to_gb(self, helpers):
        """At exactly 1 GB boundary, should show GB."""
        assert helpers.human_readable_size(1024 * 1024 * 1024) == "1.00 GB"


# ===========================================================================
# 4. _relative_time
# ===========================================================================


class TestRelativeTime:
    """Tests for the _relative_time helper."""

    def test_just_now(self, helpers):
        result = helpers.relative_time(datetime.now())
        assert result == "just now"

    def test_seconds_ago(self, helpers):
        """Under 60 seconds is 'just now'."""
        result = helpers.relative_time(datetime.now() - timedelta(seconds=30))
        assert result == "just now"

    def test_one_minute_ago(self, helpers):
        result = helpers.relative_time(datetime.now() - timedelta(minutes=1))
        assert result == "1 minute ago"

    def test_multiple_minutes_ago(self, helpers):
        result = helpers.relative_time(datetime.now() - timedelta(minutes=5))
        assert result == "5 minutes ago"

    def test_one_hour_ago(self, helpers):
        result = helpers.relative_time(datetime.now() - timedelta(hours=1))
        assert result == "1 hour ago"

    def test_multiple_hours_ago(self, helpers):
        result = helpers.relative_time(datetime.now() - timedelta(hours=3))
        assert result == "3 hours ago"

    def test_yesterday(self, helpers):
        """Between 24 and 48 hours is 'yesterday'."""
        result = helpers.relative_time(datetime.now() - timedelta(hours=25))
        assert result == "yesterday"

    def test_days_ago(self, helpers):
        """Between 2 and 7 days shows 'N days ago'."""
        result = helpers.relative_time(datetime.now() - timedelta(days=3))
        assert result == "3 days ago"

    def test_one_week_ago(self, helpers):
        result = helpers.relative_time(datetime.now() - timedelta(weeks=1))
        assert result == "1 week ago"

    def test_multiple_weeks_ago(self, helpers):
        result = helpers.relative_time(datetime.now() - timedelta(weeks=3))
        assert result == "3 weeks ago"

    def test_over_30_days_returns_date_string(self, helpers):
        """Over ~30 days returns a YYYY-MM-DD formatted date."""
        old_dt = datetime.now() - timedelta(days=60)
        result = helpers.relative_time(old_dt)
        assert result == old_dt.strftime("%Y-%m-%d")

    def test_plural_vs_singular_minutes(self, helpers):
        assert "minute " in helpers.relative_time(datetime.now() - timedelta(minutes=1))
        assert "minutes" in helpers.relative_time(datetime.now() - timedelta(minutes=2))

    def test_plural_vs_singular_hours(self, helpers):
        assert "hour " in helpers.relative_time(datetime.now() - timedelta(hours=1))
        assert "hours" in helpers.relative_time(datetime.now() - timedelta(hours=2))

    def test_plural_vs_singular_weeks(self, helpers):
        assert "week " in helpers.relative_time(datetime.now() - timedelta(weeks=1))
        assert "weeks" in helpers.relative_time(datetime.now() - timedelta(weeks=2))

    def test_edge_59_seconds(self, helpers):
        """59 seconds should still be 'just now'."""
        result = helpers.relative_time(datetime.now() - timedelta(seconds=59))
        assert result == "just now"

    def test_edge_60_seconds(self, helpers):
        """At exactly 60 seconds, should transition to '1 minute ago'."""
        result = helpers.relative_time(datetime.now() - timedelta(seconds=60))
        assert result == "1 minute ago"


# ===========================================================================
# 5. _read_tabular_file (CSV reading via tmp_path)
# ===========================================================================


class TestReadTabularFile:
    """
    Tests for _read_tabular_file which is a closure inside
    register_file_search_tools.

    We extract the function by calling register_file_search_tools on a
    stub object with a mocked tool decorator, then retrieving the closure
    from the tool registry.  However, _read_tabular_file is NOT decorated
    with @tool -- it is a plain local closure.

    Strategy: We directly test the CSV reading logic by writing temporary
    CSV files and using the csv module in the same way the source does.
    This validates the same parsing paths.
    """

    @staticmethod
    def _read_csv(file_path: str, delimiter: str = ","):
        """
        Replicate the CSV branch of _read_tabular_file for direct testing.
        This is the exact logic from the source file.
        """
        rows = []
        columns = []
        error = None

        try:
            with open(file_path, "rb") as f:
                content = decode_text(f.read())[0]
        except UnicodeDecodeError as exc:
            return [], [], f"Could not decode {file_path} as text: {exc.reason}"

        try:
            try:
                sample = content[:4096]
                dialect = csv.Sniffer().sniff(sample, delimiters=",\t;|")
                delimiter = dialect.delimiter
            except csv.Error:
                pass

            reader = csv.DictReader(content.splitlines(), delimiter=delimiter)
            columns = reader.fieldnames or []
            for row in reader:
                rows.append(dict(row))
        except Exception as e:
            error = f"Error parsing CSV/TSV file: {e}"

        return rows, columns, error

    def test_valid_csv(self, tmp_path):
        csv_file = tmp_path / "data.csv"
        csv_file.write_text(
            "name,age,city\nAlice,30,NYC\nBob,25,LA\n", encoding="utf-8"
        )

        rows, columns, error = self._read_csv(str(csv_file))
        assert error is None
        assert columns == ["name", "age", "city"]
        assert len(rows) == 2
        assert rows[0]["name"] == "Alice"
        assert rows[0]["age"] == "30"
        assert rows[1]["city"] == "LA"

    def test_empty_csv(self, tmp_path):
        csv_file = tmp_path / "empty.csv"
        csv_file.write_text("", encoding="utf-8")

        rows, columns, error = self._read_csv(str(csv_file))
        assert error is None
        assert columns == []
        assert rows == []

    def test_header_only_csv(self, tmp_path):
        csv_file = tmp_path / "header_only.csv"
        csv_file.write_text("col1,col2,col3\n", encoding="utf-8")

        rows, columns, error = self._read_csv(str(csv_file))
        assert error is None
        assert columns == ["col1", "col2", "col3"]
        assert rows == []

    def test_csv_with_many_rows(self, tmp_path):
        """Verify that all rows are read (the max_rows truncation happens
        at a higher level in the tool, not in _read_tabular_file)."""
        csv_file = tmp_path / "large.csv"
        lines = ["id,value"]
        for i in range(100):
            lines.append(f"{i},{i * 10}")
        csv_file.write_text("\n".join(lines), encoding="utf-8")

        rows, columns, error = self._read_csv(str(csv_file))
        assert error is None
        assert len(rows) == 100
        assert columns == ["id", "value"]

    def test_missing_file(self):
        """Trying to read a nonexistent path should raise FileNotFoundError.

        In the source, the decode catches only UnicodeDecodeError.  A missing
        file raises FileNotFoundError on open, which is not caught, so it
        propagates.  This matches the
        real behavior -- the caller (analyze_data_file tool) checks
        fp.exists() before calling _read_tabular_file.
        """
        with pytest.raises(FileNotFoundError):
            self._read_csv("/nonexistent/path/file.csv")

    def test_csv_with_special_characters(self, tmp_path):
        csv_file = tmp_path / "special.csv"
        csv_file.write_text(
            'name,description\n"O\'Brien","Has ""quotes"" inside"\n',
            encoding="utf-8",
        )

        rows, columns, error = self._read_csv(str(csv_file))
        assert error is None
        assert len(rows) == 1
        assert rows[0]["name"] == "O'Brien"
        assert "quotes" in rows[0]["description"]

    def test_csv_with_utf8_bom(self, tmp_path):
        """UTF-8 BOM: the BOM selects utf-8-sig, which strips it from the
        first column name."""
        csv_file = tmp_path / "bom.csv"
        csv_file.write_bytes(b"\xef\xbb\xbfname,val\ntest,1\n")

        rows, columns, error = self._read_csv(str(csv_file))
        assert error is None
        assert columns == ["name", "val"]
        assert len(rows) == 1
        assert rows[0]["val"] == "1"

    def test_tsv_file(self, tmp_path):
        """Tab-separated files should be sniffed and parsed correctly."""
        tsv_file = tmp_path / "data.tsv"
        tsv_file.write_text("col_a\tcol_b\n1\t2\n3\t4\n", encoding="utf-8")

        rows, columns, error = self._read_csv(str(tsv_file), delimiter="\t")
        assert error is None
        assert len(columns) == 2
        assert len(rows) == 2


# ===========================================================================
# 6. Deduplication logic
# ===========================================================================


class TestDeduplication:
    """
    The search_file tool deduplicates results by resolved path:

        unique_files = []
        unique_set = set()
        for f in matching_files:
            resolved = str(Path(f).resolve())
            if resolved not in unique_set:
                unique_set.add(resolved)
                unique_files.append(f)
        matching_files = unique_files

    These tests verify that deduplication logic works correctly.
    """

    @staticmethod
    def _deduplicate(file_list):
        """Replicate the deduplication logic from search_file."""
        unique_files = []
        unique_set = set()
        for f in file_list:
            resolved = str(Path(f).resolve())
            if resolved not in unique_set:
                unique_set.add(resolved)
                unique_files.append(f)
        return unique_files

    def test_no_duplicates(self):
        files = ["/a/file1.txt", "/b/file2.txt"]
        result = self._deduplicate(files)
        assert len(result) == 2

    def test_identical_paths(self):
        files = ["/tmp/test.txt", "/tmp/test.txt", "/tmp/test.txt"]
        result = self._deduplicate(files)
        assert len(result) == 1
        assert result[0] == "/tmp/test.txt"

    def test_empty_list(self):
        assert self._deduplicate([]) == []

    def test_relative_and_absolute_resolve_to_same(self, tmp_path):
        """A relative and absolute path to the same file should deduplicate."""
        test_file = tmp_path / "dup_test.txt"
        test_file.write_text("test")

        abs_path = str(test_file)
        # Create a relative-looking path that resolves the same
        # We use the absolute path directly and add a redundant "./" segment
        redundant_path = str(test_file.parent / "." / test_file.name)

        files = [abs_path, redundant_path]
        result = self._deduplicate(files)
        assert len(result) == 1

    def test_preserves_first_occurrence(self, tmp_path):
        """When duplicates exist, the first occurrence's string is kept."""
        test_file = tmp_path / "file.txt"
        test_file.write_text("x")

        # Create two different string representations of the same file
        path_with_dot = str(tmp_path / "." / "file.txt")
        path_direct = str(test_file)

        files = [path_with_dot, path_direct]
        result = self._deduplicate(files)
        assert len(result) == 1
        # First one wins
        assert result[0] == path_with_dot

    def test_different_files_not_deduplicated(self, tmp_path):
        f1 = tmp_path / "file1.txt"
        f2 = tmp_path / "file2.txt"
        f1.write_text("a")
        f2.write_text("b")

        result = self._deduplicate([str(f1), str(f2)])
        assert len(result) == 2

    def test_mixed_separator_paths_on_windows(self, tmp_path):
        """
        On Windows, forward-slash and backslash paths to the same file
        should resolve identically and deduplicate.
        """
        test_file = tmp_path / "sep_test.txt"
        test_file.write_text("test")

        path_forward = str(test_file).replace("\\", "/")
        path_back = str(test_file)

        files = [path_forward, path_back]
        result = self._deduplicate(files)
        # Path.resolve() normalises separators on the current OS
        assert len(result) == 1


# ===========================================================================
# 7. Multi-word query matching (non-glob branch of search_file)
# ===========================================================================


class TestMultiWordQueryMatching:
    """
    When the search pattern has no glob characters (* or ?), the source
    uses two branches:
    - Multi-word: all words must appear in filename (lowered)
    - Single word: simple substring match (lowered)

    These test the logic directly without requiring the agent framework.
    """

    @staticmethod
    def _matches_pattern(filename: str, pattern: str) -> bool:
        """Replicate the non-glob matching logic from search_file."""
        name_lower = filename.lower()
        pattern_lower = pattern.lower()
        is_glob = "*" in pattern or "?" in pattern

        if is_glob:
            return fnmatch.fnmatch(name_lower, pattern_lower)

        query_words = pattern_lower.split() if not is_glob else []

        if len(query_words) > 1:
            return all(w in name_lower for w in query_words)
        else:
            return pattern_lower in name_lower

    def test_single_word_substring(self):
        assert self._matches_pattern("Annual_Report_2024.pdf", "report")
        assert self._matches_pattern("report.pdf", "report")
        assert not self._matches_pattern("summary.pdf", "report")

    def test_single_word_case_insensitive(self):
        assert self._matches_pattern("REPORT.PDF", "report")
        assert self._matches_pattern("Report.pdf", "REPORT")

    def test_multi_word_all_must_match(self):
        """'operations manual' should match 'Operations-Manual.pdf'."""
        assert self._matches_pattern("Operations-Manual.pdf", "operations manual")
        assert self._matches_pattern("operations_manual_v2.pdf", "operations manual")

    def test_multi_word_partial_match_fails(self):
        """If only one of the words matches, the file should NOT match."""
        assert not self._matches_pattern("operations_guide.pdf", "operations manual")

    def test_multi_word_order_independent(self):
        """Word order in the query should not matter."""
        assert self._matches_pattern("Manual-Operations.pdf", "operations manual")

    def test_glob_detected_correctly(self):
        """When pattern contains * or ?, it should use fnmatch, not substring."""
        # *.pdf is a glob, should NOT do substring match
        assert self._matches_pattern("test.pdf", "*.pdf")
        # 'pdf' without glob does substring match
        assert self._matches_pattern("test.pdf", "pdf")
        assert not self._matches_pattern("test.doc", "pdf")


# ===========================================================================
# 8. Integration: _format_file_list with realistic search result shapes
# ===========================================================================


class TestFormatFileListIntegration:
    """Additional integration-style tests for _format_file_list."""

    def test_result_structure_matches_search_file_output(self, mixin):
        """Verify the file_list format matches what search_file returns."""
        paths = [
            "C:\\Users\\admin\\Documents\\report.pdf",
            "C:\\Users\\admin\\Downloads\\data.csv",
        ]
        result = mixin._format_file_list(paths)

        for entry in result:
            # Every entry must have these four keys
            assert "number" in entry
            assert "name" in entry
            assert "path" in entry
            assert "directory" in entry

            # Types
            assert isinstance(entry["number"], int)
            assert isinstance(entry["name"], str)
            assert isinstance(entry["path"], str)
            assert isinstance(entry["directory"], str)

    def test_ten_item_limit_pattern(self, mixin):
        """search_file returns at most 10 items via file_list;
        _format_file_list itself has no limit."""
        paths = [f"/data/file_{i}.txt" for i in range(25)]
        # The tool does: self._format_file_list(matching_files[:10])
        result = mixin._format_file_list(paths[:10])
        assert len(result) == 10
        assert result[0]["number"] == 1
        assert result[9]["number"] == 10


# ---------------------------------------------------------------------------
# search_file: result-contract guard (count must not exceed returned files)
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def search_file_fn():
    """Return the search_file tool function registered by FileSearchToolsMixin."""
    _StubMixin().register_file_search_tools()
    return _TOOL_REGISTRY["search_file"]["function"]


def test_search_file_count_matches_returned_files(
    search_file_fn, tmp_path, monkeypatch
):
    # Ensure the quick CWD search finds >10 matches deterministically.
    for i in range(25):
        (tmp_path / f"file_{i}.txt").write_text("x", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    result = search_file_fn("file_*.txt", deep_search=False)

    assert result["status"] == "success"
    assert len(result["files"]) == 10
    assert result["count"] == 10


@pytest.mark.parametrize("extension", [".epub", ".pptx"])
def test_search_file_finds_indexable_documents_by_default(
    search_file_fn, tmp_path, monkeypatch, extension
):
    (tmp_path / f"handbook{extension}").write_bytes(b"PK\x03\x04")
    monkeypatch.chdir(tmp_path)

    result = search_file_fn("handbook", deep_search=False)

    assert result["status"] == "success"
    assert [Path(f).name for f in result["files"]] == [f"handbook{extension}"]


# ===========================================================================
# 9. read_file: binary document guard
# ===========================================================================


@pytest.fixture(scope="module")
def read_file_fn():
    """Return the read_file tool function registered by FileSearchToolsMixin."""
    _StubMixin().register_file_search_tools()
    return _TOOL_REGISTRY["read_file"]["function"]


class TestReadFileBinaryGuard:
    """Tests for the binary document early-exit guard in read_file."""

    @pytest.mark.parametrize("extension", [".epub"])
    def test_index_only_extension_points_at_index_document(
        self, read_file_fn, extension, tmp_path
    ):
        """read_file must send formats only RAG can parse to index_document."""
        fake_doc = tmp_path / f"document{extension}"
        fake_doc.write_bytes(b"%PDF-1.4 fake content")

        result = read_file_fn(str(fake_doc))

        assert result["status"] == "error"
        assert "index_document" in result["error"]
        assert extension in result["error"]

    @pytest.mark.parametrize(
        "extension", [".doc", ".ppt", ".xls", ".odt", ".ods", ".odp"]
    )
    def test_unreadable_extension_says_to_convert(
        self, read_file_fn, extension, tmp_path
    ):
        """Formats no GAIA tool parses must not be sent to index_document."""
        fake_doc = tmp_path / f"document{extension}"
        fake_doc.write_bytes(b"%PDF-1.4 fake content")

        result = read_file_fn(str(fake_doc))

        assert result["status"] == "error"
        assert "index_document" not in result["error"]
        assert extension in result["error"]
        assert "Re-save it as" in result["error"]

    def test_text_file_not_blocked(self, read_file_fn, tmp_path):
        """Plain .txt files must pass through the binary guard."""
        txt_file = tmp_path / "notes.txt"
        txt_file.write_text("hello world")

        result = read_file_fn(str(txt_file))

        assert result.get("status") != "error" or "index_document" not in result.get(
            "error", ""
        )


# ===========================================================================
# 10. Read tools honor the --allowed-paths sandbox (CWE-862 regression)
# ===========================================================================


@pytest.fixture
def sandboxed_read_tools(tmp_path, monkeypatch):
    """Register the read tools on a mixin whose PathValidator sandboxes to safe/.

    Returns (tools_by_name, safe_dir, secret_dir). ``secret_dir`` is outside
    the allowlist; reads targeting it must be denied.

    ``_is_interactive`` is forced False so out-of-sandbox paths auto-deny
    deterministically — otherwise, under ``pytest -s`` on a real TTY, the
    validator would call ``input()`` and hang the test.
    """
    from gaia import security as _security
    from gaia.security import PathValidator

    monkeypatch.setattr(_security, "_is_interactive", lambda: False)

    safe_dir = tmp_path / "safe"
    safe_dir.mkdir()
    secret_dir = tmp_path / "secret"
    secret_dir.mkdir()

    inst = _StubMixin()
    inst.path_validator = PathValidator(allowed_paths=[str(safe_dir)])
    inst.register_file_search_tools()

    names = ("read_file", "search_file_content", "get_file_info", "analyze_data_file")
    tools = {name: _TOOL_REGISTRY[name]["function"] for name in names}
    return tools, safe_dir, secret_dir


class TestReadToolsSandbox:
    """read tools must enforce the same allowlist that write_file enforces."""

    def _denied(self, result) -> bool:
        return result.get("status") == "error" and "not in allowed paths" in result.get(
            "error", ""
        )

    def test_read_file_inside_sandbox_succeeds(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        ok = safe_dir / "ok.txt"
        ok.write_text("safe content", encoding="utf-8")

        result = tools["read_file"](str(ok))

        assert result["status"] == "success"
        assert result["content"] == "safe content"

    def test_read_file_outside_sandbox_denied(self, sandboxed_read_tools):
        tools, _, secret_dir = sandboxed_read_tools
        secret = secret_dir / "credentials.txt"
        secret.write_text("API_KEY=ghp_SECRETTOKEN_12345", encoding="utf-8")

        result = tools["read_file"](str(secret))

        assert self._denied(result)
        # The secret content must never reach the caller/LLM.
        assert "ghp_SECRETTOKEN_12345" not in str(result)

    def test_search_file_content_outside_sandbox_denied(self, sandboxed_read_tools):
        tools, _, secret_dir = sandboxed_read_tools
        (secret_dir / "creds.env").write_text("TOKEN=abc123", encoding="utf-8")

        result = tools["search_file_content"]("TOKEN", directory=str(secret_dir))

        assert self._denied(result)
        assert "abc123" not in str(result)

    def test_search_file_content_denies_before_existence_probe(
        self, sandboxed_read_tools
    ):
        """A nonexistent out-of-sandbox dir returns access-denied, not a
        'Directory not found' existence oracle."""
        tools, _, secret_dir = sandboxed_read_tools
        missing = str(secret_dir / "does_not_exist")

        result = tools["search_file_content"]("x", directory=missing)

        assert self._denied(result)
        assert "not found" not in result.get("error", "").lower()

    def test_search_file_content_searches_inside_a_file_path(
        self, sandboxed_read_tools
    ):
        """A file passed as the search directory is searched, not refused."""
        tools, safe_dir, _ = sandboxed_read_tools
        target = safe_dir / "notes.weird-ext"
        target.write_text("one\nTOKEN=abc\n", encoding="utf-8")
        (safe_dir / "other.txt").write_text("TOKEN=elsewhere\n", encoding="utf-8")

        result = tools["search_file_content"]("TOKEN", directory=str(target))

        assert result["status"] == "success"
        assert [(Path(m["file"]).name, m["line"]) for m in result["matches"]] == [
            ("notes.weird-ext", 2)
        ]
        assert result["files_searched"] == 1

    def test_search_file_content_file_path_outside_sandbox_denied(
        self, sandboxed_read_tools
    ):
        tools, _, secret_dir = sandboxed_read_tools
        secret = secret_dir / "creds.txt"
        secret.write_text("TOKEN=abc123\n", encoding="utf-8")

        result = tools["search_file_content"]("TOKEN", directory=str(secret))

        assert self._denied(result)
        assert "abc123" not in str(result)

    def test_get_file_info_outside_sandbox_denied(self, sandboxed_read_tools):
        tools, _, secret_dir = sandboxed_read_tools
        secret = secret_dir / "notes.txt"
        secret.write_text("line1\nline2\n", encoding="utf-8")

        result = tools["get_file_info"](str(secret))

        assert self._denied(result)
        assert "line1" not in str(result)

    def test_analyze_data_file_outside_sandbox_denied(self, sandboxed_read_tools):
        tools, _, secret_dir = sandboxed_read_tools
        secret = secret_dir / "data.csv"
        secret.write_text("name,salary\nalice,999999\n", encoding="utf-8")

        result = tools["analyze_data_file"](str(secret))

        assert self._denied(result)
        assert "999999" not in str(result)

    def test_analyze_data_file_denies_before_existence_probe(
        self, sandboxed_read_tools
    ):
        """A nonexistent out-of-sandbox path returns access-denied, not a
        'File not found' existence oracle."""
        tools, _, secret_dir = sandboxed_read_tools
        missing = str(secret_dir / "does_not_exist.csv")

        result = tools["analyze_data_file"](missing)

        assert self._denied(result)
        assert "not found" not in result.get("error", "").lower()

    def test_analyze_data_file_denies_unsupported_ext_before_sandbox(
        self, sandboxed_read_tools
    ):
        """An out-of-sandbox file with an unsupported extension returns the same
        access-denied refusal as a supported one — no file-type oracle."""
        tools, _, secret_dir = sandboxed_read_tools
        secret = secret_dir / "notes.txt"
        secret.write_text("nobody should learn this file exists", encoding="utf-8")

        result = tools["analyze_data_file"](str(secret))

        assert self._denied(result)
        assert "unsupported" not in result.get("error", "").lower()

    def test_analyze_data_file_rag_fallback_resolves_only_in_sandbox(
        self, tmp_path, monkeypatch
    ):
        """The indexed-basename fallback still resolves a document inside the
        sandbox, but a basename with no in-sandbox index match is denied — so the
        fallback cannot launder an out-of-sandbox existence probe."""
        from types import SimpleNamespace

        from gaia import security as _security
        from gaia.security import PathValidator

        monkeypatch.setattr(_security, "_is_interactive", lambda: False)

        safe_dir = tmp_path / "safe"
        safe_dir.mkdir()
        secret_dir = tmp_path / "secret"
        secret_dir.mkdir()
        indexed = safe_dir / "report.csv"
        indexed.write_text("name,amount\nalice,10\n", encoding="utf-8")

        inst = _StubMixin()
        inst.path_validator = PathValidator(allowed_paths=[str(safe_dir)])
        inst.rag = SimpleNamespace(indexed_files=[str(indexed)])
        inst.register_file_search_tools()
        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"]

        # An out-of-sandbox path whose basename matches an in-sandbox indexed
        # document resolves to that document (fuzzy fallback preserved).
        ok = analyze(str(secret_dir / "report.csv"))
        assert ok.get("status") == "success"
        assert ok.get("row_count") == 1

        # A basename with no in-sandbox index match is denied uniformly.
        denied = analyze(str(secret_dir / "other.csv"))
        assert self._denied(denied)

    def test_read_file_no_validator_still_reads(self, read_file_fn, tmp_path):
        """A mixin host with no PathValidator keeps working (backward compat)."""
        f = tmp_path / "plain.txt"
        f.write_text("no validator here", encoding="utf-8")

        result = read_file_fn(str(f))

        assert result["status"] == "success"
        assert result["content"] == "no validator here"


# ===========================================================================
# 11. analyze_data_file date_range parsing (#3882)
# ===========================================================================


class TestParseDateRange:
    @pytest.mark.parametrize(
        "expr, expected",
        [
            ("2025-Q1", ("2025-01", "2025-03")),
            ("2025-q2", ("2025-04", "2025-06")),
            ("Q1 2025", ("2025-01", "2025-03")),
            ("Q3-2025", ("2025-07", "2025-09")),
            ("2025 Q4", ("2025-10", "2025-12")),
            ("Q1'25", ("2025-01", "2025-03")),
            ("Q2 '25", ("2025-04", "2025-06")),
            ("Q1'00", ("2000-01", "2000-03")),
            ("Q4'68", ("2068-10", "2068-12")),
            ("Q2'69", ("1969-04", "1969-06")),
            ("Q1'98", ("1998-01", "1998-03")),
            ("first quarter 2025", ("2025-01", "2025-03")),
            ("4th quarter of 2024", ("2024-10", "2024-12")),
            ("Quarter 3 2025", ("2025-07", "2025-09")),
            ("Qtr 3 2025", ("2025-07", "2025-09")),
            ("3Q 2025", ("2025-07", "2025-09")),
            ("3Q25", ("2025-07", "2025-09")),
            ("2025", ("2025-01", "2025-12")),
            ("2025-03", ("2025-03", "2025-03")),
            ("2025-03-15", ("2025-03", "2025-03")),
            ("2025-01 to 2025-06", ("2025-01", "2025-06")),
            ("2025-01-01:2025-03-31", ("2025-01", "2025-03")),
            ("2025-01:2025-02", ("2025-01", "2025-02")),
            ("Q1 2025 to Q2 2025", ("2025-01", "2025-06")),
            ("  2025-Q1  ", ("2025-01", "2025-03")),
        ],
    )
    def test_accepted_forms(self, expr, expected):
        from gaia.agents.tools.file_tools import parse_date_range

        assert parse_date_range(expr) == expected

    @pytest.mark.parametrize(
        "expr",
        [
            "last month",
            "Q5 2025",
            "March 2025",
            "2025-13",
            "2025-02-30",
            "25",
            "2025-06 to 2025-01",
            "2025-01:2025-02:2025-03",
        ],
    )
    def test_unsupported_forms_return_none(self, expr):
        from gaia.agents.tools.file_tools import parse_date_range

        assert parse_date_range(expr) is None


@pytest.fixture
def analyze_sales(tmp_path):
    """analyze_data_file bound to a small CSV spanning 2025-01..2025-05."""
    f = tmp_path / "sales.csv"
    f.write_text(
        "date,region,amount\n"
        "2025-01-10,east,100\n"
        "2025-02-14,west,200\n"
        "2025-03-31,east,300\n"
        "2025-04-01,west,400\n"
        "2025-05-20,east,500\n",
        encoding="utf-8",
    )
    _StubMixin().register_file_search_tools()
    analyze = _TOOL_REGISTRY["analyze_data_file"]["function"]
    return lambda **kw: analyze(str(f), **kw)


class TestAnalyzeDataFileDateRange:
    @pytest.mark.parametrize(
        "expr", ["2025-Q1", "Q1 2025", "Q1-2025", "2025 Q1", "Q1'25", "Q1 '25"]
    )
    def test_quarter_forms_filter_to_q1(self, analyze_sales, expr):
        result = analyze_sales(date_range=expr)

        assert result["status"] == "success"
        assert result["row_count"] == 3
        assert result["date_filter_parsed"] == {"start": "2025-01", "end": "2025-03"}
        assert result["summary"]["amount"]["sum"] == 600

    def test_bare_year_keeps_whole_year(self, analyze_sales):
        result = analyze_sales(date_range="2025")

        assert result["row_count"] == 5

    def test_single_month_and_day(self, analyze_sales):
        assert analyze_sales(date_range="2025-04")["row_count"] == 1
        assert analyze_sales(date_range="2025-02-01")["row_count"] == 1

    def test_to_and_colon_ranges(self, analyze_sales):
        assert analyze_sales(date_range="2025-02 to 2025-04")["row_count"] == 3
        assert analyze_sales(date_range="2025-01-01:2025-02-28")["row_count"] == 2

    def test_unparseable_range_is_an_error_not_zero_rows(self, analyze_sales):
        result = analyze_sales(date_range="last quarter")

        assert result["status"] == "error"
        assert result["has_errors"] is True
        assert "row_count" not in result
        assert "'last quarter'" in result["error"]
        assert "Q1 2025" in result["error"]

    def test_genuinely_empty_period_reports_parsed_range(self, analyze_sales):
        result = analyze_sales(date_range="Q3 2025")

        assert result["status"] == "success"
        assert result["row_count"] == 0
        assert result["date_filter_parsed"] == {"start": "2025-07", "end": "2025-09"}
        assert "2025-07" in result["message"] and "2025-09" in result["message"]

    def test_no_date_column_is_an_error(self, tmp_path):
        f = tmp_path / "plain.csv"
        f.write_text("region,amount\neast,100\n", encoding="utf-8")
        _StubMixin().register_file_search_tools()
        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"]

        result = analyze(str(f), date_range="2025-Q1")

        assert result["status"] == "error"
        assert "no date column" in result["error"]


def test_large_text_file_supports_bounded_page(read_file_fn, tmp_path):
    path = tmp_path / "large.txt"
    with path.open("w", encoding="utf-8") as stream:
        stream.write("x" * 10_000_001 + "EXACT-MIDDLE")
    result = read_file_fn(str(path), offset=10_000_001, limit=12)
    assert result["status"] == "success"
    assert result["content"] == "EXACT-MIDDLE"
    assert result["next_offset"] is None


@pytest.mark.parametrize("limit", [1, 20, 200])
def test_recent_files_bounds_every_output_field(tmp_path, monkeypatch, limit):
    import os
    import time
    from unittest.mock import patch

    documents = tmp_path / "Documents"
    documents.mkdir()
    now = time.time()
    for index in range(205):
        path = documents / f"report_{index:03}.txt"
        path.write_text("fact")
        os.utime(path, (now - index, now - index))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with patch.dict(_TOOL_REGISTRY, clear=True):
        _StubMixin().register_file_search_tools()
        result = _TOOL_REGISTRY["list_recent_files"]["function"](max_results=limit)
    assert result["status"] == "success"
    assert result["total_found"] == 205
    assert result["count"] == limit
    assert result["truncated"] is True
    assert "all_files" not in result
    assert len(result["files"]) == limit
    assert [item["file_name"] for item in result["files"]] == [
        f"report_{index:03}.txt" for index in range(limit)
    ]
    assert "report_204.txt" not in result["display_message"]
    assert f"Showing {limit} of 205" in result["display_message"]


@pytest.mark.parametrize("limit", [0, -1, 201, True])
def test_recent_files_rejects_invalid_limit(limit):
    from unittest.mock import patch

    with patch.dict(_TOOL_REGISTRY, clear=True):
        _StubMixin().register_file_search_tools()
        result = _TOOL_REGISTRY["list_recent_files"]["function"](max_results=limit)
    assert result["status"] == "error"
    assert "1 and 200" in result["error"]


def test_recent_files_below_limit_is_complete(tmp_path, monkeypatch):
    from unittest.mock import patch

    (tmp_path / "Documents").mkdir()
    (tmp_path / "Documents" / "only.txt").write_text("fact")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with patch.dict(_TOOL_REGISTRY, clear=True):
        _StubMixin().register_file_search_tools()
        result = _TOOL_REGISTRY["list_recent_files"]["function"]()
    assert result["total_found"] == result["count"] == 1
    assert result["truncated"] is False
    assert "omitted" not in result["display_message"]
    assert "other_types_not_listed" not in result
    assert "Not listed" not in result["display_message"]


def test_recent_files_says_what_the_type_filter_left_out(tmp_path, monkeypatch):
    """A .dmg the default filter skips is reported, so "only one file" isn't claimed."""
    from unittest.mock import patch

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / "notes.txt").write_text("fact")
    (downloads / "installer.dmg").write_bytes(b"\0")
    (downloads / "setup.pkg").write_bytes(b"\0")
    (downloads / "other.pkg").write_bytes(b"\0")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with patch.dict(_TOOL_REGISTRY, clear=True):
        _StubMixin().register_file_search_tools()
        result = _TOOL_REGISTRY["list_recent_files"]["function"]()
    assert result["total_found"] == 1
    assert result["other_types_not_listed"] == {".pkg": 2, ".dmg": 1}
    assert "Not listed: 3 other recent file(s)" in result["display_message"]
    assert "2 .pkg, 1 .dmg" in result["display_message"]


def test_recent_files_an_explicit_filter_lists_what_it_asked_for(tmp_path, monkeypatch):
    from unittest.mock import patch

    (tmp_path / "Downloads").mkdir()
    (tmp_path / "Downloads" / "installer.dmg").write_bytes(b"\0")
    (tmp_path / "Downloads" / "notes.txt").write_text("fact")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with patch.dict(_TOOL_REGISTRY, clear=True):
        _StubMixin().register_file_search_tools()
        result = _TOOL_REGISTRY["list_recent_files"]["function"](file_types="dmg")
    assert [f["file_name"] for f in result["files"]] == ["installer.dmg"]
    assert result["other_types_not_listed"] == {".txt": 1}


def test_recent_files_bounds_the_skipped_type_counts(tmp_path, monkeypatch):
    from unittest.mock import patch

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    for index in range(30):
        (downloads / f"report.v{index:02}").write_bytes(b"\0")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with patch.dict(_TOOL_REGISTRY, clear=True):
        _StubMixin().register_file_search_tools()
        result = _TOOL_REGISTRY["list_recent_files"]["function"]()
    assert len(result["other_types_not_listed"]) == 20
    assert "Not listed: 30 other recent file(s)" in result["display_message"]


def test_recent_files_does_not_count_old_files_of_other_types(tmp_path, monkeypatch):
    import os
    import time
    from unittest.mock import patch

    (tmp_path / "Downloads").mkdir()
    old = tmp_path / "Downloads" / "old.dmg"
    old.write_bytes(b"\0")
    stale = time.time() - 90 * 86400
    os.utime(old, (stale, stale))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    with patch.dict(_TOOL_REGISTRY, clear=True):
        _StubMixin().register_file_search_tools()
        result = _TOOL_REGISTRY["list_recent_files"]["function"]()
    assert "other_types_not_listed" not in result


def test_unreadable_content_search_reports_reason(tmp_path, caplog):
    from unittest.mock import patch

    target = tmp_path / "readme.txt"
    target.write_text("find me")
    with patch.dict(_TOOL_REGISTRY, clear=True):
        _StubMixin().register_file_search_tools()
        with patch(
            "builtins.open", side_effect=PermissionError("test permission denial")
        ):
            _TOOL_REGISTRY["search_file_content"]["function"](
                "find", directory=str(tmp_path)
            )
    assert "test permission denial" in caplog.text


def _analyze_csv(tmp_path, text, **kwargs):
    f = tmp_path / "data.csv"
    f.write_text(text, encoding="utf-8")
    _StubMixin().register_file_search_tools()
    return _TOOL_REGISTRY["analyze_data_file"]["function"](str(f), **kwargs)


class TestHeaderlessCsv:
    def test_headerless_csv_reads_every_row_in_both_tools(self, tmp_path):
        path = tmp_path / "counts.csv"
        path.write_text("alpha,3\nbeta,5\ngamma,9\n", encoding="utf-8")
        _StubMixin().register_file_search_tools()

        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"](str(path))
        info = _TOOL_REGISTRY["get_file_info"]["function"](str(path))

        assert "no header row" in analyze["header_note"]
        assert analyze["columns"] == ["1", "2"]
        assert analyze["row_count"] == 3
        assert analyze["summary"]["2"]["sum"] == 17
        assert info["header_note"] == analyze["header_note"]
        assert info["csv_columns"] == ["1", "2"]
        assert info["csv_row_count"] == 3

    def test_second_column_of_a_headerless_csv_is_asked_for_by_number(self, tmp_path):
        path = tmp_path / "counts.csv"
        path.write_text("alpha,3\nbeta,5\ngamma,9\n", encoding="utf-8")
        _StubMixin().register_file_search_tools()

        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"](
            str(path), columns="2"
        )
        assert analyze["summary"]["2"]["sum"] == 17

    def test_named_header_is_still_a_header(self, tmp_path):
        path = tmp_path / "counts.csv"
        path.write_text("name,count\nalpha,3\nbeta,5\n", encoding="utf-8")
        _StubMixin().register_file_search_tools()

        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"](str(path))
        info = _TOOL_REGISTRY["get_file_info"]["function"](str(path))

        assert "header_note" not in analyze
        assert analyze["columns"] == ["name", "count"]
        assert analyze["row_count"] == 2
        assert analyze["summary"]["count"]["sum"] == 8
        assert info["csv_row_count"] == 2

    def test_headerless_tsv_uses_the_same_warning(self, tmp_path):
        path = tmp_path / "counts.tsv"
        path.write_text("alpha\t3\nbeta\t5\ngamma\t9\n", encoding="utf-8")
        _StubMixin().register_file_search_tools()

        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"](str(path))
        info = _TOOL_REGISTRY["get_file_info"]["function"](str(path))

        assert "no header row" in analyze["header_note"]
        assert analyze["summary"]["2"]["sum"] == 17
        assert info["csv_row_count"] == 3
        assert info["header_note"] == analyze["header_note"]

    def test_numeric_years_in_pivot_header_are_not_treated_as_data(self, tmp_path):
        path = tmp_path / "pivot.csv"
        path.write_text("Region,2024,2025\nWest,10,20\nEast,30,40\n", encoding="utf-8")
        _StubMixin().register_file_search_tools()

        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"](str(path))
        info = _TOOL_REGISTRY["get_file_info"]["function"](str(path))

        assert analyze["columns"] == ["Region", "2024", "2025"]
        assert analyze["row_count"] == 2
        assert analyze["summary"]["2024"]["sum"] == 40
        assert analyze["summary"]["2025"]["sum"] == 60
        assert "The first row was read as column names" in analyze["header_note"]
        assert "If it is actually data" in analyze["header_note"]
        assert (
            "Inspect the file before using these numbers" not in analyze["header_note"]
        )
        assert info["csv_columns"] == analyze["columns"]
        assert info["csv_row_count"] == 2
        assert info["header_note"] == analyze["header_note"]

    def test_ambiguous_wide_csv_bounds_first_row_note(self, tmp_path):
        first = ["alpha", "2024"] + [str(1900 + i) for i in range(200)]
        second = ["beta", "5"] + ["5"] * 200
        path = tmp_path / "wide.csv"
        path.write_text(
            ",".join(first) + "\n" + ",".join(second) + "\n", encoding="utf-8"
        )
        _StubMixin().register_file_search_tools()

        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"](str(path))
        info = _TOOL_REGISTRY["get_file_info"]["function"](str(path))

        assert "If it is actually data" in analyze["header_note"]
        assert len(analyze["header_note"]) < 400
        assert info["header_note"] == analyze["header_note"]

    def test_year_like_values_in_headerless_file_keep_the_note(self, tmp_path):
        analyze = _analyze_csv(
            tmp_path, "alpha,2024,2025\nbeta,2023,2024\ngamma,2022,2023\n"
        )
        assert analyze["columns"] == ["alpha", "2024", "2025"]
        assert "If it is actually data" in analyze["header_note"]

    @pytest.mark.parametrize(
        ("content", "columns", "row_count"),
        [
            ("count\r\n3\r\n5\r\n9\r\n", ["count"], 3),
            ("name,count\r\na,3\r\n\r\nb,5\r\n", ["name", "count"], 2),
            ('name,count\r\n"multi\r\nline",3\r\nb,5\r\n', ["name", "count"], 2),
        ],
    )
    def test_crlf_csv_sniffer_failure_does_not_break_analysis(
        self, tmp_path, content, columns, row_count
    ):
        path = tmp_path / "windows.csv"
        path.write_bytes(content.encode("utf-8"))
        _StubMixin().register_file_search_tools()

        analyze = _TOOL_REGISTRY["analyze_data_file"]["function"](str(path))
        info = _TOOL_REGISTRY["get_file_info"]["function"](str(path))

        assert analyze["columns"] == columns
        assert analyze["row_count"] == row_count
        assert "header_note" not in analyze
        assert info["csv_columns"] == columns
        assert info["csv_row_count"] == row_count
        assert "header_note" not in info

    @pytest.mark.parametrize("text", ["a,b\nc,d\ne,f\n", "alpha,3\n"])
    def test_ambiguous_input_keeps_existing_header_behavior(self, text):
        rows, columns, header_note = _read_delimited_rows(text, ",")
        assert header_note is None
        assert columns == text.splitlines()[0].split(",")
        assert len(rows) == len(text.splitlines()) - 1


def _quarterly_sales(quarter_of):
    """Four regions over 2025; West grows the most from Q1 to Q4 (#5024)."""
    revenue = {
        "East": (100, 110, 120, 130),
        "West": (100, 120, 150, 174.1),
        "North": (100, 100, 105, 110),
        "South": (100, 90, 95, 120),
    }
    lines = ["quarter,region,revenue"]
    for region, values in revenue.items():
        for q, value in enumerate(values, 1):
            lines.append(f"{quarter_of(q)},{region},{value}")
    return "\n".join(lines) + "\n"


class TestAnalyzeDataFileDateCells:
    """Date cells are read in the same forms date_range accepts (#5024)."""

    @pytest.mark.parametrize(
        "quarter_of",
        [
            lambda q: f"2025-Q{q}",
            lambda q: f"Q{q} 2025",
            lambda q: f"Q{q}-2025",
            lambda q: f"2025 Q{q}",
            lambda q: f"Q{q}'25",
        ],
        ids=["2025-Q1", "Q1 2025", "Q1-2025", "2025 Q1", "Q1'25"],
    )
    def test_quarter_cells_filter_and_group_by_region(self, tmp_path, quarter_of):
        text = _quarterly_sales(quarter_of)

        q1 = _analyze_csv(tmp_path, text, date_range="2025-Q1", group_by="region")
        q4 = _analyze_csv(tmp_path, text, date_range="2025-Q4", group_by="region")

        assert q1["status"] == q4["status"] == "success", (q1, q4)
        assert q1["row_count"] == q4["row_count"] == 4
        assert "date_rows_unreadable" not in q1
        first = {g["region"]: g["revenue_total"] for g in q1["group_by_results"]}
        last = {g["region"]: g["revenue_total"] for g in q4["group_by_results"]}
        growth = {r: last[r] / first[r] - 1 for r in first}
        assert max(growth, key=growth.get) == "West"
        assert round(growth["West"] * 100, 1) == 74.1

    def test_a_quarter_cell_needs_its_whole_quarter_in_range(self, tmp_path):
        text = _quarterly_sales(lambda q: f"2025-Q{q}")

        assert _analyze_csv(tmp_path, text, date_range="2025")["row_count"] == 16
        h1 = _analyze_csv(tmp_path, text, date_range="2025-01 to 2025-06")
        assert h1["row_count"] == 8
        assert _analyze_csv(tmp_path, text, date_range="2025-02")["row_count"] == 0

    @pytest.mark.parametrize(
        "cells",
        [
            ("2025-01-10", "2025-02-14", "2025-04-01"),
            ("01/10/2025", "02/14/2025", "04/01/2025"),
            ("Jan 10, 2025", "Feb 14, 2025", "Apr 1, 2025"),
            ("2025-01-10 09:30:00", "2025-02-14 17:00:00", "2025-04-01 08:00:00"),
            ("2025-01", "2025-02", "2025-04"),
        ],
    )
    def test_regular_dates_still_filter(self, tmp_path, cells):
        rows = "".join(f'"{c}",{n}\n' for c, n in zip(cells, (100, 200, 400)))

        result = _analyze_csv(tmp_path, "date,amount\n" + rows, date_range="2025-Q1")

        assert result["status"] == "success", result
        assert result["row_count"] == 2
        assert result["summary"]["amount"]["sum"] == 300

    def test_year_cells_and_numeric_columns_are_unchanged(self, tmp_path):
        text = "year,units,price\n2024,3,1.5\n2025,4,2.25\n2025,5,-1\n"

        result = _analyze_csv(tmp_path, text, date_range="2025")

        assert result["row_count"] == 2
        assert result["summary"]["units"]["sum"] == 9
        assert result["summary"]["price"]["sum"] == 1.25

    def test_cells_that_are_not_dates_are_an_error_not_zero_rows(self, tmp_path):
        text = "quarter,revenue\nQ1,100\nQ2,200\n"

        result = _analyze_csv(tmp_path, text, date_range="2025-Q1")

        assert result["status"] == "error"
        assert result["has_errors"] is True
        assert "'Q1'" in result["error"]
        assert "group_by='quarter'" in result["error"]

    def test_unreadable_cells_are_counted_not_dropped_silently(self, tmp_path):
        text = "date,amount\n2025-01-10,100\nsoon,50\n2025-04-01,400\n"

        result = _analyze_csv(tmp_path, text, date_range="2025-Q1")

        assert result["row_count"] == 1
        assert result["date_rows_unreadable"] == 1


class TestDataSummaryTotalsPerGroup:
    """A summary of categorical data holds per-category totals, or says how to get them.

    Asked which region earned most, a local model read the summary's
    whole-file sum six times and then made up a regional figure.
    """

    CSV = "region,product,revenue\n" "East,A,100\nEast,B,250\nWest,A,90\nNorth,B,40\n"

    def test_summary_holds_each_groups_totals(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "sales.csv"
        data.write_text(self.CSV, encoding="utf-8")

        result = tools["analyze_data_file"](str(data))

        assert result["per_group_totals"] == {
            "region": {
                "East": {"revenue": 350.0},
                "West": {"revenue": 90.0},
                "North": {"revenue": 40.0},
            },
            "product": {"A": {"revenue": 190.0}, "B": {"revenue": 290.0}},
        }
        assert "per_group_totals_not_computed" not in result

    def test_a_blank_group_and_an_unreadable_number(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "gaps.csv"
        data.write_text(
            "region,revenue\nEast,100\n,50\nWest,7\nEast,1\nEast,2\nWest,3\nWest,\n",
            encoding="utf-8",
        )

        totals = tools["analyze_data_file"](str(data))["per_group_totals"]["region"]

        assert totals == {
            "East": {"revenue": 103.0},
            "(empty)": {"revenue": 50.0},
            "West": {"revenue": 10.0},
        }

    def test_false_is_a_group_of_its_own(self, sandboxed_read_tools):
        openpyxl = pytest.importorskip("openpyxl")
        tools, safe_dir, _ = sandboxed_read_tools
        book = openpyxl.Workbook()
        for row in (
            ["paid", "amount", "batch"],
            [True, 100, 0],
            [False, 30, "west"],
            [False, 5, "east"],
            [None, 7, None],
        ):
            book.active.append(row)
        book.save(safe_dir / "bills.xlsx")
        book.close()

        result = tools["analyze_data_file"](str(safe_dir / "bills.xlsx"))

        assert result["per_group_totals"]["paid"] == {
            "True": {"amount": 100.0},
            "False": {"amount": 35.0},
            "(empty)": {"amount": 7.0},
        }
        assert result["per_group_totals"]["batch"]["0"] == {"amount": 100.0}
        assert result["per_group_totals"]["batch"]["(empty)"] == {"amount": 7.0}

        grouped = tools["analyze_data_file"](
            str(safe_dir / "bills.xlsx"), group_by="paid"
        )
        assert {
            row["paid"]: row["amount_total"] for row in grouped["group_by_results"]
        } == {
            key: entry["amount"]
            for key, entry in result["per_group_totals"]["paid"].items()
        }

    def test_no_saved_numbers_do_not_add_up_to_zero(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "totals.csv"
        data.write_text(
            "region,revenue,units\nEast,10,1\nEast,,2\nWest,,0\nSouth,0,\n",
            encoding="utf-8",
        )

        groups = tools["analyze_data_file"](str(data))["per_group_totals"]["region"]

        assert groups["East"] == {"revenue": 10.0, "units": 3.0}
        assert groups["West"] == {"revenue": None, "units": 0.0}
        assert groups["South"] == {"revenue": 0.0, "units": None}

    def test_a_wide_table_names_the_columns_to_group_by(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "wide.csv"
        months = [f"m{i}" for i in range(12)]
        lines = ["shop," + ",".join(months)]
        lines += [f"shop {i % 8}," + ",".join(["5"] * 12) for i in range(40)]
        data.write_text("\n".join(lines) + "\n", encoding="utf-8")

        result = tools["analyze_data_file"](str(data))

        hint = result["per_group_totals_not_computed"]
        assert "group_by" in hint and "'shop'" in hint
        assert "per_group_totals" not in result

    def test_a_grouped_call_carries_no_hint(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "sales.csv"
        data.write_text(self.CSV, encoding="utf-8")

        result = tools["analyze_data_file"](str(data), group_by="region")

        assert "per_group_totals" not in result
        assert result["group_by_results"][0]["region"] == "East"
        assert result["group_by_results"][0]["revenue_total"] == 350.0

    def test_numbers_only_carry_no_hint(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "nums.csv"
        data.write_text("a,b\n1,2\n3,4\n", encoding="utf-8")

        assert "per_group_totals" not in tools["analyze_data_file"](str(data))


class TestColumnNamesInAnyCase:
    """A column named in another case still matches.

    Gemma asked for group_by="Region" and columns="Region, Revenue" on a file
    whose header is lowercase, got "None of the requested columns found", and
    spent a turn retrying.
    """

    CSV = "region,product,revenue\n" "East,A,100\nEast,B,250\nWest,A,90\n"

    def test_group_by_and_columns_ignore_case(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "sales.csv"
        data.write_text(self.CSV, encoding="utf-8")

        result = tools["analyze_data_file"](
            str(data), columns="Region, Revenue", group_by="Region"
        )

        assert result.get("status") != "error", result
        assert "group_by_error" not in result
        assert result["group_by_results"][0]["region"] == "East"
        assert result["group_by_results"][0]["revenue_total"] == 350.0

    def test_a_name_that_matches_two_columns_is_not_guessed(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "dup.csv"
        data.write_text("Region,region,revenue\nA,a,1\n", encoding="utf-8")

        result = tools["analyze_data_file"](str(data), group_by="REGION")

        assert "not found" in result["group_by_error"]


class TestSpreadsheetHeaderBelowATitle:
    """A sheet's header is found below its title and note rows.

    department_budget_2024.xlsx opens with a title, a note and a blank row;
    taking row 0 as the header named the columns Column_1..Column_4, and a
    local model made up four of the six departments' budgets.
    """

    def _sheet(self, path, rows):
        openpyxl = pytest.importorskip("openpyxl")
        wb = openpyxl.Workbook()
        ws = wb.active
        for row in rows:
            ws.append(list(row))
        wb.save(path)

    def test_the_table_header_is_found_below_the_title(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        path = safe_dir / "budget.xlsx"
        self._sheet(
            path,
            [
                ("Meridian — FY2024 Budget vs Actual by Department", None, None),
                ("Currency: USD", None, None),
                (None, None, None),
                ("Department", "FY2024 Budget", "FY2024 Actual"),
                ("Engineering", 22000000, 22260000),
                ("Operations", 8000000, 7994000),
                (None, None, None),
                ("Note: Operations came in under budget.", None, None),
            ],
        )

        result = tools["analyze_data_file"](str(path), group_by="Department")

        assert result["columns"] == ["Department", "FY2024 Budget", "FY2024 Actual"]
        totals = {
            r["Department"]: r["FY2024 Budget_total"]
            for r in result["group_by_results"]
        }
        assert totals["Engineering"] == 22000000.0
        assert totals["Operations"] == 8000000.0

    def test_a_sheet_that_starts_with_its_header_is_unchanged(
        self, sandboxed_read_tools
    ):
        tools, safe_dir, _ = sandboxed_read_tools
        path = safe_dir / "plain.xlsx"
        self._sheet(path, [("region", "revenue"), ("East", 100), ("West", 50)])

        result = tools["analyze_data_file"](str(path))

        assert result["columns"] == ["region", "revenue"]
        assert result["row_count"] == 2

    def test_a_narrower_text_header_keeps_its_first_data_row(
        self, sandboxed_read_tools
    ):
        """A header with an unused trailing column must not look like a title.

        The header row here (2 filled cells) is narrower than the data rows
        below it (3 filled cells, all text). Without a guard for an
        already-header-shaped row 0, the width-matching search picks the first
        data row as the header instead, silently dropping it from the results.
        """
        tools, safe_dir, _ = sandboxed_read_tools
        path = safe_dir / "contacts.xlsx"
        self._sheet(
            path,
            [
                ("Name", "Email", None),
                ("Alice", "a@x.com", "VIP"),
                ("Bob", "b@x.com", "VIP"),
            ],
        )

        result = tools["analyze_data_file"](str(path))

        assert result["columns"] == ["Name", "Email", "Column_2"]
        assert result["row_count"] == 2


class TestCellsWithoutANumber:
    """A cell like "N/A" in a numeric column is left out, not counted as 0."""

    @pytest.mark.parametrize("missing", ["N/A", "NaN", "-"])
    def test_summary_leaves_them_out(self, sandboxed_read_tools, missing):
        tools, safe_dir, _ = sandboxed_read_tools
        path = safe_dir / "scores.csv"
        path.write_text(f"name,score\na,10\nb,20\nc,30\nd,{missing}\n")

        score = tools["analyze_data_file"](str(path))["summary"]["score"]

        assert (score["min"], score["mean"], score["median"]) == (10.0, 20.0, 20.0)
        assert score["sum"] == 60.0
        assert score["count"] == 3
        assert score["cells_without_number"] == 1

    @pytest.mark.parametrize("missing", ["N/A", "NaN"])
    def test_averages_and_totals_leave_them_out(self, sandboxed_read_tools, missing):
        tools, safe_dir, _ = sandboxed_read_tools
        path = safe_dir / "sales.csv"
        path.write_text(
            "date,region,amount\n2025-01-01,N,10\n2025-01-02,N,20\n"
            f"2025-01-03,S,30\n2025-01-04,S,{missing}\n"
        )

        result = tools["analyze_data_file"](
            str(path), analysis_type="full", group_by="region"
        )

        assert result["spending_analysis"]["avg_transaction"] == 20.0
        assert result["spending_analysis"]["total_transactions"] == 3
        assert result["trends_analysis"]["monthly"] == [
            {"period": "2025-01", "total": 60.0, "count": 3, "average": 20.0}
        ]
        totals = {r["region"]: r["amount_total"] for r in result["group_by_results"]}
        assert totals == {"N": 30.0, "S": 30.0}

    def test_a_column_of_numbers_says_nothing_extra(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        path = safe_dir / "full.csv"
        path.write_text("name,score\na,0\nb,(5)\nc,\n")

        score = tools["analyze_data_file"](str(path))["summary"]["score"]

        assert (score["min"], score["max"], score["count"]) == (-5.0, 0.0, 2)
        assert "cells_without_number" not in score


class TestMultiSheetWorkbook:
    """Every sheet of a workbook is reachable, and the result says which was read.

    analyze_data_file read only the active sheet and never said others existed,
    so asked for total assets in a workbook whose second sheet is a balance
    sheet, the agent told the user the file had no balance sheet.
    """

    @pytest.fixture
    def workbook(self, sandboxed_read_tools):
        openpyxl = pytest.importorskip("openpyxl")
        tools, safe_dir, _ = sandboxed_read_tools
        wb = openpyxl.Workbook()
        income = wb.active
        income.title = "Income Statement"
        for row in (("Period", "Revenue"), ("Q1", 100), ("Q2", 120)):
            income.append(list(row))
        balance = wb.create_sheet("Balance Sheet")
        for row in (("Item", "Amount"), ("Total Assets", 186010000)):
            balance.append(list(row))
        path = safe_dir / "financials.xlsx"
        wb.save(path)
        return tools, path

    def test_the_result_names_every_sheet(self, workbook):
        tools, path = workbook

        result = tools["analyze_data_file"](str(path))

        assert result["sheet"] == "Income Statement"
        assert result["sheets"] == ["Income Statement", "Balance Sheet"]
        assert "'Balance Sheet'" in result["other_sheets_note"]
        assert result["columns"] == ["Period", "Revenue"]

    def test_a_named_sheet_is_read(self, workbook):
        tools, path = workbook

        result = tools["analyze_data_file"](str(path), sheet="balance sheet")

        assert result["sheet"] == "Balance Sheet"
        assert result["columns"] == ["Item", "Amount"]
        assert result["row_count"] == 1

    def test_an_unknown_sheet_is_an_error_naming_the_real_ones(self, workbook):
        tools, path = workbook

        result = tools["analyze_data_file"](str(path), sheet="Cash Flow")

        assert result["status"] == "error"
        assert "Income Statement" in result["error"]
        assert "Balance Sheet" in result["error"]

    def test_a_one_sheet_workbook_has_no_note(self, sandboxed_read_tools):
        openpyxl = pytest.importorskip("openpyxl")
        tools, safe_dir, _ = sandboxed_read_tools
        wb = openpyxl.Workbook()
        wb.active.append(["region", "revenue"])
        wb.active.append(["East", 1])
        path = safe_dir / "one.xlsx"
        wb.save(path)

        result = tools["analyze_data_file"](str(path))

        assert result["sheets"] == ["Sheet"]
        assert "other_sheets_note" not in result

    def test_csv_results_carry_no_sheet_fields(self, sandboxed_read_tools):
        tools, safe_dir, _ = sandboxed_read_tools
        data = safe_dir / "plain.csv"
        data.write_text("a,b\n1,2\n", encoding="utf-8")

        result = tools["analyze_data_file"](str(data))

        assert "sheets" not in result and "sheet" not in result


def test_browse_directory_status_counts_read_naturally(tmp_path):
    _StubMixin().register_file_search_tools()
    browse = _TOOL_REGISTRY["browse_directory"]["function"]
    (tmp_path / "only").mkdir()
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    (tmp_path / "data.csv").write_text("x", encoding="utf-8")
    result = browse(str(tmp_path))
    assert result["status"] == "success", result
    assert result["display_message"].endswith("(1 folder, 2 files)")
    assert result["display_message"].startswith("Listing 3 items in ")


_SECRET = "ghp_SECRETTOKEN_12345"


def _guarded_search(root, pattern, directory=None, **kwargs):
    """Content search on a mixin sandboxed to *root*, as a real agent runs it."""
    from unittest.mock import patch

    from gaia.security import PathValidator

    inst = _StubMixin()
    inst.path_validator = PathValidator(allowed_paths=[str(root)])
    with patch.dict(_TOOL_REGISTRY, clear=True):
        inst.register_file_search_tools()
        return _TOOL_REGISTRY["search_file_content"]["function"](
            pattern, directory=str(directory or root), **kwargs
        )


def _hit_names(result):
    return sorted(Path(m["file"]).name for m in result["matches"])


def _symlink_or_skip(link, target):
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not permitted on this host")


@pytest.fixture
def no_prompt(monkeypatch):
    from gaia import security as _security

    monkeypatch.setattr(_security, "_is_interactive", lambda: False)


class TestContentSearchNeverReadsSecrets:
    """Grep refuses every file read_file refuses, before opening a byte."""

    @pytest.mark.parametrize(
        "name",
        [
            ".env",
            ".ENV",
            ".Env.Local",
            "id_rsa",
            "ID_RSA",
            "server.pem",
            "TLS.KEY",
            "credentials.json",
            ".npmrc",
        ],
    )
    def test_secret_contents_never_returned_and_counted(
        self, tmp_path, no_prompt, name
    ):
        (tmp_path / name).write_text(f"TOKEN={_SECRET}\n", encoding="utf-8")
        (tmp_path / "ok.txt").write_text("TOKEN=public\n", encoding="utf-8")
        result = _guarded_search(tmp_path, "TOKEN")
        assert result["status"] == "success"
        assert _SECRET not in str(result)
        assert _hit_names(result) == ["ok.txt"]
        assert result["files_skipped_protected"] == 1
        assert "credentials or keys" in result["message"]

    def test_secret_is_never_opened_even_by_the_binary_sniff(
        self, tmp_path, no_prompt, monkeypatch
    ):
        import builtins

        (tmp_path / "id_rsa").write_text(_SECRET, encoding="utf-8")
        (tmp_path / "ok.go").write_text("TOKEN\n", encoding="utf-8")
        opened = []
        real_open = builtins.open

        def spy(file, *args, **kwargs):
            opened.append(Path(str(file)).name)
            return real_open(file, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", spy)
        # "$14.2M" compiles but misses, so the plain-text retry walks again.
        _guarded_search(tmp_path, "$14.2M")
        assert "id_rsa" not in opened and "ok.go" in opened

    def test_regex_miss_retry_counts_a_secret_once(self, tmp_path, no_prompt):
        (tmp_path / ".env").write_text("price $14.2M\n", encoding="utf-8")
        result = _guarded_search(tmp_path, "$14.2M")
        assert result["matches"] == []
        assert result["files_skipped_protected"] == 1

    def test_file_pattern_aimed_at_a_secret_is_still_blocked(self, tmp_path, no_prompt):
        (tmp_path / "server.pem").write_text(_SECRET, encoding="utf-8")
        result = _guarded_search(tmp_path, "ghp", file_pattern="*.pem")
        assert result["matches"] == [] and _SECRET not in str(result)
        assert result["files_skipped_protected"] == 1

    def test_secret_nested_deep_is_blocked(self, tmp_path, no_prompt):
        deep = tmp_path / "a" / "b" / "c"
        deep.mkdir(parents=True)
        (deep / "credentials.json").write_text(f'{{"k": "{_SECRET}"}}')
        result = _guarded_search(tmp_path, "ghp")
        assert _SECRET not in str(result)
        assert result["files_skipped_protected"] == 1

    @pytest.mark.parametrize("name", [".env", ".ENV", "id_rsa"])
    def test_a_secret_passed_as_the_path_is_refused(self, tmp_path, no_prompt, name):
        (tmp_path / name).write_text(_SECRET, encoding="utf-8")
        result = _guarded_search(tmp_path, "ghp", tmp_path / name)
        assert result["status"] == "error" and _SECRET not in str(result)

    def test_innocent_name_linked_to_a_secret_is_blocked(self, tmp_path, no_prompt):
        (tmp_path / "id_rsa").write_text(_SECRET, encoding="utf-8")
        _symlink_or_skip(tmp_path / "notes.txt", tmp_path / "id_rsa")
        result = _guarded_search(tmp_path, "ghp")
        assert _SECRET not in str(result)
        assert result["files_skipped_protected"] == 2

    def test_a_link_to_a_secret_passed_as_the_path_is_refused(
        self, tmp_path, no_prompt
    ):
        (tmp_path / "id_rsa").write_text(_SECRET, encoding="utf-8")
        _symlink_or_skip(tmp_path / "notes.txt", tmp_path / "id_rsa")
        result = _guarded_search(tmp_path, "ghp", tmp_path / "notes.txt")
        assert _SECRET not in str(result)
        assert result.get("matches", []) == []

    def test_link_out_of_the_sandbox_is_blocked(self, tmp_path, no_prompt):
        root = tmp_path / "root"
        root.mkdir()
        outside = tmp_path / "outside.txt"
        outside.write_text(_SECRET, encoding="utf-8")
        _symlink_or_skip(root / "inside.txt", outside)
        result = _guarded_search(root, "ghp")
        assert _SECRET not in str(result)
        assert result["files_skipped_protected"] == 1

    def test_lookalike_names_are_still_searched(self, tmp_path, no_prompt):
        """The gate is the read gate, not a broader guess."""
        for name in (".env.example", "id_rsa.pub.md", "credentials.md"):
            (tmp_path / name).write_text("needle\n", encoding="utf-8")
        result = _guarded_search(tmp_path, "needle")
        assert "files_skipped_protected" not in result
        assert len(result["matches"]) == 3


class TestContentSearchFilePathAndText:
    def test_utf16_text_with_an_unlisted_extension_is_searched(self, tmp_path):
        (tmp_path / "a.ts").write_bytes("needle\n".encode("utf-16"))
        (tmp_path / "b.go").write_bytes("needle\n".encode("utf-32"))
        assert _hit_names(_guarded_search(tmp_path, "needle")) == ["a.ts", "b.go"]

    def test_a_utf16_bom_does_not_launder_binary(self, tmp_path):
        (tmp_path / "fake.ts").write_bytes(
            "needle".encode("utf-16") + bytes(2) + "x".encode("utf-16-le")
        )
        assert _guarded_search(tmp_path, "needle")["matches"] == []

    def test_a_file_path_ignores_the_entry_budget(self, tmp_path, monkeypatch):
        from gaia.agents.tools import search_scope

        target = tmp_path / "one.txt"
        target.write_text("needle\n", encoding="utf-8")
        monkeypatch.setattr(search_scope, "SEARCH_ENTRY_BUDGET", 0)
        result = _guarded_search(tmp_path, "needle", target)
        assert _hit_names(result) == ["one.txt"]
        assert "truncated" not in result

    def test_an_empty_file_path_reports_no_matches(self, tmp_path):
        target = tmp_path / "empty.txt"
        target.write_text("", encoding="utf-8")
        result = _guarded_search(tmp_path, "needle", target)
        assert result["status"] == "success" and result["files_searched"] == 1
        assert result["matches"] == []

    def test_entry_budget_of_one_stops_and_says_so(self, tmp_path, monkeypatch):
        from gaia.agents.tools import search_scope

        for i in range(5):
            (tmp_path / f"f{i}.txt").write_text("other\n", encoding="utf-8")
        monkeypatch.setattr(search_scope, "SEARCH_ENTRY_BUDGET", 1)
        result = _guarded_search(tmp_path, "needle")
        assert result["status"] == "success" and result["truncated"] is True
        assert result["files_searched"] < 5


def _analyze_breakdowns(tmp_path, text):
    f = tmp_path / "ledger.csv"
    f.write_text(text, encoding="utf-8")
    _StubMixin().register_file_search_tools()
    return _TOOL_REGISTRY["analyze_data_file"]["function"](str(f), analysis_type="full")


class TestAnalyzeDataFileBreakdownPeriods:
    """Quarter cells are reported by quarter, never filed under a month (#7127)."""

    def test_quarter_cells_go_to_their_quarter(self, tmp_path):
        result = _analyze_breakdowns(
            tmp_path, "Date,Amount\nQ3 2025,-10\n2025-Q1,-5\nQ1'25,-2\n"
        )

        spending = result["spending_analysis"]
        trends = result["trends_analysis"]
        assert "monthly_breakdown" not in spending
        assert spending["quarterly_breakdown"] == [
            {"quarter": "2025-Q1", "net": -7, "spending": 7, "income": 0},
            {"quarter": "2025-Q3", "net": -10, "spending": 10, "income": 0},
        ]
        assert "monthly" not in trends and "weekly" not in trends
        assert [(q["period"], q["total"]) for q in trends["quarterly"]] == [
            ("2025-Q1", -7),
            ("2025-Q3", -10),
        ]
        assert "date_rows_unplaced" not in spending
        assert "date_rows_unplaced" not in trends

    def test_dates_and_quarters_are_kept_apart(self, tmp_path):
        result = _analyze_breakdowns(
            tmp_path, "Date,Amount\n2025-03-15,-4\n2025-03-20,6\nQ1 2025,-1\n"
        )

        spending = result["spending_analysis"]
        assert spending["monthly_breakdown"] == [
            {"month": "2025-03", "net": 2, "spending": 4, "income": 6}
        ]
        assert [q["quarter"] for q in spending["quarterly_breakdown"]] == ["2025-Q1"]
        assert [m["period"] for m in result["trends_analysis"]["monthly"]] == [
            "2025-03"
        ]

    def test_unplaceable_dates_are_counted(self, tmp_path):
        result = _analyze_breakdowns(
            tmp_path, "Date,Amount\n2025-01-10,-3\nsoon,-1\n,-2\nQ2,-8\n"
        )

        spending = result["spending_analysis"]
        assert spending["monthly_breakdown"] == [
            {"month": "2025-01", "net": -3, "spending": 3, "income": 0}
        ]
        assert "quarterly_breakdown" not in spending
        assert spending["date_rows_unplaced"] == 3
        assert result["trends_analysis"]["date_rows_unplaced"] == 3

    @pytest.mark.parametrize(
        "cell",
        [
            "Quarter 3 2025",
            "Qtr 3 2025",
            "Qtr. 3 2025",
            "3Q 2025",
            "3Q2025",
            "3Q25",
            "3Q'25",
            "Q3/2025",
            "2025/Q3",
            "third quarter 2025",
        ],
    )
    def test_quarter_spellings_go_to_their_quarter(self, tmp_path, cell):
        result = _analyze_breakdowns(tmp_path, f"Date,Amount\n{cell},-10\n")

        spending = result["spending_analysis"]
        assert "monthly_breakdown" not in spending
        assert spending["quarterly_breakdown"] == [
            {"quarter": "2025-Q3", "net": -10, "spending": 10, "income": 0}
        ]
        assert [q["period"] for q in result["trends_analysis"]["quarterly"]] == [
            "2025-Q3"
        ]

    @pytest.mark.parametrize("cell", ["Q3 FY25", "FY25 Q3", "Q3 25", "3Q", "2025"])
    def test_ambiguous_periods_are_counted_not_misplaced(self, tmp_path, cell):
        result = _analyze_breakdowns(
            tmp_path, f"Date,Amount\n2025-01-10,-3\n{cell},-10\n"
        )

        spending = result["spending_analysis"]
        assert spending["monthly_breakdown"] == [
            {"month": "2025-01", "net": -3, "spending": 3, "income": 0}
        ]
        assert "quarterly_breakdown" not in spending
        assert spending["date_rows_unplaced"] == 1
        assert result["trends_analysis"]["date_rows_unplaced"] == 1

    def test_a_month_cell_has_no_week(self, tmp_path):
        result = _analyze_breakdowns(tmp_path, "Date,Amount\n2025-03,-4\n")

        trends = result["trends_analysis"]
        assert [m["period"] for m in trends["monthly"]] == ["2025-03"]
        assert "weekly" not in trends
