# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Shrinking a chat's context window: check the fit, and summarize first so no turn is lost.

Covers ``GET /api/chat/context-fit/{id}`` and ``POST /api/chat/compact/{id}``.
"""

import asyncio
import json
import re
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from gaia.agents.base import history
from gaia.agents.base import history_compaction as hc
from gaia.agents.base import turn_metrics
from gaia.ui import _chat_helpers as helpers
from gaia.ui import context_fit
from gaia.ui.database import ChatDatabase
from gaia.ui.routers import chat
from gaia.ui.run_manager import run_manager

pytestmark = pytest.mark.asyncio

MODEL = "M-GGUF"
WINDOW = 65536
NOTES = "- GAIA found the lease ends 2027-03-31 in lease-2026.pdf"


def _word_tokens(text):
    return len(re.findall(r"\w+|[^\w\s]", text or ""))


class FakeClient:
    """Lemonade as the fold sees it: the model loaded, answering with fixed notes."""

    def __init__(self, notes=NOTES, error=None, loaded=True):
        self.notes = notes
        self.error = error
        self.loaded = loaded
        self.calls = []

    def health_check(self, timeout=None):
        names = [{"model_name": MODEL}] if self.loaded else []
        return {"all_models_loaded": names}

    def chat_completions(self, model, messages, **kwargs):
        self.calls.append({"model": model, "messages": messages, **kwargs})
        if self.error is not None:
            raise self.error
        return {"choices": [{"message": {"content": self.notes}}]}


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(
        turn_metrics,
        "_TOKENIZER",
        SimpleNamespace(name="test:words", count=_word_tokens),
    )
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    monkeypatch.setattr(history, "model_context_window", lambda model, **kw: WINDOW)
    monkeypatch.setattr(helpers, "resolve_session_model", lambda *a, **k: (MODEL, None))
    helpers._agent_cache.clear()
    with helpers._relayed_contexts_lock:
        helpers._relayed_contexts.clear()
    hc._scope_locks.clear()
    yield
    helpers._agent_cache.clear()


@pytest.fixture
def client(monkeypatch):
    from gaia.daemon import broker_client
    from gaia.llm import lemonade_client, lemonade_manager

    fake = FakeClient()

    class Built:
        """Stands in for the class, so ``isinstance`` checks still work."""

        def __new__(cls, **kwargs):
            return fake

    monkeypatch.setattr(lemonade_client, "LemonadeClient", Built)
    monkeypatch.setattr(
        lemonade_manager.LemonadeManager, "get_base_url", classmethod(lambda c: "x")
    )
    monkeypatch.setattr(broker_client, "model_lease", lambda *a, **k: nullcontext())
    monkeypatch.setattr(helpers, "_maybe_load_expected_model", lambda model: None)
    return fake


def _chat(db, turns=12, size=1500):
    session = db.create_session(model=MODEL, agent_type="gaia")
    sid = session["id"]
    for i in range(turns):
        question = f"Question {i}: what does lease {i} say?"
        answer = f"Answer {i}. " + ("clause " * size)
        db.add_message(sid, "user", question)
        db.add_message(
            sid,
            "assistant",
            answer,
            model_messages=[
                {"role": "user", "content": question},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"c{i}",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": "{}"},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": f"c{i}",
                    "name": "read_file",
                    "content": f"lease {i} text",
                },
                {"role": "assistant", "content": answer},
            ],
        )
    return sid


def _http():
    state = SimpleNamespace(session_locks={})
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _measured(sid, system=3000, tools=2000):
    helpers.record_relayed_context(
        sid,
        {"system": system, "tool_definitions": tools, "tools": tools},
        None,
    )


# ---------------------------------------------------------------- the check


async def test_fit_reports_the_history_and_whether_a_smaller_window_holds_it(db):
    sid = _chat(db)
    _measured(sid)
    view = await chat.get_context_fit(sid, ctx_size=32768, db=db)
    assert view["local"] is True and view["model"] == MODEL
    assert view["window"] == WINDOW
    assert view["turns"] == 12
    assert view["summaries"] == {"available": True, "blocker": None}
    assert view["overhead_measured"] is True
    fit = view["fit"]
    assert fit["history_budget"] == history.local_history_budget(32768, 5000)
    assert fit["fits"] is (view["history_tokens"] <= fit["history_budget"])
    assert fit["fits"] is False
    assert fit["turns_hidden"] > 0


async def test_tool_results_are_not_overhead_but_tool_definitions_are(db):
    """gaiacpp's ``tools`` holds this chat's tool results too; those are history."""
    sid = _chat(db, turns=1)
    helpers.record_relayed_context(
        sid, {"system": 3000, "tools": 9000, "tool_definitions": 2000}, None
    )
    view = await chat.get_context_fit(sid, ctx_size=32768, db=db)
    assert view["fit"]["history_budget"] == history.local_history_budget(32768, 5000)


async def test_a_larger_window_fits(db):
    sid = _chat(db, turns=2, size=200)
    view = await chat.get_context_fit(sid, ctx_size=131072, db=db)
    assert view["fit"]["fits"] is True
    assert view["fit"]["turns_hidden"] == 0
    assert view["overhead_measured"] is False


async def test_fit_offers_native_summaries(db):
    sid = _chat(db, turns=1)
    view = await chat.get_context_fit(sid, db=db)
    assert view["summaries"] == {"available": True, "blocker": None}


async def test_summaries_turned_off_are_named_whichever_agent_runs(db, monkeypatch):
    # gaiacpp honours the same switch, so with summaries off it hides turns too.
    sid = _chat(db, turns=1)
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "off")
    view = await chat.get_context_fit(sid, db=db)
    assert view["summaries"] == {"available": False, "blocker": "locked"}


async def test_a_cloud_model_has_no_window_to_fit(db, monkeypatch):
    sid = _chat(db, turns=1)
    monkeypatch.setattr(helpers, "_ui_cloud_provider", lambda model: "fireworks")
    assert await chat.get_context_fit(sid, ctx_size=32768, db=db) == {
        "model": MODEL,
        "local": False,
        "summaries": {"available": True, "blocker": None},
    }


async def test_fit_for_an_unknown_chat_is_404(db):
    with pytest.raises(HTTPException) as err:
        await chat.get_context_fit("nope", db=db)
    assert err.value.status_code == 404


@pytest.mark.parametrize("agent_type", ["gaia", "chat"])
async def test_fit_uses_the_tool_messages_sent_to_the_native_agent(
    db, monkeypatch, agent_type
):
    from gaia.llm import lemonade_client

    monkeypatch.setattr(lemonade_client, "uses_native_tool_calls", lambda model: False)
    sid = _chat(db, turns=3, size=10)
    transcript = history.transcript_turns(helpers.model_context_messages(db, sid))
    sent = json.loads(json.dumps(transcript))
    assert any(m["role"] == "tool" for t in sent for m in t)
    native = context_fit._native_chat({"agent_type": agent_type}, None)
    assert native
    ours = context_fit._chat_turns(db, sid, None, MODEL, native=native)
    assert hc.chain_keys(ours) == hc.chain_keys(sent)


# ---------------------------------------------------------------- the fold


async def test_compact_folds_so_the_history_fits_and_the_next_turn_reuses_it(
    db, client
):
    sid = _chat(db)
    _measured(sid)
    result = await chat.compact_chat_history(
        sid, chat.CompactRequest(ctx_size=32768), _http(), db=db
    )
    budget = history.local_history_budget(32768, 5000)
    assert result["history_budget"] == budget
    assert result["turns_folded"] > 0
    assert result["tokens_after"] <= budget < result["tokens_before"]
    assert result["fits"] is True

    # The summary call: the chat's model, thinking off, bounded, not auto-downloaded.
    call = client.calls[0]
    assert call["model"] == MODEL
    assert call["messages"][0]["role"] == "system"
    assert call["messages"][1]["role"] == "user"
    assert "TRANSCRIPT" in call["messages"][1]["content"]
    assert "lease 0 text" not in call["messages"][1]["content"]
    assert "Question 0" in call["messages"][1]["content"]
    assert call["auto_download"] is False and call["stream"] is False
    assert 0 < call["max_tokens"] <= hc.SUMMARY_MAX_TOKENS + hc.REPLY_HEADROOM

    # The sidecar's next turn finds it with no new model call.
    turns = context_fit._chat_turns(db, sid, None, MODEL, native=True)
    calls = len(client.calls)
    handler = SimpleNamespace()
    view = helpers._relayed_turns(
        turns,
        MODEL,
        "next",
        handler,
        sid,
        complete=True,
        saved=hc.saved_resize_summary(f"session:{sid}", turns),
    )
    assert handler.relay_hidden_turns == result["turns_folded"]
    assert len(view) == len(turns) - result["turns_folded"]
    assert hc.strip_summary(view[0]) == turns[result["turns_folded"]]
    assert view[1:] == turns[result["turns_folded"] + 1 :]
    assert turns == history.transcript_turns(helpers.model_context_messages(db, sid))
    assert len(client.calls) == calls
    record = hc.SummaryStore(f"session:{sid}").records()[-1]
    assert view[0][0]["content"].startswith(hc.render_block(record.text))
    assert NOTES in record.text
    fit = await chat.get_context_fit(sid, ctx_size=32768, db=db)
    assert fit["fit"]["fits"] is True


async def test_compact_for_an_unknown_chat_is_404(db, client):
    with pytest.raises(HTTPException) as err:
        await chat.compact_chat_history(
            "nope", chat.CompactRequest(ctx_size=32768), _http(), db=db
        )
    assert err.value.status_code == 404
    assert client.calls == []


async def test_compact_refuses_while_a_reply_runs_in_the_chat(db, client):
    sid = _chat(db)
    http = _http()
    lock = http.app.state.session_locks.setdefault(sid, asyncio.Lock())
    await lock.acquire()
    try:
        with pytest.raises(HTTPException) as err:
            await chat.compact_chat_history(
                sid, chat.CompactRequest(ctx_size=32768), http, db=db
            )
    finally:
        lock.release()
    assert err.value.status_code == 409
    assert "still answering" in err.value.detail
    assert client.calls == []


async def test_compact_refuses_while_a_detached_run_is_going(db, client, monkeypatch):
    sid = _chat(db)
    monkeypatch.setattr(run_manager, "is_running", lambda session_id: True)
    with pytest.raises(HTTPException) as err:
        await chat.compact_chat_history(
            sid, chat.CompactRequest(ctx_size=32768), _http(), db=db
        )
    assert err.value.status_code == 409


async def test_a_failed_summary_is_loud_and_stores_nothing(db, client):
    sid = _chat(db)
    client.error = RuntimeError("connection refused")
    with pytest.raises(HTTPException) as err:
        await chat.compact_chat_history(
            sid, chat.CompactRequest(ctx_size=32768), _http(), db=db
        )
    assert err.value.status_code == 503
    assert "connection refused" in err.value.detail
    assert "was not changed" in err.value.detail
    assert hc.SummaryStore(f"session:{sid}").records() == []


async def test_a_model_that_did_not_load_is_never_asked(db, client):
    sid = _chat(db)
    client.loaded = False
    with pytest.raises(HTTPException) as err:
        await chat.compact_chat_history(
            sid, chat.CompactRequest(ctx_size=32768), _http(), db=db
        )
    assert err.value.status_code == 503
    assert client.calls == []


async def test_compact_refuses_where_summaries_cannot_run(db, client, monkeypatch):
    sid = _chat(db)
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "off")
    with pytest.raises(HTTPException) as err:
        await chat.compact_chat_history(
            sid, chat.CompactRequest(ctx_size=32768), _http(), db=db
        )
    assert err.value.status_code == 409
    assert hc.COMPACTION_ENV_VAR in err.value.detail
    assert client.calls == []


async def test_a_model_listed_under_its_user_name_counts_as_loaded():
    assert context_fit._is_loaded(FakeClient(), f"user.{MODEL}")
    assert not context_fit._is_loaded(FakeClient(), "another-model")


async def test_a_saved_resize_summary_does_not_quote_removable_tool_results():
    question = {"role": "user", "content": "Compare these files."}
    answer = {"role": "assistant", "content": "Both files have three columns."}
    tool_call = {
        "role": "assistant",
        "tool_calls": [
            {"id": "a", "function": {"name": "file_read", "arguments": "{}"}},
        ],
    }
    safe = {"role": "tool", "name": "calculate", "content": "3"}
    turn = [
        question,
        tool_call,
        {"role": "tool", "tool_call_id": "a", "content": "private file contents"},
        {"role": "tool", "name": "query_documents", "content": "private passage"},
        {
            "role": "user",
            "content": "[Result from summarize_document]: private summary",
        },
        {"role": "user", "content": "[Recorded tool result: read_file] private text"},
        {"role": "tool", "name": "read_tool_output", "content": "more file text"},
        {"role": "user", "content": "[Result from read_tool_output]: page two"},
        safe,
        answer,
    ]
    original = json.loads(json.dumps(turn))
    assert hc._resize_source(turn) == [question, tool_call, safe, answer]
    assert turn == original


async def test_an_unfiltered_summary_cannot_reintroduce_a_removed_file(db, client):
    sid = _chat(db)
    _measured(sid)
    scope = f"session:{sid}"
    turns = history.transcript_turns(helpers.model_context_messages(db, sid))
    store = hc.SummaryStore(scope)
    store.add(
        hc.SummaryRecord(
            boundary=10,
            chain=hc.chain_keys(turns)[9],
            requests=["Please read it"],
            notes="- private-marker",
            text="- private-marker",
            tokens_before=39000,
        )
    )
    assert hc.saved_resize_summary(scope, turns) is None
    before = await chat.get_context_fit(sid, ctx_size=32768, db=db)
    assert not before["fit"]["fits"]
    done = await chat.compact_chat_history(
        sid, chat.CompactRequest(ctx_size=32768), _http(), db=db
    )
    assert done["fits"] and done["turns_folded"] > 0
    assert client.calls
    assert "private-marker" not in json.dumps(client.calls)
    saved = hc.saved_resize_summary(scope, turns)
    assert saved and "private-marker" not in saved.text
    hc._refit(saved, 8192, store)
    assert hc.saved_resize_summary(scope, turns).chain == saved.chain
    # Even a filtered read remains part of the transcript identity.
    turns[0][2]["content"] = "changed evidence"
    assert hc.saved_resize_summary(scope, turns) is None
