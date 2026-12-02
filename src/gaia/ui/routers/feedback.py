# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Send feedback from the Agent UI to the GAIA team (:mod:`gaia.feedback`).

The dialog sends only what the user wrote and whether to include the open chat;
this side adds the system details and builds the transcript, so the user can
preview exactly what leaves the PC before it does.
"""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException

from gaia import feedback
from gaia.logger import get_logger

from .. import feedback_prompt
from ..database import ChatDatabase
from ..dependencies import get_db
from ..models import (
    FeedbackPreview,
    FeedbackPromptStatus,
    FeedbackRequest,
    FeedbackSent,
)
from ..security import require_ui_header

log = get_logger(__name__)

router = APIRouter(tags=["feedback"])


def _gather(
    body: FeedbackRequest, db: ChatDatabase
) -> Tuple[Dict[str, Optional[str]], Optional[str], Optional[str], Optional[str]]:
    """The always-sent details and, when asked for, the chat, the logs and the PC's specs."""
    model = None
    transcript = None
    if body.include_transcript and not body.session_id:
        raise HTTPException(
            status_code=400,
            detail="Open the chat to include before sending it with feedback.",
        )
    session = db.get_session(body.session_id) if body.session_id else None
    if body.include_transcript and session is None:
        raise HTTPException(
            status_code=404,
            detail="That chat no longer exists, so it can't be included. Untick it or open another chat.",
        )
    if session is not None:
        model = session.get("model")
        if body.include_transcript:
            total = int(session.get("message_count") or 0)
            start = max(0, total - feedback.TRANSCRIPT_MESSAGES)
            messages = db.get_messages(
                body.session_id, limit=feedback.TRANSCRIPT_MESSAGES, offset=start
            )
            transcript = feedback.format_transcript(messages, session.get("title"))
    meta = feedback.system_meta(body.surface, locale=body.locale, model=model)
    logs = feedback.recent_logs(body.error) if body.include_logs else None
    system = None
    if body.include_system:
        from .onboarding import _probe_lemonade_devices

        # Sync routes run in a worker thread, so the async probe gets its own loop.
        system = feedback.system_details(asyncio.run(_probe_lemonade_devices()))
    return meta, transcript, logs, system


def _refuse(e: feedback.FeedbackError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


def _assemble(
    body: FeedbackRequest, db: ChatDatabase, *, require_message: bool
) -> Dict[str, Any]:
    """The exact submission for *body*; raises what the caller should answer with."""
    meta, transcript, logs, system = _gather(body, db)
    try:
        return feedback.build_payload(
            body.message,
            kind=body.kind,
            email=body.email,
            transcript=transcript,
            logs=logs,
            system=system,
            meta=meta,
            require_message=require_message,
        )
    except feedback.FeedbackError as e:
        raise _refuse(e) from e


# What "See what's sent" showed, kept briefly so Send transmits exactly that.
_PREVIEW_TTL_S = 15 * 60
_PREVIEW_MAX = 8
_previews: "OrderedDict[str, Tuple[float, Dict[str, Any]]]" = OrderedDict()
_previews_lock = threading.Lock()


def _remember_preview(payload: Dict[str, Any]) -> str:
    token = secrets.token_urlsafe(16)
    with _previews_lock:
        _previews[token] = (time.monotonic(), payload)
        while len(_previews) > _PREVIEW_MAX:
            _previews.popitem(last=False)
    return token


def _take_preview(token: str) -> Dict[str, Any]:
    with _previews_lock:
        found = _previews.pop(token, None)
    if found is None or time.monotonic() - found[0] > _PREVIEW_TTL_S:
        raise HTTPException(
            status_code=410,
            detail="That preview is no longer current. Look at what's sent again, then send.",
        )
    return found[1]


@router.post(
    "/api/feedback/preview",
    response_model=FeedbackPreview,
    dependencies=[Depends(require_ui_header)],
)
def preview_feedback(
    body: FeedbackRequest, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Exactly what would be sent, without sending it.

    The returned ``token`` sends this same snapshot; there is none while the
    message is still empty.
    """
    try:
        destination = feedback.feedback_url()
    except feedback.FeedbackError as e:
        raise _refuse(e) from e
    payload = _assemble(body, db, require_message=False)
    token = _remember_preview(payload) if "message" in payload else None
    return {"destination": destination, "payload": payload, "token": token}


@router.post(
    "/api/feedback",
    response_model=FeedbackSent,
    dependencies=[Depends(require_ui_header)],
)
def send_feedback(
    body: FeedbackRequest, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Send the user's feedback to amd-gaia.ai: the previewed snapshot when there is one."""
    if body.preview_token:
        payload = _take_preview(body.preview_token)
    else:
        payload = _assemble(body, db, require_message=True)
    try:
        result = feedback.send(payload)
    except feedback.FeedbackError as e:
        log.warning("Feedback not sent: %s", e)
        raise _refuse(e) from e
    try:
        feedback_prompt.mark_asked()
    except feedback_prompt.FeedbackPromptError as e:
        # It was sent; only the once-per-version ask may come again.
        log.warning("Feedback sent, but the ask could not be settled: %s", e)
    log.info(
        "Feedback sent as #%s%s (attached: %s)",
        result.id,
        " (repeat)" if result.duplicate else "",
        ", ".join(k for k in ("transcript", "logs", "system") if k in payload)
        or "nothing",
    )
    return {"id": result.id, "duplicate": result.duplicate}


def _prompt_error(e: feedback_prompt.FeedbackPromptError) -> HTTPException:
    return HTTPException(status_code=500, detail=str(e))


@router.get(
    "/api/feedback/prompt",
    response_model=FeedbackPromptStatus,
    dependencies=[Depends(require_ui_header)],
)
def feedback_prompt_status(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """Whether to ask for feedback now (once per version, after real use of it)."""
    try:
        return feedback_prompt.status(db)
    except feedback_prompt.FeedbackPromptError as e:
        raise _prompt_error(e) from e


@router.post(
    "/api/feedback/prompt",
    response_model=FeedbackPromptStatus,
    dependencies=[Depends(require_ui_header)],
)
def feedback_prompt_asked(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """The UI is about to ask: settle this version, or 409 when another window already did."""
    try:
        if not feedback_prompt.mark_asked():
            raise HTTPException(
                status_code=409, detail="Feedback was already asked for this version."
            )
        return feedback_prompt.status(db)
    except feedback_prompt.FeedbackPromptError as e:
        raise _prompt_error(e) from e
