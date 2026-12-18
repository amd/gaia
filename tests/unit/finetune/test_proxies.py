# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import argparse
import json

import pytest

from ._scripts import load


@pytest.fixture
def rp():
    return load("record/record_proxy.py")


@pytest.fixture
def fp():
    return load("evaluate/fake_pc_proxy.py")


def test_to_teacher_readdresses_and_mirrors_thinking(rp):
    req = {
        "model": "Qwen3.5-2B-GGUF",
        "messages": [{"role": "user", "content": "hi"}],
        "max_completion_tokens": 100,
        "chat_template_kwargs": {"enable_thinking": True},
    }
    out = rp.to_teacher(req, "teacher-x")
    assert out["model"] == "teacher-x"
    assert "max_completion_tokens" not in out
    assert out["thinking"] == {"type": "enabled"}
    assert out["messages"] == req["messages"]
    assert req["model"] == "Qwen3.5-2B-GGUF"
    assert rp.to_teacher({"model": "m"}, "t")["thinking"] == {"type": "disabled"}


def test_teacher_target_defaults_to_the_upstream(rp):
    headers = {"Authorization": "Bearer upstream-key"}
    url, sent = rp.teacher_target(
        "http://127.0.0.1:1", "/api/v1/chat/completions", headers, "", ""
    )
    assert url == "http://127.0.0.1:1/api/v1/chat/completions"
    assert sent is headers


def test_teacher_target_swaps_in_the_other_servers_key(rp):
    headers = {"authorization": "Bearer upstream-key", "Accept": "text/event-stream"}
    url, sent = rp.teacher_target(
        "http://127.0.0.1:1",
        "/api/v1/chat/completions",
        headers,
        "http://t/api/v1/",
        "k2",
    )
    assert url == "http://t/api/v1/chat/completions"
    assert sent == {"Accept": "text/event-stream", "Authorization": "Bearer k2"}
    assert headers["authorization"] == "Bearer upstream-key"


def test_teacher_target_refuses_a_teacher_url_without_its_key(rp):
    with pytest.raises(SystemExit, match="FT_TEACHER_KEY"):
        rp.teacher_target("http://127.0.0.1:1", "/x", {}, "http://t/api/v1", "")


def test_record_row_keeps_only_student_fields(rp):
    req = {
        "model": "s",
        "messages": [1],
        "tools": [2],
        "temperature": 0.2,
        "stream": True,
        "thinking": {"type": "enabled"},
    }
    row = rp.record_row(
        req, {"content": "x"}, 200, 1.0, 2.345, "r1", by="student", step=1, handoff_k=4
    )
    assert row["request"] == {"messages": [1], "tools": [2], "temperature": 0.2}
    assert (row["status"], row["secs"], row["tag"]) == (200, 2.35, "r1")
    assert (row["by"], row["step"], row["handoff_k"]) == ("student", 1, 4)


def _sse(*chunks):
    return (
        "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode()
        + b"data: [DONE]\n\n"
    )


def test_merge_stream_rebuilds_text_reasoning_and_tool_calls(rp):
    raw = _sse(
        {"choices": [{"delta": {"reasoning_content": "th"}}]},
        {"choices": [{"delta": {"reasoning": "ink", "content": "Hel"}}]},
        {"choices": [{"delta": {"content": "lo"}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "c1",
                                "function": {"name": "read", "arguments": '{"p"'},
                            }
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]
                    }
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    )
    msg = rp.reply_of(raw, streamed=True)
    assert msg["content"] == "Hello"
    assert msg["reasoning_content"] == "think"
    assert msg["tool_calls"] == [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "read", "arguments": '{"p": 1}'},
        }
    ]
    assert msg["finish_reason"] == "tool_calls"


def test_reply_of_non_streamed(rp):
    raw = json.dumps(
        {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ]
        }
    ).encode()
    assert rp.reply_of(raw, streamed=False) == {
        "role": "assistant",
        "content": "ok",
        "finish_reason": "stop",
    }


@pytest.mark.parametrize(
    "name", ["record/record_proxy.py", "evaluate/fake_pc_proxy.py"]
)
def test_fake_system_info_reports_a_small_igpu_pc(name):
    info = {
        "Physical Memory": "128.00 GB",
        "devices": {"amd_npu": {"available": True}, "cpu": {"cores": 16}},
    }
    out = load(name).fake_system_info(info, 8, 2)
    assert out["Physical Memory"] == "8.00 GB"
    assert "amd_npu" not in out["devices"]
    assert out["devices"]["cpu"] == {"cores": 16}
    (gpu,) = out["devices"]["amd_gpu"]
    assert (gpu["vram_gb"], gpu["virtual_mem_gb"], gpu["integrated"]) == (2, 3.0, True)


def test_hide_models_in_a_listing(fp):
    data = {
        "data": [
            {"id": "Gemma", "downloaded": True},
            {"id": "Qwen", "downloaded": True},
        ]
    }
    out = fp.hide_models(json.loads(json.dumps(data)), {"Gemma"}, show_all=False)
    assert out["data"] == [{"id": "Qwen", "downloaded": True}]
    out = fp.hide_models(json.loads(json.dumps(data)), {"Gemma"}, show_all=True)
    assert out["data"][0] == {"id": "Gemma", "downloaded": False}


def test_hide_models_single_model(fp):
    assert fp.hide_models({"id": "Gemma", "downloaded": True}, {"Gemma"}, False) == {
        "id": "Gemma",
        "downloaded": False,
    }
    assert fp.hide_models({"id": "Qwen", "downloaded": True}, {"Gemma"}, False)[
        "downloaded"
    ]


def _turn(user, steps, history=()):
    """A request's messages: history, then a user turn the agent has replied to `steps` times."""
    msgs = [{"role": "system", "content": "sys"}, *history]
    msgs.append({"role": "user", "content": user})
    for i in range(steps):
        msgs.append(
            {"role": "assistant", "content": "", "tool_calls": [{"id": str(i)}]}
        )
        msgs.append({"role": "tool", "content": "ok"})
    return msgs


def test_handoff_plan_is_stable_across_one_turns_calls(rp):
    choices = list(range(1000))
    plans = [rp.handoff_plan(_turn("count rows", s), choices, "r1") for s in range(4)]
    assert [step for step, _ in plans] == [0, 1, 2, 3]
    assert len({k for _, k in plans}) == 1


def test_handoff_plan_counts_steps_since_the_last_user_message(rp):
    history = [
        {"role": "user", "content": "earlier"},
        {"role": "assistant", "content": "a"},
        {"role": "assistant", "content": "b"},
    ]
    step, _ = rp.handoff_plan(_turn("now", 2, history), [5], "")
    assert step == 2
    assert rp.handoff_plan([{"role": "system", "content": "s"}], [7, 9], "") == (0, 7)


def test_handoff_plan_differs_by_turn(rp):
    choices = list(range(1000))
    ks = {rp.handoff_plan(_turn(f"task {i}", 0), choices, "r1")[1] for i in range(8)}
    assert len(ks) > 1
    same_text = _turn("again", 0, [{"role": "user", "content": "again"}])
    assert (
        rp.handoff_plan(same_text, choices, "r1")[1]
        != rp.handoff_plan(_turn("again", 0), choices, "r1")[1]
    )
    assert (
        rp.handoff_plan(_turn("x", 0), choices, "r1")[1]
        != rp.handoff_plan(_turn("x", 0), choices, "r2")[1]
    )


def test_handoff_plan_reads_multipart_user_content(rp):
    parts = [{"type": "text", "text": "count "}, {"type": "text", "text": "rows"}]
    msgs = [{"role": "user", "content": parts}]
    assert rp.handoff_plan(msgs, list(range(1000)), "") == rp.handoff_plan(
        [{"role": "user", "content": "count rows"}], list(range(1000)), ""
    )


def test_routing_gives_the_student_steps_before_k_and_the_teacher_the_rest(rp):
    routed = [rp.who_answers(_turn("go", s), [3], "r1") for s in range(5)]
    assert [by for by, _, _ in routed] == ["student"] * 3 + ["teacher"] * 2
    assert [(step, k) for _, step, k in routed] == [(s, 3) for s in range(5)]
    assert rp.who_answers(_turn("go", 0), [0], "")[0] == "teacher"


def test_without_handoff_the_teacher_answers_every_call(rp):
    assert rp.who_answers(_turn("go", 0), [], "r1") == ("teacher", None, None)


def test_parse_handoff(rp):
    assert rp.parse_handoff("1,2, 4,999,") == [1, 2, 4, 999]
    assert rp.parse_handoff("") == []
    for bad in ("1,two", "-1"):
        with pytest.raises(argparse.ArgumentTypeError, match="--handoff"):
            rp.parse_handoff(bad)
