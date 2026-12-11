# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""How hard a local model thinks before it answers, as the user chose.

Some models grade their reasoning. A user may pick one of the levels a model
was tested at in Settings › Agent & model; the choice is kept per model in
``config.json``'s ``thinking_levels`` and sent with every chat request to that
model as ``reasoning_effort``. A model with no saved level thinks as it does
by default. A saved level the model no longer lists is refused with the fix,
never sent and never quietly dropped.
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple


class ThinkingChoiceError(ValueError):
    """A thinking level cannot be chosen or used for a model, with the remedy."""


def thinking_levels(model_id: Optional[str]) -> Tuple[str, ...]:
    """The levels *model_id* may be set to; empty when it offers no choice."""
    from gaia.llm.lemonade_client import find_model_requirement

    req = find_model_requirement(model_id) if model_id else None
    return tuple(req.thinking_levels) if req is not None else ()


def stored_thinking_level(model_id: Optional[str]) -> Optional[str]:
    """What ``config.json`` holds for *model_id*, whether or not the model takes it."""
    if not model_id:
        return None
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import _model_ids_match

    for name, level in GaiaConfig.load().thinking_levels.items():
        if _model_ids_match(name, model_id):
            return level
    return None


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
            "or choose another level, in Settings › Agent & model."
        )
    return level


def save_thinking_level(model_id: str, level: Optional[str]) -> None:
    """Remember *level* for *model_id*; None returns it to the model's default."""
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import _model_ids_match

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

    def _apply(doc: Dict[str, Any]) -> None:
        levels = {
            k: v
            for k, v in (doc.get("thinking_levels") or {}).items()
            if not _model_ids_match(k, model_id)
        }
        if level is not None:
            levels[model_id] = level
        if levels:
            doc["thinking_levels"] = levels
        else:
            doc.pop("thinking_levels", None)

    GaiaConfig.edit_doc(_apply)
