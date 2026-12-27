# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which routes a paired device may call, and the away routes it may call them over.

A route is closed to devices until it opens itself: with
:func:`gaia.ui.security.open_to_devices`, or a guard that lets a device in.
Each feature that a phone needs opens its own routes, next to the route and
reviewed in the change that adds them, so a new route never reaches the home
network by default.

An away route only carries the device's TLS to the listener off the home
network; :class:`DeviceGate` still checks the token and each route's own
opening, and the request is still ``device:<id>``, never the PC. A route
turns on only from the PC's own controls, never from an environment variable
or a ``.env`` file, because turning one on exposes the PC beyond the home
network. Every route starts off.
"""

from __future__ import annotations

import abc
import re
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

from fastapi.routing import APIRoute
from starlette.routing import compile_path
from starlette.types import Scope

from . import AwayRouteKind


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
    """Decides whether a device request reaches only routes opened to devices.

    A request is let through only when a route opened to devices matches it
    and every other route that matches is opened too or refuses devices with
    its own guard. Whichever one the router picks, a closed route that would
    serve a device is never reached, so an opened template can't open a
    sibling that shares its shape (``/api/sessions/search``).
    """

    def __init__(self, app) -> None:
        self._app = app
        self._table: List[Tuple[str, "re.Pattern[str]", bool, bool]] = []
        self._built = False

    def _build(self) -> None:
        from gaia.ui.security import DEVICE_REFUSING_GUARDS, opens_to_devices

        for route in iter_api_routes(self._app.routes):
            if not route.path.startswith(("/api/", "/v1/")):
                continue
            regex = compile_path(route.path)[0]
            calls = {d.call for d in route.dependant.dependencies}
            opened = opens_to_devices(calls)
            refusing = any(guard in calls for guard in DEVICE_REFUSING_GUARDS)
            for method in route.methods:
                self._table.append((method, regex, opened, refusing))
        self._built = True

    def allows(self, method: str, path: str) -> bool:
        if not self._built:
            self._build()
        matched = [
            (opened, refusing)
            for m, regex, opened, refusing in self._table
            if m == method and regex.match(path)
        ]
        return any(opened for opened, _ in matched) and all(
            opened or refusing for opened, refusing in matched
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
