# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A warning the GAIA sidecar raises reaches the Agent UI as a warning.

Over the relay it used to arrive as a plain status line, which the Agent UI
only uses for the live line, so a notice such as "these MCP servers were
dropped" never appeared in the window.
"""

from __future__ import annotations

import pytest

from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import GAIA_PROFILE
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator

from .test_empty_answer_tail import _run, runtime  # noqa: F401  (fixture)

_NOTICE = "MCP servers not loaded: weatherbox. Loading them failed: bad JSON"


def _drain(handler):
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return events


def test_the_sidecar_keeps_a_warnings_level_on_the_wire():
    source = SSEOutputHandler()
    source.print_warning(_NOTICE)
    [event] = _drain(source)

    translator = CanonicalTranslator(run_id="run-1", agent_id="gaia")
    assert translator.translate(event) == [
        {"type": "status", "message": _NOTICE, "level": "warning"}
    ]


def test_a_progress_line_carries_no_level():
    translator = CanonicalTranslator(run_id="run-1", agent_id="gaia")
    [out] = translator.translate(
        {"type": "status", "status": "working", "message": "Reading your request"}
    )
    assert "level" not in out


def test_the_agent_ui_shows_a_relayed_warning_as_a_warning():
    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {"type": "status", "message": _NOTICE, "level": "warning"},
        GAIA_PROFILE,
    )
    assert _drain(handler) == [
        {"type": "status", "status": "warning", "message": _NOTICE}
    ]


def test_a_relayed_progress_line_stays_a_plain_status():
    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler, {"type": "status", "message": "Reading your request"}, GAIA_PROFILE
    )
    assert _drain(handler) == [{"type": "status", "message": "Reading your request"}]


def test_a_relayed_reasoning_count_reads_as_the_python_engine_says_it():
    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "status",
            "message": "Reasoning - 54 words so far",
            "phase": "reasoning",
            "words": 54,
        },
        GAIA_PROFILE,
    )
    assert _drain(handler) == [
        {
            "type": "status",
            "message": "Thinking it through — 54 words so far",
            "phase": "reasoning",
            "words": 54,
        }
    ]


@pytest.mark.asyncio
async def test_a_warning_is_saved_with_the_turns_steps(runtime):  # noqa: F811
    """A short turn ends in seconds; the warning must still be there on reopening."""
    warning = {
        "type": "status",
        "status": "warning",
        "message": _NOTICE,
        "key": "chat.mcpLoadFailed",
        "params": {"namesSuffix": ": weatherbox", "error": "bad JSON"},
    }
    tool = {"type": "tool_start", "tool": "search_file", "detail": "notes"}
    result = {"type": "tool_result", "title": "Found 2 files", "success": True}
    progress = {"type": "status", "status": "working", "message": "Reading"}

    sid, _events = await _run(runtime, [warning, progress, tool, result])

    steps = runtime.get_messages(sid)[-1]["agent_steps"]
    assert [(s["type"], s["label"], s.get("success")) for s in steps] == [
        ("status", _NOTICE, False),
        ("tool", "Using search_file", True),
    ]
    assert not any(s["active"] for s in steps)
    # The saved row keeps its key/params, so a reopened chat renders it in the
    # reader's language instead of the stored English label (#7116).
    assert steps[0]["key"] == "chat.mcpLoadFailed"
    assert steps[0]["params"] == {"namesSuffix": ": weatherbox", "error": "bad JSON"}


_PARAMS = {"namesSuffix": ": weatherbox", "error": "bad JSON"}


def test_the_translator_keeps_a_warnings_key_and_params():
    source = SSEOutputHandler()
    source.print_warning(_NOTICE, key="chat.mcpLoadFailed", params=_PARAMS)
    [event] = _drain(source)

    translator = CanonicalTranslator(run_id="run-1", agent_id="gaia")
    assert translator.translate(event) == [
        {
            "type": "status",
            "message": _NOTICE,
            "level": "warning",
            "key": "chat.mcpLoadFailed",
            "params": _PARAMS,
        }
    ]


def test_the_relay_keeps_a_warnings_key_and_params():
    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "status",
            "message": _NOTICE,
            "level": "warning",
            "key": "chat.mcpLoadFailed",
            "params": _PARAMS,
        },
        GAIA_PROFILE,
    )
    assert _drain(handler) == [
        {
            "type": "status",
            "status": "warning",
            "message": _NOTICE,
            "key": "chat.mcpLoadFailed",
            "params": _PARAMS,
        }
    ]
