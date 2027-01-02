# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Tests for how AgentConfig, base_url above all, reaches the LLM client and sessions."""

from dataclasses import fields, replace
from unittest.mock import MagicMock, patch

from gaia.chat.sdk import AgentConfig, AgentSDK, AgentSession


def test_agent_config_base_url_default_is_none():
    """AgentConfig default base_url is None (defers to env var / LLM factory)."""
    config = AgentConfig()
    assert config.base_url is None


def test_agent_config_base_url_custom():
    """AgentConfig accepts a custom base_url."""
    config = AgentConfig(base_url="http://remote:9000/api/v1")
    assert config.base_url == "http://remote:9000/api/v1"


def test_agent_sdk_passes_none_base_url_to_create_client():
    """AgentSDK forwards base_url=None to create_client when using default config."""
    with patch("gaia.chat.sdk.create_client") as mock_create:
        mock_create.return_value = MagicMock()
        AgentSDK(AgentConfig())
        call_kwargs = mock_create.call_args[1]
        assert "base_url" in call_kwargs
        assert call_kwargs["base_url"] is None


def test_agent_sdk_passes_custom_base_url_to_create_client():
    """AgentSDK forwards a custom base_url to create_client."""
    with patch("gaia.chat.sdk.create_client") as mock_create:
        mock_create.return_value = MagicMock()
        AgentSDK(AgentConfig(base_url="http://custom:8888/api/v1"))
        call_kwargs = mock_create.call_args[1]
        assert call_kwargs["base_url"] == "http://custom:8888/api/v1"


def _defaults():
    """A config where every field differs from what AgentConfig() would give."""
    return AgentConfig(
        model="custom-model",
        max_tokens=77,
        temperature=0.1,
        top_p=0.5,
        system_prompt="Be brief.",
        max_history_length=9,
        show_stats=True,
        logging_level="DEBUG",
        use_claude=True,
        use_local_llm=False,
        claude_model="custom-claude",
        base_url="http://custom:8888/api/v1",
        assistant_name="helper",
    )


def test_session_keeps_every_default_config_field():
    """A new field that _defaults() doesn't set fails here instead of being dropped."""
    defaults = _defaults()
    plain = AgentConfig()
    for f in fields(AgentConfig):
        assert getattr(defaults, f.name) != getattr(plain, f.name), f.name
    with patch("gaia.chat.sdk.create_client") as mock_create:
        session = AgentSession(defaults).create_session("s")
    assert session.config == defaults
    call_kwargs = mock_create.call_args[1]
    assert call_kwargs["base_url"] == "http://custom:8888/api/v1"
    assert call_kwargs["model"] == "custom-claude"


def test_session_overrides_accept_any_config_field():
    """Overrides apply to that session only; the shared defaults stay as they were."""
    defaults = _defaults()
    sessions = AgentSession(defaults)
    with patch("gaia.chat.sdk.create_client"):
        session = sessions.create_session(
            "s", base_url="http://other:9000/api/v1", temperature=0.0
        )
    assert session.config == replace(
        defaults, base_url="http://other:9000/api/v1", temperature=0.0
    )
    assert sessions.default_config == _defaults()
