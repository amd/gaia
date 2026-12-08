# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Accounts keep settings and secrets apart; guests stay within their limits."""

import json
import os

import pytest

from gaia import home
from gaia.accounts import registry, restrictions


@pytest.fixture
def split_config(accounts, monkeypatch):
    """GaiaConfig reading the real two-file layout, not the suite's one file."""
    import gaia.config as config_mod

    monkeypatch.delenv("GAIA_CONFIG_FILE", raising=False)
    machine_file = accounts["home"] / "config.json"
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", machine_file)
    monkeypatch.setattr(config_mod, "_CONFIG_FILE_AT_IMPORT", machine_file)
    return accounts


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_account_keys_save_to_the_account_and_machine_keys_to_the_pc(split_config):
    from gaia.config import GaiaConfig

    GaiaConfig.save_keys({"last_model": "Gemma", "llamacpp_backend": "vulkan"})
    machine = _read(split_config["home"] / "config.json")
    account = _read(home.account_home(split_config["admin"]) / "config.json")
    assert machine.get("llamacpp_backend") == "vulkan" and "last_model" not in machine
    assert account == {"last_model": "Gemma"}


def test_each_account_reads_its_own_choices_and_the_shared_ones(split_config):
    from gaia.config import GaiaConfig

    GaiaConfig.save_keys({"last_model": "Gemma", "llamacpp_backend": "vulkan"})
    with home.use_account(split_config["guest"]):
        guest = GaiaConfig.load()
        assert guest.last_model is None
        assert guest.llamacpp_backend == "vulkan"
        GaiaConfig.save_key("last_model", "Qwen")
    assert GaiaConfig.load().last_model == "Gemma"


def test_keyring_entries_are_kept_per_account(accounts):
    from gaia.connectors import keyring_access

    assert keyring_access.account_username("vault-master-key") == "vault-master-key"
    with home.use_account(accounts["guest"]):
        assert (
            keyring_access.account_username("vault-master-key")
            == f"acct-{accounts['guest']}:vault-master-key"
        )


def test_the_connector_vault_is_per_account(accounts, monkeypatch):
    from gaia.connectors import vault

    monkeypatch.delenv(vault.VAULT_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv("GAIA_HOME", raising=False)
    monkeypatch.setattr(home, "default_gaia_home", lambda: accounts["home"])
    admin_vault = vault.vault_path()
    with home.use_account(accounts["guest"]):
        guest_vault = vault.vault_path()
    assert admin_vault != guest_vault
    assert accounts["guest"] in str(guest_vault)


def _restrict(accounts, **values):
    registry.update(
        accounts["admin"],
        accounts["guest"],
        restrictions=registry.Restrictions(**values),
    )


def test_the_administrator_and_a_pc_without_accounts_are_unrestricted(machine):
    assert restrictions.allowed(restrictions.FULL_ACCESS)


def test_cloud_models_off_forces_local_only_and_refuses_turning_it_off(
    accounts, monkeypatch
):
    from gaia.llm import local_only

    monkeypatch.delenv("GAIA_POLICY_FILE", raising=False)
    _restrict(accounts, cloud_models=False)
    with home.use_account(accounts["guest"]):
        assert local_only.effective_policy() is local_only.NetworkPolicy.LOCAL_AI_ONLY
        with pytest.raises(restrictions.RestrictedError, match="administrator"):
            local_only.set_policy("cloud_allowed")
        local_only.set_policy("local_ai_only")
    assert local_only.effective_policy() is local_only.NetworkPolicy.CLOUD_ALLOWED


def test_full_access_is_refused_unless_allowed(accounts):
    from gaia.ui import permissions

    with home.use_account(accounts["guest"]):
        with pytest.raises(restrictions.RestrictedError):
            permissions.for_session("s1").set_mode(permissions.MODE_FULL_ACCESS)
        with pytest.raises(restrictions.RestrictedError):
            permissions.seed_new_session("s2", permissions.MODE_FULL_ACCESS)
    _restrict(accounts, full_access=True)
    with home.use_account(accounts["guest"]):
        permissions.for_session("s3").set_mode(permissions.MODE_FULL_ACCESS)
    permissions.reset_all()


def test_skill_installs_and_connectors_are_refused_at_the_source(accounts):
    from gaia.skills import link

    _restrict(accounts, skill_installs=False, connectors=False)
    with home.use_account(accounts["guest"]):
        with pytest.raises(restrictions.RestrictedError):
            link.add_from_link("https://example.com/skills.zip", pin="sha256:0")
        from gaia.connectors import api

        with pytest.raises(restrictions.RestrictedError):
            api.activate("mcp-tavily", "gaia")


def test_copy_preferences_falls_back_to_what_the_guest_may_use(accounts):
    from gaia.accounts import service

    admin_home = home.account_home(accounts["admin"])
    (admin_home / "config.json").write_text(
        json.dumps(
            {"full_access": True, "last_provider": "claude", "last_model": "Opus"}
        ),
        "utf-8",
    )
    (admin_home / "policy.json").write_text(
        '{"network_policy": "cloud_allowed"}', "utf-8"
    )
    service.save_ui_preferences(accounts["admin"], {"locale": "ar", "theme": "dark"})
    guest = registry.add_guest(
        accounts["admin"],
        "Kim",
        restrictions=registry.Restrictions(cloud_models=False),
    )
    fallbacks = service.prepare_new_account(guest, copy_from=accounts["admin"])
    assert set(fallbacks) == {"full_access", "network_policy", "model"}
    folder = home.account_home(guest.id)
    assert json.loads((folder / "config.json").read_text("utf-8")) == {
        "full_access": False,
        "run_mode": "local",
    }
    assert json.loads((folder / "policy.json").read_text("utf-8")) == {
        "network_policy": "local_ai_only"
    }
    assert service.ui_preferences(guest.id) == {"locale": "ar", "theme": "dark"}
    assert service.welcome_pending(guest.id)


def test_the_daemon_runs_one_agent_copy_per_account(accounts):
    from gaia.daemon.sidecars.spec import builtin_specs, spec_for

    specs = builtin_specs()
    spec = spec_for(specs, f"gaia@{accounts['guest']}")
    assert spec.agent_id == "gaia" and spec.account_id == accounts["guest"]
    assert spec_for(specs, "gaia").account_id is None


def test_the_daemon_does_not_inherit_an_account(accounts, monkeypatch):
    from gaia.daemon import client

    monkeypatch.setenv(home.ACCOUNT_ENV, accounts["guest"])
    assert home.ACCOUNT_ENV not in client._daemon_env()


def test_the_cli_takes_account_anywhere():
    from gaia.cli import take_account_flag

    assert take_account_flag(["-p", "hi", "--account", "Work"]) == (
        "Work",
        ["-p", "hi"],
    )
    assert take_account_flag(["--account=Kids", "chat"]) == ("Kids", ["chat"])
    assert take_account_flag(["chat", "--", "--account", "x"]) == (
        None,
        ["chat", "--", "--account", "x"],
    )
    with pytest.raises(SystemExit):
        take_account_flag(["--account"])


def test_gaia_account_cli(accounts, capsys):
    import argparse

    from gaia.accounts import cli

    parser = argparse.ArgumentParser()
    cli.add_subparser(parser.add_subparsers(dest="action"))
    answers = iter(["1234"])
    rc = cli.handle(
        parser.parse_args(["account", "add", "Kim", "--no-internet"]),
        ask=lambda _prompt: next(answers),
    )
    assert rc == 0
    kim = registry.require().find("Kim")
    assert kim.restrictions.internet is False
    rc = cli.handle(parser.parse_args(["account", "use", "Kim"]), ask=lambda _p: "")
    assert rc == 0 and registry.require().last_account_id == kim.id
    rc = cli.handle(
        parser.parse_args(["account", "remove", "Kim", "--confirm", "Kim"]),
        ask=lambda _prompt: "0000",
    )
    assert rc == 1
    assert "not right" in capsys.readouterr().err
    os.environ.pop(home.ACCOUNT_ENV, None)
