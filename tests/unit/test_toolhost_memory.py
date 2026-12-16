# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The tool host's memory builtin: gaiacpp's turns, kept by gaiapy's own guards.

These run against a real ``MemoryStore``; only the model and the embedder are
stubbed.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import threading
import time
from typing import Any, Dict, List
from unittest.mock import MagicMock

import numpy as np
import pytest

from gaia.agents.base import memory as memory_mod
from gaia.agents.base.memory import MemoryMixin
from gaia.agents.base.memory_store import MemoryStore
from gaia.chat import sdk as sdk_mod
from gaia.toolhost import ToolHost
from gaia.toolhost.server import serve


class _FakeSDK:
    """The chat client the host builds: answers with the planted operations."""

    planted: List[Dict[str, Any]] = []
    prompts: List[str] = []
    configs: List[Any] = []

    def __init__(self, config):
        self.config = config
        self.effective_model = config.model
        _FakeSDK.configs.append(config)

    def send_messages(self, messages, **kwargs):
        _FakeSDK.prompts.append(messages[0]["content"])
        return MagicMock(text=json.dumps(_FakeSDK.planted), finish_reason="stop")


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "memory.db"
    monkeypatch.setenv("GAIA_MEMORY_DB", str(path))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_MEMORY_DISABLED", raising=False)
    monkeypatch.setattr(memory_mod, "_memory_feature_on", lambda: True)
    monkeypatch.setattr(MemoryMixin, "_start_memory_embedder", lambda self: True)
    monkeypatch.setattr(
        MemoryMixin, "_init_system_context_at_startup", lambda self: None
    )

    def every_row(self, query, **kwargs):
        ids = self._memory_store._conn.execute("SELECT id FROM knowledge").fetchall()
        return [self._memory_store.get_item(r[0]) for r in ids]

    monkeypatch.setattr(MemoryMixin, "_hybrid_search", every_row)

    def no_embedder(self, text):
        raise RuntimeError("no embedder in unit tests")

    monkeypatch.setattr(MemoryMixin, "_embed_text", no_embedder)
    monkeypatch.setattr(sdk_mod, "AgentSDK", _FakeSDK)
    _FakeSDK.planted, _FakeSDK.prompts, _FakeSDK.configs = [], [], []
    return path


def _exchange(*requests):
    """The replies to *requests*, after the initialize gaiacpp sends first."""
    host = ToolHost(builtin="memory")
    sent = [("initialize", {})] + list(requests)
    reader = io.StringIO(
        "".join(
            json.dumps({"jsonrpc": "2.0", "id": i, "method": m, "params": p}) + "\n"
            for i, (m, p) in enumerate(sent)
        )
    )
    writer = io.StringIO()
    serve(host, reader, writer)
    return [json.loads(line) for line in writer.getvalue().splitlines()][1:]


def _turn(**overrides):
    turn = {
        "model": "Qwen4-35B-A3B-GGUF",
        "base_url": "http://127.0.0.1:9/api/v1",
        "session_id": "chat-1",
        "user_input": "I moved to Lisbon last month and I work as a nurse now.",
        "assistant_response": "Congratulations on the move to Lisbon!",
    }
    turn.update(overrides)
    return turn


def _extracted(path) -> List[str]:
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT content FROM knowledge WHERE source = 'llm_extract' ORDER BY content"
        ).fetchall()
    finally:
        conn.close()
    return [r[0] for r in rows]


def _add(content, category="fact"):
    return {"op": "add", "category": category, "content": content, "grounded": "user"}


def test_a_users_own_fact_is_kept_after_apply(db):
    _FakeSDK.planted = [_add("User lives in Lisbon")]
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    out = host.handle("gaia/memory/extract", _turn())
    assert out["operations"] == 1
    assert _extracted(db) == []  # extract proposes; it writes nothing
    applied = host.handle("gaia/memory/apply", {"token": out["token"]})
    assert applied == {"stored": 1, "updated": 0, "deleted": 0}
    assert _extracted(db) == ["User lives in Lisbon"]


def test_a_token_applies_once(db):
    _FakeSDK.planted = [_add("User lives in Lisbon")]
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    out = host.handle("gaia/memory/extract", _turn())
    host.handle("gaia/memory/apply", {"token": out["token"]})
    with pytest.raises(Exception, match=out["token"]):
        host.handle("gaia/memory/apply", {"token": out["token"]})


def test_the_model_and_server_are_gaiacpps_and_no_key_is_taken(db, monkeypatch):
    monkeypatch.delenv("LEMONADE_API_KEY", raising=False)
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    _exchange(
        (
            "gaia/memory/extract",
            _turn(base_url="http://127.0.0.1:18631/api/v1", api_key="k-123"),
        )
    )
    (config,) = _FakeSDK.configs
    assert config.model == "Qwen4-35B-A3B-GGUF"
    assert config.base_url == "http://127.0.0.1:18631/api/v1"
    # Keys resolve per server, as the Python agent's do; the host's env is untouched.
    assert "LEMONADE_API_KEY" not in os.environ
    assert "LEMONADE_BASE_URL" not in os.environ


def test_open_starts_memory_before_any_job(db):
    (reply,) = _exchange(("gaia/memory/open", _turn()))
    assert reply["result"] == {"open": True}
    assert _FakeSDK.configs and _FakeSDK.prompts == []


def test_a_new_model_reads_the_next_turn_with_memory_left_open(db):
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    host.handle("gaia/memory/open", _turn())
    agent = host._builtin_host._agent
    host.handle("gaia/memory/extract", _turn(model="Gemma-4-E4B-it-GGUF"))
    assert host._builtin_host._agent is agent  # not opened again
    assert [c.model for c in _FakeSDK.configs] == [
        "Qwen4-35B-A3B-GGUF",
        "Gemma-4-E4B-it-GGUF",
    ]


def test_a_cancel_file_there_already_stops_extract_before_the_model(db, tmp_path):
    cancel = tmp_path / "cancel"
    cancel.write_text("")
    _FakeSDK.planted = [_add("User lives in Lisbon")]
    (reply,) = _exchange(("gaia/memory/extract", _turn(cancel_file=str(cancel))))
    assert reply["result"] == {"cancelled": True}
    assert _FakeSDK.prompts == []


def test_a_cancel_file_made_mid_call_stops_it_and_stores_nothing(
    db, tmp_path, monkeypatch
):
    cancel = tmp_path / "cancel"
    released = threading.Event()

    def slow_reply(self, messages, **kwargs):
        cancel.write_text("")  # a user turn starts while the model reads
        released.wait(10)
        return MagicMock(text=json.dumps([_add("User lives in Lisbon")]))

    monkeypatch.setattr(_FakeSDK, "send_messages", slow_reply)
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    started = time.monotonic()
    out = host.handle("gaia/memory/extract", _turn(cancel_file=str(cancel)))
    released.set()
    assert out == {"cancelled": True}
    assert time.monotonic() - started < 5
    assert host._builtin_host._pending == {}
    assert _extracted(db) == []


def _extract_and_apply(turn):
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    out = host.handle("gaia/memory/extract", turn)
    return host.handle("gaia/memory/apply", {"token": out["token"]})


def test_a_fact_lifted_from_a_tool_result_is_dropped(db):
    # The user asked about a document; the "fact" is the document's.
    _FakeSDK.planted = [_add("User's warehouse is Desk 17C with 8,610 units")]
    turn = _turn(
        user_input="What does the inventory report say about my warehouse?",
        assistant_response="The report lists the warehouse.",
        tool_calls=[
            {
                "tool": "read_file",
                "arguments": {"path": "report.pdf"},
                "result": "Warehouse: Desk 17C, stock 8,610 units",
            }
        ],
    )
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    out = host.handle("gaia/memory/extract", turn)
    assert out["operations"] in (0, 1)
    assert host.handle("gaia/memory/apply", {"token": out["token"]})["stored"] == 0
    assert _extracted(db) == []


def test_tool_output_never_reaches_the_extraction_prompt(db):
    _FakeSDK.planted = []
    _extract_and_apply(
        _turn(
            tool_calls=[
                {"tool": "web_search", "arguments": {}, "result": "SECRET-TOOL-TEXT"}
            ]
        )
    )
    (prompt,) = _FakeSDK.prompts
    assert "SECRET-TOOL-TEXT" not in prompt


def test_an_erase_since_the_turn_drops_what_it_would_store(db):
    _FakeSDK.planted = [_add("User lives in Lisbon")]
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    store = host._builtin_host._agent_for(_turn()).memory_store
    out = host.handle("gaia/memory/extract", _turn(erase_count=store.erase_count()))
    assert out["operations"] == 1
    store.clear_all()  # the user's "forget everything", between turn and job
    assert host.handle("gaia/memory/apply", {"token": out["token"]})["stored"] == 0
    assert _extracted(db) == []


def test_a_user_who_forgot_this_turn_gets_no_delete(db):
    _FakeSDK.planted = [_add("User lives in Lisbon")]
    _extract_and_apply(_turn())
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    store = host._builtin_host._agent_for(_turn()).memory_store
    (row,) = store._conn.execute(
        "SELECT id FROM knowledge WHERE source = 'llm_extract'"
    ).fetchall()
    _FakeSDK.planted = [{"op": "delete", "knowledge_id": row[0], "grounded": "user"}]
    out = host.handle("gaia/memory/extract", _turn(user_forgot=True))
    assert out["operations"] in (0, 1)
    assert host.handle("gaia/memory/apply", {"token": out["token"]})["deleted"] == 0
    assert _extracted(db) == ["User lives in Lisbon"]


def test_a_delete_the_user_asked_for_lands(db):
    _FakeSDK.planted = [_add("User lives in Lisbon")]
    _extract_and_apply(_turn())
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    store = host._builtin_host._agent_for(_turn()).memory_store
    (row,) = store._conn.execute(
        "SELECT id FROM knowledge WHERE source = 'llm_extract'"
    ).fetchall()
    _FakeSDK.planted = [{"op": "delete", "knowledge_id": row[0], "grounded": "user"}]
    out = host.handle(
        "gaia/memory/extract",
        _turn(user_input="I don't live in Lisbon anymore, I left last week."),
    )
    assert out["operations"] == 1
    assert host.handle("gaia/memory/apply", {"token": out["token"]})["deleted"] == 1


@pytest.mark.parametrize(
    "bad, word",
    [
        ({"user_input": ""}, "user_input"),
        ({"model": ""}, "model"),
        ({"session_id": 3}, "session_id"),
        ({"tool_calls": "x"}, "tool_calls"),
        ({"tool_calls": [{"result": "no name"}]}, "tool"),
        ({"erase_count": "2"}, "erase_count"),
        ({"user_forgot": "yes"}, "user_forgot"),
        ({"saved_ids": [1]}, "saved_ids"),
    ],
)
def test_a_malformed_turn_is_refused_with_the_field(db, bad, word):
    (reply,) = _exchange(("gaia/memory/extract", _turn(**bad)))
    assert word in reply["error"]["message"]
    assert _FakeSDK.prompts == []


def test_an_unknown_token_is_refused(db):
    (reply,) = _exchange(("gaia/memory/apply", {"token": "nope"}))
    assert "nope" in reply["error"]["message"]


def test_memory_switched_off_refuses_rather_than_saving(db, monkeypatch):
    monkeypatch.setattr(memory_mod, "_memory_feature_on", lambda: False)
    (reply,) = _exchange(("gaia/memory/extract", _turn()))
    assert "Memory upkeep can't run" in reply["error"]["message"]
    assert _FakeSDK.prompts == []


def _old_session(store, session_id="old-chat", turns=6):
    """A chat of *turns* turns from two months ago, never folded into notes."""
    for i in range(turns):
        role = "user" if i % 2 == 0 else "assistant"
        text = "I keep three beehives on my roof." if role == "user" else "Lovely."
        store.store_turn(session_id, role, f"{text} ({i})")
    store._conn.execute(
        "UPDATE conversations SET timestamp = '2026-10-01T10:00:00+00:00' "
        "WHERE session_id = ?",
        (session_id,),
    )
    store._conn.commit()


def _consolidated(store, session_id="old-chat") -> int:
    return store._conn.execute(
        "SELECT COUNT(*) FROM conversations WHERE session_id = ? AND consolidated_at "
        "IS NOT NULL",
        (session_id,),
    ).fetchone()[0]


def _tidy_host():
    host = ToolHost(builtin="memory")
    host.handle("initialize", {})
    store = host._builtin_host._agent_for(_turn()).memory_store
    return host, store


def test_tidy_folds_an_old_chat_into_notes(db):
    host, store = _tidy_host()
    _old_session(store)
    _FakeSDK.planted = {
        "summary": "The user talked about their beehives.",
        "knowledge": [
            {"category": "fact", "content": "User keeps beehives", "entity": None}
        ],
    }
    out = host.handle("gaia/memory/tidy", _turn())
    assert out["consolidated"]["consolidated"] == 1
    assert _consolidated(store) == 6
    contents = [
        r[0] for r in store._conn.execute("SELECT content FROM knowledge").fetchall()
    ]
    assert "User keeps beehives" in contents
    assert "pruned" in out


def test_tidy_cut_short_prunes_nothing(db, tmp_path, monkeypatch):
    host, store = _tidy_host()
    _old_session(store)
    pruned = []
    monkeypatch.setattr(store, "prune", lambda *a, **k: pruned.append(1) or {})
    cancel_file = tmp_path / "cancel"

    def stopped_reply(self, messages, **kwargs):
        cancel_file.write_text("")
        assert kwargs["cancel"].wait(5)
        raise sdk_mod.LLMCallCancelled("stopped")

    monkeypatch.setattr(_FakeSDK, "send_messages", stopped_reply)
    out = host.handle("gaia/memory/tidy", _turn(cancel_file=str(cancel_file)))
    assert out["cancelled"] is True
    assert pruned == []


def test_tidy_waits_while_the_chat_model_is_in_the_cloud(db):
    host, store = _tidy_host()
    _old_session(store)
    out = host.handle("gaia/memory/tidy", _turn(model="fireworks.qwen3-235b"))
    assert out == {"held": "cloud"}
    assert _FakeSDK.prompts == []
    assert _consolidated(store) == 0


def test_tidy_with_its_cancel_file_there_does_nothing(db, tmp_path):
    host, store = _tidy_host()
    _old_session(store)
    cancel = tmp_path / "cancel"
    cancel.write_text("")
    out = host.handle("gaia/memory/tidy", _turn(cancel_file=str(cancel)))
    assert out == {"cancelled": True}
    assert _FakeSDK.prompts == []
    assert _consolidated(store) == 0


def test_a_turn_mid_tidy_stops_its_model_call_and_nothing_is_folded(
    db, tmp_path, monkeypatch
):
    host, store = _tidy_host()
    _old_session(store)
    cancel_file = tmp_path / "cancel"
    seen = {}

    def stopped_reply(self, messages, **kwargs):
        seen["cancel"] = kwargs.get("cancel")
        cancel_file.write_text("")  # the user's next message arrives
        assert kwargs["cancel"].wait(5), "the call was never told to stop"
        raise sdk_mod.LLMCallCancelled("stopped")

    monkeypatch.setattr(_FakeSDK, "send_messages", stopped_reply)
    out = host.handle("gaia/memory/tidy", _turn(cancel_file=str(cancel_file)))
    assert out["cancelled"] is True
    assert seen["cancel"] is not None
    assert _consolidated(store) == 0


def test_tidy_learns_procedures_before_it_prunes(db, monkeypatch):
    from gaia.toolhost import memory_host

    order = []
    monkeypatch.setattr(
        memory_host._UpkeepAgent,
        "_synthesize_skills",
        lambda self: order.append("synthesis") or {"stored": 1},
    )
    host, store = _tidy_host()
    monkeypatch.setattr(store, "prune", lambda *a, **k: order.append("prune") or {})
    out = host.handle("gaia/memory/tidy", _turn())
    assert order == ["synthesis", "prune"]
    assert out["synthesized"] == {"stored": 1}


def test_a_failed_synthesis_is_reported_and_pruning_still_runs(db, monkeypatch):
    from gaia.toolhost import memory_host

    def broken(self):
        raise RuntimeError("embedder unreachable")

    monkeypatch.setattr(memory_host._UpkeepAgent, "_synthesize_skills", broken)
    host, store = _tidy_host()
    out = host.handle("gaia/memory/tidy", _turn())
    assert out["synthesis_error"] == "RuntimeError: embedder unreachable"
    assert "pruned" in out


def test_a_tidy_stopped_before_synthesis_does_not_start_it(db, tmp_path, monkeypatch):
    from gaia.toolhost import memory_host

    ran = []
    monkeypatch.setattr(
        memory_host._UpkeepAgent, "_synthesize_skills", lambda self: ran.append(1)
    )
    host, store = _tidy_host()
    _old_session(store)
    cancel_file = tmp_path / "cancel"

    def stopped_reply(self, messages, **kwargs):
        cancel_file.write_text("")
        assert kwargs["cancel"].wait(5)
        raise sdk_mod.LLMCallCancelled("stopped")

    monkeypatch.setattr(_FakeSDK, "send_messages", stopped_reply)
    out = host.handle("gaia/memory/tidy", _turn(cancel_file=str(cancel_file)))
    assert out["cancelled"] is True
    assert ran == []


def _rows(store, source):
    return store._conn.execute(
        "SELECT content, context FROM knowledge WHERE source = ?", (source,)
    ).fetchall()


def _calls_turn(folder, calls, **overrides):
    return _turn(folder=str(folder), tool_calls=calls, **overrides)


def _shell(command, result):
    return {
        "tool": "run_shell_command",
        "arguments": {"command": command},
        "result": json.dumps(result),
    }


_NO_PYTEST = {"status": "error", "error": "'pytest' is not recognized as a command"}
_RAN = {"status": "success", "stdout": "3 passed", "return_code": 0}


def test_a_failed_call_is_kept_as_an_error_and_retired_once_it_works(db, tmp_path):
    host, store = _tidy_host()
    turn = _calls_turn(tmp_path, [_shell("pytest -q", _NO_PYTEST)])
    out = host.handle("gaia/memory/tool_lessons", turn)
    assert out["replayed"] == 1
    [(content, _)] = _rows(store, "error_auto")
    assert content.startswith("run_shell_command: 'pytest' is not recognized")
    host.handle(
        "gaia/memory/tool_lessons",
        _calls_turn(tmp_path, [_shell("pytest -q", _RAN)], session_id="chat-2"),
    )
    assert _rows(store, "error_auto") == []


def test_a_failure_the_turn_worked_around_is_a_lesson_for_the_chats_folder(
    db, tmp_path
):
    host, store = _tidy_host()
    project = tmp_path / "project"
    project.mkdir()
    calls = [
        _shell("pytest -q", _NO_PYTEST),
        _shell("python -m pytest -q", _RAN),
    ]
    out = host.handle("gaia/memory/tool_lessons", _calls_turn(project, calls))
    lessons = [r for r in _rows(store, memory_mod.LESSON_SOURCE)]
    assert out["learned"] == 1
    assert len(lessons) == 1
    content, context = lessons[0]
    assert "python -m pytest -q" in content
    assert context == memory_mod.WORKSPACE_CONTEXT_PREFIX + str(project.resolve())


def test_a_refused_call_teaches_nothing(db, tmp_path):
    host, store = _tidy_host()
    refused = {"status": "denied", "error": "The person declined.", "executed": False}
    host.handle(
        "gaia/memory/tool_lessons",
        _calls_turn(tmp_path, [_shell("pytest -q", refused)]),
    )
    assert _rows(store, "error_auto") == []


def test_calls_from_before_an_erase_are_not_kept(db, tmp_path):
    host, store = _tidy_host()
    before = store.erase_count()
    store.clear_all()
    out = host.handle(
        "gaia/memory/tool_lessons",
        _calls_turn(tmp_path, [_shell("pytest -q", _NO_PYTEST)], erase_count=before),
    )
    assert out["replayed"] == 0
    assert _rows(store, "error_auto") == []


def test_a_call_list_that_is_not_one_is_refused(db, tmp_path):
    host, _ = _tidy_host()
    with pytest.raises(Exception, match="tool_calls must be a list"):
        host.handle("gaia/memory/tool_lessons", _calls_turn(tmp_path, {"tool": "x"}))


# --- learned procedures: recalled into a turn, and counted after it ---------------


def _unit(seed: int):
    vec = np.zeros(memory_mod.EMBEDDING_DIM, dtype=np.float32)
    vec[seed] = 1.0
    return vec


def _learned(path, name="count-csv-lines", seed=0, tools=("bash_execute",)) -> str:
    """A procedure as gaiapy's synthesis stores it, its trigger embedded as *seed*."""
    store = MemoryStore(db_path=path)
    try:
        return store.put_skill(
            name=name,
            when_to_use="Count the lines in each CSV file in a folder.",
            markdown_body="1. List the CSV files.\n2. Count each one's lines.",
            tools_required=list(tools),
            success_count=3,
            attempt_count=3,
            provenance={"source": "synthesized", "from_sessions": ["s1", "s2", "s3"]},
            embedding=memory_mod._embedding_to_blob(_unit(seed)),
        )
    finally:
        store.close()


@pytest.fixture
def goals(db, monkeypatch):
    """Goals embed by keyword: a CSV goal lands on seed 0, anything else on seed 5."""

    def started(self):
        # The embedder's startup step that matters here: indexing learned procedures.
        self._rebuild_proc_vector_index()
        return True

    monkeypatch.setattr(MemoryMixin, "_start_memory_embedder", started)
    monkeypatch.setattr(
        MemoryMixin,
        "_embed_text",
        lambda self, text: _unit(0 if "csv" in text.lower() else 5),
    )
    return db


def _recall(goal, **extra):
    (reply,) = _exchange(("gaia/memory/recall", _turn(goal=goal, **extra)))
    return reply["result"]


def test_a_matching_goal_recalls_the_procedure_with_its_tools(goals):
    sid = _learned(goals)
    out = _recall("How many lines are in the CSV files here?")
    assert "RECALLED PROCEDURES" in out["prompt"]
    assert "## count-csv-lines" in out["prompt"]
    assert out["procedures"] == [{"id": sid, "tools": ["bash_execute"]}]


def test_an_unrelated_goal_recalls_nothing(goals):
    _learned(goals)
    assert _recall("What is the capital of France?") == {"prompt": "", "procedures": []}


def test_a_private_chat_recalls_without_marking_the_procedure_used(goals):
    sid = _learned(goals)
    assert _recall("count the csv lines", private=True)["procedures"]
    store = MemoryStore(db_path=goals)
    try:
        (row,) = store.search_skills(skill_id=sid)
        assert not row.get("last_used_at")
    finally:
        store.close()
    _recall("count the csv lines")
    store = MemoryStore(db_path=goals)
    try:
        (row,) = store.search_skills(skill_id=sid)
        assert row.get("last_used_at")
    finally:
        store.close()


def _counts(path, sid):
    store = MemoryStore(db_path=path)
    try:
        (row,) = store.search_skills(
            skill_id=sid, enabled_only=False, include_superseded=True
        )
        return row["success_count"], row["attempt_count"], row["enabled"]
    finally:
        store.close()


def _outcome(sid, decisions, tools=("bash_execute",)):
    (reply,) = _exchange(
        (
            "gaia/memory/procedure_outcome",
            _turn(procedures=[{"id": sid, "tools": list(tools)}], decisions=decisions),
        )
    )
    return reply


def test_an_approval_for_its_tool_counts_a_success(goals):
    sid = _learned(goals)
    assert _outcome(sid, [["bash_execute", True]])["result"] == {"counted": 1}
    assert _counts(goals, sid)[:2] == (4, 4)


def test_a_decline_counts_a_failure_and_another_tool_counts_nothing(goals):
    sid = _learned(goals)
    _outcome(sid, [["web_fetch", False]])
    assert _counts(goals, sid)[:2] == (3, 3)
    _outcome(sid, [["bash_execute", True], ["bash_execute", False]])
    assert _counts(goals, sid)[:2] == (3, 4)


def test_repeated_declines_retire_the_procedure(goals):
    sid = _learned(goals)
    for _ in range(6):
        _outcome(sid, [["bash_execute", False]])
    assert _counts(goals, sid)[2] in (0, False)
    assert _recall("count the csv lines")["procedures"] == []


def test_a_malformed_outcome_is_refused(goals):
    sid = _learned(goals)
    reply = _outcome(sid, [["bash_execute", "yes"]])
    assert "error" in reply
    assert _counts(goals, sid)[:2] == (3, 3)
