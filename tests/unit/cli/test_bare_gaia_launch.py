# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A bare ``gaia``: the terminal UI on gaiacpp in a terminal, the Agent UI otherwise."""

import sys

import pytest

from gaia import cli, tui_launch
from gaia.daemon.sidecars import fetch


@pytest.fixture
def launches(monkeypatch, tmp_path):
    """Record what a bare ``gaia`` starts, with a terminal UI installed."""
    seen = {"tui": [], "agent_ui": 0}
    tui = tmp_path / "gaia-cli"
    tui.write_bytes(b"")
    monkeypatch.setattr(sys, "argv", ["gaia"])
    monkeypatch.setattr(tui_launch, "terminal_ui_path", lambda: tui)
    monkeypatch.setattr(
        tui_launch, "run", lambda command: seen["tui"].append(command) or 0
    )
    monkeypatch.setattr(
        cli,
        "_launch_agent_ui",
        lambda **kw: seen.__setitem__("agent_ui", seen["agent_ui"] + 1),
    )
    monkeypatch.setattr(
        fetch, "native_flagship", lambda name="gaiacpp": tmp_path / "gaiacpp"
    )
    seen["path"] = tui
    return seen


def test_in_a_terminal_it_opens_the_terminal_ui_on_gaiacpp(launches, monkeypatch):
    monkeypatch.setattr(tui_launch, "terminal_attached", lambda: True)
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 0
    assert launches["tui"] == [[str(launches["path"]), "--agent-program", "gaiacpp"]]
    assert launches["agent_ui"] == 0


def test_without_a_terminal_it_still_opens_the_agent_ui(launches, monkeypatch):
    monkeypatch.setattr(tui_launch, "terminal_attached", lambda: False)
    cli.main()
    assert launches["tui"] == [] and launches["agent_ui"] == 1


def test_without_a_terminal_ui_installed_it_says_so_and_opens_the_agent_ui(
    launches, monkeypatch, capsys
):
    monkeypatch.setattr(tui_launch, "terminal_attached", lambda: True)
    monkeypatch.setattr(tui_launch, "terminal_ui_path", lambda: None)
    cli.main()
    assert launches["tui"] == [] and launches["agent_ui"] == 1
    said = capsys.readouterr().err
    assert "gaia-cli" in said and "Agent UI is starting instead" in said


def test_without_gaiacpp_it_starts_on_the_saved_program_and_says_how_to_get_it(
    launches, monkeypatch, capsys
):
    monkeypatch.setattr(tui_launch, "terminal_attached", lambda: True)
    monkeypatch.setattr(fetch, "native_flagship", lambda name="gaiacpp": None)
    with pytest.raises(SystemExit):
        cli.main()
    assert launches["tui"] == [[str(launches["path"])]], "no program is forced"
    assert "/agent gaiacpp" in capsys.readouterr().err


def test_the_explicit_flags_are_unchanged(launches, monkeypatch):
    monkeypatch.setattr(tui_launch, "terminal_attached", lambda: True)
    monkeypatch.setattr(sys, "argv", ["gaia", "--ui"])
    cli.main()
    assert launches["tui"] == [] and launches["agent_ui"] == 1


def test_the_saved_agent_program_is_never_rewritten(launches, monkeypatch):
    from gaia.config import GaiaConfig

    saved = []
    monkeypatch.setattr(GaiaConfig, "save_key", lambda *a, **k: saved.append(a))
    monkeypatch.setattr(tui_launch, "terminal_attached", lambda: True)
    with pytest.raises(SystemExit):
        cli.main()
    assert saved == []


def test_the_terminal_ui_is_found_under_the_name_installers_ship(tmp_path, monkeypatch):
    from gaia import config as config_mod

    suffix = ".exe" if sys.platform == "win32" else ""
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True)
    monkeypatch.setattr(config_mod, "gaia_home", lambda: home)
    monkeypatch.setattr(tui_launch, "_install_dir", lambda: None)
    monkeypatch.setattr(tui_launch.shutil, "which", lambda name: None)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "elsewhere" / "python"))
    assert tui_launch.terminal_ui_path() is None

    older = home / "bin" / f"gaia-tui{suffix}"
    older.write_bytes(b"")
    assert tui_launch.terminal_ui_path() == older
    current = home / "bin" / f"gaia-cli{suffix}"
    current.write_bytes(b"")
    assert tui_launch.terminal_ui_path() == current


def test_pythons_own_gaia_cli_script_is_never_taken_for_the_terminal_ui(
    tmp_path, monkeypatch
):
    # A pip install leaves `gaia-cli` beside python: the old name of this command.
    from gaia import config as config_mod

    suffix = ".exe" if sys.platform == "win32" else ""
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    stale = scripts / f"gaia-cli{suffix}"
    stale.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(scripts / f"python{suffix}"))
    monkeypatch.setattr(config_mod, "gaia_home", lambda: tmp_path / "home")
    monkeypatch.setattr(tui_launch, "_install_dir", lambda: None)
    monkeypatch.setattr(tui_launch.shutil, "which", lambda name: str(stale))
    assert tui_launch.terminal_ui_path() is None

    real = tmp_path / "installed" / f"gaia-cli{suffix}"
    real.parent.mkdir()
    real.write_bytes(b"")
    monkeypatch.setattr(tui_launch.shutil, "which", lambda name: str(real))
    assert tui_launch.terminal_ui_path() == real.resolve()
