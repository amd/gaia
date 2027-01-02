# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp's tool calls reach the Agent UI worded like the Python agent's.

gaiacpp names its tools ``bash_execute`` / ``file_edit`` and sends its own
argument names, while every card and label in the Agent UI is keyed on the
flagship's. The events below are the shapes gaiacpp's sidecar really sends.
"""

import json
from pathlib import Path

import pytest

import gaia.ui.sidecar.relay as relay_module
from gaia.ui.sidecar.native_tools import (
    NATIVE_MUTATING_TOOLS,
    NATIVE_TOOL_LABELS,
    NATIVE_TOOL_NAMES,
    as_flagship_call,
    native_result_summary,
    skill_tool_call,
)
from gaia.ui.sidecar.profiles import GAIA_PROFILE
from gaia.ui.turn_summary import TurnLedger

_FIXTURE = Path(__file__).resolve().parents[3] / "fixtures" / "gaiacpp_tools.json"


class _Handler:
    confirm_timeout_seconds = None

    def __init__(self):
        self.events = []
        self.started = []
        self.turn_ledger = TurnLedger()

    def _emit(self, event):
        self.events.append(event)

    def set_relay_question(self, request_id):
        pass

    def set_relay_confirmation(self, *args):
        pass

    def record_tool_started(self, tool):
        self.started.append(tool)
        self.turn_ledger.tool_started(tool)

    def record_tool_args(self, args):
        self.turn_ledger.tool_args(args)

    def record_tool_result(self, data, success):
        self.turn_ledger.tool_result(data, success)


def _relay(*events):
    handler = _Handler()
    for event in events:
        relay_module._dispatch_one(
            handler,
            event,
            GAIA_PROFILE,
            answers_confirmations=True,
            offers_always=True,
        )
    return handler


def test_only_a_matching_successful_skill_save_reaches_outputs(tmp_path):
    target = str(tmp_path / "Board report.xlsx")
    original = str(tmp_path / "source.xlsx")
    name = "report-from-sources/chart_into_workbook"
    start = {
        "type": "tool_call",
        "tool": "run_skill_tool",
        "args": {
            "skill": "report-from-sources",
            "tool": "chart_into_workbook",
            "arguments": {"path": original},
        },
    }
    saved = {
        "type": "status",
        "phase": "skill_files",
        "skill_tool": name,
        "saved_files": [target, None, "relative.xlsx", target + "\x00", target],
    }
    data = {
        "skill_tool": name,
        "status": "success",
        "result": {"path": original, "saved_files": [original]},
    }
    end = {"type": "tool_result", "tool": "run_skill_tool", "data": data}
    handler = _relay(start, saved, end)
    assert handler.turn_ledger.has_file_results()
    assert handler.turn_ledger.written_files() == [target]
    assert handler.events == _relay(start, end).events  # No extra chat activity.
    for events in [
        (start, end),
        (start, saved),
        (start, saved, start, end),
        (start, dict(saved, skill_tool="different"), end),
        (start, saved, dict(end, tool="different")),
        (start, saved, dict(end, data=dict(data, skill_tool="different"))),
        (start, saved, dict(end, data=dict(data, status="denied")), start, end),
        (start, saved, dict(end, data=dict(data, acted=False))),
        (start, saved, dict(end, data=dict(data, uncertain=True))),
    ]:
        assert not _relay(*events).turn_ledger.written_files()


def test_a_skill_tool_reads_as_itself_not_as_its_runner():
    args = {
        "skill": "send-email",
        "tool": "create_draft",
        "arguments": {"to": "sam@example.com"},
    }
    handler = _relay(
        {
            "type": "tool_call",
            "run_id": "r1",
            "tool": "run_skill_tool",
            "args": args,
            "narration": "Running create_draft from send-email",
        },
        {
            "type": "tool_result",
            "run_id": "r1",
            "tool": "run_skill_tool",
            "data": {"status": "success", "result": {}},
        },
    )
    start = next(e for e in handler.events if e["type"] == "tool_start")
    result = next(e for e in handler.events if e["type"] == "tool_result")
    assert start["tool"] == result["tool"] == "send-email/create_draft"
    # The wording nameOnlyNarration (AgentActivity.tsx) swaps for the tool's label.
    assert start["narration"] == "Running send email/create draft"
    shown = next(e for e in handler.events if e["type"] == "tool_args")
    assert shown["args"] == {"to": "sam@example.com"}
    for bad in ({}, {"skill": "x"}, {"skill": 1, "tool": "y"}, None):
        assert skill_tool_call("run_skill_tool", bad)[0] == "run_skill_tool"


def test_a_held_back_tool_reads_as_itself_not_as_its_wrapper():
    args = {"name": "create_automation", "arguments": {"name": "Call dentist"}}
    handler = _relay(
        {"type": "tool_call", "run_id": "r1", "tool": "call_tool", "args": args},
        {
            "type": "tool_result",
            "run_id": "r1",
            "tool": "call_tool",
            "data": {"message": "Reminder set for tomorrow at 9:00"},
        },
    )
    start = next(e for e in handler.events if e["type"] == "tool_start")
    result = next(e for e in handler.events if e["type"] == "tool_result")
    assert start["tool"] == result["tool"] == "create_automation"
    assert handler.started == ["create_automation"]
    assert result["summary"] == "Reminder set for tomorrow at 9:00"
    # Its result is worded as if gaiacpp had run it directly.
    offline = {"error": "Offline: didn't run web_fetch"}
    call = {"name": "web_fetch", "arguments": {"url": "https://example.com"}}
    handler = _relay(
        {"type": "tool_call", "run_id": "r1", "tool": "call_tool", "args": call},
        {
            "type": "tool_result",
            "run_id": "r1",
            "tool": "call_tool",
            "data": offline,
        },
    )
    result = next(e for e in handler.events if e["type"] == "tool_result")
    assert result["summary"] == native_result_summary("web_fetch", offline)
    # A name gaiacpp words differently, and wrappers that name no tool.
    inner = {"name": "file_read", "arguments": {"path": "a.txt"}}
    assert as_flagship_call("call_tool", inner) == ("read_file", {"file_path": "a.txt"})
    for bad in ({}, {"name": 3}, {"name": "call_tool", "arguments": args}, None):
        assert as_flagship_call("call_tool", bad)[0] == "call_tool"


@pytest.mark.parametrize("tool", ["load_skill", "some_new_tool"])
def test_a_result_of_bare_fields_shows_the_agents_own_line(tool):
    reply = {"name": "data-explore", "instructions": "# Data Explore"}
    for data in (reply, {"status": "success", **reply}):
        event = {"type": "tool_result", "run_id": "r1", "tool": tool, "data": data}
        for preview, shown in (
            ("Loaded the skill", "Loaded the skill"),
            ("", "Ran "),
            (" Done ", "Ran "),
            ("success", "Ran "),
        ):
            handler = _relay({**event, "preview": preview})
            [result] = [e for e in handler.events if e["type"] == "tool_result"]
            assert result["summary"].startswith(shown)
            assert "Data Explore" not in result["summary"]
            assert "instructions" not in result["summary"]


def test_recall_does_not_hide_the_withheld_count_behind_the_visible_count():
    event = {
        "type": "tool_result",
        "run_id": "r1",
        "tool": "recall",
        "data": {
            "status": "success",
            "memories": [{"id": "9f"}],
            "sensitive_withheld": 2,
        },
        "preview": "1 memory, 2 private memories not shown",
    }
    result = _relay(event).events[-1]
    assert result["summary"] == event["preview"]


def test_a_private_memorys_result_line_is_never_relayed():
    args = {"fact": "a secret", "sensitive": True}
    call = {"type": "tool_call", "run_id": "r1", "tool": "remember", "args": args}
    result = {"type": "tool_result", "run_id": "r1", "tool": "remember"}
    result.update(data={"status": "success", "id": "9f"}, preview="Saved: a secret")
    assert "a secret" not in str(_relay(call, result).events[-1])


def _prompt(action, args, summary=None, **extra):
    return {
        "type": "needs_confirmation",
        "run_id": "r1",
        "action": action,
        "summary": summary or f"Use {action}",
        "confirm_id": "c1",
        "risk": "write",
        "tool_label": action,
        "args": args,
        **extra,
    }


class TestApprovalCards:
    @pytest.mark.parametrize(
        "tool", ["list_inbox", "query_data", "bookmark", "run_skill_tool"]
    )
    def test_the_engine_says_which_calls_need_a_person(self, tool):
        """No name list here: the same tool can read or change."""
        [asked] = _relay(_prompt(tool, {}, needs_person=True)).events
        assert asked["needs_person"] is True
        [plain] = _relay(_prompt(tool, {})).events
        assert "needs_person" not in plain

    def test_a_saved_clipboard_yes_still_answers_the_native_card(
        self, tmp_path, monkeypatch, listed
    ):
        from gaia.agents.base.tool_grants import grant_scope
        from gaia.ui import saved_grants

        monkeypatch.setenv(saved_grants.STORE_ENV, str(tmp_path / "always_allow.json"))
        answered = []
        monkeypatch.setattr(
            _Handler,
            "allow_relay_without_asking",
            lambda self, confirm_id: answered.append(confirm_id) or True,
            raising=False,
        )
        assert set(listed["always_words"]) == {
            "read_clipboard",
            "write_clipboard",
            "list_windows",
            "notify_desktop",
        }
        for tool, words in listed["always_words"].items():
            # What the Python agent called it when it was saved.
            assert grant_scope(tool, {}).label == words
            saved_grants.save(tool, words, words)
            assert not _relay(_prompt(tool, {}, always_scope=words)).events
        assert len(answered) == 4

    def test_a_shell_command_is_asked_as_a_command(self):
        [card] = _relay(
            _prompt(
                "bash_execute",
                {"command": "pytest -q"},
                summary="Run: pytest -q",
                risk="execute",
                always_scope="bash_execute:pytest",
                always_label="Run pytest commands",
            )
        ).events

        assert card["tool"] == "run_shell_command"
        assert card["tool_label"] == "Running a shell command"
        assert card["summary"] == "pytest -q"
        assert card["args"] == {"command": "pytest -q"}

    def test_an_edit_carries_its_before_and_after(self):
        [card] = _relay(
            _prompt(
                "file_edit",
                {
                    "path": "proj/inventory.py",
                    "old_string": "count = 1",
                    "new_string": "count = 2",
                },
            )
        ).events

        assert card["tool"] == "edit_file"
        assert card["tool_label"] == "Editing file"
        assert card["args"] == {
            "file_path": "proj/inventory.py",
            "old_content": "count = 1",
            "new_content": "count = 2",
        }
        assert "file_edit" not in json.dumps(card)

    def test_skill_review_preserves_the_complete_before_and_after(self):
        note = (
            "Replace "
            + "old instruction " * 200
            + "with "
            + "new instruction " * 100
            + "last step?"
        )
        [card] = _relay(
            _prompt(
                "review_skill_suggestion",
                {"id": "delta"},
                summary=note,
                needs_person=True,
            )
        ).events
        assert card["summary"] == note
        assert card["needs_person"] is True
        assert "always_scope" not in card

    def test_export_approval_keeps_source_and_overwrite_notice(self):
        note = "Save all indexed text from sales.pdf to copy.md? This replaces any existing destination file."
        [card] = _relay(
            _prompt(
                "file_write",
                {"path": "copy.md", "from_document": "sales.pdf"},
                summary=note,
                needs_person=True,
                prompt_context={"risk_note": note},
            )
        ).events
        assert card["tool"] == "write_file"
        assert card["args"]["file_path"] == "copy.md"
        assert card["args"]["_risk_note"] == note
        assert card["needs_person"] is True
        assert "always_scope" not in card

    def test_watching_a_folder_requires_a_person_and_explains_future_access(self):
        note = "New and changed files in this folder and its subfolders will be indexed before each turn."
        [card] = _relay(
            _prompt(
                "add_watch_directory",
                {"directory": "/reports", "path": "/reports"},
                needs_person=True,
                prompt_context={"risk_note": note},
            )
        ).events
        assert card["tool"] == "add_watch_directory"
        assert card["args"]["path"] == "/reports"
        assert card["args"]["_risk_note"] == note
        assert card["needs_person"] is True
        assert "always_scope" not in card

    def test_a_write_carries_what_will_be_saved(self):
        [card] = _relay(
            _prompt("file_write", {"path": "notes.md", "content": "hello\n"})
        ).events

        assert card["tool"] == "write_file"
        assert card["tool_label"] == "Writing file"
        assert card["args"] == {"file_path": "notes.md", "content": "hello\n"}
        assert card["summary"] == "Writing file?"

    def test_the_answer_still_reaches_the_tool_that_asked(self):
        """The sidecar matches a decision and a grant on its own values."""
        [card] = _relay(
            _prompt(
                "bash_execute",
                {"command": "git status"},
                summary="Run: git status",
                always_scope="bash_execute:git status",
                always_label="Run git status commands",
            )
        ).events

        assert card["confirm_id"] == "c1"
        assert card["always_scope"] == "bash_execute:git status"
        assert card["always_label"] == "Run git status commands"

    def test_the_python_agents_own_prompt_is_left_alone(self):
        event = _prompt(
            "write_file",
            {"file_path": "notes.md", "content": "hello\n"},
            summary="Write notes.md?",
        )
        event["tool_label"] = "Writing file"
        [card] = _relay(event).events

        assert card["tool"] == "write_file"
        assert card["summary"] == "Write notes.md?"
        assert card["args"] == {"file_path": "notes.md", "content": "hello\n"}


class TestActivityLines:
    def test_workspace_edit_is_not_reported_as_full_access(self):
        handler = _relay(
            {
                "type": "status",
                "level": "warning",
                "message": "Workspace access is on.",
                "auto_approved": {
                    "mode": "workspace_access",
                    "action": "file_write",
                    "args": {"path": "note.txt"},
                },
            }
        )
        event = handler.events[0]
        assert event["auto_approved"]["mode"] == "workspace_access"
        assert "Workspace" in event["message"] and "Full access" not in event["message"]

    def test_an_edit_step_reads_like_the_python_agents(self):
        handler = _relay(
            {
                "type": "tool_call",
                "tool": "file_edit",
                "args": {
                    "path": "proj/inventory.py",
                    "old_string": "count = 1",
                    "new_string": "count = 2",
                },
            },
            {
                "type": "tool_result",
                "tool": "file_edit",
                "data": {
                    "success": True,
                    "path": "proj/inventory.py",
                    "replacements": 1,
                    "content_hash": "9f2c1a7e",
                },
            },
        )
        start, args, marker, result = handler.events

        assert start["tool"] == args["tool"] == result["tool"] == "edit_file"
        assert start["detail"] == "Editing file"
        assert start["narration"] == "Editing file: proj/inventory.py"
        assert args["args"]["old_content"] == "count = 1"
        assert marker["type"] == "status" and "edit_file" in marker["message"]
        assert result["summary"] == "Changed 1 place in inventory.py"
        assert handler.started == ["edit_file"]

    def test_a_command_step_shows_the_command_and_its_output(self):
        handler = _relay(
            {
                "type": "tool_call",
                "tool": "bash_execute",
                "args": {"command": "pytest -q"},
            },
            {
                "type": "tool_result",
                "tool": "bash_execute",
                "data": {
                    "stdout": "3 passed\n",
                    "stderr": "",
                    "exit_code": 0,
                    "timed_out": False,
                    "cwd": "C:/work",
                },
            },
        )

        assert handler.events[0]["tool"] == "run_shell_command"
        assert handler.events[0]["narration"] == "Running tests"
        assert handler.events[-1]["summary"] == "3 passed"
        assert handler.events[-1]["success"] is True

    @pytest.mark.parametrize(
        "data,summary",
        [
            (
                {
                    "stdout": "",
                    "stderr": "ls: missing: No such file or directory",
                    "exit_code": 1,
                    "timed_out": False,
                    "cwd": "/tmp",
                },
                "Command failed (exit 1): ls: missing: No such file or directory",
            ),
            (
                {
                    "stdout": "",
                    "stderr": "",
                    "exit_code": 0,
                    "timed_out": True,
                    "cwd": "/tmp",
                },
                "Command timed out",
            ),
            (
                {
                    "stdout": "",
                    "stderr": "",
                    "exit_code": 0,
                    "timed_out": False,
                    "cancelled": True,
                    "cwd": "/tmp",
                },
                "Command stopped",
            ),
        ],
    )
    def test_a_failed_command_step_is_marked_unsuccessful(self, data, summary):
        handler = _relay(
            {
                "type": "tool_call",
                "tool": "bash_execute",
                "args": {"command": "ls missing"},
            },
            {
                "type": "tool_result",
                "tool": "bash_execute",
                "data": data,
            },
        )
        result = handler.events[-1]
        assert result["success"] is False
        assert result["summary"] == summary

    def test_a_search_with_no_match_is_an_answer_not_a_failure(self):
        handler = _relay(
            {
                "type": "tool_call",
                "tool": "bash_execute",
                "args": {"command": "grep foo ."},
            },
            {
                "type": "tool_result",
                "tool": "bash_execute",
                "data": {
                    "stdout": "",
                    "stderr": "",
                    "exit_code": 1,
                    "expected_exit": "grep exits 1 when nothing matches",
                    "timed_out": False,
                    "cwd": "/tmp",
                },
            },
        )

        result = handler.events[-1]
        assert result["success"] is True
        assert result["summary"] == "grep exits 1 when nothing matches (exit 1)"

    def test_a_command_step_keeps_the_whole_command_and_all_its_output(self):
        """The step's one-line detail and five-line summary are not the record."""
        command = "cd /work/repo && " + " && ".join(
            f"python3 -m pytest tests/test_{i}.py -x" for i in range(12)
        )
        stdout = "\n".join(f"line {i}" for i in range(40)) + "\n"
        handler = _relay(
            {"type": "tool_call", "tool": "bash_execute", "args": {"command": command}},
            {
                "type": "tool_result",
                "tool": "bash_execute",
                "data": {
                    "stdout": stdout,
                    "stderr": "warning: slow\n",
                    "exit_code": 3,
                    "timed_out": False,
                    "cwd": "/work/repo",
                },
            },
        )

        assert len(command) > 150
        assert handler.events[-1]["command_output"] == {
            "command": command,
            "stdout": stdout,
            "stderr": "warning: slow\n",
            "return_code": 3,
            "cwd": "/work/repo",
        }

    def test_another_tools_result_carries_no_command_output(self):
        handler = _relay(
            {"type": "tool_call", "tool": "file_read", "args": {"path": "a.py"}},
            {
                "type": "tool_result",
                "tool": "file_read",
                "data": {"path": "a.py", "lines": 3, "content": "x"},
            },
        )

        assert "command_output" not in handler.events[-1]

    def test_a_search_result_is_named_as_its_call_was(self):
        handler = _relay(
            {
                "type": "tool_call",
                "tool": "file_search",
                "args": {"pattern": "*.py", "path": "proj", "content_pattern": "TODO"},
            },
            {
                "type": "tool_result",
                "tool": "file_search",
                "data": {"matches": [{"path": "a.py"}], "total": 1},
            },
        )

        assert handler.events[1]["args"] == {
            "directory": "proj",
            "pattern": "TODO",
            "file_pattern": "*.py",
        }
        assert [e["tool"] for e in handler.events] == ["search_file_content"] * 3
        assert handler.events[-1]["summary"] == "Found 1 match"

    def test_what_uses_the_disk_is_summed_up_in_words(self):
        data = {"largest_folders": [], "files": 1200, "size": "3.1 GB"}
        for incomplete, tail in ((False, ""), (True, " so far")):
            handler = _relay(
                {"type": "tool_call", "tool": "file_search", "args": {"largest": True}},
                {
                    "type": "tool_result",
                    "tool": "file_search",
                    "data": {**data, "incomplete": True} if incomplete else data,
                },
            )
            assert (
                handler.events[-1]["summary"] == f"Added up 1,200 files: 3.1 GB{tail}"
            )

    def test_a_tool_with_no_python_twin_still_reads_in_words(self):
        handler = _relay({"type": "tool_call", "tool": "git_status", "args": {}})

        assert handler.events[0]["detail"] == "Checking git status"
        assert handler.events[0]["narration"] == "Checking git status"

    @pytest.mark.parametrize("status", ["denied", "error"])
    def test_a_denied_gaiacpp_call_is_normalized_without_raw_tool_name(self, status):
        handler = _relay(
            {
                "type": "tool_call",
                "tool": "bash_execute",
                "args": {"command": "touch declined_demo.txt"},
            },
            {
                "type": "tool_result",
                "tool": "bash_execute",
                "data": {
                    "status": status,
                    "error": "Tool 'bash_execute' execution denied by user",
                },
            },
        )
        result = handler.events[-1]
        assert result["tool"] == "run_shell_command"
        assert result["data"]["status"] == "denied"
        assert result["summary"] == "Declined by user"
        assert "bash_execute" not in result["summary"]

    @pytest.mark.parametrize(
        "tool", ["bash_execute", "remember", "install_cli", "mcp_notes_add"]
    )
    def test_the_users_no_reads_the_same_for_every_gaiacpp_tool(self, tool):
        """The refusal as gaiacpp's tool registry words it, for the model to read."""
        handler = _relay(
            {"type": "tool_call", "tool": tool, "args": {}},
            {
                "type": "tool_result",
                "tool": tool,
                "data": {
                    "status": "denied",
                    "error": "This action was declined by the user, so it did not run.",
                    "hint": "Do not try it again another way.",
                },
            },
        )
        result = handler.events[-1]
        assert result["success"] is False
        assert result["data"]["status"] == "denied"
        assert result["summary"] == "Declined by user"

    @pytest.mark.parametrize(
        "why", [{"timed_out": True}, {"denied_by": "policy"}], ids=["timeout", "policy"]
    )
    @pytest.mark.parametrize("tool", ["bash_execute", "remember"])
    def test_a_refusal_nobody_made_is_not_called_the_users_no(self, tool, why):
        handler = _relay(
            {"type": "tool_call", "tool": tool, "args": {}},
            {
                "type": "tool_result",
                "tool": tool,
                "data": {"status": "denied", "error": "Not run.", **why},
            },
        )
        assert "Declined by user" not in handler.events[-1]["summary"]

    def test_a_gaiacpp_call_whose_prompt_nobody_answered_is_a_timeout(self):
        """The result as gaiacpp's tool registry sends it: an error, not a denial."""
        from gaia.ui._chat_helpers import _denial

        handler = _relay(
            {
                "type": "tool_call",
                "tool": "file_write",
                "args": {"path": "tip.py", "content": "x"},
            },
            {
                "type": "tool_result",
                "tool": "file_write",
                "data": {
                    "status": "error",
                    "not_executed": True,
                    "error": "Tool 'file_write' was not run: it needs approval "
                    "and nobody could give it.",
                },
            },
        )
        result = handler.events[-1]
        assert result["success"] is False
        assert _denial(result) == "timedOut"
        assert result["summary"] == "Timed out with no answer. Nothing ran."

    def test_a_gaiacpp_call_that_ran_and_failed_stays_a_failure(self):
        from gaia.ui._chat_helpers import _denial

        handler = _relay(
            {"type": "tool_call", "tool": "file_write", "args": {"path": "tip.py"}},
            {
                "type": "tool_result",
                "tool": "file_write",
                "data": {"status": "error", "error": "Disk full"},
            },
        )
        assert _denial(handler.events[-1]) is None

    def test_a_keyed_warning_keeps_its_level_key_and_params(self):
        wire = _FIXTURE.parent / "stdio" / "gaia_stdio_wire.json"
        sent = json.loads(wire.read_text(encoding="utf-8"))["samples"]["keyed_warning"]
        shown = _relay(sent).events[-1]
        assert shown["status"] == "warning"
        assert {k: shown[k] for k in ("message", "key", "params")} == {
            k: sent[k] for k in ("message", "key", "params")
        }

    def test_an_already_declined_gaiacpp_call_stays_denied_without_raw_tool_name(self):
        handler = _relay(
            {
                "type": "tool_call",
                "tool": "file_write",
                "args": {"path": "declined_demo.txt", "content": "x"},
            },
            {
                "type": "tool_result",
                "tool": "file_write",
                "data": {
                    "status": "denied",
                    "not_executed": True,
                    "already_declined": True,
                    "error": "Not run, and not put to the user again",
                },
            },
        )
        result = handler.events[-1]
        assert result["tool"] == "write_file"
        assert result["data"]["status"] == "denied"
        assert result["summary"] == "Not run (declined earlier)"
        assert "file_write" not in result["summary"]

    def test_a_call_gaiacpp_redirected_itself_is_not_reported_as_the_users_no(self):
        handler = _relay(
            {
                "type": "tool_call",
                "tool": "bash_execute",
                "args": {
                    "command": "python -c \"import pandas; pandas.read_csv('a.csv')\""
                },
            },
            {
                "type": "tool_result",
                "tool": "bash_execute",
                "data": {
                    "status": "denied",
                    "declined_by": "agent",
                    "error": "a.csv has not been read yet: read it with file_read first.",
                    "executed": False,
                },
            },
        )
        result = handler.events[-1]
        assert result["data"]["status"] == "denied"
        assert result["summary"] == "Not run: GAIA took another route"
        assert "user" not in result["summary"].lower()


@pytest.mark.parametrize(
    "tool,data,summary",
    [
        (
            "file_write",
            {"success": True, "path": "C:\\w\\notes.md", "bytes_written": 1234},
            "Saved notes.md (1,234 bytes)",
        ),
        (
            "file_read",
            {"content": "a\nb\n", "lines": 2, "path": "a/b.txt", "truncated": True},
            "Read 2 lines from b.txt, shortened",
        ),
        (
            "bash_execute",
            {"stdout": "", "stderr": "boom", "exit_code": 2, "timed_out": False},
            "Command failed (exit 2): boom",
        ),
        (
            "bash_execute",
            {"stdout": "", "stderr": "", "exit_code": 0, "timed_out": False},
            "Command completed (no output)",
        ),
        (
            "web_fetch",
            {"status": "success", "url": "http://x", "text": "…", "total_chars": 5000},
            "Read 5,000 characters from the page",
        ),
        (
            "web_search",
            {
                "status": "success",
                "query": "amd gaia",
                "results": [
                    {
                        "title": "GAIA",
                        "url": "https://amd-gaia.ai",
                        "snippet": "Local AI",
                    },
                    {
                        "title": "Repo",
                        "url": "https://github.com/amd/gaia",
                        "snippet": "Code",
                    },
                ],
            },
            "Found 2 results",
        ),
        (
            "web_search",
            {"status": "success", "query": "zzznomatch", "results": []},
            "No results found",
        ),
    ],
)
def test_a_finished_step_reads_in_plain_words(tool, data, summary):
    assert native_result_summary(tool, data) == summary


def test_a_failed_step_keeps_the_tools_own_sentence():
    data = {"error": "old_string not found in file: a.py", "replacements": 0}
    assert native_result_summary("file_edit", data) is None


def test_a_failed_web_fetch_uses_plain_error_without_status_prefix():
    data = {
        "status": "error",
        "url": "https://nonexistent.invalid/demo",
        "error": "Could not look up nonexistent.invalid. Check the host name and network connection.",
    }
    assert (
        native_result_summary("web_fetch", data)
        == "Could not look up nonexistent.invalid. Check the host name and network connection."
    )


def test_a_failed_web_fetch_preserves_http_status_when_missing_from_text():
    data = {
        "status": "error",
        "url": "https://example.com/private",
        "http_status": 403,
        "error": "Forbidden",
    }
    assert native_result_summary("web_fetch", data) == "HTTP 403: Forbidden"


@pytest.fixture(scope="module")
def listed():
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


class TestEveryGaiacppToolHasWords:
    """The list cpp/tests holds gaiacpp's registry to, against the labels here."""

    def test_every_tool_has_a_label(self, listed):
        unlabeled = [
            tool
            for tool in listed["tools"]
            if as_flagship_call(tool, None)[0] not in GAIA_PROFILE.tool_labels
            and tool not in NATIVE_TOOL_LABELS
        ]
        assert not unlabeled, f"gaiacpp tools with no label: {unlabeled}"

    def test_every_gated_tool_is_marked_as_a_change_or_a_read(self, listed):
        """A gated call writes or runs something, except those that only read."""
        # Opening a page in the browser is an action, but it changes nothing of the user's.
        reads = set(listed["reads"]) | {"open_url"}
        unmarked = [
            tool
            for tool in listed["gated"]
            if tool not in reads
            and tool not in NATIVE_MUTATING_TOOLS
            and as_flagship_call(tool, None)[0] not in GAIA_PROFILE.mutating_tools
        ]
        assert not unmarked, f"gated gaiacpp tools not marked as changes: {unmarked}"

    def test_no_translated_name_is_a_python_tool(self):
        """A name both agents use must not be rewritten under the Python one."""
        assert not NATIVE_TOOL_NAMES & set(GAIA_PROFILE.tool_labels)


def test_only_gaiacpps_search_code_is_read_as_the_code_index():
    """The Python agent's own search_code takes a pattern and keeps its name."""
    assert as_flagship_call("search_code", {"query": "parse args"}) == (
        "search_code_index",
        {"query": "parse args"},
    )
    python_call = {"pattern": "TODO", "directory": "."}
    assert as_flagship_call("search_code", python_call) == ("search_code", python_call)


@pytest.mark.parametrize(
    "data,expected_success,expected_text",
    [
        (
            {
                "status": "error",
                "has_errors": True,
                "indexed": [],
                "failed": [
                    {
                        "document": "budget_sheet.xlsx",
                        "error": "Can't index budget_sheet.xlsx: Excel (.xlsx) files aren't supported.",
                    },
                    {
                        "document": "pitch_deck.pptx",
                        "error": "Can't index pitch_deck.pptx: PowerPoint (.pptx) files aren't supported.",
                    },
                ],
                "summary": (
                    "Couldn't index 2 documents:\n"
                    "- budget_sheet.xlsx: Excel (.xlsx) files aren't supported for automatic indexing.\n"
                    "- pitch_deck.pptx: PowerPoint (.pptx) files aren't supported for automatic indexing."
                ),
            },
            False,
            "pitch_deck.pptx",
        ),
        (
            {
                "status": "partial",
                "has_errors": True,
                "indexed": [{"document": "memo.txt", "chunks": 1}],
                "failed": [
                    {
                        "document": "budget_sheet.xlsx",
                        "error": "Can't index budget_sheet.xlsx: Excel (.xlsx) files aren't supported.",
                    }
                ],
                "summary": "Indexed memo.txt (1 passage); couldn't index budget_sheet.xlsx.",
            },
            False,
            "Indexed memo.txt",
        ),
        (
            {
                "status": "ok",
                "indexed": [{"document": "quarterly_report.pdf", "chunks": 2}],
                "failed": [],
                "summary": "Indexed quarterly_report.pdf (2 passages)",
            },
            True,
            "Indexed quarterly_report.pdf (2 passages)",
        ),
    ],
)
def test_relayed_index_documents_preserves_status_and_full_summary(
    data, expected_success, expected_text
):
    handler = _relay(
        {
            "type": "tool_call",
            "tool": "index_documents",
            "args": {"documents": ["budget_sheet.xlsx", "pitch_deck.pptx"]},
        },
        {
            "type": "tool_result",
            "tool": "index_documents",
            "data": data,
        },
    )
    result = handler.events[-1]
    assert result["type"] == "tool_result"
    assert result["tool"] == "index_documents"
    assert result["success"] is expected_success
    assert expected_text in result["summary"]
    assert result["summary"] == data["summary"]


@pytest.mark.parametrize(
    "mode, label",
    [("keyword", "word search only"), ("hybrid", "word and semantic search")],
)
def test_index_documents_shows_search_mode_for_indexed_files(mode, label):
    data = {
        "status": "ok",
        "indexed": [{"document": "memo.txt", "chunks": 1}],
        "summary": "Indexed memo.txt (1 passage)",
        "search_mode": mode,
    }
    event = {"type": "tool_result", "tool": "index_documents", "data": data}
    result = _relay(event).events[-1]
    assert result["summary"] == f"Indexed memo.txt (1 passage) ({label})"
    assert result["data"]["search_mode"] == mode
    data.update(status="error", indexed=[], summary="Could not read memo.txt")
    assert _relay(event).events[-1]["summary"] == "Could not read memo.txt"


def test_index_document_path_arg_is_mapped_to_file_path():
    assert as_flagship_call("index_document", {"path": "/docs/report.pdf"}) == (
        "index_document",
        {"file_path": "/docs/report.pdf"},
    )
    python_call = {"file_path": "/docs/report.pdf"}
    assert as_flagship_call("index_document", python_call) == (
        "index_document",
        python_call,
    )


@pytest.mark.parametrize("kind", ["calculator", "guide"])
def test_skill_tool_result_reaches_the_chat_as_a_card(kind):
    data = {"kind": kind, "title": "Sample"}
    handler = _relay(
        {"type": "tool_call", "tool": "run_skill_tool", "args": {}},
        {"type": "tool_result", "tool": "run_skill_tool", "render": kind, "data": data},
    )
    result = handler.events[-1]
    assert result["tool"] == "run_skill_tool"
    assert result["render"] == kind
    assert result["data"] == data


def test_relayed_generate_image_produces_inline_media_card_and_output(
    tmp_path, monkeypatch
):
    import gaia.config as gaia_config
    from gaia.ui.generated_media import media_card
    from gaia.ui.turn_summary import TurnLedger

    monkeypatch.setattr(gaia_config, "GAIA_CONFIG_DIR", tmp_path)
    out_dir = tmp_path / "cache" / "sd" / "images"
    out_dir.mkdir(parents=True)
    img = out_dir / "a_cat_SDXL-Turbo_20261128_120000_abcd1234.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    payload = {
        "status": "success",
        "image_path": str(img),
        "path": str(img),
        "file_path": str(img),
        "prompt": "a cat",
        "model": "SDXL-Turbo",
        "size": "512x512",
        "steps": 4,
        "display_message": f"Saved {img}",
    }
    handler = _relay(
        {"type": "tool_call", "tool": "generate_image", "args": {"prompt": "a cat"}},
        {"type": "tool_result", "tool": "generate_image", "data": payload},
    )
    result = handler.events[-1]
    assert result["tool"] == "generate_image"
    assert result["success"] is True

    card = media_card(result, {"prompt": "a cat"})
    assert card is not None
    assert card["render"] == "image"
    assert card["data"]["src"] == f"/api/media/image/{img.name}"
    assert card["data"]["path"] == str(img.resolve())
    assert card["data"]["caption"] == "a cat"

    ledger = TurnLedger()
    ledger.tool_started("generate_image")
    ledger.tool_args({"prompt": "a cat"})
    ledger.tool_result(payload, True)
    summary = ledger.summary(location=None)
    assert summary["outputs"] == [
        {"kind": "image", "name": img.name, "path": str(img), "detail": "a cat"}
    ]


@pytest.mark.parametrize("tool", ["edit_image", "upscale_image"])
def test_image_changes_show_write_status_preview_and_all_outputs(
    tmp_path, monkeypatch, tool
):
    import gaia.config as gaia_config
    from gaia.ui.generated_media import media_card
    from gaia.ui.turn_summary import TurnLedger

    monkeypatch.setattr(gaia_config, "GAIA_CONFIG_DIR", tmp_path)
    folder = tmp_path / "cache" / "sd" / "images"
    folder.mkdir(parents=True)
    paths = [folder / "one.png"]
    if tool == "edit_image":
        paths.append(folder / "two.png")
    for path in paths:
        path.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    args = {"image_path": "original.png"}
    payload = {
        "status": "success",
        "source_image": "original.png",
        "image_path": str(paths[0]),
        "image_paths": [str(p) for p in paths],
    }
    handler = _relay(
        {"type": "tool_call", "tool": tool, "args": args},
        {"type": "tool_result", "tool": tool, "data": payload},
    )
    assert any(
        event["type"] == "status" and tool in event["message"]
        for event in handler.events
    )
    card = media_card(handler.events[-1], args)
    assert card["data"]["path"] == str(paths[0].resolve())

    ledger = TurnLedger()
    ledger.tool_started(tool)
    ledger.tool_args(args)
    ledger.tool_result(payload, True)
    outputs = ledger.summary(location=None)["outputs"]
    assert [item["path"] for item in outputs] == [str(p) for p in paths]
    assert all(item["kind"] == "image" for item in outputs)


def test_generated_mesh_is_a_file_output_but_the_source_is_not(tmp_path):
    from gaia.ui.turn_summary import TurnLedger

    source = tmp_path / "source.png"
    target = tmp_path / "result.glb"
    source.write_bytes(b"input")
    target.write_bytes(b"glTF")
    tool = "generate_3d_model"
    args = {"image_path": str(source)}
    payload = {"status": "success", "model_path": str(target)}
    events = _relay(
        {"type": "tool_call", "tool": tool, "args": args},
        {"type": "tool_result", "tool": tool, "data": payload},
    ).events
    assert any(
        event["type"] == "status" and tool in event["message"] for event in events
    )

    ledger = TurnLedger()
    for result, success in (
        (dict(payload, status="error"), True),
        (dict(payload, model_path=str(source)), True),
        (dict(payload, model_path="result.glb"), True),
        (payload, False),
    ):
        ledger.tool_started(tool)
        ledger.tool_result(result, success)
    assert ledger.written_files() == []
    ledger.tool_started(tool)
    ledger.tool_result(payload, True)
    assert ledger.written_files() == [str(target)]
    summary = ledger.summary(location=None)
    assert [item["path"] for item in summary["files"]] == [str(target)]
    assert not summary["outputs"]


class TestDocumentDrafts:
    """The document pane fills from a ``file_write`` while gaiacpp's model writes it."""

    def test_a_file_being_written_reaches_the_ui_as_the_flagships_draft(self):
        events = _relay(
            {
                "type": "draft",
                "tool": "file_write",
                "text": "# Plan\n\nFir",
                "target": "/home/me/plan.md",
            }
        ).events

        assert events == [
            {
                "type": "draft",
                "tool": "write_file",
                "text": "# Plan\n\nFir",
                "target": "/home/me/plan.md",
            }
        ]

    def test_an_appending_draft_reaches_the_ui_marked_as_an_append(self):
        [draft] = _relay(
            {
                "type": "draft",
                "tool": "file_write",
                "text": "more lines",
                "target": "/home/me/plan.md",
                "append": True,
            }
        ).events

        assert draft == {
            "type": "draft",
            "tool": "write_file",
            "text": "more lines",
            "target": "/home/me/plan.md",
            "append": True,
        }

    def test_a_draft_with_no_file_yet_carries_no_target(self):
        [draft] = _relay(
            {"type": "draft", "tool": "file_write", "text": "# Plan"}
        ).events

        assert draft == {"type": "draft", "tool": "write_file", "text": "# Plan"}

    def test_the_draft_and_the_call_that_follows_name_the_same_tool(self):
        handler = _relay(
            {
                "type": "draft",
                "tool": "file_write",
                "text": "# Plan",
                "target": "/home/me/plan.md",
            },
            {
                "type": "tool_call",
                "tool": "file_write",
                "args": {"path": "/home/me/plan.md", "content": "# Plan\n"},
            },
        )

        draft, start, args = handler.events[:3]
        assert draft["tool"] == start["tool"] == args["tool"] == "write_file"
        assert args["args"]["file_path"] == draft["target"]


def test_web_search_relays_as_search_web_with_plain_summary_and_errors():
    handler = _relay(
        {
            "type": "tool_call",
            "tool": "web_search",
            "args": {"query": "amd gaia", "max_results": 5},
        },
        {
            "type": "tool_result",
            "tool": "web_search",
            "data": {
                "status": "success",
                "query": "amd gaia",
                "results": [
                    {
                        "title": "GAIA Docs",
                        "url": "https://amd-gaia.ai/docs",
                        "snippet": "Docs",
                    }
                ],
            },
        },
    )
    start, args, result = handler.events
    assert start["tool"] == args["tool"] == result["tool"] == "search_web"
    assert start["detail"] == "Searching the web"
    assert args["args"] == {"query": "amd gaia", "num_results": 5}
    assert result["summary"] == "Found 1 result"
    assert result["success"] is True

    err_data = {
        "status": "error",
        "query": "amd gaia",
        "http_status": 503,
        "error": (
            "DuckDuckGo turned the search away (HTTP 503), so no results were read."
        ),
    }
    assert native_result_summary("web_search", err_data) == err_data["error"]

    offline_data = {
        "status": "error",
        "executed": False,
        "error": (
            "The internet is off for this chat, so GAIA didn't run web_search. "
            "Turn the internet on to search the web."
        ),
    }
    offline_summary = native_result_summary("web_search", offline_data)
    assert "web_search" not in offline_summary
    assert "didn't search the web" in offline_summary


def test_browser_wait_for_login_relays_detail_and_bare_label():
    with_reason = _relay(
        {
            "type": "tool_call",
            "tool": "browser_wait_for_login",
            "args": {"reason": "Sign in to GitHub"},
        }
    )
    assert with_reason.events[0]["detail"] == "Waiting for sign-in in browser"
    assert (
        with_reason.events[0]["narration"]
        == "Waiting for sign-in in browser: Sign in to GitHub"
    )

    with_url = _relay(
        {
            "type": "tool_call",
            "tool": "browser_wait_for_login",
            "args": {
                "url": "https://github.com/login",
                "reason": "Sign in to GitHub",
            },
        }
    )
    assert (
        with_url.events[0]["narration"]
        == "Waiting for sign-in in browser: https://github.com/login"
    )

    bare = _relay(
        {
            "type": "tool_call",
            "tool": "browser_wait_for_login",
            "args": {},
        }
    )
    assert bare.events[0]["narration"] == "Waiting for sign-in in browser"


class TestStepList:
    """gaiacpp sends a multi-step ask's step list on a status line (#10965)."""

    def test_the_step_list_becomes_the_chats_plan(self):
        handler = _relay(
            {
                "type": "status",
                "message": "",
                "plan": {
                    "steps": [
                        {"description": "Gather prices"},
                        {"description": "Compare trends"},
                        {"tool": "file_read", "args": {"path": "notes.txt"}},
                    ],
                    "current_step": 1,
                },
            }
        )

        [plan] = handler.events
        assert plan["type"] == "plan"
        assert plan["steps"][:2] == ["Gather prices", "Compare trends"]
        assert len(plan["steps"]) == 3
        assert "file_read" not in plan["steps"][2]
        assert plan["step_narrations"] == plan["steps"]
        assert plan["current_step"] == 1
        assert plan["stage_statuses"] == ["completed", "in_progress", "pending"]

    def test_a_finished_step_list_ticks_every_stage(self):
        handler = _relay(
            {
                "type": "status",
                "message": "",
                "plan": {
                    "steps": [{"description": "Gather"}, {"description": "Compare"}],
                    "current_step": 2,
                },
            }
        )

        [plan] = handler.events
        assert plan["stage_statuses"] == ["completed", "completed"]

    def test_a_status_with_words_still_shows_them(self):
        handler = _relay(
            {
                "type": "status",
                "message": "Thinking",
                "plan": {"steps": [{"description": "Read"}], "current_step": 0},
            }
        )

        assert [e["type"] for e in handler.events] == ["plan", "status"]
        assert handler.events[1]["message"] == "Thinking"

    def test_a_plan_with_no_steps_shows_nothing(self):
        handler = _relay(
            {"type": "status", "message": "", "plan": {"steps": [], "current_step": 0}}
        )

        assert handler.events == []


def test_recording_progress_and_findings_survive_the_native_relay():
    stage = {
        "type": "status",
        "phase": "recording",
        "message": "Reading speech",
        "stage": 5,
        "state": 0,
        "percent": 50,
    }
    found = {
        "type": "status",
        "phase": "recording_found",
        "message": "Section 1 of 2",
        "section": 1,
        "sections": 2,
        "start": "00:00",
        "end": "04:32",
        "items": [{"title": "Action", "start": "00:20", "seconds": 20}],
    }
    event = dict(
        found, transcript="private", items=[dict(found["items"][0], text="private")]
    )
    assert _relay(stage, event).events == [stage, found]


@pytest.mark.parametrize(
    "bad",
    [
        {"phase": "recording", "state": 0, "stage": 6},
        {"phase": "recording", "state": 0, "stage": True},
        {"phase": "recording", "state": False, "stage": 1},
        {"phase": "recording", "state": 0, "stage": 1, "percent": True},
        {"phase": "recording", "state": 0, "stage": 1, "eta_seconds": False},
        {"phase": "recording", "state": 0, "stage": 1, "percent": 110},
        {"phase": "recording_found", "section": True, "sections": 1, "items": []},
        {"phase": "recording_found", "section": 1, "sections": True, "items": []},
        {
            "phase": "recording_found",
            "section": 1,
            "sections": 1,
            "items": [{"title": "Action", "start": "00:00", "seconds": False}],
        },
        {
            "phase": "recording_found",
            "section": 1,
            "sections": 1,
            "items": [{"title": None}],
        },
    ],
)
def test_malformed_recording_progress_is_refused(bad):
    with pytest.raises(TypeError):
        _relay(dict(bad, type="status", message="Progress"))
