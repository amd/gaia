# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the Agent UI says about each local model, read off Lemonade.

For every local chat model: its friendly name, whether it is downloaded or
loaded, where it runs (reported for a loaded model, expected otherwise),
whether this PC can run it and why not, its download size, and the speed
measured on this PC. Pure functions of Lemonade's ``/models``, ``/health`` and
``/system-info`` bodies, so tests drive them with recorded payloads.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import replace
from typing import Any, Dict, Iterable, List, Optional

from gaia.llm.model_device import (
    describe_placement,
    find_loaded,
    loaded_entries,
    recipe_unavailable_reason,
)

#: Turns averaged for a model's measured speed.
SPEED_SAMPLES = 20

LOADED, DOWNLOADED, NOT_DOWNLOADED = "loaded", "downloaded", "not_downloaded"


def friendly_name(model_id: str) -> str:
    """ "Qwen4 35B A3B" for ``Qwen4-35B-A3B-GGUF``; MODELS' name when it has one."""
    from gaia.llm.lemonade_client import find_model_requirement

    req = find_model_requirement(model_id)
    if req is not None and req.display_name:
        # MODELS names carry a capability note, "(Multimodal)"; the list shows that elsewhere.
        return re.sub(r"\s*\([^)]*\)\s*$", "", req.display_name)
    builtin = model_id.startswith("builtin.")
    name = (
        model_id.split(".", 1)[1]
        if builtin or model_id.startswith("user.")
        else model_id
    )
    words = []
    for word in re.split(r"[-_\s]+", name):
        low = word.lower()
        # Format and tuning tags, and the date stamp a user-registered build carries.
        if low in _NAME_NOISE or re.fullmatch(r"\d{8}", word):
            continue
        # Sizes read as sizes: 27b -> 27B, e2b -> E2B, a3b -> A3B; so do quantizations.
        sized = re.fullmatch(r"[a-z]?\d+(\.\d+)?[bkm]", low) or low in _QUANT_TAGS
        words.append(word.upper() if sized else word)
    if not words:
        return model_id
    if [w.lower() for w in words[:2]] == ["gpt", "oss"]:
        # The model's own name is lower-case and hyphenated.
        words[:2] = ["gpt-oss"]
    else:
        words[0] = words[0][:1].upper() + words[0][1:]
    label = " ".join(words)
    # A built-in copy can sit beside a downloaded one of the same model.
    return f"{label} (built-in)" if builtin else label


#: Words in a model id that say how it is packaged or tuned, not what it is.
_NAME_NOISE = {"gguf", "flm", "onnx", "oga", "it", "instruct"}

#: Quantization tags, kept in the name but written as they are published.
_QUANT_TAGS = {"mxfp4", "fp8", "fp16", "bf16", "int4", "int8"}


def measured_speeds(stats: Iterable[Dict[str, Any]]) -> Dict[str, float]:
    """Median tokens/s per model over its newest ``SPEED_SAMPLES`` turns."""
    samples: Dict[str, List[float]] = {}
    for s in stats:
        model, tps = s.get("measured_model"), s.get("tokens_per_second")
        if not isinstance(model, str) or not isinstance(tps, (int, float)) or tps <= 0:
            continue
        bucket = samples.setdefault(model, [])
        if len(bucket) < SPEED_SAMPLES:
            bucket.append(float(tps))
    return {m: round(statistics.median(v), 1) for m, v in samples.items()}


def _size_gb(model: Dict[str, Any]) -> Optional[float]:
    from gaia.llm.lemonade_client import find_model_requirement

    size = model.get("size_gb")
    if isinstance(size, (int, float)) and size > 0:
        return float(size)
    req = find_model_requirement(model["id"])
    return req.size_gb if req is not None and req.size_gb else None


def _fit(model: Dict[str, Any], size_gb: Optional[float], capacity) -> Optional[str]:
    """Why the model does not fit this PC's memory, '' when it does, None if unknown."""
    from gaia.installer.model_choice import memory_reason
    from gaia.llm.lemonade_client import find_model_requirement, runs_on_npu
    from gaia.llm.model_fit import (
        check_fit,
        kv_cache_gb,
        npu_capacity,
        required_memory_gb,
        runtime_extra_gb,
    )

    if capacity is None or size_gb is None:
        return None
    if runs_on_npu(model["id"]) or model.get("recipe") == "flm":
        # FLM models load into the NPU's system RAM, not the GPU's memory.
        capacity = npu_capacity(capacity)
        if capacity is None:
            return "runs on a Ryzen AI NPU, and Lemonade reports none on this PC"
    req = find_model_requirement(model["id"])
    kv = kv_cache_gb(req.kv_bytes_per_token, req.min_ctx_size) if req else 0.0
    kv += runtime_extra_gb(
        model.get("recipe"), size_gb, req.running_gb if req else None
    )
    # A downloaded model's disk is already spent.
    cap = replace(capacity, disk_free_gb=None) if model.get("downloaded") else capacity
    verdict = check_fit(size_gb, cap, kv)
    if verdict.fits:
        return ""
    need = required_memory_gb(size_gb, kv)
    # In decimal GB, like memory_gb beside it; the verdict stays model_fit's.
    return (
        memory_reason(need, capacity) if need > capacity.memory_gb else verdict.reason
    )


def _tight(model: Dict[str, Any], size_gb: Optional[float], capacity) -> bool:
    """The model fits, but would leave other apps less RAM than GAIA keeps for
    them (``model_fit.with_app_headroom``). Never for an NPU model, nor for the
    ladder's floor, which has no smaller model to suggest instead."""
    from gaia.llm.lemonade_client import (
        DEFAULT_MODEL_LADDER,
        _model_ids_match,
        find_model_requirement,
        runs_on_npu,
    )
    from gaia.llm.model_fit import (
        kv_cache_gb,
        required_memory_gb,
        runtime_extra_gb,
        with_app_headroom,
    )

    if capacity is None or size_gb is None:
        return False
    if runs_on_npu(model["id"]) or model.get("recipe") == "flm":
        return False
    if _model_ids_match(model["id"], DEFAULT_MODEL_LADDER[-1]):
        return False
    req = find_model_requirement(model["id"])
    kv = kv_cache_gb(req.kv_bytes_per_token, req.min_ctx_size) if req else 0.0
    kv += runtime_extra_gb(
        model.get("recipe"), size_gb, req.running_gb if req else None
    )
    return required_memory_gb(size_gb, kv) > with_app_headroom(capacity).memory_gb


def annotate_local_models(
    models: List[Dict[str, Any]],
    *,
    health: Optional[Dict[str, Any]],
    system_info: Optional[Dict[str, Any]],
    capacity,
    preferred_backend: Optional[str],
    speeds: Dict[str, float],
) -> List[Dict[str, Any]]:
    """Add state, placement, fit and speed to each local model from ``_list_models``.

    *health* None means the server did not answer: nothing is reported loaded.
    *capacity* None means memory is unknown: no fit verdict, nothing hidden for it.
    """
    from gaia.llm import npu_linux

    loaded = loaded_entries(health or {})
    # Read once: every FLM model shares this PC's one NPU. One that is loaded
    # proves the NPU runs, and flm validate needn't touch it while it serves.
    serving = any(
        m.get("recipe") == "flm" and find_loaded(loaded, m["id"]) is not None
        for m in models
    )
    npu_problems = (
        [] if serving else [p.as_dict() for p in npu_linux.check(system_info)]
    )
    out = []
    for m in models:
        entry = find_loaded(loaded, m["id"])
        size = _size_gb(m)
        fit_reason = _fit(m, size, capacity)
        recipe_reason = (
            None
            if entry is not None or (serving and m.get("recipe") == "flm")
            else recipe_unavailable_reason(m.get("recipe"), system_info)
        )
        # A model that is running proves it runs, whatever the estimate says.
        unavailable = (
            None if entry is not None else (recipe_reason or fit_reason or None)
        )
        out.append(
            {
                **m,
                "display_name": friendly_name(m["id"]),
                "state": (
                    LOADED
                    if entry is not None
                    else DOWNLOADED if m.get("downloaded") else NOT_DOWNLOADED
                ),
                "placement": describe_placement(
                    m.get("recipe"), entry, system_info, preferred_backend
                ),
                "size_gb": round(size, 1) if size else None,
                "fits": None if fit_reason is None else fit_reason == "",
                "tight": fit_reason == "" and _tight(m, size, capacity),
                "available": unavailable is None,
                "unavailable_reason": unavailable,
                # The same reasons, for the UI to say in its own language.
                "npu_problems": (
                    npu_problems if entry is None and m.get("recipe") == "flm" else []
                ),
                "tokens_per_second": speeds.get(m["id"]),
            }
        )
    return out
