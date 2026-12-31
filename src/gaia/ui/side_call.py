# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One short side question to a chat's model, beside its conversation.

Shared by the chat title, Auto mode's check and the skill safety review: a
model lease, and the model's side slot when it has one. It never loads a model
that isn't loaded unless the caller asks. Only a confirmed local engine crash
warrants a second request, and only for a caller that can wait for the restart.
"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import Future, wait
from contextlib import nullcontext
from contextvars import copy_context
from time import monotonic
from typing import Any, Callable, Dict, List, Optional, TypeVar

log = logging.getLogger(__name__)

T = TypeVar("T")

#: Added to a resend, as ``lengthened()`` in ``cpp/src/agent.cpp`` does: a graphics
#: driver can crash the server on a prompt of one exact length.
_LONGER = "\n\u200b"

#: How often a caller waiting for an answer looks whether to give up.
_WAIT_CHECK_SECONDS = 0.5

#: Engines whose chat templates take ``enable_thinking``, read off the loaded
#: model, so a model GAIA doesn't know by name (a Loom build) still gets it.
_THINKING_SWITCH_RECIPES = frozenset({"llamacpp", "loom"})


def _template_has_switch(model_id: str, loaded_entry: Dict[str, Any]) -> bool:
    """Whether a side call to the loaded *model_id* may send ``enable_thinking``."""
    recipe = str(loaded_entry.get("recipe") or "").lower()
    return recipe in _THINKING_SWITCH_RECIPES or model_id.upper().endswith("GGUF")


def _valid_pid(pid: Any) -> bool:
    return isinstance(pid, int) and not isinstance(pid, bool) and pid > 0


def _entry(loaded: List[Dict[str, Any]], model_id: str) -> Optional[Dict[str, Any]]:
    from gaia.llm.lemonade_client import _model_ids_match

    return next(
        (m for m in loaded if _model_ids_match(m.get("model_name"), model_id)), None
    )


def _restarted(before: Dict[str, Any], after: Dict[str, Any]) -> bool:
    """Absent, invalid or differently formatted PIDs do not prove a restart."""
    old, new = before.get("pid"), after.get("pid")
    return old != new and _valid_pid(old) and _valid_pid(new)


def _watchdog_reset(failed: Exception) -> bool:
    """Only Lemonade's structured crash report permits restoring a missing model."""
    text = str(failed)
    try:
        body = json.loads(text[text.index("{") :])
        details = body["error"]["details"]
        return (
            details["code"] == "backend_watchdog_reset" and details["retryable"] is True
        )
    except (ValueError, KeyError, TypeError):
        return False


def give_up_when(work: Callable[[], T], check: Callable[[], None]) -> T:
    """``work()`` on its own thread, given up as soon as *check* raises.

    *check* also runs once the answer is in, so a Stop that arrives with it wins.
    Abandoned work ends on its own and its answer is discarded.
    """
    reply: "Future[T]" = Future()
    context = copy_context()  # the request folds into this thread's model lease

    def run() -> None:
        try:
            reply.set_result(context.run(work))
        except BaseException as e:  # pylint: disable=broad-except
            reply.set_exception(e)  # re-raised on the caller's thread below

    threading.Thread(target=run, name="gaia-side-call", daemon=True).start()
    answered = False
    while not answered:
        answered = bool(wait([reply], timeout=_WAIT_CHECK_SECONDS).done)
        check()
    return reply.result()


def _while_engine_runs(
    send: Callable[[], Dict[str, Any]],
    pid: Any,
    stopped: Optional[Callable[[], bool]],
) -> Dict[str, Any]:
    """``send()``, given up once engine process *pid* ends or the turn is stopped.

    Lemonade holds a request while it restarts a crashed engine, which can take
    a minute.
    """
    from gaia.daemon.instance import pid_alive
    from gaia.llm.lemonade_client import LemonadeClientError

    # An engine in a container or on another PC has a PID that means nothing here.
    watched = _valid_pid(pid) and pid_alive(pid)

    def check() -> None:
        if stopped and stopped():
            raise InterruptedError("The turn was stopped.")
        if watched and not pid_alive(pid):
            raise LemonadeClientError("The model server stopped")

    return give_up_when(send, check)


def ask_resident_model(
    model_id: str,
    prompt: str,
    *,
    base_url: Optional[str],
    local: bool,
    max_tokens: int,
    cloud_max_tokens: int,
    temperature: float,
    timeout: float,
    priority: Optional[str] = None,
    load: bool = False,
    resend: bool = True,
) -> Optional[Dict[str, Any]]:
    """Send *prompt* to *model_id* and return the ``chat_completions`` reply.

    *local* says the model runs on this PC: only then is the lease taken, the
    model's residency checked, and the side slot used. A local model's budget
    is *max_tokens* plus its reasoning headroom; a cloud model's is
    *cloud_max_tokens*. Both requests share *timeout*; time spent waiting for
    the lease or restoring the model reduces the time left to send. The
    loader has its own timeout. *priority* is the lease priority. Only an
    explicit watchdog reset can restore a missing model. With *resend* False a
    local request fails as soon as its engine stops, and no request is sent
    again after a reconnect, for a caller with someone waiting on the answer.

    Returns None when local *model_id* isn't loaded; with *load* it is loaded first,
    and None means it isn't downloaded. Errors from the client or
    the broker (``LemonadeClientError``, ``BrokerUnavailableError``,
    ``OSError``) propagate to the caller.
    """
    from gaia.daemon.broker_client import lease_wait_limit, model_lease
    from gaia.llm.lemonade_client import (
        PROBE_TIMEOUT,
        SIDE_SLOT,
        LemonadeClient,
        LemonadeClientError,
        no_thinking_kwargs,
        reasoning_headroom,
    )
    from gaia.llm.retry import RetryPolicy, classify_exception, current_cancel_check

    client = LemonadeClient(
        base_url=base_url, verbose=False, model_lease_priority=priority
    )
    client.retry_policy = RetryPolicy(max_attempts=1)
    deadline = monotonic() + timeout
    stopped = current_cancel_check()

    def remaining() -> float:
        if stopped and stopped():
            raise InterruptedError("The turn was stopped.")
        left = deadline - monotonic()
        if left <= 0:
            raise TimeoutError("The side request timed out.")
        return left

    def resident_models() -> List[Dict[str, Any]]:
        left = remaining()
        health = client.health_check(timeout=tuple(min(t, left) for t in PROBE_TIMEOUT))
        models = health.get("all_models_loaded") if isinstance(health, dict) else None
        if not isinstance(models, list) or not all(
            isinstance(m, dict) and isinstance(m.get("model_name"), str) for m in models
        ):
            raise LemonadeClientError("The server did not report its loaded models.")
        return models

    def probe_after(failed: Exception) -> List[Dict[str, Any]]:
        try:
            return resident_models()
        except (LemonadeClientError, OSError) as probe:
            if stopped and stopped():
                raise InterruptedError("The turn was stopped.") from probe
            # A reload can outlast a health probe. Keep the request's error
            # and never copy either response body into a warning.
            log.warning(
                "Could not confirm recovery of the side request (%s).",
                type(probe).__name__,
            )
            raise failed from probe

    # A thinking model would spend a short budget reasoning and answer nothing.
    kwargs: Dict[str, Any] = dict(no_thinking_kwargs(model_id))
    budget = max_tokens + reasoning_headroom(model_id) if local else cloud_max_tokens
    # One lease over the residency check and the call, so the model can't be
    # swapped out between them; the call's own lease folds into it.
    lease = model_lease(model_id, priority=priority) if local else nullcontext()
    with lease_wait_limit(timeout), lease:
        if local:
            if load:
                client.health_check()  # raises when the server is down
                if not client.check_model_available(model_id):
                    return None
                client._ensure_model_loaded(model_id)
            # slot_count reads health too. Check residency and record the PID
            # last, in case the user switched models during that first read.
            remaining()
            slots = client.slot_count(model_id)
            loaded = resident_models()
            entry = _entry(loaded, model_id)
            if entry is None:
                return None
            if not kwargs and _template_has_switch(model_id, entry):
                # Gemma 4 registers no switch, yet reasons on a short prompt;
                # these engines ignore the field in a template without one.
                kwargs = {"chat_template_kwargs": {"enable_thinking": False}}
            if slots > SIDE_SLOT:
                kwargs["id_slot"] = SIDE_SLOT

        def send(text: str, left: float) -> Dict[str, Any]:
            return client.chat_completions(
                model_id,
                [{"role": "user", "content": text}],
                max_tokens=budget,
                temperature=temperature,
                timeout=left,
                auto_download=False,
                reconnect_on_failure=resend,
                **kwargs,
            )

        left = remaining()
        if local and not resend:
            return _while_engine_runs(
                lambda: send(prompt, left), entry.get("pid"), stopped
            )
        try:
            return send(prompt, left)
        except (LemonadeClientError, OSError) as failed:
            if not local:
                raise
            reason = classify_exception(failed)
            if not reason or reason.startswith("HTTP 4"):
                raise  # A refusal stays final even if the engine also changed.
            now = probe_after(failed)
            current = _entry(now, model_id)
            if current is None:
                # Other apps can change models without taking GAIA's lease.
                names = {m["model_name"] for m in loaded}
                if not _watchdog_reset(failed) or any(
                    m["model_name"] not in names for m in now
                ):
                    raise
                remaining()
                # pylint: disable-next=protected-access
                client._ensure_model_loaded(model_id)
                if _entry(probe_after(failed), model_id) is None:
                    raise
            elif not _restarted(entry, current):
                raise
            left = remaining()
            log.warning("The model server restarted. Retrying the side request once.")
            return send(prompt + _LONGER, left)
