# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A correction the user states retires the fact it corrects (#10932).

On v0.28.1-rc8, "My favourite colour is teal" and a later "Correction: my
favourite colour is now ochre, not teal" left both facts live, so the next
chat answered teal or hedged. The remember tool now retires the entry a
correction replaces: ``superseded_by`` points at the new row, so recall,
listings and the system prompt show only the current value, while forget on
the new row still reaches the old one. gaiacpp applies the same rule in
cpp/tests/test_memory_store.cpp.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import List

import pytest

from gaia.agents.base.memory import MemoryMixin, asks_to_change_memory
from gaia.agents.base.memory_store import MemoryStore, correction_score
from gaia.agents.base.tools import _TOOL_REGISTRY

TEAL = "My favourite colour is teal"
OCHRE = "Favourite colour is ochre, not teal"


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


def _live(store: MemoryStore, query: str = "") -> List[str]:
    """What a chat sees: a search, or the listing a summary reads."""
    if query:
        return [row["content"] for row in store.search(query, top_k=100)]
    return [row["content"] for row in store.get_all_knowledge(limit=100)["items"]]


def _remember(host: _Host, said: str, fact: str, **kwargs) -> dict:
    host.user_says(said)
    with _memory_tools(host) as tools:
        return tools["remember"](fact=fact, **kwargs)


@pytest.mark.parametrize(
    "text",
    [
        "Correction: my favourite colour is now ochre, not teal",
        "Correction: my dentist appointment moved to 21 January at 10am",
        "Actually I moved to Austin.",
        "I no longer drink coffee",
        "My job is now at AMD",
        "The dentist rescheduled me to Friday",
        "Can you update my address to 5 Elm St?",
    ],
)
def test_a_correction_is_recognised(text):
    assert asks_to_change_memory(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Tell me a joke",
        "Did my address change?",
        "Don't change my address",
        "Remember I like tea",
    ],
)
def test_other_messages_are_not_corrections(text):
    assert not asks_to_change_memory(text)


def test_the_score_needs_shared_words_a_new_value_and_a_dropped_one():
    assert correction_score(OCHRE, TEAL) == (3, 0.75)
    assert correction_score("Favourite colour is ochre", TEAL) == (2, 2 / 3)
    assert correction_score("My favourite food is pizza", TEAL) is None
    # The same words again carry no new value: dedup's job, not a correction.
    assert correction_score(TEAL, TEAL) is None
    # A fact that says less than the entry corrects nothing.
    sister = "Sister Ana lives in Porto"
    assert correction_score("Sister is Ana", sister) is None
    assert correction_score("Sister Ana moved to Braga", sister) == (2, 0.5)
    # A fact that says everything the entry says, and more, extends it ...
    peanuts = "Allergic to peanuts"
    assert correction_score("Daughter is allergic to peanuts", peanuts) is None
    # ... unless it denies what they share.
    assert correction_score("Not allergic to peanuts anymore", peanuts) == (2, 2 / 3)


def test_a_correction_retires_the_fact_it_corrects(store):
    host = _Host(store)
    first = _remember(host, TEAL, TEAL)
    result = _remember(
        host, "Correction: my favourite colour is now ochre, not teal", OCHRE
    )

    assert result["status"] == "stored"
    assert [r["knowledge_id"] for r in result["replaced"]] == [first["knowledge_id"]]
    assert result["replaced"][0]["content"] == TEAL
    assert "Replaced the earlier entry" in result["message"]
    assert "no longer kept" in result["message"]

    assert _live(store) == [OCHRE], "the listing a summary reads shows one value"
    assert _live(store, "favourite colour") == [OCHRE]
    assert _live(store, "teal") == [
        OCHRE
    ], "a search for the old value finds the current fact"
    # Retired with its lineage, not deleted.
    old = store.get_item(first["knowledge_id"])
    assert old["superseded_by"] == result["knowledge_id"]
    assert old["content"] == TEAL


def test_the_dentist_correction_leaves_only_the_new_date(store):
    host = _Host(store)
    _remember(
        host,
        "Remember my next dentist appointment is 14 January at 3pm",
        "Next dentist appointment is 14 January at 3pm",
        category="reminder",
    )
    result = _remember(
        host,
        "Correction: my dentist appointment moved to 21 January at 10am",
        "Dentist appointment moved to 21 January at 10am",
        category="reminder",
    )
    assert len(result["replaced"]) == 1
    (only,) = _live(store)
    assert "21 January" in only
    assert len(_live(store, "dentist")) == 1


def test_a_restatement_is_one_fact_and_no_correction(store):
    host = _Host(store)
    first = _remember(host, TEAL, TEAL)
    again = _remember(host, "Actually, my favourite colour is teal", TEAL)
    assert again["knowledge_id"] == first["knowledge_id"]
    assert "replaced" not in again
    assert _live(store) == [TEAL]


def test_a_correction_leaves_facts_on_other_subjects_alone(store):
    host = _Host(store)
    _remember(host, TEAL, TEAL)
    _remember(host, "My favourite food is pizza", "My favourite food is pizza")
    _remember(
        host,
        "My dentist is Dr Smith on Main Street",
        "Dentist is Dr Smith on Main Street",
    )
    result = _remember(
        host,
        "Correction: my favourite colour is now ochre",
        "Favourite colour is ochre",
    )
    assert [r["content"] for r in result["replaced"]] == [TEAL]
    live = _live(store)
    assert len(live) == 3
    assert "My favourite food is pizza" in live
    assert "Dentist is Dr Smith on Main Street" in live


@pytest.mark.parametrize(
    "first,said,second",
    [
        (
            "The CPU uses build-32",
            "Update: the GPU uses build-64",
            "The GPU uses build-64",
        ),
        ("Sam likes coffee", "Actually Pat likes coffee", "Pat likes coffee"),
        (
            "Coffee is liked by Sam",
            "Actually, coffee is liked by Pat",
            "Actually, coffee is liked by Pat",
        ),
        (
            "Build-32 is used by the CPU",
            "Update: Build-32 is used by the GPU",
            "Build-32 is used by the GPU",
        ),
        (
            "The green tickets are for Dr Sam",
            "Actually, the green tickets are for Dr Pat",
            "The green tickets are for Dr Pat",
        ),
        (
            "The project release is about Alpha",
            "Update: the project release is about Beta",
            "The project release is about Beta",
        ),
        (
            "The weekly meeting is with Oliver",
            "Actually the weekly meeting is with Anna",
            "The weekly meeting is with Anna",
        ),
        (
            "Dentist appointment is 14 January for Sam",
            "Correction: dentist appointment moved to 21 January for Pat",
            "Dentist appointment moved to 21 January for Pat",
        ),
        (
            "Dentist appointment is 14 January with Dr Sam",
            "Correction: dentist appointment moved to 21 January",
            "Dentist appointment moved to 21 January",
        ),
        (
            "Sister Ana lives in Porto",
            "Actually my sister Ana moved to Braga with Pat",
            "Sister Ana moved to Braga with Pat",
        ),
        (
            "Team Alpha uses build-32",
            "Update: Team Alpine uses build-64",
            "Team Alpine uses build-64",
        ),
        (
            "Анна likes coffee",
            "Actually Иван likes coffee now",
            "Иван likes coffee now",
        ),
        (
            "Allergic to peanuts",
            "Actually, my daughter is not allergic to peanuts",
            "Daughter is not allergic to peanuts",
        ),
        (
            "Morning standup is at 9:05",
            "Evening standup is now at 10:15",
            "Evening standup is now at 10:15",
        ),
    ],
)
def test_changing_the_subject_preserves_the_other_fact(store, first, said, second):
    host = _Host(store)
    original = _remember(host, f"Remember: {first}", first)
    result = _remember(host, said, second)
    assert result["status"] == "stored"
    assert "replaced" not in result
    assert sorted(_live(store)) == sorted([first, second])
    assert store.get_item(original["knowledge_id"])["superseded_by"] is None
    assert store.forget_with_copies(result["knowledge_id"])
    assert _live(store) == [first]


@pytest.mark.parametrize("second", ["My standup is now at 10:15", "Standup at 10:15"])
def test_a_new_standup_time_retires_only_the_previous_time(store, second):
    host = _Host(store)
    first = "My standup is at 9:05"
    other = "My team standup is at 10:15"
    original = _remember(host, "Remember my standup is at 9:05", first)
    _remember(host, "Remember my team standup is at 10:15", other)
    result = _remember(host, "My standup is now at 10:15", second)
    assert [row["content"] for row in result["replaced"]] == [first]
    assert sorted(_live(store, "standup")) == sorted([second, other])
    assert (
        store.get_item(original["knowledge_id"])["superseded_by"]
        == result["knowledge_id"]
    )
    assert store.forget_with_copies(result["knowledge_id"])
    assert store.get_item(original["knowledge_id"]) is None
    assert _live(store) == [other]


def test_only_a_clock_change_can_use_one_shared_stem():
    assert correction_score("Standup is now at 10:15", "Standup is at 9:05")
    assert correction_score("Standup at 14:30", "Standup at 9:05")
    assert correction_score("Standup room is red", "Standup room is green")
    assert correction_score("Standup is late", "Standup is early") is None
    assert correction_score("Standup at 99:99", "Standup at 9:05") is None
    assert correction_score("Meeting at 10:15", "Standup at 9:05") is None
    assert correction_score("Sam likes coffee", "Pat likes coffee") is None
    assert correction_score("09:05 train to London", "10:15 train to London") is None
    assert correction_score("Standup at 09:05", "Standup at 9:05") is None
    assert correction_score("Standup at 9:05 pm", "Standup at 9:05") is None
    assert correction_score("Standup at 9:05 pm", "Standup at 9:05 am")
    assert correction_score("Standup at 10:15 on Monday", "Standup at 9:05 on Monday")
    assert (
        correction_score("Standup at 10:15 on Tuesday", "Standup at 9:05 on Monday")
        is None
    )


@pytest.mark.parametrize(
    "first,second",
    [
        ("The CPU uses build-32", "The CPU uses build-64"),
        ("The build for the CPU is build-32", "The build for the CPU is build-64"),
        (
            "Next dentist appointment is 14 January at 3:00pm",
            "Dentist appointment moved to 21 January at 10:00am",
        ),
        (
            "Dentist appointment is 14 January for Sam",
            "Dentist appointment moved to 21 January for Sam",
        ),
        ("My default editor is Vim", "My default editor is VS Code now"),
        ("Project uses React 18 with webpack", "Project uses React 19 with webpack"),
    ],
)
def test_a_changed_value_for_the_same_subject_still_replaces_it(store, first, second):
    host = _Host(store)
    _remember(host, f"Remember {first}", first)
    result = _remember(host, f"Update: {second}", second)
    assert [row["content"] for row in result["replaced"]] == [first]
    assert _live(store) == [second]


def test_a_standup_in_another_context_is_not_the_one_that_changed(store):
    other = store.store("fact", "My standup is at 9:05", context="project:alpha")
    new = store.store("fact", "My standup is at 10:15")
    assert store.retire_corrected(new) == []
    assert store.get_item(other)["superseded_by"] is None


@pytest.mark.parametrize(
    "early", ["My appointment is at 8:55", "Actually, my appointment is now at 8:55"]
)
def test_a_new_time_does_not_retire_two_different_appointments(store, early):
    host = _Host(store)
    originals = [early, "My appointment is at 9:05"]
    for fact in originals:
        _remember(host, f"Remember {fact}", fact)
    result = _remember(
        host, "My appointment is now at 10:15", "My appointment is at 10:15"
    )
    assert "replaced" not in result
    assert store.forget_with_copies(result["knowledge_id"])
    assert sorted(_live(store)) == originals


def test_a_correction_that_says_less_than_an_entry_leaves_it_standing(store):
    host = _Host(store)
    _remember(host, "My sister Ana lives in Porto", "Sister Ana lives in Porto")
    result = _remember(
        host, "Actually I moved to Austin. Also, my sister is Ana.", "Sister is Ana"
    )
    assert "replaced" not in result
    # Dedup folds the shorter statement into the fuller one; either way the
    # Porto fact stands.
    assert _live(store) == ["Sister Ana lives in Porto"]


def test_a_fact_that_extends_an_entry_leaves_it_standing(store):
    host = _Host(store)
    _remember(host, "Remember I'm allergic to peanuts", "Allergic to peanuts")
    result = _remember(
        host,
        "Oh actually, my daughter is allergic to peanuts too",
        "Daughter is allergic to peanuts",
    )
    assert "replaced" not in result
    assert sorted(_live(store)) == [
        "Allergic to peanuts",
        "Daughter is allergic to peanuts",
    ], "a fact that says everything the entry says adds to it; it corrects nothing"


def test_a_denial_corrects_the_entry_it_repeats(store):
    host = _Host(store)
    _remember(host, "Remember I'm allergic to peanuts", "Allergic to peanuts")
    result = _remember(
        host,
        "Correction: I'm not allergic to peanuts anymore",
        "Not allergic to peanuts anymore",
    )
    assert [r["content"] for r in result["replaced"]] == ["Allergic to peanuts"]
    assert _live(store) == ["Not allergic to peanuts anymore"]


def test_only_the_users_own_correction_retires_a_fact(store):
    host = _Host(store)
    _remember(host, TEAL, TEAL)
    result = _remember(
        host, "Tell me a joke about colours", "Favourite colour is ochre"
    )
    assert "replaced" not in result
    assert (
        len(_live(store)) == 2
    ), "a save the user did not state as a correction keeps both"


def test_a_correction_never_retires_across_unrelated_categories(store):
    host = _Host(store)
    _remember(
        host,
        "Remember my dentist appointment is 14 January",
        "Dentist appointment is 14 January",
        category="reminder",
    )
    _remember(
        host,
        "Note that the dentist appointment is 14 January",
        "Dentist appointment is 14 January",
        category="note",
    )
    result = _remember(
        host,
        "Correction: my dentist appointment moved to 21 January",
        "Dentist appointment moved to 21 January",
        category="reminder",
    )
    assert len(result["replaced"]) == 1
    assert len(store.get_by_category("note")) == 1, "a note is not a reminder"
    assert len(store.get_by_category("reminder")) == 1


def test_a_preference_corrects_a_fact_about_the_same_thing(store):
    host = _Host(store)
    _remember(host, TEAL, TEAL)
    result = _remember(
        host,
        "Correction: my favourite colour is now ochre",
        "Favourite colour is ochre",
        category="preference",
    )
    assert len(result["replaced"]) == 1, "facts and preferences are one pool"
    assert len(_live(store)) == 1


def test_a_retired_private_entry_is_not_named_in_the_result(store):
    host = _Host(store)
    _remember(
        host,
        "Remember privately that I take sertraline 20mg",
        "Takes sertraline 20mg",
        sensitive="true",
    )
    result = _remember(
        host,
        "Correction: I now take sertraline 40mg",
        "Takes sertraline 40mg",
        sensitive="true",
    )
    assert len(result["replaced"]) == 1
    assert result["replaced"][0]["sensitive"] is True
    assert "content" not in result["replaced"][0]
    assert "20mg" not in result["message"]
    assert len(store.search("sertraline", include_sensitive=True, top_k=10)) == 1


def test_the_stored_flag_decides_what_a_result_quotes(store):
    """Saving a private memory's words again, unmarked, must not quote them."""
    host = _Host(store)
    fact = "Sees a counsellor on Tuesdays"
    _remember(host, "Remember privately that I see one", fact, sensitive="true")
    again = _remember(host, "I see a counsellor on Tuesdays", fact, category="todo")
    assert again["sensitive"] is True
    assert "counsellor" not in str(again)

    with _memory_tools(host) as tools:
        changed = tools["update_memory"](again["knowledge_id"], entity="health")
    assert changed["sensitive"] is True

    plain = _remember(host, "Remember I like sencha", "Likes sencha")
    assert plain["message"] == "Remembered: Likes sencha" and "sensitive" not in plain


def test_a_correction_retires_every_equally_close_older_wording(store):
    host = _Host(store)
    _remember(host, TEAL, TEAL)
    _remember(
        host, "Remember my favourite colour is teal", "Teal is my favourite colour"
    )
    result = _remember(
        host, "Correction: my favourite colour is now ochre, not teal", OCHRE
    )
    assert len(result["replaced"]) == 2
    assert _live(store) == [OCHRE]


def test_forgetting_the_current_fact_takes_its_retired_version_with_it(store):
    host = _Host(store)
    first = _remember(host, TEAL, TEAL)
    result = _remember(
        host, "Correction: my favourite colour is now ochre, not teal", OCHRE
    )
    assert store.forget(result["knowledge_id"])
    assert store.get_item(first["knowledge_id"]) is None
    assert _live(store) == []


def test_retire_corrected_refuses_an_unknown_id(store):
    with pytest.raises(ValueError, match="no memory with id"):
        store.retire_corrected("nope")
