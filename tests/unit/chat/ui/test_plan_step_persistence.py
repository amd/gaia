# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A saved turn keeps its plan once, with the step it reached, and each call's plain line.

Drives the real ``_stream_chat_impl`` step capture and ``ChatDatabase`` round
trip; only the sidecar relay plumbing is stubbed so a script can emit events.
"""

import asyncio
from types import SimpleNamespace

import gaia.ui._chat_helpers as chat_helpers_module
import gaia.ui.sidecar.daemon_client as daemon_client_module
import gaia.ui.sidecar.relay as relay_module
from gaia.ui._chat_helpers import _stream_chat_impl
from gaia.ui.database import ChatDatabase
from gaia.ui.models import ChatRequest
from gaia.ui.utils import message_to_response


class _FakeProxy:
    def capabilities(self):
        return {}

    def init(self):
        return 200, {}


class _FakeHandle:
    api_version = "2.12"

    def proxy(self):
        return _FakeProxy()


async def _noop_retitle(**kwargs):
    return None


PLAN = [
    {"tool": "read_file", "tool_args": {"file_path": "a.txt"}},
    {"tool": "read_file", "tool_args": {"file_path": "b.txt"}},
]


def _run_turn(monkeypatch, script):
    def _fake_relay_query(handler, proxy, *, query, context, model_id=None, **kw):
        script(handler)
        handler._emit({"type": "answer", "content": "done"})

    monkeypatch.setattr(
        daemon_client_module, "acquire_handle", lambda agent_id: _FakeHandle()
    )
    monkeypatch.setattr(relay_module, "relay_query", _fake_relay_query)
    monkeypatch.setattr(
        chat_helpers_module, "_should_relay_to_sidecar", lambda *_a: True
    )
    monkeypatch.setattr(chat_helpers_module, "_agent_type_unknown", lambda *_a: False)
    monkeypatch.setattr(
        chat_helpers_module, "_maybe_update_session_title", _noop_retitle
    )

    db = ChatDatabase(":memory:")
    session = db.create_session(agent_type="gaia")
    request = ChatRequest(
        session_id=session["id"], message="read both", stream=True, agent_type="gaia"
    )

    async def _drive():
        async for _ in _stream_chat_impl(
            SimpleNamespace(handler=None), db, session, request
        ):
            pass

    asyncio.run(_drive())
    saved = [m for m in db.get_messages(session["id"]) if m["role"] == "assistant"]
    assert len(saved) == 1
    return message_to_response(saved[0]).agent_steps


def _call(handler, path):
    handler.print_tool_usage("read_file")
    handler.pretty_print_json({"file_path": path}, title="Arguments")
    handler.pretty_print_json({"status": "success", "content": "x"}, title="Result")
    handler.print_tool_complete()


def test_resent_plan_is_saved_once_at_the_step_it_reached(monkeypatch):
    def script(handler):
        handler.print_plan(PLAN, 0)
        _call(handler, "a.txt")
        handler.print_plan(PLAN, 1)
        _call(handler, "b.txt")

    steps = _run_turn(monkeypatch, script)

    plans = [s for s in steps if s.type == "plan"]
    assert len(plans) == 1
    assert plans[0].currentStep == 1
    assert plans[0].planNarrations == ["Reading file: a.txt", "Reading file: b.txt"]


def test_a_replan_is_saved_as_its_own_plan(monkeypatch):
    other = [{"tool": "write_file", "tool_args": {"file_path": "out.md"}}]

    def script(handler):
        handler.print_plan(PLAN, 0)
        _call(handler, "a.txt")
        handler.print_plan(other, 0)
        handler.print_plan(PLAN, 1)
        _call(handler, "b.txt")

    steps = _run_turn(monkeypatch, script)

    plans = [(s.planSteps[0], s.currentStep) for s in steps if s.type == "plan"]
    assert [step for step, _ in plans] == [
        "read_file — file_path='a.txt'",
        "write_file — file_path='out.md'",
        "read_file — file_path='a.txt'",
    ]
    assert [current for _, current in plans] == [0, 0, 1]


def test_each_saved_call_keeps_its_plain_line(monkeypatch):
    steps = _run_turn(monkeypatch, lambda handler: _call(handler, "notes.txt"))

    tools = [s for s in steps if s.type == "tool"]
    assert [t.narration for t in tools] == ["Reading file: notes.txt"]


def _bare_plan(handler, current_step):
    handler._emit(
        {
            "type": "plan",
            "steps": ["read_file — file_path='a.txt'", "read_file — file_path='b.txt'"],
            "current_step": current_step,
        }
    )


def test_resent_plan_fills_in_plain_lines_the_first_copy_lacked(monkeypatch):
    def script(handler):
        _bare_plan(handler, 0)
        _call(handler, "a.txt")
        handler.print_plan(PLAN, 1)
        _call(handler, "b.txt")

    steps = _run_turn(monkeypatch, script)

    plans = [s for s in steps if s.type == "plan"]
    assert len(plans) == 1
    assert plans[0].currentStep == 1
    assert plans[0].planNarrations == ["Reading file: a.txt", "Reading file: b.txt"]


def test_resent_plan_without_plain_lines_keeps_the_saved_ones(monkeypatch):
    def script(handler):
        handler.print_plan(PLAN, 0)
        _call(handler, "a.txt")
        _bare_plan(handler, 1)
        _call(handler, "b.txt")

    steps = _run_turn(monkeypatch, script)

    plans = [s for s in steps if s.type == "plan"]
    assert len(plans) == 1
    assert plans[0].currentStep == 1
    assert plans[0].planNarrations == ["Reading file: a.txt", "Reading file: b.txt"]


def test_a_reopened_chat_still_names_what_a_browser_step_clicked(monkeypatch):
    def script(handler):
        handler._emit({"type": "tool_start", "tool": "browser_click"})
        handler._emit(
            {
                "type": "tool_result",
                "tool": "browser_click",
                "success": True,
                "target": '"MENU"',
            }
        )

    steps = _run_turn(monkeypatch, script)
    clicked = next(s for s in steps if s.tool == "browser_click")
    assert clicked.params == {"target": '"MENU"'}


def test_a_reopened_chat_does_not_name_a_field_from_its_snapshot(monkeypatch):
    def script(handler):
        for target in ['"Email address"', None]:
            relay_module._dispatch_one(
                handler,
                {"type": "tool_call", "tool": "browser_type", "args": {"ref": "g1e2"}},
            )
            event = {
                "type": "tool_result",
                "tool": "browser_type",
                "data": {"status": "ok", "snapshot": "Comment private draft"},
            }
            if target:
                event["target"] = target
            relay_module._dispatch_one(handler, event)

    steps = [s for s in _run_turn(monkeypatch, script) if s.tool == "browser_type"]
    assert steps[0].params == {"target": '"Email address"'}
    assert not steps[1].params
    assert "private draft" not in str(steps)
