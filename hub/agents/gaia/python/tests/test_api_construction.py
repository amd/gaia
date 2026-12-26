# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Verify the native API constructor and environment overrides together."""

from __future__ import annotations

import importlib
import inspect

import pytest

from gaia.api.agent_registry import AGENT_MODELS, AgentRegistry, _apply_env_overrides
from gaia.api.native_agent import NativeApiAgent
from gaia.api.sse_handler import SSEOutputHandler

MODEL_ID = "gaia"


def test_get_agent_builds_the_flagship_and_installs_the_sse_handler(monkeypatch):
    monkeypatch.setattr("gaia.api.agent_registry.api_unavailable_reason", lambda: None)
    agent = AgentRegistry().get_agent(MODEL_ID)
    assert isinstance(agent, NativeApiAgent)
    assert isinstance(agent.output_handler, SSEOutputHandler)


def test_registry_class_path_resolves_to_this_agent():
    """The other half of the contract: the dotted path the registry imports.

    ``get_agent`` folds a stale path's ``ImportError`` into a generic "agent not
    available" ``ValueError``, so a package or class rename surfaces as a
    runtime 500 rather than anything CI notices.
    """
    class_path = AGENT_MODELS[MODEL_ID]["class_name"]
    module_path, class_name = class_path.rsplit(".", 1)
    resolved = getattr(importlib.import_module(module_path), class_name, None)

    assert resolved is NativeApiAgent, (
        f"AGENT_MODELS['{MODEL_ID}']['class_name'] is {class_path!r}, which no "
        "longer resolves to gaia.api.native_agent.NativeApiAgent."
    )


def test_debug_env_overrides_stay_within_the_config_fields():
    """``gaia api start --debug`` injects extra keywords; they must be fields too.

    ``_apply_env_overrides`` adds ``debug``/``silent_mode``/``show_prompts``/
    ``streaming`` to ``init_params`` when the API server is started with those
    flags. They reach the constructor exactly like ``output_handler`` does, so
    that path deserves the same gate — it only runs at import, which is why it
    is re-invoked here instead of monkeypatching the environment alone.
    """
    declared = set(inspect.signature(NativeApiAgent).parameters)
    assert "output_handler" in declared

    init_params = AGENT_MODELS[MODEL_ID]["init_params"]
    saved = dict(init_params)
    try:
        with pytest.MonkeyPatch.context() as mp:
            for var in (
                "GAIA_API_DEBUG",
                "GAIA_API_SHOW_PROMPTS",
                "GAIA_API_STREAMING",
            ):
                mp.setenv(var, "1")
            _apply_env_overrides()
        applied = dict(init_params)
        undeclared = sorted(set(applied) - declared)
    finally:
        init_params.clear()
        init_params.update(saved)

    # Asserted by VALUE, not by key presence. ``streaming`` and ``silent_mode``
    # are already keys of AGENT_MODELS' init_params, so every key-based check —
    # a diff against the pre-call state or a subset test — stays green when
    # GAIA_API_STREAMING stops being read. Only the value moves.
    expected = {
        "debug": True,
        "show_prompts": True,
        "streaming": True,
        "silent_mode": False,
    }
    dead = sorted(k for k, v in expected.items() if applied.get(k) != v)
    assert not dead, (
        f"_apply_env_overrides did not apply every flag: {dead}. Expected "
        f"{expected}, got { {k: applied.get(k) for k in expected} }."
    )
    assert not undeclared, (
        f"init_params keys absent from NativeApiAgent: {undeclared}. get_agent "
        "passes each one as a keyword, so this is a TypeError per request."
    )
