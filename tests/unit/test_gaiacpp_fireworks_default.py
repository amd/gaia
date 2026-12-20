# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp's Fireworks default is GAIA's top recommended Fireworks model."""

import re
from pathlib import Path

from gaia.llm.recommended_models import RECOMMENDED_MODELS

_HEADER = (
    Path(__file__).resolve().parents[2] / "cpp" / "agents" / "gaiacpp" / "gaia_setup.h"
)


def test_gaiacpp_fireworks_default_matches_the_top_recommendation():
    match = re.search(r'kFireworksDefaultModel\s*=\s*"([^"]+)"', _HEADER.read_text())
    assert match, f"kFireworksDefaultModel not found in {_HEADER}"
    top = next(r.id for r in RECOMMENDED_MODELS if r.id.startswith("fireworks."))
    name = top.split(".", 1)[1].rsplit("/", 1)[-1]
    assert match.group(1) == f"accounts/fireworks/models/{name}"
