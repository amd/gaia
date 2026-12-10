# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""delegate_task under load: 64 helpers, random failures, rate limits and Stops.

Every run is checked against the model's own ledger: each token the model
handed out is counted once, whether its helper finished, failed, was sent round
again after a rate limit, or was stopped with a call still in flight.
"""

from __future__ import annotations

import random
import threading
import time

import pytest

from gaia.agents.base.agent import TurnCancel

from .test_delegate_task import (  # noqa: F401  (the autouse fixture)
    _answer,
    _call,
    _delegate,
    _isolated,
    _Model,
    _no_helper_threads_left,
    _parent,
    _rate_limit,
    _text,
)


@pytest.fixture
def work(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    return root


ROW_STATES = {"waiting", "running", "ok", "partial", "failed"}


class _Ledger:
    """What the scripted model really spent, and how it misbehaves."""

    def __init__(self, seed: int):
        self.rng = random.Random(seed)
        self.lock = threading.Lock()
        self.spent_in = 0
        self.spent_out = 0
        self.turned_away = set()

    def respond(self, messages, _system, _kwargs):
        text = _text(messages)
        with self.lock:
            roll = self.rng.random()
            pause = self.rng.uniform(0, 0.02)
            tokens_in = self.rng.randrange(50, 5000)
            tokens_out = self.rng.randrange(1, 300)
            key = text[:400]
            first_time = key not in self.turned_away
            if roll < 0.12 and first_time:
                self.turned_away.add(key)
        time.sleep(pause)
        if roll < 0.12 and first_time:
            raise _rate_limit()
        if roll < 0.17:
            raise RuntimeError("model server went away")
        with self.lock:
            self.spent_in += tokens_in
            self.spent_out += tokens_out
        if roll < 0.22:
            return _answer("", prompt_tokens=tokens_in, completion_tokens=tokens_out)
        if "call_1" not in text and roll < 0.75:
            reply = _call("browse_directory", {"path": "."}, call_id="call_1")
            reply.stats.update(input_tokens=tokens_in, output_tokens=tokens_out)
            return reply
        return _answer("found", prompt_tokens=tokens_in, completion_tokens=tokens_out)


def _check_result(result, rows_seen, expected):
    helpers = result["helpers"]
    assert [h["id"] for h in helpers] == list(range(1, expected + 1))
    counts = {"ok": 0, "partial": 0, "failed": 0}
    stopped = 0
    for helper in helpers:
        counts[helper["status"]] += 1
        stopped += helper.get("reason") == "cancelled"
        if helper["status"] == "failed":
            assert helper["reason"] and "conclusion" not in helper
        else:
            assert helper["conclusion"]
        assert helper["input_tokens"] >= 0 and helper["output_tokens"] >= 0
    for key in ("input_tokens", "output_tokens"):
        assert result["usage"][key] == sum(h[key] for h in helpers)
    said = result["summary"]
    assert said.startswith(f"{counts['ok']} of {expected} helpers finished")
    assert (f", {stopped} stopped" in said) == bool(stopped)
    assert (f", {counts['failed'] - stopped} failed" in said) == bool(
        counts["failed"] - stopped
    )
    for rows in rows_seen:
        assert [row["id"] for row in rows] == list(range(1, expected + 1))
        for row in rows:
            assert row["status"] in ROW_STATES
            assert isinstance(row.get("tokens", 0), int) and row.get("tokens", 0) >= 0
    # The last rows sent are the result: nothing still shows as working.
    assert [row["status"] for row in rows_seen[-1]] == [h["status"] for h in helpers]


@pytest.mark.parametrize("seed, helpers, runs", [(0, 64, 3), (1, 16, 8), (2, 16, 8)])
def test_many_runs_with_failures_rate_limits_and_stops_keep_every_count_right(
    work, seed, helpers, runs
):
    # 17 KB each: one file a helper, or two once 64 helpers are all there are.
    for i in range(helpers * 2 if helpers == 64 else helpers):
        (work / f"note_{i:03d}.md").write_text("x" * 17000)
    ledger = _Ledger(seed)
    parent = _parent(work, max_helpers=helpers)
    stop_rng = random.Random(1000 + seed)
    for run in range(runs):
        rows_seen = []
        parent.console.report_phase = lambda _p, _m, **f: rows_seen.append(f["helpers"])
        parent._cancel_event = TurnCancel()
        stopper = None
        if run % 2:
            stopper = threading.Timer(
                stop_rng.uniform(0.02, 0.6), parent._cancel_event.set
            )
            stopper.start()
        try:
            result = _delegate(
                parent,
                _Model(ledger.respond),
                {"tasks": [{"task": f"Sum up run {run}", "paths": [str(work)]}]},
            )
        finally:
            if stopper is not None:
                stopper.cancel()
        _check_result(result, rows_seen, helpers)
        # A stopped helper ends at its next step; then every token is in the totals.
        _no_helper_threads_left(within_s=20)
        stats = parent.helper_stats()
        assert stats["input_tokens"] == ledger.spent_in, f"run {run}"
        assert stats["output_tokens"] == ledger.spent_out, f"run {run}"
        assert stats["runs"] == helpers * (run + 1)


def test_a_stop_at_any_moment_answers_quickly_and_leaves_no_thread(work):
    """Stop lands before the run, during it and as it ends, 20 times over."""
    for i in range(16):
        (work / f"note_{i:03d}.md").write_text("x" * 34000)
    ledger = _Ledger(99)
    parent = _parent(work, max_helpers=8)
    for run in range(20):
        parent.console.report_phase = lambda *_a, **_k: None
        parent._cancel_event = TurnCancel()
        stopper = threading.Timer(run * 0.02, parent._cancel_event.set)
        stopper.start()
        began = time.monotonic()
        try:
            result = _delegate(
                parent,
                _Model(ledger.respond),
                {"tasks": [{"task": "Sum up", "paths": [str(work)]}]},
            )
        finally:
            stopper.cancel()
        assert time.monotonic() - began < 10
        assert len(result["helpers"]) == 16
    _no_helper_threads_left(within_s=20)
    stats = parent.helper_stats()
    assert (stats["input_tokens"], stats["output_tokens"]) == (
        ledger.spent_in,
        ledger.spent_out,
    )


def test_sixty_four_helpers_are_built_one_at_a_time(work):
    """Each build takes the config file's lock; at once, some waited past its limit."""
    for i in range(128):
        (work / f"note_{i:03d}.md").write_text("x" * 17000)
    parent = _parent(work, max_helpers=64)
    building = {"now": 0, "peak": 0}
    lock = threading.Lock()
    build = parent._build_helper

    def slow_build():
        with lock:
            building["now"] += 1
            building["peak"] = max(building["peak"], building["now"])
        try:
            time.sleep(0.002)
            return build()
        finally:
            with lock:
                building["now"] -= 1

    parent._build_helper = slow_build
    result = _delegate(
        parent,
        _Model(lambda *_: _answer("done")),
        {"tasks": [{"task": "Sum up", "paths": [str(work)]}]},
    )
    # The scripted helpers answer without reading, which the evidence check reports.
    assert result["summary"].startswith("64 of 64 helpers finished")
    assert building["peak"] == 1


def test_helpers_waiting_their_turn_at_a_stop_are_never_built(work):
    for i in range(32):
        (work / f"note_{i:03d}.md").write_text("x" * 34000)
    parent = _parent(work, max_helpers=32)
    parent._cancel_event = TurnCancel()
    built = []
    build = parent._build_helper

    def slow_build():
        built.append(1)
        if len(built) == 2:
            parent._cancel_event.set()
        time.sleep(0.05)
        return build()

    parent._build_helper = slow_build
    result = _delegate(
        parent,
        _Model(lambda *_: _answer("done")),
        {"tasks": [{"task": "Sum up", "paths": [str(work)]}]},
    )
    assert len(result["helpers"]) == 32
    _no_helper_threads_left()
    assert len(built) == 2, "the thirty waiting on the lock saw the Stop first"
    never_began = [h for h in result["helpers"] if "steps" not in h]
    assert never_began and all("wall_s" not in h for h in never_began)
