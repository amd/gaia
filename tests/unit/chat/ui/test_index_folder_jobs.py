# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Adding a folder is a background job the Documents dialog can watch.

``POST /api/documents/index-folder`` answers at once with a job; the files
index one at a time and each shows in the library as it finishes. A file
that can't be read is reported with its reason, not swallowed, and Cancel
stops the job while what it added stays (#10930).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import threading
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest
from fastapi.testclient import TestClient

import gaia.rag.sdk as rag_sdk
import gaia.ui._chat_helpers as helpers
from gaia.ui.utils import DOCUMENT_ROOTS_ENV, compute_file_hash

pytestmark = pytest.mark.allow_network  # TestClient only; nothing leaves the machine


@pytest.fixture
def home(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    monkeypatch.delenv(DOCUMENT_ROOTS_ENV, raising=False)
    return fake_home


@pytest.fixture
def client(home):
    from gaia.ui.server import create_app

    # The job runs on between requests, so the client keeps its loop.
    with TestClient(create_app(db_path=":memory:")) as c:
        yield c


def _start(client, folder: Path) -> dict:
    resp = client.post(
        "/api/documents/index-folder",
        json={"folder_path": str(folder), "recursive": False},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _job(client, job_id: str) -> dict:
    resp = client.get(f"/api/documents/index-jobs/{job_id}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _wait(
    client, job_id: str, until=lambda job: job["state"] != "running", timeout_s=30.0
):
    deadline = time.monotonic() + timeout_s
    job = _job(client, job_id)
    while not until(job):
        assert time.monotonic() < deadline, f"job never reached the state: {job}"
        time.sleep(0.03)
        job = _job(client, job_id)
    return job


def _library(client) -> dict:
    return {d["filename"]: d for d in client.get("/api/documents").json()["documents"]}


def _states(job: dict) -> dict:
    return {f["file"]: f["state"] for f in job["files"]}


class _Gate:
    """A fake index that holds each file until the test lets it go."""

    def __init__(self, chunks: int = 3):
        self.released: set = set()
        self.chunks = chunks
        self.seen: list = []
        self.hold = threading.Event()  # set: files wait to be released by name

    async def __call__(self, path, progress_key=None, **_kwargs):
        self.seen.append(Path(path).name)
        while self.hold.is_set() and Path(path).name not in self.released:
            await asyncio.sleep(0.02)
        return self.chunks


def _files(folder: Path, names) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_text(f"Notes in {name}.", encoding="utf-8")


class TestLifecycle:
    def test_the_request_returns_at_once_with_every_file_queued(self, home, client):
        folder = home / "reports"
        _files(folder, ["a.txt", "b.md", "c.csv"])
        gate = _Gate()
        gate.hold.set()

        with patch("gaia.ui.server._index_document", gate):
            # No file is released yet, so a request that waited for one never returns.
            job = _start(client, folder)

            assert job["state"] == "running" and job["total"] == 3
            assert set(_states(job).values()) <= {"queued", "extracting"}
            assert job["job_id"]
            for name in ("a.txt", "b.md", "c.csv"):
                gate.released.add(name)
            job = _wait(client, job["job_id"])

        assert job["state"] == "done"
        assert _states(job) == {"a.txt": "done", "b.md": "done", "c.csv": "done"}
        assert job["indexed"] == 3 and job["failed"] == 0
        assert sorted(d["filename"] for d in job["documents"]) == [
            "a.txt",
            "b.md",
            "c.csv",
        ]
        assert all(f["doc_id"] and f["chunk_count"] == 3 for f in job["files"])

    def test_a_finished_file_is_in_the_library_before_the_next_one_ends(
        self, home, client
    ):
        folder = home / "reports"
        _files(folder, ["a.txt", "b.txt"])
        gate = _Gate()
        gate.hold.set()

        with patch("gaia.ui.server._index_document", gate):
            job_id = _start(client, folder)["job_id"]
            gate.released.add("a.txt")
            job = _wait(client, job_id, lambda j: _states(j)["a.txt"] == "done")

            assert _states(job) == {"a.txt": "done", "b.txt": "extracting"}
            library = _library(client)
            assert library["a.txt"]["indexing_status"] == "complete"
            assert library["b.txt"]["indexing_status"] == "pending"
            gate.released.add("b.txt")
            _wait(client, job_id)

        assert set(_library(client)) == {"a.txt", "b.txt"}

    def test_a_file_reports_pages_then_chunks_while_it_runs(self, home, client):
        folder = home / "reports"
        _files(folder, ["long.txt"])
        key_seen = {}

        async def slow(path, progress_key=None, **_kwargs):
            key_seen["key"] = progress_key
            helpers.INDEX_PROGRESS[progress_key] = {
                "phase": "reading",
                "done": 4,
                "total": 10,
            }
            await asyncio.sleep(0.4)
            helpers.INDEX_PROGRESS[progress_key] = {
                "phase": "embedding",
                "done": 12,
                "total": 40,
            }
            await asyncio.sleep(0.4)
            helpers.INDEX_PROGRESS.pop(progress_key, None)
            return 40

        with patch("gaia.ui.server._index_document", slow):
            job_id = _start(client, folder)["job_id"]
            reading = _wait(client, job_id, lambda j: j["files"][0]["pages_done"] == 4)
            embedding = _wait(
                client, job_id, lambda j: j["files"][0]["state"] == "embedding"
            )
            done = _wait(client, job_id)

        assert reading["files"][0]["state"] == "extracting"
        assert (
            reading["files"][0]["pages_done"],
            reading["files"][0]["pages_total"],
        ) == (4, 10)
        assert (
            embedding["files"][0]["chunks_done"],
            embedding["files"][0]["chunks_total"],
        ) == (12, 40)
        assert (
            done["files"][0]["state"] == "done"
            and done["files"][0]["chunk_count"] == 40
        )
        assert key_seen["key"] == f"job:{job_id}:0"

    def test_jobs_are_listed_running_first_and_an_unknown_one_is_404(
        self, home, client
    ):
        _files(home / "one", ["a.txt"])
        _files(home / "two", ["b.txt"])
        gate = _Gate()

        with patch("gaia.ui.server._index_document", gate):
            first = _start(client, home / "one")["job_id"]
            _wait(client, first)
            gate.hold.set()
            second = _start(client, home / "two")["job_id"]
            listed = client.get("/api/documents/index-jobs").json()["jobs"]
            assert [j["job_id"] for j in listed] == [second, first]
            assert [j["state"] for j in listed] == ["running", "done"]
            gate.released.add("b.txt")
            _wait(client, second)

        assert client.get("/api/documents/index-jobs/nope").status_code == 404

    def test_an_empty_folder_is_a_finished_job(self, home, client):
        folder = home / "empty"
        folder.mkdir()
        (folder / "setup.exe").write_bytes(b"MZ")

        job = _start(client, folder)

        assert job["state"] == "done" and job["files"] == []
        assert job["skipped"] == 1 and job["skipped_files"] == [
            {"file": "setup.exe", "reason": "unsupported_type"}
        ]


class TestCancel:
    def test_cancel_stops_after_the_current_file_and_keeps_what_was_added(
        self, home, client
    ):
        folder = home / "reports"
        _files(folder, ["a.txt", "b.txt", "c.txt"])
        gate = _Gate()
        gate.hold.set()

        with patch("gaia.ui.server._index_document", gate):
            job_id = _start(client, folder)["job_id"]
            gate.released.add("a.txt")
            # A file says "extracting" while it is hashed, before the index sees it.
            _wait(client, job_id, lambda j: "b.txt" in gate.seen)

            resp = client.post(f"/api/documents/index-jobs/{job_id}/cancel")
            assert resp.status_code == 200 and resp.json() == {
                "cancelled": True,
                "job_id": job_id,
            }
            job = _wait(client, job_id)

        assert job["state"] == "cancelled"
        assert _states(job) == {
            "a.txt": "done",
            "b.txt": "cancelled",
            "c.txt": "cancelled",
        }
        assert job["indexed"] == 1
        # The file it was on never got a row; the one it finished stays.
        assert set(_library(client)) == {"a.txt"}
        assert gate.seen == ["a.txt", "b.txt"]

    def test_a_second_folder_waits_for_the_first(self, home, client):
        _files(home / "one", ["a.txt"])
        _files(home / "two", ["b.txt"])
        gate = _Gate()
        gate.hold.set()

        with patch("gaia.ui.server._index_document", gate):
            first = _start(client, home / "one")["job_id"]
            resp = client.post(
                "/api/documents/index-folder",
                json={"folder_path": str(home / "two"), "recursive": False},
            )
            assert resp.status_code == 409
            detail = resp.json()["detail"]
            assert detail["status"] == "folder_job_running"
            assert detail["folder"].endswith("one")
            assert "Stop adding" in detail["message"]
            gate.released.add("a.txt")
            _wait(client, first)
            assert _start(client, home / "two")["state"] == "running"
            gate.released.add("b.txt")

    def test_cancelling_a_finished_job_is_refused(self, home, client):
        folder = home / "reports"
        _files(folder, ["a.txt"])
        gate = _Gate()

        with patch("gaia.ui.server._index_document", gate):
            job_id = _start(client, folder)["job_id"]
            _wait(client, job_id)

        resp = client.post(f"/api/documents/index-jobs/{job_id}/cancel")
        assert resp.status_code == 409
        assert client.post("/api/documents/index-jobs/nope/cancel").status_code == 404


class TestAJobThatBreaks:
    def test_an_error_outside_any_file_ends_the_job_failed_and_frees_the_next(
        self, home, client, monkeypatch
    ):
        _files(home / "one", ["a.txt", "b.txt"])
        _files(home / "two", ["c.txt"])

        @contextlib.contextmanager
        def embedder_fails():
            raise RuntimeError("embedder could not load")
            yield  # pylint: disable=unreachable

        with monkeypatch.context() as m:
            m.setattr(helpers, "one_embedder_load", embedder_fails)
            job = _wait(client, _start(client, home / "one")["job_id"])

        assert job["state"] == "failed"
        assert job["error"] == "embedder could not load"
        assert _states(job) == {"a.txt": "failed", "b.txt": "failed"}
        assert {f["error"] for f in job["files"]} == {"embedder could not load"}
        # The dialog's "failed after {done} of {total}" counts only files it tried.
        assert (job["indexed"], job["failed"], job["errors"]) == (0, 0, [])
        # The files it never reached can be retried, with the reason.
        library = _library(client)
        for name in ("a.txt", "b.txt"):
            assert library[name]["indexing_status"] == "failed"
            assert library[name]["last_error"] == "embedder could not load"

        with patch("gaia.ui.server._index_document", _Gate()):
            second = _start(client, home / "two")
            assert _wait(client, second["job_id"])["state"] == "done"


class _EmbedsNothing(rag_sdk.RAGSDK):
    """The real SDK with a stand-in embedder, so a test needs no model server."""

    def __init__(self, config=None, path_validator=None):
        with patch("gaia.rag.sdk.AgentSDK"):
            super().__init__(config, path_validator)
        self._load_embedder = lambda: None
        self._encode_texts = lambda texts, **_: np.ones(
            (len(texts), 4), dtype="float32"
        )
        self._get_hmac_key = lambda: b"test-cache-key" * 3


@pytest.fixture
def real_rag(monkeypatch):
    monkeypatch.setattr(rag_sdk, "RAGSDK", _EmbedsNothing)


class TestFailuresAreReported:
    def test_a_corrupt_docx_and_an_empty_file_are_named_with_their_reasons(
        self, home, client, real_rag
    ):
        folder = home / "mixed"
        folder.mkdir()
        (folder / "a_report.txt").write_text(
            "The launch is on Tuesday in Lisbon. " * 20
        )
        (folder / "b_broken.docx").write_bytes(b"PK\x03\x04 not a real word file" * 50)
        (folder / "c_empty.txt").write_bytes(b"")

        job_id = _start(client, folder)["job_id"]
        job = _wait(client, job_id, timeout_s=120)

        assert job["state"] == "done"
        by_file = {f["file"]: f for f in job["files"]}
        assert by_file["a_report.txt"]["state"] == "done"
        assert by_file["a_report.txt"]["chunk_count"] >= 1
        broken = by_file["b_broken.docx"]
        assert broken["state"] == "failed"
        assert broken["error_kind"] == "corrupted"
        assert "corrupt" in broken["error"].lower()
        empty = by_file["c_empty.txt"]
        assert empty["state"] == "failed"
        assert empty["error_kind"] == "empty_file"
        assert "empty" in empty["error"].lower()
        assert job["indexed"] == 1 and job["failed"] == 2
        assert {f["file"]: f["kind"] for f in job["failures"]} == {
            "b_broken.docx": "corrupted",
            "c_empty.txt": "empty_file",
        }

        # Each failed file has a library row saying why, to retry from.
        library = _library(client)
        assert library["a_report.txt"]["indexing_status"] == "complete"
        assert library["b_broken.docx"]["indexing_status"] == "failed"
        assert library["b_broken.docx"]["error_kind"] == "corrupted"
        assert library["c_empty.txt"]["indexing_status"] == "failed"
        assert library["c_empty.txt"]["error_kind"] == "empty_file"


#: An owner whose process has ended: the rows a killed server left.
_DEAD_OWNER = f"{os.getpid()}:0:a-killed-server"


def _snapshot(db_path: str, to: str) -> None:
    """The database as it is on disk right now, as a kill would leave it."""
    src, dst = sqlite3.connect(db_path), sqlite3.connect(to)
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()


class TestRestart:
    def _killed_mid_folder(self, home, tmp_path, monkeypatch) -> tuple:
        """Add a three-file folder, then take the database as a kill at b.txt leaves it."""
        from gaia.ui.server import create_app

        monkeypatch.setattr("gaia.ui.database.current_owner", lambda: _DEAD_OWNER)
        db_path, killed = str(tmp_path / "chat.db"), str(tmp_path / "killed.db")
        _files(home / "reports", ["a.txt", "b.txt", "c.txt"])
        gate = _Gate()
        gate.hold.set()
        with patch("gaia.ui.server._index_document", gate):
            with TestClient(create_app(db_path=db_path)) as client:
                job_id = _start(client, home / "reports")["job_id"]
                gate.released.add("a.txt")
                _wait(client, job_id, lambda j: _states(j)["b.txt"] == "extracting")
                # No shutdown hook runs in a kill: what is on disk is all there is.
                _snapshot(db_path, killed)
                gate.released.update({"b.txt", "c.txt"})
        monkeypatch.undo()
        return killed, job_id

    def test_a_killed_server_leaves_every_unfinished_file_interrupted(
        self, home, tmp_path, monkeypatch
    ):
        from gaia.ui import index_jobs
        from gaia.ui.restart_recovery import INTERRUPTED_INDEXING_ERROR
        from gaia.ui.server import create_app

        killed, job_id = self._killed_mid_folder(home, tmp_path, monkeypatch)
        monkeypatch.setattr(index_jobs, "_RUN", "later")
        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        with TestClient(create_app(db_path=killed)) as client:
            library = _library(client)
            assert library["a.txt"]["indexing_status"] == "complete"
            for name in ("b.txt", "c.txt"):
                assert library[name]["indexing_status"] == "failed"
                assert library[name]["last_error"] == INTERRUPTED_INDEXING_ERROR

            resp = client.get(f"/api/documents/index-jobs/{job_id}")
            assert resp.status_code == 404
            detail = resp.json()["detail"]
            assert detail["status"] == "folder_job_interrupted"
            assert "stopped partway" in detail["message"]

            # Retry adds it and gives the row its content key.
            with patch("gaia.ui.server._index_document", _Gate()):
                resp = client.post(f"/api/documents/{library['c.txt']['id']}/reindex")
            assert resp.status_code == 200, resp.text
            row = client.app.state.db.get_document(library["c.txt"]["id"])
            assert row["indexing_status"] == "complete"
            assert row["file_hash"] == compute_file_hash(home / "reports" / "c.txt")

            # Adding the folder again clears the rest, without a second row.
            with patch("gaia.ui.server._index_document", _Gate()):
                _wait(client, _start(client, home / "reports")["job_id"])
            library = _library(client)
            assert len(client.get("/api/documents").json()["documents"]) == 3
            assert {d["indexing_status"] for d in library.values()} == {"complete"}

    def test_stop_drops_the_waiting_rows_of_the_files_left(self, home, client):
        folder = home / "reports"
        _files(folder, ["a.txt", "b.txt", "c.txt"])
        gate = _Gate()
        gate.hold.set()

        with patch("gaia.ui.server._index_document", gate):
            job_id = _start(client, folder)["job_id"]
            # Every file is in the library, waiting, from the start.
            assert {d["indexing_status"] for d in _library(client).values()} == {
                "pending"
            }
            gate.released.add("a.txt")
            _wait(client, job_id, lambda j: _states(j)["b.txt"] == "extracting")
            client.post(f"/api/documents/index-jobs/{job_id}/cancel")
            _wait(client, job_id)

        assert set(_library(client)) == {"a.txt"}

    def test_an_unknown_job_from_this_run_has_ended(self, home, client):
        from gaia.ui import index_jobs

        resp = client.get(f"/api/documents/index-jobs/{index_jobs._RUN}-gone")
        assert resp.status_code == 404
        assert resp.json()["detail"]["status"] == "folder_job_expired"

    def test_re_adding_the_folder_clears_the_interrupted_rows(self, home, client):
        from gaia.ui.restart_recovery import INTERRUPTED_INDEXING_ERROR

        folder = home / "reports"
        _files(folder, ["b.txt"])
        db = client.app.state.db
        row = db.add_document(
            filename="b.txt",
            filepath=str(folder / "b.txt"),
            file_hash=compute_file_hash(folder / "b.txt"),
        )
        db.update_document_status(
            row["id"], "failed", last_error=INTERRUPTED_INDEXING_ERROR
        )

        with patch("gaia.ui.server._index_document", _Gate()):
            _wait(client, _start(client, folder)["job_id"])

        assert _library(client)["b.txt"]["indexing_status"] == "complete"
        assert _library(client)["b.txt"]["chunk_count"] == 3


class TestOneRowPerFile:
    def _killed_before_any_file(self, home, tmp_path, monkeypatch) -> str:
        """Add a folder of two files with the same bytes; take the database as a kill leaves it."""
        from gaia.ui.server import create_app

        monkeypatch.setattr("gaia.ui.database.current_owner", lambda: _DEAD_OWNER)
        folder = home / "scans"
        folder.mkdir()
        for name in ("a.txt", "b.txt"):
            (folder / name).write_text("The same pages, scanned twice.", "utf-8")
        db_path, killed = str(tmp_path / "chat.db"), str(tmp_path / "killed.db")
        gate = _Gate()
        gate.hold.set()
        with patch("gaia.ui.server._index_document", gate):
            with TestClient(create_app(db_path=db_path)) as client:
                job_id = _start(client, folder)["job_id"]
                _wait(client, job_id, lambda j: _states(j)["a.txt"] == "extracting")
                _snapshot(db_path, killed)
                gate.released.update({"a.txt", "b.txt"})
        monkeypatch.undo()
        monkeypatch.setattr(Path, "home", staticmethod(lambda: home))
        return killed

    def test_retrying_both_copies_keeps_one_row(self, home, tmp_path, monkeypatch):
        from gaia.ui.server import create_app

        killed = self._killed_before_any_file(home, tmp_path, monkeypatch)
        with TestClient(create_app(db_path=killed)) as client:
            rows = _library(client)
            with patch("gaia.ui.server._index_document", _Gate()):
                first = client.post(f"/api/documents/{rows['a.txt']['id']}/reindex")
                second = client.post(f"/api/documents/{rows['b.txt']['id']}/reindex")

            assert first.status_code == second.status_code == 200
            assert second.json()["id"] == rows["a.txt"]["id"]
            library = _library(client)
            assert set(library) == {"a.txt"}
            assert library["a.txt"]["indexing_status"] == "complete"

    def test_adding_the_folder_again_adopts_its_interrupted_rows(
        self, home, tmp_path, monkeypatch
    ):
        from gaia.ui.server import create_app

        killed = self._killed_before_any_file(home, tmp_path, monkeypatch)
        with TestClient(create_app(db_path=killed)) as client:
            ids = {name: d["id"] for name, d in _library(client).items()}
            gate = _Gate()
            gate.hold.set()
            with patch("gaia.ui.server._index_document", gate):
                job = _start(client, home / "scans")
                # No second row: the interrupted ones wait again.
                assert {
                    n: d["indexing_status"] for n, d in _library(client).items()
                } == {"a.txt": "pending", "b.txt": "pending"}
                gate.released.update({"a.txt", "b.txt"})
                _wait(client, job["job_id"])

            library = _library(client)
            assert set(library) == {"a.txt"}
            assert library["a.txt"]["id"] == ids["a.txt"]
            assert library["a.txt"]["indexing_status"] == "complete"


class TestRemovingAWaitingFile:
    def test_a_removed_waiting_row_is_skipped_not_brought_back(self, home, client):
        folder = home / "reports"
        _files(folder, ["a.txt", "b.txt", "c.txt"])
        gate = _Gate()
        gate.hold.set()

        with patch("gaia.ui.server._index_document", gate):
            job_id = _start(client, folder)["job_id"]
            row = _library(client)["c.txt"]["id"]
            assert client.delete(f"/api/documents/{row}").status_code == 200
            gate.released.update({"a.txt", "b.txt"})
            job = _wait(client, job_id)

        assert _states(job) == {"a.txt": "done", "b.txt": "done", "c.txt": "cancelled"}
        assert "c.txt" not in gate.seen
        assert set(_library(client)) == {"a.txt", "b.txt"}

    def test_cancel_on_a_waiting_row_takes_it_out_of_the_folder(self, home, client):
        folder = home / "reports"
        _files(folder, ["a.txt", "b.txt"])
        gate = _Gate()
        gate.hold.set()

        with patch("gaia.ui.server._index_document", gate):
            job_id = _start(client, folder)["job_id"]
            _wait(client, job_id, lambda j: _states(j)["a.txt"] == "extracting")
            rows = {n: d["id"] for n, d in _library(client).items()}

            busy = client.post(f"/api/documents/{rows['a.txt']}/cancel")
            assert busy.status_code == 409
            assert busy.json()["detail"]["status"] == "folder_job_file_running"

            resp = client.post(f"/api/documents/{rows['b.txt']}/cancel")
            assert resp.status_code == 200
            assert resp.json() == {"cancelled": True, "id": rows["b.txt"]}
            gate.released.add("a.txt")
            job = _wait(client, job_id)

        assert _states(job) == {"a.txt": "done", "b.txt": "cancelled"}
        assert set(_library(client)) == {"a.txt"}
