# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Document management endpoints for GAIA Agent UI.

Handles document listing, upload-by-path, indexing status, cancellation,
deletion, folder indexing, and the document file monitor status.

The ``_index_document`` function is accessed through ``gaia.ui.server``
so that test patches applied to ``gaia.ui.server._index_document`` take
effect correctly.
"""

import asyncio
import hashlib
import logging
import os
import sqlite3
import sys
import tempfile
import unicodedata
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from gaia.disk_full import DISK_FULL, disk_full_message, full_drive, is_disk_full
from gaia.security import read_block
from gaia.upload_names import reserve_copy_path, unsafe_name_char
from gaia.utils.image_formats import IMAGE_EXTENSIONS

from .._chat_helpers import (
    ModelServerIndexError,
    index_progress,
)
from ..database import ChatDatabase, is_waiting_hash
from ..dependencies import get_db, get_index_jobs, get_indexing_tasks, get_upload_locks
from ..document_preparation import (
    DocumentPreparations,
    PreparationGrant,
    UploadChanged,
    UploadSnapshot,
    copy_upload,
    preparation_directory,
)
from ..index_jobs import IndexJob, IndexJobs, JobFile, from_earlier_run
from ..models import (
    DocumentListResponse,
    DocumentResponse,
    DocumentUploadRequest,
    IndexFolderJobResponse,
    IndexFolderRequest,
    IndexJobCancelResponse,
    IndexJobListResponse,
    SkippedReason,
    WireModel,
)
from ..security import from_local_pc, refuse_on_device_listener
from ..session_environment import path_error_reason
from ..utils import (
    ALLOWED_EXTENSIONS,
    EMBEDDER_MISSING_HINT,
    FOLDER_INDEX_EXTENSIONS,
    compute_file_hash,
    compute_file_hash_from_fd,
    doc_to_response,
    document_copies_dir,
    ensure_document_path_allowed,
    forget_document_cache,
    harden_served_file,
    managed_documents_dir,
    safe_open_document,
    unsupported_type_message,
)
from .harness import refuse_documents_when_off

logger = logging.getLogger(__name__)

router = APIRouter(tags=["documents"])


class IndexProgressResponse(WireModel):
    """How far a running index has got."""

    phase: Literal["starting", "reading", "embedding"]
    done: int
    total: Optional[int]


class DocumentStatusResponse(WireModel):
    """A document's indexing status."""

    id: str
    indexing_status: str
    chunk_count: int
    is_active: bool
    progress: Optional[IndexProgressResponse]


class DocumentCancelResponse(WireModel):
    """Confirmation that a document's indexing was cancelled."""

    cancelled: bool
    id: str


class DocumentDeleteResponse(WireModel):
    """Confirmation that a document was removed from the library."""

    deleted: bool


# ── Blob upload configuration ────────────────────────────────────────────────

# Maximum size for a blob-uploaded document. Matches /api/files/upload for
# consistency; path-based uploads (where the user already owns the file)
# have no server-enforced cap.
MAX_DOCUMENT_UPLOAD_SIZE = 20 * 1024 * 1024  # 20 MB

# Streaming chunk size for multipart blob upload.
UPLOAD_CHUNK_SIZE = 64 * 1024  # 64 KB

# Length of the random hex ID in a partial upload's name.
MANAGED_ID_LEN = 12

# Longest an add waits for the outcome; a slower file answers as ``indexing``.
_QUICK_INDEX_S = 1.0

_NO_TEXT = "GAIA found no text to read in this file."

# How many skipped filenames folder indexing reports before it truncates.
_MAX_INDEX_FOLDER_SKIPPED = 50

# Desktop artifacts that still count as skipped but do not deserve a named slot.
_UNNAMED_OS_FILES = frozenset({".ds_store", "desktop.ini", "ehthumbs.db", "thumbs.db"})


_CREDENTIAL_FILE_DETAIL = (
    "This file holds credentials or keys, so GAIA won't add it to the library "
    "or serve it. Open it yourself if you need it."
)


def _refuse_secret(path: Path) -> None:
    """403 when *path* holds credentials or keys, the files the read tools refuse."""
    if read_block(str(path))[0]:
        raise HTTPException(status_code=403, detail=_CREDENTIAL_FILE_DETAIL)


def _is_unnamed_skip(relative: Path) -> bool:
    """Hide dot-paths and OS artifacts from the named list, not from the count."""
    return any(part.startswith(".") for part in relative.parts) or (
        relative.name.lower() in _UNNAMED_OS_FILES
    )


def _short_id() -> str:
    """Return a short random hex identifier for partial upload names."""
    return uuid.uuid4().hex[:MANAGED_ID_LEN]


def _server_mod():
    """Lazily resolve ``gaia.ui.server`` for patchable function access."""
    return sys.modules["gaia.ui.server"]


def _copy_fd_to_temp(fd: int, suffix: str) -> Path:
    """Copy content from an open fd to a temp file. Returns temp file path."""
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=suffix, prefix="gaia_upload_")
    try:
        try:
            copy_upload(fd, tmp_fd)
        finally:
            os.close(tmp_fd)
    except BaseException:
        _cleanup_temp(Path(tmp_path))
        raise
    return Path(tmp_path)


def _cleanup_temp(path: Path) -> None:
    """Remove a temp file, logging but not raising on failure."""
    try:
        path.unlink(missing_ok=True)
    except Exception as e:
        logger.warning("Failed to clean up temp file %s: %s", path, e)


def _is_server_owned(filepath: str) -> bool:
    """Return True if *filepath* lives in a folder the server owns.

    That is GAIA's documents folder or its folder of document copies. Used by
    ``delete_document`` to decide whether to unlink the on-disk file.
    User-provided paths (from ``upload-path``) are NOT server-owned and must
    be left untouched on delete.
    """
    try:
        resolved = Path(filepath).resolve()
        return any(
            resolved.is_relative_to(owned.resolve())
            for owned in (managed_documents_dir(), document_copies_dir())
        )
    except (OSError, ValueError):
        return False


def _sanitize_stem(stem: str, max_length: int = 80) -> str:
    """Sanitize a filename stem for safe cross-platform filesystem use.

    Replaces characters that are illegal on Windows (``<>:"/\\|?*``), the
    two PowerShell string-literal metacharacters (apostrophe and backtick),
    and control characters with underscores, trims leading/trailing whitespace
    and dots (Windows disallows trailing dots/spaces), and truncates to *max_length*
    characters. Returns ``"file"`` if nothing usable remains.

    Invisible and line-breaking characters (Unicode control, format and
    separator categories) and characters drawn like a slash are replaced too,
    since the name is shown to the model and the user as part of the path.

    The returned stem becomes the on-disk name, with an id in front only when
    that name is taken (see ``reserve_copy_path``). The purpose of preserving
    the original name is so downstream consumers (RAG tools, the LLM) can
    recognize the document by its human-readable name.
    """
    cleaned = "".join(
        "_" if unsafe_name_char(c) else c for c in unicodedata.normalize("NFC", stem)
    )
    cleaned = cleaned.strip(" .")
    cleaned = cleaned[:max_length]
    return cleaned or "file"


def _is_settled(doc: dict) -> bool:
    """Whether *doc* is indexed or being indexed, so adding its file again changes nothing."""
    status = doc.get("indexing_status")
    return status in ("pending", "indexing") or (
        status == "complete" and bool(doc.get("chunk_count"))
    )


def _already_added(db: ChatDatabase, file_hash: str) -> Optional[dict]:
    """The row to answer with when this content needs no indexing: its file is there and settled."""
    doc = db.get_document_by_hash(file_hash)
    if doc and _is_settled(doc) and Path(doc.get("filepath") or "").is_file():
        return doc
    return None


def _index_in_background(
    db: ChatDatabase,
    indexing_tasks: dict,
    *,
    source: Path,
    filename: str,
    filepath: str,
    file_hash: str,
    file_size: int,
    file_mtime: float,
    source_is_temp: bool = False,
    snapshot: Optional[UploadSnapshot] = None,
) -> Tuple[str, asyncio.Task]:
    """List a file in the library as ``indexing``, then index it in a task.

    Every single-file add goes through here, so the row is there from the
    start: closing the window or reloading the app loses nothing, and the row
    ends ``complete``, ``failed`` with its reason, or ``cancelled``.

    *source* is what gets read; with *source_is_temp* it is deleted afterwards.
    Runs without awaiting, so two adds of one file can't both start.
    """
    try:
        doc = db.add_document(
            filename=filename,
            filepath=filepath,
            file_hash=file_hash,
            file_size=file_size,
            file_mtime=file_mtime,
            snapshot=snapshot,
        )
    except sqlite3.Error:
        # Nothing lists this copy, so nothing would ever remove it.
        if snapshot is None:
            _cleanup_temp(source)
        raise
    doc_id = doc["id"]
    if Path(doc["filepath"]) != source:
        # The row has its own file. Read this checked copy, then drop it.
        source_is_temp = True
    started = db.update_document_status(
        doc_id, "indexing", chunk_count=0, last_error=None, snapshot=snapshot
    )
    if snapshot and not started:
        raise HTTPException(
            status_code=409,
            detail="The document changed while being added. Add it again.",
        )
    running = indexing_tasks.pop(doc_id, None)
    if running is not None:
        running.cancel()
    index_document = _server_mod()._index_document

    async def _run() -> None:
        def settle(status: str, **fields) -> None:
            # Cancelled, removed or added again meanwhile: the row isn't this task's.
            if indexing_tasks.get(doc_id) is asyncio.current_task():
                db.update_document_status(doc_id, status, snapshot=snapshot, **fields)

        try:
            chunks = await index_document(
                source,
                display_name=filename,
                progress_key=doc_id,
                **({"private_copy": True} if snapshot else {}),
            )
            if chunks:
                settle("complete", chunk_count=chunks)
                logger.info("Indexed %s: %d chunks", filename, chunks)
            else:
                settle("failed", last_error=_NO_TEXT, chunk_count=0)
                logger.warning("Indexing %s produced 0 chunks", filename)
        except asyncio.CancelledError:
            settle("cancelled")
            logger.info("Indexing cancelled for %s", filename)
        except Exception as e:  # pylint: disable=broad-except
            reason = _failure_text(e)
            if snapshot:
                from gaia.rag.sdk import name_file_for_user

                reason = name_file_for_user(reason, str(source), filename)
            settle("failed", last_error=reason, error_kind=_failure_kind(e))
            logger.error(
                "Indexing failed for %s: %s",
                filename,
                reason if snapshot else e,
                exc_info=not snapshot,
            )
        finally:
            if indexing_tasks.get(doc_id) is asyncio.current_task():
                del indexing_tasks[doc_id]

    task = asyncio.create_task(_run())
    # Not in _run: a task cancelled before it starts never gets there.
    if snapshot is not None:
        task.add_done_callback(lambda _: snapshot.finished())
    elif source_is_temp:
        task.add_done_callback(lambda _: _cleanup_temp(source))
    indexing_tasks[doc_id] = task
    return doc_id, task


async def _added_document(
    db: ChatDatabase, doc_id: str, task: asyncio.Task
) -> DocumentResponse:
    """The added file's row: its outcome if that comes quickly, else still ``indexing``."""
    await asyncio.wait({task}, timeout=_QUICK_INDEX_S)
    doc = db.get_document(doc_id)
    if doc is None:
        raise HTTPException(
            status_code=404, detail="The document was removed while it was being added"
        )
    return doc_to_response(doc)


# ── Endpoints ────────────────────────────────────────────────────────────────


@router.get("/api/documents", response_model=DocumentListResponse)
async def list_documents(db: ChatDatabase = Depends(get_db)):
    """List all documents in the library."""
    docs = db.list_documents()
    total_size = sum(d.get("file_size", 0) for d in docs)
    total_chunks = sum(d.get("chunk_count", 0) for d in docs)

    return DocumentListResponse(
        documents=[doc_to_response(d) for d in docs],
        total=len(docs),
        total_size_bytes=total_size,
        total_chunks=total_chunks,
    )


async def _preparation_owner(
    db: ChatDatabase, caller: Request | None
) -> DocumentPreparations | None:
    if caller is None:
        return db.document_preparations
    if not from_local_pc(caller):
        return None
    dispatch = getattr(caller.app.state, "document_dispatch", None)
    return await dispatch.for_upload(db) if dispatch else None


@router.post(
    "/api/documents/upload-path",
    response_model=DocumentResponse,
    dependencies=[
        Depends(refuse_on_device_listener),
        Depends(refuse_documents_when_off),
    ],
)
async def upload_by_path(
    request: DocumentUploadRequest,
    db: ChatDatabase = Depends(get_db),
    indexing_tasks: dict = Depends(get_indexing_tasks),
    upload_locks: dict = Depends(get_upload_locks),
    caller: Request = None,
):
    """Index a document by file path (for Electron/local use).

    Uses O_NOFOLLOW + fstat to prevent TOCTOU races. Copies file to a temp
    location before indexing so downstream RAG operations work on a stable
    copy. Per-file locking serializes concurrent uploads of the same path.

    Answers like ``upload``: see :func:`_added_document`.
    """
    # An empty path resolves to the CWD, so it would be judged by whatever
    # directory the server happens to run from. Refuse it outright.
    if not request.filepath:
        raise HTTPException(status_code=400, detail="File path is required")

    # Security: reject null bytes before resolve() — it raises an unhandled
    # ValueError on an embedded NUL, bypassing every check below.
    if "\x00" in request.filepath:
        raise HTTPException(status_code=400, detail="Invalid file path")

    # ``~`` is the user's home, as safe_open_document reads it, so check that path.
    expanded = os.path.expanduser(request.filepath)
    # Resolve once — used for both the lock key and safe_open validation
    try:
        resolved = Path(expanded).resolve()
    except (ValueError, OSError) as e:  # too long for the OS
        raise HTTPException(
            status_code=400, detail=f"Invalid file path: {path_error_reason(e)}"
        ) from e
    ensure_document_path_allowed(Path(expanded))
    _refuse_secret(resolved)
    if resolved.is_relative_to(preparation_directory()):
        raise HTTPException(status_code=403, detail="Choose the original document.")
    lock = upload_locks.setdefault(str(resolved), asyncio.Lock())

    async with lock:
        owner = await _preparation_owner(db, caller)
        # Atomic open with O_NOFOLLOW + fstat validation (no TOCTOU window)
        with safe_open_document(request.filepath) as (fd, file_stat, safe_filepath):
            file_size = file_stat.st_size
            file_mtime = file_stat.st_mtime
            file_hash = compute_file_hash_from_fd(fd)
            existing = _already_added(db, file_hash)
            if existing:
                return doc_to_response(existing)
            # One process-controlled file, even if two readers need it.
            try:
                snapshot = (
                    owner.stage(fd, safe_filepath, file_stat, file_hash)
                    if owner
                    else None
                )
                temp_path = (
                    snapshot.path
                    if snapshot
                    else _copy_fd_to_temp(fd, safe_filepath.suffix)
                )
            except UploadChanged as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        # fd is auto-closed by context manager here

        try:
            doc_id, task = _index_in_background(
                db,
                indexing_tasks,
                source=temp_path,
                source_is_temp=True,
                filename=safe_filepath.name,
                filepath=str(safe_filepath),
                file_hash=file_hash,
                file_size=file_size,
                file_mtime=file_mtime,
                snapshot=snapshot,
            )
        except BaseException:
            if snapshot:
                snapshot.finished()
            raise
    return await _added_document(db, doc_id, task)

    # Lock entries are intentionally never removed: asyncio.Lock.release() sets
    # _locked=False before the next waiter resumes, so lock.locked() would
    # return False even with a pending waiter, causing a pop that breaks
    # serialization. Lock objects are cheap and the key space is bounded by
    # the number of distinct file paths ever uploaded.


@router.post(
    "/api/documents/upload",
    response_model=DocumentResponse,
    dependencies=[Depends(refuse_documents_when_off)],
)
async def upload_document_blob(
    file: UploadFile = File(...),
    db: ChatDatabase = Depends(get_db),
    indexing_tasks: dict = Depends(get_indexing_tasks),
):
    """Index a document from an uploaded blob.

    This is the drag-and-drop / browser-mode entry point. Unlike
    ``upload-path`` (which takes a server-side filesystem path), this
    endpoint accepts the file content directly as multipart form data —
    required because browser File objects do not expose an absolute
    filesystem path.

    The blob is streamed to ``document_copies_dir()`` with an abort-on-overflow
    size check, deduplicated by SHA-256 content hash, then indexed the way
    ``upload-path`` does. Files are capped at ``MAX_DOCUMENT_UPLOAD_SIZE``.

    A file that fails to index keeps its copy and a ``failed`` row with the
    reason, for its Retry; removing the row removes the copy.
    """
    # 1. Validate filename
    if not file.filename:
        raise HTTPException(status_code=400, detail="No file provided")
    if "\x00" in file.filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    # Strip any path components the client might have sent (defense in depth;
    # we never use this value as a filesystem path, but it's stored in the
    # db for display and returned to the frontend).
    # Composed, so a macOS (decomposed) name matches the one the model writes.
    display_name = unicodedata.normalize("NFC", Path(file.filename).name)
    ext = Path(display_name).suffix.lower()

    # 2. Validate extension against the strict document set
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=unsupported_type_message(display_name),
        )

    # 3. Ensure the copies directory exists. Not GAIA's documents folder: every
    # chat may use that one, and this copy is only for the chats it's attached to.
    copies_dir = document_copies_dir()
    try:
        copies_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.error("Failed to create document copies dir %s: %s", copies_dir, e)
        raise HTTPException(
            status_code=500, detail="Failed to prepare document storage"
        )

    # 4. Stream-write to a .partial file, hashing as we go, aborting on
    # oversize. try/finally ensures the partial is cleaned up on any exit
    # path (including ClientDisconnect and CancelledError).
    partial_path: Path | None = copies_dir / f"{_short_id()}.partial"
    final_path: Path | None = None
    hasher = hashlib.sha256()
    bytes_written = 0

    try:
        try:
            with open(partial_path, "wb") as out:
                while True:
                    chunk = await file.read(UPLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    bytes_written += len(chunk)
                    if bytes_written > MAX_DOCUMENT_UPLOAD_SIZE:
                        max_mb = f"{MAX_DOCUMENT_UPLOAD_SIZE // (1024 * 1024)}"
                        raise HTTPException(
                            status_code=413,
                            detail={
                                "status": "too_large",
                                "message": f"File too large. Maximum size is {max_mb} MB.",
                                "max_mb": max_mb,
                            },
                        )
                    hasher.update(chunk)
                    out.write(chunk)
        except HTTPException:
            raise
        except OSError as e:
            logger.error("Failed to write blob upload to %s: %s", partial_path, e)
            raise HTTPException(status_code=500, detail="Failed to save uploaded file")

        if bytes_written == 0:
            raise HTTPException(
                status_code=400,
                detail={"status": "empty_file", "message": "Uploaded file is empty"},
            )

        file_hash = hasher.hexdigest()

        # 5. Dedup by hash: content that is indexed, or being indexed, needs
        # nothing more. A failed, stopped or gone one is indexed again below.
        existing = _already_added(db, file_hash)
        if existing:
            logger.info(
                "Blob upload dedup: %s matches existing doc %s",
                display_name,
                existing.get("id"),
            )
            return doc_to_response(existing)

        # 6. Promote partial -> final (atomic rename) under the sanitized
        # original name, so the agent reads and quotes the name the person
        # gave; an id is added only when that name is taken. After this,
        # `partial_path` is cleared so the finally block won't unlink our
        # now-final file.
        safe_stem = _sanitize_stem(Path(display_name).stem)
        try:
            final_path = reserve_copy_path(
                copies_dir,
                safe_stem,
                ext,
                taken=lambda p: db.path_held_by_other_content(str(p), file_hash),
            )
            os.replace(partial_path, final_path)
        except OSError as e:
            logger.error("Failed to promote %s -> %s: %s", partial_path, final_path, e)
            if final_path is not None:
                _cleanup_temp(final_path)
            raise HTTPException(status_code=500, detail="Failed to save uploaded file")
        partial_path = None  # ownership transferred
    finally:
        if partial_path is not None:
            _cleanup_temp(partial_path)

    # 7. List it, then index it.
    doc_id, task = _index_in_background(
        db,
        indexing_tasks,
        source=final_path,
        filename=display_name,
        filepath=str(final_path),
        file_hash=file_hash,
        file_size=bytes_written,
        file_mtime=final_path.stat().st_mtime,
    )
    return await _added_document(db, doc_id, task)


@router.get(
    "/api/documents/{doc_id}/status",
    response_model=DocumentStatusResponse,
    response_model_exclude_unset=True,
)
async def get_document_status(
    doc_id: str,
    db: ChatDatabase = Depends(get_db),
    indexing_tasks: dict = Depends(get_indexing_tasks),
):
    """Get current indexing status for a document."""
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    is_active = doc_id in indexing_tasks
    return {
        "id": doc_id,
        "indexing_status": doc.get("indexing_status", "complete"),
        "chunk_count": doc.get("chunk_count", 0),
        "is_active": is_active,
        "progress": index_progress(doc_id),
    }


_INLINE_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}


@router.get(
    "/api/documents/{doc_id}/file",
    response_class=FileResponse,
    responses={
        200: {
            "content": {"application/octet-stream": {}},
            "description": "The document's file, in its own media type.",
        }
    },
    dependencies=[Depends(refuse_on_device_listener)],
)
async def get_document_file(doc_id: str, db: ChatDatabase = Depends(get_db)):
    """Serve a library document's file inline, so a citation can open it at its page."""
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    path = Path(doc.get("filepath") or "")
    real = Path(ensure_document_path_allowed(path))
    if path.is_symlink():
        raise HTTPException(status_code=403, detail="Symbolic links are not served")
    if not real.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"{doc.get('filename') or doc_id} is no longer on disk at {path}",
        )
    if not _is_server_owned(str(real)):
        _refuse_secret(real)
    # FileResponse opens the file only once headers are out, cutting the reply.
    try:
        with open(real, "rb"):
            pass
    except PermissionError as e:
        raise HTTPException(
            status_code=403,
            detail=f"{doc.get('filename') or doc_id} can't be opened: "
            "this account isn't allowed to read it, or another program has it "
            "locked.",
        ) from e
    response = FileResponse(
        path=str(real),
        media_type=_INLINE_MEDIA_TYPES.get(
            path.suffix.lower(), "application/octet-stream"
        ),
        filename=doc.get("filename") or path.name,
        content_disposition_type="inline",
    )
    return harden_served_file(response, path.name)


@router.post(
    "/api/documents/{doc_id}/cancel",
    response_model=DocumentCancelResponse,
    response_model_exclude_unset=True,
)
async def cancel_indexing(
    doc_id: str,
    db: ChatDatabase = Depends(get_db),
    indexing_tasks: dict = Depends(get_indexing_tasks),
    jobs: IndexJobs = Depends(get_index_jobs),
):
    """Cancel a running background indexing task.

    A file a folder job is still waiting to reach is taken out of the job
    and its waiting row removed; the one it is reading now is stopped with
    the folder's Stop adding.
    """
    task = indexing_tasks.get(doc_id)
    if not task:
        for job in jobs.running():
            item = next((f for f in job.files if f.row_id == doc_id), None)
            if item is None:
                continue
            if item.state != "queued":
                raise HTTPException(
                    status_code=409,
                    detail={
                        "status": "folder_job_file_running",
                        "message": f'"{item.path.name}" is being added now as part '
                        "of a folder. Press Stop adding in Documents to stop it.",
                    },
                )
            db.delete_document(doc_id)
            logger.info("Took %s out of folder job %s", item.path.name, job.id)
            return {"cancelled": True, "id": doc_id}
        raise HTTPException(
            status_code=404, detail="No active indexing task for this document"
        )
    task.cancel()
    db.update_document_status(doc_id, "cancelled")
    indexing_tasks.pop(doc_id, None)
    logger.info("Indexing cancelled by user for document %s", doc_id)
    return {"cancelled": True, "id": doc_id}


@router.post(
    "/api/documents/{doc_id}/reindex",
    response_model=DocumentResponse,
    dependencies=[Depends(refuse_documents_when_off)],
)
async def reindex_document(
    doc_id: str,
    db: ChatDatabase = Depends(get_db),
    caller: Request = None,
):
    """Re-run the RAG indexing pipeline for a document.

    Clears any previous failure, sets status to 'indexing', runs the full
    indexing pipeline, then marks the document 'complete' on success or
    'failed' (with last_error set) on failure.  Always raises loudly on
    error — never returns 200 while leaving the document in a bad state.
    """
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    filepath = doc.get("filepath")
    if not filepath or not Path(filepath).exists():
        raise HTTPException(
            status_code=422,
            detail=f"File not found on disk for document {doc_id!r}",
        )
    if not _is_server_owned(filepath):
        _refuse_secret(Path(filepath))
        if not is_waiting_hash(doc.get("file_hash")):
            owner = await _preparation_owner(db, caller)
            if owner:
                updated = await _prepare_reindex(db, doc, owner, caller)
                if updated is not None:
                    return updated

    db.update_document_status(doc_id, "indexing", last_error=None)

    _index_document = _server_mod()._index_document
    temp_path = None
    try:
        # Index a process-controlled temp copy opened atomically with
        # O_NOFOLLOW + fstat -- the same TOCTOU/symlink hardening the upload
        # path uses, rather than re-reading the stored path directly.
        with safe_open_document(filepath) as (fd, file_stat, safe_filepath):
            temp_path = _copy_fd_to_temp(fd, safe_filepath.suffix)
        chunk_count = await _index_document(
            temp_path,
            display_name=doc.get("filename") or safe_filepath.name,
            progress_key=doc_id,
        )
        # A folder file that was never reached gets its content key now.
        content_hash = (
            await asyncio.to_thread(compute_file_hash, Path(temp_path))
            if is_waiting_hash(doc.get("file_hash"))
            else None
        )
    except Exception as exc:
        error_msg = _failure_text(exc)
        error_kind = _failure_kind(exc)
        db.update_document_status(
            doc_id,
            "failed",
            last_error=error_msg,
            error_kind=error_kind,
        )
        logger.error("Reindex failed for %s: %s", doc_id, exc, exc_info=True)
        if error_kind == "embedder_missing":
            raise HTTPException(
                status_code=409, detail={"status": error_kind, "message": error_msg}
            ) from exc
        raise HTTPException(
            status_code=500,
            detail="Reindex failed; see server logs for details",
        ) from exc
    finally:
        if temp_path is not None:
            _cleanup_temp(temp_path)

    if content_hash is not None:
        holder = db.get_document_by_hash(content_hash)
        if holder is not None:
            # The same bytes already have a row: one row per content, so this one goes.
            db.delete_document(doc_id)
            logger.info(
                "Retried %s holds the same content as %s; kept that row",
                doc_id,
                holder["id"],
            )
            return doc_to_response(holder)
        db.reindex_document(
            doc_id,
            content_hash,
            file_stat.st_mtime,
            chunk_count=chunk_count,
            file_size=file_stat.st_size,
        )
    db.update_document_status(doc_id, "complete", chunk_count=chunk_count)
    logger.info("Reindex complete for %s: %d chunks", doc_id, chunk_count)

    updated = db.get_document(doc_id)
    if updated is None:
        raise HTTPException(
            status_code=404, detail="Document was deleted during reindex"
        )
    return doc_to_response(updated)


async def retry_preparation(
    db: ChatDatabase, caller: Request, doc_id: str, revision: int
):
    """Private desktop Retry. A stale card cannot retarget a newer preparation."""
    refuse_documents_when_off()
    owner = await _preparation_owner(db, caller)
    if owner:
        target = caller.app.state.document_dispatch.retry_target(doc_id, revision)
        doc = db.get_document(doc_id)
        if target and doc and not _is_server_owned(doc["filepath"]):
            _refuse_secret(Path(doc["filepath"]))
            updated = await _prepare_reindex(db, doc, owner, caller, target)
            if updated is not None:
                return updated
    raise HTTPException(
        status_code=409,
        detail="Cannot retry this preparation. Refresh Documents and reindex the file.",
    )


async def _prepare_reindex(
    db: ChatDatabase,
    doc: dict,
    owner: DocumentPreparations,
    caller: Request | None,
    expected: PreparationGrant | None = None,
):
    dispatch = caller.app.state.document_dispatch if caller else None
    slot = dispatch.reserve_reindex(doc["id"]) if dispatch else nullcontext(True)
    with slot as available:
        if not available:
            if expected or owner.reindex_blocked(doc["id"]):
                raise _preparation_busy()
            return None
        with safe_open_document(doc["filepath"]) as (fd, info, path):
            try:
                snapshot = owner.stage(fd, path, info, compute_file_hash_from_fd(fd))
            except UploadChanged as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        if not snapshot:
            if owner.reindex_blocked(doc["id"], copy_size=info.st_size):
                raise _preparation_busy()
            return None
        try:
            return await _reindex_snapshot(db, doc, snapshot, expected)
        finally:
            snapshot.finished()


def _preparation_busy() -> HTTPException:
    return HTTPException(
        status_code=429,
        detail="Document preparation is full. Wait a few minutes and try again.",
    )


async def _reindex_snapshot(
    db: ChatDatabase,
    doc: dict,
    snapshot: UploadSnapshot,
    expected: PreparationGrant | None,
):
    """Read one checked copy and publish only if this attempt still owns the row."""
    from gaia.rag.sdk import name_file_for_user

    doc_id = doc["id"]
    name = doc.get("filename") or snapshot.original.name
    if not db.begin_document_reindex(doc_id, doc["file_hash"], snapshot, expected):
        raise HTTPException(
            status_code=409,
            detail="The document changed. Refresh Documents and try again.",
        )
    try:
        count = await _server_mod()._index_document(
            snapshot.path, display_name=name, progress_key=doc_id, private_copy=True
        )
        if not count:
            raise ValueError(_NO_TEXT)
        settled = db.update_document_status(
            doc_id, "complete", chunk_count=count, snapshot=snapshot
        )
    except asyncio.CancelledError:
        db.update_document_status(doc_id, "cancelled", snapshot=snapshot)
        raise
    except Exception as exc:
        reason = name_file_for_user(_failure_text(exc), str(snapshot.path), name)
        kind = _failure_kind(exc)
        duplicate = isinstance(
            exc, sqlite3.IntegrityError
        ) and "documents.file_hash" in str(exc)
        if duplicate:
            reason = "This file matches another document already in the library."
        db.update_document_status(
            doc_id, "failed", last_error=reason, error_kind=kind, snapshot=snapshot
        )
        logger.error("Reindex failed for %s: %s", name, reason)
        if kind == "embedder_missing":
            raise HTTPException(
                status_code=409, detail={"status": kind, "message": reason}
            ) from None
        if duplicate:
            raise HTTPException(status_code=409, detail=reason) from None
        raise HTTPException(
            status_code=500,
            detail=f"Could not reindex {name}. Check Documents for details.",
        ) from None
    updated = db.get_document(doc_id)
    if updated is None:
        raise HTTPException(
            status_code=404, detail="Document was deleted during reindex"
        )
    if not settled:
        raise HTTPException(
            status_code=409,
            detail="The document changed. Refresh Documents and try again.",
        )
    return doc_to_response(updated)


@router.delete(
    "/api/documents/{doc_id}",
    response_model=DocumentDeleteResponse,
    response_model_exclude_unset=True,
)
async def delete_document(
    doc_id: str,
    db: ChatDatabase = Depends(get_db),
    indexing_tasks: dict = Depends(get_indexing_tasks),
):
    """Remove a document from the library, stopping its indexing if it is running.

    For blob-uploaded documents (files the server owns under
    ``document_copies_dir()``), the on-disk file is also unlinked as a
    best-effort cleanup. User-owned files from ``upload-path`` are left
    alone.
    """
    # Fetch first so we know the filepath even after deletion. This also
    # distinguishes "not found" from "found but db delete race lost."
    doc = db.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    running = indexing_tasks.pop(doc_id, None)
    if running is not None:
        running.cancel()

    if not db.delete_document(doc_id):
        # Row vanished between fetch and delete (concurrent delete).
        # Treat as not found — idempotent for the caller.
        raise HTTPException(status_code=404, detail="Document not found")

    # Best-effort filesystem cleanup for server-owned files.
    filepath = doc.get("filepath")
    if filepath and _is_server_owned(filepath):
        _cleanup_temp(Path(filepath))

    # Its extracted text, chunks and vectors would otherwise outlive it.
    try:
        if not is_waiting_hash(doc["file_hash"]):
            await asyncio.to_thread(forget_document_cache, doc["file_hash"])
    except (OSError, ValueError) as e:
        logger.error(
            "Deleted document %s, but its search cache could not be removed: %s. "
            "Delete GAIA's cache/rag folder to remove it.",
            doc_id,
            e,
        )

    return {"deleted": True}


_SERVER_OUT = {
    "embedder_missing": EMBEDDER_MISSING_HINT,
    "model_server_down": "GAIA's model server isn't answering. GAIA adds this "
    "document once it is back.",
    "model_server_busy": "GAIA's model server was too busy to add this "
    "document. Retry it.",
    "model_server_failed": "GAIA's model server stopped while reading this "
    "document. Retry it.",
}


def _failure_text(error: BaseException) -> str:
    """A failed row's reason: one plain sentence when the model server failed.

    The server's raw error (often its JSON body) belongs in the log, not the UI.
    """
    if isinstance(error, ModelServerIndexError) and error.kind in _SERVER_OUT:
        return _SERVER_OUT[error.kind]
    if is_disk_full(error):
        return disk_full_message(full_drive(error))
    return str(error)


def _failure_kind(error: BaseException) -> Optional[str]:
    """The named cause a failed row carries, for the UI to word; None without one."""
    return DISK_FULL if is_disk_full(error) else getattr(error, "kind", None)


def _record_failed_document(
    db: ChatDatabase, filepath: Path, file_hash: str, error: Exception
) -> None:
    """Give a file that failed to index a library row saying why, to retry from."""
    try:
        file_stat = filepath.stat()
    except OSError:
        file_stat = None
    doc = db.add_document(
        filename=filepath.name,
        filepath=str(filepath),
        file_hash=file_hash,
        file_size=file_stat.st_size if file_stat else 0,
        chunk_count=0,
        file_mtime=file_stat.st_mtime if file_stat else None,
    )
    # The same bytes indexed fine, or are indexing, from elsewhere: leave that row.
    if _is_settled(doc):
        return
    db.update_document_status(
        doc["id"],
        "failed",
        last_error=_failure_text(error),
        error_kind=_failure_kind(error),
    )


@router.post(
    "/api/documents/index-folder",
    response_model=IndexFolderJobResponse,
    dependencies=[
        Depends(refuse_on_device_listener),
        Depends(refuse_documents_when_off),
    ],
)
async def index_folder(
    request: IndexFolderRequest,
    db: ChatDatabase = Depends(get_db),
    jobs: IndexJobs = Depends(get_index_jobs),
):
    """Start adding every supported document in a folder to the library.

    Scans the folder for files with extensions in FOLDER_INDEX_EXTENSIONS
    and answers at once with a job whose files are all ``queued``. A task
    then indexes them one at a time; ``GET /api/documents/index-jobs/{id}``
    reports each file's state. Every file new to the library gets a
    ``pending`` row at once, which becomes ``complete`` or ``failed`` as it
    finishes, or interrupted if GAIA ends first. Refused with 409 while
    another folder job runs.
    Images are skipped and counted apart: they index only when picked one by
    one. A file that fails gets a ``failed`` library row with the reason, so
    it can be retried, and is left out of ``documents``.

    Args:
        request: Contains folder_path and recursive flag.
    """
    folder_path = request.folder_path

    # Security: reject null bytes
    if "\x00" in folder_path:
        raise HTTPException(status_code=400, detail="Invalid folder path")

    raw_folder = Path(os.path.expanduser(folder_path))

    # Same check as upload-path, and before any filesystem access
    # (is_symlink/exists/is_dir can throw PermissionError on protected paths).
    resolved = Path(ensure_document_path_allowed(raw_folder))
    staging = preparation_directory()
    if resolved.is_relative_to(staging):
        raise HTTPException(status_code=403, detail="Choose the original folder.")

    # Check symlink after home restriction
    try:
        if raw_folder.is_symlink():
            raise HTTPException(
                status_code=400, detail="Symbolic links are not supported"
            )
    except PermissionError:
        raise HTTPException(status_code=403, detail="Access denied")

    if not resolved.exists():
        raise HTTPException(status_code=404, detail="Folder not found")

    if not resolved.is_dir():
        raise HTTPException(status_code=400, detail="Path is not a directory")

    # One folder at a time: they would only queue for the one embedder anyway.
    busy = jobs.running()
    if busy:
        raise HTTPException(
            status_code=409,
            detail={
                "status": "folder_job_running",
                "message": f'A folder is already being added ("{busy[0].folder}"). '
                "Wait for it to finish, or press Stop adding in Documents, then "
                "add this one.",
                "folder": busy[0].folder,
            },
        )

    # Collect all candidate files
    candidate_files: List[Path] = []
    skipped = 0
    skipped_files: List[Dict[str, str]] = []
    skipped_files_truncated = False
    skipped_images = 0

    def record_skipped(item: Path, reason: SkippedReason) -> None:
        nonlocal skipped_files_truncated
        relative = item.relative_to(resolved)
        if _is_unnamed_skip(relative):
            return
        skipped_files.append({"file": relative.as_posix(), "reason": reason})
        if len(skipped_files) > _MAX_INDEX_FOLDER_SKIPPED:
            skipped_files.pop()
            skipped_files_truncated = True

    try:
        pattern_iter = resolved.rglob("*") if request.recursive else resolved.iterdir()
        for item in pattern_iter:
            # An active copy can belong to another app sharing this home.
            if item.is_relative_to(staging) or item.is_symlink() or not item.is_file():
                continue
            if item.suffix.lower() in FOLDER_INDEX_EXTENSIONS:
                if read_block(str(item))[0]:
                    skipped += 1
                    record_skipped(item, "credential_file")
                    continue
                candidate_files.append(item)
            elif item.suffix.lower() in IMAGE_EXTENSIONS:
                skipped_images += 1
            else:
                skipped += 1
                record_skipped(item, "unsupported_type")
    except PermissionError:
        raise HTTPException(
            status_code=403,
            detail="Permission denied while scanning folder",
        )

    job = jobs.add(
        IndexJob(
            folder=str(resolved),
            recursive=request.recursive,
            files=[
                JobFile(file=item.relative_to(resolved).as_posix(), path=item)
                for item in sorted(candidate_files)
            ],
            skipped=skipped,
            skipped_files=skipped_files,
            skipped_files_truncated=skipped_files_truncated,
            skipped_images=skipped_images,
        )
    )

    if not candidate_files:
        job.finish("done")
        return job.snapshot()

    # Rows first, so however this process ends, the files it never reached
    # show in the library as interrupted, with Retry.
    waiting = db.add_waiting_documents(
        [(item.path.name, str(item.path), _size_of(item.path)) for item in job.files]
    )
    for item in job.files:
        item.row_id = waiting.get(str(item.path))

    logger.info(
        "Indexing %d files from %s (recursive=%s) as job %s",
        len(candidate_files),
        resolved,
        request.recursive,
        job.id,
    )
    job.task = asyncio.create_task(_run_index_job(job, db))
    return job.snapshot()


def _size_of(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        # Its turn in the job reports why it can't be read.
        return 0


def _drop_waiting_row(db: ChatDatabase, item: JobFile) -> None:
    """Remove the job's waiting row for *item* if nothing took it over.

    Its file's content may already have a row elsewhere, or the user stopped
    the job before reaching it.
    """
    if item.row_id is None:
        return
    row = db.get_document(item.row_id)
    if row is not None and is_waiting_hash(row.get("file_hash")):
        db.delete_document(item.row_id)
    item.row_id = None


async def _run_index_job(job: IndexJob, db: ChatDatabase) -> None:
    """Index a job's files one at a time, recording each one's outcome on it.

    Each file new to the library already has a ``pending`` row (see
    ``index_folder``), which its outcome replaces. Cancelling the task stops
    the file being indexed and marks it and the queued ones ``cancelled``;
    files already added stay. The user's Stop drops the rows of the rest; when
    GAIA is closing they stay, and the next start marks them interrupted, with
    Retry. The embedder is loaded once for the whole folder. An error outside
    any one file ends the job ``failed`` with its ``error``, and the files it
    never reached get ``failed`` rows with that reason, so they can be retried.
    """
    from .._chat_helpers import one_embedder_load

    _index_document = _server_mod()._index_document
    loop = asyncio.get_running_loop()
    try:
        with one_embedder_load():
            for index, item in enumerate(job.files):
                if item.row_id is not None and db.get_document(item.row_id) is None:
                    # Its waiting row was removed: the user doesn't want it added.
                    item.state = "cancelled"
                    item.row_id = None
                    continue
                item.state = "running"
                file_hash = None
                try:
                    file_hash = await loop.run_in_executor(
                        None, compute_file_hash, item.path
                    )
                    file_stat = item.path.stat()
                    chunk_count = await _index_document(
                        item.path, progress_key=job.progress_key(index)
                    )
                    if chunk_count == 0:
                        raise ValueError(_NO_TEXT)
                    doc = db.add_document(
                        filename=item.path.name,
                        filepath=str(item.path),
                        file_hash=file_hash,
                        file_size=file_stat.st_size,
                        chunk_count=chunk_count,
                        file_mtime=file_stat.st_mtime,
                    )
                    # A row an earlier failure or interruption left says failed until now.
                    if doc.get("indexing_status") != "complete":
                        db.update_document_status(
                            doc["id"], "complete", chunk_count=chunk_count
                        )
                        doc = db.get_document(doc["id"])
                    if doc["id"] != item.row_id:
                        _drop_waiting_row(db, item)
                    item.state = "done"
                    item.doc_id = doc["id"]
                    item.chunk_count = chunk_count
                    job.documents.append(doc_to_response(doc))
                except asyncio.CancelledError:  # pylint: disable=try-except-raise
                    raise
                except Exception as e:  # pylint: disable=broad-except
                    # One file's failure ends that file, not the folder.
                    logger.warning("Failed to index %s: %s", item.path, e)
                    item.state = "failed"
                    item.error = _failure_text(e)
                    item.error_kind = _failure_kind(e)
                    job.errors.append(f"{item.path.name}: {item.error}")
                    job.failures.append(
                        {"file": item.path.name, "kind": item.error_kind}
                    )
                    try:
                        if file_hash is not None:
                            _record_failed_document(db, item.path, file_hash, e)
                            _drop_waiting_row(db, item)
                        elif item.row_id is not None:
                            # Unreadable, so no content key: its waiting row says why.
                            db.update_document_status(
                                item.row_id,
                                "failed",
                                last_error=item.error,
                                error_kind=item.error_kind,
                            )
                    except Exception as record_err:  # pylint: disable=broad-except
                        logger.error(
                            "Could not record the failed row for %s: %s",
                            item.path,
                            record_err,
                            exc_info=True,
                        )
                        job.errors[-1] += f" (no library row: {record_err})"
    except asyncio.CancelledError:
        if not job.closing:
            for item in job.files:
                if item.state in ("queued", "running"):
                    _drop_waiting_row(db, item)
        job.finish("cancelled")
        logger.info(
            "Folder job %s %s: %d indexed, %d failed",
            job.id,
            "interrupted by shutdown" if job.closing else "cancelled",
            len(job.documents),
            len(job.errors),
        )
        raise
    except Exception as e:  # pylint: disable=broad-except
        # The task is the job's boundary: it must end, or the dialog polls forever.
        logger.error(
            "Folder job %s for %s failed: %s", job.id, job.folder, e, exc_info=True
        )
        left = [item for item in job.files if item.state in ("queued", "running")]
        job.error = _failure_text(e) or type(e).__name__
        # Not added to ``errors``: those count the files the job actually tried.
        for item in left:
            item.state = "failed"
            item.error = job.error
        job.finish("failed")
        for item in left:
            if item.row_id is None:
                continue
            try:
                db.update_document_status(item.row_id, "failed", last_error=job.error)
            except Exception as record_err:  # pylint: disable=broad-except
                logger.error(
                    "Could not mark %s failed after folder job %s broke: %s",
                    item.path,
                    job.id,
                    record_err,
                    exc_info=True,
                )
    else:
        job.finish("done")
        logger.info(
            "Folder job %s complete: %d indexed, %d failed",
            job.id,
            len(job.documents),
            len(job.errors),
        )


@router.get("/api/documents/index-jobs", response_model=IndexJobListResponse)
async def list_index_jobs(jobs: IndexJobs = Depends(get_index_jobs)):
    """The folder jobs this server knows: running ones first, then recent finished ones."""
    return {"jobs": [job.snapshot() for job in jobs.all()]}


@router.get("/api/documents/index-jobs/{job_id}", response_model=IndexFolderJobResponse)
async def get_index_job(job_id: str, jobs: IndexJobs = Depends(get_index_jobs)):
    """How far a folder job has got, file by file."""
    job = jobs.get(job_id)
    if job is None:
        if from_earlier_run(job_id):
            raise HTTPException(
                status_code=404,
                detail={
                    "status": "folder_job_interrupted",
                    "message": "GAIA closed while this folder was being added, "
                    "so it stopped partway. The files it hadn't added are in the "
                    "library marked interrupted; click Retry on each to add it.",
                },
            )
        raise HTTPException(
            status_code=404,
            detail={
                "status": "folder_job_expired",
                "message": "This folder job ended more than ten minutes ago; "
                "the library lists what it added.",
            },
        )
    return job.snapshot()


@router.post(
    "/api/documents/index-jobs/{job_id}/cancel",
    response_model=IndexJobCancelResponse,
)
async def cancel_index_job(job_id: str, jobs: IndexJobs = Depends(get_index_jobs)):
    """Stop a folder job: the file it is on and the rest are left. Files already added stay in the library."""
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="No such folder job")
    if not job.cancel():
        raise HTTPException(status_code=409, detail="This folder job has already ended")
    logger.info("Folder job %s cancelled by the user", job_id)
    return {"cancelled": True, "job_id": job_id}
