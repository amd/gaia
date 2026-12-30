# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise My work through the desktop routes against a real SQLite database."""

import asyncio
import json
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.ui.database import ChatDatabase
from gaia.ui.routers import my_work, sessions

ROOT = "/api/my-work"
UI = {"X-Gaia-UI": "1"}


@pytest.fixture
def db(tmp_path):
    database = ChatDatabase(str(tmp_path / "personal.db"))
    yield database
    database.close()


@pytest.fixture
def client(db):
    app = FastAPI()
    app.state.db = db
    app.include_router(my_work.router)
    return TestClient(app, client=("127.0.0.1", 50000), headers=UI)


def test_the_pc_owns_its_projects(client):
    for headers in ({"X-Gaia-UI": ""}, {**UI, "X-Forwarded-For": "10.0.0.5"}):
        pc = TestClient(client.app, client=("127.0.0.1", 50000), headers=headers)
        assert pc.get(ROOT).status_code == 403
        assert pc.get(f"{ROOT}/creations").status_code == 403
        assert pc.post(f"{ROOT}/creations/search", json={}).status_code == 403
        assert pc.post(f"{ROOT}/chats/search", json={}).status_code == 403
        assert pc.post(f"{ROOT}/exchanges", json={}).status_code == 403
        assert pc.put(ROOT, json={}).status_code == 403


def test_two_windows_cannot_clobber_the_same_decision(client):
    first = client.get(ROOT).json()
    assert first["revision"] == 0 and first["mode"] == "personal"
    project = {
        "id": "launch",
        "name": "Product launch",
        "archived": False,
        "updated": 1000,
        "links": [{"id": "a", "kind": "chat", "message_id": 123}],
        "notes": "Wait for the board.",
        "next_step": "Read the minutes",
    }
    watch = {
        "kind": "project",
        "id": "launch",
        "due": None,
        "seen": "2026-01-01",
        "note": "Until the deck changes",
        "paused": False,
        "shelved": True,
    }
    put = client.put(ROOT, json={**first, "projects": [project], "watches": [watch]})
    assert put.status_code == 200, put.text
    assert client.put(ROOT, json=first).status_code == 409
    assert client.get(ROOT).json() == put.json()
    assert put.json()["projects"] == [project]
    assert put.json()["watches"] == [watch]
    assert (
        client.put(ROOT, json={**put.json(), "projects": [project] * 2}).status_code
        == 422
    )
    assert (
        client.put(ROOT, json={**put.json(), "mode": "examples"}).json()["revision"]
        == 2
    )


@pytest.fixture
def project_desk(client):
    desk = client.get(ROOT).json()
    project = {
        "id": "launch",
        "name": "Product launch",
        "archived": False,
        "updated": 1000,
        "links": [],
        "notes": "Private notes",
        "next_step": "",
    }
    # A pre-task client has no tasks key.
    desk.pop("tasks")
    saved = client.put(ROOT, json={**desk, "projects": [project]})
    assert saved.status_code == 200
    result = saved.json()
    assert result["tasks"] == []
    result["tasks"] = [
        {
            "id": "review",
            "project_id": project["id"],
            "title": "Read the draft",
            "status": "waiting",
            "owner": "Jules",
            "notes": "Confirm the date.",
            "due_date": "2028-02-29",
            "due_at": None,
            "planned_date": "2028-02-23",
            "created_at": 910,
            "updated": 999,
            "completed_at": None,
        }
    ]
    return result


def test_tasks_survive_old_clients_and_stale_windows(client, db, project_desk):
    first = client.put(ROOT, json=project_desk).json()
    assert first["tasks"] == project_desk["tasks"]
    assert "Private notes" not in str(first["tasks"])
    legacy = {k: v for k, v in first.items() if k != "tasks"}
    assert client.put(ROOT, json=legacy).status_code == 409
    done = dict(
        first["tasks"][0],
        status="done",
        due_date=None,
        due_at=1200,
        updated=1311,
        completed_at=1301,
    )
    second = client.put(ROOT, json={**first, "tasks": [done]})
    assert second.status_code == 200
    assert client.put(ROOT, json=first).status_code == 409
    assert my_work.load_desk(db).tasks[0].model_dump() == done
    assert client.get(ROOT).json()["projects"] == first["projects"]
    assert client.put(ROOT, json={**second.json(), "projects": []}).status_code == 422
    assert client.put(ROOT, json={**second.json(), "tasks": []}).status_code == 200


@pytest.mark.parametrize(
    "change",
    [
        {"title": "   "},
        {"project_id": "other"},
        {"status": "done"},
        {"status": "done", "completed_at": 899},
        {"status": "done", "completed_at": 1000},
        {"completed_at": 987},
        {"updated": 1},
        {"due_date": "2026-02-29"},
        {"planned_date": "20261231"},
        {"due_at": 1100},
        {"due_at": 253402300800000, "due_date": None},
        {"owner": "x" * 101},
        {"grants": ["other"]},
        {"chat_id": "a"},
    ],
)
def test_invalid_task_leaves_desk_unchanged(client, project_desk, change):
    before = client.get(ROOT).json()
    project_desk["tasks"][0].update(change)
    assert client.put(ROOT, json=project_desk).status_code == 422
    assert client.get(ROOT).json() == before


def test_duplicate_task_ids_rejected_even_across_projects(client, project_desk):
    project_desk["projects"].append(dict(project_desk["projects"][0], id="home"))
    project_desk["tasks"].append(dict(project_desk["tasks"][0], project_id="home"))
    assert client.put(ROOT, json=project_desk).status_code == 422


def test_writes_are_atomic_between_db_connections(db, tmp_path):
    other = ChatDatabase(str(tmp_path / "personal.db"))
    try:
        assert db.compare_and_set_setting("project", None, "launch")
        assert not other.compare_and_set_setting("project", None, "ski")
        assert other.compare_and_set_setting("project", "launch", "climb")
        assert not db.compare_and_set_setting("project", "launch", "trip")
        assert db.get_setting("project") == "climb"
    finally:
        other.close()


def test_unknown_data_is_preserved_on_read_and_write_errors(client, db):
    first = client.get(ROOT).json()
    db.set_setting(my_work._KEY, "corrupt")
    assert client.get(ROOT).status_code == 500
    assert client.put(ROOT, json=first).status_code == 500
    assert db.get_setting(my_work._KEY) == "corrupt"
    assert client.get(ROOT).json()["detail"]["status"] == "unreadable"


def test_an_unreadable_desk_can_be_set_aside_without_losing_it(client, db):
    first = client.get(ROOT).json()
    saved = client.put(ROOT, json=first).json()
    assert client.post(f"{ROOT}/set-aside").json() == saved  # readable: untouched
    raw = json.dumps({**saved, "from_a_newer_version": 1})
    db.set_setting(my_work._KEY, raw)
    assert client.post(f"{ROOT}/set-aside").json() == first
    assert client.get(ROOT).json() == first
    kept = db._conn.execute(
        "SELECT value FROM settings WHERE key LIKE ?", (my_work._KEY + ".unreadable.%",)
    ).fetchall()
    assert [row[0] for row in kept] == [raw]
    client.headers["X-Gaia-UI"] = ""
    assert client.post(f"{ROOT}/set-aside").status_code == 403


def record(db, session, path, **extra):
    return db.add_message(
        session["id"],
        "assistant",
        "In the answer only",
        turn_summary={"files": [{"path": path}], **extra},
    )


def test_creations_link_to_a_turn_without_leaking_transcripts_or_private_paths(
    client, db
):
    path = "/work/board.pdf"
    source = db.create_session("Board meeting")
    record(db, db.create_session("Private", private=True), "/patient.pdf")
    record(db, db.create_session("Test", kind="eval"), "/eval.pdf")
    record(db, db.create_session("Bot", kind="scheduled"), "/bot.pdf")
    first = record(db, source, path)
    last = record(
        db, source, path, outputs=[{"kind": "image", "path": path, "detail": "Secret"}]
    )
    record(db, db.create_session("Home"), "/family/board.pdf")
    result = client.get(f"{ROOT}/creations")
    assert result.status_code == 200
    assert "Secret" not in result.text and "In the answer" not in result.text
    items = result.json()["items"]
    assert [i["path"] for i in items] == ["/family/board.pdf", path, path]
    assert items[1]["key"] == items[2]["key"] != items[0]["key"]
    assert [i["message_id"] for i in items[1:]] == [last, first]
    db.update_session(source["id"], private=True)
    assert len(client.get(f"{ROOT}/creations").json()["items"]) == 1


def test_cursor_does_not_skip_an_older_write_or_repeat_a_new_one(client, db):
    chat = db.create_session("Versions")
    first = record(db, chat, "first.py")
    for i in range(99):
        record(db, chat, f"part-{i}.py")
    record(db, chat, "broken", outputs="invalid")
    page = client.get(f"{ROOT}/creations").json()
    assert len(page["items"]) == 99 and page["unreadable"] == 1
    record(db, chat, "new.py")
    older = client.get(f"{ROOT}/creations", params={"before": page["before"]}).json()
    assert [item["message_id"] for item in older["items"]] == [first]
    assert older["before"] is None
    assert client.get(f"{ROOT}/creations?before=-1").status_code == 422


def test_one_exchange_can_be_selected_without_copying_an_unrelated_discussion(
    client, db
):
    chat = db.create_session("Pricing")
    db.add_message(chat["id"], "user", "A private question")
    one = db.add_message(chat["id"], "assistant", "Invite 12 teams")
    two = db.add_message(chat["id"], "assistant", "Hiring " * 100)
    hidden = record(db, db.create_session("Secret", private=True), "tax.pdf")
    scheduled = record(db, db.create_session("Check", kind="scheduled"), "other.pdf")
    browse = {"chat": chat["id"], "selected": [], "before": None}
    rows = client.post(f"{ROOT}/exchanges", json=browse).json()
    assert rows["before"] is None
    assert [a["message_id"] for a in rows["items"]] == [two, one]
    assert rows["items"][0]["excerpt"].endswith("…")
    assert len(rows["items"][0]["excerpt"]) <= 241
    links = {"chat": None, "selected": [one, hidden, scheduled], "before": None}
    picked = client.post(f"{ROOT}/exchanges", json=links)
    assert [v["excerpt"] for v in picked.json()["items"]] == ["Invite 12 teams"]
    assert "Hiring" not in picked.text
    assert "private question" not in picked.text
    db.update_session(chat["id"], private=True)
    for req in (browse, links):
        assert client.post(f"{ROOT}/exchanges", json=req).json()["items"] == []
    mixed = {**browse, "selected": [one]}
    assert client.post(f"{ROOT}/exchanges", json=mixed).status_code == 422


def test_work_search_limits_visible_hits_and_returns_the_exact_turn(client, db):
    chat = db.create_session("Weekend trip")
    db.add_message(chat["id"], "user", "Which place?")
    first = db.add_message(chat["id"], "assistant", "Try Mount Bárker")
    db.add_message(chat["id"], "user", "Barker it is")
    title_only = db.create_session("Barker costs")
    for kind in ("eval", "scheduled"):
        db.create_session("Barker automated", kind=kind)
    for i in range(22):
        hidden = db.create_session(f"Barker private {i}", private=True)
        db.add_message(hidden["id"], "user", "Barker booking number")

    path = f"{ROOT}/chats/search"
    response = client.post(path, json={"text": "barker"})
    assert response.status_code == 200
    hits = response.json()
    assert hits["query"] == "barker"
    assert hits["truncated"] is False
    matches = {r["session_id"]: r for r in hits["results"]}
    assert set(matches) == {chat["id"], title_only["id"]}
    assert matches[title_only["id"]]["message_id"] is None
    assert matches[chat["id"]]["message_id"] == first
    assert matches[chat["id"]]["snippet"]["match"] == "Bárker"

    sidebar, truncated = db.search_sessions("Barker")
    assert truncated and len(sidebar) == 20
    assert all("message_id" not in hit for hit in sidebar)
    db.update_session(chat["id"], private=True)
    remaining = client.post(path, json={"text": "barker"}).json()
    assert remaining["results"] == [matches[title_only["id"]]]


def test_work_search_accepts_the_same_input_length_as_creations(client, db):
    path = f"{ROOT}/chats/search"
    query = "z" * 240
    chat = db.create_session("Reference")
    mid = db.add_message(chat["id"], "user", query)
    data = client.post(path, json={"text": query}).json()
    assert data["results"][0]["message_id"] == mid
    for text in ("", query + "z"):
        assert client.post(path, json={"text": text}).status_code == 422


def test_long_chats_open_on_the_latest_exchange(client, db):
    chat = db.create_session("Alpha")
    for i in range(23):
        db.add_message(chat["id"], "assistant", f"Answer {i}")
    query = {"chat": chat["id"], "selected": [], "before": None}
    first = client.post(f"{ROOT}/exchanges", json=query).json()
    assert len(first["items"]) == 20
    query["before"] = first["before"]
    last = client.post(f"{ROOT}/exchanges", json=query).json()
    assert last["before"] is None
    assert [x["excerpt"] for x in last["items"]] == ["Answer 2", "Answer 1", "Answer 0"]


def test_sparse_file_history_resumes_at_the_first_unexamined_message(client, db):
    chat = db.create_session("Old project")
    first = record(db, chat, "/deliveries/first.pdf")
    # A year of unrelated questions and no file writes in the latest window.
    with db._transaction():
        db._conn.executemany(
            "INSERT INTO messages (session_id, role, content) VALUES (?, 'user', 'hello')",
            [(chat["id"],)] * 1000,
        )
    page = client.get(f"{ROOT}/creations").json()
    assert page["items"] == []
    assert page["before"] == first + 1
    older = client.get(f"{ROOT}/creations", params={"before": page["before"]}).json()
    assert [row["message_id"] for row in older["items"]] == [first]
    assert older["before"] is None
    found = client.post(
        f"{ROOT}/creations/search",
        json={"text": "deliveries", "before": None, "project": None},
    ).json()
    assert found["items"] == older["items"]
    assert found["before"] is None


def test_search_older_creations_and_scope_them_by_whole_or_selected_chats(client, db):
    chat = db.create_session("Weekly review")
    one = record(db, chat, "/Board/Q3/Résumé.pdf")
    record(db, chat, "/Hiring/Q3/Résumé.pdf")
    other = db.create_session("Staff")
    two = record(db, other, "/Staff/Q3.txt")
    for i in range(120):
        record(db, db.create_session("Unrelated"), f"/data/out-{i}.txt")
    record(db, db.create_session("Secret", private=True), "/Board/Q3/Résumé.pdf")
    path = f"{ROOT}/creations/search"
    query = {"text": "review q3 résumé board", "project": None, "before": None}
    found = client.post(path, json=query).json()
    assert found["before"] is None
    assert [i["message_id"] for i in found["items"]] == [one]
    assert "Weekly" not in str(found)
    query.update(text="", project="one")
    assert client.post(path, json=query).status_code == 404
    project = {
        "id": "one",
        "name": "Launch",
        "links": [
            {"kind": "chat", "id": chat["id"], "message_id": one},
            {"kind": "chat", "id": other["id"], "message_id": None},
        ],
        "notes": "",
        "next_step": "",
        "archived": False,
        "updated": 200,
    }
    desk = client.get(ROOT).json()
    saved = client.put(ROOT, json={**desk, "projects": [project]})
    assert saved.status_code == 200
    rows = client.post(path, json=query).json()["items"]
    assert [r["message_id"] for r in rows] == [two, one]
    project["links"][0]["id"] = "mismatched"
    assert (
        client.put(ROOT, json={**saved.json(), "projects": [project]}).status_code
        == 200
    )
    rows = client.post(path, json=query).json()["items"]
    assert [r["message_id"] for r in rows] == [two]
    project["links"].append(project["links"][0])
    assert client.put(ROOT, json={**desk, "projects": [project]}).status_code == 422


@pytest.fixture
def no_memory(monkeypatch):
    """Leave the real memory database alone."""
    monkeypatch.setattr(sessions, "get_memory_store", MagicMock())
    monkeypatch.setattr(sessions, "forget_chat", MagicMock())
    monkeypatch.setattr(sessions.file_snapshots, "delete_session", MagicMock())


def test_deleting_a_private_chat_takes_its_words_out_of_the_follows(
    db, client, no_memory
):
    def follow(kind, target):
        return {
            "kind": kind,
            "id": target,
            "due": 1000,
            "seen": "1",
            "note": "Call lawyer",
            "paused": False,
            "shelved": False,
        }

    private = db.create_session(title="Divorce", private=True)
    other = db.create_session(title="Trip")
    held = {
        name: db.add_document(f"{name}.pdf", f"C:/{name}.pdf", name, 1, 1)["id"]
        for name in ("tax", "shared")
    }
    db.attach_document(private["id"], held["tax"])
    db.attach_document(private["id"], held["shared"])
    db.attach_document(other["id"], held["shared"])
    desk = client.get(ROOT).json()
    watches = [
        follow("chat", private["id"]),
        follow("chat", other["id"]),
        follow("document", held["tax"]),
        follow("document", held["shared"]),
    ]
    assert client.put(ROOT, json={**desk, "watches": watches}).status_code == 200

    client.app.state.session_locks = {}
    client.app.state.document_locks = {}
    for chat in (private, other):
        assert asyncio.run(
            sessions.remove_session(client.app, db, db.get_session(chat["id"]))
        )

    after = client.get(ROOT).json()
    assert [(w["id"], w["note"]) for w in after["watches"]] == [
        (other["id"], "Call lawyer"),
        (held["tax"], ""),
        (held["shared"], "Call lawyer"),
    ]
    assert after["revision"] == 2


def test_an_unreadable_desk_never_blocks_deleting_a_chat(db, client, no_memory):
    private = db.create_session(title="Divorce", private=True)
    db.set_setting(my_work._KEY, "{broken")
    client.app.state.session_locks = {}
    client.app.state.document_locks = {}
    assert asyncio.run(
        sessions.remove_session(client.app, db, db.get_session(private["id"]))
    )
    assert db.get_setting(my_work._KEY) == "{broken"
