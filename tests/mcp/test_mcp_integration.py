#!/usr/bin/env python
#
# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Test MCP Bridge Integration (connectivity + JSON-RPC tools/list)."""

import json
import sys
import urllib.request

import pytest


def _configure_windows_stdout():
    """Configure UTF-8 output for direct script execution without replacing stdout."""
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")


def _get_json(request):
    with urllib.request.urlopen(request) as response:
        return json.loads(response.read().decode("utf-8"))


@pytest.mark.usefixtures("require_mcp_bridge")
def test_mcp_bridge():
    """Test MCP bridge connectivity and JSON-RPC tools/list."""

    base_url = "http://localhost:8765"

    print("=" * 60)
    print("Testing MCP Bridge Integration")
    print("=" * 60)

    # Test 1: Check MCP bridge is running
    print("\n1. Testing MCP bridge connectivity at http://localhost:8765...")
    health_data = _get_json(f"{base_url}/health")
    assert health_data.get("status") == "healthy", f"unhealthy bridge: {health_data}"
    print("✓ Connected to MCP bridge")
    print(
        f"   Agents: {health_data.get('agents', 0)}, Tools: {health_data.get('tools', 0)}"
    )

    # Test 2: Send an MCP-style request
    print("\n2. Testing MCP message via JSON-RPC...")
    # Use a simple tool that doesn't require auth
    mcp_request = {
        "jsonrpc": "2.0",
        "id": "test-1",
        "method": "tools/list",
        "params": {},
    }
    req = urllib.request.Request(
        base_url,
        data=json.dumps(mcp_request).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    response_data = _get_json(req)
    assert "error" not in response_data, f"error response: {response_data}"
    result = response_data.get("result")
    assert isinstance(result, dict) and result.get(
        "tools"
    ), f"no tools in the response: {response_data}"
    print("✓ Response has proper MCP structure")
    print(f"   Found {len(result['tools'])} tools")


def main():
    try:
        test_mcp_bridge()
    except Exception as e:
        print("\n" + "=" * 60)
        print(f"MCP Bridge Test Failed - {type(e).__name__}: {e}")
        print("Make sure 'gaia mcp start' is running")
        print("=" * 60)
        return False
    print("\n" + "=" * 60)
    print("MCP Bridge Test Passed")
    print("=" * 60)
    return True


if __name__ == "__main__":
    _configure_windows_stdout()
    success = main()
    sys.exit(0 if success else 1)
