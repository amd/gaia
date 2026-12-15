# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``app_help`` for gaiacpp: answers about the GAIA app from the guides bundled with it.

The guides and the card of controls are Python, so gaiacpp sends the call here
instead of keeping a second copy. Each call's ``_meta`` names the app asking.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict

from gaia.agents.tools.app_help_tools import AppHelpToolsMixin

SURFACE_KEY = "gaia/surface"

#: The apps a caller may name; any but the two apps gets both apps' guides.
SURFACES = ("agent_ui", "tui", "cli", "messaging")


class _HelpAgent(AppHelpToolsMixin):
    """What ``app_help`` reads of the agent it runs for: the app asking."""

    def __init__(self) -> None:
        self.config = SimpleNamespace(surface=None)

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(
            f"'{name}' is not available to app_help in gaiacpp's tool host"
        )


class AppHelpHost:
    """Serve ``app_help``: it reads guides and changes nothing, so it never asks."""

    ASKS_FIRST = False
    READ_ONLY = True

    def __init__(self) -> None:
        self._agent = _HelpAgent()
        self._tools: Dict[str, Dict[str, Any]] = {}

    def load(self) -> None:
        from gaia.agents.base.tools import _TOOL_REGISTRY

        self._agent.register_app_help_tools()
        self._tools = {"app_help": _TOOL_REGISTRY["app_help"]}

    @property
    def tools(self) -> Dict[str, Dict[str, Any]]:
        return self._tools

    def prepare(self, meta: Dict[str, Any]) -> None:
        """Set the app asking from *meta*; raises ValueError for one it doesn't know."""
        surface = meta.get(SURFACE_KEY)
        if surface is not None and surface not in SURFACES:
            raise ValueError(
                f"_meta['{SURFACE_KEY}'] must be one of {', '.join(SURFACES)}, "
                f"or left out; got {surface!r}."
            )
        self._agent.config.surface = surface
