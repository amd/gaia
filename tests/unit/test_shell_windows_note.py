# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""run_shell_command says on Windows that cmd.exe runs it, and which Unix tools are missing.

Seen in an eval run: ``cmd 2>&1 | tail`` failed on Windows with "'tail' is not
recognized", the model counted the run as a failure, and GAIA's own hint had
suggested that very spelling.
"""

from __future__ import annotations

import pytest

import gaia.agents.tools.shell_tools as st


def _note(monkeypatch, os_name, installed):
    monkeypatch.setattr(st.os, "name", os_name)
    monkeypatch.setattr(
        st.shutil, "which", lambda name: f"/bin/{name}" if name in installed else None
    )
    return st.windows_shell_note()


def test_no_note_off_windows(monkeypatch):
    assert _note(monkeypatch, "posix", set()) == ""


def test_windows_names_the_missing_tools(monkeypatch):
    note = _note(monkeypatch, "nt", {"sed"})

    assert "cmd.exe" in note
    assert "tail/head/awk" in note
    assert "sed" not in note
    assert "findstr" in note


def test_windows_with_every_tool_installed_names_none(monkeypatch):
    note = _note(monkeypatch, "nt", set(st._UNIX_TEXT_TOOLS))

    assert note == " Windows: cmd.exe."


def test_the_note_ends_the_first_line(monkeypatch):
    monkeypatch.setattr(st, "windows_shell_note", lambda: " NOTE.")

    def tool():
        """First line.

        More.
        """

    assert st._with_windows_note(tool).__doc__.splitlines()[0] == "First line. NOTE."


@pytest.mark.parametrize("os_name", ["nt", "posix"])
def test_the_description_stays_in_budget_with_the_longest_note(monkeypatch, os_name):
    from gaia.agents.base.tools import _TOOL_REGISTRY, TOOL_DESCRIPTION_ALLOWANCES

    _note(monkeypatch, os_name, set())
    saved = dict(_TOOL_REGISTRY)
    try:

        class Host(st.ShellToolsMixin):
            pass

        Host().register_shell_tools()
        description = _TOOL_REGISTRY["run_shell_command"]["description"]
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)

    assert len(description) <= TOOL_DESCRIPTION_ALLOWANCES["run_shell_command"]
