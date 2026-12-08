# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""FastAPI server for GAIA Agent UI.

Provides REST API endpoints for the chat desktop application:
- System status and health
- Session management (CRUD)
- Chat with streaming (SSE)
- Document library management

Endpoint implementations are split into router modules under
``gaia.ui.routers``.  This file is responsible for:
- FastAPI app creation and middleware configuration
- Lifespan (startup/shutdown) management
- Router registration
- Static file serving for the React SPA frontend
- Backward-compatible re-exports of helper functions used by tests
"""

import asyncio
import logging
import os
import shutil  # noqa: F401  # pylint: disable=unused-import
import sys
import threading
import traceback
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.convertors import PathConvertor, register_url_convertor

from gaia.agents.install_hints import agent_wheel_failed_message
from gaia.client_hangups import quiet_client_hangups
from gaia.config import GaiaConfigError, UnsafeGaiaHomeError
from gaia.home import current_account_id
from gaia.listener_guard import keep_listening_after_client_resets
from gaia.ports import AGENT_UI_PORT
from gaia.security import AllowedPathsEnvError, env_allowed_paths

from . import api_token

# ── Backward-compatible re-exports ──────────────────────────────────────────
# Tests use @patch("gaia.ui.server._get_chat_response") etc., so we must
# expose these names at module level.  The canonical implementations live
# in ``_chat_helpers`` (shared by both server.py and the router modules).
# pylint: disable=unused-import
from ._chat_helpers import _attach_chat_stream  # noqa: F401
from ._chat_helpers import _get_chat_response  # noqa: F401
from ._chat_helpers import _index_document  # noqa: F401
from ._chat_helpers import _stream_chat_response  # noqa: F401
from ._chat_helpers import (
    WORKING_DIR_ENV,
    WorkingDirEnvError,
    _ui_cloud_provider,
    env_working_dir,
    writing_tool_registry,
)

# pylint: enable=unused-import
from .account_session import AccountLockMiddleware, AccountSession
from .agent_loop import agent_loop
from .csp import content_security_policy
from .database import ChatDatabase
from .devices.access import DeviceAccess
from .document_copies import move_library_files_out_of_shared_folder
from .document_monitor import DocumentMonitor
from .memory_settings import memory_enabled
from .restart_recovery import (
    INTERRUPTED_INDEXING_ERROR,
    recover_interrupted_work,
    sweep_interrupted_work,
)
from .routers import accounts as accounts_router_mod
from .routers import agent_programs as agent_programs_router_mod
from .routers import agents as agents_router_mod
from .routers import artifacts as artifacts_router_mod
from .routers import automations as automations_router_mod
from .routers import changes as changes_router_mod
from .routers import chat as chat_router_mod
from .routers import connectors as connectors_router_mod
from .routers import devices as devices_router_mod
from .routers import documents as documents_router_mod
from .routers import environment as environment_router_mod
from .routers import files as files_router_mod
from .routers import goals as goals_router_mod
from .routers import gpu_memory as gpu_memory_router_mod
from .routers import harness as harness_router_mod
from .routers import hub as hub_router_mod
from .routers import images as images_router_mod
from .routers import lemonade as lemonade_router_mod
from .routers import logs as logs_router_mod
from .routers import mcp as mcp_router_mod
from .routers import memory as memory_router_mod
from .routers import messaging as messaging_router_mod
from .routers import onboarding as onboarding_router_mod
from .routers import providers as providers_router_mod
from .routers import resources as resources_router_mod
from .routers import retention as retention_router_mod
from .routers import run_modes as run_modes_router_mod
from .routers import schedules as schedules_router_mod
from .routers import sessions as sessions_router_mod
from .routers import setup as setup_router_mod
from .routers import skills as skills_router_mod
from .routers import speech as speech_router_mod
from .routers import spending as spending_router_mod
from .routers import system as system_router_mod
from .routers import tunnel as tunnel_router_mod
from .routers import usage as usage_router_mod
from .routers import whats_new as whats_new_router_mod
from .security import (
    TUNNEL_COOKIE_NAME,
    ApiTokenMiddleware,
    UIRequestGuardMiddleware,
    cors_origins,
    require_local_pc,
    via_tunnel,
)
from .tunnel import TunnelManager, redact_tunnel_token_in_access_log
from .utils import UploadStaticFiles
from .utils import sanitize_static_path as _sanitize_static_path
from .utils import uploads_dir

logger = logging.getLogger(__name__)

# Default port for agent UI server
DEFAULT_PORT = AGENT_UI_PORT


class _SpaPathConvertor(PathConvertor):
    """A path that is never ``/api`` or under it.

    Keeps the SPA catch-all off unknown API paths, so they get a JSON 404
    (or a 405 for a real path with the wrong method) instead of index.html.
    """

    regex = r"(?!api(?:/|$)).*"


register_url_convertor("spa_path", _SpaPathConvertor())


class Utf8JsonMiddleware:
    """Declare ``charset=utf-8`` on every ``application/json`` response.

    Without it, clients that apply HTTP's Latin-1 default (Windows PowerShell
    5.1's ``Invoke-RestMethod``) show a stored "—" as "â€”".
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_charset(message):
            if message["type"] == "http.response.start":
                message = {
                    **message,
                    "headers": [
                        (
                            (name, b"application/json; charset=utf-8")
                            if name.lower() == b"content-type"
                            and value.strip().lower() == b"application/json"
                            else (name, value)
                        )
                        for name, value in message.get("headers", [])
                    ],
                }
            await send(message)

        await self.app(scope, receive, send_with_charset)


def start_model_server_owner() -> threading.Thread:
    """Bring up GAIA's daemon, which starts and supervises the model server.

    What the CLI does for its front-ends; a library ``create_app`` must not, so
    only the runners that serve the UI call this. Off the main thread so the
    page loads while the daemon starts. Registers the UI as an app, so closing
    it unloads GAIA's models when no other GAIA client is using them.
    """
    from gaia.llm.lemonade_service import ensure_daemon_owns_lemonade

    thread = threading.Thread(
        target=ensure_daemon_owns_lemonade,
        kwargs={"kind": "app", "name": "agent-ui"},
        name="gaia-daemon-start",
        daemon=True,
    )
    thread.start()
    return thread


def lemonade_is_remote() -> bool:
    """Whether the chosen Lemonade is on another machine, which no daemon here owns."""
    from urllib.parse import urlparse

    from gaia.llm.lemonade_client import configured_lemonade_url
    from gaia.llm.lemonade_supervisor import _is_loopback

    base_url = configured_lemonade_url()
    return bool(base_url) and not _is_loopback(urlparse(base_url).hostname or "")


_SCHEDULED_AGENT = "gaia"
_SCHEDULED_MAX_STEPS = 5


def _flagship_missing_message(registry) -> str:
    """Why a scheduled run found no GAIA agent, and the one fix that works."""
    reason = registry.get_load_error(_SCHEDULED_AGENT) if registry else None
    return (
        "The GAIA agent is not installed, so the scheduled task could not run"
        + (f" (it failed to load: {reason})" if reason else "")
        + ". Open Settings > Setup and press Run setup again, then re-run the "
        "scheduled task."
    )


def _run_scheduled_prompt(
    db: ChatDatabase,
    prompt: str,
    cancel_event: Optional[threading.Event] = None,
    console=None,
) -> str:
    """Run one scheduled prompt through a fresh GAIA agent; returns the answer.

    Uses the same agent a chat would: the daemon sidecar when the flagship is
    installed as one (a desktop install), else the in-process package.

    Setting *cancel_event* stops the agent at its next step; *console*
    (an ``SSEOutputHandler`` in background mode) reports whether a tool is
    running, and cancelling it ends a streaming model reply or relayed run.
    """
    from gaia.ui._chat_helpers import (
        _agent_type_unknown,
        _should_relay_to_sidecar,
        get_agent_registry,
    )

    registry = get_agent_registry()
    if registry is None:
        raise RuntimeError(
            "Scheduled run started before the Agent UI finished discovering "
            "agents; it will run again at its next time. If this repeats, "
            "check the server log for agent registry errors."
        )
    if _agent_type_unknown(_SCHEDULED_AGENT, registry):
        raise RuntimeError(_flagship_missing_message(registry))
    if _should_relay_to_sidecar(_SCHEDULED_AGENT, registry):
        return _relay_scheduled_prompt(db, prompt, cancel_event, console)

    try:
        from gaiapy.agent import GaiaAgent, GaiaAgentConfig
    except ModuleNotFoundError as e:
        if (e.name or "").partition(".")[0] != "gaiapy":
            raise RuntimeError(_scheduled_import_error(e)) from e
        raise RuntimeError(_flagship_missing_message(registry)) from e
    except ImportError as e:
        raise RuntimeError(_scheduled_import_error(e)) from e

    # Nobody is watching a scheduled run, so confirmation-gated tools
    # (shell, file writes) are denied here — same posture as an
    # autonomous background tick (#2210).
    config = GaiaAgentConfig(
        model_id=_scheduled_model(db),
        max_steps=_SCHEDULED_MAX_STEPS,
        silent_mode=True,
        debug=False,
        memory_incognito=not memory_enabled(db),
    )
    with writing_tool_registry():
        agent = GaiaAgent(config)
    agent._incognito_reason = "memory_off"
    agent._cancel_event = cancel_event
    if console is not None:
        agent.console = console
    try:
        result = agent.process_query(prompt)
    finally:
        from gaia.agents.base.memory import drain_memory_extraction

        # Save the run's memories now: a queued save would keep the agent alive.
        drain_memory_extraction(agent)
        try:
            agent.close()
        except Exception as exc:  # noqa: BLE001 — logged; the run's own result stands
            logger.warning("Scheduled run: closing its agent failed: %s", exc)
    if isinstance(result, dict):
        val = result.get("result")
        answer = val if val is not None else result.get("answer", "")
        if result.get("model_failed"):
            raise RuntimeError(str(answer or "The GAIA agent's run failed."))
        return answer
    return str(result) if result else ""


def _scheduled_model(db: ChatDatabase) -> Optional[str]:
    """The model a new chat would run: the user's pick, else the agent default."""
    return (db.get_setting("custom_model") or "").strip() or None


def _scheduled_import_error(error: ImportError) -> str:
    return agent_wheel_failed_message(
        "The GAIA agent is not installed",
        "gaia-agent-gaia",
        error,
        next_step="Then re-run the scheduled task.",
    )


def _relay_scheduled_prompt(
    db: ChatDatabase,
    prompt: str,
    cancel_event: Optional[threading.Event],
    console,
) -> str:
    """Relay one scheduled prompt to the flagship's daemon sidecar.

    The chat relay, run fresh each time (no history, no sidecar session) as
    the in-process run is. Its events are read back off *console*: the answer
    is returned, and an error the relay reported is raised.
    """
    from gaia.ui._chat_helpers import _memory_mode, relay_one_prompt
    from gaia.ui.sse_handler import SSEOutputHandler

    handler = console if console is not None else SSEOutputHandler(background_mode=True)
    if not handler.background_mode:
        raise ValueError(
            "A scheduled run needs a background-mode console: nobody is there "
            "to answer its tool prompts."
        )
    if (
        cancel_event is not None and cancel_event.is_set()
    ) or handler.cancelled.is_set():
        raise RuntimeError("Scheduled run was stopped before it started.")

    answer = relay_one_prompt(
        handler,
        prompt,
        agent_type=_SCHEDULED_AGENT,
        model_id=_scheduled_model(db),
        memory=_memory_mode({}, db),
        max_steps=_SCHEDULED_MAX_STEPS,
    )
    if handler.cancelled.is_set():
        raise RuntimeError("Scheduled run was stopped before it finished.")
    if answer is None:
        raise RuntimeError(
            "The GAIA agent ended the scheduled run without an answer. Check "
            "the agent log under ~/.gaia/logs/ and re-run the scheduled task."
        )
    return answer


class _ScheduledRuns:
    """Runs scheduled prompts one at a time, in line with chat turns.

    A run waits in the turn queue (it builds and drives an agent on the same
    model) and gets *timeout* seconds once it reaches the model. On timeout
    its agent is told to stop, a model reply in progress included, and the
    run keeps its place on the model while a model call may still run: chats
    wait in line meanwhile and see that they are waiting. A run stuck in a
    tool frees the model; told to stop, it calls the model no more.
    """

    def __init__(self, db: ChatDatabase, timeout: float):
        self._db = db
        self._timeout = timeout

    async def run(self, prompt: str) -> str:
        from gaia.ui.agent_threads import run_in_own_thread, wait_until_off_the_model
        from gaia.ui.sse_handler import SSEOutputHandler
        from gaia.ui.turn_queue import turn_queue

        await turn_queue.acquire(f"schedule:{uuid.uuid4()}")
        try:
            cancel = threading.Event()
            # Background mode: nobody can approve, so a gated step ends the run.
            console = SSEOutputHandler(background_mode=True)
            worker = run_in_own_thread(
                lambda: _run_scheduled_prompt(
                    self._db, prompt, cancel_event=cancel, console=console
                ),
                name="gaia-scheduled-run",
            )
            done, _ = await asyncio.wait({worker}, timeout=self._timeout)
            if done:
                return worker.result()
            cancel.set()
            console.cancelled.set()
            # A relayed run parks in a socket read; this wakes it.
            console.close_active_relay_response()
            if not await wait_until_off_the_model(
                worker, console, what="Scheduled run"
            ):
                logger.error(
                    "Scheduled run is still running after its %gs timeout; "
                    "freeing the model while its thread winds down",
                    self._timeout,
                )
            limit = (
                f"{self._timeout / 60:g} minutes"
                if self._timeout >= 120
                else f"{self._timeout:g} seconds"
            )
            raise asyncio.TimeoutError(
                f"This scheduled task took longer than {limit} and was stopped. "
                "Try a shorter or simpler task, or run it again."
            )
        finally:
            turn_queue.release()


# ── Application Factory ────────────────────────────────────────────────────


def _tripwire_sweep() -> None:
    try:
        from gaia.connectors.api import tripwire_check

        tripwire_check()
        logger.info("connections: tripwire sweep complete")
    except Exception as e:  # pylint: disable=broad-except
        logger.warning(
            "connections: tripwire sweep failed (%s). /api/connections "
            "endpoints may surface stale-credential errors at first call instead.",
            e,
            exc_info=True,
        )


def _start_account_backend(app: FastAPI, account_id: str) -> None:
    """Record this backend as *account_id*'s, follow its owner, and finish
    guests' own deletes if this is the administrator."""
    import signal

    from gaia.accounts import backends as account_backends
    from gaia.accounts import registry as account_registry
    from gaia.accounts import service as account_service

    account_backends.register(account_id, app.state.port)
    # A backend another one started stops with the app that owns it.
    account_backends.watch_owner(lambda: signal.raise_signal(signal.SIGINT))
    doc = account_registry.load()
    if doc is not None and doc.pending_removals() and doc.get(account_id).is_admin:
        threading.Thread(
            target=account_service.finish_pending_removals,
            args=(account_id,),
            name="account-removals",
            daemon=True,
        ).start()


def create_app(
    db_path: str = None, webui_dist: str = None, port: int = DEFAULT_PORT
) -> FastAPI:
    """Create and configure the FastAPI application.

    Args:
        db_path: Path to SQLite database. None for default, ":memory:" for testing.
        webui_dist: Path to the pre-built frontend dist directory. When None,
            falls back to the default location relative to this package.
        port: Port the server listens on; the mobile-access tunnel forwards to it.

    Returns:
        Configured FastAPI application.
    """
    # A bad GAIA_ALLOWED_PATHS or GAIA_WORKING_DIR stops startup, not the first chat.
    env_allowed_paths()
    env_working_dir()

    # Initialize database early so lifespan can access it
    db = ChatDatabase(db_path)
    # What a crashed or closed server left mid-way, before anything new starts.
    recover_interrupted_work(db)
    # Chats must not reach each other's documents through the folder they share.
    move_library_files_out_of_shared_folder(db)

    # Background indexing: track running tasks by document ID
    # so we can report status and cancel them.
    indexing_tasks: dict = {}  # doc_id -> asyncio.Task

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Manage startup/shutdown lifecycle for background services."""
        # Eval provider opt-in (GAIA_EVAL_AGENT_PROVIDER): validate at startup
        # so a bad value fails in seconds, not minutes into an eval run.
        from gaia.ui._chat_helpers import _eval_provider_kwargs
        from gaia.ui.dispatch import DispatchQueue

        # A client quitting mid-connection is not an error here.
        quiet_client_hangups(asyncio.get_running_loop())
        # A client resetting a queued connection must not close the listener.
        keep_listening_after_client_resets(asyncio.get_running_loop())
        account_id = app.state.account_session.account_id
        if account_id is not None:
            _start_account_backend(app, account_id)
        _eval_provider_kwargs()
        try:
            harness_router_mod.settle(free_models=False)
        except (GaiaConfigError, ValueError) as e:
            # Settings › Features reports the same error where it can be fixed.
            logger.error("Could not apply Settings › Features at startup: %s", e)

        # ── Boot-time initialization via DispatchQueue ──────────────────
        # Replaces the previous fire-and-forget asyncio.create_task() calls
        # with a tracked dispatch queue so the frontend can report progress.

        queue = DispatchQueue(max_workers=4)
        app.state.dispatch_queue = queue
        from gaia.ui import dispatch as dispatch_mod

        dispatch_mod.BOOT_QUEUE = queue

        # ── Model-slot broker (#2248) ───────────────────────────────────
        # The daemon exports the broker URL into its own environment, so only
        # the sidecars it spawns inherit it. This backend is host-side and not
        # daemon-spawned, so it must discover the daemon itself — otherwise its
        # model loads bypass the broker and race-evict sidecar models. Attaching
        # happens lazily at the first load, so a daemon that starts after this
        # backend is still picked up.
        from gaia.daemon.broker_client import enable_broker_discovery

        enable_broker_discovery()

        # These chats talk to their agents directly, so the daemon cannot see
        # them; an update's daemon restart has to wait for them.
        from gaia.daemon.client import add_local_work, remove_local_work
        from gaia.ui._chat_helpers import active_turns_in_flight

        add_local_work(active_turns_in_flight)

        # ── Agent Registry ──────────────────────────────────────────────
        from gaia.agents.registry import AgentRegistry
        from gaia.hub.installer import register_installed_sidecars
        from gaia.ui._chat_helpers import set_agent_registry

        registry = AgentRegistry()
        registry.discover()
        # Surface any hub-installed daemon-sidecar agent (e.g. email) that
        # discover() can't see (no agent.py) so the connectors grant flow and
        # /api/agents work on a fresh install without a restart (#2408).
        register_installed_sidecars(registry)
        app.state.agent_registry = registry
        set_agent_registry(registry)
        agent_ids = [r.id for r in registry.list()]
        logger.info(
            "server: Agent registry initialized with %d agents: %s",
            len(agent_ids),
            agent_ids,
        )

        def _check_lemonade():
            """Pre-warm LemonadeManager — check reachability only."""
            from gaia.llm.lemonade_manager import LemonadeManager
            from gaia.ui.routers.system import _default_model_name

            LemonadeManager.ensure_ready(
                quiet=True,
                min_context_size=0,  # Only check reachability — don't trigger model reloads
                # The selected model, so a cloud pick never seeds a local one.
                model=db.get_setting("custom_model") or _default_model_name(),
                # Seeding here would download the model before setup runs.
                preload=False,
            )

        def _import_modules():
            """Pre-import heavy pure-library modules so first-message imports are cached.

            ChatAgent/RAGSDK/MCPClientManager are intentionally excluded: their
            import trees pull in gaia.apps.* modules that instantiate AgentSDK
            at module level, which calls LemonadeManager.ensure_ready() and can
            trigger a model switch.
            """
            import numpy  # noqa: F401  # pylint: disable=unused-import

        def _load_model():
            """Pre-load the expected LLM model so the first prompt skips model loading.

            Uses the same model_load_lock as _maybe_load_expected_model() to
            prevent double loads if a chat request arrives during preload.
            """
            import httpx

            from gaia.llm.lemonade_client import (
                lemonade_auth_headers,
                resolve_ctx_size,
                resolve_lemonade_api_key,
                resolve_lemonade_base_url,
            )
            from gaia.llm.lemonade_manager import LemonadeManager
            from gaia.ui._chat_helpers import model_load_lock, note_model_loaded
            from gaia.ui.warmup import preload_skip_reason

            base_url = LemonadeManager.get_base_url() or resolve_lemonade_base_url()
            _auth = lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url))

            low_memory = preload_skip_reason()
            if low_memory:
                logger.info("Model preload skipped: %s", low_memory)
                return

            # The TUI may have picked another model since this app last ran.
            from gaia.ui.routers.providers import restore_last_model

            try:
                restore_last_model(db, load=False)
            except Exception as exc:  # noqa: BLE001 - the model list reports it
                # /api/providers/active runs the restore again and shows why.
                logger.warning(
                    "Could not restore the last model before the preload: %s", exc
                )

            # Check if a chat model is already loaded.
            # Let exceptions propagate so the DispatchQueue marks the job as
            # FAILED (not DONE) — the frontend will show "degraded" state.
            resp = httpx.get(f"{base_url}/health", timeout=5.0, headers=_auth)
            if resp.status_code == 200:
                all_models = resp.json().get("all_models_loaded", [])
                if any(m.get("type") in ("llm", "vlm") for m in all_models):
                    return  # Already loaded — nothing to do

            from gaia.daemon.broker_client import model_lease
            from gaia.llm.lemonade_client import LemonadeClient
            from gaia.ui.routers.system import _default_model_name

            model_id = db.get_setting("custom_model") or _default_model_name()
            # Before the lease: waiting on a sidecar's local load for a cloud
            # model held the whole UI at "starting" for nothing.
            if _ui_cloud_provider(model_id):
                return

            # model_load_lock guards other threads in THIS process; the broker
            # lease guards other processes sharing Lemonade's single slot
            # (#2248). Both are needed, and the lease spans the re-check so a
            # sidecar cannot load between our "nothing resident" verdict and our
            # load. Lease first, then the lock — same order as the chat
            # pre-flight, so this background preload can never hold the lock
            # across a cross-process wait and starve an interactive turn.
            with model_lease(model_id, priority="background"), model_load_lock:
                # Double-check after acquiring the lock: another thread may have
                # loaded the model while we were waiting.
                try:
                    resp2 = httpx.get(f"{base_url}/health", timeout=5.0, headers=_auth)
                    if resp2.status_code == 200:
                        all_models2 = resp2.json().get("all_models_loaded", [])
                        if any(m.get("type") in ("llm", "vlm") for m in all_models2):
                            return
                except (httpx.HTTPError, ValueError) as exc:
                    # The load below reports its own failure if Lemonade is down.
                    logger.warning(
                        "Model preload: re-check of loaded models failed (%s); "
                        "loading %s anyway",
                        exc,
                        model_id,
                    )

                client = LemonadeClient(verbose=False)
                # A boot preload must never start a multi-GB download the
                # user did not ask for (setup may be about to pick a cloud model).
                if not client.get_model_info(model_id)["downloaded"]:
                    logger.info(
                        "Model preload: %s is not downloaded; skipping the boot "
                        "preload (setup or the first chat downloads it)",
                        model_id,
                    )
                    return
                client.load_model(
                    model_id, ctx_size=resolve_ctx_size(model_id), prompt=False
                )
                note_model_loaded(model_id)

        # Dispatch startup tasks.  Jobs A and B run in parallel; Job C
        # waits for A (needs Lemonade reachable) before loading the model.
        # A visible job's `step` needs banner.boot.<step> in every UI locale.
        lemonade_id = queue.dispatch(
            "Checking LLM server", _check_lemonade, visible=True, step="check_server"
        )
        queue.dispatch(
            "Loading ML libraries",
            _import_modules,
            visible=True,
            step="load_libraries",
        )
        model_job = queue.dispatch(
            "Loading AI model",
            _load_model,
            visible=True,
            depends_on=lemonade_id,
            step="load_model",
        )
        from gaia.ui import warmup
        from gaia.ui.dispatch import JobStatus

        warmup.configure(db)

        def _prime_first_prompt():
            # A failed model load already explains a slow first turn.
            if queue.get_job(model_job).status == JobStatus.DONE:
                warmup.request_warm_up("startup")

        # Not visible: priming the prompt must never hold the composer.
        queue.dispatch(
            "Priming the first prompt", _prime_first_prompt, depends_on=model_job
        )
        # A connected Discord bridge set to autostart comes back with the app.
        queue.dispatch("Starting Discord", messaging_router_mod.autostart_discord)

        # Start autonomous agent loop
        await agent_loop.start(db=db, app_state=app.state)
        logger.info("AgentLoop started")

        # ── Task scheduler (user-defined recurring tasks) ────────────────
        # Salvaged from #517. Scheduled tasks are explicit user automations
        # (cron analogy), so they run standalone rather than through the
        # GoalStore approval workflow — but they share AgentLoop's tunnel
        # gate (no background runs while a public tunnel is active).
        from gaia.ui.scheduler import Scheduler

        _sched_timeout = float(os.environ.get("GAIA_SCHEDULE_TIMEOUT", "300"))
        scheduled_runs = _ScheduledRuns(db, _sched_timeout)

        async def _schedule_executor(prompt: str) -> str:
            """Execute a scheduled prompt through a fresh GAIA (flagship) agent.

            Constructs the agent inline rather than via the chat router's
            session cache: `_get_cached_agent` is a lookup keyed to live
            interactive sessions (SSE/doc plumbing); background runs are
            fresh-context by design.
            """
            tunnel = getattr(app.state, "tunnel", None)
            allow_tunnel = os.environ.get(
                "GAIA_AUTONOMOUS_ALLOW_TUNNEL", ""
            ).lower() in ("1", "true", "yes")
            if tunnel and tunnel.active and not allow_tunnel:
                raise RuntimeError(
                    "Scheduled run suspended: public tunnel is active. "
                    "Stop the tunnel or set GAIA_AUTONOMOUS_ALLOW_TUNNEL=1."
                )

            return await scheduled_runs.run(prompt)

        scheduler = Scheduler(db=db, executor=_schedule_executor)
        app.state.scheduler = scheduler
        await scheduler.start()
        logger.info("Task scheduler started (timeout=%ss)", _sched_timeout)

        # Start document file monitor for auto re-indexing
        monitor = DocumentMonitor(
            db=db,
            index_fn=_index_document,
            interval=30.0,
            active_tasks=indexing_tasks,
        )
        app.state.document_monitor = monitor
        await monitor.start()
        logger.info("Document file monitor started (30s polling interval)")
        recovery_sweep = asyncio.create_task(sweep_interrupted_work(db))
        retention_sweep = asyncio.create_task(
            retention_router_mod.sweep_forever(app, db)
        )

        # ── Connector activation watcher (issue #1226) ──────────────────
        # CLI/SDK activation writes land in the activations ledger from a
        # separate process; poll it and emit connector.activation.changed so
        # an open Settings tab reflects them live without a manual refresh.
        from gaia.connectors.activation_watcher import start_watcher

        start_watcher()
        logger.info("Connector activation watcher started")

        # ── Connections (issue #915) ────────────────────────────────────
        # Off the startup path: each keychain read can wait on a macOS prompt.
        # Daemon, so a prompt left open never holds up shutdown.
        threading.Thread(
            target=_tripwire_sweep, name="connections-tripwire", daemon=True
        ).start()

        # ── Connectors live-reload (issue #1004) ────────────────────────
        # Wire the McpServerHandler.reload_callback so a Settings →
        # Connectors enable/disable/configure/disconnect from the UI
        # broadcasts a reload to every cached chat-session agent's
        # per-instance MCPClientManager. Without this, toggling an MCP
        # only takes effect after GAIA restart.
        try:
            from gaia.connectors.handler import _HANDLER_REGISTRY
            from gaia.ui._chat_helpers import reload_all_session_agents_mcp

            mcp_handler = _HANDLER_REGISTRY.get("mcp_server")
            if mcp_handler is not None:
                mcp_handler.set_reload_callback(reload_all_session_agents_mcp)
                logger.info(
                    "connectors: McpServerHandler reload_callback wired to "
                    "reload_all_session_agents_mcp"
                )
            else:
                logger.warning(
                    "connectors: McpServerHandler not registered; live "
                    "reload of toggled connectors will be deferred until "
                    "GAIA restart"
                )
        except Exception as e:  # noqa: BLE001 — defense in depth
            logger.warning(
                "connectors: failed to wire McpServerHandler reload_callback "
                "(%s); live reload of toggled connectors will be deferred "
                "until GAIA restart",
                e,
            )

        # The listener for paired devices, if the PC left it on.
        await app.state.devices.resume()

        yield

        # Shutdown
        await app.state.devices.shutdown()
        if account_id is not None:
            from gaia.accounts import backends as account_backends

            account_backends.unregister(account_id)
        remove_local_work(active_turns_in_flight)
        # ngrok is its own process: left running, it keeps the public URL open.
        await tunnel.stop()
        logger.info("Mobile access tunnel stopped")
        await scheduler.shutdown()
        logger.info("Task scheduler stopped")
        await agent_loop.stop()
        logger.info("AgentLoop stopped")
        await queue.shutdown()
        if dispatch_mod.BOOT_QUEUE is queue:
            dispatch_mod.BOOT_QUEUE = None
        await monitor.stop()
        logger.info("Document file monitor stopped")
        from gaia.connectors.activation_watcher import stop_watcher

        await stop_watcher()
        logger.info("Connector activation watcher stopped")
        recovery_sweep.cancel()
        retention_sweep.cancel()
        # Indexing writes to the database, so it ends before the database closes.
        pending = dict(indexing_tasks)
        for task in pending.values():
            task.cancel()
        await asyncio.gather(*pending.values(), return_exceptions=True)
        # Closing GAIA isn't the user's Cancel: keep the interrupted reason and Retry.
        for doc_id in pending:
            db.update_document_status(
                doc_id, "failed", last_error=INTERRUPTED_INDEXING_ERROR
            )
        db.close()
        logger.info("Database connection closed")
        memory_router_mod.close_store()
        logger.info("Memory store connection closed")
        goals_router_mod.close_store()
        logger.info("Goal store connection closed")
        # No email-sidecar shutdown here (#2142): the GAIA daemon owns the
        # sidecar lifecycle — closing the UI deliberately leaves it running;
        # `gaia daemon stop` reaps it.

    app = FastAPI(
        title="GAIA Agent UI API",
        description="Privacy-first local chat application API",
        version="0.1.0",
        lifespan=lifespan,
    )

    # CORS - this server's own origin, plus GAIA_UI_ALLOWED_ORIGINS.
    #
    # No tunnel origin is listed: the mobile flow serves the SPA *from*
    # the tunnel, so those requests are same-origin and CORS never
    # applies. A wildcard over a shared self-service namespace
    # (*.ngrok-free.app, *.use.devtunnels.ms) would hand every tenant of
    # those namespaces an approved preflight -- including for the
    # X-Gaia-UI header the CSRF guard depends on. Other local ports are
    # left out too: any project's dev server may be listening there.
    # A locked account answers only its lock screen. Innermost, so the token
    # check and the guard refuse first, and CORS still answers its 423.
    app.add_middleware(AccountLockMiddleware)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins(DEFAULT_PORT),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Every /api and /v1 caller presents the API token (or, over mobile
    # access, the tunnel token). Outside CORS so a refusal carries no CORS
    # headers.
    app.add_middleware(ApiTokenMiddleware)

    # Host / Origin / X-Gaia-UI guard. Outside the token check, so a
    # rebinding or cross-site request is refused before anything else.
    app.add_middleware(UIRequestGuardMiddleware)

    # Outermost, so the guard's and the token check's own rejections get the
    # charset too. It only rewrites a header, so the guard still runs first.
    app.add_middleware(Utf8JsonMiddleware)

    # Store shared state on app.state so routers can access via Depends
    app.state.db = db
    app.state.port = port
    app.state.account_session = AccountSession(current_account_id())
    app.state.ui_api_token = api_token.load_or_create_token()
    app.state.launch_codes = api_token.LaunchCodes()
    app.state.indexing_tasks = indexing_tasks
    app.state.max_indexed_files = int(os.environ.get("GAIA_MAX_INDEXED_FILES", "0"))

    # Initialize tunnel manager for mobile access
    tunnel = TunnelManager(port=port)
    app.state.tunnel = tunnel
    # Paired devices on the home network; touches no file until it is used.
    app.state.devices = DeviceAccess(app)

    redact_tunnel_token_in_access_log()

    # Per-session locks prevent the same session from having multiple
    # concurrent requests, which would corrupt conversation state.
    app.state.session_locks: dict = {}  # session_id -> asyncio.Lock
    # Serialises document saves with Undo of the same chat. Separate from
    # session_locks so an autosave need not wait for the whole reply.
    app.state.document_locks: dict = {}  # session_id -> asyncio.Lock
    app.state.upload_locks: dict = {}  # resolved filepath -> asyncio.Lock

    # ── Global Exception Handler ────────────────────────────────────────
    # Prevent stack traces from leaking to external users (CodeQL
    # py/stack-trace-exposure).  Log the full traceback server-side
    # for debugging, but return only a generic error message.
    from gaia.ui._chat_helpers import DocumentsFolderError

    @app.exception_handler(DocumentsFolderError)
    async def _documents_folder_error_handler(
        request: Request, exc: DocumentsFolderError
    ):
        # Its message is the fix; "Internal server error" would hide it.
        logger.error("%s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(status_code=500, content={"detail": str(exc)})

    from gaia.accounts.restrictions import AdminOnlyError, RestrictedError

    @app.exception_handler(RestrictedError)
    async def _restricted_handler(_request: Request, exc: RestrictedError):
        # A guest's option the administrator turned off: say so, by name.
        return JSONResponse(
            status_code=403,
            content={
                "detail": {
                    "code": exc.code,
                    "restriction": exc.restriction,
                    "message": str(exc),
                }
            },
        )

    @app.exception_handler(AdminOnlyError)
    async def _admin_only_handler(_request: Request, exc: AdminOnlyError):
        return JSONResponse(
            status_code=403,
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    @app.exception_handler(Exception)
    async def _global_exception_handler(request: Request, exc: Exception):
        logger.error(
            "Unhandled exception on %s %s: %s\n%s",
            request.method,
            request.url.path,
            exc,
            traceback.format_exc(),
        )
        # Served outside every middleware, so it names its own charset.
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
            media_type="application/json; charset=utf-8",
        )

    # ── Include Routers ──────────────────────────────────────────────────
    app.include_router(system_router_mod.router)
    app.include_router(accounts_router_mod.router)
    app.include_router(agent_programs_router_mod.router)
    app.include_router(onboarding_router_mod.router)
    app.include_router(setup_router_mod.router)
    app.include_router(gpu_memory_router_mod.router)
    app.include_router(harness_router_mod.router)
    app.include_router(whats_new_router_mod.router)
    app.include_router(resources_router_mod.router)
    app.include_router(lemonade_router_mod.router)
    app.include_router(logs_router_mod.router)
    app.include_router(providers_router_mod.router)
    app.include_router(run_modes_router_mod.router)
    app.include_router(speech_router_mod.router)
    app.include_router(spending_router_mod.router)
    app.include_router(usage_router_mod.router)
    app.include_router(skills_router_mod.router)
    app.include_router(hub_router_mod.router)
    app.include_router(images_router_mod.router)
    app.include_router(agents_router_mod.router)
    app.include_router(sessions_router_mod.router)
    app.include_router(retention_router_mod.router)
    app.include_router(chat_router_mod.router)
    app.include_router(changes_router_mod.router)
    app.include_router(artifacts_router_mod.router)
    app.include_router(environment_router_mod.router)
    app.include_router(documents_router_mod.router)
    app.include_router(files_router_mod.router)
    app.include_router(tunnel_router_mod.router)
    app.include_router(devices_router_mod.router)
    app.include_router(goals_router_mod.router)
    app.include_router(memory_router_mod.router)
    app.include_router(schedules_router_mod.router)
    app.include_router(mcp_router_mod.router)
    app.include_router(messaging_router_mod.router)
    app.include_router(automations_router_mod.router)
    # Issue #915 — OAuth connections (Settings page + agent grants).
    app.include_router(connectors_router_mod.router)
    # Issue #1292 — forwarded pre-authenticated connections (/v1/connections).
    app.include_router(connectors_router_mod.forwarded_router)

    # ── Serve Uploaded Files ─────────────────────────────────────────────
    # Mount the uploads directory so uploaded files can be served by URL.
    _uploads_dir = uploads_dir()
    _uploads_dir.mkdir(parents=True, exist_ok=True)
    app.mount(
        "/api/files/uploads",
        UploadStaticFiles(directory=str(_uploads_dir)),
        name="uploaded-files",
    )

    # ── Serve Frontend Static Files ──────────────────────────────────────
    # Look for built frontend assets in the webui dist directory.
    # The dist path is resolved per-request so a build that completes after
    # startup is served immediately on the next refresh without restarting
    # the server (issue #1088).
    _default_dist = Path(__file__).resolve().parent.parent / "apps" / "webui" / "dist"
    _webui_dist = Path(webui_dist) if webui_dist else _default_dist

    # Warn at startup when the dist dir is absent so that users can diagnose
    # a wheel install without frontend assets. The warning is advisory only --
    # the per-request handler will serve the fallback page until a build appears.
    if not (_webui_dist / "index.html").is_file():
        try:
            _resolved_for_log = _webui_dist.resolve()
        except OSError:
            _resolved_for_log = _webui_dist
        logger.warning(
            "No frontend build found at %s (resolved from gaia.apps.webui). "
            "If you installed via pip, the wheel may have shipped without "
            "dist/ — diagnose with: "
            "python -c 'import gaia.apps.webui as m; "
            "from pathlib import Path; "
            'print(Path(m.__file__).parent / "dist")\'. '
            "If you installed from source, run 'npm ci && npm run build' "
            "in src/gaia/apps/webui/.",
            _resolved_for_log,
        )
    else:
        logger.info("Serving frontend from %s", _webui_dist)

    from fastapi.responses import FileResponse

    # Prevent browsers and tunnel proxies from caching index.html so
    # that rebuilt assets (with new content hashes) are always picked up.
    # ``Referrer-Policy: no-referrer`` ensures that even if a token
    # transiently appears in the URL (the QR-code landing path), it is
    # never leaked to outbound requests via the ``Referer`` header.
    _NO_CACHE = {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Pragma": "no-cache",
        "Expires": "0",
        "Referrer-Policy": "no-referrer",
    }

    _FALLBACK_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GAIA Agent UI &mdash; Backend API</title>
<style>
  :root { color-scheme: light dark; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
                 Helvetica, Arial, sans-serif;
    max-width: 640px;
    margin: 4rem auto;
    padding: 0 1.5rem;
    line-height: 1.55;
    color: #1f2328;
    background: #ffffff;
  }
  @media (prefers-color-scheme: dark) {
    body { color: #e6edf3; background: #0d1117; }
    a { color: #58a6ff; }
    code { background: #161b22; }
  }
  h1 { font-size: 1.5rem; margin-bottom: 0.5rem; }
  p  { margin: 0.75rem 0; }
  ul { padding-left: 1.25rem; }
  li { margin: 0.25rem 0; }
  code {
    background: #f3f4f6;
    padding: 0.1rem 0.35rem;
    border-radius: 4px;
    font-size: 0.95em;
  }
  .muted { color: #656d76; font-size: 0.9rem; margin-top: 2rem; }
</style>
</head>
<body>
  <h1>This is the GAIA backend API</h1>
  <p>
    To use the GAIA interface, open the GAIA desktop app
    (download at
    <a href="https://github.com/amd/gaia/releases">github.com/amd/gaia/releases</a>).
    For browser-mode setup and troubleshooting, see
    <a href="https://amd-gaia.ai/docs/guides/agent-ui">amd-gaia.ai/docs/guides/agent-ui</a>.
  </p>
  <ul>
    <li><a href="/docs">API documentation</a> (<code>/docs</code>)</li>
    <li><a href="/api/health">Health endpoint</a> (<code>/api/health</code>)</li>
  </ul>
  <p class="muted">
    GAIA Agent UI backend is running, but no frontend build was found.
  </p>
</body>
</html>
"""

    def _maybe_bootstrap_tunnel_cookie(request: Request):
        """Validate ``?token=<uuid>`` and return a token-stripping redirect.

        When a mobile browser first opens the QR-code URL
        ``https://<tunnel>/?token=<uuid>``, we validate the token against
        the active tunnel and:

        1. Set a ``HttpOnly``, ``SameSite=Strict``, ``Secure`` cookie so
           the SPA's subsequent same-origin ``fetch('/api/...')`` calls
           authenticate automatically -- no frontend token-plumbing.
        2. Redirect (303) to the same path with ``token`` stripped so the
           token doesn't linger in the address bar, browser history, or
           outbound ``Referer`` headers.

        ``SameSite=Strict`` is the cookie-side defence against CSRF on
        state-changing endpoints reached via the cookie path -- modern
        browsers refuse to attach the cookie on any cross-site request.

        Returns the redirect response if a cookie was bootstrapped, or
        ``None`` if no token was present / valid (caller serves the
        requested file normally).
        """
        tunnel_mgr = getattr(request.app.state, "tunnel", None)
        qs_token = request.query_params.get("token")
        if not (
            tunnel_mgr is not None
            and tunnel_mgr.active
            and qs_token
            and tunnel_mgr.validate_token(qs_token)
        ):
            return None

        # ngrok terminates TLS and forwards plain HTTP, so direct
        # request.url.scheme is often "http".  Trust X-Forwarded-Proto
        # when present so the Secure flag is set on real tunnel requests.
        fwd_proto = request.headers.get("x-forwarded-proto", "").lower()
        is_https = request.url.scheme == "https" or fwd_proto == "https"

        # Build the redirect target: same path, all query params except
        # ``token``. Preserves friendly params like ``?session=...``.
        stripped_qs = urlencode(
            [(k, v) for k, v in request.query_params.multi_items() if k != "token"]
        )
        target = request.url.path + (f"?{stripped_qs}" if stripped_qs else "")

        redirect = RedirectResponse(url=target, status_code=303)
        redirect.set_cookie(
            key=TUNNEL_COOKIE_NAME,
            value=qs_token,
            httponly=True,
            secure=is_https,
            samesite="strict",
            path="/",
        )
        logger.info(
            "Tunnel auth: bootstrapped cookie for client %s (secure=%s, target=%s)",
            request.client.host if request.client else "unknown",
            is_https,
            request.url.path,
        )
        return redirect

    def _maybe_redeem_launch_code(request: Request):
        """Sign a browser in from a ``?launch=<code>`` link.

        A valid single-use code sets the API-token cookie and 303-redirects to
        the same URL without the code. ``SameSite=Strict`` keeps a cross-site
        page from riding the cookie; ``HttpOnly`` keeps page scripts from
        reading it.
        """
        code = request.query_params.get(api_token.LAUNCH_PARAM)
        if not code or via_tunnel(request):
            return None
        if not request.app.state.launch_codes.redeem(code):
            logger.warning("Ignoring an expired or already used launch link")
            return None
        rest = urlencode(
            [
                (k, v)
                for k, v in request.query_params.multi_items()
                if k != api_token.LAUNCH_PARAM
            ]
        )
        redirect = RedirectResponse(
            url=request.url.path + (f"?{rest}" if rest else ""), status_code=303
        )
        redirect.set_cookie(
            key=api_token.COOKIE_NAME,
            value=request.app.state.ui_api_token,
            max_age=api_token.COOKIE_MAX_AGE,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return redirect

    @app.post("/api/auth/launch-code", dependencies=[Depends(require_local_pc)])
    async def mint_launch_code(request: Request):
        """A single-use link that signs a browser in to this Agent UI.

        Callers already hold the token (the route is gated like every other),
        so this only lets a launcher open a browser without putting the token
        itself in the URL. Never over mobile access, which must not become
        the install's token.
        """
        codes = request.app.state.launch_codes
        return {
            "path": f"/?{api_token.LAUNCH_PARAM}={codes.mint()}",
            "expires_in": int(codes.ttl_s),
        }

    @app.get("/{full_path:spa_path}")
    async def serve_spa(request: Request, full_path: str):
        """Serve the React SPA for all non-API routes.

        Resolves the dist directory on every request so a build that
        completes after startup is picked up immediately without a
        process restart (issue #1088).
        """
        resolved_dist = _webui_dist.resolve()
        index_html = resolved_dist / "index.html"

        if not index_html.is_file():
            # Frontend build not present yet -- serve the actionable fallback.
            return HTMLResponse(
                content=_FALLBACK_HTML,
                status_code=200,
                headers={
                    "Content-Security-Policy": content_security_policy(_FALLBACK_HTML)
                },
            )

        # 1. Token bootstrap path: only fires for the index-html case
        #    (token always lands on ``/`` from the QR code). On any
        #    static asset path we ignore the token entirely so the
        #    cookie can't be planted via ``GET /favicon.png?token=...``.
        #
        # 2. Static asset path: use the shared ``sanitize_static_path``
        #    utility -- it explicitly returns ``None`` for traversal
        #    attempts, so CodeQL can trace the validation through to
        #    the ``FileResponse`` call.
        sanitized = _sanitize_static_path(resolved_dist, full_path)

        if sanitized is not None and sanitized.is_file():
            # Static asset (JS, CSS, image) -- never bootstrap a cookie
            # off this path; only the SPA index does that.
            return FileResponse(str(sanitized))

        # A missing file under /assets/ is a real 404 -- don't mask a broken
        # hashed chunk with index.html, or the browser parses the HTML as JS
        # (``Uncaught SyntaxError: Unexpected token '<'``). SPA fallback is for
        # route paths only.
        if full_path.startswith("assets/"):
            return HTMLResponse(content="Not Found", status_code=404)

        # SPA fallback: serve index.html. A valid launch code or tunnel
        # ?token= sets its cookie and 303-redirects without it in the URL.
        redirect = _maybe_redeem_launch_code(request) or _maybe_bootstrap_tunnel_cookie(
            request
        )
        if redirect is not None:
            return redirect
        return FileResponse(
            str(index_html),
            headers={
                **_NO_CACHE,
                "Content-Security-Policy": content_security_policy(
                    index_html.read_text(encoding="utf-8")
                ),
            },
        )

    return app


# ── Standalone runner ───────────────────────────────────────────────────────


def launch_url(app: FastAPI, host: str, port: int) -> str:
    """A single-use link that opens this Agent UI signed in.

    Only for a terminal: a launcher that pipes stdout into a log file mints
    its own code through ``POST /api/auth/launch-code`` instead.
    """
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    code = app.state.launch_codes.mint()
    return f"http://{host}:{port}/?{api_token.LAUNCH_PARAM}={code}"


def main():
    """Run the Agent UI server."""
    import argparse

    from gaia.logger import configure
    from gaia.tls import use_os_trust_store

    configure()
    use_os_trust_store()

    import uvicorn

    parser = argparse.ArgumentParser(description="GAIA Agent UI Server")
    parser.add_argument("--host", default="localhost", help="Host (default: localhost)")
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"Port (default: {DEFAULT_PORT})"
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument(
        "--ui-dist",
        default=None,
        help="Path to pre-built Agent UI frontend dist directory",
    )
    parser.add_argument(
        "--working-dir",
        default=None,
        help=(
            f"Folder a new chat works in (sets {WORKING_DIR_ENV}; default: the "
            "folder the server is started in)"
        ),
    )
    parser.add_argument(
        "--account",
        default=None,
        help="The account (name or id) this backend serves; default: the "
        "account opened last",
    )
    args = parser.parse_args()
    if args.working_dir:
        os.environ[WORKING_DIR_ENV] = args.working_dir
    from gaia.accounts.migrate import MigrationError
    from gaia.accounts.process import pin_process_account
    from gaia.accounts.registry import AccountsError

    try:
        # Before anything opens a file: the first launch moves today's data
        # into the first account.
        pin_process_account(args.account, migrate=True)
    except (MigrationError, AccountsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(64) from exc

    log_level = "debug" if args.debug else "info"
    print(f"Starting GAIA Agent UI server on http://{args.host}:{args.port}")
    try:
        server_app = create_app(webui_dist=args.ui_dist, port=args.port)
        if sys.stdout.isatty():
            print(
                f"   Open (link works once): "
                f"{launch_url(server_app, args.host, args.port)}",
                flush=True,
            )
    except (
        UnsafeGaiaHomeError,
        AllowedPathsEnvError,
        WorkingDirEnvError,
        api_token.UITokenError,
    ) as exc:
        # A bad GAIA_HOME, GAIA_ALLOWED_PATHS, GAIA_WORKING_DIR or token file is
        # the user's to fix, so print the remedy rather than a traceback. 64 is
        # EX_USAGE, as gaia uninstall uses.
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(64) from exc
    if not lemonade_is_remote():
        start_model_server_owner()
    uvicorn.run(
        server_app,
        host=args.host,
        port=args.port,
        log_level=log_level,
        access_log=args.debug,  # Only show HTTP access logs in debug mode
        # SECURITY: do NOT trust ``X-Forwarded-For`` / ``X-Forwarded-Proto``
        # to rewrite ``request.client.host``. ngrok forwards from the
        # local agent (127.0.0.1), so uvicorn's default of trusting
        # forwarded headers from 127.0.0.1 would let a remote attacker
        # send ``X-Forwarded-For: 127.0.0.1`` through the tunnel and
        # impersonate the Electron app. ``require_local_pc`` separately
        # refuses any request carrying ``X-Forwarded-*`` headers.
        proxy_headers=False,
        forwarded_allow_ips="",
    )


if __name__ == "__main__":
    # When run via `python -m gaia.ui.server`, the module is __main__ not
    # gaia.ui.server.  Register it under its canonical name so that
    # sys.modules["gaia.ui.server"] lookups (used by router modules for
    # test-patchable function resolution) succeed.
    sys.modules.setdefault("gaia.ui.server", sys.modules[__name__])
    main()
