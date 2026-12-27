# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The "Lemonade is not running" remedies point at commands that work.

`gaia init` installs GAIA's own Lemonade, so a missing server is fixed by
`gaia init`, never by a trip to lemonade-server.ai. These messages print after
auto-start already failed, so they must not promise it will happen.
"""

from unittest.mock import patch

import pytest

from gaia.llm.lemonade_launcher import StartHint
from gaia.llm.lemonade_manager import LemonadeManager

START = "GAIA starts its Lemonade Server when it needs it. To start it now, run: x"


def _assert_no_dead_remedy(text: str) -> None:
    assert "lemonade-server.ai" not in text
    assert "lemonade-server" not in text
    assert "automatically start" not in text


@pytest.fixture
def start_hint():
    with patch(
        "gaia.llm.lemonade_manager.describe_start_hint",
        return_value=StartHint(instruction=START),
    ):
        yield


def test_not_installed_points_at_gaia_init(capsys, start_hint, no_configured_url):
    with patch.object(LemonadeManager, "is_lemonade_installed", return_value=False):
        LemonadeManager.print_server_error()

    err = capsys.readouterr().err
    assert "gaia init" in err
    _assert_no_dead_remedy(err)


def test_installed_but_stopped_prints_the_resolved_start_hint(
    capsys, start_hint, no_configured_url
):
    with patch.object(LemonadeManager, "is_lemonade_installed", return_value=True):
        LemonadeManager.print_server_error()

    err = capsys.readouterr().err
    assert START in err
    _assert_no_dead_remedy(err)


def test_gaias_own_server_counts_as_installed(monkeypatch):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    with (
        patch(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade.is_installed",
            return_value=True,
        ),
        patch("gaia.llm.lemonade_manager.LemonadeClient") as client_cls,
    ):
        assert LemonadeManager.is_lemonade_installed() is True
    client_cls.assert_not_called()


@pytest.fixture
def no_configured_url(monkeypatch):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)


@pytest.mark.parametrize("embedded_installed", [True, False])
def test_print_server_error_unreachable_configured_url_is_not_uninstalled(
    capsys, monkeypatch, start_hint, embedded_installed
):
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://127.0.0.1:59999/api/v1")
    with (
        patch(
            "gaia.llm.lemonade_embedded.EmbeddedLemonade.is_installed",
            return_value=embedded_installed,
        ),
        patch("gaia.llm.lemonade_manager.LemonadeClient") as client_cls,
    ):
        LemonadeManager.print_server_error()

    err = capsys.readouterr().err
    assert "http://127.0.0.1:59999/api/v1 not reachable" in err
    assert "unset LEMONADE_BASE_URL" in err
    assert "not installed" not in err
    assert "gaia init" not in err
    assert START not in err
    assert len(err.strip().splitlines()) == 1
    _assert_no_dead_remedy(err)
    client_cls.assert_not_called()


def test_print_server_error_unreachable_saved_external_points_at_switch_back(
    capsys, monkeypatch, start_hint
):
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    with patch(
        "gaia.llm.lemonade_choice.external_lemonade_url",
        return_value="http://10.0.0.5:8000/api/v1",
    ):
        LemonadeManager.print_server_error()

    err = capsys.readouterr().err
    assert "http://10.0.0.5:8000/api/v1 not reachable" in err
    assert "gaia config set lemonade_mode gaia" in err
    assert "LEMONADE_BASE_URL" not in err
    assert "gaia init" not in err
