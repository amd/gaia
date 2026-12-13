"""The save the model writes when it skipped remember and the request had no plain fact."""

import json
from types import SimpleNamespace

import pytest

from gaia.agents.base.memory import (
    SAVE_REQUIRED_MAX_CALLS,
    SAVE_REQUIRED_PROMPT,
    MemoryMixin,
)

_REMEMBER_SCHEMA = {"type": "function", "function": {"name": "remember"}}


class _Base:
    def _execute_tool_timed(self, tool_name, tool_args):
        return {"status": "stored"}

    def required_calls(self):
        return []


class _Host(MemoryMixin, _Base):
    pass


class _Chat:
    def __init__(self, calls):
        self.calls = calls
        self.sent = []

    def send_messages(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(text=json.dumps({"tool_calls": self.calls}))


def _host(request, calls=(), native=True):
    host = object.__new__(_Host)
    host._turn_tool_executions = []
    host._tools_registry = dict.fromkeys(("remember", "recall"))
    host._original_user_input = request
    host._incognito = False
    host.console = SimpleNamespace(background_mode=False)
    host._uses_native_tool_calls = lambda: native
    host._build_openai_tool_schemas = lambda filter_to=None: (
        [_REMEMBER_SCHEMA] if filter_to == ["remember"] else []
    )
    host._parse_llm_response = json.loads
    host.chat = _Chat(list(calls))
    return host


def _call(fact, name="remember"):
    return {"name": name, "tool_args": {"fact": fact}}


_PREFERENCE = (
    "I always want answers in bullet points, never in long paragraphs. "
    "Please remember that."
)


def test_the_model_writes_the_save_a_long_request_asked_for():
    host = _host(_PREFERENCE, [_call("The user wants answers in bullet points.")])
    assert host.required_calls() == [
        ("remember", {"fact": "The user wants answers in bullet points."})
    ]
    sent = host.chat.sent[0]
    assert sent["tools"] == [_REMEMBER_SCHEMA]
    assert sent["tool_choice"] == "required"
    assert sent["system_prompt"] == SAVE_REQUIRED_PROMPT
    assert sent["messages"] == [{"role": "user", "content": _PREFERENCE}]


def test_one_save_per_item_in_a_list():
    request = (
        "Please remember each of these contacts as separate entries: "
        "1. Alice Chen, product lead. 2. Bob Ruiz, CFO."
    )
    calls = [_call("Alice Chen is the product lead."), _call("Bob Ruiz is the CFO.")]
    assert [args["fact"] for _, args in _host(request, calls).required_calls()] == [
        "Alice Chen is the product lead.",
        "Bob Ruiz is the CFO.",
    ]


def test_a_plain_request_is_saved_without_asking_the_model():
    host = _host("Remember that my dog's name is Rex.")
    assert host.required_calls() == [("remember", {"fact": "my dog's name is Rex"})]
    assert host.chat.sent == []


@pytest.mark.parametrize(
    "request_text",
    [
        "Remember that my cat is Tom; never record my address 12 Elm St",
        "Remember my dog is Rex.\n\nAlso, don't keep my address 12 Elm St.",
        "Remember that my cat is Tom but please don’t keep my SSN in mind",
        "Remember my SSN is private; remember the cat is Tom",
        "Remember the meeting moved to 3pm, actually never mind",
        "Remember that I tend to forget names, it is a long story",
    ],
)
def test_anything_left_out_is_never_asked_for(request_text):
    host = _host(request_text, [_call("anything")])
    assert host.required_calls() == []
    assert host.chat.sent == []


def test_only_remember_calls_with_a_fact_are_kept():
    calls = [
        _call("Keep this.", name="run_shell_command"),
        {"name": "remember", "tool_args": "not a dict"},
        {"name": "remember", "tool_args": {"fact": "  "}},
        _call("The user prefers short answers."),
    ]
    host = _host(_PREFERENCE, calls)
    assert host.required_calls() == [
        ("remember", {"fact": "The user prefers short answers."})
    ]


def test_the_number_of_saves_is_capped():
    calls = [_call(f"Fact {i}.") for i in range(SAVE_REQUIRED_MAX_CALLS + 5)]
    assert len(_host(_PREFERENCE, calls).required_calls()) == SAVE_REQUIRED_MAX_CALLS


def test_no_request_without_native_tool_calls():
    host = _host(_PREFERENCE, [_call("x")], native=False)
    assert host.required_calls() == []
    assert host.chat.sent == []


def test_no_request_once_the_model_saved_or_when_nothing_was_asked():
    host = _host(_PREFERENCE, [_call("x")])
    host._turn_tool_executions.append({"tool": "remember"})
    assert host.required_calls() == []
    host = _host("What is the capital of France?", [_call("x")])
    assert host.required_calls() == []
    assert host.chat.sent == []
