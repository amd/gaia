# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Who may do what with accounts, and what accounts.json keeps (#10108)."""

import json
import stat
import sys

import pytest

from gaia import home
from gaia.accounts import locks, registry


def test_first_account_is_the_administrator(machine):
    admin = registry.create_first("Alex", machine)
    doc = registry.load(machine)
    assert doc.admin().id == admin.id
    assert admin.legacy_keyring and admin.keyring_prefix == ""
    assert doc.last_account_id == admin.id
    assert home.account_home(admin.id).is_dir()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_accounts_file_is_owner_only(machine):
    registry.create_first("Alex", machine)
    mode = stat.S_IMODE(home.accounts_file(machine).stat().st_mode)
    assert mode & 0o077 == 0


def test_lock_is_stored_as_a_salted_hash_never_the_pin(accounts):
    text = home.accounts_file().read_text(encoding="utf-8")
    assert "1234" not in text
    lock = json.loads(text)["accounts"][0]["lock"]
    assert lock["kind"] == "pin" and len(lock["salt"]) == 32


def test_a_guest_needs_the_administrator_locked_first(machine):
    admin = registry.create_first("Alex", machine)
    with pytest.raises(registry.AccountConflict, match="administrator account first"):
        registry.add_guest(admin.id, "Sam")


def test_guests_default_to_everything_but_full_access(accounts):
    guest = registry.require().get(accounts["guest"])
    assert guest.role == registry.ROLE_GUEST
    r = guest.restrictions
    assert (
        r.full_access,
        r.internet,
        r.cloud_models,
        r.connectors,
        r.skill_installs,
    ) == (
        False,
        True,
        True,
        True,
        True,
    )


def test_only_the_administrator_adds_or_restricts(accounts):
    with pytest.raises(registry.NotAllowed):
        registry.add_guest(accounts["guest"], "Kim")
    with pytest.raises(registry.NotAllowed):
        registry.update(
            accounts["guest"],
            accounts["guest"],
            restrictions=registry.Restrictions(full_access=True),
        )
    updated = registry.update(
        accounts["admin"],
        accounts["guest"],
        restrictions=registry.Restrictions(internet=False),
    )
    assert updated.restrictions.internet is False


def test_a_guest_renames_itself_but_not_others(accounts):
    renamed = registry.update(accounts["guest"], accounts["guest"], name="Samira")
    assert renamed.name == "Samira"
    with pytest.raises(registry.NotAllowed):
        registry.update(accounts["guest"], accounts["admin"], name="Boss")


def test_names_are_unique_ignoring_case(accounts):
    with pytest.raises(registry.AccountConflict):
        registry.add_guest(accounts["admin"], "sam")


def test_the_administrator_has_no_restrictions_to_change(accounts):
    with pytest.raises(registry.InvalidAccountChange):
        registry.update(
            accounts["admin"],
            accounts["admin"],
            restrictions=registry.Restrictions(),
        )


def test_remove_needs_the_exact_name_and_deletes_the_folder(accounts):
    folder = home.account_home(accounts["guest"])
    (folder / "memory.db").write_text("x", encoding="utf-8")
    with pytest.raises(registry.InvalidAccountChange, match="exactly"):
        registry.remove(accounts["admin"], accounts["guest"], "sam")
    registry.remove(accounts["admin"], accounts["guest"], "Sam")
    assert not folder.exists()
    assert [a.id for a in registry.require().ordered()] == [accounts["admin"]]


def test_the_administrator_cannot_be_removed(accounts):
    with pytest.raises(registry.InvalidAccountChange):
        registry.remove(accounts["admin"], accounts["admin"], "Me")


def test_a_guest_removes_itself_through_the_administrator(accounts):
    from gaia.accounts import service

    admin = registry.request_removal(accounts["guest"], "Sam")
    assert admin.id == accounts["admin"]
    doc = registry.require()
    assert [a.id for a in doc.ordered()] == [accounts["admin"]]
    assert doc.last_account_id == accounts["admin"]
    assert service.finish_pending_removals(accounts["admin"]) == [accounts["guest"]]
    assert not home.account_home(accounts["guest"]).exists()


def test_reset_guest_pin_tells_the_guest(accounts):
    registry.set_lock(accounts["guest"], accounts["guest"], "pin", "9999")
    reset = registry.reset_guest_lock(accounts["admin"], accounts["guest"])
    assert reset.lock is None and reset.pin_reset_notice
    registry.clear_pin_notice(accounts["guest"])
    assert not registry.require().get(accounts["guest"]).pin_reset_notice


def test_only_the_account_sets_its_own_lock_and_needs_the_old_one(accounts):
    with pytest.raises(registry.NotAllowed):
        registry.set_lock(accounts["admin"], accounts["guest"], "pin", "5555")
    with pytest.raises(registry.NotAllowed, match="current"):
        registry.set_lock(accounts["admin"], accounts["admin"], "pin", "5555")
    registry.set_lock(
        accounts["admin"], accounts["admin"], "pin", "5555", current_secret="1234"
    )
    assert registry.verify(accounts["admin"], "5555").is_admin


def test_the_administrator_keeps_its_lock_while_guests_exist(accounts):
    with pytest.raises(registry.InvalidAccountChange):
        registry.remove_lock(accounts["admin"], "1234")


def test_wrong_pins_slow_down(accounts, monkeypatch):
    throttle = locks.Throttle(clock=lambda: 100.0)
    monkeypatch.setattr(locks, "THROTTLE", throttle)
    for _ in range(locks.FREE_TRIES - 1):
        with pytest.raises(registry.NotAllowed):
            registry.verify(accounts["admin"], "0000")
    with pytest.raises(locks.TooManyTries):
        registry.verify(accounts["admin"], "0000")
    with pytest.raises(locks.TooManyTries):
        registry.verify(accounts["admin"], "1234")


def test_reset_admin_clears_the_lock(accounts):
    assert registry.reset_admin().lock is None


def test_find_by_name_or_id(accounts):
    doc = registry.require()
    assert doc.find("sam").id == accounts["guest"]
    assert doc.find(accounts["admin"]).is_admin
    with pytest.raises(registry.AccountNotFound, match="This PC has"):
        doc.find("nobody")


def test_a_newer_file_is_refused(machine):
    home.accounts_file().write_text(
        json.dumps({"version": 99, "accounts": []}), encoding="utf-8"
    )
    with pytest.raises(registry.AccountsError, match="newer GAIA"):
        registry.load()


@pytest.mark.parametrize("secret", ["12", "12a4", "1234567890123"])
def test_pin_rules(secret):
    with pytest.raises(locks.LockSecretError):
        locks.hash_secret("pin", secret)


def test_passphrase_matches_only_itself():
    lock = locks.hash_secret("passphrase", "correct horse")
    assert locks.matches(lock, "correct horse")
    assert not locks.matches(lock, "correct horsE")
