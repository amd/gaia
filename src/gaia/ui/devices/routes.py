# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The routes a paired device may call, and the away routes it may call them over.

A route is closed to devices until it is listed here. Each feature that a
phone needs opens its own routes, reviewed in the change that adds them, so a
new route never reaches the home network by default.

An away route only carries the device's TLS to the listener off the home
network; :class:`DeviceGate` still checks the token and this list, and the
request is still ``device:<id>``, never the PC. A route turns on only from the
PC's own controls, never from an environment variable or a ``.env`` file,
because turning one on exposes the PC beyond the home network. Every route
starts off.
"""

from __future__ import annotations

import abc
import re
from typing import Dict, FrozenSet, Iterable, Iterator, List, Optional, Tuple

from fastapi.routing import APIRoute
from starlette.routing import compile_path
from starlette.types import Scope

from . import AwayRouteKind

#: ``"METHOD /path"`` for every route the device listener serves an allowed
#: device. The pairing route is served before device auth and isn't listed.
DEVICE_ROUTES: FrozenSet[str] = frozenset(
    {
        # The device itself, and what it polls to show the PC is up.
        "DELETE /api/devices/me",
        "GET /api/devices/me/routes",
        # Paired devices: list them, unpair one, close the pairing window, and
        # read a device's own changes. Opening pairing and allowing stay at the PC.
        "GET /api/devices",
        "GET /api/devices/status",
        "DELETE /api/devices/pairing",
        "DELETE /api/devices/{device_id}",
        "GET /api/devices/{device_id}/changes",
        "GET /api/health",
        "GET /api/system/status",
        # Chats and their messages.
        "GET /api/sessions",
        "POST /api/sessions",
        "GET /api/sessions/{session_id}",
        "GET /api/sessions/{session_id}/messages",
        "GET /api/sessions/events",
        # A turn: send it and read its stream, stop it, answer its prompts.
        "POST /api/chat/send",
        "GET /api/chat/active",
        "GET /api/chat/attach",
        "POST /api/chat/cancel",
        "POST /api/chat/confirm-tool",
        "POST /api/chat/user-input",
        # Schedules and tasks, read-only.
        "GET /api/schedules",
        "GET /api/schedules/{name:path}",
        "GET /api/schedules/{name:path}/results",
        "GET /api/goals",
        "GET /api/goals/{goal_id}",
    }
)


def iter_api_routes(routes: Iterable) -> Iterator[APIRoute]:
    """Every ``APIRoute``, through the app's lazily included routers."""
    for route in routes:
        lazy = False
        for name in ("effective_candidates", "effective_low_priority_routes"):
            method = getattr(route, name, None)
            if callable(method):
                yield from iter_api_routes(method())
                lazy = True
        if lazy:
            continue
        original = getattr(route, "original_route", route)
        if isinstance(original, APIRoute):
            yield original
        elif hasattr(route, "routes"):
            yield from iter_api_routes(route.routes)


class DeviceRouteTable:
    """Decides whether a device request reaches only routes in *allowed*.

    A request is let through only when a listed route matches it and every
    other route that matches is listed too or refuses devices with its own
    guard. Whichever one the router picks, an unlisted route that would serve
    a device is never reached, so a listed template can't open a sibling that
    shares its shape (``/api/sessions/search``).
    """

    def __init__(self, app, allowed: FrozenSet[str] = DEVICE_ROUTES) -> None:
        self._app = app
        self._allowed = allowed
        self._table: List[Tuple[str, "re.Pattern[str]", str, bool]] = []
        self._built = False

    def _build(self) -> None:
        from gaia.ui.security import refuse_on_device_listener, require_local_pc

        refusing = {require_local_pc, refuse_on_device_listener}
        for route in iter_api_routes(self._app.routes):
            if not route.path.startswith(("/api/", "/v1/")):
                continue
            regex = compile_path(route.path)[0]
            guarded = any(d.call in refusing for d in route.dependant.dependencies)
            for method in route.methods:
                key = f"{method} {route.path}"
                self._table.append((method, regex, key, guarded))
        self._built = True

    def allows(self, method: str, path: str) -> bool:
        if not self._built:
            self._build()
        matched = [
            (key in self._allowed, guarded)
            for m, regex, key, guarded in self._table
            if m == method and regex.match(path)
        ]
        return any(listed for listed, _ in matched) and all(
            listed or guarded for listed, guarded in matched
        )


class AwayRoute(abc.ABC):
    """One way off the home network, such as a tailnet."""

    kind: AwayRouteKind

    @property
    @abc.abstractmethod
    def on(self) -> bool:
        """Whether the route is carrying devices now."""

    @property
    def wanted(self) -> bool:
        """Whether the PC turned the route on; it may still be waiting to carry devices."""
        return self.on

    @property
    def error_code(self) -> Optional[str]:
        """Why the route isn't on, for the PC to translate; None when it is."""
        return None

    @abc.abstractmethod
    def origins(self) -> List[str]:
        """The ``https://`` origins a device reaches this PC at on this route."""

    @abc.abstractmethod
    def admits(self, scope: Scope) -> bool:
        """Whether this listener request came in over this route."""

    @abc.abstractmethod
    async def start(self) -> None:
        """Turn the route on. Called only from a PC-only control.

        Raises:
            RuntimeError: It can't start; ``error_code`` says why too.
        """

    async def resume(self) -> None:
        """Turn the route back on from a saved "on" at startup.

        Raises:
            RuntimeError: It can't be resumed.
        """
        await self.start()

    @abc.abstractmethod
    async def stop(self) -> None:
        """Turn the route off."""


class AwayRoutes:
    """The away routes this GAIA knows; empty unless one is registered."""

    def __init__(self) -> None:
        self._routes: Dict[str, AwayRoute] = {}

    def register(self, route: AwayRoute) -> None:
        """Add *route*, off. Raises ValueError for a kind already registered."""
        if route.kind in self._routes:
            raise ValueError(f"An away route of kind {route.kind!r} is registered")
        self._routes[route.kind] = route

    def get(self, kind: str) -> Optional[AwayRoute]:
        return self._routes.get(kind)

    def all(self) -> List[AwayRoute]:
        return list(self._routes.values())

    def admitting(self, scope: Scope) -> Optional[AwayRouteKind]:
        """The kind of the route that is on and carried this request, if any."""
        for route in self._routes.values():
            if route.on and route.admits(scope):
                return route.kind
        return None

    def origins(self) -> List[dict]:
        """``{"kind", "origin"}`` for every origin of every route that is on."""
        return [
            {"kind": route.kind, "origin": origin}
            for route in self._routes.values()
            if route.on
            for origin in route.origins()
        ]

    def status(self) -> List[dict]:
        """Each route as the PC shows it."""
        found = []
        for route in self._routes.values():
            origins = route.origins() if route.on else []
            found.append(
                {
                    "kind": route.kind,
                    "on": route.on,
                    "wanted": route.wanted,
                    "origin": origins[0] if origins else None,
                    "error_code": route.error_code,
                }
            )
        return found

    async def stop_all(self) -> None:
        """Stop every route, including one turned on but still waiting."""
        for route in self._routes.values():
            await route.stop()
