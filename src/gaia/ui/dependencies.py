# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""FastAPI dependency injection for GAIA Agent UI.

Provides ``Depends``-compatible callables to retrieve shared resources
(database, tunnel manager, indexing tasks) from ``app.state``.
"""

from fastapi import HTTPException, Request

from .database import ChatDatabase
from .tunnel import TunnelManager


def get_db(request: Request) -> ChatDatabase:
    """Return the ChatDatabase instance stored on ``app.state``."""
    return request.app.state.db


def require_session(db: ChatDatabase, session_id: str) -> None:
    """Raise a 404 ``Session not found`` when ``session_id`` is not a chat."""
    if db.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail="Session not found")


def get_tunnel(request: Request) -> TunnelManager:
    """Return the TunnelManager instance stored on ``app.state``."""
    return request.app.state.tunnel


def get_indexing_tasks(request: Request) -> dict:
    """Return the dict of active background indexing tasks."""
    return request.app.state.indexing_tasks


def get_index_jobs(request: Request):
    """Return the :class:`~gaia.ui.index_jobs.IndexJobs` registry on ``app.state``."""
    return request.app.state.index_jobs


def get_upload_locks(request: Request) -> dict:
    """Return the dict of per-file upload locks."""
    return request.app.state.upload_locks


def get_document_locks(request: Request) -> dict:
    """Return the dict of per-chat locks shared by document saves and Undo."""
    return request.app.state.document_locks
