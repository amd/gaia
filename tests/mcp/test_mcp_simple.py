#!/usr/bin/env python
#
# Copyright(C) 2024-2025 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
Simple test to validate the MCP HTTP bridge is working.
Run this after starting the bridge with: gaia mcp start
"""

import json
import os
import sys
import urllib.error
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
    """Simple validation test for MCP bridge."""
    base_url = "http://localhost:8765"

    print("🔍 Testing MCP HTTP Bridge...")
    print("-" * 40)

    # Test 1: Health Check
    print("1. Health Check... ", end="")
    data = _get_json(f"{base_url}/health")
    assert data.get("status") == "healthy", f"unhealthy bridge: {data}"
    print(f"✅ PASSED ({data.get('agents', 0)} agents, {data.get('tools', 0)} tools)")

    # Test 2: List Tools
    print("2. List Tools... ", end="")
    data = _get_json(f"{base_url}/tools")
    tools = data.get("tools", [])
    assert tools, f"no tools listed: {data}"
    print(f"✅ PASSED ({len(tools)} tools found)")

    # Test 3: LLM Endpoint
    print("3. LLM Endpoint... ", end="")
    req = urllib.request.Request(
        f"{base_url}/llm",
        data=json.dumps({"query": "What is 2+2?"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    in_ci = "true" in (os.environ.get("CI"), os.environ.get("GITHUB_ACTIONS"))
    try:
        data = _get_json(req)
    except urllib.error.HTTPError as e:
        # CI runs no Lemonade, so the LLM endpoint answers 500 there.
        if not (in_ci and e.code == 500):
            raise
        print("⚠️  EXPECTED (No Lemonade in CI)")
    else:
        assert "result" in data or "response" in data, f"no LLM answer: {data}"
        print("✅ PASSED")

    print("-" * 40)
    print("✨ All tests passed! MCP bridge is working correctly.")


if __name__ == "__main__":
    _configure_windows_stdout()
    # Check if bridge is running
    try:
        with urllib.request.urlopen("http://localhost:8765/health") as response:
            pass
    except:
        print("❌ MCP bridge not running at http://localhost:8765")
        print("Start it with: gaia mcp start")
        sys.exit(1)

    # Run tests
    try:
        test_mcp_bridge()
    except Exception as e:
        print(f"❌ FAILED - {type(e).__name__}: {e}")
        sys.exit(1)
