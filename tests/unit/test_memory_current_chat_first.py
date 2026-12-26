# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The current conversation outranks saved memory, and memory stays reachable.

#11329: asked about something said one message earlier, the agent opened with
"I don't have it stored" and an unrelated saved fact. Nothing in the memory
instructions or the memory tools' descriptions said the chat answers first, so
a question that sounded like a stored fact went to memory. The rules now say to
answer from this chat and to search only for what it does not hold, while a
question about an earlier chat still goes to memory.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from gaia.agents.base.memory import STABLE_MEMORY_PROMPT_CHARS, MemoryMixin
from gaia.agents.base.memory_store import MemoryStore
from gaia.agents.base.tools import _TOOL_REGISTRY


class _Host(MemoryMixin):
    """Memory on its own store, with no embedder and no agent loop."""

    def __init__(self, store: MemoryStore):
        self._memory_store = store
        self._memory_context = "global"
        self._memory_session_id = "s1"
        self._session_lessons = []
        self._vector_index = None
        self._vector_id_map = []

    def _embed_text(self, text):
        raise RuntimeError("no embedder in unit tests")


@pytest.fixture
def store(tmp_path):
    db = MemoryStore(db_path=tmp_path / "memory.db")
    yield db
    db.close()


@pytest.fixture
def host(store):
    return _Host(store)


@contextmanager
def _memory_tool_entries(host: _Host):
    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    try:
        host.register_memory_tools()
        yield dict(_TOOL_REGISTRY)
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def _flat(text: str) -> str:
    """*text* with its source line wrapping collapsed, for phrase checks."""
    return " ".join(text.split())


class TestThePromptPutsThisChatFirst:
    def test_the_rule_comes_before_the_other_memory_advice(self, host):
        prompt = host._build_stable_memory_prompt()
        flat = _flat(prompt)

        assert prompt.index("THIS CHAT FIRST") < prompt.index("GREETINGS")
        assert "no memory search" in flat
        assert "no note on what is or isn't stored" in flat
        assert "no unrelated saved fact" in flat

    def test_earlier_chats_still_search_memory(self, host):
        prompt = host._build_stable_memory_prompt()

        assert "such as an earlier chat" in prompt
        assert "'As I told you…' / 'you forgot X' → check with recall() or" in prompt

    def test_memory_is_still_on(self, host):
        prompt = host._build_stable_memory_prompt()

        assert "USE IT PROACTIVELY" in prompt
        assert "recall(category='note', domain='journal')" in prompt

    def test_the_rule_survives_the_prompt_cap(self, host, store):
        store.seed_bulk(
            [
                {"content": f"fact number {i} " + "x" * 150, "category": "fact"}
                for i in range(60)
            ]
        )

        prompt = host._build_stable_memory_prompt()

        assert "THIS CHAT FIRST" in prompt
        assert len(prompt) <= STABLE_MEMORY_PROMPT_CHARS


class TestTheToolsSayWhatTheChatHolds:
    def test_recall_is_for_what_the_chat_does_not_hold(self, host):
        with _memory_tool_entries(host) as entries:
            description = entries["recall"]["description"]

        assert "This chat answers first" in description
        assert "do not search" in description
        assert "earlier chat" in description

    def test_search_past_conversations_keeps_working(self, host):
        with _memory_tool_entries(host) as entries:
            description = entries["search_past_conversations"]["description"]

        assert description.startswith("Search earlier conversations")
        assert "Prefer what this chat already says" in description

    def test_the_per_turn_memory_context_says_the_chat_comes_first(self, host, store):
        kid = store.store(category="fact", content="Project code word is heron-42")
        host._recall_memories_for_turn = lambda query: [store.get_item(kid)]
        host._memory_turn_query = "what is my gate code word?"

        ctx = host.get_memory_dynamic_context()

        assert "this chat comes first" in ctx
        assert "heron-42" in ctx
