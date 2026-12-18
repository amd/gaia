# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Connectors first, computer use as the backup; and the backend stands alone."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import gaia.connectors.catalog  # noqa: F401
from gaia.connectors import app_routes
from gaia.connectors.registry import REGISTRY

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _fresh_state(monkeypatch):
    monkeypatch.setattr(app_routes, "_state", {})


def test_every_mapped_connector_is_in_the_catalogue():
    for app, route in app_routes.APP_CONNECTORS.items():
        for connector_id in route.connectors:
            assert connector_id in REGISTRY, (app, connector_id)


def test_an_unmapped_app_has_no_note():
    assert app_routes.connector_hint("notepad") is None


def test_a_connected_connector_comes_first(monkeypatch):
    monkeypatch.setattr(app_routes, "_connected_now", lambda c: c == "mcp-slack")
    note = app_routes.connector_hint("C:/Program Files/Slack/slack.exe")
    assert note.startswith("GAIA has a Slack connector")
    assert "use it first" in note
    assert "not connected" not in note


def test_a_connector_not_connected_says_connecting_is_better(monkeypatch):
    monkeypatch.setattr(app_routes, "_connected_now", lambda c: False)
    note = app_routes.connector_hint("olk")
    assert "not connected" in note and "Connecting it is the better route" in note
    assert "Microsoft" in note


def test_only_the_connected_mailbox_is_named(monkeypatch):
    monkeypatch.setattr(app_routes, "_connected_now", lambda c: c == "google")
    note = app_routes.connector_hint("thunderbird")
    assert note.startswith("GAIA has a Google connector")


def test_connection_state_is_cached_briefly(monkeypatch):
    calls = []
    monkeypatch.setattr(
        app_routes, "_connected_now", lambda c: calls.append(c) or False
    )
    for _ in range(5):
        app_routes.connector_hint("slack")
    assert calls == ["mcp-slack"]


def test_an_unreadable_state_still_points_at_the_connector(monkeypatch):
    from gaia.connectors.errors import ConnectorsError

    def broken(_):
        raise ConnectorsError("keyring locked")

    monkeypatch.setattr(app_routes, "_connected_now", broken)
    note = app_routes.connector_hint("discord")
    assert "Discord" in note and "could not be read" in note


def test_the_backend_loads_nothing_of_the_agents_or_a_windows_provider():
    """gaia.computer and its MCP server stand alone, and cost nothing while off."""
    script = textwrap.dedent("""
        import sys

        def harness():
            prefixes = ("gaia.agents", "gaia.ui", "gaiapy", "gaia_agent")
            return {m for m in sys.modules if m.startswith(prefixes)}

        import gaia.computer, gaia.computer.store, gaia.computer.tools
        import gaia.connectors.app_routes
        import gaia.computer_use_cli
        print("AGENTS", sorted(harness()))
        # The gaia.mcp package itself imports its client mixin; the server adds nothing.
        import gaia.mcp
        before = harness()
        import gaia.mcp.servers.computer_mcp
        print("SERVER_AGENTS", sorted(harness() - before))
        print("PROVIDERS", sorted(m for m in sys.modules if m.startswith("gaia.computer.providers.")))
        """)
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        cwd=REPO,
        env={
            **os.environ,
            "PYTHONPATH": str(REPO / "src"),
            "LEMONADE_BASE_URL": "http://127.0.0.1:9",
        },
    )
    assert done.returncode == 0, done.stderr[-3000:]
    assert "\nAGENTS []" in "\n" + done.stdout, done.stdout
    assert "SERVER_AGENTS []" in done.stdout, done.stdout
    assert "PROVIDERS []" in done.stdout, done.stdout


def test_the_mcp_server_builds_the_shared_engine_with_connector_hints(monkeypatch):
    pytest.importorskip("mcp")
    import gaia.computer.factory as factory
    from gaia.computer.gate import CapabilityStore
    from gaia.computer.model import Level
    from gaia.computer.providers.sim import sim_providers
    from gaia.mcp.servers import computer_mcp

    class On(CapabilityStore):
        def load(self):
            return Level.SYSTEM

    seen = {}

    def providers(hint_fn=None):
        seen["hint_fn"] = hint_fn
        return sim_providers()

    monkeypatch.setenv(computer_mcp.MCP_SWITCH_ENV, "1")
    monkeypatch.delenv("GAIA_COMPUTER_USE", raising=False)
    monkeypatch.setattr(factory, "platform_providers", providers)
    computer = computer_mcp.build_computer(On())
    try:
        assert seen["hint_fn"] is app_routes.connector_hint
    finally:
        computer.close()


def test_the_mcp_server_reads_the_keyring_store(monkeypatch):
    from gaia.computer.store import KeyringCapabilityStore

    monkeypatch.delenv("GAIA_COMPUTER_BACKEND", raising=False)
    from gaia.mcp.servers import computer_mcp

    assert isinstance(computer_mcp.saved_store(), KeyringCapabilityStore)
