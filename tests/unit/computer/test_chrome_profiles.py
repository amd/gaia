# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Lifecycle of the disposable managed Chrome profile."""

import os
import stat
from pathlib import Path
from unittest.mock import Mock

import pytest

from gaia.computer.providers.windows import chrome_profiles as profiles


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(profiles.threading, "Thread", Mock())
    return tmp_path / "gaia-cua-profiles"


def test_launch_and_reclaim(root, monkeypatch, caplog):
    launch = Mock(return_value=Mock(pid=os.getpid()))
    monkeypatch.setattr(profiles.subprocess, "Popen", launch)
    profiles.launch_chrome(["chrome", "--app=test"])
    exe, arg, app = launch.call_args.args[0]
    assert (exe, app) == ("chrome", "--app=test")
    profile = Path(arg.removeprefix("--user-data-dir="))
    assert profile.parent == root
    (profile / "Cache").mkdir()
    profiles._reclaim(root)
    assert (profile / "Cache").exists()
    monkeypatch.setattr(profiles.psutil, "pid_exists", lambda pid: False)
    with monkeypatch.context() as patch:
        patch.setattr(
            profiles.shutil, "rmtree", Mock(side_effect=PermissionError("locked"))
        )
        profiles._reclaim(root)
    assert "locked" in caplog.text
    assert profile.with_suffix(".owner").exists()
    profiles._reclaim(root)
    assert not list(root.iterdir())


def test_reclaim_ignores_unowned_and_invalid_profiles(root, monkeypatch):
    root.mkdir()
    legacy = root.parent / "gaia-site-legacy"
    legacy.mkdir()
    monkeypatch.setattr(profiles.psutil, "pid_exists", lambda pid: False)
    for i, record in enumerate(
        [None, b"broken", b"gaia-chrome-v1 " + b"a" * 32 + b" 1"]
    ):
        folder = root / f"{i:032x}"
        folder.mkdir()
        if record:
            folder.with_suffix(".owner").write_bytes(record)
        profiles._reclaim(root)
        assert folder.exists()
    assert legacy.exists()


def test_failed_spawn_leaves_no_profile(root, monkeypatch):
    monkeypatch.setattr(
        profiles.subprocess, "Popen", Mock(side_effect=OSError("spawn"))
    )
    with pytest.raises(OSError, match="spawn"):
        profiles.launch_chrome(["chrome"])
    assert not list(root.iterdir())


def test_reject_windows_junction_and_symlink():
    junction = Mock(
        st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
    )
    link = Mock(st_mode=stat.S_IFLNK, st_file_attributes=0)
    assert not profiles._plain(junction, stat.S_ISDIR)
    assert not profiles._plain(link, stat.S_ISREG)
