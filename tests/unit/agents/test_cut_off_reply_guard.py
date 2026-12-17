# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A reply the output-token limit cut off is never the final answer.

All three failed TheRock benchmark runs (tr-7998, tr-7998-cb, tr-8319-cb) ended
on a fireworks.deepseek-v4p1-flash reply that used the whole 8192-token output
budget. The provider dropped ``finish_reason=length``, so the loop took each
cut-off reply as the final answer after ~30 of 150 steps: two were unfinished
reasoning handed back as text, one a tool call cut off mid-argument.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from gaia import cli_agent
from gaia.agents.base.agent import (
    _CUT_OFF_ALL_THINKING_PROMPT,
    _CUT_OFF_CONTINUE_PROMPT,
    _CUT_OFF_FAILURE_ANSWER,
    _MAX_CUT_OFF_CONTINUATIONS,
    Agent,
)
from gaia.agents.base.verification import strip_verification_scope
from gaia.chat.sdk import AgentConfig, AgentSDK
from gaia.llm.providers.lemonade import LemonadeProvider

# The final model replies of the three failed runs. tr-7998 is verbatim; the
# other two are 38-39K characters, so their opening and closing paragraphs are
# kept verbatim.
TR7998_REPLY = (
    "Baseline confirmed empirically just now:\n\n"
    "**58 passed** (+19 subtests), rc=0 \u2014 recorded above from an actual "
    "run this turn (`pytest -q`).\n\n"
    "Now let me make the fix real rather than describing it. First change "
    "\u2014 teach the loader about components that have no node of their own:"
    "\n\n<\uff5cDSML\uff5c calls>\n"
    '<\uff5cDSML\uff5c invoke name="edit_file">\n'
    '<\uff5cDSML\uff5c parameter name="file_path" string="true">'
    "/Users/Shared/gaia-bench-work/runs-therock/fireworks_deepseek-v4p1-flash/"
    "tr-7998/test_tools/determine_rocm_test_dependencies.py"
    "</\uff5cDSML\uff5c parameter>\n"
    '<\uff5cDSML\uff5c parameter name="old_content" string="true">Algorithm\n'
    "---------\n1. Load the consumer graph.\n"
    "2. For each changed subproject, walk its `consumers` edges to a depth set "
    "by the\n   component's policy level (see the level ladder below).\n"
    "3. UNION the per-subproject walk results across all changed subprojects"
)
TR7998_CB_REPLY = (
    "Now I understand the domain. Let me think about the fix.\n\n"
    "The problem: TensileLite is bundled inside hipblaslt and hipsparselt, has "
    "no CMake target, so no node in the consumer graph. A change confined to "
    "TensileLite selects no tests at all.\n\n"
    "Edge interplay:_apply_policies include/exclude none default fine optional "
    "future exclude hipplas possible demonstration unnecessary avoid clutter "
    "keep minimal clean table w explanatory comment block matching file tone "
    "rich commentary"
)
TR8319_CB_REPLY = (
    "Now I understand the structure. The fix: gfx90a is postsubmit-only, but "
    "on PRs with `ci:run-all-archs` it gets selected (all families) and "
    "tested. It should only be tested when the gfx90a label is explicitly "
    "added.\n\n"
    "The cleanest fix consistent with the existing design: add "
    "`trigger_test_label_only: True` to gfx90a's linux entry in the "
    "postsubmit matrix. That flag already exists and does exactly this \u2014 "
    "only run tests when the family's label is present on the PR, bypassed on "
    "workflow_dispatch.\n\n"
    "Proceed baseline suite first then edits sequential verify compile "
    "each(python-m py_com pile or read_file validation auto reports syntax "
    "errors good!).\n\n"
    "Finally rerun full targeted"
)
FAILED_RUN_REPLIES = [
    pytest.param(TR7998_REPLY, id="tr-7998-cut-off-tool-call"),
    pytest.param(TR7998_CB_REPLY, id="tr-7998-cb-cut-off-reasoning"),
    pytest.param(TR8319_CB_REPLY, id="tr-8319-cb-cut-off-reasoning"),
]

EDIT_CALL = json.dumps(
    {
        "thought": "",
        "tool": "edit_file",
        "tool_args": {
            "file_path": "build_tools/github_actions/amdgpu_family_matrix.py",
            "old_content": '"gfx90a": {',
            "new_content": '"gfx90a": {"trigger_test_label_only": True,',
        },
    }
)


class _DummyAgent(Agent):
    def _get_system_prompt(self) -> str:
        return "You are a test agent."

    def _register_tools(self) -> None:
        pass

    def _create_console(self):
        from gaia.agents.base.console import AgentConsole

        return AgentConsole()


@pytest.fixture(autouse=True)
def _no_edit_verification(monkeypatch):
    """Opt out of the post-edit read-back.

    ``_register_edit_file`` below is a stub that records a path and writes
    nothing, so the read-back would correctly report that file missing and
    spend a repair step on it. These tests pin the loop's exact model-call
    count for the cut-off guard, which that extra call would move.
    """
    monkeypatch.setenv("GAIA_AGENT_VERIFY_EDITS", "0")


@pytest.fixture
def agent():
    with patch("gaia.agents.base.agent.AgentSDK"):
        a = _DummyAgent(silent_mode=True, skip_lemonade=True)
        a.streaming = False
        a.console.confirm_tool_execution = MagicMock(return_value=True)
        return a


def _register_edit_file(agent):
    edits = []

    def _edit_file(file_path, old_content, new_content):
        edits.append(file_path)
        return {"status": "success", "file_path": file_path}

    agent._instance_tools = {
        "edit_file": {
            "name": "edit_file",
            "description": "stub",
            "parameters": {
                "file_path": {"type": "string", "required": True},
                "old_content": {"type": "string", "required": True},
                "new_content": {"type": "string", "required": True},
            },
            "function": _edit_file,
            "atomic": True,
        }
    }
    return edits


def _stub_chat(agent, *replies):
    """``replies`` are ``(text, finish_reason)`` pairs, served in order."""
    replies = list(replies)
    sent = []

    def _send(messages, *_, **__):
        sent.append([dict(m) for m in messages])
        text, finish_reason = replies.pop(0)
        resp = MagicMock()
        resp.text = text
        resp.stats = {}
        resp.finish_reason = finish_reason
        return resp

    agent.chat = MagicMock()
    agent.chat.send_messages = MagicMock(side_effect=_send)
    return sent


def _stub_chat_stream(agent, *replies):
    """Same contract as ``_stub_chat``, over the streaming API.

    The loop reads the finish reason off the terminator chunk here, not the
    response object, so the non-streaming tests cannot cover this path — and
    streaming is what the Agent UI runs.
    """
    replies = list(replies)
    sent = []

    def _send_stream(messages, *_, **__):
        sent.append([dict(m) for m in messages])
        text, finish_reason = replies.pop(0)
        for piece in (text[: len(text) // 2], text[len(text) // 2 :]):
            chunk = MagicMock()
            chunk.is_complete = False
            chunk.text = piece
            yield chunk
        terminator = MagicMock()
        terminator.is_complete = True
        terminator.text = ""
        terminator.stats = {}
        terminator.finish_reason = finish_reason
        yield terminator

    agent.chat = MagicMock()
    agent.chat.send_messages_stream = MagicMock(side_effect=_send_stream)
    return sent


def _final(result):
    return strip_verification_scope(result["result"]).strip()


@pytest.mark.parametrize("reply", FAILED_RUN_REPLIES)
def test_cut_off_reply_is_continued_not_answered(agent, reply):
    edits = _register_edit_file(agent)
    sent = _stub_chat(
        agent,
        (reply, "length"),
        (EDIT_CALL, "tool_calls"),
        ("Added trigger_test_label_only to gfx90a.", "stop"),
    )

    result = agent.process_query("Fix gfx90a PR testing", max_steps=20)

    assert len(sent) == 3
    assert sent[1][-2] == {"role": "assistant", "content": reply}
    assert "cut off at the output-token limit" in sent[1][-1]["content"]
    assert edits == ["build_tools/github_actions/amdgpu_family_matrix.py"]
    assert _final(result) == "Added trigger_test_label_only to gfx90a."


def test_cut_off_reply_is_continued_when_streaming(agent):
    agent.streaming = True
    edits = _register_edit_file(agent)
    sent = _stub_chat_stream(
        agent,
        (TR8319_CB_REPLY, "length"),
        (EDIT_CALL, "tool_calls"),
        ("Added trigger_test_label_only to gfx90a.", "stop"),
    )

    result = agent.process_query("Fix gfx90a PR testing", max_steps=20)

    assert len(sent) == 3
    assert sent[1][-2] == {"role": "assistant", "content": TR8319_CB_REPLY}
    assert "cut off at the output-token limit" in sent[1][-1]["content"]
    assert edits == ["build_tools/github_actions/amdgpu_family_matrix.py"]
    assert _final(result) == "Added trigger_test_label_only to gfx90a."


def test_complete_streamed_reply_is_not_reprompted(agent):
    agent.streaming = True
    answer = "gfx90a is AMD's CDNA 2 architecture, used by the MI200 series."
    sent = _stub_chat_stream(agent, (answer, "stop"))

    result = agent.process_query("What about gfx90a?", max_steps=10)

    assert len(sent) == 1
    assert _final(result) == answer


def test_empty_cut_off_reply_is_continued(agent):
    # Claude returns "" with finish_reason "length" when thinking used the budget.
    sent = _stub_chat(
        agent,
        ("", "length"),
        ("gfx90a is the MI200 series.", "stop"),
    )

    result = agent.process_query("What about gfx90a?", max_steps=10)

    assert len(sent) == 2
    assert "cut off at the output-token limit" in sent[1][-1]["content"]
    assert _final(result) == "gfx90a is the MI200 series."


def _stub_thinking_chat(agent, *replies):
    """``replies`` are ``(text, finish_reason, reasoning, stats)``, served in order."""
    replies = list(replies)
    sent = []

    def _send(messages, *_, **__):
        sent.append([dict(m) for m in messages])
        text, finish_reason, reasoning, stats = replies.pop(0)
        resp = MagicMock()
        resp.text = text
        resp.stats = stats
        resp.reasoning = reasoning
        resp.finish_reason = finish_reason
        return resp

    agent.chat = MagicMock()
    agent.chat.send_messages = MagicMock(side_effect=_send)
    return sent


_DONE = ("gfx90a is the MI200 series.", "stop", None, {})


@pytest.mark.parametrize(
    "reasoning, stats",
    [
        ("Let me work out every case first...", {}),
        (None, {"reasoning_tokens": 32768}),  # counted, text not returned
    ],
)
def test_a_reply_that_was_all_thinking_is_told_to_act_not_to_continue(
    agent, reasoning, stats
):
    """Thinking is not carried over, so "continue" restarts it and it runs out again.

    Two real turns ended this way: three replies in a row spent all 32,768
    output tokens on reasoning, and the turn failed with nothing done.
    """
    sent = _stub_thinking_chat(agent, ("", "length", reasoning, stats), _DONE)

    agent.process_query("What about gfx90a?", max_steps=10)

    nudge = sent[1][-1]["content"]
    assert nudge == _CUT_OFF_ALL_THINKING_PROMPT
    assert "whole limit went on thinking" in nudge
    assert "make one tool call now" in nudge


def _stub_effort_chat(agent, *replies):
    """Like ``_stub_thinking_chat``, recording each call's ``reasoning_effort``."""
    replies = list(replies)
    efforts = []

    def _send(messages, *_, **kwargs):
        efforts.append(kwargs.get("reasoning_effort", "unset"))
        text, finish_reason, reasoning, stats = replies.pop(0)
        resp = MagicMock()
        resp.text = text
        resp.stats = stats
        resp.reasoning = reasoning
        resp.finish_reason = finish_reason
        return resp

    agent.chat = MagicMock()
    agent.chat.send_messages = MagicMock(side_effect=_send)
    return efforts


_ALL_THINKING = ("", "length", None, {"reasoning_tokens": 32768})


def _register_lookup(agent):
    agent._instance_tools = {
        "lookup": {
            "name": "lookup",
            "description": "stub",
            "parameters": {"key": {"type": "string", "required": True}},
            "function": lambda key: {"status": "success", "value": key.upper()},
            "atomic": True,
        }
    }


def _lookup(key):
    call = {"thought": "look", "tool": "lookup", "tool_args": {"key": key}}
    return (json.dumps(call), "stop", None, {})


def test_the_request_after_an_all_thinking_cut_off_asks_for_the_least_thinking(
    agent,
):
    """The nudge alone lost 17 turns: the model thought the limit away again."""
    agent.model_id = "fireworks.deepseek-v4p1-flash"
    _register_lookup(agent)
    efforts = _stub_effort_chat(agent, _ALL_THINKING, _lookup("gfx90a"), _DONE)

    agent.process_query("What about gfx90a?", max_steps=10)

    # Only the request right after the cut-off; the next one thinks as usual.
    assert efforts == ["unset", "none", "unset"]


def test_a_second_all_thinking_cut_off_keeps_the_effort_low_for_the_turn(agent):
    """One task lost half its time to three whole replies of thinking."""
    agent.model_id = "fireworks.deepseek-v4p1-flash"
    _register_lookup(agent)
    efforts = _stub_effort_chat(
        agent,
        _ALL_THINKING,
        _lookup("gfx90a"),
        _ALL_THINKING,
        _lookup("gfx90b"),
        _DONE,
    )

    agent.process_query("What about gfx90a?", max_steps=10)

    assert efforts == ["unset", "none", "unset", "none", "none"]


def test_the_low_effort_does_not_carry_into_the_next_turn(agent):
    agent.model_id = "fireworks.deepseek-v4p1-flash"
    _register_lookup(agent)
    efforts = _stub_effort_chat(
        agent,
        _ALL_THINKING,
        _lookup("gfx90a"),
        _ALL_THINKING,
        _DONE,
        _DONE,
    )

    agent.process_query("What about gfx90a?", max_steps=10)
    agent.process_query("And gfx90b?", max_steps=10)

    assert efforts == ["unset", "none", "unset", "none", "unset"]


def test_a_model_with_no_known_lowest_effort_is_sent_no_effort(agent):
    agent.model_id = "fireworks.some-other-model"
    efforts = _stub_effort_chat(agent, _ALL_THINKING, _DONE)

    agent.process_query("What about gfx90a?", max_steps=10)

    assert efforts == ["unset", "unset"]


def test_a_reply_cut_off_mid_text_does_not_lower_the_effort(agent):
    agent.model_id = "fireworks.deepseek-v4p1-flash"
    efforts = _stub_effort_chat(agent, (TR8319_CB_REPLY, "length", None, {}), _DONE)

    agent.process_query("Fix gfx90a PR testing", max_steps=20)

    assert efforts == ["unset", "unset"]


def test_the_cut_off_budget_counts_cut_offs_in_a_row(agent):
    """A turn that recovered twice used to end at its third cut-off anyway."""
    agent.model_id = "fireworks.deepseek-v4p1-flash"
    _register_lookup(agent)
    replies = []
    for n in range(_MAX_CUT_OFF_CONTINUATIONS + 2):
        replies += [_ALL_THINKING, _lookup(f"gfx{n}")]
    _stub_effort_chat(agent, *replies, _DONE)

    result = agent.process_query("What about gfx90a?", max_steps=30)

    assert _final(result) == "gfx90a is the MI200 series."


def test_an_empty_cut_off_with_no_thinking_is_not_blamed_on_thinking(agent):
    """A full context window also ends a reply empty at finish_reason=length."""
    sent = _stub_thinking_chat(
        agent, ("", "length", None, {"reasoning_tokens": 0}), _DONE
    )

    agent.process_query("What about gfx90a?", max_steps=10)

    assert sent[1][-1]["content"] == _CUT_OFF_CONTINUE_PROMPT


def test_a_reply_cut_off_mid_text_is_still_asked_to_continue(agent):
    sent = _stub_chat(
        agent,
        (TR8319_CB_REPLY, "length"),
        ("Added trigger_test_label_only to gfx90a.", "stop"),
    )

    agent.process_query("Fix gfx90a PR testing", max_steps=20)

    assert sent[1][-1]["content"] == _CUT_OFF_CONTINUE_PROMPT


def test_repeated_cut_offs_end_with_an_honest_failure(agent):
    replies = [(TR8319_CB_REPLY, "length")] * (_MAX_CUT_OFF_CONTINUATIONS + 3)
    sent = _stub_chat(agent, *replies)

    result = agent.process_query("Fix gfx90a PR testing", max_steps=20)

    assert len(sent) == _MAX_CUT_OFF_CONTINUATIONS + 1
    assert _final(result).startswith(_CUT_OFF_FAILURE_ANSWER)


def test_cut_off_on_the_last_step_is_an_honest_failure(agent):
    sent = _stub_chat(agent, (TR8319_CB_REPLY, "length"))

    result = agent.process_query("Fix gfx90a PR testing", max_steps=1)

    assert len(sent) == 1
    assert _final(result).startswith(_CUT_OFF_FAILURE_ANSWER)


def _cut_off_after_work(agent, usage):
    """One edit, then every reply cut off: the long-horizon run's shape."""
    _register_edit_file(agent)
    edit = json.loads(EDIT_CALL)
    edit["thought"] = "Rows 1-200 checked: 3 are short."
    replies = [(json.dumps(edit), "tool_calls")] + [(TR8319_CB_REPLY, "length")] * (
        _MAX_CUT_OFF_CONTINUATIONS + 1
    )
    sent = _stub_chat(agent, *replies)
    agent.chat.send_messages.side_effect = _with_usage(
        agent.chat, agent.chat.send_messages.side_effect, usage
    )
    agent.console.print_final_answer = MagicMock()
    return sent


def _with_usage(chat, send, usage):
    """Replies carry *usage*, and each call is timed as the chat SDK times it."""

    def _send(*args, **kwargs):
        resp = send(*args, **kwargs)
        resp.stats = dict(usage)
        chat.llm_call_sink(
            {
                "seconds": 1.0,
                "finish_reason": resp.finish_reason,
                "completion_tokens": usage.get("completion_tokens"),
            }
        )
        return resp

    return _send


def test_the_give_up_speaks_in_app_terms(agent):
    _cut_off_after_work(agent, {})

    result = agent.process_query("Inventory every file", max_steps=20)

    answer = _final(result)
    assert "max_tokens" not in answer
    assert "output-token limit" not in answer
    assert "smaller parts" in answer


def test_the_give_up_keeps_what_was_done(agent):
    _cut_off_after_work(agent, {})

    result = agent.process_query("Inventory every file", max_steps=20)

    answer = _final(result)
    assert "edit_file: 1x" in answer
    # The model's last finished words, so its progress isn't lost; never the
    # cut-off fragments themselves.
    assert "Rows 1-200 checked: 3 are short." in answer
    assert "Now I understand the structure." not in answer


def test_the_give_up_is_shown_with_the_turns_token_counts(agent):
    usage = {"prompt_tokens": 30000, "completion_tokens": 8192}
    _cut_off_after_work(agent, usage)

    result = agent.process_query("Inventory every file", max_steps=20)

    calls = _MAX_CUT_OFF_CONTINUATIONS + 2
    agent.console.print_final_answer.assert_called_once()
    printed = agent.console.print_final_answer.call_args
    assert printed.kwargs["input_tokens"] == 30000 * calls
    assert printed.kwargs["total_tokens"] == 8192 * calls
    assert result["input_tokens"] == 30000 * calls
    assert result["model_failed"] is True


def test_repeated_cut_offs_fail_the_turn_and_the_live_gate(agent):
    _stub_chat(agent, *[(TR8319_CB_REPLY, "length")] * (_MAX_CUT_OFF_CONTINUATIONS + 3))

    result = agent.process_query("Fix gfx90a PR testing", max_steps=20)

    assert result["model_failed"] is True
    reason, remedy = cli_agent._failed_response(result)
    assert "cut off at the output-token limit" in reason
    assert remedy == cli_agent._UNUSABLE_REMEDY


def test_a_recovered_cut_off_passes_the_live_gate(agent):
    _stub_chat(agent, (TR8319_CB_REPLY, "length"), ("gfx90a is MI200.", "stop"))

    result = agent.process_query("What about gfx90a?", max_steps=10)

    assert result["model_failed"] is False
    assert cli_agent._failed_response(result) is None


def test_a_turn_that_answered_after_a_cut_off_is_not_a_failed_turn(agent):
    """`gaia -p` exited 1 on a finished run because one earlier reply ran long."""
    _stub_chat(agent, (TR8319_CB_REPLY, "length"), ("gfx90a is MI200.", "stop"))

    result = agent.process_query("What about gfx90a?", max_steps=10)

    assert result["status"] == "success"
    assert result["error_history"][0]["recovered"] is True


def test_a_turn_that_gave_up_on_cut_offs_is_still_a_failed_turn(agent):
    _stub_chat(agent, *[(TR8319_CB_REPLY, "length")] * (_MAX_CUT_OFF_CONTINUATIONS + 3))

    result = agent.process_query("Fix gfx90a PR testing", max_steps=20)

    assert result["status"] == "failed"


BAD_TOOL_CALL = '{"__tool_calls__": [{"function": {"name": "x", "arguments": "{'


def test_unparsable_replies_the_agent_gave_up_on_fail_the_live_gate(agent):
    _stub_chat(agent, *[(BAD_TOOL_CALL, "stop")] * 3)

    result = agent.process_query("test", max_steps=10)

    reason, _ = cli_agent._failed_response(result)
    assert reason.startswith("the model never gave a usable reply")


def test_an_unparsable_reply_that_was_retried_passes_the_live_gate(agent):
    good = json.dumps({"thought": "Done.", "answer": "All good."})
    _stub_chat(agent, (BAD_TOOL_CALL, "stop"), (good, "stop"))

    result = agent.process_query("test", max_steps=10)

    assert cli_agent._failed_response(result) is None


def test_a_parse_error_before_the_step_cap_answer_passes_the_live_gate(agent):
    good = json.dumps({"thought": "Done.", "answer": "gfx90a is MI200."})
    _stub_chat(agent, (BAD_TOOL_CALL, "stop"), (good, "stop"))
    result = agent.process_query("test", max_steps=1)
    assert result["max_steps_reached"] is True
    assert cli_agent._failed_response(result) is None


CONTROLS = [
    pytest.param(
        "Added `trigger_test_label_only: True` to gfx90a's linux entry, so "
        "it is tested on a pull request only when the gfx90a label is set.",
        id="genuine-final-answer",
    ),
    pytest.param(
        "I could not finish this. I found the cause (gfx90a lacks "
        "`trigger_test_label_only`), but the edit was rejected twice.\n\n"
        "What remains:\n- Add the flag to gfx90a's linux entry\n"
        "- Update tests/test_amdgpu_family_matrix.py",
        id="honest-could-not-finish",
    ),
    pytest.param(
        "gfx90a is AMD's CDNA 2 architecture, used by the MI200 series.",
        id="conversational-reply",
    ),
]


@pytest.mark.parametrize("answer", CONTROLS)
def test_complete_replies_are_not_reprompted(agent, answer):
    sent = _stub_chat(agent, (answer, "stop"))

    result = agent.process_query("What about gfx90a?", max_steps=10)

    assert len(sent) == 1
    assert _final(result) == answer


# ---------------------------------------------------------------------------
# The finish reason reaches the agent
# ---------------------------------------------------------------------------


def _provider(backend_response):
    with patch("gaia.llm.providers.lemonade.LemonadeClient") as backend:
        backend.return_value.chat_completions.return_value = backend_response
        return LemonadeProvider(model="Gemma-4-E4B-it-GGUF")


def test_provider_reports_a_cut_off_plain_reply():
    provider = _provider(
        {
            "choices": [
                {
                    "message": {"content": "The fix: add"},
                    "finish_reason": "length",
                }
            ]
        }
    )

    text = provider.chat([{"role": "user", "content": "q"}], stream=False)

    assert text == "The fix: add"
    assert provider.get_last_finish_reason() == "length"


def test_provider_reports_a_cut_off_stream():
    provider = _provider(
        iter(
            [
                {"choices": [{"delta": {"content": "The fix: "}}]},
                {"choices": [{"delta": {"content": "add"}, "finish_reason": "length"}]},
            ]
        )
    )

    text = "".join(provider.chat([{"role": "user", "content": "q"}], stream=True))

    assert text == "The fix: add"
    assert provider.get_last_finish_reason() == "length"


def _sdk(client):
    with patch("gaia.chat.sdk.create_client", return_value=client):
        sdk = AgentSDK(config=AgentConfig())
    sdk.get_stats = lambda: {}
    return sdk


def test_sdk_carries_finish_reason_on_send_messages():
    client = MagicMock()
    client.chat.return_value = "The fix: add"
    client.get_last_usage.return_value = None
    client.get_last_finish_reason.return_value = "length"

    response = _sdk(client).send_messages([{"role": "user", "content": "q"}])

    assert response.finish_reason == "length"


def test_sdk_carries_finish_reason_on_the_stream_terminator():
    client = MagicMock()
    client.chat.return_value = iter(["The fix: ", "add"])
    client.get_last_finish_reason.return_value = "length"

    responses = list(
        _sdk(client).send_messages_stream([{"role": "user", "content": "q"}])
    )

    assert responses[-1].is_complete
    assert responses[-1].finish_reason == "length"


# --- Issue #10937: a local model that thinks a short message to the limit ---


def _stub_kwargs_chat(agent, *replies):
    """Like ``_stub_thinking_chat``, recording each call's request kwargs."""
    replies = list(replies)
    kwargs_sent = []

    def _send(messages, *_, **kwargs):
        kwargs_sent.append(kwargs)
        text, finish_reason, reasoning, stats = replies.pop(0)
        resp = MagicMock()
        resp.text = text
        resp.stats = stats
        resp.reasoning = reasoning
        resp.finish_reason = finish_reason
        return resp

    agent.chat = MagicMock()
    agent.chat.send_messages = MagicMock(side_effect=_send)
    return kwargs_sent


_UNREADABLE = "\u200d\u200f\u200d\u200f\u200d\u200f"
_SHORT_ANSWER = ("I can't read that; what did you mean?", "stop", None, {})


def _template(kwargs):
    return kwargs.get("chat_template_kwargs")


def test_a_local_model_is_asked_once_more_with_thinking_off(agent):
    """Gemma reasoned a 40-character message to the 4,096-token cap, twice over.

    The same request thought through the same way ends the same way; with
    thinking off it answers in seconds. Gemma's template has no switch GAIA
    knows of, so the retry sends the switch anyway: a template ignores one it
    lacks.
    """
    agent.model_id = "Gemma-4-E4B-it-GGUF"
    agent.console.print_info = MagicMock()
    sent = _stub_kwargs_chat(agent, _ALL_THINKING, _SHORT_ANSWER)

    result = agent.process_query(_UNREADABLE, max_steps=10)

    assert _final(result) == "I can't read that; what did you mean?"
    assert _template(sent[0]) is None
    assert _template(sent[1]) == {"enable_thinking": False}
    agent.console.print_info.assert_any_call("Trying again without extended reasoning")


def test_the_thinking_switch_is_off_only_for_the_request_after_the_cut_off(agent):
    agent.model_id = "Qwen4-35B-A3B-GGUF"
    _register_lookup(agent)
    sent = _stub_kwargs_chat(agent, _ALL_THINKING, _lookup("gfx90a"), _DONE)

    agent.process_query("What about gfx90a?", max_steps=10)

    assert [_template(k) for k in sent] == [None, {"enable_thinking": False}, None]


def test_a_short_request_that_only_draws_thinking_is_one_to_rephrase(agent):
    agent.model_id = "Gemma-4-E4B-it-GGUF"
    sent = _stub_kwargs_chat(
        agent, *([_ALL_THINKING] * (_MAX_CUT_OFF_CONTINUATIONS + 2))
    )

    result = agent.process_query(_UNREADABLE, max_steps=10)

    assert len(sent) == _MAX_CUT_OFF_CONTINUATIONS + 1
    answer = _final(result)
    assert answer.startswith("I couldn't make sense of that message")
    assert "Try rephrasing it." in answer
    assert "smaller parts" not in answer, "a one-line request has no parts to split"


def test_a_long_request_that_only_draws_thinking_keeps_the_smaller_parts_advice(
    agent,
):
    agent.model_id = "Gemma-4-E4B-it-GGUF"
    _stub_kwargs_chat(agent, *([_ALL_THINKING] * (_MAX_CUT_OFF_CONTINUATIONS + 2)))
    request = "Then compare the quarterly figures and explain each change. " * 60

    result = agent.process_query(request, max_steps=10)

    answer = _final(result)
    assert answer.startswith(_CUT_OFF_FAILURE_ANSWER)
    assert "smaller parts" in answer
    assert "make sense" not in answer


def test_a_short_request_the_model_acted_on_was_read(agent):
    """A tool that ran means the model understood the message: the old advice stands."""
    agent.model_id = "Gemma-4-E4B-it-GGUF"
    _register_lookup(agent)
    _stub_kwargs_chat(
        agent, _lookup("gfx90a"), *([_ALL_THINKING] * (_MAX_CUT_OFF_CONTINUATIONS + 2))
    )

    result = agent.process_query("What about gfx90a?", max_steps=10)

    answer = _final(result)
    assert answer.startswith(_CUT_OFF_FAILURE_ANSWER)
    assert "lookup: 1x" in answer
    assert "make sense" not in answer


def test_a_cut_off_mid_text_on_a_short_request_is_not_called_unreadable(agent):
    """The model answered, at length: that is a long reply, not an unread request."""
    agent.model_id = "Gemma-4-E4B-it-GGUF"
    _stub_kwargs_chat(
        agent,
        *([(TR8319_CB_REPLY, "length", None, {})] * (_MAX_CUT_OFF_CONTINUATIONS + 2)),
    )

    result = agent.process_query("Fix gfx90a", max_steps=10)

    assert _final(result).startswith(_CUT_OFF_FAILURE_ANSWER)


def test_the_retry_without_thinking_happens_once_a_turn(agent):
    """Two all-thinking cut-offs in a turn: only the first gets the retry.

    Every later request in the turn runs with the model's own thinking setting,
    and the status line is shown once.
    """
    agent.model_id = "Qwen4-35B-A3B-GGUF"
    agent.console.print_info = MagicMock()
    _register_lookup(agent)
    sent = _stub_kwargs_chat(
        agent, _ALL_THINKING, _lookup("gfx90a"), _ALL_THINKING, _lookup("gfx90a"), _DONE
    )

    agent.process_query("What about gfx90a?", max_steps=10)

    assert [_template(k) for k in sent] == [
        None,
        {"enable_thinking": False},
        None,
        None,
        None,
    ]
    retries = [
        c
        for c in agent.console.print_info.call_args_list
        if c.args == ("Trying again without extended reasoning",)
    ]
    assert len(retries) == 1


def test_the_retry_without_thinking_is_capped_and_the_cap_restored(agent):
    agent.model_id = "Qwen4-35B-A3B-GGUF"
    agent.max_output_tokens = 32768
    _register_lookup(agent)
    sent = _stub_kwargs_chat(agent, _ALL_THINKING, _lookup("gfx90a"), _DONE)

    agent.process_query("What about gfx90a?", max_steps=10)

    assert [k.get("max_tokens") for k in sent] == [32768, 4096, 32768]


def test_a_model_run_with_thinking_off_is_not_asked_again_without_it(agent):
    """The 4B already runs with thinking off: nothing to turn down, no status line."""
    agent.model_id = "Qwen3.5-4B-GGUF"
    agent.console.print_info = MagicMock()
    sent = _stub_kwargs_chat(
        agent, *([_ALL_THINKING] * (_MAX_CUT_OFF_CONTINUATIONS + 2))
    )

    result = agent.process_query(_UNREADABLE, max_steps=10)

    assert all(_template(k) is None for k in sent)
    assert ("Trying again without extended reasoning",) not in [
        c.args for c in agent.console.print_info.call_args_list
    ]
    assert _final(result).startswith("I couldn't make sense of that message")


def test_a_cloud_model_is_not_sent_the_thinking_switch(agent):
    agent.model_id = "fireworks.deepseek-v4p1-flash"
    agent.console.print_info = MagicMock()
    sent = _stub_kwargs_chat(agent, _ALL_THINKING, _SHORT_ANSWER)

    agent.process_query(_UNREADABLE, max_steps=10)

    assert all(_template(k) is None for k in sent)
    assert ("Trying again without extended reasoning",) not in [
        c.args for c in agent.console.print_info.call_args_list
    ]


def test_a_reply_cut_off_mid_text_shows_no_retry_status(agent):
    agent.model_id = "Qwen4-35B-A3B-GGUF"
    agent.console.print_info = MagicMock()
    sent = _stub_kwargs_chat(agent, (TR8319_CB_REPLY, "length", None, {}), _DONE)

    agent.process_query("Fix gfx90a", max_steps=10)

    assert all(_template(k) is None for k in sent)
    assert ("Trying again without extended reasoning",) not in [
        c.args for c in agent.console.print_info.call_args_list
    ]
