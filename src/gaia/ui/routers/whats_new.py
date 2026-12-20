# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The once-per-update "What's new" list (see :mod:`gaia.ui.whats_new`)."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException

from gaia.logger import get_logger

from .. import whats_new
from ..security import require_ui_header

logger = get_logger(__name__)

router = APIRouter(tags=["whats-new"])


def _failed(e: whats_new.WhatsNewError) -> HTTPException:
    logger.error("What's new: %s", e)
    return HTTPException(
        status_code=500, detail={"status": "whats_new_failed", "message": str(e)}
    )


@router.get("/api/whats-new")
def get_whats_new() -> Dict[str, Any]:
    """Whether this start follows an update to a final release, with its list."""
    try:
        return whats_new.status()
    except whats_new.WhatsNewError as e:
        raise _failed(e) from e


@router.post("/api/whats-new/shown", dependencies=[Depends(require_ui_header)])
def post_whats_new_shown() -> Dict[str, Any]:
    """Record the list as shown, before the UI shows it. 409: another window did."""
    try:
        if not whats_new.mark_shown():
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "whats_new_settled",
                    "message": "This version's What's new list was already shown.",
                },
            )
    except whats_new.WhatsNewError as e:
        raise _failed(e) from e
    return {"shown": True}
