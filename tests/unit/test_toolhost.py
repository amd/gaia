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
    from gaia.agents.base.tool_grants import BROWSER_PANE_SKILL
    from gaia.toolhost.server import NEEDS_FULL_AGENT

    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    for tools in sorted((REPO / "hub" / "skills").glob("*/tools.py")):
        name = tools.parent.name
        (reply,) = _exchange(ToolHost(tools.parent, "agent-bundled"), _init())
        if name in NEEDS_FULL_AGENT or name == BROWSER_PANE_SKILL:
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


def _result(reply):
    return json.loads(reply["result"]["content"][0]["text"])


def _list(rid=2):
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/list", "params": {}}


def test_the_python_builtin_serves_run_python_and_always_asks_first(tmp_path):
    replies = _exchange(ToolHost(builtin="python"), _init(), _list())
    (listed,) = replies[1]["result"]["tools"]
    assert listed["name"] == "run_python"
    assert listed["annotations"]["gaia/asksFirst"] is True
    assert "code" in listed["inputSchema"]["properties"]


def test_run_python_runs_in_the_working_folder_inside_the_runs_folders(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    (work / "data.txt").write_text("3\n4\n", encoding="utf-8")
    meta = {"gaia/allowed_paths": [str(work)], "gaia/working_directory": str(work)}
    code = "print(sum(int(x) for x in open('data.txt')))"
    replies = _exchange(
        ToolHost(builtin="python"),
        _init(),
        _call(2, "run_python", {"code": code}, meta),
        _call(3, "run_python", {"code": "print(1)"}, {}),
    )
    by_id = {r["id"]: r for r in replies}
    ran = _result(by_id[2])
    assert ran["status"] == "success", ran
    assert ran["stdout"].strip() == "7"
    assert not by_id[2]["result"].get("isError")
    refused = _result(by_id[3])
    assert refused["status"] == "error" and "gaia/allowed_paths" in refused["error"]


def test_run_python_refuses_a_credential_folder_before_it_runs(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    target = os.path.join(os.path.expanduser("~"), ".ssh", "gaia_toolhost_probe")
    meta = {"gaia/allowed_paths": [str(work)], "gaia/working_directory": str(work)}
    code = f"open({target!r}, 'w').write('x')"
    replies = _exchange(
        ToolHost(builtin="python"),
        _init(),
        _call(2, "run_python", {"code": code}, meta),
    )
    out = _result(replies[1])
    assert out["status"] == "error" and ".ssh" in out["error"], out
    assert replies[1]["result"]["isError"] is True
    assert not os.path.exists(target)


def test_a_snippet_that_may_write_marks_gaiacpps_turn_and_a_bad_field_is_answered(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    meta = {
        "gaia/allowed_paths": [str(work)],
        "gaia/working_directory": str(work),
        "gaia/undo_staging": str(tmp_path / "turn" / "staging"),
    }
    replies = _exchange(
        ToolHost(builtin="python"),
        _init(),
        _call(2, "run_python", {"code": "open('made.txt', 'w').write('x')"}, meta),
        _call(3, "run_python", {"code": "print(1)"}, {**meta, "gaia/tool_names": "x"}),
    )
    by_id = {r["id"]: r for r in replies}
    assert (work / "made.txt").exists()
    record = by_id[2]["result"]["_meta"]["gaia/undo"]
    assert [u["kind"] for u in record["untracked"]] == ["run_python"]
    bad = _result(by_id[3])
    assert bad["status"] == "error" and "gaia/tool_names" in bad["error"], bad


def test_run_python_runs_with_full_access(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    meta = {"gaia/full_access": True, "gaia/working_directory": str(work)}
    replies = _exchange(
        ToolHost(builtin="python"),
        _init(),
        _call(2, "run_python", {"code": "import os; print(os.getcwd())"}, meta),
    )
    out = _result(replies[1])
    assert out["status"] == "success", out
    assert os.path.samefile(out["stdout"].strip(), work)


def test_a_scratch_folder_removed_between_calls_is_made_again(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    work.mkdir()
    meta = {"gaia/allowed_paths": [str(work)], "gaia/working_directory": str(work)}
    host = ToolHost(builtin="python")
    first = _exchange(host, _init(), _call(2, "run_python", {"code": "print(1)"}, meta))
    assert _result(first[1])["status"] == "success"
    import shutil

    scratch = host._builtin_host._agent._scratch_held
    shutil.rmtree(scratch)
    again = _exchange(host, _call(3, "run_python", {"code": "print(2)"}, meta))
    assert _result(again[0])["status"] == "success", again
    assert scratch.is_dir()


def test_a_working_folder_outside_the_runs_folders_runs_in_scratch(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    work = tmp_path / "work"
    elsewhere = tmp_path / "elsewhere"
    work.mkdir()
    elsewhere.mkdir()
    meta = {
        "gaia/allowed_paths": [str(work)],
        "gaia/working_directory": str(elsewhere),
    }
    replies = _exchange(
        ToolHost(builtin="python"),
        _init(),
        _call(2, "run_python", {"code": "import os; print(os.getcwd())"}, meta),
    )
    out = _result(replies[1])
    assert out["status"] == "success", out
    ran_in = os.path.realpath(out["stdout"].strip())
    assert ran_in != os.path.realpath(elsewhere)
    assert "gaia-scratch" in os.path.basename(ran_in), ran_in


def test_app_help_answers_from_the_guides_and_never_asks():
    replies = _exchange(ToolHost(builtin="app_help"), _init(), _list())
    (listed,) = replies[1]["result"]["tools"]
    assert listed["name"] == "app_help"
    assert listed["annotations"]["gaia/asksFirst"] is False
    assert listed["annotations"]["readOnlyHint"] is True


def test_app_help_puts_controls_on_the_desktop_apps_card_only():
    topic = {"topic": "turn on dark mode"}
    replies = _exchange(
        ToolHost(builtin="app_help"),
        _init(),
        _call(2, "app_help", topic, {"gaia/surface": "agent_ui"}),
        _call(3, "app_help", topic, {"gaia/surface": "tui"}),
        _call(4, "app_help", topic, {"gaia/surface": "web"}),
    )
    by_id = {r["id"]: r for r in replies}
    desktop = _result(by_id[2])
    assert desktop["status"] == "success" and desktop["sections"], desktop
    assert desktop["app_card"]["kind"] == "app_help"
    terminal = _result(by_id[3])
    assert terminal["status"] == "success" and "app_card" not in terminal
    assert all(s["app"] == "GAIA terminal app" for s in terminal["sections"])
    unknown = _result(by_id[4])
    assert unknown["status"] == "error" and "gaia/surface" in unknown["error"]


_CAPTURED = textwrap.dedent("""\
    ---
    name: meeting-notes
    description: Turn rough meeting notes into a short summary with owners.
    ---

    # Meeting notes

    Read the notes, then list decisions and who owns each follow-up.
    """)


def test_capture_skill_asks_first_and_lands_the_skill(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    meta = {"gaia/allowed_paths": [str(tmp_path)]}
    replies = _exchange(
        ToolHost(builtin="skills"),
        _init(),
        _list(),
        _call(3, "capture_skill", {"source": _CAPTURED}, meta),
    )
    by_id = {r["id"]: r for r in replies}
    (listed,) = by_id[2]["result"]["tools"]
    assert listed["name"] == "capture_skill"
    assert listed["annotations"]["gaia/asksFirst"] is True
    captured = _result(by_id[3])
    assert captured["status"] == "success", captured
    assert captured["name"] == "meeting-notes"
    landed = tmp_path / "home" / "skills" / "meeting-notes" / "SKILL.md"
    assert landed.is_file()


def test_capture_skill_refuses_a_skill_whose_hub_install_failed(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    meta = {
        "gaia/allowed_paths": [str(tmp_path)],
        "gaia/failed_verification": ["meeting-notes"],
    }
    replies = _exchange(
        ToolHost(builtin="skills"),
        _init(),
        _call(2, "capture_skill", {"source": _CAPTURED}, meta),
        _call(
            3,
            "capture_skill",
            {"source": _CAPTURED},
            {**meta, "gaia/failed_verification": "x"},
        ),
    )
    by_id = {r["id"]: r for r in replies}
    refused = _result(by_id[2])
    assert refused["status"] == "error", refused
    assert not (tmp_path / "home" / "skills" / "meeting-notes").exists()
    assert "gaia/failed_verification" in _result(by_id[3])["error"]


def test_capture_skill_keeps_a_local_source_inside_gaia_allowed_paths(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    scope = tmp_path / "scope"
    scope.mkdir()
    monkeypatch.setenv("GAIA_ALLOWED_PATHS", str(scope))
    source = tmp_path / "elsewhere" / "meeting-notes"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text(_CAPTURED, encoding="utf-8")
    replies = _exchange(
        ToolHost(builtin="skills"),
        _init(),
        _call(2, "capture_skill", {"source": str(source)}, {"gaia/full_access": True}),
    )
    refused = _result(replies[1])
    assert (
        refused["status"] == "error" and "GAIA_ALLOWED_PATHS" in refused["error"]
    ), refused
    assert not (tmp_path / "home" / "skills" / "meeting-notes").exists()


def test_capture_skill_fetches_no_link_while_the_web_is_off(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    import gaia.skills.capture as capture

    def no_fetch(*_a, **_k):
        raise AssertionError("a link was fetched while the web was off")

    monkeypatch.setattr(capture, "_fetch_url", no_fetch)
    meta = {"gaia/allowed_paths": [str(tmp_path)], "gaia/web_off": True}
    # Spellings gaiacpp's own check can't see: Python's strip() still reads them as links.
    links = [
        "https://example.com/SKILL.md",
        "\u00a0https://example.com/SKILL.md",
        "\x1chttps://example.com/SKILL.md",
        "\u3000http://example.com/SKILL.md",
    ]
    calls = [
        _call(2 + i, "capture_skill", {"source": link}, meta)
        for i, link in enumerate(links)
    ]
    calls.append(_call(10, "capture_skill", {"source": _CAPTURED}, meta))
    calls.append(
        _call(11, "capture_skill", {"source": _CAPTURED}, {"gaia/web_off": "yes"})
    )
    replies = _exchange(ToolHost(builtin="skills"), _init(), *calls)
    by_id = {r["id"]: r for r in replies}
    for i, link in enumerate(links):
        refused = _result(by_id[2 + i])
        assert refused["status"] == "error", (link, refused)
        assert "Web access is off" in refused["error"], (link, refused)
    pasted = _result(by_id[10])
    assert pasted["status"] == "success", pasted
    assert "gaia/web_off" in _result(by_id[11])["error"]


def test_skills_add_previews_then_adds_exactly_the_previewed_version(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    from gaia.skills import link

    pin = "commit:" + "b" * 40
    previews = []

    def preview(url, manager=None):
        previews.append(url)
        return link.LinkPreview(
            link=url,
            source=url,
            skills=[link.LinkSkill(name="deslop", description="tidy", path="deslop")],
            pin=pin,
        )

    adds = []

    def add(url, names=None, *, allow_code, pin, manager):
        adds.append((url, allow_code, pin))
        return link.LinkAddResult(added=[{"name": "deslop"}])

    monkeypatch.setattr(link, "preview_link", preview)
    monkeypatch.setattr(link, "add_from_link", add)
    words = lambda *w: {"words": list(w)}  # noqa: E731
    replies = _exchange(
        ToolHost(builtin="skill_link"),
        _init(),
        _list(),
        # A confirm before any preview only previews.
        _call(3, "skills_add", words("acme/skills", "confirm"), {}),
        _call(4, "skills_add", words("acme/skills", "confirm"), {}),
        # The pin went with that add: the next confirm previews again.
        _call(5, "skills_add", words("acme/skills", "confirm"), {}),
        _call(6, "skills_add", words("acme/skills", "extra", "confirm"), {}),
    )
    by_id = {r["id"]: r for r in replies}
    (listed,) = by_id[2]["result"]["tools"]
    assert listed["name"] == "skills_add"
    first = _result(by_id[3])
    assert first["type"] == "final" and first["added"] is False
    assert "Nothing was added yet" in first["answer"]
    assert link.SECURITY_WARNING in first["answer"]
    added = _result(by_id[4])
    assert added["added"] is True and "Added 1 skill(s)" in added["answer"]
    assert adds == [("acme/skills", False, pin)]
    assert _result(by_id[5])["added"] is False
    assert previews == ["acme/skills", "acme/skills"]
    assert _result(by_id[6])["type"] == "error"


SEES_CHAT_PY = '''
from gaia.agents.base.tools import tool
from gaia.skills.context import current


@tool
def what_was_said() -> dict:
    """What the agent says the chat holds."""
    agent = current().agent
    seen = getattr(agent, "seen_sources", None)
    return {
        "request": getattr(agent, "_original_user_input", None),
        "seen": None if seen is None else [list(s) for s in seen()],
    }
'''


def test_a_skill_sees_the_chat_only_when_gaiacpp_sends_it(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    skill = tmp_path / "skills" / "facts"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        SKILL_MD.replace("name: notes", "name: facts")
        .replace("read_note", "what_was_said")
        .replace("          file_path: {type: string, required: true}\n", "")
        .replace("        parameters:\n", ""),
        encoding="utf-8",
    )
    (skill / "tools.py").write_text(SEES_CHAT_PY, encoding="utf-8")
    folders = {"gaia/allowed_paths": [str(tmp_path)]}
    chat = {
        **folders,
        "gaia/request": "Make a deck on Q3 revenue of $4.2M",
        "gaia/seen_sources": [
            ["user", {}, "Make a deck on Q3 revenue of $4.2M"],
            ["file_read", {"path": "q3.csv"}, "revenue,4.2"],
        ],
    }
    replies = _exchange(
        ToolHost(skill, "user"),
        _init(),
        _call(2, "what_was_said", {}, chat),
        # Not sent again: the next call sees none, not the last call's.
        _call(3, "what_was_said", {}, folders),
        _call(4, "what_was_said", {}, {**folders, "gaia/seen_sources": [["user"]]}),
    )
    by_id = {r["id"]: r for r in replies}
    seen = _result(by_id[2])
    assert seen["request"] == "Make a deck on Q3 revenue of $4.2M"
    assert seen["seen"][1] == ["file_read", {"path": "q3.csv"}, "revenue,4.2"]
    assert _result(by_id[3]) == {"request": None, "seen": None}
    assert "gaia/seen_sources" in _result(by_id[4])["error"]


def test_slide_decks_checks_a_decks_figures_against_the_chat_gaiacpp_sends(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    skill = REPO / "hub" / "skills" / "slide-decks"
    request = "Make a one-slide deck on our revenue"
    markdown = "## Revenue\n- Revenue reached $7.7M this year"

    def build(rid, said):
        return _call(
            rid,
            "build_deck_from_markdown",
            {"markdown": markdown, "output_path": str(tmp_path / f"deck{rid}.pptx")},
            {
                "gaia/allowed_paths": [str(tmp_path)],
                "gaia/request": request,
                "gaia/seen_sources": [["user", {}, request], *said],
            },
        )

    replies = _exchange(
        ToolHost(skill, "agent-bundled"),
        _init(),
        build(2, []),
        build(3, [["file_read", {"path": "sales.csv"}, "year,revenue_musd\n2026,7.7"]]),
    )
    by_id = {r["id"]: r for r in replies}
    unsourced = json.dumps(_result(by_id[2]))
    sourced = json.dumps(_result(by_id[3]))
    assert "in nothing the user said or a tool" in unsourced and "7.7" in unsourced
    assert "in nothing the user said or a tool" not in sourced, sourced[:800]
