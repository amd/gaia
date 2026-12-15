# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Settings › Privacy: what local models save of each chat for a quick return."""

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from gaia.config import CHAT_CACHES_MAX_GB, GaiaConfig, GaiaConfigError
from gaia.daemon.client import clear_saved_chats, saved_chats
from gaia.daemon.errors import DaemonError

router = APIRouter(tags=["settings"])


class SavedChatsSettings(BaseModel):
    """Whether chats are saved, and the disk space their files may take together."""

    enabled: bool
    max_gb: int = Field(..., ge=1, le=CHAT_CACHES_MAX_GB)


def _state() -> dict:
    config = GaiaConfig.load()
    return {
        "enabled": config.save_chat_caches,
        "max_gb": config.chat_caches_max_gb,
        **saved_chats(),
    }


def _save(body: SavedChatsSettings) -> dict:
    GaiaConfig.save_key("save_chat_caches", body.enabled)
    GaiaConfig.save_key("chat_caches_max_gb", body.max_gb)
    return _state()


def _clear() -> dict:
    clear_saved_chats()
    return _state()


async def _run(work, *args) -> dict:
    try:
        return await asyncio.to_thread(work, *args)
    except (DaemonError, GaiaConfigError, OSError) as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


@router.get("/api/settings/saved-chats")
async def get_saved_chats():
    """The setting, and how many chats are saved and the bytes they take."""
    return await _run(_state)


@router.put("/api/settings/saved-chats")
async def put_saved_chats(body: SavedChatsSettings):
    """Save the setting. Files over a lower limit go at the next save."""
    return await _run(_save, body)


@router.delete("/api/settings/saved-chats")
async def delete_saved_chats():
    """Delete every saved file. The chats themselves stay."""
    return await _run(_clear)
