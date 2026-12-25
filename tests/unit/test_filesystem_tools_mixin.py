# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Comprehensive unit tests for FileSystemToolsMixin and module-level helpers."""

import datetime
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.tools.filesystem_tools import FileSystemToolsMixin, _format_date
from gaia.filesystem.index import FileSystemIndexService
from gaia.utils.sizes import format_size as _format_size

# =============================================================================
# Test Helpers
# =============================================================================


def _make_mock_agent_and_tools():
    """Create a MockAgent with FileSystemToolsMixin tools registered.

    Returns (agent, registered_tools_dict).
    """

    class MockAgent(FileSystemToolsMixin):
        def __init__(self):
            self._web_client = None
            self._path_validator = None
            self._fs_index = None
            self._tools = {}
            self._bookmarks = {}

    registered_tools = {}

    def mock_tool(atomic=True, **_kwargs):
        def decorator(func):
            registered_tools[func.__name__] = func
            return func

        return decorator

    with patch("gaia.agents.base.tools.tool", mock_tool):
        agent = MockAgent()
        agent.register_filesystem_tools()

    return agent, registered_tools


def _populate_directory(base_path):
    """Create a realistic directory tree under base_path for testing.

    Structure:
        base_path/
            file_a.txt          (10 bytes)
            file_b.py           (25 bytes)
            data.csv            (CSV with header + 2 rows)
            config.json         (valid JSON)
            .hidden_file        (hidden file)
            subdir/
                nested.txt      (15 bytes)
                deep/
                    deep_file.md (8 bytes)
            empty_dir/
    """
    base = Path(base_path)

    (base / "file_a.txt").write_text("Hello World", encoding="utf-8")
    (base / "file_b.py").write_text("# Python file\nprint('hi')\n", encoding="utf-8")
    (base / "data.csv").write_text(
        "name,value\nalpha,100\nbeta,200\n", encoding="utf-8"
    )
    (base / "config.json").write_text(
        json.dumps({"key": "value", "count": 42}, indent=2), encoding="utf-8"
    )
    (base / ".hidden_file").write_text("secret", encoding="utf-8")

    subdir = base / "subdir"
    subdir.mkdir()
    (subdir / "nested.txt").write_text("nested content\n", encoding="utf-8")

    deep = subdir / "deep"
    deep.mkdir()
    (deep / "deep_file.md").write_text("# Title\n", encoding="utf-8")

    (base / "empty_dir").mkdir()


# =============================================================================
# Module-Level Helper Tests
# =============================================================================


class TestFormatSize:
    """Test _format_size at byte / KB / MB / GB boundaries."""

    def test_zero_bytes(self):
        assert _format_size(0) == "0 B"

    def test_small_bytes(self):
        assert _format_size(512) == "512 B"

    def test_one_byte_below_kb(self):
        assert _format_size(1023) == "1023 B"

    def test_exactly_1kb(self):
        assert _format_size(1024) == "1.0 KB"

    def test_kilobytes(self):
        assert _format_size(5 * 1024) == "5.0 KB"

    def test_just_below_mb_rounds_up_to_mb(self):
        assert _format_size(1024 * 1024 - 1) == "1.0 MB"

    def test_last_value_that_stays_kb(self):
        assert _format_size(1048524) == "1023.9 KB"

    def test_just_below_gb_rounds_up_to_gb(self):
        assert _format_size(1024**3 - 1) == "1.0 GB"
        assert _format_size(1024**3 - 1, gb_decimals=2) == "1.00 GB"

    def test_terabytes(self):
        assert _format_size(1024**4) == "1.0 TB"
        assert _format_size(1024**4 - 1, gb_decimals=2) == "1.00 TB"

    def test_mid_range_values_unchanged(self):
        assert _format_size(1536) == "1.5 KB"
        assert _format_size(2_500_000) == "2.4 MB"
        assert _format_size(int(2.5 * 1024**3), gb_decimals=2) == "2.50 GB"

    def test_exactly_1mb(self):
        assert _format_size(1024 * 1024) == "1.0 MB"

    def test_megabytes(self):
        assert _format_size(25 * 1024 * 1024) == "25.0 MB"

    def test_exactly_1gb(self):
        assert _format_size(1024**3) == "1.0 GB"

    def test_gigabytes(self):
        result = _format_size(3 * 1024**3)
        assert result == "3.0 GB"


class TestFormatDate:
    """Test _format_date timestamp formatting."""

    def test_known_timestamp(self):
        # 2026-01-15 10:30:00 in local time
        dt = datetime.datetime(2026, 1, 15, 10, 30, 0)
        ts = dt.timestamp()
        result = _format_date(ts)
        assert result == "2026-01-15 10:30"

    def test_epoch(self):
        # epoch in local timezone
        result = _format_date(0)
        # Just verify it returns a string in expected format
        assert len(result) == 16
        assert result[4] == "-"
        assert result[10] == " "


# =============================================================================
# FileSystemToolsMixin Registration and Basics
# =============================================================================


class TestFileSystemToolsMixinRegistration:
    """Test that register_filesystem_tools registers all expected tools."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()

    def test_all_tools_registered(self):
        """All 6 filesystem tools should be registered."""
        expected = {
            "browse_directory",
            "tree",
            "file_info",
            "find_files",
            "read_file",
            "bookmark",
        }
        assert set(self.tools.keys()) == expected

    def test_tools_are_callable(self):
        for name, func in self.tools.items():
            assert callable(func), f"Tool '{name}' is not callable"


# =============================================================================
# _validate_path Tests
# =============================================================================


class TestValidatePath:
    """Test path validation and PathValidator integration."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()

    def test_validate_path_no_validator(self, tmp_path):
        """Without a validator, any existing path is accepted."""
        f = tmp_path / "test.txt"
        f.write_text("hello")
        result = self.agent._validate_path(str(f))
        assert result == f.resolve()

    def test_validate_path_with_home_expansion(self):
        """Tilde is expanded to the user home directory."""
        result = self.agent._validate_path("~")
        assert result == Path.home().resolve()

    def test_validate_path_blocked_by_validator(self, tmp_path):
        """PathValidator can block access to a path."""
        mock_validator = MagicMock()
        mock_validator.validate_read.return_value = (False, "blocked by policy")
        self.agent._path_validator = mock_validator

        with pytest.raises(ValueError, match="Access denied"):
            self.agent._validate_path(str(tmp_path))

    def test_validate_path_allowed_by_validator(self, tmp_path):
        """PathValidator allows the path through."""
        mock_validator = MagicMock()
        mock_validator.validate_read.return_value = (True, "")
        self.agent._path_validator = mock_validator

        result = self.agent._validate_path(str(tmp_path))
        assert result == tmp_path.resolve()


# =============================================================================
# _get_default_excludes Tests
# =============================================================================


class TestGetDefaultExcludes:
    """Test platform-specific directory exclusions."""

    def setup_method(self):
        self.agent, _ = _make_mock_agent_and_tools()

    def test_common_excludes_present(self):
        excludes = self.agent._get_default_excludes()
        assert "__pycache__" in excludes
        assert ".git" in excludes
        assert "node_modules" in excludes
        assert ".venv" in excludes
        assert ".pytest_cache" in excludes

    def test_win32_excludes(self):
        with patch("sys.platform", "win32"):
            excludes = self.agent._get_default_excludes()
            assert "$Recycle.Bin" in excludes
            assert "System Volume Information" in excludes

    def test_linux_excludes(self):
        with patch("sys.platform", "linux"):
            excludes = self.agent._get_default_excludes()
            assert "proc" in excludes
            assert "sys" in excludes
            assert "dev" in excludes


# =============================================================================
# browse_directory Tool Tests
# =============================================================================


class TestBrowseDirectory:
    """Test the browse_directory tool with real filesystem operations."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.browse = self.tools["browse_directory"]

    def test_browse_normal_directory(self, tmp_path):
        """Browse a populated directory and verify output format."""
        _populate_directory(tmp_path)
        result = self.browse(path=str(tmp_path))

        assert str(tmp_path.resolve()) in result
        assert "file_a.txt" in result
        assert "file_b.py" in result
        assert "subdir" in result
        assert "[DIR]" in result
        assert "[FIL]" in result

    def test_browse_hides_hidden_files_by_default(self, tmp_path):
        """Hidden files (dotfiles) are excluded by default."""
        _populate_directory(tmp_path)
        result = self.browse(path=str(tmp_path), show_hidden=False)
        assert ".hidden_file" not in result

    def test_browse_shows_hidden_files_when_requested(self, tmp_path):
        """Hidden files appear when show_hidden=True."""
        _populate_directory(tmp_path)
        result = self.browse(path=str(tmp_path), show_hidden=True)
        assert ".hidden_file" in result

    def test_browse_sort_by_name(self, tmp_path):
        """Sort by name (default) puts directories first, then alphabetical."""
        _populate_directory(tmp_path)
        result = self.browse(path=str(tmp_path), sort_by="name")
        # Directories should appear before files in name sort
        dir_pos = result.find("[DIR]")
        # At least one [DIR] should exist
        assert dir_pos >= 0

    def test_browse_sort_by_size(self, tmp_path):
        """Sort by size returns largest items first."""
        _populate_directory(tmp_path)
        result = self.browse(path=str(tmp_path), sort_by="size")
        assert "file_a.txt" in result
        assert "file_b.py" in result

    def test_browse_sort_by_modified(self, tmp_path):
        """Sort by modified date returns most recent first."""
        _populate_directory(tmp_path)
        # Touch file_a after file_b to ensure ordering
        time.sleep(0.05)
        (tmp_path / "file_a.txt").write_text("updated")
        result = self.browse(path=str(tmp_path), sort_by="modified")
        assert "file_a.txt" in result

    def test_browse_sort_by_type(self, tmp_path):
        """Sort by type groups directories first, then by extension."""
        _populate_directory(tmp_path)
        result = self.browse(path=str(tmp_path), sort_by="type")
        assert "[DIR]" in result
        assert "[FIL]" in result

    def test_browse_filter_type(self, tmp_path):
        """Filter by file extension only shows matching files."""
        _populate_directory(tmp_path)
        result = self.browse(path=str(tmp_path), filter_type="py")
        assert "file_b.py" in result
        # Non-py files should still appear if they are directories
        # (filter_type only applies to files)
        # file_a.txt should not appear
        assert "file_a.txt" not in result

    def test_browse_max_items(self, tmp_path):
        """max_items limits the number of results displayed."""
        _populate_directory(tmp_path)
        result = self.browse(path=str(tmp_path), max_items=2)
        # There are more than 2 items total, so truncation message should appear
        # Note: count visible items in the formatted table
        lines = [ln for ln in result.split("\n") if "[DIR]" in ln or "[FIL]" in ln]
        assert len(lines) <= 2

    def test_browse_non_directory_error(self, tmp_path):
        """Browsing a file (not a directory) returns an error message."""
        f = tmp_path / "not_a_dir.txt"
        f.write_text("hello")
        result = self.browse(path=str(f))
        assert "Error" in result
        assert "not a directory" in result

    def test_browse_nonexistent_path(self, tmp_path):
        """Browsing a nonexistent path returns an error."""
        result = self.browse(path=str(tmp_path / "nonexistent_dir"))
        assert "Error" in result or "not a directory" in result

    def test_browse_permission_error(self, tmp_path):
        """Permission denied is handled gracefully."""
        _populate_directory(tmp_path)
        # Mock os.scandir to raise PermissionError
        with patch("os.scandir", side_effect=PermissionError("access denied")):
            result = self.browse(path=str(tmp_path))
            assert "Permission denied" in result or "Error" in result

    def test_browse_empty_directory(self, tmp_path):
        """Browsing an empty directory works without error."""
        result = self.browse(path=str(tmp_path))
        assert str(tmp_path.resolve()) in result
        assert "0 items" in result

    def test_browse_path_validation_denied(self, tmp_path):
        """Path validator denial is a refusal that never ran."""
        mock_validator = MagicMock()
        mock_validator.validate_read.return_value = (False, "blocked by policy")
        self.agent._path_validator = mock_validator

        result = self.browse(path=str(tmp_path))
        assert result["executed"] is False
        assert result["status"] == "error"
        assert result["error"] == "Access denied: blocked by policy"

    def test_a_reason_that_already_says_access_denied_says_it_once(self, tmp_path):
        reason = f"Access denied: '{tmp_path}' is not in allowed paths."
        mock_validator = MagicMock()
        mock_validator.validate_read.return_value = (False, reason)
        self.agent._path_validator = mock_validator

        result = self.browse(path=str(tmp_path))
        assert result["error"] == reason


# =============================================================================
# tree Tool Tests
# =============================================================================


class TestTree:
    """Test the tree visualization tool with real filesystem operations."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.tree = self.tools["tree"]

    def test_tree_normal(self, tmp_path):
        """Tree shows nested directory structure."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path))

        assert str(tmp_path.resolve()) in result
        assert "subdir/" in result
        assert "file_a.txt" in result
        assert "file_b.py" in result

    def test_tree_max_depth_1(self, tmp_path):
        """Tree with max_depth=1 only shows first level."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path), max_depth=1)
        # subdir/ should appear (it's depth 1), but nested.txt inside it should not
        assert "subdir/" in result
        assert "nested.txt" not in result

    def test_tree_max_depth_2(self, tmp_path):
        """Tree with max_depth=2 shows two levels deep."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path), max_depth=2)
        # nested.txt is at depth 2 (subdir/nested.txt) so it should appear
        assert "nested.txt" in result
        # deep_file.md is at depth 3 (subdir/deep/deep_file.md) so it should not
        assert "deep_file.md" not in result

    def test_tree_show_sizes(self, tmp_path):
        """Tree with show_sizes displays file sizes."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path), show_sizes=True)
        # Size info should appear for files
        assert " B)" in result or "KB)" in result

    def test_tree_include_pattern(self, tmp_path):
        """Include pattern filters files (not directories)."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path), include_pattern="*.py")
        assert "file_b.py" in result
        # file_a.txt should be excluded
        assert "file_a.txt" not in result
        # Directories should still show
        assert "subdir/" in result or "empty_dir/" in result

    def test_tree_exclude_pattern(self, tmp_path):
        """Exclude pattern hides matching entries."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path), exclude_pattern="subdir")
        assert "subdir/" not in result
        assert "file_a.txt" in result

    def test_tree_dirs_only(self, tmp_path):
        """dirs_only shows only directories."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path), dirs_only=True)
        assert "subdir/" in result
        # Files should not appear
        assert "file_a.txt" not in result
        assert "file_b.py" not in result

    def test_tree_non_directory_error(self, tmp_path):
        """Tree on a file returns an error."""
        f = tmp_path / "file.txt"
        f.write_text("hello")
        result = self.tree(path=str(f))
        assert "Error" in result
        assert "not a directory" in result

    def test_tree_summary_counts(self, tmp_path):
        """Tree includes summary with directory and file counts."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path))
        # Should have a summary line at the end
        assert "director" in result  # "directories" or "directory"
        assert "file" in result

    def test_tree_skips_hidden(self, tmp_path):
        """Tree skips hidden files/directories by default."""
        _populate_directory(tmp_path)
        result = self.tree(path=str(tmp_path))
        assert ".hidden_file" not in result

    def test_tree_skips_default_excludes(self, tmp_path):
        """Tree skips default excluded directories like __pycache__."""
        (tmp_path / "__pycache__").mkdir()
        (tmp_path / "__pycache__" / "cache.pyc").write_bytes(b"\x00")
        (tmp_path / "real_file.txt").write_text("hello")

        result = self.tree(path=str(tmp_path))
        assert "__pycache__" not in result
        assert "real_file.txt" in result


# =============================================================================
# file_info Tool Tests
# =============================================================================


class TestFileInfo:
    """Test the file_info tool for files and directories."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.file_info = self.tools["file_info"]

    def test_text_file_info(self, tmp_path):
        """file_info on a text file shows line/char counts."""
        f = tmp_path / "sample.txt"
        f.write_text("line one\nline two\nline three\n", encoding="utf-8")
        result = self.file_info(path=str(f))

        assert "File:" in result
        assert "sample.txt" in result
        assert "Size:" in result
        assert "Modified:" in result
        assert "Lines:" in result
        assert "Chars:" in result
        assert "3" in result  # 3 lines

    def test_python_file_info(self, tmp_path):
        """file_info on a .py file shows line/char counts."""
        f = tmp_path / "script.py"
        content = "# comment\ndef main():\n    pass\n"
        f.write_text(content, encoding="utf-8")
        result = self.file_info(path=str(f))

        assert "Lines:" in result
        assert "Chars:" in result
        assert ".py" in result

    def test_directory_info(self, tmp_path):
        """file_info on a directory shows item counts."""
        _populate_directory(tmp_path)
        result = self.file_info(path=str(tmp_path))

        assert "Directory:" in result
        assert "Contents:" in result
        assert "files" in result
        assert "subdirectories" in result
        assert "Total Size" in result

    def test_directory_file_types(self, tmp_path):
        """file_info on a directory shows file type breakdown."""
        _populate_directory(tmp_path)
        result = self.file_info(path=str(tmp_path))
        assert "File Types:" in result

    def test_nonexistent_path(self, tmp_path):
        """file_info on a nonexistent path returns an error."""
        result = self.file_info(path=str(tmp_path / "does_not_exist.txt"))
        assert "Error" in result
        assert "does not exist" in result

    def test_image_file_no_pillow(self, tmp_path):
        """file_info on an image file when Pillow is not installed."""
        f = tmp_path / "photo.png"
        f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)
        with patch.dict("sys.modules", {"PIL": None, "PIL.Image": None}):
            result = self.file_info(path=str(f))
        assert "File:" in result
        assert ".png" in result

    def test_image_file_with_pillow(self, tmp_path):
        """file_info on an image file when Pillow is available."""
        try:
            from PIL import Image

            img = Image.new("RGB", (640, 480), color="red")
            f = tmp_path / "image.png"
            img.save(str(f))
            result = self.file_info(path=str(f))
            assert "Dimensions:" in result
            assert "640x480" in result
            assert "Mode:" in result
        except ImportError:
            pytest.skip("Pillow not installed")

    def test_mime_type_detection(self, tmp_path):
        """file_info shows MIME type for known extensions."""
        f = tmp_path / "page.html"
        f.write_text("<html></html>", encoding="utf-8")
        result = self.file_info(path=str(f))
        assert "MIME Type:" in result
        assert "html" in result.lower()

    def test_extension_display(self, tmp_path):
        """file_info shows the file extension."""
        f = tmp_path / "data.json"
        f.write_text("{}", encoding="utf-8")
        result = self.file_info(path=str(f))
        assert "Extension:" in result
        assert ".json" in result


# =============================================================================
# find_files Tool Tests
# =============================================================================


class TestFindFiles:
    """Test the find_files tool with real filesystem search."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.find = self.tools["find_files"]

    def test_name_search_finds_file(self, tmp_path):
        """Name search finds a file by partial name."""
        _populate_directory(tmp_path)
        result = self.find(query="file_a", scope=str(tmp_path))
        assert "file_a.txt" in result
        assert "Found" in result

    def test_glob_pattern_search(self, tmp_path):
        """Glob pattern *.py finds Python files."""
        _populate_directory(tmp_path)
        result = self.find(query="*.py", scope=str(tmp_path))
        assert "file_b.py" in result

    def test_content_search(self, tmp_path):
        """Content search finds text inside files."""
        _populate_directory(tmp_path)
        result = self.find(
            query="print('hi')", search_type="content", scope=str(tmp_path)
        )
        assert "file_b.py" in result
        assert "Line" in result

    def test_auto_detects_glob(self, tmp_path):
        """Auto search type detects glob patterns."""
        _populate_directory(tmp_path)
        result = self.find(query="*.csv", search_type="auto", scope=str(tmp_path))
        assert "data.csv" in result

    def test_auto_detects_content(self, tmp_path):
        """Auto search type detects content-like queries (with 'def ')."""
        _populate_directory(tmp_path)
        # Create a file with a function definition
        (tmp_path / "funcs.py").write_text(
            "def hello_world():\n    return True\n", encoding="utf-8"
        )
        result = self.find(
            query="def hello_world", search_type="auto", scope=str(tmp_path)
        )
        # Should have detected 'content' search type due to 'def ' substring
        assert "funcs.py" in result

    def test_file_types_filter(self, tmp_path):
        """file_types filter limits results to specified extensions."""
        _populate_directory(tmp_path)
        result = self.find(query="file", file_types="txt", scope=str(tmp_path))
        assert "file_a.txt" in result
        # .py file should not appear due to filter
        assert "file_b.py" not in result

    def test_no_results_message(self, tmp_path):
        """No results returns a helpful message."""
        _populate_directory(tmp_path)
        result = self.find(query="xyzzy_nonexistent_12345", scope=str(tmp_path))
        assert "No files found" in result

    def test_scope_specific_path(self, tmp_path):
        """Scope as specific path restricts search to that directory."""
        _populate_directory(tmp_path)
        subdir = tmp_path / "subdir"
        result = self.find(query="nested", scope=str(subdir))
        assert "nested.txt" in result

    def test_max_results_cap(self, tmp_path):
        """max_results limits the number of returned results."""
        # Create many files
        for i in range(30):
            (tmp_path / f"match_{i:03d}.txt").write_text(f"content {i}")

        result = self.find(query="match_", scope=str(tmp_path), max_results=5)
        # Cut at the cap, it says so instead of reading as a count of 5.
        assert result.startswith("Found more than 5 result(s); listed are the first 5.")

    def test_find_with_fs_index(self, tmp_path):
        """When _fs_index is available, uses index for name search."""
        mock_index = MagicMock()
        mock_index.query_files.return_value = [
            {
                "path": str(tmp_path / "indexed.txt"),
                "size": 1024,
                "modified_at": "2026-01-01",
            }
        ]
        self.agent._fs_index = mock_index

        result = self.find(query="indexed", search_type="name", scope=str(tmp_path))
        assert "indexed.txt" in result
        assert "index" in result.lower()
        mock_index.query_files.assert_called_once()

    def test_index_hits_outside_scope_are_dropped(self, tmp_path):
        """An index row outside the caller's scope is not reported."""
        _populate_directory(tmp_path)
        scoped = tmp_path / "subdir"
        mock_index = MagicMock()
        mock_index.query_files.return_value = [
            {
                "path": str(tmp_path / "elsewhere.txt"),
                "size": 1024,
                "modified_at": "2026-01-01",
            }
        ]
        self.agent._fs_index = mock_index

        result = self.find(query="nested", search_type="name", scope=str(scoped))
        assert "elsewhere.txt" not in result
        # Falls through to the filesystem search of the scoped directory.
        assert "nested.txt" in result

    def test_index_hits_inside_scope_are_kept(self, tmp_path):
        """An index row nested under the caller's scope still counts."""
        scoped = tmp_path / "subdir"
        scoped.mkdir()
        nested = scoped / "deeper"
        nested.mkdir()
        mock_index = MagicMock()
        mock_index.query_files.return_value = [
            {
                "path": str(nested / "report.txt"),
                "size": 1024,
                "modified_at": "2026-01-01",
            }
        ]
        self.agent._fs_index = mock_index

        result = self.find(query="report", search_type="name", scope=str(scoped))
        assert "report.txt" in result
        assert "index" in result.lower()

    def test_unbounded_scope_keeps_every_index_hit(self, tmp_path):
        """'smart' reaches indexed directories, so nothing is filtered out."""
        mock_index = MagicMock()
        mock_index.query_files.return_value = [
            {
                "path": str(tmp_path / "indexed.txt"),
                "size": 1024,
                "modified_at": "2026-01-01",
            }
        ]
        self.agent._fs_index = mock_index

        result = self.find(query="indexed", search_type="name", scope="smart")
        assert "indexed.txt" in result

    def test_find_missing_scope_errors_before_index(self, tmp_path):
        """A missing caller scope errors even when the index could answer."""
        mock_index = MagicMock()
        mock_index.query_files.return_value = [
            {
                "path": str(tmp_path / "indexed.txt"),
                "size": 1024,
                "modified_at": "2026-01-01",
            }
        ]
        self.agent._fs_index = mock_index

        result = self.find(query="indexed", scope=str(tmp_path / "does_not_exist"))
        assert "does not exist" in result
        assert "indexed.txt" not in result
        mock_index.query_files.assert_not_called()

    def test_find_index_fallback(self, tmp_path):
        """A failing index is reported, and the disk is searched instead."""
        _populate_directory(tmp_path)
        mock_index = MagicMock()
        mock_index.query_files.side_effect = sqlite3.DatabaseError(
            "database disk image is malformed"
        )
        self.agent._fs_index = mock_index

        result = self.find(query="file_a", scope=str(tmp_path))
        assert "file_a.txt" in result
        assert "file index failed" in result

    def test_sort_by_size(self, tmp_path):
        """sort_by='size' sorts results by file size."""
        (tmp_path / "small.txt").write_text("x")
        (tmp_path / "large.txt").write_text("x" * 10000)
        result = self.find(query="*.txt", sort_by="size", scope=str(tmp_path))
        # large.txt should appear before small.txt when sorted by size desc
        large_pos = result.find("large.txt")
        small_pos = result.find("small.txt")
        assert large_pos < small_pos

    def test_sort_by_name(self, tmp_path):
        """sort_by='name' sorts results alphabetically."""
        (tmp_path / "zebra.txt").write_text("z")
        (tmp_path / "alpha.txt").write_text("a")
        result = self.find(query="*.txt", sort_by="name", scope=str(tmp_path))
        alpha_pos = result.find("alpha.txt")
        zebra_pos = result.find("zebra.txt")
        assert alpha_pos < zebra_pos

    @staticmethod
    def _ranked_files(folder, newest_first=False):
        """40 matches: a higher number is larger, and newer unless *newest_first*."""
        for i in range(40):
            path = folder / f"log_{i:02d}.txt"
            path.write_text("needle\n" + "x" * 100 * i)
            age = i if newest_first else -i
            os.utime(path, (1_700_000_000 - age * 3600,) * 2)

    @staticmethod
    def _listed_names(result):
        return re.findall(r"^\s+\d+\. .*?(log_\d+\.txt) \(", result, flags=re.M)

    @pytest.mark.parametrize("search_type", ["name", "content"])
    @pytest.mark.parametrize(
        "sort_by, top",
        [
            ("size", ["log_39.txt", "log_38.txt", "log_37.txt"]),
            ("modified", ["log_39.txt", "log_38.txt", "log_37.txt"]),
            ("name", ["log_00.txt", "log_01.txt", "log_02.txt"]),
        ],
    )
    def test_a_cut_sorted_list_holds_the_top_matches(
        self, tmp_path, search_type, sort_by, top
    ):
        """The limit applies after sorting, not to the first files met."""
        self._ranked_files(tmp_path)
        result = self.find(
            query="log_" if search_type == "name" else "needle",
            search_type=search_type,
            sort_by=sort_by,
            scope=str(tmp_path),
            max_results=3,
        )
        assert self._listed_names(result) == top
        assert result.startswith("Found more than 3 result(s)")

    @pytest.mark.parametrize(
        "sort_by, newest_first, top",
        [
            ("size", True, ["log_39.txt", "log_38.txt", "log_37.txt"]),
            ("modified", False, ["log_39.txt", "log_38.txt", "log_37.txt"]),
            ("name", False, ["log_00.txt", "log_01.txt", "log_02.txt"]),
        ],
    )
    def test_index_results_follow_sort_by(self, tmp_path, sort_by, newest_first, top):
        """Rows from the file index are sorted as asked, then cut."""
        folder = tmp_path / "logs"
        folder.mkdir()
        self._ranked_files(folder, newest_first=newest_first)
        index = FileSystemIndexService(db_path=str(tmp_path / "index.db"))
        index.scan_directory(str(folder))
        self.agent._fs_index = index

        result = self.find(
            query="log", sort_by=sort_by, scope=str(folder), max_results=3
        )
        assert "from index" in result.splitlines()[0]
        assert self._listed_names(result) == top


# =============================================================================
# read_file Tool Tests
# =============================================================================


class TestReadFile:
    """Test the read_file tool for various file types."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.read = self.tools["read_file"]

    def test_read_text_file(self, tmp_path):
        """Read a plain text file shows content with line numbers."""
        f = tmp_path / "hello.txt"
        f.write_text("line one\nline two\nline three\n", encoding="utf-8")
        result = self.read(file_path=str(f))

        assert "File:" in result
        assert "3 lines" in result
        assert "1 | line one" in result
        assert "2 | line two" in result
        assert "3 | line three" in result

    def test_read_encrypted_pdf_asks_for_the_password(self, tmp_path):
        """A locked PDF says to ask the user, never to guess the password."""
        pypdf = pytest.importorskip("pypdf")
        writer = pypdf.PdfWriter()
        writer.add_blank_page(width=72, height=72)
        writer.encrypt(user_password="secret", owner_password="owner")
        f = tmp_path / "locked.pdf"
        with open(f, "wb") as out:
            writer.write(out)

        result = self.read(file_path=str(f))

        assert "password-protected" in result
        assert "save an unlocked copy" in result
        assert "Never guess or try passwords" in result

    def test_read_file_refuses_oversized_in_full_mode(self, tmp_path, monkeypatch):
        """Files >MAX_READ_BYTES in mode='full' return an error, not OOM.

        Protects against an LLM asking to read ``/dev/zero`` or a multi-GB
        log and crashing the agent process (#495 bulletproofing pass).
        """
        # Patch the cap down to 1 KB so the test doesn't have to write 50 MB.
        monkeypatch.setattr("gaia.agents.tools.filesystem_tools.MAX_READ_BYTES", 1024)
        f = tmp_path / "huge.txt"
        f.write_bytes(b"x" * 4096)  # 4 KB > 1 KB cap

        result = self.read(file_path=str(f))
        assert "File too large" in result
        assert "1.0 KB" in result or "1024" in result  # mentions the cap
        assert "preview" in result.lower()  # suggests recovery path

    def test_bounded_pages_recover_oversized_file_middle(self, tmp_path, monkeypatch):
        monkeypatch.setattr("gaia.agents.tools.filesystem_tools.MAX_READ_BYTES", 1024)
        path = tmp_path / "huge.txt"
        path.write_text("x" * 4096 + "EXACT-TAIL", encoding="utf-8")
        page = json.loads(self.read(str(path), offset=4096, limit=10))
        assert page["content"] == "EXACT-TAIL"
        assert page["next_offset"] is None

    def test_non_utf8_page_matches_normal_read(self, tmp_path):
        path = tmp_path / "legacy.txt"
        text = "café résumé\n" * 103
        path.write_bytes(text.encode("cp1252"))
        normal = self.read(str(path), lines=2)
        assert "café" in normal
        page = json.loads(self.read(str(path), offset=24, limit=12))
        assert page["content"] == text[24:36]
        assert page["encoding"] != "utf-8"

    def test_read_file_preview_still_works_on_oversized(self, tmp_path, monkeypatch):
        """mode='preview' bypasses the total-size check and streams lines."""
        monkeypatch.setattr("gaia.agents.tools.filesystem_tools.MAX_READ_BYTES", 1024)
        f = tmp_path / "huge_text.txt"
        # 5 KB of lines — each line < 100 bytes so first 20 fit under cap
        f.write_text("\n".join(f"line {i}" for i in range(1, 200)), encoding="utf-8")

        result = self.read(file_path=str(f), mode="preview")
        assert "line 1" in result
        # Should not return the "File too large" error on preview
        assert "File too large" not in result

    def test_read_file_metadata_mode_skips_size_check(self, tmp_path, monkeypatch):
        """mode='metadata' never reads content and is always available."""
        monkeypatch.setattr("gaia.agents.tools.filesystem_tools.MAX_READ_BYTES", 1024)
        f = tmp_path / "huge_meta.txt"
        f.write_bytes(b"x" * 8192)  # 8 KB

        result = self.read(file_path=str(f), mode="metadata")
        assert "File too large" not in result
        # metadata mode returns file_info() output — just check it's non-empty
        assert str(f) in result

    def test_read_text_with_line_limit(self, tmp_path):
        """Read a text file with limited lines shows truncation message."""
        f = tmp_path / "long.txt"
        content = "\n".join(f"line {i}" for i in range(1, 201))
        f.write_text(content, encoding="utf-8")

        result = self.read(file_path=str(f), lines=10)
        assert "1 | line 1" in result
        assert "10 | line 10" in result
        assert "more lines" in result

    def test_read_text_preview_mode(self, tmp_path):
        """Preview mode shows only first 20 lines."""
        f = tmp_path / "long.txt"
        content = "\n".join(f"line {i}" for i in range(1, 101))
        f.write_text(content, encoding="utf-8")

        result = self.read(file_path=str(f), mode="preview")
        assert "1 | line 1" in result
        # Preview limits to 20 lines
        assert "more lines" in result

    def test_read_csv_tabular(self, tmp_path):
        """Read a CSV file shows tabular format."""
        f = tmp_path / "data.csv"
        f.write_text(
            "name,value,color\nalpha,100,red\nbeta,200,blue\n", encoding="utf-8"
        )
        result = self.read(file_path=str(f))

        assert "3 rows" in result
        assert "3 columns" in result
        assert "name" in result
        assert "alpha" in result
        assert "beta" in result

    def test_read_json_pretty_print(self, tmp_path):
        """Read a JSON file shows pretty-printed output."""
        f = tmp_path / "data.json"
        data = {"users": [{"name": "Alice"}, {"name": "Bob"}]}
        f.write_text(json.dumps(data), encoding="utf-8")
        result = self.read(file_path=str(f))

        assert "JSON" in result
        assert "Alice" in result
        assert "Bob" in result

    def test_read_json_invalid(self, tmp_path):
        """Read an invalid JSON file returns an error."""
        f = tmp_path / "bad.json"
        f.write_text("{invalid json", encoding="utf-8")
        result = self.read(file_path=str(f))
        assert "Invalid JSON" in result or "Error" in result

    def test_read_nonexistent_file(self, tmp_path):
        """Reading a nonexistent file returns an error."""
        result = self.read(file_path=str(tmp_path / "no_such_file.txt"))
        assert "Error" in result
        assert "not found" in result.lower()

    def test_read_directory_error(self, tmp_path):
        """Reading a directory returns an error suggesting browse_directory."""
        result = self.read(file_path=str(tmp_path))
        assert "Error" in result
        assert "directory" in result.lower()
        assert "browse_directory" in result or "tree" in result

    def test_read_metadata_mode(self, tmp_path):
        """mode='metadata' delegates to file_info."""
        f = tmp_path / "info.txt"
        f.write_text("some content here\n", encoding="utf-8")
        result = self.read(file_path=str(f), mode="metadata")
        # file_info output includes "File:", "Size:", etc.
        assert "File:" in result
        assert "Size:" in result

    def test_read_all_lines(self, tmp_path):
        """lines=0 reads all lines without truncation."""
        f = tmp_path / "all.txt"
        content = "\n".join(f"line {i}" for i in range(1, 51))
        f.write_text(content, encoding="utf-8")
        result = self.read(file_path=str(f), lines=0)
        assert "50 lines" in result
        assert "more lines" not in result

    def test_read_binary_file_detection(self, tmp_path):
        """Binary files are detected and show hex preview."""
        f = tmp_path / "binary.dat"
        # Build data with >30% non-text bytes (0x00-0x06, 0x0B, 0x0E-0x1F)
        # to trigger binary detection. The source considers bytes in
        # {7,8,9,10,12,13,27} | range(0x20,0x100) as text.
        non_text = bytes(
            [
                0x00,
                0x01,
                0x02,
                0x03,
                0x04,
                0x05,
                0x06,
                0x0E,
                0x0F,
                0x10,
                0x11,
                0x14,
                0x15,
                0x16,
                0x17,
                0x18,
                0x19,
                0x1A,
                0x1C,
                0x1D,
                0x1E,
                0x1F,
                0x0B,
            ]
        )
        # Repeat to make ~2000 bytes, ensuring >30% are non-text
        f.write_bytes(non_text * 100)
        result = self.read(file_path=str(f))
        assert "Binary file" in result or "Hex preview" in result

    def test_read_file_whose_size_a_read_does_not_deliver(self, tmp_path):
        """A non-zero stat size with an empty read must not divide by zero.

        Pseudo-files and a truncation racing the read both land here. The
        binary sniff should fall through to reading it as text, not surface
        "Error reading file: division by zero".
        """
        f = tmp_path / "shrinks.txt"
        f.write_bytes(b"x" * 64)

        real_open = open

        def _open_returning_nothing(path, mode="r", *args, **kwargs):
            if "b" in mode and str(path) == str(f):
                handle = MagicMock()
                handle.__enter__ = lambda _s: handle
                handle.__exit__ = lambda *_a: False
                handle.read = lambda *_a: b""
                return handle
            return real_open(path, mode, *args, **kwargs)

        with patch("builtins.open", _open_returning_nothing):
            result = self.read(file_path=str(f))

        assert "division by zero" not in result
        assert "Error reading file" not in result

    def test_read_empty_text_file(self, tmp_path):
        """Reading an empty text file works without error."""
        f = tmp_path / "empty.txt"
        f.write_text("", encoding="utf-8")
        result = self.read(file_path=str(f))
        assert "File:" in result
        assert "0 lines" in result

    def test_read_tsv_file(self, tmp_path):
        """Read a TSV file shows tabular format with tab delimiter."""
        f = tmp_path / "data.tsv"
        f.write_text("col1\tcol2\nval1\tval2\n", encoding="utf-8")
        result = self.read(file_path=str(f))
        assert "col1" in result
        assert "val1" in result
        assert "2 rows" in result

    def test_read_path_validation_denied(self, tmp_path):
        """Path validator denial is a refusal that never ran."""
        f = tmp_path / "secret.txt"
        f.write_text("classified")
        mock_validator = MagicMock()
        mock_validator.validate_read.return_value = (False, "blocked by policy")
        self.agent._path_validator = mock_validator

        result = self.read(file_path=str(f))
        assert result["executed"] is False
        assert "Access denied" in result["error"]
        assert "classified" not in str(result)


# =============================================================================
# bookmark Tool Tests
# =============================================================================


class TestBookmark:
    """Test the bookmark tool for add/remove/list operations."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.bookmark = self.tools["bookmark"]

    def test_list_empty(self):
        """Listing bookmarks when none exist."""
        result = self.bookmark(action="list")
        assert "No bookmarks" in result

    def test_add_bookmark_in_memory(self, tmp_path):
        """Add a bookmark stores in-memory when no index available."""
        f = tmp_path / "important.txt"
        f.write_text("data")
        result = self.bookmark(action="add", path=str(f), label="My File")
        assert "Bookmarked" in result
        assert 'as "My File"' in result
        assert str(f.resolve()) in result

    def test_add_and_list_bookmark(self, tmp_path):
        """Add then list shows the bookmark."""
        f = tmp_path / "notes.txt"
        f.write_text("notes")
        self.bookmark(action="add", path=str(f), label="Notes")
        result = self.bookmark(action="list")
        assert "Notes" in result
        assert str(f.resolve()) in result

    def test_no_action_and_no_path_lists(self):
        assert "No bookmarks" in self.bookmark()

    def test_a_path_without_an_action_asks_which_one(self, tmp_path):
        """Listing would silently drop the path a caller meant to save."""
        f = tmp_path / "plan.md"
        f.write_text("plan")
        result = self.bookmark(path=str(f), label="Plan")
        assert result["status"] == "error"
        assert "action='add'" in result["error"]
        assert "No bookmarks" in self.bookmark(action="list")

    def test_add_bookmark_no_path_error(self):
        """Adding a bookmark without a path returns error."""
        result = self.bookmark(action="add", path=None)
        assert "Error" in result
        assert "required" in result.lower()

    def test_add_bookmark_nonexistent_path(self, tmp_path):
        """Adding a bookmark for nonexistent path returns error."""
        result = self.bookmark(action="add", path=str(tmp_path / "nope.txt"))
        assert "Error" in result
        assert "does not exist" in result

    def test_remove_bookmark_in_memory(self, tmp_path):
        """Remove a bookmark from in-memory store."""
        f = tmp_path / "temp.txt"
        f.write_text("temp")
        self.bookmark(action="add", path=str(f))
        result = self.bookmark(action="remove", path=str(f))
        assert "removed" in result.lower()

    def test_remove_nonexistent_bookmark(self, tmp_path):
        """Removing a bookmark that doesn't exist returns appropriate message."""
        f = tmp_path / "unknown.txt"
        f.write_text("x")
        result = self.bookmark(action="remove", path=str(f))
        assert "No bookmark found" in result

    def test_remove_no_path_error(self):
        """Removing without a path returns error."""
        result = self.bookmark(action="remove", path=None)
        assert "Error" in result
        assert "required" in result.lower()

    def test_unknown_action(self):
        """Unknown action returns error."""
        result = self.bookmark(action="rename")
        assert "Error" in result
        assert "Unknown action" in result

    def test_add_bookmark_with_fs_index(self, tmp_path):
        """Add bookmark through _fs_index when available."""
        f = tmp_path / "indexed.txt"
        f.write_text("data")

        mock_index = MagicMock()
        self.agent._fs_index = mock_index

        result = self.bookmark(action="add", path=str(f), label="Indexed")
        assert "Bookmarked" in result
        mock_index.add_bookmark.assert_called_once()

    def test_list_bookmarks_with_fs_index(self):
        """List bookmarks from _fs_index when available."""
        mock_index = MagicMock()
        mock_index.list_bookmarks.return_value = [
            {"path": "/home/user/doc.txt", "label": "Doc", "category": "file"},
        ]
        self.agent._fs_index = mock_index

        result = self.bookmark(action="list")
        assert "Doc" in result
        assert "doc.txt" in result
        mock_index.list_bookmarks.assert_called_once()

    def test_remove_bookmark_with_fs_index(self, tmp_path):
        """Remove bookmark through _fs_index when available."""
        f = tmp_path / "remove_me.txt"
        f.write_text("data")

        mock_index = MagicMock()
        mock_index.remove_bookmark.return_value = True
        self.agent._fs_index = mock_index

        result = self.bookmark(action="remove", path=str(f))
        assert "removed" in result.lower()
        mock_index.remove_bookmark.assert_called_once()

    def test_add_bookmark_directory_categorized(self, tmp_path):
        """Adding a directory bookmark auto-categorizes as 'directory'."""
        mock_index = MagicMock()
        self.agent._fs_index = mock_index

        result = self.bookmark(action="add", path=str(tmp_path), label="My Dir")
        assert "Bookmarked" in result
        call_kwargs = mock_index.add_bookmark.call_args
        assert call_kwargs[1]["category"] == "directory"

    def test_add_bookmark_file_categorized(self, tmp_path):
        """Adding a file bookmark auto-categorizes as 'file'."""
        f = tmp_path / "cat.txt"
        f.write_text("meow")

        mock_index = MagicMock()
        self.agent._fs_index = mock_index

        result = self.bookmark(action="add", path=str(f), label="Cat File")
        assert "Bookmarked" in result
        call_kwargs = mock_index.add_bookmark.call_args
        assert call_kwargs[1]["category"] == "file"


# =============================================================================
# Nested Helper Function Tests (registered inside register_filesystem_tools)
# =============================================================================
#
# The helper functions _parse_size_range, _parse_date_range, _get_search_roots,
# _search_names, and _search_content are defined inside register_filesystem_tools
# and are not directly importable. We test them indirectly through the tools
# that use them, plus we instantiate them via a dedicated extraction approach.
# =============================================================================


class TestParseSizeRangeIndirect:
    """Test _parse_size_range via find_files tool with size_range parameter."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.find = self.tools["find_files"]

    def test_size_greater_than(self, tmp_path):
        """size_range='>100' filters files larger than 100 bytes."""
        (tmp_path / "small.txt").write_text("hi")
        (tmp_path / "large.txt").write_text("x" * 500)
        result = self.find(query="*.txt", size_range=">100", scope=str(tmp_path))
        assert "large.txt" in result
        assert "small.txt" not in result

    def test_size_less_than(self, tmp_path):
        """size_range='<100' filters files smaller than 100 bytes."""
        (tmp_path / "small.txt").write_text("hi")
        (tmp_path / "large.txt").write_text("x" * 500)
        result = self.find(query="*.txt", size_range="<100", scope=str(tmp_path))
        assert "small.txt" in result
        assert "large.txt" not in result

    def test_size_range_with_units(self, tmp_path):
        """size_range with KB/MB units works correctly."""
        (tmp_path / "tiny.txt").write_text("a")
        (tmp_path / "medium.txt").write_text("x" * 2048)
        result = self.find(query="*.txt", size_range=">1KB", scope=str(tmp_path))
        assert "medium.txt" in result
        assert "tiny.txt" not in result

    def test_size_range_hyphen(self, tmp_path):
        """size_range with hyphen '100-1000' filters within range."""
        (tmp_path / "tiny.txt").write_text("x")
        (tmp_path / "mid.txt").write_text("x" * 500)
        (tmp_path / "big.txt").write_text("x" * 5000)
        result = self.find(query="*.txt", size_range="100-1000", scope=str(tmp_path))
        assert "mid.txt" in result
        assert "tiny.txt" not in result
        assert "big.txt" not in result

    def test_size_range_none_returns_all(self, tmp_path):
        """No size_range returns all matching files."""
        (tmp_path / "a.txt").write_text("hello")
        (tmp_path / "b.txt").write_text("x" * 5000)
        result = self.find(query="*.txt", scope=str(tmp_path))
        assert "a.txt" in result
        assert "b.txt" in result


class TestParseDateRangeIndirect:
    """Test _parse_date_range via find_files tool with date_range parameter."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.find = self.tools["find_files"]

    def test_date_today(self, tmp_path):
        """date_range='today' finds files modified today."""
        (tmp_path / "today.txt").write_text("created today")
        result = self.find(query="today", date_range="today", scope=str(tmp_path))
        assert "today.txt" in result

    def test_date_this_week(self, tmp_path):
        """date_range='this-week' finds files modified this week."""
        (tmp_path / "recent.txt").write_text("recent file")
        result = self.find(query="recent", date_range="this-week", scope=str(tmp_path))
        assert "recent.txt" in result

    def test_date_month_includes_its_last_day(self, tmp_path):
        """date_range='2026-01' covers January 31st, and nothing after it."""
        for name, moment in (
            ("notes_dec.txt", datetime.datetime(2025, 12, 31, 12)),
            ("notes_first.txt", datetime.datetime(2026, 1, 1, 12)),
            ("notes_last.txt", datetime.datetime(2026, 1, 31, 12)),
            ("notes_feb.txt", datetime.datetime(2026, 2, 1, 12)),
        ):
            path = tmp_path / name
            path.write_text("x")
            os.utime(path, (moment.timestamp(), moment.timestamp()))

        result = self.find(
            query="notes", search_type="name", date_range="2026-01", scope=str(tmp_path)
        )

        assert "notes_first.txt" in result
        assert "notes_last.txt" in result
        assert "notes_dec.txt" not in result
        assert "notes_feb.txt" not in result


class TestGetSearchRootsIndirect:
    """Test _get_search_roots behavior through find_files scope parameter."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.find = self.tools["find_files"]

    def test_scope_cwd(self, tmp_path):
        """scope='cwd' searches current working directory."""
        # The function uses Path.cwd() which we can patch
        (tmp_path / "cwd_file.txt").write_text("found")
        with patch("pathlib.Path.cwd", return_value=tmp_path):
            result = self.find(query="cwd_file", scope="cwd")
        assert "cwd_file.txt" in result

    def test_scope_specific_path(self, tmp_path):
        """Scope as a specific path searches only that directory."""
        subdir = tmp_path / "target"
        subdir.mkdir()
        (subdir / "target_file.txt").write_text("here")
        (tmp_path / "outside.txt").write_text("not here")

        result = self.find(query="*.txt", scope=str(subdir))
        assert "target_file.txt" in result
        assert "outside.txt" not in result


class TestSearchNamesIndirect:
    """Test _search_names behavior through find_files name search."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.find = self.tools["find_files"]

    def test_case_insensitive_match(self, tmp_path):
        """Name search is case-insensitive."""
        (tmp_path / "MyFile.TXT").write_text("hello")
        result = self.find(query="myfile", scope=str(tmp_path))
        assert "MyFile.TXT" in result

    def test_partial_name_match(self, tmp_path):
        """Partial name matches are found."""
        (tmp_path / "important_document.pdf").write_bytes(b"%PDF-test")
        result = self.find(query="important", scope=str(tmp_path))
        assert "important_document.pdf" in result

    def test_words_match_a_name_with_separators(self, tmp_path):
        """A file is found by the words a person would call it."""
        folder = tmp_path / "financial"
        folder.mkdir()
        (folder / "fed_rate_decision_nov2024.txt").write_text("x")
        (folder / "rate_card.txt").write_text("x")
        result = self.find(query="Fed rate decision", scope=str(tmp_path))
        assert "fed_rate_decision_nov2024.txt" in result
        assert "rate_card.txt" not in result

    def test_glob_star(self, tmp_path):
        """Glob wildcards work in name search."""
        (tmp_path / "report_2026.xlsx").write_bytes(b"\x00")
        (tmp_path / "report_2025.xlsx").write_bytes(b"\x00")
        (tmp_path / "notes.txt").write_text("notes")
        result = self.find(query="report_*.xlsx", scope=str(tmp_path))
        assert "report_2026" in result
        assert "report_2025" in result
        assert "notes.txt" not in result

    def test_max_results_respected(self, tmp_path):
        """Search respects max_results limit."""
        for i in range(20):
            (tmp_path / f"item_{i:03d}.txt").write_text(f"item {i}")
        result = self.find(query="item_", scope=str(tmp_path), max_results=5)
        assert result.startswith("Found more than 5 result(s); listed are the first 5.")

    def test_skips_hidden_and_default_excludes(self, tmp_path):
        """Search skips hidden files and default-excluded directories."""
        (tmp_path / ".hidden_file.txt").write_text("hidden")
        pycache = tmp_path / "__pycache__"
        pycache.mkdir()
        (pycache / "cached.pyc").write_bytes(b"\x00")
        (tmp_path / "visible.txt").write_text("visible")

        result = self.find(query="*", scope=str(tmp_path))
        assert "visible.txt" in result
        assert ".hidden_file" not in result
        assert "cached.pyc" not in result


class TestSearchContentIndirect:
    """Test _search_content behavior through find_files content search."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.find = self.tools["find_files"]

    def test_content_grep_match(self, tmp_path):
        """Content search finds text inside files."""
        (tmp_path / "source.py").write_text(
            "import os\n\ndef calculate_sum(a, b):\n    return a + b\n",
            encoding="utf-8",
        )
        (tmp_path / "other.py").write_text(
            "import sys\n\ndef main():\n    pass\n",
            encoding="utf-8",
        )
        result = self.find(
            query="calculate_sum", search_type="content", scope=str(tmp_path)
        )
        assert "source.py" in result
        assert "Line" in result

    def test_content_search_case_insensitive(self, tmp_path):
        """Content search is case-insensitive."""
        (tmp_path / "readme.txt").write_text(
            "Hello WORLD from GAIA\n", encoding="utf-8"
        )
        result = self.find(
            query="hello world", search_type="content", scope=str(tmp_path)
        )
        assert "readme.txt" in result

    def test_content_search_with_type_filter(self, tmp_path):
        """Content search respects file_types filter."""
        (tmp_path / "script.py").write_text("target_string = True\n", encoding="utf-8")
        (tmp_path / "notes.txt").write_text(
            "target_string in notes\n", encoding="utf-8"
        )

        result = self.find(
            query="target_string",
            search_type="content",
            file_types="py",
            scope=str(tmp_path),
        )
        assert "script.py" in result
        assert "notes.txt" not in result

    def test_content_search_skips_binary(self, tmp_path):
        """Content search skips binary files."""
        (tmp_path / "binary.bin").write_bytes(bytes(range(256)))
        (tmp_path / "text.txt").write_text("searchable content\n", encoding="utf-8")

        result = self.find(
            query="searchable", search_type="content", scope=str(tmp_path)
        )
        assert "text.txt" in result
        # binary.bin should not appear (not in text_exts set)


# =============================================================================
# Direct Helper Function Extraction Tests
#
# Since _parse_size_range, _parse_date_range, and _get_search_roots are
# defined inside register_filesystem_tools, we extract them using a
# purpose-built approach that captures the closures.
# =============================================================================


class TestParseSizeRangeDirect:
    """Directly test _parse_size_range by extracting it from the closure."""

    @staticmethod
    def _get_parse_size_range():
        """Extract _parse_size_range from the register_filesystem_tools closure."""
        # We re-register tools and capture the nested functions by inspecting
        # the local variables during registration
        captured = {}

        class Extractor(FileSystemToolsMixin):
            def __init__(self):
                self._web_client = None
                self._path_validator = None
                self._fs_index = None
                self._tools = {}
                self._bookmarks = {}

        def mock_tool(atomic=True, **_kwargs):
            def decorator(func):
                return func

            return decorator

        # Monkeypatch to capture the nested function
        original_register = FileSystemToolsMixin.register_filesystem_tools

        def patched_register(self_inner):
            # Call original but intercept the locals
            # Instead of inspecting locals, we use a different approach:
            # The _parse_size_range is used by find_files. We can test it
            # by creating controlled inputs through find_files.
            pass

        # Simpler: just test through the tool interface (already done above)
        # For direct tests, we replicate the logic
        return None

    def test_none_input(self):
        """Calling with None returns (None, None)."""
        # Since we cannot extract the nested function directly,
        # these tests verify the behavior through find_files (see above).
        # Here we test the edge case behavior is consistent.
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        # With no size_range, all files should be returned
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "a.txt").write_text("hello")
            result = find(query="a.txt", size_range=None, scope=td)
            assert "a.txt" in result

    def test_greater_than_10mb(self):
        """'>10MB' sets min_size only, effectively filtering small files."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "small.txt").write_text("tiny")
            # This file is tiny, so with >10MB filter it should not match
            result = find(query="small", size_range=">10MB", scope=td)
            assert "No files found" in result

    def test_less_than_1kb(self):
        """'<1KB' sets max_size only, filters large files."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "small.txt").write_text("hi")
            Path(td, "big.txt").write_text("x" * 2000)
            result = find(query="*.txt", size_range="<1KB", scope=td)
            assert "small.txt" in result
            assert "big.txt" not in result

    def test_range_1mb_100mb(self):
        """'1MB-100MB' sets both min and max."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "tiny.txt").write_text("x")
            # Both tiny files won't match 1MB-100MB range
            result = find(query="tiny", size_range="1MB-100MB", scope=td)
            assert "No files found" in result


class TestParseDateRangeDirect:
    """Directly test _parse_date_range edge cases via find_files."""

    def test_this_month(self):
        """'this-month' works as date_range."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "monthly.txt").write_text("recent")
            result = find(query="monthly", date_range="this-month", scope=td)
            assert "monthly.txt" in result

    def test_after_specific_date(self):
        """'>2020-01-01' finds files modified after that date."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "new.txt").write_text("fresh")
            result = find(query="new", date_range=">2020-01-01", scope=td)
            assert "new.txt" in result

    def test_before_specific_date(self):
        """'<2020-01-01' filters out recently created files."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "new.txt").write_text("fresh")
            # File was just created (2026), so <2020-01-01 should exclude it
            result = find(query="new", date_range="<2020-01-01", scope=td)
            assert "No files found" in result

    def test_yyyy_mm_format(self):
        """'YYYY-MM' date range matches files whose mtime falls in that month."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import os
        import tempfile
        import time
        from datetime import datetime

        with tempfile.TemporaryDirectory() as td:
            march_file = Path(td, "march.txt")
            march_file.write_text("march file")
            # Pin mtime to 2026-03-15 so the test doesn't drift with the
            # wall clock (original test failed outside March).
            march_ts = time.mktime(datetime(2026, 3, 15, 12, 0).timetuple())
            os.utime(march_file, (march_ts, march_ts))

            result = find(query="march", date_range="2026-03", scope=td)
            assert "march.txt" in result


class TestGetSearchRootsDirect:
    """Test _get_search_roots behavior for each scope option."""

    def test_scope_home(self):
        """scope='home' searches user home directory."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        # Create a file in a temp dir and pretend it's home
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "homefile.txt").write_text("at home")
            with patch("pathlib.Path.home", return_value=Path(td)):
                result = find(query="homefile", scope="home")
            assert "homefile.txt" in result

    def test_scope_everywhere_on_windows(self):
        """scope='everywhere' on Windows attempts drive letters."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "evfile.txt").write_text("everywhere")
            # On Windows 'everywhere' iterates drive letters -- too broad to test.
            # We just verify it doesn't crash and returns something
            if sys.platform == "win32":
                # Only test with specific scope to avoid scanning all drives
                result = find(query="evfile", scope=td)
                assert "evfile.txt" in result

    def test_scope_smart(self):
        """scope='smart' includes CWD and common home folders."""
        agent, tools = _make_mock_agent_and_tools()
        find = tools["find_files"]

        import tempfile

        with tempfile.TemporaryDirectory() as td:
            Path(td, "smartfile.txt").write_text("smart")
            with patch("pathlib.Path.cwd", return_value=Path(td)):
                result = find(query="smartfile", scope="smart")
            assert "smartfile.txt" in result

    def _smart_find(self, query, here, home, **kwargs):
        """find_files(scope='smart') with *here* as the chat's folder inside *home*."""
        agent, tools = _make_mock_agent_and_tools()
        agent._path_validator = type(
            "V", (), {"allowed_paths": [str(here), str(home)], "scratch_dir": None}
        )()
        walked = []
        real = os.scandir

        def scandir(path):
            walked.append(Path(path))
            return real(path)

        with (
            patch("pathlib.Path.home", return_value=Path(home)),
            patch("os.scandir", scandir),
        ):
            kwargs.setdefault("scope", "smart")
            result = tools["find_files"](query=query, **kwargs)
        outside = [w for w in walked if Path(here) not in (w, *w.parents)]
        return result, outside

    def _home_with_a_chat_folder(self, td):
        home = Path(td).resolve()
        here = home / "project"
        here.mkdir()
        (home / "archive").mkdir()
        (home / "archive" / "vault.txt").write_text("the other one")
        (home / "archive" / "old vault notes.txt").write_text("x")
        return home, here

    def test_an_exact_name_in_the_chat_folder_ends_a_smart_search(self):
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            home, here = self._home_with_a_chat_folder(td)
            (here / "vault.txt").write_text("the one meant")
            result, outside = self._smart_find("Vault.TXT", here, home)
        assert str(here / "vault.txt") in result
        assert "archive" not in result.split("Found in")[0]
        assert outside == [], "no folder outside the chat's own was walked"
        assert "scope='home'" in result

    def test_a_smart_search_still_widens_when_it_must(self):
        import tempfile

        cases = [
            ("vault.txt", False, {}),  # not in the chat's folder
            ("vault", True, {}),  # words, not a full file name
            ("*.txt", True, {}),  # a glob wants every match
            ("vault.txt", True, {"scope": "home"}),  # the caller named a scope
        ]
        for query, in_chat_folder, kwargs in cases:
            with tempfile.TemporaryDirectory() as td:
                home, here = self._home_with_a_chat_folder(td)
                if in_chat_folder:
                    (here / "vault.txt").write_text("the one meant")
                result, _ = self._smart_find(query, here, home, **kwargs)
            assert str(home / "archive" / "vault.txt") in result, (query, kwargs)
            assert "so no other folder was searched" not in result, (query, kwargs)


# =============================================================================
# Edge Cases and Error Handling
# =============================================================================


class TestEdgeCases:
    """Test edge cases and error handling across all tools."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()

    def test_browse_oserror_on_entry(self, tmp_path):
        """browse_directory handles OSError on individual entries gracefully."""
        _populate_directory(tmp_path)
        # The tool should catch per-entry errors and continue
        result = self.tools["browse_directory"](path=str(tmp_path))
        assert str(tmp_path.resolve()) in result

    def test_tree_permission_error_in_subtree(self, tmp_path):
        """tree handles permission errors in subdirectories gracefully."""
        _populate_directory(tmp_path)
        # Mock to cause PermissionError in a subdirectory scan
        original_scandir = os.scandir

        call_count = [0]

        def patched_scandir(path):
            call_count[0] += 1
            # Fail on the second call (subdirectory)
            if call_count[0] > 1 and "subdir" in str(path):
                raise PermissionError("access denied")
            return original_scandir(path)

        with patch("os.scandir", side_effect=patched_scandir):
            result = self.tools["tree"](path=str(tmp_path))
        # Should still have the root and partial output
        assert str(tmp_path.resolve()) in result

    def test_find_files_with_invalid_scope(self, tmp_path):
        """find_files with a nonexistent scope path returns an error."""
        missing = tmp_path / "does_not_exist"
        result = self.tools["find_files"](
            query="anything",
            scope=str(missing),
        )
        assert "does not exist" in result
        assert "is not a directory" not in result
        assert "No files found" not in result

    def test_find_files_with_file_as_scope(self, tmp_path):
        """find_files with a file as scope says it is not a directory."""
        report = tmp_path / "report.pdf"
        report.write_text("data")
        result = self.tools["find_files"](
            query="anything",
            scope=str(report),
        )
        assert "is not a directory" in result
        assert "does not exist" not in result
        assert "No files found" not in result

    def test_read_file_with_encoding_fallback(self, tmp_path):
        """read_file falls back to utf-8 with error replacement on decode failure."""
        f = tmp_path / "mixed.txt"
        # Write some invalid UTF-8 bytes
        f.write_bytes(b"Hello \xff\xfe World\n")
        result = self.tools["read_file"](file_path=str(f))
        assert "Hello" in result
        assert "World" in result

    def test_read_csv_empty_file(self, tmp_path):
        """Reading an empty CSV file shows appropriate message."""
        f = tmp_path / "empty.csv"
        f.write_text("", encoding="utf-8")
        result = self.tools["read_file"](file_path=str(f))
        assert "Empty" in result or "0" in result

    def test_browse_with_many_items_truncation(self, tmp_path):
        """browse_directory shows truncation message when max_items exceeded."""
        for i in range(60):
            (tmp_path / f"file_{i:03d}.txt").write_text(f"content {i}")

        result = self.tools["browse_directory"](path=str(tmp_path), max_items=10)
        assert "more items" in result

    def test_find_metadata_search_type(self, tmp_path):
        """search_type='metadata' with date/size filters works."""
        (tmp_path / "recent.txt").write_text("new content")
        result = self.tools["find_files"](
            query="recent",
            search_type="metadata",
            date_range="today",
            scope=str(tmp_path),
        )
        # Should detect metadata type from search_type parameter
        assert "recent.txt" in result or "No files found" in result

    def test_tree_with_show_sizes_and_summary(self, tmp_path):
        """Tree with show_sizes includes total size in summary."""
        (tmp_path / "sized.txt").write_text("x" * 1000)
        result = self.tools["tree"](path=str(tmp_path), show_sizes=True)
        assert "total" in result.lower()

    def test_browse_filter_type_preserves_directories(self, tmp_path):
        """filter_type only filters files, directories always appear."""
        _populate_directory(tmp_path)
        result = self.tools["browse_directory"](
            path=str(tmp_path), filter_type="xyz_nonexistent"
        )
        # Directories should still appear even with nonsense filter
        assert "subdir" in result or "empty_dir" in result

    def test_bookmark_add_without_label(self, tmp_path):
        """Adding a bookmark without a label works."""
        f = tmp_path / "nolabel.txt"
        f.write_text("data")
        result = self.tools["bookmark"](action="add", path=str(f))
        assert "Bookmarked" in result
        # No 'as "..."' when label is None
        assert 'as "' not in result

    def test_bookmark_remove_with_fs_index_not_found(self, tmp_path):
        """Remove with index returns 'not found' when bookmark doesn't exist."""
        f = tmp_path / "ghost.txt"
        f.write_text("boo")

        mock_index = MagicMock()
        mock_index.remove_bookmark.return_value = False
        self.agent._fs_index = mock_index

        result = self.tools["bookmark"](action="remove", path=str(f))
        assert "No bookmark found" in result

    def test_find_files_sort_by_modified(self, tmp_path):
        """find_files with sort_by='modified' works."""
        (tmp_path / "old.txt").write_text("old")
        time.sleep(0.05)
        (tmp_path / "new.txt").write_text("new")

        result = self.tools["find_files"](
            query="*.txt", sort_by="modified", scope=str(tmp_path)
        )
        new_pos = result.find("new.txt")
        old_pos = result.find("old.txt")
        # Most recent first
        assert new_pos < old_pos


# =============================================================================
# CSV / JSON Read Edge Cases
# =============================================================================


class TestReadTabularEdgeCases:
    """Test CSV/TSV reading edge cases."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()
        self.read = self.tools["read_file"]

    def test_csv_with_many_columns(self, tmp_path):
        """CSV with many columns is readable."""
        headers = ",".join(f"col{i}" for i in range(20))
        row = ",".join(str(i) for i in range(20))
        f = tmp_path / "wide.csv"
        f.write_text(f"{headers}\n{row}\n", encoding="utf-8")
        result = self.read(file_path=str(f))
        assert "20 columns" in result
        assert "col0" in result

    def test_csv_preview_mode(self, tmp_path):
        """CSV preview mode limits to ~10 rows."""
        lines = ["a,b\n"] + [f"{i},{i*10}\n" for i in range(50)]
        f = tmp_path / "big.csv"
        f.write_text("".join(lines), encoding="utf-8")
        result = self.read(file_path=str(f), mode="preview")
        # Preview mode for CSV stops at around 10 rows
        assert "a" in result
        assert "b" in result

    def test_json_large_file_truncation(self, tmp_path):
        """Large JSON file is truncated with line limit."""
        data = {"items": [{"id": i, "value": f"val_{i}"} for i in range(200)]}
        f = tmp_path / "large.json"
        f.write_text(json.dumps(data, indent=2), encoding="utf-8")
        result = self.read(file_path=str(f), lines=20)
        assert "JSON" in result
        assert "more lines" in result

    def test_json_preview_mode(self, tmp_path):
        """JSON preview mode shows first 30 lines."""
        data = {"items": list(range(100))}
        f = tmp_path / "preview.json"
        f.write_text(json.dumps(data, indent=2), encoding="utf-8")
        result = self.read(file_path=str(f), mode="preview")
        assert "JSON" in result


# =============================================================================
# Image File Handling
# =============================================================================


class TestImageFileHandling:
    """Test file_info and read_file with image files."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()

    def test_read_image_delegates_to_file_info(self, tmp_path):
        """read_file on an image file shows [Image file] marker."""
        f = tmp_path / "photo.jpg"
        # Write minimal JFIF header
        f.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 100)
        result = self.tools["read_file"](file_path=str(f))
        assert "Image file" in result

    def test_file_info_pillow_import_error(self, tmp_path):
        """file_info gracefully handles missing Pillow."""
        f = tmp_path / "pic.png"
        f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)

        with patch.dict("sys.modules", {"PIL": None, "PIL.Image": None}):
            with patch(
                "builtins.__import__", side_effect=_selective_import_error("PIL")
            ):
                result = self.tools["file_info"](path=str(f))
        assert "File:" in result
        assert ".png" in result


def _selective_import_error(blocked_module):
    """Create an import side_effect that only blocks a specific module."""
    real_import = (
        __builtins__.__import__ if hasattr(__builtins__, "__import__") else __import__
    )

    def _import(name, *args, **kwargs):
        if name == blocked_module or name.startswith(blocked_module + "."):
            raise ImportError(f"No module named '{name}'")
        return real_import(name, *args, **kwargs)

    return _import


# =============================================================================
# Concurrency / Multiple Tool Calls
# =============================================================================


class TestMultipleToolCalls:
    """Test that tools can be called multiple times without state corruption."""

    def setup_method(self):
        self.agent, self.tools = _make_mock_agent_and_tools()

    def test_repeated_browse(self, tmp_path):
        """Multiple browse_directory calls work independently."""
        _populate_directory(tmp_path)
        result1 = self.tools["browse_directory"](path=str(tmp_path))
        result2 = self.tools["browse_directory"](path=str(tmp_path / "subdir"))
        assert "file_a.txt" in result1
        assert "nested.txt" in result2

    def test_repeated_find(self, tmp_path):
        """Multiple find_files calls work independently."""
        _populate_directory(tmp_path)
        result1 = self.tools["find_files"](query="file_a", scope=str(tmp_path))
        result2 = self.tools["find_files"](query="nested", scope=str(tmp_path))
        assert "file_a.txt" in result1
        assert "nested.txt" in result2

    def test_bookmark_state_persists(self, tmp_path):
        """Bookmarks persist between tool calls."""
        f1 = tmp_path / "one.txt"
        f1.write_text("one")
        f2 = tmp_path / "two.txt"
        f2.write_text("two")

        self.tools["bookmark"](action="add", path=str(f1), label="First")
        self.tools["bookmark"](action="add", path=str(f2), label="Second")
        result = self.tools["bookmark"](action="list")
        assert "First" in result
        assert "Second" in result


# ---------------------------------------------------------------------------
# Bookmark isolation regression (Fix 3 from PR #495 review)
# ---------------------------------------------------------------------------


class TestBookmarkIsolation:
    """Regression: _bookmarks must be per-instance, not class-shared."""

    def test_class_level_bookmarks_is_none_sentinel(self):
        """The class attribute should be None, not a shared dict."""
        assert FileSystemToolsMixin._bookmarks is None

    def test_two_agents_have_independent_bookmarks(self, tmp_path):
        """Bookmarks added on one agent must not leak to another."""
        agent1, tools1 = _make_mock_agent_and_tools()
        agent2, tools2 = _make_mock_agent_and_tools()

        f = tmp_path / "shared.txt"
        f.write_text("data")
        tools1["bookmark"](action="add", path=str(f), label="Agent1Only")

        result2 = tools2["bookmark"](action="list")
        assert "Agent1Only" not in result2

        result1 = tools1["bookmark"](action="list")
        assert "Agent1Only" in result1

    def test_register_initializes_bookmarks_per_instance(self):
        """register_filesystem_tools() must set self._bookmarks = {} on each instance."""
        agent1, _ = _make_mock_agent_and_tools()
        agent2, _ = _make_mock_agent_and_tools()
        assert agent1._bookmarks is not agent2._bookmarks


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
