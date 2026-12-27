# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A file being added is in the library from the start, whichever way it came in."""

import asyncio
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from gaia.llm.lemonade_manager import LemonadeManager
from gaia.ui import _chat_helpers as helpers
from gaia.ui.routers import documents
from gaia.ui.server import create_app
from gaia.ui.utils import document_copies_dir

pytestmark = pytest.mark.usefixtures("isolated_gaia_home")

READING = ("pending", "indexing")


class _Reader:
    """Stands in for the indexer: each file is read until the test lets it go."""

    def __init__(self):
        self.started: list = []
        self.stopped: list = []
        self.finish = threading.Event()
        self.error = None

    async def __call__(self, path, display_name=None, progress_key=None):
        self.started.append((Path(path), display_name, progress_key))
        try:
            while not self.finish.is_set():
                await asyncio.sleep(0.01)
        except asyncio.CancelledError:
            self.stopped.append(display_name)
            raise
        if self.error:
            raise self.error
        return 7


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(documents, "_QUICK_INDEX_S", 0.05)
    fake = _Reader()
    with patch("gaia.ui.server._index_document", fake):
        yield fake
        fake.finish.set()


@pytest.fixture
def app(isolated_gaia_home, monkeypatch):
    # Each app's startup check would hold the lock a later real index needs.
    monkeypatch.setattr(LemonadeManager, "ensure_ready", lambda *a, **k: False)
    return create_app(db_path=":memory:")


@pytest.fixture
def client(app, reader):
    with TestClient(app) as c:
        yield c


@pytest.fixture(params=["dropped", "path"])
def add(request, client, isolated_gaia_home):
    """Add a file the way the param names; both must behave alike."""

    def _add(name="survey.md", body=b"# River survey"):
        if request.param == "dropped":
            r = client.post("/api/documents/upload", files={"file": (name, body)})
        else:
            path = isolated_gaia_home / name
            path.write_bytes(body)
            r = client.post("/api/documents/upload-path", json={"filepath": str(path)})
        assert r.status_code == 200, r.text
        return r.json()

    return _add


def _rows(client):
    return client.get("/api/documents").json()["documents"]


def _row(client, doc_id):
    return next(d for d in _rows(client) if d["id"] == doc_id)


def _until(check, what):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.01)
    raise AssertionError(what)


def _settled(client, doc_id):
    _until(
        lambda: _row(client, doc_id)["indexing_status"] not in READING,
        "the file was never finished",
    )
    return _row(client, doc_id)


def test_a_file_is_listed_as_reading_before_it_is_read(client, reader, add):
    doc = add()
    assert doc["indexing_status"] == "indexing"
    assert [d["id"] for d in _rows(client)] == [doc["id"]]
    assert _row(client, doc["id"])["indexing_status"] == "indexing"
    # The row's id is where its progress is reported.
    assert reader.started[0][1:] == ("survey.md", doc["id"])

    reader.finish.set()
    row = _settled(client, doc["id"])
    assert (row["indexing_status"], row["chunk_count"]) == ("complete", 7)


@pytest.mark.parametrize("size_mb", [1.1, 3.0, 5.5])
def test_size_does_not_decide_whether_a_file_is_listed(client, reader, add, size_mb):
    # Long text PDFs are small: 300 pages is 1.1 MB, 800 pages 3 MB.
    doc = add("river.md", b"x" * int(size_mb * 1024 * 1024))
    assert doc["indexing_status"] == "indexing"
    assert [d["filename"] for d in _rows(client)] == ["river.md"]


def test_progress_is_reported_for_a_dropped_file(client, reader, add, monkeypatch):
    doc = add()
    progress = {"phase": "embedding", "done": 1200, "total": 7375}
    monkeypatch.setitem(helpers.INDEX_PROGRESS, doc["id"], progress)
    status = client.get(f"/api/documents/{doc['id']}/status").json()
    assert (status["indexing_status"], status["progress"]) == ("indexing", progress)


def test_a_quick_file_answers_with_its_outcome(client, reader, add):
    reader.finish.set()
    doc = add()
    assert (doc["indexing_status"], doc["chunk_count"]) == ("complete", 7)


def test_the_same_file_twice_is_read_once(client, reader, add):
    first = add()
    second = add()
    assert second["id"] == first["id"]
    assert second["indexing_status"] == "indexing"
    assert len(reader.started) == 1
    assert len(_rows(client)) == 1
    reader.finish.set()
    assert _settled(client, first["id"])["indexing_status"] == "complete"
    assert add()["chunk_count"] == 7
    assert len(reader.started) == 1


def test_a_dropped_repeat_leaves_one_copy(client, reader):
    for _ in range(2):
        client.post("/api/documents/upload", files={"file": ("a.md", b"same")})
    assert [p.name for p in document_copies_dir().iterdir()] == ["a.md"]


def test_several_files_are_all_listed_at_once(client, reader, add):
    names = [f"part-{i}.md" for i in range(5)]
    for name in names:
        add(name, name.encode())
    rows = _rows(client)
    assert {d["filename"] for d in rows} == set(names)
    assert {d["indexing_status"] for d in rows} == {"indexing"}
    reader.finish.set()
    assert {_settled(client, d["id"])["indexing_status"] for d in rows} == {"complete"}


def test_a_failure_halfway_is_said_on_the_row(client, reader, add):
    doc = add()
    reader.error = RuntimeError("the search model stopped")
    reader.finish.set()
    row = _settled(client, doc["id"])
    assert row["indexing_status"] == "failed"
    assert row["last_error"] == "the search model stopped"


def test_a_failed_file_added_again_is_read_again(client, reader, add):
    doc = add()
    reader.error = RuntimeError("the search model stopped")
    reader.finish.set()
    _settled(client, doc["id"])
    reader.error = None
    again = add()
    assert again["id"] == doc["id"]
    row = _settled(client, doc["id"])
    assert (row["indexing_status"], row["last_error"]) == ("complete", None)


def test_cancelled_then_added_again_is_read_to_the_end(client, reader, add):
    doc = add()
    assert client.post(f"/api/documents/{doc['id']}/cancel").status_code == 200
    assert _row(client, doc["id"])["indexing_status"] == "cancelled"
    again = add()
    assert again["id"] == doc["id"]
    # The stopped run ends after the new one began, and must not touch its row.
    _until(lambda: reader.stopped == ["survey.md"], "the first run was never stopped")
    assert _row(client, doc["id"])["indexing_status"] == "indexing"
    reader.finish.set()
    assert _settled(client, doc["id"])["indexing_status"] == "complete"


def test_removing_a_file_stops_reading_it(client, reader, add):
    doc = add()
    assert client.delete(f"/api/documents/{doc['id']}").status_code == 200
    _until(lambda: reader.stopped, "it kept reading a removed file")
    assert _rows(client) == []


def test_closing_the_app_leaves_a_row_that_says_so(app, reader, isolated_gaia_home):
    with TestClient(app) as c:
        r = c.post("/api/documents/upload", files={"file": ("a.md", b"long")})
        doc_id = r.json()["id"]
        db = app.state.db
        with patch.object(db, "close"):
            c.__exit__(None, None, None)
            row = db.get_document(doc_id)
    assert row["indexing_status"] == "failed"
    assert "interrupted when GAIA closed" in row["last_error"]
    assert "Retry" in row["last_error"]
    assert Path(row["filepath"]).is_file(), "Retry needs the copy"
