# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Tests for TalkConfig mic_threshold and AudioClient configuration threading."""

from unittest.mock import MagicMock, patch

import pytest

from gaia.audio.audio_client import AudioClient
from gaia.llm.providers.claude import DEFAULT_CLAUDE_MODEL
from gaia.talk.sdk import TalkConfig, TalkSDK


def test_talk_config_mic_threshold_default():
    """TalkConfig default mic_threshold is 0.003."""
    config = TalkConfig()
    assert config.mic_threshold == 0.003


def test_talk_config_mic_threshold_custom():
    """TalkConfig accepts a custom mic_threshold."""
    config = TalkConfig(mic_threshold=0.01)
    assert config.mic_threshold == 0.01


def test_talk_sdk_passes_mic_threshold_to_audio_client():
    """TalkSDK passes mic_threshold from TalkConfig through to AudioClient."""
    with (
        patch("gaia.talk.sdk.AudioClient") as MockAudioClient,
        patch("gaia.talk.sdk.AgentSDK"),
    ):
        MockAudioClient.return_value = MagicMock()
        config = TalkConfig(mic_threshold=0.007, enable_tts=False)
        TalkSDK(config)
        call_kwargs = MockAudioClient.call_args[1]
        assert call_kwargs["mic_threshold"] == 0.007


def test_audio_client_stores_mic_threshold():
    """AudioClient stores a custom mic_threshold attribute."""
    with patch("gaia.audio.audio_client.create_client"):
        client = AudioClient(mic_threshold=0.005)
        assert client.mic_threshold == 0.005


def test_audio_client_default_mic_threshold():
    """AudioClient default mic_threshold is 0.003."""
    with patch("gaia.audio.audio_client.create_client"):
        client = AudioClient()
        assert client.mic_threshold == 0.003


def test_talk_sdk_threads_backend_selection_to_both_clients():
    """model, claude_model and base_url reach AgentSDK and AudioClient."""
    with (
        patch("gaia.talk.sdk.AudioClient") as MockAudioClient,
        patch("gaia.talk.sdk.AgentSDK") as MockAgentSDK,
    ):
        TalkSDK(
            TalkConfig(
                model="local-m",
                max_tokens=9,
                use_claude=True,
                claude_model="claude-x",
                base_url="http://h:1/api/v1",
                show_stats=True,
                enable_tts=False,
            )
        )
        chat_config = MockAgentSDK.call_args[0][0]
        assert chat_config.model == "local-m"
        assert chat_config.max_tokens == 9
        assert chat_config.use_claude is True
        assert chat_config.claude_model == "claude-x"
        assert chat_config.base_url == "http://h:1/api/v1"
        assert chat_config.show_stats is True

        audio_kwargs = MockAudioClient.call_args[1]
        assert audio_kwargs["model"] == "local-m"
        assert audio_kwargs["claude_model"] == "claude-x"
        assert audio_kwargs["base_url"] == "http://h:1/api/v1"


def test_audio_client_passes_model_and_base_url_to_provider():
    with patch("gaia.audio.audio_client.create_client") as mock_create:
        AudioClient(model="local-m", base_url="http://h:1/api/v1")
        kwargs = mock_create.call_args[1]
        assert kwargs["model"] == "local-m"
        assert kwargs["base_url"] == "http://h:1/api/v1"


def test_audio_client_uses_claude_model_with_claude():
    with patch("gaia.audio.audio_client.create_client") as mock_create:
        AudioClient(use_claude=True, model="local-m", claude_model="claude-x")
        assert mock_create.call_args[1]["model"] == "claude-x"


def test_claude_model_defaults_match_the_provider_default():
    """TalkConfig and AudioClient default to the Claude provider's model."""
    assert TalkConfig().claude_model == DEFAULT_CLAUDE_MODEL
    with patch("gaia.audio.audio_client.create_client") as mock_create:
        AudioClient(use_claude=True)
        assert mock_create.call_args[1]["model"] == DEFAULT_CLAUDE_MODEL


def test_agent_sdk_passes_model_and_base_url_to_provider():
    """The conversation client is built with the model and URL talk hands it."""
    from gaia.chat.sdk import AgentConfig, AgentSDK

    with patch("gaia.chat.sdk.create_client") as mock_create:
        AgentSDK(AgentConfig(model="local-m", base_url="http://h:1/api/v1"))
        kwargs = mock_create.call_args[1]
        assert kwargs["model"] == "local-m"
        assert kwargs["base_url"] == "http://h:1/api/v1"


@pytest.fixture
def talk():
    with patch("gaia.talk.sdk.AudioClient"), patch("gaia.chat.sdk.create_client"):
        yield TalkSDK(TalkConfig(base_url="http://old:1/api/v1", enable_tts=False))


def test_update_config_reaches_the_chat_and_the_speech_server(talk):
    """Every setting TalkConfig shares with the chat is passed on."""
    shared = {
        "model": "m",
        "max_tokens": 77,
        "system_prompt": "Be brief.",
        "max_history_length": 9,
        "assistant_name": "helper",
        "use_claude": True,
        "claude_model": "claude-x",
        "base_url": "http://new:1/api/v1",
        "show_stats": True,
        "logging_level": "DEBUG",
    }
    chat = talk.chat_sdk

    talk.update_config(**shared, silence_threshold=2.0)

    assert {key: getattr(chat.config, key) for key in shared} == shared
    assert {key: getattr(talk.config, key) for key in shared} == shared
    assert talk.audio_client.base_url == "http://new:1/api/v1"
    assert talk.audio_client.silence_threshold == 2.0

    talk.update_config(use_claude=False)
    assert chat.config.use_claude is False


def test_voice_only_change_leaves_the_chat_alone(talk):
    with patch.object(talk.chat_sdk, "update_config") as update:
        talk.update_config(silence_threshold=2.0, enable_tts=True)
    update.assert_not_called()
    assert talk.config.silence_threshold == 2.0


def test_refused_change_leaves_voice_settings_as_they_were(talk):
    talk.audio_client.silence_threshold = 0.5
    with patch("gaia.chat.sdk.create_client", side_effect=ValueError("no API key")):
        with pytest.raises(ValueError, match="no API key"):
            talk.update_config(use_claude=True, silence_threshold=2.0)
    assert talk.config.use_claude is talk.chat_sdk.config.use_claude is False
    assert talk.config.silence_threshold == 0.5
    assert talk.audio_client.silence_threshold == 0.5


def test_misspelled_setting_is_refused_and_nothing_changes(talk):
    with pytest.raises(TypeError, match="base_ulr"):
        talk.update_config(silence_threshold=2.0, base_ulr="http://new:1/api/v1")
    assert talk.config.silence_threshold == 0.5
