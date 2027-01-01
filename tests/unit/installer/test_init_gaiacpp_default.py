# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Initial setup and upgrades require a working native GAIA engine."""

from unittest.mock import MagicMock

import pytest

import gaia.config as config_mod
from gaia.config import GaiaConfig
from gaia.daemon.sidecars import fetch, gaiacpp_fetch
from gaia.daemon.sidecars import platform as plat
from gaia.daemon.sidecars.errors import (
    KIND_CUSTOM_BUILD,
    KIND_NO_RELEASE,
    PlatformError,
)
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
    monkeypatch.setattr(fetch, "native_flagship_stamp", lambda _path: "0.28.2")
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


def test_a_legacy_gaiapy_setting_installs_the_native_engine(pc, gaiacpp):
    _, download = gaiacpp
    GaiaConfig.save_key("flagship_agent", "gaiapy")
    _cmd()._ensure_native_flagship()
    download.assert_called_once()
    assert GaiaConfig.load().flagship_agent == "gaiacpp"


def test_an_explicit_gaiacpp_is_downloaded_when_missing(pc, gaiacpp):
    _, download = gaiacpp
    GaiaConfig.save_key("flagship_agent", "gaiacpp")
    _cmd()._ensure_native_flagship()
    download.assert_called_once()


@pytest.mark.parametrize("key", ["linux-arm64", "win32-arm64"])
def test_a_pc_with_no_gaiacpp_build_reports_the_error(pc, gaiacpp, key):
    _, download = gaiacpp
    pc(key)
    download.side_effect = PlatformError("No build for this PC")
    cmd = _cmd()
    cmd._ensure_native_flagship()
    assert key in cmd._native_problem
    download.assert_not_called()
    assert fetch.saved_flagship() == "gaiacpp"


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

    # One reason, one way on: no "run gaia init again" for a release that has none.
    assert errors == [
        "gaiacpp could not be downloaded: this GAIA release has no gaiacpp to "
        "download. Build gaiacpp from cpp/ and set GAIA_GAIACPP_PATH."
    ]
    # Setup is incomplete, and says why.
    assert cmd._agent_install_note() == cmd._native_problem
    assert cmd._agent_component_state() == "failed"
    # Nothing was switched for the user.
    assert GaiaConfig.load().flagship_agent is None
    assert fetch.saved_flagship() == "gaiacpp"
    # Setup's row says the release has no gaiacpp, not that the network failed.
    assert cmd._agent_problem_kind == KIND_NO_RELEASE


def test_a_bad_override_is_reported_and_nothing_is_downloaded(
    pc, gaiacpp, tmp_path, monkeypatch
):
    _, download = gaiacpp
    typo = tmp_path / "gaiacpp-typo"
    monkeypatch.setenv("GAIA_GAIACPP_PATH", str(typo))
    errors = []
    cmd = _cmd()
    monkeypatch.setattr(cmd, "_print_error", errors.append)
    cmd._ensure_native_flagship()

    download.assert_not_called()
    assert len(errors) == 1 and f"GAIA_GAIACPP_PATH names {typo}" in errors[0]
    assert cmd._agent_install_note() == errors[0]
    assert cmd._agent_component_state() == "failed"


def test_a_custom_build_says_so_once_with_one_way_on(pc, gaiacpp, monkeypatch):
    _, download = gaiacpp
    GaiaConfig.save_key("flagship_agent", "gaiacpp")
    download.side_effect = gaiacpp_fetch.custom_build_error("0.28.1", "source")
    errors = []
    cmd = _cmd()
    monkeypatch.setattr(cmd, "_print_error", errors.append)
    cmd._ensure_native_flagship()

    assert errors == [
        "gaiacpp could not be downloaded: this is a custom build of GAIA "
        "(0.28.1), so there is no gaiacpp to download for it. "
        "Build gaiacpp from cpp/ and set GAIA_GAIACPP_PATH."
    ]
    # Not "run gaia init again" or "update GAIA": neither gets a custom build one.
    assert "gaia init" not in errors[0] and "update GAIA" not in errors[0]
    assert cmd._agent_problem_kind == KIND_CUSTOM_BUILD
    assert GaiaConfig.load().flagship_agent == "gaiacpp"


@pytest.mark.real_build_origin
def test_a_custom_build_with_no_choice_requires_a_local_binary(pc, gaiacpp):
    _, download = gaiacpp
    download.side_effect = gaiacpp_fetch.custom_build_error("0.28.1", "source")
    cmd = _cmd()
    cmd._ensure_native_flagship()
    assert "GAIA_GAIACPP_PATH" in cmd._native_problem
    assert GaiaConfig.load().flagship_agent is None


@pytest.mark.real_build_origin
def test_a_gaiacpp_built_from_the_checkout_is_named_and_not_downloaded(
    pc, tmp_path, monkeypatch
):
    built = tmp_path / "cpp" / "build" / fetch.native_flagship_executable_name()
    built.parent.mkdir(parents=True)
    built.write_bytes(b"gaiacpp")
    built.chmod(0o755)
    monkeypatch.setattr(gaiacpp_fetch, "runs_from_source", lambda: True)
    monkeypatch.setattr(fetch, "checkout_native_flagships", lambda: [built])
    monkeypatch.setattr(fetch, "native_flagship_stamp", lambda _path: "0.28.2")
    monkeypatch.setattr(fetch, "native_flagship_candidates", lambda: [built])
    download = MagicMock()
    monkeypatch.setattr(gaiacpp_fetch, "download", download)
    done = []
    cmd = _cmd()
    monkeypatch.setattr(cmd, "_print_success", done.append)
    cmd._ensure_native_flagship()

    download.assert_not_called()
    assert done == ["gaiacpp agent is installed, built from this checkout"]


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
    cmd._ensure_profile_agent()
    download.assert_not_called()


def test_the_flagship_profile_fetches_only_gaiacpp(pc, gaiacpp, monkeypatch):
    _, download = gaiacpp
    order = []
    cmd = _cmd()
    monkeypatch.setattr(
        cmd, "_ensure_hub_agent_package", lambda: order.append("hub agent")
    )
    download.side_effect = lambda *a, **k: order.append("gaiacpp")
    cmd._ensure_profile_agent()
    assert order == ["gaiacpp"]


def test_the_desktop_update_still_opens_the_app_when_gaiacpp_cannot_be_had(
    pc, gaiacpp, monkeypatch, capsys
):
    _, download = gaiacpp
    download.side_effect = RuntimeError("could not reach github.com")
    monkeypatch.setattr(InitCommand, "_ensure_hub_agent_package", lambda self: None)
    assert run_agent_refresh() == init_command.AGENT_KEPT_EXIT
    last = capsys.readouterr().err.strip().splitlines()[-1]
    assert "gaiacpp" in last and "GAIA_GAIACPP_PATH" in last


def test_python_install_alone_is_not_ready(monkeypatch):
    monkeypatch.setattr(InitCommand, "_is_hub_agent_available", lambda _: True)
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: None)
    assert not init_command._agent_ready_for_check("gaia")
    monkeypatch.setattr(fetch, "verified_native_flagship", lambda: "native")
    monkeypatch.setattr(gaiacpp_fetch, "installed_version", lambda _path: "0.28.2")
    assert init_command._agent_ready_for_check("gaia")


def test_a_failed_repair_never_keeps_an_engine_with_a_bad_checksum(pc, gaiacpp):
    binary, download = gaiacpp
    download()
    record = binary.parent / fetch.NATIVE_INSTALL_RECORD_NAME
    record.write_text('{"version":"0.28.2","sha256":"bad"}', encoding="utf-8")
    download.reset_mock()
    download.side_effect = RuntimeError("network unavailable")

    cmd = _cmd()
    cmd._ensure_native_flagship()
    download.assert_called_once()
    assert not cmd._agent_kept
    assert cmd._agent_component_state() == "failed"
    assert "network unavailable" in cmd._agent_install_note()
    assert not init_command._agent_ready_for_check("gaia")


def test_a_broken_explicit_binary_cannot_trigger_an_unrelated_install(
    pc, gaiacpp, monkeypatch
):
    binary, download = gaiacpp
    download()
    download.reset_mock()
    monkeypatch.setenv(fetch.NATIVE_FLAGSHIP_PATH_ENV, binary.as_posix())
    monkeypatch.setattr(
        fetch,
        "native_flagship_stamp",
        MagicMock(side_effect=PlatformError("bad executable")),
    )
    cmd = _cmd()
    cmd._ensure_native_flagship()
    download.assert_not_called()
    assert "bad executable" in cmd._agent_install_note()
    assert cmd._agent_component_state() == "failed"


def test_fresh_refresh_never_downloads_the_optional_launcher(pc, gaiacpp, monkeypatch):
    _, download = gaiacpp
    monkeypatch.setattr("gaia.hub.installer.read_sentinel", lambda _id: None)
    wrapper = MagicMock(side_effect=AssertionError("unexpected wrapper download"))
    monkeypatch.setattr(InitCommand, "_ensure_hub_agent_package", wrapper)
    assert run_agent_refresh() == 0
    wrapper.assert_not_called()
    download.assert_called_once()
