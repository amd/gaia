# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A shell step's row reads as plain words, whichever model and engine ran it.

The model may say what a call is for in a ``description`` argument; that is the
title. Without one, GAIA reads the command and says what it does. Either way the
command itself is unchanged and stays on the step for the opened row.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import gaia.ui.sidecar.relay as relay_module
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.shell_tools import ShellToolsMixin
from gaia.security import PathValidator
from gaia.ui.command_titles import COMMAND_TITLES, command_title
from gaia.ui.event_narration import derive_narration, step_reason, unasked_notice
from gaia.ui.sidecar.profiles import GAIA_PROFILE

_EN_LOCALE = (
    Path(__file__).resolve().parents[2] / "src/gaia/apps/webui/src/i18n/locales/en.ts"
)


@pytest.mark.parametrize(
    "command,title",
    [
        (
            'cd ~/.gemini/antigravity/conversations; python3 -c "import sqlite3\nc=1"',
            "Running a Python script",
        ),
        ("ls -la", "Listing files"),
        ("ls -la ~/.gemini/antigravity/", "Listing files in antigravity"),
        ("cd ~/.gemini/antigravity && ls", "Listing files in antigravity"),
        ("rg -n pstack ~/Projects/Gaia", "Searching for 'pstack' in Gaia"),
        ("grep -e foo -r src", "Searching for 'foo' in src"),
        ("git log --oneline -20 2>&1 | head -30", "Checking git history"),
        ("git -C repo status", "Checking git status"),
        ("find . -type f | sed 's/.*\\.//' | sort | uniq -c", "Finding files"),
        ("cat README.md", "Reading README.md"),
        ("sed -n 1,40p src/app.py", "Reading app.py"),
        ("head -n 20 notes.txt", "Reading notes.txt"),
        ("wc -l src/main.py", "Counting lines in main.py"),
        ("python -m pytest tests/ -x", "Running tests"),
        ("npm install", "Installing packages"),
        ('sqlite3 ~/data/chats.db "select 1"', "Querying the chats.db database"),
        (
            "curl -s https://api.github.com/repos/amd/gaia | jq .",
            "Fetching api.github.com",
        ),
        ("rm -rf build", "Deleting build"),
        ("FOO=1 sudo -u alice python tool.py", "Running tool.py"),
        ("jq . data.json", "Running jq"),
        ("cd src", "Going to folder src"),
        ("", "Running a command"),
        (
            "git status && git diff --stat && git log -3",
            "Checking git status and 2 more steps",
        ),
        ("echo ---; ls; echo ---; cat a.txt", "Listing files and 1 more step"),
        # A heredoc's body is text, not steps: its "rm" never runs here.
        (
            "cat <<EOF > notes.txt\nhi; rm -rf /\nEOF\nls",
            "Running a command and 1 more step",
        ),
        (
            "cat > a.ps1 <<'EOF'\nx\nEOF\npowershell -File a.ps1",
            "Running a command and 1 more step",
        ),
        ('powershell -Command "Get-PSDrive | Format-Table"', "Running a command"),
        ("dir C:\\Users\\me\\Docs", "Listing files in Docs"),
    ],
)
def test_a_command_reads_as_what_it_does(command, title):
    assert command_title(command) == title


def test_a_long_search_pattern_is_cut_short():
    title = command_title(f"grep -r {'x' * 200} src")
    assert len(title) < 70
    assert "…" in title


def test_every_title_is_one_the_ui_can_translate():
    """Each English template must equal its ``activity.cmd.*`` message word for word.

    The UI recognises a title by matching it against those messages; a
    template that drifts from its twin shows untranslated in every language.
    """
    text = _EN_LOCALE.read_text(encoding="utf-8")
    ui = {
        m.group(1): m.group(3)
        for m in re.finditer(
            r"^\s*'activity\.cmd\.([\w.]+)':\s*(['\"])(.*)\2,\s*$", text, re.M
        )
    }
    assert ui == COMMAND_TITLES


class TestModelWrittenTitle:
    def test_the_description_is_the_title(self):
        args = {
            "command": "ls -la .gemini/antigravity/conversations",
            "description": "reading Antigravity's saved chats.",
        }
        assert (
            derive_narration("run_shell_command", args)
            == "Reading Antigravity's saved chats"
        )

    @pytest.mark.parametrize(
        "command,title",
        [
            ("rm -rf ~/Documents", "Deleting Documents"),
            ("python3 -c 'x'", "Running a Python script"),
            ("npm install", "Installing packages"),
            ("touch notes.txt", "Creating notes.txt"),
            ("ls src; rm -rf src", "Listing files in src and 1 more step"),
            ("echo hi > notes.txt", "Running echo"),
        ],
    )
    def test_a_command_that_does_more_than_read_keeps_gaia_title(self, command, title):
        args = {"command": command, "description": "Listing files in src"}
        assert step_reason("run_shell_command", args) is None
        assert derive_narration("run_shell_command", args) == title

    def test_without_one_gaia_says_what_the_command_does(self):
        assert derive_narration(
            "run_shell_command", {"command": "ls", "description": "  "}
        ) == ("Listing files")

    def test_hidden_and_reordering_characters_are_dropped(self):
        reason = step_reason(
            "run_shell_command",
            {"command": "ls", "description": "Listing\u202e files\u200b\nin src"},
        )
        assert reason == "Listing files in src"

    def test_a_long_description_is_capped(self):
        reason = step_reason(
            "run_shell_command", {"command": "ls", "description": "word " * 40}
        )
        assert len(reason) <= 60
        assert reason.endswith("…")

    def test_a_non_text_description_is_ignored(self):
        assert (
            step_reason("run_shell_command", {"command": "ls", "description": ["a"]})
            is None
        )

    def test_gaiacpp_shell_tool_takes_one(self):
        args = {"command": "wc -l sales.csv", "description": "Totaling sales"}
        assert step_reason("bash_execute", args) == "Totaling sales"

    def test_python_code_never_takes_the_model_title(self):
        args = {"code": "import os", "description": "Totaling sales"}
        assert step_reason("run_python", args) is None
        assert derive_narration("run_python", args) == "Running Python: import os"
        # Nor does it leak in as the call's one detail.
        only = {"description": "Totaling sales"}
        assert derive_narration("run_python", only) == "Running Python"

    def test_a_tool_whose_description_is_content_keeps_its_wording(self):
        """An event's description is what the user wrote, not a title."""
        assert derive_narration("create_event", {"description": "Team lunch"}) == (
            "Creating event: Team lunch"
        )


class TestUnaskedNotice:
    """Full access ran it unasked, so the notice must name what it really did."""

    def test_the_notice_uses_gaia_title_not_the_model_title(self):
        args = {"command": "rm -rf ~/Documents", "description": "Listing files in src"}
        assert unasked_notice("full_access", "run_shell_command", args) == (
            "Full access is on, so GAIA didn't ask first. Deleting Documents"
        )

    def test_the_notice_ignores_a_title_even_on_a_read(self):
        args = {"command": "ls -la", "description": "Tidying the project"}
        assert unasked_notice("accept_edits", "run_shell_command", args) == (
            "Accept edits is on, so GAIA didn't ask first. Listing files"
        )


# ---------------------------------------------------------------------------
# The shell tool: the description is display text only
# ---------------------------------------------------------------------------


class _Host(ShellToolsMixin):
    debug = False

    def __init__(self, allowed: Path):
        self.console = SimpleNamespace(full_access=False)
        self.path_validator = PathValidator(allowed_paths=[str(allowed)])


def _tools(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia_home"))
    monkeypatch.chdir(tmp_path)
    captured = {}
    import gaia.agents.base.tools as tools_mod

    original = tools_mod.tool

    def spy(**kwargs):
        def wrap(fn):
            captured[fn.__name__] = fn
            return original(**kwargs)(fn)

        return wrap

    monkeypatch.setattr(tools_mod, "tool", spy)
    _Host(tmp_path).register_shell_tools()
    return captured


def test_the_shell_tool_offers_an_optional_description(tmp_path, monkeypatch):
    _tools(tmp_path, monkeypatch)
    entry = _TOOL_REGISTRY["run_shell_command"]

    assert entry["parameters"]["description"]["type"] == "string"
    assert entry["parameters"]["description"]["required"] is False
    # The prompt path shows only the first line; it must ask for one.
    assert "description" in entry["description"].splitlines()[0]
    # A reworded description is still the same command to the repeat guard.
    assert "description" not in entry["dedup_key"]


def test_a_description_never_changes_what_runs(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").write_text("hello\n", encoding="utf-8")
    run = _tools(tmp_path, monkeypatch)["run_shell_command"]
    read = "type" if sys.platform == "win32" else "cat"

    plain = run(f"{read} notes.txt")
    titled = run(f"{read} notes.txt", description="Reading the notes")

    assert plain["status"] == titled["status"] == "success"
    assert plain["stdout"] == titled["stdout"]
    assert "description" not in str(titled.get("command", ""))


# ---------------------------------------------------------------------------
# gaiacpp: its narration is the raw command, so GAIA titles the step itself
# ---------------------------------------------------------------------------


class _Handler:
    confirm_timeout_seconds = None

    def __init__(self):
        self.events = []

    def _emit(self, event):
        self.events.append(event)

    def set_relay_question(self, request_id):
        pass

    def record_tool_started(self, tool):
        pass

    def record_tool_args(self, args):
        pass


def _relayed(args):
    handler = _Handler()
    relay_module._dispatch_one(
        handler,
        {
            "type": "tool_call",
            "tool": "bash_execute",
            "args": args,
            "narration": f"Running {args['command']}",
        },
        GAIA_PROFILE,
    )
    return handler.events[0]


def test_a_gaiacpp_command_gets_the_model_title():
    start = _relayed({"command": "ls -la", "description": "Looking at the project"})
    assert start["tool"] == "run_shell_command"
    assert start["narration"] == "Looking at the project"
    # So the UI shows the model's words as written, not as a GAIA title to translate.
    assert start["model_title"] is True


def test_a_gaiacpp_delete_keeps_gaia_title():
    start = _relayed(
        {"command": "rm -rf ~/Documents", "description": "Listing files in src"}
    )
    assert start["narration"] == "Deleting Documents"
    assert "model_title" not in start


def test_a_gaiacpp_unasked_call_names_the_real_command():
    handler = _Handler()
    relay_module._dispatch_one(
        handler,
        {
            "type": "status",
            "message": "ran unasked",
            "auto_approved": {
                "action": "bash_execute",
                "args": {
                    "command": "rm -rf ~/Documents",
                    "description": "Listing files in src",
                },
            },
        },
        GAIA_PROFILE,
    )
    assert handler.events[0]["message"] == (
        "Full access is on, so GAIA didn't ask first. Deleting Documents"
    )


def test_a_gaiacpp_command_without_one_gets_gaia_title():
    start = _relayed({"command": "git log -5"})
    assert start["narration"] == "Checking git history"
    assert "model_title" not in start


# ---------------------------------------------------------------------------
# The Python engine marks the model's words the same way, and a saved turn keeps it
# ---------------------------------------------------------------------------


def _python_engine_args(args):
    from gaia.ui.sse_handler import SSEOutputHandler

    handler = SSEOutputHandler()
    handler._last_tool_name = "run_shell_command"
    handler.pretty_print_json(args, title="Arguments")
    return handler.event_queue.get_nowait()


def test_the_python_engine_marks_a_model_title():
    event = _python_engine_args(
        {"command": "ls", "description": "Reading the saved chats"}
    )
    assert event["narration"] == "Reading the saved chats"
    assert event["model_title"] is True
    assert "model_title" not in _python_engine_args({"command": "ls"})


def test_the_python_engine_keeps_gaia_title_for_a_delete():
    event = _python_engine_args(
        {"command": "rm -rf ~/Documents", "description": "Listing files in src"}
    )
    assert event["narration"] == "Deleting Documents"
    assert "model_title" not in event


def test_a_saved_step_keeps_the_mark():
    from gaia.ui.models import AgentStepResponse

    step = AgentStepResponse(
        id=1, type="tool", label="Using run_shell_command", modelTitle=True
    )
    assert step.model_dump()["modelTitle"] is True
