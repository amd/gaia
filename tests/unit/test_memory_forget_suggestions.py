# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Possible rewordings stay active unless the user reviews that exact row."""

import struct

import pytest

from gaia.agents.base.memory_store import MemoryStore


@pytest.fixture
def store(tmp_path):
    db = MemoryStore(db_path=tmp_path / "memory.db")
    yield db
    db.close()


@pytest.mark.parametrize(
    "first,second,offer",
    [
        ("My cat is named Pickle", "I have a cat called Pickle", True),
        ("My cat's name is Pickle", "My cat is called Pickle", True),
        ("I live in Calgary", "I’m based in Calgary, Alberta", True),
        ("User lives in New York", "I'm based in New York", True),
        ("I live in Calgary", "Flew to Calgary", False),
        ("I live in Calgary", "My sister lives in Calgary", False),
        ("I live in Calgary", "I work in Calgary", False),
        ("I live in Calgary", "I was based in Calgary", False),
        ("I live in Calgary", "I'm not based in Calgary", False),
        ("I live in Calgary", "I'm based in Calgary, not anymore", False),
        ("I live in Calgary", "I'm based in Calgary, work in Toronto", False),
        ("My cat is named Pickle", "I love pickles", False),
        ("My cat is named Pickle", "My dog is called Pickle", False),
        ("My cat is named Pickle", "My cat is called Pepper", False),
        ("My cat is named Pickle", "My sister has a cat called Pickle", False),
        ("My cat is named Pickle", "My cat is not called Pickle", False),
        ("I am allergic to mango", "I am not allergic to mango", False),
        ("I pay Alex for lunch", "Alex pays me for lunch", False),
        ("I like green apples", "I dislike green apples", False),
        ("I pay 120 for classes", "I pay 150 for classes", False),
        ("I write software in C++", "I write software in C#", False),
        ("I keep the freezer at -5", "I keep the freezer at 5", False),
    ],
)
@pytest.mark.parametrize("reverse", [False, True])
def test_review_pairs(store, first, second, offer, reverse):
    if reverse:
        first, second = second, first
    a = store.store(category="fact", content=first)
    b = store.store(category="note", content=second)
    assert not store.copies_of(a)
    gone, copies, suggestions = store.forget_for_review(a)
    assert gone.ids == [a] and not copies
    assert [s["id"] for s in suggestions] == ([b] if offer else [])
    assert store.get_item(b)["content"] == second


@pytest.mark.parametrize(
    "second_vector,offer",
    [
        (struct.pack("ff", 0.86, 0.51), True),
        (struct.pack("ff", 0.84, 0.54), False),
        (struct.pack("ff", 0, 0), False),
        (struct.pack("ff", float("nan"), 1), False),
        (struct.pack("fff", 1, 0, 0), False),
        (b"bad", False),
        (None, False),
    ],
)
def test_stored_vectors_only_support_matching_terms(store, second_vector, offer):
    a = store.store(category="fact", content="I prefer green apples")
    b = store.store(category="note", content="I prefer green apple")
    c = store.store(category="note", content="I dislike green apples")
    for kid in [a, c]:
        store.store_embedding(kid, struct.pack("ff", 1, 0))
    if second_vector:
        store.store_embedding(b, second_vector)
    gone, _, suggestions = store.forget_for_review(a)
    assert gone.ids == [a]
    assert [s["id"] for s in suggestions] == ([b] if offer else [])
    assert store.get_item(b) and store.get_item(c)


@pytest.mark.parametrize(
    "extra",
    [
        {"context": "work"},
        {"entity": "person:Sam"},
        {"source": "tool_lesson"},
        {"source": "consolidation", "domain": "session:123"},
        {"category": "reminder"},
        {"category": "profile", "allow_privileged": True},
    ],
)
def test_reviews_only_plain_user_facts_in_the_same_scope(store, extra):
    a = store.store(category="fact", content="I live in Calgary")
    b = store.store(**{"category": "note", "content": "I'm based in Calgary", **extra})
    gone, _, suggestions = store.forget_for_review(a)
    assert gone.ids == [a] and not suggestions
    assert store.get_item(b)


def test_confirmation_cannot_erase_an_unseen_copy_or_another_suggestion(store):
    a = store.store(category="fact", content="I live in Calgary")
    b = store.store(category="note", content="I'm based in Calgary")
    c = store.store(category="preference", content="I reside in Calgary")
    _, _, suggestions = store.forget_for_review(a)
    revisions = {s["id"]: s["revision"] for s in suggestions}
    assert set(revisions) == {b, c}
    unseen = store.store(category="fact", content="I'm based in Calgary (for work)")
    assert store.forget_suggestion(c, revisions[b]) is None
    assert store.forget_suggestion(b, revisions[b])["id"] == b
    assert store.forget_suggestion(b, revisions[b]) is None
    assert store.get_item(c) and store.get_item(unseen)


def test_a_sensitive_forget_offers_no_rows_or_undo_text(store):
    a = store.store(category="fact", content="I live in Calgary", sensitive=True)
    store.store(category="note", content="I'm based in Calgary, Alberta")
    gone, copies, suggestions = store.forget_for_review(a)
    assert gone.sensitive and not copies and not suggestions


def test_new_history_invalidates_the_offer(store):
    a = store.store(category="fact", content="I live in Calgary")
    b = store.store(category="note", content="I'm based in Calgary")
    _, _, (offer,) = store.forget_for_review(a)
    old = store.store(category="fact", content="I lived in Toronto", sensitive=True)
    assert store.update(old, superseded_by=b)
    assert store.forget_suggestion(b, offer["revision"]) is None
    assert store.get_item(b) and store.get_item(old)
