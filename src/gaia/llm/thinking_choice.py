# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""How hard a supported model thinks before it answers, as the user chose.

Some models grade their reasoning. A user may pick one of the levels a model
was tested at in Settings › Models; the choice is kept per model in
``config.json``'s ``thinking_levels`` and sent with every chat request to that
model as ``reasoning_effort``. A model with no saved level thinks as it does
by default. A saved level the model no longer lists is refused with the fix,
never sent and never quietly dropped.
"""

from __future__ import annotations

from typing import Optional, Tuple

from gaia.llm.per_model_config import per_model_value, set_per_model_value

# These deployments do not share a full GAIA load profile. Keep their
# served IDs and sampling defaults, and share only tested effort choices.
_LOCAL_LEVELS = {"Qwen4-35B-A3B-UD-Q4_K_XL-Loom": ("low", "high", "xhigh")}
_FLASH_ROUTES = (
    "fireworks.deepseek-v4p1-flash-1214",
    "fireworks.accounts/fireworks/models/deepseek-v4p1-flash-1214",
    "fireworks.accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast",
)


class ThinkingChoiceError(ValueError):
    """A thinking level cannot be chosen or used for a model, with the remedy."""


def cloud_thinking_levels(model_id: Optional[str]) -> Tuple[str, ...]:
    """Offer only tested levels on named deployments. See qualifiedFlashRoute."""
    from gaia.llm.lemonade_client import _model_ids_match

    if model_id and any(_model_ids_match(model_id, route) for route in _FLASH_ROUTES):
        return ("none", "low", "high")
    return ()


def thinking_levels(model_id: Optional[str]) -> Tuple[str, ...]:
    """The levels *model_id* may be set to; empty when it offers no choice."""
    from gaia.llm.lemonade_client import _model_ids_match, find_model_requirement

    cloud = cloud_thinking_levels(model_id)
    if cloud:
        return cloud
    for name, choices in _LOCAL_LEVELS.items():
        if model_id and _model_ids_match(model_id, name):
            return choices
    req = find_model_requirement(model_id) if model_id else None
    return tuple(req.thinking_levels) if req is not None else ()


def stored_thinking_level(model_id: Optional[str]) -> Optional[str]:
    """What ``config.json`` holds for *model_id*, whether or not the model takes it."""
    return per_model_value("thinking_levels", model_id)


def saved_thinking_level(model_id: Optional[str]) -> Optional[str]:
    """The level the user chose for *model_id*, or None for the model's default.

    Raises:
        ThinkingChoiceError: the saved level is not one the model lists.
    """
    level = stored_thinking_level(model_id)
    if level is None:
        return None
    offered = thinking_levels(model_id)
    if level not in offered:
        raise ThinkingChoiceError(
            f"The thinking level saved for {model_id} ({level!r}) is not one it "
            f"takes ({', '.join(offered) or 'it offers no choice'}). Reset it, "
            "or choose another level, in Settings › Models."
        )
    return level


def save_thinking_level(model_id: str, level: Optional[str]) -> None:
    """Remember *level* for *model_id*; None returns it to the model's default."""
    if level is not None:
        offered = thinking_levels(model_id)
        if not offered:
            raise ThinkingChoiceError(
                f"{model_id} has no thinking levels to choose from, so it keeps "
                "its own default."
            )
        if level not in offered:
            raise ThinkingChoiceError(
                f"{level!r} is not a thinking level {model_id} takes. "
                f"Choose one of: {', '.join(offered)}."
            )

    set_per_model_value("thinking_levels", model_id, level)
