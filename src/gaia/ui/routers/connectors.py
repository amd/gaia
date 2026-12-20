# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
FastAPI router for ``/api/connectors/*`` — thin presentation layer over
``gaia.connectors``.

This router does NOT own connector state. Each handler is at most ~15
lines: parse the request, call the corresponding ``gaia.connectors``
function, translate exceptions per the table below. The same operations
are reachable from the CLI (``gaia connectors ...``) and SDK
(``import gaia.connectors; ...``) without going through this layer.

Exception → HTTP mapping:
- ``AuthRequiredError(NOT_CONNECTED)``             → 401
- ``AuthRequiredError(AGENT_NOT_GRANTED)``         → 403
- ``AuthRequiredError(CONNECTION_MISSING_SCOPES)`` → 403 + missing_scopes
- ``AuthRequiredError(REAUTH_REQUIRED)``           → 401
- ``ConnectionRevokedError``                       → 401
- ``ConnectionBusyError``                          → 503 + Retry-After
- ``ScopeMismatchError``                           → 403
- ``ConfigurationError``                           → 503 ``not_configured``
- ``FlowInProgressError``                          → 409
- ``FlowTimeoutError``                             → 408
- ``ConsentDeniedError``                           → 400
- Any other ``ConnectorsError``                    → 500

Mutating routes (POST/PUT/DELETE) require ``X-Gaia-UI: 1`` header (CSRF
guard, plan amendment A8).  Read-only GET routes are unguarded.

The catalog import at module load time triggers handler registration
for ``oauth_pkce`` and ``mcp_server`` types.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Literal, Optional, Union

import keyring
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

import gaia.connectors as connections
import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
from gaia.connectors.accounts import list_accounts
from gaia.connectors.activations import (
    ActivationsLedgerCorrupt,
    effective_activations,
    list_agent_activations,
    load_activations,
)
from gaia.connectors.api import activate_async as activate_connector_for_agent
from gaia.connectors.api import deactivate_async as deactivate_connector_for_agent
from gaia.connectors.api import resolve_declared_scopes
from gaia.connectors.errors import (
    AccountChoiceRequiredError,
    AuthRequiredError,
    ConfigurationError,
    ConnectionBusyError,
    ConnectionRevokedError,
    ConnectorsError,
    ConsentDeniedError,
    CredentialAlreadyExistsError,
    FlowInProgressError,
    FlowTimeoutError,
    InvalidConfigValueError,
    NoDeclaredScopesError,
    ScopeMismatchError,
    ScopeNotAllowedError,
    UnknownAccountError,
    UnknownAgentError,
    UnknownConnectorError,
)
from gaia.connectors.events import set_emitter
from gaia.connectors.flow import _pending as _flow_pending
from gaia.connectors.grants import (
    _grants_path,
    grant_agent,
    list_agent_grants,
    revoke_agent_grant,
)
from gaia.connectors.handler import (
    _HANDLER_REGISTRY,
    configure,
    disconnect,
    generate,
    health_check,
)
from gaia.connectors.mcp_server import (
    _read_mcp_servers_json,
    custom_mcp_specs,
    is_mcp_server_configured,
)
from gaia.connectors.registry import REGISTRY
from gaia.connectors.spec import _VALID_KINDS, ConfigField, ConnectorSpec, ConnectorType
from gaia.connectors.store import (
    peek_connection,
    peek_provider_credentials,
    retry_keyring,
)

from ..models import WireModel
from ..security import refuse_on_device_listener
from ..security import require_ui_header as _require_ui_header

logger = logging.getLogger(__name__)


router = APIRouter(prefix="/api/connectors", tags=["connectors"])

# Issue #1292 — forwarded pre-authenticated connections. Separate prefix
# (``/v1/connections``) per the issue's REST contract: a host app that already
# authenticated a user POSTs the forwarded grant here; GAIA persists it and
# acts on the mailbox as the host app's client — no second OAuth. Every caller
# presents the Agent UI API token (see ``ApiTokenMiddleware``); mutating routes
# also require the ``X-Gaia-UI`` CSRF header below.
forwarded_router = APIRouter(prefix="/v1/connections", tags=["connections"])


# ─────────────────────────────────────────────────────────────────
# CSRF guard (plan amendment A8)
# ─────────────────────────────────────────────────────────────────


def _custom_spec(connector_id: str) -> Optional[ConnectorSpec]:
    """The spec of a server the user added to ``mcp_servers.json``, if it is one."""
    if connector_id in REGISTRY:
        return None
    try:
        specs = custom_mcp_specs()
    except ConnectorsError as e:
        raise _raise_http_for(e) from e
    return next((s for s in specs if s.id == connector_id), None)


def _spec_for(connector_id: str) -> ConnectorSpec:
    """Return the catalog spec, or a user-added MCP server's; 404 when neither."""
    if connector_id in REGISTRY:
        return REGISTRY.get(connector_id)
    spec = _custom_spec(connector_id)
    if spec is None:
        raise HTTPException(
            status_code=404, detail=f"Unknown connector: {connector_id!r}"
        )
    return spec


def _require_mcp_server(connector_id: str) -> None:
    """Reject activation writes for non-MCP-server connectors.

    Activations gate MCP tool visibility via ``MCPClientManager.tools_for_agent``
    (see issue #1005). OAuth-only connectors have no MCP tool surface — their
    agent access is gated by per-scope grants, not by this ledger — so allowing
    a write here would create a switch that does nothing.
    """
    spec = _spec_for(connector_id)
    if spec.type != "mcp_server":
        raise HTTPException(
            status_code=400,
            detail=(
                f"Activations apply to MCP-server connectors only; "
                f"{connector_id!r} is type {spec.type!r}. Use per-agent grants "
                "to control access for OAuth connectors."
            ),
        )


# ─────────────────────────────────────────────────────────────────
# Request / response models
# ─────────────────────────────────────────────────────────────────


class AuthorizeRequest(BaseModel):
    scopes: List[str] = Field(default_factory=list)
    # Show the provider's account picker to sign in to another account.
    add_account: bool = False
    # Reconnect this stored account (its account_id or address). Its address
    # goes to the provider as a sign-in hint.
    account: Optional[str] = None
    # #2117 — namespaced agent ids to grant this connector once OAuth
    # completes, so connecting a mailbox grants it to the email agent in the
    # same flow. The router resolves each agent's required scopes from its
    # REQUIRED_CONNECTORS declaration (single source of truth) before handing
    # the map to the flow.
    grant_agents: List[str] = Field(default_factory=list)


class AccountUpdateRequest(BaseModel):
    """Body for ``PATCH /api/connectors/{id}/accounts/{account_id}``. Only
    ``true`` is accepted: to change the default, make another account it."""

    is_default: bool


class GrantRequest(BaseModel):
    scopes: List[str] = Field(default_factory=list)


class ActivationRequest(BaseModel):
    """Body for ``PUT /api/connectors/{id}/activations/{agent_id}``.

    Valid only for ``mcp_server`` connectors — see ``_require_mcp_server``.

    ``scopes`` is optional: when present and no grant exists for the pair,
    it is used to auto-create the grant (one-click convenience). When the
    pair already has a grant the body is ignored — see issue #1005.
    """

    scopes: Optional[List[str]] = None


class ConfigureRequest(BaseModel):
    config: Dict[str, Any] = Field(default_factory=dict)


class ForwardConnectionRequest(BaseModel):
    """Body for ``POST /v1/connections/{provider}`` (#1292).

    A host app forwards the OAuth client it authenticated the user under
    (``client_id`` + ``client_secret``) plus the user's ``refresh_token``.
    GAIA persists both and refreshes AS THE HOST APP'S CLIENT — no second
    OAuth, no consent step.

    ``refresh_token`` / ``client_secret`` are secret INPUTS — they are never
    echoed back in any response. ``account_email`` picks which stored account
    the forward replaces (the one with that address); with other accounts
    stored and no match, the forward is refused. ``grant_agents`` is
    the list of namespaced agent ids (e.g. ``installed:email``) to grant the
    forwarded scopes so they can resolve the connection ambiently.
    """

    client_id: str = Field(min_length=1)
    client_secret: str = Field(default="")
    refresh_token: str = Field(min_length=1)
    scopes: List[str] = Field(default_factory=list)
    account_email: str = Field(default="")
    grant_agents: List[str] = Field(default_factory=list)


ConfigFieldKind = Literal[tuple(sorted(_VALID_KINDS))]  # type: ignore[valid-type]


class ConnectorFieldSummary(WireModel):
    """One field of a connector's setup or configure form."""

    key: str
    label: str
    kind: ConfigFieldKind
    required: bool
    placeholder: str
    help_md: str
    prefix: str


class ConnectorOAuthClient(WireModel):
    """Which OAuth client a provider would use; the secret is never included."""

    source: Optional[Literal["keyring", "env"]]
    client_id: Optional[str]
    has_secret: bool


class ConnectorSummary(WireModel):
    """A catalog connector merged with its live state."""

    id: str
    display_name: str
    icon: str
    category: str
    tier: int
    type: ConnectorType
    description: str
    product_url: Optional[str]
    docs_url: Optional[str]
    setup_url: Optional[str]
    configured: bool
    configurable: bool
    config_error: Optional[str]
    oauth_client: Optional[ConnectorOAuthClient]
    account_id: Optional[str]
    scopes: List[str]
    enabled: bool
    activations: Dict[str, bool]
    mcp_env_keys: List[str]
    default_scopes: List[str]
    available_scopes: List[str]
    supports_device_code: bool
    oauth_setup_fields: List[ConnectorFieldSummary]
    config_fields: List[ConnectorFieldSummary]


class ConnectorUnavailable(WireModel):
    """A catalog connector whose live state could not be read."""

    id: str
    display_name: str
    error: Literal["unavailable"]
    reason: Optional[Literal["activations_unreadable"]] = None
    path: Optional[str] = None


class ConnectorListResponse(WireModel):
    """Result of ``GET /api/connectors``."""

    connectors: List[Union[ConnectorSummary, ConnectorUnavailable]]


class ConnectorGrantsResponse(WireModel):
    """Result of ``GET /api/connectors/{id}/grants``: scopes per agent id."""

    grants: Dict[str, List[str]]


class ConnectorActivationsResponse(WireModel):
    """Result of ``GET /api/connectors/{id}/activations``: on/off per agent id."""

    activations: Dict[str, bool]


class AgentMcpServer(WireModel):
    """An MCP server a custom agent declares in its own ``mcp_servers.json``."""

    agent_id: str
    agent_name: str
    config_path: str
    server_name: str
    command: str
    args: List[str]
    disabled: bool


class AgentMcpsResponse(WireModel):
    """Result of ``GET /api/connectors/agent-mcps``."""

    agent_mcps: List[AgentMcpServer]


class ConnectorConfigureResponse(WireModel):
    """Result of ``POST /api/connectors/{id}/configure``; the keys set depend on the step.

    ``status``/``connector_id``: OAuth client saved. ``flow_id``/
    ``authorization_url``: browser sign-in started. ``provider`` through
    ``connected_at``: sign-in finished. ``configured``/``connector_id``/
    ``command``/``args``: MCP server written.
    """

    status: Optional[str] = None
    connector_id: Optional[str] = None
    flow_id: Optional[str] = None
    authorization_url: Optional[str] = None
    provider: Optional[str] = None
    account_email: Optional[str] = None
    scopes: Optional[List[str]] = None
    connected_at: Optional[float] = None
    configured: Optional[bool] = None
    command: Optional[str] = None
    args: Optional[List[str]] = None


class ConnectorTestResponse(WireModel):
    """Result of ``POST /api/connectors/{id}/test``."""

    ok: bool
    detail: str
    reason: Optional[Literal["timeout", "disabled"]] = None


class ConnectorAuthorizeResponse(WireModel):
    """Result of ``POST /api/connectors/{id}/authorize``."""

    flow_id: str
    authorization_url: str


class ConnectorDeviceAuthResponse(WireModel):
    """Result of ``POST /api/connectors/{id}/authorize-device``."""

    user_code: str
    verification_uri: str
    expires_in: int
    interval: int
    message: str


# ─────────────────────────────────────────────────────────────────
# SSE EventEmitter implementation
# ─────────────────────────────────────────────────────────────────


class _SseEmitter:
    """
    Multi-subscriber event broadcaster used by ``GET /api/connectors/events``.

    Each subscriber owns a bounded ``asyncio.Queue(maxsize=100)``; events are
    fan-outed to every subscriber. A subscriber that falls behind drops
    events instead of leaking memory (slow-client memory-leak protection).
    """

    def __init__(self):
        self._subscribers: list[asyncio.Queue] = []
        self._lock = asyncio.Lock()

    async def emit(self, event_type: str, payload: dict) -> None:
        envelope = {"type": event_type, "payload": payload}
        async with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            try:
                q.put_nowait(envelope)
            except asyncio.QueueFull:
                logger.warning(
                    "connectors-sse: dropping event %s for slow subscriber",
                    event_type,
                )

    async def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        async with self._lock:
            self._subscribers.append(q)
        return q

    async def unsubscribe(self, q: asyncio.Queue) -> None:
        async with self._lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass


_emitter = _SseEmitter()
set_emitter(_emitter)


# ─────────────────────────────────────────────────────────────────
# Exception → HTTP translation
# ─────────────────────────────────────────────────────────────────


def _raise_http_for(exc: ConnectorsError) -> HTTPException:
    if isinstance(exc, UnknownAccountError):
        return HTTPException(
            status_code=404,
            detail={
                "error": "unknown_account",
                "connector_id": exc.connector_id,
                "account": exc.account,
                "choices": exc.choices,
                "message": str(exc),
            },
        )
    if isinstance(exc, AccountChoiceRequiredError):
        return HTTPException(status_code=409, detail=exc.http_detail())
    if isinstance(exc, UnknownConnectorError):
        return HTTPException(
            status_code=404,
            detail={
                "error": "unknown_connector",
                "connector_id": exc.connector_id,
            },
        )
    if isinstance(exc, ConnectionBusyError):
        return HTTPException(
            status_code=503,
            detail={
                "error": "connection_busy",
                "connector_id": exc.provider,
                "message": str(exc),
            },
            headers={"Retry-After": "1"},
        )
    if isinstance(exc, CredentialAlreadyExistsError):
        # The connector already holds a credential; minting would re-own the
        # account. The UI turns this into "Disconnect first".
        return HTTPException(
            status_code=409,
            detail={
                "error": "credential_already_exists",
                "connector_id": exc.connector_id,
                "message": str(exc),
            },
        )
    if isinstance(exc, ConfigurationError):
        # Tagged, so a client can tell "set up this provider" from other 503s.
        return HTTPException(
            status_code=503,
            detail={"error": "not_configured", "message": str(exc)},
        )
    if isinstance(exc, InvalidConfigValueError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, ScopeNotAllowedError):
        return HTTPException(
            status_code=400,
            detail={
                "error": "scope_not_allowed",
                "agent_id": exc.agent_id,
                "connector_id": exc.connector_id,
                "scopes": exc.scopes,
            },
        )
    if isinstance(exc, AuthRequiredError):
        if exc.reason in (
            AuthRequiredError.Reason.NOT_CONNECTED,
            AuthRequiredError.Reason.REAUTH_REQUIRED,
        ):
            return HTTPException(
                status_code=401,
                detail={
                    "error": exc.reason.value,
                    "connector_id": exc.provider,
                    "agent_id": exc.agent_id,
                },
            )
        return HTTPException(
            status_code=403,
            detail={
                "error": exc.reason.value,
                "connector_id": exc.provider,
                "agent_id": exc.agent_id,
                "missing_scopes": list(exc.missing_scopes),
            },
        )
    if isinstance(exc, ConnectionRevokedError):
        return HTTPException(
            status_code=401,
            detail={"error": "connection_revoked", "connector_id": exc.provider},
        )
    if isinstance(exc, ScopeMismatchError):
        return HTTPException(
            status_code=403,
            detail={"error": "scope_mismatch", "missing_scopes": exc.missing_scopes},
        )
    if isinstance(exc, FlowInProgressError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, FlowTimeoutError):
        return HTTPException(status_code=408, detail=str(exc))
    if isinstance(exc, ConsentDeniedError):
        return HTTPException(status_code=400, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


# ─────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────


def _resolve_grant_scopes(
    request: Request,
    connector_id: str,
    agent_ids: List[str],
    *,
    enforced_only: bool = False,
) -> Dict[str, List[str]]:
    """Resolve ``[namespaced_agent_id]`` → ``{agent_id: required_scopes}`` (#2117).

    Thin wrapper over the shared ``gaia.connectors.api.resolve_declared_scopes``
    (#2603) — the CLI's ``gaia connectors connect --grant-agent`` calls the
    SAME function, so the two surfaces cannot drift. This wrapper's only job
    is translating the shared resolver's exceptions into this router's HTTP
    contract: an unknown agent → 404; an agent that declares no requirement
    for this connector → 400; a declared scope outside the connector's
    ``available_scopes`` → 400. All three would otherwise produce a connect
    that silently grants nothing (or, for the scope ceiling, too much) — the
    exact dead-end / escalation this flow removes.
    """
    if not agent_ids:
        return {}
    registry = getattr(request.app.state, "agent_registry", None)
    if registry is None:
        raise HTTPException(status_code=503, detail="Agent registry not initialized")

    try:
        return resolve_declared_scopes(
            registry, connector_id, agent_ids, enforced_only=enforced_only
        )
    except UnknownAgentError as e:
        raise HTTPException(
            status_code=404,
            detail={"error": "unknown_agent", "agent_ids": e.agent_ids},
        ) from e
    except NoDeclaredScopesError as e:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "agent_declares_no_scopes",
                "agent_id": e.agent_id,
                "connector_id": e.connector_id,
            },
        ) from e
    except ScopeNotAllowedError as e:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "scope_not_allowed",
                "agent_id": e.agent_id,
                "connector_id": e.connector_id,
                "scopes": e.scopes,
            },
        ) from e


def _signin_scopes(
    connector_id: str, scopes: List[str], grant_map: Dict[str, List[str]]
) -> List[str]:
    """What a sign-in that grants agents asks for, as the CLI's ``connect
    --grant-agent`` does: the scopes sent (or, when none, what the agents
    declare) plus the provider's identity and refresh scopes, without which
    the account has no address and Microsoft returns no refresh token. With
    no grant map the request goes through unchanged, and
    ``start_authorization``'s own D0 guard decides the empty case."""
    if not grant_map:
        return scopes
    requested = set(scopes)
    if not requested:
        for agent_scopes in grant_map.values():
            requested.update(agent_scopes)
    try:
        identity = REGISTRY.get(connector_id).default_scopes
    except KeyError:
        # Unknown connector: start_authorization names it.
        return sorted(requested)
    return sorted(requested | set(identity))


# Providers whose missing OAuth client was logged; the list is polled.
_unconfigured_logged: set = set()


def _log_unconfigured(provider_ref: str, error: Exception) -> None:
    """One INFO line per provider per run; the full setup text goes to DEBUG."""
    if provider_ref in _unconfigured_logged:
        return
    _unconfigured_logged.add(provider_ref)
    logger.info(
        "connectors: provider %s has no OAuth client set up, so it cannot "
        "connect until one is",
        provider_ref,
    )
    logger.debug("connectors: provider %s not configured: %s", provider_ref, error)


def _connector_summary(connector_id: str) -> Dict[str, Any]:
    """Build a summary dict for one connector: spec fields + live state.

    No state cache: ``configured`` / ``account_id`` / ``scopes`` are
    derived live from the source-of-truth store on every call —
    ``store.peek_connection`` (keyring) for ``oauth_pkce`` and
    ``mcp_servers.json`` for ``mcp_server``. This guarantees the catalog
    UI never shows stale data after an external change (e.g. the user
    cleared their keyring or edited mcp_servers.json by hand).

    For ``oauth_pkce`` we also probe the OAuth provider registry — if
    the provider can't be instantiated (e.g. ``GAIA_GOOGLE_CLIENT_ID``
    is unset), surface ``configurable=False`` + ``config_error="..."``
    so the AgentUI renders a friendly "needs setup" tile rather than
    letting the user click Connect and hit a 503.
    """
    spec = _spec_for(connector_id)
    custom = connector_id not in REGISTRY

    configured = False
    account_id: Optional[str] = None
    scopes: list = []
    accounts: List[Dict[str, Any]] = []
    configurable = True
    config_error: Optional[str] = None
    oauth_client: Optional[Dict[str, Any]] = None

    # TODO: when a 3rd connector type lands, push this if/elif into a
    # Handler.summary(spec) method so this becomes a single polymorphic
    # call. The same dispatch lives in cli.py:_handle_list — refactor
    # both together.
    if spec.type == "oauth_pkce":
        # Lazy import to avoid pulling provider modules at router import time.
        from gaia.connectors.providers import get as get_provider

        provider_ref = spec.oauth_provider_ref or spec.id
        try:
            get_provider(provider_ref)
        except ConfigurationError as e:
            configurable = False
            _log_unconfigured(provider_ref, e)
            _pref = provider_ref.upper()
            config_error = (
                f"OAuth credentials for {provider_ref!r} are not configured. "
                f"Set GAIA_{_pref}_CLIENT_ID and GAIA_{_pref}_CLIENT_SECRET, "
                "or use Settings → Connectors to configure them."
            )
        except KeyError:
            configurable = False
            config_error = (
                f"OAuth provider {provider_ref!r} is not registered. "
                "This is a catalog/code mismatch; please file a bug."
            )

        # Derive configured/account/scopes from the keyring blobs — that IS
        # the source of truth. ``account_id`` and ``scopes`` describe the
        # default account; ``accounts`` lists every one. Read-only.
        stored = list_accounts(provider_ref)
        accounts = [a.to_dict() for a in stored]
        default = next((a for a in stored if a.is_default), None)
        blob = (
            peek_connection(provider_ref, slot=default.slot)
            if default is not None and default.status == "ok"
            else None
        )
        configured = any(a.status == "ok" for a in stored)
        if blob is not None:
            account_id = blob.get("account_email")
            scopes = list(blob.get("scopes", []))

        # OAuth *client* status (#2104): which client the provider would
        # resolve, so Settings can render/rotate it. client_id is not a
        # secret (it ships inside desktop apps); the secret itself is
        # NEVER included — only whether one is stored.
        _env_prefix = f"GAIA_{provider_ref.upper()}"
        stored_creds = peek_provider_credentials(provider_ref) or {}
        if stored_creds.get("client_id"):
            oauth_client = {
                "source": "keyring",
                "client_id": stored_creds["client_id"],
                "has_secret": bool(stored_creds.get("client_secret")),
            }
        elif os.environ.get(f"{_env_prefix}_CLIENT_ID"):
            oauth_client = {
                "source": "env",
                "client_id": os.environ[f"{_env_prefix}_CLIENT_ID"],
                "has_secret": bool(os.environ.get(f"{_env_prefix}_CLIENT_SECRET")),
            }
        else:
            oauth_client = {"source": None, "client_id": None, "has_secret": False}

    # ``enabled`` is meaningful only for ``mcp_server`` connectors. We
    # default to ``True`` for both not-configured connectors AND OAuth so
    # the UI doesn't render a "Disabled" pill where the concept doesn't
    # apply.
    enabled = True

    if spec.type == "mcp_server":
        configured = is_mcp_server_configured(spec.id)
        if configured:
            try:
                entry = _read_mcp_servers_json().get(spec.id, {})
                enabled = not entry.get("disabled", False)
            except ConnectorsError as e:
                # Corrupt mcp_servers.json — log loudly so the user has
                # a path to a fix, but don't crash the whole catalog
                # list (one bad entry would make every tile unavailable).
                logger.warning(
                    "connectors-summary: cannot read mcp_servers.json for "
                    "%s (%s); rendering tile with default enabled=true",
                    spec.id,
                    e,
                )

    # Activations ledger snapshot (issue #1005). Read-only here; the
    # frontend toggles each entry via PUT/DELETE
    # /api/connectors/{id}/activations/{agent_id} — mutating routes
    # accept ``mcp_server`` connectors only (see ``_require_mcp_server``).
    # The dict is always returned (empty ``{}`` for OAuth) so the response
    # shape stays uniform across connector types.
    # A user-added server also shows the flagship's default: on until decided.
    activations = (
        effective_activations(spec.id)
        if spec.type == "mcp_server"
        else list_agent_activations(spec.id)
    )

    return {
        "id": spec.id,
        "display_name": spec.display_name,
        "icon": spec.icon,
        "category": spec.category,
        "tier": spec.tier,
        "type": spec.type,
        "description": spec.description,
        "product_url": spec.product_url,
        "docs_url": spec.docs_url,
        "setup_url": spec.setup_url,
        "configured": configured,
        # A server the user added to mcp_servers.json themselves: it can be
        # switched on or off, but has no setup form and is removed in that file.
        "custom": custom,
        "configurable": configurable,
        "config_error": config_error,
        "oauth_client": oauth_client,
        # The default account's address (the field predates several accounts).
        "account_id": account_id,
        # Every stored account: {account_id, email, status, is_default}.
        "accounts": accounts,
        "scopes": scopes,
        "enabled": enabled,
        "activations": activations,
        "mcp_env_keys": list(spec.mcp_env_keys),
        "default_scopes": list(spec.default_scopes),
        "available_scopes": list(spec.available_scopes),
        # Device-code capability (#1275): lets the UI offer "sign in with a
        # code" (no browser redirect / no Azure app registration).
        "supports_device_code": spec.supports_device_code,
        # OAuth setup form (e.g. Google client_id/client_secret) — empty
        # tuple for connectors that don't need first-time provider creds.
        "oauth_setup_fields": [_field_summary(f) for f in spec.oauth_setup_fields],
        # Label, example and help for each ``mcp_env_keys`` entry.
        "config_fields": [_field_summary(f) for f in spec.config_schema],
        # GAIA can create the credential itself (see the /generate route),
        # so the tile offers "Generate" beside the paste field.
        "can_generate": spec.mcp_mint is not None,
    }


def _field_summary(f: ConfigField) -> Dict[str, Any]:
    return {
        "key": f.key,
        "label": f.label,
        "kind": f.kind,
        "required": f.required,
        "placeholder": f.placeholder,
        "help_md": f.help_md,
        "prefix": f.prefix,
    }


# ─────────────────────────────────────────────────────────────────
# Read-only endpoints (no CSRF guard)
# ─────────────────────────────────────────────────────────────────


@router.get("", response_model=ConnectorListResponse, response_model_exclude_unset=True)
@router.get(
    "/", response_model=ConnectorListResponse, response_model_exclude_unset=True
)
async def list_connectors() -> Dict[str, Any]:
    """Return catalog specs merged with live state for all connectors."""
    specs = REGISTRY.all()
    try:
        specs = specs + custom_mcp_specs()
    except ConnectorsError as exc:
        # An unreadable mcp_servers.json must not hide the catalog.
        logger.warning("connectors-list: user-added MCP servers not listed: %s", exc)
    # Every summary reads the same ledger; a corrupt one is fixed by deleting it, so name it.
    ledger_cause: Dict[str, Any] = {}
    try:
        load_activations()
    except ActivationsLedgerCorrupt as exc:
        logger.warning("connectors-list: %s", exc)
        ledger_cause = {"reason": "activations_unreadable", "path": str(exc.path)}
    except ConnectorsError as exc:
        # Unreadable but not corrupt (e.g. permissions): deleting it is the wrong advice.
        logger.warning("connectors-list: %s", exc)
    summaries: List[Dict[str, Any]] = []
    for s in specs:
        try:
            summaries.append(_connector_summary(s.id))
        except Exception as exc:
            logger.warning(
                "connectors-list: summary failed for %s (%s)", s.id, type(exc).__name__
            )
            summaries.append(
                {
                    "id": s.id,
                    "display_name": s.display_name,
                    "error": "unavailable",
                    **ledger_cause,
                }
            )
    return {"connectors": summaries}


@router.get("/events")
async def connector_events() -> StreamingResponse:
    """Long-lived SSE stream of connector lifecycle events.

    Event types:
      - ``connector.configured``        ({connector_id, account_id})
      - ``connector.disconnected``      ({connector_id, account_id?,
        account_email?, remaining_accounts, revoke_*})
      - ``connector.account.changed``   ({connector_id, account_id, is_default})
      - ``connector.tested``            ({connector_id, ok, detail})
      - ``connector.enabled``           ({connector_id})
      - ``connector.disabled``          ({connector_id})
      - ``connector.oauth.completed``   ({connector_id, account_email,
        account_id, added, is_default, requested_account_id})
      - ``connector.oauth.error``       ({connector_id, error})
      - ``connector.grant.changed``     ({connector_id, agent_id, scopes})
      - ``connector.activation.changed`` ({connector_id, agent_id, active})
    """
    queue = await _emitter.subscribe()

    async def gen() -> AsyncIterator[bytes]:
        try:
            while True:
                envelope = await queue.get()
                yield f"data: {json.dumps(envelope)}\n\n".encode("utf-8")
        finally:
            await _emitter.unsubscribe(queue)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


@router.get("/_debug", dependencies=[Depends(refuse_on_device_listener)])
async def debug_state() -> Dict[str, Any]:
    """Diagnostics endpoint, gated by ``GAIA_DEBUG=1``."""
    if os.environ.get("GAIA_DEBUG") != "1":
        raise HTTPException(status_code=404, detail="Not Found")

    from gaia.connectors.providers import _registry as provider_registry

    # Resolved now, like every grant write; the import-time constant goes stale.
    grants_file = _grants_path()
    grants_writable = False
    try:
        grants_file.parent.mkdir(parents=True, exist_ok=True)
        grants_writable = os.access(str(grants_file.parent), os.W_OK)
    except OSError as e:
        logger.warning("Grants folder %s is not usable: %s", grants_file.parent, e)

    # Derive configured ids live by walking the catalog and asking the
    # source-of-truth store for each type.
    configured_ids: list[str] = []
    for spec in REGISTRY.all():
        summary = _connector_summary(spec.id)
        if summary["configured"]:
            configured_ids.append(spec.id)

    return {
        "provider_registered": "google" in provider_registry,
        "env_var_present": bool(os.environ.get("GAIA_GOOGLE_CLIENT_ID")),
        "keyring_backend_class": type(keyring.get_keyring()).__name__,
        "grants_path": str(grants_file),
        "grants_path_writable": grants_writable,
        "in_flight_flow_count": len(_flow_pending),
        "catalog_size": len(REGISTRY.all()),
        "configured_ids": configured_ids,
    }


@router.get(
    "/agent-mcps", response_model=AgentMcpsResponse, response_model_exclude_unset=True
)
async def list_agent_mcps(request: Request) -> Dict[str, Any]:
    """Return MCP servers declared by custom-Python agents (#1020).

    Scans each registered custom agent's ``mcp_servers.json`` (if present) and
    returns a flat sorted list of server entries.  Servers are sorted: enabled
    first (alphabetical), then disabled (alphabetical).

    These entries are read-only — they are controlled by each agent's local
    config file, not the global connectors framework.  The UI renders them in a
    separate "Custom agent servers" section with no toggle or disconnect action.
    """
    registry = getattr(request.app.state, "agent_registry", None)
    if registry is None:
        # Registry not yet initialised (e.g. test client without lifespan).
        return {"agent_mcps": []}

    servers: List[Dict[str, Any]] = []

    for reg in registry.list():
        if reg.source != "custom_python" or reg.agent_dir is None:
            continue
        config_path = reg.agent_dir / "mcp_servers.json"
        if not config_path.exists():
            continue
        try:
            with open(config_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict):
                raise ValueError(
                    f"top-level JSON must be an object, got {type(raw).__name__}"
                )
            mcp_servers_data = raw.get("mcpServers", raw.get("servers", {}))
            if not isinstance(mcp_servers_data, dict):
                raise ValueError("'mcpServers' must be an object")
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "agent-mcps: failed to read %s for agent %r: %s",
                config_path,
                reg.id,
                exc,
            )
            continue

        for server_name, server_cfg in mcp_servers_data.items():
            if not isinstance(server_cfg, dict):
                logger.warning(
                    "agent-mcps: skipping non-object server %r in %s",
                    server_name,
                    config_path,
                )
                continue
            raw_args = server_cfg.get("args", [])
            args = [str(a) for a in raw_args] if isinstance(raw_args, list) else []
            servers.append(
                {
                    "agent_id": reg.id,
                    "agent_name": reg.name,
                    "config_path": str(config_path),
                    "server_name": server_name,
                    "command": str(server_cfg.get("command", "")),
                    "args": args,
                    "disabled": bool(server_cfg.get("disabled", False)),
                }
            )

    # Enabled (disabled=False) first, then disabled; alphabetical within each group.
    servers.sort(key=lambda s: (s["disabled"], s["server_name"].lower()))

    return {"agent_mcps": servers}


# Eval-only: the gaia_email scenarios' offline fixture mailbox. Registered
# before the /{connector_id} routes, which would otherwise capture the path.


class EvalMailboxRequest(BaseModel):
    attached: bool


def _eval_mailbox_state() -> Dict[str, Any]:
    from gaia.agents.tools._email import fixture

    path = fixture.fixture_path()
    if not path:
        raise HTTPException(
            status_code=403,
            detail=(
                "the eval fixture mailbox is off — start the backend with "
                f"{fixture.EVAL_MAILBOX_ENV}=<path to .mbox> (built by "
                "tests/fixtures/gaia/email/build_mailbox.py). Eval-only."
            ),
        )
    return {
        "path": path,
        "exists": Path(path).expanduser().is_file(),
        "attached": fixture.is_attached(),
    }


@router.get("/eval-mailbox", dependencies=[Depends(refuse_on_device_listener)])
async def get_eval_mailbox() -> Dict[str, Any]:
    return _eval_mailbox_state()


@router.post(
    "/eval-mailbox",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
)
async def set_eval_mailbox(body: EvalMailboxRequest) -> Dict[str, Any]:
    """Attach or detach the fixture for sessions that start reading mail next."""
    from gaia.agents.tools._email import fixture

    _eval_mailbox_state()
    fixture.set_attached(body.attached)
    return _eval_mailbox_state()


@router.get(
    "/{connector_id}/grants",
    response_model=ConnectorGrantsResponse,
    response_model_exclude_unset=True,
)
async def get_grants(connector_id: str) -> Dict[str, Any]:
    return {"grants": list_agent_grants(connector_id)}


@router.get(
    "/{connector_id}/activations",
    response_model=ConnectorActivationsResponse,
    response_model_exclude_unset=True,
)
async def get_activations(connector_id: str) -> Dict[str, Any]:
    if _custom_spec(connector_id) is not None:
        return {"activations": effective_activations(connector_id)}
    return {"activations": list_agent_activations(connector_id)}


@router.get(
    "/{connector_id}",
    response_model=ConnectorSummary,
    response_model_exclude_unset=True,
)
async def get_connector(connector_id: str) -> Dict[str, Any]:
    try:
        return _connector_summary(connector_id)
    except HTTPException:
        raise
    except KeyError:
        raise HTTPException(
            status_code=404, detail=f"Unknown connector: {connector_id!r}"
        )
    except Exception as exc:
        logger.warning(
            "connectors-get: summary failed for %s (%s)",
            connector_id,
            type(exc).__name__,
        )
        raise HTTPException(status_code=500, detail="Connector unavailable")


# ─────────────────────────────────────────────────────────────────
# Mutating endpoints (CSRF-guarded, plan amendment A8)
# ─────────────────────────────────────────────────────────────────


@router.post(
    "/{connector_id}/configure",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
    response_model=ConnectorConfigureResponse,
    response_model_exclude_unset=True,
)
async def configure_connector(
    request: Request, connector_id: str, body: ConfigureRequest
) -> Dict[str, Any]:
    """Configure a connector — stores credentials and (for MCP servers) writes mcp_servers.json.

    For the first-run OAuth "Save & Connect" path, ``config.grant_agents`` (a
    list of namespaced agent ids) is resolved to a ``{agent_id: scopes}`` map so
    the mailbox is granted to those agents when the flow completes (#2117) — the
    same behaviour as the plain ``authorize`` path.
    """
    # Connecting needs the key store, so it may ask the OS to unlock it again.
    retry_keyring()
    config = dict(body.config)
    raw_grant_agents = config.get("grant_agents")
    if raw_grant_agents:
        config["grant_agents"] = _resolve_grant_scopes(
            request, connector_id, list(raw_grant_agents)
        )
        config["scopes"] = _signin_scopes(
            connector_id, list(config.get("scopes") or []), config["grant_agents"]
        )
    try:
        result = await configure(connector_id, config)
    except KeyError:
        raise HTTPException(
            status_code=404, detail=f"Unknown connector: {connector_id!r}"
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    await _emitter.emit(
        "connector.configured",
        {"connector_id": connector_id, "account_id": result.get("account_id")},
    )
    return result


@router.post(
    "/{connector_id}/generate",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
)
async def generate_connector_credential(connector_id: str) -> Dict[str, Any]:
    """Create a connector's credential, store it, and return it once.

    The returned ``key`` is the only time it leaves the keyring: the UI shows
    it for the user to copy, then drops it. Minting over an existing key is
    refused with 409 — a new key is a new owner.
    """
    spec = _spec_for(connector_id)
    if spec.mcp_mint is None:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{connector_id!r} does not support generating a credential. "
                "Paste one instead."
            ),
        )
    # A connect-time mint needs the key store, which may have locked itself.
    retry_keyring()
    try:
        result = await generate(connector_id)
    except KeyError:
        raise HTTPException(
            status_code=404, detail=f"Unknown connector: {connector_id!r}"
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    await _emitter.emit(
        "connector.configured",
        {"connector_id": connector_id, "account_id": None},
    )
    return result


@router.post(
    "/{connector_id}/test",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
    response_model=ConnectorTestResponse,
    response_model_exclude_unset=True,
)
async def test_connector(connector_id: str) -> Dict[str, Any]:
    """Run the health check for a connector."""
    retry_keyring()
    try:
        custom = _custom_spec(connector_id)
        if custom is not None:
            result = await _HANDLER_REGISTRY["mcp_server"].test(custom)
        else:
            result = await health_check(connector_id)
    except KeyError:
        raise HTTPException(
            status_code=404, detail=f"Unknown connector: {connector_id!r}"
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    await _emitter.emit(
        "connector.tested",
        {
            "connector_id": connector_id,
            "ok": result.get("ok"),
            "detail": result.get("detail"),
        },
    )
    return result


@router.delete(
    "/{connector_id}", status_code=204, dependencies=[Depends(_require_ui_header)]
)
async def disconnect_connector(
    connector_id: str, all_accounts: bool = Query(False, alias="all")
) -> Response:
    """Disconnect a connector — removes credentials and (for MCP) removes it
    from mcp_servers.json.

    An OAuth connector with several accounts answers 409
    ``account_choice_required`` with the ``choices``: remove one with
    ``DELETE /{connector_id}/accounts/{account_id}``, or every one with
    ``?all=true``.
    """
    try:
        revoke_result = await disconnect(connector_id, all_accounts=all_accounts)
    except KeyError:
        raise HTTPException(
            status_code=404, detail=f"Unknown connector: {connector_id!r}"
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    # #2591: carry the provider-side revoke outcome on the SSE event (never
    # present a bare "disconnected" that reads as a full revoke when only
    # the local credential was cleared). ``revoke_result`` is ``None`` for
    # handler types with no remote-revoke concept (e.g. MCP servers).
    await _emitter.emit(
        "connector.disconnected",
        {"connector_id": connector_id, **(revoke_result or {})},
    )
    return Response(status_code=204)


@router.delete(
    "/{connector_id}/accounts/{account_id}",
    status_code=204,
    dependencies=[Depends(_require_ui_header)],
)
async def disconnect_account(connector_id: str, account_id: str) -> Response:
    """Disconnect one account of an OAuth connector (``account_id`` is its
    stable id or address). The other accounts keep working, and agent grants
    are kept until the last account goes."""
    try:
        revoke_result = await disconnect(connector_id, account_id=account_id)
    except KeyError:
        raise HTTPException(
            status_code=404, detail=f"Unknown connector: {connector_id!r}"
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    await _emitter.emit(
        "connector.disconnected",
        {"connector_id": connector_id, **(revoke_result or {})},
    )
    return Response(status_code=204)


@router.patch(
    "/{connector_id}/accounts/{account_id}",
    dependencies=[Depends(_require_ui_header)],
)
async def update_account(
    connector_id: str, account_id: str, body: AccountUpdateRequest
) -> Dict[str, Any]:
    """Make one account the connector's default. Returns ``{"accounts": [...]}``."""
    if not body.is_default:
        raise HTTPException(
            status_code=400,
            detail=(
                "is_default can only be set to true. To change the default, "
                "make another account the default."
            ),
        )
    if connector_id not in REGISTRY:
        raise HTTPException(
            status_code=404, detail=f"Unknown connector: {connector_id!r}"
        )
    try:
        chosen = await asyncio.to_thread(
            connections.set_default_account, connector_id, account_id
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e
    await _emitter.emit(
        "connector.account.changed",
        {
            "connector_id": connector_id,
            "account_id": chosen.account_id,
            "is_default": True,
        },
    )
    return {"accounts": [a.to_dict() for a in list_accounts(connector_id)]}


async def _set_connector_enabled(connector_id: str, enabled: bool) -> Dict[str, Any]:
    """Shared implementation for ``POST /{id}/enable`` and ``POST /{id}/disable``.

    The toggle is meaningful only for ``mcp_server`` connectors that have
    already been configured. Unknown ids → 404; non-MCP types → 400; not-yet-
    configured ids → bubble up the handler's ``ConnectorsError`` as 500.

    On success, emits ``connector.enabled`` or ``connector.disabled`` on the
    SSE stream and returns the updated connector summary.
    """
    spec = _spec_for(connector_id)

    if spec.type != "mcp_server":
        raise HTTPException(
            status_code=400,
            detail=(
                f"Connector type {spec.type!r} does not support enable/disable. "
                "Only mcp_server connectors can be toggled."
            ),
        )

    if not is_mcp_server_configured(connector_id):
        raise HTTPException(
            status_code=404,
            detail=(
                f"Connector {connector_id!r} is not configured. "
                "Configure it before toggling its enabled state."
            ),
        )

    handler = _HANDLER_REGISTRY.get("mcp_server")
    if handler is None:  # pragma: no cover — handler registers at import time
        raise HTTPException(status_code=500, detail="MCP handler not registered")

    try:
        await handler.set_enabled(connector_id, enabled)
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    event_name = "connector.enabled" if enabled else "connector.disabled"
    await _emitter.emit(event_name, {"connector_id": connector_id})
    return _connector_summary(connector_id)


@router.post(
    "/{connector_id}/enable",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
    response_model=ConnectorSummary,
    response_model_exclude_unset=True,
)
async def enable_connector(connector_id: str) -> Dict[str, Any]:
    """Enable a previously-disabled MCP connector; open chats get it next message."""
    return await _set_connector_enabled(connector_id, True)


@router.post(
    "/{connector_id}/disable",
    dependencies=[Depends(_require_ui_header)],
    response_model=ConnectorSummary,
    response_model_exclude_unset=True,
)
async def disable_connector(connector_id: str) -> Dict[str, Any]:
    """Disable a configured MCP connector without clearing its credentials."""
    return await _set_connector_enabled(connector_id, False)


@router.post(
    "/{connector_id}/authorize",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
    response_model=ConnectorAuthorizeResponse,
    response_model_exclude_unset=True,
)
async def authorize(
    request: Request, connector_id: str, body: AuthorizeRequest
) -> Dict[str, Any]:
    """Start an OAuth PKCE flow. Returns {flow_id, authorization_url}.

    When ``grant_agents`` is present, the named agents are granted this
    connector (with their declared REQUIRED_CONNECTORS scopes) the moment the
    OAuth exchange succeeds — connecting a mailbox grants it to the email agent
    in the same flow (#2117). Scope resolution happens up front so an unknown
    or non-declaring agent fails the request before any browser step.

    ``add_account: true`` shows the provider's account picker to add another
    account. ``account: "<account_id or address>"`` reconnects that account.
    Whichever account signs in, an existing one is updated in place and a new
    one is added; ``connector.oauth.completed`` names it (``account_id``) and
    says whether it was ``added``.
    """
    retry_keyring()
    grant_map = _resolve_grant_scopes(request, connector_id, body.grant_agents)
    try:
        return await connections.start_authorization(
            connector_id,
            scopes=_signin_scopes(connector_id, body.scopes, grant_map),
            grant_agents=grant_map or None,
            add_account=body.add_account,
            account=body.account,
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e


# Keeps background device-poll tasks referenced so they aren't garbage
# collected mid-flight (asyncio holds only weak refs to bare tasks).
_device_poll_tasks: set = set()


@router.post(
    "/{connector_id}/authorize-device",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
    response_model=ConnectorDeviceAuthResponse,
    response_model_exclude_unset=True,
)
async def authorize_device(
    request: Request, connector_id: str, body: AuthorizeRequest
) -> Dict[str, Any]:
    """Start a device-code flow (no browser redirect / no Azure app needed).

    Returns ``{user_code, verification_uri, expires_in, interval, message}`` for
    the UI to display. Unlike the browser flow there is no loopback callback, so
    the server kicks off a background poller; on completion ``poll_device_flow``
    emits ``connector.oauth.completed`` (and ``connection.connected``) over the
    same SSE stream the UI already watches, and this endpoint emits
    ``connector.oauth.error`` if it fails. ``grant_agents`` are resolved up front
    and committed atomically on success, mirroring ``authorize``.

    The ``device_code`` is intentionally NOT returned — it is a bearer-equivalent
    for polling and the server owns the poll loop.
    """
    retry_keyring()
    grant_map = _resolve_grant_scopes(request, connector_id, body.grant_agents)
    try:
        info = await connections.start_device_flow(
            connector_id,
            scopes=_signin_scopes(connector_id, body.scopes, grant_map),
            add_account=body.add_account,
            account=body.account,
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    async def _poll_and_emit() -> None:
        try:
            # poll_device_flow emits connector.oauth.completed itself on success.
            await connections.poll_device_flow(
                connector_id,
                info["device_code"],
                scopes=info["scopes"],
                interval=info["interval"],
                expires_in=info["expires_in"],
                grant_agents=grant_map or None,
                intent=info["intent"],
            )
        except ConnectorsError as e:
            await _emitter.emit(
                "connector.oauth.error",
                {"connector_id": connector_id, "error": str(e)},
            )
        except Exception:  # noqa: BLE001 — surface, don't crash the loop
            # Unexpected (non-ConnectorsError) failure: keep the detail in the
            # server log, emit a generic message so an arbitrary exception
            # string never reaches the client over SSE.
            logger.exception("device-flow poll failed for %s", connector_id)
            await _emitter.emit(
                "connector.oauth.error",
                {
                    "connector_id": connector_id,
                    "error": "Device-code sign-in failed unexpectedly. "
                    "Check the server logs and try again.",
                },
            )

    task = asyncio.create_task(_poll_and_emit())
    _device_poll_tasks.add(task)
    task.add_done_callback(_device_poll_tasks.discard)

    return {
        "user_code": info["user_code"],
        "verification_uri": info["verification_uri"],
        "expires_in": info["expires_in"],
        "interval": info["interval"],
        "message": info["message"],
    }


@router.delete(
    "/_flows/{flow_id}", status_code=204, dependencies=[Depends(_require_ui_header)]
)
async def cancel_flow_endpoint(flow_id: str) -> Response:
    """Cancel a pending OAuth flow without waiting for the callback."""
    await connections.cancel_flow(flow_id)
    return Response(status_code=204)


class GrantSaved(WireModel):
    """The agent's grant on the connector, as saved."""

    connector_id: str
    agent_id: str
    scopes: List[str]


class ActivationSaved(WireModel):
    """The agent is active on the connector; ``auto_granted`` when a grant was made too."""

    connector_id: str
    agent_id: str
    active: Literal[True]
    auto_granted: bool


@router.put(
    "/{connector_id}/grants/{agent_id:path}",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
    response_model=GrantSaved,
    response_model_exclude_unset=True,
)
async def put_grant(
    connector_id: str, agent_id: str, body: GrantRequest
) -> Dict[str, Any]:
    """Write the per-agent grant ledger for ``(connector_id, agent_id)``.

    ``grants.grant_agent`` owns both authorization gates — unknown connector
    and out-of-ceiling scopes — so this route and the CLI cannot drift. Here we
    only translate them, via ``_raise_http_for``: 404 ``unknown_connector`` for
    an id the catalog does not publish (matching ``_require_mcp_server`` two
    routes down), and the same 400 ``scope_not_allowed`` body the authorize
    route already returns.
    """
    try:
        # Off the loop: the save can wait on a program that has the file open.
        await asyncio.to_thread(grant_agent, connector_id, agent_id, body.scopes)
    except ConnectorsError as e:
        raise _raise_http_for(e) from e
    await _emitter.emit(
        "connector.grant.changed",
        {"connector_id": connector_id, "agent_id": agent_id, "scopes": body.scopes},
    )
    return {"connector_id": connector_id, "agent_id": agent_id, "scopes": body.scopes}


@router.delete(
    "/{connector_id}/grants/{agent_id:path}",
    status_code=204,
    dependencies=[Depends(_require_ui_header)],
)
async def delete_grant(connector_id: str, agent_id: str) -> Response:
    await asyncio.to_thread(revoke_agent_grant, connector_id, agent_id)
    await _emitter.emit(
        "connector.grant.changed",
        {"connector_id": connector_id, "agent_id": agent_id, "scopes": []},
    )
    return Response(status_code=204)


# ─────────────────────────────────────────────────────────────────
# Activations endpoints (issue #1005)
#
# Activations gate MCP tool visibility (``MCPClientManager.tools_for_agent``).
# The PUT/DELETE routes accept ``mcp_server`` connectors only — OAuth
# connectors have no MCP tool surface and are rejected with HTTP 400 via
# ``_require_mcp_server``. The GET route is type-agnostic so frontends
# that fetch indiscriminately keep working (returns ``{}`` for OAuth).
# ─────────────────────────────────────────────────────────────────


@router.put(
    "/{connector_id}/activations/{agent_id:path}",
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
    response_model=ActivationSaved,
    response_model_exclude_unset=True,
)
async def put_activation(
    connector_id: str, agent_id: str, body: ActivationRequest
) -> Dict[str, Any]:
    """Activate ``agent_id`` for ``connector_id``.

    Auto-grants when no grant exists and ``body.scopes`` is provided.
    Returns 400 if no grant exists and the body omits scopes — the
    frontend must look up REQUIRED_CONNECTORS scopes for the agent and
    pass them in.
    """
    _require_mcp_server(connector_id)
    try:
        auto_granted = await activate_connector_for_agent(
            connector_id, agent_id, scopes_for_grant=body.scopes
        )
    except ConfigurationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    if auto_granted:
        # Auto-grant fired — also surface the grant change so subscribed
        # UIs refresh both panels.
        await _emitter.emit(
            "connector.grant.changed",
            {
                "connector_id": connector_id,
                "agent_id": agent_id,
                "scopes": list(body.scopes or []),
            },
        )
    # ``connector.activation.changed`` is emitted by ``api.activate`` so CLI,
    # SDK, and HTTP callers all notify through one path (#1226).
    return {
        "connector_id": connector_id,
        "agent_id": agent_id,
        "active": True,
        "auto_granted": auto_granted,
    }


@router.delete(
    "/{connector_id}/activations/{agent_id:path}",
    status_code=204,
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
)
async def delete_activation(connector_id: str, agent_id: str) -> Response:
    """Deactivate ``agent_id`` for ``connector_id``. Idempotent.

    Non-destructive — the grant is preserved so a later re-activate is
    one click. To wipe the grant call ``DELETE
    /api/connectors/{id}/grants/{agent_id}`` instead.
    """
    # Route through ``api.deactivate`` so the MCP-only guard and the
    # ``connector.activation.changed`` emit fire on one path for all callers
    # (#1226). Previously this called the bare ledger function and emitted
    # inline, bypassing the guard.
    _require_mcp_server(connector_id)
    await deactivate_connector_for_agent(connector_id, agent_id)
    return Response(status_code=204)


# ─────────────────────────────────────────────────────────────────
# Forwarded pre-authenticated connections — /v1/connections (#1292)
#
# A consuming app that ALREADY authenticated a user FORWARDS that connection
# to GAIA. GAIA persists it and acts on the mailbox as the host app's client —
# no second OAuth. Read routes return metadata only (secrets masked); the POST
# requires the X-Gaia-UI CSRF header; the whole surface is localhost-bound /
# tunnel-token-gated by the UI server.
# ─────────────────────────────────────────────────────────────────


def _require_oauth_provider(provider: str) -> None:
    """404 for a name that isn't an OAuth connector, before the keyring is touched."""
    from gaia.connectors.providers import _registry as provider_registry

    known = {s.id for s in REGISTRY.all() if s.type == "oauth_pkce"}
    known |= set(provider_registry)
    if provider not in known:
        shown = provider if len(provider) <= 80 else provider[:80] + "…"
        raise HTTPException(
            status_code=404,
            detail=f"Unknown OAuth provider {shown!r}. Known: {sorted(known)}",
        )


@forwarded_router.post(
    "/{provider}",
    status_code=201,
    dependencies=[Depends(_require_ui_header), Depends(refuse_on_device_listener)],
)
async def forward_connection(
    request: Request, provider: str, body: ForwardConnectionRequest
) -> Dict[str, Any]:
    """Persist a forwarded grant — no browser/consent step (AC1, AC3, AC4).

    Fails loudly: empty client_id/refresh_token → 422 (pydantic ``min_length``);
    insecure keyring backend → 500; missing required scopes → 403 +
    ``missing_scopes``. Returns a metadata-only summary — never the refresh
    token or client secret.

    Required scopes are resolved from the granted agents' ``REQUIRED_CONNECTORS``
    declarations via the same shared ``_resolve_grant_scopes`` used by
    ``configure``/``authorize``/``authorize-device`` (#2606) — one resolver so
    the two surfaces cannot drift. An agent that is registered but declares no
    requirement for ``provider`` is rejected with 400 ``agent_declares_no_scopes``
    rather than silently granting it zero required scopes.
    """
    _require_oauth_provider(provider)
    # A host that forwards mail only must keep working without calendar scope.
    grant_map = _resolve_grant_scopes(
        request, provider, body.grant_agents, enforced_only=True
    )
    required: set[str] = set()
    for scopes in grant_map.values():
        required.update(scopes)

    try:
        # Off the loop: it waits on the connection lock, which a refresh on
        # this same loop may hold.
        summary = await asyncio.to_thread(
            connections.import_forwarded_connection,
            provider=provider,
            client_id=body.client_id,
            client_secret=body.client_secret,
            refresh_token=body.refresh_token,
            scopes=body.scopes,
            account_email=body.account_email,
            grant_agents=body.grant_agents,
            required_scopes=sorted(required),
        )
    except ConnectorsError as e:
        raise _raise_http_for(e) from e

    await _emitter.emit(
        "connector.configured",
        {"connector_id": provider, "account_id": summary.get("account_email")},
    )
    return summary


@forwarded_router.get("")
@forwarded_router.get("/")
async def list_forwarded_connections() -> Dict[str, Any]:
    """List persisted connections — metadata only, secrets omitted (AC4)."""
    return {"connections": connections.list_connections()}


@forwarded_router.get("/{provider}")
async def get_forwarded_connection(
    provider: str, account: Optional[str] = None
) -> Dict[str, Any]:
    """Return one connected account's metadata (the default account unless
    ``?account=<account_id or address>`` names another), or 404 — secrets
    omitted (AC4)."""
    _require_oauth_provider(provider)
    try:
        entry = connections.get_connection(provider, account)
    except ConnectorsError as e:
        raise _raise_http_for(e) from e
    if entry is None:
        raise HTTPException(
            status_code=404, detail=f"No connection for provider {provider!r}"
        )
    return entry


@forwarded_router.delete(
    "/{provider}", status_code=204, dependencies=[Depends(_require_ui_header)]
)
async def revoke_forwarded_connection(provider: str) -> Response:
    """Revoke a forwarded connection: clear every account's refresh token, the
    forwarded OAuth client credentials, every per-agent grant, and the cached
    provider / token state (AC4). Idempotent."""
    from gaia.connectors.grants import revoke_all_grants_for
    from gaia.connectors.providers import _registry as _provider_registry
    from gaia.connectors.store import clear_provider_credentials
    from gaia.connectors.tokens import _cache as _token_cache

    _require_oauth_provider(provider)
    # #2591: call the async core directly — this handler is already on the
    # event loop, and ``revoke_connection``'s sync wrapper would raise
    # rather than let a nested loop deadlock.
    revoke_result = await connections.revoke_connection_async(
        provider, all_accounts=True
    )
    await asyncio.to_thread(clear_provider_credentials, provider)
    await asyncio.to_thread(revoke_all_grants_for, provider)
    _provider_registry.pop(provider, None)
    for key in [k for k in _token_cache if k[0] == provider]:
        _token_cache.pop(key, None)

    await _emitter.emit(
        "connector.disconnected", {"connector_id": provider, **revoke_result}
    )
    return Response(status_code=204)
