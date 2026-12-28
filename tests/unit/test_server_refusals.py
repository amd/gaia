# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tools that wait for a command to finish refuse to start a server, and name dev_server.

A small model asked to "launch the page" ran ``python3 -m http.server`` and a
``serve_forever`` script through tools that wait for the command to end, so the
turn hung for minutes and the folder was served to the whole network.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.agents.base.tools import get_tool_metadata
from gaia.agents.tools import shell_tools
from gaia.agents.tools.shell_tools import ShellToolsMixin
from gaia.browser import dev_servers
from gaia.browser.dev_servers import server_in_command, server_in_python

# gaiacpp runs these too (cpp/tests/test_dev_servers.cpp).
REPO = Path(__file__).resolve().parents[2]
_SHARED = json.loads(
    (REPO / "tests/fixtures/dev_server_commands.json").read_text(encoding="utf-8")
)

SHELL_SERVERS = [
    *_SHARED["servers"],
    # gaiacpp lets a server go to the background; this shell refuses it.
    "NODE_ENV=development nohup npm run dev &",
]

NOT_SERVERS = _SHARED["not_servers"]


@pytest.mark.parametrize("command", SHELL_SERVERS)
def test_a_server_command_line_is_recognised(command):
    assert server_in_command(command) is not None


@pytest.mark.parametrize("command", NOT_SERVERS)
def test_a_command_that_only_mentions_a_server_word_is_not(command):
    assert server_in_command(command) is None


def test_the_folder_a_server_would_serve_is_read_from_the_line():
    assert Path(
        server_in_command('cd "a b" && cd site && python3 -m http.server').folder
    ) == Path("a b", "site")
    assert server_in_command("python3 -m http.server -d out").folder == "out"


PYTHON_SERVERS = [
    *_SHARED["python_servers"],
    # gaiacpp waits for the call that serves: making a server alone ends at once.
    "from http.server import HTTPServer\nHTTPServer(('', 8000), H)",
    "from http.server import ThreadingHTTPServer\nThreadingHTTPServer(('', 8000), H)",
]

NOT_PYTHON_SERVERS = _SHARED["not_python_servers"]


@pytest.mark.parametrize("source", PYTHON_SERVERS)
def test_python_that_serves_forever_is_recognised(source):
    assert server_in_python(source) is not None


@pytest.mark.parametrize("source", NOT_PYTHON_SERVERS)
def test_ordinary_python_is_not(source):
    assert server_in_python(source) is None


# ------------------------------------------------------------- run_shell_command


class _Host(ShellToolsMixin):
    """A shell host; ``offered`` stands in for a chat open in GAIA desktop."""

    def __init__(self, offered: bool):
        self._browser_pane_attached = offered


@pytest.fixture
def no_process(monkeypatch):
    ran = []

    def fake_run_step(step, cwd, timeout, granted, waiter=None, bypass=False):
        ran.append(step.text)
        import subprocess

        return subprocess.CompletedProcess(step.text, 0, "hi\n", "")

    monkeypatch.setattr(shell_tools, "_run_step", fake_run_step)
    return ran


def _shell(offered: bool):
    host = _Host(offered)
    host.register_shell_tools()
    return host, get_tool_metadata("run_shell_command")["function"]


def test_run_shell_command_refuses_a_server_and_names_dev_server(no_process, tmp_path):
    host, run = _shell(offered=True)
    result = run(command="python3 -m http.server 8000", working_directory=str(tmp_path))
    assert result["status"] == "error"
    assert no_process == []
    folder = str(tmp_path.resolve())
    assert f'dev_server(action="start", project="{folder}")' in result["error"]
    assert 'load_skill("browser-pane")' in result["error"]


def test_the_refusal_comes_before_the_approval_prompt(tmp_path):
    host, _run = _shell(offered=True)
    refusal = host.policy_refusal_for_call(
        "run_shell_command",
        {"command": "npm run dev", "working_directory": str(tmp_path)},
    )
    assert refusal is not None and "dev_server" in refusal["error"]


@pytest.mark.parametrize(
    ("platform", "os_name", "suggest_timeout"),
    [("linux", "posix", True), ("darwin", "posix", False), ("win32", "nt", False)],
)
def test_a_package_script_that_ends_has_a_way_to_run(
    platform, os_name, suggest_timeout, monkeypatch
):
    monkeypatch.setattr(dev_servers, "os", SimpleNamespace(name=os_name))
    monkeypatch.setattr(dev_servers, "sys", SimpleNamespace(platform=platform))
    found = dev_servers.server_in_command("npm start")
    refusal = dev_servers.server_refusal(found.what, None, False)
    assert "which usually keeps running" in refusal and "never exits" not in refusal
    assert ("timeout 120" in refusal) == suggest_timeout


def test_gaiacpp_knows_the_same_script_names():
    source = (REPO / "cpp/agents/gaiacpp/dev_servers.cpp").read_text(encoding="utf-8")
    listed = re.search(r"SERVER_SCRIPT_PARTS in dev_servers\.py(.*?)};", source, re.S)
    assert tuple(re.findall(r'"(\w+)"', listed[1])) == dev_servers.SERVER_SCRIPT_PARTS


def test_outside_gaia_desktop_the_refusal_says_to_ask_the_user(no_process, tmp_path):
    _host, run = _shell(offered=False)
    result = run(command="npx serve .", working_directory=str(tmp_path))
    assert result["status"] == "error"
    assert "Ask the user to run the server" in result["error"]
    assert "dev_server" not in result["error"]
    assert no_process == []


def test_an_ordinary_command_still_runs(no_process, tmp_path):
    _host, run = _shell(offered=True)
    result = run(command="echo hi", working_directory=str(tmp_path))
    assert result["status"] == "success", result
    assert no_process == ["echo hi"]
