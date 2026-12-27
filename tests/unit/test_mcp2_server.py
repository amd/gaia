# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Regression tests for the mcp 2.x MCPServer API (#2940)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import patch

import pytest

try:
    from mcp.server import MCPServer
except ImportError:
    pytest.skip("mcp 2.x is required for these tests", allow_module_level=True)

from gaia import cli
from gaia.agents.base.console import SilentConsole
from gaia.agents.base.mcp_agent import MCPAgent
from gaia.mcp.agent_mcp_server import AgentMCPServer
from gaia.mcp.servers import agent_ui_mcp, tui_mcp
from gaia.mcp.servers.agent_ui_mcp import create_agent_ui_mcp
from gaia.mcp.servers.tui_mcp import create_tui_mcp


@pytest.fixture(autouse=True)
def _isolated_gaia_home(tmp_path, monkeypatch):
    """HTTP binds generate a token file in GAIA's home; keep it out of the real one."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path))
    monkeypatch.delenv("GAIA_AGENT_UI_MCP_TOKEN", raising=False)
    monkeypatch.delenv("GAIA_TUI_MCP_TOKEN", raising=False)


class _EchoAgent(MCPAgent):
    """Minimal agent that does not need a model or external service."""

    def __init__(self, **kwargs: Any):
        kwargs.setdefault("skip_lemonade", True)
        kwargs.setdefault("silent_mode", True)
        super().__init__(**kwargs)

    def _get_system_prompt(self) -> str:
        return "echo agent"

    def _create_console(self):
        return SilentConsole()

    def _register_tools(self) -> None:
        pass

    def get_mcp_tool_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "echo",
                "description": "Echo text.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            }
        ]

    def execute_mcp_tool(
        self, tool_name: str, arguments: Dict[str, Any]
    ) -> Dict[str, Any]:
        return {"tool": tool_name, "arguments": arguments}


def test_mcp2_server_import_and_construction():
    """All GAIA MCP constructors use the mcp 2.x public MCPServer class."""
    server = AgentMCPServer(agent_class=_EchoAgent)
    assert isinstance(server.mcp, MCPServer)

    with patch("requests.get") as get:
        get.return_value.raise_for_status.return_value = None
        get.return_value.json.return_value = {"mcp_memory_enabled": False}
        assert isinstance(create_agent_ui_mcp(), MCPServer)

    assert isinstance(create_tui_mcp(), MCPServer)


def test_agent_server_http_passes_host_and_port_to_run():
    """mcp 2.x receives HTTP bind settings as run kwargs, not server settings."""
    server = AgentMCPServer(agent_class=_EchoAgent, host="0.0.0.0", port=9876)
    with (
        patch.object(server, "_print_startup_info"),
        patch.object(server.mcp, "run") as run,
    ):
        server.start()

    run.assert_called_once_with(transport="streamable-http", host="0.0.0.0", port=9876)


def test_agent_ui_main_http_passes_host_and_port_to_run():
    server = MCPServer(name="test")
    with (
        patch.object(agent_ui_mcp, "create_agent_ui_mcp", return_value=server),
        patch.object(server, "run") as mcp_run,
        patch("uvicorn.run") as run,
        patch.object(
            server, "streamable_http_app", wraps=server.streamable_http_app
        ) as app,
        patch.object(
            agent_ui_mcp.sys,
            "argv",
            ["agent_ui_mcp", "--host", "127.0.0.1", "--port", "9877"],
        ),
    ):
        agent_ui_mcp.main()

    _assert_agent_ui_http_run(mcp_run, run, app, host="127.0.0.1", port=9877)


def test_agent_ui_main_refuses_a_network_bind_without_opt_in(monkeypatch):
    monkeypatch.setenv("GAIA_AGENT_UI_MCP_TOKEN", "t" * 40)
    with (
        patch.object(agent_ui_mcp, "create_agent_ui_mcp") as create,
        patch.object(
            agent_ui_mcp.sys,
            "argv",
            ["agent_ui_mcp", "--host", "0.0.0.0", "--port", "9877"],
        ),
        pytest.raises(SystemExit) as exc,
    ):
        agent_ui_mcp.main()
    assert exc.value.code == 2
    create.assert_not_called()


def _assert_agent_ui_http_run(mcp_run, run, app, host, port):
    """Bound as asked through the guarded app, and no web page can drive it."""
    mcp_run.assert_not_called()
    run.assert_called_once()
    assert run.call_args.kwargs == {"host": host, "port": port}
    app.assert_called_once()
    security = app.call_args.kwargs["transport_security"]
    assert security.enable_dns_rebinding_protection is True
    assert security.allowed_origins == []


def test_tui_main_http_serves_loopback_through_the_guarded_app():
    from gaia.mcp.servers.agent_ui_control import BearerTokenMiddleware

    server = MCPServer(name="test")
    with (
        patch.object(tui_mcp, "create_tui_mcp", return_value=server),
        patch.object(server, "run") as mcp_run,
        patch("uvicorn.run") as run,
        patch.object(
            server, "streamable_http_app", wraps=server.streamable_http_app
        ) as app,
        patch.object(
            tui_mcp.sys,
            "argv",
            ["tui_mcp", "--host", "127.0.0.1", "--port", "9878"],
        ),
    ):
        tui_mcp.main()

    _assert_agent_ui_http_run(mcp_run, run, app, host="127.0.0.1", port=9878)
    assert isinstance(run.call_args.args[0], BearerTokenMiddleware)


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.168.1.20", "my-pc.lan"])
def test_tui_main_refuses_a_network_bind(host):
    with (
        patch.object(tui_mcp, "create_tui_mcp") as create,
        patch("uvicorn.run") as run,
        patch.object(tui_mcp.sys, "argv", ["tui_mcp", "--host", host]),
        pytest.raises(SystemExit) as exc,
    ):
        tui_mcp.main()
    assert exc.value.code == 2
    create.assert_not_called()
    run.assert_not_called()


def test_cli_agent_ui_http_passes_host_and_port_to_run():
    server = MCPServer(name="test")
    args = SimpleNamespace(
        backend="http://backend", stdio=False, host="localhost", port=9879
    )
    with (
        patch(
            "gaia.mcp.servers.agent_ui_mcp.create_agent_ui_mcp",
            return_value=server,
        ),
        patch.object(server, "run") as mcp_run,
        patch("uvicorn.run") as run,
        patch.object(
            server, "streamable_http_app", wraps=server.streamable_http_app
        ) as app,
    ):
        cli.handle_mcp_serve(args)

    _assert_agent_ui_http_run(mcp_run, run, app, host="localhost", port=9879)


def test_cli_tui_http_serves_loopback_through_the_guarded_app():
    server = MCPServer(name="test")
    args = SimpleNamespace(stdio=False, host="localhost", port=9880)
    with (
        patch(
            "gaia.mcp.servers.tui_mcp.create_tui_mcp",
            return_value=server,
        ),
        patch.object(server, "run") as mcp_run,
        patch("uvicorn.run") as run,
        patch.object(
            server, "streamable_http_app", wraps=server.streamable_http_app
        ) as app,
    ):
        cli.handle_mcp_tui(args)

    _assert_agent_ui_http_run(mcp_run, run, app, host="localhost", port=9880)


def test_cli_tui_refuses_a_network_bind():
    args = SimpleNamespace(stdio=False, host="0.0.0.0", port=9880)
    with (
        patch("gaia.mcp.servers.tui_mcp.create_tui_mcp") as create,
        patch("uvicorn.run") as run,
        pytest.raises(SystemExit) as exc,
    ):
        cli.handle_mcp_tui(args)
    assert exc.value.code == 2
    create.assert_not_called()
    run.assert_not_called()
