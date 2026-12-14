# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
T-7a (AC3, A8): OAuth flow + loopback callback server.

Coverage:
- ``start_authorization`` returns ``{flow_id, authorization_url}`` and binds
  a loopback ``aiohttp.web`` server on an ephemeral port.
- A successful redirect to ``/callback?code=...&state=...`` exchanges the
  code via the token endpoint and resolves the future.
- A8: explicit ``None`` guard before ``hmac.compare_digest`` — a request
  without ``state`` returns 400, not 500 from a TypeError.
- A8: success HTML page is a static string literal — XSS payloads in the
  query string never appear in the response body.
- A8: ``webbrowser.open`` is dispatched to ``run_in_executor`` so it does
  not block the event loop.
- ``?error=access_denied`` resolves the flow with ``ConsentDeniedError``.
- 120s timeout fires ``FlowTimeoutError`` and tears down the runner.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx

pytestmark = pytest.mark.allow_network

from gaia.connectors.errors import (
    ConsentDeniedError,
    FlowTimeoutError,
)
from gaia.connectors.flow import (
    _SUCCESS_HTML,
    _decode_email_from_id_token,
    cancel_flow,
    complete_authorization,
    start_authorization,
    start_device_flow,
)
from gaia.connectors.providers import _registry


@pytest.fixture(autouse=True)
def _no_browser(no_browser):
    """Every flow test runs with the browser launch stubbed (see conftest)."""


def _mock_token_endpoint(scope="openid"):
    """Mock the Google token endpoint and pass-through 127.0.0.1.

    Without the pass_through() call respx would intercept the loopback
    callback round-trip and raise AllMockedAssertionError on first
    request. The token endpoint stays mocked because it's external HTTPS.
    """
    respx.post("https://oauth2.googleapis.com/token").mock(
        return_value=httpx.Response(
            200,
            json={
                "access_token": "fresh-access",
                "refresh_token": "fresh-refresh",
                "expires_in": 3600,
                "scope": scope,
                "id_token": (
                    # JWT payload {"email": "alice@example.com", "sub": "alice-sub"}; signature
                    # is a placeholder — flow.py decodes only the email
                    # claim, not the signature.
                    "header."
                    "eyJlbWFpbCI6ICJhbGljZUBleGFtcGxlLmNvbSIsICJzdWIiOiAiYWxpY2Utc3ViIn0"
                    ".sig"
                ),
            },
        )
    )
    respx.route(host="127.0.0.1").pass_through()


class TestSuccessPath:
    @respx.mock
    async def test_callback_completes_flow(self, google_provider):
        _mock_token_endpoint()
        info = await start_authorization("google", scopes=["openid"])
        assert "authorization_url" in info
        assert "flow_id" in info
        assert info["authorization_url"].startswith(google_provider.auth_url)

        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]

        async with httpx.AsyncClient() as c:
            resp = await c.get(f"{redirect_uri}?code=test-code&state={state}")
        assert resp.status_code == 200
        assert _SUCCESS_HTML in resp.text

        result = await asyncio.wait_for(
            complete_authorization(info["flow_id"]), timeout=2.0
        )
        assert result["account_email"] == "alice@example.com"
        assert result["scopes"] == ["openid"]


class TestScopeCatalogBoundary:
    async def test_start_authorization_rejects_scope_outside_catalog(
        self, google_provider
    ):
        from gaia.connectors.errors import ScopeNotAllowedError

        bogus_scope = "https://www.googleapis.com/auth/not-in-catalog"
        with pytest.raises(ScopeNotAllowedError) as exc_info:
            await start_authorization("google", scopes=[bogus_scope])

        assert exc_info.value.agent_id is None
        assert exc_info.value.connector_id == "google"
        assert exc_info.value.scopes == [bogus_scope]

    async def test_start_device_flow_rejects_scope_outside_catalog(self, monkeypatch):
        monkeypatch.setenv("GAIA_MICROSOFT_CLIENT_ID", "test-ms-client")
        _registry.clear()

        bogus_scope = "https://graph.microsoft.com/not-in-catalog"
        from gaia.connectors.errors import ScopeNotAllowedError

        with pytest.raises(ScopeNotAllowedError) as exc_info:
            await start_device_flow("microsoft", scopes=[bogus_scope])

        assert exc_info.value.scopes == [bogus_scope]


class TestGrantedScopesTruthfulness:
    """D6/AC-10 (#2730): the connection record must carry the scopes the
    token endpoint actually returned, not the ones GAIA asked for. Google's
    granular-consent screen lets a user untick Calendar while approving
    Gmail — before this fix the connection blob claimed the full request
    regardless, so a coverage check would pass against a fabricated record
    and the user hit an opaque provider 403 instead of GAIA's actionable
    error."""

    @respx.mock
    async def test_narrower_returned_scope_is_what_gets_persisted(
        self, google_provider
    ):
        requested = [
            "openid",
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/calendar.events",
            "https://www.googleapis.com/auth/calendar.readonly",
        ]
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "fresh-access",
                    "refresh_token": "fresh-refresh",
                    "expires_in": 3600,
                    # The user declined calendar at the consent screen.
                    "scope": "openid https://www.googleapis.com/auth/gmail.modify "
                    "https://www.googleapis.com/auth/gmail.send",
                    "id_token": (
                        "header."
                        "eyJlbWFpbCI6ICJhbGljZUBleGFtcGxlLmNvbSIsICJzdWIiOiAiYWxpY2Utc3ViIn0"
                        ".sig"
                    ),
                },
            )
        )
        respx.route(host="127.0.0.1").pass_through()

        from gaia.connectors.store import peek_connection

        info = await start_authorization("google", scopes=requested)
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]
        async with httpx.AsyncClient(trust_env=False) as c:
            await c.get(f"{redirect_uri}?code=ok&state={state}")
        result = await asyncio.wait_for(
            complete_authorization(info["flow_id"]), timeout=2.0
        )

        expected_granted = {
            "openid",
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/gmail.send",
        }
        assert set(result["scopes"]) == expected_granted
        blob = peek_connection("google")
        assert set(blob["scopes"]) == expected_granted
        assert "https://www.googleapis.com/auth/calendar.events" not in blob["scopes"]

    @respx.mock
    async def test_omitted_scope_field_keeps_the_requested_list(self, google_provider):
        """RFC 6749 §5.1: an absent ``scope`` means "as requested," not
        "nothing was granted" — the requested list must be kept, not
        dropped to empty."""
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "fresh-access",
                    "refresh_token": "fresh-refresh",
                    "expires_in": 3600,
                    # No "scope" key at all.
                    "id_token": (
                        "header."
                        "eyJlbWFpbCI6ICJhbGljZUBleGFtcGxlLmNvbSIsICJzdWIiOiAiYWxpY2Utc3ViIn0"
                        ".sig"
                    ),
                },
            )
        )
        respx.route(host="127.0.0.1").pass_through()

        from gaia.connectors.store import peek_connection

        info = await start_authorization("google", scopes=["openid", "email"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]
        async with httpx.AsyncClient() as c:
            await c.get(f"{redirect_uri}?code=ok&state={state}")
        result = await asyncio.wait_for(
            complete_authorization(info["flow_id"]), timeout=2.0
        )

        assert set(result["scopes"]) == {"openid", "email"}
        blob = peek_connection("google")
        assert set(blob["scopes"]) == {"openid", "email"}

    @respx.mock
    async def test_wider_returned_scope_is_what_gets_persisted(self, google_provider):
        """#3851: ``include_granted_scopes=true`` makes Google return scopes
        granted under earlier connections too. The token carries them, so the
        connection record must carry them — dropping them keeps ``check_scopes``
        asking for a reconnect the user already completed."""
        requested = ["openid", "https://www.googleapis.com/auth/gmail.modify"]
        extra = "https://www.googleapis.com/auth/calendar.readonly"
        respx.post("https://oauth2.googleapis.com/token").mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "fresh-access",
                    "refresh_token": "fresh-refresh",
                    "expires_in": 3600,
                    # Calendar was granted by an earlier connect and folded in.
                    "scope": " ".join(requested + [extra]),
                    "id_token": (
                        "header."
                        "eyJlbWFpbCI6ICJhbGljZUBleGFtcGxlLmNvbSIsICJzdWIiOiAiYWxpY2Utc3ViIn0"
                        ".sig"
                    ),
                },
            )
        )
        respx.route(host="127.0.0.1").pass_through()

        from gaia.connectors.store import peek_connection

        info = await start_authorization("google", scopes=requested)
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]
        async with httpx.AsyncClient(trust_env=False) as c:
            await c.get(f"{redirect_uri}?code=ok&state={state}")
        result = await asyncio.wait_for(
            complete_authorization(info["flow_id"]), timeout=2.0
        )

        expected = set(requested) | {extra}
        assert set(result["scopes"]) == expected
        blob = peek_connection("google")
        assert set(blob["scopes"]) == expected


class TestTenantRecordedOnConnect:
    """D8 (#2628): the loopback exchange must record the minting authority
    on the connection blob — the very first place a tenant value exists to
    record, and the only place a legacy (no-tenant) blob would otherwise
    come from forever."""

    @pytest.fixture
    def microsoft_provider(self, monkeypatch):
        monkeypatch.setenv("GAIA_MICROSOFT_CLIENT_ID", "test-ms-client")
        _registry.clear()
        from gaia.connectors.providers import get as get_provider

        return get_provider("microsoft")

    @respx.mock
    async def test_successful_exchange_records_the_tenant(self, microsoft_provider):
        respx.post(microsoft_provider.token_url).mock(
            return_value=httpx.Response(
                200,
                json={
                    "access_token": "fresh-access",
                    "refresh_token": "fresh-refresh",
                    "expires_in": 3600,
                    "scope": "openid",
                    "id_token": (
                        "header."
                        "eyJlbWFpbCI6ICJhbGljZUBleGFtcGxlLmNvbSIsICJzdWIiOiAiYWxpY2Utc3ViIn0"
                        ".sig"
                    ),
                },
            )
        )
        respx.get(url__startswith="https://graph.microsoft.com/v1.0/me").mock(
            return_value=httpx.Response(
                200, json={"id": "alice-oid", "mail": "alice@example.com"}
            )
        )
        respx.route(host="127.0.0.1").pass_through()

        info = await start_authorization("microsoft", scopes=["openid"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]

        async with httpx.AsyncClient() as c:
            await c.get(f"{redirect_uri}?code=test-code&state={state}")
        await asyncio.wait_for(complete_authorization(info["flow_id"]), timeout=2.0)

        from gaia.connectors.store import peek_connection

        blob = peek_connection("microsoft")
        assert blob["tenant"] == "consumers"


class TestStateValidation:
    @respx.mock
    async def test_missing_state_returns_400(self, google_provider):
        _mock_token_endpoint()
        info = await start_authorization("google", scopes=["openid"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]

        try:
            async with httpx.AsyncClient() as c:
                resp = await c.get(f"{redirect_uri}?code=test-code")
            assert resp.status_code == 400
        finally:
            await cancel_flow(info["flow_id"])

    @respx.mock
    async def test_mismatched_state_returns_400(self, google_provider):
        _mock_token_endpoint()
        info = await start_authorization("google", scopes=["openid"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]

        try:
            async with httpx.AsyncClient() as c:
                resp = await c.get(f"{redirect_uri}?code=test-code&state=WRONG-STATE")
            assert resp.status_code == 400
        finally:
            await cancel_flow(info["flow_id"])


class TestXssDefense:
    """A8: success HTML must be a static literal — no echoed input."""

    @respx.mock
    async def test_xss_payload_in_state_not_reflected(self, google_provider):
        _mock_token_endpoint()
        info = await start_authorization("google", scopes=["openid"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]

        try:
            xss = "<script>alert(1)</script>"
            async with httpx.AsyncClient() as c:
                resp = await c.get(f"{redirect_uri}?code=test-code&state={xss}")
            assert resp.status_code == 400
            assert "<script>" not in resp.text.lower()
            assert "alert(1)" not in resp.text
        finally:
            await cancel_flow(info["flow_id"])


class TestConsentDenied:
    @respx.mock
    async def test_access_denied_resolves_with_consent_denied(self, google_provider):
        _mock_token_endpoint()
        info = await start_authorization("google", scopes=["openid"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]

        async with httpx.AsyncClient() as c:
            resp = await c.get(f"{redirect_uri}?error=access_denied&state={state}")
        # Browser sees the rejection page — telling the user "Connected"
        # after they explicitly clicked "Deny" would be misleading.
        assert resp.status_code == 400

        with pytest.raises(ConsentDeniedError):
            await asyncio.wait_for(complete_authorization(info["flow_id"]), timeout=2.0)

    @respx.mock
    async def test_a_cancel_nobody_waits_on_reaches_the_app(
        self, google_provider, monkeypatch, caplog
    ):
        """The apps start a flow and never await it: the cancel must reach them
        as an event, and the next Connect must not log an unread exception."""
        import gc
        import logging

        emitted = []

        async def _emit(name, payload):
            emitted.append((name, payload))

        monkeypatch.setattr("gaia.connectors.flow.emit", _emit)
        _mock_token_endpoint()
        info = await start_authorization("google", scopes=["openid"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        async with httpx.AsyncClient() as c:
            resp = await c.get(
                f"{params['redirect_uri'][0]}?error=access_denied"
                f"&state={params['state'][0]}"
            )
        assert resp.status_code == 400
        assert emitted == [
            (
                "connector.oauth.error",
                {
                    "connector_id": "google",
                    "reason": "cancelled",
                    "error": "Sign-in was cancelled.",
                },
            )
        ]

        with caplog.at_level(logging.ERROR, logger="asyncio"):
            await start_authorization("google", scopes=["openid"])
            gc.collect()
            await asyncio.sleep(0)
        assert "never retrieved" not in caplog.text


class TestTimeout:
    async def test_flow_timeout(self, google_provider, monkeypatch):
        # Squash the timeout to 0.5s so the test runs fast.
        monkeypatch.setattr("gaia.connectors.flow._FLOW_TIMEOUT_SECONDS", 0.5)

        info = await start_authorization("google", scopes=["openid"])
        with pytest.raises(FlowTimeoutError):
            await complete_authorization(info["flow_id"])

    async def test_a_sign_in_nobody_waits_on_times_out_and_closes_its_port(
        self, google_provider, monkeypatch
    ):
        """The apps never await the flow: a closed sign-in tab must still end
        it, close the callback port and tell the app."""
        from gaia.connectors.flow import _pending

        monkeypatch.setattr("gaia.connectors.flow._FLOW_TIMEOUT_SECONDS", 0.2)
        emitted = []

        async def _emit(name, payload):
            emitted.append((name, payload))

        monkeypatch.setattr("gaia.connectors.flow.emit", _emit)
        info = await start_authorization("google", scopes=["openid"])
        redirect_uri = parse_qs(urlparse(info["authorization_url"]).query)[
            "redirect_uri"
        ][0]

        await asyncio.sleep(0.5)

        assert info["flow_id"] not in _pending
        assert emitted == [
            (
                "connector.oauth.error",
                {
                    "connector_id": "google",
                    "reason": "timeout",
                    "error": "Sign-in did not finish in time.",
                },
            )
        ]
        async with httpx.AsyncClient() as c:
            with pytest.raises(httpx.ConnectError):
                await c.get(f"{redirect_uri}?code=late&state=x")

    async def test_a_finished_sign_in_is_not_reported_as_timed_out(
        self, google_provider, monkeypatch
    ):
        monkeypatch.setattr("gaia.connectors.flow._FLOW_TIMEOUT_SECONDS", 0.2)
        emitted = []

        async def _emit(name, payload):
            emitted.append((name, payload))

        monkeypatch.setattr("gaia.connectors.flow.emit", _emit)
        info = await start_authorization("google", scopes=["openid"])
        await cancel_flow(info["flow_id"])

        await asyncio.sleep(0.4)

        assert emitted == []


class TestKeyringIsSourceOfTruth:
    """After a successful flow, the keyring blob — and *only* the
    keyring blob — must reflect the new connection. There is no
    separate state.json cache to keep in sync; the catalog UI reads
    ``configured`` / ``account_id`` / ``scopes`` live via
    ``store.peek_connection``."""

    @respx.mock
    async def test_successful_flow_makes_peek_return_blob(self, google_provider):
        from gaia.connectors.store import peek_connection

        _mock_token_endpoint()

        info = await start_authorization("google", scopes=["openid"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]

        async with httpx.AsyncClient() as c:
            await c.get(f"{redirect_uri}?code=ok&state={state}")
        await asyncio.wait_for(complete_authorization(info["flow_id"]), timeout=2.0)

        blob = peek_connection("google")
        assert blob is not None
        assert blob["account_email"] == "alice@example.com"
        assert blob["scopes"] == ["openid"]


class TestStaleFlowEviction:
    """`start_authorization` self-heals when a previous flow was
    abandoned (e.g. user picked the wrong Google account, never got
    redirected back to the loopback). User re-clicking Connect = the
    previous flow is dead; evict and proceed."""

    async def test_re_starting_evicts_stale_pending_flow(self, google_provider):
        first = await start_authorization("google", scopes=["openid"])
        # Don't complete the first flow — simulate the wrong-account case.
        second = await start_authorization("google", scopes=["openid"])

        from gaia.connectors.flow import _pending

        assert second["flow_id"] != first["flow_id"]
        assert first["flow_id"] not in _pending
        assert second["flow_id"] in _pending
        assert len(_pending) == 1

        await cancel_flow(second["flow_id"])


class TestBrowserOpenNonBlocking:
    """A8: webbrowser.open must NOT block the event loop. We assert that
    start_authorization returns even when the browser-open callable
    sleeps — this would freeze the loop without run_in_executor.
    """

    async def test_blocking_webbrowser_open_does_not_block_loop(
        self, google_provider, monkeypatch
    ):
        import time as time_mod

        def slow_open(url):
            time_mod.sleep(0.5)
            return True

        monkeypatch.setattr("webbrowser.open", slow_open)

        async def peer():
            return time_mod.monotonic()

        t0 = time_mod.monotonic()
        results = await asyncio.gather(
            start_authorization("google", scopes=["openid"]),
            peer(),
            asyncio.sleep(0),
        )
        # peer should run essentially immediately because the browser
        # open is dispatched to run_in_executor — the event loop keeps
        # spinning.
        assert results[1] - t0 < 0.4, (
            f"event loop was blocked during webbrowser.open "
            f"(peer ran at +{results[1] - t0:.3f}s)"
        )

        await cancel_flow(results[0]["flow_id"])


class TestGrantOnConnect:
    """#2117 — grants requested at ``start_authorization`` time are committed
    to the ledger the moment the token exchange succeeds, so connecting a
    mailbox grants it to the email agent in the same flow (no CLI step)."""

    _EMAIL_SCOPES = [
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/gmail.send",
    ]

    async def test_commit_grants_intersects_token_scopes(self, monkeypatch, caplog):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock

        from gaia.connectors.flow import _commit_grants

        grant_agent = Mock()
        emit = AsyncMock()
        monkeypatch.setattr("gaia.connectors.grants.grant_agent", grant_agent)
        monkeypatch.setattr("gaia.connectors.flow.emit", emit)

        flow = SimpleNamespace(
            provider_id="google",
            grant_agents={"installed:email": self._EMAIL_SCOPES},
        )
        granted_scope = self._EMAIL_SCOPES[0]

        with caplog.at_level(logging.WARNING, logger="gaia.connectors.flow"):
            await _commit_grants(flow, [granted_scope])

        grant_agent.assert_called_once_with(
            "google", "installed:email", [granted_scope]
        )
        assert emit.await_args.args[1]["scopes"] == [granted_scope]
        assert "narrowed grant" in caplog.text

    def test_explicit_empty_scope_field_means_no_scopes(self):
        from gaia.connectors.flow import _resolve_granted_scopes

        assert _resolve_granted_scopes({"scope": ""}, ["openid"]) == []

    @respx.mock
    async def test_grant_committed_on_success(self, google_provider):
        from gaia.connectors.grants import list_agent_grants

        granted_scope = self._EMAIL_SCOPES[0]
        _mock_token_endpoint(scope=granted_scope)
        info = await start_authorization(
            "google",
            scopes=self._EMAIL_SCOPES,
            grant_agents={"installed:email": self._EMAIL_SCOPES},
        )
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]

        async with httpx.AsyncClient(trust_env=False) as c:
            resp = await c.get(f"{redirect_uri}?code=ok&state={state}")
        assert resp.status_code == 200
        await asyncio.wait_for(complete_authorization(info["flow_id"]), timeout=2.0)

        grants = list_agent_grants("google")
        assert grants.get("installed:email") == [granted_scope]

    @respx.mock
    async def test_no_grant_agents_leaves_ledger_empty(self, google_provider):
        from gaia.connectors.grants import list_agent_grants

        _mock_token_endpoint()
        info = await start_authorization("google", scopes=["openid"])
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]

        async with httpx.AsyncClient() as c:
            await c.get(f"{redirect_uri}?code=ok&state={state}")
        await asyncio.wait_for(complete_authorization(info["flow_id"]), timeout=2.0)

        assert list_agent_grants("google") == {}

    @respx.mock
    async def test_grant_failure_fails_flow_loudly(self, google_provider, monkeypatch):
        """A grant that cannot be written must fail the whole flow — connecting
        without granting is the exact silent half-success this flow prevents."""
        from gaia.connectors.errors import ConnectorsError

        _mock_token_endpoint()

        def _boom(*_args, **_kwargs):
            raise OSError("disk full")

        monkeypatch.setattr("gaia.connectors.grants.grant_agent", _boom)

        info = await start_authorization(
            "google",
            scopes=self._EMAIL_SCOPES,
            grant_agents={"installed:email": self._EMAIL_SCOPES},
        )
        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        state = params["state"][0]

        async with httpx.AsyncClient() as c:
            resp = await c.get(f"{redirect_uri}?code=ok&state={state}")
        # The callback surfaces the failure page, not the success page.
        assert resp.status_code == 502

        with pytest.raises(ConnectorsError, match="failed to grant"):
            await asyncio.wait_for(complete_authorization(info["flow_id"]), timeout=2.0)


class TestDecodeEmailFromIdToken:
    """Unit tests for _decode_email_from_id_token — the multi-provider claim
    fallback added in the provider-aware forward-connection fix."""

    # Pre-built tokens (header.base64url(payload).sig).
    _GOOGLE_TOKEN = "header.eyJlbWFpbCI6ICJhbGljZUBnbWFpbC5jb20ifQ.sig"
    _MS_PREFERRED_USERNAME = (
        "header.eyJwcmVmZXJyZWRfdXNlcm5hbWUiOiAiYm9iQG91dGxvb2suY29tIn0.sig"
    )
    _BOTH_CLAIMS = (
        "header"
        ".eyJlbWFpbCI6ICJhbGljZUBnbWFpbC5jb20iLCAicHJlZmVycmVkX3VzZXJuYW1lIjogImJvYkBvdXRsb29rLmNvbSJ9"
        ".sig"
    )
    _UPN_ONLY = "header.eyJ1cG4iOiAiY2Fyb2xAY29ycC5jb20ifQ.sig"
    _NO_EMAIL = "header.eyJzdWIiOiAieHl6In0.sig"
    _BAD_TOKEN = "not.a.jwt.at.all"

    def test_google_email_claim(self):
        assert _decode_email_from_id_token(self._GOOGLE_TOKEN) == "alice@gmail.com"

    def test_microsoft_preferred_username_fallback(self):
        assert (
            _decode_email_from_id_token(self._MS_PREFERRED_USERNAME)
            == "bob@outlook.com"
        )

    def test_email_takes_priority_over_preferred_username(self):
        # When both claims present, ``email`` wins.
        assert _decode_email_from_id_token(self._BOTH_CLAIMS) == "alice@gmail.com"

    def test_upn_fallback(self):
        assert _decode_email_from_id_token(self._UPN_ONLY) == "carol@corp.com"

    def test_no_email_claim_returns_none(self):
        assert _decode_email_from_id_token(self._NO_EMAIL) is None

    def test_malformed_token_returns_none(self):
        assert _decode_email_from_id_token(self._BAD_TOKEN) is None

    def test_empty_string_returns_none(self):
        assert _decode_email_from_id_token("") is None


class TestBrowserLaunchReporting:
    """A launch that never happened must not look like one that did.

    ``webbrowser.open`` returns False when no browser is registered — the normal
    case on headless Ubuntu, WSL and SSH — rather than raising. Only the raising
    case was handled, so the caller went on telling the user to check a browser
    that was never opened, and nothing recorded that the copy-paste URL had
    become the only way through.
    """

    @respx.mock
    async def test_a_browser_that_never_opened_is_reported(
        self, google_provider, monkeypatch, caplog
    ):
        monkeypatch.setattr("webbrowser.open", lambda *_, **__: False)
        _mock_token_endpoint()

        with caplog.at_level(logging.WARNING, logger="gaia.connectors.flow"):
            info = await start_authorization("google", scopes=["openid"])
            # The launch is fire-and-forget and runs in an executor thread, so
            # yield long enough for it to finish rather than a bare sleep(0).
            for _ in range(50):
                if any("no browser" in r.message for r in caplog.records):
                    break
                await asyncio.sleep(0.01)

        assert "authorization_url" in info, "the fallback URL must still be returned"
        assert any(
            "no browser could be launched" in r.message for r in caplog.records
        ), f"a failed launch went unreported: {[r.message for r in caplog.records]}"

    @respx.mock
    async def test_a_successful_launch_stays_quiet(
        self, google_provider, monkeypatch, caplog
    ):
        monkeypatch.setattr("webbrowser.open", lambda *_, **__: True)
        _mock_token_endpoint()

        with caplog.at_level(logging.WARNING, logger="gaia.connectors.flow"):
            await start_authorization("google", scopes=["openid"])
            await asyncio.sleep(0.1)

        assert not any(
            "no browser could be launched" in r.message for r in caplog.records
        ), "a browser that opened fine was reported as failed"


class TestCallbackPort:
    @respx.mock
    async def test_explicit_callback_port_bound_and_returned(self, google_provider):
        _mock_token_endpoint()
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free_port = s.getsockname()[1]

        info = await start_authorization(
            "google", scopes=["openid"], callback_port=free_port
        )
        assert info["callback_port"] == free_port

        params = parse_qs(urlparse(info["authorization_url"]).query)
        redirect_uri = params["redirect_uri"][0]
        assert redirect_uri == f"http://127.0.0.1:{free_port}/callback"

        state = params["state"][0]
        async with httpx.AsyncClient() as c:
            resp = await c.get(f"{redirect_uri}?code=test-code&state={state}")
        assert resp.status_code == 200

        result = await asyncio.wait_for(
            complete_authorization(info["flow_id"]), timeout=2.0
        )
        assert result["account_email"] == "alice@example.com"

    @respx.mock
    async def test_explicit_callback_port_already_in_use_fails_cleanly(
        self, google_provider
    ):
        from gaia.connectors.errors import ConnectorsError

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            busy_port = s.getsockname()[1]

            with pytest.raises(ConnectorsError) as exc_info:
                await start_authorization(
                    "google", scopes=["openid"], callback_port=busy_port
                )

            assert f"Could not bind OAuth callback to port {busy_port}" in str(
                exc_info.value
            )
            assert "port is already in use" in str(exc_info.value)
            assert "--callback-port" in str(exc_info.value)

    @pytest.mark.parametrize("invalid_port", [0, -1, 65536, 100000, True, False])
    async def test_invalid_callback_port_rejected(self, google_provider, invalid_port):
        from gaia.connectors.errors import ConnectorsError

        with pytest.raises(ConnectorsError) as exc_info:
            await start_authorization(
                "google", scopes=["openid"], callback_port=invalid_port
            )

        assert "Invalid callback port" in str(exc_info.value)

    @respx.mock
    async def test_explicit_callback_port_permission_denied_reports_elevated_rights(
        self, google_provider, monkeypatch
    ):
        from aiohttp.web import TCPSite

        from gaia.connectors.errors import ConnectorsError

        async def _fake_start(self):
            raise PermissionError("Permission denied")

        monkeypatch.setattr(TCPSite, "start", _fake_start)

        with pytest.raises(ConnectorsError) as exc_info:
            await start_authorization("google", scopes=["openid"], callback_port=80)

        err_msg = str(exc_info.value)
        assert "Could not bind OAuth callback to port 80" in err_msg
        assert "permission denied (ports below 1024 need elevated rights)" in err_msg
        assert "Choose a free port above 1024 with --callback-port" in err_msg

    @respx.mock
    async def test_invalid_callback_port_does_not_evict_existing_pending_flow(
        self, google_provider
    ):
        from gaia.connectors.errors import ConnectorsError
        from gaia.connectors.flow import _pending

        info = await start_authorization("google", scopes=["openid"])
        flow_id = info["flow_id"]
        assert flow_id in _pending

        with pytest.raises(ConnectorsError):
            await start_authorization("google", scopes=["openid"], callback_port=-1)

        assert flow_id in _pending


def test_importing_the_flow_leaves_aiohttp_unloaded():
    # The Agent UI backend imports this module; aiohttp is only for a sign-in in progress.
    import subprocess
    import sys

    code = "import sys, gaia.connectors.flow; print('aiohttp' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip().splitlines()[-1] == "False"
