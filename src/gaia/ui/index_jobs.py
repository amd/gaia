# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Folder indexing as a background job the Documents dialog can watch.

``POST /api/documents/index-folder`` used to index every file inside one
HTTP request: 16 files took half an hour, the client timed out, and the
work went on unseen (#10930). Now the request records an :class:`IndexJob`,
starts a task that indexes the files one at a time, and answers with the
job's id. ``GET /api/documents/index-jobs/{id}`` reports each file's state:
``queued``, ``extracting``, ``embedding`` (with chunk counts), ``done``,
``failed`` with its reason, or ``cancelled``. A job that breaks outside any
one file ends ``failed`` with its ``error``. Every file gets a waiting
library row when the job starts, so one GAIA never reached still shows,
marked interrupted, after any kind of exit.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from ._chat_helpers import index_progress

#: Finished jobs stay listed this long, so a dialog reopened later still
#: shows the result.
FINISHED_JOB_TTL_S = 600.0

#: At most this many finished jobs are kept, whatever their age.
MAX_FINISHED_JOBS = 20

#: Starts every job id this server process makes, so an id from before a
#: restart can be told from one that merely expired.
_RUN = uuid.uuid4().hex[:6]


def from_earlier_run(job_id: str) -> bool:
    """Whether *job_id* was made by a server process that has since ended."""
    return not job_id.startswith(f"{_RUN}-")


@dataclass
class JobFile:
    """One file of a folder job."""

    #: The path shown to the user, relative to the folder.
    file: str
    path: Path
    #: ``queued``, ``running``, ``done``, ``failed`` or ``cancelled``; the
    #: wire splits ``running`` into ``extracting`` and ``embedding``.
    state: str = "queued"
    doc_id: Optional[str] = None
    chunk_count: int = 0
    error: Optional[str] = None
    error_kind: Optional[str] = None
    #: The ``pending`` library row the job made for the file, if it had none.
    row_id: Optional[str] = None

    def snapshot(self, progress_key: str) -> Dict[str, Any]:
        state = self.state
        progress = index_progress(progress_key) if state == "running" else None
        chunks_done = chunks_total = pages_done = pages_total = None
        if state == "running":
            if progress is not None and progress.get("phase") == "embedding":
                state = "embedding"
                chunks_done = progress.get("done")
                chunks_total = progress.get("total")
            else:
                state = "extracting"
                if progress is not None and progress.get("phase") == "reading":
                    pages_done = progress.get("done")
                    pages_total = progress.get("total")
        return {
            "file": self.file,
            "state": state,
            "doc_id": self.doc_id,
            "chunk_count": self.chunk_count,
            "chunks_done": chunks_done,
            "chunks_total": chunks_total,
            "pages_done": pages_done,
            "pages_total": pages_total,
            "error": self.error,
            "error_kind": self.error_kind,
        }


@dataclass
class IndexJob:
    """A folder being added to the library, file by file."""

    folder: str
    recursive: bool
    files: List[JobFile]
    skipped: int = 0
    skipped_files: List[Dict[str, str]] = field(default_factory=list)
    skipped_files_truncated: bool = False
    skipped_images: int = 0
    id: str = field(default_factory=lambda: f"{_RUN}-{uuid.uuid4().hex[:12]}")
    #: ``running``, ``done``, ``cancelled``, or ``failed`` with ``error``.
    state: str = "running"
    #: Why the job as a whole failed; per-file failures are in ``errors``.
    error: Optional[str] = None
    documents: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    failures: List[Dict[str, Any]] = field(default_factory=list)
    task: Optional["asyncio.Task[None]"] = None
    started_at: float = field(default_factory=time.monotonic)
    finished_at: Optional[float] = None
    #: Set when the server is closing: the files left keep their waiting rows,
    #: which the next start marks interrupted, instead of the user's Stop dropping them.
    closing: bool = False

    def progress_key(self, index: int) -> str:
        return f"job:{self.id}:{index}"

    @property
    def running(self) -> bool:
        return self.state == "running"

    def finish(self, state: str) -> None:
        self.state = state
        self.finished_at = time.monotonic()
        for item in self.files:
            if item.state in ("queued", "running"):
                item.state = "cancelled"

    def cancel(self, closing: bool = False) -> bool:
        """Stop the job: the file it is on and the rest are left; files already added stay.

        With *closing*, the files left keep their waiting library rows, marked
        interrupted, with Retry, once GAIA starts again. Returns False when the
        job had already ended.
        """
        if not self.running:
            return False
        self.closing = self.closing or closing
        if self.task is not None and not self.task.done():
            self.task.cancel()
        else:
            self.finish("cancelled")
        return True

    def snapshot(self) -> Dict[str, Any]:
        files = [
            item.snapshot(self.progress_key(i)) for i, item in enumerate(self.files)
        ]
        return {
            "job_id": self.id,
            "state": self.state,
            "error": self.error,
            "folder": self.folder,
            "recursive": self.recursive,
            "files": files,
            "total": len(files),
            "indexed": sum(1 for f in self.files if f.state == "done"),
            "failed": len(self.errors),
            "skipped": self.skipped,
            "skipped_files": list(self.skipped_files),
            "skipped_files_truncated": self.skipped_files_truncated,
            "skipped_images": self.skipped_images,
            "documents": list(self.documents),
            "errors": list(self.errors),
            "failures": list(self.failures),
        }


class IndexJobs:
    """The jobs the server knows, running ones first."""

    def __init__(self) -> None:
        self._jobs: Dict[str, IndexJob] = {}

    def add(self, job: IndexJob) -> IndexJob:
        self._forget_old()
        self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Optional[IndexJob]:
        return self._jobs.get(job_id)

    def running(self) -> List[IndexJob]:
        return [job for job in self._jobs.values() if job.running]

    def all(self) -> List[IndexJob]:
        self._forget_old()
        return sorted(self._jobs.values(), key=lambda j: (not j.running, -j.started_at))

    def _forget_old(self) -> None:
        now = time.monotonic()
        finished = sorted(
            (job for job in self._jobs.values() if not job.running),
            key=lambda j: j.finished_at or 0.0,
        )
        over_cap = max(0, len(finished) - MAX_FINISHED_JOBS)
        for i, job in enumerate(finished):
            ended = job.finished_at or now
            if i < over_cap or now - ended > FINISHED_JOB_TTL_S:
                self._jobs.pop(job.id, None)
