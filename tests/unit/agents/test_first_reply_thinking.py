"""The 2B thinks on a turn's first reply only; every other model and step is unchanged."""

from types import SimpleNamespace

import pytest

from gaia.agents.base.agent import FIRST_REPLY_THINKING_TOKENS, Agent
from gaia.llm.lemonade_client import (
    SMALL_DEFAULT_MODEL_NAME,
    TINY_DEFAULT_MODEL_NAME,
    find_model_requirement,
)


class _Agent(Agent):
    def _register_tools(self):
        pass


def _agent(model):
    agent = object.__new__(_Agent)
    agent.chat = SimpleNamespace(effective_model=model)
    agent._thinking_cut_off = False
    agent._thinking_cut_offs = 0
    agent._first_reply_done = False
    agent.max_output_tokens = 8192
    agent._time_capped_output_tokens = lambda cap: cap
    return agent


def _thinks(kwargs):
    return (kwargs.get("chat_template_kwargs") or {}).get("enable_thinking")


def test_the_2b_thinks_on_the_first_reply_only():
    agent = _agent(TINY_DEFAULT_MODEL_NAME)
    assert agent._max_output_tokens() == FIRST_REPLY_THINKING_TOKENS
    assert _thinks(agent._reasoning_request_kwargs()) is True
    assert agent._max_output_tokens() == 8192
    assert _thinks(agent._reasoning_request_kwargs()) is None


@pytest.mark.parametrize(
    "model", [SMALL_DEFAULT_MODEL_NAME, "Gemma-4-E4B-it-GGUF", "Qwen4-35B-A3B-GGUF"]
)
def test_other_models_are_unchanged(model):
    agent = _agent(model)
    assert agent._max_output_tokens() == 8192
    assert _thinks(agent._reasoning_request_kwargs()) is None


def test_no_thinking_after_a_reply_cut_off_in_its_thinking():
    agent = _agent(TINY_DEFAULT_MODEL_NAME)
    agent._thinking_cut_offs = 1
    assert _thinks(agent._reasoning_request_kwargs()) is None


def test_a_call_outside_a_turn_never_thinks():
    agent = _agent(TINY_DEFAULT_MODEL_NAME)
    del agent._first_reply_done
    assert _thinks(agent._reasoning_request_kwargs()) is None


def test_a_chosen_reasoning_effort_is_kept_beside_the_switch():
    agent = _agent(TINY_DEFAULT_MODEL_NAME)
    agent.reasoning_effort_kwargs = lambda: {
        "chat_template_kwargs": {"reasoning_effort": "low"}
    }
    assert agent._reasoning_request_kwargs()["chat_template_kwargs"] == {
        "reasoning_effort": "low",
        "enable_thinking": True,
    }


def test_only_2b_entries_think_on_the_first_reply():
    assert find_model_requirement(TINY_DEFAULT_MODEL_NAME).think_first_reply is True
    assert find_model_requirement(SMALL_DEFAULT_MODEL_NAME).think_first_reply is False


def test_midturn_followup_gets_a_fresh_thinking_reply():
    import queue

    agent = _agent(TINY_DEFAULT_MODEL_NAME)
    agent._followup_queue = queue.Queue()
    agent.console = SimpleNamespace(print_info=lambda *_a, **_kw: None)
    agent._with_long_message_file = lambda framed, raw=None: framed

    assert _thinks(agent._reasoning_request_kwargs()) is True
    assert _thinks(agent._reasoning_request_kwargs()) is None

    agent._followup_queue.put("also compare ethereum and give a verdict")
    messages, conversation = [], []
    assert agent._drain_followups(messages, conversation) == 1
    assert _thinks(agent._reasoning_request_kwargs()) is True
    assert _thinks(agent._reasoning_request_kwargs()) is None


def test_midturn_followup_stays_non_thinking_after_a_cut_off():
    import queue

    agent = _agent(TINY_DEFAULT_MODEL_NAME)
    agent._followup_queue = queue.Queue()
    agent.console = SimpleNamespace(print_info=lambda *_a, **_kw: None)
    agent._with_long_message_file = lambda framed, raw=None: framed
    agent._thinking_cut_offs = 1

    agent._followup_queue.put("also compare ethereum")
    assert agent._drain_followups([], []) == 1
    assert _thinks(agent._reasoning_request_kwargs()) is None


def test_the_2b_thinks_once_on_first_tool_failure_only(monkeypatch):
    import json
    from unittest.mock import MagicMock, patch

    from gaia.agents.base.tools import tool

    monkeypatch.setenv("GAIA_AGENT_VERIFY_EDITS", "0")

    class _RecoveryAgent(Agent):
        def _get_system_prompt(self) -> str:
            return "You are a test agent."

        def _register_tools(self) -> None:
            @tool
            def flaky_lookup(query: str) -> dict:
                """Look up a query."""
                return {"status": "error", "error": f"rate limited: {query}"}

    seen_thinking = []
    replies = iter(
        [
            json.dumps(
                {
                    "thought": "try lookup",
                    "goal": "look up",
                    "tool": "flaky_lookup",
                    "tool_args": {"query": "a"},
                }
            ),
            json.dumps(
                {
                    "thought": "try again",
                    "goal": "recover",
                    "tool": "flaky_lookup",
                    "tool_args": {"query": "b"},
                }
            ),
            json.dumps({"thought": "give up", "answer": "Could not reach search."}),
        ]
    )

    def _fake_send(*_args, **kwargs):
        seen_thinking.append(_thinks(kwargs))
        return SimpleNamespace(
            text=next(replies), stats=None, finish_reason="stop", tool_calls=None
        )

    with patch("gaia.agents.base.agent.AgentSDK") as mock_sdk_cls:
        mock_sdk = MagicMock()
        mock_sdk.effective_model = TINY_DEFAULT_MODEL_NAME
        mock_sdk.send_messages.side_effect = _fake_send
        mock_sdk_cls.return_value = mock_sdk
        agent = _RecoveryAgent(silent_mode=True, skip_lemonade=True, max_steps=6)
        agent.streaming = False
        result = agent.process_query("look up benchmarks")

    assert result["result"] == "Could not reach search."
    assert seen_thinking == [True, True, None]
