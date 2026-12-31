# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Offline qualification of post-Stop follow-ups in native Agent UI logs."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from util import measure_npu_stop as measure


def trial(session, *, stopped, primed=False, delay=2, cached=99):
    """Only the cancelled essay has no LLM step in the native log."""
    lines = []
    stages = ["essay", "follow"]
    if primed:
        stages.insert(0, "warmup")
    for name in stages:
        run = f"{session}-{name}"
        cancelled = name == "essay" and stopped
        lines.append(
            f'turn {run} session {session} folders=["private"] cwd="private" '
            'memory_off=1 internet_off=0 model="gemma4-it-e4b-FLM" max_steps=default'
        )
        if not cancelled:
            step = dict(
                kind="llm",
                step=1,
                llm_retries=0,
                rate_limited=0,
                ttft_s=delay if name == "follow" else 44,
                cached_tokens=cached,
                input_tokens=100,
                reply_chars=2,
                finish_reason="stop",
            )
            lines.append(f"step {run} " + json.dumps(step))
        end = dict(
            outcome="cancelled" if cancelled else "answered",
            model_calls=int(not cancelled),
            tool_calls=0,
            seconds=delay + 1 if name == "follow" else 77,
        )
        lines.append(f"turn {run} end " + json.dumps(end))
    return lines


def pair():
    return trial("left", stopped=True, delay=36, cached=0) + trial(
        "right", stopped=False
    )


def test_compares_only_followups_by_history_and_preserves_zero_as_ambiguous():
    lines = ["sidecar startup", *pair()]
    lines += trial("prev", stopped=False, primed=True, delay=3)
    lines += trial("next", stopped=True, primed=True, delay=5)
    lines += trial("third", stopped=False, delay=4)
    lines += trial("fourth", stopped=True, delay=32)

    report = measure.summarize(lines)

    assert report["groups"]["fresh"]["stop"] == {"trials": 2, "median_ttft_s": 34}
    assert report["groups"]["fresh"]["control"]["median_ttft_s"] == 3
    assert report["groups"]["primed"]["stop"]["median_ttft_s"] == 5
    assert report["groups"]["primed"]["control"]["median_ttft_s"] == 3
    assert report["trials"][0]["cached_tokens"] == 0
    assert report["trials"][1]["cached_tokens"] == 99
    assert report["trials"][0]["turn_s"] == 37
    assert "missing" in report["scope"]
    assert not any(text in json.dumps(report) for text in ("private", "left", "right"))


@pytest.mark.parametrize(
    "lines",
    [
        [],
        pair()[:-1],
        pair()[1:],
        trial("only-stop", stopped=True),
        trial("a", stopped=True) + trial("b", stopped=False, primed=True),
        [pair()[0], *pair()],
        pair() + pair(),
        [*pair()[:2], *pair()[5:], *pair()[2:5]],
    ],
)
def test_incomplete_overlapping_or_unbalanced_captures_are_not_comparable(lines):
    with pytest.raises(ValueError):
        measure.summarize(lines)


@pytest.mark.parametrize(
    "old,new",
    [
        ("gemma4-it-e4b-FLM", "Gemma-4-E4B-it-GGUF"),
        ('"ttft_s": 36', '"ttft_s": -1'),
        ('"ttft_s": 36', '"ttft_s": NaN'),
        ('"ttft_s": 36', '"ttft_s": true'),
        ('"ttft_s": 36', '"missing": 36'),
        ('"cached_tokens": 99', '"cached_tokens": 101'),
        ('"cached_tokens": 99', '"cached_tokens": "private"'),
        ('"step": 1', '"step": 2'),
        ('"step": 1', '"step": true'),
        ('"llm_retries": 0', '"llm_retries": 1'),
        ('"rate_limited": 0', '"rate_limited": 1'),
        ('"reply_chars": 2', '"reply_chars": 0'),
        ('"finish_reason": "stop"', '"finish_reason": "length"'),
        ('"seconds": 37', '"seconds": null'),
        ('"tool_calls": 0', '"tool_calls": 1'),
        ('"model_calls": 1', '"model_calls": 2'),
        ('"outcome": "answered"', '"outcome": "failed"'),
        ("step left-follow", "step unrelated"),
    ],
)
def test_unusable_trials_fail_loudly(old, new):
    lines = [line.replace(old, new) for line in pair()]
    with pytest.raises(ValueError):
        measure.summarize(lines)


def test_stop_after_the_model_finished_cannot_count_as_an_interruption():
    lines = trial("late", stopped=False) + trial("control", stopped=False)
    lines = [
        (
            line.replace('"answered"', '"cancelled"')
            if line.startswith("turn late-essay end ")
            else line
        )
        for line in lines
    ]
    with pytest.raises(ValueError, match="after a completed model call"):
        measure.summarize(lines)


@pytest.mark.parametrize("next_step", [1, 2])
def test_recovery_cannot_count_as_a_clean_followup(next_step):
    # The native tally counts only successful llm steps, omitting llm_error.
    lines = pair()
    index = next(
        i for i, line in enumerate(lines) if line.startswith("step left-follow")
    )
    lines[index] = lines[index].replace('"step": 1', f'"step": {next_step}')
    lines.insert(index, 'step left-follow {"kind":"llm_error","step":1,"error":"cut"}')
    with pytest.raises(ValueError, match="Unexpected step"):
        measure.summarize(lines)


def test_missing_completed_essay_cannot_count_as_a_control():
    lines = [s for s in pair() if not s.startswith("step right-essay")]
    lines = [
        (
            s.replace('"model_calls": 1', '"model_calls": 0')
            if "turn right-essay end" in s
            else s
        )
        for s in lines
    ]
    with pytest.raises(ValueError):
        measure.summarize(lines)


@pytest.mark.parametrize("valid", [True, False])
def test_command_reads_only_the_supplied_log(tmp_path, valid):
    log = tmp_path / "sidecar.log"
    log.write_text("\n".join(pair() if valid else pair()[:-1]), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(Path(measure.__file__).resolve()), str(log)],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    if valid:
        assert result.returncode == 0, result.stderr
        assert len(json.loads(result.stdout)["trials"]) == 2
    else:
        assert result.returncode == 2 and "incomplete" in result.stderr.lower()
    assert "private" not in result.stdout + result.stderr
