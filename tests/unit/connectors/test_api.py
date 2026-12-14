# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
T-9a (AC8, AC9): public API surface tests for ``gaia.connectors.api``.

Coverage:
- ``get_access_token`` agent_id resolution: explicit kwarg → contextvar →
  None.
- ``agent_id=None`` skips the per-agent grant check (CLI debug path).
- ``agent_id`` set with no grant → ``AuthRequiredError(AGENT_NOT_GRANTED)``.
- Granted scopes that don't cover the OAuth grant → ``AuthRequiredError(
  CONNECTION_MISSING_SCOPES)``.
- ``start_authorization`` and ``complete_authorization`` exposed at
  package level.
- ``list_connections``, ``get_connection``, ``revoke_connection``,
  ``grant_agent``, ``revoke_agent_grant``, ``list_agent_grants`` all
  importable and callable.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from gaia.connectors import (
    AuthRequiredError,
    get_access_token,
    get_connection,
    grant_agent,
    list_agent_grants,
    list_connections,
    revoke_agent_grant,
    revoke_connection,
)
from gaia.connectors.context import _agent_context
from gaia.connectors.providers import _registry
from gaia.connectors.store import save_connection


@pytest.fixture
def google_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_GOOGLE_CLIENT_ID", "test.apps.example")
    monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
    _registry.clear()
    from gaia.connectors.providers import get as get_provider

    return get_provider("google")


@pytest.fixture
def seeded(google_provider):
    save_connection(
        provider="google",
        account_email="alice@example.com",
        refresh_token="seed-rt",
        scopes=["https://www.googleapis.com/auth/gmail.readonly"],
        client_id_hash=google_provider.client_id_hash,
    )
    return google_provider


def _ok_token():
    return httpx.Response(
        200,
        json={"access_token": "ACCESS-1", "expires_in": 3600, "scope": "x"},
    )


class TestGetAccessTokenAgentResolution:
    @respx.mock
    async def test_explicit_agent_id_kwarg_used_directly(self, seeded):
        respx.post("https://oauth2.googleapis.com/token").mock(return_value=_ok_token())
        grant_agent(
            "google", "builtin:chat", ["https://www.googleapis.com/auth/gmail.readonly"]
        )
        token = await get_access_token(
            provider="google",
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            agent_id="builtin:chat",
        )
        assert token == "ACCESS-1"

    @respx.mock
    async def test_agent_id_resolved_from_contextvar(self, seeded):
        respx.post("https://oauth2.googleapis.com/token").mock(return_value=_ok_token())
        grant_agent(
            "google", "builtin:chat", ["https://www.googleapis.com/auth/gmail.readonly"]
        )
        with _agent_context("builtin:chat"):
            token = await get_access_token(
                provider="google",
                scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            )
        assert token == "ACCESS-1"

    @respx.mock
    async def test_agent_id_none_skips_grant_check(self, seeded):
        # AC8 explicit opt-out: agent_id=None bypasses the per-agent
        # grant check (CLI/debugging path). NOT a silent fallback —
        # it's documented and tested.
        respx.post("https://oauth2.googleapis.com/token").mock(return_value=_ok_token())
        token = await get_access_token(
            provider="google",
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            agent_id=None,
        )
        assert token == "ACCESS-1"


class TestGrantEnforcement:
    @respx.mock
    async def test_no_grant_raises_agent_not_granted(self, seeded):
        respx.post("https://oauth2.googleapis.com/token").mock(return_value=_ok_token())
        with pytest.raises(AuthRequiredError) as exc:
            await get_access_token(
                provider="google",
                scopes=["https://www.googleapis.com/auth/gmail.readonly"],
                agent_id="builtin:chat",
            )
        assert exc.value.reason is AuthRequiredError.Reason.AGENT_NOT_GRANTED
        assert exc.value.agent_id == "builtin:chat"
        assert exc.value.provider == "google"

    @respx.mock
    async def test_partial_grant_raises_agent_not_granted(self, seeded):
        # Agent granted only readonly; tool requests send too.
        respx.post("https://oauth2.googleapis.com/token").mock(return_value=_ok_token())
        grant_agent(
            "google", "builtin:chat", ["https://www.googleapis.com/auth/gmail.readonly"]
        )
        with pytest.raises(AuthRequiredError) as exc:
            await get_access_token(
                provider="google",
                scopes=["https://www.googleapis.com/auth/gmail.send"],
                agent_id="builtin:chat",
            )
        assert exc.value.reason is AuthRequiredError.Reason.AGENT_NOT_GRANTED


class TestScopeCoverage:
    @respx.mock
    async def test_oauth_grant_missing_scope_raises_missing(self, google_provider):
        # Agent was granted gmail.send while the connection carried it, then
        # the connection was reconnected with only gmail.readonly.
        save_connection(
            provider="google",
            account_email="a@example.com",
            refresh_token="rt",
            scopes=[
                "https://www.googleapis.com/auth/gmail.readonly",
                "https://www.googleapis.com/auth/gmail.send",
            ],
            client_id_hash=google_provider.client_id_hash,
        )
        grant_agent(
            "google", "builtin:chat", ["https://www.googleapis.com/auth/gmail.send"]
        )
        save_connection(
            provider="google",
            account_email="a@example.com",
            refresh_token="rt",
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            client_id_hash=google_provider.client_id_hash,
        )

        respx.post("https://oauth2.googleapis.com/token").mock(return_value=_ok_token())
        with pytest.raises(AuthRequiredError) as exc:
            await get_access_token(
                provider="google",
                scopes=["https://www.googleapis.com/auth/gmail.send"],
                agent_id="builtin:chat",
            )
        assert exc.value.reason is AuthRequiredError.Reason.CONNECTION_MISSING_SCOPES
        assert "https://www.googleapis.com/auth/gmail.send" in exc.value.missing_scopes
        # #2730 D0/AC-9a: the remedy command must be the connection's real
        # current scopes UNIONED with what's missing — never just the
        # missing subset (--scopes replaces rather than adds) and never a
        # <scope> placeholder.
        assert set(exc.value.full_scopes) == {
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.send",
        }
        assert "<scope" not in str(exc.value)


class TestPublicSurface:
    def test_grant_round_trip_via_public_api(self, google_provider):
        # Full scope URLs: grant_agent enforces google's catalog ceiling
        # (#915), so the short "https://www.googleapis.com/auth/gmail.readonly" shorthand is not grantable.
        scope = "https://www.googleapis.com/auth/gmail.readonly"
        save_connection(
            provider="google",
            account_email="a@example.com",
            refresh_token="rt",
            scopes=[scope],
            client_id_hash=google_provider.client_id_hash,
        )
        grant_agent("google", "builtin:chat", [scope])
        listing = list_agent_grants("google")
        assert listing["builtin:chat"] == [scope]

    def test_revoke_agent_grant_via_public_api(self, google_provider):
        scope = "https://www.googleapis.com/auth/gmail.send"
        save_connection(
            provider="google",
            account_email="a@example.com",
            refresh_token="rt",
            scopes=[scope],
            client_id_hash=google_provider.client_id_hash,
        )
        grant_agent("google", "builtin:chat", [scope])
        revoke_agent_grant("google", "builtin:chat")
        assert list_agent_grants("google") == {}

    def test_list_connections_via_public_api(self, seeded):
        rows = list_connections()
        providers = {row["provider"] for row in rows}
        assert "google" in providers
        # The returned shape includes metadata but never the refresh token.
        google_row = next(row for row in rows if row["provider"] == "google")
        assert "refresh_token" not in google_row
        assert google_row["account_email"] == "alice@example.com"

    @respx.mock
    def test_revoke_connection_via_public_api(self, seeded):
        revoke_route = respx.post("https://oauth2.googleapis.com/revoke").mock(
            return_value=httpx.Response(200)
        )
        result = revoke_connection("google")
        assert list_connections() == []
        # #2591: the public API must actually call Google's revoke endpoint,
        # not just clear the local keyring entry.
        assert revoke_route.called
        assert result == {
            "revoke_supported": True,
            "revoked_remotely": True,
            "revoke_attempted": True,
            "nothing_stored": False,
            "revoke_error": None,
            "account_id": "default",
            "account_email": "alice@example.com",
            "remaining_accounts": 0,
        }

    def test_revoke_connection_with_nothing_stored_reports_it(self, google_provider):
        result = revoke_connection("google")
        assert list_connections() == []
        assert result["revoke_supported"] is True
        assert result["revoked_remotely"] is False
        assert result["nothing_stored"] is True
        assert result["revoke_error"] is None

    @respx.mock
    def test_revoke_connection_reports_remote_failure_honestly(self, seeded):
        # #2591: a failed provider-side revoke must never be reported as a
        # full success — the connection is still cleared locally, but the
        # caller must be told the remote grant may still be live.
        respx.post("https://oauth2.googleapis.com/revoke").mock(
            return_value=httpx.Response(500, text="server error")
        )
        result = revoke_connection("google")
        assert list_connections() == []
        assert result["revoke_supported"] is True
        assert result["revoked_remotely"] is False
        assert result["revoke_error"]

    @respx.mock
    def test_revoke_connection_skips_remote_revoke_for_forwarded(self, google_provider):
        # #2591 review's critical finding: a connection forwarded by a host
        # app (import_forwarded_connection) shares that app's OAuth grant.
        # revoke_connection must clear GAIA's local copy but MUST NOT call
        # Google's revoke endpoint — doing so would sign the host app
        # itself out of the user's account, recoverable only by the user
        # re-consenting through that other app.
        revoke_route = respx.post("https://oauth2.googleapis.com/revoke").mock(
            return_value=httpx.Response(200)
        )
        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="host-app-rt",
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            client_id_hash=google_provider.client_id_hash,
            forwarded=True,
        )
        result = revoke_connection("google")
        # Local state is still cleared — disconnect intent is honored.
        assert list_connections() == []
        # But the provider was never called.
        assert not revoke_route.called
        assert result["revoke_supported"] is False
        assert result["revoked_remotely"] is False
        assert "forwarded" in result["revoke_error"]

    def test_microsoft_connection_visible_to_generic_api(self, monkeypatch, tmp_path):
        # Root-cause fix (#1603): a stored Microsoft connection with no google
        # must be seen by the GENERIC api surface — list_connections() includes
        # it and get_connection("microsoft") returns metadata (not None). The
        # old store.list_connections() hardcoded ("google",), so every generic
        # consumer was Microsoft-blind.
        monkeypatch.setenv("GAIA_MICROSOFT_CLIENT_ID", "test-ms-client")
        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
        _registry.clear()
        from gaia.connectors.providers import get as get_provider

        ms = get_provider("microsoft")
        save_connection(
            provider="microsoft",
            account_email="user@outlook.com",
            refresh_token="ms-rt",
            scopes=["https://graph.microsoft.com/Mail.ReadWrite"],
            client_id_hash=ms.client_id_hash,
        )

        rows = list_connections()
        providers = {row["provider"] for row in rows}
        assert "microsoft" in providers

        conn = get_connection("microsoft")
        assert conn is not None, "get_connection('microsoft') must not be None"
        assert conn["account_email"] == "user@outlook.com"
        assert "refresh_token" not in conn

    def test_both_providers_visible_to_generic_api(self, monkeypatch, tmp_path, seeded):
        # google seeded by the fixture; add microsoft and assert both surface.
        monkeypatch.setenv("GAIA_MICROSOFT_CLIENT_ID", "test-ms-client")
        from gaia.connectors.providers import get as get_provider

        ms = get_provider("microsoft")
        save_connection(
            provider="microsoft",
            account_email="user@outlook.com",
            refresh_token="ms-rt",
            scopes=["https://graph.microsoft.com/Mail.ReadWrite"],
            client_id_hash=ms.client_id_hash,
        )
        providers = {row["provider"] for row in list_connections()}
        assert {"google", "microsoft"} <= providers


class TestTenantMismatchThreading:
    """A18: the tenant tripwire must actually fire on every production
    call site that resolves a live credential, not only inside
    store.load_connection's own unit tests."""

    def _seed_microsoft_with_recorded_tenant(self, monkeypatch, tmp_path, tenant):
        monkeypatch.setenv("GAIA_MICROSOFT_CLIENT_ID", "test-ms-client")
        monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
        _registry.clear()
        from gaia.connectors.providers import get as get_provider

        ms = get_provider("microsoft")
        save_connection(
            provider="microsoft",
            account_email="user@outlook.com",
            refresh_token="ms-rt",
            scopes=["https://graph.microsoft.com/Mail.ReadWrite"],
            client_id_hash=ms.client_id_hash,
            tenant=tenant,
        )
        return ms

    async def test_get_access_token_raises_tenant_mismatch(self, monkeypatch, tmp_path):
        self._seed_microsoft_with_recorded_tenant(
            monkeypatch, tmp_path, "organizations"
        )
        with _agent_context("installed:email"):
            grant_agent(
                "microsoft",
                "installed:email",
                ["https://graph.microsoft.com/Mail.ReadWrite"],
            )
            with pytest.raises(AuthRequiredError) as exc:
                await get_access_token(
                    provider="microsoft",
                    scopes=["https://graph.microsoft.com/Mail.ReadWrite"],
                )
        assert exc.value.reason is AuthRequiredError.Reason.TENANT_MISMATCH

    def test_authorize_access_itself_raises_eagerly(self, monkeypatch, tmp_path):
        # Isolates api._authorize_access specifically — the eager
        # pre-network-round-trip check — from get_or_refresh's OWN (already
        # correct) tenant check, so this call site's threading is proven
        # independently rather than riding on get_or_refresh's coattails.
        from gaia.connectors.api import _authorize_access

        self._seed_microsoft_with_recorded_tenant(
            monkeypatch, tmp_path, "organizations"
        )
        with pytest.raises(AuthRequiredError) as exc:
            _authorize_access(
                provider="microsoft",
                scopes=["https://graph.microsoft.com/Mail.ReadWrite"],
                agent_id=None,
                slot="default",
            )
        assert exc.value.reason is AuthRequiredError.Reason.TENANT_MISMATCH

    def test_list_connections_clears_mismatched_row(self, monkeypatch, tmp_path):
        self._seed_microsoft_with_recorded_tenant(
            monkeypatch, tmp_path, "organizations"
        )
        rows = list_connections()
        # The tripwire fires inside list_connections' load_connection call —
        # the mismatched row is cleared, mirroring existing hash-tripwire
        # behaviour (a AuthRequiredError there is caught and the row
        # skipped), never a crash of the whole listing.
        assert not any(r["provider"] == "microsoft" for r in rows)

    def test_tripwire_check_clears_mismatched_connection(self, monkeypatch, tmp_path):
        from gaia.connectors.api import tripwire_check
        from gaia.connectors.store import peek_connection

        self._seed_microsoft_with_recorded_tenant(
            monkeypatch, tmp_path, "organizations"
        )
        tripwire_check()
        assert peek_connection("microsoft") is None
