# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""While a command runs, its step row shows its last few lines, masked."""

from __future__ import annotations

import json
import os
import sys
import time
from unittest.mock import patch

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.base.live_output import (
    COMMAND_OUTPUT_PHASE,
    LIVE_LINE_CHARS,
    LiveOutput,
    last_output_lines,
)
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.shell_tools import ShellToolsMixin
from gaia.ui.run_manager import Run
from gaia.ui.sidecar import relay
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator

# Assembled at runtime so secret scanners don't flag test fixtures.
GHP = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"


class _Console:
    def __init__(self):
        self.sent = []

    def report_tool_output(self, lines):
        self.sent.append(list(lines))


def _drain(handler):
    events = []
    while not handler.event_queue.empty():
        events.append(handler.event_queue.get_nowait())
    return events


# ── The lines ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text, lines",
    [
        ("a\nb\nc\nd\ne\nf\ng\n", ["c", "d", "e", "f", "g"]),
        ("one\n\n   \ntwo", ["one", "two"]),
        ("10%\r50%\r100%\r\ndone\r\n", ["100%", "done"]),
        ("\x1b[32mPASSED\x1b[0m test\n\x1b]0;title\x07next\n", ["PASSED test", "next"]),
        ("a\tb\x01\n", ["a    b"]),
        ("", []),
    ],
)
def test_the_lines_are_what_a_terminal_would_show(text, lines):
    assert last_output_lines(text) == lines


def test_a_token_is_masked_before_anything_is_shown():
    console = _Console()
    LiveOutput(console).update(f"cloning\ntoken {GHP}\n".encode(), None)

    assert console.sent == [["cloning", "token [redacted]"]]


def test_a_line_printed_from_a_credential_file_is_hidden():
    console = _Console()
    secret = "API_SECRET=" + "s3cr3tvalue"
    LiveOutput(console).update(f"./.env:3:{secret}\n".encode(), None)

    [lines] = console.sent
    assert secret not in " ".join(lines)
    assert lines[0].startswith("./.env:")


def test_a_line_still_arriving_waits_until_the_command_pauses_on_it():
    console = _Console()
    live = LiveOutput(console)
    live.update(b"step 1\ntoken ghp_A1b2", None)
    assert console.sent == [["step 1"]]

    live.update(b"step 1\ntoken ghp_A1b2", None)  # a quiet slice

    assert console.sent[-1] == ["step 1", "token ghp_A1b2"]


def test_both_streams_show_in_the_order_they_grew():
    console = _Console()
    live = LiveOutput(console)
    live.update(b"out 1\n", b"")
    live.update(b"out 1\n", b"err 1\n")
    live.update(b"out 1\nout 2\n", b"err 1\n")

    assert console.sent[-1] == ["out 1", "err 1", "out 2"]


def test_nothing_is_sent_again_while_the_lines_stay_the_same():
    console = _Console()
    live = LiveOutput(console)
    live.update(b"same\n", None)
    live.update(b"same\n", None)
    live.update(b"same\n\n", None)

    assert console.sent == [["same"]]


def test_a_long_line_is_cut_and_a_character_split_across_reads_survives():
    console = _Console()
    live = LiveOutput(console)
    word = "héllo".encode()
    live.update(word[:2], None)
    live.update(word + b" " + b"x" * 400 + b"\n", None)

    [line] = console.sent[-1]
    assert line.startswith("héllo ")
    assert line.endswith("...") and len(line) == LIVE_LINE_CHARS + 3


def test_lines_cut_off_at_the_top_of_the_window_are_dropped():
    console = _Console()
    live = LiveOutput(console)
    out = b"".join(b"line %05d\n" % i for i in range(5000))
    live.update(out, None)

    assert console.sent[-1] == [f"line {i:05d}" for i in range(4995, 5000)]


def test_a_new_process_shows_its_output_though_shorter_than_the_last():
    console = _Console()
    live = LiveOutput(console)
    live.update(b"a" * 50 + b"\n", None)
    live.start_process()
    live.update(b"second\n", None)

    assert console.sent[-1] == ["a" * 50, "second"]


# ── The shell tool ──────────────────────────────────────────────────────────


class _ShellAgent(Agent, ShellToolsMixin):
    def _get_system_prompt(self):
        return "probe"

    def _register_tools(self):
        self.register_shell_tools()


@pytest.mark.skipif(
    os.name == "nt", reason="Windows readers hand output over only at the end"
)
def test_a_running_command_reports_its_lines_before_it_ends(tmp_path):
    saved = dict(_TOOL_REGISTRY)
    sent = []
    try:
        with patch("gaia.agents.base.agent.AgentSDK"):
            agent = _ShellAgent(silent_mode=True, skip_lemonade=True)
        agent.console.full_access = True
        agent.console.auto_approve_gated_tools = True
        agent.console.report_tool_output = lambda lines: sent.append(
            (time.monotonic(), list(lines))
        )
        started = time.monotonic()
        result = agent._execute_tool(
            "run_shell_command",
            {
                "command": (
                    f"echo token {GHP}; for i in 1 2 3; do echo step $i; sleep 0.7; done"
                ),
                "working_directory": str(tmp_path),
            },
        )
        ended = time.monotonic()
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)

    assert result["status"] == "success", result
    assert sent, "nothing was shown while it ran"
    first_at, first = sent[0]
    assert first_at < ended - 0.7, "the first lines waited for the end"
    assert first[0] == "token [redacted]"
    assert all(GHP not in " ".join(lines) for _, lines in sent)
    assert started < first_at


@pytest.mark.skipif(
    os.name == "nt", reason="Windows readers hand output over only at the end"
)
def test_each_step_of_a_chained_line_shows_its_own_lines(tmp_path):
    saved = dict(_TOOL_REGISTRY)
    sent = []
    step = "{py} -c \"import time; print('{text}', flush=True); time.sleep(0.8)\""
    command = " && ".join(
        step.format(py=sys.executable, text=text) for text in ("a" * 50, "second")
    )
    try:
        with patch("gaia.agents.base.agent.AgentSDK"):
            agent = _ShellAgent(silent_mode=True, skip_lemonade=True)
        agent.console.full_access = True
        agent.console.auto_approve_gated_tools = True
        agent.console.report_tool_output = lambda lines: sent.append(list(lines))
        result = agent._execute_tool(
            "run_shell_command",
            {"command": command, "working_directory": str(tmp_path)},
        )
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)

    assert result["status"] == "success", result
    assert ["a" * 50] in sent, sent
    assert sent[-1] == ["a" * 50, "second"], sent


# ── On the wire ─────────────────────────────────────────────────────────────


def test_the_handler_sends_a_command_output_status():
    handler = SSEOutputHandler()
    handler.report_tool_output(["step 1", "step 2"])

    assert _drain(handler) == [
        {
            "type": "status",
            "status": "working",
            "message": "step 2",
            "phase": COMMAND_OUTPUT_PHASE,
            "lines": ["step 1", "step 2"],
        }
    ]


def test_the_translator_passes_every_update_with_its_lines():
    translator = CanonicalTranslator(run_id="r", agent_id="gaia")
    first = {
        "type": "status",
        "status": "working",
        "phase": COMMAND_OUTPUT_PHASE,
        "message": "done",
        "lines": ["a", "done"],
    }
    second = dict(first, lines=["b", "done"])

    assert translator.translate(first) == [
        {
            "type": "status",
            "message": "done",
            "lines": ["a", "done"],
            "phase": COMMAND_OUTPUT_PHASE,
        }
    ]
    # The same last line under a new one above it is still news.
    assert translator.translate(second)[0]["lines"] == ["b", "done"]


def test_the_translator_refuses_an_update_without_lines():
    translator = CanonicalTranslator(run_id="r", agent_id="gaia")
    with pytest.raises(TypeError, match="lines"):
        translator.translate(
            {"type": "status", "phase": COMMAND_OUTPUT_PHASE, "message": "x"}
        )


def test_the_relay_carries_the_lines_to_the_ui():
    handler = SSEOutputHandler()
    relay._dispatch_one(
        handler,
        {
            "type": "status",
            "phase": COMMAND_OUTPUT_PHASE,
            "message": "step 2",
            "lines": ["step 1", "step 2"],
        },
    )

    [event] = _drain(handler)
    assert event["phase"] == COMMAND_OUTPUT_PHASE
    assert event["lines"] == ["step 1", "step 2"]
    assert event["message"] == "step 2"


def test_the_relay_refuses_lines_that_are_not_text():
    with pytest.raises(TypeError, match="lines"):
        relay._dispatch_one(
            SSEOutputHandler(),
            {
                "type": "status",
                "phase": COMMAND_OUTPUT_PHASE,
                "message": "x",
                "lines": [1],
            },
        )


def test_a_reattaching_client_is_not_replayed_old_output():
    run = Run("s1")
    live = {
        "type": "status",
        "phase": COMMAND_OUTPUT_PHASE,
        "message": "x",
        "lines": ["x"],
    }
    kept = {"type": "status", "message": "Searching files"}
    run.emit(f"data: {json.dumps(live)}\n\n")
    run.emit(f"data: {json.dumps(kept)}\n\n")

    assert [json.loads(f[len("data: ") :]) for f in run.buffer] == [kept]
