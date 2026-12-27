# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
CLI for ``gaia connectors {list|connect|configure|test|disconnect|grants|activations ...}``.

Subcommands:
- ``list``        → catalog entries with configured/not status
- ``connect``     → OAuth PKCE browser flow (oauth_pkce type)
- ``configure``   → configure via the handler dispatcher (KEY=VALUE or --json)
- ``test``        → health check for a configured connector
- ``disconnect``  → remove credentials and reset connector state
- ``grants list|grant|revoke`` → per-agent scope grants ledger (every connector type)
- ``activations list|activate|deactivate`` → per-agent MCP tool-visibility ledger (mcp_server only)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Sequence

from gaia.connectors.errors import (
    AuthRequiredError,
    ConfigurationError,
    ConnectorsError,
)


def _run_async(coro):
    import asyncio

    return asyncio.run(coro)


def add_subparser(subparsers: argparse._SubParsersAction) -> None:
    """Register ``gaia connectors`` and its subcommands."""
    p = subparsers.add_parser(
        "connectors",
        help="Manage external connectors (OAuth, MCP servers) and per-agent grants",
        description=(
            "Manage external connectors (OAuth providers, MCP servers, "
            "API tokens) and per-agent grants. Configure once, then grant "
            "individual agents the scopes they need."
        ),
    )
    sub = p.add_subparsers(
        dest="connectors_action",
        metavar="<subcommand>",
        help="Subcommand",
    )

    # list
    p_list = sub.add_parser(
        "list", help="List all connectors in the catalog with their status"
    )
    p_list.add_argument(
        "connector_id",
        nargs="?",
        help="Connector id to inspect; default: list all",
    )
    p_list.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON",
    )

    # status (alias for list — backward compatibility)
    p_status = sub.add_parser("status", help="Alias for 'list'")
    p_status.add_argument("connector_id", nargs="?")
    p_status.add_argument("--json", action="store_true", dest="as_json")

    # connect (OAuth PKCE, or device-code with --device)
    p_conn = sub.add_parser(
        "connect", help="Authorize an OAuth connector (opens browser)"
    )
    p_conn.add_argument("connector_id", help="Connector id (e.g. 'google')")
    p_conn.add_argument(
        "--scopes",
        nargs="+",
        help="OAuth scopes to request (connector-specific)",
    )
    p_conn.add_argument(
        "--grant-agent",
        dest="grant_agent",
        help=(
            "Also grant this connector to the named namespaced agent id (e.g. "
            "'installed:gaia') in the same flow — one command instead of a "
            "separate `grants grant`, and the scopes always match. Without "
            "--scopes, the scopes are derived from the agent's own declared "
            "REQUIRED_CONNECTORS; pass --scopes explicitly to grant a narrower "
            "set instead."
        ),
    )
    p_conn_which = p_conn.add_mutually_exclusive_group()
    p_conn_which.add_argument(
        "--add",
        action="store_true",
        dest="add_account",
        help=(
            "Add another account: the provider shows its account picker. The "
            "accounts already connected keep working."
        ),
    )
    p_conn_which.add_argument(
        "--account",
        dest="account",
        metavar="ADDRESS_OR_ID",
        help=(
            "Reconnect this connected account (its address or account id), for "
            "example after its sign-in expired."
        ),
    )
    p_conn.add_argument(
        "--device",
        action="store_true",
        help=(
            "Use the device-code flow (enter a short code at a URL) instead of "
            "the browser redirect. Needed for zero-setup Microsoft sign-in "
            "(no Azure app registration). Provider must support device code."
        ),
    )
    p_conn.add_argument(
        "--callback-port",
        type=int,
        dest="callback_port",
        metavar="PORT",
        help=(
            "Port on 127.0.0.1 to listen on for the OAuth callback. "
            "Useful for remote or headless sessions over SSH port-forwarding. "
            "If omitted, an ephemeral port is chosen automatically."
        ),
    )

    # configure (generic dispatcher + OAuth-client convenience flags)
    p_cfg = sub.add_parser(
        "configure",
        help="Configure a connector (MCP API keys, OAuth client creds, etc.)",
    )
    p_cfg.add_argument("connector_id", help="Connector id")
    p_cfg.add_argument(
        "--client-id",
        dest="client_id",
        help=(
            "OAuth client id for an oauth_pkce connector (e.g. the Google or "
            "Microsoft Desktop-app client). Persists to the keyring. Google "
            "additionally needs --client-secret; other providers (e.g. "
            "Microsoft, a public PKCE client) do not send one. Run 'gaia "
            "connectors connect <id>' afterward to complete login."
        ),
    )
    p_cfg.add_argument(
        "--client-secret",
        dest="client_secret",
        help=(
            "OAuth client secret (paired with --client-id; stored encrypted "
            "in the keyring). Required for Google; omit for providers that "
            "use a secretless public PKCE client (e.g. Microsoft)."
        ),
    )
    p_cfg.add_argument(
        "--set",
        action="append",
        metavar="KEY=VALUE",
        dest="config_pairs",
        help="Config key=value pair (repeatable, e.g. --set GITHUB_PERSONAL_ACCESS_TOKEN=ghp_…)",
    )
    p_cfg.add_argument(
        "--json",
        metavar="JSON_OBJECT",
        dest="config_json",
        help="Config as a JSON object (alternative to --set)",
    )

    # test
    p_test = sub.add_parser("test", help="Run health check for a configured connector")
    p_test.add_argument("connector_id", help="Connector id")

    # disconnect
    p_disc = sub.add_parser(
        "disconnect", help="Remove credentials and reset a connector's state"
    )
    p_disc.add_argument("connector_id")
    p_disc_which = p_disc.add_mutually_exclusive_group()
    p_disc_which.add_argument(
        "--account",
        dest="account",
        metavar="ADDRESS_OR_ID",
        help=(
            "Disconnect only this account (its address or account id). Needed "
            "when more than one account is connected, unless --all is given."
        ),
    )
    p_disc_which.add_argument(
        "--all",
        action="store_true",
        dest="all_accounts",
        help="Disconnect every account of the connector.",
    )

    # set-default
    p_def = sub.add_parser(
        "set-default",
        help="Choose which connected account a connector uses by default",
    )
    p_def.add_argument("connector_id", help="Connector id (e.g. 'google')")
    p_def.add_argument("account", help="The account's address or account id")

    # grants
    p_grants = sub.add_parser("grants", help="Manage per-agent scope grants")
    g = p_grants.add_subparsers(dest="grants_action", metavar="<subcommand>")

    p_gl = g.add_parser("list", help="List agent grants for a connector")
    p_gl.add_argument(
        "connector_id",
        nargs="?",
        default="google",
        help="Connector id (default: google)",
    )

    p_gg = g.add_parser("grant", help="Grant an agent scopes for a connector")
    p_gg.add_argument("connector_id")
    p_gg.add_argument(
        "agent_id",
        help="Namespaced agent id, e.g. 'installed:gaia' or 'custom:abc:inbox'",
    )
    p_gg.add_argument(
        "--scopes",
        nargs="+",
        required=True,
        help="Scopes to grant (connector-specific)",
    )

    p_gr = g.add_parser("revoke", help="Revoke an agent's grant for a connector")
    p_gr.add_argument("connector_id")
    p_gr.add_argument("agent_id")

    # activations (issue #1005)
    p_acts = sub.add_parser(
        "activations",
        help="Manage per-agent MCP tool-visibility activations (mcp_server only)",
        description=(
            "Activations gate which agents see an MCP server's tools in "
            "their prompt. A tool is visible to an agent only if the agent "
            "both has a grant (credential access) and an activation (tool "
            "visibility) for the connector. Activations apply to "
            "mcp_server connectors only — OAuth connectors have no MCP "
            "tool surface and are rejected with exit code 3 (use "
            "'gaia connectors grants' to control OAuth access per agent). "
            "An MCP server you added to mcp_servers.json yourself is on for "
            "GAIA (installed:gaia) until you deactivate it."
        ),
    )
    a = p_acts.add_subparsers(dest="activations_action", metavar="<subcommand>")

    p_al = a.add_parser("list", help="List agent activations for a connector")
    p_al.add_argument(
        "connector_id",
        nargs="?",
        help="Connector id (lists every connector when omitted)",
    )
    p_al.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON",
    )

    p_aa = a.add_parser("activate", help="Activate a connector for an agent")
    p_aa.add_argument("connector_id")
    p_aa.add_argument(
        "agent_id",
        help="Namespaced agent id, e.g. 'installed:gaia' or 'custom:abc:inbox'",
    )
    p_aa.add_argument(
        "--scopes",
        nargs="+",
        help=(
            "Scopes to auto-grant if no grant exists yet. Required when "
            "the agent has no prior grant for this connector."
        ),
    )

    p_ad = a.add_parser("deactivate", help="Deactivate a connector for an agent")
    p_ad.add_argument("connector_id")
    p_ad.add_argument("agent_id")


def handle(args: argparse.Namespace) -> int:
    """Dispatch a parsed ``gaia connectors ...`` command. Returns exit code."""
    action = getattr(args, "connectors_action", None)
    if action is None:
        sys.stderr.write(
            "gaia connectors: missing subcommand. Try 'gaia connectors --help'.\n"
        )
        return 2

    try:
        if action in ("list", "status"):
            return _handle_list(args)
        if action == "connect":
            return _handle_connect(args)
        if action == "configure":
            return _handle_configure(args)
        if action == "test":
            return _handle_test(args)
        if action == "disconnect":
            return _handle_disconnect(args)
        if action == "set-default":
            return _handle_set_default(args)
        if action == "grants":
            return _handle_grants(args)
        if action == "activations":
            return _handle_activations(args)
    except ConfigurationError as e:
        sys.stderr.write(f"Configuration error: {e}\n")
        return 3
    except AuthRequiredError as e:
        sys.stderr.write(f"Authorization required: {e}\n")
        return 4
    except ConnectorsError as e:
        sys.stderr.write(f"Connectors error: {e}\n")
        return 5

    sys.stderr.write(f"gaia connectors: unknown subcommand {action!r}\n")
    return 2


def _handle_list(args: argparse.Namespace) -> int:
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.accounts import list_accounts
    from gaia.connectors.activations import effective_activations, load_activations
    from gaia.connectors.mcp_server import (
        custom_mcp_specs,
        find_connector_spec,
        is_mcp_server_configured,
        is_mcp_server_enabled,
    )
    from gaia.connectors.registry import REGISTRY
    from gaia.connectors.store import peek_connection

    # The catalog, then the MCP servers the user added to mcp_servers.json.
    specs = REGISTRY.all() + custom_mcp_specs()
    connector_id = getattr(args, "connector_id", None)
    if connector_id:
        try:
            specs = [find_connector_spec(connector_id)]
        except KeyError:
            sys.stderr.write(f"gaia connectors: unknown connector {connector_id!r}\n")
            return 1

    # Derive configured/account/scopes live from the source-of-truth
    # store per type — keyring blob for OAuth, mcp_servers.json for MCP.
    # TODO: when a 3rd connector type lands, push this into a
    # Handler.summary(spec) -> {configured, account_id, scopes} method
    # so this list-call collapses to one polymorphic call. The same
    # if/elif lives in routers/connectors.py:_connector_summary; the
    # two should refactor together.

    # Which agents may use each MCP server's tools, so a front-end can show
    # (and offer to revoke) a standing activation. A corrupt ledger raises.
    if any(s.type == "mcp_server" for s in specs):
        load_activations()
    rows = []
    for spec in specs:
        configured = False
        enabled = True
        account_id = None
        scopes: list = []
        activations: dict = {}
        accounts: list = []
        if spec.type == "oauth_pkce":
            provider_ref = spec.oauth_provider_ref or spec.id
            stored = list_accounts(provider_ref)
            accounts = [a.to_dict() for a in stored]
            configured = any(a.status == "ok" for a in stored)
            default = next((a for a in stored if a.is_default), None)
            blob = (
                peek_connection(provider_ref, slot=default.slot)
                if default is not None and default.status == "ok"
                else None
            )
            if blob is not None:
                account_id = blob.get("account_email")
                scopes = list(blob.get("scopes", []))
        elif spec.type == "mcp_server":
            configured = is_mcp_server_configured(spec.id)
            enabled = is_mcp_server_enabled(spec.id)
            activations = effective_activations(spec.id)

        rows.append(
            {
                "id": spec.id,
                "display_name": spec.display_name,
                "type": spec.type,
                "category": spec.category,
                "tier": spec.tier,
                "configured": configured,
                "custom": spec.id not in REGISTRY,
                "enabled": enabled,
                "account_id": account_id,
                "accounts": accounts,
                "scopes": scopes,
                "activations": activations,
            }
        )

    if getattr(args, "as_json", False):
        sys.stdout.write(json.dumps(rows, indent=2) + "\n")
        return 0

    if not rows:
        sys.stdout.write("No connectors in catalog.\n")
        return 0

    for row in rows:
        status = "configured" if row["configured"] else "not configured"
        acct = f" ({row['account_id']})" if row.get("account_id") else ""
        sys.stdout.write(f"{row['id']:<30}  [{row['type']}]  {status}{acct}\n")
        accounts = row["accounts"]
        # One account that works is already named on the connector's line.
        if len(accounts) > 1 or any(a["status"] != "ok" for a in accounts):
            for a in accounts:
                notes = (
                    [_ACCOUNT_STATUS_TEXT[a["status"]]] if a["status"] != "ok" else []
                )
                if a["is_default"]:
                    notes.insert(0, "default")
                label = a["email"] or a["account_id"]
                tail = f"  ({', '.join(notes)})" if notes else ""
                sys.stdout.write(f"    {label}{tail}\n")
    return 0


_ACCOUNT_STATUS_TEXT = {
    "reauth_required": "sign-in expired: reconnect with "
    "`gaia connectors connect <id> --account <address>`",
    "error": "sign-in did not finish saving: disconnect it and connect again",
}


def _handle_connect(args: argparse.Namespace) -> int:
    # Importing the catalog registers the built-in specs so an unknown-connector
    # error is actionable rather than a bare KeyError.
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.api import (
        complete_authorization,
        resolve_declared_scopes,
        start_authorization,
    )
    from gaia.connectors.registry import REGISTRY

    # Say so up front, before any scope work, rather than let the provider
    # lookup's KeyError escape as a traceback.
    oauth_ids = sorted(s.id for s in REGISTRY.all() if s.type == "oauth_pkce")
    if args.connector_id not in oauth_ids:
        if args.connector_id in REGISTRY:
            sys.stderr.write(
                f"{args.connector_id!r} is not an OAuth connector, so it cannot be "
                f"connected with this command. OAuth connectors: "
                f"{', '.join(oauth_ids)}.\n"
            )
        else:
            sys.stderr.write(
                f"Unknown connector {args.connector_id!r}. "
                f"Known: {', '.join(oauth_ids)}.\n"
            )
        return 1

    grant_agent = getattr(args, "grant_agent", None)
    explicit_scopes = args.scopes or []

    if grant_agent and not explicit_scopes:
        # Derive scopes from the agent's own REQUIRED_CONNECTORS declaration
        # (#2603) instead of demanding the user type them out. Authorize the
        # UNION with the provider's default_scopes (Google issues no id_token,
        # and this provider has no userinfo fallback, without `openid` — see
        # GoogleOAuthProvider.default_scopes) but grant exactly the declared
        # set so the agent's own credential ceiling is never widened.
        from gaia.agents.registry import AgentRegistry
        from gaia.connectors.providers import get as get_provider
        from gaia.hub.installer import register_installed_sidecars

        # Three-call sequence, not two (#2408): a binary-only sidecar agent
        # (e.g. installed:email) has no importable Python package, so
        # discover()'s entry-point scan never sees it — only
        # register_installed_sidecars bridges the daemon's sidecar specs into
        # this registry.
        registry = AgentRegistry()
        registry.discover()
        register_installed_sidecars(registry)

        resolved = resolve_declared_scopes(registry, args.connector_id, [grant_agent])
        declared_scopes = resolved[grant_agent]
        provider = get_provider(args.connector_id)
        scopes = sorted(set(declared_scopes) | set(provider.default_scopes))
        grant_agents = {grant_agent: declared_scopes}
    elif not explicit_scopes:
        # Bare `connect` — no --scopes, no --grant-agent (#2730 D0/AC-8). This
        # is the exact command GAIA's own error text tells a user to run, so
        # it must not silently narrow an existing connection. Derive the
        # request from whatever agents already hold a grant for this
        # connector, the same declared-scopes machinery --grant-agent uses,
        # rather than requiring --grant-agent up front before it applies.
        from gaia.connectors.grants import list_agent_grants

        granted_agent_ids = sorted(list_agent_grants(args.connector_id).keys())
        if granted_agent_ids:
            from gaia.agents.registry import AgentRegistry
            from gaia.hub.installer import register_installed_sidecars

            registry = AgentRegistry()
            registry.discover()
            register_installed_sidecars(registry)
            resolved = resolve_declared_scopes(
                registry, args.connector_id, granted_agent_ids
            )
            declared: set = set()
            for agent_scopes in resolved.values():
                declared.update(agent_scopes)
            # The catalog spec's default_scopes (not the raw OAuthProvider's)
            # — the same source the TUI's connectScopes unions against, so a
            # bare connect matches what the TUI requests for the same account.
            catalog_defaults = REGISTRY.get(args.connector_id).default_scopes
            scopes = sorted(declared | set(catalog_defaults))
        else:
            # No granted agent to derive a union from. Send nothing and let
            # start_authorization's own D0 guard decide: raise loudly if a
            # connection already exists (never guess a narrower list), or
            # fall back to default_scopes for a genuine first-time connect.
            scopes = []
        grant_agents = None
    else:
        scopes = explicit_scopes
        # One-flow connect + grant: authorize the scopes AND grant them to the
        # agent so the two can never drift (the Agent UI does this via the
        # same path).
        grant_agents = {grant_agent: list(scopes)} if grant_agent else None

    if scopes:
        # Human-readable preview before authorization (#2603) — the same
        # descriptions the Agent UI's consent dialog renders for a scope. Keep
        # this before the device/browser split so both paths show the same
        # requested access.
        from gaia.connectors.providers.google import (
            SCOPE_DESCRIPTIONS as GOOGLE_SCOPE_DESCRIPTIONS,
        )
        from gaia.connectors.providers.microsoft import (
            SCOPE_DESCRIPTIONS as MICROSOFT_SCOPE_DESCRIPTIONS,
        )

        # Both OAuth providers use the same CLI preview. Keep the provider
        # label tables independent while making every known scope render as a
        # human-readable permission, including Microsoft Graph URLs.
        scope_descriptions = {
            **GOOGLE_SCOPE_DESCRIPTIONS,
            **MICROSOFT_SCOPE_DESCRIPTIONS,
        }

        sys.stdout.write(f"Requesting access to {args.connector_id}:\n")
        for scope in scopes:
            sys.stdout.write(f"  - {scope_descriptions.get(scope, scope)}\n")

    if getattr(args, "device", False):
        return _handle_connect_device(args, scopes=scopes, grant_agents=grant_agents)

    callback_port = getattr(args, "callback_port", None)
    if callback_port is not None and (callback_port < 1 or callback_port > 65535):
        sys.stderr.write(
            f"Invalid --callback-port {callback_port}: port must be between 1 and 65535.\n"
        )
        return 2

    async def _run() -> dict:
        auth_kwargs: dict = {}
        if callback_port is not None:
            auth_kwargs["callback_port"] = callback_port
        info = await start_authorization(
            args.connector_id,
            scopes=scopes,
            grant_agents=grant_agents,
            add_account=getattr(args, "add_account", False),
            account=getattr(args, "account", None),
            **auth_kwargs,
        )
        port = info["callback_port"]
        is_remote = any(
            os.environ.get(var) for var in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
        )
        sys.stdout.write(
            f"Open this URL to authorize {args.connector_id}:\n"
            f"  {info['authorization_url']}\n\n"
            f"Sign-in completes via a callback to 127.0.0.1:{port} on this machine.\n"
        )
        if is_remote:
            ssh_conn = os.environ.get("SSH_CONNECTION", "").split()
            host = ssh_conn[2] if len(ssh_conn) >= 3 else "<host>"
            user = os.environ.get("USER") or "<user>"
            sys.stdout.write(
                f"Remote session detected (SSH). To complete sign-in from your local browser:\n"
                f"  1. Forward the callback port from your local machine:\n"
                f"       ssh -L {port}:127.0.0.1:{port} {user}@{host}\n"
                f"  2. Open the authorization URL above in your local browser.\n\n"
            )
        else:
            sys.stdout.write(
                f"On a remote/headless box, forward port {port} over SSH:\n"
                f"  ssh -L {port}:127.0.0.1:{port} <user>@<host>\n"
                "Then open the authorization URL in your local browser.\n\n"
            )
        sys.stdout.flush()
        result = await complete_authorization(info["flow_id"])
        return result

    result = _run_async(_run())
    msg = _connected_message(args, result)
    if grant_agent:
        from gaia.connectors.grants import list_agent_grants

        granted_scopes = list_agent_grants(args.connector_id).get(grant_agent, [])
        msg += (
            f"; granted {args.connector_id} → {grant_agent}: "
            f"{', '.join(granted_scopes)}"
        )
    sys.stdout.write(msg + "\n")
    return 0


def _connected_message(args: argparse.Namespace, result: dict) -> str:
    """ "Connected as …", or what happened when the sign-in added an account."""
    email = result.get("account_email") or "<unknown>"
    reconnecting = getattr(args, "account", None)
    if reconnecting and result.get("added"):
        return (
            f"Signed in as {email}, which is a different account from "
            f"{reconnecting}, so it was added as a new account; {reconnecting} "
            "still needs reconnecting"
        )
    if result.get("added") and not result.get("is_default"):
        return (
            f"Added {email} as another account; the default is unchanged "
            f"(`gaia connectors set-default {args.connector_id} {email}` to "
            "switch)"
        )
    return f"Connected as {email}"


def _handle_connect_device(
    args: argparse.Namespace,
    *,
    scopes: list[str],
    grant_agents: dict[str, list[str]] | None,
) -> int:
    """Device-code connect: print the code + URL, then poll until sign-in.

    ``scopes`` and ``grant_agents`` are resolved by ``_handle_connect`` before
    this device/browser split, keeping both authorization paths on one contract.
    """
    from gaia.connectors.api import poll_device_flow, start_device_flow

    async def _run() -> dict:
        info = await start_device_flow(
            args.connector_id,
            scopes=scopes,
            add_account=getattr(args, "add_account", False),
            account=getattr(args, "account", None),
        )
        # Prefer the provider's own message (it already contains the URL + code);
        # fall back to a constructed instruction line.
        if info.get("message"):
            sys.stdout.write(info["message"] + "\n")
        else:
            sys.stdout.write(
                f"To authorize {args.connector_id}, visit "
                f"{info['verification_uri']} and enter code: {info['user_code']}\n"
            )
        sys.stdout.write("Waiting for sign-in...\n")
        sys.stdout.flush()
        result = await poll_device_flow(
            args.connector_id,
            info["device_code"],
            scopes=info["scopes"],
            interval=info["interval"],
            expires_in=info["expires_in"],
            grant_agents=grant_agents,
            intent=info["intent"],
        )
        return result

    try:
        result = _run_async(_run())
    except ConnectorsError as e:
        sys.stderr.write(f"gaia connectors connect --device: {e}\n")
        return 1
    msg = _connected_message(args, result)
    if grant_agents:
        from gaia.connectors.grants import list_agent_grants

        # The ledger, not the request, is the source of truth — a provider
        # can narrow the granted scopes below what was requested.
        ledger = list_agent_grants(args.connector_id)
        for agent_id in grant_agents:
            granted_scopes = ledger.get(agent_id, [])
            msg += (
                f"; granted {args.connector_id} → {agent_id}: "
                f"{', '.join(granted_scopes)}"
            )
    sys.stdout.write(msg + "\n")
    return 0


def _handle_configure(args: argparse.Namespace) -> int:
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.handler import configure

    client_id = getattr(args, "client_id", None)
    client_secret = getattr(args, "client_secret", None)

    # OAuth-client convenience path (#1084): --client-id / --client-secret
    # persist the application's OAuth client creds to the same keyring slot the
    # provider reads from, completing OAuth *config* without the Agent UI. The
    # interactive browser login stays a separate `gaia connectors connect`.
    if client_id is not None or client_secret is not None:
        return _handle_configure_client_credentials(args, client_id, client_secret)

    config: dict = {}
    if getattr(args, "config_json", None):
        try:
            config = json.loads(args.config_json)
        except json.JSONDecodeError as e:
            sys.stderr.write(f"gaia connectors configure: invalid JSON: {e}\n")
            return 2
    for pair in getattr(args, "config_pairs", None) or []:
        if "=" not in pair:
            sys.stderr.write(
                f"gaia connectors configure: --set requires KEY=VALUE, got {pair!r}\n"
            )
            return 2
        key, _, value = pair.partition("=")
        config[key.strip()] = value

    async def _run():
        return await configure(args.connector_id, config)

    try:
        result = _run_async(_run())
    except KeyError:
        sys.stderr.write(
            f"gaia connectors configure: unknown connector {args.connector_id!r}\n"
        )
        return 1

    sys.stdout.write(f"Configured {args.connector_id}.\n")
    if result.get("authorization_url"):
        sys.stdout.write(f"Complete OAuth flow at:\n  {result['authorization_url']}\n")
    return 0


def _handle_configure_client_credentials(
    args: argparse.Namespace,
    client_id: str | None,
    client_secret: str | None,
) -> int:
    """Persist an oauth_pkce connector's OAuth *client* credentials (#1084).

    Writes ``client_id`` / ``client_secret`` to the keyring slot the provider
    resolves from (``store.peek_provider_credentials``) and evicts the cached
    provider so the next construction re-reads them. Does NOT start the PKCE
    flow — the browser login stays a separate ``gaia connectors connect``.

    ``--client-secret`` is only required together with ``--client-id`` for
    providers in ``oauth_pkce.PROVIDERS_REQUIRING_CLIENT_SECRET`` (currently
    just Google, which rejects token requests that omit the secret even for
    Desktop PKCE clients). Public PKCE clients like Microsoft/Entra must NOT
    send one, so a missing secret there is not an error (#1638). Mixing with
    ``--set`` / ``--json`` is a usage error to avoid an ambiguous double-write.
    """
    if not client_id:
        sys.stderr.write(
            "gaia connectors configure: --client-secret requires --client-id.\n"
        )
        return 2
    if getattr(args, "config_pairs", None) or getattr(args, "config_json", None):
        sys.stderr.write(
            "gaia connectors configure: --client-id/--client-secret cannot be "
            "combined with --set/--json. Use one configuration style at a time.\n"
        )
        return 2

    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.oauth_pkce import PROVIDERS_REQUIRING_CLIENT_SECRET
    from gaia.connectors.providers import _registry as _provider_registry
    from gaia.connectors.registry import REGISTRY
    from gaia.connectors.store import save_provider_credentials

    try:
        spec = REGISTRY.get(args.connector_id)
    except KeyError:
        sys.stderr.write(
            f"gaia connectors configure: unknown connector {args.connector_id!r}\n"
        )
        return 1

    if spec.type != "oauth_pkce":
        sys.stderr.write(
            f"gaia connectors configure: --client-id/--client-secret apply only to "
            f"oauth_pkce connectors; {args.connector_id!r} is type {spec.type!r}.\n"
        )
        return 2

    provider_id = spec.oauth_provider_ref or spec.id
    if not client_secret and provider_id in PROVIDERS_REQUIRING_CLIENT_SECRET:
        sys.stderr.write(
            "gaia connectors configure: --client-id requires --client-secret "
            "(Google requires the secret even for Desktop-app PKCE clients).\n"
        )
        return 2

    save_provider_credentials(
        provider_id,
        client_id=client_id,
        # Coerce None -> "" so a secretless provider (e.g. Microsoft) never
        # persists a null client_secret (--client-secret has no argparse
        # default, so an omitted flag arrives as None).
        client_secret=client_secret or "",
    )
    # Evict any cached provider instance so the next get_provider() re-reads the
    # freshly persisted creds instead of a stale id/secret.
    _provider_registry.pop(provider_id, None)

    sys.stdout.write(
        f"Configured {args.connector_id}. OAuth client credentials saved to the "
        "keyring.\n"
        f"Next: run 'gaia connectors connect {args.connector_id}' to sign in and "
        "authorize.\n"
    )
    return 0


def _handle_test(args: argparse.Namespace) -> int:
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.handler import health_check

    async def _run():
        return await health_check(args.connector_id)

    try:
        result = _run_async(_run())
    except KeyError:
        sys.stderr.write(
            f"gaia connectors test: unknown connector {args.connector_id!r}\n"
        )
        return 1

    ok = result.get("ok", False)
    detail = result.get("detail", "")
    if result.get("reason") == "settings_changed":
        from gaia.connectors.registry import REGISTRY

        spec = REGISTRY.get(args.connector_id)
        if spec.mcp_mint:
            detail += (
                " Do not disconnect or replace the key. GAIA may have the only copy."
                " If you saved a copy, paste the same key in Settings > Connectors"
                " and choose Save. Otherwise, turn off chat access and get help"
                " restoring just the launch settings."
            )
        elif spec.mcp_env_keys:
            detail += (
                " To restore the catalog settings, enter your credentials again"
                " in Settings > Connectors and choose Save."
            )
        else:
            detail += (
                " Back up any custom settings, then run"
                f" `gaia connectors configure {spec.id}` to restore the catalog settings."
            )
    status = "OK" if ok else "FAIL"
    sys.stdout.write(f"{args.connector_id}: {status}  {detail}\n")
    return 0 if ok else 1


def _handle_disconnect(args: argparse.Namespace) -> int:
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.handler import disconnect
    from gaia.connectors.registry import REGISTRY

    if args.connector_id not in REGISTRY:
        sys.stderr.write(
            f"gaia connectors disconnect: unknown connector {args.connector_id!r}\n"
        )
        return 1
    account = getattr(args, "account", None)

    async def _run():
        return await disconnect(
            args.connector_id,
            account_id=account,
            all_accounts=getattr(args, "all_accounts", False),
        )

    result = _run_async(_run())

    # #2591: report the provider-side revoke outcome honestly instead of a
    # bare "Disconnected" that implies GAIA's app access was actually
    # revoked when only the local keyring entry was cleared.
    result = result or {}
    nothing_stored = result.get("nothing_stored")
    if account is not None and not nothing_stored:
        named = result.get("account_email") or account
        remaining = result.get("remaining_accounts", 0)
        sys.stdout.write(
            f"Removed {named} from {args.connector_id}; {remaining} other "
            f"account{'s' if remaining != 1 else ''} still connected.\n"
        )
    if nothing_stored:
        sys.stdout.write(
            f"Nothing stored for {args.connector_id}; there was nothing to "
            "disconnect or revoke.\n"
        )
    elif "revoke_supported" not in result:
        # Handler type with no remote-revoke concept at all (e.g. an
        # MCP-server connector) — nothing to be honest or dishonest about.
        sys.stdout.write(f"Disconnected {args.connector_id}.\n")
    elif result.get("revoke_attempted"):
        if result.get("revoked_remotely"):
            sys.stdout.write(
                f"Disconnected {args.connector_id} (provider access revoked).\n"
            )
        else:
            sys.stdout.write(
                f"Disconnected {args.connector_id} locally, but the provider did "
                f"not confirm the revoke ({result.get('revoke_error')}). It may "
                "still show as connected in your account's app permissions.\n"
            )
    elif result.get("revoke_error"):
        # No revoke was attempted, and the reason is a real one — a corrupt
        # sign-in, a forwarded connection, or an unresolvable provider.
        sys.stdout.write(
            f"Disconnected {args.connector_id} locally. " f"{result['revoke_error']}\n"
        )
    elif not result.get("revoke_supported"):
        sys.stdout.write(
            f"Disconnected {args.connector_id} locally. This provider has "
            "no API to revoke access remotely — remove GAIA from your "
            "account's connected-apps page if you want to fully revoke "
            "it.\n"
        )
    else:
        sys.stdout.write(f"Disconnected {args.connector_id} locally.\n")
    return 0


def _handle_set_default(args: argparse.Namespace) -> int:
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.api import set_default_account

    chosen = set_default_account(args.connector_id, args.account)
    sys.stdout.write(
        f"{args.connector_id} now uses {chosen.email or chosen.account_id} by default.\n"
    )
    return 0


def _handle_grants(args: argparse.Namespace) -> int:
    from gaia.connectors.errors import (
        ScopeNotAllowedError,
        UnknownConnectorError,
    )
    from gaia.connectors.grants import (
        grant_agent,
        list_agent_grants,
        revoke_agent_grant,
    )

    sub = getattr(args, "grants_action", None)
    if sub == "list":
        listing = list_agent_grants(args.connector_id)
        if not listing:
            sys.stdout.write(f"No grants for {args.connector_id}.\n")
            return 0
        for agent_id, scopes in sorted(listing.items()):
            sys.stdout.write(f"{args.connector_id} {agent_id}: {', '.join(scopes)}\n")
        return 0
    if sub == "grant":
        # Both gates live in grant_agent so this command and the Agent UI
        # route enforce one ceiling (#915).
        try:
            grant_agent(args.connector_id, args.agent_id, args.scopes)
        except (ScopeNotAllowedError, UnknownConnectorError) as e:
            sys.stderr.write(f"gaia connectors grants grant: {e}\n")
            return 1
        sys.stdout.write(
            f"Granted {args.connector_id} → {args.agent_id}: "
            f"{', '.join(args.scopes)}\n"
        )
        return 0
    if sub == "revoke":
        revoke_agent_grant(args.connector_id, args.agent_id)
        sys.stdout.write(f"Revoked grant for {args.connector_id} → {args.agent_id}.\n")
        return 0

    sys.stderr.write(
        "gaia connectors grants: missing subcommand. "
        "Try 'gaia connectors grants --help'.\n"
    )
    return 2


def _handle_activations(args: argparse.Namespace) -> int:
    """Handle ``gaia connectors activations {list|activate|deactivate}``."""
    from gaia.connectors.activations import (
        effective_activations,
        list_agent_activations,
        load_activations,
    )
    from gaia.connectors.api import activate, deactivate
    from gaia.connectors.mcp_server import custom_mcp_specs

    sub = getattr(args, "activations_action", None)
    if sub == "list":
        connector_id = getattr(args, "connector_id", None)
        if connector_id:
            listing = {connector_id: list_agent_activations(connector_id)}
        else:
            listing = load_activations()
        # A server the user added themselves is on for GAIA until turned off.
        for spec in custom_mcp_specs():
            if connector_id in (None, spec.id):
                listing[spec.id] = effective_activations(spec.id)

        if getattr(args, "as_json", False):
            sys.stdout.write(json.dumps(listing, indent=2, sort_keys=True) + "\n")
            return 0

        any_rows = False
        for cid, agents in sorted(listing.items()):
            for agent_id, active in sorted(agents.items()):
                state = "active" if active else "inactive"
                sys.stdout.write(f"{cid} {agent_id}: {state}\n")
                any_rows = True
        if not any_rows:
            sys.stdout.write("No activations.\n")
        return 0

    if sub == "activate":
        scopes = getattr(args, "scopes", None) or None
        auto_granted = activate(
            args.connector_id, args.agent_id, scopes_for_grant=scopes
        )
        if auto_granted:
            sys.stdout.write(
                f"Auto-granted scopes {', '.join(scopes or [])} "
                f"to {args.agent_id} for {args.connector_id}.\n"
            )
        sys.stdout.write(f"Activated {args.connector_id} for {args.agent_id}.\n")
        return 0

    if sub == "deactivate":
        # Use the api wrapper so the MCP-only type guard fires uniformly
        # across CLI/SDK/HTTP. The bare ``deactivate_agent`` ledger call
        # would bypass it.
        deactivate(args.connector_id, args.agent_id)
        sys.stdout.write(f"Deactivated {args.connector_id} for {args.agent_id}.\n")
        return 0

    sys.stderr.write(
        "gaia connectors activations: missing subcommand. "
        "Try 'gaia connectors activations --help'.\n"
    )
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    """Standalone entry point — useful for ``python -m gaia.connectors.cli``."""
    from gaia.logger import configure

    configure()
    parser = argparse.ArgumentParser(prog="gaia-connectors")
    sub = parser.add_subparsers(dest="action")
    add_subparser(sub)
    args = parser.parse_args(argv)
    return handle(args)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
