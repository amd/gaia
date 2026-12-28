# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The saved level lives in the credential store, behind GAIA's keyring checks."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gaia.computer.errors import ComputerError
from gaia.computer.model import Level
from gaia.computer.store import (
    KEYRING_LEVEL_KEY,
    KEYRING_SERVICE,
    SIM_LEVEL_ENV,
    KeyringCapabilityStore,
    SimCapabilityStore,
    saved_store,
    touches_saved_level,
)
from gaia.connectors import keyring_access
from gaia.connectors.errors import ConnectorsError


@pytest.fixture
def entries(monkeypatch):
    saved = {}
    monkeypatch.setattr(
        keyring_access, "read", lambda service, user: saved.get((service, user))
    )

    def write(service, user, value):
        saved[(service, user)] = value

    monkeypatch.setattr(keyring_access, "write", write)
    return saved


def test_nothing_saved_is_off(entries):
    assert KeyringCapabilityStore().load() is Level.OFF


@pytest.mark.parametrize("level", list(Level))
def test_a_saved_level_reads_back(entries, level):
    store = KeyringCapabilityStore()
    store.save(level)
    assert entries == {(KEYRING_SERVICE, KEYRING_LEVEL_KEY): level.value}
    assert store.load() is level


def test_a_garbled_entry_is_off(entries):
    entries[(KEYRING_SERVICE, KEYRING_LEVEL_KEY)] = "everything"
    assert KeyringCapabilityStore().load() is Level.OFF


@pytest.mark.parametrize(
    "error",
    [keyring_access.errors.KeyringError("locked"), ConnectorsError("weak backend")],
)
def test_an_unreadable_store_is_off(monkeypatch, error):
    def broken(*_):
        raise error

    monkeypatch.setattr(keyring_access, "read", broken)
    assert KeyringCapabilityStore().load() is Level.OFF
    with pytest.raises(ComputerError, match="Could not read"):
        KeyringCapabilityStore().read_saved()


@pytest.mark.parametrize(
    "error",
    [keyring_access.errors.KeyringError("locked"), ConnectorsError("weak backend")],
)
def test_a_failed_save_is_loud(monkeypatch, error):
    def broken(*_):
        raise error

    monkeypatch.setattr(keyring_access, "write", broken)
    with pytest.raises(ComputerError, match="Could not save"):
        KeyringCapabilityStore().save(Level.SYSTEM)


_GUARD_CASES = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "fixtures"
        / "computer_use_level_guard_cases.json"
    ).read_text(encoding="utf-8")
)


def test_the_guard_table_is_adversarial_enough():
    assert len(_GUARD_CASES["refused"]) >= 30
    assert _GUARD_CASES["allowed"] and _GUARD_CASES["not_caught"]


@pytest.mark.parametrize("text", _GUARD_CASES["refused"])
def test_a_line_that_reaches_the_saved_level_is_refused(text):
    assert touches_saved_level(text) is True


@pytest.mark.parametrize("text", _GUARD_CASES["allowed"])
def test_an_ordinary_line_is_let_through(text):
    assert touches_saved_level(text) is False


@pytest.mark.parametrize("text", _GUARD_CASES["not_caught"])
def test_the_guard_is_a_tripwire_and_these_are_where_it_ends(text):
    """Recorded, not wished away: arbitrary code run as the user is out of reach."""
    assert touches_saved_level(text) is False


def test_the_guard_takes_anything_for_a_line():
    assert touches_saved_level(None) is False
    assert touches_saved_level(123) is False


def test_the_real_pc_ignores_the_simulated_level(monkeypatch, entries):
    monkeypatch.delenv("GAIA_COMPUTER_BACKEND", raising=False)
    monkeypatch.setenv(SIM_LEVEL_ENV, "apps")
    store = saved_store()
    assert isinstance(store, KeyringCapabilityStore)
    assert store.load() is Level.OFF
    assert SimCapabilityStore().load() is Level.OFF


@pytest.mark.parametrize("backend", ["windows", "real", "simulated", " "])
def test_only_the_exact_sim_backend_reads_the_simulated_level(monkeypatch, backend):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", backend)
    monkeypatch.setenv(SIM_LEVEL_ENV, "apps")
    assert isinstance(saved_store(), KeyringCapabilityStore)
    assert SimCapabilityStore().load() is Level.OFF


def test_the_store_and_the_providers_follow_one_check(monkeypatch):
    import gaia.computer.providers as providers
    from gaia.computer.providers.sim import SimPC

    monkeypatch.setenv(SIM_LEVEL_ENV, "apps")
    for sim in (True, False):
        monkeypatch.setattr(providers, "simulated", lambda sim=sim: sim)
        monkeypatch.setattr("gaia.computer.store.simulated", providers.simulated)
        monkeypatch.setattr(providers.sys, "platform", "linux")
        got = providers.platform_providers()
        assert any(isinstance(p, SimPC) for p in got) is sim
        assert isinstance(saved_store(), SimCapabilityStore) is sim


@pytest.mark.parametrize(
    "raw, level",
    [
        (None, Level.OFF),
        ("", Level.OFF),
        ("off", Level.OFF),
        ("system", Level.SYSTEM),
        (" APPS ", Level.APPS),
    ],
)
def test_the_simulated_level_comes_from_the_environment(monkeypatch, raw, level):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    if raw is None:
        monkeypatch.delenv(SIM_LEVEL_ENV, raising=False)
    else:
        monkeypatch.setenv(SIM_LEVEL_ENV, raw)
    assert saved_store().load() is level


def test_a_wrong_simulated_level_is_an_error(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    monkeypatch.setenv(SIM_LEVEL_ENV, "admin")
    with pytest.raises(ComputerError, match="off, system or apps"):
        saved_store().load()


def test_the_simulated_level_cannot_be_saved(monkeypatch):
    monkeypatch.setenv("GAIA_COMPUTER_BACKEND", "sim")
    with pytest.raises(ComputerError, match=SIM_LEVEL_ENV):
        saved_store().save(Level.APPS)
