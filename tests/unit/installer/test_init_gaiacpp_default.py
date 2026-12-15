# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""`gaia init` gets gaiacpp when it is the GAIA agent, and never switches the agent itself.

gaiacpp is the default on a PC a release builds it for, so a fresh setup, and
an update of a user who never chose, must download it. A saved gaiapy is the
user's choice and is left alone. A download that fails is reported and leaves
setup incomplete; it never saves gaiapy in its place.
"""

from unittest.mock import MagicMock

import pytest

import gaia.config as config_mod
from gaia.config import GaiaConfig
from gaia.daemon.sidecars import fetch, gaiacpp_fetch
from gaia.daemon.sidecars import platform as plat
from gaia.daemon.sidecars.errors import KIND_NO_RELEASE, PlatformError
from gaia.installer import init_command
from gaia.installer.init_command import InitCommand, run_agent_refresh

pytestmark = pytest.mark.real_default_flagship


@pytest.fixture(autouse=True)
def _own_config_file(tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", tmp_path / "config.json")


@pytest.fixture
def pc(monkeypatch):
    """Set this PC's platform key."""

    def set_key(key):
        monkeypatch.setattr(plat, "current_platform_key", lambda *a, **k: key)

    set_key("win32-x64")
    return set_key


@pytest.fixture
def gaiacpp(tmp_path, monkeypatch):
    """Where gaiacpp is looked for, and a download that puts it there."""
    binary = tmp_path / "bin" / fetch.native_flagship_executable_name()
    monkeypatch.setattr(fetch, "native_flagship_candidates", lambda: [binary])
    monkeypatch.setattr(gaiacpp_fetch, "update_available", lambda path: False)

    def land(*_a, **_k):
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b"gaiacpp")
        binary.chmod(0o755)
        return binary

    download = MagicMock(side_effect=land)
    monkeypatch.setattr(gaiacpp_fetch, "download", download)
    return binary, download


def _cmd():
    return InitCommand(profile="gaia", yes=True)


def test_a_new_user_on_a_supported_pc_gets_gaiacpp(pc, gaiacpp):
    binary, download = gaiacpp
    cmd = _cmd()
    cmd._ensure_native_flagship()
    download.assert_called_once()
    assert binary.is_file()
    assert cmd._native_problem is None
    # The default is not written down: the user still has not chosen.
    assert GaiaConfig.load().flagship_agent is None


def test_an_explicit_gaiapy_is_kept_and_nothing_is_downloaded(pc, gaiacpp):
    _, download = gaiacpp
    GaiaConfig.save_key("flagship_agent", "gaiapy")
    _cmd()._ensure_native_flagship()
    download.assert_not_called()
    assert GaiaConfig.load().flagship_agent == "gaiapy"


def test_an_explicit_gaiacpp_is_downloaded_when_missing(pc, gaiacpp):
    _, download = gaiacpp
    GaiaConfig.save_key("flagship_agent", "gaiacpp")
    _cmd()._ensure_native_flagship()
    download.assert_called_once()


@pytest.mark.parametrize("key", ["linux-arm64", "darwin-x64"])
def test_a_pc_with_no_gaiacpp_build_stays_on_gaiapy(pc, gaiacpp, key):
    _, download = gaiacpp
    pc(key)
    _cmd()._ensure_native_flagship()
    download.assert_not_called()
    assert fetch.saved_flagship() == "gaiapy"


def test_an_installed_current_gaiacpp_is_not_downloaded_again(pc, gaiacpp):
    binary, download = gaiacpp
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"gaiacpp")
    binary.chmod(0o755)
    _cmd()._ensure_native_flagship()
    download.assert_not_called()


def test_a_failed_download_is_loud_and_never_switches_to_gaiapy(
    pc, gaiacpp, monkeypatch
):
    _, download = gaiacpp
    download.side_effect = PlatformError(
        "this GAIA release has no gaiacpp to download.", kind=KIND_NO_RELEASE
    )
    errors = []
    cmd = _cmd()
    monkeypatch.setattr(cmd, "_is_hub_agent_available", lambda *_: True)
    monkeypatch.setattr(cmd, "_print_error", errors.append)
    cmd._ensure_native_flagship()

    assert errors and "no gaiacpp to download" in errors[0]
    assert "gaia config set flagship_agent gaiapy" in errors[0]
    assert "gaia init" in errors[0]
    # Setup is incomplete, and says why.
    assert cmd._agent_install_note() == cmd._native_problem
    assert cmd._agent_component_state() == "failed"
    # Nothing was switched for the user.
    assert GaiaConfig.load().flagship_agent is None
    assert fetch.saved_flagship() == "gaiacpp"
    # Setup's row says the release has no gaiacpp, not that the network failed.
    assert cmd._agent_problem_kind == KIND_NO_RELEASE


def test_an_unreachable_download_is_not_called_a_missing_release(
    pc, gaiacpp, monkeypatch
):
    import requests

    _, download = gaiacpp
    try:
        raise RuntimeError("could not reach github.com") from requests.ConnectionError()
    except RuntimeError as exc:
        download.side_effect = exc
    cmd = _cmd()
    monkeypatch.setattr(cmd, "_print_error", lambda *_: None)
    cmd._ensure_native_flagship()
    assert cmd._agent_problem_kind == "transient"


def test_an_out_of_date_gaiacpp_stays_when_its_update_fails(pc, gaiacpp, monkeypatch):
    binary, download = gaiacpp
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"old gaiacpp")
    binary.chmod(0o755)
    monkeypatch.setattr(gaiacpp_fetch, "update_available", lambda path: True)
    download.side_effect = RuntimeError("could not reach github.com")
    warnings = []
    cmd = _cmd()
    monkeypatch.setattr(cmd, "_print_warning", warnings.append)
    cmd._ensure_native_flagship()

    assert cmd._native_problem is None
    assert cmd._agent_kept and cmd._agent_component_state() == "done"
    assert warnings and str(binary) in warnings[0]


def test_a_profile_without_the_flagship_does_not_fetch_gaiacpp(
    pc, gaiacpp, monkeypatch
):
    _, download = gaiacpp
    cmd = InitCommand(profile="chat", yes=True)
    monkeypatch.setattr(cmd, "_ensure_hub_agent_package", lambda: None)
    cmd._ensure_hub_agent_installed()
    download.assert_not_called()


def test_the_flagship_profile_fetches_gaiacpp_after_the_hub_agent(
    pc, gaiacpp, monkeypatch
):
    _, download = gaiacpp
    order = []
    cmd = _cmd()
    monkeypatch.setattr(
        cmd, "_ensure_hub_agent_package", lambda: order.append("hub agent")
    )
    download.side_effect = lambda *a, **k: order.append("gaiacpp")
    cmd._ensure_hub_agent_installed()
    assert order == ["hub agent", "gaiacpp"]


def test_the_desktop_update_still_opens_the_app_when_gaiacpp_cannot_be_had(
    pc, gaiacpp, monkeypatch, capsys
):
    _, download = gaiacpp
    download.side_effect = RuntimeError("could not reach github.com")
    monkeypatch.setattr(InitCommand, "_ensure_hub_agent_package", lambda self: None)
    assert run_agent_refresh() == init_command.AGENT_KEPT_EXIT
    last = capsys.readouterr().err.strip().splitlines()[-1]
    assert "gaiacpp" in last and "flagship_agent gaiapy" in last
