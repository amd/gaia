# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A setting that loosens a guard is named at startup, never silently honored."""

import logging

import pytest

import gaia
from gaia import env as gaia_env

SWITCHES = tuple(gaia_env.GUARD_WEAKENING_SWITCHES)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in SWITCHES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delitem(gaia._PRE_DOTENV_ENVIRON, name, raising=False)


def _set(monkeypatch, name, value, from_dotenv=False):
    monkeypatch.setenv(name, value)
    if not from_dotenv:
        monkeypatch.setitem(gaia._PRE_DOTENV_ENVIRON, name, value)


def test_nothing_set_logs_nothing(caplog):
    with caplog.at_level(logging.WARNING):
        assert gaia_env.report_guard_weakening_switches() is None
    assert not caplog.records


def test_one_line_names_every_switch_set(monkeypatch, caplog):
    _set(monkeypatch, "GAIA_BROWSER_ALLOW_PRIVATE", "1")
    _set(monkeypatch, "GAIA_UI_ALLOWED_ORIGINS", "https://example.test")
    with caplog.at_level(logging.WARNING, logger="gaia.env"):
        line = gaia_env.report_guard_weakening_switches()
    assert len(caplog.records) == 1
    assert caplog.records[0].getMessage() == line
    assert "GAIA_BROWSER_ALLOW_PRIVATE" in line
    assert "GAIA_UI_ALLOWED_ORIGINS" in line
    assert "https://amd-gaia.ai/docs/sdk/security" in line
    # The value of a list could be anything; only names are logged.
    assert "example.test" not in line


def test_a_switch_from_a_dotenv_says_so(monkeypatch):
    _set(monkeypatch, "GAIA_BROWSER_ALLOW_PRIVATE", "true", from_dotenv=True)
    assert gaia_env.guard_weakening_switches() == [
        "GAIA_BROWSER_ALLOW_PRIVATE (from a .env file)"
    ]


@pytest.mark.parametrize("value", ["0", "false", "", "  ", "no"])
def test_a_flag_switched_off_is_not_named(monkeypatch, value):
    _set(monkeypatch, "GAIA_AUTONOMOUS_ALLOW_TUNNEL", value)
    assert gaia_env.guard_weakening_switches() == []


@pytest.mark.parametrize("value", ["1", "TRUE", " yes ", "on"])
def test_a_flag_switched_on_is_named(monkeypatch, value):
    _set(monkeypatch, "GAIA_SIDECAR_ALLOW_NO_TOKEN", value)
    assert gaia_env.guard_weakening_switches() == ["GAIA_SIDECAR_ALLOW_NO_TOKEN"]


def test_unattended_approval_counts_only_from_the_real_environment(monkeypatch):
    # A .env can't grant it (gaia.pre_dotenv_env), so a .env value is not named.
    _set(monkeypatch, "GAIA_AUTO_APPROVE_TOOLS", "1", from_dotenv=True)
    assert gaia_env.guard_weakening_switches() == []
    _set(monkeypatch, "GAIA_AUTO_APPROVE_TOOLS", "1")
    assert gaia_env.guard_weakening_switches() == ["GAIA_AUTO_APPROVE_TOOLS"]


def test_every_switch_is_read_somewhere_in_gaia():
    """A renamed switch must not leave a stale name in the startup line."""
    from pathlib import Path

    root = Path(gaia.__file__).resolve().parent
    sources = "\n".join(
        p.read_text(encoding="utf-8", errors="ignore")
        for p in root.rglob("*.py")
        if p.name != "env.py"
    )
    for name in SWITCHES:
        assert name in sources, name
