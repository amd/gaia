# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Base agent functionality for building domain-specific agents.
"""

import importlib
from typing import TYPE_CHECKING

from gaia.agents.base.tools import _TOOL_REGISTRY, tool  # noqa: F401

if TYPE_CHECKING:
    from gaia.agents.base.agent import Agent  # noqa: F401
    from gaia.agents.base.goal_store import Goal, GoalStore, Task  # noqa: F401
    from gaia.agents.base.mcp_agent import MCPAgent  # noqa: F401

# Loaded on first use: Agent pulls in the chat SDK and Lemonade client, which
# the daemon and skill loader never need just to reach the @tool registry.
_LAZY = {
    "Agent": "gaia.agents.base.agent",
    "Goal": "gaia.agents.base.goal_store",
    "GoalStore": "gaia.agents.base.goal_store",
    "Task": "gaia.agents.base.goal_store",
    "MCPAgent": "gaia.agents.base.mcp_agent",
}


def __getattr__(name):
    if name in _LAZY:
        return getattr(importlib.import_module(_LAZY[name]), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
