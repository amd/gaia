# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp splits, merges and repairs a transcription the way gaiapy does.

``cpp/src/speech_to_text.cpp`` ports ``gaia.audio.lemonade_asr``.
``tests/fixtures/speech_to_text_parity.json`` holds gaiapy's answers; this test
keeps them current, and ``SpeechToTextParity`` in ``cpp/tests/test_speech_to_text.cpp``
checks gaiacpp against the same file. Regenerate with ``python {this file} --write``.
"""

import json
import sys
import tempfile
import wave
from pathlib import Path
from unittest import mock

from gaia.audio import lemonade_asr as asr

FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "speech_to_text_parity.json"
)

SIMILAR = [
    ["", ""],
    ["abc", ""],
    ["thank you", "thank you"],
    ["thank you for watching", "thanks for watching"],
    ["i'm going to go", "im going to go now"],
    ["café au lait", "cafe au lait"],
    ["a" * 250 + "b", "a" * 240 + "c" * 20],
    ["the quick brown fox", "jumps over the lazy dog"],
]
LOOP_KEYS = [
    "And thank you.",
    "  So, THE end!! ",
    "but... Ça va?",
    "Don’t stop — ever.",
    "order or chaos",
    "x_y 3.5 ½ ²",
    "Ελληνικά ΚΕΙΜΕΝΟ Привет МИР",
    "",
    "!!!",
]


def _seg(start, end, text, words=()):
    return asr.Segment(
        start=start,
        end=end,
        text=text,
        avg_logprob=-0.2,
        words=[asr.Word(w, s, e, p) for w, s, e, p in words],
    )


def _seg_json(seg):
    return {
        "start": seg.start,
        "end": seg.end,
        "text": seg.text,
        "words": [
            {
                "word": w.word,
                "start": w.start,
                "end": w.end,
                "probability": w.probability,
            }
            for w in seg.words
        ],
    }


LOOP_SETS = [
    [_seg(i * 2, i * 2 + 2, " Thank you.") for i in range(6)],
    [_seg(0, 1, "Hello.")]
    + [_seg(1 + i, 2 + i, " and thank you" if i % 2 else ".") for i in range(12)],
    [_seg(i, i + 1, f" Line {i}.") for i in range(8)],
    [_seg(i, i + 1, " Thanks for watching!") for i in range(4)],
    [_seg(0, 1, "Intro.")]
    + [_seg(10 + i, 11 + i, " So we go again.") for i in range(5)],
]

# (seconds, amplitude) pieces of a 16 kHz mono square wave; both sides build the same samples.
TONE = [[2, 0], [3, 3000], [2, 0], [1, 2], [5, 0], [2, 9000], [1, 0]]


def _tone_wav(path: Path) -> None:
    import array

    samples = array.array("h")
    for seconds, amplitude in TONE:
        for i in range(seconds * 16000):
            samples.append(amplitude if i % 2 == 0 else -amplitude)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(samples.tobytes())


def _repair_case(wav: Path):
    """A transcript whose loop is re-decoded, with every span the stand-in model was sent."""
    sent = []

    class _Client(asr.LemonadeASRClient):
        def __init__(self):
            self.model = "Whisper-Test"

        def _transcribe_span(self, source, start, end, data):
            sent.append([round(start, 3), round(end, 3)])
            if len(sent) == 1:
                return asr.Transcript(
                    segments=[
                        _seg(0.2, 1.5, " Fixed words."),
                        _seg(1.0, 99, " Past the end."),
                    ],
                    language="en",
                    duration=0,
                    model=self.model,
                )
            return asr.Transcript(
                segments=[_seg(0, 1, " Still looping.") for _ in range(6)],
                language="en",
                duration=0,
                model=self.model,
            )

    segments = (
        [_seg(0, 1.5, " Before.")]
        + [_seg(2 + i * 0.5, 2.5 + i * 0.5, " Over and over.") for i in range(6)]
        + [_seg(14, 14.5, " Quiet loop.") for _ in range(5)]
        + [_seg(14.5, 15.5, " Middle.")]
        + [_seg(15 + i * 0.3, 15.3 + i * 0.3, " Loud loop.") for i in range(5)]
    )
    given = [_seg_json(s) for s in segments]
    # _repair_loops edits the list in place, so it gets a copy.
    transcript = asr.Transcript(
        segments=list(segments), language="en", duration=17, model="Whisper-Test"
    )
    progress = []
    result = _Client()._repair_loops(transcript, wav, {}, progress.append)
    return {
        "input": given,
        "sent": sent,
        "progress": progress,
        "segments": [_seg_json(s) for s in result.segments],
        "unclear": [list(span) for span in result.unclear_spans],
    }


def compute():
    with tempfile.TemporaryDirectory() as scratch:
        wav = Path(scratch) / "tone.wav"
        _tone_wav(wav)
        loud = [
            [a, b, asr._loud_parts(wav, a, b)]
            for a, b in [[0, 16], [0.5, 9.25], [13, 16], [2, 2], [15.5, 40]]
        ]
        repair = _repair_case(wav)
    words = [
        (" We", 0.0, 0.4, 0.9),
        (" met", 0.4, 0.8, 0.3),
        (" Ms", 0.8, 1.0, 0.5),
        (" Zhao", 1.0, 1.5, 0.95),
        (" today", 1.5, 2.0, 0.1),
    ]
    confidence = asr.Transcript(
        segments=[_seg(0, 2, " We met Ms Zhao today", words), _seg(2, 3, " Fine.", [])],
        language="en",
        duration=3,
        model="m",
    )
    chunk_lengths = [10, 2400, 2400.5, 4770, 4771, 9000]
    plans = {}
    for seconds in chunk_lengths:
        with mock.patch.object(asr.wave, "open", _FakeWave.opener(seconds)):
            chunks = asr._chunk_plan("unused.wav")
        plans[str(seconds)] = [[c.index, c.start, c.end] for c in chunks]
    three = [asr._Chunk(i, c[1], c[2]) for i, c in enumerate(plans["4771"])]
    parts = [
        asr.Transcript(
            segments=[
                _seg(t, t + 5, f" c{i} at {t}.", [(" w", t, t + 1, 0.5)])
                for t in (0, 1180, 2380, 2390, 2399)
            ],
            language="en" if i == 0 else "fr",
            duration=0,
            model="m",
        )
        for i in range(len(three))
    ]
    merged = asr._merge_chunks(parts, three)
    return {
        "similar": [[a, b, _ratio(a, b)] for a, b in SIMILAR],
        "loop_keys": [[t, asr._loop_key(t)] for t in LOOP_KEYS],
        "loops": [
            {
                "segments": [_seg_json(s) for s in segs],
                "found": list(asr._find_loop(segs) or []),
                "after_3": list(asr._find_loop(segs, 3.0) or []),
            }
            for segs in LOOP_SETS
        ],
        "tone": TONE,
        "loud": [[a, b, [list(p) for p in parts_]] for a, b, parts_ in loud],
        "repair": repair,
        "plans": plans,
        "merge": {
            "parts": [[_seg_json(s) for s in p.segments] for p in parts],
            "chunks": plans["4771"],
            "segments": [_seg_json(s) for s in merged.segments],
            "language": merged.language,
            "duration": merged.duration,
        },
        "confidence": {
            "segments": [_seg_json(s) for s in confidence.segments],
            "text": confidence.text,
            "spans": [
                [s.text, s.context, s.start, s.end, s.min_probability]
                for s in confidence.low_confidence_spans(context_words=1)
            ],
        },
    }


class _FakeWave:
    """A WAV header of a given length, for the chunk plan."""

    def __init__(self, seconds):
        self.seconds = seconds

    @classmethod
    def opener(cls, seconds):
        return lambda *_args, **_kwargs: cls(seconds)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def getnframes(self):
        return int(self.seconds * 16000)

    def getframerate(self):
        return 16000


def _ratio(a, b):
    from difflib import SequenceMatcher

    return SequenceMatcher(None, a, b).ratio()


def test_fixture_is_current():
    assert json.loads(FIXTURE.read_text(encoding="utf-8")) == json.loads(
        json.dumps(compute(), ensure_ascii=False)
    ), f"Regenerate with: python {Path(__file__).name} --write"


if __name__ == "__main__" and "--write" in sys.argv:
    FIXTURE.write_text(
        json.dumps(compute(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
