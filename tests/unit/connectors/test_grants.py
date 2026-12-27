# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
T-6a (AC7, A7): per-agent grants ledger at ``~/.gaia/connectors/grants.json``.

Coverage:
- ``grant_agent`` writes the file at the right path with mode 0600 and
  parent dir 0700 (POSIX); xfail on Windows where POSIX modes don't apply.
- Atomic write via ``tempfile.mkstemp`` + ``os.replace`` — no
  ``FileExistsError`` on Windows, no half-written file on crash.
- Round-trip through ``revoke_agent_grant`` and ``list_agent_grants``.
- ``check_agent_grant`` returns True only when granted scopes cover required.
- A corrupted ``grants.json`` raises ``ConnectorsError`` with an actionable
  message naming the file path and the ``rm`` recovery command.
- Concurrent grant calls don't corrupt the file (per-process lock).
"""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

from gaia.connectors.errors import AuthRequiredError, ConnectorsError
from gaia.connectors.grants import _grants_path as resolved_grants_path
from gaia.connectors.grants import (
    check_agent_grant,
    grant_agent,
    list_agent_grants,
    load_grants,
    revoke_agent_grant,
)
from gaia.connectors.store import delete_connection, save_connection

# Real catalog scopes. ``grant_agent`` enforces the connector's own ceiling
# (#915), so a synthetic S1 is no longer a grantable scope anywhere — these
# ledger tests need three distinct scopes google actually advertises.
S1 = "https://www.googleapis.com/auth/gmail.readonly"
S2 = "https://www.googleapis.com/auth/gmail.send"
S3 = "https://www.googleapis.com/auth/gmail.modify"


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.registry import REGISTRY

    save_connection(
        provider="google",
        account_email="alice@example.com",
        refresh_token="seed-refresh",
        scopes=list(REGISTRY.get("google").available_scopes),
        client_id_hash="seed-hash",
    )
    return tmp_path


def _grants_path(home):
    return home / ".gaia" / "connectors" / "grants.json"


class TestPathAndMode:
    def test_grant_creates_file_at_correct_path(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        path = _grants_path(fake_home)
        assert path.exists()

    def test_gaia_home_holds_the_grants_and_real_home_is_untouched(
        self, fake_home, tmp_path, monkeypatch
    ):
        gaia_home = tmp_path / "eval-home"
        monkeypatch.setenv("GAIA_HOME", str(gaia_home))
        grant_agent("google", "builtin:chat", [S1])
        assert resolved_grants_path() == gaia_home / "connectors" / "grants.json"
        assert (gaia_home / "connectors" / "grants.json").exists()
        assert check_agent_grant("google", "builtin:chat", [S1]) is True
        assert not _grants_path(fake_home).exists()

    def test_without_gaia_home_the_grants_stay_under_home(self, fake_home, monkeypatch):
        monkeypatch.delenv("GAIA_HOME", raising=False)
        monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
        assert resolved_grants_path() == _grants_path(fake_home)

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes only")
    def test_file_mode_0600(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        path = _grants_path(fake_home)
        mode = os.stat(path).st_mode & 0o777
        assert mode == 0o600

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes only")
    def test_parent_dir_mode_0700(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        path = _grants_path(fake_home)
        mode = os.stat(path.parent).st_mode & 0o777
        assert mode == 0o700


class TestRoundTrip:
    def test_grant_then_list(self, fake_home):
        grant_agent("google", "builtin:chat", [S1, S2])
        listing = list_agent_grants("google")
        assert listing == {"builtin:chat": [S1, S2]}

    def test_two_agents_independent(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        grant_agent("google", "custom:abc:inbox", [S2])
        listing = list_agent_grants("google")
        assert listing == {
            "builtin:chat": [S1],
            "custom:abc:inbox": [S2],
        }

    def test_revoke_removes_only_target(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        grant_agent("google", "custom:abc:inbox", [S2])
        revoke_agent_grant("google", "builtin:chat")
        listing = list_agent_grants("google")
        assert listing == {"custom:abc:inbox": [S2]}

    def test_revoke_unknown_is_idempotent(self, fake_home):
        revoke_agent_grant("google", "nonexistent")  # must not raise

    def test_grant_overwrites_prior_scopes(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        grant_agent("google", "builtin:chat", [S2, S3])
        listing = list_agent_grants("google")
        assert listing == {"builtin:chat": [S2, S3]}

    def test_load_grants_empty_when_no_file(self, fake_home):
        assert load_grants() == {}


class TestCheckGrant:
    def test_no_grant_returns_false(self, fake_home):
        assert check_agent_grant("google", "builtin:chat", [S1]) is False

    def test_exact_scope_match_returns_true(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        assert check_agent_grant("google", "builtin:chat", [S1]) is True

    def test_superset_grant_covers_subset_required(self, fake_home):
        grant_agent("google", "builtin:chat", [S1, S2])
        assert check_agent_grant("google", "builtin:chat", [S1]) is True

    def test_missing_one_scope_returns_false(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        assert check_agent_grant("google", "builtin:chat", [S1, S2]) is False


class TestAtomicity:
    def test_atomic_replace_does_not_leave_tempfile(self, fake_home):
        # tempfile.mkstemp + os.replace must not leave any .grants_*.tmp
        # files in the connections dir after a successful write.
        grant_agent("google", "builtin:chat", [S1])
        connections_dir = _grants_path(fake_home).parent
        leftovers = [p.name for p in connections_dir.iterdir() if p.suffix == ".tmp"]
        assert leftovers == [], f"unexpected tempfile leftovers: {leftovers}"

    def test_concurrent_grants_do_not_corrupt(self, fake_home):
        # Run many grants concurrently from one event loop. The per-process
        # asyncio.Lock prevents interleaved writes from clobbering each other.
        # Scopes cycle through google's real catalog entry — grant_agent
        # enforces the connector's ceiling (#915), and what this test needs is
        # 20 distinct AGENTS, not 20 distinct scopes.
        import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
        from gaia.connectors.registry import REGISTRY

        catalog_scopes = list(REGISTRY.get("google").available_scopes)
        expected = {
            f"agent_{i}": [catalog_scopes[i % len(catalog_scopes)]] for i in range(20)
        }

        async def driver():
            await asyncio.gather(
                *[
                    asyncio.to_thread(grant_agent, "google", agent_id, scopes)
                    for agent_id, scopes in expected.items()
                ]
            )

        asyncio.run(driver())
        assert list_agent_grants("google") == expected


class TestCorruptedFileRecovery:
    def test_corrupted_grants_raises_actionable_error(self, fake_home):
        # A7: a malformed JSON file must raise ConnectorsError naming the
        # exact path and the recovery command, not silently brick the
        # subsystem with KeyError on every call.
        path = _grants_path(fake_home)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ this is not valid json")
        path.chmod(0o600)

        with pytest.raises(ConnectorsError) as exc:
            load_grants()

        msg = str(exc.value)
        assert str(path) in msg
        assert "rm" in msg.lower() or "delete" in msg.lower()


class TestNamespacedAgentIds:
    """Plan amendment A9: grants are keyed by namespaced agent id, not
    bare AGENT_ID. A custom agent claiming a built-in's AGENT_ID does not
    inherit the built-in's grants because the keys differ
    (``builtin:chat`` vs ``custom:abc:chat``)."""

    def test_builtin_and_custom_with_same_aid_are_separate(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        grant_agent("google", "custom:abc:chat", [S2])
        listing = list_agent_grants("google")
        assert listing == {
            "builtin:chat": [S1],
            "custom:abc:chat": [S2],
        }

    def test_revoke_one_does_not_affect_other(self, fake_home):
        grant_agent("google", "builtin:chat", [S1])
        grant_agent("google", "custom:abc:chat", [S2])
        revoke_agent_grant("google", "custom:abc:chat")
        listing = list_agent_grants("google")
        assert "builtin:chat" in listing
        assert "custom:abc:chat" not in listing


class TestConnectionScopeLimit:
    """Issue #10588: an OAuth connector grant cannot exceed what the stored
    connection actually carries, and cannot be written when not connected."""

    def test_grant_with_no_connection_raises_and_does_not_write(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)

        with pytest.raises(AuthRequiredError) as exc:
            grant_agent("google", "installed:gaia", [S1])

        assert exc.value.reason is AuthRequiredError.Reason.NOT_CONNECTED
        assert exc.value.provider == "google"
        assert exc.value.agent_id == "installed:gaia"
        assert not _grants_path(tmp_path).exists()
        assert list_agent_grants("google") == {}

    def test_grant_with_reauth_required_only_raises_and_does_not_write(
        self, tmp_path, monkeypatch
    ):
        from gaia.connectors import accounts

        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
        monkeypatch.setattr(
            "gaia.connectors.accounts.index_path",
            lambda: tmp_path / ".gaia" / "connectors" / "accounts.json",
        )
        accounts.record_account(
            "google",
            accounts.LEGACY_SLOT,
            account_id="sub-1",
            email="alice@example.com",
            state="reauth_required",
        )

        with pytest.raises(AuthRequiredError) as exc:
            grant_agent("google", "installed:gaia", [S1])

        assert exc.value.reason is AuthRequiredError.Reason.REAUTH_REQUIRED
        assert not _grants_path(tmp_path).exists()

    def test_grant_exceeding_readonly_connection_raises_and_does_not_write(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
        compose = "https://www.googleapis.com/auth/gmail.compose"
        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="rt",
            scopes=[S1],
            client_id_hash="h",
        )

        with pytest.raises(AuthRequiredError) as exc:
            grant_agent("google", "installed:gaia", [S1, compose])

        assert exc.value.reason is AuthRequiredError.Reason.CONNECTION_MISSING_SCOPES
        assert exc.value.missing_scopes == [compose]
        assert set(exc.value.full_scopes) == {S1, compose}
        assert "gaia connectors connect google --scopes" in str(exc.value)
        assert not _grants_path(tmp_path).exists()
        assert list_agent_grants("google") == {}

    def test_grant_subset_of_connected_scopes_succeeds(self, tmp_path, monkeypatch):
        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
        compose = "https://www.googleapis.com/auth/gmail.compose"
        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="rt",
            scopes=[S1, compose],
            client_id_hash="h",
        )

        grant_agent("google", "installed:gaia", [S1])
        assert list_agent_grants("google") == {"installed:gaia": [S1]}

    def test_multi_account_union_covers_grant_and_rejects_uncovered(
        self, tmp_path, monkeypatch
    ):
        from gaia.connectors import accounts

        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
        monkeypatch.setattr(
            "gaia.connectors.accounts.index_path",
            lambda: tmp_path / ".gaia" / "connectors" / "accounts.json",
        )
        compose = "https://www.googleapis.com/auth/gmail.compose"
        accounts.save_signed_in_account(
            "google",
            account_id="alice-sub",
            email="alice@example.com",
            refresh_token="rt-a",
            scopes=[S1],
            client_id_hash="h",
        )
        accounts.save_signed_in_account(
            "google",
            account_id="bob-sub",
            email="bob@example.com",
            refresh_token="rt-b",
            scopes=[S1, compose],
            client_id_hash="h",
            add_account=True,
        )

        # Covered by Bob's connected scopes.
        grant_agent("google", "installed:gaia", [S1, compose])
        assert list_agent_grants("google") == {"installed:gaia": [S1, compose]}

        # Neither account carries S2 (gmail.send).
        with pytest.raises(AuthRequiredError) as exc:
            grant_agent("google", "installed:gaia", [S1, S2])
        assert exc.value.reason is AuthRequiredError.Reason.CONNECTION_MISSING_SCOPES
        assert exc.value.missing_scopes == [S2]
        # Prior grant is untouched.
        assert list_agent_grants("google") == {"installed:gaia": [S1, compose]}

    def test_narrowing_grant_allowed_while_reauth_required(self, tmp_path, monkeypatch):
        from gaia.connectors import accounts

        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
        monkeypatch.setattr(
            "gaia.connectors.accounts.index_path",
            lambda: tmp_path / ".gaia" / "connectors" / "accounts.json",
        )
        compose = "https://www.googleapis.com/auth/gmail.compose"
        save_connection(
            provider="google",
            refresh_token="rt",
            account_email="user@example.com",
            scopes=[S1, compose],
            client_id_hash="h",
        )
        grant_agent("google", "installed:gaia", [S1, compose])

        # Account drops into reauth_required; removing a scope still succeeds.
        accounts.record_account(
            "google",
            accounts.LEGACY_SLOT,
            account_id="sub-1",
            email="user@example.com",
            state="reauth_required",
        )
        grant_agent("google", "installed:gaia", [S1])
        assert list_agent_grants("google") == {"installed:gaia": [S1]}

        # Widening back while still in reauth_required must fail loudly.
        with pytest.raises(AuthRequiredError) as exc:
            grant_agent("google", "installed:gaia", [S1, compose])
        assert exc.value.reason is AuthRequiredError.Reason.REAUTH_REQUIRED

    def test_non_oauth_mcp_connector_does_not_require_oauth_connection(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
        delete_connection("google")

        grant_agent("mcp-tavily", "installed:gaia", ["use"])
        assert list_agent_grants("mcp-tavily") == {"installed:gaia": ["use"]}
