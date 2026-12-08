# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The model can't save a bare value that a later chat could never find (#9718).

Asked "remember the router admin page is 192.168.1.1", the model saved just
"192.168.1.1". A new chat searched memory for "router admin page", found
nothing, and looked the address up on the web instead. remember and
update_memory now refuse a fact with no words and ask for the full statement.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import List

import pytest

from gaia.agents.base.memory import MemoryMixin, _bare_value_refusal
from gaia.agents.base.memory_store import MemoryStore
from gaia.agents.base.tools import _TOOL_REGISTRY

BARE = [
    "192.168.1.1",
    " 8141 ",
    "+1 (555) 010-0199",
    "2026-12-31",
    "$42.50",
    "v2.3.1",
    "#7",
    "10.0.0.7:8080/",
    "::1",
    "3.14159",
    "١٢٣",  # Arabic-Indic digits are digits, not words
]

WORDED = [
    "The router admin page is 192.168.1.1",
    "Port 8141",
    "Likes tea",
    "My locker is B12",
    "يحب الشاي",  # Arabic: likes tea
    "喜欢茶",  # Chinese: likes tea
    "Kühlschrank kaputt",
    "Ünal",
]


class _Host(MemoryMixin):
    def __init__(self, store: MemoryStore):
        self._memory_store = store
        self._memory_context = "global"
        self._memory_session_id = "s1"
        self._session_lessons = []
        self._vector_index = None
        self._vector_id_map = []

    def _embed_text(self, text):
        raise RuntimeError("no embedder in unit tests")

    def user_says(self, message: str) -> None:
        self._original_user_input = message
        self._turn_said_at = "turn-1"
        self._turn_tool_record = []


@pytest.fixture
def store(tmp_path):
    db = MemoryStore(db_path=tmp_path / "memory.db")
    yield db
    db.close()


@contextmanager
def _memory_tools(host: _Host):
    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    try:
        host.register_memory_tools()
        yield {name: entry["function"] for name, entry in _TOOL_REGISTRY.items()}
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def _contents(store: MemoryStore) -> List[str]:
    return [row["content"] for row in store.get_all_knowledge(limit=100)["items"]]


@pytest.mark.parametrize("fact", BARE)
def test_a_bare_value_is_refused(fact):
    refusal = _bare_value_refusal(fact)
    assert refusal is not None
    assert refusal["status"] == "error"
    assert "full statement" in refusal["message"]


@pytest.mark.parametrize("fact", WORDED + ["", "   "])
def test_a_fact_with_words_is_not_refused(fact):
    assert _bare_value_refusal(fact) is None


def test_remember_refuses_the_bare_value_and_keeps_the_full_statement(store):
    host = _Host(store)
    host.user_says("ok then just remember the router admin page is 192.168.1.1")
    with _memory_tools(host) as tools:
        refused = tools["remember"](fact="192.168.1.1")
        saved = tools["remember"](fact="The router admin page is 192.168.1.1")

    assert refused["status"] == "error"
    assert "has no words saying what it is" in refused["message"]
    assert saved["status"] != "error", saved
    assert _contents(store) == ["The router admin page is 192.168.1.1"]
    hits = store.search("router admin page")
    assert hits and "192.168.1.1" in hits[0]["content"]


def test_a_secret_still_gets_the_credential_refusal_not_the_bare_one(store):
    host = _Host(store)
    host.user_says("remember my wifi password is Tr0ub4dor&3 so I don't lose it")
    with _memory_tools(host) as tools:
        result = tools["remember"](fact="Tr0ub4dor&3")

    assert result["status"] == "skipped"
    assert "credential" in result["message"]
    assert _contents(store) == []


def test_update_memory_cannot_strip_a_fact_to_a_bare_value(store):
    host = _Host(store)
    host.user_says("remember the router admin page is 192.168.1.1")
    with _memory_tools(host) as tools:
        tools["remember"](fact="The router admin page is 192.168.1.1")
        (row,) = store.get_all_knowledge(limit=10)["items"]
        result = tools["update_memory"](knowledge_id=row["id"], content="192.168.0.1")

    assert result["status"] == "error"
    assert _contents(store) == ["The router admin page is 192.168.1.1"]
