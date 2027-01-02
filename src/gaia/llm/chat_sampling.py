# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Per-model Lemonade chat overrides. Omitted fields keep the model card's values."""

import math
import re
import sys
from pathlib import Path
from typing import Any, Dict, Optional

# The five controls in Lemonade App's Chat sampling panel.
LIMITS = {
    "temperature": 2,
    "top_p": 1,
    "top_k": 2147483647,
    "min_p": 1,
    "repeat_penalty": None,
}
# The native sidecar's validReasoningEffort grammar. "auto" is a UI sentinel.
_EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,31}")


def validate_sampling(values: Any, *, stored: bool = False) -> None:
    """Validate JSON without coercing booleans, numeric strings or fractional top-k."""
    if not isinstance(values, dict):
        raise ValueError("Sampling must be an object.")
    if "enable_thinking" in values and "reasoning_effort" in values:
        raise ValueError("Choose a thinking switch or an effort, not both.")
    for key, value in values.items():
        if stored and key == "enable_thinking" and isinstance(value, bool):
            continue
        if stored and key == "reasoning_effort" and valid_effort(value):
            continue
        if key not in LIMITS:
            raise ValueError(f"Unknown or invalid chat setting: {key}.")
        limit = LIMITS[key]
        if (
            isinstance(value, bool)
            or not isinstance(value, (float, int))
            or value < 0
            or value > sys.float_info.max
            or not math.isfinite(value)
            or (limit is not None and value > limit)
            or (key == "top_k" and not isinstance(value, int))
        ):
            kind = "integer" if key == "top_k" else "number"
            bounds = f"from 0 to {limit}" if limit is not None else "of at least 0"
            raise ValueError(f"{key} must be a finite {kind} {bounds}.")


def valid_effort(value: Any) -> bool:
    return isinstance(value, str) and value != "auto" and bool(_EFFORT.fullmatch(value))


def native_levels(health: dict, model: str) -> list[str]:
    """Use only the requested loaded model's native levels, as in Lemonade App."""
    from gaia.llm.lemonade_client import _model_ids_match
    from gaia.llm.model_device import loaded_entries

    for name, entry in loaded_entries(health).items():
        if not _model_ids_match(name, model):
            continue
        levels = entry.get("reasoning_effort_levels")
        if isinstance(levels, list):
            unique = list(dict.fromkeys(v for v in levels if valid_effort(v)))
            if any(v not in ("none", "off") for v in unique):
                return unique
    return []


def overrides(model: Optional[str]) -> Dict[str, Any]:
    from gaia.llm.per_model_config import per_model_value

    return per_model_value("chat_sampling", model) or {}


def save_chat_choice(
    model: str,
    *,
    sampling: Optional[dict],
    level: Optional[str],
    native: bool,
    reset: bool = False,
    path: Optional[Path] = None,
) -> None:
    """Change one group without overwriting concurrent edits to the other.

    Keep registry levels in thinking_levels for older clients. Newer clients
    also read native levels and switches from chat_sampling.
    """
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import _model_ids_match
    from gaia.llm.thinking_choice import thinking_levels

    def update(doc: dict) -> None:
        def take(key: str) -> Any:
            entries = doc.get(key, {})
            old = None
            for name in list(entries):
                if _model_ids_match(name, model):
                    old = entries.pop(name)
            if not entries:
                doc.pop(key, None)
            return old

        saved = take("chat_sampling") or {}
        if reset:
            take("thinking_levels")
            return
        if sampling is not None:
            saved = {k: v for k, v in saved.items() if k not in LIMITS}
            saved.update(sampling)
        else:
            take("thinking_levels")
            saved.pop("enable_thinking", None)
            saved.pop("reasoning_effort", None)
            if level is not None:
                if level in thinking_levels(model):
                    doc.setdefault("thinking_levels", {})[model] = level
                elif native:
                    saved["reasoning_effort"] = level
                else:
                    saved["enable_thinking"] = level == "on"
        if saved:
            doc.setdefault("chat_sampling", {})[model] = saved

    if path is None:
        GaiaConfig.edit_doc(update)
    else:
        GaiaConfig.edit_doc(update, path)
