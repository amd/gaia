# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
T-6 router tests — /api/connectors/* endpoints.

Coverage:
- GET /api/connectors → returns catalog list with state
- GET /api/connectors/{connector_id} → returns one entry
- POST /api/connectors/{connector_id}/configure → CSRF + dispatches configure
- DELETE /api/connectors/{connector_id} → CSRF + dispatches disconnect
- POST /api/connectors/{connector_id}/test → CSRF + dispatches health_check
- PUT/DELETE /api/connectors/{connector_id}/grants/{agent_id} → CSRF guarded
- CSRF guard: mutating routes reject missing header with 403
- Unknown connector → 404
"""

from __future__ import annotations

from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlparse

import pytest

from tests.unit.connectors.conftest import make_fake_agent_registry

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

UI_HEADER = {"x-gaia-ui": "1"}


def _with_identity(connector_id, scopes):
    """*scopes* plus the provider's identity and refresh scopes, as sign-in asks."""
    from gaia.ui.routers import connectors as router

    identity = router.REGISTRY.get(connector_id).default_scopes
    return sorted(set(scopes) | set(identity))


@pytest.fixture
def fresh_google_provider():
    """Drop the cached Google provider; restore the whole cache on teardown."""
    from gaia.connectors.providers import _registry

    saved = dict(_registry)
    _registry.pop("google", None)
    yield
    _registry.clear()
    _registry.update(saved)


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch, tmp_path):
    """Each test gets a fresh REGISTRY and isolated grants/state dirs.

    Registers two specs so tests can exercise both the OAuth path
    (``google``) and the MCP-server path (``mcp-test``) without colliding.
    Activations endpoints accept only ``mcp_server`` connectors (#1005),
    so tests targeting that ledger should use ``mcp-test``.
    """
    from gaia.connectors.registry import ConnectorRegistry
    from gaia.connectors.spec import ConnectorSpec

    fresh = ConnectorRegistry()
    fresh.register(
        ConnectorSpec(
            id="google",
            display_name="Google",
            icon="G",
            category="productivity",
            tier=1,
            type="oauth_pkce",
            description="Google OAuth",
            default_scopes=("openid",),
            # Ceiling for resolve_declared_scopes' ScopeNotAllowedError check
            # (#2603). TestAuthorizeGrantAgents declares gmail.modify via
            # make_fake_agent_registry; TestSidecarRegistrationEndToEnd and
            # TestSidecarInstallNoRestart run the REAL server lifespan against
            # a toy daemon-sidecar spec (``_toy_sidecar_specs``) — every scope
            # either exercises must be inside this fixture's available_scopes
            # or the ceiling would reject it.
            available_scopes=(
                "https://www.googleapis.com/auth/gmail.modify",
                "https://www.googleapis.com/auth/gmail.send",
                "https://www.googleapis.com/auth/calendar.events",
                "https://www.googleapis.com/auth/calendar.readonly",
                "openid",
            ),
            oauth_provider_ref="google",
        )
    )
    fresh.register(
        ConnectorSpec(
            id="mcp-test",
            display_name="MCP Test",
            icon="M",
            category="dev-tools",
            tier=1,
            type="mcp_server",
            description="Stub MCP server for router tests",
            mcp_command="true",
            mcp_args=(),
        )
    )

    monkeypatch.setattr("gaia.ui.routers.connectors.REGISTRY", fresh)
    monkeypatch.setattr("gaia.connectors.handler.REGISTRY", fresh)
    # ``connectors.api._require_mcp_server_for_activation`` imports REGISTRY
    # lazily from its canonical home so the type guard applies to CLI/SDK
    # callers too — patch the canonical name so all three surfaces share
    # the same fresh catalog under test.
    monkeypatch.setattr("gaia.connectors.registry.REGISTRY", fresh)
    monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
    monkeypatch.setattr("gaia.connectors.activations.Path.home", lambda: tmp_path)
    monkeypatch.setattr("gaia.connectors.mcp_server.Path.home", lambda: tmp_path)
    # A caller's GAIA_HOME outranks Path.home, and mcp_servers.json follows it.
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / ".gaia"))
    yield fresh


# ---------------------------------------------------------------------------
# GET /api/connectors — catalog list
# ---------------------------------------------------------------------------


class TestListConnectors:
    def test_returns_connectors_key(self, ui_api_client):
        resp = ui_api_client.get("/api/connectors")
        assert resp.status_code == 200
        body = resp.json()
        assert "connectors" in body
        assert isinstance(body["connectors"], list)

    def test_catalog_entry_shape(self, ui_api_client):
        resp = ui_api_client.get("/api/connectors")
        assert resp.status_code == 200
        entry = next(
            (e for e in resp.json()["connectors"] if e["id"] == "google"), None
        )
        assert entry is not None
        assert entry["type"] == "oauth_pkce"
        assert "configured" in entry
        assert "description" in entry

    def test_a_failing_summary_is_listed_by_name_as_unavailable(
        self, ui_api_client, monkeypatch
    ):
        from gaia.ui.routers import connectors as router

        real = router._connector_summary

        def summary(connector_id):
            if connector_id == "google":
                raise RuntimeError("keyring locked")
            return real(connector_id)

        monkeypatch.setattr(router, "_connector_summary", summary)
        resp = ui_api_client.get("/api/connectors")
        assert resp.status_code == 200
        rows = {e["id"]: e for e in resp.json()["connectors"]}
        assert rows["google"] == {
            "id": "google",
            "display_name": "Google",
            "error": "unavailable",
        }
        assert rows["mcp-test"]["display_name"] == "MCP Test"

    def test_a_corrupt_activations_file_is_named_on_every_unavailable_row(
        self, ui_api_client
    ):
        from gaia.connectors.activations import _activations_path

        path = _activations_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        resp = ui_api_client.get("/api/connectors")
        assert resp.status_code == 200
        rows = resp.json()["connectors"]
        assert rows
        for row in rows:
            assert row["error"] == "unavailable"
            assert row["reason"] == "activations_unreadable"
            assert row["path"] == str(path)

    @pytest.mark.parametrize("body", ["[]", '{"activations": []}'])
    def test_a_wrong_shape_activations_file_is_named_too(self, ui_api_client, body):
        from gaia.connectors.activations import _activations_path

        path = _activations_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        rows = ui_api_client.get("/api/connectors").json()["connectors"]
        assert rows and all(r["reason"] == "activations_unreadable" for r in rows)

    def test_an_unreadable_but_valid_activations_file_is_not_called_corrupt(
        self, ui_api_client, monkeypatch
    ):
        """A permissions error must not tell the user to delete the file."""
        import builtins

        from gaia.connectors.activations import _activations_path

        path = _activations_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"version": 1, "activations": {}}', encoding="utf-8")
        real_open = builtins.open

        def deny(file, *a, **k):
            if str(file) == str(path):
                raise PermissionError(13, "Permission denied", str(file))
            return real_open(file, *a, **k)

        monkeypatch.setattr(builtins, "open", deny)
        resp = ui_api_client.get("/api/connectors")
        assert resp.status_code == 200
        for row in resp.json()["connectors"]:
            assert "reason" not in row
            assert "path" not in row

    def test_no_activations_file_adds_no_reason(self, ui_api_client):
        from gaia.connectors.activations import _activations_path

        assert not _activations_path().exists()
        for row in ui_api_client.get("/api/connectors").json()["connectors"]:
            assert "reason" not in row

    def test_unconfigured_connector_shows_configured_false(self, ui_api_client):
        resp = ui_api_client.get("/api/connectors")
        entry = next(e for e in resp.json()["connectors"] if e["id"] == "google")
        assert entry["configured"] is False


class TestConfigurableField:
    """The summary endpoint surfaces ``configurable`` + ``config_error``
    so the AgentUI can render a friendly "needs setup" tile when the
    OAuth provider can't be instantiated (typically because
    ``GAIA_GOOGLE_CLIENT_ID`` isn't set), instead of letting the user
    click Connect and then surfacing a raw 503.
    """

    def test_configurable_false_when_provider_missing_env(
        self, ui_api_client, monkeypatch, fresh_google_provider
    ):
        monkeypatch.delenv("GAIA_GOOGLE_CLIENT_ID", raising=False)

        resp = ui_api_client.get("/api/connectors/google")
        assert resp.status_code == 200
        body = resp.json()
        assert body["configurable"] is False
        assert "GAIA_GOOGLE_CLIENT_ID" in (body["config_error"] or "")

    def test_an_unconfigured_provider_is_logged_once_in_one_line(
        self, ui_api_client, monkeypatch, fresh_google_provider, caplog
    ):
        """The Connect card polls the list; each poll must not repeat the
        setup walkthrough into gaia.log."""
        import logging

        import gaia.ui.routers.connectors as router_mod

        monkeypatch.setattr(router_mod, "_unconfigured_logged", set(), raising=False)
        monkeypatch.delenv("GAIA_GOOGLE_CLIENT_ID", raising=False)
        with caplog.at_level(logging.INFO, logger="gaia.ui.routers.connectors"):
            for _ in range(3):
                assert ui_api_client.get("/api/connectors").status_code == 200

        shown = [
            r
            for r in caplog.records
            if r.levelno >= logging.INFO and "google" in r.getMessage()
        ]
        assert len(shown) == 1, [r.getMessage() for r in shown]
        assert "\n" not in shown[0].getMessage()
        assert "gaia connectors" not in shown[0].getMessage()

    def test_configurable_true_when_provider_ok(
        self, ui_api_client, monkeypatch, fresh_google_provider
    ):
        monkeypatch.setenv("GAIA_GOOGLE_CLIENT_ID", "test.apps.example")

        resp = ui_api_client.get("/api/connectors/google")
        body = resp.json()
        assert body["configurable"] is True
        assert body["config_error"] is None


class TestOauthSetupFieldsExposed:
    """The summary surfaces ``oauth_setup_fields`` so the AgentUI can
    render a first-time setup form when ``configurable=false``. This is
    the user-facing self-onboarding path that replaces the env-var
    requirement."""

    def test_default_summary_omits_setup_fields_for_bare_spec(self, ui_api_client):
        # The fixture spec has no oauth_setup_fields (empty default).
        resp = ui_api_client.get("/api/connectors/google")
        assert resp.status_code == 200
        body = resp.json()
        assert "oauth_setup_fields" in body
        assert body["oauth_setup_fields"] == []

    def test_setup_fields_serialised_with_metadata(
        self, ui_api_client, isolated_registry
    ):
        # Replace the fixture spec with one that declares setup fields.
        from gaia.connectors.spec import ConfigField, ConnectorSpec

        spec_with_fields = ConnectorSpec(
            id="google",
            display_name="Google",
            icon="G",
            category="productivity",
            tier=1,
            type="oauth_pkce",
            description="Google OAuth",
            default_scopes=("openid",),
            oauth_provider_ref="google",
            oauth_setup_fields=(
                ConfigField(
                    key="client_id",
                    label="OAuth Client ID",
                    kind="text",
                    help_md="from Cloud Console",
                ),
                ConfigField(
                    key="client_secret",
                    label="OAuth Client Secret",
                    kind="secret",
                ),
            ),
        )
        # Replace and re-register.
        from gaia.connectors.registry import ConnectorRegistry

        fresh = ConnectorRegistry()
        fresh.register(spec_with_fields)
        # Substitute the registry the router reads.
        import gaia.ui.routers.connectors as router_mod

        router_mod.REGISTRY = fresh

        resp = ui_api_client.get("/api/connectors/google")
        body = resp.json()
        fields = body["oauth_setup_fields"]
        assert len(fields) == 2
        assert fields[0]["key"] == "client_id"
        assert fields[0]["kind"] == "text"
        assert fields[0]["help_md"] == "from Cloud Console"
        assert fields[1]["key"] == "client_secret"
        assert fields[1]["kind"] == "secret"


# ---------------------------------------------------------------------------
# GET /api/connectors/{connector_id}
# ---------------------------------------------------------------------------


class TestGetConnector:
    def test_known_connector_returns_200(self, ui_api_client):
        resp = ui_api_client.get("/api/connectors/google")
        assert resp.status_code == 200
        assert resp.json()["id"] == "google"

    def test_unknown_connector_returns_404(self, ui_api_client):
        resp = ui_api_client.get("/api/connectors/nonexistent")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# CSRF guard — mutating routes require X-Gaia-UI: 1
# ---------------------------------------------------------------------------


class TestCsrfGuard:
    def test_configure_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.post(
            "/api/connectors/google/configure", json={"config": {}}
        )
        assert resp.status_code == 403

    def test_disconnect_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.delete("/api/connectors/google")
        assert resp.status_code == 403

    def test_test_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.post("/api/connectors/google/test")
        assert resp.status_code == 403

    def test_grant_put_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.put(
            "/api/connectors/google/grants/builtin:chat",
            json={"scopes": []},
        )
        assert resp.status_code == 403

    def test_grant_delete_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.delete(
            "/api/connectors/google/grants/builtin:chat",
        )
        assert resp.status_code == 403


# ---------------------------------------------------------------------------
# POST /api/connectors/{connector_id}/configure
# ---------------------------------------------------------------------------


class TestConfigureEndpoint:
    def test_configure_dispatches_to_handler(self, ui_api_client, monkeypatch):
        mock_configure = AsyncMock(return_value={"configured": True, "flow_id": "f1"})
        monkeypatch.setattr("gaia.ui.routers.connectors.configure", mock_configure)

        resp = ui_api_client.post(
            "/api/connectors/google/configure",
            json={"config": {"scopes": ["openid"]}},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200
        assert resp.json().get("configured") is True

    def test_unknown_connector_is_404(self, ui_api_client, monkeypatch):
        monkeypatch.setattr(
            "gaia.ui.routers.connectors.configure",
            AsyncMock(side_effect=KeyError("nope")),
        )
        resp = ui_api_client.post(
            "/api/connectors/missing/configure",
            json={"config": {}},
            headers=UI_HEADER,
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /api/connectors/{connector_id}/generate — minted credentials
# ---------------------------------------------------------------------------


class TestGenerateEndpoint:
    def _register_mint_spec(self, registry):
        from gaia.connectors.spec import ConfigField, ConnectorSpec, MintSpec

        registry.register(
            ConnectorSpec(
                id="mcp-mint",
                display_name="Mint Test",
                icon="M",
                category="dev-tools",
                tier=1,
                type="mcp_server",
                description="Stub mintable MCP server",
                mcp_command="true",
                mcp_env_keys=("TEST_KEY",),
                config_schema=(
                    ConfigField(
                        key="TEST_KEY",
                        label="Test key",
                        kind="secret",
                        prefix="tk_",
                        secret=True,
                    ),
                ),
                mcp_mint=MintSpec(
                    env_key="TEST_KEY",
                    url="https://mint.example/keys",
                    body=(("agent", "gaia"),),
                ),
            )
        )

    def test_generate_mints_then_refuses_a_second_key(
        self, ui_api_client, monkeypatch, isolated_registry
    ):
        self._register_mint_spec(isolated_registry)
        monkeypatch.setattr(
            "gaia.connectors.mcp_server._post_mint",
            AsyncMock(return_value="tk_123"),
        )

        first = ui_api_client.post(
            "/api/connectors/mcp-mint/generate", headers=UI_HEADER
        )
        assert first.status_code == 200
        assert first.json()["key"] == "tk_123"

        second = ui_api_client.post(
            "/api/connectors/mcp-mint/generate", headers=UI_HEADER
        )
        assert second.status_code == 409
        assert second.json()["detail"]["error"] == "credential_already_exists"

    def test_generate_is_400_for_a_connector_without_a_mint(self, ui_api_client):
        resp = ui_api_client.post(
            "/api/connectors/mcp-test/generate", headers=UI_HEADER
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# POST /api/connectors/{connector_id}/authorize — grant-on-connect (#2117)
# ---------------------------------------------------------------------------


class TestAuthorizeColdPath:
    """#3326: a never-connected account, through the real route and flow.

    The other authorize tests stub ``start_authorization`` so they can check
    what the route passes it. This one runs the real PKCE flow behind the
    route, from an empty keyring, and checks the URL the user is sent to.
    """

    _SCOPES = ["openid", "https://www.googleapis.com/auth/gmail.modify"]

    def test_authorize_from_an_empty_keyring_returns_a_pkce_url(
        self, ui_api_client, google_provider, no_browser
    ):
        from gaia.connectors.store import list_connections

        assert list_connections() == [], "the test must start never-connected"

        resp = ui_api_client.post(
            "/api/connectors/google/authorize",
            json={"scopes": self._SCOPES},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200, resp.text
        info = resp.json()
        try:
            url = urlparse(info["authorization_url"])
            assert info["authorization_url"].startswith(google_provider.auth_url)
            params = parse_qs(url.query)
            assert params["code_challenge_method"] == ["S256"]
            assert params["code_challenge"][0], "no PKCE challenge in the URL"
            assert params["client_id"] == ["test.apps.example"]
            assert params["state"][0]
            assert set(self._SCOPES) <= set(params["scope"][0].split())
            assert urlparse(params["redirect_uri"][0]).hostname == "127.0.0.1"
        finally:
            # Close the flow's loopback listener; nothing completes it here.
            cancel = ui_api_client.delete(
                f"/api/connectors/_flows/{info['flow_id']}", headers=UI_HEADER
            )
            assert cancel.status_code == 204, cancel.text

        assert list_connections() == [], "starting a flow must not store anything"


class TestAuthorizeGrantAgents:
    _SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]

    def test_authorize_resolves_and_passes_grant_agents(
        self, ui_api_client, monkeypatch
    ):
        mock_start = AsyncMock(
            return_value={"flow_id": "f1", "authorization_url": "https://auth"}
        )
        monkeypatch.setattr("gaia.connectors.start_authorization", mock_start)
        ui_api_client.app.state.agent_registry = make_fake_agent_registry(
            "installed:gaia", "google", self._SCOPES
        )

        resp = ui_api_client.post(
            "/api/connectors/google/authorize",
            json={"scopes": ["openid"], "grant_agents": ["installed:gaia"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200, resp.text
        # The resolved {agent_id: scopes} map is threaded into the flow.
        _, kwargs = mock_start.call_args
        assert kwargs["grant_agents"] == {"installed:gaia": self._SCOPES}

    def test_authorize_without_grant_agents_passes_none(
        self, ui_api_client, monkeypatch
    ):
        mock_start = AsyncMock(
            return_value={"flow_id": "f1", "authorization_url": "https://auth"}
        )
        monkeypatch.setattr("gaia.connectors.start_authorization", mock_start)

        resp = ui_api_client.post(
            "/api/connectors/google/authorize",
            json={"scopes": ["openid"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200, resp.text
        _, kwargs = mock_start.call_args
        assert kwargs["grant_agents"] is None

    @pytest.mark.allow_network
    def test_authorize_explicit_scope_outside_catalog_is_rejected(
        self, ui_api_client, monkeypatch, fresh_google_provider
    ):
        # A configured client, so the request reaches the scope check rather
        # than the "client not configured" 503 that comes first.
        monkeypatch.setenv("GAIA_GOOGLE_CLIENT_ID", "test.apps.example")
        monkeypatch.setenv("GAIA_GOOGLE_CLIENT_SECRET", "test-secret")
        bogus_scope = "https://www.googleapis.com/auth/not-in-catalog"

        resp = ui_api_client.post(
            "/api/connectors/google/authorize",
            json={"scopes": [bogus_scope]},
            headers=UI_HEADER,
        )

        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail["error"] == "scope_not_allowed"
        assert detail["connector_id"] == "google"
        assert detail["scopes"] == [bogus_scope]

    def test_authorize_unknown_agent_is_404(self, ui_api_client, monkeypatch):
        monkeypatch.setattr("gaia.connectors.start_authorization", AsyncMock())
        ui_api_client.app.state.agent_registry = make_fake_agent_registry(
            "installed:gaia", "google", self._SCOPES
        )
        resp = ui_api_client.post(
            "/api/connectors/google/authorize",
            json={"scopes": ["openid"], "grant_agents": ["installed:ghost"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 404

    def test_authorize_agent_declares_no_scopes_is_400(
        self, ui_api_client, monkeypatch
    ):
        monkeypatch.setattr("gaia.connectors.start_authorization", AsyncMock())
        # The agent declares microsoft, not google — no scopes for this connector.
        ui_api_client.app.state.agent_registry = make_fake_agent_registry(
            "installed:gaia", "microsoft", self._SCOPES
        )
        resp = ui_api_client.post(
            "/api/connectors/google/authorize",
            json={"scopes": ["openid"], "grant_agents": ["installed:gaia"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 400

    def test_authorize_empty_scopes_with_grant_agents_widens_to_declared_union(
        self, ui_api_client, monkeypatch
    ):
        """D0/AC-8 (#2730), router half: an omitted ``scopes`` body must not
        reach ``start_authorization`` empty when ``grant_agents`` names an
        agent — that would either raise (a connection already exists) or,
        worse, silently fall back to the provider's identity-only defaults
        on a first connect, ignoring what the caller actually asked to
        grant."""
        mock_start = AsyncMock(
            return_value={"flow_id": "f1", "authorization_url": "https://auth"}
        )
        monkeypatch.setattr("gaia.connectors.start_authorization", mock_start)
        ui_api_client.app.state.agent_registry = make_fake_agent_registry(
            "installed:gaia", "google", self._SCOPES
        )

        resp = ui_api_client.post(
            "/api/connectors/google/authorize",
            json={"grant_agents": ["installed:gaia"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200, resp.text
        _, kwargs = mock_start.call_args
        assert kwargs["scopes"] == _with_identity("google", self._SCOPES)

    def test_authorize_empty_scopes_with_no_grant_agents_passes_through_empty(
        self, ui_api_client, monkeypatch
    ):
        """No grant_agents to derive a union from — the router must not
        guess either; it defers to start_authorization's own D0 guard."""
        mock_start = AsyncMock(
            return_value={"flow_id": "f1", "authorization_url": "https://auth"}
        )
        monkeypatch.setattr("gaia.connectors.start_authorization", mock_start)

        resp = ui_api_client.post(
            "/api/connectors/google/authorize", json={}, headers=UI_HEADER
        )
        assert resp.status_code == 200, resp.text
        _, kwargs = mock_start.call_args
        assert kwargs["scopes"] == []

    def test_configure_resolves_grant_agents_into_config(
        self, ui_api_client, monkeypatch
    ):
        captured = {}

        async def fake_configure(connector_id, config):
            captured["config"] = config
            return {"configured": True, "flow_id": "f1"}

        monkeypatch.setattr("gaia.ui.routers.connectors.configure", fake_configure)
        ui_api_client.app.state.agent_registry = make_fake_agent_registry(
            "installed:gaia", "google", self._SCOPES
        )
        resp = ui_api_client.post(
            "/api/connectors/google/configure",
            json={
                "config": {
                    "scopes": ["openid"],
                    "grant_agents": ["installed:gaia"],
                }
            },
            headers=UI_HEADER,
        )
        assert resp.status_code == 200, resp.text
        # The list of ids is resolved to the {id: scopes} map the flow expects.
        assert captured["config"]["grant_agents"] == {"installed:gaia": self._SCOPES}
        # Explicit scopes are kept as sent.
        assert captured["config"]["scopes"] == ["openid"]

    def test_configure_with_no_scopes_asks_for_what_the_granted_agents_declare(
        self, ui_api_client, monkeypatch
    ):
        """Settings' Save & Connect sends no scopes when it grants an agent;
        sign-in must not fall back to identity only."""
        captured = {}

        async def fake_configure(connector_id, config):
            captured["config"] = config
            return {"configured": True, "flow_id": "f1"}

        monkeypatch.setattr("gaia.ui.routers.connectors.configure", fake_configure)
        ui_api_client.app.state.agent_registry = make_fake_agent_registry(
            "installed:gaia", "google", self._SCOPES
        )
        resp = ui_api_client.post(
            "/api/connectors/google/configure",
            json={"config": {"scopes": [], "grant_agents": ["installed:gaia"]}},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200, resp.text
        assert captured["config"]["scopes"] == _with_identity("google", self._SCOPES)


# ---------------------------------------------------------------------------
# End-to-end: hub-installed sidecar -> connector-grant flow (#2408)
#
# Unlike TestAuthorizeGrantAgents above (which plants a fake registry stand-in
# to unit-test _resolve_grant_scopes' own logic), these tests run the REAL
# server lifespan (registry.discover() + the installer bridge) so they
# reproduce the fresh-install failure at the HTTP boundary. A test that
# plants `installed:toy` directly into app.state.agent_registry passes
# identically whether or not the sidecar is actually wired into discovery,
# and proves nothing about this bug.
# ---------------------------------------------------------------------------

_TOY_GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
]


@pytest.fixture
def toy_sidecar_spec(monkeypatch):
    """A binary-only sidecar the daemon can supervise, declaring Google scopes.

    The flagship's wheel is importable in a source checkout, so it resolves
    without the installer bridge; a toy id exercises the bridge alone.
    """
    import dataclasses

    from gaia.connectors.providers.base import ConnectorRequirement
    from gaia.daemon.sidecars.spec import builtin_specs

    real = builtin_specs()
    toy = dataclasses.replace(
        real["gaia"],
        agent_id="toy",
        service_id="gaia-agent-toy",
        display_name="Toy",
        cache_dir_name="toy",
        required_connections=(
            ConnectorRequirement(
                connector_id="google", scopes=tuple(_TOY_GOOGLE_SCOPES)
            ),
        ),
    )
    monkeypatch.setattr(
        "gaia.hub.installer.builtin_specs", lambda: {**real, "toy": toy}
    )


@pytest.mark.usefixtures("toy_sidecar_spec")
class TestSidecarRegistrationEndToEnd:
    _GOOGLE_ALL_SCOPES = _TOY_GOOGLE_SCOPES

    @staticmethod
    def _fake_installed_toy():
        from gaia.hub.installer import ARTIFACT_KIND_BINARY, InstalledAgent

        return {
            "toy": InstalledAgent(
                id="toy",
                version="0.1.0",
                language="python",
                installed_at="2026-01-01T00:00:00Z",
                artifact_kind=ARTIFACT_KIND_BINARY,
            )
        }

    def test_authorize_succeeds_after_real_lifespan_registers_sidecar(
        self, monkeypatch
    ):
        """A sidecar 'installed' before the server even boots must be
        resolvable by the grant flow through the real startup path — no
        fake registry planted."""
        from starlette.testclient import TestClient

        from gaia.ui.server import create_app

        monkeypatch.setattr(
            "gaia.hub.installer.list_installed",
            lambda *a, **kw: self._fake_installed_toy(),
        )
        mock_start = AsyncMock(
            return_value={"flow_id": "f1", "authorization_url": "https://auth"}
        )
        monkeypatch.setattr("gaia.connectors.start_authorization", mock_start)

        with TestClient(create_app(db_path=":memory:")) as client:
            resp = client.post(
                "/api/connectors/google/authorize",
                json={"scopes": ["openid"], "grant_agents": ["installed:toy"]},
                headers=UI_HEADER,
            )

        assert resp.status_code == 200, resp.text
        _, kwargs = mock_start.call_args
        assert sorted(kwargs["grant_agents"]["installed:toy"]) == sorted(
            self._GOOGLE_ALL_SCOPES
        )

    @pytest.mark.parametrize(
        "connector_id, declared",
        [
            (
                "google",
                [
                    "https://www.googleapis.com/auth/calendar.events",
                    "https://www.googleapis.com/auth/gmail.compose",
                    "https://www.googleapis.com/auth/gmail.readonly",
                ],
            ),
            (
                "microsoft",
                [
                    "https://graph.microsoft.com/Calendars.ReadWrite",
                    "https://graph.microsoft.com/Mail.Read",
                    "https://graph.microsoft.com/Mail.ReadWrite",
                    "https://graph.microsoft.com/Mail.Send",
                ],
            ),
        ],
    )
    def test_no_scopes_plus_the_flagship_asks_only_for_what_it_declares(
        self, monkeypatch, connector_id, declared
    ):
        """The in-chat Connect card's request: no scopes, grant the flagship.
        Sign-in must ask for the flagship's declared scopes and nothing else
        from the connector's catalog (gmail.modify, Drive)."""
        from starlette.testclient import TestClient

        from gaia.connectors.catalog.google import GOOGLE_SPEC
        from gaia.connectors.catalog.microsoft import MICROSOFT_SPEC
        from gaia.connectors.registry import ConnectorRegistry
        from gaia.hub.installer import ARTIFACT_KIND_BINARY, InstalledAgent
        from gaia.ui.server import create_app

        # The real catalog, so the declared scopes are checked against the
        # ceiling a user's install has.
        real = ConnectorRegistry()
        real.register(GOOGLE_SPEC)
        real.register(MICROSOFT_SPEC)
        monkeypatch.setattr("gaia.connectors.registry.REGISTRY", real)
        monkeypatch.setattr("gaia.ui.routers.connectors.REGISTRY", real)
        monkeypatch.setattr(
            "gaia.hub.installer.list_installed",
            lambda *a, **kw: {
                "gaia": InstalledAgent(
                    id="gaia",
                    version="0.1.0",
                    language="python",
                    installed_at="2026-01-01T00:00:00Z",
                    artifact_kind=ARTIFACT_KIND_BINARY,
                )
            },
        )
        mock_start = AsyncMock(
            return_value={"flow_id": "f1", "authorization_url": "https://auth"}
        )
        monkeypatch.setattr("gaia.connectors.start_authorization", mock_start)

        with TestClient(create_app(db_path=":memory:")) as client:
            resp = client.post(
                f"/api/connectors/{connector_id}/authorize",
                json={"scopes": [], "grant_agents": ["installed:gaia"]},
                headers=UI_HEADER,
            )

        assert resp.status_code == 200, resp.text
        _, kwargs = mock_start.call_args
        # Plus identity and refresh, without which Microsoft returns no refresh token.
        assert kwargs["scopes"] == _with_identity(connector_id, declared)
        if connector_id == "microsoft":
            assert "offline_access" in kwargs["scopes"]
        assert sorted(kwargs["grant_agents"]["installed:gaia"]) == declared
        assert not any("gmail.modify" in s or "drive" in s for s in kwargs["scopes"])

    @pytest.mark.parametrize(
        "connector_id, read_scope",
        [
            ("google", "https://www.googleapis.com/auth/gmail.readonly"),
            ("microsoft", "https://graph.microsoft.com/Mail.Read"),
        ],
    )
    def test_the_cards_read_only_request_asks_to_read_and_nothing_more(
        self, monkeypatch, connector_id, read_scope
    ):
        """ "What's in my inbox?" sends the read scope and the flagship: sign-in
        asks for exactly that, and the flagship is granted it on success."""
        from starlette.testclient import TestClient

        from gaia.connectors.catalog.google import GOOGLE_SPEC
        from gaia.connectors.catalog.microsoft import MICROSOFT_SPEC
        from gaia.connectors.registry import ConnectorRegistry
        from gaia.hub.installer import ARTIFACT_KIND_BINARY, InstalledAgent
        from gaia.ui.server import create_app

        real = ConnectorRegistry()
        real.register(GOOGLE_SPEC)
        real.register(MICROSOFT_SPEC)
        monkeypatch.setattr("gaia.connectors.registry.REGISTRY", real)
        monkeypatch.setattr("gaia.ui.routers.connectors.REGISTRY", real)
        monkeypatch.setattr(
            "gaia.hub.installer.list_installed",
            lambda *a, **kw: {
                "gaia": InstalledAgent(
                    id="gaia",
                    version="0.1.0",
                    language="python",
                    installed_at="2026-01-01T00:00:00Z",
                    artifact_kind=ARTIFACT_KIND_BINARY,
                )
            },
        )
        mock_start = AsyncMock(
            return_value={"flow_id": "f1", "authorization_url": "https://auth"}
        )
        monkeypatch.setattr("gaia.connectors.start_authorization", mock_start)

        with TestClient(create_app(db_path=":memory:")) as client:
            resp = client.post(
                f"/api/connectors/{connector_id}/authorize",
                json={"scopes": [read_scope], "grant_agents": ["installed:gaia"]},
                headers=UI_HEADER,
            )

        assert resp.status_code == 200, resp.text
        _, kwargs = mock_start.call_args
        assert kwargs["scopes"] == _with_identity(connector_id, [read_scope])
        identity = _with_identity(connector_id, [])
        assert [s for s in kwargs["scopes"] if s not in identity] == [read_scope]
        assert read_scope in kwargs["grant_agents"]["installed:gaia"]

    def test_authorize_404s_when_the_bridge_is_not_wired(self, monkeypatch):
        """Sibling with the bridge itself disabled (not just 'not
        installed') — proves the 200 above comes from server.py's wiring
        calling the bridge, not incidentally from something else."""
        from starlette.testclient import TestClient

        from gaia.ui.server import create_app

        monkeypatch.setattr(
            "gaia.hub.installer.list_installed",
            lambda *a, **kw: self._fake_installed_toy(),
        )
        monkeypatch.setattr(
            "gaia.hub.installer.register_installed_sidecars", lambda registry: None
        )
        monkeypatch.setattr("gaia.connectors.start_authorization", AsyncMock())

        with TestClient(create_app(db_path=":memory:")) as client:
            resp = client.post(
                "/api/connectors/google/authorize",
                json={"scopes": ["openid"], "grant_agents": ["installed:toy"]},
                headers=UI_HEADER,
            )

        assert resp.status_code == 404
        assert resp.json()["detail"]["error"] == "unknown_agent"


@pytest.mark.usefixtures("toy_sidecar_spec")
class TestSidecarInstallNoRestart:
    """Installing an agent from the Hub panel while the server is already
    running must register it into the SAME live registry the connectors
    router reads — no restart (#2408, the live-install trigger point)."""

    @staticmethod
    def _binary_manifest(sha256: str, size: int) -> dict:
        return {
            "id": "toy",
            "language": "python",
            "latest_version": "0.1.0",
            "versions": {
                "0.1.0": {
                    "artifact": {
                        "filename": "toy-agent-linux-x64",
                        "path": "agents/toy/0.1.0/toy-agent-linux-x64",
                        "sha256": sha256,
                        "size_bytes": size,
                    }
                }
            },
        }

    def test_binary_install_registers_without_restart(self, monkeypatch):
        import hashlib

        from starlette.testclient import TestClient

        from gaia.hub import installer as installer_mod
        from gaia.ui.server import create_app

        artifact_bytes = b"fake-toy-sidecar-binary"
        sha256 = hashlib.sha256(artifact_bytes).hexdigest()
        manifest = self._binary_manifest(sha256, len(artifact_bytes))

        with TestClient(create_app(db_path=":memory:")) as client:
            registry = client.app.state.agent_registry

            # Baseline: toy is not installed yet, so the grant flow 404s.
            resp = client.post(
                "/api/connectors/google/authorize",
                json={"scopes": ["openid"], "grant_agents": ["installed:toy"]},
                headers=UI_HEADER,
            )
            assert resp.status_code == 404

            # Drive the exact call the Hub panel's background install task
            # makes (gaia.ui.routers.hub._run_install -> installer.install),
            # completing a binary-kind install against the same registry.
            # trusted=True mirrors the UI's "Trust & Install" confirmation that
            # a non-verified (experimental) agent requires (#2410).
            installer_mod.install(
                "toy",
                version="0.1.0",
                manifest=manifest,
                fetcher=lambda url: artifact_bytes,
                registry=registry,
                skip_compatibility_check=True,
                trusted=True,
                platform_key="linux-x64",
            )

            monkeypatch.setattr(
                "gaia.connectors.start_authorization",
                AsyncMock(
                    return_value={
                        "flow_id": "f1",
                        "authorization_url": "https://auth",
                    }
                ),
            )
            resp = client.post(
                "/api/connectors/google/authorize",
                json={"scopes": ["openid"], "grant_agents": ["installed:toy"]},
                headers=UI_HEADER,
            )

        assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------------------
# POST /api/connectors/{connector_id}/authorize-device — device-code (#1275)
# ---------------------------------------------------------------------------


class TestAuthorizeDeviceEndpoint:
    _DEVICE_INFO = {
        "provider_id": "microsoft",
        "scopes": ["https://graph.microsoft.com/Mail.ReadWrite"],
        "device_code": "SECRET-DEVICE-CODE",
        "user_code": "ABCD-EFGH",
        "verification_uri": "https://microsoft.com/devicelogin",
        "expires_in": 900,
        "interval": 5,
        "message": "Go to https://microsoft.com/devicelogin and enter ABCD-EFGH",
        "intent": None,
    }

    def test_carries_the_account_choice_to_the_sign_in(
        self, ui_api_client, monkeypatch
    ):
        start = AsyncMock(return_value={**self._DEVICE_INFO, "intent": "INTENT"})
        poll = AsyncMock(return_value={"account_email": "user@example.com"})
        monkeypatch.setattr("gaia.connectors.start_device_flow", start)
        monkeypatch.setattr("gaia.connectors.poll_device_flow", poll)

        resp = ui_api_client.post(
            "/api/connectors/microsoft/authorize-device",
            json={"scopes": [], "add_account": True},
            headers=UI_HEADER,
        )

        assert resp.status_code == 200, resp.text
        assert start.await_args.kwargs["add_account"] is True
        assert start.await_args.kwargs["account"] is None
        assert "intent" not in resp.json()
        poll.assert_awaited_once()
        assert poll.await_args.kwargs["intent"] == "INTENT"

    def test_returns_display_fields_and_hides_device_code(
        self, ui_api_client, monkeypatch
    ):
        monkeypatch.setattr(
            "gaia.connectors.start_device_flow",
            AsyncMock(return_value=dict(self._DEVICE_INFO)),
        )
        # Background poll is mocked so no real network/keyring work happens.
        monkeypatch.setattr(
            "gaia.connectors.poll_device_flow",
            AsyncMock(return_value={"account_email": "user@example.com"}),
        )
        resp = ui_api_client.post(
            "/api/connectors/microsoft/authorize-device",
            json={"scopes": ["https://graph.microsoft.com/Mail.ReadWrite"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["user_code"] == "ABCD-EFGH"
        assert body["verification_uri"].endswith("devicelogin")
        assert body["interval"] == 5
        # The device_code is a bearer-equivalent for polling — never returned.
        assert "device_code" not in body

    def test_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.post(
            "/api/connectors/microsoft/authorize-device",
            json={"scopes": []},
        )
        assert resp.status_code == 403

    def test_unknown_agent_is_404(self, ui_api_client, monkeypatch):
        monkeypatch.setattr(
            "gaia.connectors.start_device_flow",
            AsyncMock(return_value=dict(self._DEVICE_INFO)),
        )
        monkeypatch.setattr("gaia.connectors.poll_device_flow", AsyncMock())
        ui_api_client.app.state.agent_registry = make_fake_agent_registry(
            "installed:gaia",
            "microsoft",
            ["https://graph.microsoft.com/Mail.ReadWrite"],
        )
        resp = ui_api_client.post(
            "/api/connectors/microsoft/authorize-device",
            json={"scopes": [], "grant_agents": ["installed:ghost"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# POST /api/connectors/{connector_id}/test
# ---------------------------------------------------------------------------


class TestTestEndpoint:
    def test_test_dispatches_to_handler(self, ui_api_client, monkeypatch):
        monkeypatch.setattr(
            "gaia.ui.routers.connectors.health_check",
            AsyncMock(return_value={"ok": True, "detail": "token_valid"}),
        )
        resp = ui_api_client.post(
            "/api/connectors/google/test",
            headers=UI_HEADER,
        )
        assert resp.status_code == 200
        assert resp.json()["ok"] is True


class TestConnectorActionsLiftTheKeyringHold:
    """A connectors-screen action may ask the OS to unlock the store again."""

    @pytest.fixture(autouse=True)
    def held(self):
        from gaia.connectors import store

        store._refuse(RuntimeError("Prompt dismissed"))
        yield store
        store.retry_keyring()

    def test_test_lifts_the_hold(self, ui_api_client, monkeypatch, held):
        seen = []

        async def check(connector_id):
            seen.append(held.keyring_refusal())
            return {"ok": True, "detail": "token_valid"}

        monkeypatch.setattr("gaia.ui.routers.connectors.health_check", check)
        resp = ui_api_client.post("/api/connectors/google/test", headers=UI_HEADER)
        assert resp.status_code == 200
        assert seen == [None]

    def test_authorize_lifts_the_hold(self, ui_api_client, monkeypatch, held):
        seen = []

        async def start(connector_id, scopes=None, grant_agents=None, **_account):
            seen.append(held.keyring_refusal())
            return {"flow_id": "f", "authorization_url": "https://x"}

        monkeypatch.setattr(
            "gaia.ui.routers.connectors.connections.start_authorization", start
        )
        resp = ui_api_client.post(
            "/api/connectors/google/authorize",
            json={"scopes": []},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200
        assert seen == [None]

    def test_listing_does_not_lift_the_hold(self, ui_api_client, held):
        ui_api_client.get("/api/connectors")
        assert held.keyring_refusal() is not None


# ---------------------------------------------------------------------------
# DELETE /api/connectors/{connector_id}
# ---------------------------------------------------------------------------


class TestDisconnectEndpoint:
    def test_disconnect_returns_204(self, ui_api_client, monkeypatch):
        monkeypatch.setattr(
            "gaia.ui.routers.connectors.disconnect",
            AsyncMock(return_value=None),
        )
        resp = ui_api_client.delete(
            "/api/connectors/google",
            headers=UI_HEADER,
        )
        assert resp.status_code == 204


# ---------------------------------------------------------------------------
# Grants endpoints
# ---------------------------------------------------------------------------


class TestGrantsEndpoints:
    def test_get_grants_returns_grants_key(self, ui_api_client):
        resp = ui_api_client.get("/api/connectors/google/grants")
        assert resp.status_code == 200
        assert "grants" in resp.json()

    def test_put_grant_with_header_succeeds(self, google_provider, ui_api_client):
        from gaia.connectors.store import save_connection

        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="rt",
            scopes=["openid"],
            # The server's startup sweep clears a connection made under another client.
            client_id_hash=google_provider.client_id_hash,
        )
        resp = ui_api_client.put(
            "/api/connectors/google/grants/builtin:chat",
            json={"scopes": ["openid"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["connector_id"] == "google"
        assert "openid" in body["scopes"]

    def test_put_grant_without_connection_returns_401(self, ui_api_client):
        resp = ui_api_client.put(
            "/api/connectors/google/grants/builtin:chat",
            json={"scopes": ["openid"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 401
        assert resp.json()["detail"]["error"] == "not_connected"

    def test_put_grant_exceeding_connection_scopes_returns_403(
        self, google_provider, ui_api_client
    ):
        from gaia.connectors.store import save_connection

        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="rt",
            scopes=["openid"],
            # The server's startup sweep clears a connection made under another client.
            client_id_hash=google_provider.client_id_hash,
        )
        resp = ui_api_client.put(
            "/api/connectors/google/grants/builtin:chat",
            json={
                "scopes": [
                    "openid",
                    "https://www.googleapis.com/auth/gmail.send",
                ]
            },
            headers=UI_HEADER,
        )
        assert resp.status_code == 403
        detail = resp.json()["detail"]
        assert detail["error"] == "connection_missing_scopes"
        assert detail["missing_scopes"] == [
            "https://www.googleapis.com/auth/gmail.send"
        ]

    def test_delete_grant_with_header_succeeds(self, ui_api_client):
        resp = ui_api_client.delete(
            "/api/connectors/google/grants/builtin:chat",
            headers=UI_HEADER,
        )
        assert resp.status_code == 204

    def test_put_grant_outside_the_ceiling_is_rejected(self, ui_api_client):
        """#915: this route wrote the authorization ledger with no ceiling, so
        a scope the connector never advertised became a grant the credential
        check would then honour. Same 400 shape /authorize returns (#3247)."""
        resp = ui_api_client.put(
            "/api/connectors/google/grants/installed:gaia",
            json={"scopes": ["https://mail.google.com/"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 400, resp.text
        detail = resp.json()["detail"]
        assert detail["error"] == "scope_not_allowed"
        assert detail["connector_id"] == "google"
        assert detail["scopes"] == ["https://mail.google.com/"]

        # And nothing was written.
        listing = ui_api_client.get("/api/connectors/google/grants").json()["grants"]
        assert "installed:gaia" not in listing

    def test_put_grant_for_an_unknown_connector_is_404(self, ui_api_client):
        """A typo'd id used to return 200 and persist a phantom ledger key.

        404 (not 400) matches ``_require_mcp_server`` two routes down, which
        already answers an unknown connector id that way. The body is
        structured — a bare registry ``KeyError`` here would surface as a 500.
        """
        resp = ui_api_client.put(
            "/api/connectors/gooogle/grants/builtin:chat",
            json={"scopes": ["openid"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 404, resp.text
        assert resp.json()["detail"] == {
            "error": "unknown_connector",
            "connector_id": "gooogle",
        }


# ---------------------------------------------------------------------------
# POST /api/connectors/{connector_id}/enable | /disable  (#1004)
# ---------------------------------------------------------------------------


@pytest.fixture
def mcp_spec_in_registry(isolated_registry):
    """Add a configured MCP spec to the test registry for #1004 tests."""
    from gaia.connectors.spec import ConfigField, ConnectorSpec

    spec = ConnectorSpec(
        id="mcp-github",
        display_name="GitHub MCP",
        icon="🐙",
        category="dev-tools",
        tier=1,
        type="mcp_server",
        description="GitHub MCP server",
        mcp_command="npx",
        mcp_args=("-y", "@modelcontextprotocol/server-github"),
        mcp_env_keys=("GITHUB_TOKEN",),
        config_schema=(
            ConfigField(key="GITHUB_TOKEN", label="Token", kind="secret", secret=True),
        ),
    )
    isolated_registry.register(spec)
    return spec


@pytest.fixture
def configured_mcp(mcp_spec_in_registry, tmp_path, monkeypatch):
    """Pre-write an mcp_servers.json entry so the toggle endpoints can find it."""
    import json

    monkeypatch.setattr("gaia.connectors.mcp_server.Path.home", lambda: tmp_path)

    gaia_dir = tmp_path / ".gaia"
    gaia_dir.mkdir(parents=True, exist_ok=True)
    (gaia_dir / "mcp_servers.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "mcp-github": {
                        "command": "npx",
                        "args": ["-y", "@modelcontextprotocol/server-github"],
                        "env": {
                            "GITHUB_TOKEN": {
                                "$keyring": "gaia.connections:mcp-github:GITHUB_TOKEN"
                            }
                        },
                        "disabled": False,
                    }
                }
            }
        )
    )
    return mcp_spec_in_registry


class TestEnableDisableCsrf:
    def test_enable_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.post("/api/connectors/mcp-github/enable")
        assert resp.status_code == 403

    def test_disable_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.post("/api/connectors/mcp-github/disable")
        assert resp.status_code == 403


class TestEnableDisableTypeGuard:
    def test_enable_on_oauth_returns_400(self, ui_api_client):
        resp = ui_api_client.post("/api/connectors/google/enable", headers=UI_HEADER)
        assert resp.status_code == 400
        assert "oauth_pkce" in (resp.json().get("detail") or "")

    def test_disable_on_oauth_returns_400(self, ui_api_client):
        resp = ui_api_client.post("/api/connectors/google/disable", headers=UI_HEADER)
        assert resp.status_code == 400


class TestEnableDisableUnknown:
    def test_enable_unknown_id_returns_404(self, ui_api_client):
        resp = ui_api_client.post(
            "/api/connectors/mcp-totally-fake/enable", headers=UI_HEADER
        )
        assert resp.status_code == 404

    def test_disable_unconfigured_returns_404(
        self, ui_api_client, mcp_spec_in_registry
    ):
        # Spec is in the registry but no mcp_servers.json entry yet.
        resp = ui_api_client.post(
            "/api/connectors/mcp-github/disable", headers=UI_HEADER
        )
        assert resp.status_code == 404
        assert "not configured" in (resp.json().get("detail") or "")


class TestEnableDisableHappyPath:
    def test_disable_returns_summary_with_enabled_false(
        self, ui_api_client, configured_mcp
    ):
        resp = ui_api_client.post(
            "/api/connectors/mcp-github/disable", headers=UI_HEADER
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["id"] == "mcp-github"
        assert body["enabled"] is False
        assert body["configured"] is True

    def test_enable_returns_summary_with_enabled_true(
        self, ui_api_client, configured_mcp
    ):
        # First disable, then re-enable.
        ui_api_client.post("/api/connectors/mcp-github/disable", headers=UI_HEADER)
        resp = ui_api_client.post(
            "/api/connectors/mcp-github/enable", headers=UI_HEADER
        )
        assert resp.status_code == 200
        assert resp.json()["enabled"] is True

    def test_round_trip_persists_in_summary(self, ui_api_client, configured_mcp):
        # Toggle off → GET reflects it
        ui_api_client.post("/api/connectors/mcp-github/disable", headers=UI_HEADER)
        resp = ui_api_client.get("/api/connectors/mcp-github")
        assert resp.json()["enabled"] is False

        # Toggle back on → GET reflects that too
        ui_api_client.post("/api/connectors/mcp-github/enable", headers=UI_HEADER)
        resp = ui_api_client.get("/api/connectors/mcp-github")
        assert resp.json()["enabled"] is True


class TestEnableDisableSseEvents:
    def test_disable_emits_sse_event(self, ui_api_client, configured_mcp):
        from gaia.ui.routers.connectors import _emitter

        captured: list[dict] = []
        original_emit = _emitter.emit

        async def capture(event_type, payload):
            captured.append({"type": event_type, "payload": payload})
            await original_emit(event_type, payload)

        _emitter.emit = capture  # type: ignore[assignment]
        try:
            ui_api_client.post("/api/connectors/mcp-github/disable", headers=UI_HEADER)
        finally:
            _emitter.emit = original_emit  # type: ignore[assignment]

        assert any(
            e["type"] == "connector.disabled"
            and e["payload"] == {"connector_id": "mcp-github"}
            for e in captured
        )

    def test_enable_emits_sse_event(self, ui_api_client, configured_mcp):
        from gaia.ui.routers.connectors import _emitter

        captured: list[dict] = []
        original_emit = _emitter.emit

        async def capture(event_type, payload):
            captured.append({"type": event_type, "payload": payload})
            await original_emit(event_type, payload)

        _emitter.emit = capture  # type: ignore[assignment]
        try:
            ui_api_client.post("/api/connectors/mcp-github/disable", headers=UI_HEADER)
            ui_api_client.post("/api/connectors/mcp-github/enable", headers=UI_HEADER)
        finally:
            _emitter.emit = original_emit  # type: ignore[assignment]

        assert any(
            e["type"] == "connector.enabled"
            and e["payload"] == {"connector_id": "mcp-github"}
            for e in captured
        )


class TestEnabledFieldInSummary:
    def test_unconfigured_mcp_summary_has_enabled_true_default(
        self, ui_api_client, mcp_spec_in_registry
    ):
        """An MCP that's never been configured still reports enabled=true so
        the UI doesn't render a 'Disabled' pill on a fresh tile."""
        resp = ui_api_client.get("/api/connectors/mcp-github")
        body = resp.json()
        assert body["configured"] is False
        assert body["enabled"] is True

    def test_configured_mcp_summary_reflects_disabled_flag(
        self, ui_api_client, configured_mcp
    ):
        # Initially enabled
        resp = ui_api_client.get("/api/connectors/mcp-github")
        assert resp.json()["enabled"] is True

        # Disable, then re-fetch
        ui_api_client.post("/api/connectors/mcp-github/disable", headers=UI_HEADER)
        resp = ui_api_client.get("/api/connectors/mcp-github")
        assert resp.json()["enabled"] is False

    def test_oauth_summary_always_reports_enabled_true(self, ui_api_client):
        resp = ui_api_client.get("/api/connectors/google")
        assert resp.json()["enabled"] is True


# ---------------------------------------------------------------------------
# Activations endpoints (issue #1005)
# ---------------------------------------------------------------------------


class TestActivationsCsrf:
    def test_put_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.put(
            "/api/connectors/mcp-test/activations/builtin:chat",
            json={"scopes": ["use"]},
        )
        assert resp.status_code == 403

    def test_delete_without_header_is_403(self, ui_api_client):
        resp = ui_api_client.delete(
            "/api/connectors/mcp-test/activations/builtin:chat",
        )
        assert resp.status_code == 403


class TestActivationsEndpoints:
    def test_get_activations_returns_activations_key(self, ui_api_client):
        resp = ui_api_client.get("/api/connectors/mcp-test/activations")
        assert resp.status_code == 200
        assert resp.json() == {"activations": {}}

    def test_put_activation_with_existing_grant_succeeds(self, ui_api_client):
        # Grant first, then activate (the explicit two-step path).
        ui_api_client.put(
            "/api/connectors/mcp-test/grants/builtin:chat",
            json={"scopes": ["use"]},
            headers=UI_HEADER,
        )
        resp = ui_api_client.put(
            "/api/connectors/mcp-test/activations/builtin:chat",
            json={},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "connector_id": "mcp-test",
            "agent_id": "builtin:chat",
            "active": True,
            "auto_granted": False,
        }
        # GET reflects the new active state.
        listing = ui_api_client.get("/api/connectors/mcp-test/activations").json()
        assert listing == {"activations": {"builtin:chat": True}}

    def test_put_activation_with_no_grant_and_scopes_auto_grants(self, ui_api_client):
        resp = ui_api_client.put(
            "/api/connectors/mcp-test/activations/builtin:chat",
            json={"scopes": ["use"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["auto_granted"] is True
        assert body["active"] is True
        # Grant landed too.
        grants = ui_api_client.get("/api/connectors/mcp-test/grants").json()
        assert grants == {"grants": {"builtin:chat": ["use"]}}

    def test_put_activation_auto_grant_cannot_exceed_the_ceiling(self, ui_api_client):
        """This route is the OTHER unceilinged ledger write (#915).

        ``body.scopes`` went from the request straight into ``grant_agent``,
        so activating an agent could mint a grant for a scope the connector
        never advertised — the same hole as ``put_grant``, reached through the
        activation door. ``mcp-test`` declares no ``available_scopes``, so its
        ceiling is the implicit ``("use",)`` and ``read`` is outside it.

        This test previously asserted the write SUCCEEDED, pinning the
        vulnerable behaviour.
        """
        resp = ui_api_client.put(
            "/api/connectors/mcp-test/activations/builtin:chat",
            json={"scopes": ["use", "read"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"]["error"] == "scope_not_allowed"

        # Neither ledger was touched — no grant, and no activation either.
        grants = ui_api_client.get("/api/connectors/mcp-test/grants").json()
        assert grants == {"grants": {}}
        activations = ui_api_client.get("/api/connectors/mcp-test/activations").json()
        assert activations == {"activations": {}}

    def test_put_activation_with_no_grant_and_no_scopes_is_400(self, ui_api_client):
        resp = ui_api_client.put(
            "/api/connectors/mcp-test/activations/builtin:chat",
            json={},
            headers=UI_HEADER,
        )
        assert resp.status_code == 400
        detail = resp.json().get("detail", "")
        assert "mcp-test" in detail
        assert "builtin:chat" in detail

    def test_delete_activation_succeeds_idempotently(self, ui_api_client):
        # No prior activation — delete is still 204 (idempotent).
        resp = ui_api_client.delete(
            "/api/connectors/mcp-test/activations/builtin:chat",
            headers=UI_HEADER,
        )
        assert resp.status_code == 204

    def test_delete_activation_preserves_grant(self, ui_api_client):
        ui_api_client.put(
            "/api/connectors/mcp-test/grants/builtin:chat",
            json={"scopes": ["use"]},
            headers=UI_HEADER,
        )
        ui_api_client.put(
            "/api/connectors/mcp-test/activations/builtin:chat",
            json={},
            headers=UI_HEADER,
        )
        resp = ui_api_client.delete(
            "/api/connectors/mcp-test/activations/builtin:chat",
            headers=UI_HEADER,
        )
        assert resp.status_code == 204
        # Activation turned off, grant survives — re-activate must be one click.
        grants = ui_api_client.get("/api/connectors/mcp-test/grants").json()
        assert grants == {"grants": {"builtin:chat": ["use"]}}
        listing = ui_api_client.get("/api/connectors/mcp-test/activations").json()
        assert listing == {"activations": {"builtin:chat": False}}

    def test_connector_summary_exposes_activations(self, ui_api_client):
        ui_api_client.put(
            "/api/connectors/mcp-test/activations/builtin:chat",
            json={"scopes": ["use"]},
            headers=UI_HEADER,
        )
        resp = ui_api_client.get("/api/connectors/mcp-test")
        assert resp.status_code == 200
        assert resp.json()["activations"] == {"builtin:chat": True}


class TestActivationsRejectNonMcpServer:
    """#1005 follow-up — activations gate MCP tool visibility only.

    The router must reject PUT/DELETE for OAuth connectors so we don't
    expose a UI switch that silently does nothing. CSRF still wins over
    type-check (a 403 before a 400 is the safe ordering — type checks
    leak catalog membership; CSRF doesn't).
    """

    def test_put_on_oauth_connector_is_400(self, ui_api_client):
        resp = ui_api_client.put(
            "/api/connectors/google/activations/builtin:chat",
            json={"scopes": ["openid"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 400
        detail = resp.json().get("detail", "")
        assert "MCP-server" in detail
        assert "google" in detail
        # And nothing was written to the ledger.
        listing = ui_api_client.get("/api/connectors/google/activations").json()
        assert listing == {"activations": {}}

    def test_delete_on_oauth_connector_is_400(self, ui_api_client):
        resp = ui_api_client.delete(
            "/api/connectors/google/activations/builtin:chat",
            headers=UI_HEADER,
        )
        assert resp.status_code == 400
        assert "MCP-server" in resp.json().get("detail", "")

    def test_put_on_unknown_connector_is_404(self, ui_api_client):
        resp = ui_api_client.put(
            "/api/connectors/does-not-exist/activations/builtin:chat",
            json={"scopes": ["use"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 404
        assert "does-not-exist" in resp.json().get("detail", "")

    def test_delete_on_unknown_connector_is_404(self, ui_api_client):
        resp = ui_api_client.delete(
            "/api/connectors/does-not-exist/activations/builtin:chat",
            headers=UI_HEADER,
        )
        assert resp.status_code == 404

    def test_csrf_takes_precedence_over_type_check_put(self, ui_api_client):
        # Missing X-Gaia-UI header on an OAuth connector still returns 403,
        # not 400 — never leak catalog membership / spec metadata to an
        # unauthenticated caller.
        resp = ui_api_client.put(
            "/api/connectors/google/activations/builtin:chat",
            json={"scopes": ["openid"]},
        )
        assert resp.status_code == 403

    def test_namespaced_agent_id_with_colon_is_routed_correctly(self, ui_api_client):
        # The agent_id path parameter uses ``:path`` so colons in namespaced
        # ids (``builtin:chat``, ``custom:abc:chat``) survive routing.
        resp = ui_api_client.put(
            "/api/connectors/mcp-test/activations/custom:deadbeef:chat",
            json={"scopes": ["use"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["agent_id"] == "custom:deadbeef:chat"


# ---------------------------------------------------------------------------
# MCP servers the user added to mcp_servers.json themselves (#8668)
# ---------------------------------------------------------------------------

FLAGSHIP = "installed:gaia"


@pytest.fixture
def custom_server(tmp_path):
    """A hand-written ``toy`` entry beside a catalog one, in the test's GAIA home."""
    import json

    gaia_dir = tmp_path / ".gaia"
    gaia_dir.mkdir(parents=True, exist_ok=True)
    (gaia_dir / "mcp_servers.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "toy": {"command": "python", "args": ["toy.py"]},
                    "mcp-test": {"command": "true", "args": []},
                }
            }
        ),
        encoding="utf-8",
    )


class TestUserAddedMcpServers:
    def _row(self, client, connector_id):
        rows = client.get("/api/connectors").json()["connectors"]
        return next((r for r in rows if r["id"] == connector_id), None)

    def test_it_is_listed_on_for_gaia(self, ui_api_client, custom_server):
        row = self._row(ui_api_client, "toy")
        assert row["type"] == "mcp_server"
        assert row["custom"] is True
        assert row["configured"] is True and row["enabled"] is True
        assert row["activations"] == {FLAGSHIP: True}
        # No setup form: the user's own entry is the whole configuration.
        assert row["mcp_env_keys"] == []

    def test_a_catalog_server_stays_opt_in(self, ui_api_client, custom_server):
        row = self._row(ui_api_client, "mcp-test")
        assert row["custom"] is False
        assert row["activations"] == {}

    def test_nothing_is_listed_without_an_entry(self, ui_api_client):
        assert self._row(ui_api_client, "toy") is None
        assert ui_api_client.get("/api/connectors/toy").status_code == 404

    def test_turning_it_off_and_on_for_gaia(self, ui_api_client, custom_server):
        url = f"/api/connectors/toy/activations/{FLAGSHIP}"
        assert ui_api_client.delete(url, headers=UI_HEADER).status_code == 204
        assert self._row(ui_api_client, "toy")["activations"] == {FLAGSHIP: False}
        listing = ui_api_client.get("/api/connectors/toy/activations").json()
        assert listing == {"activations": {FLAGSHIP: False}}

        # No grant and no scopes: GAIA holds no credential for it to grant.
        resp = ui_api_client.put(url, json={}, headers=UI_HEADER)
        assert resp.status_code == 200, resp.text
        assert resp.json()["auto_granted"] is False
        assert self._row(ui_api_client, "toy")["activations"] == {FLAGSHIP: True}
        assert ui_api_client.get("/api/connectors/toy/grants").json() == {"grants": {}}

    def test_another_agent_is_not_on_by_default(self, ui_api_client, custom_server):
        listing = ui_api_client.get("/api/connectors/toy/activations").json()
        assert "custom:abc:inbox" not in listing["activations"]

    def test_the_server_switch_edits_only_its_entry(
        self, ui_api_client, custom_server, tmp_path
    ):
        import json

        resp = ui_api_client.post("/api/connectors/toy/disable", headers=UI_HEADER)
        assert resp.status_code == 200, resp.text
        assert resp.json()["enabled"] is False
        saved = json.loads((tmp_path / ".gaia" / "mcp_servers.json").read_text())
        assert saved["mcpServers"]["toy"] == {
            "command": "python",
            "args": ["toy.py"],
            "disabled": True,
        }
        resp = ui_api_client.post("/api/connectors/toy/enable", headers=UI_HEADER)
        assert resp.json()["enabled"] is True

    def test_an_unknown_server_cannot_be_activated(self, ui_api_client, custom_server):
        resp = ui_api_client.put(
            f"/api/connectors/nope/activations/{FLAGSHIP}",
            json={"scopes": ["use"]},
            headers=UI_HEADER,
        )
        assert resp.status_code == 404
