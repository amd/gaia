# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
User-facing progress events on the canonical ``/query`` stream (#2804).

A user watching a two-minute turn used to see only ``Step 1/50`` /
``Processing with Gemma-4-E4B-it-GGUF...`` / ``Thinking`` — three lines about
the harness and none about the work. These tests pin the three halves of the
fix: ``tool_call.narration`` says what the agent is doing, ``tool_result.preview``
says how it went, and the harness bookkeeping only reaches a debug channel.
"""

import json

import pytest

from gaia.agents.base.agent import Agent
from gaia.ui.event_narration import derive_narration, derive_preview, format_count
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator

RUN_ID = "run-narration"


def _tr(**kwargs) -> CanonicalTranslator:
    return CanonicalTranslator(RUN_ID, agent_id="gaia", **kwargs)


@pytest.fixture(autouse=True)
def _no_ambient_debug(monkeypatch):
    """A developer's exported GAIA_SSE_DEBUG_EVENTS must not flip these tests."""
    monkeypatch.delenv("GAIA_SSE_DEBUG_EVENTS", raising=False)


# ===========================================================================
# derive_narration
# ===========================================================================


class TestDeriveNarration:
    """tool_call.narration — present tense, user's terms, never empty."""

    @pytest.mark.parametrize(
        "tool, args, expected",
        [
            # Curated override for a phrase the generic deriver reads badly.
            ("list_skills", {}, "Checking your installed skills"),
            # The trust prompt asks; nothing is read until the user says yes.
            ("trust_project_folder", {}, "Asking to trust this folder"),
            (
                "trust_project_folder",
                {"folder": "/w/repo", "files": ["CLAUDE.md"]},
                "Asking to trust this folder: /w/repo",
            ),
            # Generic verb_object conjugation + salient argument.
            ("load_skill", {"name": "github-triage"}, "Loading skill: github-triage"),
            ("read_file", {"file_path": "src/app.py"}, "Reading file: src/app.py"),
            ("write_file", {"file_path": "out.md"}, "Writing file: out.md"),
            ("index_document", {"path": "spec.pdf"}, "Indexing document: spec.pdf"),
            # Memory writes surface non-private facts/content and omit raw UUIDs.
            (
                "remember",
                {"fact": "User prefers concise replies", "category": "preference"},
                "Saving to memory: User prefers concise replies",
            ),
            (
                "remember",
                {"fact": "SSN 123-45-6789", "sensitive": "true"},
                "Saving to memory",
            ),
            (
                "remember",
                {"fact": "Private health note", "sensitive": True},
                "Saving to memory",
            ),
            (
                "update_memory",
                {
                    "knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2",
                    "content": "User's name is Alex",
                    "sensitive": "false",
                },
                "Updating memory: User's name is Alex",
            ),
            # An edit that doesn't say "public" may be editing a private entry.
            (
                "update_memory",
                {
                    "knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2",
                    "content": "User's name is Alex",
                },
                "Updating memory",
            ),
            # A secret the tool refuses never reaches the activity row.
            (
                "remember",
                {"fact": "my github token is ghp_" + "a" * 36},
                "Saving to memory",
            ),
            (
                "remember",
                {"fact": "my wifi password is Tr0ub4dor&3"},
                "Saving to memory",
            ),
            (
                "update_memory",
                {
                    "knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2",
                    "content": "api key: sk-" + "b" * 40,
                    "sensitive": "false",
                },
                "Updating memory",
            ),
            (
                "remember",
                {"fact": "Router admin page is 192.168.1.1"},
                "Saving to memory: Router admin page is 192.168.1.1",
            ),
            (
                "update_memory",
                {
                    "knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2",
                    "content": "Private diagnosis",
                    "sensitive": "true",
                },
                "Updating memory",
            ),
            (
                "update_memory",
                {"knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2"},
                "Updating memory",
            ),
            (
                "forget",
                {"knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2"},
                "Deleting from memory",
            ),
            (
                "forget",
                {"knowledge_id": "mc46ac16e8fd97649"},
                "Deleting from memory",
            ),
            (
                "forget",
                {"knowledge_id": "allergic to shellfish"},
                "Deleting from memory: allergic to shellfish",
            ),
            # No arguments -> the verb phrase alone still reads as an action.
            ("fetch_page", {}, "Reading web page"),
            ("fetch_webpage", {}, "Reading web page"),
            ("get_system_info", {}, "Checking this PC"),
            ("browser_tabs", {}, "Checking browser tabs"),
            ("browser_wait_for_login", {}, "Waiting for sign-in in browser"),
            (
                "browser_wait_for_login",
                {"reason": "Sign in to GitHub"},
                "Waiting for sign-in in browser: Sign in to GitHub",
            ),
            (
                "browser_wait_for_login",
                {"url": "https://github.com/login", "reason": "Sign in to GitHub"},
                "Waiting for sign-in in browser: https://github.com/login",
            ),
            ("check_cli_setup", {}, "Checking tool setup"),
            ("install_cli", {}, "Installing tool"),
            ("search_tools", {}, "Looking up tools"),
            ("wait_for_condition", {}, "Waiting for condition"),
            ("open_url", {}, "Opening link"),
        ],
    )
    def test_known_shapes(self, tool, args, expected):
        assert derive_narration(tool, args) == expected

    def test_shell_narration_includes_the_actual_command(self):
        """A shell narration without the command hides the only thing that matters."""
        narration = derive_narration(
            "run_shell_command", {"command": "git log --oneline -5"}
        )
        assert narration == "Running command: git log --oneline -5"

    @pytest.mark.parametrize(
        "tool", ["run_shell_command", "bash_exec", "terminal_run", "subprocess_call"]
    )
    def test_every_shell_flavoured_tool_surfaces_its_command(self, tool):
        assert "rm -rf /tmp/x" in derive_narration(tool, {"command": "rm -rf /tmp/x"})

    def test_shell_without_a_command_says_so_rather_than_faking_one(self):
        assert derive_narration("run_shell_command", {}) == "Running a shell command"

    def test_multiline_command_is_flattened_to_one_line(self):
        narration = derive_narration(
            "run_shell_command", {"command": "cd /tmp\nls -la"}
        )
        assert "\n" not in narration
        assert narration == "Running command: cd /tmp ls -la"

    def test_long_argument_is_clipped(self):
        narration = derive_narration("run_shell_command", {"command": "x" * 500})
        assert len(narration) < 150
        assert narration.endswith("…")

    def test_long_file_path_keeps_its_file_name(self):
        path = "/private/var/folders/56/abcdefghijklmnopqrstuvwxyz0000gn/T/gaia-bug-hunt/2026-11-29/work/notes.txt"
        narration = derive_narration("read_file", {"file_path": path})
        assert narration.startswith("Reading file: …")
        assert narration.endswith("/work/notes.txt")
        assert len(narration) < 150

    # -- the fallback: a tool nobody taught this module ---------------------

    def test_unknown_tool_with_known_verb_still_reads_as_an_action(self):
        assert derive_narration("frobnicate_widget", {}) == "Running frobnicate widget"

    def test_unknown_tool_keeps_its_salient_argument(self):
        assert (
            derive_narration("zork_thing", {"name": "alpha"})
            == "Running zork thing: alpha"
        )

    def test_browse_directory_reads_as_listing_a_folder(self):
        assert derive_narration("browse_directory", {"path": ".ux"}) == (
            "Listing folder: .ux"
        )

    @pytest.mark.parametrize("tool", ["", "   ", None])
    def test_unnamed_tool_never_yields_an_empty_narration(self, tool):
        """No-silent-fallback: an honest generic phrase, never ``''``."""
        assert derive_narration(tool, {}) == "Running a tool"

    def test_narration_is_never_empty_for_any_arg_shape(self):
        for args in (
            {},
            None,
            {"a": None},
            {"a": [1, 2]},
            {"x": 1, "y": 2},
            "not-a-map",
        ):
            assert derive_narration("some_tool", args).strip()

    def test_boolean_flag_does_not_become_the_narration_detail(self):
        """``recursive=True`` is never the point of a call."""
        assert derive_narration("scan_tree", {"recursive": True}) == "Scanning tree"

    def test_several_unrecognized_args_are_dropped_rather_than_dumped(self):
        assert (
            derive_narration("zork_thing", {"aa": 1, "bb": 2}) == "Running zork thing"
        )


# ===========================================================================
# derive_preview
# ===========================================================================


class TestDerivePreview:
    """tool_result.preview — one clipped line: outcome, size, latency."""

    def test_count_and_latency(self):
        payload = {"summary": "18 skills", "success": True, "latency_ms": 20.7}
        assert derive_preview("list_skills", payload) == "18 skills · 21ms"

    def test_bare_success_is_upgraded_to_a_real_count_when_available(self):
        payload = {"summary": "success", "success": True, "skills": [1, 2, 3]}
        assert derive_preview("list_skills", payload) == "3 skills"

    def test_bare_success_survives_when_there_is_nothing_to_count(self):
        assert derive_preview("ping", {"summary": "success"}) == "success"

    def test_a_single_item_reads_as_singular(self):
        """Live capture showed '1 loaded skills'."""
        payload = {"summary": "success", "loaded_skills": ["github-triage"]}
        assert derive_preview("load_skill", payload) == "1 loaded skill"

    @pytest.mark.parametrize(
        "count, noun, expected",
        [
            (1, "loaded_skills", "1 loaded skill"),
            (4, "loaded_skills", "4 loaded skills"),
            (0, "skills", "0 skills"),
            (1, "files", "1 file"),
            (1, "entries", "1 entry"),
            (1, "matches", "1 match"),
            (1, "addresses", "1 address"),
            # Words that merely END in 's' must not lose a letter.
            (1, "status", "1 status"),
            (1, "analysis", "1 analysis"),
        ],
    )
    def test_format_count_pluralization(self, count, noun, expected):
        assert format_count(count, noun) == expected

    def test_failure_leads_with_the_error(self):
        payload = {"success": False, "summary": "GITHUB_TOKEN not set"}
        assert derive_preview("list_issues", payload) == "error: GITHUB_TOKEN not set"

    def test_error_status_is_treated_as_failure(self):
        payload = {"status": "error", "error": "connection refused", "latency_ms": 5}
        assert (
            derive_preview("fetch_page", payload) == "error: connection refused · 5ms"
        )

    def test_error_prefix_is_not_doubled(self):
        """``sse_handler`` already renders a failed status as ``error: ...``."""
        payload = {
            "success": False,
            "summary": "error: Directory not found: /tmp/nope",
        }
        assert (
            derive_preview("list_directory", payload)
            == "error: Directory not found: /tmp/nope"
        )

    def test_error_prefix_from_a_tool_message_is_not_doubled(self):
        payload = {"status": "error", "error": "Error: File not found: a.txt"}
        assert derive_preview("read_file", payload) == "error: File not found: a.txt"

    def test_a_bare_error_prefix_still_says_something(self):
        payload = {"success": False, "summary": "error:"}
        assert derive_preview("list_issues", payload) == "error: error:"

    def test_shell_success_reports_exit_code_and_line_count(self):
        payload = {"command_output": {"return_code": 0, "stdout": "a\nb\nc"}}
        assert derive_preview("run_shell_command", payload) == "exit 0 · 3 lines"

    def test_shell_no_output_is_stated_not_guessed(self):
        payload = {"command_output": {"return_code": 0, "stdout": ""}}
        assert derive_preview("run_shell_command", payload) == "exit 0 · no output"

    def test_shell_failure_reports_exit_code_and_stderr(self):
        payload = {
            "command_output": {
                "return_code": 128,
                "stdout": "",
                "stderr": "fatal: not a git repository",
            }
        }
        preview = derive_preview("run_shell_command", payload)
        assert preview == "exit 128: fatal: not a git repository"

    def test_missing_payload_is_honest_rather_than_blank(self):
        assert derive_preview("list_skills", None) == "list_skills returned no result"
        assert derive_preview("list_skills", {}) == "list_skills returned no result"

    # -- truncation ---------------------------------------------------------

    def test_long_summary_is_clipped_and_annotated_with_its_size(self):
        payload = {"summary": "x" * 5000, "latency_ms": 42}
        preview = derive_preview("read_file", payload)
        assert len(preview) <= 120
        assert preview.endswith("42ms")
        assert "truncated" in preview
        assert "KB" in preview

    def test_preview_is_always_one_line(self):
        payload = {"summary": "line one\nline two\nline three"}
        preview = derive_preview("read_file", payload)
        assert "\n" not in preview
        assert preview == "line one line two line three"

    def test_preview_never_exceeds_the_cap_for_any_payload(self):
        for summary in ("y" * 10_000, "z\n" * 5000, "short"):
            preview = derive_preview("t", {"summary": summary, "latency_ms": 1234})
            assert 0 < len(preview) <= 120

    def test_raw_json_blob_is_not_dumped_into_the_line(self):
        payload = {"summary": {"nested": {"deep": list(range(200))}}}
        preview = derive_preview("t", payload)
        assert len(preview) <= 120


# ===========================================================================
# CanonicalTranslator wiring
# ===========================================================================


class TestTranslatorNarration:
    """The additive fields reach the wire without disturbing the old ones."""

    def test_tool_call_carries_narration_alongside_the_frozen_fields(self):
        translator = _tr()
        out = translator.translate({"type": "tool_start", "tool": "load_skill"})
        out += translator.translate(
            {"type": "tool_args", "args": {"name": "github-triage"}}
        )
        (call,) = [e for e in out if e["type"] == "tool_call"]
        # The live Go TUI reads these three — they must not move.
        assert call["tool"] == "load_skill"
        assert call["args"] == {"name": "github-triage"}
        assert call["narration"] == "Loading skill: github-triage"

    def test_argument_less_tool_call_still_narrates(self):
        translator = _tr()
        translator.translate({"type": "tool_start", "tool": "list_skills"})
        (call,) = translator.flush()
        assert call["args"] == {}
        assert call["narration"] == "Checking your installed skills"

    def test_tool_result_carries_preview_alongside_data(self):
        translator = _tr()
        translator.translate({"type": "tool_start", "tool": "list_skills"})
        translator.translate({"type": "tool_args", "args": {}})
        (result,) = translator.translate(
            {
                "type": "tool_result",
                "summary": "18 skills",
                "success": True,
                "latency_ms": 20.7,
            }
        )
        assert result["tool"] == "list_skills"
        assert result["data"]["summary"] == "18 skills"
        assert result["preview"] == "18 skills · 21ms"

    def test_tool_result_preserves_truncation_marker(self):
        translator = _tr()
        translator.translate({"type": "tool_start", "tool": "archive_message_batch"})
        translator.translate({"type": "tool_args", "args": {}})
        (result,) = translator.translate(
            {
                "type": "tool_result",
                "summary": '{"succeeded":["message-1"],"failed":[{"error":"already archived"',
                "success": True,
                "summary_truncated": True,
            }
        )
        assert result["data"]["summary_truncated"] is True

    def test_render_map_result_still_gets_a_preview(self):
        """``data`` is the card payload for a render tool; preview comes from the source."""
        translator = _tr()
        translator.translate({"type": "tool_start", "tool": "draw_chart"})
        translator.translate({"type": "tool_args", "args": {}})
        (result,) = translator.translate(
            {
                "type": "tool_result",
                "render": "chart",
                "result_data": {"type": "chart", "points": [1, 2]},
                "summary": "chart rendered",
                "latency_ms": 8,
            }
        )
        assert result["render"] == "chart"
        assert result["data"] == {"type": "chart", "points": [1, 2]}
        assert result["preview"] == "chart rendered · 8ms"

    def test_a_card_name_without_a_card_payload_stays_a_plain_result(self):
        """A named card with no verified payload must not draw a broken card."""
        translator = _tr()
        translator.translate({"type": "tool_start", "tool": "generate_image"})
        translator.translate({"type": "tool_args", "args": {}})
        (result,) = translator.translate(
            {
                "type": "tool_result",
                "render": "media",
                "summary": "image output is no longer available",
                "success": True,
            }
        )
        assert "render" not in result
        assert result["data"]["summary"] == "image output is no longer available"

    def test_synthesized_result_from_bare_tool_end_has_a_preview(self):
        translator = _tr()
        translator.translate({"type": "tool_start", "tool": "list_skills"})
        translator.translate({"type": "tool_args", "args": {}})
        (result,) = translator.translate({"type": "tool_end", "success": True})
        assert result["type"] == "tool_result"
        assert result["preview"]

    def test_every_tool_call_and_result_is_narrated(self):
        """No event reaches the wire with an empty narration/preview."""
        translator = _tr()
        emitted = []
        for event in (
            {"type": "tool_start", "tool": "mystery_tool"},
            {"type": "tool_args", "args": {"blob": {"a": 1}}},
            {"type": "tool_result", "summary": ""},
            {"type": "tool_end"},
        ):
            emitted.extend(translator.translate(event))
        emitted.extend(translator.flush())
        for event in emitted:
            if event["type"] == "tool_call":
                assert event["narration"].strip()
            if event["type"] == "tool_result":
                assert event["preview"].strip()


class TestHarnessDebugChannel:
    """Step counters and model banners are demoted, not deleted."""

    def test_step_events_are_dropped_by_default(self):
        assert _tr().translate({"type": "step", "step": 1, "total": 50}) == []

    def test_processing_banner_is_dropped_by_default(self):
        event = {
            "type": "status",
            "status": "working",
            "message": "Processing with Gemma-4-E4B-it-GGUF...",
            "channel": "debug",
        }
        assert _tr().translate(event) == []

    def test_thinking_progress_label_is_dropped_by_default(self):
        event = {
            "type": "status",
            "status": "working",
            "message": "Thinking",
            "channel": "debug",
        }
        assert _tr().translate(event) == []

    def test_debug_mode_keeps_them_on_a_marked_channel(self):
        translator = _tr(debug=True)
        (step,) = translator.translate({"type": "step", "step": 3, "total": 50})
        assert step == {"type": "status", "message": "Step 3/50", "channel": "debug"}

    def test_env_var_enables_the_debug_channel(self, monkeypatch):
        monkeypatch.setenv("GAIA_SSE_DEBUG_EVENTS", "1")
        (step,) = CanonicalTranslator(RUN_ID, agent_id="gaia").translate(
            {"type": "step", "step": 2, "total": 50}
        )
        assert step["channel"] == "debug"

    def test_explicit_false_beats_the_env_var(self, monkeypatch):
        monkeypatch.setenv("GAIA_SSE_DEBUG_EVENTS", "1")
        translator = CanonicalTranslator(RUN_ID, agent_id="gaia", debug=False)
        assert translator.translate({"type": "step", "step": 2, "total": 50}) == []

    def test_untagged_status_still_reaches_the_user(self):
        """Only harness bookkeeping is demoted — a real update is not."""
        (status,) = _tr().translate(
            {"type": "status", "message": "Reviewing the last 5 commits"}
        )
        assert status == {"type": "status", "message": "Reviewing the last 5 commits"}

    def test_llm_reasoning_still_reaches_the_user(self):
        """The user explicitly asked to see WHY a tool is being called."""
        (status,) = _tr().translate(
            {"type": "thinking", "content": "I need the skill list first"}
        )
        assert status["message"] == "I need the skill list first"
        assert "channel" not in status


class TestNonStreamingProgressLabel:
    """The non-streaming wait names the phase instead of going silent.

    A local model blocks here for up to a minute with nothing else on the wire,
    so demoting the old "Thinking" label without replacing it would trade
    harness noise for dead air (#2804).
    """

    @staticmethod
    def _agent(state: str) -> Agent:
        """A bare Agent — the label depends only on ``execution_state``."""

        class _LabelOnlyAgent(Agent):
            def _register_tools(self):  # pragma: no cover - never invoked
                pass

        agent = _LabelOnlyAgent.__new__(_LabelOnlyAgent)
        agent.execution_state = state
        return agent

    @pytest.mark.parametrize(
        "state, expected",
        [
            ("PLANNING", "Working out how to answer"),
            ("EXECUTING_PLAN", "Working through the plan"),
            ("DIRECT_EXECUTION", "Figuring out what to do"),
            ("ERROR_RECOVERY", "Recovering from a failed step"),
            ("COMPLETION", "Putting the answer together"),
        ],
    )
    def test_each_state_has_a_user_facing_label(self, state, expected):
        assert self._agent(state)._progress_label() == expected

    def test_unmapped_state_names_the_wait_rather_than_the_loop(self):
        assert self._agent("SOME_NEW_STATE")._progress_label() == (
            "Working on your request"
        )

    def test_back_to_back_duplicate_status_emits_once(self):
        translator = _tr()
        first = translator.translate({"type": "status", "message": "Planning"})
        second = translator.translate({"type": "status", "message": "Planning"})
        assert len(first) == 1
        assert second == []

    def test_the_same_phase_re_emits_after_a_tool_runs(self):
        """The repeat is what fills the silence while the model composes."""
        translator = _tr()
        assert translator.translate({"type": "status", "message": "Planning"})
        translator.translate({"type": "tool_start", "tool": "list_skills"})
        translator.translate({"type": "tool_args", "args": {}})
        translator.translate({"type": "tool_result", "summary": "ok"})
        assert translator.translate({"type": "status", "message": "Planning"})

    def test_a_changed_phase_always_emits(self):
        translator = _tr()
        translator.translate({"type": "status", "message": "Planning"})
        assert translator.translate(
            {"type": "status", "message": "Putting the answer together"}
        )

    def test_no_phase_label_is_demoted_to_the_debug_channel(self):
        """A phase label must survive the harness filter and reach the user."""
        labels = list(Agent._STATE_PROGRESS_LABELS.values()) + [
            "Working on your request"
        ]
        for label in labels:
            handler = SSEOutputHandler()
            handler.start_progress(label)
            event = handler.event_queue.get_nowait()
            assert "channel" not in event, f"{label!r} was demoted to debug"
            assert _tr().translate(event), f"{label!r} never reached the user"


# ===========================================================================
# Mid-turn commentary
# ===========================================================================


def _drain(handler: SSEOutputHandler) -> list:
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return events


class TestCommentary:
    """Text written right before a tool call is a progress note, not the answer."""

    def test_text_before_a_call_arrives_as_commentary_ahead_of_the_call(self):
        handler = SSEOutputHandler()
        handler.print_streaming_text("I'll check the forecast ")
        handler.print_streaming_text("first.", end_of_stream=True)
        handler.print_tool_usage("fetch_page")

        events = _drain(handler)
        types = [e["type"] for e in events]
        assert types.index("commentary") == types.index("tool_start") - 1
        commentary = events[types.index("commentary")]
        assert commentary["content"] == "I'll check the forecast first."

    def test_a_call_with_no_text_before_it_gets_no_commentary(self):
        handler = SSEOutputHandler()
        handler.print_tool_usage("fetch_page")
        handler.print_tool_usage("read_file")

        assert "commentary" not in [e["type"] for e in _drain(handler)]

    def test_each_note_carries_only_the_text_since_the_previous_call(self):
        handler = SSEOutputHandler()
        handler.print_streaming_text("Reading the page.", end_of_stream=True)
        handler.print_tool_usage("fetch_page")
        handler.print_streaming_text("Now the minutes.", end_of_stream=True)
        handler.print_tool_usage("read_file")

        notes = [e["content"] for e in _drain(handler) if e["type"] == "commentary"]
        assert notes == ["Reading the page.", "Now the minutes."]

    def test_the_answer_after_the_last_call_is_never_commentary(self):
        handler = SSEOutputHandler()
        handler.print_tool_usage("fetch_page")
        handler.print_streaming_text("Clear Saturday.", end_of_stream=True)
        handler._emit({"type": "answer", "content": "Clear Saturday."})
        handler.print_tool_usage("read_file")

        assert "commentary" not in [e["type"] for e in _drain(handler)]

    def test_a_relayed_turn_gets_the_same_commentary(self):
        from gaia.ui.sidecar import relay
        from gaia.ui.sidecar.profiles import GAIA_PROFILE

        handler = SSEOutputHandler()
        relay._dispatch_one(
            handler, {"type": "token", "delta": "Searching the web."}, GAIA_PROFILE
        )
        relay._dispatch_one(
            handler,
            {"type": "tool_call", "tool": "web_search", "args": {"query": "x"}},
            GAIA_PROFILE,
        )

        events = _drain(handler)
        types = [e["type"] for e in events]
        assert types.index("commentary") == types.index("tool_start") - 1
        assert events[types.index("commentary")]["content"] == "Searching the web."

    def test_the_sidecar_does_not_send_commentary_twice(self):
        """The host re-derives commentary from tokens; the sidecar's copy is dropped."""
        tr = _tr()
        assert tr.translate({"type": "commentary", "content": "Searching."}) == []


class TestThinkingStream:
    """Streamed reasoning pieces join back into the words the model wrote."""

    def test_pieces_keep_the_spaces_between_words(self):
        handler = SSEOutputHandler()
        for token in [
            "<think>\n",
            "Start with",
            " the forecast",
            " page</think>",
            "Done.",
        ]:
            handler.print_streaming_text(token)
        handler.print_streaming_text("", end_of_stream=True)

        pieces = [e["content"] for e in _drain(handler) if e["type"] == "thinking"]
        assert "".join(pieces) == "Start with the forecast page"

    def test_a_whole_block_in_one_piece_is_trimmed(self):
        handler = SSEOutputHandler()
        handler.print_streaming_text(
            "<think> Plan it out. </think>Done.", end_of_stream=True
        )

        pieces = [e["content"] for e in _drain(handler) if e["type"] == "thinking"]
        assert pieces == ["Plan it out."]


class TestReasoningTime:
    """A saved turn keeps how long the reasoning before its answer ran."""

    def test_the_answer_closes_the_reasoning_before_it(self):
        from gaia.ui._chat_helpers import _close_reasoning

        steps = [
            {"type": "tool", "timestamp": 500},
            {"type": "thinking", "timestamp": 1_000, "active": False},
            {"type": "thinking", "timestamp": 2_000, "active": True},
        ]
        _close_reasoning(steps, 7_000)
        _close_reasoning(steps, 9_000)

        assert steps[2]["latencyMs"] == 6_000
        assert steps[2]["active"] is False
        assert "latencyMs" not in steps[0]

    def test_no_reasoning_leaves_the_steps_alone(self):
        from gaia.ui._chat_helpers import _close_reasoning

        steps = [{"type": "tool", "timestamp": 500}]
        _close_reasoning(steps, 7_000)

        assert steps == [{"type": "tool", "timestamp": 500}]


class TestRelayedNarration:
    """A relayed call reaches the window in the same plain words as an in-process one."""

    def test_the_relay_passes_the_sidecars_narration_on(self):
        from gaia.ui.sidecar import relay
        from gaia.ui.sidecar.profiles import GAIA_PROFILE

        handler = SSEOutputHandler()
        relay._dispatch_one(
            handler,
            {
                "type": "tool_call",
                "tool": "web_search",
                "args": {"query": "seattle weather"},
                "narration": "Searching the web: seattle weather",
            },
            GAIA_PROFILE,
        )

        events = {e["type"]: e for e in _drain(handler)}
        assert events["tool_start"]["narration"] == "Searching the web: seattle weather"
        assert events["tool_args"]["narration"] == "Searching the web: seattle weather"

    def test_an_older_sidecar_without_narration_still_gets_plain_words(self):
        from gaia.ui.sidecar import relay
        from gaia.ui.sidecar.profiles import GAIA_PROFILE

        handler = SSEOutputHandler()
        relay._dispatch_one(
            handler,
            {"type": "tool_call", "tool": "read_file", "args": {"file_path": "a.txt"}},
            GAIA_PROFILE,
        )

        events = {e["type"]: e for e in _drain(handler)}
        assert events["tool_start"]["narration"] == "Reading file: a.txt"

    def test_relay_preserves_detail_when_native_label_used_without_raw_narration(self):
        from gaia.ui.sidecar import relay
        from gaia.ui.sidecar.profiles import GAIA_PROFILE

        handler = SSEOutputHandler()
        relay._dispatch_one(
            handler,
            {
                "type": "tool_call",
                "tool": "browser_wait_for_login",
                "args": {"reason": "Sign in to Example"},
            },
            GAIA_PROFILE,
        )
        events = {e["type"]: e for e in _drain(handler)}
        assert (
            events["tool_start"]["narration"]
            == "Waiting for sign-in in browser: Sign in to Example"
        )
        assert (
            events["tool_args"]["narration"]
            == "Waiting for sign-in in browser: Sign in to Example"
        )


class TestReasoningOnRequest:
    """The translator streams reasoning only to a client that asked for it."""

    def test_asked_for_it_keeps_each_piece_as_it_came(self):
        tr = _tr(reasoning=True)

        assert tr.translate({"type": "thinking", "content": " the forecast"}) == [
            {"type": "reasoning", "delta": " the forecast"}
        ]

    def test_not_asked_for_it_folds_into_a_status_line(self):
        out = _tr().translate({"type": "thinking", "content": " the forecast"})

        assert out == [{"type": "status", "message": "the forecast"}]


class TestRelayedPhase:
    """A relayed turn's live line names the model's phase, as an in-process one does."""

    def test_the_relay_keeps_the_phase_and_its_counts(self):
        from gaia.ui.sidecar import relay
        from gaia.ui.sidecar.profiles import GAIA_PROFILE

        handler = SSEOutputHandler()
        relay._dispatch_one(
            handler,
            {
                "type": "status",
                "message": "Reading your request (18,641 tokens)",
                "phase": "reading",
                "chars": 74564,
            },
            GAIA_PROFILE,
        )

        [event] = _drain(handler)
        assert event["phase"] == "reading"
        assert event["chars"] == 74564
        assert event["message"] == "Reading your request (18,641 tokens)"

    def test_a_plain_status_stays_plain(self):
        from gaia.ui.sidecar import relay
        from gaia.ui.sidecar.profiles import GAIA_PROFILE

        handler = SSEOutputHandler()
        relay._dispatch_one(
            handler, {"type": "status", "message": "Done."}, GAIA_PROFILE
        )

        assert _drain(handler) == [{"type": "status", "message": "Done."}]


@pytest.mark.parametrize(
    "tool, args, expected",
    [
        (
            "generate_music",
            {"duration": 12, "prompt": "lo-fi"},
            "Composing 12 s of music: lo-fi",
        ),
        ("generate_music", {"duration": 2.5}, "Composing 2.5 s of music"),
        ("generate_music", {}, "Composing music"),
        ("generate_sound_effect", {"duration": 3}, "Generating a 3 s sound effect"),
        (
            "generate_sound_effect",
            {"prompt": "door"},
            "Generating a sound effect: door",
        ),
        (
            "list_audio_generation_models",
            {},
            "Checking which audio models are downloaded",
        ),
    ],
)
def test_audio_narration_says_what_is_being_made(tool, args, expected):
    assert derive_narration(tool, args) == expected


@pytest.mark.parametrize("bogus", [0, -4, float("nan"), float("inf"), 1e9, True, "12"])
def test_audio_narration_drops_a_bogus_duration(bogus):
    assert derive_narration("generate_music", {"duration": bogus}) == "Composing music"


def test_audio_narration_clips_a_long_prompt_to_one_line():
    line = derive_narration("generate_music", {"prompt": "piano\n" * 200})
    assert "\n" not in line and len(line) < 120


def test_relay_enriches_bare_remember_narration_with_fact():
    from gaia.ui.sidecar import relay
    from gaia.ui.sidecar.profiles import GAIA_PROFILE

    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "tool_call",
            "tool": "remember",
            "args": {"fact": "User prefers tea", "category": "preference"},
            "narration": "Saving to memory",
        },
        GAIA_PROFILE,
    )
    events = _drain(handler)
    assert events[0]["narration"] == "Saving to memory: User prefers tea"
    assert events[1]["narration"] == "Saving to memory: User prefers tea"


def test_relay_keeps_custom_sidecar_narration_verbatim():
    from gaia.ui.sidecar import relay
    from gaia.ui.sidecar.profiles import GAIA_PROFILE

    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "tool_call",
            "tool": "remember",
            "args": {"fact": "User prefers tea"},
            "narration": "Custom memory label",
        },
        GAIA_PROFILE,
    )
    events = _drain(handler)
    assert events[0]["narration"] == "Custom memory label"


def test_relay_does_not_rewrite_bare_narration_for_non_memory_tools():
    from gaia.ui.sidecar import relay
    from gaia.ui.sidecar.profiles import GAIA_PROFILE

    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "tool_call",
            "tool": "read_file",
            "args": {"file_path": "/secret/path.txt"},
            "narration": "Reading file",
        },
        GAIA_PROFILE,
    )
    events = _drain(handler)
    assert events[0]["narration"] == "Reading file"


def test_relay_strips_uuid_from_sidecar_forget_narration():
    from gaia.ui.sidecar import relay
    from gaia.ui.sidecar.profiles import GAIA_PROFILE

    handler = SSEOutputHandler()
    uid = "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2"
    relay._dispatch_one(
        handler,
        {
            "type": "tool_call",
            "tool": "forget",
            "args": {"knowledge_id": uid},
            "narration": f"Deleting from memory: {uid}",
        },
        GAIA_PROFILE,
    )
    events = _drain(handler)
    assert events[0]["narration"] == "Deleting from memory"


def test_relay_hides_gaiacpp_memory_id_from_forget_narration():
    from gaia.ui.sidecar import relay
    from gaia.ui.sidecar.profiles import GAIA_PROFILE

    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {"type": "tool_call", "tool": "forget", "args": {"id": "mc46ac16e8fd97649"}},
        GAIA_PROFILE,
    )
    events = _drain(handler)
    assert events[0]["narration"] == "Deleting from memory"


def test_relay_masks_sensitive_memory_in_narration_args_and_result():
    from gaia.ui.sidecar import relay
    from gaia.ui.sidecar.profiles import GAIA_PROFILE

    handler = SSEOutputHandler()
    secret_text = "My private medical note"
    relay._dispatch_one(
        handler,
        {
            "type": "tool_call",
            "tool": "remember",
            "args": {"fact": secret_text, "sensitive": "true"},
            "narration": f"Saving to memory: {secret_text}",
        },
        GAIA_PROFILE,
    )
    relay._dispatch_one(
        handler,
        {
            "type": "tool_result",
            "tool": "remember",
            "data": {
                "status": "stored",
                "knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2",
                "message": f"Remembered: {secret_text}",
            },
        },
        GAIA_PROFILE,
    )
    events = _drain(handler)
    start, args_ev = events[0], events[1]
    result_ev = [e for e in events if e["type"] == "tool_result"][0]
    assert start["narration"] == "Saving to memory"
    assert args_ev["narration"] == "Saving to memory"
    assert args_ev["args"]["fact"] == "[private]"
    assert secret_text not in args_ev["detail"]
    assert secret_text not in result_ev["summary"]
    assert secret_text not in str(result_ev["data"])


def test_sse_handler_masks_sensitive_memory_in_args_and_result():
    handler = SSEOutputHandler()
    secret_text = "My private medical note"
    handler.print_tool_usage("remember")
    handler.pretty_print_json(
        {"fact": secret_text, "sensitive": "true"}, title="Arguments"
    )
    handler.pretty_print_json(
        {
            "status": "stored",
            "knowledge_id": "6f5bbb83-39c9-4a2b-9b50-0c0260616bd2",
            "message": f"Remembered: {secret_text}",
        },
        title="Result",
    )
    handler.print_tool_complete()
    events = _drain(handler)
    args_ev = [e for e in events if e["type"] == "tool_args"][0]
    result_ev = [e for e in events if e["type"] == "tool_result"][0]
    assert args_ev["narration"] == "Saving to memory"
    assert args_ev["args"]["fact"] == "[private]"
    assert secret_text not in args_ev["detail"]
    assert secret_text not in result_ev["summary"]


@pytest.mark.parametrize(
    "secret",
    ["ghp_" + "c" * 36, "Tr0ub4dor&3"],
)
def test_refused_credential_never_reaches_memory_events(secret):
    from gaia.ui.sidecar import relay
    from gaia.ui.sidecar.profiles import GAIA_PROFILE

    fact = f"my password is {secret}"
    refusal = {"status": "skipped", "message": "Not stored - looks like a credential."}

    handler = SSEOutputHandler()
    handler.print_tool_usage("remember")
    handler.pretty_print_json({"fact": fact}, title="Arguments")
    handler.pretty_print_json(refusal, title="Result")
    handler.print_tool_complete()
    in_process = _drain(handler)

    handler = SSEOutputHandler()
    for event in (
        {
            "type": "tool_call",
            "tool": "remember",
            "args": {"fact": fact},
            "narration": f"Saving to memory: {fact}",
        },
        {"type": "tool_result", "tool": "remember", "data": refusal},
    ):
        relay._dispatch_one(handler, event, GAIA_PROFILE)
    relayed = _drain(handler)

    for events in (in_process, relayed):
        assert events and secret not in json.dumps(events, default=str)


def test_public_memory_update_still_shows_its_content_in_args():
    handler = SSEOutputHandler()
    handler.print_tool_usage("update_memory")
    handler.pretty_print_json(
        {"knowledge_id": "k1", "content": "Prefers tea", "sensitive": "false"},
        title="Arguments",
    )
    args_ev = [e for e in _drain(handler) if e["type"] == "tool_args"][0]
    assert args_ev["args"]["content"] == "Prefers tea"
    assert args_ev["narration"] == "Updating memory: Prefers tea"


def test_a_refused_memory_save_is_recorded_as_skipped_not_failed():
    from gaia.ui._chat_helpers import _skipped

    assert _skipped({"type": "tool_result", "status": "skipped"})
    assert _skipped({"type": "tool_result", "data": {"status": "skipped"}})
    assert not _skipped({"type": "tool_result", "status": "stored"})
