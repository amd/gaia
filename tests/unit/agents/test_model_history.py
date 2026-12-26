# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Evidence survives retries, cancellation, persistence and follow-up turns."""

import json
from unittest.mock import patch

import pytest

from gaia.agents.base import history
from gaia.agents.base.history import (
    HIDDEN_TURNS_NOTE,
    CutReporter,
    TurnMessages,
    select_history,
    transcript_turns,
)
from tests.unit.agents import test_parallel_tool_calls
from tests.unit.agents.test_parallel_tool_calls import (
    _native_envelope,
    _register_tool,
    _stub_chat,
)

agent = test_parallel_tool_calls.agent
clean_registry = test_parallel_tool_calls.clean_registry


def _turn(index):
    return [
        {"role": "user", "content": f"question-{index}"},
        {"role": "assistant", "content": f"answer-{index}"},
    ]


def _noted(messages):
    """*messages* as the model gets them once older turns were left out."""
    first = {
        **messages[0],
        "content": f"{HIDDEN_TURNS_NOTE}\n\n{messages[0]['content']}",
    }
    return [first, *messages[1:]]


def _tool_turn(index):
    call_id = f"call-{index}"
    return [
        {"role": "user", "content": f"read fact {index}"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": "read_fact", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": call_id,
            "name": "read_fact",
            "content": f"fact-{index}",
        },
        {"role": "assistant", "content": f"The fact is fact-{index}."},
    ]


def test_history_keeps_more_than_five_complete_turns():
    turns = [_turn(i) for i in range(30)]
    assert select_history(turns, 10000) == sum(turns, [])


def test_block_eviction_keeps_prefix_stable_until_budget_crossed():
    turns = [_turn(i) for i in range(12)]
    with patch("gaia.agents.base.history.count_tokens", return_value=10):
        assert select_history(turns[:10], 100) == sum(turns[:10], [])
        assert select_history(turns[:11], 100) == _noted(sum(turns[6:11], []))
        assert select_history(turns[:12], 100) == _noted(sum(turns[6:12], []))


def test_a_cut_is_reported_once_with_its_size():
    turns = [_turn(i) for i in range(13)]
    cuts = []
    with patch("gaia.agents.base.history.count_tokens", return_value=10):
        for n in range(1, 14):
            select_history(turns[:n], 100, cuts.append)
    # Turn 11 overflows the budget and evicts the six oldest; 12 and 13 fit.
    assert [(c.turns, c.tokens) for c in cuts] == [(6, 60)]
    assert cuts[0].notice.startswith(
        "Older messages are now out of the model's view (6 turns)."
    )


def test_no_cut_reports_nothing():
    cuts = []
    select_history([_turn(i) for i in range(30)], 10000, cuts.append)
    assert cuts == []


def test_a_smaller_budget_that_hides_turns_is_reported():
    turns = [_turn(i) for i in range(10)]
    cuts = []
    reporter = CutReporter()
    with patch("gaia.agents.base.history.count_tokens", return_value=10):
        select_history(turns, 1000, cuts.append, reporter)
        # A smaller model: the same turns no longer fit, though no turn was added.
        select_history(turns, 60, cuts.append, reporter)
        # Back to the larger one, then the same small one again.
        select_history(turns, 1000, cuts.append, reporter)
        select_history(turns, 60, cuts.append, reporter)
        # A restart sees the stable cut fresh and does not re-announce it.
        select_history(turns, 60, cuts.append, CutReporter())
    assert [(c.turns, c.tokens) for c in cuts] == [(4, 40), (4, 40)]


def test_no_budget_left_reports_every_hidden_turn():
    cuts = []
    with patch("gaia.agents.base.history.count_tokens", return_value=10):
        assert select_history([_turn(i) for i in range(3)], 0, cuts.append) == []
        select_history([], 0, cuts.append)
    assert [(c.turns, c.tokens) for c in cuts] == [(3, 30)]


def _bulky_tool_turn(answer):
    turn = _tool_turn(9)
    turn[0]["content"] = "summarize the report"
    turn[2]["content"] = "revenue table " * 2000
    turn[3]["content"] = answer
    return turn


def test_newest_oversized_turn_keeps_its_question_and_answer(caplog):
    turns = [_turn(0), _turn(1), _bulky_tool_turn("revenue grew 12%")]

    replayed = select_history(turns, 1000)

    assert replayed[-4]["content"] == "summarize the report"
    assert replayed[-1] == {"role": "assistant", "content": "revenue grew 12%"}
    call, result = replayed[-3], replayed[-2]
    assert result["tool_call_id"] == call["tool_calls"][0]["id"] == "call-9"
    assert result["content"].startswith("[Left out of the conversation history")
    assert "read_fact" in result["content"]
    assert len(result["content"]) < 400
    # The small turns before it still fit beside the shortened one.
    assert replayed[:4] == _turn(0) + _turn(1)
    assert "shortened 1 turn(s)" in caplog.text


def test_oversized_turn_in_the_middle_keeps_the_turns_before_it():
    turns = [_turn(0), _turn(1), _bulky_tool_turn("revenue grew 12%"), _turn(3)]

    replayed = select_history(turns, 1000)

    assert replayed[:4] == _turn(0) + _turn(1)
    assert replayed[-2:] == _turn(3)
    assert {"role": "assistant", "content": "revenue grew 12%"} in replayed


def test_oversized_text_turn_is_cut_with_a_marker_not_dropped():
    # Pushed /query context carries no tool messages, only text.
    question = "here is the log: " + "line " * 5000
    turns = [_turn(0), [{"role": "user", "content": question}, *_turn(1)[1:]]]

    replayed = select_history(turns, 1000)

    assert history.turn_cost(replayed[2:]) <= 500
    assert replayed[2]["content"].startswith("here is the log: ")
    assert "characters to fit the model's context window" in replayed[2]["content"]
    assert replayed[-1] == {"role": "assistant", "content": "answer-1"}
    assert replayed[:2] == _turn(0)
    # The stored turn is untouched; only the replayed copy is cut.
    assert turns[1][0]["content"] == question


def test_small_window_keeps_a_short_tool_notice_with_estimated_tokens(monkeypatch):
    from gaia.agents.base import turn_metrics

    # Force the UTF-8 estimate without consulting a local tokenizer cache.
    counter = turn_metrics._Tokenizer.__new__(turn_metrics._Tokenizer)
    counter._enc = None
    monkeypatch.setattr(turn_metrics, "_TOKENIZER", counter)
    call = {
        "id": "call_1",
        "type": "function",
        "function": {
            "name": "run_shell_command",
            "arguments": '{"command": "gh pr list"}',
        },
    }
    turn = [
        {"role": "user", "content": "q3"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {
            "role": "tool",
            "tool_call_id": "call_1",
            "name": "read_file",
            "content": "q3: " + "lorem ipsum " * 400,
        },
        {"role": "assistant", "content": "read it (q3)"},
    ]
    replayed = select_history([turn], 300)
    assert history.turn_cost(replayed) <= 150
    assert replayed[2]["content"].startswith("[Left out of the")
    assert "read_file, 4804 chars" in replayed[2]["content"]
    assert replayed[1] == turn[1] and replayed[-1] == turn[-1]
    assert len(turn[2]["content"]) == 4804


def test_text_tool_results_are_stubbed_too():
    turn = history.text_tool_history([_bulky_tool_turn("revenue grew 12%")])[0]

    replayed = select_history([turn], 1000)

    result = replayed[2]["content"]
    assert result.startswith("[Recorded tool result: read_fact] [Left out of")
    assert replayed[-1]["content"] == "revenue grew 12%"


def test_a_refusal_in_an_oversized_turn_is_not_stubbed():
    turn = _bulky_tool_turn("I did not run it.")
    refusal = json.dumps(
        {"status": "denied", "message": "User refused: " + "reason " * 100}
    )
    turn[2]["content"] = refusal
    turn[0]["content"] = "run it " * 3000

    replayed = select_history([turn], 1000)

    assert replayed[2]["content"] == refusal
    assert replayed[-1]["content"] == "I did not run it."


@pytest.mark.parametrize("as_text", [False, True])
def test_a_refusal_longer_than_the_question_is_cut_last(as_text):
    turn = _bulky_tool_turn("I did not run it.")
    refusal = json.dumps(
        {"status": "denied", "message": "User refused: " + "reason " * 600}
    )
    turn[2]["content"] = refusal
    turn[0]["content"] = "run it " * 400
    if as_text:
        turn = history.text_tool_history([turn])[0]
    whole = turn[2]["content"]
    budget = history.turn_cost(turn) - 100

    clipped, clips = history.clip_turn(turn, budget)

    assert clipped[2]["content"] == whole
    assert [index for index, _, _ in clips] == [0]
    assert history.turn_cost(clipped) <= budget


def test_a_refusal_is_still_cut_when_nothing_else_is_left():
    refusal = json.dumps({"status": "denied", "message": "no " * 3000})
    turn = [
        {"role": "user", "content": "run it"},
        {"role": "tool", "tool_call_id": "c", "name": "x", "content": refusal},
    ]

    clipped, clips = history.clip_turn(turn, 200)

    assert [index for index, _, _ in clips] == [1]
    assert history.turn_cost(clipped) <= 200


def test_a_turn_that_cannot_be_shortened_enough_is_dropped_alone(caplog):
    # Call arguments are replayed as sent, so only a tool result can shrink.
    huge = _tool_turn(1)
    huge[1]["tool_calls"][0]["function"]["arguments"] = json.dumps(
        {"text": "x" * 20000}
    )
    turns = [_turn(0), huge, _turn(2)]

    assert select_history(turns, 1000) == _noted(_turn(0) + _turn(2))
    assert "dropped 1 that still did not fit" in caplog.text


def test_eviction_never_separates_a_tool_call_from_its_result():
    turns = [_tool_turn(i) for i in range(12)]
    whole = sum(len(turn) for turn in turns)
    overflowed = 0
    # Only some budgets land the cut between a call and its result, so sweep.
    for budget in range(200, 1200, 10):
        window = select_history(turns, budget)
        if not 0 < len(window) < whole:
            continue
        overflowed += 1
        requested = {call["id"] for m in window for call in m.get("tool_calls") or []}
        answered = {m["tool_call_id"] for m in window if m.get("role") == "tool"}
        assert requested == answered, budget
    assert overflowed > 50


@pytest.mark.parametrize("budget", [0, -100])
def test_impossible_budget_warns_and_preserves_persisted_turns(caplog, budget):
    turns = [_turn(0)]
    assert select_history(turns, budget) == []
    assert turns == [_turn(0)]
    assert "No context budget remains" in caplog.text


def test_legacy_and_recorded_turns_do_not_duplicate_user_input():
    trace = _turn(1)
    records = _turn(0) + [trace[0], {**trace[1], "model_messages": trace}]
    records.append({"role": "user", "content": "current unanswered query"})
    assert transcript_turns(records) == [_turn(0), trace]


def test_unrecorded_turn_keeps_its_question_when_a_follow_up_was_added():
    # A turn stopped after taking a mid-reply message saves no model messages.
    records = [
        {"role": "user", "content": "original question"},
        {"role": "user", "content": "added mid-reply"},
        {"role": "assistant", "content": "partial answer"},
    ]
    assert transcript_turns(records) == [
        [
            {"role": "user", "content": "original question\n\nadded mid-reply"},
            {"role": "assistant", "content": "partial answer"},
        ]
    ]


def test_follow_ups_do_not_leak_across_turns():
    trace = _turn(0)
    records = [
        trace[0],
        {"role": "user", "content": "added to turn 0"},
        {**trace[1], "model_messages": trace},
        {"role": "user", "content": "question-1"},
        {"role": "user", "content": "added to turn 1"},
        {"role": "user", "content": "added again"},
        {"role": "assistant", "content": "answer-1"},
        {"role": "user", "content": "current unanswered query"},
    ]
    assert transcript_turns(records) == [
        trace,
        [
            {
                "role": "user",
                "content": "question-1\n\nadded to turn 1\n\nadded again",
            },
            {"role": "assistant", "content": "answer-1"},
        ],
    ]


def test_autonomous_trace_is_retained():
    assert transcript_turns(
        [{"role": "autonomous", "content": "tick", "model_messages": _turn(0)}]
    ) == [_turn(0)]


def test_snapshot_survives_overflow_and_external_mutation():
    history = TurnMessages()
    message = {"role": "user", "content": [{"type": "text", "text": "original"}]}
    history.append(message)
    message["content"][0]["text"] = "mutated"
    history[:] = [{"role": "user", "content": "overflow stub"}]
    history.append({"role": "assistant", "content": "raw envelope"})
    saved = history.finish("final answer")
    assert saved[0]["content"][0]["text"] == "original"
    assert saved[-1]["content"] == "final answer"
    saved[0]["content"][0]["text"] = "caller mutation"
    assert history.finish("")[0]["content"][0]["text"] == "original"


def test_partial_fanout_records_missing_results_before_answer():
    history = TurnMessages()
    history.append({"role": "user", "content": "read files"})
    history.append(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": name,
                    "type": "function",
                    "function": {"name": name, "arguments": "{}"},
                }
                for name in ("first", "second")
            ],
        }
    )
    history.append({"role": "tool", "tool_call_id": "first", "content": "evidence"})
    saved = history.finish("")
    assert saved[2]["content"] == "evidence"
    assert saved[3]["tool_call_id"] == "second"
    assert "Do not assume it succeeded" in saved[3]["content"]
    assert saved[4] == {"role": "assistant", "content": ""}


def _valves_turn():
    """The price-table turn whose grounding check pulled the next turn back."""
    return [
        {
            "role": "user",
            "content": "What is the sum of the unit prices of all Valves?",
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": "query_documents", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call-1", "content": "PT-4039 Valves 891.11"},
        {"role": "assistant", "content": "The total is **13,005.65**."},
        {
            "role": "user",
            "content": "[check:grounding] These values in your answer appear in no "
            "tool output this turn: 13,005.65. Then give your complete answer "
            "again: it replaces the one above, which the user will not see.",
        },
        {
            "role": "assistant",
            "content": "The total comes out to 13,005.65 (unverified).",
        },
    ]


def test_recorded_turn_drops_answer_checks_and_the_drafts_they_replaced():
    turn = TurnMessages()
    turn.extend(_valves_turn())

    saved = turn.finish("The total comes out to 13,005.65 (unverified).")

    assert [m["role"] for m in saved] == ["user", "assistant", "tool", "assistant"]
    assert "[check:" not in json.dumps(saved)
    assert "**13,005.65**" not in json.dumps(saved)
    assert saved[-1]["content"] == "The total comes out to 13,005.65 (unverified)."


def test_a_check_answered_with_tool_calls_keeps_those_calls():
    turn = TurnMessages()
    turn.extend(_valves_turn()[:5])
    turn.append(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "call-2",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        }
    )
    turn.append({"role": "tool", "tool_call_id": "call-2", "content": "re-read"})

    saved = turn.finish("Checked: 13,005.65.")

    assert [m.get("tool_call_id") for m in saved if m["role"] == "tool"] == [
        "call-1",
        "call-2",
    ]
    assert "[check:" not in json.dumps(saved)
    assert "**13,005.65**" not in json.dumps(saved)


def test_turns_saved_with_checks_replay_without_them():
    stored = [
        {
            "role": "user",
            "content": "What is the sum of the unit prices of all Valves?",
        },
        {"role": "assistant", "content": "unused", "model_messages": _valves_turn()},
        {"role": "user", "content": "Which item is the most expensive?"},
    ]

    turns = transcript_turns(stored)

    assert len(turns) == 1
    assert "[check:" not in json.dumps(turns)
    assert turns[0][-1]["content"].startswith("The total comes out to")
    assert turns[0][-2]["role"] == "tool"


def test_next_turn_request_ends_on_the_new_question_without_old_checks(agent):
    agent.conversation_history = transcript_turns(
        [
            {"role": "user", "content": "sum of valves"},
            {"role": "assistant", "content": "x", "model_messages": _valves_turn()},
        ]
    )[0]
    sent = []
    _stub_chat(agent, "PT-4377 is the most expensive.")
    original = agent.chat.send_messages.side_effect

    def _capture(messages, *args, **kwargs):
        sent.append(json.loads(json.dumps(messages, default=str)))
        return original(messages, *args, **kwargs)

    agent.chat.send_messages.side_effect = _capture

    agent.process_query("Which item in the price table is the most expensive?")

    request = json.dumps(sent[0])
    assert "[check:grounding]" not in request
    assert "**13,005.65**" not in request
    users = [m for m in sent[0] if m["role"] == "user"]
    assert "most expensive" in json.dumps(users[-1])


def test_real_agent_returns_only_current_turn_with_tool_evidence(agent):
    _register_tool(agent, "read_fact", lambda: {"fact": "violet-otter-92"})
    agent.conversation_history = _turn("old")
    _stub_chat(
        agent, _native_envelope(("call-1", "read_fact", {})), "The fact was read."
    )
    result = agent.process_query("Read the fact", max_steps=4)
    messages = result["model_messages"]
    assert messages[0] == {"role": "user", "content": "Read the fact"}
    assert "question-old" not in json.dumps(messages)
    assert messages[1]["tool_calls"][0]["id"] == "call-1"
    assert messages[2]["tool_call_id"] == "call-1"
    assert "violet-otter-92" in json.dumps(messages[2])
    assert messages[-1]["content"] == result["result"]


def test_real_agent_max_steps_preserves_tool_evidence_and_actual_answer(agent):
    _register_tool(agent, "read_fact", lambda: {"fact": "desk-17C"})
    _stub_chat(agent, _native_envelope(("call-1", "read_fact", {})))
    result = agent.process_query("Read the fact", max_steps=1)
    assert "desk-17C" in json.dumps(result["model_messages"])
    assert result["model_messages"][-1]["content"] == result["result"]


def test_legacy_tool_evidence_does_not_replay_as_orphan_native_result(agent):
    _register_tool(agent, "read_fact", lambda: {"fact": "legacy-evidence-17C"})
    _stub_chat(agent, '{"tool": "read_fact", "tool_args": {}}', "Read it.")
    result = agent.process_query("Read fact", max_steps=4)
    messages = result["model_messages"]
    assert "legacy-evidence-17C" in json.dumps(messages)
    assert not any(m["role"] == "tool" for m in messages)
    assert any("Recorded tool result" in str(m.get("content")) for m in messages)


def test_restoration_uses_actual_agent_native_tool_property(agent):
    from types import SimpleNamespace

    from gaia.ui._chat_helpers import _restore_model_history
    from gaia.ui.database import ChatDatabase

    db = ChatDatabase(":memory:")
    session = db.create_session()["id"]
    db.add_message(session, "user", "prior question")
    db.add_message(session, "assistant", "prior answer")
    agent.chat.config = SimpleNamespace(max_tokens=8192)
    _restore_model_history(agent, db, session, "follow up")
    assert agent.conversation_history[-1]["content"] == "prior answer"
    db.close()


def _budget_agent():
    from types import SimpleNamespace

    return SimpleNamespace(
        model_id="M-GGUF",
        system_prompt="You are GAIA.",
        _openai_tools=[],
        chat=SimpleNamespace(config=SimpleNamespace(max_tokens=3000)),
    )


def _with_memory_context(tokens, question="next question"):
    return history.frame_user_message(" ".join(["note"] * tokens), question)


def _sized_turn(index, words=250):
    return [
        {"role": "user", "content": f"question-{index}"},
        {"role": "assistant", "content": " ".join(["word"] * words)},
    ]


def test_memory_context_lowers_the_history_budget_by_its_size(monkeypatch):
    from gaia.agents.base.turn_metrics import count_tokens

    monkeypatch.setattr(history, "context_window", lambda _agent: 8000)
    agent = _budget_agent()
    framed = _with_memory_context(2000)
    memory_tokens = count_tokens(framed) - count_tokens("next question")

    plain = history.history_budget(agent, "next question")
    with_memory = history.history_budget(agent, framed)

    assert memory_tokens >= 2000
    assert abs((plain - with_memory) - memory_tokens) <= 10


def test_history_is_budgeted_against_the_tools_the_agent_reserves(monkeypatch):
    monkeypatch.setattr(history, "context_window", lambda _agent: 8000)
    agent = _budget_agent()
    plain = history.history_budget(agent, "next question")

    class _Reserving(type(agent)):
        def _history_tool_schemas(self):
            return [{"name": "tool"}] * 200

    agent = _Reserving(**vars(agent))

    assert history.history_budget(agent, "next question") < plain - 500


def _fixed_token_counter(monkeypatch):
    # CI may lack tiktoken data and fall back to a larger estimate; pin the size.
    monkeypatch.setattr(history, "count_tokens", lambda text: len(text) // 4)


def test_history_admitted_before_the_memory_context_is_refit(monkeypatch):
    _fixed_token_counter(monkeypatch)
    monkeypatch.setattr(history, "context_window", lambda _agent: 8000)
    agent = _budget_agent()
    turns = [_sized_turn(i) for i in range(8)]
    messages = [message for turn in turns for message in turn]
    assert history.select_history(turns, history.history_budget(agent, "q")) == (
        messages
    )

    plain = history.fit_history_to_turn(agent, messages, "next question")
    refit = history.fit_history_to_turn(agent, messages, _with_memory_context(2000))

    assert plain is messages
    assert refit == _noted(messages[-len(refit) :])
    assert refit[-1] == turns[-1][-1]
    assert "question-0" not in json.dumps(refit)
    assert len(refit) < len(messages)


def test_process_query_budgets_history_against_the_query_it_sends(agent, monkeypatch):
    _fixed_token_counter(monkeypatch)
    seen = []

    def budget(_agent, query):
        seen.append(query)
        return 600 - history.count_tokens(query)

    monkeypatch.setattr(history, "history_budget", budget)
    agent.conversation_history = [m for i in range(4) for m in _sized_turn(i, 40)]
    chat = _stub_chat(agent, "Done.")
    framed = _with_memory_context(400, "what next")

    agent.process_query(framed, max_steps=2)

    assert seen == [framed]
    sent = json.dumps(chat.send_messages.call_args_list[0].kwargs["messages"])
    assert "question-3" in sent
    assert "question-0" not in sent
