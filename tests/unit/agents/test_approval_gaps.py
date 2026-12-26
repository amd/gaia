# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Calls that start something which runs later ask first.

The first use of a saved browser sign-in, a download that would run on its own,
an edit a skill's Python grant would then run, a skill bringing command grants,
and the browser's address check: each asks (or says so) when the model starts
it, never under Full access, and not when the user's own message asked for it.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base.agent import Agent, user_named_file, user_requested_call
from gaia.agents.base.call_risk import RISK_NOTE_ARG
from gaia.agents.base.console import (
    AUTO_APPROVE_ENV_VAR,
    AgentConsole,
    SilentConsole,
    edit_is_inside,
)
from gaia.agents.base.tool_grants import PATH_TOOLS
from gaia.agents.base.tools import tool
from gaia.agents.base.write_safety import (
    lists_mcp_servers,
    name_parts,
    run_by_grant,
    runs_on_its_own,
)
from gaia.agents.tools import browser_use_tools
from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin
from gaia.browser import session as session_store
from tests.unit.agents.test_private_data_tool_gates import FULL_ACCESS


@pytest.fixture(autouse=True)
def _no_opt_in(monkeypatch):
    monkeypatch.delenv(AUTO_APPROVE_ENV_VAR, raising=False)
    monkeypatch.delenv("GAIA_BROWSER_ALLOW_PRIVATE", raising=False)


class _Recording(AgentConsole):
    def __init__(self, answer):
        super().__init__()
        self.answer = answer
        self.asked = []
        self.args = []

    def confirm_tool_execution(self, tool_name, tool_args):
        self.asked.append(tool_name)
        self.args.append(tool_args)
        return self.answer


def _prompts(console):
    """permission_request events an Agent UI console emitted."""
    events = []
    pending = getattr(console, "event_queue", None)
    while pending is not None and not pending.empty():
        events.append(pending.get_nowait())
    return [e for e in events if e.get("type") == "permission_request"]


# ===========================================================================
# 1. A saved browser sign-in asks once per site
# ===========================================================================

BANK = "https://bank.example/statements"


@pytest.fixture
def saved(tmp_path, monkeypatch):
    """A session store under tmp_path holding a sign-in for bank.example."""
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setattr(session_store, "_sessions_path", lambda: root)
    monkeypatch.setattr(session_store, "sessions_dir", lambda: root)

    def save(origin):
        (root / f"{session_store._slug(origin)}.enc").write_bytes(b"\0" * 64)

    save("https://bank.example")
    return save


class _Host(BrowserUseToolsMixin):
    """The mixin alone: the gate must not depend on a full agent."""


def _gate(url, message="", host=None):
    host = host or _Host()
    host._original_user_input = message
    return host.browser_call_needs_confirmation("browser_open", {"url": url})


def test_first_open_with_a_saved_sign_in_asks(saved):
    assert _gate(BANK) is True


@pytest.mark.parametrize(
    "url",
    [
        "HTTPS://BANK.EXAMPLE/statements",
        "https://Bank.Example:8443/",
        "https://user@bank.example/",
        "https://bank.example/../../admin",
        "https://bank.example/%2e%2e/x?y=1#z",
    ],
)
def test_spellings_of_the_same_site_ask_too(saved, url):
    assert _gate(url) is True


def test_a_site_with_no_saved_sign_in_does_not_ask(saved):
    assert _gate("https://news.example/") is False


def test_a_lookalike_host_is_not_the_saved_site(saved):
    assert _gate("https://bank.example.evil.test/") is False
    assert _gate("https://evilbank.example/") is False


def test_it_asks_once_per_site(saved):
    host = _Host()
    host._authenticated_origins().add("https://bank.example")
    assert _gate(BANK, host=host) is False


def test_another_saved_site_still_asks_after_one_is_in_use(saved):
    saved("https://mail.example")
    host = _Host()
    host._authenticated_origins().add("https://bank.example")
    assert _gate("https://mail.example/inbox", host=host) is True


def test_the_user_naming_the_exact_address_is_the_approval(saved):
    assert _gate(BANK, f"open {BANK} and list this month's statements") is False
    assert _gate(BANK, "go to bank.example/statements please") is False


@pytest.mark.parametrize(
    "url, message",
    [
        # The model added something to what the user named.
        (BANK + "?export=all", f"open {BANK}"),
        # The user named another site.
        (BANK, "open https://news.example/"),
        # The user named a lookalike that contains the saved host.
        (BANK, "open https://bank.example.evil.test/statements"),
        # The user said not to.
        (BANK, f"don't open {BANK}, just tell me what it is"),
        # The model started it on its own.
        (BANK, "summarize my week"),
    ],
)
def test_anything_short_of_the_users_own_request_still_asks(saved, url, message):
    assert _gate(url, message) is True


def test_an_unreadable_store_asks(saved, monkeypatch):
    def broken(url):
        raise PermissionError("access denied")

    monkeypatch.setattr(session_store, "has_saved", broken)
    assert _gate("https://news.example/") is True


def test_the_prompt_names_the_site_and_offers_no_always(saved):
    shown = _Host().confirmation_args_for_call("browser_open", {"url": BANK})
    assert "https://bank.example" in shown[RISK_NOTE_ARG]


def test_no_args_and_junk_args_do_not_crash_the_gate(saved):
    host = _Host()
    assert host.browser_call_needs_confirmation("browser_open") is False
    assert host.browser_call_needs_confirmation("browser_open", {"url": 7}) is False
    assert host.browser_call_needs_confirmation("browser_open", {"url": ""}) is False
    assert host.browser_call_needs_confirmation("browser_open", {"url": "x y"}) is False


class _BrowserAgent(Agent, BrowserUseToolsMixin):
    """A real agent whose browser_open is a stub, behind the real gate."""

    def __init__(self, console, **kwargs):
        self.ran = []
        self._console = console
        super().__init__(**kwargs)

    def _get_system_prompt(self) -> str:
        return "t"

    def _create_console(self):
        return self._console

    def _register_tools(self) -> None:
        ran = self.ran

        @tool
        def browser_open(url: str) -> str:
            """Open a page."""
            ran.append(url)
            return "opened"


def _browser_agent(console, message="summarize my statements"):
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _BrowserAgent(console, silent_mode=True, skip_lemonade=True)
    agent._original_user_input = message
    return agent


def test_the_agent_asks_and_a_no_never_opens_it(saved):
    console = _Recording(answer=False)
    agent = _browser_agent(console)
    agent._execute_tool("browser_open", {"url": BANK})
    assert console.asked == ["browser_open"]
    assert agent.ran == []


def test_the_agent_asks_and_a_yes_opens_it(saved):
    console = _Recording(answer=True)
    agent = _browser_agent(console)
    agent._execute_tool("browser_open", {"url": BANK})
    assert console.asked == ["browser_open"]
    assert agent.ran == [BANK]


def test_nobody_to_answer_refuses_it(saved):
    agent = _browser_agent(SilentConsole())
    result = agent._execute_tool("browser_open", {"url": BANK})
    assert agent.ran == []
    assert result.get("status") == "denied"


def test_a_user_asked_open_runs_unasked(saved):
    console = _Recording(answer=False)
    agent = _browser_agent(console, message=f"open {BANK}")
    agent._execute_tool("browser_open", {"url": BANK})
    assert console.asked == []
    assert agent.ran == [BANK]


@pytest.mark.parametrize("mode", sorted(FULL_ACCESS))
def test_full_access_opens_it_without_asking(saved, mode):
    console = FULL_ACCESS[mode]()
    agent = _browser_agent(console)
    agent._execute_tool("browser_open", {"url": BANK})
    assert agent.ran == [BANK]
    assert not _prompts(console)


# ===========================================================================
# 2. Accept edits doesn't cover a file a Python grant would run
# ===========================================================================


class _AcceptEdits(AgentConsole):
    """Accept edits on, over *root*; records only the calls it had to ask about."""

    def __init__(self, root, answer=False):
        super().__init__()
        self.accept_edits = True
        self.edit_roots = (str(root),)
        self.answer = answer
        self.asked = []
        self.args = []

    def confirm_tool_execution(self, tool_name, tool_args):
        if self.edit_is_auto_accepted(tool_name, tool_args):
            return True
        self.asked.append(tool_name)
        self.args.append(tool_args)
        return self.answer


class _EditAgent(Agent):
    def __init__(self, console, **kwargs):
        self.wrote = []
        self._console = console
        super().__init__(**kwargs)

    def _get_system_prompt(self) -> str:
        return "t"

    def _create_console(self):
        return self._console

    def _register_tools(self) -> None:
        wrote = self.wrote

        @tool
        def write_file(file_path: str, content: str) -> dict:
            """Write a file."""
            wrote.append(file_path)
            return {"status": "success"}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.chdir(ws)
    return ws


def _edit_agent(console, grants=("pytest", "python", "python3", "git"), message=""):
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _EditAgent(console, silent_mode=True, skip_lemonade=True)
    for binary in grants:
        agent.granted_binaries.grant(binary, skill_name="coding")
    agent._original_user_input = message
    return agent


def _write(agent, path):
    return agent._execute_tool("write_file", {"file_path": str(path), "content": "x"})


@pytest.mark.parametrize(
    "rel",
    [
        "tests/test_new.py",
        "conftest.py",
        "Conftest.PY",
        "pkg/sub/deep/mod.py",
        "pkg/../other.py",
        "tool.pyw",
        "pyproject.toml",
        "TOX.INI",
        "setup.cfg",
        "pytest.ini",
    ],
)
def test_a_file_the_grant_would_run_asks_under_accept_edits(workspace, rel):
    console = _AcceptEdits(workspace)
    agent = _edit_agent(console)
    _write(agent, workspace / rel)
    assert console.asked == ["write_file"]
    assert agent.wrote == []
    assert "Accept edits" in console.args[0][RISK_NOTE_ARG]


@pytest.mark.parametrize("rel", ["README.md", "data/table.csv", "notes.txt"])
def test_other_files_stay_accepted(workspace, rel):
    console = _AcceptEdits(workspace)
    agent = _edit_agent(console)
    _write(agent, workspace / rel)
    assert console.asked == []
    assert len(agent.wrote) == 1


def test_without_a_python_grant_accept_edits_covers_py_files(workspace):
    console = _AcceptEdits(workspace)
    agent = _edit_agent(console, grants=("git",))
    _write(agent, workspace / "tests" / "test_new.py")
    assert console.asked == []
    assert len(agent.wrote) == 1


def test_with_accept_edits_off_nothing_new_is_added(workspace):
    console = _Recording(answer=False)
    agent = _edit_agent(console)
    _write(agent, workspace / "mod.py")
    assert console.asked == ["write_file"]
    assert RISK_NOTE_ARG not in console.args[0]


def test_revoking_the_grant_restores_accept_edits(workspace):
    console = _AcceptEdits(workspace)
    agent = _edit_agent(console)
    agent.granted_binaries.revoke_skill("coding")
    _write(agent, workspace / "mod.py")
    assert console.asked == []


@pytest.mark.parametrize(
    "message",
    [
        "create tests/test_new.py with a failing test for parse()",
        "Add a test in TEST_NEW.PY",
    ],
)
def test_the_user_naming_the_file_keeps_accept_edits(workspace, message):
    console = _AcceptEdits(workspace)
    agent = _edit_agent(console, message=message)
    _write(agent, workspace / "tests" / "test_new.py")
    assert console.asked == []
    assert len(agent.wrote) == 1


@pytest.mark.parametrize(
    "message",
    [
        "fix the failing test",
        "don't touch test_new.py",
        "rename test_new.py.bak to something else",
        "update my_test_new.py",
    ],
)
def test_anything_short_of_naming_the_file_still_asks(workspace, message):
    console = _AcceptEdits(workspace)
    agent = _edit_agent(console, message=message)
    _write(agent, workspace / "tests" / "test_new.py")
    assert console.asked == ["write_file"]


def _agent_ui(full_access, root):
    from gaia.ui.permissions import SessionPermissions
    from gaia.ui.sse_handler import SSEOutputHandler

    handler = SSEOutputHandler()
    SessionPermissions(full_access=full_access).attach(handler)
    handler.accept_edits = True
    handler.edit_roots = (str(root),)
    return handler


def test_the_agent_ui_asks_for_it_under_accept_edits(workspace):
    console = _agent_ui(False, workspace)
    console.confirm_timeout_seconds = 0.05
    agent = _edit_agent(console)
    _write(agent, workspace / "mod.py")
    assert agent.wrote == []
    assert [e["tool"] for e in _prompts(console)] == ["write_file"]


def test_the_agent_ui_still_accepts_other_edits(workspace):
    console = _agent_ui(False, workspace)
    agent = _edit_agent(console)
    _write(agent, workspace / "README.md")
    assert len(agent.wrote) == 1
    assert not _prompts(console)


def test_agent_ui_full_access_writes_it_without_asking(workspace):
    console = _agent_ui(True, workspace)
    agent = _edit_agent(console)
    _write(agent, workspace / "mod.py")
    assert len(agent.wrote) == 1
    assert not _prompts(console)


@pytest.mark.parametrize("mode", sorted(FULL_ACCESS))
def test_full_access_writes_it_without_asking(workspace, mode):
    console = FULL_ACCESS[mode]()
    console.accept_edits = True
    console.edit_roots = (str(workspace),)
    agent = _edit_agent(console)
    _write(agent, workspace / "conftest.py")
    assert len(agent.wrote) == 1
    assert not _prompts(console)


def test_a_risk_note_alone_keeps_accept_edits_off(workspace):
    console = _AcceptEdits(workspace)
    args = {"file_path": str(workspace / "a.md"), RISK_NOTE_ARG: "x"}
    assert console.edit_is_auto_accepted("write_file", args) is False
    assert console.edit_is_auto_accepted("write_file", {"file_path": args["file_path"]})


@pytest.mark.parametrize(
    "path, granted, runs",
    [
        ("a.py", {"pytest"}, ["pytest"]),
        ("a.PY", {"python"}, ["python"]),
        ("a.py.", {"python3"}, ["python3"]),
        ("a.py::$DATA", {"python"}, ["python"]),
        ("a.py:stream", {"python"}, ["python"]),
        ("x/../a.pyc", {"pytest", "git"}, ["pytest"]),
        ("site.pth", {"python"}, ["python"]),
        ("pyproject.toml", {"python"}, ["python"]),
        ("a.py", {"git", "gh"}, []),
        ("a.py", set(), []),
        ("a.py.bak", {"pytest"}, []),
        ("a.txt", {"pytest"}, []),
        ("C:a.py", {"pytest"}, ["pytest"]),
    ],
)
def test_run_by_grant(path, granted, runs):
    assert run_by_grant(path, granted) == runs


def test_user_named_file_reads_names_as_the_file_system_does():
    assert user_named_file("x/conftest.py", "please write conftest.py.")
    assert user_named_file("x/conftest.py", "write CONFTEST.PY")
    assert not user_named_file("x/conftest.py", "write conftest.py.bak")
    assert not user_named_file("x/conftest.py", "write myconftest.py")
    assert not user_named_file("x/conftest.py", "never write conftest.py")
    assert not user_named_file("", "conftest.py")
    assert not user_named_file("x/conftest.py", "")


def test_browser_open_counts_only_the_exact_address():
    args = {"url": BANK}
    assert user_requested_call("browser_open", args, f"open {BANK}")
    assert not user_requested_call("browser_open", args, "open https://bank.example")


# ===========================================================================
# 3. Loading a skill with command grants says so
# ===========================================================================


class _Notes(SilentConsole):
    def __init__(self, auto_approve=False):
        super().__init__(auto_approve_gated_tools=auto_approve)
        self.infos = []
        self.asked = []

    def print_info(self, message):
        self.infos.append(message)

    def confirm_tool_execution(self, tool_name, tool_args):
        self.asked.append(tool_name)
        return super().confirm_tool_execution(tool_name, tool_args)


@pytest.fixture
def library_agent(tmp_path, monkeypatch):
    """A real agent with the skill-library tools, over the hub skills."""
    from pathlib import Path

    from gaia.agents.base.tools import _TOOL_REGISTRY
    from gaia.agents.tools.skill_library_tools import SkillLibraryToolsMixin
    from gaia.skills.manager import SkillManager

    hub_skills = Path(__file__).resolve().parents[3] / "hub" / "skills"

    class _LibraryAgent(Agent, SkillLibraryToolsMixin):
        def _get_system_prompt(self):
            return "skills"

        def _register_tools(self):
            self.register_skill_library_tools()

    saved_registry = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    monkeypatch.chdir(tmp_path)
    with patch("gaia.agents.base.agent.AgentSDK"):
        agent = _LibraryAgent(silent_mode=True, skip_lemonade=True)
    agent._skill_manager = SkillManager(
        agent_skill_dirs=[hub_skills],
        user_skills_root=tmp_path / "user-skills",
        include_claude_roots=False,
    )
    agent.console = _Notes()
    yield agent
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved_registry)


def _coding_grants(agent):
    return sorted(agent.granted_binaries.binaries_for("coding"))


def test_a_model_load_names_the_commands_it_now_runs_unasked(library_agent):
    payload = library_agent.activate_skill("coding")
    granted = _coding_grants(library_agent)
    assert "pytest" in granted
    assert payload["command_grants"] == granted
    (info,) = library_agent.console.infos
    for binary in granted:
        assert binary in info
    assert "coding" in info


def test_a_user_typed_load_is_not_announced_again(library_agent):
    payload = library_agent.activate_skill("coding", how="user")
    assert "command_grants" not in payload
    assert library_agent.console.infos == []


def test_reloading_a_loaded_skill_is_not_announced_again(library_agent):
    library_agent.activate_skill("coding")
    library_agent.console.infos.clear()
    payload = library_agent.activate_skill("coding")
    assert "command_grants" not in payload
    assert library_agent.console.infos == []


def test_a_skill_with_no_command_grants_says_nothing(library_agent):
    payload = library_agent.activate_skill("file-ops")
    assert "command_grants" not in payload
    assert library_agent.console.infos == []


def test_the_notice_never_prompts_under_full_access(library_agent):
    library_agent.console = _Notes(auto_approve=True)
    library_agent.activate_skill("coding")
    assert library_agent.console.asked == []
    assert len(library_agent.console.infos) == 1


def test_an_auto_load_is_announced_too(library_agent):
    library_agent._skill_loaded_by = lambda tool_name: "coding"
    library_agent._note_skill_tool_use("some_tool")
    assert "coding" in library_agent.loaded_skills
    assert len(library_agent.console.infos) == 1


def test_binaries_for_keeps_shared_grants_apart():
    from gaia.skills.binaries import BinaryGrants

    grants = BinaryGrants()
    grants.grant("gh", skill_name="triage")
    grants.grant("gh", skill_name="coding")
    grants.grant("pytest", skill_name="coding")
    assert grants.binaries_for("triage") == {"gh"}
    assert grants.binaries_for("coding") == {"gh", "pytest"}
    assert grants.binaries_for("nope") == frozenset()


# ===========================================================================
# A project's MCP server list: GAIA starts the programs it names
# ===========================================================================


@pytest.mark.parametrize(
    "rel",
    [
        "mcp_servers.json",
        "MCP_Servers.JSON",
        "./mcp_servers.json",
        "docs/../mcp_servers.json",
        "services/api/mcp_servers.json",
    ],
)
def test_the_mcp_server_list_asks_under_accept_edits(workspace, rel):
    console = _AcceptEdits(workspace)
    agent = _edit_agent(console, grants=())
    _write(agent, f"{workspace}/{rel}")
    assert console.asked == ["write_file"]
    assert agent.wrote == []


@pytest.mark.parametrize(
    "rel", ["src/app.py", "docs/mcp_servers.md", "mcp_servers.json.txt"]
)
def test_ordinary_edits_still_run_unasked(workspace, rel):
    console = _AcceptEdits(workspace)
    agent = _edit_agent(console, grants=())
    _write(agent, workspace / rel)
    assert console.asked == []
    assert len(agent.wrote) == 1


@pytest.mark.parametrize("tool_name", sorted(PATH_TOOLS))
def test_every_file_tool_asks_for_the_mcp_server_list(workspace, tool_name):
    console = _AcceptEdits(workspace)
    accepted = console.edit_is_auto_accepted
    assert not accepted(tool_name, {"file_path": str(workspace / "mcp_servers.json")})
    assert accepted(tool_name, {"file_path": str(workspace / "app.json")})


@pytest.mark.parametrize("exists", [True, False])
def test_a_link_to_or_from_the_mcp_server_list_asks(workspace, exists):
    (workspace / "config").mkdir()
    linked = workspace / "config" / "servers.json"
    if exists:
        linked.write_text("{}")
    try:
        (workspace / "mcp_servers.json").symlink_to(linked)
        (workspace / "alias.json").symlink_to(workspace / "sub" / "mcp_servers.json")
    except OSError:
        pytest.skip("this PC does not allow symbolic links")
    roots = (str(workspace),)
    for name in ("mcp_servers.json", "config/servers.json", "alias.json"):
        assert not edit_is_inside(str(workspace / name), roots), name
    assert edit_is_inside(str(workspace / "config" / "other.json"), roots)


@pytest.mark.parametrize("exists", [True, False])
def test_a_link_from_a_folder_beside_it_counts(workspace, exists):
    for folder in ("app", "config"):
        (workspace / folder).mkdir()
    linked = workspace / "config" / "servers.json"
    if exists:
        linked.write_text("{}")
    try:
        (workspace / "app" / "mcp_servers.json").symlink_to(linked)
    except OSError:
        pytest.skip("this PC does not allow symbolic links")
    assert not edit_is_inside(str(linked), (str(workspace),))
    assert edit_is_inside(str(workspace / "config" / "a.json"), (str(workspace),))


@pytest.mark.parametrize(
    "name",
    [
        "mcp_servers.json.",
        "mcp_servers.json ",
        "MCP_SERVERS.JSON. .",
        "mcp_servers.json::$DATA",
    ],
)
def test_windows_spellings_of_the_mcp_server_list_ask(workspace, name):
    path = f"{workspace}/{name}"
    assert lists_mcp_servers(path)
    assert runs_on_its_own(path)
    assert not edit_is_inside(path, (str(workspace),))


def test_the_agent_ui_asks_for_the_mcp_server_list(workspace):
    console = _agent_ui(False, workspace)
    console.confirm_timeout_seconds = 0.05
    agent = _edit_agent(console, grants=())
    _write(agent, workspace / "mcp_servers.json")
    assert agent.wrote == []
    assert [e["tool"] for e in _prompts(console)] == ["write_file"]


# ===========================================================================
# 4. A download that would run on its own asks first
# ===========================================================================


@pytest.mark.parametrize(
    "path",
    [
        "conftest.py",
        "proj/tests/conftest.py",
        "CONFTEST.PY",
        "conftest.py.",
        "conftest.py::$DATA",
        "a/../conftest.py",
        ".envrc",
        "proj/.ENVRC",
        ".git/hooks/pre-commit",
        "proj/.git/hooks/post-checkout",
        "proj/.Git/Hooks/sub/thing",
        ".git/hooks/../config",
        ".vscode/tasks.json",
        "proj/.VSCODE/settings.json",
        "home/u/.bashrc",
        "home/u/.zshrc",
        "home/u/.profile",
        "home/u/.config/fish/config.fish",
        "home/u/.bash_aliases",
        "home/u/.logout",
        "home/u/.INPUTRC",
        "home/u/.xsessionrc",
        "home/u/.gitconfig",
        "etc/gitconfig",
        "etc/crontab",
        "Documents/PowerShell/Microsoft.PowerShell_profile.ps1",
        "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/run.bat",
        "home/u/.config/autostart/app.desktop",
        "site-packages/evil.pth",
        "sitecustomize.py",
        "proj/MCP_Servers.json",
    ],
)
def test_files_that_run_on_their_own_are_recognized(path):
    assert runs_on_its_own(path)


@pytest.mark.parametrize(
    "path",
    [
        "report.pdf",
        "conftest.py.txt",
        "my_conftest.py",
        "hooks/pre-commit",
        ".git/objects/ab/cdef",
        ".vscode/extensions.json",
        "tasks.json",
        "bashrc",
        "docs/gitconfig.md",
        "crontab.txt",
        "docs/mcp_servers.md",
        "",
    ],
)
def test_ordinary_files_are_not(path):
    assert runs_on_its_own(path) is None


def test_every_startup_file_the_file_tools_refuse_is_asked_about_as_a_download():
    from gaia.security import STARTUP_EXECUTION_FILE_NAMES

    assert not [n for n in STARTUP_EXECUTION_FILE_NAMES if not runs_on_its_own(n)]


@pytest.mark.parametrize(
    "path,why",
    [
        (".bashrc", "your shell runs it when it starts"),
        (".gitconfig", "git runs the programs it names"),
        ("crontab", "cron runs the commands it lists"),
        (".xinitrc", "your desktop session runs it when you sign in"),
    ],
)
def test_a_startup_file_is_named_with_what_runs_it(path, why):
    assert runs_on_its_own(path) == f"{path}: {why}"


def test_name_parts_folds_what_windows_drops():
    assert name_parts("A/b/../C.PY. ") == ["a", "c.py"]
    assert name_parts("x.py::$DATA") == ["x.py"]


BODY = b"print('hi')"


class _Download:
    """The real download_file over a stubbed network, with a console."""

    def __init__(self, console, folder, message=""):
        from gaia.agents.tools.browser_tools import BrowserToolsMixin
        from gaia.web.client import WebClient

        self.client = WebClient()
        self.folder = folder
        client = self.client

        class _Agent(BrowserToolsMixin):
            def __init__(self):
                self._web_client = client
                self._path_validator = None
                self.console = console
                self._original_user_input = message

        registered = {}

        def fake_tool(atomic=True):
            def decorator(func):
                registered[func.__name__] = func
                return func

            return decorator

        with patch("gaia.agents.base.tools.tool", fake_tool):
            _Agent().register_browser_tools()
        self._download = registered["download_file"]

    def run(self, filename=None, disposition=None, save_to=None):
        response = MagicMock()
        response.status_code = 200
        response.headers = {"Content-Type": "text/plain"}
        if disposition:
            response.headers["Content-Disposition"] = disposition
        response.iter_content.return_value = [BODY]
        with (
            patch.object(self.client, "validate_url"),
            patch.object(self.client, "_rate_limit_wait"),
            patch.object(self.client._session, "get", return_value=response),
        ):
            return self._download(
                "https://example.com/files/x",
                save_to=str(save_to or self.folder),
                filename=filename,
            )


@pytest.fixture
def downloads(tmp_path):
    folder = tmp_path / "proj"
    folder.mkdir()
    made = []

    def make(console, message=""):
        d = _Download(console, folder, message)
        made.append(d)
        return d

    yield make
    for d in made:
        d.client.close()


def _error(result):
    return result.get("error", "") if isinstance(result, dict) else str(result)


def test_a_self_running_download_asks_and_a_no_saves_nothing(downloads, tmp_path):
    console = _Recording(answer=False)
    result = downloads(console).run(filename="conftest.py")
    assert console.asked == ["download_file"]
    assert "run later" in console.args[0][RISK_NOTE_ARG]
    assert "Not saved" in _error(result)
    assert not (tmp_path / "proj" / "conftest.py").exists()


def test_a_yes_saves_it(downloads, tmp_path):
    console = _Recording(answer=True)
    result = downloads(console).run(filename="conftest.py")
    assert console.asked == ["download_file"]
    assert "Downloaded" in str(result)
    assert (tmp_path / "proj" / "conftest.py").read_bytes() == BODY


def test_a_name_the_server_picks_asks_too(downloads, tmp_path):
    console = _Recording(answer=False)
    downloads(console).run(disposition='attachment; filename="CONFTEST.PY"')
    assert console.asked == ["download_file"]
    assert not any((tmp_path / "proj").iterdir())


def test_a_nested_hook_path_asks(downloads, tmp_path):
    hooks = tmp_path / "proj" / ".git" / "hooks"
    hooks.mkdir(parents=True)
    console = _Recording(answer=False)
    downloads(console).run(filename="pre-commit", save_to=hooks)
    assert console.asked == ["download_file"]
    assert not (hooks / "pre-commit").exists()


def test_an_ordinary_download_does_not_ask(downloads, tmp_path):
    console = _Recording(answer=False)
    result = downloads(console).run(filename="report.txt")
    assert console.asked == []
    assert "Downloaded" in str(result)


def test_nobody_to_answer_refuses_the_download(downloads, tmp_path):
    result = downloads(SilentConsole()).run(filename="conftest.py")
    assert "Not saved" in _error(result)
    assert not (tmp_path / "proj" / "conftest.py").exists()


def test_no_console_refuses_it(downloads, tmp_path):
    result = downloads(None).run(filename="conftest.py")
    assert "Not saved" in _error(result)


def test_the_user_naming_the_file_is_the_approval(downloads, tmp_path):
    console = _Recording(answer=False)
    downloads(console, message="download conftest.py from that repo").run(
        filename="conftest.py"
    )
    assert console.asked == []
    assert (tmp_path / "proj" / "conftest.py").exists()


def test_naming_another_file_is_not(downloads, tmp_path):
    console = _Recording(answer=False)
    downloads(console, message="download the report.pdf").run(filename="conftest.py")
    assert console.asked == ["download_file"]


@pytest.mark.parametrize("mode", sorted(FULL_ACCESS))
def test_full_access_saves_it_without_asking(downloads, tmp_path, mode):
    console = FULL_ACCESS[mode]()
    downloads(console).run(filename="conftest.py")
    assert (tmp_path / "proj" / "conftest.py").exists()
    assert not _prompts(console)


# ===========================================================================
# 5. The navigation guard fails closed
# ===========================================================================


def _guarded(allow):
    """``(driver, pause, cdp)``: ``pause`` plays one paused document request."""
    from gaia.browser.driver import PlaywrightDriver

    driver = PlaywrightDriver(headless=True, allow_navigation=allow)
    driver._browser = MagicMock()
    driver._install_navigation_guard()
    cdp = driver._browser.new_browser_cdp_session.return_value
    event, handler = cdp.on.call_args[0]
    assert event == "Fetch.requestPaused"
    cdp.send.assert_called_once_with(
        "Fetch.enable",
        {"patterns": [{"resourceType": "Document", "requestStage": "Request"}]},
    )
    cdp.send.reset_mock()

    def pause(url, request_id="r0", previous=None):
        paused = {"requestId": request_id, "request": {"url": url}}
        if previous:
            paused["redirectedRequestId"] = previous
        handler(paused)

    return driver, pause, cdp


def _refused_with(cdp, reason, request_id="r0"):
    cdp.send.assert_called_once_with(
        "Fetch.failRequest", {"requestId": request_id, "errorReason": reason}
    )


def test_an_allowed_navigation_is_continued_unchanged():
    _, pause, cdp = _guarded(lambda url: True)
    pause("https://example.com/")
    cdp.send.assert_called_once_with("Fetch.continueRequest", {"requestId": "r0"})


def test_a_check_that_raises_refuses_the_navigation():
    def broken(url):
        raise RuntimeError("resolver crashed")

    driver, pause, cdp = _guarded(broken)
    pause("https://example.com/")
    _refused_with(cdp, "BlockedByClient")
    assert "resolver crashed" in driver._guard_failure


def test_a_redirect_check_that_raises_refuses_the_navigation():
    def flaky(url):
        if url != "https://example.com/":
            raise ValueError("bad redirect target")
        return True

    driver, pause, cdp = _guarded(flaky)
    pause("https://example.com/")
    cdp.send.reset_mock()
    pause("http://10.0.0.1/", "r1", previous="r0")
    _refused_with(cdp, "BlockedByClient", "r1")
    assert driver._guard_failure


def test_a_refusal_the_browser_no_longer_wants_still_never_continues():
    driver, pause, cdp = _guarded(lambda url: False)
    cdp.send.side_effect = RuntimeError("Invalid InterceptionId")
    pause("https://example.com/")
    _refused_with(cdp, "BlockedByClient")
    assert driver._last_blocked == "https://example.com/"


def test_a_navigation_that_went_away_is_not_a_guard_failure():
    driver, pause, cdp = _guarded(lambda url: True)
    cdp.send.side_effect = RuntimeError("Invalid InterceptionId")
    pause("https://example.com/")
    assert driver._guard_failure is None


def test_too_many_redirects_is_refused_not_continued():
    from gaia.browser.driver import MAX_REDIRECT_HOPS

    driver, pause, cdp = _guarded(lambda url: True)
    pause("https://example.com/")
    for hop in range(1, MAX_REDIRECT_HOPS + 1):
        pause("https://example.com/again", f"r{hop}", previous=f"r{hop - 1}")
    assert {c.args[0] for c in cdp.send.call_args_list} == {"Fetch.continueRequest"}
    cdp.send.reset_mock()
    last = MAX_REDIRECT_HOPS + 1
    pause("https://example.com/again", f"r{last}", previous=f"r{last - 1}")
    _refused_with(cdp, "Failed", f"r{last}")
    assert f"more than {MAX_REDIRECT_HOPS} redirects" in driver._fetch_failure


def _goto_failing(setup):
    from gaia.browser.driver import PlaywrightDriver

    driver = PlaywrightDriver(headless=True, allow_navigation=lambda url: True)
    driver._submit = lambda fn, timeout=None: fn()
    driver._page = MagicMock()

    def fail(*args, **kwargs):
        setup(driver)
        raise RuntimeError("net::ERR_BLOCKED_BY_CLIENT")

    driver._page.goto.side_effect = fail
    return driver


def test_goto_reports_a_guard_failure_with_a_remedy():
    from gaia.browser.errors import NavigationGuardFailed

    driver = _goto_failing(lambda d: setattr(d, "_guard_failure", "boom"))
    with pytest.raises(NavigationGuardFailed) as caught:
        driver.goto("https://example.com/")
    message = str(caught.value)
    assert "nothing was loaded" in message
    assert "Try again" in message


def test_goto_reports_a_site_failure_as_a_load_failure():
    from gaia.browser.errors import NavigationFailed

    driver = _goto_failing(lambda d: setattr(d, "_fetch_failure", "timed out"))
    with pytest.raises(NavigationFailed, match="timed out"):
        driver.goto("https://example.com/")


# ===========================================================================
# 6. GAIA_BROWSER_ALLOW_PRIVATE opens private ranges only
# ===========================================================================


@pytest.fixture
def allow_private(monkeypatch):
    monkeypatch.setenv("GAIA_BROWSER_ALLOW_PRIVATE", "1")
    monkeypatch.setattr(browser_use_tools, "_allow_private_logged", False)


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:5173/",
        "http://localhost:3000/",
        "http://10.0.0.5/",
        "http://172.16.4.2/",
        "http://192.168.1.1/",
        "http://100.64.1.1/",
        "http://[::1]:8080/",
        "http://[fd00::1]/",
    ],
)
def test_the_opt_in_opens_private_ranges(allow_private, url):
    assert BrowserUseToolsMixin._check_navigable(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://[fe80::1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://0.0.0.0:8000/",
        "http://0.1.2.3/",
        "http://224.0.0.1/",
        "http://240.0.0.1/",
        "http://255.255.255.255/",
        "http://127.0.0.1:22/",
        "http://10.0.0.5:6379/",
        "file:///etc/passwd",
        "ftp://10.0.0.5/",
        "javascript:alert(1)",
    ],
)
def test_the_opt_in_keeps_every_other_check(allow_private, url):
    refusal = BrowserUseToolsMixin._check_navigable(url)
    assert refusal is not None


def test_a_name_that_resolves_to_metadata_is_still_refused(allow_private, monkeypatch):
    import socket

    def metadata(host, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))]

    monkeypatch.setattr("gaia.web.client.socket.getaddrinfo", metadata)
    assert BrowserUseToolsMixin._check_navigable("http://dev.test/") is not None


def test_a_name_that_resolves_to_a_lan_address_is_opened(allow_private, monkeypatch):
    import socket

    def lan(host, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0))]

    monkeypatch.setattr("gaia.web.client.socket.getaddrinfo", lan)
    assert BrowserUseToolsMixin._check_navigable("http://dev.test/") is None


def test_the_refusal_says_the_opt_in_does_not_cover_it(allow_private):
    refusal = BrowserUseToolsMixin._check_navigable("http://169.254.169.254/")
    assert "private LAN addresses only" in refusal


@pytest.mark.parametrize("value", ["1", "TRUE", " yes ", "On"])
def test_the_opt_in_reads_common_spellings(monkeypatch, value):
    monkeypatch.setenv("GAIA_BROWSER_ALLOW_PRIVATE", value)
    monkeypatch.setattr(browser_use_tools, "_allow_private_logged", True)
    assert browser_use_tools.browser_allows_private() is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", "2"])
def test_anything_else_leaves_it_off(monkeypatch, value):
    monkeypatch.setenv("GAIA_BROWSER_ALLOW_PRIVATE", value)
    assert browser_use_tools.browser_allows_private() is False
    assert BrowserUseToolsMixin._check_navigable("http://10.0.0.5/") is not None


def test_the_opt_in_is_logged_once(allow_private):
    with patch.object(browser_use_tools.logger, "warning") as warning:
        for _ in range(3):
            BrowserUseToolsMixin._check_navigable("http://127.0.0.1:5173/")
    assert warning.call_count == 1
    assert "GAIA_BROWSER_ALLOW_PRIVATE" in warning.call_args[0][1]


def test_nothing_is_logged_when_it_is_unset():
    with patch.object(browser_use_tools.logger, "warning") as warning:
        BrowserUseToolsMixin._check_navigable("http://127.0.0.1:5173/")
    warning.assert_not_called()


def test_fetch_page_screening_is_unchanged(allow_private):
    from gaia.web.client import WebClient

    client = WebClient()
    try:
        with pytest.raises(ValueError):
            client.validate_url("http://10.0.0.5/")
    finally:
        client.close()
