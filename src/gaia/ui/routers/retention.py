# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Settings › Safety and privacy: delete chats older than N days (off by default)."""

import asyncio
import logging
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from gaia import chat_retention
from gaia.config import CHAT_RETENTION_MAX_DAYS, GaiaConfig, GaiaConfigError

from ..database import ChatDatabase
from ..dependencies import get_db
from ..run_manager import run_manager
from .sessions import SessionDeleteError, remove_session

logger = logging.getLogger(__name__)

router = APIRouter(tags=["settings"])

#: How often a running Agent UI looks for chats past the limit.
SWEEP_INTERVAL_S = 6 * 3600


class ChatRetentionSettings(BaseModel):
    """``days``: 0 keeps everything; otherwise chats older than this are deleted."""

    days: int = Field(..., ge=0, le=CHAT_RETENTION_MAX_DAYS)


async def sweep(app, db: ChatDatabase, days: int) -> int:
    """Delete chats and transcripts older than *days*. Returns the chats deleted.

    Pinned chats and a chat with a turn running are kept. Raises
    :class:`chat_retention.RetentionError` naming what could not be deleted,
    after deleting the rest.
    """
    if days <= 0:
        return 0
    deleted, failed = 0, []
    for session in await asyncio.to_thread(db.expired_sessions, days):
        if run_manager.is_running(session["id"]):
            continue
        try:
            deleted += bool(await remove_session(app, db, session))
        except SessionDeleteError as e:
            failed.append(str(e))
    if deleted:
        logger.info("Deleted %d chat(s) older than %d days", deleted, days)
        try:
            await asyncio.to_thread(db.scrub_deleted)
        except sqlite3.Error as e:
            failed.append(str(e))
    try:
        await asyncio.to_thread(chat_retention.prune_transcripts, days)
    except (chat_retention.RetentionError, OSError) as e:
        failed.append(str(e))
    if failed:
        raise chat_retention.RetentionError(" ".join(failed))
    return deleted


async def sweep_forever(app, db: ChatDatabase) -> None:
    """Sweep now and every :data:`SWEEP_INTERVAL_S`, with the saved setting."""
    while True:
        try:
            days = await asyncio.to_thread(chat_retention.retention_days)
            await sweep(app, db, days)
        except (
            chat_retention.RetentionError,
            GaiaConfigError,
            OSError,
            sqlite3.Error,
        ) as e:
            # A background task has no caller to raise to: the log is where it shows.
            logger.error("Chat retention: %s", e)
        await asyncio.sleep(SWEEP_INTERVAL_S)


@router.get("/api/settings/chat-retention")
async def get_chat_retention():
    """How long chats are kept; 0 keeps everything."""
    try:
        return {"days": await asyncio.to_thread(chat_retention.retention_days)}
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.put("/api/settings/chat-retention")
async def put_chat_retention(
    body: ChatRetentionSettings,
    http_request: Request,
    db: ChatDatabase = Depends(get_db),
):
    """Save the limit and delete what is already past it."""
    try:
        await asyncio.to_thread(GaiaConfig.save_key, "chat_retention_days", body.days)
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    try:
        deleted = await sweep(http_request.app, db, body.days)
    except chat_retention.RetentionError as e:
        raise HTTPException(
            status_code=500,
            detail=f"The setting was saved, but not every old chat could be deleted: {e}",
        ) from e
    return {"days": body.days, "deleted": deleted}
