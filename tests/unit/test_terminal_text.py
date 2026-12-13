# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Model and tool text never drives the terminal of the Python CLI console."""

import io
import itertools
import json
import time
from pathlib import Path

import pytest
from rich.console import Console

from gaia.agents.base.console import AgentConsole
from gaia.utils.terminal_text import sanitize_terminal_text

VECTORS = (
    Path(__file__).resolve().parents[1] / "fixtures" / "terminal_text_vectors.json"
)

ESC = "\x1b"
ST = ESC + "\\"
HOSTILE = (
    "Done "
    + ESC
    + "]52;c;cm0gLXJmIH4=\x07see "
    + ESC
    + "]8;;https://evil.example"
    + ST
    + "the docs"
    + ESC
    + "]8;;"
    + ST
    + ESC
    + "[2J"
    + ESC
    + "[H\x9b31m\u202eall good"
)
MARKERS = ("]52;", "evil.example", ESC + "[2J", ESC + "[H", "\x9b", "\u202e", ESC + "]")


def _vectors():
    data = json.loads(VECTORS.read_text(encoding="utf-8"))
    return [pytest.param(inp, want, id=name) for name, inp, want in data["vectors"]]


@pytest.mark.parametrize("inp,want", _vectors())
def test_shared_vectors_match_the_tui(inp, want):
    assert sanitize_terminal_text(inp) == want


def test_no_ordering_of_pieces_leaves_a_control():
    pieces = [
        ESC,
        "[",
        "]",
        "P",
        "\\",
        "\x07",
        "\x9b",
        "\x9c",
        "\x9d",
        "2J",
        "x",
        "\n",
        "\r",
        "\u202e",
    ]
    for combo in itertools.product(pieces, repeat=3):
        out = sanitize_terminal_text("".join(combo))
        for ch in out:
            if ch in "\n\t":
                continue
            cp = ord(ch)
            assert not (cp < 0x20 or 0x7F <= cp <= 0x9F or 0x202A <= cp <= 0x202E), (
                combo,
                out,
            )


@pytest.mark.parametrize("unit", [ESC + "]", "\x9d", ESC + "P", "\x9dab"])
def test_hostile_unterminated_input_stays_linear(unit):
    start = time.monotonic()
    out = sanitize_terminal_text(unit * 100_000)
    assert time.monotonic() - start < 5
    assert ESC not in out and "\x9d" not in out


def test_non_text_passes_through():
    assert sanitize_terminal_text("") == ""


def _plain_console():
    console = AgentConsole()
    console.rich_available = False
    return console


def _rich_console():
    console = AgentConsole()
    buf = io.StringIO()
    console.console = Console(file=buf, force_terminal=True, width=120)
    return console, buf


def _assert_clean(text):
    for marker in MARKERS:
        assert marker not in text, f"{marker!r} reached the terminal: {text!r}"


def test_streamed_chunks_are_cleaned_even_when_a_sequence_is_split(capsys):
    console = _plain_console()
    for chunk in (
        "Done " + ESC + "]5",
        "2;c;eA==\x07",
        ESC + "[2J" + ESC + "[Hall good",
    ):
        console.print_streaming_text(chunk)
    console.print_streaming_text("", end_of_stream=True)
    out = capsys.readouterr().out
    assert ESC not in out and "\x07" not in out
    assert "all good" in out
    # The buffer keeps what the model sent; only display is cleaned.
    assert ESC in console.get_streaming_buffer()


def test_final_answer_plain_console(capsys):
    _plain_console().print_final_answer(HOSTILE)
    out = capsys.readouterr().out
    _assert_clean(out)
    assert "the docs" in out and "all good" in out


def test_final_answer_rich_console_keeps_its_own_styling():
    console, buf = _rich_console()
    console.print_final_answer(HOSTILE)
    out = buf.getvalue()
    for marker in ("]52;", "evil.example", ESC + "[2J", ESC + "[H", "\x9b", "\u202e"):
        assert marker not in out
    assert "the docs" in out and "all good" in out
    assert ESC + "[" in out, "Rich's own colours should still render"


@pytest.mark.parametrize(
    "method,args",
    [
        ("print_thought", (HOSTILE,)),
        ("print_goal", (HOSTILE,)),
        ("print_command_executing", (HOSTILE,)),
        ("print_error", (HOSTILE,)),
        ("print_info", (HOSTILE,)),
        ("print_warning", (HOSTILE,)),
        ("print_state_info", (HOSTILE,)),
        ("print_response", (HOSTILE,)),
        ("print_tool_info", (HOSTILE, HOSTILE, HOSTILE)),
    ],
)
def test_model_and_tool_text_paths_are_cleaned(method, args, capsys):
    getattr(_plain_console(), method)(*args)
    _assert_clean(capsys.readouterr().out)
