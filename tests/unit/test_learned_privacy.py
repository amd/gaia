# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for #2867: privacy, retention, and erasure of learned data."""

from __future__ import annotations

import argparse
import json

import numpy as np
import pytest

from gaia.agents.base.memory_store import MemoryStore
from gaia.agents.base.procedural_memory import ProceduralMemoryMixin
from gaia.agents.base.skill_deltas import parse_sections
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.skill_learning_tools import SkillLearningToolsMixin
from gaia.cli import _handle_memory_forget
from gaia.skills.manager import Skill


class _DummyLearningAgent(SkillLearningToolsMixin):
    def __init__(self, store: MemoryStore, skill: Skill, *, incognito: bool = False):
        self._memory_store = store
        self.loaded_skills = {skill.name: skill}
        self._incognito = incognito
        self._incognito_reason = "private" if incognito else None
        self._provenance = "user_instruction"

    def learned_skills_enabled(self) -> bool:
        return True

    def learned_skill_scope(self) -> str:
        return "test-agent"

    def turn_content_provenance(self) -> str:
        return self._provenance


def _sample_skill() -> Skill:
    body = "## Brief shape\n\nKeep the brief under five lines.\n"
    return Skill(
        name="daily-brief",
        description="Summarize daily mail",
        body=body,
        root="bundled",
        version="1.0.0",
    )


def test_delta_payload_stores_lesson_not_evidence(tmp_path):
    store = MemoryStore(str(tmp_path / "memory.db"))
    try:
        skill = _sample_skill()
        agent = _DummyLearningAgent(store, skill)
        agent.register_skill_learning_tools()
        tool_fn = _TOOL_REGISTRY["remember_skill_lesson"]["function"]
        res = tool_fn(
            skill="daily-brief",
            section="brief-shape",
            corrected_text="Keep the brief under three bullets.",
            reason="User prefers compact bullets",
        )
        assert res["status"] == "success"
        rows = store.search_deltas(base_name="daily-brief", scope="test-agent")
        assert len(rows) == 1
        row = rows[0]
        assert row["provenance"]["source"] == "user_instruction"
        assert "raw_email_body" not in json.dumps(row)
        assert row["payload"]["body"].endswith("Keep the brief under three bullets.")
    finally:
        store.close()


def test_incognito_suppresses_delta_writes_honestly(tmp_path):
    store = MemoryStore(str(tmp_path / "memory.db"))
    try:
        skill = _sample_skill()
        agent = _DummyLearningAgent(store, skill, incognito=True)
        agent.register_skill_learning_tools()
        tool_fn = _TOOL_REGISTRY["remember_skill_lesson"]["function"]
        res = tool_fn(
            skill="daily-brief",
            section="brief-shape",
            corrected_text="Keep the brief under three bullets.",
            reason="User prefers compact bullets",
        )
        assert res["status"] == "error"
        assert "nothing is saved" in res["message"].lower()
        assert store.search_deltas(base_name="daily-brief", scope="test-agent") == []
    finally:
        store.close()


def test_forget_learned_deletes_rows_embeddings_and_purges_the_vector_index(tmp_path):
    store = MemoryStore(str(tmp_path / "memory.db"))
    try:
        skill = _sample_skill()
        sec = parse_sections(skill.body)[0]
        digest = sec.digest
        emb = np.ones(4, dtype=np.float32).tobytes()

        for scope in ("agent-a", "agent-b"):
            delta_id = store.put_delta(
                base_name="daily-brief",
                scope=scope,
                kind="replace_section",
                anchor_section=sec.slug,
                anchor_digest=digest,
                payload={"body": "## Brief shape\n\nUpdated.\n"},
                provenance={"source": "user_instruction"},
                base_root="bundled",
                base_version="1.0.0",
            )
            store._conn.execute(
                "UPDATE skill_deltas SET embedding = ? WHERE id = ?",
                (emb, delta_id),
            )
            store._conn.commit()
        proc_id = store.put_skill(
            name="daily-brief",
            when_to_use="summarize daily mail",
            markdown_body="Step 1",
            embedding=emb,
        )

        class _ProcHost(ProceduralMemoryMixin):
            def __init__(self, mem_store):
                self._memory_store = mem_store
                self._proc_vector_index = None
                self._proc_vector_id_map = []
                self._recalled_skill_prompt = "stale"

            def _active_embedding_dim(self) -> int:
                return 4

        host = _ProcHost(store)
        host._rebuild_proc_vector_index()
        assert host._proc_vector_id_map == [proc_id]

        # Scoped delete removes only agent-a's delta and leaves agent-b + proc_id.
        scoped = host.forget_learned(agent="agent-a", skill="daily-brief")
        assert scoped == {"skill_deltas": 1, "procedures": 0}
        assert len(store.search_deltas(scope="agent-a")) == 0
        assert len(store.search_deltas(scope="agent-b")) == 1
        assert host._proc_vector_id_map == [proc_id]

        # Unscoped skill delete removes agent-b's delta + proc-1 and purges the vector index.
        unscoped = host.forget_learned(skill="daily-brief")
        assert unscoped == {"skill_deltas": 1, "procedures": 1}
        assert store.search_deltas(base_name="daily-brief") == []
        assert host._proc_vector_index.ntotal == 0
        assert host._proc_vector_id_map == []
        assert host._recalled_skill_prompt == ""
    finally:
        store.close()


def test_cli_memory_forget_learned(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "memory.db"
    store = MemoryStore(str(db_path))
    try:
        skill = _sample_skill()
        sec = parse_sections(skill.body)[0]
        digest = sec.digest
        store.put_delta(
            base_name="daily-brief",
            scope="cli-agent",
            kind="replace_section",
            anchor_section=sec.slug,
            anchor_digest=digest,
            payload={"body": "## Brief shape\n\nUpdated.\n"},
            provenance={"source": "user_instruction"},
            base_root="bundled",
            base_version="1.0.0",
        )
    finally:
        store.close()

    monkeypatch.setattr(
        "gaia.agents.base.memory_store.MemoryStore",
        lambda: MemoryStore(str(db_path)),
    )
    _handle_memory_forget(
        argparse.Namespace(learned=True, agent="cli-agent", skill="daily-brief")
    )
    out = capsys.readouterr().out
    assert "Deleted 1 learned skill delta(s)" in out

    verify = MemoryStore(str(db_path))
    try:
        assert verify.search_deltas(scope="cli-agent") == []
    finally:
        verify.close()


def test_forget_learned_scrubs_deleted_text_from_disk_and_wal(tmp_path):
    db_path = tmp_path / "memory.db"
    delta_marker = "UNIQUE_SCRUB_MARKER_2867_DELTA"
    proc_marker = "UNIQUE_SCRUB_MARKER_2867_PROC"
    store = MemoryStore(str(db_path))
    try:
        skill = _sample_skill()
        sec = parse_sections(skill.body)[0]
        store.put_delta(
            base_name="daily-brief",
            scope="scrub-agent",
            kind="replace_section",
            anchor_section=sec.slug,
            anchor_digest=sec.digest,
            payload={"body": f"## Brief shape\n\n{delta_marker}\n"},
            provenance={"source": "user_instruction"},
            base_root="bundled",
            base_version="1.0.0",
        )
        store.put_skill(
            name="scrub-proc",
            when_to_use="scrub test",
            markdown_body=proc_marker,
        )
        counts = store.forget_learned()
        assert counts == {"skill_deltas": 1, "procedures": 1}
    finally:
        store.close()

    raw_db = db_path.read_bytes()
    assert delta_marker.encode("utf-8") not in raw_db
    assert proc_marker.encode("utf-8") not in raw_db
    wal_path = tmp_path / "memory.db-wal"
    if wal_path.exists():
        raw_wal = wal_path.read_bytes()
        assert delta_marker.encode("utf-8") not in raw_wal
        assert proc_marker.encode("utf-8") not in raw_wal


def test_cli_memory_forget_learned_unscoped_confirmation(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "memory.db"
    store = MemoryStore(str(db_path))
    try:
        skill = _sample_skill()
        sec = parse_sections(skill.body)[0]
        store.put_delta(
            base_name="daily-brief",
            scope="cli-agent",
            kind="replace_section",
            anchor_section=sec.slug,
            anchor_digest=sec.digest,
            payload={"body": "## Brief shape\n\nKeep.\n"},
            provenance={"source": "user_instruction"},
            base_root="bundled",
            base_version="1.0.0",
        )
        store.put_skill(
            name="daily-proc",
            when_to_use="test",
            markdown_body="Step 1",
        )
    finally:
        store.close()

    monkeypatch.setattr(
        "gaia.agents.base.memory_store.MemoryStore",
        lambda: MemoryStore(str(db_path)),
    )

    # Declining the unscoped confirmation aborts with non-zero exit and deletes nothing.
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")
    with pytest.raises(SystemExit) as exc_info:
        _handle_memory_forget(
            argparse.Namespace(learned=True, agent=None, skill=None, yes=False)
        )
    assert exc_info.value.code != 0
    out = capsys.readouterr().out
    assert "1 learned skill delta(s) and 1 learned procedure(s)" in out

    check = MemoryStore(str(db_path))
    try:
        assert check.count_learned() == {"skill_deltas": 1, "procedures": 1}
    finally:
        check.close()

    # Passing --yes skips the prompt and deletes everything.
    def _no_prompt(_prompt=""):
        raise AssertionError("input() should not be called with --yes")

    monkeypatch.setattr("builtins.input", _no_prompt)
    _handle_memory_forget(
        argparse.Namespace(learned=True, agent=None, skill=None, yes=True)
    )
    out = capsys.readouterr().out
    assert "Deleted 1 learned skill delta(s) and 1 learned procedure(s)" in out

    verify = MemoryStore(str(db_path))
    try:
        assert verify.count_learned() == {"skill_deltas": 0, "procedures": 0}
    finally:
        verify.close()


def test_forget_learned_skill_keeps_renamed_predecessor_retired(tmp_path):
    store = MemoryStore(str(tmp_path / "memory.db"))
    try:
        emb = np.ones(4, dtype=np.float32).tobytes()
        old_id = store.put_skill(
            name="draft-brief",
            when_to_use="summarize daily mail",
            markdown_body="Old steps",
            embedding=emb,
        )
        new_id = store.put_skill(
            name="daily-brief",
            when_to_use="summarize daily mail",
            markdown_body="New steps",
            embedding=emb,
        )
        assert store.supersede_skill(old_id, new_id)

        class _ProcHost(ProceduralMemoryMixin):
            def __init__(self, mem_store):
                self._memory_store = mem_store
                self._proc_vector_index = None
                self._proc_vector_id_map = []
                self._recalled_skill_prompt = ""

            def _active_embedding_dim(self) -> int:
                return 4

        host = _ProcHost(store)
        assert host.forget_learned(skill="daily-brief") == {
            "skill_deltas": 0,
            "procedures": 1,
        }
        # The predecessor carries another name, so it is not erased, but it
        # must not come back into recall either.
        assert store.search_skills(name="draft-brief") == []
        assert (
            len(store.search_skills(name="draft-brief", include_superseded=True)) == 1
        )
        assert host._proc_vector_id_map == []
    finally:
        store.close()


def test_cli_memory_forget_reports_a_blocked_scrub(tmp_path, monkeypatch, capsys):
    from gaia.agents.base.memory_store import MemoryScrubError

    db_path = tmp_path / "memory.db"

    def _blocked(self, **_kwargs):
        raise MemoryScrubError("Memory was erased, but close other GAIA windows")

    monkeypatch.setattr(MemoryStore, "forget_learned", _blocked)
    monkeypatch.setattr(
        "gaia.agents.base.memory_store.MemoryStore",
        lambda: MemoryStore(str(db_path)),
    )
    with pytest.raises(SystemExit) as exc_info:
        _handle_memory_forget(
            argparse.Namespace(learned=True, agent="a", skill=None, yes=True)
        )
    assert exc_info.value.code == 1
    out = capsys.readouterr().out
    assert "close other GAIA windows" in out
    assert "Deleted" not in out
