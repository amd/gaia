# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Started sessions as agent processes: the command each is launched with, the
lines it is sent, and what comes back. The child here is a small stand-in that
speaks the stdio wire and keeps the real session index."""

from __future__ import annotations

import contextlib
import json
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from gaiapy import session_index, stdio
from gaiapy.child_sessions import ProcessSessionHost, agent_command

from gaia.agents.tools.session_tools import (
    BRIEF_MARKER,
    REPORT_MARKER,
    SessionHostError,
)

PARENT = "aaaaaaaa00000001"

FAKE_AGENT = textwrap.dedent("""
    import json, sys
    from pathlib import Path
    from gaiapy.session_index import IndexedOut, open_index

    argv = sys.argv[1:]
    flag = lambda name: argv[argv.index(name) + 1]
    history = flag("--history-file")
    Path(history).with_suffix(".argv.json").write_text(json.dumps(argv))
    if "--model" in argv and flag("--model") == "crash":
        sys.exit(7)
    index = open_index(history, flag("--session-kind"), flag("--parent-session"),
                       flag("--session-title"))
    out = IndexedOut(sys.stdout, index)

    def emit(event):
        out.write(json.dumps(event) + "\\n")
        out.flush()

    def control():
        return json.loads(sys.stdin.readline())

    print(json.dumps({"type": "status", "message": ""}), flush=True)
    seen = Path(history).with_suffix(".stdin.jsonl")
    for raw in sys.stdin:
        with seen.open("a") as f:
            f.write(raw)
        query = json.loads(raw)["gaia_query"]
        index.turn_started(query)
        if "ASK" in query:
            emit({"type": "needs_confirmation", "action": "run_shell_command",
                  "summary": "rm -rf build", "confirm_id": "c-1"})
            answer = control()
            with seen.open("a") as f:
                f.write(json.dumps(answer) + "\\n")
            emit({"type": "final", "answer": "decision=" + answer["decision"]})
        elif "SLOW" in query:
            answer = control()
            emit({"type": "final", "answer": "cancelled=" + answer["gaia_control"]})
        elif "FAIL" in query:
            emit({"type": "error", "detail": "the model server is down"})
        elif "DIE" in query:
            sys.exit(9)
        else:
            emit({"type": "final", "answer": "did: " + query.splitlines()[1]})
    index.closed()
""")


@pytest.fixture
def fake_agent(tmp_path):
    script = tmp_path / "fake_agent.py"
    script.write_text(FAKE_AGENT, encoding="utf-8")
    return [sys.executable, str(script)]


@pytest.fixture
def workdir(tmp_path):
    folder = tmp_path / "work"
    (folder / "pkg").mkdir(parents=True)
    return folder


@pytest.fixture
def history(tmp_path):
    folder = tmp_path / "history"
    folder.mkdir()
    return folder


def _host(
    history, workdir, fake_agent, *, full_access=False, accept_edits=False, args=None
):
    host = ProcessSessionHost(
        history_dir=history,
        parent_id=PARENT,
        launch_args=lambda: list(
            args if args is not None else ["--model", "Some-Model"]
        ),
        permissions=SimpleNamespace(
            full_access=full_access,
            accept_edits=accept_edits,
            asking_a_person=lambda console: contextlib.nullcontext(),
        ),
        cwd=str(workdir),
        command=fake_agent,
    )
    return host


@pytest.fixture
def host(history, workdir, fake_agent):
    made = _host(history, workdir, fake_agent)
    yield made
    made.close()


def _until(host, session_id, *states, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = next(r for r in host.list() if r["id"] == session_id)
        if row["state"] in states:
            return row
        time.sleep(0.02)
    raise AssertionError(f"{session_id} never reached {states}: {row}")


def _argv(history, session_id):
    return json.loads((history / f"{session_id}.argv.json").read_text())


def _stdin(history, session_id):
    path = history / f"{session_id}.stdin.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def _exited(host, session_id, timeout=10.0):
    host._children[session_id].proc.wait(timeout=timeout)


# ── Launch ───────────────────────────────────────────────────────────────


def test_the_real_agent_is_the_default_command():
    assert agent_command() == [sys.executable, "-m", "gaiapy.stdio"]


def test_a_child_is_launched_with_flags_the_real_agent_accepts(host, history, workdir):
    row = host.start("Count files", "count the files", None)
    _until(host, row["id"], "done")

    argv = _argv(history, row["id"])
    parsed = stdio.build_parser().parse_args(argv)
    assert parsed.history_file == str(history / f"{row['id']}.sqlite3")
    assert parsed.session_kind == "chat"
    assert parsed.parent_session == PARENT
    assert parsed.session_title == "Count files"
    assert parsed.model == "Some-Model"
    assert parsed.full_access is False and parsed.accept_edits is False
    assert session_index._ID_RE.match(row["id"])
    assert row["working_folder"] == str(workdir.resolve())


@pytest.mark.parametrize(
    "full_access,accept_edits,expected",
    [
        (False, False, set()),
        (False, True, {"--accept-edits"}),
        (True, False, {"--full-access"}),
        (True, True, {"--full-access"}),
    ],
)
def test_a_child_starts_in_its_parents_mode_and_no_higher(
    history, workdir, fake_agent, full_access, accept_edits, expected
):
    host = _host(
        history, workdir, fake_agent, full_access=full_access, accept_edits=accept_edits
    )
    try:
        row = host.start("Kid", "b", None)
        _until(host, row["id"], "done")
        got = set(_argv(history, row["id"])) & {"--full-access", "--accept-edits"}
        assert got == expected
    finally:
        host.close()


def test_the_first_line_is_the_brief_marked_as_not_from_the_user(host, history):
    row = host.start("Kid", "count the files", None)
    _until(host, row["id"], "done")

    (first,) = _stdin(history, row["id"])
    assert list(first) == ["gaia_query"]
    assert first["gaia_query"].split("\n")[:2] == [BRIEF_MARKER, "count the files"]
    assert "not from the user" in first["gaia_query"]


def test_a_working_folder_inside_the_parents_is_used(host, workdir):
    row = host.start("Kid", "b", str(workdir / "pkg"))
    assert row["working_folder"] == str((workdir / "pkg").resolve())


def test_a_working_folder_outside_the_parents_is_refused(host, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()

    with pytest.raises(
        SessionHostError, match="outside the folder this session works in"
    ):
        host.start("Kid", "b", str(outside))
    with pytest.raises(SessionHostError, match="is not a folder"):
        host.start("Kid", "b", str(tmp_path / "missing"))
    assert host.list() == []


def test_a_command_that_cannot_start_is_refused_and_leaves_no_session(history, workdir):
    host = _host(history, workdir, ["/nonexistent/gaia-agent"])
    with pytest.raises(SessionHostError, match="Could not start the session's agent"):
        host.start("Kid", "b", None)
    assert host.list() == [] and list(history.glob("*.json")) == []


# ── Reports ──────────────────────────────────────────────────────────────


def test_a_finished_turn_becomes_a_report_and_frees_the_session(host, history):
    row = host.start("Kid", "count the files", None)
    done = _until(host, row["id"], "done")
    assert done["report_pending"] is True

    assert host.take_reports() == [
        {**done, "report_pending": False, "report": "did: count the files"}
    ]
    assert host.take_reports() == []
    _exited(host, row["id"])
    # Its lock is free: the TUI could open it now.
    reopened = session_index.SessionIndex(str(history / f"{row['id']}.sqlite3"), "chat")
    assert reopened.meta["parent"] == PARENT
    assert reopened.meta["title"] == "Kid" and reopened.meta["title_custom"] is True
    reopened.closed()


def test_a_failed_turn_reports_the_error(host):
    row = host.start("Kid", "FAIL please", None)
    _until(host, row["id"], "failed")
    assert host.report(row["id"])["report"] == "the model server is down"


def test_an_agent_that_dies_before_answering_is_a_failed_report(
    history, workdir, fake_agent
):
    host = _host(history, workdir, fake_agent, args=["--model", "crash"])
    try:
        row = host.start("Kid", "b", None)
        _until(host, row["id"], "failed")
        assert "exit code 7" in host.report(row["id"])["report"]
    finally:
        host.close()


def test_reports_ride_in_front_of_the_parents_next_message_once(host):
    row = host.start("Kid", "count the files", None)
    _until(host, row["id"], "done")

    first = host.with_pending_reports("and what now?")
    again = host.with_pending_reports("and what now?")

    assert first.split("\n")[0] == REPORT_MARKER
    assert 'Report from session "Kid" (done):\ndid: count the files' in first
    assert first.endswith("[The user's message]\nand what now?")
    assert again == "and what now?"


# ── Messages, prompts and stop ───────────────────────────────────────────


def test_a_message_to_a_working_child_runs_when_its_turn_ends(host, history):
    row = host.start("Kid", "SLOW first", None)
    _until(host, row["id"], "working")

    assert host.send(row["id"], "then count .py files") == "after_current_turn"
    assert host.stop(row["id"]) is True
    _until(host, row["id"], "stopped")
    # Stop drops what was queued behind the turn.
    _exited(host, row["id"])
    assert [list(m)[0] for m in _stdin(history, row["id"])] == ["gaia_query"]


def test_a_queued_message_becomes_the_next_turn_in_the_same_process(host, history):
    row = host.start("Kid", "ASK may I", None)
    _until(host, row["id"], "waiting")
    assert host.send(row["id"], "then count .py files") == "after_current_turn"

    host.pump(
        SimpleNamespace(
            console=SimpleNamespace(confirm_tool_execution=lambda tool, args: True)
        )
    )
    _until(host, row["id"], "done")
    _exited(host, row["id"])

    lines = _stdin(history, row["id"])
    assert [list(m)[0] for m in lines] == ["gaia_query", "gaia_control", "gaia_query"]
    assert lines[2]["gaia_query"].split("\n")[:2] == [
        BRIEF_MARKER,
        "then count .py files",
    ]
    # Both turns' answers reach the parent, not only the latest.
    assert host.take_reports()[0]["report"] == (
        "decision=allow\n\ndid: then count .py files"
    )
    assert host.report(row["id"])["report"] == "did: then count .py files"


def test_a_message_to_an_idle_child_starts_it_again(host, history):
    row = host.start("Kid", "count the files", None)
    _until(host, row["id"], "done")
    host.take_reports()

    assert host.send(row["id"], "now the folders") == "new_turn"
    again = _until(host, row["id"], "done")

    assert again["report_pending"] is True
    assert host.report(row["id"])["report"] == "did: now the folders"
    assert _argv(history, row["id"])[-2:] == ["--session-title", "Kid"]


@pytest.mark.parametrize("allowed,decision", [(True, "allow"), (False, "deny")])
def test_a_childs_prompt_is_asked_through_the_parents_console(
    host, history, allowed, decision
):
    row = host.start("Clean up", "ASK may I", None)
    _until(host, row["id"], "waiting")
    asked = []

    def confirm(tool, args):
        asked.append((tool, args))
        return allowed

    host.pump(SimpleNamespace(console=SimpleNamespace(confirm_tool_execution=confirm)))
    _until(host, row["id"], "done")

    assert asked == [
        ("run_shell_command", {"session": "Clean up", "request": "rm -rf build"})
    ]
    answer = _stdin(history, row["id"])[1]
    assert answer == {
        "gaia_control": "tool_decision",
        "decision": decision,
        "confirm_id": "c-1",
    }
    assert host.report(row["id"])["report"] == f"decision={decision}"


def test_a_full_access_parent_does_not_answer_for_its_child(
    history, workdir, fake_agent
):
    """The real permission state and prompt handler, with the parent's full
    access turned on after the child started in ask mode: the child's prompt
    still waits for a person, and the parent keeps its own full access."""
    from gaia.ui.sse_handler import SSEOutputHandler

    state = stdio.PermissionState()
    host = ProcessSessionHost(
        history_dir=history,
        parent_id=PARENT,
        launch_args=lambda: [],
        permissions=state,
        cwd=str(workdir),
        command=fake_agent,
    )
    try:
        row = host.start("Clean up", "ASK may I", None)
        _until(host, row["id"], "waiting")
        assert "--full-access" not in _argv(history, row["id"])
        console = SSEOutputHandler()
        state.attach(console)
        state.set_full_access(True)
        # After attach, which gives a watched prompt a long wait.
        console.confirm_timeout_seconds = 0.3
        assert console.confirm_tool_execution(
            "run_shell_command", {"command": "ls"}
        ), "the parent's own calls are pre-approved, or this test proves nothing"

        host.pump(SimpleNamespace(console=console))
        _until(host, row["id"], "done")

        assert host.report(row["id"])["report"] == "decision=deny"
        assert console.auto_approve_gated_tools is True and console.full_access is True
    finally:
        host.close()


def test_pump_asks_nothing_when_no_child_is_waiting(host):
    row = host.start("Kid", "b", None)
    _until(host, row["id"], "done")

    def never(tool, args):
        raise AssertionError("no prompt is pending")

    host.pump(SimpleNamespace(console=SimpleNamespace(confirm_tool_execution=never)))


def test_stop_sends_cancel_and_the_session_reads_as_stopped(host, history):
    row = host.start("Kid", "SLOW work", None)
    _until(host, row["id"], "working")

    assert host.stop(row["id"]) is True
    stopped = _until(host, row["id"], "stopped")

    assert stopped["report_pending"] is True
    assert host.report(row["id"])["report"] == "cancelled=cancel"
    assert host.stop(row["id"]) is False, "nothing is running any more"


def test_closing_the_parent_ends_its_running_children(history, workdir, fake_agent):
    host = _host(history, workdir, fake_agent)
    row = host.start("Kid", "SLOW work", None)
    _until(host, row["id"], "working")
    proc = host._children[row["id"]].proc

    host.close()

    assert proc.poll() is not None


# ── Names and earlier runs ───────────────────────────────────────────────


def test_a_child_is_listed_and_renamable_before_its_agent_has_started(
    history, workdir, tmp_path
):
    """The agent takes seconds to start; a rename in that window must not be lost."""
    slow = tmp_path / "slow_agent.py"
    slow.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    host = _host(history, workdir, [sys.executable, str(slow)])
    try:
        row = host.start("Second task", "b", None)

        meta = session_index.read_meta(history, row["id"])
        assert meta["parent"] == PARENT and meta["title"] == "Second task"
        host.rename(row["id"], "Count CSV files")

        assert session_index.read_meta(history, row["id"])["title"] == "Count CSV files"
        assert host.list()[0]["title"] == "Count CSV files"
    finally:
        host._children[row["id"]].proc.kill()
        host.close()


def test_rename_changes_the_listing_and_survives_the_childs_next_save(host, history):
    row = host.start("Kid", "ASK may I", None)
    _until(host, row["id"], "waiting")

    host.rename(row["id"], "Tidy the build folder")
    assert host.list()[0]["title"] == "Tidy the build folder"

    host.pump(
        SimpleNamespace(
            console=SimpleNamespace(confirm_tool_execution=lambda tool, args: True)
        )
    )
    _until(host, row["id"], "done")
    _exited(host, row["id"])
    meta = session_index.read_meta(history, row["id"])
    assert meta["title"] == "Tidy the build folder" and meta["title_custom"] is True
    assert meta["status"] == "done"


def test_sessions_from_an_earlier_run_are_still_listed_and_readable(
    host, history, workdir, fake_agent
):
    row = host.start("Kid", "count the files", None)
    _until(host, row["id"], "done")
    _exited(host, row["id"])
    # Someone else's session in the same folder is not this parent's child.
    other = session_index.SessionIndex(
        str(history / "bbbbbbbb00000002.sqlite3"), "chat"
    )
    other.turn_started("mine")
    other.closed()

    later = _host(history, workdir, fake_agent)

    assert later.list() == [
        {
            "id": row["id"],
            "title": "Kid",
            "state": "done",
            "report_pending": False,
            "working_folder": later._cwd,
        }
    ]
    assert later.report(row["id"])["report"] == "did: count the files"
    with pytest.raises(SessionHostError, match="not a session you started"):
        later.report("bbbbbbbb00000002")
    with pytest.raises(SessionHostError, match="not a session you started"):
        later.stop("bbbbbbbb00000002")


# ── Filing the user's chats ──────────────────────────────────────────────


def _listed(history, session_id, kind="chat", parent="", title="T"):
    session_index.create_listing(history, session_id, kind, parent, title)


def test_the_host_lists_chats_beside_it_without_automated_runs(host, history):
    _listed(history, PARENT, title="Main")
    _listed(history, "bbbbbbbb00000002", title="Taxes")
    _listed(history, "cccccccc00000003", kind="eval", title="Eval: x")
    _listed(history, "dddddddd00000004", parent=PARENT, title="Kid")
    session_index.file_session(history, "bbbbbbbb00000002", group="Money", pinned=True)

    rows = {r["id"]: r for r in host.chats()}

    assert set(rows) == {PARENT, "bbbbbbbb00000002", "dddddddd00000004"}
    assert rows[PARENT]["current"] is True
    assert rows["bbbbbbbb00000002"] == {
        "id": "bbbbbbbb00000002",
        "title": "Taxes",
        "group": "Money",
        "pinned": True,
        "state": "done",
        "current": False,
        "started_by": None,
    }
    assert rows["dddddddd00000004"]["started_by"] == PARENT


def test_the_host_files_pins_and_renames_listed_chats_on_disk(host, history):
    _listed(history, PARENT, title="Main")
    _listed(history, "bbbbbbbb00000002", title="Taxes")
    _listed(history, "cccccccc00000003", kind="eval", title="Eval: x")

    host.set_group("bbbbbbbb00000002", "Money")
    host.set_pinned(PARENT, True)
    host.rename_chat(PARENT, "Japan trip")
    host.set_group("bbbbbbbb00000002", None)

    taxes = session_index.read_meta(history, "bbbbbbbb00000002")
    main = session_index.read_meta(history, PARENT)
    assert taxes["group"] == "" and taxes["pinned"] is False
    assert main["pinned"] is True and main["title"] == "Japan trip"
    for call in (
        lambda: host.set_pinned("cccccccc00000003", True),
        lambda: host.rename_chat("cccccccc00000003", "Seen"),
        lambda: host.set_group("eeeeeeee00000005", "X"),
    ):
        with pytest.raises(SessionHostError):
            call()
    assert session_index.read_meta(history, "cccccccc00000003")["title"] == "Eval: x"


# ── Review fixes ─────────────────────────────────────────────────────────


def test_an_agent_that_dies_in_a_queued_turn_is_failed_not_left_working(host):
    row = host.start("Kid", "SLOW first", None)
    assert host.send(row["id"], "DIE now") == "after_current_turn"

    host.stop(row["id"])  # ends the first turn; the queue was cleared with it
    _until(host, row["id"], "stopped")

    second = host.start("Other", "SLOW first", None)
    assert host.send(second["id"], "DIE now") == "after_current_turn"
    with host._lock:
        child = host._children[second["id"]]
        host._write(child, {"gaia_control": "noop"})  # answers SLOW; its turn ends
    _until(host, second["id"], "failed")
    assert "exited before it answered" in host.report(second["id"])["report"]


def test_a_message_after_a_restart_runs_the_session_in_its_own_folder(
    history, workdir, fake_agent
):
    first = _host(history, workdir, fake_agent)
    try:
        row = first.start("Kid", "count", str(workdir / "pkg"))
        _until(first, row["id"], "done")
    finally:
        first.close()
    assert session_index.read_meta(history, row["id"])["folder"] == str(
        (workdir / "pkg").resolve()
    )

    later = _host(history, workdir, fake_agent)
    try:
        assert later.list()[0]["working_folder"] == str((workdir / "pkg").resolve())
        assert later.send(row["id"], "again") == "new_turn"
        _until(later, row["id"], "done")
        assert later.report(row["id"])["report"].startswith("did: ")
        assert later._children[row["id"]].working_folder == str(
            (workdir / "pkg").resolve()
        )
        (workdir / "pkg").rmdir()
        other = later.start("Gone", "count", None)
        _until(later, other["id"], "done")
    finally:
        later.close()


def test_a_folder_that_is_gone_is_refused_after_a_restart(history, workdir, fake_agent):
    first = _host(history, workdir, fake_agent)
    try:
        row = first.start("Kid", "count", str(workdir / "pkg"))
        _until(first, row["id"], "done")
    finally:
        first.close()
    (workdir / "pkg").rmdir()

    later = _host(history, workdir, fake_agent)
    try:
        with pytest.raises(SessionHostError, match="is not a folder"):
            later.send(row["id"], "again")
    finally:
        later.close()


@pytest.mark.parametrize(
    "target,root,inside",
    [
        ("/repo/pkg", "/repo", True),
        ("/repo", "/repo", True),
        ("/repository", "/repo", False),
        ("/elsewhere", "/repo", False),
        ("/usr/lib", "/", True),
    ],
)
def test_inside_compares_paths_not_prefixes(target, root, inside):
    from gaiapy.child_sessions import _inside

    assert _inside(target, root) is inside
