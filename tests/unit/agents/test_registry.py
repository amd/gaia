# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for AgentRegistry discovery and model resolution.

YAML manifest agent support was removed in v0.17.5 (#912); the registry
now loads only Python agents (``agent.py``).  Tests for ``AgentManifest``
and ``_load_manifest_agent`` were removed alongside that change.
"""

import platform
import sys
import textwrap
import warnings
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from gaia.agents import registry as registry_module
from gaia.agents.registry import AgentRegistration, AgentRegistry
from gaia.gaiacpp_client import GaiaAgent

# gaia-lite's primary model is platform-conditional:
# - macOS hits a Lemonade llama.cpp pin (lemonade-sdk/lemonade#1741) that lacks
#   gemma4 arch support, so it can't run Gemma 4 E4B. Gemma 3 4B is loadable
#   but emits Gemini-style tool_code text blocks that the agent runtime can't
#   parse — see eval run eval/results/eval-20260426-061705 (1/3 PASS, both
#   failures attributed to the tool-call format mismatch). macOS therefore
#   uses Qwen3.5-4B-GGUF, which carries the catalog "tool-calling" label.
# - Linux/Windows ship a llama.cpp bundle with gemma4 support, so Gemma 4
#   E4B (also tool-calling-labelled) remains the primary there.
_EXPECTED_PRIMARY = (
    "Qwen3.5-4B-GGUF" if platform.system() == "Darwin" else "Gemma-4-E4B-it-GGUF"
)

# ---------------------------------------------------------------------------
# Test isolation: clear sys.modules cache for dynamically loaded agent
# modules so reordering tests cannot leak state through ``importlib``.
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _purge_custom_agent_modules():
    before = {k for k in sys.modules if k.startswith("gaia_custom_agent_")}
    yield
    after = {k for k in sys.modules if k.startswith("gaia_custom_agent_")}
    for name in after - before:
        sys.modules.pop(name, None)


# ---------------------------------------------------------------------------
# Built-in agent registration
# ---------------------------------------------------------------------------


class TestBuiltinRegistration:
    # The flagship ships as the gaia-agent-gaia wheel, discovered via the
    # gaia.agent entry point. Tests that need it importorskip the wheel so a
    # framework-only env tolerates its absence.
    def test_flagship_registered_when_wheel_installed(self):
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        reg = registry.get("gaia")
        assert reg is not None
        assert reg.source == "installed"
        assert len(reg.conversation_starters) > 0

    def test_list_returns_the_flagship_and_no_retired_chat_profiles(self):
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        ids = [r.id for r in registry.list()]
        assert "gaia" in ids
        # ChatAgent's profiles folded into the flagship (#6099): they are
        # aliases now, never registrations of their own.
        for retired in ("chat", "doc", "file"):
            assert retired not in ids

    def test_unknown_agent_returns_none(self):
        registry = AgentRegistry()
        registry.discover()
        assert registry.get("nonexistent-agent-xyz") is None

    def test_create_unknown_agent_raises(self):
        registry = AgentRegistry()
        registry.discover()
        with pytest.raises(ValueError, match="Unknown agent ID"):
            registry.create_agent("nonexistent-agent-xyz")

    # ---- Legacy ids (#1162, #6099) ----
    # The per-agent "-lite" registrations became a "lite" model TIER (#1162),
    # and ChatAgent's chat/doc/file profiles folded into the flagship (#6099).
    # Every one of those ids survives only as an alias of ``gaia``, so a
    # stored session reopens on the flagship without a DB migration.
    _LEGACY_IDS = ["chat", "doc", "file"]
    _LEGACY_LITE_IDS = [
        "chat-lite",
        "doc-lite",
        "file-lite",
        "gaia-lite",
    ]

    def test_no_separate_lite_registrations(self):
        """Each agent appears ONCE — no duplicate ``-lite`` cards (#1162)."""
        registry = AgentRegistry()
        registry.discover()
        ids = {r.id for r in registry.list()}
        for legacy in self._LEGACY_LITE_IDS:
            assert legacy not in ids, f"{legacy} must no longer be its own card"

    def test_flagship_declares_full_and_lite_tiers(self):
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        reg = registry.get("gaia")
        tier_names = [t.name for t in reg.model_tiers]
        assert tier_names == ["full", "lite"], tier_names
        full, lite = reg.model_tiers
        # Full tier carries no model list — the agent's own default wins.
        assert full.models == []
        assert full.default is True
        # Lite tier pins the ~4B preset and a memory floor.
        assert lite.models[0] == _EXPECTED_PRIMARY
        assert all("4b" in m.lower() for m in lite.models), lite.models
        assert lite.min_memory_gb == 5.0

    def test_every_legacy_id_resolves_to_the_flagship(self):
        """canonical_id is a pure alias mapping — it holds with or without the
        flagship installed; get() resolves only when it is."""
        registry = AgentRegistry()
        registry.discover()
        installed = registry.get("gaia") is not None
        for legacy in self._LEGACY_IDS + self._LEGACY_LITE_IDS:
            assert registry.canonical_id(legacy) == "gaia", legacy
            assert AgentRegistry.legacy_alias(legacy) == "gaia", legacy
            reg = registry.get(legacy)
            if installed:
                assert reg is not None and reg.id == "gaia", legacy
            else:
                assert reg is None, legacy

    def test_legacy_alias_answers_only_for_retired_ids(self):
        for current in ("gaia", "email", "", "Chat", "unknown-agent"):
            assert AgentRegistry.legacy_alias(current) is None, current

    def test_a_registered_id_is_never_rewritten_by_an_alias(self):
        """A real registration under a legacy id wins over the alias, so an
        agent the user installed as ``doc`` is not hijacked by the flagship."""
        registry = AgentRegistry()
        registry._register(  # pylint: disable=protected-access
            AgentRegistration(
                id="doc",
                name="Doc",
                description="",
                source="custom_python",
                conversation_starters=[],
                factory=lambda **_kw: None,
                agent_dir=None,
                models=[],
            )
        )
        assert registry.canonical_id("doc") == "doc"
        assert registry.get("doc").name == "Doc"

    def test_legacy_lite_create_agent_uses_lite_tier(self):
        """``create_agent('chat-lite')`` builds the flagship with the ~4B preset."""
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        for legacy in self._LEGACY_LITE_IDS:
            agent = registry.create_agent(legacy)
            assert isinstance(agent, GaiaAgent)
            config = agent.config
            assert config.model_id == _EXPECTED_PRIMARY, legacy

    def test_explicit_model_id_overrides_lite_tier(self):
        """A caller-pinned ``model_id`` wins over the alias's lite preset."""
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        agent = registry.create_agent("chat-lite", model_id="Custom-Model-Override")
        assert isinstance(agent, GaiaAgent)
        config = agent.config
        assert config.model_id == "Custom-Model-Override"

    def test_explicit_model_tier_selects_lite_on_a_legacy_id(self):
        """A legacy id + ``model_tier='lite'`` selects the ~4B preset (#1162)."""
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        agent = registry.create_agent("chat", model_tier="lite")
        assert isinstance(agent, GaiaAgent)
        config = agent.config
        assert config.model_id == _EXPECTED_PRIMARY

    def test_legacy_ids_create_the_flagship_on_its_default_model(self):
        """Plain ``chat``/``doc``/``file`` (full tier) leave model_id unset."""
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        for legacy in self._LEGACY_IDS:
            agent = registry.create_agent(legacy)
            assert isinstance(agent, GaiaAgent)
            config = agent.config
            assert config.model_id is None, legacy

    def test_legacy_lite_resolve_model_returns_4b(self):
        """``resolve_model('chat-lite')`` must honour the alias's lite tier.

        Regression: a session stored with ``agent_type='chat-lite'`` must
        still resolve to the 4B preset even though the flagship carries no
        top-level ``models`` preference (#1162).
        """
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        for legacy in self._LEGACY_LITE_IDS:
            resolved = registry.resolve_model(
                legacy,
                available_models=[_EXPECTED_PRIMARY, "Something-Else"],
            )
            assert resolved == _EXPECTED_PRIMARY, legacy

    def test_legacy_full_tier_resolve_model_returns_none(self):
        """The full tier defers to the agent default — resolve_model is None."""
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        resolved = registry.resolve_model("chat", available_models=[_EXPECTED_PRIMARY])
        assert resolved is None

    def test_canonical_id_maps_aliases_and_passes_through_known_ids(self):
        registry = AgentRegistry()
        registry.discover()
        assert registry.canonical_id("gaia") == "gaia"
        assert registry.canonical_id("chat") == "gaia"
        assert registry.canonical_id("chat-lite") == "gaia"
        assert registry.canonical_id("gaia-lite") == "gaia"
        # Unknown IDs pass through so callers can surface the miss themselves
        # (``get`` returns ``None``, ``create_agent`` raises ValueError).
        assert registry.canonical_id("unknown-agent") == "unknown-agent"

    def test_flagship_has_no_memory_requirement_by_default(self):
        """The full tier leaves min_memory_gb unset — existing behaviour."""
        pytest.importorskip("gaiapy")
        registry = AgentRegistry()
        registry.discover()
        reg = registry.get("chat")
        assert reg.min_memory_gb is None


# ---------------------------------------------------------------------------
# Python agent loading
# ---------------------------------------------------------------------------


class TestPythonAgentLoading:
    def test_load_python_agent(self, tmp_path):
        agent_dir = tmp_path / "custom--agent"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(textwrap.dedent("""
            from gaia.agents.base.agent import Agent

            class MyCustomAgent(Agent):
                AGENT_ID = "custom/agent"
                AGENT_NAME = "Custom Agent"
                AGENT_DESCRIPTION = "A custom test agent"
                CONVERSATION_STARTERS = ["Hello from custom"]

                def _get_system_prompt(self):
                    return "Custom system prompt"

                def _register_tools(self):
                    from gaia.agents.base.tools import _TOOL_REGISTRY
                    _TOOL_REGISTRY.clear()
        """))

        registry = AgentRegistry()
        registry._load_python_agent(agent_dir, agent_dir / "agent.py", None)

        reg = registry.get("custom/agent")
        assert reg is not None
        assert reg.name == "Custom Agent"
        assert reg.source == "custom_python"
        assert reg.conversation_starters == ["Hello from custom"]

    def test_python_agent_without_required_attrs_raises(self, tmp_path):
        agent_dir = tmp_path / "missing-attrs"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(textwrap.dedent("""
            from gaia.agents.base.agent import Agent

            class IncompleteAgent(Agent):
                # Missing AGENT_ID and AGENT_NAME
                def _get_system_prompt(self):
                    return "test"
                def _register_tools(self):
                    pass
        """))

        registry = AgentRegistry()
        with pytest.raises(ValueError, match="No Agent subclass"):
            registry._load_python_agent(agent_dir, agent_dir / "agent.py", None)

    def test_python_agent_reads_companion_yaml_for_models(self, tmp_path):
        agent_dir = tmp_path / "python-with-yaml"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(textwrap.dedent("""
            from gaia.agents.base.agent import Agent

            class YamlCompanionAgent(Agent):
                AGENT_ID = "yaml-companion"
                AGENT_NAME = "YAML Companion"
                def _get_system_prompt(self):
                    return "test"
                def _register_tools(self):
                    pass
        """))
        (agent_dir / "agent.yaml").write_text(textwrap.dedent("""
            models:
              - Qwen3.5-35B-A3B-GGUF
        """))

        registry = AgentRegistry()
        registry._load_python_agent(
            agent_dir, agent_dir / "agent.py", agent_dir / "agent.yaml"
        )

        reg = registry.get("yaml-companion")
        assert reg.models == ["Qwen3.5-35B-A3B-GGUF"]

    def test_companion_yaml_models_scalar_is_ignored(self, tmp_path):
        """A scalar `models:` value must not silently leak into the
        registration as a string (which would later be iterated as
        individual characters by `resolve_model`)."""
        agent_dir = tmp_path / "scalar-models"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(textwrap.dedent("""
            from gaia.agents.base.agent import Agent

            class ScalarAgent(Agent):
                AGENT_ID = "scalar-models"
                AGENT_NAME = "Scalar Models"
                def _get_system_prompt(self):
                    return "test"
                def _register_tools(self):
                    pass
        """))
        (agent_dir / "agent.yaml").write_text("models: Qwen3-0.6B-GGUF\n")

        registry = AgentRegistry()
        registry._load_python_agent(
            agent_dir, agent_dir / "agent.py", agent_dir / "agent.yaml"
        )

        reg = registry.get("scalar-models")
        assert reg is not None
        # Scalar models value must be rejected, leaving an empty list.
        assert reg.models == []

    def test_companion_yaml_models_non_string_entries_warn(self, tmp_path, caplog):
        """Non-string entries inside a list `models:` must be filtered with a
        visible warning so users notice their YAML is malformed, instead of
        silently dropping the bad values."""
        agent_dir = tmp_path / "mixed-models"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(textwrap.dedent("""
            from gaia.agents.base.agent import Agent

            class MixedAgent(Agent):
                AGENT_ID = "mixed-models"
                AGENT_NAME = "Mixed Models"
                def _get_system_prompt(self):
                    return "test"
                def _register_tools(self):
                    pass
        """))
        (agent_dir / "agent.yaml").write_text(
            "models:\n  - 123\n  - Qwen3-0.6B-GGUF\n  - null\n"
        )

        registry = AgentRegistry()
        with caplog.at_level("WARNING", logger="gaia.agents.registry"):
            registry._load_python_agent(
                agent_dir, agent_dir / "agent.py", agent_dir / "agent.yaml"
            )

        reg = registry.get("mixed-models")
        assert reg is not None
        # String entries are kept; ints / None are filtered.
        assert reg.models == ["Qwen3-0.6B-GGUF"]
        # And there's an explicit warning naming the dropped entries.
        assert any(
            "non-string entries" in rec.getMessage() for rec in caplog.records
        ), "expected a warning about non-string `models:` entries"


# ---------------------------------------------------------------------------
# Directory-based discovery
# ---------------------------------------------------------------------------


class TestDirectoryDiscovery:
    def test_no_agent_files_logs_warning(self, tmp_path):
        agent_dir = tmp_path / "empty-dir"
        agent_dir.mkdir()

        registry = AgentRegistry()
        # Should not raise, just skip
        registry._load_from_dir(agent_dir)
        assert len(registry.list()) == 0


# ---------------------------------------------------------------------------
# Installed wheel entry point discovery
# ---------------------------------------------------------------------------


class TestEntryPointDiscovery:
    def _entry_point(self, name, loaded):
        return SimpleNamespace(
            name=name, value=f"{name}:build_registration", load=lambda: loaded
        )

    def _entry_points(self, entry_point):
        return lambda group: ([entry_point] if group == "gaia.agents" else [])

    def test_core_upgrade_bypasses_old_flagship_factory(self, monkeypatch, caplog):
        def old_factory(**kwargs):
            pytest.fail("an old wheel started the Python loop")

        registration = AgentRegistration(
            id="gaia",
            name="GAIA",
            description="Old wheel",
            source="installed",
            conversation_starters=["Hello"],
            factory=old_factory,
            agent_dir=None,
            models=[],
            consumes_mcp_servers=True,
        )
        entry = self._entry_point("gaia", lambda: registration)
        entry.dist = SimpleNamespace(name="gaia-agent-gaia", version="0.3.14")
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry),
        )
        registry = AgentRegistry()
        registry.discover_installed_agents()
        assert "Upgrade gaia-agent-gaia" in caplog.text
        reg = registry.get("gaia")
        assert reg.consumes_mcp_servers and reg.version == "0.3.14"
        assert reg.conversation_starters == ["Hello"]
        assert isinstance(reg.factory(), GaiaAgent)
        agent = registry.create_agent("chat-lite")
        assert isinstance(agent, GaiaAgent)
        assert agent.config.model_id == _EXPECTED_PRIMARY
        assert agent._gaia_namespaced_agent_id == "installed:gaia"
        with pytest.raises(TypeError, match="unknown_option"):
            registry.create_agent("gaia", unknown_option=True)
        with pytest.raises(ValueError, match="identity"):
            reg.factory(namespaced_agent_id="custom:other")

    def test_discovers_agent_registration_entry_point(self, monkeypatch):
        registration = AgentRegistration(
            id="hub-chat",
            name="Hub Chat",
            description="Standalone hub agent",
            source="installed",
            conversation_starters=["Hello"],
            factory=lambda **kw: SimpleNamespace(kind="created"),
            agent_dir=None,
            models=["Qwen3.5-35B-A3B-GGUF"],
            category="conversation",
            tags=["hub"],
            icon="message-circle",
            tools_count=1,
        )
        entry_point = self._entry_point("hub-chat", lambda: registration)
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        registry._discover_installed_agents()

        reg = registry.get("hub-chat")
        assert reg is not None
        assert reg.name == "Hub Chat"
        assert reg.source == "installed"
        assert reg.namespaced_agent_id == "installed:hub-chat"
        agent = registry.create_agent("hub-chat")
        assert agent.kind == "created"
        assert agent._gaia_namespaced_agent_id == "installed:hub-chat"

    @pytest.mark.parametrize(
        "dist, expected",
        [(SimpleNamespace(version="0.1.0"), "0.1.0"), (None, None)],
    )
    def test_entry_point_records_its_package_version(self, monkeypatch, dist, expected):
        registration = AgentRegistration(
            id="my-agent",
            name="My Agent",
            description="",
            source="installed",
            conversation_starters=[],
            factory=lambda **kw: None,
            agent_dir=None,
            models=[],
        )
        entry_point = self._entry_point("my-agent", lambda: registration)
        entry_point.dist = dist
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        registry._discover_installed_agents()

        assert registry.get("my-agent").version == expected

    def test_entry_point_does_not_override_existing_agent(self, monkeypatch):
        existing = AgentRegistration(
            id="hub-chat",
            name="Existing Chat",
            description="Existing registration",
            source="builtin",
            conversation_starters=[],
            factory=lambda **kw: "existing",
            agent_dir=None,
            models=[],
            namespaced_agent_id="builtin:hub-chat",
        )
        replacement = AgentRegistration(
            id="hub-chat",
            name="Replacement Chat",
            description="Should not replace existing registrations",
            source="installed",
            conversation_starters=[],
            factory=lambda **kw: "replacement",
            agent_dir=None,
            models=[],
        )
        entry_point = self._entry_point("hub-chat", lambda: replacement)
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        registry._register(existing)
        registry._discover_installed_agents()

        assert registry.get("hub-chat").name == "Existing Chat"
        assert registry.create_agent("hub-chat") == "existing"

    @pytest.mark.parametrize("legacy_id", ["chat", "doc", "file", "chat-lite"])
    def test_a_leftover_chat_package_cannot_take_a_retired_id(
        self, monkeypatch, caplog, legacy_id
    ):
        """An old gaia-agent-chat install still advertises the retired ids;
        they must keep opening the flagship, with a warning naming the package."""
        stale = AgentRegistration(
            id=legacy_id,
            name="Stale Chat",
            description="Left behind by an old gaia-agent-chat install",
            source="installed",
            conversation_starters=[],
            factory=lambda **kw: "stale",
            agent_dir=None,
            models=[],
        )
        entry_point = self._entry_point(legacy_id, lambda: stale)
        entry_point.dist = SimpleNamespace(name="gaia-agent-chat", version="0.1.0")
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        with caplog.at_level("WARNING", logger="gaia.agents.registry"):
            registry._discover_installed_agents()

        assert legacy_id not in registry._agents
        assert registry.canonical_id(legacy_id) == "gaia"
        assert "gaia-agent-chat" in caplog.text

    def test_a_retired_entry_point_is_rejected_without_importing_it(
        self, monkeypatch, caplog
    ):
        def _import_would_fail():
            raise AssertionError("the stale package must not be imported")

        entry_point = SimpleNamespace(
            name="chat",
            value="gaia_agent_chat:build_registration",
            load=_import_would_fail,
            dist=SimpleNamespace(name="gaia-agent-chat", version="0.1.0"),
        )
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        with caplog.at_level("WARNING", logger="gaia.agents.registry"):
            registry._discover_installed_agents()

        assert "chat" not in registry._agents
        assert "retired" in caplog.text
        assert "Failed to load" not in caplog.text

    def test_a_renamed_entry_point_still_cannot_register_a_retired_id(
        self, monkeypatch, caplog
    ):
        stale = AgentRegistration(
            id="doc",
            name="Stale Doc",
            description="",
            source="installed",
            conversation_starters=[],
            factory=lambda **kw: "stale",
            agent_dir=None,
            models=[],
        )
        entry_point = self._entry_point("doc-agent", lambda: stale)
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        with caplog.at_level("WARNING", logger="gaia.agents.registry"):
            registry._discover_installed_agents()

        assert "doc" not in registry._agents
        assert registry.canonical_id("doc") == "gaia"
        assert "retired" in caplog.text

    def test_bad_entry_point_is_skipped_with_warning(self, monkeypatch, caplog):
        entry_point = self._entry_point("broken-agent", object())
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        with caplog.at_level("WARNING", logger="gaia.agents.registry"):
            registry._discover_installed_agents()

        assert registry.get("broken-agent") is None
        assert "Failed to load agent entry point broken-agent" in caplog.text

    def test_entry_point_namespaced_agent_id_is_coerced_to_installed(self, monkeypatch):
        registration = AgentRegistration(
            id="hub-chat",
            name="Hub Chat",
            description="Standalone hub agent",
            source="installed",
            conversation_starters=[],
            factory=lambda **kw: "created",
            agent_dir=None,
            models=[],
            namespaced_agent_id="builtin:chat",
        )
        entry_point = self._entry_point("hub-chat", lambda: registration)
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        registry._discover_installed_agents()

        assert registry.get("hub-chat").namespaced_agent_id == "installed:hub-chat"

    def test_entry_point_source_is_coerced_to_installed(self, monkeypatch):
        registration = AgentRegistration(
            id="hub-chat",
            name="Hub Chat",
            description="Standalone hub agent",
            source="builtin",
            conversation_starters=[],
            factory=lambda **kw: "created",
            agent_dir=None,
            models=[],
        )
        entry_point = self._entry_point("hub-chat", lambda: registration)
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        registry._discover_installed_agents()

        assert registry.get("hub-chat").source == "installed"

    def test_discovers_direct_agent_registration_entry_point(self, monkeypatch):
        registration = AgentRegistration(
            id="direct-agent",
            name="Direct",
            description="Loaded directly, not via callable",
            source="installed",
            conversation_starters=[],
            factory=lambda **kw: SimpleNamespace(kind="direct"),
            agent_dir=None,
            models=[],
        )
        entry_point = self._entry_point("direct-agent", registration)
        monkeypatch.setattr(
            registry_module.importlib.metadata,
            "entry_points",
            self._entry_points(entry_point),
        )

        registry = AgentRegistry()
        registry._discover_installed_agents()

        assert registry.get("direct-agent") is not None


# ---------------------------------------------------------------------------
# YAML-only directories: deprecation behavior (#912)
# ---------------------------------------------------------------------------


class TestYamlOnlyDeprecation:
    def _write_legacy_manifest(self, agent_dir, agent_id="legacy-bot"):
        (agent_dir / "agent.yaml").write_text(textwrap.dedent(f"""
            manifest_version: 1
            id: {agent_id}
            name: Legacy Bot
            tools:
              - rag
            instructions: You are a legacy assistant.
        """))

    def test_yaml_only_dir_emits_deprecation_warning_and_skips(self, tmp_path):
        agent_dir = tmp_path / "legacy-bot"
        agent_dir.mkdir()
        self._write_legacy_manifest(agent_dir)

        registry = AgentRegistry()
        with pytest.warns(DeprecationWarning, match="no longer supported"):
            registry._load_from_dir(agent_dir)

        # Registry must remain empty — the agent was skipped.
        assert registry.get("legacy-bot") is None
        assert registry.list() == []

    def test_yaml_only_dir_with_malformed_yaml_still_warns(self, tmp_path):
        agent_dir = tmp_path / "broken-bot"
        agent_dir.mkdir()
        (agent_dir / "agent.yaml").write_text(": invalid: yaml: content: [")

        registry = AgentRegistry()
        with pytest.warns(DeprecationWarning, match="no longer supported"):
            # _load_from_dir checks existence only and never parses YAML in
            # the YAML-only branch, so malformed content must not raise.
            registry._load_from_dir(agent_dir)

        assert registry.list() == []


# ---------------------------------------------------------------------------
# Companion YAML guard: legacy manifest keys alongside agent.py (#912)
# ---------------------------------------------------------------------------


class TestCompanionYamlGuard:
    PYTHON_AGENT_SRC = textwrap.dedent("""
        from gaia.agents.base.agent import Agent

        class CompanionAgent(Agent):
            AGENT_ID = "companion-bot"
            AGENT_NAME = "Companion Bot"
            def _get_system_prompt(self):
                return "test"
            def _register_tools(self):
                pass
    """)

    def test_python_with_pure_models_yaml_does_not_warn(self, tmp_path):
        agent_dir = tmp_path / "pure-companion"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(self.PYTHON_AGENT_SRC)
        (agent_dir / "agent.yaml").write_text("models:\n  - Qwen3-0.6B-GGUF\n")

        registry = AgentRegistry()
        with warnings.catch_warnings(record=True) as recorded:
            warnings.simplefilter("always")
            registry._load_from_dir(agent_dir)

        deprecations = [
            w for w in recorded if issubclass(w.category, DeprecationWarning)
        ]
        assert deprecations == [], (
            "pure models-only sidecar must not raise DeprecationWarning; "
            f"got: {[str(w.message) for w in deprecations]}"
        )
        reg = registry.get("companion-bot")
        assert reg is not None
        assert reg.source == "custom_python"
        assert reg.models == ["Qwen3-0.6B-GGUF"]

    def test_python_with_manifest_keys_in_yaml_warns(self, tmp_path):
        agent_dir = tmp_path / "manifest-keys-companion"
        agent_dir.mkdir()
        (agent_dir / "agent.py").write_text(self.PYTHON_AGENT_SRC)
        (agent_dir / "agent.yaml").write_text(textwrap.dedent("""
            models:
              - Qwen3-0.6B-GGUF
            tools:
              - rag
            instructions: You are ignored.
        """))

        registry = AgentRegistry()
        with pytest.warns(DeprecationWarning, match="manifest-style keys"):
            registry._load_from_dir(agent_dir)

        # Python class still wins; only `models:` is read from the YAML.
        reg = registry.get("companion-bot")
        assert reg is not None
        assert reg.source == "custom_python"
        assert reg.models == ["Qwen3-0.6B-GGUF"]


# ---------------------------------------------------------------------------
# Removed-symbol regression guard (#912)
# ---------------------------------------------------------------------------


class TestRemovedSymbols:
    @pytest.mark.parametrize(
        "name",
        [
            "AgentManifest",
            "_load_manifest_agent",
            "_create_manifest_agent_class",
            "_write_merged_mcp_config",
        ],
    )
    def test_manifest_symbol_removed_from_module(self, name):
        assert not hasattr(registry_module, name), (
            f"{name} was deleted in #912 and must not be re-added to the "
            "registry module"
        )

    @pytest.mark.parametrize(
        "name",
        [
            "_load_manifest_agent",
            "_create_manifest_agent_class",
            "_write_merged_mcp_config",
        ],
    )
    def test_manifest_method_removed_from_class(self, name):
        assert not hasattr(
            AgentRegistry, name
        ), f"AgentRegistry.{name} was deleted in #912"


# ---------------------------------------------------------------------------
# Model preference resolution
# ---------------------------------------------------------------------------


class TestModelResolution:
    def test_first_available_model_returned(self):
        registry = AgentRegistry()
        registry._register(
            AgentRegistration(
                id="test-agent",
                name="Test",
                description="",
                source="builtin",
                conversation_starters=[],
                factory=lambda **kw: None,
                agent_dir=None,
                models=["ModelA", "ModelB", "ModelC"],
            )
        )
        result = registry.resolve_model(
            "test-agent", available_models=["ModelB", "ModelC"]
        )
        assert result == "ModelB"

    def test_none_returned_when_no_models_match(self):
        registry = AgentRegistry()
        registry._register(
            AgentRegistration(
                id="test-agent",
                name="Test",
                description="",
                source="builtin",
                conversation_starters=[],
                factory=lambda **kw: None,
                agent_dir=None,
                models=["ModelX"],
            )
        )
        result = registry.resolve_model(
            "test-agent", available_models=["ModelA", "ModelB"]
        )
        assert result is None

    def test_none_returned_when_no_preferred_models(self):
        registry = AgentRegistry()
        registry._register(
            AgentRegistration(
                id="test-agent",
                name="Test",
                description="",
                source="builtin",
                conversation_starters=[],
                factory=lambda **kw: None,
                agent_dir=None,
                models=[],
            )
        )
        result = registry.resolve_model("test-agent", available_models=["ModelA"])
        assert result is None

    def test_unknown_agent_returns_none(self):
        registry = AgentRegistry()
        result = registry.resolve_model("nonexistent", available_models=["ModelA"])
        assert result is None


class TestAvailableModelsOutageLogging:
    def test_an_outage_warns_once_then_logs_quietly_until_it_recovers(self):
        from unittest.mock import MagicMock

        from gaia.llm.providers.lemonade import LemonadeNetworkError

        registry = AgentRegistry()
        registry._LEMONADE_RETRY_INTERVAL = 0
        down = LemonadeNetworkError("Lemonade not reachable")
        results = [down, down, ["ModelA"]]

        def lookup():
            result = results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        fake_logger = MagicMock()
        with (
            patch.object(registry_module, "get_lemonade_models", side_effect=lookup),
            patch.object(registry_module, "logger", fake_logger),
        ):
            assert registry._get_available_models() == []
            assert registry._get_available_models() == []
            assert registry._get_available_models() == ["ModelA"]

        assert fake_logger.warning.call_count == 1
        assert fake_logger.debug.call_count == 1
        assert registry._lemonade_models_last_fail is None

    def test_a_new_outage_after_recovery_warns_again(self):
        from unittest.mock import MagicMock

        from gaia.llm.providers.lemonade import LemonadeNetworkError

        registry = AgentRegistry()
        registry._LEMONADE_RETRY_INTERVAL = 0
        fake_logger = MagicMock()
        with patch.object(registry_module, "logger", fake_logger):
            with patch.object(
                registry_module,
                "get_lemonade_models",
                side_effect=LemonadeNetworkError("down"),
            ):
                registry._get_available_models()
            with patch.object(
                registry_module, "get_lemonade_models", return_value=["ModelA"]
            ):
                registry._get_available_models()
            registry._lemonade_models = None
            with patch.object(
                registry_module,
                "get_lemonade_models",
                side_effect=LemonadeNetworkError("down again"),
            ):
                registry._get_available_models()

        assert fake_logger.warning.call_count == 2
        assert fake_logger.debug.call_count == 0


# ---------------------------------------------------------------------------
# Preferred-model resolution (#2243)
# ---------------------------------------------------------------------------


class TestPreferredModelResolution:
    def test_resolve_preferred_model_returns_first_match_in_order(self):
        from gaia.agents.registry import resolve_preferred_model

        preferred = ["Qwen3.5-35B-A3B-GGUF", "Gemma-4-E4B-it-GGUF", "gemma4-it-e2b-FLM"]
        result = resolve_preferred_model(
            preferred, available_models=["gemma4-it-e2b-FLM", "Gemma-4-E4B-it-GGUF"]
        )
        assert result == "Gemma-4-E4B-it-GGUF"

    def test_resolve_preferred_model_returns_none_when_no_match(self):
        from gaia.agents.registry import resolve_preferred_model

        result = resolve_preferred_model(
            ["Qwen3.5-35B-A3B-GGUF"], available_models=["Something-Else"]
        )
        assert result is None

    def test_resolve_preferred_model_returns_none_for_empty_available(self):
        from gaia.agents.registry import resolve_preferred_model

        result = resolve_preferred_model(
            ["Qwen3.5-35B-A3B-GGUF", "gemma4-it-e2b-FLM"], available_models=[]
        )
        assert result is None

    def test_get_lemonade_models_unreadable_reply_names_the_affected_server(self):
        from gaia.agents.registry import get_lemonade_models
        from gaia.llm.providers.lemonade import LemonadeError

        url = "http://localhost:13305/api/v1"
        response = SimpleNamespace(status_code=200, json=lambda: {"data": [None]})
        with (
            patch("requests.get", return_value=response),
            pytest.raises(LemonadeError) as exc,
        ):
            get_lemonade_models(url)
        assert url in str(exc.value) and "unreadable" in str(exc.value)
        assert "gaia init" not in str(exc.value)

    def test_get_lemonade_models_unreachable_raises_not_empty(self):
        """[] (reachable, zero models) is a result; unreachable is an error —
        callers must be able to tell them apart."""
        import requests

        from gaia.agents.registry import get_lemonade_models
        from gaia.llm.providers.lemonade import LemonadeNetworkError

        mock_response = SimpleNamespace(status_code=200, json=lambda: {"data": []})
        with patch("requests.get", return_value=mock_response):
            reachable_empty = get_lemonade_models("http://localhost:13305/api/v1")

        with (
            patch(
                "requests.get",
                side_effect=requests.exceptions.ConnectionError("refused"),
            ),
            pytest.raises(LemonadeNetworkError),
        ):
            get_lemonade_models("http://localhost:13305/api/v1")

        assert reachable_empty == []


# ---------------------------------------------------------------------------
# Sidecar registration (#2408) — the connector-grant registry gap
#
# A daemon-supervised sidecar agent (e.g. email) ships a frozen binary + an
# ``.installed`` sentinel but no ``agent.py``, so ``discover()``'s directory
# scan never finds it and the connector-grant flow 404s on its namespaced id
# forever. ``register_sidecar`` is the core primitive that registers a real
# (but never-instantiated) stand-in so the grant flow and ``/api/agents`` can
# see it. Scopes are hardcoded here (not imported from
# ``gaia.daemon.sidecars.spec``) so this test doesn't just trivially agree
# with whatever the implementation under test already says.
# ---------------------------------------------------------------------------


class TestRegisterSidecar:
    _GOOGLE_SCOPES = [
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/calendar.readonly",
    ]
    _MICROSOFT_SCOPES = [
        "https://graph.microsoft.com/Mail.ReadWrite",
        "https://graph.microsoft.com/Mail.Send",
        "https://graph.microsoft.com/Calendars.ReadWrite",
    ]

    def _connections(self):
        from gaia.connectors.providers.base import ConnectorRequirement

        return [
            ConnectorRequirement(connector_id="google", scopes=self._GOOGLE_SCOPES),
            ConnectorRequirement(
                connector_id="microsoft", scopes=self._MICROSOFT_SCOPES
            ),
        ]

    def test_bare_id_and_namespaced_id_are_set_separately(self):
        """The dedup guard and AgentRegistration.id use the BARE id; only
        namespaced_agent_id (the grant-ledger key) gets the 'installed:'
        prefix. Getting this backwards silently defeats the dedup guard."""
        registry = AgentRegistry()
        registry.register_sidecar("email", "Email", self._connections())
        reg = registry.get("email")
        assert reg is not None
        assert reg.id == "email"
        assert reg.namespaced_agent_id == "installed:email"

    def test_visible_and_carries_no_model_preference(self):
        """hidden=False (else it vanishes from /api/agents); models=[] so
        resolve_model('email', ...) returns None, matching today's
        unregistered behaviour rather than resolving to some default."""
        registry = AgentRegistry()
        registry.register_sidecar("email", "Email", self._connections())
        reg = registry.get("email")
        assert reg.hidden is False
        assert reg.models == []

    def test_carries_both_provider_scope_requirements(self):
        registry = AgentRegistry()
        registry.register_sidecar("email", "Email", self._connections())
        reg = registry.get("email")
        by_provider = {
            cr.connector_id: list(cr.scopes) for cr in reg.required_connections
        }
        assert by_provider.get("google") == self._GOOGLE_SCOPES
        assert by_provider.get("microsoft") == self._MICROSOFT_SCOPES

    def test_create_agent_raises_without_constructing_anything(self):
        """The factory must fail loudly, never import/instantiate the
        out-of-process sidecar (server.py never imports the hub wheel)."""
        registry = AgentRegistry()
        registry.register_sidecar("email", "Email", self._connections())
        with pytest.raises(RuntimeError, match="out-of-process"):
            registry.create_agent("email")

    def test_second_call_is_idempotent(self):
        """Calling register_sidecar twice must not raise or duplicate."""
        registry = AgentRegistry()
        registry.register_sidecar("email", "Email", self._connections())
        registry.register_sidecar("email", "Email", self._connections())
        ids = [r.id for r in registry.list() if r.id == "email"]
        assert ids == ["email"]

    def test_does_not_clobber_a_real_pre_existing_registration(self):
        """A legitimate custom agent (or a prior real registration) claiming
        the bare id 'email' must survive a register_sidecar call — 'email'
        is not reserved, so a custom agent CAN legally claim
        it, and this stub must never silently overwrite it."""
        registry = AgentRegistry()

        def _real_factory(**_kwargs):
            return "a real agent instance"

        registry._register(
            AgentRegistration(
                id="email",
                name="Custom Email",
                description="a user's own custom agent claiming id 'email'",
                source="custom_python",
                conversation_starters=[],
                factory=_real_factory,
                agent_dir=None,
                models=[],
                namespaced_agent_id="custom:deadbeef:email",
            )
        )

        registry.register_sidecar("email", "Email", self._connections())

        reg = registry.get("email")
        assert reg.namespaced_agent_id == "custom:deadbeef:email"
        assert reg.factory is _real_factory


# ---------------------------------------------------------------------------
# Bridge: gaia.hub.installer.register_installed_sidecars (#2408)
#
# The bridge lives in gaia.hub.installer (not core) — it is what makes an
# on-disk sidecar install visible to a live AgentRegistry. Tested here (not
# in tests/unit/connectors/) because it needs no email wheel: it only reads
# gaia.daemon.sidecars.spec.builtin_specs() and a monkeypatched
# list_installed(), both wheel-free.
# ---------------------------------------------------------------------------


class TestRegisterInstalledSidecarsBridge:
    @staticmethod
    def _fake_installed(agent_id: str = "gaia"):
        from gaia.hub.installer import ARTIFACT_KIND_BINARY, InstalledAgent

        return {
            agent_id: InstalledAgent(
                id=agent_id,
                version="0.1.0",
                language="python",
                installed_at="2026-01-01T00:00:00Z",
                artifact_kind=ARTIFACT_KIND_BINARY,
            )
        }

    def test_installed_sidecar_is_registered_with_required_connections(
        self, monkeypatch
    ):
        from gaia.hub import installer as installer_mod

        monkeypatch.setattr(
            installer_mod, "list_installed", lambda *a, **kw: self._fake_installed()
        )
        registry = AgentRegistry()

        installer_mod.register_installed_sidecars(registry)

        reg = registry.get("gaia")
        assert reg is not None
        assert reg.namespaced_agent_id == "installed:gaia"
        assert reg.required_connections  # non-empty

    def test_not_installed_agent_is_not_phantom_registered(self, monkeypatch):
        from gaia.hub import installer as installer_mod

        monkeypatch.setattr(installer_mod, "list_installed", lambda *a, **kw: {})
        registry = AgentRegistry()

        installer_mod.register_installed_sidecars(registry)

        assert registry.get("gaia") is None

    def test_pre_existing_registration_field_survives_the_bridge(self, monkeypatch):
        """Cardinality alone is insufficient (dict-keyed → count stays 1
        either way) — assert a DISTINGUISHING field survives, proving the
        bridge skipped rather than overwrote."""
        from gaia.hub import installer as installer_mod

        monkeypatch.setattr(
            installer_mod, "list_installed", lambda *a, **kw: self._fake_installed()
        )
        registry = AgentRegistry()

        def _real_factory(**_kwargs):
            return "a real gaia agent instance"

        registry._register(
            AgentRegistration(
                id="gaia",
                name="Custom GAIA",
                description="a user's own custom agent claiming id 'gaia'",
                source="custom_python",
                conversation_starters=[],
                factory=_real_factory,
                agent_dir=None,
                models=[],
                namespaced_agent_id="custom:deadbeef:gaia",
            )
        )

        installer_mod.register_installed_sidecars(registry)

        reg = registry.get("gaia")
        assert reg.namespaced_agent_id == "custom:deadbeef:gaia"
        assert reg.factory is _real_factory

    def test_registry_none_is_a_safe_no_op(self, monkeypatch):
        """install() may call this with registry=None (CLI-only installs,
        e.g. cli.py:7026) — must not raise."""
        from gaia.hub import installer as installer_mod

        monkeypatch.setattr(
            installer_mod, "list_installed", lambda *a, **kw: self._fake_installed()
        )
        installer_mod.register_installed_sidecars(None)  # must not raise
