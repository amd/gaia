# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Adversarial tests for tool-output eviction: nothing lost, nothing orphaned.

Every stub a request carries must read back, byte for byte, through the real
``read_tool_output`` tool; every tool call keeps exactly one result; limits,
env overrides, a full archive, the TTL, a Stop and a second turn must never
leave a stub pointing at nothing.
"""

# pylint: disable=protected-access

import copy
import json
import re
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base import artifacts
from gaia.agents.base.agent import Agent
from gaia.agents.base.artifacts import ArtifactStore
from gaia.agents.base.context_eviction import (
    CONTEXT_EVICTION_ENV_VAR,
    EVICT_KEEP_ENV_VAR,
    EVICT_MIN_BATCH_ENV_VAR,
    EVICT_THRESHOLD_ENV_VAR,
    ContextEvictor,
    request_tokens,
)
from gaia.agents.base.history_compaction import _transcript
from gaia.agents.base.tools import _TOOL_REGISTRY, tool
from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

_TOOL = "emit_for_adversarial_test"
_OVERHEAD_TOKENS = 3000
_STUB = re.compile(
    r"^\[evicted: .*read_tool_output\(artifact=(output_[0-9a-f]+), ([^)]*)\) "
    r"fetches it\]$",
    re.DOTALL,
)
#: What the tool returns, by key; each test sets its own.
_OUTPUTS = {}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia-home"))
    monkeypatch.setenv("GAIA_DAEMON_HOME", str(tmp_path / "daemon-home"))
    for name in (
        CONTEXT_EVICTION_ENV_VAR,
        EVICT_THRESHOLD_ENV_VAR,
        EVICT_KEEP_ENV_VAR,
        EVICT_MIN_BATCH_ENV_VAR,
    ):
        monkeypatch.delenv(name, raising=False)
    snapshot = dict(_TOOL_REGISTRY)
    _OUTPUTS.clear()
    yield
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(snapshot)


class _EmitAgent(Agent):
    def _get_system_prompt(self) -> str:
        return "test"

    def _register_tools(self) -> None:
        @tool
        def emit_for_adversarial_test(key: str) -> str:
            """Return the output stored under key."""
            return _OUTPUTS[key]


def _make_agent(**kwargs) -> _EmitAgent:
    kwargs.setdefault("context_eviction", "on")
    with patch("gaia.agents.base.agent.AgentSDK"):
        return _EmitAgent(
            silent_mode=True,
            skip_lemonade=True,
            model_id=DEFAULT_MODEL_NAME,
            max_steps=80,
            **kwargs,
        )


def _calls(*pairs) -> str:
    """One response with a native call per ``(call_id, key)``."""
    return json.dumps(
        {
            "__tool_calls__": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for call_id, name, args in pairs
            ],
            "finish_reason": "tool_calls",
        }
    )


def _emit(call_id, key):
    return (call_id, _TOOL, {"key": key})


def _drive(agent, plan, overhead=_OVERHEAD_TOKENS, on_send=None):
    """Answer each request from *plan* (a reply or a callable of the messages)."""
    sent = []

    def _send(*_, **kwargs):
        messages = copy.deepcopy(kwargs["messages"])
        sent.append(messages)
        if on_send is not None:
            on_send(len(sent), messages)
        step = plan[len(sent) - 1] if len(sent) <= len(plan) else "done"
        reply = step(messages) if callable(step) else step
        size = overhead + request_tokens(messages, "", [])
        return SimpleNamespace(
            text=reply, stats={"prompt_tokens": size, "completion_tokens": 20}
        )

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat
    return sent


def _text(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict))
    return None


def _tool_texts(messages):
    return [_text(m) for m in messages if m.get("role") == "tool"]


def _reader(agent):
    return agent._output_reader_entry["function"]


def _read_back(agent, stub):
    """Everything *stub* names, paged to its end through ``read_tool_output``."""
    match = _STUB.match(stub)
    assert match, stub
    handle, raw = match.groups()
    args = {k: int(v) for k, v in (p.split("=") for p in raw.split(", "))}
    read = _reader(agent)
    page = read(handle, **args)
    out = page["content"]
    while page.get("remaining"):
        page = read(handle, offset=page["next_offset"], limit=page["remaining"])
        out += page["content"]
    return out, "entry" in args and args.get("entry") == 1 and len(args) == 1


def _assert_lossless(agent, sent):
    """Every stub in every request reads back as the text it replaced."""
    full = {}
    checked = 0
    for messages in sent:
        for k, text in enumerate(_tool_texts(messages)):
            if _STUB.match(text) is None:
                full.setdefault(k, text)
                continue
            original = full[k]
            got, whole = _read_back(agent, text)
            if whole:
                assert got == original
            else:
                # An aged page points back at its range: the same content.
                assert got == json.loads(original)["content"]
            checked += 1
    return checked


def _assert_paired(messages):
    """Each call has exactly one result, in order; no result lacks a call."""
    i = 0
    while i < len(messages):
        message = messages[i]
        assert message.get("role") != "tool", f"orphaned result at {i}"
        if message.get("role") == "assistant" and message.get("tool_calls"):
            ids = [c["id"] for c in message["tool_calls"]]
            j = i + 1
            got = []
            while j < len(messages) and messages[j].get("role") == "tool":
                got.append(messages[j]["tool_call_id"])
                j += 1
            assert got == ids, (i, ids, got)
            i = j
            continue
        i += 1


def _no_stubs(messages):
    blob = json.dumps(messages, ensure_ascii=False)
    return "[evicted: " not in blob


def _hot(**kwargs) -> ContextEvictor:
    kwargs.setdefault("threshold_tokens", 10)
    kwargs.setdefault("keep_steps", 1)
    kwargs.setdefault("min_batch_tokens", 1)
    evictor = ContextEvictor(**kwargs)
    evictor.note_prompt_tokens({"prompt_tokens": 10**6})
    return evictor


def _tool_msg(call_id, text, name="read_file"):
    return {
        "role": "tool",
        "name": name,
        "tool_call_id": call_id,
        "content": [{"type": "text", "text": text}],
    }


def _assistant(*pairs):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
            for call_id, name, args in pairs
        ],
    }


def _evict_one(text, store=None, name="read_file"):
    """*text* as an aged result, evicted; returns ``(messages, store)``."""
    store = store or ArtifactStore()
    messages = [
        {"role": "user", "content": "go"},
        _assistant(("c1", name, {"path": "a"})),
        _tool_msg("c1", text, name),
    ]
    evictor = _hot()
    evictor.evict(messages, 1, store, window=10**6)
    evictor.evict(messages, 3, store, window=10**6)
    return messages, store


class _StoreHost:
    """Just enough of an agent for the real ``read_tool_output`` tool."""

    def __init__(self, store):
        with patch("gaia.agents.base.agent.AgentSDK"):
            self.agent = _EmitAgent(
                silent_mode=True, skip_lemonade=True, model_id=DEFAULT_MODEL_NAME
            )
        self.agent._output_artifacts = store


# ---------------------------------------------------------------------------
# 1. Nothing lost
# ---------------------------------------------------------------------------

_ZALGO = "é̈⃝"
_RTL = "שלום مرحبا ‮‬"
_EMOJI = "\U0001f469‍\U0001f4bb\U0001f1fa\U0001f1f8\U0001f3fd"


def _exotic(chars):
    """Unicode whose clusters straddle every 8000-char page boundary."""
    unit = _ZALGO + _RTL + _EMOJI + "\x00\x07\x1b[31m\r\n\t\udc80\ud800"
    return (unit * (chars // len(unit) + 1))[:chars]


_LOOKALIKES = {
    "stub": "[evicted: read_file path=x; 9 chars; read_tool_output(artifact="
    "output_00, entry=1) fetches it]" + "payload " * 200,
    "earlier": "[earlier output of read_file]\n" + "payload " * 200,
    "put-away": "[Not shown, put away to save context: x]" + "payload " * 200,
}


@pytest.mark.parametrize(
    "text",
    [
        "x" * (3 * 1024 * 1024 + 7),
        _exotic(20011),
        "\udc80\udcff\ud800" * 700,
        "‮" * 401 + "abc",
    ],
    ids=["3mb", "unicode-straddling-pages", "lone-surrogates", "rtl-override"],
)
def test_an_evicted_output_reads_back_byte_for_byte(text):
    messages, store = _evict_one(text)
    stub = _text(messages[2])
    assert stub.startswith("[evicted: read_file path=a;")
    got, whole = _read_back(_StoreHost(store).agent, stub)
    assert whole and got == text


def test_an_empty_or_short_output_is_never_evicted():
    for text in ("", "x" * 400):
        messages, _ = _evict_one(text)
        assert _text(messages[2]) == text


@pytest.mark.parametrize("kind", sorted(_LOOKALIKES))
def test_real_output_that_looks_like_a_stub_is_never_lost(kind):
    # A prefix that reads as a stub is kept whole: in context, so not lost.
    text = _LOOKALIKES[kind]
    messages, store = _evict_one(text)
    got = _text(messages[2])
    assert got == text or _read_back(_StoreHost(store).agent, got) == (text, True)


def test_a_json_output_naming_a_live_handle_is_archived_itself():
    """It used to point at the named archive, and its own text was gone."""
    store = ArtifactStore()
    other = store.put("someone else's output")
    text = json.dumps({"artifact": other, "secret": "S" * 1000})
    messages, _ = _evict_one(text, store)
    got, whole = _read_back(_StoreHost(store).agent, _text(messages[2]))
    assert whole and got == text


def test_a_real_condensed_result_reads_back_whole_and_keeps_its_handle():
    store = ArtifactStore()
    raw = "\n".join(f"line {n}" for n in range(2000))
    handle = store.put(raw)
    store.set_index(handle, [{"offset": 100, "length": 50}])
    condensed = json.dumps(
        {"shown": raw[:600], "artifact": handle, "index": [{"n": 1}]}
    )
    messages, _ = _evict_one(condensed, store)
    got, whole = _read_back(_StoreHost(store).agent, _text(messages[2]))
    assert whole and got == condensed
    # The original archive is untouched, so the condensed index still reads.
    assert store.read(handle, entry=1)["content"] == raw[100:150]


def test_a_forged_page_is_archived_not_pointed_at_other_text():
    store = ArtifactStore()
    handle = store.put_result("abcdefghij" * 100)
    for forged in (
        {"artifact": handle, "offset": 0, "content": "NOT THE ARCHIVE " * 50},
        {"artifact": handle, "offset": 0, "content": "abcdefghij", "x": "y" * 500},
    ):
        text = json.dumps(forged)
        messages, _ = _evict_one(text, store, name="read_tool_output")
        got, whole = _read_back(_StoreHost(store).agent, _text(messages[2]))
        assert whole and got == text


def test_a_true_page_points_back_at_its_range():
    store = ArtifactStore()
    original = _exotic(30000)
    handle = store.put_result(original)
    host = _StoreHost(store).agent
    page = _reader(host)(handle, entry=1)
    messages, _ = _evict_one(
        json.dumps(page, ensure_ascii=False), store, "read_tool_output"
    )
    got, whole = _read_back(host, _text(messages[2]))
    assert not whole and got == page["content"]


def test_a_multi_megabyte_output_survives_a_whole_turn():
    _OUTPUTS.update({"big": _exotic(2 * 1024 * 1024)})
    _OUTPUTS.update({f"k{n}": f"{n}:" + "q" * 6000 for n in range(8)})
    agent = _make_agent()
    plan = [_calls(_emit("c0", "big"))]
    plan += [_calls(_emit(f"c{n}", f"k{n}")) for n in range(1, 8)]
    plan += ["done"]
    sent = _drive(agent, plan)

    with patch("gaia.agents.base.history.context_window", return_value=16384):
        result = agent.process_query("go")

    assert _assert_lossless(agent, sent) > 0
    # The condensed result names the raw output; it pages back whole.
    condensed = json.loads(_tool_texts(sent[1])[0])
    read = _reader(agent)
    page = read(condensed["artifact"], offset=0, limit=8000)
    out = page["content"]
    while page["next_offset"] is not None:
        page = read(condensed["artifact"], offset=page["next_offset"], limit=8000)
        out += page["content"]
    assert out == _OUTPUTS["big"]
    assert _no_stubs(result["model_messages"])


# ---------------------------------------------------------------------------
# 2. Pairing
# ---------------------------------------------------------------------------


def test_parallel_calls_with_partial_eviction_and_reused_ids_stay_paired():
    _OUTPUTS.update(
        {"big": "B" * 9000, "small": "tiny", "mid": "M" * 5000, "z": "Z" * 6000}
    )
    agent = _make_agent()
    plan = [
        _calls(_emit("p1", "big"), _emit("p2", "small"), _emit("p3", "mid")),
        # The backend reuses call ids from the first response.
        _calls(_emit("p1", "z"), _emit("p2", "big")),
    ]
    plan += [_calls(_emit(f"r{n}", "z")) for n in range(6)]
    plan += ["done"]
    sent = _drive(agent, plan)

    with patch("gaia.agents.base.history.context_window", return_value=16384):
        result = agent.process_query("go")

    for messages in sent:
        _assert_paired(messages)
    _assert_paired(result["model_messages"])
    assert _assert_lossless(agent, sent) > 0
    last = _tool_texts(sent[-1])
    # Only the large parallel results went; the short one stays.
    assert last[1] == "tiny" and last[0].startswith("[evicted: ")


def test_a_reused_call_id_stub_names_its_own_call():
    store = ArtifactStore()
    messages = [
        {"role": "user", "content": "go"},
        _assistant(("c1", "read_file", {"path": "first.txt"})),
        _tool_msg("c1", "first " * 100),
        _assistant(("c1", "read_file", {"path": "second.txt"})),
        _tool_msg("c1", "second " * 100),
    ]
    evictor = _hot()
    evictor.evict(messages, 1, store, window=10**6)
    evictor.evict(messages, 4, store, window=10**6)
    assert "path=first.txt" in _text(messages[2])
    assert "path=second.txt" in _text(messages[4])


# ---------------------------------------------------------------------------
# 3. Boundaries
# ---------------------------------------------------------------------------


def _aged(count=4, chars=2000):
    store = ArtifactStore()
    messages = [{"role": "user", "content": "go"}]
    evictor = ContextEvictor(threshold_tokens=1000, keep_steps=1, min_batch_tokens=1)
    for step in range(1, count + 1):
        messages.append(_tool_msg(f"c{step}", f"r{step}:" + "z" * chars))
        evictor.evict(messages, step + 1, store, window=10**6)
    return evictor, messages, store


@pytest.mark.parametrize("delta, fires", [(-1, False), (0, False), (1, True)])
def test_the_threshold_fires_only_strictly_above(delta, fires):
    evictor, messages, store = _aged()
    evictor.note_prompt_tokens({"prompt_tokens": 1000 + delta})
    assert (evictor.evict(messages, 6, store, window=10**6) is not None) is fires


def test_keep_steps_one_keeps_only_the_latest_step():
    evictor, messages, store = _aged()
    evictor.note_prompt_tokens({"prompt_tokens": 5000})
    # At step 5, result 4 came from the step just before.
    evictor.evict(messages, 5, store, window=10**6)
    stubbed = [t.startswith("[evicted: ") for t in _tool_texts(messages)]
    assert stubbed == [True, True, True, False]


@pytest.mark.parametrize("keep", [0, -1, True, 1.5, "3"])
def test_keep_steps_below_one_is_rejected_everywhere(keep, monkeypatch):
    with pytest.raises(ValueError, match="keep_steps must be a positive integer"):
        ContextEvictor(keep_steps=keep)
    with pytest.raises(ValueError, match="keep_steps must be a positive integer"):
        _make_agent(context_eviction_keep_steps=keep)


@pytest.mark.parametrize("name", ["threshold_tokens", "min_batch_tokens"])
@pytest.mark.parametrize("value", [0, -5, 2.0, False])
def test_a_zero_or_odd_limit_is_rejected_not_read_as_the_default(name, value):
    with pytest.raises(ValueError, match=f"{name} must be a positive integer"):
        ContextEvictor(**{name: value})


@pytest.mark.parametrize(
    "name", [EVICT_THRESHOLD_ENV_VAR, EVICT_KEEP_ENV_VAR, EVICT_MIN_BATCH_ENV_VAR]
)
@pytest.mark.parametrize("value", ["0", "-3", "1.5", "1e3", "lots", "", "   "])
def test_a_malformed_numeric_override_fails_at_construction(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        _make_agent()


@pytest.mark.parametrize("value", ["", "   ", "garbage", "1", "true"])
def test_a_malformed_mode_override_fails_at_construction(monkeypatch, value):
    monkeypatch.setenv(CONTEXT_EVICTION_ENV_VAR, value)
    with pytest.raises(ValueError, match=CONTEXT_EVICTION_ENV_VAR):
        _make_agent()


def test_one_output_larger_than_the_window_stays_whole_then_goes():
    store = ArtifactStore()
    huge = "H" * 200_000
    messages = [{"role": "user", "content": "go"}, _tool_msg("c1", huge)]
    evictor = ContextEvictor(keep_steps=1)
    evictor.note_prompt_tokens({"prompt_tokens": 60_000})
    # The latest step is always sent whole; the overflow retry covers it.
    assert evictor.evict(messages, 2, store, window=8192) is None
    assert _text(messages[1]) == huge
    evictor.note_prompt_tokens({"prompt_tokens": 60_000})
    assert evictor.evict(messages, 3, store, window=8192)["evicted_results"] == 1
    got, _ = _read_back(_StoreHost(store).agent, _text(messages[1]))
    assert got == huge


@pytest.mark.parametrize(
    "window, overhead", [(8192, 3000), (16384, 3000), (8192, 20000)]
)
def test_small_windows_stay_lossless_and_paired(window, overhead):
    """8K, 16K, and a window smaller than the fixed prompt alone."""
    _OUTPUTS.update({f"k{n}": f"{n}:" + "w" * 5000 for n in range(14)})
    agent = _make_agent()
    plan = [_calls(_emit(f"c{n}", f"k{n}")) for n in range(14)] + ["done"]
    sent = _drive(agent, plan, overhead=overhead)

    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query("go")

    assert len(sent) == 15
    assert _assert_lossless(agent, sent) > 0
    for n, messages in enumerate(sent[1:], start=0):
        _assert_paired(messages)
        # The newest result always arrives whole.
        assert _tool_texts(messages)[-1] == _OUTPUTS[f"k{n}"]
    assert _no_stubs(result["model_messages"])
    assert _no_stubs(result["conversation"])


# ---------------------------------------------------------------------------
# 4. Across turns
# ---------------------------------------------------------------------------


def _turn(agent, prefix, count=8, window=16384, recall=None):
    _OUTPUTS.update(
        {f"{prefix}{n}": f"{prefix}{n}:" + "t" * 5000 for n in range(count)}
    )
    plan = [_calls(_emit(f"{prefix}c{n}", f"{prefix}{n}")) for n in range(count)]
    if recall is not None:
        plan.append(_calls(("recall", "read_tool_output", recall)))
    plan.append("done")
    sent = _drive(agent, plan)
    with patch("gaia.agents.base.history.context_window", return_value=window):
        result = agent.process_query(f"turn {prefix}")
    return sent, result


def _first_stub(sent):
    for messages in sent:
        for text in _tool_texts(messages):
            if _STUB.match(text):
                return text
    raise AssertionError("nothing was evicted")


def test_an_archived_output_reads_on_the_next_turn_after_compaction_and_a_switch():
    agent = _make_agent(context_eviction="auto")
    sent1, result1 = _turn(agent, "a")
    stub = _first_stub(sent1)
    assert _no_stubs(result1["model_messages"])
    # Compaction summarises the recorded turns, which never carry a stub.
    assert "[evicted: " not in _transcript([result1["model_messages"]], 10**6)

    # Switch to a model with eviction off and back: the store stays.
    agent.apply_context_eviction("fireworks.deepseek-v4p1-flash", cloud=True)
    assert agent._context_evictor is None
    agent.apply_context_eviction(DEFAULT_MODEL_NAME, cloud=False)
    assert agent._context_evictor is not None

    agent.conversation_history = result1["model_messages"]
    handle = _STUB.match(stub).group(1)
    sent2, result2 = _turn(agent, "b", recall={"artifact": handle, "entry": 1}, count=2)
    recalled = json.loads(_tool_texts(sent2[-1])[-1])
    assert recalled["content"] == _OUTPUTS["a0"][: len(recalled["content"])]
    assert _no_stubs(result2["model_messages"])


def test_re_evicting_a_replayed_result_adds_no_archive_copy():
    agent = _make_agent()
    _, result = _turn(agent, "a")
    store = agent._output_artifacts
    agent.conversation_history = result["model_messages"]
    _turn(agent, "b")
    agent.conversation_history = agent.conversation_history
    _turn(agent, "c")
    texts = [v[1] for v in store._items.values()]
    for n in range(8):
        assert texts.count(_OUTPUTS[f"a{n}"]) <= 1


def test_two_agents_never_share_a_store():
    first, second = _make_agent(), _make_agent()
    sent, _ = _turn(first, "a")
    handle = _STUB.match(_first_stub(sent)).group(1)
    assert first._output_artifacts is not second._output_artifacts
    with pytest.raises(ValueError, match="Unknown output handle"):
        _reader(second)(handle, entry=1)


def test_a_turn_longer_than_the_ttl_keeps_every_stub_readable(monkeypatch):
    """Each model call takes 40 minutes; the TTL is an hour."""
    clock = {"now": 1000.0}
    monkeypatch.setattr(
        artifacts, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    agent = _make_agent()
    count = 10
    _OUTPUTS.update({f"k{n}": f"k{n}:" + "t" * 5000 for n in range(count)})
    plan = [_calls(_emit(f"c{n}", f"k{n}")) for n in range(count)]

    def _recall(messages):
        handle = _STUB.match(_tool_texts(messages)[0]).group(1)
        return _calls(("recall", "read_tool_output", {"artifact": handle}))

    plan += [_recall, "done"]

    def _tick(_n, _messages):
        clock["now"] += 2400

    sent = _drive(agent, plan, on_send=_tick)
    with patch("gaia.agents.base.history.context_window", return_value=16384):
        agent.process_query("go")

    recalled = json.loads(_tool_texts(sent[-1])[-1])
    assert recalled["content"] == _OUTPUTS["k0"]
    assert clock["now"] - 1000 > 6 * agent._output_artifacts.ttl
    assert _assert_lossless(agent, sent) > 0


def test_an_expired_page_source_puts_the_page_back_whole(monkeypatch):
    clock = {"now": 0.0}
    monkeypatch.setattr(
        artifacts, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    store = ArtifactStore(ttl=100)
    handle = store.put_result("p" * 5000)
    page = json.dumps(store.read(handle, entry=1))
    messages = [{"role": "user", "content": "go"}, _tool_msg("c1", page)]
    evictor = _hot()
    evictor.evict(messages, 1, store, window=10**6)
    evictor.evict(messages, 3, store, window=10**6)
    assert _text(messages[1]).startswith("[evicted: ")
    clock["now"] += 1000  # The page's source expires between steps.
    evictor.note_prompt_tokens({"prompt_tokens": 1})
    evictor.evict(messages, 4, store, window=10**6)
    assert _text(messages[1]) == page


# ---------------------------------------------------------------------------
# 5. Failure
# ---------------------------------------------------------------------------


def test_a_full_archive_keeps_results_whole_and_never_leaves_a_dead_stub(caplog):
    _OUTPUTS.update({f"k{n}": f"{n}:" + "f" * 5000 for n in range(12)})
    agent = _make_agent()
    # Room for two results; the rest cannot be archived.
    agent._output_artifacts.max_bytes = 10_100
    plan = [_calls(_emit(f"c{n}", f"k{n}")) for n in range(12)] + ["done"]
    sent = _drive(agent, plan)

    with patch("gaia.agents.base.history.context_window", return_value=16384):
        result = agent.process_query("go")

    assert result["status"] != "error", result.get("result")
    assert _assert_lossless(agent, sent) > 0
    whole = [t for t in _tool_texts(sent[-1]) if not t.startswith("[evicted: ")]
    assert len(whole) > 3
    assert "keeping it whole" in caplog.text


def test_a_full_archive_mid_batch_stubs_only_what_was_archived():
    store = ArtifactStore(max_bytes=3000)
    messages = [{"role": "user", "content": "go"}]
    messages += [_tool_msg(f"c{n}", f"{n}:" + "a" * 2000) for n in range(3)]
    evictor = _hot()
    evictor.evict(messages, 1, store, window=10**6)
    fired = evictor.evict(messages, 3, store, window=10**6)
    assert fired["evicted_results"] == 1
    host = _StoreHost(store).agent
    for message, n in zip(messages[1:], range(3)):
        text = _text(message)
        original = f"{n}:" + "a" * 2000
        assert text == original or _read_back(host, text) == (original, True)


def test_a_stop_after_an_eviction_leaves_a_valid_log():
    _OUTPUTS.update({f"k{n}": f"{n}:" + "s" * 5000 for n in range(12)})
    agent = _make_agent()
    agent.cancel_event = threading.Event()
    seen = {}

    def _stop_once_evicted(n, messages):
        if any(_STUB.match(t) for t in _tool_texts(messages)):
            seen.setdefault("at", n)
            if n >= seen["at"] + 1:
                agent.cancel_event.set()

    plan = [_calls(_emit(f"c{n}", f"k{n}")) for n in range(12)] + ["done"]
    sent = _drive(agent, plan, on_send=_stop_once_evicted)

    with patch("gaia.agents.base.history.context_window", return_value=16384):
        result = agent.process_query("go")

    assert "at" in seen and len(sent) < len(plan)
    _assert_paired(result["model_messages"])
    assert _no_stubs(result["model_messages"])
    logged = _tool_texts(result["model_messages"])
    assert logged == [_OUTPUTS[f"k{n}"] for n in range(len(logged))]
    assert _assert_lossless(agent, sent) > 0


def test_two_turns_racing_on_one_agent_lose_nothing():
    """The agent has no turn guard; shared evictor state must still not lose data."""
    agent = _make_agent()
    count = 10
    for tag in "AB":
        _OUTPUTS.update({f"{tag}{n}": f"{tag}{n}:" + "r" * 5000 for n in range(count)})
    sent = {"A": [], "B": []}
    barrier = threading.Barrier(2, timeout=10)

    def _send(*_, **kwargs):
        messages = copy.deepcopy(kwargs["messages"])
        tag = "A" if any(m.get("content") == "turn A" for m in messages) else "B"
        sent[tag].append(messages)
        n = len(sent[tag]) - 1
        if n == 2:
            barrier.wait()
        reply = _calls(_emit(f"{tag}c{n}", f"{tag}{n}")) if n < count else "done"
        size = _OVERHEAD_TOKENS + request_tokens(messages, "", [])
        return SimpleNamespace(
            text=reply, stats={"prompt_tokens": size, "completion_tokens": 20}
        )

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat
    errors = []

    def _run(tag):
        try:
            agent.process_query(f"turn {tag}")
        except Exception as e:  # noqa: BLE001 - surfaced by the assert below
            errors.append(e)

    with patch("gaia.agents.base.history.context_window", return_value=16384):
        threads = [threading.Thread(target=_run, args=(t,)) for t in "AB"]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)

    assert not errors, errors
    for tag in "AB":
        assert _assert_lossless(agent, sent[tag]) >= 0
        for messages in sent[tag]:
            _assert_paired(messages)


# ---------------------------------------------------------------------------
# Plan steps: no model call between them, so no fresh usage either
# ---------------------------------------------------------------------------


def test_a_20_step_text_plan_stays_under_a_16k_window():
    """A prompt-JSON plan runs 20 reads back to back; each request must still fit."""
    _OUTPUTS.update(
        {f"part{n:02}.txt": f"part{n:02}:" + "p" * 6000 for n in range(1, 21)}
    )
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _EmitAgent(
            silent_mode=True, skip_lemonade=True, context_eviction="on", max_steps=60
        )
    agent.streaming = False
    assert not agent._uses_native_tool_calls()
    plan = json.dumps(
        {
            "thought": "Read every part.",
            "goal": "Summarise the parts.",
            "plan": [
                {"tool": _TOOL, "tool_args": {"key": f"part{n:02}.txt"}}
                for n in range(1, 21)
            ],
        }
    )
    answer = json.dumps({"thought": "", "goal": "", "answer": "All 20 parts read."})
    replies = [plan, answer]
    sent, sizes = [], []

    def _send(*_, **kwargs):
        messages = copy.deepcopy(kwargs["messages"])
        sent.append(messages)
        size = _OVERHEAD_TOKENS + request_tokens(
            messages, kwargs.get("system_prompt") or "", kwargs.get("tools")
        )
        sizes.append(size)
        reply = replies[len(sent) - 1] if len(sent) <= len(replies) else answer
        return SimpleNamespace(
            text=reply, stats={"prompt_tokens": size, "completion_tokens": 20}
        )

    chat = MagicMock()
    chat.get_stats = MagicMock(return_value={})
    chat.send_messages = MagicMock(side_effect=_send)
    agent.chat = chat

    with patch("gaia.agents.base.history.context_window", return_value=16384):
        result = agent.process_query("read part01.txt to part20.txt")

    assert len(sent) >= 2
    assert max(sizes) < 16384, sizes
    texts = _tool_texts(sent[1])
    assert len(texts) == 20 and texts[-1] == _OUTPUTS["part20.txt"]
    assert sum(_STUB.match(t) is not None for t in texts) >= 10
    got, whole = _read_back(agent, texts[6])
    assert whole and got == _OUTPUTS["part07.txt"]
    # Text-format results are logged as recorded user messages, whole.
    logged = json.dumps(result["model_messages"], ensure_ascii=False)
    assert _no_stubs(result["model_messages"])
    for n in range(1, 21):
        assert _OUTPUTS[f"part{n:02}.txt"] in logged
