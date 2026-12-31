# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The daemon's versioned client API surface (``/daemon/v1/*``).

Skeleton scope: a token-guarded ``status`` route and a ``shutdown`` route. Later
issues mount the custody API (``/host/v1/*``), the model broker, and the scheduler
into this same app.

Every ``/daemon/v1`` route requires the client token minted at startup. A request
without a valid token gets a 401 whose detail names what failed, what to do, and
where to look — no silent fallback to an unauthenticated response.
"""

from __future__ import annotations

import asyncio
import math
import secrets
import sys
import time
from contextlib import asynccontextmanager
from typing import Callable, Optional

from gaia.client_hangups import quiet_client_hangups
from gaia.daemon.constants import (
    API_PREFIX,
    AUTH_SCHEME,
    DAEMON_API_VERSION,
    SERVICE_ID,
)
from gaia.daemon.paths import instance_path
from gaia.daemon.timeouts import agent_read_timeout
from gaia.listener_guard import keep_listening_after_client_resets


def build_require_token(token: str):
    """FastAPI dependency enforcing the daemon client token (closure — no
    shared global state). Shared by the core routes here and the agents
    router so the 401 contract never forks."""
    from fastapi import Header, HTTPException

    # Async: a sync dependency would take a worker-pool thread on every call.
    async def require_token(
        authorization: Optional[str] = Header(default=None),
    ) -> None:
        where = f"the client token in {instance_path()}"
        if not authorization:
            raise HTTPException(
                status_code=401,
                detail=(
                    "Missing client token. Send the header "
                    f"'Authorization: {AUTH_SCHEME} <token>' using {where}. "
                    "If the daemon was restarted the token rotated — re-attach with "
                    "`gaia daemon status`."
                ),
                headers={"WWW-Authenticate": AUTH_SCHEME},
            )
        scheme, _, credential = authorization.partition(" ")
        if scheme.lower() != AUTH_SCHEME.lower() or not credential:
            raise HTTPException(
                status_code=401,
                detail=(
                    f"Malformed Authorization header. Expected "
                    f"'{AUTH_SCHEME} <token>' using {where}."
                ),
                headers={"WWW-Authenticate": AUTH_SCHEME},
            )
        if not secrets.compare_digest(credential, token):
            raise HTTPException(
                status_code=401,
                detail=(
                    "Invalid client token. The token must match "
                    f"{where}. If the daemon restarted, re-read it via "
                    "`gaia daemon status`, or run `gaia daemon restart`."
                ),
                headers={"WWW-Authenticate": AUTH_SCHEME},
            )

    return require_token


def create_app(
    *,
    token: str,
    port: int,
    pid: int,
    started_at: float,
    on_startup: Optional[Callable[[], None]] = None,
    on_shutdown: Optional[Callable[[], None]] = None,
    registry=None,
    forwarder=None,
    broker=None,
    custody_auth=None,
    custody_store=None,
    keychain_auth=None,
    clock=None,
    lemonade=None,
    lemonade_owner=None,
    lemonade_clients=None,
    relay_turns=None,
):
    """Build the FastAPI app bound to this daemon's identity.

    *token*, *port*, *pid*, *started_at* are captured in the closure so the status
    payload and the auth check need no shared global state. *on_startup* /
    *on_shutdown* run inside the app lifespan — the daemon registers instance.json
    on startup (once the port is bound) and deregisters on shutdown. *registry*
    (a :class:`gaia.daemon.sidecars.registry.SidecarRegistry`) mounts the
    ``/daemon/v1/agents`` control plane and the ``/v1/<agent>/*`` streaming
    relay (#2150); ``None`` leaves both unmounted. *forwarder* (a
    :class:`gaia.daemon.forward.ConnectionForwarder`) additionally mounts the
    ``/daemon/v1/agents/{id}/connections`` OAuth forward-out plane (#2154); it
    requires *registry* (it resolves the target sidecar from it). *broker* (a
    :class:`gaia.daemon.broker.ModelSlotBroker`) mounts the ``/host/v1/models/*``
    lease route (#2151 / V2-11); ``None`` leaves it unmounted.

    *custody_auth* + *custody_store* mount the ``/host/v1/*`` custody reverse
    contract (#2153): the secret→agent-id resolver and the SQLite backing. Both
    must be provided together; either ``None`` leaves the custody API unmounted
    (so a skeleton/test daemon can run without it). The custody API is guarded by
    its OWN per-spawn secrets (bound at mint), NOT the client ``token`` — it is a
    separate surface with its own MAJOR (§0.31), so it is not behind
    ``require_token``.

    *lemonade* (a :class:`gaia.llm.lemonade_supervisor.LemonadeSupervisor`) mounts
    ``/daemon/v1/lemonade/*``, through which a front-end asks the daemon to start
    the local model server. The daemon owns that process — no front-end spawns
    one — so this router is the only way in. ``None`` leaves it unmounted.

    *clock* (a :class:`gaia.daemon.scheduler.clock.DaemonClock`) additively
    reports its running state, last poll time, and pending/failed job counts
    on ``GET /daemon/v1/status`` (#2379); ``None`` (the default) leaves the
    response exactly as it was before the clock existed.

    *lemonade_owner* (a :class:`gaia.daemon.lemonade.EmbeddedLemonadeOwner`)
    mounts ``POST /daemon/v1/lemonade/ensure``, which starts GAIA's embedded
    Lemonade Server if it is stopped and returns where it listens.

    *lemonade_clients* (a :class:`gaia.daemon.lemonade_clients.LemonadeClients`,
    given with *lemonade_owner*) mounts ``/daemon/v1/lemonade/clients``, where
    front ends register while they use GAIA's Lemonade and release on exit.

    *relay_turns* (a :class:`gaia.daemon.relay.RelayTurns`) counts the relay's
    open streams; pass the one *lemonade_clients* reads. One is made when
    *registry* is given without it.
    """
    import anyio
    from fastapi import Depends, FastAPI, HTTPException

    @asynccontextmanager
    async def lifespan(_app):
        # A client quitting mid-connection is not an error here.
        quiet_client_hangups(asyncio.get_running_loop())
        # A client resetting a queued connection must not close the listener.
        keep_listening_after_client_resets(asyncio.get_running_loop())
        if on_startup is not None:
            on_startup()
        try:
            yield
        finally:
            if on_shutdown is not None:
                on_shutdown()

    app = FastAPI(
        title="GAIA Daemon",
        version=DAEMON_API_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    require_token = build_require_token(token)
    if registry is not None and relay_turns is None:
        from gaia.daemon.relay import RelayTurns

        relay_turns = RelayTurns()

    # Clients read a status that misses their probe as a hung daemon, so it
    # never queues for the worker pool that sync routes and lease waits share.
    status_limiters = []

    @app.get(f"{API_PREFIX}/status")
    async def status(_: None = Depends(require_token)) -> dict:
        now = time.time()
        payload = {
            "service": SERVICE_ID,
            "api_version": DAEMON_API_VERSION,
            "pid": pid,
            "port": port,
            "host": "127.0.0.1",
            "started_at": started_at,
            "uptime_seconds": max(0.0, now - started_at),
        }
        # Thin clients wait on the relay; they need its budget, not their own shell's.
        try:
            budget = agent_read_timeout()
            # null is "no limit": JSON has no infinity.
            payload["agent_read_timeout_s"] = None if math.isinf(budget) else budget
        except ValueError as exc:
            payload["agent_read_timeout_error"] = str(exc)
        if relay_turns is not None:
            # An update's restart waits while a relayed turn is still open.
            payload["relayed_turns"] = relay_turns.count
        # A restart would lose a sign-in the person is in the middle of.
        skill_setup = sys.modules.get("gaia.skills.setup")
        payload["skill_setup"] = skill_setup.runs.busy() if skill_setup else None
        if clock is not None:
            if not status_limiters:  # created on the event loop, lazily
                status_limiters.append(anyio.CapacityLimiter(4))
            counts = await anyio.to_thread.run_sync(
                clock.job_counts, limiter=status_limiters[0]
            )
            payload["clock"] = {
                "running": clock.running,
                "last_poll_at": clock.last_poll_at,
                "pending_jobs": counts["pending"],
                "failed_jobs": counts["failed"],
            }
        return payload

    @app.post(f"{API_PREFIX}/shutdown")
    def shutdown(_: None = Depends(require_token)) -> dict:
        # uvicorn polls should_exit in its serving loop; setting it triggers a
        # graceful drain + shutdown. The server object is attached in server.run().
        server = getattr(app.state, "server", None)
        if server is None:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Daemon shutdown is unavailable: no server handle attached. "
                    "Stop it with `gaia daemon stop` (which will terminate the pid), "
                    "or inspect `gaia daemon logs`."
                ),
            )
        server.should_exit = True
        return {"service": SERVICE_ID, "status": "stopping", "pid": pid}

    if lemonade is not None:
        # The model server's control plane. Mounted whenever a supervisor was
        # given, which server.run() always does — the ``None`` case exists so a
        # skeleton/test daemon can run without owning a model server.
        from gaia.daemon.lemonade_routes import build_lemonade_router

        app.include_router(build_lemonade_router(token, lemonade))

    if lemonade_owner is not None:
        from gaia.daemon.lemonade import (
            LEMONADE_RETRY_AFTER_SECONDS,
            LemonadeNotManaged,
        )
        from gaia.llm.lemonade_embedded import (
            EmbeddedLemonadeError,
            EmbeddedLemonadeNotAnswering,
        )

        @app.post(f"{API_PREFIX}/lemonade/ensure")
        def ensure_lemonade(_: None = Depends(require_token)) -> dict:
            from gaia.config import GaiaConfigError
            from gaia.llm.lemonade_choice import LemonadeChoiceError

            try:
                return lemonade_owner.ensure().to_dict()
            except (LemonadeNotManaged, LemonadeChoiceError, GaiaConfigError) as e:
                raise HTTPException(status_code=409, detail=str(e)) from e
            except EmbeddedLemonadeNotAnswering as e:
                # Retry-After marks it transient: the caller may wait and ask again.
                raise HTTPException(
                    status_code=503,
                    detail=str(e),
                    headers={"Retry-After": str(LEMONADE_RETRY_AFTER_SECONDS)},
                ) from e
            except EmbeddedLemonadeError as e:
                raise HTTPException(status_code=503, detail=str(e)) from e

        @app.post(f"{API_PREFIX}/lemonade/reconfigure")
        def reconfigure_lemonade(_: None = Depends(require_token)) -> dict:
            """Apply a changed ``lemonade_mode`` without restarting the daemon."""
            from gaia.config import GaiaConfigError
            from gaia.llm.lemonade_choice import LemonadeChoiceError

            try:
                return lemonade_owner.reconfigure()
            except (LemonadeChoiceError, GaiaConfigError) as e:
                raise HTTPException(status_code=409, detail=str(e)) from e
            except EmbeddedLemonadeError as e:
                raise HTTPException(status_code=503, detail=str(e)) from e

        @app.get(f"{API_PREFIX}/lemonade/target")
        def lemonade_target(_: None = Depends(require_token)) -> dict:
            """Which Lemonade GAIA uses, with the key for the user's own server.

            The Go TUI cannot read the Python credential store, and it talks to
            Lemonade directly, so it gets the key here over the same
            token-guarded loopback it uses for everything else. Only a key the
            user saved for their own server is returned; GAIA's own server's key
            is in a file the TUI already reads.
            """
            from gaia.config import GaiaConfigError
            from gaia.llm.lemonade_choice import (
                LemonadeChoiceError,
                describe,
                external_api_key,
            )

            try:
                target = describe()
                key = (
                    external_api_key(target["base_url"])
                    if target["source"] == "config"
                    else None
                )
            except (LemonadeChoiceError, GaiaConfigError) as e:
                raise HTTPException(status_code=409, detail=str(e)) from e
            return {**target, "api_key": key}

        if lemonade_clients is not None:
            from gaia.daemon.lemonade_routes import build_clients_router

            app.include_router(
                build_clients_router(token, lemonade_clients, lemonade_owner)
            )

    # The Go TUI cannot reach the Python credential store, and the two keyring
    # libraries do not interoperate, so it persists a gateway token through
    # here instead of losing it on every Lemonade restart.
    from gaia.daemon.gateway_routes import build_gateway_router

    app.include_router(build_gateway_router(token))
    # Same reason, for the key the /provider panel sets (Fireworks or AMD).
    from gaia.daemon.provider_key_routes import build_provider_key_router

    app.include_router(build_provider_key_router(token))
    # The TUI's GPU memory step; the Agent UI serves the same under /api/gpu-memory.
    from gaia.daemon.gpu_memory_routes import build_gpu_memory_router

    app.include_router(build_gpu_memory_router(token))
    # The TUI's model setup; the Agent UI serves the same under /api/setup.
    from gaia.daemon.setup_routes import build_setup_router

    app.include_router(build_setup_router(token))
    # The TUI's /skills add; the Agent UI serves the same under /api/skills.
    from gaia.daemon.skill_routes import build_skill_router

    app.include_router(build_skill_router(token))

    if registry is not None:
        from gaia.daemon.relay import build_relay_router
        from gaia.daemon.sidecars.routes import build_agents_router

        app.include_router(build_agents_router(token, registry))
        # A switch must see a terminal's answer that is streaming through the relay.
        registry.relayed_turns = relay_turns.count_for
        # Data plane (#2150): ANY /v1/<agent>/* relays to the agent's sidecar
        # behind the SAME client-token guard as the control plane above.
        app.include_router(build_relay_router(token, registry, relay_turns))

        if forwarder is not None:
            # OAuth forward-out plane (#2154): forwards granted connector access
            # tokens OUT to the sidecar's /v1/connections intake.
            from gaia.daemon.connections_routes import build_connections_router

            app.include_router(build_connections_router(token, registry, forwarder))

    if broker is not None:
        # Callback plane (#2151): the model-slot broker's lease route. Auth is
        # the daemon client token (host-side) OR a sidecar launch token (via the
        # registry) — a different contract from the client plane above.
        from gaia.daemon.broker_routes import build_broker_router

        app.include_router(build_broker_router(token, registry, broker))

    if custody_auth is not None and custody_store is not None:
        from gaia.daemon.custody.routes import (
            build_custody_router,
            install_custody_exception_handler,
        )

        install_custody_exception_handler(app)
        app.include_router(build_custody_router(custody_auth, custody_store))
        if keychain_auth is not None:
            from gaia.daemon.custody.keychain_routes import build_keychain_router

            app.include_router(build_keychain_router(keychain_auth))
    elif custody_auth is not None or custody_store is not None:
        raise ValueError(
            "create_app requires custody_auth AND custody_store together to "
            "mount /host/v1; got only one. Pass both, or neither."
        )

    return app
