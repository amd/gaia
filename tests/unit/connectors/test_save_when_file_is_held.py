# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""On Windows a scanner or reader can hold a connector file for a moment; a save waits it out."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from gaia.connectors import accounts, activations, grants, mcp_server, vault
from gaia.daemon import paths

SAVES = {
    "accounts": lambda home: accounts._save_index({"connectors": {}}),
    "activations": lambda home: activations._save_activations_locked({}),
    "grants": lambda home: grants._save_grants_locked({}),
    "mcp_server": lambda home: mcp_server._write_mcp_servers_json({}),
    "vault": lambda home: vault._write_private(home / "vault" / "v.enc", b"x"),
}


@pytest.fixture
def held_file(monkeypatch, tmp_path):
    """Refuses the first ``times`` renames, as Windows does while the file is open."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / ".gaia"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setattr(paths, "_is_windows", lambda: True)
    monkeypatch.setattr(paths, "_WINDOWS_REPLACE_INITIAL_DELAY", 0)
    real = os.replace
    state = {"times": 0, "saved": []}

    def replace(source, target):
        if state["times"] > 0:
            state["times"] -= 1
            raise PermissionError(5, "Access is denied")
        real(source, target)
        state["saved"].append(os.fspath(target))

    monkeypatch.setattr(os, "replace", replace)
    return state


@pytest.mark.parametrize("store", sorted(SAVES))
def test_a_save_outlasts_a_briefly_held_file(store, held_file, tmp_path):
    held_file["times"] = 2
    SAVES[store](tmp_path)
    (saved,) = held_file["saved"]
    assert saved.startswith(str(tmp_path))
    assert os.path.exists(saved)


@pytest.mark.parametrize("store", sorted(SAVES))
def test_a_file_held_for_good_still_fails_and_leaves_no_temp_file(
    store, held_file, tmp_path
):
    held_file["times"] = 1000
    with pytest.raises(PermissionError):
        SAVES[store](tmp_path)
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


LOADS = {
    "accounts": accounts._load_index,
    "activations": activations.load_activations,
    "grants": grants.load_grants,
    "mcp_server": mcp_server._read_mcp_servers_json,
}


@pytest.mark.parametrize("store", sorted(LOADS))
def test_a_read_outlasts_a_save_in_progress(store, held_file, tmp_path, monkeypatch):
    SAVES[store](tmp_path)
    real = Path.read_text
    refusals = [PermissionError(13, "Permission denied")] * 2

    def read_text(self, *args, **kwargs):
        if refusals:
            raise refusals.pop()
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)
    LOADS[store]()
    assert refusals == []
