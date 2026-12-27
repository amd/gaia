# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Only a settled, checked library upload can be prepared for an attached chat."""

import asyncio
import hashlib
import os
import queue
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest

from gaia.ui.database import ChatDatabase, default_db_path
from gaia.ui.models import DocumentUploadRequest
from gaia.ui.routers import documents


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("GAIA_DOCUMENT_ROOTS", str(tmp_path))
    with closing(ChatDatabase()) as db:
        yield db


@pytest.fixture
def indexed(monkeypatch):
    sources = []

    async def index(source, **_kwargs):
        sources.append((source, source.read_bytes()))
        return 3

    monkeypatch.setattr(
        documents, "_server_mod", lambda: SimpleNamespace(_index_document=index)
    )
    return sources


def _enable(db, agent_id="gaia", harness="gaiacpp", enabled=True):
    ready = []
    db.configure_document_preparation(
        agent_id=agent_id,
        harness=harness,
        capabilities={"document_preparation_v1": enabled},
        ready=ready.append,
    )
    return ready


async def _add(db, path, tasks=None):
    return await documents.upload_by_path(
        DocumentUploadRequest(filepath=str(path)),
        db,
        {} if tasks is None else tasks,
        {},
    )


def _read(view="native_document_grants_v1"):
    # The sidecar gets a different connection, no migrations and no write access.
    uri = default_db_path().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(f"SELECT * FROM {view}")]


def _sessions():
    return {row["session_id"] for row in _read("native_document_sessions_v1")}


def _assert_dormant(db):
    assert not db._conn.execute(
        "SELECT name FROM sqlite_master WHERE name LIKE 'native_document_%'"
    ).fetchall()
    assert not (default_db_path().parents[1] / "document-preparations").exists()


@pytest.mark.parametrize(
    "client",
    [
        None,
        ("custom", "gaiacpp", True),
        ("gaia", "gaiapy", True),
        ("gaia", "gaiacpp", False),
        ("gaia", "gaiacpp", "yes"),
    ],
)
@pytest.mark.asyncio
async def test_no_capability_keeps_the_ordinary_copy_and_schema(
    library, tmp_path, indexed, client
):
    if client:
        _enable(library, *client)
    path = tmp_path / "plain.md"
    path.write_bytes(b"ordinary")
    assert (await _add(library, path)).chunk_count == 3
    assert indexed[0][1] == b"ordinary"
    assert not indexed[0][0].exists()
    _assert_dormant(library)


@pytest.mark.asyncio
async def test_non_default_databases_and_non_documents_stay_local(
    library, tmp_path, indexed
):
    path = tmp_path / "plain.md"
    path.write_bytes(b"one")
    for name in (":memory:", str(tmp_path / "other.db")):
        with closing(ChatDatabase(name)) as db:
            ready = _enable(db)
            await _add(db, path)
            assert not ready
            _assert_dormant(db)
    image = tmp_path / "picture.png"
    image.write_bytes(b"two")
    ready = _enable(library)
    await _add(library, image)
    assert not ready
    _assert_dormant(library)


@pytest.mark.asyncio
async def test_one_checked_copy_and_exact_chat_selection(library, tmp_path, indexed):
    ready = _enable(library)
    path = tmp_path / "minutes.TXT"
    path.write_bytes(b"approved")
    doc = await _add(library, path)
    [(copy, data)] = indexed
    [grant] = ready
    [row] = _read()
    assert data == copy.read_bytes() == b"approved"
    assert copy.parent == default_db_path().parents[1] / "document-preparations"
    assert row["snapshot"] == copy.name
    assert copy.suffix == path.suffix
    assert row["filepath"] == str(path.resolve())
    assert row["file_hash"] == hashlib.sha256(data).hexdigest()
    assert row["document_id"] == grant.document_id == doc.id
    assert row["revision"] == grant.revision
    assert row["lease"] == grant.lease
    assert grant.lease not in repr(grant) + repr(doc) + repr(library.list_documents())
    assert not _sessions()
    first, second = (library.create_session()["id"] for _ in range(2))
    library.attach_document(first, doc.id)
    for overrides in (
        {"agent_type": "custom"},
        {"kind": "scheduled"},
        {"kind": "eval"},
        {"private": True},
    ):
        library.create_session(document_ids=[doc.id], **overrides)
    assert _sessions() == {first}
    library.attach_document(second, doc.id)
    assert _sessions() == {first, second}
    library.detach_document(first, doc.id)
    assert _sessions() == {second}
    library.set_session_environment(
        second, folders=[], withheld=[str(path)], internet_off=False
    )
    assert not _sessions()

    # A ready result can outlive the worker's file. A stale response cannot
    # release a different lease, and re-adding equal bytes never queues a copy.
    again = tmp_path / "same.txt"
    again.write_bytes(data)
    assert (await _add(library, again)).id == doc.id
    assert len(indexed) == len(ready) == 1
    library.document_preparations.source_closed(grant)
    assert not copy.exists()
    assert _read()[0]["snapshot"] is None
    library.delete_document(doc.id)
    assert not _read()
    assert path.read_bytes() == again.read_bytes() == data


@pytest.mark.parametrize(
    "change", ["delete", "retarget", "replace", "reindex", "retry"]
)
@pytest.mark.asyncio
async def test_a_second_connection_revokes_even_a_same_content_retry(
    library, tmp_path, indexed, change
):
    ready = _enable(library)
    path = tmp_path / "file.txt"
    path.write_bytes(b"before")
    doc = await _add(library, path)
    with closing(ChatDatabase()) as other:
        if change == "delete":
            other.delete_document(doc.id)
        elif change == "retarget":
            other.update_document_path(doc.id, str(tmp_path / "elsewhere.txt"))
            other.update_document_path(doc.id, str(path))
        elif change == "replace":
            other.add_document(
                path.name, str(path), "another", 6, 3, path.stat().st_mtime
            )
        elif change == "reindex":
            other.reindex_document(
                doc.id, _read()[0]["file_hash"], path.stat().st_mtime, 3, 6
            )
        else:
            other.update_document_status(doc.id, "indexing")
            other.update_document_status(doc.id, "complete", chunk_count=3)
    assert not _read()
    library.document_preparations.sweep()
    assert not indexed[0][0].exists()
    assert len(ready) == 1


@pytest.mark.asyncio
async def test_removed_and_replaced_while_reading_cannot_settle(
    library, tmp_path, monkeypatch
):
    ready = _enable(library)
    path = tmp_path / "file.txt"
    path.write_bytes(b"before")

    async def index(_source, **kwargs):
        assert not _read()
        with closing(ChatDatabase()) as other:
            other.update_document_status(
                kwargs["progress_key"], "indexing", chunk_count=0
            )
            other.update_document_status(kwargs["progress_key"], "cancelled")
        return 3

    monkeypatch.setattr(
        documents, "_server_mod", lambda: SimpleNamespace(_index_document=index)
    )
    doc = await _add(library, path)
    assert doc.indexing_status == "cancelled"
    assert not ready and not _read()
    assert not any((default_db_path().parents[1] / "document-preparations").iterdir())


@pytest.mark.asyncio
async def test_late_completion_and_lease_release_never_switch_to_a_new_revision(
    library, tmp_path, indexed
):
    from dataclasses import replace

    ready = _enable(library)
    path = tmp_path / "memo.txt"
    path.write_bytes(b"first")
    before = path.stat()
    first = await _add(library, path)
    path.write_bytes(b"other")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    second = await _add(library, path)
    assert first.id == second.id
    old, new = ready
    assert old.revision < new.revision and old.lease != new.lease
    manager = library.document_preparations
    manager.source_closed(old)
    manager.source_closed(replace(new, lease=old.lease))
    manager.source_closed(replace(new, revision=old.revision))
    manager.source_closed(replace(new, document_id="wrong"))
    assert _read()[0]["revision"] == new.revision
    assert indexed[1][0].read_bytes() == b"other"
    assert not indexed[0][0].exists()
    manager.cancel(old)
    assert _read()[0]["revision"] == new.revision
    manager.cancel(new)
    assert not _read() and not indexed[1][0].exists()


@pytest.mark.asyncio
async def test_capacity_covers_busy_and_in_progress_copies_from_both_apps(
    library, tmp_path, indexed, monkeypatch
):
    from gaia.ui import document_preparation as prep

    monkeypatch.setattr(prep, "_MAX_BYTES", 10)
    ready = _enable(library)
    paths = [tmp_path / f"doc-{i}.txt" for i in range(5)]
    for i, path in enumerate(paths):
        path.write_bytes(bytes([65 + i]) * 6)

    # A data copy on the first connection already occupies its full budget
    # while the two callers' Python tasks are racing.
    with closing(ChatDatabase()) as other:
        second = _enable(other)
        with paths[0].open("rb") as file:
            held = library.document_preparations.stage(
                file.fileno(),
                paths[0],
                os.fstat(file.fileno()),
                hashlib.sha256(paths[0].read_bytes()).hexdigest(),
            )
        assert held.path.exists()
        assert not _read()
        assert (await _add(other, paths[1])).chunk_count == 3
        assert not second and not indexed[-1][0].exists()
        held.finished()
        assert not held.path.exists()
        await _add(library, paths[2])
        assert len(ready) == 1

        # Revocation removes access immediately. Failed cleanup must still
        # count against capacity until the reader releases the file.
        with indexed[-1][0].open("rb") as reader:
            if os.name != "nt":
                import fcntl

                fcntl.flock(reader, fcntl.LOCK_SH)
            library.document_preparations.cancel(ready[0])
            assert not _read()
            assert await _add(other, paths[3])
            assert not second
            assert reader.read() == paths[2].read_bytes()
        await _add(other, paths[4])
        assert len(second) == 1
        assert not indexed[1][0].exists()


@pytest.mark.asyncio
async def test_expiry_and_disable_do_not_reap_another_issuer(
    library, tmp_path, indexed
):
    with closing(ChatDatabase()) as other:
        ready = _enable(library)
        second = _enable(other)
        for n, db in enumerate([library, other, library]):
            path = tmp_path / f"{n}.txt"
            path.write_bytes(bytes([65 + n]))
            await _add(db, path)
        assert len(_read()) == 3
        with library._conn:
            library._conn.execute(
                "UPDATE native_document_copies SET expires_at = 1 WHERE revision = ?",
                (ready[0].revision,),
            )
        assert {row["revision"] for row in _read()} == {
            ready[1].revision,
            second[0].revision,
        }
        _enable(library, enabled=False)
        assert [row["revision"] for row in _read()] == [second[0].revision]
        assert [copy.exists() for copy, _ in indexed] == [False, True, False]
    assert not _read() and not indexed[1][0].exists()


@pytest.mark.parametrize(
    "outcome",
    ["cancel-before-start", "cancel", "exception", "empty", "disable", "replace"],
)
@pytest.mark.asyncio
async def test_never_publish_a_disowned_or_unsuccessful_snapshot(
    library, tmp_path, monkeypatch, outcome
):
    ready = _enable(library)
    path = tmp_path / "file.txt"
    path.write_bytes(b"before")

    async def index(source, **_kwargs):
        assert not _read()
        if outcome == "cancel":
            raise asyncio.CancelledError()
        if outcome == "exception":
            raise RuntimeError("controlled failure")
        if outcome == "empty":
            return 0
        if outcome == "disable":
            _enable(library, enabled=False)
            assert source.read_bytes() == b"before"
        if outcome == "replace":
            original = path.stat()
            replacement = tmp_path / "next.txt"
            replacement.write_bytes(b"change")
            os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
            replacement.replace(path)
        assert outcome != "cancel-before-start"
        return 3

    monkeypatch.setattr(
        documents, "_server_mod", lambda: SimpleNamespace(_index_document=index)
    )
    if outcome == "cancel-before-start":

        class CancelImmediately(dict):
            def __setitem__(self, key, value):
                super().__setitem__(key, value)
                value.cancel()

        await _add(library, path, CancelImmediately())
    else:
        doc = await _add(library, path)
        if outcome == "disable":
            assert doc.indexing_status == "complete"
    assert not ready and not _read()
    assert not any((default_db_path().parents[1] / "document-preparations").iterdir())


@pytest.mark.asyncio
async def test_short_writes_and_changed_digest(library, tmp_path, indexed, monkeypatch):
    from fastapi import HTTPException

    ready = _enable(library)
    path = tmp_path / "essay.txt"
    path.write_bytes(b"short writes")
    write = os.write
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", lambda fd, data: write(fd, data[:2]))
        await _add(library, path)
    assert indexed[0][1] == path.read_bytes()
    assert len(ready) == 1

    def change_between_hash_and_copy(fd):
        data = path.read_bytes()
        path.write_bytes(b"other bytes!")
        return hashlib.sha256(data).hexdigest()

    path.write_bytes(b"edited file!")
    monkeypatch.setattr(
        documents, "compute_file_hash_from_fd", change_between_hash_and_copy
    )
    with pytest.raises(HTTPException) as changed:
        await _add(library, path)
    assert changed.value.status_code == 409
    assert len(ready) == len(indexed) == len(_read()) == 1
    assert list(indexed[0][0].parent.iterdir()) == [indexed[0][0]]


@pytest.mark.asyncio
async def test_reclamation_checks_the_recorded_file_identity(
    library, tmp_path, indexed
):
    ready = _enable(library)
    path = tmp_path / "book.txt"
    path.write_bytes(b"document")
    await _add(library, path)
    copy = indexed[0][0]
    copy.rename(tmp_path / "moved.txt")
    copy.write_bytes(b"unrelated file")
    library.document_preparations.source_closed(ready[0])
    assert copy.read_bytes() == b"unrelated file"
    assert _read()[0]["snapshot"] is None


@pytest.mark.asyncio
async def test_no_staging_for_limited_scopes_or_unsupported_files(
    library, tmp_path, indexed, monkeypatch
):
    from gaia.ui import document_preparation as prep

    ready = _enable(library)
    path = tmp_path / "scoped.txt"
    path.write_bytes(b"ordinary")
    with monkeypatch.context() as patch:
        patch.setenv("GAIA_ALLOWED_PATHS", str(tmp_path))
        await _add(library, path)
    for path in (
        tmp_path / "too-large.txt",
        default_db_path().parents[1] / "owned.txt",
    ):
        path.write_bytes(path.name.encode("ascii"))
        with monkeypatch.context() as patch:
            if path.name == "too-large.txt":
                patch.setattr(prep, "_MAX_BYTES", 2)
            await _add(library, path)
    assert not ready
    assert len(indexed) == 3
    _assert_dormant(library)


@pytest.mark.asyncio
async def test_a_new_app_reclaims_only_the_dead_owners_reservations(
    library, tmp_path, monkeypatch, indexed
):
    from gaia.ui import document_preparation as prep

    monkeypatch.setattr(prep, "_MAX_COPIES", 1)
    ready = _enable(library)
    path = tmp_path / "one.txt"
    path.write_bytes(b"one")
    with path.open("rb") as file:
        held = library.document_preparations.stage(
            file.fileno(),
            path,
            os.fstat(file.fileno()),
            hashlib.sha256(b"one").hexdigest(),
        )
    with closing(ChatDatabase()) as other:
        second = _enable(other)
        other.document_preparations.sweep()
        assert held.path.exists()
        await _add(other, path)
        assert not second and not ready
        # Represent a crashed uploader with a controlled process-owner check.
        with library._conn:
            library._conn.execute(
                "UPDATE native_document_copies SET owner = 'dead' WHERE revision = ?",
                (held.revision,),
            )
        monkeypatch.setattr(prep, "owner_is_gone", lambda owner: owner == "dead")
        other.document_preparations.sweep()
        assert not held.path.exists()
        path.write_bytes(b"two")
        await _add(other, path)
        [grant] = second
        library.document_preparations.cancel(grant)
        assert _read()[0]["revision"] == grant.revision
        assert indexed[-1][0].exists()


@pytest.mark.parametrize("queue_type", [asyncio.Queue, queue.Queue])
@pytest.mark.asyncio
async def test_full_local_queue_refuses_transfer_without_failing_python(
    library, tmp_path, indexed, caplog, queue_type
):
    pending = queue_type(1)
    pending.put_nowait("occupied")
    library.configure_document_preparation(
        agent_id="gaia",
        harness="gaiacpp",
        capabilities={"document_preparation_v1": True},
        ready=pending.put_nowait,
    )
    path = tmp_path / "book.txt"
    path.write_bytes(b"document")
    doc = await _add(library, path)
    assert doc.indexing_status == "complete" and doc.chunk_count == 3
    assert not _read() and not indexed[0][0].exists()
    assert "Could not queue native document preparation" in caplog.text
    assert indexed[0][0].name not in caplog.text


@pytest.mark.asyncio
async def test_failed_row_creation_releases_the_reservation(
    library, tmp_path, monkeypatch
):
    def fail(**_kwargs):
        raise sqlite3.OperationalError("controlled database error")

    monkeypatch.setattr(library, "add_document", fail)
    ready = _enable(library)
    path = tmp_path / "book.txt"
    path.write_bytes(b"document")
    with pytest.raises(sqlite3.OperationalError, match="controlled"):
        await _add(library, path)
    assert not ready and not _read()
    assert not any((default_db_path().parents[1] / "document-preparations").iterdir())


@pytest.mark.asyncio
async def test_failed_duplicate_with_a_different_library_path_cannot_mint_a_grant(
    library, tmp_path, indexed
):
    ready = _enable(library)
    original = tmp_path / "original.txt"
    original.write_bytes(b"text")
    doc = library.add_document(
        original.name,
        str(original),
        hashlib.sha256(b"text").hexdigest(),
        file_size=4,
        file_mtime=original.stat().st_mtime,
    )
    library.update_document_status(doc["id"], "failed")
    other = tmp_path / "other.txt"
    other.write_bytes(b"text")
    await _add(library, other)
    assert library.get_document(doc["id"])["filepath"] == str(original)
    assert not ready and not _read()
    assert not indexed[0][0].exists()


@pytest.mark.asyncio
async def test_worker_files_keep_the_existing_upload_path(
    library, tmp_path, indexed, monkeypatch
):
    from gaia.rag import extraction_worker

    monkeypatch.setattr(extraction_worker, "OFFLOAD_MIN_BYTES", 1)
    ready = _enable(library)
    path = tmp_path / "external.xlsx"
    path.write_bytes(b"worker fixture")
    await _add(library, path)
    assert not ready and not indexed[0][0].exists()
    _assert_dormant(library)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_reader_and_app_logs_use_the_document_name(
    library, tmp_path, monkeypatch, caplog, fail
):
    import logging

    from gaia.agents import registry
    from gaia.rag import sdk
    from gaia.ui import _chat_helpers

    seen = []

    class Reader:
        def __init__(self, config):
            self.allowed = config.allowed_paths
            self.log = logging.getLogger("preparation-reader")

        def index_document(self, file_path, **_kwargs):
            assert self.allowed == [file_path]
            seen.append(file_path)
            self.log.warning("Reading %s", file_path)
            if fail:
                try:
                    raise RuntimeError(f"Missing pages in {file_path}")
                except RuntimeError:
                    self.log.exception("Could not read %s", file_path)
                    raise
            return {"success": True, "num_chunks": 2, "path": file_path}

    monkeypatch.setattr(registry, "machine_embedding_model", lambda: "unused")
    monkeypatch.setattr(sdk, "RAGSDK", Reader)
    monkeypatch.setattr(documents, "_server_mod", lambda: _chat_helpers)
    ready = _enable(library)
    path = tmp_path / "reader.txt"
    path.write_bytes(b"notes")
    with caplog.at_level(logging.INFO):
        doc = await _add(library, path)
    [physical] = seen
    assert bool(ready) == (not fail)
    assert "Reading reader.txt" in caplog.text
    if fail:
        assert "Missing pages in reader.txt" in doc.last_error
    assert os.path.basename(physical) not in caplog.text + repr(doc)


@pytest.mark.asyncio
async def test_unavailable_storage_leaves_the_original_upload_usable(
    library, tmp_path, indexed
):
    ready = _enable(library)
    root = default_db_path().parents[1] / "document-preparations"
    root.write_bytes(b"keep me")
    path = tmp_path / "notes.md"
    path.write_bytes(b"notes")
    assert (await _add(library, path)).chunk_count == 3
    assert root.read_bytes() == b"keep me"
    assert not ready and not indexed[0][0].exists()
    assert not library._conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'native_document_copies'"
    ).fetchone()


@pytest.mark.asyncio
async def test_real_text_reader_can_use_the_private_copy(
    library, tmp_path, monkeypatch, caplog
):
    """Exercise the actual RAG reader, path validator and chunker without a model."""
    import logging

    import numpy as np

    from gaia.agents import registry
    from gaia.rag import sdk
    from gaia.ui import _chat_helpers

    embedded = []

    def encode(_self, texts, **_kwargs):
        embedded.extend(texts)
        return np.ones((len(texts), 8), dtype="float32")

    monkeypatch.setattr(registry, "machine_embedding_model", lambda: "unused")
    monkeypatch.setattr(sdk, "AgentSDK", lambda _config: None)
    monkeypatch.setattr(sdk.RAGSDK, "_load_embedder", lambda _self: None)
    monkeypatch.setattr(sdk.RAGSDK, "_encode_texts", encode)
    monkeypatch.setattr(documents, "_server_mod", lambda: _chat_helpers)
    monkeypatch.setattr(documents, "_QUICK_INDEX_S", 20)
    ready = _enable(library)
    path = tmp_path / "tally.txt"
    path.write_bytes(b"The controlled station reported 781 litres.")
    with caplog.at_level(logging.INFO):
        doc = await _add(library, path)
    assert doc.indexing_status == "complete", doc.last_error
    assert doc.chunk_count > 0 and len(ready) == 1
    assert "781 litres" in " ".join(embedded)
    assert _read()[0]["filepath"] == str(path.resolve())
    assert _read()[0]["snapshot"] not in caplog.text


@pytest.mark.asyncio
async def test_first_chat_receipt_keeps_the_checked_copy_for_a_second_chat(
    library, tmp_path, indexed, monkeypatch
):
    from gaia.ui.agent_documents import add_indexed_documents

    ready = _enable(library)
    path = tmp_path / "tally.txt"
    path.write_bytes(b"controlled tally")
    doc = await _add(library, path)
    first, second = (
        library.create_session(document_ids=[doc.id])["id"] for _ in range(2)
    )
    # Native and Python can report different, positive chunk counts for one file.
    receipt = add_indexed_documents(library, first, [(str(path), 7)])
    assert receipt.documents[0]["id"] == doc.id
    assert len(ready) == 1 and _sessions() == {first, second}
    assert indexed[0][0].exists()

    # An explicit re-read, even with a frozen clock and identical metadata,
    # really is a new attempt. It never renews the old grant.
    row = library.get_document(doc.id)
    monkeypatch.setattr(library, "_now", lambda: row["indexed_at"])
    library.reindex_document(
        doc.id,
        row["file_hash"],
        row["file_mtime"],
        row["chunk_count"],
        row["file_size"],
    )
    assert not _read()


@pytest.mark.parametrize("receipt", [False, True])
@pytest.mark.parametrize("alias", [False, True])
@pytest.mark.asyncio
async def test_additive_attachments_keep_the_pending_task_and_published_grant(
    library, tmp_path, monkeypatch, receipt, alias
):
    from gaia.ui.agent_documents import add_chat_uploads, add_indexed_documents

    ready = _enable(library)
    source = tmp_path / "original.txt"
    source.write_bytes(b"same bytes")
    selected = source
    if alias:
        selected = tmp_path / "also.txt"
        selected.write_bytes(source.read_bytes())
        older = source.stat().st_mtime - 90
        os.utime(selected, (older, older))

    def attach():
        with closing(ChatDatabase()) as other:
            sid = other.create_session()["id"]
            if receipt:
                add_indexed_documents(other, sid, [(str(selected), 7)])
            else:
                add_chat_uploads(other, sid, [str(selected)])
            return sid

    chats = []

    async def index(_source, **_kwargs):
        chats.append(attach())
        assert not _read()
        return 3

    monkeypatch.setattr(
        documents, "_server_mod", lambda: SimpleNamespace(_index_document=index)
    )
    doc = await _add(library, source)
    assert (doc.indexing_status, doc.chunk_count) == ("complete", 3)
    chats.append(attach())
    row = library.get_document(doc.id)
    assert row["filepath"] == str(source.resolve())
    assert row["file_mtime"] == source.stat().st_mtime
    assert _sessions() == set(chats)
    assert len(ready) == 1


@pytest.mark.parametrize("later", ["cancel", "reindex", "metadata"])
@pytest.mark.asyncio
async def test_pending_ownership_is_separate_from_native_eligibility(
    library, tmp_path, monkeypatch, later
):
    ready = _enable(library)
    source = tmp_path / "source.txt"
    source.write_bytes(b"same bytes")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    mtime = source.stat().st_mtime
    row = library.add_document(source.name, str(source), digest, 10, 0, mtime)
    library.update_document_status(row["id"], "failed")
    # A retry via a second name owns the Python task but cannot publish a
    # native copy for a different logical file.
    retry = tmp_path / "alias.txt"
    retry.write_bytes(source.read_bytes())

    async def index(_source, **_kwargs):
        with closing(ChatDatabase()) as other:
            if later == "cancel":
                other.update_document_status(row["id"], "indexing", chunk_count=0)
                other.update_document_status(row["id"], "cancelled")
            elif later == "reindex":
                monkeypatch.setattr(other, "_now", lambda: row["indexed_at"])
                other.reindex_document(row["id"], digest, mtime, 7, 10)
            else:
                other.update_document_mtime(row["id"], mtime + 60)
        return 3

    monkeypatch.setattr(
        documents, "_server_mod", lambda: SimpleNamespace(_index_document=index)
    )
    doc = await _add(library, source if later == "metadata" else retry)
    if later == "cancel":
        assert doc.indexing_status == "cancelled"
    else:
        assert doc.indexing_status == "complete"
        assert doc.chunk_count == (7 if later == "reindex" else 3)
    assert not ready and not _read()


@pytest.mark.asyncio
async def test_second_app_folder_scan_ignores_only_the_private_subtree(
    library, tmp_path, indexed
):
    ready = _enable(library)
    source = tmp_path / "source.txt"
    source.write_bytes(b"one")
    await _add(library, source)
    [(copy, _)] = indexed
    ordinary = tmp_path / "document-preparations" / "notes.txt"
    ordinary.parent.mkdir()
    ordinary.write_bytes(b"two")
    with closing(ChatDatabase()) as other:
        jobs = documents.IndexJobs()
        with pytest.raises(documents.HTTPException) as file_denied:
            await _add(other, copy)
        assert file_denied.value.status_code == 403
        with pytest.raises(documents.HTTPException) as folder_denied:
            await documents.index_folder(
                documents.IndexFolderRequest(folder_path=str(copy.parent)), other, jobs
            )
        assert folder_denied.value.status_code == 403
        result = await documents.index_folder(
            documents.IndexFolderRequest(folder_path=str(tmp_path), recursive=True),
            other,
            jobs,
        )
        await asyncio.gather(*(job.task for job in jobs.running()))
    assert {item["file"] for item in result["files"]} == {
        "source.txt",
        "document-preparations/notes.txt",
    }
    assert copy.name not in repr(result) + repr(library.list_documents())
    assert len(ready) == 1 and len(indexed) == 3


@pytest.mark.parametrize("same_bytes", [False, True])
@pytest.mark.asyncio
async def test_replacement_before_background_start_keeps_the_new_owner(
    library, tmp_path, indexed, monkeypatch, same_bytes
):
    ready = _enable(library)
    path = tmp_path / "source.txt"
    path.write_bytes(b"first")
    register = library.add_document
    tasks = {}
    current = asyncio.get_running_loop().create_future()

    def replace(**fields):
        doc = register(**fields)
        if not same_bytes:
            path.write_bytes(b"other")
        with closing(ChatDatabase()) as other:
            monkeypatch.setattr(other, "_now", lambda: doc["indexed_at"])
            other.reindex_document(
                doc["id"],
                hashlib.sha256(path.read_bytes()).hexdigest(),
                path.stat().st_mtime,
                7,
                5,
            )
        tasks[doc["id"]] = current
        return doc

    monkeypatch.setattr(library, "add_document", replace)
    with pytest.raises(documents.HTTPException) as conflict:
        await _add(library, path, tasks)
    assert conflict.value.status_code == 409
    assert not current.cancelled()
    [doc_id] = tasks
    row = library.get_document(doc_id)
    assert (row["indexing_status"], row["chunk_count"]) == ("complete", 7)
    assert not indexed and not ready and not _read("native_document_copies")


def test_plain_attachment_serializes_with_another_apps_settlement(library, tmp_path):
    # A second app need not support preparation. Between its lookup and
    # update, the first app must not be able to settle and lose that result.
    path = tmp_path / "library.txt"
    path.write_bytes(b"shared")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    fields = (path.name, str(path), digest, 6)
    doc_id = library.add_document(*fields)["id"]
    library.update_document_status(doc_id, "indexing")
    locked = []
    library._conn.execute("PRAGMA busy_timeout = 0")

    def settle(statement):
        if statement.lstrip().startswith("UPDATE documents"):
            try:
                library.update_document_status(doc_id, "complete", chunk_count=7)
            except sqlite3.OperationalError as exc:
                locked.append(str(exc))

    with closing(ChatDatabase()) as other:
        other._conn.set_trace_callback(settle)
        assert other.add_document(*fields)["id"] == doc_id
        other._conn.set_trace_callback(None)
        assert len(locked) == 1 and "locked" in locked[0]
        assert library.update_document_status(doc_id, "complete", chunk_count=7)
        row = other.add_document(*fields)
        assert (row["indexing_status"], row["chunk_count"]) == ("complete", 7)
        _assert_dormant(other)
