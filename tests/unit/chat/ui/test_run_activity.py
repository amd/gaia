# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What ``GET /api/chat/active`` says each running chat is doing."""

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from gaia.ui.routers import chat
from gaia.ui.run_manager import Run, RunManager
from gaia.ui.server import create_app
from gaia.ui.sse_handler import SSEOutputHandler


def _emit(run, **event):
    run.emit(f"data: {json.dumps(event)}\n\n")


def _step(run):
    return run.activity.snapshot(waiting=False).get("step")


@pytest.fixture
def run():
    return Run("s1")


def test_a_turn_that_has_said_nothing_has_an_age_and_no_step(run):
    assert set(run.activity.snapshot(waiting=False)) == {"elapsed_ms"}


def test_follows_the_turn_from_thinking_to_a_tool_to_the_answer(run):
    _emit(run, type="thinking", content="Let me look")
    assert _step(run) == {"kind": "thinking"}
    _emit(
        run,
        type="tool_start",
        tool="read_file",
        detail="Read a file",
        narration="Reading file",
    )
    _emit(
        run,
        type="tool_args",
        tool="read_file",
        args={"path": "C:/x/Halden.pdf"},
        narration="Reading file: Halden.pdf",
    )
    step = _step(run)
    assert (step["kind"], step["tool"], step["narration"]) == (
        "tool",
        "read_file",
        "Reading file: Halden.pdf",
    )
    assert "args" not in step
    _emit(run, type="tool_result", tool="read_file", success=True, data={})
    assert _step(run) is None, "the finished call must not be shown as under way"
    _emit(run, type="chunk", content="The quote")
    assert _step(run) == {"kind": "writing"}


def test_a_calls_own_progress_keeps_the_call_as_the_step(run):
    _emit(run, type="tool_start", tool="index_document", narration="Indexing document")
    _emit(
        run,
        type="status",
        status="working",
        phase="reading_page",
        message="Reading page 3 of 40…",
    )
    step = _step(run)
    assert (step["tool"], step["status"]) == ("index_document", "Reading page 3 of 40…")


@pytest.mark.parametrize(
    "event",
    [
        {"status": "working", "message": "Model is processing... (15s)"},
        {"status": "working", "phase": "queued", "message": "Waiting for the GPU"},
        {"status": "working", "phase": "resumed", "message": "Continuing"},
        {"status": "working", "phase": "command_output", "message": "", "lines": ["x"]},
        {"status": "warning", "phase": "answer_restart", "message": "Starting again"},
    ],
)
def test_a_status_that_names_no_step_is_not_made_into_one(run, event):
    _emit(run, type="status", **event)
    assert _step(run) is None


def test_long_text_is_cut_before_it_leaves_the_server(run):
    _emit(run, type="tool_start", tool="run_python", narration="a " * 5000)
    assert len(_step(run)["narration"]) == 200


def test_the_ask_is_the_question_or_the_call_and_ends_with_the_pause(run):
    _emit(run, type="needs_input", request_id="r", question="Which folder?")
    assert run.activity.snapshot(waiting=True)["ask"] == {"question": "Which folder?"}
    # Answered, but the turn has not moved yet.
    assert "ask" not in run.activity.snapshot(waiting=False)
    _emit(run, type="thinking", content="ok")
    assert "ask" not in run.activity.snapshot(waiting=True)

    _emit(
        run,
        type="permission_request",
        confirm_id="c",
        tool="write_file",
        args={"path": "C:/x/notes.txt", "content": "secret " * 99},
    )
    ask = run.activity.snapshot(waiting=True)["ask"]
    assert ask["tool"] == "write_file"
    assert ask["narration"].endswith("notes.txt")
    assert "secret" not in json.dumps(ask)
    _emit(run, type="permission_resolved", confirm_id="c", approved=True)
    assert "ask" not in run.activity.snapshot(waiting=True)


def test_a_private_memory_write_keeps_its_text_out_of_the_ask(run):
    _emit(
        run,
        type="permission_request",
        confirm_id="c",
        tool="remember",
        args={"content": "my PIN is 4821", "sensitive": True},
    )
    snapshot = run.activity.snapshot(waiting=True)
    del snapshot["elapsed_ms"]  # a duration may hold the same digits
    assert "4821" not in json.dumps(snapshot)


def test_the_endpoint_reports_every_running_chat():
    client = TestClient(create_app(db_path=":memory:"))
    manager = RunManager()
    for sid in ("a", "b"):
        manager._runs[sid] = Run(sid)
    manager._runs["a"].handler = SSEOutputHandler()
    _emit(manager._runs["a"], type="tool_start", tool="search_web", narration="x")
    with patch.object(chat, "run_manager", manager):
        body = client.get("/api/chat/active").json()
    assert body["session_ids"] == ["a", "b"]
    assert body["activity"]["a"]["step"]["tool"] == "search_web"
    assert set(body["activity"]["b"]) == {"elapsed_ms"}
