# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Settings › Safety and privacy: count this install (off until the user says yes)."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StrictBool

from gaia import usage_counts
from gaia.config import GaiaConfigError

from ..security import refuse_on_device_listener, require_local_pc, require_ui_header

router = APIRouter(tags=["settings"])

#: Only the person at the PC may answer for it.
_ANSWER = [Depends(require_local_pc), Depends(require_ui_header)]


class UsageCountsSetting(BaseModel):
    enabled: StrictBool


@router.get(
    "/api/settings/usage-counts", dependencies=[Depends(refuse_on_device_listener)]
)
def get_usage_counts() -> Dict[str, Any]:
    """The answer (``null``: never asked), what blocks it, and what was last sent."""
    try:
        return usage_counts.status()
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.put("/api/settings/usage-counts", dependencies=_ANSWER)
def put_usage_counts(body: UsageCountsSetting) -> Dict[str, Any]:
    """Save the answer. Off also deletes the local record of earlier counts."""
    try:
        usage_counts.set_enabled(body.enabled)
        return usage_counts.status()
    except (GaiaConfigError, usage_counts.UsageCountsError) as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.post("/api/settings/usage-counts/asked", dependencies=_ANSWER)
def post_usage_counts_asked() -> Dict[str, bool]:
    """Record the question as asked, before the UI shows it. 409: it already was."""
    try:
        asked = usage_counts.mark_asked()
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    if not asked:
        raise HTTPException(
            status_code=409,
            detail={
                "status": "usage_counts_asked",
                "message": "The usage counts question was already asked.",
            },
        )
    return {"asked": True}
