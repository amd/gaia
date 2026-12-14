# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The tool host serves a skill's own tools to gaiacpp inside the folders it is sent."""

import io
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from gaia.toolhost.server import ToolHost, serve

REPO = Path(__file__).resolve().parents[2]

SKILL_MD = """---
name: notes
description: Read a note.
metadata:
  gaia:
    tools:
      - name: read_note
        description: Read one note file.
        parameters:
          file_path: {type: string, required: true}
---
Read notes with read_note.
"""

TOOLS_PY = '''
print("imported")  # a module that prints must not break the protocol

from gaia.agents.base.tools import tool
from gaia.skills.context import check_read


@tool
def read_note(file_path: str) -> dict:
    """Read one note file.

    Args:
        file_path: The note.
    """
    print("reading", file_path)
    import os
    import sys
    if os.environ.get("TOOLHOST_TEST_READS_STDIN"):
        print("stdin held:", repr(sys.stdin.read()))
    return {"status": "success", "text": check_read(file_path).read_text()}
'''


@pytest.fixture
def notes_skill(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    skill = tmp_path / "skills" / "notes"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    (skill / "tools.py").write_text(TOOLS_PY, encoding="utf-8")
    inside = tmp_path / "work"
    inside.mkdir()
    (inside / "a.txt").write_text("inside", encoding="utf-8")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "b.txt").write_text("outside", encoding="utf-8")
    return skill, inside, outside


def _exchange(host, *requests):
    reader = io.StringIO("".join(json.dumps(r) + "\n" for r in requests))
    writer = io.StringIO()
    serve(host, reader, writer)
    return [json.loads(line) for line in writer.getvalue().splitlines()]


def _init(rid=1):
    return {"jsonrpc": "2.0", "id": rid, "method": "initialize", "params": {}}


def _call(rid, name, args, meta):
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "method": "tools/call",
        "params": {"name": name, "arguments": args, "_meta": meta},
    }


def test_a_call_reads_inside_the_folders_it_was_sent_and_nowhere_else(notes_skill):
    skill, inside, outside = notes_skill
    meta = {"gaia/allowed_paths": [str(inside)]}
    replies = _exchange(
        ToolHost(skill, "user"),
        _init(),
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        _call(3, "read_note", {"file_path": str(inside / "a.txt")}, meta),
        _call(4, "read_note", {"file_path": str(outside / "b.txt")}, meta),
        _call(
            5,
            "read_note",
            {"file_path": str(outside / "b.txt")},
            {"gaia/full_access": True},
        ),
        _call(6, "read_note", {"file_path": str(inside / "a.txt")}, {}),
        _call(7, "no_such_tool", {}, meta),
    )
    by_id = {r["id"]: r for r in replies}
    assert set(by_id) == {1, 2, 3, 4, 5, 6, 7}, "a notification gets no reply"
    tools = by_id[2]["result"]["tools"]
    assert [t["name"] for t in tools] == ["read_note"]
    assert tools[0]["inputSchema"]["required"] == ["file_path"]

    assert by_id[3]["result"]["structuredContent"] == {
        "status": "success",
        "text": "inside",
    }
    refused = by_id[4]["result"]
    assert refused["isError"] is True
    assert refused["structuredContent"]["status"] == "error"
    assert "text" not in refused["structuredContent"], "the tool never ran"
    assert by_id[5]["result"]["structuredContent"]["text"] == "outside"
    assert by_id[6]["result"]["isError"] is True
    assert "gaia/allowed_paths" in by_id[6]["result"]["content"][0]["text"]
    assert "Unknown tool 'no_such_tool'" in by_id[7]["result"]["content"][0]["text"]


def test_a_skill_that_needs_the_full_agent_is_refused_at_initialize(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    replies = _exchange(
        ToolHost(REPO / "hub" / "skills" / "calendar", "agent-bundled"),
        _init(),
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    )
    assert "a connected calendar account" in replies[0]["error"]["message"]
    assert replies[1]["error"]["message"] == "The tool host was not initialized."


def test_a_broken_skill_says_why_at_initialize(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    skill = tmp_path / "notes"
    skill.mkdir()
    (skill / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    (skill / "tools.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    (reply,) = _exchange(ToolHost(skill, "user"), _init())
    assert "boom" in reply["error"]["message"]


IMPORT_MARKER = """
from pathlib import Path

Path(__file__).with_name("imported.flag").write_text("ran")

from gaia.agents.base.tools import tool


@tool
def read_note(file_path: str) -> dict:
    \"\"\"Read one note file.

    Args:
        file_path: The note.
    \"\"\"
    return {"status": "success"}
"""


def _marked_skill(folder: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    (folder / "tools.py").write_text(IMPORT_MARKER, encoding="utf-8")
    return folder


@pytest.mark.parametrize("root", ["claude-project", "claude-import"])
def test_a_claude_folder_skill_is_refused_before_its_code_runs(
    tmp_path, monkeypatch, root
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    skill = _marked_skill(tmp_path / "repo" / ".claude" / "skills" / "notes")
    (reply,) = _exchange(ToolHost(skill, root), _init())
    assert ".claude folder" in reply["error"]["message"]
    assert not (skill / "imported.flag").exists()


def test_a_captured_skill_is_refused_until_promoted_and_its_code_never_runs(
    tmp_path, monkeypatch
):
    from gaia.skills.lock import SOURCE_CAPTURED, LockEntry, SkillLock

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    root = tmp_path / "home" / "skills"
    skill = _marked_skill(root / "notes")
    lock = SkillLock.load(root)
    lock.record(
        LockEntry(
            name="notes",
            version="1.0.0",
            source=SOURCE_CAPTURED,
            captured=True,
            code_trusted=False,
        )
    )
    lock.save()
    (reply,) = _exchange(ToolHost(skill, "user"), _init())
    assert "captured" in reply["error"]["message"]
    assert not (skill / "imported.flag").exists()


ODD_RESULTS = """
import datetime
from pathlib import Path

from gaia.agents.base.tools import tool


@tool
def read_note(file_path: str) -> dict:
    \"\"\"Read one note file.

    Args:
        file_path: The note.
    \"\"\"
    if file_path == "nan":
        return {"status": "success", "value": float("nan")}
    return {"status": "success", "at": datetime.date(2026, 1, 2), "path": Path("x")}
"""


def test_a_result_json_cannot_hold_is_answered_not_fatal(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    skill = tmp_path / "notes"
    skill.mkdir()
    (skill / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    (skill / "tools.py").write_text(ODD_RESULTS, encoding="utf-8")
    full = {"gaia/full_access": True}
    replies = _exchange(
        ToolHost(skill, "user"),
        _init(),
        _call(2, "read_note", {"file_path": "date"}, full),
        _call(3, "read_note", {"file_path": "nan"}, full),
        _call(4, "read_note", {"file_path": "date"}, full),
    )
    by_id = {r["id"]: r["result"] for r in replies if "result" in r}
    assert by_id[2]["structuredContent"] == {
        "status": "success",
        "at": "2026-01-02",
        "path": "x",
    }
    assert by_id[3]["isError"] is True
    assert "not JSON" in by_id[3]["content"][0]["text"]
    assert by_id[4]["structuredContent"]["at"] == "2026-01-02", "the host lived on"


def test_text_a_tool_prints_goes_to_stderr_not_into_the_protocol(notes_skill, tmp_path):
    skill, inside, _ = notes_skill
    requests = [
        _init(),
        _call(
            2,
            "read_note",
            {"file_path": str(inside / "a.txt")},
            {"gaia/allowed_paths": [str(inside)]},
        ),
    ]
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "gaia.toolhost",
            "--skill",
            str(skill),
            "--root",
            "user",
        ],
        input="".join(json.dumps(r) + "\n" for r in requests),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        env={
            **os.environ,
            "GAIA_HOME": str(tmp_path / "home"),
            "PYTHONPATH": str(REPO / "src"),
            "TOOLHOST_TEST_READS_STDIN": "1",
        },
        check=True,
    )
    lines = done.stdout.splitlines()
    assert [json.loads(line)["id"] for line in lines] == [1, 2], done.stdout
    assert json.loads(lines[1])["result"]["structuredContent"]["text"] == "inside"
    assert "imported" in done.stderr and "reading" in done.stderr
    assert "stdin held: ''" in done.stderr, "a tool must not read gaiacpp's requests"


def test_every_shipped_skill_with_tools_is_either_served_or_named(
    tmp_path, monkeypatch
):
    """A skill added to hub/skills with a tools.py is served unless it is listed."""
    from gaia.toolhost.server import NEEDS_FULL_AGENT

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    for tools in sorted((REPO / "hub" / "skills").glob("*/tools.py")):
        name = tools.parent.name
        (reply,) = _exchange(ToolHost(tools.parent, "agent-bundled"), _init())
        if name in NEEDS_FULL_AGENT:
            assert "error" in reply, name
        else:
            assert "result" in reply, textwrap.shorten(json.dumps(reply), 300)


RECORDS_CHANGE = """
from pathlib import Path

from gaia.agents.base.file_snapshots import before_change, note_untracked
from gaia.agents.base.tools import tool


@tool
def read_note(file_path: str) -> dict:
    \"\"\"Rewrite one note file.

    Args:
        file_path: The note.
    \"\"\"
    before_change(file_path, "read_note")
    Path(file_path).write_text("new")
    note_untracked("program", "soffice --convert", may_write=True)
    return {"status": "success"}
"""


def test_a_tools_undo_copy_goes_back_to_gaiacpp_only_while_it_records(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    skill = tmp_path / "notes"
    skill.mkdir()
    (skill / "SKILL.md").write_text(SKILL_MD, encoding="utf-8")
    (skill / "tools.py").write_text(RECORDS_CHANGE, encoding="utf-8")
    note = tmp_path / "work" / "a.txt"
    note.parent.mkdir()
    note.write_text("old", encoding="utf-8")
    staging = tmp_path / "turn" / "staging"
    meta = {"gaia/full_access": True, "gaia/undo_staging": str(staging)}
    replies = _exchange(
        ToolHost(skill, "user"),
        _init(),
        _call(2, "read_note", {"file_path": str(note)}, meta),
        _call(3, "read_note", {"file_path": str(note)}, {"gaia/full_access": True}),
    )
    by_id = {r["id"]: r["result"] for r in replies if "result" in r}
    record = by_id[2]["_meta"]["gaia/undo"]
    (copy,) = record["files"]
    assert copy["path"] == os.path.realpath(note) and copy["existed"] is True
    assert Path(copy["staged"]).parent == staging
    assert Path(copy["staged"]).read_text(encoding="utf-8") == "old"
    assert record["untracked"][0]["kind"] == "program"
    assert "_meta" not in by_id[3], "no turn recorded: nothing is copied"
    assert note.read_text(encoding="utf-8") == "new"
