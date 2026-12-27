# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Where the MCP bridge may listen, kept apart from the bridge's heavy imports.

The CLI checks a bind here before starting Lemonade or a background child.
"""

import sys

from gaia.api.local_http import is_loopback_bind
from gaia.logger import get_logger

# The bridge's logger: bind warnings belong to the bridge's log.
logger = get_logger("gaia.mcp.mcp_bridge")

# Environment variable used to hand the bridge its auth token without exposing
# it in the process command line.
AUTH_TOKEN_ENV_VAR = "GAIA_MCP_AUTH_TOKEN"


class BridgeBindError(ValueError):
    """A non-loopback bind without the opt-in and token it requires."""


def resolve_bind_host(host, authenticated=False, allow_remote=False):
    """Map the requested host to the address the socket actually binds.

    "localhost" must never widen beyond loopback. On non-Windows it resolves to
    127.0.0.1 (Python may otherwise bind ::1, which curl can't reach by
    default). Any address beyond loopback -- a wildcard or a LAN IP -- is
    refused unless the caller opts in with ``allow_remote`` AND a token is
    configured: the bridge keeps one conversation for every caller, so an open
    network bind lets one device read another's chat and use this machine's
    model.
    """
    if host == "localhost" and sys.platform != "win32":
        return "127.0.0.1"
    if is_loopback_bind(host):
        return host
    if not allow_remote or not authenticated:
        missing = (
            "--allow-remote and an auth token"
            if not allow_remote and not authenticated
            else ("--allow-remote" if not allow_remote else "an auth token")
        )
        raise BridgeBindError(
            f"Refusing to bind the MCP bridge to {host!r}: it is reachable from "
            f"the network, and that needs {missing}. Use --host localhost, or "
            f"pass --allow-remote with --auth-token (or ${AUTH_TOKEN_ENV_VAR}). "
            "See https://amd-gaia.ai/docs/integrations/mcp."
        )
    logger.warning(
        "MCP bridge binding to %s, reachable from the network, with "
        "authentication enabled.",
        host,
    )
    return host
