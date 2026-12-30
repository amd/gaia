# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Usage panel: the per-answer log, its back-fill, and the rollup."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.ui import usage
from gaia.ui.database import ChatDatabase, usage_row
from gaia.ui.dependencies import get_db
from gaia.ui.routers import usage as usage_router

pytestmark = pytest.mark.allow_network  # TestClient only; nothing leaves the machine


def perf(
    *,
    local=True,
    model="Qwen4-35B-A3B-GGUF",
    rate=48.0,
    first=1.2,
    tokens_in=20000,
    cached=15000,
    out=400,
    prompt=12000,
    usd=None,
    kind=None,
    loads=(),
    wall=10.0,
    model_s=7.0,
    tools=2.0,
    waiting=0.0,
):
    return {
        "model": model,
        "time": {
            "wall_seconds": wall,
            "model_seconds": model_s,
            "gaia_seconds": wall - model_s,
            "tool_seconds": tools,
            "waiting_seconds": waiting,
            "own_seconds": wall - model_s - tools - waiting,
        },
        "first_token_seconds": first,
        "prefill_tokens_per_second": 800.0,
        "generation_tokens_per_second": rate,
        "tokens_in": tokens_in,
        "tokens_cached": cached,
        "tokens_out": out,
        "last_prompt_tokens": prompt,
        "loads": [{"model": model, "seconds": s} for s in loads],
        "cost": {
            "kind": kind or ("local" if local else "estimate"),
            "usd": usd if usd is not None else (0.0 if local else 0.01),
        },
    }


def answer(db, session_id, performance, place="on your GPU"):
    return db.add_message(
        session_id,
        "assistant",
        "ok",
        inference_stats={
            "tokens_per_second": 1,
            "place": place,
            "performance": performance,
        },
    )


@pytest.fixture
def db():
    d = ChatDatabase(":memory:")
    yield d
    d.close()


@pytest.fixture
def chat(db):
    return db.create_session(title="t")["id"]


# ── The log ──────────────────────────────────────────────────────────────────


def test_a_measured_answer_is_logged_with_its_numbers(db, chat):
    msg = answer(db, chat, perf(loads=[12.5]))
    [row] = db.usage_turns_since("2000-01-01")
    assert row["message_id"] == msg
    assert row["local"] == 1 and row["place"] == "on your GPU"
    assert (row["tokens_in"], row["tokens_cached"], row["tokens_out"]) == (
        20000,
        15000,
        400,
    )
    assert row["generation_tps"] == 48.0 and row["first_token_seconds"] == 1.2
    assert row["load_seconds"] == 12.5 and row["prompt_tokens"] == 12000


def test_the_model_that_answered_is_logged_and_the_chat_model_kept(db):
    """#9856: sessions.model is the chat model; usage_turns.model is who answered."""
    chat = db.create_session(title="t", model="Qwen3.6-35B-A3B-GGUF")["id"]
    answer(db, chat, perf(local=False, model="fireworks.deepseek-v4p1-flash"))
    answer(db, chat, perf(model="Gemma-4-E4B-it-GGUF"))

    served = [row["model"] for row in db.usage_turns_since("2000-01-01")]
    assert sorted(served) == ["Gemma-4-E4B-it-GGUF", "fireworks.deepseek-v4p1-flash"]
    # Answering with another model never rewrites the model the chat is set to use.
    assert db.get_session(chat)["model"] == "Qwen3.6-35B-A3B-GGUF"


def test_an_answer_with_no_performance_record_is_not_logged(db, chat):
    db.add_message(chat, "assistant", "ok", inference_stats={"tokens_per_second": 9})
    db.add_message(chat, "user", "hi")
    assert db.usage_turns_since("2000-01-01") == []


def test_a_record_with_infinity_in_it_is_not_logged(db, chat):
    answer(db, chat, perf(rate=float("inf")))
    assert db.usage_turns_since("2000-01-01") == []


def test_a_count_too_large_to_store_still_saves_the_answer(db, chat):
    msg = answer(db, chat, perf(tokens_in=1e308, cached=1e308, out=5))
    [row] = db.usage_turns_since("2000-01-01")
    assert row["message_id"] == msg
    assert (row["tokens_in"], row["tokens_cached"], row["tokens_out"]) == (
        None,
        None,
        5,
    )


def test_a_private_chat_keeps_no_usage_record(db):
    private = db.create_session(title="p", private=True)["id"]
    answer(db, private, perf())
    assert db.usage_turns_since("2000-01-01") == []


def test_making_a_chat_private_forgets_its_usage(db, chat):
    other = db.create_session(title="o")["id"]
    answer(db, chat, perf())
    answer(db, other, perf())
    db.update_session(chat, private=True)
    assert [r["session_id"] for r in db.usage_turns_since("2000-01-01")] == [other]
    answer(db, chat, perf())
    assert len(db.usage_turns_since("2000-01-01")) == 1


def test_a_rewritten_answer_replaces_its_row_rather_than_adding_one(db, chat):
    first = answer(db, chat, perf(out=100))
    new_id = db.upsert_message(
        chat,
        first,
        "assistant",
        "better",
        inference_stats={"performance": perf(out=300)},
    )
    rows = db.usage_turns_since("2000-01-01")
    assert [(r["message_id"], r["tokens_out"]) for r in rows] == [(new_id, 300)]


def test_a_kept_retry_replaces_the_answer_it_replaced(db, chat):
    msg = answer(db, chat, perf(model="glm-5p3-flash", local=False))
    assert db.replace_answer(
        chat, msg, "kept", None, {"performance": perf(model="Qwen4-35B-A3B-GGUF")}
    )
    [row] = db.usage_turns_since("2000-01-01")
    assert (row["message_id"], row["model"], row["local"]) == (
        msg,
        "Qwen4-35B-A3B-GGUF",
        1,
    )


def test_the_history_survives_deleting_the_chat(db, chat):
    answer(db, chat, perf())
    assert db.delete_session(chat)
    assert len(db.usage_turns_since("2000-01-01")) == 1


def test_clearing_usage_leaves_the_chats(db, chat):
    answer(db, chat, perf())
    assert db.clear_usage() == 1
    assert db.usage_turns_since("2000-01-01") == []
    assert len(db.get_messages(chat)) == 1


def test_answers_saved_before_the_log_existed_are_filled_in_once(tmp_path):
    path = tmp_path / "chat.db"
    db = ChatDatabase(str(path))
    chat = db.create_session(title="t")["id"]
    private = db.create_session(title="p", private=True)["id"]
    answer(db, chat, perf())
    answer(db, private, perf())
    db.close()
    # An older database: no usage table at all.
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE usage_turns")
    conn.execute("DELETE FROM settings WHERE key = 'usage_log_filled_at'")
    conn.commit()
    conn.close()

    reopened = ChatDatabase(str(path))
    rows = reopened.usage_turns_since("2000-01-01")
    assert [r["session_id"] for r in rows] == [chat]
    reopened.close()


def test_a_cleared_history_is_not_filled_in_again_by_a_later_migration(tmp_path):
    path = tmp_path / "chat.db"
    db = ChatDatabase(str(path))
    chat = db.create_session(title="t")["id"]
    answer(db, chat, perf())
    assert db.clear_usage() == 1
    db.close()
    # A later version adds a schema object, so opening runs the migrations again.
    conn = sqlite3.connect(path)
    conn.execute("DROP INDEX idx_usage_turns_created")
    conn.commit()
    conn.close()

    reopened = ChatDatabase(str(path))
    assert reopened.usage_turns_since("2000-01-01") == []
    reopened.close()


def test_usage_row_needs_a_time_and_a_record():
    assert usage_row(1, "s", None, {"performance": perf()}) is None
    assert (
        usage_row(1, "s", "2026-11-30T10:00:00+00:00", {"place": "on your GPU"}) is None
    )
    assert usage_row(1, "s", "2026-11-30T10:00:00+00:00", "not a dict") is None


# ── The rollup ───────────────────────────────────────────────────────────────

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def at(db, chat, days_ago, performance, place="on your GPU"):
    msg = answer(db, chat, performance, place)
    stamp = (NOW - timedelta(days=days_ago)).isoformat()
    with db._transaction():
        db._conn.execute(
            "UPDATE usage_turns SET created_at = ? WHERE message_id = ?", (stamp, msg)
        )
    return msg


def test_report_totals_local_and_cloud_and_buckets_by_day(db, chat):
    at(db, chat, 0, perf(out=400))
    at(db, chat, 0, perf(out=600))
    at(
        db,
        chat,
        2,
        perf(
            local=False,
            model="glm-5p3-flash",
            usd=0.02,
            tokens_in=1000,
            cached=0,
            out=100,
        ),
        "via Fireworks AI",
    )
    at(db, chat, 40, perf())  # outside a 30-day window
    report = usage.usage_report(db, 30, now=NOW)
    assert report["days"] == 30 and len(report["by_day"]) == 30
    assert report["totals"]["local"]["answers"] == 2
    assert report["totals"]["local"]["tokens_out"] == 1000
    assert report["totals"]["cloud"]["usd"] == pytest.approx(0.02)
    today = report["by_day"][-1]
    assert today["local"]["answers"] == 2 and today["cloud"]["answers"] == 0


def test_report_never_adds_a_missing_count_as_zero(db, chat):
    at(db, chat, 0, perf(out=500))
    at(db, chat, 0, {**perf(), "tokens_out": None})
    local = usage.usage_report(db, 7, now=NOW)["totals"]["local"]
    assert (
        local["answers"] == 2 and local["uncounted"] == 1 and local["tokens_out"] == 500
    )


def test_a_cloud_turn_with_no_reply_is_not_an_answer(db, chat):
    at(db, chat, 0, perf(local=False, model="m", usd=0.01), "via Fireworks AI")
    answer(
        db,
        chat,
        {**perf(local=False, model="m"), "cost": {"kind": "no_reply"}},
        "via Fireworks AI",
    )
    cloud = usage.usage_report(db, 7, now=NOW)["totals"]["cloud"]
    assert cloud["answers"] == 1 and cloud["unpriced"] == 0


def test_an_answer_without_a_reuse_count_still_counts_its_tokens(db, chat):
    at(db, chat, 0, perf(tokens_in=1000, cached=600, out=50))
    at(db, chat, 0, {**perf(tokens_in=3000, out=70), "tokens_cached": None})
    local = usage.usage_report(db, 7, now=NOW)["totals"]["local"]
    assert local["uncounted"] == 0
    assert (local["tokens_in"], local["tokens_cached"], local["tokens_out"]) == (
        4000,
        600,
        120,
    )
    assert local["tokens_reuse_unknown"] == 3000


def test_report_counts_unpriced_cloud_answers_apart(db, chat):
    at(db, chat, 0, perf(local=False, model="m", usd=0.01), "via Fireworks AI")
    at(
        db,
        chat,
        0,
        {**perf(local=False, model="m"), "cost": {"kind": "unreported", "usd": None}},
        "via Fireworks AI",
    )
    cloud = usage.usage_report(db, 7, now=NOW)["totals"]["cloud"]
    assert cloud["usd"] == pytest.approx(0.01) and cloud["unpriced"] == 1


def test_usage_includes_the_known_part_of_a_partial_cloud_answer(db, chat):
    partial = perf(local=False, model="m", kind="partial", usd=0.005178)
    at(db, chat, 0, partial, "via Fireworks AI")
    report = usage.usage_report(db, 7, now=NOW)
    for row in (report["totals"]["cloud"], report["models"][0]):
        assert row["answers"] == row["unpriced"] == 1
        assert row["usd"] == pytest.approx(0.005178)
        # No reported subset here. A guess in the performance record can't count.
        assert row["uncounted"] == 1
        assert row["tokens_in"] == row["tokens_out"] == 0

    at(db, chat, 0, perf(local=False, model="m", usd=0.01), "via Fireworks AI")
    report = usage.usage_report(db, 7, now=NOW)
    for row in (report["totals"]["cloud"], report["models"][0]):
        assert row["answers"] == 2
        assert row["unpriced"] == 1
        assert row["usd"] == pytest.approx(0.015178)


def test_upgrade_preserves_a_measured_subtotal_as_incomplete(tmp_path):
    path = str(tmp_path / "partial.db")
    ChatDatabase(path).close()
    conn = sqlite3.connect(path)
    try:
        conn.execute("ALTER TABLE usage_turns DROP COLUMN partial_tokens")
        conn.executemany(
            "INSERT INTO usage_turns (message_id, created_at, session_id, model, "
            "local, tokens_in, tokens_out, usd, cost_kind, generation_tps) "
            "VALUES (?, ?, 's', 'm', 0, ?, ?, ?, ?, ?)",
            [
                (1, NOW.isoformat(), 54000, 1500, 0.005178, "partial", 2.0),
                (2, NOW.isoformat(), 1000, 100, 0.01, "estimate", 50.0),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    store = ChatDatabase(path)
    try:
        report = usage.usage_report(store, 7, now=NOW)
        # Only the complete answer has a trustworthy generation speed.
        assert report["models"][0]["tokens_per_second"] == 50.0
        for row in (report["totals"]["cloud"], report["models"][0]):
            assert row["answers"] == 2
            assert row["uncounted"] == row["unpriced"] == 1
            assert (row["tokens_in"], row["tokens_out"]) == (55000, 1600)
            assert row["usd"] == pytest.approx(0.015178)
    finally:
        store.close()


@pytest.mark.parametrize("local", [True, False])
def test_usage_tracks_partial_tokens_without_a_price(db, chat, local):
    values = perf(local=local, kind="local" if local else "unknown")
    values["cost"]["usd"] = None
    db.add_message(
        chat,
        "assistant",
        "ok",
        inference_stats={
            "performance": values,
            "estimated": True,
            "reported": {
                "input_tokens": 54000,
                "cached_tokens": 26000,
                "output_tokens": 1500,
            },
        },
    )
    report = usage.usage_report(db, 7)
    side = "local" if local else "cloud"
    model = report["models"][0]
    day = next(d[side] for d in report["by_day"] if d[side]["answers"])
    for row in (model, report["totals"][side], day):
        assert row["answers"] == row["uncounted"] == 1
        assert row["tokens_in"] == 54000
        assert row["tokens_cached"] == 26000
        assert row["tokens_out"] == 1500
    assert model["tokens_per_second"] is None
    assert model["unpriced"] == (0 if local else 1)
    assert model["usd"] == (None if local else 0)


def test_a_models_speed_is_weighted_by_the_tokens_it_wrote(db, chat):
    at(db, chat, 0, perf(rate=50.0, out=900))
    at(db, chat, 0, perf(rate=10.0, out=100))
    [model] = usage.usage_report(db, 7, now=NOW)["models"]
    # 1000 tokens over 18 s + 10 s, not the plain average of 30.
    assert model["tokens_per_second"] == pytest.approx(round(1000 / 28, 1))


def test_answers_too_short_to_time_are_left_out_of_every_speed(db, chat):
    at(db, chat, 0, perf(rate=50.0, out=900))
    before = usage.usage_report(db, 7, now=NOW)
    for _ in range(3):
        at(db, chat, 0, perf(rate=1581.0, out=4))
    after = usage.usage_report(db, 7, now=NOW)
    assert after["models"][0]["answers"] == 4
    assert after["models"][0]["tokens_per_second"] == 50.0
    assert after["speed_by_day"] == before["speed_by_day"]


def test_time_split_separates_loading_from_the_models_work(db, chat):
    at(db, chat, 0, perf(loads=[4.0], wall=10.0, model_s=7.0, tools=2.0))
    [model] = usage.usage_report(db, 7, now=NOW)["models"]
    assert model["time"] == {
        "answers": 1,
        "loading": 4.0,
        "model": 3.0,
        "tools": 2.0,
        "other": 1.0,
    }


def test_time_waiting_for_the_users_approval_is_not_counted_as_gaias(db, chat):
    at(db, chat, 0, perf(wall=40.0, model_s=7.0, tools=2.0, waiting=30.0))
    [model] = usage.usage_report(db, 7, now=NOW)["models"]
    assert model["time"]["other"] == 1.0


def test_speed_by_day_compares_answers_of_the_same_prompt_size_and_flags_a_drop(
    db, chat
):
    for d in range(10, 3, -1):
        at(db, chat, d, perf(rate=50.0, prompt=12000))
    at(db, chat, 2, perf(rate=38.0, prompt=12000))  # 24% below usual
    at(db, chat, 2, perf(rate=20.0, prompt=60000))  # a long prompt: another band
    [series] = usage.usage_report(db, 30, now=NOW)["speed_by_day"]
    assert series["prompt_band"] == "medium"
    last = series["days"][-1]
    assert last["tokens_per_second"] == 38.0 and last["slower"] is True
    assert all(not p["slower"] for p in series["days"][:-1])


def test_rate_cards_list_the_cheapest_input_first():
    cards = usage.rate_cards()
    assert cards == sorted(cards, key=lambda c: (c["input"], c["output"], c["model"]))
    assert all({"model", "input", "cached", "output"} <= set(c) for c in cards)


def test_only_the_panels_windows_are_accepted(db):
    with pytest.raises(ValueError, match="7, 30, 90"):
        usage.usage_report(db, 5, now=NOW)


def test_the_route_reports_and_clears(db, chat):
    answer(db, chat, perf())
    app = FastAPI()
    app.include_router(usage_router.router)
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)
    body = client.get("/api/usage?days=7").json()
    assert body["totals"]["local"]["answers"] == 1
    assert client.get("/api/usage?days=5").status_code == 422
    assert client.delete("/api/usage").json() == {"cleared": 1}
    assert client.get("/api/usage?days=7").json()["totals"]["local"]["answers"] == 0
