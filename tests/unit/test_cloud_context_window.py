# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A cloud model's context window is the provider's, never Lemonade's 4096.

Lemonade v2026.42.1 lists a cloud model it has "loaded" with
``context_length: 4096`` and its real window in ``max_context_window``. The
payloads below are the ones captured from that Lemonade.
"""

from types import MethodType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gaia.agents.base import history
from gaia.agents.base.agent import Agent
from gaia.llm import context_choice
from gaia.llm.gateway import GatewayManager
from gaia.llm.lemonade_client import (
    GPU_CTX_SIZE,
    LemonadeClient,
    budget_for_ctx,
    catalog_context_window,
    cloud_model_info,
    record_cloud_models,
    truncation_budget,
)
from gaia.ui import turn_insights

CLOUD = "fireworks.deepseek-v4p1-flash"
WINDOW = 1048576

# The model in use: Lemonade "loaded" it, so context_length fell to 4096.
USED = {
    "id": CLOUD,
    "recipe": "cloud",
    "labels": ["tool-calling"],
    "context_length": 4096,
    "max_context_window": WINDOW,
}
# A variant never used: both fields carry the real window.
UNUSED = {
    "id": "fireworks.deepseek-v4p1-flash-spot",
    "recipe": "cloud",
    "labels": ["tool-calling"],
    "context_length": WINDOW,
    "max_context_window": WINDOW,
}
# A local model's context_length is the window it is configured at.
LOCAL = {
    "id": "Gemma-4-E4B-it-GGUF",
    "recipe": "llamacpp",
    "labels": [],
    "downloaded": True,
    "context_length": 65536,
    "max_context_window": 131072,
}


@pytest.fixture(autouse=True)
def cold_cache():
    record_cloud_models({"data": []})
    yield
    record_cloud_models({"data": []})


@pytest.mark.parametrize(
    "entry,expected",
    [
        (USED, WINDOW),
        (UNUSED, WINDOW),
        (LOCAL, 65536),
        # A cloud entry's context_length is a placeholder, never its window.
        ({"id": "amd.x", "recipe": "cloud", "context_length": 200000}, None),
        ({"id": "amd.x", "recipe": "cloud"}, None),
        # Same cloud rule as the provider list and the TUI: cloud_provider counts.
        (
            {
                "id": "fireworks.y",
                "recipe": "other",
                "cloud_provider": "fireworks",
                "context_length": 4096,
                "max_context_window": WINDOW,
            },
            WINDOW,
        ),
        ({"id": "local", "recipe": "llamacpp", "context_length": 0}, None),
    ],
)
def test_catalog_window(entry, expected):
    assert catalog_context_window(entry) == expected


def test_the_cloud_catalog_remembers_the_providers_window():
    record_cloud_models({"data": [USED, UNUSED, LOCAL]})
    assert cloud_model_info(CLOUD)["ctx_size"] == WINDOW
    assert cloud_model_info(UNUSED["id"])["ctx_size"] == WINDOW


def test_the_context_meter_shows_the_providers_window():
    record_cloud_models({"data": [USED]})
    agent = SimpleNamespace(
        model_id=CLOUD,
        system_prompt="You are GAIA.",
        _openai_tools=[],
        chat=SimpleNamespace(config=SimpleNamespace(max_tokens=1024)),
    )
    usage = turn_insights.measure_context(agent, [], CLOUD)
    assert usage["model_window"] == WINDOW
    # History is fitted to the provider's whole window.
    assert usage["window"] == WINDOW


def test_gateway_models_carry_the_providers_window():
    gateway_model = {**USED, "id": "amd.Claude-Opus-5"}
    client = MagicMock()
    client.list_models.return_value = {"data": [gateway_model]}
    (model,) = GatewayManager(client=client).list_models()
    assert model.ctx_size == WINDOW


def test_a_cloud_turn_is_never_budgeted_from_lemonades_4096():
    """History reads the provider's window, never the 4096 in context_length."""
    record_cloud_models({"data": [USED]})
    backend = MagicMock(spec=LemonadeClient)
    backend.cloud_model_provider.return_value = "fireworks"
    agent = SimpleNamespace(
        model_id=CLOUD,
        device=None,
        system_prompt="You are GAIA.",
        _openai_tools=[],
        chat=SimpleNamespace(
            llm_client=SimpleNamespace(_backend=backend),
            config=SimpleNamespace(max_tokens=8192),
        ),
    )
    agent._context_window_tokens = MethodType(Agent._context_window_tokens, agent)
    assert history.context_window(agent) == WINDOW
    assert history.history_budget(agent, "hi") > 4096 * 4
    assert Agent._truncation_budget(agent) == truncation_budget(None)
    assert Agent._truncation_budget(agent) != budget_for_ctx(4096)


@pytest.mark.parametrize("listed", [32768, 262144, 1048576, 10_000_000])
def test_a_cloud_window_is_used_as_listed_however_large(listed):
    record_cloud_models({"data": [{**USED, "max_context_window": listed}]})
    assert history.cloud_context_window(CLOUD) == listed
    # History takes at most half, so the reply always keeps the other half.
    assert history.relayed_history_budget(CLOUD, "hi", cloud=True) <= listed // 2


@pytest.mark.parametrize("listed", [0, -1, None, True, "1048576", 1.5e6])
def test_an_unusable_cloud_window_gets_the_default(listed):
    entry = {**USED, "max_context_window": listed}
    if listed is None:
        del entry["max_context_window"]
    record_cloud_models({"data": [entry]})
    assert history.cloud_context_window(CLOUD) == context_choice.CLOUD_DEFAULT_CTX


def test_an_unlisted_cloud_model_gets_the_default():
    assert history.cloud_context_window("fireworks.never-listed") == (
        context_choice.CLOUD_DEFAULT_CTX
    )


def test_a_cloud_model_the_catalogue_lists_no_window_for_gets_the_default():
    """Lemonade lists some provider models with only context_length 4096."""
    venice = {
        "id": "venice.e2ee-deepseek-v4-1-flash-1017-abliterated",
        "recipe": "cloud",
        "cloud_provider": "venice",
        "labels": ["cloud", "chat"],
        "context_length": 4096,
    }
    record_cloud_models({"data": [venice]})
    assert (
        history.cloud_context_window(venice["id"]) == context_choice.CLOUD_DEFAULT_CTX
    )
    assert (
        history.relayed_history_budget(venice["id"], "hi", cloud=True)
        > GPU_CTX_SIZE // 2
    ), "more history than the old fixed 64K window allowed"
