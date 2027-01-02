# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A tool's card reaches the chat and its saved step when the agent is relayed."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.agents.tools import app_help
from gaia.agents.tools.app_help_tools import AppHelpToolsMixin
from gaia.agents.tools.connect_card import (
    CONNECT_CARD_KEY,
    CONNECT_CARD_KIND,
    connect_card,
    with_connect_remedy,
)
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator


class _Agent(AppHelpToolsMixin):
    config = SimpleNamespace(surface="agent_ui")


def _sidecar_wire(topic: str):
    """What the sidecar sends on /query for one app_help call and an answer."""
    handler = SSEOutputHandler()
    handler.print_tool_usage("app_help")
    handler.pretty_print_json(_Agent()._app_help(topic), "Tool Result")
    translator = CanonicalTranslator("r1", agent_id="gaia")
    wire = []
    while not handler.event_queue.empty():
        event = handler.event_queue.get_nowait()
        if event:
            wire += translator.translate(event)
    wire += translator.flush()
    wire.append({"type": "final", "answer": "It is in Settings › Memory."})
    return wire


def _gaiacpp_wire(topic: str):
    """What gaiacpp's sidecar sends: the tool's raw result, card inside, no render."""
    return [
        {"type": "tool_call", "tool": "app_help", "args": {"topic": topic}},
        {"type": "tool_result", "tool": "app_help", "data": _Agent()._app_help(topic)},
        {"type": "final", "answer": "It is in Settings › Memory."},
    ]


def _stream_and_reopen(wire, tmp_path, monkeypatch):
    """The turn's tool_result as streamed, and the saved answer as a reopened chat reads it."""
    import gaia.ui._chat_helpers as chat_helpers_module
    import gaia.ui.sidecar.daemon_client as daemon_client_module
    import gaia.ui.sidecar.relay as relay_module
    from gaia.ui._chat_helpers import _stream_chat_impl
    from gaia.ui.database import ChatDatabase
    from gaia.ui.models import ChatRequest
    from gaia.ui.utils import message_to_response

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))

    def _fake_relay_query(handler, proxy, **kw):
        for event in wire:
            if relay_module._dispatch_one(handler, dict(event)):
                break

    class _Handle:
        api_version = "2.20"

        def proxy(self):
            return SimpleNamespace(init=lambda: (200, {}), capabilities=lambda: {})

    async def _noop(**kwargs):
        return None

    monkeypatch.setattr(
        daemon_client_module, "acquire_handle", lambda agent_id: _Handle()
    )
    monkeypatch.setattr(relay_module, "relay_query", _fake_relay_query)
    monkeypatch.setattr(
        chat_helpers_module, "_should_relay_to_sidecar", lambda *_a: True
    )
    monkeypatch.setattr(chat_helpers_module, "_agent_type_unknown", lambda *_a: False)
    monkeypatch.setattr(chat_helpers_module, "_maybe_update_session_title", _noop)

    db = ChatDatabase(":memory:")
    session = db.create_session(agent_type="gaia")
    request = ChatRequest(
        session_id=session["id"],
        message="how do i turn off memory?",
        stream=True,
        agent_type="gaia",
    )
    streamed = []

    async def _drive():
        async for chunk in _stream_chat_impl(
            SimpleNamespace(handler=None), db, session, request
        ):
            for line in chunk.splitlines():
                if line.startswith("data: "):
                    streamed.append(json.loads(line[len("data: ") :]))

    asyncio.run(_drive())

    (result,) = [e for e in streamed if e.get("type") == "tool_result"]
    persisted = [m for m in db.get_messages(session["id"]) if m["role"] == "assistant"]
    return result, message_to_response(persisted[0])


@pytest.mark.parametrize("wire_of", [_sidecar_wire, _gaiacpp_wire])
def test_a_relayed_card_is_streamed_and_saved_with_its_step(
    wire_of, tmp_path, monkeypatch
):
    result, reopened = _stream_and_reopen(
        wire_of("turn off memory"), tmp_path, monkeypatch
    )
    assert result["render"] == app_help.APP_HELP_CARD_KIND
    assert result["data"]["items"][0] == {"setting": "memory"}
    cards = [(s.render, s.data) for s in reopened.agent_steps if s.render]
    assert cards == [(app_help.APP_HELP_CARD_KIND, result["data"])]


@pytest.mark.parametrize("answer", ["No mailbox is connected.", ""])
def test_the_connect_button_is_still_there_when_the_chat_is_reopened(
    answer, tmp_path, monkeypatch
):
    card = connect_card(["google", "microsoft"], agent_id="installed:gaia")
    data = {"error": "No mailbox.", "success": False, CONNECT_CARD_KEY: card}
    wire = [
        {"type": "tool_call", "tool": "call_tool", "args": {"name": "list_inbox"}},
        {
            "type": "tool_result",
            "tool": "call_tool",
            "ran": "list_inbox",
            "data": data,
        },
        {"type": "final", "answer": answer},
    ]
    result, reopened = _stream_and_reopen(wire, tmp_path, monkeypatch)
    assert result["render"] == CONNECT_CARD_KIND
    cards = [(s.render, s.data) for s in reopened.agent_steps if s.render]
    assert cards == [(CONNECT_CARD_KIND, result["data"])]
    assert result["data"]["providers"] == ["google", "microsoft"]
    # The phone omits this desktop control. It still needs a readable answer.
    assert reopened.content.strip()
    assert reopened.failed is (not answer)


@pytest.mark.parametrize(
    "skill,tool",
    [("calendar", "list_calendar_events"), ("send-email", "list_drafts")],
)
def test_a_native_skill_connect_button_reaches_the_saved_step(
    skill, tool, tmp_path, monkeypatch
):
    payload = {"error": "No account.", "success": False, "action": tool}
    if skill == "calendar":
        payload["status"] = "error"
    with_connect_remedy(
        payload, ["google"], agent_id="installed:gaia", surface="agent_ui"
    )
    # skill_service._reply after gaiacpp takes out its own bookkeeping.
    data = {
        "status": "error",
        "skill_tool": f"{skill}/{tool}",
        "result": payload,
        "error": payload["error"],
    }
    args = {"skill": skill, "tool": tool, "arguments": {}}
    wire = [
        {"type": "tool_call", "tool": "run_skill_tool", "args": args},
        {
            "type": "tool_result",
            "tool": "run_skill_tool",
            "ran": "run_skill_tool",
            "data": data,
        },
        {"type": "final", "answer": "Connect your account."},
    ]
    result, reopened = _stream_and_reopen(wire, tmp_path, monkeypatch)
    assert result["success"] is False
    assert result["summary"] == "No account."
    assert result["render"] == CONNECT_CARD_KIND
    assert result["data"]["providers"] == ["google"]
    (step,) = [s for s in reopened.agent_steps if s.render]
    assert (step.render, step.data, step.result) == (
        CONNECT_CARD_KIND,
        result["data"],
        result["summary"],
    )


def test_a_gaiacpp_result_from_another_tool_never_becomes_the_card():
    import gaia.ui.sidecar.relay as relay_module

    class _Handler:
        def __init__(self):
            self.events = []

        def _emit(self, event):
            self.events.append(event)

        def set_relay_question(self, request_id):
            pass

        def record_tool_result(self, data, success):
            return None

    handler = _Handler()
    data = _Agent()._app_help("turn off memory")
    relay_module._dispatch_one(
        handler, {"type": "tool_result", "tool": "file_read", "data": data}
    )
    (result,) = handler.events
    assert "render" not in result
