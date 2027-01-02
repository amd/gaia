# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Who may call each Agent UI route, decided by the listener a request reached.

Every route is in exactly one class, and ``test_every_route_is_classified``
fails for a route nobody has decided about:

* ``pc``: the PC running GAIA only (``require_local_pc``).
* ``not_on_listener``: stays on the PC; never a paired device
  (``refuse_on_device_listener``, or nothing opens it to devices).
* ``remote``: the PC and allowed devices (``open_to_devices``).
* ``web``: the web UI and the API docs, which the device listener never serves.
* ``pair``: the pairing redemption, only on the device listener, with no token.
* ``device_self``: a paired device unpairing itself, pending or allowed.
* ``pc_or_device``: the PC or an allowed device, never the tunnel
  (``require_pc_or_allowed_device``).
* ``device``: an allowed device acting on itself (``require_allowed_device``).

A route is closed to devices until its own dependencies open it, so a route
added without deciding stays on the PC; ``test_a_new_route_stays_on_the_pc``
proves that default.
"""

from __future__ import annotations

import re

import pytest
from fastapi import Depends
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.routing import Mount

from gaia.config import GaiaConfig
from gaia.ui import security
from gaia.ui.devices.access import DeviceAccess
from gaia.ui.devices.listener import DeviceGate
from gaia.ui.devices.routes import DeviceRouteTable
from gaia.ui.security import (
    DEVICE_SCOPE_KEY,
    LAN_LISTENER,
    LISTENER_SCOPE_KEY,
    DevicePrincipal,
    ListenerScopeMiddleware,
    open_to_devices,
)
from gaia.ui.server import create_app

pytestmark = pytest.mark.allow_network  # TestClient only; nothing leaves the machine

PC = ("127.0.0.1", 50000)

PC_ONLY = {
    "DELETE /api/agents/{agent_id}",
    "DELETE /api/automations/{ref}",
    "DELETE /api/devices/feature",
    "DELETE /api/devices/listener",
    "DELETE /api/devices/routes/{kind}",
    "DELETE /api/skills/{name}",
    "GET /api/automations",
    "GET /api/automations/deliveries",
    "GET /api/devices/feature",
    "GET /api/messaging/discord",
    "PATCH /api/schedules/{name:path}",
    "POST /api/agent-programs/{program_id}/download",
    "POST /api/agents/install",
    "POST /api/auth/launch-code",
    "POST /api/automations/deliveries/{delivery_id}/{mark}",
    "POST /api/automations/{ref}/{action}",
    "POST /api/devices/feature",
    "POST /api/devices/listener",
    "POST /api/devices/pairing",
    "POST /api/devices/pairing/reset",
    "POST /api/devices/routes/{kind}",
    "POST /api/devices/{device_id}/allow",
    "POST /api/feedback",
    "POST /api/feedback/preview",
    "GET /api/feedback/offer",
    "POST /api/gpu-memory/apply",
    "POST /api/gpu-memory/revert",
    "POST /api/messaging/discord/connect",
    "POST /api/messaging/discord/disconnect",
    "POST /api/messaging/discord/forget-always",
    "POST /api/messaging/discord/pair",
    "POST /api/messaging/discord/restart",
    "POST /api/messaging/discord/start",
    "POST /api/messaging/discord/stop",
    "POST /api/schedules",
    "POST /api/schedules/{name:path}/run",
    "POST /api/setup/models-folder",
    "POST /api/setup/npu/memlock-fix",
    "POST /api/spending/allow-month",
    "POST /api/system/window-visibility",
    "PUT /api/chat/permissions",
    "PUT /api/harness",
    "PUT /api/sessions/{session_id}/artifacts/content",
}

NOT_ON_LISTENER = {
    "DELETE /api/connectors/{connector_id}/activations/{agent_id:path}",
    "DELETE /api/providers/{provider}/key",
    "GET /api/connectors/_debug",
    "GET /api/connectors/eval-mailbox",
    "GET /api/documents/{doc_id}/file",
    "GET /api/logs",
    "GET /api/logs/{source}",
    "GET /api/memory/health",
    "GET /api/memory/stream-discovery",
    "GET /api/memory/stream-inference",
    "GET /api/providers",
    "GET /api/setup/report/{name}",
    "GET /api/tunnel/status",
    "POST /api/connectors/eval-mailbox",
    "POST /api/connectors/{connector_id}/authorize",
    "POST /api/connectors/{connector_id}/authorize-device",
    "POST /api/connectors/{connector_id}/configure",
    "POST /api/connectors/{connector_id}/enable",
    "POST /api/connectors/{connector_id}/generate",
    "POST /api/connectors/{connector_id}/test",
    "POST /api/documents/index-folder",
    "POST /api/documents/upload-path",
    "POST /api/eval/scripted-user",
    "POST /api/files/open",
    "POST /api/lemonade/target",
    "POST /api/memory/admin/clear",
    "POST /api/memory/admin/seed",
    "POST /api/memory/commit-discovery",
    "POST /api/memory/commit-inference",
    "POST /api/memory/refresh-system-context",
    "POST /api/memory/reinitialize",
    "POST /api/memory/repair",
    "POST /api/providers/key-store/retry",
    "POST /api/setup/report",
    "POST /api/skills/link/add",
    "POST /api/tunnel/start",
    "POST /api/tunnel/stop",
    "POST /v1/connections/{provider}",
    "PUT /api/connectors/{connector_id}/activations/{agent_id:path}",
    "PUT /api/connectors/{connector_id}/grants/{agent_id:path}",
}

PAIR = {"POST /api/devices/pair"}

DEVICE_SELF = {"DELETE /api/devices/me"}

#: Managing paired devices from an allowed device: never opening pairing or
#: allowing one, which stay at the PC.
PC_OR_DEVICE = {
    "DELETE /api/devices/pairing",
    "DELETE /api/devices/{device_id}",
    "GET /api/devices",
    "GET /api/devices/status",
    "GET /api/devices/{device_id}/changes",
}

DEVICE_OWN = {"GET /api/devices/me/routes"}

WEB = {
    "GET /docs",
    "GET /docs/oauth2-redirect",
    "GET /openapi.json",
    "GET /redoc",
    "GET /{full_path:spa_path}",
    "HEAD /docs",
    "HEAD /docs/oauth2-redirect",
    "HEAD /openapi.json",
    "HEAD /redoc",
}

#: Routes opened to allowed devices with ``open_to_devices``.
REMOTE = {
    "GET /api/sessions/events",
    "GET /api/chat/active",
    "GET /api/chat/attach",
    "GET /api/goals",
    "GET /api/goals/{goal_id}",
    "GET /api/health",
    "GET /api/schedules",
    "GET /api/schedules/{name:path}",
    "GET /api/schedules/{name:path}/results",
    "GET /api/sessions",
    "GET /api/sessions/{session_id}",
    "GET /api/sessions/{session_id}/messages",
    "GET /api/system/status",
    "POST /api/chat/cancel",
    "POST /api/chat/confirm-tool",
    "POST /api/chat/send",
    "POST /api/chat/user-input",
    "POST /api/sessions",
}

#: Routes with no guard of their own that the device listener still refuses,
#: because nothing opens them to devices. The PC keeps every one.
UNLISTED = {
    "DELETE /api/chat/permissions/saved",
    "DELETE /api/chat/permissions/{session_id}/grants",
    "DELETE /api/connectors/_flows/{flow_id}",
    "DELETE /api/connectors/{connector_id}",
    "DELETE /api/connectors/{connector_id}/accounts/{account_id}",
    "DELETE /api/connectors/{connector_id}/grants/{agent_id:path}",
    "DELETE /api/documents/{doc_id}",
    "DELETE /api/goals/{goal_id}",
    "DELETE /api/gpu-memory/pending",
    "DELETE /api/memory/all",
    "DELETE /api/memory/knowledge/{knowledge_id}",
    "DELETE /api/memory/knowledge/{knowledge_id}/suggestion",
    "DELETE /api/providers/local/custom/{model_id}",
    "DELETE /api/providers/{provider}",
    "DELETE /api/schedules/{name:path}",
    "DELETE /api/sessions/{session_id}",
    "DELETE /api/sessions/{session_id}/documents/{doc_id}",
    "DELETE /api/sessions/{session_id}/messages/{message_id}",
    "DELETE /api/sessions/{session_id}/messages/{message_id}/and-below",
    "DELETE /api/skills/{name}/preferences",
    "DELETE /api/usage",
    "DELETE /v1/connections/{provider}",
    "GET /api/agent-programs",
    "GET /api/agent-programs/{program_id}/download",
    "GET /api/agents",
    "GET /api/agents/catalog",
    "GET /api/agents/{agent_id}/install-status",
    "GET /api/chat/context-fit/{session_id}",
    "GET /api/chat/context/{session_id}",
    "GET /api/chat/followup/{session_id}",
    "GET /api/chat/performance/{session_id}",
    "GET /api/chat/permissions",
    "GET /api/chat/permissions/{session_id}",
    "GET /api/connectors",
    "GET /api/connectors/",
    "GET /api/connectors/agent-mcps",
    "GET /api/connectors/events",
    "GET /api/connectors/{connector_id}",
    "GET /api/connectors/{connector_id}/activations",
    "GET /api/connectors/{connector_id}/grants",
    "GET /api/documents",
    "GET /api/documents/index-jobs",
    "GET /api/documents/index-jobs/{job_id}",
    "GET /api/documents/{doc_id}/status",
    "GET /api/files/browse",
    "GET /api/files/preview",
    "GET /api/files/search",
    "GET /api/goals/health",
    "GET /api/goals/pending-approval",
    "GET /api/goals/stats",
    "GET /api/gpu-memory",
    "GET /api/harness",
    "GET /api/images/settings",
    "GET /api/lemonade/detect",
    "GET /api/lemonade/target",
    "GET /api/mcp/status",
    "GET /api/media/{kind}/{name}",
    "GET /api/memory/activity",
    "GET /api/memory/conversations",
    "GET /api/memory/conversations/search",
    "GET /api/memory/conversations/{session_id}",
    "GET /api/memory/embedder",
    "GET /api/memory/embedding-coverage",
    "GET /api/memory/entities",
    "GET /api/memory/entities/{entity}",
    "GET /api/memory/knowledge",
    "GET /api/memory/knowledge/{knowledge_id}",
    "GET /api/memory/settings",
    "GET /api/memory/stats",
    "GET /api/memory/store",
    "GET /api/memory/tools",
    "GET /api/memory/upcoming",
    "GET /api/onboarding/preflight",
    "GET /api/onboarding/start",
    "GET /api/providers/active",
    "GET /api/providers/context-cap",
    "GET /api/providers/list",
    "GET /api/providers/local/context",
    "GET /api/providers/local/status",
    "GET /api/providers/local/thinking",
    "GET /api/providers/{provider}/models",
    "GET /api/run-modes",
    "GET /api/sessions/search",
    "GET /api/sessions/{session_id}/artifacts",
    "GET /api/sessions/{session_id}/artifacts/content",
    "GET /api/sessions/{session_id}/artifacts/events",
    "GET /api/sessions/{session_id}/artifacts/previews",
    "GET /api/sessions/{session_id}/capabilities",
    "GET /api/sessions/{session_id}/changes",
    "GET /api/sessions/{session_id}/changes/git",
    "GET /api/sessions/{session_id}/changes/total",
    "GET /api/sessions/{session_id}/changes/{turn_id}/diff",
    "GET /api/sessions/{session_id}/environment",
    "GET /api/sessions/{session_id}/export",
    "GET /api/sessions/{session_id}/outputs",
    "GET /api/settings",
    "GET /api/settings/chat-retention",
    "GET /api/settings/undo",
    "GET /api/setup/check",
    "GET /api/setup/needs/{job}",
    "GET /api/setup/plan",
    "GET /api/setup/status",
    "GET /api/skills",
    "GET /api/skills/featured",
    "GET /api/skills/preferences",
    "GET /api/skills/{name}/preferences",
    "GET /api/speech/model",
    "GET /api/speech/settings",
    "GET /api/spending",
    "GET /api/spending/chat/{session_id}",
    "GET /api/spending/prices/{provider}",
    "GET /api/system/model-server",
    "GET /api/system/resources",
    "GET /api/system/warm-up",
    "GET /api/system/work-in-progress",
    "GET /api/usage",
    "GET /api/whats-new",
    "GET /v1/connections",
    "GET /v1/connections/",
    "GET /v1/connections/{provider}",
    "MOUNT /api/files/uploads",
    "PATCH /api/connectors/{connector_id}/accounts/{account_id}",
    "PATCH /api/sessions/{session_id}/private",
    "POST /api/chat/compact/{session_id}",
    "POST /api/chat/followup",
    "POST /api/chat/retry-with",
    "POST /api/chat/retry-with/choose",
    "POST /api/connectors/{connector_id}/disable",
    "POST /api/documents/upload",
    "POST /api/documents/index-jobs/{job_id}/cancel",
    "POST /api/documents/{doc_id}/cancel",
    "POST /api/documents/{doc_id}/reindex",
    "POST /api/environment/folders/check",
    "POST /api/files/status",
    "POST /api/files/upload",
    "POST /api/files/upload-media",
    "POST /api/goals",
    "POST /api/goals/store/reset",
    "POST /api/goals/{goal_id}/tasks",
    "POST /api/gpu-memory/pending",
    "POST /api/harness/notice",
    "POST /api/memory/consolidate",
    "POST /api/memory/knowledge",
    "POST /api/memory/prune",
    "POST /api/memory/rebuild-embeddings",
    "POST /api/memory/rebuild-fts",
    "POST /api/memory/reconcile",
    "POST /api/providers",
    "POST /api/providers/local/custom",
    "POST /api/providers/local/custom/check",
    "POST /api/providers/local/restart",
    "POST /api/providers/select",
    "POST /api/providers/{provider}/connect",
    "POST /api/providers/{provider}/refresh",
    "POST /api/run-modes/select",
    "POST /api/run-modes/{mode}/reset",
    "POST /api/schedules/parse",
    "POST /api/sessions/{session_id}/activate",
    "POST /api/sessions/{session_id}/changes/git/commit",
    "POST /api/sessions/{session_id}/changes/git/pr",
    "POST /api/sessions/{session_id}/changes/undo",
    "POST /api/sessions/{session_id}/changes/{turn_id}/undo",
    "POST /api/sessions/{session_id}/documents",
    "POST /api/sessions/{session_id}/environment/folders",
    "POST /api/sessions/{session_id}/environment/folders/remove",
    "POST /api/sessions/{session_id}/read",
    "POST /api/setup/cancel",
    "POST /api/setup/chat-model",
    "POST /api/setup/models/download",
    "POST /api/setup/models/remove",
    "POST /api/setup/models/skip",
    "POST /api/setup/npu/recheck",
    "POST /api/setup/run",
    "POST /api/setup/vision-model",
    "POST /api/skills/link/preview",
    "POST /api/speech",
    "POST /api/system/download-model",
    "POST /api/system/download-progress/dismiss",
    "POST /api/system/load-model",
    "POST /api/system/unload-model",
    "POST /api/system/warm-up",
    "POST /api/whats-new/shown",
    "PUT /api/chat/permissions/{session_id}",
    "PUT /api/goals/{goal_id}/approve",
    "PUT /api/goals/{goal_id}/cancel",
    "PUT /api/goals/{goal_id}/reject",
    "PUT /api/goals/{goal_id}/retry",
    "PUT /api/goals/{goal_id}/status",
    "PUT /api/goals/{goal_id}/tasks/{task_id}",
    "PUT /api/images/settings",
    "PUT /api/memory/embedder",
    "PUT /api/memory/knowledge/{knowledge_id}",
    "PUT /api/memory/settings",
    "PUT /api/providers/context-cap",
    "PUT /api/providers/local/context",
    "PUT /api/providers/local/thinking",
    "PUT /api/run-modes/{mode}",
    "PUT /api/schedules/{name:path}",
    "PUT /api/sessions/{session_id}",
    "PUT /api/sessions/{session_id}/environment/internet",
    "PUT /api/sessions/{session_id}/pin",
    "PUT /api/settings",
    "PUT /api/settings/chat-retention",
    "PUT /api/settings/undo",
    "PUT /api/skills/{name}/preferences",
    "PUT /api/speech/settings",
    "PUT /api/spending/limit",
    "PUT /api/system/model-server/backend",
    "PUT /api/system/model-server/experimental",
}

EXPECTED = {
    **{r: "pc" for r in PC_ONLY},
    **{r: "not_on_listener" for r in NOT_ON_LISTENER},
    **{r: "pair" for r in PAIR},
    **{r: "device_self" for r in DEVICE_SELF},
    **{r: "pc_or_device" for r in PC_OR_DEVICE},
    **{r: "device" for r in DEVICE_OWN},
    **{r: "web" for r in WEB},
    **{r: "remote" for r in REMOTE},
    **{r: "not_on_listener" for r in UNLISTED},
}

#: Who each class lets in.
CALLERS = ("pc", "device", "pending", "no_token")
LETS_IN = {
    "pc": {"pc"},
    "not_on_listener": {"pc"},
    "remote": {"pc", "device"},
    "web": {"pc"},
    "pair": {"device", "pending", "no_token"},
    "device_self": {"device", "pending"},
    "pc_or_device": {"pc", "device"},
    "device": {"device"},
}
GUARDS = (
    security.require_local_pc,
    security.require_pc_or_allowed_device,
    security.refuse_on_device_listener,
    security.require_device_listener,
    security.require_allowed_device,
    security.require_device,
)


def _routes(app):
    """``{"METHOD /path": route}`` for every route, through lazy includes."""
    found = {}

    def visit(routes):
        for route in routes:
            materialised = False
            for name in ("effective_candidates", "effective_low_priority_routes"):
                method = getattr(route, name, None)
                if callable(method):
                    visit(method())
                    materialised = True
            if materialised:
                continue
            # FastAPI 0.168.5 lists a bare wrapper until the route is first served.
            if not hasattr(route, "methods"):
                route = getattr(route, "original_route", route)
            if isinstance(route, Mount):
                found[f"MOUNT {route.path}"] = route
            elif isinstance(route, APIRoute) or hasattr(route, "original_route"):
                for method in route.methods:
                    found[f"{method} {route.path}"] = route
            elif hasattr(route, "routes"):
                visit(route.routes)
            else:
                for method in getattr(route, "methods", None) or ():
                    found[f"{method} {route.path}"] = route

    visit(app.routes)
    return found


def _calls(route):
    original = getattr(route, "original_route", route)
    dependant = getattr(original, "dependant", None)
    return {d.call for d in dependant.dependencies} if dependant else set()


def _guards(route):
    calls = _calls(route)
    return [guard for guard in GUARDS if guard in calls]


def _access_class(key, route):
    if key.startswith("MOUNT "):
        return "not_on_listener"
    if not key.split(" ", 1)[1].startswith(("/api/", "/v1/")):
        return "web"
    guards = _guards(route)
    if security.require_local_pc in guards:
        return "pc"
    if security.refuse_on_device_listener in guards:
        return "not_on_listener"
    if security.require_pc_or_allowed_device in guards:
        return "pc_or_device"
    if security.require_device_listener in guards:
        return "pair"
    if security.require_allowed_device in guards:
        return "device"
    if security.require_device in guards:
        return "device_self"
    if security.open_to_devices in _calls(route):
        return "remote"
    return "not_on_listener"


def _request_for(caller, device):
    scope = {"type": "http", "method": "GET", "path": "/", "headers": [], "client": PC}
    if caller in ("device", "pending", "no_token"):
        scope[LISTENER_SCOPE_KEY] = LAN_LISTENER
        if caller != "no_token":
            scope[DEVICE_SCOPE_KEY] = DevicePrincipal(
                device.device_id, caller == "device"
            )
    return Request(scope)


def _request_path(key):
    method, path = key.split(" ", 1)
    if method == "MOUNT":
        return "GET", path + "/x"
    return method, re.sub(r"\{[^}]+\}", "x", path)


@pytest.fixture(scope="module")
def setup(tmp_path_factory):
    app = create_app(db_path=":memory:")
    access = DeviceAccess(app, folder=tmp_path_factory.mktemp("devices") / "devices")
    app.state.devices = access
    invite, _ = access.pairing.open()
    allowed = access.redeem(invite, "Phone", "ios", "192.168.1.20")
    access.allow(allowed["device_id"])
    invite, _ = access.pairing.open()
    pending = access.redeem(invite, "Tablet", "ipados", "192.168.1.21")

    # From loopback: on this listener even that is not the PC.
    listener = ListenerScopeMiddleware(DeviceGate(app, access, allow_loopback=True))
    clients = {
        "pc": TestClient(app, client=PC),
        "device": TestClient(
            listener,
            client=PC,
            headers={"Authorization": f"Bearer {allowed['token']}"},
        ),
        "pending": TestClient(
            listener,
            client=PC,
            headers={"Authorization": f"Bearer {pending['token']}"},
        ),
        "no_token": TestClient(listener, client=PC),
    }
    return app, clients, DevicePrincipal(allowed["device_id"], True)


def test_every_route_is_classified(setup):
    """Each route's class, checked against every kind of caller.

    A refused caller is sent the request, which must be refused (401, 403 or
    404) before anything runs. A caller let in is checked against the route's
    guards without sending it, since the route would do its work.
    """
    app, clients, device = setup
    # On, so the device routes' own guards decide rather than the switch.
    GaiaConfig.save_key("device_pairing", True)
    routes = _routes(app)
    actual = {key: _access_class(key, route) for key, route in routes.items()}
    assert len(actual) > 200, "the route walk found too little to check"
    unclassified = sorted(set(actual) - set(EXPECTED))
    gone = sorted(set(EXPECTED) - set(actual))
    changed = sorted(
        f"{key}: {EXPECTED[key]} -> {actual[key]}"
        for key in set(actual) & set(EXPECTED)
        if actual[key] != EXPECTED[key]
    )
    assert not unclassified, f"decide who may call these routes: {unclassified}"
    assert not gone, f"these routes no longer exist: {gone}"
    assert not changed, f"these routes changed class: {changed}"

    wrong, sent, guarded = [], 0, 0
    for key, route in sorted(routes.items()):
        access_class = actual[key]
        method, path = _request_path(key)
        refusals = {404} if access_class in ("web", "pair") else {401, 403}
        if path.startswith("/api/devices"):
            # Reads are GETs; everything that changes state is POST or DELETE.
            assert method in ("GET", "POST", "DELETE"), key
        for caller in CALLERS:
            if caller in LETS_IN[access_class]:
                request = _request_for(caller, device)
                for guard in _guards(route):
                    guarded += 1
                    try:
                        guard(request)
                    except HTTPException as e:
                        wrong.append(f"{key}: {caller} refused ({e.status_code})")
                continue
            sent += 1
            status = clients[caller].request(method, path, json={}).status_code
            if status not in refusals:
                wrong.append(f"{key}: {caller} got {status}")
    assert not wrong, "\n".join(wrong)
    assert sent > 400 and guarded > 40, (sent, guarded)


#: What an allowed device reaches through the listener.
OPENED = REMOTE | DEVICE_SELF | PC_OR_DEVICE | DEVICE_OWN


def test_the_listener_opens_exactly_the_routes_classed_for_devices(setup):
    """The gate's own table agrees with each route's class.

    A closed route the table lets through shares a path with an opened one and
    refuses devices with its own guard, as ``DELETE /api/devices/listener``
    does beside ``DELETE /api/devices/{device_id}``.
    """
    app, _, _ = setup
    table = DeviceRouteTable(app)
    wrong = []
    for key, route in _routes(app).items():
        if key.startswith("MOUNT ") or key in PAIR:
            continue
        if not key.split(" ", 1)[1].startswith(("/api/", "/v1/")):
            continue
        allowed = table.allows(*_request_path(key))
        if key in OPENED and not allowed:
            wrong.append(f"{key}: opened, but the gate refuses it")
        elif key not in OPENED and allowed and not _guards(route):
            wrong.append(f"{key}: closed, but the gate lets a device reach it")
    assert not wrong, "\n".join(wrong)


def _probe_gate(app, access):
    """The device gate over *app*'s routes, serving a probe instead of the app."""
    reached = []

    async def probe(scope, receive, send):
        reached.append((scope["method"], scope["path"]))
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    gate = DeviceGate(app, access, allow_loopback=True)
    gate.app = probe
    return ListenerScopeMiddleware(gate), reached


@pytest.fixture(scope="module")
def probe(setup):
    app, clients, _ = setup
    gate, reached = _probe_gate(app, app.state.devices)
    token = clients["device"].headers["Authorization"]
    client = TestClient(gate, client=PC, headers={"Authorization": token})
    return client, reached


#: Every API route but the pairing redemption; ``test_every_route_is_classified``
#: keeps ``EXPECTED`` equal to the app's routes.
_API_ROUTES = sorted(
    key
    for key in EXPECTED
    if not key.startswith("MOUNT ")
    and key.split(" ", 1)[1].startswith(("/api/", "/v1/"))
    and key not in PAIR
)


@pytest.mark.parametrize("key", [k for k in _API_ROUTES if k not in OPENED])
def test_a_paired_device_is_refused_every_route_not_opened_to_it(setup, key):
    """A 403 from the gate, or from the route's own guard before it runs."""
    app, clients, _ = setup
    method, path = _request_path(key)
    response = clients["device"].request(method, path, json={})
    assert response.status_code == 403, (key, response.text)
    if not _guards(_routes(app)[key]):
        assert response.json()["code"] == "pc_only", key


@pytest.mark.parametrize("key", sorted(OPENED))
def test_a_paired_device_reaches_every_route_opened_to_it(probe, key):
    client, reached = probe
    reached.clear()
    method, path = _request_path(key)
    response = client.request(method, path, json={})
    assert response.status_code == 204, (key, response.text)
    assert reached == [(method, path)]


def test_a_new_route_stays_on_the_pc(tmp_path):
    """A route added without deciding who may call it is closed to devices."""
    app = create_app(db_path=":memory:")

    @app.get("/api/added-later")
    def added_later():
        return {"ok": True}

    @app.get("/api/added-later/opened", dependencies=[Depends(open_to_devices)])
    def opened():
        return {"ok": True}

    access = DeviceAccess(app, folder=tmp_path / "devices")
    app.state.devices = access
    invite, _ = access.pairing.open()
    allowed = access.redeem(invite, "Phone", "ios", "192.168.1.20")
    access.allow(allowed["device_id"])
    listener = ListenerScopeMiddleware(DeviceGate(app, access, allow_loopback=True))
    device = TestClient(
        listener, client=PC, headers={"Authorization": f"Bearer {allowed['token']}"}
    )

    refused = device.get("/api/added-later")
    assert refused.status_code == 403
    assert refused.json()["code"] == "pc_only"
    assert device.get("/api/added-later/opened").status_code == 200


@pytest.mark.parametrize(
    "path", ["/api/sessions/search", "/api/goals/stats", "/api/goals/health"]
)
def test_a_listed_template_opens_no_unlisted_route(setup, path):
    """``GET /api/sessions/{session_id}`` mustn't let a device reach a sibling."""
    _, clients, _ = setup
    response = clients["device"].get(path)
    assert response.status_code == 403
    assert response.json()["code"] == "pc_only"


def test_an_unlisted_route_is_refused_before_the_app_runs(setup):
    _, clients, _ = setup
    response = clients["device"].delete("/api/memory/all")
    assert response.status_code == 403
    assert response.json()["code"] == "pc_only"


def test_a_paired_device_reconnects_a_provider_only_as_the_pc_saved_it(
    setup, monkeypatch
):
    """Keys and connection settings are entered on the PC, never on a phone."""
    from gaia.ui.routers import providers

    app, clients, _ = setup
    handed = []
    monkeypatch.setattr(providers, "_install", lambda *a, **k: handed.append(a))
    for fields in (
        {"api_key": "fw-secret-key"},
        {"base_url": "https://gw.example/v1"},
        {"auth_header_name": "X-Key"},
    ):
        resp = clients["device"].post("/api/providers/fireworks/connect", json=fields)
        assert resp.status_code == 403, fields
        assert "fw-secret-key" not in resp.text
    assert handed == []


def test_provider_summaries_carry_no_key_or_address(setup, monkeypatch):
    from gaia.ui.routers import providers

    app, clients, _ = setup
    entry = {
        "name": "amd",
        "base_url": "https://gw.example/v1",
        "runtime_key_set": True,
        "models_discovered": True,
    }
    monkeypatch.setattr(providers, "_cloud_entries", lambda: {"amd": entry})
    monkeypatch.setattr(
        providers, "_install", lambda *a, **k: pytest.fail("registered a provider")
    )
    monkeypatch.setattr(providers, "_gateway_check_applies", lambda: False)
    resp = clients["pc"].get("/api/providers/list", headers={"X-Gaia-UI": "1"})
    assert resp.status_code == 200, resp.text
    listed = {p["id"]: p for p in resp.json()["providers"]}
    assert listed["amd"]["configured"] is True
    assert listed["fireworks"]["configured"] is False
    assert all(
        set(p)
        == {
            "id",
            "name",
            "remote",
            "privacy_notice",
            "configured",
            "blocked",
            "network",
        }
        for p in listed.values()
    )
    # Reachability only: the gateway's error text can name its address.
    assert listed["amd"]["network"] == {"reachable": None}
    assert "gw.example" not in resp.text


def test_troubleshooting_report_stays_on_the_pc(setup):
    """The report bundles every log; a paired device neither writes nor reads it."""
    from gaia.home import gaia_home

    app, clients, _ = setup
    ui = {"X-Gaia-UI": "1"}
    name = "diagnostics-20261112-101010.tgz"
    report = gaia_home() / name
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_bytes(b"logs that quote a conversation")
    try:
        got = clients["device"].get(f"/api/setup/report/{name}", headers=ui)
        assert got.status_code == 403
        assert b"conversation" not in got.content
        assert (
            clients["device"].post("/api/setup/report", headers=ui).status_code == 403
        )
        pc = clients["pc"].get(f"/api/setup/report/{name}", headers=ui)
        assert pc.status_code == 200
        assert pc.content == b"logs that quote a conversation"
    finally:
        report.unlink()


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "/api/memory/stream-discovery", None),
        ("GET", "/api/memory/stream-inference?include_browser=true", None),
        ("POST", "/api/memory/commit-discovery", {"items": [{"content": "x"}]}),
        ("POST", "/api/memory/commit-inference", {"insights": [{"content": "x"}]}),
    ],
)
def test_memory_profile_scan_stays_on_the_pc(setup, monkeypatch, method, path, body):
    """The scan reads the PC's files and browsing; a phone can't start or save it."""
    from gaia.agents.base import discovery
    from gaia.ui.routers import memory

    app, clients, _ = setup
    touched = []

    class _Discovery:
        def __init__(self):
            touched.append("scan")
            raise RuntimeError("scanned")

    class _Store:
        def store(self, **kwargs):
            touched.append("store")

        def replace_by_source(self, *args, **kwargs):
            touched.append("store")
            return []

    monkeypatch.setattr(discovery, "SystemDiscovery", _Discovery)
    monkeypatch.setattr(memory, "_get_store", _Store)
    # Inference checks for a local model before it scans; there's no Lemonade here.
    monkeypatch.setattr(memory, "local_chat_model", lambda: "local-model")
    ui = {"X-Gaia-UI": "1"}
    resp = clients["device"].request(method, path, json=body, headers=ui)
    assert resp.status_code == 403, resp.text
    assert touched == []
    assert clients["pc"].request(method, path, json=body, headers=ui).status_code == 200
    assert touched
