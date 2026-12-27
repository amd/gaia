# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""ASGI compatibility host for the daemon-managed native GAIA agent.

The normal command launches gaiacpp directly. Embedders using server:app
authenticate here, and the daemon owns the native session and its credentials.
"""

import asyncio
from contextlib import asynccontextmanager

from gaiapy.entry import main

# The legacy module command only launches gaiacpp. Import the optional UI
# dependencies below solely for hosts importing the ASGI application.
if __name__ == "__main__":
    raise SystemExit(main())

from fastapi import FastAPI, HTTPException, Request
from gaiapy import caller_auth

from gaia.api.agent_proxy import authenticated_agent_router
from gaia.daemon.sidecars.errors import SidecarError
from gaia.ui.sidecar.daemon_client import acquire_handle

AGENT_ID = "gaia"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8141


def serve_http(argv):
    """Keep the legacy launcher on the same path as gaia-agent --serve."""
    return main(["--serve", *argv])


def build_app() -> FastAPI:
    config = caller_auth.config_from_environment()
    caller_auth.configure(config)

    @asynccontextmanager
    async def lifespan(_app):
        caller_auth.check_startup(config)
        yield

    application = FastAPI(
        title="GAIA agent bridge",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    application.add_middleware(caller_auth.HostOriginMiddleware)

    @application.get("/health")
    async def health():
        return {"status": "ok", "service": "gaia-agent-gaia"}

    @application.get("/version")
    @application.get("/v1/gaia/version")
    async def version():
        try:
            handle = await asyncio.to_thread(acquire_handle, AGENT_ID)
        except SidecarError as exc:
            raise HTTPException(503, str(exc)) from exc
        return {
            "apiVersion": handle.api_version,
            "agentVersion": handle.agent_version,
            "version": handle.agent_version,
            "agent": AGENT_ID,
        }

    def authorize(request: Request):
        if not caller_auth.token_ok(config, request.headers.get("authorization", "")):
            raise HTTPException(401, "A valid GAIA sidecar bearer token is required.")
        # Never let a flagship credential select another agent or a daemon route.
        path = request.scope["path"]
        if (
            request.path_params.get("agent_id") != AGENT_ID
            or any(ch in path for ch in ("%", "?", "#", "\\"))
            or any(segment in (".", "..") for segment in path.split("/"))
        ):
            raise HTTPException(404, "Unknown GAIA agent route.")

    application.include_router(authenticated_agent_router(authorize))
    return application


app = build_app()
