# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The agent's commands in GAIA desktop's terminal (Phase 2 of
docs/plans/desktop-terminal.mdx): what the shell tool hands the terminal, what it
makes of the answers, the tools that act on a command left running, and the
client that reaches the terminal over GAIA desktop's bridge
(``gaia.agents.tools.desktop_terminal``)."""

import os
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from gaia.agents.base.tools import get_tool_metadata
from gaia.agents.tools import desktop_terminal, shell_tools
from gaia.agents.tools.desktop_terminal import (
    DesktopTerminal,
    LiveRun,
    TerminalOutcome,
    TerminalRunFailed,
)
from gaia.agents.tools.shell_tools import TERMINAL_TOOLS, ShellToolsMixin
from gaia.browser._pane_bridge import DISCOVERY_ENV

from .browser_pane_fake import FakeBridge, fixture

# The client tests talk to a fake GAIA desktop bridge over loopback HTTP.
pytestmark = pytest.mark.allow_network


def ended(output="ok\n", exit_code=0):
    return TerminalOutcome(output=output, exit_code=exit_code)


def running(output="", last_line=""):
    return TerminalOutcome(output=output, running=True, last_line=last_line)


def stopped(output=""):
    return TerminalOutcome(output=output, stopped=True)


class _Terminal:
    """GAIA desktop's terminal, scripted, recording what it was asked."""

    def __init__(self, answer=None, attached=True, live=None):
        self.attached = attached
        self.live = live
        self.answer = answer if answer is not None else ended()
        self.specs = []
        self.backgrounds = []
        self.reads = []
        self.read_answers = []
        self.sent = []
        self.send_answer = running()
        self.stops = 0
        self.reveals = 0

    def start(self, spec, timeout, cancelled, background_after=None):
        self.specs.append(spec)
        self.backgrounds.append(background_after)
        # A list answers one step each.
        answer = self.answer.pop(0) if isinstance(self.answer, list) else self.answer
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def read(self, wait, cancelled):
        self.reads.append(wait)
        answer = self.read_answers.pop(0) if self.read_answers else running()
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def send(self, data, cancelled):
        self.sent.append(data)
        return self.send_answer

    def stop(self):
        self.stops += 1
        return stopped("partial\n")

    def reveal(self):
        self.reveals += 1


class _Host(ShellToolsMixin):
    def __init__(self, session_id="chat-1"):
        self.console = SimpleNamespace(cancelled=threading.Event())
        self.config = SimpleNamespace(ui_session_id=session_id)


@pytest.fixture
def terminal(monkeypatch, tmp_path_factory):
    """The terminal ``DesktopTerminal.find`` returns, and the chats it was asked about."""
    if os.name != "nt":
        # A program goes to the terminal as an absolute path, so it must exist: these
        # tests run `git` whether or not this machine has it.
        stubs = tmp_path_factory.mktemp("bin")
        (stubs / "git").write_text("#!/bin/sh\n")
        (stubs / "git").chmod(0o755)
        monkeypatch.setenv("PATH", f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}")
    term = _Terminal()
    asked = []

    def locate(session_id):
        asked.append(session_id)
        return (term if session_id else None), ""

    monkeypatch.setattr(DesktopTerminal, "locate", staticmethod(locate))
    term.asked = asked
    return term


def _run(command, **kwargs):
    host = _Host()
    host.register_shell_tools()
    fn = get_tool_metadata("run_shell_command")["function"]
    return fn(command, **kwargs)


def _tool(name, session_id="chat-1"):
    return _Host(session_id).terminal_tool_entries()[name]["function"]


@pytest.fixture
def no_hidden_process(monkeypatch):
    """Fail the test if a step is started as a hidden process."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("the step ran as a hidden process, not in the terminal")

    monkeypatch.setattr(shell_tools.subprocess, "Popen", refuse)


class TestWhatTheTerminalIsAsked:
    def test_a_step_goes_to_the_terminal_with_the_tools_own_command_line(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = ended("hello\n")
        result = _run("echo hello", working_directory=str(tmp_path))

        assert result["status"] == "success"
        assert result["stdout"] == "hello\n"
        assert result["stderr"] == ""
        assert result["return_code"] == 0
        assert terminal.asked == ["chat-1"]
        (spec,) = terminal.specs
        assert spec["cwd"] == str(tmp_path)
        assert spec["display"] == "echo hello"
        if os.name == "nt":
            comspec = shell_tools._cmd_exe_command()[0]
            assert spec["file"] == comspec
            # The launcher the hidden path uses, minus the program in front.
            assert f'"{comspec}" {spec["args"]}' == (
                shell_tools._cmd_exe_launch("echo hello", {})[0]
            )
            assert "chcp.com" in spec["args"]
            assert spec["env"]["GAIA_SHELL_COMMAND"] == '"echo hello"'
        else:
            # Absolute: GAIA desktop would look a bare name up on its own PATH.
            assert os.path.isabs(spec["file"])
            assert os.path.basename(spec["file"]) == "echo"
            assert spec["args"] == ["hello"]

    def test_only_what_the_command_adds_to_the_environment_is_sent(
        self, terminal, no_hidden_process, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("USERS_OWN_SECRET", "do-not-send")
        _run("echo hello", working_directory=str(tmp_path))
        env = terminal.specs[0]["env"]
        assert "USERS_OWN_SECRET" not in env
        assert not any(name.upper() == "PATH" for name in env)
        # Only what GAIA adds for this command, never a copy of what this PC already has.
        assert all(
            os.environ.get(name) != value
            for name, value in env.items()
            if name not in shell_tools._ALWAYS_SENT
        )
        assert "GAIA_MODEL_BROKER_TOKEN" not in env

    def test_what_gaia_sets_on_every_command_is_sent_even_if_this_process_has_it(
        self, monkeypatch
    ):
        # A sidecar started by an agent already carries the marker; GAIA desktop does not.
        monkeypatch.setenv("GAIA_AGENT_CHILD", "1")
        monkeypatch.setenv("PYTHONUTF8", "1")
        env = shell_tools._segment_env({})
        spec = shell_tools._terminal_spec("git", [], env, "/w", "x")
        assert spec["env"]["GAIA_AGENT_CHILD"] == "1"
        assert spec["env"]["PYTHONUTF8"] == "1"

    def test_the_marker_gaia_always_sends_is_the_one_the_human_only_guard_reads(self):
        from gaia.skills.human_only import AGENT_CHILD_ENV

        assert AGENT_CHILD_ENV in shell_tools._ALWAYS_SENT

    def test_a_program_goes_to_the_terminal_as_an_absolute_path(self, tmp_path):
        tool = tmp_path / "bin" / ("tool.exe" if os.name == "nt" else "tool")
        tool.parent.mkdir()
        tool.write_text("")
        tool.chmod(0o755)
        env = {"PATH": str(tool.parent)}
        found = shell_tools._terminal_program("tool", str(tmp_path), env)
        assert os.path.normcase(found) == os.path.normcase(str(tool))
        # A path spelling is from the command's folder, not GAIA desktop's.
        relative = os.path.join("bin", tool.name)
        assert shell_tools._terminal_program(relative, str(tmp_path), env) == str(tool)
        with pytest.raises(FileNotFoundError, match="not found on PATH"):
            shell_tools._terminal_program("no-such-tool-x", str(tmp_path), env)

    def test_git_may_ask_for_a_sign_in_where_the_user_can_type(
        self, terminal, no_hidden_process, tmp_path, monkeypatch
    ):
        monkeypatch.delenv("GIT_TERMINAL_PROMPT", raising=False)
        _run("git status", working_directory=str(tmp_path))
        assert "GIT_TERMINAL_PROMPT" not in terminal.specs[0]["env"]
        # The hidden path still turns the prompt off: nobody can type there.
        assert shell_tools._segment_env({})["GIT_TERMINAL_PROMPT"] == "0"

    def test_a_command_or_user_that_turned_git_prompts_off_keeps_it_off(
        self, monkeypatch
    ):
        env = {"GIT_TERMINAL_PROMPT": "0"}
        own = shell_tools._terminal_spec("git", [], env, "/w", "x", own_env=env)
        assert own["env"]["GIT_TERMINAL_PROMPT"] == "0"
        monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
        # The user's own setting reaches the terminal from this PC's environment.
        users = shell_tools._terminal_spec("git", [], env, "/w", "x")
        assert "GIT_TERMINAL_PROMPT" not in users["env"]

    def test_a_read_run_unasked_keeps_its_own_folder_off_path(self):
        spec = shell_tools._terminal_spec(
            "git", ["status"], {}, "/w", "git status", absolute_path_only=True
        )
        assert spec["path_absolute_only"] is True
        plain = shell_tools._terminal_spec("git", [], {}, "/w", "x")
        assert plain["path_absolute_only"] is False

    def test_what_gaia_put_in_front_of_path_is_sent_as_a_prepend(self):
        base = os.environ.get("PATH", "")
        front = os.pathsep.join(["/opt/gaia/bin", "/opt/other"])
        spec = shell_tools._terminal_spec(
            "git",
            ["status"],
            {"PATH": f"{front}{os.pathsep}{base}", "X": "1"},
            "/w",
            "git status",
        )
        assert spec["path_prepend"] == ["/opt/gaia/bin", "/opt/other"]
        assert spec["env"]["X"] == "1"
        assert set(spec["env"]) <= {"X", *shell_tools._NO_PAGER}
        assert spec["file"] == "git" and spec["args"] == ["status"]

    def test_each_step_of_a_line_is_its_own_run_and_the_line_keeps_its_logic(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = ended("", 1)
        result = _run("git status && git log", working_directory=str(tmp_path))
        # The first step failed, so `&&` skipped the second, as a shell would.
        assert [spec["display"] for spec in terminal.specs] == ["git status"]
        assert result["return_code"] == 1
        assert result["has_errors"] is True

    def test_only_the_last_step_of_a_line_may_be_left_running(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = ended("")
        _run("git status && git log", working_directory=str(tmp_path))
        assert terminal.backgrounds == [None, shell_tools.TERMINAL_BACKGROUND_SECONDS]


class TestWhenTheTerminalIsNotUsed:
    def test_with_no_desktop_terminal_the_step_runs_hidden(self, monkeypatch, tmp_path):
        monkeypatch.setattr(DesktopTerminal, "find", staticmethod(lambda _s: None))
        result = _run("echo hello", working_directory=str(tmp_path))
        assert result["status"] == "success"
        assert "hello" in result["stdout"]

    def test_a_chat_that_is_not_open_in_the_window_runs_hidden(
        self, terminal, tmp_path
    ):
        terminal.attached = False
        result = _run("echo hello", working_directory=str(tmp_path))
        assert terminal.specs == []
        assert "hello" in result["stdout"]

    def test_a_polling_loop_stays_out_of_the_terminal(self, terminal):
        host = _Host()
        host._shell_polling = True
        assert host._terminal_runner() is None
        assert terminal.asked == []

    def test_an_agent_with_no_chat_never_asks_for_a_terminal(self, monkeypatch):
        calls = []
        monkeypatch.setattr(desktop_terminal, "discover", lambda: calls.append(1))
        assert _Host(session_id=None)._terminal_runner() is None
        assert calls == []


class TestHowARunEnds:
    def test_a_timeout_reports_what_the_command_had_printed(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = subprocess.TimeoutExpired("sleep", 30, output="half done\n")
        result = _run("git status", working_directory=str(tmp_path))
        assert result["timed_out"] is True
        assert result["stdout"] == "half done\n"
        assert "timed out" in result["error"]

    def test_a_stop_reports_the_command_as_stopped_with_its_partial_output(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = stopped("partial\n")
        result = _run("git status", working_directory=str(tmp_path))
        assert result["cancelled"] is True
        assert result["stdout"] == "partial\n"
        assert "stopped" in result["error"]

    def test_a_terminal_that_cannot_start_the_command_is_an_error_not_a_quiet_fallback(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = TerminalRunFailed(
            "GAIA desktop's terminal could not do that: that folder doesn't exist."
        )
        result = _run("git status", working_directory=str(tmp_path))
        assert result["status"] == "error"
        assert "could not do that" in str(result)

    def test_a_refusal_after_a_step_ran_still_reports_that_step(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = [
            ended("committed\n"),
            TerminalRunFailed("This chat is not the one open in GAIA desktop."),
        ]
        result = _run("git status && git log", working_directory=str(tmp_path))
        assert result["status"] == "error"
        assert "'git log' did not start" in result["error"]
        # The first step ran: the model must not be told nothing did.
        assert result["steps"] == [{"command": "git status", "return_code": 0}]
        assert result["stdout"] == "committed\n"
        assert result.get("executed", True) is True

    def test_a_command_that_started_and_then_lost_its_terminal_is_not_reported_unrun(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = TerminalRunFailed(
            "The command started in GAIA's terminal, but its state is now unknown: "
            "GAIA desktop's terminal did not answer.",
            "unreachable",
            started=True,
        )
        result = _run("git status", working_directory=str(tmp_path))
        assert result["status"] == "error"
        assert result.get("executed", True) is True
        assert result["steps"] == [{"command": "git status", "state": "unknown"}]
        assert "did not start" not in result["error"]

    def test_a_pager_cannot_wait_in_the_terminal(self, monkeypatch):
        for name in shell_tools._NO_PAGER:
            monkeypatch.delenv(name, raising=False)
        spec = shell_tools._terminal_spec("git", ["log"], {}, "/w", "git log")
        assert all(spec["env"][name] == "cat" for name in shell_tools._NO_PAGER)
        # The user's own choice stands.
        monkeypatch.setenv("GIT_PAGER", "delta")
        spec = shell_tools._terminal_spec("git", ["log"], {}, "/w", "git log")
        assert "GIT_PAGER" not in spec["env"]

    def test_a_program_is_never_taken_from_the_current_folder(
        self, tmp_path, monkeypatch
    ):
        here = tmp_path / "work"
        here.mkdir()
        (here / ("tool.exe" if os.name == "nt" else "tool")).write_text("")
        monkeypatch.chdir(here)
        with pytest.raises(FileNotFoundError):
            shell_tools._terminal_program("tool", str(here), {"PATH": ""})

    def test_a_command_still_going_is_reported_as_running_with_what_to_do_next(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = running("Receiving objects: 12%\n", "Proceed? [y/N]")
        result = _run("git status", working_directory=str(tmp_path))
        assert result["status"] == "running"
        assert result["running"] is True
        assert result["stdout"] == "Receiving objects: 12%\n"
        assert result["waiting_at"] == "Proceed? [y/N]"
        for tool in TERMINAL_TOOLS:
            assert tool in result["hint"]
        assert terminal.reveals == 0
        # Not a failure: the agent loop must not treat it as one.
        from gaia.agents.base.tool_outcome import tool_result_failed

        assert tool_result_failed(result) is False

    def test_a_command_waiting_for_a_password_opens_the_terminal_for_the_user(
        self, terminal, no_hidden_process, tmp_path
    ):
        terminal.answer = running("", "Password for 'https://github.com':")
        result = _run("git status", working_directory=str(tmp_path))
        assert result["status"] == "running"
        assert terminal.reveals == 1
        assert "does not type" in result["hint"]
        assert "waiting for them" in result["hint"]


class TestTheToolsForARunningCommand:
    def test_they_refuse_plainly_with_no_terminal_or_nothing_running(
        self, monkeypatch, terminal
    ):
        for name in TERMINAL_TOOLS:
            args = ("y",) if name == "send_terminal_input" else ()
            nothing = _tool(name)(*args)
            assert nothing["status"] == "error"
            assert "No command is running" in nothing["error"]
        monkeypatch.setattr(
            DesktopTerminal, "locate", staticmethod(lambda _s: (None, ""))
        )
        for name in TERMINAL_TOOLS:
            args = ("y",) if name == "send_terminal_input" else ()
            no_terminal = _tool(name)(*args)
            assert "not serving this chat" in no_terminal["error"]
        # A desktop app that does not answer is not "nothing running": the state is unknown.
        monkeypatch.setattr(
            DesktopTerminal, "locate", staticmethod(lambda _s: (None, "timed out."))
        )
        for name in TERMINAL_TOOLS:
            args = ("y",) if name == "send_terminal_input" else ()
            unknown = _tool(name)(*args)
            assert "state of any command running in it is unknown" in unknown["error"]

    def test_a_command_past_its_time_limit_is_reported_as_timed_out(self, terminal):
        terminal.live = LiveRun("t1", "npm test", 3.0)
        terminal.read_answers = [
            TerminalOutcome("last lines\n", None, True, False, "", timed_out=True)
        ]
        result = _tool("read_terminal")()
        assert result["status"] == "error" and result["timed_out"] is True
        assert "time limit" in result["error"]
        assert result["stdout"] == "last lines\n"

    def test_read_waits_and_reports_running_then_the_exit(self, terminal):
        terminal.live = LiveRun("t1", "npm install", 3.0)
        terminal.read_answers = [running("added 10\n"), ended("added 200\n", 0)]
        read = _tool("read_terminal")

        first = read(45)
        assert first["status"] == "running" and first["stdout"] == "added 10\n"
        assert first["command"] == "npm install"
        second = read()
        assert second["status"] == "success" and second["return_code"] == 0
        assert second["running"] is False
        assert terminal.reads == [45.0, float(shell_tools.TERMINAL_BACKGROUND_SECONDS)]

    def test_read_caps_its_wait_and_rejects_a_wait_that_is_not_a_number(self, terminal):
        terminal.live = LiveRun("t1", "npm install", 3.0)
        read = _tool("read_terminal")
        read(100000)
        assert terminal.reads == [float(shell_tools.TERMINAL_READ_MAX_SECONDS)]
        assert "must be a number" in read("soon")["error"]

    def test_a_failed_exit_is_an_error_with_its_code(self, terminal):
        terminal.live = LiveRun("t1", "npm test", 3.0)
        terminal.read_answers = [ended("1 failed\n", 2)]
        result = _tool("read_terminal")()
        assert result["status"] == "error"
        assert result["return_code"] == 2 and result["has_errors"] is True

    def test_send_types_the_text_and_enter_and_returns_what_came_next(self, terminal):
        terminal.live = LiveRun("t1", "apt install x", 3.0)
        terminal.read_answers = [running("Need 3 MB.\n", "Proceed? [y/N]")]
        terminal.send_answer = running("Unpacking...\n")
        result = _tool("send_terminal_input")("y")
        assert terminal.sent == ["y\r"]
        assert terminal.reads == [0]
        assert result["status"] == "running"
        assert result["stdout"] == "Need 3 MB.\nUnpacking...\n"

    def test_send_can_type_without_enter_and_press_enter_alone(self, terminal):
        terminal.live = LiveRun("t1", "x", 3.0)
        send = _tool("send_terminal_input")
        send("q", press_enter=False)
        send("")
        assert terminal.sent == ["q", "\r"]

    def test_send_never_answers_a_prompt_for_a_secret_and_shows_the_user_where(
        self, terminal
    ):
        for prompt in (
            "Password:",
            "Enter passphrase for key '/home/me/.ssh/id_ed25519':",
            "Verification code:",
            "? Paste your authentication token:",
            "Enter PIN for card:",
        ):
            terminal.live = LiveRun("t1", "gh auth login", 3.0)
            terminal.read_answers = [running("", prompt)]
            terminal.sent.clear()
            result = _tool("send_terminal_input")("hunter2")
            assert terminal.sent == [], prompt
            assert result["status"] == "error"
            assert "does not type" in result["error"]
            assert "waiting for them" in result["error"]
        assert terminal.reveals == 5

    def test_send_refuses_control_characters_line_breaks_and_overlong_text(
        self, terminal
    ):
        terminal.live = LiveRun("t1", "x", 3.0)
        send = _tool("send_terminal_input")
        for text in (
            "y\nrm -rf /",
            "y\rrm -rf /",
            "a\x1b[2J",
            "a\tb",
            "a\x03",
            "a b",
            "a\u0085b",
            "x" * 2001,
            None,
            7,
        ):
            assert send(text)["status"] == "error", repr(text)
        assert send("", press_enter=False)["status"] == "error"
        assert terminal.sent == []

    def test_send_refuses_text_that_would_be_refused_as_a_command(
        self, terminal, monkeypatch
    ):
        monkeypatch.setattr(shell_tools.shutil, "which", lambda name: f"/bin/{name}")
        terminal.live = LiveRun("t1", "bash", 3.0)
        host = _Host()
        send = host.terminal_tool_entries()["send_terminal_input"]["function"]
        refused = {"status": "error", "tier": "refuse", "error": "no"}
        host._line_verdict = lambda text, cwd=None: (refused, [])
        result = send("gh auth token")
        assert result["status"] == "error" and "refused" in result["error"]
        assert terminal.sent == []

    def test_an_answer_that_names_no_program_is_not_judged_as_a_command(
        self, terminal, monkeypatch
    ):
        monkeypatch.setattr(shell_tools.shutil, "which", lambda name: None)
        terminal.live = LiveRun("t1", "apt install x", 3.0)
        terminal.read_answers = [running("", "Proceed? [y/N]")]
        host = _Host()
        judged = []
        host._line_verdict = lambda text, cwd=None: judged.append(text) or (None, [])
        host.terminal_tool_entries()["send_terminal_input"]["function"]("y")
        assert judged == [] and terminal.sent == ["y\r"]

    def test_send_reports_the_end_when_the_command_already_finished(self, terminal):
        terminal.live = LiveRun("t1", "x", 3.0)
        terminal.read_answers = [ended("done\n", 0)]
        result = _tool("send_terminal_input")("y")
        assert terminal.sent == []
        assert result["status"] == "success" and result["running"] is False

    def test_into_a_shell_or_interpreter_gaia_types_only_short_answers(self, terminal):
        terminal.live = LiveRun("t1", "python", 3.0)
        result = _tool("send_terminal_input")("import os; os.system('del x')")
        assert result["status"] == "error" and "only short answers" in result["error"]
        assert result["executed"] is False
        assert terminal.sent == []
        # A plain answer to a script's question is still typed.
        terminal.live = LiveRun("t1", "python ask.py", 3.0)
        terminal.read_answers = [running("", "Proceed? [y/N] ")]
        assert _tool("send_terminal_input")("y")["status"] != "error"
        assert terminal.sent == ["y\r"]

    def test_full_access_types_anything_into_a_shell(self, terminal):
        terminal.live = LiveRun("t1", "C:\\Windows\\System32\\cmd.exe /k", 3.0)
        terminal.read_answers = [running("", "C:\\> ")]
        host = _Host()
        host.console.full_access = True
        send = host.terminal_tool_entries()["send_terminal_input"]["function"]
        send("git log --oneline -5")
        assert terminal.sent == ["git log --oneline -5\r"]

    def test_which_programs_run_typed_lines_as_commands(self):
        for line in (
            "python",
            "C:\\Python312\\python.exe -i",
            "ssh me@host",
            "psql db",
            "bash",
        ):
            assert shell_tools._runs_typed_commands(line), line
        for line in ("npm init", "git clone x", "pytest -x"):
            assert not shell_tools._runs_typed_commands(line), line

    def test_outside_full_access_only_answers_are_typed_never_short_commands(
        self, terminal
    ):
        terminal.live = LiveRun("t1", "pwsh -NoLogo", 3.0)
        for text in ("Restart-Computer", "Stop-Computer", "exit", "ls"):
            refused = _tool("send_terminal_input")(text)
            assert "only short answers" in refused["error"], text
        assert terminal.sent == []
        for answer in ("y", "No", "12", ""):
            terminal.read_answers = [running("", "Choose [1-3]: ")]
            assert _tool("send_terminal_input")(answer)["status"] != "error", answer

    def test_a_shell_is_found_behind_a_launcher_or_a_quoted_path(self):
        for line in (
            "uv run python",
            "npx tsx",
            "env bash",
            '"C:\\Program Files\\Python312\\python.exe"',
            "git log --stat | less",
        ):
            assert shell_tools._runs_typed_commands(line), line

    def test_a_secret_asked_after_an_answer_is_handed_to_the_user(self, terminal):
        terminal.live = LiveRun("t1", "python setup.py", 3.0)
        terminal.read_answers = [running("", "Continue? [y/N] ")]
        terminal.send_answer = running("ok y\n", "Password: ")
        result = _tool("send_terminal_input")("y")
        assert terminal.sent == ["y\r"]
        assert terminal.reveals == 1
        assert result["waiting_at"] == "Password:"
        assert "does not type passwords" in result["hint"]
        assert "terminal is open" in result["hint"]

    def test_stop_reports_the_command_as_stopped_with_what_it_printed(self, terminal):
        terminal.live = LiveRun("t1", "npm run dev", 3.0)
        result = _tool("stop_terminal_command")()
        assert terminal.stops == 1
        assert result["stopped"] is True and result["stdout"] == "partial\n"
        # GAIA asked for the stop: a success, not an error to recover from.
        assert result["status"] == "success" and result["has_errors"] is False
        assert "error" not in result and "cancelled" not in result

    def test_a_terminal_that_went_away_is_an_error_that_says_so(self, terminal):
        terminal.live = LiveRun("t1", "x", 3.0)
        terminal.read_answers = [
            TerminalRunFailed("GAIA desktop's terminal did not answer.")
        ]
        result = _tool("read_terminal")()
        assert result["status"] == "error"
        assert "did not answer" in result["error"]

    def test_typing_asks_first_and_reading_and_stopping_do_not(self):
        entries = _Host().terminal_tool_entries()
        assert set(entries) == set(TERMINAL_TOOLS)
        assert entries["send_terminal_input"]["requires_confirmation"] is True
        assert entries["read_terminal"]["requires_confirmation"] is False
        assert entries["stop_terminal_command"]["requires_confirmation"] is False


class TestTheToolsAreOfferedOnlyWithATerminal:
    def _agent(self, find):
        from gaia.agents.base.agent import Agent

        class _Agent(ShellToolsMixin):
            _sync_terminal_tools = Agent._sync_terminal_tools

            def __init__(self):
                self.config = SimpleNamespace(ui_session_id="chat-1")
                self._tool_overrides = {}
                self._instance_tools = {"run_shell_command": {}}
                self._active_tool_filter = None
                self.applied = []

            @property
            def _tools_registry(self):
                return self._instance_tools

            def _apply_tool_filter(self, tool_filter):
                self.applied.append(tool_filter)

        agent = _Agent()
        agent._desktop_terminal = lambda: (find(), "")
        return agent

    def test_absent_without_a_terminal_and_the_prompt_is_left_alone(self):
        agent = self._agent(lambda: None)
        agent._sync_terminal_tools()
        assert not set(TERMINAL_TOOLS) & set(agent._tools_registry)
        assert agent.applied == []

    def test_present_with_one_and_removed_when_it_is_gone(self):
        term = _Terminal(attached=True)
        current = {"term": term}
        agent = self._agent(lambda: current["term"])
        agent._sync_terminal_tools()
        assert set(TERMINAL_TOOLS) <= set(agent._tools_registry)
        assert agent.applied == [None]
        # A second turn with the same window changes nothing.
        agent._sync_terminal_tools()
        assert agent.applied == [None]

        current["term"] = None
        agent._sync_terminal_tools()
        assert not set(TERMINAL_TOOLS) & set(agent._tools_registry)
        assert agent.applied == [None, None]

    def test_kept_while_a_command_it_started_runs_after_the_user_switched_chats(self):
        agent = self._agent(
            lambda: _Terminal(attached=False, live=LiveRun("t1", "x", 3))
        )
        agent._sync_terminal_tools()
        assert set(TERMINAL_TOOLS) <= set(agent._tools_registry)
        agent._desktop_terminal = lambda: (_Terminal(attached=False, live=None), "")
        agent._sync_terminal_tools()
        assert not set(TERMINAL_TOOLS) & set(agent._tools_registry)

    def test_kept_while_the_desktop_app_does_not_answer(self):
        agent = self._agent(lambda: _Terminal(attached=True))
        agent._sync_terminal_tools()
        # Not answering is not gone: a command may still run there.
        agent._desktop_terminal = lambda: (None, "did not answer")
        agent._sync_terminal_tools()
        assert set(TERMINAL_TOOLS) <= set(agent._tools_registry)

    def test_a_dynamic_tool_list_admits_and_drops_them_through_its_loader(self):
        current = {"term": _Terminal(attached=True)}
        agent = self._agent(lambda: current["term"])
        agent._active_tool_filter = ["run_shell_command"]
        loader = MagicMock()
        loader.admit_tools.return_value = ["run_shell_command", *TERMINAL_TOOLS]
        loader.remove_tools.return_value = ["run_shell_command"]
        agent.tool_loader = loader
        agent._sync_terminal_tools()
        assert agent.applied == [["run_shell_command", *TERMINAL_TOOLS]]
        current["term"] = None
        agent._sync_terminal_tools()
        assert agent.applied[-1] == ["run_shell_command"]


# ── the client, against a bridge over real loopback HTTP ─────────────────


class _Desktop:
    """GAIA desktop's terminal op, scripted: a run that prints, then ends."""

    def __init__(self, fake):
        self.fake = fake
        self.enabled = True
        self.attached = True
        self.live = None
        self.reads = []
        self.script = []
        fake.replies["terminal"] = self.answer

    def answer(self, body):
        op = body["op"]
        if op == "status":
            live = None
            if self.live:
                live = {"runId": self.live, "display": "git status", "seconds": 2.0}
            return {"enabled": self.enabled, "attached": self.attached, "liveRun": live}
        if op == "run":
            self.live = "t7"
            return {"runId": "t7"}
        if op == "read":
            self.reads.append(body["waitMs"])
            return self.script.pop(0) if self.script else self._reply("", None, True)
        if op == "input":
            return {"typed": True}
        if op == "stop":
            self.live = None
            return self._reply("cut\n", None, False, stopped=True)
        return {"revealed": True}

    @staticmethod
    def _reply(output, exit_code, run, stopped=False, last=""):
        return {
            "output": output,
            "exitCode": exit_code,
            "running": run,
            "stopped": stopped,
            "lastLine": last,
        }


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    fake = FakeBridge()
    path = tmp_path / "run" / "browser-pane.json"
    monkeypatch.setenv(DISCOVERY_ENV, str(path))
    fake.write_discovery(path)
    desk = _Desktop(fake)
    yield desk
    fake.close()


def _found(desk, session="chat-1"):
    term = DesktopTerminal.find(session)
    assert term is not None
    term._read_slice = 0.01
    term._input_settle = 0.01
    return term


NEVER = lambda: False  # noqa: E731


def _spec(display="x"):
    """A step's spec as ``_terminal_spec`` builds it, from the shared wire fixture."""
    wire = fixture("requests.json")["terminal_run"]["spec"]
    return {
        "file": wire["file"],
        "args": wire["args"],
        "env": wire["env"],
        "path_prepend": wire["pathPrepend"],
        "path_absolute_only": wire["pathAbsoluteOnly"],
        "cwd": wire["cwd"],
        "display": display,
    }


class TestFindingTheTerminal:
    def test_found_with_the_token_and_the_chat(self, desktop):
        term = _found(desktop)
        assert term.attached is True and term.live is None
        hello, status = desktop.fake.requests
        assert hello["op"] == "hello"
        assert status["body"] == fixture("requests.json")["terminal_status"]
        assert status["headers"]["Authorization"].startswith("Bearer ")

    def test_none_with_no_desktop_app_no_chat_or_the_switch_off(
        self, desktop, tmp_path, monkeypatch
    ):
        assert DesktopTerminal.find(None) is None
        desktop.enabled = False
        assert DesktopTerminal.find("chat-1") is None
        monkeypatch.setenv(DISCOVERY_ENV, str(tmp_path / "nowhere.json"))
        assert DesktopTerminal.find("chat-1") is None

    def test_none_from_a_desktop_app_without_the_terminal_op(self, desktop):
        hello = fixture("hello.json")
        hello["ops"] = [op for op in hello["ops"] if op != "terminal"]
        desktop.fake.replies["hello"] = hello
        assert DesktopTerminal.find("chat-1") is None
        assert [r["op"] for r in desktop.fake.requests] == ["hello"]

    def test_a_desktop_app_that_does_not_answer_is_named_not_used(
        self, desktop, caplog
    ):
        desktop.fake.close()
        with caplog.at_level("WARNING"):
            term, problem = DesktopTerminal.locate("chat-1")
        assert term is None and "did not answer" in problem
        assert "did not answer" in caplog.text

    def test_an_unreadable_discovery_file_is_named_not_raised(
        self, tmp_path, monkeypatch
    ):
        broken = tmp_path / "browser-pane.json"
        broken.write_text("{not json")
        monkeypatch.setenv(DISCOVERY_ENV, str(broken))
        term, problem = DesktopTerminal.locate("chat-1")
        assert term is None and "discovery file" in problem

    def test_a_command_is_not_run_out_of_sight_when_the_terminal_did_not_answer(
        self, no_hidden_process, tmp_path, monkeypatch
    ):
        # One of this chat's commands may be running there: running it hidden could run it twice.
        monkeypatch.setattr(
            DesktopTerminal,
            "locate",
            staticmethod(lambda _id: (None, "GAIA desktop's terminal did not answer.")),
        )
        result = _run("git status", working_directory=str(tmp_path))
        assert result["status"] == "error"
        assert result["executed"] is False
        assert "nothing was run" in result["error"]

    def test_a_running_command_is_found_as_the_chats_live_run(self, desktop):
        desktop.live = "t3"
        assert _found(desktop).live == LiveRun("t3", "git status", 2.0)


class TestTheClient:
    def test_a_command_waiting_at_a_question_is_handed_back_at_once(
        self, desktop, monkeypatch
    ):
        monkeypatch.setattr(desktop_terminal, "PROMPT_QUIET_SECONDS", 0.05)
        term = _found(desktop)
        asking = _Desktop._reply("", None, True, last="Proceed? [y/N]")
        desktop.script = [asking] * 200
        started = time.monotonic()
        outcome = term.start(_spec(), 300, NEVER, background_after=30)
        # Not the 30 s wait: GAIA gets the question to answer.
        assert time.monotonic() - started < 5
        assert outcome.running and outcome.last_line == "Proceed? [y/N]"

    def test_steady_output_is_not_taken_for_a_question(self, desktop, monkeypatch):
        monkeypatch.setattr(desktop_terminal, "PROMPT_QUIET_SECONDS", 0.05)
        term = _found(desktop)
        desktop.script = [
            _Desktop._reply(f"tick {i}\n", None, True) for i in range(30)
        ] + [_Desktop._reply("", 0, False)]
        outcome = term.start(_spec(), 300, NEVER, background_after=30)
        assert not outcome.running and outcome.output.count("tick") == 30

    def test_a_read_ends_early_only_on_a_new_question(self, desktop, monkeypatch):
        monkeypatch.setattr(desktop_terminal, "PROMPT_QUIET_SECONDS", 0.05)
        term = _found(desktop)
        term.live = LiveRun("t1", "x", 1.0)
        # The user is typing a password: the same prompt, no output. The read waits it out.
        desktop.script = [_Desktop._reply("", None, True, last="Password:")] * 40
        started = time.monotonic()
        term.read(0.3, NEVER)
        assert time.monotonic() - started >= 0.25
        # A new question appears mid-read: it comes back at once.
        desktop.script = [
            _Desktop._reply("ok\n", None, True, last="Continue? [y/N]")
        ] + [_Desktop._reply("", None, True, last="Continue? [y/N]")] * 400
        started = time.monotonic()
        outcome = term.read(10, NEVER)
        assert time.monotonic() - started < 5
        assert outcome.last_line == "Continue? [y/N]"

    def test_a_failure_after_the_start_is_marked_started(self, desktop, monkeypatch):
        term = _found(desktop)

        def lost(*_args, **_kwargs):
            raise TerminalRunFailed("GAIA desktop's terminal did not answer.")

        monkeypatch.setattr(term, "_read", lost)
        wire = fixture("requests.json")["terminal_run"]["spec"]
        with pytest.raises(TerminalRunFailed) as caught:
            term.start(_spec(), wire["timeoutSeconds"], NEVER)
        assert caught.value.started is True
        assert "started in GAIA's terminal" in str(caught.value)

    def test_run_sends_the_shared_request_shape_and_reads_to_the_end(self, desktop):
        term = _found(desktop)
        desktop.script = [
            _Desktop._reply("a\n", None, True),
            _Desktop._reply("b\n", 0, False),
        ]
        wire = fixture("requests.json")["terminal_run"]["spec"]
        outcome = term.start(_spec(wire["display"]), wire["timeoutSeconds"], NEVER)
        assert outcome == TerminalOutcome("a\nb\n", 0)
        run = desktop.fake.last("terminal")
        assert set(fixture("requests.json")["terminal_read"]) == set(run["body"])
        sent = [
            r["body"] for r in desktop.fake.requests if r["body"].get("op") == "run"
        ]
        assert sent == [fixture("requests.json")["terminal_run"]]

    def test_a_command_still_going_after_its_first_wait_is_returned_running(
        self, desktop
    ):
        term = _found(desktop)
        outcome = term.start(_spec(), 60, NEVER, background_after=0.05)
        assert outcome.running is True
        assert all(ms <= 1000 for ms in desktop.reads)

    def test_a_stop_in_the_chat_stops_the_command(self, desktop):
        term = _found(desktop)
        stop = threading.Event()
        threading.Timer(0.05, stop.set).start()
        outcome = term.start(_spec(), 60, stop.is_set)
        assert outcome.stopped is True and outcome.output.endswith("cut\n")
        assert desktop.fake.last("terminal")["body"]["op"] == "stop"

    def test_a_time_limit_stops_the_command_and_raises_with_its_output(self, desktop):
        term = _found(desktop)
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            term.start(_spec(), 0.05, NEVER)
        assert caught.value.output.endswith("cut\n")

    def test_read_send_and_stop_act_on_the_live_run(self, desktop):
        desktop.live = "t3"
        term = _found(desktop)
        desktop.script = [_Desktop._reply("done\n", 0, False)]
        assert term.read(5, NEVER) == TerminalOutcome("done\n", 0)
        desktop.script = [_Desktop._reply("ok\n", None, True)]
        assert term.send("y\r", NEVER).output == "ok\n"
        typed = [
            r["body"] for r in desktop.fake.requests if r["body"].get("op") == "input"
        ]
        assert typed == [
            {"sessionId": "chat-1", "op": "input", "runId": "t3", "data": "y\r"}
        ]
        assert term.stop().stopped is True

    def test_refusals_become_errors_that_say_what_to_do(self, desktop):
        term = _found(desktop)
        for code, words in (
            ("terminal_busy", "still running"),
            ("not_in_desktop", "switch back to this chat"),
            ("secret_prompt", "does not type"),
            ("person_only", "only the user"),
            ("no_such_run", "no longer running"),
        ):
            desktop.fake.replies["terminal"] = (
                409,
                {
                    "error": {
                        "code": code,
                        "message": "'x' is still running",
                        "data": {},
                    }
                },
            )
            with pytest.raises(TerminalRunFailed, match=words) as caught:
                term.start(_spec(), 5, NEVER)
            assert caught.value.code == code

    def test_a_bridge_that_goes_away_mid_command_is_an_error_not_a_hang(self, desktop):
        term = _found(desktop)
        desktop.fake.close()
        with pytest.raises(TerminalRunFailed, match="did not answer"):
            term.start(_spec(), 5, NEVER)

    def test_the_token_is_never_sent_through_a_proxy(self, desktop, monkeypatch):
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
        assert _found(desktop).attached is True
