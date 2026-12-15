# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Session management endpoints for GAIA Agent UI.

Handles session CRUD, message retrieval/deletion, session export,
and session-document attachments.
"""

import asyncio
import json
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Union

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from gaia.agents.base import file_snapshots
from gaia.agents.base.history_compaction import forget_chat
from gaia.agents.tools.session_tools import (
    SessionHostError,
    checked_group,
    checked_text,
    checked_title,
)
from gaia.config import GaiaConfigError, gaia_agents_dir
from gaia.llm.hybrid import is_hybrid_model
from gaia.llm.lemonade_client import cloud_model_provider
from gaia.llm.surface_hints import AGENT_UI_SETUP_HINT

from .. import answer_retry, followups
from .. import permissions as session_permissions
from .. import session_environment
from .._chat_helpers import (
    _agent_type_unknown,
    evict_session_agent,
    forget_relayed_context,
    get_agent_registry,
    resolve_device_model,
    resolve_session_model,
    session_inference_location,
)
from ..child_sessions import child_sessions
from ..database import (
    SESSION_DEFAULT_MODEL,
    ChatDatabase,
    is_placeholder_title,
    resolved_default_model,
)
from ..dependencies import get_db
from ..models import (
    AttachDocumentRequest,
    ChildSessionListResponse,
    ChildSessionResponse,
    CreateSessionRequest,
    MessageListResponse,
    RenameSessionGroupRequest,
    RenameSessionGroupResponse,
    SessionGroupRequest,
    SessionListResponse,
    SessionMessageRequest,
    SessionPinRequest,
    SessionResponse,
    SessionSearchResponse,
    StartChildSessionRequest,
    UpdateSessionRequest,
    WireModel,
)
from ..run_manager import run_manager
from ..security import (
    allowed_device,
    audit_approval,
    flagship_only,
    from_local_pc,
)
from ..utils import (
    UPLOAD_LINK_RE,
    forget_document_cache,
    message_to_response,
    session_to_response,
)
from .memory import _get_store as get_memory_store

logger = logging.getLogger(__name__)

router = APIRouter(tags=["sessions"])


class SessionDeleteResponse(WireModel):
    """Confirmation that a session was deleted."""

    deleted: bool


class SessionAttachResponse(WireModel):
    """Confirmation that a document was attached to a session."""

    attached: bool


class SessionDetachResponse(WireModel):
    """Confirmation that a document was detached from a session."""

    detached: bool


class SessionActivateResponse(WireModel):
    """The Agent UI was told to switch to this session."""

    activated: Literal[True]
    session_id: str


class MessageDeleteResponse(WireModel):
    """Confirmation that a message was deleted."""

    deleted: Literal[True]


class MessagesDeleteResponse(WireModel):
    """Confirmation that a message and every later one were deleted."""

    deleted: Literal[True]
    count: int


class MarkdownExportResponse(WireModel):
    """The session as one markdown document."""

    content: str
    format: Literal["markdown"]


class JsonExportResponse(WireModel):
    """The session's row and messages as the database stores them."""

    session: Dict[str, Any]
    messages: List[Dict[str, Any]]
    format: Literal["json"]


SessionExportResponse = Annotated[
    Union[MarkdownExportResponse, JsonExportResponse], Field(discriminator="format")
]


def _reject_if_turn_running(http_request: Request, session_id: str) -> None:
    """409 when a turn is using the session's cached agent, which eviction would break."""
    lock = http_request.app.state.session_locks.get(session_id)
    if (lock is not None and lock.locked()) or run_manager.is_running(session_id):
        raise HTTPException(
            status_code=409,
            detail="A chat request is in progress for this session. "
            "Wait for it to finish (or stop it), then try again.",
        )


def _resolved_session_response(
    session: dict, custom_model: str | None, registry
) -> SessionResponse:
    """``session_to_response`` plus the model a turn runs and where it is answered.

    Both follow the chat path's custom-override > agent-preference > device choice.
    """
    effective_model = resolve_session_model(
        session, session.get("agent_type") or "chat", custom_model, registry
    )[0]
    loc = session_inference_location(session, custom_model, registry)
    if loc is None:
        return session_to_response(session, effective_model=effective_model)
    if loc.provider == "claude":
        # The eval Claude provider replaces the Lemonade model outright.
        effective_model = loc.model
    return session_to_response(session, effective_model=effective_model).model_copy(
        update={
            "inference_remote": loc.remote,
            "inference_provider": loc.provider,
            "inference_provider_name": loc.display,
            "inference_description": loc.notice() if loc.model else None,
        }
    )


async def _session_responses(
    db: ChatDatabase, sessions: list[dict]
) -> list[SessionResponse]:
    """Session responses naming the model a turn would run and where it runs.

    Resolved off the event loop: the agent's preferred model can need a blocking
    Lemonade lookup (2 s while it is unreachable), and the UI polls the list.
    """
    custom_model = db.get_setting("custom_model")
    registry = get_agent_registry()

    def resolve() -> list[SessionResponse]:
        return [_resolved_session_response(s, custom_model, registry) for s in sessions]

    return await asyncio.to_thread(resolve)


async def _session_response(db: ChatDatabase, session: dict) -> SessionResponse:
    """``_session_responses`` for one session."""
    return (await _session_responses(db, [session]))[0]


def _is_gaia_config_error(exc: Exception) -> bool:
    """True if exc is a GaiaConfigError.

    Checked by isinstance first; falls back to matching the exception
    class's qualified name so this still works if gaia.config ever ends up
    imported under two different module identities (seen once in CI, not
    yet root-caused) — a plain isinstance/except-clause match silently
    took the generic branch instead of this one.
    """
    if isinstance(exc, GaiaConfigError):
        return True
    exc_type = type(exc)
    return (
        f"{exc_type.__module__}.{exc_type.__qualname__}"
        == "gaia.config.GaiaConfigError"
    )


class _SystemSseEmitter:
    """Fan-out SSE broadcaster for system-level UI events."""

    def __init__(self):
        self._subscribers: list[asyncio.Queue] = []
        self._lock = asyncio.Lock()

    async def emit(self, event: dict) -> None:
        async with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass  # drop for slow clients

    async def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=50)
        async with self._lock:
            self._subscribers.append(q)
        return q

    async def unsubscribe(self, q: asyncio.Queue) -> None:
        async with self._lock:
            try:
                self._subscribers.remove(q)
            except ValueError:
                pass


_system_emitter = _SystemSseEmitter()

#: Marks an event only the PC's own windows may receive.
_PC_ONLY = "pc_only"


async def emit_pc_event(event: dict) -> None:
    """Tell the PC's windows something no remote caller may see, such as a
    device pairing; the stream drops it for everyone else."""
    await _system_emitter.emit({**event, _PC_ONLY: True})


# ── Session CRUD ─────────────────────────────────────────────────────────────


def _reject_unknown_agent_type(agent_type: str | None) -> None:
    """Raise HTTP 422 when *agent_type* names no registered agent.

    A session bound to an unknown id can never answer — every turn would get
    the canned "couldn't load the agent" reply — so refuse it up front and
    name the ids that do resolve. Legacy aliases (``doc-lite``) still pass.
    """
    if not agent_type:
        return
    registry = get_agent_registry()
    if not _agent_type_unknown(agent_type, registry):
        return
    # Every id _agent_type_unknown accepts, legacy aliases aside. Sidecars
    # must resolve in the registry like any agent.
    valid_ids = sorted(reg.id for reg in registry.list())
    load_error = registry.get_load_error(agent_type)
    reason = f" It failed to load: {load_error}." if load_error else ""
    # The app lists only registered agents, so an unknown non-gaia id comes
    # from an API caller; GAIA publishes no other agent, so it must be custom.
    install = (
        f" To install the GAIA agent: {AGENT_UI_SETUP_HINT}"
        if agent_type == "gaia"
        else (
            f" A custom agent loads from {gaia_agents_dir()} on the GAIA host "
            "when GAIA starts; add it there, restart GAIA, then try again."
        )
    )
    raise HTTPException(
        status_code=422,
        detail=(
            f"Unknown agent_type '{agent_type}'.{reason} Registered agent ids: "
            f"{', '.join(valid_ids)}. Pick one of these.{install}"
        ),
    )


# An offset past SQLite's integer range can't reach the query: it would 500.
SQLITE_INT_MAX = 2**63 - 1


@router.get("/api/sessions", response_model=SessionListResponse)
async def list_sessions(
    limit: int = 50,
    offset: int = Query(0, le=SQLITE_INT_MAX),
    db: ChatDatabase = Depends(get_db),
):
    """List all chat sessions."""
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    sessions = db.list_sessions(limit=limit, offset=offset)
    total = db.count_sessions()
    return SessionListResponse(
        sessions=await _session_responses(db, sessions),
        total=total,
    )


@router.post("/api/sessions", response_model=SessionResponse)
async def create_session(
    request: CreateSessionRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Create a new chat session.

    A paired device may give it folders and documents as the PC can. Each one
    goes to the audit log under that device, and the PC is told.
    """
    device = allowed_device(http_request)
    request.agent_type = flagship_only(http_request, request.agent_type)
    _reject_unknown_agent_type(request.agent_type)
    try:
        # Off the loop: a relayed agent is asked over the daemon.
        await asyncio.to_thread(
            session_environment.check_new_chat_folders,
            request.agent_type,
            request.folders,
        )
    except session_environment.EnvironmentChangeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    session = None
    try:
        # Read before the chat exists, so a bad config leaves no chat behind.
        start_mode = session_permissions.default_mode()
        session = db.create_session(
            title=request.title,
            model=request.model,
            system_prompt=request.system_prompt,
            document_ids=request.document_ids,
            private=request.private,
            agent_type=request.agent_type,
            device=request.device,
            mail_provider=request.mail_provider,
        )
        session_permissions.seed_new_session(session["id"], start_mode)
        for folder in request.folders:
            session_environment.grant_folder(db, session["id"], folder)
            audit_approval(
                http_request, f"folder {folder} given to chat {session['id']}"
            )
        if device is not None and (request.folders or request.document_ids):
            await _note_device_grants(http_request, device.device_id, session, request)
        return await _session_response(db, session)
    except Exception as e:
        if session is not None:
            # A chat is made whole or not at all.
            try:
                db.delete_session(session["id"])
            except Exception as cleanup_err:  # the original error stays the answer
                logger.error(
                    "Could not remove half-made chat %s: %s",
                    session["id"],
                    cleanup_err,
                    exc_info=True,
                )
            finally:
                session_permissions.forget_session(session["id"])
        if isinstance(e, session_environment.EnvironmentChangeError):
            raise HTTPException(status_code=400, detail=str(e)) from e
        logger.error("Failed to create session: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=(
                str(e)
                if _is_gaia_config_error(e)
                else "Failed to create session. Check server logs for details."
            ),
        ) from e


async def _note_device_grants(
    http_request: Request, device_id: str, session: dict, request: CreateSessionRequest
) -> None:
    """Audit what a paired device gave a new chat, and tell the PC."""
    session_id = session["id"]
    folders = [
        str(Path(os.path.expanduser(folder)).resolve()) for folder in request.folders
    ]
    for doc_id in request.document_ids:
        audit_approval(http_request, f"document {doc_id} given to chat {session_id}")
    await emit_pc_event(
        {
            "type": "device_granted",
            "device_id": device_id,
            "session_id": session_id,
            "title": session.get("title"),
            "folders": folders,
            "documents": len(request.document_ids),
        }
    )


@router.get("/api/sessions/events")
async def session_events(request: Request):
    """SSE stream for system-level session events (activation etc.).

    Frontend subscribes on mount; events are emitted by activate_session().
    Event shape: {"type": "set_active_session", "session_id": "<id>"}. The
    PC also gets the events :func:`emit_pc_event` sends.
    """
    from fastapi.responses import StreamingResponse

    at_the_pc = from_local_pc(request)

    async def generate():
        q = await _system_emitter.subscribe()
        try:
            yield ": keepalive\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=30.0)
                    if event.get(_PC_ONLY) and not at_the_pc:
                        continue
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"  # prevent proxy timeout
        finally:
            await _system_emitter.unsubscribe(q)

    return StreamingResponse(generate(), media_type="text/event-stream")


# Declared before /api/sessions/{session_id}, which would otherwise claim "search".
@router.get("/api/sessions/search", response_model=SessionSearchResponse)
async def search_sessions(
    q: str = Query(..., min_length=1, max_length=200),
    limit: int = 20,
    include_automated: bool = False,
    db: ChatDatabase = Depends(get_db),
):
    """Find chats by title or message text, ignoring case and accents.

    Eval and scheduled chats are left out unless *include_automated*, as the
    sidebar leaves them out. Private chats are included: the search runs on
    this PC and its results go only to the local UI that already lists them.
    """
    limit = max(1, min(limit, 50))
    results, truncated = await asyncio.to_thread(
        db.search_sessions, q, limit, include_automated
    )
    return SessionSearchResponse(query=q, results=results, truncated=truncated)


@router.post(
    "/api/sessions/{session_id}/activate",
    status_code=200,
    response_model=SessionActivateResponse,
    response_model_exclude_unset=True,
)
async def activate_session(session_id: str, db: ChatDatabase = Depends(get_db)):
    """Signal the frontend to switch to this session (MCP automation support).

    Emits a set_active_session SSE event that App.tsx consumes to call
    setCurrentSession. Used by open_session_in_browser() in the MCP bridge.
    """
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    await _system_emitter.emit({"type": "set_active_session", "session_id": session_id})
    return {"activated": True, "session_id": session_id}


@router.get("/api/sessions/{session_id}", response_model=SessionResponse)
async def get_session(session_id: str, db: ChatDatabase = Depends(get_db)):
    """Get session details."""
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return await _session_response(db, session)


@router.put("/api/sessions/{session_id}", response_model=SessionResponse)
async def update_session(
    session_id: str,
    request: UpdateSessionRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Update session title, system prompt, or linked documents."""
    _reject_unknown_agent_type(request.agent_type)
    if (
        request.agent_type is not None
        or request.device is not None
        or request.mail_provider is not None
    ):
        _reject_if_turn_running(http_request, session_id)
        evict_session_agent(session_id)

    # On a device switch, rewrite the session's model to that device's
    # registered model so the agent rebuilt after eviction loads the right
    # model and the model dropdown reflects reality. Only rewrite when the
    # device model differs and the session isn't pinned to a non-default
    # model on the default GPU device. This "not pinned" test deliberately
    # differs from _build_create_kwargs's own default check in
    # _chat_helpers: a configured default_model counts as "not pinned" here
    # (so it still follows a device switch) but as "session-explicit" there
    # (so it still reaches the agent as model_id) — the two guards answer
    # different questions about the same value on purpose.
    device_model = None
    if request.device is not None:
        existing = db.get_session(session_id)
        agent_type = request.agent_type or (existing or {}).get("agent_type") or "chat"
        resolved, _ = resolve_device_model(agent_type, request.device)
        current_model = (existing or {}).get("model")
        # A device only picks among local models; hybrid routes to its own.
        if resolved and not is_hybrid_model(current_model):
            try:
                configured_default = resolved_default_model()
            except Exception as e:
                if not _is_gaia_config_error(e):
                    raise
                raise HTTPException(status_code=500, detail=str(e))
            is_default_model = current_model in (
                None,
                SESSION_DEFAULT_MODEL,
                configured_default,
            )
            device_is_explicit = request.device != "gpu"
            if resolved != current_model and (is_default_model or device_is_explicit):
                device_model = resolved

    # A PUT that sets the title is an explicit rename → pin it against the
    # auto-retitler (#2165), unless the caller says otherwise (the webui's
    # client-side auto-title sends title_is_custom=false) or the new title
    # is itself a placeholder (renaming to "New Chat" re-enables auto-title).
    title_is_custom = request.title_is_custom
    if request.title is not None and title_is_custom is None:
        title_is_custom = not is_placeholder_title(request.title)

    session = db.update_session(
        session_id,
        title=request.title,
        title_is_custom=title_is_custom,
        system_prompt=request.system_prompt,
        document_ids=request.document_ids,
        private=request.private,
        agent_type=request.agent_type,
        device=request.device,
        model=device_model,
        mail_provider=request.mail_provider,
    )
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return await _session_response(db, session)


def _end_sidecar_session(session_id: str, agent_type: str) -> None:
    """End the chat's session in its running sidecar, stopping its MCP servers.

    Never starts, stops or restarts a sidecar to do it. The chat is already
    gone, so a failure is logged, not raised: the sidecar still closes the
    session once it idles out.
    """
    from gaia.daemon.sidecars.errors import SidecarError, SidecarHTTPError

    from ..sidecar import daemon_client
    from ..sidecar.profiles import end_session_supported, profile_for
    from ..sidecar.proxy import SidecarTimeoutError

    profile = profile_for(agent_type)
    if profile is None or profile.min_end_session_api_version is None:
        return
    agent = profile.display_name
    try:
        handle = daemon_client.running_handle(profile.agent_id)
        if handle is None or not end_session_supported(profile, handle.api_version):
            return
        handle.proxy().end_session(session_id)
    except SidecarHTTPError as e:
        if e.status_code == 404:  # the sidecar never had this chat
            return
        if e.status_code == 409:  # deleted mid-answer: the turn still holds it
            _log_unended(logger.warning, session_id, agent, "it is still answering", e)
        elif e.status_code == 503:  # stopped or wedged after it was listed
            _log_unended(
                logger.warning, session_id, agent, "it is not running or answering", e
            )
        else:
            _log_unended(logger.error, session_id, agent, "the agent refused", e)
    except SidecarTimeoutError as e:
        _log_unended(logger.warning, session_id, agent, "it did not answer", e)
    except SidecarError as e:
        _log_unended(logger.error, session_id, agent, "the call failed", e)


def _log_unended(log, session_id: str, agent: str, reason: str, error) -> None:
    log(
        "Could not end deleted chat %s in the %s agent (%s); its MCP servers run "
        "until the session idles out: %s",
        session_id,
        agent,
        reason,
        error,
    )


class SessionDeleteError(Exception):
    """A chat could not be deleted; it is left in place to delete again."""


async def remove_session(app, db: ChatDatabase, session: dict) -> bool:
    """Delete *session* with everything kept about it. False when already gone.

    A turn still running on the session is stopped first, and the delete waits
    for it to finish: the turn is still using the session's agent and will
    persist its answer to the session row.
    """
    session_id = session["id"]
    run_manager.cancel(session_id)
    session_locks = app.state.session_locks
    # Every turn and goal tick holds this lock for its whole run.
    async with session_locks.setdefault(session_id, asyncio.Lock()):
        # First, so a failure leaves the chat in place to delete again.
        try:
            await asyncio.to_thread(get_memory_store().delete_session, session_id)
        except (sqlite3.Error, OSError) as e:
            logger.error("Could not delete the memory of %s: %s", session_id, e)
            raise SessionDeleteError(
                f"The chat was not deleted: its conversation in Memory "
                f"could not be removed ({e}). Try again; the GAIA log has "
                f"the details."
            ) from e
        uploads = db.session_upload_hashes(session_id)
        if not db.delete_session(session_id):
            return False
        session_locks.pop(session_id, None)
        app.state.document_locks.pop(session_id, None)
        child_sessions.forget(session_id)
        evict_session_agent(session_id)
        forget_relayed_context(session_id)
        session_permissions.forget_session(session_id)
        followups.forget(session_id)
        answer_retry.forget(session_id)
        session_environment.forget_session(session_id)
        if session_environment.relayed(session):
            await asyncio.to_thread(
                _end_sidecar_session, session_id, session.get("agent_type")
            )
    try:
        await asyncio.to_thread(forget_chat, f"session:{session_id}")
    except OSError as e:
        # The chat is gone; its summary file expires with the retention limit.
        logger.error("Could not delete the chat summary of %s: %s", session_id, e)
    try:
        await asyncio.to_thread(file_snapshots.delete_session, session_id)
    except OSError as e:
        # The chat is gone; its undo copies expire with the retention limit.
        logger.error("Could not remove undo history of %s: %s", session_id, e)
    # An upload no document or other chat still holds leaves no search cache.
    for file_hash in db.unreferenced_hashes(uploads):
        try:
            await asyncio.to_thread(forget_document_cache, file_hash)
        except (OSError, ValueError) as e:
            logger.error(
                "Could not remove the search cache of a file from %s: %s. "
                "Delete GAIA's cache/rag folder to remove it.",
                session_id,
                e,
            )
    return True


@router.delete(
    "/api/sessions/{session_id}",
    response_model=SessionDeleteResponse,
    response_model_exclude_unset=True,
)
async def delete_session(
    session_id: str,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Delete a session and its messages."""
    session = db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        deleted = await remove_session(http_request.app, db, session)
    except SessionDeleteError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"deleted": True}


def _child_response(row: dict, report: str | None = None) -> ChildSessionResponse:
    return ChildSessionResponse(**row, report=report)


@router.post("/api/sessions/{session_id}/children", response_model=ChildSessionResponse)
async def start_child_session(
    session_id: str,
    request: StartChildSessionRequest,
    db: ChatDatabase = Depends(get_db),
):
    """Start a session from *session_id* on a brief; its first turn runs at once.

    The child gets the parent's model, permission mode, folders and internet
    setting, never more. Its report returns to the parent when its turn ends.
    """
    if db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")
    try:
        row = await child_sessions.start_child(
            session_id,
            checked_title(request.title),
            checked_text(request.brief, "brief"),
            (request.working_folder or "").strip() or None,
        )
    except SessionHostError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return _child_response(row)


@router.get(
    "/api/sessions/{session_id}/children", response_model=ChildSessionListResponse
)
async def list_child_sessions(session_id: str, db: ChatDatabase = Depends(get_db)):
    """The sessions *session_id* started, oldest first, each with its latest report."""
    if db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return ChildSessionListResponse(
        sessions=[
            _child_response(
                row, child_sessions.report(row["id"], mark_read=False)["report"]
            )
            for row in child_sessions.children(session_id)
        ]
    )


@router.post("/api/sessions/{session_id}/message")
async def message_child_session(
    session_id: str,
    request: SessionMessageRequest,
    db: ChatDatabase = Depends(get_db),
):
    """Send a started session a message from the session that started it.

    It joins the session's running turn when that turn can take it, and is a
    new turn otherwise. What a person types goes through ``/api/chat/send``.
    """
    session = db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    parent_id = session.get("parent_session_id")
    if not parent_id:
        raise HTTPException(
            status_code=400,
            detail="This chat was not started by another session. Send it a "
            "message through /api/chat/send instead.",
        )
    try:
        delivered = await child_sessions.send(
            parent_id, session_id, checked_text(request.message, "message")
        )
    except SessionHostError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {"delivered_to": delivered}


@router.get("/api/sessions/{session_id}/report", response_model=ChildSessionResponse)
async def read_session_report(session_id: str, db: ChatDatabase = Depends(get_db)):
    """A session's state and the answer that ended its latest turn.

    Reading it here does not mark it delivered to the session that started it.
    """
    session = db.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found")
    report = child_sessions.report(session_id, mark_read=False)
    return _child_response(child_sessions.row(session), report["report"])


@router.patch("/api/sessions/{session_id}/private", response_model=SessionResponse)
async def toggle_session_privacy(
    session_id: str,
    db: ChatDatabase = Depends(get_db),
):
    """Toggle a session's private (incognito) mode on or off."""
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    current = bool(session.get("private", 0))
    updated = db.update_session(session_id, private=not current)
    return await _session_response(db, updated)


@router.put("/api/sessions/{session_id}/pin", response_model=SessionResponse)
async def pin_session(
    session_id: str,
    request: SessionPinRequest,
    db: ChatDatabase = Depends(get_db),
):
    """Pin a chat to the top of the list, or unpin it (#5221)."""
    if not db.set_session_pinned(session_id, request.pinned):
        raise HTTPException(status_code=404, detail="Session not found")
    return await _session_response(db, db.get_session(session_id))


@router.put("/api/sessions/{session_id}/group", response_model=SessionResponse)
async def set_session_group(
    session_id: str,
    request: SessionGroupRequest,
    db: ChatDatabase = Depends(get_db),
):
    """File a chat under a group in the chat list, or take it out of its group."""
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if session.get("parent_session_id"):
        raise HTTPException(
            status_code=400,
            detail=(
                "This chat was started by another chat and is listed under it. "
                "Move the chat that started it instead."
            ),
        )
    db.set_session_group(session_id, _group_name(request.group))
    return await _session_response(db, db.get_session(session_id))


@router.put("/api/session-groups", response_model=RenameSessionGroupResponse)
async def rename_session_group(
    request: RenameSessionGroupRequest,
    db: ChatDatabase = Depends(get_db),
):
    """Rename a group of chats; with no new name, take every chat out of it."""
    name = _group_name(request.name)
    if not name:
        raise HTTPException(status_code=400, detail="Name the group to rename.")
    changed = db.rename_session_group(name, _group_name(request.new_name))
    return RenameSessionGroupResponse(changed=changed)


def _group_name(name: str | None) -> str | None:
    try:
        return checked_group(name) or None
    except SessionHostError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.post("/api/sessions/{session_id}/read", response_model=SessionResponse)
async def mark_session_read(session_id: str, db: ChatDatabase = Depends(get_db)):
    """Clear a chat's unread mark; the UI calls this when the chat is opened (#5221)."""
    if not db.mark_session_read(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    return await _session_response(db, db.get_session(session_id))


# ── Messages ─────────────────────────────────────────────────────────────────


@router.get("/api/sessions/{session_id}/messages", response_model=MessageListResponse)
async def get_messages(
    session_id: str,
    limit: int = 100,
    offset: int = Query(0, le=SQLITE_INT_MAX),
    db: ChatDatabase = Depends(get_db),
):
    """Get messages for a session."""
    limit = max(1, min(limit, 10000))
    offset = max(0, offset)
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    messages = db.get_messages(session_id, limit=limit, offset=offset)
    total = db.count_messages(session_id)

    return MessageListResponse(
        messages=[message_to_response(m) for m in messages],
        total=total,
    )


def _stored_time(stamp: str) -> datetime:
    """A message's stored time; the database's own default is naive UTC."""
    dt = datetime.fromisoformat(stamp)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


async def _forget_deleted_turns(
    db: ChatDatabase, session_id: str, message_id: int, and_below: bool
) -> None:
    """Delete from memory the turns of the messages about to be deleted.

    First, like a chat delete, so a failure leaves the messages in place to
    delete again rather than gone from the chat but still searchable.
    """
    from gaia.agents.base.memory import MemoryMixin

    # A question with no saved answer has no turn end to match against.
    turns = [
        (
            m["role"],
            [MemoryMixin._mask_credentials(m["content"] or ""), m["content"] or ""],
            _stored_time(m["turn_ended_at"]),
        )
        for m in db.get_conversation_messages(session_id, message_id, and_below)
        if m["turn_ended_at"]
    ]
    if not turns:
        return
    try:
        await asyncio.to_thread(get_memory_store().delete_turns, session_id, turns)
    except (sqlite3.Error, OSError) as e:
        logger.error("Could not delete the memory of %s: %s", session_id, e)
        raise HTTPException(
            status_code=500,
            detail=(
                f"The message was not deleted: its copy in Memory could not be "
                f"removed ({e}). Try again; the GAIA log has the details."
            ),
        ) from e


@router.delete(
    "/api/sessions/{session_id}/messages/{message_id}",
    response_model=MessageDeleteResponse,
    response_model_exclude_unset=True,
)
async def delete_message(
    session_id: str, message_id: int, db: ChatDatabase = Depends(get_db)
):
    """Delete a single message from a session, and its turn in memory."""
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    await _forget_deleted_turns(db, session_id, message_id, and_below=False)
    if not db.delete_message(session_id, message_id):
        raise HTTPException(status_code=404, detail="Message not found")
    return {"deleted": True}


@router.delete(
    "/api/sessions/{session_id}/messages/{message_id}/and-below",
    response_model=MessagesDeleteResponse,
    response_model_exclude_unset=True,
)
async def delete_messages_from(
    session_id: str, message_id: int, db: ChatDatabase = Depends(get_db)
):
    """Delete a message and all subsequent messages in the session.

    Used by the "resend" feature: removes the target user message and
    everything below it so the conversation can be replayed.
    """
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    await _forget_deleted_turns(db, session_id, message_id, and_below=True)
    count = db.delete_messages_from(session_id, message_id)
    if count == 0:
        raise HTTPException(status_code=404, detail="Message not found")
    return {"deleted": True, "count": count}


# ── Export ───────────────────────────────────────────────────────────────────


def _answer_model(msg: dict) -> str | None:
    """The model recorded as having written ``msg``, or None if none was saved."""
    stats = msg.get("inference_stats")
    return stats.get("model") if isinstance(stats, dict) else None


def _model_label(model: str) -> str:
    """The model as the app shows it: no cloud provider prefix, no catalogue path."""
    if cloud_model_provider(model):
        model = model.partition(".")[2]
    return model.rsplit("/", 1)[-1]


def _local_time(stamp: str) -> str:
    """A stored UTC timestamp as local time, e.g. "November 12, 2026, 2:21 PM"."""
    t = datetime.fromisoformat(stamp).astimezone()
    return f"{t:%B} {t.day}, {t.year}, {t.hour % 12 or 12}:{t:%M} {t:%p}"


def _plain_attachments(content: str) -> str:
    """Name each attachment instead of linking a file that exists only inside the app."""
    return UPLOAD_LINK_RE.sub(lambda m: f"Attached: {m['label']}", content)


@router.get(
    "/api/sessions/{session_id}/export",
    response_model=SessionExportResponse,
    response_model_exclude_unset=True,
)
async def export_session(
    session_id: str,
    format: str = "markdown",  # noqa: A002
    db: ChatDatabase = Depends(get_db),
):
    """Export session to markdown or JSON."""
    export_format = format  # Avoid shadowing builtin in function body
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    if export_format not in ("markdown", "json"):
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format: {export_format}",
        )

    messages = db.get_messages(session_id, limit=10000)
    # The stored model stays at the install default when a custom model answers.
    effective_model = (await _session_response(db, session)).effective_model

    if export_format == "markdown":
        answer_models = [
            _answer_model(msg) for msg in messages if msg["role"] == "assistant"
        ]
        if answer_models and all(answer_models):
            used = list(dict.fromkeys(_model_label(m) for m in answer_models))
            label = "Models" if len(used) > 1 else "Model"
            model_line = f"*{label}: {', '.join(used)}*"
        else:
            # An answer saved before its model was recorded can't say what wrote it.
            model_line = f"*Model (current setting): {_model_label(effective_model)}*"

        lines = [f"# {session['title']}\n"]
        lines.append(f"*Created: {_local_time(session['created_at'])}*\n")
        lines.append(f"{model_line}\n\n---\n")

        for msg in messages:
            role_label = "User" if msg["role"] == "user" else "Assistant"
            answer_model = _answer_model(msg)
            if answer_model:
                role_label = f"{role_label} ({_model_label(answer_model)})"
            lines.append(
                f"**{role_label}:**\n\n{_plain_attachments(msg['content'])}\n\n---\n"
            )

        content = "\n".join(lines)
        return {"content": content, "format": "markdown"}
    return {
        "session": {**session, "effective_model": effective_model},
        "messages": messages,
        "format": "json",
    }


# ── Session-Document Attachments ─────────────────────────────────────────────


@router.post(
    "/api/sessions/{session_id}/documents",
    response_model=SessionAttachResponse,
    response_model_exclude_unset=True,
)
async def attach_document(
    session_id: str,
    request: AttachDocumentRequest,
    db: ChatDatabase = Depends(get_db),
):
    """Attach a document to a session."""
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    doc = db.get_document(request.document_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    if not db.attach_document(session_id, request.document_id):
        raise HTTPException(
            status_code=409,
            detail=(
                "The chat or the document was removed while attaching, so nothing "
                "was attached. Refresh the document library and try again."
            ),
        )
    return {"attached": True}


@router.delete(
    "/api/sessions/{session_id}/documents/{doc_id}",
    response_model=SessionDetachResponse,
    response_model_exclude_unset=True,
)
async def detach_document(
    session_id: str,
    doc_id: str,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Detach a document from a session."""
    _reject_if_turn_running(http_request, session_id)
    db.detach_document(session_id, doc_id)
    evict_session_agent(session_id)
    return {"detached": True}
