# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import json

import pytest

from ._scripts import load


@pytest.fixture
def pp():
    return load("evaluate/perf_probe.py")


def _line(obj):
    return b"data: " + json.dumps(obj).encode()


def test_summarize_stream_times_the_first_token_and_reads_usage(pp):
    events = [
        (1.0, b""),
        (1.5, _line({"choices": [{"delta": {"role": "assistant"}}]})),
        (2.0, _line({"choices": [{"delta": {"content": "Hi"}}]})),
        (3.0, _line({"choices": [{"delta": {"content": "!"}}]})),
        (
            3.5,
            _line(
                {
                    "choices": [],
                    "usage": {"prompt_tokens": 900, "completion_tokens": 21},
                    "timings": {"prompt_per_second": 450.0, "cache_n": 800},
                }
            ),
        ),
        (3.6, b"data: [DONE]"),
    ]
    row = pp.summarize_stream(events, t0=0.5, end=4.0)
    assert row == {
        "ttft_s": 1.5,
        "total_s": 3.5,
        "prompt_tokens": 900,
        "gen_tokens": 21,
        "gen_tok_s": 10.5,
        "prompt_tok_s": 450.0,
        "cached_tokens": 800,
    }


def test_summarize_stream_with_no_tokens(pp):
    row = pp.summarize_stream([], t0=0.0, end=2.0)
    assert (row["ttft_s"], row["gen_tokens"], row["gen_tok_s"]) == (2.0, 0, None)


def test_pick_call_takes_the_request_closest_to_the_target(pp, tmp_path):
    calls = tmp_path / "calls.jsonl"
    sizes = [10, 300, 5000]
    calls.write_text(
        "\n".join(
            json.dumps({"request": {"messages": [{"content": "x" * n}], "id": n}})
            for n in sizes
        )
        + "\n",
        encoding="utf-8",
    )
    assert pp.pick_call(calls, target_chars=400)["id"] == 300
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="no recorded calls"):
        pp.pick_call(empty)
