# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Settings → Abilities → Automations: what GAIA runs on its own, and what that told the user.

Reads and writes the same store as ``gaia automation`` (``gaia.automations.
store``), so the app, the terminal and chat always show the same list. A
change made here is the user's own click, so it asks nothing further.

**Local-PC only**, like Settings → Connectors → Messaging: a trigger's check is a command
that runs on this PC, and its prompts can carry private detail.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException

from gaia.automations import files, store

from ..database import ChatDatabase
from ..dependencies import get_db
from ..models import WireModel
from ..security import require_local_pc, require_ui_header

router = APIRouter(
    prefix="/api/automations",
    tags=["automations"],
    dependencies=[Depends(require_local_pc)],
)

HEARTBEAT_NAME = "heartbeat"


class AutomationRow(WireModel):
    """One automation, in raw values the app words and formats itself."""

    id: str
    name: str
    #: One of ``store.KINDS``; the file is not checked on load, so not narrowed here.
    kind: str
    heartbeat: bool
    paused: bool
    every_seconds: int
    next_at: float
    last_run_at: float
    runs: int
    prompt: str
    say: str
    check: str
    quiet: str
    days: str
    failures: int


class AutomationList(WireModel):
    automations: List[AutomationRow]


class AutomationDeliveryRow(WireModel):
    """One message an automation delivered in the app."""

    id: str
    name: str
    #: One of ``store.KINDS``; "" for a notice from GAIA itself.
    kind: str
    text: str
    due_at: float
    delivered_at: float
    late: bool
    failed: bool
    #: The chat it is a message in; null when it is a notification.
    session_id: Optional[str]
    announced: bool
    read: bool


class AutomationDeliveryList(WireModel):
    deliveries: List[AutomationDeliveryRow]


class DeliveryMarked(WireModel):
    """``first`` is false when it was marked before, e.g. by another window."""

    first: bool


def _row(item: store.Automation) -> Dict[str, Any]:
    """Raw values; the app words and formats them in the user's language."""
    item = store.readable(item)
    return {
        "id": item.id,
        "name": item.name,
        "kind": item.kind,
        "heartbeat": item.kind == store.KIND_ALERT
        and item.name.strip().lower() == HEARTBEAT_NAME,
        "paused": item.paused,
        "every_seconds": item.every_seconds,
        "next_at": item.next_at,
        "last_run_at": item.last_run_at,
        "runs": item.runs,
        "prompt": item.prompt,
        "say": item.say,
        "check": item.check,
        "quiet": item.quiet,
        "days": item.days,
        "failures": item.failures,
    }


_MARKS = {"announce": "announced", "read": "read", "dismiss": "dismissed"}


@router.get(
    "/deliveries",
    response_model=AutomationDeliveryList,
    response_model_exclude_unset=True,
)
def list_deliveries(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    fields = AutomationDeliveryRow.model_fields
    return {
        "deliveries": [
            {k: v for k, v in row.items() if k in fields}
            for row in db.automation_deliveries()
        ]
    }


@router.post(
    "/deliveries/{delivery_id}/{mark}",
    dependencies=[Depends(require_ui_header)],
    response_model=DeliveryMarked,
    response_model_exclude_unset=True,
)
def mark_delivery(
    delivery_id: str,
    mark: Literal["announce", "read", "dismiss"],
    db: ChatDatabase = Depends(get_db),
) -> Dict[str, Any]:
    return {"first": db.mark_automation_delivery(delivery_id, _MARKS[mark])}


def _load():
    try:
        return store.load()
    except files.StateFileError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("", response_model=AutomationList, response_model_exclude_unset=True)
def list_automations() -> Dict[str, Any]:
    items = _load()
    return {"automations": [_row(a) for a in items]}


@router.post(
    "/{ref}/{action}",
    dependencies=[Depends(require_ui_header)],
    response_model=AutomationRow,
    response_model_exclude_unset=True,
)
def set_automation(ref: str, action: Literal["pause", "resume"]) -> Dict[str, Any]:
    try:
        item = store.update(ref, paused=action == "pause")
    except store.AutomationError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except files.StateFileError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return _row(item)


@router.delete(
    "/{ref}",
    dependencies=[Depends(require_ui_header)],
    response_model=AutomationRow,
    response_model_exclude_unset=True,
)
def remove_automation(ref: str) -> Dict[str, Any]:
    try:
        item = store.remove(ref)
    except store.AutomationError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except files.StateFileError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return _row(item)
