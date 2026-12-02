# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Send feedback from the Agent UI to the GAIA team (:mod:`gaia.feedback`).

The dialog sends only what the user wrote and whether to include the open chat;
this side adds the system details and builds the transcript, so the user can
preview exactly what leaves the PC before it does.
"""

from __future__ import annotations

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
) -> Tuple[Dict[str, Optional[str]], Optional[str], Optional[str]]:
    """The system details and, when asked for, the chat's transcript and the logs."""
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
    return meta, transcript, logs


def _refuse(e: feedback.FeedbackError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


@router.post(
    "/api/feedback/preview",
    response_model=FeedbackPreview,
    dependencies=[Depends(require_ui_header)],
)
def preview_feedback(
    body: FeedbackRequest, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """What would be sent with the message, without sending anything."""
    try:
        destination = feedback.feedback_url()
    except feedback.FeedbackError as e:
        raise _refuse(e) from e
    meta, transcript, logs = _gather(body, db)
    return {
        "meta": meta,
        "transcript": transcript,
        "logs": logs,
        "destination": destination,
    }


@router.post(
    "/api/feedback",
    response_model=FeedbackSent,
    dependencies=[Depends(require_ui_header)],
)
def send_feedback(
    body: FeedbackRequest, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Send the user's feedback to amd-gaia.ai."""
    meta, transcript, logs = _gather(body, db)
    try:
        payload = feedback.build_payload(
            body.message,
            kind=body.kind,
            email=body.email,
            transcript=transcript,
            logs=logs,
            meta=meta,
        )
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
        "Feedback sent as #%s%s (transcript: %s, logs: %s)",
        result.id,
        " (repeat)" if result.duplicate else "",
        "transcript" in payload,
        "logs" in payload,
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
