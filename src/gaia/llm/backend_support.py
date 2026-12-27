# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which Lemonade backends GAIA has tested, and whether to offer the others.

"Untested" means "not on GAIA's proven list", so an engine Lemonade adds later
is untested with no change here. Every surface that lists backends or models
asks this module; the TUI mirrors :data:`TESTED_CHAT_RECIPES` under a drift test.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

#: Engines GAIA has evaluated chat models on.
TESTED_CHAT_RECIPES = frozenset({"llamacpp", "flm"})


def recipe_untested(entry: Dict[str, Any]) -> bool:
    """True for a local Lemonade ``/models`` entry on an engine GAIA hasn't
    tested, or an NPU build offered only to testers (:func:`npu_build_untested`).

    A model GAIA's evals cover (``VERIFIED_MODELS``) is tested on its own
    engine, such as Qwen4's Loom build, while that engine's other models stay
    untested.
    """
    from gaia.llm.lemonade_client import (
        VERIFIED_MODELS,
        _model_ids_match,
        is_cloud_model_entry,
    )

    if npu_build_untested(entry.get("id")):
        return True
    recipe = str(entry.get("recipe") or "").lower()
    return (
        bool(recipe)
        and recipe not in TESTED_CHAT_RECIPES
        and not is_cloud_model_entry(entry)
        and not any(_model_ids_match(m, entry.get("id")) for m in VERIFIED_MODELS)
    )


def npu_build_untested(model_id: Optional[str]) -> bool:
    """True for an NPU build GAIA hasn't run its evals on (``NPU_OPTIONAL_CHAT_MODELS``).

    FastFlowLM is a tested engine, but such a build is offered, tagged Untested
    backend, only with Experimental backends on, like a model on an untested
    engine. The TUI mirrors the set under a drift test.
    """
    from gaia.llm.lemonade_client import NPU_OPTIONAL_CHAT_MODELS, _model_ids_match

    return bool(model_id) and any(
        _model_ids_match(m, model_id) for m in NPU_OPTIONAL_CHAT_MODELS
    )


def model_experimental(model_id: Optional[str]) -> bool:
    """True for a model every picker tags Experimental and setup never picks on
    its own (``EXPERIMENTAL_CHAT_MODELS``). The TUI mirrors the set under a drift test.
    """
    from gaia.llm.lemonade_client import EXPERIMENTAL_CHAT_MODELS, _model_ids_match

    return bool(model_id) and any(
        _model_ids_match(m, model_id) for m in EXPERIMENTAL_CHAT_MODELS
    )


def llamacpp_backend_untested(name: Optional[str]) -> bool:
    """True for a llama.cpp backend (``rocm``, ``cpu``...) GAIA hasn't tested."""
    from gaia.config import GaiaConfig

    return bool(name) and name.lower() not in GaiaConfig.TESTED_LLAMACPP_BACKENDS


def experimental_backends_on() -> bool:
    """Whether the user chose to see backends GAIA hasn't tested."""
    from gaia.config import GaiaConfig

    return GaiaConfig.load().experimental_backends
