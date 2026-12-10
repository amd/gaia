# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The context window a user chose for a local model, and what they may choose.

GAIA picks a window automatically (``lemonade_client.context_for_capacity``).
A user may pick another in Settings › Agent & model, from the model's floor up to the
largest window that fits this PC (``model_fit.largest_context``); a model with
no MODELS entry is offered 32K up to the window it was trained for. The choice is
kept per model in ``config.json``'s ``context_sizes`` and used for every load of
that model. A saved size that no longer fits — another PC, less memory — or
that can't be checked because the PC's memory can't be read, is refused at load
with how to fix it, never loaded into an out-of-memory crash.

``max_context_tokens`` in ``config.json`` caps every window GAIA picks on its
own (:func:`context_cap`), local and cloud alike; 0 is no cap. It never takes a
local model below its floor, and a size chosen for one model wins over it.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

#: Sizes offered between a model's floor and the most that fits.
CONTEXT_STEPS = (32768, 65536, 131072, 262144, 524288, 1048576)

#: The smallest window offered for a model GAIA has no MODELS entry for.
UNREGISTERED_MIN_CTX = 32768


class ContextChoiceError(ValueError):
    """A context size cannot be chosen or used for a model, with the remedy."""


def context_cap() -> Optional[int]:
    """The user's ``max_context_tokens``, or None when windows are not capped."""
    from gaia.config import GaiaConfig

    return GaiaConfig.load().max_context_tokens or None


def capped(window: int, floor: int = 0) -> int:
    """*window* limited to :func:`context_cap`, never below *floor*."""
    cap = context_cap()
    return window if cap is None else max(floor, min(window, cap))


#: Window a cloud turn is admitted with when Lemonade's catalogue lists none.
CLOUD_DEFAULT_CTX = 131_072


def cloud_context_window(model: Optional[str]) -> int:
    """The window a turn on cloud *model* is admitted with.

    The provider's own window from Lemonade's catalogue, in full;
    :data:`CLOUD_DEFAULT_CTX` when the catalogue lists none (Lemonade leaves
    ``max_context_window`` out for some provider models). Either is limited by
    the user's ``max_context_tokens``. The agent's history budget and the
    SDK's document budget both read it, so the two never disagree.
    """
    from gaia.llm.lemonade_client import cloud_model_info

    listed = (cloud_model_info(model) or {}).get("ctx_size")
    if isinstance(listed, int) and not isinstance(listed, bool) and listed > 0:
        return capped(listed)
    return capped(CLOUD_DEFAULT_CTX)


def cap_below_floor(cap: Optional[int], floor: int, model_name: str) -> Optional[str]:
    """Why *cap* does not apply to a model whose smallest window is *floor*, or None."""
    if cap is None or cap >= floor:
        return None
    return (
        f"Your context cap ({cap:,} tokens) is below {model_name}'s smallest "
        f"window, so it still uses {floor:,}."
    )


def describe_cap(cap: int) -> List[str]:
    """What ``max_context_tokens`` = *cap* does, for ``gaia config set`` to print."""
    if not cap:
        return ["No cap: each model gets its full window where memory allows."]
    from gaia.llm.lemonade_client import MODELS, ModelType

    lines = [
        f"GAIA gives no model a window above {cap:,} tokens on its own. A size "
        "chosen for one model in Settings › Agent & model, and GAIA_CTX_SIZE, "
        "still win over it."
    ]
    above: Dict[str, int] = {}
    for req in MODELS.values():
        if req.model_type is ModelType.LLM and req.min_ctx_size > cap:
            above.setdefault(req.display_name, req.min_ctx_size)
    if above:
        names = "; ".join(f"{n} at {f:,}" for n, f in sorted(above.items()))
        lines.append(
            "These models can't run below their smallest window, so they still "
            f"use it: {names}."
        )
    return lines


def _k(tokens: int) -> str:
    return f"{tokens // 1024}K"


def _steps(floor: int, top: int) -> list:
    return sorted({s for s in CONTEXT_STEPS if floor <= s <= top} | {floor, top})


def _unregistered_range(
    model_id: str, trained_max: Optional[int]
) -> Optional[Dict[str, Any]]:
    """Sizes for a model with no MODELS entry: 32K up to its trained window.

    GAIA can't judge which of them fit without the model's KV cost per token,
    so ``fit_checked`` is False and a size too big fails at load.
    """
    from gaia.llm.lemonade_client import GPU_CTX_SIZE, NPU_CTX_SIZE, runs_on_npu

    if not trained_max or trained_max < UNREGISTERED_MIN_CTX:
        return None
    flat = NPU_CTX_SIZE if runs_on_npu(model_id) else GPU_CTX_SIZE
    return {
        "min": UNREGISTERED_MIN_CTX,
        "max_fit": trained_max,
        "automatic": capped(min(flat, trained_max), UNREGISTERED_MIN_CTX),
        "options": _steps(UNREGISTERED_MIN_CTX, trained_max),
        "fit_checked": False,
        "cap": context_cap(),
    }


def context_range(
    model_id: str, capacity, trained_max: Optional[int] = None
) -> Optional[Dict[str, Any]]:
    """``{min, max_fit, automatic, options, fit_checked, cap}`` for *model_id*.

    ``automatic`` is the size GAIA picks on *capacity*, already limited by
    :func:`context_cap`; ``cap`` is that cap, or None. ``options`` still run to
    ``max_fit``: a size chosen for one model wins over the cap.

    A model with no MODELS entry is offered 32K up to *trained_max*, the window
    Lemonade's catalog reports for it, unchecked against memory. None when that
    is unknown too: only the automatic size is offered.
    """
    from gaia.llm.lemonade_client import (
        co_resident_reserve_gb,
        context_for_capacity,
        find_model_requirement,
        runs_on_npu,
    )
    from gaia.llm.model_fit import largest_context, npu_capacity

    req = find_model_requirement(model_id)
    if req is None:
        return _unregistered_range(model_id, trained_max)
    floor = req.min_ctx_size
    fit_checked = True
    if runs_on_npu(model_id):
        capacity = npu_capacity(capacity) or capacity
    if req.size_gb and req.kv_bytes_per_token and req.max_ctx_size:
        top = largest_context(
            size_gb=req.size_gb,
            kv_bytes_per_token=req.kv_bytes_per_token,
            min_ctx=floor,
            max_ctx=req.max_ctx_size,
            capacity=capacity,
            reserve_gb=co_resident_reserve_gb(capacity),
        )
    else:
        # With no memory figures, a size too big fails at load.
        fit_checked = not req.max_ctx_size
        top = req.max_ctx_size or floor
    return {
        "min": floor,
        "max_fit": top,
        "automatic": context_for_capacity(req, capacity),
        "options": _steps(floor, top),
        "fit_checked": fit_checked,
        "cap": context_cap(),
    }


def saved_context_size(model_id: Optional[str]) -> Optional[int]:
    """The size the user chose for *model_id*, or None for automatic."""
    if not model_id:
        return None
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import _model_ids_match

    for name, tokens in GaiaConfig.load().context_sizes.items():
        if _model_ids_match(name, model_id):
            return tokens
    return None


def check_saved_size(model_id: str, tokens: int, capacity) -> None:
    """Raise :class:`ContextChoiceError` when *tokens* does not fit *model_id* here."""
    span = context_range(model_id, capacity)
    if span is None:
        if tokens < UNREGISTERED_MIN_CTX:
            raise ContextChoiceError(
                f"The context size you chose for {model_id} ({_k(tokens)} tokens) "
                f"is below the {_k(UNREGISTERED_MIN_CTX)} minimum. Choose another "
                "size, or Automatic, in Settings › Agent & model."
            )
        return
    if tokens > span["max_fit"]:
        raise ContextChoiceError(
            f"The context size you chose for {model_id} ({_k(tokens)} tokens) does "
            f"not fit this PC, which holds at most {_k(span['max_fit'])} for it. "
            "Choose a smaller size, or Automatic, in Settings › Agent & model."
        )
    if tokens < span["min"]:
        raise ContextChoiceError(
            f"The context size you chose for {model_id} ({_k(tokens)} tokens) is "
            f"below its {_k(span['min'])} minimum. Choose another size, or "
            "Automatic, in Settings › Agent & model."
        )


def save_context_size(
    model_id: str, tokens: Optional[int], capacity, trained_max: Optional[int] = None
) -> None:
    """Remember *tokens* for *model_id*; None returns it to automatic."""
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import _model_ids_match

    if tokens is not None:
        span = context_range(model_id, capacity, trained_max)
        if span is None:
            raise ContextChoiceError(
                f"GAIA knows neither how much memory {model_id} needs per token "
                "nor the largest window it was trained for, so it keeps the "
                "automatic size."
            )
        if tokens not in span["options"]:
            choices = ", ".join(_k(o) for o in span["options"])
            raise ContextChoiceError(
                f"{_k(tokens)} is not offered for {model_id} on this PC. "
                f"Choose one of: {choices}."
            )

    def _apply(doc: Dict[str, Any]) -> None:
        sizes = {
            k: v
            for k, v in (doc.get("context_sizes") or {}).items()
            if not _model_ids_match(k, model_id)
        }
        if tokens is not None:
            sizes[model_id] = tokens
        if sizes:
            doc["context_sizes"] = sizes
        else:
            doc.pop("context_sizes", None)

    GaiaConfig.edit_doc(_apply)
