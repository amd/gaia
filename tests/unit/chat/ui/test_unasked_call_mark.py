# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A call that ran without asking is marked on its own step, not shown as a second row.

With Full access on, every gated call used to add a warning row under its step,
"Full access is on, so GAIA didn't ask first. Running command: ...", so a turn of
30 commands drew 60 rows. Both engines now mark the call's step instead, and a
chat saved before that still opens without the extra rows.
"""

from __future__ import annotations

import json

import pytest

from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import GAIA_PROFILE
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator
from gaia.ui.utils import (
    fold_auto_approved_rows,
    mark_running_call_auto_approved,
    message_to_response,
)

from .test_empty_answer_tail import _run, runtime  # noqa: F401  (fixture)

_FULL = "Full access is on, so GAIA didn't ask first. Running command: ls"


def _drain(handler):
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return events


def test_the_python_engine_names_the_call_it_ran_unasked():
    handler = SSEOutputHandler()
    handler.auto_approve_gated_tools = True
    assert handler.confirm_tool_execution("run_shell_command", {"command": "ls"})
    [note] = [e for e in _drain(handler) if e.get("type") == "status"]
    assert note["message"] == (
        "Full access is on, so GAIA didn't ask first. Listing files"
    )
    assert note["auto_approved"] == {
        "action": "run_shell_command",
        "mode": "full_access",
    }


def test_accept_edits_says_which_mode_let_it_run(tmp_path):
    handler = SSEOutputHandler()
    handler.accept_edits = True
    handler.edit_roots = (str(tmp_path),)
    assert handler.confirm_tool_execution(
        "edit_file", {"file_path": str(tmp_path / "a.txt")}
    )
    [note] = [e for e in _drain(handler) if e.get("type") == "status"]
    assert note["auto_approved"] == {"action": "edit_file", "mode": "accept_edits"}


def test_a_relayed_python_engine_is_marked_from_its_own_line():
    """The sidecar wire is unchanged, so agents already installed get the mark too."""
    source = SSEOutputHandler()
    source.auto_approve_gated_tools = True
    source.confirm_tool_execution("run_shell_command", {"command": "ls"})
    [event] = [e for e in _drain(source) if e.get("type") == "status"]
    [wire] = CanonicalTranslator(run_id="run-1", agent_id="gaia").translate(event)
    line = "Full access is on, so GAIA didn't ask first. Listing files"
    assert wire == {"type": "status", "message": line, "level": "warning"}

    handler = SSEOutputHandler()
    relay._dispatch_one(handler, wire, GAIA_PROFILE)
    assert _drain(handler) == [
        {
            "type": "status",
            "status": "warning",
            "message": line,
            "auto_approved": {"mode": "full_access"},
        }
    ]


def test_a_relayed_accept_edits_line_names_its_mode():
    handler = SSEOutputHandler()
    line = "Accept edits is on, so GAIA didn't ask first. Editing file: a.txt"
    relay._dispatch_one(handler, {"type": "status", "message": line}, GAIA_PROFILE)
    [event] = _drain(handler)
    assert event["auto_approved"] == {"mode": "accept_edits"}


def test_any_other_relayed_line_carries_no_mark():
    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {"type": "status", "message": "MCP servers not loaded", "level": "warning"},
        GAIA_PROFILE,
    )
    [event] = _drain(handler)
    assert "auto_approved" not in event


def test_marking_needs_a_call_still_running():
    running = [{"type": "tool", "tool": "run_shell_command"}]
    assert mark_running_call_auto_approved(running, {"mode": "full_access"})
    assert running[0]["autoApproved"] == "full_access"

    finished = [{"type": "tool", "tool": "run_shell_command", "success": True}]
    assert not mark_running_call_auto_approved(finished, {"mode": "full_access"})
    assert "autoApproved" not in finished[0]
    assert not mark_running_call_auto_approved([], {})


def test_an_unknown_mode_is_kept_as_a_row(caplog):
    running = [{"type": "tool", "tool": "run_shell_command"}]
    assert not mark_running_call_auto_approved(running, {"mode": "yolo"})
    assert "autoApproved" not in running[0]
    assert any("Unknown auto-approval mode" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_a_saved_turn_has_one_step_per_call(runtime):  # noqa: F811
    note = {
        "type": "status",
        "status": "warning",
        "message": _FULL,
        "auto_approved": {"action": "run_shell_command", "mode": "full_access"},
    }
    tool = {"type": "tool_start", "tool": "run_shell_command", "detail": "ls"}
    result = {"type": "tool_result", "title": "Listed 3 files", "success": True}

    sid, _events = await _run(runtime, [tool, note, result, tool, note, result])

    steps = runtime.get_messages(sid)[-1]["agent_steps"]
    assert [(s["type"], s.get("autoApproved")) for s in steps] == [
        ("tool", "full_access"),
        ("tool", "full_access"),
    ]


@pytest.mark.asyncio
async def test_a_note_with_no_call_running_is_still_saved(runtime):  # noqa: F811
    note = {
        "type": "status",
        "status": "warning",
        "message": _FULL,
        "auto_approved": {"action": "run_shell_command", "mode": "full_access"},
    }
    tool = {"type": "tool_start", "tool": "run_shell_command", "detail": "ls"}
    result = {"type": "tool_result", "title": "Listed 3 files", "success": True}
    sid, _events = await _run(runtime, [tool, result, note])

    steps = runtime.get_messages(sid)[-1]["agent_steps"]
    assert [(s["type"], s.get("autoApproved")) for s in steps] == [
        ("tool", None),
        ("status", None),
    ]
    assert steps[1]["label"] == _FULL


def test_a_chat_saved_before_this_opens_without_the_extra_rows():
    saved = [
        {"id": 1, "type": "tool", "label": "Using run_shell_command", "success": True},
        {"id": 2, "type": "status", "label": _FULL, "success": False},
        {"id": 3, "type": "thinking", "label": "Thinking", "detail": "next"},
        {"id": 4, "type": "tool", "label": "Using edit_file", "success": True},
        {
            "id": 5,
            "type": "status",
            "label": "Accept edits is on, so GAIA didn't ask first. Editing file: a.txt",
            "success": False,
        },
        {
            "id": 6,
            "type": "status",
            "label": "MCP servers not loaded",
            "success": False,
        },
    ]
    message = {
        "id": 7,
        "session_id": "s",
        "role": "assistant",
        "content": "Done.",
        "created_at": "2026-10-15T00:00:00",
        "agent_steps": json.dumps(saved),
    }
    steps = message_to_response(message).agent_steps
    assert [(s.id, s.autoApproved) for s in steps] == [
        (1, "full_access"),
        (3, None),
        (4, "accept_edits"),
        (6, None),
    ]


def test_an_old_row_with_no_call_before_it_stays():
    rows = [{"id": 1, "type": "status", "label": _FULL, "success": False}]
    assert fold_auto_approved_rows(rows) == rows
