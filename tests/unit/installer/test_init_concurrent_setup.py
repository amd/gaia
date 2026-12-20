# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Two setups at once, and a GAIA home that can't be used.

Running the Agent UI's first-run setup and `gaia init` together used to unpack
GAIA's Lemonade into one folder twice and download every model twice.
"""

import os
import threading
import time

import pytest

from gaia.config import GaiaConfigError
from gaia.daemon.lock import try_lock, unlock
from gaia.installer import init_command
from gaia.installer.init_command import InitCommand
from gaia.llm.lemonade_embedded import EmbeddedLemonade, EmbeddedLemonadeError


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia"))
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    return tmp_path / "gaia"


def _hold(path):
    """Take *path*'s lock as another process would."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    assert try_lock(fd)
    return fd


def _release(fd):
    unlock(fd)
    os.close(fd)


def _wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


# ── one setup at a time ────────────────────────────────────────────────────


def test_a_second_setup_waits_for_the_first_and_says_so(home):
    cmd = InitCommand(profile="minimal", yes=True)
    warned, ran = [], threading.Event()
    cmd._print_warning = warned.append
    other = _hold(home / "init.lock")

    def second():
        with cmd._setup_lock():
            ran.set()

    thread = threading.Thread(target=second)
    thread.start()
    try:
        _wait_for(lambda: warned)
        assert not ran.is_set()
        assert "Another GAIA setup is running" in warned[0]
    finally:
        _release(other)
    thread.join(10)
    assert ran.is_set()


def test_a_lone_setup_takes_the_lock_without_a_word(home):
    cmd = InitCommand(profile="minimal", yes=True)
    warned = []
    cmd._print_warning = warned.append
    with cmd._setup_lock():
        fd = os.open(str(home / "init.lock"), os.O_RDWR)
        try:
            assert not try_lock(fd)
        finally:
            os.close(fd)
    assert warned == []


def test_the_lock_is_released_when_setup_fails(home, monkeypatch):
    cmd = InitCommand(profile="minimal", yes=True)
    monkeypatch.setattr(cmd, "_run_setup", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        cmd.run()
    fd = _hold(home / "init.lock")
    _release(fd)


def test_ctrl_c_while_waiting_cancels_cleanly(home, monkeypatch):
    cmd = InitCommand(profile="minimal", yes=True)
    other = _hold(home / "init.lock")
    monkeypatch.setattr(cmd, "_print_warning", lambda m: None)

    def interrupted(_s):
        raise KeyboardInterrupt

    monkeypatch.setattr(init_command.time, "sleep", interrupted)
    try:
        assert cmd.run() == 130
    finally:
        _release(other)


# ── one Lemonade install at a time ─────────────────────────────────────────


def test_an_install_another_process_finished_is_not_unpacked_again(
    tmp_path, monkeypatch
):
    manager = EmbeddedLemonade(home=tmp_path)
    installed, unpacked = threading.Event(), []
    monkeypatch.setattr(manager, "is_installed", installed.is_set)
    monkeypatch.setattr(
        manager, "_install_locked", lambda force: unpacked.append(force)
    )
    other = _hold(manager.root / "install.lock")
    result = []
    thread = threading.Thread(target=lambda: result.append(manager.install()))
    thread.start()
    time.sleep(0.3)
    assert not unpacked and not result
    installed.set()
    _release(other)
    thread.join(10)
    assert unpacked == [] and result == [manager.dist_dir]


def test_an_install_held_too_long_fails_naming_the_lock(tmp_path, monkeypatch):
    manager = EmbeddedLemonade(home=tmp_path)
    monkeypatch.setattr(manager, "is_installed", lambda: False)
    other = _hold(manager.root / "install.lock")
    try:
        with pytest.raises(EmbeddedLemonadeError) as raised:
            with manager._install_lock(timeout=0.2):
                pytest.fail("took a held lock")
    finally:
        _release(other)
    assert "install.lock" in str(raised.value)
    assert "gaia init" in str(raised.value)


# ── a GAIA home that can't be used ─────────────────────────────────────────


def test_a_home_that_is_a_file_is_named_before_anything_runs(home, capsys):
    home.parent.mkdir(parents=True, exist_ok=True)
    home.write_text("not a folder")
    with pytest.raises(GaiaConfigError) as raised:
        init_command._require_home_dir()
    assert "is a file, not a folder" in str(raised.value)
    assert str(home) in str(raised.value)
    assert init_command.run_init(profile="minimal", yes=True) == 1
    err = capsys.readouterr().err
    assert "is a file, not a folder" in err
    assert "Unexpected error" not in err


def test_a_home_link_to_nowhere_is_called_a_link(home, monkeypatch):
    monkeypatch.setattr(init_command.Path, "is_symlink", lambda self: True)
    monkeypatch.setattr(init_command.Path, "is_dir", lambda self: False)
    monkeypatch.setattr(
        init_command.Path,
        "mkdir",
        lambda self, *a, **k: (_ for _ in ()).throw(FileExistsError(17, "exists")),
    )
    with pytest.raises(GaiaConfigError) as raised:
        init_command._require_home_dir()
    assert "a link that doesn't lead to a folder" in str(raised.value)


def test_a_home_that_cant_be_made_says_how_to_move_it(home, monkeypatch):
    def refuse(self, *a, **k):
        raise OSError(40, "Too many levels of symbolic links")

    monkeypatch.setattr(init_command.Path, "mkdir", refuse)
    with pytest.raises(GaiaConfigError) as raised:
        init_command._require_home_dir()
    said = str(raised.value)
    assert "symbolic links" in said and "GAIA_HOME" in said
