# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""AgentLoop — background autonomous agent execution for GAIA Agent UI.

The AgentLoop runs as an asyncio background task inside the FastAPI server.
It wakes on event triggers (user message, scheduled wake, idle tick) and
runs the ChatAgent against pending approved goals in GoalStore.

State machine:
    PAUSED     → (agent_mode != "manual" AND initialized) → IDLE
    IDLE       → (trigger fires + approved goals exist)   → RUNNING
    RUNNING    → (set_loop_state("idle"))                 → IDLE
    RUNNING    → (set_loop_state("scheduled", N))         → SCHEDULED
    RUNNING    → (set_loop_state("paused"))               → PAUSED
    SCHEDULED  → (timer fires)                            → RUNNING
    PAUSED     → (agent_mode changed to non-manual)       → IDLE

Design notes:
- Event-driven: triggers are enqueued; no unconditional polling.
- Startup gate: no ticks until ~/.gaia/chat/initialized exists.
- Tunnel gate: no background ticks when ngrok tunnel is active.
- Rate limiting: hourly call count + per-tick step budget.
- Ticks run in their own "Background goals" chat, never a user's (so never a private one).
"""

import asyncio
import functools
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from gaia.agents.install_hints import agent_import_error_message
from gaia.llm.hybrid import is_hybrid_model
from gaia.ui import spending
from gaia.ui.agent_threads import run_in_own_thread, wait_until_off_the_model
from gaia.ui.run_manager import run_manager
from gaia.ui.session_environment import apply_environment, held_internet_off
from gaia.ui.session_environment import load as load_environment
from gaia.ui.turn_queue import turn_queue

logger = logging.getLogger(__name__)

# ── Configuration constants ─────────────────────────────────────────────────

# Seconds between idle ticks (when no goals are pending this is a no-op check)
_TICK_INTERVAL = int(os.environ.get("GAIA_AGENT_TICK_INTERVAL", "60"))

# Maximum autonomous LLM calls per hour
_HOURLY_LIMIT = int(os.environ.get("GAIA_AGENT_HOURLY_LIMIT", "30"))

# Timeout (seconds) for a single autonomous tick execution
_TICK_TIMEOUT = int(os.environ.get("GAIA_AGENT_TICK_TIMEOUT", "300"))

# How long a user-message followup waits for the triggering turn to release the model
_FOLLOWUP_GRACE_SECONDS = 10.0

# Runs that end with a goal neither done nor failed before it is marked failed,
# and the wait after the first such run (doubled after each one after it).
GOAL_MAX_TRIES = 3
GOAL_FIRST_RETRY_SECONDS = 300
# Runs in a row that end asking to check back later before the goal is marked
# stalled. They aren't tries, so without this only the hourly cap stopped them.
GOAL_MAX_CHECK_BACKS = 10
# How much of a run's answer a goal keeps as its reason.
_GOAL_NOTE_CHARS = 300

# The background chat goal ticks run in, listed with the other background runs.
GOALS_SESSION_TITLE = "Background goals"
GOALS_SESSION_SETTING = "agent_loop_session_id"

# Default agent mode. "autonomous" (observe → infer goals → execute, spec
# docs/spec/autonomous-agent-mode.md §6.7) is not implemented yet (#2005), so
# the honest default is "goal_driven" — which is exactly what the loop does.
DEFAULT_AGENT_MODE = "goal_driven"


def resolve_agent_mode(db) -> str:
    """Return the stored agent mode: "manual" or "goal_driven".

    A legacy "autonomous" value is rewritten when the database opens
    (``ChatDatabase._migrate_legacy_agent_mode``).
    """
    return db.get_setting("agent_mode") or DEFAULT_AGENT_MODE


# ── Data classes ─────────────────────────────────────────────────────────────


@dataclass
class AgentTrigger:
    """A reason to wake the agent loop."""

    source: (
        str  # "user_message_followup" | "idle_tick" | "scheduled_wake" | "continuation"
    )
    session_id: Optional[str] = None
    meta: Dict[str, Any] = field(default_factory=dict)


@dataclass
class LoopDirective:
    """Outcome of a single agent tick; tells the loop what to do next."""

    directive: str  # "idle" | "continue" | "scheduled" | "waiting_input" | "paused"
    wake_in_seconds: int = 0
    reason: str = ""


# ── AgentLoop ────────────────────────────────────────────────────────────────


class AgentLoop:
    """Background autonomous agent loop.

    Instantiated once per process.  ``start()`` is called during FastAPI
    lifespan startup; ``stop()`` during shutdown, after which a new server in
    the same process can start it again.
    """

    def __init__(self):
        self._trigger_queue: asyncio.Queue = asyncio.Queue()
        self._loop_task: Optional[asyncio.Task] = None
        self._tick_task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._db = None
        self._app_state = None
        # Rate limiting
        self._hour_start: float = time.time()
        self._calls_this_hour: int = 0
        # A timed-out tick's agent thread that ignored the stop, per session.
        self._lingering_ticks: Dict[str, asyncio.Future] = {}
        # Track in-flight tick (prevents overlapping runs)
        self._running_lock: Optional[asyncio.Lock] = None
        # Goal id -> the cooperative stop handles for the tick working on it.
        # A user can cancel a goal or begin a foreground turn while it runs.
        self._active_goal_ticks: Dict[
            str, tuple[threading.Event, Any, threading.Event]
        ] = {}
        self._active_goal_ticks_lock = threading.Lock()
        # Why the last tick could not read the goal store; None once it opens.
        self.goal_store_error: Optional[str] = None
        # The goal store file is damaged, so only a new goal list fixes it.
        self.goal_store_damaged = False

    # ── Lifecycle ────────────────────────────────────────────────────────────

    async def start(self, db, app_state) -> None:
        """Launch the loop.  Safe to call multiple times (idempotent)."""
        if self._loop_task is not None and not self._loop_task.done():
            return  # already running

        self._db = db
        self._app_state = app_state
        # A queue belongs to the first event loop that waits on it, and each
        # server run has its own.
        self._trigger_queue = asyncio.Queue()
        self._stop_event = asyncio.Event()
        self._running_lock = asyncio.Lock()
        self._loop_task = asyncio.create_task(self._loop(), name="agent-loop")
        self._tick_task = asyncio.create_task(self._tick_loop(), name="agent-tick")
        logger.info("AgentLoop started (tick_interval=%ds)", _TICK_INTERVAL)

    async def stop(self) -> None:
        """Gracefully stop the loop."""
        if self._stop_event:
            self._stop_event.set()
        for task in (self._loop_task, self._tick_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    logger.warning("Agent loop task failed during shutdown: %s", exc)
        logger.info("AgentLoop stopped")

    # ── Public API (called from routers/chat) ────────────────────────────────

    def notify_user_message(self, session_id: str) -> None:
        """Enqueue a followup trigger after the user sends a message.

        The loop will check for approved goals and continue working if any
        exist — without the user needing to send another message.
        """
        try:
            self._trigger_queue.put_nowait(
                AgentTrigger("user_message_followup", session_id)
            )
        except asyncio.QueueFull as exc:
            logger.error("Agent trigger queue unexpectedly full: %s", exc)

    def cancel_goal(self, goal_id: str) -> bool:
        """Tell the in-flight background tick for *goal_id* to stop.

        The GoalStore records cancellation separately; this only reaches the
        live agent so a cancelled goal stops holding the shared model slot. A
        tick can work on several goals; stopping one pauses the shared tick and
        leaves its other goals queued for the next run.
        """
        with self._active_goal_ticks_lock:
            active = self._active_goal_ticks.get(goal_id)
        if active is None:
            return False
        self._stop_active_tick(active)
        return True

    def yield_to_user(self) -> bool:
        """Stop a background tick so a newly submitted foreground turn can run."""
        with self._active_goal_ticks_lock:
            active_ticks = list(self._active_goal_ticks.values())
        seen = set()
        for active in active_ticks:
            if id(active) in seen:
                continue
            seen.add(id(active))
            self._stop_active_tick(active)
        return bool(active_ticks)

    @staticmethod
    def _stop_active_tick(
        active: tuple[threading.Event, Any, threading.Event],
    ) -> None:
        cancel_event, handler, stopped_for_foreground = active
        stopped_for_foreground.set()
        cancel_event.set()
        handler.cancelled.set()
        # A relayed run can be blocked in a socket read, so wake it as Stop does.
        handler.close_active_relay_response()

    # ── Internal: trigger consumer ────────────────────────────────────────────

    async def _loop(self) -> None:
        """Main coroutine: drain trigger queue and process each trigger."""
        while not self._stop_event.is_set():
            try:
                trigger = await asyncio.wait_for(self._trigger_queue.get(), timeout=5.0)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            # Prevent overlapping tick runs
            if self._running_lock.locked():
                logger.debug(
                    "AgentLoop: skipping trigger %s — previous tick still running",
                    trigger.source,
                )
                continue

            try:
                await self._process_trigger(trigger)
            except Exception as exc:
                logger.error("AgentLoop tick error: %s", exc, exc_info=True)

    async def _tick_loop(self) -> None:
        """Periodic idle-tick generator."""
        while not self._stop_event.is_set():
            try:
                await asyncio.sleep(_TICK_INTERVAL)
            except asyncio.CancelledError:
                break
            if not self._stop_event.is_set():
                try:
                    self._trigger_queue.put_nowait(AgentTrigger("idle_tick", None))
                except asyncio.QueueFull as exc:
                    logger.error("Agent tick queue unexpectedly full: %s", exc)

    # ── Internal: trigger processing ─────────────────────────────────────────

    async def _process_trigger(self, trigger: AgentTrigger) -> None:
        """Process one trigger: run the agent, then follow the directive."""
        async with self._running_lock:
            while True:
                directive = await self._run_step(trigger)

                if directive.directive == "continue":
                    trigger = AgentTrigger("continuation", trigger.session_id)
                    # immediately re-run — no sleep
                    continue

                if directive.directive == "scheduled":
                    delay = max(30, directive.wake_in_seconds)
                    asyncio.create_task(self._schedule_wake(delay))

                # idle | scheduled | waiting_input | paused
                break

    async def _schedule_wake(self, delay_seconds: int) -> None:
        """Fire a scheduled_wake trigger after a delay."""
        await asyncio.sleep(delay_seconds)
        if not self._stop_event.is_set():
            self._trigger_queue.put_nowait(AgentTrigger("scheduled_wake", None))

    # ── Internal: single tick ─────────────────────────────────────────────────

    async def _run_step(self, trigger: AgentTrigger) -> LoopDirective:
        """Check gates, find session, run one agent tick.

        Returns a LoopDirective describing what the loop should do next.
        """
        # ── Startup gate ─────────────────────────────────────────────────
        from gaia.ui.setup_runner import is_initialized

        initialized = is_initialized()
        if not initialized:
            logger.debug("AgentLoop: startup gate — not yet initialized")
            return LoopDirective("idle")

        # ── Tunnel gate ──────────────────────────────────────────────────
        tunnel = getattr(self._app_state, "tunnel", None)
        allow_tunnel = os.environ.get("GAIA_AUTONOMOUS_ALLOW_TUNNEL", "").lower() in (
            "1",
            "true",
            "yes",
        )
        if tunnel and tunnel.active and not allow_tunnel:
            logger.debug("AgentLoop: tunnel gate — suspended while tunnel is active")
            return LoopDirective("idle")

        # ── Agent mode gate ───────────────────────────────────────────────
        agent_mode = resolve_agent_mode(self._db)
        if agent_mode == "manual":
            return LoopDirective("paused", reason="agent_mode=manual")

        # ── Hourly rate limit ────────────────────────────────────────────
        # Check before the session/goal lookups so a spent budget short-circuits;
        # the counter is only incremented once a tick reaches _execute_tick.
        now = time.time()
        if now - self._hour_start > 3600:
            self._hour_start = now
            self._calls_this_hour = 0
        if self._calls_this_hour >= _HOURLY_LIMIT:
            logger.warning(
                "AgentLoop: hourly rate limit reached (%d calls)", _HOURLY_LIMIT
            )
            return LoopDirective("idle", reason="hourly rate limit")

        # ── Goal check ───────────────────────────────────────────────────
        # goal_driven only executes existing approved goals. The planned
        # "autonomous" mode would run an observation cycle here instead of
        # idling (docs/spec/autonomous-agent-mode.md §6.7, #2005).
        goals = self._get_actionable_goals()
        if not goals:
            return LoopDirective("idle")

        # A private chat's turn never sets off autonomous work (spec §11).
        if trigger.session_id:
            source = self._db.get_session(trigger.session_id)
            if source is None or source.get("private"):
                return LoopDirective("idle")

        # ── Session selection ────────────────────────────────────────────
        # Goals run in their own background chat, never one the user is in:
        # a tick holds its chat's lock, and a long one would refuse their messages.
        session_id = self._goals_session_id()
        session = self._db.get_session(session_id)
        if session is None:
            return LoopDirective("idle")

        # ── Session gate ─────────────────────────────────────────────────
        # The tick drives the session's cached agent, so it takes the same
        # session lock + turn-queue slot a user turn does. Poll, never queue on
        # the lock: a queued waiter would stall the user's next message.
        session_lock = self._app_state.session_locks.setdefault(
            session_id, asyncio.Lock()
        )
        # A followup is enqueued while its own turn still holds the session.
        grace = (
            _FOLLOWUP_GRACE_SECONDS if trigger.source == "user_message_followup" else 0
        )
        deadline = time.monotonic() + grace
        while (
            session_lock.locked()
            or run_manager.is_running(session_id)
            or turn_queue.locked()
        ):
            if time.monotonic() >= deadline:
                logger.debug(
                    "AgentLoop: session %s busy — skipping tick", session_id[:8]
                )
                return LoopDirective("idle", reason="session busy")
            await asyncio.sleep(0.1)
        # No await between the busy check and these acquires, so neither blocks.
        await session_lock.acquire()
        await turn_queue.acquire(f"agent-loop:{session_id}")
        try:
            # Only a tick that reaches here spends hourly budget.
            self._calls_this_hour += 1
            return await self._execute_tick(session_id, session, goals)
        finally:
            turn_queue.release()
            stuck = self._lingering_ticks.pop(session_id, None)
            if stuck is not None and not stuck.done():
                # Its thread still drives the session's agent.
                stuck.add_done_callback(lambda _done: session_lock.release())
            else:
                session_lock.release()

    def _goals_session_id(self) -> str:
        """The background chat goal ticks run in, created on first use."""
        session_id = self._db.get_setting(GOALS_SESSION_SETTING)
        if session_id and self._db.get_session(session_id):
            return session_id
        session = self._db.create_session(title=GOALS_SESSION_TITLE, kind="scheduled")
        self._db.set_setting(GOALS_SESSION_SETTING, session["id"])
        return session["id"]

    @staticmethod
    def _fail_goals(goals: List[Any], error: str) -> None:
        """Mark *goals* failed with *error*, so the Goals page says why."""
        if not goals:
            return
        from gaia.agents.base.goal_store import GoalStore

        store = GoalStore()
        for goal in goals:
            note = f"The background run failed: {error}"
            if goal.progress_notes:
                note = f"{goal.progress_notes}\n{note}"
            store.update_goal_status(goal.id, "failed", progress_notes=note)

    @staticmethod
    def _note_goals(goals: List[Any], note: str) -> None:
        """Show *note* on *goals* without changing their status."""
        from gaia.agents.base.goal_store import GoalStore

        store = GoalStore()
        for goal in goals:
            if goal.progress_notes != note:
                store.update_goal_status(goal.id, goal.status, progress_notes=note)

    @staticmethod
    def _settle_goal(goal: Any, directive: Dict[str, Any], result: Any) -> None:
        """End *goal* as the run reported it, or count an unfinished run.

        An unfinished goal waits longer after each run and fails after
        ``GOAL_MAX_TRIES``, so one that can't be done stops being paid for.
        """
        from gaia.agents.base.goal_store import GoalStore

        answer = result.get("result") if isinstance(result, dict) else None
        note = (
            str(directive.get("reason") or "").strip()
            or str(answer or "").strip()
            or "The run ended without saying why."
        )[:_GOAL_NOTE_CHARS]
        outcome = directive.get("goal_outcome")
        store = GoalStore()
        if outcome == "done":
            store.end_goal(goal.id, "completed", note)
        elif outcome == "failed":
            store.end_goal(goal.id, "failed", note)
        elif directive.get("directive") == "scheduled":
            # Checking back later is progress, not a failed try, up to a point.
            store.defer_goal(
                goal.id,
                int(directive.get("wake_in_seconds") or 0),
                note,
                max_check_backs=GOAL_MAX_CHECK_BACKS,
            )
        else:
            store.record_unfinished_run(
                goal.id,
                note,
                max_tries=GOAL_MAX_TRIES,
                first_wait_s=GOAL_FIRST_RETRY_SECONDS,
            )

    def _get_actionable_goals(self) -> List[Any]:
        """Return approved, queued goals from GoalStore.

        Raises:
            RuntimeError: The goal store could not be read; the tick reports it.
        """
        from gaia.agents.base.goal_store import GoalStore, is_damaged_store_error
        from gaia.config import gaia_home

        try:
            goals = GoalStore().get_actionable_goals()[:5]
        except (sqlite3.Error, OSError) as exc:
            path = gaia_home() / "goals.db"
            self.goal_store_damaged = is_damaged_store_error(exc)
            if self.goal_store_damaged:
                self.goal_store_error = (
                    f"GAIA's goal list at {path} is damaged ({exc}), so approved "
                    "goals can't run. Start a new goal list on Memory > Goals; "
                    "the damaged file is kept beside it."
                )
            else:
                self.goal_store_error = (
                    f"Could not read approved goals from {path}: {exc}. Approved "
                    "goals will not run until it opens; close other GAIA windows "
                    "using it and restart GAIA."
                )
            raise RuntimeError(self.goal_store_error) from exc
        self.goal_store_error = None
        self.goal_store_damaged = False
        return goals

    # ── Tick execution ────────────────────────────────────────────────────────

    async def _execute_tick(
        self,
        session_id: str,
        session: dict,
        goals: List[Any],
    ) -> LoopDirective:
        """Run one autonomous agent tick in a thread pool executor.

        Builds a synthetic 'tick prompt' from pending goals, runs the
        ChatAgent in background mode, and returns the directive signalled
        by ``set_loop_state()``.
        """
        from gaia.ui.sse_handler import SSEOutputHandler

        sse_handler = SSEOutputHandler(background_mode=True)

        goal_lines = "\n".join(
            f"  [{g.priority.upper()}] {g.title}"
            + (f": {g.description}" if g.description else "")
            for g in goals[:3]
        )
        tick_prompt = (
            f"[Autonomous tick — {len(goals)} pending goal(s)]\n\n"
            f"Approved goals to work on:\n{goal_lines}\n\n"
            "Work on the first goal. Use your available tools to make progress. "
            "When you stop, call set_loop_state() to signal your status so the "
            "loop knows what to do next: goal_outcome='done' once that goal is "
            "achieved, or goal_outcome='failed' with the reason when it cannot "
            "be done. To check back on work still under way, use state "
            f"'scheduled'; after {GOAL_MAX_CHECK_BACKS} check-backs in a row the "
            "goal is marked stalled. Any other stop counts as one of "
            f"{GOAL_MAX_TRIES} tries, after which the goal fails."
        )

        result_holder: Dict[str, Any] = {"error": None, "stats": {}}
        # Set on timeout so the agent loop stops at its next step boundary.
        cancel_event = threading.Event()
        stopped_for_foreground = threading.Event()
        active_tick = (cancel_event, sse_handler, stopped_for_foreground)
        active_goal_ids = [goal.id for goal in goals if getattr(goal, "id", None)]
        with self._active_goal_ticks_lock:
            for goal_id in active_goal_ids:
                self._active_goal_ticks[goal_id] = active_tick
        db = self._db

        def _run_agent() -> None:
            fresh_agent = None  # built for this tick alone, so closed after it
            try:
                import gaia.ui._chat_helpers as _helpers

                # Reuse cached agent if available; build fresh if not.
                # We bypass the full _stream_chat_response pipeline to avoid
                # yielding SSE events (nothing is consuming them in background mode).
                # The SSEOutputHandler still captures events for the activity log.

                # Resolve type + model as the chat path does; a mismatched
                # lookup evicts the user's cached agent.
                agent_type = session.get("agent_type") or "chat"
                registry = _helpers._agent_registry
                flagship = registry.get("gaia") if registry is not None else None
                if (
                    flagship is not None and flagship.is_sidecar
                ) or _helpers._native_flagship_chosen():
                    # The agent runs as its own binary (packaged Python flagship or gaiacpp):
                    # the tick goes to it through the daemon, as scheduled prompts do.
                    # Its set_loop_state call reaches sse_handler through the relay.
                    model_id = db.get_setting("custom_model") or session.get("model")
                    if not _may_spend(model_id):
                        return
                    # The goal's chat sets what the agent may reach, as in process.
                    rag_paths, lib_paths = _helpers._resolve_rag_paths(
                        db, session.get("document_ids", [])
                    )
                    env = load_environment(db, session_id)
                    try:
                        answer = _helpers.relay_one_prompt(
                            sse_handler,
                            tick_prompt,
                            agent_type="gaia",
                            model_id=model_id,
                            memory=_helpers._memory_mode(session, db),
                            max_steps=None,
                            stats=result_holder["stats"],
                            allowed_paths=_helpers._with_attachments(
                                _helpers._compute_allowed_paths(rag_paths + lib_paths),
                                _helpers._chat_upload_paths(db, session_id, []),
                            ),
                            folders=env["folders"],
                            withheld=env["withheld"],
                            internet_off=env["internet_off"],
                            hold_internet_off=functools.partial(
                                held_internet_off, db, session_id
                            ),
                        )
                    finally:
                        result_holder["route"] = getattr(
                            sse_handler, "relayed_route", None
                        )
                    result_holder["result"] = {"result": answer or ""}
                    return
                model_id = session.get("model")
                custom_model = db.get_setting("custom_model")
                if custom_model:
                    model_id = custom_model
                elif registry:
                    model_id = registry.resolve_model(agent_type) or model_id
                model_id, device_ctx = _helpers._apply_device_model(
                    session, agent_type, model_id, custom_model, registry
                )
                if not _may_spend(model_id):
                    return

                cached_agent = _helpers._get_cached_agent(
                    session_id,
                    model_id,
                    agent_type,
                    session.get("document_ids", []),
                )
                if cached_agent is not None:
                    agent = cached_agent
                    # A prior streaming turn leaves its fired cancel event behind.
                    agent._cancel_event = None
                    agent.console = sse_handler
                    with _helpers.writing_tool_registry():
                        agent._register_tools()
                else:
                    # Run the heavier sync work inline (we're in a thread).
                    try:
                        from gaiapy.agent import GaiaAgent, GaiaAgentConfig
                    except ImportError as e:
                        raise RuntimeError(
                            agent_import_error_message(
                                e,
                                "The GAIA agent is not installed",
                                "gaia-agent-gaia",
                                next_step="Then restart the server.",
                            )
                        ) from e

                    rag_paths, lib_paths = _helpers._resolve_rag_paths(
                        db, session.get("document_ids", [])
                    )
                    allowed = _helpers._with_attachments(
                        _helpers._compute_allowed_paths(rag_paths + lib_paths),
                        _helpers._chat_upload_paths(db, session_id, []),
                    )
                    config = GaiaAgentConfig(
                        model_id=model_id,
                        streaming=False,
                        silent_mode=True,
                        debug=False,
                        device=session.get("device"),
                        min_context_size=device_ctx,
                        allowed_paths=allowed,
                        ui_session_id=session_id,
                        memory_incognito=_helpers._memory_off(session, db),
                        surface="agent_ui",
                        step_list=True,
                    )
                    with _helpers.writing_tool_registry():
                        agent = fresh_agent = GaiaAgent(config)
                    _helpers._register_agent_memory_ops(agent)
                    agent.console = sse_handler
                    # The tick's input is GAIA's own goal prompt, not the user's words;
                    # a queued extraction would also keep this throwaway agent alive.
                    agent._auto_extract_enabled = False

                _helpers._restore_model_history(agent, db, session_id, tick_prompt)

                # A private chat stays private; a tick must not switch memory on.
                _helpers._apply_memory_state(agent, session, db)
                apply_environment(agent, session_id, db)

                # Also replaces a prior streaming turn's fired cancel event.
                agent._cancel_event = cancel_event
                result_holder["agent"] = agent
                result = agent.process_query(tick_prompt)
                result_holder["result"] = result
                result_holder["route"] = _helpers._turn_route(result)
                if isinstance(result, dict):
                    result_holder["stats"].update(
                        (k, result[k])
                        for k in ("input_tokens", "output_tokens", "cached_tokens")
                        if k in result
                    )

            except Exception as exc:
                logger.error("AgentLoop tick execution failed: %s", exc, exc_info=True)
                result_holder["error"] = str(exc)
            finally:
                try:
                    # Here, not after the wait: a run that outlives its timeout
                    # still cost.
                    if result_holder.get("model") is not None:
                        spending.record_turn(
                            db,
                            _billed_model(),
                            result_holder["stats"],
                            failed=result_holder["error"] is not None,
                        )
                finally:
                    sse_handler.signal_done()
                    # After done: a slow MCP server stopping must not delay the tick.
                    if fresh_agent is not None:
                        try:
                            fresh_agent.close()
                        except Exception as exc:  # noqa: BLE001 — logged, tick ended
                            logger.warning(
                                "AgentLoop: closing the tick's agent failed: %s", exc
                            )

        def _billed_model() -> Optional[str]:
            """The model the tick ran on; a hybrid tick bills its route's model."""
            from gaia.ui._chat_helpers import _ran_on

            model = result_holder["model"]
            ran_on = _ran_on(
                model, result_holder.get("route"), result_holder.get("agent")
            )
            if ran_on != model or not is_hybrid_model(model):
                return ran_on
            logger.warning(
                "AgentLoop: hybrid tick for session %s came back without its "
                "route, so its spend names 'hybrid': it failed before routing, "
                "or the GAIA agent predates contract 2.29 (update it).",
                session_id[:8],
            )
            return ran_on

        def _may_spend(model_id: Optional[str]) -> bool:
            """False, with the reason kept, once the cloud spending limit is reached."""
            refusal = spending.limit_refusal(db, model_id)
            if refusal:
                result_holder["limit"] = refusal
                return False
            result_holder["model"] = model_id
            return True

        worker = run_in_own_thread(_run_agent, name=f"gaia-tick-{session_id[:8]}")

        def _clear_active_goals(_worker) -> None:
            with self._active_goal_ticks_lock:
                for goal_id in active_goal_ids:
                    if self._active_goal_ticks.get(goal_id) is active_tick:
                        self._active_goal_ticks.pop(goal_id, None)

        worker.add_done_callback(_clear_active_goals)
        try:
            deadline = time.monotonic() + _TICK_TIMEOUT
            done = set()
            timed_out = ""  # why the run ended, once it ran out of time
            # Poll so a cancel or foreground turn is seen mid-tool, not at the timeout.
            while not done and not stopped_for_foreground.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                done, _ = await asyncio.wait({worker}, timeout=min(0.5, remaining))
            if not done:
                if stopped_for_foreground.is_set():
                    reason = "tick stopped for user"
                    logger.info("AgentLoop: tick stopped for a user request")
                else:
                    reason = "tick timed out"
                    timed_out = (
                        f"The run timed out after {_TICK_TIMEOUT // 60} min "
                        "without finishing."
                    )
                    logger.warning("AgentLoop: tick timed out after %ds", _TICK_TIMEOUT)
                cancel_event.set()
                sse_handler.cancelled.set()
                finished = await wait_until_off_the_model(
                    worker, sse_handler, what=f"Tick for session {session_id[:8]}"
                )
                if not finished:
                    logger.error(
                        "AgentLoop: tick for session %s is still running after "
                        "it was stopped; freeing the model and holding the "
                        "session until its thread exits",
                        session_id[:8],
                    )
                    self._lingering_ticks[session_id] = worker
                    if not stopped_for_foreground.is_set():
                        self._settle_goal(goals[0], {"reason": timed_out}, None)
                    return LoopDirective("idle", reason=reason)
        except asyncio.CancelledError:
            cancel_event.set()
            sse_handler.cancelled.set()
            # The session stays held until the thread has stopped.
            self._lingering_ticks[session_id] = worker
            raise

        # Save the autonomous tick as a message in the session DB
        # (stored as role="autonomous" — hidden from the UI by default)
        try:
            self._db.add_message(
                session_id=session_id,
                role="autonomous",
                content=tick_prompt,
                model_messages=result_holder.get("result", {}).get("model_messages"),
            )
        except Exception as exc:
            logger.error("Could not persist autonomous turn: %s", exc, exc_info=True)

        if stopped_for_foreground.is_set():
            # A cancel or foreground chat paused this shared tick: its error is
            # the stop itself, and sibling goals stay queued for the next tick.
            return LoopDirective("idle", reason="tick stopped for user")
        if result_holder.get("limit"):
            # Kept queued, not failed: raising the limit lets the goal run.
            logger.warning("AgentLoop: goal not run: %s", result_holder["limit"])
            self._note_goals(goals[:1], f"Not run: {result_holder['limit']}")
            return LoopDirective("idle", reason="spending limit reached")
        if timed_out:
            # Stopped for running out of time, not failed: count it as a try.
            self._settle_goal(goals[0], {"reason": timed_out}, None)
            return LoopDirective("idle", reason="tick timed out")
        if result_holder["error"]:
            # The goals are still actionable, so continuing would rerun the
            # failure at once until the hourly budget is gone.
            self._fail_goals(goals[:3], result_holder["error"])
            return LoopDirective("idle", reason="tick failed")

        d = sse_handler.loop_state_directive or {}
        self._settle_goal(goals[0], d, result_holder.get("result"))

        # Read directive from SSE handler (set by set_loop_state tool)
        if d:
            return LoopDirective(
                directive=d.get("directive", "idle"),
                wake_in_seconds=d.get("wake_in_seconds", 0),
                reason=d.get("reason", ""),
            )

        # If agent didn't call set_loop_state, check if more work remains
        remaining = self._get_actionable_goals()
        return LoopDirective("continue" if remaining else "idle")


# ── Module-level singleton ────────────────────────────────────────────────────

#: Singleton instance shared between server lifespan, chat router, and user-input endpoint.
agent_loop: AgentLoop = AgentLoop()
