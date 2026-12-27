# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A desktop question can wait for an attached upload without owning the reader."""

import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from gaia.llm import cloud_providers, context_choice
from gaia.ui import _chat_helpers as chat
from gaia.ui.agent_loop import agent_loop
from gaia.ui.database import ChatDatabase
from gaia.ui.routers import chat as route
from gaia.ui.routers import documents
from gaia.ui.run_manager import run_manager
from gaia.ui.security import ApiTokenMiddleware
from gaia.ui.sidecar import documents as native
from gaia.ui.turn_queue import turn_queue

from .test_document_dispatch import backend, eventually, library  # noqa: F401

pytestmark = pytest.mark.asyncio


def events(response):
    assert response.status_code == 200, response.text
    return [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


@pytest_asyncio.fixture
async def reading(library, backend, monkeypatch):  # noqa: F811
    """Real upload, session, authenticated SSE route and relay. Script both readers."""
    lib = library
    original = lib.index
    lib.gate = asyncio.Event()
    lib.reading = asyncio.Event()
    lib.bodies = []
    lib.index_error = None
    lib.capabilities = lambda: lib.version["capabilities"]

    async def index(*args, **kwargs):
        lib.reading.set()
        await asyncio.wait_for(lib.gate.wait(), 10)
        if lib.index_error:
            raise lib.index_error
        return await original(*args, **kwargs)

    def stream(body, **_kwargs):
        lib.bodies.append(body)
        yield {"type": "final", "answer": "The book is ready."}

    proxy = SimpleNamespace(
        agent_id="gaia",
        capabilities=lambda: lib.capabilities(),
        list_grants=lambda _: {},
        set_bypass=lambda *_: {},
        set_internet=lambda *_: {},
        init=lambda: (200, {}),
        query_stream=stream,
    )
    lib.proxy = proxy
    lib.handle = SimpleNamespace(
        api_version="2.27",
        pid=117,
        mode="user",
        agent_id="gaia",
        base_url="http://127.0.0.1:2",
        proxy=lambda **_: proxy,
    )

    async def no_title(**_):
        return None

    get = httpx.AsyncClient.get

    async def local_get(client, url, **kwargs):
        if url.endswith(("/stats", "/health")):
            return httpx.Response(200, json={})
        assert url.endswith("/v1/gaia/version")
        return await get(client, url, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "get", local_get)
    monkeypatch.setattr(lib, "index", index)
    monkeypatch.setattr(documents, "_QUICK_INDEX_S", 0.01)
    monkeypatch.setattr(native.daemon_client, "acquire_handle", lambda _: lib.handle)
    monkeypatch.setattr(route, "_server_mod", lambda: chat)
    monkeypatch.setattr(chat, "_maybe_update_session_title", no_title)
    monkeypatch.setattr(chat, "turn_ended", lambda: None)
    monkeypatch.setattr(chat, "wait_for_warm_up", lambda **_: None)
    monkeypatch.setattr(chat, "_load_for_sidecar_turn", lambda *_: None)
    monkeypatch.setattr(chat, "_refuse_lost_model", lambda *_: False)
    monkeypatch.setattr(chat, "_refuse_turn_on_stopped_users_server", lambda: None)
    monkeypatch.setattr(chat, "_auto_reviewer", lambda *_: None)
    lib.resolve_model = chat.resolve_session_model
    monkeypatch.setattr(chat, "resolve_session_model", lambda *_: (None, None))
    monkeypatch.setattr(agent_loop, "notify_user_message", lambda _: None)

    app = FastAPI()
    app.include_router(route.router)
    app.add_middleware(ApiTokenMiddleware)
    app.state.ui_api_token = "test-ui"
    app.state.session_locks = {}
    app.state.document_dispatch = backend
    app.state.db = lib.db
    lib.backend = backend
    headers = {"x-gaia-client": "agent-ui", "Authorization": "Bearer test-ui"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1",
        headers=headers,
        trust_env=False,
    ) as client:
        lib.client = client
        uploaded = await lib.call()
        assert uploaded.status_code == 200
        assert uploaded.json()["indexing_status"] == "indexing"
        lib.doc = uploaded.json()["id"]
        await asyncio.wait_for(lib.reading.wait(), 2)
        lib.worker = lib.app.state.indexing_tasks[lib.doc]
        lib.session = lib.db.create_session(document_ids=[lib.doc])
        lib.sid = lib.session["id"]

        async def ask(sid=None, **kwargs):
            return await client.post(
                "/api/chat/send",
                json={"session_id": sid or lib.sid, "message": "What is in the book?"},
                **kwargs,
            )

        lib.ask = ask
        try:
            yield lib
        finally:
            lib.gate.set()
            lib.release.set()
            await asyncio.gather(lib.worker, return_exceptions=True)
            await eventually(lambda: not run_manager.is_running(lib.sid))


async def waiting(lib):
    task = asyncio.create_task(lib.ask())
    await eventually(lambda: lib.sid in chat._active_sse_handlers)
    assert not lib.bodies
    assert not turn_queue.locked()
    return task


async def test_only_original_paths_reach_the_native_turn_after_indexing(reading):
    lib = reading
    lib.release.clear()
    question = await waiting(lib)
    assert not lib.db._conn.in_transaction
    with closing(ChatDatabase()) as other:
        other.create_session(title="Other chat can still write")
    lib.gate.set()
    result = events(await asyncio.wait_for(question, 8))
    assert result[0]["phase"] == "document_status"
    assert result[-1]["type"] == "done" and not result[-1].get("failed"), result
    assert len(lib.bodies) == 1
    body = lib.bodies[0]
    assert body["session_id"] == lib.sid
    assert body["documents"] == [str(lib.file)]
    assert body["surface"] == "agent_ui"
    assert body["document_revisions"] == [
        {
            "document_id": lib.doc,
            "path": str(lib.file),
            "revision": lib.backend.progress(lib.doc).revision,
        }
    ]
    assert str(lib.file) in body["allowed_paths"]
    assert str(lib.file.parent) not in body["allowed_paths"]
    assert len(lib.sources) == 1
    assert lib.sources[0][0].name not in repr((body, result))
    assert lib.grants()[0]["lease"] not in repr((body, result))
    assert [action for action, _ in lib.posts] == ["prepare"]


@pytest.mark.parametrize("reason", ["stop", "timeout"])
async def test_only_the_waiting_question_stops(reading, reason, monkeypatch):
    lib = reading
    if reason == "timeout":
        monkeypatch.setattr(native, "_QUESTION_SECONDS", 0.3)
    first = await waiting(lib)
    if reason == "stop":
        response = await lib.client.post(
            "/api/chat/cancel", json={"session_id": lib.sid}
        )
        assert response.json()["cancelled"]
    done = events(await asyncio.wait_for(first, 3))[-1]
    if reason == "stop":
        assert done["cancelled"]
    else:
        assert done["failed"] and done["retryable"]
        assert "Still indexing" in done["content"]
    assert not lib.worker.done() and not lib.posts and not lib.bodies
    saved = lib.db.get_messages(lib.sid)[-1]
    assert saved["role"] == "assistant"
    assert saved["failed" if reason == "timeout" else "stopped"]

    monkeypatch.setattr(native, "_QUESTION_SECONDS", 10)
    other = lib.db.create_session(document_ids=[lib.doc])["id"]
    second = asyncio.create_task(lib.ask(other))
    await eventually(lambda: other in chat._active_sse_handlers)
    lib.gate.set()
    assert events(await second)[-1]["content"] == "The book is ready."
    assert len(lib.sources) == len(lib.bodies) == 1
    assert lib.bodies[0]["session_id"] == other
    [managed] = lib.bodies[0]["document_revisions"]
    assert managed["document_id"] == lib.doc
    assert managed["revision"] == lib.backend.progress(lib.doc).revision


@pytest.mark.parametrize(
    "change",
    [
        "detached",
        "private",
        "agent",
        "withheld",
        "added",
        "replaced",
        "disabled",
        "restart",
        "failed",
        "cancelled",
        "peer",
        "path_scope",
        "direct_instance",
        "old_query_host",
        "malformed_query_host",
        "direct_pid",
        "late_detach",
    ],
)
async def test_changed_or_failed_upload_stops_the_turn_without_a_path(
    reading, change, monkeypatch
):
    lib = reading
    db = lib.db
    question = await waiting(lib)
    upload = db.pending_uploads(lib.sid)[lib.doc]
    if change == "detached":
        with closing(ChatDatabase()) as other:
            other.detach_document(lib.sid, lib.doc)
    elif change == "private":
        db.update_session(lib.sid, private=True)
    elif change == "agent":
        db.update_session(lib.sid, agent_type="other")
    elif change == "withheld":
        db.set_session_environment(
            lib.sid, folders=[], withheld=[str(lib.file)], internet_off=False
        )
    elif change == "added":
        extra = db.add_document(
            "other.txt", str(lib.file.parent / "other.txt"), "other"
        )
        db.attach_document(lib.sid, extra["id"])
    elif change == "replaced":
        lib.file.write_text("Changed the original file", encoding="utf-8")
    elif change == "disabled":
        lib.enabled = False
    elif change == "restart":
        lib.instance = "b" * 32
    elif change == "failed":
        lib.index_error = ValueError("Unreadable " + str(upload.path))
    elif change == "cancelled":
        await documents.cancel_indexing(lib.doc, db, lib.app.state.indexing_tasks)
    elif change == "peer":
        with closing(ChatDatabase()) as peer:
            peer.update_document_status(lib.doc, "complete", chunk_count=7)
    elif change == "path_scope":
        monkeypatch.setenv("GAIA_ALLOWED_PATHS", str(lib.file.parent))
    elif change in ("old_query_host", "malformed_query_host"):
        capabilities = lib.version["capabilities"]
        if change == "old_query_host":
            capabilities.pop("document_revisions_v1")
        else:
            capabilities["document_revisions_v1"] = "true"
        lib.capabilities = lambda: capabilities
    elif change == "direct_instance":
        lib.capabilities = lambda: {
            **lib.version["capabilities"],
            "document_preparation_host": "b" * 32,
        }
    elif change == "direct_pid":
        lib.handle.pid += 1
    else:
        monkeypatch.setattr(
            chat,
            "_load_for_sidecar_turn",
            lambda *_: db.detach_document(lib.sid, lib.doc),
        )
    lib.gate.set()
    result = events(await asyncio.wait_for(question, 8))
    assert not lib.bodies
    last = result[-1]
    assert last["type"] == "done" and last["failed"] and last["retryable"], result
    assert "ask again" in last["content"]
    if change in ("failed", "cancelled"):
        assert change in last["content"]
    saved = db.get_messages(lib.sid)[-1]["content"]
    assert "ask again" in saved
    assert str(lib.file.parent) not in repr(result) + saved
    assert upload.path.name not in repr(result) + saved
    assert upload.lease not in repr(result) + saved
    assert not turn_queue.locked()


@pytest.mark.parametrize(
    "source", ["other_session", "other_client", "forwarded", "unauthenticated"]
)
async def test_only_a_local_authenticated_desktop_turn_for_this_file_waits(
    reading, source
):
    lib = reading
    headers = {}
    sid = lib.sid
    if source == "other_session":
        sid = lib.db.create_session()["id"]
    elif source == "other_client":
        headers["x-gaia-client"] = "cli"
    elif source == "forwarded":
        headers["x-forwarded-for"] = "192.0.2.1"
    else:
        headers["authorization"] = "Bearer wrong"
    result = await asyncio.wait_for(lib.ask(sid, headers=headers), 8)
    assert not lib.worker.done()
    if source == "unauthenticated":
        assert result.status_code == 401
        assert not lib.bodies
        return
    assert events(result)[-1]["content"] == "The book is ready."
    assert lib.reads == 1
    assert len(lib.bodies) == 1 and not lib.bodies[0]["documents"]


async def test_private_unrelated_and_unmanaged_work_are_excluded(reading):
    lib = reading
    db, owner = lib.db, lib.backend
    assert owner.question(db, lib.session, "other") is None
    for options in ({"private": True}, {"kind": "eval"}, {"agent_type": "other"}):
        session = db.create_session(document_ids=[lib.doc], **options)
        assert owner.question(db, session, "gaia") is None
    with closing(ChatDatabase()) as peer:
        assert owner.question(peer, lib.session, "gaia") is None
    db.set_session_environment(
        lib.sid, folders=[], withheld=[str(lib.file)], internet_off=False
    )
    assert owner.question(db, lib.session, "gaia") is None
    for state in ("pending", "indexing", "cancelled"):
        ordinary = db.add_document(
            "ordinary.txt", str(lib.file.parent / "ordinary.txt"), "ordinary"
        )
        db.update_document_status(ordinary["id"], state)
        unrelated = db.create_session(document_ids=[ordinary["id"]])
        assert owner.question(db, unrelated, "gaia") is None
    assert lib.reads == 1 and not lib.posts


@pytest.mark.parametrize("case", ["ready", "withdrawn", "other_host"])
async def test_ready_companion_from_another_backend_is_pinned_without_ownership(
    reading, monkeypatch, case
):
    from .test_document_preparation import _add

    lib = reading
    other = lib.file.parent / "companion.txt"
    other.write_text("Second book", encoding="utf-8")
    ready = []

    async def indexed(*_args, **_kwargs):
        return 5

    capabilities = lib.version["capabilities"]
    if case == "other_host":
        capabilities["document_preparation_host"] = "b" * 32
    with closing(ChatDatabase()) as peer:
        peer.configure_document_preparation(
            agent_id="gaia",
            harness="gaiacpp",
            capabilities=capabilities,
            ready=ready.append,
        )
        with monkeypatch.context() as patch:
            patch.setattr(documents, "_QUICK_INDEX_S", 3)
            patch.setattr(
                documents,
                "_server_mod",
                lambda: SimpleNamespace(_index_document=indexed),
            )
            await _add(peer, other)
        [grant] = ready
        lib.db.attach_document(lib.sid, grant.document_id)
        if case == "other_host":
            response = await lib.ask()
            assert response.status_code == 400
            assert "Documents" in response.json()["detail"]
            assert not lib.bodies and grant.lease not in response.text
            return
        question = await waiting(lib)
        assert not lib.backend.withdraw(grant.document_id, grant.revision)
        if case == "withdrawn":
            peer.document_preparations.cancel(grant)
        lib.gate.set()
        done = events(await question)[-1]
        if case == "withdrawn":
            assert done["failed"] and done["retryable"] and not lib.bodies
        else:
            assert done["content"] == "The book is ready."
            assert {
                "document_id": grant.document_id,
                "revision": grant.revision,
                "path": str(other),
            } in lib.bodies[0]["document_revisions"]
            assert grant.lease not in repr(lib.bodies)
            assert peer.current_preparation(grant, session_id=lib.sid)


async def test_an_ordinary_companion_has_no_preparation_revision(reading):
    lib = reading
    other = lib.file.parent / "ordinary.txt"
    other.write_text("Already indexed", encoding="utf-8")
    companion = lib.db.add_document(other.name, str(other), "ordinary")
    lib.db.update_document_status(companion["id"], "complete", chunk_count=1)
    lib.db.attach_document(lib.sid, companion["id"])
    question = await waiting(lib)
    lib.gate.set()
    assert events(await question)[-1]["content"] == "The book is ready."
    [body] = lib.bodies
    assert set(body["documents"]) == {str(lib.file), str(other)}
    assert body["document_revisions"] == [
        {
            "document_id": lib.doc,
            "path": str(lib.file),
            "revision": lib.backend.progress(lib.doc).revision,
        }
    ]


async def test_two_pending_files_both_settle_before_the_same_turn(reading, monkeypatch):
    lib = reading
    other = lib.file.parent / "second.txt"
    other.write_text("Other chapter", encoding="utf-8")
    second_gate = asyncio.Event()
    original = lib.index

    async def second_index(*args, **kwargs):
        await asyncio.wait_for(second_gate.wait(), 6)
        return await original(*args, **kwargs)

    monkeypatch.setattr(lib, "index", second_index)
    second = (await lib.call(other)).json()["id"]
    lib.db.attach_document(lib.sid, second)
    question = await waiting(lib)
    try:
        lib.gate.set()
        await eventually(lambda: lib.backend.progress(lib.doc))
        assert not question.done() and not lib.bodies
        assert not lib.db._conn.in_transaction
    finally:
        second_gate.set()
    assert events(await question)[-1]["content"] == "The book is ready."
    assert len(lib.sources) == 2
    assert set(lib.bodies[0]["documents"]) == {str(lib.file), str(other)}
    assert sorted(a for a, _ in lib.posts if a == "prepare") == ["prepare", "prepare"]


async def test_reindex_can_wait_on_the_new_bytes_only(reading):
    lib = reading
    lib.gate.set()
    await eventually(lambda: lib.backend.progress(lib.doc))
    old = lib.backend.progress(lib.doc).revision
    lib.gate.clear()
    lib.reading.clear()
    lib.file.write_text("New and longer edition", encoding="utf-8")
    replacement = asyncio.create_task(lib.call(retry=lib.doc))
    try:
        await asyncio.wait_for(lib.reading.wait(), 3)
        question = await waiting(lib)
        assert lib.db.pending_uploads(lib.sid)[lib.doc].revision > old
    finally:
        lib.gate.set()
        assert (await replacement).status_code == 200
    assert events(await question)[-1]["content"] == "The book is ready."
    assert len(lib.sources) == 2 and lib.sources[-1][1] == lib.file.read_bytes()
    assert lib.bodies[0]["documents"] == [str(lib.file)]


@pytest.mark.parametrize("change", ["withdraw", "failed", "retry", "detach"])
async def test_rechecks_the_exact_grant_after_waiting_for_the_model(reading, change):
    lib = reading
    if change == "failed":
        lib.release.clear()
        lib.replies = [(200, {"state": "failed", "source_closed": True})]
    question = await waiting(lib)
    await turn_queue.acquire("another-chat")
    try:
        lib.gate.set()
        await eventually(lambda: turn_queue.position(lib.sid))
        lib.release.set()
        await eventually(
            lambda: lib.backend.progress(lib.doc).state in {"ready", "failed"}
        )
        old = lib.backend.progress(lib.doc).revision
        if change == "withdraw":
            assert lib.backend.withdraw(lib.doc, old)
        elif change == "retry":
            await lib.add(retry=lib.doc)
            assert lib.backend.progress(lib.doc).revision > old
        elif change == "detach":
            lib.db.detach_document(lib.sid, lib.doc)
    finally:
        turn_queue.release()
    result = events(await question)
    assert not lib.bodies
    assert "ask again" in result[-1]["content"]
    assert result[-1]["failed"] and result[-1]["retryable"]
    saved = lib.db.get_messages(lib.sid)[-1]
    assert saved["failed"] and saved["retryable"]
    assert not turn_queue.locked()


async def test_discovery_wait_can_stop_without_cancelling_the_upload(
    reading, monkeypatch
):
    lib = reading
    probing = asyncio.Event()

    async def blocked():
        probing.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(lib.backend, "_discover", blocked)
    question = await waiting(lib)
    await asyncio.wait_for(probing.wait(), 3)
    assert not lib.db._conn.in_transaction
    assert run_manager.cancel(lib.sid)
    done = events(await asyncio.wait_for(question, 2))[-1]
    assert done["cancelled"]
    assert not lib.worker.done()


async def test_detaching_during_a_long_read_does_not_wait_for_its_completion(reading):
    lib = reading
    question = await waiting(lib)
    lib.db.detach_document(lib.sid, lib.doc)
    done = events(await asyncio.wait_for(question, 3))[-1]
    assert done["failed"] and "ask again" in done["content"]
    assert not lib.worker.done() and not lib.bodies


async def test_explicitly_different_selection_does_not_join_an_upload(reading):
    lib = reading
    response = await asyncio.wait_for(
        lib.client.post(
            "/api/chat/send",
            json={"session_id": lib.sid, "message": "Hello", "document_ids": []},
        ),
        8,
    )
    assert events(response)[-1]["type"] == "done"
    assert lib.reads == 1 and not lib.worker.done()
    assert lib.bodies[0]["documents"] == []
    assert "document_revisions" not in lib.bodies[0]


@pytest.mark.parametrize("stop", [False, True])
async def test_accepted_background_send_survives_detach_and_remains_stoppable(
    reading, stop
):
    lib = reading
    first = await waiting(lib)
    run = run_manager.get(lib.sid)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    await eventually(lambda: not run.subscribers)
    assert run_manager.is_running(lib.sid) and not lib.bodies and not lib.worker.done()
    if stop:
        assert run_manager.cancel(lib.sid)
    else:
        lib.gate.set()
    await eventually(lambda: not run_manager.is_running(lib.sid))
    saved = lib.db.get_messages(lib.sid)[-1]
    if stop:
        assert saved["stopped"] and not lib.worker.done() and not lib.bodies
    else:
        assert not saved["stopped"] and saved["content"] == "The book is ready."
        assert len(lib.bodies) == 1


@pytest.mark.parametrize("stop", [False, True])
async def test_preflight_disk_full_still_closes_the_stream(reading, stop, monkeypatch):
    lib = reading
    question = await waiting(lib)

    def full(*_args, **_kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(lib.db, "add_message", full)
    if stop:
        assert run_manager.cancel(lib.sid)
    else:
        lib.index_error = ValueError("unreadable")
        lib.gate.set()
    done = events(await question)[-1]
    assert done["type"] == "done" and done["not_saved"]
    assert "message_id" not in done and not lib.bodies and not turn_queue.locked()
    if stop:
        assert done["cancelled"] and not lib.worker.done()
    else:
        assert done["failed"] and done["failure"] == chat.DISK_FULL


@pytest.mark.parametrize("change", ["detach", "withdraw", "stop"])
async def test_final_check_after_mode_sync(reading, change, monkeypatch):
    lib = reading
    question = await waiting(lib)
    syncs = []
    loop = asyncio.get_running_loop()

    async def change_during_sync(sid):
        syncs.append(sid)
        if change == "detach":
            with closing(ChatDatabase()) as peer:
                peer.detach_document(sid, lib.doc)
        elif change == "withdraw":
            assert lib.backend.withdraw(lib.doc, lib.backend.progress(lib.doc).revision)
        else:
            assert run_manager.cancel(sid)

    def sync(sid, _mode):
        asyncio.run_coroutine_threadsafe(change_during_sync(sid), loop).result(
            timeout=3
        )

    monkeypatch.setattr(lib.proxy, "set_bypass", sync)
    lib.gate.set()
    done = events(await question)[-1]
    assert syncs == [lib.sid]
    assert not lib.bodies and not turn_queue.locked()
    saved = lib.db.get_messages(lib.sid)[-1]
    if change == "stop":
        assert done["cancelled"] and saved["stopped"]
    else:
        assert done["failed"] and done["retryable"] and "ask again" in done["content"]
        assert saved["failed"] and saved["retryable"]


async def test_reindex_of_a_ready_companion_cannot_silently_drop_it(
    reading, monkeypatch
):
    lib = reading
    other = lib.file.parent / "companion.txt"
    other.write_text("Another chapter", encoding="utf-8")
    doc = lib.db.add_document(other.name, str(other), "other", chunk_count=1)
    lib.db.attach_document(lib.sid, doc["id"])
    question = await waiting(lib)
    indexing = asyncio.Event()
    second_gate = asyncio.Event()
    original = lib.index

    async def hold(*args, **kwargs):
        indexing.set()
        await asyncio.wait_for(second_gate.wait(), 6)
        return await original(*args, **kwargs)

    monkeypatch.setattr(lib, "index", hold)
    replacement = asyncio.create_task(lib.call(retry=doc["id"]))
    try:
        await asyncio.wait_for(indexing.wait(), 3)
        lib.gate.set()
        done = events(await asyncio.wait_for(question, 3))[-1]
        assert done["failed"] and done["retryable"] and "ask again" in done["content"]
        assert not lib.bodies and not replacement.done() and not turn_queue.locked()
    finally:
        lib.gate.set()
        second_gate.set()
        assert (await replacement).status_code == 200


@pytest.fixture
def configured(reading, monkeypatch):
    """The real session chooser, scripted server and provider catalogue."""
    lib = reading
    lib.db.set_setting("custom_model", "local-book")
    lib.endpoint = "https://library.invalid/private"
    lib.server = "http://127.0.0.1:1/v1"
    lib.context = 32768
    lib.remote = False
    lib.loaded = []

    def provider(name):
        if name.startswith("fireworks.") or lib.remote:
            return "fireworks"
        return None

    monkeypatch.setattr(chat, "resolve_session_model", lib.resolve_model)
    monkeypatch.setattr(chat, "_ui_cloud_provider", provider)
    monkeypatch.setattr(cloud_providers, "find", lambda _: {"base_url": lib.endpoint})
    monkeypatch.setattr(context_choice, "saved_context_size", lambda _: lib.context)
    monkeypatch.setattr(
        chat._lemonade_client_mod, "resolve_lemonade_base_url", lambda *_: lib.server
    )
    monkeypatch.setattr(
        chat, "_load_for_sidecar_turn", lambda model, *_: lib.loaded.append(model)
    )
    monkeypatch.setattr(chat, "_replay_cloud_key_for_relay", lambda *_: True)
    monkeypatch.setattr(chat, "_refuse_cloud_under_local_only", lambda *_: False)
    monkeypatch.setattr(chat, "_relayed_vision_reader", lambda *_: (None, None))
    monkeypatch.setattr(chat, "_relayed_thinking_level", lambda *_: None)
    lib.capabilities = lambda: {**lib.version["capabilities"], "ctx_size": True}
    monkeypatch.setattr(
        chat._lemonade_client_mod, "resolve_ctx_size", lambda *_, **__: lib.context
    )
    return lib


def changed_destination(lib, change):
    if change == "cloud_to_local":
        lib.db.set_setting("custom_model", "local-book")
    elif change == "local_to_cloud":
        lib.db.set_setting("custom_model", "fireworks.private-book")
    elif change == "model":
        lib.db.set_setting("custom_model", "local-other")
    elif change == "provider":
        lib.remote = not lib.remote
    elif change == "context":
        lib.context = 65536
    elif change == "endpoint":
        lib.endpoint = "https://other.invalid/private"
    elif change == "server":
        lib.server = "http://127.0.0.1:1/changed"
    else:
        raise AssertionError(change)


def refused_model_change(lib, response):
    done = events(response)[-1]
    assert done["type"] == "done" and done["failed"] and done.get("retryable"), events(
        response
    )
    assert "destination changed" in done["content"]
    saved = lib.db.get_messages(lib.sid)[-1]
    assert (
        saved["failed"] and saved["retryable"] and saved["content"] == done["content"]
    )
    assert not lib.bodies and not turn_queue.position(lib.sid)
    for value in ("private-book", "local-other", ".invalid", "127.0.0.1"):
        assert value not in response.text + saved["content"]


@pytest.mark.parametrize(
    "change",
    [
        "cloud_to_local",
        "local_to_cloud",
        "model",
        "provider",
        "context",
        "endpoint",
        "server",
    ],
)
async def test_changing_destination_while_indexing_never_jumps_the_model_line(
    configured, change
):
    lib = configured
    cloud = change in ("cloud_to_local", "endpoint")
    if cloud:
        lib.db.set_setting("custom_model", "fireworks.private-book")
    question = await waiting(lib)
    assert (run_manager.get(lib.sid).slot is None) == cloud
    await turn_queue.acquire("another-chat")
    try:
        changed_destination(lib, change)
        lib.gate.set()
        refused_model_change(lib, await asyncio.wait_for(question, 3))
        assert not lib.loaded and turn_queue.holder == "another-chat"
    finally:
        turn_queue.release()


@pytest.mark.parametrize(
    "change",
    ["local_to_cloud", "model", "provider", "context", "server", "hybrid_to_local"],
)
async def test_changing_destination_in_the_model_line_never_sends_the_question(
    configured, change, monkeypatch
):
    lib = configured
    if change == "hybrid_to_local":
        lib.db.set_setting("custom_model", "hybrid")
        lib.strong = "fireworks.private-book"
        monkeypatch.setattr(
            chat.HybridSettings,
            "load",
            lambda *_: chat.HybridSettings(
                cheap_model="local-book", strong_model=lib.strong
            ),
        )
    question = await waiting(lib)
    await turn_queue.acquire("another-chat")
    try:
        lib.gate.set()
        await eventually(lambda: turn_queue.position(lib.sid))
        if change == "hybrid_to_local":
            lib.strong = "local-strong"
        else:
            changed_destination(lib, change)
    finally:
        turn_queue.release()
    refused_model_change(lib, await question)
    assert not lib.loaded and not turn_queue.locked()


@pytest.mark.parametrize("change", ["local_to_cloud", "cloud_to_local", "server"])
async def test_mode_sync_cannot_redirect_a_pinned_model(
    configured, change, monkeypatch
):
    lib = configured
    model = "fireworks.private-book" if change == "cloud_to_local" else "local-book"
    lib.db.set_setting("custom_model", model)
    question = await waiting(lib)
    monkeypatch.setattr(
        lib.proxy, "set_bypass", lambda *_: changed_destination(lib, change)
    )
    lib.gate.set()
    refused_model_change(lib, await question)
    assert lib.loaded == [model] and not turn_queue.locked()


async def test_unchanged_model_and_context_reach_the_relay(configured):
    lib = configured
    question = await waiting(lib)
    lib.gate.set()
    assert events(await question)[-1]["content"] == "The book is ready."
    assert lib.loaded == ["local-book"] and lib.bodies[0]["model"] == "local-book"
    assert lib.bodies[0]["ctx_size"] == lib.context and not turn_queue.locked()


@pytest.mark.parametrize("failure", ["model", "flagship"])
async def test_refused_setup_is_never_requeued_as_a_busy_session(
    reading, failure, monkeypatch
):
    lib = reading
    upload = lib.db.pending_uploads(lib.sid)[lib.doc]

    def unavailable(*_args):
        raise native.SidecarError(f"Private setting {upload.path} {upload.lease}")

    with monkeypatch.context() as patch:
        if failure == "model":
            patch.setattr(chat, "resolve_session_model", unavailable)
        else:
            patch.setattr(native.fetch, "pinned_flagship", unavailable)
        response = await lib.ask()

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert (
        "ask again" in detail
        and ("Settings" if failure == "model" else "Documents") in detail
    )
    assert str(upload.path) not in detail and upload.lease not in detail
    assert not lib.db.get_messages(lib.sid)
    assert not run_manager.is_running(lib.sid) and not turn_queue.locked()
    assert not lib.worker.done() and not lib.bodies
    retry = await waiting(lib)
    lib.gate.set()
    assert events(await retry)[-1]["content"] == "The book is ready."


@pytest.mark.parametrize("withdraw", [False, True])
async def test_ready_and_pending_revisions_are_pinned_together(reading, withdraw):
    lib = reading
    lib.gate.set()
    await eventually(lambda: lib.backend.progress(lib.doc))
    ready = lib.backend.progress(lib.doc).revision
    lib.gate.clear()
    other = lib.file.parent / "second.txt"
    other.write_text("New volume", encoding="utf-8")
    second = (await lib.call(other)).json()["id"]
    lib.db.attach_document(lib.sid, second)
    question = await waiting(lib)
    pending = lib.db.pending_uploads(lib.sid)[second]
    expected = run_manager.get(lib.sid).document_turn.question.expected
    assert {(e.document_id, e.filepath, e.revision) for e in expected} == {
        (lib.doc, str(lib.file), ready),
        (second, str(other), pending.revision),
    }
    if withdraw:
        assert lib.backend.withdraw(lib.doc, ready)
    lib.gate.set()
    done = events(await question)[-1]
    if withdraw:
        assert done["failed"] and done["retryable"] and not lib.bodies
    else:
        assert done["content"] == "The book is ready."
        assert set(lib.bodies[0]["documents"]) == {str(lib.file), str(other)}
        assert sorted(
            lib.bodies[0]["document_revisions"], key=lambda e: e["revision"]
        ) == [
            {"path": str(lib.file), "document_id": lib.doc, "revision": ready},
            {"path": str(other), "document_id": second, "revision": pending.revision},
        ]
