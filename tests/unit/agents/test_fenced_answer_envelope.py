# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A reply that is only a fenced ``thought``/``answer`` envelope is its answer.

Fenced JSON the user asked for is delivered exactly as the model wrote it.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import _TOOL_REGISTRY

_ANSWER = (
    'Your "Ryzen AI" PC can run a 30B model.\n\n### Setup\n\n```sh\ngaia init\n```'
)
_ENVELOPE = json.dumps({"thought": "I have it.", "goal": "advise", "answer": _ANSWER})


class _Agent(Agent):
    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        pass

    def _create_console(self):
        from gaia.agents.base.console import AgentConsole

        return AgentConsole()


@pytest.fixture
def agent(tmp_path, monkeypatch):
    snapshot = dict(_TOOL_REGISTRY)
    monkeypatch.chdir(tmp_path)
    with patch("gaia.agents.base.agent.AgentSDK"):
        made = _Agent(silent_mode=True, skip_lemonade=True)
    made.streaming = False
    yield made
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(snapshot)


@pytest.mark.parametrize(
    "reply",
    [
        _ENVELOPE,
        f"```json\n{_ENVELOPE}\n```",
        f"```\n{_ENVELOPE}\n```\n",
        # Raw newlines inside the string, which strict JSON rejects.
        "```json\n" + _ENVELOPE.replace("\\n", "\n") + "\n```",
    ],
)
def test_the_envelope_is_unwrapped_with_or_without_a_fence(agent, reply):
    parsed = agent._parse_llm_response(reply)

    assert parsed == {"thought": "I have it.", "goal": "advise", "answer": _ANSWER}


def test_empty_action_fields_do_not_hide_the_answer(agent):
    body = json.dumps({"thought": "t", "tool": None, "plan": [], "answer": "ok"})

    parsed = agent._parse_llm_response(f"```json\n{body}\n```")

    assert parsed["answer"] == "ok"
    assert "tool" not in parsed


def test_a_fenced_number_is_answered_as_text(agent):
    parsed = agent._parse_llm_response('```json\n{"thought": "t", "answer": 42}\n```')

    assert parsed["answer"] == "42"


@pytest.mark.parametrize(
    "reply",
    [
        '```json\n{"owner": "Ada", "budget": 4200}\n```',
        '```json\n{"question": "6x7?", "answer": "42"}\n```',
        '```json\n{"thought": "t", "answer": "42", "score": 3}\n```',
        'The reply format:\n```json\n{"thought": "t", "answer": "42"}\n```',
        '```json\n{"thought": "t", "answer": "42"}\n```\nThat is the format.',
        '```json\n{"thought": "t", "answer": "a"}\n```\n'
        '```json\n{"thought": "t", "answer": "b"}\n```',
        "```json\n{broken}\n```",
    ],
)
def test_other_fenced_json_is_left_as_written(agent, reply):
    assert agent._parse_llm_response(reply) == {
        "thought": "",
        "goal": "",
        "answer": reply,
    }


def test_a_fenced_tool_call_still_wins_over_its_answer(agent):
    body = json.dumps(
        {"thought": "t", "tool": "lookup", "tool_args": {"k": 1}, "answer": "Looking."}
    )

    parsed = agent._parse_llm_response(f"```json\n{body}\n```")

    assert parsed["tool"] == "lookup"
    assert parsed["tool_args"] == {"k": 1}


def test_the_turn_ends_with_the_readable_answer(agent):
    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(
        return_value=SimpleNamespace(text=f"```json\n{_ENVELOPE}\n```", stats={})
    )
    agent.chat = chat

    result = agent.process_query("What size LLM can I run?")

    assert result["status"] == "success"
    assert result["result"] == _ANSWER
