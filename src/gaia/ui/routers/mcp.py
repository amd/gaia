# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""MCP server status endpoints for GAIA Agent UI.

Configuration of MCP servers (add / remove / enable / disable / catalog)
moved to the connectors framework in #927. This module retains only the
read-only runtime-status endpoint used by the UI's MCP status panel.

Mutating operations now route through:
  * Catalog tiles  → POST /api/connectors/{id}/configure
  * Custom servers → an entry in ~/.gaia/mcp_servers.json (CLI and UI in #977)
  * Catalog        → GET  /api/connectors/catalog (filter by type='mcp_server')
"""

from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(tags=["mcp"])


class MCPServerStatus(BaseModel):
    name: str
    connected: bool
    tool_count: int
    error: Optional[str] = None


@router.get("/api/mcp/status")
async def get_mcp_runtime_status():
    """Return runtime MCP server connection status from the most recent chat session.

    Only populated after the first chat message is sent.  Returns an empty list
    before any chat has started.
    """
    from gaia.ui._chat_helpers import get_cached_mcp_status

    servers = get_cached_mcp_status()
    return {"servers": [MCPServerStatus(**s).model_dump() for s in servers]}
