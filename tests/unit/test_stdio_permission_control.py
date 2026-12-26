# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The flagship stdio transport's permission control channel.

The defect these pin: before the control channel existed the agent could ask
"may I run this?" and the answer had nowhere to travel, so every gated tool
auto-denied after a timeout and the user never got a way to say yes.
"""

import io
import json
import queue
import sys
import threading
import time

import pytest

# The stdio transport ships with the standalone gaia-agent wheel; skip when the
# core-only test job hasn't installed it.
pytest.importorskip("gaiapy")

from gaia_reference.stdio import (  # noqa: E402
    PermissionState,
    _pump_stdin,
    apply_control,
    parse_control,
    run_turn,
)


class GatedAgent:
    """Calls one confirmation-gated tool and reports what the console decided."""

    def __init__(self, tool="run_shell_command", args=None):
        self.console = None
        self.tool = tool
        self.args = {"command": "pwd"} if args is None else args

    def process_query(self, _query):
        allowed = self.console.confirm_tool_execution(self.tool, self.args)
        return {"answer": f"decision={allowed}"}


def drive(state, decisions, agent=None, timeout=10.0):
    """Run one turn, feeding *decisions* once the prompt is actually on the wire."""
    agent = agent or GatedAgent()
    out = io.StringIO()

    def respond():
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if "needs_confirmation" in out.getvalue():
                break
            time.sleep(0.01)
        for decision in decisions:
            apply_control(
                {"gaia_control": "tool_decision", "decision": decision}, state
            )

    responder = threading.Thread(target=respond)
    responder.start()
    try:
        run_turn(agent, "go", out, state=state)
    finally:
        responder.join(timeout=timeout)
    return [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]


def events_of(events, kind):
    return [e for e in events if e.get("type") == kind]


def final_answer(events):
    return events_of(events, "final")[-1]["answer"]


class TestControlLinesAreNotQueries:
    """A question that happens to look like JSON must still be a question."""

    @pytest.mark.parametrize(
        "line",
        [
            "what does pwd do",
            '{"foo": 1}',
            '{"type": "tool_decision"}',
            "not json {",
            '["gaia_control"]',
        ],
    )
    def test_plain_lines_stay_queries(self, line):
        assert parse_control(line) is None

    def test_control_key_is_the_discriminator(self):
        parsed = parse_control('{"gaia_control":"full_access","enabled":true}')
        assert parsed is not None and parsed["enabled"] is True


class TestYesNoAlways:
    def test_allow_runs_the_tool_once(self):
        events = drive(PermissionState(), ["allow"])
        assert "decision=True" in final_answer(events)

    def test_deny_refuses_the_tool(self):
        events = drive(PermissionState(), ["deny"])
        assert "decision=False" in final_answer(events)

    def test_the_prompt_names_the_actual_invocation(self):
        """A prompt that hides the payload trains people to blind-approve."""
        events = drive(PermissionState(), ["deny"])
        prompt = events_of(events, "needs_confirmation")[0]
        # The command itself, once — the tool name rides on `action`.
        assert prompt["summary"] == "pwd", prompt["summary"]
        assert prompt["action"] == "run_shell_command"

    def test_always_suppresses_the_next_prompt_for_that_tool(self):
        state = PermissionState()
        first = drive(state, ["always"])
        assert events_of(first, "needs_confirmation"), "the first call must ask"
        assert "decision=True" in final_answer(first)

        # Nobody answers the second turn. If it prompted, it would still be
        # waiting — an "always" that does not stick is the defect this catches.
        second = drive(state, [])
        assert not events_of(second, "needs_confirmation")
        assert "decision=True" in final_answer(second)

    def test_always_does_not_leak_to_another_command(self):
        """The whole point of the narrow scope, end to end.

        Approving `gh issue list` for the session must not silently approve
        `rm -rf build` — the prompt described one command, so the grant covers
        one command.
        """
        state = PermissionState()
        drive(
            state,
            ["always"],
            agent=GatedAgent(args={"command": "gh issue list"}),
        )

        # The same command again: covered, no prompt.
        again = drive(state, [], agent=GatedAgent(args={"command": "gh issue list"}))
        assert not events_of(again, "needs_confirmation")
        assert "decision=True" in final_answer(again)

        # A different command on the SAME tool: must ask.
        other = drive(
            state, ["deny"], agent=GatedAgent(args={"command": "rm -rf build"})
        )
        assert events_of(other, "needs_confirmation"), "a different command must ask"
        assert "decision=False" in final_answer(other)

    def test_always_does_not_leak_to_another_tool(self):
        state = PermissionState()
        drive(state, ["always"], agent=GatedAgent(args={"command": "gh issue list"}))

        other = drive(
            state,
            ["deny"],
            agent=GatedAgent(tool="write_file", args={"file_path": "/tmp/x"}),
        )
        assert events_of(other, "needs_confirmation"), "a different tool must ask"

    def test_the_prompt_advertises_what_always_would_grant(self):
        events = drive(PermissionState(), ["deny"])
        prompt = events_of(events, "needs_confirmation")[0]
        assert prompt.get("always_scope") == "pwd", prompt

    def test_a_call_that_cannot_be_scoped_offers_no_always(self):
        """A bare shell invocation bounds nothing, so nothing may be granted."""
        events = drive(
            PermissionState(),
            ["deny"],
            agent=GatedAgent(args={"command": "bash -c 'rm -rf /'"}),
        )
        prompt = events_of(events, "needs_confirmation")[0]
        assert "always_scope" not in prompt, prompt

    def test_always_on_an_unscopable_call_does_not_grant_anything(self):
        """Answering "always" anyway approves this call only — never a grant."""
        state = PermissionState()
        first = drive(
            state,
            ["always"],
            agent=GatedAgent(args={"command": "bash -c whoami"}),
        )
        assert "decision=True" in final_answer(first), "the one call is approved"

        second = drive(
            state,
            ["deny"],
            agent=GatedAgent(args={"command": "bash -c whoami"}),
        )
        assert events_of(second, "needs_confirmation"), "it must ask again"
        assert "decision=False" in final_answer(second)


class TestFullAccessMode:
    def test_off_by_default(self):
        assert PermissionState().full_access is False

    @pytest.mark.parametrize("enabled", [True, False])
    def test_the_handler_is_told_it_is_full_access_not_just_auto_approve(self, enabled):
        """The shell widens only on ``full_access``; auto-approve alone is the
        unattended opt-in and must not run commands off the read-only list."""

        class _Handler:
            def session_grants(self):
                return set()

            def session_grant_scopes(self):
                return {}

        state = PermissionState(full_access=enabled)
        handler = _Handler()
        state.attach(handler)
        assert handler.full_access is enabled
        assert handler.auto_approve_gated_tools is enabled

        state.set_full_access(not enabled)
        assert handler.full_access is (not enabled)
        assert handler.auto_approve_gated_tools is (not enabled)

    def test_on_runs_gated_tools_without_asking(self):
        state = PermissionState()
        state.set_full_access(True)
        events = drive(state, [])
        assert not events_of(events, "needs_confirmation")
        assert "decision=True" in final_answer(events)

    def test_on_still_says_what_it_ran(self):
        """Silent autonomy is the thing being avoided, not the goal."""
        state = PermissionState()
        state.set_full_access(True)
        events = drive(state, [])
        warnings = [
            e
            for e in events_of(events, "status")
            if "Full access" in str(e.get("message"))
        ]
        assert warnings and "Checking the current folder" in warnings[0]["message"]
        assert "run_shell_command" not in warnings[0]["message"]

    def test_off_restores_prompting_immediately(self):
        state = PermissionState(full_access=True)
        state.set_full_access(False)
        events = drive(state, ["deny"])
        assert events_of(events, "needs_confirmation")
        assert "decision=False" in final_answer(events)

    def test_launch_flag_is_honoured(self):
        assert PermissionState(full_access=True).full_access is True


class TestFailClosed:
    def test_an_unreadable_decision_denies(self):
        events = drive(PermissionState(), ["maybe"])
        assert "decision=False" in final_answer(events)

    def test_a_decision_for_a_stale_prompt_is_dropped(self):
        """Approving what you read, not what arrived while you were reading."""
        state = PermissionState()
        out = io.StringIO()

        def respond():
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if "needs_confirmation" in out.getvalue():
                    break
                time.sleep(0.01)
            apply_control(
                {
                    "gaia_control": "tool_decision",
                    "decision": "allow",
                    "confirm_id": "belongs-to-a-prompt-that-is-gone",
                },
                state,
            )
            time.sleep(0.3)
            apply_control({"gaia_control": "tool_decision", "decision": "deny"}, state)

        responder = threading.Thread(target=respond)
        responder.start()
        try:
            run_turn(GatedAgent(), "go", out, state=state)
        finally:
            responder.join(timeout=10.0)

        events = [
            json.loads(line) for line in out.getvalue().splitlines() if line.strip()
        ]
        assert "decision=False" in final_answer(events)

    def test_a_decision_with_no_turn_running_is_ignored(self):
        # Must not raise: a late keystroke after a turn ended is ordinary.
        apply_control(
            {"gaia_control": "tool_decision", "decision": "allow"}, PermissionState()
        )

    def test_an_unknown_verb_is_ignored(self):
        state = PermissionState()
        apply_control({"gaia_control": "reboot_the_planet"}, state)
        assert state.full_access is False

    def test_a_turn_with_no_control_channel_cannot_be_approved(self, monkeypatch):
        """No state means no responder, so the gate must not open by default."""
        from gaia.ui.sse_handler import SSEOutputHandler

        monkeypatch.setattr(SSEOutputHandler, "confirm_timeout_seconds", 0.5)
        out = io.StringIO()
        run_turn(GatedAgent(), "go", out)
        events = [
            json.loads(line) for line in out.getvalue().splitlines() if line.strip()
        ]
        assert "decision=False" in final_answer(events)

    def test_a_bounded_wait_that_expires_denies(self, monkeypatch):
        """Whatever else changes, expiry never approves."""
        from gaia.ui.sse_handler import SSEOutputHandler

        monkeypatch.setattr(SSEOutputHandler, "confirm_timeout_seconds", 0.5)
        handler = SSEOutputHandler()
        assert handler.confirm_tool_execution("write_file", {"path": "/tmp/x"}) is False
        assert "timed out" in handler.confirmation_denied_reason("write_file")


class TestGrantsSurviveTheTurnBoundary:
    def test_detach_carries_grants_back_into_the_session(self):
        from gaia.ui.sse_handler import SSEOutputHandler

        call = ("write_file", {"file_path": "/tmp/x"})

        state = PermissionState()
        handler = SSEOutputHandler()
        state.attach(handler)
        handler.grant_call_for_session(*call)
        state.detach(handler)

        nxt = SSEOutputHandler()
        state.attach(nxt)
        assert nxt.call_is_granted(*call)
        # And it is still only that call.
        assert not nxt.call_is_granted("write_file", {"file_path": "/tmp/other"})

    def test_attach_hands_over_a_long_wait_the_client_wins(self):
        """A modal on screen must not expire under the person reading it — but
        it must expire eventually.

        This used to hand over ``None`` (wait forever), which is right up until
        the client cannot answer: an agent parked on a question nobody can see
        never ends its turn. The backstop must sit clear of the TUI's own
        10-minute bound so a real answer is never pre-empted by it.
        """
        from gaia_reference.stdio import ORPHANED_CONFIRM_TIMEOUT_SECONDS

        from gaia.ui.sse_handler import SSEOutputHandler

        handler = SSEOutputHandler()
        PermissionState().attach(handler)

        assert handler.confirm_timeout_seconds == ORPHANED_CONFIRM_TIMEOUT_SECONDS
        assert ORPHANED_CONFIRM_TIMEOUT_SECONDS > 10 * 60, (
            "the backstop must outlast the TUI's own bound, or it steals the "
            "decision the user was making"
        )


class TestStdinClosingEndsAParkedTurn:
    """A confirmation waits for a person, so only the orphan backstop bounds it.

    Fifteen minutes of a held model slot is far too long to make a host that has
    already exited pay, so stdin closing must end the wait too. The sentinel
    the pump queues on EOF sits BEHIND the running turn, so on its own it never
    reaches a turn parked on a prompt: the child outlived its parent, kept the
    model slot, and only a kill ended it.
    """

    @staticmethod
    def _park_a_turn(state, out, agent):
        turn = threading.Thread(
            target=run_turn,
            args=(agent, "go", out),
            kwargs={"state": state},
            daemon=True,
        )
        turn.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if "needs_confirmation" in out.getvalue():
                return turn
            time.sleep(0.01)
        raise AssertionError("the turn never reached the confirmation")

    def test_eof_ends_a_turn_parked_on_a_confirmation(self, monkeypatch):
        state = PermissionState()
        out = io.StringIO()
        turn = self._park_a_turn(state, out, GatedAgent())

        monkeypatch.setattr(sys, "stdin", io.StringIO(""))  # the host went away
        queries = queue.Queue()
        _pump_stdin(queries, state)

        turn.join(timeout=15.0)
        assert not turn.is_alive(), "the turn never ended — the process is immortal"

        events = [
            json.loads(line) for line in out.getvalue().splitlines() if line.strip()
        ]
        terminals = [e for e in events if e.get("type") in ("final", "error")]
        assert len(terminals) == 1, "the turn must still end with ONE terminal event"
        assert "decision=False" in final_answer(events), "an abandoned prompt is a deny"
        assert queries.get_nowait() is None, "the run-loop sentinel is still queued"

    def test_eof_with_no_turn_running_is_ordinary(self, monkeypatch):
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        queries = queue.Queue()

        _pump_stdin(queries, PermissionState())  # must not raise

        assert queries.get_nowait() is None

    def test_cancelling_reports_whether_there_was_a_turn(self):
        from gaia.ui.sse_handler import SSEOutputHandler

        state = PermissionState()
        assert state.cancel_active() is False

        handler = SSEOutputHandler()
        state.attach(handler)
        assert state.cancel_active() is True
        assert handler.cancelled.is_set()

    def test_the_cancel_verb_ends_the_turn_and_keeps_session_state(self):
        """The host's Esc stops the turn in-process instead of killing the agent.

        Killing it lost the loaded skills, "always" grants, history and full
        access; a cooperative cancel has to end the turn through its one
        terminal event and leave all of that where it was.
        """

        class SlowAgent:
            def __init__(self):
                self.console = None
                self.started = threading.Event()
                self.stopped_early = False

            def process_query(self, query):
                self.started.set()
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    if self.console.cancelled.is_set():
                        self.stopped_early = True
                        return {"status": "cancelled", "result": ""}
                    time.sleep(0.02)
                return {"status": "success", "result": "finished"}

        state = PermissionState(full_access=True)
        agent = SlowAgent()
        out = io.StringIO()

        def cancel_once_running():
            assert agent.started.wait(5.0), "the turn never started"
            apply_control({"gaia_control": "cancel"}, state)

        canceller = threading.Thread(target=cancel_once_running, daemon=True)
        canceller.start()
        began = time.monotonic()
        run_turn(agent, "clean up the build dir", out, state=state)
        canceller.join(timeout=5.0)

        events = [
            json.loads(line) for line in out.getvalue().splitlines() if line.strip()
        ]
        terminals = [e for e in events if e.get("type") in ("final", "error")]
        assert agent.stopped_early, "the agent never saw the cancel"
        assert time.monotonic() - began < 5.0, "the turn ran on after the cancel"
        assert (
            len(terminals) == 1
        ), "a cancelled turn still ends with ONE terminal event"
        assert (
            state.full_access is True
        ), "cancelling must not touch the permission mode"

    def test_cancel_with_no_turn_running_is_ignored(self):
        # A cancel that loses the race with the turn's own end is ordinary.
        apply_control({"gaia_control": "cancel"}, PermissionState())


class TestTheHandoffIsAtomic:
    """A decision must reach the handler that is live when it is applied.

    The race has no black-box seam — it needs the turn thread to detach and the
    next to attach between two statements — so the invariant is asserted
    directly instead: the lock is still held when the handler is used. With it
    dropped first, a decision carrying no ``confirm_id`` (the TUI omits it when
    empty) is accepted by a handler nobody is waiting on while the live prompt
    keeps waiting, and the "no turn is running" warning never fires either.
    """

    class _Handler:
        auto_approve_gated_tools = False
        confirm_timeout_seconds = 60.0

        def __init__(self):
            self.cancelled = threading.Event()
            self.calls = []

        def session_grants(self):
            return set()

        def session_grant_scopes(self):
            return {}

        def resolve_tool_confirmation(self, **kwargs):
            self.calls.append(kwargs)
            return True

    def test_the_lock_is_held_while_the_handler_is_used(self):
        state = PermissionState()
        handler = self._Handler()
        state.attach(handler)
        held = []
        original = handler.resolve_tool_confirmation

        def _record(**kwargs):
            held.append(state._lock.locked())
            return original(**kwargs)

        handler.resolve_tool_confirmation = _record

        state.resolve("allow", None)

        assert held == [True], "the handler was used after the lock was dropped"
        assert handler.calls == [
            {"approved": True, "always": False, "confirm_id": None, "timed_out": False}
        ]

    def test_a_detached_handler_never_sees_the_decision(self):
        state = PermissionState()
        handler = self._Handler()
        state.attach(handler)
        state.detach(handler)

        state.resolve("allow", None)

        assert handler.calls == []


class ReasonReportingAgent(GatedAgent):
    """Reports why a gated call was refused, the way the agent loop tells the model."""

    def process_query(self, _query):
        allowed = self.console.confirm_tool_execution(self.tool, self.args)
        reason = "" if allowed else self.console.confirmation_denied_reason(self.tool)
        timed_out = self.console.confirmation_timed_out(self.tool)
        return {"answer": f"decision={allowed} timed_out={timed_out} reason={reason}"}


class TestATimeoutIsNotARefusal:
    """#4446: an unanswered prompt must never be reported as the user saying no."""

    def test_timeout_denies_and_says_it_timed_out(self):
        events = drive(PermissionState(), ["timeout"], agent=ReasonReportingAgent())
        answer = final_answer(events)
        assert "decision=False" in answer
        assert "timed_out=True" in answer
        assert "timed out" in answer
        assert "did NOT refuse" in answer
        assert "declined by the user" not in answer

    def test_a_real_deny_is_still_the_users_decision(self):
        events = drive(PermissionState(), ["deny"], agent=ReasonReportingAgent())
        assert "declined by the user" in final_answer(events)
        assert "timed_out=False" in final_answer(events)


class TestPromptsSayWhatTheCallDoes:
    """#4446: the label follows the command, and "always" covers its family."""

    def test_a_test_run_is_execute_with_a_family_grant(self):
        agent = GatedAgent(args={"command": "cd proj && python -m pytest -q 2>&1"})
        prompt = events_of(
            drive(PermissionState(), ["deny"], agent=agent), "needs_confirmation"
        )[0]
        assert prompt["risk"] == "execute"
        assert prompt["always_scope"] == "pytest (runs the test code it finds)"
        assert prompt["summary"].splitlines()[0] == "python -m pytest -q 2>&1"

    def test_a_delete_is_destructive_and_offers_no_always(self):
        agent = GatedAgent(args={"command": "rm -rf build"})
        prompt = events_of(
            drive(PermissionState(), ["deny"], agent=agent), "needs_confirmation"
        )[0]
        assert prompt["risk"] == "destructive"
        assert "always_scope" not in prompt

    def test_always_on_one_spelling_covers_another(self):
        state = PermissionState()
        first = GatedAgent(args={"command": "python -m pytest -q tests/"})
        assert "decision=True" in final_answer(drive(state, ["always"], agent=first))
        # Nobody answers: if this prompted, the turn would still be waiting.
        second = GatedAgent(args={"command": "cd x && pytest 2>&1 | tail -5"})
        events = drive(state, [], agent=second, timeout=0.5)
        assert not events_of(events, "needs_confirmation")
        assert "decision=True" in final_answer(events)


class TestAcceptEdits:
    """Accept edits: workspace file edits run unasked; nothing else does."""

    def test_an_edit_inside_the_workspace_runs_without_asking(self, tmp_path):
        state = PermissionState(accept_edits=True, edit_roots=(str(tmp_path),))
        agent = GatedAgent(
            tool="write_file", args={"file_path": str(tmp_path / "a.py")}
        )
        events = drive(state, [], agent=agent, timeout=0.5)
        assert not events_of(events, "needs_confirmation")
        assert "decision=True" in final_answer(events)

    def test_an_edit_outside_the_workspace_still_asks(self, tmp_path):
        inside = tmp_path / "ws"
        inside.mkdir()
        state = PermissionState(accept_edits=True, edit_roots=(str(inside),))
        agent = GatedAgent(
            tool="write_file", args={"file_path": str(tmp_path / "b.py")}
        )
        events = drive(state, ["deny"], agent=agent)
        assert events_of(events, "needs_confirmation")

    def test_an_edit_under_dot_git_still_asks(self, tmp_path):
        state = PermissionState(accept_edits=True, edit_roots=(str(tmp_path),))
        hook = tmp_path / ".git" / "hooks" / "pre-commit"
        agent = GatedAgent(tool="write_file", args={"file_path": str(hook)})
        events = drive(state, ["deny"], agent=agent)
        assert events_of(events, "needs_confirmation")

    def test_a_shell_command_still_asks(self, tmp_path):
        state = PermissionState(accept_edits=True, edit_roots=(str(tmp_path),))
        events = drive(state, ["deny"])
        assert events_of(events, "needs_confirmation")

    def test_the_control_verb_toggles_it_mid_session(self, tmp_path):
        state = PermissionState(edit_roots=(str(tmp_path),))
        apply_control({"gaia_control": "accept_edits", "enabled": True}, state)
        assert state.accept_edits
        agent = GatedAgent(tool="edit_file", args={"file_path": str(tmp_path / "x.md")})
        assert not events_of(
            drive(state, [], agent=agent, timeout=0.5), "needs_confirmation"
        )
        apply_control({"gaia_control": "accept_edits", "enabled": False}, state)
        assert events_of(drive(state, ["deny"], agent=agent), "needs_confirmation")

    def test_project_dir_is_resolved_the_way_the_file_tools_do(self, tmp_path):
        """A relative file_path under an outside project_dir lands outside."""
        inside = tmp_path / "ws"
        inside.mkdir()
        state = PermissionState(accept_edits=True, edit_roots=(str(inside),))
        agent = GatedAgent(
            tool="write_file",
            args={"file_path": "x.sh", "project_dir": str(tmp_path / "elsewhere")},
        )
        events = drive(state, ["deny"], agent=agent)
        assert events_of(events, "needs_confirmation")


def test_edit_target_matches_the_file_tools_resolution(tmp_path):
    """Pins parity with gaia.agents.tools.file_io_tools._resolve_target."""
    import os

    from gaia.agents.base.console import edit_target
    from gaia.agents.tools.file_io_tools import _resolve_target

    for args in (
        {"file_path": "a/b.py"},
        {"file_path": "a/b.py", "project_dir": str(tmp_path)},
        {"file_path": str(tmp_path / "c.py"), "project_dir": "/elsewhere"},
        {"file_path": "~/a/b.py"},
        {"file_path": "~/a/b.py", "project_dir": str(tmp_path)},
    ):
        expected = _resolve_target(args["file_path"], args.get("project_dir"))
        assert os.path.realpath(edit_target(args)) == str(expected)


def test_a_home_relative_path_is_not_read_as_inside_the_workspace(
    tmp_path, monkeypatch
):
    from gaia.ui.sse_handler import SSEOutputHandler

    home = tmp_path / "home"
    workspace = tmp_path / "ws"
    home.mkdir()
    workspace.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(workspace)

    handler = SSEOutputHandler()
    handler.accept_edits = True
    handler.edit_roots = (str(workspace),)
    assert handler.edit_is_auto_accepted("write_file", {"file_path": "a/b.py"})
    assert not handler.edit_is_auto_accepted("write_file", {"file_path": "~/a/b.py"})


def test_a_file_that_would_shadow_a_program_is_never_auto_accepted(
    tmp_path, monkeypatch, fake_os_name
):
    from gaia.agents.base import console, write_safety

    fake_os_name(write_safety, "nt")
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.setattr(
        console.shutil, "which", lambda name: "/bin/" + name if name == "git" else None
    )
    assert not console.edit_is_inside(str(tmp_path / "git.bat"), (str(tmp_path),))
    assert console.edit_is_inside(str(tmp_path / "notes.bat"), (str(tmp_path),))
    assert console.edit_is_inside(str(tmp_path / "git.py"), (str(tmp_path),))


@pytest.mark.parametrize(
    "relative",
    [".bashrc", ".envrc", ".github/workflows/ci.yml", "src/.hidden/x.py"],
)
def test_a_hidden_file_inside_the_workspace_still_asks(tmp_path, relative):
    """Dotfiles run code on their own (shell rc, direnv, CI) — like .git."""
    from gaia.agents.base.console import edit_is_inside

    assert not edit_is_inside(str(tmp_path / relative), (str(tmp_path),))
    assert edit_is_inside(str(tmp_path / "src" / "app.py"), (str(tmp_path),))


def test_a_home_folder_or_drive_root_is_never_a_workspace(tmp_path, monkeypatch):
    """Started from ~, every file the user owns would count as "inside"."""
    import os

    from gaia.agents.base.console import edit_is_inside

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert not edit_is_inside(str(tmp_path / "notes.md"), (str(tmp_path),))
    root = os.path.abspath(os.sep)
    assert not edit_is_inside(os.path.join(root, "notes.md"), (root,))


class TestATimeoutReachesTheAgentLoop:
    """#4446/#4447: the loop records a refusal only when somebody said no."""

    @staticmethod
    def _agent(tmp_path):
        from unittest.mock import patch

        from gaia.agents.base.agent import Agent
        from gaia.agents.base.console import SilentConsole
        from gaia.agents.base.denied_effects import DeniedEffects
        from gaia.agents.base.tools import tool

        script = tmp_path / "run_tests.py"
        script.write_text("import pytest\nraise SystemExit(pytest.main(['-q']))\n")

        class Probe(Agent):
            def _get_system_prompt(self):
                return "probe"

            def _create_console(self):
                return SilentConsole()

            def _register_tools(self):
                @tool
                def run_shell_command(command: str) -> dict:
                    """Probe shell."""
                    return {"status": "success", "return_code": 0}

                @tool
                def execute_python_file(file_path: str) -> dict:
                    """Probe python runner."""
                    return {"status": "success", "return_code": 0}

            def process_query(self, _query):
                self.first = self._execute_tool(
                    "run_shell_command", {"command": "pytest -q"}
                )
                self.reroute_blocked = self._denied_effects.conflict(
                    "execute_python_file", {"file_path": str(script)}
                )
                return {"answer": self.first["error"]}

        with patch("gaia.agents.base.agent.AgentSDK"):
            agent = Probe(silent_mode=True, skip_lemonade=True)
        agent._denied_effects = DeniedEffects(str(tmp_path))
        # No history to budget: the model client is a mock with no context size.
        agent.conversation_history = None
        return agent

    def test_a_timeout_records_no_refusal(self, tmp_path):
        from gaia.agents.base.agent import Agent

        agent = self._agent(tmp_path)
        answer = final_answer(drive(PermissionState(), ["timeout"], agent=agent))

        assert agent.first["status"] == "denied" and agent.first["timed_out"] is True
        assert "did NOT refuse" in answer
        assert "ask whether to try again" in answer
        # Not a "no", so the recovery prompt's "do not retry" is not the one sent.
        assert not Agent._is_denial_error(agent.first["error"])
        assert not agent._denied_effects
        assert agent.reroute_blocked is None

    def test_a_decline_records_a_refusal(self, tmp_path):
        from gaia.agents.base.agent import Agent

        agent = self._agent(tmp_path)
        answer = final_answer(drive(PermissionState(), ["deny"], agent=agent))

        assert agent.first["status"] == "denied" and "timed_out" not in agent.first
        assert "declined by the user" in answer
        # A real "no" gets the "do not retry" recovery prompt.
        assert Agent._is_denial_error(agent.first["error"])
        assert agent.reroute_blocked is not None
