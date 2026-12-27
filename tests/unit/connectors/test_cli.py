# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
T-CLI: ``gaia connectors`` subcommand tests.

Covers the thin wrappers in ``src/gaia/connectors/cli.py`` that delegate
to ``gaia.connectors.api``. The actual flow / token / grant logic is
tested elsewhere; these tests verify wiring + output shape + exit codes.
"""

from __future__ import annotations

import json

import pytest

from gaia.connectors import cli as connections_cli
from gaia.connectors.providers import _registry

pytestmark = pytest.mark.allow_network


@pytest.fixture(autouse=True)
def fake_home(tmp_path, monkeypatch):
    """Isolated grants/mcp_servers dirs per test."""
    monkeypatch.setattr("gaia.connectors.grants.Path.home", lambda: tmp_path)
    monkeypatch.setattr("gaia.connectors.activations.Path.home", lambda: tmp_path)
    monkeypatch.setattr("gaia.connectors.mcp_server.Path.home", lambda: tmp_path)
    monkeypatch.setenv("GAIA_GOOGLE_CLIENT_ID", "test.apps.example")
    _registry.clear()
    yield


def _seed_google(account_email: str) -> None:
    """Helper: write a Google keyring blob (the source of truth for
    ``configured`` after the state.json removal)."""
    from gaia.connectors.providers import get as get_provider
    from gaia.connectors.store import save_connection

    save_connection(
        provider="google",
        account_email=account_email,
        refresh_token="seed",
        scopes=["s"],
        client_id_hash=get_provider("google").client_id_hash,
    )


def _run(*argv) -> tuple[int, str, str]:
    import sys
    from io import StringIO

    out = StringIO()
    err = StringIO()
    saved_out, saved_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        rc = connections_cli.main(list(argv))
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else 1
    finally:
        sys.stdout, sys.stderr = saved_out, saved_err
    return rc, out.getvalue(), err.getvalue()


class TestConnectUnknownConnector:
    """A connector name `connect` can't use is a one-line refusal, not a traceback."""

    @pytest.mark.parametrize("extra", [[], ["--device"], ["--grant-agent", "email"]])
    def test_a_misspelt_connector_names_the_ones_that_exist(self, extra):
        rc, out, err = _run("connectors", "connect", "gogle", *extra)

        assert rc == 1
        assert out == ""
        assert err == (
            "Unknown connector 'gogle'. Known: google, microsoft, microsoft_work.\n"
        )

    def test_a_connector_that_is_not_oauth_says_so(self):
        rc, _out, err = _run("connectors", "connect", "mcp-git")

        assert rc == 1
        assert "'mcp-git' is not an OAuth connector" in err
        assert "google, microsoft, microsoft_work" in err
        assert "Traceback" not in err


class TestConnectSelfDocuments:
    """`gaia connectors connect google` with no client credentials must be
    self-documenting for a headless user (#2347) — the console setup steps and
    the exact commands, not a UI-only dead end."""

    def test_connect_without_client_creds_prints_setup_guide(self, monkeypatch):
        monkeypatch.delenv("GAIA_GOOGLE_CLIENT_ID", raising=False)
        monkeypatch.delenv("GAIA_GOOGLE_CLIENT_SECRET", raising=False)
        # Ensure no keyring-stored client creds resolve either.
        monkeypatch.setattr(
            "gaia.connectors.store.peek_provider_credentials", lambda pid: None
        )
        _registry.clear()

        rc, _out, err = _run("connectors", "connect", "google")

        assert rc == 3  # ConfigurationError exit code
        assert "not configured" in err
        assert "console.cloud.google.com" in err  # console steps
        assert "gaia connectors configure google --client-id" in err  # exact command
        # connect authorizes scopes and grants the agent in one flow (#2347).
        assert "gaia connectors connect google --scopes" in err
        assert "--grant-agent installed:gaia" in err
        assert "gmail.readonly" in err  # copy-paste example has real scopes
        assert "amd-gaia.ai/docs/connectors/google" in err


class TestConnectGrantAgent:
    """`gaia connectors connect --grant-agent` folds connect + grant into one
    flow so the scopes can never drift (#2347 UX)."""

    @staticmethod
    def _install_fake_agent_registry(
        monkeypatch, declared_scopes, connector_id="google"
    ):
        """Stand in for `AgentRegistry() -> .discover() -> register_installed_
        sidecars()` (#2603) with a fake that resolves ``installed:email`` to
        *declared_scopes* for *connector_id*, without importing gaia_agent_email
        or touching disk."""
        from dataclasses import dataclass, field
        from typing import List

        from gaia.connectors.providers.base import ConnectorRequirement

        @dataclass
        class FakeReg:
            namespaced_agent_id: str
            required_connections: List[ConnectorRequirement] = field(
                default_factory=list
            )

        class FakeAgentRegistry:
            def __init__(self, *_a, **_k):
                cr = ConnectorRequirement(
                    connector_id=connector_id, scopes=declared_scopes
                )
                self._regs = [
                    FakeReg(
                        namespaced_agent_id="installed:email",
                        required_connections=[cr],
                    )
                ]

            def discover(self):
                pass

            def list(self):
                return self._regs

        monkeypatch.setattr("gaia.agents.registry.AgentRegistry", FakeAgentRegistry)
        monkeypatch.setattr(
            "gaia.hub.installer.register_installed_sidecars",
            lambda registry: None,
        )

    def test_grant_agent_without_scopes_derives_declared_scopes(self, monkeypatch):
        declared = [
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/gmail.send",
        ]
        self._install_fake_agent_registry(monkeypatch, declared)

        captured = {}

        async def _fake_start(connector_id, *, scopes, grant_agents=None, **_account):
            captured["connector_id"] = connector_id
            captured["scopes"] = list(scopes)
            captured["grant_agents"] = grant_agents
            return {
                "flow_id": "F1",
                "authorization_url": "https://auth.example",
                "callback_port": 8085,
            }

        async def _fake_complete(flow_id):
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_authorization", _fake_start)
        monkeypatch.setattr(
            "gaia.connectors.api.complete_authorization", _fake_complete
        )
        rc, _out, err = _run(
            "connectors", "connect", "google", "--grant-agent", "installed:email"
        )
        assert rc == 0, err

        # The grant is exactly the agent's declared scopes — sorted, no `openid`.
        assert captured["grant_agents"] == {
            "installed:email": [
                "https://www.googleapis.com/auth/gmail.modify",
                "https://www.googleapis.com/auth/gmail.send",
            ]
        }
        # The authorize set is the UNION with the provider's default_scopes
        # (AC3/C3 regression guard) — `openid` must not be silently dropped,
        # and the derived/declared scopes must still be requested too.
        assert "openid" in captured["scopes"]
        assert "https://www.googleapis.com/auth/gmail.modify" in captured["scopes"]
        assert "https://www.googleapis.com/auth/gmail.send" in captured["scopes"]

    def test_grant_agent_passes_grant_agents_to_the_flow(self, monkeypatch):
        captured = {}

        async def _fake_start(connector_id, *, scopes, grant_agents=None, **_account):
            captured["connector_id"] = connector_id
            captured["scopes"] = list(scopes)
            captured["grant_agents"] = grant_agents
            return {
                "flow_id": "F1",
                "authorization_url": "https://auth.example",
                "callback_port": 8085,
            }

        async def _fake_complete(flow_id):
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_authorization", _fake_start)
        monkeypatch.setattr(
            "gaia.connectors.api.complete_authorization", _fake_complete
        )
        monkeypatch.setattr(
            "gaia.connectors.grants.list_agent_grants",
            lambda _connector_id: {
                "installed:email": ["https://www.googleapis.com/auth/gmail.modify"]
            },
        )

        # --scopes is explicit here, so resolve_declared_scopes must never run.
        def _must_not_run(*_a, **_k):
            raise AssertionError(
                "resolve_declared_scopes must not run when --scopes is given"
            )

        monkeypatch.setattr(
            "gaia.connectors.api.resolve_declared_scopes", _must_not_run
        )

        rc, out, _err = _run(
            "connectors",
            "connect",
            "google",
            "--scopes",
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/gmail.send",
            "--grant-agent",
            "installed:email",
        )
        assert rc == 0
        # The grant rides the SAME scopes as the connect — no drift possible.
        assert captured["grant_agents"] == {
            "installed:email": [
                "https://www.googleapis.com/auth/gmail.modify",
                "https://www.googleapis.com/auth/gmail.send",
            ]
        }
        assert "Connected as alice@example.com" in out
        assert "granted google → installed:email" in out
        assert "gmail.modify" in out
        assert "gmail.send" not in out

    @pytest.mark.allow_network
    def test_explicit_scope_outside_catalog_is_rejected_by_the_flow(self):
        bogus_scope = "https://www.googleapis.com/auth/not-in-catalog"

        rc, _out, err = _run("connectors", "connect", "google", "--scopes", bogus_scope)

        assert rc == 5
        assert bogus_scope in err

    def test_device_grant_matches_browser_scope_and_grant_contract(self, monkeypatch):
        declared = [
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/gmail.send",
        ]
        self._install_fake_agent_registry(monkeypatch, declared)

        captured = {}

        async def _fake_start(connector_id, *, scopes, **_account):
            captured["start_connector_id"] = connector_id
            captured["start_scopes"] = list(scopes)
            return {
                "message": "Go to https://auth.example and enter CODE",
                "device_code": "device-code",
                "user_code": "CODE",
                "verification_uri": "https://auth.example",
                "scopes": list(scopes),
                "interval": 1,
                "expires_in": 900,
                "intent": None,
            }

        async def _fake_poll(
            connector_id,
            device_code,
            *,
            scopes,
            interval,
            expires_in,
            grant_agents=None,
            intent=None,
        ):
            captured["poll_connector_id"] = connector_id
            captured["device_code"] = device_code
            captured["poll_scopes"] = list(scopes)
            captured["grant_agents"] = grant_agents
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_device_flow", _fake_start)
        monkeypatch.setattr("gaia.connectors.api.poll_device_flow", _fake_poll)

        rc, out, err = _run(
            "connectors",
            "connect",
            "google",
            "--device",
            "--grant-agent",
            "installed:email",
        )
        assert rc == 0, err

        expected_grant = {"installed:email": declared}
        expected_scopes = sorted(
            set(declared) | {"openid", "https://www.googleapis.com/auth/userinfo.email"}
        )
        assert captured["start_scopes"] == expected_scopes
        assert captured["poll_scopes"] == expected_scopes
        assert captured["grant_agents"] == expected_grant
        assert "Requesting access to google:" in out
        assert "Connected as alice@example.com" in out
        assert "granted google → installed:email" in out

    def test_device_grant_message_reflects_narrowed_ledger_not_request(
        self, monkeypatch
    ):
        """The device path must read the grant ledger back like the browser
        path does (#3266) — a provider can grant fewer scopes than requested,
        and the success message must never claim a scope that isn't in the
        ledger."""
        monkeypatch.setenv("GAIA_MICROSOFT_CLIENT_ID", "test-client-id")
        requested = [
            "https://graph.microsoft.com/Mail.Read",
            "https://graph.microsoft.com/Mail.Send",
        ]
        self._install_fake_agent_registry(
            monkeypatch, requested, connector_id="microsoft"
        )

        async def _fake_start(connector_id, *, scopes, **_account):
            return {
                "message": "Go to https://microsoft.example and enter CODE",
                "device_code": "device-code",
                "user_code": "CODE",
                "verification_uri": "https://microsoft.example",
                "scopes": list(scopes),
                "interval": 1,
                "expires_in": 900,
                "intent": None,
            }

        async def _fake_poll(
            connector_id,
            device_code,
            *,
            scopes,
            interval,
            expires_in,
            grant_agents=None,
            intent=None,
        ):
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_device_flow", _fake_start)
        monkeypatch.setattr("gaia.connectors.api.poll_device_flow", _fake_poll)
        # The provider narrowed the grant to Mail.Read only — the ledger, not
        # the request, is what the message must report.
        monkeypatch.setattr(
            "gaia.connectors.grants.list_agent_grants",
            lambda _connector_id: {
                "installed:email": ["https://graph.microsoft.com/Mail.Read"]
            },
        )

        rc, out, err = _run(
            "connectors",
            "connect",
            "microsoft",
            "--device",
            "--grant-agent",
            "installed:email",
        )
        assert rc == 0, err
        assert "Connected as alice@example.com" in out
        assert "granted microsoft → installed:email" in out
        assert "Mail.Read" in out
        assert "Mail.Send" not in out

    @pytest.mark.allow_network  # asyncio's Windows event loop uses a local socketpair
    def test_device_connect_describes_microsoft_graph_scopes(self, monkeypatch):
        async def _fake_start(connector_id, *, scopes, **_account):
            assert connector_id == "microsoft"
            return {
                "message": "Go to https://microsoft.example and enter CODE",
                "device_code": "device-code",
                "user_code": "CODE",
                "verification_uri": "https://microsoft.example",
                "scopes": list(scopes),
                "interval": 1,
                "expires_in": 900,
                "intent": None,
            }

        async def _fake_poll(
            connector_id,
            device_code,
            *,
            scopes,
            interval,
            expires_in,
            grant_agents=None,
            intent=None,
        ):
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_device_flow", _fake_start)
        monkeypatch.setattr("gaia.connectors.api.poll_device_flow", _fake_poll)

        graph_scope = "https://graph.microsoft.com/Mail.Read"
        rc, out, err = _run(
            "connectors",
            "connect",
            "microsoft",
            "--device",
            "--scopes",
            graph_scope,
        )

        assert rc == 0, err
        assert "Requesting access to microsoft:" in out
        assert "Read your email" in out
        assert graph_scope not in out
        assert "Connected as alice@example.com" in out

    def test_plain_connect_passes_no_grant_agents(self, monkeypatch):
        captured = {}

        async def _fake_start(connector_id, *, scopes, grant_agents=None, **_account):
            captured["grant_agents"] = grant_agents
            return {
                "flow_id": "F1",
                "authorization_url": "https://auth.example",
                "callback_port": 8085,
            }

        async def _fake_complete(flow_id):
            return {"account_email": "bob@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_authorization", _fake_start)
        monkeypatch.setattr(
            "gaia.connectors.api.complete_authorization", _fake_complete
        )

        rc, _out, _err = _run("connectors", "connect", "google", "--scopes", "s1")
        assert rc == 0
        assert captured["grant_agents"] is None

    def test_bare_connect_with_existing_grant_derives_declared_union(self, monkeypatch):
        """AC-8 (#2730): the command GAIA's own error text tells a user to
        run — `gaia connectors connect google` with NO flags — must not
        silently narrow an existing grant to identity-only scopes. With
        installed:email already granted, it authorizes
        declared ∪ default_scopes (7 scopes for google)."""
        TestConnectGrantAgent._install_fake_agent_registry(
            monkeypatch,
            [
                "https://www.googleapis.com/auth/gmail.modify",
                "https://www.googleapis.com/auth/gmail.send",
                "https://www.googleapis.com/auth/calendar.events",
                "https://www.googleapis.com/auth/calendar.readonly",
            ],
        )
        from gaia.connectors.grants import grant_agent
        from gaia.connectors.store import save_connection

        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="rt",
            scopes=["https://www.googleapis.com/auth/gmail.modify"],
            client_id_hash="h",
        )
        grant_agent(
            "google",
            "installed:email",
            ["https://www.googleapis.com/auth/gmail.modify"],
        )

        captured = {}

        async def _fake_start(connector_id, *, scopes, grant_agents=None, **_account):
            captured["scopes"] = sorted(scopes)
            captured["grant_agents"] = grant_agents
            return {
                "flow_id": "F1",
                "authorization_url": "https://auth.example",
                "callback_port": 8085,
            }

        async def _fake_complete(flow_id):
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_authorization", _fake_start)
        monkeypatch.setattr(
            "gaia.connectors.api.complete_authorization", _fake_complete
        )

        rc, _out, err = _run("connectors", "connect", "google")
        assert rc == 0, err
        assert captured["scopes"] == sorted(
            {
                "openid",
                "https://www.googleapis.com/auth/userinfo.email",
                "https://www.googleapis.com/auth/gmail.modify",
                "https://www.googleapis.com/auth/gmail.send",
                "https://www.googleapis.com/auth/calendar.events",
                "https://www.googleapis.com/auth/calendar.readonly",
            }
        )
        assert len(captured["scopes"]) == 6
        # Bare connect never grants — it only authorizes.
        assert captured["grant_agents"] is None

    def test_bare_connect_with_no_grants_defers_to_start_authorization(
        self, monkeypatch
    ):
        """No agent holds a grant for this connector, so the CLI has nothing
        to derive a scope union from. It must NOT guess a narrower list
        itself — it sends nothing and lets `start_authorization`'s own D0
        guard decide (raise on an existing connection, or fall back to
        default_scopes for a genuine first-time connect)."""
        captured = {}

        async def _fake_start(connector_id, *, scopes, grant_agents=None, **_account):
            captured["scopes"] = list(scopes)
            return {
                "flow_id": "F1",
                "authorization_url": "https://auth.example",
                "callback_port": 8085,
            }

        async def _fake_complete(flow_id):
            return {"account_email": "bob@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_authorization", _fake_start)
        monkeypatch.setattr(
            "gaia.connectors.api.complete_authorization", _fake_complete
        )

        rc, _out, err = _run("connectors", "connect", "google")
        assert rc == 0, err
        assert captured["scopes"] == []


NEVER_CONFIGURED = "never configured"
NOT_CONNECTED = "configured, not connected"
CONNECTED = "connected"


class _RevokeEndpoint:
    """Stands in for the provider's revoke endpoint and records each request."""

    def __init__(self):
        self.posts = []

    def client(self, **_kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def post(self, url, data=None):
        from types import SimpleNamespace

        self.posts.append((url, data))
        return SimpleNamespace(status_code=200)


class TestStartingStates:
    """Each command that reads connector state, from each state a user can be in.

    #8792: ``disconnect`` was only ever run with an OAuth client configured,
    so a fresh install got the client-setup walkthrough instead of "nothing
    stored".
    """

    @pytest.fixture(params=[NEVER_CONFIGURED, NOT_CONNECTED, CONNECTED])
    def state(self, request, monkeypatch):
        if request.param == NEVER_CONFIGURED:
            monkeypatch.delenv("GAIA_GOOGLE_CLIENT_ID")
            monkeypatch.delenv("GAIA_GOOGLE_CLIENT_SECRET", raising=False)
        elif request.param == CONNECTED:
            _seed_google("alice@example.com")
        return request.param

    @pytest.fixture
    def revoke_endpoint(self, monkeypatch):
        from gaia.connectors import flow

        endpoint = _RevokeEndpoint()
        monkeypatch.setattr(flow.httpx, "AsyncClient", endpoint.client)
        return endpoint

    @staticmethod
    def _google_row(listing: str) -> str:
        (row,) = [line for line in listing.splitlines() if line.startswith("google ")]
        return row.split("]", 1)[1].strip()

    @pytest.mark.parametrize("command", ["list", "status"])
    def test_the_listing_says_whether_google_is_connected(self, state, command):
        rc, out, err = _run("connectors", command)

        assert (rc, err) == (0, "")
        expected = (
            "configured (alice@example.com)" if state == CONNECTED else "not configured"
        )
        assert self._google_row(out) == expected

    def test_the_json_listing_matches_and_holds_no_token(self, state):
        rc, out, _err = _run("connectors", "list", "--json")

        assert rc == 0
        (google,) = [row for row in json.loads(out) if row["id"] == "google"]
        assert google["configured"] is (state == CONNECTED)
        assert [account["email"] for account in google["accounts"]] == (
            ["alice@example.com"] if state == CONNECTED else []
        )
        assert "seed" not in out

    def test_disconnect_says_what_it_did(self, state, revoke_endpoint):
        from gaia.connectors.providers import get as get_provider

        revoke_url = get_provider("google").revoke_url if state == CONNECTED else None

        rc, out, err = _run("connectors", "disconnect", "google")

        assert (rc, err) == (0, "")
        nothing = (
            "Nothing stored for google; there was nothing to disconnect or revoke.\n"
        )
        if state == CONNECTED:
            assert out == "Disconnected google (provider access revoked).\n"
            assert revoke_endpoint.posts == [(revoke_url, {"token": "seed"})]
        else:
            assert out == nothing
            assert revoke_endpoint.posts == []

        _rc, listing, _err = _run("connectors", "list")
        assert self._google_row(listing) == "not configured"
        # A second disconnect has nothing left to remove, whatever came first.
        assert _run("connectors", "disconnect", "google") == (0, nothing, "")
        assert len(revoke_endpoint.posts) == (state == CONNECTED)

    # The connected check asks the provider for a token, so it is not run here.
    @pytest.mark.parametrize(
        "state, reason, next_step",
        [
            (
                NEVER_CONFIGURED,
                "Google OAuth client is not configured",
                "gaia connectors configure google --client-id",
            ),
            (NOT_CONNECTED, "No google connection.", "gaia connectors connect google"),
        ],
        indirect=["state"],
    )
    def test_the_health_check_fails_with_the_step_that_state_needs(
        self, state, reason, next_step
    ):
        rc, out, _err = _run("connectors", "test", "google")

        assert rc == 1
        assert out.startswith(f"google: FAIL  {reason}")
        assert next_step in out
        if state == NOT_CONNECTED:
            assert "OAuth client is not configured" not in out

    def test_grants_are_empty_until_one_is_given(self, state):
        assert _run("connectors", "grants", "list", "google") == (
            0,
            "No grants for google.\n",
            "",
        )


class TestStatus:
    def test_status_json(self):
        sentinel_token = "TOKEN-MUST-NOT-LEAK-12345"
        rc, out, _err = _run("connectors", "status", "--json")
        assert rc == 0
        rows = json.loads(out)
        assert any(row["id"] == "google" for row in rows)
        # Credentials must not appear in the output.
        assert sentinel_token not in out
        assert "refresh_token" not in out


class TestGrants:
    def test_grants_grant_then_list(self):
        from gaia.connectors.store import save_connection

        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="rt",
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            client_id_hash="h",
        )
        rc, _out, _err = _run(
            "connectors",
            "grants",
            "grant",
            "google",
            "builtin:chat",
            "--scopes",
            "https://www.googleapis.com/auth/gmail.readonly",
        )
        assert rc == 0

        rc2, out2, _err2 = _run("connectors", "grants", "list", "google")
        assert rc2 == 0
        assert "builtin:chat" in out2
        assert "https://www.googleapis.com/auth/gmail.readonly" in out2

    def test_grants_grant_without_connection_fails_loudly(self):
        from gaia.connectors.grants import list_agent_grants

        rc, _out, err = _run(
            "connectors",
            "grants",
            "grant",
            "google",
            "installed:gaia",
            "--scopes",
            "https://www.googleapis.com/auth/gmail.readonly",
        )
        assert rc == 4
        assert "No google connection" in err
        assert list_agent_grants("google") == {}

    def test_grants_grant_exceeding_connection_scopes_fails_loudly(self):
        from gaia.connectors.grants import list_agent_grants
        from gaia.connectors.store import save_connection

        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="rt",
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            client_id_hash="h",
        )
        rc, _out, err = _run(
            "connectors",
            "grants",
            "grant",
            "google",
            "installed:gaia",
            "--scopes",
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
        )
        assert rc == 4
        assert "gmail.compose" in err
        assert "gaia connectors connect google --scopes" in err
        assert list_agent_grants("google") == {}

    def test_grants_revoke(self):
        from gaia.connectors.store import save_connection

        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="rt",
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            client_id_hash="h",
        )
        _run(
            "connectors",
            "grants",
            "grant",
            "google",
            "builtin:chat",
            "--scopes",
            "https://www.googleapis.com/auth/gmail.readonly",
        )
        rc, _out, _err = _run(
            "connectors", "grants", "revoke", "google", "builtin:chat"
        )
        assert rc == 0
        rc2, out2, _err2 = _run("connectors", "grants", "list", "google")
        assert "No grants" in out2 or "builtin:chat" not in out2

    def test_grants_list_empty_default_provider(self):
        rc, out, _err = _run("connectors", "grants", "list")
        assert rc == 0
        assert "No grants" in out

    def test_grants_help_names_the_live_agent_id(self):
        rc, out, _err = _run("connectors", "grants", "grant", "--help")

        assert rc == 0
        assert "installed:gaia" in out
        assert "builtin:chat" not in out


class TestConfigure:
    """``gaia connectors configure google --client-id … --client-secret …`` (#1084).

    The flags persist the OAuth *client* credentials to the same keyring slot the
    Google provider resolves from (``store.peek_provider_credentials("google")``),
    completing OAuth config WITHOUT the Agent UI and WITHOUT any live OAuth/network
    step. The actual browser login stays a separate ``gaia connectors connect``.
    """

    def test_client_id_secret_persist_to_provider_store(self, monkeypatch):
        # No env creds — the persisted keyring blob must be the sole source the
        # provider reads from afterward.
        monkeypatch.delenv("GAIA_GOOGLE_CLIENT_ID", raising=False)
        monkeypatch.delenv("GAIA_GOOGLE_CLIENT_SECRET", raising=False)

        rc, out, _err = _run(
            "connectors",
            "configure",
            "google",
            "--client-id",
            "cli-id.apps.googleusercontent.com",
            "--client-secret",
            "GOCSPX-cli",
        )
        assert rc == 0
        assert "Configured google" in out

        # Landed in the exact store the provider resolves from.
        from gaia.connectors.store import peek_provider_credentials

        creds = peek_provider_credentials("google")
        assert creds == {
            "client_id": "cli-id.apps.googleusercontent.com",
            "client_secret": "GOCSPX-cli",
        }

        # And the provider actually picks them up on next construction.
        from gaia.connectors.providers import get as get_provider

        prov = get_provider("google")
        assert prov.client_id == "cli-id.apps.googleusercontent.com"
        assert prov.client_secret == "GOCSPX-cli"

    def test_client_id_secret_does_not_start_oauth_flow(self, monkeypatch):
        # AC: no live OAuth/network. The credential-persist path must NOT invoke
        # the PKCE flow starter (which opens a browser + loopback server).
        monkeypatch.delenv("GAIA_GOOGLE_CLIENT_ID", raising=False)
        called = {"start": False}

        def _boom(*_a, **_k):
            called["start"] = True
            raise AssertionError("start_authorization must not run on configure")

        monkeypatch.setattr("gaia.connectors.flow.start_authorization", _boom)

        rc, _out, _err = _run(
            "connectors",
            "configure",
            "google",
            "--client-id",
            "id.apps.googleusercontent.com",
            "--client-secret",
            "GOCSPX-x",
        )
        assert rc == 0
        assert called["start"] is False

    def test_secret_not_echoed_to_stdout(self, monkeypatch):
        monkeypatch.delenv("GAIA_GOOGLE_CLIENT_ID", raising=False)
        rc, out, _err = _run(
            "connectors",
            "configure",
            "google",
            "--client-id",
            "id.apps.googleusercontent.com",
            "--client-secret",
            "GOCSPX-super-secret",
        )
        assert rc == 0
        assert "GOCSPX-super-secret" not in out

    def test_client_id_without_secret_is_usage_error(self):
        rc, _out, err = _run(
            "connectors",
            "configure",
            "google",
            "--client-id",
            "id.apps.googleusercontent.com",
        )
        assert rc == 2
        assert "client-secret" in err

    def test_client_secret_without_id_is_usage_error(self):
        rc, _out, err = _run(
            "connectors",
            "configure",
            "google",
            "--client-secret",
            "GOCSPX-x",
        )
        assert rc == 2
        assert "client-id" in err

    def test_keyring_failure_surfaces_as_connectors_error(self, monkeypatch):
        # Fail-loudly: a keyring write failure must propagate as a
        # ConnectorsError (exit 5), never a silent success.
        from gaia.connectors.errors import ConnectorsError

        def _boom(*_a, **_k):
            raise ConnectorsError("Keyring set_password failed: backend locked")

        monkeypatch.setattr("gaia.connectors.store.save_provider_credentials", _boom)
        rc, _out, err = _run(
            "connectors",
            "configure",
            "google",
            "--client-id",
            "id.apps.googleusercontent.com",
            "--client-secret",
            "GOCSPX-x",
        )
        assert rc == 5
        assert "Connectors error" in err

    def test_unknown_connector_returns_exit_1(self):
        rc, _out, err = _run(
            "connectors",
            "configure",
            "does-not-exist",
            "--client-id",
            "id.apps.googleusercontent.com",
            "--client-secret",
            "GOCSPX-x",
        )
        assert rc == 1
        assert "unknown connector" in err

    def test_client_id_with_set_is_usage_error(self):
        rc, _out, err = _run(
            "connectors",
            "configure",
            "google",
            "--client-id",
            "id.apps.googleusercontent.com",
            "--client-secret",
            "GOCSPX-x",
            "--set",
            "FOO=bar",
        )
        assert rc == 2
        assert "--set" in err or "--json" in err

    def test_microsoft_and_microsoft_work_keep_distinct_credentials(self):
        # A1 (CRITICAL) driven through the real CLI entry point: configuring
        # BOTH Microsoft connectors must never let one clobber the other's
        # stored client id — this is the exact failure oauth_provider_ref
        # collision would produce.
        rc1, out1, _ = _run(
            "connectors",
            "configure",
            "microsoft",
            "--client-id",
            "personal-client-id",
            "--client-secret",
            "unused-secret-a",
        )
        rc2, out2, _ = _run(
            "connectors",
            "configure",
            "microsoft_work",
            "--client-id",
            "work-client-id",
            "--client-secret",
            "unused-secret-b",
        )
        assert rc1 == 0 and "Configured microsoft" in out1
        assert rc2 == 0 and "Configured microsoft_work" in out2

        from gaia.connectors.store import peek_provider_credentials

        assert peek_provider_credentials("microsoft")["client_id"] == (
            "personal-client-id"
        )
        assert peek_provider_credentials("microsoft_work")["client_id"] == (
            "work-client-id"
        )

        from gaia.connectors.providers import get as get_provider

        personal = get_provider("microsoft")
        work = get_provider("microsoft_work")
        assert personal.client_id == "personal-client-id"
        assert work.client_id == "work-client-id"
        assert personal.tenant == "consumers"
        assert work.tenant == "organizations"


class TestConfigureSecretlessPublicClient:
    """#1638: ``configure`` must not demand --client-secret for providers
    whose token endpoint rejects one (Microsoft/Entra public PKCE clients).
    Google's requirement is unchanged.
    """

    def test_configure_microsoft_without_secret_succeeds(self, monkeypatch):
        monkeypatch.delenv("GAIA_MICROSOFT_CLIENT_ID", raising=False)
        monkeypatch.delenv("GAIA_MICROSOFT_CLIENT_SECRET", raising=False)

        rc, out, _err = _run(
            "connectors",
            "configure",
            "microsoft",
            "--client-id",
            "cli-test-guid",
        )
        assert rc == 0
        assert "Configured microsoft" in out

        from gaia.connectors.store import peek_provider_credentials

        creds = peek_provider_credentials("microsoft")
        # Exact equality, not truthiness: a loose `not creds["client_secret"]`
        # check would pass for both "" and the None this fix must prevent.
        assert creds == {"client_id": "cli-test-guid", "client_secret": ""}

    def test_configure_google_without_secret_still_exits_2(self):
        rc, _out, err = _run(
            "connectors",
            "configure",
            "google",
            "--client-id",
            "id.apps.googleusercontent.com",
        )
        assert rc == 2
        assert "client-secret" in err
        assert "Google" in err or "google" in err

    def test_client_secret_without_id_still_exits_2(self):
        # Unchanged regardless of provider: --client-secret alone is a
        # usage error.
        rc, _out, err = _run(
            "connectors",
            "configure",
            "microsoft",
            "--client-secret",
            "should-not-be-sent",
        )
        assert rc == 2
        assert "client-id" in err

    def test_configure_then_provider_resolves_without_env(self, monkeypatch):
        """The actual payoff (#1638): after `configure microsoft
        --client-id`, the provider resolves the id with no env var set —
        proven at the provider-construction seam, not through `connect`
        (which mocks start_authorization and would pass either way)."""
        monkeypatch.delenv("GAIA_MICROSOFT_CLIENT_ID", raising=False)
        monkeypatch.delenv("GAIA_MICROSOFT_CLIENT_SECRET", raising=False)

        rc, _out, _err = _run(
            "connectors", "configure", "microsoft", "--client-id", "cli-test-guid"
        )
        assert rc == 0

        _registry.clear()
        from gaia.connectors.providers import get as get_provider

        assert get_provider("microsoft").client_id == "cli-test-guid"

    def test_cli_reads_the_shared_constant_not_a_copy(self, monkeypatch):
        """Structural guard: the CLI must consult
        oauth_pkce.PROVIDERS_REQUIRING_CLIENT_SECRET directly, not a copy
        of the rule, so flipping the shared constant moves both providers'
        behavior together."""
        from gaia.connectors import oauth_pkce

        monkeypatch.setattr(
            oauth_pkce, "PROVIDERS_REQUIRING_CLIENT_SECRET", frozenset({"microsoft"})
        )
        assert _run("connectors", "configure", "microsoft", "--client-id", "x")[0] == 2
        assert _run("connectors", "configure", "google", "--client-id", "y")[0] == 0

    def test_help_no_longer_implies_a_universal_secret_requirement(self):
        rc, out, _err = _run("connectors", "configure", "--help")
        assert rc == 0
        assert "requires --client-secret" not in out
        assert "google" in out.lower()


class TestDisconnect:
    def test_disconnect_forwarded_connection_reports_no_remote_revoke(self):
        # #2591 review: a forwarded connection's stored token belongs to the
        # host app, not GAIA — the CLI must say plainly that no remote
        # revoke was attempted, never the generic "no API to revoke"
        # wording (which would wrongly suggest GAIA simply can't revoke
        # anything for this provider).
        from gaia.connectors.providers import get as get_provider
        from gaia.connectors.store import save_connection

        save_connection(
            provider="google",
            account_email="alice@example.com",
            refresh_token="host-app-rt",
            scopes=["s"],
            client_id_hash=get_provider("google").client_id_hash,
            forwarded=True,
        )
        rc, out, _err = _run("connectors", "disconnect", "google")
        assert rc == 0
        assert "forwarded" in out
        assert "no API to revoke" not in out


class TestMissingSubcommand:
    def test_no_subcommand_returns_exit_2(self):
        rc, _out, _err = _run("connectors")
        assert rc == 2


class TestActivations:
    """Activations apply to MCP-server connectors only (#1005). All tests
    here use ``mcp-github`` (a real MCP catalog entry); OAuth rejection
    is covered by :class:`TestActivationsRejectOauth` below.
    """

    def test_activations_list_empty(self):
        rc, out, _err = _run("connectors", "activations", "list", "mcp-github")
        assert rc == 0
        assert "No activations" in out

    def test_activate_with_explicit_scopes_auto_grants(self):
        rc, out, _err = _run(
            "connectors",
            "activations",
            "activate",
            "mcp-github",
            "builtin:chat",
            "--scopes",
            "use",
        )
        assert rc == 0
        assert "Auto-granted" in out
        assert "Activated mcp-github for builtin:chat" in out

        # The grant landed too — visible via the grants subcommand.
        rc2, out2, _err2 = _run("connectors", "grants", "list", "mcp-github")
        assert rc2 == 0
        assert "builtin:chat" in out2
        assert "use" in out2

        # List shows the activation.
        rc3, out3, _err3 = _run("connectors", "activations", "list", "mcp-github")
        assert rc3 == 0
        assert "builtin:chat: active" in out3

    def test_activate_without_grant_or_scopes_returns_exit_3(self):
        # ConfigurationError → exit code 3 per the shared error-class table.
        rc, _out, err = _run(
            "connectors", "activations", "activate", "mcp-github", "builtin:chat"
        )
        assert rc == 3
        assert "Configuration error" in err

    def test_activate_existing_grant_no_auto_grant_message(self):
        _run(
            "connectors",
            "grants",
            "grant",
            "mcp-github",
            "builtin:chat",
            "--scopes",
            "use",
        )
        rc, out, _err = _run(
            "connectors", "activations", "activate", "mcp-github", "builtin:chat"
        )
        assert rc == 0
        assert "Auto-granted" not in out
        assert "Activated mcp-github for builtin:chat" in out

    def test_deactivate_preserves_grant(self):
        _run(
            "connectors",
            "activations",
            "activate",
            "mcp-github",
            "builtin:chat",
            "--scopes",
            "use",
        )
        rc, out, _err = _run(
            "connectors", "activations", "deactivate", "mcp-github", "builtin:chat"
        )
        assert rc == 0
        assert "Deactivated" in out

        # Grant survives.
        rc2, out2, _err2 = _run("connectors", "grants", "list", "mcp-github")
        assert "builtin:chat" in out2
        assert "use" in out2

        # No active rows.
        rc3, out3, _err3 = _run("connectors", "activations", "list", "mcp-github")
        assert "No activations" in out3 or "builtin:chat: active" not in out3

    def test_deactivate_idempotent(self):
        rc, _out, _err = _run(
            "connectors", "activations", "deactivate", "mcp-github", "builtin:chat"
        )
        assert rc == 0

    def test_activations_list_json(self):
        _run(
            "connectors",
            "activations",
            "activate",
            "mcp-github",
            "builtin:chat",
            "--scopes",
            "use",
        )
        rc, out, _err = _run(
            "connectors", "activations", "list", "mcp-github", "--json"
        )
        assert rc == 0
        listing = json.loads(out)
        assert listing == {"mcp-github": {"builtin:chat": True}}

    def test_activations_no_subcommand_returns_exit_2(self):
        rc, _out, _err = _run("connectors", "activations")
        assert rc == 2


class TestActivationsRejectOauth:
    """#1005 follow-up — activations gate MCP tool visibility only.

    OAuth connectors like ``google`` have no MCP tool surface — their
    per-agent access is controlled by grants. The CLI must reject the
    write with the standard ConfigurationError exit code (3) so users
    don't end up with a ledger entry nothing reads.
    """

    def test_activate_on_oauth_connector_returns_exit_3(self):
        rc, _out, err = _run(
            "connectors",
            "activations",
            "activate",
            "google",
            "builtin:chat",
            "--scopes",
            "openid",
        )
        assert rc == 3
        assert "MCP-server" in err

    def test_deactivate_on_oauth_connector_returns_exit_3(self):
        rc, _out, err = _run(
            "connectors", "activations", "deactivate", "google", "builtin:chat"
        )
        assert rc == 3
        assert "MCP-server" in err


class TestListShowsActivations:
    """``list --json`` carries each MCP server's per-agent activations, so a
    front-end like the TUI can show a standing activation and revoke it (#7546).
    """

    @staticmethod
    def _row(connector_id):
        rc, out, err = _run("connectors", "list", "--json")
        assert rc == 0, err
        return next(r for r in json.loads(out) if r["id"] == connector_id)

    def test_cold_state_has_no_activations(self):
        assert self._row("mcp-github")["activations"] == {}

    def test_activation_shows_and_deactivation_clears_it(self):
        _run(
            "connectors",
            "activations",
            "activate",
            "mcp-github",
            "installed:gaia",
            "--scopes",
            "use",
        )
        assert self._row("mcp-github")["activations"] == {"installed:gaia": True}
        # Another server's row must not borrow this one's activation.
        assert self._row("mcp-slack")["activations"] == {}

        _run("connectors", "activations", "deactivate", "mcp-github", "installed:gaia")
        assert self._row("mcp-github")["activations"].get("installed:gaia") is not True

    def test_oauth_rows_carry_an_empty_map(self):
        assert self._row("google")["activations"] == {}

    def test_corrupt_ledger_fails_loudly_naming_the_file(self, tmp_path):
        path = tmp_path / ".gaia" / "connectors" / "activations.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        rc, out, err = _run("connectors", "list", "--json")
        assert rc == 5
        assert out == ""
        assert "activations.json" in err


class TestConnectCallbackPort:
    def test_connect_passes_explicit_callback_port(self, monkeypatch):
        captured = {}

        async def _fake_start(connector_id, *, scopes, grant_agents=None, **kwargs):
            captured["connector_id"] = connector_id
            captured["scopes"] = list(scopes)
            captured["callback_port"] = kwargs.get("callback_port")
            return {
                "flow_id": "F1",
                "authorization_url": "https://auth.example",
                "callback_port": kwargs.get("callback_port"),
            }

        async def _fake_complete(flow_id):
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_authorization", _fake_start)
        monkeypatch.setattr(
            "gaia.connectors.api.complete_authorization", _fake_complete
        )

        rc, out, err = _run(
            "connectors", "connect", "google", "--callback-port", "8912"
        )
        assert rc == 0, err
        assert captured["callback_port"] == 8912
        assert "127.0.0.1:8912" in out
        assert "ssh -L 8912:127.0.0.1:8912 <user>@<host>" in out

    def test_connect_rejects_out_of_range_callback_port(self):
        rc, _out, err = _run("connectors", "connect", "google", "--callback-port", "0")
        assert rc == 2
        assert "Invalid --callback-port 0: port must be between 1 and 65535." in err

        rc2, _out2, err2 = _run(
            "connectors", "connect", "google", "--callback-port", "70000"
        )
        assert rc2 == 2
        assert (
            "Invalid --callback-port 70000: port must be between 1 and 65535." in err2
        )

    def test_connect_remote_ssh_session_prints_ready_forward_command(self, monkeypatch):
        monkeypatch.setenv("SSH_CONNECTION", "10.0.0.1 51234 10.0.0.2 22")
        monkeypatch.setenv("USER", "ubuntu")

        async def _fake_start(connector_id, *, scopes, grant_agents=None, **kwargs):
            return {
                "flow_id": "F1",
                "authorization_url": "https://auth.example",
                "callback_port": 8085,
            }

        async def _fake_complete(flow_id):
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_authorization", _fake_start)
        monkeypatch.setattr(
            "gaia.connectors.api.complete_authorization", _fake_complete
        )

        rc, out, err = _run(
            "connectors", "connect", "google", "--callback-port", "8085"
        )
        assert rc == 0, err
        assert "Remote session detected (SSH)" in out
        assert "ssh -L 8085:127.0.0.1:8085 ubuntu@10.0.0.2" in out

    def test_connect_remote_ssh_session_fallback_without_ssh_connection_ip(
        self, monkeypatch
    ):
        monkeypatch.delenv("SSH_CONNECTION", raising=False)
        monkeypatch.setenv("SSH_TTY", "/dev/pts/1")
        monkeypatch.delenv("USER", raising=False)

        async def _fake_start(connector_id, *, scopes, grant_agents=None, **kwargs):
            return {
                "flow_id": "F1",
                "authorization_url": "https://auth.example",
                "callback_port": 8085,
            }

        async def _fake_complete(flow_id):
            return {"account_email": "alice@example.com"}

        monkeypatch.setattr("gaia.connectors.api.start_authorization", _fake_start)
        monkeypatch.setattr(
            "gaia.connectors.api.complete_authorization", _fake_complete
        )

        rc, out, err = _run(
            "connectors", "connect", "google", "--callback-port", "8085"
        )
        assert rc == 0, err
        assert "Remote session detected (SSH)" in out
        assert "ssh -L 8085:127.0.0.1:8085 <user>@<host>" in out


@pytest.mark.parametrize(
    "connector_id, advice",
    [
        ("mcp-memory", "gaia connectors configure mcp-memory"),
        ("mcp-git", "gaia connectors configure mcp-git"),
        ("mcp-github", "enter your credentials again"),
        ("mcp-cloudish", "Do not disconnect"),
    ],
)
def test_check_gives_recovery_steps_without_changing_settings(
    tmp_path, monkeypatch, connector_id, advice
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    path = tmp_path / "mcp_servers.json"
    entry = {"command": "private-command", "args": ["private-argument"]}
    path.write_text(json.dumps({"mcpServers": {connector_id: entry}}))
    before = path.read_bytes()
    monkeypatch.setattr(
        "gaia.connectors.mcp_server._start_once",
        lambda *_: pytest.fail("a skipped check must never launch a command"),
    )

    rc, out, err = _run("connectors", "test", connector_id)

    assert rc == 1 and "skipped this check" in out
    assert advice in out
    if connector_id == "mcp-cloudish":
        assert "same key" in out and "only copy" in out
        assert "enter your credentials again" not in out
    assert "private-" not in out + err
    assert path.read_bytes() == before


class TestUserAddedMcpServer:
    """A server the user added to mcp_servers.json is listed and can be turned
    off and on for GAIA with the same commands as a catalog server (#8668)."""

    FLAGSHIP = "installed:gaia"

    @pytest.fixture(autouse=True)
    def toy_entry(self, tmp_path, monkeypatch):
        gaia_dir = tmp_path / ".gaia"
        gaia_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("GAIA_HOME", str(gaia_dir))
        (gaia_dir / "mcp_servers.json").write_text(
            json.dumps({"mcpServers": {"toy": {"command": "python", "args": []}}}),
            encoding="utf-8",
        )

    @staticmethod
    def _row(connector_id):
        rc, out, err = _run("connectors", "list", "--json")
        assert rc == 0, err
        return next(r for r in json.loads(out) if r["id"] == connector_id)

    def test_it_is_listed_on_for_gaia(self):
        row = self._row("toy")
        assert row["type"] == "mcp_server"
        assert row["custom"] is True and row["configured"] is True
        assert row["activations"] == {self.FLAGSHIP: True}
        assert self._row("mcp-github")["custom"] is False

    def test_deactivate_then_activate(self):
        rc, out, err = _run(
            "connectors", "activations", "deactivate", "toy", self.FLAGSHIP
        )
        assert rc == 0, err
        assert self._row("toy")["activations"] == {self.FLAGSHIP: False}

        rc, out, err = _run(
            "connectors",
            "activations",
            "activate",
            "toy",
            self.FLAGSHIP,
            "--scopes",
            "use",
        )
        assert rc == 0, err
        assert out == f"Activated toy for {self.FLAGSHIP}.\n"
        assert self._row("toy")["activations"] == {self.FLAGSHIP: True}

    def test_activations_list_shows_the_default(self):
        rc, out, _err = _run("connectors", "activations", "list")
        assert rc == 0
        assert f"toy {self.FLAGSHIP}: active" in out

    def test_a_name_that_is_nowhere_says_where_it_looked(self):
        rc, _out, err = _run(
            "connectors", "activations", "activate", "nope", self.FLAGSHIP
        )
        assert rc != 0
        assert "Unknown connector 'nope'" in err
        assert "mcp_servers.json" in err
