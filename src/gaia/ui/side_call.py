# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One short side question to a chat's model, beside its conversation.

Shared by the chat title and Auto mode's check: thinking off, one attempt,
under the model lease, on the model's side slot when it has one, and never
loading a model that isn't already loaded.
"""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Dict, Optional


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
    the request; *priority* is the lease priority.

    Returns None when local *model_id* isn't loaded. Errors from the client or
    the broker (``LemonadeClientError``, ``BrokerUnavailableError``,
    ``OSError``) propagate to the caller.
    """
    from gaia.daemon.broker_client import lease_wait_limit, model_lease
    from gaia.llm.lemonade_client import (
        SIDE_SLOT,
        LemonadeClient,
        _model_ids_match,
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
    if local and not kwargs and model_id.upper().endswith(("GGUF", "-LOOM")):
        # Gemma 4 and an unregistered Loom build reason on a short prompt with no
        # switch; llama.cpp ignores the field in a template that has no such switch.
        kwargs = {"chat_template_kwargs": {"enable_thinking": False}}
    budget = max_tokens + reasoning_headroom(model_id) if local else cloud_max_tokens
    # One lease over the residency check and the call, so the model can't be
    # swapped out between them; the call's own lease folds into it.
    lease = model_lease(model_id, priority=priority) if local else nullcontext()
    with lease_wait_limit(timeout), lease:
        if local:
            loaded = client.health_check().get("all_models_loaded", [])
            if not any(_model_ids_match(m.get("model_name"), model_id) for m in loaded):
                return None
            if client.slot_count(model_id) > SIDE_SLOT:
                kwargs["id_slot"] = SIDE_SLOT
        return client.chat_completions(
            model_id,
            [{"role": "user", "content": prompt}],
            max_tokens=budget,
            temperature=temperature,
            timeout=timeout,
            auto_download=False,
            **kwargs,
        )
