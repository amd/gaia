# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The voice shares its rules with the Agent UI and the TUI, and announces structure."""

import json
from pathlib import Path

import pytest

from gaia.audio.speech_text import speakable_text, spoken_reply

_CASES = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "speech_text_cases.json").read_text(
        encoding="utf-8"
    )
)["cases"]


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case["id"])
def test_shared_speech_text_cases(case):
    assert speakable_text(case["markdown"]) == case["speech"]


@pytest.mark.parametrize(
    "markdown, speech",
    [
        ("# Setup\n\nRun it.", "Heading: Setup\nRun it."),
        ("## Setup ##", "Heading: Setup"),
        ("# Learn C#", "Heading: Learn C#"),
        ("![A red car](https://x.test/a_(1).png)", "Image: A red car."),
        ("Before ![](a.png) after", "Before  after"),
        ("[![Build](b.svg)](https://x.test)", "Image: Build."),
        (
            "| Model | Size |\n|---|:-:|\n| **Gemma** | 6 GB |\n| Qwen | |\n\nDone.",
            "Table with 2 rows and 2 columns: Model, Size\n"
            "Model: Gemma, Size: 6 GB\nModel: Qwen\nDone.",
        ),
        ("|A|B|\n|-|-|\n||2|", "Table with 1 row and 2 columns: A, B\nB: 2"),
        ("|| B |\n|-|-|\n| x | 2 |", "Table with 1 row and 2 columns: B\nx, B: 2"),
        (
            "A | B\n---|---\n1 | 2 \\| 3",
            "Table with 1 row and 2 columns: A, B\nA: 1, B: 2 | 3",
        ),
        (
            "- | A | B |\n  |---|---|\n  | 1 | 2 |",
            "Table with 1 row and 2 columns: A, B\nA: 1, B: 2",
        ),
        (
            "| Model | Link | Size |\n|-|-|-|\n| Gemma | https://x.test/a | 6 GB |",
            "Table with 1 row and 3 columns: Model, Link, Size\n"
            "Model: Gemma, Size: 6 GB",
        ),
        (
            "|| RAM |\n|-|-|\n| 1. Install | > 16 GB |",
            "Table with 1 row and 2 columns: RAM\n1. Install, RAM: > 16 GB",
        ),
        ("a | b\n---", "a | b"),
        ("| A |\n|---|", "Table with 0 rows and 1 column: A"),
        ("```\n# not a heading\n| a |\n|---|\n```", ""),
        ("a | b", "a | b"),
    ],
)
def test_spoken_reply_announces_structure(markdown, speech):
    assert spoken_reply(markdown) == speech


def test_spoken_reply_cuts_off_a_long_table():
    rows = "\n".join(f"| {n} |" for n in range(1, 9))

    speech = spoken_reply(f"| N |\n|---|\n{rows}").splitlines()

    assert speech[0] == "Table with 8 rows and 1 column: N"
    assert speech[-2:] == ["N: 5", "And 3 more"]
