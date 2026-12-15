# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Pin ``gaiapy.stdio`` against the shared TUI wire fixture.

The Go TUI keeps its own copies of these literals, and its end-to-end tests
drive a Go mock agent, so a rename here would leave every Go test green while
the real TUI's permission answers, cancels and /clear silently stopped landing.
The Go side checks the same fixture (``tui/internal/client/wire_contract_test.go``).
"""

import io
import json
import queue
import sys
from pathlib import Path

import pytest
from gaiapy import stdio

from gaia.ui.sse_translation import TERMINAL_TYPES, CanonicalTranslator

FIXTURE = (
    Path(__file__).resolve().parents[5]
    / "tests"
    / "fixtures"
    / "stdio"
    / "gaia_stdio_wire.json"
)
WIRE = json.loads(FIXTURE.read_text(encoding="utf-8"))
STDIN = WIRE["stdin"]
EVENTS = WIRE["events"]


class _RecordingState(stdio.PermissionState):
    """Records what each control verb reached, instead of acting on it."""

    def __init__(self):
        super().__init__()
        self.calls = []

    def set_full_access(self, enabled):
        self.calls.append(("full_access", enabled))

    def set_accept_edits(self, enabled):
        self.calls.append(("accept_edits", enabled))

    def set_workspace_access(self, enabled, roots=None):
        self.calls.append(("workspace", enabled))

    def cancel_active(self, reason="stdin closed mid-turn"):
        # The pump also cancels on EOF; only the host's verb counts here.
        if reason != "stdin closed mid-turn":
            self.calls.append(("cancel", reason))
        return True

    def resolve(self, decision, confirm_id):
        self.calls.append(("tool_decision", decision, confirm_id))


class _RecordingSessions:
    """Records the session verbs in the same list as the permission verbs."""

    def __init__(self, calls):
        self._calls = calls

    def rename(self, session_id, title):
        self._calls.append(("rename_session", session_id, title))

    def stop(self, session_id):
        self._calls.append(("stop_session", session_id))

    def file(self, session_id, **changes):
        self._calls.append(("file", session_id, changes))


def _pump(monkeypatch, lines):
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(lines) + "\n"))
    queries = queue.Queue()
    state = _RecordingState()
    stdio._pump_stdin(queries, state, _RecordingSessions(state.calls))
    drained = []
    while not queries.empty():
        drained.append(queries.get_nowait())
    return drained, state


def test_envelope_keys_match():
    assert stdio.CONTROL_KEY == STDIN["control_key"]
    assert stdio.QUERY_KEY == STDIN["query_key"]


def test_every_control_verb_the_agent_declares_is_in_the_fixture():
    declared = {
        value
        for name, value in vars(stdio).items()
        if name.startswith("CONTROL_") and name != "CONTROL_KEY"
    }
    assert declared == set(STDIN["control_verbs"])


def test_decision_values_match():
    declared = {
        value for name, value in vars(stdio).items() if name.startswith("DECISION_")
    }
    assert declared == set(STDIN["decisions"])


def test_each_control_verb_is_handled_by_the_stdin_pump(monkeypatch):
    """Validity of the call: every verb the fixture lists reaches its handler."""
    lines = [
        json.dumps({STDIN["control_key"]: "tool_decision", "decision": "allow"}),
        json.dumps({STDIN["control_key"]: "full_access", "enabled": True}),
        json.dumps({STDIN["control_key"]: "accept_edits", "enabled": True}),
        json.dumps({STDIN["control_key"]: "workspace", "enabled": True}),
        json.dumps({STDIN["control_key"]: "cancel"}),
        json.dumps({STDIN["control_key"]: "clear_history"}),
        json.dumps(
            {
                STDIN["control_key"]: "rename_session",
                **dict(
                    zip(
                        STDIN["control_verbs"]["rename_session"]["fields"],
                        ["5e550001", "New name"],
                    )
                ),
            }
        ),
        json.dumps(
            {
                STDIN["control_key"]: "stop_session",
                STDIN["control_verbs"]["stop_session"]["fields"][0]: "5e550002",
            }
        ),
        json.dumps(
            {
                STDIN["control_key"]: "group_session",
                **dict(
                    zip(
                        STDIN["control_verbs"]["group_session"]["fields"],
                        ["5e550001", "  Home   admin "],
                    )
                ),
            }
        ),
        json.dumps(
            {
                STDIN["control_key"]: "pin_session",
                **dict(
                    zip(
                        STDIN["control_verbs"]["pin_session"]["fields"],
                        ["5e550001", True],
                    )
                ),
            }
        ),
    ]
    assert {json.loads(line)[STDIN["control_key"]] for line in lines} == set(
        STDIN["control_verbs"]
    )

    drained, state = _pump(monkeypatch, lines)

    assert state.calls == [
        ("tool_decision", "allow", None),
        ("full_access", True),
        ("accept_edits", True),
        ("workspace", True),
        ("cancel", "host asked to cancel"),
        ("rename_session", "5e550001", "New name"),
        ("stop_session", "5e550002"),
        ("file", "5e550001", {"group": "Home admin"}),
        ("file", "5e550001", {"pinned": True}),
    ]
    assert isinstance(drained[0], stdio._ClearHistory)
    assert drained[1:] == [None]


@pytest.mark.parametrize("decision", STDIN["decisions"])
def test_each_decision_arrives_unchanged_with_its_confirm_id(monkeypatch, decision):
    """Each decision must survive as sent; an unknown one is downgraded to deny."""
    fields = STDIN["control_verbs"]["tool_decision"]["fields"]
    message = {STDIN["control_key"]: "tool_decision"}
    message.update(dict(zip(fields, [decision, "confirm-7"])))

    _, state = _pump(monkeypatch, [json.dumps(message)])

    assert state.calls == [("tool_decision", decision, "confirm-7")]


def test_full_access_reads_its_declared_field(monkeypatch):
    (field,) = STDIN["control_verbs"]["full_access"]["fields"]
    _, state = _pump(
        monkeypatch, [json.dumps({STDIN["control_key"]: "full_access", field: True})]
    )

    assert state.calls == [("full_access", True)]


def test_a_wrapped_query_is_unwrapped(monkeypatch):
    drained, _ = _pump(monkeypatch, [json.dumps({STDIN["query_key"]: "one\ntwo"})])

    assert drained == ["one\ntwo", None]


def test_query_sentinels_match():
    sentinels = STDIN["query_sentinels"]
    assert stdio.CLEAR_CONVERSATION_QUERY == sentinels["clear_conversation"]["query"]
    assert stdio.MEMORY_DUMP_QUERY == sentinels["memory_dump"]["query"]
    assert stdio.WARM_UP_QUERY == sentinels["warm_up"]["query"]
    assert stdio.WARMED_UP == sentinels["warm_up"]["ack_answer"]
    assert stdio.WARM_UP_SKIPPED == sentinels["warm_up"]["skipped_answer"]


class _WarmAgent:
    """Just enough agent for the warm-up sentinel."""

    def __init__(self, remote=False, fail=None):
        self.remote, self.fail, self.warmed = remote, fail, False

    def warm_up(self, progress=None):
        progress("Loading the model")
        if self.fail:
            raise self.fail
        self.warmed = True
        return {"seconds": 1.0}


def _warm(monkeypatch, agent):
    monkeypatch.setattr(
        stdio, "_model_state_event", lambda a: {"model_remote": a.remote}
    )
    out = io.StringIO()
    stdio.dispatch_query(agent, STDIN["query_sentinels"]["warm_up"]["query"], out)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_warm_up_reports_progress_then_the_answer_the_tui_waits_for(monkeypatch):
    agent = _WarmAgent()
    events = _warm(monkeypatch, agent)
    assert agent.warmed
    assert events[0] == {"type": "status", "message": "Loading the model"}
    assert events[-1] == {
        "type": "final",
        "answer": STDIN["query_sentinels"]["warm_up"]["ack_answer"],
    }


def test_warm_up_is_skipped_for_a_remote_model(monkeypatch):
    agent = _WarmAgent(remote=True)
    events = _warm(monkeypatch, agent)
    assert not agent.warmed
    assert events == [
        {
            "type": "final",
            "answer": STDIN["query_sentinels"]["warm_up"]["skipped_answer"],
        }
    ]


def test_a_failed_warm_up_is_an_error_not_silence(monkeypatch):
    events = _warm(monkeypatch, _WarmAgent(fail=RuntimeError("model load timed out")))
    assert events[-1]["type"] == "error"
    assert "model load timed out" in events[-1]["detail"]
    assert "chat still works" in events[-1]["detail"]


def test_clear_conversation_is_acknowledged_with_the_answer_the_tui_waits_for():
    class _Agent:
        conversation_history = [{"role": "user", "content": "earlier"}]

    agent = _Agent()
    out = io.StringIO()

    stdio.dispatch_query(
        agent, STDIN["query_sentinels"]["clear_conversation"]["query"], out
    )

    assert agent.conversation_history == []
    assert json.loads(out.getvalue()) == {
        "type": "final",
        "answer": STDIN["query_sentinels"]["clear_conversation"]["ack_answer"],
    }


def test_terminal_types_are_canonical_event_types():
    assert TERMINAL_TYPES <= set(EVENTS)


def _translated_events():
    """Every canonical event type, built the way run_turn builds its translator."""
    translator = CanonicalTranslator(run_id=None, agent_id=stdio.AGENT_ID, debug=False)
    source = [
        {"type": "status", "message": "Searching files"},
        {"type": "status", "status": "warning", "message": "A skill did not load"},
        {
            "type": "status",
            "message": "Reasoning — 40 words so far",
            "phase": "reasoning",
            "words": 40,
        },
        {
            "type": "status",
            "message": "Writing a file — 2,000 characters so far",
            "phase": "tool_call",
            "chars": 2000,
        },
        {"type": "chunk", "content": "partial "},
        {"type": "tool_start", "tool": "read_file"},
        {"type": "tool_args", "tool": "read_file", "args": {"path": "a.txt"}},
        {"type": "tool_result", "summary": "read 3 lines", "success": True},
        {
            "type": "permission_request",
            "tool": "run_shell_command",
            "args": {"command": "gh issue list"},
            "confirm_id": "c1",
            "always_scope": "gh issue list",
            "risk": "read",
        },
        {
            # A re-run of a declined call (#9855): the question lifted onto the
            # event, a person's answer required, and no scope to grant.
            "type": "permission_request",
            "tool": "run_shell_command",
            "args": {"command": "git fetch origin main"},
            "confirm_id": "c2",
            "rerun_question": (
                "You declined `git fetch origin` earlier in this request. "
                "My next step runs `git fetch origin main` another way:"
                "\n\ngit fetch origin main\n\n"
                "I stopped instead of running it. Allow it once?"
            ),
            "needs_person": True,
            "risk": "write",
        },
        {
            "type": "user_input_request",
            "message": "Which repo?",
            "request_id": "r1",
            "options": [{"value": "a", "label": "A"}],
            "timeout_seconds": 30,
        },
        {
            "type": "draft",
            "tool": "write_file",
            "text": "# Notes",
            "target": "notes.md",
        },
        {"type": "speed", "tokens": 120, "ms": 3000},
    ]
    events = []
    for event in source:
        events.extend(translator.translate(event))
    finals = CanonicalTranslator(
        run_id=None, agent_id=stdio.AGENT_ID, debug=False
    ).translate({"type": "answer", "content": "done", "steps": 2})
    errors = CanonicalTranslator(
        run_id=None, agent_id=stdio.AGENT_ID, debug=False
    ).translate({"type": "agent_error", "content": "boom"})
    return events + finals + errors + [_context_usage_event()]


def _context_usage_event():
    """The meter stdio writes itself once a turn is recorded."""
    from gaia.agents.base.history import SessionHistory

    class _Agent:
        device = "gpu"
        system_prompt = "prompt"
        conversation_history = SessionHistory()

    out = io.StringIO()
    stdio._write_context(_Agent(), out)
    _Agent.conversation_history.close()
    return json.loads(out.getvalue())


def test_every_field_the_tui_reads_is_emitted():
    """A field the Go structs decode but the agent stops sending renders blank."""
    emitted = {}
    for event in _translated_events():
        emitted.setdefault(event["type"], set()).update(event)

    assert set(emitted) == set(EVENTS), "an event type has no emitter"
    for etype, spec in EVENTS.items():
        expected = set(spec["fields"]) | set(spec.get("phase_extension", []))
        expected |= set(spec.get("warning_extension", []))
        expected -= set(spec.get("not_sent_over_stdio", []))
        missing = expected - emitted[etype]
        assert not missing, f"{etype} no longer carries {sorted(missing)}"


def test_status_extension_fields_match_the_model_state_ping(monkeypatch):
    class _Lemonade:
        def __init__(self, **_kwargs):
            self.base_url = "http://127.0.0.1:13305/api/v1"

        def health_check(self):
            return {"version": "10.8.0"}

    class _Config:
        use_claude = False
        base_url = None

    class _Chat:
        config = _Config()
        effective_model = "Gemma-4-E4B-it-GGUF"

    class _Agent:
        chat = _Chat()

    monkeypatch.setattr(stdio, "LemonadeClient", _Lemonade)

    ping = stdio._model_state_event(_Agent())

    assert ping["type"] == "status"
    assert set(ping) - {"type"} == set(EVENTS["status"]["fields"]) | set(
        EVENTS["status"]["stdio_extension"]
    )


def test_history_cut_status_matches_the_fixture():
    from gaia.agents.base.history import HistoryCut

    event = stdio._history_cut_event(HistoryCut(turns=6, tokens=60))

    assert event["type"] == "status"
    assert set(event) - {"type"} == set(EVENTS["status"]["fields"]) | set(
        EVENTS["status"]["history_cut_extension"]
    )


def test_plan_status_matches_the_fixture():
    from gaia.ui.sse_translation import CanonicalTranslator

    (event,) = CanonicalTranslator(run_id=None, agent_id="gaia").translate(
        {
            "type": "plan",
            "steps": ["read_file", "write_file"],
            "current_step": 0,
            "items": [{"tool": "read_file"}, {"tool": "write_file"}],
        }
    )

    assert event["type"] == "status"
    assert set(event) - {"type"} == set(EVENTS["status"]["fields"]) | set(
        EVENTS["status"]["plan_extension"]
    )
    assert set(event["plan"]) == {"steps", "current_step"}


def test_answer_check_status_matches_the_fixture():
    from gaia.ui.sse_translation import CanonicalTranslator

    (event,) = CanonicalTranslator(run_id=None, agent_id="gaia").translate(
        {
            "type": "status",
            "status": "working",
            "phase": "answer_check",
            "message": "Checking the answer",
            "retracts_answer": True,
        }
    )

    assert set(event) - {"type"} == set(EVENTS["status"]["fields"]) | {"phase"} | set(
        EVENTS["status"]["retracts_answer_extension"]
    )


def test_context_usage_matches_the_fixture(tmp_path):
    from gaia.agents.base.history import SessionHistory

    class _Agent:
        device = "gpu"
        system_prompt = "prompt"
        conversation_history = SessionHistory(tmp_path / "s.db")

    out = io.StringIO()
    stdio._write_context(_Agent(), out)
    event = json.loads(out.getvalue())

    assert event["type"] == "context_usage"
    assert set(event) - {"type"} == set(EVENTS["context_usage"]["fields"])
    _Agent.conversation_history.close()


def test_a_session_verb_without_a_listing_is_an_error_not_a_silent_no_op(caplog):
    """The pump logs it and keeps reading; nothing pretends the rename happened."""
    with pytest.raises(RuntimeError, match="needs a session listing"):
        stdio.apply_control(
            {STDIN["control_key"]: "rename_session", "session_id": "5e550001"},
            _RecordingState(),
        )


@pytest.mark.parametrize(
    "line",
    [
        {"gaia_control": "pin_session", "session_id": "5e550001", "pinned": "yes"},
        {"gaia_control": "pin_session", "session_id": "5e550001"},
        {"gaia_control": "group_session", "session_id": "5e550001", "group": "g" * 41},
        {"gaia_control": "group_session", "session_id": "5e550001"},
        {"gaia_control": "group_session", "session_id": "5e550001", "group": 5},
    ],
)
def test_a_filing_verb_with_a_bad_value_files_nothing(monkeypatch, line):
    """An unreadable pin or an over-long group name is refused, not guessed at."""
    _drained, state = _pump(monkeypatch, [json.dumps(line)])

    assert not [call for call in state.calls if call[0] == "file"]


def test_filing_its_own_session_goes_through_the_index_not_around_it(tmp_path):
    """The owner's lock orders a pin against a turn's status write."""
    from gaiapy.session_index import SessionIndex, read_meta

    index = SessionIndex(str(tmp_path / "5e550001.sqlite3"), "chat")
    other = SessionIndex(str(tmp_path / "5e550002.sqlite3"), "chat")
    index.turn_started("q")
    other.turn_started("q")
    controls = stdio.SessionControls(index)

    controls.file("5e550001", pinned=True)
    controls.file("5e550002", group="Work")
    index.observe({"type": "final", "answer": "a"})

    own = read_meta(tmp_path, "5e550001")
    assert index.meta["pinned"] is True
    assert own["pinned"] is True and own["status"] == "done" and own["turns"] == 1
    assert read_meta(tmp_path, "5e550002")["group"] == "Work"
    index.closed()
    other.closed()
