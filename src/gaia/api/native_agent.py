# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One isolated gaiacpp stdio child per OpenAI-compatible request."""

import threading

from gaia.agents.base.console import auto_approve_env_enabled
from gaia.gaiacpp_client import GaiacppError, Session


class NativeApiAgent(Session):
    """Translate client history, sampling, approvals and replies at the HTTP boundary."""

    def __init__(
        self,
        *,
        output_handler,
        streaming=False,
        debug=False,
        show_prompts=False,
        silent_mode=True,
    ):
        self.output_handler = output_handler
        self._cancel_event = threading.Event()
        self._request = {
            "streaming": streaming,
            "show_prompts": show_prompts,
            "history": [],
        }
        args = ["--api-request"]
        if debug or not silent_mode:
            args.append("--dev")
        super().__init__(
            args=args,
            env={
                # GAIA_API_KEY authenticates callers of this HTTP listener.
                # Only the model server's own key may reach the child.
                "GAIA_API_KEY": "",
                # HTTP requests carry their own history. A TUI transcript
                # inherited from the launching shell conflicts with --api-request.
                "GAIA_HISTORY_FILE": "",
                "GAIA_SESSION_KIND": "",
                "GAIA_AGENT_SURFACE": "cli",
                "GAIA_AUTO_APPROVE_TOOLS": "1" if auto_approve_env_enabled() else "0",
            },
            on_confirmation=self._refuse,
        )

    def _refuse(self, event):
        # Native policy already applied the operator's unattended setting.
        # Remaining prompts (including folder access) require a human.
        self.output_handler.refuse_tool(event["action"])
        return "deny"

    def prepare(self, request, history, system_text):
        self._request.update(history=history, system=system_text)
        for name in ("max_tokens", "temperature", "top_p"):
            value = getattr(request, name)
            if value is not None:
                self._request[name] = value

    def process_query(self, query):
        self.start()
        if self._cancel_event.is_set():
            return {"status": "cancelled", "result": ""}
        events = self._turn_events(
            {**self._request, "gaia_query": query}, None, self._cancel_event
        )
        try:
            for event in events:
                kind = event["type"]
                if kind == "tool_call":
                    self.output_handler.print_tool_usage(event["tool"])
                elif kind == "error":
                    raise GaiacppError(event["detail"])
                elif kind == "final":
                    # Tokens before the terminal event can still be retracted.
                    self.output_handler.print_final_answer(event["answer"])
                    return {
                        "status": event.get("status", "success"),
                        "result": event["answer"],
                        "usage": event.get("usage", {}),
                        "stop_reason": event.get("stop_reason"),
                    }
        finally:
            events.close()
        raise GaiacppError("gaiacpp ended without a final answer")

    def cancel(self):
        self._cancel_event.set()
        if self._in_turn:
            super().cancel()
