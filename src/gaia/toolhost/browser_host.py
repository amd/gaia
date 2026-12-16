# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The live browser tools for gaiacpp: Python's own, in one long-lived host.

The browser, its sign-ins and the rules for when a call asks first are Python
(``BrowserUseToolsMixin``), so gaiacpp sends the calls here instead of keeping
a second copy. Before a call runs, gaiacpp asks ``gaia/confirmation`` whether
it needs the user's OK and what note the prompt shows, so the two agents ask
about the same calls. The host keeps one browser for one chat: a call naming
another chat (``gaia/chat``) closes it and forgets that chat's sign-ins.

A call from a chat open in GAIA desktop names its Agent UI session
(``gaia/ui_session``), and then the tools drive the browser pane beside that
chat, as on the Python agent. Loading the browser-pane skill adds the tools
only the pane serves (``gaia/pane_tools``).
"""

from __future__ import annotations

import atexit
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from gaia.agents.base.call_risk import NEEDS_PERSON_ARG, RISK_NOTE_ARG
from gaia.agents.base.tool_grants import BROWSER_PANE_SKILL, SITE_ARG
from gaia.agents.tools.browser_use_tools import (
    _AUTHENTICATED_MARKER,
    PANE_SKILL_UNAVAILABLE,
    BrowserUseToolsMixin,
)
from gaia.browser.errors import BrowserError

REQUEST_KEY = "gaia/request"
CHAT_KEY = "gaia/chat"
UI_SESSION_KEY = "gaia/ui_session"
PANE_TOOLS_METHOD = "gaia/pane_tools"

#: The headless browser's tools; in a chat open in GAIA desktop they drive its pane.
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

#: The browser-pane skill's tools: only the pane serves them.
PANE_TOOLS = (
    "browser_screenshot",
    "browser_logs",
    "browser_press",
    "browser_viewport",
    "browser_tabs",
    "browser_dialog",
    "browser_eval",
    "browser_batch",
    "dev_server",
)


class _BrowserAgent(BrowserUseToolsMixin):
    """What the browser tools read of the agent they run for."""

    def __init__(self) -> None:
        # Set per call from gaia/ui_session: None uses the headless browser.
        self.config = SimpleNamespace(ui_session_id=None)
        self._original_user_input = ""
        self.path_validator = None

    def _pane_at_startup(self):
        # One host serves chats in and out of GAIA desktop: each call picks its route.
        return True, True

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
        # A call refused when gaiacpp asked about it stays refused when it runs, even if
        # the pane answers by then: nobody was asked to approve it. Tool name -> (call, why).
        self._refused: Dict[str, tuple] = {}
        self.methods = {PANE_TOOLS_METHOD: self._pane_tools}

    def load(self) -> None:
        from gaia.agents.base.tools import _TOOL_REGISTRY
        from gaia.browser import driver as browser_driver

        if not browser_driver.installed():
            from gaia.browser.errors import browser_install_hint

            self._missing = (
                "The live browser isn't installed with GAIA's Python tools: "
                f"{browser_install_hint()}"
            )
        self._agent.register_browser_use_tools()
        self._tools = {
            n: {**_TOOL_REGISTRY[n], "function": self._guarded(_TOOL_REGISTRY[n])}
            for n in SERVED
            if n in _TOOL_REGISTRY
        }
        atexit.register(self._agent.cleanup_browser_use)

    @property
    def tools(self) -> Dict[str, Dict[str, Any]]:
        return self._tools

    def prepare(self, meta: Dict[str, Any]) -> None:
        """Take this call's chat, desktop session, request and folders from *meta*."""
        chat = meta.get(CHAT_KEY)
        request = meta.get(REQUEST_KEY, "")
        ui_session = meta.get(UI_SESSION_KEY)
        if not isinstance(chat, str) or not chat:
            raise ValueError(f"_meta['{CHAT_KEY}'] must name the chat.")
        if not isinstance(request, str):
            raise ValueError(f"_meta['{REQUEST_KEY}'] must be text.")
        if ui_session is not None and (
            not isinstance(ui_session, str) or not ui_session
        ):
            raise ValueError(
                f"_meta['{UI_SESSION_KEY}'] must name the Agent UI session."
            )
        agent = self._agent
        if chat != self._chat or ui_session != agent.config.ui_session_id:
            self._forget_chat()
            self._chat = chat
            agent.config.ui_session_id = ui_session
        agent._original_user_input = request
        agent.path_validator = self._validator_for(meta)

    def confirmation(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Whether this call needs the user's OK, and the note its prompt shows.

        A pane tool's answer also says whether only a person may approve it
        (``person``): a script in the page, or a new dev server, runs code on
        this computer, so full access does not answer for it.
        """
        agent = self._agent
        self._refused.pop(name, None)
        if name in PANE_TOOLS:
            refused = self._pane_refusal(name, args)
            if refused:
                # Nothing runs: the call itself says why, with nothing to approve.
                self._refused[name] = (self._call_key(args), refused)
                return {"needed": False, "note": "", "person": False}
            full = f"{BROWSER_PANE_SKILL}/{name}"
            shown = agent.confirmation_args_for_call(full, args)
            needed = bool(agent.browser_call_needs_confirmation(full, args))
            person = bool(agent.pane_call_needs_person(name, args))
            note = self._note(shown)
            needed = needed or bool(note) or person
            return {
                "needed": needed,
                "note": self._card(note, shown, args) if needed else note,
                "person": person,
            }
        refused = self._headless_refusal()
        if refused:
            self._refused[name] = (self._call_key(args), refused)
            return {"needed": False, "note": ""}
        shown = agent.confirmation_args_for_call(name, args)
        note = self._note(shown)
        needed = bool(agent.browser_call_needs_confirmation(name, args)) or bool(note)
        return {
            "needed": needed,
            "note": self._card(note, shown, args) if needed else note,
        }

    @staticmethod
    def _call_key(args: Dict[str, Any]) -> str:
        # Fields the approval card adds (``_risk_note``, ``_site``) are not the call's own.
        own = {k: v for k, v in args.items() if not str(k).startswith("_")}
        return json.dumps(own, sort_keys=True, default=str)

    def _refused_when_asked(self, name: str, args: Dict[str, Any]) -> Optional[str]:
        """The reason this call was refused when gaiacpp asked about it, or None."""
        asked = self._refused.pop(name, None)
        if asked and asked[0] == self._call_key(args):
            return asked[1]
        return None

    @staticmethod
    def _note(shown: Any) -> str:
        note = shown.get(RISK_NOTE_ARG, "") if isinstance(shown, dict) else ""
        return str(note or "")

    @staticmethod
    def _card(note: str, shown: Any, args: Dict[str, Any]) -> str:
        """The note, with what gaiapy's card shows beyond the call's own arguments.

        A dev server's command, folder and port, and the site a pane call reads, are
        what the person approves: gaiacpp's card shows only the model's arguments.
        """
        if not isinstance(shown, dict):
            return note
        lines = [note] if note else []
        for key, value in shown.items():
            if key in (RISK_NOTE_ARG, NEEDS_PERSON_ARG) or args.get(key) == value:
                continue
            label = "Site" if key == SITE_ARG else key.replace("_", " ").capitalize()
            if isinstance(value, dict):
                value = ", ".join(f"{k}={v}" for k, v in value.items())
            lines.append(f"{label}: {value}")
        # One line: the desktop card shows a line break as a code, not a new line.
        return "; ".join(lines)

    def _headless_refusal(self) -> Optional[str]:
        """Why a call with no pane to drive can't run here (no Playwright), or None."""
        if not self._missing:
            return None
        try:
            if self._agent._pane() is not None:
                return None
        except BrowserError:
            return None  # the tool itself reports the pane that didn't answer
        return self._missing

    def _guarded(self, entry: Dict[str, Any]) -> Callable[..., Any]:
        function = entry["function"]

        name = entry["name"]

        def call(**kwargs: Any) -> Any:
            missing = self._refused_when_asked(name, kwargs) or self._headless_refusal()
            if missing:
                return {"status": "error", "error": missing}
            return function(**kwargs)

        return call

    def _pane_refusal(self, name: str, args: Dict[str, Any]) -> Optional[str]:
        """Why a pane tool can't run for this call, before anyone is asked, or None."""
        agent = self._agent
        try:
            if agent._pane() is None:
                return PANE_SKILL_UNAVAILABLE
        except BrowserError as exc:
            return str(exc)
        return agent.pane_tool_refusal(name, args)

    def _pane_call(self, name: str) -> Callable[..., Any]:
        def call(**kwargs: Any) -> Any:
            refused = self._refused_when_asked(name, kwargs) or self._pane_refusal(
                name, kwargs
            )
            if refused:
                return {"status": "error", "error": refused}
            return self._agent.run_pane_tool(name, **kwargs)

        return call

    def _pane_tools(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Serve the browser-pane skill's tools, described as its ``tools.py`` describes them."""
        from gaia.skills.capture import code_is_deferred
        from gaia.skills.format import parse_skill_file
        from gaia.skills.loader import register_skill_tools
        from gaia.toolhost.server import _input_schema

        folder = params.get("skill")
        root = params.get("root")
        if not isinstance(folder, str) or not folder or not isinstance(root, str):
            raise ValueError(f"{PANE_TOOLS_METHOD} needs the skill's folder and root.")
        if root.startswith("claude-"):
            raise ValueError(
                "This browser-pane skill comes from a .claude folder, whose code "
                "GAIA never checked, so its tools stay off."
            )
        skill = parse_skill_file(Path(folder), root=root)
        if skill.name != BROWSER_PANE_SKILL:
            raise ValueError(
                f"{PANE_TOOLS_METHOD} serves only the {BROWSER_PANE_SKILL} skill."
            )
        if code_is_deferred(skill):
            raise ValueError(
                "This browser-pane skill was captured, not installed, and its code "
                "stays off until it is promoted."
            )
        listed: List[Dict[str, Any]] = []
        for full, entry in register_skill_tools(skill).items():
            name = full.split("/", 1)[1]
            if name not in PANE_TOOLS:
                raise ValueError(
                    f"The {BROWSER_PANE_SKILL} skill declares '{name}', which the "
                    "pane does not serve."
                )
            self._tools[name] = {**entry, "function": self._pane_call(name)}
            listed.append(
                {
                    "name": name,
                    "description": entry.get("description") or "",
                    "inputSchema": _input_schema(entry),
                    "annotations": {"gaia/asksFirst": True},
                }
            )
        return {"tools": listed}

    def _forget_chat(self) -> None:
        agent = self._agent
        self._refused.clear()
        agent.cleanup_browser_use()
        setattr(agent, _AUTHENTICATED_MARKER, set())
        agent._browser_current_origin = None
        agent._browser_last_elements = None
        # The next call decides afresh whether it drives the pane or the headless browser.
        agent._browser_routed = False
        agent._browser_route = None
