# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A streamed reply's reasoning never reaches the caller's text or the history.

The Lemonade provider streams a thinking model's ``reasoning_content`` wrapped
in ``<think>`` … ``</think>``. ``AgentSDK.send_stream`` feeds Telegram,
``gaia chat`` and Talk, which show ``chunk.text`` as it is.
"""

from unittest.mock import MagicMock, patch

import pytest

from gaia.chat.sdk import AgentConfig, AgentSDK, SimpleChat
from gaia.llm.reasoning import ReasoningOnlyReplyError

REASONING = "The user wants the code word PINEAPPLE. I should reply with it.\n"


def _sdk(chunks, finish_reason="stop", reasoning=None, **config):
    client = MagicMock()
    client.generate.side_effect = lambda *_a, **_k: iter(chunks)
    client.chat.side_effect = lambda *_a, **_k: iter(chunks)
    client.get_last_usage.return_value = None
    client.get_last_finish_reason.return_value = finish_reason
    client.get_last_reasoning.return_value = reasoning
    with patch("gaia.chat.sdk.create_client", return_value=client):
        sdk = AgentSDK(config=AgentConfig(**config))
    sdk.get_stats = lambda: {}
    return sdk


def _shown(sdk, message="hi"):
    chunks = list(sdk.send_stream(message))
    assert chunks[-1].is_complete
    return "".join(c.text for c in chunks if not c.is_complete), chunks[-1]


@pytest.mark.parametrize("system_prompt", [None, "Be brief."])
def test_only_the_answer_is_shown_and_stored(system_prompt):
    sdk = _sdk(
        ["<think>", REASONING, "</think>", "\n\n", "PINE", "APPLE"],
        reasoning=REASONING,
        system_prompt=system_prompt,
    )

    text, final = _shown(sdk)

    assert text == "PINEAPPLE"
    assert final.reasoning == REASONING
    assert sdk.get_history() == ["user: hi", "gaia: PINEAPPLE"]


def test_the_next_turn_is_not_sent_the_old_reasoning():
    sdk = _sdk(["<think>", REASONING, "</think>", "PINEAPPLE"], system_prompt="x")
    _shown(sdk)

    _shown(sdk, "again")

    sent = sdk.llm_client.chat.call_args.args[0]
    assert all("think>" not in m["content"] for m in sent)
    assert all(REASONING.strip() not in m["content"] for m in sent)


@pytest.mark.parametrize("size", [1, 2, 3, 5, 7])
def test_a_tag_split_across_chunks_never_leaks(size):
    raw = f"<think>{REASONING}</think>PINEAPPLE"
    sdk = _sdk([raw[i : i + size] for i in range(0, len(raw), size)])

    text, _ = _shown(sdk)

    assert text == "PINEAPPLE"
    assert sdk.get_history()[-1] == "gaia: PINEAPPLE"


def test_a_long_think_still_yields_chunks_so_callers_see_progress():
    sdk = _sdk(["<think>", "a\n", "b\n", "c\n", "</think>", "ok"])

    chunks = list(sdk.send_stream("hi"))

    assert [c.text for c in chunks if not c.is_complete] == ["", "", "", "", "", "ok"]


@pytest.mark.parametrize(
    "chunks, finish_reason",
    [
        (["<think>", REASONING], "length"),  # the stream ended mid-thought
        (["<think>", REASONING, "</think>"], "length"),
        (["<think>", REASONING, "</think>", "\n\n  "], "length"),
    ],
)
def test_a_reply_that_is_all_reasoning_fails_loudly(chunks, finish_reason):
    sdk = _sdk(chunks, finish_reason, max_tokens=512)
    shown = []

    with pytest.raises(ReasoningOnlyReplyError, match="512-token budget") as err:
        for chunk in sdk.send_stream("hi"):
            shown.append(chunk.text)

    assert "max_tokens" in str(err.value)
    assert "".join(shown).strip() == ""
    assert sdk.get_history() == []  # the failed turn left no empty answer behind


def test_reasoning_that_ended_without_hitting_the_budget_does_not_blame_it():
    sdk = _sdk(["<think>", REASONING, "</think>"], "stop")

    with pytest.raises(ReasoningOnlyReplyError, match="finish_reason=stop"):
        list(sdk.send_stream("hi"))


@pytest.mark.parametrize(
    "chunks",
    [
        ["  Hello", " there.\n", "\n"],
        ["\n", "a < b", " and <", "/div>"],
        ["<", "b>bold</b>"],
    ],
)
def test_a_reply_with_no_reasoning_passes_through_byte_for_byte(chunks):
    sdk = _sdk(chunks)

    text, final = _shown(sdk)

    assert text == "".join(chunks)
    assert sdk.get_history()[-1] == "gaia: " + "".join(chunks)
    assert final.reasoning is None


def test_a_think_tag_the_answer_quotes_is_kept():
    """Only a block the reply opens with is reasoning; the provider always
    puts its reasoning first, and defangs any tag inside it."""
    reply = "Qwen wraps reasoning in <think> tags and closes with </think>."
    sdk = _sdk(["Qwen wraps reasoning in <th", "ink> tags and closes with </think>."])

    text, _ = _shown(sdk)

    assert text == reply
    assert sdk.get_history()[-1] == f"gaia: {reply}"


def test_simple_chat_ask_stream_shows_only_the_answer():
    chat = SimpleChat.__new__(SimpleChat)
    chat._sdk = _sdk(["<think>", REASONING, "</think>", "PINEAPPLE"])

    assert "".join(chat.ask_stream("hi")) == "PINEAPPLE"


def test_send_messages_stream_keeps_the_raw_stream_for_the_agent_loop():
    """The agent loop shows reasoning live from the ``<think>`` block, so this
    lower-level stream is left as the provider sent it."""
    raw = ["<think>", REASONING, "</think>", "PINEAPPLE"]
    sdk = _sdk(raw, reasoning=REASONING)

    chunks = list(sdk.send_messages_stream([{"role": "user", "content": "hi"}]))

    assert "".join(c.text for c in chunks if not c.is_complete) == "".join(raw)
    assert chunks[-1].reasoning == REASONING
