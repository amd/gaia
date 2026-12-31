# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A memory the user forgot is not learned again from old conversations (#4730).

``forget`` deleted the row, but the conversation that stated the fact stayed in
the log, and consolidation later distilled it into a "new" memory. Forgetting
now records what was forgotten and when. Consolidation is told what the user
forgot after a window was said and drops any item that repeats it; extraction
does the same for a turn queued before the forget. Something the user says
*after* forgetting is the user telling GAIA again, and is learned. Runs
against a real ``MemoryStore``; only the model is stubbed.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import List
from unittest.mock import MagicMock

import pytest

from gaia.agents.base.memory import MemoryMixin
from gaia.agents.base.memory_store import _SCHEMA_VERSION, MemoryStore

FACT = "User's favourite colour is teal"


def _iso(days_ago: float = 0) -> str:
    return (datetime.now().astimezone() - timedelta(days=days_ago)).isoformat()


class _Host(MemoryMixin):
    def __init__(self, store: MemoryStore, replies: List[str]):
        self._memory_store = store
        self._memory_context = "global"
        self._memory_session_id = "s-now"
        self._auto_extract_enabled = True
        self._original_user_input = None
        self._vector_index = None  # no embedder, so no vector index
        self._vector_id_map = []
        self.prompts: List[str] = []
        replies_iter = iter(replies)

        def send_messages(messages, **kwargs):
            self.prompts.append(messages[0]["content"])
            return MagicMock(text=next(replies_iter), finish_reason="stop")

        self.chat = MagicMock()
        self.chat.send_messages.side_effect = send_messages
        self.register_memory_tools()

    def _embed_text(self, text):
        raise RuntimeError("no embedder in unit tests")

    def _hybrid_search(self, query, **kwargs):
        return []


@pytest.fixture
def store(tmp_path):
    db = MemoryStore(db_path=tmp_path / "memory.db")
    yield db
    db.close()


def _tool(name):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    return _TOOL_REGISTRY[name]["function"]


def _contents(store: MemoryStore) -> List[str]:
    return [
        r[0]
        for r in store._conn.execute(
            "SELECT content FROM knowledge WHERE category != 'note'"
        )
    ]


def _add_op(content: str) -> str:
    return json.dumps(
        [
            {
                "op": "add",
                "category": "preference",
                "content": content,
                "grounded": "user",
            }
        ]
    )


def _old_session(store: MemoryStore, session_id: str, days_ago: float) -> None:
    for i in range(6):
        role = "user" if i % 2 == 0 else "assistant"
        text = (
            "My favourite colour is teal, please remember it"
            if role == "user"
            else "I'll remember that."
        )
        store.store_turn(session_id, role, text)
    with store._lock:
        store._conn.execute(
            "UPDATE conversations SET timestamp = ? WHERE session_id = ?",
            (_iso(days_ago), session_id),
        )
        store._conn.commit()


def _forget_fact(store: MemoryStore, days_ago: float = 0) -> None:
    store.forget(store.store(category="preference", content=FACT, source="tool"))
    if days_ago:
        with store._lock:
            store._conn.execute(
                "UPDATE forgotten SET forgotten_at = ?", (_iso(days_ago),)
            )
            store._conn.commit()


CONSOLIDATED = json.dumps(
    {
        "summary": "The user shared a colour preference.",
        "knowledge": [{"category": "preference", "content": FACT}],
    }
)


class TestStoreLevel:
    def test_forget_deletes_and_remembers_it_was_forgotten(self, store):
        kid = store.store(category="preference", content=FACT, source="llm_extract")

        assert store.forget(kid) is True

        assert store.get_item(kid) is None
        assert store.get_forgotten() == [FACT]
        assert store.is_forgotten(FACT)
        assert store.is_forgotten("The user's favorite color is teal")
        assert not store.is_forgotten("User lives in Calgary")

    def test_only_what_was_said_before_the_forget_is_covered(self, store):
        before = _iso(1)
        _forget_fact(store)
        after = _iso(-1)
        at = store._conn.execute("SELECT forgotten_at FROM forgotten").fetchone()[0]

        assert store.is_forgotten(FACT, said_before=at), "same tick still counts"

        assert store.is_forgotten(FACT, said_before=before)
        assert not store.is_forgotten(FACT, said_before=after)
        assert store.get_forgotten(said_before=after) == []

    def test_plain_delete_is_not_a_forget(self, store):
        """Extraction deletes a memory newer information replaced — not a forget."""
        store.delete(store.store(category="preference", content=FACT))

        assert store.get_forgotten() == []

    def test_forget_of_a_missing_row_is_false(self, store):
        assert store.forget("no-such-id") is False
        assert store.get_forgotten() == []

    def test_clear_all_drops_the_forgotten_list(self, store):
        _forget_fact(store)

        store.clear_all()

        assert store.get_forgotten() == []

    def test_a_v5_database_migrates_to_the_current_schema(self, tmp_path):
        path = tmp_path / "old.db"
        MemoryStore(db_path=path).close()
        conn = sqlite3.connect(path)
        conn.execute("DROP TABLE forgotten")
        conn.execute("UPDATE schema_version SET version = 5")
        conn.commit()
        conn.close()

        db = MemoryStore(db_path=path)
        try:
            version = db._conn.execute("SELECT version FROM schema_version").fetchone()
            assert version[0] == _SCHEMA_VERSION
            db.forget(db.store(category="fact", content="User has a cat named Miso"))
            assert db.is_forgotten("User has a cat named Miso")
        finally:
            db.close()


class TestConsolidation:
    def test_an_old_conversation_does_not_bring_it_back(self, store):
        """The #4730 path: stated, forgotten later, then the session is distilled."""
        _old_session(store, "s-old", days_ago=30)
        _forget_fact(store, days_ago=10)
        host = _Host(store, [CONSOLIDATED])

        result = host.consolidate_old_sessions()

        assert result["windows"] == 1
        assert result["extracted_items"] == 0
        assert FACT not in _contents(store)
        # Told up front, so a reworded copy is skipped too.
        assert ("leave them out of the summary:\n- " + FACT) in host.prompts[0]

    def test_a_summary_that_repeats_it_is_not_stored(self, store):
        _old_session(store, "s-old", days_ago=30)
        _forget_fact(store, days_ago=10)
        reply = json.dumps(
            {
                "summary": "The user said their favourite colour is teal.",
                "knowledge": [],
            }
        )
        host = _Host(store, [reply])

        result = host.consolidate_old_sessions()

        assert result["windows"] == 1
        notes = store._conn.execute(
            "SELECT content FROM knowledge WHERE category = 'note'"
        ).fetchall()
        assert notes == []

    def test_a_conversation_after_the_forget_is_learned(self, store):
        """Saying it again after forgetting is telling GAIA again."""
        _forget_fact(store, days_ago=30)
        _old_session(store, "s-later", days_ago=20)
        host = _Host(store, [CONSOLIDATED])

        result = host.consolidate_old_sessions()

        assert result["extracted_items"] == 1
        assert FACT in _contents(store)
        assert "forget these" not in host.prompts[0]


class TestExtraction:
    def test_a_turn_queued_before_the_forget_does_not_store_it(self, store):
        host = _Host(store, [_add_op(FACT)])
        # A turn in flight holds the queued job, so the forget lands first,
        # and the turn is pinned a second back so the order never rests on
        # two clock reads.
        host._note_user_turn_started()
        host._turn_said_at = _iso(1 / 86400)
        host._after_process_query(
            "Please remember that my favourite colour is teal", "Noted."
        )
        _forget_fact(store)
        host._note_user_turn_finished()

        assert host.wait_for_memory_extraction(timeout=10)

        assert _contents(store) == []

    def test_saying_it_again_after_forgetting_stores_it(self, store):
        _forget_fact(store)
        host = _Host(store, [_add_op(FACT)])

        host._after_process_query(
            "Actually, please remember my favourite colour is teal after all", "Noted."
        )
        assert host.wait_for_memory_extraction(timeout=10)

        assert _contents(store) == [FACT]

    def test_the_forget_tool_records_it(self, store):
        _Host(store, [])
        kid = _tool("remember")(fact=FACT, category="preference")["knowledge_id"]

        assert _tool("forget")(kid)["status"] == "removed"

        assert store.get_forgotten() == [FACT]
        # remember still works afterwards: the user is asking again.
        assert _tool("remember")(fact=FACT, category="preference")["status"] == "stored"


class TestMatching:
    @pytest.mark.parametrize(
        "forgotten, new, same",
        [
            (FACT, "The user's favorite color is teal", True),
            ("The user lives in Calgary.", "User lives in Calgary", True),
            # Sharing a word or two is not the same memory.
            ("User prefers dark mode", "User prefers dark roast coffee", False),
            ("User has a dog", "User's dog Max is allergic to chicken", False),
            ("User's wife works at AMD", "User works at AMD in Markham", False),
            ("User's setting is -5", "User's setting is 5", False),
            ("User knows C++", "User knows C", False),
            ("User knows C#", "User knows C", False),
            ("User's setting is +1", "User's setting is 1", False),
            # Date/phone/range separators stay format-insensitive for forget.
            ("User's birthday is 1990-05-14", "User's birthday is 1990/05/14", True),
            ("User's phone is 555-1234", "User's phone number is 555 1234", True),
            ("User's range is 10-12", "User's range is 10 to 12", True),
        ],
    )
    def test_same_memory(self, store, forgotten, new, same):
        store.forget(store.store(category="fact", content=forgotten))

        assert store.is_forgotten(new) is same

    def test_a_summary_must_contain_the_fact_to_repeat_it(self, store):
        store.forget(store.store(category="fact", content="The user lives in Calgary."))

        assert store.mentions_forgotten(
            "The user asked for lunch spots and said they live in Calgary."
        )
        assert not store.mentions_forgotten(
            "The user asked for lunch spots near their downtown Calgary office."
        )

    def test_teaching_it_again_on_purpose_unforgets_it(self, store):
        _forget_fact(store)

        store.store(category="preference", content=FACT, source="llm_extract")
        assert store.get_forgotten() == [FACT]

        store.store(category="preference", content=FACT, source="user")
        assert store.get_forgotten() == []

    def test_a_sensitive_memory_keeps_only_its_stems(self, store):
        secret = "User's bank PIN hint is the dog's birthday"
        store.forget(store.store(category="fact", content=secret, sensitive=True))

        kept = store._conn.execute("SELECT content FROM forgotten").fetchone()[0]
        assert "PIN" not in kept and "birthday" not in kept
        assert store.get_forgotten() == []  # never put in a prompt
        assert store.is_forgotten(secret)

    def test_a_sensitive_tombstone_blocks_relearning_after_reopening(self, tmp_path):
        secret = "User's bank PIN hint is the dog's birthday"
        path = tmp_path / "memory.db"
        store = MemoryStore(db_path=path)
        store.forget(store.store(category="fact", content=secret, sensitive=True))
        kept = store._conn.execute(
            "SELECT content, category, sensitive FROM forgotten"
        ).fetchone()
        # The same stems gaiacpp stores, asserted in its MemoryStoreTest suite.
        assert kept == ("bank birt dog' hint pin", "fact", 1)
        store.close()

        reopened = MemoryStore(db_path=path)
        try:
            assert reopened.is_forgotten(secret)
            assert reopened.is_forgotten("The dog's birthday is the bank PIN hint")
            assert not reopened.is_forgotten("User's favourite colour is teal")
            assert reopened.get_forgotten() == []
        finally:
            reopened.close()


class TestForgetInTheSameChat:
    def test_consolidation_honours_a_forget_later_in_the_window(self, store):
        """'I live in Paris' ... a few turns on ... 'forget where I live'."""
        for i in range(6):
            role = "user" if i % 2 == 0 else "assistant"
            store.store_turn("s-paris", role, f"turn {i}: my favourite colour is teal")
        rows = store._conn.execute(
            "SELECT id FROM conversations WHERE session_id = 's-paris' ORDER BY id"
        ).fetchall()
        with store._lock:
            for n, (row_id,) in enumerate(rows):
                store._conn.execute(
                    "UPDATE conversations SET timestamp = ? WHERE id = ?",
                    (_iso(30 - n * 0.01), row_id),
                )
            store._conn.commit()
        # Forgotten between the window's first and last turns.
        _forget_fact(store, days_ago=29.975)
        host = _Host(store, [CONSOLIDATED])

        host.consolidate_old_sessions()

        assert FACT not in _contents(store)

    def test_extraction_honours_a_forget_made_during_the_same_turn(self, store):
        host = _Host(store, [_add_op(FACT)])
        host._turn_said_at = _iso(1 / 86400)  # the turn began a second ago
        _forget_fact(store)  # ...and its forget tool ran before it ended

        host._after_process_query(
            "Please forget my favourite colour is teal, thanks", "Forgotten."
        )
        assert host.wait_for_memory_extraction(timeout=10)

        assert _contents(store) == []


@pytest.mark.parametrize(
    "secret, stems",
    [
        ("Кодовое слово для шкафчика: фиалка", "для кодо слов фиал шкаф"),
        ("Schwester Zoë wohnt in Köln", "köln schw wohn zoë"),
        ("Zoe\u0308 Pen\u0303a", "pen peña zoe zoë"),
        ("暗号は紫罗兰", "号は 暗号 紫罗 罗兰 は紫"),
        ("كلمةُ سرّ", "كلمة"),
        ("کیف قرمز", "كيف قرمز"),
        ("My PIN is ٤٨٢١٣", "pin 48213"),
    ],
)
def test_a_sensitive_tombstone_keeps_stems_in_any_script(store, secret, stems):
    """gaiacpp's past-chat search finds the turns to hide by these."""
    store.forget(store.store(category="fact", content=secret, sensitive=True))
    kept = store._conn.execute("SELECT content FROM forgotten").fetchone()[0]
    assert set(kept.split()) == set(stems.split())


@pytest.mark.parametrize("sensitive", [False, True])
@pytest.mark.parametrize(
    "fact",
    [
        "Кодовое слово для шкафчика: фиалка",
        "储物柜的暗号是紫罗兰",
        "Therapist at École Émile",
        "My PIN is ٤٨٢١٣",
    ],
)
def test_a_fact_in_any_script_stays_forgotten_until_it_is_taught_again(
    store, fact, sensitive
):
    store.forget(store.store(category="fact", content=fact, sensitive=sensitive))
    assert store.is_forgotten(fact)
    assert store.mentions_forgotten(f"Earlier: {fact}")
    # The Memory page's Undo stores it from the "user" source.
    store.store(category="fact", content=fact, source="user", sensitive=sensitive)
    assert not store.is_forgotten(fact)
    assert store._conn.execute("SELECT COUNT(*) FROM forgotten").fetchone()[0] == 0


@pytest.mark.parametrize("sensitive", [False, True])
@pytest.mark.parametrize(
    "fact, text, hidden",
    [
        ("User's locker code word is violet-otter-92", "It's violet-otter-92", True),
        ("User's gym locker code word is violet-otter-92", "violet-otter-92", True),
        ("User's garage code is B7K2X9", "Forget the code B7K2X9.", True),
        ("My garage code is A7BX3", "Can you text A7BX3 to Bob?", True),
        ("My door code is 7CX3", "Please send 7CX3 to the front desk.", True),
        ("I use 8DX5", "Please send 8DX5 to the front desk.", True),
        ("My reference is AB2CD7EF", "Can you forward AB2CD7EF to the team?", True),
        ("My project uses x3def4", "Can I install x3def4 today?", False),
        ("My project uses foo2b3", "How does foo2b3 train?", False),
        ("User's bike lock number is 48213", "Noted: 48213.", True),
        ("User's garage code is B7K2X9", "The code review is done", False),
        ("User's garage code is B7K2X9", "The garage door is stuck", False),
        ("User's gym code word is marigold", "Plant marigold seeds", False),
        ("User's locker code word is violet-otter-92", "Flight at gate 92", False),
        ("User's project uses python3", "How do I install python3?", False),
        ("My delivery reference is ABC123", "Saved: ABC123.", True),
        ("My delivery reference is ABC123", "It's ABC123.", True),
        ("My delivery reference is AB7CD", "Okay, saved: AB7CD.", True),
        ("My delivery reference is AB7CD", "I've saved AB7CD.", True),
        ("My delivery reference is AB7CD", "We've recorded AB7CD.", True),
        ("My project uses python311", "It's easy to install python311.", False),
        ("My artwork inventory label is A7502", "A7502", True),
        ("My project uses LaTeX2e", "How do I install LaTeX2e?", False),
        ("My project uses python311", "How do I install python311?", False),
        ("User uses wav2vec2 at work", "How does wav2vec2 train?", False),
        ("User's trip to Lima was in 2024", "The 2024 Olympics", False),
    ],
)
def test_the_value_alone_is_kept_out_but_a_shared_word_is_not(
    store, fact, text, hidden, sensitive
):
    _Host(store, [])
    store.store_turn("chat", "assistant", text)
    store.forget(store.store(category="fact", content=fact, sensitive=sensitive))
    found = _tool("search_past_conversations")(days=7)
    assert [r["content"] for r in found["results"]] == ([] if hidden else [text])


@pytest.mark.parametrize("sensitive", [False, True])
def test_teaching_a_different_number_keeps_the_previous_one_forgotten(store, sensitive):
    # All the character pairs match. The locker number itself does not.
    old, new = "我的储物柜号码是48213", "我的储物柜号码是79356"
    store.forget(store.store(category="fact", content=old, sensitive=sensitive))
    store.store(category="fact", content=new, source="user", sensitive=sensitive)
    assert store.is_forgotten(old)
    assert not store.is_forgotten(new)
    store.store(category="fact", content=old, source="user", sensitive=sensitive)
    assert not store.is_forgotten(old)


@pytest.mark.parametrize("kept", ["كيف قرمز", "کیف قرمز"])
def test_private_stems_from_either_writer_match_persian_text(store, kept):
    # gaiacpp folds Persian kaf and yeh. Earlier Python rows kept both as written.
    store._conn.execute(
        "INSERT INTO forgotten (content, category, sensitive, forgotten_at) "
        "VALUES (?, 'fact', 1, '2026-03-01T00:00:00+00:00')",
        (kept,),
    )
    store._conn.commit()
    assert store.is_forgotten("کیف قرمز")
    assert store.mentions_forgotten("كيف قرمز")
    store.store(category="fact", content="کیف قرمز", source="user", sensitive=True)
    assert store._conn.execute("SELECT COUNT(*) FROM forgotten").fetchone()[0] == 0


@pytest.mark.parametrize("options", [{"query": "teal"}, {"days": 7}])
def test_native_chat_forgotten_before_reply_stays_out_of_search(store, options):
    _Host(store, [])
    store.store_turn("slow", "user", FACT)
    ended = _iso(1)
    with store._conn:
        store._conn.execute(
            "UPDATE conversations SET asked_at = ?, timestamp = ?",
            (_iso(1 + 3 / 1440), ended),
        )
    _forget_fact(store, days_ago=1 + 2 / 1440)
    assert _tool("search_past_conversations")(**options)["results"] == []
    # An intentionally repeated fact is visible, with its public completion time.
    with store._conn:
        store._conn.execute(
            "UPDATE conversations SET asked_at = ?", (_iso(1 + 1 / 1440),)
        )
    result = _tool("search_past_conversations")(**options)["results"][0]
    assert result["timestamp"] == ended
    assert "asked_at" not in result


def test_slow_native_chat_forgotten_before_reply_is_not_relearned(store):
    _old_session(store, "slow", days_ago=30)
    with store._conn:
        store._conn.execute(
            "UPDATE conversations SET asked_at = ? WHERE id = 1",
            (_iso(30 + 3 / 1440),),
        )
    _forget_fact(store, days_ago=30 + 2 / 1440)
    host = _Host(store, [CONSOLIDATED])
    result = host.consolidate_old_sessions()
    assert result["windows"] == 1
    assert result["extracted_items"] == 0
    assert FACT in host.prompts[0]
    assert FACT not in _contents(store)


@pytest.mark.parametrize("sensitive", [False, True])
@pytest.mark.parametrize(
    "fact, reworded, replacement",
    [
        (
            "Takes 20mg of fluoxetine every morning",
            "Takes 20 mg of fluoxetine every morning",
            "Takes 25 mg of fluoxetine every morning",
        ),
        ("Runs 20km daily", "Runs 20 km daily", "Runs 21 km daily"),
        (
            "Weekly piano lesson starts at 3pm in room 3",
            "Weekly piano lesson starts at 3 pm in room 3",
            "Weekly piano lesson starts at 4 pm in room 3",
        ),
        (
            "Weekly piano lesson starts at 3 pm",
            "Weekly piano lesson starts at 3pm",
            "Weekly piano lesson starts at 4pm",
        ),
        (
            "The target freezer temperature is -5C",
            "The target freezer temperature is -5 C",
            "The target freezer temperature is 5 C",
        ),
    ],
)
def test_number_spacing_does_not_restore_a_forgotten_fact(
    store, fact, reworded, replacement, sensitive
):
    store.forget(store.store(category="fact", content=fact, sensitive=sensitive))
    assert store.is_forgotten(reworded)
    assert not store.is_forgotten(replacement)
    store.store(
        category="fact", content=replacement, source="user", sensitive=sensitive
    )
    assert store.is_forgotten(fact)
    store.store(category="fact", content=reworded, source="user", sensitive=sensitive)
    assert not store.is_forgotten(fact)


@pytest.mark.parametrize("sensitive", [False, True])
def test_extraction_cannot_restore_a_number_with_a_space_before_its_unit(
    store, sensitive
):
    fact = "Walks 20km before breakfast every Saturday"
    summary = fact.replace("20km", "20 km")
    host = _Host(store, [_add_op(summary)])
    host._turn_said_at = _iso(1)
    store.forget(store.store(category="fact", content=fact, sensitive=sensitive))
    host._after_process_query(fact, "Understood.")
    assert host.wait_for_memory_extraction(timeout=10)
    assert summary not in _contents(store)


@pytest.mark.parametrize("sensitive", [False, True])
@pytest.mark.parametrize(
    "old, new",
    [
        ("Weekly piano lesson starts at 3pm", "Weekly piano lesson starts at 3am"),
        (
            "Weekly piano lesson starts at 3pm in room 3",
            "Weekly piano lesson starts at 3am in room 3",
        ),
        ("My office access code is A123", "My office access code is B123"),
        ("My desk display height is 20cm", "My desk display height is 20mm"),
    ],
)
def test_different_letters_on_the_same_number_do_not_restore_it(
    store, old, new, sensitive
):
    store.forget(store.store(category="fact", content=old, sensitive=sensitive))
    assert not store.is_forgotten(new)
    store.store(category="fact", content=new, source="user", sensitive=sensitive)
    assert store.is_forgotten(old)


@pytest.mark.parametrize("sensitive", [False, True])
def test_a_summary_omitting_the_year_does_not_restore_the_fact(store, sensitive):
    old = "User owns blue kayak purchased in 2021"
    shorter = "User owns blue kayak purchased"
    store.forget(store.store(category="fact", content=old, sensitive=sensitive))
    assert store.is_forgotten(shorter)
    store.store(category="fact", content=shorter, source="user", sensitive=sensitive)
    assert store.is_forgotten(old)


@pytest.mark.parametrize("kept", ["pen pena zoe", "pen peña zoe zoë"])
def test_decomposed_accents_match_private_stems_from_both_writers(store, kept):
    secret = "Zoe\u0308 Pen\u0303a"
    store._conn.execute(
        "INSERT INTO forgotten (content, category, sensitive, forgotten_at) "
        "VALUES (?, 'fact', 1, '2026-03-01T00:00:00+00:00')",
        (kept,),
    )
    store._conn.commit()
    assert store.is_forgotten(secret)
    assert store.mentions_forgotten(secret)
    store.store(category="fact", content=secret, source="user", sensitive=True)
    assert store._conn.execute("SELECT COUNT(*) FROM forgotten").fetchone()[0] == 0


def test_about_user_listing_leaves_out_gaias_own_records(store):
    store.store(category="fact", content="User lives in Calgary")
    store.store(
        category="note",
        content="read_file needs an absolute path",
        source="tool_lesson",
    )
    store.store(
        category="note",
        content="Session about lunch spots",
        source="consolidation",
        domain="session:abcd1234",
    )
    store.store(category="error", content="read_file failed: not found")

    rows = store.get_all_knowledge(about_user=True, limit=200)["items"]

    assert [r["content"] for r in rows] == ["User lives in Calgary"]
