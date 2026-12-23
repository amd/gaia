# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The token limits ``/v1/models`` reports follow the model that will answer."""

import pytest

from gaia.agents.base.agent import Agent
from gaia.api.agent_registry import AgentRegistry
from gaia.llm import lemonade_client
from gaia.llm.lemonade_client import LemonadeClient

LOCAL = "Gemma-4-E4B-it-GGUF"


@pytest.fixture
def limits(monkeypatch):
    """``(max_input_tokens, max_output_tokens)`` listed when *model* is the default."""

    def read(model, *, window=65536, users_window=None):
        monkeypatch.setattr(
            lemonade_client, "resolve_default_chat_model", lambda: model
        )
        monkeypatch.setattr(
            lemonade_client, "resolve_ctx_size", lambda model=None, device=None: window
        )
        monkeypatch.setattr(
            LemonadeClient, "users_server_window", lambda self, model: users_window
        )
        monkeypatch.setattr(AgentRegistry, "_load_agent_class", lambda self, p: Agent)
        (entry,) = AgentRegistry().list_models()
        return entry["max_input_tokens"], entry["max_output_tokens"]

    return read


@pytest.mark.parametrize(
    "window, expected",
    [(32768, (16384, 8192)), (65536, (32768, 16384)), (262144, (131072, 32768))],
)
def test_local_limits_follow_the_window(limits, window, expected):
    assert limits(LOCAL, window=window) == expected


def test_the_users_own_server_limits_by_what_it_loaded(limits):
    assert limits(LOCAL, window=131072, users_window=32768) == (16384, 8192)


def test_cloud_limits_follow_the_provider_window(limits, monkeypatch):
    from gaia.agents.base import history

    monkeypatch.setattr(history, "cloud_context_window", lambda model: 262144)
    assert limits("fireworks.kimi-k2") == (131072, 32768)


def test_an_unreadable_window_still_lists_the_model(limits, monkeypatch, caplog):
    def refuse(self, model):
        raise lemonade_client.LemonadeClientError("does not fit this PC")

    limits(LOCAL)
    monkeypatch.setattr(LemonadeClient, "users_server_window", refuse)
    (entry,) = AgentRegistry().list_models()
    assert (entry["max_input_tokens"], entry["max_output_tokens"]) == (8192, 4096)
    assert "does not fit this PC" in caplog.text
