# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Cached-versus-uncached input price ratios for the cloud models GAIA routes.

Evicting old tool results from the re-sent context changes the prompt prefix,
so the next call re-reads everything after the eviction point at the uncached
price once. Whether that pays back depends on how much cheaper a cached token
is: the ratio here is ``cached price / uncached price`` for input tokens, and
``context_eviction="auto"`` turns early eviction on only when it is at least
:data:`AUTO_EVICTION_MIN_RATIO`. Below that ratio or when unknown, ``auto``
still runs fit-to-window clearing so a context cap holds mid-task.
"""

from typing import Dict, Optional

from gaia.llm.pricing import priced_ids, rate_card


def _ratio(model: str) -> float:
    uncached, cached, _ = rate_card(model)
    # 0.30 / 3.00 is a hair under 0.1 in floating point, which would miss the minimum.
    return round(cached / uncached, 4)


#: ``cached / uncached`` input price, keyed by the bare model id (no provider prefix).
#: gaiacpp's copy is ``kRatios`` in cpp/src/context_eviction.cpp.
CACHED_INPUT_PRICE_RATIO: Dict[str, float] = {m: _ratio(m) for m in priced_ids()}

#: Below this, an eviction's cache break costs more than the tokens it saves.
AUTO_EVICTION_MIN_RATIO = 0.1

_PROVIDER_PREFIXES = ("fireworks.",)


def bare_model_id(model_id: str) -> str:
    """The model id without a routing prefix such as ``fireworks.``."""
    for prefix in _PROVIDER_PREFIXES:
        if model_id.startswith(prefix):
            return model_id[len(prefix) :]
    return model_id


def cached_input_price_ratio(model_id: Optional[str]) -> Optional[float]:
    """``cached / uncached`` input price for ``model_id``, or ``None`` when unknown."""
    if not model_id:
        return None
    return CACHED_INPUT_PRICE_RATIO.get(bare_model_id(model_id))
