# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Load a new chat's local model ahead of its first turn.

The native agent owns the prompt. The UI can load its model without running a
turn, starting tools or modifying a chat. A resident model keeps its window.

Only one warm-up runs at a time. A turn on the same model waits for it.
A turn on another model cancels the warm-up to avoid evicting its own model.
Local turns wait for any load already under way to release the memory.
"""

from __future__ import annotations

import logging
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

#: What a turn waiting on the warm-up is told, by the step the warm-up is on.
_PHASE_MESSAGES = {
    "loading": "Finishing start-up: waiting for the model to load "
    "(another app may be using it)",
}
_DEFAULT_PHASE_MESSAGE = "Finishing start-up"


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
                if fresh:
                    self._again = reason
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
                    self._pending = reason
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
            self.cancel.clear()
            self._done.clear()
        threading.Thread(
            target=self._run, args=(reason,), name="gaia-model-warmup", daemon=True
        ).start()
        return True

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
        logger.info(
            "Warm-up (%s) done in %ss: the model is ready for the native agent",
            reason,
            result.get("seconds"),
        )
        self._finish(READY, result, None)

    def set_target(self, model: str, device: Optional[str]) -> None:
        """Name what the running warm-up loads, so the UI can say so."""
        with self._lock:
            self._target = {"model": model, "device": device}
            self._stop_for_another_model()

    def note_turn(self, model: Optional[str]) -> None:
        """A turn starts on *model*; None is the default, the warm-up's own."""
        if model is None:
            return
        with self._lock:
            if self._state != WARMING:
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
            return {
                "state": self._state,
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
) -> Optional[Dict[str, Any]]:
    """Load the model a new GAIA chat uses, without constructing an agent.

    Return None for a skipped or cancelled warm-up. Only downloaded local
    models are eligible. The daemon reads its own instructions at turn time.
    """
    from gaia.llm.hybrid import start_model
    from gaia.llm.lemonade_client import LemonadeClient
    from gaia.ui import _chat_helpers as chat

    low_memory = preload_skip_reason()
    if low_memory:
        logger.info("Warm-up skipped: %s", low_memory)
        return None
    if chat._eval_provider_kwargs():
        logger.info("Warm-up skipped: chat turns run on a cloud provider")
        return None
    registry = chat.get_agent_registry()
    if registry is None or chat._agent_type_unknown(NEW_CHAT_AGENT, registry):
        logger.info("Warm-up skipped: the %s agent is not registered", NEW_CHAT_AGENT)
        return None
    # Hybrid is routed per turn. Outside a turn, load its cheap model.
    model_id = start_model(new_chat_model(db, registry)[0])
    if not model_id:
        logger.info("Warm-up skipped: the %s agent has no model", NEW_CHAT_AGENT)
        return None
    client = LemonadeClient(verbose=False)
    # The catalog teaches the cloud check about providers beyond the built-ins.
    downloaded = client.get_model_info(model_id)["downloaded"]
    if chat._ui_cloud_provider(model_id):
        logger.info("Warm-up skipped: %s runs in the cloud", model_id)
        return None
    if not downloaded:
        logger.info("Warm-up skipped: %s is not downloaded yet", model_id)
        return None
    if note_target is not None:
        note_target(model_id, _device_for(client, model_id))
    _set_phase("loading")
    if cancel is not None and cancel.is_set():
        logger.info("Warm-up of %s stopped for a turn on another model", model_id)
        return None
    started = time.monotonic()
    loads: List[Dict[str, Any]] = []
    # The same residency check as the first relayed turn. In particular, do
    # not reload a model an existing chat is using at a different window.
    if not chat._sidecar_model_loaded(client, model_id):
        if cancel is not None and cancel.is_set():
            return None
        chat._maybe_load_expected_model(model_id, cancel_event=cancel, loads=loads)
    # A stop while waiting for the model lease is a skip, not a successful
    # warm-up. Reporting ready here would also debounce the next real pick.
    if cancel is not None and cancel.is_set():
        return None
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
        lambda: _warm_new_chat_prefix(db, _warmer.set_target, _warmer.cancel)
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
    """Let the running warm-up finish so the turn reuses the loaded model.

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
    # Once the catalog identifies the warm-up's target, a turn on a different
    # model can stop waiting.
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
