# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A model can write any JSON value in any field of its reply.

The loop reads ``thought`` as text, ``tool`` as a name and ``plan`` as steps.
A reply that puts a number, a list or an object there must end as an answer or
a retry on every host, never as an exception out of ``process_query``.
"""

import json
import os
import random

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import tool
from gaia.testing import ScriptedLLMClient, create_test_agent

# Mutated replies per fuzz test. GAIA_FUZZ_SEEDS=40000 is a deeper local sweep.
FUZZ_REPLIES = int(os.environ.get("GAIA_FUZZ_SEEDS", "4000"))


class _OrderAgent(Agent):
    def __init__(self, **kwargs):
        kwargs.setdefault("model_id", "scripted-model")
        kwargs.setdefault("max_steps", 6)
        super().__init__(**kwargs)

    def _get_system_prompt(self) -> str:
        return "You answer questions about orders."

    def _register_tools(self) -> None:
        local = {}

        @tool(registry=local)
        def get_order(order_number: str) -> dict:
            """Look up an order by its number."""
            return {"status": "shipped", "order": order_number}

        self._instance_tools = local


def _agent(model=None, native=False, **kwargs):
    agent = create_test_agent(
        _OrderAgent, llm_client=model or ScriptedLLMClient(), **kwargs
    )
    agent._uses_native_tool_calls = lambda: native
    return agent


CALL = '"tool": "get_order", "tool_args": {"order_number": "1"}'
WRONG_TYPES = [
    '{"thought": "t", ' + CALL + ', "answer": true}',
    '{"thought": "t", ' + CALL + ', "answer": 5}',
    '{"thought": "t", ' + CALL + ', "answer": {"a": 1}}',
    '{"thought": "t", "plan": [{' + CALL + '}], "answer": ["x"]}',
    '{"__tool_calls__": 5}',
    '{"__tool_calls__": {"a": 1}}',
    '{"__tool_calls__": "get_order"}',
    '{"__tool_calls__": [5]}',
    '{"__tool_calls__": [{"function": {"name": "get_order", "arguments": 5}}]}',
    '{"__tool_calls__": [{"function": {"name": "get_order", "arguments": [1]}}]}',
    '{"__tool_calls__": [{"function": {"name": 5, "arguments": "{}"}}]}',
    '{"thought": "t", "tool_calls": 5}',
    '{"thought": "t", "tool_calls": [5]}',
    '{"thought": "t", "tool_calls": [{"tool_args": {}}]}',
    '{"thought": "t", "tool_calls": [{"name": 5, "tool_args": {}}]}',
    '{"thought": null, "goal": null, "tool": null, "answer": "ok"}',
    '{"thought": "t", "tool": 5, "tool_args": {}}',
    '{"thought": "t", "tool": ["get_order"], "tool_args": {}}',
    '{"thought": "t", "tool": {"name": "get_order"}, "tool_args": {}}',
    '{"thought": "t", "tool": "get_order", "tool_args": "x"}',
    '{"thought": "t", "tool": "get_order", "tool_args": [1]}',
    '{"thought": 5, "answer": "ok"}',
    '{"thought": ["a", "b"], "answer": "ok"}',
    '{"thought": {"a": 1}, ' + CALL + "}",
    '{"goal": {"a": 1}, "answer": "ok"}',
    '{"goal": 7, ' + CALL + "}",
    '{"thought": "t", "plan": 5, ' + CALL + "}",
    '{"thought": "t", "plan": [5, null, "x"]}',
    '{"thought": "t", "plan": [{"tool": 5}]}',
    '{"thought": "t", "plan": [{"tool": "get_order", "tool_args": "x"}]}',
    '{"thought": "t", "plan": [[{"tool": "get_order"}]]}',
    '{"thought": "t", "needs_plan": "yes"}',
    '{"thought": "t", "needs_plan": {"a": 1}}',
]


@pytest.mark.parametrize("host", ["conversation", "workspace"])
@pytest.mark.parametrize("native", [True, False], ids=["native", "text"])
@pytest.mark.parametrize("reply", WRONG_TYPES)
def test_a_field_of_the_wrong_type_ends_as_an_answer_or_a_retry(host, native, reply):
    model = ScriptedLLMClient()
    model.push(say=reply)
    for _ in range(12):
        model.push(say="Here is the answer.")

    result = _agent(model, native, host=host).process_query("Where is it?")

    assert result["status"] in ("success", "incomplete", "failed")
    assert isinstance(result["result"], str)
    assert model.call_count <= 12, "the loop kept calling the model"


def test_text_fields_that_arrive_as_other_types_are_kept_as_their_text():
    agent = _agent()

    parsed = agent._parse_llm_response(
        '{"thought": {"step": 1}, "goal": 7, "answer": "ok"}'
    )

    assert parsed["thought"] == '{"step": 1}'
    assert parsed["goal"] == "7"
    assert parsed["answer"] == "ok"


def test_a_thought_of_true_is_spelled_as_json():
    assert (
        _agent()._parse_llm_response('{"thought": true, "answer": "ok"}')["thought"]
        == "true"
    )


@pytest.mark.parametrize("reply", ['{"answer": 5}', '{"answer": {"total": 3}}'])
def test_a_bare_data_object_is_shown_as_written(reply):
    parsed = _agent()._parse_llm_response(reply)

    assert parsed["answer"] == reply


@pytest.mark.parametrize(
    "answer, shown",
    [("42", "42"), ("1.5", "1.5"), ("true", "true"), ('["a", 1]', '["a", 1]')],
)
def test_a_non_text_answer_beside_a_thought_shows_only_the_answer(answer, shown):
    model = ScriptedLLMClient()
    model.push(say='{"thought": "Counting the open orders", "answer": ' + answer + "}")

    result = _agent(model, host="conversation").process_query("How many?")

    assert result["result"] == shown
    assert model.call_count == 1


def test_a_dropped_non_text_answer_is_logged(caplog):
    with caplog.at_level("WARNING", logger="gaia.agents.base.agent"):
        _agent()._parse_llm_response('{"thought": "t", ' + CALL + ', "answer": 5}')

    assert "dropped a non-text answer (int)" in caplog.text


@pytest.mark.parametrize("native", [True, False], ids=["native", "text"])
@pytest.mark.parametrize("host", ["conversation", "workspace"])
def test_text_tool_calls_without_an_id_run_and_answer(host, native):
    model = ScriptedLLMClient()
    model.push(
        say='{"thought": "t", "tool_calls": [{"name": "get_order", '
        '"tool_args": {"order_number": "1"}}, {"name": "get_order", '
        '"tool_args": {"order_number": "2"}}]}'
    )
    model.push(say="Both shipped.")

    result = _agent(model, native, host=host).process_query("Where are they?")

    assert result["result"] == "Both shipped."
    assert [call["name"] for call in result["tool_calls"]] == ["get_order"] * 2
    replayed = [
        m
        for m in model.call_history[-1]["messages"]
        if m.get("role") == "assistant" and m.get("tool_calls")
    ]
    ids = [call["id"] for call in replayed[-1]["tool_calls"]]
    assert len(set(ids)) == 2 and all(ids)


def test_a_non_text_answer_beside_a_tool_call_does_not_stop_the_call():
    model = ScriptedLLMClient()
    model.push(say='{"thought": "t", ' + CALL + ', "answer": true}')
    model.push(say="It shipped.")

    result = _agent(model, host="conversation").process_query("Where?")

    assert [call["name"] for call in result["tool_calls"]] == ["get_order"]
    assert result["result"] == "It shipped."


@pytest.mark.parametrize(
    "reply, message",
    [
        ('{"thought": "t", "tool": 5, "tool_args": {}}', "must be a tool name"),
        ('{"thought": "t", "plan": [{"tool": 5}]}', "step 1"),
        ('{"__tool_calls__": 5}', "must be a list"),
    ],
)
def test_an_unusable_call_is_named_so_the_retry_can_say_what_was_wrong(reply, message):
    agent = _agent()

    with pytest.raises(ValueError, match=message):
        agent._parse_llm_response(reply)


SEEDS = [
    '{"thought": "t", ' + CALL + "}",
    '{"thought": "t", "answer": "done"}',
    '{"__tool_calls__": [{"id": "c1", "type": "function", "function": '
    '{"name": "get_order", "arguments": "{\\"order_number\\": \\"1\\"}"}}]}',
    '{"thought": "t", "plan": [{"tool": "get_order", "tool_args": {}}], '
    '"needs_plan": true}',
    '{"thought": "t", "tool_calls": [{"name": "get_order", "tool_args": {}}]}',
    "plain text answer",
    '```json\n{"answer": "x"}\n```',
    '<tool_call>{"name": "get_order"}</tool_call>',
]
VALUES = [None, 5, -1, 1.5, True, "", "x", [], {}, [1, [2]], {"a": {"b": None}}, "\x00"]
KEYS = [
    "thought",
    "goal",
    "answer",
    "tool",
    "tool_args",
    "tool_calls",
    "plan",
    "needs_plan",
    "__tool_calls__",
    "function",
    "name",
    "arguments",
    "id",
    "type",
]


def _mutated(rng, text):
    roll = rng.random()
    if roll < 0.25:
        return text[: rng.randrange(len(text) + 1)]
    if roll < 0.45:
        cut = rng.randrange(len(text) + 1)
        junk = rng.choice(['"', "{", "}", "[", "]", ",", ":", "\\", "\x00", "null"])
        return text[:cut] + junk + text[cut:]
    try:
        reply = json.loads(text)
    except ValueError:
        return text + text
    target = reply
    for _ in range(rng.randint(0, 3)):
        if isinstance(target, dict) and target:
            inner = target[rng.choice(sorted(target))]
        elif isinstance(target, list) and target:
            inner = rng.choice(target)
        else:
            break
        if isinstance(inner, (dict, list)):
            target = inner
    if isinstance(target, dict):
        target[rng.choice(KEYS)] = rng.choice(VALUES)
    elif isinstance(target, list):
        target.append(rng.choice(VALUES))
    return json.dumps(reply)


def test_no_mutated_reply_makes_the_parser_raise_anything_but_a_retry():
    agent = _agent()
    rng = random.Random(0)

    for _ in range(FUZZ_REPLIES):
        text = rng.choice(SEEDS)
        for _ in range(rng.randint(1, 4)):
            text = _mutated(rng, text)
        try:
            parsed = agent._parse_llm_response(text)
        except ValueError:
            continue  # the loop answers this with a retry prompt
        assert isinstance(parsed, dict), text
        for key in ("thought", "goal", "answer", "tool"):
            assert isinstance(parsed.get(key, ""), str), (key, text)
        if parsed.get("tool"):
            assert isinstance(parsed.get("tool_args", {}), dict), text
