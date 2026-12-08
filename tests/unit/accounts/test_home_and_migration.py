# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Where each account's data lives, and the one-time move into the first account."""

import json
import os
import sqlite3

import pytest

from gaia import home
from gaia.accounts import migrate, registry
from gaia.accounts.keys import ACCOUNT_CONFIG_KEYS
from gaia.accounts.process import pin_process_account


def _legacy_install(root):
    (root / "chat").mkdir()
    (root / "chat" / "gaia_chat.db").write_text("chats", encoding="utf-8")
    (root / "skills").mkdir()
    (root / "lemonade").mkdir()
    (root / "bin").mkdir()
    (root / "logs").mkdir()
    (root / "gaia.log").write_text("log", encoding="utf-8")
    (root / "agent-ui-token").write_text("tok", encoding="utf-8")
    (root / "policy.json").write_text('{"network_policy": "local_ai_only"}', "utf-8")
    (root / "config.json").write_text(
        json.dumps(
            {"llamacpp_backend": "vulkan", "last_model": "Gemma", "full_access": True}
        ),
        encoding="utf-8",
    )
    db = sqlite3.connect(root / "memory.db")
    db.execute(
        "CREATE TABLE knowledge (category TEXT, content TEXT, updated_at TEXT, "
        "superseded_by TEXT, sensitive INTEGER)"
    )
    db.execute(
        "INSERT INTO knowledge VALUES ('profile', 'My name is Dana.', '2026', NULL, 0)"
    )
    db.commit()
    db.close()


def test_without_accounts_gaia_home_is_the_machine_home(machine):
    assert home.current_account_id() is None
    assert home.gaia_home() == machine


def test_migration_moves_the_persons_data_and_keeps_the_pcs(machine):
    _legacy_install(machine)
    admin_id = migrate.ensure_accounts()
    account = home.account_home(admin_id)
    for name in ("chat", "skills", "memory.db", "policy.json"):
        assert (account / name).exists(), name
        assert not (machine / name).exists(), name
    for name in (
        "lemonade",
        "bin",
        "logs",
        "gaia.log",
        "agent-ui-token",
        "config.json",
    ):
        assert (machine / name).exists(), name
    doc = registry.require()
    assert doc.admin().name == "Dana"
    assert doc.admin().legacy_keyring


def test_migration_keeps_the_appimages_frozen_core(machine):
    """An AppImage copies its frozen `gaia` to <GAIA_HOME>/app-core and spawns
    it from there; migrating it into an account would delete the file the app
    is about to run (the AppImage smoke jobs' backend died with ENOENT)."""
    (machine / "chat").mkdir()
    core = machine / "app-core" / "0.28.0"
    core.mkdir(parents=True)
    (core / "gaia").write_text("frozen", encoding="utf-8")
    migrate.ensure_accounts()
    assert (machine / "app-core" / "0.28.0" / "gaia").exists()
    for account_dir in (machine / "accounts").iterdir():
        assert not (account_dir / "app-core").exists()


def test_migration_splits_config_json(machine):
    _legacy_install(machine)
    admin_id = migrate.ensure_accounts()
    machine_cfg = json.loads((machine / "config.json").read_text("utf-8"))
    account_cfg = json.loads(
        (home.account_home(admin_id) / "config.json").read_text("utf-8")
    )
    assert machine_cfg == {"llamacpp_backend": "vulkan"}
    assert account_cfg == {"last_model": "Gemma", "full_access": True}


def test_a_fresh_pc_gets_an_account_called_me(machine):
    admin_id = migrate.ensure_accounts()
    assert registry.require().get(admin_id).name == migrate.DEFAULT_FIRST_NAME


def test_migration_runs_once(machine):
    first = migrate.ensure_accounts()
    (machine / "new-data").mkdir()
    assert migrate.ensure_accounts() == first
    assert (machine / "new-data").exists()


def test_an_interrupted_migration_carries_on_with_the_same_account(
    machine, monkeypatch
):
    _legacy_install(machine)
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise PermissionError("in use")
        return real_replace(src, dst)

    monkeypatch.setattr(migrate.os, "replace", flaky)
    with pytest.raises(migrate.MigrationError, match="carries on"):
        migrate.ensure_accounts()
    assert not home.accounts_file().exists()
    monkeypatch.setattr(migrate.os, "replace", real_replace)
    admin_id = migrate.ensure_accounts()
    assert [p.name for p in (machine / "accounts").iterdir() if p.is_dir()] == [
        admin_id
    ]
    assert (home.account_home(admin_id) / "memory.db").exists()


def test_a_clash_stops_the_migration_without_losing_either(machine):
    _legacy_install(machine)
    state = {"account_id": "abcdef1234", "name": "Dana"}
    (machine / "accounts").mkdir()
    (machine / "accounts" / ".migration.json").write_text(json.dumps(state), "utf-8")
    clash = machine / "accounts" / "abcdef1234" / "skills"
    clash.mkdir(parents=True)
    with pytest.raises(migrate.MigrationError, match="Both"):
        migrate.ensure_accounts()
    assert (machine / "skills").exists() and clash.exists()


def test_gaia_home_follows_the_account_in_use(accounts):
    assert home.gaia_home() == home.account_home(accounts["admin"])
    registry.mark_used(accounts["guest"])
    assert home.gaia_home() == home.account_home(accounts["guest"])
    with home.use_account(accounts["admin"]):
        assert home.gaia_home() == home.account_home(accounts["admin"])
    with home.use_account(None):
        assert home.gaia_home() == accounts["home"]


def test_a_pinned_process_keeps_its_account(accounts, monkeypatch):
    pin_process_account("Sam")
    assert os.environ[home.ACCOUNT_ENV] == accounts["guest"]
    registry.mark_used(accounts["admin"])
    assert home.gaia_home() == home.account_home(accounts["guest"])


def test_pin_refuses_an_unknown_account(accounts):
    with pytest.raises(registry.AccountNotFound):
        pin_process_account("Nobody")


def test_scoped_agent_ids_round_trip(accounts):
    scoped = home.scoped_agent_id("gaia", accounts["guest"])
    assert scoped == f"gaia@{accounts['guest']}"
    assert home.split_agent_id(scoped) == ("gaia", accounts["guest"])
    assert home.split_agent_id("gaia") == ("gaia", None)
    with pytest.raises(ValueError):
        home.split_agent_id("gaia@../x")


def test_machine_entries_stay_listed_with_the_docs():
    """Every machine entry appears in the docs' table, so the two agree."""
    from pathlib import Path

    doc = (
        Path(__file__).resolve().parents[3] / "docs" / "guides" / "accounts.mdx"
    ).read_text(encoding="utf-8")
    missing = [e for e in sorted(migrate.MACHINE_ENTRIES) if f"`{e}`" not in doc]
    assert not missing, f"Add these to the table in docs/guides/accounts.mdx: {missing}"


def test_config_keys_are_the_same_in_every_harness():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    for mirror in (
        root / "tui" / "internal" / "accounts" / "accounts.go",
        root / "cpp" / "src" / "accounts.cpp",
    ):
        text = mirror.read_text(encoding="utf-8")
        missing = [k for k in sorted(ACCOUNT_CONFIG_KEYS) if f'"{k}"' not in text]
        assert not missing, f"{mirror} lacks {missing}"


def test_migration_refuses_a_folder_that_is_not_gaias(machine):
    (machine / "Documents").mkdir()
    (machine / "chat").mkdir()
    with pytest.raises(migrate.MigrationError, match="doesn't look like GAIA's"):
        migrate.ensure_accounts()
    assert (machine / "chat").exists() and not home.accounts_file().exists()


def test_migration_refuses_the_users_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.setattr(migrate.Path, "home", classmethod(lambda cls: tmp_path))
    with pytest.raises(migrate.MigrationError, match="holds your home folder"):
        migrate.ensure_accounts()
