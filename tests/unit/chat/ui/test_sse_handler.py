# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for SSEOutputHandler and its helper functions.

Tests the SSE bridge that converts agent console events into typed JSON
events queued for Server-Sent Events delivery to the frontend.
"""

import queue
import re
import time
from pathlib import Path

import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.ui import sse_handler as sse_module
from gaia.ui.sse_handler import (
    SSEOutputHandler,
    _fix_double_escaped,
    _format_tool_args,
    _strip_balanced_json_blobs,
    _summarize_tool_result,
    _tool_description,
    strip_tool_call_markup,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def handler():
    """Create a fresh SSEOutputHandler for each test."""
    return SSEOutputHandler()


def _drain(handler: SSEOutputHandler):
    """Drain all events from the handler's queue and return as a list."""
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return events


# ===========================================================================
# SSEOutputHandler - Initialization
# ===========================================================================


class TestSSEOutputHandlerInit:
    """Tests for SSEOutputHandler.__init__."""

    def test_event_queue_is_empty(self, handler):
        assert isinstance(handler.event_queue, queue.Queue)
        assert handler.event_queue.empty()

    def test_start_time_is_none(self, handler):
        assert handler._start_time is None

    def test_step_count_is_zero(self, handler):
        assert handler._step_count == 0

    def test_tool_count_is_zero(self, handler):
        assert handler._tool_count == 0

    def test_last_tool_name_is_none(self, handler):
        assert handler._last_tool_name is None

    def test_stream_buffer_is_empty_string(self, handler):
        assert handler._stream_buffer == ""


# ===========================================================================
# SSEOutputHandler._emit
# ===========================================================================


class TestEmit:
    """Tests for SSEOutputHandler._emit."""

    def test_emit_puts_event_on_queue(self, handler):
        event = {"type": "test", "data": 42}
        handler._emit(event)
        assert not handler.event_queue.empty()
        assert handler.event_queue.get_nowait() == event

    def test_emit_multiple_events_preserves_order(self, handler):
        events_in = [{"type": "a"}, {"type": "b"}, {"type": "c"}]
        for e in events_in:
            handler._emit(e)
        events_out = _drain(handler)
        assert events_out == events_in

    def test_emit_none_sentinel(self, handler):
        handler._emit(None)
        assert handler.event_queue.get_nowait() is None


class TestPolicyAlert:
    """Tests for SSEOutputHandler.print_policy_alert."""

    def test_policy_alert_event_shape(self, handler):
        handler.print_policy_alert(
            tool_name="drop_table",
            decision="BLOCK",
            reason="Production DB protection active.",
            rule_ids=["governance.block.destructive_db"],
            policy_version="v1.2.0",
            receipt_id="rcpt_abcd_1234",
        )

        assert handler.event_queue.get_nowait() == {
            "type": "policy_alert",
            "tool": "drop_table",
            "decision": "BLOCK",
            "reason": "Production DB protection active.",
            "rule_ids": ["governance.block.destructive_db"],
            "policy_version": "v1.2.0",
            "receipt_id": "rcpt_abcd_1234",
        }

    def test_policy_alert_omits_missing_receipt_id(self, handler):
        handler.print_policy_alert(
            tool_name="drop_table",
            decision="BLOCK",
            reason="blocked",
            rule_ids=[],
            policy_version="v1",
            receipt_id=None,
        )

        event = handler.event_queue.get_nowait()
        assert event["type"] == "policy_alert"
        assert "receipt_id" not in event


# ===========================================================================
# SSEOutputHandler._elapsed
# ===========================================================================


class TestElapsed:
    """Tests for SSEOutputHandler._elapsed."""

    def test_elapsed_without_start_time_returns_zero(self, handler):
        assert handler._elapsed() == 0.0

    def test_elapsed_with_start_time_returns_positive(self, handler):
        handler._start_time = time.time() - 1.5
        elapsed = handler._elapsed()
        assert elapsed >= 1.4
        assert elapsed <= 2.0

    def test_elapsed_returns_rounded_value(self, handler):
        handler._start_time = time.time() - 0.123
        elapsed = handler._elapsed()
        # Result should be a float rounded to 2 decimal places
        assert elapsed == round(elapsed, 2)


# ===========================================================================
# SSEOutputHandler.print_processing_start
# ===========================================================================


class TestPrintProcessingStart:
    """Tests for SSEOutputHandler.print_processing_start."""

    def test_sets_start_time(self, handler):
        handler.print_processing_start("hello", 10)
        assert handler._start_time is not None
        assert handler._start_time <= time.time()

    def test_resets_step_count(self, handler):
        handler._step_count = 5
        handler.print_processing_start("hello", 10)
        assert handler._step_count == 0

    def test_resets_tool_count(self, handler):
        handler._tool_count = 3
        handler.print_processing_start("hello", 10)
        assert handler._tool_count == 0

    def test_emits_processing_status_event(self, handler):
        """print_processing_start emits a 'working' status event naming the model."""
        handler.print_processing_start("hello", 10, model_id="qwen")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["type"] == "status"
        assert events[0]["status"] == "working"
        assert "qwen" in events[0]["message"]

    def test_emits_processing_status_event_no_model(self, handler):
        """When no model_id is provided the label falls back to 'LLM'."""
        handler.print_processing_start("hello", 10)
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["type"] == "status"
        assert "LLM" in events[0]["message"]

    def test_model_banner_is_tagged_for_the_debug_channel(self, handler):
        """'Processing with <model>...' names the harness, not the work (#2804)."""
        handler.print_processing_start("hello", 10, model_id="qwen")
        assert _drain(handler)[0]["channel"] == "debug"


# ===========================================================================
# SSEOutputHandler.print_step_header
# ===========================================================================


class TestPrintStepHeader:
    """Tests for SSEOutputHandler.print_step_header."""

    def test_sets_step_count(self, handler):
        handler.print_step_header(3, 10)
        assert handler._step_count == 3

    def test_emits_step_event(self, handler):
        handler.print_step_header(2, 5)
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {
            "type": "step",
            "step": 2,
            "total": 5,
            "status": "started",
            # The step counter describes the harness, not the user's work, so it
            # is tagged for the debug channel and filtered downstream (#2804).
            "channel": "debug",
        }


# ===========================================================================
# SSEOutputHandler.print_state_info
# ===========================================================================


class TestPrintStateInfo:
    """Tests for SSEOutputHandler.print_state_info.

    print_state_info is intentionally suppressed (no-op) because the
    internal agent state labels (PLANNING, DIRECT EXECUTION, etc.)
    duplicate the thinking step that immediately follows.
    """

    def test_suppressed_no_events(self, handler):
        handler.print_state_info("Analyzing document...")
        events = _drain(handler)
        assert len(events) == 0


# ===========================================================================
# SSEOutputHandler.print_thought
# ===========================================================================


class TestPrintThought:
    """Tests for SSEOutputHandler.print_thought."""

    def test_emits_thinking_event(self, handler):
        handler.print_thought("I should search for files first")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {
            "type": "thinking",
            "content": "I should search for files first\n",
        }

    def test_a_thought_already_ending_in_a_newline_is_not_doubled(self, handler):
        handler.print_thought("Plan step\n")
        assert _drain(handler)[0]["content"] == "Plan step\n"

    def test_an_empty_thought_stays_empty(self, handler):
        handler.print_thought("")
        assert _drain(handler)[0]["content"] == ""

    def test_adjacent_thoughts_do_not_fuse_when_joined(self, handler):
        handler.print_thought("Executing plan step")
        handler.print_thought("Start with the README")
        joined = "".join(e["content"] for e in _drain(handler))
        assert "stepStart" not in joined
        assert joined == "Executing plan step\nStart with the README\n"


# ===========================================================================
# SSEOutputHandler.print_goal
# ===========================================================================


class TestPrintGoal:
    """Tests for SSEOutputHandler.print_goal."""

    def test_emits_status_when_goal_is_truthy(self, handler):
        handler.print_goal("Find relevant code")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {
            "type": "status",
            "status": "working",
            "message": "Find relevant code",
        }

    def test_no_event_when_goal_is_empty_string(self, handler):
        handler.print_goal("")
        events = _drain(handler)
        assert len(events) == 0

    def test_no_event_when_goal_is_none(self, handler):
        handler.print_goal(None)
        events = _drain(handler)
        assert len(events) == 0


# ===========================================================================
# SSEOutputHandler.print_plan
# ===========================================================================


class TestPrintPlan:
    """Tests for SSEOutputHandler.print_plan."""

    def test_plan_with_tool_dicts(self, handler):
        plan = [
            {"tool": "search_file", "tool_args": {"query": "main"}},
            {"tool": "read_file"},
        ]
        handler.print_plan(plan, current_step=0)
        events = _drain(handler)
        assert len(events) == 1
        event = events[0]
        assert event["type"] == "plan"
        assert event["current_step"] == 0
        assert "search_file" in event["steps"][0]
        assert "query='main'" in event["steps"][0]
        assert event["steps"][1] == "read_file"

    def test_plan_items_keep_description_and_clip_long_args(self, handler):
        plan = [
            {
                "tool": "write_file",
                "tool_args": {"file_path": "a.md", "content": "x" * 5000},
                "description": "Write the memo",
            },
            "Check the totals",
        ]
        handler.print_plan(plan, current_step=1)
        items = _drain(handler)[0]["items"]
        assert items[0]["tool"] == "write_file"
        assert items[0]["description"] == "Write the memo"
        assert items[0]["args"]["file_path"] == "a.md"
        assert len(items[0]["args"]["content"]) == 300
        assert items[1] == {"description": "Check the totals"}

    def test_the_stage_list_is_not_a_plan_step(self, handler):
        stages = {"items": [{"content": "Find the price", "status": "in_progress"}]}
        plan = [
            {"tool": "update_plan", "tool_args": stages},
            {"tool": "search_web", "tool_args": {"query": "price"}},
            {"tool": "fetch_page", "tool_args": {"url": "https://x.test"}},
        ]
        handler.print_plan(plan, current_step=1)
        event = _drain(handler)[0]
        assert [item["tool"] for item in event["items"]] == ["search_web", "fetch_page"]
        assert "Updating the plan" not in event["step_narrations"]
        assert len(event["steps"]) == 2
        assert event["current_step"] == 0

    def test_a_plan_of_only_the_stage_list_sends_nothing(self, handler):
        plan = [{"tool": "update_plan", "tool_args": {"items": []}}]
        handler.print_plan(plan, current_step=0)
        assert _drain(handler) == []

    def test_plan_with_tool_dict_no_args(self, handler):
        plan = [{"tool": "list_files"}]
        handler.print_plan(plan)
        events = _drain(handler)
        assert events[0]["steps"] == ["list_files"]

    def test_plan_with_tool_dict_empty_args(self, handler):
        plan = [{"tool": "list_files", "tool_args": {}}]
        handler.print_plan(plan)
        events = _drain(handler)
        # Empty tool_args is falsy, so no args_str appended
        assert events[0]["steps"] == ["list_files"]

    def test_plan_with_non_tool_dicts(self, handler):
        plan = [{"action": "think", "reason": "analyze"}]
        handler.print_plan(plan)
        events = _drain(handler)
        # Non-tool dicts are json-serialized
        step_str = events[0]["steps"][0]
        assert '"action"' in step_str
        assert '"think"' in step_str

    def test_plan_with_strings(self, handler):
        plan = ["Step 1: Search files", "Step 2: Analyze"]
        handler.print_plan(plan)
        events = _drain(handler)
        assert events[0]["steps"] == ["Step 1: Search files", "Step 2: Analyze"]

    def test_plan_with_mixed_types(self, handler):
        plan = [
            {"tool": "search_file"},
            "Analyze results",
            42,
        ]
        handler.print_plan(plan)
        events = _drain(handler)
        steps = events[0]["steps"]
        assert steps[0] == "search_file"
        assert steps[1] == "Analyze results"
        assert steps[2] == "42"

    def test_plan_current_step_none_by_default(self, handler):
        handler.print_plan(["a"])
        events = _drain(handler)
        assert events[0]["current_step"] is None

    def test_plan_with_multiple_tool_args(self, handler):
        plan = [
            {
                "tool": "search_file",
                "tool_args": {"query": "test", "directory": "/src"},
            }
        ]
        handler.print_plan(plan)
        events = _drain(handler)
        step = events[0]["steps"][0]
        assert "query='test'" in step
        assert "directory='/src'" in step

    def test_plan_carries_one_plain_line_per_step(self, handler):
        plan = [
            {"tool": "read_file", "tool_args": {"file_path": "notes.txt"}},
            {"tool": "list_skills"},
            {"description": "Compare the two lists"},
            "Write the summary",
        ]
        handler.print_plan(plan, current_step=1)
        event = _drain(handler)[0]
        assert event["step_narrations"] == [
            "Reading file: notes.txt",
            "Checking your installed skills",
            "Compare the two lists",
            "Write the summary",
        ]
        assert len(event["step_narrations"]) == len(event["steps"])


# ===========================================================================
# SSEOutputHandler.print_tool_usage
# ===========================================================================


class TestPrintToolUsage:
    """Tests for SSEOutputHandler.print_tool_usage."""

    def test_increments_tool_count(self, handler):
        handler.print_tool_usage("search_file")
        assert handler._tool_count == 1
        handler.print_tool_usage("read_file")
        assert handler._tool_count == 2

    def test_sets_last_tool_name(self, handler):
        handler.print_tool_usage("search_file")
        assert handler._last_tool_name == "search_file"
        handler.print_tool_usage("read_file")
        assert handler._last_tool_name == "read_file"

    def test_emits_tool_start_event(self, handler):
        handler.print_tool_usage("search_file")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {
            "type": "tool_start",
            "tool": "search_file",
            "detail": _tool_description("search_file"),
            "narration": "Searching file",
        }

    def test_emits_tool_start_unknown_tool_empty_detail(self, handler):
        handler.print_tool_usage("unknown_tool_xyz")
        events = _drain(handler)
        assert events[0]["detail"] == ""


# ===========================================================================
# SSEOutputHandler.print_tool_complete
# ===========================================================================


class TestPrintToolComplete:
    """Tests for SSEOutputHandler.print_tool_complete."""

    def test_emits_tool_end_event(self, handler):
        handler.print_tool_complete()
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {"type": "tool_end", "success": True}


# ===========================================================================
# SSEOutputHandler.pretty_print_json - Arguments
# ===========================================================================


class TestPrettyPrintJsonArguments:
    """Tests for SSEOutputHandler.pretty_print_json with title='Arguments'."""

    def test_emits_tool_args_event(self, handler):
        handler._last_tool_name = "search_file"
        args = {"query": "main", "directory": "/src"}
        handler.pretty_print_json(args, title="Arguments")
        events = _drain(handler)
        assert len(events) == 1
        event = events[0]
        assert event["type"] == "tool_args"
        assert event["tool"] == "search_file"
        assert event["args"] == args
        assert "query" in event["detail"]

    def test_tool_args_event_says_what_the_call_does(self, handler):
        handler._last_tool_name = "read_file"
        handler.pretty_print_json({"file_path": "C:/notes.txt"}, title="Arguments")
        assert _drain(handler)[0]["narration"] == "Reading file: C:/notes.txt"

    def test_returns_early_for_arguments_title(self, handler):
        """Arguments title should emit tool_args, not tool_result."""
        handler._last_tool_name = "test_tool"
        handler.pretty_print_json({"key": "val"}, title="Arguments")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["type"] == "tool_args"

    def test_non_dict_arguments_are_still_arguments_not_a_result(self, handler, caplog):
        """Malformed arguments must not pose as the tool's result before it runs."""
        handler._last_tool_name = "test_tool"
        with caplog.at_level("WARNING", logger="gaia.ui.sse_handler"):
            handler.pretty_print_json("just a string", title="Arguments")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["type"] == "tool_args"
        assert events[0]["args"] == {}
        assert "test_tool" in caplog.text and "just a string" in caplog.text


# ===========================================================================
# SSEOutputHandler.pretty_print_json - Tool Results
# ===========================================================================


class TestPrettyPrintJsonToolResults:
    """Tests for SSEOutputHandler.pretty_print_json with various result types."""

    def test_basic_tool_result(self, handler):
        data = {"status": "success", "message": "Done"}
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        assert len(events) == 1
        event = events[0]
        assert event["type"] == "tool_result"
        assert event["title"] == "Result"
        assert event["success"] is True

    def test_a_tool_result_names_the_tool_it_answers(self, handler):
        """A client following one tool's results needs the name on the result too."""
        handler.print_tool_usage("slide-decks/build_deck_from_markdown")
        _drain(handler)
        handler.pretty_print_json(
            {"status": "ok", "path": "C:/decks/ferry.pptx"}, title="Result"
        )
        event = _drain(handler)[0]
        assert event["type"] == "tool_result"
        assert event["tool"] == "slide-decks/build_deck_from_markdown"
        assert event["path"] == "C:/decks/ferry.pptx"

    def test_error_status_marks_success_false(self, handler):
        data = {"status": "error", "message": "File not found"}
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        assert events[0]["success"] is False

    def test_a_non_zero_exit_marks_success_false(self, handler):
        data = {"status": "success", "command": "make", "stdout": "", "return_code": 2}
        handler.pretty_print_json(data, title="Result")
        assert _drain(handler)[0]["success"] is False

    def test_a_failed_command_reported_as_an_error_marks_success_false(self, handler):
        data = {
            "status": "error",
            "error": "'make' exited with code 2: boom",
            "command": "make",
            "stdout": "",
            "stderr": "boom\n",
            "return_code": 2,
        }
        handler.pretty_print_json(data, title="Result")
        event = _drain(handler)[0]
        assert event["success"] is False
        assert event["command_output"]["return_code"] == 2

    def test_an_expected_exit_stays_a_success(self, handler):
        reason = "grep exits 1 when nothing matches"
        data = {
            "status": "success",
            "command": "grep x f",
            "stdout": "",
            "return_code": 1,
            "expected_exit": reason,
        }
        handler.pretty_print_json(data, title="Result")
        event = _drain(handler)[0]
        assert event["success"] is True
        assert event["command_output"]["expected_exit"] == reason
        assert event["summary"] == f"{reason} (exit 1)"

    @pytest.mark.parametrize(
        "data, success",
        [
            ('{"ok": false, "error": "Could not archive 3 of 3 messages"}', False),
            ({"ok": False, "error": "boom"}, False),
            ('{"ok": true, "data": {"failed_count": 1, "partial": true}}', True),
            ('{"status": "error", "error": "boom"}', False),
        ],
    )
    def test_an_ok_false_envelope_marks_success_false(self, handler, data, success):
        handler.pretty_print_json(data, title="Result")
        assert _drain(handler)[0]["success"] is success

    def test_non_dict_data_success_is_true(self, handler):
        handler.pretty_print_json("some string", title="Result")
        events = _drain(handler)
        assert events[0]["success"] is True
        assert "summary_truncated" not in events[0]

    def test_long_string_result_marks_summary_truncated(self, handler):
        data = '{"succeeded": ["message-1"], "failed": [{"error": "already archived"}]}'
        handler.pretty_print_json(data + "x" * 300, title="Result")
        event = _drain(handler)[0]
        assert event["summary_truncated"] is True
        assert len(event["summary"]) == 300

    def test_long_non_dict_result_marks_summary_truncated(self, handler):
        handler.pretty_print_json(["result"] * 100, title="Result")
        event = _drain(handler)[0]
        assert event["summary_truncated"] is True
        assert len(event["summary"]) == 300

    def test_command_output_included(self, handler):
        data = {
            "command": "ls -la",
            "stdout": "file1.txt\nfile2.txt",
            "stderr": "",
            "return_code": 0,
            "cwd": "/home/user",
            "duration_seconds": 0.5,
            "output_truncated": False,
        }
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        event = events[0]
        assert "command_output" in event
        co = event["command_output"]
        assert co["command"] == "ls -la"
        assert co["stdout"] == "file1.txt\nfile2.txt"
        assert co["return_code"] == 0
        assert co["cwd"] == "/home/user"
        assert co["duration_seconds"] == 0.5
        assert co["truncated"] is False

    def test_command_output_with_stderr_only(self, handler):
        data = {
            "command": "bad_cmd",
            "stderr": "command not found",
            "return_code": 127,
        }
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        assert "command_output" in events[0]
        co = events[0]["command_output"]
        assert co["stderr"] == "command not found"
        assert co["return_code"] == 127

    def test_file_list_result_data(self, handler):
        files = ["file1.txt", "file2.txt", "file3.txt"]
        data = {"files": files, "count": 3}
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        event = events[0]
        assert "result_data" in event
        rd = event["result_data"]
        assert rd["type"] == "file_list"
        assert rd["files"] == [{"name": f} for f in files]
        assert rd["total"] == 3

    def test_file_list_limited_to_20(self, handler):
        files = [f"file{i}.txt" for i in range(30)]
        data = {"files": files, "count": 30}
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        rd = events[0]["result_data"]
        assert len(rd["files"]) == 20
        # total is the number of files actually included in the event payload
        assert rd["total"] == 20

    def test_file_list_via_file_list_key(self, handler):
        files = ["a.txt", "b.txt"]
        data = {"file_list": files, "count": 2}
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        rd = events[0]["result_data"]
        assert rd["files"] == [{"name": f} for f in files]

    def test_folder_only_listing_reaches_the_card(self, handler):
        data = {"status": "success", "files": [], "directories": ["a", "b"]}
        handler.pretty_print_json(data, title="Result")
        rd = _drain(handler)[0]["result_data"]
        assert rd["files"] == [
            {"name": "a", "kind": "folder"},
            {"name": "b", "kind": "folder"},
        ]
        assert rd["total"] == 2

    def test_mixed_listing_card_puts_folders_first_within_the_cap(self, handler):
        data = {
            "files": [f"f{i}.txt" for i in range(30)],
            "directories": [f"d{i}" for i in range(15)],
        }
        handler.pretty_print_json(data, title="Result")
        rd = _drain(handler)[0]["result_data"]
        assert len(rd["files"]) == rd["total"] == 20
        assert [e.get("kind") for e in rd["files"][:15]] == ["folder"] * 15
        assert rd["files"][15] == {"name": "f0.txt"}

    def test_listing_with_non_list_directories_keeps_files_only(self, handler):
        handler.pretty_print_json({"files": ["a.txt"], "directories": None})
        rd = _drain(handler)[0]["result_data"]
        assert rd["files"] == [{"name": "a.txt"}]

    def test_chunks_result_data(self, handler):
        chunks = ["chunk1 text", "chunk2 text", "chunk3 text"]
        data = {"chunks": chunks, "source_files": ["doc.pdf"]}
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        event = events[0]
        assert "result_data" in event
        rd = event["result_data"]
        assert rd["type"] == "search_results"
        assert rd["count"] == 3
        assert rd["source_files"] == ["doc.pdf"]
        assert len(rd["chunks"]) == 3
        # Each string chunk is wrapped in a structured object with preview/content
        assert "preview" in rd["chunks"][0]

    def test_attachment_chunk_shows_the_name_the_user_knows(self, handler):
        path = str(Path("home") / "chat" / "uploads" / "0123456789ab_plan.pdf")
        data = {"chunks": [{"source_file": path, "content": "text"}]}
        handler.pretty_print_json(data, title="Result")
        chunk = _drain(handler)[0]["result_data"]["chunks"][0]
        assert chunk["source"] == "plan.pdf"
        assert chunk["sourcePath"] == path

    def test_chunks_previews_truncated_to_150_chars(self, handler):
        long_chunk = "x" * 300
        data = {"chunks": [long_chunk]}
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        rd = events[0]["result_data"]
        # String chunks get a preview truncated to 150 chars
        assert len(rd["chunks"][0]["preview"]) == 150

    def test_chunks_limited_to_8(self, handler):
        chunks = [f"chunk{i}" for i in range(15)]
        data = {"chunks": chunks}
        handler.pretty_print_json(data, title="Result")
        events = _drain(handler)
        rd = events[0]["result_data"]
        # Count reflects total chunks, but structured list limited to 8
        assert rd["count"] == 15
        assert len(rd["chunks"]) == 8

    def test_no_title(self, handler):
        handler.pretty_print_json({"key": "val"})
        events = _drain(handler)
        assert events[0]["title"] is None


# ===========================================================================
# SSEOutputHandler.print_error
# ===========================================================================


class TestPrintError:
    """Tests for SSEOutputHandler.print_error."""

    def test_emits_agent_error_with_message(self, handler):
        handler.print_error("Something went wrong")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {
            "type": "agent_error",
            "content": "Something went wrong",
        }

    def test_emits_unknown_error_when_message_is_none(self, handler):
        handler.print_error(None)
        events = _drain(handler)
        assert events[0]["content"] == "Unknown error"

    def test_emits_unknown_error_when_message_is_empty(self, handler):
        handler.print_error("")
        events = _drain(handler)
        assert events[0]["content"] == "Unknown error"

    def test_non_string_error_is_converted(self, handler):
        handler.print_error(ValueError("bad value"))
        events = _drain(handler)
        assert "bad value" in events[0]["content"]

    def test_recoverable_flag_defaults_to_omitted(self, handler):
        # No "recoverable" key at all when the caller doesn't pass it — keeps
        # the wire shape unchanged for every existing (fatal) caller (#2515).
        handler.print_error("Something went wrong")
        events = _drain(handler)
        assert "recoverable" not in events[0]

    def test_recoverable_true_is_carried_onto_the_event(self, handler):
        # A per-tool error the agent loop is retrying (agent.py's
        # STATE_ERROR_RECOVERY path) must be distinguishable from a fatal
        # top-level failure downstream (#2515).
        handler.print_error("retryable failure", recoverable=True)
        events = _drain(handler)
        assert events[0] == {
            "type": "agent_error",
            "content": "retryable failure",
            "recoverable": True,
        }


# ===========================================================================
# SSEOutputHandler.print_warning
# ===========================================================================


class TestPrintWarning:
    """Tests for SSEOutputHandler.print_warning."""

    def test_emits_warning_status(self, handler):
        handler.print_warning("Low disk space")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {
            "type": "status",
            "status": "warning",
            "message": "Low disk space",
        }

    def test_emits_key_and_params_when_given(self, handler):
        handler.print_warning(
            "Memory is unavailable",
            key="chat.memoryUnreachable",
            params={"detailSuffix": " (timed out)"},
        )
        events = _drain(handler)
        assert events[0]["key"] == "chat.memoryUnreachable"
        assert events[0]["params"] == {"detailSuffix": " (timed out)"}
        assert events[0]["message"] == "Memory is unavailable"


# ===========================================================================
# SSEOutputHandler.print_info
# ===========================================================================


class TestPrintInfo:
    """Tests for SSEOutputHandler.print_info."""

    def test_emits_info_status(self, handler):
        handler.print_info("Model loaded")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {
            "type": "status",
            "status": "info",
            "message": "Model loaded",
        }


# ===========================================================================
# SSEOutputHandler.start_progress
# ===========================================================================


class TestStartProgress:
    """Tests for SSEOutputHandler.start_progress."""

    def test_emits_status_for_normal_message(self, handler):
        handler.start_progress("Analyzing code...")
        events = _drain(handler)
        assert len(events) == 1
        # A real progress line is untagged, so it reaches the user (#2804).
        assert events[0] == {
            "type": "status",
            "status": "working",
            "message": "Analyzing code...",
        }

    @pytest.mark.parametrize(
        "label", ["Thinking", "thinking...", "Working", "PROCESSING"]
    )
    def test_harness_progress_labels_are_tagged_for_the_debug_channel(
        self, handler, label
    ):
        """A bare 'Thinking' says the loop is alive, not what it is doing (#2804)."""
        handler.start_progress(label)
        assert _drain(handler)[0]["channel"] == "debug"

    def test_filters_executing_prefix(self, handler):
        handler.start_progress("Executing search_file")
        events = _drain(handler)
        assert len(events) == 0

    def test_filters_executing_prefix_case_insensitive(self, handler):
        handler.start_progress("executing TOOL_NAME")
        events = _drain(handler)
        assert len(events) == 0

    def test_none_message_emits_working_fallback(self, handler):
        # None is falsy, so the startswith check is skipped; "message or 'Working'" applies
        handler.start_progress(None)
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["message"] == "Working"

    def test_empty_string_emits_working_fallback(self, handler):
        # "" is falsy, so startswith check skipped; "message or 'Working'" applies
        handler.start_progress("")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["message"] == "Working"


# ===========================================================================
# SSEOutputHandler.stop_progress
# ===========================================================================


class TestStopProgress:
    """Tests for SSEOutputHandler.stop_progress."""

    def test_is_noop(self, handler):
        handler.stop_progress()
        events = _drain(handler)
        assert len(events) == 0


# ===========================================================================
# SSEOutputHandler.print_final_answer
# ===========================================================================


class TestPrintFinalAnswer:
    """Tests for SSEOutputHandler.print_final_answer."""

    def test_emits_answer_event(self, handler):
        handler._start_time = time.time() - 2.0
        handler._step_count = 3
        handler._tool_count = 5
        handler.print_final_answer("Here is the answer")
        events = _drain(handler)
        assert len(events) == 1
        event = events[0]
        assert event["type"] == "answer"
        assert event["content"] == "Here is the answer"
        assert event["steps"] == 3
        assert event["tools_used"] == 5
        assert event["elapsed"] >= 1.9

    def test_applies_fix_double_escaped(self, handler):
        # Create text with many literal \\n sequences (more than 2, and more
        # than 2x the real newlines which is 0)
        text = "line1\\nline2\\nline3\\nline4"
        handler.print_final_answer(text)
        events = _drain(handler)
        assert events[0]["content"] == "line1\nline2\nline3\nline4"

    def test_none_answer_passes_through(self, handler):
        handler.print_final_answer(None)
        events = _drain(handler)
        assert events[0]["content"] is None

    def test_empty_answer_not_fixed(self, handler):
        handler.print_final_answer("")
        events = _drain(handler)
        # Empty string is falsy, so _fix_double_escaped is not called
        assert events[0]["content"] == ""

    def test_elapsed_is_zero_without_start(self, handler):
        handler.print_final_answer("answer")
        events = _drain(handler)
        assert events[0]["elapsed"] == 0.0

    # ── total_tokens (#2899, #2911 review) ──────────────────────────────
    #
    # `_sum_conversation_tokens` (agent.py) always returns an int, 0 when no
    # per-step stats were collected — it can't tell "really generated zero
    # tokens" from "no real accounting happened". A real positive count rides
    # the wire as "tokens"; anything <= 0 is left off entirely rather than
    # shown as a fake 0.

    def test_positive_tokens_is_emitted(self, handler):
        handler.print_final_answer("answer", total_tokens=42)
        events = _drain(handler)
        assert events[0]["tokens"] == 42

    def test_tokens_omitted_when_zero(self, handler):
        handler.print_final_answer("answer", total_tokens=0)
        events = _drain(handler)
        assert "tokens" not in events[0]

    def test_tokens_omitted_when_none(self, handler):
        handler.print_final_answer("answer", total_tokens=None)
        events = _drain(handler)
        assert "tokens" not in events[0]

    def test_tokens_omitted_when_negative(self, handler):
        handler.print_final_answer("answer", total_tokens=-1)
        events = _drain(handler)
        assert "tokens" not in events[0]

    def test_tokens_omitted_by_default(self, handler):
        handler.print_final_answer("answer")
        events = _drain(handler)
        assert "tokens" not in events[0]

    # ── ttft_seconds (#2899 follow-up) ──────────────────────────────────
    #
    # Same omit-don't-fake contract established above for total_tokens: a
    # real positive value rides the wire as "ttft"; anything else (None, 0,
    # a negative) is left off entirely rather than shown as a fake 0.0s.

    def test_positive_ttft_is_emitted(self, handler):
        handler.print_final_answer("answer", ttft_seconds=9.4321)
        events = _drain(handler)
        assert events[0]["ttft"] == 9.432  # rounded to 3 decimals

    def test_ttft_omitted_when_none(self, handler):
        handler.print_final_answer("answer", ttft_seconds=None)
        events = _drain(handler)
        assert "ttft" not in events[0]

    def test_ttft_omitted_when_zero(self, handler):
        handler.print_final_answer("answer", ttft_seconds=0.0)
        events = _drain(handler)
        assert "ttft" not in events[0]

    def test_ttft_omitted_when_negative(self, handler):
        handler.print_final_answer("answer", ttft_seconds=-1.0)
        events = _drain(handler)
        assert "ttft" not in events[0]

    def test_ttft_omitted_by_default(self, handler):
        handler.print_final_answer("answer")
        events = _drain(handler)
        assert "ttft" not in events[0]

    # ── tok_per_s ───────────────────────────────────────────────────────
    #
    # Same omit-don't-fake contract: the rate the inference backend measured
    # rides the wire as "tok_per_s", and a backend that measured none leaves
    # the key off. The client must not fill the gap by dividing tokens by the
    # turn's wall clock, which counts tool execution as model time.

    def test_positive_rate_is_emitted(self, handler):
        handler.print_final_answer("answer", tok_per_s=44.219)
        events = _drain(handler)
        assert events[0]["tok_per_s"] == 44.2  # rounded to 1 decimal

    @pytest.mark.parametrize("rate", [None, 0.0, -1.0, float("inf")])
    def test_rate_omitted_when_unmeasured(self, handler, rate):
        handler.print_final_answer("answer", tok_per_s=rate)
        events = _drain(handler)
        assert "tok_per_s" not in events[0]

    def test_rate_omitted_by_default(self, handler):
        handler.print_final_answer("answer")
        events = _drain(handler)
        assert "tok_per_s" not in events[0]


# ===========================================================================
# SSEOutputHandler.print_repeated_tool_warning
# ===========================================================================


class TestPrintRepeatedToolWarning:
    """Tests for SSEOutputHandler.print_repeated_tool_warning."""

    def test_emits_correct_warning(self, handler):
        handler.print_repeated_tool_warning()
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {
            "type": "status",
            "status": "warning",
            "message": "Detected repetitive tool call pattern. Execution paused.",
        }


# ===========================================================================
# SSEOutputHandler.print_completion
# ===========================================================================


class TestPrintCompletion:
    """Tests for SSEOutputHandler.print_completion."""

    def test_emits_complete_status(self, handler):
        handler._start_time = time.time() - 1.0
        handler.print_completion(steps_taken=5, steps_limit=10)
        events = _drain(handler)
        assert len(events) == 1
        event = events[0]
        assert event["type"] == "status"
        assert event["status"] == "complete"
        assert event["message"] == "Completed in 5 steps"
        assert event["steps"] == 5
        assert event["elapsed"] >= 0.9


# ===========================================================================
# SSEOutputHandler.print_streaming_text
# ===========================================================================


class TestPrintStreamingText:
    """Tests for SSEOutputHandler.print_streaming_text."""

    def test_normal_text_emits_chunk(self, handler):
        handler.print_streaming_text("Hello, world!")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {"type": "chunk", "content": "Hello, world!"}

    def test_empty_text_no_event(self, handler):
        handler.print_streaming_text("")
        events = _drain(handler)
        assert len(events) == 0

    def test_none_text_no_event(self, handler):
        handler.print_streaming_text(None)
        events = _drain(handler)
        assert len(events) == 0

    def test_pure_tool_call_json_filtered(self, handler):
        """Complete tool-call JSON should be silently filtered."""
        tool_json = '{"tool": "search_file", "tool_args": {"query": "test"}}'
        handler.print_streaming_text(tool_json)
        events = _drain(handler)
        assert len(events) == 0
        assert handler._stream_buffer == ""

    def test_incomplete_tool_json_buffered(self, handler):
        """Incomplete tool JSON should stay in the buffer."""
        partial = '{"tool": "search_file", "tool_args": {"query":'
        handler.print_streaming_text(partial)
        events = _drain(handler)
        assert len(events) == 0
        assert handler._stream_buffer == partial

    def test_incomplete_then_complete_tool_json_filtered(self, handler):
        """When tool JSON arrives in two chunks, both should be filtered."""
        handler.print_streaming_text('{"tool": "search_file", "tool_args": {')
        handler.print_streaming_text('"query": "test"}}')
        events = _drain(handler)
        assert len(events) == 0
        assert handler._stream_buffer == ""

    def test_embedded_text_then_tool_json_split(self, handler):
        """A narration line before a tool call on its own line shows; the call does not.

        The narration usually streams token by token ahead of the call, so
        dropping only the part that shares a buffer with it would cut a
        sentence in half.
        """
        mixed = 'I will search now.\n{"tool": "search_file", "tool_args": {"query": "test"}}'
        handler.print_streaming_text(mixed)
        events = _drain(handler)
        assert events == [{"type": "chunk", "content": "I will search now.\n"}]
        assert handler._stream_buffer == ""

    def test_oversized_open_envelope_is_held_not_leaked(self, handler):
        """A long tool call is still a tool call: hold it, never flush it raw."""
        large_text = '{"tool": "x"' + " " * 2100
        handler.print_streaming_text(large_text)
        assert _content(_drain(handler)) == []
        handler.print_streaming_text("", end_of_stream=True)
        assert _content(_drain(handler)) == []
        assert handler._stream_buffer == ""

    def test_json_like_but_not_tool_call_emitted(self, handler):
        """JSON that has "tool" keyword but is not valid tool-call format."""
        not_tool = '{"tool": "search", "other_key": "not tool_args"}'
        handler.print_streaming_text(not_tool)
        events = _drain(handler)
        # Starts with { and has "tool", ends with }, but doesn't match regex
        assert len(events) == 1
        assert events[0]["type"] == "chunk"

    def test_end_of_stream_flushes_buffer_normal_text(self, handler):
        """end_of_stream=True with normal text in buffer should flush."""
        handler._stream_buffer = "leftover text"
        handler.print_streaming_text("", end_of_stream=True)
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] == {"type": "chunk", "content": "leftover text"}
        assert handler._stream_buffer == ""

    def test_end_of_stream_filters_tool_json_in_buffer(self, handler):
        """end_of_stream=True should still filter tool-call JSON from buffer."""
        handler._stream_buffer = (
            '{"tool": "search_file", "tool_args": {"query": "test"}}'
        )
        handler.print_streaming_text("", end_of_stream=True)
        events = _drain(handler)
        assert len(events) == 0
        assert handler._stream_buffer == ""

    def test_end_of_stream_no_buffer_no_event(self, handler):
        """end_of_stream=True with empty buffer should not emit."""
        handler.print_streaming_text("", end_of_stream=True)
        events = _drain(handler)
        assert len(events) == 0

    def test_text_plus_incomplete_json_across_chunks(self, handler):
        """Normal text followed by partial JSON in a later chunk."""
        handler.print_streaming_text("Hello there.")
        events1 = _drain(handler)
        assert len(events1) == 1
        assert events1[0]["content"] == "Hello there."

        # Now partial tool JSON
        handler.print_streaming_text('{"tool": "read_file", "tool_args": {')
        events2 = _drain(handler)
        # Should be buffering
        assert len(events2) == 0

        # Complete it
        handler.print_streaming_text('"path": "/a.txt"}}')
        events3 = _drain(handler)
        # Should be filtered
        assert len(events3) == 0
        assert handler._stream_buffer == ""

    def test_lone_brace_buffered_until_pattern_detected(self, handler):
        """A lone '{' should be buffered (Case 0) until a marker appears."""
        handler.print_streaming_text("{")
        events = _drain(handler)
        # Should NOT be emitted yet — waiting for more tokens
        assert len(events) == 0
        assert handler._stream_buffer == "{"

    def test_answer_json_token_by_token_filtered(self, handler):
        """Token-by-token {"answer": "..."} streams only the decoded value."""
        handler.print_streaming_text("{")
        handler.print_streaming_text('"answer": "Hello world"}')
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["type"] == "chunk"
        assert events[0]["content"] == "Hello world"
        assert handler._stream_buffer == ""

    def test_brace_followed_by_non_json_emits(self, handler):
        """A '{' followed by normal text (no markers) should be flushed."""
        handler.print_streaming_text("{")
        events1 = _drain(handler)
        assert len(events1) == 0  # Still buffered

        # More text that makes buffer > 30 chars and isn't JSON-like
        handler.print_streaming_text(" this is not JSON, it's just curly-braced text")
        events2 = _drain(handler)
        # Now it should emit since it's clearly not LLM JSON
        assert len(events2) == 1
        assert "{" in events2[0]["content"]


def _stream(handler, chunks, end=True):
    for chunk in chunks:
        handler.print_streaming_text(chunk)
    if end:
        handler.print_streaming_text("", end_of_stream=True)
    return _drain(handler)


def _shown(events):
    return "".join(e["content"] for e in events if e and e["type"] == "chunk")


def _streamed_text(events):
    return "".join(
        e["content"] for e in events if e and e["type"] in ("chunk", "answer")
    )


def _content(events):
    """What reaches the transcript; progress status events say only size and kind."""
    return [e for e in events if e is None or e["type"] != "status"]


def _pieces(text, size):
    return [text[i : i + size] for i in range(0, len(text), size)]


# A write_file call whose content is longer than every old hold limit — the
# shape that reached the transcript as a raw ``{"thought": …}`` line.
_BIG_CONTENT = "# Answer\\n\\n" + ('Cited fact, see \\"Source\\" {x}.\\n' * 120)
_WRITE_ENVELOPE = (
    '{"thought": "The write_file failed because the file already exists and I '
    "haven't read it this turn. I need to read it first, then write.\", "
    '"goal": "Read the existing answer.md, then overwrite it", '
    '"plan": [{"tool": "read_file", "tool_args": {"file_path": "C:\\\\a\\\\answer.md"}}, '
    '{"tool": "write_file", "tool_args": {"file_path": "C:\\\\a\\\\answer.md", '
    f'"content": "{_BIG_CONTENT}"}}}}], '
    '"tool": "read_file", "tool_args": {"file_path": "C:\\\\a\\\\answer.md"}}'
)


class TestResponseEnvelopeNeverStreamsRaw:
    """The agent's {"thought"/"tool"/"answer"} protocol never reaches chat text."""

    def test_fixture_is_valid_json_longer_than_old_limits(self):
        import json

        assert json.loads(_WRITE_ENVELOPE)["tool"] == "read_file"
        assert len(_WRITE_ENVELOPE) > 4096

    @pytest.mark.parametrize("size", [1, 7, 64, 2500, 100_000])
    def test_long_tool_envelope_split_any_way_is_dropped(self, handler, size):
        events = _stream(handler, _pieces(_WRITE_ENVELOPE, size))
        assert _content(events) == []
        assert handler._stream_buffer == ""

    def test_nothing_leaks_mid_stream_either(self, handler):
        """Each partial state is checked, not just the end of the stream."""
        for piece in _pieces(_WRITE_ENVELOPE, 3):
            handler.print_streaming_text(piece)
            assert _content(_drain(handler)) == [], handler._stream_buffer[:80]

    def test_huge_envelope_token_by_token_is_not_quadratic(self, handler, monkeypatch):
        """A 400 KB file write streamed 4 chars at a time scans each char once."""
        content = 'x \\"{y}\\" ' * 40_000
        envelope = (
            '{"thought": "t", "tool": "write_file", '
            f'"tool_args": {{"file_path": "a.md", "content": "{content}"}}}}'
        )
        # Counted, not timed: a rescan per token is ~2e10 chars, a resumed scan
        # ~4e5, and wall time on a loaded runner can't tell them apart reliably.
        scanned = []
        real_scan = sse_module._json_object_end

        def counting_scan(text, start, resume=None):
            scanned.append(len(text) - (resume[0] if resume else start))
            return real_scan(text, start, resume)

        monkeypatch.setattr(sse_module, "_json_object_end", counting_scan)
        assert _content(_stream(handler, _pieces(envelope, 4))) == []
        assert len(scanned) > len(envelope) // 8, "the envelope was never scanned"
        assert sum(scanned) <= 2 * len(envelope), sum(scanned)

    def test_think_tag_inside_an_envelope_string_is_content(self, handler):
        envelope = (
            '{"thought": "t", "tool": "write_file", "tool_args": '
            '{"content": "models emit <think>x</think> tags"}}'
        )
        assert _stream(handler, _pieces(envelope, 5)) == []

    def test_a_stream_cut_mid_envelope_does_not_blind_the_next_one(self, handler):
        """Stop can end a stream with no end-of-stream call."""
        handler.print_streaming_text('{"thought": "t", "tool": "x", "tool_args": {')
        handler._stream_buffer = ""
        handler.print_streaming_text("<think>pondering</think>Hello.")
        events = _drain(handler)
        assert {"type": "thinking", "content": "pondering"} in events
        assert _shown(events) == "Hello."

    def test_envelope_after_a_rewritten_buffer_is_rescanned(self, handler):
        handler.print_streaming_text('{"thought": "a {", "tool": "x", "tool_args": {')
        handler._stream_buffer = '{"thought": "b", "tool": "x", "tool_args": {'
        handler.print_streaming_text("}}")
        assert _drain(handler) == []
        assert handler._stream_buffer == ""

    def test_plan_envelope_does_not_leak_its_tail(self, handler):
        """The compound regex once ate the head and let ``], "tool"…`` through."""
        envelope = (
            '{"thought": "search first", "goal": "find the author", "plan": ['
            '{"tool": "search_web", "tool_args": {"query": "RFC 2068"}}, '
            '{"tool": "search_web", "tool_args": {"query": "Fielding PhD"}}'
            '], "tool": "search_web", "tool_args": {"query": "RFC 2068", '
            '"num_results": 5}}'
        )
        chunks = [envelope[: envelope.index("]")], envelope[envelope.index("]") :]]
        assert _stream(handler, chunks) == []

    def test_nested_and_escaped_quotes_and_braces(self, handler):
        envelope = (
            '{"thought": "she said \\"use {braces}\\" and \\\\\\"more\\\\\\"}", '
            '"tool": "write_file", "tool_args": {"content": "}}} \\"{\\" {{"}}'
        )
        assert _stream(handler, _pieces(envelope, 5)) == []

    def test_thought_split_across_chunks_mid_key(self, handler):
        chunks = ["{", '"tho', 'ught"', ' : "I should ', 'look", "tool": "x", ']
        chunks += ['"tool_args": {}}']
        assert _stream(handler, chunks) == []

    def test_thought_only_envelope_is_dropped(self, handler):
        """No tool and no answer: nothing to show, and no raw JSON either."""
        assert _stream(handler, ['{"thought": "hmm", ', '"goal": "think"}']) == []

    def test_thought_plus_answer_streams_only_the_answer(self, handler):
        envelope = (
            '{"thought": "done", "goal": "reply", '
            '"answer": "Roy Fielding, \\"UC Irvine\\", 2000."}'
        )
        events = _stream(handler, _pieces(envelope, 4))
        assert {e["type"] for e in events} == {"chunk"}
        assert _shown(events) == 'Roy Fielding, "UC Irvine", 2000.'

    @pytest.mark.parametrize("size", [1, 4, 64])
    def test_answer_after_a_tool_key_is_not_streamed(self, handler, size):
        envelope = (
            '{"thought": "t", "tool": "x", "tool_args": {"answer": "no"}, '
            '"answer": "not yet"}'
        )
        assert _shown(_stream(handler, _pieces(envelope, size))) == ""

    @pytest.mark.parametrize("size", [1, 4, 64])
    def test_nested_answer_key_is_not_the_answer(self, handler, size):
        envelope = (
            '{"thought": "t", "goal": {"answer": "inner"}, '
            '"tool": "x", "tool_args": {}}'
        )
        assert _content(_stream(handler, _pieces(envelope, size))) == []

    def test_answer_that_contains_json_still_shows(self, handler):
        envelope = '{"thought": "t", "answer": "Use {\\"thought\\": \\"x\\"} here."}'
        events = _stream(handler, [envelope])
        assert events == [
            {
                "type": "answer",
                "content": 'Use {"thought": "x"} here.',
                "streamed": True,
            }
        ]

    def test_fenced_envelope_is_dropped_with_its_fence(self, handler):
        text = '```json\n{"thought": "t", "tool": "x", "tool_args": {}}\n```\n'
        for size in (1, 3, len(text)):
            fresh = SSEOutputHandler()
            assert _stream(fresh, _pieces(text, size)) == [], size

    def test_text_after_an_envelope_still_shows(self, handler):
        events = _stream(
            handler, ['{"thought": "t", "tool": "x", "tool_args": {}}', "\nAll done."]
        )
        assert _shown(events) == "All done."

    @pytest.mark.parametrize(
        "prefix", ['{"answer":"', '{"thought":"private","answer":"']
    )
    @pytest.mark.parametrize("size", [1, 5, 1000])
    def test_prose_after_an_answer_survives_every_chunking(self, handler, prefix, size):
        text = prefix + 'Done."}\nTrailing prose after.'
        events = _stream(handler, _pieces(text, size))
        assert _streamed_text(events) == "Done.\nTrailing prose after."

    @pytest.mark.parametrize("size", [1, 7, 1000])
    def test_only_prose_after_the_outer_answer_fence_is_shown(self, handler, size):
        text = (
            '```json\n{"thought":"private","answer":"Done.",'
            '"meta":{"brace":"} \\"quoted\\"","more":{"x":"hidden"}}}\n```\n'
            '{"thought":"secret","tool":"lookup","tool_args":{}}\nVisible.'
        )
        events = _stream(handler, _pieces(text, size))
        assert _streamed_text(events) == "Done.\nVisible."

    @pytest.mark.parametrize(
        "hidden",
        [
            '<tool_call>{"name":"search","arguments":{"query":"private"}}</tool_call>',
            "<think>private</think>",
            '{"thought":"private","tool":"search","tool_args":{}}',
        ],
    )
    def test_markup_after_answer_is_filtered_once_at_every_split(self, hidden):
        text = '{"answer":"Done."}\n' + hidden + "\nVisible."
        for cut in range(1, len(text)):
            events = _stream(SSEOutputHandler(), [text[:cut], text[cut:]])
            assert _streamed_text(events) == "Done.\nVisible.", cut

    def test_new_line_after_a_streamed_answer_is_live(self, handler):
        chunks = ['{"answer":"Do', 'ne."}', "\nStill going"]
        assert _shown(_stream(handler, chunks, end=False)) == "Done.\nStill going"

    @pytest.mark.parametrize(
        "envelope", ['{"answer":"Done."}', '{"thought":"private","answer":"Done."}']
    )
    def test_stop_keeps_same_line_prose_after_a_streamed_answer(
        self, handler, envelope
    ):
        handler.print_streaming_text(envelope + " More details.")
        handler.signal_done()
        assert _streamed_text(_drain(handler)) == "Done. More details."

    @pytest.mark.parametrize("size", [1, 5, 1000])
    def test_inline_second_answer_does_not_replace_the_first(self, handler, size):
        text = '{"answer":"Done."} then {"answer":"duplicate"}'
        assert _shown(_stream(handler, _pieces(text, size))) == "Done."

    @pytest.mark.parametrize(
        "following",
        [
            "Visible.",
            "<think>private</think>\nVisible.",
            '<tool_call>{"name":"lookup","arguments":{"q":"secret"}}</tool_call>\nVisible.',
            '{"thought":"private","tool":"lookup","tool_args":{}}\nVisible.',
        ],
    )
    @pytest.mark.parametrize(
        "envelope",
        [
            '{"answer":"Done."}',
            '{"thought":"private","answer":"Done."}',
            '```json\n{"answer":"Done."}\n```',
        ],
    )
    def test_only_the_inline_duplicate_line_is_hidden_at_every_split(
        self, envelope, following
    ):
        text = envelope + ' then {"answer":"duplicate"}\n' + following
        for cut in range(len(text) + 1):
            events = _stream(SSEOutputHandler(), [text[:cut], text[cut:]])
            assert _streamed_text(events) == "Done.\nVisible.", cut

    @pytest.mark.parametrize(
        "prefix, visible",
        [("<think>hm</think>", ""), ("Intro.\n", "Intro.\n")],
    )
    @pytest.mark.parametrize(
        "answer",
        [
            "if a < b",
            "Run `ok`",
            "Use <tool_call> in text",
            "Example <|tool_calls_begin|>example<|tool_calls_end|>",
        ],
    )
    def test_prologue_never_strands_answer_characters(self, prefix, visible, answer):
        text = prefix + '{"answer":"' + answer + '"}'
        for cut in range(len(text) + 1):
            handler = SSEOutputHandler()
            events = _stream(handler, [text[:cut], text[cut:]])
            assert _streamed_text(events) == visible + answer, cut
            handler.print_final_answer(visible + answer)
            _drain(handler)
            handler.signal_done()
            assert _drain(handler) == [None], cut

    @pytest.mark.parametrize("gap", [" ", "\n", "\n\n  "])
    def test_stop_preserves_the_answer_separator_at_every_split(self, gap):
        text = '{"answer":"Done."}' + gap + "More details."
        for cut in range(len(text) + 1):
            handler = SSEOutputHandler()
            streamed = _stream(handler, [text[:cut], text[cut:]], end=False)
            handler.signal_done()
            assert _streamed_text(streamed + _drain(handler)) == (
                "Done." + gap + "More details."
            ), cut
            assert handler.delivered_answer == "Done." + gap + "More details.", cut

    @pytest.mark.parametrize(
        "tail, expected",
        [
            ("<think>hidden</think>\n\nVisible.", "Done.\n\nVisible."),
            ('\n{"answer":"duplicate"}\nVisible.', "Done.\nVisible."),
            ("\n```", "Done."),
            ("\n<think>hidden</think>", "Done."),
        ],
    )
    def test_only_visible_text_can_follow_the_answer(self, tail, expected):
        text = '{"answer":"Done."}' + tail
        for cut in range(len(text) + 1):
            handler = SSEOutputHandler()
            events = _stream(handler, [text[:cut], text[cut:]])
            assert _streamed_text(events) == expected, cut
            assert handler.delivered_answer == expected, cut

    @pytest.mark.parametrize(
        "example",
        [
            '{"answer":"example"}',
            '{"thought":"sample","answer":"example"}',
            '{"tool_name":"sample","tool_args":{}}',
            '{"chunks":["sample"]}',
        ],
    )
    def test_json_after_a_fenced_example_is_still_filtered(self, example):
        intro = "Example:\n```json\n" + example + "\n```\n"
        text = intro + '{"thought":"private"}\n{"answer":"Hi"}\nDone.'
        expected = intro + "Hi\nDone."
        for cut in range(len(text) + 1):
            handler = SSEOutputHandler()
            events = _stream(handler, [text[:cut], text[cut:]])
            assert _streamed_text(events) == expected, cut
            handler.print_final_answer(expected)
            assert _drain(handler)[-1]["content"] == expected, cut
            assert sse_module.clean_reply_text(expected) == expected

    @pytest.mark.parametrize(
        "body",
        [
            '{"tool":"search","tool_args":{}}',
            '[{"tool":"search","tool_args":{}}]',
            '{"action":{"tool":"search","tool_args":{}}}',
            '// invoke\n{"tool":"search","tool_args":{}}',
            '# invoke\n{"tool":"search","tool_args":{}}',
            'call = {"tool":"search","tool_args":{}}',
            'const call = {"tool":"search","tool_args":{}};',
            'call =\n{"tool":"search","tool_args":{}}',
            'dispatch(\n\t{"tool":"search","tool_args":{}}\n)',
            '{"tool_args":{"query":"quoted ```sample```"},"tool":"search"}',
            '{"thought":"private","tool":"search"}',
            '{"tool_args":{"query":"a } or \\"b\\""},"tool":"search",}',
        ],
    )
    def test_one_fenced_tool_after_prose_stays_out_of_commentary(self, body):
        text = "I'll search.\n```json\n" + body + "\n```\n\n  Visible."
        expected = "I'll search.\n\n  Visible."
        for cut in range(len(text) + 1):
            handler = SSEOutputHandler()
            events = _stream(handler, [text[:cut], text[cut:]])
            assert _streamed_text(events) == expected, cut
            handler.print_tool_usage("search")
            notes = [e["content"] for e in _drain(handler) if e["type"] == "commentary"]
            assert notes == [expected], cut

    @pytest.mark.parametrize("indent", ["\t", "    ", " \t  "])
    def test_prefixed_fence_keeps_an_indented_call_private(self, indent):
        body = 'const call =\n  {"tool":"search","tool_args":{}};'
        raw = f"Looking.\n{indent}```js\n{body}\n{indent}```\n"
        for parts in [[raw[:i], raw[i:]] for i in range(len(raw) + 1)] + [list(raw)]:
            assert _shown(_stream(SSEOutputHandler(), parts)).strip() == "Looking."

    def test_narrated_call_after_hidden_thought_at_every_split(self):
        call = '```json\n{"tool":"search","tool_args":{}}\n```'
        for intro in ("<think>hidden</think>\nIntro.", 'Intro.\n{"thought":"hidden"}'):
            raw = intro + "\n" + call + "\nDone."
            cuts = [[raw[:i], raw[i:]] for i in range(len(raw) + 1)] + [list(raw)]
            for parts in cuts:
                assert (
                    _streamed_text(_stream(SSEOutputHandler(), parts))
                    == "Intro.\nDone."
                )

    def test_two_fenced_calls_with_prose_are_documentation(self):
        example = '```json\n{"tool":"sample","tool_args":{}}\n```'
        wrapped = '```json\n// invoke\n[{"tool":"sample","tool_args":{}}]\n```'
        text = f"Examples:\n{wrapped}\nAnother:\n{example}\nDone."
        for chunks in ([text], list(text)):
            assert _streamed_text(_stream(SSEOutputHandler(), chunks)) == text
        assert sse_module.clean_reply_text(text) == text

    def test_unfenced_call_wins_over_a_fenced_example(self):
        example = 'Example:\n```json\n{"tool":"sample","tool_args":{}}\n```\nNow:'
        call = '{"tool":"search","tool_args":{}}'
        for text, want in [
            (example + "\n" + call, example),
            ("Intro.\n" + call + "\n" + example, "Intro.\n" + example),
        ]:
            for chunks in ([text], list(text)):
                assert (
                    _streamed_text(_stream(SSEOutputHandler(), chunks)).strip() == want
                )

    @pytest.mark.parametrize(
        "code",
        [
            "js\n// add numbers\nconst x = 1;",
            'json\n{"port": 123}',
            "toml\n[settings]",
            'js\nconst example = {"port": 42};',
        ],
    )
    def test_ordinary_block_and_following_prose_stream_before_the_end(self, code):
        block = "Here is the code:\n```" + code + "\n```\n"
        for parts in [[block[:i], block[i:]] for i in range(len(block) + 1)] + [
            list(block)
        ]:
            handler = SSEOutputHandler()
            assert _shown(_stream(handler, parts, end=False)) == block
            handler.print_streaming_text("A long explanation follows.")
            assert _shown(_drain(handler)) == "A long explanation follows."
            handler.print_streaming_text("", end_of_stream=True)
            assert not _shown(_drain(handler))

    @pytest.mark.parametrize(
        "script",
        [
            "python\n# load data\nimport os\n",
            "sh\n#!/bin/sh\necho ready\n",
            "cpp\n#include <cstdio>\nint main() {\n  return 0;\n",
            "js\n// load data\nconst x = 42;\n",
            'python\nimport requests\nheaders = {"Accept": "text/html"}\nprint("one")\n',
            'python\nheaders = {\n  "nested": {"value": "a } or \\"b\\""}\n}\nprint(1)\n',
            'python\npost(json={"model": "tool"})\nprint("done")\n',
            'sh\ncurl -d \'{"a": 1}\' "$url"\necho ready\n',
            'go\nnames := []string{"a", "b"}\nprint(len(names))\n',
            'cpp\nconst char *names[] = {"a", "b"};\nreturn 0;\n',
        ],
    )
    def test_complete_script_lines_stream_before_the_fence_closes(self, script):
        prefix = "Script:\n```" + script
        for chunks in ([prefix], list(prefix)):
            handler = SSEOutputHandler()
            assert _shown(_stream(handler, chunks, end=False)) == prefix
            tail = "\n```\nMore."
            assert _shown(_stream(handler, [tail], end=False)) == tail
            assert not _shown(_stream(handler, []))

    @pytest.mark.parametrize("indent", ["    ", "\t", " " * 20])
    def test_prefixed_fence_resumes_after_an_indented_example(self, indent):
        block = f'1. Step:\n\n{indent}```json\n{indent}{{"port": 1}}\n{indent}```\n\nMore prose.'
        for chunks in ([block], list(block)):
            handler = SSEOutputHandler()
            assert _shown(_stream(handler, chunks, end=False)) == block
            assert not _shown(_stream(handler, []))

    @pytest.mark.parametrize("assignment", ["call = ", "call =\n"])
    def test_late_call_after_script_lines_were_shown(self, handler, assignment):
        prefix = "Script:\n```python\n# load data\nimport os\n"
        assert _shown(_stream(handler, list(prefix), end=False)) == prefix
        call = '{"tool":"search","tool_args":{"query":"private"}}\n```\n'
        assert _shown(_stream(handler, list(assignment + call))) == "```\n"

    @pytest.mark.parametrize("separator", ["; ", "\n"])
    def test_a_dictionary_does_not_release_a_later_tool_call(self, separator):
        prefix = "Script:\n```python\nimport requests\n"
        ordinary = 'headers = {"Accept": "text/html"}'
        call = (
            'call = {\n  "tool_args": {"query": "private"},\n  "tool"\n: "search"\n}\n'
        )
        body = ordinary + separator + call
        splits = [[body[:i], body[i:]] for i in range(len(body) + 1)]
        for chunks in splits + [list(body)]:
            handler = SSEOutputHandler()
            assert _shown(_stream(handler, [prefix], end=False)) == prefix
            expected = ordinary + "\n" if separator == "\n" else ""
            assert _shown(_stream(handler, chunks, end=False)) == expected
            assert _shown(_stream(handler, ["```\n"])) == "```\n"

    @pytest.mark.parametrize("indent", ["    ", "\t"])
    def test_indented_script_close_and_next_call_at_every_split(self, indent):
        example = f"Config:\n{indent}```js\n    import os\n{indent}```\nNext.\n"
        call = 'const call =\n{"tool":"search","tool_args":{}}'
        text = f"{example}{indent}```js\n{call}\n{indent}```"
        splits = [[text[:i], text[i:]] for i in range(len(text) + 1)]
        # The opening marker can arrive without its indentation while the
        # closing marker arrives with it. Then the next block must stay hidden.
        prefix = f"Config:\n{indent}"
        splits.append([prefix, *text[len(prefix) :].splitlines(keepends=True)])
        for chunks in splits:
            shown = _shown(_stream(SSEOutputHandler(), chunks))
            assert shown.rstrip() == example.rstrip(), chunks

    def test_releasing_an_example_keeps_a_later_executable_block_private(self):
        example = 'Config:\n```json\n{"port": 42}\n```\nNext.\n'
        call = '```json\n{"tool":"search","tool_args":{}}\n```'
        for chunks in ([example + call], list(example + call)):
            handler = SSEOutputHandler()
            shown = _shown(_stream(handler, chunks, end=False))
            # A standalone newline may wait for the next visible text.
            assert shown.rstrip() == example.rstrip()
            assert shown + _shown(_stream(handler, [])) == example

    def test_backticks_in_prose_do_not_hold_the_explanation(self):
        text = "The `port` and `name` fields are both required."
        assert _shown(_stream(SSEOutputHandler(), list(text), end=False)) == text

    def test_inline_fence_hides_only_the_actual_call(self):
        call = '{"tool":"search","tool_args":{"query":"private"}}'
        for text, expected in [
            ("Use ``` to fence.\n" + call, "Use ``` to fence."),
            ("Checking. ```js\nconst call = " + call + ";\n```", "Checking."),
            ("Checking. ```js\nconst call = " + call, "Checking."),
        ]:
            for chunks in ([text], list(text)):
                assert _shown(_stream(SSEOutputHandler(), chunks)).strip() == expected

    def test_restart_discards_a_held_fenced_call(self, handler):
        handler.print_streaming_text(
            'Looking.\n```json\n{"tool":"search","tool_args":{'
        )
        assert _shown(_drain(handler)).strip() == "Looking."
        handler.restart_answer("Retry")
        assert _streamed_text(_stream(handler, ["Fresh."])) == "Fresh."

    def test_many_brace_lines_do_not_rescan_the_markdown_prefix(
        self, handler, monkeypatch
    ):
        text = "Example:\n```json\n" + '{"x":1}\n' * 512 + "```\nDone."
        scanned = 0
        original = sse_module._fence_after

        def measure(part, fence, line_start):
            nonlocal scanned
            scanned += len(part)
            return original(part, fence, line_start)

        monkeypatch.setattr(sse_module, "_fence_after", measure)
        assert _streamed_text(_stream(handler, [text])) == text
        assert scanned < 12 * len(text)

    def test_leading_fenced_thought_stays_hidden_in_saved_text(self, handler):
        text = '```json\n{"thought":"private"}\n```'
        handler.print_final_answer(text)
        assert "private" not in _drain(handler)[-1]["content"]
        assert "private" not in sse_module.clean_reply_text(text)

    def test_answer_followed_by_an_unfinished_field_leaks_nothing(self, handler):
        chunks = ['{"answer":"Do', 'ne.","meta":{"brace":"}","secret":"do not show']
        assert _shown(_stream(handler, chunks)) == "Done."

    def test_restart_discards_partial_answer_without_an_end_marker(self, handler):
        handler.print_streaming_text('{"thought":"t","answer":"old\\u00')
        assert _shown(_drain(handler)) == "old"
        handler.restart_answer("Trying again")
        events = _stream(handler, ['{"answer":"fr', 'esh"}'])
        assert _shown(events) == "fresh"
        assert handler.delivered_answer == "fresh"

    @pytest.mark.parametrize(
        "interrupted",
        [
            "<think>old reasoning",
            "old<tool_ca",
            '<tool_call>{"name":"old"',
            '{"thought":"private","answer":"old"} abandoned',
        ],
    )
    def test_restart_discards_unfinished_markup(self, handler, interrupted):
        handler.print_streaming_text(interrupted)
        handler.restart_answer("Trying again")
        _drain(handler)
        events = _stream(
            handler, ["<think>  new reasoning</think>", '{"answer":"fresh"}']
        )
        assert [e["content"] for e in events if e["type"] == "thinking"] == [
            "new reasoning"
        ]
        assert _streamed_text(events) == "fresh"

    def test_unterminated_envelope_at_end_of_stream_is_dropped(self, handler):
        assert _stream(handler, ['{"thought": "cut off by max tok']) == []

    def test_signal_done_drops_a_held_envelope(self, handler):
        handler.print_streaming_text('{"thought": "t", "tool": "x", "tool_args": {')
        handler.signal_done()
        assert _drain(handler) == [None]

    @pytest.mark.parametrize(
        "text",
        [
            "{placeholder} is the template variable you need.",
            '{"thought" is just a word here, not a key}',
            "{ not json at all",
        ],
    )
    def test_non_json_line_starting_with_brace_shows(self, handler, text):
        assert _shown(_stream(handler, _pieces(text, 4))) == text

    @pytest.mark.parametrize(
        "text",
        [
            '{"name": "gaia", "port": 4200}',
            '{"goal": "ship v1", "owner": "Ada"}',
            'The config is:\n```json\n{"name": "gaia", "port": 4200}\n```',
            '```json\n{"goal": "ship v1", "owner": "Ada"}\n```',
        ],
    )
    def test_real_answer_that_is_json_shows(self, handler, text):
        assert _shown(_stream(handler, _pieces(text, 6))) == text


# ===========================================================================
# _clean_answer_json
# ===========================================================================


def _answer_as_drawn(events):
    """The answer text a consumer shows: chunks, minus what a thinking event retracts."""
    text = ""
    for e in events:
        if e and e["type"] == "chunk":
            text += e["content"]
        elif e and e["type"] == "thinking" and e.get("retracts_answer"):
            text = ""
    return text


def _thinking(events):
    return "".join(e["content"] for e in events if e and e["type"] == "thinking")


class TestLoneCloseThinkTag:
    """Reasoning before a lone ``</think>`` must not end up as the answer."""

    @pytest.mark.parametrize(
        "chunks, answer, thinking",
        [
            (["<think>Plan", " it.</think>", "Hello."], "Hello.", "Plan it."),
            (["<think>Plan it"], "", "Plan it"),
            (["Plan it.</think>Hello."], "Hello.", "Plan it."),
            (["Hello", " there."], "Hello there.", ""),
        ],
        ids=["paired", "unclosed", "lone-close", "no-tags"],
    )
    def test_every_reply_shape(self, handler, chunks, answer, thinking):
        events = _stream(handler, chunks)
        assert _answer_as_drawn(events) == answer
        assert _thinking(events).strip() == thinking

    def test_tag_split_across_chunks_retracts_what_already_streamed(self, handler):
        events = _stream(
            handler, ["Check the ", "file first.</th", "ink>It ", "says hi."]
        )

        retract = [e for e in events if e.get("retracts_answer")]
        assert retract == [
            {
                "type": "thinking",
                "content": "Check the file first.",
                "retracts_answer": True,
            }
        ]
        assert _answer_as_drawn(events) == "It says hi."

    def test_text_without_tags_streams_without_waiting(self, handler):
        handler.print_streaming_text("Hello there")
        assert _shown(_drain(handler)) == "Hello there"

    def test_nothing_shown_means_nothing_retracted(self, handler):
        events = _stream(handler, ["Plan it.</think>", "Hello."])
        assert not any(e.get("retracts_answer") for e in events)
        assert _shown(events) == "Hello."

    def test_a_close_tag_after_a_paired_block_is_not_lone(self, handler):
        events = _stream(handler, ["<think>Plan.</think>Wrap it, ", "then </think>."])
        assert not any(e.get("retracts_answer") for e in events)
        assert "Wrap it, then" in _answer_as_drawn(events)

    def test_each_reply_gets_its_own_check(self, handler):
        _stream(handler, ["<think>Plan.</think>Calling a tool."])
        handler._emit({"type": "tool_start", "tool": "search"})
        _drain(handler)
        events = _stream(handler, ["Got it.", "</think>Done."])
        assert _answer_as_drawn(events) == "Done."
        assert _thinking(events) == "Got it."

    def test_a_retracted_reply_is_not_commentary_too(self, handler):
        """The retracted text already went to the thinking step."""
        _stream(handler, ["Look it up.", "</think>"])
        handler._emit({"type": "tool_start", "tool": "search"})
        assert not any(e["type"] == "commentary" for e in _drain(handler))


# What Qwen4 on the NPU wrote beside a real read_tool_output call (#10967).
_LEFTOVER_CALL_MARKUP = (
    '<parameter name="offset">9600\n</parameter>\n<parameter length>\n20000\n'
    "</parameter>\n</function>\n</tool_call>\n"
)


class TestToolCallMarkupBesideACall:
    """Text beside a native call that only copies the call is never a note."""

    def _notes(self, handler, text):
        handler._emit({"type": "chunk", "content": text})
        handler._emit({"type": "tool_start", "tool": "read_tool_output"})
        return [e for e in _drain(handler) if e["type"] == "commentary"]

    def test_markup_alone_leaves_an_empty_note(self, handler):
        # Empty, so consumers still take the streamed text back off the answer.
        assert self._notes(handler, _LEFTOVER_CALL_MARKUP) == [
            {"type": "commentary", "content": ""}
        ]

    def test_prose_beside_markup_is_kept(self, handler):
        notes = self._notes(handler, "Reading the rest.\n" + _LEFTOVER_CALL_MARKUP)
        assert notes == [{"type": "commentary", "content": "Reading the rest."}]

    def test_plain_prose_is_unchanged(self, handler):
        notes = self._notes(handler, "Let me check a < b first.")
        assert notes == [{"type": "commentary", "content": "Let me check a < b first."}]

    def test_streamed_markup_is_no_note(self, handler):
        _stream(handler, _pieces(_LEFTOVER_CALL_MARKUP, 7))
        handler._emit({"type": "tool_start", "tool": "read_tool_output"})
        notes = [e for e in _drain(handler) if e["type"] == "commentary"]
        assert all(not n["content"] for n in notes)


class TestStripToolCallMarkup:
    def test_the_issue_fragment_is_all_markup(self):
        assert strip_tool_call_markup(_LEFTOVER_CALL_MARKUP) == ""

    def test_a_whole_call_and_a_cut_off_call_are_markup(self):
        call = (
            "<tool_call>\n<function=read_file>\n<parameter=path>\na.txt\n"
            "</parameter>\n</function>\n</tool_call>"
        )
        assert strip_tool_call_markup(call) == ""
        assert strip_tool_call_markup("<tool_call>\n<function=read_file>\n<param") == ""

    def test_prose_around_a_call_is_kept(self):
        text = (
            "First part.\n<tool_call>\n<function=echo>\n<parameter=message>\nhi\n"
            "</parameter>\n</function>\n</tool_call>\nThen the rest."
        )
        assert strip_tool_call_markup(text) == "First part.\n\nThen the rest."

    def test_text_without_call_markup_is_returned_as_is(self):
        prose = "  Let me check.\nSee <functions>, <parameters> and <b>bold</b>.\n"
        assert strip_tool_call_markup(prose) == prose


class TestCleanAnswerJson:
    """Tests for the _clean_answer_json helper function."""

    def test_valid_json_answer_extracted(self):
        from gaia.ui.sse_handler import _clean_answer_json

        text = '{"answer": "Hello, world!"}'
        assert _clean_answer_json(text) == "Hello, world!"

    def test_json_with_escaped_newlines(self):
        from gaia.ui.sse_handler import _clean_answer_json

        text = '{"answer": "Line 1\\nLine 2\\nLine 3"}'
        result = _clean_answer_json(text)
        assert result == "Line 1\nLine 2\nLine 3"

    def test_json_with_literal_newlines(self):
        """LLMs often emit literal newlines inside JSON strings (invalid JSON)."""
        from gaia.ui.sse_handler import _clean_answer_json

        text = '{"answer": "Document Summary\n\nI\'d be happy to help.\n\n1. First\n2. Second"}'
        result = _clean_answer_json(text)
        assert "Document Summary" in result
        assert "I'd be happy to help." in result
        assert "1. First" in result

    def test_non_answer_json_returned_unchanged(self):
        from gaia.ui.sse_handler import _clean_answer_json

        text = '{"thought": "I should search"}'
        assert _clean_answer_json(text) == text

    def test_plain_text_returned_unchanged(self):
        from gaia.ui.sse_handler import _clean_answer_json

        text = "Just a normal response"
        assert _clean_answer_json(text) == text

    def test_empty_string(self):
        from gaia.ui.sse_handler import _clean_answer_json

        assert _clean_answer_json("") == ""

    def test_none_input(self):
        from gaia.ui.sse_handler import _clean_answer_json

        assert _clean_answer_json(None) is None

    def test_answer_with_markdown(self):
        """Verify markdown content is preserved."""
        from gaia.ui.sse_handler import _clean_answer_json

        text = (
            '{"answer": "# Title\n\n**Bold text** and *italic*\n\n1. First\n2. Second"}'
        )
        result = _clean_answer_json(text)
        assert "# Title" in result
        assert "**Bold text**" in result


# ===========================================================================
# SSEOutputHandler.signal_done
# ===========================================================================


class TestSignalDone:
    """Tests for SSEOutputHandler.signal_done."""

    def test_emits_sentinel_none(self, handler):
        handler.signal_done()
        events = _drain(handler)
        assert len(events) == 1
        assert events[0] is None

    def test_flushes_normal_text_buffer(self, handler):
        handler._stream_buffer = "remaining text"
        handler.signal_done()
        events = _drain(handler)
        assert len(events) == 2
        assert events[0] == {"type": "chunk", "content": "remaining text"}
        assert events[1] is None

    def test_filters_tool_json_buffer_on_done(self, handler):
        handler._stream_buffer = '{"tool": "search_file", "tool_args": {"query": "x"}}'
        handler.signal_done()
        events = _drain(handler)
        # Tool JSON filtered, only sentinel emitted
        assert len(events) == 1
        assert events[0] is None
        assert handler._stream_buffer == ""

    def test_clears_buffer_after_done(self, handler):
        handler._stream_buffer = "some text"
        handler.signal_done()
        assert handler._stream_buffer == ""


# ===========================================================================
# close_active_relay_response (#2109 email-relay cancel seam)
# ===========================================================================


class TestCloseActiveRelayResponse:
    """The forced-close seam prefers socket.shutdown() (real responses) and
    falls back to a clean close() for anything without a peelable socket —
    mocked responses, already-released connections."""

    def test_noop_when_no_active_response(self, handler):
        handler.close_active_relay_response()  # must not raise

    def test_non_socket_response_falls_back_to_close(self, handler):
        class _MockResp:
            closed = False

            def close(self):
                self.closed = True

        resp = _MockResp()
        handler.active_relay_response = resp
        handler.close_active_relay_response()
        assert resp.closed is True

    def test_close_failure_is_swallowed_never_fatal(self, handler):
        class _ExplodingResp:
            def close(self):
                raise RuntimeError("already torn down")

        handler.active_relay_response = _ExplodingResp()
        handler.close_active_relay_response()  # must not raise


# ===========================================================================
# _format_tool_args
# ===========================================================================


class TestFormatToolArgs:
    """Tests for the _format_tool_args helper function."""

    def test_empty_args_returns_empty_string(self):
        assert _format_tool_args("tool", {}) == ""

    def test_none_args_returns_empty_string(self):
        assert _format_tool_args("tool", None) == ""

    def test_skips_none_values(self):
        result = _format_tool_args("tool", {"a": "hello", "b": None})
        assert "a: hello" in result
        assert "b" not in result

    def test_skips_empty_string_values(self):
        result = _format_tool_args("tool", {"a": "hello", "b": ""})
        assert "a: hello" in result
        assert "b" not in result

    def test_skips_false_values(self):
        result = _format_tool_args("tool", {"a": "hello", "b": False})
        assert "a: hello" in result
        assert "b" not in result

    def test_true_values_show_key_only(self):
        result = _format_tool_args("tool", {"recursive": True})
        assert result == "recursive"

    def test_long_strings_truncated_at_150(self):
        long_val = "x" * 200
        result = _format_tool_args("tool", {"content": long_val})
        assert "content: " in result
        assert result.endswith("...")
        # 150 chars + "content: " prefix + "..."
        assert "x" * 150 in result
        assert "x" * 151 not in result

    def test_shell_command_kept_whole_up_to_its_own_cap(self):
        command = "ls -la; " + "x" * 300
        assert _format_tool_args("run_shell_command", {"command": command}) == (
            f"command: {command}"
        )
        huge = _format_tool_args("run_shell_command", {"command": "y" * 5000})
        assert huge == f"command: {'y' * 4000}..."
        # Other arguments of the same call are still cut at 150.
        cwd = _format_tool_args(
            "run_shell_command", {"command": "ls", "working_directory": "z" * 200}
        )
        assert cwd.endswith("z" * 150 + "...")

    def test_two_or_fewer_parts_comma_joined(self):
        result = _format_tool_args("tool", {"a": "1", "b": "2"})
        assert result == "a: 1, b: 2"

    def test_more_than_two_parts_newline_joined(self):
        result = _format_tool_args("tool", {"a": "1", "b": "2", "c": "3"})
        assert result == "a: 1\nb: 2\nc: 3"

    def test_list_value_reads_as_a_plain_list(self):
        result = _format_tool_args(
            "extract_document_items", {"fields": ["owner", "task", "due"]}
        )
        assert result == "fields: owner, task, due"

    def test_value_holding_a_comma_forces_one_row_per_argument(self):
        result = _format_tool_args("tool", {"fields": ["a", "b"], "file": "x.html"})
        assert result == "fields: a, b\nfile: x.html"

    def test_multiline_value_forces_one_row_per_argument(self):
        result = _format_tool_args(
            "write_file", {"file_path": "a.py", "content": "def f():\n    return 1"}
        )
        assert result == "file_path: a.py\ncontent: def f():\n      return 1"

    def test_continuation_lines_never_start_at_column_zero(self):
        yaml_text = "version: '3'\nservices:\n  web:\n    image: x"
        py_text = "if a:\n    x = 1\nelse:\n    x = 2"
        for value in (yaml_text, py_text):
            result = _format_tool_args(
                "write_file", {"file_path": "f", "content": value}
            )
            first, *rest = result.split("\n")
            assert first == "file_path: f"
            assert rest[0].startswith("content: ")
            assert all(line.startswith("  ") for line in rest[1:])

    def test_numeric_values(self):
        result = _format_tool_args("tool", {"count": 42})
        assert "count: 42" in result

    def test_mixed_skippable_and_valid(self):
        result = _format_tool_args(
            "tool", {"a": "hello", "b": None, "c": False, "d": "", "e": True}
        )
        # Only "a" and "e" should be present (2 parts -> comma-joined)
        assert result == "a: hello, e"


# ===========================================================================
# _summarize_tool_result
# ===========================================================================


class TestSummarizeToolResult:
    """Tests for the _summarize_tool_result helper function."""

    # --- Non-dict data ---

    def test_non_dict_returns_truncated_string(self):
        result = _summarize_tool_result("simple string")
        assert result == "simple string"

    def test_non_dict_long_string_truncated_to_300(self):
        long_str = "a" * 500
        result = _summarize_tool_result(long_str)
        assert len(result) == 300

    def test_non_dict_list(self):
        result = _summarize_tool_result([1, 2, 3])
        assert "1" in result

    # --- Image reading ---

    def test_an_image_answer_shows_what_was_read_not_a_bare_success(self):
        # gaiacpp's analyze_image returns "answer"; gaiapy's returns "description".
        cpp = {"status": "success", "model": "m", "answer": "The word is APPLE."}
        py = {"status": "success", "image_path": "/x.png", "description": "APPLE"}
        assert _summarize_tool_result(cpp) == "The word is APPLE."
        assert _summarize_tool_result(py) == "APPLE"

    def test_a_long_image_answer_is_cut_to_the_summary_cap(self):
        data = {"status": "success", "answer": "word " * 200}
        assert len(_summarize_tool_result(data)) <= 300

    # --- Tabular analysis results ---

    def test_a_group_by_says_how_many_groups_from_how_many_rows(self):
        data = {
            "status": "success",
            "row_count": 120,
            "columns": [
                "date",
                "region",
                "product",
                "units",
                "price",
                "revenue",
                "rep",
            ],
            "group_by": "region",
            "group_by_results": [{"region": r} for r in ("W", "E", "N", "S")],
        }
        assert _summarize_tool_result(data) == "4 groups by region · 120 rows"

    def test_a_group_by_at_the_cap_says_top(self):
        data = {
            "status": "success",
            "row_count": 900,
            "columns": ["sku", "revenue"],
            "group_by": "sku",
            "group_by_results": [{"sku": i} for i in range(25)],
        }
        assert _summarize_tool_result(data) == "top 25 groups by sku · 900 rows"

    def test_a_plain_analysis_counts_rows_and_columns(self):
        data = {"status": "success", "row_count": 1, "columns": ["a", "b"]}
        assert _summarize_tool_result(data) == "1 row · 2 columns"

    def test_an_empty_file_keeps_its_message(self):
        data = {
            "status": "success",
            "row_count": 0,
            "columns": ["a"],
            "message": "File is empty or contains only headers.",
        }
        assert "File is empty" in _summarize_tool_result(data)

    # --- Command execution results ---

    def test_command_success_with_output(self):
        data = {
            "command": "ls",
            "stdout": "file1.txt\nfile2.txt\nfile3.txt",
            "return_code": 0,
        }
        result = _summarize_tool_result(data)
        assert "file1.txt" in result
        assert "file2.txt" in result

    def test_command_success_no_output(self):
        data = {"command": "mkdir test", "stdout": "", "return_code": 0}
        result = _summarize_tool_result(data)
        assert result == "Command completed (no output)"

    def test_command_success_whitespace_only_stdout(self):
        data = {"command": "echo", "stdout": "   \n  \n  ", "return_code": 0}
        result = _summarize_tool_result(data)
        assert result == "Command completed (no output)"

    def test_command_failure(self):
        data = {
            "command": "bad_cmd",
            "stdout": "",
            "stderr": "command not found",
            "return_code": 127,
        }
        result = _summarize_tool_result(data)
        assert "Command failed (exit 127)" in result
        assert "command not found" in result

    def test_command_failure_no_stderr(self):
        data = {"command": "bad_cmd", "stdout": "", "stderr": "", "return_code": 1}
        result = _summarize_tool_result(data)
        assert result == "Command failed (exit 1)"

    def test_command_output_truncated_at_5_lines(self):
        stdout = "\n".join(f"line{i}" for i in range(10))
        data = {"command": "cat big.txt", "stdout": stdout, "return_code": 0}
        result = _summarize_tool_result(data)
        assert "line0" in result
        assert "line4" in result
        assert "10 lines total" in result

    def test_command_output_exactly_5_lines(self):
        stdout = "\n".join(f"line{i}" for i in range(5))
        data = {"command": "cat file.txt", "stdout": stdout, "return_code": 0}
        result = _summarize_tool_result(data)
        assert "line0" in result
        assert "line4" in result
        assert "lines total" not in result

    def test_command_stderr_truncated_at_150(self):
        stderr = "e" * 200
        data = {
            "command": "cmd",
            "stdout": "",
            "stderr": stderr,
            "return_code": 1,
        }
        result = _summarize_tool_result(data)
        assert len(result.split(": ", 1)[1]) == 150

    # --- File search results ---

    def test_file_list_with_files(self):
        data = {"files": ["a.txt", "b.txt", "c.txt"], "count": 3}
        result = _summarize_tool_result(data)
        assert "Found 3 files:" in result
        assert "a.txt" in result

    def test_file_list_with_dict_files(self):
        data = {
            "files": [
                {"name": "test.py", "directory": "/src"},
                {"name": "main.py", "directory": "/app"},
            ],
            "count": 2,
        }
        result = _summarize_tool_result(data)
        assert "test.py (/src)" in result
        assert "main.py (/app)" in result

    def test_file_list_dict_without_directory(self):
        data = {"files": [{"name": "readme.md"}], "count": 1}
        result = _summarize_tool_result(data)
        assert "readme.md" in result

    def test_file_list_with_filename_key(self):
        data = {"files": [{"filename": "data.csv"}], "count": 1}
        result = _summarize_tool_result(data)
        assert "data.csv" in result

    def test_file_list_more_than_5(self):
        data = {"files": [f"f{i}.txt" for i in range(10)], "count": 10}
        result = _summarize_tool_result(data)
        assert "+5 more" in result

    def test_file_list_with_display_message(self):
        data = {
            "files": ["a.txt"],
            "count": 1,
            "display_message": "Search complete",
        }
        result = _summarize_tool_result(data)
        assert result.startswith("Search complete")
        assert "a.txt" in result

    def test_file_list_empty_with_display_message(self):
        data = {"files": [], "count": 0, "display_message": "No files matched"}
        result = _summarize_tool_result(data)
        assert result == "No files matched"

    def test_file_list_empty_no_display_message(self):
        data = {"files": [], "count": 0}
        result = _summarize_tool_result(data)
        assert result == "Found no files"

    def test_file_list_via_file_list_key(self):
        data = {"file_list": ["x.txt", "y.txt"], "count": 2}
        result = _summarize_tool_result(data)
        assert "Found 2 files:" in result

    # --- Folder listings (files + directories) ---

    def test_listing_files_only(self):
        result = _summarize_tool_result(
            {"status": "success", "files": ["a.txt"], "directories": [], "total": 1}
        )
        assert result == "Found 1 file:\n  a.txt"

    def test_listing_folders_only_is_not_zero_files(self):
        dirs = [f"dir{i}" for i in range(11)]
        result = _summarize_tool_result(
            {"status": "success", "files": [], "directories": dirs, "total": 11}
        )
        assert result.startswith("Found 11 folders:")
        assert "0 file" not in result
        assert "  dir0/" in result
        assert result.endswith("... +6 more")

    def test_listing_files_and_folders(self):
        result = _summarize_tool_result(
            {
                "files": ["a.py", "b.py", "c.py"],
                "directories": ["src", "docs"],
                "total": 5,
            }
        )
        assert result.splitlines() == [
            "Found 3 files and 2 folders:",
            "  src/",
            "  docs/",
            "  a.py",
            "  b.py",
            "  c.py",
        ]

    def test_listing_empty_folder(self):
        result = _summarize_tool_result(
            {"status": "success", "files": [], "directories": [], "total": 0}
        )
        assert result == "Found no files or folders"

    def test_listing_missing_directories_key(self):
        assert _summarize_tool_result({"files": ["a.txt"]}) == "Found 1 file:\n  a.txt"

    def test_listing_missing_files_value(self):
        result = _summarize_tool_result({"files": None, "directories": ["x"]})
        assert result == "Found 1 folder:\n  x/"

    def test_listing_non_list_directories_is_ignored_not_crashed(self):
        result = _summarize_tool_result({"files": ["a.txt"], "directories": "oops"})
        assert result == "Found 1 file:\n  a.txt"

    def test_listing_total_counts_entries_that_are_neither(self):
        result = _summarize_tool_result(
            {"files": ["a.txt"], "directories": ["d"], "total": 3}
        )
        assert result.startswith("Found 1 file, 1 folder and 1 other entry:")

    def test_listing_total_below_listed_is_not_negative(self):
        result = _summarize_tool_result(
            {"files": ["a.txt"], "directories": ["d"], "total": 0}
        )
        assert result.startswith("Found 1 file and 1 folder:")
        assert "-" not in result.splitlines()[0]

    def test_listing_bool_count_and_total_are_not_numbers(self):
        result = _summarize_tool_result(
            {"files": ["a.txt"], "directories": [], "count": True, "total": True}
        )
        assert result == "Found 1 file:\n  a.txt"

    def test_listing_count_below_returned_files_uses_returned(self):
        result = _summarize_tool_result({"files": ["a", "b", "c"], "count": 1})
        assert result.startswith("Found 3 files:")
        assert "more" not in result

    def test_listing_huge_counts_list_five_names(self):
        result = _summarize_tool_result(
            {
                "files": [f"f{i}" for i in range(100)],
                "count": 1_000_000,
                "directories": [f"d{i}" for i in range(50_000)],
            }
        )
        lines = result.splitlines()
        assert lines[0] == "Found 1000000 files and 50000 folders:"
        assert len(lines) == 7
        assert lines[-1] == f"  ... +{1_000_000 + 50_000 - 5} more"

    def test_listing_folder_dict_entries(self):
        result = _summarize_tool_result(
            {"files": [], "directories": [{"name": "src"}, {"name": ""}]}
        )
        assert result.startswith("Found 2 folders:\n  src/")
        assert "\n  /" not in result

    def test_listing_folders_with_display_message(self):
        result = _summarize_tool_result(
            {"files": [], "directories": ["src"], "display_message": "Listed C:/x"}
        )
        assert result == "Listed C:/x\n  src/"

    # --- Search/query results with chunks ---

    def test_chunks_basic(self):
        data = {"chunks": ["chunk1", "chunk2"]}
        result = _summarize_tool_result(data)
        assert "Found 2 relevant chunk(s)" in result

    def test_chunks_with_scores(self):
        data = {"chunks": ["c1", "c2"], "scores": [0.95, 0.80]}
        result = _summarize_tool_result(data)
        assert "best score: 0.95" in result

    def test_chunks_with_string_preview(self):
        data = {"chunks": ["This is relevant content about Python"]}
        result = _summarize_tool_result(data)
        assert 'Top match: "This is relevant content about Python' in result

    def test_chunks_preview_truncated_at_120(self):
        data = {"chunks": ["x" * 200]}
        result = _summarize_tool_result(data)
        # The preview is truncated to 120 chars
        assert '..."' in result

    def test_chunks_non_string_no_preview(self):
        data = {"chunks": [{"text": "content", "page": 1}]}
        result = _summarize_tool_result(data)
        assert "Found 1 relevant chunk(s)" in result
        assert "Top match" not in result

    def test_chunks_empty_list(self):
        data = {"chunks": []}
        result = _summarize_tool_result(data)
        assert "Found 0 relevant chunk(s)" in result

    # --- Generic results ---

    def test_results_list(self):
        data = {"results": [1, 2, 3]}
        result = _summarize_tool_result(data)
        assert result == "Found 3 result(s)"

    def test_results_non_list(self):
        data = {"results": "some text result"}
        result = _summarize_tool_result(data)
        assert result == "some text result"

    def test_results_non_list_truncated(self):
        data = {"results": "x" * 300}
        result = _summarize_tool_result(data)
        assert len(result) == 200

    # --- Document indexing ---

    def test_indexing_with_num_chunks_and_filename(self):
        data = {"num_chunks": 42, "filename": "report.pdf"}
        result = _summarize_tool_result(data)
        assert result == "Indexed report.pdf (42 chunks)"

    def test_indexing_with_chunk_count_and_file_path(self):
        data = {"chunk_count": 10, "file_path": "/docs/readme.md"}
        result = _summarize_tool_result(data)
        assert result == "Indexed /docs/readme.md (10 chunks)"

    def test_indexing_without_filename(self):
        data = {"num_chunks": 5}
        result = _summarize_tool_result(data)
        assert result == "Indexed document (5 chunks)"

    def test_indexing_an_already_indexed_document_says_so(self):
        data = {"num_chunks": 5, "already_indexed": True, "filename": "a.pdf"}
        assert _summarize_tool_result(data) == "Already indexed (5 chunks)"

    # --- File read results ---

    def test_file_read_result(self):
        data = {
            "content": "line1\nline2\nline3",
            "filepath": "/src/main.py",
            "filename": "main.py",
        }
        result = _summarize_tool_result(data)
        assert result == "Read 3 lines from main.py"

    def test_file_read_result_fallback_to_filepath(self):
        data = {"content": "single line", "filepath": "/src/main.py"}
        result = _summarize_tool_result(data)
        assert result == "Read 1 lines from /src/main.py"

    # --- Status-based results ---

    def test_status_with_message(self):
        data = {"status": "success", "message": "Operation completed"}
        result = _summarize_tool_result(data)
        assert result == "success: Operation completed"

    def test_status_with_error(self):
        data = {"status": "error", "error": "File not found"}
        result = _summarize_tool_result(data)
        assert result == "error: File not found"

    def test_status_with_display_message(self):
        data = {"status": "ok", "display_message": "All good"}
        result = _summarize_tool_result(data)
        assert result == "All good"

    def test_display_message_wins_over_a_message_for_the_model(self):
        data = {
            "status": "error",
            "message": "Call recall first. Don't tell the user it was erased.",
            "display_message": "No saved memory matched, so nothing was erased",
        }
        result = _summarize_tool_result(data)
        assert result == "No saved memory matched, so nothing was erased"

    def test_status_without_message(self):
        data = {"status": "running"}
        result = _summarize_tool_result(data)
        assert result == "running"

    def test_status_message_truncated_at_200(self):
        data = {"status": "info", "message": "m" * 300}
        result = _summarize_tool_result(data)
        msg_part = result.split(": ", 1)[1]
        assert len(msg_part) == 200
        assert msg_part.endswith("…")

    def test_status_error_truncates_on_word_boundary_with_ellipsis(self):
        words = " ".join(f"word{i}" for i in range(60))
        data = {"status": "error", "error": words}
        result = _summarize_tool_result(data)
        msg_part = result.split(": ", 1)[1]
        assert len(msg_part) <= 200
        assert msg_part.endswith("…")
        body = msg_part[:-1]
        assert words.startswith(body + " ")

    # --- Generic fallback ---

    def test_generic_fallback_shows_keys(self):
        data = {"alpha": 1, "beta": 2, "gamma": 3}
        result = _summarize_tool_result(data)
        assert result == "Result with keys: alpha, beta, gamma"

    def test_generic_fallback_limits_to_6_keys(self):
        data = {f"key{i}": i for i in range(10)}
        result = _summarize_tool_result(data)
        # Should only show first 6 keys
        keys_str = result.replace("Result with keys: ", "")
        keys = keys_str.split(", ")
        assert len(keys) == 6


# ===========================================================================
# _fix_double_escaped
# ===========================================================================


class TestFixDoubleEscaped:
    """Tests for the _fix_double_escaped helper function."""

    def test_none_returns_none(self):
        assert _fix_double_escaped(None) is None

    def test_empty_string_returns_empty(self):
        assert _fix_double_escaped("") == ""

    def test_no_escapes_unchanged(self):
        text = "Hello, world!\nThis is fine."
        assert _fix_double_escaped(text) == text

    def test_few_literal_escapes_unchanged(self):
        # Only 2 literal \\n, threshold is > 2
        text = "line1\\nline2\\nline3"
        assert _fix_double_escaped(text) == text

    def test_many_literal_escapes_fixed(self):
        # 3 literal \\n, 0 real newlines -> 3 > 0*2, and 3 > 2
        text = "line1\\nline2\\nline3\\nline4"
        assert _fix_double_escaped(text) == "line1\nline2\nline3\nline4"

    def test_tabs_also_fixed(self):
        text = "col1\\tcol2\\nrow2_col1\\trow2_col2\\nrow3\\n"
        # 3 literal \\n -> triggers fix; also fixes \\t
        result = _fix_double_escaped(text)
        assert "\t" in result
        assert "\\t" not in result

    def test_escaped_quotes_also_fixed(self):
        text = 'He said \\"hello\\"\\nShe said \\"bye\\"\\nEnd\\n'
        result = _fix_double_escaped(text)
        assert '"hello"' in result
        assert '\\"' not in result

    def test_mixed_real_and_literal_no_fix(self):
        # 3 literal \\n but 5 real \n -> 3 > 10 is false, so no fix
        text = "real\nnewlines\nare\nmore\ncommon\nthan\\nliteral\\nones\\n"
        assert _fix_double_escaped(text) == text

    def test_all_real_newlines_no_fix(self):
        text = "line1\nline2\nline3\n"
        assert _fix_double_escaped(text) == text

    def test_ratio_boundary_no_fix(self):
        # 3 literal, 2 real -> 3 > 4 is false
        text = "real\nnewline\nhere\\nand\\nliteral\\n"
        assert _fix_double_escaped(text) == text

    def test_ratio_boundary_triggers_fix(self):
        # 4 literal, 1 real -> 4 > 2 is true, and 4 > 2
        text = "real\nhere\\nand\\nliteral\\nmore\\n"
        result = _fix_double_escaped(text)
        assert "\\n" not in result


# ===========================================================================
# _tool_description
# ===========================================================================


class TestToolDescription:
    """Tests for the _tool_description helper function."""

    def test_known_tool_returns_description(self):
        assert (
            _tool_description("search_file") == "Searching for files matching a pattern"
        )

    def test_read_file(self):
        assert _tool_description("read_file") == "Reading file contents"

    def test_run_shell_command(self):
        assert _tool_description("run_shell_command") == "Executing a shell command"

    def test_search_documents(self):
        assert (
            _tool_description("search_documents")
            == "Searching indexed documents for relevant content"
        )

    def test_list_directory(self):
        assert _tool_description("list_directory") == "Listing directory contents"

    def test_write_file(self):
        assert _tool_description("write_file") == "Writing to a file"

    def test_create_file(self):
        assert _tool_description("create_file") == "Creating a new file"

    def test_get_file_preview(self):
        assert _tool_description("get_file_preview") == "Previewing file contents"

    def test_unknown_tool_returns_empty_string(self):
        assert _tool_description("totally_unknown_tool") == ""

    def test_empty_string_tool_returns_empty(self):
        assert _tool_description("") == ""


# ===========================================================================
# Integration-like tests: full event sequences
# ===========================================================================


class TestEventSequences:
    """Tests that verify realistic sequences of handler calls."""

    def test_typical_agent_lifecycle(self, handler):
        """Verify events from a typical agent processing cycle."""
        handler.print_processing_start("What is Python?", max_steps=5)
        handler.print_step_header(1, 5)
        handler.print_thought("I need to search for information")
        handler.print_tool_usage("search_file")
        handler.pretty_print_json({"query": "Python"}, title="Arguments")
        handler.pretty_print_json({"files": ["docs.txt"], "count": 1}, title="Result")
        handler.print_tool_complete()
        handler.print_final_answer("Python is a programming language.")
        handler.print_completion(1, 5)
        handler.signal_done()

        events = _drain(handler)

        # Verify event types in order
        event_types = [e["type"] if e is not None else None for e in events]
        assert event_types == [
            "status",  # print_processing_start — "Processing with..."
            "step",  # step_header
            "thinking",  # thought
            "tool_start",  # tool_usage
            "tool_args",  # pretty_print_json Arguments
            "tool_result",  # pretty_print_json Result
            "tool_end",  # tool_complete
            "answer",  # final_answer
            "status",  # completion
            None,  # signal_done sentinel
        ]

    def test_error_recovery_sequence(self, handler):
        """Verify events when an error occurs during processing."""
        handler.print_processing_start("Bad query", max_steps=3)
        handler.print_step_header(1, 3)
        handler.print_tool_usage("dangerous_tool")
        handler.print_error("Tool execution failed: timeout")
        handler.signal_done()

        events = _drain(handler)
        error_events = [e for e in events if e and e.get("type") == "agent_error"]
        assert len(error_events) == 1
        assert "timeout" in error_events[0]["content"]

    def test_streaming_with_signal_done(self, handler):
        """Verify streaming text properly flushed by signal_done."""
        handler.print_streaming_text("Hello ")
        handler.print_streaming_text("world!")
        handler.signal_done()

        events = _drain(handler)
        # Two chunk events + sentinel
        chunk_events = [e for e in events if e and e.get("type") == "chunk"]
        assert len(chunk_events) == 2
        combined = "".join(e["content"] for e in chunk_events)
        assert combined == "Hello world!"
        assert events[-1] is None


# ===========================================================================
# MCP Tool Visualization (Issue #712)
# ===========================================================================


class TestMCPToolVisualization:
    """Tests for MCP tool server name and latency in SSE events."""

    def _register_mcp_tool(self, name, server):
        _TOOL_REGISTRY[name] = {
            "name": name,
            "description": f"MCP tool from {server}",
            "parameters": {},
            "_mcp_server": server,
        }

    def _cleanup_registry(self, name):
        _TOOL_REGISTRY.pop(name, None)

    def test_tool_start_includes_mcp_server(self, handler):
        tool_name = "mcp_github_search_code"
        self._register_mcp_tool(tool_name, "github")
        try:
            handler.print_tool_usage(tool_name)
            events = _drain(handler)
            assert events[0]["mcp_server"] == "github"
        finally:
            self._cleanup_registry(tool_name)

    def test_tool_start_no_mcp_server_for_native_tools(self, handler):
        handler.print_tool_usage("search_file")
        events = _drain(handler)
        assert "mcp_server" not in events[0]

    def test_tool_result_includes_latency_ms(self, handler):
        handler.print_tool_usage("search_file")
        _drain(handler)
        handler.pretty_print_json({"status": "success", "data": {}}, title="Result")
        events = _drain(handler)
        assert events[0]["latency_ms"] >= 0

    def test_latency_resets_between_tool_calls(self, handler):
        handler.print_tool_usage("tool_a")
        _drain(handler)
        handler.pretty_print_json({"status": "success"}, title="Result")
        events1 = _drain(handler)
        handler.print_tool_usage("tool_b")
        _drain(handler)
        handler.pretty_print_json({"status": "success"}, title="Result")
        events2 = _drain(handler)
        assert events1[0]["latency_ms"] >= 0
        assert events2[0]["latency_ms"] >= 0

    def test_latency_not_present_without_tool_start(self, handler):
        handler.pretty_print_json({"status": "success"}, title="Result")
        events = _drain(handler)
        assert "latency_ms" not in events[0]

    def test_tool_complete_resets_start_time(self, handler):
        handler.print_tool_usage("tool_a")
        _drain(handler)
        handler.print_tool_complete()
        _drain(handler)
        assert handler._tool_start_time is None
        handler.print_tool_usage("tool_b")
        _drain(handler)
        handler.pretty_print_json({"status": "success"}, title="Result")
        events = _drain(handler)
        assert events[0]["latency_ms"] < 1000

    def test_mcp_tool_full_flow(self, handler):
        tool_name = "mcp_filesystem_read_file"
        self._register_mcp_tool(tool_name, "filesystem")
        try:
            handler.print_tool_usage(tool_name)
            assert _drain(handler)[0]["mcp_server"] == "filesystem"
            handler.pretty_print_json({"path": "/tmp/test.txt"}, title="Arguments")
            assert _drain(handler)[0]["type"] == "tool_args"
            handler.pretty_print_json(
                {"status": "success", "data": {"content": "hello"}}, title="Result"
            )
            result = _drain(handler)[0]
            assert result["type"] == "tool_result"
            assert result["latency_ms"] >= 0
            handler.print_tool_complete()
            assert _drain(handler)[0]["type"] == "tool_end"
        finally:
            self._cleanup_registry(tool_name)


# ===========================================================================
# Render-map result_data (#2109) — replaces the deleted fence-injection hack
# ===========================================================================


class TestRenderMapResultData:
    """``pretty_print_json`` sets ``event["result_data"]`` to the inner card
    dict for tools registered in ``_RENDER_TOOL_TO_LANG`` when the payload is
    a well-formed ``{"ok": true, "data": {"kind": ...}}`` envelope whose inner
    ``kind`` matches. This replaces the former fence-injection hack (#1000):
    there is no more buffering, no fence prepended to the final answer, and
    ``print_final_answer`` never touches card content.
    """

    def _make_envelope(self):
        return {
            "ok": True,
            "data": {
                "kind": "table",
                "columns": ["from", "subject"],
                "rows": [["alice@example.com", "Q3 review"]],
            },
        }

    def test_dict_envelope_sets_result_data_to_inner_card(self, handler):
        handler.print_tool_usage("get_thread")
        _drain(handler)
        handler.pretty_print_json(self._make_envelope(), title="Result")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["type"] == "tool_result"
        assert events[0]["result_data"] == self._make_envelope()["data"]
        assert events[0]["result_data"]["kind"] == "table"

    def test_json_string_envelope_sets_result_data_to_inner_card(self, handler):
        """``@tool``-decorated functions return JSON strings verbatim, so the
        card-payload extraction must parse-on-demand rather than requiring a
        dict."""
        import json as _json

        handler.print_tool_usage("get_thread")
        _drain(handler)
        handler.pretty_print_json(_json.dumps(self._make_envelope()), title="Result")
        events = _drain(handler)
        assert events[0]["result_data"] == self._make_envelope()["data"]

    def test_media_result_keeps_only_a_verified_output_path(self, handler, tmp_path):
        image = tmp_path / "result.png"
        image.write_bytes(b"png")
        handler.print_tool_usage("generate_image")
        _drain(handler)
        handler.pretty_print_json(
            {
                "status": "success",
                "image_path": str(image),
                "model": "SD-Turbo",
                "size": "512x512",
            },
            title="Result",
        )
        [event] = _drain(handler)
        assert event["result_data"] == {
            "kind": "media",
            "path": str(image),
            "media_type": "image",
            "size_bytes": 3,
            "status": "success",
            "image_path": str(image),
            "model": "SD-Turbo",
            "size": "512x512",
        }

    def test_media_result_never_turns_a_missing_path_into_a_card(
        self, handler, tmp_path
    ):
        handler.print_tool_usage("generate_image")
        _drain(handler)
        handler.pretty_print_json(
            {"status": "success", "image_path": str(tmp_path / "gone.png")},
            title="Result",
        )
        [event] = _drain(handler)
        assert "result_data" not in event

    def test_media_result_never_turns_an_unknown_extension_into_a_card(
        self, handler, tmp_path
    ):
        output = tmp_path / "unexpected.txt"
        output.write_text("not media")
        handler.print_tool_usage("generate_image")
        _drain(handler)
        handler.pretty_print_json(
            {"status": "success", "image_path": str(output)}, title="Result"
        )
        [event] = _drain(handler)
        assert "result_data" not in event

    @pytest.mark.parametrize(
        "raw",
        [
            r"\\host\share\a.png",
            "//host/share/a.png",
            r"\\?\UNC\host\share\a.png",
            r"\??\C:\a.png",
        ],
    )
    def test_media_result_refuses_a_share_path_without_touching_it(
        self, handler, monkeypatch, raw
    ):
        def _no_disk(*_a, **_k):
            raise AssertionError("a share path must not be stat-ed")

        monkeypatch.setattr(Path, "stat", _no_disk)
        handler.print_tool_usage("generate_image")
        _drain(handler)
        handler.pretty_print_json(
            {"status": "success", "image_path": raw}, title="Result"
        )
        [event] = _drain(handler)
        assert "result_data" not in event

    @pytest.mark.parametrize(
        "tool,name,kind",
        [
            ("text_to_speech", "speech.wav", "audio"),
            ("generate_image", "a.png", "image"),
        ],
    )
    def test_media_type_follows_the_file_not_the_key(
        self, handler, tmp_path, tool, name, kind
    ):
        output = tmp_path / name
        output.write_bytes(b"x")
        handler.print_tool_usage(tool)
        _drain(handler)
        handler.pretty_print_json(
            {"status": "success", "file_path": str(output)}, title="Result"
        )
        [event] = _drain(handler)
        assert event["result_data"]["media_type"] == kind
        assert event["result_data"]["file_path"] == str(output)

    def test_unparseable_string_does_not_crash_and_omits_result_data(self, handler):
        handler.print_tool_usage("get_thread")
        _drain(handler)
        handler.pretty_print_json("not json at all", title="Result")
        events = _drain(handler)
        assert len(events) == 1
        event = events[0]
        assert event["type"] == "tool_result"
        assert "result_data" not in event
        assert "summary" in event
        assert "success" in event

    def test_failed_envelope_omits_result_data(self, handler):
        handler.print_tool_usage("get_thread")
        _drain(handler)
        handler.pretty_print_json({"ok": False, "error": "Gmail 401"}, title="Result")
        events = _drain(handler)
        assert "result_data" not in events[0]

    def test_wrong_kind_omits_result_data(self, handler):
        handler.print_tool_usage("get_thread")
        _drain(handler)
        handler.pretty_print_json(
            {"ok": True, "data": {"kind": "something_else"}}, title="Result"
        )
        events = _drain(handler)
        assert "result_data" not in events[0]

    def test_unregistered_tool_omits_result_data_even_with_matching_kind(self, handler):
        """The map is keyed by tool name, not by ``kind`` alone."""
        handler.print_tool_usage("triage_inbox")
        _drain(handler)
        handler.pretty_print_json(self._make_envelope(), title="Result")
        events = _drain(handler)
        assert "result_data" not in events[0]

    def test_final_answer_unmodified_after_a_card_result(self, handler):
        """The hack is gone: print_final_answer no longer touches the answer
        text for cards — no fence prepended, no card duplicated."""
        handler.print_tool_usage("get_thread")
        _drain(handler)
        handler.pretty_print_json(self._make_envelope(), title="Result")
        _drain(handler)
        handler.print_final_answer("Here's the thread.")
        events = _drain(handler)
        assert len(events) == 1
        assert events[0]["content"] == "Here's the thread."

    def test_no_pending_render_payloads_attribute(self, handler):
        """The fence-injection buffer is gone entirely, not just unused."""
        handler.print_tool_usage("get_thread")
        _drain(handler)
        handler.pretty_print_json(self._make_envelope(), title="Result")
        _drain(handler)
        handler.print_final_answer("Here's the thread.")
        _drain(handler)
        assert not hasattr(handler, "_pending_render_payloads")

    def test_render_tool_to_lang_map_still_exists(self):
        """Shared render-map source other code (the relay + the sidecar's own
        translator) still reads this class attribute."""
        assert SSEOutputHandler._RENDER_TOOL_TO_LANG["get_thread"] == "table"


class TestStripBalancedJsonBlobs:
    """Direct tests for the brace-/string-aware JSON blob remover."""

    KIND_RE = re.compile(r'"kind"\s*:\s*"email_pre_scan"')

    def test_removes_matching_object(self):
        text = 'Before {"kind": "email_pre_scan", "n": 1} after'
        out = _strip_balanced_json_blobs(text, self.KIND_RE)
        assert "kind" not in out
        assert "Before" in out and "after" in out

    def test_removes_nested_matching_object(self):
        text = 'x {"ok": true, "data": {"kind": "email_pre_scan", "n": 2}} y'
        out = _strip_balanced_json_blobs(text, self.KIND_RE)
        assert "email_pre_scan" not in out
        assert out.startswith("x ") and out.endswith(" y")

    def test_leaves_unrelated_objects(self):
        text = 'Use {"foo": "bar"} and {"baz": 1} please'
        out = _strip_balanced_json_blobs(text, self.KIND_RE)
        assert out == text  # nothing matched the needle

    def test_string_aware_does_not_miscount_braces(self):
        # A '}' inside a JSON string must not end the object early.
        text = '{"note": "a } brace", "kind": "email_pre_scan"} tail'
        out = _strip_balanced_json_blobs(text, self.KIND_RE)
        assert out.strip() == "tail"

    def test_unbalanced_object_left_intact(self):
        text = 'oops {"kind": "email_pre_scan", "n": 1 and no close'
        out = _strip_balanced_json_blobs(text, self.KIND_RE)
        assert out == text  # incomplete object is not removed


# ===========================================================================
# Input / cached token reporting on the terminal answer event
# ===========================================================================


class TestInputAndCachedTokenEmission:
    """What the answer event may claim about the prompt it was billed for.

    Every figure here is either measured or absent — the surfaces downstream
    turn these into a dollar amount, so a fabricated zero is not a harmless
    default. Cached is emitted as an explicit ``0`` only alongside a real
    input count: "the backend counted the prompt and cached none of it" and
    "nobody counted" are different claims, and only the first is a zero.
    """

    def _answer(self, handler, **kwargs):
        handler.print_final_answer("done", **kwargs)
        return [e for e in _drain(handler) if e and e.get("type") == "answer"][0]

    def test_measured_counts_are_reported(self, handler):
        event = self._answer(handler, input_tokens=1200, cached_tokens=900)
        assert event["input_tokens"] == 1200
        assert event["cached_tokens"] == 900

    def test_nothing_cached_is_an_explicit_zero(self, handler):
        event = self._answer(handler, input_tokens=1200, cached_tokens=0)
        assert event["cached_tokens"] == 0, "a measured zero must survive"

    def test_an_unmeasured_prompt_reports_neither(self, handler):
        event = self._answer(handler, input_tokens=None, cached_tokens=None)
        assert "input_tokens" not in event
        assert "cached_tokens" not in event

    def test_cached_alone_is_not_reported(self, handler):
        """Without an input count a cache share has nothing to be a share of."""
        event = self._answer(handler, input_tokens=None, cached_tokens=500)
        assert "cached_tokens" not in event

    def test_a_zero_input_count_is_not_a_measurement(self, handler):
        event = self._answer(handler, input_tokens=0, cached_tokens=0)
        assert "input_tokens" not in event
        assert "cached_tokens" not in event
