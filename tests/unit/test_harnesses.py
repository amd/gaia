# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The harness table: one list of the programs that can answer as GAIA."""

import dataclasses
import json
from pathlib import Path

import pytest

from gaia.config import GaiaConfig
from gaia.daemon.sidecars import gaiacpp_fetch
from gaia.harnesses import (
    DEFAULT_HARNESS,
    HARNESSES,
    NATIVE_DEFAULT_PLATFORMS,
    PYTHON_HARNESS,
    HarnessUnavailableError,
    default_harness,
    harness,
    require_runnable,
)

_TUI_TABLE = (
    Path(__file__).resolve().parents[2]
    / "tui"
    / "internal"
    / "catalog"
    / "harnesses.json"
)

pytestmark = pytest.mark.real_default_flagship


def test_the_tui_reads_the_same_harnesses():
    doc = json.loads(_TUI_TABLE.read_text(encoding="utf-8"))
    assert doc["harnesses"] == [dataclasses.asdict(h) for h in HARNESSES]
    assert doc["default"] == {
        "harness": DEFAULT_HARNESS,
        "native_platforms": list(NATIVE_DEFAULT_PLATFORMS),
        "elsewhere": PYTHON_HARNESS,
    }


def test_gaiacpp_is_the_recommended_default_and_not_beta():
    assert DEFAULT_HARNESS == "gaiacpp"
    assert [h.name for h in HARNESSES if h.status == "recommended"] == ["gaiacpp"]
    assert [h.name for h in HARNESSES if h.status == "beta"] == ["gaiacode"]
    # The Python agent stays a runnable choice.
    assert harness("gaiapy").runnable


@pytest.mark.parametrize("key", ["win32-x64", "linux-x64", "darwin-arm64"])
def test_the_default_is_gaiacpp_where_a_release_builds_it(key):
    assert default_harness(key) == "gaiacpp"


@pytest.mark.parametrize("key", ["darwin-x64", "linux-arm64", "win32-arm64"])
def test_the_default_is_gaiapy_where_no_gaiacpp_can_be_downloaded(key):
    assert default_harness(key) == "gaiapy"


@pytest.mark.real_build_origin
def test_gaia_from_source_defaults_to_gaiapy_until_gaiacpp_is_built(
    tmp_path, monkeypatch
):
    from gaia import version
    from gaia.daemon.sidecars import fetch

    root = tmp_path / "checkout"
    (root / "cpp").mkdir(parents=True)
    monkeypatch.delenv(gaiacpp_fetch.ASSETS_URL_ENV, raising=False)
    monkeypatch.delenv(fetch.NATIVE_FLAGSHIP_PATH_ENV, raising=False)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(version, "runs_from_checkout", lambda: True)
    monkeypatch.setattr(version, "checkout_root", lambda: root)
    assert default_harness("win32-x64") == "gaiapy"

    built = root / "cpp" / "build" / "Release" / fetch.native_flagship_executable_name()
    built.parent.mkdir(parents=True)
    built.write_bytes(b"gaiacpp")
    built.chmod(0o755)
    assert default_harness("win32-x64") == "gaiacpp"


def test_the_default_platforms_are_the_ones_a_release_attaches():
    assert set(NATIVE_DEFAULT_PLATFORMS) == set(gaiacpp_fetch.ASSETS)


def test_gaiacode_is_known_but_not_yet_runnable():
    code = harness("gaiacode")
    assert code is not None and code.native and code.status == "beta"
    assert not code.runnable


def test_config_set_offers_only_runnable_harnesses():
    assert GaiaConfig.FLAGSHIP_AGENT_CHOICES == tuple(
        h.name for h in HARNESSES if h.runnable
    )


@pytest.mark.parametrize("name", ["gaiapy", "gaiacpp"])
def test_a_runnable_harness_passes(name):
    assert require_runnable(name) == name


@pytest.mark.parametrize("name", ["gaiacode", "rust"])
def test_a_harness_that_cannot_run_names_the_fix(name):
    with pytest.raises(HarnessUnavailableError) as e:
        require_runnable(name)
    assert name in str(e.value) and "Settings" in str(e.value)


def test_the_eval_override_runs_only_the_harness_it_names(monkeypatch):
    monkeypatch.setenv("GAIA_UNPROVEN_HARNESS", "gaiacode")
    assert require_runnable("gaiacode") == "gaiacode"
    # It never makes an unknown name runnable.
    with pytest.raises(HarnessUnavailableError):
        require_runnable("rust")


def test_without_the_override_a_saved_gaiacode_still_refuses(monkeypatch):
    monkeypatch.delenv("GAIA_UNPROVEN_HARNESS", raising=False)
    with pytest.raises(HarnessUnavailableError):
        require_runnable("gaiacode")
