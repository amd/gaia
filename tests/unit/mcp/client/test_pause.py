# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Stopping an idle MCP server and starting it again, against a real process."""

import sys
import textwrap

import psutil
import pytest

from gaia.mcp.client.config import MCPConfig
from gaia.mcp.client.mcp_client_manager import MCPClientManager

SERVER = """
import json, os, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    if m["method"] == "initialize":
        if os.path.exists(sys.argv[1]):
            sys.exit(3)
        r = {"protocolVersion": m["params"]["protocolVersion"], "capabilities": {}, "serverInfo": {"name": "s"}}
    elif m["method"] == "tools/list":
        r = {"tools": [{"name": "pid", "description": "d", "inputSchema": {"type": "object"}}]}
    else:
        r = {"content": [{"type": "text", "text": str(os.getpid())}]}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}), flush=True)
"""


@pytest.fixture
def server(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(textwrap.dedent(SERVER), encoding="utf-8")
    broken = tmp_path / "broken"
    manager = MCPClientManager(config=MCPConfig(str(tmp_path / "mcp_servers.json")))
    client = manager.add_server(
        "s", {"command": sys.executable, "args": [str(script), str(broken)]}
    )
    yield manager, client, broken
    manager.disconnect_all()


def _pid(client):
    return int(client.call_tool("pid", {})["content"][0]["text"])


def test_a_paused_server_exits_and_the_next_call_starts_it_again(server):
    manager, client, _ = server
    tools = [t.name for t in client.list_tools()]
    first = _pid(client)
    # The process, not its PID: Windows hands a dead PID to the next process at once.
    first_proc = psutil.Process(first)

    assert manager.pause_all() == ["s"]
    # A Windows venv's python.exe is a launcher; the server is its child and ends a moment later.
    try:
        first_proc.wait(timeout=10)
    except psutil.TimeoutExpired:
        pytest.fail("the paused server was still running 10 s later")
    assert manager.pause_all() == []
    assert [t.name for t in client.list_tools()] == tools, "its tools stay listed"
    assert not client.is_connected(), "listing its tools started it"

    second = _pid(client)
    assert psutil.Process(second) != first_proc, "a new process answered"


def test_a_server_that_does_not_start_again_says_so_and_is_retried(server):
    manager, client, broken = server
    client.list_tools()
    manager.pause_all()
    broken.write_text("x", encoding="utf-8")

    with pytest.raises(RuntimeError, match="closed while idle and did not start"):
        client.call_tool("pid", {})

    broken.unlink()
    assert _pid(client) > 0


def test_a_disconnected_server_is_not_started_by_a_call(server):
    manager, client, _ = server
    manager.pause_all()
    client.disconnect()
    with pytest.raises(RuntimeError, match="Not connected"):
        client.call_tool("pid", {})
