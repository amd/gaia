# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A restart, crash or shutdown never leaves a chat or a document silently stuck.

A turn's reply used to be saved only once the turn finished, and a document's
"indexing" status only changed when its in-memory task did. A backend that
went away mid-way left the question with no reply and the document indexing
forever, with nothing to say why.

"A new server" is simulated in this process by giving it a new owner token,
which is how a server tells an earlier app in its own process from itself.
"""

import asyncio
import itertools
import os
import sqlite3
import sys
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import psutil
import pytest

from gaia.ui import _chat_helpers as helpers
from gaia.ui import restart_recovery
from gaia.ui.database import ChatDatabase
from gaia.ui.models import ChatRequest
from gaia.ui.restart_recovery import (
    CANCELLED_TURN_NOTICE,
    INTERRUPTED_INDEXING_ERROR,
    INTERRUPTED_TURN_NOTICE,
    recover_interrupted_work,
)
from gaia.ui.routers import chat
from gaia.ui.run_manager import RunManager
from gaia.utils import process_owner

pytestmark = [pytest.mark.asyncio, pytest.mark.allow_network]


@contextmanager
def _new_server():
    with patch.object(process_owner, "_TOKEN", "the-next-server"):
        yield


class _StreamingAgent:
    """Streams part of a reply, then blocks as if the process had died there."""

    def __init__(self):
        self.model_id = "M-GGUF"
        self.conversation_history = []
        self.indexed_files = set()
        self._cancel_event = None
        self.console = None
        self.streamed = threading.Event()
        self.release = threading.Event()

    def _register_tools(self):
        pass

    def process_query(self, _message):
        self.console.print_streaming_text("Paris is the capital of France. ")
        self.console.print_streaming_text("It is also", end_of_stream=False)
        self.streamed.set()
        self.release.wait(10)
        return "late answer"


@pytest.fixture
def runtime(tmp_path):
    db_path = str(tmp_path / "chat.db")
    db = ChatDatabase(db_path)
    manager = RunManager()
    state = SimpleNamespace(
        session_locks={}, chat_semaphore=asyncio.BoundedSemaphore(1)
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state), headers={}, scope={})
    server = SimpleNamespace(
        _stream_chat_response=helpers._stream_chat_response,
        _get_chat_response=helpers._get_chat_response,
    )
    helpers._agent_cache.clear()
    with (
        patch.object(chat, "run_manager", manager),
        patch("gaia.ui.run_manager.run_manager", manager),
        patch.object(chat, "_server_mod", return_value=server),
        patch.object(helpers, "_agent_registry", None),
        patch.object(helpers, "_maybe_load_expected_model"),
        patch.object(helpers, "_maybe_update_session_title", AsyncMock()),
        patch.object(restart_recovery, "PARTIAL_SAVE_INTERVAL", 0.0),
    ):
        yield db, db_path, manager, request
    helpers._agent_cache.clear()
    db.close()


def _seed(db, agent):
    session = db.create_session(model="M-GGUF", agent_type="chat")
    helpers._store_agent(session["id"], "M-GGUF", [], agent, "chat")
    return session["id"]


async def _start_stream(sid, http_request, db):
    response = await chat.send_message(
        ChatRequest(session_id=sid, message="What is the capital?", stream=True),
        http_request,
        db,
    )

    async def receive():
        await asyncio.Event().wait()

    async def send(_message):
        pass

    return asyncio.create_task(
        response({"type": "http", "asgi": {"spec_version": "2.0"}}, receive, send)
    )


async def _wait_until(predicate, timeout=5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.05)


def _partial(db):
    row = db._conn.execute("SELECT partial_content FROM unfinished_turns").fetchone()
    return row[0] if row else ""


async def test_turn_cut_off_by_a_restart_says_so_after_the_restart(runtime):
    db, db_path, manager, http_request = runtime
    agent = _StreamingAgent()
    sid = _seed(db, agent)

    stream = await _start_stream(sid, http_request, db)
    try:
        assert await asyncio.to_thread(agent.streamed.wait, 5)
        # The streamed text reaches the database while the turn is still running.
        await _wait_until(lambda: "Paris" in _partial(db))

        # The process dies here. A new server opens the same database.
        restarted = ChatDatabase(db_path)
        try:
            with _new_server():
                assert recover_interrupted_work(restarted) == {
                    "turns": 1,
                    "documents": 0,
                }
            messages = restarted.get_messages(sid)
        finally:
            restarted.close()
    finally:
        agent.release.set()
        run = manager.get(sid)
        if run is not None:
            run.task.cancel()
            await asyncio.gather(run.task, return_exceptions=True)
        stream.cancel()
        await asyncio.gather(stream, return_exceptions=True)

    assert [m["role"] for m in messages] == ["user", "assistant"]
    reply = messages[-1]["content"]
    assert reply.startswith("Paris is the capital of France.")
    assert reply.endswith(INTERRUPTED_TURN_NOTICE)


async def test_finished_turn_leaves_nothing_to_recover(runtime):
    db, db_path, manager, http_request = runtime
    agent = _StreamingAgent()
    agent.release.set()
    sid = _seed(db, agent)

    stream = await _start_stream(sid, http_request, db)
    await _wait_until(lambda: len(db.get_messages(sid)) == 2)
    await _wait_until(lambda: not manager.is_running(sid))
    stream.cancel()
    await asyncio.gather(stream, return_exceptions=True)

    assert db.turns_in_progress() == []
    restarted = ChatDatabase(db_path)
    try:
        with _new_server():
            assert recover_interrupted_work(restarted) == {"turns": 0, "documents": 0}
        roles = [m["role"] for m in restarted.get_messages(sid)]
    finally:
        restarted.close()
    assert roles == ["user", "assistant"]


async def test_a_shutdown_mid_turn_keeps_the_marker_and_the_text(runtime):
    db, _db_path, manager, http_request = runtime
    agent = _StreamingAgent()
    sid = _seed(db, agent)

    stream = await _start_stream(sid, http_request, db)
    try:
        assert await asyncio.to_thread(agent.streamed.wait, 5)
        await _wait_until(lambda: manager.get(sid) is not None)
        await _wait_until(lambda: "Paris" in _partial(db))
        # Shutdown cancels the run task; the agent thread finishes later.
        run = manager.get(sid)
        run.task.cancel()
        agent.release.set()
        await asyncio.gather(run.task, return_exceptions=True)
    finally:
        agent.release.set()
        stream.cancel()
        await asyncio.gather(stream, return_exceptions=True)

    assert [t["session_id"] for t in db.turns_in_progress()] == [sid]
    with _new_server():
        assert recover_interrupted_work(db)["turns"] == 1
    reply = db.get_messages(sid)[-1]["content"]
    assert reply.startswith("Paris is the capital of France.")
    assert reply.endswith(INTERRUPTED_TURN_NOTICE)


async def test_non_streamed_turn_cut_off_says_so(runtime):
    db, db_path, _manager, http_request = runtime
    agent = _StreamingAgent()
    sid = _seed(db, agent)
    started = asyncio.Event()

    async def never_answers(*_args, **_kwargs):
        started.set()
        await asyncio.Event().wait()

    server = SimpleNamespace(_get_chat_response=never_answers)
    with patch.object(chat, "_server_mod", return_value=server):
        task = asyncio.create_task(
            chat.send_message(
                ChatRequest(session_id=sid, message="hi", stream=False),
                http_request,
                db,
            )
        )
        await asyncio.wait_for(started.wait(), 5)
        # Shutdown, or a client that hung up: the reply will never come.
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    assert db.turns_in_progress() == []
    messages = db.get_messages(sid)
    assert messages[-1]["role"] == "assistant"
    assert messages[-1]["content"] == CANCELLED_TURN_NOTICE


async def test_a_non_streamed_error_leaves_no_marker(runtime):
    db, _db_path, _manager, http_request = runtime
    sid = _seed(db, _StreamingAgent())

    async def fails(*_args, **_kwargs):
        raise RuntimeError("model unreachable")

    server = SimpleNamespace(_get_chat_response=fails)
    with patch.object(chat, "_server_mod", return_value=server):
        with pytest.raises(RuntimeError):
            await chat.send_message(
                ChatRequest(session_id=sid, message="hi", stream=False),
                http_request,
                db,
            )
    assert db.turns_in_progress() == []


async def test_a_turn_that_ends_on_an_error_keeps_that_error(runtime):
    db, _db_path, _manager, _http_request = runtime
    sid = db.create_session()["id"]
    db.begin_turn(sid, "hi")

    async def fails_without_saving(*_args):
        yield 'data: {"type": "chunk", "content": "Let me check"}\n\n'
        yield 'data: {"type": "error", "content": "The model server went away."}\n\n'

    with patch.object(helpers, "_stream_chat_impl", fails_without_saving):
        run = SimpleNamespace(emit=lambda _data: None)
        request = ChatRequest(session_id=sid, message="hi")
        await helpers._run_chat_lifecycle(run, db, {}, request)

    assert db.turns_in_progress() == []
    assert db.get_messages(sid)[-1]["content"] == (
        "Let me check\n\nThe model server went away."
    )


async def test_an_unavailable_agent_keeps_its_message_without_a_retry_hint(
    runtime,
):
    db, _db_path, manager, http_request = runtime
    sid = _seed(db, _StreamingAgent())

    with patch.object(helpers, "_agent_type_unknown", return_value=True):
        stream = await _start_stream(sid, http_request, db)
        await _wait_until(lambda: len(db.get_messages(sid)) == 2)
        await _wait_until(lambda: not manager.is_running(sid))
    stream.cancel()
    await asyncio.gather(stream, return_exceptions=True)

    reply = db.get_messages(sid)[-1]["content"]
    assert reply == helpers._agent_unavailable_message("chat", None)
    assert "Send again" not in reply
    assert db.turns_in_progress() == []


async def test_a_policy_block_saved_mid_turn_is_not_taken_for_the_reply(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        question = db.begin_turn(sid, "delete my files")
        # Saved mid-turn, not as the turn's reply.
        db.upsert_message(
            sid, None, "assistant", "Blocked: rm is restricted by policy."
        )
        db.save_turn_partial(question, "I will try another way", [])
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        contents = [m["content"] for m in db.get_messages(sid)]
    finally:
        db.close()
    assert contents[1] == "Blocked: rm is restricted by policy."
    assert contents[2] == f"I will try another way\n\n{INTERRUPTED_TURN_NOTICE}"


async def test_indexing_cut_off_by_a_restart_is_offered_for_retry(tmp_path):
    db_path = str(tmp_path / "chat.db")
    db = ChatDatabase(db_path)
    indexing = db.add_document("big.pdf", str(tmp_path / "big.pdf"), "h1")
    pending = db.add_document("next.pdf", str(tmp_path / "next.pdf"), "h2")
    done = db.add_document("done.pdf", str(tmp_path / "done.pdf"), "h3", chunk_count=4)
    db.update_document_status(indexing["id"], "indexing")
    db.update_document_status(pending["id"], "pending")
    db.close()

    restarted = ChatDatabase(db_path)
    try:
        with _new_server():
            assert recover_interrupted_work(restarted)["documents"] == 2
        docs = {d["id"]: d for d in restarted.list_documents()}
    finally:
        restarted.close()
    for doc_id in (indexing["id"], pending["id"]):
        # "failed" is the status the document library offers Retry for.
        assert docs[doc_id]["indexing_status"] == "failed"
        assert docs[doc_id]["last_error"] == INTERRUPTED_INDEXING_ERROR
    assert docs[done["id"]]["indexing_status"] == "complete"


async def test_app_start_runs_the_recovery(tmp_path):
    from gaia.ui.server import create_app

    db_path = str(tmp_path / "chat.db")
    db = ChatDatabase(db_path)
    sid = db.create_session()["id"]
    db.begin_turn(sid, "hello?")
    doc = db.add_document("a.pdf", str(tmp_path / "a.pdf"), "h")
    db.update_document_status(doc["id"], "indexing")
    db.close()

    with _new_server():
        app = create_app(db_path=db_path)
    try:
        messages = app.state.db.get_messages(sid)
        status = app.state.db.get_document(doc["id"])["indexing_status"]
    finally:
        app.state.db.close()
    assert messages[-1]["content"] == INTERRUPTED_TURN_NOTICE
    assert status == "failed"


async def test_work_owned_by_a_live_server_is_left_alone(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hello?")
        doc = db.add_document("a.pdf", str(tmp_path / "a.pdf"), "h")
        db.update_document_status(doc["id"], "indexing")
        # Another live process (this test's parent) is running both.
        parent = psutil.Process(os.getppid())
        live = f"{parent.pid}:{process_owner._started(parent.pid)}:other"
        db._conn.execute("UPDATE unfinished_turns SET owner = ?", (live,))
        db._conn.execute("UPDATE documents SET indexing_owner = ?", (live,))
        db._conn.commit()

        assert recover_interrupted_work(db) == {"turns": 0, "documents": 0}

        # Once that process has exited (its pid now names a newer process).
        gone = f"{parent.pid}:1.0:other"
        db._conn.execute("UPDATE unfinished_turns SET owner = ?", (gone,))
        db._conn.execute("UPDATE documents SET indexing_owner = ?", (gone,))
        db._conn.commit()
        assert recover_interrupted_work(db) == {"turns": 1, "documents": 1}
    finally:
        db.close()


async def test_this_servers_own_work_is_never_closed(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hello?")
        doc = db.add_document("a.pdf", str(tmp_path / "a.pdf"), "h")
        db.update_document_status(doc["id"], "indexing")
        assert recover_interrupted_work(db) == {"turns": 0, "documents": 0}
    finally:
        db.close()


async def test_a_partial_save_that_fails_does_not_end_the_turn(runtime, caplog):
    db, _db_path, _manager, _http_request = runtime
    sid = db.create_session()["id"]
    db.begin_turn(sid, "hi")
    journal = restart_recovery.TurnJournal(db, sid, interval=0.0)
    caplog.set_level("WARNING", logger=restart_recovery.logger.name)
    with patch.object(db, "save_turn_partial", side_effect=sqlite3.OperationalError):
        journal.observe('data: {"type": "chunk", "content": "Hel"}\n\n')
    assert "Could not save the streamed text" in caplog.text


async def test_recovered_text_is_cleaned_like_a_finished_reply(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hi")
        journal = restart_recovery.TurnJournal(db, sid, interval=0.0)
        journal.observe(
            'data: {"type": "chunk", "content": '
            '"{\\"thought\\": \\"plan it\\", \\"answer\\": \\"Paris\\"}"}\n\n'
        )
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        reply = db.get_messages(sid)[-1]["content"]
    finally:
        db.close()
    assert "thought" not in reply
    assert reply == f"Paris\n\n{INTERRUPTED_TURN_NOTICE}"


async def test_reasoning_a_lone_close_tag_ended_is_not_recovered(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hi")
        journal = restart_recovery.TurnJournal(db, sid, interval=0.0)
        journal.observe(_chunk("Check the file first."))
        journal.observe(
            'data: {"type": "thinking", "content": "Check the file first.", '
            '"retracts_answer": true}\n\n'
        )
        journal.observe(_chunk("It says hi."))
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        reply = db.get_messages(sid)[-1]["content"]
    finally:
        db.close()
    assert reply == f"It says hi.\n\n{INTERRUPTED_TURN_NOTICE}"


async def test_a_reply_cut_off_by_a_server_restart_is_not_recovered(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hi")
        journal = restart_recovery.TurnJournal(db, sid, interval=0.0)
        journal.observe(_chunk("It sa"))
        journal.observe(
            'data: {"type": "status", "phase": "answer_restart", '
            '"message": "cut off", "retracts_answer": true}\n\n'
        )
        journal.observe(_chunk("It says hi."))
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        reply = db.get_messages(sid)[-1]["content"]
    finally:
        db.close()
    assert reply == f"It says hi.\n\n{INTERRUPTED_TURN_NOTICE}"


async def test_text_that_starts_after_the_reasoning_is_saved_at_once(tmp_path):
    # A thinking model reasons for seconds, so the last save often holds no
    # text; a kill moments after the answer starts must still keep it.
    now = [0.0]
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hi")
        journal = restart_recovery.TurnJournal(db, sid, clock=lambda: now[0])
        now[0] = restart_recovery.PARTIAL_SAVE_INTERVAL
        journal.observe('data: {"type": "thinking", "content": "Plan it."}\n\n')
        now[0] += 0.01
        journal.observe(_chunk("Bridges are old."))
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        reply = db.get_messages(sid)[-1]["content"]
    finally:
        db.close()
    assert reply == f"Bridges are old.\n\n{INTERRUPTED_TURN_NOTICE}"


async def test_streamed_text_is_saved_at_least_twice_a_second():
    # A cloud model writes a paragraph a second; a kill loses at most the last save.
    assert restart_recovery.PARTIAL_SAVE_INTERVAL <= 0.5


async def test_a_failed_close_does_not_mask_the_turns_own_error(runtime, caplog):
    db, _db_path, _manager, _http_request = runtime
    sid = db.create_session()["id"]
    db.begin_turn(sid, "hi")

    async def raises(*_args):
        yield 'data: {"type": "chunk", "content": "Let me"}\n\n'
        raise ValueError("the turn's own failure")

    caplog.set_level("WARNING", logger=helpers.logger.name)
    with (
        patch.object(helpers, "_stream_chat_impl", raises),
        patch.object(db, "close_turn", side_effect=sqlite3.OperationalError("gone")),
        pytest.raises(ValueError, match="the turn's own failure"),
    ):
        run = SimpleNamespace(emit=lambda _data: None)
        await helpers._run_chat_lifecycle(
            run, db, {}, ChatRequest(session_id=sid, message="hi")
        )
    assert "Could not close the finished turn" in caplog.text
    assert [t["session_id"] for t in db.turns_in_progress()] == [sid]


def _as_server(name):
    return patch.object(process_owner, "_TOKEN", name)


@pytest.fixture
def advancing_clock(monkeypatch):
    """Every save gets a later time; real ones can tie within one Windows clock tick."""
    ticks = itertools.count()
    monkeypatch.setattr(ChatDatabase, "_now", lambda self: _at(next(ticks)))


def _chunk(text):
    return f'data: {{"type": "chunk", "content": "{text}"}}\n\n'


async def test_two_servers_in_one_chat_keep_their_own_turns(tmp_path, advancing_clock):
    """Each server's turn is its own row: A's text never lands in B's turn, and
    A's ending never erases B's marker."""
    path = str(tmp_path / "chat.db")
    a, b = ChatDatabase(path), ChatDatabase(path)
    try:
        sid = a.create_session()["id"]
        with _as_server("A"):
            a.begin_turn(sid, "question to A")
            journal_a = restart_recovery.TurnJournal(a, sid, interval=0.0)
        with _as_server("B"):
            b.begin_turn(sid, "question to B")
            journal_b = restart_recovery.TurnJournal(b, sid, interval=0.0)
            journal_b.observe(_chunk("B's partial answer"))
        with _as_server("A"):
            journal_a.observe(_chunk("A's partial answer"))
            a.add_message(sid, "assistant", "A's answer", ends_turn=True)
            journal_a.close()
        # B's process dies; a third server recovers.
        with _as_server("C"):
            assert recover_interrupted_work(a)["turns"] == 1
        contents = [m["content"] for m in a.get_messages(sid)]
    finally:
        a.close()
        b.close()
    # B's reply is dated when B last saved, which was before A answered.
    assert contents == [
        "question to A",
        "question to B",
        f"B's partial answer\n\n{INTERRUPTED_TURN_NOTICE}",
        "A's answer",
    ]


async def test_another_servers_reply_does_not_end_this_turn(tmp_path, advancing_clock):
    """A later reply in the chat that is not this turn's leaves its marker."""
    path = str(tmp_path / "chat.db")
    db = ChatDatabase(path)
    try:
        sid = db.create_session()["id"]
        with _as_server("B"):
            db.begin_turn(sid, "question to B")
        with _as_server("A"):
            db.add_message(sid, "assistant", "someone else's reply", ends_turn=True)
        with _as_server("C"):
            assert recover_interrupted_work(db)["turns"] == 1
        # Dated when B was last alive, so it sits under B's own question.
        assert [m["content"] for m in db.get_messages(sid)] == [
            "question to B",
            INTERRUPTED_TURN_NOTICE,
            "someone else's reply",
        ]
    finally:
        db.close()


async def test_a_cut_off_reply_says_which_tools_it_had_started(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "tidy my downloads")
        journal = restart_recovery.TurnJournal(db, sid, interval=0.0)
        journal.observe('data: {"type": "tool_start", "tool": "move_file"}\n\n')
        journal.observe(_chunk("Moving the PDFs"))
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        reply = db.get_messages(sid)[-1]["content"]
    finally:
        db.close()
    assert reply == (
        "Moving the PDFs\n\n"
        "Before it stopped, it had started these tools: move_file.\n\n"
        f"{INTERRUPTED_TURN_NOTICE}"
    )


def _at(second):
    return f"2026-11-11T22:{second // 60:02d}:{second % 60:02d}+00:00"


@pytest.mark.parametrize(
    "frame, last_alive",
    [
        (_chunk("Paris is"), 5),
        # Nothing new to save, but the turn was still running.
        ('data: {"type": "status", "message": "Thinking"}\n\n', 5),
        # No sign of life after the question: the reply claims no time at all.
        (None, 0),
    ],
)
async def test_a_cut_off_reply_is_dated_when_the_turn_was_last_alive(
    tmp_path, frame, last_alive
):
    """The reply was dated when the next server started, so a 5 s answer cut
    off by a crash read "Interrupted after 8 min 13 s"."""
    db = ChatDatabase(str(tmp_path / "chat.db"))
    now = [0]
    try:
        with patch.object(db, "_now", lambda: _at(now[0])):
            sid = db.create_session()["id"]
            db.begin_turn(sid, "What is the capital?")
            journal = restart_recovery.TurnJournal(db, sid, interval=0.0)
            if frame is not None:
                now[0] = 5
                journal.observe(frame)
            now[0] = 8 * 60 + 13
            with _new_server():
                assert recover_interrupted_work(db)["turns"] == 1
            question, reply = db.get_messages(sid)
    finally:
        db.close()
    assert question["created_at"] == _at(0)
    assert reply["created_at"] == _at(last_alive)
    assert reply["content"].endswith(INTERRUPTED_TURN_NOTICE)


async def test_the_question_and_its_marker_are_saved_together(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        with patch("gaia.ui.database.current_owner", side_effect=RuntimeError):
            with pytest.raises(RuntimeError):
                db.begin_turn(sid, "hello?")
        assert db.get_messages(sid) == []
    finally:
        db.close()


async def test_the_running_server_sweeps_up_after_one_that_exited(tmp_path):
    """A turn whose server was still shutting down at our start is closed by
    the periodic sweep once that server is gone."""
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        with _as_server("old"):
            db.begin_turn(sid, "hello?")
        gone = asyncio.Event()

        def owner_is_gone(_owner):
            return gone.is_set()

        with patch.object(restart_recovery, "owner_is_gone", owner_is_gone):
            sweep = asyncio.create_task(
                restart_recovery.sweep_interrupted_work(db, interval=0.01)
            )
            try:
                await asyncio.sleep(0.05)
                assert db.get_messages(sid)[-1]["role"] == "user"
                gone.set()  # the old server exits
                await _wait_until(lambda: db.turns_in_progress() == [])
            finally:
                sweep.cancel()
                await asyncio.gather(sweep, return_exceptions=True)
        assert db.get_messages(sid)[-1]["content"] == INTERRUPTED_TURN_NOTICE
    finally:
        db.close()


async def test_a_scheduled_run_cut_off_by_a_restart_says_so(tmp_path):
    from gaia.ui.scheduler import Scheduler

    db = ChatDatabase(str(tmp_path / "chat.db"))
    running = asyncio.Event()

    async def never_finishes(_prompt):
        running.set()
        await asyncio.Event().wait()

    sched = Scheduler(db=db, executor=never_finishes)
    await sched.start()
    try:
        await sched.create_task("digest", "every 1h", "Summarize my inbox")
        run = asyncio.create_task(sched._execute_task(sched._tasks["digest"]))
        await asyncio.wait_for(running.wait(), 5)
        run.cancel()  # shutdown mid-run
        await asyncio.gather(run, return_exceptions=True)
        sid = sched._tasks["digest"].session_id
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        messages = db.get_messages(sid)
    finally:
        await sched.shutdown()
        db.close()
    assert [m["role"] for m in messages][-2:] == ["user", "assistant"]
    assert messages[-1]["content"] == INTERRUPTED_TURN_NOTICE


async def test_a_clock_step_does_not_make_a_live_server_look_gone(monkeypatch):
    """On Linux an owner is the boot id and start in ticks since boot, which an
    NTP step cannot move, unlike create_time()."""
    parent = os.getppid()
    monkeypatch.setattr(process_owner, "_LINUX", True, raising=False)
    monkeypatch.setattr(
        process_owner,
        "_linux_start",
        lambda pid: "b00t/4242" if pid == parent else None,
        raising=False,
    )
    real = psutil.Process.create_time
    # The wall clock stepped an hour: create_time() moves with it on Linux.
    monkeypatch.setattr(psutil.Process, "create_time", lambda self: real(self) + 3600)
    assert not process_owner.owner_is_gone(f"{parent}:b00t/4242:other")
    # A different process now holding that pid started at another tick.
    assert process_owner.owner_is_gone(f"{parent}:b00t/9999:other")


@pytest.mark.skipif(
    sys.platform == "win32" or not process_owner._UNSHIFTED,
    reason="needs psutil 7.1+'s unshifted create_time; Windows is never shifted",
)
async def test_a_shifted_create_time_does_not_make_a_live_server_look_gone(
    monkeypatch,
):
    """psutil shifts create_time() on macOS by how far the boot time moved
    since it loaded, which a sleep does; the owner check must not read it."""
    parent = os.getppid()
    monkeypatch.setattr(process_owner, "_LINUX", False, raising=False)
    recorded = process_owner._started(parent)
    real = psutil.Process.create_time
    monkeypatch.setattr(psutil.Process, "create_time", lambda self: real(self) + 3600)
    assert process_owner._started(parent) == recorded
    assert not process_owner.owner_is_gone(f"{parent}:{recorded}:other")


@pytest.mark.skipif(sys.platform != "darwin", reason="psutil's macOS boot snapshot")
async def test_a_server_running_across_a_sleep_leaves_a_newer_ones_turn_alone(
    tmp_path, monkeypatch
):
    from psutil import _psosx

    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hello?")
        # A newer server (this test's parent) is running the turn.
        parent = os.getppid()
        live = f"{parent}:{process_owner._started(parent)}:newer"
        db._conn.execute("UPDATE unfinished_turns SET owner = ?", (live,))
        db._conn.commit()
        # This server loaded psutil before the Mac slept, which moved the
        # boot time; psutil now shifts every create_time() it reads.
        monkeypatch.setattr(_psosx, "INIT_BOOT_TIME", _psosx.boot_time() - 3600)

        assert recover_interrupted_work(db) == {"turns": 0, "documents": 0}
    finally:
        db.close()


async def test_a_recovered_turn_shows_failed_and_unread_in_the_chat_list(tmp_path):
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        other = db.create_session()["id"]
        db.begin_turn(sid, "hello?")
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
            # A second pass finds nothing, and never touches a chat it didn't close.
            assert recover_interrupted_work(db)["turns"] == 0
        session = db.get_session(sid)
        untouched = db.get_session(other)
    finally:
        db.close()
    assert session["last_run_status"] == "failed"
    assert session["unread"]
    assert not untouched.get("last_run_status")
    assert not untouched["unread"]


async def test_a_turn_withdrawn_from_the_queue_is_closed_by_its_cancel(tmp_path):
    """Stop while waiting for the model saves "Cancelled." as the turn's reply,
    so no marker is left for a restart to call interrupted."""
    from gaia.ui.turn_queue import TurnCancelled

    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hi")

        class _WithdrawnQueue:
            async def acquire(self, owner, *_args, **_kwargs):
                raise TurnCancelled(owner)

            def position(self, _owner):
                return 0

        emitted = []
        with patch("gaia.ui.turn_queue.turn_queue", _WithdrawnQueue()):
            await helpers._run_chat_lifecycle(
                SimpleNamespace(emit=emitted.append),
                db,
                {},
                ChatRequest(session_id=sid, message="hi"),
            )
        assert db.turns_in_progress() == []
        contents = [m["content"] for m in db.get_messages(sid)]
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 0
    finally:
        db.close()
    assert contents == ["hi", "Cancelled."]


async def test_a_spending_refusal_is_the_turns_one_reply(tmp_path):
    """A turn stopped by the cloud spending limit saves the refusal as its
    reply; closing the turn must not add the same text a second time."""
    db = ChatDatabase(str(tmp_path / "chat.db"))
    try:
        session = db.create_session(model="M-GGUF", agent_type="chat")
        sid = session["id"]
        db.begin_turn(sid, "hi")

        async def no_queue_wait(*_args, **_kwargs):
            return None

        with (
            patch.object(helpers, "_agent_registry", None),
            patch.object(helpers.spending, "limit_refusal", return_value="Over limit."),
            patch("gaia.ui.turn_queue.turn_queue.acquire", no_queue_wait),
            patch("gaia.ui.turn_queue.turn_queue.release"),
        ):
            await helpers._run_chat_lifecycle(
                SimpleNamespace(emit=lambda _data: None, handler=None),
                db,
                session,
                ChatRequest(session_id=sid, message="hi", stream=True),
            )
        contents = [m["content"] for m in db.get_messages(sid)]
        assert db.turns_in_progress() == []
    finally:
        db.close()
    assert contents == ["hi", "Over limit."]


@pytest.mark.parametrize("withdrawn_by", ["stop", "client_left", "queue_error"])
async def test_a_non_streamed_turn_ended_while_queued_leaves_no_marker(
    runtime, withdrawn_by
):
    """A non-streamed question is saved before it waits for the model; however
    that wait ends, no marker is left for a restart to call interrupted."""
    from gaia.ui.turn_queue import TurnCancelled

    db, _db_path, _manager, http_request = runtime
    sid = _seed(db, _StreamingAgent())
    waiting = asyncio.Event()

    async def acquire(owner, **_kwargs):
        if withdrawn_by == "stop":
            raise TurnCancelled(owner)
        if withdrawn_by == "queue_error":
            raise RuntimeError("queue broke")
        waiting.set()
        await asyncio.Event().wait()

    with patch.object(chat.turn_queue, "acquire", acquire):
        task = asyncio.create_task(
            chat.send_message(
                ChatRequest(session_id=sid, message="hi", stream=False),
                http_request,
                db,
            )
        )
        if withdrawn_by == "client_left":
            await asyncio.wait_for(waiting.wait(), 5)
            task.cancel()
        results = await asyncio.gather(task, return_exceptions=True)

    assert isinstance(results[0], BaseException)
    assert db.turns_in_progress() == []
    contents = [m["content"] for m in db.get_messages(sid)]
    expected = ["hi"] if withdrawn_by == "queue_error" else ["hi", "Cancelled."]
    assert contents == expected
    # The chat is free for the next message.
    assert not http_request.app.state.session_locks[sid].locked()


class _CommandAgent:
    """Starts a background job with one command, then is cut off checking on it."""

    STARTED = "Started run 2026-12-12-code-hunt-u2sr\nDashboard: http://127.0.0.1:53770/#run=u2sr"

    def __init__(self):
        self.model_id = "M-GGUF"
        self.conversation_history = []
        self.indexed_files = set()
        self._cancel_event = None
        self.console = None
        self.checking = threading.Event()
        self.release = threading.Event()

    def _register_tools(self):
        pass

    def process_query(self, _message):
        console = self.console
        console.print_tool_usage("run_shell_command")
        console.pretty_print_json({"command": "armada code start ."}, "Arguments")
        console.pretty_print_json(
            {
                "command": "armada code start .",
                "stdout": self.STARTED,
                "stderr": "",
                "return_code": 0,
            },
            "Result",
        )
        console.print_tool_complete()
        console.print_tool_usage("run_shell_command")
        console.pretty_print_json(
            {"command": "armada answers u2sr --wait 60"}, "Arguments"
        )
        self.checking.set()
        self.release.wait(10)
        return "late answer"


async def test_a_cut_off_reply_keeps_its_steps_and_what_its_commands_started(
    runtime,
):
    """A chat that started a background job and was cut off checking on it
    came back with no trace of the job: Try again would have started a second."""
    db, db_path, manager, http_request = runtime
    agent = _CommandAgent()
    sid = _seed(db, agent)

    stream = await _start_stream(sid, http_request, db)
    try:
        assert await asyncio.to_thread(agent.checking.wait, 5)
        await _wait_until(lambda: "armada answers" in _saved_steps(db))
        restarted = ChatDatabase(db_path)
        try:
            with _new_server():
                assert recover_interrupted_work(restarted)["turns"] == 1
            reply = restarted.get_messages(sid)[-1]
            model_view = helpers.model_context_messages(restarted, sid)[-1]["content"]
        finally:
            restarted.close()
    finally:
        agent.release.set()
        run = manager.get(sid)
        if run is not None:
            run.task.cancel()
            await asyncio.gather(run.task, return_exceptions=True)
        stream.cancel()
        await asyncio.gather(stream, return_exceptions=True)

    tools = [s for s in reply["agent_steps"] if s["type"] == "tool"]
    assert [s["tool"] for s in tools] == ["run_shell_command", "run_shell_command"]
    assert tools[0]["commandOutput"]["stdout"] == _CommandAgent.STARTED
    assert not any(s["active"] for s in reply["agent_steps"])
    assert restart_recovery.COMMANDS_RAN_HEADER in reply["content"]
    assert reply["content"].endswith(INTERRUPTED_TURN_NOTICE)
    # The next turn's model reads which run is already going.
    assert "Started run 2026-12-12-code-hunt-u2sr" in model_view
    assert (
        "$ armada answers u2sr --wait 60\n(still running when GAIA closed)"
        in model_view
    )


def _saved_steps(db):
    row = db._conn.execute("SELECT steps FROM unfinished_turns").fetchone()
    return (row[0] if row else None) or ""


def _command_step(command, stdout="", **extra):
    step = {"type": "tool", "tool": "run_shell_command", "active": False}
    if stdout is not None:
        step["commandOutput"] = {"command": command, "stdout": stdout, "stderr": ""}
    else:
        step["command"] = command
    return {**step, **extra}


async def test_the_commands_record_keeps_the_end_of_what_each_printed():
    lines = "\n".join(f"line {n}" for n in range(1, 21))
    record = restart_recovery.commands_ran_notice(
        [
            {"type": "thinking", "detail": "plan"},
            {"type": "tool", "tool": "read_file", "detail": "path: a.txt"},
            _command_step("make build", lines),
            _command_step("sleep 600", stdout=None),
        ]
    )
    assert record == (
        f"{restart_recovery.COMMANDS_RAN_HEADER}\n\n```text\n"
        "$ make build\n" + "\n".join(f"line {n}" for n in range(13, 21)) + "\n\n"
        "$ sleep 600\n(still running when GAIA closed)\n```"
    )


async def test_the_commands_record_is_empty_without_a_command():
    assert (
        restart_recovery.commands_ran_notice([{"type": "tool", "tool": "read_file"}])
        == ""
    )


async def test_output_holding_a_fence_cannot_end_the_record_early():
    record = restart_recovery.commands_ran_notice(
        [_command_step("cat README.md", "```python\nprint(1)\n```")]
    )
    assert record.startswith(f"{restart_recovery.COMMANDS_RAN_HEADER}\n\n````text\n")
    assert record.endswith("\n````")


async def test_steps_are_saved_again_only_when_one_starts_or_ends(tmp_path):
    """A turn's steps can hold long command output; a thought growing word by
    word must not write them all out twice a second."""
    db = ChatDatabase(str(tmp_path / "chat.db"))
    steps = [{"type": "thinking", "detail": "I", "active": True}]
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "build it")
        journal = restart_recovery.TurnJournal(
            db, sid, interval=0.0, steps=lambda: steps
        )
        with patch.object(db, "save_turn_partial", wraps=db.save_turn_partial) as save:
            journal.observe(_chunk("Building"))
            steps[0]["detail"] += " will build"
            journal.observe(_chunk(" now"))
            steps.append(_command_step("make", "ok", active=True))
            journal.observe(_chunk("."))
        saved = [call.args[3] for call in save.call_args_list]
    finally:
        db.close()
    assert [s is not None for s in saved] == [True, False, True]


async def test_a_comment_before_a_command_shows_once_after_a_restart(tmp_path):
    """The words written before a command become a step; the cut-off reply
    showed them as its text as well."""
    db = ChatDatabase(str(tmp_path / "chat.db"))
    steps = []
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hunt for bugs")
        journal = restart_recovery.TurnJournal(
            db, sid, interval=0.0, steps=lambda: steps
        )
        journal.observe(_chunk("Let me start the run."))
        steps.append({"type": "commentary", "detail": "Let me start the run."})
        journal.observe(
            'data: {"type": "commentary", "content": "Let me start the run."}\n\n'
        )
        steps.append(_command_step("armada code start .", "Started run u2sr"))
        journal.observe('data: {"type": "tool_start", "tool": "run_shell_command"}\n\n')
        journal.observe(_chunk("It started run u2sr; checking"))
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        reply = db.get_messages(sid)[-1]
    finally:
        db.close()
    assert reply["content"].startswith("It started run u2sr; checking\n\n")
    assert reply["content"].count("Let me start the run.") == 0
    assert reply["agent_steps"][0]["detail"] == "Let me start the run."


async def test_a_command_that_ends_after_a_later_thought_keeps_its_output(tmp_path):
    """A thought added while a command ran hid its finish from the save check,
    so a cut-off reply called a finished command still running."""
    db = ChatDatabase(str(tmp_path / "chat.db"))
    command = _command_step("armada code start .", stdout=None, active=True)
    steps = [command]
    try:
        sid = db.create_session()["id"]
        db.begin_turn(sid, "hunt for bugs")
        journal = restart_recovery.TurnJournal(
            db, sid, interval=0.0, steps=lambda: steps
        )
        journal.observe(_chunk("Starting"))
        steps.append({"type": "thinking", "detail": "wait for it", "active": True})
        journal.observe(_chunk("."))
        command.update(
            active=False,
            result="done",
            commandOutput={
                "command": "armada code start .",
                "stdout": "Started run u2sr",
            },
        )
        journal.observe(_chunk("."))
        with _new_server():
            assert recover_interrupted_work(db)["turns"] == 1
        reply = db.get_messages(sid)[-1]["content"]
    finally:
        db.close()
    assert "$ armada code start .\nStarted run u2sr" in reply
    assert "still running when GAIA closed" not in reply
