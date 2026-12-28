# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise My work through the desktop routes against a real SQLite database."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.ui.database import ChatDatabase
from gaia.ui.routers import my_work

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
