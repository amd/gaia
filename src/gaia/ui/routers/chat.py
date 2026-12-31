# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Chat endpoint for GAIA Agent UI.

Provides the ``/api/chat/send`` endpoint with both streaming (SSE) and
non-streaming response modes.  The heavy chat logic (``_get_chat_response``,
``_stream_chat_response``) lives in ``gaia.ui._chat_helpers`` and is
accessed through ``gaia.ui.server`` so that test patches applied to
``gaia.ui.server._get_chat_response`` etc. take effect.
"""

import asyncio
import logging
import os
import sqlite3
import sys
import threading
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from gaia.agents.base.tool_grants import grant_scope
from gaia.browser.picked import page_elements_json, with_page_elements
from gaia.disk_full import disk_full_message, full_drive, is_disk_full
from gaia.ui.event_narration import grant_phrase

from .. import answer_retry, followups
from .. import permissions as session_permissions
from .. import saved_grants, session_environment
from .._chat_helpers import (
    _set_provisional_title,
    _spawn_background,
    _sse,
    eval_provider_problem,
    model_context_messages,
    refuse_unstreamed_sidecar_chat,
    stuck_producer,
    turn_takes_the_line,
)
from ..database import ChatDatabase
from ..dependencies import get_db
from ..models import ChatRequest, ChatResponse, WireModel
from ..replaced_turns import forget_replaced_turns
from ..restart_recovery import CANCELLED_TURN_NOTICE
from ..run_manager import run_manager
from ..security import (
    audit_approval,
    flagship_only,
    refuse_on_device_listener,
    require_local_pc,
)
from ..sse_handler import (
    _RAG_RESULT_JSON_SUB_RE,
    _THOUGHT_JSON_SUB_RE,
    _TOOL_CALL_JSON_SUB_RE,
    _clean_answer_json,
    _fix_double_escaped,
)
from ..turn_queue import TurnCancelled, turn_queue
from ..utils import resolve_upload_links

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])


async def _without_token(text: str, http_request: Request) -> str:
    """*text*, its token given to the skill setup waiting for one, if any is."""
    from starlette.concurrency import run_in_threadpool

    from gaia.skills.pasted_token import may_hold_token

    from .skill_setup import take_pasted_token

    if not may_hold_token(text):
        return text
    taken = await run_in_threadpool(take_pasted_token, text, http_request)
    return taken.text if taken else text


def _notify_loop(session_id: str) -> None:
    """Notify the AgentLoop that a user message was processed.

    Imported lazily to avoid a circular import at module level. A failure is
    logged rather than raised: the user's message is already answered and
    saved, so the request must not fail over a missed follow-up trigger.
    """
    try:
        from gaia.ui.agent_loop import agent_loop

        agent_loop.notify_user_message(session_id)
    except Exception:  # noqa: BLE001 - logged with context, response already saved
        logger.warning(
            "Could not notify the agent loop for session %s; approved goals "
            "will not continue until the next message",
            session_id,
            exc_info=True,
        )


def _server_mod():
    """Lazily resolve the ``gaia.ui.server`` module.

    Router endpoints call patchable functions through this module reference
    so that ``@patch("gaia.ui.server._get_chat_response")`` in tests
    correctly intercepts the call.
    """
    return sys.modules["gaia.ui.server"]


def _sse_response(description: str) -> dict:
    return {200: {"content": {"text/event-stream": {}}, "description": description}}


@router.post(
    "/api/chat/send",
    response_model=ChatResponse,
    responses=_sse_response(
        "The reply: JSON, or server-sent events when `stream` is true."
    ),
)
async def send_message(
    request: ChatRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Send a message and get a response (streaming or non-streaming).

    Concurrency is controlled at two levels:
    1. Every turn on a local model waits in one visible line for it
       (``turn_queue``); a cloud turn doesn't.
       A streamed turn waits inside its detached run and reports its place
       in line; a non-streamed one waits here, its message already saved,
       until it reaches the model or is stopped with ``/api/chat/cancel``.
    2. A per-session lock (session_locks) prevents the same session
       from having overlapping requests that would corrupt conversation
       state.
    """
    # A blank message would still run a whole turn and store an empty exchange.
    if not request.message.strip():
        raise HTTPException(status_code=422, detail="The message is empty.")
    # Verify session exists
    session = db.get_session(request.session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    stored = session.get("agent_type") or "chat"
    request.agent_type = flagship_only(http_request, request.agent_type, stored)
    if problem := eval_provider_problem(request.agent_type or stored):
        raise HTTPException(status_code=400, detail=problem)
    if not request.stream:
        refuse_unstreamed_sidecar_chat(request.agent_type, stored=stored)
    if request.replace_from is not None:
        replaced = db.get_message_record(request.session_id, request.replace_from)
        if replaced is None or replaced["role"] != "user":
            raise HTTPException(
                status_code=404,
                detail="The question to ask again is no longer in this chat. "
                "Reopen the chat, then try again.",
            )

    # ── Per-session lock ─────────────────────────────────────────────
    # setdefault is atomic: safe under concurrent requests for the same session
    session_locks = http_request.app.state.session_locks
    sid = request.session_id
    session_lock = session_locks.setdefault(sid, asyncio.Lock())

    # Reject overlapping turns for the same session. Force-releasing an
    # asyncio.Lock held by another coroutine is unsafe because the lock
    # has no ownership tracking.
    #
    # The session lock and run registry cover the entire producer lifetime,
    # including detached runs, to protect the cached agent's conversation state.
    if stuck_producer(sid) is not None:
        raise HTTPException(
            status_code=409,
            detail="GAIA is still stopping the previous reply in this chat: "
            "a tool it was running has not returned yet. Send your message "
            "again in a moment; other chats are not affected.",
        )
    if session_lock.locked() or run_manager.is_running(sid):
        raise HTTPException(
            status_code=409,
            detail="A chat request is already in progress for this session. "
            "Please wait for it to finish.",
        )
    # Held from here, so another message can't take the chat once this one's token
    # is handed over.
    await session_lock.acquire()
    try:
        # Before the message is stored, logged or sent anywhere.
        typed = request.message
        request.message = await _without_token(typed, http_request)
        # The transcript keeps the browser link; the agent gets the file's path,
        # and any elements picked in the browser pane as one block of page data.
        agent_request = request.model_copy(
            update={
                "message": resolve_upload_links(
                    with_page_elements(request.message, request.page_elements)
                ),
                "page_elements": None,
            }
        )
        picked = page_elements_json(request.page_elements or [])
    except BaseException:
        session_lock.release()
        raise

    # Foreground local work takes precedence over autonomous background goals.
    # Resolve once so a settings change cannot disagree with the later queue check.
    takes_line = turn_takes_the_line(db, session, request.agent_type)
    if takes_line:
        try:
            from gaia.ui.agent_loop import agent_loop

            agent_loop.yield_to_user()
        except BaseException:
            session_lock.release()
            raise

    # A streamed turn takes its place in line inside the run, so leaving the
    # chat while it waits doesn't drop it. A non-streamed one is saved first,
    # so a long wait never loses it.
    holds_turn = False
    question_id = None
    if not request.stream:
        try:
            question_id = db.begin_turn(
                sid, request.message, picked, request.replace_from
            )
            _set_provisional_title(db, sid, request.message)
            if takes_line:
                await turn_queue.acquire(sid)
                holds_turn = True
        except TurnCancelled:
            db.add_message(
                sid,
                "assistant",
                "Cancelled.",
                ends_turn=True,
                stopped=True,
                answered=False,
                no_answer=True,
            )
            session_lock.release()
            raise HTTPException(
                status_code=409,
                detail="This message was stopped while it waited for another "
                "chat to finish. It is saved in the chat; send it again to retry.",
            )
        except asyncio.CancelledError:
            # The client left while waiting: close the turn it saved.
            db.add_message(
                sid,
                "assistant",
                "Cancelled.",
                ends_turn=True,
                answered=False,
                no_answer=True,
            )
            session_lock.release()
            raise
        except BaseException:
            if question_id is not None:
                db.discard_turn(question_id)
            session_lock.release()
            raise

    # Resolve the patchable functions through gaia.ui.server so tests
    # that patch("gaia.ui.server._stream_chat_response") work correctly.
    srv = _server_mod()

    try:
        if request.stream:
            stream_resources_released = False

            def _release_stream_locks(_task=None):
                nonlocal stream_resources_released
                if stream_resources_released:
                    return
                stream_resources_released = True
                stuck = stuck_producer(sid)
                if stuck is not None:
                    # The stopped turn's thread still drives this chat's agent.
                    _spawn_background(_release_after(stuck, session_lock))
                    return
                session_lock.release()

            async def _release_stream_resources():
                # A disconnected subscriber must not admit a second producer.
                run = run_manager.get(sid)
                if run is not None and run.task is not None and not run.done.is_set():
                    run.task.add_done_callback(_release_stream_locks)
                else:
                    # Includes disconnect/failure before the producer started.
                    _release_stream_locks()

            async def _stream():
                try:
                    try:
                        db.begin_turn(
                            request.session_id,
                            request.message,
                            picked,
                            request.replace_from,
                        )
                    except sqlite3.Error as exc:
                        if not is_disk_full(exc):
                            raise
                        # The stream has begun: cutting it reads as a lost
                        # connection, and the app would keep reconnecting.
                        logger.error("Could not save the message: %s", exc)
                        yield _sse(
                            {
                                "type": "error",
                                "content": disk_full_message(full_drive(exc)),
                            }
                        )
                        return
                    _set_provisional_title(db, request.session_id, request.message)
                    if request.message != typed:
                        yield _sse({"type": "token_removed", "text": request.message})
                    # The detached lifecycle owns producer + persistence;
                    # this subscriber only relays buffered and live events.
                    async for chunk in srv._stream_chat_response(
                        db, session, agent_request
                    ):
                        yield chunk
                finally:
                    await _release_stream_resources()

            return StreamingResponse(
                _stream(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
                background=BackgroundTask(_release_stream_resources),
            )
        else:
            from .._chat_helpers import _record_run_outcome

            run_status = "failed"
            try:
                model_messages = []
                try:
                    turn_box: dict = {}
                    response_text = await srv._get_chat_response(
                        db,
                        session,
                        agent_request,
                        model_messages=model_messages,
                        turn_box=turn_box,
                    )
                    # Clean LLM output artifacts (same pipeline as streaming path)
                    if response_text:
                        response_text = _clean_answer_json(response_text)
                        response_text = _TOOL_CALL_JSON_SUB_RE.sub("", response_text)
                        response_text = _THOUGHT_JSON_SUB_RE.sub("", response_text)
                        response_text = _RAG_RESULT_JSON_SUB_RE.sub("", response_text)
                        response_text = _fix_double_escaped(response_text)
                        response_text = response_text.strip()
                    msg_id = db.add_message(
                        request.session_id,
                        "assistant",
                        response_text,
                        model_messages=model_messages or None,
                        ends_turn=True,
                        failed=bool(turn_box.get("failed")),
                        answered=bool(response_text and turn_box.get("answered")),
                    )
                    if "recording" in turn_box:
                        turn_box["recording"].link_message(msg_id)
                except Exception:
                    # The caller gets this error in the response itself.
                    db.discard_turn(question_id)
                    raise
                except asyncio.CancelledError:
                    # Shutdown or a dropped client: the reply is lost. Say so now;
                    # if the database has already closed, the next start does.
                    try:
                        db.close_turn(question_id, CANCELLED_TURN_NOTICE)
                    except (RuntimeError, sqlite3.Error) as exc:
                        logger.warning("Could not close the cancelled turn: %s", exc)
                    raise
                # Notify AgentLoop after the non-streaming response completes
                _notify_loop(request.session_id)

                # Fire-and-forget auto-titling, on the model this turn ran on;
                # see _maybe_update_session_title for the rules.
                from gaia.ui._chat_helpers import _maybe_update_session_title

                _spawn_background(
                    _maybe_update_session_title(
                        db=db,
                        session_id=request.session_id,
                        user_msg=request.message,
                        assistant_msg=response_text or "",
                        model_id=turn_box.get("model"),
                    )
                )
                run_status = "failed" if turn_box.get("failed") else "done"
                return ChatResponse(
                    message_id=msg_id,
                    content=response_text,
                    sources=[],
                )
            finally:
                _record_run_outcome(db, request.session_id, run_status)
                if request.replace_from is not None:
                    _spawn_background(asyncio.to_thread(forget_replaced_turns, db))
                session_lock.release()
    finally:
        if holds_turn:
            turn_queue.release()


async def _release_after(thread: threading.Thread, session_lock: asyncio.Lock):
    """Free a chat once the agent thread of its stopped turn has exited."""
    # Polled, not joined: a join would hold a worker of the shared executor.
    # No limit: the thread still drives this chat's agent until it exits.
    waited = 0.0
    while thread.is_alive():
        await asyncio.sleep(0.5)
        waited += 0.5
        if waited % 300 == 0:
            logger.warning(
                "A stopped chat's agent thread is still running after %.0f s; "
                "the chat stays busy until it returns",
                waited,
            )
    session_lock.release()


# A late answer to a turn that already ended: say so, not "no session".
_PROMPT_TURN_ENDED = (
    "That permission prompt is no longer waiting for an answer: the reply it "
    "belonged to has ended. Send a new message to ask GAIA to try again."
)
_QUESTION_TURN_ENDED = (
    "That question is no longer waiting for an answer: the reply it belonged "
    "to has ended. Send your answer as a new message instead."
)


class ToolConfirmRequest(BaseModel):
    """Request body for the tool confirmation endpoint.

    ``always`` answers "allow" and grants this exact invocation for the rest of
    the chat (see ``gaia.agents.base.tool_grants``); with ``everywhere`` the
    grant is kept for every chat, across restarts, instead
    (``gaia.ui.saved_grants``). ``changes`` picks the wider "changes to files
    in the folder" where a prompt also offers it. ``confirm_id`` echoes the
    prompt being answered, so a late click cannot approve a newer prompt.
    """

    session_id: str
    approved: bool
    always: bool = False
    everywhere: bool = False
    changes: bool = False
    confirm_id: Optional[str] = None


class ConfirmToolResponse(WireModel):
    """The answer reached the waiting prompt; ``granted`` is what "always" allowed."""

    status: Literal["ok"]
    approved: bool
    granted: Optional[str]


@router.post(
    "/api/chat/confirm-tool",
    response_model=ConfirmToolResponse,
    response_model_exclude_unset=True,
)
async def confirm_tool(request: ToolConfirmRequest, http_request: Request):
    """Answer the tool confirmation the agent is blocked on.

    The agent waits in ``SSEOutputHandler.confirm_tool_execution()`` until this
    endpoint resolves it with allow once, always allow (in this chat, or in
    every chat), or deny.
    """
    answer = await _answer_tool_prompt(request, http_request)
    verdict = "allowed" if request.approved else "denied"
    if request.approved and request.always:
        verdict = "always allowed"
    audit_approval(http_request, f"tool call {verdict} in chat {request.session_id}")
    return answer


async def _answer_tool_prompt(request: ToolConfirmRequest, http_request: Request):
    from .._chat_helpers import _active_sse_handlers

    handler = _active_sse_handlers.get(request.session_id)
    if not handler:
        raise HTTPException(status_code=404, detail=_PROMPT_TURN_ENDED)
    stale = HTTPException(
        status_code=409,
        detail="That permission prompt is no longer waiting for an answer.",
    )
    if request.everywhere and request.always and request.approved:
        # A rule for every chat is kept on this PC, so it is made only here.
        require_local_pc(http_request)
    if handler.relay_confirmation_pending():
        return await _confirm_relayed_tool(handler, request, stale)
    if request.changes:
        raise HTTPException(
            status_code=409,
            detail=(
                "This prompt doesn't offer allowing every change in the folder; "
                "answer it with allow once, always or deny."
            ),
        )
    always = request.always and request.approved
    with handler._confirm_lock:
        live_id = handler._confirm_id
        pending_tool = handler._confirm_tool if always else None
        pending_args = (handler._confirm_args or {}) if always else {}
        once_only = handler._confirm_once_only
    if always:
        # A late click must not grant whatever prompt replaced the one it answered.
        if request.confirm_id is not None and request.confirm_id != live_id:
            raise stale
        if once_only:
            raise HTTPException(
                status_code=409,
                detail=(
                    "You declined this call before, so it can only be allowed "
                    "once or denied."
                ),
            )
        call_scope = grant_scope(pending_tool, pending_args) if pending_tool else None
        if call_scope is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    "This call has no scope narrow enough to allow always; "
                    "answer it with allow once or deny."
                ),
            )
        from gaia.ui.sidecar.native_tools import is_chat_only_scope

        if request.everywhere and is_chat_only_scope(call_scope.key):
            raise HTTPException(
                status_code=409,
                detail=(
                    "This answer is kept for this chat only: it opens a folder "
                    "outside the chat's own, or a connector's tool that can do "
                    "something different next time."
                ),
            )
    everywhere = always and request.everywhere
    undo_id = None
    if everywhere:
        scope = grant_scope(pending_tool, pending_args)
        # Saved before the answer goes out: a save that fails leaves the prompt up.
        undo_id = await asyncio.to_thread(
            _save_everywhere,
            pending_tool,
            scope.label,
            scope.phrase or grant_phrase(pending_tool, scope.subject) or scope.label,
            scope.keys,
        )
    delivered = handler.resolve_tool_confirmation(
        request.approved, always=always, confirm_id=request.confirm_id
    )
    if not delivered:
        if undo_id is not None:
            # A prompt that expired meanwhile must not leave a grant behind.
            await asyncio.to_thread(_forget_saved, undo_id)
        raise stale
    if everywhere:
        # Other chats get it only once this answer is in.
        session_permissions.saved_grants_changed(added=set(scope.keys))
    run = run_manager.get(request.session_id)
    if run is not None:
        run.resolve_permission(request.confirm_id or live_id, approved=request.approved)
    granted = None
    if everywhere:
        granted = scope.label
    elif always:
        # Only now: a prompt that expired meanwhile must not leave a grant behind.
        granted = session_permissions.for_session(request.session_id).grant(
            pending_tool, pending_args
        )
    result = {"status": "ok", "approved": request.approved, "granted": granted}
    if everywhere:
        result["everywhere"] = True
    return result


def _save_everywhere(tool: str, scope: str, label: str, keys=()) -> Optional[str]:
    """Keep a grant for every chat, or raise 500.

    Returns the id to undo with when the prompt turns out stale, or None when
    it was saved already, so undoing never removes an earlier answer. Running
    turns are told by the caller, once the answer is delivered.
    """
    from gaia.automations.files import StateFileError

    try:
        gid, created = saved_grants.save(tool, scope, label, keys)
    except (StateFileError, OSError) as exc:
        raise HTTPException(
            status_code=500,
            detail=(
                f"Couldn't save this for every chat ({exc}), so nothing was "
                "answered. Allow it for this chat or once instead, and check "
                f"that {saved_grants.store_path()} can be written."
            ),
        ) from exc
    return gid if created else None


def _forget_saved(gid: str) -> None:
    """Take back a grant saved for a prompt that closed first, or raise 500."""
    from gaia.automations.files import StateFileError

    try:
        removed = saved_grants.remove(gid)
    except (StateFileError, OSError) as exc:
        raise HTTPException(
            status_code=500,
            detail=(
                "That prompt closed before your answer reached it, and the rule "
                f"saved for every chat couldn't be taken back ({exc}). Remove it "
                "in Settings › Safety and privacy."
            ),
        ) from exc
    session_permissions.saved_grants_changed(
        removed={k for row in removed for k in row["keys"]}
    )


async def _confirm_relayed_tool(
    handler, request: ToolConfirmRequest, stale: HTTPException
):
    """Deliver the answer to the sidecar a relayed run is parked on.

    "Always" is granted by the sidecar's session, so it is only taken where the
    prompt offered it — a sidecar whose grants this chat can list and revoke.
    """
    from starlette.concurrency import run_in_threadpool

    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.sidecar import grants as relayed_grants
    from gaia.ui.sidecar.native_tools import is_changes_scope, is_chat_only_scope

    always = request.always and request.approved
    changes = always and request.changes
    scope = handler.relay_always_scope(request.confirm_id, changes)
    if always and scope is None:
        if not handler.relay_confirmation_pending(request.confirm_id or ""):
            raise stale
        raise HTTPException(
            status_code=409,
            detail=(
                "This call has no scope narrow enough to allow always; "
                "answer it with allow once or deny."
            ),
        )
    proxy = handler.active_relay_proxy
    path_access = handler.relay_path_access(request.confirm_id)
    everywhere = always and request.everywhere
    if everywhere and is_chat_only_scope(scope):
        raise HTTPException(
            status_code=409,
            detail="You can allow this action for this chat only.",
        )
    skill = handler.relay_skill(request.confirm_id) if everywhere else {}
    if skill and (changes or skill.get("action")):
        return await _keep_for_skill(handler, request, skill, changes, stale)
    undo_id = None
    # A saved grant never answers a warned card, so this chat's agent needs it too.
    in_agent = (
        everywhere
        and is_changes_scope(scope)
        and handler.relay_warned(request.confirm_id)
    )
    if everywhere:
        call = handler.relay_saved_grant(request.confirm_id, changes)
        if call is None:
            raise stale
        # Saved here, not in the agent's session, so this chat answers once
        # and every chat's later prompt for the same call is answered for it.
        undo_id = await run_in_threadpool(_save_everywhere, *call)
        always = in_agent
    try:
        # Off the event loop: this is an HTTP round trip to the sidecar.
        delivered = await run_in_threadpool(
            handler.resolve_relay_confirmation,
            request.approved,
            request.confirm_id,
            always,
            changes=changes and always,
        )
    except SidecarError as exc:
        if undo_id is not None:
            await run_in_threadpool(_forget_saved, undo_id)
        raise HTTPException(
            status_code=409, detail=f"Could not deliver the decision: {exc}"
        ) from exc
    if not delivered:
        if undo_id is not None:
            await run_in_threadpool(_forget_saved, undo_id)
        raise stale
    if everywhere:
        run = run_manager.get(request.session_id)
        if run is not None:
            run.resolve_permission(request.confirm_id, approved=True)
        if in_agent:
            session_permissions.for_session(request.session_id).note_relayed_from_saved(
                scope
            )
            try:
                await run_in_threadpool(
                    relayed_grants.refresh, proxy, request.session_id
                )
            except SidecarError as exc:
                # Allowed already; the next turn revokes what this chat can't list.
                logger.error(
                    "Allowed for every chat, but could not list the agent's "
                    "grants for session %s: %s",
                    request.session_id[:8],
                    exc,
                )
        return {"status": "ok", "approved": True, "granted": scope, "everywhere": True}
    run = run_manager.get(request.session_id)
    if run is not None:
        run.resolve_permission(request.confirm_id, approved=request.approved)
    # A lasting read answer is a grant the agent keeps; it opens no path of its own.
    if request.approved and not always:
        for path in path_access:
            session_environment.note_approved_path(request.session_id, path)
    if always:
        try:
            await run_in_threadpool(relayed_grants.refresh, proxy, request.session_id)
        except SidecarError as exc:
            # Allowed already; the next turn revokes what this chat can't list.
            logger.error(
                "Allowed always, but could not list the agent's grants for "
                "session %s: %s",
                request.session_id[:8],
                exc,
            )
            return {"status": "ok", "approved": True, "granted": None}
    return {
        "status": "ok",
        "approved": request.approved,
        "granted": scope if always else None,
    }


async def _keep_for_skill(
    handler,
    request: ToolConfirmRequest,
    skill: Dict[str, Any],
    changes: bool,
    stale: HTTPException,
):
    """Keep "Always run" in the added skill's own record, then allow this call.

    The agent reads that record before every command, in every chat and app, and
    the entry lapses when the command is reviewed differently.
    """
    from starlette.concurrency import run_in_threadpool

    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.skills.access import drop_always_run, keep_always_run
    from gaia.skills.errors import SkillError
    from gaia.skills.manager import user_skills_dir

    name = str(skill.get("name") or "")
    action = "" if changes else str(skill["action"])

    async def undo() -> None:
        await run_in_threadpool(
            drop_always_run,
            user_skills_dir(),
            name,
            action=action or None,
            all_changes=changes,
        )

    try:
        await run_in_threadpool(
            keep_always_run,
            user_skills_dir(),
            name,
            action=action,
            command_digest=str(skill.get("command_digest") or ""),
            all_changes=changes,
            via="desktop",
        )
    except (SkillError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        delivered = await run_in_threadpool(
            handler.resolve_relay_confirmation, True, request.confirm_id
        )
    except SidecarError as exc:
        await undo()
        raise HTTPException(
            status_code=409, detail=f"Could not deliver the decision: {exc}"
        ) from exc
    if not delivered:
        await undo()
        raise stale
    run = run_manager.get(request.session_id)
    if run is not None:
        run.resolve_permission(request.confirm_id, approved=True)
    label = skill.get("always_changes_label" if changes else "always_label")
    return {
        "status": "ok",
        "approved": True,
        "granted": str(label or name),
        "everywhere": True,
    }


class PermissionModeRequest(BaseModel):
    """``ask`` prompts for every gated tool; ``auto`` lets GAIA decide which
    need asking; ``workspace`` runs file edits and commands in the chat's
    folders unasked; ``full_access`` runs them all unasked."""

    mode: str


PermissionMode = Literal[session_permissions.MODES]  # type: ignore[valid-type]


class PermissionGrantResponse(WireModel):
    """One "always allow" grant: its key and the label shown for it."""

    key: str
    label: str


class SessionPermissionsResponse(WireModel):
    """A chat's permission mode and its "always allow" grants."""

    session_id: str
    mode: PermissionMode
    grants: List[PermissionGrantResponse]


class SavedGrantResponse(WireModel):
    """A grant kept for every chat."""

    key: str
    label: str
    at: float


class PermissionsListResponse(WireModel):
    """The default mode for new chats, every chat with non-default permissions,
    and the grants kept for every chat."""

    default_mode: PermissionMode
    sessions: List[SessionPermissionsResponse]
    saved: List[SavedGrantResponse]


class DefaultPermissionModeResponse(WireModel):
    """The mode new chats start in."""

    default_mode: PermissionMode


def _permissions_view(session_id: str) -> dict:
    """The chat's mode and grants. In workspace mode, also the folders it
    covers and, when commands still ask, why (``workspace_sandbox`` codes)."""
    perms = session_permissions.get(session_id)
    if perms is None:
        return {
            "session_id": session_id,
            "mode": session_permissions.MODE_ASK,
            "grants": [],
        }
    view = {"session_id": session_id, "mode": perms.mode, "grants": perms.grants()}
    if perms.mode == session_permissions.MODE_WORKSPACE:
        from gaia.agents.base import workspace_sandbox

        view["workspace_folders"] = list(perms.workspace_roots)
        view["commands_ask"] = (
            perms.workspace_commands_ask or workspace_sandbox.unavailable_code()
        )
    return view


def _require_workspace_ready(db: ChatDatabase, session_id: str) -> List[str]:
    """The chat's folders, when workspace access can cover them.

    Raises:
        HTTPException: 409 for a chat with no folders, or one whose agent runs
            as its own program and cannot take the mode.
    """
    session = db.get_session(session_id) or {}
    if session_environment.relayed(session):
        try:
            refusal = session_environment.workspace_refusal(
                session.get("agent_type"), session_id=session_id
            )
        except session_environment.EnvironmentChangeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if refusal is not None:
            raise HTTPException(status_code=409, detail=refusal)
    try:
        folders = session_environment.load(db, session_id)["folders"]
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not folders:
        raise HTTPException(
            status_code=409,
            detail=(
                "Add a folder to this chat first: Workspace access covers only "
                "the chat's folders."
            ),
        )
    return folders


def _require_session(db: ChatDatabase, session_id: str) -> None:
    if db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail=f"No chat {session_id!r}.")


@router.get(
    "/api/chat/permissions",
    response_model=PermissionsListResponse,
    response_model_exclude_unset=True,
)
async def list_permissions():
    """Every chat not in ask, or with "always allow" grants, for Settings.

    ``default_mode`` is the mode a new chat starts in (``full_access``, else
    ``ask_mode``, in config, else auto).
    ``saved`` lists the grants kept for every chat; an unreadable file is a 500
    that names it, never an empty list.
    """
    return {
        "default_mode": session_permissions.default_mode(),
        "sessions": [
            {"session_id": sid, "mode": p.mode, "grants": p.grants()}
            for sid, p in session_permissions.all_sessions().items()
            if p.grants() or p.mode != session_permissions.MODE_ASK
        ],
        "saved": await asyncio.to_thread(_saved_view),
    }


def _saved_view() -> list:
    from gaia.automations.files import StateFileError

    try:
        rows = saved_grants.saved()
    except StateFileError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return [{"key": r["key"], "label": r["label"], "at": r["at"]} for r in rows]


@router.delete("/api/chat/permissions/saved")
async def remove_saved_grants(key: Optional[str] = None):
    """Remove one grant kept for every chat (``?key=``), or all of them.

    Takes effect on the next gated call, in turns already running too.
    """
    from gaia.automations.files import StateFileError

    scopes = {
        r["scope"]
        for r in await asyncio.to_thread(saved_grants.saved_or_none_on_error)
        if key in (None, r["key"])
    }
    for session_id, perms in session_permissions.all_sessions().items():
        for held in perms.relayed_from_saved(scopes):
            if _live_proxy(session_id, perms.relayed_agent) is not None:
                await _revoke_relayed(session_id, perms.relayed_agent, held)
            else:
                # No turn runs; the next one revokes what the chat doesn't list.
                perms.forget_relayed(held)
    try:
        removed = await asyncio.to_thread(saved_grants.remove, key)
    except (StateFileError, OSError) as exc:
        raise HTTPException(
            status_code=500,
            detail=(
                f"Couldn't remove it ({exc}), so it is still allowed. Check that "
                f"{saved_grants.store_path()} can be written, or delete that file "
                "to remove every one."
            ),
        ) from exc
    if key is not None and not removed:
        raise HTTPException(status_code=404, detail=f"Nothing saved as {key!r}.")
    session_permissions.saved_grants_changed(
        removed={k for row in removed for k in row["keys"]}
    )
    return {"saved": await asyncio.to_thread(_saved_view)}


@router.put(
    "/api/chat/permissions",
    dependencies=[Depends(require_local_pc)],
    response_model=DefaultPermissionModeResponse,
    response_model_exclude_unset=True,
)
async def set_default_permission_mode(body: PermissionModeRequest):
    """Set the mode new chats start in: ``full_access`` and ``ask_mode`` in
    ``~/.gaia/config.json``.

    ``full_access`` is the key the TUI's ``/full-access always`` writes; the TUI
    has no Auto and starts in accept edits, or in ask with ``ask_mode``. Chats
    already open keep the mode they have.
    A paired phone can't change it: it would apply to every future chat on the
    PC, the TUI's included.
    """
    if body.mode == session_permissions.MODE_WORKSPACE:
        raise HTTPException(
            status_code=422,
            detail=(
                "Workspace access is set per chat, because it covers that chat's "
                "folders. New chats can start in Ask, Auto or Full access."
            ),
        )
    if body.mode not in session_permissions.DEFAULT_MODES:
        raise HTTPException(
            status_code=422, detail=f"Unknown permission mode {body.mode!r}."
        )
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        await asyncio.to_thread(
            GaiaConfig.save_keys,
            {
                "full_access": body.mode == session_permissions.MODE_FULL_ACCESS,
                "ask_mode": body.mode == session_permissions.MODE_ASK,
            },
        )
    except (GaiaConfigError, OSError) as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Couldn't save the default permission mode: {exc}",
        ) from exc
    return {"default_mode": session_permissions.default_mode()}


@router.get(
    "/api/chat/permissions/{session_id}",
    response_model=SessionPermissionsResponse,
    response_model_exclude_unset=True,
)
async def get_permissions(session_id: str, db: ChatDatabase = Depends(get_db)):
    """This chat's permission mode and its "always allow" grants."""
    _require_session(db, session_id)
    return _permissions_view(session_id)


@router.put(
    "/api/chat/permissions/{session_id}",
    response_model=SessionPermissionsResponse,
    response_model_exclude_unset=True,
)
async def set_permission_mode(
    session_id: str,
    body: PermissionModeRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Switch between ask, auto, workspace and full access; applies to the next gated tool."""
    _require_session(db, session_id)
    perms = session_permissions.for_session(session_id)
    if body.mode == session_permissions.MODE_WORKSPACE:
        folders = await asyncio.to_thread(_require_workspace_ready, db, session_id)
        perms.set_workspace_roots(folders)
    try:
        perms.set_mode(body.mode)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await _sync_relayed_mode(session_id, body.mode)
    await _sync_relayed_workspace(
        session_id,
        (
            list(perms.workspace_roots)
            if body.mode == session_permissions.MODE_WORKSPACE
            else []
        ),
    )
    audit_approval(http_request, f"chat {session_id} set to {body.mode}")
    return _permissions_view(session_id)


async def _sync_relayed_workspace(session_id: str, folders: List[str]) -> None:
    """Carry Workspace on (over *folders*) or off to a relayed run in flight.

    The next turn sets it before it starts either way. If turning it off can't
    reach the sidecar, the run is stopped, as for Full access.
    """
    from starlette.concurrency import run_in_threadpool

    from gaia.daemon.sidecars.errors import SidecarError

    from .._chat_helpers import _active_sse_handlers

    handler = _active_sse_handlers.get(session_id)
    proxy = getattr(handler, "active_relay_proxy", None)
    sidecar_session = getattr(handler, "active_relay_workspace_session", None)
    if proxy is None or sidecar_session is None:
        return
    try:
        await run_in_threadpool(proxy.set_workspace, sidecar_session, folders)
    except SidecarError as exc:
        if not folders:
            handler.cancelled.set()
            handler.close_active_relay_response()
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Workspace is off, but the running agent couldn't be told "
                    f"({exc}), so its turn was stopped. Send the message again."
                ),
            ) from exc
        raise HTTPException(
            status_code=502,
            detail=(
                f"Workspace is saved, but the running agent couldn't be told "
                f"({exc}), so this turn keeps asking. It applies from the next "
                "message."
            ),
        ) from exc


#: A mode as the person sees it named, for messages about a switch.
_MODE_NAMES = {
    session_permissions.MODE_ASK: "Ask",
    session_permissions.MODE_AUTO: "Auto",
    session_permissions.MODE_WORKSPACE: "Workspace",
    session_permissions.MODE_FULL_ACCESS: "Full access",
}


async def _sync_relayed_mode(session_id: str, mode: str) -> None:
    """Carry a mode switch to the sidecar session of a relayed run in flight.

    The sidecar only knows full access on or off: in Auto it asks, and the
    relay decides. The next turn sets the mode before it starts either way. If
    a switch away from full access can't reach the sidecar, the run is
    stopped: it can't be left running with full access the user turned off.
    """
    enabled = mode == session_permissions.MODE_FULL_ACCESS
    from starlette.concurrency import run_in_threadpool

    from gaia.daemon.sidecars.errors import SidecarError

    from .._chat_helpers import _active_sse_handlers

    handler = _active_sse_handlers.get(session_id)
    proxy = getattr(handler, "active_relay_proxy", None)
    sidecar_session = getattr(handler, "active_relay_mode_session", None)
    if proxy is None or sidecar_session is None:
        return
    try:
        await run_in_threadpool(proxy.set_bypass, sidecar_session, enabled)
    except SidecarError as exc:
        if not enabled:
            handler.cancelled.set()
            handler.close_active_relay_response()
            raise HTTPException(
                status_code=502,
                detail=(
                    f"{_MODE_NAMES.get(mode, 'Ask')} is saved, but the running "
                    f"agent couldn't be told ({exc}), so its turn was stopped. "
                    "Send the message again."
                ),
            ) from exc
        raise HTTPException(
            status_code=502,
            detail=(
                f"Full access is saved, but the running agent couldn't be told "
                f"({exc}), so this turn keeps asking. It applies from the next "
                "message."
            ),
        ) from exc


@router.delete(
    "/api/chat/permissions/{session_id}/grants",
    response_model=SessionPermissionsResponse,
    response_model_exclude_unset=True,
)
async def revoke_grants(
    session_id: str, key: Optional[str] = None, db: ChatDatabase = Depends(get_db)
):
    """Revoke one "always allow" grant (``?key=``), or all of them.

    A relayed agent's grant is revoked in the agent's own session first, and
    stays listed when that fails, so the list never shows less than it allows.
    """
    _require_session(db, session_id)
    perms = session_permissions.get(session_id)
    relayed = 0
    if perms is not None and perms.relayed_agent is not None:
        targets = perms.relayed_keys() if key is None else [key]
        if any(k in perms.relayed_keys() for k in targets):
            await _revoke_relayed(session_id, perms.relayed_agent, key)
            relayed = len(targets)
    removed = perms.revoke(key) if perms is not None else 0
    if key is not None and removed == 0 and relayed == 0:
        raise HTTPException(status_code=404, detail=f"No grant {key!r} in this chat.")
    return _permissions_view(session_id)


def _live_proxy(session_id: str, agent_id: Optional[str]):
    """The sidecar connection of the chat's running turn, or None."""
    from .._chat_helpers import _active_sse_handlers

    handler = _active_sse_handlers.get(session_id)
    proxy = getattr(handler, "active_relay_proxy", None)
    return proxy if getattr(proxy, "agent_id", None) == agent_id else None


async def _revoke_relayed(session_id: str, agent_id: str, key: Optional[str]) -> None:
    """Revoke a grant the chat's relayed agent holds, through its sidecar."""
    from starlette.concurrency import run_in_threadpool

    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.sidecar import daemon_client
    from gaia.ui.sidecar import grants as relayed_grants

    def _revoke() -> None:
        proxy = _live_proxy(session_id, agent_id)
        if proxy is None:
            proxy = daemon_client.acquire_handle(agent_id).proxy()
        relayed_grants.revoke(proxy, session_id, key)

    try:
        await run_in_threadpool(_revoke)
    except SidecarError as exc:
        raise HTTPException(
            status_code=502,
            detail=(
                f"Couldn't reach the {agent_id} agent to revoke this ({exc}), so "
                "it is still allowed. Try again; restarting the agent also "
                "clears it."
            ),
        ) from exc


class UserInputRequest(BaseModel):
    """Request body for answering a mid-run ``needs_input`` question."""

    session_id: str
    request_id: str
    value: str


class UserInputResponse(WireModel):
    """The answer reached the waiting question."""

    status: Literal["ok"]
    request_id: str


@router.post(
    "/api/chat/user-input",
    response_model=UserInputResponse,
    response_model_exclude_unset=True,
)
async def user_input(request: UserInputRequest, http_request: Request):
    """Answer a mid-run ``needs_input`` question from the agent (#2595).

    Two run shapes can be waiting on this: an in-process agent blocked in
    ``SSEOutputHandler.request_user_input_blocking()`` (resolved via
    ``resolve_user_input``), or an email-relay run blocked on the sidecar's
    own ``/query`` loop (resolved via ``resolve_relay_input``, which posts to
    the sidecar). Tried in that order; a session with neither pending is a
    404, never a silent no-op accept.
    """
    from gaia.daemon.sidecars.errors import SidecarError

    from .._chat_helpers import _active_sse_handlers

    handler = _active_sse_handlers.get(request.session_id)
    if not handler:
        raise HTTPException(status_code=404, detail=_QUESTION_TURN_ENDED)
    request.value = await _without_token(request.value, http_request)
    delivered = handler.resolve_user_input(request.request_id, request.value)
    if not delivered:
        try:
            delivered = handler.resolve_relay_input(request.request_id, request.value)
        except SidecarError as exc:
            raise HTTPException(
                status_code=409,
                detail=f"Could not deliver the answer: {exc}",
            ) from exc
    if not delivered:
        raise HTTPException(
            status_code=404,
            detail="That question is no longer waiting for an answer: it was "
            "already answered or its wait ran out.",
        )
    return {"status": "ok", "request_id": request.request_id}


class ScriptedUserRequest(BaseModel):
    """Commands the eval's scripted user declines; empty turns it off."""

    decline_commands: List[str] = []
    #: Cap on declines of each named command; unset declines every time.
    decline_commands_times: Optional[int] = None


@router.post(
    "/api/eval/scripted-user", dependencies=[Depends(refuse_on_device_listener)]
)
async def set_scripted_user(request: ScriptedUserRequest):
    """Script a user who declines these commands and answers nothing (#4447).

    Eval-only: 403 unless the backend runs with ``GAIA_EVAL_SCRIPTED_USER=1``,
    because a scripted user overrides real approvals for every session.
    """
    from gaia.ui import scripted_user

    if os.environ.get(scripted_user.ENV_VAR) != "1":
        raise HTTPException(
            status_code=403,
            detail=(
                "The scripted eval user is disabled. Restart the Agent UI backend "
                f"with {scripted_user.ENV_VAR}=1 to let `gaia eval agent` run "
                "scenarios that set setup.decline_commands."
            ),
        )
    try:
        declined = scripted_user.set_declined_commands(
            request.decline_commands, request.decline_commands_times
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"status": "ok", "decline_commands": declined}


class CancelStreamRequest(BaseModel):
    session_id: str


class CancelStreamResponse(WireModel):
    """The running or queued turn was told to stop."""

    status: Literal["ok"]
    cancelled: Literal[True]


@router.post(
    "/api/chat/cancel",
    response_model=CancelStreamResponse,
    response_model_exclude_unset=True,
)
async def cancel_stream(request: CancelStreamRequest):
    """Cancel an active streaming chat session by setting its SSE handler cancelled flag.

    This allows the frontend's Cancel button to gracefully request cancellation
    without tearing down the HTTP connection.
    """
    from .._chat_helpers import _active_sse_handlers

    handler = _active_sse_handlers.get(request.session_id)
    if handler:
        # Mark a resumed relay cancelled before withdrawing its queued hand-back.
        handler.cancelled.set()
        turn_queue.cancel(request.session_id)
        # #2109: an email-relay turn can be parked in a blocking socket read that
        # the cancelled flag alone can't interrupt — force it to error out now.
        handler.close_active_relay_response()
        return {"status": "ok", "cancelled": True}
    # A turn still waiting in line has no handler yet; withdraw it instead.
    if turn_queue.cancel(request.session_id):
        return {"status": "ok", "cancelled": True}
    raise HTTPException(
        status_code=404, detail="No active chat session found for this session ID"
    )


class ActiveRunStep(WireModel):
    """The step a turn is on, with what the chat's own live line needs to word it."""

    kind: Literal["thinking", "writing", "tool", "status"]
    tool: Optional[str] = None
    detail: Optional[str] = None
    narration: Optional[str] = None
    mcp_server: Optional[str] = None
    mcp_server_label: Optional[str] = None
    mcp_tool: Optional[str] = None
    model_title: Optional[bool] = None
    status: Optional[str] = None


class ActiveRunAsk(WireModel):
    """What a paused turn wants from the user."""

    question: Optional[str] = None
    tool: Optional[str] = None
    narration: Optional[str] = None
    model_title: Optional[bool] = None
    path_kind: Optional[str] = None


class ActiveRunActivity(WireModel):
    """How long a turn has run, and its step when known."""

    elapsed_ms: int
    step: Optional[ActiveRunStep] = None
    ask: Optional[ActiveRunAsk] = None


class ActiveRunsResponse(WireModel):
    """Chats with a turn in flight, those waiting in line, and those paused on the user."""

    session_ids: List[str]
    queued: List[str]
    awaiting_user: Dict[str, Literal["permission", "question"]]
    activity: Dict[str, ActiveRunActivity]


@router.get(
    "/api/chat/active",
    response_model=ActiveRunsResponse,
    response_model_exclude_unset=True,
)
async def list_active_runs():
    """Return the chats with a turn in flight, and what each is waiting on.

    The Agent UI polls this for the chat list: runs continue server-side
    after the user navigates away, so this is the source of truth
    independent of any open SSE connection (#1580 follow-up).

    * ``session_ids`` — every chat with a turn running or waiting in line.
    * ``queued`` — chats waiting for the model, first to run next first.
    * ``awaiting_user`` — chat id → ``"permission"`` or ``"question"`` for
      turns paused on the user (#5221).
    * ``activity`` — chat id → how long the turn has run, the step it is on
      (left out while unknown) and what it asks while paused.
    """
    session_ids = run_manager.active_sessions()
    awaiting = {}
    activity = {}
    for sid in session_ids:
        run = run_manager.get(sid)
        handler = run.handler if run is not None else None
        waiting_on = handler.waiting_on() if handler is not None else None
        if waiting_on:
            awaiting[sid] = waiting_on
        if run is not None:
            activity[sid] = run.activity.snapshot(waiting=bool(waiting_on))
    return {
        "session_ids": session_ids,
        "queued": [sid for sid in turn_queue.waiting() if run_manager.is_running(sid)],
        "awaiting_user": awaiting,
        "activity": activity,
    }


@router.get(
    "/api/chat/attach",
    responses=_sse_response("The running turn's events so far, then the rest live."),
)
async def attach_stream(session_id: str):
    """Re-attach to an in-flight background run and stream its events (SSE).

    Used when the user revisits a session whose turn is still running. The
    response replays every event emitted so far, then streams live events
    to completion. No session lock is taken — the originating ``/send`` run
    already owns the turn; this is a read-only subscriber.
    """
    if not run_manager.is_running(session_id):
        raise HTTPException(
            status_code=404,
            detail="No active run for this session.",
        )

    srv = _server_mod()
    return StreamingResponse(
        srv._attach_chat_stream(session_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


class FollowUpRequest(BaseModel):
    session_id: str
    text: str


class FollowUpDelivered(WireModel):
    """The running turn took the message."""

    delivered: Literal[True]


class FollowUpOutcome(WireModel):
    """What the last finished turn did with the messages added to it."""

    taken: List[str]
    returned: List[str]


@router.post(
    "/api/chat/followup",
    response_model=FollowUpDelivered,
    response_model_exclude_unset=True,
)
async def send_followup(request: FollowUpRequest):
    """Hand a message to the session's running turn, picked up at its next step.

    404 means no turn is running, 409 that the running one cannot take it (not
    yet at the model, or relayed to an agent that refused it or cannot take
    one). Either way the message was not delivered, so the caller must queue it.
    """
    from starlette.concurrency import run_in_threadpool

    from gaia.daemon.sidecars.errors import SidecarError

    from .skill_setup import token_waited_for

    text = request.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="A follow-up needs some text.")
    if not run_manager.is_running(request.session_id):
        raise HTTPException(
            status_code=404,
            detail="No reply is running in this chat; send it as a new message.",
        )
    if await run_in_threadpool(token_waited_for, text):
        # The chat matches this message by its text, so it goes as its own message,
        # where the token is taken out.
        raise HTTPException(
            status_code=409,
            detail="This message holds a token for a skill's setup; it is sent as "
            "the next message once the reply ends.",
        )
    try:
        # Off the event loop: a relayed turn's delivery is an HTTP round trip.
        delivered = await run_in_threadpool(followups.deliver, request.session_id, text)
    except SidecarError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"The running reply did not take the message ({exc}); it is "
            "sent as the next message once the reply ends.",
        ) from exc
    if not delivered:
        raise HTTPException(
            status_code=409,
            detail="The running reply cannot take a message right now; it is "
            "sent as the next message once the reply ends.",
        )
    return {"delivered": True}


@router.get(
    "/api/chat/followup/{session_id}",
    response_model=FollowUpOutcome,
    response_model_exclude_unset=True,
)
async def followup_outcome(session_id: str, db: ChatDatabase = Depends(get_db)):
    """What the chat's last finished turn did with the messages added to it.

    ``taken`` were read by the turn and recorded in the chat; ``returned`` were
    not and should go out as their own messages. 409 while a turn still runs,
    since its follow-ups have no outcome yet. A deleted chat is a terminal
    condition for queued messages, so it must not look like an empty outcome.
    """
    # Check existence first: a stale run entry must not turn a deleted chat into
    # a misleading 409, and the client uses 404 to discard its local queue.
    _require_session(db, session_id)
    if run_manager.is_running(session_id):
        raise HTTPException(
            status_code=409,
            detail="A reply is still running in this chat; ask again once it ends.",
        )
    return followups.last_outcome(session_id)


class ExactTokenizer(WireModel):
    exact: Literal[True]
    model: str


class EstimatedTokenizer(WireModel):
    exact: Literal[False]
    reason: str


class ContextCategory(WireModel):
    key: str
    label: str
    tokens: int


class ToolLoading(WireModel):
    """Tools sent with every request, and those loaded only when needed."""

    loaded: List[str]
    on_demand: List[str]


class PutAwayContext(WireModel):
    results: int
    tokens: int


class SummarizedContext(WireModel):
    turns: int
    tokens: int
    summary_tokens: int


class ContextState(WireModel):
    """What the agent moved out of the window to keep going."""

    put_away: Optional[PutAwayContext]
    summarized: Optional[SummarizedContext]


class ContextMeasured(WireModel):
    """How full the model's context is for the chat's next message, by kind."""

    available: Literal[True]
    window: int
    reply_reserve: int
    system: int
    skills: Optional[int] = None
    memory: Optional[int] = None
    tools: int
    tool_definitions: Optional[int] = None
    documents: int
    history: int
    query: int
    used: int
    history_budget: int
    history_used: int
    turns_in_view: int
    turns_hidden: int
    at_risk: List[str]
    at_risk_tokens: int
    tokenizer: Optional[
        Annotated[
            Union[ExactTokenizer, EstimatedTokenizer], Field(discriminator="exact")
        ]
    ] = None
    categories: Optional[List[ContextCategory]] = None
    tool_loading: Optional[ToolLoading] = None
    model: Optional[str] = None
    model_window: Optional[int] = None
    context_state: Optional[ContextState] = None


class ContextUnavailable(WireModel):
    """Why the chat's context can't be measured now."""

    available: Literal[False]
    reason: str
    # Stable code for ``reason``, when GAIA wrote it or coded an agent's own
    # error, so the UI can translate the framing. An older UI shows ``reason``.
    reason_code: Optional[str] = None
    # An agent error's own words, beside ``measurement_failed``, when it has any.
    reason_detail: Optional[str] = None


@router.get(
    "/api/chat/context/{session_id}",
    response_model=Annotated[
        Union[ContextMeasured, ContextUnavailable], Field(discriminator="available")
    ],
    response_model_exclude_unset=True,
)
async def get_context_usage(session_id: str, db: ChatDatabase = Depends(get_db)):
    """How full the model's context is for this chat's next message, by kind."""
    if not db.get_session(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    from .._chat_helpers import cached_session_agent, model_turns, relayed_context

    agent = cached_session_agent(session_id)
    if agent is None:
        # A relayed chat's agent lives in the sidecar, which measures each turn.
        relayed = relayed_context(session_id)
        if relayed is not None and "usage" in relayed:
            return {"available": True, **relayed["usage"]}
        if relayed is not None:
            return {"available": False, **relayed}
        # Measuring needs the chat's agent, which lives in memory between turns.
        if db.latest_message_id(session_id, role="assistant") is not None:
            return {
                "available": False,
                "reason": (
                    "Measured again with your next message: GAIA restarted or "
                    "switched models since this chat's last answer."
                ),
                "reason_code": "remeasure_next_turn",
            }
        return {
            "available": False,
            "reason": "Measured once GAIA has answered in this chat.",
            "reason_code": "not_answered_yet",
        }
    from gaia.agents.base.skill_budget import skill_budget_report

    from ..turn_insights import panel_context

    def _measure():
        usage = panel_context(
            agent, model_turns(agent, db, session_id), getattr(agent, "model_id", None)
        )
        usage["skill_budget"] = skill_budget_report(agent)
        return usage

    return {"available": True, **(await asyncio.to_thread(_measure))}


@router.get("/api/chat/context-fit/{session_id}")
async def get_context_fit(
    session_id: str, ctx_size: Optional[int] = None, db: ChatDatabase = Depends(get_db)
):
    """How much history this chat replays, and whether it fits a *ctx_size* window."""
    from ..context_fit import ContextFitError, context_fit

    try:
        return await asyncio.to_thread(context_fit, db, session_id, ctx_size)
    except ContextFitError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


class CompactRequest(BaseModel):
    ctx_size: int


@router.post("/api/chat/compact/{session_id}")
async def compact_chat_history(
    session_id: str,
    request: CompactRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Summarize this chat's older turns now, so its history fits a ``ctx_size`` window."""
    from ..context_fit import ContextFitError, compact_chat

    if not db.get_session(session_id):
        raise HTTPException(status_code=404, detail="Session not found")
    session_lock = http_request.app.state.session_locks.setdefault(
        session_id, asyncio.Lock()
    )
    if session_lock.locked() or run_manager.is_running(session_id):
        raise HTTPException(
            status_code=409,
            detail="GAIA is still answering in this chat. Change the context size "
            "once it finishes.",
        )
    # The summary runs on the model another chat may be answering with.
    if turn_queue.locked():
        raise HTTPException(
            status_code=409,
            detail="GAIA is answering in another chat. Change the context size "
            "once it finishes.",
        )
    async with session_lock:
        await turn_queue.acquire(session_id)
        try:
            return await asyncio.to_thread(
                compact_chat, db, session_id, request.ctx_size
            )
        except ContextFitError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        finally:
            turn_queue.release()


@router.get("/api/chat/performance/{session_id}")
async def get_chat_performance(session_id: str, db: ChatDatabase = Depends(get_db)):
    """Where each turn's time went, the chat's totals, and the model's state now."""
    session = db.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    from .._chat_helpers import (
        cached_session_agent,
        get_agent_registry,
        resolve_session_model,
    )
    from ..turn_insights import chat_totals, model_now

    agent = cached_session_agent(session_id)
    model = getattr(agent, "model_id", None) if agent is not None else None
    if not model:
        # Before the agent exists, the model the turn will run, not the stored default.
        model = resolve_session_model(
            session,
            session.get("agent_type") or "chat",
            db.get_setting("custom_model"),
            get_agent_registry(),
        )[0]

    def _read():
        turns = db.turn_performance(session_id)
        return {
            # The newest answer; "last turn" is unknown when it has no record.
            "latest_message_id": db.latest_message_id(session_id, role="assistant"),
            "turns": turns,
            "totals": chat_totals(turns),
            "now": model_now(model),
        }

    return await asyncio.to_thread(_read)


class RetryWithRequest(BaseModel):
    session_id: str
    message_id: int
    model: str


class RetryStats(WireModel):
    """The retried answer's numbers; zero tokens means the server did not report them."""

    model: str
    retried: Literal[True]
    seconds: float
    load_seconds: float
    input_tokens: int
    output_tokens: int
    tokens_per_second: float
    time_to_first_token: float


class RetryWithResponse(WireModel):
    """The retried answer, held until ``/api/chat/retry-with/choose`` keeps one."""

    message_id: int
    model: str
    content: str
    stats: RetryStats


@router.post(
    "/api/chat/retry-with",
    response_model=RetryWithResponse,
    response_model_exclude_unset=True,
)
async def retry_with(
    request: RetryWithRequest,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Answer the latest question again on another model, to compare.

    The other model runs on this PC, or at the cloud service that gave the
    answer: the chat has already gone there, so nothing new leaves the PC.
    The answer is held until ``/api/chat/retry-with/choose`` keeps one.
    """
    from gaia.llm.lemonade_client import LemonadeClientError, resolve_ctx_size
    from gaia.llm.local_only import cloud_blocked

    from .._chat_helpers import _runs_on_this_pc, _ui_cloud_provider

    sid = request.session_id
    if not db.get_session(sid):
        raise HTTPException(status_code=404, detail="Session not found")
    record = db.get_message_record(sid, request.message_id)
    cloud = _ui_cloud_provider(request.model)
    answered_by = ((record or {}).get("inference_stats") or {}).get("model")
    same_cloud = bool(cloud and answered_by) and cloud == _ui_cloud_provider(
        answered_by
    )
    if same_cloud and cloud_blocked():
        raise HTTPException(
            status_code=400,
            detail="Local only is on, so Retry with… can't use a cloud model. "
            "Turn it off in Settings › Safety and privacy, or pick a model on this PC.",
        )
    try:
        local = same_cloud or await asyncio.to_thread(_runs_on_this_pc, request.model)
    except LemonadeClientError as exc:
        logger.error(
            "Retry with: couldn't check %s runs locally: %s", request.model, exc
        )
        raise HTTPException(
            status_code=503,
            detail="Retry with… couldn't confirm the model runs on this PC because "
            "Lemonade's model list didn't load. Check that Lemonade is running in "
            "Settings > Models > Setup, then try again.",
        ) from exc
    if not local:
        raise HTTPException(
            status_code=400,
            detail="Retry with… compares models on this PC or at the cloud "
            "service that answered; pick one of those.",
        )
    if db.latest_message_id(sid) != request.message_id:
        raise HTTPException(
            status_code=409,
            detail="Only the latest answer can be retried with another model.",
        )
    if record is None or record["role"] != "assistant":
        raise HTTPException(
            status_code=409, detail="Only an answer from GAIA can be retried."
        )

    session_lock = http_request.app.state.session_locks.setdefault(sid, asyncio.Lock())
    if session_lock.locked() or run_manager.is_running(sid):
        raise HTTPException(
            status_code=409,
            detail="GAIA is still answering in this chat. Retry once it finishes.",
        )
    # Loading the other model unloads the one any running chat is using.
    if turn_queue.locked():
        raise HTTPException(
            status_code=409,
            detail="GAIA is answering in another chat. Retry once it finishes.",
        )
    async with session_lock:
        # Free a moment ago, so this takes the slot at once and holds new turns back.
        await turn_queue.acquire(sid)
        try:
            earlier, question, recorded = answer_retry.split_latest_turn(
                model_context_messages(db, sid, automations=False), record
            )
            messages = answer_retry.build_retry_messages(
                earlier, question, resolve_ctx_size(request.model)
            )
            result = await asyncio.to_thread(
                answer_retry.answer_with, request.model, messages, cloud=same_cloud
            )
        except answer_retry.RetryError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        finally:
            turn_queue.release()
    answer_retry.store_pending(
        sid,
        answer_retry.PendingRetry(
            message_id=request.message_id,
            model=request.model,
            content=result["content"],
            turn=question,
            recorded=recorded,
            stats=result["stats"],
        ),
    )
    return {"message_id": request.message_id, "model": request.model, **result}


class RetryChoiceRequest(BaseModel):
    session_id: str
    message_id: int
    keep: Literal["original", "retry"]


class KeptOriginal(WireModel):
    kept: Literal["original"]


class KeptRetry(WireModel):
    """The retried answer replaced the original."""

    kept: Literal["retry"]
    content: str
    #: The turn's saved inference stats with the retry's numbers over them.
    stats: Dict[str, Any]


@router.post(
    "/api/chat/retry-with/choose",
    response_model=Annotated[
        Union[KeptOriginal, KeptRetry], Field(discriminator="kept")
    ],
    response_model_exclude_unset=True,
)
async def choose_retry(request: RetryChoiceRequest, db: ChatDatabase = Depends(get_db)):
    """Keep the original or the retried answer; the chat continues from it."""
    sid = request.session_id
    pending = answer_retry.take_pending(sid, request.message_id)
    if pending is None:
        raise HTTPException(
            status_code=404,
            detail="That comparison is no longer open (GAIA restarted, or a "
            "newer one replaced it). Run Retry with… again.",
        )
    if request.keep == "original":
        return {"kept": "original"}
    if db.latest_message_id(sid) != request.message_id:
        raise HTTPException(
            status_code=409,
            detail="The chat moved on since this comparison; only the latest "
            "answer can be replaced.",
        )
    model_messages = (
        [*pending.turn, {"role": "assistant", "content": pending.content}]
        if pending.recorded
        else None
    )
    record = db.get_message_record(sid, request.message_id)
    if record is None:
        raise HTTPException(status_code=404, detail="That answer no longer exists.")
    # The turn's steps stay, so keep their count and where they ran.
    stats = {**(record["inference_stats"] or {}), **pending.stats}
    if not db.replace_answer(
        sid, request.message_id, pending.content, model_messages, stats
    ):
        raise HTTPException(status_code=404, detail="That answer no longer exists.")
    return {"kept": "retry", "content": pending.content, "stats": stats}
