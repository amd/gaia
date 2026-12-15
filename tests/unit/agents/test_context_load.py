# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The context meter shows what the model server holds, as Lemonade counts it.

Lemonade's request-scoped ``x_lemonade_context`` is the total; GAIA's estimate
only itemizes it. A long turn's growth, thinking sent back included, is
reported after every model call. Any other server keeps the estimate.
"""

# pylint: disable=protected-access

import copy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base import history
from gaia.agents.base.agent import Agent
from gaia.agents.base.console import SilentConsole
from gaia.agents.base.tools import _TOOL_REGISTRY, tool
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

_WINDOW = 32768
_TOOL = "probe_for_context_load_test"


def _agent(model="M-GGUF"):
    return SimpleNamespace(
        model_id=model,
        system_prompt="You are GAIA.",
        _openai_tools=[{"name": "query_documents"}],
        chat=SimpleNamespace(config=SimpleNamespace(max_tokens=1024)),
    )


@pytest.fixture
def window(monkeypatch):
    def set_window(tokens):
        monkeypatch.setattr(history, "context_window", lambda _agent: tokens)

    set_window(_WINDOW)
    return set_window


def _request(reasoning_words=300, chunk_words=400):
    call = {
        "id": "c1",
        "type": "function",
        "function": {"name": "query_documents", "arguments": "{}"},
    }
    return [
        {"role": "user", "content": "what does the report say?"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": " ".join(["because"] * reasoning_words),
            "tool_calls": [call],
        },
        {
            "role": "tool",
            "tool_call_id": "c1",
            "name": "query_documents",
            "content": " ".join(["chunk"] * chunk_words),
        },
        {"role": "assistant", "content": "It says so."},
    ]


def _measured(prompt, written=100, window=1_000_000):
    stats = {
        "prompt_tokens": prompt,
        "completion_tokens": written,
        "context": {
            "last_prompt_tokens": prompt,
            "capacity_tokens": window,
            "cached_prompt_tokens": prompt - 50,
            "slot_id": 1,
        },
    }
    return history.context_measurement(stats, "M-GGUF")


def _total(usage):
    return sum(usage[k] for k in history.LOAD_PARTS) + usage["other"]


def test_lemonade_context_is_the_measurement():
    assert _measured(409000, 1000) == {
        "source": "lemonade",
        "model": "M-GGUF",
        "prompt_tokens": 409000,
        "completion_tokens": 1000,
        "window": 1_000_000,
        "cached_tokens": 408950,
        "slot": 1,
    }


@pytest.mark.parametrize(
    "stats",
    [
        # Usage alone, as any OpenAI-compatible server reports it: estimated.
        {"prompt_tokens": 500, "completion_tokens": 9},
        # Zero can mean "served from cache, not counted", never an empty prompt.
        {"context": {"last_prompt_tokens": 0, "capacity_tokens": 4096}},
        {"context": "garbage"},
        None,
    ],
)
def test_anything_but_a_lemonade_count_is_no_measurement(stats):
    assert history.context_measurement(stats, "M-GGUF") is None


def test_the_server_totals_a_request_and_the_estimate_itemizes_it(window):
    usage = history.request_context_usage(_agent(), _request(), _measured(50000, 500))

    assert usage["used"] == 50500
    assert usage["window"] == 1_000_000
    assert usage["thinking"] > 250
    assert usage["documents"] > 350
    assert usage["estimated_used"] < usage["used"]
    assert usage["other"] == usage["used"] - usage["estimated_used"]
    assert _total(usage) == usage["used"]


def test_an_estimate_above_the_count_is_scaled_down_to_it(window):
    usage = history.request_context_usage(_agent(), _request(), _measured(200, 20))

    assert usage["used"] == 220
    assert usage["estimated_used"] > 220
    assert usage["other"] >= 0
    assert _total(usage) == 220
    assert usage["tool_definitions"] <= usage["tools"]
    assert usage["skills"] + usage["memory"] <= usage["system"]


def test_without_a_count_the_request_is_estimated(window):
    usage = history.request_context_usage(_agent(), _request(), None)

    assert usage["measured"] is None
    assert usage["other"] == 0
    assert usage["window"] == _WINDOW
    assert usage["used"] == usage["estimated_used"] == _total(usage)


def test_the_live_report_keeps_the_forecast_of_the_next_turn(window):
    agent = _agent()
    turns = [_request(chunk_words=4000) for _ in range(6)]
    forecast = history.context_usage(agent, turns, "and now?")
    live = history.request_context_usage(agent, _request(), _measured(9000))

    for key in ("history_budget", "turns_in_view", "turns_hidden", "at_risk"):
        assert live[key] == forecast[key]


def test_between_turns_the_meter_keeps_the_servers_count(window):
    agent = _agent()
    turns = [_request()]
    agent._request_context = history.request_context_usage(
        agent, _request(), _measured(41000)
    )
    agent._request_context_window = _WINDOW

    usage = history.context_usage(agent, turns, "next question")

    assert usage["measured"]["prompt_tokens"] == 41000
    assert usage["used"] == 41100
    assert usage["window"] == 1_000_000
    assert usage["history_budget"] > 0 and usage["turns_in_view"] == 1


def test_a_count_from_another_model_or_window_is_not_shown(window):
    agent = _agent()
    agent._request_context = history.request_context_usage(
        agent, _request(), _measured(41000)
    )
    agent._request_context_window = _WINDOW

    agent.chat.effective_model = "Other-GGUF"
    assert history.context_usage(agent, [_request()])["measured"] is None

    agent.chat.effective_model = "M-GGUF"
    window(65536)
    assert history.context_usage(agent, [_request()])["measured"] is None


def test_resent_reasoning_counts_as_thinking(window):
    agent = _agent()
    assert history.context_usage(agent, [_request()])["thinking"] == 0
    agent.resend_reasoning_across_requests = True
    assert history.context_usage(agent, [_request()])["thinking"] > 250


# ── In the agent loop ──────────────────────────────────────────────────────


class _Recorder(SilentConsole):
    def __init__(self):
        super().__init__()
        self.reports = []

    def report_context(self, usage):
        self.reports.append(copy.deepcopy(usage))


@pytest.fixture
def clean_registry():
    snapshot = dict(_TOOL_REGISTRY)
    yield
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(snapshot)


class _ProbeAgent(Agent):
    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        @tool
        def probe_for_context_load_test(path: str) -> str:
            """Read a path."""
            return f"{path}:" + ("x" * 3000)


def _call(number):
    return json.dumps(
        {
            "__tool_calls__": [
                {
                    "id": f"call_{number}",
                    "type": "function",
                    "function": {
                        "name": _TOOL,
                        "arguments": json.dumps({"path": f"file{number}.py"}),
                    },
                }
            ],
            "finish_reason": "tool_calls",
        }
    )


def test_every_model_call_reports_what_the_server_holds(
    clean_registry, monkeypatch, tmp_path
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _ProbeAgent(
            silent_mode=True, skip_lemonade=True, model_id=DEFAULT_MODEL_NAME
        )
    agent.console = _Recorder()
    agent.streaming = False
    replies = [_call(1), _call(2), "Done: both files were read."]
    prompts = iter([120_000, 250_000, 410_000])
    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.effective_model = DEFAULT_MODEL_NAME

    def _send(*_, **__):
        prompt = next(prompts)
        stats = {
            "prompt_tokens": prompt,
            "completion_tokens": 50,
            "context": {"last_prompt_tokens": prompt, "capacity_tokens": 1_000_000},
        }
        return SimpleNamespace(text=replies.pop(0), stats=stats)

    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    agent.process_query("read both files")

    used = [r["used"] for r in agent.console.reports]
    assert used == [120_050, 250_050, 410_050]
    assert all(r["window"] == 1_000_000 for r in agent.console.reports)
    assert all(r["measured"]["source"] == "lemonade" for r in agent.console.reports)
    # The second call re-sent the first file's result: it is itemized.
    assert agent.console.reports[1]["tools"] > agent.console.reports[0]["tools"]
    assert agent._request_context["used"] == 410_050


def test_a_calls_report_comes_before_its_tools_run(
    clean_registry, monkeypatch, tmp_path
):
    """A slow tool must not hold back the meter for the call that asked for it."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _ProbeAgent(
            silent_mode=True, skip_lemonade=True, model_id=DEFAULT_MODEL_NAME
        )
    console = _Recorder()
    agent.console = console
    agent.streaming = False
    seen_by_tool = []
    real_execute = agent._execute_tool

    def _execute(*args, **kwargs):
        seen_by_tool.append(len(console.reports))
        return real_execute(*args, **kwargs)

    monkeypatch.setattr(agent, "_execute_tool", _execute)
    replies = [_call(1), "Done."]
    prompts = iter([120_000, 250_000])
    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.effective_model = DEFAULT_MODEL_NAME

    def _send(*_, **__):
        prompt = next(prompts)
        stats = {
            "prompt_tokens": prompt,
            "completion_tokens": 50,
            "context": {"last_prompt_tokens": prompt, "capacity_tokens": 1_000_000},
        }
        return SimpleNamespace(text=replies.pop(0), stats=stats)

    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    agent.process_query("read the file")

    assert seen_by_tool == [1]
    assert [r["used"] for r in console.reports] == [120_050, 250_050]


def test_the_panel_lists_thinking_and_what_only_the_server_counted(window):
    from gaia.ui.turn_insights import context_categories

    usage = history.request_context_usage(_agent(), _request(), _measured(50000))
    rows = {c["key"]: c["tokens"] for c in context_categories(usage)}

    assert rows["thinking"] == usage["thinking"] > 0
    assert rows["other"] == usage["other"] > 0
    assert sum(rows.values()) == usage["used"]


def test_the_agent_ui_streams_each_report_as_context_usage(window):
    from gaia.ui.sse_handler import SSEOutputHandler

    usage = history.request_context_usage(_agent(), _request(), _measured(50000))
    handler = SSEOutputHandler()
    handler.report_context(usage)

    event = handler.event_queue.get_nowait()
    assert event["type"] == "context_usage"
    assert event["used"] == 50100 and event["measured"]["source"] == "lemonade"
    # The panel's rows ride along, so the session panel follows the turn too.
    assert sum(c["tokens"] for c in event["categories"]) == event["used"]
