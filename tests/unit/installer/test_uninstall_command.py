# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Tests for ``gaia uninstall`` (gaia.installer.uninstall_command).

The tests use ``pyfakefs`` to construct a fake filesystem so we can verify
the removal behavior without touching real user data, and work the same on
POSIX-style and Windows-style paths.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import List

import pytest

from gaia.installer import uninstall_command as uc

# The autouse stub below replaces it; the credential-store tests call this one.
_REAL_CLEAR_CREDENTIALS = uc._clear_credentials

# Import before pyfakefs starts: it unloads modules first imported under a fake
# filesystem, which would orphan the monkeypatched EmbeddedLemonade.status.
from gaia.llm import lemonade_embedded

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ns(**kwargs) -> argparse.Namespace:
    """Build an argparse.Namespace with the standard uninstall flag defaults."""
    defaults = dict(
        venv=False,
        purge=False,
        purge_lemonade=False,
        purge_models=False,
        purge_hf_cache=False,
        dry_run=False,
        yes=False,
    )
    defaults.update(kwargs)
    return argparse.Namespace(**defaults)


class _Capture:
    """Tiny printer stand-in that captures every line written to it."""

    def __init__(self) -> None:
        self.lines: List[str] = []

    def __call__(self, msg: str = "") -> None:
        self.lines.append(msg)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def _seed_gaia_tree(home: Path) -> None:
    """Create a fake ``~/.gaia`` tree covering every Tier-3 path."""
    gaia = home / ".gaia"
    gaia.mkdir(parents=True, exist_ok=True)

    venv = gaia / "venv"
    (venv / "bin").mkdir(parents=True, exist_ok=True)
    (venv / "bin" / "python").write_text("#!/bin/sh\n")
    (venv / "pyvenv.cfg").write_text("home = /fake\n")

    chat = gaia / "chat"
    chat.mkdir(parents=True, exist_ok=True)
    (chat / "history.db").write_text("fake-db")

    docs = gaia / "documents"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "note.txt").write_text("keep me? no")

    (gaia / "electron-config.json").write_text("{}")
    (gaia / "gaia.log").write_text("log line")
    (gaia / "electron-install-state.json").write_text('{"state":"done"}')
    (gaia / "electron-install.log").write_text("install log")

    # Neighbour file we should NEVER remove (makes sure we don't nuke the
    # whole ~/.gaia directory).
    (gaia / "mcp_servers.json").write_text("{}")


def _seed_models_cache(home: Path) -> Path:
    models = home / ".cache" / "lemonade" / "models"
    models.mkdir(parents=True, exist_ok=True)
    (models / "Qwen3-0.6B-GGUF.gguf").write_text("fake model bytes")
    # Sibling directory that must NOT be removed (we only target models/).
    other = home / ".cache" / "lemonade" / "logs"
    other.mkdir(parents=True, exist_ok=True)
    (other / "lemonade.log").write_text("logs")
    return models


@pytest.fixture(autouse=True)
def _no_inherited_gaia_env(monkeypatch):
    """Tests opt in to GAIA's home variables; the caller's must not leak."""
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.delenv("GAIA_CONFIG_FILE", raising=False)
    monkeypatch.delenv("GAIA_DAEMON_HOME", raising=False)


@pytest.fixture(autouse=True)
def cleared_credentials(monkeypatch):
    """Never reach the real OS credential store; record each clear instead."""
    calls: List[str] = []

    def _fake_clear(printer=print):
        calls.append("cleared")
        printer("  [removed] GAIA's sign-ins and API keys (gaia.connections)")
        return True

    monkeypatch.setattr(uc, "_clear_credentials", _fake_clear)
    return calls


@pytest.fixture
def fake_home(fs, monkeypatch):
    """Return a fake ``~`` on ``pyfakefs`` and patch ``Path.home`` to use it."""
    home = Path("/fake/home/user")
    fs.create_dir(home)
    monkeypatch.setattr(Path, "home", lambda: home)
    # Keep every cache under the fake home; Windows would use the real AppData.
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    # Auto-yes path: default to interactive-tty FALSE so prompts never block.
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    return home


# ---------------------------------------------------------------------------
# Plan construction
# ---------------------------------------------------------------------------


class TestBuildPlan:
    def test_no_flags_yields_empty_plan(self, fake_home):
        plan = uc.build_plan(
            venv=False,
            purge=False,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        assert plan.is_empty()

    def test_venv_only_lists_just_venv(self, fake_home):
        plan = uc.build_plan(
            venv=True,
            purge=False,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        assert plan.unique_paths() == [fake_home / ".gaia" / "venv"]
        assert not plan.purge_lemonade
        assert plan.purge_models_path is None

    def test_purge_implies_venv_and_adds_everything(self, fake_home):
        plan = uc.build_plan(
            venv=True,  # both passed, --purge wins
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        gaia = fake_home / ".gaia"
        assert plan.unique_paths() == [
            gaia / "venv",
            gaia / "chat",
            gaia / "documents",
            gaia / "lemonade",
            *(gaia / name for name in uc._USER_DATA_NAMES),
            gaia / "electron-config.json",
            gaia / "gaia.log",
            gaia / "gaia.log.lock",
            gaia / "electron-install-state.json",
            gaia / "electron-install.log",
            gaia / "electron-install.log.prev",
            gaia / "electron-main.log",
            gaia / "electron-updater.log",
            gaia / "electron-startup-failures.json",
            gaia / "bin",
            gaia / "core",
            gaia / "app-core",
            gaia / "traces",
            gaia / "email",
            gaia / "host",
            gaia / "daemon.lock",
        ]
        assert plan.stop_daemon
        assert plan.clear_credentials

    def test_purge_removes_file_snapshots_and_the_previous_install_log(self, fake_home):
        """Undo snapshots are copies of the user's own files; purge leaves none."""
        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        gaia = fake_home / ".gaia"
        paths = plan.unique_paths()
        assert gaia / "snapshots" in paths
        assert gaia / "electron-install.log.prev" in paths

    def test_purge_includes_rotated_gaia_logs(self, fake_home, fs):
        gaia = fake_home / ".gaia"
        fs.create_file(gaia / "gaia.log")
        fs.create_file(gaia / "gaia.log.1")
        fs.create_file(gaia / "gaia.log.2")
        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        paths = plan.unique_paths()
        assert gaia / "gaia.log.1" in paths
        assert gaia / "gaia.log.2" in paths

    def test_purge_includes_rotated_logs_when_live_log_is_absent(self, fake_home, fs):
        # Live gaia.log is gone (e.g. the user deleted it) but rotated backups
        # remain; purge must still remove them (#4668 review).
        gaia = fake_home / ".gaia"
        fs.create_file(gaia / "gaia.log.1")
        fs.create_file(gaia / "gaia.log.2")
        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        paths = plan.unique_paths()
        assert gaia / "gaia.log.1" in paths
        assert gaia / "gaia.log.2" in paths

    def test_purge_models_populates_path(self, fake_home):
        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=True,
            home=fake_home,
        )
        assert plan.purge_models_path == (fake_home / ".cache" / "lemonade" / "models")


# ---------------------------------------------------------------------------
# Dry-run smoke tests: every flag combination, no filesystem changes
# ---------------------------------------------------------------------------


class TestDryRun:
    @pytest.mark.parametrize(
        "kwargs,expected_substrings",
        [
            (dict(venv=True, dry_run=True), [".gaia/venv"]),
            (
                dict(purge=True, dry_run=True),
                [
                    ".gaia/venv",
                    ".gaia/chat",
                    ".gaia/documents",
                    "electron-config.json",
                    "gaia.log",
                    "electron-install-state.json",
                    "electron-install.log",
                ],
            ),
            (
                dict(
                    purge=True,
                    purge_lemonade=True,
                    purge_models=True,
                    dry_run=True,
                ),
                [
                    ".gaia/venv",
                    ".cache/lemonade/models",
                    "Lemonade Server",
                ],
            ),
        ],
    )
    def test_dry_run_lists_expected_paths_and_changes_nothing(
        self, fake_home, kwargs, expected_substrings
    ):
        _seed_gaia_tree(fake_home)
        _seed_models_cache(fake_home)
        captured = _Capture()

        exit_code = uc.run(_ns(**kwargs), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        # The needles use "/"; Windows prints its own separator.
        output = captured.text.replace("\\", "/")
        for needle in expected_substrings:
            assert (
                needle in output
            ), f"missing {needle!r} in dry-run output:\n{captured.text}"
        # Filesystem must be unchanged.
        gaia = fake_home / ".gaia"
        assert (gaia / "venv" / "bin" / "python").exists()
        assert (gaia / "chat" / "history.db").exists()
        assert (gaia / "documents" / "note.txt").exists()
        assert (gaia / "electron-config.json").exists()
        assert (fake_home / ".cache" / "lemonade" / "models").exists()


# ---------------------------------------------------------------------------
# Real removal scenarios
# ---------------------------------------------------------------------------


class TestVenvRemoval:
    def test_removes_venv_only(self, fake_home):
        _seed_gaia_tree(fake_home)
        captured = _Capture()

        exit_code = uc.run(_ns(venv=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        gaia = fake_home / ".gaia"
        assert not (gaia / "venv").exists(), "venv should be gone"
        # Everything else under ~/.gaia must be untouched.
        assert (gaia / "chat" / "history.db").exists()
        assert (gaia / "documents" / "note.txt").exists()
        assert (gaia / "electron-config.json").exists()
        assert (gaia / "gaia.log").exists()
        assert (gaia / "mcp_servers.json").exists()
        assert gaia.exists()  # ~/.gaia itself must remain


class TestPurgeRemoval:
    def test_removes_all_tier3_paths_but_keeps_gaia_root(self, fake_home):
        _seed_gaia_tree(fake_home)
        embedded = fake_home / ".gaia" / "lemonade"
        embedded.mkdir()
        (embedded / "cache").mkdir()
        (embedded / "cache" / "backend.bin").write_bytes(b"backend")
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        gaia = fake_home / ".gaia"

        for sub in (
            "venv",
            "chat",
            "documents",
            "lemonade",
            "electron-config.json",
            "gaia.log",
            "electron-install-state.json",
            "electron-install.log",
        ):
            assert not (gaia / sub).exists(), f"{sub} should be gone"

        # The ~/.gaia directory itself MUST remain (other tools live here).
        assert gaia.exists()
        # And our neighbour file stays put.
        assert (gaia / "mcp_servers.json").exists()

    def test_does_not_touch_system_lemonade_without_opt_in(
        self, fake_home, monkeypatch
    ):
        """--purge alone must not run system-wide Lemonade removal."""
        _seed_gaia_tree(fake_home)
        _seed_models_cache(fake_home)

        called = {"n": 0}

        def _should_not_run(*_args, **_kwargs):
            called["n"] += 1
            return True

        monkeypatch.setattr(uc, "_remove_lemonade", _should_not_run)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert (
            called["n"] == 0
        ), "Lemonade removal must not run without --purge-lemonade"
        # Models cache stays (no --purge-models).
        assert (fake_home / ".cache" / "lemonade" / "models").exists()

    @pytest.mark.parametrize(
        "status",
        [
            SimpleNamespace(running=True, unresponsive_pid=None),
            SimpleNamespace(running=False, unresponsive_pid=4321),
        ],
        ids=["healthy", "unresponsive"],
    )
    def test_refuses_to_purge_a_live_embedded_instance(
        self, fake_home, monkeypatch, status
    ):
        monkeypatch.delenv("GAIA_HOME", raising=False)
        _seed_gaia_tree(fake_home)
        embedded = fake_home / ".gaia" / "lemonade"
        embedded.mkdir()
        (embedded / "state.json").write_text("{}")
        monkeypatch.setattr(
            lemonade_embedded.EmbeddedLemonade, "status", lambda self: status
        )
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured, home=fake_home)

        assert exit_code == uc.EXIT_ABORTED
        assert embedded.exists()
        assert (fake_home / ".gaia" / "chat" / "history.db").exists()
        assert "gaia lemonade embedded stop" in captured.text


def _seed_hub_download(folder: Path) -> Path:
    model = folder / "models--org--sample" / "snapshots" / "abc" / "model.gguf"
    model.parent.mkdir(parents=True)
    model.write_text("keep")
    return model


class TestPurgeModels:
    @pytest.fixture(autouse=True)
    def _isolate_services(self, monkeypatch):
        monkeypatch.setattr(uc, "_stop_daemon", lambda **kw: True)
        monkeypatch.setattr(
            uc, "_refuse_running_embedded_purge", lambda *a, **kw: False
        )
        monkeypatch.setattr(uc, "_read_user_path", lambda: ("", 2))

    @pytest.mark.parametrize(
        "location", ["default", "HF_HOME", "HF_HUB_CACHE", "setup"]
    )
    def test_shared_downloads_stop_before_purge(self, fake_home, monkeypatch, location):
        _seed_gaia_tree(fake_home)
        folder = fake_home / ".cache" / "huggingface" / "hub"
        if location == "HF_HOME":
            folder = fake_home / "custom" / "hub"
            monkeypatch.setenv("HF_HOME", str(folder.parent))
        elif location == "HF_HUB_CACHE":
            folder = fake_home / "hub-cache"
            monkeypatch.setenv("HF_HOME", str(fake_home / "unused"))
            monkeypatch.setenv("HF_HUB_CACHE", str(folder))
        elif location == "setup":
            folder = fake_home / "my downloads"
            (fake_home / ".gaia" / "config.json").write_text(
                json.dumps({"lemonade_models_dir": str(folder)})
            )
        download = folder / "models--org--example" / "sample.gguf"
        download.parent.mkdir(parents=True)
        download.write_text("also used by another app")
        for dry_run in (True, False):
            captured = _Capture()
            code = uc.run(
                _ns(purge=True, purge_models=True, yes=True, dry_run=dry_run),
                printer=captured,
            )
            assert code == (uc.EXIT_OK if dry_run else uc.EXIT_ABORTED)
            assert str(folder) in captured.text
            assert ("Would stop" if dry_run else "Stopped") in captured.text
            assert "No files were modified." in captured.text
            assert "Manage downloads and disk space" in captured.text
            assert "without --purge-models" in captured.text
            assert "(--purge-models)" not in captured.text
            assert "gaia uninstall: done." not in captured.text
            assert download.read_text() == "also used by another app"
            assert (fake_home / ".gaia" / "chat" / "history.db").exists()

    @pytest.mark.parametrize("shared", [False, True])
    def test_nested_legacy_model_counts_as_a_download(self, fake_home, shared):
        _seed_gaia_tree(fake_home)
        legacy = uc._lemonade_models_dir(fake_home)
        weights = legacy / "Qwen3-GGUF" / "q.gguf"
        weights.parent.mkdir(parents=True)
        weights.write_text("old model")
        if shared:
            kept = _seed_hub_download(uc._huggingface_cache_dir(fake_home))
        for dry in (True, False):
            captured = _Capture()
            code = uc.run(
                _ns(purge=True, purge_models=True, yes=True, dry_run=dry),
                printer=captured,
            )
            assert code == uc.EXIT_OK, captured.text
            assert f"(--purge-models) {legacy}" in captured.text
            assert "No download" not in captured.text
            assert weights.exists() == dry
            if shared:
                assert kept.read_text() == "keep"
                assert str(uc._huggingface_cache_dir(fake_home)) in captured.text

    def test_hub_only_cleanup_reports_nested_legacy_model(self, fake_home):
        _seed_gaia_tree(fake_home)
        legacy = uc._lemonade_models_dir(fake_home)
        model = legacy / "old-model" / "onnx" / "file.onnx"
        model.parent.mkdir(parents=True)
        model.write_text("keep")
        for dry in (True, False):
            captured = _Capture()
            code = uc.run(
                _ns(purge=True, purge_hf_cache=True, yes=True, dry_run=dry),
                printer=captured,
            )
            assert code == (uc.EXIT_OK if dry else uc.EXIT_ABORTED)
            assert str(legacy) in captured.text
            assert "No files were modified." in captured.text
            assert model.read_text() == "keep"
            assert (fake_home / ".gaia" / "chat" / "history.db").is_file()

    @pytest.mark.parametrize(
        "relative",
        [
            "datasets--org--corpus/snapshots/abc/rows.parquet",
            "spaces--org--demo/snapshots/abc/app.py",
            "datasets--org--corpus/blobs/" + "d" * 40,
        ],
    )
    def test_explicit_hub_purge_counts_non_model_downloads(self, fake_home, relative):
        _seed_gaia_tree(fake_home)
        hub = uc._huggingface_cache_dir(fake_home)
        download = hub / relative
        download.parent.mkdir(parents=True)
        download.write_text("download")
        chosen = fake_home / "shared"
        kept = _seed_hub_download(chosen)
        (fake_home / ".gaia" / "config.json").write_text(
            json.dumps({"lemonade_models_dir": str(chosen)})
        )
        # Other repository types matter only for an explicit whole-hub cleanup.
        assert not uc._has_downloads(hub)
        for dry in (True, False):
            captured = _Capture()
            code = uc.run(
                _ns(purge=True, purge_hf_cache=True, yes=True, dry_run=dry),
                printer=captured,
            )
            assert code == uc.EXIT_OK, captured.text
            assert "No download" not in captured.text
            assert f"(--purge-hf-cache) {hub}" in captured.text
            assert str(chosen) in captured.text
            assert kept.read_text() == "keep"
            assert download.exists() == dry

    def test_empty_legacy_folder_does_not_count_as_downloads(self, fake_home):
        _seed_gaia_tree(fake_home)
        (fake_home / ".cache" / "lemonade" / "models").mkdir(parents=True)
        hub = fake_home / ".cache" / "huggingface" / "hub"
        model = _seed_hub_download(hub)
        captured = _Capture()
        code = uc.run(_ns(purge=True, purge_models=True, yes=True), printer=captured)
        assert code == uc.EXIT_ABORTED
        assert "No downloads in the legacy Lemonade cache" in captured.text
        assert model.read_text() == "keep"

    def test_legacy_and_shared_downloads(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        legacy = _seed_models_cache(fake_home)
        hub = fake_home / ".cache" / "huggingface" / "hub"
        chosen = fake_home / "reused"
        config = fake_home / "choice.json"
        config.write_text(json.dumps({"lemonade_models_dir": str(chosen)}))
        monkeypatch.setenv("GAIA_CONFIG_FILE", str(config))
        downloads = {folder: _seed_hub_download(folder) for folder in (hub, chosen)}
        for dry_run in (True, False):
            captured = _Capture()
            code = uc.run(
                _ns(purge=True, purge_models=True, yes=True, dry_run=dry_run),
                printer=captured,
            )
            assert code == uc.EXIT_OK, captured.text
            assert f"(--purge-models) {legacy}" in captured.text
            assert legacy.exists() == dry_run
            for folder, model in downloads.items():
                assert str(folder) in captured.text
                assert model.read_text() == "keep"

    @pytest.mark.parametrize(
        "cache", ["missing", "empty", "locks", "empty_revision", "metadata", "refs"]
    )
    def test_hub_only_request_reports_custom_downloads(
        self, fake_home, cache, cleared_credentials
    ):
        _seed_gaia_tree(fake_home)
        hub = uc._huggingface_cache_dir(fake_home)
        if cache != "missing":
            hub.mkdir(parents=True)
        if cache == "locks":
            (hub / ".locks").mkdir()
        if cache == "refs":
            repo = hub / "datasets--org--old"
            (repo / "refs").mkdir(parents=True)
            (repo / "refs" / "main").write_text("old")
            (repo / "snapshots" / "empty").mkdir(parents=True)
        if cache in ("empty_revision", "metadata"):
            revision = hub / "models--org--old" / "snapshots" / "abc"
            revision.mkdir(parents=True)
            if cache == "metadata":
                (revision / ".download_manifest.json").write_text('{"files": []}')
                (revision / "config.json").write_text("{}")
        chosen = fake_home / "shared folder"
        model = _seed_hub_download(chosen)
        config = fake_home / ".gaia" / "config.json"
        config.write_text(json.dumps({"lemonade_models_dir": str(chosen)}))
        for dry in (True, False):
            captured = _Capture()
            code = uc.run(
                _ns(purge=True, purge_hf_cache=True, yes=True, dry_run=dry),
                printer=captured,
            )
            assert code == (uc.EXIT_OK if dry else uc.EXIT_ABORTED)
            assert str(chosen) in captured.text
            message = f"No downloads in the Hugging Face hub cache ({hub})"
            assert message in captured.text
            assert "legacy Lemonade cache" not in captured.text
            assert "No files were modified." in captured.text
            assert config.exists() and model.exists()
            assert not cleared_credentials

    @pytest.mark.parametrize("dry", [True, False])
    def test_hub_only_request_reports_old_lemonade_models(
        self, fake_home, dry, cleared_credentials
    ):
        _seed_gaia_tree(fake_home)
        legacy = _seed_models_cache(fake_home)
        captured = _Capture()
        code = uc.run(
            _ns(purge=True, purge_hf_cache=True, yes=True, dry_run=dry),
            printer=captured,
        )
        assert code == (uc.EXIT_OK if dry else uc.EXIT_ABORTED)
        assert str(legacy) in captured.text
        assert "No downloads in the Hugging Face hub cache" in captured.text
        assert "No files were modified." in captured.text
        assert (legacy / "Qwen3-0.6B-GGUF.gguf").is_file()
        assert (fake_home / ".gaia" / "chat" / "history.db").is_file()
        assert not cleared_credentials

    @pytest.mark.parametrize(
        "relative",
        [
            "model.GGUF",
            "models--org--sample/model.safetensors",
            "models--org--sample/snapshots/abc/onnx/model.onnx",
            "models--org--sample/snapshots/abc/test.gguf.partial",
            "models--org--sample/blobs/" + "d" * 64,
        ],
    )
    def test_model_files_are_reported(self, fake_home, relative):
        path = uc._huggingface_cache_dir(fake_home) / relative
        path.parent.mkdir(parents=True)
        path.write_text("model data")
        assert uc._has_downloads(uc._huggingface_cache_dir(fake_home))

    def test_empty_shared_cache_with_metadata_does_not_block(self, fake_home):
        _seed_gaia_tree(fake_home)
        hub = uc._huggingface_cache_dir(fake_home)
        (hub / ".locks" / "models--example--gone").mkdir(parents=True)
        (hub / "version.txt").write_text("1")
        repo = hub / "models--example--gone"
        (repo / "blobs").mkdir(parents=True)
        (repo / "snapshots").mkdir()
        (repo / "refs").mkdir()
        (repo / "refs" / "main").write_text("old")
        captured = _Capture()
        code = uc.run(_ns(purge=True, purge_models=True, yes=True), printer=captured)
        assert code == uc.EXIT_OK, captured.text
        assert "No downloaded models found" in captured.text
        assert "gaia uninstall: done." in captured.text
        assert (repo / "refs" / "main").read_text() == "old"
        assert not (fake_home / ".gaia" / "chat").exists()

    def test_unreadable_hub_reports_the_folder(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        hub = uc._huggingface_cache_dir(fake_home)
        check = uc._has_entries

        def denied(path):
            if path == hub:
                raise PermissionError(13, "Access denied", str(hub))
            return check(path)

        monkeypatch.setattr(uc, "_has_entries", denied)
        captured = _Capture()
        code = uc.run(_ns(purge=True, yes=True), printer=captured)
        assert code == uc.EXIT_ABORTED
        assert str(hub) in captured.text
        assert "permissions" in captured.text
        assert (fake_home / ".gaia" / "chat" / "history.db").exists()

    @pytest.mark.parametrize("purge_models", [False, True])
    def test_explicit_hub_cleanup_keeps_separate_setup_folder(
        self, fake_home, purge_models
    ):
        _seed_gaia_tree(fake_home)
        hub = fake_home / ".cache" / "huggingface" / "hub"
        chosen = fake_home / "reused"
        (fake_home / ".gaia" / "config.json").write_text(
            json.dumps({"lemonade_models_dir": str(chosen)})
        )
        _seed_hub_download(hub)
        model = _seed_hub_download(chosen)
        captured = _Capture()
        code = uc.run(
            _ns(purge=True, purge_models=purge_models, purge_hf_cache=True, yes=True),
            printer=captured,
        )
        assert code == uc.EXIT_OK, captured.text
        assert not hub.exists()
        assert str(chosen) in captured.text
        assert model.read_text() == "keep"
        assert "gaia uninstall: done." in captured.text

    @pytest.mark.parametrize("parent", ["legacy", "gaia"])
    def test_shared_folder_inside_a_purge_target_blocks_purge(self, fake_home, parent):
        _seed_gaia_tree(fake_home)
        legacy = _seed_models_cache(fake_home)
        chosen = (
            legacy if parent == "legacy" else fake_home / ".gaia" / "chat"
        ) / "shared"
        chosen.mkdir()
        (chosen / "download").write_text("keep")
        (fake_home / ".gaia" / "config.json").write_text(
            json.dumps({"lemonade_models_dir": str(chosen)})
        )
        captured = _Capture()
        code = uc.run(_ns(purge=True, purge_models=True, yes=True), printer=captured)
        assert code == uc.EXIT_ABORTED
        assert "overlaps" in captured.text
        assert (chosen / "download").read_text() == "keep"

    @pytest.mark.parametrize("location", ["setup", "HF_HUB_CACHE"])
    def test_plain_purge_protects_shared_folders(
        self, fake_home, monkeypatch, location, cleared_credentials
    ):
        _seed_gaia_tree(fake_home)
        models = fake_home / ".gaia" / "models" / "shared"
        models.mkdir(parents=True)
        (models / "shared.gguf").write_text("keep")
        if location == "setup":
            (fake_home / ".gaia" / "config.json").write_text(
                json.dumps({"lemonade_models_dir": str(models)})
            )
        else:
            monkeypatch.setenv("HF_HUB_CACHE", str(models))
        for dry in (True, False):
            captured = _Capture()
            code = uc.run(_ns(purge=True, dry_run=dry, yes=True), printer=captured)
            assert code == (uc.EXIT_OK if dry else uc.EXIT_ABORTED)
            assert str(models) in captured.text
            assert "overlaps" in captured.text
            assert "without --purge-models" not in captured.text
            assert (models / "shared.gguf").read_text() == "keep"
            assert not cleared_credentials

    def test_plain_purge_can_keep_separate_shared_downloads(self, fake_home):
        _seed_gaia_tree(fake_home)
        hub = fake_home / ".cache" / "huggingface" / "hub"
        hub.mkdir(parents=True)
        (hub / "shared.gguf").write_text("keep")
        captured = _Capture()
        code = uc.run(_ns(purge=True, yes=True), printer=captured)
        assert code == uc.EXIT_OK, captured.text
        assert (hub / "shared.gguf").read_text() == "keep"
        assert not (fake_home / ".gaia" / "chat").exists()

    def test_missing_hub_is_not_offered_for_removal(self, fake_home):
        _seed_gaia_tree(fake_home)
        captured = _Capture()
        code = uc.run(
            _ns(purge=True, purge_hf_cache=True, dry_run=True), printer=captured
        )
        assert code == uc.EXIT_OK
        assert "(--purge-hf-cache)" not in captured.text

    @pytest.mark.parametrize("folder", ["home", "parent", "root"])
    def test_hub_purge_refuses_home_and_drive_root(
        self, fake_home, monkeypatch, folder, cleared_credentials
    ):
        _seed_gaia_tree(fake_home)
        target = {
            "home": fake_home,
            "parent": fake_home.parent,
            "root": Path(fake_home.anchor),
        }[folder]
        monkeypatch.setenv("HF_HUB_CACHE", str(target))
        for dry in (True, False):
            captured = _Capture()
            code = uc.run(
                _ns(purge=True, purge_hf_cache=True, yes=True, dry_run=dry),
                printer=captured,
            )
            assert code == (uc.EXIT_OK if dry else uc.EXIT_ABORTED)
            expected = "root of a drive" if folder == "root" else "home directory"
            assert expected in captured.text
            assert "Point HF_HUB_CACHE at" in captured.text
            assert "No files were modified." in captured.text
            assert (fake_home / ".gaia" / "chat" / "history.db").exists()
            assert not cleared_credentials

    @pytest.mark.parametrize("variable", ["HF_HUB_CACHE", "HF_HOME"])
    @pytest.mark.parametrize("has_model", [False, True])
    def test_hub_purge_refuses_a_folder_with_other_files(
        self, fake_home, monkeypatch, variable, has_model, cleared_credentials
    ):
        """Hugging Face puts models--* in any folder the variable names."""
        _seed_gaia_tree(fake_home)
        folder = fake_home / "work" / "hub"
        (folder / "Taxes").mkdir(parents=True)
        (folder / "report.docx").write_text("mine")
        if has_model:
            _seed_hub_download(folder)
        monkeypatch.setenv(
            variable, str(folder if variable == "HF_HUB_CACHE" else folder.parent)
        )
        captured = _Capture()
        code = uc.run(_ns(purge=True, purge_hf_cache=True, yes=True), printer=captured)
        assert code == uc.EXIT_ABORTED
        assert "(Taxes, report.docx)" in captured.text
        assert f"Point {variable} at" in captured.text
        assert (folder / "report.docx").read_text() == "mine"
        assert (fake_home / ".gaia" / "chat" / "history.db").exists()
        assert not cleared_credentials

    def test_hub_purge_refuses_a_file(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        target = fake_home / "notes.txt"
        target.write_text("mine")
        monkeypatch.setenv("HF_HUB_CACHE", str(target))
        captured = _Capture()
        code = uc.run(_ns(purge=True, purge_hf_cache=True, yes=True), printer=captured)
        assert code == uc.EXIT_ABORTED
        assert "Point HF_HUB_CACHE at" in captured.text
        assert target.read_text() == "mine"

    @pytest.mark.parametrize("variable", ["HF_HUB_CACHE", "HF_HOME"])
    def test_hub_purge_removes_a_real_cache_in_a_custom_place(
        self, fake_home, monkeypatch, variable
    ):
        _seed_gaia_tree(fake_home)
        folder = fake_home / "big-disk" / "hub"
        _seed_hub_download(folder)
        for name in ("datasets--org--corpus", "spaces--org--demo", ".locks"):
            (folder / name).mkdir()
        for name in ("version.txt", "version_diffusers_cache.txt", "CACHEDIR.TAG"):
            (folder / name).write_text("1")
        monkeypatch.setenv(
            variable, str(folder if variable == "HF_HUB_CACHE" else folder.parent)
        )
        captured = _Capture()
        code = uc.run(_ns(purge=True, purge_hf_cache=True, yes=True), printer=captured)
        assert code == uc.EXIT_OK, captured.text
        assert not folder.exists()
        assert folder.parent.exists()

    def test_legacy_folder_inside_shared_downloads_blocks_purge(self, fake_home):
        _seed_gaia_tree(fake_home)
        legacy = _seed_models_cache(fake_home)
        config = fake_home / ".gaia" / "config.json"
        config.write_text(json.dumps({"lemonade_models_dir": str(legacy.parent)}))
        captured = _Capture()
        code = uc.run(_ns(purge=True, purge_models=True, yes=True), printer=captured)
        assert code == uc.EXIT_ABORTED
        assert "overlaps" in captured.text
        assert config.exists() and legacy.exists()

    def test_linked_legacy_cache_stops_before_any_removal(self, fake_home):
        _seed_gaia_tree(fake_home)
        other = fake_home / "shared"
        other.mkdir()
        (other / "download").write_text("keep")
        legacy = uc._lemonade_models_dir(fake_home)
        legacy.parent.mkdir(parents=True)
        legacy.symlink_to(other, target_is_directory=True)
        captured = _Capture()
        code = uc.run(_ns(purge=True, purge_models=True, yes=True), printer=captured)
        assert code == uc.EXIT_ABORTED
        assert str(legacy) in captured.text
        assert (other / "download").read_text() == "keep"
        assert (fake_home / ".gaia" / "chat" / "history.db").exists()

    def test_checking_a_custom_config_leaves_no_lock(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        settings = fake_home / "elsewhere"
        settings.mkdir()
        monkeypatch.setenv("GAIA_HOME", str(fake_home / ".gaia"))
        monkeypatch.setenv("GAIA_CONFIG_DIR", str(settings))
        chosen = fake_home / "reused"
        _seed_hub_download(chosen)
        config = settings / "config.json"
        config.write_text(json.dumps({"lemonade_models_dir": str(chosen)}))
        captured = _Capture()
        code = uc.run(
            _ns(purge=True, purge_models=True, dry_run=True), printer=captured
        )
        assert code == uc.EXIT_OK
        assert "Would stop" in captured.text
        assert str(chosen) in captured.text
        assert list(settings.iterdir()) == [config]

    @pytest.mark.parametrize("purge_models", [True, False])
    def test_invalid_config_stops_before_purge(self, fake_home, purge_models):
        _seed_gaia_tree(fake_home)
        config = fake_home / ".gaia" / "config.json"
        config.write_text("invalid")
        captured = _Capture()
        code = uc.run(
            _ns(purge=True, purge_models=purge_models, yes=True), printer=captured
        )
        assert code == uc.EXIT_ABORTED
        assert str(config) in captured.text
        assert "gaia repair settings" in captured.text
        assert config.exists()

    def test_removes_models_subdirectory_only(self, fake_home):
        _seed_gaia_tree(fake_home)
        models = _seed_models_cache(fake_home)
        captured = _Capture()

        exit_code = uc.run(
            _ns(purge=True, purge_models=True, yes=True),
            printer=captured,
        )

        assert exit_code == uc.EXIT_OK, captured.text
        assert not models.exists(), "models cache should be removed"
        # Sibling lemonade/logs directory MUST be untouched.
        assert (fake_home / ".cache" / "lemonade" / "logs" / "lemonade.log").exists()
        # Parent lemonade/ dir stays (we only remove models/).
        assert (fake_home / ".cache" / "lemonade").exists()


# ---------------------------------------------------------------------------
# Validation errors
# ---------------------------------------------------------------------------


class TestValidationErrors:
    def test_purge_lemonade_without_purge_errors(self, fake_home):
        captured = _Capture()
        exit_code = uc.run(_ns(purge_lemonade=True, yes=True), printer=captured)
        assert exit_code == uc.EXIT_USAGE
        assert "--purge-lemonade requires --purge" in captured.text

    def test_purge_models_without_purge_errors(self, fake_home):
        captured = _Capture()
        exit_code = uc.run(_ns(purge_models=True, yes=True), printer=captured)
        assert exit_code == uc.EXIT_USAGE
        assert "--purge-models requires --purge" in captured.text

    def test_purge_hf_cache_without_purge_errors(self, fake_home):
        captured = _Capture()
        exit_code = uc.run(_ns(purge_hf_cache=True, yes=True), printer=captured)
        assert exit_code == uc.EXIT_USAGE
        assert "--purge-hf-cache requires --purge" in captured.text


# ---------------------------------------------------------------------------
# No-flags behavior (interactive and non-interactive)
# ---------------------------------------------------------------------------


class TestNoFlagsHelp:
    def test_interactive_no_flags_prints_help_and_exits_zero(
        self, fake_home, monkeypatch
    ):
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr(
            "gaia.utils.terminal.is_windows_console", lambda stream: True
        )
        captured = _Capture()
        exit_code = uc.run(_ns(), printer=captured)
        assert exit_code == uc.EXIT_OK
        assert "gaia uninstall" in captured.text
        assert "--venv" in captured.text
        assert "--purge" in captured.text
        assert "--dry-run" in captured.text

    def test_non_interactive_no_flags_still_prints_help_and_exits_zero(
        self, fake_home, monkeypatch
    ):
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        captured = _Capture()
        exit_code = uc.run(_ns(), printer=captured)
        assert exit_code == uc.EXIT_OK
        assert "gaia uninstall" in captured.text


# ---------------------------------------------------------------------------
# Permission errors and missing paths
# ---------------------------------------------------------------------------


class TestErrorHandling:
    def test_permission_error_reports_exit_code_2(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)

        def _boom(path, *args, **kwargs):
            raise PermissionError(f"mock denied: {path}")

        monkeypatch.setattr(uc.shutil, "rmtree", _boom)

        captured = _Capture()
        exit_code = uc.run(_ns(venv=True, yes=True), printer=captured)
        assert exit_code == uc.EXIT_FS_ERROR
        assert "permission denied" in captured.text
        # Because rmtree was mocked out, the venv dir still exists.
        assert (fake_home / ".gaia" / "venv").exists()

    def test_missing_path_is_a_noop(self, fake_home):
        # Do NOT seed ~/.gaia; nothing to remove.
        (fake_home / ".gaia").mkdir()
        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)
        assert exit_code == uc.EXIT_OK, captured.text
        assert "does not exist" in captured.text
        # ~/.gaia itself is still there.
        assert (fake_home / ".gaia").exists()

    def test_purge_models_when_cache_absent_is_noop(self, fake_home):
        _seed_gaia_tree(fake_home)
        captured = _Capture()
        exit_code = uc.run(
            _ns(purge=True, purge_models=True, yes=True),
            printer=captured,
        )
        assert exit_code == uc.EXIT_OK, captured.text
        assert "No downloaded models found" in captured.text
        assert "(--purge-models)" not in captured.text
        assert "gaia uninstall: done." in captured.text


# ---------------------------------------------------------------------------
# Confirmation prompt
# ---------------------------------------------------------------------------


class TestConfirmationPrompt:
    def test_interactive_prompt_declined_aborts_with_exit_1(
        self, fake_home, monkeypatch
    ):
        _seed_gaia_tree(fake_home)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr(
            "gaia.utils.terminal.is_windows_console", lambda stream: True
        )

        captured = _Capture()
        answers = iter(["n"])

        def _input(_prompt: str) -> str:
            return next(answers)

        exit_code = uc.run(
            _ns(venv=True),
            printer=captured,
            input_fn=_input,
        )
        assert exit_code == uc.EXIT_ABORTED
        assert "Aborted" in captured.text
        # Nothing should have been removed.
        assert (fake_home / ".gaia" / "venv").exists()

    def test_interactive_prompt_accepted_removes(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        monkeypatch.setattr("sys.stdin.isatty", lambda: True)
        monkeypatch.setattr(
            "gaia.utils.terminal.is_windows_console", lambda stream: True
        )

        captured = _Capture()
        answers = iter(["y"])

        def _input(_prompt: str) -> str:
            return next(answers)

        exit_code = uc.run(
            _ns(venv=True),
            printer=captured,
            input_fn=_input,
        )
        assert exit_code == uc.EXIT_OK, captured.text
        assert not (fake_home / ".gaia" / "venv").exists()

    def test_non_tty_stdin_auto_skips_prompt(self, fake_home, monkeypatch):
        """Silent NSIS uninstall relies on this — no --yes needed."""
        _seed_gaia_tree(fake_home)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        captured = _Capture()

        def _input(_prompt: str) -> str:  # pragma: no cover - must not be called
            pytest.fail("input() must not be called when stdin is not a tty")

        exit_code = uc.run(
            _ns(venv=True),
            printer=captured,
            input_fn=_input,
        )
        assert exit_code == uc.EXIT_OK, captured.text
        assert not (fake_home / ".gaia" / "venv").exists()


# ---------------------------------------------------------------------------
# Cross-platform path handling
# ---------------------------------------------------------------------------


class TestCrossPlatform:
    """pyfakefs lets us pretend we're on a different OS for path style
    verification. We only need to prove the module doesn't hardcode ``/``.
    """

    def test_posix_style_paths(self, fs, monkeypatch):
        home = Path("/home/tester")
        fs.create_dir(home)
        monkeypatch.setattr(Path, "home", lambda: home)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)
        _seed_gaia_tree(home)

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)
        assert exit_code == uc.EXIT_OK, captured.text
        assert not (home / ".gaia" / "venv").exists()
        assert (home / ".gaia").exists()

    def test_windows_localappdata_env_wins_for_models_path(self, monkeypatch):
        """On Windows, ``_lemonade_models_dir`` must use ``%LOCALAPPDATA%``.

        We can't fully emulate Windows ``Path`` on a POSIX host, but the
        branching logic lives in a single function — pin it down directly.
        """
        monkeypatch.setattr("sys.platform", "win32")
        monkeypatch.setenv("LOCALAPPDATA", "/fake/AppData/Local")

        p = uc._lemonade_models_dir(home=Path("/fake/home"))
        # Expect the LOCALAPPDATA path to win.
        assert str(p).endswith("AppData/Local/lemonade/models") or str(p).endswith(
            "AppData\\Local\\lemonade\\models"
        )

    def test_windows_without_localappdata_falls_back_to_home_cache(self, monkeypatch):
        monkeypatch.setattr("sys.platform", "win32")
        monkeypatch.delenv("LOCALAPPDATA", raising=False)

        p = uc._lemonade_models_dir(home=Path("/fake/home"))
        assert p == Path("/fake/home") / ".cache" / "lemonade" / "models"

    def test_posix_models_path(self, monkeypatch):
        monkeypatch.setattr("sys.platform", "linux")
        p = uc._lemonade_models_dir(home=Path("/home/tester"))
        assert p == Path("/home/tester/.cache/lemonade/models")

    def test_windows_hf_cache_ignores_localappdata(self, monkeypatch):
        """huggingface_hub uses ~/.cache on Windows too — the folder gaia init fills."""
        monkeypatch.setattr("sys.platform", "win32")
        monkeypatch.setenv("LOCALAPPDATA", "/fake/AppData/Local")
        monkeypatch.delenv("HF_HOME", raising=False)
        monkeypatch.delenv("HF_HUB_CACHE", raising=False)

        p = uc._huggingface_cache_dir(home=Path("/fake/home"))
        assert p == Path("/fake/home") / ".cache" / "huggingface" / "hub"

    def test_hf_hub_cache_wins_over_hf_home(self, monkeypatch):
        monkeypatch.setenv("HF_HUB_CACHE", "/fake/hub-cache")
        monkeypatch.setenv("HF_HOME", "/fake/hf-home")

        assert uc._huggingface_cache_dir(home=Path("/fake/home")) == Path(
            "/fake/hub-cache"
        )

    def test_hf_home_used_when_hub_cache_unset(self, monkeypatch):
        monkeypatch.delenv("HF_HUB_CACHE", raising=False)
        monkeypatch.setenv("HF_HOME", "/fake/hf-home")

        assert uc._huggingface_cache_dir(home=Path("/fake/home")) == Path(
            "/fake/hf-home/hub"
        )


# ---------------------------------------------------------------------------
# Containment guard: _remove_path refuses anything outside allowed roots
# ---------------------------------------------------------------------------


class TestContainmentGuard:
    """Defense-in-depth: even if a plan construction bug produced a path
    outside ~/.gaia, _remove_path must refuse to touch it.
    """

    def test_refuses_delete_outside_allowed_roots(self, fake_home):
        # Forge a path OUTSIDE ~/.gaia and confirm _remove_path raises
        # rather than silently deleting it.
        outside = fake_home / "not-gaia" / "important.txt"
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_text("do not delete me")

        allowed = uc._safe_roots(home=fake_home)
        with pytest.raises(RuntimeError, match="outside allowed roots"):
            uc._remove_path(outside, allowed_roots=allowed)

        assert outside.exists(), "file outside allowed roots must be preserved"

    def test_refuses_delete_at_root_via_traversal(self, fake_home):
        # Classic traversal: path that resolves outside the allowed tree.
        sneaky = fake_home / ".gaia" / ".." / "elsewhere"
        (fake_home / "elsewhere").mkdir(parents=True, exist_ok=True)
        (fake_home / "elsewhere" / "data").write_text("keep")

        allowed = uc._safe_roots(home=fake_home)
        with pytest.raises(RuntimeError, match="outside allowed roots"):
            uc._remove_path(sneaky, allowed_roots=allowed)

        assert (fake_home / "elsewhere" / "data").exists()

    def test_allows_delete_inside_gaia_home(self, fake_home):
        _seed_gaia_tree(fake_home)
        target = fake_home / ".gaia" / "venv"
        allowed = uc._safe_roots(home=fake_home)

        ok = uc._remove_path(target, allowed_roots=allowed)
        assert ok
        assert not target.exists()

    def test_safe_roots_returns_expected_roots(self, fake_home, monkeypatch):
        monkeypatch.delenv("HF_HOME", raising=False)
        monkeypatch.delenv("GAIA_HOME", raising=False)
        roots = uc._safe_roots(home=fake_home)
        joined = " ".join(str(r) for r in roots)
        assert ".gaia" in joined
        assert "lemonade" in joined
        assert "huggingface" in joined


# ---------------------------------------------------------------------------
# Silent-purge safety: --purge on non-TTY must require an explicit --yes
# ---------------------------------------------------------------------------


class TestSilentPurgeRefusal:
    """Tier-2 auto-skips confirmation on non-TTY stdin so silent NSIS
    uninstall flows work. Tier-3 (--purge) must NOT auto-skip — cron or a
    misconfigured pipe could otherwise silently nuke ~/.gaia/chat.
    """

    def test_purge_without_yes_on_non_tty_refuses(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, yes=False), printer=captured)

        assert exit_code == uc.EXIT_ABORTED, captured.text
        assert "Refusing to --purge" in captured.text
        # All tier-3 paths must still exist.
        gaia = fake_home / ".gaia"
        assert (gaia / "venv" / "bin" / "python").exists()
        assert (gaia / "chat" / "history.db").exists()
        assert (gaia / "documents" / "note.txt").exists()

    def test_purge_with_yes_on_non_tty_proceeds(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (fake_home / ".gaia" / "venv").exists()

    def test_dry_run_purge_without_yes_on_non_tty_is_allowed(
        self, fake_home, monkeypatch
    ):
        """Dry-run is read-only, so the --yes guardrail doesn't apply."""
        _seed_gaia_tree(fake_home)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, yes=False, dry_run=True), printer=captured)
        assert exit_code == uc.EXIT_OK, captured.text
        # Nothing removed.
        assert (fake_home / ".gaia" / "venv").exists()

    def test_venv_tier2_still_auto_skips_on_non_tty(self, fake_home, monkeypatch):
        """Regression guard: the new --purge guardrail must not break the
        existing Tier-2 silent-uninstall path relied on by NSIS postrm.
        """
        _seed_gaia_tree(fake_home)
        monkeypatch.setattr("sys.stdin.isatty", lambda: False)

        captured = _Capture()
        exit_code = uc.run(_ns(venv=True, yes=False), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (fake_home / ".gaia" / "venv").exists()


# ---------------------------------------------------------------------------
# GAIA_HOME environment variable override
# ---------------------------------------------------------------------------


class TestGaiaHomeEnvVar:
    def test_env_var_overrides_home(self, fs, monkeypatch):
        alt = Path("/srv/gaia-alt")
        fs.create_dir(alt)
        monkeypatch.setenv("GAIA_HOME", str(alt))
        monkeypatch.setattr(Path, "home", lambda: Path("/fake/home/user"))

        resolved = uc._gaia_home()
        assert Path(resolved) == alt.resolve()

    def test_env_var_unset_uses_home_dot_gaia(self, fs, monkeypatch):
        monkeypatch.delenv("GAIA_HOME", raising=False)
        home = Path("/fake/home/user")
        fs.create_dir(home)
        monkeypatch.setattr(Path, "home", lambda: home)

        assert uc._gaia_home() == home / ".gaia"


class TestGaiaConfigDir:
    """``GAIA_CONFIG_DIR`` moves GAIA's home, so the purge follows it."""

    def test_it_is_the_home_that_is_purged(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        moved = fake_home / "moved"
        moved.mkdir()
        (moved / "config.json").write_text("{}")
        monkeypatch.setenv("GAIA_CONFIG_DIR", str(moved))
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (moved / "config.json").exists()
        assert (fake_home / ".gaia" / "chat" / "history.db").exists()
        # What stays behind in ~/.gaia is named, not passed over.
        assert f"may also keep data in {fake_home / '.gaia'}" in captured.text

    def test_gaia_home_outranks_it_and_a_blank_one_is_ignored(
        self, fake_home, monkeypatch
    ):
        monkeypatch.setenv("GAIA_CONFIG_DIR", str(fake_home / "config"))
        monkeypatch.setenv("GAIA_HOME", str(fake_home / "home"))
        assert uc._gaia_home() == (fake_home / "home").resolve()
        monkeypatch.setenv("GAIA_HOME", "  ")
        assert uc._gaia_home() == (fake_home / "config").resolve()

    @pytest.mark.parametrize(
        "where,why",
        [
            (".", "home directory"),
            ("..", "home directory"),
            ("/", "root"),
            ("Documents", "does not look like"),
            (".config", "other programs"),
        ],
    )
    def test_the_same_folders_are_refused(self, fake_home, monkeypatch, where, why):
        target = fake_home / where
        target.mkdir(parents=True, exist_ok=True)
        if where == ".config":
            (target / "config.json").write_text("{}")
        monkeypatch.setenv("GAIA_CONFIG_DIR", str(target))
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_USAGE, captured.text
        assert why in captured.text and "GAIA_CONFIG_DIR" in captured.text


# ---------------------------------------------------------------------------
# Log handler cleanup before purge (Windows data-loss guard)
# ---------------------------------------------------------------------------


class TestLogHandlerCleanup:
    """On Windows, leaving gaia.log held open by a FileHandler causes
    shutil.rmtree to raise PermissionError mid-delete. ``_close_gaia_log_handlers``
    detaches and closes any FileHandler pointing inside ~/.gaia before
    the purge begins.
    """

    def test_closes_filehandler_inside_gaia_home(self, fake_home):
        import logging

        _seed_gaia_tree(fake_home)
        log_path = fake_home / ".gaia" / "gaia.log"

        handler = logging.FileHandler(str(log_path), mode="a", encoding="utf-8")
        root = logging.getLogger()
        root.addHandler(handler)

        try:
            uc._close_gaia_log_handlers(home=fake_home)
        finally:
            # Keep the logger clean regardless of assertion outcome.
            if handler in root.handlers:
                root.removeHandler(handler)

        assert handler not in logging.getLogger().handlers
        # Underlying stream must be closed.
        stream = getattr(handler, "stream", None)
        assert stream is None or stream.closed

    def test_leaves_external_filehandler_alone(self, fake_home):
        import logging

        # A handler pointing OUTSIDE ~/.gaia/ — must be preserved.
        external_log = fake_home / "other" / "app.log"
        external_log.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(str(external_log), mode="a", encoding="utf-8")
        root = logging.getLogger()
        root.addHandler(handler)

        try:
            uc._close_gaia_log_handlers(home=fake_home)
            assert handler in logging.getLogger().handlers
        finally:
            root.removeHandler(handler)
            handler.close()


# ---------------------------------------------------------------------------
# Lemonade ProductCode-based uninstall (works for bundled NSIS-installed MSI)
# ---------------------------------------------------------------------------


class TestLemonadeProductCodeUninstall:
    """When Lemonade was installed via the bundled NSIS MSI (or any other
    means), ``gaia uninstall --purge --purge-lemonade`` must locate the MSI
    ProductCode in the registry and call ``msiexec /x {GUID}`` to remove it.

    This guarantees the uninstall path is identical regardless of whether
    Lemonade was installed standalone or via the bundled GAIA installer.
    """

    def test_purge_lemonade_invokes_msiexec_with_product_code(
        self, fake_home, monkeypatch
    ):
        from unittest.mock import MagicMock, patch

        from gaia.installer import lemonade_installer as li

        _seed_gaia_tree(fake_home)

        product_code = "{12345678-1234-1234-1234-123456789012}"

        # Pretend we're on Windows
        monkeypatch.setattr("platform.system", lambda: "Windows")

        # Fake an installed Lemonade with a known ProductCode
        with (
            patch.object(
                li.LemonadeInstaller,
                "check_installation",
                return_value=li.LemonadeInfo(
                    installed=True,
                    version="10.0.0",
                    path=r"C:\Program Files\lemonade-server\lemonade-server.exe",
                ),
            ),
            patch.object(
                li.LemonadeInstaller,
                "find_product_code",
                return_value=product_code,
            ),
            patch.object(
                li.LemonadeInstaller,
                "wait_for_msi_mutex",
                return_value=True,
            ),
            patch("gaia.installer.lemonade_installer.subprocess.run") as mock_run,
        ):
            mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")

            captured = _Capture()
            exit_code = uc.run(
                _ns(purge=True, purge_lemonade=True, yes=True),
                printer=captured,
            )

        assert exit_code == uc.EXIT_OK, captured.text

        # Find the msiexec /x {GUID} invocation
        msi_calls = [
            call
            for call in mock_run.call_args_list
            if call.args
            and isinstance(call.args[0], list)
            and call.args[0][:2] == ["msiexec", "/x"]
        ]
        assert (
            msi_calls
        ), f"expected msiexec /x invocation, got: {mock_run.call_args_list}"
        cmd = msi_calls[0].args[0]
        assert (
            product_code in cmd
        ), f"expected ProductCode {product_code} in command {cmd}"

    def test_purge_lemonade_when_not_installed_is_noop(self, fake_home, monkeypatch):
        """If Lemonade isn't installed at all, --purge-lemonade exits cleanly
        and does not invoke msiexec.
        """
        from unittest.mock import patch

        from gaia.installer import lemonade_installer as li

        _seed_gaia_tree(fake_home)

        with (
            patch.object(
                li.LemonadeInstaller,
                "check_installation",
                return_value=li.LemonadeInfo(installed=False, error="not found"),
            ),
            patch("gaia.installer.lemonade_installer.subprocess.run") as mock_run,
        ):
            captured = _Capture()
            exit_code = uc.run(
                _ns(purge=True, purge_lemonade=True, yes=True),
                printer=captured,
            )

        assert exit_code == uc.EXIT_OK, captured.text
        assert "not installed" in captured.text
        # No msiexec calls when nothing to remove
        msi_calls = [
            call
            for call in mock_run.call_args_list
            if call.args
            and isinstance(call.args[0], list)
            and "msiexec" in str(call.args[0][0]).lower()
        ]
        assert not msi_calls, f"unexpected msiexec call: {msi_calls}"


# ---------------------------------------------------------------------------
# GAIA home safety: a misconfigured GAIA_HOME must not become a deletion plan
# ---------------------------------------------------------------------------


class TestGaiaHomeSafetyGuard:
    """``_safe_roots`` lists the GAIA home as an allowed root, so the
    containment guard in ``_remove_path`` is vacuous when the home itself is
    wrong. ``GAIA_HOME=$HOME`` turns ``--purge`` into ``$HOME/venv`` +
    ``$HOME/documents`` — and ``documents`` resolves case-insensitively onto
    the real ``Documents`` folder on Windows and APFS.
    """

    def test_gaia_home_at_user_home_refuses_purge_plan(self, fake_home, monkeypatch):
        monkeypatch.setenv("GAIA_HOME", str(fake_home))
        docs = fake_home / "Documents"
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "thesis.docx").write_text("my life's work")

        with pytest.raises(uc.UnsafeGaiaHomeError, match="GAIA_HOME"):
            uc.build_plan(
                venv=False,
                purge=True,
                purge_lemonade=False,
                purge_models=False,
            )

        assert (docs / "thesis.docx").exists()

    def test_gaia_home_at_user_home_refuses_venv_plan(self, fake_home, monkeypatch):
        """Tier 2 deletes ``<home>/venv``, so it needs the same structural guard."""
        monkeypatch.setenv("GAIA_HOME", str(fake_home))

        with pytest.raises(uc.UnsafeGaiaHomeError, match="home directory"):
            uc.build_plan(
                venv=True,
                purge=False,
                purge_lemonade=False,
                purge_models=False,
            )

    def test_gaia_home_above_user_home_is_refused(self, fake_home, monkeypatch):
        monkeypatch.setenv("GAIA_HOME", str(fake_home.parent))

        with pytest.raises(uc.UnsafeGaiaHomeError, match="home directory"):
            uc.build_plan(
                venv=False,
                purge=True,
                purge_lemonade=False,
                purge_models=False,
            )

    def test_gaia_home_at_filesystem_root_is_refused(self, fake_home, monkeypatch):
        root = Path(fake_home.anchor or "/")
        monkeypatch.setenv("GAIA_HOME", str(root))

        with pytest.raises(uc.UnsafeGaiaHomeError, match="root"):
            uc.build_plan(
                venv=False,
                purge=True,
                purge_lemonade=False,
                purge_models=False,
            )

    def test_purge_of_unmarked_directory_is_refused(self, fake_home, monkeypatch):
        """A GAIA_HOME with no sign that GAIA owns it is not purgeable."""
        somewhere = fake_home / "Documents"
        somewhere.mkdir(parents=True, exist_ok=True)
        (somewhere / "thesis.docx").write_text("my life's work")
        monkeypatch.setenv("GAIA_HOME", str(somewhere))

        with pytest.raises(uc.UnsafeGaiaHomeError, match="does not look like"):
            uc.build_plan(
                venv=False,
                purge=True,
                purge_lemonade=False,
                purge_models=False,
            )

        assert (somewhere / "thesis.docx").exists()

    def test_marker_file_makes_an_alternate_home_purgeable(
        self, fake_home, monkeypatch
    ):
        alt = fake_home / "gaia-data"
        alt.mkdir(parents=True, exist_ok=True)
        (alt / "config.json").write_text("{}")
        monkeypatch.setenv("GAIA_HOME", str(alt))

        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
        )
        # Compare against _gaia_home() rather than `alt`: GAIA_HOME is resolved,
        # and pyfakefs anchors a rootless fake path onto the real drive letter.
        assert uc._gaia_home() / "documents" in plan.unique_paths()

    def test_lemonade_dir_marks_a_custom_gaia_home(self, fake_home, monkeypatch):
        """``LemonadeEmbedded`` is the one component that honours GAIA_HOME, so
        an alternate root it has used must stay purgeable."""
        alt = fake_home / "gaia-data"
        (alt / "lemonade").mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("GAIA_HOME", str(alt))

        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
        )
        assert uc._gaia_home() / "documents" in plan.unique_paths()

    @pytest.mark.parametrize(
        "tier,expected_flag",
        [
            (dict(venv=False, purge=True), "--purge"),
            (dict(venv=True, purge=False), "--venv"),
        ],
    )
    def test_a_venv_alone_is_not_proof_that_gaia_owns_the_directory(
        self, fake_home, monkeypatch, tier, expected_flag
    ):
        """GAIA_HOME at a project checkout must not cost the user its venv.

        Tier 2 needs this as much as Tier 3: ``--venv`` deletes
        ``$GAIA_HOME/venv``, which IS the project's virtualenv.
        """
        project = fake_home / "myapp"
        (project / "venv").mkdir(parents=True, exist_ok=True)
        (project / "venv" / "pyvenv.cfg").write_text("home = /usr\n")
        monkeypatch.setenv("GAIA_HOME", str(project))

        with pytest.raises(uc.UnsafeGaiaHomeError, match="does not look like") as exc:
            uc.build_plan(purge_lemonade=False, purge_models=False, **tier)

        assert expected_flag in str(exc.value)
        assert (project / "venv" / "pyvenv.cfg").exists()

    def test_venv_tier_refuses_an_unmarked_home_end_to_end(
        self, fake_home, monkeypatch
    ):
        project = fake_home / "myapp"
        (project / "venv" / "bin").mkdir(parents=True, exist_ok=True)
        (project / "venv" / "bin" / "python").write_text("#!/bin/sh\n")
        monkeypatch.setenv("GAIA_HOME", str(project))

        captured = _Capture()
        exit_code = uc.run(_ns(venv=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_USAGE, captured.text
        assert "Refusing to --venv" in captured.text
        assert (project / "venv" / "bin" / "python").exists()

    def test_venv_tier_still_works_on_a_marked_custom_home(
        self, fake_home, monkeypatch
    ):
        alt = fake_home / "gaia-data"
        (alt / "lemonade").mkdir(parents=True, exist_ok=True)
        (alt / "venv" / "bin").mkdir(parents=True, exist_ok=True)
        (alt / "venv" / "bin" / "python").write_text("#!/bin/sh\n")
        monkeypatch.setenv("GAIA_HOME", str(alt))

        captured = _Capture()
        exit_code = uc.run(_ns(venv=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (uc._gaia_home() / "venv").exists()

    def test_venv_tier_still_works_on_the_default_home(self, fake_home, monkeypatch):
        """The default ~/.gaia passes on name alone — no marker file needed."""
        monkeypatch.delenv("GAIA_HOME", raising=False)
        _seed_gaia_tree(fake_home)

        captured = _Capture()
        exit_code = uc.run(_ns(venv=True, yes=True), home=fake_home, printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (fake_home / ".gaia" / "venv").exists()
        assert (fake_home / ".gaia" / "chat" / "history.db").exists(), "tier 2 only"

    def test_a_gaia_home_that_does_not_exist_is_a_no_op_not_a_refusal(
        self, fake_home, monkeypatch
    ):
        monkeypatch.setenv("GAIA_HOME", str(fake_home / "not-created-yet"))

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, dry_run=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert "Refusing" not in captured.text

    def test_default_dot_gaia_home_is_always_purgeable(self, fake_home, monkeypatch):
        """The default location is ours by name — no marker file required."""
        monkeypatch.delenv("GAIA_HOME", raising=False)
        (fake_home / ".gaia").mkdir(parents=True, exist_ok=True)

        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        assert fake_home / ".gaia" / "documents" in plan.unique_paths()

    def test_run_reports_usage_exit_code_and_names_the_root(
        self, fake_home, monkeypatch
    ):
        monkeypatch.setenv("GAIA_HOME", str(fake_home))
        docs = fake_home / "Documents"
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "thesis.docx").write_text("my life's work")

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_USAGE, captured.text
        assert "Refusing to uninstall" in captured.text
        assert str(fake_home) in captured.text
        assert (docs / "thesis.docx").exists()

    def test_dry_run_purge_is_refused_too(self, fake_home, monkeypatch):
        """``--dry-run`` must not print a plan we would refuse to execute."""
        monkeypatch.setenv("GAIA_HOME", str(fake_home))

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, dry_run=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_USAGE, captured.text
        assert "Would remove" not in captured.text

    def test_plan_output_shows_the_resolved_gaia_home(self, fake_home, monkeypatch):
        monkeypatch.delenv("GAIA_HOME", raising=False)
        _seed_gaia_tree(fake_home)

        captured = _Capture()
        exit_code = uc.run(
            _ns(purge=True, dry_run=True, yes=True), home=fake_home, printer=captured
        )

        assert exit_code == uc.EXIT_OK, captured.text
        resolved = (fake_home / ".gaia").resolve(strict=False)
        assert f"GAIA home: {resolved}" in captured.text


# ---------------------------------------------------------------------------
# Symlinked / junctioned entries under ~/.gaia
# ---------------------------------------------------------------------------


class TestSymlinkedEntries:
    """A relocated ``~/.gaia/documents`` used to abort the purge: the
    containment guard resolved the link *target*, which lives outside the
    allowed roots, and the RuntimeError escaped through ``execute_plan``
    after ``venv`` and ``chat`` were already gone.
    """

    def test_symlinked_entry_removes_the_link_not_the_target(self, fake_home, fs):
        _seed_gaia_tree(fake_home)
        gaia = fake_home / ".gaia"
        shutil.rmtree(gaia / "documents")

        target = fake_home / "elsewhere" / "docs"
        target.mkdir(parents=True, exist_ok=True)
        (target / "keep.txt").write_text("keep me")
        fs.create_symlink(gaia / "documents", target)

        ok = uc._remove_path(
            gaia / "documents", allowed_roots=uc._safe_roots(home=fake_home)
        )

        assert ok
        assert not (gaia / "documents").is_symlink()
        assert (target / "keep.txt").exists(), "the link target must survive"

    def test_purge_with_a_symlinked_documents_completes(self, fake_home, fs):
        _seed_gaia_tree(fake_home)
        gaia = fake_home / ".gaia"
        shutil.rmtree(gaia / "documents")
        target = fake_home / "elsewhere" / "docs"
        target.mkdir(parents=True, exist_ok=True)
        (target / "keep.txt").write_text("keep me")
        fs.create_symlink(gaia / "documents", target)

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, yes=True), home=fake_home, printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (gaia / "venv").exists()
        assert not (gaia / "electron-install.log").exists(), "purge ran to completion"
        assert (target / "keep.txt").exists()

    def test_containment_refusal_does_not_abort_the_rest_of_the_plan(self, fake_home):
        """A refusal is reported and downgrades the exit code — it must not
        raise through ``execute_plan`` and leave a half-deleted tree."""
        _seed_gaia_tree(fake_home)
        gaia = fake_home / ".gaia"
        outside = fake_home / "not-gaia" / "important.txt"
        outside.parent.mkdir(parents=True, exist_ok=True)
        outside.write_text("do not delete me")

        plan = uc.UninstallPlan()
        plan.tiered_paths.append(("--purge", outside))
        plan.tiered_paths.append(("--purge", gaia / "venv"))

        captured = _Capture()
        exit_code = uc.execute_plan(
            plan, allowed_roots=uc._safe_roots(home=fake_home), printer=captured
        )

        assert exit_code == uc.EXIT_FS_ERROR, captured.text
        assert "outside allowed roots" in captured.text
        assert outside.exists(), "the out-of-root path must be preserved"
        assert not (gaia / "venv").exists(), "later paths must still be processed"


# ---------------------------------------------------------------------------
# Real Windows junctions (pyfakefs only models POSIX symlinks)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not sys.platform.startswith("win"), reason="junctions are Windows-only"
)
class TestWindowsJunctions:
    """``Path.is_symlink()`` is False for a junction, and a junction is the
    only way to relocate a directory on Windows without Developer Mode — so
    this is the realistic shape of a relocated ``~/.gaia/documents``, and it
    cannot be exercised through pyfakefs.
    """

    @staticmethod
    def _make_junction(link: Path, target: Path) -> None:
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if not uc._is_link(link):
            pytest.skip(f"could not create a junction: {result.stdout}{result.stderr}")

    def test_is_link_detects_a_junction(self, tmp_path):
        target = tmp_path / "target"
        target.mkdir()
        link = tmp_path / "link"
        self._make_junction(link, target)

        assert not link.is_symlink(), "precondition: is_symlink misses junctions"
        assert uc._is_link(link)

    def test_junctioned_documents_is_removed_without_touching_the_target(
        self, tmp_path
    ):
        gaia = tmp_path / ".gaia"
        gaia.mkdir()
        target = tmp_path / "elsewhere" / "docs"
        target.mkdir(parents=True)
        (target / "keep.txt").write_text("keep me")
        self._make_junction(gaia / "documents", target)

        captured = _Capture()
        ok = uc._remove_path(gaia / "documents", allowed_roots=[gaia], printer=captured)

        assert ok, captured.text
        assert not (gaia / "documents").exists()
        assert (target / "keep.txt").exists(), "the junction target must survive"

    def test_purge_completes_past_a_junctioned_documents(self, tmp_path, monkeypatch):
        gaia = tmp_path / ".gaia"
        (gaia / "venv").mkdir(parents=True)
        (gaia / "chat").mkdir()
        (gaia / "electron-install.log").write_text("install log")
        target = tmp_path / "elsewhere" / "docs"
        target.mkdir(parents=True)
        (target / "keep.txt").write_text("keep me")
        self._make_junction(gaia / "documents", target)
        monkeypatch.setenv("GAIA_HOME", str(gaia))

        captured = _Capture()
        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (gaia / "venv").exists()
        assert not (gaia / "documents").exists()
        assert not (gaia / "electron-install.log").exists(), "purge ran to completion"
        assert (target / "keep.txt").exists()


# ---------------------------------------------------------------------------
# Windows self-hosted venv cleanup
# ---------------------------------------------------------------------------


class TestDeferredWindowsVenvRemoval:
    """The helper removes an active Windows virtual environment after exit."""

    def test_deferred_helper_waits_for_current_process_and_venv_launcher(
        self, monkeypatch, tmp_path
    ):
        venv = tmp_path / ".gaia" / "venv"
        venv.mkdir(parents=True)
        captured = _Capture()
        popen_calls = []

        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        monkeypatch.setattr(uc.os, "getpid", lambda: 101)
        monkeypatch.setattr(uc.os, "getppid", lambda: 202)
        monkeypatch.setattr(uc.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.setattr(
            uc.subprocess, "Popen", lambda *a, **kw: popen_calls.append((a, kw))
        )

        assert uc._defer_windows_venv_removal(venv, printer=captured)

        args, kwargs = popen_calls[0]
        command = args[0][-1]
        assert "Wait-Process -Id $pidToWait" in command
        assert "Get-Process -Id $parentPidToWait" in command
        assert (
            "$parent.Path.StartsWith($target, [StringComparison]::OrdinalIgnoreCase)"
            in command
        )
        assert "Wait-Process -Id $parentPidToWait" in command
        assert "$pidToWait = 101" in command
        assert "$parentPidToWait = 202" in command
        assert kwargs["stdin"] is subprocess.DEVNULL
        assert "[deferred]" in captured.text

    def test_deferred_helper_does_not_wait_for_non_process_parent(
        self, monkeypatch, tmp_path
    ):
        venv = tmp_path / ".gaia" / "venv"
        venv.mkdir(parents=True)
        popen_calls = []

        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        monkeypatch.setattr(uc.os, "getpid", lambda: 101)
        monkeypatch.setattr(uc.os, "getppid", lambda: 1)
        monkeypatch.setattr(uc.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.setattr(
            uc.subprocess, "Popen", lambda *a, **kw: popen_calls.append((a, kw))
        )

        assert uc._defer_windows_venv_removal(venv)

        command = popen_calls[0][0][0][-1]
        assert "$parentPidToWait = 1" in command
        assert "if ($parentPidToWait -gt 1)" in command

    def test_execute_plan_accepts_a_deferred_active_venv(self, monkeypatch, tmp_path):
        venv = tmp_path / ".gaia" / "venv"
        plan = uc.build_plan(
            venv=True,
            purge=False,
            purge_lemonade=False,
            purge_models=False,
            home=tmp_path,
        )
        deferred = []

        def unexpected_remove(*_args, **_kwargs):
            raise AssertionError("an active venv must be deferred before rmtree")

        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        monkeypatch.setattr(uc, "_remove_path", unexpected_remove)
        monkeypatch.setattr(uc, "_is_running_from_venv", lambda _path: True)
        monkeypatch.setattr(
            uc,
            "_defer_windows_venv_removal",
            lambda path, **_kw: deferred.append(path) or True,
        )

        assert (
            uc.execute_plan(plan, allowed_roots=[venv.parent], home=tmp_path)
            == uc.EXIT_OK
        )
        assert deferred == [venv]

    def test_purge_defers_the_bin_folder_whose_launcher_started_it(
        self, monkeypatch, tmp_path
    ):
        """`gaia` on PATH is ~/.gaia/bin/gaia.exe, which Windows keeps locked
        until this command exits; rmtree would fail on it."""
        gaia_bin = tmp_path / ".gaia" / "bin"
        gaia_bin.mkdir(parents=True)
        # Never read or write the machine's real user PATH.
        monkeypatch.setattr(uc, "_read_user_path", lambda: ("", 2))
        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=tmp_path,
        )
        deferred, removed = [], []

        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        monkeypatch.setattr(uc, "_is_running_from_venv", lambda _path: False)
        monkeypatch.setattr(uc.sys, "argv", [str(gaia_bin / "gaia"), "uninstall"])
        monkeypatch.setattr(
            uc,
            "_defer_windows_venv_removal",
            lambda path, **_kw: deferred.append(path) or True,
        )
        monkeypatch.setattr(
            uc, "_remove_path", lambda path, **_kw: removed.append(path) or True
        )
        monkeypatch.setattr(uc, "_clear_credentials", lambda **_kw: True)
        monkeypatch.setattr(uc, "_stop_daemon", lambda **_kw: True)

        uc.execute_plan(plan, allowed_roots=[tmp_path / ".gaia"], home=tmp_path)

        assert deferred == [gaia_bin]
        assert gaia_bin not in removed

    def test_is_launched_from_reads_the_launchers_argv0(self, monkeypatch, tmp_path):
        gaia_bin = tmp_path / ".gaia" / "bin"
        scripts = tmp_path / ".gaia" / "venv" / "Scripts"

        monkeypatch.setattr(uc.sys, "argv", [str(gaia_bin / "gaia")])
        assert uc._is_launched_from(gaia_bin)
        assert not uc._is_launched_from(scripts)

        monkeypatch.setattr(uc.sys, "argv", [str(scripts / "gaia")])
        assert not uc._is_launched_from(gaia_bin)

        monkeypatch.setattr(uc.sys, "argv", [""])
        assert not uc._is_launched_from(gaia_bin)

    def test_deferred_log_is_named_for_the_folder(self, monkeypatch, tmp_path):
        """Venv and bin can both be deferred in one run; one shared log
        would let either helper delete the other's failure report."""
        popen_calls = []
        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        monkeypatch.setattr(uc.os, "getpid", lambda: 101)
        monkeypatch.setattr(uc.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.setattr(
            uc.subprocess, "Popen", lambda *a, **kw: popen_calls.append(a)
        )

        assert uc._defer_windows_venv_removal(tmp_path / ".gaia" / "venv")
        assert uc._defer_windows_venv_removal(tmp_path / ".gaia" / "bin")

        logs = [call[0][-1].split("$log = ")[1].split(";")[0] for call in popen_calls]
        assert logs == [
            "'" + str(tmp_path / "gaia-uninstall-venv-101.log") + "'",
            "'" + str(tmp_path / "gaia-uninstall-bin-101.log") + "'",
        ]

    def test_execute_plan_does_not_defer_linked_active_venv(
        self, monkeypatch, tmp_path
    ):
        venv = tmp_path / ".gaia" / "venv"
        plan = uc.build_plan(
            venv=True,
            purge=False,
            purge_lemonade=False,
            purge_models=False,
            home=tmp_path,
        )
        removed = []

        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        monkeypatch.setattr(uc, "_is_link", lambda path: path == venv)
        monkeypatch.setattr(uc, "_is_running_from_venv", lambda _path: True)
        monkeypatch.setattr(
            uc,
            "_defer_windows_venv_removal",
            lambda *_args, **_kwargs: pytest.fail(
                "linked venvs must use the safe link-removal path"
            ),
        )
        monkeypatch.setattr(
            uc, "_remove_path", lambda path, **_kwargs: removed.append(path) or True
        )

        assert (
            uc.execute_plan(plan, allowed_roots=[venv.parent], home=tmp_path)
            == uc.EXIT_OK
        )
        assert removed == [venv]

    def test_execute_plan_reports_failed_active_venv_defer(self, monkeypatch, tmp_path):
        venv = tmp_path / ".gaia" / "venv"
        plan = uc.build_plan(
            venv=True,
            purge=False,
            purge_lemonade=False,
            purge_models=False,
            home=tmp_path,
        )

        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        monkeypatch.setattr(
            uc,
            "_remove_path",
            lambda *_args, **_kwargs: pytest.fail(
                "active venv must not be removed first"
            ),
        )
        monkeypatch.setattr(uc, "_is_running_from_venv", lambda _path: True)
        monkeypatch.setattr(
            uc, "_defer_windows_venv_removal", lambda *_args, **_kwargs: False
        )

        assert (
            uc.execute_plan(plan, allowed_roots=[venv.parent], home=tmp_path)
            == uc.EXIT_FS_ERROR
        )


# ---------------------------------------------------------------------------
# The pre-3.12 junction-detection fallback
# ---------------------------------------------------------------------------


class TestLinkDetectionFallback:
    """``os.path.isjunction`` is 3.12+, so on py3.10/3.11 ``_is_link`` takes a
    reparse-tag fallback. Both of its inputs are absent on POSIX, and comparing
    two missing attributes made every directory look like a link — ``_unlink_link``
    then ``rmdir``'d a populated ``~/.gaia/venv`` and the whole purge failed.
    These force the fallback on any interpreter so CI's 3.12+ lanes cover it too.
    """

    @pytest.fixture
    def posix_pre_312(self, monkeypatch):
        """Reproduce py3.10/3.11-on-POSIX regardless of the running interpreter:
        no ``os.path.isjunction``, and no reparse-tag attributes on either side
        of the comparison."""
        monkeypatch.delattr("os.path.isjunction", raising=False)
        monkeypatch.delattr("stat.IO_REPARSE_TAG_MOUNT_POINT", raising=False)
        monkeypatch.setattr("sys.platform", "linux")

        # A POSIX os.stat_result carries no st_reparse_tag. Without this the
        # comparison still has a real 0 on one side and the bug hides.
        real_lstat = Path.lstat

        class _PosixStat:
            def __init__(self, wrapped):
                self._wrapped = wrapped

            def __getattr__(self, name):
                if name == "st_reparse_tag":
                    raise AttributeError(name)
                return getattr(self._wrapped, name)

        monkeypatch.setattr(
            Path, "lstat", lambda self, *a, **kw: _PosixStat(real_lstat(self))
        )

    def test_plain_directory_is_not_a_link(self, posix_pre_312, tmp_path):
        target = tmp_path / "venv"
        (target / "bin").mkdir(parents=True)
        (target / "bin" / "python").write_text("#!/bin/sh\n")

        assert not uc._is_link(target)

    def test_plain_file_is_not_a_link(self, posix_pre_312, tmp_path):
        target = tmp_path / "gaia.log"
        target.write_text("log line")

        assert not uc._is_link(target)

    def test_missing_path_is_not_a_link(self, posix_pre_312, tmp_path):
        assert not uc._is_link(tmp_path / "never-created")

    def test_purge_still_removes_a_populated_venv(self, posix_pre_312, tmp_path):
        """The end-to-end symptom: exit 2 and 'Directory not empty'."""
        gaia = tmp_path / ".gaia"
        (gaia / "venv" / "bin").mkdir(parents=True)
        (gaia / "venv" / "bin" / "python").write_text("#!/bin/sh\n")
        (gaia / "chat").mkdir()
        (gaia / "chat" / "history.db").write_text("db")

        captured = _Capture()
        exit_code = uc.execute_plan(
            uc.build_plan(
                venv=False,
                purge=True,
                purge_lemonade=False,
                purge_models=False,
                home=tmp_path,
            ),
            allowed_roots=[gaia],
            printer=captured,
        )

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (gaia / "venv").exists()
        assert not (gaia / "chat").exists()


# ---------------------------------------------------------------------------
# One-line installer leftovers: bin/, host/, traces/, shell rc and user PATH
# ---------------------------------------------------------------------------

_RC_BEFORE = (
    "# my zshrc\n"
    "export EDITOR=vim\n"
    "alias ll='ls -la'\n"
    "# Added by GAIA installer - a lookalike comment the user wrote\n"
)
_RC_AFTER = "\n# trailing user line\nsource ~/.work.sh\n"


def _installer_block(dirs: str) -> str:
    """The exact text install.sh appends: a blank line, the marker, the export."""
    return f'\n# Added by GAIA installer\nexport PATH="$PATH:{dirs}"\n'


def _current_dirs(home: Path) -> str:
    return str(home / ".gaia" / "bin")


def _venv_and_bin_dirs(home: Path) -> str:
    """What 0.23 up to the #6603 fix wrote; re-running the installer rewrites it."""
    return f"{home / '.gaia' / 'venv' / 'bin'}:{home / '.gaia' / 'bin'}"


def _legacy_dirs(home: Path) -> str:
    return str(home / ".gaia" / "venv" / "bin")


@pytest.fixture
def installer_home(fake_home, monkeypatch):
    """A fake home seeded the way the one-line installer + daemon leave it."""
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.delenv("GAIA_DAEMON_HOME", raising=False)
    _seed_gaia_tree(fake_home)
    gaia = fake_home / ".gaia"
    (gaia / "bin").mkdir()
    (gaia / "bin" / "gaia-cli").write_text("tui")
    (gaia / "bin" / "gaia-agent").write_text("agent")
    host = gaia / "host"
    host.mkdir()
    (host / "instance.json").write_text('{"pid": 999999, "port": 1, "token": "t"}')
    (host / "custody.db").write_text("custody")
    (gaia / "traces").mkdir()
    (gaia / "traces" / "run.jsonl").write_text("{}\n")
    # No daemon is running unless a test says otherwise.
    monkeypatch.setattr("gaia.daemon.instance.pid_alive", lambda pid: False)
    return fake_home


class TestInstallerLeftovers:
    def test_purge_removes_bin_host_and_traces(self, installer_home):
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        gaia = installer_home / ".gaia"
        assert not (gaia / "bin").exists()
        assert not (gaia / "host").exists()
        assert not (gaia / "traces").exists()
        assert (gaia / "mcp_servers.json").exists()

    def test_purge_removes_the_removed_email_agents_data(self, installer_home):
        old = installer_home / ".gaia" / "email"
        old.mkdir()
        (old / "state.db").write_text("jobs")
        (old / "memory.db").write_text("memory")

        exit_code = uc.run(_ns(purge=True, yes=True), printer=_Capture())

        assert exit_code == uc.EXIT_OK
        assert not old.exists()

    def test_dry_run_lists_leftovers_and_changes_nothing(self, installer_home):
        zshrc = installer_home / ".zshrc"
        original = _RC_BEFORE + _installer_block(_current_dirs(installer_home))
        zshrc.write_text(original)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, dry_run=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        for leftover in ("bin", "host", "traces"):
            assert str(Path(".gaia") / leftover) in captured.text, captured.text
        assert ".zshrc" in captured.text, captured.text
        assert (installer_home / ".gaia" / "host" / "instance.json").exists()
        assert zshrc.read_text() == original

    def test_rc_blocks_removed_and_other_lines_byte_identical(self, installer_home):
        home = installer_home
        zshrc = home / ".zshrc"
        zshrc.write_bytes(
            (_RC_BEFORE + _installer_block(_current_dirs(home)) + _RC_AFTER).encode()
        )
        # A pre-0.23 venv-only block, then the venv+bin block the 0.23 installer
        # appended because the old one lacked ~/.gaia/bin.
        bashrc = home / ".bashrc"
        bashrc.write_bytes(
            (
                "export A=1\r\n"
                + _installer_block(_legacy_dirs(home))
                + "export B=2\n"
                + _installer_block(_venv_and_bin_dirs(home))
            ).encode()
        )
        profile = home / ".profile"
        profile_bytes = b'export PATH="$PATH:/opt/bin"\n\xff not utf-8\n'
        profile.write_bytes(profile_bytes)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert zshrc.read_bytes() == (_RC_BEFORE + _RC_AFTER).encode()
        assert bashrc.read_bytes() == b"export A=1\r\nexport B=2\n"
        assert profile.read_bytes() == profile_bytes

    def test_rc_symlink_is_edited_through_not_replaced(self, installer_home, fs):
        home = installer_home
        dotfile = home / "dotfiles" / "zshrc"
        fs.create_file(
            dotfile, contents=_RC_BEFORE + _installer_block(_current_dirs(home))
        )
        (home / ".zshrc").symlink_to(dotfile)

        exit_code = uc.run(_ns(purge=True, yes=True), printer=_Capture())

        assert exit_code == uc.EXIT_OK
        assert (home / ".zshrc").is_symlink()
        assert dotfile.read_text() == _RC_BEFORE

    def test_hand_edited_block_is_kept_and_reported(self, installer_home):
        home = installer_home
        text = (
            "# Added by GAIA installer\n"
            f'export PATH="$PATH:{home}/.gaia/bin:/opt/mine"\n'
        )
        (home / ".zshrc").write_text(text)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert (home / ".zshrc").read_text() == text
        assert ".zshrc" in captured.text and "by hand" in captured.text

    def test_custom_gaia_home_leaves_installer_edits_alone(
        self, installer_home, monkeypatch
    ):
        home = installer_home
        alt = home / "alt-gaia"
        alt.mkdir()
        (alt / "config.json").write_text("{}")
        monkeypatch.setenv("GAIA_HOME", str(alt))
        text = _RC_BEFORE + _installer_block(_current_dirs(home))
        (home / ".zshrc").write_text(text)

        exit_code = uc.run(_ns(purge=True, yes=True), printer=_Capture())

        assert exit_code == uc.EXIT_OK
        assert (home / ".zshrc").read_text() == text
        assert (home / ".gaia" / "bin" / "gaia-cli").exists()
        assert (home / ".gaia" / "host" / "instance.json").exists()

    def test_daemon_home_outside_gaia_home_is_skipped(
        self, installer_home, monkeypatch, fs
    ):
        outside = Path("/elsewhere/daemon")
        fs.create_file(outside / "instance.json", contents="{}")
        monkeypatch.setenv("GAIA_DAEMON_HOME", str(outside))
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert (outside / "instance.json").exists()
        assert str(outside) in captured.text
        assert "(GAIA_DAEMON_HOME)" in captured.text

    def test_skip_note_names_no_variable_when_none_is_set(
        self, installer_home, monkeypatch, fs
    ):
        """The note must not blame a variable the user never exported."""
        outside = Path("/elsewhere/daemon")
        fs.create_file(outside / "instance.json", contents="{}")
        monkeypatch.setattr(uc, "_daemon_host_dir", lambda: outside)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert (outside / "instance.json").exists()
        assert "is outside the GAIA home, so it is left alone" in captured.text
        assert "GAIA_DAEMON_HOME" not in captured.text
        assert "GAIA_HOME" not in captured.text

    def test_running_daemon_is_stopped_before_host_is_deleted(
        self, installer_home, monkeypatch
    ):
        from gaia.daemon import client

        host = installer_home / ".gaia" / "host"
        state = {"alive": True, "host_present_at_shutdown": None}
        monkeypatch.setattr(
            "gaia.daemon.instance.pid_alive", lambda pid: state["alive"]
        )

        def _shutdown(inst, timeout=5.0):
            state["host_present_at_shutdown"] = (host / "instance.json").exists()
            state["alive"] = False
            return True

        monkeypatch.setattr(client, "request_shutdown", _shutdown)
        monkeypatch.setattr(client, "wait_until_gone", lambda inst, timeout=10.0: True)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert state["host_present_at_shutdown"] is True
        assert not host.exists()
        assert "999999" in captured.text

    def test_daemon_that_will_not_stop_aborts_before_deleting(
        self, installer_home, monkeypatch
    ):
        from gaia.daemon import client

        monkeypatch.setattr("gaia.daemon.instance.pid_alive", lambda pid: True)
        monkeypatch.setattr(client, "request_shutdown", lambda inst, timeout=5.0: True)
        monkeypatch.setattr(client, "wait_until_gone", lambda inst, timeout=10.0: False)
        monkeypatch.setattr(
            "gaia.daemon.instance.terminate_instance", lambda inst, timeout=5.0: None
        )
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_ABORTED, captured.text
        gaia = installer_home / ".gaia"
        assert (gaia / "host" / "instance.json").exists()
        assert (gaia / "chat" / "history.db").exists()
        assert "gaia daemon stop" in captured.text

    def test_daemon_state_unverifiable_without_psutil_aborts(
        self, installer_home, monkeypatch
    ):
        def _no_psutil(pid):
            raise ModuleNotFoundError("No module named 'psutil'")

        monkeypatch.setattr("gaia.daemon.instance.pid_alive", _no_psutil)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_ABORTED, captured.text
        assert (installer_home / ".gaia" / "host" / "instance.json").exists()
        assert "psutil" in captured.text


class _FakeWinreg:
    """Just enough of ``winreg`` for HKCU\\Environment\\Path."""

    HKEY_CURRENT_USER = "HKCU"
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1
    REG_EXPAND_SZ = 2

    def __init__(self, value, kind=REG_EXPAND_SZ):
        self.values = {} if value is None else {"Path": (value, kind)}
        self.writes = []

    class _Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def OpenKey(self, root, sub, reserved=0, access=0):  # noqa: N802
        assert (root, sub) == ("HKCU", "Environment")
        return self._Key()

    def QueryValueEx(self, key, name):  # noqa: N802
        if name not in self.values:
            raise FileNotFoundError(name)
        return self.values[name]

    def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
        self.writes.append((name, kind, value))
        self.values[name] = (value, kind)


class TestWindowsUserPath:
    HOME = "C:\\Users\\me"

    def test_strip_removes_only_installer_entries(self):
        raw = (
            "%USERPROFILE%\\AppData\\Local\\Microsoft\\WindowsApps;"
            "C:\\Users\\ME\\.gaia\\venv\\Scripts\\;"
            '"C:\\Users\\me\\.gaia\\bin";'
            "C:\\Users\\me\\.gaia\\binaries;"
            "%LOCALAPPDATA%\\Programs\\GAIA"
        )

        new_raw, removed = uc._strip_user_path_entries(
            raw, uc._installer_windows_path_dirs(self.HOME)
        )

        assert new_raw == (
            "%USERPROFILE%\\AppData\\Local\\Microsoft\\WindowsApps;"
            "C:\\Users\\me\\.gaia\\binaries;"
            "%LOCALAPPDATA%\\Programs\\GAIA"
        )
        assert len(removed) == 2

    def test_purge_rewrites_registry_keeping_kind_and_vars(
        self, installer_home, monkeypatch
    ):
        home = installer_home
        raw = f"%USERPROFILE%\\bin;{home}\\.gaia\\venv\\Scripts;{home}\\.gaia\\bin"
        fake = _FakeWinreg(raw)
        monkeypatch.setitem(sys.modules, "winreg", fake)
        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        broadcasts = []
        monkeypatch.setattr(
            uc, "_broadcast_environment_change", lambda: broadcasts.append(1) or True
        )
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert fake.writes == [("Path", fake.REG_EXPAND_SZ, "%USERPROFILE%\\bin")]
        assert broadcasts == [1]

    def test_dry_run_does_not_write_registry(self, installer_home, monkeypatch):
        home = installer_home
        fake = _FakeWinreg(f"{home}\\.gaia\\bin")
        monkeypatch.setitem(sys.modules, "winreg", fake)
        monkeypatch.setattr(uc, "_is_windows", lambda: True)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, dry_run=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert fake.writes == []
        assert f"{home}\\.gaia\\bin" in captured.text

    def test_no_user_path_value_is_a_noop(self, installer_home, monkeypatch):
        fake = _FakeWinreg(None)
        monkeypatch.setitem(sys.modules, "winreg", fake)
        monkeypatch.setattr(uc, "_is_windows", lambda: True)

        exit_code = uc.run(_ns(purge=True, yes=True), printer=_Capture())

        assert exit_code == uc.EXIT_OK
        assert fake.writes == []


# ---------------------------------------------------------------------------
# An unreadable shell rc file must not strand the user's data
# ---------------------------------------------------------------------------


class TestUnreadablePathEditDoesNotBlockThePurge:
    """Tidying up PATH is a side task of ``--purge``.

    Failing to *read* one shell rc file used to abort the plan before a single
    path was deleted, so a root-owned ``~/.profile`` kept ``~/.gaia/chat`` and
    ``documents`` on disk — data the unreadable file has nothing to do with.
    The write side already reported and carried on; the read side now matches.
    """

    @staticmethod
    def _unreadable_profile(fake_home: Path) -> Path:
        rc = fake_home / ".profile"
        rc.write_text('export PATH="$PATH:/usr/local/bin"\n')
        return rc

    def test_the_unreadable_file_is_reported_not_raised(self, fake_home, monkeypatch):
        rc = self._unreadable_profile(fake_home)

        def _explode(self, *_args, **_kwargs):
            raise PermissionError(13, "Permission denied")

        # Patch the concrete class of the path object the function will build:
        # under pyfakefs that is not this module's ``Path``.
        monkeypatch.setattr(type(rc), "read_bytes", _explode)

        to_edit, hand_edited, unreadable = uc._rc_edit_candidates(fake_home)

        assert to_edit == []
        assert hand_edited == []
        assert len(unreadable) == 1
        assert ".profile" in unreadable[0]
        assert "by hand" in unreadable[0], "the message must say what to do"

    def test_the_purge_still_deletes_and_still_exits_non_zero(
        self, fake_home, monkeypatch
    ):
        _seed_gaia_tree(fake_home)
        gaia = fake_home / ".gaia"

        plan = uc.UninstallPlan()
        plan.tiered_paths.append(("--purge", gaia / "chat"))
        plan.tiered_paths.append(("--purge", gaia / "venv"))
        plan.blocked_edits.append("could not read /home/u/.profile: denied")

        captured = _Capture()
        exit_code = uc.execute_plan(
            plan, allowed_roots=uc._safe_roots(home=fake_home), printer=captured
        )

        assert exit_code == uc.EXIT_FS_ERROR, captured.text
        assert "could not read" in captured.text
        assert not (gaia / "chat").exists(), "the user's data must still go"
        assert not (gaia / "venv").exists()


# ---------------------------------------------------------------------------
# #5585: --purge removes what GAIA learned and stored, and says what it keeps
# ---------------------------------------------------------------------------

_USER_DATA_FILES = (
    "memory.db",
    "memory.db-wal",
    "memory.db-shm",
    "file_index.db",
    "file_index.db-wal",
    "scratchpad.db",
    "goals.db",
    "goals.db-shm",
    "config.json",
    "config.json.lock",
    "catalog-cache.json",
    "backend.pid",
    "electron-main.log",
    "electron-updater.log",
    "electron-startup-failures.json",
)
_USER_DATA_DIRS = (
    "config.json.lock.d",
    "sessions",
    "agents/gaia",
    "tui",
    "ui",
    "cache/rag",
    "logs",
    "seeder",
    "backend-pids",
)


def _seed_user_data(gaia: Path) -> None:
    for name in _USER_DATA_FILES:
        (gaia / name).write_text("{}" if name == "config.json" else "data")
    for name in _USER_DATA_DIRS:
        (gaia / name).mkdir(parents=True)
        (gaia / name / "f").write_text("data")
    # Not GAIA's to delete: connector setup, the user's own skills, a stranger.
    (gaia / "connectors").mkdir()
    (gaia / "connectors" / "grants.json").write_text("{}")
    (gaia / "skills" / "mine").mkdir(parents=True)
    (gaia / "skills" / "mine" / "SKILL.md").write_text("---\nname: mine\n---\n")
    (gaia / "someone-elses.txt").write_text("not ours")


def _write_shim(path: Path, target: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\nexec "{target}" "$@"\n')


class TestPurgeUserData:
    def test_purge_removes_learned_data_and_keeps_what_is_not_gaias(
        self, fake_home, cleared_credentials
    ):
        _seed_gaia_tree(fake_home)
        gaia = fake_home / ".gaia"
        _seed_user_data(gaia)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        for name in (*_USER_DATA_FILES, *_USER_DATA_DIRS):
            assert not (gaia / name).exists(), f"{name} should be gone"
        assert not (gaia / "agents").exists()
        assert not (gaia / "cache").exists()
        for kept in (
            "mcp_servers.json",
            "connectors/grants.json",
            "skills/mine/SKILL.md",
            "someone-elses.txt",
        ):
            assert (gaia / kept).exists(), f"{kept} must survive a purge"
        assert cleared_credentials == ["cleared"]
        assert (
            "[kept] in " in captured.text
            and "connectors, mcp_servers.json, skills, someone-elses.txt"
            in captured.text
        ), captured.text

    def test_credentials_are_cleared_before_the_venv_is_deleted(
        self, fake_home, monkeypatch
    ):
        _seed_gaia_tree(fake_home)
        venv = fake_home / ".gaia" / "venv"
        seen = []

        def _clear(printer=print):
            seen.append(venv.exists())
            return True

        monkeypatch.setattr(uc, "_clear_credentials", _clear)
        assert uc.run(_ns(purge=True, yes=True), printer=_Capture()) == uc.EXIT_OK
        assert seen == [True]

    def test_a_failed_credential_clear_is_reported_and_exits_non_zero(
        self, fake_home, monkeypatch
    ):
        _seed_gaia_tree(fake_home)
        monkeypatch.setattr(uc, "_clear_credentials", lambda printer=print: False)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_FS_ERROR, captured.text
        assert not (fake_home / ".gaia" / "chat").exists(), "the data must still go"

    def test_venv_tier_leaves_credentials_and_user_data(
        self, fake_home, cleared_credentials
    ):
        _seed_gaia_tree(fake_home)
        _seed_user_data(fake_home / ".gaia")
        assert uc.run(_ns(venv=True, yes=True), printer=_Capture()) == uc.EXIT_OK
        assert cleared_credentials == []
        assert (fake_home / ".gaia" / "memory.db").exists()

    def test_another_gaia_home_leaves_the_shared_credential_store_alone(
        self, fake_home, monkeypatch, cleared_credentials
    ):
        other = fake_home / "alt-gaia"
        other.mkdir()
        (other / "memory.db").write_text("facts")
        monkeypatch.setenv("GAIA_HOME", str(other))
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not (other / "memory.db").exists()
        assert cleared_credentials == []
        assert "leaves them alone" in captured.text

    def test_dry_run_lists_only_paths_that_exist(self, fake_home, cleared_credentials):
        gaia = fake_home / ".gaia"
        gaia.mkdir()
        (gaia / "memory.db").write_text("facts")
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, dry_run=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        removed = [line for line in captured.lines if line.startswith("  (--purge)")]
        assert removed[0].endswith(str(gaia / "memory.db")), captured.text
        assert not any(
            path in captured.text
            for path in (str(gaia / "venv"), str(gaia / "goals.db"), "memory.db-wal")
        ), captured.text
        assert "OS credential store (gaia.connections)" in captured.text
        assert (gaia / "memory.db").exists()
        assert cleared_credentials == []


@pytest.mark.skipif(sys.platform == "win32", reason="the shim is POSIX-only")
class TestDesktopShim:
    def test_purge_removes_the_shim_that_points_into_this_venv(self, fake_home):
        _seed_gaia_tree(fake_home)
        shim = fake_home / ".local" / "bin" / "gaia"
        _write_shim(shim, fake_home / ".gaia" / "venv" / "bin" / "gaia")
        captured = _Capture()

        dry = uc.run(_ns(purge=True, dry_run=True), printer=captured)
        assert dry == uc.EXIT_OK and f"(--purge) {shim}" in captured.text
        assert shim.exists()

        assert uc.run(_ns(purge=True, yes=True), printer=_Capture()) == uc.EXIT_OK
        assert not shim.exists()

    @pytest.mark.parametrize(
        "content",
        [
            '#!/bin/sh\nexec "/usr/local/bin/gaia" "$@"\n',
            '#!/bin/sh\nexec "/fake/home/user/.gaia/venv/bin/gaia" "$@"\nrm -rf ~\n',
            "#!/bin/sh\n# my own wrapper\n",
        ],
    )
    def test_a_shim_that_is_not_gaias_is_left_alone(self, fake_home, content):
        _seed_gaia_tree(fake_home)
        shim = fake_home / ".local" / "bin" / "gaia"
        shim.parent.mkdir(parents=True)
        shim.write_text(content)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured)

        assert exit_code == uc.EXIT_OK, captured.text
        assert shim.read_text() == content
        assert "is not the desktop app's shim" in captured.text

    def test_a_symlinked_shim_is_left_alone(self, fake_home, fs):
        _seed_gaia_tree(fake_home)
        target = fake_home / "elsewhere" / "gaia"
        _write_shim(target, fake_home / ".gaia" / "venv" / "bin" / "gaia")
        shim = fake_home / ".local" / "bin" / "gaia"
        shim.parent.mkdir(parents=True)
        fs.create_symlink(shim, target)

        assert uc.run(_ns(purge=True, yes=True), printer=_Capture()) == uc.EXIT_OK
        assert shim.is_symlink() and target.exists()

    def test_xdg_bin_home_is_where_the_shim_lives(self, fake_home, monkeypatch):
        _seed_gaia_tree(fake_home)
        xdg = fake_home / "xdg-bin"
        monkeypatch.setenv("XDG_BIN_HOME", str(xdg))
        _write_shim(xdg / "gaia", fake_home / ".gaia" / "venv" / "bin" / "gaia")

        assert uc.run(_ns(purge=True, yes=True), printer=_Capture()) == uc.EXIT_OK
        assert not (xdg / "gaia").exists()

    def test_a_shim_rewritten_after_the_plan_is_kept(self, fake_home):
        _seed_gaia_tree(fake_home)
        shim = fake_home / ".local" / "bin" / "gaia"
        _write_shim(shim, fake_home / ".gaia" / "venv" / "bin" / "gaia")
        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        assert plan.shim_path == shim
        shim.write_text("#!/bin/sh\necho mine\n")

        uc.execute_plan(
            plan, allowed_roots=uc._safe_roots(home=fake_home), printer=_Capture()
        )
        assert shim.read_text() == "#!/bin/sh\necho mine\n"


@pytest.fixture
def recording_keyring():
    """An in-memory keyring that records the service of every call."""
    import keyring

    from tests.conftest import _make_in_memory_keyring

    backend = _make_in_memory_keyring()
    services: List[str] = []
    for method in ("get_password", "set_password", "delete_password"):
        original = getattr(backend, method)

        def _recorded(service, *args, _original=original):
            services.append(service)
            return _original(service, *args)

        setattr(backend, method, _recorded)
    previous = keyring.get_keyring()
    keyring.set_keyring(backend)
    try:
        yield backend, services
    finally:
        keyring.set_keyring(previous)


class TestCredentialStore:
    def test_clears_gaias_entries_and_touches_no_other_service(self, recording_keyring):
        from gaia.connectors import store
        from gaia.llm.lemonade_choice import API_KEY_SECRET_NAME
        from gaia.llm.providers.fireworks import API_KEY_SECRET_NAME as FIREWORKS
        from gaia.messaging.slack import credentials as slack

        backend, services = recording_keyring
        gaia_entries = {
            "google:default": "{}",
            "provider:google": "{}",
            f"secret:{FIREWORKS}": "fw-key",
            f"secret:{API_KEY_SECRET_NAME}": "lemon-key",
            slack.BOT_TOKEN_KEY: "xoxb",
            slack.APP_TOKEN_KEY: "xapp",
        }
        for username, value in gaia_entries.items():
            backend._store[(store.SERVICE_NAME, username)] = value
        # Kept: mcp_servers.json survives the purge and still names this secret.
        mcp_secret = (store.SERVICE_NAME, "mcp-github:GITHUB_PERSONAL_ACCESS_TOKEN")
        backend._store[mcp_secret] = "ghp"
        backend._store[("gaia.hub", "hub-token")] = "hub"
        backend._store[("someone.else", "google:default")] = "theirs"
        services.clear()
        captured = _Capture()

        assert _REAL_CLEAR_CREDENTIALS(printer=captured) is True, captured.text

        assert uc.CREDENTIAL_SERVICE == store.SERVICE_NAME
        assert set(services) == {"gaia.connections"}
        assert set(backend._store) == {
            mcp_secret,
            ("gaia.hub", "hub-token"),
            ("someone.else", "google:default"),
        }
        assert "[removed] GAIA's sign-ins and API keys" in captured.text

    def test_every_connected_account_is_cleared(self, recording_keyring):
        from gaia.connectors import accounts, store

        backend, _services = recording_keyring
        for sub, email in (("alice", "alice@example.com"), ("bob", "bob@example.com")):
            accounts.save_signed_in_account(
                "google",
                account_id=sub,
                email=email,
                refresh_token=f"rt-{sub}",
                scopes=["openid"],
                client_id_hash="h",
            )
        assert len(accounts.list_accounts("google")) == 2

        assert _REAL_CLEAR_CREDENTIALS(printer=_Capture()) is True

        assert accounts.list_accounts("google") == []
        assert not any(
            service == store.SERVICE_NAME and user.startswith("google:")
            for service, user in backend._store
        )

    @pytest.mark.parametrize("module", ["fail", "null"])
    def test_no_usable_credential_store_is_a_skip_not_an_error(self, module):
        """Headless Linux has keyring but no backend; nothing was saved there."""
        import importlib

        import keyring

        backend = importlib.import_module(f"keyring.backends.{module}").Keyring()
        previous = keyring.get_keyring()
        keyring.set_keyring(backend)
        try:
            captured = _Capture()
            assert _REAL_CLEAR_CREDENTIALS(printer=captured) is True
        finally:
            keyring.set_keyring(previous)
        assert "[skip] OS credential store (none is available here" in captured.text
        assert "[error]" not in captured.text

    def test_a_store_failure_is_reported_not_swallowed(
        self, recording_keyring, monkeypatch
    ):
        from gaia.connectors import accounts
        from gaia.connectors.errors import ConnectorsError

        def _boom(provider, **kwargs):
            raise ConnectorsError("keychain locked")

        monkeypatch.setattr(accounts, "delete_connection", _boom)
        captured = _Capture()

        assert _REAL_CLEAR_CREDENTIALS(printer=captured) is False
        assert "keychain locked" in captured.text
        assert "[removed]" not in captured.text


class TestTheLemonadeCheckDidNotRun:
    """A crashed probe is not evidence that Lemonade is absent (#5772)."""

    def test_a_failed_check_is_reported_instead_of_nothing_to_do(self, monkeypatch):
        from gaia.installer import lemonade_installer

        monkeypatch.setattr(
            lemonade_installer.LemonadeInstaller,
            "check_installation",
            lambda self: lemonade_installer.LemonadeInfo(
                installed=False,
                error="registry read failed",
                check_failed=True,
            ),
        )
        captured = _Capture()

        assert uc._remove_lemonade(printer=captured) is False

        assert "installation check failed: registry read failed" in captured.text
        assert "nothing to do" not in captured.text
        assert "uninstalled" not in captured.text

    def test_an_absent_lemonade_is_still_nothing_to_do(self, monkeypatch):
        from gaia.installer import lemonade_installer

        monkeypatch.setattr(
            lemonade_installer.LemonadeInstaller,
            "check_installation",
            lambda self: lemonade_installer.LemonadeInfo(
                installed=False,
                error="Lemonade Server not found",
            ),
        )
        captured = _Capture()

        assert uc._remove_lemonade(printer=captured) is True
        assert "not installed" in captured.text

    def test_a_failed_check_turns_the_run_into_completed_with_errors(
        self, fake_home, monkeypatch
    ):
        from gaia.installer import lemonade_installer

        _seed_gaia_tree(fake_home)
        monkeypatch.setattr(
            lemonade_installer.LemonadeInstaller,
            "check_installation",
            lambda self: lemonade_installer.LemonadeInfo(
                installed=False,
                error="registry read failed",
                check_failed=True,
            ),
        )
        captured = _Capture()

        exit_code = uc.run(
            _ns(purge=True, purge_lemonade=True, yes=True), printer=captured
        )

        assert exit_code == uc.EXIT_FS_ERROR, captured.text
        assert "completed with errors" in captured.text
        assert "gaia uninstall: done." not in captured.text


class TestPurgeDesktopBrowserData:
    """The desktop app's browser pane keeps website sign-ins outside ~/.gaia."""

    def _seed(self, fake_home):
        app_data = uc._desktop_app_data_dirs(fake_home)[0]
        partition = app_data / "Partitions" / "gaia-browser-pane"
        (partition / "Network").mkdir(parents=True)
        (partition / "Network" / "Cookies").write_text("session=abc")
        recent = app_data / "browser-pane-recent.json"
        recent.write_text("[]")
        # The app's own settings in the same folder are not the browser's.
        (app_data / "Preferences").write_text("{}")
        return app_data, partition, recent

    def test_purge_removes_the_browser_pane_sign_ins(self, fake_home):
        _seed_gaia_tree(fake_home)
        app_data, partition, recent = self._seed(fake_home)
        captured = _Capture()

        exit_code = uc.run(_ns(purge=True, yes=True), printer=captured, home=fake_home)

        assert exit_code == uc.EXIT_OK, captured.text
        assert not partition.exists()
        assert not recent.exists()
        assert (app_data / "Preferences").exists()

    def test_purge_plan_lists_them_and_venv_does_not(self, fake_home):
        _, partition, recent = self._seed(fake_home)
        purge = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        assert partition in purge.unique_paths()
        assert recent in purge.unique_paths()
        venv = uc.build_plan(
            venv=True,
            purge=False,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        assert partition not in venv.unique_paths()

    def test_purge_of_another_gaia_home_leaves_them(self, fake_home, monkeypatch):
        _, partition, _ = self._seed(fake_home)
        other = fake_home / "portable-gaia"
        other.mkdir()
        (other / "config.json").write_text("{}")
        monkeypatch.setenv("GAIA_HOME", str(other))
        plan = uc.build_plan(
            venv=False,
            purge=True,
            purge_lemonade=False,
            purge_models=False,
            home=fake_home,
        )
        assert partition not in plan.unique_paths()

    def test_purge_removes_the_agent_browser_saved_sessions(self, fake_home):
        sessions = fake_home / ".gaia" / "browser" / "sessions"
        sessions.mkdir(parents=True)
        (sessions / "example.com.enc").write_text("ciphertext")
        _seed_gaia_tree(fake_home)

        assert (
            uc.run(_ns(purge=True, yes=True), printer=_Capture(), home=fake_home) == 0
        )

        assert not (fake_home / ".gaia" / "browser").exists()


class TestPurgeCompanions:
    def test_locks_and_copies_set_aside_go_and_look_alikes_stay(self, fake_home):
        gaia = fake_home / ".gaia"
        gaia.mkdir()
        ours = (
            "config.json.lock",
            "config.json.unreadable",
            "config.damaged-20260102-030405.json",
            "memory.damaged-20260102-030405.db-wal",
            "memory.db.unread",
            "schedules.toml.lock",
            "schedules.toml.daemon.lock",
            "diagnostics-20260102-030405.tgz",
        )
        theirs = ("notes.lock", "my-memory.db.txt", "holiday.damaged-1.jpg", "a.tgz")
        for name in ours + theirs:
            (gaia / name).write_text("x")
        captured = _Capture()

        assert uc.run(_ns(purge=True, yes=True), printer=captured) == uc.EXIT_OK
        assert sorted(p.name for p in gaia.iterdir()) == sorted(theirs)

    def test_a_daemon_the_purge_does_not_stop_keeps_its_lock(
        self, fake_home, monkeypatch
    ):
        gaia = fake_home / ".gaia"
        gaia.mkdir()
        (gaia / "daemon.lock").write_text("")
        monkeypatch.setenv("GAIA_DAEMON_HOME", str(fake_home / "elsewhere"))

        assert uc.run(_ns(purge=True, yes=True), printer=_Capture()) == uc.EXIT_OK
        assert (gaia / "daemon.lock").exists()
