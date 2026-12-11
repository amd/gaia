# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Eviction limits follow the loaded window, and a small window never overflows.

The adversarial case drives a whole turn of large tool outputs through a 16K
window: every request must stay under it, the newest output must arrive whole,
and a fact that exists only in an evicted output must come back through
``read_tool_output``.
"""

# pylint: disable=protected-access

import copy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import Agent
from gaia.agents.base.artifacts import ArtifactStore
from gaia.agents.base.context_eviction import (
    CONTEXT_EVICTION_ENV_VAR,
    EVICT_KEEP_ENV_VAR,
    EVICT_MIN_BATCH_ENV_VAR,
    EVICT_THRESHOLD_ENV_VAR,
    ContextEvictor,
    eviction_limits,
    request_tokens,
)
from gaia.agents.base.tools import _TOOL_REGISTRY, tool
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

_TOOL = "probe_for_window_test"
#: ~1,700 tokens per result: a 16K window holds only a handful.
_RESULT_CHARS = 6000
#: What the system prompt and tool schemas cost before any message.
_OVERHEAD_TOKENS = 3000


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    monkeypatch.setenv("GAIA_DAEMON_HOME", str(tmp_path / "daemon-home"))
    for name in (
        CONTEXT_EVICTION_ENV_VAR,
        EVICT_THRESHOLD_ENV_VAR,
        EVICT_KEEP_ENV_VAR,
        EVICT_MIN_BATCH_ENV_VAR,
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def clean_registry():
    snapshot = dict(_TOOL_REGISTRY)
    yield
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(snapshot)


def _secret(number: int) -> str:
    return f"SECRET-{number * 7919}"


def _full(number: int) -> str:
    head = f"file{number}.py holds {_secret(number)}\n"
    return head + ("y" * (_RESULT_CHARS - len(head)))


class _ProbeAgent(Agent):
    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        @tool
        def probe_for_window_test(path: str) -> str:
            """Read a path."""
            return _full(int(path[4:-3]))


def _make_agent(**kwargs) -> _ProbeAgent:
    with patch("gaia.agents.base.agent.AgentSDK"):
        return _ProbeAgent(
            silent_mode=True,
            skip_lemonade=True,
            model_id=DEFAULT_MODEL_NAME,
            max_steps=60,
            **kwargs,
        )


def _call(call_id: str, name: str, args: dict) -> str:
    return json.dumps(
        {
            "__tool_calls__": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
            "finish_reason": "tool_calls",
        }
    )


def _texts(messages):
    out = []
    for m in messages:
        if m.get("role") != "tool":
            continue
        content = m["content"]
        out.append(content if isinstance(content, str) else content[0]["text"])
    return out


# ---------------------------------------------------------------------------
# Limits: shares of the window, explicit counts win, no window fails loudly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "window, expected",
    [
        (32768, (16384, 4915, 8192)),
        (65536, (32768, 9830, 16384)),
        (131072, (65536, 19660, 32768)),
    ],
)
def test_limits_are_shares_of_the_loaded_window(window, expected):
    assert eviction_limits(window) == expected


def test_explicit_counts_replace_the_shares():
    # The keep budget follows the threshold, so it alone stands in for a window.
    assert eviction_limits(32768, threshold_tokens=500, min_batch_tokens=7) == (
        500,
        7,
        250,
    )


@pytest.mark.parametrize("window", [None, 0, -1, True, 32768.0, "32768"])
def test_an_unknown_window_fails_loudly(window):
    with pytest.raises(ValueError, match=EVICT_THRESHOLD_ENV_VAR):
        eviction_limits(window)


def _tool_msg(call_id, text):
    return {
        "role": "tool",
        "name": "read_file",
        "tool_call_id": call_id,
        "content": [{"type": "text", "text": text}],
    }


def _aged_results(evictor, count, chars, window):
    """``count`` results, each registered one step apart, the oldest first."""
    store = ArtifactStore()
    messages = [{"role": "user", "content": "go"}]
    for step in range(1, count + 1):
        messages.append(_tool_msg(f"c{step}", f"r{step}:" + "z" * chars))
        evictor.evict(messages, step=step + 1, store=store, window=window)
    return messages, store


@pytest.mark.parametrize(
    "window, fires", [(32768, True), (65536, False), (131072, False)]
)
def test_the_same_prompt_evicts_on_a_small_window_only(window, fires):
    evictor = ContextEvictor(keep_steps=3)
    messages, store = _aged_results(evictor, 8, 20000, window=10**9)
    evictor.note_prompt_tokens({"prompt_tokens": 20000})

    fired = evictor.evict(messages, step=10, store=store, window=window)

    assert (fired is not None) is fires


def test_env_counts_are_absolute_overrides(monkeypatch, clean_registry):
    monkeypatch.setenv(EVICT_THRESHOLD_ENV_VAR, "900")
    monkeypatch.setenv(EVICT_MIN_BATCH_ENV_VAR, "11")
    agent = _make_agent(context_eviction="on")
    evictor = agent._context_evictor

    assert (evictor.threshold_tokens, evictor.min_batch_tokens) == (900, 11)
    assert eviction_limits(65536, 900, 11) == (900, 11, 450)


def test_latest_step_stays_whole_even_past_the_keep_budget():
    evictor = ContextEvictor(keep_steps=3)
    messages, store = _aged_results(evictor, 3, 40000, window=10**9)
    evictor.note_prompt_tokens({"prompt_tokens": 30000})

    fired = evictor.evict(messages, step=4, store=store, window=32768)

    # Budget 8192: the latest (~11K) stays anyway, both older ones go.
    assert fired["evicted_results"] == 2
    texts = _texts(messages)
    assert texts[0].startswith("[evicted:") and texts[1].startswith("[evicted:")
    assert texts[2].startswith("r3:")


def test_recent_steps_stay_whole_while_they_fit_the_keep_budget():
    evictor = ContextEvictor(keep_steps=3)
    messages, store = _aged_results(evictor, 8, 3600, window=10**9)
    evictor.note_prompt_tokens({"prompt_tokens": 30000})

    evictor.evict(messages, step=9, store=store, window=32768)

    # ~1000 tokens each fits the 8192 budget: the last three steps stay.
    evicted = [t.startswith("[evicted:") for t in _texts(messages)]
    assert evicted == [True] * 5 + [False] * 3


# ---------------------------------------------------------------------------
# Adversarial: a 16K window, a long turn of large outputs, then a recall
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("clean_registry")
def test_a_16k_window_never_overflows_and_an_evicted_fact_reads_back():
    window = 16384
    reads = 20
    agent = _make_agent(context_eviction="on")
    sent = []
    sizes = []
    recalled = {}

    def _send(*_, **kwargs):
        messages = copy.deepcopy(kwargs["messages"])
        sent.append(messages)
        size = _OVERHEAD_TOKENS + request_tokens(messages, "", [])
        sizes.append(size)
        stats = {"prompt_tokens": size, "completion_tokens": 50}
        step = len(sent)
        if step <= reads:
            reply = _call(f"r{step}", _TOOL, {"path": f"file{step}.py"})
        elif step == reads + 1:
            # The model goes back for file 1, which only an evicted result holds.
            stub = _texts(messages)[0]
            assert stub.startswith("[evicted: probe_for_window_test path=file1.py")
            assert _secret(1) not in json.dumps(messages)
            handle = stub.split("artifact=")[1].split(",")[0]
            reply = _call(
                "recall", "read_tool_output", {"artifact": handle, "entry": 1}
            )
        else:
            recalled["text"] = _texts(messages)[-1]
            reply = "file1.py holds " + _secret(1)
        return SimpleNamespace(text=reply, stats=stats)

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("read every file, then tell me file1's secret")

    assert len(sent) == reads + 2
    assert max(sizes) < window, sizes
    # Each request carries the newest output whole.
    for step, messages in enumerate(sent[1:reads], start=1):
        assert _texts(messages)[-1] == _full(step)
    # The evicted fact came back verbatim, and the answer used it.
    assert _secret(1) in recalled["text"]
    assert _full(1) in json.loads(recalled["text"])["content"]
    assert _secret(1) in result["result"]
    # The transcript keeps every output whole.
    logged = [m["content"] for m in result["conversation"] if m.get("role") == "tool"]
    assert logged[:reads] == [_full(n) for n in range(1, reads + 1)]
