# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Extracted memories stay with their workspace, and file contents aren't kept.

Seen in an eval run: a chat's reasoning quoted memory saying sync.toml "has
been updated to set retention_days to 30". It was a fact extracted weeks
earlier in another project, filed under ``global``, so every later chat read
it as true and stalled on a file that said otherwise.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from gaia.agents.base.memory import MemoryMixin, _claims_file_state
from tests.unit.test_memory_mixin import (
    FakeAgent,
    _make_mock_embedder,
    _mock_v2_init_context,
)

HERE = "workspace:/work/project-a"
ELSEWHERE = "workspace:/work/project-b"


@pytest.fixture
def host(tmp_path):
    class _Host(MemoryMixin, FakeAgent):
        pass

    agent = _Host()
    with _mock_v2_init_context():
        agent.init_memory(db_path=tmp_path / "memory.db", context="global")
    agent._embedder = _make_mock_embedder()
    agent._lesson_context_cache = HERE
    return agent


def _contexts(host):
    rows = host._memory_store._conn.execute(
        "SELECT content, context FROM knowledge"
    ).fetchall()
    return dict(rows)


@pytest.mark.parametrize(
    "content",
    [
        "sync.toml has been updated to set retention_days to 30",
        "The config at C:\\work\\app.ini sets the port to 8080",
        "report.xlsx contains the Q3 totals",
    ],
)
def test_a_claim_about_a_file_is_file_state(content):
    assert _claims_file_state(content)


@pytest.mark.parametrize(
    "content",
    [
        "User ships on Fridays",
        "User's manager is Sarah Chen",
        "User keeps notes in Markdown",
    ],
)
def test_a_fact_about_the_user_is_not(content):
    assert not _claims_file_state(content)


def test_the_extractor_drops_what_a_file_holds(host):
    ops = [
        {
            "op": "add",
            "category": "fact",
            "content": "sync.toml has been updated to set retention_days to 30",
            "grounded": "user",
        },
        {
            "op": "add",
            "category": "fact",
            "content": "User ships on Fridays",
            "grounded": "user",
        },
    ]
    host.chat = MagicMock()
    host.chat.send_messages.return_value = MagicMock(text=json.dumps(ops))

    kept = host._extract_via_llm("user text", "assistant reply", [])

    assert [op["content"] for op in kept] == ["User ships on Fridays"]


def test_a_project_fact_is_filed_under_its_workspace(host):
    host._execute_extraction_operations(
        [
            {"op": "add", "category": "fact", "content": "The app deploys on Fly"},
            {
                "op": "add",
                "category": "fact",
                "content": "User's manager is Sarah Chen",
                "scope": "user",
            },
            {"op": "add", "category": "preference", "content": "User likes tables"},
        ],
        [],
        context="global",
        workspace=HERE,
    )

    assert _contexts(host) == {
        "The app deploys on Fly": HERE,
        "User's manager is Sarah Chen": "global",
        "User likes tables": "global",
    }


def test_an_explicit_context_is_kept(host):
    host._execute_extraction_operations(
        [{"op": "add", "category": "fact", "content": "The app deploys on Fly"}],
        [],
        context="work",
        workspace=None,
    )

    assert _contexts(host) == {"The app deploys on Fly": "work"}


def test_another_workspaces_facts_stay_out_of_this_chat(host):
    store = host._memory_store
    store.store(category="fact", content="Project A uses Postgres", context=HERE)
    store.store(category="fact", content="Project B uses MySQL", context=ELSEWHERE)
    store.store(category="fact", content="User ships on Fridays", context="global")

    shown = {item["content"] for item in host._get_context_items("fact", "global")}

    assert shown == {"Project A uses Postgres", "User ships on Fridays"}
    assert not host._other_workspace({"context": HERE})
    assert host._other_workspace({"context": ELSEWHERE})
    assert not host._other_workspace({"context": "global"})


@pytest.mark.parametrize(
    "content",
    [
        "User has 5 years of Node.js experience",
        "User includes Vue.js in every new project",
        "User's team lists Next.js as its default framework",
    ],
)
def test_a_framework_named_like_a_file_is_not_a_file(content):
    assert not _claims_file_state(content)


def test_outside_a_project_nothing_is_filed_under_a_workspace(host, monkeypatch):
    """The lesson key falls back to any approved folder; that is no project."""
    monkeypatch.setattr(
        "gaia.agents.base.project_map.resolve_project_root",
        lambda explicit, start=None: None,
    )

    assert host._extraction_workspace() is None


def test_inside_a_project_facts_go_under_its_workspace(host, monkeypatch):
    monkeypatch.setattr(
        "gaia.agents.base.project_map.resolve_project_root",
        lambda explicit, start=None: "/work/project-a",
    )

    assert host._extraction_workspace() == HERE


def test_other_workspaces_do_not_use_up_the_limit(host):
    store = host._memory_store
    store.store(category="fact", content="Project A uses Postgres", context=HERE)
    for n in range(3):
        store.store(category="fact", content=f"Project B detail {n}", context=ELSEWHERE)

    shown = [item["content"] for item in host._get_context_items("fact", "global", 1)]

    assert shown == ["Project A uses Postgres"]
