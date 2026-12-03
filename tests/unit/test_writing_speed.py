# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Live writing speed: counted where a delta is one token, carried to the Speed tile.

On llama.cpp each streamed delta is one token, measured against the server's own
count, so the delta count is a measurement. A cloud provider can batch tokens
into a delta, and FastFlowLM is unmeasured, so neither reports a live speed.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import Agent
from gaia.llm.providers import lemonade as lemonade_provider
from gaia.llm.providers.lemonade import LemonadeProvider, counts_one_token_per_delta
from gaia.ui.run_manager import Run
from gaia.ui.sidecar import relay
from gaia.ui.sidecar.profiles import GAIA_PROFILE
from gaia.ui.sse_handler import SSEOutputHandler
from gaia.ui.sse_translation import CanonicalTranslator


def _frames(reasoning=(), content=(), tool_after=False):
    for piece in reasoning:
        yield {"choices": [{"delta": {"reasoning_content": piece}}]}
    for piece in content:
        yield {"choices": [{"delta": {"content": piece}}]}
    if tool_after:
        yield {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c1",
                                "function": {"name": "f", "arguments": "{}"},
                            }
                        ]
                    }
                }
            ]
        }
        yield {"choices": [{"delta": {"content": "late"}}]}
    yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}


def _provider(stream, model="Qwen3.6-35B-A3B-GGUF"):
    with patch("gaia.llm.providers.lemonade.LemonadeClient") as backend:
        backend.return_value.chat_completions.return_value = stream
        return LemonadeProvider(model=model)


def _run(provider):
    return "".join(provider.chat([{"role": "user", "content": "q"}], stream=True))


@pytest.fixture
def every_delta(monkeypatch):
    monkeypatch.setattr(lemonade_provider, "WRITING_SPEED_INTERVAL_S", 0.0)


# ── The provider ─────────────────────────────────────────────────────────────


def test_reasoning_and_answer_tokens_are_counted_after_the_first(every_delta):
    provider = _provider(_frames(reasoning=["a", "b", "c"], content=["d", "e"]))
    seen = []
    provider.writing_speed = lambda tokens, seconds: seen.append((tokens, seconds))

    _run(provider)

    # The first token starts the clock; each later one is counted and reported.
    assert [t for t, _ in seen] == [1, 2, 3, 4]
    assert all(s >= 0 for _, s in seen)
    assert [s for _, s in seen] == sorted(s for _, s in seen)


@pytest.mark.parametrize(
    "model",
    ["fireworks.deepseek-v4p1-flash", "gemma4-it-e4b-FLM", "", None],
)
def test_no_live_speed_where_a_delta_is_not_known_to_be_one_token(every_delta, model):
    provider = _provider(_frames(content=["a", "b", "c"]), model=model or "x")
    provider._last_model = model
    assert not counts_one_token_per_delta(model)
    seen = []
    provider.writing_speed = lambda *a: seen.append(a)

    _run(provider)

    assert seen == []


def test_a_tool_calls_argument_deltas_stop_the_count(every_delta):
    provider = _provider(_frames(content=["a", "b"], tool_after=True))
    seen = []
    provider.writing_speed = lambda tokens, seconds: seen.append(tokens)

    _run(provider)

    assert seen == [1]


def test_reports_are_spaced_out():
    provider = _provider(_frames(content=["x"] * 50))
    seen = []
    provider.writing_speed = lambda *a: seen.append(a)

    _run(provider)

    assert seen == []  # all inside the first half second


def test_no_callback_changes_nothing_in_the_text(every_delta):
    provider = _provider(_frames(reasoning=["a\n"], content=["b"]))

    assert _run(provider) == "<think>a\n</think>b"


def test_gguf_builds_count_one_token_per_delta():
    assert counts_one_token_per_delta("Qwen3.6-35B-A3B-GGUF")
    assert counts_one_token_per_delta("user.Some-Model-gguf")


# ── The agent and its console ────────────────────────────────────────────────


class _Agent(Agent):
    def _get_system_prompt(self):
        return ""

    def _register_tools(self):
        pass


def test_a_model_call_hands_the_provider_the_speed_report():
    agent = _Agent.__new__(_Agent)
    agent.console = MagicMock()
    provider = MagicMock(spec=["writing_speed", "_backend"])
    provider._backend = MagicMock(spec=["model_load_listener"])
    agent.chat = MagicMock(spec=["llm_client"])
    agent.chat.llm_client = provider

    agent._announce_model_call(after_tools=False)
    provider.writing_speed(120, 3.0004)

    agent.console.report_speed.assert_called_once_with(120, 3000)


def test_the_ui_handler_emits_a_speed_event():
    handler = SSEOutputHandler()

    handler.report_speed(120, 3000)

    assert handler.event_queue.get_nowait() == {
        "type": "speed",
        "tokens": 120,
        "ms": 3000,
    }


def test_the_translator_carries_speed_through():
    translator = CanonicalTranslator(run_id=None, agent_id="gaia", debug=False)

    assert translator.translate({"type": "speed", "tokens": 120, "ms": 3000}) == [
        {"type": "speed", "tokens": 120, "ms": 3000}
    ]


def test_a_speed_reading_keeps_a_repeated_status_line_quiet():
    translator = CanonicalTranslator(run_id=None, agent_id="gaia", debug=False)
    status = {"type": "status", "message": "Searching files"}

    out = translator.translate(status)
    out += translator.translate({"type": "speed", "tokens": 5, "ms": 1000})
    out += translator.translate(status)

    assert [e["type"] for e in out] == ["status", "speed"]


@pytest.mark.parametrize(
    "bad", [{"tokens": 1.5, "ms": 10}, {"tokens": True, "ms": 10}, {"ms": 10}]
)
def test_the_translator_refuses_a_malformed_speed(bad):
    translator = CanonicalTranslator(run_id=None, agent_id="gaia", debug=False)

    with pytest.raises(ValueError, match="speed event"):
        translator.translate({"type": "speed", **bad})


def test_the_relay_forwards_a_sidecars_speed():
    handler = SSEOutputHandler()

    relay._dispatch_one(
        handler, {"type": "speed", "tokens": 7, "ms": 250}, GAIA_PROFILE
    )

    assert handler.event_queue.get_nowait() == {"type": "speed", "tokens": 7, "ms": 250}


# ── The run's replay buffer ──────────────────────────────────────────────────


def _frame(event):
    return f"data: {json.dumps(event)}\n\n"


def test_speed_reaches_live_viewers_but_is_never_replayed():
    run = Run("s1")
    live = run.subscribe()
    run.emit(_frame({"type": "chunk", "content": "Hel"}))
    run.emit(_frame({"type": "speed", "tokens": 3, "ms": 100}))
    run.emit(_frame({"type": "chunk", "content": "lo"}))

    sent = [live.get_nowait() for _ in range(3)]
    assert '"speed"' in sent[1]
    replay = run._replay_frames()
    # The answer streamed around it stays one frame.
    assert replay == [_frame({"type": "chunk", "content": "Hello"})]
