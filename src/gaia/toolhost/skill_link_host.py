# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``/skills add <link>`` for gaiacpp's terminal server: the one Python flow, served by the host.

Never offered to the model: the user types the command, and the ``confirm``
word after a preview is their go-ahead. The host lives as long as the chat,
so a preview's pin is still here when the confirm arrives.
"""

from __future__ import annotations

from typing import Any, Dict

SKILLS_ADD_TOOL = "skills_add"


class SkillLinkHost:
    """Serve ``skills_add``: preview a link, then add exactly what was previewed."""

    ASKS_FIRST = False

    def __init__(self) -> None:
        self._pins: Dict[str, str] = {}
        self._tools: Dict[str, Dict[str, Any]] = {}

    def load(self) -> None:
        self._tools = {
            SKILLS_ADD_TOOL: {
                "description": "Answer `/skills add <words>` typed in the terminal app.",
                "parameters": {
                    "words": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The words after `/skills add`.",
                    }
                },
                "function": self._add,
            }
        }

    @property
    def tools(self) -> Dict[str, Dict[str, Any]]:
        return self._tools

    def prepare(self, meta: Dict[str, Any]) -> None:
        """Nothing in *meta* applies: the command is the user's own."""

    def _add(self, words: Any = None) -> Dict[str, Any]:
        from gaia.skills import link_command
        from gaia.skills.manager import SkillManager

        if not isinstance(words, list) or not all(isinstance(w, str) for w in words):
            return {"type": "error", "detail": link_command.usage()}
        # Fresh each call, so a skill installed since the last one is seen.
        return link_command.run_add(words, self._pins, SkillManager())
