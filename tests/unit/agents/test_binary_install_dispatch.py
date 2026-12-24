# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Reproduce a Hub BINARY install of the flagship, end to end at the seam (#4161).

The reported break, exactly: install gaia v0.24.1, install the GAIA agent from
the Hub, start a chat, and every prompt answers

    Agent error: 'gaia' runs out-of-process as a daemon sidecar; it is not
    instantiated in-process by the AgentRegistry. ...

A binary install ships no importable wheel, so the agent's own registration
never loads; ``register_installed_sidecars`` registers a stand-in whose factory
raises by design; chat dispatch knew only ``email`` and therefore called that
factory. The card was wrong too — no description, no starter prompts, so the UI
offered four generic suggestions that had nothing to do with the agent.

This builds that state from a real ``.installed`` sentinel on disk and asserts
what the user would see, without a wheel anywhere in the picture.
"""

import json
import sys
from dataclasses import replace

import pytest

from gaia.agents.registry import AgentRegistry
from gaia.daemon.sidecars.spec import builtin_specs
from gaia.hub import installer
from gaia.hub.installer import register_installed_sidecars
from gaia.ui._chat_helpers import _should_relay_to_sidecar
from tests.fixtures.wheel_builder import (
    build_chat_shaped_fixture_wheel,
    build_wheel_fetcher,
    build_wheel_manifest,
)


@pytest.fixture
def binary_installed_registry(tmp_path, monkeypatch):
    """An empty registry after a binary install of the flagship — no wheel."""
    root = tmp_path / "agents"
    install_dir = root / "gaia"
    install_dir.mkdir(parents=True)
    (install_dir / ".installed").write_text(
        json.dumps(
            {
                "id": "gaia",
                "version": "0.2.0",
                "language": "python",
                "installed_at": "2026-09-23T00:00:00Z",
                "artifact_sha256": "0" * 64,
                "artifact_kind": "binary",
                "executable": "gaia-agent-gaia",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "gaia.hub.installer.default_install_root", lambda: root, raising=False
    )

    registry = AgentRegistry()
    registry._agents.clear()  # no built-ins, and above all no gaia wheel
    register_installed_sidecars(registry)
    return registry


def test_the_flagship_is_registered_at_all(binary_installed_registry):
    assert binary_installed_registry.get("gaia") is not None


def test_the_flagship_can_be_switched_on_for_mcp_connectors(binary_installed_registry):
    """Without the flag the Slack or GitHub tile shows no switch for it."""
    assert binary_installed_registry.get("gaia").consumes_mcp_servers is True


def test_a_chat_turn_relays_instead_of_instantiating(binary_installed_registry):
    """The regression itself. False here is the RuntimeError the user saw."""
    assert _should_relay_to_sidecar("gaia", binary_installed_registry) is True


def test_calling_the_factory_is_still_refused(binary_installed_registry):
    """The stub stays fail-loud — the fix is routing around it, not softening
    it. A caller that reaches here has a routing bug and should be told."""
    with pytest.raises(RuntimeError, match="out-of-process as a daemon sidecar"):
        binary_installed_registry.create_agent("gaia")


def test_the_card_shows_the_agent_not_a_placeholder(binary_installed_registry):
    reg = binary_installed_registry.get("gaia")
    assert reg.name == "GAIA"
    assert reg.description != "GAIA agent", "generated placeholder, not the real line"
    assert reg.description == builtin_specs()["gaia"].description
    assert reg.icon == "sparkles"
    assert reg.category == "general"


def test_the_card_offers_the_agents_own_starters(binary_installed_registry):
    """Empty starters are why the user was shown four generic prompts."""
    starters = binary_installed_registry.get("gaia").conversation_starters
    assert len(starters) == 4
    assert "What can you do?" in starters


def test_it_is_marked_as_a_sidecar(binary_installed_registry):
    assert binary_installed_registry.get("gaia").is_sidecar is True


def test_a_nonflagship_wheel_keeps_its_in_process_factory(tmp_path, monkeypatch):
    """The bridge must leave another Hub agent's installed entry point intact."""
    agent_id = "relayfixture"
    root = tmp_path / "agents"
    url = "https://hub.example"
    wheel = build_chat_shaped_fixture_wheel(agent_id)
    manifest, path = build_wheel_manifest(agent_id, "0.1.0", wheel)
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(installer, "default_install_root", lambda: root)
    # Give the fixture a matching sidecar spec so the bridge really does
    # attempt to register it, even though GAIA is the only built-in today.
    spec = replace(builtin_specs()["gaia"], agent_id=agent_id)
    monkeypatch.setattr(installer, "builtin_specs", lambda: {agent_id: spec})
    registry = AgentRegistry()
    result = installer.install(
        agent_id,
        manifest=manifest,
        base_url=url,
        fetcher=build_wheel_fetcher(url, path, wheel, agent_id),
        install_root=root,
        active_env_site_packages=tmp_path / "active",
        registry=registry,
    )
    assert result.hot_registered
    registration = registry.get(agent_id)
    assert registration.name == "Fixture Test Agent"
    register_installed_sidecars(registry)
    assert registry.get(agent_id) is registration
    assert not registration.is_sidecar
    assert not _should_relay_to_sidecar(agent_id, registry)
    assert registry.create_agent(agent_id) is not None


def test_an_old_flagship_wheel_cannot_bypass_native_dispatch(tmp_path, monkeypatch):
    """An upgrade may still have a real GAIA registration from the old wheel."""
    root = tmp_path / "agents"
    (root / "gaia").mkdir(parents=True)
    (root / "gaia" / ".installed").write_text(
        json.dumps({"id": "gaia", "version": "0.2.0", "artifact_kind": "wheel"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "gaia.hub.installer.default_install_root", lambda: root, raising=False
    )

    registry = AgentRegistry()
    registry._agents.clear()
    from gaia.agents.registry import AgentRegistration

    registry._register(
        AgentRegistration(
            id="gaia",
            name="GAIA",
            description="real one",
            source="installed",
            conversation_starters=["hi"],
            factory=lambda **kw: "an actual agent",
            agent_dir=None,
            models=[],
        )
    )
    register_installed_sidecars(registry)

    assert registry.get("gaia").description == "real one"
    assert registry.get("gaia").is_sidecar is False
    assert _should_relay_to_sidecar("gaia", registry) is True


@pytest.mark.parametrize("during_setup", [False, True])
def test_a_core_only_install_opens_a_native_chat(tmp_path, monkeypatch, during_setup):
    import hashlib

    from gaia.daemon.sidecars import fetch
    from gaia.ui.routers import sessions

    root = tmp_path / "agents"
    monkeypatch.setattr("gaia.hub.installer.default_install_root", lambda: root)
    binary = tmp_path / "bin" / fetch.native_flagship_executable_name()
    monkeypatch.setattr(fetch, "native_flagship_candidates", lambda: [binary])
    registry = AgentRegistry()
    registry._agents.clear()
    monkeypatch.setattr(registry, "_discover_installed_agents", lambda: None)
    monkeypatch.setattr(sessions, "get_agent_registry", lambda: registry)
    if during_setup:
        register_installed_sidecars(registry)
        assert registry.get("gaia") is None

    binary.parent.mkdir()
    binary.write_bytes(b"native")
    binary.chmod(0o755)
    record = binary.parent / fetch.NATIVE_INSTALL_RECORD_NAME
    record.write_text(
        json.dumps(
            {"version": "0.28.2", "sha256": hashlib.sha256(b"native").hexdigest()}
        ),
        encoding="utf-8",
    )
    if not during_setup:
        register_installed_sidecars(registry)
    sessions._reject_unknown_agent_type("gaia")
    assert registry.get("gaia").is_sidecar
    assert _should_relay_to_sidecar("gaia", registry)
    assert not (root / "gaia" / ".installed").exists()

    registry._agents.clear()
    binary.write_bytes(b"damaged")
    register_installed_sidecars(registry)
    assert registry.get("gaia") is None


def test_a_flagship_installed_after_startup_opens_a_chat(tmp_path, monkeypatch):
    """The setup wizard installs the flagship after the UI built its registry;
    the first new chat must work without restarting the server."""
    from fastapi import HTTPException

    from gaia.ui.routers import sessions

    root = tmp_path / "agents"
    root.mkdir()
    monkeypatch.setattr(
        "gaia.hub.installer.default_install_root", lambda: root, raising=False
    )
    registry = AgentRegistry()
    registry._agents.clear()
    # Exercise the legacy Hub path without a checkout build or installed wheel.
    monkeypatch.setattr(
        "gaia.daemon.sidecars.fetch.native_flagship_candidates", lambda: []
    )
    monkeypatch.setattr(registry, "_discover_installed_agents", lambda: None)
    register_installed_sidecars(registry)
    assert registry.get("gaia") is None  # the fresh-install startup state

    (root / "gaia").mkdir()
    (root / "gaia" / ".installed").write_text(
        json.dumps(
            {
                "id": "gaia",
                "version": "0.2.0",
                "language": "python",
                "installed_at": "2026-09-23T00:00:00Z",
                "artifact_sha256": "0" * 64,
                "artifact_kind": "binary",
                "executable": "gaia-agent-gaia",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sessions, "get_agent_registry", lambda: registry)

    sessions._reject_unknown_agent_type("gaia")
    assert registry.get("gaia").is_sidecar is True

    with pytest.raises(HTTPException) as exc:
        sessions._reject_unknown_agent_type("not-an-agent")
    assert exc.value.status_code == 422
    assert "restart the server" not in exc.value.detail


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
