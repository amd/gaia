# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The one rate card: list prices per model, and what a token count costs.

Read by the agent loop (``cost_usd`` on a turn result, a turn's dollar budget),
the eval harness, the Agent UI and, through ``util/gen_tui_prices.py``, the TUI.
A model with no published card has no price here: its cost is ``None``, never a
guess.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

#: Where every rate below was read, and the day it was last checked there.
PRICES_SOURCE = "https://docs.fireworks.ai/serverless/pricing"
PRICES_AS_OF = "2026-12-22"

#: USD per million tokens: (uncached input, cached input, output), checked
#: against PRICES_SOURCE on PRICES_AS_OF. A model with no
#: published card is left out on purpose: its cost reads "n/a". Every
#: undated name here is also offered while Fireworks' model list is down
#: (``fireworks_known_models``) unless ``retired_models`` names it, so add only
#: models GAIA has validated.
RATES: Dict[str, Tuple[float, float, float]] = {
    "deepseek-v4p1-flash-1214": (0.15, 0.003, 0.60),
    # Leaves Fireworks on 2027-01-19; priced so older chats still show a cost.
    "deepseek-v4p1-flash": (0.30, 0.006, 1.20),
    # A dated snapshot no longer on the list, priced at its successor's card so
    # a comparison never flatters it.
    "deepseek-v4-flash-0731": (0.30, 0.006, 1.20),
    "glm-5p3-flash": (0.15, 0.03, 0.50),
    "glm-5p3": (1.40, 0.26, 4.40),
    "minimax-m3": (0.30, 0.06, 1.20),
    "nemotron-3-ultra-nvfp4": (0.60, 0.12, 2.40),
    "kimi-k3": (3.00, 0.30, 15.00),
    "qwen3p8-max": (2.00, 0.25, 6.00),
    "hy4-flash": (0.07, 0.003, 0.281),
}
#: Fast tiers serve the same model at a higher price. Apart from RATES, whose
#: names are offered as models of their own.
FAST_RATES: Dict[str, Tuple[float, float, float]] = {
    "deepseek-v4p1-flash-1214-ultrafast": (0.375, 0.0075, 1.50),
    "glm-5p3-fast": (2.10, 0.39, 6.60),
    "kimi-k3-fast": (4.50, 0.45, 22.50),
}
_ALIASES = {
    "accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast": "deepseek-v4p1-flash-1214-ultrafast",
    "accounts/fireworks/routers/glm-5p3-fast": "glm-5p3-fast",
    "accounts/fireworks/routers/kimi-k3-fast": "kimi-k3-fast",
}
#: A model priced at another's card, where it has none of its own.
PRICED_AS = {"qwen3p8-2p4t-a95b": "qwen3p8-max"}


def bare_model(model: str) -> str:
    """``fireworks.glm-5p3-flash`` and ``accounts/fireworks/models/x`` -> the bare id."""
    name = model.removeprefix("fireworks.")
    if name.startswith("accounts/fireworks/routers/"):
        return name
    return name.rsplit("/", 1)[-1]


def rate_card(model: str) -> Optional[Tuple[float, float, float]]:
    name = bare_model(model)
    name = _ALIASES.get(name, name)
    name = PRICED_AS.get(name, name)
    return RATES.get(name) or FAST_RATES.get(name)


def priced_ids() -> List[str]:
    """Every bare id with a card, for the copies other languages keep."""
    return [*RATES, *FAST_RATES, *_ALIASES, *PRICED_AS]


def price(
    model: str, input_tokens: int, cached_tokens: int, output_tokens: int
) -> Optional[float]:
    """Dollars for these tokens at *model*'s card; ``None`` when it has none."""
    card = rate_card(model)
    if card is None:
        return None
    uncached_rate, cached_rate, output_rate = card
    uncached = max(0, input_tokens - cached_tokens)
    return (
        uncached * uncached_rate
        + cached_tokens * cached_rate
        + output_tokens * output_rate
    ) / 1e6
