# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Private desktop transport for one approved library revision at a time.

The app installs this owner only with preparation status and Stop controls.
Never ensure or start a sidecar here. Chat joins through the existing explicit
documents list and the native session projection. A chat's Stop is not an
upload cancellation.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field

import httpx

from gaia import harness_modes
from gaia.config import GaiaConfigError
from gaia.daemon.sidecars import fetch
from gaia.daemon.sidecars.errors import SidecarError
from gaia.security import ALLOWED_PATHS_ENV
from gaia.this_pc import is_this_pc
from gaia.tls import client_ssl_context

from ..database import ChatDatabase
from ..document_preparation import (
    DocumentPreparations,
    DocumentWaitError,
    PreparationGrant,
    UploadSnapshot,
)
from . import daemon_client
from .profiles import (
    GAIA_PROFILE,
    documents_supported,
    session_id_supported,
    surface_supported,
)

logger = logging.getLogger(__name__)

_MAX_JOBS = 16
_PROBE_SECONDS = 1.0
_REQUEST_SECONDS = 6.0
_QUESTION_SECONDS = 120.0
_POLL_SECONDS = 1.0
_SETTLED_SECONDS = 10.0
_REFUSED = {403, 409, 413, 422, 429}
_TERMINAL = {"ready", "expired", "cancelled", "failed"}
_INACTIVE = _TERMINAL - {"ready"}
_STAGES = {
    "checking",
    "reading",
    "chunking",
    "embedding",
    "validating",
    "indexing",
    "finishing",
}
_UNAVAILABLE = (
    SidecarError,
    GaiaConfigError,
    httpx.HTTPError,
    ValueError,
    OSError,
    asyncio.TimeoutError,
)


@dataclass(frozen=True)
class Progress:
    """Local display values only. Never surface arbitrary text from a peer."""

    revision: int
    state: str
    stage: str | None = None
    done: int | None = None
    total: int | None = None


@dataclass(frozen=True)
class _Host:
    handle: daemon_client.SidecarHandle = field(repr=False)
    instance: str

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.handle.token}"}


@dataclass
class _Job:
    owner: DocumentPreparations
    grant: PreparationGrant
    progress: Progress
    sent: bool = False
    closed: bool = False
    attempts: int = 0
    due: float = 0.0
    withdrawn: bool = False
    refused: bool = False


def _integer(value: object) -> bool:
    """Reject JSON booleans, including true for revision one."""
    return isinstance(value, int) and not isinstance(value, bool)


def _receipt(data, revision: int) -> tuple[Progress, bool]:
    """A mismatched or incomplete reply never releases a checked copy."""
    if (
        not isinstance(data, dict)
        or not _integer(data.get("revision"))
        or data["revision"] != revision
    ):
        raise ValueError("Mismatched preparation receipt.")
    state, closed = data.get("state"), data.get("source_closed")
    stage, done, total = data.get("stage"), data.get("done"), data.get("total")
    if (
        not isinstance(state, str)
        or state not in _TERMINAL | {"queued", "running", "paused"}
        or not isinstance(closed, bool)
        or (stage is not None and (not isinstance(stage, str) or stage not in _STAGES))
        or (
            ("done" in data or "total" in data)
            and not (
                _integer(done) and _integer(total) and 0 <= done <= total and total > 0
            )
        )
    ):
        raise ValueError("Invalid preparation status.")
    return Progress(revision, state, stage, done, total), closed


def _enabled() -> bool:
    return (
        ALLOWED_PATHS_ENV not in os.environ
        and harness_modes.current().on("document_search")
        and (fetch.pinned_flagship() or fetch.saved_flagship()) == fetch.NATIVE_FLAGSHIP
    )


def _running():
    if not _enabled():
        return None
    return daemon_client.running_handle(
        "gaia", program=fetch.NATIVE_FLAGSHIP, timeout=_PROBE_SECONDS
    )


_CHANGED = "An attachment changed. Check the files in this chat, then ask again."
_UNCONFIRMED = "GAIA couldn't confirm the upload. Check Documents, then ask again."
_NOT_READY = (
    "Document preparation failed. Reindex the file in Documents, then ask again."
)


def _question_enabled() -> bool:
    try:
        return _enabled()
    except _UNAVAILABLE:
        raise DocumentWaitError(_UNCONFIRMED) from None


@dataclass(frozen=True, repr=False)
class ExpectedDocument:
    """A selected library path, with the revision this app expects if managed."""

    document_id: str
    filepath: str
    revision: int | None
    file_hash: str
    indexed_at: str | None = None


@dataclass(frozen=True, repr=False)
class DocumentQuestion:
    """One foreground question waiting for its original uploads, never their owner."""

    dispatch: DocumentDispatch
    owner: DocumentPreparations
    host: _Host
    session_id: str
    selected: frozenset[str]
    uploads: tuple[tuple[str, UploadSnapshot], ...]
    companions: tuple[ExpectedDocument, ...]

    @property
    def expected(self) -> tuple[ExpectedDocument, ...]:
        """Original pending and ready attachments, without any lease or staged path."""
        return self.companions + tuple(
            ExpectedDocument(
                doc_id, str(upload.original), upload.revision, upload.digest
            )
            for doc_id, upload in self.uploads
        )

    async def _settle(self) -> None:
        if await self.dispatch.attach() is not self.owner:
            raise DocumentWaitError(_UNCONFIRMED)
        await asyncio.gather(*(u.settled.wait() for _, u in self.uploads))
        if await self.dispatch.attach() is not self.owner:
            raise DocumentWaitError(_UNCONFIRMED)

    async def wait(self, stopped) -> bool:
        """Stop the waiter alone. The indexing task may have other consumers."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _QUESTION_SECONDS
        check_at = loop.time() + 1
        waiter = asyncio.create_task(self._settle())
        try:
            while not stopped():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise DocumentWaitError(
                        "Still indexing an attachment. Check Documents and ask again when it's ready."
                    )
                done, _ = await asyncio.wait({waiter}, timeout=min(remaining, 0.2))
                if stopped():
                    return False
                if done:
                    await waiter
                    self.check()
                    return True
                if loop.time() >= check_at:
                    self.check(indexing=True)
                    check_at = loop.time() + 1
            return False
        except _UNAVAILABLE + (sqlite3.Error,):
            raise DocumentWaitError(_UNCONFIRMED) from None
        finally:
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)

    def check(self, *, indexing=False, documents=None) -> None:
        """Refresh the chat and issuance after any wait, including model admission."""
        db = self.dispatch.db
        if (
            self.dispatch.closing
            or db.document_preparations is not self.owner
            or not self.owner.enabled
            or not _question_enabled()
        ):
            raise DocumentWaitError(_UNCONFIRMED)
        session = db.get_session(self.session_id)
        if not session or set(session["document_ids"]) != self.selected:
            raise DocumentWaitError(_CHANGED)
        pending = db.pending_uploads(self.session_id) if indexing else {}
        for companion in self.companions:
            doc = db.get_document(companion.document_id)
            if (
                not doc
                or doc["indexing_status"] != "complete"
                or doc["filepath"] != companion.filepath
                or doc["file_hash"] != companion.file_hash
                or doc["indexed_at"] != companion.indexed_at
                or (documents is not None and companion.filepath not in documents)
            ):
                raise DocumentWaitError(_CHANGED)
            if (
                db.attached_preparation_revision(
                    self.session_id,
                    companion.document_id,
                    companion.filepath,
                    self.host.instance,
                )
                != companion.revision
            ):
                raise DocumentWaitError(_CHANGED)
            if companion.revision is not None and not self.dispatch.can_join_revision(
                companion.document_id, companion.revision, self.session_id
            ):
                raise DocumentWaitError(_NOT_READY)
        for doc_id, upload in self.uploads:
            if pending.get(doc_id) is upload:
                continue
            grant = PreparationGrant(doc_id, upload.revision, upload.lease)
            if not db.current_preparation(grant, session_id=self.session_id):
                doc = db.get_document(doc_id)
                if doc and doc["indexing_status"] == "failed":
                    raise DocumentWaitError(_NOT_READY)
                if doc and doc["indexing_status"] == "cancelled":
                    raise DocumentWaitError(
                        "Indexing was cancelled. Reindex the file in Documents, then ask again."
                    )
                raise DocumentWaitError(_CHANGED)
            if not upload.unchanged() or (
                documents is not None and str(upload.original) not in documents
            ):
                raise DocumentWaitError(_CHANGED)
            if upload.settled.is_set() and not self.dispatch.can_join(grant):
                raise DocumentWaitError(_NOT_READY)

    def query_revisions(self, handle, documents, check_model) -> list[dict]:
        """The interactive handle is direct. The dispatcher uses a daemon relay."""
        try:
            if (
                handle.agent_id != "gaia"
                or handle.mode != "user"
                or handle.pid != self.host.handle.pid
                or not is_this_pc(handle.base_url)
                or not self.dispatch.db.shares_document_library()
                or handle.api_version != self.host.handle.api_version
            ):
                raise DocumentWaitError(_UNCONFIRMED)
            capabilities = handle.proxy(timeout=_PROBE_SECONDS).capabilities()
            if (
                not isinstance(capabilities, dict)
                or capabilities.get("document_preparation_v1") is not True
                or capabilities.get("document_revisions_v1") is not True
                or capabilities.get("document_preparation_host") != self.host.instance
            ):
                raise DocumentWaitError(_UNCONFIRMED)
            check_model()
            self.check(documents=documents or [])
            # Only managed paths need a revision. Neither the staging path nor
            # its lease belongs in an interactive request.
            revisions = [
                {
                    "path": doc.filepath,
                    "document_id": doc.document_id,
                    "revision": doc.revision,
                }
                for doc in self.expected
                if doc.revision is not None
            ]
            if not 1 <= len(revisions) <= _MAX_JOBS:
                raise DocumentWaitError(_CHANGED)
            return revisions
        except _UNAVAILABLE + (sqlite3.Error,):
            raise DocumentWaitError(_UNCONFIRMED) from None


class DocumentDispatch:
    """One bounded set of jobs per desktop backend, idle without grants."""

    def __init__(self, db: ChatDatabase, client: httpx.AsyncClient):
        self._db = db
        self._client = client
        self._lock = asyncio.Lock()
        self._host: _Host | None = None
        self._jobs: dict[int, _Job] = {}
        self._reserved: set[str] = set()
        self._expired: dict[str, Progress] = {}
        self._wake = asyncio.Event()
        self._slots = asyncio.Semaphore(2)
        self._worker: asyncio.Task | None = None
        self._closing = False

    @property
    def db(self) -> ChatDatabase:
        return self._db

    @property
    def closing(self) -> bool:
        return self._closing

    def question(self, db, session, agent_type) -> DocumentQuestion | None:
        """Capture just this chat's pending uploads before it queues for the model."""
        if (
            db is not self._db
            or not self._host
            or self._closing
            or agent_type != "gaia"
            or session["agent_type"] != "gaia"
            or session["kind"] != "chat"
            or session["private"]
            or not session["document_ids"]
        ):
            return None
        owner = db.document_preparations
        selected = frozenset(session["document_ids"])
        uploads = db.pending_uploads(session["id"])
        if not uploads or not selected.issuperset(uploads) or not _question_enabled():
            return None
        companions = []
        for doc_id in selected.difference(uploads):
            doc = db.get_document(doc_id)
            if doc and doc["indexing_status"] == "complete":
                revision = db.attached_preparation_revision(
                    session["id"], doc_id, doc["filepath"], self._host.instance
                )
                companions.append(
                    ExpectedDocument(
                        doc_id,
                        doc["filepath"],
                        revision,
                        doc["file_hash"],
                        doc["indexed_at"],
                    )
                )
        return DocumentQuestion(
            self,
            owner,
            self._host,
            session["id"],
            selected,
            tuple(uploads.items()),
            tuple(companions),
        )

    def can_join_revision(
        self, document_id: str, revision: int, session_id: str
    ) -> bool:
        # The caller has checked the session grant. Only the dispatcher that
        # owns the job has a local failure or cancellation state to check.
        job = self._jobs.get(revision)
        return job is None or (
            job.grant.document_id == document_id
            and self._db.current_preparation(job.grant, session_id=session_id)
            and self.can_join(job.grant)
        )

    def can_join(self, grant: PreparationGrant) -> bool:
        job = self._jobs.get(grant.revision)
        return bool(
            job
            and not job.withdrawn
            and job.grant == grant
            and job.progress.state in {"queued", "running", "paused", "ready"}
        )

    async def _discover(self) -> _Host | None:
        handle = await asyncio.to_thread(_running)
        if (
            not handle
            or handle.agent_id != "gaia"
            or handle.mode != "user"
            or not _integer(handle.pid)
            or handle.pid <= 0
            or not handle.token
            or not is_this_pc(handle.base_url)
            or not documents_supported(GAIA_PROFILE, handle.api_version)
            or not session_id_supported(GAIA_PROFILE, handle.api_version)
            or not surface_supported(GAIA_PROFILE, handle.api_version)
        ):
            return None
        reply = await self._client.get(
            handle.base_url + "/v1/gaia/version",
            headers={"Authorization": f"Bearer {handle.token}"},
            timeout=_PROBE_SECONDS,
        )
        reply.raise_for_status()
        data = reply.json()
        if (
            not isinstance(data, dict)
            or data.get("agent") != "gaia"
            or data.get("apiVersion") != handle.api_version
        ):
            return None
        capabilities = data.get("capabilities")
        if (
            not isinstance(capabilities, dict)
            or capabilities.get("document_preparation_v1") is not True
            or capabilities.get("document_revisions_v1") is not True
        ):
            return None
        instance = capabilities.get("document_preparation_host")
        if not isinstance(instance, str) or not re.fullmatch("[a-f0-9]{32}", instance):
            raise ValueError("Missing preparation host.")
        return _Host(handle, instance)

    async def attach(self) -> DocumentPreparations | None:
        """Called on eligible uploads and while jobs are outstanding. No eager startup."""
        async with self._lock:
            if self._closing:
                return None
            host = (
                await self._discover() if self._db.shares_document_library() else None
            )
            if self._closing:
                return None
            if host != self._host:
                self._db.configure_document_preparation(
                    agent_id="gaia",
                    harness=fetch.NATIVE_FLAGSHIP,
                    capabilities=(
                        {
                            "document_preparation_v1": True,
                            "document_preparation_host": host.instance,
                        }
                        if host
                        else {}
                    ),
                    ready=self._ready,
                )
                self._host = host
                self._jobs.clear()
                self._expired.clear()
                if host and self._db.document_preparations:
                    self._db.document_preparations.sweep()
            return self._db.document_preparations if host else None

    async def for_upload(self, db: ChatDatabase) -> DocumentPreparations | None:
        if db is not self._db:
            return None
        try:
            return await self.attach()
        except _UNAVAILABLE:
            logger.warning(
                "Could not verify native preparation. Check that GAIA is running on this PC."
            )
            return None

    @contextmanager
    def reserve_reindex(self, doc_id: str):
        """Reserve a dispatch slot before replacing a live document's grant."""
        if (
            doc_id in self._reserved
            or len(self._jobs) + len(self._reserved) >= _MAX_JOBS
        ):
            yield False
            return
        self._reserved.add(doc_id)
        try:
            yield True
        finally:
            self._reserved.discard(doc_id)

    def _ready(self, grant: PreparationGrant) -> None:
        """Synchronous queue admission after the Python status transaction commits."""
        owner = self._db.document_preparations
        if (
            self._closing
            or not self._host
            or not owner
            or not grant.lease.startswith(self._host.instance)
        ):
            raise RuntimeError("The preparation host changed.")
        if grant.revision in self._jobs:
            return
        reserved = len(self._reserved) - int(grant.document_id in self._reserved)
        if len(self._jobs) + reserved >= _MAX_JOBS:
            raise asyncio.QueueFull
        self._expired.pop(grant.document_id, None)
        self._jobs[grant.revision] = _Job(
            owner, grant, Progress(grant.revision, "queued")
        )
        self._wake.set()
        if not self._worker or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    def progress(self, document_id: str) -> Progress | None:
        for job in reversed(self._jobs.values()):
            if (
                job.grant.document_id == document_id
                and not job.withdrawn
                and self._db.current_preparation(job.grant)
            ):
                return job.progress
        return None

    def take_expired(self) -> dict[str, Progress]:
        """Drain one-shot deadline notices. No expired reference is actionable."""
        expired, self._expired = self._expired, {}
        return expired

    def retry_target(self, document_id: str, revision: int) -> PreparationGrant | None:
        """Return the private precondition for an explicit retry, never a new job."""
        if not _integer(revision):
            return None
        job = self._jobs.get(revision)
        if (
            job
            and job.grant.document_id == document_id
            and job.progress.state in _INACTIVE
            and self.progress(document_id) == job.progress
        ):
            return job.grant
        return None

    def withdraw(self, document_id: str, revision: int) -> bool:
        """Revoke exactly the issuance displayed to the user before any I/O."""
        if not _integer(revision):
            return False
        job = self._jobs.get(revision)
        if (
            not job
            or job.withdrawn
            or job.grant.document_id != document_id
            or not self._db.current_preparation(job.grant)
        ):
            return False
        job.owner.cancel(job.grant)
        job.withdrawn = True
        self._wake.set()
        return True

    async def _post(self, host: _Host, grant: PreparationGrant, action: str):
        response = await self._client.post(
            host.handle.base_url + "/v1/gaia/document-preparations/" + action,
            headers=host.headers,
            json={
                "document_id": grant.document_id,
                "revision": grant.revision,
                "lease": grant.lease,
            },
        )
        response.raise_for_status()
        progress, closed = _receipt(response.json(), grant.revision)
        expected = 202 if action == "prepare" and not closed else 200
        if response.status_code != expected:
            raise ValueError("Invalid preparation response.")
        return progress, closed

    async def _step(self, host: _Host, job: _Job) -> None:
        async with self._slots:
            if host != self._host or self._closing:
                return
            try:
                await self._advance(host, job)
            except sqlite3.Error:
                self._uncertain(job)

    async def _advance(self, host: _Host, job: _Job) -> None:
        grant = job.grant
        if job.withdrawn or not self._db.current_preparation(grant):
            self._forget(job)
            if job.sent:
                await self._cancel(host, grant)
            return
        if job.due > asyncio.get_running_loop().time():
            return
        if job.closed and job.progress.state in _INACTIVE:
            # Keep the terminal result as a visible guard against an implicit
            # second read. Only an exact Retry or Stop may replace it.
            job.due = asyncio.get_running_loop().time() + _SETTLED_SECONDS
            return
        action = "status" if job.sent else "prepare"
        job.sent = True  # Even a timeout may have reached an active reader.
        try:
            progress, closed = await asyncio.wait_for(
                self._post(host, grant, action), _REQUEST_SECONDS
            )
        except httpx.HTTPStatusError as exc:
            if action == "prepare" and exc.response.status_code in _REFUSED:
                # A foreground reader can have joined concurrently. An
                # explicit refusal is a failure but not a closure receipt.
                job.refused = True
            self._uncertain(job)
            return
        except _UNAVAILABLE:
            self._uncertain(job)
            return
        if (
            host != self._host
            or job.withdrawn
            or not self._db.current_preparation(grant)
        ):
            return
        if closed and not job.closed:
            job.owner.source_closed(grant)
            job.closed = True
        job.progress = progress
        job.refused = False
        job.attempts = 0
        delay = (
            _SETTLED_SECONDS
            if job.closed and progress.state in _TERMINAL
            else _POLL_SECONDS
        )
        job.due = asyncio.get_running_loop().time() + delay

    def _forget(self, job: _Job) -> None:
        grant = job.grant
        if (
            not job.withdrawn
            and self._db.take_preparation_timeout(grant)
            and job.progress.state not in _TERMINAL
        ):
            if len(self._expired) >= _MAX_JOBS:
                self._expired.pop(next(iter(self._expired)))
            self._expired[grant.document_id] = Progress(grant.revision, "expired")
            logger.warning(
                "Native preparation timed out. Reindex the document in Documents."
            )
        self._jobs.pop(grant.revision, None)
        # Sweep acknowledged notices and any files previously held by readers.
        job.owner.cleanup_pending = True

    @staticmethod
    def _uncertain(job: _Job) -> None:
        if not job.attempts:
            if job.refused:
                logger.warning(
                    "GAIA refused native preparation. Check the running agent and retry the document."
                )
            else:
                logger.warning(
                    "Native preparation could not be confirmed. Checking its status while the upload is active."
                )
        job.progress = Progress(
            job.grant.revision, "failed" if job.refused else "unconfirmed"
        )
        job.attempts += 1
        delay = min(_POLL_SECONDS * 2 ** min(5, job.attempts - 1), _SETTLED_SECONDS)
        job.due = asyncio.get_running_loop().time() + delay

    async def _batch(self) -> None:
        try:
            owner = await self.attach()
        except _UNAVAILABLE:
            # Even when the daemon is unresponsive, local expiry and removal
            # are authoritative. Keep the copy for any still-live lease.
            for job in list(self._jobs.values()):
                if not self._db.current_preparation(job.grant):
                    self._forget(job)
                else:
                    if not job.closed or job.progress.state not in _INACTIVE:
                        self._uncertain(job)
            return
        host = self._host
        if owner and host:
            await asyncio.gather(
                *(self._step(host, job) for job in list(self._jobs.values()))
            )

    async def _run(self) -> None:
        retries = 0
        owner = None
        while not self._closing:
            self._wake.clear()
            try:
                # A detached host may have had a copy pinned during stop().
                # Retry that cleanup without contacting a replacement host.
                owner = self._db.document_preparations or owner
                if self._jobs:
                    await self._batch()
                if owner and owner.cleanup_pending:
                    owner.sweep()
            except sqlite3.Error:
                logger.warning(
                    "Cannot check native preparation while the library is unavailable."
                )
            if self._jobs:
                retries = 0
                due = min(job.due for job in self._jobs.values())
                delay = max(_POLL_SECONDS, due - asyncio.get_running_loop().time())
            elif owner and owner.cleanup_pending and retries < 4:
                delay = _POLL_SECONDS * 2**retries
                retries += 1
            else:
                return
            try:
                await asyncio.wait_for(self._wake.wait(), delay)
            except asyncio.TimeoutError:
                continue

    async def _cancel(self, host: _Host, grant: PreparationGrant) -> None:
        try:
            await asyncio.wait_for(self._post(host, grant, "cancel"), _PROBE_SECONDS)
        except _UNAVAILABLE:
            logger.warning(
                "Could not confirm native cancellation. The library has withdrawn this upload."
            )

    async def _stop_job(self, host: _Host, grant: PreparationGrant) -> None:
        async with self._slots:
            await self._cancel(host, grant)

    async def close(self) -> None:
        self._closing = True
        if self._worker and not self._worker.done():
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        if self._host:
            owner = self._db.document_preparations
            self._db.configure_document_preparation(
                agent_id="gaia",
                harness=fetch.NATIVE_FLAGSHIP,
                capabilities={},
                ready=self._ready,
            )
            try:
                await asyncio.wait_for(
                    asyncio.gather(
                        *(
                            self._stop_job(self._host, job.grant)
                            for job in self._jobs.values()
                            if job.sent
                        )
                    ),
                    _PROBE_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "The library withdrew its uploads. Native shutdown did not confirm every cancellation."
                )
            if owner and owner.cleanup_pending:
                owner.sweep()
        self._jobs.clear()
        self._expired.clear()
        self._host = None


@asynccontextmanager
async def document_dispatch(app, db: ChatDatabase):
    """Bracket desktop uploads. Exit after Python indexing drains, before DB close."""
    async with httpx.AsyncClient(
        verify=await client_ssl_context(),
        trust_env=False,
        follow_redirects=False,
        timeout=_REQUEST_SECONDS,
        # The two POST slots must leave room for the serialized version probe.
        limits=httpx.Limits(max_connections=3),
    ) as client:
        backend = DocumentDispatch(db, client)
        app.state.document_dispatch = backend
        try:
            yield backend
        finally:
            del app.state.document_dispatch
            await backend.close()
