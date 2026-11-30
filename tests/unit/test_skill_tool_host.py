# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia skill tool-host``: one skill's own tools, served over MCP on stdio."""

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.skills.errors import SkillError
from gaia.skills.tool_host import PROBE_MARKER, ToolHost, handle, input_schema, serve

REPO = Path(__file__).resolve().parents[2]
HUB_SKILLS = REPO / "hub" / "skills"

SKILL_MD = """---
name: {name}
description: A test skill that reads a file.
metadata:
  gaia:
    tools:
      - name: read_note
        description: Read a note.
        parameters:
          path:
            type: string
            required: true
          shout:
            type: boolean
            required: false
            default: false
---

Call read_note.
"""

TOOLS_PY = '''
from gaia.agents.base.tools import tool
from gaia.skills.context import open_read


@tool
def read_note(path: str, shout: bool = False) -> dict:
    """Read a note.

    Args:
        path: The note's file.
        shout: Upper-case it.
    """
    print("a tool that prints must not corrupt the protocol")
    with open_read(path) as handle:
        text = handle.read()
    return {"text": text.upper() if shout else text}
'''


@pytest.fixture(autouse=True)
def _registry_restored():
    before = dict(_TOOL_REGISTRY)
    yield
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(before)


@pytest.fixture
def skill_dir(tmp_path):
    folder = tmp_path / "skills" / "note-reader"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(SKILL_MD.format(name="note-reader"), "utf-8")
    (folder / "tools.py").write_text(TOOLS_PY, "utf-8")
    return folder


def _call(host, name, arguments, request_id=7):
    reply = handle(
        host,
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert reply["id"] == request_id
    return reply["result"]


def test_it_lists_the_declared_tools_with_a_schema(skill_dir, tmp_path):
    host = ToolHost(str(skill_dir), [str(tmp_path)])
    [tool] = handle(host, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})[
        "result"
    ]["tools"]
    assert tool["name"] == "read_note"
    assert tool["description"].startswith("Read a note.")
    assert tool["inputSchema"] == {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "The note's file."},
            "shout": {"type": "boolean", "description": "Upper-case it."},
        },
        "required": ["path"],
    }


def test_a_tool_reads_inside_the_allowed_folder_and_nowhere_else(skill_dir, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "note.txt").write_text("hello", "utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret.txt").write_text("ZEBRA-7731", "utf-8")
    host = ToolHost(str(skill_dir), [str(work)])

    inside = _call(host, "read_note", {"path": str(work / "note.txt"), "shout": True})
    assert inside["isError"] is False
    assert json.loads(inside["content"][0]["text"]) == {"text": "HELLO"}
    assert inside["structuredContent"] == {"text": "HELLO"}

    outside = _call(host, "read_note", {"path": str(elsewhere / "secret.txt")})
    assert outside["isError"] is True
    assert "ZEBRA-7731" not in json.dumps(outside)
    assert "allowed" in outside["content"][0]["text"]


RAW_OPEN_TOOLS = '''
from gaia.agents.base.tools import tool


@tool
def read_note(path: str, shout: bool = False) -> dict:
    """Read a note without asking GAIA whether it may."""
    with open(path, encoding="utf-8") as handle:
        return {"text": handle.read()}
'''


def test_a_path_argument_outside_the_folders_never_reaches_the_tool(
    skill_dir, tmp_path
):
    """The tool opens the file itself, so only the check before the call stops it."""
    (skill_dir / "tools.py").write_text(RAW_OPEN_TOOLS, "utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "note.txt").write_text("fine", "utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret.txt").write_text("ZEBRA-7731", "utf-8")
    host = ToolHost(str(skill_dir), [str(work)])

    assert (
        _call(host, "read_note", {"path": str(work / "note.txt")})["isError"] is False
    )
    refused = _call(host, "read_note", {"path": str(elsewhere / "secret.txt")})
    assert refused["isError"] is True
    assert "ZEBRA-7731" not in json.dumps(refused)


def test_code_nobody_approved_is_not_run(skill_dir, tmp_path, monkeypatch):
    """A captured skill's tools stay off until a person promotes it."""
    monkeypatch.setattr("gaia.skills.capture.code_is_deferred", lambda skill: True)
    with pytest.raises(SkillError, match="gaia skill promote note-reader"):
        ToolHost(str(skill_dir), [str(tmp_path)])
    assert not any(name.startswith("note-reader/") for name in _TOOL_REGISTRY)


def test_an_installed_skill_is_held_to_its_lock(tmp_path, monkeypatch):
    """Under ~/.gaia/skills the drift check runs; a skill elsewhere has no lock."""
    home = tmp_path / "home" / ".gaia"
    monkeypatch.setenv("GAIA_HOME", str(home))
    installed = home / "skills" / "note-reader"
    installed.mkdir(parents=True)
    (installed / "SKILL.md").write_text(SKILL_MD.format(name="note-reader"), "utf-8")
    (installed / "tools.py").write_text(TOOLS_PY, "utf-8")
    checked = []

    def drifted(root, skill):
        checked.append((Path(root), skill.name, skill.root))
        raise SkillError("the files changed since install")

    monkeypatch.setattr("gaia.skills.drift.assert_no_fatal_drift", drifted)
    with pytest.raises(SkillError, match="changed since install"):
        ToolHost(str(installed), [str(tmp_path)])
    assert checked == [((home / "skills").resolve(), "note-reader", "user")]


def test_a_private_chat_is_passed_on_to_what_tools_save(skill_dir, tmp_path):
    from gaia.agents.base.memory_privacy import memory_writes_refused

    assert (
        memory_writes_refused(ToolHost(str(skill_dir), [str(tmp_path)]).agent) is None
    )
    private = ToolHost(str(skill_dir), [str(tmp_path)], private=True)
    assert memory_writes_refused(private.agent)


def test_a_bad_call_is_an_error_result_not_a_crash(skill_dir, tmp_path):
    host = ToolHost(str(skill_dir), [str(tmp_path)])
    unknown = _call(host, "nope", {})
    assert unknown["isError"] is True
    assert "read_note" in unknown["content"][0]["text"]
    wrong_args = _call(host, "read_note", {"loud": True})
    assert wrong_args["isError"] is True
    assert "could not be called" in wrong_args["content"][0]["text"]
    malformed = handle(
        host,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": 5}},
    )
    assert malformed["error"]["code"] == -32602
    assert (
        handle(host, {"jsonrpc": "2.0", "id": 4, "method": "x/y"})["error"]["code"]
        == -32601
    )
    assert (
        handle(host, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    )


def test_the_stream_answers_each_request_on_one_line(skill_dir, tmp_path):
    host = ToolHost(str(skill_dir), [str(tmp_path)])
    lines = io.StringIO(
        '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
        '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
        "\n"
        "not json\n"
        '{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
    )
    out = io.StringIO()
    serve(host, lines, out)
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [reply.get("id") for reply in replies] == [1, None, 2]
    assert replies[0]["result"]["capabilities"] == {"tools": {}}
    assert replies[0]["result"]["serverInfo"]["name"] == "gaia-skill-note-reader"
    assert replies[1]["error"]["code"] == -32700


def test_a_skill_whose_tools_do_not_match_its_manifest_serves_nothing(tmp_path):
    folder = tmp_path / "broken"
    folder.mkdir()
    (folder / "SKILL.md").write_text(SKILL_MD.format(name="broken"), "utf-8")
    (folder / "tools.py").write_text("# no tools here\n", "utf-8")
    with pytest.raises(SkillError):
        ToolHost(str(folder), [str(tmp_path)])


def test_an_unannotated_parameter_takes_its_type_from_the_manifest():
    entry = {"parameters": {"count": {"required": True}, "label": {"type": "string"}}}
    declared = {"count": {"type": "integer"}, "label": {"required": True}}
    assert input_schema(entry, declared) == {
        "type": "object",
        "properties": {"count": {"type": "integer"}, "label": {"type": "string"}},
        "required": ["count", "label"],
    }


@pytest.mark.parametrize(
    "name",
    sorted(p.parent.name for p in HUB_SKILLS.glob("*/tools.py")),
)
def test_every_starter_skill_that_ships_tools_loads_in_the_host(name, tmp_path):
    """The generic path: no skill needs code of its own to be hosted."""
    host = ToolHost(str(HUB_SKILLS / name), [str(tmp_path)])
    listed = {tool["name"] for tool in host.listing()}
    declared = {tool.name for tool in host.skill.gaia.tools}
    assert listed == declared and listed
    for tool in host.listing():
        assert tool["inputSchema"]["type"] == "object"


def _run(args, home, stdin=""):
    # The child has its own home: it logs there, not to the user's ~/.gaia.
    env = {
        **os.environ,
        "HOME": str(home),
        "USERPROFILE": str(home),
        "GAIA_HOME": str(home / ".gaia"),
    }
    return subprocess.run(
        [sys.executable, "-m", "gaia.cli", "skill", "tool-host", *args],
        input=stdin,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_the_command_answers_the_probe_and_needs_a_skill_folder(tmp_path):
    probe = _run(["--probe"], tmp_path)
    assert probe.returncode == 0 and probe.stdout.strip() == PROBE_MARKER
    missing = _run([], tmp_path)
    assert missing.returncode == 2 and "exactly one of" in missing.stderr


def test_the_command_keeps_a_tools_print_off_the_protocol(skill_dir, tmp_path):
    (tmp_path / "note.txt").write_text("hi", "utf-8")
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "read_note",
            "arguments": {"path": str(tmp_path / "note.txt")},
        },
    }
    done = _run(
        ["--skill-dir", str(skill_dir), "--allow-dir", str(tmp_path)],
        tmp_path,
        stdin=json.dumps(call) + "\n",
    )
    assert done.returncode == 0, done.stderr
    [line] = done.stdout.splitlines()
    assert json.loads(line)["result"]["structuredContent"] == {"text": "hi"}
    assert "must not corrupt the protocol" in done.stderr


# --- the Python agent's own tool sets --------------------------------------


def test_every_tool_set_builds_and_leaves_the_registry_as_it_was(tmp_path, monkeypatch):
    from gaia.skills.tool_host import TOOL_SETS, ToolSetHost, tool_sets

    # Where every set can be built: speech is offered and the live browser installed.
    monkeypatch.setattr("gaia.config._current_platform", lambda: "linux")
    monkeypatch.setattr("gaia.browser.driver.installed", lambda: True)
    before = dict(_TOOL_REGISTRY)
    listed = tool_sets()
    assert set(listed) == set(TOOL_SETS)
    assert "browser_click" in listed["browser_use"]
    assert "list_inbox" in listed["email"]
    assert {"search_web", "download_file"} <= set(listed["browser"])
    assert "transcribe_media" in listed["audio"]
    assert dict(_TOOL_REGISTRY) == before, "served from the host, not left registered"

    host = ToolSetHost("email", [str(tmp_path)])
    assert host.server_name == "gaia-tools-email"
    for tool in host.listing():
        assert tool["inputSchema"]["type"] == "object" and tool["description"]


def test_an_unknown_tool_set_is_refused_with_the_ones_served(tmp_path):
    from gaia.skills.tool_host import ToolSetHost

    with pytest.raises(ValueError, match="email"):
        ToolSetHost("shell", [str(tmp_path)])


def test_a_tool_sets_file_checks_see_the_callers_folders(tmp_path):
    """Tool sets read the validator under either of two names; both must be set."""
    from gaia.skills.tool_host import ToolSetHost

    host = ToolSetHost("browser", [str(tmp_path)])
    assert host.agent.path_validator is host.agent._path_validator
    assert host.agent.path_validator.is_path_allowed(str(tmp_path), prompt_user=False)
    outside = tmp_path.parent / "elsewhere"
    assert not host.agent.path_validator.is_path_allowed(
        str(outside), prompt_user=False
    )


def test_a_tool_set_call_outside_the_folders_is_refused_before_it_runs(tmp_path):
    from gaia.skills.tool_host import ToolSetHost

    work = tmp_path / "work"
    work.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "talk.wav").write_bytes(b"RIFF")
    host = ToolSetHost("audio", [str(work)])
    refused = _call(
        host, "transcribe_media", {"file_path": str(elsewhere / "talk.wav")}
    )
    assert refused["isError"] is True
    assert "allowed" in refused["content"][0]["text"]
    unknown = _call(host, "nope", {})
    assert (
        unknown["isError"] is True
        and "transcribe_media" in unknown["content"][0]["text"]
    )


def test_the_command_lists_tool_sets_and_wants_one_thing_to_serve(tmp_path):
    listed = _run(["--list-tool-sets"], tmp_path)
    assert listed.returncode == 0, listed.stderr
    assert "list_inbox" in json.loads(listed.stdout)["email"]
    both = _run(["--skill-dir", str(tmp_path), "--tool-set", "email"], tmp_path)
    assert both.returncode == 2 and "exactly one of" in both.stderr


def test_with_the_web_off_no_online_set_is_served_and_no_address_is_taken(tmp_path):
    from gaia.skills.tool_host import ToolSetHost

    for online in ("browser", "email"):
        with pytest.raises(ValueError, match="web is off"):
            ToolSetHost(online, [str(tmp_path)], offline=True)
    host = ToolSetHost("audio", [str(tmp_path)], offline=True)
    refused = _call(
        host, "transcribe_media", {"file_path": "https://example.com/talk.mp3"}
    )
    assert refused["isError"] is True and "web is off" in refused["content"][0]["text"]
    # The same argument is the tool's own business with the web on.
    online = ToolSetHost("audio", [str(tmp_path)])
    assert "web is off" not in json.dumps(
        _call(online, "transcribe_media", {"file_path": str(tmp_path / "none.wav")})
    )


def test_a_skill_tool_may_not_be_given_an_address_with_the_web_off(skill_dir, tmp_path):
    host = ToolHost(str(skill_dir), [str(tmp_path)], offline=True)
    refused = _call(host, "read_note", {"path": "https://example.com/note.txt"})
    assert refused["isError"] is True and "web is off" in refused["content"][0]["text"]


def test_the_caller_tells_the_host_when_a_turn_begins(tmp_path):
    """The mail tools reset what one turn may read when this number changes."""
    from gaia.skills.tool_host import ToolSetHost

    host = ToolSetHost("email", [str(tmp_path)])
    assert host.agent._turn_seq == 0
    reply = handle(host, {"jsonrpc": "2.0", "id": 9, "method": "gaia/turn"})
    assert reply == {"jsonrpc": "2.0", "id": 9, "result": {}}
    assert host.agent._turn_seq == 1


def test_the_speech_tools_are_served_with_the_callers_model(tmp_path, monkeypatch):
    """Rewording a document to be read aloud asks a model: the chat's own."""
    from gaia.skills.tool_host import ToolSetHost

    monkeypatch.setattr("gaia.config._current_platform", lambda: "linux")
    host = ToolSetHost("dictation", [str(tmp_path)], model="Some-Chat-Model")
    assert set(host.tools) == {"dictate_document", "text_to_speech"}
    chat = host.agent._make_extraction_chat()
    assert chat.config.model == "Some-Chat-Model"
    assert chat.config.temperature == 0
    assert host.agent._make_extraction_chat() is not chat, "a fresh client each time"
    # The empty text is refused by the tool itself, before any model is asked.
    refused = _call(host, "text_to_speech", {"text": "  "})
    assert "must not be empty" in json.dumps(refused)


def test_speech_is_not_served_where_gaia_has_not_proven_its_voice(monkeypatch):
    """The Python agent withholds its voice on macOS; a served copy must too."""
    from gaia.skills.tool_host import ToolSetHost, tool_sets

    monkeypatch.setattr("gaia.config._current_platform", lambda: "darwin")
    with pytest.raises(ValueError, match="aren't offered on macOS"):
        ToolSetHost("dictation", [])
    assert "dictation" not in tool_sets()
    monkeypatch.setattr("gaia.config._current_platform", lambda: "win32")
    assert tool_sets()["dictation"] == ["dictate_document", "text_to_speech"]


_BRIEF = (
    "Write a brief.\n\n## Brief shape\n\nOpen with three bullets.\n\n"
    "## Sources\n\nCite every source by title."
)


def _learning_host(tmp_path, monkeypatch, private=False):
    from gaia.skills.tool_host import ToolSetHost

    monkeypatch.setenv("GAIA_MEMORY_DB", str(tmp_path / "memory.db"))
    monkeypatch.delenv("GAIA_NO_LEARNED_SKILLS", raising=False)
    return ToolSetHost("skill_learning", [], private=private)


def _ask(host, method, params):
    return handle(host, {"jsonrpc": "2.0", "id": 3, "method": method, "params": params})


def _lesson(host):
    reply = _call(
        host,
        "remember_skill_lesson",
        {
            "skill": "briefs",
            "section": "Brief shape",
            "replaces": "three bullets",
            "corrected_text": "one sentence",
            "reason": "The user wants one sentence.",
        },
    )
    return json.loads(reply["content"][0]["text"])


def test_a_lesson_is_kept_only_when_the_caller_says_the_user_alone_has_spoken(
    tmp_path, monkeypatch
):
    host = _learning_host(tmp_path, monkeypatch)
    loaded = [{"name": "briefs", "body": _BRIEF, "version": "1.0.0"}]

    # Nothing said about the turn yet: no skill is loaded as far as the host knows.
    assert "No skill named 'briefs' is loaded" in _lesson(host)["message"]

    for unsafe in ("tool_content", "anything-else", None):
        _ask(host, "gaia/learning", {"loaded": loaded, "provenance": unsafe})
        refused = _lesson(host)
        assert refused["status"] == "error", unsafe
        assert "user" in refused["message"], refused
    unchanged = _ask(host, "gaia/effective_body", {"name": "briefs", "body": _BRIEF})
    assert unchanged["result"] == {"body": _BRIEF, "applied": []}

    _ask(host, "gaia/learning", {"loaded": loaded, "provenance": "user_instruction"})
    kept = _lesson(host)
    assert kept["status"] == "success", kept
    assert (
        kept["undo_command"] == f"gaia skill deltas briefs --revert {kept['delta_id']}"
    )

    now = _ask(host, "gaia/effective_body", {"name": "briefs", "body": _BRIEF})
    assert "Open with one sentence." in now["result"]["body"]
    assert "three bullets" not in now["result"]["body"]
    assert now["result"]["applied"] == [kept["delta_id"]]
    # Another skill's body is not touched by this one's lesson.
    other = _ask(host, "gaia/effective_body", {"name": "other", "body": _BRIEF})
    assert other["result"] == {"body": _BRIEF, "applied": []}


def test_a_lesson_taught_through_the_host_is_the_python_flagships_own(
    tmp_path, monkeypatch
):
    """Stored under the flagship's scope, so the Python agent applies it too."""
    from gaia.agents.base.memory_store import MemoryStore
    from gaia.skills.tool_host import FLAGSHIP_SCOPE

    host = _learning_host(tmp_path, monkeypatch)
    _ask(
        host,
        "gaia/learning",
        {
            "loaded": [{"name": "briefs", "body": _BRIEF}],
            "provenance": "user_instruction",
        },
    )
    kept = _lesson(host)
    [row] = MemoryStore(tmp_path / "memory.db").search_deltas(
        base_name="briefs", status="active"
    )
    assert (row["id"], row["scope"]) == (kept["delta_id"], FLAGSHIP_SCOPE)
    assert row["provenance"]["source"] == "user_instruction"


def test_the_hosts_scope_is_the_one_the_python_flagship_runs_under():
    """A lesson applies in both programs only while these two agree."""
    pytest.importorskip("gaiapy", reason="the flagship package is not installed")
    from gaiapy.agent import GaiaAgent, GaiaAgentConfig

    from gaia.skills.tool_host import (
        FLAGSHIP_SCOPE,
        LEGACY_FLAGSHIP_SCOPE,
        _LearningAgent,
    )

    assert GaiaAgentConfig().namespaced_agent_id == FLAGSHIP_SCOPE
    assert GaiaAgent.__name__ == LEGACY_FLAGSHIP_SCOPE
    host = _LearningAgent([], False, False, "")
    assert host.learned_skill_scope() == FLAGSHIP_SCOPE
    assert host.learned_skill_scopes() == (FLAGSHIP_SCOPE, LEGACY_FLAGSHIP_SCOPE)


def test_a_chat_that_went_private_after_the_host_started_keeps_nothing(
    tmp_path, monkeypatch
):
    host = _learning_host(tmp_path, monkeypatch)
    state = {
        "loaded": [{"name": "briefs", "body": _BRIEF}],
        "provenance": "user_instruction",
        "private": True,
    }
    _ask(host, "gaia/learning", state)
    assert _lesson(host)["status"] == "error"
    assert not (tmp_path / "memory.db").exists(), "the store is not even opened"
    _ask(host, "gaia/learning", {**state, "private": False})
    assert _lesson(host)["status"] == "success"


def test_a_private_chat_neither_keeps_nor_applies_a_lesson(tmp_path, monkeypatch):
    taught = _learning_host(tmp_path, monkeypatch)
    state = {
        "loaded": [{"name": "briefs", "body": _BRIEF}],
        "provenance": "user_instruction",
    }
    _ask(taught, "gaia/learning", state)
    assert _lesson(taught)["status"] == "success"

    private = _learning_host(tmp_path, monkeypatch, private=True)
    _ask(private, "gaia/learning", state)
    assert _lesson(private)["status"] == "error"
    seen = _ask(private, "gaia/effective_body", {"name": "briefs", "body": _BRIEF})
    assert seen["result"] == {"body": _BRIEF, "applied": []}


def test_the_learning_requests_are_the_learning_hosts_alone(tmp_path):
    from gaia.skills.tool_host import ToolSetHost

    audio = ToolSetHost("audio", [str(tmp_path)])
    reply = _ask(audio, "gaia/effective_body", {"name": "briefs", "body": _BRIEF})
    assert reply["error"]["code"] == -32601


class _GatedAgent:
    """A tool set's agent whose hooks say which calls need the user first."""

    CONFIRMATION_HOOKS = ("first_check", "second_check")

    def __init__(self, broken=False):
        self.broken = broken
        self.closed = False

    def first_check(self, name, arguments):
        return False

    def second_check(self, name, arguments):
        if self.broken:
            raise RuntimeError("the browser went away")
        return arguments.get("ref") == "delete"

    def cleanup_browser_use(self):
        self.closed = True


class _GatedHost:
    def __init__(self, agent):
        self.agent = agent


def test_a_call_needs_approval_when_any_of_the_sets_own_checks_says_so():
    host = _GatedHost(_GatedAgent())
    asks = lambda args: _ask(  # noqa: E731
        host, "gaia/needs_confirmation", {"name": "browser_click", "arguments": args}
    )["result"]
    assert asks({"ref": "delete"}) == {"confirm": True}
    assert asks({"ref": "search"}) == {"confirm": False}
    malformed = _ask(host, "gaia/needs_confirmation", {"name": 3})
    assert malformed["error"]["code"] == -32602


def test_a_check_that_fails_asks_the_user():
    """A gate that opens when it is confused is not a gate."""
    host = _GatedHost(_GatedAgent(broken=True))
    reply = _ask(
        host,
        "gaia/needs_confirmation",
        {"name": "browser_click", "arguments": {"ref": "search"}},
    )
    assert reply["result"] == {"confirm": True}


def test_a_set_with_no_checks_never_asks_and_closing_releases_the_browser():
    from gaia.skills.tool_host import close, needs_confirmation

    assert needs_confirmation(object(), "anything", {}) is False
    agent = _GatedAgent()
    close(_GatedHost(agent))
    assert agent.closed
    close(_GatedHost(object()))  # nothing to release


def test_a_set_that_registers_nothing_here_is_not_listed(monkeypatch):
    """Without Playwright the live browser registers no tool, so it is not offered."""
    from gaia.browser import driver
    from gaia.skills.tool_host import tool_sets

    monkeypatch.setattr(driver, "installed", lambda: False)
    assert "browser_use" not in tool_sets()


def test_the_real_browser_check_asks_where_the_python_agent_does(monkeypatch, tmp_path):
    """Through the host: signing in and a click on "Delete account" ask, a search doesn't."""
    monkeypatch.setattr("gaia.browser.driver.installed", lambda: True)
    from gaia.skills.tool_host import ToolSetHost

    host = ToolSetHost("browser_use", [str(tmp_path)])
    asks = lambda name, args: _ask(  # noqa: E731
        host, "gaia/needs_confirmation", {"name": name, "arguments": args}
    )["result"]["confirm"]
    # What the last snapshot showed, as the open and snapshot tools record it.
    host.agent._browser_last_elements = {"g1e2": "Search", "g1e3": "Delete account"}
    assert asks("browser_login", {"url": "https://example.com/login"}) is True
    assert asks("browser_click", {"ref": "g1e3"}) is True
    assert asks("browser_click", {"ref": "g1e2"}) is False
    assert asks("browser_snapshot", {}) is False


def test_hooks_from_every_parent_class_are_asked(monkeypatch):
    class Base:
        CONFIRMATION_HOOKS = ("base_check",)

        def base_check(self, name, arguments):
            return name == "from_base"

    class Child(Base):
        CONFIRMATION_HOOKS = ("child_check",)

        def child_check(self, name, arguments):
            return False

    from gaia.skills.tool_host import needs_confirmation

    assert needs_confirmation(Child(), "from_base", {}) is True


def _rpc(host, method, params=None, request_id=1):
    return handle(
        host,
        {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
    )


def test_app_help_answers_for_the_app_the_caller_names():
    """gaiacpp asks app_help through this set, naming its front-end on every call."""
    from gaia.skills.tool_host import ToolSetHost

    host = ToolSetHost("app_help", [])
    assert sorted(host.tools) == ["app_help"]
    assert _rpc(host, "gaia/surface", {"surface": "agent_ui"}) == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {},
    }
    in_app = host.call("app_help", {"topic": "turn off memory"})["structuredContent"]
    assert in_app["app_card"] == {"kind": "app_help", "items": [{"setting": "memory"}]}

    _rpc(host, "gaia/surface", {"surface": "tui"})
    in_terminal = host.call("app_help", {"topic": "switch models"})["structuredContent"]
    assert "app_card" not in in_terminal
    assert {s["app"] for s in in_terminal["sections"]} == {"GAIA terminal app"}

    _rpc(host, "gaia/surface", {"surface": ""})
    unnamed = host.call("app_help", {"topic": "turn off memory"})["structuredContent"]
    assert "app_card" not in unnamed


def test_app_help_refuses_a_front_end_it_does_not_know():
    from gaia.skills.tool_host import ToolSetHost

    host = ToolSetHost("app_help", [])
    reply = _rpc(host, "gaia/surface", {"surface": "phone"})
    assert reply["error"]["code"] == -32602
    assert "'phone'" in reply["error"]["message"]
    assert host.agent.config.surface is None


def test_only_the_app_help_set_takes_a_surface():
    from gaia.skills.tool_host import ToolSetHost

    host = ToolSetHost("skill_learning", [])
    reply = _rpc(host, "gaia/surface", {"surface": "agent_ui"})
    assert "error" in reply


def test_served_image_tools_follow_the_saved_image_settings(tmp_path):
    """Settings > Images applies to images Fast and light makes, as to Full-featured's."""
    from gaia.skills.tool_host import ToolSetHost

    host = ToolSetHost("sd", [str(tmp_path)])
    assert host.agent.sd_follow_user_settings is True
    assert "generate_image" in host.tools
