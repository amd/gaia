# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Stale tool results leave the context sent to the model, never the log.

Off by default. When on, results older than ``keep_steps`` are evicted in one
batch once the last measured prompt is over the threshold and the batch is
worth a cache break; each is archived whole and its stub names the handle.
``auto`` runs early eviction for local models and for cloud models whose
cached-input price ratio is at least 0.1; otherwise it clears older results only
when the next request would exceed the window minus the reply reserve. Limits
are shares of the loaded window.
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
    STUB_TOKENS,
    ContextEvictor,
    context_eviction_from_env,
    evict_keep_from_env,
    evict_min_batch_from_env,
    evict_threshold_from_env,
    message_tokens,
    request_room,
    request_tokens,
    resolve_context_eviction,
)
from gaia.agents.base.tools import tool
from gaia.llm.cache_pricing import bare_model_id, cached_input_price_ratio
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

_TOOL = "probe_for_eviction_test"
_RESULT_CHARS = 3000
_ANSWER = "Done: every file was read."
#: 3000 chars is ~834 tokens: one result is under this batch, two are over.
_MIN_BATCH = 1000
_KEEP = 2
#: Half of it is the keep budget, which must hold the two kept results.
_THRESHOLD = 4000
_LIVE = 5000
#: Large enough that the keep budget never binds in the fixed-limit tests.
_WINDOW = 1_000_000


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


class _ProbeAgent(Agent):
    """One tool whose result is a distinct 3000-char text per path."""

    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        @tool
        def probe_for_eviction_test(path: str) -> str:
            """Read a path."""
            return f"{path}:" + ("x" * _RESULT_CHARS)


def _make_agent(model_id=DEFAULT_MODEL_NAME, **kwargs) -> _ProbeAgent:
    with patch("gaia.agents.base.agent.AgentSDK"):
        return _ProbeAgent(
            silent_mode=True, skip_lemonade=True, model_id=model_id, **kwargs
        )


def _stub_chat(agent, replies, prompt_tokens=_LIVE):
    """Script the model and keep a deep copy of every sent message list."""
    queue = list(replies)
    sent = []
    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})

    def _send(*_, **kwargs):
        if not queue:
            raise AssertionError("the model was asked more often than scripted")
        sent.append(copy.deepcopy(kwargs["messages"]))
        stats = {"prompt_tokens": prompt_tokens, "completion_tokens": 10}
        return SimpleNamespace(text=queue.pop(0), stats=stats)

    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat
    return sent


def _native_call(number: int) -> str:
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


def _script(calls: int):
    return [_native_call(n) for n in range(1, calls + 1)] + [_ANSWER]


def _script_from(start: int, calls: int):
    """A script whose tool-call ids and paths don't collide with another turn's."""
    return [_native_call(n) for n in range(start, start + calls)] + [_ANSWER]


def _tool_texts(messages):
    return [m["content"][0]["text"] for m in messages if m.get("role") == "tool"]


def _full(number: int) -> str:
    return f"file{number}.py:" + ("x" * _RESULT_CHARS)


def _stats_entries(result):
    return [
        m["content"]
        for m in result["conversation"]
        if m.get("role") == "system"
        and isinstance(m.get("content"), dict)
        and m["content"].get("type") == "stats"
    ]


# ---------------------------------------------------------------------------
# Off by default
# ---------------------------------------------------------------------------


def test_off_by_default_sends_every_result_whole():
    agent = _make_agent(
        context_eviction_threshold_tokens=_THRESHOLD,
        context_eviction_keep_steps=_KEEP,
        context_eviction_min_batch_tokens=_MIN_BATCH,
    )
    assert agent.context_eviction_enabled is False
    sent = _stub_chat(agent, _script(7))

    result = agent.process_query("read the files")

    assert result["result"].startswith(_ANSWER)
    assert _tool_texts(sent[-1]) == [_full(n) for n in range(1, 8)]
    assert not any("evicted" in entry for entry in _stats_entries(result))


# ---------------------------------------------------------------------------
# On: one batch, only old results, exact text behind each stub
# ---------------------------------------------------------------------------


def test_on_evicts_old_results_in_batches_and_keeps_them_readable():
    agent = _make_agent(
        context_eviction="on",
        context_eviction_threshold_tokens=_THRESHOLD,
        context_eviction_keep_steps=_KEEP,
        context_eviction_min_batch_tokens=_MIN_BATCH,
    )
    sent = _stub_chat(agent, _script(7))

    result = agent.process_query("read the files")

    # Step 4: only result 1 is old enough (~834 tokens < 1000): no batch.
    assert _tool_texts(sent[3]) == [_full(n) for n in range(1, 4)]
    # Step 5: results 1 and 2 are older than keep_steps and make a batch.
    step5 = _tool_texts(sent[4])
    assert step5[2:] == [_full(3), _full(4)]
    assert all(
        t.startswith("[evicted: probe_for_eviction_test path=") for t in step5[:2]
    )
    # Step 6: result 3 alone is under the batch; step 7 evicts 3 and 4.
    assert _tool_texts(sent[5])[2:] == [_full(n) for n in range(3, 6)]
    step7 = _tool_texts(sent[6])
    assert [t.startswith("[evicted:") for t in step7] == [True] * 4 + [False] * 2
    # Evicted stays evicted: the earlier stubs are unchanged at the end.
    assert _tool_texts(sent[-1])[:4] == step7[:4]

    store = agent._output_artifacts
    for number, stub in enumerate(step7[:4], start=1):
        handle = stub.split("artifact=")[1].split(",")[0]
        assert f"file{number}.py" in stub and f"{len(_full(number))} chars" in stub
        assert store.read(handle, entry=1)["content"] == _full(number)

    # The transcript log still holds every full result.
    logged = [m["content"] for m in result["conversation"] if m.get("role") == "tool"]
    assert logged == [_full(n) for n in range(1, 8)]

    # Recorded in the stats record of the step the batch fired on.
    fired = {s["step"]: s for s in _stats_entries(result) if "evicted_results" in s}
    assert sorted(fired) == [5, 7]
    assert fired[5]["evicted_results"] == 2
    assert fired[5]["evicted_tokens_est"] == fired[7]["evicted_tokens_est"] > 1600


def test_nothing_is_evicted_under_the_threshold():
    agent = _make_agent(
        context_eviction="on",
        context_eviction_threshold_tokens=_THRESHOLD,
        context_eviction_keep_steps=_KEEP,
        context_eviction_min_batch_tokens=_MIN_BATCH,
    )
    sent = _stub_chat(agent, _script(7), prompt_tokens=_THRESHOLD)

    agent.process_query("read the files")

    assert _tool_texts(sent[-1]) == [_full(n) for n in range(1, 8)]


def test_eviction_still_fires_in_a_second_turn_on_replayed_history():
    """A result stubbed in turn 1 is replayed at full size in turn 2 (the turn
    log always keeps the pre-eviction copy) under its original tool_call_id;
    it must be judged fresh rather than skipped as already handled, or a
    session's context stops shrinking after its first eviction."""
    agent = _make_agent(
        context_eviction="on",
        context_eviction_threshold_tokens=_THRESHOLD,
        context_eviction_keep_steps=_KEEP,
        context_eviction_min_batch_tokens=_MIN_BATCH,
    )

    _stub_chat(agent, _script(7))
    result1 = agent.process_query("read the first batch of files")
    # The turn log never sees a stub, even though eviction fired mid-turn.
    assert all(
        not t.startswith("[evicted:") for t in _tool_texts(result1["model_messages"])
    )
    assert any("evicted_results" in s for s in _stats_entries(result1))

    # A new turn on a session-persisted agent replays turn 1's history whole.
    agent.conversation_history = result1["model_messages"]
    sent2 = _stub_chat(agent, _script_from(8, 7))
    result2 = agent.process_query("read a second batch of files")

    assert any("evicted_results" in s for s in _stats_entries(result2))
    turn1_results = _tool_texts(sent2[-1])[:7]
    assert all(t.startswith("[evicted:") for t in turn1_results), turn1_results


# ---------------------------------------------------------------------------
# The evictor on its own: protected tools, condensed results, messages
# ---------------------------------------------------------------------------


def _tool_msg(name, call_id, text):
    return {
        "role": "tool",
        "name": name,
        "tool_call_id": call_id,
        "content": [{"type": "text", "text": text}],
    }


def _assistant_call(call_id, name, args):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def _hot_evictor() -> ContextEvictor:
    evictor = ContextEvictor(threshold_tokens=10, keep_steps=1, min_batch_tokens=1)
    evictor.note_prompt_tokens({"prompt_tokens": 100})
    return evictor


def test_a_reused_call_id_does_not_age_the_newer_result():
    store = ArtifactStore()
    messages = [
        {"role": "user", "content": "go"},
        _tool_msg("read_file", "call_0", "first " * 100),
    ]
    evictor = _hot_evictor()
    evictor.evict(messages, step=2, store=store, window=_WINDOW)
    messages.append(_tool_msg("read_file", "call_0", "second " * 100))

    evictor.evict(messages, step=7, store=store, window=_WINDOW)

    assert messages[1]["content"][0]["text"].startswith("[evicted: read_file")
    assert messages[2]["content"][0]["text"] == "second " * 100


def test_a_short_result_is_left_alone_since_its_stub_is_no_smaller():
    store = ArtifactStore()
    messages = [
        {"role": "user", "content": "go"},
        _tool_msg("write_file", "c1", '{"status": "ok"}'),
        _tool_msg("read_file", "c2", "source " * 100),
    ]
    evictor = _hot_evictor()
    evictor.evict(messages, step=1, store=store, window=_WINDOW)

    assert evictor.evict(messages, step=5, store=store, window=_WINDOW)
    assert messages[1]["content"][0]["text"] == '{"status": "ok"}'
    assert messages[2]["content"][0]["text"].startswith("[evicted: read_file")


def test_a_server_that_reports_no_usage_is_measured_from_the_text():
    store = ArtifactStore()
    messages = [
        {"role": "user", "content": "go"},
        _tool_msg("read_file", "c1", "source " * 100),
        _tool_msg("read_file", "c2", "source " * 100),
    ]
    evictor = ContextEvictor(threshold_tokens=10, keep_steps=1, min_batch_tokens=1)
    evictor.evict(messages, step=1, store=store, window=_WINDOW)

    assert evictor.evict(messages, step=5, store=store, window=_WINDOW)


def test_a_replayed_result_can_leave_the_next_turns_first_request():
    """Earlier turns' results must not count as the new turn's latest step."""
    store = ArtifactStore()
    messages = [
        {"role": "user", "content": "turn one"},
        _tool_msg("read_file", "c1", "old " * 500),
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "turn two"},
    ]
    evictor = _hot_evictor()
    evictor.begin_turn()
    evictor.note_prompt_tokens({"prompt_tokens": 100})

    assert evictor.evict(messages, step=1, store=store, window=_WINDOW)
    assert messages[1]["content"][0]["text"].startswith("[evicted: read_file")


def test_delegate_results_are_never_evicted():
    store = ArtifactStore()
    messages = [
        {"role": "user", "content": "go"},
        _tool_msg("delegate_task", "c2", "worker answer " * 100),
        _tool_msg("read_file", "c3", "source " * 100),
    ]
    evictor = _hot_evictor()
    evictor.evict(
        messages, step=1, store=store, window=_WINDOW
    )  # registers them at step 0

    fired = evictor.evict(messages, step=5, store=store, window=_WINDOW)

    assert fired == {"evicted_results": 1, "evicted_tokens_est": 195}
    assert messages[1]["content"][0]["text"] == "worker answer " * 100
    assert messages[2]["content"][0]["text"].startswith("[evicted: read_file;")


def test_an_aged_page_is_evicted_and_points_back_at_its_range():
    """A model that re-reads every evicted result must not refill the window."""
    store = ArtifactStore()
    original = "abcdefghij" * 500
    handle = store.put_result(original)
    page = json.dumps(
        {"artifact": handle, "offset": 100, "content": original[100:2100]}
    )
    messages = [
        {"role": "user", "content": "go"},
        _assistant_call("c1", "read_tool_output", {"artifact": handle}),
        _tool_msg("read_tool_output", "c1", page),
    ]
    evictor = _hot_evictor()
    evictor.evict(messages, step=1, store=store, window=_WINDOW)

    assert evictor.evict(messages, step=3, store=store, window=_WINDOW)
    stub = messages[2]["content"][0]["text"]
    assert stub.startswith("[evicted: read_tool_output")
    call = f"read_tool_output(artifact={handle}, offset=100, limit=2000)"
    assert call in stub
    # No second copy: the stub reads the same bytes from the original archive.
    assert store.read(handle, 100, 2000)["content"] == original[100:2100]


def test_condensed_result_is_archived_itself_and_keeps_its_handle_and_index():
    """The condensed text is the evicted output; its own handle stays valid inside it."""
    store = ArtifactStore()
    original = "\n".join(f"line {n}" for n in range(200))
    handle = store.put(original)
    store.set_index(handle, [{"offset": 100, "length": 50}])
    condensed = json.dumps(
        {"shown": [{"offset": 0, "text": original[:600]}], "artifact": handle}
    )
    messages = [
        {"role": "user", "content": "go"},
        _assistant_call("c1", "read_file", {"path": "a.py"}),
        _tool_msg("read_file", "c1", condensed),
    ]
    evictor = _hot_evictor()
    evictor.evict(messages, step=1, store=store, window=_WINDOW)

    assert (
        evictor.evict(messages, step=3, store=store, window=_WINDOW)["evicted_results"]
        == 1
    )
    stub = messages[2]["content"][0]["text"]
    archived = store.put_result(condensed)
    assert stub == (
        f"[evicted: read_file path=a.py; {len(condensed)} chars; "
        f"read_tool_output(artifact={archived}, entry=1) fetches it]"
    )
    assert store.read(archived, entry=1)["content"] == condensed
    assert store.text(handle) == original
    assert store.read(handle, entry=1)["content"] == original[100:150]


def test_user_and_assistant_messages_are_untouched():
    store = ArtifactStore()
    messages = [
        {"role": "user", "content": "x" * 5000},
        {"role": "assistant", "content": "y" * 5000},
        _assistant_call("c1", "read_file", {"path": "a.py"}),
        _tool_msg("read_file", "c1", "z" * 5000),
    ]
    before = copy.deepcopy(messages[:3])
    evictor = _hot_evictor()
    evictor.evict(messages, step=1, store=store, window=_WINDOW)
    evictor.evict(messages, step=3, store=store, window=_WINDOW)

    assert messages[:3] == before
    assert messages[3]["content"][0]["text"].startswith(
        "[evicted: read_file path=a.py;"
    )


# ---------------------------------------------------------------------------
# auto: the price table decides, never a guess
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model_id, expected",
    [
        ("fireworks.kimi-k3", True),
        ("fireworks.accounts/fireworks/routers/kimi-k3-fast", True),
        ("fireworks.minimax-m3", True),
        ("fireworks.nemotron-3-ultra-nvfp4", True),
        ("fireworks.qwen3p8-max", True),
        ("fireworks.glm-5p3-flash", True),
        ("fireworks.glm-5p3", True),
        ("fireworks.deepseek-v4p1-flash", False),
        ("fireworks.hy4-flash", False),
        ("fireworks.some-new-model", False),
    ],
)
def test_auto_follows_the_cached_price_ratio(model_id, expected, caplog):
    with caplog.at_level("INFO", logger="gaia.agents.base.context_eviction"):
        assert resolve_context_eviction("auto", model_id, cloud=True) is expected
    if cached_input_price_ratio(model_id) is None:
        assert "no cached-input price ratio known" in caplog.text


def test_auto_is_on_for_a_local_model():
    assert resolve_context_eviction("auto", DEFAULT_MODEL_NAME, cloud=False) is True
    assert resolve_context_eviction("on", DEFAULT_MODEL_NAME, cloud=False) is True
    assert bare_model_id("fireworks.glm-5p3") == "glm-5p3"


def test_agent_resolves_auto_from_its_model():
    assert _make_agent(
        "fireworks.minimax-m3", context_eviction="auto"
    ).context_eviction_enabled
    assert not _make_agent(
        "fireworks.deepseek-v4p1-flash", context_eviction="auto"
    ).context_eviction_enabled
    assert _make_agent(
        DEFAULT_MODEL_NAME, context_eviction="auto"
    ).context_eviction_enabled
    # A Claude id reads as local to the Lemonade catalog; use_claude marks it cloud.
    assert not _make_agent(
        "claude-sonnet-5", context_eviction="auto", use_claude=True
    ).context_eviction_enabled


# ---------------------------------------------------------------------------
# Env: wins over the arguments, malformed fails loudly
# ---------------------------------------------------------------------------


def test_env_wins_over_the_constructor(monkeypatch):
    monkeypatch.setenv(CONTEXT_EVICTION_ENV_VAR, "on")
    monkeypatch.setenv(EVICT_THRESHOLD_ENV_VAR, "123")
    monkeypatch.setenv(EVICT_KEEP_ENV_VAR, "4")
    monkeypatch.setenv(EVICT_MIN_BATCH_ENV_VAR, "56")

    agent = _make_agent(context_eviction="off", context_eviction_keep_steps=9)

    evictor = agent._context_evictor
    assert (evictor.threshold_tokens, evictor.keep_steps, evictor.min_batch_tokens) == (
        123,
        4,
        56,
    )
    monkeypatch.setenv(CONTEXT_EVICTION_ENV_VAR, "OFF")
    assert _make_agent(context_eviction="on")._context_evictor is None


@pytest.mark.parametrize(
    "name, value, reader",
    [
        (CONTEXT_EVICTION_ENV_VAR, "maybe", context_eviction_from_env),
        (EVICT_THRESHOLD_ENV_VAR, "lots", evict_threshold_from_env),
        (EVICT_KEEP_ENV_VAR, "0", evict_keep_from_env),
        (EVICT_MIN_BATCH_ENV_VAR, "-1", evict_min_batch_from_env),
    ],
)
def test_malformed_env_fails_loudly(monkeypatch, name, value, reader):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        reader()
    with pytest.raises(ValueError, match=name):
        _make_agent()


def test_malformed_arguments_fail_at_construction():
    with pytest.raises(ValueError, match="context_eviction must be one of"):
        _make_agent(context_eviction="sometimes")
    with pytest.raises(ValueError, match="context_eviction_keep_steps"):
        _make_agent(context_eviction_keep_steps=0)


# ---------------------------------------------------------------------------
# Cheap-cache cloud models in auto mode: clear only to fit the window
# ---------------------------------------------------------------------------


def _large_probe_agent(
    model_id="fireworks.deepseek-v4p1-flash", result_chars=12000, **kwargs
):
    class _LargeProbeAgent(Agent):
        def _get_system_prompt(self) -> str:
            return "test"

        def _register_tools(self) -> None:
            @tool
            def probe_for_eviction_test(path: str) -> str:
                """Read a path."""
                return f"{path}:" + ("z" * result_chars)

    with patch("gaia.agents.base.agent.AgentSDK"):
        return _LargeProbeAgent(
            silent_mode=True,
            skip_lemonade=True,
            model_id=model_id,
            **kwargs,
        )


def test_request_room_reserves_reply_up_to_half_the_window():
    assert request_room(32768, 8192) == 24576
    assert request_room(32768, 32768) == 16384
    assert request_room(32768, 0) == 32768
    assert request_room(32768, -50) == 32768
    assert request_room(131072, 32768) == 98304


def test_select_to_fit_keeps_results_until_over_room_then_clears_to_half_room():
    evictor = ContextEvictor(keep_steps=3)
    messages = [{"role": "user", "content": "go"}]
    for step in range(1, 11):
        messages.append(_tool_msg("read_file", f"c{step}", f"r{step}:" + ("z" * 3600)))
        # Register each result one step apart while staying well under the room.
        evictor.select_to_fit(
            messages, step=step + 1, est_tokens=100, room_tokens=24000
        )

    # Fits: nothing cleared so the prompt cache stays intact.
    assert (
        evictor.select_to_fit(messages, step=11, est_tokens=24000, room_tokens=24000)
        == []
    )

    # Over room: clears oldest results (age > 1) down to half the room.
    # Compute expected prefix from message_tokens so the test holds with or
    # without tiktoken's cl100k_base cache installed.
    for est, room in ((14001, 14000), (10001, 10000)):
        chosen = evictor.select_to_fit(
            messages, step=11, est_tokens=est, room_tokens=room
        )
        expected = []
        rem = est
        for i in range(1, 10):
            if rem <= room // 2:
                break
            expected.append(i)
            rem -= message_tokens(messages[i]) - STUB_TOKENS
        assert [i for i, _, _ in chosen] == expected
        assert rem <= room // 2


def test_select_to_fit_newest_step_too_large_keeps_last_result():
    evictor = ContextEvictor(keep_steps=3)
    messages = [
        _tool_msg("read_file", f"c{i}", f"r{i}:" + ("z" * 7200)) for i in range(5)
    ]
    # All 5 belong to the newest step (age <= 1). Clears only what is needed.
    per_msg = message_tokens(messages[0]) - STUB_TOKENS
    room = 14000 - per_msg - 100
    chosen = evictor.select_to_fit(messages, step=2, est_tokens=14000, room_tokens=room)
    assert [i for i, _, _ in chosen] == [0, 1]

    # Even when far over room, the last result always stays.
    chosen_all = evictor.select_to_fit(
        messages, step=2, est_tokens=50000, room_tokens=1000
    )
    assert [i for i, _, _ in chosen_all] == [0, 1, 2, 3]


def test_select_to_fit_protects_delegate_and_short_results():
    evictor = ContextEvictor(keep_steps=1)
    messages = [
        _tool_msg("delegate_task", "c0", "worker " * 1000),
        _tool_msg("write_file", "c1", '{"status": "ok"}'),
        _tool_msg("read_file", "c2", "a" * 3600),
        _tool_msg("read_file", "c3", "b" * 3600),
    ]
    evictor.select_to_fit(messages, step=1, est_tokens=100, room_tokens=20000)
    chosen = evictor.select_to_fit(messages, step=5, est_tokens=10000, room_tokens=5000)
    assert [i for i, _, _ in chosen] == [2, 3]


def test_auto_cheap_cache_cloud_model_clears_mid_task_to_keep_context_cap():
    window = 32768
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=8192,
        max_steps=20,
    )
    assert agent.context_eviction_enabled is False
    assert agent._context_evictor is None
    assert agent._fit_evictor is not None

    sent = []
    sizes = []
    replies = _script(10)

    def _send(*_, **kwargs):
        msgs = copy.deepcopy(kwargs["messages"])
        sys_prompt = kwargs.get("system_prompt") or ""
        tools = kwargs.get("tools") or []
        sent.append(msgs)
        size = request_tokens(msgs, sys_prompt, tools)
        sizes.append(size)
        return SimpleNamespace(
            text=replies.pop(0),
            stats={"prompt_tokens": size, "completion_tokens": 20},
        )

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("read every file")

    assert result["result"].startswith(_ANSWER)
    room = request_room(window, 8192)
    assert max(sizes) <= room, sizes
    # Late eviction: requests grow past half the window before anything clears.
    assert max(sizes) > window // 2, sizes
    assert any(t.startswith("[evicted:") for t in _tool_texts(sent[-1]))
    # Batching: clears multiple results at once rather than every single step.
    fired = [s for s in _stats_entries(result) if "evicted_results" in s]
    assert fired and any(s["evicted_results"] >= 2 for s in fired), fired
    assert len(fired) < sum(s["evicted_results"] for s in fired)
    # Saved turn messages never carry evicted stubs.
    assert all(
        not t.startswith("[evicted:") for t in _tool_texts(result["model_messages"])
    )
    # Transcript keeps every full result.
    logged = [m["content"] for m in result["conversation"] if m.get("role") == "tool"]
    assert len(logged) == 10
    assert all(len(c) > 12000 for c in logged)
    # Archived content is readable verbatim.
    stub = next(t for t in _tool_texts(sent[-1]) if t.startswith("[evicted:"))
    handle = stub.split("artifact=")[1].split(",")[0]
    assert agent._output_artifacts.read(handle, entry=1)["content"].startswith(
        "file1.py:"
    )


def test_auto_cheap_cache_cloud_model_leaves_uncapped_window_alone():
    window = 131072
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=8192,
        max_steps=15,
    )
    sent = _stub_chat(agent, _script(6), prompt_tokens=20000)

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("read six files")

    assert result["result"].startswith(_ANSWER)
    assert all(not t.startswith("[evicted:") for t in _tool_texts(sent[-1]))
    assert not any("evicted_results" in s for s in _stats_entries(result))


def test_auto_cheap_cache_cloud_model_clears_replayed_chat_already_over_cap():
    window = 16384
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=4096,
        max_steps=10,
    )
    history = [{"role": "user", "content": "earlier turn"}]
    for n in range(1, 6):
        history.append(_assistant_call(f"old_{n}", _TOOL, {"path": f"old{n}.py"}))
        history.append(_tool_msg(_TOOL, f"old_{n}", f"old{n}.py:" + ("o" * 12000)))
    history.append({"role": "assistant", "content": "done"})
    agent.conversation_history = history

    sent = []
    sizes = []

    def _send(*_, **kwargs):
        msgs = copy.deepcopy(kwargs["messages"])
        sent.append(msgs)
        sizes.append(
            request_tokens(
                msgs, kwargs.get("system_prompt") or "", kwargs.get("tools") or []
            )
        )
        return SimpleNamespace(
            text=_ANSWER,
            stats={"prompt_tokens": sizes[-1], "completion_tokens": 10},
        )

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("summary?")

    assert result["result"].startswith(_ANSWER)
    assert sizes[0] <= request_room(window, 4096), sizes
    assert any(t.startswith("[evicted:") for t in _tool_texts(sent[0]))


def test_auto_cheap_cache_cloud_model_closing_answer_fits_cap():
    window = 24576
    for max_steps in (4, 6):
        agent = _large_probe_agent(
            "fireworks.deepseek-v4p1-flash",
            result_chars=12000,
            context_eviction="auto",
            max_output_tokens=4096,
            max_steps=max_steps,
        )
        sent = []
        sizes = []
        counter = {"n": 0}

        def _send(*_, **kwargs):
            msgs = copy.deepcopy(kwargs["messages"])
            sent.append(msgs)
            sizes.append(
                request_tokens(
                    msgs, kwargs.get("system_prompt") or "", kwargs.get("tools") or []
                )
            )
            counter["n"] += 1
            if counter["n"] <= max_steps:
                text = _native_call(counter["n"])
            else:
                text = _ANSWER
            return SimpleNamespace(
                text=text,
                stats={"prompt_tokens": sizes[-1], "completion_tokens": 20},
            )

        chat = MagicMock()
        chat.get_stats = MagicMock(return_value={})
        chat.send_messages = MagicMock(side_effect=_send)
        agent.chat = chat

        with patch("gaia.agents.base.history.context_window", return_value=window):
            result = agent.process_query("read every file")

        room = request_room(window, 4096)
        assert max(sizes) <= room, (max_steps, sizes, room)
        # Caller's saved turn messages never carry evicted stubs.
        assert all(
            not t.startswith("[evicted:") for t in _tool_texts(result["model_messages"])
        )


def test_auto_cheap_cache_cloud_model_single_step_with_many_results_fits_cap():
    window = 32768
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=8192,
        max_steps=5,
    )
    batch_call = json.dumps(
        {
            "__tool_calls__": [
                {
                    "id": f"b{i}",
                    "type": "function",
                    "function": {
                        "name": _TOOL,
                        "arguments": json.dumps({"path": f"batch{i}.py"}),
                    },
                }
                for i in range(6)
            ],
            "finish_reason": "tool_calls",
        }
    )
    sent = []
    sizes = []
    replies = [batch_call, _ANSWER]

    def _send(*_, **kwargs):
        msgs = copy.deepcopy(kwargs["messages"])
        sent.append(msgs)
        sizes.append(
            request_tokens(
                msgs, kwargs.get("system_prompt") or "", kwargs.get("tools") or []
            )
        )
        return SimpleNamespace(
            text=replies.pop(0),
            stats={"prompt_tokens": sizes[-1], "completion_tokens": 20},
        )

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("read all six at once")

    assert result["result"].startswith(_ANSWER)
    assert sizes[1] <= request_room(window, 8192), sizes
    step2 = _tool_texts(sent[1])
    assert any(t.startswith("[evicted:") for t in step2[:-1])
    assert step2[-1].startswith("batch5.py:")


def test_off_stays_off_on_capped_cheap_cache_cloud_model(monkeypatch):
    monkeypatch.setenv(CONTEXT_EVICTION_ENV_VAR, "off")
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=8192,
        max_steps=10,
    )
    assert agent._context_evictor is None
    assert agent._fit_evictor is None
    sent = _stub_chat(agent, _script(6), prompt_tokens=40000)

    with patch("gaia.agents.base.history.context_window", return_value=16384):
        agent.process_query("read six files")

    assert all(not t.startswith("[evicted:") for t in _tool_texts(sent[-1]))


def test_evict_to_fit_tracks_server_measured_tokens_plus_delta():
    store = ArtifactStore()
    evictor = ContextEvictor(keep_steps=2)
    evictor.begin_turn()
    messages = [{"role": "user", "content": "go"}]
    # Step 1 registers the turn start before any tool output is produced.
    evictor.evict_to_fit(
        messages,
        step=1,
        store=store,
        window=20000,
        reply_tokens=4500,
        system_prompt="sys",
        tools=[],
    )
    messages.append(_tool_msg("read_file", "c1", "a" * 3600))
    baseline = request_tokens(messages, "sys", [])
    evictor.note_sent_request_tokens(baseline)
    # Server says prompt was far larger than text estimate (e.g. hidden tokens).
    evictor.note_prompt_tokens({"prompt_tokens": 15000})

    # Adding two more results in step 2 pushes 15000 + delta over room=15500.
    messages.append(_tool_msg("read_file", "c2", "b" * 3600))
    messages.append(_tool_msg("read_file", "c3", "c" * 3600))
    fired = evictor.evict_to_fit(
        messages,
        step=2,
        store=store,
        window=20000,
        reply_tokens=4500,
        system_prompt="sys",
        tools=[],
    )
    assert fired is not None
    assert messages[1]["content"][0]["text"].startswith("[evicted:")
    # Last result stays whole.
    assert messages[3]["content"][0]["text"].startswith("c" * 100)


def test_model_switch_snapshot_includes_fit_evictor():
    from gaia.agents.base.model_switch import restore_followers, snapshot_followers

    agent = _make_agent("fireworks.deepseek-v4p1-flash", context_eviction="auto")
    before = snapshot_followers(agent)
    assert before["_fit_evictor"] is not None
    agent.apply_context_eviction(DEFAULT_MODEL_NAME, cloud=False)
    assert agent._fit_evictor is None
    restore_followers(agent, before)
    assert agent._fit_evictor is before["_fit_evictor"]


def test_auto_cheap_cache_cloud_model_streaming_path_keeps_context_cap():
    window = 32768
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=8192,
        max_steps=15,
        streaming=True,
    )
    sizes = []
    sent = []
    replies = _script(9)

    def _stream(*_, **kwargs):
        msgs = copy.deepcopy(kwargs["messages"])
        sent.append(msgs)
        size = request_tokens(
            msgs, kwargs.get("system_prompt") or "", kwargs.get("tools") or []
        )
        sizes.append(size)
        reply = replies.pop(0)
        stats = {"prompt_tokens": size, "completion_tokens": 20}
        yield SimpleNamespace(text=reply, is_complete=True, stats=stats)

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages_stream = MagicMock(side_effect=_stream)
    agent.chat = chat

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("stream read files")

    assert result["result"].startswith(_ANSWER)
    assert max(sizes) <= request_room(window, 8192), sizes
    assert any(t.startswith("[evicted:") for t in _tool_texts(sent[-1]))


def test_auto_mode_gates_unpriced_cloud_claude_and_explicit_on():
    unknown = _make_agent("fireworks.some-new-model", context_eviction="auto")
    assert unknown.context_eviction_enabled is False
    assert unknown._context_evictor is None
    assert unknown._fit_evictor is not None

    claude = _make_agent("claude-sonnet-5", context_eviction="auto", use_claude=True)
    assert claude.context_eviction_enabled is False
    assert claude._context_evictor is None
    assert claude._fit_evictor is not None

    explicit_on = _make_agent("fireworks.deepseek-v4p1-flash", context_eviction="on")
    assert explicit_on.context_eviction_enabled is True
    assert explicit_on._context_evictor is not None
    assert explicit_on._fit_evictor is None


def test_select_to_fit_edge_cases_and_evict_to_fit_window_validation():
    evictor = ContextEvictor(keep_steps=3)
    store = ArtifactStore()
    assert evictor.select_to_fit([], step=1, est_tokens=50000, room_tokens=1000) == []

    single = [_tool_msg("read_file", "c1", "x" * 3600)]
    evictor.select_to_fit(single, step=1, est_tokens=100, room_tokens=50000)
    # Single result from an earlier turn (age > 1) can be cleared when over room.
    evictor.select_to_fit(single, step=3, est_tokens=100, room_tokens=50000)
    assert (
        len(evictor.select_to_fit(single, step=3, est_tokens=9000, room_tokens=5000))
        == 1
    )

    # Single result from the newest step (age <= 1) stays whole.
    fresh_evictor = ContextEvictor(keep_steps=3)
    fresh_evictor.select_to_fit([], step=1, est_tokens=100, room_tokens=50000)
    fresh = [_tool_msg("read_file", "c2", "y" * 3600)]
    assert (
        fresh_evictor.select_to_fit(fresh, step=2, est_tokens=9000, room_tokens=5000)
        == []
    )

    # window=0 skips cleanly; malformed window values fail loudly.
    assert (
        evictor.evict_to_fit(fresh, step=2, store=store, window=0, reply_tokens=100)
        is None
    )
    for bad in (-1, True, 32768.0, "32768"):
        with pytest.raises(ValueError, match="context window"):
            evictor.evict_to_fit(
                fresh, step=2, store=store, window=bad, reply_tokens=100
            )


def test_evict_to_fit_resets_live_tokens_when_estimate_overshoots_server():
    store = ArtifactStore()
    evictor = ContextEvictor(keep_steps=2)
    evictor.begin_turn()
    messages = [{"role": "user", "content": "go"}]
    evictor.evict_to_fit(
        messages,
        step=1,
        store=store,
        window=20000,
        reply_tokens=4000,
        system_prompt="",
        tools=[],
    )
    messages.append(_tool_msg("read_file", "c1", "a" * 36000))
    baseline = request_tokens(messages, "", [])
    evictor.note_sent_request_tokens(baseline)
    # Simulate server counting far fewer tokens than the byte-heavy estimate.
    evictor.note_prompt_tokens({"prompt_tokens": 500})
    messages.append(_tool_msg("read_file", "c2", "b" * 3600))
    messages.append(_tool_msg("read_file", "c3", "c" * 3600))
    # Force eviction: use a tiny window so c1 leaves and c1's delta exceeds est.
    fired = evictor.evict_to_fit(
        messages,
        step=3,
        store=store,
        window=4000,
        reply_tokens=2000,
        system_prompt="",
        tools=[],
    )
    assert fired is not None
    assert evictor.live_tokens == 0
    assert evictor._measured_request_tokens is None


def test_evict_to_fit_step_head_preserves_tool_trace_and_extra_tokens():
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=4096,
    )
    agent._last_tool_schemas = [{"sentinel": True}]
    agent._last_tool_filter = "sentinel-filter"
    messages = [{"role": "user", "content": "go"}]
    with patch("gaia.agents.base.history.context_window", return_value=32768):
        agent._evict_messages_to_fit(messages, step=1, resolve_tools=True)
    assert agent._last_tool_schemas == [{"sentinel": True}]
    assert agent._last_tool_filter == "sentinel-filter"


def test_evict_to_fit_archive_full_keeps_result_whole():
    evictor = ContextEvictor(keep_steps=1)
    evictor.begin_turn()
    messages = [_tool_msg("read_file", "c1", "x" * 3600)]
    store = MagicMock()
    store.has.return_value = False
    store.put_result.side_effect = ValueError("archive full")

    result = evictor.evict_to_fit(
        messages, step=1, store=store, window=2000, reply_tokens=1000
    )
    assert result is None
    assert messages[0]["content"][0]["text"] == "x" * 3600


def test_closing_answer_records_eviction_stats_at_closing_step():
    # Sized so steps 1..4 stay within room (20480), and only the closing
    # instruction at step 5 pushes the request over room.
    window = 24576
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=4096,
        max_steps=4,
    )
    counter = {"n": 0}

    def _send(*_, **kwargs):
        counter["n"] += 1
        text = _native_call(counter["n"]) if counter["n"] <= 4 else _ANSWER
        size = request_tokens(
            kwargs["messages"],
            kwargs.get("system_prompt") or "",
            kwargs.get("tools") or [],
        )
        return SimpleNamespace(
            text=text, stats={"prompt_tokens": size, "completion_tokens": 10}
        )

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("read every file")

    evicted_stats = [s for s in _stats_entries(result) if "evicted_results" in s]
    assert [s["step"] for s in evicted_stats] == [5]
    assert agent._fit_evictor.total_evicted == evicted_stats[0]["evicted_results"]


def test_closing_answer_retry_does_not_double_count_evictions():
    window = 24576
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=4096,
        max_steps=4,
    )
    replies = [
        _native_call(1),
        _native_call(2),
        _native_call(3),
        _native_call(4),
        "",
        _ANSWER,
    ]

    def _send(*_, **kwargs):
        size = request_tokens(
            kwargs["messages"],
            kwargs.get("system_prompt") or "",
            kwargs.get("tools") or [],
        )
        return SimpleNamespace(
            text=replies.pop(0), stats={"prompt_tokens": size, "completion_tokens": 10}
        )

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("read every file")

    evicted_stats = [s for s in _stats_entries(result) if "evicted_results" in s]
    assert [s["step"] for s in evicted_stats] == [5]
    assert agent._fit_evictor.total_evicted == evicted_stats[0]["evicted_results"]


def test_cloud_output_cap_scales_with_capped_context_window():
    agent = _make_agent("fireworks.deepseek-v4p1-flash", context_eviction="auto")
    backend = MagicMock()
    backend.cloud_model_provider = MagicMock(return_value="fireworks")
    from gaia.llm.lemonade_client import LemonadeClient

    backend.__class__ = LemonadeClient
    agent.chat = MagicMock()
    agent.chat.effective_model = "fireworks.deepseek-v4p1-flash"
    agent.chat.llm_client = MagicMock(_backend=backend)
    with (
        patch("gaia.llm.context_choice.context_cap", return_value=32768),
        patch("gaia.agents.base.history.context_window", return_value=32768),
    ):
        assert agent._output_token_cap() == 16384
    with (
        patch("gaia.llm.context_choice.context_cap", return_value=None),
        patch("gaia.agents.base.history.context_window", return_value=131072),
    ):
        assert agent._output_token_cap() == 32768
    with (
        patch("gaia.llm.context_choice.context_cap", return_value=None),
        patch("gaia.agents.base.history.context_window", return_value=32768),
    ):
        assert agent._output_token_cap() == 32768


def test_evict_to_fit_warns_when_request_still_exceeds_room(caplog):
    evictor = ContextEvictor(keep_steps=1)
    evictor.begin_turn()
    store = ArtifactStore()
    # Single large user message: nothing evictable, still over room.
    messages = [{"role": "user", "content": "x" * 20000}]
    with caplog.at_level("WARNING", logger="gaia.agents.base.context_eviction"):
        result = evictor.evict_to_fit(
            messages, step=1, store=store, window=4000, reply_tokens=2000
        )
    assert result is None
    assert "still exceeds context cap" in caplog.text
    assert "2000 room in 4000-token window" in caplog.text

    # Two tool results where the kept newest one alone still exceeds room.
    caplog.clear()
    evictor2 = ContextEvictor(keep_steps=1)
    evictor2.begin_turn()
    evictor2.evict_to_fit([], step=1, store=store, window=4000, reply_tokens=2000)
    msgs2 = [
        _tool_msg("read_file", "c1", "a" * 3600),
        _tool_msg("read_file", "c2", "b" * 18000),
    ]
    with caplog.at_level("WARNING", logger="gaia.agents.base.context_eviction"):
        fired = evictor2.evict_to_fit(
            msgs2, step=2, store=store, window=4000, reply_tokens=2000
        )
    assert fired is not None
    assert "still exceeds context cap after clearing" in caplog.text
    assert "2000 room in 4000-token window" in caplog.text


def test_claude_init_uses_claude_model_not_local_model_id():
    agent = _make_agent(
        "fireworks.minimax-m3",
        context_eviction="auto",
        use_claude=True,
        claude_model="claude-sonnet-5",
    )
    assert agent.context_eviction_enabled is False
    assert agent._context_evictor is None
    assert agent._fit_evictor is not None


def test_stale_chat_get_stats_does_not_undercount_live_tokens():
    agent = _large_probe_agent(
        "fireworks.deepseek-v4p1-flash",
        result_chars=12000,
        context_eviction="auto",
        max_output_tokens=4096,
        max_steps=5,
    )
    evictor = agent._fit_evictor
    evictor.begin_turn()
    evictor.note_sent_request_tokens(5000)
    evictor.note_prompt_tokens({"prompt_tokens": 1200})
    assert evictor.live_tokens == 1200
    assert evictor._measured_request_tokens == 5000
    # Missing/stale stats must clear _sent_request_tokens so the next call re-measures.
    evictor.note_sent_request_tokens(11000)
    evictor.note_prompt_tokens(None)
    assert evictor._sent_request_tokens is None
    assert evictor._measured_request_tokens == 5000

    # Through _record_step_stats with response_stats=None, chat.get_stats() is NOT paired.
    agent.chat = MagicMock()
    agent.chat.get_stats = MagicMock(return_value={"prompt_tokens": 999})
    evictor.note_sent_request_tokens(15000)
    agent._record_step_stats(None, 2, MagicMock(has_llm_calls=lambda: True), [])
    assert evictor.live_tokens == 1200
    assert evictor._sent_request_tokens is None
