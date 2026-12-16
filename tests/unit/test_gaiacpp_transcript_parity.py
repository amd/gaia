# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp writes a transcript's subtitles and timestamped text the way gaiapy does.

``cpp/src/transcript.cpp`` ports the timing half of ``gaia.audio.transcript_analysis``.
``tests/fixtures/transcript_parity.json`` holds gaiapy's answers; this test keeps
them current, and ``TranscriptParity`` in ``cpp/tests/test_transcript.cpp`` checks
gaiacpp against the same file. Regenerate with ``python {this file} --write``.
"""

import json
import sys
from pathlib import Path, PurePosixPath

from gaia.agents.tools import audio_tools as at
from gaia.audio import transcript_analysis as ta

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "transcript_parity.json"

SEGMENT_SETS = [
    [
        {"start": 0.0, "end": 2.5, "text": " Hello there. "},
        {"start": 2.5, "end": 5.0004, "text": "See you at noon."},
    ],
    [
        {"start": 0, "end": 1.2345, "text": "First.", "speaker": "Ana"},
        {"start": 61.9, "end": 65.5, "text": "   ", "speaker": "Ben"},
        {"start": 3599.9995, "end": 3725.25, "text": "Last.", "speaker": "Ben"},
    ],
    [
        {"start": 10, "end": 12, "text": "Only one voice.", "speaker": "Ana"},
        {"start": 12, "end": 13, "text": "Still Ana.", "speaker": "Ana"},
        {"start": 13, "end": 14, "text": "", "speaker": "Ben"},
    ],
    [{"start": -3, "end": 0.0005, "text": "Before zero."}],
    [{"start": 90061.4, "end": 90062.0, "text": "A day in."}],
]

TIMESTAMPS = [
    "01:05",
    "[1:02:03]",
    " 12:34 ",
    "99:59",
    "1:2",
    "abc",
    "00:60",
    "[ 3:04 ]",
    "1:02:03:04",
]
SECONDS = [0, 59.99, 60, 3599, 3600, 3661.7, -5, 90061]


REFINE_SEGMENTS = [
    {"start": 0.0, "end": 2.0, "text": "Hi, I'm Priya."},
    {"start": 2.3, "end": 4.0, "text": "Welcome, everyone."},
    {"start": 5.5, "end": 7.25, "text": "Thanks, Priya. Sam here."},
    {"start": 7.4, "end": 70.0, "text": "A long update."},
    {"start": 70.1, "end": 75.0, "text": "And more."},
    {"start": 80.0, "end": 81.0, "text": "Okay."},
]
SPANS = [
    {"start": 0.0, "end": 4.5, "speaker": "Speaker 1"},
    {"start": 5.4, "end": 75.0, "speaker": "Speaker 2"},
]
LABEL_REPLIES = [
    "1: Priya\n2. Priya:\n4 : Sam\n9: Nobody\n  3:  Sam  ",
    "garbage",
    "2: B\n1: A\n1: C",
]
ALIAS_REPLIES = [
    "Speaker 1 -> Priya\n`Speaker 2` -> `Sam`\nUnknown -> X",
    "A -> B\nB -> C\nC -> C\nD -> A",
    "A -> X\nB -> X",
]


class _Capture:
    """Stands in for the agent: records the prompt and replies with a canned answer."""

    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def _llm_text(self, prompt):
        self.prompts.append(prompt)
        return self.reply


def _refine_cases():
    turns = at._turns_from_gaps(REFINE_SEGMENTS, at.TURN_GAP_SECONDS)
    speaker_turns, voices = at._turns_from_speakers(REFINE_SEGMENTS, SPANS)
    named = [
        (f"Speaker {'AB'[i % 2]}", " ".join(s["text"] for s in t).strip())
        for i, t in enumerate(turns)
    ]
    three = named + [("Speaker C", "Hello again from a third label.")]
    capture = _Capture("1: Priya\n2: Sam")
    notes = ["Priya"]
    labelled = at.AudioToolsMixin._name_turns(capture, turns, notes)
    voices_capture = _Capture("Speaker 1 -> Priya\nSpeaker 2 -> Priya")
    renamed = at.AudioToolsMixin._name_known_voices(
        voices_capture,
        [(v, " ".join(s["text"] for s in t)) for t, v in zip(speaker_turns, voices)],
    )
    merge_capture = _Capture("Speaker B -> Speaker A")
    merged = at.AudioToolsMixin._consolidate_speakers(merge_capture, three)
    return {
        "segments": REFINE_SEGMENTS,
        "spans": SPANS,
        "gap_turns": [len(t) for t in turns],
        "speaker_turns": [len(t) for t in speaker_turns],
        "voices": voices,
        "name_turns_prompt": capture.prompts[0],
        "name_turns_result": [list(p) for p in labelled],
        "known_after": notes,
        "voices_prompt": voices_capture.prompts[0],
        "voices_result": [list(p) for p in renamed],
        "consolidate_input": [list(p) for p in three],
        "consolidate_prompt": merge_capture.prompts[0],
        "consolidate_result": [list(p) for p in merged],
        "paragraphs": [
            f"[{ta.format_timestamp(start)}] {name}: {text}"
            for start, name, text in at._timed_paragraphs(turns, named)
        ],
        "merged_turns": len(at._merge_adjacent(named)),
        "rendered": at._render_refined(
            PurePosixPath("/m/talk.txt"),
            ["Priya", "Sam"],
            ["[00:00] Priya: Hi."],
            acoustic=True,
        ),
        "rendered_none": at._render_refined(
            PurePosixPath("/m/talk.txt"), [], [], acoustic=False
        ),
        "label_replies": [[r, at._parse_turn_labels(r, 4)] for r in LABEL_REPLIES],
        "alias_replies": [
            [
                r,
                sorted(
                    at._parse_alias_map(
                        r, {"Speaker 1", "Speaker 2", "A", "B", "C", "D"}
                    ).items()
                ),
            ]
            for r in ALIAS_REPLIES
        ],
    }


def _class_segments():
    """A cooking class: recipes said across window edges, pauses, two voices."""
    words = ["pasta", "sauce", "bread", "salad", "soup"]
    segments, t = [], 0.0
    for n in range(60):
        dish = words[(n // 6) % len(words)]
        text = f"Step {n} for the {dish} recipe" + ("." if n % 3 == 0 else ",")
        if n % 6 == 0:
            text = f"Now the {dish} recipe begins."
        speaker = "Chef" if n % 7 else "Guest"
        segments.append(
            {
                "start": round(t, 3),
                "end": round(t + 3.5, 3),
                "text": text,
                "speaker": speaker,
            }
        )
        t += 4.0 + (5.0 if n % 6 == 5 else 0.25 * (n % 3))
    return segments


def _fake_embed(texts):
    """Small whole-number vectors, the same in every language's floating point."""
    dishes = ["pasta", "sauce", "bread", "salad", "soup"]
    return [
        [1.0 if dish in t else 0.0 for dish in dishes] + [float(len(t) % 3)]
        for t in texts
    ]


def _scripted(prompts, replies):
    refused = []

    def complete(prompt):
        prompts.append(prompt)
        if "This is portion 2 of" in prompt and not refused:
            # An unreadable reply: the window is read again in two halves.
            refused.append(prompt)
            reply = "Sorry, I can't."
        elif prompt.startswith("You are reading one portion"):
            lines = (
                prompt.split("<transcript>\n", 1)[1]
                .split("\n</transcript>")[0]
                .split("\n")
            )
            items = []
            for line in lines:
                if "recipe begins" in line:
                    stamp = line[1 : line.index("]")]
                    dish = line.split("the ", 1)[1].split(" ", 1)[0]
                    if dish == "soup":
                        stamp = "99:00"  # matches no line: kept, marked approximate
                    items.append(
                        {
                            "title": dish.title(),
                            "start": stamp,
                            "end": stamp,
                            "fields": {"ingredients": dish, "time": ""},
                        }
                    )
            if len(lines) > 30:
                reply = "```json\n" + json.dumps(
                    {"items": items, "summary": f"{len(lines)} lines"}
                )
            else:
                reply = json.dumps({"items": items, "summary": f"{len(lines)} lines."})
        elif prompt.startswith("A recording was read"):
            reply = "1, 2."
        else:
            reply = "  An overview of the class.  "
        replies.append(reply)
        return reply

    return complete


def _analysis_cases():
    segments = _class_segments()
    plain = ta.build_windows(segments, max_chars=900, overlap_chars=200)
    topical = ta.build_windows(
        segments, max_chars=900, overlap_chars=200, embed=_fake_embed
    )
    prompts, replies = [], []
    analysis = ta.analyze_segments(
        segments,
        " every recipe ",
        ["ingredients", " time ", ""],
        _scripted(prompts, replies),
        max_chars=2600,
    )
    return {
        "segments": segments,
        "plain_windows": [[w.start, w.end, len(w.lines), w.lines[0]] for w in plain],
        "topical_windows": [
            [w.start, w.end, len(w.lines), w.lines[0]] for w in topical
        ],
        "first_prompt": ta._window_prompt(
            plain[0], 1, len(plain), "every recipe", ["ingredients", "time"]
        ),
        "merge_replies": [
            [r, ta._parse_merge_reply(r, 5)]
            for r in ["1, 3", "NONE", "2.", "1,9,2", "one", " 4 ,4 "]
        ],
        "calls": [[p, r] for p, r in zip(prompts, replies)],
        "rendered": ta.render_analysis(analysis, "class", "/m/class.txt"),
        "items": len(analysis.items),
    }


def compute():
    return {
        "segments": [
            {
                "input": segs,
                "srt": ta.to_srt(segs),
                "vtt": ta.to_vtt(segs),
                "lines": ta.transcript_lines(segs),
            }
            for segs in SEGMENT_SETS
        ],
        "parse_timestamp": [[t, ta.parse_timestamp(t)] for t in TIMESTAMPS],
        "format_timestamp": [[s, ta.format_timestamp(s)] for s in SECONDS],
        "refine": _refine_cases(),
        "analysis": _analysis_cases(),
    }


def test_the_fixture_holds_gaiapys_answers():
    stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert stored == json.loads(json.dumps(compute())), (
        "gaiapy's transcript output changed: run "
        "python tests/unit/test_gaiacpp_transcript_parity.py --write, then make "
        "cpp/src/transcript.cpp match"
    )


if __name__ == "__main__" and "--write" in sys.argv:
    FIXTURE.write_text(
        json.dumps(compute(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
