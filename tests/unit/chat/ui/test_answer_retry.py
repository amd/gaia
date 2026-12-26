# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

""" "Retry with…" asks another local model from the same evidence; keeping it continues the chat.

Also covers ``GET /api/chat/context/{id}``, the meter's source between turns.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from gaia.agents.base import history
from gaia.ui import _chat_helpers as helpers
from gaia.ui import answer_retry
from gaia.ui.database import ChatDatabase
from gaia.ui.routers import chat
from gaia.ui.turn_queue import turn_queue

pytestmark = pytest.mark.asyncio

CALL = {
    "id": "c1",
    "type": "function",
    "function": {"name": "query_documents", "arguments": "{}"},
}
TURN = [
    {"role": "user", "content": "What does the report say?"},
    {"role": "assistant", "content": "", "tool_calls": [CALL]},
    {
        "role": "tool",
        "tool_call_id": "c1",
        "name": "query_documents",
        "content": "Revenue rose 4%.",
    },
    {"role": "assistant", "content": "Revenue rose 4%."},
]
RETRIED = {
    "content": "The report says revenue grew 4%.",
    "stats": {
        "model": "Other-GGUF",
        "retried": True,
        "seconds": 12.5,
        "load_seconds": 9.0,
        "input_tokens": 300,
        "output_tokens": 9,
        "tokens_per_second": 40.0,
        "time_to_first_token": 0.2,
    },
}


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture(autouse=True)
def _clean():
    answer_retry._pending.clear()
    helpers._agent_cache.clear()
    yield
    answer_retry._pending.clear()
    helpers._agent_cache.clear()


@pytest.fixture(autouse=True)
def _local_catalog():
    """Lemonade lists the retry targets as local llama.cpp models."""
    from gaia.llm import lemonade_client as lc

    catalog = {
        "data": [
            {"id": "Other-GGUF", "recipe": "llamacpp"},
            {"id": "Small-GGUF", "recipe": "llamacpp"},
        ]
    }
    with patch.object(lc.LemonadeClient, "list_models", return_value=catalog):
        yield


def _http():
    # Only what create_app really puts on app.state: a stand-in attribute here
    # once hid a retry that crashed in the app.
    state = SimpleNamespace(session_locks={})
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _chat(db, *, recorded=True):
    session = db.create_session(model="M-GGUF", agent_type="gaia")
    db.add_message(session["id"], "user", "hello")
    db.add_message(
        session["id"],
        "assistant",
        "hi",
        model_messages=[
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ],
    )
    db.add_message(session["id"], "user", TURN[0]["content"])
    answer_id = db.add_message(
        session["id"],
        "assistant",
        TURN[-1]["content"],
        model_messages=TURN if recorded else None,
        inference_stats={
            "tokens_per_second": 20.0,
            "time_to_first_token": 0.4,
            "input_tokens": 800,
            "output_tokens": 5,
        },
    )
    return session["id"], answer_id


async def _retry(db, sid, mid, model="Other-GGUF"):
    with (
        patch.object(answer_retry, "answer_with", return_value=RETRIED) as asked,
        patch("gaia.llm.lemonade_client.resolve_ctx_size", return_value=32768),
    ):
        result = await chat.retry_with(
            chat.RetryWithRequest(session_id=sid, message_id=mid, model=model),
            _http(),
            db,
        )
    return result, asked


async def test_asks_the_other_model_from_the_same_evidence_without_its_answer(db):
    sid, mid = _chat(db)

    result, asked = await _retry(db, sid, mid)

    assert result["content"] == RETRIED["content"]
    model, messages = asked.call_args.args
    assert model == "Other-GGUF"
    assert messages[0]["role"] == "system"
    text = [m["content"] for m in messages]
    assert "hello" in text and "hi" in text  # earlier turns come along
    assert any("Revenue rose 4%." in t and "Recorded tool result" in t for t in text)
    # The original final answer is not shown to the model asked to replace it.
    assert messages[-1]["content"].startswith("[Recorded tool result")
    # Nothing in the chat changes until the user keeps an answer.
    assert db.get_message_record(sid, mid)["content"] == "Revenue rose 4%."


async def test_keeping_the_retry_continues_the_chat_from_it(db):
    sid, mid = _chat(db)
    await _retry(db, sid, mid)

    kept = await chat.choose_retry(
        chat.RetryChoiceRequest(session_id=sid, message_id=mid, keep="retry"), db
    )

    assert kept["kept"] == "retry"
    record = db.get_message_record(sid, mid)
    assert record["content"] == RETRIED["content"]
    assert record["inference_stats"]["model"] == "Other-GGUF"
    assert record["inference_stats"]["retried"] is True
    # The next turn's history replays the kept answer with the original evidence.
    turns = history.transcript_turns(db.get_context_messages(sid))
    assert turns[-1][:-1] == TURN[:-1]
    assert turns[-1][-1] == {"role": "assistant", "content": RETRIED["content"]}
    listed = db.get_messages(sid)[-1]
    assert listed["id"] == mid and listed["content"] == RETRIED["content"]


async def test_keeping_the_retry_keeps_the_turns_step_count_and_place(db):
    sid, mid = _chat(db)
    db._conn.execute(
        "UPDATE messages SET inference_stats = ? WHERE id = ?",
        (
            json.dumps(
                {"steps": 4, "place": "gpu", "tokens_per_second": 20.0, "model": "M"}
            ),
            mid,
        ),
    )
    await _retry(db, sid, mid)

    kept = await chat.choose_retry(
        chat.RetryChoiceRequest(session_id=sid, message_id=mid, keep="retry"), db
    )

    stats = db.get_message_record(sid, mid)["inference_stats"]
    assert (stats["steps"], stats["place"]) == (4, "gpu")
    # Measured by the retry, so the retry's numbers win.
    assert stats["model"] == "Other-GGUF"
    assert stats["tokens_per_second"] == RETRIED["stats"]["tokens_per_second"]
    assert kept["stats"] == stats


def test_deleting_a_chat_drops_its_open_comparison():
    from fastapi.testclient import TestClient

    from gaia.ui.server import create_app

    client = TestClient(create_app(db_path=":memory:"))
    sid = client.post("/api/sessions", json={}).json()["id"]
    answer_retry.store_pending(
        sid,
        answer_retry.PendingRetry(
            message_id=1,
            model="Other-GGUF",
            content="x",
            turn=[],
            recorded=False,
            stats={},
        ),
    )

    assert client.delete(f"/api/sessions/{sid}").status_code == 200
    assert answer_retry.take_pending(sid, 1) is None


async def test_keeping_the_original_changes_nothing(db):
    sid, mid = _chat(db)
    await _retry(db, sid, mid)

    kept = await chat.choose_retry(
        chat.RetryChoiceRequest(session_id=sid, message_id=mid, keep="original"), db
    )

    assert kept == {"kept": "original"}
    assert db.get_message_record(sid, mid)["content"] == "Revenue rose 4%."
    with pytest.raises(HTTPException) as exc:
        await chat.choose_retry(
            chat.RetryChoiceRequest(session_id=sid, message_id=mid, keep="retry"), db
        )
    assert exc.value.status_code == 404


async def test_a_text_only_turn_is_retried_from_its_question(db):
    sid, mid = _chat(db, recorded=False)

    _, asked = await _retry(db, sid, mid)
    messages = asked.call_args.args[1]
    assert messages[-1] == {"role": "user", "content": TURN[0]["content"]}

    await chat.choose_retry(
        chat.RetryChoiceRequest(session_id=sid, message_id=mid, keep="retry"), db
    )
    assert db.get_message_record(sid, mid)["model_messages"] is None


async def test_a_stopped_turn_with_an_added_message_is_retried_from_both(db):
    session = db.create_session(model="M-GGUF", agent_type="gaia")
    sid = session["id"]
    db.add_message(sid, "user", "Which primes are below 12?")
    db.add_message(sid, "user", "Only the odd ones, please.")
    mid = db.add_message(sid, "assistant", "3, 5, 7 and 11.")

    _, asked = await _retry(db, sid, mid)
    messages = asked.call_args.args[1]
    assert messages[-1] == {
        "role": "user",
        "content": "Which primes are below 12?\n\nOnly the odd ones, please.",
    }


async def test_only_the_latest_answer_can_be_retried(db):
    sid, mid = _chat(db)
    db.add_message(sid, "user", "another question")
    with pytest.raises(HTTPException) as exc:
        await _retry(db, sid, mid)
    assert exc.value.status_code == 409


async def test_a_cloud_model_is_refused(db):
    sid, mid = _chat(db)
    with patch(
        "gaia.llm.lemonade_client.cloud_model_provider", return_value="fireworks"
    ):
        with pytest.raises(HTTPException) as exc:
            await _retry(db, sid, mid, model="fireworks.some-model")
    assert exc.value.status_code == 400


async def test_a_discovered_cloud_model_is_refused(db):
    from gaia.llm import lemonade_client as lc

    sid, mid = _chat(db)
    lc.record_cloud_models({"data": [{"id": "opencode.big-model", "recipe": "cloud"}]})
    try:
        with pytest.raises(HTTPException) as exc:
            await _retry(db, sid, mid, model="opencode.big-model")
    finally:
        lc.record_cloud_models({"data": []})
    assert exc.value.status_code == 400


def _answered_by(db, sid, mid, model):
    db._conn.execute(
        "UPDATE messages SET inference_stats = ? WHERE id = ?",
        (json.dumps({"model": model}), mid),
    )


def _cloud(model_id, metadata=None):
    return model_id.split(".")[0] if "." in model_id else None


async def test_a_cloud_chat_can_retry_on_the_same_service(db):
    sid, mid = _chat(db)
    _answered_by(db, sid, mid, "fireworks.glm")
    with (
        patch("gaia.llm.lemonade_client.cloud_model_provider", side_effect=_cloud),
        patch("gaia.llm.local_only.cloud_blocked", return_value=False),
    ):
        result, asked = await _retry(db, sid, mid, model="fireworks.glm-flash")
    assert result["model"] == "fireworks.glm-flash"
    assert asked.call_args.args[0] == "fireworks.glm-flash"
    assert asked.call_args.kwargs == {"cloud": True}


async def test_a_cloud_chat_cannot_retry_on_another_service(db):
    sid, mid = _chat(db)
    _answered_by(db, sid, mid, "fireworks.glm")
    with (
        patch("gaia.llm.lemonade_client.cloud_model_provider", side_effect=_cloud),
        patch("gaia.llm.local_only.cloud_blocked", return_value=False),
        pytest.raises(HTTPException) as exc,
    ):
        await _retry(db, sid, mid, model="opencode.big")
    assert exc.value.status_code == 400


async def test_local_only_refuses_a_cloud_retry(db):
    sid, mid = _chat(db)
    _answered_by(db, sid, mid, "fireworks.glm")
    with (
        patch("gaia.llm.lemonade_client.cloud_model_provider", side_effect=_cloud),
        patch("gaia.llm.local_only.cloud_blocked", return_value=True),
        pytest.raises(HTTPException) as exc,
    ):
        await _retry(db, sid, mid, model="fireworks.glm-flash")
    assert exc.value.status_code == 400
    assert "Local only" in exc.value.detail


async def test_a_local_chat_still_runs_its_retry_locally(db):
    sid, mid = _chat(db)
    result, asked = await _retry(db, sid, mid)
    assert asked.call_args.kwargs == {"cloud": False}


async def test_an_unreadable_catalog_refuses_the_retry(db):
    from gaia.llm import lemonade_client as lc

    sid, mid = _chat(db)
    lc.record_cloud_models({"data": []})
    with patch.object(
        lc.LemonadeClient,
        "list_models",
        side_effect=lc.LemonadeClientError("connection refused"),
    ):
        with pytest.raises(HTTPException) as exc:
            await _retry(db, sid, mid, model="opencode.big-model")
    assert exc.value.status_code == 503


async def test_a_router_alias_is_refused(db):
    from gaia.llm import lemonade_client as lc

    sid, mid = _chat(db)
    payload = {"data": [{"id": "smart-router", "recipe": "collection.router"}]}
    lc.record_cloud_models({"data": []})
    with patch.object(lc.LemonadeClient, "list_models", return_value=payload):
        with pytest.raises(HTTPException) as exc:
            await _retry(db, sid, mid, model="smart-router")
    assert exc.value.status_code == 400


async def test_a_malformed_catalog_refuses_the_retry(db):
    from gaia.llm import lemonade_client as lc

    sid, mid = _chat(db)
    lc.record_cloud_models({"data": []})
    with patch.object(lc.LemonadeClient, "list_models", return_value=[]):
        with pytest.raises(HTTPException) as exc:
            await _retry(db, sid, mid, model="smart-router")
    assert exc.value.status_code == 503


async def test_a_turn_too_long_for_the_other_model_says_so(db):
    sid, mid = _chat(db)
    with (
        patch("gaia.llm.lemonade_client.resolve_ctx_size", return_value=4096),
        patch.object(answer_retry, "answer_with") as asked,
    ):
        with pytest.raises(HTTPException) as exc:
            await chat.retry_with(
                chat.RetryWithRequest(
                    session_id=sid, message_id=mid, model="Small-GGUF"
                ),
                _http(),
                db,
            )
    assert exc.value.status_code == 413
    assert "window" in exc.value.detail
    asked.assert_not_called()


async def test_retry_waits_for_a_running_turn(db):
    sid, mid = _chat(db)
    http = _http()
    lock = http.app.state.session_locks.setdefault(sid, asyncio.Lock())
    await lock.acquire()
    try:
        with pytest.raises(HTTPException) as exc:
            await chat.retry_with(
                chat.RetryWithRequest(
                    session_id=sid, message_id=mid, model="Other-GGUF"
                ),
                http,
                db,
            )
    finally:
        lock.release()
    assert exc.value.status_code == 409


async def test_context_is_unavailable_until_an_agent_has_answered(db):
    sid, _ = _chat(db)
    result = await chat.get_context_usage(sid, db)
    assert result["available"] is False
    assert result["reason"]


async def test_context_measures_the_chat_with_its_agent(db, monkeypatch):
    sid, _ = _chat(db)
    monkeypatch.setattr(history, "context_window", lambda _agent: 32768)
    agent = SimpleNamespace(
        model_id="M-GGUF", system_prompt="You are GAIA.", _openai_tools=[]
    )
    helpers._store_agent(sid, "M-GGUF", [], agent, "gaia")
    from gaia.ui import turn_insights

    monkeypatch.setattr(turn_insights, "_loaded_chat_model", lambda *_: "Other-GGUF")

    result = await chat.get_context_usage(sid, db)

    assert result["available"] is True
    assert result["window"] == 32768
    assert result["turns_in_view"] == 2
    assert result["documents"] > 0
    assert result["tokenizer"]["exact"] is False
    assert sum(c["tokens"] for c in result["categories"]) == result["used"]


async def test_context_for_an_unknown_chat_is_a_404(db):
    with pytest.raises(HTTPException) as exc:
        await chat.get_context_usage("missing", db)
    assert exc.value.status_code == 404


def _ask(post_body, stats_error=None, loaded=("other-gguf",), ask_error=None):
    from gaia.llm.lemonade_client import LemonadeClient

    sent = {}

    def chat_completions(self, model, messages, **kwargs):
        sent.update(base_url=self.base_url, model=model, messages=messages, **kwargs)
        if ask_error is not None:
            raise ask_error
        return post_body

    def health_check(self, timeout=None):
        sent["health_timeout"] = timeout
        return {"all_models_loaded": [{"model_name": m, "type": "llm"} for m in loaded]}

    def get_stats(self):
        if stats_error is not None:
            raise stats_error
        return {"tokens_per_second": 41.26, "time_to_first_token": 0.31}

    with (
        patch.object(LemonadeClient, "chat_completions", chat_completions),
        patch.object(LemonadeClient, "health_check", health_check),
        patch.object(LemonadeClient, "get_stats", get_stats),
        patch.object(helpers, "_maybe_load_expected_model") as load,
        patch(
            "gaia.llm.lemonade_manager.LemonadeManager.get_base_url",
            return_value="http://lem:8000/api/v1",
        ),
    ):
        result = answer_retry.answer_with(
            "Other-GGUF", [{"role": "user", "content": "q"}]
        )
    return result, sent, load


async def test_answer_with_loads_the_model_then_asks_it():
    result, sent, load = _ask(
        {
            "choices": [{"message": {"content": " An answer. "}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 30},
        }
    )
    load.assert_called_once_with("Other-GGUF")
    assert sent["base_url"] == "http://lem:8000/api/v1"
    assert sent["model"] == "Other-GGUF"
    assert sent["messages"] == [{"role": "user", "content": "q"}]
    assert sent["stream"] is False
    assert sent["max_completion_tokens"] == answer_retry.RETRY_MAX_TOKENS
    # Never let the client auto-load the model at Lemonade's own, smaller window.
    assert sent["auto_download"] is False
    assert sent["health_timeout"] == 5.0
    assert result["content"] == "An answer."
    assert result["stats"]["tokens_per_second"] == 41.3
    assert result["stats"]["output_tokens"] == 30
    assert result["stats"]["retried"] is True


async def test_an_answer_too_short_to_time_is_compared_without_a_speed():
    result, _sent, _load = _ask(
        {
            "choices": [{"message": {"content": "Yes"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        }
    )
    assert result["stats"]["tokens_per_second"] == 0


async def test_a_cloud_model_is_asked_without_loading_or_local_speed():
    from gaia.llm.lemonade_client import LemonadeClient

    sent = {}

    def chat_completions(self, model, messages, **kwargs):
        sent["model"] = model
        return {"choices": [{"message": {"content": "Cloud answer."}}]}

    with (
        patch.object(LemonadeClient, "chat_completions", chat_completions),
        patch.object(LemonadeClient, "health_check") as health,
        patch.object(LemonadeClient, "get_stats") as stats,
        patch.object(helpers, "_maybe_load_expected_model") as load,
        patch("gaia.daemon.broker_client.model_lease") as lease,
    ):
        result = answer_retry.answer_with(
            "fireworks.glm-flash", [{"role": "user", "content": "q"}], cloud=True
        )
    assert sent["model"] == "fireworks.glm-flash"
    assert result["content"] == "Cloud answer."
    assert result["stats"]["tokens_per_second"] == 0
    load.assert_not_called()
    lease.assert_not_called()
    health.assert_not_called()
    stats.assert_not_called()


async def test_an_empty_answer_is_an_error_not_a_blank_bubble():
    with pytest.raises(answer_retry.RetryError) as exc:
        _ask({"choices": [{"message": {"content": ""}}]})
    assert exc.value.status == 503
    assert "empty answer" in str(exc.value)


async def test_a_model_that_failed_to_load_is_an_error_not_a_smaller_window():
    with pytest.raises(answer_retry.RetryError) as exc:
        _ask({"choices": [{"message": {"content": "x"}}]}, loaded=("someone-else",))
    assert exc.value.status == 503
    assert "could not be loaded" in str(exc.value)


async def test_a_model_server_error_is_a_retry_error_not_a_500():
    from gaia.llm.lemonade_client import LemonadeClientError

    with pytest.raises(answer_retry.RetryError) as exc:
        _ask(None, ask_error=LemonadeClientError("status 500: boom"))
    assert exc.value.status == 503
    assert "Other-GGUF did not answer" in str(exc.value)
    assert "boom" in str(exc.value)


async def test_a_dropped_connection_is_a_retry_error_not_a_500():
    import requests

    with pytest.raises(answer_retry.RetryError) as exc:
        _ask(None, ask_error=requests.ConnectionError("refused"))
    assert exc.value.status == 503


async def test_an_unreachable_server_while_checking_the_load_says_so():
    from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

    def down(self, timeout=None):
        raise LemonadeClientError("Request failed: refused")

    with (
        patch.object(LemonadeClient, "health_check", down),
        patch.object(LemonadeClient, "chat_completions") as asked,
        patch.object(helpers, "_maybe_load_expected_model"),
    ):
        with pytest.raises(answer_retry.RetryError) as exc:
            answer_retry.answer_with("Other-GGUF", [{"role": "user", "content": "q"}])
    assert exc.value.status == 503
    assert "Could not reach the model server" in str(exc.value)
    asked.assert_not_called()


async def test_missing_speed_stats_still_return_the_answer():
    from gaia.llm.lemonade_client import LemonadeClientError

    result, _, _ = _ask(
        {"choices": [{"message": {"content": "An answer."}}]},
        stats_error=LemonadeClientError("Request failed with status 404"),
    )
    assert result["content"] == "An answer."
    assert result["stats"]["tokens_per_second"] == 0
    assert result["stats"]["time_to_first_token"] == 0


async def test_the_model_is_loaded_and_asked_under_one_slot_lease():
    from contextlib import contextmanager

    events = []

    @contextmanager
    def lease(model, **kwargs):
        events.append(("lease", model, kwargs.get("priority")))
        yield None
        events.append(("release", model))

    with patch("gaia.daemon.broker_client.model_lease", lease):
        _ask({"choices": [{"message": {"content": "An answer."}}]})
    assert events == [
        ("lease", "Other-GGUF", "interactive"),
        ("release", "Other-GGUF"),
    ]


def _load_failures():
    from gaia.daemon.broker_client import BrokerUnavailableError
    from gaia.llm.lemonade_client import InsufficientMemoryError

    return [
        InsufficientMemoryError("Other-GGUF needs 30 GB; close other apps"),
        helpers.ModelInUseError("Other-GGUF is loaded by another app"),
        BrokerUnavailableError("the GAIA daemon did not grant the model slot"),
        RuntimeError("Lemonade refused to load Other-GGUF"),
    ]


@pytest.mark.parametrize("failure", _load_failures(), ids=lambda e: type(e).__name__)
async def test_a_load_failure_keeps_its_advice_and_never_asks(failure):
    from gaia.llm.lemonade_client import LemonadeClient

    with (
        patch.object(helpers, "_maybe_load_expected_model", side_effect=failure),
        patch.object(LemonadeClient, "health_check") as checked,
        patch.object(LemonadeClient, "chat_completions") as asked,
    ):
        with pytest.raises(answer_retry.RetryError) as exc:
            answer_retry.answer_with("Other-GGUF", [{"role": "user", "content": "q"}])
    assert exc.value.status == 503
    assert str(failure) in str(exc.value)
    assert exc.value.__cause__ is failure
    checked.assert_not_called()
    asked.assert_not_called()


async def test_a_slot_the_daemon_will_not_grant_is_a_retry_error():
    from contextlib import contextmanager

    from gaia.daemon.broker_client import BrokerUnavailableError
    from gaia.llm.lemonade_client import LemonadeClient

    @contextmanager
    def refused(model, **kwargs):
        raise BrokerUnavailableError("lease timed out after 120 s")
        yield  # pragma: no cover

    with (
        patch("gaia.daemon.broker_client.model_lease", refused),
        patch.object(helpers, "_maybe_load_expected_model") as load,
        patch.object(LemonadeClient, "chat_completions") as asked,
    ):
        with pytest.raises(answer_retry.RetryError) as exc:
            answer_retry.answer_with("Other-GGUF", [{"role": "user", "content": "q"}])
    assert exc.value.status == 503
    assert "lease timed out after 120 s" in str(exc.value)
    load.assert_not_called()
    asked.assert_not_called()


async def test_a_load_failure_still_releases_the_lease():
    from contextlib import contextmanager

    from gaia.llm.lemonade_client import InsufficientMemoryError

    events = []

    @contextmanager
    def lease(model, **kwargs):
        events.append("lease")
        try:
            yield None
        finally:
            events.append("release")

    failure = InsufficientMemoryError("does not fit")
    with (
        patch("gaia.daemon.broker_client.model_lease", lease),
        patch.object(helpers, "_maybe_load_expected_model", side_effect=failure),
    ):
        with pytest.raises(answer_retry.RetryError):
            answer_retry.answer_with("Other-GGUF", [{"role": "user", "content": "q"}])
    assert events == ["lease", "release"]


async def test_an_unexpected_bug_in_the_loader_is_not_relabelled():
    """Only the loader's documented failures become "could not be loaded"."""
    with patch.object(
        helpers, "_maybe_load_expected_model", side_effect=KeyError("ctx")
    ):
        with pytest.raises(KeyError):
            answer_retry.answer_with("Other-GGUF", [{"role": "user", "content": "q"}])


async def test_a_retry_whose_model_does_not_fit_tells_the_user_why(db):
    from gaia.llm.lemonade_client import InsufficientMemoryError, LemonadeClient

    sid, mid = _chat(db)
    failure = InsufficientMemoryError(
        "Other-GGUF needs 30 GB but 12 GB is free; close other apps"
    )
    with (
        patch.object(helpers, "_maybe_load_expected_model", side_effect=failure),
        patch.object(LemonadeClient, "chat_completions") as asked,
        patch("gaia.llm.lemonade_client.resolve_ctx_size", return_value=32768),
    ):
        with pytest.raises(HTTPException) as exc:
            await chat.retry_with(
                chat.RetryWithRequest(
                    session_id=sid, message_id=mid, model="Other-GGUF"
                ),
                _http(),
                db,
            )
    assert exc.value.status_code == 503
    assert "12 GB is free; close other apps" in exc.value.detail
    asked.assert_not_called()
    assert turn_queue.locked() is False
    assert answer_retry.take_pending(sid, mid) is None


async def test_a_retry_holds_the_model_slot_and_gives_it_back(db):
    """A chat sent while the other model answers waits instead of evicting it."""
    sid, mid = _chat(db)
    held = []

    def answer(model, messages, **_):
        held.append(turn_queue.holder)
        return {"content": "391", "stats": {"model": model, "retried": True}}

    with patch.object(answer_retry, "answer_with", side_effect=answer):
        await chat.retry_with(
            chat.RetryWithRequest(session_id=sid, message_id=mid, model="Other-GGUF"),
            _http(),
            db,
        )
    assert held == [sid]
    assert turn_queue.locked() is False


async def test_a_failed_retry_still_gives_the_model_slot_back(db):
    sid, mid = _chat(db)
    failure = answer_retry.RetryError(503, "Other-GGUF could not be loaded")
    with patch.object(answer_retry, "answer_with", side_effect=failure):
        with pytest.raises(HTTPException) as exc:
            await chat.retry_with(
                chat.RetryWithRequest(
                    session_id=sid, message_id=mid, model="Other-GGUF"
                ),
                _http(),
                db,
            )
    assert exc.value.status_code == 503
    assert turn_queue.locked() is False


async def test_a_chat_sent_during_a_retry_waits_in_line_then_runs(db):
    sid, mid = _chat(db)
    release_answer = asyncio.Event()
    started = asyncio.Event()
    loop = asyncio.get_running_loop()

    def answer(model, messages, **_):
        loop.call_soon_threadsafe(started.set)
        asyncio.run_coroutine_threadsafe(release_answer.wait(), loop).result(5)
        return {"content": "391", "stats": {"model": model, "retried": True}}

    with patch.object(answer_retry, "answer_with", side_effect=answer):
        retry = asyncio.create_task(
            chat.retry_with(
                chat.RetryWithRequest(
                    session_id=sid, message_id=mid, model="Other-GGUF"
                ),
                _http(),
                db,
            )
        )
        await asyncio.wait_for(started.wait(), 5)
        other = asyncio.create_task(turn_queue.acquire("another-chat"))
        await asyncio.sleep(0)
        assert turn_queue.holder == sid
        assert turn_queue.waiting() == ["another-chat"]
        release_answer.set()
        await asyncio.wait_for(retry, 5)
        await asyncio.wait_for(other, 5)
    assert turn_queue.holder == "another-chat"
    turn_queue.release()
    assert turn_queue.locked() is False


async def test_retry_waits_while_another_chat_is_answering(db):
    sid, mid = _chat(db)
    http = _http()
    await turn_queue.acquire("another-chat")
    try:
        with patch.object(answer_retry, "answer_with") as asked:
            with pytest.raises(HTTPException) as exc:
                await chat.retry_with(
                    chat.RetryWithRequest(
                        session_id=sid, message_id=mid, model="Other-GGUF"
                    ),
                    http,
                    db,
                )
    finally:
        turn_queue.release()
    assert exc.value.status_code == 409
    assert "another chat" in exc.value.detail
    asked.assert_not_called()
    assert turn_queue.locked() is False
