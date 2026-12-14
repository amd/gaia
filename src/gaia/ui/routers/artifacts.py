# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The document pane's endpoints: list, read, save and watch a chat's documents."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from gaia.agents.base import file_snapshots
from gaia.logger import get_logger

from .. import artifacts
from ..database import ChatDatabase
from ..dependencies import get_db, get_document_locks
from ..run_manager import run_manager
from ..security import require_local_pc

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


class ArtifactList(BaseModel):
    session_id: str
    items: List[ArtifactItem]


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
    online: Optional[bool] = Field(
        None,
        description="For a web page: whether it may use the web (the chat's internet).",
    )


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


def _require_session(db: ChatDatabase, session_id: str) -> None:
    if db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")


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
    """The documents this chat wrote that the pane can show."""
    _require_session(db, session_id)
    items = await _run(
        artifacts.list_artifacts,
        db,
        session_id,
        failure="Could not list this chat's documents",
    )
    return {"session_id": session_id, "items": items}


@router.get(
    "/api/sessions/{session_id}/artifacts/content", response_model=ArtifactContent
)
async def read_artifact(session_id: str, path: str, db: ChatDatabase = Depends(get_db)):
    """One of the chat's documents in full."""
    _require_session(db, session_id)
    return await _run(
        artifacts.read_artifact,
        db,
        session_id,
        path,
        failure="Could not open this document",
    )


@router.get("/api/sessions/{session_id}/artifacts/page", response_class=HTMLResponse)
async def render_page(session_id: str, path: str, db: ChatDatabase = Depends(get_db)):
    """One of the chat's HTML pages, for the pane's sandboxed frame only.

    The page is untrusted: its policy gives it an opaque origin, so it never
    shares the app's cookies or storage; it reaches the web only when the chat's
    internet is on, and never GAIA's backend.
    """
    _require_session(db, session_id)
    page, policy = await _run(artifacts.page_html, db, session_id, path)
    return HTMLResponse(
        page,
        headers={
            "Content-Security-Policy": policy,
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Permissions-Policy": artifacts.PAGE_PERMISSIONS,
        },
    )


class PageDataSave(BaseModel):
    path: str
    key: str
    value: Optional[str] = Field(
        None,
        description="The value as the page stored it (JSON text); null removes the key.",
    )


class PageData(BaseModel):
    path: str
    data: Dict[str, str]


@router.get("/api/sessions/{session_id}/artifacts/data", response_model=PageData)
async def read_page_data(
    session_id: str, path: str, db: ChatDatabase = Depends(get_db)
):
    """What a web page in the chat saved, key by key."""
    _require_session(db, session_id)
    data = await _run(artifacts.page_data, db, session_id, path)
    return {"path": path, "data": data}


@router.put("/api/sessions/{session_id}/artifacts/data")
async def save_page_data(
    session_id: str, body: PageDataSave, db: ChatDatabase = Depends(get_db)
):
    """Save one key a web page stored, or remove it."""
    _require_session(db, session_id)
    return await _run(
        artifacts.save_page_data, db, session_id, body.path, body.key, body.value
    )


@router.delete("/api/sessions/{session_id}/artifacts/data")
async def clear_page_data(
    session_id: str, path: str, db: ChatDatabase = Depends(get_db)
):
    """Forget everything a web page saved."""
    _require_session(db, session_id)
    return await _run(artifacts.clear_page_data, db, session_id, path)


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
    _require_session(db, session_id)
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
    _require_session(db, session_id)
    resolved = await _run(
        artifacts.locate, db, session_id, path, failure="Could not open this document"
    )

    async def generate():
        stamp: Any = object()
        sent: Optional[Dict[str, Any]] = None
        idle = 0.0
        while not await request.is_disconnected():
            now = artifacts.stamp_of(resolved)
            if now != stamp:
                stamp = now
                state = await asyncio.to_thread(artifacts.state_of, resolved)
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
