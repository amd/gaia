# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The live browser tools for gaiacpp: Python's own, in one long-lived host.

The browser, its sign-ins and the rules for when a call asks first are Python
(``BrowserUseToolsMixin``), so gaiacpp sends the calls here instead of keeping
a second copy. Before a call runs, gaiacpp asks ``gaia/confirmation`` whether
it needs the user's OK and what note the prompt shows, so the two agents ask
about the same calls. The host keeps one browser for one chat: a call naming
another chat (``gaia/chat``) closes it and forgets that chat's sign-ins.
"""

from __future__ import annotations

import atexit
from types import SimpleNamespace
from typing import Any, Callable, Dict, Optional

from gaia.agents.base.call_risk import RISK_NOTE_ARG
from gaia.agents.tools.browser_use_tools import (
    _AUTHENTICATED_MARKER,
    BrowserUseToolsMixin,
)

REQUEST_KEY = "gaia/request"
CHAT_KEY = "gaia/chat"

#: The headless browser's tools. The browser-pane skill's need GAIA desktop's pane.
SERVED = (
    "browser_open",
    "browser_snapshot",
    "browser_click",
    "browser_type",
    "browser_login",
    "browser_back",
    "browser_find",
    "browser_sessions",
)


class _BrowserAgent(BrowserUseToolsMixin):
    """What the browser tools read of the agent they run for."""

    def __init__(self) -> None:
        # No Agent UI session: gaiacpp's calls use the headless browser.
        self.config = SimpleNamespace(ui_session_id=None)
        self._original_user_input = ""
        self.path_validator = None

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(
            f"'{name}' is not available to the browser tools in gaiacpp's tool host"
        )


class BrowserHost:
    """Serve the live browser tools; gaiacpp asks ``confirmation`` before each call."""

    ASKS_FIRST = True

    def __init__(self, validator_for: Callable[[Dict[str, Any]], Any]) -> None:
        self._validator_for = validator_for
        self._agent = _BrowserAgent()
        self._tools: Dict[str, Dict[str, Any]] = {}
        self._chat: Optional[str] = None
        self._missing: Optional[str] = None

    def load(self) -> None:
        from gaia.agents.base.tools import _TOOL_REGISTRY
        from gaia.browser import driver as browser_driver

        if not browser_driver.installed():
            from gaia.browser.errors import browser_install_hint

            self._missing = (
                "The live browser isn't installed with GAIA's Python tools: "
                f"{browser_install_hint()}"
            )
            return
        self._agent.register_browser_use_tools()
        self._tools = {n: _TOOL_REGISTRY[n] for n in SERVED if n in _TOOL_REGISTRY}
        atexit.register(self._agent.cleanup_browser_use)

    @property
    def tools(self) -> Dict[str, Dict[str, Any]]:
        return self._tools

    def refusal(self, name: str) -> Optional[str]:
        """Why a browser tool can't run here, or None."""
        return self._missing if name in SERVED else None

    def prepare(self, meta: Dict[str, Any]) -> None:
        """Take this call's chat, request and folders from *meta*."""
        chat = meta.get(CHAT_KEY)
        request = meta.get(REQUEST_KEY, "")
        if not isinstance(chat, str) or not chat:
            raise ValueError(f"_meta['{CHAT_KEY}'] must name the chat.")
        if not isinstance(request, str):
            raise ValueError(f"_meta['{REQUEST_KEY}'] must be text.")
        if chat != self._chat:
            self._forget_chat()
            self._chat = chat
        agent = self._agent
        agent._original_user_input = request
        agent.path_validator = self._validator_for(meta)

    def confirmation(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Whether this call needs the user's OK, and the note its prompt shows."""
        agent = self._agent
        shown = agent.confirmation_args_for_call(name, args)
        note = shown.get(RISK_NOTE_ARG, "") if isinstance(shown, dict) else ""
        needed = bool(agent.browser_call_needs_confirmation(name, args))
        return {"needed": needed or bool(note), "note": str(note or "")}

    def _forget_chat(self) -> None:
        agent = self._agent
        agent.cleanup_browser_use()
        setattr(agent, _AUTHENTICATED_MARKER, set())
        agent._browser_current_origin = None
        agent._browser_last_elements = None
