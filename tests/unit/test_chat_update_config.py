# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``AgentSDK.update_config`` reaches the client that sends the messages."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from gaia.chat.sdk import AgentConfig, AgentSDK

OLD = "http://old:8000/api/v1"
NEW = "http://new:9000/api/v1"


@pytest.fixture
def create_client():
    with patch("gaia.chat.sdk.create_client", side_effect=lambda **_: Mock()) as create:
        yield create


@pytest.mark.parametrize(
    "change, expected",
    [
        ({"base_url": NEW}, {"base_url": NEW, "model": "local"}),
        ({"use_claude": True}, {"use_claude": True, "model": "claude-test"}),
        ({"model": "amd.Claude-Test"}, {"model": "amd.Claude-Test"}),
    ],
)
def test_change_of_server_provider_or_model_builds_a_new_client(
    create_client, change, expected
):
    chat = AgentSDK(AgentConfig(model="local", claude_model="claude-test"))
    old_client = chat.llm_client

    chat.update_config(**change)

    assert chat.llm_client is not old_client
    assert expected.items() <= create_client.call_args.kwargs.items()


def test_after_turning_claude_off_messages_go_to_the_local_server(create_client):
    claude, local = Mock(), Mock()
    local.generate.return_value = "local answer"
    create_client.side_effect = [claude, local]
    chat = AgentSDK(AgentConfig(model="local", use_claude=True))

    chat.update_config(use_claude=False)

    assert chat.send("hello").text == "local answer"
    assert local.generate.call_args.kwargs["model"] == "local"
    claude.generate.assert_not_called()


def test_other_changes_keep_the_client(create_client):
    chat = AgentSDK(AgentConfig(base_url=OLD))
    chat.update_config(base_url=OLD, max_tokens=99, system_prompt="Be brief.")
    create_client.assert_called_once()
    assert chat.config.max_tokens == 99


def test_failed_client_leaves_the_chat_as_it_was(create_client):
    chat = AgentSDK(AgentConfig(max_tokens=10))
    old_client = chat.llm_client
    create_client.side_effect = ValueError("ANTHROPIC_API_KEY not found")

    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        chat.update_config(use_claude=True, max_tokens=99)

    assert chat.llm_client is old_client
    assert (chat.config.use_claude, chat.config.max_tokens) == (False, 10)


def test_bad_history_length_leaves_the_chat_as_it_was(create_client):
    chat = AgentSDK(AgentConfig(base_url=OLD))
    old_client = chat.llm_client

    with pytest.raises(ValueError):
        chat.update_config(base_url=NEW, max_history_length=-1)

    assert chat.llm_client is old_client
    assert chat.config.base_url == OLD


def test_unknown_field_is_refused_and_nothing_changes(create_client):
    chat = AgentSDK(AgentConfig(max_tokens=10))
    with pytest.raises(TypeError, match="base_ulr"):
        chat.update_config(max_tokens=99, base_ulr=NEW)
    assert chat.config.max_tokens == 10


@pytest.mark.parametrize("change", [{"base_url": NEW}, {"use_claude": True}])
def test_given_client_is_never_replaced(create_client, change):
    client = Mock()
    chat = AgentSDK(AgentConfig(model="local"), llm_client=client)

    with pytest.raises(ValueError, match="its own llm_client"):
        chat.update_config(**change)
    chat.update_config(model="other")

    assert chat.llm_client is client
    assert chat.effective_model == "other"
    create_client.assert_not_called()


def _with_documents(chat, base_url):
    embedder = Mock()
    chat.rag = SimpleNamespace(
        config=SimpleNamespace(base_url=base_url),
        chat=AgentSDK(AgentConfig(base_url=base_url)),
        llm_client=embedder,
        embedder=embedder,
        _reranking_checked=True,
    )
    return chat.rag


def test_document_search_follows_the_chat(create_client):
    chat = AgentSDK(AgentConfig(base_url=OLD))
    rag = _with_documents(chat, OLD)

    chat.update_config(base_url=NEW)

    assert rag.config.base_url == rag.chat.config.base_url == NEW
    assert rag.llm_client is None and rag.embedder is None


def test_reranker_is_looked_up_again_on_the_new_server(create_client):
    chat = AgentSDK(AgentConfig(base_url=OLD))
    rag = _with_documents(chat, OLD)
    chat.update_config(base_url=NEW)
    assert rag._reranking_checked is False


def test_document_search_with_its_own_server_stays_there(create_client):
    own = "http://rag:8000/api/v1"
    chat = AgentSDK(AgentConfig(base_url=OLD))
    rag = _with_documents(chat, own)
    embedder = rag.embedder

    chat.update_config(base_url=NEW)

    assert rag.config.base_url == rag.chat.config.base_url == own
    assert rag.embedder is embedder
    assert rag._reranking_checked is True


def test_failed_document_client_leaves_the_chat_as_it_was(create_client):
    chat = AgentSDK(AgentConfig(base_url=OLD, max_tokens=10))
    rag = _with_documents(chat, OLD)
    old_client, embedder = chat.llm_client, rag.embedder
    create_client.side_effect = [Mock(), ValueError("bad address")]

    with pytest.raises(ValueError, match="bad address"):
        chat.update_config(base_url=NEW, max_tokens=99)

    assert chat.llm_client is old_client
    assert (chat.config.base_url, chat.config.max_tokens) == (OLD, 10)
    assert rag.config.base_url == rag.chat.config.base_url == OLD
    assert rag.embedder is embedder
    assert rag._reranking_checked is True


@pytest.fixture
def enable_rag(create_client):
    """Run the real ``enable_rag`` with a stand-in for document search."""

    def stand_in(config):
        chat = AgentSDK(AgentConfig(model=config.model, base_url=config.base_url))
        return SimpleNamespace(config=config, chat=chat, llm_client=None, embedder=None)

    def enable(chat, **kwargs):
        with patch("gaia.rag.sdk.RAGSDK", side_effect=stand_in):
            chat.enable_rag(**kwargs)
        return chat.rag

    return enable


def test_document_search_takes_the_new_model(create_client, enable_rag):
    chat = AgentSDK(AgentConfig(model="a", base_url=OLD))
    rag = enable_rag(chat)

    chat.update_config(base_url=NEW, model="b")

    assert rag.config.model == rag.chat.effective_model == "b"
    built = create_client.call_args.kwargs
    assert (built["base_url"], built["model"]) == (NEW, "b")


def test_document_search_given_a_server_stays_when_the_chat_passes_it(enable_rag):
    own = "http://rag:8000/api/v1"
    chat = AgentSDK(AgentConfig(base_url=OLD))
    rag = enable_rag(chat, base_url=own)

    chat.update_config(base_url=own)
    chat.update_config(base_url=NEW)

    assert rag.config.base_url == rag.chat.config.base_url == own
