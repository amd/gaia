# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Model Context Protocol (MCP) integration for GAIA.

This module provides both server and client implementations for MCP:
- MCP Server: Expose GAIA agents as MCP servers
- MCP Client: Connect to external MCP servers from agents
"""

import importlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gaia.mcp.client import MCPClient, MCPTool  # noqa: F401
    from gaia.mcp.client.config import MCPConfig  # noqa: F401
    from gaia.mcp.client.mcp_client_manager import MCPClientManager  # noqa: F401
    from gaia.mcp.mixin import MCPClientMixin  # noqa: F401

# Loaded on first use: every `gaia` command reads gaia.mcp.ports, and the client
# brings the tool registry and its transports.
_LAZY = {
    "MCPClient": "gaia.mcp.client",
    "MCPTool": "gaia.mcp.client",
    "MCPConfig": "gaia.mcp.client.config",
    "MCPClientManager": "gaia.mcp.client.mcp_client_manager",
    "MCPClientMixin": "gaia.mcp.mixin",
}


def __getattr__(name):
    if name in _LAZY:
        return getattr(importlib.import_module(_LAZY[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "MCPClient",
    "MCPTool",
    "MCPConfig",
    "MCPClientManager",
    "MCPClientMixin",
]
