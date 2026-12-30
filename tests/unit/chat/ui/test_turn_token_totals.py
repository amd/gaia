# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""An answer's token footer and step count describe the whole turn.

Lemonade's ``/stats`` only knows the most recent model call. A 19-step turn
that read 382k tokens used to show the last call's 33,872 → 572. These tests
run a real streaming turn and check the ``done`` event and the saved message,
which also carry the agent's own step count for the "N steps" summary.
"""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from gaia.ui import _chat_helpers as helpers
from gaia.ui._chat_helpers import _turn_inference_stats
from gaia.ui.database import ChatDatabase
from gaia.ui.models import ChatRequest
from gaia.ui.run_manager import RunManager

LAST_CALL = {
    "tokens_per_second": 255.2,
    "time_to_first_token": 1.253,
    "input_tokens": 33872,
    "output_tokens": 572,
}


class _TotalsAgent:
    """Answers once, reporting the turn's summed usage like the base agent."""

    def __init__(self, totals, steps=0):
        self.model_id = "M-GGUF"
        self.conversation_history = []
        self.indexed_files = set()
        self._cancel_event = None
        self.console = None
        self.totals = totals
        self.steps = steps

    def _register_tools(self):
        pass

    def process_query(self, _message):
        for n in range(1, self.steps + 1):
            self.console.print_step_header(n, 150)
        self.console.print_final_answer("Three invoices saved.", **self.totals)
        return {"result": "Three invoices saved."}


class _FakeStatsClient:
    def __init__(self, *_a, **_k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, *_a, **_k):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = dict(LAST_CALL)
        return resp


@pytest.fixture
def runtime():
    db = ChatDatabase(":memory:")
    helpers._agent_cache.clear()
    with (
        patch("gaia.ui.run_manager.run_manager", RunManager()),
        patch.object(helpers, "_agent_registry", None),
        patch.object(helpers, "_maybe_load_expected_model"),
        patch.object(helpers, "_maybe_update_session_title", AsyncMock()),
        patch("httpx.AsyncClient", _FakeStatsClient),
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.get_base_url",
            return_value="http://127.0.0.1:1",
        ),
    ):
        yield db
    helpers._agent_cache.clear()
    db.close()


async def _turn(db, agent):
    session = db.create_session(model="M-GGUF", agent_type="chat")
    helpers._store_agent(session["id"], "M-GGUF", [], agent, "chat")
    request = ChatRequest(session_id=session["id"], message="hi", stream=True)
    events = []

    async def consume():
        async for chunk in helpers._stream_chat_response(db, session, request):
            for line in chunk.splitlines():
                if line.startswith("data: "):
                    events.append(json.loads(line[len("data: ") :]))

    await asyncio.wait_for(consume(), timeout=15)
    done = [e for e in events if e.get("type") == "done"]
    assert len(done) == 1, events
    return session, done[0]


@pytest.mark.asyncio
async def test_done_and_saved_message_carry_turn_totals(runtime):
    db = runtime
    agent = _TotalsAgent({"total_tokens": 8212, "input_tokens": 382104}, steps=19)

    session, done = await _turn(db, agent)

    assert done["stats"]["input_tokens"] == 382104
    assert done["stats"]["output_tokens"] == 8212
    assert done["stats"]["steps"] == 19
    # The rate still comes from the backend's own measurement.
    assert done["stats"]["tokens_per_second"] == 255.2
    saved = db.get_messages(session["id"])[-1]
    stats = saved.get("stats") or saved.get("inference_stats")
    assert stats["input_tokens"] == 382104
    assert stats["output_tokens"] == 8212
    assert stats["steps"] == 19


@pytest.mark.asyncio
async def test_turn_without_counted_usage_shows_no_last_call_counts(runtime):
    db = runtime
    agent = _TotalsAgent({})

    _session, done = await _turn(db, agent)

    assert "input_tokens" not in done["stats"]
    assert "output_tokens" not in done["stats"]
    assert "steps" not in done["stats"]


def _step(n, ttft):
    """One model call's stats entry, as the base agent records it."""
    return {
        "role": "system",
        "content": {
            "type": "stats",
            "step": n,
            "performance_stats": {
                "time_to_first_token": ttft,
                "tokens_per_second": 40.0,
                "prompt_tokens": 9000,
                "completion_tokens": 50,
            },
        },
    }


class _MultiCallAgent(_TotalsAgent):
    """A three-call turn whose first call is slow and whose last call is fast."""

    def __init__(self, first_call_ttft, answer_ttft=None):
        totals = {"total_tokens": 150, "input_tokens": 27000}
        if answer_ttft is not None:
            totals["ttft_seconds"] = answer_ttft
        super().__init__(totals, steps=3)
        self.first_call_ttft = first_call_ttft

    def process_query(self, message):
        super().process_query(message)
        steps = [self.first_call_ttft, 0.4, 0.2]
        return {
            "result": "Three invoices saved.",
            "timing_summary": {"llm_seconds": 12.0, "llm_calls": 3},
            "conversation": [_step(n, t) for n, t in enumerate(steps, 1)],
        }


@pytest.mark.asyncio
async def test_footer_first_word_is_the_turns_first_call_not_lemonades_last(runtime):
    db = runtime
    # Lemonade's /stats says 1.253 s; the turn's first call took 9.5 s.
    agent = _MultiCallAgent(first_call_ttft=9.5, answer_ttft=9.8)

    session, done = await _turn(db, agent)

    assert done["stats"]["time_to_first_token"] == 9.5
    assert done["stats"]["performance"]["first_token_seconds"] == 9.5
    saved = db.get_messages(session["id"])[-1]
    stats = saved.get("stats") or saved.get("inference_stats")
    assert stats["time_to_first_token"] == 9.5


class _UnprintedAnswerAgent(_TotalsAgent):
    """Ends on an error exit: summed counts on the result, no answer event."""

    def process_query(self, _message):
        self.console.print_step_header(1, 150)
        self.console.print_step_header(2, 150)
        self.console.print_thought("Working out an answer.")
        return {
            "result": "Three invoices saved.",
            "input_tokens": 3000,
            "output_tokens": 300,
            "cached_tokens": 0,
            "steps_taken": 2,
        }


@pytest.mark.asyncio
async def test_turn_that_never_printed_its_answer_still_shows_its_totals(runtime):
    db = runtime
    agent = _UnprintedAnswerAgent({}, steps=0)

    session, done = await _turn(db, agent)

    assert done["stats"]["input_tokens"] == 3000
    assert done["stats"]["output_tokens"] == 300
    assert done["stats"]["steps"] == 2
    saved = db.get_messages(session["id"])[-1]
    stats = saved.get("stats") or saved.get("inference_stats")
    assert stats["input_tokens"] == 3000
    assert stats["output_tokens"] == 300
    assert stats["steps"] == 2


class _FireworksEmptyReplyAgent(_TotalsAgent):
    """A hosted turn that ran a tool, then ended with no reply text."""

    def _inference_location(self):
        from gaia.llm.inference_location import InferenceLocation

        return InferenceLocation("fireworks", "fireworks.glm-5p3-flash", remote=True)

    def process_query(self, _message):
        self.console.print_step_header(1, 150)
        self.console.print_tool_usage("slow_lookup")
        self.console.pretty_print_json({"status": "success"}, "Result")
        self.console.print_tool_complete()
        return {
            "result": "",
            "input_tokens": 1_000_000,
            "output_tokens": 1_000_000,
            "cached_tokens": 0,
            "steps_taken": 2,
        }


@pytest.mark.asyncio
async def test_an_empty_reply_on_a_hosted_model_prices_its_side_panel(runtime):
    db = runtime
    agent = _FireworksEmptyReplyAgent({}, steps=0)

    session, done = await _turn(db, agent)

    assert done["stats"]["input_tokens"] == 1_000_000
    assert done["stats"]["output_tokens"] == 1_000_000
    saved = db.get_messages(session["id"])[-1]
    stats = saved.get("stats") or saved.get("inference_stats")
    assert stats["input_tokens"] == 1_000_000
    assert stats["output_tokens"] == 1_000_000
    # The side panel prices the same totals the footer shows, at the
    # glm-5p3-flash card (0.15 uncached input, 0.50 output per million).
    summary = saved.get("turn_summary")
    assert summary["cost"] == {"kind": "estimate", "usd": 0.65}


class _TimedStepsAgent(_TotalsAgent):
    """A tool turn whose events carry no measured tool time of their own."""

    def process_query(self, _message):
        import time

        console = self.console
        console.print_processing_start(_message, 150, "M-GGUF")
        console.print_step_header(1, 150)
        console.print_thought("Let me look that up.")
        time.sleep(0.25)
        console.print_tool_usage("slow_lookup")
        time.sleep(0.35)
        console._emit(
            {
                "type": "tool_result",
                "tool": "slow_lookup",
                "summary": "Found it",
                "success": True,
            }
        )
        console.print_tool_complete()
        console.print_step_header(2, 150)
        console.print_thought("Now I know the answer.")
        time.sleep(0.2)
        console.print_final_answer(
            "The value is 42.", total_tokens=300, input_tokens=3000
        )
        return {"result": "The value is 42."}


@pytest.mark.asyncio
async def test_saved_steps_keep_their_durations_for_a_reopened_chat(runtime):
    db = runtime
    agent = _TimedStepsAgent({}, steps=0)

    session, _done = await _turn(db, agent)

    saved = db.get_messages(session["id"])[-1]
    from gaia.ui.utils import message_to_response

    steps = message_to_response(saved).agent_steps
    assert steps is not None
    by_type = {}
    for step in steps:
        by_type.setdefault(step.type, []).append(step)
    # The tool call ran about 0.35 s, though its result carried no time.
    tool = by_type["tool"][0]
    assert tool.latencyMs is not None and tool.latencyMs >= 250
    # The last stretch of reasoning ran about 0.2 s before the answer, with
    # no chunk after it to close it.
    thoughts = by_type["thinking"]
    last_thought = thoughts[-1]
    assert last_thought.latencyMs is not None and last_thought.latencyMs >= 120


@pytest.mark.asyncio
async def test_unmeasured_first_word_shows_nothing_not_lemonades_last(runtime):
    db = runtime
    # Not streamed: no call timed its first word, and the answer carries none.
    agent = _MultiCallAgent(first_call_ttft=0)

    session, done = await _turn(db, agent)

    assert not done["stats"]["performance"]["first_token_seconds"]
    assert "time_to_first_token" not in done["stats"]
    saved = db.get_messages(session["id"])[-1]
    stats = saved.get("stats") or saved.get("inference_stats")
    assert not stats.get("time_to_first_token")


class TestTurnInferenceStats:
    def test_last_call_counts_and_first_word_never_survive(self):
        merged = _turn_inference_stats(dict(LAST_CALL), {"type": "answer"})
        assert merged == {"tokens_per_second": 255.2}

    def test_first_word_comes_from_the_answer_event(self):
        merged = _turn_inference_stats(dict(LAST_CALL), {"ttft": 7.4567})
        assert merged["time_to_first_token"] == 7.457

    def test_unusable_answer_first_word_is_dropped(self):
        for ttft in (0, -1.0, float("nan"), float("inf"), True, "3"):
            assert _turn_inference_stats(None, {"ttft": ttft}) is None

    def test_turn_performance_overrides_the_answer_event(self):
        stats = helpers._with_turn_first_token(
            {"time_to_first_token": 9.8, "performance": {"first_token_seconds": 9.5}}
        )
        assert stats["time_to_first_token"] == 9.5

    def test_unmeasured_performance_keeps_the_answer_events_figure(self):
        stats = helpers._with_turn_first_token(
            {"time_to_first_token": 9.8, "performance": {"first_token_seconds": None}}
        )
        assert stats["time_to_first_token"] == 9.8

    def test_input_without_output_is_not_reported(self):
        merged = _turn_inference_stats(None, {"input_tokens": 500})
        assert merged is None

    def test_zero_and_invalid_counts_without_billable_usage_are_ignored(self):
        assert _turn_inference_stats(None, {"tokens": 0, "input_tokens": 0}) is None
        assert _turn_inference_stats(None, {"tokens": False, "input_tokens": 9}) is None
        assert _turn_inference_stats(None, {"tokens": "12"}) is None

    def test_an_explicit_zero_can_still_have_paid_input(self):
        last = {"cached_tokens": 5, "reported": {"input_tokens": 1}, "estimated": True}
        totals = {"input_tokens": 9, "output_tokens": 0}
        event = {"tokens": 0, "input_tokens": 9}
        assert _turn_inference_stats(last, event) == totals
        assert _turn_inference_stats(last, None, totals) == totals
        assert _turn_inference_stats(last, {"input_tokens": 9}) is None

    def test_totals_without_backend_stats(self):
        merged = _turn_inference_stats(None, {"tokens": 10, "input_tokens": 90})
        assert merged == {"output_tokens": 10, "input_tokens": 90}

    def test_no_answer_event_and_no_backend_is_none(self):
        assert _turn_inference_stats(None, None) is None

    def test_agent_step_count_rides_along(self):
        merged = _turn_inference_stats(None, {"steps": 10, "tools_used": 6})
        assert merged == {"steps": 10}
        assert _turn_inference_stats(None, {"steps": 0}) is None

    def test_result_totals_fill_in_when_no_answer_event_printed(self):
        # An error exit returns the turn's summed counts on its result but
        # never prints an answer event, so the footer would drop them.
        result = {
            "input_tokens": 3000,
            "output_tokens": 300,
            "cached_tokens": 0,
            "steps_taken": 2,
        }
        merged = _turn_inference_stats(dict(LAST_CALL), None, result)
        assert merged["input_tokens"] == 3000
        assert merged["output_tokens"] == 300
        assert merged["cached_tokens"] == 0
        assert merged["steps"] == 2
        # The backend's last-call rate still rides along, its counts do not.
        assert merged["tokens_per_second"] == 255.2

    def test_printed_answer_totals_win_over_the_result(self):
        result = {"input_tokens": 1, "output_tokens": 1, "steps_taken": 1}
        merged = _turn_inference_stats(
            None, {"tokens": 300, "input_tokens": 3000, "steps": 2}, result
        )
        assert merged == {"output_tokens": 300, "input_tokens": 3000, "steps": 2}


def test_every_screen_shows_the_turns_one_measured_speed():
    # /stats is another request's: only the turn's own measurement is kept.
    stats = {"tokens_per_second": 255.2, "output_tokens": 572}
    measured = {"generation_tokens_per_second": 48.6, "tokens_out": 400}
    short = {"generation_tokens_per_second": None, "tokens_out": 4}
    uncounted = {"generation_tokens_per_second": None, "tokens_out": None}

    def speed(perf):
        shown = helpers._with_turn_speed({**stats, "performance": perf})
        return shown.get("tokens_per_second")

    assert speed(measured) == 48.6
    assert speed(short) is None
    assert speed(uncounted) == 255.2
