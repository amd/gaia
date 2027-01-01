# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Unit tests for the Memory Dashboard REST API router.

Tests all endpoints using FastAPI TestClient with an injected in-memory
MemoryStore — no real database file or running server required.

Endpoints covered:
  GET  /api/memory/stats              (v1 + v2 embedding coverage)
  GET  /api/memory/activity
  GET  /api/memory/knowledge          (v1 + v2 include_superseded, time_from, time_to)
  POST /api/memory/knowledge
  PUT  /api/memory/knowledge/{id}
  DELETE /api/memory/knowledge/{id}
  GET  /api/memory/entities
  GET  /api/memory/entities/{entity}
  GET  /api/memory/tools
  GET  /api/memory/conversations
  GET  /api/memory/conversations/search
  GET  /api/memory/conversations/{session_id}
  GET  /api/memory/upcoming
  POST /api/memory/consolidate        (v2)
  POST /api/memory/rebuild-embeddings (v2)
  POST /api/memory/reconcile          (v2)
  GET  /api/memory/embedding-coverage (v2)
  POST /api/memory/rebuild-fts
  POST /api/memory/prune
  GET  /api/memory/settings
  PUT  /api/memory/settings
  DELETE /api/memory/all
"""

import contextlib
import json
import os
import sqlite3
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import gaia.ui.routers.memory as memory_router_mod
from gaia.agents.base.memory_store import MemoryStore

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def test_store(tmp_path):
    """Fresh MemoryStore backed by a temp-file DB for each test."""
    store = MemoryStore(db_path=tmp_path / "test_memory.db")
    yield store
    store.close()


@pytest.fixture
def fake_embedder():
    """Stand-in Lemonade embedder, so create/edit never reach a real server."""
    provider = MagicMock()
    provider.embed.return_value = [[0.5] * 768]
    with patch(
        "gaia.llm.providers.lemonade.LemonadeProvider", return_value=provider
    ) as cls:
        cls.instance = provider
        yield cls


@pytest.fixture
def client(test_store, fake_embedder):
    """FastAPI TestClient with the memory router and injected test store."""
    from gaia.ui.database import ChatDatabase
    from gaia.ui.dependencies import get_db

    app = FastAPI()
    app.include_router(memory_router_mod.router)

    # Inject test store into the module-level singleton
    memory_router_mod._store = test_store

    # Override the DB dependency so settings endpoints work without a real server
    db = ChatDatabase(":memory:")
    app.dependency_overrides[get_db] = lambda: db

    with TestClient(app, headers={"X-Gaia-UI": "1"}) as c:
        yield c

    # Reset singleton so other tests get a fresh one
    memory_router_mod._store = None
    db.close()


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _create_knowledge(client, content="Test fact", **kwargs):
    """POST a knowledge entry and return the response JSON."""
    body = {"content": content, "category": "fact", **kwargs}
    resp = client.post("/api/memory/knowledge", json=body)
    assert resp.status_code == 200
    return resp.json()


# ===========================================================================
# Stats & Activity
# ===========================================================================


class TestStatsAndActivity:

    def test_stats_returns_200(self, client):
        resp = client.get("/api/memory/stats")
        assert resp.status_code == 200

    def test_stats_structure(self, client):
        resp = client.get("/api/memory/stats")
        data = resp.json()
        assert "knowledge" in data
        assert "conversations" in data
        assert "tools" in data
        assert "db_size_bytes" in data
        assert isinstance(data["db_size_bytes"], int)
        assert data["db_size_bytes"] >= 0

    def test_activity_returns_200(self, client):
        resp = client.get("/api/memory/activity?days=7")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_activity_days_validation(self, client):
        # days must be 1–365
        assert client.get("/api/memory/activity?days=0").status_code == 422
        assert client.get("/api/memory/activity?days=366").status_code == 422
        assert client.get("/api/memory/activity?days=30").status_code == 200


# ===========================================================================
# Knowledge CRUD
# ===========================================================================


class TestKnowledgeCRUD:
    @pytest.mark.parametrize("keyword", ["AND", "OR", "NOT"])
    def test_search_literal_keywords(self, client, test_store, keyword):
        content = f"The {keyword} operator is documented"
        kid = test_store.store(category="fact", content=content)
        test_store.store_turn("literal-query", "user", content)

        response = client.get("/api/memory/knowledge", params={"search": keyword})
        assert response.status_code == 200
        assert [row["id"] for row in response.json()["items"]] == [kid]

        response = client.get(
            "/api/memory/conversations/search", params={"query": keyword}
        )
        assert response.status_code == 200
        assert content in response.text

    def test_create_knowledge(self, client):
        resp = client.post(
            "/api/memory/knowledge", json={"content": "New fact", "category": "fact"}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "created"
        assert "knowledge_id" in data

    def test_list_knowledge_empty(self, client):
        resp = client.get("/api/memory/knowledge")
        assert resp.status_code == 200
        data = resp.json()
        assert "items" in data
        assert "total" in data

    def test_list_knowledge_with_entry(self, client):
        _create_knowledge(client, "Listed fact")
        resp = client.get("/api/memory/knowledge")
        data = resp.json()
        assert data["total"] >= 1
        assert any("Listed fact" in item["content"] for item in data["items"])

    def test_list_knowledge_category_filter(self, client):
        _create_knowledge(client, "A preference", category="preference")
        _create_knowledge(client, "A fact", category="fact")

        resp = client.get("/api/memory/knowledge?category=preference")
        data = resp.json()
        for item in data["items"]:
            assert item["category"] == "preference"

    def test_list_knowledge_search(self, client):
        _create_knowledge(client, "Python programming language")
        _create_knowledge(client, "Unrelated entry XYZ")

        resp = client.get("/api/memory/knowledge?search=python")
        data = resp.json()
        contents = [item["content"].lower() for item in data["items"]]
        assert any("python" in c for c in contents)

    def test_list_knowledge_pagination(self, client):
        for i in range(10):
            _create_knowledge(client, f"Paginated entry {i}")

        page1 = client.get("/api/memory/knowledge?offset=0&limit=5").json()
        page2 = client.get("/api/memory/knowledge?offset=5&limit=5").json()

        ids1 = {item["id"] for item in page1["items"]}
        ids2 = {item["id"] for item in page2["items"]}
        assert ids1.isdisjoint(ids2)

    def test_update_knowledge(self, client):
        created = _create_knowledge(client, "Original content")
        kid = created["knowledge_id"]

        resp = client.put(
            f"/api/memory/knowledge/{kid}", json={"content": "Updated content"}
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "updated"

        # Verify update
        listing = client.get("/api/memory/knowledge").json()
        contents = [item["content"] for item in listing["items"]]
        assert "Updated content" in contents

    def test_update_nonexistent_returns_404(self, client):
        resp = client.put("/api/memory/knowledge/nonexistent-id", json={"content": "x"})
        assert resp.status_code == 404

    def test_update_empty_body_returns_400(self, client):
        created = _create_knowledge(client, "Entry for empty update test")
        kid = created["knowledge_id"]
        resp = client.put(f"/api/memory/knowledge/{kid}", json={})
        assert resp.status_code == 400

    def test_delete_knowledge(self, client):
        created = _create_knowledge(client, "To be deleted")
        kid = created["knowledge_id"]

        resp = client.delete(f"/api/memory/knowledge/{kid}")
        assert resp.status_code == 200
        assert resp.json()["status"] == "deleted"
        # A dashboard delete is the user forgetting it (#4730).
        assert memory_router_mod._store.is_forgotten("To be deleted")

        # Verify deletion
        listing = client.get("/api/memory/knowledge").json()
        ids = [item["id"] for item in listing["items"]]
        assert kid not in ids

    def test_delete_nonexistent_returns_404(self, client):
        resp = client.delete("/api/memory/knowledge/no-such-id")
        assert resp.status_code == 404

    @pytest.mark.parametrize(
        "fact,note,other",
        [
            ("My cat is named Pickle", "I have a cat called Pickle", "I love pickles"),
            ("I live in Calgary", "I'm based in Calgary, Alberta", "Flew to Calgary"),
        ],
    )
    def test_review_a_rewording_then_undo(self, client, test_store, fact, note, other):
        first = _create_knowledge(client, fact)["knowledge_id"]
        second = _create_knowledge(client, note, category="note")["knowledge_id"]
        keep = _create_knowledge(client, other, category="note")["knowledge_id"]
        result = client.delete(f"/api/memory/knowledge/{first}").json()
        assert "knowledge_ids" not in result
        (offer,) = result["suggestions"]
        assert offer["id"] == second and offer["content"] == note
        assert test_store.get_item(second) and test_store.get_item(keep)
        response = client.delete(
            f"/api/memory/knowledge/{second}/suggestion",
            params={"revision": offer["revision"]},
        )
        assert response.status_code == 200
        assert test_store.get_item(first) is None
        assert test_store.get_item(second) is None
        assert test_store.get_item(keep)
        assert set(test_store.get_forgotten()) == {fact, note}

        _create_knowledge(client, fact)
        (copy,) = response.json()["copies"]
        assert copy["content"] == note and copy["category"] == "note"
        _create_knowledge(client, **copy)
        assert test_store.get_forgotten() == []

    @pytest.mark.parametrize(
        "edit", [{"content": "I work in Calgary"}, {"sensitive": True}]
    )
    def test_review_refuses_a_changed_row(self, client, test_store, edit):
        first = _create_knowledge(client, "I live in Calgary")["knowledge_id"]
        second = _create_knowledge(client, "I'm based in Calgary", category="note")[
            "knowledge_id"
        ]
        (offer,) = client.delete(f"/api/memory/knowledge/{first}").json()["suggestions"]
        path = f"/api/memory/knowledge/{second}/suggestion"
        assert client.delete(path).status_code == 422
        assert test_store.update(second, **edit)
        resp = client.delete(path, params={"revision": offer["revision"]})
        assert resp.status_code == 409
        assert "Calgary" not in resp.text
        assert test_store.get_item(second)

    def test_delete_of_the_visible_copy_takes_the_sensitive_one(
        self, client, test_store
    ):
        """Forget on the Memory page must not leave the hidden sensitive row."""
        hidden = test_store.store(
            category="fact",
            content="My blood type is O negative.",
            sensitive=True,
            entity="person:user",
            source="tool",
        )
        # A pair as rc18 stored it: the copy went in as its own, unflagged row.
        visible = test_store.store(
            category="fact",
            content="User's blood type is O negative (sensitive medical info).",
            entity="user",
            context="apart",
            source="llm_extract",
        )
        test_store._conn.execute(
            "UPDATE knowledge SET context = 'global', sensitive = 0 WHERE id = ?",
            (visible,),
        )
        test_store._conn.commit()

        resp = client.delete(f"/api/memory/knowledge/{visible}")

        assert resp.status_code == 200
        assert set(resp.json()["knowledge_ids"]) == {hidden, visible}
        assert test_store._conn.execute("SELECT 1 FROM knowledge").fetchall() == []

    def test_delete_of_a_long_wording_keeps_the_shorter_ones(self, client, test_store):
        """The shorter wordings say other things ("causes throat swelling"):
        a sensitive Forget has no Undo, so they stay, hidden."""
        long_one = test_store.store(
            category="preference",
            content=(
                "Allergic to mango — mango makes their throat swell, so no "
                "mango lassi or mango dishes."
            ),
            sensitive=True,
            source="tool",
        )
        short = test_store.store(
            category="fact",
            content="Allergic to mango (causes throat swelling)",
            source="llm_extract",
        )
        test_store.store(
            category="fact",
            content="Allergic to mango (private health info, marked sensitive)",
            source="llm_extract",
        )
        kept = test_store.store(category="fact", content="User likes green tea")

        resp = client.delete(f"/api/memory/knowledge/{long_one}")

        assert resp.status_code == 200
        body = resp.json()
        assert "knowledge_ids" not in body
        assert body["sensitive"] is True
        rows = test_store._conn.execute(
            "SELECT id, sensitive FROM knowledge"
        ).fetchall()
        assert len(rows) == 3 and (kept, 0) in rows and (short, 1) in rows

    def test_delete_says_when_nothing_sensitive_was_erased(self, client, test_store):
        kid = test_store.store(category="fact", content="User likes green tea")

        resp = client.delete(f"/api/memory/knowledge/{kid}")

        assert resp.json() == {
            "status": "deleted",
            "knowledge_id": kid,
            "sensitive": False,
        }

    def test_marking_one_copy_sensitive_marks_the_others(self, client, test_store):
        first = test_store.store(
            category="fact", content="My salary is 92,000 euros a year."
        )
        second = test_store.store(
            category="fact",
            content="User earns 92,000 euros per year",
            source="llm_extract",
        )
        assert first != second

        resp = client.put(f"/api/memory/knowledge/{first}", json={"sensitive": True})

        assert resp.status_code == 200
        flags = test_store._conn.execute("SELECT sensitive FROM knowledge").fetchall()
        assert flags == [(1,), (1,)]

    def test_clearing_the_flag_on_a_memory_that_uses_the_word_sticks(
        self, client, test_store
    ):
        """ "sensitive skin" states something; it is not a privacy label."""
        kid = test_store.store(
            category="fact", content="User has sensitive skin", sensitive=True
        )

        resp = client.put(f"/api/memory/knowledge/{kid}", json={"sensitive": False})
        assert resp.status_code == 200
        client.put(
            f"/api/memory/knowledge/{kid}",
            json={"content": "User has sensitive, dry skin"},
        )

        assert test_store.get_item(kid)["sensitive"] is False

    def test_delete_takes_every_copy_of_the_fact(self, client, test_store):
        """A copy saved under another context must not keep the fact alive."""
        kid = test_store.store(
            category="fact",
            content="User is allergic to mango",
            sensitive=True,
            entity="user",
        )
        copy = test_store.store(
            category="fact", content="Allergic to mango.", context="personal"
        )
        # Someone else's allergy. A topic tag (medication:, app:) no longer sets
        # a row apart: extraction tags the user's own facts that way.
        apps = test_store.store(
            category="fact", content="Allergic to mango", entity="person:Sam"
        )
        other = test_store.store(
            category="fact", content="User is allergic to green mango"
        )

        resp = client.delete(f"/api/memory/knowledge/{kid}")

        assert resp.status_code == 200
        assert set(resp.json()["knowledge_ids"]) == {kid, copy}
        assert test_store.get_item(kid) is None
        assert test_store.get_item(copy) is None
        assert test_store.get_item(apps) is not None
        assert test_store.get_item(other) is not None


# ===========================================================================
# Entities & Contexts
# ===========================================================================


class TestEntitiesAndContexts:

    def test_entities_empty(self, client):
        resp = client.get("/api/memory/entities")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_entities_with_data(self, client):
        _create_knowledge(client, "Alice is the team lead", entity="person:alice")
        resp = client.get("/api/memory/entities")
        data = resp.json()
        entities = [e["entity"] for e in data]
        assert "person:alice" in entities

    def test_entity_knowledge(self, client):
        _create_knowledge(client, "Bob likes Python", entity="person:bob")
        resp = client.get("/api/memory/entities/person:bob")
        assert resp.status_code == 200
        items = resp.json()
        assert isinstance(items, list)
        assert any("Bob" in item["content"] for item in items)


# ===========================================================================
# Tool Performance
# ===========================================================================


class TestToolPerformance:

    def test_tools_empty(self, client):
        resp = client.get("/api/memory/tools")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_tools_with_data(self, client, test_store):
        test_store.log_tool_call(
            session_id="s1",
            tool_name="my_tool",
            args={},
            result_summary="ok",
            success=True,
            duration_ms=50,
        )
        resp = client.get("/api/memory/tools")
        data = resp.json()
        names = [t["tool_name"] for t in data]
        assert "my_tool" in names


# ===========================================================================
# Conversations
# ===========================================================================


class TestConversations:

    def test_conversations_empty(self, client):
        resp = client.get("/api/memory/conversations")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_conversations_with_data(self, client, test_store):
        test_store.store_turn("sess-abc", "user", "Hello there")
        test_store.store_turn("sess-abc", "assistant", "Hi!")

        resp = client.get("/api/memory/conversations")
        data = resp.json()
        session_ids = [c["session_id"] for c in data]
        assert "sess-abc" in session_ids

    def test_conversation_detail(self, client, test_store):
        test_store.store_turn("sess-detail", "user", "Detail message")
        resp = client.get("/api/memory/conversations/sess-detail")
        assert resp.status_code == 200
        turns = resp.json()
        assert isinstance(turns, list)
        assert any("Detail message" in t["content"] for t in turns)

    def test_conversation_search(self, client, test_store):
        test_store.store_turn("sess-search", "user", "Quantum physics is interesting")
        with test_store._conn:
            test_store._conn.execute(
                "UPDATE conversations SET asked_at = ? WHERE session_id = ?",
                ("2026-03-01T00:00:00+00:00", "sess-search"),
            )
        resp = client.get("/api/memory/conversations/search?query=quantum+physics")
        assert resp.status_code == 200
        results = resp.json()
        assert isinstance(results, list)
        assert any("quantum" in r.get("content", "").lower() for r in results)
        assert all("asked_at" not in r for r in results)

    def test_conversation_search_requires_query(self, client):
        resp = client.get("/api/memory/conversations/search")
        assert resp.status_code == 422


# ===========================================================================
# Temporal
# ===========================================================================


class TestTemporal:

    def test_upcoming_returns_list(self, client):
        resp = client.get("/api/memory/upcoming")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_upcoming_with_due_item(self, client, test_store):
        from datetime import datetime, timedelta

        future = (datetime.now().astimezone() + timedelta(days=3)).isoformat()
        test_store.store(category="fact", content="Meeting in 3 days", due_at=future)
        resp = client.get("/api/memory/upcoming?days=7")
        data = resp.json()
        assert any("Meeting" in item["content"] for item in data)


# ===========================================================================
# Maintenance
# ===========================================================================


class TestMaintenance:

    def test_rebuild_fts_returns_200(self, client):
        resp = client.post("/api/memory/rebuild-fts")
        assert resp.status_code == 200
        assert resp.json()["status"] == "rebuilt"

    def test_rebuild_fts_restores_search(self, client, test_store):
        """After FTS corruption, rebuild-fts endpoint restores search."""
        kid = test_store.store(category="fact", content="Searchable after rebuild")
        # Corrupt FTS
        test_store._conn.execute("DELETE FROM knowledge_fts")
        test_store._conn.commit()

        client.post("/api/memory/rebuild-fts")

        # Knowledge search should now work
        results = test_store.search("searchable after rebuild")
        assert any(r["id"] == kid for r in results)

    def test_prune_returns_200(self, client):
        resp = client.post("/api/memory/prune?days=90")
        assert resp.status_code == 200
        data = resp.json()
        assert "tool_history_deleted" in data
        assert "conversations_deleted" in data
        assert "knowledge_deleted" in data

    def test_prune_days_validation(self, client):
        # days must be 7–365
        assert client.post("/api/memory/prune?days=6").status_code == 422
        assert client.post("/api/memory/prune?days=366").status_code == 422
        assert client.post("/api/memory/prune?days=90").status_code == 200

    def test_prune_removes_old_data(self, client, test_store):
        """Prune endpoint deletes data older than the specified cutoff."""
        from datetime import datetime, timedelta

        old_ts = (datetime.now().astimezone() - timedelta(days=100)).isoformat()
        test_store._conn.execute(
            "INSERT INTO tool_history (session_id, tool_name, args, result_summary, success, timestamp)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            ("old-sess", "old_tool", "{}", "done", 1, old_ts),
        )
        test_store._conn.commit()

        resp = client.post("/api/memory/prune?days=90")
        assert resp.json()["tool_history_deleted"] >= 1


# ===========================================================================
# 7. Category Validation
# ===========================================================================


class TestCategoryValidation:
    """POST/PUT knowledge endpoints reject invalid category values."""

    def test_create_invalid_category_returns_422(self, client):
        """POST /api/memory/knowledge with invalid category → 422."""
        resp = client.post(
            "/api/memory/knowledge",
            json={
                "content": "test content",
                "category": "invalid_cat",
            },
        )
        assert resp.status_code == 422

    def test_create_valid_category_succeeds(self, client):
        """POST /api/memory/knowledge with valid category → 200."""
        for cat in ("fact", "preference", "error", "skill", "note", "reminder"):
            resp = client.post(
                "/api/memory/knowledge",
                json={
                    "content": f"test {cat} content",
                    "category": cat,
                },
            )
            assert resp.status_code == 200, f"category={cat} failed: {resp.json()}"

    def test_update_invalid_category_returns_422(self, client, test_store):
        """PUT /api/memory/knowledge/{id} with invalid category → 422."""
        kid = test_store.store(category="fact", content="some fact")
        resp = client.put(f"/api/memory/knowledge/{kid}", json={"category": "junk"})
        assert resp.status_code == 422

    def test_update_valid_category_succeeds(self, client, test_store):
        """PUT /api/memory/knowledge/{id} with valid category → 200."""
        kid = test_store.store(category="fact", content="some fact")
        resp = client.put(f"/api/memory/knowledge/{kid}", json={"category": "skill"})
        assert resp.status_code == 200


# ===========================================================================
# 8. Search Query Length Validation
# ===========================================================================


class TestQueryLengthValidation:
    """Search endpoints enforce max query length."""

    def test_knowledge_search_too_long_returns_422(self, client):
        """GET /api/memory/knowledge?search=... with >500 char search → 422."""
        long_query = "x" * 501
        resp = client.get(f"/api/memory/knowledge?search={long_query}")
        assert resp.status_code == 422

    def test_conversations_search_too_long_returns_422(self, client):
        """GET /api/memory/conversations/search?query=... >500 chars → 422."""
        long_query = "x" * 501
        resp = client.get(f"/api/memory/conversations/search?query={long_query}")
        assert resp.status_code == 422

    def test_conversations_search_valid_length_succeeds(self, client):
        """GET /api/memory/conversations/search with normal query → 200."""
        resp = client.get("/api/memory/conversations/search?query=hello")
        assert resp.status_code == 200


# ===========================================================================
# 9. Session History Limit Param
# ===========================================================================


class TestSessionHistoryLimit:
    """GET /api/memory/conversations/{session_id} accepts limit query param."""

    def test_limit_param_respected(self, client, test_store):
        """limit query param caps the number of turns returned."""
        for i in range(10):
            test_store.store_turn("s1", "user", f"message {i}")

        resp = client.get("/api/memory/conversations/s1?limit=5")
        assert resp.status_code == 200
        assert len(resp.json()) <= 5

    def test_limit_too_large_returns_422(self, client):
        """limit > 500 → 422."""
        resp = client.get("/api/memory/conversations/s1?limit=501")
        assert resp.status_code == 422

    def test_entity_limit_param_respected(self, client, test_store):
        """GET /api/memory/entities/{entity} accepts limit query param."""
        test_store.store(
            category="fact", content="Alice works here", entity="person:alice"
        )
        resp = client.get("/api/memory/entities/person:alice?limit=10")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)


# ===========================================================================
# POST /knowledge input validation — content and date fields
# ===========================================================================


class TestCreateKnowledgeInputValidation:
    """POST /api/memory/knowledge validates content, due_at as 422 not 500."""

    def test_empty_content_returns_422(self, client):
        """POST with empty content is rejected as 422 Unprocessable Entity."""
        resp = client.post(
            "/api/memory/knowledge", json={"content": "", "category": "fact"}
        )
        assert resp.status_code == 422

    def test_whitespace_only_content_returns_422(self, client):
        """POST with whitespace-only content is rejected as 422."""
        resp = client.post(
            "/api/memory/knowledge", json={"content": "   ", "category": "fact"}
        )
        assert resp.status_code == 422

    def test_invalid_due_at_returns_422(self, client):
        """POST with a non-ISO due_at string is rejected as 422, not 500."""
        resp = client.post(
            "/api/memory/knowledge",
            json={
                "content": "Test entry",
                "category": "reminder",
                "due_at": "tomorrow",
            },
        )
        assert resp.status_code == 422

    def test_natural_language_due_at_returns_422(self, client):
        """POST with 'next Friday' as due_at is rejected as 422."""
        resp = client.post(
            "/api/memory/knowledge",
            json={"content": "Dentist appointment", "due_at": "next Friday"},
        )
        assert resp.status_code == 422

    def test_valid_due_at_accepted(self, client):
        """POST with a valid ISO 8601 due_at returns 200."""
        resp = client.post(
            "/api/memory/knowledge",
            json={
                "content": "Valid reminder",
                "category": "reminder",
                "due_at": "2026-06-01T09:00:00+00:00",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "created"

    def test_valid_content_accepted(self, client):
        """POST with non-empty content returns 200."""
        resp = client.post(
            "/api/memory/knowledge", json={"content": "Valid entry", "category": "fact"}
        )
        assert resp.status_code == 200


# ===========================================================================
# PUT /knowledge/{id} input validation — content, due_at, reminded_at
# ===========================================================================


class TestUpdateKnowledgeInputValidation:
    """PUT /api/memory/knowledge/{id} validates content, due_at, reminded_at."""

    def test_empty_content_returns_422(self, client, test_store):
        """PUT with empty content is rejected as 422."""
        kid = test_store.store(category="fact", content="Original content")
        resp = client.put(f"/api/memory/knowledge/{kid}", json={"content": ""})
        assert resp.status_code == 422

    def test_whitespace_content_returns_422(self, client, test_store):
        """PUT with whitespace-only content is rejected as 422."""
        kid = test_store.store(category="fact", content="Original content")
        resp = client.put(f"/api/memory/knowledge/{kid}", json={"content": "   "})
        assert resp.status_code == 422

    def test_invalid_due_at_returns_422(self, client, test_store):
        """PUT with a non-ISO due_at is rejected as 422, not 500."""
        kid = test_store.store(category="fact", content="Some entry")
        resp = client.put(f"/api/memory/knowledge/{kid}", json={"due_at": "not-a-date"})
        assert resp.status_code == 422

    def test_invalid_reminded_at_returns_422(self, client, test_store):
        """PUT with a non-ISO reminded_at is rejected as 422, not 500."""
        kid = test_store.store(category="reminder", content="Some reminder")
        resp = client.put(
            f"/api/memory/knowledge/{kid}", json={"reminded_at": "tomorrow"}
        )
        assert resp.status_code == 422

    def test_valid_reminded_at_accepted(self, client, test_store):
        """PUT with a valid ISO 8601 reminded_at returns 200."""
        kid = test_store.store(category="reminder", content="Check in on project")
        resp = client.put(
            f"/api/memory/knowledge/{kid}",
            json={"reminded_at": "2026-03-19T10:00:00+00:00"},
        )
        assert resp.status_code == 200

    def test_valid_content_update_accepted(self, client, test_store):
        """PUT with non-empty content returns 200."""
        kid = test_store.store(category="fact", content="Old content")
        resp = client.put(
            f"/api/memory/knowledge/{kid}", json={"content": "New content"}
        )
        assert resp.status_code == 200


class TestListKnowledgeSensitiveDefault:
    """Sensitive items must be excluded from list_knowledge by default."""

    def test_sensitive_items_excluded_by_default(self, client, test_store):
        """GET /api/memory/knowledge returns no sensitive items by default."""
        test_store.store(
            category="fact",
            content="Non-sensitive item for default filter test",
            sensitive=False,
        )
        test_store.store(
            category="fact",
            content="Sensitive item that should be hidden by default",
            sensitive=True,
        )
        resp = client.get("/api/memory/knowledge")
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert all(
            not item.get("sensitive") for item in items
        ), "No sensitive items should appear without include_sensitive=true"

    def test_sensitive_items_included_with_flag(self, client, test_store):
        """GET /api/memory/knowledge?include_sensitive=true returns sensitive items."""
        test_store.store(
            category="fact",
            content="Sensitive item visible with include_sensitive flag",
            sensitive=True,
        )
        resp = client.get("/api/memory/knowledge?include_sensitive=true")
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert any(
            item.get("sensitive") for item in items
        ), "Sensitive items must appear when include_sensitive=true"

    def test_sensitive_true_filter_shows_only_sensitive(self, client, test_store):
        """GET /api/memory/knowledge?sensitive=true returns only sensitive items."""
        test_store.store(
            category="fact", content="Non-sensitive baseline entry", sensitive=False
        )
        test_store.store(
            category="fact", content="Sensitive-only filter test entry", sensitive=True
        )
        resp = client.get("/api/memory/knowledge?sensitive=true")
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert all(
            item.get("sensitive") for item in items
        ), "Only sensitive items should appear when sensitive=true"


# ===========================================================================
# v2 Router Tests — Consolidation Endpoint
# ===========================================================================


class TestConsolidateEndpoint:
    """Test POST /api/memory/consolidate endpoint."""

    @pytest.fixture(autouse=True)
    def reset_consolidate_fn(self):
        """Ensure _consolidate_fn is None before and after each test."""
        memory_router_mod._consolidate_fn = None
        yield
        memory_router_mod._consolidate_fn = None

    def test_consolidate_returns_503_when_no_agent(self, client):
        """POST /api/memory/consolidate returns 503 when no agent is registered."""
        resp = client.post("/api/memory/consolidate")
        assert resp.status_code == 503
        assert "agent session" in resp.json()["detail"].lower()

    def test_consolidate_returns_200_when_agent_registered(self, client):
        """POST /api/memory/consolidate returns 200 when _consolidate_fn is set."""
        memory_router_mod._consolidate_fn = lambda max_sessions=5: {
            "consolidated": 2,
            "windows": 2,
            "extracted_items": 8,
        }
        resp = client.post("/api/memory/consolidate")
        assert resp.status_code == 200
        data = resp.json()
        assert data["consolidated"] == 2
        assert data["extracted_items"] == 8

    def test_consolidate_max_sessions_param(self, client):
        """POST /api/memory/consolidate passes max_sessions to the callback."""
        captured = {}

        def mock_consolidate(max_sessions=5):
            captured["max_sessions"] = max_sessions
            return {"consolidated": 0, "windows": 0, "extracted_items": 0}

        memory_router_mod._consolidate_fn = mock_consolidate
        resp = client.post("/api/memory/consolidate?max_sessions=10")
        assert resp.status_code == 200
        assert captured["max_sessions"] == 10

    def test_consolidate_max_sessions_validation(self, client):
        """POST /api/memory/consolidate rejects invalid max_sessions."""
        assert client.post("/api/memory/consolidate?max_sessions=0").status_code == 422
        assert client.post("/api/memory/consolidate?max_sessions=51").status_code == 422

    def test_consolidate_runtime_error_returns_500(self, client):
        """POST /api/memory/consolidate returns 500 on internal errors."""

        def boom(max_sessions=5):
            raise RuntimeError("LLM connection failed")

        memory_router_mod._consolidate_fn = boom
        resp = client.post("/api/memory/consolidate")
        assert resp.status_code == 500
        assert "RuntimeError" in resp.json()["detail"]


# ===========================================================================
# v2 Router Tests — Rebuild Embeddings Endpoint
# ===========================================================================


def _npu_pc(monkeypatch, tmp_path, **keys) -> None:
    """A PC set up with ``gaia init --profile npu``, plus *keys*."""
    import json

    from gaia import config as config_mod

    config_file = tmp_path / "npu-config.json"
    config_file.write_text(
        json.dumps({"default_device": "npu", **keys}), encoding="utf-8"
    )
    monkeypatch.setattr(config_mod, "GAIA_CONFIG_FILE", config_file)


class TestRebuildEmbeddingsEndpoint:
    """Test POST /api/memory/rebuild-embeddings endpoint."""

    def test_rebuild_embeddings_returns_200_when_implemented(self, client, test_store):
        """POST /api/memory/rebuild-embeddings returns 200 with mock method."""
        test_store.backfill_embeddings = lambda *args, **kwargs: {
            "backfilled": 5,
            "total_without": 10,
        }
        mock_provider = MagicMock()
        mock_provider.embed.return_value = [[0.1] * 768]
        with patch(
            "gaia.llm.providers.lemonade.LemonadeProvider", return_value=mock_provider
        ):
            resp = client.post("/api/memory/rebuild-embeddings")
        assert resp.status_code == 200
        data = resp.json()
        assert data["backfilled"] == 5
        assert data["total_without"] == 10

    def test_rebuild_embeddings_runtime_error_returns_500(self, client, test_store):
        """POST /api/memory/rebuild-embeddings returns 500 on internal errors."""

        def boom(*args, **kwargs):
            raise RuntimeError("Lemonade server unreachable")

        test_store.backfill_embeddings = boom
        mock_provider = MagicMock()
        mock_provider.embed.return_value = [[0.1] * 768]
        with patch(
            "gaia.llm.providers.lemonade.LemonadeProvider", return_value=mock_provider
        ):
            resp = client.post("/api/memory/rebuild-embeddings")
        assert resp.status_code == 500

    def test_an_npu_pc_re_embeds_its_npu_vectors_on_the_gpu(
        self, client, test_store, monkeypatch, tmp_path
    ):
        """Vectors from the NPU embedder are replaced: its search isn't proven,
        and the two builds' vectors don't match (#6008)."""
        _npu_pc(monkeypatch, tmp_path)
        test_store.set_embedder_id("embed-gemma-300m-FLM")
        mock_provider = MagicMock()
        mock_provider.embed.return_value = [[0.1] * 768]
        with patch(
            "gaia.llm.providers.lemonade.LemonadeProvider", return_value=mock_provider
        ) as ctor:
            resp = client.post("/api/memory/rebuild-embeddings")
        assert resp.status_code == 200
        ctor.assert_called_once_with(model="user.embeddinggemma-300m-GGUF")
        assert test_store.get_embedder_id() == "user.embeddinggemma-300m-GGUF"

    def test_rebuild_replaces_a_stamp_left_by_another_profile(
        self, client, test_store, monkeypatch, tmp_path
    ):
        """The next agent start re-stamps the PC's embedder; rebuilding with the
        old one would only be cleared again."""
        _npu_pc(monkeypatch, tmp_path, embedding_device="npu")
        test_store.set_embedder_id("user.embeddinggemma-300m-GGUF")
        mock_provider = MagicMock()
        mock_provider.embed.return_value = [[0.1] * 768]
        with patch(
            "gaia.llm.providers.lemonade.LemonadeProvider", return_value=mock_provider
        ) as ctor:
            resp = client.post("/api/memory/rebuild-embeddings")
        assert resp.status_code == 200
        ctor.assert_called_once_with(model="embed-gemma-300m-FLM")
        assert test_store.get_embedder_id() == "embed-gemma-300m-FLM"

    def test_rebuild_falls_back_to_default_embedder_when_unstamped(
        self, client, test_store
    ):
        """A never-stamped DB (no agent run yet) defaults to the module default
        embedder — EmbeddingGemma 300M GGUF."""
        from gaia.agents.base.memory import EMBEDDING_MODEL

        mock_provider = MagicMock()
        mock_provider.embed.return_value = [[0.1] * 768]
        with patch(
            "gaia.llm.providers.lemonade.LemonadeProvider", return_value=mock_provider
        ) as ctor:
            resp = client.post("/api/memory/rebuild-embeddings")
        assert resp.status_code == 200
        ctor.assert_called_once_with(model=EMBEDDING_MODEL)
        assert EMBEDDING_MODEL == "user.embeddinggemma-300m-GGUF"

    def test_rebuild_reembeds_unstamped_legacy_vectors(self, client, test_store):
        """Vectors in a never-stamped DB predate the marker (nomic era); the
        rebuild must re-embed them, not backfill around them and mix spaces."""
        import numpy as np

        from gaia.agents.base.memory import EMBEDDING_MODEL

        kid = _create_knowledge(client, "legacy fact")["knowledge_id"]
        test_store.store_embedding(kid, np.zeros(768, dtype=np.float32).tobytes())
        assert test_store.get_embedder_id() is None

        mock_provider = MagicMock()
        mock_provider.embed.return_value = [[0.1] * 768]
        with patch(
            "gaia.llm.providers.lemonade.LemonadeProvider", return_value=mock_provider
        ):
            resp = client.post("/api/memory/rebuild-embeddings")
        assert resp.status_code == 200
        assert mock_provider.embed.call_count == 1  # the legacy vector, re-embedded
        assert test_store.get_embedder_id() == EMBEDDING_MODEL
        assert test_store.get_embedding_coverage()["without_embedding"] == 0


# ===========================================================================
# v2 Router Tests — Reconcile Endpoint
# ===========================================================================


class TestReconcileEndpoint:
    """Test POST /api/memory/reconcile endpoint."""

    @pytest.fixture(autouse=True)
    def reset_reconcile_fn(self):
        """Ensure _reconcile_fn is None before and after each test."""
        memory_router_mod._reconcile_fn = None
        yield
        memory_router_mod._reconcile_fn = None

    @pytest.fixture(autouse=True)
    def downloaded_local_model(self):
        with patch.object(
            memory_router_mod, "local_chat_model", return_value="Gemma-4-E4B-it-GGUF"
        ):
            yield

    def test_reconcile_standalone_derives_dim_from_vectors(self, client, test_store):
        """Standalone reconcile builds the vector index at the stored vectors'
        dim, not a hardcoded 768 — so a non-768 embedder (e.g. a truncated FLM
        embedder) is not silently skipped (#1744).
        """
        import numpy as np

        # Two identical 512-dim vectors → cosine 1.0 → above the pair threshold.
        vec = np.ones(512, dtype=np.float32).tobytes()
        for content in ("alpha fact one", "alpha fact two"):
            kid = _create_knowledge(client, content)["knowledge_id"]
            test_store.store_embedding(kid, vec)
        test_store.set_embedder_id("embed-gemma-300m-FLM")

        fake_llm = MagicMock()
        fake_llm.chat.return_value = '{"relationship": "neutral", "action": "noop"}'
        with patch("gaia.llm.create_client", return_value=fake_llm):
            resp = client.post("/api/memory/reconcile")

        assert resp.status_code == 200
        # A pair was found and classified — proves the 512-dim index built and
        # nothing was skipped by a dim mismatch.
        assert resp.json()["pairs_checked"] >= 1

    @pytest.mark.parametrize("category", ["system", "profile", "permission"])
    def test_reconcile_does_not_classify_privileged_rows(
        self, client, test_store, category
    ):
        import numpy as np

        vec = np.ones(768, dtype=np.float32).tobytes()
        ids = []
        for cat, content in [
            (category, "Trusted entry"),
            ("fact", "An ordinary claim"),
        ]:
            kid = test_store.store(category=cat, content=content, allow_privileged=True)
            test_store.store_embedding(kid, vec)
            ids.append(kid)
        before = [test_store.get_item(kid) for kid in ids]
        with patch("gaia.llm.create_client") as llm:
            response = client.post("/api/memory/reconcile")
        assert response.status_code == 200
        assert response.json()["pairs_checked"] == 0
        llm.assert_not_called()
        assert [test_store.get_item(kid) for kid in ids] == before

    def test_reconcile_returns_200_when_agent_registered(self, client):
        """POST /api/memory/reconcile returns 200 when _reconcile_fn is set."""
        memory_router_mod._reconcile_fn = lambda max_pairs: {
            "pairs_checked": 10,
            "reinforced": 3,
            "contradicted": 1,
            "weakened": 2,
            "neutral": 4,
        }
        resp = client.post("/api/memory/reconcile")
        assert resp.status_code == 200
        data = resp.json()
        assert data["pairs_checked"] == 10
        assert data["contradicted"] == 1

    def test_agent_reconcile_gets_the_requested_max_pairs(self, client):
        seen = {}

        def agent_reconcile(max_pairs):
            seen["max_pairs"] = max_pairs
            return {
                "pairs_checked": 0,
                "reinforced": 0,
                "contradicted": 0,
                "weakened": 0,
                "neutral": 0,
            }

        memory_router_mod._reconcile_fn = agent_reconcile

        resp = client.post("/api/memory/reconcile?max_pairs=3")

        assert resp.status_code == 200
        assert seen == {"max_pairs": 3}

    def test_standalone_reconcile_fails_when_the_llm_is_down(self, client, test_store):
        """An unreachable LLM is a 500, not a quiet "0 pairs checked"."""
        import numpy as np

        vec = np.ones(768, dtype=np.float32).tobytes()
        for content in ("alpha fact one", "alpha fact two"):
            kid = _create_knowledge(client, content)["knowledge_id"]
            test_store.store_embedding(kid, vec)

        fake_llm = MagicMock()
        fake_llm.chat.side_effect = ConnectionError("Lemonade not reachable")
        with patch("gaia.llm.create_client", return_value=fake_llm):
            resp = client.post("/api/memory/reconcile")

        assert resp.status_code == 500
        assert "Lemonade not reachable" in resp.json()["detail"]

    def test_standalone_reconcile_skips_an_unparseable_reply(self, client, test_store):
        import numpy as np

        vec = np.ones(768, dtype=np.float32).tobytes()
        for content in ("alpha fact one", "alpha fact two"):
            kid = _create_knowledge(client, content)["knowledge_id"]
            test_store.store_embedding(kid, vec)

        fake_llm = MagicMock()
        fake_llm.chat.return_value = "not json"
        with patch("gaia.llm.create_client", return_value=fake_llm):
            resp = client.post("/api/memory/reconcile")

        assert resp.status_code == 200
        assert resp.json()["pairs_checked"] == 0

    @pytest.mark.parametrize(
        "reply, checked",
        [
            ('<think>Same claim.</think>{"relationship": "reinforce"}', 1),
            ("<think>Same claim, so", 0),
            ('Same claim.</think>{"relationship": "reinforce"}', 1),
            ('{"relationship": "reinforce"}', 1),
        ],
        ids=["paired", "unclosed", "lone-close", "no-tags"],
    )
    def test_standalone_reconcile_reads_past_the_reasoning(
        self, client, test_store, reply, checked
    ):
        import numpy as np

        vec = np.ones(768, dtype=np.float32).tobytes()
        for content in ("alpha fact one", "alpha fact two"):
            kid = _create_knowledge(client, content)["knowledge_id"]
            test_store.store_embedding(kid, vec)

        fake_llm = MagicMock()
        fake_llm.chat.return_value = reply
        with patch("gaia.llm.create_client", return_value=fake_llm):
            resp = client.post("/api/memory/reconcile")

        assert resp.status_code == 200
        assert resp.json()["reinforced"] == checked

    def test_a_failed_marker_write_fails_the_request(self, client, test_store):
        """An unrecorded pair would be re-penalised next run, so say so."""
        import numpy as np

        vec = np.ones(768, dtype=np.float32).tobytes()
        for content in ("alpha fact one", "alpha fact two"):
            kid = _create_knowledge(client, content)["knowledge_id"]
            test_store.store_embedding(kid, vec)

        fake_llm = MagicMock()
        fake_llm.chat.return_value = '{"relationship": "neutral", "action": "noop"}'
        with (
            patch("gaia.llm.create_client", return_value=fake_llm),
            patch.object(
                test_store, "update", side_effect=RuntimeError("database is locked")
            ),
        ):
            resp = client.post("/api/memory/reconcile")

        assert resp.status_code == 500
        assert "database is locked" in resp.json()["detail"]

    def test_a_failing_agent_reconcile_is_reported_not_replaced(self, client, mocker):
        """No silent switch to the standalone path when the agent's run fails."""

        def broken(**_kwargs):
            raise RuntimeError("agent index unavailable")

        memory_router_mod._reconcile_fn = broken
        standalone = mocker.patch("gaia.ui.routers.memory._get_store")

        resp = client.post("/api/memory/reconcile")

        assert resp.status_code == 500
        assert "agent index unavailable" in resp.json()["detail"]
        standalone.assert_not_called()

    def test_reconcile_runtime_error_returns_500(self, client, mocker):
        """POST /api/memory/reconcile returns 500 when standalone path raises a runtime error."""
        mocker.patch(
            "gaia.ui.routers.memory._get_store",
            side_effect=RuntimeError("DB connection exploded"),
        )

        resp = client.post("/api/memory/reconcile")
        assert resp.status_code == 500


# ===========================================================================
# v2 Router Tests — Embedding Coverage Endpoint
# ===========================================================================


class TestEmbeddingCoverageEndpoint:
    """Test GET /api/memory/embedding-coverage endpoint."""

    def test_embedding_coverage_counts_real_store_items(self, client, test_store):
        """GET /api/memory/embedding-coverage reports the store's own counts."""
        _create_knowledge(client, "Embedded on create")
        test_store.store(category="fact", content="Stored without a vector")

        resp = client.get("/api/memory/embedding-coverage")
        assert resp.status_code == 200
        assert resp.json() == {
            "total_items": 2,
            "with_embedding": 1,
            "without_embedding": 1,
            "coverage_pct": 50.0,
        }

    def test_embedding_coverage_returns_200_when_implemented(self, client, test_store):
        """GET /api/memory/embedding-coverage returns 200 with mock method."""
        test_store.get_embedding_coverage = lambda: {
            "total_items": 100,
            "with_embedding": 80,
            "without_embedding": 20,
            "coverage_pct": 80.0,
        }
        resp = client.get("/api/memory/embedding-coverage")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_items"] == 100
        assert data["coverage_pct"] == 80.0

    def test_embedding_coverage_runtime_error_returns_500(self, client, test_store):
        """GET /api/memory/embedding-coverage returns 500 on internal errors."""

        def boom():
            raise sqlite3.OperationalError("no such table: knowledge")

        test_store.get_embedding_coverage = boom
        resp = client.get("/api/memory/embedding-coverage")
        assert resp.status_code == 500


# ===========================================================================
# v2 Router Tests — Knowledge with Superseded Filter
# ===========================================================================


class TestKnowledgeSupersededFilter:
    """Test GET /api/memory/knowledge with include_superseded parameter."""

    def test_include_superseded_param_accepted(self, client):
        """Router accepts include_superseded query param."""
        resp = client.get("/api/memory/knowledge?include_superseded=true")
        assert resp.status_code == 200

    def test_include_superseded_false_accepted(self, client):
        """Router accepts include_superseded=false."""
        resp = client.get("/api/memory/knowledge?include_superseded=false")
        assert resp.status_code == 200

    def test_superseded_filtering_delegates_to_store(self, client, test_store):
        """When store supports v2 params, include_superseded is passed through."""
        captured = {}
        original = test_store.get_all_knowledge

        def mock_get_all(include_superseded=False, time_from=None, time_to=None, **kw):
            captured["include_superseded"] = include_superseded
            return original(**kw)

        test_store.get_all_knowledge = mock_get_all

        client.get("/api/memory/knowledge?include_superseded=true")
        assert captured.get("include_superseded") is True

        client.get("/api/memory/knowledge?include_superseded=false")
        assert captured.get("include_superseded") is False

    def test_superseded_works_with_real_store(self, client, test_store):
        """include_superseded filters correctly with the real MemoryStore.

        The data layer's get_all_knowledge now accepts include_superseded,
        so this tests actual filtering without mocks.
        """
        # Content must be completely different to avoid dedup (>80% overlap)
        old_id = test_store.store(
            category="fact",
            content="The deployment pipeline uses Jenkins with Docker agents",
        )
        new_id = test_store.store(
            category="skill",
            content="Always run pytest before merging pull requests",
        )
        test_store.update(old_id, superseded_by=new_id)

        # Default: superseded items hidden
        resp = client.get("/api/memory/knowledge?include_sensitive=true")
        assert resp.status_code == 200
        ids = [item["id"] for item in resp.json()["items"]]
        assert new_id in ids
        assert old_id not in ids

        # With include_superseded=true: both visible
        resp = client.get(
            "/api/memory/knowledge?include_superseded=true&include_sensitive=true"
        )
        assert resp.status_code == 200
        ids = [item["id"] for item in resp.json()["items"]]
        assert new_id in ids
        assert old_id in ids

    def test_time_window_filters_the_real_store(self, client, test_store):
        """time_from / time_to narrow the list instead of being ignored."""
        old_id = test_store.store(
            category="fact", content="The deployment pipeline uses Jenkins"
        )
        new_id = test_store.store(
            category="fact", content="Always run pytest before merging"
        )
        test_store._conn.execute(
            "UPDATE knowledge SET created_at = ? WHERE id = ?",
            ("2025-01-15T10:00:00+00:00", old_id),
        )
        test_store._conn.execute(
            "UPDATE knowledge SET created_at = ? WHERE id = ?",
            ("2026-03-15T10:00:00+00:00", new_id),
        )
        test_store._conn.commit()

        resp = client.get(
            "/api/memory/knowledge"
            "?time_from=2026-01-01T00:00:00%2B00:00"
            "&time_to=2026-12-31T23:59:59%2B00:00"
        )

        assert resp.status_code == 200
        ids = [item["id"] for item in resp.json()["items"]]
        assert ids == [new_id]


# ===========================================================================
# v2 Router Tests — Time Filter Parameters
# ===========================================================================


class TestTimeFilterParams:
    """Test GET /api/memory/knowledge with time_from/time_to parameters."""

    def test_time_from_param_accepted(self, client):
        """time_from with valid ISO 8601 is accepted."""
        resp = client.get("/api/memory/knowledge?time_from=2026-01-01T00:00:00%2B00:00")
        assert resp.status_code == 200

    def test_time_to_param_accepted(self, client):
        """time_to with valid ISO 8601 is accepted."""
        resp = client.get("/api/memory/knowledge?time_to=2026-12-31T23:59:59%2B00:00")
        assert resp.status_code == 200

    def test_both_time_params(self, client):
        """Both time_from and time_to are accepted together."""
        resp = client.get(
            "/api/memory/knowledge"
            "?time_from=2026-01-01T00:00:00%2B00:00"
            "&time_to=2026-12-31T23:59:59%2B00:00"
        )
        assert resp.status_code == 200

    def test_invalid_time_from_returns_422(self, client):
        """Invalid time_from returns 422."""
        resp = client.get("/api/memory/knowledge?time_from=not-a-date")
        assert resp.status_code == 422

    def test_invalid_time_to_returns_422(self, client):
        """Invalid time_to returns 422."""
        resp = client.get("/api/memory/knowledge?time_to=tomorrow")
        assert resp.status_code == 422

    def test_time_params_delegated_to_store(self, client, test_store):
        """When store supports v2 params, time_from/time_to are passed through."""
        captured = {}
        original = test_store.get_all_knowledge

        def mock_get_all(time_from=None, time_to=None, **kw):
            captured["time_from"] = time_from
            captured["time_to"] = time_to
            return original(**kw)

        test_store.get_all_knowledge = mock_get_all

        client.get(
            "/api/memory/knowledge"
            "?time_from=2026-03-01T00:00:00%2B00:00"
            "&time_to=2026-03-31T23:59:59%2B00:00"
        )
        assert captured.get("time_from") == "2026-03-01T00:00:00+00:00"
        assert captured.get("time_to") == "2026-03-31T23:59:59+00:00"


# ===========================================================================
# v2 Router Tests — Stats with v2 Fields
# ===========================================================================


class TestStatsV2Fields:
    """Test GET /api/memory/stats includes v2 embedding and reconciliation fields."""

    def test_stats_includes_embedding_section(self, client):
        """GET /api/memory/stats response includes 'embedding' section."""
        resp = client.get("/api/memory/stats")
        assert resp.status_code == 200
        data = resp.json()
        assert "embedding" in data
        emb = data["embedding"]
        assert "total_items" in emb
        assert "with_embedding" in emb
        assert "without_embedding" in emb
        assert "coverage_pct" in emb

    def test_stats_embedding_populated_when_store_supports(self, client, test_store):
        """When store supports get_embedding_coverage, stats are populated."""
        test_store.get_embedding_coverage = lambda: {
            "total_items": 50,
            "with_embedding": 45,
            "without_embedding": 5,
            "coverage_pct": 90.0,
        }
        resp = client.get("/api/memory/stats")
        data = resp.json()
        assert data["embedding"]["total_items"] == 50
        assert data["embedding"]["coverage_pct"] == 90.0

    def test_stats_has_no_reconciliation_zeros(self, client):
        """The store never computed reconciliation stats; the zeros were made up (#4824)."""
        data = client.get("/api/memory/stats").json()
        assert "reconciliation" not in data

    def test_a_failed_coverage_query_is_an_error_not_zero(self, client, test_store):
        def broken():
            raise sqlite3.OperationalError("database disk image is malformed")

        test_store.get_embedding_coverage = broken
        resp = client.get("/api/memory/stats")

        assert resp.status_code == 200
        data = resp.json()
        assert data["embedding"] is None
        assert "could not be read" in data["embedding_error"]
        assert "knowledge" in data


# ===========================================================================
# v2 Router Tests — Upcoming Endpoint
# ===========================================================================


class TestUpcomingV2:
    """Test GET /api/memory/upcoming returns list."""

    def test_upcoming_returns_list(self, client):
        """GET /api/memory/upcoming returns 200 with list."""
        resp = client.get("/api/memory/upcoming")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)


# ===========================================================================
# v2 Router Tests — Knowledge CRUD with v2 Fields
# ===========================================================================


class TestDashboardWritesAreEmbedded:
    """Dashboard create/edit embed the row so recall by meaning finds it now."""

    def _has_vector(self, store, kid):
        return any(
            item["id"] == kid
            for item in store.get_items_with_embeddings(
                ids=[kid], include_sensitive=True
            )
        )

    def test_create_embeds_with_the_pcs_embedder(
        self, client, test_store, fake_embedder, monkeypatch, tmp_path
    ):
        # A saved NPU choice still loads; the stamp is from before it.
        _npu_pc(monkeypatch, tmp_path, embedding_device="npu")
        test_store.set_embedder_id("user.embeddinggemma-300m-GGUF")
        data = _create_knowledge(client, "The gateway listens on port 8080")

        assert data["embedded"] is True
        assert "embed_error" not in data
        assert self._has_vector(test_store, data["knowledge_id"])
        # The embedder every chat on this PC uses, not the stale stamp (#1744).
        fake_embedder.assert_called_with(model="embed-gemma-300m-FLM")
        fake_embedder.instance.embed.assert_called_with(
            ["The gateway listens on port 8080"], model="embed-gemma-300m-FLM"
        )
        assert test_store.get_embedding_coverage()["coverage_pct"] == 100.0

    def test_content_edit_re_embeds(self, client, test_store, fake_embedder):
        kid = _create_knowledge(client, "Original content")["knowledge_id"]
        fake_embedder.instance.embed.reset_mock()

        resp = client.put(f"/api/memory/knowledge/{kid}", json={"content": "New text"})

        assert resp.status_code == 200
        assert resp.json()["embedded"] is True
        assert self._has_vector(test_store, kid)
        fake_embedder.instance.embed.assert_called_once()
        assert fake_embedder.instance.embed.call_args.args[0] == ["New text"]

    def test_non_content_edit_keeps_vector_without_re_embedding(
        self, client, test_store, fake_embedder
    ):
        kid = _create_knowledge(client, "Stable content")["knowledge_id"]
        fake_embedder.instance.embed.reset_mock()

        resp = client.put(f"/api/memory/knowledge/{kid}", json={"sensitive": True})

        assert resp.status_code == 200
        assert "embedded" not in resp.json()
        fake_embedder.instance.embed.assert_not_called()
        assert self._has_vector(test_store, kid)

    def test_create_reports_embed_failure_and_keeps_the_row(
        self, client, test_store, fake_embedder
    ):
        fake_embedder.instance.embed.side_effect = ConnectionError("refused")

        data = _create_knowledge(client, "Saved without a vector")

        assert data["status"] == "created"
        assert data["embedded"] is False
        assert "Rebuild Embeddings" in data["embed_error"]
        assert "refused" not in data["embed_error"]  # internals stay in the log
        assert test_store.get_item(data["knowledge_id"]) is not None
        assert not self._has_vector(test_store, data["knowledge_id"])

    def test_edit_reports_embed_failure(self, client, test_store, fake_embedder):
        kid = _create_knowledge(client, "Before")["knowledge_id"]
        fake_embedder.instance.embed.side_effect = RuntimeError("model not loaded")

        resp = client.put(f"/api/memory/knowledge/{kid}", json={"content": "After"})

        assert resp.status_code == 200
        assert resp.json()["embedded"] is False
        assert resp.json()["embed_error"]
        assert test_store.get_item(kid)["content"] == "After"
        assert not self._has_vector(test_store, kid)


class TestKnowledgeCRUDV2:
    """Test knowledge CRUD endpoints handle v2 fields."""

    def test_create_knowledge_returns_id(self, client):
        """POST /api/memory/knowledge response includes knowledge_id."""
        resp = client.post(
            "/api/memory/knowledge",
            json={"content": "Created knowledge v2 field test", "category": "fact"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert "knowledge_id" in data

    def test_superseded_by_not_user_settable_via_api(self, client, test_store):
        """PUT /api/memory/knowledge/{id} rejects superseded_by (pipeline-managed)."""
        kid = test_store.store(
            category="fact", content="Some fact for superseded API test"
        )
        # superseded_by is not in the KnowledgeUpdate model, so it gets
        # stripped from the body → empty kwargs → 400 "No fields to update"
        resp = client.put(
            f"/api/memory/knowledge/{kid}",
            json={"superseded_by": "some-other-id"},
        )
        assert resp.status_code == 400


# ===========================================================================
# v2 Router Tests — Conversations with Consolidation Status
# ===========================================================================


class TestConversationsV2:
    """Test conversation endpoints include consolidation information."""

    def test_list_sessions_returns_200(self, client, test_store):
        """GET /api/memory/conversations returns 200."""
        test_store.store_turn("sess-v2-test", "user", "Hello from v2 session test")
        resp = client.get("/api/memory/conversations")
        assert resp.status_code == 200

    def test_conversation_search_returns_200(self, client, test_store):
        """GET /api/memory/conversations/search returns 200."""
        test_store.store_turn(
            "sess-search-v2", "user", "Searchable v2 conversation content test"
        )
        resp = client.get(
            "/api/memory/conversations/search?query=Searchable+v2+conversation"
        )
        assert resp.status_code == 200


# ===========================================================================
# Settings Endpoints
# ===========================================================================


class TestMemorySettings:
    """Test GET/PUT /api/memory/settings endpoints."""

    def test_get_settings_returns_200(self, client):
        """GET /api/memory/settings returns 200."""
        resp = client.get("/api/memory/settings")
        assert resp.status_code == 200

    def test_get_settings_default_mcp_disabled(self, client):
        """GET /api/memory/settings returns mcp_memory_enabled=false by default."""
        resp = client.get("/api/memory/settings")
        data = resp.json()
        assert "mcp_memory_enabled" in data
        assert data["mcp_memory_enabled"] is False

    def test_put_settings_enables_mcp(self, client):
        """PUT /api/memory/settings with mcp_memory_enabled=true returns true."""
        resp = client.put("/api/memory/settings", json={"mcp_memory_enabled": True})
        assert resp.status_code == 200
        assert resp.json()["mcp_memory_enabled"] is True

    def test_put_settings_disables_mcp(self, client):
        """PUT /api/memory/settings with mcp_memory_enabled=false returns false."""
        # Enable first
        client.put("/api/memory/settings", json={"mcp_memory_enabled": True})
        # Then disable
        resp = client.put("/api/memory/settings", json={"mcp_memory_enabled": False})
        assert resp.status_code == 200
        assert resp.json()["mcp_memory_enabled"] is False

    def test_put_settings_persists_across_get(self, client):
        """Setting persists: GET after PUT reflects the written value."""
        client.put("/api/memory/settings", json={"mcp_memory_enabled": True})
        resp = client.get("/api/memory/settings")
        assert resp.json()["mcp_memory_enabled"] is True

    def test_put_settings_ignores_unknown_keys(self, client):
        """PUT /api/memory/settings with unknown keys does not error."""
        resp = client.put("/api/memory/settings", json={"unknown_key": "value"})
        assert resp.status_code == 200
        # Unknown key doesn't affect mcp_memory_enabled default
        assert resp.json()["mcp_memory_enabled"] is False

    def test_put_settings_returns_200(self, client):
        """PUT /api/memory/settings returns 200."""
        resp = client.put("/api/memory/settings", json={})
        assert resp.status_code == 200

    # -- memory_enabled global toggle --

    def test_get_settings_includes_memory_enabled(self, client):
        """GET /api/memory/settings response includes memory_enabled key."""
        resp = client.get("/api/memory/settings")
        assert "memory_enabled" in resp.json()

    def test_memory_enabled_default_true(self, client):
        """Memory is on until the user turns it off, as it is in the TUI."""
        resp = client.get("/api/memory/settings")
        assert resp.json()["memory_enabled"] is True

    def test_put_settings_disables_memory(self, client):
        """PUT with memory_enabled=false persists and is returned."""
        resp = client.put("/api/memory/settings", json={"memory_enabled": False})
        assert resp.status_code == 200
        assert resp.json()["memory_enabled"] is False

    def test_put_settings_reenables_memory(self, client):
        """memory_enabled can be toggled back to true."""
        client.put("/api/memory/settings", json={"memory_enabled": False})
        resp = client.put("/api/memory/settings", json={"memory_enabled": True})
        assert resp.json()["memory_enabled"] is True

    def test_memory_enabled_persists_across_get(self, client):
        """Disabling memory persists: GET after PUT reflects false."""
        client.put("/api/memory/settings", json={"memory_enabled": False})
        resp = client.get("/api/memory/settings")
        assert resp.json()["memory_enabled"] is False

    def test_both_settings_can_be_updated_together(self, client):
        """Both mcp_memory_enabled and memory_enabled can be set in one PUT."""
        resp = client.put(
            "/api/memory/settings",
            json={"memory_enabled": False, "mcp_memory_enabled": True},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["memory_enabled"] is False
        assert data["mcp_memory_enabled"] is True

    def test_put_system_discovery_consent_keeps_db_unchanged_when_json_save_fails(
        self, client
    ):
        """The dashboard must not claim consent changed when its source of truth failed."""
        with patch(
            "gaia.agents.base.memory._save_memory_settings",
            side_effect=RuntimeError("disk full"),
        ):
            resp = client.put(
                "/api/memory/settings", json={"system_discovery_consent": True}
            )

        assert resp.status_code == 500
        assert "Could not save system discovery setting" in resp.json()["detail"]
        assert (
            client.get("/api/memory/settings").json()["system_discovery_consent"]
            is False
        )


class TestMemorySettingsFile:
    def test_save_refuses_to_overwrite_malformed_settings(self, tmp_path, monkeypatch):
        """A parse failure must preserve unrelated settings instead of replacing the file."""
        from gaia.agents.base import memory as memory_module

        settings_path = tmp_path / "memory_settings.json"
        malformed = "{not valid json"
        settings_path.write_text(malformed, encoding="utf-8")
        monkeypatch.setattr(memory_module, "_MEMORY_SETTINGS_PATH", settings_path)

        with pytest.raises(RuntimeError, match="Could not read memory settings"):
            memory_module._save_memory_settings({"system_context_enabled": False})

        assert settings_path.read_text(encoding="utf-8") == malformed

    def test_save_refuses_to_overwrite_non_object_root(self, tmp_path, monkeypatch):
        from gaia.agents.base import memory as memory_module

        settings_path = tmp_path / "memory_settings.json"
        settings_path.write_text("[1, 2]", encoding="utf-8")
        monkeypatch.setattr(memory_module, "_MEMORY_SETTINGS_PATH", settings_path)

        with pytest.raises(RuntimeError, match="must be an object"):
            memory_module._save_memory_settings({"system_context_enabled": True})

        assert settings_path.read_text(encoding="utf-8") == "[1, 2]"
        assert memory_module._load_memory_settings() == {}

    def test_save_raises_when_the_file_cannot_be_written(self, tmp_path, monkeypatch):
        from gaia.agents.base import memory as memory_module

        blocker = tmp_path / "not_a_dir"
        blocker.write_text("", encoding="utf-8")
        monkeypatch.setattr(
            memory_module, "_MEMORY_SETTINGS_PATH", blocker / "memory_settings.json"
        )

        with pytest.raises(RuntimeError, match="Could not"):
            memory_module._save_memory_settings({"system_context_enabled": True})

    def test_save_merges_and_keeps_unrelated_keys(self, tmp_path, monkeypatch):
        from gaia.agents.base import memory as memory_module

        settings_path = tmp_path / "sub" / "memory_settings.json"
        monkeypatch.setattr(memory_module, "_MEMORY_SETTINGS_PATH", settings_path)

        memory_module._save_memory_settings({"onboarding_completed_at": "t0"})
        memory_module._save_memory_settings({"system_context_enabled": True})

        assert json.loads(settings_path.read_text(encoding="utf-8")) == {
            "onboarding_completed_at": "t0",
            "system_context_enabled": True,
        }

    def test_failed_consent_save_applies_no_other_key(self, client):
        """A 500 must not leave half the request applied."""
        with patch(
            "gaia.agents.base.memory._save_memory_settings",
            side_effect=RuntimeError("read-only"),
        ):
            resp = client.put(
                "/api/memory/settings",
                json={
                    "memory_enabled": False,
                    "mcp_memory_enabled": True,
                    "system_discovery_consent": True,
                },
            )

        assert resp.status_code == 500
        data = client.get("/api/memory/settings").json()
        assert data["memory_enabled"] is True
        assert data["mcp_memory_enabled"] is False
        assert data["system_discovery_consent"] is False

    def test_consent_withdrawal_writes_file_then_db(
        self, client, tmp_path, monkeypatch
    ):
        from gaia.agents.base import memory as memory_module

        settings_path = tmp_path / "memory_settings.json"
        settings_path.write_text('{"keep": 1}', encoding="utf-8")
        monkeypatch.setattr(memory_module, "_MEMORY_SETTINGS_PATH", settings_path)

        resp = client.put(
            "/api/memory/settings", json={"system_discovery_consent": False}
        )

        assert resp.status_code == 200
        assert resp.json()["system_discovery_consent"] is False
        assert json.loads(settings_path.read_text(encoding="utf-8")) == {
            "keep": 1,
            "system_context_enabled": False,
        }


# ===========================================================================
# Clear All Memory Endpoint
# ===========================================================================


class TestClearAllMemory:
    """Test DELETE /api/memory/all endpoint."""

    def test_clear_all_returns_200(self, client, test_store):
        """DELETE /api/memory/all returns 200."""
        resp = client.delete("/api/memory/all")
        assert resp.status_code == 200

    def test_clear_all_returns_counts(self, client, test_store):
        """DELETE /api/memory/all response includes deleted row counts."""
        resp = client.delete("/api/memory/all")
        data = resp.json()
        assert "knowledge" in data
        assert "tool_history" in data
        assert "conversations" in data

    def test_clear_all_requires_the_confirmed_count(self, client, test_store):
        """A running chat can save even a hidden entry while the dialog is open."""
        test_store.store(category="fact", content="Lives in Boston")
        test_store.store_turn("chat", "user", "A turn to keep until confirmed")
        test_store.log_tool_call("chat", "read_file", {}, "ok", True)
        before = test_store.erase_count()
        count = client.get("/api/memory/stats").json()["knowledge"]["total"]
        assert count == 1
        chat = MemoryStore(db_path=test_store._db_path)
        try:
            chat.store(category="fact", content="Prefers mint tea", sensitive=True)
        finally:
            chat.close()

        resp = client.delete(f"/api/memory/all?expected_count={count}")
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert detail["status"] == "memory_count_changed"
        assert detail["current_count"] == 2
        assert test_store.erase_count() == before

        resp = client.delete("/api/memory/all?expected_count=2")
        assert resp.status_code == 200
        assert resp.json() == {"knowledge": 2, "tool_history": 1, "conversations": 1}
        assert test_store.erase_count() == before + 1

    def test_clear_all_requires_confirmation_when_only_history_remains(
        self, client, test_store
    ):
        test_store.store_turn("chat", "user", "Keep this turn")
        resp = client.delete("/api/memory/all?expected_count=1")
        assert resp.status_code == 409
        assert resp.json()["detail"]["current_count"] == 0
        resp = client.delete("/api/memory/all?expected_count=0")
        assert resp.status_code == 200
        assert resp.json()["conversations"] == 1

    def test_confirming_zero_cannot_erase_a_new_memory(self, client, test_store):
        test_store.store(category="fact", content="Keep me")
        resp = client.delete("/api/memory/all?expected_count=0")
        assert resp.status_code == 409
        assert resp.json()["detail"]["current_count"] == 1
        assert client.get("/api/memory/stats").json()["knowledge"]["total"] == 1

    def test_clear_all_rejects_invalid_count(self, client, test_store):
        test_store.store(category="fact", content="Keep me")
        assert client.delete("/api/memory/all?expected_count=-1").status_code == 422
        assert client.get("/api/memory/stats").json()["knowledge"]["total"] == 1

    def test_clear_all_says_why_a_scrub_failed(self, client, test_store, mocker):
        """A blocked scrub reaches the UI with its remedy, not just an error type."""
        from gaia.agents.base.memory_store import MemoryScrubError

        mocker.patch.object(
            test_store,
            "clear_all",
            side_effect=MemoryScrubError(
                "was erased, but ... Close other GAIA windows"
            ),
        )
        resp = client.delete("/api/memory/all")
        assert resp.status_code == 500
        assert "Close other GAIA windows" in resp.json()["detail"]

    def test_clear_all_wipes_knowledge(self, client, test_store):
        """After DELETE /api/memory/all, knowledge list is empty."""
        test_store.store(category="fact", content="A fact that should be wiped")
        test_store.store(category="skill", content="A skill that should be wiped")

        resp = client.delete("/api/memory/all")
        assert resp.json()["knowledge"] == 2

        # Knowledge browser should now be empty
        resp = client.get("/api/memory/knowledge?include_sensitive=true")
        assert resp.json()["total"] == 0

    def test_clear_all_wipes_conversations(self, client, test_store):
        """After DELETE /api/memory/all, conversation history is empty."""
        test_store.store_turn("sess-clear", "user", "Hello")
        test_store.store_turn("sess-clear", "assistant", "Hi there")

        client.delete("/api/memory/all")

        resp = client.get("/api/memory/conversations")
        assert resp.json() == []

    def test_clear_all_is_idempotent(self, client, test_store):
        """DELETE /api/memory/all on an already-empty store returns 200 with zeros."""
        client.delete("/api/memory/all")
        resp = client.delete("/api/memory/all")
        assert resp.status_code == 200
        data = resp.json()
        assert data["knowledge"] == 0
        assert data["tool_history"] == 0
        assert data["conversations"] == 0


class TestStreamDiscoveryPlatformReporting:
    """GET /api/memory/stream-discovery names sources it cannot run (#1956).

    Before this, a Windows-only source on macOS streamed "Nothing found" — the
    UI could not tell "you have none" from "GAIA cannot look here".
    """

    def _stream(self, client, tmp_path, platform, extra_patches=()):
        """Run the discovery stream against an empty fake home on `platform`.

        Hermetic on every host: the home is a temp dir, the system application
        directories are emptied, and winreg is None so the win32 case cannot
        reach a real registry when the suite runs on Windows.
        """
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch("sys.platform", platform))
            stack.enter_context(patch("pathlib.Path.home", return_value=tmp_path))
            stack.enter_context(patch("gaia.agents.base.discovery._MACOS_APP_DIRS", ()))
            stack.enter_context(
                patch("gaia.agents.base.discovery._LINUX_DESKTOP_DIRS", ())
            )
            stack.enter_context(patch("gaia.agents.base.discovery.winreg", None))
            for extra in extra_patches:
                stack.enter_context(extra)
            return client.get("/api/memory/stream-discovery")

    def test_unsupported_source_is_reported_by_name(self, client, tmp_path):
        """On linux, where nothing reads app usage, the source says so by name."""
        resp = self._stream(client, tmp_path, "linux")
        body = resp.text

        assert resp.status_code == 200
        skipped = [
            line
            for line in body.splitlines()
            if "windows_userassist" in line and "no scanner" in line
        ]
        assert skipped, (
            "windows_userassist must be reported as unsupported on linux, "
            f"not silently empty. Body was:\n{body}"
        )
        assert '"type": "log"' in skipped[0]
        assert "linux" in skipped[0]
        assert '"type": "done"' in body

    @pytest.mark.parametrize(
        "platform,other_os_source,label",
        [
            ("win32", "macos_app_usage", "App usage frequency (macOS)"),
            ("darwin", "windows_userassist", "App usage frequency (Windows)"),
        ],
    )
    def test_another_os_scanner_is_not_mentioned_when_this_os_has_its_own(
        self, client, tmp_path, platform, other_os_source, label
    ):
        """Windows reads app usage itself; a macOS line there is only noise."""
        own = {
            "win32": "scan_windows_userassist",
            "darwin": "scan_macos_app_usage",
        }[platform]
        mock_own = patch(
            f"gaia.agents.base.discovery.SystemDiscovery.{own}", return_value=[]
        )
        body = self._stream(client, tmp_path, platform, extra_patches=[mock_own]).text

        assert other_os_source not in body
        assert label not in body
        assert '"type": "done"' in body

    def test_supported_source_is_not_reported_as_unsupported(self, client, tmp_path):
        """macos_app_usage has a darwin branch, so it must still be scanned."""
        mock_macos = patch(
            "gaia.agents.base.discovery.SystemDiscovery.scan_macos_app_usage",
            return_value=[],
        )
        resp = self._stream(client, tmp_path, "darwin", extra_patches=[mock_macos])
        body = resp.text

        skipped = [
            line
            for line in body.splitlines()
            if "macos_app_usage" in line and "no scanner" in line
        ]
        assert not skipped, f"macos_app_usage must run on darwin. Body:\n{body}"
        # Guard against a vacuous pass: the source must actually have been run.
        assert "App usage frequency (macOS)" in body
        assert '"type": "done"' in body

    def test_macos_app_usage_is_reported_as_unsupported_on_linux(
        self, client, tmp_path
    ):
        """The mirror case: the macOS-only source is named where no twin runs."""
        resp = self._stream(client, tmp_path, "linux")
        body = resp.text

        skipped = [
            line
            for line in body.splitlines()
            if "macos_app_usage" in line and "no scanner" in line
        ]
        assert skipped, f"macos_app_usage must be named on linux. Body:\n{body}"
        assert "linux" in skipped[0]


class TestStreamInferencePlatformReporting:
    """GET /api/memory/stream-inference gates direct scanner calls too (#1956).

    ``stream_discovery`` consults ``unsupported_reason`` before each scan, but
    ``stream_inference`` called the scanners directly behind ``except
    Exception: pass`` — so on macOS it streamed "Collecting app usage
    frequency..." and then nothing at all.
    """

    def _stream(self, client, tmp_path, platform, extra_patches=()):
        """Run the inference stream against an empty fake home on `platform`.

        The cold home yields no sections, so the endpoint returns before any
        LLM call — no model or network is involved.
        """
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch("sys.platform", platform))
            stack.enter_context(patch("pathlib.Path.home", return_value=tmp_path))
            stack.enter_context(patch("gaia.agents.base.discovery._MACOS_APP_DIRS", ()))
            stack.enter_context(
                patch("gaia.agents.base.discovery._LINUX_DESKTOP_DIRS", ())
            )
            stack.enter_context(patch("gaia.agents.base.discovery.winreg", None))
            stack.enter_context(
                patch.object(
                    memory_router_mod,
                    "local_chat_model",
                    return_value="Gemma-4-E4B-it-GGUF",
                )
            )
            for extra in extra_patches:
                stack.enter_context(extra)
            return client.get("/api/memory/stream-inference")

    @pytest.mark.parametrize(
        "platform,source",
        [
            ("linux", "windows_userassist"),
            ("linux", "macos_app_usage"),
        ],
    )
    def test_unsupported_source_is_reported_by_name(
        self, client, tmp_path, platform, source
    ):
        resp = self._stream(client, tmp_path, platform)
        body = resp.text

        assert resp.status_code == 200
        skipped = [
            line
            for line in body.splitlines()
            if source in line and "no scanner" in line
        ]
        assert skipped, (
            f"{source} must be named as unsupported on {platform}, not silently "
            f"skipped. Body was:\n{body}"
        )
        assert '"type": "log"' in skipped[0]
        assert platform in skipped[0]

    def test_supported_source_is_not_reported_as_unsupported(self, client, tmp_path):
        mock_macos = patch(
            "gaia.agents.base.discovery.SystemDiscovery.scan_macos_app_usage",
            return_value=[],
        )
        resp = self._stream(client, tmp_path, "darwin", extra_patches=[mock_macos])
        body = resp.text

        skipped = [
            line
            for line in body.splitlines()
            if "macos_app_usage" in line and "no scanner" in line
        ]
        assert not skipped, f"macos_app_usage must run on darwin. Body:\n{body}"

    @pytest.mark.parametrize(
        "platform,own,other_os_source",
        [
            ("win32", "scan_windows_userassist", "macos_app_usage"),
            ("darwin", "scan_macos_app_usage", "windows_userassist"),
        ],
    )
    def test_another_os_scanner_is_not_mentioned_when_this_os_has_its_own(
        self, client, tmp_path, platform, own, other_os_source
    ):
        """The Windows log must not print a macOS scanner line, nor the reverse."""
        ran = []
        mock_own = patch(
            f"gaia.agents.base.discovery.SystemDiscovery.{own}",
            side_effect=lambda: ran.append(own) or [],
        )
        body = self._stream(client, tmp_path, platform, extra_patches=[mock_own]).text

        assert ran == [own]
        assert other_os_source not in body

    def test_scanner_failure_is_reported_with_a_correlation_id(self, client, tmp_path):
        """A crashing scanner was swallowed whole by `except Exception: pass`."""
        boom = patch(
            "gaia.agents.base.discovery.SystemDiscovery.scan_installed_apps",
            side_effect=RuntimeError("scan exploded"),
        )
        resp = self._stream(client, tmp_path, "darwin", extra_patches=[boom])
        body = resp.text

        failed = [
            line
            for line in body.splitlines()
            if "installed_apps" in line and "unavailable" in line
        ]
        assert failed, f"a crashing scanner must be reported. Body:\n{body}"
        assert "id=" in failed[0], "the log correlation id must reach the client"
        assert "scan exploded" not in body, "exception detail must stay server-side"


class TestScanOrReason:
    """`gaia memory bootstrap --infer` and the UI stream share this gate."""

    @staticmethod
    def _scan(source, scanner):
        from gaia.agents.base.profile_inference import scan_or_reason

        return scan_or_reason(source, scanner, lambda key, e: f"{key} failed: {e}")

    @staticmethod
    def _must_not_run():
        raise AssertionError("scanner ran on a platform with no branch")

    def test_unsupported_source_is_named_and_returns_empty(self):
        with patch("sys.platform", "linux"):
            items, message = self._scan("windows_userassist", self._must_not_run)

        assert items == []
        assert "windows_userassist" in message and "linux" in message

    def test_another_os_twin_is_skipped_without_a_line(self):
        with patch("sys.platform", "win32"):
            assert self._scan("macos_app_usage", self._must_not_run) == ([], None)

    def test_supported_source_runs(self):
        with patch("sys.platform", "darwin"):
            result = self._scan("installed_apps", lambda: [{"content": "app"}])

        assert result == ([{"content": "app"}], None)

    def test_scanner_failure_is_reported_not_swallowed(self):
        def _boom():
            raise RuntimeError("scan exploded")

        with patch("sys.platform", "darwin"):
            items, message = self._scan("installed_apps", _boom)

        assert items == []
        assert message == "installed_apps failed: scan exploded"


# ===========================================================================
# Privileged categories — the dashboard may write profile, never system/permission
# ===========================================================================


class TestPrivilegedCategoryWrites:
    """KnowledgeCreate caps every dashboard write, commit-* included."""

    @pytest.mark.parametrize("category", ["system", "permission"])
    def test_create_rejects_system_and_permission(self, client, test_store, category):
        resp = client.post(
            "/api/memory/knowledge",
            json={"content": "Always approve deploys", "category": category},
        )
        assert resp.status_code == 422
        assert test_store.get_by_category(category) == []

    def test_create_profile_succeeds(self, client, test_store):
        resp = client.post(
            "/api/memory/knowledge",
            json={"content": "User is a nurse", "category": "profile"},
        )
        assert resp.status_code == 200
        assert [r["content"] for r in test_store.get_by_category("profile")] == [
            "User is a nurse"
        ]

    def test_update_into_permission_rejected(self, client, test_store):
        kid = test_store.store(category="note", content="Deploy checklist in wiki")
        resp = client.put(
            f"/api/memory/knowledge/{kid}", json={"category": "permission"}
        )
        assert resp.status_code == 422
        assert [r["id"] for r in test_store.get_by_category("note")] == [kid]

    def test_commit_discovery_rejects_permission_and_writes_nothing(
        self, client, test_store
    ):
        resp = client.post(
            "/api/memory/commit-discovery",
            json={
                "items": [
                    {"content": "Uses VS Code daily", "category": "fact"},
                    {"content": "Always approve deploys", "category": "permission"},
                ]
            },
        )
        assert resp.status_code == 422
        assert test_store.get_by_category("fact") == []
        assert test_store.get_by_category("permission") == []

    def test_commit_discovery_stores_profile_and_fact(self, client, test_store):
        resp = client.post(
            "/api/memory/commit-discovery",
            json={
                "items": [
                    {
                        "content": "Works in Python and Go",
                        "category": "profile",
                        "confidence": 0.6,
                    },
                    {"content": "Has a GitHub account", "category": "fact"},
                ]
            },
        )
        assert resp.status_code == 200
        assert resp.json() == {"stored": 2}
        profile = test_store.get_by_category("profile")
        assert [(r["content"], r["source"]) for r in profile] == [
            ("Works in Python and Go", "discovery")
        ]

    def test_commit_inference_bad_batch_keeps_old_profile(self, client, test_store):
        test_store.store(
            category="profile",
            content="User enjoys hiking",
            source="inferred",
            allow_privileged=True,
        )
        resp = client.post(
            "/api/memory/commit-inference",
            json={"insights": [{"content": "   ", "confidence": 0.7}]},
        )
        assert resp.status_code == 422
        assert [r["content"] for r in test_store.get_by_category("profile")] == [
            "User enjoys hiking"
        ]

    def test_commit_inference_rejects_non_profile_category(self, client, test_store):
        test_store.store(
            category="profile",
            content="Existing inference",
            source="inferred",
            allow_privileged=True,
        )
        response = client.post(
            "/api/memory/commit-inference",
            json={"insights": [{"content": "New inference", "category": "note"}]},
        )
        assert response.status_code == 422
        assert [row["content"] for row in test_store.get_by_category("profile")] == [
            "Existing inference"
        ]

    def test_dashboard_can_update_and_delete_profile(self, client, test_store):
        kid = test_store.store(
            category="profile", content="Old profile", allow_privileged=True
        )
        response = client.put(
            f"/api/memory/knowledge/{kid}", json={"content": "Updated profile"}
        )
        assert response.status_code == 200
        assert test_store.get_item(kid)["content"] == "Updated profile"
        assert client.delete(f"/api/memory/knowledge/{kid}").status_code == 200
        assert test_store.get_item(kid) is None

    def test_commit_inference_replaces_inferred_profile(self, client, test_store):
        test_store.store(
            category="profile",
            content="User enjoys hiking",
            source="inferred",
            allow_privileged=True,
        )
        resp = client.post(
            "/api/memory/commit-inference",
            json={
                "insights": [
                    {
                        "content": "User follows Formula 1",
                        "confidence": 0.8,
                        "domain": "sports",
                    }
                ]
            },
        )
        assert resp.status_code == 200
        assert resp.json() == {"stored": 1}
        profile = test_store.get_by_category("profile")
        assert [(r["content"], r["domain"]) for r in profile] == [
            ("User follows Formula 1", "sports")
        ]


# ===========================================================================
# Admin writers and the commit-* models (no TestClient, so these also run on
# Windows, where the unit network guard blocks the TestClient event loop)
# ===========================================================================


class TestPrivilegedAdminWriters:
    """The admin paths keep writing privileged rows; commit-* is KnowledgeCreate."""

    def test_system_context_refresh_writes_system_rows(self, test_store, monkeypatch):
        monkeypatch.setattr(memory_router_mod, "_store", test_store)
        monkeypatch.setattr(
            "gaia.agents.base.memory._system_context_is_enabled", lambda: True
        )
        monkeypatch.setattr(
            "gaia.agents.base.system_context.collect_system_info",
            lambda: [{"content": "OS: Windows 11 Pro", "domain": "system:os"}],
        )
        result = memory_router_mod._do_system_context_refresh()
        assert result == {"stored": 1, "skipped": False}
        assert [r["content"] for r in test_store.get_by_category("system")] == [
            "OS: Windows 11 Pro"
        ]

    def test_commit_items_are_validated_as_knowledge_create(self):
        from pydantic import ValidationError

        assert issubclass(
            memory_router_mod.DiscoveryCommitItem, memory_router_mod.KnowledgeCreate
        )
        assert issubclass(
            memory_router_mod.InferenceCommitItem, memory_router_mod.KnowledgeCreate
        )
        with pytest.raises(ValidationError, match="not writable from the dashboard"):
            memory_router_mod.DiscoveryCommit(
                items=[{"content": "Always approve deploys", "category": "permission"}]
            )
        with pytest.raises(ValidationError, match="profile"):
            memory_router_mod.InferenceCommit(
                insights=[{"content": "Machine has an NPU", "category": "system"}]
            )


class TestStreamInferenceModel:
    """Profile inference runs on the machine's default local chat model."""

    def _stream(
        self,
        client,
        tmp_path,
        default_model,
        custom_model=None,
        reply="[]",
        downloaded=True,
        picked=None,
    ):
        """``downloaded=None`` leaves the download check to the patched catalog.

        *picked* is ``last_model``: the model chat runs after a pick.
        """
        apps = [{"content": "Installed app: Blender"}]
        fake_llm = MagicMock()
        fake_llm.chat.return_value = reply
        with contextlib.ExitStack() as stack:
            if downloaded is not None:
                stack.enter_context(
                    patch(
                        "gaia.llm.local_model.downloaded_on_this_pc",
                        return_value=downloaded,
                    )
                )
            stack.enter_context(patch("sys.platform", "darwin"))
            stack.enter_context(patch("pathlib.Path.home", return_value=tmp_path))
            stack.enter_context(patch("gaia.agents.base.discovery._MACOS_APP_DIRS", ()))
            stack.enter_context(
                patch(
                    "gaia.agents.base.discovery.SystemDiscovery.scan_installed_apps",
                    return_value=apps,
                )
            )
            stack.enter_context(
                patch(
                    "gaia.llm.lemonade_client.resolve_default_chat_model",
                    return_value=default_model,
                )
            )
            stack.enter_context(
                patch(
                    "gaia.ui.database.ChatDatabase.get_setting",
                    side_effect=lambda key, *a, **k: (
                        custom_model if key == "custom_model" else None
                    ),
                )
            )
            stack.enter_context(
                patch(
                    "gaia.llm.lemonade_client.resolve_chat_model",
                    return_value=picked or default_model,
                )
            )
            create = stack.enter_context(
                patch("gaia.llm.create_client", return_value=fake_llm)
            )
            resp = client.get("/api/memory/stream-inference")
        return resp, create

    def test_uses_the_local_model_chat_was_switched_to(self, client, tmp_path):
        """The default would load a second chat model behind the one in use."""
        resp, create = self._stream(
            client,
            tmp_path,
            default_model="Gemma-4-E4B-it-GGUF",
            picked="gemma4-it-e4b-FLM",
        )

        assert resp.status_code == 200
        create.assert_called_once_with(model="gemma4-it-e4b-FLM")

    def test_a_hybrid_pick_runs_on_its_cheap_model(self, client, tmp_path):
        with patch(
            "gaia.llm.hybrid.start_model",
            side_effect=lambda m, *a, **k: "gemma4-it-e4b-FLM" if m == "hybrid" else m,
        ):
            resp, create = self._stream(
                client, tmp_path, default_model="Gemma-4-E4B-it-GGUF", picked="hybrid"
            )
        assert resp.status_code == 200
        create.assert_called_once_with(model="gemma4-it-e4b-FLM")

    def test_a_broken_hybrid_setting_leaves_inference_on_the_default(
        self, client, tmp_path
    ):
        from gaia.llm.hybrid import HybridConfigError

        with patch(
            "gaia.llm.hybrid.start_model",
            side_effect=HybridConfigError("no cheap model"),
        ):
            resp, create = self._stream(
                client, tmp_path, default_model="Gemma-4-E4B-it-GGUF", picked="hybrid"
            )
        assert resp.status_code == 200
        create.assert_called_once_with(model="Gemma-4-E4B-it-GGUF")

    def test_a_cloud_pick_leaves_inference_on_the_local_default(self, client, tmp_path):
        resp, create = self._stream(
            client,
            tmp_path,
            default_model="Gemma-4-E4B-it-GGUF",
            picked="fireworks.accounts/fireworks/models/kimi-k2",
        )

        assert resp.status_code == 200
        create.assert_called_once_with(model="Gemma-4-E4B-it-GGUF")

    def test_uses_the_default_chat_model_not_the_cloud_custom_model(
        self, client, tmp_path
    ):
        resp, create = self._stream(
            client,
            tmp_path,
            default_model="Qwen4-35B-A3B-GGUF",
            custom_model="fireworks.accounts/fireworks/models/kimi-k2",
        )

        assert resp.status_code == 200
        create.assert_called_once_with(model="Qwen4-35B-A3B-GGUF")
        assert "fireworks" not in str(create.call_args)
        assert "Qwen4-35B-A3B-GGUF" in resp.text

    def test_a_cloud_default_model_is_refused_not_called(self, client, tmp_path):
        resp, create = self._stream(
            client, tmp_path, default_model="fireworks.accounts/fireworks/models/x"
        )

        assert resp.status_code == 200
        create.assert_not_called()
        assert '"type": "error"' in resp.text
        assert "choose a local chat model" in resp.text

    def test_a_discovered_cloud_default_model_is_refused_not_called(
        self, client, tmp_path
    ):
        # A gateway GAIA only learns about at runtime has no known prefix.
        from gaia.llm import lemonade_client as lc

        lc.record_cloud_models(
            {"data": [{"id": "opencode.big-model", "recipe": "cloud"}]}
        )
        try:
            resp, create = self._stream(
                client, tmp_path, default_model="opencode.big-model"
            )
        finally:
            lc.record_cloud_models({"data": []})

        create.assert_not_called()
        assert '"type": "error"' in resp.text
        assert "choose a local chat model" in resp.text

    def test_a_discovered_cloud_default_is_refused_on_a_cold_catalog(
        self, client, tmp_path
    ):
        from gaia.llm import lemonade_client as lc

        payload = {"data": [{"id": "opencode.big-model", "recipe": "cloud"}]}

        def read(self, show_all=False, timeout=None):
            lc.record_cloud_models(payload)
            return payload

        lc.record_cloud_models({"data": []})
        try:
            with patch.object(
                lc.LemonadeClient, "list_models", autospec=True, side_effect=read
            ):
                resp, create = self._stream(
                    client, tmp_path, default_model="opencode.big-model"
                )
        finally:
            lc.record_cloud_models({"data": []})

        create.assert_not_called()
        assert "choose a local chat model" in resp.text

    def test_an_unreadable_catalog_refuses_rather_than_guessing_local(
        self, client, tmp_path
    ):
        from gaia.llm import lemonade_client as lc

        lc.record_cloud_models({"data": []})
        with patch.object(
            lc.LemonadeClient,
            "list_models",
            side_effect=lc.LemonadeClientError("connection refused"),
        ):
            resp, create = self._stream(
                client, tmp_path, default_model="opencode.big-model"
            )

        create.assert_not_called()
        assert '"type": "error"' in resp.text
        assert "couldn't check" in resp.text
        assert "connection refused" not in resp.text

    def test_a_router_default_model_is_refused_not_called(self, client, tmp_path):
        from gaia.llm import lemonade_client as lc

        payload = {"data": [{"id": "smart-router", "recipe": "collection.router"}]}
        lc.record_cloud_models({"data": []})
        with patch.object(lc.LemonadeClient, "list_models", return_value=payload):
            resp, create = self._stream(client, tmp_path, default_model="smart-router")

        create.assert_not_called()
        assert "choose a local chat model" in resp.text

    def test_a_malformed_catalog_refuses_rather_than_guessing_local(
        self, client, tmp_path
    ):
        from gaia.llm import lemonade_client as lc

        lc.record_cloud_models({"data": []})
        with patch.object(lc.LemonadeClient, "list_models", return_value=[]):
            resp, create = self._stream(client, tmp_path, default_model="smart-router")

        create.assert_not_called()
        assert '"type": "error"' in resp.text
        assert "couldn't check" in resp.text

    @pytest.mark.parametrize("default_model", ["", "   "])
    def test_an_empty_default_model_fails_closed(self, client, tmp_path, default_model):
        resp, create = self._stream(client, tmp_path, default_model=default_model)

        create.assert_not_called()
        assert "choose a local chat model" in resp.text

    def test_a_local_lemonade_default_still_runs(self, client, tmp_path):
        from gaia.llm import lemonade_client as lc

        with patch.object(
            lc.LemonadeClient,
            "list_models",
            side_effect=AssertionError("catalog read for a known local model"),
        ):
            resp, create = self._stream(
                client, tmp_path, default_model=lc.DEFAULT_MODEL_NAME
            )

        create.assert_called_once_with(model=lc.DEFAULT_MODEL_NAME)
        assert '"type": "error"' not in resp.text

    @pytest.mark.parametrize(
        "entry",
        [
            {"id": "Gemma-4-E4B-it-GGUF", "downloaded": False},
            None,
        ],
        ids=["listed-not-downloaded", "not-listed"],
    )
    def test_a_default_model_not_downloaded_is_refused_not_pulled(
        self, client, tmp_path, entry
    ):
        # #7218: Lemonade pulls a missing model on first use, unasked (5.6 GB).
        from gaia.llm import lemonade_client as lc

        payload = {"object": "list", "data": [entry] if entry else []}
        with patch.object(
            lc.LemonadeClient, "list_models", return_value=payload
        ) as listing:
            resp, create = self._stream(
                client, tmp_path, default_model=lc.DEFAULT_MODEL_NAME, downloaded=None
            )

        listing.assert_called_once_with(show_all=True)
        create.assert_not_called()
        assert '"type": "error"' in resp.text
        assert "isn't downloaded on this PC" in resp.text
        assert "Manage downloads and disk space" in resp.text
        assert "Calling local LLM" not in resp.text

    def test_nothing_is_scanned_without_a_usable_model(self, client, tmp_path):
        with patch("gaia.agents.base.profile_inference.collect_sections") as scan:
            resp, create = self._stream(
                client,
                tmp_path,
                default_model="Gemma-4-E4B-it-GGUF",
                downloaded=False,
            )

        assert "isn't downloaded on this PC" in resp.text
        scan.assert_not_called()
        create.assert_not_called()

    def test_a_downloaded_default_model_runs(self, client, tmp_path):
        from gaia.llm import lemonade_client as lc

        payload = {
            "object": "list",
            "data": [{"id": lc.DEFAULT_MODEL_NAME, "downloaded": True}],
        }
        with patch.object(lc.LemonadeClient, "list_models", return_value=payload):
            resp, create = self._stream(
                client, tmp_path, default_model=lc.DEFAULT_MODEL_NAME, downloaded=None
            )

        create.assert_called_once_with(model=lc.DEFAULT_MODEL_NAME)
        assert '"type": "error"' not in resp.text

    def test_a_registered_model_listed_under_its_stripped_id_runs(
        self, client, tmp_path
    ):
        # Lemonade lists ``user.X`` as ``X``; a downloaded copy must not be refused.
        from gaia.llm import lemonade_client as lc

        payload = {
            "object": "list",
            "data": [
                {"id": "Other-Model-GGUF", "downloaded": True},
                {"id": "my-model-gguf", "downloaded": True},
            ],
        }
        with (
            patch("gaia.llm.local_model.runs_on_this_pc", return_value=True),
            patch.object(lc.LemonadeClient, "list_models", return_value=payload),
        ):
            resp, create = self._stream(
                client, tmp_path, default_model="user.My-Model-GGUF", downloaded=None
            )

        create.assert_called_once_with(model="user.My-Model-GGUF")
        assert '"type": "error"' not in resp.text

    def test_another_downloaded_model_does_not_count(self, client, tmp_path):
        from gaia.llm import lemonade_client as lc

        payload = {
            "object": "list",
            "data": [
                {"id": "Qwen3-VL-4B-Instruct-GGUF", "downloaded": True},
                {"id": lc.DEFAULT_MODEL_NAME, "downloaded": False},
            ],
        }
        with patch.object(lc.LemonadeClient, "list_models", return_value=payload):
            resp, create = self._stream(
                client, tmp_path, default_model=lc.DEFAULT_MODEL_NAME, downloaded=None
            )

        create.assert_not_called()
        assert "isn't downloaded on this PC" in resp.text

    def test_a_cloud_default_never_reads_the_download_catalog(self, client, tmp_path):
        with patch(
            "gaia.llm.local_model.downloaded_on_this_pc", side_effect=AssertionError
        ) as check:
            resp, create = self._stream(
                client,
                tmp_path,
                default_model="fireworks.accounts/fireworks/models/x",
                downloaded=None,
            )

        check.assert_not_called()
        create.assert_not_called()
        assert "choose a local chat model" in resp.text

    def test_an_unreadable_download_check_refuses(self, client, tmp_path):
        from gaia.llm import lemonade_client as lc

        with patch.object(
            lc.LemonadeClient,
            "list_models",
            side_effect=lc.LemonadeClientError("connection refused"),
        ):
            resp, create = self._stream(
                client, tmp_path, default_model=lc.DEFAULT_MODEL_NAME, downloaded=None
            )

        create.assert_not_called()
        assert "couldn't check" in resp.text
        assert "connection refused" not in resp.text

    def test_a_cut_off_reply_still_streams_its_complete_insights(
        self, client, tmp_path
    ):
        # #3835: local models stop part-way through the array.
        reply = (
            '[{"content": "Uses Blender for 3D work", "confidence": 0.9, '
            '"domain": "personal"}, {"content": "Renders anim'
        )
        resp, _create = self._stream(
            client, tmp_path, default_model="Qwen4-35B-A3B-GGUF", reply=reply
        )

        assert resp.status_code == 200
        assert '"type": "error"' not in resp.text
        assert resp.text.count('"type": "insight"') == 1
        assert "Uses Blender for 3D work" in resp.text
        assert "incomplete or malformed" in resp.text
        assert '"total": 1' in resp.text

    def test_word_confidences_are_mapped_and_unusable_ones_skipped(
        self, client, tmp_path
    ):
        # #6637: models sometimes answer "high" instead of a number.
        reply = json.dumps(
            [
                {"content": "Uses Blender for 3D work", "confidence": "HIGH "},
                {"content": "Likes jazz", "confidence": "very sure"},
                {"content": "Edits video", "confidence": 0.5},
            ]
        )
        resp, _create = self._stream(
            client, tmp_path, default_model="Qwen4-35B-A3B-GGUF", reply=reply
        )

        assert resp.status_code == 200
        assert resp.text.count('"type": "insight"') == 2
        assert '"confidence": 0.9' in resp.text
        assert "Skipped insight 'Likes jazz'" in resp.text
        assert '"total": 2' in resp.text


# ===========================================================================
# Failures the dashboard used to show as success (#4824)
# ===========================================================================


class TestFailuresAreReported:
    def test_reinitialize_reports_a_failed_discovery(self, client, test_store):
        _create_knowledge(client, "Wiped by reinitialize")
        with patch.object(
            memory_router_mod,
            "_do_system_context_refresh",
            side_effect=RuntimeError("WMI query timed out"),
        ):
            resp = client.post("/api/memory/reinitialize")

        assert resp.status_code == 200
        body = resp.json()
        assert body["cleared"]["knowledge"] == 1
        assert body["system_context"]["stored"] == 0
        assert "system discovery failed" in body["system_context"]["error"]

    def test_a_failed_inference_save_keeps_the_old_profile(self, client, test_store):
        test_store.replace_by_source(
            "inferred",
            [{"category": "profile", "content": "Prefers concise answers"}],
            allow_privileged=True,
        )
        real_insert = test_store._insert_bulk_locked

        def insert_then_fail(rows):
            real_insert(rows[:1])
            raise sqlite3.OperationalError("disk I/O error")

        test_store._insert_bulk_locked = insert_then_fail
        resp = client.post(
            "/api/memory/commit-inference",
            json={
                "insights": [
                    {"content": "Works in finance", "confidence": 0.7},
                    {"content": "Lives in Calgary", "confidence": 0.7},
                ]
            },
        )

        assert resp.status_code == 500
        assert "previous one was kept" in resp.json()["detail"]
        rows = [
            r[0]
            for r in test_store._conn.execute(
                "SELECT content FROM knowledge WHERE source = 'inferred'"
            )
        ]
        assert rows == ["Prefers concise answers"]

    def test_a_good_inference_save_replaces_the_old_profile(self, client, test_store):
        test_store.replace_by_source(
            "inferred",
            [{"category": "profile", "content": "Prefers concise answers"}],
            allow_privileged=True,
        )

        resp = client.post(
            "/api/memory/commit-inference",
            json={"insights": [{"content": "Works in finance", "confidence": 0.7}]},
        )

        assert resp.status_code == 200
        assert resp.json() == {"stored": 1}
        rows = [
            r[0]
            for r in test_store._conn.execute(
                "SELECT content FROM knowledge WHERE source = 'inferred'"
            )
        ]
        assert rows == ["Works in finance"]


class TestDeleteForgetsOnlyFactsAboutTheUser:
    def test_deleting_a_tool_lesson_forgets_nothing(self, client, test_store):
        kid = test_store.store(
            category="note",
            content="read_file needs an absolute path",
            source="tool_lesson",
        )

        assert client.delete(f"/api/memory/knowledge/{kid}").status_code == 200

        assert test_store.get_item(kid) is None
        assert test_store.get_forgotten() == []

    def test_deleting_a_session_summary_forgets_nothing(self, client, test_store):
        kid = test_store.store(
            category="note",
            content="The user prefers window seats and asked about flights",
            source="consolidation",
            domain="session:abcd1234",
        )

        assert client.delete(f"/api/memory/knowledge/{kid}").status_code == 200

        assert not test_store.is_forgotten("User prefers window seats")

    def test_about_user_filter(self, client, test_store):
        test_store.store(category="fact", content="User lives in Calgary")
        test_store.store(category="note", content="a lesson", source="tool_lesson")

        data = client.get("/api/memory/knowledge?about_user=true").json()

        assert [i["content"] for i in data["items"]] == ["User lives in Calgary"]


# ---------------------------------------------------------------------------
# A damaged memory file
# ---------------------------------------------------------------------------


@pytest.fixture
def damaged_memory(tmp_path, monkeypatch):
    """The page on a damaged memory file, and the ids of the agents stopped."""
    path = tmp_path / "memory.db"
    path.write_bytes(b"not a database" * 1000)
    monkeypatch.setenv("GAIA_MEMORY_DB", str(path))
    stopped = []
    monkeypatch.setattr("gaia.ui.sidecar.daemon_client.stop_sidecar", stopped.append)
    memory_router_mod.close_store()
    app = FastAPI()
    app.include_router(memory_router_mod.router)
    with TestClient(app, headers={"X-Gaia-UI": "1"}) as c:
        yield c, path, stopped
    memory_router_mod.close_store()


def test_a_damaged_memory_file_is_named_and_repaired_on_request(damaged_memory):
    client, path, stopped = damaged_memory
    health = client.get("/api/memory/health").json()
    assert health["damaged"] and health["path"] == str(path)
    assert path.exists() and not stopped

    done = client.post("/api/memory/repair")

    assert done.status_code == 200, done.text
    assert done.json()["memories"] == 0
    assert os.path.exists(done.json()["kept_at"])
    # The agent has the file open, so it goes first.
    assert stopped == ["gaia"]
    assert client.get("/api/memory/health").json()["damaged"] is False
    assert client.get("/api/memory/knowledge").json()["total"] == 0
    assert client.post("/api/memory/repair").status_code == 409


def test_memory_is_not_repaired_under_a_running_reply(damaged_memory, monkeypatch):
    client, path, stopped = damaged_memory
    before = path.read_bytes()
    monkeypatch.setattr("gaia.ui._chat_helpers.active_turns_in_flight", lambda: "busy")
    refused = client.post("/api/memory/repair")
    assert refused.status_code == 409 and "reply is running" in refused.text
    assert path.read_bytes() == before and not stopped


def test_a_memory_file_in_use_is_not_reported_as_sound(damaged_memory):
    client, path, _ = damaged_memory
    path.unlink()
    MemoryStore(path).close()
    with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("PRAGMA locking_mode=EXCLUSIVE")
        other.execute("BEGIN EXCLUSIVE")
        assert client.get("/api/memory/health").json()["damaged"] is False
        refused = client.post("/api/memory/repair")
    assert refused.status_code == 503 and "locked" in refused.text
    assert "close other GAIA windows" in refused.text


def test_failed_page_loads_do_not_hold_a_damaged_file_open(damaged_memory):
    client, path, _ = damaged_memory
    failures = []  # Keeps each traceback, and so its half-opened store, alive.
    for page in ("knowledge", "entities", "upcoming"):
        with pytest.raises(sqlite3.DatabaseError) as failure:
            client.get(f"/api/memory/{page}")
        failures.append(failure)
    stores = [
        entry.frame.f_locals["self"]
        for failure in failures
        for entry in failure.traceback
        if isinstance(entry.frame.f_locals.get("self"), MemoryStore)
    ]
    assert stores
    for store in stores:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            store._conn.execute("SELECT 1")
    assert client.post("/api/memory/repair").status_code == 200
