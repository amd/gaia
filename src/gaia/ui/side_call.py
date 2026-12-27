# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One short side question to a chat's model, beside its conversation.

Shared by the chat title and Auto mode's check: thinking off, one attempt,
under the model lease, on the model's side slot when it has one, and never
loading a model that isn't already loaded.
"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from typing import Any, Dict, List, Optional

log = logging.getLogger(__name__)

#: Added to a resend, as ``lengthened()`` in ``cpp/src/agent.cpp`` does: a graphics
#: driver can crash the server on a prompt of one exact length.
_LONGER = "\n\u200b"

#: Engines whose chat templates take ``enable_thinking``, read off the loaded
#: model, so a model GAIA doesn't know by name (a Loom build) still gets it.
_THINKING_SWITCH_RECIPES = frozenset({"llamacpp", "loom"})


def _template_has_switch(model_id: str, loaded_entry: Dict[str, Any]) -> bool:
    """Whether a side call to the loaded *model_id* may send ``enable_thinking``."""
    recipe = str(loaded_entry.get("recipe") or "").lower()
    return recipe in _THINKING_SWITCH_RECIPES or model_id.upper().endswith("GGUF")


def _entry(loaded: List[Dict[str, Any]], model_id: str) -> Optional[Dict[str, Any]]:
    from gaia.llm.lemonade_client import _model_ids_match

    return next(
        (m for m in loaded if _model_ids_match(m.get("model_name"), model_id)), None
    )


def _engine_crashed(
    client: Any, model_id: str, before: List[Dict[str, Any]], failed: Exception
) -> bool:
    """Whether *model_id*'s engine died under the request, and nobody replaced it.

    *before* is ``/health``'s list of loaded models as the request went out. A
    model the person unloaded or switched away from is left alone: not every app
    that can do so takes GAIA's model lease.
    """
    now = client.health_check().get("all_models_loaded", [])
    entry = _entry(now, model_id)
    if entry is not None:
        return entry.get("pid") != (_entry(before, model_id) or {}).get("pid")
    added = {m.get("model_name") for m in now} - {m.get("model_name") for m in before}
    return "backend_watchdog_reset" in str(failed) and not added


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
) -> Optional[Dict[str, Any]]:
    """Send *prompt* to *model_id* and return the ``chat_completions`` reply.

    *local* says the model runs on this PC: only then is the lease taken, the
    model's residency checked, and the side slot used. A local model's budget
    is *max_tokens* plus its reasoning headroom; a cloud model's is
    *cloud_max_tokens*. *timeout* bounds both the wait for the model slot and
    the request; *priority* is the lease priority. A local request that fails
    because its engine crashed is sent once more, slightly longer, with the model
    loaded the way a chat loads it.

    Returns None when local *model_id* isn't loaded. Errors from the client or
    the broker (``LemonadeClientError``, ``BrokerUnavailableError``,
    ``OSError``) propagate to the caller.
    """
    from gaia.daemon.broker_client import lease_wait_limit, model_lease
    from gaia.llm.lemonade_client import (
        SIDE_SLOT,
        LemonadeClient,
        LemonadeClientError,
        no_thinking_kwargs,
        reasoning_headroom,
    )
    from gaia.llm.retry import RetryPolicy

    client = LemonadeClient(
        base_url=base_url, verbose=False, model_lease_priority=priority
    )
    client.retry_policy = RetryPolicy(max_attempts=1)
    # A thinking model would spend a short budget reasoning and answer nothing.
    kwargs: Dict[str, Any] = dict(no_thinking_kwargs(model_id))
    budget = max_tokens + reasoning_headroom(model_id) if local else cloud_max_tokens
    # One lease over the residency check and the call, so the model can't be
    # swapped out between them; the call's own lease folds into it.
    lease = model_lease(model_id, priority=priority) if local else nullcontext()
    with lease_wait_limit(timeout), lease:
        if local:
            loaded = client.health_check().get("all_models_loaded", [])
            entry = _entry(loaded, model_id)
            if entry is None:
                return None
            if not kwargs and _template_has_switch(model_id, entry):
                # Gemma 4 registers no switch, yet reasons on a short prompt;
                # these engines ignore the field in a template without one.
                kwargs = {"chat_template_kwargs": {"enable_thinking": False}}
            if client.slot_count(model_id) > SIDE_SLOT:
                kwargs["id_slot"] = SIDE_SLOT

        def send(text: str) -> Dict[str, Any]:
            return client.chat_completions(
                model_id,
                [{"role": "user", "content": text}],
                max_tokens=budget,
                temperature=temperature,
                timeout=timeout,
                auto_download=False,
                **kwargs,
            )

        try:
            return send(prompt)
        except (LemonadeClientError, OSError) as failed:
            if not local or not _engine_crashed(client, model_id, loaded, failed):
                raise
            log.warning("The model server crashed under a side request: %s", failed)
            # Sent to a model that isn't loaded, Lemonade would load it its own way:
            # one slot, and the model's full window.
            client._ensure_model_loaded(model_id)  # pylint: disable=protected-access
            return send(prompt + _LONGER)
