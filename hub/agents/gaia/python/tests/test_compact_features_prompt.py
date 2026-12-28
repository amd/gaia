# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A compact model is told which features it lacks, so it says so instead of improvising."""

from __future__ import annotations

import contextlib

import pytest
from gaia_reference.agent import GaiaAgent, GaiaAgentConfig

from gaia import harness_modes
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.llm.lemonade_client import LARGE_DEFAULT_MODEL_NAME, SMALL_DEFAULT_MODEL_NAME


@contextlib.contextmanager
def _agent(model_id):
    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("GAIA_MEMORY_DISABLED", "1")
            mp.delenv("GAIA_FAST", raising=False)
            mp.setenv(harness_modes.RAM_ENV, "64")
            mp.setattr(harness_modes, "AUTO_ROWS", harness_modes.shipped_auto_rows())
            mp.setattr(harness_modes, "MODELS", harness_modes.shipped_models())
            yield GaiaAgent(config=GaiaAgentConfig(silent_mode=True, model_id=model_id))
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


@pytest.mark.parametrize(
    ("model_id", "told"),
    [(SMALL_DEFAULT_MODEL_NAME, True), (LARGE_DEFAULT_MODEL_NAME, False)],
)
def test_only_a_compact_model_is_told_what_it_lacks(model_id, told):
    with _agent(model_id) as agent:
        prompt = agent._prompt_text()
        assert ("**NOT ON THIS MODEL:**" in prompt) is told
        assert ("email (reading the inbox" in prompt) is told
