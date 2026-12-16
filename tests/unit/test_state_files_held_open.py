# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Saving and reading GAIA's state files while something else has them open.

Windows refuses to rename onto an open file, and to open a file mid-rename. A
reader in another thread or an antivirus scanner does either for a moment, so
each writer and reader here must wait that out instead of failing.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path

import pytest

HOLD_SECONDS = 0.2


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    # The test session shares one policy file; "Local only" must not outlive a test.
    monkeypatch.setenv("GAIA_POLICY_FILE", str(tmp_path / "policy.json"))
    return tmp_path


def _grants(home, n):
    from gaia.connectors import grants

    grants._save_grants_locked({"google": {"agent": [f"scope-{n}"]}})
    return grants._grants_path()


def _activations(home, n):
    from gaia.connectors import activations

    activations._save_activations_locked({"mcp": {f"agent-{n}": True}})
    return activations.activations_path()


def _accounts(home, n):
    from gaia.connectors import accounts

    accounts._save_index({"version": 1, "connectors": {f"c{n}": {}}})
    return accounts.index_path()


def _mcp_servers(home, n):
    from gaia.connectors import mcp_server

    mcp_server._write_mcp_servers_json({"server": {"command": f"run-{n}"}})
    return mcp_server._mcp_servers_path()


def _vault(home, n):
    from gaia.connectors import vault

    vault._write_private(home / "vault.enc", f"v{n}".encode())
    return home / "vault.enc"


def _browser_session(home, n):
    from gaia.browser import session

    session._write_private(home / "site.bin", f"v{n}".encode())
    return home / "site.bin"


def _automations(home, n):
    from gaia.automations import files

    files.write_json(home / "automations.json", {"n": n})
    return home / "automations.json"


def _snapshot_manifest(home, n):
    from gaia.agents.base import file_snapshots

    file_snapshots._write_json_atomic(home / "manifest.json", {"n": n})
    return home / "manifest.json"


def _undone_file(home, n):
    from gaia.agents.base import file_snapshots

    source = home / "saved.before"
    source.write_text(f"v{n}", encoding="utf-8")
    file_snapshots._restore_file(home / "report.txt", source, None)
    return home / "report.txt"


def _engineering(home, n):
    from gaia.engineering import store

    store.atomic_json(home / "engineering" / "job.json", {"n": n})
    return home / "engineering" / "job.json"


def _gpu_memory(home, n):
    from gaia.llm import gpu_memory

    gpu_memory._save_state({"setting_gb": n})
    return gpu_memory._state_path()


def _network_policy(home, n):
    from gaia.llm import local_only

    local_only.set_policy("local_ai_only" if n == 2 else "cloud_allowed")
    return local_only.policy_path()


def _known_models(home, n):
    from gaia.llm import fireworks_known_models

    fireworks_known_models._write(home, {f"model-{n}": {}})
    return home / fireworks_known_models._USER_MODELS


def _lemonade_config(home, n):
    from gaia.llm.lemonade_embedded import EmbeddedLemonade

    manager = EmbeddedLemonade(home=home)
    path = manager.config_dir / "config.json"
    if n == 1:
        # Lemonade's own key, which GAIA's rewrite keeps.
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"cloud_providers": []}', encoding="utf-8")
    else:
        manager.write_config()
    return path


def _skill_preferences(home, n):
    from gaia.skills.preferences import SkillPreferenceStore

    SkillPreferenceStore(home).update("summarize", {"length": n})
    return home / "summarize.json"


def _whats_new(home, n):
    from gaia.ui import whats_new

    whats_new._save(whats_new.state_path(), {"version": n})
    return whats_new.state_path()


def _transcript_checkpoint(home, n):
    from gaia.audio import transcript_analysis

    transcript_analysis._save_checkpoint(home / "notes.json", "key", {str(n): {}})
    return home / "notes.json"


WRITERS = [
    _grants,
    _activations,
    _accounts,
    _mcp_servers,
    _vault,
    _browser_session,
    _automations,
    _snapshot_manifest,
    _undone_file,
    _engineering,
    _gpu_memory,
    _network_policy,
    _known_models,
    _lemonade_config,
    _skill_preferences,
    _whats_new,
    _transcript_checkpoint,
]


@pytest.fixture
def accounts_in_home(home, monkeypatch):
    """The account list lives per OS user, not per GAIA_HOME."""
    from gaia.connectors import accounts

    monkeypatch.setattr(accounts, "index_path", lambda: home / "accounts.json")


@pytest.mark.parametrize("save", WRITERS, ids=lambda f: f.__name__.strip("_"))
def test_a_save_waits_for_a_reader_to_let_go(home, accounts_in_home, save):
    target = save(home, 1)
    before = target.read_bytes()
    reader = open(target, "rb")  # pylint: disable=consider-using-with
    threading.Timer(HOLD_SECONDS, reader.close).start()

    save(home, 2)

    assert target.read_bytes() != before, "the new state was not written"


def test_the_ui_records_a_loaded_model_while_the_record_is_open(home, monkeypatch):
    from gaia.ui import _chat_helpers

    monkeypatch.setattr(_chat_helpers, "_models_loaded_here", {"one"})
    _chat_helpers._save_owned_models()
    path = _chat_helpers._owned_models_path()
    reader = open(path, "rb")  # pylint: disable=consider-using-with
    threading.Timer(HOLD_SECONDS, reader.close).start()

    _chat_helpers.note_model_loaded("two")

    # This writer logs a failed save instead of raising it.
    assert json.loads(path.read_text(encoding="utf-8")) == ["one", "two"]


@pytest.fixture
def saved_on(monkeypatch):
    """Which threads each connector file was saved from, and whether a loop ran there."""
    from gaia.connectors import activations, grants, mcp_server

    on_loop = {}

    def spy(module):
        real = module.replace_retrying

        def replace(src, target):
            try:
                asyncio.get_running_loop()
                on_loop[Path(target).name] = True
            except RuntimeError:
                on_loop.setdefault(Path(target).name, False)
            real(src, target)

        monkeypatch.setattr(module, "replace_retrying", replace)

    for module in (activations, grants, mcp_server):
        spy(module)
    return on_loop


def test_connector_saves_never_wait_on_the_event_loop(home, monkeypatch, saved_on):
    """A wait there would freeze every chat and page the server is streaming."""
    from gaia.connectors import grants, mcp_server
    from gaia.ui.routers import connectors as router

    mcp_server._write_mcp_servers_json({"mine": {"command": "run"}})
    grants._save_grants_locked({"mine": {"installed:gaia": []}})
    saved_on.clear()

    async def change_everything():
        await router.put_activation(
            "mine", "installed:gaia", router.ActivationRequest(scopes=[])
        )
        await router.delete_activation("mine", "installed:gaia")
        await router.delete_grant("mine", "installed:gaia")
        await mcp_server.McpServerHandler().set_enabled("mine", False)

    asyncio.run(change_everything())

    assert saved_on == {
        "activations.json": False,
        "grants.json": False,
        "mcp_servers.json": False,
    }


def test_two_connector_changes_at_once_keep_both(home):
    from gaia.connectors import mcp_server

    mcp_server._write_mcp_servers_json({n: {"command": "run"} for n in "abcdef"})
    handler = mcp_server.McpServerHandler()

    async def disable_all():
        await asyncio.gather(*(handler.set_enabled(n, False) for n in "abcdef"))

    asyncio.run(disable_all())

    servers = mcp_server._read_mcp_servers_json()
    assert [servers[n]["disabled"] for n in "abcdef"] == [True] * 6


def _hold_exclusively(path: Path, seconds: float) -> None:
    """Deny every other open of *path* for *seconds*, as a rename in progress does."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    generic_read, open_existing = 0x80000000, 3
    handle = kernel32.CreateFileW(
        str(path), generic_read, 0, None, open_existing, 0, None
    )
    assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()
    threading.Timer(seconds, kernel32.CloseHandle, (handle,)).start()


def _read_grants(path):
    from gaia.connectors import grants

    return grants.load_grants()


def _read_activations(path):
    from gaia.connectors import activations

    return activations.load_activations()


def _read_accounts(path):
    from gaia.connectors import accounts

    return accounts._load_index()


def _read_mcp_servers(path):
    from gaia.connectors import mcp_server

    return mcp_server._read_mcp_servers_json()


def _read_automations(path):
    from gaia.automations import files

    return files.read_json(path, "")


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses a second open")
@pytest.mark.parametrize(
    "save, read",
    [
        pytest.param(_grants, _read_grants, id="grants"),
        pytest.param(_activations, _read_activations, id="activations"),
        pytest.param(_accounts, _read_accounts, id="accounts"),
        pytest.param(_mcp_servers, _read_mcp_servers, id="mcp_servers"),
        pytest.param(_automations, _read_automations, id="automations"),
    ],
)
def test_a_read_waits_for_a_save_to_finish(home, accounts_in_home, save, read):
    path = save(home, 1)
    expected = read(path)
    _hold_exclusively(path, 0.05)

    assert read(path) == expected
