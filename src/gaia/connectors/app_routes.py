# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which desktop apps a connector already covers, so GAIA uses it first.

A connector reads and acts through the app's own API: faster, and nothing on
screen moves. Operating the app's window is the backup. Computer use shows
:func:`connector_hint` as the note on an app's window, so the model meets the
better route exactly where it would otherwise start clicking.

:data:`APP_CONNECTORS` is the only place the mapping lives. Every connector id
in it must exist in the catalogue (a unit test pins that).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional, Tuple

from gaia.logger import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class AppRoute:
    """The connectors that cover an app, and what they cover in it."""

    connectors: Tuple[str, ...]
    covers: str


_MAIL = AppRoute(("google", "microsoft", "microsoft_work"), "mail and calendar")

#: App key (``gaia.computer.gate.app_key``) -> the connectors covering it.
APP_CONNECTORS: Dict[str, AppRoute] = {
    "slack": AppRoute(("mcp-slack",), "reading channels, threads and messages"),
    "discord": AppRoute(("mcp-discord",), "reading and sending messages"),
    "outlook": AppRoute(("microsoft", "microsoft_work"), "mail and calendar"),
    "olk": AppRoute(("microsoft", "microsoft_work"), "mail and calendar"),
    "hxoutlook": _MAIL,
    "thunderbird": _MAIL,
    "githubdesktop": AppRoute(
        ("mcp-github",), "issues, pull requests and repositories"
    ),
}

#: How long a connection state is trusted; a pc_find lists many windows.
_STATE_TTL_S = 30.0
_state: Dict[str, Tuple[float, bool]] = {}
_state_lock = threading.Lock()


def _connected_now(connector_id: str) -> bool:
    from gaia.connectors.registry import REGISTRY

    spec = REGISTRY.get(connector_id)
    if spec.type == "oauth_pkce":
        from gaia.connectors.store import list_connections

        return connector_id in list_connections()
    if spec.type == "mcp_server":
        from gaia.connectors.mcp_server import _read_mcp_servers_json

        entry = _read_mcp_servers_json().get(connector_id)
        return isinstance(entry, dict) and not entry.get("disabled", False)
    return False


def is_connected(connector_id: str) -> bool:
    """Whether *connector_id* is set up on this machine, cached for a few seconds."""
    now = time.monotonic()
    with _state_lock:
        cached = _state.get(connector_id)
        if cached is not None and now - cached[0] < _STATE_TTL_S:
            return cached[1]
    connected = _connected_now(connector_id)
    with _state_lock:
        _state[connector_id] = (now, connected)
    return connected


def _names(connector_ids: Tuple[str, ...]) -> str:
    from gaia.connectors.registry import REGISTRY

    names = []
    for connector_id in connector_ids:
        name = REGISTRY.get(connector_id).display_name
        if name not in names:
            names.append(name)
    return " or ".join(names)


def connector_hint(app: str) -> Optional[str]:
    """One sentence routing *app* to its connector, or None when none covers it.

    Args:
        app: An app key, e.g. ``"slack"`` (``gaia.computer.gate.app_key``).
    """
    from gaia.computer.gate import app_key

    route = APP_CONNECTORS.get(app_key(app))
    if route is None:
        return None
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.errors import ConnectorsError

    try:
        connected = tuple(c for c in route.connectors if is_connected(c))
    except ConnectorsError as e:
        logger.warning("Could not read connector state for %s: %s", app, e)
        return (
            f"GAIA has a {_names(route.connectors)} connector for {route.covers}, "
            "but its state could not be read; prefer it over this window."
        )
    if connected:
        return (
            f"GAIA has a {_names(connected)} connector for {route.covers}: use it "
            "first, and control this window only if the connector cannot do this."
        )
    return (
        f"GAIA has a {_names(route.connectors)} connector for {route.covers}, but "
        "it is not connected. Connecting it is the better route; control this "
        "window only if the user prefers."
    )
