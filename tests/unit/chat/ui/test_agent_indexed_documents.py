# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A document the agent indexes on request lands in the library and the chat.

"Add X to my documents" ran ``index_document`` in the agent (a sidecar), but
the Agent UI's Document library stayed empty and a new chat found nothing.
"""

import asyncio
import json
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools import rag_tools
from gaia.agents.tools.rag_tools import RAGToolsMixin
from gaia.ui._chat_helpers import _add_indexed_documents_to_library, _done_event
from gaia.ui.agent_documents import add_indexed_documents, not_yet_indexed
from gaia.ui.database import ChatDatabase
from gaia.ui.routers import documents
from gaia.ui.sidecar.relay import _dispatch_one
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator
from gaia.ui.turn_summary import TurnLedger
from gaia.ui.utils import message_to_response


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A user home as the only document root, with GAIA's own folder outside it."""
    user_home = tmp_path / "home"
    user_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    monkeypatch.delenv("GAIA_DOCUMENT_ROOTS", raising=False)
    return user_home


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


class _RagHost(RAGToolsMixin):
    def __init__(self, rag):
        self.rag = rag
        self.indexed_files = set()
        self.current_session = None
        self.max_chunks = 5
        self.rebuild_system_prompt = MagicMock()


def _index_with_tool(path: Path) -> dict:
    rag = MagicMock()
    rag.index_document.return_value = {
        "success": True,
        "file_name": path.name,
        "num_chunks": 3,
    }
    _RagHost(rag).register_rag_tools()
    return _TOOL_REGISTRY["index_document"]["function"](file_path=str(path))


def _relayed_ledger(tool: str, args: dict, result: dict) -> TurnLedger:
    """The UI's ledger after *result* crossed the sidecar relay."""
    sidecar = SSEOutputHandler()
    sidecar.print_tool_usage(tool)
    sidecar.pretty_print_json(args, "Arguments")
    sidecar.pretty_print_json(result, "Result")
    return _relay(sidecar).turn_ledger


def _relay(sidecar):
    translator = CanonicalTranslator(run_id=None, agent_id="gaia")
    wire = []
    while not sidecar.event_queue.empty():
        event = sidecar.event_queue.get_nowait()
        if event is not None:
            wire.extend(translator.translate(event))
    ui = SSEOutputHandler()
    for event in wire:
        _dispatch_one(ui, json.loads(json.dumps(event)))
    return ui


def test_index_document_names_the_file_it_indexed(home):
    doc = home / "plant_manual.md"
    doc.write_text("Backup generator code: BG-7731", encoding="utf-8")

    result = _index_with_tool(doc)

    assert result["status"] == "success"
    assert Path(result["file_path"]) == doc.resolve()
    assert result["num_chunks"] == 3


def test_a_relayed_index_reaches_the_ui_with_its_path_and_chunks(home):
    doc = home / "plant_manual.md"
    doc.write_text("Backup generator code: BG-7731", encoding="utf-8")
    result = _index_with_tool(doc)

    ledger = _relayed_ledger("index_document", {"file_path": str(doc)}, result)

    assert ledger.indexed_documents() == [(result["file_path"], 3)]


def test_native_index_result_reaches_the_library_on_the_same_turn(home, db):
    path = home / "large.md"
    path.write_text("Backup generator code: BG-7731", encoding="utf-8")
    handler = SSEOutputHandler()
    _dispatch_one(
        handler,
        {"type": "tool_call", "tool": "index_document", "args": {"path": str(path)}},
    )
    _dispatch_one(
        handler,
        {
            "type": "tool_result",
            "tool": "index_document",
            "data": {
                "status": "success",
                "indexed": [{"file": str(path), "chunks": 19566}],
                "chunks": 19566,
            },
        },
    )
    sid = db.create_session()["id"]
    added, notices = asyncio.run(_add_indexed_documents_to_library(db, sid, handler))
    assert not notices
    assert [doc["chunk_count"] for doc in added] == [19566]
    assert [doc["filename"] for doc in db.get_session_documents(sid)] == ["large.md"]


def test_failed_or_unfinished_indexing_is_not_recorded(home):
    ledger = TurnLedger()
    for data, success in (
        ({"status": "error", "file_path": str(home / "a.md")}, False),
        ({"status": "in_progress", "file_name": "b.pdf"}, True),
    ):
        ledger.tool_started("index_document")
        ledger.tool_args({"file_path": "x"})
        ledger.tool_result(data, success)

    assert ledger.indexed_documents() == []
    assert ledger.summary(location=None)["outputs"] == []


class _IndexAgent(Agent, RAGToolsMixin):
    def _register_tools(self):
        self.register_rag_tools()

    def _process_query_impl(self, *args):
        return {"result": "ok"}


@pytest.fixture
def background_index(home, monkeypatch):
    doc = home / "big.md"
    doc.write_text("Backup generator code: BG-7731", encoding="utf-8")
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _IndexAgent(skip_lemonade=True, output_handler=SSEOutputHandler())
    agent.working_directory = str(home)
    agent.indexed_files = set()
    agent.rebuild_system_prompt = MagicMock()
    agent.rag = MagicMock()
    release = threading.Event()

    def index(path, **kwargs):
        assert release.wait(10)
        return agent.rag.result

    agent.rag.index_document.side_effect = index
    agent.rag.result = {"success": True, "num_chunks": 19566}
    agent.rag.is_current.return_value = True
    monkeypatch.setattr(rag_tools, "INDEX_FOREGROUND_BUDGET_S", 0)
    result = _TOOL_REGISTRY["index_document"]["function"](file_path=doc.name)
    assert result["status"] == "in_progress", result
    (job,) = rag_tools._INDEX_JOBS[agent.rag].values()
    try:
        yield agent, job, release
    finally:
        release.set()
        assert job.done.wait(10)


def _next_turn(agent, relayed):
    agent.console = SSEOutputHandler()
    agent.process_query("What is the generator code?")
    return _relay(agent.console) if relayed else agent.console


@pytest.mark.parametrize("relayed", [True, False], ids=["sidecar", "in-process"])
def test_finished_background_index_reaches_the_library_once(
    background_index, db, relayed
):
    agent, job, release = background_index
    sid = db.create_session()["id"]
    other = db.create_session()["id"]
    app = FastAPI()
    app.state.db = db
    app.state.indexing_tasks = {}
    app.include_router(documents.router)
    client = TestClient(app)

    def finish_turn():
        handler = _next_turn(agent, relayed)
        return asyncio.run(_add_indexed_documents_to_library(db, sid, handler))

    assert finish_turn() == ([], [])
    assert client.get("/api/documents").json()["documents"] == []
    release.set()
    assert job.done.wait(10)

    added, notices = finish_turn()
    [doc] = client.get("/api/documents").json()["documents"]
    assert doc["filename"] == "big.md"
    assert doc["chunk_count"] == 19566
    assert added == [doc]
    assert not notices
    assert [d["id"] for d in db.get_session_documents(sid)] == [doc["id"]]
    assert db.get_session_documents(other) == []
    assert client.delete(f"/api/documents/{doc['id']}").json() == {"deleted": True}
    assert finish_turn() == ([], [])
    assert not db.list_documents()
    agent.rag.index_document.assert_called_once()


@pytest.mark.parametrize("failed", [False, True], ids=["no-longer-current", "failed"])
def test_background_index_must_be_searchable_to_reach_the_library(
    background_index, failed
):
    agent, job, release = background_index
    if failed:
        agent.rag.result = {"success": False, "error": "no text"}
    else:
        agent.rag.is_current.return_value = False
    release.set()
    assert job.done.wait(10)
    handler = _next_turn(agent, relayed=True)
    assert handler.turn_ledger.indexed_documents() == []
    assert handler.turn_ledger.summary(location=None)["outputs"] == []


def test_retry_before_the_next_turn_consumes_the_pending_index(background_index):
    agent, job, release = background_index
    release.set()
    assert job.done.wait(10)
    result = _TOOL_REGISTRY["index_document"]["function"](file_path="big.md")
    assert result["already_indexed"]
    assert _next_turn(agent, relayed=True).turn_ledger.indexed_documents() == []
    agent.rag.index_document.assert_called_once()


def test_retry_on_the_completion_turn_keeps_the_chunk_count(background_index):
    agent, job, release = background_index
    release.set()
    assert job.done.wait(10)
    handler = _next_turn(agent, relayed=False)
    handler.print_tool_usage("index_document")
    handler.pretty_print_json({"file_path": "big.md"}, "Arguments")
    retry = _TOOL_REGISTRY["index_document"]["function"](file_path="big.md")
    assert retry["already_indexed"]
    handler.pretty_print_json(retry, "Result")
    assert _relay(handler).turn_ledger.indexed_documents() == [(job.path, 19566)]


def test_an_indexed_file_is_in_the_library_and_attached_to_the_chat(home, db):
    doc = home / "plant_manual.md"
    doc.write_text("Backup generator code: BG-7731", encoding="utf-8")
    session = db.create_session()

    added = add_indexed_documents(db, session["id"], [(str(doc), 3)])

    assert added.notices == []
    [library_doc] = db.list_documents()
    assert Path(library_doc["filepath"]) == doc.resolve()
    assert library_doc["chunk_count"] == 3
    assert [d["id"] for d in db.get_session_documents(session["id"])] == [
        library_doc["id"]
    ]
    assert added.documents[0]["sessions_using"] == 1


def test_indexing_the_same_file_twice_keeps_one_library_entry(home, db):
    doc = home / "plant_manual.md"
    doc.write_text("Backup generator code: BG-7731", encoding="utf-8")
    first, second = db.create_session(), db.create_session()

    add_indexed_documents(db, first["id"], [(str(doc), 3)])
    add_indexed_documents(db, second["id"], [(str(doc), 3)])

    [library_doc] = db.list_documents()
    assert library_doc["sessions_using"] == 2


def test_a_file_outside_the_library_folders_goes_in_as_a_copy(tmp_path, home, db):
    outside = tmp_path / "gtest" / "plant_manual.md"
    outside.parent.mkdir()
    outside.write_text("Backup generator code: BG-7731", encoding="utf-8")
    session = db.create_session()

    added = add_indexed_documents(db, session["id"], [(str(outside), 3)])

    [library_doc] = db.list_documents()
    copy = Path(library_doc["filepath"])
    assert copy != outside.resolve()
    assert copy.read_text(encoding="utf-8") == "Backup generator code: BG-7731"
    assert library_doc["filename"] == "plant_manual.md"
    assert db.get_session_documents(session["id"])[0]["id"] == library_doc["id"]
    [notice] = added.notices
    assert "copy" in notice and str(outside.resolve()) in notice


def _outside(tmp_path: Path, text: str = "Backup generator code: BG-7731") -> Path:
    outside = tmp_path / "gtest" / "plant_manual.md"
    outside.parent.mkdir(exist_ok=True)
    outside.write_text(text, encoding="utf-8")
    return outside


def test_reindexing_a_copied_file_does_not_repeat_the_copy_notice(tmp_path, home, db):
    outside = _outside(tmp_path)
    session = db.create_session()

    first = add_indexed_documents(db, session["id"], [(str(outside), 3)])
    again = add_indexed_documents(db, session["id"], [(str(outside), 3)])

    assert len(first.notices) == 1
    assert again.notices == []
    assert len(db.list_documents()) == 1
    assert [d["id"] for d in again.documents] == [d["id"] for d in first.documents]


def test_a_content_match_elsewhere_is_named_instead_of_copied(tmp_path, home, db):
    inside = home / "Documents" / "b2" / "plant_manual.md"
    inside.parent.mkdir(parents=True)
    inside.write_text("Backup generator code: BG-7731", encoding="utf-8")
    outside = _outside(tmp_path)
    session = db.create_session()
    add_indexed_documents(db, session["id"], [(str(inside), 3)])

    added = add_indexed_documents(db, session["id"], [(str(outside), 3)])

    [library_doc] = db.list_documents()
    assert Path(library_doc["filepath"]) == inside.resolve()
    [notice] = added.notices
    assert "same content" in notice and "plant_manual.md" in notice
    assert str(inside.parent) not in notice
    assert "copy" not in notice


def test_two_library_files_with_the_same_content_are_named(home, db):
    first = home / "b2" / "harbor.md"
    first.parent.mkdir()
    first.write_text("Passphrase: tidewater", encoding="utf-8")
    second = home / "harbor.md"
    second.write_text("Passphrase: tidewater", encoding="utf-8")
    session = db.create_session()
    add_indexed_documents(db, session["id"], [(str(first), 3)])

    added = add_indexed_documents(db, session["id"], [(str(second), 3)])

    [notice] = added.notices
    assert "harbor.md" in notice and "same content" in notice
    assert str(first.parent) not in notice


def test_the_library_copy_of_an_indexed_file_is_not_indexed_again(tmp_path, home, db):
    """The agent indexed the original; next turn the chat lists the copy too."""
    outside = _outside(tmp_path)
    session = db.create_session()
    add_indexed_documents(db, session["id"], [(str(outside), 3)])
    copy = db.get_session_documents(session["id"])[0]["filepath"]
    other = home / "other.md"
    other.write_text("Something else", encoding="utf-8")

    assert not_yet_indexed([copy, str(other)], {str(outside)}) == [str(other)]


def test_a_changed_or_unreadable_file_is_still_indexed(tmp_path, home):
    outside = _outside(tmp_path)
    edited = home / "plant_manual.md"
    edited.write_text("Backup generator code: BG-9000", encoding="utf-8")
    missing = str(home / "gone.md")

    assert not_yet_indexed([str(edited), missing], {str(outside)}) == [
        str(edited),
        missing,
    ]
    assert not_yet_indexed([str(outside)], {str(outside)}) == []


def test_a_file_the_library_cannot_hold_is_named_with_the_reason(home, db):
    script = home / "run.exe"
    script.write_bytes(b"MZ")
    session = db.create_session()

    added = add_indexed_documents(db, session["id"], [(str(script), 1)])

    assert db.list_documents() == []
    [notice] = added.notices
    assert "run.exe" in notice and "couldn't be added to your documents" in notice
    assert ".exe" in notice


def test_deletion_during_insert_does_not_retain_the_result(home, db, monkeypatch):
    path = home / "deleted.md"
    path.write_text("a document", encoding="utf-8")
    sid = db.create_session()["id"]
    monkeypatch.setattr(db, "add_document", lambda **kwargs: None)
    attach = MagicMock()
    monkeypatch.setattr(db, "attach_document", attach)
    added = add_indexed_documents(db, sid, [(str(path), 1)])
    attach.assert_not_called()
    assert not added.documents and not added.unlisted


def test_failed_attachment_is_not_reported_as_success(home, db, monkeypatch):
    path = home / "unattached.md"
    path.write_text("an unattached note", encoding="utf-8")
    sid = db.create_session()["id"]
    monkeypatch.setattr(db, "attach_document", lambda *_: False)
    added = add_indexed_documents(db, sid, [(str(path), 1)])
    assert not added.documents and not db.get_session_documents(sid)
    assert added.unlisted == [str(path)]
    assert "couldn't be attached" in added.notices[0]


@pytest.mark.parametrize("attached", [True, False])
def test_removal_during_attachment_still_retires_the_result(
    home, db, monkeypatch, attached
):
    path = home / "removed.md"
    path.write_text("the removed note", encoding="utf-8")
    sid = db.create_session()["id"]
    attach = db.attach_document

    def remove_while_attaching(session_id, doc_id):
        if attached:
            assert attach(session_id, doc_id)
        assert db.delete_document(doc_id)
        return attached

    monkeypatch.setattr(db, "attach_document", remove_while_attaching)
    added = add_indexed_documents(db, sid, [(str(path), 1)])
    assert not added.documents and not db.get_session_documents(sid)
    assert not added.unlisted


def test_only_unlisted_sources_are_reported_to_the_retained_agent(tmp_path, home, db):
    accepted = home / "notes.md"
    accepted.write_text("a note", encoding="utf-8")
    rejected = home / "README"
    rejected.write_text("some instructions", encoding="utf-8")
    copied = _outside(tmp_path)
    handler = SSEOutputHandler()
    handler.report_unlisted_documents = MagicMock()
    _dispatch_one(
        handler,
        {"type": "tool_call", "tool": "index_document", "args": {"path": str(home)}},
    )
    _dispatch_one(
        handler,
        {
            "type": "tool_result",
            "tool": "index_document",
            "data": {
                "status": "success",
                "indexed": [
                    {"file": str(p), "chunks": 1} for p in (accepted, rejected, copied)
                ],
            },
        },
    )
    sid = db.create_session()["id"]
    rows, notices = asyncio.run(_add_indexed_documents_to_library(db, sid, handler))
    assert {doc["filename"] for doc in rows} == {"notes.md", "plant_manual.md"}
    assert any("README" in note for note in notices)
    handler.report_unlisted_documents.assert_called_once_with([str(rejected)])


def test_unlisted_feedback_timeout_keeps_the_notice_and_reply(home, db):
    from requests.exceptions import Timeout

    from gaia.ui.sidecar.proxy import SidecarProxy

    path = home / "README"
    path.write_text("instructions", encoding="utf-8")
    handler = SSEOutputHandler()
    handler.turn_ledger.indexed_documents = MagicMock(return_value=[(str(path), 1)])
    sid = db.create_session()["id"]
    session = MagicMock()
    session.get.side_effect = Timeout("slow version check")
    proxy = SidecarProxy("http://localhost", agent_id="gaia", session=session)
    handler.report_unlisted_documents = lambda files: proxy.report_unlisted_documents(
        sid, "run", files
    )
    rows, notices = asyncio.run(_add_indexed_documents_to_library(db, sid, handler))
    assert rows == []
    assert session.get.call_args.kwargs["timeout"] == 3.0
    session.post.assert_not_called()
    assert "README" in notices[0]
    assert "index them again" in notices[-1]
    done = _done_event(1, "I read it.", False, library_notices=notices)
    assert done["content"] == "I read it."
    assert done["library_notices"] == notices


def test_library_notices_travel_on_done_events_and_persisted_messages(home, db):
    session = db.create_session()
    notices = [
        "run.exe couldn't be added to your documents (.exe files are not supported)."
    ]
    msg_id = db.add_message(
        session["id"],
        "assistant",
        "I indexed the remaining files.",
        library_notices=notices,
    )

    [saved] = db.get_messages(session["id"])
    assert saved["library_notices"] == notices
    assert (
        _done_event(1, "ok", False, library_notices=notices)["library_notices"]
        == notices
    )
    assert message_to_response(saved).library_notices == notices
    assert msg_id == saved["id"]


def test_the_turn_hands_the_chat_its_new_documents(home, db):
    doc = home / "plant_manual.md"
    doc.write_text("Backup generator code: BG-7731", encoding="utf-8")
    result = _index_with_tool(doc)
    handler = MagicMock()
    handler.turn_ledger = _relayed_ledger(
        "index_document", {"file_path": str(doc)}, result
    )
    session = db.create_session()

    documents, notices = asyncio.run(
        _add_indexed_documents_to_library(db, session["id"], handler)
    )

    assert notices == []
    assert [d["filename"] for d in documents] == ["plant_manual.md"]
    done = _done_event(1, "BG-7731", False, documents_added=documents)
    assert json.loads(json.dumps(done))["documents_added"] == documents


def test_a_turn_that_indexed_nothing_adds_nothing(db):
    handler = MagicMock()
    handler.turn_ledger = TurnLedger()

    assert asyncio.run(_add_indexed_documents_to_library(db, "s", handler)) == (
        [],
        [],
    )
    assert "documents_added" not in _done_event(1, "ok", False)


def test_a_failed_copy_leaves_no_placeholder_that_forces_an_id_prefix(
    tmp_path, home, db, monkeypatch
):
    outside = _outside(tmp_path)
    session = db.create_session()

    def _boom(src, dst):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr("gaia.ui.agent_documents.shutil.copyfile", _boom)
        added = add_indexed_documents(db, session["id"], [(str(outside), 3)])

    assert added.notices
    assert added.unlisted == [str(outside)]
    assert db.list_documents() == []
    add_indexed_documents(db, session["id"], [(str(outside), 3)])
    [library_doc] = db.list_documents()
    assert Path(library_doc["filepath"]).name == "plant_manual.md"


def test_the_same_content_note_names_files_without_paths_and_isolates_them(
    tmp_path, home, db
):
    from gaia.upload_names import place_copy

    uploads = tmp_path / "gaia-home" / "chat" / "uploads"
    uploads.mkdir(parents=True)
    arabic = "2026 \u062a\u0642\u0631\u064a\u0631 \u0627\u0644\u0645\u0628\u064a\u0639\u0627\u062a"
    long_stem = (
        "Quarterly planning review meeting notes for the Alder project final version v7"
    )
    library_file = home / "Documents" / "notes.txt"
    library_file.parent.mkdir()
    library_file.write_text("Budget approved", encoding="utf-8")
    first = place_copy(uploads, arabic, ".txt", b"Budget approved")
    second = place_copy(
        uploads,
        long_stem + " reviewed by finance and legal",
        ".txt",
        b"Budget approved",
    )
    session = db.create_session()
    add_indexed_documents(db, session["id"], [(str(library_file), 3)])

    added = add_indexed_documents(
        db, session["id"], [(str(first), 3), (str(second), 3)]
    )

    arabic_note, long_note = added.notices
    assert (
        f"Your file \u2068{arabic}.txt\u2069 has the same content as \u2068notes.txt\u2069"
        in arabic_note
    )
    assert f"\u2068{long_stem} reviewed by finance and\u2026.txt\u2069" in long_note
    assert str(tmp_path) not in arabic_note + long_note


def test_a_reattached_file_with_new_content_keeps_the_name_the_user_gave(
    tmp_path, home, db
):
    from gaia.ui.agent_documents import add_chat_uploads
    from gaia.upload_names import place_copy

    uploads = tmp_path / "gaia-home" / "chat" / "uploads"
    uploads.mkdir(parents=True)
    first = place_copy(uploads, "notes", ".txt", b"budget 40k")
    second = place_copy(uploads, "notes", ".txt", b"budget 55k")
    assert second.name != first.name  # the id prefix is only the disk name
    session = db.create_session()["id"]

    add_chat_uploads(db, session, [str(first)])
    add_chat_uploads(db, session, [str(second)])

    names = sorted(d["filename"] for d in db.get_session_documents(session))
    assert names == ["notes (2).txt", "notes.txt"]
