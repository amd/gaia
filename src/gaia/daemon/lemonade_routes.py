# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``/daemon/v1/lemonade/*`` — the daemon's model server, on request.

The daemon owns the Lemonade process the way it owns a sidecar agent: it starts
it, tracks it, and reaps it on shutdown (see
:class:`gaia.llm.lemonade_supervisor.LemonadeSupervisor`). This router is how a
front-end asks for it. The Go TUI has no other way — it must not spawn a server
itself and must not shell out to the Python CLI — and routing every front-end
through the one supervisor is what makes "one machine-wide instance" true
rather than aspirational.

Blocking by design: the request does not return until the server answers health
or the attempt fails. It runs in a threadpool so the blocking probe loop never
stalls the event loop. A failure is a 503 whose ``detail`` is the supervisor's
own actionable message — never a 200 that quietly means "no LLM".
"""

from __future__ import annotations

from typing import List, Optional

# Module-level (like broker_routes.py): this module is imported lazily from
# create_app, and the endpoint annotations must resolve from module globals
# under PEP 563.
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from gaia.daemon.constants import API_PREFIX
from gaia.llm.lemonade_supervisor import LemonadeStartError, LemonadeSupervisor
from gaia.logger import get_logger

logger = get_logger(__name__)


class BeginTurnRequest(BaseModel):
    """See :meth:`gaia.daemon.chat_caches.ChatCaches.begin_turn`."""

    model: str
    session_id: Optional[str] = None
    pid: Optional[int] = None
    temporary: bool = False


class EndTurnRequest(BaseModel):
    tokens: Optional[int] = None


class ForgetChatRequest(BaseModel):
    session_id: str = Field(min_length=1)


class RegisterClientRequest(BaseModel):
    """A front end that is using GAIA's Lemonade; see gaia.daemon.lemonade_clients."""

    kind: str
    pids: List[int] = Field(min_length=1)
    name: str = ""
    # Set when a client repeats its registration (see LemonadeClients.register).
    client_id: Optional[str] = None
    # An app's window is in the tray or minimised; absent from clients that
    # do not say, which then count as in use.
    hidden: Optional[bool] = None


class StartRequest(BaseModel):
    """Optional overrides; every field has a host default."""

    # The window the started server must come up with. Omitted means "this
    # machine's device profile" — a server started without one answers /health
    # and then fails long requests, which reads as an agent bug.
    ctx_size: Optional[int] = Field(default=None, gt=0)


def build_lemonade_router(token: str, supervisor: LemonadeSupervisor) -> APIRouter:
    """Token-guarded routes over the daemon's *supervisor*."""
    from gaia.daemon.app import build_require_token

    require_token = build_require_token(token)
    router = APIRouter(
        prefix=f"{API_PREFIX}/lemonade",
        tags=["lemonade"],
        dependencies=[Depends(require_token)],
    )

    @router.post("/start")
    async def start(body: Optional[StartRequest] = None) -> dict:
        from gaia.config import GaiaConfigError

        ctx_size = body.ctx_size if body else None
        if ctx_size is None:
            try:
                ctx_size = _profile_ctx_size()
            except GaiaConfigError as e:
                raise HTTPException(status_code=503, detail=str(e)) from e

        try:
            state = await run_in_threadpool(supervisor.ensure_running, ctx_size)
        except LemonadeStartError as e:
            logger.warning("lemonade: start refused: %s", e)
            raise HTTPException(status_code=503, detail=str(e)) from e
        except Exception as e:  # noqa: BLE001 -- system boundary: never a bare 500
            logger.exception("lemonade: start failed unexpectedly")
            raise HTTPException(
                status_code=500,
                detail=(
                    "The GAIA background service hit an unexpected error starting "
                    f"the local model server: {type(e).__name__}: {e}\n"
                    "To fix: report it with the daemon log attached "
                    "(https://github.com/amd/gaia/issues).\n"
                    "Where to look: `gaia daemon logs`"
                ),
            ) from e

        if state.started:
            logger.info(
                "lemonade: started at %s in %.1fs (pid=%s)",
                state.base_url,
                state.waited_seconds,
                state.pid,
            )
        return _payload(state, ctx_size)

    @router.get("/status")
    def status() -> dict:
        """What the daemon knows about the server, without starting one.

        ``supervised`` distinguishes a server this daemon owns and will reap
        from one it merely found — the two behave differently at shutdown, and
        a status that blurred them would make that surprising.
        """
        return {
            "supervised": supervisor.is_running,
            "pid": supervisor.pid,
            "log_path": str(supervisor.log_path()),
        }

    return router


def build_clients_router(token: str, clients, owner) -> APIRouter:
    """``/daemon/v1/lemonade/clients`` -- front ends register while they use
    GAIA's Lemonade and release on exit (see
    :class:`gaia.daemon.lemonade_clients.LemonadeClients`)."""
    from gaia.daemon.app import build_require_token
    from gaia.daemon.lemonade_clients import ClientRejected

    require_token = build_require_token(token)
    router = APIRouter(
        prefix=f"{API_PREFIX}/lemonade/clients",
        tags=["lemonade"],
        dependencies=[Depends(require_token)],
    )

    @router.post("")
    def register(body: RegisterClientRequest) -> dict:
        try:
            result = clients.register(
                body.kind,
                body.pids,
                body.name,
                client_id=body.client_id,
                hidden=body.hidden,
            )
        except ClientRejected as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        if result["added"]:
            # A client wants the server: bring it back if the idle timeout
            # stopped it.
            owner.ensure_in_background()
        return result

    @router.delete("/{client_id}")
    async def release(client_id: str) -> dict:
        try:
            # Answered before the agents stop: an app that is quitting waits on this.
            return await run_in_threadpool(clients.release, client_id, wait=False)
        except KeyError as e:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"No GAIA client {client_id} is registered; it was already "
                    "released, or the daemon restarted since."
                ),
            ) from e

    @router.get("")
    def list_clients() -> dict:
        return clients.snapshot()

    return router


def build_chats_router(token: str, caches) -> APIRouter:
    """``/daemon/v1/lemonade/chats`` -- what a local model has read of each chat,
    kept on disk (see :class:`gaia.daemon.chat_caches.ChatCaches`).

    The Agent UI and the terminal app send their turns straight to the agent, so
    whoever runs the turn says here when it begins and ends; the relay does the
    same in-process for the turns it passes on.
    """
    from gaia.daemon.app import build_require_token

    router = APIRouter(
        prefix=f"{API_PREFIX}/lemonade/chats",
        tags=["lemonade"],
        dependencies=[Depends(build_require_token(token))],
    )

    @router.post("/turns")
    def begin(body: BeginTurnRequest) -> dict:
        turn_id, chat_cache = caches.begin_turn(
            body.model, body.session_id, body.pid, body.temporary
        )
        return {"turn_id": turn_id, "chat_cache": chat_cache}

    @router.post("/turns/{turn_id}/end")
    def end(turn_id: str, body: EndTurnRequest) -> dict:
        caches.end_turn(turn_id, body.tokens)
        return {"ended": True}

    @router.get("")
    def usage() -> dict:
        return caches.usage()

    @router.delete("")
    def clear() -> dict:
        try:
            return caches.clear()
        except OSError as e:
            raise HTTPException(status_code=500, detail=str(e)) from e

    @router.post("/forget")
    def forget(body: ForgetChatRequest) -> dict:
        try:
            return {"removed": caches.forget(body.session_id)}
        except OSError as e:
            raise HTTPException(status_code=500, detail=str(e)) from e

    return router


def _payload(state, ctx_size: int) -> dict:
    return {
        "status": "started" if state.started else "already_running",
        "base_url": state.base_url,
        "ctx_size": ctx_size,
        "supervised": state.owned,
        "pid": state.pid,
        "waited_seconds": round(state.waited_seconds, 2),
    }


def _profile_ctx_size() -> int:
    """This machine's pinned context window, from the persisted device profile.

    Resolves through the same ``GaiaConfig.default_device`` →
    ``profile_ctx_size`` path ``gaia.cli`` uses to size its own model loads, so
    a server the daemon starts serves the window every GAIA agent will ask for.
    A corrupt config raises ``GaiaConfigError`` rather than guessing.
    """
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import npu_default_ctx, profile_ctx_size, runs_on_npu

    config = GaiaConfig.load()
    if runs_on_npu(config.default_model):
        return npu_default_ctx(config.default_model)
    return profile_ctx_size(config.default_device)
