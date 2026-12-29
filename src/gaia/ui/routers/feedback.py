# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Send feedback from the Agent UI to the GAIA team (:mod:`gaia.feedback`).

The dialog sends only what the user wrote and chose; this side adds the app
details and builds the attachments, so the dialog can show exactly what leaves
the PC before it does. Files stay in the dialog until Send, which passes them on
as they are. PC only: an attachment can hold GAIA's logs, which are
never read from another device.
"""

from __future__ import annotations

import asyncio
import secrets
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException

from gaia import feedback, feedback_files
from gaia.logger import get_logger

from .. import session_environment
from ..database import ChatDatabase
from ..dependencies import get_db
from ..models import (
    FeedbackOffer,
    FeedbackPreview,
    FeedbackRequest,
    FeedbackSend,
    FeedbackSent,
)
from ..security import require_local_pc, require_ui_header

log = get_logger(__name__)

router = APIRouter(
    tags=["feedback"],
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)


def _internet_off(session_id: Optional[str], db: ChatDatabase) -> bool:
    """Whether the open chat's Internet switch is off."""
    if not session_id or db.get_session(session_id) is None:
        return False
    with session_environment.held_internet_off(db, session_id) as off:
        return off


def _gather(
    body: FeedbackRequest, db: ChatDatabase
) -> Tuple[Dict[str, str], Optional[str], Optional[str], Optional[str]]:
    """The app details and, when asked for, the chat, the logs and the PC's specs."""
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
            detail="That chat no longer exists, so it can't be included. Leave it out or open another chat.",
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
    details = {
        k: v for k, v in feedback.system_meta(body.surface, model=model).items() if v
    }
    logs = None
    if body.include_logs:
        logs = feedback.recent_logs(body.error)
    elif body.error and body.error.strip():
        logs = feedback.error_text(body.error)
    system = None
    if body.include_system:
        from .onboarding import _probe_lemonade_devices

        # Sync routes run in a worker thread, so the async probe gets its own loop.
        system = feedback.system_details(asyncio.run(_probe_lemonade_devices()))
    return details, transcript, logs, system


def _blocked(session_id: Optional[str], db: ChatDatabase) -> Optional[str]:
    """What keeps feedback on this PC now: a privacy setting, or the chat's Internet switch."""
    return feedback.blocked_by() or (
        "internet_off" if _internet_off(session_id, db) else None
    )


def _refuse(e: feedback.FeedbackError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


# What the dialog showed, kept briefly so Send transmits exactly that.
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
            detail="What's sent is no longer current. Look it over again, then send.",
        )
    return found[1]


@router.post("/api/feedback/preview", response_model=FeedbackPreview)
def preview_feedback(
    body: FeedbackRequest, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Exactly what would be sent, without sending it.

    The returned ``token`` sends this same snapshot; there is none while the
    message is still empty.
    """
    details, transcript, logs, system = _gather(body, db)
    try:
        destination = feedback.feedback_url()
        payload = feedback.build_payload(
            body.message,
            kind=body.kind,
            email=body.email,
            transcript=transcript,
            logs=logs,
            system=system,
            meta={k: v for k, v in details.items() if k not in body.leave_out},
            require_message=False,
        )
    except feedback.FeedbackError as e:
        raise _refuse(e) from e
    return {
        "destination": destination,
        "payload": payload,
        "details": details,
        "blocked": _blocked(body.session_id, db),
        "token": _remember_preview(payload) if "message" in payload else None,
        "key_unread": feedback.masking_gap(),
    }


@router.get("/api/feedback/offer", response_model=FeedbackOffer)
def feedback_offer(
    session_id: Optional[str] = None, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Whether the app may offer Send feedback after an unexpected error."""
    from gaia.config import GaiaConfig

    return {
        "enabled": GaiaConfig.load().feedback_after_errors,
        "blocked": _blocked(session_id, db),
    }


@router.post("/api/feedback", response_model=FeedbackSent)
def send_feedback(
    body: FeedbackSend, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Send a previewed snapshot, and the files shown beside it, to amd-gaia.ai."""
    if _internet_off(body.session_id, db):
        raise HTTPException(
            status_code=409,
            detail="Internet is off for this chat, so nothing was sent. Turn it on, or open another chat.",
        )
    try:
        # First, so a refused file doesn't use up the snapshot.
        files = feedback_files.check([(f.name, f.data) for f in body.files])
        payload = _take_preview(body.token)
        if files:
            payload = {**payload, "files": files}
        result = feedback.send(payload)
    except feedback.FeedbackError as e:
        log.warning("Feedback not sent: %s", e)
        raise _refuse(e) from e
    log.info(
        "Feedback sent as #%s%s", result.id, " (repeat)" if result.duplicate else ""
    )
    return {"id": result.id, "duplicate": result.duplicate}
