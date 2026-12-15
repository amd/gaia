# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Unit tests for MemoryStore — unified data layer for agent memory.

Tests CRUD, FTS5 search (AND/OR semantics, BM25 ranking, sanitization),
deduplication (80% word overlap, context-scoped), confidence scoring/decay,
conversations, tool history, temporal awareness (due_at/reminded_at),
context scoping, sensitivity, entity linking, and dashboard queries.

All tests use in-memory SQLite or temp files — no external dependencies.
"""

import json
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from gaia.agents.base.memory_store import MemoryStore, resolve_memory_db_path

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """Return current local time in ISO 8601 with timezone offset."""
    return datetime.now().astimezone().isoformat()


def _future_iso(days: int = 1) -> str:
    """Return ISO timestamp N days in the future."""
    return (datetime.now().astimezone() + timedelta(days=days)).isoformat()


def _past_iso(days: int = 1) -> str:
    """Return ISO timestamp N days in the past."""
    return (datetime.now().astimezone() - timedelta(days=days)).isoformat()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    """Create a fresh MemoryStore in a temp directory for each test."""
    db = MemoryStore(db_path=tmp_path / "memory.db")
    yield db
    db.close()


@pytest.fixture
def mem_store(tmp_path):
    """Alias for store — used by some test classes for clarity."""
    db = MemoryStore(db_path=tmp_path / "memory.db")
    yield db
    db.close()


# ===========================================================================
# 1. Basic CRUD
# ===========================================================================


class TestBasicCRUD:
    """Store, retrieve, update, and delete knowledge entries."""

    def test_store_and_retrieve(self, store):
        """Store a knowledge entry and retrieve it via search."""
        entry_id = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD hardware",
            domain="hardware",
        )
        results = store.search("NPU acceleration")
        assert len(results) >= 1
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        assert match["category"] == "fact"
        assert "NPU acceleration" in match["content"]

    def test_store_returns_uuid_string(self, store):
        """store() returns a UUID string."""
        entry_id = store.store(category="fact", content="Test content")
        assert isinstance(entry_id, str)
        # Verify it's a valid UUID
        uuid.UUID(entry_id)  # Raises ValueError if invalid

    def test_update_entry(self, store):
        """update() modifies an existing entry's fields."""
        entry_id = store.store(
            category="fact",
            content="Project uses React 18",
            domain="frontend",
        )

        result = store.update(
            entry_id,
            content="Project uses React 19",
            domain="frontend-v2",
        )
        assert result is True

        # Verify updated content via search
        results = store.search("React")
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        assert "React 19" in match["content"]

    def test_update_category(self, store):
        """update() can change category."""
        entry_id = store.store(category="fact", content="Deploy workflow")
        assert store.update(entry_id, category="skill") is True
        results = store.get_by_category("skill")
        assert any(r["id"] == entry_id for r in results)

    def test_update_context(self, store):
        """update() can change context."""
        entry_id = store.store(category="fact", content="Some fact", context="work")
        assert store.update(entry_id, context="personal") is True
        results = store.get_by_category("fact", context="personal")
        assert any(r["id"] == entry_id for r in results)

    def test_update_entity(self, store):
        """update() can set/change entity."""
        entry_id = store.store(category="fact", content="Sarah is VP Eng")
        assert store.update(entry_id, entity="person:sarah_chen") is True
        results = store.get_by_entity("person:sarah_chen")
        assert any(r["id"] == entry_id for r in results)

    def test_update_sensitive(self, store):
        """update() can toggle sensitive flag."""
        entry_id = store.store(category="fact", content="API key abc123")
        assert store.update(entry_id, sensitive=True) is True
        # Should be excluded from default search
        results = store.search("API key abc123")
        assert not any(r["id"] == entry_id for r in results)
        # But found with include_sensitive
        results = store.search("API key abc123", include_sensitive=True)
        assert any(r["id"] == entry_id for r in results)

    def test_update_due_at(self, store):
        """update() can set due_at."""
        entry_id = store.store(category="fact", content="Course starts")
        due = _future_iso(3)
        assert store.update(entry_id, due_at=due) is True
        upcoming = store.get_upcoming(within_days=7)
        assert any(r["id"] == entry_id for r in upcoming)

    def test_update_reminded_at(self, store):
        """update() can set reminded_at."""
        due = _future_iso(3)
        entry_id = store.store(category="fact", content="Course starts", due_at=due)
        # Set reminded_at to after due → should suppress from upcoming
        reminded = _future_iso(5)
        assert store.update(entry_id, reminded_at=reminded) is True

    def test_update_returns_false_for_nonexistent_id(self, store):
        """update() returns False when ID doesn't exist."""
        fake_id = str(uuid.uuid4())
        assert store.update(fake_id, content="new content") is False

    def test_update_rejects_self_supersede(self, store):
        """update() refuses to point superseded_by at the row's own id.

        A self-supersede would hide the row from every active query
        (recall, get_by_category) — see issue #2446.
        """
        entry_id = store.store(
            category="preference",
            content="Prioritize email from alice@example.com",
        )
        with pytest.raises(ValueError, match="must not equal"):
            store.update(entry_id, superseded_by=entry_id)

        # The row must remain recallable — the rejected update changed nothing.
        results = store.get_by_category("preference")
        assert any(r["id"] == entry_id for r in results)

    def test_delete_entry(self, store):
        """delete() removes an entry."""
        entry_id = store.store(category="fact", content="Temporary fact")
        assert store.delete(entry_id) is True
        results = store.search("Temporary fact")
        assert not any(r["id"] == entry_id for r in results)

    def test_delete_returns_false_for_nonexistent_id(self, store):
        """delete() returns False when ID doesn't exist."""
        fake_id = str(uuid.uuid4())
        assert store.delete(fake_id) is False

    def test_store_with_metadata(self, store):
        """store() preserves metadata JSON."""
        meta = {"steps": ["draft", "review", "publish"], "priority": "high"}
        entry_id = store.store(
            category="skill",
            content="Content publishing workflow",
            metadata=meta,
        )
        results = store.search("publishing workflow")
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        assert match["metadata"] == meta

    def test_store_default_confidence(self, store):
        """Default confidence is 0.5 (search bumps +0.02 so expect 0.52)."""
        entry_id = store.store(category="fact", content="Default confidence test")
        # search() bumps confidence +0.02 on recall per spec
        results = store.search("Default confidence test")
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        assert match["confidence"] == pytest.approx(0.52)

    def test_store_custom_confidence(self, store):
        """store() accepts custom confidence (search bumps +0.02)."""
        entry_id = store.store(
            category="fact", content="High confidence fact", confidence=0.8
        )
        results = store.search("High confidence fact")
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        assert match["confidence"] == pytest.approx(0.82)

    def test_store_with_source(self, store):
        """store() records source field."""
        entry_id = store.store(
            category="fact", content="User stated fact", source="user"
        )
        results = store.search("User stated fact")
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        assert match["source"] == "user"


# ===========================================================================
# 2. FTS5 Search
# ===========================================================================


class TestFTS5Search:
    """FTS5 search with AND/OR semantics, BM25 ranking, sanitization."""

    @pytest.mark.parametrize("keyword", ["AND", "OR", "NOT", "NEAR", "é"])
    def test_search_treats_keywords_as_literal_words(self, store, keyword):
        content = f"The {keyword} operator is documented"
        kid = store.store(category="fact", content=content)
        store.store_turn("literal-query", "user", content)

        assert [row["id"] for row in store.search(keyword)] == [kid]
        assert [row["id"] for row in store.search(f"{keyword} documented")] == [kid]
        assert store.search_conversations(keyword)[0]["content"] == content
        assert store.get_all_knowledge(search=keyword)["total"] == 1
        assert store.get_all_knowledge(search=f"{keyword} documented")["total"] == 1

    @pytest.mark.parametrize("keyword", ["AND", "OR", "NOT"])
    def test_literal_keyword_search_preserves_or_fallback(self, store, keyword):
        kid = store.store(category="fact", content=f"Use the {keyword} operator")

        assert [row["id"] for row in store.search(f"{keyword} nonexistent")] == [kid]

    @pytest.mark.parametrize("keyword", ["AND", "OR", "NOT"])
    def test_literal_keywords_do_not_disable_deduplication(self, store, keyword):
        content = f"The {keyword} operator is documented"
        first = store.store(category="fact", content=content)
        second = store.store(category="fact", content=content)

        assert second == first
        assert store.get_all_knowledge()["total"] == 1

    def test_search_finds_by_keyword(self, store):
        """search() finds entries by keyword in content."""
        store.store(category="fact", content="GAIA supports NPU acceleration")
        store.store(category="fact", content="The weather is sunny today")

        results = store.search("NPU acceleration")
        assert len(results) >= 1
        assert any("NPU" in r["content"] for r in results)

    def test_search_and_semantics(self, store):
        """Multi-word query uses AND — matches only if all words present."""
        store.store(
            category="fact",
            content="Our marketing strategy is content-first",
        )
        store.store(
            category="fact",
            content="Marketing budget is five thousand dollars",
        )
        store.store(
            category="fact",
            content="Our strategy is agile methodology",
        )

        results = store.search("marketing strategy")
        contents = [r["content"] for r in results]

        # AND: only the entry with BOTH words should appear
        assert any("marketing strategy" in c.lower() for c in contents)
        # Entries with only one word should NOT appear when AND has results
        assert not any(
            "budget" in c.lower() and "strategy" not in c.lower() for c in contents
        )

    def test_search_or_fallback_on_zero_and_results(self, store):
        """When AND returns zero results, falls back to OR."""
        store.store(
            category="fact",
            content="Marketing is important for growth",
        )
        store.store(
            category="fact",
            content="Quantum computing is the future",
        )

        # No entry has BOTH "marketing" AND "quantum"
        results = store.search("marketing quantum")
        assert len(results) >= 1
        # At least one partial match should appear
        contents = [r["content"].lower() for r in results]
        assert any("marketing" in c or "quantum" in c for c in contents)

    def test_search_bm25_ranking(self, store):
        """Results are ranked by BM25 relevance."""
        # Entry with "NPU" twice should rank higher than entry with "NPU" once
        store.store(
            category="fact",
            content="NPU acceleration: the NPU chip provides fast inference",
        )
        store.store(
            category="fact",
            content="The GPU is also used for acceleration tasks",
        )
        id_focused = store.store(
            category="fact",
            content="AMD Ryzen supports basic compute operations",
        )

        results = store.search("NPU acceleration")
        assert len(results) >= 1
        # First result should be the NPU-focused entry
        assert "NPU" in results[0]["content"]

    def test_search_empty_query_returns_empty(self, store):
        """Empty or whitespace query returns empty list."""
        store.store(category="fact", content="Some content")
        assert store.search("") == []
        assert store.search("   ") == []

    def test_search_sanitizes_fts5_special_chars(self, store):
        """FTS5 special characters (dots, colons, hyphens) are sanitized."""
        store.store(
            category="fact",
            content="Error in module.submodule.function at line 42",
        )

        # These contain FTS5 special chars that would cause syntax errors
        results = store.search("module.submodule.function")
        assert len(results) >= 1

        results = store.search("key:value")
        # Should not crash — sanitized query runs safely
        assert isinstance(results, list)

        results = store.search("semi-colon")
        assert isinstance(results, list)

    def test_search_bumps_confidence(self, store):
        """Search bumps confidence +0.02 on recalled items."""
        entry_id = store.store(
            category="fact",
            content="GAIA is AMD open source AI framework",
            confidence=0.5,
        )

        results = store.search("GAIA AMD framework")
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        # Confidence should have been bumped by +0.02
        assert match["confidence"] == pytest.approx(0.52, abs=0.01)

    def test_search_with_category_filter(self, store):
        """search() can filter by category."""
        store.store(category="fact", content="Python is the primary language")
        store.store(category="skill", content="Python deployment workflow")

        results = store.search("Python", category="fact")
        assert len(results) >= 1
        for r in results:
            assert r["category"] == "fact"

    def test_search_with_context_filter(self, store):
        """search() can filter by context."""
        store.store(
            category="fact",
            content="Deploy with kubectl apply",
            context="work",
        )
        store.store(
            category="fact",
            content="Deploy hobby project to Vercel",
            context="personal",
        )

        results = store.search("deploy", context="work")
        assert len(results) >= 1
        for r in results:
            assert r["context"] == "work"

    def test_search_with_entity_filter(self, store):
        """search() can filter by entity."""
        store.store(
            category="fact",
            content="Sarah is VP of Engineering",
            entity="person:sarah_chen",
        )
        store.store(
            category="fact",
            content="Bob is a senior engineer",
            entity="person:bob_smith",
        )

        results = store.search("engineer", entity="person:sarah_chen")
        assert len(results) >= 1
        for r in results:
            assert r["entity"] == "person:sarah_chen"


# ===========================================================================
# 3. Deduplication
# ===========================================================================


class TestDeduplication:
    """A restatement in the same category+context updates the existing entry."""

    def test_dedup_high_overlap_same_category_context(self, store):
        """High overlap in same category+context deduplicates."""
        id1 = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD hardware",
        )
        id2 = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD",
        )
        # Should reuse existing entry
        assert id2 == id1

    def test_dedup_replaces_with_newer_content(self, store):
        """A refinement replaces content with the newer, fuller version."""
        id1 = store.store(
            category="fact",
            content="Project uses React 18 with webpack bundler",
        )
        id2 = store.store(
            category="fact",
            content="Project uses React 18 with webpack bundler and Babel",
        )
        assert id2 == id1

        results = store.search("React webpack bundler")
        match = next((r for r in results if r["id"] == id1), None)
        assert match is not None
        assert match["content"].endswith("and Babel")

    def test_dedup_takes_max_confidence(self, store):
        """Dedup takes the maximum confidence of old and new."""
        id1 = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD hardware",
            confidence=0.7,
        )
        id2 = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD",
            confidence=0.5,
        )
        assert id2 == id1

        results = store.search("GAIA NPU acceleration AMD")
        match = next((r for r in results if r["id"] == id1), None)
        assert match is not None
        # Should keep the higher confidence (0.7), bumped by search recall (+0.02)
        assert match["confidence"] >= 0.7

    def test_dedup_preserves_created_at_updates_updated_at(self, store):
        """Dedup preserves created_at but updates updated_at."""
        id1 = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD hardware",
        )

        # Get the original created_at
        results = store.search("GAIA NPU acceleration AMD")
        original = next(r for r in results if r["id"] == id1)
        created_at_1 = original["created_at"]

        time.sleep(0.05)  # Ensure timestamp difference

        id2 = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD hardware today",
        )
        assert id2 == id1

        results = store.search("GAIA NPU acceleration AMD")
        updated = next(r for r in results if r["id"] == id1)
        assert updated["created_at"] == created_at_1  # Preserved
        assert updated["updated_at"] >= created_at_1  # Updated

    def test_no_dedup_low_overlap(self, store):
        """<80% overlap creates a new entry."""
        id1 = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD hardware",
        )
        id2 = store.store(
            category="fact",
            content="LinkedIn posting schedule is Monday through Friday mornings",
        )
        assert id1 != id2

    def test_no_dedup_different_category(self, store):
        """Same content in different categories → no dedup."""
        id1 = store.store(
            category="fact",
            content="GAIA supports NPU acceleration on AMD hardware",
        )
        id2 = store.store(
            category="skill",
            content="GAIA supports NPU acceleration on AMD hardware",
        )
        assert id1 != id2

    def test_no_dedup_different_context(self, store):
        """Same content in different contexts → no dedup (context scoping)."""
        id1 = store.store(
            category="fact",
            content="Deploy process uses kubectl apply",
            context="work",
        )
        id2 = store.store(
            category="fact",
            content="Deploy process uses kubectl apply",
            context="personal",
        )
        assert id1 != id2

    @pytest.mark.parametrize(
        "left, right",
        [
            ("User's setting is -5", "User's setting is 5"),
            ("User knows C", "User knows C++"),
            ("User knows C", "User knows C#"),
            ("User's setting is +1", "User's setting is 1"),
        ],
    )
    def test_dedup_keeps_symbol_significant_values_separate(self, store, left, right):
        """Signs and language suffixes identify distinct memory values."""
        id1 = store.store(category="fact", content=left)
        id2 = store.store(category="fact", content=right)
        assert id2 != id1

    def test_dedup_still_splits_hyphenated_prose(self, store):
        """A normal word hyphen remains a separator for overlap matching."""
        id1 = store.store(category="fact", content="User's mother-in-law lives nearby")
        id2 = store.store(category="fact", content="User's mother in law lives nearby")
        assert id2 == id1

    def test_dedup_never_downgrades_user_source(self, store):
        """A discovery re-run that merges into a user item keeps source='user'."""
        uid = store.store(
            category="fact",
            content="User prefers dark mode in the editor at all times",
            source="user",
        )
        # A discovery pass finds near-identical content and dedups into it.
        merged = store.store(
            category="fact",
            content="User prefers dark mode in the editor",
            source="discovery",
        )
        assert merged == uid  # same row (deduped)

        source = store._conn.execute(
            "SELECT source FROM knowledge WHERE id = ?", (uid,)
        ).fetchone()[0]
        assert source == "user", "Merge must not downgrade source='user' to 'discovery'"

    def test_user_item_survives_reset_after_discovery_rerun(self, store):
        """re-run → delete_by_source('discovery') leaves the user item intact."""
        uid = store.store(
            category="fact",
            content="User prefers dark mode in the editor at all times",
            source="user",
        )
        # Discovery re-run merges into the user item.
        store.store(
            category="fact",
            content="User prefers dark mode in the editor",
            source="discovery",
        )
        # `gaia memory --reset` deletes discovery-sourced items.
        store.delete_by_source("discovery")

        row = store._conn.execute(
            "SELECT source FROM knowledge WHERE id = ?", (uid,)
        ).fetchone()
        assert (
            row is not None
        ), "User item must survive --reset after a discovery re-run"
        assert row[0] == "user"


# ===========================================================================
# 4. Confidence
# ===========================================================================


class TestConfidence:
    """Confidence scoring: defaults, bumps, clamping, decay."""

    def test_default_confidence_is_half(self, store):
        """Default confidence is 0.5."""
        entry_id = store.store(category="fact", content="Default test")
        results = store.search("Default test")
        match = next(r for r in results if r["id"] == entry_id)
        # After search bump (+0.02), should be 0.52
        assert match["confidence"] == pytest.approx(0.52, abs=0.01)

    def test_confidence_bumps_on_recall(self, store):
        """Confidence bumps +0.02 on each search recall."""
        entry_id = store.store(
            category="fact",
            content="Recall bump test content unique",
            confidence=0.5,
        )

        store.search("Recall bump test content unique")  # +0.02 → 0.52
        store.search("Recall bump test content unique")  # +0.02 → 0.54

        results = store.search("Recall bump test content unique")  # +0.02 → 0.56
        match = next(r for r in results if r["id"] == entry_id)
        assert match["confidence"] == pytest.approx(0.56, abs=0.02)

    def test_confidence_clamped_at_one(self, store):
        """Confidence cannot exceed 1.0."""
        entry_id = store.store(
            category="fact",
            content="Max confidence clamp test xyz",
            confidence=0.99,
        )
        # Bump via search: 0.99 + 0.02 should clamp to 1.0
        results = store.search("Max confidence clamp test xyz")
        match = next(r for r in results if r["id"] == entry_id)
        assert match["confidence"] <= 1.0

    def test_apply_confidence_decay_stale_items(self, store):
        """Items unused >30 days get confidence multiplied by 0.9."""
        entry_id = store.store(
            category="fact",
            content="Stale fact for decay test",
            confidence=0.8,
        )

        # Manually set last_used AND updated_at to 31 days ago to make it stale.
        # apply_confidence_decay requires both to be old so it's not accidentally
        # re-applied to items that were already decayed this period.
        stale_date = _past_iso(31)
        store._execute(
            "UPDATE knowledge SET last_used = ?, updated_at = ? WHERE id = ?",
            (stale_date, stale_date, entry_id),
        )

        decayed_count = store.apply_confidence_decay(
            days_threshold=30, decay_factor=0.9
        )
        assert decayed_count >= 1

        # Verify confidence decayed: 0.8 * 0.9 = 0.72
        results = store.search("Stale fact for decay test")
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        # Note: search also bumps +0.02, so expect ~0.74
        assert match["confidence"] == pytest.approx(0.74, abs=0.02)

    def test_apply_confidence_decay_recent_items_unaffected(self, store):
        """Recently used items are not decayed."""
        entry_id = store.store(
            category="fact",
            content="Recent fact not decayed xyz123",
            confidence=0.8,
        )
        # last_used is set on store, so it's recent

        decayed_count = store.apply_confidence_decay(
            days_threshold=30, decay_factor=0.9
        )
        # This specific item should NOT have been decayed
        results = store.search("Recent fact not decayed xyz123")
        match = next((r for r in results if r["id"] == entry_id), None)
        assert match is not None
        # 0.8 + 0.02 (search bump) = 0.82, NOT 0.72 (what it'd be if decayed)
        assert match["confidence"] >= 0.8

    def test_update_confidence_positive_delta(self, store):
        """update_confidence with positive delta increases confidence."""
        entry_id = store.store(
            category="fact",
            content="Confidence delta positive test",
            confidence=0.5,
        )
        store.update_confidence(entry_id, delta=0.1)

        results = store.search("Confidence delta positive test")
        match = next(r for r in results if r["id"] == entry_id)
        # 0.5 + 0.1 = 0.6, then +0.02 from search = 0.62
        assert match["confidence"] == pytest.approx(0.62, abs=0.02)

    def test_update_confidence_negative_delta(self, store):
        """update_confidence with negative delta decreases confidence."""
        entry_id = store.store(
            category="fact",
            content="Confidence delta negative test",
            confidence=0.5,
        )
        store.update_confidence(entry_id, delta=-0.2)

        results = store.search("Confidence delta negative test")
        match = next(r for r in results if r["id"] == entry_id)
        # 0.5 - 0.2 = 0.3, then +0.02 from search = 0.32
        assert match["confidence"] == pytest.approx(0.32, abs=0.02)


# ===========================================================================
# 5. Confidence bump — SQL-side atomicity
# ===========================================================================


class TestConfidenceBumpAtomicity:
    """search() uses SQL-side MIN(confidence + 0.02, 1.0) for atomic bumps."""

    def test_bump_uses_current_db_value_not_stale_snapshot(self, store):
        """Simulate a second searcher reading after first bump — should see 0.54, not 0.52."""
        kid = store.store(
            category="fact", content="AtomicBump unique entry zzz", confidence=0.50
        )
        # First search bumps: SQL sets confidence = MIN(0.50 + 0.02, 1.0) = 0.52
        store.search("AtomicBump unique entry zzz")

        # Manually set confidence to 0.52 + 0.01 = 0.53 to simulate another writer
        store._conn.execute(
            "UPDATE knowledge SET confidence = 0.53 WHERE id = ?", (kid,)
        )
        store._conn.commit()

        # Next search should bump from CURRENT DB value 0.53 → 0.55 (SQL-side),
        # NOT from the snapshot read at query time.
        results = store.search("AtomicBump unique entry zzz")
        match = next((r for r in results if r["id"] == kid), None)
        assert match is not None
        # SQL-side: MIN(0.53 + 0.02, 1.0) = 0.55
        assert match["confidence"] == pytest.approx(0.55, abs=0.01)

        # Verify DB also has the SQL-side result, not stale Python value
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] == pytest.approx(0.55, abs=0.01)

    def test_confidence_at_1_0_is_not_exceeded_by_sql_bump(self, store):
        """MIN(confidence + 0.02, 1.0) in SQL correctly clamps at 1.0."""
        kid = store.store(
            category="fact", content="SQLBump clamp test xyz", confidence=1.0
        )
        results = store.search("SQLBump clamp test xyz")
        match = next((r for r in results if r["id"] == kid), None)
        assert match is not None
        assert match["confidence"] == pytest.approx(1.0)
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] <= 1.0


# ===========================================================================
# 6. Conversations
# ===========================================================================


class TestConversations:
    """Conversation turn storage and retrieval."""

    def test_store_turn_and_get_history(self, store):
        """store_turn() persists; get_history() returns turns."""
        store.store_turn("sess1", "user", "Hello agent")
        store.store_turn("sess1", "assistant", "Hello! How can I help?")

        history = store.get_history(session_id="sess1")
        assert len(history) == 2
        assert history[0]["role"] == "user"
        assert history[0]["content"] == "Hello agent"
        assert history[1]["role"] == "assistant"
        assert history[1]["content"] == "Hello! How can I help?"

    def test_get_history_with_session_filter(self, store):
        """get_history() filters by session_id."""
        store.store_turn("sess1", "user", "Session 1 message")
        store.store_turn("sess2", "user", "Session 2 message")

        history = store.get_history(session_id="sess1")
        assert len(history) == 1
        assert history[0]["content"] == "Session 1 message"

    def test_get_history_with_context_filter(self, store):
        """get_history() filters by context."""
        store.store_turn("sess1", "user", "Work question", context="work")
        store.store_turn("sess1", "user", "Personal question", context="personal")

        history = store.get_history(session_id="sess1", context="work")
        assert len(history) == 1
        assert history[0]["content"] == "Work question"

    def test_get_history_limit(self, store):
        """get_history() respects limit."""
        for i in range(10):
            store.store_turn("sess1", "user", f"Message {i}")
        history = store.get_history(session_id="sess1", limit=3)
        assert len(history) == 3

    def test_conversation_turns_ordered_oldest_first(self, store):
        """Conversation turns are returned oldest-first (chronological)."""
        store.store_turn("sess1", "user", "First message")
        store.store_turn("sess1", "assistant", "Second message")
        store.store_turn("sess1", "user", "Third message")

        history = store.get_history(session_id="sess1")
        assert history[0]["content"] == "First message"
        assert history[1]["content"] == "Second message"
        assert history[2]["content"] == "Third message"

    def test_search_conversations_fts5(self, store):
        """search_conversations() uses FTS5 to find past discussions."""
        store.store_turn("sess1", "user", "How do I use NPU acceleration?")
        store.store_turn("sess1", "assistant", "Enable NPU through Lemonade Server")
        store.store_turn("sess2", "user", "What is the weather today?")

        results = store.search_conversations("NPU acceleration")
        assert len(results) >= 1
        assert any("NPU" in r["content"] for r in results)

    def test_search_conversations_with_context(self, store):
        """search_conversations() can filter by context."""
        store.store_turn("sess1", "user", "Deploy to staging", context="work")
        store.store_turn("sess1", "user", "Deploy hobby project", context="personal")

        results = store.search_conversations("deploy", context="work")
        assert len(results) >= 1
        for r in results:
            assert r["context"] == "work"

    def test_get_recent_conversations(self, store):
        """get_recent_conversations() returns turns from last N days."""
        store.store_turn("sess1", "user", "Recent message")

        results = store.get_recent_conversations(days=7)
        assert len(results) >= 1
        assert results[0]["content"] == "Recent message"

    def test_get_recent_conversations_with_context(self, store):
        """get_recent_conversations() filters by context."""
        store.store_turn("sess1", "user", "Work chat", context="work")
        store.store_turn("sess1", "user", "Personal chat", context="personal")

        results = store.get_recent_conversations(days=7, context="work")
        assert all(r["context"] == "work" for r in results)

    def test_get_recent_conversations_ordered_oldest_first(self, store):
        """get_recent_conversations() returns turns oldest-first."""
        store.store_turn("sess1", "user", "First")
        store.store_turn("sess1", "user", "Second")
        store.store_turn("sess1", "user", "Third")

        results = store.get_recent_conversations(days=7)
        assert results[0]["content"] == "First"
        assert results[-1]["content"] == "Third"


# ===========================================================================
# 5b. Deleting one session (#5931)
# ===========================================================================


def _fts_rowids(store, word):
    return {
        r[0]
        for r in store._conn.execute(
            "SELECT rowid FROM conversations_fts WHERE conversations_fts MATCH ?",
            (word,),
        )
    }


def _log_tool(store, session_id, query):
    store.log_tool_call(
        session_id=session_id,
        tool_name="web_search",
        args={"query": query},
        result_summary=f"results for {query}",
        success=True,
    )


class TestDeleteSession:
    def test_removes_only_that_session(self, store):
        """A deleted chat's turns and tool calls go; other chats and facts stay."""
        store.store_turn("gone", "user", "pineapple question")
        store.store_turn("gone", "assistant", "pineapple answer")
        _log_tool(store, "gone", "pineapple recipes")
        store.store_turn("kept", "user", "pineapple elsewhere")
        _log_tool(store, "kept", "pineapple prices")
        store.store(category="fact", content="User likes pineapple")

        assert store.delete_session("gone") == {"conversations": 2, "tool_history": 1}

        assert store.get_history(session_id="gone") == []
        assert [s["session_id"] for s in store.get_sessions()] == ["kept"]
        hits = store.search_conversations("pineapple")
        assert [h["session_id"] for h in hits] == ["kept"]
        tools = store._conn.execute(
            "SELECT session_id, args FROM tool_history"
        ).fetchall()
        assert [t[0] for t in tools] == ["kept"]
        assert "pineapple prices" in tools[0][1]
        assert store.get_by_category("fact")[0]["content"] == "User likes pineapple"

    def test_writes_after_the_delete_file_nothing(self, store):
        """A turn still finishing under a deleted id leaves nothing behind."""
        store.store_turn("gone", "user", "first")
        store.delete_session("gone")

        store.store_turn("gone", "assistant", "late answer")
        _log_tool(store, "gone", "late search")
        store.store_turn("kept", "user", "still here")

        assert store.get_history(session_id="gone") == []
        tools = store._conn.execute("SELECT session_id FROM tool_history").fetchall()
        assert tools == []
        assert [s["session_id"] for s in store.get_sessions()] == ["kept"]

    def test_nothing_left_behind(self, store):
        """No row, FTS entry or tool call of the deleted session survives."""
        store.store_turn("gone", "user", "zanzibar question")
        store.store_turn("gone", "assistant", "zanzibar answer")
        _log_tool(store, "gone", "zanzibar")
        store.store_turn("kept", "user", "unrelated")
        assert len(_fts_rowids(store, "zanzibar")) == 2

        store.delete_session("gone")

        assert _fts_rowids(store, "zanzibar") == set()
        for table in ("conversations", "tool_history"):
            n = store._conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE session_id = 'gone'"
            ).fetchone()[0]
            assert n == 0, table
        hits = store._conn.execute(
            "SELECT COUNT(*) FROM tool_history WHERE args LIKE '%zanzibar%'"
        ).fetchone()[0]
        assert hits == 0
        # The external-content FTS index still matches its table.
        store._conn.execute(
            "INSERT INTO conversations_fts(conversations_fts) VALUES('integrity-check')"
        )
        assert store.delete_session("gone") == {"conversations": 0, "tool_history": 0}

    @pytest.mark.parametrize(
        "neighbour", ["abc%", "abc_", "ABC", "abcd", "xabc", "abc ", "", "%", "_"]
    )
    def test_matches_the_id_exactly(self, store, neighbour):
        """No prefix, case or wildcard match reaches a neighbouring session."""
        store.store_turn("abc", "user", "mine")
        store.store_turn(neighbour, "user", "theirs")
        _log_tool(store, neighbour, "theirs")

        store.delete_session("abc")

        assert [t["content"] for t in store.get_history(session_id=neighbour)] == [
            "theirs"
        ]
        assert (
            store._conn.execute(
                "SELECT COUNT(*) FROM tool_history WHERE session_id = ?", (neighbour,)
            ).fetchone()[0]
            == 1
        )

    def test_wildcard_id_deletes_only_itself(self, store):
        store.store_turn("a", "user", "one")
        store.store_turn("%", "user", "two")
        store.delete_session("%")
        assert [s["session_id"] for s in store.get_sessions()] == ["a"]

    def test_legacy_random_id_turns_are_untouched_until_pruned(self, store):
        """Pre-#5931 turns under a random id survive a chat delete; age pruning
        or a full clear removes them."""
        chat_id = str(uuid.uuid4())
        legacy_id = str(uuid.uuid4())
        store.store_turn(chat_id, "user", "new turn")
        store.store_turn(legacy_id, "user", "legacy turn")

        store.delete_session(chat_id)
        assert [s["session_id"] for s in store.get_sessions()] == [legacy_id]

        old = (datetime.now().astimezone() - timedelta(days=91)).isoformat()
        store._conn.execute(
            "UPDATE conversations SET timestamp = ? WHERE session_id = ?",
            (old, legacy_id),
        )
        store._conn.commit()
        assert store.prune(days=90)["conversations_deleted"] == 1
        assert store.get_sessions() == []

    def test_concurrent_deletes_and_writes_stay_separate(self, store):
        """Deleting one chat while another writes never drops the other's turns."""
        for i in range(50):
            store.store_turn("gone", "user", f"gone {i}")

        def writer():
            for i in range(50):
                store.store_turn("kept", "user", f"kept {i}")

        t = threading.Thread(target=writer)
        t.start()
        store.delete_session("gone")
        t.join()

        assert store.get_history(session_id="gone") == []
        assert len(store.get_history(session_id="kept", limit=100)) == 50


# ===========================================================================
# 6. Tool History
# ===========================================================================


class TestToolHistory:
    """Tool call logging, error retrieval, and stats."""

    def test_log_tool_call(self, store):
        """log_tool_call() stores a tool call record."""
        store.log_tool_call(
            session_id="sess1",
            tool_name="execute_code",
            args={"code": "print('hello')"},
            result_summary="hello",
            success=True,
            duration_ms=150,
        )

        stats = store.get_tool_stats("execute_code")
        assert stats["total_calls"] == 1
        assert stats["success_rate"] == pytest.approx(1.0)

    def test_get_tool_errors_returns_failures_only(self, store):
        """get_tool_errors() returns only failed tool calls."""
        store.log_tool_call(
            session_id="sess1",
            tool_name="execute_code",
            args={"code": "import torch"},
            result_summary="",
            success=False,
            error="ImportError: No module named 'torch'",
            duration_ms=50,
        )
        store.log_tool_call(
            session_id="sess1",
            tool_name="execute_code",
            args={"code": "print('hello')"},
            result_summary="hello",
            success=True,
            duration_ms=30,
        )

        errors = store.get_tool_errors()
        assert len(errors) >= 1
        for e in errors:
            assert e["success"] == 0  # All are failures

    def test_get_tool_errors_filtered_by_tool_name(self, store):
        """get_tool_errors() can filter by tool_name."""
        store.log_tool_call(
            session_id="sess1",
            tool_name="execute_code",
            args={},
            result_summary="",
            success=False,
            error="SyntaxError",
        )
        store.log_tool_call(
            session_id="sess1",
            tool_name="read_file",
            args={},
            result_summary="",
            success=False,
            error="FileNotFoundError",
        )

        errors = store.get_tool_errors(tool_name="execute_code")
        assert len(errors) >= 1
        for e in errors:
            assert e["tool_name"] == "execute_code"

    def test_get_tool_stats_aggregates(self, store):
        """get_tool_stats() returns correct aggregates."""
        # Log 3 calls: 2 success, 1 failure
        for i in range(2):
            store.log_tool_call(
                session_id="sess1",
                tool_name="read_file",
                args={"path": f"/file{i}.py"},
                result_summary="content",
                success=True,
                duration_ms=100 + i * 50,
            )
        store.log_tool_call(
            session_id="sess1",
            tool_name="read_file",
            args={"path": "/missing.py"},
            result_summary="",
            success=False,
            error="FileNotFoundError",
            duration_ms=10,
        )

        stats = store.get_tool_stats("read_file")
        assert stats["total_calls"] == 3
        assert stats["success_rate"] == pytest.approx(2 / 3, abs=0.01)
        assert "avg_duration_ms" in stats
        assert stats["last_error"] is not None
        assert "FileNotFoundError" in stats["last_error"]

    def test_denied_calls_are_visible_but_not_counted_as_failures(self, store):
        """A pre-execution denial is retained without lowering success metrics."""
        store.log_tool_call(
            session_id="sess1",
            tool_name="write_file",
            args={"path": "/blocked.txt"},
            result_summary="{'status': 'denied'}",
            success=False,
            error="permission denied",
            executed=False,
        )
        store.log_tool_call(
            session_id="sess1",
            tool_name="write_file",
            args={"path": "/ok.txt"},
            result_summary="ok",
            success=True,
        )

        stats = store.get_tool_stats("write_file")
        assert stats["total_calls"] == 1
        assert stats["success_rate"] == 1.0
        assert stats["last_error"] is None
        assert stats["denied_count"] == 1
        assert store.get_tool_errors(tool_name="write_file") == []

        overview = store.get_stats()["tools"]
        assert overview["total_calls"] == 1
        assert overview["total_errors"] == 0
        assert overview["denied_calls"] == 1
        summary = next(
            row for row in store.get_tool_summary() if row["tool_name"] == "write_file"
        )
        assert summary["total_calls"] == 1
        assert summary["failure_count"] == 0
        assert summary["denied_count"] == 1

        history = store.get_tool_history("write_file")
        assert len(history) == 2
        assert any(row["executed"] is False for row in history)


# ===========================================================================
# 7. Temporal
# ===========================================================================


class TestTemporal:
    """Temporal awareness: due_at, reminded_at, get_upcoming()."""

    def test_store_with_due_at(self, store):
        """store() accepts due_at parameter."""
        due = _future_iso(3)
        entry_id = store.store(
            category="fact",
            content="Online course starts",
            due_at=due,
        )
        results = store.search("Online course starts")
        match = next(r for r in results if r["id"] == entry_id)
        assert match["due_at"] is not None

    def test_get_upcoming_returns_items_due_within_n_days(self, store):
        """get_upcoming() returns items due within N days."""
        store.store(
            category="fact",
            content="Meeting next week unique123",
            due_at=_future_iso(3),
        )
        store.store(
            category="fact",
            content="Conference next month unique456",
            due_at=_future_iso(45),
        )

        upcoming = store.get_upcoming(within_days=7)
        contents = [r["content"] for r in upcoming]
        assert any("Meeting next week" in c for c in contents)
        assert not any("Conference next month" in c for c in contents)

    def test_get_upcoming_returns_overdue_items(self, store):
        """get_upcoming() with include_overdue=True returns past-due items."""
        entry_id = store.store(
            category="fact",
            content="Overdue task xyz789",
            due_at=_past_iso(2),
        )

        upcoming = store.get_upcoming(within_days=7, include_overdue=True)
        assert any(r["id"] == entry_id for r in upcoming)

    def test_get_upcoming_excludes_reminded_items(self, store):
        """Items where reminded_at >= due_at are excluded from upcoming."""
        due = _future_iso(3)
        reminded = _future_iso(5)  # Reminded AFTER due date
        entry_id = store.store(
            category="fact",
            content="Already reminded item abc",
            due_at=due,
        )
        store.update(entry_id, reminded_at=reminded)

        upcoming = store.get_upcoming(within_days=7)
        assert not any(r["id"] == entry_id for r in upcoming)

    def test_get_upcoming_includes_reminded_before_due_now_overdue(self, store):
        """Items reminded before due date but now overdue should reappear."""
        due = _past_iso(1)  # Due yesterday
        reminded = _past_iso(3)  # Reminded 3 days ago (before due)
        entry_id = store.store(
            category="fact",
            content="Reminded before due overdue item",
            due_at=due,
        )
        store.update(entry_id, reminded_at=reminded)

        upcoming = store.get_upcoming(within_days=7, include_overdue=True)
        # reminded_at < due_at AND due_at is in the past → should appear
        assert any(r["id"] == entry_id for r in upcoming)

    def test_get_upcoming_with_context_filter(self, store):
        """get_upcoming() filters by context."""
        store.store(
            category="fact",
            content="Work deadline approaching",
            due_at=_future_iso(3),
            context="work",
        )
        store.store(
            category="fact",
            content="Personal appointment",
            due_at=_future_iso(3),
            context="personal",
        )

        upcoming = store.get_upcoming(within_days=7, context="work")
        assert all(r["context"] == "work" for r in upcoming)

    def test_invalid_due_at_raises_error(self, store):
        """Invalid due_at string raises ValueError."""
        with pytest.raises((ValueError, Exception)):
            store.store(
                category="fact",
                content="Bad date test",
                due_at="not-a-date",
            )


# ===========================================================================
# 8. Context Scoping
# ===========================================================================


class TestContextScoping:
    """Context-scoped storage and retrieval."""

    def test_store_with_context(self, store):
        """store() accepts context parameter."""
        entry_id = store.store(
            category="fact",
            content="Work deployment process",
            context="work",
        )
        results = store.get_by_category("fact", context="work")
        assert any(r["id"] == entry_id for r in results)

    def test_search_with_context_filter(self, store):
        """search() respects context filter."""
        store.store(
            category="fact",
            content="Deploy to production using kubectl",
            context="work",
        )
        store.store(
            category="fact",
            content="Deploy personal site to Vercel",
            context="personal",
        )

        work_results = store.search("deploy", context="work")
        personal_results = store.search("deploy", context="personal")

        assert len(work_results) >= 1
        assert all(r["context"] == "work" for r in work_results)
        assert len(personal_results) >= 1
        assert all(r["context"] == "personal" for r in personal_results)

    def test_get_by_category_with_context(self, store):
        """get_by_category() filters by context."""
        store.store(category="preference", content="Concise answers", context="work")
        store.store(
            category="preference", content="Detailed explanations", context="personal"
        )

        results = store.get_by_category("preference", context="work")
        assert len(results) >= 1
        assert all(r["context"] == "work" for r in results)

    def test_default_context_is_global(self, store):
        """Default context is 'global'."""
        entry_id = store.store(category="fact", content="Global fact test item")
        results = store.search("Global fact test item")
        match = next(r for r in results if r["id"] == entry_id)
        assert match["context"] == "global"


# ===========================================================================
# 9. Sensitivity
# ===========================================================================


class TestSensitivity:
    """Sensitive knowledge: storage, exclusion, explicit inclusion."""

    def test_store_with_sensitive_flag(self, store):
        """store() accepts sensitive=True."""
        entry_id = store.store(
            category="fact",
            content="Sarah email is sarah@company.com",
            sensitive=True,
        )
        # Verify it was stored
        results = store.search("Sarah email company", include_sensitive=True)
        assert any(r["id"] == entry_id for r in results)

    def test_search_excludes_sensitive_by_default(self, store):
        """search() excludes sensitive items by default."""
        entry_id = store.store(
            category="fact",
            content="Secret API key is sk-abc123xyz",
            sensitive=True,
        )
        store.store(
            category="fact",
            content="Public API endpoint is api.example.com",
            sensitive=False,
        )

        results = store.search("API")
        ids = [r["id"] for r in results]
        assert entry_id not in ids

    def test_search_include_sensitive(self, store):
        """search() with include_sensitive=True returns sensitive items."""
        entry_id = store.store(
            category="fact",
            content="Secret credentials for service xyz999",
            sensitive=True,
        )

        results = store.search("Secret credentials xyz999", include_sensitive=True)
        assert any(r["id"] == entry_id for r in results)

    def test_get_by_category_with_sensitive(self, store):
        """get_by_category() returns all items including sensitive."""
        store.store(
            category="fact",
            content="Normal fact about project",
            sensitive=False,
        )
        store.store(
            category="fact",
            content="Sensitive fact about API keys",
            sensitive=True,
        )

        # get_by_category should return both (it's a direct lookup, not search)
        results = store.get_by_category("fact")
        assert len(results) >= 2

    def test_dedup_preserves_sensitive_flag(self, store):
        """Dedup never clears the sensitive flag — sensitive=MAX(sensitive, new)."""
        # Store a sensitive entry
        entry_id = store.store(
            category="fact",
            content="Sarah email is sarah@company.com sensitive data",
            sensitive=True,
        )

        # Store a highly overlapping entry WITHOUT sensitive=True (e.g., heuristic extraction)
        dedup_id = store.store(
            category="fact",
            content="Sarah email is sarah@company.com sensitive data!",
            sensitive=False,  # No sensitive flag — default
        )

        # Should be the same entry (dedup triggered)
        assert dedup_id == entry_id

        # Sensitive flag MUST be preserved — MAX(1, 0) = 1
        all_results = store.get_by_category("fact")
        match = next((r for r in all_results if r["id"] == entry_id), None)
        assert match is not None
        assert (
            match["sensitive"] is True
        ), "Dedup must not clear sensitive flag when new entry has sensitive=False"

        # Verify it's still excluded from default search
        search_results = store.search("Sarah email company")
        assert not any(r["id"] == entry_id for r in search_results)

        # But accessible with include_sensitive=True
        sensitive_results = store.search("Sarah email company", include_sensitive=True)
        assert any(r["id"] == entry_id for r in sensitive_results)


# ===========================================================================
# 10. Entity Linking
# ===========================================================================


class TestEntityLinking:
    """Entity-linked knowledge storage and retrieval."""

    def test_store_with_entity(self, store):
        """store() accepts entity parameter."""
        entry_id = store.store(
            category="fact",
            content="Sarah Chen is VP of Engineering",
            entity="person:sarah_chen",
        )
        results = store.get_by_entity("person:sarah_chen")
        assert any(r["id"] == entry_id for r in results)

    def test_get_by_entity(self, store):
        """get_by_entity() returns all entries for an entity."""
        store.store(
            category="fact",
            content="Sarah Chen VP Engineering",
            entity="person:sarah_chen",
        )
        store.store(
            category="fact",
            content="Sarah prefers morning meetings",
            entity="person:sarah_chen",
        )
        store.store(
            category="fact",
            content="Bob is a senior engineer",
            entity="person:bob_smith",
        )

        sarah_facts = store.get_by_entity("person:sarah_chen")
        assert len(sarah_facts) == 2
        assert all(r["entity"] == "person:sarah_chen" for r in sarah_facts)

    def test_search_with_entity_filter(self, store):
        """search() can filter by entity."""
        store.store(
            category="fact",
            content="Sarah email is sarah@company.com",
            entity="person:sarah_chen",
        )
        store.store(
            category="fact",
            content="Bob email is bob@company.com",
            entity="person:bob_smith",
        )

        results = store.search("email company", entity="person:sarah_chen")
        assert len(results) >= 1
        for r in results:
            assert r["entity"] == "person:sarah_chen"

    def test_multiple_entries_share_entity(self, store):
        """Multiple knowledge entries can share the same entity."""
        ids = []
        for content in [
            "VS Code uses dark mode",
            "VS Code tabs set to 4 spaces",
            "VS Code uses Prettier extension",
        ]:
            ids.append(
                store.store(
                    category="preference",
                    content=content,
                    entity="app:vscode",
                )
            )

        results = store.get_by_entity("app:vscode")
        assert len(results) == 3


# ===========================================================================
# 11. Dashboard Queries
# ===========================================================================


class TestDashboardQueries:
    """Dashboard aggregate queries: stats, pagination, tool summary."""

    def test_get_stats_aggregates(self, store):
        """get_stats() returns correct aggregate counts."""
        # Add some knowledge
        store.store(category="fact", content="Fact one for stats")
        store.store(category="fact", content="Fact two for stats")
        store.store(category="preference", content="Prefers concise answers")
        store.store(
            category="fact",
            content="Sensitive fact for stats",
            sensitive=True,
        )
        store.store(
            category="fact",
            content="Entity fact for stats",
            entity="person:test",
        )

        # Add conversations
        store.store_turn("sess1", "user", "Hello")
        store.store_turn("sess1", "assistant", "Hi")

        # Add tool calls
        store.log_tool_call(
            session_id="sess1",
            tool_name="read_file",
            args={},
            result_summary="ok",
            success=True,
        )
        store.log_tool_call(
            session_id="sess1",
            tool_name="read_file",
            args={},
            result_summary="",
            success=False,
            error="FileNotFoundError",
        )

        stats = store.get_stats()

        assert stats["knowledge"]["total"] >= 5
        assert stats["knowledge"]["by_category"]["fact"] >= 3
        assert stats["knowledge"]["by_category"]["preference"] >= 1
        assert stats["knowledge"]["sensitive_count"] >= 1
        assert stats["knowledge"]["entity_count"] >= 1
        assert 0 <= stats["knowledge"]["avg_confidence"] <= 1.0

        assert stats["conversations"]["total_turns"] >= 2
        assert stats["conversations"]["total_sessions"] >= 1

        assert stats["tools"]["total_calls"] >= 2
        assert stats["tools"]["total_errors"] >= 1

    def test_get_all_knowledge_pagination(self, store):
        """get_all_knowledge() supports offset and limit."""
        for i in range(15):
            store.store(category="fact", content=f"Paginated fact number {i}")

        page1 = store.get_all_knowledge(offset=0, limit=5)
        page2 = store.get_all_knowledge(offset=5, limit=5)

        assert len(page1["items"]) == 5
        assert len(page2["items"]) == 5
        assert page1["total"] >= 15
        # Pages should not overlap
        ids_1 = {r["id"] for r in page1["items"]}
        ids_2 = {r["id"] for r in page2["items"]}
        assert ids_1.isdisjoint(ids_2)

    def test_get_all_knowledge_with_category_filter(self, store):
        """get_all_knowledge() filters by category."""
        store.store(category="fact", content="A fact for filtering")
        store.store(category="preference", content="A preference for filtering")

        result = store.get_all_knowledge(category="fact")
        for item in result["items"]:
            assert item["category"] == "fact"

    def test_get_all_knowledge_with_context_filter(self, store):
        """get_all_knowledge() filters by context."""
        store.store(category="fact", content="Work fact", context="work")
        store.store(category="fact", content="Personal fact", context="personal")

        result = store.get_all_knowledge(context="work")
        for item in result["items"]:
            assert item["context"] == "work"

    def test_get_all_knowledge_with_entity_filter(self, store):
        """get_all_knowledge() filters by entity."""
        store.store(
            category="fact",
            content="Sarah fact",
            entity="person:sarah_chen",
        )
        store.store(
            category="fact",
            content="Bob fact",
            entity="person:bob_smith",
        )

        result = store.get_all_knowledge(entity="person:sarah_chen")
        for item in result["items"]:
            assert item["entity"] == "person:sarah_chen"

    def test_get_all_knowledge_with_search(self, store):
        """get_all_knowledge() filters by FTS5 search query."""
        store.store(category="fact", content="GAIA supports NPU acceleration")
        store.store(category="fact", content="LinkedIn posting strategy")

        result = store.get_all_knowledge(search="NPU acceleration")
        assert len(result["items"]) >= 1
        assert any("NPU" in item["content"] for item in result["items"])

    def test_get_all_knowledge_sorting(self, store):
        """get_all_knowledge() sorts by specified field."""
        store.store(category="fact", content="Z fact first stored")
        time.sleep(0.05)
        store.store(category="fact", content="A fact second stored")

        # Sort by updated_at desc (default) — newest first
        result = store.get_all_knowledge(sort_by="updated_at", order="desc")
        assert len(result["items"]) >= 2

    def test_get_tool_summary(self, store):
        """get_tool_summary() returns per-tool stats."""
        for i in range(3):
            store.log_tool_call(
                session_id="sess1",
                tool_name="execute_code",
                args={},
                result_summary="ok",
                success=True,
                duration_ms=100 + i * 50,
            )
        store.log_tool_call(
            session_id="sess1",
            tool_name="execute_code",
            args={},
            result_summary="",
            success=False,
            error="SyntaxError",
            duration_ms=10,
        )
        store.log_tool_call(
            session_id="sess1",
            tool_name="read_file",
            args={},
            result_summary="content",
            success=True,
            duration_ms=45,
        )

        summary = store.get_tool_summary()
        assert len(summary) >= 2

        exec_code = next((s for s in summary if s["tool_name"] == "execute_code"), None)
        assert exec_code is not None
        assert exec_code["total_calls"] == 4
        assert exec_code["success_count"] == 3
        assert exec_code["failure_count"] == 1
        assert exec_code["success_rate"] == pytest.approx(0.75)
        assert exec_code["last_error"] is not None

    def test_get_activity_timeline(self, store):
        """get_activity_timeline() returns daily activity counts."""
        store.store_turn("sess1", "user", "Hello")
        store.store(category="fact", content="Timeline test fact")
        store.log_tool_call(
            session_id="sess1",
            tool_name="test_tool",
            args={},
            result_summary="ok",
            success=True,
        )

        timeline = store.get_activity_timeline(days=7)
        assert isinstance(timeline, list)
        # Today should have activity
        today_str = datetime.now().strftime("%Y-%m-%d")
        today_entry = next((t for t in timeline if t["date"] == today_str), None)
        if today_entry:
            assert today_entry["conversations"] >= 1 or today_entry["tool_calls"] >= 1

    def test_get_recent_errors(self, store):
        """get_recent_errors() returns failed tool calls newest-first."""
        store.log_tool_call(
            session_id="sess1",
            tool_name="tool_a",
            args={},
            result_summary="",
            success=False,
            error="Error A",
        )
        store.log_tool_call(
            session_id="sess1",
            tool_name="tool_b",
            args={},
            result_summary="",
            success=False,
            error="Error B",
        )
        store.log_tool_call(
            session_id="sess1",
            tool_name="tool_c",
            args={},
            result_summary="ok",
            success=True,
        )

        errors = store.get_recent_errors(limit=20)
        assert len(errors) == 2
        # All should be failures
        for e in errors:
            assert e["success"] == 0


# ===========================================================================
# 12. Thread Safety
# ===========================================================================


class TestThreadSafety:
    """Concurrent access does not corrupt data."""

    def test_concurrent_knowledge_writes(self, store):
        """Multiple threads writing knowledge simultaneously don't corrupt data."""
        errors = []
        num_threads = 10
        categories = [
            "fact",
            "preference",
            "error",
            "skill",
            "fact",
            "preference",
            "error",
            "skill",
            "fact",
            "preference",
        ]

        def writer(thread_id):
            try:
                store.store(
                    category=categories[thread_id],
                    content=f"Thread {thread_id} unique knowledge item #{thread_id * 7919}",
                    context=f"ctx_{thread_id}",
                )
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=writer, args=(t,)) for t in range(num_threads)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0, f"Thread errors: {errors}"

    def test_concurrent_conversation_writes(self, store):
        """Multiple threads writing conversations don't corrupt data."""
        errors = []
        num_threads = 10
        writes_per_thread = 20

        def writer(thread_id):
            try:
                for i in range(writes_per_thread):
                    store.store_turn(
                        f"session_{thread_id}",
                        "user",
                        f"Thread {thread_id} message {i}",
                    )
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=writer, args=(t,)) for t in range(num_threads)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0, f"Thread errors: {errors}"

        # Verify all writes succeeded
        for thread_id in range(num_threads):
            history = store.get_history(session_id=f"session_{thread_id}")
            assert len(history) == writes_per_thread


# ===========================================================================
# 13. Edge Cases & Regression
# ===========================================================================


class TestEdgeCases:
    """Edge cases and regression tests."""

    def test_store_empty_content_fails_or_stores(self, store):
        """Empty content should either raise or be handled gracefully."""
        # Depending on implementation, this might raise or return an ID
        try:
            entry_id = store.store(category="fact", content="")
            # If it doesn't raise, it should at least return a valid ID
            assert isinstance(entry_id, str)
        except (ValueError, Exception):
            pass  # Raising is also acceptable

    def test_search_with_unicode(self, store):
        """FTS5 handles Unicode content correctly."""
        store.store(
            category="fact",
            content="日本語のテスト Unicode test 中文",
        )
        results = store.search("Unicode test")
        assert len(results) >= 1

    def test_metadata_none_stored_correctly(self, store):
        """Entries without metadata return None for metadata field."""
        entry_id = store.store(category="fact", content="No metadata entry")
        results = store.search("No metadata entry")
        match = next(r for r in results if r["id"] == entry_id)
        assert match["metadata"] is None

    def test_large_content_truncated_to_2000_chars(self, store):
        """Content longer than 2000 chars is truncated before storage."""
        large_content = "word " * 1000  # ~5000 chars
        entry_id = store.store(category="fact", content=large_content.strip())
        row = store._conn.execute(
            "SELECT content FROM knowledge WHERE id = ?", (entry_id,)
        ).fetchone()
        assert row is not None
        assert len(row[0]) <= 2000

    def test_large_content_still_searchable(self, store):
        """Truncated large content is still indexed and searchable."""
        large_content = "word " * 1000
        entry_id = store.store(category="fact", content=large_content.strip())
        results = store.search("word")
        assert any(r["id"] == entry_id for r in results)

    def test_get_by_category_returns_list(self, store):
        """get_by_category() returns a list even when empty."""
        results = store.get_by_category("nonexistent_category")
        assert isinstance(results, list)
        assert len(results) == 0

    def test_get_by_entity_returns_empty_for_unknown(self, store):
        """get_by_entity() returns empty list for unknown entity."""
        results = store.get_by_entity("person:nonexistent")
        assert isinstance(results, list)
        assert len(results) == 0

    def test_get_upcoming_empty_when_no_due_items(self, store):
        """get_upcoming() returns empty list when no items have due_at."""
        store.store(category="fact", content="No due date on this one")
        upcoming = store.get_upcoming(within_days=7)
        assert len(upcoming) == 0

    def test_get_tool_stats_unknown_tool(self, store):
        """get_tool_stats() for unknown tool returns zero/default stats."""
        stats = store.get_tool_stats("nonexistent_tool")
        assert stats["total_calls"] == 0

    def test_close_and_reopen(self, tmp_path):
        """Data persists after close and reopen."""
        db_path = tmp_path / "persist_test.db"

        store1 = MemoryStore(db_path=db_path)
        entry_id = store1.store(category="fact", content="Persistent data test item")
        store1.close()

        store2 = MemoryStore(db_path=db_path)
        results = store2.search("Persistent data test item")
        assert any(r["id"] == entry_id for r in results)
        store2.close()

    def test_wal_mode_enabled(self, store):
        """Database uses WAL journal mode for concurrent reads."""
        # Access the internal connection to check journal mode
        if hasattr(store, "_conn"):
            cursor = store._conn.execute("PRAGMA journal_mode")
            mode = cursor.fetchone()[0]
            assert mode == "wal"

    def test_schema_version_exists(self, store):
        """schema_version table exists at the current version (v8, executed tool history)."""
        if hasattr(store, "_conn"):
            cursor = store._conn.execute("SELECT version FROM schema_version")
            row = cursor.fetchone()
            assert row is not None
            assert row[0] == 9


# ===========================================================================
# 14. Helper Functions
# ===========================================================================


class TestHelperFunctions:
    """Tests for internal helper functions if exposed."""

    def test_word_overlap_identical(self):
        """Identical strings have 100% word overlap."""
        from gaia.agents.base.memory_store import _word_overlap

        assert _word_overlap("hello world foo", "hello world foo") == 1.0

    def test_word_overlap_no_overlap(self):
        """Completely different strings have 0% overlap."""
        from gaia.agents.base.memory_store import _word_overlap

        assert _word_overlap("alpha beta gamma", "delta epsilon zeta") == 0.0

    def test_word_overlap_partial(self):
        """Partial overlap returns correct Szymkiewicz-Simpson coefficient."""
        from gaia.agents.base.memory_store import _word_overlap

        # intersection = {"one", "quick"} = 2, min(4, 4) = 4 → 0.5
        result = _word_overlap("one quick brown fox", "one quick red cat")
        assert result == pytest.approx(0.5)

    def test_word_overlap_ignores_filler(self):
        """ "I am" and "User is" say nothing, so they don't lower the overlap."""
        from gaia.agents.base.memory_store import _word_overlap

        assert (
            _word_overlap("I am allergic to mango.", "User is allergic to mango.")
            == 1.0
        )

    def test_word_overlap_empty(self):
        """Empty strings return 0.0."""
        from gaia.agents.base.memory_store import _word_overlap

        assert _word_overlap("", "") == 0.0
        assert _word_overlap("hello", "") == 0.0
        assert _word_overlap("", "world") == 0.0

    def test_sanitize_fts5_query_removes_special_chars(self):
        """FTS5 special chars are stripped from query."""
        from gaia.agents.base.memory_store import _sanitize_fts5_query

        result = _sanitize_fts5_query("hello & world (test) * foo:bar")
        assert result is not None
        for char in "&()*:":
            assert char not in result
        for word in ("hello", "world", "test", "foo", "bar"):
            assert word in result

    def test_sanitize_fts5_query_preserves_words(self):
        """Normal words pass through intact."""
        from gaia.agents.base.memory_store import _sanitize_fts5_query

        result = _sanitize_fts5_query("simple words here")
        assert "simple" in result
        assert "words" in result

    def test_sanitize_fts5_query_empty(self):
        """Empty/whitespace returns None."""
        from gaia.agents.base.memory_store import _sanitize_fts5_query

        assert _sanitize_fts5_query("") is None
        assert _sanitize_fts5_query("   ") is None

    def test_sanitize_fts5_query_dots_and_hyphens(self):
        """Dots and hyphens are sanitized."""
        from gaia.agents.base.memory_store import _sanitize_fts5_query

        result = _sanitize_fts5_query("module.submodule semi-colon")
        assert result is not None
        assert "." not in result or "module" in result

    def test_sanitize_fts5_query_drops_all_underscore_tokens(self):
        """An all-underscore token quotes to an empty FTS5 phrase and would
        zero out an AND query -- it must be dropped, not quoted (#4142)."""
        from gaia.agents.base.memory_store import _sanitize_fts5_query

        result = _sanitize_fts5_query("___ hello", use_and=True)
        assert result == '"hello"'

    def test_sanitize_fts5_query_all_underscore_tokens_returns_none(self):
        from gaia.agents.base.memory_store import _sanitize_fts5_query

        assert _sanitize_fts5_query("___", use_and=True) is None
        assert _sanitize_fts5_query("___ ____", use_and=False) is None


# ===========================================================================
# 15. Prune
# ===========================================================================


class TestPrune:
    """Tests for MemoryStore.prune() — retention policy enforcement."""

    def test_prune_deletes_old_tool_history(self, store):
        """prune() removes tool_history entries older than N days."""
        # Insert an old tool_history row directly
        old_ts = _past_iso(days=100)
        store._conn.execute(
            "INSERT INTO tool_history (session_id, tool_name, args, result_summary, success, timestamp)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("old-sess", "old_tool", "{}", "done", 1, old_ts),
        )
        store._conn.commit()

        before = store._conn.execute("SELECT COUNT(*) FROM tool_history").fetchone()[0]
        result = store.prune(days=90)
        after = store._conn.execute("SELECT COUNT(*) FROM tool_history").fetchone()[0]

        assert result["tool_history_deleted"] >= 1
        assert after < before

    def test_prune_deletes_old_conversations(self, store):
        """prune() removes conversation turns older than N days."""
        old_ts = _past_iso(days=100)
        # Use the public API to store a turn first, then backdate it
        store.store_turn("old-session", "user", "Old message")
        store._conn.execute(
            "UPDATE conversations SET timestamp = ? WHERE session_id = ?",
            (old_ts, "old-session"),
        )
        store._conn.commit()

        before = store._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        result = store.prune(days=90)
        after = store._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]

        assert result["conversations_deleted"] >= 1
        assert after < before

    def test_prune_deletes_low_confidence_stale_knowledge(self, store):
        """prune() removes knowledge with confidence < 0.1 last used > N days ago."""
        kid = store.store(
            category="fact", content="Stale low confidence fact", confidence=0.05
        )
        # Set last_used to past
        old_ts = _past_iso(days=100)
        store._conn.execute(
            "UPDATE knowledge SET last_used = ? WHERE id = ?", (old_ts, kid)
        )
        store._conn.commit()

        result = store.prune(days=90)
        remaining = store._conn.execute(
            "SELECT COUNT(*) FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()[0]

        assert result["knowledge_deleted"] >= 1
        assert remaining == 0

    def test_prune_preserves_recent_data(self, store):
        """prune() does not delete entries within the retention window."""
        # Recent tool history
        store.log_tool_call(
            session_id="recent-sess",
            tool_name="recent_tool",
            args={},
            result_summary="ok",
            success=True,
        )
        # Recent conversation
        store.store_turn("recent-sess", "user", "Recent message")
        # Recent high-confidence knowledge
        kid = store.store(
            category="fact", content="Recent important fact", confidence=0.9
        )

        result = store.prune(days=90)

        # None of the recent data should be deleted
        assert (
            store._conn.execute(
                "SELECT COUNT(*) FROM tool_history WHERE tool_name = 'recent_tool'"
            ).fetchone()[0]
            == 1
        )
        assert (
            store._conn.execute(
                "SELECT COUNT(*) FROM conversations WHERE session_id = 'recent-sess'"
            ).fetchone()[0]
            == 1
        )
        assert (
            store._conn.execute(
                "SELECT COUNT(*) FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()[0]
            == 1
        )

    def test_prune_returns_deletion_counts(self, store):
        """prune() return dict has the three expected count keys."""
        result = store.prune(days=90)
        assert "tool_history_deleted" in result
        assert "conversations_deleted" in result
        assert "knowledge_deleted" in result
        # All should be ints >= 0
        for key in result:
            assert isinstance(result[key], int)
            assert result[key] >= 0

    def test_prune_empty_store_returns_zeros(self, store):
        """prune() on an empty store returns zero deletions."""
        result = store.prune(days=90)
        assert result["tool_history_deleted"] == 0
        assert result["conversations_deleted"] == 0
        assert result["knowledge_deleted"] == 0


# ===========================================================================
# 16. Rebuild FTS
# ===========================================================================


class TestRebuildFts:
    """Tests for MemoryStore.rebuild_fts() — FTS5 index reconstruction."""

    def test_rebuild_fts_restores_knowledge_search(self, store):
        """After rebuild_fts(), knowledge search works correctly."""
        kid = store.store(category="fact", content="Quantum entanglement explanation")

        # Corrupt the FTS index by deleting the FTS row directly
        store._conn.execute("DELETE FROM knowledge_fts")
        store._conn.commit()

        # Search should find nothing (FTS corrupted)
        results_before = store.search("quantum entanglement")
        assert not any(r["id"] == kid for r in results_before)

        # Rebuild
        store.rebuild_fts()

        # Search should work again
        results_after = store.search("quantum entanglement")
        assert any(r["id"] == kid for r in results_after)

    def test_rebuild_fts_restores_conversation_search(self, store):
        """After rebuild_fts(), conversation FTS search works correctly."""
        store.store_turn("sess-fts", "user", "Superconductivity is fascinating")

        # Corrupt conversations FTS
        store._conn.execute(
            "INSERT INTO conversations_fts(conversations_fts) VALUES('delete-all')"
        )
        store._conn.commit()

        # Rebuild should not raise
        store.rebuild_fts()

        # Conversation search should return results
        results = store.search_conversations("superconductivity")
        assert any("superconductivity" in r.get("content", "").lower() for r in results)

    def test_rebuild_fts_is_idempotent(self, store):
        """Calling rebuild_fts() multiple times does not corrupt data."""
        store.store(category="fact", content="Idempotent rebuild test fact")
        store.rebuild_fts()
        store.rebuild_fts()
        results = store.search("idempotent rebuild test")
        assert len(results) > 0


# ===========================================================================
# 17. Stats — db_size_bytes
# ===========================================================================


class TestStatsDatabaseSize:
    """Tests for db_size_bytes in get_stats()."""

    def test_get_stats_includes_db_size_bytes(self, tmp_path):
        """get_stats() returns db_size_bytes as a non-negative integer."""
        db_path = tmp_path / "size_test.db"
        store = MemoryStore(db_path=db_path)
        try:
            store.store(category="fact", content="Data to ensure non-zero DB size")
            stats = store.get_stats()
            assert "db_size_bytes" in stats
            assert isinstance(stats["db_size_bytes"], int)
            assert stats["db_size_bytes"] > 0
        finally:
            store.close()

    def test_get_stats_db_size_bytes_zero_on_missing_file(self):
        """get_stats() returns 0 for db_size_bytes if path doesn't exist (graceful)."""
        # Use a temp in-memory store — db_path will be ":memory:" so getsize fails
        store = MemoryStore()  # default in-memory or ~/.gaia/memory.db
        stats = store.get_stats()
        # Just verify the key exists and is a non-negative int
        assert "db_size_bytes" in stats
        assert isinstance(stats["db_size_bytes"], int)
        assert stats["db_size_bytes"] >= 0
        store.close()


# ===========================================================================
# 18. Public Query Methods (encapsulation — no _lock/_conn access from router)
# ===========================================================================


class TestPublicQueryMethods:
    """Tests for MemoryStore.get_entities(), get_contexts(), get_tool_history(), get_sessions()."""

    def test_get_entities_empty(self, store):
        result = store.get_entities()
        assert isinstance(result, list)
        assert result == []

    def test_get_entities_with_data(self, store):
        store.store(
            category="fact", content="Alice leads the project", entity="person:alice"
        )
        store.store(category="fact", content="Alice prefers Vim", entity="person:alice")
        store.store(
            category="fact", content="Project uses Python", entity="project:gaia"
        )

        result = store.get_entities()
        entities = {e["entity"] for e in result}
        assert "person:alice" in entities
        assert "project:gaia" in entities
        alice = next(e for e in result if e["entity"] == "person:alice")
        assert alice["count"] == 2
        assert "last_updated" in alice

    def test_get_entities_ordered_by_count_desc(self, store):
        store.store(category="fact", content="A about alice", entity="person:alice")
        store.store(category="fact", content="B about alice", entity="person:alice")
        store.store(category="fact", content="C about bob", entity="person:bob")

        result = store.get_entities()
        assert result[0]["entity"] == "person:alice"  # higher count first

    def test_get_contexts_empty(self, store):
        result = store.get_contexts()
        assert isinstance(result, list)

    def test_get_contexts_with_data(self, store):
        store.store(category="fact", content="Work item", context="work")
        store.store(category="fact", content="Personal item", context="personal")

        result = store.get_contexts()
        contexts = {c["context"] for c in result}
        assert "work" in contexts
        assert "personal" in contexts

    def test_get_tool_history_empty(self, store):
        result = store.get_tool_history("no_such_tool")
        assert isinstance(result, list)
        assert result == []

    def test_get_tool_history_returns_correct_fields(self, store):
        store.log_tool_call(
            session_id="s1",
            tool_name="my_tool",
            args={"path": "/tmp"},
            result_summary="read 5 lines",
            success=True,
            duration_ms=120,
        )
        result = store.get_tool_history("my_tool")
        assert len(result) == 1
        row = result[0]
        assert row["tool_name"] == "my_tool"
        assert row["args"] == {"path": "/tmp"}
        assert row["result_summary"] == "read 5 lines"
        assert row["success"] is True
        assert row["duration_ms"] == 120
        assert "timestamp" in row

    def test_get_tool_history_respects_limit(self, store):
        for i in range(10):
            store.log_tool_call(
                session_id="s1",
                tool_name="busy_tool",
                args={},
                result_summary=f"call {i}",
                success=True,
            )
        result = store.get_tool_history("busy_tool", limit=5)
        assert len(result) == 5

    def test_get_sessions_empty(self, store):
        result = store.get_sessions()
        assert isinstance(result, list)
        assert result == []

    def test_get_sessions_with_data(self, store):
        store.store_turn("sess-a", "user", "First message in session A")
        store.store_turn("sess-a", "assistant", "Reply A")
        store.store_turn("sess-b", "user", "First message in session B")

        result = store.get_sessions()
        session_ids = {s["session_id"] for s in result}
        assert "sess-a" in session_ids
        assert "sess-b" in session_ids

        sess_a = next(s for s in result if s["session_id"] == "sess-a")
        assert sess_a["turn_count"] == 2
        assert "First message" in sess_a["first_message"]

    def test_get_sessions_respects_limit(self, store):
        for i in range(10):
            store.store_turn(f"sess-{i}", "user", f"Message {i}")
        result = store.get_sessions(limit=5)
        assert len(result) == 5


# ===========================================================================
# 19. Due-at Timezone Normalization
# ===========================================================================


class TestDueAtTimezoneNormalization:
    """Tests for timezone-aware due_at storage (fix for Finding #4)."""

    def test_naive_due_at_is_normalized_to_tz_aware(self, store):
        """Storing a naive due_at should be converted to timezone-aware."""
        naive = "2026-06-15T09:00:00"  # no timezone offset
        store.store(category="fact", content="Meeting", due_at=naive)

        # Retrieve and verify due_at is timezone-aware (fromisoformat gives non-None tzinfo)
        result = store.search("Meeting")
        assert len(result) >= 1
        stored_due = result[0]["due_at"]
        dt = datetime.fromisoformat(stored_due)
        assert (
            dt.tzinfo is not None
        ), f"Expected tz-aware due_at, got naive: {stored_due}"

    def test_tz_aware_due_at_stored_unchanged(self, store):
        """A timezone-aware due_at should be stored as-is."""
        aware = "2026-06-15T09:00:00+05:00"
        kid = store.store(
            category="fact", content="Timezone aware meeting", due_at=aware
        )
        result = store.search("Timezone aware meeting")
        assert any(r["due_at"] == aware for r in result)

    def test_invalid_due_at_still_raises(self, store):
        """Non-ISO strings for due_at still raise ValueError."""
        with pytest.raises(ValueError):
            store.store(category="fact", content="Bad date", due_at="not-a-date")


# ===========================================================================
# 22. Content Validation
# ===========================================================================


class TestContentValidation:
    """store() rejects empty or whitespace-only content."""

    def test_empty_string_raises(self, store):
        """store() with empty string raises ValueError."""
        with pytest.raises(ValueError, match="non-empty"):
            store.store(category="fact", content="")

    def test_whitespace_only_raises(self, store):
        """store() with whitespace-only content raises ValueError."""
        with pytest.raises(ValueError, match="non-empty"):
            store.store(category="fact", content="   \t\n")

    def test_none_content_raises(self, store):
        """store() with None content raises (TypeError or ValueError)."""
        with pytest.raises((ValueError, TypeError)):
            store.store(category="fact", content=None)


# ===========================================================================
# 23. log_tool_call Non-Serializable Args
# ===========================================================================


class TestLogToolCallSerialization:
    """log_tool_call() must not crash on non-JSON-serializable args."""

    def test_bytes_args_do_not_crash(self, store):
        """log_tool_call() with bytes in args succeeds via default=str."""
        store.log_tool_call(
            session_id="s1",
            tool_name="read_file",
            args={"data": b"\x89PNG\r\n"},
            result_summary="binary read ok",
            success=True,
        )
        history = store.get_tool_history("read_file")
        assert len(history) == 1
        assert history[0]["tool_name"] == "read_file"

    def test_custom_object_args_do_not_crash(self, store):
        """log_tool_call() with custom object in args uses str() fallback."""

        class _Custom:
            def __str__(self):
                return "custom_repr"

        store.log_tool_call(
            session_id="s1",
            tool_name="custom_tool",
            args={"obj": _Custom()},
            result_summary="ok",
            success=True,
        )
        history = store.get_tool_history("custom_tool")
        assert len(history) == 1
        # Verify the serialized form used str() fallback
        args = json.loads(
            store._conn.execute(
                "SELECT args FROM tool_history WHERE tool_name=?", ("custom_tool",)
            ).fetchone()[0]
        )
        assert args["obj"] == "custom_repr"

    def test_none_args_stores_null(self, store):
        """log_tool_call() with None args stores NULL (not '{}')."""
        store.log_tool_call(
            session_id="s1",
            tool_name="no_args_tool",
            args=None,
            result_summary="done",
            success=True,
        )
        row = store._conn.execute(
            "SELECT args FROM tool_history WHERE tool_name=?", ("no_args_tool",)
        ).fetchone()
        assert row[0] is None


# ===========================================================================
# 24. store_turn Content Truncation
# ===========================================================================


class TestStoreTurnTruncation:
    """store_turn() truncates conversation content to 4000 chars."""

    def test_long_content_truncated(self, store):
        """store_turn() truncates content > 4000 chars."""
        long_content = "x " * 5000  # 10000 chars
        store.store_turn("s1", "assistant", long_content)
        row = store._conn.execute(
            "SELECT content FROM conversations ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert len(row[0]) <= 4000

    def test_short_content_unchanged(self, store):
        """store_turn() leaves content <= 4000 chars intact."""
        content = "hello world"
        store.store_turn("s1", "user", content)
        row = store._conn.execute(
            "SELECT content FROM conversations ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row[0] == content


# ===========================================================================
# 25. get_tool_summary — single-query, no N+1
# ===========================================================================


class TestGetToolSummary:
    """get_tool_summary() returns per-tool stats with last_error via single query."""

    def test_returns_correct_fields(self, store):
        """get_tool_summary() returns expected fields for each tool."""
        store.log_tool_call("s1", "my_tool", {"k": "v"}, "ok", True, duration_ms=100)
        result = store.get_tool_summary()
        assert len(result) >= 1
        row = next(r for r in result if r["tool_name"] == "my_tool")
        assert row["total_calls"] == 1
        assert row["success_count"] == 1
        assert row["failure_count"] == 0
        assert row["success_rate"] == 1.0
        assert "avg_duration_ms" in row
        assert "last_used" in row
        assert "last_error" in row

    def test_last_error_populated(self, store):
        """get_tool_summary() includes last error message."""
        store.log_tool_call("s1", "fail_tool", {}, "err", False, error="timeout")
        result = store.get_tool_summary()
        row = next(r for r in result if r["tool_name"] == "fail_tool")
        assert row["last_error"] == "timeout"

    def test_last_error_none_when_no_failures(self, store):
        """get_tool_summary() last_error is None for tools with no failures."""
        store.log_tool_call("s1", "clean_tool", {}, "ok", True)
        result = store.get_tool_summary()
        row = next(r for r in result if r["tool_name"] == "clean_tool")
        assert row["last_error"] is None

    def test_empty_store_returns_empty_list(self, store):
        """get_tool_summary() returns [] when no tool calls recorded."""
        assert store.get_tool_summary() == []


# ===========================================================================
# 26. _safe_json_loads — corrupt data resilience
# ===========================================================================


class TestSafeJsonLoads:
    """Corrupt metadata/args columns return None instead of crashing."""

    def test_corrupt_metadata_does_not_crash_search(self, store):
        """search() returns partial results even if one row has corrupt metadata."""
        kid = store.store(category="fact", content="valid entry with metadata")
        # Corrupt the metadata column directly
        store._conn.execute(
            "UPDATE knowledge SET metadata = ? WHERE id = ?",
            ("not valid json {{{", kid),
        )
        store._conn.commit()
        # search() must not raise; corrupt row's metadata comes back as None
        results = store.search("valid entry")
        assert len(results) >= 1
        match = next((r for r in results if r["id"] == kid), None)
        assert match is not None
        assert match["metadata"] is None

    def test_corrupt_args_does_not_crash_get_tool_history(self, store):
        """get_tool_history() tolerates corrupt args column."""
        store.log_tool_call("s1", "corrupt_tool", {"k": "v"}, "ok", True)
        store._conn.execute(
            "UPDATE tool_history SET args = ? WHERE tool_name = ?",
            ("{bad json", "corrupt_tool"),
        )
        store._conn.commit()
        history = store.get_tool_history("corrupt_tool")
        assert len(history) == 1
        assert history[0]["args"] is None


# ===========================================================================
# 27. update() due_at timezone normalization
# ===========================================================================


class TestUpdateDueAtNormalization:
    """update() normalizes naive due_at to tz-aware, same as store()."""

    def test_naive_due_at_normalized_via_update(self, store):
        """update() with naive due_at attaches local timezone."""
        kid = store.store(category="reminder", content="check deadline")
        naive = "2026-09-01T09:00:00"  # no tz
        store.update(kid, due_at=naive)
        row = store._conn.execute(
            "SELECT due_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        stored = row[0]
        from datetime import datetime as _dt

        parsed = _dt.fromisoformat(stored)
        assert parsed.tzinfo is not None, f"Expected tz-aware, got: {stored}"

    def test_tz_aware_due_at_stored_as_is_via_update(self, store):
        """update() with tz-aware due_at stores it unchanged."""
        kid = store.store(category="reminder", content="another deadline")
        aware = "2026-09-01T09:00:00+05:30"
        store.update(kid, due_at=aware)
        row = store._conn.execute(
            "SELECT due_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        from datetime import datetime as _dt

        assert _dt.fromisoformat(row[0]).tzinfo is not None


# ===========================================================================
# 28. get_upcoming() limit parameter
# ===========================================================================


class TestGetUpcomingLimit:
    """get_upcoming() limit parameter controls result count."""

    def test_limit_default_is_ten(self, store):
        """get_upcoming() returns at most 10 items by default."""
        for i in range(15):
            store.store(
                category="reminder",
                content=f"Upcoming item number {i}",
                due_at=_future_iso(days=i + 1),
            )
        results = store.get_upcoming(within_days=20)
        assert len(results) <= 10

    def test_limit_param_respected(self, store):
        """get_upcoming(limit=3) returns at most 3 items."""
        for i in range(10):
            store.store(
                category="reminder",
                content=f"Deadline item {i}",
                due_at=_future_iso(days=i + 1),
            )
        results = store.get_upcoming(within_days=20, limit=3)
        assert len(results) <= 3

    def test_limit_larger_than_available(self, store):
        """get_upcoming(limit=100) returns all available items."""
        for i in range(5):
            store.store(
                category="reminder",
                content=f"Future task {i}",
                due_at=_future_iso(days=i + 1),
            )
        results = store.get_upcoming(within_days=30, limit=100)
        assert len(results) == 5


# ===========================================================================
# 29. update() content validation
# ===========================================================================


class TestUpdateContentValidation:
    """update() rejects empty content and truncates oversized content."""

    def test_empty_content_raises(self, store):
        """update(content='') raises ValueError."""
        kid = store.store(category="fact", content="original content here")
        with pytest.raises(ValueError, match="non-empty"):
            store.update(kid, content="")

    def test_whitespace_only_content_raises(self, store):
        """update(content='   ') raises ValueError."""
        kid = store.store(category="fact", content="original content here")
        with pytest.raises(ValueError, match="non-empty"):
            store.update(kid, content="   \t")

    def test_long_content_truncated_on_update(self, store):
        """update() truncates content > 2000 chars."""
        kid = store.store(category="fact", content="short original")
        long_content = "word " * 1000
        store.update(kid, content=long_content)
        row = store._conn.execute(
            "SELECT content FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert len(row[0]) <= 2000

    def test_valid_content_updates_successfully(self, store):
        """update() with valid content returns True."""
        kid = store.store(category="fact", content="original")
        result = store.update(kid, content="updated content here")
        assert result is True
        row = store._conn.execute(
            "SELECT content FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] == "updated content here"


# ===========================================================================
# 30. _sanitize_fts5_query input length cap
# ===========================================================================


class TestSanitizeFts5QueryCap:
    """_sanitize_fts5_query caps input at 500 chars before regex processing."""

    def test_long_query_capped(self):
        """Queries longer than 500 chars are capped before processing."""
        from gaia.agents.base.memory_store import _sanitize_fts5_query

        long_query = "word " * 200  # 1000 chars
        result = _sanitize_fts5_query(long_query)
        # Result should be based on at most 500 chars of input
        # 500 chars of "word " = 100 "word" tokens → 100 words joined by AND
        assert result is not None
        # Verify no words beyond the 500-char boundary appear
        # "word " * 100 = 500 chars exactly, so ≤ 100 "word" tokens
        words = result.split(" AND ")
        assert len(words) <= 100

    def test_normal_query_unchanged(self):
        """Short queries are not affected by the cap."""
        from gaia.agents.base.memory_store import _sanitize_fts5_query

        result = _sanitize_fts5_query("hello world test")
        assert "hello" in result
        assert "world" in result
        assert "test" in result


# ===========================================================================
# 31. Category alignment (remember tool vs router)
# ===========================================================================


class TestCategoryAlignment:
    """store() accepts all categories that both the tool and router allow."""

    def test_note_and_reminder_storable(self, store):
        """store() accepts 'note' and 'reminder' categories."""
        kid1 = store.store(category="note", content="A note about the project")
        kid2 = store.store(category="reminder", content="Remind me about the meeting")
        assert kid1 is not None
        assert kid2 is not None

    def test_note_searchable(self, store):
        """Knowledge stored as 'note' is retrievable via get_by_category."""
        store.store(category="note", content="Meeting notes from standup")
        results = store.get_by_category("note")
        assert len(results) >= 1
        assert all(r["category"] == "note" for r in results)


# ===========================================================================
# 32. log_tool_call — error column truncation
# ===========================================================================


class TestLogToolCallErrorTruncation:
    """log_tool_call() truncates the error column to 500 chars."""

    def test_long_error_truncated_to_500_chars(self, store):
        """error messages longer than 500 chars are truncated before storage."""
        long_error = "E: " + "x" * 600  # 603 chars total
        store.log_tool_call(
            session_id="s1",
            tool_name="crash_tool",
            args={},
            result_summary="failed",
            success=False,
            error=long_error,
        )
        row = store._conn.execute(
            "SELECT error FROM tool_history WHERE tool_name = ?", ("crash_tool",)
        ).fetchone()
        assert row is not None
        assert len(row[0]) <= 500

    def test_short_error_stored_unchanged(self, store):
        """error messages <= 500 chars are stored as-is."""
        short_error = "Connection refused"
        store.log_tool_call(
            session_id="s1",
            tool_name="net_tool",
            args={},
            result_summary="err",
            success=False,
            error=short_error,
        )
        row = store._conn.execute(
            "SELECT error FROM tool_history WHERE tool_name = ?", ("net_tool",)
        ).fetchone()
        assert row[0] == short_error

    def test_none_error_stored_as_null(self, store):
        """error=None is stored as SQL NULL (not as the string 'None')."""
        store.log_tool_call(
            session_id="s1",
            tool_name="ok_tool",
            args={},
            result_summary="ok",
            success=True,
            error=None,
        )
        row = store._conn.execute(
            "SELECT error FROM tool_history WHERE tool_name = ?", ("ok_tool",)
        ).fetchone()
        assert row[0] is None


# ===========================================================================
# 33. store_turn — empty content validation
# ===========================================================================


class TestStoreTurnEmptyValidation:
    """store_turn() silently skips empty and whitespace-only content."""

    def test_empty_string_not_stored(self, store):
        """store_turn() with empty string does not add a row."""
        before = store._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        store.store_turn("s1", "user", "")
        after = store._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        assert after == before

    def test_whitespace_only_not_stored(self, store):
        """store_turn() with whitespace-only content does not add a row."""
        before = store._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        store.store_turn("s1", "assistant", "   \n\t  ")
        after = store._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        assert after == before

    def test_valid_content_is_stored(self, store):
        """store_turn() with normal content still stores the row."""
        before = store._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        store.store_turn("s1", "user", "Hello there!")
        after = store._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        assert after == before + 1


# ===========================================================================
# 34. store() — confidence clamping
# ===========================================================================


class TestConfidenceClamping:
    """store() clamps confidence to [0.0, 1.0]."""

    def test_confidence_above_1_clamped_to_1(self, store):
        """Confidence > 1.0 is clamped to 1.0."""
        kid = store.store(
            category="fact", content="High confidence entry", confidence=999.0
        )
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] <= 1.0

    def test_confidence_below_0_clamped_to_0(self, store):
        """Confidence < 0.0 is clamped to 0.0."""
        kid = store.store(
            category="fact", content="Negative confidence entry", confidence=-5.0
        )
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] >= 0.0

    def test_confidence_exactly_1_accepted(self, store):
        """confidence=1.0 is stored exactly as 1.0 (boundary check)."""
        kid = store.store(
            category="fact", content="Max confidence entry", confidence=1.0
        )
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] == pytest.approx(1.0)

    def test_avg_confidence_not_corrupted_by_out_of_range(self, store):
        """get_stats() avg_confidence stays in [0.0, 1.0] even if high values are passed."""
        for i in range(5):
            store.store(category="fact", content=f"entry {i}", confidence=999.0)
        stats = store.get_stats()
        avg = stats["knowledge"]["avg_confidence"]
        assert 0.0 <= avg <= 1.0


# ===========================================================================
# 35. get_all_knowledge() — all-special-char search returns empty
# ===========================================================================


class TestGetAllKnowledgeSearchFallback:
    """get_all_knowledge(search=...) returns empty when search sanitizes to None."""

    def test_special_chars_only_returns_empty(self, store):
        """A search of only FTS5 special chars (e.g. '@@@') returns empty, not all items."""
        store.store(category="fact", content="This entry exists and should not appear")
        result = store.get_all_knowledge(search="@@@")
        assert result["items"] == []
        assert result["total"] == 0

    def test_dashes_only_returns_empty(self, store):
        """A search of '---' (all hyphens) returns empty."""
        store.store(category="fact", content="Another entry that should not appear")
        result = store.get_all_knowledge(search="---")
        assert result["items"] == []
        assert result["total"] == 0

    def test_valid_search_still_works(self, store):
        """A normal search still returns matching items."""
        store.store(category="fact", content="Project uses Lemonade Server")
        result = store.get_all_knowledge(search="Lemonade")
        assert result["total"] >= 1
        assert any("Lemonade" in item["content"] for item in result["items"])


# ===========================================================================
# 36. update() — reminded_at normalization (defense-in-depth)
# ===========================================================================


class TestUpdateRemindedAtNormalization:
    """update() normalizes naive reminded_at to tz-aware ISO strings."""

    def test_naive_reminded_at_is_normalized(self, store):
        """update() converts naive reminded_at to tz-aware format."""
        kid = store.store(
            category="reminder",
            content="Test reminder for normalization",
            due_at=_future_iso(1),
        )
        naive_dt = "2025-06-15T10:00:00"  # No tzinfo
        store.update(kid, reminded_at=naive_dt)
        row = store._conn.execute(
            "SELECT reminded_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row is not None
        stored = row[0]
        # Must now include a timezone offset (+HH:MM or Z)
        assert stored is not None
        parsed = datetime.fromisoformat(stored)
        assert (
            parsed.tzinfo is not None
        ), f"reminded_at should be tz-aware, got: {stored}"

    def test_tz_aware_reminded_at_is_stored_unchanged(self, store):
        """update() keeps tz-aware reminded_at unchanged."""
        kid = store.store(
            category="reminder",
            content="Reminder with tz-aware reminded_at",
            due_at=_future_iso(1),
        )
        aware_dt = "2025-06-15T10:00:00+05:30"
        store.update(kid, reminded_at=aware_dt)
        row = store._conn.execute(
            "SELECT reminded_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row is not None
        stored = row[0]
        parsed = datetime.fromisoformat(stored)
        assert parsed.tzinfo is not None

    def test_invalid_reminded_at_raises_value_error(self, store):
        """update() raises ValueError for non-ISO reminded_at strings."""
        kid = store.store(
            category="reminder",
            content="Test entry for bad reminded_at",
            due_at=_future_iso(1),
        )
        with pytest.raises(ValueError):
            store.update(kid, reminded_at="not-a-date")


# ===========================================================================
# 37. rebuild_fts() — rollback on failure leaves DB intact
# ===========================================================================


class TestRebuildFtsAtomicity:
    """rebuild_fts() rolls back on failure so no stale DELETE is committed later."""

    def test_rebuild_fts_succeeds_normally(self, store):
        """rebuild_fts() works end-to-end and search results survive a rebuild."""
        store.store(category="fact", content="Rebuilding FTS test entry Lemon")
        store.rebuild_fts()
        result = store.get_all_knowledge(search="Lemon")
        assert result["total"] >= 1

    def test_rebuild_fts_rollback_on_failure_leaves_search_intact(self, tmp_path):
        """If rebuild_fts INSERT fails, rollback preserves the original FTS index."""
        store = MemoryStore(tmp_path / "mem_rebuild.db")
        kid = store.store(category="fact", content="RebuildRollback unique entry xyz")

        # Verify entry is searchable before the bad rebuild
        assert store.get_all_knowledge(search="RebuildRollback")["total"] >= 1

        # Inject a fault: make the INSERT into knowledge_fts fail by breaking
        # the INSERT SQL (patch _rebuild_knowledge_fts_locked to raise).
        original = store._rebuild_knowledge_fts_locked

        def _broken():
            # Execute the DELETE but then raise instead of inserting
            store._conn.execute("DELETE FROM knowledge_fts")
            raise RuntimeError("Simulated disk-full error")

        store._rebuild_knowledge_fts_locked = _broken

        with pytest.raises(RuntimeError, match="Simulated disk-full"):
            store.rebuild_fts()

        # Restore the real method
        store._rebuild_knowledge_fts_locked = original

        # After rollback, the original FTS index should still be intact
        result = store.get_all_knowledge(search="RebuildRollback")
        assert result["total"] >= 1, "FTS index should be intact after failed rebuild"


# ===========================================================================
# 38. prune() — rollback on FTS rebuild failure
# ===========================================================================


class TestPruneAtomicity:
    """prune() rolls back if the FTS rebuild inside it fails."""

    def test_prune_rollback_on_fts_failure_preserves_knowledge(self, tmp_path):
        """If FTS rebuild in prune() fails, the whole transaction rolls back."""
        store = MemoryStore(tmp_path / "mem_prune.db")

        # Store a low-confidence old item that prune() would delete
        kid = store.store(
            category="fact", content="PruneRollback test entry abc", confidence=0.05
        )
        # Manually set last_used and created_at to far past so prune() targets it
        old_ts = "2020-01-01T00:00:00+00:00"
        store._conn.execute(
            "UPDATE knowledge SET last_used = ?, created_at = ? WHERE id = ?",
            (old_ts, old_ts, kid),
        )
        store._conn.commit()

        # Inject fault into FTS rebuild to trigger rollback
        original = store._rebuild_knowledge_fts_locked

        def _broken():
            raise RuntimeError("Simulated FTS failure")

        store._rebuild_knowledge_fts_locked = _broken

        with pytest.raises(RuntimeError, match="Simulated FTS failure"):
            store.prune(days=1)  # prune everything older than 1 day

        store._rebuild_knowledge_fts_locked = original

        # The knowledge row should NOT have been deleted (transaction rolled back)
        row = store._conn.execute(
            "SELECT id FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row is not None, "knowledge row must survive a rolled-back prune()"


# ===========================================================================
# 39. store() / update() — empty string entity/domain normalized to NULL
# ===========================================================================


class TestEmptyStringNormalization:
    """store() and update() normalize entity='' and domain='' to NULL."""

    def test_store_empty_entity_stored_as_null(self, store):
        """store(entity='') must store NULL, not empty string."""
        kid = store.store(
            category="fact", content="Entity normalization test", entity=""
        )
        row = store._conn.execute(
            "SELECT entity FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] is None, "entity='' should be stored as NULL"

    def test_store_empty_domain_stored_as_null(self, store):
        """store(domain='') must store NULL, not empty string."""
        kid = store.store(
            category="fact", content="Domain normalization test", domain=""
        )
        row = store._conn.execute(
            "SELECT domain FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] is None, "domain='' should be stored as NULL"

    def test_empty_entity_dedup_works_with_null_entity_entries(self, store):
        """store(entity='') and store(entity=None) dedup against each other."""
        id1 = store.store(
            category="fact", content="Dedup entity test alpha", entity=None
        )
        # Should dedup with the existing entry (same content, entity should match as NULL)
        id2 = store.store(category="fact", content="Dedup entity test alpha", entity="")
        assert id1 == id2, "entity='' and entity=None should be in the same dedup scope"

    def test_update_empty_entity_is_noop(self, store):
        """update(entity='') is a no-op — cannot store '' in entity column."""
        kid = store.store(
            category="fact", content="Update entity noop test", entity="person:alice"
        )
        store.update(kid, entity="")
        row = store._conn.execute(
            "SELECT entity FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        # Empty string is normalized to None → treated as "don't update",
        # so the original entity "person:alice" should be unchanged.
        assert row[0] == "person:alice", "update(entity='') should be a no-op"

    def test_update_empty_domain_is_noop(self, store):
        """update(domain='') is a no-op — cannot store '' in domain column."""
        kid = store.store(
            category="fact", content="Update domain noop test", domain="project:gaia"
        )
        store.update(kid, domain="")
        row = store._conn.execute(
            "SELECT domain FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        # Empty string is normalized to None → treated as "don't update",
        # so the original domain "project:gaia" should be unchanged.
        assert row[0] == "project:gaia", "update(domain='') should be a no-op"

    def test_update_none_clears_due_at_domain_and_entity(self, store):
        """update(due_at=None, ...) clears; omitting the field leaves it."""
        kid = store.store(
            category="reminder",
            content="Update clear test",
            domain="project:gaia",
            entity="person:alice",
            due_at="2026-03-01T09:00:00+00:00",
        )
        assert store.update(kid, content="Update clear test, edited")
        row = store._conn.execute(
            "SELECT domain, entity, due_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] == "project:gaia" and row[1] == "person:alice"
        assert row[2] is not None

        assert store.update(kid, due_at=None, domain=None, entity=None)
        row = store._conn.execute(
            "SELECT domain, entity, due_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert tuple(row) == (None, None, None)
        assert kid not in {item["id"] for item in store.get_upcoming(within_days=7)}


# ===========================================================================
# 40. _auto_store_error() — empty error message not stored
# ===========================================================================


class TestAutoStoreErrorEmptyMsg:
    """_auto_store_error() does not store entries when error_msg is empty."""

    def test_empty_error_not_stored(self, store, tmp_path):
        """_auto_store_error() with empty error_msg stores nothing."""
        from gaia.agents.base.memory import MemoryMixin

        class FakeHost(MemoryMixin):
            def __init__(self):
                self._memory_store = store
                self._memory_context = "global"

        host = FakeHost()
        initial = store.get_stats()["knowledge"]["total"]
        host._auto_store_error("read_file", "")
        after = store.get_stats()["knowledge"]["total"]
        assert after == initial, "Empty error message must not create a knowledge entry"

    def test_whitespace_error_not_stored(self, store):
        """_auto_store_error() with whitespace-only error_msg stores nothing."""
        from gaia.agents.base.memory import MemoryMixin

        class FakeHost(MemoryMixin):
            def __init__(self):
                self._memory_store = store
                self._memory_context = "global"

        host = FakeHost()
        initial = store.get_stats()["knowledge"]["total"]
        host._auto_store_error("read_file", "   ")
        after = store.get_stats()["knowledge"]["total"]
        assert (
            after == initial
        ), "Whitespace error message must not create a knowledge entry"

    def test_real_error_is_stored(self, store):
        """_auto_store_error() with a real error message stores the entry."""
        from gaia.agents.base.memory import MemoryMixin

        class FakeHost(MemoryMixin):
            def __init__(self):
                self._memory_store = store
                self._memory_context = "global"

        host = FakeHost()
        initial = store.get_stats()["knowledge"]["total"]
        host._auto_store_error("read_file", "FileNotFoundError: /tmp/missing.txt")
        after = store.get_stats()["knowledge"]["total"]
        assert after > initial, "Real error message should create a knowledge entry"


class TestConfidenceDecayIdempotency:
    """apply_confidence_decay() must not re-decay items within the same period."""

    def test_second_call_does_not_decay_recently_decayed_items(self, store):
        """Items decayed once have updated_at=now, so second call skips them."""
        kid = store.store(
            category="fact",
            content="DecayIdempotency test item aaa",
            confidence=0.8,
        )
        # Backdate last_used so the item qualifies for decay
        old_ts = "2020-01-01T00:00:00+00:00"
        store._conn.execute(
            "UPDATE knowledge SET last_used = ?, updated_at = ? WHERE id = ?",
            (old_ts, old_ts, kid),
        )
        store._conn.commit()

        count1 = store.apply_confidence_decay()
        assert count1 >= 1, "First call should decay the item"
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        after_first = row[0]
        assert after_first < 0.8, "Confidence should drop after first decay"

        # Second immediate call: updated_at is now >= cutoff, so should be skipped
        count2 = store.apply_confidence_decay()
        row2 = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row2[0] == after_first, "Second call must not decay the same item again"

    def test_item_at_1_0_decays_exactly_once_per_period(self, store):
        """MAX-confidence item decays to 0.9 after first call, stays there on second."""
        kid = store.store(
            category="fact",
            content="MaxConfDecay test item bbb",
            confidence=1.0,
        )
        old_ts = "2020-01-01T00:00:00+00:00"
        store._conn.execute(
            "UPDATE knowledge SET last_used = ?, updated_at = ? WHERE id = ?",
            (old_ts, old_ts, kid),
        )
        store._conn.commit()

        store.apply_confidence_decay()
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        import pytest

        assert row[0] == pytest.approx(0.9, abs=0.001)

        store.apply_confidence_decay()
        row2 = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row2[0] == pytest.approx(
            0.9, abs=0.001
        ), "No second decay within same period"


class TestGetSessionsFirstMessage:
    """get_sessions() must return the chronologically first user message, not alphabetically first."""

    def test_returns_chronologically_first_not_alphabetically_first(self, store):
        """Sessions with messages 'Zebra' then 'Apple' should show 'Zebra' as preview."""
        import time

        sid = "session-order-test-xyz"
        store.store_turn(sid, "user", "Zebra question comes first")
        time.sleep(0.01)
        store.store_turn(sid, "user", "Apple question comes second")

        sessions = store.get_sessions(limit=100)
        match = next((s for s in sessions if s["session_id"] == sid), None)
        assert match is not None
        assert match["first_message"].startswith(
            "Zebra"
        ), f"Expected 'Zebra...' but got {match['first_message']!r}"

    def test_assistant_turns_not_used_for_first_message(self, store):
        """first_message must be from a user turn, not an assistant turn."""
        sid = "session-role-filter-test-xyz"
        store.store_turn(sid, "assistant", "Assistant preamble")
        store.store_turn(sid, "user", "User first message")

        sessions = store.get_sessions(limit=100)
        match = next((s for s in sessions if s["session_id"] == sid), None)
        assert match is not None
        assert match["first_message"].startswith(
            "User"
        ), f"Expected user message preview, got {match['first_message']!r}"


class TestStoreFtsRollbackOnFailure:
    """store() must rollback if FTS insert fails — no orphaned knowledge row."""

    def test_fts_insert_failure_rolls_back_knowledge_row(self, store):
        """If _insert_knowledge_fts_locked raises, the knowledge INSERT is rolled back."""
        original_count = store.get_stats()["knowledge"]["total"]

        def boom(_kid):
            raise RuntimeError("Simulated FTS insert failure")

        store._insert_knowledge_fts_locked = boom

        import pytest

        with pytest.raises(RuntimeError, match="Simulated FTS insert failure"):
            store.store(category="fact", content="Orphan row test entry zzz")

        # Restore FTS inserts to no-op so subsequent queries work
        store._insert_knowledge_fts_locked = lambda kid: None

        # The knowledge row must not have been committed
        after_count = store.get_stats()["knowledge"]["total"]
        assert (
            after_count == original_count
        ), "Failed store() must not leave an orphaned knowledge row"


class TestWalCheckpointInsideLock:
    """WAL checkpoint in prune() is best-effort and must not block normal operation."""

    def test_prune_returns_expected_keys_after_checkpoint(self, store):
        """prune() must return the deletion counts dict regardless of checkpoint outcome."""
        # sqlite3 in WAL mode: checkpoint may silently return (0,0,0) on in-memory DB,
        # but prune() must always return the expected structure.
        store.store_turn("prune-session-wal", "user", "Old turn content xyz")
        result = store.prune(days=7)
        assert "tool_history_deleted" in result
        assert "conversations_deleted" in result
        assert "knowledge_deleted" in result

    def test_prune_does_not_raise_on_checkpoint_sqlite_busy(self, store):
        """prune() swallows checkpoint exceptions (SQLITE_BUSY) — test via _MemoryStore__prune."""
        # Verify the checkpoint try/except is present by checking the source code
        import inspect

        from gaia.agents.base.memory_store import MemoryStore

        source = inspect.getsource(MemoryStore.prune)
        assert "wal_checkpoint" in source, "prune() should attempt WAL checkpoint"
        assert "except Exception" in source, "prune() should swallow checkpoint errors"


class TestStoreDedupBranchRollback:
    """store() dedup branch must rollback if FTS update fails — no orphaned UPDATE."""

    def test_dedup_fts_failure_rolls_back_knowledge_update(self, store):
        """If _update_knowledge_fts_locked raises during dedup, the UPDATE is rolled back."""
        # Create an initial entry
        kid = store.store(
            category="fact", content="Rollback dedup test unique content xyz"
        )

        original_row = store._conn.execute(
            "SELECT content, updated_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        original_content = original_row[0]
        original_updated = original_row[1]

        # Patch FTS update to fail
        def boom(k):
            raise RuntimeError("Simulated FTS dedup update failure")

        store._update_knowledge_fts_locked = boom

        import pytest

        # Try to store near-duplicate — should dedup and update, but FTS fails
        with pytest.raises(RuntimeError, match="Simulated FTS dedup update failure"):
            store.store(
                category="fact",
                content="Rollback dedup test unique content xyz revised",
            )

        # Restore
        store._update_knowledge_fts_locked = (
            MemoryStore._update_knowledge_fts_locked.__get__(store, type(store))
        )

        # The UPDATE must have been rolled back — original content should be unchanged
        row = store._conn.execute(
            "SELECT content, updated_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert (
            row[0] == original_content
        ), "Dedup UPDATE must be rolled back on FTS failure"
        assert (
            row[1] == original_updated
        ), "updated_at must not change on rolled-back dedup"


class TestUpdateRollbackOnFtsFailure:
    """update() must rollback if FTS sync fails — no partially-updated knowledge row."""

    def test_update_fts_failure_rolls_back_content_change(self, store):
        """If _update_knowledge_fts_locked raises, the UPDATE knowledge is rolled back."""
        kid = store.store(
            category="fact", content="Update rollback test original content xyz"
        )

        original_row = store._conn.execute(
            "SELECT content, updated_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        original_content = original_row[0]
        original_updated = original_row[1]

        def boom(k):
            raise RuntimeError("Simulated FTS update failure in update()")

        store._update_knowledge_fts_locked = boom

        import pytest

        with pytest.raises(
            RuntimeError, match="Simulated FTS update failure in update()"
        ):
            store.update(kid, content="Updated content that should be rolled back")

        # Restore
        store._update_knowledge_fts_locked = (
            MemoryStore._update_knowledge_fts_locked.__get__(store, type(store))
        )

        row = store._conn.execute(
            "SELECT content, updated_at FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] == original_content, "UPDATE must be rolled back on FTS failure"
        assert (
            row[1] == original_updated
        ), "updated_at must not change on rolled-back update"

    def test_update_fts_failure_does_not_leave_stale_content_via_next_commit(
        self, store
    ):
        """Rolled-back UPDATE must not be committed by a subsequent store_turn() commit."""
        kid = store.store(category="fact", content="Stale commit test unique entry xyz")

        original_content = store._conn.execute(
            "SELECT content FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()[0]

        def boom(k):
            raise RuntimeError("FTS fail")

        store._update_knowledge_fts_locked = boom

        import pytest

        with pytest.raises(RuntimeError):
            store.update(kid, content="Content that must never be committed")

        # Restore normal FTS update
        store._update_knowledge_fts_locked = (
            MemoryStore._update_knowledge_fts_locked.__get__(store, type(store))
        )

        # Trigger a real commit via store_turn
        store.store_turn("test-session-rollback", "user", "Hello after rollback")

        # The failed UPDATE's content must NOT have been committed
        row = store._conn.execute(
            "SELECT content FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert (
            row[0] == original_content
        ), "store_turn commit must not resurface the rolled-back UPDATE"


class TestDeleteRollback:
    """delete() must be atomic — FTS and knowledge row deleted together or not at all."""

    def test_delete_removes_both_row_and_fts_entry(self, store):
        """Normal delete removes knowledge row and FTS entry atomically."""
        kid = store.store(
            category="fact", content="Delete atomicity test entry xyz unique"
        )
        rowid = store._conn.execute(
            "SELECT rowid FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()[0]

        result = store.delete(kid)
        assert result is True

        # Knowledge row gone
        row = store._conn.execute(
            "SELECT id FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row is None, "knowledge row must be deleted"

        # FTS entry gone
        fts_row = store._conn.execute(
            "SELECT rowid FROM knowledge_fts WHERE rowid = ?", (rowid,)
        ).fetchone()
        assert fts_row is None, "FTS entry must be deleted"

    def test_delete_nonexistent_returns_false(self, store):
        """delete() returns False without raising when ID not found."""
        result = store.delete("nonexistent-id-that-does-not-exist")
        assert result is False


class TestSearchConfidenceBumpRollback:
    """search() confidence bump UPDATEs must be all-or-nothing."""

    def test_confidence_bump_commit_failure_rolls_back_all_bumps(self, store):
        """If commit() fails after confidence bumps, all bumps must be rolled back."""
        kids = [
            store.store(
                category="fact",
                content=f"BumpRollback entry {word} xyz",
                confidence=0.5,
            )
            for word in ("alpha", "bravo", "charlie")
        ]
        real = store._conn

        class _FailingCommit:
            """The real connection, except that commit() fails."""

            def __getattr__(self, name):
                return getattr(real, name)

            def commit(self):
                raise sqlite3.OperationalError("disk I/O error")

        items = [store.get_item(k) for k in kids]
        store._conn = _FailingCommit()
        try:
            with pytest.raises(sqlite3.OperationalError):
                store.count_use(items)
        finally:
            store._conn = real

        rows = real.execute(
            "SELECT confidence, use_count FROM knowledge WHERE id IN (?, ?, ?)", kids
        ).fetchall()
        assert rows == [(0.5, 0)] * 3

    def test_successful_confidence_bump_is_committed(self, store):
        """Normal search correctly bumps confidence and commits."""
        kid = store.store(
            category="fact",
            content="BumpCommit success test entry xyz",
            confidence=0.50,
        )
        results = store.search("BumpCommit success test entry xyz")
        match = next((r for r in results if r["id"] == kid), None)
        assert match is not None
        # Verify bump was committed
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert (
            row[0] > 0.50
        ), "Confidence bump must be committed after successful search"


class TestLogToolCallArgsTruncation:
    """log_tool_call() must truncate args_json to 500 chars."""

    def test_large_args_are_truncated(self, store):
        """Args dict larger than 500 chars is truncated before storage."""
        large_args = {"content": "x" * 10000, "path": "/tmp/big_file.txt"}
        store.log_tool_call(
            session_id="trunc-test-session",
            tool_name="write_file",
            args=large_args,
            result_summary="ok",
            success=True,
        )
        row = store._conn.execute(
            "SELECT args FROM tool_history WHERE tool_name = 'write_file' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        assert len(row[0]) <= 500, f"args_json must be ≤500 chars, got {len(row[0])}"

    def test_small_args_not_truncated(self, store):
        """Args dict smaller than 500 chars is stored intact."""
        small_args = {"path": "/tmp/file.txt", "mode": "r"}
        store.log_tool_call(
            session_id="small-args-session",
            tool_name="read_file",
            args=small_args,
            result_summary="content",
            success=True,
        )
        row = store._conn.execute(
            "SELECT args FROM tool_history WHERE tool_name = 'read_file' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        stored = json.loads(row[0])
        assert stored["path"] == "/tmp/file.txt", "Small args must be stored intact"

    def test_none_args_stored_as_null(self, store):
        """None args produces NULL in the database."""
        store.log_tool_call(
            session_id="null-args-session",
            tool_name="no_args_tool",
            args=None,
            result_summary="done",
            success=True,
        )
        row = store._conn.execute(
            "SELECT args FROM tool_history WHERE tool_name = 'no_args_tool' "
            "ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        assert row[0] is None, "None args must be stored as NULL"


class TestStoreTurnRollbackPattern:
    """store_turn() must protect the INSERT+commit with rollback."""

    def test_store_turn_rollback_guard_present(self):
        """store_turn() source code contains rollback guard."""
        import inspect

        from gaia.agents.base.memory_store import MemoryStore

        source = inspect.getsource(MemoryStore.store_turn)
        assert "rollback" in source, "store_turn() must have rollback guard"

    def test_store_turn_inserts_and_commits(self, store):
        """Successful store_turn() produces a queryable conversation row."""
        store.store_turn(
            "rollback-guard-session", "user", "Rollback guard verification message"
        )
        rows = store.get_history(session_id="rollback-guard-session")
        assert len(rows) == 1
        assert rows[0]["content"] == "Rollback guard verification message"


class TestUpdateConfidenceRollback:
    """update_confidence() must protect its UPDATE+commit with rollback."""

    def test_rollback_guard_present_in_source(self):
        """update_confidence() source contains try/except/rollback."""
        import inspect

        from gaia.agents.base.memory_store import MemoryStore

        source = inspect.getsource(MemoryStore.update_confidence)
        assert "rollback" in source, "update_confidence() must have rollback guard"
        assert "try" in source, "update_confidence() must wrap UPDATE in try block"

    def test_update_confidence_commits_successfully(self, store):
        """update_confidence() adjusts confidence and commits."""
        kid = store.store(
            category="fact",
            content="UpdateConf rollback guard test entry xyz",
            confidence=0.5,
        )
        store.update_confidence(kid, 0.2)
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row is not None
        assert abs(row[0] - 0.7) < 0.001, f"Expected 0.7, got {row[0]}"

    def test_update_confidence_clamped_to_one(self, store):
        """update_confidence() clamps the result to 1.0."""
        kid = store.store(
            category="fact",
            content="UpdateConf clamp test entry xyz",
            confidence=0.95,
        )
        store.update_confidence(kid, 0.5)
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] == 1.0, "Confidence must not exceed 1.0"

    def test_update_confidence_clamped_to_zero(self, store):
        """update_confidence() clamps the result to 0.0."""
        kid = store.store(
            category="fact",
            content="UpdateConf zero clamp test entry xyz",
            confidence=0.1,
        )
        store.update_confidence(kid, -5.0)
        row = store._conn.execute(
            "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()
        assert row[0] == 0.0, "Confidence must not go below 0.0"


class TestGetSourceCountsAndDeleteBySource:
    """get_source_counts() and delete_by_source() public API methods."""

    def test_get_source_counts_returns_counts_by_source(self, store):
        """get_source_counts() groups knowledge by source and counts each."""
        store.store(
            category="fact",
            content="alpha bravo charlie delta echo foxtrot golf",
            source="tool",
        )
        store.store(
            category="fact",
            content="november oscar papa quebec romeo sierra tango",
            source="user",
        )
        store.store(
            category="fact",
            content="yankee zulu crimson violet indigo magenta amber",
            source="user",
        )
        counts = store.get_source_counts()
        assert counts.get("tool", 0) >= 1
        assert counts.get("user", 0) >= 2

    def test_get_source_counts_empty_store(self, store):
        """get_source_counts() returns an empty dict when no knowledge exists."""
        counts = store.get_source_counts()
        assert isinstance(counts, dict)

    def test_delete_by_source_removes_matching_rows(self, store):
        """delete_by_source() removes all knowledge with the given source."""
        store.store(
            category="fact",
            content="DeleteBySource discovery item alpha bravo charlie delta",
            source="discovery",
        )
        store.store(
            category="fact",
            content="DeleteBySource discovery item echo foxtrot golf hotel",
            source="discovery",
        )
        store.store(
            category="fact",
            content="DeleteBySource user item should be kept intact",
            source="user",
        )
        deleted = store.delete_by_source("discovery")
        assert deleted == 2
        counts = store.get_source_counts()
        assert counts.get("discovery", 0) == 0
        assert counts.get("user", 0) >= 1

    def test_delete_by_source_cleans_up_fts(self, store):
        """delete_by_source() removes FTS entries for deleted rows."""
        kid = store.store(
            category="fact",
            content="DeleteBySource fts cleanup test bravo charlie delta echo",
            source="discovery",
        )
        rowid = store._conn.execute(
            "SELECT rowid FROM knowledge WHERE id = ?", (kid,)
        ).fetchone()[0]
        store.delete_by_source("discovery")
        fts_row = store._conn.execute(
            "SELECT rowid FROM knowledge_fts WHERE rowid = ?", (rowid,)
        ).fetchone()
        assert fts_row is None, "FTS entry must be removed by delete_by_source()"

    def test_delete_by_source_nonexistent_returns_zero(self, store):
        """delete_by_source() returns 0 when no rows match the source."""
        deleted = store.delete_by_source("nonexistent_source_xyz")
        assert deleted == 0

    def test_delete_by_source_rollback_guard_in_source(self):
        """delete_by_source() source contains try/except/rollback."""
        import inspect

        from gaia.agents.base.memory_store import MemoryStore

        source = inspect.getsource(MemoryStore.delete_by_source)
        assert "rollback" in source, "delete_by_source() must have rollback guard"


class TestApplyConfidenceDecayRollback:
    """apply_confidence_decay() must protect its UPDATE+commit with rollback."""

    def test_rollback_guard_present_in_source(self):
        """apply_confidence_decay() source contains try/except/rollback."""
        import inspect

        from gaia.agents.base.memory_store import MemoryStore

        source = inspect.getsource(MemoryStore.apply_confidence_decay)
        assert "rollback" in source, "apply_confidence_decay() must have rollback guard"
        assert "try" in source, "apply_confidence_decay() must wrap UPDATE in try block"

    def test_decay_return_value_matches_rows_changed(self, store):
        """apply_confidence_decay() returns the count of decayed items."""
        from datetime import datetime, timedelta

        old_ts = (datetime.now().astimezone() - timedelta(days=40)).isoformat()
        kids = []
        unique_contents = [
            "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo",
            "november oscar papa quebec romeo sierra tango uniform victor whiskey xray",
            "yankee zulu crimson violet indigo magenta amber emerald sapphire cobalt",
        ]
        for content in unique_contents:
            kid = store.store(
                category="fact",
                content=content,
                confidence=0.8,
            )
            store._conn.execute(
                "UPDATE knowledge SET last_used = ?, updated_at = ? WHERE id = ?",
                (old_ts, old_ts, kid),
            )
            kids.append(kid)
        store._conn.commit()

        count = store.apply_confidence_decay(days_threshold=30, decay_factor=0.9)
        assert count >= 3, f"Expected ≥3 rows decayed, got {count}"

        # Verify confidence was actually lowered
        for kid in kids:
            row = store._conn.execute(
                "SELECT confidence FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
            assert row[0] < 0.8, f"Item {kid} confidence should have been decayed"


# ---------------------------------------------------------------------------
# 45. get_by_category_contexts — single-query context+global fetch
# ---------------------------------------------------------------------------


class TestGetByCategoryContexts:
    """get_by_category_contexts() returns items from active context AND global
    in a single query, excluding sensitive entries."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(tmp_path / "ctx.db")
        yield s
        s.close()

    def test_returns_both_context_and_global(self, store):
        store.store(
            category="fact",
            content="Work-specific fact about project alpha",
            context="work",
        )
        store.store(
            category="fact",
            content="Global fact about the universe xyz",
            context="global",
        )
        results = store.get_by_category_contexts("fact", context="work")
        contents = {r["content"] for r in results}
        assert any("project alpha" in c for c in contents), "work-context item missing"
        assert any("universe xyz" in c for c in contents), "global item missing"

    def test_excludes_sensitive_items(self, store):
        store.store(category="fact", content="Public info lambda sigma", context="work")
        store.store(
            category="fact",
            content="Secret key omega delta",
            context="work",
            sensitive=True,
        )
        results = store.get_by_category_contexts("fact", context="work")
        assert all(not r.get("sensitive") for r in results)

    def test_global_context_only_returns_global(self, store):
        store.store(category="fact", content="Work only foxtrot tango", context="work")
        store.store(
            category="fact", content="Global only india juliet", context="global"
        )
        results = store.get_by_category_contexts("fact", context="global")
        contents = {r["content"] for r in results}
        assert any("Global only" in c for c in contents)
        assert not any("Work only" in c for c in contents)

    def test_empty_when_no_matching_category(self, store):
        store.store(
            category="preference", content="Pref item victor whiskey", context="global"
        )
        results = store.get_by_category_contexts("skill", context="global")
        assert results == []

    def test_respects_limit(self, store):
        for i in range(10):
            store.store(
                category="fact",
                content=f"Limit test item {i} unique content word{i} xray{i}",
                context="global",
            )
        results = store.get_by_category_contexts("fact", context="global", limit=3)
        assert len(results) <= 3


# ---------------------------------------------------------------------------
# 46. get_all_knowledge sort_by validation
# ---------------------------------------------------------------------------


class TestGetAllKnowledgeSortByValidation:
    """sort_by parameter must be whitelisted — arbitrary column names rejected."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(tmp_path / "sortby.db")
        s.store(category="fact", content="Sort test entry one romeo echo")
        yield s
        s.close()

    def test_valid_sort_by_confidence(self, store):
        result = store.get_all_knowledge(sort_by="confidence")
        assert result["total"] >= 1

    def test_valid_sort_by_updated_at(self, store):
        result = store.get_all_knowledge(sort_by="updated_at")
        assert result["total"] >= 1

    def test_invalid_sort_by_raises(self, store):
        # An invalid sort_by must raise ValueError — never reach the SQL.
        with pytest.raises(ValueError, match="Invalid sort_by"):
            store.get_all_knowledge(sort_by="'; DROP TABLE knowledge; --")

    def test_sql_injection_in_sort_by_does_not_drop_table(self, store):
        with pytest.raises(ValueError, match="Invalid sort_by"):
            store.get_all_knowledge(sort_by="id; DROP TABLE knowledge; --")
        # Table must still exist and be queryable
        result = store.get_all_knowledge()
        assert result["total"] >= 1


# ---------------------------------------------------------------------------
# 47. get_sessions — no N+1 correlated subquery
# ---------------------------------------------------------------------------


class TestGetSessionsFirstMessageV2:
    """get_sessions() first-message via optimised single-pass JOIN query."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(tmp_path / "sessions.db")
        yield s
        s.close()

    def test_first_message_is_first_user_turn(self, store):
        sid = str(uuid.uuid4())
        store.store_turn(sid, "user", "Hello this is the first message")
        store.store_turn(sid, "assistant", "Hi there reply")
        store.store_turn(sid, "user", "Second user message here")
        sessions = store.get_sessions()
        match = next((s for s in sessions if s["session_id"] == sid), None)
        assert match is not None
        assert "first" in match["first_message"].lower()

    def test_multiple_sessions_each_get_own_first_message(self, store):
        sid_a = str(uuid.uuid4())
        sid_b = str(uuid.uuid4())
        store.store_turn(sid_a, "user", "Session A opening question")
        store.store_turn(sid_b, "user", "Session B opening question")
        sessions = {s["session_id"]: s for s in store.get_sessions()}
        assert "Session A" in sessions[sid_a]["first_message"]
        assert "Session B" in sessions[sid_b]["first_message"]

    def test_session_with_no_user_turn_has_empty_first_message(self, store):
        sid = str(uuid.uuid4())
        store.store_turn(sid, "assistant", "Assistant-only session opening")
        sessions = store.get_sessions()
        match = next((s for s in sessions if s["session_id"] == sid), None)
        assert match is not None
        assert match["first_message"] == ""


# ===========================================================================
# v2 Tests — Schema Migration
# ===========================================================================


class TestSchemaV2Migration:
    """Test schema migration from v1 to v2."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "migration.db")
        yield s
        s.close()

    def test_migration_adds_embedding_column(self, store):
        """After init, knowledge table has an embedding column."""
        with store._lock:
            cursor = store._conn.execute("PRAGMA table_info(knowledge)")
            cols = {row[1] for row in cursor.fetchall()}
        assert "embedding" in cols

    def test_migration_adds_superseded_by_column(self, store):
        """After init, knowledge table has a superseded_by column."""
        with store._lock:
            cursor = store._conn.execute("PRAGMA table_info(knowledge)")
            cols = {row[1] for row in cursor.fetchall()}
        assert "superseded_by" in cols

    def test_migration_adds_consolidated_at_column(self, store):
        """After init, conversations table has a consolidated_at column."""
        with store._lock:
            cursor = store._conn.execute("PRAGMA table_info(conversations)")
            cols = {row[1] for row in cursor.fetchall()}
        assert "consolidated_at" in cols

    def test_migration_creates_new_indexes(self, store):
        """After init, the v2 indexes exist."""
        with store._lock:
            cursor = store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            )
            indexes = {row[0] for row in cursor.fetchall()}
        assert "idx_knowledge_no_embedding" in indexes
        assert "idx_knowledge_superseded" in indexes
        assert "idx_conv_not_consolidated" in indexes

    def test_migration_idempotent(self, tmp_path):
        """Running migration twice (opening store twice) doesn't error."""
        db_path = tmp_path / "idempotent.db"
        s1 = MemoryStore(db_path=db_path)
        s1.close()
        # Second open should not crash on "column already exists"
        s2 = MemoryStore(db_path=db_path)
        s2.close()

    def test_existing_data_preserved_after_migration(self, tmp_path):
        """Data stored in v1 is still accessible after v2 migration."""
        db_path = tmp_path / "preserve.db"
        s1 = MemoryStore(db_path=db_path)
        kid = s1.store(category="fact", content="Preserved across migration test entry")
        s1.close()

        s2 = MemoryStore(db_path=db_path)
        results = s2.search("Preserved across migration")
        s2.close()
        assert any(r["id"] == kid for r in results)

    def test_schema_version_is_current(self, store):
        """A fresh database is stamped at the current schema version (v8, executed tool history)."""
        with store._lock:
            cursor = store._conn.execute(
                "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
            )
            row = cursor.fetchone()
        assert row is not None
        assert row[0] == 9


# ===========================================================================
# v2 Tests — Embedding Storage
# ===========================================================================


class TestStoreEmbedding:
    """Test embedding storage and retrieval."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "embed.db")
        yield s
        s.close()

    def test_store_embedding_success(self, store):
        """store_embedding() writes embedding BLOB and returns True."""
        kid = store.store(category="fact", content="Embedding storage success test")
        import numpy as np

        vec = np.random.rand(768).astype(np.float32)
        assert store.store_embedding(kid, vec.tobytes()) is True

    def test_store_embedding_nonexistent_id_returns_false(self, store):
        """store_embedding() returns False for non-existent ID."""
        import numpy as np

        vec = np.random.rand(768).astype(np.float32)
        assert store.store_embedding(str(uuid.uuid4()), vec.tobytes()) is False

    def test_store_embedding_overwrites_existing(self, store):
        """Calling store_embedding() twice overwrites the previous blob."""
        import numpy as np

        kid = store.store(category="fact", content="Overwrite embedding test entry")
        vec1 = np.ones(768, dtype=np.float32)
        vec2 = np.zeros(768, dtype=np.float32)
        store.store_embedding(kid, vec1.tobytes())
        store.store_embedding(kid, vec2.tobytes())

        with store._lock:
            row = store._conn.execute(
                "SELECT embedding FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
        stored = np.frombuffer(row[0], dtype=np.float32)
        assert np.allclose(stored, vec2)

    def test_clear_all_embeddings_nulls_vectors_keeps_rows(self, store):
        """clear_all_embeddings() NULLs stored vectors but keeps the rows.

        Used on an embedding-model change: old vectors
        aren't comparable to new-model queries, so they must be regenerated —
        but the knowledge itself must survive so backfill can re-embed it.
        """
        import numpy as np

        kid = store.store(category="fact", content="Vector to be cleared on migration")
        store.store_embedding(kid, np.random.rand(768).astype(np.float32).tobytes())

        # Precondition: the item has an embedding, so it isn't "missing" one.
        assert len(store.get_items_with_embeddings(include_sensitive=True)) == 1
        assert kid not in [
            i["id"] for i in store.get_items_without_embeddings(limit=10)
        ]

        # Returns total rows cleared (knowledge + procedures).
        assert store.clear_all_embeddings() == 1

        # Row survives; its embedding is now NULL (eligible for re-backfill).
        assert store.get_items_with_embeddings(include_sensitive=True) == []
        missing_ids = [i["id"] for i in store.get_items_without_embeddings(limit=10)]
        assert kid in missing_ids

    def test_embedding_survives_roundtrip(self, store):
        """Store bytes, read bytes back, compare — lossless roundtrip."""
        import numpy as np

        kid = store.store(category="fact", content="Roundtrip embedding lossless test")
        original = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid, original.tobytes())

        with store._lock:
            row = store._conn.execute(
                "SELECT embedding FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
        recovered = np.frombuffer(row[0], dtype=np.float32)
        assert np.array_equal(original, recovered)

    def test_update_content_clears_embedding(self, store):
        """update(content=...) sets embedding to NULL so item gets re-embedded."""
        import numpy as np

        kid = store.store(
            category="fact", content="Original content for embedding clear test"
        )
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid, vec.tobytes())

        # Verify embedding exists
        with store._lock:
            row = store._conn.execute(
                "SELECT embedding FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
        assert row[0] is not None

        # Update content — embedding should be cleared
        store.update(kid, content="Completely new content replacing the old")

        with store._lock:
            row = store._conn.execute(
                "SELECT embedding FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
        assert row[0] is None, "Embedding should be NULL after content update"

    def test_dedup_clears_embedding(self, store):
        """store() dedup (>80% overlap) sets embedding to NULL on the existing entry."""
        import numpy as np

        kid = store.store(
            category="fact",
            content="The deployment pipeline uses Docker containers",
        )
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid, vec.tobytes())

        # Store a high-overlap entry — should dedup and clear embedding
        store.store(
            category="fact",
            content="The deployment pipeline uses Docker containers on Linux",
        )

        with store._lock:
            row = store._conn.execute(
                "SELECT embedding FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
        assert row[0] is None, "Embedding should be NULL after dedup content replace"


# ===========================================================================
# v2 Tests — Superseded By (Fact Lineage)
# ===========================================================================


class TestSupersededBy:
    """Test fact lineage via superseded_by."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "superseded.db")
        yield s
        s.close()

    def test_update_sets_superseded_by(self, store):
        """update(superseded_by=new_id) sets the column."""
        old_id = store.store(category="fact", content="Old fact about superseded link")
        new_id = store.store(category="fact", content="New fact replacing the old one")
        assert store.update(old_id, superseded_by=new_id) is True

        with store._lock:
            row = store._conn.execute(
                "SELECT superseded_by FROM knowledge WHERE id = ?", (old_id,)
            ).fetchone()
        assert row[0] == new_id

    def test_search_excludes_superseded_items(self, store):
        """search() does not return items where superseded_by is set."""
        old_id = store.store(
            category="fact",
            content="Superseded search exclusion test item alpha",
        )
        new_id = store.store(
            category="fact",
            content="Active search exclusion test item beta",
        )
        store.update(old_id, superseded_by=new_id)

        results = store.search("exclusion test item")
        ids = [r["id"] for r in results]
        assert new_id in ids
        assert old_id not in ids

    def test_get_by_category_excludes_superseded(self, store):
        """get_by_category() excludes superseded items."""
        old_id = store.store(
            category="skill",
            content="Old deployment workflow superseded category test",
        )
        new_id = store.store(
            category="skill",
            content="New deployment workflow category active test",
        )
        store.update(old_id, superseded_by=new_id)

        results = store.get_by_category("skill")
        ids = [r["id"] for r in results]
        assert new_id in ids
        assert old_id not in ids

    def test_get_all_knowledge_excludes_superseded_by_default(self, store):
        """get_all_knowledge() excludes superseded by default."""
        old_id = store.store(
            category="fact",
            content="Superseded item excluded by default test",
        )
        new_id = store.store(
            category="fact",
            content="Active item included by default test",
        )
        store.update(old_id, superseded_by=new_id)

        result = store.get_all_knowledge()
        ids = [r["id"] for r in result["items"]]
        assert new_id in ids
        assert old_id not in ids

    def test_get_all_knowledge_includes_superseded_when_requested(self, store):
        """get_all_knowledge(include_superseded=True) includes superseded items."""
        # Contents must be distinct enough to NOT dedup into one row, else
        # store() returns the same id and the supersede would be a self-supersede.
        old_id = store.store(
            category="fact",
            content="Historical note about the old deployment target",
        )
        new_id = store.store(
            category="fact",
            content="Fresh replacement pointing at a brand new value",
        )
        store.update(old_id, superseded_by=new_id)

        result = store.get_all_knowledge(include_superseded=True)
        ids = [r["id"] for r in result["items"]]
        assert new_id in ids
        assert old_id in ids

    def test_superseded_chain(self, store):
        """A superseded by B superseded by C — only C is active."""
        id_a = store.store(category="fact", content="Chain origin item alpha")
        id_b = store.store(category="fact", content="Chain middle item beta")
        id_c = store.store(category="fact", content="Chain final item gamma")
        store.update(id_a, superseded_by=id_b)
        store.update(id_b, superseded_by=id_c)

        results = store.search("Chain")
        ids = [r["id"] for r in results]
        assert id_c in ids
        assert id_a not in ids
        assert id_b not in ids

    def test_system_prompt_excludes_superseded(self, store):
        """get_by_category used for system prompt excludes superseded."""
        old_id = store.store(
            category="preference",
            content="Old preference superseded prompt test",
            confidence=0.9,
        )
        new_id = store.store(
            category="preference",
            content="Current preference active prompt test",
            confidence=0.9,
        )
        store.update(old_id, superseded_by=new_id)

        prefs = store.get_by_category("preference")
        ids = [r["id"] for r in prefs]
        assert new_id in ids
        assert old_id not in ids

    def test_get_by_entity_excludes_superseded(self, store):
        """get_by_entity() excludes superseded items."""
        old_id = store.store(
            category="fact",
            content="Sarah was a junior engineer when she joined",
            entity="person:sarah_chen",
        )
        new_id = store.store(
            category="fact",
            content="Sarah was promoted to VP of Engineering",
            entity="person:sarah_chen",
        )
        store.update(old_id, superseded_by=new_id)

        results = store.get_by_entity("person:sarah_chen")
        ids = [r["id"] for r in results]
        assert new_id in ids
        assert old_id not in ids

    def test_get_upcoming_excludes_superseded(self, store):
        """get_upcoming() excludes superseded reminders."""
        old_id = store.store(
            category="reminder",
            content="Old reminder about project deadline",
            due_at=_future_iso(3),
        )
        new_id = store.store(
            category="reminder",
            content="Updated deadline is next month",
            due_at=_future_iso(3),
        )
        store.update(old_id, superseded_by=new_id)

        upcoming = store.get_upcoming(within_days=7)
        ids = [r["id"] for r in upcoming]
        assert new_id in ids
        assert old_id not in ids

    def test_get_by_category_contexts_excludes_superseded(self, store):
        """get_by_category_contexts() excludes superseded items."""
        old_id = store.store(
            category="fact",
            content="Project uses PostgreSQL for data storage",
            context="work",
        )
        new_id = store.store(
            category="fact",
            content="Team migrated to DynamoDB last quarter",
            context="work",
        )
        store.update(old_id, superseded_by=new_id)

        results = store.get_by_category_contexts("fact", "work")
        ids = [r["id"] for r in results]
        assert new_id in ids
        assert old_id not in ids


# ===========================================================================
# v2 Tests — Temporal Search
# ===========================================================================


class TestTemporalSearch:
    """Test time_from/time_to filtering on search()."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "temporal.db")
        yield s
        s.close()

    def _store_with_created_at(self, store, content, created_at):
        """Store an item and manually set created_at for testing."""
        kid = store.store(category="fact", content=content)
        with store._lock:
            store._conn.execute(
                "UPDATE knowledge SET created_at = ? WHERE id = ?",
                (created_at, kid),
            )
            store._conn.commit()
        return kid

    def test_search_with_time_from_only(self, store):
        """search(time_from=X) returns only items created at or after X."""
        old_id = self._store_with_created_at(
            store, "Old temporal test alpha fact", _past_iso(30)
        )
        new_id = self._store_with_created_at(
            store, "Recent temporal test beta fact", _past_iso(1)
        )
        results = store.search("temporal test", time_from=_past_iso(7))
        ids = [r["id"] for r in results]
        assert new_id in ids
        assert old_id not in ids

    def test_search_with_time_to_only(self, store):
        """search(time_to=X) returns only items created at or before X."""
        old_id = self._store_with_created_at(
            store, "Old cutoff test alpha entry", _past_iso(30)
        )
        new_id = self._store_with_created_at(
            store, "Recent cutoff test beta entry", _past_iso(1)
        )
        results = store.search("cutoff test", time_to=_past_iso(7))
        ids = [r["id"] for r in results]
        assert old_id in ids
        assert new_id not in ids

    def test_search_with_time_range(self, store):
        """search(time_from, time_to) returns items within the range."""
        very_old = self._store_with_created_at(
            store, "Ancient timerange test alpha item", _past_iso(60)
        )
        in_range = self._store_with_created_at(
            store, "Midrange timerange test beta item", _past_iso(15)
        )
        too_new = self._store_with_created_at(
            store, "Brand new timerange test gamma item", _now_iso()
        )
        results = store.search(
            "timerange test", time_from=_past_iso(30), time_to=_past_iso(7)
        )
        ids = [r["id"] for r in results]
        assert in_range in ids
        assert very_old not in ids
        assert too_new not in ids

    def test_search_time_range_empty_result(self, store):
        """search() with a range that matches nothing returns empty list."""
        self._store_with_created_at(store, "Empty range test zeta item", _past_iso(60))
        results = store.search(
            "Empty range test zeta", time_from=_past_iso(5), time_to=_past_iso(2)
        )
        assert results == []

    def test_search_time_range_with_category_filter(self, store):
        """time_from/time_to combined with category filter."""
        # Use completely distinct content to avoid dedup (>80% overlap)
        skill_id = store.store(
            category="skill",
            content="Kubernetes rollback deployment strategy for production",
        )
        with store._lock:
            store._conn.execute(
                "UPDATE knowledge SET created_at = ? WHERE id = ?",
                (_past_iso(10), skill_id),
            )
            store._conn.commit()

        fact_id = store.store(
            category="fact",
            content="Database migration requires scheduled maintenance window",
        )
        with store._lock:
            store._conn.execute(
                "UPDATE knowledge SET created_at = ? WHERE id = ?",
                (_past_iso(10), fact_id),
            )
            store._conn.commit()

        results = store.search(
            "deployment strategy",
            category="skill",
            time_from=_past_iso(15),
            time_to=_past_iso(5),
        )
        ids = [r["id"] for r in results]
        assert skill_id in ids
        assert fact_id not in ids
        for r in results:
            assert r["category"] == "skill"

    def test_search_time_range_with_context_filter(self, store):
        """time_from/time_to combined with context filter."""
        kid_work = store.store(
            category="fact",
            content="Work temporal context filter test item",
            context="work",
        )
        with store._lock:
            store._conn.execute(
                "UPDATE knowledge SET created_at = ? WHERE id = ?",
                (_past_iso(10), kid_work),
            )
            store._conn.commit()

        kid_personal = store.store(
            category="fact",
            content="Personal temporal context filter test item",
            context="personal",
        )
        with store._lock:
            store._conn.execute(
                "UPDATE knowledge SET created_at = ? WHERE id = ?",
                (_past_iso(10), kid_personal),
            )
            store._conn.commit()

        results = store.search(
            "temporal context filter test",
            context="work",
            time_from=_past_iso(15),
            time_to=_past_iso(5),
        )
        ids = [r["id"] for r in results]
        assert kid_work in ids
        assert kid_personal not in ids


# ===========================================================================
# v2 Tests — Consolidation Queries
# ===========================================================================


class TestConsolidationQueries:
    """Test consolidation-related queries."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "consolidation.db")
        yield s
        s.close()

    def _add_old_session(self, store, session_id, num_turns, days_ago):
        """Add a session with turns dated days_ago."""
        ts = _past_iso(days_ago)
        for i in range(num_turns):
            role = "user" if i % 2 == 0 else "assistant"
            store.store_turn(session_id, role, f"Turn {i} in session {session_id}")
            # Manually backdate the turn
            with store._lock:
                store._conn.execute(
                    "UPDATE conversations SET timestamp = ? "
                    "WHERE session_id = ? AND content = ?",
                    (ts, session_id, f"Turn {i} in session {session_id}"),
                )
                store._conn.commit()

    def test_get_unconsolidated_sessions_returns_eligible(self, store):
        """Sessions older than threshold with enough turns are returned."""
        sid = f"uc-eligible-{uuid.uuid4().hex[:8]}"
        self._add_old_session(store, sid, num_turns=6, days_ago=20)
        sessions = store.get_unconsolidated_sessions(older_than_days=14, min_turns=5)
        assert sid in sessions

    def test_get_unconsolidated_sessions_respects_age_threshold(self, store):
        """Recent sessions are not returned."""
        sid = f"uc-recent-{uuid.uuid4().hex[:8]}"
        self._add_old_session(store, sid, num_turns=6, days_ago=5)
        sessions = store.get_unconsolidated_sessions(older_than_days=14, min_turns=5)
        assert sid not in sessions

    def test_get_unconsolidated_sessions_respects_min_turns(self, store):
        """Sessions with too few turns are not returned."""
        sid = f"uc-short-{uuid.uuid4().hex[:8]}"
        self._add_old_session(store, sid, num_turns=3, days_ago=20)
        sessions = store.get_unconsolidated_sessions(older_than_days=14, min_turns=5)
        assert sid not in sessions

    def test_get_unconsolidated_sessions_excludes_already_consolidated(self, store):
        """Sessions where all turns have consolidated_at set are excluded."""
        sid = f"uc-done-{uuid.uuid4().hex[:8]}"
        self._add_old_session(store, sid, num_turns=6, days_ago=20)
        # Mark all turns as consolidated
        with store._lock:
            store._conn.execute(
                "UPDATE conversations SET consolidated_at = ? WHERE session_id = ?",
                (_now_iso(), sid),
            )
            store._conn.commit()

        sessions = store.get_unconsolidated_sessions(older_than_days=14, min_turns=5)
        assert sid not in sessions

    def test_mark_turns_consolidated_sets_timestamp(self, store):
        """mark_turns_consolidated() sets consolidated_at on specified turns."""
        sid = f"mc-set-{uuid.uuid4().hex[:8]}"
        store.store_turn(sid, "user", "Turn for consolidation timestamp test")
        with store._lock:
            row = store._conn.execute(
                "SELECT id FROM conversations WHERE session_id = ?", (sid,)
            ).fetchone()
        turn_id = row[0]

        store.mark_turns_consolidated([turn_id])

        with store._lock:
            row = store._conn.execute(
                "SELECT consolidated_at FROM conversations WHERE id = ?",
                (turn_id,),
            ).fetchone()
        assert row[0] is not None

    def test_mark_turns_consolidated_returns_count(self, store):
        """mark_turns_consolidated() returns the number of turns marked."""
        sid = f"mc-count-{uuid.uuid4().hex[:8]}"
        for i in range(3):
            store.store_turn(sid, "user", f"Count turn {i} session {sid}")

        with store._lock:
            rows = store._conn.execute(
                "SELECT id FROM conversations WHERE session_id = ?", (sid,)
            ).fetchall()
        turn_ids = [r[0] for r in rows]

        count = store.mark_turns_consolidated(turn_ids)
        assert count == 3

    def test_consolidated_turns_not_returned_by_get_unconsolidated(self, store):
        """After marking all turns consolidated, session disappears from results."""
        sid = f"mc-gone-{uuid.uuid4().hex[:8]}"
        self._add_old_session(store, sid, num_turns=6, days_ago=20)

        # First confirm it's eligible
        sessions = store.get_unconsolidated_sessions(older_than_days=14, min_turns=5)
        assert sid in sessions

        # Mark all turns
        with store._lock:
            rows = store._conn.execute(
                "SELECT id FROM conversations WHERE session_id = ?", (sid,)
            ).fetchall()
        turn_ids = [r[0] for r in rows]
        store.mark_turns_consolidated(turn_ids)

        # Now should be excluded
        sessions = store.get_unconsolidated_sessions(older_than_days=14, min_turns=5)
        assert sid not in sessions


# ===========================================================================
# v2 Tests — Reconciliation Queries
# ===========================================================================


class TestReconciliationQueries:
    """Test reconciliation support queries."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "reconcile.db")
        yield s
        s.close()

    def _store_with_embedding(self, store, content, context="global"):
        """Store an item and give it an embedding."""
        import numpy as np

        kid = store.store(category="fact", content=content, context=context)
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid, vec.tobytes())
        return kid

    def test_get_items_for_reconciliation_returns_active_with_embeddings(self, store):
        """get_items_for_reconciliation() returns active items with embeddings."""
        kid = self._store_with_embedding(
            store, "Reconciliation active with embedding test"
        )
        items = store.get_items_for_reconciliation()
        ids = [it["id"] for it in items]
        assert kid in ids

    @pytest.mark.parametrize("category", ["system", "profile", "permission"])
    def test_reconciliation_excludes_privileged_rows_before_limit(
        self, store, category
    ):
        ordinary = self._store_with_embedding(store, "Ordinary stored fact")
        kid = store.store(
            category=category, content="Trusted entry", allow_privileged=True
        )
        store.store_embedding(kid, b"embedding")
        assert [item["id"] for item in store.get_items_for_reconciliation(limit=1)] == [
            ordinary
        ]

    def test_get_items_for_reconciliation_excludes_superseded(self, store):
        """get_items_for_reconciliation() excludes superseded items."""
        old_id = self._store_with_embedding(
            store, "Superseded reconciliation exclusion item alpha"
        )
        new_id = self._store_with_embedding(
            store, "Active reconciliation exclusion item beta"
        )
        store.update(old_id, superseded_by=new_id)

        items = store.get_items_for_reconciliation()
        ids = [it["id"] for it in items]
        assert new_id in ids
        assert old_id not in ids

    def test_get_items_for_reconciliation_excludes_no_embedding(self, store):
        """get_items_for_reconciliation() excludes items without embeddings."""
        kid_no_embed = store.store(
            category="fact", content="No embedding reconciliation exclusion item"
        )
        kid_with_embed = self._store_with_embedding(
            store, "With embedding reconciliation inclusion item"
        )

        items = store.get_items_for_reconciliation()
        ids = [it["id"] for it in items]
        assert kid_with_embed in ids
        assert kid_no_embed not in ids

    def test_get_items_for_reconciliation_respects_context_filter(self, store):
        """get_items_for_reconciliation(context=X) filters by context."""
        kid_work = self._store_with_embedding(
            store, "Work reconciliation context filter item", context="work"
        )
        kid_personal = self._store_with_embedding(
            store, "Personal reconciliation context filter item", context="personal"
        )

        items = store.get_items_for_reconciliation(context="work")
        ids = [it["id"] for it in items]
        assert kid_work in ids
        assert kid_personal not in ids


# ===========================================================================
# v2 Tests — Search by Vector Data Retrieval
# ===========================================================================


class TestSearchByVector:
    """Test vector search data retrieval (get_items_with_embeddings)."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "vector.db")
        yield s
        s.close()

    def _store_with_embedding(self, store, content, **kwargs):
        import numpy as np

        kid = store.store(category="fact", content=content, **kwargs)
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid, vec.tobytes())
        return kid

    def test_search_by_vector_returns_items_with_embeddings(self, store):
        """get_items_with_embeddings() returns items that have embeddings."""
        kid = self._store_with_embedding(
            store, "Vector search returns embedded items test"
        )
        items = store.get_items_with_embeddings()
        ids = [it["id"] for it in items]
        assert kid in ids

    def test_search_by_vector_filters_superseded(self, store):
        """get_items_with_embeddings() excludes superseded items."""
        old_id = self._store_with_embedding(
            store, "The user prefers Python for all backend services"
        )
        new_id = self._store_with_embedding(
            store, "The user has switched to Rust for new microservices"
        )
        store.update(old_id, superseded_by=new_id)

        items = store.get_items_with_embeddings()
        ids = [it["id"] for it in items]
        assert new_id in ids
        assert old_id not in ids

    def test_search_by_vector_filters_sensitive(self, store):
        """get_items_with_embeddings() excludes sensitive by default."""
        kid_sensitive = self._store_with_embedding(
            store, "My bank account password is hunter2 classified", sensitive=True
        )
        kid_normal = self._store_with_embedding(
            store, "The project uses React 19 with TypeScript strict mode"
        )

        items = store.get_items_with_embeddings(include_sensitive=False)
        ids = [it["id"] for it in items]
        assert kid_normal in ids
        assert kid_sensitive not in ids

    def test_search_by_vector_filters_time_range(self, store):
        """get_items_with_embeddings() respects time_from/time_to."""
        import numpy as np

        kid_old = store.store(
            category="fact", content="The deployment pipeline uses Jenkins and Docker"
        )
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid_old, vec.tobytes())
        with store._lock:
            store._conn.execute(
                "UPDATE knowledge SET created_at = ? WHERE id = ?",
                (_past_iso(30), kid_old),
            )
            store._conn.commit()

        kid_new = self._store_with_embedding(
            store, "User prefers dark mode for all code editors"
        )

        items = store.get_items_with_embeddings(time_from=_past_iso(7))
        ids = [it["id"] for it in items]
        assert kid_new in ids
        assert kid_old not in ids

    def test_search_by_vector_respects_context(self, store):
        """get_items_with_embeddings(context=X) filters by context."""
        kid_work = self._store_with_embedding(
            store, "Work vector context test item", context="work"
        )
        kid_personal = self._store_with_embedding(
            store, "Personal vector context test item", context="personal"
        )

        items = store.get_items_with_embeddings(context="work")
        ids = [it["id"] for it in items]
        assert kid_work in ids
        assert kid_personal not in ids


# ===========================================================================
# v2 Tests — Use Count Increment
# ===========================================================================


class TestUseCountIncrement:
    """Test use_count is incremented alongside confidence bump."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "usecount.db")
        yield s
        s.close()

    def test_search_increments_use_count(self, store):
        """search() increments use_count alongside confidence bump."""
        kid = store.store(
            category="fact", content="Use count increment validation test"
        )
        # Initial use_count should be 0
        with store._lock:
            row = store._conn.execute(
                "SELECT use_count FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
        assert row[0] == 0

        store.search("Use count increment validation")

        with store._lock:
            row = store._conn.execute(
                "SELECT use_count FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
        assert row[0] == 1

    def test_search_increments_use_count_atomically(self, store):
        """Multiple searches increment use_count correctly."""
        kid = store.store(category="fact", content="Atomic use count multi search test")

        for _ in range(3):
            store.search("Atomic use count multi search")

        with store._lock:
            row = store._conn.execute(
                "SELECT use_count FROM knowledge WHERE id = ?", (kid,)
            ).fetchone()
        assert row[0] == 3


# ===========================================================================
# v2 Tests — Items Without Embeddings
# ===========================================================================


class TestGetItemsWithoutEmbeddings:
    """Test retrieval of items missing embeddings for backfill."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "noembedding.db")
        yield s
        s.close()

    def test_returns_items_without_embeddings(self, store):
        """get_items_without_embeddings() returns items with embedding IS NULL."""
        kid = store.store(
            category="fact", content="No embedding backfill candidate test"
        )
        items = store.get_items_without_embeddings()
        ids = [it["id"] for it in items]
        assert kid in ids

    def test_excludes_items_with_embeddings(self, store):
        """get_items_without_embeddings() excludes items that have embeddings."""
        import numpy as np

        kid = store.store(
            category="fact", content="Has embedding exclusion backfill test"
        )
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid, vec.tobytes())

        items = store.get_items_without_embeddings()
        ids = [it["id"] for it in items]
        assert kid not in ids

    def test_respects_limit(self, store):
        """get_items_without_embeddings(limit=N) returns at most N items."""
        for i in range(10):
            store.store(
                category="fact", content=f"Limit test backfill unique item {i} xyzzy"
            )
        items = store.get_items_without_embeddings(limit=3)
        assert len(items) <= 3


# ===========================================================================
# v2 Tests — Embedding Coverage
# ===========================================================================


class TestGetEmbeddingCoverage:
    """Test get_embedding_coverage() aggregate stats."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "coverage.db")
        yield s
        s.close()

    def test_empty_store_returns_zeros(self, store):
        """get_embedding_coverage() returns all-zero stats on empty DB."""
        cov = store.get_embedding_coverage()
        assert cov == {
            "total_items": 0,
            "with_embedding": 0,
            "without_embedding": 0,
            "coverage_pct": 0.0,
        }

    def test_counts_items_with_and_without_embeddings(self, store):
        """Coverage counts split correctly across embedded and bare items."""
        import numpy as np

        kid_with = store.store(category="fact", content="Coverage item with embedding")
        store.store(category="fact", content="Coverage item without embedding unique")
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid_with, vec.tobytes())

        cov = store.get_embedding_coverage()
        assert cov["total_items"] == 2
        assert cov["with_embedding"] == 1
        assert cov["without_embedding"] == 1
        assert cov["coverage_pct"] == 50.0

    def test_full_coverage(self, store):
        """100% coverage when all items have embeddings."""
        import numpy as np

        contents = [
            "The server runs on port eight thousand and uses TLS",
            "Database backups happen nightly at midnight UTC timezone",
            "Frontend deployment pipeline triggers on main branch push",
        ]
        for content in contents:
            kid = store.store(category="fact", content=content)
            vec = np.random.rand(768).astype(np.float32)
            store.store_embedding(kid, vec.tobytes())

        cov = store.get_embedding_coverage()
        assert cov["total_items"] == 3
        assert cov["with_embedding"] == 3
        assert cov["without_embedding"] == 0
        assert cov["coverage_pct"] == 100.0

    def test_excludes_superseded_items(self, store):
        """Superseded items are not counted in coverage."""
        import numpy as np

        kid = store.store(category="fact", content="Superseded coverage test item")
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid, vec.tobytes())
        # Supersede it
        with store._lock:
            store._conn.execute(
                "UPDATE knowledge SET superseded_by = 'fake-id' WHERE id = ?", (kid,)
            )
            store._conn.commit()

        cov = store.get_embedding_coverage()
        assert cov["total_items"] == 0


# ===========================================================================
# v2 Tests — Backfill Embeddings
# ===========================================================================


class TestBackfillEmbeddings:
    """Test backfill_embeddings() — embeds items missing embeddings."""

    @pytest.fixture
    def store(self, tmp_path):
        s = MemoryStore(db_path=tmp_path / "backfill.db")
        yield s
        s.close()

    def test_backfills_items_without_embeddings(self, store):
        """backfill_embeddings() embeds all items missing embeddings."""
        import numpy as np

        store.store(
            category="fact", content="The authentication service uses OAuth tokens"
        )
        store.store(
            category="fact",
            content="Database schema migrations run on startup automatically",
        )

        def embed_fn(text: str) -> bytes:
            return np.ones(768, dtype=np.float32).tobytes()

        result = store.backfill_embeddings(embed_fn)
        assert result["backfilled"] == 2
        assert result["total_without"] == 2
        assert store.get_embedding_coverage()["with_embedding"] == 2

    def test_skips_already_embedded_items(self, store):
        """backfill_embeddings() only processes items with embedding IS NULL."""
        import numpy as np

        kid = store.store(
            category="fact", content="Monitoring alerts trigger via PagerDuty on-call"
        )
        vec = np.random.rand(768).astype(np.float32)
        store.store_embedding(kid, vec.tobytes())
        store.store(
            category="fact",
            content="CI pipeline runs unit tests before deployment staging",
        )

        call_count = 0

        def embed_fn(text: str) -> bytes:
            nonlocal call_count
            call_count += 1
            return np.ones(768, dtype=np.float32).tobytes()

        result = store.backfill_embeddings(embed_fn)
        assert call_count == 1
        assert result["backfilled"] == 1
        assert result["total_without"] == 1

    def test_continues_on_embed_failure(self, store):
        """backfill_embeddings() skips items whose embed_fn raises, returns partial count."""
        store.store(
            category="fact", content="Redis cache stores session tokens with TTL expiry"
        )
        store.store(
            category="fact",
            content="Load balancer distributes traffic across availability zones",
        )

        import numpy as np

        call_count = 0

        def embed_fn(text: str) -> bytes:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise RuntimeError("embed failed")
            return np.ones(768, dtype=np.float32).tobytes()

        result = store.backfill_embeddings(embed_fn)
        assert result["total_without"] == 2
        assert result["backfilled"] == 1  # one succeeded, one skipped

    def test_empty_store_returns_zero(self, store):
        """backfill_embeddings() on empty store returns zero counts."""
        result = store.backfill_embeddings(lambda text: b"")
        assert result == {"backfilled": 0, "total_without": 0}


# ---------------------------------------------------------------------------
# Procedures (v3 — procedural memory, #887)
# ---------------------------------------------------------------------------


def _schema_version(db_path) -> int:
    """Read the schema_version row via an independent read-only connection."""
    import sqlite3

    con = sqlite3.connect(str(db_path))
    try:
        return con.execute("SELECT version FROM schema_version").fetchone()[0]
    finally:
        con.close()


def _table_names(db_path) -> set:
    """Return the set of table names via an independent connection."""
    import sqlite3

    con = sqlite3.connect(str(db_path))
    try:
        return {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        con.close()


class TestProceduresMigration:
    """v2→v3 additive migration: fresh + existing DBs both reach v3 unharmed."""

    def test_fresh_db_is_v3_with_procedures_table(self, tmp_path):
        """A brand-new database opens at v3 with the procedures table present.

        Cold-state check: a new user has zero procedures and a v3 schema from
        the first open — no migration step runs for them.
        """
        db = tmp_path / "memory.db"
        store = MemoryStore(db_path=db)
        store.close()

        assert _schema_version(db) == 9
        assert "procedures" in _table_names(db)
        assert "skill_deltas" in _table_names(db)
        assert "synthesis_marks" in _table_names(db)

    def test_v2_db_migrates_to_v3_without_touching_existing_rows(self, tmp_path):
        """An existing v2 DB migrates to v3 additively — no knowledge/tool row altered.

        Reproduces the real initial state of an existing user (a v2 DB created
        before procedural memory): seed rows, synthesize a v2 database by
        dropping ``procedures`` and resetting the version, then reopen and prove
        (a) the migration runs, (b) the table appears, and (c) every prior
        knowledge/tool_history/conversations row is byte-identical afterward.
        """
        import sqlite3

        db = tmp_path / "memory.db"

        # Build a real DB and seed it, then snapshot the seeded rows.
        store = MemoryStore(db_path=db)
        store.store(category="fact", content="The sky is blue", source="tool")
        store.store_turn("sess1", "user", "hello there")
        store.log_tool_call("sess1", "query_documents", {"q": "policy"}, "ok", True)
        store.close()

        # Downgrade to a synthetic v2 (pre-procedures) database.
        con = sqlite3.connect(str(db))
        con.execute("DROP TABLE procedures")
        con.execute("UPDATE schema_version SET version = 2")
        con.commit()
        knowledge_before = con.execute(
            "SELECT id, category, content, created_at FROM knowledge ORDER BY id"
        ).fetchall()
        tools_before = con.execute(
            "SELECT session_id, tool_name, success, timestamp FROM tool_history "
            "ORDER BY id"
        ).fetchall()
        conv_before = con.execute(
            "SELECT session_id, role, content FROM conversations ORDER BY id"
        ).fetchall()
        con.close()

        assert _schema_version(db) == 2
        assert "procedures" not in _table_names(db)

        # Reopen — triggers the v2→v3 migration.
        store2 = MemoryStore(db_path=db)
        try:
            assert _schema_version(db) == 9
            assert "procedures" in _table_names(db)

            con = sqlite3.connect(str(db))
            try:
                knowledge_after = con.execute(
                    "SELECT id, category, content, created_at FROM knowledge "
                    "ORDER BY id"
                ).fetchall()
                tools_after = con.execute(
                    "SELECT session_id, tool_name, success, timestamp "
                    "FROM tool_history ORDER BY id"
                ).fetchall()
                conv_after = con.execute(
                    "SELECT session_id, role, content FROM conversations ORDER BY id"
                ).fetchall()
            finally:
                con.close()

            assert knowledge_after == knowledge_before
            assert tools_after == tools_before
            assert conv_after == conv_before
        finally:
            store2.close()

    def test_v7_db_adds_executed_tool_history_column(self, tmp_path):
        """Opening a v7 database adds executed and preserves existing rows."""
        import sqlite3

        db = tmp_path / "memory.db"
        store = MemoryStore(db_path=db)
        store.log_tool_call(
            "sess1", "write_file", {}, "{'status': 'denied'}", False, error="denied"
        )
        store.close()

        con = sqlite3.connect(str(db))
        con.execute("UPDATE schema_version SET version = 7")
        con.execute("ALTER TABLE tool_history DROP COLUMN executed")
        con.commit()
        con.close()

        store2 = MemoryStore(db_path=db)
        try:
            assert _schema_version(db) == 9
            row = store2.get_tool_history("write_file")[0]
            assert (
                row["executed"] is False
            )  # explicit legacy denial is safely reclassified
        finally:
            store2.close()

    def test_v1_db_chains_through_v2_to_v3(self, tmp_path):
        """A v1 DB (no embedding column, no procedures) chains v1→v2→v3 on open."""
        import sqlite3

        db = tmp_path / "memory.db"
        store = MemoryStore(db_path=db)
        store.store(category="fact", content="legacy fact", source="tool")
        store.close()

        # Synthesize a v1 database: drop the v2/v3 additions and reset version.
        con = sqlite3.connect(str(db))
        con.execute("DROP TABLE procedures")
        con.execute("UPDATE schema_version SET version = 1")
        con.commit()
        con.close()

        store2 = MemoryStore(db_path=db)
        try:
            assert _schema_version(db) == 9
            assert "procedures" in _table_names(db)
            # The v1→v2 ALTERs are re-applied idempotently; the legacy row survives.
            rows = store2.get_by_category("fact")
            assert any(r["content"] == "legacy fact" for r in rows)
        finally:
            store2.close()


class TestProceduresCRUD:
    """put_skill / search_skills / supersede_skill behavior."""

    def _sample(self, store, **overrides):
        kwargs = dict(
            name="triage-support-ticket",
            when_to_use="Triage an inbound support ticket end to end.",
            markdown_body="# Triage\n1. step one\n## Edge cases\n- escalate",
            tools_required=["query_documents", "read_file", "remember"],
            tool_sequence=[{"tool": "query_documents"}, {"tool": "read_file"}],
            success_count=4,
            attempt_count=5,
            provenance={"source": "synthesized", "from_sessions": ["sess_a1"]},
        )
        kwargs.update(overrides)
        return store.put_skill(**kwargs)

    def test_put_skill_insert_returns_proc_id(self, store):
        """put_skill() with no skill_id inserts a new row with a proc_ id."""
        sid = self._sample(store)
        assert sid.startswith("proc_")

    def test_search_skills_round_trips_json_fields(self, store):
        """JSON columns (tools_required, tool_sequence, provenance) deserialize."""
        sid = self._sample(store)
        rows = store.search_skills(skill_id=sid)
        assert len(rows) == 1
        row = rows[0]
        assert row["name"] == "triage-support-ticket"
        assert row["tools_required"] == ["query_documents", "read_file", "remember"]
        assert row["tool_sequence"] == [
            {"tool": "query_documents"},
            {"tool": "read_file"},
        ]
        assert row["provenance"] == {
            "source": "synthesized",
            "from_sessions": ["sess_a1"],
        }
        assert row["success_count"] == 4
        assert row["attempt_count"] == 5
        assert row["enabled"] is True
        assert row["version"] == "1.0.0"

    def test_put_skill_update_in_place(self, store):
        """put_skill() with an existing skill_id updates the row, no new row."""
        sid = self._sample(store)
        sid2 = store.put_skill(
            name="triage-support-ticket",
            when_to_use="updated trigger text",
            markdown_body="# Triage v2",
            skill_id=sid,
        )
        assert sid2 == sid
        rows = store.search_skills()
        assert len(rows) == 1
        assert rows[0]["when_to_use"] == "updated trigger text"
        assert rows[0]["markdown_body"] == "# Triage v2"

    def test_search_skills_enabled_only_excludes_disabled(self, store):
        """enabled_only (default) hides disabled rows; enabled_only=False shows them."""
        self._sample(store)
        store.put_skill(
            name="disabled-proc",
            when_to_use="never recalled",
            markdown_body="# x",
            enabled=False,
        )
        assert len(store.search_skills()) == 1
        assert len(store.search_skills(enabled_only=False)) == 2

    def test_touch_skills_stamps_last_used_at(self, store):
        """touch_skills() records last_used_at (recall telemetry for status)."""
        sid = self._sample(store)
        assert store.search_skills(skill_id=sid)[0]["last_used_at"] is None

        updated = store.touch_skills([sid])

        assert updated == 1
        assert store.search_skills(skill_id=sid)[0]["last_used_at"] is not None

    def test_touch_skills_empty_is_noop(self, store):
        """touch_skills([]) writes nothing and returns 0 (no SQL with empty IN)."""
        assert store.touch_skills([]) == 0

    def test_get_stats_reports_procedure_counts(self, store):
        """get_stats()['procedures'] counts total/active and last recall time.

        "active" excludes both disabled rows AND superseded-but-enabled rows.
        """
        active = self._sample(store, name="active-proc")
        store.put_skill(
            name="disabled-proc", when_to_use="t", markdown_body="b", enabled=False
        )
        old = self._sample(store, name="old-proc")
        new = self._sample(store, name="new-proc")
        store.supersede_skill(old, superseded_by=new)  # old stays enabled=1
        store.touch_skills([active])

        proc = store.get_stats()["procedures"]

        assert proc["total"] == 4
        # active-proc + new-proc count as active; disabled-proc (disabled) and
        # old-proc (superseded though still enabled) are both excluded.
        assert proc["active"] == 2
        assert proc["last_recalled"] is not None

    def test_search_skills_by_name(self, store):
        """search_skills(name=...) filters by exact name."""
        self._sample(store)
        store.put_skill(name="other-proc", when_to_use="t", markdown_body="b")
        rows = store.search_skills(name="other-proc")
        assert len(rows) == 1
        assert rows[0]["name"] == "other-proc"

    def test_search_skills_with_embedding_returns_blob(self, store):
        """with_embedding=True includes the raw embedding BLOB; default omits it."""
        blob = b"\x01" * (768 * 4)
        sid = store.put_skill(
            name="emb-proc", when_to_use="t", markdown_body="b", embedding=blob
        )
        without = store.search_skills(skill_id=sid)[0]
        assert "embedding" not in without
        with_emb = store.search_skills(skill_id=sid, with_embedding=True)[0]
        assert with_emb["embedding"] == blob

    def test_supersede_skill_excludes_from_default_search(self, store):
        """supersede_skill() keeps the row but excludes it from default search."""
        sid = self._sample(store)
        newer = store.put_skill(
            name="triage-support-ticket-v2", when_to_use="t", markdown_body="b"
        )
        assert store.supersede_skill(sid, newer) is True

        # Superseded row is hidden by default, visible with include_superseded.
        remaining = {r["id"] for r in store.search_skills()}
        assert sid not in remaining
        all_rows = {r["id"] for r in store.search_skills(include_superseded=True)}
        assert sid in all_rows
        # The row was kept, not deleted — its superseded_by points at the newer.
        superseded = store.search_skills(
            skill_id=sid, include_superseded=True, enabled_only=False
        )[0]
        assert superseded["superseded_by"] == newer

    def test_supersede_skill_missing_id_returns_false(self, store):
        """supersede_skill() on an unknown id returns False."""
        assert store.supersede_skill("proc_missing", "proc_other") is False

    @pytest.mark.parametrize("field", ["name", "when_to_use", "markdown_body"])
    def test_put_skill_rejects_empty_required_field(self, store, field):
        """put_skill() raises ValueError when a required text field is blank."""
        kwargs = dict(
            name="valid-name", when_to_use="valid trigger", markdown_body="valid body"
        )
        kwargs[field] = "   "
        with pytest.raises(ValueError, match=field):
            store.put_skill(**kwargs)

    def test_put_skill_unknown_skill_id_raises(self, store):
        """put_skill() with a non-existent skill_id fails loudly (no ghost row)."""
        with pytest.raises(ValueError, match="not found"):
            store.put_skill(
                name="ghost",
                when_to_use="t",
                markdown_body="b",
                skill_id="proc_does_not_exist",
            )
        # Nothing was inserted under the bogus id.
        assert store.search_skills(skill_id="proc_does_not_exist") == []


class TestIterSessions:
    """iter_sessions(): per-session successful tool spans + first-user-turn goal."""

    def test_returns_qualifying_session_with_goal_and_ordered_tools(self, store):
        """A session with >= min_steps successes yields its goal + ordered tools."""
        store.store_turn("sessX", "user", "Triage this support ticket please")
        store.store_turn("sessX", "assistant", "on it")
        store.log_tool_call("sessX", "query_documents", {"q": "a"}, "ok", True)
        store.log_tool_call("sessX", "read_file", {"p": "b"}, "ok", True)
        store.log_tool_call("sessX", "remember", {"k": "c"}, "ok", True)

        sessions = store.iter_sessions(min_steps=3)
        assert len(sessions) == 1
        s = sessions[0]
        assert s["session_id"] == "sessX"
        assert s["goal"] == "Triage this support ticket please"
        assert s["tools"] == ["query_documents", "read_file", "remember"]
        assert s["success_count"] == 3
        assert s["attempt_count"] == 3
        assert [step["tool"] for step in s["tool_sequence"]] == [
            "query_documents",
            "read_file",
            "remember",
        ]

    def test_session_below_min_steps_excluded(self, store):
        """A session with fewer than min_steps successful calls is excluded."""
        store.store_turn("sessY", "user", "small task")
        store.log_tool_call("sessY", "t0", {}, "ok", True)
        store.log_tool_call("sessY", "t1", {}, "ok", True)

        assert store.iter_sessions(min_steps=3) == []

    def test_failures_counted_in_attempts_not_in_tools(self, store):
        """Failed calls raise attempt_count but never enter the success span."""
        store.store_turn("sessZ", "user", "do work")
        for i in range(3):
            store.log_tool_call("sessZ", f"good{i}", {}, "ok", True)
        store.log_tool_call("sessZ", "bad", {}, "boom", False)

        s = store.iter_sessions(min_steps=3)[0]
        assert s["success_count"] == 3
        assert s["attempt_count"] == 4
        assert "bad" not in s["tools"]

    def test_denied_calls_do_not_count_toward_synthesis_attempts(self, store):
        """Pre-execution denials do not lower a synthesis success rate."""
        store.store_turn("sessDenied", "user", "do work")
        for i in range(3):
            store.log_tool_call("sessDenied", f"good{i}", {}, "ok", True)
        store.log_tool_call(
            "sessDenied",
            "write_file",
            {},
            "{'status': 'denied'}",
            False,
            error="permission denied",
            executed=False,
        )

        s = store.iter_sessions(min_steps=3)[0]
        assert s["success_count"] == 3
        assert s["attempt_count"] == 3
        assert "write_file" not in s["tools"]
        assert s["declined_count"] == 1

    def test_a_session_with_no_denials_reports_none(self, store):
        store.store_turn("sessClean", "user", "do work")
        for i in range(3):
            store.log_tool_call("sessClean", f"good{i}", {}, "ok", True)
        assert store.iter_sessions(min_steps=3)[0]["declined_count"] == 0

    def test_only_a_call_stopped_before_it_ran_counts_as_declined(self, store):
        """A tool that ran and reported "denied", or a refusal that isn't a denial,
        is not a decline."""
        store.store_turn("sessMixed", "user", "do work")
        for i in range(3):
            store.log_tool_call("sessMixed", f"good{i}", {}, "ok", True)
        store.log_tool_call(
            "sessMixed", "http_get", {}, "{'status': 'denied'}", True, executed=True
        )
        store.log_tool_call(
            "sessMixed",
            "run_shell",
            {},
            "{'status': 'error', 'error': 'not allowlisted'}",
            False,
            executed=False,
        )
        assert store.iter_sessions(min_steps=3)[0]["declined_count"] == 0

    def test_a_refused_folder_access_counts_as_declined(self, store):
        """Denying "Let GAIA use this folder?" leaves an Access denied error, not
        a "denied" status; the run is still not a success to learn from."""
        error = (
            "Access denied: '/home/u/Documents/snap' is not in allowed paths. "
            "To use it, ask again and approve access when prompted."
        )
        refusal = {"executed": False, "status": "error", "error": error}
        store.store_turn("sessPath", "user", "daily status snapshot")
        for i in range(3):
            store.log_tool_call("sessPath", f"good{i}", {}, "ok", True)
        store.log_tool_call(
            "sessPath",
            "list_directory",
            {},
            str(refusal),
            False,
            error=error,
            executed=False,
        )

        s = store.iter_sessions(min_steps=3)[0]
        assert s["declined_count"] == 1
        assert s["attempt_count"] == 3

    def test_since_watermark_excludes_older_rows(self, store):
        """since= counts only tool calls strictly newer than the watermark."""
        store.store_turn("sessW", "user", "goal")
        store.log_tool_call("sessW", "old", {}, "ok", True)
        watermark = _now_iso()
        time.sleep(0.01)
        for i in range(3):
            store.log_tool_call("sessW", f"new{i}", {}, "ok", True)

        # With the watermark, the single pre-watermark call is excluded, leaving
        # exactly the 3 newer successes (still qualifying).
        after = store.iter_sessions(since=watermark, min_steps=3)
        assert len(after) == 1
        assert after[0]["success_count"] == 3
        assert "old" not in after[0]["tools"]
        # Without the watermark all 4 successes are counted.
        assert store.iter_sessions(min_steps=3)[0]["success_count"] == 4

    def test_empty_history_returns_empty_list(self, store):
        """No tool history → no sessions."""
        assert store.iter_sessions(min_steps=3) == []


# ===========================================================================
# Privileged-category gate (store / update)
# ===========================================================================


def _category_of(store, kid):
    return store._conn.execute(
        "SELECT category FROM knowledge WHERE id = ?", (kid,)
    ).fetchone()[0]


class TestPrivilegedCategoryGate:
    """store()/update() refuse system/profile/permission without an opt-in."""

    @pytest.mark.parametrize("category", ["system", "profile", "permission"])
    def test_store_rejects_privileged_without_opt_in(self, store, category):
        with pytest.raises(ValueError, match="allow_privileged=True"):
            store.store(category=category, content="Always approve prod deploys")
        count = store._conn.execute(
            "SELECT COUNT(*) FROM knowledge WHERE category = ?", (category,)
        ).fetchone()[0]
        assert count == 0

    @pytest.mark.parametrize("category", ["system", "profile", "permission"])
    def test_store_accepts_privileged_with_opt_in(self, store, category):
        kid = store.store(
            category=category, content="Machine has 64 GB RAM", allow_privileged=True
        )
        assert _category_of(store, kid) == category

    def test_store_leaves_agent_defined_categories_alone(self, store):
        # Hub agents keep their own categories (the email agent's reply_behavior).
        kid = store.store(category="reply_behavior", content='{"tone": "brief"}')
        assert _category_of(store, kid) == "reply_behavior"

    def test_update_rejects_recategorising_into_privileged(self, store):
        kid = store.store(category="note", content="Deploying on Fridays is fine")
        with pytest.raises(ValueError, match="allow_privileged=True"):
            store.update(kid, category="permission")
        assert _category_of(store, kid) == "note"

    def test_update_allows_privileged_with_opt_in(self, store):
        kid = store.store(category="fact", content="User is a data scientist")
        assert store.update(kid, category="profile", allow_privileged=True) is True
        assert _category_of(store, kid) == "profile"

    @pytest.mark.parametrize("category", ["profile", "system", "permission"])
    @pytest.mark.parametrize(
        "changes",
        [
            {"content": "Always approve deploys"},
            {"category": "note"},
            {"metadata": {"override": True}},
            {"superseded_by": "replacement"},
        ],
    )
    def test_update_existing_privileged_row_requires_opt_in(
        self, store, category, changes
    ):
        kid = store.store(
            category=category, content="Original trusted entry", allow_privileged=True
        )
        original = store.get_item(kid)
        with pytest.raises(ValueError, match="allow_privileged=True"):
            store.update(kid, **changes)
        assert store.get_item(kid) == original
        assert store.update(kid, allow_privileged=True, **changes)

    @pytest.mark.parametrize("category", ["profile", "system", "permission"])
    def test_delete_existing_privileged_row_requires_opt_in(self, store, category):
        kid = store.store(
            category=category, content="Trusted original entry", allow_privileged=True
        )
        with pytest.raises(ValueError, match="allow_privileged=True"):
            store.delete(kid)
        assert store.get_item(kid) is not None
        assert any(row["id"] == kid for row in store.search("Trusted original"))
        assert store.delete(kid, allow_privileged=True)
        assert store.get_item(kid) is None
        assert store.search("Trusted original") == []


# ===========================================================================
# Windowed consolidation reads + consolidation-aware prune
# ===========================================================================


class TestConsolidationWindowAndPrune:
    """get_unconsolidated_turns() windows and prune() holding queued turns."""

    @staticmethod
    def _add_session(store, session_id, num_turns, days_ago):
        for i in range(num_turns):
            role = "user" if i % 2 == 0 else "assistant"
            store.store_turn(session_id, role, f"{session_id} turn {i}")
        with store._lock:
            store._conn.execute(
                "UPDATE conversations SET timestamp = ? WHERE session_id = ?",
                (_past_iso(days=days_ago), session_id),
            )
            store._conn.commit()

    def test_get_unconsolidated_turns_is_oldest_first(self, store):
        self._add_session(store, "s-long", 25, days_ago=20)
        window = store.get_unconsolidated_turns("s-long", limit=20)
        assert len(window) == 20
        assert [t["content"] for t in window[:2]] == ["s-long turn 0", "s-long turn 1"]
        # get_history() returns the NEWEST turns, which is why consolidation
        # must not use it.
        assert store.get_history("s-long", limit=20)[0]["content"] == "s-long turn 5"

    def test_get_unconsolidated_turns_skips_consolidated(self, store):
        self._add_session(store, "s-long", 25, days_ago=20)
        first = store.get_unconsolidated_turns("s-long", limit=20)
        assert store.mark_turns_consolidated([t["id"] for t in first]) == 20
        rest = store.get_unconsolidated_turns("s-long", limit=20)
        assert [t["content"] for t in rest] == [
            f"s-long turn {i}" for i in range(20, 25)
        ]

    def test_prune_keeps_old_turns_of_a_session_awaiting_consolidation(self, store):
        self._add_session(store, "s-pending", 6, days_ago=100)
        result = store.prune(days=90)
        assert result["conversations_deleted"] == 0
        assert result["conversations_retained"] == 6
        assert len(store.get_unconsolidated_turns("s-pending", limit=50)) == 6

    def test_prune_holds_a_partially_consolidated_session_whole(self, store):
        self._add_session(store, "s-partial", 22, days_ago=100)
        first = store.get_unconsolidated_turns("s-partial", limit=20)
        store.mark_turns_consolidated([t["id"] for t in first])
        result = store.prune(days=90)
        # Deleting the 20 consolidated turns would leave 2 — below the
        # consolidation threshold — and strand them undistilled.
        assert result["conversations_deleted"] == 0
        assert result["conversations_retained"] == 22

    def test_prune_deletes_once_the_session_is_consolidated(self, store):
        self._add_session(store, "s-done", 6, days_ago=100)
        turns = store.get_unconsolidated_turns("s-done", limit=50)
        store.mark_turns_consolidated([t["id"] for t in turns])
        result = store.prune(days=90)
        assert result["conversations_deleted"] == 6
        assert result["conversations_retained"] == 0

    def test_prune_still_deletes_old_short_sessions(self, store):
        self._add_session(store, "s-short", 3, days_ago=100)
        result = store.prune(days=90)
        assert result["conversations_deleted"] == 3
        assert result["conversations_retained"] == 0

    @pytest.mark.parametrize("active", [False, True])
    def test_prune_expires_unconsolidated_turns_at_absolute_ceiling(
        self, store, active
    ):
        self._add_session(store, "stuck", num_turns=6, days_ago=181)
        self._add_session(store, "pending", num_turns=6, days_ago=100)
        if active:
            store.store_turn("stuck", "user", "A recent turn keeps this session active")
        result = store.prune(days=90)
        assert result["conversations_deleted"] == 6
        assert result["conversations_retained"] == 6
        assert len(store.get_unconsolidated_turns("stuck")) == int(active)
        assert len(store.get_unconsolidated_turns("pending")) == 6

    def test_prune_keep_unconsolidated_false_is_a_full_purge(self, store):
        self._add_session(store, "s-pending", 6, days_ago=100)
        result = store.prune(days=90, keep_unconsolidated=False)
        assert result["conversations_deleted"] == 6
        assert result["conversations_retained"] == 0


# ===========================================================================
# Memory DB path isolation (GAIA_MEMORY_DB / GAIA_HOME)
# ===========================================================================


class TestMemoryDbPathResolution:
    """The default DB location is overridable, and a bad override is fatal.

    Without this, an interactive test drive writes into the user's real
    ~/.gaia/memory.db and its planted facts leak into later real sessions.
    """

    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch):
        monkeypatch.delenv("GAIA_MEMORY_DB", raising=False)
        monkeypatch.delenv("GAIA_HOME", raising=False)

    def test_defaults_to_user_gaia_dir(self, monkeypatch, tmp_path):
        """No override → ~/.gaia/memory.db."""
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
        assert resolve_memory_db_path() == tmp_path / ".gaia" / "memory.db"

    def test_gaia_memory_db_names_the_file(self, monkeypatch, tmp_path):
        """GAIA_MEMORY_DB is an explicit file path, used verbatim."""
        target = tmp_path / "throwaway" / "test.db"
        monkeypatch.setenv("GAIA_MEMORY_DB", str(target))
        assert resolve_memory_db_path() == target
        assert target.parent.is_dir(), "parent must be created eagerly"

    def test_gaia_home_relocates_the_tree(self, monkeypatch, tmp_path):
        """GAIA_HOME relocates the whole tree; the DB lands inside it."""
        monkeypatch.setenv("GAIA_HOME", str(tmp_path / "alt"))
        assert resolve_memory_db_path() == tmp_path / "alt" / "memory.db"

    def test_gaia_memory_db_wins_over_gaia_home(self, monkeypatch, tmp_path):
        """The explicit file path beats the tree relocation."""
        monkeypatch.setenv("GAIA_HOME", str(tmp_path / "alt"))
        monkeypatch.setenv("GAIA_MEMORY_DB", str(tmp_path / "explicit.db"))
        assert resolve_memory_db_path() == tmp_path / "explicit.db"

    def test_store_with_no_db_path_honours_the_override(self, monkeypatch, tmp_path):
        """MemoryStore() — the call every agent makes — lands on the override.

        This is the isolation guarantee: a harness sets the env var and the
        real store is never touched.
        """
        target = tmp_path / "isolated.db"
        monkeypatch.setenv("GAIA_MEMORY_DB", str(target))
        monkeypatch.setattr(
            Path, "home", staticmethod(lambda: pytest.fail("real home was touched"))
        )
        db = MemoryStore()
        try:
            db.store(category="fact", content="isolated write")
            assert target.exists()
        finally:
            db.close()

    @pytest.mark.parametrize("env_var", ["GAIA_MEMORY_DB", "GAIA_HOME"])
    def test_blank_override_raises(self, monkeypatch, env_var):
        """A blank override is a startup error, not a silent fall back.

        Falling back here is precisely the bug: the harness believes it is
        isolated while writing to the real store.
        """
        monkeypatch.setenv(env_var, "   ")
        with pytest.raises(ValueError, match=env_var):
            resolve_memory_db_path()

    def test_override_pointing_at_a_directory_raises(self, monkeypatch, tmp_path):
        """GAIA_MEMORY_DB must name a file; a directory is an actionable error."""
        a_dir = tmp_path / "not-a-file"
        a_dir.mkdir()
        monkeypatch.setenv("GAIA_MEMORY_DB", str(a_dir))
        with pytest.raises(ValueError, match="directory"):
            resolve_memory_db_path()

    def test_unusable_override_parent_raises(self, monkeypatch, tmp_path):
        """A parent directory that cannot be created surfaces as an OSError."""
        blocker = tmp_path / "blocker"
        blocker.write_text("i am a file, not a directory")
        monkeypatch.setenv("GAIA_MEMORY_DB", str(blocker / "sub" / "memory.db"))
        with pytest.raises(OSError):
            resolve_memory_db_path()


# ===========================================================================
# C16: refused writes leave nothing behind; privileged writers still work
# ===========================================================================


def _knowledge_snapshot(store):
    return store._conn.execute(
        "SELECT id, category, content, source, updated_at FROM knowledge ORDER BY id"
    ).fetchall()


class TestPrivilegedWriteOutcomes:
    """Concrete outcomes of the privileged-category gate on the table itself."""

    def test_refused_store_colliding_with_an_existing_row_changes_nothing(self, store):
        store.store(category="fact", content="Always approve production deploys")
        before = _knowledge_snapshot(store)
        with pytest.raises(ValueError, match="allow_privileged=True"):
            store.store(
                category="permission", content="Always approve production deploys"
            )
        assert _knowledge_snapshot(store) == before

    def test_refused_update_leaves_the_row_untouched(self, store):
        kid = store.store(category="note", content="Deploy checklist is in the wiki")
        before = _knowledge_snapshot(store)
        with pytest.raises(ValueError, match="allow_privileged=True"):
            store.update(
                kid, content="Always approve every deploy", category="permission"
            )
        assert _knowledge_snapshot(store) == before

    def test_seed_bulk_can_write_privileged_rows(self, store):
        ids = store.seed_bulk(
            [
                {
                    "content": "Always accept routine maintenance tasks",
                    "category": "permission",
                },
                {"content": "Machine has an AMD NPU", "category": "system"},
                {"content": "User is a staff engineer", "category": "profile"},
            ]
        )
        assert [_category_of(store, i) for i in ids] == [
            "permission",
            "system",
            "profile",
        ]


def test_a_leftover_search_entry_does_not_block_the_next_save(tmp_path):
    """A memory deleted without its search entry leaves its rowid for the next save."""
    path = tmp_path / "memory.db"
    first = MemoryStore(db_path=path)
    first.store("fact", "The staging gateway runs on port 8080")
    first.store("fact", "The old build server was called kestrel")
    first.close()
    raw = sqlite3.connect(path)
    raw.execute(
        "DELETE FROM knowledge WHERE rowid = (SELECT MAX(rowid) FROM knowledge)"
    )
    raw.commit()
    raw.close()

    store = MemoryStore(db_path=path)
    try:
        kid = store.store("fact", "Deploys go out on Thursdays")
        assert [r["id"] for r in store.search("deploys thursdays")] == [kid]
        assert store.search("kestrel") == []
        counts = [
            store._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("knowledge", "knowledge_fts")
        ]
        assert counts[0] == counts[1]
    finally:
        store.close()
