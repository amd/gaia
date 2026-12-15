# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Forget erases the fact the user picked and its true copies, nothing else.

A sensitive fact has no Undo, so a row tied to it by mistake is lost for good.
Rows are one fact only when they have the same distinctive words and exact
figures. A row that holds the fact and says more ("Takes sertraline and
lithium"), says part of it, or shares only a figure ("Rent is 92,000 euros")
is hidden next to a sensitive fact but never forgotten with it. Real
``MemoryStore``, real memory tools, and the route the Memory page calls.
"""

from __future__ import annotations

import itertools
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import gaia.ui.routers.memory as memory_router_mod
from gaia.agents.base.memory_store import MemoryStore
from tests.unit.test_memory_sensitive_copy import _Host, _tools


@pytest.fixture
def store(tmp_path):
    db = MemoryStore(db_path=tmp_path / "memory.db")
    yield db
    db.close()


@pytest.fixture
def client(store):
    from gaia.ui.database import ChatDatabase
    from gaia.ui.dependencies import get_db

    provider = MagicMock()
    provider.embed.return_value = [[0.5] * 768]
    app = FastAPI()
    app.include_router(memory_router_mod.router)
    memory_router_mod._store = store
    db = ChatDatabase(":memory:")
    app.dependency_overrides[get_db] = lambda: db
    with patch("gaia.llm.providers.lemonade.LemonadeProvider", return_value=provider):
        with TestClient(app, headers={"X-Gaia-UI": "1"}) as c:
            yield c
    memory_router_mod._store = None
    db.close()


def _contents(db: MemoryStore) -> dict:
    return dict(
        db._conn.execute(
            "SELECT content, sensitive FROM knowledge WHERE superseded_by IS NULL"
        ).fetchall()
    )


def _id(db: MemoryStore, content: str) -> str:
    (row,) = db._conn.execute(
        "SELECT id FROM knowledge WHERE content = ?", (content,)
    ).fetchall()
    return row[0]


def _group(db: MemoryStore, content: str):
    return db._conn.execute(
        "SELECT fact_id FROM knowledge WHERE content = ?", (content,)
    ).fetchone()[0]


# -- The maintainer's two cases (2026-11-16) --------------------------------

SERTRALINE, BOTH, LITHIUM = (
    "Takes sertraline",
    "Takes sertraline and lithium",
    "Takes lithium",
)


@pytest.mark.parametrize(
    "order", list(itertools.permutations([SERTRALINE, BOTH, LITHIUM]))
)
def test_two_sensitive_facts_sharing_a_sentence_stay_three_rows(store, order):
    for content in order:
        store.store(category="fact", content=content, sensitive=True)

    assert _contents(store) == {SERTRALINE: 1, BOTH: 1, LITHIUM: 1}
    groups = [_group(store, c) for c in (SERTRALINE, BOTH, LITHIUM)]
    tied = [g for g in groups if g is not None]
    assert len(tied) == len(set(tied)), groups

    lithium = _id(store, LITHIUM)
    assert store.forget_with_copies(lithium).ids == [lithium]
    assert _contents(store) == {SERTRALINE: 1, BOTH: 1}


@pytest.mark.parametrize(
    "order", list(itertools.permutations([SERTRALINE, BOTH, LITHIUM]))
)
@pytest.mark.parametrize("picked", [SERTRALINE, BOTH, LITHIUM])
def test_forgetting_one_of_them_erases_exactly_that_row(store, order, picked):
    ids = {c: store.store(category="fact", content=c, sensitive=True) for c in order}

    gone = store.forget_with_copies(ids[picked])

    assert gone.ids == [ids[picked]]
    assert gone.sensitive is True
    assert set(_contents(store)) == {SERTRALINE, BOTH, LITHIUM} - {picked}


def test_the_chat_forget_tool_erases_only_lithium(store):
    host = _Host(store)
    with _tools(host) as tools:
        for content in (SERTRALINE, BOTH, LITHIUM):
            host._turn_sensitive_ids = []
            tools["remember"](fact=content, sensitive="true")
        result = tools["forget"](knowledge_id=_id(store, LITHIUM))

    assert result["status"] == "removed", result
    assert "knowledge_ids" not in result
    assert _contents(store) == {SERTRALINE: 1, BOTH: 1}


SALARY = "Salary is 92,000 euros"
SAME_FIGURE = [
    "Rent is 92,000 euros a year",
    "Car cost 92,000 euros",
    "Saved 92,000 euros for the house",
]


@pytest.mark.parametrize("plain", SAME_FIGURE)
@pytest.mark.parametrize("salary_first", [True, False])
def test_a_shared_figure_does_not_make_one_fact(store, plain, salary_first):
    if salary_first:
        salary = store.store(category="fact", content=SALARY, sensitive=True)
        other = store.store(category="fact", content=plain, source="llm_extract")
    else:
        other = store.store(category="fact", content=plain, source="llm_extract")
        salary = store.store(category="fact", content=SALARY, sensitive=True)

    assert other != salary
    assert store.copies_of(salary) == []
    assert store.copies_of(other) == []
    assert store.forget_with_copies(salary).ids == [salary]
    # The figure is the salary's, so the row stays hidden; but it stays.
    assert _contents(store) == {plain: 1}


@pytest.mark.parametrize("plain", SAME_FIGURE)
def test_the_memory_page_forget_of_the_salary_keeps_the_other_figure(
    store, client, plain
):
    salary = store.store(category="fact", content=SALARY, sensitive=True)
    store.store(category="fact", content=plain, source="llm_extract")

    body = client.delete(f"/api/memory/knowledge/{salary}").json()

    assert body["sensitive"] is True
    assert "knowledge_ids" not in body
    assert set(_contents(store)) == {plain}


def test_the_v9_upgrade_does_not_tie_rows_already_stored(tmp_path):
    """A v8 store with both cases in it: the upgrade hides, never ties."""
    path = tmp_path / "old.db"
    old = MemoryStore(db_path=path)
    rows = [
        ("s", SERTRALINE, 1),
        ("b", BOTH, 1),
        ("l", LITHIUM, 1),
        ("sal", SALARY, 1),
        ("rent", "Rent is 92,000 euros a year", 0),
        ("tea", "User likes green tea", 0),
    ]
    for kid, content, flag in rows:
        old._conn.execute(
            "INSERT INTO knowledge (id, category, content, source, sensitive, "
            "created_at, updated_at) VALUES (?, 'fact', ?, 'llm_extract', ?, "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')",
            (kid, content, flag),
        )
    old._conn.execute("DROP INDEX idx_knowledge_fact")
    old._conn.execute("ALTER TABLE knowledge DROP COLUMN fact_id")
    old._conn.execute("UPDATE schema_version SET version = 8")
    old._conn.commit()
    old.close()

    db = MemoryStore(db_path=path)
    try:
        assert db.forget_with_copies("l").ids == ["l"]
        assert db.forget_with_copies("sal").ids == ["sal"]
        assert sorted(_contents(db)) == sorted(
            [SERTRALINE, BOTH, "Rent is 92,000 euros a year", "User likes green tea"]
        )
        assert _contents(db)["User likes green tea"] == 0
    finally:
        db.close()


# -- Overlapping wording and substrings ------------------------------------

OVERLAP = [
    (
        "Sees a therapist every Tuesday",
        "Sees a therapist every Tuesday and a dermatologist in May",
    ),
    ("Has diabetes", "Has diabetes and high blood pressure"),
    ("Allergic to mango", "Allergic to mango and penicillin"),
    ("Allergic to mango", "Allergic to mango (anaphylaxis, carries an EpiPen)"),
    (
        "Owes 2,400 dollars in back rent",
        "Owes 2,400 dollars in back rent and 900 to a friend",
    ),
]


@pytest.mark.parametrize("short, long", OVERLAP)
@pytest.mark.parametrize("long_first", [False, True])
@pytest.mark.parametrize("picked", ["short", "long"])
def test_a_wording_that_contains_another_is_not_its_copy(
    store, short, long, long_first, picked
):
    """The shorter is a substring of the longer; both are sensitive."""
    order = [long, short] if long_first else [short, long]
    ids = {c: store.store(category="fact", content=c, sensitive=True) for c in order}
    assert len(set(ids.values())) == 2, _contents(store)

    target = short if picked == "short" else long
    assert store.forget_with_copies(ids[target]).ids == [ids[target]]
    survivor = long if target == short else short
    assert _contents(store) == {survivor: 1}


@pytest.mark.parametrize("short, long", OVERLAP)
def test_a_plain_row_that_contains_the_fact_is_hidden_and_kept(store, short, long):
    fact = store.store(category="fact", content=short, sensitive=True)
    store.store(category="note", content=long, source="llm_extract")

    assert _contents(store) == {short: 1, long: 1}
    assert store.forget_with_copies(fact).ids == [fact]
    assert _contents(store) == {long: 1}


@pytest.mark.parametrize(
    "fact, copy",
    [
        ("Takes 20mg of fluoxetine every morning", "User takes fluoxetine"),
        ("Sees a therapist every Tuesday", "User sees a therapist on Tuesdays"),
        ("Salary is 92,000 euros", "My salary: 92,000 euros (confidential)"),
        ("Allergic to mango", "User is allergic to mango (health info)"),
    ],
)
def test_a_true_copy_is_still_forgotten_with_the_fact(store, fact, copy):
    """The fix must not let a real rewording survive a sensitive Forget."""
    kept = store.store(category="fact", content=fact, sensitive=True)
    store.store(category="note", content=copy, source="llm_extract")
    store.store(category="fact", content="User likes green tea")

    assert store.forget_with_copies(kept).ids[0] == kept
    assert _contents(store) == {"User likes green tea": 0}


# -- Two sensitive facts in one message ------------------------------------


def _turn(host, tools, calls, extracted):
    host._turn_sensitive_ids = []
    results = [tools["remember"](**args) for args in calls]
    host._execute_extraction_operations(
        [
            {"op": "add", "category": "fact", "content": c, "grounded": "user"}
            for c in extracted
        ],
        [],
        context="global",
        sensitive_ids=tuple(host._turn_sensitive_ids),
    )
    return results


def test_two_sensitive_facts_in_one_message_stay_two_facts(store):
    """ "Remember privately: I take lithium and I have bipolar disorder." """
    host = _Host(store)
    with _tools(host) as tools:
        lithium, bipolar = _turn(
            host,
            tools,
            [
                {"fact": "Takes lithium", "sensitive": "true"},
                {"fact": "Has bipolar disorder", "sensitive": "true"},
            ],
            ["User takes lithium for bipolar disorder", "User likes green tea"],
        )
        result = tools["forget"](knowledge_id=lithium["knowledge_id"])

    assert result["status"] == "removed", result
    left = _contents(store)
    assert left["Has bipolar disorder"] == 1
    assert left["User takes lithium for bipolar disorder"] == 1
    assert left["User likes green tea"] == 0
    assert "Takes lithium" not in left
    assert store.get_item(bipolar["knowledge_id"]) is not None


def test_one_sentence_saved_whole_then_each_fact_alone(store):
    """The model saved the message whole; a later chat saved each fact."""
    host = _Host(store)
    with _tools(host) as tools:
        _turn(host, tools, [{"fact": BOTH, "sensitive": "true"}], [])
        _turn(host, tools, [{"fact": SERTRALINE, "sensitive": "true"}], [])
        _turn(host, tools, [{"fact": LITHIUM, "sensitive": "true"}], [])
        tools["forget"](knowledge_id=_id(store, SERTRALINE))

    assert _contents(store) == {BOTH: 1, LITHIUM: 1}


# -- Forget, then Undo, on a plain fact ------------------------------------


def test_forget_then_undo_restores_a_plain_fact_and_its_copy(store, client):
    first = client.post(
        "/api/memory/knowledge",
        json={"content": "My dog is called Biscuit", "category": "fact"},
    ).json()["knowledge_id"]
    client.post(
        "/api/memory/knowledge",
        json={"content": "My dog is called Biscuit (a beagle)", "category": "note"},
    )
    client.post(
        "/api/memory/knowledge",
        json={"content": "My dog likes the park", "category": "fact"},
    )

    body = client.delete(f"/api/memory/knowledge/{first}").json()

    assert body["sensitive"] is False
    assert len(body["knowledge_ids"]) == 2
    assert [c["content"] for c in body["copies"]] == [
        "My dog is called Biscuit (a beagle)"
    ]
    assert set(_contents(store)) == {"My dog likes the park"}

    # Undo, as the page does it: the clicked row, then each copy.
    client.post(
        "/api/memory/knowledge",
        json={"content": "My dog is called Biscuit", "category": "fact"},
    )
    for copy in body["copies"]:
        client.post(
            "/api/memory/knowledge",
            json={"content": copy["content"], "category": copy["category"]},
        )

    assert _contents(store) == {
        "My dog is called Biscuit": 0,
        "My dog is called Biscuit (a beagle)": 0,
        "My dog likes the park": 0,
    }
    assert store._conn.execute("SELECT 1 FROM forgotten").fetchall() == []


def test_undo_is_offered_only_when_nothing_sensitive_went(store, client):
    """A plain row tied to a sensitive copy comes back with no text to restore."""
    plain = store.store(category="fact", content="User takes fluoxetine")
    store.store(
        category="fact", content="Takes fluoxetine every morning", sensitive=True
    )

    body = client.delete(f"/api/memory/knowledge/{plain}").json()

    assert body["sensitive"] is True
    assert "copies" not in body
    assert _contents(store) == {}


# -- A fact said in passing first, then marked sensitive -------------------


def test_a_fact_said_in_passing_then_marked_sensitive(store):
    """Earlier chats picked it up plain; now the user marks it private."""
    host = _Host(store)
    in_passing = [
        "User takes lithium",
        "User mentioned taking lithium and flying to Lisbon in June",
        "User is flying to Lisbon in June",
    ]
    for content in in_passing:
        store.store(category="fact", content=content, source="llm_extract")

    with _tools(host) as tools:
        host._turn_sensitive_ids = []
        saved = tools["remember"](fact="Takes lithium", sensitive="true")
        left = _contents(store)
        # The plain copy may be folded into the saved row; never left plain.
        assert left.pop("Takes lithium", 1) == 1
        assert left.pop("User takes lithium", 1) == 1
        assert left == {
            "User mentioned taking lithium and flying to Lisbon in June": 1,
            "User is flying to Lisbon in June": 0,
        }

        tools["forget"](knowledge_id=saved["knowledge_id"])

    assert _contents(store) == {
        "User mentioned taking lithium and flying to Lisbon in June": 1,
        "User is flying to Lisbon in June": 0,
    }


def test_marking_a_row_said_in_passing_sensitive_on_the_memory_page(store, client):
    copy = store.store(category="note", content="User takes lithium")
    fact = store.store(category="fact", content="Takes lithium every night")
    more = store.store(category="preference", content="Takes lithium and sertraline")
    trip = store.store(category="fact", content="Flying to Lisbon in June")
    assert len({copy, fact, more, trip}) == 4

    assert (
        client.put(
            f"/api/memory/knowledge/{fact}", json={"sensitive": True}
        ).status_code
        == 200
    )

    assert store.get_item(copy)["sensitive"] is True
    assert store.get_item(more)["sensitive"] is True
    assert store.get_item(trip)["sensitive"] is False

    body = client.delete(f"/api/memory/knowledge/{fact}").json()
    assert set(body["knowledge_ids"]) == {fact, copy}
    assert set(_contents(store)) == {
        "Takes lithium and sertraline",
        "Flying to Lisbon in June",
    }


# -- A group can't carry a row that stopped being the fact ------------------


def test_a_grouped_row_merged_into_a_fuller_wording_leaves_the_group(store):
    first = store.store(category="fact", content=SERTRALINE, sensitive=True)
    copy = store.store(
        category="note", content="On sertraline (health info)", source="llm_extract"
    )
    assert _group(store, SERTRALINE) is not None
    assert _group(store, SERTRALINE) == _group(store, "On sertraline (health info)")

    # The user unmarks the fact; then a plain save folds a fuller wording in.
    store.update(first, sensitive=False)
    merged = store.store(category="fact", content=BOTH)

    assert merged == first, _contents(store)
    assert _group(store, BOTH) != _group(store, "On sertraline (health info)")
    store.update(copy, sensitive=True)
    assert store.forget_with_copies(copy).ids == [copy]
    assert BOTH in _contents(store)


def test_editing_a_copy_to_say_more_takes_it_out_of_the_group(store):
    fact = store.store(category="fact", content=LITHIUM, sensitive=True)
    copy = store.store(
        category="note", content="On lithium (health info)", source="llm_extract"
    )
    assert set(store.copies_of(fact)) == {copy}

    store.update(copy, content="On lithium and sertraline (health info)")

    assert store.copies_of(fact) == []
    assert store.forget_with_copies(fact).ids == [fact]
    assert _contents(store) == {"On lithium and sertraline (health info)": 1}
