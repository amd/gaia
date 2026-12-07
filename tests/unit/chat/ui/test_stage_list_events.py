# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An update_plan call reaches the chat as the turn's checklist, never as a step."""

from __future__ import annotations

import pytest

from gaia.agents.tools.plan_tools import PLAN_RULE, PlanToolsMixin, check_stages
from gaia.ui.sidecar.relay import _dispatch_one
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator

ITEMS = [
    {"content": "Get the price", "status": "completed"},
    {"content": "Check market signals", "status": "in_progress"},
    {"content": "Reason about a bottom", "status": "pending"},
]


def _drain(handler: SSEOutputHandler) -> list:
    events = []
    while not handler.event_queue.empty():
        event = handler.event_queue.get_nowait()
        if event:
            events.append(event)
    return events


def _checklist(events: list) -> list:
    return [e for e in events if e["type"] == "plan"]


def test_a_good_list_passes_as_sent():
    assert check_stages([{"content": "  Get the price ", "status": "in_progress"}]) == [
        {"content": "Get the price", "status": "in_progress"}
    ]


@pytest.mark.parametrize(
    "items, says",
    [
        ([], "1 to 8 stages, got 0"),
        ([{"content": "a", "status": "pending"}] * 9, "got 9"),
        ([{"content": " ", "status": "pending"}], 'stage 1 must be {"content"'),
        (["Get the price"], "got 'Get the price'"),
        ([{"text": "Get the price", "status": "pending"}], "got {'text'"),
        ([{"content": "a", "status": "done"}], "status 'done'"),
        ([{"content": "a" * 121, "status": "pending"}], "121 characters"),
        ([{"content": "a", "status": "in_progress"}] * 2, "2 stages are in_progress"),
        ("Get the price", "got str"),
    ],
)
def test_a_bad_list_is_refused_by_name(items, says):
    with pytest.raises(ValueError, match=says):
        check_stages(items)


def test_the_tool_answers_a_bad_list_with_what_to_fix():
    from gaia.agents.base.tools import _TOOL_REGISTRY

    PlanToolsMixin().register_plan_tools()
    update_plan = _TOOL_REGISTRY["update_plan"]["function"]
    assert update_plan(items=ITEMS) == {
        "status": "success",
        "message": "The user sees the plan.",
    }
    refused = update_plan(items=[])
    assert refused["status"] == "error"
    assert "1 to 8 stages" in refused["error"]


def test_an_in_process_call_becomes_the_checklist_and_nothing_else():
    handler = SSEOutputHandler()
    handler.print_tool_usage("update_plan")
    handler.pretty_print_json({"items": ITEMS}, "Arguments")
    handler.pretty_print_json({"status": "success", "message": "ok"}, "Tool Result")
    handler.print_tool_complete()

    events = _drain(handler)
    assert [e["type"] for e in events] == ["plan"]
    assert events[0]["steps"] == [i["content"] for i in ITEMS]
    assert events[0]["stage_statuses"] == ["completed", "in_progress", "pending"]


def test_the_next_call_is_a_step_again():
    handler = SSEOutputHandler()
    handler.print_tool_usage("update_plan")
    handler.pretty_print_json({"items": ITEMS}, "Arguments")
    handler.print_tool_complete()
    handler.print_tool_usage("search_web")
    handler.pretty_print_json({"query": "bitcoin"}, "Arguments")
    handler.print_tool_complete()

    assert [e["type"] for e in _drain(handler)] == [
        "plan",
        "tool_start",
        "tool_args",
        "tool_end",
    ]


def test_words_written_before_the_plan_stay_a_note():
    handler = SSEOutputHandler()
    handler._emit({"type": "chunk", "content": "Let me look this up."})
    handler.print_tool_usage("update_plan")
    handler.pretty_print_json({"items": ITEMS}, "Arguments")

    events = [e for e in _drain(handler) if e["type"] != "chunk"]
    assert [e["type"] for e in events] == ["commentary", "plan"]
    assert events[0]["content"] == "Let me look this up."


def test_a_list_the_tool_refuses_is_not_shown():
    handler = SSEOutputHandler()
    handler.print_tool_usage("update_plan")
    handler.pretty_print_json({"items": []}, "Arguments")

    assert _checklist(_drain(handler)) == []


def test_a_relayed_gaiacpp_call_becomes_the_checklist():
    handler = SSEOutputHandler()
    _dispatch_one(
        handler, {"type": "tool_call", "tool": "update_plan", "args": {"items": ITEMS}}
    )
    _dispatch_one(
        handler,
        {"type": "tool_result", "tool": "update_plan", "data": {"status": "success"}},
    )

    events = _drain(handler)
    assert [e["type"] for e in events] == ["plan"]
    assert events[0]["stage_statuses"] == ["completed", "in_progress", "pending"]


def test_a_call_in_the_python_engine_reaches_the_app_as_the_checklist():
    # The engine's own handler intercepts the call; the stage states must survive the wire.
    engine = SSEOutputHandler()
    engine.print_tool_usage("update_plan")
    engine.pretty_print_json({"items": ITEMS}, "Arguments")
    engine.pretty_print_json({"status": "success"}, "Tool Result")
    engine.print_tool_complete()
    translator = CanonicalTranslator("run-1", agent_id="gaia")
    wire = [w for e in _drain(engine) for w in translator.translate(e)]

    app = SSEOutputHandler()
    for event in wire:
        _dispatch_one(app, event)
    events = _drain(app)
    assert [e["type"] for e in events] == ["plan"]
    assert events[0]["steps"] == [i["content"] for i in ITEMS]
    assert events[0]["stage_statuses"] == ["completed", "in_progress", "pending"]


def test_the_rule_names_the_tool_and_when_to_skip_it():
    assert "update_plan" in PLAN_RULE
    assert "one or two calls" in PLAN_RULE


def test_the_reply_format_opens_a_longer_job_with_the_stage_list():
    from gaia.agents.base.agent import Agent
    from gaia.agents.tools.plan_tools import _MULTI_STEP_EXAMPLE, with_stages_first

    # If the base format's example changes, the swap would quietly do nothing.
    assert _MULTI_STEP_EXAMPLE in Agent._PLANNING_FORMAT
    swapped = with_stages_first(Agent._PLANNING_FORMAT)
    assert _MULTI_STEP_EXAMPLE not in swapped
    assert '"tool": "update_plan", "tool_args": {"items": [{"content": ' in swapped


def test_the_rule_shows_what_a_stage_looks_like():
    assert '{"content": "Find the current price", "status": "in_progress"}' in PLAN_RULE


def test_retracted_draft_answer_does_not_leak_as_commentary_on_update_plan():
    handler = SSEOutputHandler()
    handler._emit({"type": "chunk", "content": "I saved report.md."})
    handler.supersede_answer("Checking the saved file")
    handler.print_tool_usage("update_plan")
    handler.pretty_print_json({"items": ITEMS}, "Arguments")

    events = [e for e in _drain(handler) if e["type"] != "chunk"]
    assert [e["type"] for e in events] == ["status", "plan"]
    assert events[0]["retracts_answer"] is True
    assert not any(e["type"] == "commentary" for e in events)
