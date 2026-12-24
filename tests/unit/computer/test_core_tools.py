# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The tool layer the flagship and the MCP server both register."""

import copy
import inspect
import json
import logging
import re

import pytest

from gaia.computer.engine import Computer
from gaia.computer.gate import LOCK_ENV, Gate, PersonApproval
from gaia.computer.model import Level, Provider, Resource
from gaia.computer.names import READ_ONLY_TOOLS
from gaia.computer.providers.sim import sim_providers
from gaia.computer.tools import TOOL_NAMES, build_tools

APPROVAL = PersonApproval("test")


@pytest.fixture(autouse=True)
def _no_env_lock(monkeypatch):
    monkeypatch.delenv(LOCK_ENV, raising=False)


def make(level=Level.APPS, grants=("chrome",), providers=None, look=True):
    providers = providers if providers is not None else sim_providers()
    gate = Gate()
    if level is not Level.OFF:
        gate.set_level(level, APPROVAL, keep=False)
    for app in grants:
        gate.grant_app(app, APPROVAL)
    computer = Computer(
        providers,
        gate=gate,
        look_fn=(lambda image, question: "a window") if look else None,
        verify_seconds=0.2,
    )
    tools = {t.__name__: t for t in build_tools(computer)}
    return computer, tools, providers[0]


def test_tool_names_match_build_tools():
    _, tools, _ = make()
    assert tuple(tools) == TOOL_NAMES
    assert len(set(TOOL_NAMES)) == len(TOOL_NAMES)


def test_read_only_tools_are_a_subset_and_exclude_changers():
    assert READ_ONLY_TOOLS <= set(TOOL_NAMES)
    assert not READ_ONLY_TOOLS & {"pc_set", "pc_act", "pc_restore"}


GOOD_CALLS = {
    "pc_find": {"kind": "setting", "query": "dark"},
    "pc_get": {"address": "setting:volume", "property": "value"},
    "pc_set": {"address": "setting:volume", "property": "value", "value": "40"},
    "pc_act": {"address": "media:1", "action": "pause"},
    "pc_wait": {
        "address": "setting:volume",
        "property": "value",
        "equals": "70",
        "timeout_seconds": 0.2,
    },
    "pc_save": {"scope": "all"},
    "pc_restore": {"handle": "last"},
    "pc_look": {"address": "window:1", "question": "what is it?"},
    "pc_batch": {
        "steps": [
            {"do": "get", "address": "setting:volume", "property": "value"},
            {
                "do": "set",
                "address": "setting:volume",
                "property": "value",
                "value": "40",
            },
        ]
    },
}


def test_good_calls_cover_every_tool():
    assert set(GOOD_CALLS) == set(TOOL_NAMES)


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_every_tool_returns_a_json_serialisable_dict(name):
    _, tools, _ = make()
    out = tools[name](**GOOD_CALLS[name])
    assert isinstance(out, dict)
    assert out.get("status") != "error", out
    json.dumps(out)


BAD_CALLS = [
    ("pc_find", {"kind": "toaster"}, "setting"),
    ("pc_find", {"kind": ""}, "Kinds"),
    ("pc_get", {"address": "guess"}, "pc_find"),
    ("pc_get", {"address": "setting:volume", "property": "colour"}, "value"),
    (
        "pc_set",
        {"address": "setting:dark_mode", "property": "value", "value": "x"},
        "on",
    ),
    (
        "pc_set",
        {"address": "setting:firewall", "property": "value", "value": "off"},
        "",
    ),
    (
        "pc_set",
        {"address": "setting:night_light", "property": "value", "value": "on"},
        "Settings app",
    ),
    ("pc_act", {"address": "media:1", "action": "explode"}, "pause"),
    ("pc_wait", {"address": "nope:1", "property": "x", "equals": "y"}, "Kinds"),
    ("pc_save", {"scope": "everything"}, "layout"),
    ("pc_restore", {"handle": "saved:77"}, "pc_save"),
    ("pc_look", {"address": "setting:dark_mode"}, "tell them it was not done"),
]


@pytest.mark.parametrize("name,kwargs,hint", BAD_CALLS)
def test_errors_come_back_as_status_error(name, kwargs, hint):
    _, tools, _ = make()
    out = tools[name](**kwargs)
    assert out["status"] == "error"
    assert isinstance(out["error"], str) and out["error"]
    assert hint in out["error"]
    assert "Traceback" not in out["error"]
    json.dumps(out)


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_every_tool_refuses_when_off_without_raising(name):
    _, tools, pc = make(level=Level.OFF, grants=())
    before = copy.deepcopy(pc.state)
    out = tools[name](**GOOD_CALLS[name])
    assert isinstance(out, dict)
    if name not in ("pc_save", "pc_restore"):
        assert out["status"] == "error"
        assert "Computer use is off" in out["error"]
    assert pc.state == before


def test_not_confirmed_is_an_error_not_success():
    _, tools, pc = make()
    pc.sticky.add("setting:volume")
    out = tools["pc_set"]("setting:volume", "value", "40")
    assert out["status"] == "error"
    assert "not confirmed" in out["error"]
    assert "confirmed" not in out or out.get("confirmed") is not True


class _Boom(Provider):
    kinds = ("boom",)

    def describe(self, address):
        raise RuntimeError("driver exploded at 0xdeadbeef")

    def find(self, kind, query):
        raise RuntimeError("driver exploded at 0xdeadbeef")


def test_unexpected_provider_exception_is_reported_and_logged(caplog):
    _, tools, _ = make(level=Level.SYSTEM, grants=(), providers=[_Boom()])
    with caplog.at_level(logging.ERROR, logger="gaia.computer.tools"):
        out = tools["pc_find"]("boom")
    assert out["status"] == "error"
    assert "RuntimeError" in out["error"] and "driver exploded" in out["error"]
    assert "Traceback" not in out["error"] and 'File "' not in out["error"]
    records = [r for r in caplog.records if r.name == "gaia.computer.tools"]
    assert records and records[0].exc_info is not None
    out = tools["pc_get"]("boom:1")
    assert out["status"] == "error"


@pytest.mark.parametrize(
    "name,kwargs",
    [
        ("pc_find", {"kind": "setting", "limit": "lots"}),
        (
            "pc_wait",
            {
                "address": "setting:volume",
                "property": "value",
                "equals": "1",
                "timeout_seconds": "soon",
            },
        ),
    ],
)
def test_bad_numbers_get_an_actionable_error(name, kwargs):
    _, tools, _ = make()
    out = tools[name](**kwargs)
    assert out["status"] == "error"
    assert "Unexpected failure" not in out["error"]


@pytest.mark.parametrize("name", sorted(READ_ONLY_TOOLS))
def test_read_only_tools_change_nothing(name):
    computer, tools, pc = make()
    computer.act("app:settings", "launch")
    computer.gate.grant_app("settings", APPROVAL)
    before = copy.deepcopy(pc.state)
    entries = len(computer.journal.entries())
    calls = {
        "pc_find": [
            {"kind": k}
            for k in (
                "setting",
                "window",
                "display",
                "media",
                "device",
                "app",
                "session",
                "control",
            )
        ],
        "pc_get": [
            {"address": a}
            for a in (
                "setting:volume",
                "window:1",
                "control:settings/dark_mode",
                "media:1",
            )
        ],
        "pc_wait": [GOOD_CALLS["pc_wait"]],
        "pc_look": [GOOD_CALLS["pc_look"]],
        "pc_save": [{"scope": s} for s in ("layout", "settings", "all")],
    }[name]
    for kwargs in calls:
        out = tools[name](**kwargs)
        assert out.get("status") != "error", out
    assert pc.state == before
    assert len(computer.journal.entries()) == entries


def _first_sentence(doc):
    paragraph = inspect.cleandoc(doc).split("\n\n")[0].replace("\n", " ")
    match = re.match(r"(.+?[.!?])(\s|$)", paragraph)
    return match.group(1) if match else paragraph


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_docstring_first_sentence_is_short(name):
    _, tools, _ = make()
    doc = tools[name].__doc__
    assert doc, f"{name} has no docstring"
    first = _first_sentence(doc)
    assert len(first) <= 90, f"{name}: {len(first)} chars: {first!r}"


@pytest.mark.parametrize("name", TOOL_NAMES)
def test_every_parameter_is_documented(name):
    _, tools, _ = make()
    doc = inspect.cleandoc(tools[name].__doc__)
    assert "\nArgs:\n" in doc, f"{name} has no Args section"
    args_block = doc.split("\nArgs:\n", 1)[1]
    documented = set(re.findall(r"^\s{4}(\w+):", args_block, re.M))
    params = set(inspect.signature(tools[name]).parameters)
    assert params == documented, f"{name}: params {params} vs documented {documented}"


def test_tools_handle_a_provider_returning_odd_values():
    class Odd(Provider):
        kinds = ("odd",)

        def describe(self, address):
            return Resource(address, "odd", {"value": {1, 2}})

        def find(self, kind, query):
            return [self.describe("odd:1")]

        def get(self, address, name):
            return {1, 2}

    _, tools, _ = make(level=Level.SYSTEM, grants=(), providers=[Odd()])
    for out in (tools["pc_find"]("odd"), tools["pc_get"]("odd:1", "value")):
        assert isinstance(out, dict)
        # The tool layer must not hand the host something it cannot send.
        json.dumps(out)
