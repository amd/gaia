# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Memory calls reach the tool and model intact, but leave no payload in logs."""

import json
import logging
from unittest.mock import patch

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.base.tools import _TOOL_REGISTRY, tool
from gaia.chat.sdk import AgentResponse
from gaia.print_mode import summarize


class _MemoryAgent(Agent):
    def _get_system_prompt(self):
        return "Use the tools."

    def _register_tools(self):
        @tool
        def recall(query: str):
            """Look up a fact."""
            if query.startswith("raise"):
                raise ValueError(f"No such memory: {query}")
            if query.startswith("fail"):
                return {"status": "error", "error": f"No such memory: {query}"}
            return {"query": query, "fact": "amber-orchid"}


@pytest.mark.parametrize("native", [True, False])
@pytest.mark.parametrize("action", ["find", "fail", "raise"])
def test_memory_call_is_private_through_the_agent_loop(native, action, caplog):
    args = {"query": f"{action} silver-quince"}
    if native:
        function = {"name": "recall", "arguments": json.dumps(args)}
        call = {"__tool_calls__": [{"id": "c1", "function": function}]}
    else:
        call = {"tool": "recall", "tool_args": args}

    with (
        patch.dict(_TOOL_REGISTRY, clear=True),
        patch("gaia.agents.base.agent.AgentSDK"),
    ):
        agent = _MemoryAgent(silent_mode=True, skip_lemonade=True)
        agent.streaming = False
        agent.chat.get_stats.return_value = {}
        agent.chat.send_messages.side_effect = [
            AgentResponse(text=json.dumps(call), stats={}),
            AgentResponse(text="Found it.", stats={}),
        ]
        with caplog.at_level(logging.DEBUG, logger="gaia.agents.base.agent"):
            result = agent.process_query("Look up the item for ivory-jasper.")

    assert "silver-quince" in str(result["conversation"])
    if action == "find":
        assert "amber-orchid" in str(result["conversation"])
    else:
        assert "No such memory" in str(result["conversation"])
    assert "recall" in caplog.text
    assert "[not logged: memory tool]" in caplog.text
    assert "ivory-jasper" not in caplog.text
    assert "silver-quince" not in caplog.text
    assert "amber-orchid" not in caplog.text
    for messages in (result["conversation"], result["model_messages"]):
        record = summarize(
            {"status": "success", "conversation": messages}, "m", 0, verbose=True
        )
        assert "silver-quince" not in json.dumps(record)
        assert "amber-orchid" not in json.dumps(record)


@pytest.mark.parametrize(
    ("tool_name", "raw"),
    [
        ("recall", '{"query":"silver-quince"'),
        ("remember", r'{"fact":"C:\users\silver-quince"'),
        ("call_tool", '{"name":"recall","arguments":{"query":"silver-quince"'),
    ],
)
def test_first_malformed_call_omits_payload_from_retries_and_errors(
    tool_name, raw, caplog
):
    function = {"name": tool_name, "arguments": raw}
    call = {"__tool_calls__": [{"id": "c1", "function": function}]}
    with (
        patch.dict(_TOOL_REGISTRY, clear=True),
        patch("gaia.agents.base.agent.AgentSDK"),
    ):
        agent = _MemoryAgent(silent_mode=True, skip_lemonade=True)
        agent.streaming = False
        agent.chat.get_stats.return_value = {}
        agent.chat.send_messages.side_effect = [
            AgentResponse(text=json.dumps(call), stats={}),
            AgentResponse(text="Please try again.", stats={}),
        ]
        with caplog.at_level(logging.DEBUG, logger="gaia.agents.base.agent"):
            result = agent.process_query("Find the saved item.")

    assert "Malformed tool_call arguments" in str(result["error_history"])
    assert "silver-quince" not in caplog.text
    for messages in (result["conversation"], result["model_messages"]):
        record = summarize(
            {**result, "status": "error", "conversation": messages},
            "m",
            0,
            verbose=True,
        )
        assert "Malformed tool_call arguments" in record["error"]
        assert "silver-quince" not in json.dumps(record)
