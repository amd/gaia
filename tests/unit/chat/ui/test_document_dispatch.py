# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Desktop dispatch uses the running flagship only and never sends a path."""

import asyncio
import hashlib
import json
import socket
from contextlib import closing
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException, Request

from gaia.ui.database import ChatDatabase
from gaia.ui.routers import documents
from gaia.ui.sidecar import documents as native

pytestmark = pytest.mark.asyncio
_LIST_AGENTS = native.daemon_client._list_agents


class Library:
    """Real route, database and checked copies. Only the readers are scripted."""

    def __init__(self, db, app, path):
        self.db, self.app, self.file = db, app, path
        self.file.write_text("Chapter one", encoding="utf-8")
        self.sources = []
        self.instance = "a" * 32
        self.running = dict(
            agent_id="gaia",
            pid=117,
            api_version="2.27",
            mode="user",
            program="gaiacpp",
            state="running",
        )
        self.capability = True
        self.revisions = True
        self.enabled = True
        self.attached = True
        self.posts = []
        self.replies = []
        self.reads = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.pending = self.peak = 0

    @property
    def version(self):
        return {
            "apiVersion": "2.27",
            "agent": "gaia",
            "capabilities": {
                "document_preparation_v1": self.capability,
                "document_revisions_v1": self.revisions,
                "document_preparation_host": self.instance,
            },
        }

    def grants(self):
        return self.db._conn.execute(
            "SELECT * FROM native_document_grants_v1"
        ).fetchall()

    async def index(self, path, **kwargs):
        self.sources.append((path, path.read_bytes(), kwargs))
        return 5

    async def call(self, path=None, *, retry=None, remote=False):
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1", trust_env=False
        ) as client:
            headers = {"X-Forwarded-For": "192.0.2.1"} if remote else {}
            if retry:
                return await client.post(
                    f"/api/documents/{retry}/reindex", headers=headers
                )
            return await client.post(
                "/api/documents/upload-path",
                json={"filepath": str(path or self.file)},
                headers=headers,
            )

    async def add(self, *args, **kwargs):
        response = await self.call(*args, **kwargs)
        assert response.status_code == 200, response.text
        doc = response.json()
        assert doc["indexing_status"] == "complete"
        assert "lease" not in doc and "snapshot" not in doc
        return doc["id"]

    async def relay(self, request):
        assert request.headers["authorization"] == "Bearer fake-daemon"
        assert request.url.host == "127.0.0.1" and not request.url.query
        if request.method == "GET":
            assert request.url.path == "/v1/gaia/version"
            self.reads += 1
            return httpx.Response(200, json=self.version)
        assert request.method == "POST"
        assert request.url.path.startswith("/v1/gaia/document-preparations/")
        action = request.url.path.split("/")[-1]
        ref = json.loads(request.content)
        assert set(ref) == {"lease", "revision", "document_id"}
        assert ref["lease"].startswith(self.instance) and len(ref["lease"]) == 64
        self.posts.append((action, ref))
        self.pending += 1
        self.peak = max(self.peak, self.pending)
        try:
            if action != "cancel":
                self.started.set()
                await self.release.wait()
                if self.replies:
                    reply = self.replies.pop(0)
                    if isinstance(reply, Exception):
                        raise reply
                    status, fields = reply
                    return httpx.Response(
                        status, json={"revision": ref["revision"], **fields}
                    )
            return httpx.Response(
                200,
                json={
                    "revision": ref["revision"],
                    "state": "cancelled" if action == "cancel" else "ready",
                    "source_closed": True,
                },
            )
        finally:
            self.pending -= 1


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "profile"))
    monkeypatch.setenv("GAIA_DOCUMENT_ROOTS", str(tmp_path))
    monkeypatch.delenv("GAIA_ALLOWED_PATHS", raising=False)
    app = FastAPI()
    app.include_router(documents.router)
    app.state.upload_locks = {}
    app.state.indexing_tasks = {}
    with closing(ChatDatabase()) as db:
        app.state.db = db
        lib = Library(db, app, tmp_path / "book.txt")
        monkeypatch.setattr(
            documents, "_server_mod", lambda: SimpleNamespace(_index_document=lib.index)
        )
        monkeypatch.setattr(
            native.harness_modes,
            "current",
            lambda: SimpleNamespace(on=lambda part: lib.enabled),
        )
        monkeypatch.setattr(native.fetch, "saved_flagship", lambda: "gaiacpp")
        monkeypatch.setattr(native.fetch, "pinned_flagship", lambda: None)
        monkeypatch.setattr(
            native.daemon_client, "start_or_attach", lambda: pytest.fail("spawned")
        )
        monkeypatch.setattr(
            native.daemon_client,
            "attach",
            lambda **_: (
                SimpleNamespace(
                    base_url="http://127.0.0.1:1",
                    api_version="1.4",
                    token="fake-daemon",
                )
                if lib.attached
                else None
            ),
        )
        monkeypatch.setattr(
            native.daemon_client,
            "_list_agents",
            lambda _, **_kw: SimpleNamespace(json=lambda: {"agents": [lib.running]}),
        )
        monkeypatch.setattr(native, "_POLL_SECONDS", 0.02)
        monkeypatch.setattr(native, "_SETTLED_SECONDS", 0.05)
        yield lib


@pytest_asyncio.fixture
async def backend(library):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(library.relay), trust_env=False
    ) as client:
        owner = native.DocumentDispatch(library.db, client)
        library.app.state.document_dispatch = owner
        try:
            yield owner
        finally:
            await owner.close()


async def eventually(check):
    async def wait():
        while not check():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), 3)


async def test_dormant_until_the_desktop_installs_the_dispatcher(library):
    await library.add()
    assert not library.posts and not library.reads
    assert library.db.document_preparations is None


@pytest.mark.allow_network
async def test_desktop_lifetime_through_authenticated_loopback_relay(
    library, monkeypatch
):
    """Exercise the actual attach-only HTTP path, including the daemon listing."""
    lib = library
    calls = []
    start = asyncio.Event()
    busy = asyncio.Event()
    release = asyncio.Event()
    worker = native.DocumentDispatch._run

    async def after_first_two(owner):
        # Queue both uploads before the first pass, so neither POST can
        # finish before we exercise real discovery with the pool occupied.
        await start.wait()
        await worker(owner)

    monkeypatch.setattr(native.DocumentDispatch, "_run", after_first_two)

    async def respond(stream, writer):
        head = (await stream.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        verb, path, _ = head[0].split()
        headers = dict(line.lower().split(": ", 1) for line in head[1:] if line)
        payload = await stream.readexactly(int(headers.get("content-length", 0)))
        calls.append((verb, path, headers["authorization"], payload))
        if path == "/daemon/v1/agents":
            reply = {"agents": [lib.running]}
        elif path == "/v1/gaia/version":
            reply = lib.version
        else:
            if path.endswith("/prepare"):
                if sum(p.endswith("/prepare") for _, p, _, _ in calls) == 2:
                    busy.set()
                await release.wait()
            reply = {
                "revision": json.loads(payload)["revision"],
                "state": "cancelled" if path.endswith("/cancel") else "ready",
                "source_closed": True,
            }
        body = json.dumps(reply).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
            + str(len(body)).encode()
            + b"\r\n\r\n"
            + body
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async with await asyncio.start_server(respond, "127.0.0.1", 0) as relay:
        connect = socket.socket.connect
        address = relay.sockets[0].getsockname()

        def local(sock, destination):
            assert destination == address
            return connect(sock, destination)

        monkeypatch.setattr(socket.socket, "connect", local)
        daemon = SimpleNamespace(
            base_url=f"http://127.0.0.1:{address[1]}",
            api_version="1.4",
            token="fake-daemon",
        )
        monkeypatch.setattr(native.daemon_client, "attach", lambda **kw: daemon)
        monkeypatch.setattr(native.daemon_client, "_list_agents", _LIST_AGENTS)
        async with native.document_dispatch(lib.app, lib.db) as backend:
            assert not calls
            assert await backend.attach()
            second = lib.file.with_name("second.txt")
            second.write_bytes(b"second")
            third = lib.file.with_name("third.txt")
            third.write_bytes(b"third")
            docs = [await lib.add(), await lib.add(second)]
            start.set()
            try:
                await asyncio.wait_for(busy.wait(), 3)
                docs.append(await lib.add(third))
                assert backend.progress(docs[-1]).state == "queued"
            finally:
                release.set()
            await eventually(
                lambda: all(backend.progress(doc).state == "ready" for doc in docs)
            )
            assert len(lib.grants()) == 3
            assert all(row["snapshot"] is None for row in lib.grants())
        assert not lib.grants()
    assert not hasattr(lib.app.state, "document_dispatch")
    assert all(auth == "bearer fake-daemon" for _, _, auth, _ in calls)
    operations = [
        (path, json.loads(body)) for verb, path, _, body in calls if verb == "POST"
    ]
    assert operations[0][0] == "/v1/gaia/document-preparations/prepare"
    assert operations[-1][0] == "/v1/gaia/document-preparations/cancel"
    assert all(
        set(ref) == {"document_id", "revision", "lease"} for _, ref in operations
    )
    for doc in docs:
        requests = [
            (path.split("/")[-1], ref)
            for path, ref in operations
            if ref["document_id"] == doc
        ]
        assert [action for action, _ in requests].count("prepare") == 1
        assert requests[-1][0] == "cancel"
        assert all(ref == requests[0][1] for _, ref in requests)
    assert all("ensure" not in path for _, path, _, _ in calls)


@pytest.mark.parametrize(
    "case",
    [
        "other-agent",
        "other-program",
        "custom",
        "old",
        "down",
        "unattached",
        "no-capability",
        "no-revisions",
        "malformed-revisions",
        "wrong-type",
        "missing-host",
        "remote",
        "restricted",
        "pin",
    ],
)
async def test_no_selection_no_snapshot_or_background_call(
    library, backend, monkeypatch, case
):
    lib = library
    if case == "other-agent":
        lib.running["agent_id"] = "email"
    elif case == "other-program":
        lib.running["program"] = "gaiapy"
    elif case == "custom":
        lib.running["mode"] = "dev"
    elif case == "old":
        lib.running["api_version"] = "2.12"
    elif case == "down":
        lib.running["state"] = "stopped"
    elif case == "unattached":
        lib.attached = False
    elif case == "no-revisions":
        lib.revisions = False
    elif case == "malformed-revisions":
        lib.revisions = 1
    elif case == "no-capability":
        lib.capability = False
    elif case == "wrong-type":
        lib.capability = 1
    elif case == "missing-host":
        lib.instance = ""
    elif case == "restricted":
        monkeypatch.setenv("GAIA_ALLOWED_PATHS", str(lib.file.parent))
    elif case == "pin":
        monkeypatch.setattr(native.fetch, "pinned_flagship", lambda: "another")
    doc = await lib.add(remote=case == "remote")
    assert not lib.posts and not backend.progress(doc)
    assert not lib.db._conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'native_document_copies'"
    ).fetchone()
    assert not lib.sources[0][2].get("private_copy")


async def test_one_upload_joins_two_selected_chats_only(library, backend, caplog):
    lib = library
    lib.release.clear()
    doc = await lib.add()
    await asyncio.wait_for(lib.started.wait(), 3)
    assert len(lib.sources) == 1
    copy, content, kwargs = lib.sources[0]
    assert copy.exists() and content == b"Chapter one" and kwargs["private_copy"]
    assert lib.posts[0][1]["lease"] == lib.grants()[0]["lease"]
    session = lib.db.create_session(document_ids=[doc])["id"]
    assert not lib.db._conn.in_transaction
    with closing(ChatDatabase()) as other:
        second = other.create_session(document_ids=[doc])["id"]
    lib.db.create_session(document_ids=[doc], private=True)
    lib.db.create_session(document_ids=[doc], agent_type="other")
    rows = lib.db._conn.execute(
        "SELECT session_id, filepath FROM native_document_sessions_v1"
    )
    assert {tuple(row) for row in rows} == {
        (session, str(lib.file)),
        (second, str(lib.file)),
    }
    lib.db.detach_document(session, doc)
    lib.release.set()
    await eventually(lambda: not copy.exists())
    assert backend.progress(doc).state == "ready"
    assert [p for p, _ in lib.posts].count("prepare") == 1
    assert lib.grants()[0]["lease"] not in repr(backend.progress(doc)) + caplog.text
    assert lib.grants()[0]["snapshot"] is None


async def test_interactive_query_uses_current_selection_while_prepare_is_pending(
    library, backend, monkeypatch
):
    from gaia.ui import _chat_helpers as chat
    from gaia.ui.models import ChatRequest
    from gaia.ui.sse_handler import SSEOutputHandler

    lib = library
    lib.release.clear()
    doc = await lib.add()
    await asyncio.wait_for(lib.started.wait(), 3)
    session = lib.db.create_session(document_ids=[doc])["id"]
    bodies = []

    def stream(body, **_kwargs):
        bodies.append(body)
        yield {"type": "final", "answer": "ok"}

    proxy = SimpleNamespace(
        agent_id="gaia",
        capabilities=lambda: lib.version["capabilities"],
        list_grants=lambda _: {},
        set_bypass=lambda *_: {},
        set_internet=lambda *_: {},
        init=lambda: (200, {}),
        query_stream=stream,
    )
    monkeypatch.setattr(
        native.daemon_client,
        "acquire_handle",
        lambda _: SimpleNamespace(api_version="2.27", proxy=lambda: proxy),
    )
    for ids in ([doc], []):
        if not ids:
            lib.db.detach_document(session, doc)
        paths, _ = chat._resolve_rag_paths(lib.db, ids)
        chat._dispatch_sidecar_query(
            SSEOutputHandler(),
            ChatRequest(session_id=session, message="Read the book", agent_type="gaia"),
            [],
            None,
            "gaia",
            session_id=session,
            documents=chat._relayed_documents(paths, []),
        )
    assert [b["documents"] for b in bodies] == [[str(lib.file)], []]
    assert all(
        b["session_id"] == session and b["surface"] == "agent_ui" for b in bodies
    )
    assert lib.grants()[0]["lease"] not in repr(bodies)
    assert lib.sources[0][0].name not in repr(bodies)
    assert backend.progress(doc).state == "queued"
    lib.release.set()


@pytest.mark.parametrize(
    "bad",
    [
        httpx.ReadTimeout("late"),
        (404, {}),
        (503, {}),
        (202, {"state": "ready", "source_closed": True}),
        (200, {"revision": -1, "state": "ready", "source_closed": True}),
        (200, {"state": "ready", "source_closed": 1}),
        (200, {"state": "unknown", "source_closed": True}),
        (200, {"state": "ready", "source_closed": True, "done": -1, "total": 3}),
        (
            200,
            {
                "state": "ready",
                "source_closed": True,
                "stage": "a path does not belong here",
            },
        ),
    ],
)
async def test_an_ambiguous_reply_never_repeats_prepare_or_releases_the_source(
    library, backend, bad
):
    lib = library
    lib.replies = [
        bad,
        (
            200,
            {
                "state": "paused",
                "source_closed": False,
                "stage": "reading",
                "done": 1,
                "total": 3,
            },
        ),
    ]
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == "unconfirmed")
    copy = lib.sources[0][0]
    assert copy.exists()
    await eventually(lambda: backend.progress(doc).state == "paused")
    assert copy.exists() and backend.progress(doc).done == 1
    await eventually(lambda: backend.progress(doc).state == "ready")
    assert not copy.exists()
    assert [p for p, _ in lib.posts][:3] == ["prepare", "status", "status"]


async def test_late_reply_cannot_settle_reindex_or_cancel_its_replacement(
    library, backend
):
    lib = library
    lib.release.clear()
    doc = await lib.add()
    await asyncio.wait_for(lib.started.wait(), 3)
    old = lib.grants()[0]["revision"]
    lib.file.write_bytes(b"new edition")
    assert await lib.add(retry=doc) == doc
    fresh = lib.grants()[0]["revision"]
    assert fresh > old and not backend.withdraw(doc, old)
    assert (
        lib.db.get_document(doc)["file_hash"]
        == hashlib.sha256(b"new edition").hexdigest()
    )
    assert lib.sources[1][1] == b"new edition"
    lib.release.set()
    await eventually(lambda: backend.progress(doc).state == "ready")
    assert backend.progress(doc).revision == fresh
    await eventually(
        lambda: any(
            action == "cancel" and ref["revision"] == old for action, ref in lib.posts
        )
    )
    assert backend.withdraw(doc, fresh)
    assert not lib.grants()
    await eventually(
        lambda: any(
            action == "cancel" and ref["revision"] == fresh for action, ref in lib.posts
        )
    )
    assert lib.db.get_document(doc)["indexing_status"] == "complete"


def _caller(lib):
    return Request(
        {"type": "http", "app": lib.app, "headers": [], "client": ("127.0.0.1", 1)}
    )


@pytest.mark.parametrize("state", ["failed", "expired", "cancelled"])
async def test_failed_grant_stays_actionable_until_exact_retry(library, backend, state):
    lib = library
    lib.replies = [(200, {"state": state, "source_closed": True})]
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == state)
    rev = backend.progress(doc).revision
    await asyncio.sleep(0.1)
    assert not lib.sources[0][0].exists()
    assert [p for p, _ in lib.posts] == ["prepare"]
    assert not backend.withdraw(doc, True)
    assert not backend.retry_target("other", rev)
    await documents.retry_preparation(lib.db, _caller(lib), doc, rev)
    await eventually(lambda: backend.progress(doc).state == "ready")
    assert backend.progress(doc).revision > rev
    assert not backend.withdraw(doc, rev)
    with pytest.raises(HTTPException) as err:
        await documents.retry_preparation(lib.db, _caller(lib), doc, rev)
    assert err.value.status_code == 409
    assert len({ref["lease"] for action, ref in lib.posts if action == "prepare"}) == 2


async def test_reindex_cannot_displace_a_reserved_read(library, backend, monkeypatch):
    lib = library
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == "ready")
    old = backend.progress(doc).revision
    reading, release = asyncio.Event(), asyncio.Event()
    original = lib.index

    async def hold_first(*args, **kwargs):
        if not reading.is_set():
            reading.set()
            await asyncio.wait_for(release.wait(), 5)
        return await original(*args, **kwargs)

    monkeypatch.setattr(lib, "index", hold_first)
    first = asyncio.create_task(lib.call(retry=doc))
    try:
        await asyncio.wait_for(reading.wait(), 3)
        second = await lib.call(retry=doc)
    finally:
        release.set()
        completed = await first
    assert second.status_code == 429
    assert completed.status_code == 200
    await eventually(lambda: backend.progress(doc).state == "ready")
    assert backend.progress(doc).revision > old and len(lib.sources) == 2


async def test_full_queue_leaves_an_ordinary_document_reindex_available(
    library, backend, monkeypatch
):
    lib = library
    lib.attached = False
    doc = await lib.add()
    lib.attached = True
    monkeypatch.setattr(native, "_MAX_JOBS", 1)
    another = lib.file.with_name("another.txt")
    another.write_bytes(b"another")
    other = await lib.add(another)
    await eventually(lambda: backend.progress(other).state == "ready")
    assert await lib.add(retry=doc) == doc
    assert not backend.progress(doc)
    assert backend.progress(other).state == "ready"
    assert [ref["document_id"] for ref in lib.grants()] == [other]
    assert len(lib.sources) == 3


async def test_retry_and_reindex_while_all_sixteen_grants_are_taken(library, backend):
    lib = library
    lib.replies = [(200, {"state": "failed", "source_closed": True})]
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == "failed")
    rev = backend.progress(doc).revision
    others = []
    for number in range(15):
        path = lib.file.parent / f"section-{number}.txt"
        path.write_text(f"Section {number}", encoding="utf-8")
        others.append(await lib.add(path))
    await eventually(lambda: all(backend.progress(n).state == "ready" for n in others))
    assert len(lib.grants()) == 16
    assert not any(path.exists() for path, _, _ in lib.sources)
    with pytest.raises(HTTPException) as busy:
        await documents.retry_preparation(lib.db, _caller(lib), doc, rev)
    assert busy.value.status_code == 429
    assert "try again" in busy.value.detail
    assert (await lib.call(retry=doc)).status_code == 429
    assert backend.retry_target(doc, rev) and len(lib.sources) == 16
    with pytest.raises(HTTPException) as stale:
        await documents.retry_preparation(lib.db, _caller(lib), doc, rev + 100)
    assert stale.value.status_code == 409
    # A fresh app must also honor the grants issued by the first one.
    with closing(ChatDatabase()) as other:
        other.configure_document_preparation(
            agent_id="gaia",
            harness="gaiacpp",
            capabilities={"document_preparation_v1": True},
            ready=lambda _grant: None,
        )
        with pytest.raises(HTTPException) as second:
            await documents.reindex_document(doc, other)
        assert second.value.status_code == 429
        assert backend.retry_target(doc, rev)
    # SQL withdrawal is immediate. The dispatcher can still have two busy
    # HTTP slots, so the job that needs cancelling still occupies its queue.
    async with backend._slots, backend._slots:
        assert backend.withdraw(others[0], backend.progress(others[0]).revision)
        with pytest.raises(HTTPException) as draining:
            await documents.retry_preparation(lib.db, _caller(lib), doc, rev)
        assert draining.value.status_code == 429
        assert backend.retry_target(doc, rev)
    await eventually(lambda: len(backend._jobs) == 15)
    await documents.retry_preparation(lib.db, _caller(lib), doc, rev)
    await eventually(lambda: backend.progress(doc).state == "ready")
    assert backend.progress(doc).revision > rev and len(lib.sources) == 17


async def test_retry_does_not_replace_a_new_issuance_during_staging(
    library, backend, monkeypatch
):
    lib = library
    lib.replies = [(200, {"state": "failed", "source_closed": True})]
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == "failed")
    rev = backend.progress(doc).revision
    owner = lib.db.document_preparations
    original = owner.stage

    def replace(*args):
        staged = original(*args)
        with closing(ChatDatabase()) as other:
            other.update_document_status(doc, "complete", chunk_count=11)
        return staged

    monkeypatch.setattr(owner, "stage", replace)
    with pytest.raises(HTTPException) as err:
        await documents.retry_preparation(lib.db, _caller(lib), doc, rev)
    assert err.value.status_code == 409
    assert lib.db.get_document(doc)["chunk_count"] == 11
    assert not lib.grants() and len(lib.sources) == 1


@pytest.mark.parametrize("sweep_first", [False, True])
async def test_active_deadline_reports_expiry_without_renewal_or_retry(
    library, backend, monkeypatch, sweep_first
):
    lib = library
    monkeypatch.setattr(native, "_POLL_SECONDS", 0.5)
    lib.replies = [
        (202, {"state": "paused", "stage": "reading", "source_closed": False})
    ] * 2
    second = lib.file.with_name("another.txt")
    second.write_bytes(b"another")
    docs = [await lib.add(), await lib.add(second)]
    await eventually(
        lambda: all(backend.progress(doc).state == "paused" for doc in docs)
    )
    expired = {
        doc: native.Progress(backend.progress(doc).revision, "expired") for doc in docs
    }
    with lib.db._document_write() as conn:
        conn.execute("UPDATE native_document_copies SET expires_at=1")
    if sweep_first:
        # A second issuer may sweep while staging a new upload before the next poll.
        with closing(ChatDatabase()) as other:
            other.configure_document_preparation(
                agent_id="gaia",
                harness="gaiacpp",
                capabilities={"document_preparation_v1": True},
                ready=lambda _grant: None,
            )
            other.document_preparations.sweep()
        assert all(not src[0].exists() for src in lib.sources)
    backend._wake.set()
    await eventually(
        lambda: not backend._jobs and all(not src[0].exists() for src in lib.sources)
    )
    assert backend.take_expired() == expired
    assert not backend.take_expired() and not lib.grants()
    for doc in docs:
        rev = expired[doc].revision
        assert not backend.withdraw(doc, rev) and not backend.retry_target(doc, rev)
        assert lib.db.get_document(doc)["indexing_status"] == "complete"


@pytest.mark.parametrize("initial", ["ready", "failed"])
@pytest.mark.parametrize("reason", ["delete", "disable", "restart", "expiry", "detach"])
async def test_withdrawal_releases_the_lease_and_stops_polling(
    library, backend, reason, initial
):
    lib = library
    lib.replies = [(200, {"state": initial, "source_closed": True})]
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == initial)
    rev = backend.progress(doc).revision
    if reason == "delete":
        lib.db.delete_document(doc)
    if reason == "expiry":
        with lib.db._document_write() as conn:
            conn.execute("UPDATE native_document_copies SET expires_at = 0")
    if reason == "disable":
        lib.enabled = False
    if reason == "detach":
        lib.attached = False
    if reason == "restart":
        lib.instance = "b" * 32
    await eventually(lambda: not backend._jobs)
    assert not lib.grants() and not backend.progress(doc)
    assert not backend.take_expired()
    assert not backend.withdraw(doc, rev) and not backend.retry_target(doc, rev)
    probes = lib.reads
    await asyncio.sleep(0.08)
    assert lib.reads == probes
    if reason == "restart":
        assert len(lib.posts) == 1


async def test_a_second_writer_cannot_be_overwritten_by_a_late_reindex(
    library, backend, monkeypatch
):
    lib = library
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == "ready")

    async def replacing_index(*args, **kwargs):
        with closing(ChatDatabase()) as other:
            other.update_document_status(doc, "complete", chunk_count=11)
        return 9

    monkeypatch.setattr(lib, "index", replacing_index)
    assert (await lib.call(retry=doc)).status_code == 409
    assert lib.db.get_document(doc)["chunk_count"] == 11
    assert not lib.grants()
    assert sum(action == "prepare" for action, _ in lib.posts) == 1


async def test_failure_on_reindex_names_only_the_source_and_releases_the_copy(
    library, backend, monkeypatch, caplog
):
    lib = library
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == "ready")
    copies = []

    async def broken_index(source, **kwargs):
        copies.append(source)
        raise ValueError(f"Cannot parse {source}")

    monkeypatch.setattr(lib, "index", broken_index)
    response = await lib.call(retry=doc)
    assert response.status_code == 500
    row = lib.db.get_document(doc)
    assert row["indexing_status"] == "failed"
    assert "book.txt" in row["last_error"]
    assert copies[0].name not in caplog.text + response.text + row["last_error"]
    assert not copies[0].exists() and not lib.grants()


async def test_dropped_post_cannot_duplicate_a_reader_and_close_revokes_before_return(
    library, backend, monkeypatch
):
    lib = library
    lib.release.clear()
    monkeypatch.setattr(native, "_REQUEST_SECONDS", 0.03)
    doc = await lib.add()
    await eventually(lambda: len(lib.posts) >= 2)
    assert [entry[0] for entry in lib.posts][:2] == ["prepare", "status"]
    assert backend.progress(doc).state == "unconfirmed"
    assert lib.sources[0][0].exists()
    await backend.close()
    assert not lib.sources[0][0].exists()
    assert not lib.grants()
    assert lib.posts[-1][0] == "cancel"


async def test_burst_is_bounded_and_a_denied_queue_slot_does_not_start_a_reader(
    library, backend, monkeypatch
):
    lib = library
    lib.release.clear()
    monkeypatch.setattr(native, "_MAX_JOBS", 3)
    docs = []
    for number in range(4):
        path = lib.file.parent / f"chapter-{number}.txt"
        path.write_text(f"Chapter {number}", encoding="utf-8")
        docs.append(await lib.add(path))
    assert len(lib.grants()) == 3 and backend.progress(docs[-1]) is None
    lib.release.set()
    await eventually(
        lambda: all(backend.progress(doc).state == "ready" for doc in docs[:-1])
    )
    assert lib.peak <= 2
    assert [p for p, _ in lib.posts].count("prepare") == 3
    assert not any(path.exists() for path, _, _ in lib.sources)


async def test_retries_cleanup_after_a_temporarily_busy_source(
    library, backend, monkeypatch
):
    from gaia.ui.document_preparation import DocumentPreparations

    original = DocumentPreparations._remove
    calls = []

    def busy_once(owner, name, identity):
        calls.append(name)
        if len(calls) == 1:
            raise PermissionError("busy")
        original(owner, name, identity)

    monkeypatch.setattr(DocumentPreparations, "_remove", busy_once)
    doc = await library.add()
    await eventually(lambda: backend.progress(doc).state == "ready")
    await eventually(lambda: not library.sources[0][0].exists())
    assert len(calls) == 2


async def test_policy_refusal_is_reported_separately_from_an_ambiguous_timeout(
    library, backend
):
    lib = library
    lib.replies = [(409, {"detail": "not running"})]
    doc = await lib.add()
    await eventually(lambda: backend.progress(doc).state == "failed")
    # A concurrent chat could have joined. A refusal is not a closure.
    assert lib.sources[0][0].exists()
    assert lib.db.get_document(doc)["indexing_status"] == "complete"
    assert [action for action, _ in lib.posts] == ["prepare"]
    assert backend.withdraw(doc, backend.progress(doc).revision)
    assert not lib.sources[0][0].exists()
