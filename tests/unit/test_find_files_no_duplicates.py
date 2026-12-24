# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A file found under two search roots is listed once.

The default ``smart`` scope searches the working folder and then the home
folder, so a working folder under home was walked twice and every match in it
was listed twice, using up the result limit on repeats.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.unit.filesystem_tool_helpers import find_files_in


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home whose working folder is a project inside it."""
    home = (tmp_path / "home").resolve()
    project = home / "code" / "proj"
    project.mkdir(parents=True)
    (project / "notes_a.md").write_text("alpha needle\n")
    (project / "notes_b.md").write_text("beta needle\n")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(project)
    return home


def _listed(out):
    return re.findall(r"^\s+\d+\. (\S+)", out, flags=re.M)


@pytest.mark.parametrize("search_type", ["name", "content"])
def test_a_working_folder_under_home_lists_each_file_once(home, search_type):
    query = "notes_*" if search_type == "name" else "needle"
    out = find_files_in(home)(query, scope="smart", search_type=search_type)
    listed = _listed(out)
    assert sorted(listed) == sorted(set(listed)), out
    assert len(listed) == 2, out
    assert out.startswith("Found 2 result(s)"), out
