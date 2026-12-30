# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The composer's spend meter and Settings count the same cloud turns.

Settings left failed turns out of the month, but the meter still listed each
one as a "stopped answer" whose cost is unknown: five turns on a model id that
does not exist read "0 stopped answer(s) here, 5 today".
"""

import pytest

from gaia.llm.inference_location import InferenceLocation
from gaia.ui import spending
from gaia.ui.usage import usage_report

from .test_spending_failed_turns import (  # noqa: F401  (fixture)
    FLASH,
    MISSING,
    _stream_turn,
    _StreamAgent,
    db,
)

_SINCE = "2000-01-01T00:00:00Z"


class _CloudAgent(_StreamAgent):
    """A stream agent whose turns are known to run in the cloud."""

    def _inference_location(self):
        return InferenceLocation(provider="fireworks", model=self.model_id, remote=True)


async def _meter(db, model_id, agent):  # noqa: F811
    await _stream_turn(db, model_id, agent)
    [session] = db.list_sessions()
    spend = spending.chat_spend(db, session["id"], model_id, _SINCE)
    return spend, spending.month_report(db)


def _cost_kind(db):  # noqa: F811
    [session] = db.list_sessions()
    [answer] = db.answer_costs(session_id=session["id"])
    return answer["cost"]["kind"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("complete_call", [False, True])
async def test_partial_cloud_turn_counts_toward_all_totals_and_the_limit(
    db, failed, complete_call  # noqa: F811
):
    known = {"input_tokens": 500_000, "cached_tokens": 50_000, "output_tokens": 40_000}

    class PartialAnswer(_CloudAgent):
        def process_query(self, message):
            self.calls += 1
            text = "Connection lost." if failed else "Ready."
            event = {"type": "answer", "content": text, "estimated": True}
            if failed:
                event["failed"] = True
            if complete_call:
                event["reported"] = known
            self.console._emit(event)
            return {"result": text}

    spend, month = await _meter(db, FLASH, PartialAnswer(FLASH))
    amount = spending.turn_cost(FLASH, **known) if complete_call else 0
    assert _cost_kind(db) == ("partial" if complete_call else "unreported")
    report = usage_report(db, 7)
    for row in (report["totals"]["cloud"], report["models"][0]):
        assert row["uncounted"] == row["unpriced"] == 1
        assert row["tokens_in"] == (known["input_tokens"] if complete_call else 0)
        assert row["tokens_cached"] == (known["cached_tokens"] if complete_call else 0)
        assert row["tokens_out"] == (known["output_tokens"] if complete_call else 0)
        assert row["usd"] == round(amount, 6)
    assert (month["turns"], month["unreported_turns"]) == (1, 1)
    assert month["total_usd"] == round(amount, 4)
    for period in ("chat", "today"):
        assert spend[period]["answers"] == spend[period]["unpriced_answers"] == 1
        assert spend[period]["usd"] == round(amount, 6)
    spending.set_limit(db, 0.01)
    assert bool(spending.limit_refusal(db, FLASH)) is complete_call


@pytest.mark.asyncio
@pytest.mark.parametrize("backend_error", [False, True])
async def test_an_empty_reply_with_billed_input_counts_once(
    db, monkeypatch, backend_error  # noqa: F811
):
    from gaia.ui import _chat_helpers

    class EmptyReply(_CloudAgent):
        def process_query(self, message):
            self.calls += 1
            return {"result": "", "input_tokens": 250000, "output_tokens": 0}

    async def check_backend(model):
        return "Disconnected." if backend_error else None

    monkeypatch.setattr(_chat_helpers, "_empty_answer_backend_problem", check_backend)
    spend, month = await _meter(db, FLASH, EmptyReply(FLASH))
    amount = spending.turn_cost(FLASH, 250000, 0)
    assert _cost_kind(db) == "estimate"
    assert (month["turns"], month["unreported_turns"]) == (1, 0)
    assert month["total_usd"] == round(amount, 4)
    for period in ("chat", "today"):
        assert spend[period]["answers"] == 1
        assert spend[period]["usd"] == round(amount, 6)


def test_partial_month_keeps_the_same_precision_as_the_chat(db):  # noqa: F811
    model = "fireworks.deepseek-v4p1-flash-1214"
    known = {"input_tokens": 54_000, "output_tokens": 1500, "cached_tokens": 26_000}
    spending.record_turn(db, model, {"estimated": True, "reported": known})
    month = spending.month_report(db)
    assert month["unreported_turns"] == 1
    # Rounding to four places here would turn a $0.005178 minimum into $0.0052.
    assert month["total_usd"] == 0.005178


def test_the_partial_flag_survives_reopening_a_database_from_before_the_meter(tmp_path):
    import sqlite3

    from gaia.ui.database import ChatDatabase

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "CREATE TABLE cloud_spend (id INTEGER PRIMARY KEY, created_at TEXT, "
            "month TEXT, model TEXT, provider TEXT, input_tokens INTEGER, "
            "output_tokens INTEGER, usd REAL)"
        )
        conn.execute(
            "INSERT INTO cloud_spend (month, model, provider, usd) VALUES (?,?,?,?)",
            (spending.current_month(), FLASH, "fireworks", 1.0),
        )
        conn.commit()
    finally:
        conn.close()
    store = ChatDatabase(str(path))
    counts = {"input_tokens": 100_000, "cached_tokens": 0, "output_tokens": 0}
    try:
        spending.record_turn(store, FLASH, {"estimated": True, "reported": counts})
    finally:
        store.close()
    store = ChatDatabase(str(path))
    try:
        month = spending.month_report(store)
        assert (month["turns"], month["unreported_turns"]) == (2, 1)
        assert month["total_usd"] == round(1 + spending.turn_cost(FLASH, **counts), 4)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_a_turn_that_failed_unanswered_is_in_neither_count(db):  # noqa: F811
    spend, month = await _meter(db, MISSING, _CloudAgent(MISSING))

    assert month["turns"] == 0
    assert (spend["chat"]["answers"], spend["chat"]["unpriced_answers"]) == (0, 0)
    assert (spend["today"]["answers"], spend["today"]["unpriced_answers"]) == (0, 0)
    assert _cost_kind(db) == "no_reply"


@pytest.mark.asyncio
async def test_a_failure_notice_is_in_neither_count(db):  # noqa: F811
    agent = _CloudAgent(MISSING, fail=False, failed_answer="HTTP 404.")
    spend, month = await _meter(db, MISSING, agent)

    assert month["turns"] == 0
    assert spend["today"]["unpriced_answers"] == 0


@pytest.mark.asyncio
async def test_a_turn_stopped_before_any_reply_is_in_neither_count(db):  # noqa: F811
    agent = _CloudAgent(FLASH, stop=True, fail=False)
    spend, month = await _meter(db, FLASH, agent)

    assert month["turns"] == 0
    assert spend["today"]["unpriced_answers"] == 0


@pytest.mark.asyncio
async def test_an_answer_stopped_partway_is_a_stopped_answer_in_both(
    db,  # noqa: F811
):
    agent = _CloudAgent(FLASH, say="The answer is", stop=True, fail=False)
    spend, month = await _meter(db, FLASH, agent)

    assert (month["turns"], month["unreported_turns"]) == (1, 1)
    assert (spend["chat"]["answers"], spend["chat"]["unpriced_answers"]) == (1, 1)
    assert _cost_kind(db) == "unreported"


def test_one_rule_decides_what_is_left_out():
    assert spending.never_answered(True, {}) is True
    assert spending.never_answered(True, {"input_tokens": 0, "output_tokens": 0})
    assert not spending.never_answered(True, {"input_tokens": 9, "output_tokens": 0})
    assert not spending.never_answered(False, {})
