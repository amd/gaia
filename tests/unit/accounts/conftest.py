# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A throwaway GAIA machine home for every accounts test."""

import pytest

from gaia import home


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """A fresh machine home with no accounts, and no account pinned."""
    root = tmp_path / "gaia-home"
    root.mkdir()
    monkeypatch.setenv("GAIA_HOME", str(root))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    monkeypatch.delenv(home.ACCOUNT_ENV, raising=False)
    home.forget_accounts_cache()
    yield root
    home.forget_accounts_cache()


@pytest.fixture
def accounts(machine):
    """A machine with an administrator (PIN 1234) and one guest, Sam (no lock)."""
    from gaia.accounts import migrate, registry

    admin_id = migrate.ensure_accounts()
    registry.set_lock(admin_id, admin_id, "pin", "1234")
    guest = registry.add_guest(admin_id, "Sam")
    return {"admin": admin_id, "guest": guest.id, "home": machine}
