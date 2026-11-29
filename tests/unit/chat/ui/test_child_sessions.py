# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Sessions started by another session: the stored link, what a child inherits,
its endpoints, and how its report gets back to the session that started it."""

import asyncio
import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from gaia.agents.tools.session_tools import (
    BRIEF_MARKER,
    MAX_CHILD_SESSIONS,
    REPORT_MARKER,
    SessionHostError,
)
from gaia.ui import _chat_helpers as helpers
from gaia.ui import child_sessions as module
from gaia.ui import followups
from gaia.ui import permissions as session_permissions
from gaia.ui.child_sessions import (
    MAX_LISTED_CHATS,
    MAX_WAKES_WITHOUT_USER,
    ChildSessions,
    UiSessionHost,
    host_for,
)
from gaia.ui.database import ChatDatabase
from gaia.ui.run_manager import run_manager
from gaia.ui.server import create_app


class _Turns:
    """Stands in for the turn lifecycle: records each turn and ends it on cue."""

    def __init__(self, service):
        self.service = service
        self.started = []
        self.gates = {}
        self.answers = {}
        self.outcome = {}

    def hold(self, session_id):
        self.gates[session_id] = asyncio.Event()

    def release(self, session_id):
        self.gates.pop(session_id).set()

    async def lifecycle(self, run, db, session, request):
        sid = request.session_id
        self.started.append((sid, request.message, request.agent_type, request.stream))
        gate = self.gates.get(sid)
        if gate is not None:
            await gate.wait()
        status = self.outcome.get(sid, "done")
        db.add_message(
            sid,
            "assistant",
            self.answers.get(sid, f"answer from {session['title']}"),
            ends_turn=True,
            failed=status == "failed",
        )
        helpers._record_run_outcome(db, sid, status)
        self.service.on_run_finished(db, sid)


async def _settle(held=()):
    """Let finished runs, their lock releases and any wake-up play out.

    Runs parked on a gate in *held* are left running.
    """
    for _ in range(3):
        for _ in range(40):
            await asyncio.sleep(0)
        while set(run_manager.active_sessions()) - set(held):
            await asyncio.sleep(0.01)


@pytest.fixture
def db():
    database = ChatDatabase(":memory:")
    yield database
    database.close()


@pytest.fixture
async def service(db, monkeypatch):
    svc = ChildSessions()
    svc.configure(db, {}, asyncio.get_running_loop())
    turns = _Turns(svc)
    monkeypatch.setattr(helpers, "_run_chat_lifecycle", turns.lifecycle)
    monkeypatch.setattr(helpers, "turn_takes_the_line", lambda *a, **k: False)
    svc.turns = turns
    yield svc
    for sid in list(turns.gates):
        turns.release(sid)
    await _settle()
    session_permissions.reset_all()


async def _settled(service):
    await _settle(held=service.turns.gates)


def _parent(db, **kwargs):
    return db.create_session(title="Main chat", model="Some-Model-GGUF", **kwargs)


# ── The stored link ──────────────────────────────────────────────────────


def test_an_existing_database_gains_the_link_columns(tmp_path):
    path = tmp_path / "chat.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT NOT NULL,
            created_at TEXT, updated_at TEXT, model TEXT NOT NULL DEFAULT 'm',
            system_prompt TEXT);
        INSERT INTO sessions (id, title, model) VALUES ('old', 'Mine', 'm');
        """)
    conn.commit()
    conn.close()

    db = ChatDatabase(str(path))
    old = db.get_session("old")
    assert old["parent_session_id"] is None and old["report_pending"] == 0
    child = db.create_session(title="Kid", parent_session_id="old")
    assert [c["id"] for c in db.list_child_sessions("old")] == [child["id"]]
    db.close()


def test_children_are_listed_oldest_first(db):
    parent = _parent(db)
    ids = [
        db.create_session(title=t, parent_session_id=parent["id"])["id"]
        for t in ("first", "second", "third")
    ]
    assert [c["id"] for c in db.list_child_sessions(parent["id"])] == ids


def test_deleting_a_parent_leaves_its_children_as_ordinary_chats(db):
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    db.add_pending_report(child["id"])

    assert db.delete_session(parent["id"]) is True

    kept = db.get_session(child["id"])
    assert kept["parent_session_id"] is None and kept["report_pending"] == 0


# ── Starting a child ─────────────────────────────────────────────────────


async def test_a_child_inherits_model_mode_and_environment(service, db, tmp_path):
    parent = _parent(db, private=True)
    work = tmp_path / "work"
    work.mkdir()
    session_permissions.seed_new_session(parent["id"], session_permissions.MODE_ASK)
    db.set_session_environment(
        parent["id"], folders=[str(work)], withheld=["/nope"], internet_off=True
    )
    service.turns.hold("*")

    row = await service.start_child(parent["id"], "Kid", "count files", None)

    child = db.get_session(row["id"])
    assert child["parent_session_id"] == parent["id"]
    assert child["model"] == "Some-Model-GGUF" and child["private"] == 1
    assert child["title"] == "Kid" and child["title_is_custom"] == 1
    assert session_permissions.get(row["id"]).mode == session_permissions.MODE_ASK
    assert db.get_session_environment(row["id"]) == {
        "folders": [str(work)],
        "withheld": ["/nope"],
        "internet_off": True,
    }
    assert row["working_folder"] == str(work)


@pytest.mark.parametrize(
    "mode", [session_permissions.MODE_ASK, session_permissions.MODE_FULL_ACCESS]
)
async def test_a_child_starts_in_its_parents_mode_never_the_default(
    service, db, monkeypatch, mode
):
    # The app default is the opposite of the parent's mode in both cases.
    other = (
        session_permissions.MODE_FULL_ACCESS
        if mode == session_permissions.MODE_ASK
        else session_permissions.MODE_ASK
    )
    monkeypatch.setattr(session_permissions, "default_mode", lambda: other)
    parent = _parent(db)
    session_permissions.seed_new_session(parent["id"], mode)

    row = await service.start_child(parent["id"], "Kid", "b", None)

    assert session_permissions.get(row["id"]).mode == mode


async def test_the_first_turn_is_the_brief_marked_as_not_from_the_user(service, db):
    parent = _parent(db)

    row = await service.start_child(parent["id"], "Kid", "count the files", None)
    await _settle()

    sid, message, agent_type, stream = service.turns.started[0]
    assert sid == row["id"] and stream is True and agent_type == "gaia"
    assert message.split("\n")[0] == BRIEF_MARKER
    assert "count the files" in message and '"Main chat"' in message
    stored = db.get_messages(row["id"])
    assert [m["role"] for m in stored] == ["user", "assistant"]
    assert stored[0]["content"] == message


async def test_a_working_folder_inside_the_parents_folders_comes_first(
    service, db, tmp_path
):
    root = tmp_path / "repo"
    sub = root / "pkg"
    sub.mkdir(parents=True)
    parent = _parent(db)
    db.set_session_environment(
        parent["id"], folders=[str(root)], withheld=[], internet_off=False
    )

    row = await service.start_child(parent["id"], "Kid", "b", str(sub))

    assert db.get_session_environment(row["id"])["folders"] == [str(sub), str(root)]
    assert row["working_folder"] == str(sub)


async def test_a_working_folder_outside_the_parents_folders_is_refused(
    service, db, tmp_path
):
    inside = tmp_path / "inside"
    outside = tmp_path / "outside"
    inside.mkdir()
    outside.mkdir()
    parent = _parent(db)
    db.set_session_environment(
        parent["id"], folders=[str(inside)], withheld=[], internet_off=False
    )

    with pytest.raises(SessionHostError, match="outside the folders this chat may use"):
        await service.start_child(parent["id"], "Kid", "b", str(outside))

    assert db.list_child_sessions(parent["id"]) == []
    assert service.turns.started == []


async def test_a_folder_the_user_removed_is_refused(service, db, tmp_path):
    root = tmp_path / "repo"
    secret = root / "secret"
    secret.mkdir(parents=True)
    parent = _parent(db)
    db.set_session_environment(
        parent["id"], folders=[str(root)], withheld=[str(secret)], internet_off=False
    )

    with pytest.raises(SessionHostError, match="was removed from this chat"):
        await service.start_child(parent["id"], "Kid", "b", str(secret))


async def test_a_child_cannot_start_a_session(service, db):
    parent = _parent(db)
    row = await service.start_child(parent["id"], "Kid", "b", None)
    await _settle()

    with pytest.raises(SessionHostError, match="cannot start sessions of its own"):
        await service.start_child(row["id"], "Grandkid", "b", None)


async def test_only_a_session_nobody_started_gets_a_host(service, db, monkeypatch):
    monkeypatch.setattr(module, "child_sessions", service)
    parent = _parent(db)
    row = await service.start_child(parent["id"], "Kid", "b", None)

    assert host_for(parent["id"]) is not None
    assert host_for(row["id"]) is None
    assert host_for("missing") is None and host_for(None) is None


async def test_the_ninth_child_is_refused(service, db):
    parent = _parent(db)
    for n in range(MAX_CHILD_SESSIONS):
        db.create_session(title=f"S{n}", parent_session_id=parent["id"])

    with pytest.raises(SessionHostError, match="the most one session may have"):
        await service.start_child(parent["id"], "S9", "b", None)


async def test_a_child_that_cannot_start_its_turn_is_not_left_behind(
    service, db, monkeypatch
):
    parent = _parent(db)

    def boom(*_a, **_k):
        raise RuntimeError("no model")

    monkeypatch.setattr(run_manager, "start", boom)

    with pytest.raises(RuntimeError, match="no model"):
        await service.start_child(parent["id"], "Kid", "b", None)

    assert db.list_child_sessions(parent["id"]) == []
    assert service._session_locks == {} or not any(
        lock.locked() for lock in service._session_locks.values()
    )


# ── State and reports ────────────────────────────────────────────────────


async def test_state_follows_the_run_then_how_it_ended(service, db):
    parent = _parent(db)
    service.turns.hold("pending")
    row = await service.start_child(parent["id"], "Kid", "b", None)
    service.turns.gates[row["id"]] = service.turns.gates.pop("pending")
    service.turns.outcome[row["id"]] = "failed"
    # The gate is looked up when the lifecycle starts, on the next loop turn.
    assert service.children(parent["id"])[0]["state"] == "working"

    run_manager.get(row["id"]).handler = SimpleNamespace(
        waiting_on=lambda: "permission"
    )
    assert service.children(parent["id"])[0]["state"] == "waiting"

    await asyncio.sleep(0)
    service.turns.release(row["id"])
    await _settle()
    assert service.children(parent["id"])[0]["state"] == "failed"


async def test_a_finished_childs_answer_waits_as_its_report(service, db):
    parent = _parent(db)
    service.turns.hold(parent["id"])
    await service.start_turn(parent["id"], "typed by the user", by_parent=False)

    row = await service.start_child(parent["id"], "Kid", "b", None)
    await _settled(service)

    assert db.get_session(row["id"])["report_pending"] == 1
    assert service.children(parent["id"])[0]["report_pending"] is True
    assert service.report(row["id"], mark_read=False)["report"] == "answer from Kid"
    assert db.get_session(row["id"])["report_pending"] == 1, "a peek keeps it unread"


async def test_take_reports_hands_each_report_over_once(service, db):
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    db.add_message(child["id"], "assistant", "12 files", ends_turn=True)
    db.finish_session_run(child["id"], "done")
    db.add_pending_report(child["id"])

    first = service.take_reports(parent["id"])

    assert first == [
        {"id": child["id"], "title": "Kid", "state": "done", "report": "12 files"}
    ]
    assert service.take_reports(parent["id"]) == []
    assert db.get_session(child["id"])["report_pending"] == 0


async def test_a_report_carries_every_answer_the_parent_has_not_read(service, db):
    """A follow-up's answer must not replace the first answer."""
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    for answer in ("3 .py files", "1 .md file"):
        db.add_message(child["id"], "user", "q")
        db.add_message(child["id"], "assistant", answer, ends_turn=True)
        db.add_pending_report(child["id"])
    db.finish_session_run(child["id"], "done")

    (report,) = service.take_reports(parent["id"])

    assert report["report"] == "3 .py files\n\n1 .md file"
    assert service.report(child["id"])["report"] == "1 .md file", "then the latest"


async def test_an_idle_parent_is_woken_once_with_every_childs_report(service, db):
    parent = _parent(db)
    a = await service.start_child(parent["id"], "Alpha", "a", None)
    b = await service.start_child(parent["id"], "Beta", "b", None)
    service.turns.answers.update({a["id"]: "alpha found 3", b["id"]: "beta found 5"})
    await _settle()

    parent_turns = [t for t in service.turns.started if t[0] == parent["id"]]
    assert len(parent_turns) == 1, "one turn carrying both, not one per child"
    message = parent_turns[0][1]
    assert message.split("\n")[0] == REPORT_MARKER
    assert 'Report from chat "Alpha" (done):\nalpha found 3' in message
    assert 'Report from chat "Beta" (done):\nbeta found 5' in message
    assert db.get_messages(parent["id"])[0]["content"] == message
    assert all(not c["report_pending"] for c in service.children(parent["id"]))


async def test_a_parent_is_not_woken_while_a_child_still_works(service, db):
    parent = _parent(db)
    a = await service.start_child(parent["id"], "Alpha", "a", None)
    service.turns.hold("b")
    b = await service.start_child(parent["id"], "Beta", "b", None)
    service.turns.gates[b["id"]] = service.turns.gates.pop("b")
    for _ in range(50):
        await asyncio.sleep(0.005)

    assert db.get_session(a["id"])["report_pending"] == 1
    assert [t for t in service.turns.started if t[0] == parent["id"]] == []

    service.turns.release(b["id"])
    await _settle()
    assert len([t for t in service.turns.started if t[0] == parent["id"]]) == 1


async def test_a_busy_parent_gets_the_reports_when_its_turn_ends(service, db):
    parent = _parent(db)
    service.turns.hold(parent["id"])
    await service.start_turn(parent["id"], "typed by the user", by_parent=False)
    row = await service.start_child(parent["id"], "Kid", "b", None)
    for _ in range(50):
        await asyncio.sleep(0.005)
    assert len([t for t in service.turns.started if t[0] == parent["id"]]) == 1

    service.turns.release(parent["id"])
    await _settled(service)

    parent_turns = [t for t in service.turns.started if t[0] == parent["id"]]
    assert len(parent_turns) == 2 and REPORT_MARKER in parent_turns[1][1]
    assert db.get_session(row["id"])["report_pending"] == 0


async def test_a_turn_the_user_typed_into_a_child_does_not_wake_the_parent(service, db):
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    service.note_user_turn(child["id"])

    await service.start_turn(child["id"], "typed by the user", by_parent=False)
    await _settle()

    assert db.get_session(child["id"])["report_pending"] == 1, "it waits to be read"
    assert [t for t in service.turns.started if t[0] == parent["id"]] == []


async def test_wake_ups_stop_after_the_limit_until_the_user_types(service, db):
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    service._wakes[parent["id"]] = MAX_WAKES_WITHOUT_USER

    await service.start_turn(child["id"], "again", by_parent=True)
    await _settle()
    assert [t for t in service.turns.started if t[0] == parent["id"]] == []
    assert db.get_session(child["id"])["report_pending"] == 1

    service.note_user_turn(parent["id"])
    await service._wake(parent["id"])
    await _settle()
    assert len([t for t in service.turns.started if t[0] == parent["id"]]) == 1


# ── Messages and stop ────────────────────────────────────────────────────


async def test_a_message_to_an_idle_child_starts_a_marked_turn(service, db):
    parent = _parent(db)
    service.turns.hold(parent["id"])
    child = db.create_session(title="Kid", parent_session_id=parent["id"])

    delivered = await service.send(parent["id"], child["id"], "only .py files")
    await _settled(service)

    assert delivered == "new_turn"
    (turn,) = [t for t in service.turns.started if t[0] == child["id"]]
    assert turn[1].startswith(BRIEF_MARKER + "\nonly .py files")


async def test_a_message_joins_a_running_turn_that_can_take_it(
    service, db, monkeypatch
):
    parent = _parent(db)
    service.turns.hold("kid")
    row = await service.start_child(parent["id"], "Kid", "b", None)
    service.turns.gates[row["id"]] = service.turns.gates.pop("kid")
    taken = []
    monkeypatch.setattr(
        followups, "deliver", lambda sid, text: taken.append((sid, text)) or True
    )

    delivered = await service.send(parent["id"], row["id"], "narrow it")

    assert delivered == "running_turn"
    assert taken[0][0] == row["id"] and taken[0][1].startswith(BRIEF_MARKER)
    assert "narrow it" in taken[0][1]


async def test_a_message_the_running_turn_cannot_take_runs_next(
    service, db, monkeypatch
):
    parent = _parent(db)
    service.turns.hold(parent["id"])
    service.turns.hold("kid")
    row = await service.start_child(parent["id"], "Kid", "b", None)
    service.turns.gates[row["id"]] = service.turns.gates.pop("kid")
    monkeypatch.setattr(followups, "deliver", lambda sid, text: False)

    delivered = await service.send(parent["id"], row["id"], "narrow it")
    assert delivered == "after_current_turn"
    assert service.children(parent["id"])[0]["state"] == "working"

    await asyncio.sleep(0)
    service.turns.release(row["id"])
    await _settled(service)

    child_turns = [t for t in service.turns.started if t[0] == row["id"]]
    assert len(child_turns) == 2 and "narrow it" in child_turns[1][1]


async def test_a_message_that_misses_the_ending_turn_still_runs(
    service, db, monkeypatch
):
    """The child's turn ends while the message is on its way: it must not sit
    queued with nothing left to start it, reading as working for good."""
    parent = _parent(db)
    service.turns.hold(parent["id"])
    service.turns.hold("kid")
    row = await service.start_child(parent["id"], "Kid", "b", None)
    service.turns.gates[row["id"]] = service.turns.gates.pop("kid")
    await asyncio.sleep(0)
    loop = asyncio.get_running_loop()

    def deliver_too_late(sid, text):
        loop.call_soon_threadsafe(service.turns.release, sid)
        while run_manager.is_running(sid):
            time.sleep(0.01)
        return False

    monkeypatch.setattr(followups, "deliver", deliver_too_late)

    assert await service.send(parent["id"], row["id"], "narrow it") == (
        "after_current_turn"
    )
    await _settled(service)

    child_turns = [t for t in service.turns.started if t[0] == row["id"]]
    assert len(child_turns) == 2 and "narrow it" in child_turns[1][1]
    assert service._queued.get(row["id"]) in (None, [])
    assert service.children(parent["id"])[0]["state"] == "done"


async def test_a_queued_message_stays_queued_when_its_turn_cannot_start(
    service, db, monkeypatch
):
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    service._queued[child["id"]] = ["later"]

    async def busy(*_a, **_k):
        raise SessionHostError("busy with another turn")

    monkeypatch.setattr(service, "start_turn", busy)

    with pytest.raises(SessionHostError):
        await service._start_queued(child["id"])

    assert service._queued[child["id"]] == ["later"]


async def test_a_stopped_server_leaves_no_host_behind(service, db, monkeypatch):
    """After shutdown the database is closed: an agent built later in this
    process must get no host rather than one that reads a closed database."""
    monkeypatch.setattr(module, "child_sessions", service)
    parent = _parent(db)
    assert host_for(parent["id"]) is not None

    service.shut_down(ChatDatabase(":memory:"))
    assert host_for(parent["id"]) is not None, "another server's shutdown"
    service.shut_down(db)

    assert host_for(parent["id"]) is None
    service.on_run_finished(db, parent["id"])  # and a late turn is ignored
    service.configure(db, {}, asyncio.get_running_loop())


async def test_a_turn_of_another_database_is_not_followed(service, db):
    """One process can hold several server instances (tests do): a turn that ran
    on another one's database must not be read through this one's."""
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    other = ChatDatabase(":memory:")
    try:
        service.on_run_finished(other, child["id"])
    finally:
        other.close()

    assert db.get_session(child["id"])["report_pending"] == 0


async def test_a_turn_cancelled_while_it_waited_in_line_still_reports(db, monkeypatch):
    """The real turn lifecycle, stopped before it reached the model: the hook
    that returns a child's report runs on that path too."""
    from gaia.ui import turn_queue as turn_queue_module
    from gaia.ui.models import ChatRequest

    class _CancelledSlot:
        waiting_since = 0.0

        def __init__(self, *_a, **_k):
            pass

        async def acquire(self, **_k):
            raise turn_queue_module.TurnCancelled()

        def close(self):
            pass

    svc = ChildSessions()
    svc.configure(db, {}, asyncio.get_running_loop())
    monkeypatch.setattr(module, "child_sessions", svc)
    monkeypatch.setattr(helpers, "turn_takes_the_line", lambda *a, **k: True)
    monkeypatch.setattr(turn_queue_module, "TurnSlot", _CancelledSlot)
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    db.begin_turn(child["id"], "brief")
    run = SimpleNamespace(emit=lambda data: None, slot=None)

    await helpers._run_chat_lifecycle(
        run, db, child, ChatRequest(session_id=child["id"], message="brief")
    )

    assert db.get_session(child["id"])["report_pending"] == 1
    assert db.get_session(child["id"])["last_run_status"] == "stopped"
    assert svc.report(child["id"], mark_read=False)["report"] == "Cancelled."
    svc._wakes[parent["id"]] = MAX_WAKES_WITHOUT_USER  # no wake-up after the test
    await _settle()


def test_reading_a_report_marks_exactly_what_it_read(db):
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])
    for answer in ("one", "two", "three"):
        db.add_message(child["id"], "assistant", answer, ends_turn=True)
    db.add_pending_report(child["id"])
    db.add_pending_report(child["id"])

    assert db.read_report(child["id"], mark_read=False) == ["two", "three"]
    assert db.read_report(child["id"], mark_read=True) == ["two", "three"]
    assert db.read_report(child["id"], mark_read=True) == ["three"]
    assert db.get_session(child["id"])["report_pending"] == 0


async def test_a_session_that_is_not_your_child_is_refused(service, db):
    parent = _parent(db)
    stranger = db.create_session(title="Someone else's")

    with pytest.raises(SessionHostError, match="not a session you started"):
        await service.send(parent["id"], stranger["id"], "hi")


async def test_stop_cancels_the_run_and_drops_queued_messages(service, db, monkeypatch):
    parent = _parent(db)
    service.turns.hold("kid")
    row = await service.start_child(parent["id"], "Kid", "b", None)
    service.turns.gates[row["id"]] = service.turns.gates.pop("kid")
    service._queued[row["id"]] = ["later"]
    cancelled = SimpleNamespace(set=lambda: stopped.append("flag"))
    stopped = []
    handler = SimpleNamespace(
        cancelled=cancelled,
        close_active_relay_response=lambda: stopped.append("relay"),
    )
    monkeypatch.setitem(helpers._active_sse_handlers, row["id"], handler)

    assert service.stop(row["id"]) is True
    assert stopped == ["flag", "relay"] and row["id"] not in service._queued
    assert service.stop("nothing-running") is False


# ── Endpoints ────────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch):
    app = create_app(db_path=":memory:")
    svc = ChildSessions()
    svc.configure(app.state.db, app.state.session_locks, None)
    turns = _Turns(svc)
    monkeypatch.setattr(helpers, "_run_chat_lifecycle", turns.lifecycle)
    monkeypatch.setattr(helpers, "turn_takes_the_line", lambda *a, **k: False)
    for target in (
        "gaia.ui.routers.sessions",
        "gaia.ui.routers.chat",
        "gaia.ui.server",
    ):
        monkeypatch.setattr(f"{target}.child_sessions", svc)
    monkeypatch.setattr(module, "child_sessions", svc)
    # No lifespan: startup would launch the server's background services, which
    # outlive the test in this process.
    test_client = TestClient(app)
    test_client.turns = turns
    yield test_client
    session_permissions.reset_all()


def test_children_endpoints_start_list_and_report(client):
    parent = client.post("/api/sessions", json={"title": "Main chat"}).json()
    assert parent["parent_session_id"] is None and parent["report_pending"] is False

    started = client.post(
        f"/api/sessions/{parent['id']}/children",
        json={"title": "  Count   files ", "brief": "count the files in src"},
    )
    assert started.status_code == 200, started.text
    child = started.json()
    assert child["title"] == "Count files" and child["state"] in ("working", "done")

    listed = client.get(f"/api/sessions/{parent['id']}/children").json()["sessions"]
    assert [c["id"] for c in listed] == [child["id"]]

    in_list = {s["id"]: s for s in client.get("/api/sessions").json()["sessions"]}
    assert in_list[child["id"]]["parent_session_id"] == parent["id"]

    report = client.get(f"/api/sessions/{child['id']}/report").json()
    assert report["id"] == child["id"] and "state" in report
    first = client.get(f"/api/sessions/{child['id']}/messages").json()["messages"][0]
    assert first["role"] == "user" and first["content"].startswith(BRIEF_MARKER)


@pytest.mark.parametrize(
    "body,status",
    [
        ({"title": " ", "brief": "b"}, 409),
        ({"title": "A", "brief": " "}, 409),
        ({"title": "A"}, 422),
    ],
)
def test_a_bad_child_request_is_refused(client, body, status):
    parent = client.post("/api/sessions", json={"title": "Main chat"}).json()
    response = client.post(f"/api/sessions/{parent['id']}/children", json=body)
    assert response.status_code == status
    assert client.get(f"/api/sessions/{parent['id']}/children").json()["sessions"] == []


def test_unknown_sessions_are_404(client):
    assert client.get("/api/sessions/nope/children").status_code == 404
    assert client.get("/api/sessions/nope/report").status_code == 404
    assert (
        client.post(
            "/api/sessions/nope/children", json={"title": "A", "brief": "b"}
        ).status_code
        == 404
    )
    assert (
        client.post("/api/sessions/nope/message", json={"message": "m"}).status_code
        == 404
    )


def test_only_a_started_session_takes_a_session_message(client):
    parent = client.post("/api/sessions", json={"title": "Main chat"}).json()

    refused = client.post(
        f"/api/sessions/{parent['id']}/message", json={"message": "m"}
    )

    assert refused.status_code == 400
    assert "/api/chat/send" in refused.json()["detail"]


def test_a_child_cannot_start_children_over_the_api(client):
    parent = client.post("/api/sessions", json={"title": "Main chat"}).json()
    child = client.post(
        f"/api/sessions/{parent['id']}/children", json={"title": "Kid", "brief": "b"}
    ).json()

    refused = client.post(
        f"/api/sessions/{child['id']}/children",
        json={"title": "Grandkid", "brief": "b"},
    )

    assert refused.status_code == 409
    assert "cannot start sessions of its own" in refused.json()["detail"]


# ── Groups, and an agent filing the user's chats ─────────────────────────


def test_an_existing_database_gains_the_group_column(tmp_path):
    path = tmp_path / "chat.db"
    ChatDatabase(str(path)).close()
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE sessions DROP COLUMN group_name")
    conn.commit()
    conn.close()

    database = ChatDatabase(str(path))
    try:
        created = database.create_session(title="Old")
        assert database.set_session_group(created["id"], "Work")
        assert database.get_session(created["id"])["group_name"] == "Work"
    finally:
        database.close()


def test_a_group_is_set_cleared_and_renamed_without_touching_recency(db):
    a = db.create_session(title="A")
    b = db.create_session(title="B")
    stamp = db.get_session(a["id"])["updated_at"]

    db.set_session_group(a["id"], "Work")
    db.set_session_group(b["id"], "Work")
    assert db.rename_session_group("Work", "Office") == 2
    assert db.get_session(a["id"])["group_name"] == "Office"
    assert db.get_session(a["id"])["updated_at"] == stamp

    db.set_session_group(a["id"], None)
    assert db.get_session(a["id"])["group_name"] is None
    assert db.rename_session_group("Office", None) == 1
    assert db.get_session(b["id"])["group_name"] is None


async def test_the_host_lists_chats_without_private_or_automated_ones(service, db):
    this = _parent(db, private=True)
    plain = db.create_session(title="Plain")
    db.set_session_group(plain["id"], "Work")
    db.set_session_pinned(plain["id"], True)
    secret = db.create_session(title="Secret")
    db.update_session(secret["id"], private=True)
    db.create_session(title="Nightly", kind="scheduled")
    kid = db.create_session(title="Kid", parent_session_id=this["id"])
    host = UiSessionHost(this["id"], service)

    rows = {r["id"]: r for r in host.chats()}

    assert set(rows) == {this["id"], plain["id"], kid["id"]}
    assert rows[this["id"]]["current"] is True
    assert rows[plain["id"]] == {
        "id": plain["id"],
        "title": "Plain",
        "group": "Work",
        "pinned": True,
        "state": "stopped",
        "current": False,
        "started_by": None,
    }
    assert rows[kid["id"]]["started_by"] == this["id"]


async def test_the_host_files_only_chats_it_lists(service, db):
    this = _parent(db)
    plain = db.create_session(title="Plain")
    secret = db.create_session(title="Secret")
    db.update_session(secret["id"], private=True)
    host = UiSessionHost(this["id"], service)

    host.set_group(plain["id"], "Work")
    host.set_pinned(plain["id"], True)
    host.rename_chat(this["id"], "Renamed")

    assert db.get_session(plain["id"])["group_name"] == "Work"
    assert db.get_session(plain["id"])["pinned"] == 1
    renamed = db.get_session(this["id"])
    assert renamed["title"] == "Renamed" and renamed["title_is_custom"] == 1
    for call in (
        lambda: host.set_group(secret["id"], "Work"),
        lambda: host.set_pinned(secret["id"], True),
        lambda: host.rename_chat(secret["id"], "Seen"),
    ):
        with pytest.raises(SessionHostError):
            call()
    untouched = db.get_session(secret["id"])
    assert untouched["title"] == "Secret" and not untouched["group_name"]


def test_the_group_endpoint_files_a_chat_and_lists_it(client):
    chat = client.post("/api/sessions", json={"title": "Main chat"}).json()
    assert chat["group"] is None

    moved = client.put(
        f"/api/sessions/{chat['id']}/group", json={"group": "  Home   admin "}
    )
    assert moved.status_code == 200 and moved.json()["group"] == "Home admin"
    listed = client.get("/api/sessions").json()["sessions"]
    assert [s["group"] for s in listed if s["id"] == chat["id"]] == ["Home admin"]

    cleared = client.put(f"/api/sessions/{chat['id']}/group", json={"group": ""})
    assert cleared.json()["group"] is None


def test_the_group_endpoint_refuses_what_it_cannot_file(client):
    chat = client.post("/api/sessions", json={"title": "Main chat"}).json()
    kid = client.post(
        f"/api/sessions/{chat['id']}/children", json={"title": "Kid", "brief": "b"}
    ).json()

    assert (
        client.put("/api/sessions/nope/group", json={"group": "X"}).status_code == 404
    )
    long_name = client.put(
        f"/api/sessions/{chat['id']}/group", json={"group": "g" * 41}
    )
    assert long_name.status_code == 400 and "40" in long_name.json()["detail"]
    child = client.put(f"/api/sessions/{kid['id']}/group", json={"group": "X"})
    assert child.status_code == 400 and "started it" in child.json()["detail"]


def test_a_group_is_renamed_and_emptied_over_http(client):
    ids = [client.post("/api/sessions", json={"title": t}).json()["id"] for t in "AB"]
    for sid in ids:
        client.put(f"/api/sessions/{sid}/group", json={"group": "Work"})

    renamed = client.put(
        "/api/session-groups", json={"name": "Work", "new_name": "Office"}
    )
    assert renamed.json() == {"changed": 2}
    emptied = client.put("/api/session-groups", json={"name": "Office"})
    assert emptied.json() == {"changed": 2}
    assert client.put("/api/session-groups", json={"name": " "}).status_code == 400
    groups = {s["group"] for s in client.get("/api/sessions").json()["sessions"]}
    assert groups == {None}


async def test_a_pile_of_eval_runs_does_not_hide_the_users_chats(service, db):
    """The cap counts chats the agent may file, not every row in the table."""
    this = _parent(db)
    old = db.create_session(title="Old chat")
    for i in range(MAX_LISTED_CHATS + 5):
        db.create_session(title=f"Eval: {i}", kind="eval")
    host = UiSessionHost(this["id"], service)

    assert {r["id"] for r in host.chats()} == {this["id"], old["id"]}
    host.set_pinned(old["id"], True)
    assert db.get_session(old["id"])["pinned"] == 1


async def test_a_chat_past_the_cap_is_still_filed_by_id(service, db):
    this = _parent(db)
    oldest = db.create_session(title="Oldest")
    for i in range(MAX_LISTED_CHATS):
        db.create_session(title=f"Chat {i}")
    host = UiSessionHost(this["id"], service)

    rows = host.chats()
    assert len(rows) == MAX_LISTED_CHATS
    assert oldest["id"] not in {r["id"] for r in rows}
    host.set_group(oldest["id"], "Archive")
    assert db.get_session(oldest["id"])["group_name"] == "Archive"


async def test_an_eval_run_can_name_itself_but_is_not_listed_to_others(service, db):
    run = db.create_session(title="Eval: tidy", kind="eval")
    chat = _parent(db)

    own = UiSessionHost(run["id"], service).chats()
    others = UiSessionHost(chat["id"], service).chats()

    assert [r["id"] for r in own if r["current"]] == [run["id"]]
    assert run["id"] not in {r["id"] for r in others}


# ── The words the model reads ────────────────────────────────────────────


async def test_the_agent_ui_calls_them_chats_in_every_note_it_writes(service, db):
    """The model repeats the notes' words, and the Agent UI says "chat"."""
    parent = _parent(db)
    row = await service.start_child(parent["id"], "Kid", "count the files", None)
    await _settle()
    await service.send(parent["id"], row["id"], "also the tests")
    await _settle()

    notes = [m["content"] for m in db.get_messages(row["id"]) if m["role"] == "user"]
    assert len(notes) == 2
    brief, followup = notes
    woken = [t[1] for t in service.turns.started if t[0] == parent["id"]]
    assert (
        'the GAIA chat "Main chat"' in brief
        and "session" not in brief.split("\n", 1)[1]
    )
    assert 'the GAIA chat "Main chat"' in followup
    assert woken and 'Report from chat "Kid"' in woken[0]
    assert "written by chats you started" in woken[0]
    assert UiSessionHost(parent["id"], service).noun == "chat"


# ── Review fixes ─────────────────────────────────────────────────────────


async def test_the_delivery_task_is_held_until_it_is_done(service, db, monkeypatch):
    """A bare create_task can be collected while it waits on the session's lock."""
    held = []
    real = helpers._spawn_background

    def spawn(coro):
        task = real(coro)
        held.append(task)
        return task

    monkeypatch.setattr(helpers, "_spawn_background", spawn)
    parent = _parent(db)
    child = db.create_session(title="Kid", parent_session_id=parent["id"])

    service.on_run_finished(db, child["id"])

    assert len(held) == 1 and held[0] in helpers._background_tasks
    await _settle()
    assert held[0].done() and held[0] not in helpers._background_tasks


async def test_a_wake_leaves_the_answer_the_user_asked_a_child_for(service, db):
    parent = _parent(db)
    typed = db.create_session(title="Typed into", parent_session_id=parent["id"])
    asked = db.create_session(title="Asked by parent", parent_session_id=parent["id"])
    service.note_user_turn(typed["id"])
    await service.start_turn(typed["id"], "typed by the user", by_parent=False)
    await _settle()

    await service.start_turn(asked["id"], "from the parent", by_parent=True)
    await _settle()

    woken = [t for t in service.turns.started if t[0] == parent["id"]]
    assert len(woken) == 1
    assert "Asked by parent" in woken[0][1] and "Typed into" not in woken[0][1]
    assert db.get_session(typed["id"])["report_pending"] == 1, "still waits to be read"
    assert db.get_session(asked["id"])["report_pending"] == 0
    # Asking for the reports takes that one too.
    assert [r["title"] for r in service.take_reports(parent["id"])] == ["Typed into"]


def test_a_group_keeps_its_spelling_whatever_case_is_typed(db):
    a = db.create_session(title="A")
    b = db.create_session(title="B")
    c = db.create_session(title="C")
    db.set_session_group(a["id"], "Work")
    db.set_session_group(b["id"], "work")
    db.set_session_group(c["id"], "Play")

    assert db.get_session(b["id"])["group_name"] == "Work"
    # Changing only the case of a group renames it; merging into another keeps that one's spelling.
    assert db.rename_session_group("Work", "WORK") == 2
    assert db.get_session(a["id"])["group_name"] == "WORK"
    assert db.rename_session_group("Play", "work") == 1
    assert db.get_session(c["id"])["group_name"] == "WORK"
