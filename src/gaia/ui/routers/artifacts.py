# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The document pane's endpoints: list, read, save and watch a chat's documents,
serve the pictures it made, and preview any other file an answer names."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from gaia.agents.base import file_snapshots
from gaia.logger import get_logger

from .. import artifacts, file_preview
from ..database import ChatDatabase
from ..dependencies import get_db, get_document_locks, require_session
from ..run_manager import run_manager
from ..security import from_local_pc, require_local_pc
from ..utils import harden_served_file

logger = get_logger(__name__)

router = APIRouter(tags=["artifacts"])

#: How often an open pane's file is checked for a change.
WATCH_INTERVAL_S = 0.5
KEEPALIVE_S = 30.0


class ArtifactItem(BaseModel):
    path: str
    name: str
    kind: str = Field(..., description="'markdown' or 'text'.")
    message_id: Optional[int] = None
    change: Optional[str] = None
    created_at: Optional[str] = None


class ArtifactFile(BaseModel):
    path: str
    name: str
    message_id: Optional[int] = None
    change: Optional[str] = None
    created_at: Optional[str] = None


class ArtifactList(BaseModel):
    session_id: str
    items: List[ArtifactItem]
    files: List[ArtifactFile] = Field(
        default_factory=list,
        description="The other files this chat wrote, which the pane doesn't show.",
    )


class ArtifactContent(BaseModel):
    path: str
    name: str
    kind: str
    content: str
    version: str = Field(..., description="Names this content; a save sends it back.")
    size: int
    modified: float
    read_only_reason: Optional[str] = Field(
        None, description="'encoding' or 'hard_link' when the pane may not save it."
    )


class ArtifactPreview(BaseModel):
    path: str
    status: str = Field(..., description="'ok', or why the file can't be shown.")
    text: str = Field("", description="A document's first lines.")
    size: Optional[int] = Field(None, description="Bytes on disk.")
    modified: Optional[float] = None
    openable: bool = Field(
        False, description="Its own app may open it: not a script or web page."
    )
    picture: bool = Field(False, description="The image route serves it.")


class ArtifactPreviews(BaseModel):
    items: List[ArtifactPreview]


class PreviewInfo(BaseModel):
    path: str
    name: str
    size: int
    modified: float
    version: str = Field(..., description="Changes whenever the file does.")
    viewer: Literal[
        "image",
        "pdf",
        "markdown",
        "text",
        "json",
        "table",
        "html",
        "audio",
        "video",
        "document",
        "empty",
        "none",
    ] = Field(..., description="How to show it; 'none' has no preview.")
    openable: bool = Field(..., description="Its own app may open it.")


class PreviewTable(BaseModel):
    name: str = Field(..., description="The sheet's name; empty for a CSV.")
    rows: List[List[str]]
    more_rows: bool
    more_columns: bool


class PreviewContent(BaseModel):
    format: Literal["text", "slides", "tables", "pages"]
    text: str = Field("", description="Slides are separated by a form feed.")
    tables: List[PreviewTable] = Field(default_factory=list)
    pages: List[Tuple[float, float]] = Field(
        default_factory=list, description="A PDF's page sizes, in points."
    )
    page_count: int = 0
    truncated: bool = Field(False, description="Only the start of the file is here.")


class ArtifactSave(BaseModel):
    path: str
    content: str
    base_version: str = Field(
        ..., description="The version the edit started from; a mismatch is a 409."
    )


class ArtifactSaved(BaseModel):
    path: str
    version: str
    size: int
    modified: float


def _refusal(status: int, code: str, message: str, **extra: Any) -> HTTPException:
    """An error whose ``status`` the page translates; a conflict adds ``version``."""
    return HTTPException(
        status_code=status, detail={"message": message, "status": code, **extra}
    )


async def _run(call, *args, failure: str = "Could not complete this request") -> Any:
    """Run a document operation, naming what failed in the 500 answer."""
    try:
        return await asyncio.to_thread(call, *args)
    except artifacts.ArtifactError as e:
        raise _refusal(e.status, e.code, e.detail, **e.extra) from e
    except (OSError, ValueError) as e:
        raise HTTPException(status_code=500, detail=f"{failure}: {e}") from e
    except file_snapshots.SnapshotError as e:
        raise HTTPException(
            status_code=500,
            detail=f"Could not read what this chat changed: {e}",
        ) from e


@router.get("/api/sessions/{session_id}/artifacts", response_model=ArtifactList)
async def list_artifacts(session_id: str, db: ChatDatabase = Depends(get_db)):
    """The documents this chat wrote that the pane can show, and its other files."""
    require_session(db, session_id)
    found = await _run(
        artifacts.list_artifacts,
        db,
        session_id,
        failure="Could not list this chat's documents",
    )
    return {
        "session_id": session_id,
        "items": [f for f in found if f["kind"] is not None],
        "files": [f for f in found if f["kind"] is None],
    }


@router.get(
    "/api/sessions/{session_id}/artifacts/content", response_model=ArtifactContent
)
async def read_artifact(session_id: str, path: str, db: ChatDatabase = Depends(get_db)):
    """One of the chat's documents in full."""
    require_session(db, session_id)
    return await _run(
        artifacts.read_artifact,
        db,
        session_id,
        path,
        failure="Could not open this document",
    )


@router.get(
    "/api/sessions/{session_id}/artifacts/previews", response_model=ArtifactPreviews
)
async def preview_artifacts(
    session_id: str,
    path: List[str] = Query(...),
    db: ChatDatabase = Depends(get_db),
):
    """The size of several of the chat's files, and a document's first lines."""
    require_session(db, session_id)
    items = await _run(
        artifacts.preview_artifacts,
        db,
        session_id,
        path,
        failure="Could not read these files",
    )
    return {"items": items}


async def _previewed(
    request: Request, db: ChatDatabase, session_id: str, path: str
) -> Path:
    """*path*, once this chat may show it to whoever is asking."""
    require_session(db, session_id)
    return await _run(
        partial(file_preview.locate, on_pc=from_local_pc(request)),
        db,
        session_id,
        path,
        failure="Could not open this file",
    )


@router.get("/api/sessions/{session_id}/artifacts/preview", response_model=PreviewInfo)
async def preview_file(
    session_id: str, path: str, request: Request, db: ChatDatabase = Depends(get_db)
):
    """What one file is and how to show it, for the pane beside the chat."""
    resolved = await _previewed(request, db, session_id, path)
    return await _run(
        file_preview.describe, resolved, failure="Could not open this file"
    )


@router.get(
    "/api/sessions/{session_id}/artifacts/preview/content",
    response_model=PreviewContent,
)
async def preview_content(
    session_id: str, path: str, request: Request, db: ChatDatabase = Depends(get_db)
):
    """The start of a file as text, its tables, or a PDF's page sizes."""
    resolved = await _previewed(request, db, session_id, path)
    return await _run(
        file_preview.read_content, resolved, failure="Could not read this file"
    )


@router.get(
    "/api/sessions/{session_id}/artifacts/preview/page",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}, "description": "The page."}},
)
async def preview_page(
    session_id: str,
    path: str,
    page: int,
    request: Request,
    width: int = 1200,
    db: ChatDatabase = Depends(get_db),
):
    """One page of a PDF as a picture, so nothing inside the PDF ever runs."""
    resolved = await _previewed(request, db, session_id, path)
    data = await _run(
        file_preview.render_page,
        resolved,
        page,
        width,
        failure="Could not draw this page",
    )
    return _untrusted(Response(data, media_type="image/png"), path)


@router.get(
    "/api/sessions/{session_id}/artifacts/preview/media",
    response_class=Response,
    responses={
        200: {"content": {"audio/*": {}, "video/*": {}}, "description": "The file."},
        206: {"description": "The part of it the Range header asked for."},
    },
)
async def preview_media(
    session_id: str, path: str, request: Request, db: ChatDatabase = Depends(get_db)
):
    """A sound or video for an ``<audio>`` or ``<video>``, in the parts it asks for."""
    resolved = await _previewed(request, db, session_id, path)
    stream, size, media_type = await _run(
        file_preview.open_media, resolved, failure="Could not open this file"
    )
    headers = {"Accept-Ranges": "bytes"}
    try:
        part = file_preview.parse_range(request.headers.get("range"), size)
    except artifacts.ArtifactError as e:
        stream.close()
        raise HTTPException(
            status_code=e.status,
            detail={"message": e.detail, "status": e.code},
            headers={"Content-Range": f"bytes */{size}"},
        ) from e
    start, end = part or (0, size - 1)
    if part:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)
    return _untrusted(
        StreamingResponse(
            file_preview.read_span(stream, start, end),
            status_code=206 if part else 200,
            media_type=media_type,
            headers=headers,
        ),
        path,
    )


#: On top of the sandbox: opened on its own, a picture may load nothing at all.
_IMAGE_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:"


@router.get(
    "/api/sessions/{session_id}/artifacts/image",
    response_class=Response,
    responses={200: {"content": {"image/*": {}}, "description": "The picture."}},
)
async def read_image(
    session_id: str, path: str, request: Request, db: ChatDatabase = Depends(get_db)
):
    """One of the pictures this chat made or may show, for an ``<img>``."""
    resolved = await _previewed(request, db, session_id, path)
    data, media_type = await _run(
        artifacts.read_image, resolved, failure="Could not open this picture"
    )
    return _untrusted(Response(data, media_type=media_type), path)


def _untrusted(response: Response, path: str) -> Response:
    """*response* so that, opened on its own, it can run and load nothing."""
    response = harden_served_file(response, path)
    response.headers["Content-Security-Policy"] = _IMAGE_CSP
    # Another program may change or delete the file at any time.
    response.headers["Cache-Control"] = "private, no-cache"
    return response


@router.put(
    "/api/sessions/{session_id}/artifacts/content",
    response_model=ArtifactSaved,
    dependencies=[Depends(require_local_pc)],
)
async def save_artifact(
    session_id: str,
    body: ArtifactSave,
    request: Request,
    db: ChatDatabase = Depends(get_db),
    document_locks: dict = Depends(get_document_locks),
):
    """Save the user's edit; 409 with the current version when the file moved on.

    Allowed while a turn is running: the agent re-reads a file that changed
    since it last read it, so both work on one document.
    """
    require_session(db, session_id)
    # Undo holds this lock from its user-edit check through its restore. A save
    # waits for it instead of landing inside that window and being overwritten.
    # It is not the chat's turn lock: autosaves still work while GAIA replies.
    document_lock = document_locks.setdefault(session_id, asyncio.Lock())
    async with document_lock:
        saved = await _run(
            artifacts.write_artifact,
            db,
            session_id,
            body.path,
            body.content,
            body.base_version,
            failure="Could not save this document",
        )
        # A turn can start while the write runs in its worker thread. Decide
        # whether this edit needs recording only once the write has landed.
        lock = request.app.state.session_locks.get(session_id)
        busy = (lock is not None and lock.locked()) or run_manager.is_running(
            session_id
        )
        if busy:
            # The turn will record this file as it stands when it ends; Undo
            # must know part of that is the user's.
            await _run(
                artifacts.note_user_edit,
                session_id,
                saved["path"],
                failure="Could not record this edit for Undo",
            )
    return saved


@router.get("/api/sessions/{session_id}/artifacts/events")
async def watch_artifact(
    session_id: str, path: str, request: Request, db: ChatDatabase = Depends(get_db)
):
    """SSE: the document's version now, then again each time the file changes.

    Events: ``{"type": "changed", "version", "size"}``, ``{"type": "deleted"}``
    and, when the file can no longer be read, ``{"type": "error", "status"}``,
    after which the stream ends.
    """
    require_session(db, session_id)
    resolved = await _run(
        artifacts.locate, db, session_id, path, failure="Could not open this document"
    )

    return _watch(resolved, artifacts.state_of, request)


@router.get("/api/sessions/{session_id}/artifacts/preview/events")
async def watch_preview(
    session_id: str, path: str, request: Request, db: ChatDatabase = Depends(get_db)
):
    """SSE: the same events as ``/artifacts/events``, for a previewed file."""
    resolved = await _previewed(request, db, session_id, path)
    return _watch(resolved, file_preview.state_of, request)


def _watch(
    resolved: Path, state_of: Callable[[Path], Dict[str, Any]], request: Request
) -> StreamingResponse:
    async def generate():
        stamp: Any = object()
        sent: Optional[Dict[str, Any]] = None
        idle = 0.0
        while not await request.is_disconnected():
            now = artifacts.stamp_of(resolved)
            if now != stamp:
                stamp = now
                state = await asyncio.to_thread(state_of, resolved)
                if state != sent:
                    sent = state
                    idle = 0.0
                    yield f"data: {json.dumps(state)}\n\n"
                    if state["type"] == "error":
                        return
            await asyncio.sleep(WATCH_INTERVAL_S)
            idle += WATCH_INTERVAL_S
            if idle >= KEEPALIVE_S:
                idle = 0.0
                yield ": keepalive\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")
