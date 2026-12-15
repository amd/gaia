# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The agent consoles must not crash on a cp1252 stdout (a redirected Windows run)."""

import io
import sys

import pytest

from gaia.agents.base.console import AgentConsole, SilentConsole


def _cp1252_stream():
    return io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict")


def _use_cp1252_stdio(monkeypatch):
    # In the test body: pytest's capture re-installs its own stdout after fixtures.
    out, err = _cp1252_stream(), _cp1252_stream()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    return out, err


def test_cp1252_stream_still_raises_without_a_console():
    out = _cp1252_stream()
    with pytest.raises(UnicodeEncodeError):
        print("🤖", file=out)


def test_agent_console_prints_emoji_to_cp1252_stdout(monkeypatch):
    out, err = _use_cp1252_stdio(monkeypatch)
    console = AgentConsole()
    console.rich_available = False

    console.print_processing_start("hello", max_steps=5)

    assert out.encoding == "cp1252"
    assert out.errors == "replace" and err.errors == "replace"
    out.flush()
    assert b"Processing: 'hello'" in out.buffer.getvalue()


def test_silent_console_final_answer_on_cp1252_stdout(monkeypatch):
    out, _ = _use_cp1252_stdio(monkeypatch)
    SilentConsole().print_final_answer("done")

    out.flush()
    assert b"gaia: done" in out.buffer.getvalue()


def test_utf8_stream_is_left_strict(monkeypatch):
    out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", errors="strict")
    monkeypatch.setattr(sys, "stdout", out)

    AgentConsole()

    assert out.errors == "strict"
