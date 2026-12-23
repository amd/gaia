# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A chat's git view: branch, uncommitted work, pull request and worktree.

Reads are plain GETs. A write to a repository takes the chat's lock, so it
never runs beside the agent's own git, and needs ``confirmed``; Auto-fix's
saved settings take no lock, so it can be turned off while the agent works.
Commits, branches, pushes and pull requests are the agent's work in the chat.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from gaia.agents.base import file_snapshots
from gaia.logger import get_logger
from gaia.security import AllowedPathsEnvError

from .. import session_repo
from ..database import ChatDatabase
from ..dependencies import get_db
from ..security import audit_approval, require_local_pc
from ..session_git import GitActionError

logger = get_logger(__name__)

router = APIRouter(tags=["git"])


class _Confirmed(BaseModel):
    root: str
    confirmed: bool = Field(
        False, description="True only after the user confirmed it in a dialog."
    )


class DiscardHunkRequest(_Confirmed):
    path: str
    hunk: int = Field(..., ge=0)
    expected: str = Field(..., description="The hunk as the user saw it.")


class AutofixRequest(_Confirmed):
    enabled: bool
    # The pull request the user was shown; needed to turn Auto-fix on.
    repo: Optional[str] = Field(None, max_length=200)
    number: Optional[int] = Field(None, ge=1)


class RemoveWorktreeRequest(_Confirmed):
    ignored: List[str] = Field(
        default_factory=list,
        description="Files git ignores that the dialog said are deleted too.",
    )


class AutofixClaimRequest(BaseModel):
    root: str
    keys: List[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        ..., min_length=1, max_length=50
    )
    # True when Auto-fix made the claim, which uses one of its rounds.
    auto: bool = False
    # The pull request the work was read from; an Auto-fix claim must name it.
    repo: Optional[str] = Field(None, max_length=200)
    number: Optional[int] = Field(None, ge=1)


class SummaryRequest(BaseModel):
    session_ids: List[str] = Field(default_factory=list, max_length=500)


class InspectRequest(BaseModel):
    path: str = Field(..., min_length=1)


def _session(db: ChatDatabase, session_id: str) -> dict:
    session = db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return session


async def _read(fn, *args):
    try:
        return await asyncio.to_thread(fn, *args)
    except GitActionError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except (file_snapshots.SnapshotError, AllowedPathsEnvError) as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


async def _act(http_request: Request, session_id: str, fn, *args):
    lock = http_request.app.state.session_locks.setdefault(session_id, asyncio.Lock())
    if lock.locked():
        raise HTTPException(
            status_code=409,
            detail="GAIA is still working in this chat. Try again once it finishes.",
        )
    async with lock:
        try:
            return await asyncio.to_thread(fn, *args)
        except GitActionError as e:
            logger.warning("Git action in session %s refused: %s", session_id, e)
            raise HTTPException(status_code=400, detail=str(e)) from e
        except (file_snapshots.SnapshotError, AllowedPathsEnvError) as e:
            raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/sessions/{session_id}/git/status")
async def git_status(session_id: str, db: ChatDatabase = Depends(get_db)):
    """Branch, remote state and uncommitted files of each repository the chat works in."""
    return await _read(session_repo.status, db, _session(db, session_id))


@router.get("/api/sessions/{session_id}/git/diff")
async def git_diff_files(
    session_id: str,
    root: str = Query(...),
    scope: str = Query("working", pattern="^(working|branch)$"),
    db: ChatDatabase = Depends(get_db),
):
    """The files that differ: uncommitted work, or the branch against its base."""
    return await _read(
        session_repo.diff_files, db, _session(db, session_id), root, scope
    )


@router.get("/api/sessions/{session_id}/git/diff/file")
async def git_diff_file(
    session_id: str,
    root: str = Query(...),
    path: str = Query(...),
    old_path: Optional[str] = Query(None),
    scope: str = Query("working", pattern="^(working|branch)$"),
    db: ChatDatabase = Depends(get_db),
):
    """One file's unified diff."""
    return await _read(
        session_repo.diff_file,
        db,
        _session(db, session_id),
        root,
        scope,
        path,
        old_path,
    )


@router.get("/api/sessions/{session_id}/git/pr")
async def git_pr(
    session_id: str, root: str = Query(...), db: ChatDatabase = Depends(get_db)
):
    """The current branch's pull request and its checks, read from GitHub now."""
    return await _read(session_repo.pull_request, db, _session(db, session_id), root)


@router.post("/api/sessions/{session_id}/git/autofix")
async def git_autofix(
    session_id: str,
    body: AutofixRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Turn Auto-fix on or off; turning it on needs confirmation on the PC running GAIA."""
    if body.enabled:
        # A standing rule to change and push code; anyone may still turn it off.
        require_local_pc(http_request)
    # Saved settings only, so it works while GAIA is busy: that is when it must stop.
    result = await _read(
        session_repo.set_autofix,
        db,
        _session(db, session_id),
        body.root,
        body.enabled,
        body.confirmed,
        (body.repo, body.number) if body.repo and body.number else None,
    )
    if body.enabled:
        audit_approval(http_request, f"Auto-fix turned on in chat {session_id}")
    return result


@router.post("/api/sessions/{session_id}/git/autofix/claim")
async def git_autofix_claim(
    session_id: str,
    body: AutofixClaimRequest,
    db: ChatDatabase = Depends(get_db),
):
    """Mark conflicts, failed checks or review comments as handed to GAIA."""
    return await _read(
        session_repo.claim_autofix,
        db,
        _session(db, session_id),
        body.root,
        body.keys,
        body.auto,
        (body.repo, body.number) if body.repo and body.number else None,
    )


@router.post("/api/sessions/{session_id}/git/autofix/release")
async def git_autofix_release(
    session_id: str,
    body: AutofixClaimRequest,
    db: ChatDatabase = Depends(get_db),
):
    """Undo a claim whose work was never sent to GAIA; gives Auto-fix its round back."""
    return await _read(
        session_repo.release_autofix,
        db,
        _session(db, session_id),
        body.root,
        body.keys,
        body.auto,
    )


@router.post("/api/sessions/{session_id}/git/discard")
async def git_discard_hunk(
    session_id: str,
    body: DiscardHunkRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Put one hunk of an uncommitted file back as committed; cannot be undone."""
    return await _act(
        http_request,
        session_id,
        session_repo.discard_hunk,
        db,
        _session(db, session_id),
        body.root,
        body.path,
        body.hunk,
        body.expected,
        body.confirmed,
    )


@router.post(
    "/api/sessions/{session_id}/git/trust", dependencies=[Depends(require_local_pc)]
)
async def git_trust(
    session_id: str,
    body: _Confirmed,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Let GAIA run git in a repository whose own config names a program."""
    result = await _act(
        http_request,
        session_id,
        session_repo.trust,
        db,
        _session(db, session_id),
        body.root,
        body.confirmed,
    )
    audit_approval(http_request, f"repository {body.root} trusted to run its programs")
    return result


@router.post("/api/sessions/{session_id}/git/worktree/remove")
async def git_remove_worktree(
    session_id: str,
    body: RemoveWorktreeRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Remove a worktree GAIA created for a chat; the branch stays."""
    return await _act(
        http_request,
        session_id,
        session_repo.remove_worktree,
        db,
        _session(db, session_id),
        body.root,
        body.confirmed,
        body.ignored,
    )


@router.post("/api/git/summary")
async def git_summary(body: SummaryRequest, db: ChatDatabase = Depends(get_db)):
    """Repository and branch per chat, for the chat list; never starts git."""
    return {
        "sessions": await asyncio.to_thread(session_repo.summary, db, body.session_ids)
    }


@router.post("/api/git/inspect")
async def git_inspect(body: InspectRequest):
    """Whether a folder is in a git repository, and on which branch."""
    return {"repo": await _read(session_repo.quick_head, body.path)}
