# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Prime Lemonade with a new chat's exact prompt prefix before anyone asks.

A new chat's first turn sends ~20K tokens of system prompt and tool schemas.
Read cold, that is most of a half-minute wait for "hello". Every new chat
renders the same prefix, so building the flagship the way a new chat does and
running its :meth:`~gaia.agents.base.agent.Agent.warm_up` leaves that prefix in
Lemonade's cache and the first real question only reads its own words.

One warm-up runs at a time, and never starts while a streamed chat turn is
running: both would share Lemonade's single slot (a non-streaming turn is not
tracked, so it can overlap). A turn on the warmed model that starts
mid-warm-up waits for it (:func:`wait_for_warm_up`) instead of reading the
prefix a second time, and says what it is waiting on; Stop ends that wait. A
turn on any other model, cloud or local, stops the warm-up: the warm-up would
only evict the model that turn loads. A local turn still waits out a model load
already under way, which can't be interrupted and holds the memory its own
load needs.

When the flagship is gaiacpp, running in its daemon sidecar, the warm-up starts
that agent, loads the model and has the agent send the prompt a new chat's first
turn would (:func:`_warm_relayed_chat`). Any message stops that prompt at once
and never waits for it: llama.cpp keeps what it has read so far. It also runs by
itself when the app opens, a new chat is opened or the agent was restarted; those
load a model only where that leaves other apps their memory and replaces none
(:data:`BACKGROUND_REASONS`).
"""

from __future__ import annotations

import inspect
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from gaia.llm.surface_hints import APP_RESTART_HINT

logger = logging.getLogger(__name__)

#: A re-request inside this window after a successful warm-up is a no-op.
DEBOUNCE_SECONDS = 30.0

#: The flagship: what a new chat runs when no agent is picked.
NEW_CHAT_AGENT = "gaia"

IDLE, WARMING, READY, FAILED, SKIPPED = "idle", "warming", "ready", "failed", "skipped"

APP_START, NEW_CHAT, AGENT_RESTART = "app start", "new chat", "agent restart"
WINDOW_SHOWN = "window shown"
#: Warm-ups nobody asked for by picking a model.
BACKGROUND_REASONS = frozenset({APP_START, NEW_CHAT, AGENT_RESTART, WINDOW_SHOWN})

#: RAM a background load must leave free, on top of what other apps use now.
BACKGROUND_LOAD_LEAVES_GB = 8.0

#: What a turn waiting on the warm-up is told, by the step the warm-up is on.
_PHASE_MESSAGES = {
    "building": "Finishing start-up: preparing the agent",
    "loading": "Finishing start-up: waiting for the model to load "
    "(another app may be using it)",
    "priming": "Finishing start-up: reading GAIA's instructions into the model",
}
_DEFAULT_PHASE_MESSAGE = "Finishing start-up"

#: Steps with no model load under way, and the state the UI shows for them, so it
#: never says a loaded model, or none, is loading.
_QUIET_PHASES = {"starting agent": IDLE, "reading prompt": READY}


def new_chat_session() -> Dict[str, Any]:
    """What ChatDatabase.create_session stores for a chat the user just opened."""
    from gaia.ui.database import resolved_default_model

    return {
        "model": resolved_default_model(),
        "agent_type": NEW_CHAT_AGENT,
        "device": "gpu",
    }


def new_chat_model(db, registry) -> Tuple[Optional[str], Optional[int]]:
    """``(model_id, device_ctx)`` the first turn of a chat opened now runs on."""
    from gaia.ui import _chat_helpers as chat

    return chat.resolve_session_model(
        new_chat_session(), NEW_CHAT_AGENT, db.get_setting("custom_model"), registry
    )


class PrefixWarmer:
    """Single-flight, debounced runner for one warm-up job."""

    def __init__(self, job: Callable[[], Optional[Dict[str, Any]]]):
        self._job = job
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._done.set()
        self._state = IDLE
        self._started: Optional[float] = None
        self._finished: Optional[float] = None
        self._result: Dict[str, Any] = {}
        self._error: Optional[str] = None
        #: The failure's named cause (``model_server_down``), so the UI can word it.
        self._error_cause: Optional[str] = None
        self._phase: Optional[str] = None
        self._target: Dict[str, Optional[str]] = {}
        self._busy: Callable[[], bool] = lambda: False
        self._turn_models: List[str] = []
        #: Why the running warm-up was asked for.
        self.reason = ""
        #: The job stops for any turn, not only one on another model.
        self._yields = False
        self._turn_came = False
        #: A fresh request that came while one ran; it runs once that ends.
        self._again: Optional[str] = None
        #: A fresh request that came while a chat turn ran; it runs once no turn does.
        self._pending: Optional[str] = None
        #: Set when a turn starts on another model; the job stops at it.
        self.cancel = threading.Event()

    def set_busy_check(self, busy: Callable[[], bool]) -> None:
        """Install the "is a chat turn running?" probe."""
        self._busy = busy

    def request(
        self, reason: str, fresh: bool = False, model: Optional[str] = None
    ) -> bool:
        """Start a warm-up in the background. Returns whether one was started.

        A *fresh* request (the model changed) skips the debounce. One made
        while a warm-up runs starts as soon as that one ends, and stops it
        when it is loading a model other than *model*, the one now picked.
        One made while a chat turn runs starts once no turn does
        (:meth:`turn_ended`).
        """
        with self._lock:
            if self._state == WARMING:
                # A start-up warm-up that found the window hidden loaded nothing.
                if fresh or reason == WINDOW_SHOWN:
                    self._again = self._sooner(self._again, reason)
                    if model:
                        self._turn_models.append(model)
                        self._stop_for_another_model()
                return False
            recent = (
                not fresh
                and self._state == READY
                and self._finished is not None
                and time.monotonic() - self._finished < DEBOUNCE_SECONDS
            )
            if recent:
                return False
            if self._busy():
                logger.info("Warm-up (%s) not started: a chat turn is running", reason)
                if fresh:
                    self._pending = self._sooner(self._pending, reason)
                return False
            self._pending = None
            self._state = WARMING
            self._started = time.monotonic()
            self._finished = None
            self._result = {}
            self._error = None
            self._error_cause = None
            self._phase = None
            self._target = {}
            self._turn_models = []
            self.reason = reason
            self._yields = self._turn_came = False
            self.cancel.clear()
            self._done.clear()
        threading.Thread(
            target=self._run, args=(reason,), name="gaia-prefix-warmup", daemon=True
        ).start()
        return True

    @staticmethod
    def _sooner(held: Optional[str], reason: str) -> str:
        """Which of two waiting requests to run: a pick's load is never dropped."""
        if held is not None and reason in BACKGROUND_REASONS:
            return held
        return reason

    def yield_to_turns(self) -> None:
        """Stop the running job for any chat turn, one that already came included."""
        with self._lock:
            self._yields = True
            if self._turn_came:
                self.cancel.set()

    def _run(self, reason: str) -> None:
        self._run_job(reason)
        with self._lock:
            again, self._again = self._again, None
        if again is not None:
            self.request(again, fresh=True)
        _model_now_idle()

    def turn_ended(self) -> bool:
        """Run the fresh request a chat turn held back. Returns whether it started."""
        with self._lock:
            # Taken, so two turns ending together start it once; a busy request sets it again.
            reason, self._pending = self._pending, None
        if reason is None:
            return False
        return self.request(reason, fresh=True)

    def _run_job(self, reason: str) -> None:
        try:
            result = self._job()
        except Exception as exc:  # noqa: BLE001 - surfaced in status and the log
            logger.warning(
                "Warm-up (%s) failed: %s. Chat still works, but the first answer "
                "in a new chat will take longer; check that Lemonade is running.",
                reason,
                exc,
                exc_info=True,
            )
            cause = getattr(exc, "failure", None)
            self._finish(
                FAILED, {}, str(exc), cause if isinstance(cause, str) else None
            )
            return
        if result is None:
            self._finish(SKIPPED, {}, None)
            return
        if result.get("primed") is False:
            logger.info(
                "Warm-up (%s) done in %ss: the model is loaded; the first message "
                "reads the prompt",
                reason,
                result.get("seconds"),
            )
        else:
            logger.info(
                "Warm-up (%s) done in %ss: %s of %s prompt tokens were already cached",
                reason,
                result.get("seconds"),
                result.get("cached_tokens", "?"),
                result.get("prompt_tokens", "?"),
            )
        self._finish(READY, result, None)

    def set_target(self, model: str, device: Optional[str]) -> None:
        """Name what the running warm-up loads, so the UI can say so."""
        with self._lock:
            self._target = {"model": model, "device": device}
            self._stop_for_another_model()

    def note_turn(self, model: Optional[str]) -> None:
        """A turn starts on *model*; None is the default, the warm-up's own."""
        with self._lock:
            if self._state != WARMING:
                return
            self._turn_came = True
            if self._yields:
                self.cancel.set()
            if model is None:
                return
            self._turn_models.append(model)
            self._stop_for_another_model()

    def _stop_for_another_model(self) -> None:
        from gaia.llm.lemonade_client import _model_ids_match

        target = self._target.get("model")
        if target is None or self.cancel.is_set():
            return
        for model in self._turn_models:
            if not _model_ids_match(model, target):
                logger.info(
                    "Stopping the warm-up of %s; a chat turn uses %s", target, model
                )
                self.cancel.set()
                return

    def _finish(
        self,
        state: str,
        result: Dict[str, Any],
        error: Optional[str],
        cause: Optional[str] = None,
    ):
        with self._lock:
            self._state = state
            self._result = result
            self._error = error
            self._error_cause = cause
            self._finished = time.monotonic()
            self._done.set()

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Block until no warm-up is running. Returns False on timeout."""
        return self._done.wait(timeout)

    def set_phase(self, phase: str) -> None:
        """Record the step the running warm-up is on (see ``_PHASE_MESSAGES``)."""
        with self._lock:
            self._phase = phase

    def phase(self) -> Optional[str]:
        with self._lock:
            return self._phase

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            elapsed = None
            if self._started is not None:
                end = self._finished if self._finished is not None else time.monotonic()
                elapsed = round(end - self._started, 1)
            state = self._state
            if state == WARMING:
                state = _QUIET_PHASES.get(self._phase, state)
            return {
                "state": state,
                "elapsed_seconds": elapsed,
                "prompt_tokens": self._result.get("prompt_tokens"),
                "cached_tokens": self._result.get("cached_tokens"),
                "error": self._error,
                "error_cause": self._error_cause,
                "model": self._target.get("model"),
                "device": self._target.get("device"),
            }


def preload_skip_reason() -> Optional[str]:
    """Why this PC loads the chat model on the first message, or None.

    On a small machine a startup preload races first-run setup and whatever
    else is open for the same memory; loading on demand leaves the free-memory
    check to the one load that has to happen.
    """
    from gaia.llm.model_fit import (
        EAGER_LOAD_MIN_RAM_GB,
        preloads_chat_model,
        ram_total_gb,
    )

    ram = ram_total_gb()
    if preloads_chat_model(ram):
        return None
    return (
        f"this PC has {ram:.0f} GB of memory (under "
        f"{EAGER_LOAD_MIN_RAM_GB:.0f} GB), so the model loads with the first message"
    )


def _device_for(client, model: str) -> Optional[str]:
    """``npu``, ``gpu`` or ``cpu``: where Lemonade runs *model*; None if unknown.

    A llama.cpp model runs where its backend does: the user's choice, else the
    one Lemonade picks. Any other recipe is left unnamed rather than guessed.
    """
    from gaia.config import GaiaConfigError
    from gaia.llm.lemonade_client import (
        LemonadeClientError,
        _model_ids_match,
        preferred_llamacpp_backend,
        runs_on_npu,
    )
    from gaia.llm.model_server_info import default_llamacpp_backend

    if runs_on_npu(model):
        return "npu"
    try:
        recipe = next(
            (
                m.get("recipe")
                for m in client.list_models(show_all=True).get("data", [])
                if _model_ids_match(m.get("id"), model)
            ),
            None,
        )
        if recipe != "llamacpp":
            return None
        backend = preferred_llamacpp_backend() or default_llamacpp_backend(
            client.get_hardware_info(first_wait=5)
        )
    except (LemonadeClientError, GaiaConfigError) as e:
        logger.warning("Warm-up can't say where %s runs: %s", model, e)
        return None
    if not backend:
        return None
    return "cpu" if backend == "cpu" else "gpu"


def _warm_new_chat_prefix(
    db,
    note_target: Optional[Callable[[str, Optional[str]], None]] = None,
    cancel: Optional[threading.Event] = None,
    reason: str = "",
) -> Optional[Dict[str, Any]]:
    """Build the flagship exactly as a new chat's first turn does, and warm it.

    Returns None when there is nothing to warm locally: a cloud model, a model
    not downloaded yet (loading it would start a download nobody asked for),
    no flagship registered, or a PC small enough to load on demand. Also None
    once *cancel* is set: a turn on another model started, and loading this
    one would evict it. A flagship that runs in its daemon sidecar is warmed by
    :func:`_warm_relayed_chat` (gaiacpp) or only gets its model loaded.
    """
    from gaia.chat.sdk import LLMCallCancelled
    from gaia.llm.lemonade_client import LemonadeClient
    from gaia.ui import _chat_helpers as chat

    if _runs_gaiacpp(chat):
        return _warm_relayed_chat(db, note_target, cancel, reason)
    if reason in BACKGROUND_REASONS:
        logger.info("Warm-up (%s) skipped: only gaiacpp warms up unasked", reason)
        return None
    low_memory = preload_skip_reason()
    if low_memory:
        logger.info("Warm-up skipped: %s", low_memory)
        return None
    if chat._eval_provider_kwargs():
        logger.info("Warm-up skipped: chat turns run on a cloud provider")
        return None
    registry = chat.get_agent_registry()
    if registry is None or registry.get(NEW_CHAT_AGENT) is None:
        logger.info("Warm-up skipped: the %s agent is not registered", NEW_CHAT_AGENT)
        return None
    relayed = chat._should_relay_to_sidecar(NEW_CHAT_AGENT, registry)
    client = LemonadeClient(verbose=False)

    def skip_reason(model: Optional[str]) -> Optional[str]:
        from gaia.llm.hybrid import start_model

        model = start_model(model)
        # The catalog read comes first: it is what teaches the cloud check
        # about providers beyond the built-in ones.
        downloaded = client.get_model_info(model)["downloaded"]
        if chat._ui_cloud_provider(model):
            return "runs in the cloud"
        if not downloaded:
            return "is not downloaded yet"
        return None

    session = new_chat_session()
    custom_model = db.get_setting("custom_model")
    model_id, device_ctx = new_chat_model(db, registry)
    reason = skip_reason(model_id) if model_id else None
    if reason:
        logger.info("Warm-up skipped: %s %s", model_id, reason)
        return None
    if relayed:
        from gaia.llm.hybrid import start_model

        # Hybrid is routed per turn; a load outside one is its cheap model.
        return _load_for_relayed_chat(
            client, start_model(model_id), note_target, cancel
        )

    _set_phase("building")
    with chat.writing_tool_registry():
        agent = registry.create_agent(
            NEW_CHAT_AGENT,
            **chat._build_create_kwargs(
                custom_model=custom_model,
                model_id=model_id,
                streaming=True,
                device=session["device"],
                min_context_size=device_ctx,
                agent_type=NEW_CHAT_AGENT,
            ),
            **chat._session_agent_kwargs(
                rag_file_paths=[],
                library_paths=[],
                allowed=chat._compute_allowed_paths([]),
                session_id="warm-up",
                memory_incognito=chat._memory_off(session, db),
            ),
        )
    try:
        # An omitted model_id lets the agent pick its own default: check that one.
        effective = chat._effective_model(agent, model_id)
        if not effective:
            logger.info("Warm-up skipped: the %s agent has no model", NEW_CHAT_AGENT)
            return None
        if effective != model_id:
            reason = skip_reason(effective)
            if reason:
                logger.info("Warm-up skipped: %s %s", effective, reason)
                return None
        if note_target is not None:
            note_target(effective, _device_for(client, effective))
        # Phase before the check: a turn that sees "loading" waits for the load,
        # one that doesn't is sure this check sees its stop.
        _set_phase("loading")
        if cancel is not None and cancel.is_set():
            logger.info("Warm-up of %s stopped for a turn on another model", effective)
            return None
        # The turn's own pre-flight: load at the ctx a turn expects, or the
        # first turn reloads the model and the primed cache goes with it.
        chat._maybe_load_expected_model(effective)
        _set_phase("priming")
        try:
            return agent.warm_up(cancel=cancel)
        except LLMCallCancelled as e:
            logger.info(
                "Warm-up of %s stopped for a turn on another model (%s)", effective, e
            )
            return None
    finally:
        close = getattr(agent, "close", None)
        if callable(close):
            # A first turn may be waiting on this warm-up: don't make it wait
            # for MCP servers to exit too.
            if "wait_for_mcp" in inspect.signature(close).parameters:
                close(wait_for_mcp=False)
            else:
                close()


def _runs_gaiacpp(chat) -> bool:
    """Whether a new chat's turns run on gaiacpp in its daemon sidecar."""
    from gaia.daemon.sidecars import fetch

    registry = chat.get_agent_registry()
    return (
        registry is not None
        and registry.get(NEW_CHAT_AGENT) is not None
        and chat._should_relay_to_sidecar(NEW_CHAT_AGENT, registry)
        and chat._turn_program(NEW_CHAT_AGENT) == fetch.NATIVE_FLAGSHIP
    )


def _start_agent() -> threading.Thread:
    """Start the flagship's sidecar in the background; a failure is only logged."""
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui.sidecar import daemon_client

    def start() -> None:
        started = time.monotonic()
        try:
            daemon_client.acquire_handle(NEW_CHAT_AGENT)
        except SidecarError as e:
            logger.warning(
                "Could not start the agent ahead of the first message, which will "
                "try again: %s",
                e,
            )
            return
        logger.info("Agent ready in %.1fs", time.monotonic() - started)

    thread = threading.Thread(target=start, name="gaia-start-agent", daemon=True)
    thread.start()
    return thread


def _local_model_problem(client, model_id: Optional[str]) -> Optional[str]:
    """Why *model_id* must not be loaded or primed on this PC, or None."""
    from gaia.llm.hybrid import start_model
    from gaia.ui import _chat_helpers as chat

    if not model_id:
        return "the agent has no model"
    local = start_model(model_id)
    # The catalog read comes first: it teaches the cloud check about providers.
    downloaded = client.get_model_info(local)["downloaded"]
    if chat._ui_cloud_provider(local):
        return f"{local} runs in the cloud"
    return None if downloaded else f"{local} is not downloaded yet"


def _not_gaias_server() -> Optional[str]:
    """Why nothing may be sent to the model server unasked, or None when it is GAIA's own."""
    from gaia.llm import lemonade_client as lemonade
    from gaia.llm.lemonade_choice import is_users_server

    url = lemonade.resolve_lemonade_base_url()
    if is_users_server(url) or not lemonade._is_local_url(url):
        return "the model server is not GAIA's own"
    return None


def _background_load_problem(model_id: str) -> Optional[str]:
    """Why loading *model_id* unasked would cost the user something, or None."""
    from gaia.llm import lemonade_client as lemonade
    from gaia.llm.lemonade_service import window_hidden
    from gaia.llm.model_fit import SHARED_RAM_SOURCES, ModelFitError

    if window_hidden():
        return "GAIA's window is hidden"
    not_ours = _not_gaias_server()
    if not_ours:
        return not_ours
    url = lemonade.resolve_lemonade_base_url()
    low_memory = preload_skip_reason()
    if low_memory:
        return low_memory
    requirement = lemonade.find_model_requirement(model_id)
    if requirement is None or not requirement.size_gb:
        return f"GAIA doesn't know how much memory {model_id} needs"
    try:
        health = lemonade.LemonadeClient(base_url=url, verbose=False).health_check()
        chat_models = [
            str(entry.get("model_name") or entry.get("id"))
            for entry in health.get("all_models_loaded") or []
            if entry.get("type") in ("llm", "vlm") and entry.get("recipe") != "cloud"
        ]
        if chat_models:
            return f"{', '.join(chat_models)} is loaded"
        free, _ = lemonade._free_memory_for(url, model_id)
        capacity = lemonade.machine_capacity(url)
    except (lemonade.LemonadeClientError, ModelFitError) as e:
        return f"free memory can't be read ({e})"
    if free is None:
        return "this PC doesn't report its free memory"
    need = lemonade._footprint_gb(requirement, lemonade.resolve_ctx_size(model_id))
    shared = lemonade.runs_on_npu(model_id) or (
        capacity is None or capacity.memory_source in SHARED_RAM_SOURCES
    )
    spare = BACKGROUND_LOAD_LEAVES_GB if shared else 0.0
    if need + spare > free.free_gb:
        return (
            f"{model_id} needs {need:.1f} GB, which would leave other apps under "
            f"{spare:.0f} GB of the {free.free_gb:.1f} GB free"
        )
    return None


def _warm_relayed_chat(
    db,
    note_target: Optional[Callable[[str, Optional[str]], None]],
    cancel: Optional[threading.Event],
    reason: str,
) -> Optional[Dict[str, Any]]:
    """Start gaiacpp, load a new chat's model and have it read the chat's prompt.

    Only the agent is started, and None returned, where nothing may be loaded or
    read: a cloud model (a request costs money), one not downloaded, and, unless
    the user picked the model, one whose load :func:`_background_load_problem`
    objects to. A model already loaded is primed whatever its size, unasked only
    on GAIA's own server: another app may be using the user's.
    """
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.llm.hybrid import is_hybrid_model, start_model
    from gaia.llm.lemonade_client import LemonadeClient
    from gaia.ui import _chat_helpers as chat

    background = reason in BACKGROUND_REASONS
    if chat._eval_provider_kwargs() or (
        background and any(name.startswith("GAIA_EVAL_") for name in os.environ)
    ):
        logger.info("Warm-up (%s) skipped: this backend runs an eval", reason)
        return None
    _set_phase("starting agent" if background else "loading")
    if _warmer is not None:
        _warmer.yield_to_turns()
    agent = _start_agent()
    cancel = cancel if cancel is not None else threading.Event()
    client = LemonadeClient(verbose=False)
    model_id, _ = new_chat_model(db, chat.get_agent_registry())
    problem = _local_model_problem(client, model_id)
    if problem:
        logger.info("Warm-up (%s) starts the agent only: %s", reason, problem)
        agent.join()
        return None
    # Hybrid is routed per turn; a load outside one is its cheap model.
    local = start_model(model_id)
    status = client.get_status(include_catalog=False)
    # pylint: disable=protected-access
    resident = bool(status.running and client._find_loaded_entry(status, local))
    problem = None
    if not resident:
        problem = (
            _background_load_problem(local) if background else preload_skip_reason()
        )
    elif background:
        problem = _not_gaias_server()
    if problem:
        logger.info("Warm-up (%s) starts the agent only: %s", reason, problem)
        agent.join()
        return None
    result = _load_for_relayed_chat(client, local, note_target, cancel)
    if result is None or cancel.is_set():
        return result
    _set_phase("reading prompt")
    agent.join()
    if is_hybrid_model(model_id) or cancel.is_set():
        return result
    started = time.monotonic()
    try:
        read = chat.warm_up_sidecar(
            db,
            new_chat_session(),
            model_id,
            cancel,
            if_changed=resident and reason in (NEW_CHAT, WINDOW_SHOWN),
        )
    except SidecarError as e:
        logger.warning(
            "The model is loaded, but it could not read a new chat's prompt ahead "
            "of time, so the first message will take longer: %s",
            e,
        )
        return result
    if not read:
        logger.info(
            "Prompt not read ahead: %s",
            (
                "stopped for a message"
                if cancel.is_set()
                else "the agent can't, or a chat runs"
            ),
        )
        return result
    result["seconds"] = round(result["seconds"] + time.monotonic() - started, 1)
    return {**result, **read, "primed": True}


def _load_for_relayed_chat(
    client,
    model_id: Optional[str],
    note_target: Optional[Callable[[str, Optional[str]], None]],
    cancel: Optional[threading.Event],
) -> Optional[Dict[str, Any]]:
    """Load the model a new chat runs when the flagship runs in its daemon sidecar.

    The load has to happen here, or a model picked in the app stays unloaded,
    and the last one resident, until the next message. A model already loaded is
    left alone at whatever window it has: that is the
    sidecar's to choose, and reloading it here would cut its turn off.
    """
    from gaia.ui import _chat_helpers as chat

    if not model_id:
        logger.info("Warm-up skipped: the %s agent has no model", NEW_CHAT_AGENT)
        return None
    if note_target is not None:
        note_target(model_id, _device_for(client, model_id))
    _set_phase("loading")
    if cancel is not None and cancel.is_set():
        logger.info("Warm-up of %s stopped for a turn on another model", model_id)
        return None
    started = time.monotonic()
    loads: List[Dict[str, Any]] = []
    status = client.get_status(include_catalog=False)
    # pylint: disable=protected-access
    resident = status.running and client._find_loaded_entry(status, model_id)
    if not resident:
        chat._maybe_load_expected_model(model_id, cancel_event=cancel, loads=loads)
    return {
        "seconds": round(time.monotonic() - started, 1),
        "loaded": bool(loads),
        "primed": False,
    }


_warmer: Optional[PrefixWarmer] = None


def configure(db) -> PrefixWarmer:
    """Create the process's warmer for *db*. Called once at server start."""
    global _warmer
    from gaia.ui import _chat_helpers as chat

    _warmer = PrefixWarmer(
        lambda: _warm_new_chat_prefix(
            db, _warmer.set_target, _warmer.cancel, _warmer.reason
        )
    )
    _warmer.set_busy_check(lambda: bool(chat._active_sse_handlers))
    return _warmer


def request_warm_up(
    reason: str, fresh: bool = False, model: Optional[str] = None
) -> bool:
    """Ask for a warm-up; a no-op before :func:`configure`, while one runs, or
    before first-run setup has finished (it would load a model setup didn't pick).
    See :meth:`PrefixWarmer.request` for *fresh* and *model*.
    """
    from gaia.ui.setup_runner import is_initialized

    if _warmer is None:
        return False
    if not is_initialized():
        logger.info(
            "Warm-up (%s) not started: first-run setup has not finished", reason
        )
        return False
    return _warmer.request(reason, fresh=fresh, model=model)


def turn_ended() -> None:
    """A chat turn finished: load a model picked while it ran."""
    if _warmer is not None:
        _warmer.turn_ended()
    _model_now_idle()


def _model_now_idle() -> None:
    """Apply a context size chosen while the model was busy."""
    from gaia.ui.routers.providers import apply_pending_context_reload

    try:
        apply_pending_context_reload()
    except Exception as exc:  # noqa: BLE001 - must not end a turn's cleanup
        logger.warning(
            "Could not apply the context size chosen while the model was busy: "
            "%s. It applies the next time the model loads.",
            exc,
        )


def _set_phase(phase: str) -> None:
    if _warmer is not None:
        _warmer.set_phase(phase)


def _released(warmer: PrefixWarmer) -> bool:
    """A stopped warm-up frees the turn, unless a model load is under way."""
    return warmer.cancel.is_set() and warmer.phase() != "loading"


def wait_for_warm_up(
    timeout: float = 300.0, *, handler=None, model: Optional[str] = None
) -> None:
    """Let a running warm-up finish so the turn reuses what it cached.

    With an SSE *handler*, the turn shows what the warm-up is doing, and a
    Stop (``handler.cancelled``) ends the wait at once; the caller checks
    ``cancelled`` afterwards. A turn on any *model* other than the one
    warming stops the warm-up and returns, once a model load already under
    way has finished (a cloud turn does not wait even for that); None means
    the default model, the warm-up's own.

    Raises:
        TimeoutError: the warm-up is still running after *timeout* seconds;
            the turn does not race it for the model.
    """
    warmer = _warmer
    if warmer is None or warmer.wait(0):
        return
    warmer.note_turn(model)
    if model:
        from gaia.ui import _chat_helpers as chat

        if chat._ui_cloud_provider(model):
            logger.info("Chat turn on %s is not waiting for the warm-up", model)
            return
    logger.info("Chat turn waiting for the running warm-up to finish")
    deadline = time.monotonic() + timeout
    shown = None
    # The warm-up's model is only known once its agent is built, so a turn on
    # another model can learn part-way through that it is not waiting.
    while not _released(warmer) and not warmer.wait(0.2):
        if handler is not None:
            if handler.cancelled.is_set():
                logger.info("Chat turn stopped while waiting for the warm-up")
                return
            message = _PHASE_MESSAGES.get(warmer.phase(), _DEFAULT_PHASE_MESSAGE)
            if message != shown:
                handler._emit(
                    {
                        "type": "status",
                        "status": "working",
                        "phase": "warm_up",
                        "message": message,
                    }
                )
                shown = message
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"The start-up warm-up was still {warmer.phase() or 'starting'} "
                f"after {timeout:g} s, so this turn did not start. Send the message "
                f"again. {APP_RESTART_HINT}"
            )


def warm_up_status() -> Dict[str, Any]:
    """The warm-up state the UI shows, or idle before :func:`configure`."""
    if _warmer is None:
        return {"state": IDLE, "elapsed_seconds": None}
    return _warmer.snapshot()
