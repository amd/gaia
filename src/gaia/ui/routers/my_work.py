# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Personal projects, follow-ups and a read-only index of recorded creations.

The same desktop profile as the chats owns this data. No copied conversations,
file contents, directory traversal, file opens, extra grants or background tasks.
"""

from __future__ import annotations

import os
import time
from datetime import date
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..database import ChatDatabase
from ..dependencies import get_db
from ..models import SessionSearchResult
from ..security import require_local_pc, require_ui_header

router = APIRouter(
    prefix="/api/my-work",
    tags=["my-work"],
    dependencies=[Depends(require_local_pc), Depends(require_ui_header)],
)
_KEY = "personal_workspace_v1"
_MAX_BYTES = 2_000_000


class _Record(BaseModel):
    """Reject unknown fields rather than losing them on a round trip."""

    model_config = ConfigDict(extra="forbid", strict=True)


class WorkLink(_Record):
    kind: Literal["chat", "document"]
    id: str = Field(min_length=1, max_length=256)
    message_id: Optional[int] = Field(gt=0, le=2**63 - 1)

    @model_validator(mode="after")
    def valid_target(self):
        if self.kind == "document" and self.message_id is not None:
            raise ValueError("Only chats have messages.")
        return self


class WorkProject(_Record):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    notes: str = Field(max_length=8000)
    next_step: str = Field(max_length=500)
    updated: int = Field(ge=0)
    archived: bool
    links: List[WorkLink] = Field(max_length=500)

    @model_validator(mode="after")
    def unique_links(self):
        if len({(link.kind, link.id, link.message_id) for link in self.links}) != len(
            self.links
        ):
            raise ValueError("A project cannot have duplicate links.")
        return self


class WorkWatch(_Record):
    """A comparison to make when the app receives its normal updates."""

    kind: Literal["chat", "document", "project", "schedule"]
    id: str = Field(min_length=1, max_length=256)
    note: str = Field(max_length=300)
    seen: str = Field(max_length=64000)
    due: Optional[int] = Field(gt=0, le=8640000000000000)
    paused: bool
    shelved: bool


_LAST_MS = 253402300799999  # End of year 9999, UTC.


class WorkTask(_Record):
    """An independently addressable project task. Owner is a local label.

    Keep this record free of private workspace state and source links. A future
    project member needs separate authorization, never a matching display name.
    Calendar days float locally. A timed deadline is one absolute instant.
    """

    id: str = Field(min_length=1, max_length=96, pattern=r"\S")
    project_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=240, pattern=r"\S")
    owner: str = Field(max_length=100)
    notes: str = Field(max_length=2000)
    status: Literal["open", "waiting", "done"]
    planned_date: Optional[str] = Field(max_length=10)
    due_date: Optional[str] = Field(max_length=10)
    due_at: Optional[int] = Field(ge=0, le=_LAST_MS)
    created_at: int = Field(ge=0, le=_LAST_MS)
    updated: int = Field(ge=0, le=_LAST_MS)
    completed_at: Optional[int] = Field(ge=0, le=_LAST_MS)

    @model_validator(mode="after")
    def valid_dates(self):
        for day in (self.planned_date, self.due_date):
            if day is not None and date.fromisoformat(day).isoformat() != day:
                raise ValueError("Use calendar dates in YYYY-MM-DD format.")
        if self.due_at is not None and self.due_date is not None:
            raise ValueError("Choose one deadline.")
        if (self.status == "done") != (self.completed_at is not None):
            raise ValueError("Only completed tasks need a completion time.")
        if self.updated < self.created_at or (
            self.completed_at is not None
            and not self.created_at <= self.completed_at <= self.updated
        ):
            raise ValueError("Invalid task timeline.")
        return self


class WorkDesk(_Record):
    revision: int = Field(ge=0)
    mode: Literal["personal", "examples", "hidden"]
    projects: List[WorkProject] = Field(max_length=500)
    tasks: List[WorkTask] = Field(default_factory=list, max_length=5000)
    watches: List[WorkWatch] = Field(max_length=500)
    dismissed: List[str] = Field(max_length=200)
    choices: List[str] = Field(max_length=40)

    @model_validator(mode="after")
    def unique_entries(self):
        project_ids = {p.id for p in self.projects}
        if len(project_ids) != len(self.projects):
            raise ValueError("Duplicate project.")
        if len({t.id for t in self.tasks}) != len(self.tasks):
            raise ValueError("Duplicate task.")
        if any(t.project_id not in project_ids for t in self.tasks):
            raise ValueError("Every task must belong to a project.")
        if len({(w.kind, w.id) for w in self.watches}) != len(self.watches):
            raise ValueError("Duplicate watch.")
        if any(len(x) > 320 for x in self.dismissed + self.choices):
            raise ValueError("Invalid suggestion key.")
        return self


def _read(raw: Optional[str]) -> WorkDesk:
    if raw is None:
        return WorkDesk(
            revision=0,
            mode="personal",
            projects=[],
            watches=[],
            dismissed=[],
            choices=[],
        )
    try:
        return WorkDesk.model_validate_json(raw)
    except ValidationError as exc:
        raise HTTPException(
            500,
            {
                "status": "unreadable",
                "message": "Could not read My work. Its saved data has been left in place.",
            },
        ) from exc


@router.get("")
def load_desk(db: ChatDatabase = Depends(get_db)) -> WorkDesk:
    """Get the current version. A chat reference alone reveals no chat text."""
    return _read(db.get_setting(_KEY))


@router.post("/set-aside")
def set_aside_desk(db: ChatDatabase = Depends(get_db)) -> WorkDesk:
    """Start again when the saved record can't be read, keeping it under its own key."""
    old = db.get_setting(_KEY)
    try:
        return _read(old)
    except HTTPException:
        fresh = _read(None)
    db.set_setting(f"{_KEY}.unreadable.{time.time_ns()}", old)
    if not db.compare_and_set_setting(_KEY, old, fresh.model_dump_json()):
        raise HTTPException(
            409, "My work changed in another window. Reload and review."
        )
    return fresh


@router.put("")
def save_desk(desk: WorkDesk, db: ChatDatabase = Depends(get_db)) -> WorkDesk:
    """Keep two open windows from silently overwriting one another's edits."""
    old = db.get_setting(_KEY)
    previous = _read(old)
    if previous.revision != desk.revision or (
        previous.tasks and "tasks" not in desk.model_fields_set
    ):
        raise HTTPException(
            409, "My work changed in another window. Reload and review."
        )
    new = desk.model_copy(update={"revision": desk.revision + 1})
    raw = new.model_dump_json()
    if len(raw.encode("utf-8")) > _MAX_BYTES:
        raise HTTPException(413, "My work is full. Shorten a note or remove old links.")
    if not db.compare_and_set_setting(_KEY, old, raw):
        raise HTTPException(
            409, "My work changed in another window. Reload and review."
        )
    return new


def forget_private_chat(
    db: ChatDatabase, session: dict, document_ids: List[str]
) -> None:
    """Take a deleted private chat's words out of the follows.

    Its follow goes. A file no chat holds any more becomes an ordinary library
    file, so a follow on it stays without the note written while it was private.
    """
    if not session.get("private") and session.get("kind") in (None, "chat"):
        return
    freed = {
        doc
        for doc in document_ids
        if not (db.get_document(doc) or {}).get("sessions_using")
    }
    while True:
        old = db.get_setting(_KEY)
        if old is None:
            return
        desk = _read(old)
        watches = [
            (
                w.model_copy(update={"note": ""})
                if w.kind == "document" and w.id in freed
                else w
            )
            for w in desk.watches
            if (w.kind, w.id) != ("chat", session["id"])
        ]
        if watches == desk.watches:
            return
        new = desk.model_copy(
            update={"watches": watches, "revision": desk.revision + 1}
        )
        # Another window saved in between: apply this to its version.
        if db.compare_and_set_setting(_KEY, old, new.model_dump_json()):
            return


class WorkExchangeRequest(_Record):
    chat: Optional[str] = Field(min_length=1, max_length=256)
    selected: List[int] = Field(max_length=500)
    before: Optional[int] = Field(gt=0, le=2**63 - 1)

    @model_validator(mode="after")
    def one_source(self):
        if (self.chat is None) == (not self.selected):
            raise ValueError("Choose one chat or a set of saved exchanges.")
        if self.selected and self.before is not None:
            raise ValueError("Only a chat can be paged.")
        if any(not 0 < mid < 2**63 for mid in self.selected):
            raise ValueError("Invalid message id.")
        return self


class WorkExchange(_Record):
    session_id: str
    message_id: int
    created_at: str
    excerpt: str


class WorkExchanges(_Record):
    items: List[WorkExchange]
    before: Optional[int]


@router.post("/exchanges")
def exchanges(
    request: WorkExchangeRequest, db: ChatDatabase = Depends(get_db)
) -> WorkExchanges:
    """Preview only answers the user asks to browse or has collected."""
    rows, cursor = db.work_exchanges(request.chat, request.selected, request.before)
    items = []
    for row in rows:
        text = row["excerpt"]
        row["excerpt"] = " ".join(text[:240].split()) + ("…" if len(text) > 240 else "")
        items.append(WorkExchange(**row))
    return WorkExchanges(items=items, before=cursor)


class WorkChatFilter(_Record):
    text: str = Field(min_length=1, max_length=240)


class WorkChatMatch(SessionSearchResult):
    message_id: Optional[int]


class WorkChatHits(_Record):
    query: str
    results: List[WorkChatMatch]
    truncated: bool


@router.post("/chats/search")
def find_chats(
    request: WorkChatFilter, db: ChatDatabase = Depends(get_db)
) -> WorkChatHits:
    """Match ordinary chats on this PC. Keep search terms out of URLs."""
    rows, truncated = db.search_sessions(request.text, work_only=True)
    return WorkChatHits(
        query=request.text,
        results=[WorkChatMatch(**row) for row in rows],
        truncated=truncated,
    )


class WorkCreationFilter(_Record):
    text: str = Field(max_length=240)
    project: Optional[str] = Field(min_length=1, max_length=128)
    before: Optional[int] = Field(gt=0, le=2**63 - 1)


class WorkCreation(_Record):
    session_id: str
    message_id: int
    created_at: str
    path: str
    key: str


class WorkCreations(_Record):
    items: List[WorkCreation]
    before: Optional[int]
    unreadable: int


@router.get("/creations")
def creations(
    before: Optional[int] = Query(None, gt=0, le=2**63 - 1),
    db: ChatDatabase = Depends(get_db),
) -> WorkCreations:
    """History, not a claim that any of these files still exist on disk.

    File operations use the selected chat's live Outputs and Changes controls.
    Don't stat arbitrary recorded paths (including network drives) to list them.
    """
    return _creation_page(db, WorkCreationFilter(text="", project=None, before=before))


@router.post("/creations/search")
def find_creations(
    request: WorkCreationFilter, db: ChatDatabase = Depends(get_db)
) -> WorkCreations:
    """Keep project ids and search text out of access logs."""
    return _creation_page(db, request)


def _creation_page(db: ChatDatabase, request: WorkCreationFilter) -> WorkCreations:
    chats = None
    picks = None
    if request.project:
        desk = _read(db.get_setting(_KEY))
        project = next((p for p in desk.projects if p.id == request.project), None)
        if not project:
            raise HTTPException(404, "This project is no longer available.")
        chats = [
            link.id
            for link in project.links
            if link.kind == "chat" and link.message_id is None
        ]
        picks = {
            link.message_id: link.id
            for link in project.links
            if link.message_id is not None
        }
    words = request.text.casefold().split()
    cursor = request.before
    items = []
    unreadable = 0
    # Bound sparse searches as well as result count. Return the next cursor.
    for _ in range(6 if words else 1):
        rows, cursor = db.creation_history(
            cursor, chats=chats, exchanges=list(picks) if picks else None
        )
        for row in rows:
            if chats is not None and row["session_id"] not in chats:
                if picks.get(row["id"]) != row["session_id"]:
                    continue
            found, bad = _recorded_paths(row, words)
            items.extend(found)
            unreadable += bad
        if not cursor or len(items) >= 36:
            break
    return WorkCreations(items=items, before=cursor, unreadable=unreadable)


def _recorded_paths(row: dict, words: List[str]) -> tuple[List[WorkCreation], int]:
    items = []
    unreadable = 0
    summary = row["summary"]
    if not isinstance(summary, dict) or not all(
        isinstance(summary.get(k, []), list) for k in ("outputs", "files")
    ):
        return [], 1
    seen = set()
    for source in summary.get("outputs", []) + summary.get("files", []):
        if not isinstance(source, dict):
            unreadable += 1
            continue
        path = source.get("path")
        if not isinstance(path, str) or not path.strip():
            continue
        if words:
            fields = (path + " " + (row["title"] or "")).casefold()
            if not all(word in fields for word in words):
                continue
        # Only absolute paths identify the same file across different chats.
        name = os.path.normcase(os.path.normpath(path))
        key = name if os.path.isabs(path) else f"{row['session_id']}:{name}"
        if key in seen:
            continue
        seen.add(key)
        items.append(
            WorkCreation(
                session_id=row["session_id"],
                message_id=row["id"],
                created_at=row["created_at"],
                path=path,
                key=key,
            )
        )
    return items, unreadable
