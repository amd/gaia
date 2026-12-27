# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Reasoning that streams in pieces is saved as one Thought, not one step per piece.

The native agent streams its reasoning a few characters at a time; the saved
chat must hold the whole thought so the Thought row comes back after a reload.
"""

import asyncio
import json

import pytest

from gaia.ui import _chat_helpers as helpers
from gaia.ui.models import ChatRequest

pytestmark = pytest.mark.asyncio


class _ScriptedAgent:
    """Cached agent that emits the given events, then answers."""

    def __init__(self, events, answer):
        self.model_id = "M-GGUF"
        self.conversation_history = []
        self.indexed_files = set()
        self._cancel_event = None
        self.console = None
        self.events = events
        self.answer = answer
        self._session_id = None

    def _register_tools(self):
        pass

    def process_query(self, message):
        handler = helpers._active_sse_handlers.get(self._session_id)
        for event in self.events:
            handler._emit(event)
        return {
            "result": self.answer,
            "model_messages": [
                {"role": "user", "content": message},
                {"role": "assistant", "content": self.answer},
            ],
        }


async def _saved_steps(db, events, answer):
    agent = _ScriptedAgent(events, answer)
    session = db.create_session(model="M-GGUF", agent_type="chat")
    agent._session_id = session["id"]
    helpers._store_agent(session["id"], "M-GGUF", [], agent, "chat")
    request = ChatRequest(session_id=session["id"], message="Plan Lisbon", stream=True)

    async def consume():
        async for chunk in helpers._stream_chat_response(db, session, request):
            for line in chunk.splitlines():
                if line.startswith("data: "):
                    json.loads(line[len("data: ") :])

    await asyncio.wait_for(consume(), timeout=15)
    return db.get_messages(session["id"])[-1]["agent_steps"]


def _thinking(text):
    return {"type": "thinking", "content": text}


async def test_streamed_reasoning_pieces_are_saved_as_one_thought(chat_runtime):
    pieces = ["Three", " days", ": Alfama", ", Belem", ", Sintra."]
    steps = await _saved_steps(
        chat_runtime,
        [*map(_thinking, pieces), {"type": "chunk", "content": "Day 1: Alfama."}],
        "Day 1: Alfama.",
    )

    thoughts = [s for s in steps if s["type"] == "thinking"]
    assert [t["detail"] for t in thoughts] == ["Three days: Alfama, Belem, Sintra."]
    assert "latencyMs" in thoughts[0]


async def test_reasoning_on_either_side_of_a_tool_stays_two_thoughts(chat_runtime):
    steps = await _saved_steps(
        chat_runtime,
        [
            _thinking("Look it up"),
            {"type": "tool_start", "tool": "search_file", "detail": "lisbon"},
            {"type": "tool_result", "title": "Found 1 file", "success": True},
            _thinking("Now "),
            _thinking("answer"),
        ],
        "Day 1: Alfama.",
    )

    assert [(s["type"], s.get("detail")) for s in steps if s["type"] != "tool"] == [
        ("thinking", "Look it up"),
        ("thinking", "Now answer"),
    ]
