# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for LemonadeClient's Lemonade Server version floor."""

import logging

import pytest

from gaia.installer.init_command import INIT_PROFILES
from gaia.llm.lemonade_client import (
    LemonadeClient,
    LemonadeClientError,
    LemonadeStatus,
    LemonadeVersionError,
    check_lemonade_version,
)
from gaia.version import LEMONADE_MIN_VERSION, LEMONADE_VERSION

_REMEDY = "lemonade-server.ai"
_LOCAL_URL = "http://localhost:13305/api/v1"


@pytest.fixture(autouse=True)
def _users_own_server(monkeypatch):
    """Judge a server the user runs, whatever this machine has installed."""
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda base_url=None: False
    )


def _make_client():
    return LemonadeClient(host="localhost", port=13305)


class TestCheckLemonadeVersion:
    """``check_lemonade_version``: pass at the floor, raise below it or on unknown."""

    @pytest.mark.parametrize("found", ["11.9.0", "2026.39.1", "2026.44.0~4.deadbee"])
    def test_below_floor_raises_with_both_versions_and_the_fix(self, found):
        with pytest.raises(LemonadeVersionError) as excinfo:
            check_lemonade_version(found, _LOCAL_URL)
        message = str(excinfo.value)
        assert found in message
        assert LEMONADE_MIN_VERSION in message
        assert _REMEDY in message
        assert excinfo.value.found_version == found
        assert excinfo.value.min_version == LEMONADE_MIN_VERSION

    def test_version_error_is_a_client_error(self):
        assert issubclass(LemonadeVersionError, LemonadeClientError)

    def test_gaias_own_server_asks_the_user_for_nothing(self, monkeypatch):
        monkeypatch.setattr(
            "gaia.llm.lemonade_launcher.gaia_runs_lemonade",
            lambda base_url=None: True,
        )
        with pytest.raises(LemonadeVersionError) as excinfo:
            check_lemonade_version("11.9.0", _LOCAL_URL)
        message = str(excinfo.value)
        assert "GAIA updates its own Lemonade Server" in message
        assert "`gaia daemon restart`" in message
        assert "gaia init" not in message
        assert _REMEDY not in message

    # -- a server reporting no readable version is refused, not waved on --

    @pytest.mark.parametrize(
        "found,named",
        [("not-a-version", "'not-a-version'"), ("dev", "'dev'"), ("", "no version")],
    )
    def test_unreadable_server_version_is_refused_naming_it(self, found, named):
        with pytest.raises(LemonadeVersionError) as excinfo:
            check_lemonade_version(found, _LOCAL_URL)
        message = str(excinfo.value)
        assert named in message
        assert LEMONADE_MIN_VERSION in message
        assert _REMEDY in message

    @pytest.mark.parametrize(
        "found",
        [
            f"{LEMONADE_MIN_VERSION}~3.abc1234",
            f"v{LEMONADE_MIN_VERSION}",
            "2026.45.0",
            LEMONADE_VERSION,
            "2027.1.0",
        ],
    )
    def test_development_and_newer_builds_pass(self, found):
        check_lemonade_version(found, _LOCAL_URL)


class TestEnsureReadyRefusesAnOldServer:
    """Agents and `gaia llm` go through ensure_ready."""

    _URL = "http://gpu-box:13305/api/v1"

    @pytest.fixture(autouse=True)
    def _fresh_manager(self, monkeypatch):
        from gaia.llm.lemonade_manager import LemonadeManager

        monkeypatch.setenv("LEMONADE_BASE_URL", self._URL)
        LemonadeManager.reset()
        yield
        LemonadeManager.reset()

    def _serve(self, mocker, version):
        from gaia.llm.lemonade_manager import LemonadeManager

        status = LemonadeStatus(url=self._URL, running=True, version=version)
        mocker.patch.object(LemonadeClient, "get_status", return_value=status)
        return mocker.patch.object(LemonadeManager, "_try_preload_with_ctx")

    @pytest.mark.parametrize("found", ["10.2.0", "2026.39.1", None, "dev"])
    def test_an_old_server_is_refused_before_any_model_load(self, mocker, found):
        from gaia.llm.lemonade_manager import LemonadeManager

        preload = self._serve(mocker, found)

        with pytest.raises(LemonadeVersionError) as excinfo:
            LemonadeManager.ensure_ready(min_context_size=32768, base_url=self._URL)

        message = str(excinfo.value)
        assert (found or "no version") in message
        assert LEMONADE_MIN_VERSION in message
        assert _REMEDY in message
        preload.assert_not_called()
        assert LemonadeManager._initialized is False

    @pytest.mark.parametrize(
        "found", [LEMONADE_MIN_VERSION, f"{LEMONADE_MIN_VERSION}~3.abc1234", "2999.1.0"]
    )
    def test_a_supported_server_is_not_refused(self, mocker, found):
        from gaia.llm.lemonade_manager import LemonadeManager

        self._serve(mocker, found)

        assert LemonadeManager.ensure_ready(
            min_context_size=32768, base_url=self._URL, preload=False
        )


class TestGetStatusCatalogFailure:
    def test_failed_catalog_lookup_is_logged_and_loaded_models_still_report(
        self, mocker, caplog
    ):
        client = _make_client()
        mocker.patch.object(
            client,
            "health_check",
            return_value={
                "status": "ok",
                "version": LEMONADE_VERSION,
                "all_models_loaded": [
                    {
                        "model_name": "Gemma-4-E4B-it-GGUF",
                        "type": "llm",
                        "recipe_options": {"ctx_size": 65536},
                    }
                ],
            },
        )
        mocker.patch.object(
            client, "list_models", side_effect=LemonadeClientError("catalog down")
        )

        with caplog.at_level(logging.WARNING):
            status = client.get_status()

        assert "catalog down" in caplog.text
        assert [m["model_name"] for m in status.loaded_models] == [
            "Gemma-4-E4B-it-GGUF"
        ]


class TestTheFloorIsDefinedOnce:
    """The installer and the client gate read the same floor."""

    def test_no_profile_declares_its_own_floor(self):
        for profile_name, profile_config in INIT_PROFILES.items():
            assert "min_lemonade_version" not in profile_config, profile_name

    def test_the_floor_is_accepted_by_the_client_gate(self):
        check_lemonade_version(LEMONADE_MIN_VERSION, _LOCAL_URL)
