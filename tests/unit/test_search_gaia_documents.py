# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""File search must look in GAIA's own documents folder.

GAIA saves files to ``~/.gaia/documents``, but every walker skips dot-folders,
so ``find_files(scope="home")`` and ``scope="everywhere"`` both reported a file
GAIA itself wrote as missing. Other dot-folders stay skipped. The home folder
and ``GAIA_HOME`` are temp dirs, so these never touch the real home.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.file_tools import FileSearchToolsMixin
from gaia.agents.tools.search_scope import hidden_granted_roots
from tests.unit.filesystem_tool_helpers import Sandbox, find_files_in


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home whose GAIA documents folder and ``.cache`` each hold a draft."""
    home = (tmp_path / "home").resolve()
    project = home / "code" / "proj"
    project.mkdir(parents=True)
    (project / "readme.md").write_text("project\n")
    documents = home / ".gaia" / "documents"
    documents.mkdir(parents=True)
    (documents / "old_draft.txt").write_text("quarterly zebra plan\n")
    cache = home / ".cache"
    cache.mkdir()
    (cache / "old_draft.txt").write_text("quarterly zebra plan\n")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("GAIA_HOME", str(home / ".gaia"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.chdir(project)
    return home


def _draft(home):
    return str(home / ".gaia" / "documents" / "old_draft.txt")


@pytest.mark.parametrize("scope", ["home", "everywhere"])
def test_find_files_searches_gaia_documents(home, scope):
    result = find_files_in(home)("old_draft.txt", scope=scope)

    assert _draft(home) in result
    assert result.count("old_draft.txt") == 1, result
    assert str(home / ".cache") not in result


def test_content_search_reads_gaia_documents(home):
    result = find_files_in(home)("zebra", search_type="content", scope="home")

    assert _draft(home) in result
    assert str(home / ".cache") not in result


def test_granted_folder_inside_a_dot_folder_is_searched(home):
    notes = home / ".config" / "notes"
    notes.mkdir(parents=True)
    (notes / "todo_list.md").write_text("x\n")

    result = find_files_in(home, notes)("todo_list", scope="home")

    assert str(notes / "todo_list.md") in result


def test_nested_grants_return_each_file_once(home):
    gaia = home / ".gaia"
    result = find_files_in(home, gaia, gaia / "documents")("old_draft", scope="home")

    assert result.count(_draft(home)) == 1, result


def test_documents_outside_the_scope_are_not_added(home):
    project = home / "code" / "proj"

    result = find_files_in(project)("old_draft", scope="cwd")

    assert "No files found" in result
    assert hidden_granted_roots(Sandbox(project), [project]) == []


def test_relocated_gaia_home_is_searched(home, monkeypatch):
    elsewhere = home / ".local" / "gaia-state"
    (elsewhere / "documents").mkdir(parents=True)
    (elsewhere / "documents" / "moved_draft.txt").write_text("x\n")
    monkeypatch.setenv("GAIA_HOME", str(elsewhere))

    result = find_files_in(home)("moved_draft", scope="home")

    assert str(elsewhere / "documents" / "moved_draft.txt") in result


def test_find_files_keeps_a_tilde_introduced_by_a_variable(home, monkeypatch):
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(home))
    monkeypatch.setenv("GAIA_HOME", "$PROFILE_DIR")
    monkeypatch.setenv("PROFILE_DIR", "~/.gaia")
    selected = Path.cwd() / "~" / ".gaia" / "documents" / "old_draft.txt"
    selected.parent.mkdir(parents=True)
    selected.write_text("current draft\n")

    result = find_files_in(home)("old_draft.txt", scope="home")

    assert str(selected) in result
    assert _draft(home) not in result


def test_search_file_finds_gaia_documents(home):
    mixin = FileSearchToolsMixin()
    mixin.path_validator = Sandbox(home)
    saved = dict(_TOOL_REGISTRY)
    try:
        mixin.register_file_search_tools()
        search_file = _TOOL_REGISTRY["search_file"]["function"]
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)

    result = search_file("old_draft.txt")

    assert result["status"] == "success", result
    assert result["files"] == [_draft(home)]
