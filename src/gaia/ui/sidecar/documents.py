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
from ..document_preparation import DocumentPreparations, PreparationGrant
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


def _running():
    if (
        ALLOWED_PATHS_ENV in os.environ
        or not harness_modes.current().on("document_search")
        or (fetch.pinned_flagship() or fetch.saved_flagship()) != fetch.NATIVE_FLAGSHIP
    ):
        return None
    return daemon_client.running_handle(
        "gaia", program=fetch.NATIVE_FLAGSHIP, timeout=_PROBE_SECONDS
    )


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
