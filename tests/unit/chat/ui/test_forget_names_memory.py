# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The finished "Deleted from memory" row names the memory that went (#9643).

forget is called with an id, which the row hides, so only the result can say
what was removed. A sensitive memory's text is never sent, only that it was one.
"""

from __future__ import annotations

import pytest

from gaia.ui.event_narration import forget_result_narration
from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import GAIA_PROFILE
from gaia.ui.sse_handler import SSEOutputHandler

from .test_empty_answer_tail import _run

GAIACPP_ID = "mc46ac16e8fd97649"


def _drain(handler):
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return events


def _relayed_forget(data, **fields):
    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {"type": "tool_call", "tool": "forget", "args": {"id": GAIACPP_ID}},
        GAIA_PROFILE,
    )
    relay._dispatch_one(
        handler,
        {"type": "tool_result", "tool": "forget", "data": data, **fields},
        GAIA_PROFILE,
    )
    events = _drain(handler)
    return events, next(e for e in events if e["type"] == "tool_result")


def test_a_relayed_forget_names_the_memory_on_its_result():
    events, result = _relayed_forget(
        {"status": "success", "erased": "Allergic to shellfish"}
    )
    assert events[0]["narration"] == "Deleting from memory"
    assert result["narration"] == "Deleting from memory: Allergic to shellfish"


def test_a_long_memory_is_shortened():
    long_fact = "User's favourite hiking trails are " + ", ".join(
        f"trail {n}" for n in range(40)
    )
    _, result = _relayed_forget({"status": "success", "erased": long_fact})
    detail = result["narration"].split(": ", 1)[1]
    assert len(detail) <= 80 and detail.endswith("…")
    assert long_fact.startswith(detail[:-1])


@pytest.mark.parametrize("status", ["success", "removed"])
def test_a_relayed_sensitive_forget_says_private_and_nothing_else(status):
    _, result = _relayed_forget({"status": status, "sensitive": True})
    assert result["narration"] == "Deleting from memory: [private]"
    assert result["summary"] == "Forgot a private memory"


def test_a_private_memorys_text_in_the_agents_own_line_is_dropped():
    _, result = _relayed_forget(
        {"status": "success", "sensitive": True}, preview="Forgot: sees a therapist"
    )
    assert "therapist" not in str(result)
    assert result["summary"] == "Forgot a private memory"


def test_a_failed_private_forget_does_not_claim_the_memory_was_removed():
    _, result = _relayed_forget(
        {"status": "error", "error": "Memory unavailable", "sensitive": True},
        preview="Forgot a private memory",
    )
    assert not result["success"]
    assert "Memory unavailable" in result["summary"]


def test_a_failed_or_older_forget_result_keeps_the_call_narration():
    _, missing = _relayed_forget(
        {"status": "error", "error": f"No memory with id {GAIACPP_ID}"}
    )
    _, older = _relayed_forget({"status": "success"})
    assert "narration" not in missing and "narration" not in older


@pytest.mark.parametrize(
    "data, narration",
    [
        (
            {"status": "removed", "knowledge_id": "k1", "erased": "Likes sencha"},
            "Deleting from memory: Likes sencha",
        ),
        (
            {"status": "removed", "knowledge_id": "k1", "sensitive": True},
            "Deleting from memory: [private]",
        ),
    ],
)
def test_the_python_agents_forget_result_names_it_too(data, narration):
    handler = SSEOutputHandler()
    handler.print_tool_usage("forget")
    handler.pretty_print_json(
        {"knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2"}, title="Arguments"
    )
    handler.pretty_print_json(data, title="Result")
    result = next(e for e in _drain(handler) if e["type"] == "tool_result")
    assert result["narration"] == narration


def test_only_forget_results_are_renamed():
    assert forget_result_narration("remember", {"erased": "x"}) is None
    assert forget_result_narration("forget", "Deleted") is None
    assert forget_result_narration("forget", {"erased": "  "}) is None


@pytest.mark.asyncio
async def test_the_named_row_is_saved_with_the_turn(chat_runtime):
    """Reopening the chat shows the same row the live turn did."""
    start = {
        "type": "tool_start",
        "tool": "forget",
        "narration": "Deleting from memory",
    }
    result = {
        "type": "tool_result",
        "tool": "forget",
        "success": True,
        "summary": "Deleted",
        "narration": "Deleting from memory: Allergic to shellfish",
    }

    sid, _events = await _run(chat_runtime, [start, result])

    [step] = [
        s
        for s in chat_runtime.get_messages(sid)[-1]["agent_steps"]
        if s["type"] == "tool"
    ]
    assert step["narration"] == "Deleting from memory: Allergic to shellfish"
