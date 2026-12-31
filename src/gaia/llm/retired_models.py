# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud models a provider is removing, and the model that takes over.

A saved choice of one would fail every turn once the provider stops serving it.
``GaiaConfig`` reads such a choice as its replacement, and each app writes the
move to config.json when it starts and tells the user. ``RetiredModels`` in
``tui/internal/lemonade/retired.go`` and ``kRetiredModels`` in
``cpp/agents/gaiacpp/gaia_setup.cpp`` hold the same table.
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple

#: Lemonade id -> the id that replaces it, on the same provider.
RETIRED_MODELS: Dict[str, str] = {
    "fireworks.deepseek-v4p1-flash": "fireworks.deepseek-v4p1-flash-1214",
}

#: Fireworks names no longer offered that have no replacement to move to.
WITHDRAWN_FIREWORKS_MODELS = frozenset(
    {"minimax-m3", "qwen3p8-max", "qwen3p8-2p4t-a95b"}
)

#: config.json keys that hold one model id.
MODEL_KEYS = (
    "default_model",
    "last_model",
    "vision_model",
    "developer_coder_model",
    "hybrid_cheap_model",
    "hybrid_strong_model",
    "hybrid_classifier_model",
)
#: Keys that map a run mode to ``{"chat": model id}``.
PROFILE_KEYS = ("run_profiles", "remote_profiles")
#: Keys that map a model id to its setting.
PER_MODEL_KEYS = ("context_sizes", "thinking_levels", "chat_sampling")

FIREWORKS_PATH = "fireworks.accounts/fireworks/models/"


def replacement(model_id: str) -> str:
    """The model to run for *model_id*: its replacement, or itself."""
    key = model_id.strip()
    if key.startswith(FIREWORKS_PATH):
        key = f"fireworks.{key[len(FIREWORKS_PATH):]}"
    return RETIRED_MODELS.get(key, model_id)


def move_saved(doc: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Point every retired id in config.json's *doc* at its replacement.

    Returns the ``(old, new)`` pairs that moved. Values of the wrong type are
    left for the config's own checks to report.
    """
    moved: List[Tuple[str, str]] = []

    def swap(holder: Dict[str, Any], key: str) -> None:
        old = holder.get(key)
        if isinstance(old, str) and replacement(old) != old:
            holder[key] = replacement(old)
            moved.append((old, holder[key]))

    for key in MODEL_KEYS:
        swap(doc, key)
    for key in PROFILE_KEYS:
        profiles = doc.get(key)
        for profile in profiles.values() if isinstance(profiles, dict) else ():
            if isinstance(profile, dict):
                swap(profile, "chat")
    for key in PER_MODEL_KEYS:
        settings = doc.get(key)
        for old in list(settings) if isinstance(settings, dict) else ():
            new = replacement(old)
            if new != old:
                # A value already saved for the replacement wins.
                settings.setdefault(new, settings.pop(old))
                moved.append((old, new))
    return list(dict.fromkeys(moved))
