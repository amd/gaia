# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""AppHelpToolsMixin — lets an agent answer questions about the GAIA app itself.

The tool reads the bundled guides, so an answer describes the app as it is, and
in the Agent UI it puts the matching controls and "Open Settings" buttons in
the chat. It changes nothing: a setting changes only when the user clicks.
"""

import re
from typing import Any, Dict, List, Tuple

from gaia.agents.tools import app_help
from gaia.agents.tools.connect_card import AGENT_UI, agent_surface

#: The guides searched for each front-end; any other caller gets both.
_APPS_BY_SURFACE: Dict[str, Tuple[str, ...]] = {
    AGENT_UI: ("agent_ui",),
    "tui": ("tui",),
}
_ALL_APPS: Tuple[str, ...] = ("agent_ui", "tui")

_APP_NAMES = {"agent_ui": "GAIA desktop app", "tui": "GAIA terminal app"}

_ANSWER_RULE = (
    "Answer from these sections only, and name buttons and settings exactly as "
    "they are written here. If they don't cover the question, say so."
)

_CARD_RULE = (
    "Tell the user it is right here in the chat and they can use it now, and "
    "name where it lives in the app too. You changed nothing and cannot change "
    "app settings yourself."
)

#: A desktop install has no ``gaia`` on PATH, so a command is no answer there.
_NO_TERMINAL_RULE = (
    "The user is in the desktop app and may have no terminal: give the way "
    "inside the app, never a command to type."
)

_SHELL_BLOCK = re.compile(
    r"```(?:bash|sh|shell|powershell|console)\b.*?```\n?", re.DOTALL
)


def _without_commands(text: str) -> str:
    """Guide text with its blocks of commands to type taken out."""
    return re.sub(r"\n{3,}", "\n\n", _SHELL_BLOCK.sub("", text)).strip()


class AppHelpToolsMixin:
    """
    Mixin providing help about GAIA's own apps.

    Tools provided:
    - app_help: Look up how to do something in the GAIA app, from its guides
    """

    def register_app_help_tools(self) -> None:
        """Register the app-help tool into _TOOL_REGISTRY."""
        from gaia.agents.base.tools import tool

        @tool(display_label="Checking the app guide")
        def app_help(topic: str) -> Dict[str, Any]:
            """Look up how the GAIA app itself works: its screens, settings, buttons and shortcuts.

            Call this before answering any question about using GAIA: where a setting is, how to turn something on or off, how to switch models, connect an account, pin or find a chat, or what a mode or button means. Never answer those from memory.

            Args:
                topic: What the user wants to do or find, in a few words, e.g. "turn on dark mode" or "connect Gmail".
            """
            return self._app_help(topic)

    def _app_help(self, topic: Any) -> Dict[str, Any]:
        if not isinstance(topic, str) or not topic.strip():
            return {
                "status": "error",
                "error": (
                    "app_help needs topic as a few words naming what the user "
                    f"asked about; got {topic!r}. Send e.g. "
                    'topic="turn on dark mode".'
                ),
            }
        surface = agent_surface(self)
        apps = _APPS_BY_SURFACE.get(surface or "", _ALL_APPS)
        in_app = surface == AGENT_UI
        desktop_guide = "agent_ui" in apps
        controls = (
            app_help.controls_for(topic, mixed_guides=not in_app)
            if desktop_guide
            else []
        )
        named = app_help.named_places(topic) if desktop_guide else []
        homes = [app_help.CONTROLS[c].place for c in controls]
        sections = app_help.search(topic, apps, prefer=homes + named)
        result: Dict[str, Any] = {
            "status": "success",
            "sections": [
                {
                    "app": _APP_NAMES[s.app],
                    "title": s.title,
                    "where": [app_help.PLACES[p].name for p in s.places],
                    "text": _without_commands(s.text) if in_app else s.text,
                }
                for s in sections
            ],
        }
        notes: List[str] = []
        if sections:
            notes.append(_ANSWER_RULE)
            if in_app:
                notes.append(_NO_TERMINAL_RULE)
        else:
            docs = app_help.TUI_DOCS if surface == "tui" else app_help.AGENT_UI_DOCS
            notes.append(
                f"No guide section matches {topic.strip()!r}. Try once with other "
                "words; if that finds nothing, tell the user you don't know and "
                f"point them to {docs}. Do not guess."
            )
        if in_app:
            places = app_help.places_for(named, sections, controls)
            if controls or places:
                card = app_help.app_help_card(controls, places)
                result[app_help.APP_HELP_CARD_KEY] = card
                notes.append(
                    "GAIA is showing this in the chat, with your answer: "
                    f"{app_help.describe_card(card)}. {_CARD_RULE}"
                )
        elif sections:
            notes.append(
                "You cannot change app settings. Tell the user where to go, by "
                "the names written here."
            )
        result["note"] = " ".join(notes)
        return result
