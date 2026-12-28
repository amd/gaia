# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What a running chat turn is doing right now, for the chat list.

Each :class:`~gaia.ui.run_manager.Run` feeds its events through one
``RunActivity``, so ``GET /api/chat/active`` can say what every working chat is
on without a second poll or a subscriber per chat. It keeps the newest step
only, in the words the chat's own live line uses.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

from gaia.agents.base.live_output import COMMAND_OUTPUT_PHASE
from gaia.ui.event_narration import derive_narration, step_reason

# A row has room for a few words; the rest never leaves the server.
_MAX_TEXT = 200

AUTO_CHECK_PHASE = "auto_check"
# Ends Auto's "Checking whether this needs your OK…": the step under way is the call again.
AUTO_CHECKED_PHASE = "auto_checked"

# Status phases that say nothing about the step under way.
_NOT_A_STEP = frozenset(
    {"queued", "resumed", "waiting", "reconnecting", COMMAND_OUTPUT_PHASE}
)

# What a tool step keeps: enough for the chat's own wording of the call.
_TOOL_FIELDS = (
    "tool",
    "detail",
    "narration",
    "mcp_server",
    "mcp_server_label",
    "mcp_tool",
    "model_title",
)


def _short(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = " ".join(value.split())
    return text if len(text) <= _MAX_TEXT else text[: _MAX_TEXT - 1] + "…"


def _ask_of(event: Dict[str, Any]) -> Dict[str, Any]:
    """What a pause wants from the user: the question, or the call to approve."""
    if event.get("type") == "needs_input":
        return {"question": _short(str(event.get("question") or ""))}
    tool = str(event.get("tool") or "")
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    narration = derive_narration(tool, args)
    ask: Dict[str, Any] = {"tool": tool, "narration": _short(narration)}
    if narration == step_reason(tool, args):
        # The model's own words: shown as written, untranslated.
        ask["model_title"] = True
    if isinstance(args.get("kind"), str):
        ask["path_kind"] = _short(args["kind"])
    return ask


class RunActivity:
    """The newest step of one turn, and what it asked if it is paused."""

    def __init__(self) -> None:
        self._started = time.monotonic()
        self.step: Optional[Dict[str, Any]] = None
        self.ask: Optional[Dict[str, Any]] = None

    def observe(self, event: Dict[str, Any]) -> None:
        """Take in one SSE event. Called for every one, streamed text included."""
        etype = event.get("type")
        if etype in ("thinking", "chunk"):
            kind = "thinking" if etype == "thinking" else "writing"
            if self.step is None or self.step["kind"] != kind:
                self.step = {"kind": kind}
            self.ask = None
        elif etype == "tool_start":
            self.step = {"kind": "tool", **self._tool_fields(event)}
            self.ask = None
        elif etype == "tool_args":
            if self.step is not None and self.step["kind"] == "tool":
                self.step.update(self._tool_fields(event))
        elif etype in ("tool_end", "tool_result", "commentary"):
            # The next step has not said what it is yet.
            self.step = None
            self.ask = None
        elif etype == "status":
            self._observe_status(event)
        elif etype in ("permission_request", "needs_input"):
            self.ask = _ask_of(event)
        elif etype == "permission_resolved":
            self.ask = None

    def _observe_status(self, event: Dict[str, Any]) -> None:
        phase = event.get("phase")
        if phase == AUTO_CHECKED_PHASE:
            if self.step is not None:
                self.step.pop("status", None)
                if self.step["kind"] == "status":
                    self.step = None
            return
        message = _short(event.get("message") or "")
        if (
            not phase
            or phase in _NOT_A_STEP
            or event.get("status") != "working"
            or not message
        ):
            return
        if self.step is not None and self.step["kind"] == "tool":
            # Progress of the call under way: the call stays the step.
            self.step["status"] = message
            return
        self.step = {"kind": "status", "status": message}

    @staticmethod
    def _tool_fields(event: Dict[str, Any]) -> Dict[str, Any]:
        return {k: _short(event[k]) for k in _TOOL_FIELDS if event.get(k)}

    def snapshot(self, waiting: bool) -> Dict[str, Any]:
        """The turn's age, its step, and (while *waiting* on the user) what it asks."""
        out: Dict[str, Any] = {
            "elapsed_ms": int((time.monotonic() - self._started) * 1000)
        }
        if self.step is not None:
            out["step"] = dict(self.step)
        if waiting and self.ask is not None:
            out["ask"] = dict(self.ask)
        return out
