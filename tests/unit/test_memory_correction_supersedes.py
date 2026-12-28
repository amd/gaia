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

import json
from contextlib import contextmanager
from pathlib import Path
from typing import List

import pytest

from gaia.agents.base.memory import MemoryMixin, asks_to_change_memory
from gaia.agents.base.memory_correction import replaced_facts
from gaia.agents.base.memory_store import MemoryStore
from gaia.agents.base.tools import _TOOL_REGISTRY

TEAL = "My favourite colour is teal"
OCHRE = "Favourite colour is ochre, not teal"

CASES = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "memory_correction_cases.json").read_text(
        encoding="utf-8"
    )
)["cases"]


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


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_only_the_same_thing_with_another_value_is_replaced(store, case):
    """gaiacpp runs the same pairs in cpp/tests/test_memory_store.cpp."""
    host = _Host(store)
    _remember(host, f"Remember: {case['stored']}", case["stored"])
    result = _remember(host, case["said"], case["fact"])
    replace = case["expect"] == "replace" and not case.get("missed")
    assert [r["content"] for r in result.get("replaced", [])] == (
        [case["stored"]] if replace else []
    )
    if case["expect"] == "keep":
        assert case["stored"] in _live(store)


@pytest.mark.parametrize(
    "first, second",
    [
        ("سامي يحب القهوة", "سامر يحب القهوة"),
        ("Mikä on ä", "Mikä on ö"),
        ("I take my pill at 8:00 am", "I take my pill at 8:00 pm"),
        ("I take my pill at 8:00 pm", "I take my pill at 8:00 am"),
    ],
)
def test_saving_a_second_fact_never_overwrites_the_first(store, first, second):
    host = _Host(store)
    _remember(host, "Remember this", first)
    _remember(host, "Remember this too", second)
    assert sorted(_live(store)) == sorted([first, second])


def test_an_unmatched_correction_reports_that_both_entries_stay(store):
    host = _Host(store)
    old = "The API gateway runs on port 8080 with basic HTTP auth"
    new = "The API gateway runs on port 443 with OAuth 2.0"
    initial = _remember(host, old, old)
    assert "No earlier entry" not in initial["message"]
    result = _remember(
        host,
        "Update: we just migrated the API gateway to port 443 with OAuth 2.0. "
        "The old port 8080 config is no longer valid. Please update your memory.",
        new,
    )
    assert "replaced" not in result
    assert set(_live(store)) == {old, new}
    assert "No earlier entry was replaced" in result["message"]
    assert "recall" in result["message"] and "update_memory" in result["message"]
    assert "8080" not in result["message"]


def test_forgetting_a_temporary_meeting_still_leaves_the_return_time(store):
    host = _Host(store)
    usual = "My standup is at 9:05"
    _remember(host, usual, usual)
    result = _remember(
        host,
        "My standup is now at 10:15. Next week it is back at 9:05.",
        "My standup is at 10:15",
    )
    assert "No earlier entry was replaced" in result["message"]
    assert "temporary" in result["message"]
    assert store.forget(result["knowledge_id"])
    assert _live(store, "standup") == [usual]


def test_a_correction_that_could_mean_either_of_two_values_keeps_both(store):
    host = _Host(store)
    _remember(host, "My meeting is at 9:00", "My meeting is at 9:00")
    _remember(host, "My meeting is at 14:00", "My meeting is at 14:00")
    result = _remember(host, "Update: my meeting is at 15:00", "My meeting is at 15:00")
    assert "replaced" not in result
    assert len(_live(store)) == 3
    result = _remember(
        host,
        "Correction: my meeting is at 16:00, not 14:00",
        "My meeting is at 16:00",
    )
    assert [r["content"] for r in result["replaced"]] == ["My meeting is at 14:00"]


def test_a_correction_leaves_another_projects_fact_alone(store):
    host = _Host(store)
    store.store(
        category="fact",
        content="The build uses port 8080",
        context="workspace:other",
    )
    result = _remember(
        host, "Update: the build uses port 9090", "The build uses port 9090"
    )
    assert "replaced" not in result
    result = _remember(
        host, "Update: the build uses port 9191", "The build uses port 9191"
    )
    assert [r["content"] for r in result["replaced"]] == ["The build uses port 9090"]
    assert sorted(_live(store)) == [
        "The build uses port 8080",
        "The build uses port 9191",
    ]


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


def test_a_shorter_save_still_uses_the_owner_named_by_the_user():
    # Python deduplicates these equal amounts before applying a correction.
    # Both rows can already exist, e.g. from the native store.
    entries = ["My budget is 500 euros", "The budget is 500 euros"]
    said = "Could you update the budget from 500 euros to 650 euros?"
    assert replaced_facts("Budget is 650 euros", entries, said) == [1]


def test_an_amount_shared_by_two_owners_cannot_identify_either_budget():
    entries = ["My budget is 500 euros", "The budget is 500 euros"]
    said = "Update budget from 500 euros to 650 euros"
    for order in (entries, entries[::-1]):
        assert replaced_facts("Budget is 650 euros", order, said) == []


def test_a_shorter_save_only_retires_the_budget_being_changed(store):
    host = _Host(store)
    for fact in ("My budget is 450 euros", "The budget is 500 euros"):
        _remember(host, fact, fact)
    assert len(_live(store)) == 2
    _remember(host, "Could you update the budget to 650 euros?", "Budget is 650 euros")
    assert sorted(_live(store)) == ["Budget is 650 euros", "My budget is 450 euros"]


def test_only_the_named_previous_budget_is_retired(store):
    host = _Host(store)
    for amount in ("450", "500"):
        fact = f"My budget is {amount} euros"
        _remember(host, fact, fact)
    assert len(_live(store)) == 2
    _remember(
        host,
        "Update my budget from 500 euros to 650 euros",
        "My budget is 650 euros",
    )
    assert sorted(_live(store)) == ["My budget is 450 euros", "My budget is 650 euros"]


def test_forgetting_a_temporary_amount_keeps_the_regular_budget(store):
    host = _Host(store)
    usual = "My budget is 500 euros"
    _remember(host, usual, usual)
    change = _remember(
        host,
        "Actually my budget is 650 euros for March",
        "My budget is 650 euros",
    )
    assert store.forget(change["knowledge_id"])
    assert _live(store) == [usual]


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
