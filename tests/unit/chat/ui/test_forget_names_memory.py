# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The finished "Deleted from memory" row names the memory that went (#9643).

forget is called with an id, which the row hides, so only the result can say
what was removed. A sensitive memory's text is never sent, only that it was one.
"""

from __future__ import annotations

from contextlib import closing
from pathlib import Path

import pytest

from gaia.agents.base.memory_store import MemoryStore
from gaia.ui.event_narration import memory_result_narration
from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import GAIA_PROFILE
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator
from tests.unit.test_memory_correction_supersedes import _Host, _memory_tools, _remember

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
    assert memory_result_narration("remember", {"erased": "x"}) is None
    assert memory_result_narration("forget", "Deleted") is None
    assert memory_result_narration("forget", {"erased": "  "}) is None


# The words a person reads for each write to a private memory.
PRIVATE_LINES = {
    "remember": "Saved a private memory",
    "update_memory": "Updated a private memory",
    "forget": "Forgot a private memory",
}


@pytest.mark.parametrize("tool, line", PRIVATE_LINES.items())
@pytest.mark.parametrize("relayed", [True, False], ids=["gaiacpp", "gaiapy"])
def test_the_stored_flag_hides_a_memory_the_call_did_not_call_private(
    tool, line, relayed
):
    """The call showed its text before anyone knew; the result takes it off."""
    text = "Seeing a therapist on Tuesdays"
    args = {"id": GAIACPP_ID} if tool == "forget" else {"fact": text}
    data = {"status": "success", "sensitive": True, "message": f"Remembered: {text}"}
    handler = SSEOutputHandler()
    if relayed:
        call = {"type": "tool_call", "tool": tool, "args": args}
        done = {"type": "tool_result", "tool": tool, "data": data, "preview": text}
        for event in (call, done):
            relay._dispatch_one(handler, event, GAIA_PROFILE)
    else:
        handler.print_tool_usage(tool)
        handler.pretty_print_json(args, title="Arguments")
        handler.pretty_print_json(data, title="Result")
    result = next(e for e in _drain(handler) if e["type"] == "tool_result")
    assert result["summary"] == line
    assert "therapist" not in str(result)
    if tool != "forget":
        assert "[private]" in result["detail"] and ":" not in result["narration"]


@pytest.mark.parametrize("private", [True, False], ids=["private", "public"])
@pytest.mark.parametrize("tool", PRIVATE_LINES)
def test_python_memory_steps_and_outputs_survive_the_sidecar(tmp_path, tool, private):
    """An unmarked repeat, edit or deletion must respect the stored flag in both apps."""
    fact = "Prefers cedar stationery"
    with closing(MemoryStore(db_path=tmp_path / "memory.db")) as store:
        host = _Host(store)
        first = _remember(host, fact, fact, sensitive="true" if private else "false")
        args = {
            "remember": {"fact": fact, "category": "todo"},
            "update_memory": {"knowledge_id": first["knowledge_id"], "entity": "paper"},
            "forget": {"knowledge_id": first["knowledge_id"]},
        }[tool]
        with _memory_tools(host) as tools:
            data = tools[tool](**args)
    assert data.get("sensitive", False) is private
    sender = SSEOutputHandler()
    sender.print_tool_usage(tool)
    sender.pretty_print_json(args, "Arguments")
    sender.pretty_print_json(data, "Result")
    sender.print_tool_complete()
    direct = _drain(sender)
    translator = CanonicalTranslator("r1", agent_id="gaia")
    receiver = SSEOutputHandler()
    for event in direct:
        for wire in translator.translate(event):
            relay._dispatch_one(receiver, wire, GAIA_PROFILE)

    for handler, events in ((sender, direct), (receiver, _drain(receiver))):
        result = next(e for e in events if e["type"] == "tool_result")
        assert result["success"]
        if tool == "remember":
            [output] = handler.turn_ledger.summary(location=None)["outputs"]
            assert output["name"] == ("[private]" if private else fact)
        if private:
            assert result["summary"] == PRIVATE_LINES[tool]
            assert fact not in str(result)
            if tool == "forget":
                assert result["narration"] == "Deleting from memory: [private]"
            else:
                assert "[private]" in result["detail"]
        else:
            assert result["summary"] != PRIVATE_LINES[tool]
            assert "[private]" not in str(result)


@pytest.mark.parametrize(
    "tool, data",
    [
        ("recall", {"status": "success", "sensitive": True}),
        ("remember", {"status": "skipped", "sensitive": True}),
        ("remember", {"status": "stored", "sensitive": "false"}),
        ("forget", {"status": "error", "sensitive": True, "error": "Unavailable"}),
    ],
)
def test_only_a_successful_private_write_carries_the_flag(tool, data):
    handler = SSEOutputHandler()
    handler.print_tool_usage(tool)
    handler.pretty_print_json({}, "Arguments")
    handler.pretty_print_json(data, "Result")
    result = next(e for e in _drain(handler) if e["type"] == "tool_result")
    assert "sensitive" not in result
    assert result["summary"] not in PRIVATE_LINES.values()


def test_the_agent_ui_translates_the_same_sentences():
    """It finds them by their English text, so the two must match."""
    root = Path(__file__).resolve().parents[4]
    english = root / "src/gaia/apps/webui/src/i18n/locales/en.ts"
    text = english.read_text(encoding="utf-8")
    for tool, line in PRIVATE_LINES.items():
        assert f"'tool.{tool}.resultPrivate': '{line}'" in text


def test_an_ordinary_memory_result_is_left_alone():
    _, result = _relayed_forget(
        {"status": "success", "erased": "Likes sencha"}, preview="Forgot: Likes sencha"
    )
    assert "Likes sencha" in result["summary"] and "detail" not in result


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
