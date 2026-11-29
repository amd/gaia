# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A find_files hit list says when it is not a count.

Asked to count the .py files in a chat, a model reported "25": the tool had
stopped at max_results and said only "Found 25 result(s)".
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from gaia.agents.tools.filesystem_tools import FileSystemToolsMixin
from gaia.security import PathValidator


class _Index:
    """Index rows wherever the test puts them."""

    def __init__(self, paths):
        self._rows = [
            {"path": str(p), "size": 1, "modified_at": "2026-11-29"} for p in paths
        ]

    def query_files(self, **_kwargs):
        return list(self._rows)


def _find_files(allowed, index=None):
    class Host(FileSystemToolsMixin):
        def __init__(self):
            self._web_client = None
            self._path_validator = PathValidator(allowed_paths=allowed)
            self._fs_index = index
            self._tools = {}
            self._bookmarks = {}

    registered = {}

    def mock_tool(atomic=True, **_kwargs):
        def decorator(func):
            registered[func.__name__] = func
            return func

        return decorator

    with patch("gaia.agents.base.tools.tool", mock_tool):
        Host().register_filesystem_tools()
    return registered["find_files"]


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = home / "proj"
    project.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(project)
    return project


def test_a_list_cut_at_max_results_says_it_is_not_a_total(project):
    for i in range(30):
        (project / f"m{i:02}.py").write_text("x = 1\n")

    out = _find_files([str(project)])("*.py", scope="cwd", max_results=25)

    first = out.splitlines()[0]
    assert first.startswith("Found more than 25 result(s); listed are the first 25.")
    assert "25 is where the list stops, not a total" in first
    assert not first.endswith(":")
    assert out.count(".py (") == 25


def test_exactly_max_results_matches_is_a_full_count_not_a_cut_list(project):
    for i in range(25):
        (project / f"m{i:02}.py").write_text("x = 1\n")

    out = _find_files([str(project)])("*.py", scope="cwd", max_results=25)

    assert out.splitlines()[0] == "Found 25 result(s):"


def test_a_cut_index_list_says_so_and_a_full_one_does_not(project):
    rows = [project / f"report_{i:02}.txt" for i in range(6)]
    for path in rows:
        path.write_text("numbers\n")

    cut = _find_files([str(project)], index=_Index(rows))(
        "report", scope=str(project), max_results=5
    )
    full = _find_files([str(project)], index=_Index(rows[:5]))(
        "report", scope=str(project), max_results=5
    )

    assert cut.splitlines()[0].startswith(
        "Found more than 5 result(s) from index; listed are the first 5."
    )
    assert cut.count("report_") == 5
    assert full.splitlines()[0] == "Found 5 result(s) from index:"


def test_a_named_folder_is_never_steered_away_from(project, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "a.csv").write_text("x\n")

    out = _find_files([str(project), str(data)])("*.csv", scope=str(data))

    assert "search with scope='cwd'" not in out
    assert out.splitlines()[0] == "Found 1 result(s):"


def test_a_complete_list_reads_as_before(project):
    for name in ("a.py", "b.py", "c.py"):
        (project / name).write_text("x = 1\n")

    out = _find_files([str(project)])("*.py", scope="cwd")

    assert out.splitlines()[0] == "Found 3 result(s):"


def test_hits_outside_the_chats_folders_are_counted_apart(project, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    inside = [project / "report.txt", project / "report_2.txt"]
    outside = [elsewhere / "report_old.txt"]
    for path in inside + outside:
        path.write_text("numbers\n")

    out = _find_files([str(project)], index=_Index(inside + outside))(
        "report", scope="smart"
    )

    first = out.splitlines()[0]
    assert first.startswith("Found 3 result(s) from index. Note:")
    assert first.endswith(".")
    assert f"2 of them are in this chat's folders ({project.resolve()})" in first
    assert "search with scope='cwd'" in first


def test_a_cwd_search_never_claims_hits_are_elsewhere(project):
    (project / "a.py").write_text("x = 1\n")

    out = _find_files([str(project)])("*.py", scope="cwd")

    assert "elsewhere" not in out
