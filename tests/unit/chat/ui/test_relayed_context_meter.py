# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Context panel and composer meter for chats relayed to the GAIA sidecar.

The sidecar measures its own agent and sends it on ``final.context``
(contract 2.21); the Agent UI streams it to the meter and serves it between
turns from ``GET /api/chat/context``.
"""

from __future__ import annotations

import asyncio

import pytest

import gaia.ui._chat_helpers as helpers
from gaia.ui import turn_insights
from gaia.ui.routers.chat import get_context_usage
from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import GAIA_PROFILE, context_supported
from gaia.ui.sse_handler import SSEOutputHandler

_USAGE = {"window": 65536, "used": 1234, "model": "Qwen4-35B-A3B-GGUF"}


def _events(handler):
    out = []
    while not handler.event_queue.empty():
        out.append(handler.event_queue.get_nowait())
    return out


@pytest.fixture(autouse=True)
def _clean():
    helpers._relayed_contexts.clear()
    yield
    helpers._relayed_contexts.clear()


def test_final_context_reaches_the_meter_before_the_answer():
    h = SSEOutputHandler()

    relay._dispatch_one(
        h, {"type": "final", "answer": "Paris.", "context": _USAGE}, GAIA_PROFILE
    )

    events = _events(h)
    assert [e["type"] for e in events] == ["context_usage", "answer"]
    assert events[0] == {"type": "context_usage", **_USAGE}
    assert h.relay_context == _USAGE


def test_a_live_measurement_reaches_the_meter_before_the_answer():
    """Contract 2.28: the sidecar measures at turn start; the relay forwards it.

    The relay's own cuts are turns the sidecar never saw, so they are added to
    its count here, exactly as the ``final`` copy does.
    """
    h = SSEOutputHandler()
    h.relay_hidden_turns = 2

    relay._dispatch_one(
        h,
        {
            "type": "context_usage",
            "window": 65536,
            "used": 900,
            "turns_in_view": 3,
            "turns_hidden": 0,
        },
        GAIA_PROFILE,
    )

    [meter] = _events(h)
    assert meter == {
        "type": "context_usage",
        "window": 65536,
        "used": 900,
        "turns_in_view": 3,
        "turns_hidden": 2,
    }
    assert h.relay_context["turns_hidden"] == 2


def test_running_cost_uses_the_whole_turn_but_context_tracks_one_call():
    h = SSEOutputHandler()
    model = "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast"

    def tick(prompt, inputs, cached, outputs):
        relay._dispatch_one(
            h,
            {
                "type": "context_usage",
                "window": 1048576,
                "used": prompt + 50,
                "measured": {"prompt_tokens": prompt, "model": model},
                "turn_usage": {
                    "input_tokens": inputs,
                    "cached_tokens": cached,
                    "output_tokens": outputs,
                },
            },
        )
        [event] = _events(h)
        assert event["used"] == prompt + 50
        assert "turn_usage" not in event
        assert "live" not in h.relay_context
        return event["live"]

    assert tick(80000, 80000, 0, 1000)["usd"] == 0.0315
    # The next request is shorter. Replayed counts must not be added again.
    live = tick(50000, 130000, 40000, 1500)
    assert live == {
        "start_tokens": 80000,
        "input_tokens": 130000,
        "cached_tokens": 40000,
        "output_tokens": 1500,
        "usd": 0.0363,
    }
    assert tick(50000, 130000, 40000, 1500) == live


@pytest.mark.parametrize(
    "model,counts",
    [
        ("amd.unknown", {"input_tokens": 100, "cached_tokens": 0, "output_tokens": 30}),
        ("fireworks.deepseek-v4p1-flash-1214", None),
        (
            "fireworks.deepseek-v4p1-flash-1214",
            {"input_tokens": 100, "cached_tokens": False, "output_tokens": 1},
        ),
        (
            "fireworks.deepseek-v4p1-flash-1214",
            {"input_tokens": 10**400, "cached_tokens": 0, "output_tokens": 1},
        ),
        (
            "fireworks.deepseek-v4p1-flash-1214",
            {"input_tokens": 100, "cached_tokens": 200, "output_tokens": 1},
        ),
    ],
)
def test_live_meter_does_not_invent_a_price(model, counts):
    h = SSEOutputHandler()
    relay._dispatch_one(
        h,
        {
            "type": "context_usage",
            "window": 1048576,
            "used": 130,
            "measured": {"prompt_tokens": 100, "model": model},
            "turn_usage": counts,
        },
    )
    [event] = _events(h)
    assert event["live"] == {"start_tokens": 100}


def test_a_boolean_does_not_set_the_starting_context():
    handler = SSEOutputHandler()
    assert relay._live_meter(handler, {"measured": {"prompt_tokens": True}}) == {}
    assert relay._live_meter(handler, {"measured": {"prompt_tokens": 420}}) == {
        "start_tokens": 420
    }


def test_saved_context_never_keeps_the_transient_estimate():
    h = SSEOutputHandler()
    context = {"window": 65536, "used": 900, "turns_in_view": 3}
    dirty = {**context, "live": {"usd": 0.15}, "turn_usage": {"input_tokens": 300}}
    relay._dispatch_one(
        h, {"type": "final", "answer": "Done.", "context": dirty}, GAIA_PROFILE
    )
    assert h.relay_context == context
    assert _events(h)[0] == {"type": "context_usage", **context}


def test_a_failed_final_does_not_leave_the_live_guess_in_the_meter():
    """A pre-answer estimate is not the failed turn's usage; ``final`` has none.

    The live event itself stands (it was true when streamed), but the turn's
    recorded meter must not show the guess as its result.
    """
    h = SSEOutputHandler()

    relay._dispatch_one(
        h,
        {"type": "context_usage", "window": 65536, "used": 900, "turns_in_view": 3},
        GAIA_PROFILE,
    )
    relay._dispatch_one(
        h,
        {"type": "final", "answer": "The model server went away.", "failed": True},
        GAIA_PROFILE,
    )

    events = _events(h)
    assert [e["type"] for e in events] == ["context_usage", "answer"]
    assert events[1]["failed"] is True
    assert h.relay_context is None


def test_a_live_estimate_does_not_survive_a_context_error():
    """A live hint is not the turn's result: a failed measurement wins.

    The sequence is the one the reviewer reported: ``context_usage`` first,
    then ``final`` carrying ``context_error``. The estimate must not outrank
    the explanation when the turn's meter is recorded.
    """
    h = SSEOutputHandler()

    relay._dispatch_one(
        h,
        {"type": "context_usage", "window": 65536, "used": 900, "turns_in_view": 3},
        GAIA_PROFILE,
    )
    relay._dispatch_one(
        h,
        {"type": "final", "answer": "Paris.", "context_error": "tokenizer exploded"},
        GAIA_PROFILE,
    )

    assert [e["type"] for e in _events(h)] == ["context_usage", "answer"]
    assert h.relay_context is None
    assert h.relay_context_error == "tokenizer exploded"
    helpers.record_relayed_context(
        "s8096",
        h.relay_context,
        helpers.relayed_context_reason(GAIA_PROFILE, "2.28", h),
        helpers.relayed_context_reason_code(GAIA_PROFILE, "2.28", h),
        helpers.relayed_context_reason_detail(GAIA_PROFILE, "2.28", h),
    )
    assert helpers.relayed_context("s8096") == {
        "reason": "tokenizer exploded",
        "reason_code": "measurement_failed",
        "reason_detail": "tokenizer exploded",
    }


def test_a_context_error_is_kept_not_streamed():
    h = SSEOutputHandler()

    relay._dispatch_one(
        h,
        {"type": "final", "answer": "Paris.", "context_error": "tokenizer exploded"},
        GAIA_PROFILE,
    )

    assert [e["type"] for e in _events(h)] == ["answer"]
    assert h.relay_context is None
    assert h.relay_context_error == "tokenizer exploded"


def test_an_old_agents_final_changes_nothing():
    h = SSEOutputHandler()

    relay._dispatch_one(h, {"type": "final", "answer": "Paris."}, GAIA_PROFILE)

    assert [e["type"] for e in _events(h)] == ["answer"]
    assert h.relay_context is None and h.relay_context_error is None


def test_turns_the_relay_left_out_count_as_hidden():
    """The sidecar measures only the turns it was sent; the rest are hidden too.

    In v0.26.0-rc18 a 71-turn chat lost turns 1-22 from the model's view at
    turn 35 while the meter said none were hidden, so the model denied facts
    the user gave in turn 1 and nothing on screen explained why.
    """
    h = SSEOutputHandler()
    h.relay_hidden_turns = 22
    measured = {**_USAGE, "turns_in_view": 13, "turns_hidden": 0}

    relay._dispatch_one(
        h, {"type": "final", "answer": "Paris.", "context": measured}, GAIA_PROFILE
    )

    [meter] = [e for e in _events(h) if e["type"] == "context_usage"]
    assert meter["turns_hidden"] == 22
    assert meter["turns_in_view"] == 13
    assert h.relay_context["turns_hidden"] == 22


def _turn(i: int, chars: int) -> list:
    return [
        {"role": "user", "content": f"question {i}"},
        {"role": "assistant", "content": "x" * chars},
    ]


def test_the_relay_records_how_many_turns_it_left_out(monkeypatch):
    from gaia.agents.base import history

    turns = [_turn(i, 4000) for i in range(10)]
    # Exactly the cost of the five newest turns: they fit, a sixth does not.
    budget = sum(history.turn_cost(t) for t in turns[5:])
    monkeypatch.setattr(history, "relayed_history_budget", lambda *a, **k: budget)
    monkeypatch.setattr(helpers, "_ui_cloud_provider", lambda model: None)
    h = SSEOutputHandler()

    kept = helpers._relayed_turns(turns, "m", "q", h, None)

    assert h.relay_hidden_turns == len(turns) - len(kept) > 0
    cut = [e for e in _events(h) if e.get("status") == "history_cut"]
    assert cut and cut[0]["turns"] == h.relay_hidden_turns


def test_the_text_history_relay_records_how_many_turns_it_left_out(monkeypatch):
    """An agent on contract 2.21-2.24 measures context but takes text pairs."""
    from gaia.agents.base import history

    pairs = [(f"question {i}", "x" * 4000) for i in range(10)]
    budget = sum(history.turn_cost(_turn(i, 4000)) for i in range(5))
    monkeypatch.setattr(history, "relayed_history_budget", lambda *a, **k: budget)
    monkeypatch.setattr(helpers, "_ui_cloud_provider", lambda model: None)
    h = SSEOutputHandler()

    context = helpers._relayed_history(pairs, "m", "q", h, None)

    assert h.relay_hidden_turns == len(pairs) - len(context) // 2 > 0


@pytest.mark.parametrize("fits", [10, 5])
def test_the_relay_tells_the_model_only_when_it_left_turns_out(monkeypatch, fits):
    """rc18: the chat said older messages were out of view; the model denied them."""
    from gaia.agents.base import history

    turns = [_turn(i, 4000) for i in range(10)]
    stored = [[dict(m) for m in turn] for turn in turns]
    budget = sum(history.turn_cost(t) for t in turns[:fits])
    monkeypatch.setattr(history, "relayed_history_budget", lambda *a, **k: budget)
    monkeypatch.setattr(helpers, "_ui_cloud_provider", lambda model: None)
    h, h_text = SSEOutputHandler(), SSEOutputHandler()

    kept = helpers._relayed_turns(turns, "m", "q", h, None)
    pairs = [(turn[0]["content"], turn[1]["content"]) for turn in turns]
    context = helpers._relayed_history(pairs, "m", "q", h_text, None)

    hidden = len(turns) - len(kept)
    assert (hidden > 0) == (fits < len(turns))
    assert h.relay_hidden_turns == h_text.relay_hidden_turns == hidden
    sent = [m["content"] for turn in kept for m in turn]
    for texts in (sent, [m["content"] for m in context]):
        noted = [t for t in texts if history.HIDDEN_TURNS_NOTE in t]
        assert len(noted) == (1 if hidden else 0)
        if hidden:
            assert texts[0] == f"{history.HIDDEN_TURNS_NOTE}\n\nquestion {hidden}"
    assert turns == stored


def test_history_exactly_at_budget_hides_nothing():
    from gaia.agents.base import history

    turns = [_turn(i, 4000) for i in range(6)]
    budget = sum(history.turn_cost(t) for t in turns)

    assert history.fit_turns(turns, budget) == turns
    # One token over evicts down to half the budget, oldest first.
    over = history.fit_turns(turns, budget - 1)
    assert over[1:] == turns[len(turns) - len(over) + 1 :]
    assert over[0][1] == turns[len(turns) - len(over)][1]
    assert over[0][0]["content"].startswith(history.HIDDEN_TURNS_NOTE)
    assert sum(history.turn_cost(t) for t in over) <= (budget - 1) // 2


@pytest.mark.parametrize(
    "version, expected",
    [("2.21", True), ("2.22", True), ("2.20", False), (None, False), ("junk", False)],
)
def test_context_floor_is_2_21(version, expected):
    assert context_supported(GAIA_PROFILE, version) is expected


def test_a_turn_without_a_measurement_keeps_the_last_one():
    helpers.record_relayed_context("s1", _USAGE, None)
    helpers.record_relayed_context("s1", None, None)  # an error or a Stop

    assert helpers.relayed_context("s1") == {"usage": _USAGE}


def test_a_reason_replaces_a_missing_measurement_and_forget_clears_it():
    helpers.record_relayed_context("s1", None, "too old")
    assert helpers.relayed_context("s1") == {"reason": "too old"}

    helpers.forget_relayed_context("s1")
    assert helpers.relayed_context("s1") is None


class _DB:
    def __init__(self, answered=True):
        self.answered = answered

    def get_session(self, session_id):
        return {"id": session_id}

    def latest_message_id(self, session_id, role=None):
        return 7 if self.answered else None


def _get(session_id, db=None):
    return asyncio.run(get_context_usage(session_id, db or _DB()))


def test_the_endpoint_serves_a_relayed_chats_measurement(monkeypatch):
    monkeypatch.setattr(helpers, "cached_session_agent", lambda sid: None)
    helpers.record_relayed_context("s1", _USAGE, None)

    assert _get("s1") == {"available": True, **_USAGE}


def test_the_endpoint_names_an_old_agent_instead_of_a_restart(monkeypatch):
    monkeypatch.setattr(helpers, "cached_session_agent", lambda sid: None)
    helpers.record_relayed_context(
        "s1",
        None,
        helpers.relayed_context_reason(GAIA_PROFILE, "2.20", SSEOutputHandler()),
        helpers.relayed_context_reason_code(GAIA_PROFILE, "2.20"),
    )

    body = _get("s1")

    assert body == {
        "available": False,
        "reason": GAIA_PROFILE.context_upgrade_message,
        "reason_code": "agent_too_old",
    }


def test_an_agents_own_error_gets_the_measurement_failed_code(monkeypatch):
    """An agent's failed measurement is coded, with its text kept as detail."""
    monkeypatch.setattr(helpers, "cached_session_agent", lambda sid: None)
    h = SSEOutputHandler()
    h.relay_context_error = (
        "GAIA couldn't measure this chat's context: tokenizer exploded"
    )
    assert helpers.relayed_context_reason_code(GAIA_PROFILE, "2.21", h) == (
        "measurement_failed"
    )
    assert helpers.relayed_context_reason_detail(GAIA_PROFILE, "2.21", h) == (
        "tokenizer exploded"
    )
    helpers.record_relayed_context(
        "s1",
        None,
        h.relay_context_error,
        helpers.relayed_context_reason_code(GAIA_PROFILE, "2.21", h),
        helpers.relayed_context_reason_detail(GAIA_PROFILE, "2.21", h),
    )

    assert _get("s1") == {
        "available": False,
        "reason": "GAIA couldn't measure this chat's context: tokenizer exploded",
        "reason_code": "measurement_failed",
        "reason_detail": "tokenizer exploded",
    }


@pytest.mark.parametrize(
    "error, code, detail",
    [
        (None, None, None),
        (
            "No context usage measurement was available for this turn.",
            "not_reported",
            None,
        ),
        (
            "Not available yet: gaiacpp doesn't report what fills its context.",
            "not_reported",
            None,
        ),
        (
            "GAIA couldn't measure this chat's context: it did not finish within 15s.",
            "measurement_failed",
            "it did not finish within 15s.",
        ),
        ("tokenizer exploded", "measurement_failed", "tokenizer exploded"),
    ],
)
def test_the_relayed_reason_code_names_the_agents_own_error(error, code, detail):
    h = SSEOutputHandler()
    h.relay_context_error = error

    assert helpers.relayed_context_reason_code(GAIA_PROFILE, "2.27", h) == code
    assert helpers.relayed_context_reason_detail(GAIA_PROFILE, "2.27", h) == detail


def test_an_old_agent_keeps_the_upgrade_code_over_its_own_error():
    h = SSEOutputHandler()
    h.relay_context_error = "tokenizer exploded"

    assert helpers.relayed_context_reason_code(GAIA_PROFILE, "2.20", h) == (
        "agent_too_old"
    )
    assert helpers.relayed_context_reason_detail(GAIA_PROFILE, "2.20", h) is None


@pytest.mark.parametrize(
    "answered, code",
    [(True, "remeasure_next_turn"), (False, "not_answered_yet")],
)
def test_the_endpoints_own_reasons_carry_a_code(monkeypatch, answered, code):
    """Each reason GAIA writes has a stable code the Agent UI translates."""
    monkeypatch.setattr(helpers, "cached_session_agent", lambda sid: None)

    body = _get("s1", _DB(answered=answered))

    assert body["available"] is False
    assert body["reason_code"] == code
    assert body["reason"]


def test_the_sidecar_payload_has_every_field_the_panel_reads(monkeypatch):
    """The real measurement on a bare agent: the shape the sidecar sends."""

    class _Agent:
        system_prompt = "You are GAIA."
        _openai_tools = [{"type": "function", "function": {"name": "read_file"}}]
        _tools_registry = {"read_file": object(), "write_file": object()}
        model_id = "Qwen4-35B-A3B-GGUF"

    def no_server(base_url, headers):
        raise ConnectionError("no Lemonade in unit tests")

    monkeypatch.setattr(turn_insights, "_lemonade", lambda: ("http://127.0.0.1:1", {}))
    monkeypatch.setattr(turn_insights, "_loaded_chat_model", no_server)
    turns = [
        [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello!"}]
    ]

    usage = turn_insights.panel_context(_Agent(), turns, _Agent.model_id)

    for key in (
        "window",
        "used",
        "system",
        "tools",
        "history",
        "categories",
        "tool_loading",
        "model",
    ):
        assert key in usage, key
    assert usage["model"] == "Qwen4-35B-A3B-GGUF"
    assert usage["window"] > 0
    assert usage["turns_in_view"] == 1
    assert sum(c["tokens"] for c in usage["categories"]) == usage["used"]
    assert usage["tokenizer"]["exact"] is False


@pytest.mark.parametrize(
    "api_version, error, expected",
    [
        ("2.20", None, GAIA_PROFILE.context_upgrade_message),
        ("2.20", "tokenizer exploded", GAIA_PROFILE.context_upgrade_message),
        ("2.21", None, None),
        ("2.21", "tokenizer exploded", "tokenizer exploded"),
    ],
)
def test_the_dispatch_names_an_old_agent_or_the_agents_own_error(
    api_version, error, expected
):
    """The gate _dispatch_sidecar_query records with (#5746 review)."""
    h = SSEOutputHandler()
    h.relay_context_error = error

    assert helpers.relayed_context_reason(GAIA_PROFILE, api_version, h) == expected


def test_the_tokenizer_count_stops_at_its_deadline(monkeypatch):
    """An abandoned exact count sends nothing more to a busy server."""
    import time

    sent = []

    class _Client:
        def __init__(self, *a, **k):
            pass

        def post(self, url, json=None, timeout=None):
            sent.append(timeout)
            raise AssertionError("no request may go out after the deadline")

        def close(self):
            pass

    import httpx

    monkeypatch.setattr(httpx, "Client", _Client)
    counter = turn_insights.ModelTokenCounter(
        "http://x", {}, deadline=time.monotonic() - 1
    )

    with pytest.raises(TimeoutError):
        counter("some text")
    assert sent == []


def test_turns_both_sides_left_out_add_up_once():
    """The sidecar's own cuts and the relay's are different turns; both count."""
    h = SSEOutputHandler()
    h.relay_hidden_turns = 22
    measured = {**_USAGE, "turns_in_view": 10, "turns_hidden": 3}

    relay._dispatch_one(
        h, {"type": "final", "answer": "Paris.", "context": measured}, GAIA_PROFILE
    )

    [meter] = [e for e in _events(h) if e["type"] == "context_usage"]
    assert meter["turns_hidden"] == 25
    assert measured["turns_hidden"] == 3  # the sidecar's event is not mutated


def test_a_relay_that_left_nothing_out_passes_the_measurement_through():
    h = SSEOutputHandler()
    measured = {**_USAGE, "turns_in_view": 4, "turns_hidden": 1}

    relay._dispatch_one(
        h, {"type": "final", "answer": "Paris.", "context": measured}, GAIA_PROFILE
    )

    assert h.relay_context == measured


def test_every_reason_code_matches_its_english_in_the_agent_ui(monkeypatch):
    """The UI translates a code only while its English matches the backend's."""
    import re
    from pathlib import Path

    en = (
        Path(__file__).resolve().parents[4]
        / "src/gaia/apps/webui/src/i18n/locales/en.ts"
    ).read_text(encoding="utf-8")
    monkeypatch.setattr(helpers, "cached_session_agent", lambda sid: None)
    helpers.record_relayed_context(
        "old",
        None,
        GAIA_PROFILE.context_upgrade_message,
        helpers.relayed_context_reason_code(GAIA_PROFILE, "2.20"),
    )
    bodies = [_get("old"), _get("s1", _DB(answered=True)), _get("s1", _DB(False))]

    for body in bodies:
        match = re.search(
            rf"'ctx\.reason\.{body['reason_code']}': '((?:[^'\\]|\\.)*)'", en
        )
        assert match, body["reason_code"]
        assert match.group(1).replace("\\'", "'") == body["reason"]

    native = SSEOutputHandler()
    native.relay_context_error = helpers._NATIVE_CONTEXT_ERROR
    helpers.record_relayed_context(
        "native",
        None,
        native.relay_context_error,
        helpers.relayed_context_reason_code(GAIA_PROFILE, "2.27", native),
        helpers.relayed_context_reason_detail(GAIA_PROFILE, "2.27", native),
    )
    assert _get("native")["reason_code"] == "not_reported"
    assert f"'ctx.nativeUnavailable': '{helpers._NATIVE_CONTEXT_ERROR}'" in en

    failed = SSEOutputHandler()
    failed.relay_context_error = (
        "GAIA couldn't measure this chat's context: tokenizer exploded"
    )
    helpers.record_relayed_context(
        "failed",
        None,
        failed.relay_context_error,
        helpers.relayed_context_reason_code(GAIA_PROFILE, "2.27", failed),
        helpers.relayed_context_reason_detail(GAIA_PROFILE, "2.27", failed),
    )
    body = _get("failed")
    assert body["reason_code"] == "measurement_failed"
    assert body["reason_detail"] == "tokenizer exploded"
    match = re.search(r"'ctx\.reason\.measurement_failed': '((?:[^'\\]|\\.)*)'", en)
    assert match, "measurement_failed"
    template = match.group(1).replace("\\'", "'")
    prefix, _, placeholder = template.partition("{detail}")
    assert placeholder == ""
    assert body["reason"] == prefix + body["reason_detail"]
    assert "'ctx.reason.unavailable':" in en


def test_the_native_context_error_matches_gaiacpps_message():
    """_NATIVE_CONTEXT_ERROR copies gaiacpp's kNoContextMeasure; keep them equal.

    If gaiacpp rewords its message, the relay would label the new text
    ``measurement_failed`` instead of ``not_reported`` and the panel would
    report a failure that never happened.
    """
    import re
    from pathlib import Path

    cpp = (
        Path(__file__).resolve().parents[4] / "cpp/agents/gaiacpp/sidecar.cpp"
    ).read_text(encoding="utf-8")
    match = re.search(r'kNoContextMeasure\s*=\s*"((?:[^"\\]|\\.)*)"', cpp)
    assert (
        match
    ), "kNoContextMeasure declaration not found in cpp/agents/gaiacpp/sidecar.cpp"
    assert match.group(1) == helpers._NATIVE_CONTEXT_ERROR


@pytest.mark.parametrize(
    "reason",
    [
        "No context usage measurement was available for this turn.",
        "Not available yet: gaiacpp doesn't report what fills its context.",
    ],
)
def test_gaiacpps_final_is_priced_on_what_the_model_wrote_and_names_the_missing_meter(
    reason,
):
    """gaiacpp's own ``final``: ``tokens`` is output only, and the meter gets a reason."""
    h = SSEOutputHandler()

    relay._dispatch_one(
        h,
        {
            "type": "final",
            "answer": "The launch code is 4471.",
            "context_error": reason,
            "usage": {
                "cached_tokens": 5280,
                "elapsed": 2.09,
                "input_tokens": 10938,
                "steps": 2,
                "tokens": 221,
                "tools_used": 1,
            },
        },
        GAIA_PROFILE,
    )

    [answer] = _events(h)
    stats = helpers._turn_inference_stats(None, answer)
    assert stats == {
        "output_tokens": 221,
        "input_tokens": 10938,
        "cached_tokens": 5280,
        "steps": 2,
    }
    helpers.record_relayed_context(
        "s-cpp",
        h.relay_context,
        helpers.relayed_context_reason(GAIA_PROFILE, "2.27", h),
        helpers.relayed_context_reason_code(GAIA_PROFILE, "2.27", h),
        helpers.relayed_context_reason_detail(GAIA_PROFILE, "2.27", h),
    )
    assert _get("s-cpp") == {
        "available": False,
        "reason": reason,
        "reason_code": "not_reported",
    }


@pytest.mark.parametrize(
    "measured_part",
    [{}, {"tokens": 10, "input_tokens": 1000, "cached_tokens": 120}],
)
def test_an_estimate_never_treats_outer_counts_as_reported(
    measured_part,
):
    h = SSEOutputHandler()
    relay._dispatch_one(
        h,
        {
            "type": "final",
            "answer": "Done.",
            "usage": {"steps": 2, "estimated": True, **measured_part},
        },
        GAIA_PROFILE,
    )
    [answer] = _events(h)
    assert helpers._turn_inference_stats(None, answer) == {
        "steps": 2,
        "estimated": True,
    }


@pytest.mark.parametrize("cached", [0, 120, -1, True, 1001, "0"])
def test_only_valid_reported_counts_pass_through_an_incomplete_turn(cached):
    reported = {"input_tokens": 1000, "output_tokens": 0, "cached_tokens": cached}
    h = SSEOutputHandler()
    relay._dispatch_one(
        h,
        {
            "type": "final",
            "answer": "Done.",
            "usage": {"estimated": True, "reported": reported, "input_tokens": 9999},
        },
        GAIA_PROFILE,
    )
    [answer] = _events(h)
    stats = helpers._turn_inference_stats(
        None, answer, {"input_tokens": 10000, "output_tokens": 100}
    )
    valid = type(cached) is int and 0 <= cached <= 1000
    assert stats == (
        {"estimated": True, "reported": reported} if valid else {"estimated": True}
    )
    assert helpers._usage_from_stats(stats)["reported"] == (reported if valid else {})


def test_a_live_report_from_gaiacpp_carries_the_panels_rows():
    """gaiacpp streams the load after each call; the session panel follows it."""
    h = SSEOutputHandler()
    # What gaiacpp's measuredContextUsage sends (cpp/src/context_load.cpp).
    live = {
        "type": "context_usage",
        "window": 1048576,
        "reply_reserve": 4096,
        "system": 3000,
        "skills": 0,
        "memory": 0,
        "tools": 40000,
        "tool_definitions": 6000,
        "documents": 0,
        "history": 300000,
        "query": 0,
        "thinking": 0,
        "history_budget": 0,
        "history_used": 0,
        "turns_in_view": 3,
        "turns_hidden": 0,
        "turns_summarized": 0,
        "at_risk": [],
        "at_risk_tokens": 0,
        "used": 430000,
        "estimated_used": 343000,
        "other": 87000,
        "measured": {"source": "lemonade", "prompt_tokens": 429000},
    }

    relay._dispatch_one(h, live, GAIA_PROFILE)

    event = h.event_queue.get_nowait()
    assert event["type"] == "context_usage"
    rows = {c["key"]: c["tokens"] for c in event["categories"]}
    assert sum(rows.values()) == event["used"]
    assert rows["tools"] == 6000
    assert rows["messages"] == 334000
