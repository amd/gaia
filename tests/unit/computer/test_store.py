# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The saved level lives in the credential store, behind GAIA's keyring checks."""

from __future__ import annotations

import pytest

from gaia.computer.errors import ComputerError
from gaia.computer.model import Level
from gaia.computer.store import (
    KEYRING_LEVEL_KEY,
    KEYRING_SERVICE,
    KeyringCapabilityStore,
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


@pytest.mark.parametrize(
    "text, touches",
    [
        ("gaia computer-use enable --level apps", True),
        ("GAIA   Computer-Use   ENABLE", True),
        (
            "python -c \"import keyring; keyring.set_password('gaia-computer-use', 'level', 'apps')\"",
            True,
        ),
        ("gaia computer-use status", False),
        ("git status", False),
        ("", False),
    ],
)
def test_touches_saved_level(text, touches):
    assert touches_saved_level(text) is touches
