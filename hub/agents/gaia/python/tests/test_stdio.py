# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The collapsed stdin/stdout transport.

No daemon, no HTTP port, no bearer token, no model-slot lease. The properties
worth pinning are the ones the removed layers used to get wrong: the agent
outlives a turn, stdout carries JSON events and nothing else, and every turn
ends with exactly one terminal event.
"""

import io
import json
import logging
import os
import queue
import re
import subprocess
import sys
from pathlib import Path

import pytest
from gaia_reference import stdio

from gaia.agents.base import model_switch  # noqa: E402
from gaia.agents.base.history import HIDDEN_TURNS_NOTE
from gaia.llm.lemonade_launcher import StartHint


def _logger_tree():
    return [logging.getLogger()] + [
        lg
        for lg in list(logging.root.manager.loggerDict.values())
        if isinstance(lg, logging.Logger)
    ]


@pytest.fixture
def configure_logging(tmp_path, monkeypatch):
    """Run ``_configure_logging`` for real, then put the process back.

    It rebinds ``sys.stdout`` and rewrites every logger in the tree, so without
    this teardown one test would reconfigure logging for the whole session.
    Returns a callable taking the stand-in for the real stdout pipe.
    """
    monkeypatch.setenv(stdio.LOG_PATH_ENV, str(tmp_path / "agent.log"))
    saved_stdout = sys.stdout
    saved = [(lg, list(lg.handlers), lg.level, lg.propagate) for lg in _logger_tree()]
    pre_existing = {id(h) for _, handlers, _, _ in saved for h in handlers}

    yield lambda wire, dev=False: stdio._configure_logging(wire, dev=dev)

    # Only the handlers this call opened are closed — closing one that already
    # belonged to the session would break every later test that logs through it.
    for lg in _logger_tree():
        for handler in list(lg.handlers):
            if id(handler) not in pre_existing and isinstance(
                handler, logging.FileHandler
            ):
                handler.close()
        lg.handlers = []
    for lg, handlers, level, propagate in saved:
        lg.handlers, lg.level, lg.propagate = handlers, level, propagate
    sys.stdout = saved_stdout


def _log_text(path):
    for handler in logging.getLogger(stdio.AUDIT_LOGGER_NAME).handlers:
        handler.flush()
    for handler in logging.getLogger().handlers:
        handler.flush()
    return path.read_text(encoding="utf-8")


class _FakeAgent:
    """Records turns so a test can prove the SAME instance served both."""

    def __init__(self, script=None):
        self.console = None
        self.queries = []
        self.loaded_skills = {}
        self._script = script or []

    def process_query(self, query):
        self.queries.append(query)
        for event in self._script:
            self.console.event_queue.put(dict(event))
        return {"answer": f"answered: {query}"}


def _lines(buf):
    return [line for line in buf.getvalue().split("\n") if line.strip()]


def _run(agent, query):
    out = io.StringIO()
    stdio.run_turn(agent, query, out)
    return out


def test_settings_rebuild_warns_on_the_next_real_stdio_turn(monkeypatch):
    from gaia_reference import agent as agent_mod

    from gaia.skills.errors import SkillUnavailableError

    class SkilledAgent(_FakeAgent):
        def load_skill(self, name):
            if name == "broken":
                raise SkillUnavailableError("synthetic private load error")
            self.loaded_skills[name] = object()

    old = SkilledAgent()
    old.model_id = None
    old.conversation_history = []
    old.loaded_skills.update({"coding": object(), "broken": object()})
    old.built_settings_changed = lambda: True
    monkeypatch.setattr(agent_mod, "GaiaAgent", lambda **kw: SkilledAgent())
    monkeypatch.setattr(agent_mod, "GaiaAgentConfig", lambda **kw: kw)

    agent = stdio.follow_settings(old, {})
    assert set(agent.loaded_skills) == {"coding"}
    # A non-chat command has no chat turn on which to show the notice.
    control = io.StringIO()
    stdio.dispatch_query(agent, stdio.CLEAR_CONVERSATION_QUERY, control)
    assert "was not restored" not in control.getvalue()
    events = [json.loads(line) for line in _lines(_run(agent, "hello"))]
    assert events[0] == {
        "type": "status",
        "level": "warning",
        "message": "Skill 'broken' was not restored after settings changed: "
        "the current model does not offer the tools it needs. Reload it if needed.",
    }
    assert events[-1]["type"] == "final"
    assert "was not restored" not in _run(agent, "again").getvalue()


# ---------------------------------------------------------------------------
# What actually keeps the wire clean
# ---------------------------------------------------------------------------
#
# One unstructured line desynchronises the reader's line scanner permanently.
# Asserting that ``_write``'s json.dumps output parses as JSON cannot catch
# that — the polluters are a library logging to stdout and a stray ``print``,
# and both are stopped by ``_configure_logging``.


def test_a_library_logging_to_stdout_cannot_reach_the_wire(configure_logging):
    """Handlers built at import time already hold the real stdout."""
    wire = io.StringIO()
    noisy = logging.getLogger("some.noisy.library")
    noisy.addHandler(logging.StreamHandler(wire))

    configure_logging(wire, dev=True)
    noisy.error("a library complaining on stdout")

    assert wire.getvalue() == "", "a log record reached the wire"


def test_the_agent_log_rotates_at_its_cap(configure_logging, tmp_path, monkeypatch):
    """gaia-agent.log is bounded like gaia.log, audit records included."""
    monkeypatch.setenv("GAIA_LOG_MAX_MB", "1")
    monkeypatch.setenv("GAIA_LOG_BACKUPS", "1")
    configure_logging(io.StringIO(), dev=True)

    chunk = "x" * 1024
    for _ in range(1200):  # ~1.2 MB, past the 1 MB cap
        logging.getLogger("gaia.test").error(chunk)
    logging.getLogger(stdio.AUDIT_LOGGER_NAME).log(stdio.AUDIT_LEVEL, "audited")
    _log_text(tmp_path / "agent.log")

    log = tmp_path / "agent.log"
    assert (tmp_path / "agent.log.1").exists(), "the log never rotated"
    assert log.stat().st_size <= 1024 * 1024
    assert not (tmp_path / "agent.log.2").exists(), "kept more than one backup"
    assert "audited" in log.read_text(encoding="utf-8")


def test_a_stray_print_cannot_reach_the_wire(configure_logging):
    """``print`` in code we do not control is the other way stdout gets dirty."""
    wire = io.StringIO()
    sys.stdout = wire  # stand in for the real pipe; the fixture restores it

    configure_logging(wire, dev=False)
    print("a stray print from a library")

    assert wire.getvalue() == "", "a print reached the wire"
    assert sys.stdout is sys.stderr


def test_a_turn_still_writes_only_json_events(configure_logging):
    """And with logging locked down, the turn's own output is still parseable."""
    wire = io.StringIO()
    sys.stdout = wire
    configure_logging(wire, dev=True)

    out = _run(_FakeAgent(), "hello")

    assert wire.getvalue() == ""
    for line in _lines(out):
        json.loads(line)


# ---------------------------------------------------------------------------
# The permission audit trail
# ---------------------------------------------------------------------------
#
# The switch that makes every gated tool run unattended must leave a record in
# a NORMAL session. apply_control writes nothing to stdout by design, so if the
# log drops it too, enabling full access happened nowhere at all.


def test_a_full_access_toggle_is_recorded_at_the_default_log_level(configure_logging):
    wire = io.StringIO()
    path = configure_logging(wire, dev=False)  # user mode, NOT --dev

    stdio.PermissionState().set_full_access(True)

    assert "Full access ENABLED" in _log_text(path)
    assert wire.getvalue() == "", "the audit trail must never touch the wire"


def test_turning_full_access_off_is_recorded_too(configure_logging):
    wire = io.StringIO()
    path = configure_logging(wire, dev=False)

    stdio.PermissionState(full_access=True).set_full_access(False)

    assert "Full access disabled" in _log_text(path)


def test_launching_unattended_is_recorded_too(configure_logging):
    """--full-access never goes through set_full_access, so the strongest
    case for a record is the one that had none."""
    wire = io.StringIO()
    path = configure_logging(wire, dev=False)

    stdio.PermissionState(full_access=True)

    assert "Full access ENABLED at launch" in _log_text(path)


# ---------------------------------------------------------------------------
# Bypass reaches the SHELL gates, not just the confirmation prompt (#3373).
#
# The two are separate attributes on purpose: an unattended harness that only
# pre-approves prompts (GAIA_AUTO_APPROVE_TOOLS) must not inherit an unguarded
# shell. Only PermissionState sets both.
# ---------------------------------------------------------------------------


class _Handler:
    """The slice of SSEOutputHandler that PermissionState writes to."""

    def __init__(self):
        self.auto_approve_gated_tools = False
        self.full_access = False
        self.confirm_timeout_seconds = 0
        self._grants = set()
        self._scopes = {}

    def session_grants(self):
        return self._grants

    def session_grant_scopes(self):
        return self._scopes


def test_attach_hands_the_turn_both_halves_of_full_access():
    handler = _Handler()

    stdio.PermissionState(full_access=True).attach(handler)

    assert handler.auto_approve_gated_tools is True
    assert handler.full_access is True


def test_attach_leaves_a_normal_session_fully_gated():
    handler = _Handler()

    stdio.PermissionState().attach(handler)

    assert handler.auto_approve_gated_tools is False
    assert handler.full_access is False


def test_toggling_full_access_mid_turn_reaches_the_shell_gates():
    handler = _Handler()
    state = stdio.PermissionState()
    state.attach(handler)

    state.set_full_access(True)
    assert handler.full_access is True

    # /bypass off must put the shell guardrails back on the next command, not
    # at the next turn boundary.
    state.set_full_access(False)
    assert handler.full_access is False


def test_the_shell_mixin_reads_the_attached_handler():
    """End to end through the real predicate, not a re-implementation of it."""
    from gaia.agents.tools.shell_tools import ShellToolsMixin

    class _Agent(ShellToolsMixin):
        def __init__(self):
            self.console = _Handler()

    agent = _Agent()
    assert agent.full_access_active() is False
    # `make` is a developer binary, ungranted by default: the chain is refused.
    assert agent._validate_shell_command("cd . && make build")[0] is not None

    stdio.PermissionState(full_access=True).attach(agent.console)

    assert agent.full_access_active() is True
    assert agent._validate_shell_command("cd . && make build")[0] is None


def test_a_denied_and_dropped_decision_is_recorded_at_the_default_level(
    configure_logging,
):
    """An unreadable decision is denied; with no turn running it is dropped.

    Both are security history, and both used to log one tier below what user
    mode keeps.
    """
    wire = io.StringIO()
    path = configure_logging(wire, dev=False)

    stdio.apply_control(
        {stdio.CONTROL_KEY: stdio.CONTROL_TOOL_DECISION, "decision": "maybe"},
        stdio.PermissionState(),
    )

    text = _log_text(path)
    assert "Unknown tool decision 'maybe' — denying" in text
    assert "no turn is running" in text
    assert wire.getvalue() == ""


def test_turn_ends_with_exactly_one_terminal_event():
    """A turn with no terminal event leaves the reader blocked on a dead pipe."""
    out = _run(_FakeAgent(), "hello")

    terminals = [
        json.loads(line)
        for line in _lines(out)
        if json.loads(line).get("type") in ("final", "error")
    ]
    assert len(terminals) == 1
    assert terminals[0]["type"] == "final"
    assert "answered: hello" in terminals[0]["answer"]


def test_the_console_is_handed_back_when_the_turn_ends():
    """Between turns the agent must not hold a dead handler.

    Base-agent threads outlive their turn (``_call_tool_bounded`` leaves a
    timed-out worker running), so a stale handler's queue grows with events
    nobody will ever drain, and its ``cancelled`` flag is already set.
    """
    agent = _FakeAgent()
    real_console = object()
    agent.console = real_console

    _run(agent, "hello")

    assert agent.console is real_console


def test_the_agent_survives_between_turns():
    """The whole point of the collapse: state set in one turn is there in the next.

    Under the old per-request construction a skill loaded in turn 1 was gone by
    turn 2, while the model kept telling the user it was still active.
    """
    agent = _FakeAgent()

    _run(agent, "first")
    agent.loaded_skills["github-triage"] = object()
    _run(agent, "second")

    assert agent.queries == ["first", "second"]
    assert "github-triage" in agent.loaded_skills


def test_an_agent_exception_becomes_a_terminal_error():
    """A crashed turn must report, not hang the reader."""

    class _Boom(_FakeAgent):
        def process_query(self, query):
            raise RuntimeError("tool exploded")

    out = _run(_Boom(), "hello")

    terminals = [
        json.loads(line)
        for line in _lines(out)
        if json.loads(line).get("type") in ("final", "error")
    ]
    assert len(terminals) == 1
    assert terminals[0]["type"] == "error"
    assert "tool exploded" in terminals[0]["detail"]


@pytest.mark.parametrize("gaias_own", [True, False])
def test_unreachable_lemonade_gets_actionable_copy(monkeypatch, gaias_own):
    """The raw urllib3 repr tells a user nothing; name the problem instead."""
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.describe_start_hint",
        lambda *a, **k: StartHint(instruction="Run: lemond --port 13305"),
    )
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.gaia_runs_lemonade", lambda *a: gaias_own
    )
    detail = stdio._terminal_error(
        ConnectionError("Max retries exceeded ... Connection refused")
    )["detail"]

    assert ("local LLM" in detail) is gaias_own
    assert "Max retries" not in detail
    # The daemon restarts GAIA's own server; one the user runs is theirs to
    # start, and the TUI names this machine's start instruction.
    assert ("Run: lemond --port 13305" in detail) is not gaias_own


def test_gaias_engine_that_cannot_start_names_the_setup_fix():
    from gaia.llm.lemonade_client import GaiaLemonadeStartError
    from gaia.llm.surface_hints import TUI_SETUP_HINT

    failed = GaiaLemonadeStartError(
        "Could not start GAIA's Lemonade Server: start failed",
        reason="lemond.exe is missing",
        log_file=None,
    )
    wrapped = RuntimeError("agent build failed")
    wrapped.__cause__ = failed
    detail = stdio._terminal_error(wrapped)["detail"]
    assert detail.startswith("GAIA's AI engine couldn't start: lemond.exe is missing")
    assert TUI_SETUP_HINT in detail


def test_an_anthropic_outage_is_not_blamed_on_lemonade():
    """The same "connection refused" words; the Lemonade fix points at the
    wrong backend, so a user restarts a server that was never involved."""
    detail = stdio._terminal_error(
        ConnectionError("anthropic: Max retries exceeded ... Connection refused")
    )["detail"]

    assert "gaia daemon start" not in detail
    assert "Lemonade Server" not in detail
    assert "Max retries exceeded" in detail


def test_an_anthropic_sdk_exception_is_recognised_by_its_module():
    """The text need not say "anthropic" — the exception's own module does."""

    class APIConnectionError(ConnectionError):
        pass

    APIConnectionError.__module__ = "anthropic._exceptions"

    detail = stdio._terminal_error(APIConnectionError("Connection refused"))["detail"]

    assert "gaia daemon start" not in detail
    assert "Lemonade Server" not in detail


def test_a_memory_dump_failure_becomes_a_terminal_error(monkeypatch):
    """A bad dump query is a real bug, not "you have no memories"."""

    def _boom(_agent):
        raise RuntimeError("memory schema drifted")

    monkeypatch.setattr(stdio, "build_memory_dump", _boom)

    event = stdio._memory_dump_event(_FakeAgent())

    assert event["type"] == "error"
    assert "memory schema drifted" in event["detail"]


def test_log_path_defaults_to_the_shared_file(monkeypatch):
    """No override: the historic shared location, unchanged."""
    monkeypatch.delenv(stdio.LOG_PATH_ENV, raising=False)

    assert stdio.log_path().name == "gaia-agent.log"
    assert stdio.log_path().parent.name == "logs"


def test_log_path_honours_the_env_override(tmp_path, monkeypatch):
    """Several agents can run at once and they all append to one file.

    Interleaved records from two sessions are worse than none: a timeout logged
    by a neighbouring agent reads as a failure of the one being watched. A
    harness driving a single TUI needs a private log to attribute anything.
    """
    private = tmp_path / "session" / "agent.log"
    monkeypatch.setenv(stdio.LOG_PATH_ENV, str(private))

    assert stdio.log_path() == private


def test_log_path_ignores_a_blank_override(tmp_path, monkeypatch):
    """An empty/whitespace value is an unset variable, not a request to log to ''."""
    monkeypatch.setenv(stdio.LOG_PATH_ENV, "   ")

    assert stdio.log_path().name == "gaia-agent.log"


# ---------------------------------------------------------------------------
# Conversation continuity
# ---------------------------------------------------------------------------
#
# The bug these guard: Agent composes each request as
# [system, *conversation_history, user], and nothing in the base class ever
# appends to conversation_history. The HTTP surface fills it per request; this
# transport did not, so every TUI turn reached the model as exactly two
# messages — system + the current question — and the agent could not resolve a
# reference to anything said one turn earlier.
#
# Observed: one turn after triaging amd/gaia, "cool, can you print issue 2975?"
# got "I need to know which repository it belongs to".
#
# test_the_agent_survives_between_turns did NOT catch this. It asserts that
# OBJECT state (agent.loaded_skills) survives, which it does — the agent is the
# same object. History is not accumulated object state; nobody was appending.


class _HistoryAgent(_FakeAgent):
    """A fake carrying the base class's conversation_history attribute."""

    def __init__(self):
        super().__init__()
        self.conversation_history = []
        # An explicit device keeps the history budget off the user's config file.
        self.device = "gpu"


def test_a_turn_is_recorded_for_the_next_prompt():
    agent = _HistoryAgent()

    stdio._record_turn(agent, "who owns amd/gaia?", "AMD does.")

    assert agent.conversation_history == [
        {"role": "user", "content": "who owns amd/gaia?"},
        {"role": "assistant", "content": "AMD does."},
    ]


def test_history_accumulates_across_turns():
    """The actual regression: turn 2 must be able to see turn 1."""
    agent = _HistoryAgent()

    stdio._record_turn(agent, "list issues in amd/gaia", "#2975, #2974, #2973")
    stdio._record_turn(agent, "print issue 2975", "...")

    contents = [m["content"] for m in agent.conversation_history]
    assert "list issues in amd/gaia" in contents, "the repo turn was not carried"
    assert len(agent.conversation_history) == 4


def test_clear_history_control_routes_to_a_queue_sentinel(monkeypatch):
    """The pump must hand clear_history to the turn loop, not the query path."""
    import io
    import queue as queue_mod

    lines = (
        json.dumps({stdio.CONTROL_KEY: stdio.CONTROL_CLEAR_HISTORY})
        + "\nhello after the clear\n"
    )
    monkeypatch.setattr(stdio.sys, "stdin", io.StringIO(lines))
    q: "queue_mod.Queue" = queue_mod.Queue()

    stdio._pump_stdin(q, stdio.PermissionState())

    first = q.get_nowait()
    assert isinstance(first, stdio._ClearHistory)
    assert q.get_nowait() == "hello after the clear"
    assert q.get_nowait() is None  # stdin closed


def test_clear_history_sentinel_empties_the_next_prompt():
    """After a clear, the next prompt must carry NO earlier turns — the exact
    /clear bug: the view emptied while conversation_history kept riding."""
    agent = _HistoryAgent()
    stdio._record_turn(agent, "my api key is hunter2", "Noted.")
    stdio._record_turn(agent, "what did I just tell you?", "hunter2")
    assert agent.conversation_history  # precondition: there is history to leak

    # The turn loop's sentinel branch, verbatim.
    history = getattr(agent, "conversation_history", None)
    if history is not None:
        history.clear()

    assert agent.conversation_history == []


def test_history_is_trimmed_in_whole_turns(monkeypatch):
    """A window opening on an answer whose question was dropped reads as the
    model asserting something unprompted."""
    from gaia.agents.base import history

    monkeypatch.setattr(history, "history_budget", lambda *args: 100)
    monkeypatch.setattr(history, "count_tokens", lambda *args: 10)
    agent = _HistoryAgent()

    for i in range(18):
        stdio._record_turn(agent, f"q{i}", f"a{i}")

    window = list(agent.conversation_history)
    assert len(window) == 12
    assert [m["role"] for m in window] == ["user", "assistant"] * 6
    assert window[0]["content"] == f"{HIDDEN_TURNS_NOTE}\n\nq12"
    assert window[-1]["content"] == "a17"


def test_an_empty_query_is_not_recorded():
    agent = _HistoryAgent()

    stdio._record_turn(agent, "   ", "something")

    assert agent.conversation_history == []


def test_an_agent_without_history_is_left_alone():
    """Never invent the attribute on an agent that does not define it."""
    agent = _FakeAgent()

    stdio._record_turn(agent, "hello", "hi")

    assert not hasattr(agent, "conversation_history")


def test_a_real_turn_lands_in_history():
    """End to end through _run, not just the helper."""
    agent = _HistoryAgent()

    _run(agent, "first question")

    assert [m["role"] for m in agent.conversation_history] == ["user", "assistant"]
    assert agent.conversation_history[0]["content"] == "first question"


class _PolicyBlockedAgent(_HistoryAgent):
    """Emits a mid-run governance block, then keeps working and answers.

    ``policy_alert`` maps to a canonical ``error`` (see sse_translation) while
    the run itself continues — the exact shape the write clamp exists for.
    """

    def process_query(self, query):
        self.queries.append(query)
        self.console.event_queue.put(
            {
                "type": "policy_alert",
                "reason": "blocked by policy",
                "tool": "write_file",
            }
        )
        return {"answer": "I carried on afterwards"}


def test_nothing_is_written_after_the_first_terminal_event():
    """The reader stops at the first terminal event, so a later ``final`` would
    be consumed as the opening events of the NEXT turn."""
    out = _run(_PolicyBlockedAgent(), "go")

    events = [json.loads(line) for line in _lines(out)]
    terminals = [e for e in events if e.get("type") in ("final", "error")]
    assert len(terminals) == 1, events
    assert terminals[0]["type"] == "error"
    assert events[-1] is terminals[0], "something was written after the terminal event"


class _JsonAnswerAgent(_FakeAgent):
    """Streams a JSON-protocol answer, then prints the real final with usage."""

    def process_query(self, query):
        import time

        self.queries.append(query)
        self.console.print_streaming_text('{"answer": "2"}')
        self.console.print_streaming_text("", end_of_stream=True)
        # Give the drain time to see the streamed answer before deciding.
        time.sleep(0.3)
        self.cancelled_early = self.console.cancelled.is_set()
        self.console.print_final_answer("2", total_tokens=7, input_tokens=900)
        return {"result": "2"}


def test_a_streamed_json_answer_does_not_cancel_the_turn():
    """#5087: the answer pulled out of the stream was sent as the final, so the
    run was cancelled before its answer-time checks and the usage was lost."""
    agent = _JsonAnswerAgent()

    events = [json.loads(line) for line in _lines(_run(agent, "say 2"))]

    assert agent.cancelled_early is False
    finals = [e for e in events if e["type"] in ("final", "error")]
    assert len(finals) == 1
    assert finals[0]["answer"] == "2"
    assert finals[0]["usage"]["input_tokens"] == 900
    assert finals[0]["usage"]["tokens"] == 7


class _StepLimitAgent(_FakeAgent):
    """Returns its answer the way a step-limit exit does: no answer event."""

    def process_query(self, query):
        self.queries.append(query)
        return {
            "result": "Here is what I got through.",
            "steps_taken": 50,
            "input_tokens": 35612,
            "output_tokens": 1034,
            "cached_tokens": 20000,
        }


def test_a_turn_that_returned_its_answer_still_reports_its_tokens():
    """Without usage the TUI cost meter counted the turn as unmeasured."""
    events = [json.loads(line) for line in _lines(_run(_StepLimitAgent(), "go"))]

    assert events[-1] == {
        "type": "final",
        "answer": "Here is what I got through.",
        "usage": {
            "steps": 50,
            "input_tokens": 35612,
            "tokens": 1034,
            "cached_tokens": 20000,
        },
    }


def test_a_returned_answer_with_no_counts_invents_none():
    events = [json.loads(line) for line in _lines(_run(_FakeAgent(), "go"))]

    assert "usage" not in events[-1]


class _ErrorWithToolsAgent(_FakeAgent):
    """Simulates a turn that ran tools and returned an error without printing."""

    def process_query(self, query):
        self.queries.append(query)
        self.console.print_tool_usage("read_file")
        self.console.print_tool_usage("run_shell")
        return {
            "status": "failed",
            "result": "Language model unreachable at step 3",
            "steps_taken": 3,
            "input_tokens": 1200,
            "output_tokens": 0,
            "conversation": [
                {"role": "user", "content": query},
                {
                    "role": "assistant",
                    "tool_calls": [{"function": {"name": "read_file"}}],
                },
                {"role": "tool", "name": "read_file", "content": "ok"},
                {
                    "role": "assistant",
                    "tool_calls": [{"function": {"name": "run_shell"}}],
                },
                {"role": "tool", "name": "run_shell", "content": "ok"},
            ],
        }


def test_a_returned_answer_after_tools_reports_tools_used():
    """#7262: non-verbose callers rely on usage.tools_used on error exits."""
    events = [json.loads(line) for line in _lines(_run(_ErrorWithToolsAgent(), "go"))]

    assert events[-1] == {
        "type": "final",
        "answer": "Language model unreachable at step 3",
        "usage": {
            "steps": 3,
            "tools_used": 2,
            "input_tokens": 1200,
        },
    }


def test_a_returned_answer_falls_back_to_handler_tool_count():
    """When process_query omits conversation/tools_used, handler count survives."""

    class _StreamedToolThenErrorAgent(_FakeAgent):
        def process_query(self, query):
            self.queries.append(query)
            self.console.print_tool_usage("read_file")
            return {"result": "failed after tool", "steps_taken": 1}

    events = [
        json.loads(line) for line in _lines(_run(_StreamedToolThenErrorAgent(), "go"))
    ]

    assert events[-1]["usage"] == {"steps": 1, "tools_used": 1}


def test_usage_from_result_tool_count_variants():
    assert stdio._usage_from_result({"tools_used": 3, "steps_taken": 2}) == {
        "steps": 2,
        "tools_used": 3,
    }
    assert (
        stdio._usage_from_result(
            {"tools_used": 0, "conversation": [{"role": "tool", "name": "x"}]},
            tool_count=2,
        )
        == {}
    )
    assert stdio._usage_from_result({"tools_used": True}) == {}
    assert stdio._usage_from_result("raw string", tool_count=2) == {"tools_used": 2}
    assert stdio._usage_from_result({"tools_used": -1}, tool_count=2) == {}
    assert stdio._usage_from_result({"conversation": []}, tool_count=2) == {}
    assert stdio._usage_from_result(
        {"conversation": [None, "tool", {"role": "assistant"}, {"role": "tool"}]}
    ) == {"tools_used": 1}


def test_earlier_turns_tool_results_are_not_counted():
    """model_messages replays the session's history, so its tool results span
    earlier turns; the handler's count for this turn wins over it."""
    history = [
        {"role": "user", "content": "earlier"},
        {"role": "tool", "name": "read_file", "content": "ok"},
        {"role": "tool", "name": "run_shell", "content": "ok"},
        {"role": "user", "content": "now"},
    ]
    assert stdio._usage_from_result({"model_messages": history}, tool_count=1) == {
        "tools_used": 1
    }
    assert stdio._usage_from_result({"model_messages": history}) == {}


def test_a_turn_that_ended_in_an_error_event_is_not_recorded():
    """Replaying a failure as if it were an answer teaches the model that the
    failure is what it said."""
    agent = _PolicyBlockedAgent()

    _run(agent, "go")

    assert agent.conversation_history == []


def test_a_crashed_turn_is_not_recorded_either():
    """The other error exit: process_query raised, so there is no answer."""

    class _BoomWithHistory(_HistoryAgent):
        def process_query(self, query):
            raise RuntimeError("tool exploded")

    agent = _BoomWithHistory()

    _run(agent, "hello")

    assert agent.conversation_history == []


def test_an_empty_final_is_still_recorded():
    """Dropping it would also drop the QUESTION, and "try that again" must not
    reach a model with no record it was asked."""

    class _SilentAgent(_HistoryAgent):
        def process_query(self, query):
            self.queries.append(query)
            return {"answer": ""}

    agent = _SilentAgent()

    _run(agent, "say nothing")

    assert [m["content"] for m in agent.conversation_history] == ["say nothing", ""]


# ---------------------------------------------------------------------------
# Live model switching (/model)
# ---------------------------------------------------------------------------
#
# Conversation history and loaded_skills must survive a switch — that's the
# whole point of swapping the client in place instead of respawning the
# child. Every fake here reuses the SAME agent object across assertions so a
# test that mutated agent.chat.llm_client but forgot to touch
# conversation_history would show up as a real regression.


class _AgentSDKConfigStub:
    """Stands in for gaia.chat.sdk.AgentConfig — the fields _switch_model reads."""

    def __init__(self):
        self.base_url = "http://127.0.0.1:13305/api/v1"
        self.system_prompt = "you are gaia"
        self.use_claude = False
        self.model = "Gemma-4-E4B-it-GGUF"
        self.claude_model = "claude-sonnet-5"


class _ChatAgentConfigStub:
    """Stands in for ChatAgentConfig, which names the field ``model_id``.

    Not the same shape as AgentConfig above: a stub carrying ``model`` here
    lets ``_apply_switch`` CREATE ``model_id``, so nothing can assert what
    rollback restores it to.
    """

    def __init__(self):
        self.use_claude = False
        self.model_id = None
        self.claude_model = "claude-sonnet-5"


class _AgentSDKStub:
    """Stands in for AgentSDK — the fields _switch_model / _model_state_event touch."""

    def __init__(self):
        self.config = _AgentSDKConfigStub()
        self.llm_client = "lemonade-client-0"

    @property
    def effective_model(self):
        return self.config.claude_model if self.config.use_claude else self.config.model


class _ModelSwitchAgent(_FakeAgent):
    """A fake carrying the live-model-switch surface stdio.py mutates."""

    def __init__(self):
        super().__init__()
        self.chat = _AgentSDKStub()
        self.config = _ChatAgentConfigStub()
        self._use_claude = False
        self.model_id = self.chat.config.model
        self.rebuild_count = 0

    def rebuild_system_prompt(self):
        self.rebuild_count += 1


def _listed(*model_ids):
    """What ``_lemonade_models`` returns: each id mapped to its catalog entry."""
    return {model_id: {"id": model_id} for model_id in model_ids}


def _model_run(agent, query):
    out = io.StringIO()
    stdio.run_model_command(agent, query, out)
    return out


def _events(out):
    return [json.loads(line) for line in _lines(out)]


def test_is_model_command_recognises_both_forms():
    assert stdio.is_model_command("/model")
    assert stdio.is_model_command("/model claude-sonnet-5")
    assert stdio.is_model_command("  /model claude-sonnet-5  ")
    assert not stdio.is_model_command("what model do you use?")
    assert not stdio.is_model_command("/modeling clay")


def test_model_command_never_reaches_process_query(stub_lemonade):
    """The LLM must never be asked to "answer" a slash command."""
    agent = _ModelSwitchAgent()

    _model_run(agent, "/model")

    assert agent.queries == []


def test_model_no_arg_lists_switchable_models(monkeypatch):
    from gaia_reference import stdio as stdio_mod

    monkeypatch.setattr(
        model_switch, "_lemonade_models", lambda base_url: ["Gemma-4-E4B-it-GGUF"]
    )
    agent = _ModelSwitchAgent()

    out = _model_run(agent, "/model")

    events = _events(out)
    assert len(events) == 1 and events[0]["type"] == "final"
    answer = events[0]["answer"]
    assert "claude-sonnet-5" in answer
    assert "Gemma-4-E4B-it-GGUF" in answer
    assert "current" in answer  # the resolved default is marked


def test_model_switch_to_claude_succeeds(monkeypatch, stub_lemonade):
    from gaia_reference import stdio as stdio_mod

    sentinel_client = object()
    monkeypatch.setattr(model_switch, "create_client", lambda **kwargs: sentinel_client)
    agent = _ModelSwitchAgent()

    out = _model_run(agent, "/model claude-opus-5")

    events = _events(out)
    assert [e["type"] for e in events] == ["status", "final"]
    banner = events[0]
    assert banner["model_id"] == "claude-opus-5"
    assert banner["model_display"] == "Opus 5"
    assert banner["model_backend"] == "claude"
    assert banner["model_remote"] is True
    assert "Opus 5" in events[1]["answer"]

    # The live client actually moved, and history-carrying state was never
    # touched by the swap.
    assert agent.chat.llm_client is sentinel_client
    assert agent.chat.config.use_claude is True
    assert agent.chat.config.claude_model == "claude-opus-5"
    assert agent._use_claude is True
    assert agent.model_id == "claude-opus-5"
    assert agent.config.use_claude is True
    assert agent.config.claude_model == "claude-opus-5"
    # Left absent-shaped: a Claude switch names no local model id.
    assert agent.config.model_id is None
    assert agent.rebuild_count == 1


def test_model_switch_to_local_succeeds(monkeypatch, stub_lemonade):
    from gaia_reference import stdio as stdio_mod

    sentinel_client = object()
    monkeypatch.setattr(
        model_switch,
        "_lemonade_models",
        lambda base_url: _listed("Qwen3-4B-Instruct-2507-GGUF"),
    )
    monkeypatch.setattr(model_switch, "create_client", lambda **kwargs: sentinel_client)
    agent = _ModelSwitchAgent()
    agent.chat.config.use_claude = True  # start on Claude, switch back to local

    out = _model_run(agent, "/model Qwen3-4B-Instruct-2507-GGUF")

    events = _events(out)
    assert [e["type"] for e in events] == ["status", "final"]
    assert events[0]["model_backend"] == "lemonade"
    assert events[0]["model_remote"] is False

    assert agent.chat.llm_client is sentinel_client
    assert agent.chat.config.use_claude is False
    assert agent.chat.config.model == "Qwen3-4B-Instruct-2507-GGUF"
    assert agent._use_claude is False
    assert agent.model_id == "Qwen3-4B-Instruct-2507-GGUF"
    assert agent.config.model_id == "Qwen3-4B-Instruct-2507-GGUF"


def test_model_switch_to_a_custom_model_uses_the_name_lemonade_lists(
    monkeypatch, stub_lemonade
):
    """A model registered as user.X is listed as X; /model user.X must find it."""
    from gaia_reference import stdio as stdio_mod

    built = []
    monkeypatch.setattr(
        model_switch,
        "_lemonade_models",
        lambda base_url: _listed("Gemma-4-E4B-it-GGUF", "Qwen3-0.6B-Q4_K_M-GGUF"),
    )
    monkeypatch.setattr(
        model_switch, "create_client", lambda **kwargs: built.append(kwargs) or object()
    )
    agent = _ModelSwitchAgent()

    events = _events(_model_run(agent, "/model user.Qwen3-0.6B-Q4_K_M-GGUF"))

    assert [e["type"] for e in events] == ["status", "final"]
    assert built[0]["model"] == "Qwen3-0.6B-Q4_K_M-GGUF"
    assert agent.chat.config.model == "Qwen3-0.6B-Q4_K_M-GGUF"


def test_model_switch_unknown_claude_id_is_refused_not_accepted(monkeypatch):
    from gaia_reference import stdio as stdio_mod

    called = []
    monkeypatch.setattr(
        model_switch, "create_client", lambda **kwargs: called.append(kwargs)
    )
    agent = _ModelSwitchAgent()
    previous_client = agent.chat.llm_client

    out = _model_run(agent, "/model claude-nonexistent-9")

    events = _events(out)
    assert len(events) == 1 and events[0]["type"] == "error"
    assert "Unknown Claude model" in events[0]["detail"]
    for valid_id in stdio_mod.CLAUDE_MODELS:
        assert valid_id in events[0]["detail"]
    # Never even attempted to build a client for a name that isn't offered.
    assert called == []
    # Nothing about the session moved.
    assert agent.chat.llm_client is previous_client
    assert agent.chat.config.use_claude is False
    assert agent._use_claude is False
    assert agent.rebuild_count == 0


def test_model_switch_unknown_local_id_is_refused_not_accepted(monkeypatch):
    from gaia_reference import stdio as stdio_mod

    monkeypatch.setattr(
        model_switch, "_lemonade_models", lambda base_url: ["Gemma-4-E4B-it-GGUF"]
    )
    agent = _ModelSwitchAgent()
    previous_client = agent.chat.llm_client

    out = _model_run(agent, "/model TotallyMadeUpModel-GGUF")

    events = _events(out)
    assert len(events) == 1 and events[0]["type"] == "error"
    assert "Unknown Lemonade model" in events[0]["detail"]
    assert "Gemma-4-E4B-it-GGUF" in events[0]["detail"]
    assert agent.chat.llm_client is previous_client
    assert agent.rebuild_count == 0


def test_missing_cloud_model_is_listed_again_after_its_key_is_replayed(
    monkeypatch, stub_lemonade
):
    """A restarted Lemonade forgot the gateway key; the readiness probe hands it back."""
    from gaia_reference import stdio as stdio_mod

    model = "amd.gpt-4.1"
    listings = [_listed("Gemma-4-E4B-it-GGUF"), _listed("Gemma-4-E4B-it-GGUF", model)]
    monkeypatch.setattr(
        model_switch, "_lemonade_models", lambda base_url: listings.pop(0)
    )
    probed = []
    monkeypatch.setattr(
        model_switch,
        "probe_model_present",
        lambda base, model_id: probed.append(model_id) or True,
    )
    monkeypatch.setattr(model_switch, "create_client", lambda **kwargs: object())
    agent = _ModelSwitchAgent()

    events = _events(_model_run(agent, f"/model {model}"))

    assert probed == [model]
    assert [e["type"] for e in events] == ["status", "final"]
    assert events[0]["model_id"] == model


def test_cloud_model_still_missing_after_replay_is_refused(monkeypatch):
    from gaia_reference import stdio as stdio_mod

    monkeypatch.setattr(
        model_switch, "_lemonade_models", lambda base_url: ["Gemma-4-E4B-it-GGUF"]
    )
    probed = []
    monkeypatch.setattr(
        model_switch,
        "probe_model_present",
        lambda base, model_id: probed.append(model_id) or False,
    )
    agent = _ModelSwitchAgent()
    previous_client = agent.chat.llm_client

    events = _events(_model_run(agent, "/model fireworks.deepseek-v4p1-flash"))

    assert probed == ["fireworks.deepseek-v4p1-flash"]
    assert len(events) == 1 and events[0]["type"] == "error"
    assert "Unknown Lemonade model" in events[0]["detail"]
    assert agent.chat.llm_client is previous_client


def test_missing_local_model_does_not_probe_for_a_key(monkeypatch):
    from gaia_reference import stdio as stdio_mod

    monkeypatch.setattr(
        model_switch, "_lemonade_models", lambda base_url: ["Gemma-4-E4B-it-GGUF"]
    )
    monkeypatch.setattr(
        model_switch,
        "probe_model_present",
        lambda base, model_id: pytest.fail("a local model has no key to replay"),
    )

    events = _events(_model_run(_ModelSwitchAgent(), "/model Qwen3-4B-GGUF"))

    assert events[0]["type"] == "error"


def test_model_switch_missing_credential_leaves_previous_model_running(monkeypatch):
    """FAIL LOUDLY: a bad/missing credential must not half-swap the session."""
    from gaia_reference import stdio as stdio_mod

    def _boom(**kwargs):
        raise ValueError(
            "ANTHROPIC_API_KEY not found in environment.\n\nRun `claude setup-token`..."
        )

    monkeypatch.setattr(model_switch, "create_client", _boom)
    agent = _ModelSwitchAgent()
    previous_client = agent.chat.llm_client

    out = _model_run(agent, "/model claude-sonnet-5")

    events = _events(out)
    assert len(events) == 1 and events[0]["type"] == "error"
    assert "ANTHROPIC_API_KEY" in events[0]["detail"]
    # Left on its previous WORKING model, not half-swapped.
    assert agent.chat.llm_client is previous_client
    assert agent.chat.config.use_claude is False
    assert agent._use_claude is False
    assert agent.model_id == "Gemma-4-E4B-it-GGUF"
    assert agent.rebuild_count == 0


def test_model_switch_lemonade_unreachable_is_actionable_and_leaves_model_running(
    monkeypatch, stub_lemonade
):
    from gaia_reference import stdio as stdio_mod

    def _unreachable(base_url):
        raise RuntimeError(
            f"Lemonade Server is not reachable at {base_url} (connection refused). "
            "GAIA starts it automatically — run `gaia daemon start`."
        )

    monkeypatch.setattr(model_switch, "_lemonade_models", _unreachable)
    agent = _ModelSwitchAgent()
    previous_client = agent.chat.llm_client

    out = _model_run(agent, "/model some-local-model")

    events = _events(out)
    assert len(events) == 1 and events[0]["type"] == "error"
    assert "13305" in events[0]["detail"]
    assert "gaia daemon start" in events[0]["detail"]
    assert agent.chat.llm_client is previous_client
    assert agent.rebuild_count == 0


_RESTARTED_URL = "http://localhost:50751/api/v1"


class _FollowingClient:
    """A live Lemonade client that has followed GAIA's server to a new port."""

    def __init__(self, url=_RESTARTED_URL, error=None):
        self.url, self.error = url, error

    def current_base_url(self):
        if self.error:
            raise self.error
        return self.url


def test_model_switch_after_a_lemonade_restart_uses_the_new_port(
    monkeypatch, stub_lemonade
):
    """The agent's config keeps the port it started on; every switch hit it."""
    from gaia_reference import stdio as stdio_mod

    listed, built = [], []
    monkeypatch.setattr(
        model_switch,
        "_lemonade_models",
        lambda base_url: listed.append(base_url) or _listed("amd.DeepSeek-V4.1-Flash"),
    )
    monkeypatch.setattr(
        model_switch, "create_client", lambda **kwargs: built.append(kwargs) or object()
    )
    agent = _ModelSwitchAgent()
    agent.chat.llm_client = _FollowingClient()

    out = _model_run(agent, "/model amd.DeepSeek-V4.1-Flash")

    assert [e["type"] for e in _events(out)] == ["status", "final"]
    assert listed == [_RESTARTED_URL]
    assert built[0]["base_url"] == _RESTARTED_URL


def test_model_list_after_a_lemonade_restart_reads_the_new_port(monkeypatch):
    from gaia_reference import stdio as stdio_mod

    listed = []
    monkeypatch.setattr(
        model_switch,
        "_lemonade_models",
        lambda base_url: listed.append(base_url) or ["Gemma-4-E4B-it-GGUF"],
    )
    agent = _ModelSwitchAgent()
    agent.chat.llm_client = _FollowingClient()

    _model_run(agent, "/model")

    assert listed == [_RESTARTED_URL]


def test_model_switch_when_lemonade_cannot_be_restarted_keeps_the_model(monkeypatch):
    from gaia_reference import stdio as stdio_mod

    from gaia.llm.lemonade_client import LemonadeClientError

    monkeypatch.setattr(
        model_switch, "_lemonade_models", lambda base_url: pytest.fail("not reached")
    )
    agent = _ModelSwitchAgent()
    previous_client = agent.chat.llm_client = _FollowingClient(
        error=LemonadeClientError(
            "Could not start GAIA's Lemonade Server: lemond exited; read lemond.log"
        )
    )

    out = _model_run(agent, "/model amd.DeepSeek-V4.1-Flash")

    events = _events(out)
    assert len(events) == 1 and events[0]["type"] == "error"
    assert "read lemond.log" in events[0]["detail"]
    assert agent.chat.llm_client is previous_client


def test_model_switch_survives_alongside_history_and_skills(monkeypatch, stub_lemonade):
    """The whole point: switching models must not disturb what makes the
    flagship agent stateful (see test_the_agent_survives_between_turns)."""
    from gaia_reference import stdio as stdio_mod

    monkeypatch.setattr(model_switch, "create_client", lambda **kwargs: object())
    agent = _ModelSwitchAgent()
    agent.conversation_history = [{"role": "user", "content": "hello"}]
    agent.loaded_skills["github-triage"] = object()

    _model_run(agent, "/model claude-sonnet-5")

    assert agent.conversation_history == [{"role": "user", "content": "hello"}]
    assert "github-triage" in agent.loaded_skills


def test_model_state_event_names_the_resolved_model_not_a_launch_flag(stub_lemonade):
    agent = _ModelSwitchAgent()

    banner = stdio._model_state_event(agent)

    assert banner["type"] == "status"
    assert banner["model_id"] == "Gemma-4-E4B-it-GGUF"
    assert banner["model_backend"] == "lemonade"
    assert banner["model_remote"] is False
    assert banner["lemonade_reachable"] is True
    assert banner["lemonade_version"] == "8.1.2"


def test_model_state_event_reports_the_running_agent_and_core_versions(
    stub_lemonade,
):
    import gaiapy

    from gaia.version import version as core_version

    banner = stdio._model_state_event(_ModelSwitchAgent())

    assert banner["agent_version"] == gaiapy.__version__
    assert banner["gaia_version"] == core_version


def _probed_url(monkeypatch, agent, running):
    """The URL ``_model_state_event`` hands its health probe."""
    probed = []
    monkeypatch.setattr(stdio, "running_embedded_lemonade_url", lambda: running)
    monkeypatch.setattr(
        stdio,
        "_lemonade_health",
        lambda base_url: probed.append(base_url) or {"lemonade_base_url": base_url},
    )
    event = stdio._model_state_event(agent)
    assert probed == [event["lemonade_base_url"]]
    return probed[0]


def test_status_after_a_lemonade_restart_reports_the_new_port(monkeypatch):
    """The TUI opens its provider picker on this URL; the started-with port
    made it say "Lemonade did not respond" while chat worked."""
    agent = _ModelSwitchAgent()
    agent.chat.llm_client = _FollowingClient()

    assert _probed_url(monkeypatch, agent, _RESTARTED_URL) == _RESTARTED_URL


def test_status_never_starts_a_stopped_lemonade(monkeypatch):
    agent = _ModelSwitchAgent()
    agent.chat.llm_client = _FollowingClient(error=AssertionError("started a server"))

    url = _probed_url(monkeypatch, agent, None)

    assert url == agent.chat.config.base_url


def test_status_reports_the_configured_url_when_following_fails(monkeypatch, caplog):
    from gaia.llm.lemonade_client import LemonadeClientError

    agent = _ModelSwitchAgent()
    agent.chat.llm_client = _FollowingClient(
        error=LemonadeClientError("Could not start GAIA's Lemonade Server: boom")
    )

    with caplog.at_level(logging.WARNING, logger=stdio.logger.name):
        url = _probed_url(monkeypatch, agent, _RESTARTED_URL)

    assert url == agent.chat.config.base_url
    assert "boom" in caplog.text


def test_a_bad_base_url_is_reported_as_such_not_as_a_dead_server(monkeypatch, caplog):
    """A malformed LEMONADE_BASE_URL read to the user as "Lemonade isn't
    running", so they restarted a server that was never the problem."""

    class _Unbuildable:
        def __init__(self, base_url=None, verbose=True):
            raise ValueError(f"invalid base_url {base_url!r}")

    monkeypatch.setattr(stdio, "LemonadeClient", _Unbuildable)

    with caplog.at_level(logging.WARNING, logger=stdio.logger.name):
        state = stdio._lemonade_health("http:/not-a-url")

    assert state["lemonade_reachable"] is False
    # Same payload shape as the reachable branch: a consumer reading the URL
    # must not silently lose the field.
    assert state["lemonade_base_url"] == "http:/not-a-url"
    assert "invalid base_url" in caplog.text


def test_a_health_failure_with_no_url_names_the_one_that_was_tried(monkeypatch):
    """Reporting ``None`` tells the user nothing about what was attempted."""

    class _Unbuildable:
        def __init__(self, base_url=None, verbose=True):
            raise ValueError("boom")

    monkeypatch.setattr(stdio, "LemonadeClient", _Unbuildable)
    monkeypatch.setenv("LEMONADE_BASE_URL", "http://10.0.0.7:9000/api/v1")

    state = stdio._lemonade_health(None)

    assert state["lemonade_base_url"] == "http://10.0.0.7:9000/api/v1"


class _Unbuildable:
    def __init__(self, base_url=None, verbose=True):
        raise ValueError("boom")


def test_a_health_failure_with_no_url_and_no_env_names_the_default(
    monkeypatch, tmp_path
):
    from gaia.llm.lemonade_client import DEFAULT_LEMONADE_URL

    monkeypatch.setattr(stdio, "LemonadeClient", _Unbuildable)
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))  # no GAIA server recorded

    state = stdio._lemonade_health(None)

    assert state["lemonade_base_url"] == DEFAULT_LEMONADE_URL


def test_a_health_failure_names_gaias_own_server_when_one_is_recorded(
    monkeypatch, tmp_path
):
    """The URL reported is the one the client would have used, not a guess."""
    import json

    (tmp_path / "lemonade").mkdir()
    (tmp_path / "lemonade" / "state.json").write_text(
        json.dumps({"pid": os.getpid(), "port": 51234, "api_key": "k"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(stdio, "LemonadeClient", _Unbuildable)
    monkeypatch.delenv("LEMONADE_BASE_URL", raising=False)
    monkeypatch.delenv("GAIA_LEMONADE_EMBEDDED", raising=False)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))

    state = stdio._lemonade_health(None)

    assert state["lemonade_base_url"] == "http://localhost:51234/api/v1"


def test_the_rollback_restores_an_absent_model_id(monkeypatch, stub_lemonade):
    """_apply_switch CREATES cfg.model_id; rollback must put back what was
    there, not None-because-nobody-looked."""
    from gaia_reference import stdio as stdio_mod

    monkeypatch.setattr(
        model_switch,
        "_lemonade_models",
        lambda base_url: _listed("Qwen3-4B-Instruct-2507-GGUF"),
    )
    monkeypatch.setattr(model_switch, "create_client", lambda **kwargs: object())
    agent = _ModelSwitchAgent()
    agent.config.model_id = "Gemma-4-E4B-it-GGUF"

    def _boom():
        raise RuntimeError("prompt composition bug")

    agent.rebuild_system_prompt = _boom

    _model_run(agent, "/model Qwen3-4B-Instruct-2507-GGUF")

    assert agent.config.model_id == "Gemma-4-E4B-it-GGUF"


# ---------------------------------------------------------------------------
# _lemonade_models: goes through LemonadeClient, filters to chat-capable
# ---------------------------------------------------------------------------


class _FakeLemonadeClient:
    """Stands in for gaia.llm.lemonade_client.LemonadeClient — the seam
    _lemonade_models and _lemonade_health go through instead of a real socket."""

    catalog = {"data": []}
    error = None

    def __init__(self, base_url=None, verbose=True):
        self.base_url = base_url or "http://127.0.0.1:13305/api/v1"

    def list_models(self, show_all=False):
        assert show_all is True, "labels/downloaded are only in the full catalog"
        if self.error is not None:
            raise self.error
        return self.catalog

    def health_check(self):
        return {"version": "8.1.2"}


@pytest.fixture
def stub_lemonade(monkeypatch):
    """Keep a unit test off the network.

    ``_model_state_event`` calls ``_lemonade_health`` unconditionally, so any
    test reaching it builds a real client and opens a socket to the stub
    config's hardcoded port — machine-dependent, a timeout per test in CI, and
    a hang if anything else is listening there.
    """
    _FakeLemonadeClient.error = None
    _FakeLemonadeClient.catalog = {"data": []}
    monkeypatch.setattr(stdio, "LemonadeClient", _FakeLemonadeClient)
    monkeypatch.setattr(model_switch, "LemonadeClient", _FakeLemonadeClient)
    return _FakeLemonadeClient


def test_lemonade_models_excludes_embedding_and_image_and_not_downloaded(monkeypatch):
    """Offering a non-chat model as a switch target reports success and
    breaks silently on the NEXT turn — far from the mistake. Must never
    happen."""
    from gaia_reference import stdio as stdio_mod

    fake = _FakeLemonadeClient
    fake.catalog = {
        "data": [
            {"id": "Gemma-4-E4B-it-GGUF", "downloaded": True, "labels": ["hot"]},
            {
                "id": "embeddinggemma-300m-GGUF",
                "downloaded": True,
                "labels": ["embeddings"],
            },
            {"id": "SDXL-Turbo", "downloaded": True, "labels": ["image"]},
            {"id": "Qwen3-4B-Instruct-2507-GGUF", "downloaded": False, "labels": []},
            {"id": "Phi-4-mini-instruct-GGUF", "downloaded": True, "labels": []},
        ]
    }
    fake.error = None
    monkeypatch.setattr(stdio_mod, "LemonadeClient", fake)
    monkeypatch.setattr(model_switch, "LemonadeClient", fake)

    models = stdio_mod._lemonade_models("http://127.0.0.1:13305/api/v1")

    assert list(models) == ["Gemma-4-E4B-it-GGUF", "Phi-4-mini-instruct-GGUF"]
    assert models["Phi-4-mini-instruct-GGUF"] is fake.catalog["data"][4]


def test_lemonade_models_unreachable_names_url_and_fix(monkeypatch):
    from gaia_reference import stdio as stdio_mod

    fake = _FakeLemonadeClient
    fake.error = model_switch.LemonadeClientError("connection refused")
    monkeypatch.setattr(stdio_mod, "LemonadeClient", fake)
    monkeypatch.setattr(model_switch, "LemonadeClient", fake)
    monkeypatch.setattr(
        "gaia.llm.lemonade_launcher.describe_start_hint",
        lambda *a, **k: StartHint(instruction="Run: lemond --port 13305"),
    )

    try:
        stdio_mod._lemonade_models("http://127.0.0.1:13305/api/v1")
        raise AssertionError("expected RuntimeError")
    except RuntimeError as exc:
        assert "13305" in str(exc)
        assert "gaia daemon start" in str(exc)
        assert "Run: lemond --port 13305" in str(exc)
        assert "lemonade-server serve" not in str(exc)
    finally:
        fake.error = None


@pytest.mark.parametrize(
    "provider,name", [("fireworks", "Fireworks AI"), ("amd", "AMD LLM Gateway")]
)
def test_cloud_model_switch_preserves_session_and_reports_remote(
    monkeypatch, stub_lemonade, provider, name
):
    model = f"{provider}.gemma-4-31b-it"
    stub_lemonade.catalog = {
        "data": [{"id": model, "recipe": "cloud", "downloaded": False}]
    }
    client = object()
    monkeypatch.setattr(model_switch, "create_client", lambda **kwargs: client)
    agent = _ModelSwitchAgent()
    history = [{"role": "user", "content": "remember this"}]
    agent.chat.history = history
    embedder = object()
    agent.embedder = embedder

    events = _events(_model_run(agent, f"/model {model}"))

    assert [event["type"] for event in events] == ["status", "final"]
    assert events[0]["model_backend"] == provider
    assert events[0]["model_remote"] is True
    answer = events[1]["answer"]
    assert name in answer
    # One line (#5080): the model once, without its routing prefix, the
    # provider, and what is sent there — never the internal "via Lemonade".
    assert answer.startswith("Switched to **gemma-4-31b-it** on ")
    assert "(cloud)" in answer
    assert "anything read from files or memory, are sent there" in answer
    assert "via Lemonade" not in answer
    assert model not in answer
    assert "\n" not in answer
    assert agent.chat.history is history
    assert agent.embedder is embedder
    assert agent.chat.llm_client is client
    assert agent._use_claude is False


@pytest.fixture
def lemonade_http(monkeypatch):
    """The real Lemonade client, with only its HTTP call stubbed.

    Returns the list of ``/models`` URLs requested. The process-wide cloud
    catalog that ``list_models`` rebuilds is restored afterwards.
    """
    from gaia.llm import lemonade_client

    model = "custom.gemma-4-31b-it"
    catalog = {
        "data": [
            {"id": "Gemma-4-E4B-it-GGUF", "downloaded": True, "labels": []},
            {
                "id": model,
                "recipe": "cloud",
                "cloud_provider": "fireworks",
                "downloaded": False,
            },
        ]
    }
    fetched = []

    def _send_request(self, method, url, data=None, timeout=None):
        assert method == "get" and "/models" in url, f"unexpected {method} {url}"
        fetched.append(url)
        return catalog

    monkeypatch.setattr(lemonade_client, "_CLOUD_MODELS", {})
    monkeypatch.setattr(lemonade_client, "_CLOUD_PROVIDERS", frozenset())
    monkeypatch.setattr(lemonade_client.LemonadeClient, "_send_request", _send_request)
    monkeypatch.setattr(stdio, "_lemonade_health", lambda url: {})
    monkeypatch.setattr(stdio, "running_embedded_lemonade_url", lambda: None)
    return fetched


def test_switch_reads_the_catalog_once_and_names_a_discovered_provider(lemonade_http):
    """``custom.gemma-4-31b-it`` is a Fireworks model only the catalog says is
    one: its id prefix is not a provider GAIA knows.

    The switch lists the catalog to validate the id, then builds a new client
    that the switch message (and the system prompt rebuilt with it) ask which
    provider serves the model. That client must answer from the catalog
    already read, not fetch it again, and not call the model local.
    """
    agent = _ModelSwitchAgent()

    events = _events(_model_run(agent, "/model custom.gemma-4-31b-it"))

    assert len(lemonade_http) == 1, lemonade_http
    assert agent.chat.llm_client.cloud_model_provider() == "fireworks"
    answer = events[-1]["answer"]
    assert "Fireworks AI (cloud)" in answer
    assert "not sending this conversation to any cloud provider" not in answer


def test_model_status_tracks_cloud_and_local_switches(lemonade_http):
    """The wire status and switch notice agree through repeated switches."""
    agent = _ModelSwitchAgent()
    for model, backend, remote in [
        ("custom.gemma-4-31b-it", "fireworks", True),
        ("Gemma-4-E4B-it-GGUF", "lemonade", False),
        ("custom.gemma-4-31b-it", "fireworks", True),
    ]:
        events = _events(_model_run(agent, f"/model {model}"))
        status = next(event for event in events if "model_id" in event)
        assert status["model_id"] == model
        assert status["model_backend"] == backend
        assert status["model_remote"] is remote
        assert ("(cloud)" in events[-1]["answer"]) is remote
    assert len(lemonade_http) == 3


@pytest.mark.parametrize(
    "model, metadata, backend, remote",
    [
        (
            "custom.gemma",
            {"recipe": "cloud", "cloud_provider": "fireworks"},
            "fireworks",
            True,
        ),
        ("custom.gemma", {"recipe": "cloud", "cloud_provider": "amd"}, "amd", True),
        ("custom.gemma", {"recipe": "llamacpp", "downloaded": True}, "lemonade", False),
        ("Gemma-4-E4B-it-GGUF", {"downloaded": True}, "lemonade", False),
        ("fireworks.gemma", {}, "fireworks", True),
        ("amd.gemma", {}, "amd", True),
    ],
)
def test_model_status_uses_live_catalog(
    model, metadata, backend, remote, lemonade_http
):
    from gaia.llm.providers.lemonade import LemonadeProvider

    agent = _ModelSwitchAgent()
    agent.chat.config.model = model
    agent.chat.llm_client = LemonadeProvider(
        model=model, model_metadata=[{"id": model, **metadata}]
    )
    event = stdio._model_state_event(agent)
    assert event["model_backend"] == backend
    assert event["model_remote"] is remote
    assert lemonade_http == []


def test_a_client_that_cannot_classify_still_completes_the_switch(
    monkeypatch, stub_lemonade
):
    """A client that knows nothing of the catalog must not break ``/model``.

    Asserts only that the switch completes: what it says about where the
    conversation goes is whatever the client answers, and a client that
    can't classify has no right answer to pin.
    """
    model = "custom.gemma-4-31b-it"
    stub_lemonade.catalog = {
        "data": [
            {
                "id": model,
                "recipe": "cloud",
                "cloud_provider": "fireworks",
                "downloaded": False,
            }
        ]
    }

    class _UnclassifyingClient:
        def cloud_model_provider(self, model_id):
            return None

    monkeypatch.setattr(
        model_switch, "create_client", lambda **kwargs: _UnclassifyingClient()
    )

    answer = _events(_model_run(_ModelSwitchAgent(), f"/model {model}"))[-1]["answer"]

    assert "Switched to" in answer


def test_model_list_groups_discovered_cloud_without_downloads(stub_lemonade):
    stub_lemonade.catalog = {
        "data": [
            {"id": "Gemma-4-E4B-it-GGUF", "downloaded": True},
            {"id": "fireworks.gemma-4-31b-it", "downloaded": False},
            {"id": "amd.gemma", "downloaded": False},
            {"id": "fireworks.embedding", "labels": ["embeddings"]},
            {"id": "other.gemma", "recipe": "cloud", "cloud_provider": "other"},
        ]
    }
    answer = _events(_model_run(_ModelSwitchAgent(), "/model"))[0]["answer"]
    assert answer.index("On this machine") < answer.index("Gemma-4-E4B-it-GGUF")
    assert answer.index("Fireworks AI") < answer.index("fireworks.gemma-4-31b-it")
    assert answer.index("AMD LLM Gateway") < answer.index("amd.gemma")
    assert "fireworks.embedding" not in answer
    assert "other.gemma" not in answer


def test_model_list_marks_the_default_and_never_says_via_lemonade(
    monkeypatch, stub_lemonade
):
    """#5081: the list shows provider, model and which one is the default."""
    stub_lemonade.catalog = {
        "data": [
            {"id": "Gemma-4-E4B-it-GGUF", "downloaded": True},
            {"id": "amd.DeepSeek-V4.1-Flash", "downloaded": False},
        ]
    }
    monkeypatch.setattr(
        stdio, "resolve_default_chat_model", lambda: "amd.DeepSeek-V4.1-Flash"
    )
    answer = _events(_model_run(_ModelSwitchAgent(), "/model"))[0]["answer"]
    assert "- `amd.DeepSeek-V4.1-Flash` (default)" in answer
    assert "`Gemma-4-E4B-it-GGUF` (default)" not in answer
    assert answer.count("(default)") == 1
    assert "via Lemonade" not in answer
    assert "AMD LLM Gateway (cloud)" in answer


def test_model_list_names_the_command_that_connects_a_missing_provider(
    stub_lemonade,
):
    stub_lemonade.catalog = {
        "data": [{"id": "Gemma-4-E4B-it-GGUF", "downloaded": True}]
    }
    answer = _events(_model_run(_ModelSwitchAgent(), "/model"))[0]["answer"]
    assert answer.count("run `/provider` to connect it") == 2


def test_undiscovered_cloud_model_is_refused_without_changing_session(
    monkeypatch, stub_lemonade
):
    monkeypatch.setattr(
        model_switch, "probe_model_present", lambda base, model_id: False
    )
    agent = _ModelSwitchAgent()
    previous = agent.chat.llm_client
    events = _events(_model_run(agent, "/model fireworks.not-discovered"))
    assert [event["type"] for event in events] == ["error"]
    assert agent.chat.llm_client is previous


# ---------------------------------------------------------------------------
# Atomic apply: a switch is all-or-nothing, including rebuild_system_prompt
# ---------------------------------------------------------------------------


def test_model_switch_rolls_back_when_rebuild_system_prompt_fails(monkeypatch):
    """The original implementation mutated agent/chat and THEN called
    rebuild_system_prompt() — a failure there escaped as a raw exception
    with the client already swapped. Caught in review; this pins the fix."""
    from gaia_reference import stdio as stdio_mod

    monkeypatch.setattr(model_switch, "create_client", lambda **kwargs: object())
    agent = _ModelSwitchAgent()
    previous_client = agent.chat.llm_client

    def _boom():
        raise RuntimeError("prompt composition bug")

    agent.rebuild_system_prompt = _boom
    assert agent.chat.config.claude_model != "claude-opus-5", "precondition"

    out = _model_run(agent, "/model claude-opus-5")

    events = _events(out)
    assert len(events) == 1 and events[0]["type"] == "error"
    assert "rolled back" in events[0]["detail"]
    # Fully back to the previous WORKING state, not half-swapped — in
    # particular claude_model must NOT have latched onto the failed target.
    assert agent.chat.llm_client is previous_client
    assert agent.chat.config.use_claude is False
    assert agent.chat.config.claude_model != "claude-opus-5"
    assert agent._use_claude is False
    assert agent.model_id == "Gemma-4-E4B-it-GGUF"
    assert agent.config.use_claude is False


class TestAMultiLineQuestionArrivesWhole:
    """stdin is read a line at a time, so a raw multi-line query is not one query.

    Pasting five commit messages and asking for a changelog sent five separate
    questions. The agent answered the first — "that's the only commit you sent"
    — and the other four lines were never part of the question at all. Every
    multi-line paste, every Alt+Enter composition, hit this.
    """

    def test_a_wrapped_query_keeps_its_newlines(self):
        from gaia_reference.stdio import QUERY_KEY, parse_query

        question = "line one\nline two\nline three"
        wire = json.dumps({QUERY_KEY: question})

        assert "\n" not in wire, "the wire form must be a single line"
        assert parse_query(wire) == question

    def test_a_bare_line_is_still_a_query(self):
        """An older host sends the question verbatim; that must keep working."""
        from gaia_reference.stdio import parse_query

        assert parse_query("what is 17 times 23?") == "what is 17 times 23?"

    @pytest.mark.parametrize(
        "line",
        [
            '{"not_a_query": "x"}',
            '{"gaia_query": 42}',
            "{ this is not json",
            '{"role": "user", "content": "explain this JSON to me"}',
        ],
    )
    def test_a_question_that_looks_like_json_stays_a_question(self, line):
        from gaia_reference.stdio import parse_query

        assert parse_query(line) == line

    def test_control_messages_are_still_routed_away_from_queries(self):
        from gaia_reference.stdio import CONTROL_KEY, parse_control, parse_query

        control = json.dumps({CONTROL_KEY: "full_access", "enabled": True})
        assert parse_control(control) is not None
        # And a query is never mistaken for control.
        assert parse_control(json.dumps({"gaia_query": "hello"})) is None
        assert parse_query(json.dumps({"gaia_query": "hello"})) == "hello"


# ---------------------------------------------------------------------------
# The stdin pump
# ---------------------------------------------------------------------------
#
# It is the process's only exit signal and the only thing that can answer a
# confirmation while a turn is running, and it had no tests at all.


def _pump(monkeypatch, text):
    """Drive _pump_stdin over *text* and return (queued items, state)."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    queries = queue.Queue()
    state = stdio.PermissionState()
    stdio._pump_stdin(queries, state)
    drained = []
    while True:
        try:
            drained.append(queries.get_nowait())
        except queue.Empty:
            break
    return drained, state


def test_the_pump_routes_control_away_from_queries(monkeypatch):
    lines = [
        "",
        "   ",
        json.dumps({stdio.CONTROL_KEY: stdio.CONTROL_FULL_ACCESS, "enabled": True}),
        "what is 2+2?",
        json.dumps({stdio.QUERY_KEY: "line one\nline two"}),
    ]

    drained, state = _pump(monkeypatch, "\n".join(lines) + "\n")

    assert state.full_access is True, "the control line never reached apply_control"
    assert drained == ["what is 2+2?", "line one\nline two", None]


def test_the_pump_ends_with_the_sentinel_on_eof(monkeypatch):
    """The sentinel is what breaks main's run loop; without it the process
    waits on a queue nothing will ever fill again."""
    drained, _ = _pump(monkeypatch, "hello\n")

    assert drained[-1] is None


def test_a_control_line_that_explodes_does_not_take_the_pump_down(monkeypatch):
    """Losing this thread means every later confirmation hangs with nothing
    able to answer it — so the swallow here is deliberate, not an oversight."""

    def _boom(_message, _state):
        raise RuntimeError("control handler bug")

    monkeypatch.setattr(stdio, "apply_control", _boom)
    lines = [
        json.dumps({stdio.CONTROL_KEY: stdio.CONTROL_FULL_ACCESS, "enabled": True}),
        "still here?",
    ]

    drained, _ = _pump(monkeypatch, "\n".join(lines) + "\n")

    assert drained == ["still here?", None]


def test_the_sentinel_survives_a_cancel_that_raises(monkeypatch):
    """The cancel runs ahead of the sentinel, so a cancel that raises used to
    skip it — recreating the immortal process the cancel exists to prevent."""

    class _ExplodingState(stdio.PermissionState):
        def cancel_active(self):
            raise RuntimeError("a handler with no cancelled flag")

    monkeypatch.setattr(sys, "stdin", io.StringIO("hello\n"))
    queries = queue.Queue()

    with pytest.raises(RuntimeError):
        stdio._pump_stdin(queries, _ExplodingState())

    assert queries.get_nowait() == "hello"
    assert queries.get_nowait() is None, "the only exit signal was skipped"


def test_the_pump_queues_the_sentinel_even_when_stdin_itself_raises(monkeypatch):
    """A decode error out of the iteration used to skip the sentinel entirely."""

    class _ExplodingStdin:
        def __iter__(self):
            return self

        def __next__(self):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(sys, "stdin", _ExplodingStdin())
    queries = queue.Queue()

    with pytest.raises(UnicodeDecodeError):
        stdio._pump_stdin(queries, stdio.PermissionState())

    assert queries.get_nowait() is None


# ---------------------------------------------------------------------------
# The argv contract
# ---------------------------------------------------------------------------
#
# tui/internal/client/factory.go pins these spellings as literal Go string
# constants and the catalog appends --dev. A rename passes every other
# Python test here and fails at spawn as a generic "exited (code 2)".

#: tests/ -> python/ -> gaia/ -> agents/ -> hub/ -> repo root
_TUI = Path(__file__).resolve().parents[5] / "tui" / "internal"


def _go_flags_passed_to_the_flagship() -> dict:
    """Every argv flag the Go TUI can hand the flagship, keyed by source file."""
    factory = (_TUI / "client" / "factory.go").read_text(encoding="utf-8")
    subprocess_go = (_TUI / "client" / "subprocess.go").read_text(encoding="utf-8")
    catalog = (_TUI / "catalog" / "catalog.go").read_text(encoding="utf-8")
    appended = r'append\([^\n]*?"(--[\w-]+)"'
    return {
        "factory.go consts": re.findall(
            r'^const \w+Flag = "(--[\w-]+)"', factory, re.MULTILINE
        ),
        "factory.go appends": re.findall(appended, factory),
        "subprocess.go appends": re.findall(appended, subprocess_go),
        "catalog.go args": [
            flag
            for group in re.findall(
                r"(?:BinaryArgs|DevArgs):\s*\[\]string\{([^}]*)\}", catalog
            )
            for flag in re.findall(r'"(--[\w-]+)"', group)
        ],
    }


def test_the_parser_declares_shared_flags_the_go_side_passes():
    by_source = _go_flags_passed_to_the_flagship()
    empty = [source for source, flags in by_source.items() if not flags]
    assert not empty, f"no flags found in {empty}; the Go source moved"

    # The factory sends each native-only flag only when the matching mode
    # is active and the child advertised it. Check both ends of that contract.
    factory = (_TUI / "client" / "factory.go").read_text(encoding="utf-8")
    native = _TUI.parents[1] / "cpp" / "agents" / "gaiacpp" / "main.cpp"
    native_source = native.read_text(encoding="utf-8")
    for flag, mode in (
        ("--stdio-questions", "opts.Interactive"),
        ("--stdio-one-shot", "opts.OneShot && !opts.Interactive"),
    ):
        assert re.search(
            re.escape(f'if {mode} && known["{flag}"] {{')
            + r"\s+"
            + re.escape(f'args = append(args, "{flag}")'),
            factory,
        ), flag
        assert f'a == "{flag}"' in native_source
        assert f'"  {flag} ' in native_source
        by_source["factory.go appends"].remove(flag)

    parser = stdio.build_parser()
    declared = {opt for action in parser._actions for opt in action.option_strings}
    unknown = {
        source: sorted(set(flags) - declared)
        for source, flags in by_source.items()
        if set(flags) - declared
    }
    assert (
        not unknown
    ), f"the Go TUI passes flags gaia_reference.stdio rejects: {unknown}"


def test_the_parser_accepts_the_spellings_the_go_side_pins():
    args = stdio.build_parser().parse_args(
        [
            "--use-claude",
            "--claude-model",
            "claude-opus-5",
            "--full-access",
            "--json-events",
            "--dev",
        ]
    )

    assert args.use_claude is True
    assert args.claude_model == "claude-opus-5"
    assert args.full_access is True
    assert args.json_events is True
    assert args.dev is True


def test_the_retired_flag_fails_naming_the_new_one(capsys):
    """One name: the old spelling must not quietly keep working."""
    with pytest.raises(SystemExit) as exc:
        stdio.build_parser().parse_args(["--" + "bypass-permissions"])

    assert exc.value.code == 2
    assert "renamed to --full-access" in capsys.readouterr().err


def test_the_retired_control_verb_turns_full_access_off(configure_logging):
    """An older host's toggle is trusted in neither direction; OFF runs nothing."""
    wire = io.StringIO()
    path = configure_logging(wire, dev=False)
    state = stdio.PermissionState(full_access=True)

    stdio.apply_control(
        {stdio.CONTROL_KEY: stdio._RETIRED_CONTROL_VERB, "enabled": True}, state
    )

    assert state.full_access is False
    assert "renamed" in _log_text(path)


def test_the_parser_defaults_to_local_and_prompting():
    args = stdio.build_parser().parse_args([])

    assert args.use_claude is False
    assert args.full_access is False, "permissions must never default off"
    assert args.claude_model is None
    assert args.model is None


# ---------------------------------------------------------------------------
# main: the run loop's own failure handling
# ---------------------------------------------------------------------------


class _ExitCalled(Exception):
    """os._exit never returns; a stub that does lets main run past its exit."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _no_return_exit(monkeypatch):
    monkeypatch.setattr(
        os, "_exit", lambda code: (_ for _ in ()).throw(_ExitCalled(code))
    )


class _DeadAfter:
    """A pipe that dies partway through, the way a parent exiting does."""

    def __init__(self, alive_writes):
        self.remaining = alive_writes
        self.written = []

    def write(self, text):
        if self.remaining <= 0:
            raise BrokenPipeError(32, "The pipe is being closed")
        self.remaining -= 1
        self.written.append(text)
        return len(text)

    def flush(self):
        if self.remaining <= 0:
            raise BrokenPipeError(32, "The pipe is being closed")


def test_main_exits_cleanly_when_the_parent_closes_the_pipe(monkeypatch):
    """A broken pipe IS the parent leaving, so there is nobody to report to.

    The recovery path called ``_write`` again on the same dead pipe, raised a
    second time, and escaped ``main`` — so the process died by traceback
    instead of through its clean exit.
    """
    import gaia_reference.agent as agent_mod

    class _Agent:
        def __init__(self, config=None):
            self.console = None

        def process_query(self, query):
            return {"answer": "hi"}

    monkeypatch.setattr(agent_mod, "GaiaAgent", _Agent)
    monkeypatch.setattr(agent_mod, "GaiaAgentConfig", lambda **kwargs: None)
    monkeypatch.setattr(stdio, "_configure_logging", lambda out, dev=False: None)
    monkeypatch.setattr(stdio, "_model_state_event", lambda agent: {"type": "status"})
    monkeypatch.setattr(sys, "stdin", io.StringIO("hello\n"))
    # The model banner goes out, then the parent exits mid-turn.
    monkeypatch.setattr(sys, "stdout", _DeadAfter(2))
    _no_return_exit(monkeypatch)

    with pytest.raises(_ExitCalled) as exit_call:
        stdio.main([])

    assert exit_call.value.code == 0, "main must reach its clean exit"


def test_main_exits_cleanly_when_the_parent_leaves_during_model_load(monkeypatch):
    """Model load is the LONGEST window the parent has to leave in.

    Quitting the TUI while the model loads killed the pipe before the banner —
    which is written before the run loop, so neither the loop's guard nor the
    exit flush ever ran and the exception escaped ``main``.
    """
    import gaia_reference.agent as agent_mod

    class _Agent:
        def __init__(self, config=None):
            self.console = None

    monkeypatch.setattr(agent_mod, "GaiaAgent", _Agent)
    monkeypatch.setattr(agent_mod, "GaiaAgentConfig", lambda **kwargs: None)
    monkeypatch.setattr(stdio, "_configure_logging", lambda out, dev=False: None)
    monkeypatch.setattr(stdio, "_model_state_event", lambda agent: {"type": "status"})
    monkeypatch.setattr(sys, "stdin", io.StringIO("hello\n"))
    monkeypatch.setattr(sys, "stdout", _DeadAfter(0))  # dead before the banner
    _no_return_exit(monkeypatch)

    with pytest.raises(_ExitCalled) as exit_call:
        stdio.main([])

    assert exit_call.value.code == 0, "the banner write escaped main"


def test_a_failed_startup_reports_nothing_to_a_dead_parent(monkeypatch):
    """The other pre-loop write: the agent failed to build AND the wire is gone.

    It must still return its exit code rather than raise the write failure over
    the construction failure that is the real news.
    """
    import gaia_reference.agent as agent_mod

    def _boom(**kwargs):
        raise RuntimeError("model file is corrupt")

    monkeypatch.setattr(agent_mod, "GaiaAgent", _boom)
    monkeypatch.setattr(agent_mod, "GaiaAgentConfig", lambda **kwargs: None)
    monkeypatch.setattr(stdio, "_configure_logging", lambda out, dev=False: None)
    monkeypatch.setattr(sys, "stdout", _DeadAfter(0))

    assert stdio.main([]) == 1


def test_the_exit_path_survives_a_dead_stderr(monkeypatch):
    """The TUI pipes stderr too, so it dies with stdout."""
    _no_return_exit(monkeypatch)
    monkeypatch.setattr(sys, "stderr", _DeadAfter(0))

    with pytest.raises(_ExitCalled) as exit_call:
        stdio._exit_cleanly(_DeadAfter(0))

    assert exit_call.value.code == 0


def _memory_agent_class(extract):
    """A stdio-shaped agent whose turns queue a real background extraction.

    *extract* stands in for the extraction LLM call.
    """
    import time

    from gaia.agents.base.memory import MemoryMixin, _ExtractionJob

    class _Agent(MemoryMixin):
        def __init__(self, config=None):
            self.console = None

        def process_query(self, query):
            self._schedule_memory_extraction(
                _ExtractionJob(
                    user_input=query,
                    assistant_response="Noted.",
                    context="global",
                    queued_at=time.monotonic(),
                )
            )
            return {"answer": "Noted."}

        def _hybrid_search(self, *args, **kwargs):
            return []

        def _extract_via_llm(self, user_input, *args, **kwargs):
            extract(user_input)
            return []

    return _Agent


def _run_main_until_exit(monkeypatch, agent_cls, stdin_text):
    import gaia_reference.agent as agent_mod

    monkeypatch.setattr(agent_mod, "GaiaAgent", agent_cls)
    monkeypatch.setattr(agent_mod, "GaiaAgentConfig", lambda **kwargs: None)
    monkeypatch.setattr(stdio, "_configure_logging", lambda out, dev=False: None)
    monkeypatch.setattr(stdio, "_model_state_event", lambda agent: {"type": "status"})
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    _no_return_exit(monkeypatch)
    with pytest.raises(_ExitCalled) as exit_call:
        stdio.main([])
    return exit_call.value.code


def test_stdin_close_saves_the_last_turns_memories_before_exiting(monkeypatch):
    """Quitting the TUI right after an answer must not drop that turn's facts.

    The exit is ``os._exit``, which kills the extraction thread mid-call, so
    the run loop has to wait for it first.
    """
    import time

    extracted = []

    def _slow_llm(user_input):
        time.sleep(0.5)  # still running when stdin closes
        extracted.append(user_input)

    code = _run_main_until_exit(
        monkeypatch, _memory_agent_class(_slow_llm), "I deploy on Fridays\n"
    )

    assert code == 0
    assert extracted == ["I deploy on Fridays"], "exit ran before extraction did"


def test_a_drain_that_runs_out_says_how_many_jobs_it_dropped(monkeypatch, caplog):
    """The budget keeps quit bounded, and running out of it is never silent."""
    import logging
    import threading

    from gaia.agents.base import memory

    release = threading.Event()
    monkeypatch.setattr(memory, "EXTRACTION_EXIT_WAIT_S", 0.3)

    with caplog.at_level(logging.WARNING, logger="gaia.agents.base.memory"):
        code = _run_main_until_exit(
            monkeypatch,
            _memory_agent_class(lambda _q: release.wait(30)),
            "first fact here\nsecond fact here\n",
        )
    release.set()

    assert code == 0
    assert "2 memory extraction job(s) still pending" in caplog.text
    assert "not stored" in caplog.text


def test_main_reports_a_crashed_turn_and_keeps_going(monkeypatch):
    """The other half of the same handler: a live wire still gets the error."""
    import gaia_reference.agent as agent_mod

    class _Agent:
        def __init__(self, config=None):
            self.console = None

        def process_query(self, query):
            return {"answer": "hi"}

    def _boom(*args, **kwargs):
        raise RuntimeError("dispatch bug")

    monkeypatch.setattr(agent_mod, "GaiaAgent", _Agent)
    monkeypatch.setattr(agent_mod, "GaiaAgentConfig", lambda **kwargs: None)
    monkeypatch.setattr(stdio, "_configure_logging", lambda out, dev=False: None)
    monkeypatch.setattr(stdio, "_model_state_event", lambda agent: {"type": "status"})
    monkeypatch.setattr(stdio, "dispatch_query", _boom)
    monkeypatch.setattr(sys, "stdin", io.StringIO("hello\n"))
    wire = io.StringIO()
    monkeypatch.setattr(sys, "stdout", wire)
    _no_return_exit(monkeypatch)

    with pytest.raises(_ExitCalled):
        stdio.main([])

    events = [json.loads(line) for line in _lines(wire)]
    assert events[-1]["type"] == "error"
    assert "dispatch bug" in events[-1]["detail"]


def test_native_tool_evidence_survives_final_event_worker_race_and_restart(tmp_path):
    """The final SSE event arrives before process_query returns its raw trace."""
    import time

    from gaia.agents.base.history import SessionHistory

    trace = [
        {"role": "user", "content": "read the file"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "read-1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "read-1",
            "name": "read_file",
            "content": "private fact: violet-otter-92",
        },
        {"role": "assistant", "content": "Read it."},
    ]

    class NativeAgent(_HistoryAgent):
        def process_query(self, query):
            self.console.event_queue.put(
                {"type": "final_answer", "content": "Read it."}
            )
            time.sleep(0.03)
            return {"result": "Read it.", "model_messages": trace}

    path = tmp_path / "session.sqlite3"
    agent = NativeAgent()
    agent.conversation_history = SessionHistory(path)
    _run(agent, "read the file")
    assert list(agent.conversation_history) == trace
    agent.conversation_history.close()
    restarted = _HistoryAgent()
    restarted.conversation_history = SessionHistory(path)
    restarted.conversation_history.prepare(restarted, "What was the private fact?")
    assert list(restarted.conversation_history) == trace
    restarted.conversation_history.clear()
    restarted.conversation_history.prepare(restarted, "What was it?")
    assert restarted.conversation_history == []
    restarted.conversation_history.close()
    reopened = SessionHistory(path)
    reopened.prepare(restarted, "What was it?")
    assert reopened == []
    reopened.close()


def test_context_eviction_does_not_delete_tui_archive(tmp_path, monkeypatch):
    from gaia.agents.base import history

    agent = _HistoryAgent()
    agent.conversation_history = history.SessionHistory(tmp_path / "session.db")
    monkeypatch.setattr(history, "history_budget", lambda *args: 100)
    monkeypatch.setattr(history, "count_tokens", lambda *args: 10)
    for i in range(12):
        stdio._record_turn(agent, f"q{i}", f"a{i}")
    assert agent.conversation_history[0]["content"] == f"{HIDDEN_TURNS_NOTE}\n\nq6"
    monkeypatch.setattr(history, "history_budget", lambda *args: 1000)
    agent.conversation_history.prepare(agent, "all evidence")
    assert len(agent.conversation_history) == 24
    assert agent.conversation_history[0]["content"] == "q0"
    agent.conversation_history.close()


def test_a_history_cut_shows_one_transcript_notice(tmp_path, monkeypatch):
    from gaia.agents.base import history

    agent = _HistoryAgent()
    agent.conversation_history = history.SessionHistory(tmp_path / "session.db")
    monkeypatch.setattr(history, "history_budget", lambda *args: 100)
    monkeypatch.setattr(history, "count_tokens", lambda *args: 10)
    notices = []
    for i in range(13):
        out = _run(agent, f"q{i}")
        notices += [e for e in map(json.loads, _lines(out)) if e.get("history_cut")]
    assert len(notices) == 1
    assert notices[0]["history_cut"] == {"turns": 6, "tokens": 60}
    assert notices[0]["message"].startswith("Older messages are now out")
    agent.conversation_history.close()


def test_a_smaller_model_that_hides_turns_shows_a_notice(tmp_path, monkeypatch):
    from gaia.agents.base import history

    agent = _HistoryAgent()
    agent.conversation_history = history.SessionHistory(tmp_path / "session.db")
    budget = {"value": 1000}
    monkeypatch.setattr(history, "history_budget", lambda *args: budget["value"])
    monkeypatch.setattr(history, "count_tokens", lambda *args: 10)
    for i in range(10):
        _run(agent, f"q{i}")
    budget["value"] = 60
    out = _run(agent, "after the switch")
    notices = [e for e in map(json.loads, _lines(out)) if e.get("history_cut")]
    assert [n["history_cut"] for n in notices] == [{"turns": 4, "tokens": 40}]
    agent.conversation_history.close()


def _context_reports(out):
    return [e for e in map(json.loads, _lines(out)) if e.get("type") == "context_usage"]


def test_a_turn_reports_how_full_the_context_is(tmp_path):
    from gaia.agents.base import history

    agent = _HistoryAgent()
    agent.system_prompt = "You are GAIA."
    agent.conversation_history = history.SessionHistory(tmp_path / "session.db")
    events = [json.loads(line) for line in _lines(_run(agent, "read the report"))]
    reports = [e for e in events if e.get("type") == "context_usage"]
    assert len(reports) == 1
    # Sent before the terminal event, so the reader is still listening.
    assert events.index(reports[0]) < len(events) - 1
    report = reports[0]
    assert report["window"] > 0
    assert report["system"] > 0
    # The turn just recorded is in the next message's view.
    assert report["turns_in_view"] == 1 and report["history"] > 0
    assert report["history_budget"] <= report["window"] // 2
    assert report["at_risk"] == []
    agent.conversation_history.close()


def test_document_results_are_counted_apart_from_the_conversation(tmp_path):
    from gaia.agents.base import history

    agent = _HistoryAgent()
    agent.conversation_history = history.SessionHistory(tmp_path / "session.db")
    agent.conversation_history.record(
        [
            {"role": "user", "content": "read big.txt"},
            {"role": "assistant", "content": "", "tool_calls": []},
            {"role": "tool", "name": "read_file", "content": "word " * 2000},
            {"role": "assistant", "content": "done"},
        ]
    )
    out = io.StringIO()
    stdio._write_context(agent, out)
    (report,) = _context_reports(out)
    assert report["documents"] > report["history"]
    agent.conversation_history.close()


def test_the_context_report_warns_before_turns_drop(tmp_path, monkeypatch):
    from gaia.agents.base import history

    agent = _HistoryAgent()
    agent.conversation_history = history.SessionHistory(tmp_path / "session.db")
    monkeypatch.setattr(history, "history_budget", lambda *args: 100)
    monkeypatch.setattr(history, "count_tokens", lambda *args: 10)
    at_risk = []
    for i in range(8):
        (report,) = _context_reports(_run(agent, f"q{i}"))
        at_risk.append(report["at_risk"])
    # Each turn costs 10 of 100. Under three quarters of the budget nothing is
    # at risk; at it, the oldest turns are named before overflow drops them.
    assert at_risk[:7] == [[]] * 7
    assert at_risk[7][0] == "q0"
    agent.conversation_history.close()


def test_persistence_failure_emits_one_error_and_no_premature_final(monkeypatch):
    agent = _HistoryAgent()
    agent._script = [{"type": "final_answer", "content": "done"}]

    def fail(*args, **kwargs):
        raise OSError("transcript disk is full")

    monkeypatch.setattr(stdio, "_record_turn", fail)
    events = [json.loads(line) for line in _lines(_run(agent, "work"))]
    terminal = [e for e in events if e["type"] in stdio.TERMINAL_TYPES]
    assert len(terminal) == 1
    assert terminal[0]["type"] == "error"
    assert "disk is full" in terminal[0]["detail"]


def test_error_turn_retains_completed_tool_evidence():
    class PartialAgent(_HistoryAgent):
        def process_query(self, query):
            self.console.event_queue.put(
                {"type": "agent_error", "content": "later step failed"}
            )
            return {
                "model_messages": [
                    {"role": "user", "content": query},
                    {
                        "role": "user",
                        "content": "[Recorded tool result] file was written",
                    },
                    {"role": "assistant", "content": "Stopped: later step failed"},
                ]
            }

    agent = PartialAgent()
    events = [json.loads(line) for line in _lines(_run(agent, "write then verify"))]
    assert sum(e["type"] in stdio.TERMINAL_TYPES for e in events) == 1
    assert "file was written" in agent.conversation_history[1]["content"]


def test_clear_conversation_resets_only_history(monkeypatch):
    agent = _FakeAgent()
    agent.conversation_history = []
    agent.model_id = "chosen-model"
    agent.loaded_skills = {"coding": "loaded"}
    agent._web_calls = [("fetch_page", {"url": "https://old.example"}, "page")]
    state = stdio.PermissionState(full_access=True)
    seen = []

    def turn(agent, query, out, **kwargs):
        seen.append(list(agent.conversation_history))
        stdio._record_turn(agent, query, "answer")
        stdio._write({"type": "final", "answer": "answer"}, out)

    monkeypatch.setattr(stdio, "run_turn", turn)
    wire = io.StringIO()
    stdio.dispatch_query(agent, "first", wire, state=state)
    stdio.dispatch_query(agent, "\x00gaia:clear_conversation\x00", wire, state=state)
    stdio.dispatch_query(agent, "second", wire, state=state)
    assert seen == [[], []]
    # A page read before the clear must not back a later report's citation.
    assert agent._web_calls == []
    assert agent.model_id == "chosen-model"
    assert agent.loaded_skills == {"coding": "loaded"}
    assert state.full_access
    assert json.loads(_lines(wire)[1]) == {
        "type": "final",
        "answer": "conversation_cleared",
    }
    stdio.dispatch_query(agent, "\x00gaia:clear_conversation\x00", wire, state=state)
    stdio.dispatch_query(agent, "\x00gaia:clear_conversation\x00", wire, state=state)
    assert agent.conversation_history == []


def test_clear_conversation_over_real_stdio_process():
    script = r"""
import json
import sys
from gaia_reference import stdio
class Agent:
    console = None
    conversation_history = []
    loaded_skills = {"coding": "loaded"}
    def process_query(self, query):
        return {"answer": json.dumps(self.conversation_history)}
agent = Agent()
for line in sys.stdin:
    stdio.dispatch_query(agent, stdio.parse_query(line.strip()), sys.stdout)
"""
    queries = ["first", "followup", "\x00gaia:clear_conversation\x00", "fresh"]
    result = subprocess.run(
        [sys.executable, "-c", script],
        input="".join(json.dumps({"gaia_query": query}) + "\n" for query in queries),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    events = [
        json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")
    ]
    finals = [e["answer"] for e in events if e["type"] == "final"]
    assert len(finals) == 4, result.stdout
    assert json.loads(finals[1])[0]["content"] == "first"
    assert finals[2] == "conversation_cleared"
    assert json.loads(finals[3]) == []


def test_model_list_offers_only_models_that_chat(monkeypatch):
    """Whisper (``transcription``) was listed as a chat-capable local model."""
    catalog = [
        {"id": "Gemma-4-E4B-it-GGUF", "downloaded": True, "labels": ["chat", "vision"]},
        {
            "id": "Qwen4-35B-A3B-GGUF",
            "downloaded": True,
            "labels": ["chat"],
        },
        {
            "id": "Whisper-Large-v3-Turbo",
            "downloaded": True,
            "labels": ["transcription", "realtime-transcription"],
        },
        {
            "id": "nomic-embed-text-v2-moe-GGUF",
            "downloaded": True,
            "labels": ["embeddings"],
        },
        {"id": "fireworks.glm-5p3", "recipe": "cloud", "labels": []},
        {
            "id": "Qwen2.5-Omni-3B-GGUF",
            "downloaded": True,
            "labels": ["chat", "chat-transcription", "transcription"],
        },
    ]

    class _Client:
        def __init__(self, *a, **kw):
            pass

        def list_models(self, show_all=False):
            return {"data": catalog}

    monkeypatch.setattr(stdio, "LemonadeClient", _Client)
    monkeypatch.setattr(model_switch, "LemonadeClient", _Client)
    assert list(stdio._lemonade_models(None)) == [
        "Gemma-4-E4B-it-GGUF",
        "Qwen2.5-Omni-3B-GGUF",
        "Qwen4-35B-A3B-GGUF",
        "fireworks.glm-5p3",
    ]


class _HttpReply:
    def __init__(self, status_code, text="{}"):
        self.status_code = status_code
        self.text = text

    def json(self):
        return json.loads(self.text)


@pytest.mark.parametrize(
    "reply, expected",
    [
        (_HttpReply(401), "unauthorized"),
        (_HttpReply(403), "unauthorized"),
        (_HttpReply(500), "server-error"),
        (__import__("requests").exceptions.ConnectionError("refused"), "unreachable"),
        (__import__("requests").exceptions.ConnectTimeout("no answer"), "unreachable"),
        (__import__("requests").exceptions.ReadTimeout("slow"), "unresponsive"),
    ],
    ids=[
        "key-rejected",
        "forbidden",
        "server-error",
        "connection-refused",
        "connect-timeout",
        "read-timeout",
    ],
)
def test_the_probe_keeps_why_lemonade_could_not_be_used(monkeypatch, reply, expected):
    """The real client's mapping, not hand-built exceptions (#11159).

    A 401, a 5xx, a refused connection and a read timeout are four different
    problems; the status ping must name each instead of a single "down".
    """

    def get(*_args, **_kwargs):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr("gaia.llm.lemonade_client.requests.get", get)
    state = stdio._lemonade_health("http://127.0.0.1:13305/api/v1")
    assert state["lemonade_reachable"] is False
    assert state["lemonade_status"] == expected


@pytest.mark.parametrize(
    "reply",
    [
        _HttpReply(404, "not found"),
        _HttpReply(200, "<html>another program</html>"),
        RuntimeError("a bug in the probe"),
    ],
    ids=["unrecognised-http-status", "not-json", "probe-bug"],
)
def test_a_reason_the_probe_cannot_name_is_left_out(monkeypatch, reply):
    """Something answered, or the probe broke: that is not "unreachable"."""

    def get(*_args, **_kwargs):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr("gaia.llm.lemonade_client.requests.get", get)
    state = stdio._lemonade_health("http://127.0.0.1:13305/api/v1")
    assert state["lemonade_reachable"] is False
    assert "lemonade_status" not in state


def test_a_bad_address_is_its_own_reason(monkeypatch):
    class _Unbuildable:
        def __init__(self, base_url=None, verbose=True):
            raise ValueError("invalid base_url")

    monkeypatch.setattr(stdio, "LemonadeClient", _Unbuildable)
    state = stdio._lemonade_health("http:/not-a-url")
    assert state["lemonade_status"] == "bad-address"
    assert "lemonade_status_detail" not in state
