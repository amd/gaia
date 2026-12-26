#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Compare Gemma NPU follow-ups after Stop and after a completed reply.

    python util/measure_npu_stop.py sidecar-excerpt.log

Use an isolated Agent UI run on gemma4-it-e4b-FLM. Verify the active NPU
backend and FastFlowLM version in Lemonade. Start a new chat per trial.
Ask for a long essay. Press Stop once text appears in half the trials and
let the rest finish. Send "Reply with just: ok" and verify the answer.
Alternate the order. To test a longer history, repeat both cases with one
completed warm-up exchange before the essay.

Supply only those consecutive trials from ~/.gaia/agents/gaia/logs/sidecar-*.log.
Repeat a trial if Stop came after a completed model call or a call needed
recovery. Both would skew the comparison with a single uninterrupted call.
The log measures the model call, excluding waits before it. Check Lemonade's
ttft and FastFlowLM's prefix decisions alongside the report. The sidecar log
cannot prove a cache miss, which words were visible, or what hardware ran.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Iterable

_START = re.compile(r'^turn (\S+) session (\S+) .* model="([^"]+)"')
_RECORD = re.compile(r"^(?:step (\S+)|turn (\S+) end) (\{.*\})$")


def _sessions(lines: Iterable[str]) -> dict:
    sessions = defaultdict(list)
    seen = set()
    steps = []
    active = previous = None
    for number, line in enumerate(lines, 1):
        if start := _START.match(line):
            run, session, model = start.groups()
            if model.lower() != "gemma4-it-e4b-flm":
                raise ValueError(f"Expected Gemma 4 E4B FLM at line {number}")
            if active or run in seen or (session != previous and session in sessions):
                raise ValueError(f"Overlapping or repeated trial at line {number}")
            seen.add(run)
            active, previous = run, session
            steps = []
            continue
        if not line.startswith(("turn ", "step ")):
            continue
        match = _RECORD.match(line)
        if not match or (match[1] or match[2]) != active:
            raise ValueError(f"Unexpected sidecar record at line {number}")
        record = json.loads(match[3])
        if match[1]:
            # The native model_calls count omits llm_error steps.
            index = record.get("step")
            if record.get("kind") != "llm" or type(index) is not int or index != 1:
                raise ValueError(f"Unexpected step at line {number}")
            steps.append(record)
            continue
        if record.get("model_calls") != len(steps) or record.get("tool_calls") != 0:
            raise ValueError(f"Missing model calls or a tool ran near line {number}")
        if record.get("outcome") == "cancelled" and steps:
            raise ValueError(f"Stop after a completed model call near line {number}")
        if record.get("outcome") == "answered":
            if len(steps) != 1:
                raise ValueError(
                    f"Expected one model call for the reply near line {number}"
                )
            step = steps[0]
            chars = step.get("reply_chars")
            if (
                type(chars) is not int
                or chars <= 0
                or step.get("finish_reason") != "stop"
                or step.get("llm_retries") != 0
                or step.get("rate_limited") != 0
            ):
                raise ValueError(
                    f"Empty, incomplete or retried reply near line {number}"
                )
        sessions[previous].append((record, steps))
        active = None
    if active or not sessions:
        raise ValueError("Empty or incomplete sidecar excerpt")
    return sessions


def _trial(turns: list, number: int) -> dict:
    if len(turns) not in (2, 3):
        raise ValueError(
            f"Trial {number} needs an essay, a follow-up and at most one warm-up"
        )
    primed = len(turns) == 3
    if primed and turns[0][0].get("outcome") != "answered":
        raise ValueError(f"Warm-up failed in trial {number}")
    essay = turns[-2][0].get("outcome")
    follow, calls = turns[-1]
    if essay not in ("answered", "cancelled") or follow.get("outcome") != "answered":
        raise ValueError(f"Essay or follow-up failed in trial {number}")
    call = calls[0]
    wait, elapsed = call.get("ttft_s"), follow.get("seconds")
    for duration in (wait, elapsed):
        if (
            type(duration) not in (float, int)
            or not math.isfinite(duration)
            or duration < 0
        ):
            raise ValueError(f"Missing or invalid timing in trial {number}")
    total, cached = call.get("input_tokens"), call.get("cached_tokens")
    if type(total) is not int or type(cached) is not int or not 0 <= cached <= total:
        raise ValueError(f"Missing or invalid cache counts in trial {number}")
    return {
        "history": "primed" if primed else "fresh",
        "case": "stop" if essay == "cancelled" else "control",
        "ttft_s": wait,
        "turn_s": elapsed,
        "input_tokens": total,
        "cached_tokens": cached,
    }


def summarize(lines: Iterable[str]) -> dict:
    """Keep every trial in log order and compare equal groups separately."""
    trials = [_trial(turns, i) for i, turns in enumerate(_sessions(lines).values(), 1)]
    groups = {}
    for history in ("fresh", "primed"):
        samples = {"stop": [], "control": []}
        for row in trials:
            if row["history"] == history:
                samples[row["case"]].append(row["ttft_s"])
        if len(samples["stop"]) != len(samples["control"]):
            raise ValueError(f"Need equal Stop and control trials for {history} chats")
        if samples["stop"]:
            groups[history] = {
                case: {"trials": len(values), "median_ttft_s": median(values)}
                for case, values in samples.items()
            }
    return {
        "scope": "Sidecar follow-ups. Zero cached tokens can mean missing usage.",
        "groups": groups,
        "trials": trials,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("excerpt", type=Path)
    args = parser.parse_args()
    try:
        with args.excerpt.open(encoding="utf-8-sig") as stream:
            report = summarize(stream)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
