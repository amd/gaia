# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Identify the front-end using an agent without importing a presentation layer."""

from __future__ import annotations

from typing import Any, Optional

AGENT_UI = "agent_ui"


def agent_surface(agent: Any) -> Optional[str]:
    """The front-end the agent serves, if specified in its configuration."""
    return getattr(getattr(agent, "config", None), "surface", None)


def in_app(agent: Any) -> bool:
    """Whether the agent serves an app where a shell command is no remedy."""
    return agent_surface(agent) in (AGENT_UI, "tui")
