# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The C++ cached-price table and the TUI's rates mirror ``gaia.llm.pricing``.

The TUI's hand-kept table once priced GLM 5.3 Fast at $8.70 where Python said
$5.80, and the C++ one lacked three priced models, so gaiacpp never cleared old
tool output on them.
"""

import json
import re
from pathlib import Path

from gaia.llm import pricing
from gaia.llm.cache_pricing import CACHED_INPUT_PRICE_RATIO

REPO_ROOT = Path(__file__).resolve().parents[2]
EVICTION = REPO_ROOT / "cpp" / "src" / "context_eviction.cpp"
TUI_PRICES = REPO_ROOT / "tui" / "internal" / "ui" / "chat" / "model_prices.json"


def test_the_cpp_ratio_table_matches_the_rate_card():
    text = EVICTION.read_text(encoding="utf-8")
    body = text[
        text.index("kRatios[] = {") : text.index("for (const auto& [id, ratio]")
    ]
    cpp = {m[0]: float(m[1]) for m in re.findall(r'\{"([^"]+)",\s*([\d.]+)\}', body)}
    assert cpp == CACHED_INPUT_PRICE_RATIO, (
        "kRatios in cpp/src/context_eviction.cpp and the rate card in "
        "src/gaia/llm/pricing.py differ; mirror the change in the same commit"
    )


def test_every_priced_model_has_a_ratio():
    assert set(CACHED_INPUT_PRICE_RATIO) == set(pricing.priced_ids())
    assert CACHED_INPUT_PRICE_RATIO["kimi-k3"] == 0.1


def test_the_tui_prices_every_model_as_python_does():
    doc = json.loads(TUI_PRICES.read_text(encoding="utf-8"))
    assert doc["as_of"] == pricing.PRICES_AS_OF
    tui = {
        model: (row["input_per_mtok"], row["cached_per_mtok"], row["output_per_mtok"])
        for model, row in doc["models"].items()
    }
    assert tui == {
        f"fireworks.{name}": pricing.rate_card(name) for name in pricing.priced_ids()
    }


def test_a_fast_tier_is_priced_but_not_offered_as_its_own_model():
    from gaia.llm.fireworks_known_models import offered_models

    assert pricing.price("glm-5p3-fast", 1_000_000, 0, 1_000_000) == 8.70
    assert "glm-5p3-fast" not in offered_models()
