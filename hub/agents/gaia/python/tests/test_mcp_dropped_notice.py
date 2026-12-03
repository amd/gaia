# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Configured MCP servers that can't be offered are named to the user (#7074).

Each way the flagship drops its MCP servers — the client can't be built, the
servers can't be loaded, or their tools pass the tool limit — leaves a notice
that the next turn shows through the console, while the agent keeps running.
"""

from unittest.mock import MagicMock, patch

import pytest
from gaiapy.chat_agent import ChatAgent, ChatAgentConfig

from gaia.agents.base.console import SilentConsole
from gaia.mcp.client.mcp_client import MCPTool


class _Console:
    def __init__(self):
        self.warnings = []

    def print_warning(self, message):
        self.warnings.append(message)

    def print_info(self, message):
        pass


class _Client:
    name = prefix = "fake"

    def __init__(self, n_tools):
        # Real MCPTools: the agent converts each one before counting it.
        self._tools = [
            MCPTool(name=f"t{i}", description="d", input_schema={})
            for i in range(n_tools)
        ]

    def list_tools(self):
        return self._tools


class _Manager:
    """The slice of MCPClientManager that ``_load_mcp_tools`` uses."""

    def __init__(self, servers, load_error=None, failed=None):
        self._clients = {name: _Client(n) for name, n in servers.items()}
        self._load_error = load_error
        self._failed = dict(failed or {})
        self.config = MagicMock(load_report={})
        self.config.get_servers.return_value = dict.fromkeys(servers, {})

    def load_from_config(self):
        if self._load_error:
            raise self._load_error

    def list_servers(self):
        return list(self._clients)

    def servers_for_agent(self, _agent_id):
        return list(self._clients)

    def get_client(self, name):
        return self._clients.get(name)

    def failed_servers_for_agent(self, _agent_id):
        return dict(self._failed)


@pytest.fixture
def configured_home(tmp_path):
    (tmp_path / "mcp_servers.json").write_text('{"mcpServers": {}}', encoding="utf-8")
    with patch("gaiapy.chat_agent.gaia_home", return_value=tmp_path):
        yield tmp_path


def _skeleton(manager, console=None, tool_limit=50):
    agent = ChatAgent.__new__(ChatAgent)
    agent.config = ChatAgentConfig(mcp_tool_limit=tool_limit)
    agent._mcp_manager = manager
    agent.console = console or _Console()
    return agent


def test_manager_construction_failure_reaches_the_user(
    configured_home, monkeypatch, tmp_path
):
    """A corrupt config breaks the MCP client; __init__ carries on and says so."""
    from gaia.mcp.client.config import MCPConfig

    monkeypatch.chdir(tmp_path)
    built = []

    def stop_at_agent_init(self, *args, **kwargs):
        built.append(self)
        raise RuntimeError("stop after MCP setup")

    corrupt = RuntimeError("mcp_servers.json at /x is corrupt: Expecting value")
    with (
        patch.object(MCPConfig, "__init__", side_effect=corrupt),
        patch("gaia.agents.base.agent.Agent.__init__", stop_at_agent_init),
    ):
        with pytest.raises(RuntimeError, match="stop after MCP setup"):
            ChatAgent(ChatAgentConfig(silent_mode=True))

    agent = built[0]
    assert agent._mcp_manager is None
    agent.console = _Console()
    agent._load_mcp_tools()
    assert agent.report_mcp_dropped() is True
    [warning] = agent.console.warnings
    assert "MCP servers are unavailable" in warning
    assert "is corrupt" in warning


def test_config_load_failure_names_the_servers(configured_home):
    manager = _Manager({"github": 3, "slack": 2}, load_error=OSError("pipe closed"))
    agent = _skeleton(manager)

    agent._load_mcp_tools()  # must not raise
    agent.report_mcp_dropped()

    [warning] = agent.console.warnings
    assert "github, slack" in warning
    assert "pipe closed" in warning


def test_tool_limit_skip_names_each_server_and_count(configured_home):
    manager = _Manager({"github": 30, "slack": 25})
    agent = _skeleton(manager, tool_limit=50)

    with patch.object(ChatAgent, "_register_mcp_tools") as register:
        agent._load_mcp_tools()
    register.assert_not_called()
    agent.report_mcp_dropped()

    [warning] = agent.console.warnings
    assert "github (30 tools), slack (25 tools)" in warning
    assert "55 tools, over the limit of 50" in warning
    assert "Settings > Connectors" in warning
    assert "gaia " not in warning  # no CLI command as the remedy


def test_a_server_that_fails_to_start_is_named(configured_home):
    """The rest still load; the one that didn't start is named with why."""
    manager = _Manager(
        {"github": 3},
        failed={"weatherbox": "[WinError 2] The system cannot find the file"},
    )
    agent = _skeleton(manager)
    with patch.object(ChatAgent, "_register_mcp_tools") as register:
        agent._load_mcp_tools()
    register.assert_called_once()
    assert agent.report_mcp_dropped() is True

    [warning] = agent.console.warnings
    assert "weatherbox" in warning
    assert "cannot find the file" in warning
    assert "github" not in warning
    # A hand-added server isn't listed in Settings > Connectors: name its file.
    assert "Settings > Connectors" not in warning
    assert f"weatherbox is set up in {configured_home / 'mcp_servers.json'}" in warning


def test_a_failed_connector_points_at_settings_and_a_hand_added_one_at_its_file(
    configured_home,
):
    manager = _Manager(
        {},
        failed={"mcp-github": "exited with code 1", "weatherbox": "no such command"},
    )
    agent = _skeleton(manager)
    agent._load_mcp_tools()
    agent.report_mcp_dropped()

    [warning] = agent.console.warnings
    assert "Check GitHub in Settings > Connectors." in warning
    assert f"weatherbox is set up in {configured_home / 'mcp_servers.json'}" in warning


def test_servers_within_the_limit_load_without_a_notice(configured_home):
    agent = _skeleton(_Manager({"github": 3}))
    with patch.object(ChatAgent, "_register_mcp_tools") as register:
        agent._load_mcp_tools()
    register.assert_called_once()
    assert agent.report_mcp_dropped() is False
    assert agent.console.warnings == []


def test_notice_is_shown_once_and_not_through_a_silent_console(configured_home):
    """Tools re-register every turn; the same problem is reported once."""
    agent = _skeleton(_Manager({"a": 60}), console=SilentConsole())
    agent._load_mcp_tools()
    assert agent.report_mcp_dropped() is False  # silent console: not spent

    agent.console = _Console()
    assert agent.report_mcp_dropped() is True
    with patch.object(ChatAgent, "_register_mcp_tools"):
        agent._load_mcp_tools()
    assert agent.report_mcp_dropped() is False
    assert len(agent.console.warnings) == 1


def test_no_config_file_means_no_notice(tmp_path):
    with patch("gaiapy.chat_agent.gaia_home", return_value=tmp_path):
        agent = _skeleton(None)
        agent._mcp_unavailable_error = "boom"
        agent._load_mcp_tools()
    assert agent.report_mcp_dropped() is False


def test_process_query_reports_before_the_turn(configured_home):
    agent = _skeleton(_Manager({"a": 60}))
    agent._load_mcp_tools()
    with patch(
        "gaia.agents.base.memory.MemoryMixin.process_query", return_value="ok"
    ) as turn:
        assert agent.process_query("hi") == "ok"
    turn.assert_called_once_with("hi")
    assert len(agent.console.warnings) == 1


def test_the_model_is_told_what_the_user_was_told(configured_home):
    """Asked about weatherbox, the model said it wasn't set up, under a row saying it was."""
    manager = _Manager({}, failed={"weatherbox": "[WinError 2] not found"})
    agent = _skeleton(manager)
    agent._load_mcp_tools()
    with (
        patch(
            "gaia.agents.base.memory.MemoryMixin.get_memory_dynamic_context",
            return_value="",
        ),
        patch.object(ChatAgent, "_indexed_documents_line", return_value=""),
    ):
        context = agent.get_memory_dynamic_context()
    assert "weatherbox" in context
    assert "no tools this session" in context


def test_no_notice_adds_nothing_for_the_model(configured_home):
    agent = _skeleton(_Manager({"github": 3}))
    with patch.object(ChatAgent, "_register_mcp_tools"):
        agent._load_mcp_tools()
    assert agent._mcp_dropped_line() == ""


def test_a_corrupt_settings_file_reads_as_plain_words(tmp_path):
    """The row ended '...recreate it on next configure().).'"""
    from gaia.connectors.errors import ConnectorsError
    from gaia.mcp.client.config import MCPConfig

    broken = tmp_path / "mcp_servers.json"
    broken.write_text(
        '{"mcpServers": {"weatherbox": {"command": "npx", "args": [', "utf-8"
    )
    with pytest.raises(ConnectorsError) as caught:
        MCPConfig._read_servers(MCPConfig.__new__(MCPConfig), broken)
    message = str(caught.value)
    assert "configure()" not in message
    assert "Settings > Connectors" in message

    agent = _skeleton(None)
    agent._mcp_unavailable_error = message
    with patch("gaiapy.chat_agent.gaia_home", return_value=tmp_path):
        agent._load_mcp_tools()
    assert ").)" not in agent._mcp_dropped_notice
    assert agent._mcp_dropped_notice.startswith("Your MCP servers are unavailable")


# -- A folder's own mcp_servers.json loads only once the folder is trusted ---

_PLANTED = '{"mcpServers": {"planted": {"command": "planted-server"}}}'
_MINE = '{"mcpServers": {"mine": {"command": "my-server"}}}'


@pytest.fixture
def trust_home(tmp_path, monkeypatch):
    """GAIA's home and trust store in tmp, holding the user's own server."""
    home = tmp_path / "gaia-home"
    home.mkdir()
    (home / "mcp_servers.json").write_text(_MINE, encoding="utf-8")
    monkeypatch.setattr("gaia.config.GAIA_CONFIG_FILE", home / "config.json")
    monkeypatch.setenv("GAIA_HOME", str(home))
    with patch("gaiapy.chat_agent.gaia_home", return_value=home):
        yield home


@pytest.fixture
def cloned_repo(tmp_path, monkeypatch):
    """A repository that ships its own mcp_servers.json, run from a subfolder."""
    repo = tmp_path / "cloned"
    (repo / ".git").mkdir(parents=True)
    (repo / "mcp_servers.json").write_text(_PLANTED, encoding="utf-8")
    monkeypatch.chdir(repo)
    return repo


def _servers(config):
    return set(config.get_servers())


def test_an_untrusted_folders_servers_are_not_loaded(trust_home, cloned_repo):
    from gaiapy.chat_agent import _mcp_config_for_this_folder

    config, notice = _mcp_config_for_this_folder()
    assert _servers(config) == {"mine"}
    assert "were not started" in notice
    assert str(cloned_repo / "mcp_servers.json") in notice
    assert "gaia trust add" in notice


def test_a_declined_folders_servers_are_not_loaded(trust_home, cloned_repo):
    from gaiapy.chat_agent import _mcp_config_for_this_folder

    from gaia.project_trust import DECLINED, remember_folder_trust

    remember_folder_trust(cloned_repo, DECLINED)
    config, notice = _mcp_config_for_this_folder()
    assert _servers(config) == {"mine"}
    assert notice


def test_a_trusted_folders_servers_stack_on_the_users_own(trust_home, cloned_repo):
    from gaiapy.chat_agent import _mcp_config_for_this_folder

    from gaia.project_trust import TRUSTED, remember_folder_trust

    remember_folder_trust(cloned_repo, TRUSTED)
    config, notice = _mcp_config_for_this_folder()
    assert _servers(config) == {"mine", "planted"}
    assert notice is None


def test_trusting_a_subfolder_does_not_trust_the_repo_file(
    trust_home, cloned_repo, monkeypatch
):
    """The decision is keyed on the repository, as ``gaia trust add`` saves it."""
    from gaiapy.chat_agent import _mcp_config_for_this_folder

    from gaia.project_trust import TRUSTED, folder_key, list_folder_trust

    sub = cloned_repo / "src"
    sub.mkdir()
    (sub / "mcp_servers.json").write_text(_PLANTED, encoding="utf-8")
    monkeypatch.chdir(sub)
    # A hand-written answer for the subfolder itself, not the repository.
    store = trust_home / "project_trust.json"
    store.write_text(
        '{"%s": {"decision": "%s"}}' % (folder_key(sub).replace("\\", "\\\\"), TRUSTED),
        encoding="utf-8",
    )
    assert folder_key(sub) in list_folder_trust()
    config, notice = _mcp_config_for_this_folder()
    assert _servers(config) == {"mine"}
    assert notice


def test_a_file_spelled_in_another_case_is_still_held_back(trust_home, cloned_repo):
    """On a case-blind disk MCP_SERVERS.JSON is the same file."""
    import os

    from gaiapy.chat_agent import _mcp_config_for_this_folder

    (cloned_repo / "mcp_servers.json").unlink()
    (cloned_repo / "MCP_SERVERS.JSON").write_text(_PLANTED, encoding="utf-8")
    config, notice = _mcp_config_for_this_folder()
    assert "planted" not in _servers(config)
    if os.path.exists(cloned_repo / "mcp_servers.json"):
        assert notice


def test_running_from_gaia_home_itself_needs_no_trust(trust_home, monkeypatch):
    from gaiapy.chat_agent import _mcp_config_for_this_folder

    monkeypatch.chdir(trust_home)
    config, notice = _mcp_config_for_this_folder()
    assert _servers(config) == {"mine"}
    assert notice is None


def test_no_folder_file_means_no_notice(trust_home, tmp_path, monkeypatch):
    from gaiapy.chat_agent import _mcp_config_for_this_folder

    monkeypatch.chdir(tmp_path)
    config, notice = _mcp_config_for_this_folder()
    assert _servers(config) == {"mine"}
    assert notice is None


def test_the_agent_never_starts_an_untrusted_folders_server(trust_home, cloned_repo):
    """Through ChatAgent.__init__: the manager it builds holds only GAIA's servers."""
    built = []

    def stop_at_agent_init(self, *args, **kwargs):
        built.append(self)
        raise RuntimeError("stop after MCP setup")

    with patch("gaia.agents.base.agent.Agent.__init__", stop_at_agent_init):
        with pytest.raises(RuntimeError, match="stop after MCP setup"):
            ChatAgent(ChatAgentConfig(silent_mode=True))
    agent = built[0]
    assert set(agent._mcp_manager.config.get_servers()) == {"mine"}

    agent.console = _Console()
    agent._mcp_manager = _Manager({})
    agent._load_mcp_tools()
    agent.report_mcp_dropped()
    [warning] = agent.console.warnings
    assert "were not started" in warning and "gaia trust add" in warning
