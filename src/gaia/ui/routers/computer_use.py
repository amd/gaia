# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Settings › Computer use: what is on, and the changes an HTTP caller may make.

Nothing here can turn computer use on or raise its level. The agent's own
shell can reach this API (the token is a file it can read), so the routes only
read the state, lower the level, and make chat follow a level a person already
saved. Raising it is done by the desktop app's main process behind a native
dialog (``services/computer-use.cjs``), by the terminal app after a typed
confirmation, or by ``gaia computer-use enable`` at a terminal.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from gaia import harness_modes as hm
from gaia.config import GaiaConfig, GaiaConfigError
from gaia.logger import get_logger

from ..database import ChatDatabase
from ..dependencies import get_db
from ..security import require_local_pc, require_ui_header

logger = get_logger(__name__)

router = APIRouter(tags=["computer-use"])

SWITCH = "computer_use"

# A saved change the running agent has not picked up, because a chat was answering.
_restart_pending = False
_restart_lock = threading.Lock()


class LowerRequest(BaseModel):
    level: str


def _chat_model(db: ChatDatabase) -> str:
    from gaia.llm.lemonade_client import resolve_default_chat_model

    return db.get_setting("custom_model") or resolve_default_chat_model()


def _busy() -> bool:
    from gaia.ui.run_manager import run_manager
    from gaia.ui.setup_runner import runner as setup_runner

    return bool(run_manager.active_sessions()) or (setup_runner.status() or {}).get(
        "state"
    ) in ("running", "verifying")


def _unavailable(harness: str, model: str) -> Optional[str]:
    """Why computer use cannot be turned on here, or None when it can."""
    from gaia.agents.base.model_features import offers_computer_use
    from gaia.computer.gate import Gate
    from gaia.computer.providers import supported

    if not supported():
        return "unsupported"
    if Gate.locked_off():
        return "locked"
    if harness not in hm.SWITCH_APPLIES_TO[SWITCH]:
        return "agent"
    if not offers_computer_use(model):
        return "compact_model"
    return None


def _view(db: ChatDatabase) -> Dict[str, Any]:
    from gaia.computer.store import saved_store
    from gaia.daemon.sidecars import fetch

    from .harness import _display_name

    harness = fetch.saved_flagship()
    model = _chat_model(db)
    return {
        "level": _saved_level(saved_store()).value,
        # Whether chat asks for the tools; the level still decides what they may do.
        "in_chat": hm.current_switches()[SWITCH],
        "unavailable": _unavailable(harness, model),
        "chat_model": _display_name(model),
        "busy": _busy(),
        "restart_pending": _restart_pending,
    }


def _saved_level(store):
    from gaia.computer.errors import ComputerError

    try:
        return store.read_saved()
    except ComputerError as exc:
        raise _unreadable(exc) from exc


async def apply_pending_restart() -> None:
    """Apply a deferred change even when the person closed Settings."""
    if _restart_pending:
        import asyncio

        await asyncio.to_thread(_restart_agent, pending_only=True)


def _restart_agent(*, pending_only: bool = False) -> None:
    with _restart_lock:
        if not pending_only or _restart_pending:
            _restart_when_idle()


def _restart_when_idle() -> None:
    """Start the next message on a fresh agent, or leave it pending while one answers."""
    global _restart_pending
    if _busy():
        _restart_pending = True
        return
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui._chat_helpers import evict_all_session_agents
    from gaia.ui.security import FLAGSHIP_AGENT_ID
    from gaia.ui.sidecar import daemon_client

    evict_all_session_agents()
    try:
        daemon_client.stop_sidecar(FLAGSHIP_AGENT_ID)
    except SidecarError as e:
        _restart_pending = True
        raise HTTPException(
            status_code=500,
            detail={
                "status": "computer_use_restart_failed",
                "message": (
                    f"The change was saved, but the running agent could not be "
                    f"restarted: {e} Restart GAIA for it to take effect."
                ),
            },
        ) from e
    _restart_pending = False


def _set_in_chat(on: bool) -> bool:
    """Save the chat switch; return whether it changed."""
    switches = hm.current_switches()
    if switches[SWITCH] == on:
        return False
    GaiaConfig.save_keys({"harness_switches": {**switches, SWITCH: on}})
    logger.info("Computer use in chat set to %s", "on" if on else "off")
    return True


def _unreadable(e: Exception) -> HTTPException:
    return HTTPException(
        status_code=500,
        detail={"status": "computer_use_unreadable", "message": str(e)},
    )


@router.get("/api/computer-use")
def get_computer_use(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    try:
        if _restart_pending and not _busy():
            try:
                _restart_agent(pending_only=True)
            except HTTPException as e:
                # Still pending, and the answer says so.
                logger.warning("Computer use: %s", e.detail["message"])
        return _view(db)
    except (GaiaConfigError, ValueError) as e:
        raise _unreadable(e) from e


@router.post(
    "/api/computer-use/lower",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
def lower_computer_use(
    body: LowerRequest, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Turn computer use off, or drop it to a lower level. Never raises it."""
    from gaia.computer.errors import ComputerError
    from gaia.computer.model import Level
    from gaia.computer.store import saved_store

    try:
        wanted = Level(body.level)
    except ValueError as e:
        raise HTTPException(
            status_code=422,
            detail={
                "status": "computer_use_invalid",
                "message": f"{body.level!r} is not a level. The levels are off, "
                "system and apps.",
            },
        ) from e
    store = saved_store()
    current = _saved_level(store)
    if not current.allows(wanted):
        raise HTTPException(
            status_code=403,
            detail={
                "status": "computer_use_person_only",
                "message": "Only a person can turn computer use on or raise its "
                "level, in the GAIA desktop app or the terminal app. Nothing "
                "changed.",
            },
        )
    try:
        if current is not wanted:
            store.save(wanted)
            if _saved_level(store) is not wanted:
                raise ComputerError("The saved computer-use level did not change.")
            logger.info(
                "Computer use lowered from %s to %s", current.value, wanted.value
            )
        changed = _set_in_chat(False) if wanted is Level.OFF else False
        if current is not wanted or changed:
            _restart_agent()
        return _view(db)
    except ComputerError as e:
        raise HTTPException(
            status_code=500,
            detail={"status": "computer_use_save_failed", "message": str(e)},
        ) from e
    except (GaiaConfigError, ValueError) as e:
        raise _unreadable(e) from e


@router.post(
    "/api/computer-use/sync",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
def sync_computer_use(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """Make chat follow the saved level: its tools are asked for only while it is on.

    The desktop app calls this after a person changed the level there. It
    cannot turn anything on by itself: with the level off it switches chat off.
    """
    from gaia.computer.model import Level
    from gaia.computer.store import saved_store

    try:
        on = _saved_level(saved_store()) is not Level.OFF
        if on and _busy() and not hm.current_switches()[SWITCH]:
            raise HTTPException(
                status_code=409,
                detail={
                    "status": "computer_use_chat_busy",
                    "message": "GAIA is answering in a chat, and adding computer "
                    "use restarts the agent. Let it finish or stop it, then try "
                    "again.",
                },
            )
        # An agent started while it was off has no tools, so a level that is on
        # restarts it even when the switch was already set.
        if _set_in_chat(on) or on:
            _restart_agent()
        return _view(db)
    except (GaiaConfigError, ValueError) as e:
        raise _unreadable(e) from e
