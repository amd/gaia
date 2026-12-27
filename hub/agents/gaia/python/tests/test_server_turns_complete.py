# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``/query``'s ``turns_complete`` (contract 2.34): a whole chat can be summarized."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

pytest.importorskip("gaiapy")

from fastapi.testclient import TestClient  # noqa: E402
from gaia_reference import server as server_mod  # noqa: E402
from gaia_reference import session_registry as sr  # noqa: E402
from gaiapy import caller_auth  # noqa: E402

from gaia.agents.base import history as history_module  # noqa: E402
from gaia.agents.base import history_compaction as hc  # noqa: E402

_BASE_URL = "http://127.0.0.1:8141"
BUDGET = 20000


class _Chat:
    effective_model = "test-model"

    def __init__(self):
        self.calls = 0

    def send_messages(self, messages, system_prompt=None, **kwargs):
        self.calls += 1
        return SimpleNamespace(text="- The vault code is 7-4-1-9.")


class _Agent:
    def __init__(self, **kwargs):
        self.console = None
        self.conversation_history = []
        self._cancel_event = None
        self.model_id = "Qwen3.6-35B-A3B-GGUF"
        self.chat = _Chat()
        self.seen_history = None

    def process_query(self, query, max_steps=None):
        self.seen_history = list(self.conversation_history)
        return {
            "answer": "Done.",
            "model_messages": [
                {"role": "user", "content": query},
                {"role": "assistant", "content": "Done."},
            ],
        }

    def close(self):
        pass


def _turns(n, size=3000):
    return [
        [
            {"role": "user", "content": f"Question {i}"},
            {"role": "assistant", "content": f"Answer {i}. " + "detail " * size},
        ]
        for i in range(n)
    ]


@pytest.fixture
def client(monkeypatch, tmp_path):
    caller_auth.reset()
    monkeypatch.delenv(caller_auth.TOKEN_FILE_ENV_VAR, raising=False)
    monkeypatch.delenv(caller_auth.TOKEN_ENV_VAR, raising=False)
    monkeypatch.setenv(caller_auth.ALLOW_NO_TOKEN_ENV_VAR, "1")
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv(hc.COMPACTION_ENV_VAR, "on")
    monkeypatch.setattr(history_module, "history_budget", lambda a, q: BUDGET)
    monkeypatch.setattr(history_module, "context_window", lambda a: 65536)
    agents = []

    def build(**kw):
        agent = _Agent(**kw)
        agents.append(agent)
        return agent

    monkeypatch.setattr(server_mod, "build_query_agent", build)
    monkeypatch.setattr(sr, "build_session_agent", build)
    sr.registry.clear()
    server_mod._registry = server_mod._RunRegistry()
    hc._scope_locks.clear()
    hc._background.clear()
    try:
        yield TestClient(server_mod.build_app(), base_url=_BASE_URL), agents
    finally:
        sr.registry.clear()
        server_mod._registry = server_mod._RunRegistry()
        caller_auth.reset()


def _post(client, **fields):
    body = {"query": "Next?", "run_id": str(uuid.uuid4()), "context": []}
    body.update(fields)
    return client.post("/v1/gaia/query", json=body)


def _events(response):
    return [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


def test_the_contract_is_at_least_2_34():
    major, minor = (int(p) for p in server_mod.API_VERSION.split("."))
    assert (major, minor) >= (2, 34)


def test_turns_complete_needs_turns(client):
    http, _ = client
    response = _post(http, session_id="chat1", turns_complete=True)
    assert response.status_code == 422
    assert "turns_complete needs turns and session_id" in response.text


def test_turns_complete_needs_a_session(client):
    http, _ = client
    response = _post(http, turns=[], turns_complete=True)
    assert response.status_code == 422


def test_a_whole_chat_is_summarized_and_the_user_is_told(client):
    http, agents = client
    response = _post(http, session_id="chat1", turns=_turns(12), turns_complete=True)
    assert response.status_code == 200, response.text
    events = _events(response)
    [agent] = agents
    assert agent.chat.calls == 1
    assert agent.seen_history[0]["content"].startswith(hc.SUMMARY_OPEN)
    assert "7-4-1-9" in agent.seen_history[0]["content"]
    assert any("Summarized" in (e.get("message") or "") for e in events)
    assert hc.SummaryStore("session:chat1").path.exists()


def test_a_window_of_turns_is_never_summarized(client):
    http, agents = client
    response = _post(http, session_id="chat2", turns=_turns(12))
    assert response.status_code == 200, response.text
    [agent] = agents
    assert agent.chat.calls == 0
    assert not agent.seen_history[0]["content"].startswith(hc.SUMMARY_OPEN)
    assert not hc.SummaryStore("session:chat2").path.exists()


def test_the_next_turn_reuses_the_summary_byte_for_byte(client):
    http, agents = client
    turns = _turns(12)
    _post(http, session_id="chat3", turns=turns, turns_complete=True)
    first = list(agents[-1].seen_history)
    turns = turns + [
        [
            {"role": "user", "content": "Next?"},
            {"role": "assistant", "content": "Done."},
        ]
    ]
    _post(http, session_id="chat3", turns=turns, turns_complete=True)
    second = agents[-1].seen_history
    assert agents[-1].chat.calls == 1, "no second summary call"
    assert json.dumps(second[: len(first)]) == json.dumps(first)


def test_ending_a_session_deletes_its_summary(client):
    http, _ = client
    _post(http, session_id="chat4", turns=_turns(12), turns_complete=True)
    store = hc.SummaryStore("session:chat4")
    assert store.path.exists()
    http.delete("/v1/gaia/sessions/chat4")
    assert not store.path.exists()


def test_the_meter_counts_a_summary_the_agent_ui_stored(client, monkeypatch):
    # Estimated counts: no model server to ask.
    monkeypatch.setattr(
        "gaia.ui.turn_insights.where_model_runs", lambda model_id: "cloud"
    )
    http, _ = client
    turns = _turns(12)
    folded = hc.compact_now(
        SimpleNamespace(chat=_Chat(), _history_scope="session:chat5"), turns, BUDGET
    )
    assert folded.turns > 0
    record = hc.SummaryStore("session:chat5").records()[-1]

    events = _events(_post(http, session_id="chat5", turns=turns))

    [live] = [e for e in events if e["type"] == "context_usage"]
    [final] = [e for e in events if e["type"] == "final"]
    for usage in (live, final["context"]):
        assert usage["turns_summarized"] == record.boundary
        assert usage["turns_hidden"] == 0
        assert usage["history_used"] < BUDGET
