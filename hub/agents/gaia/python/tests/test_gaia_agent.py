# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Contract tests for the flagship ``gaia`` agent.

The load-bearing one is :func:`test_registers_every_capability_the_starter_skills_need`.
``tools_required`` in a ``SKILL.md`` is advisory — the loader logs at INFO when a
declared tool is missing and loads the skill anyway — so a capability gap here
does not fail at load, it fails mid-run as a broken answer. These assertions are
the only thing standing between a config regression and that failure mode.

Measured, not assumed: ``prompt_profile="doc"`` with ``enable_scratchpad`` and
``enable_browser`` both True registers 38 tools and ZERO of either, because
``ChatAgent._register_tools`` keys off ``ProfileSpec.tool_groups`` and never reads
those flags. That is why the profile is ``"full"``.

Determinism
-----------
``MemoryMixin`` disables itself when the embedder is unreachable, so a plain
construction registers five fewer tools on a machine without Lemonade — an
environment-dependent count that made the drift guard pass on a dev box and fail
in CI, where there is no server. Both surfaces are therefore pinned here rather
than observed: memory init is forced off (``GAIA_MEMORY_DISABLED``), then
registration is re-run with a store present. Cold and warm now agree, so the
only thing that can move these counts is a real config change.
"""

from __future__ import annotations

import contextlib
import shutil
import sys
from pathlib import Path

import pytest
import yaml
from gaia_reference.agent import GaiaAgent, GaiaAgentConfig
from gaiapy import build_gaia
from registry_isolation import isolated_registry

# The canonical name set for the memory surface — hand-copying it here is
# exactly the drift these tests exist to catch.
from gaia.agents.base.memory import _MEMORY_TOOLS
from gaia.agents.tools.browser_use_tools import BrowserUseToolsMixin

MANIFEST = Path(__file__).resolve().parent.parent / "gaia-agent.yaml"


@pytest.fixture(scope="module")
def tool_surfaces():
    """``(core, full)`` tool names — memory off, then memory on.

    Both are pinned open in GAIA desktop's browser pane, where the browser
    tools register Playwright or not, so the count doesn't depend on the machine.
    Both are built as the apps build the agent, with the step list on.
    """
    with isolated_registry(), pytest.MonkeyPatch.context() as mp:
        mp.setenv("GAIA_MEMORY_DISABLED", "1")
        mp.setattr(BrowserUseToolsMixin, "_pane_at_startup", lambda self: (True, True))
        agent = GaiaAgent(config=GaiaAgentConfig(silent_mode=True, step_list=True))
        agent._register_tools()
        core = sorted(agent._tools_registry.keys())

        # A non-None store is the whole of what the registrar gates on, so this
        # exercises the real wiring without an embedder behind it.
        agent._memory_store = object()
        agent._register_tools()
        full = sorted(agent._tools_registry.keys())
    return core, full


@pytest.fixture(scope="module")
def core_tools(tool_surfaces):
    """The surface every install gets, memory available or not."""
    return tool_surfaces[0]


@pytest.fixture(scope="module")
def registered_tools(tool_surfaces):
    """The default construction's full surface, memory included."""
    return tool_surfaces[1]


@pytest.fixture(scope="module")
def manifest():
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))


def test_re_registering_tools_keeps_the_repo_selected_for_code_index(
    tmp_path, monkeypatch
):
    workspace = tmp_path / "workspace"
    selected_repo = workspace / "selected-repo"
    selected_repo.mkdir(parents=True)

    with isolated_registry():
        monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
        agent = GaiaAgent(
            config=GaiaAgentConfig(silent_mode=True, allowed_paths=[str(workspace)])
        )
        agent._repo_path = str(selected_repo)
        indexed_sdk = object()
        agent._code_index_sdk = indexed_sdk

        # Cached Agent UI turns re-register the flagship tool surface.  That
        # refresh must retain the repo selected by index_codebase.
        agent._register_tools()

    assert agent._repo_path == str(selected_repo)
    assert agent._code_index_sdk is indexed_sdk
    assert agent._code_index_ceilings == (str(workspace),)


def test_re_registering_tools_drops_repo_outside_narrowed_allowed_paths(
    tmp_path, monkeypatch
):
    outside = tmp_path / "outside" / "repo"
    workspace = tmp_path / "workspace"
    outside.mkdir(parents=True)
    workspace.mkdir()

    with isolated_registry():
        monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
        agent = GaiaAgent(
            config=GaiaAgentConfig(silent_mode=True, allowed_paths=[str(tmp_path)])
        )
        agent._repo_path = str(outside)
        agent._code_index_sdk = object()
        agent.config.allowed_paths = [str(workspace)]

        agent._register_tools()

    assert agent._repo_path != str(outside)
    assert agent._code_index_sdk is None
    assert agent._code_index_ceilings == (str(workspace),)


def _retained_repo_after_narrowing(tmp_path, repo, workspace):
    with isolated_registry():
        agent = GaiaAgent(
            config=GaiaAgentConfig(silent_mode=True, allowed_paths=[str(tmp_path)])
        )
        agent._repo_path = str(repo)
        agent._code_index_sdk = object()
        agent.config.allowed_paths = [str(workspace)]
        agent._register_tools()
    return agent


def test_re_registering_tools_drops_a_sibling_sharing_the_ceiling_prefix(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    workspace = tmp_path / "work"
    sibling = tmp_path / "work-evil" / "repo"
    workspace.mkdir()
    sibling.mkdir(parents=True)

    agent = _retained_repo_after_narrowing(tmp_path, sibling, workspace)

    assert agent._repo_path != str(sibling)
    assert agent._code_index_sdk is None


def test_re_registering_tools_drops_a_link_inside_the_ceiling_pointing_out(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    link = workspace / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            pytest.skip("creating a directory symlink needs privileges here")
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))

    agent = _retained_repo_after_narrowing(tmp_path, link, workspace)

    assert agent._repo_path != str(link)
    assert agent._code_index_sdk is None


def test_re_registering_tools_with_dotdot_escape_drops_the_repo(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
    workspace = tmp_path / "workspace"
    (tmp_path / "outside").mkdir()
    workspace.mkdir()
    escaped = workspace / ".." / "outside"

    agent = _retained_repo_after_narrowing(tmp_path, escaped, workspace)

    assert agent._repo_path != str(escaped)
    assert agent._code_index_sdk is None


# --------------------------------------------------------------------------
# Capability breadth — the reason this agent exists
# --------------------------------------------------------------------------

#: Capability -> tool-name substrings, one row per starter-pack consumer.
#: These are checked against the CORE surface: they must survive a config
#: regression on a machine where memory is unavailable.
CAPABILITIES = {
    "rag (document-brief)": ("query_documents", "index_document"),
    "scratchpad (data-explore)": ("create_table", "list_tables"),
    "browser (research-report)": ("fetch_page", "fetch_webpage"),
    "file io (research-report)": ("read_file", "write_file"),
    "speech (dictation)": ("dictate_document", "text_to_speech"),
    "audio generation (music-gen)": (
        "list_audio_generation_models",
        "generate_music",
        "generate_sound_effect",
    ),
}


@pytest.mark.parametrize("capability,needles", list(CAPABILITIES.items()))
def test_registers_every_capability_the_starter_skills_need(
    capability, needles, core_tools
):
    missing = [n for n in needles if not any(n in t for t in core_tools)]
    assert not missing, (
        f"{capability}: no registered tool matches {missing}. A skill declaring "
        f"these in tools_required would still LOAD (tools_required is advisory) "
        f"and then fail mid-run when the model calls one. Check "
        f"GaiaAgentConfig.prompt_profile is still 'full' — 'doc' silently drops "
        f"scratchpad and browser."
    )


def test_memory_capability_registers_when_memory_is_available(registered_tools):
    """The check-in skill's tools — conditional on memory, so not in CAPABILITIES.

    ``MemoryMixin`` skips registration outright when the embedder is
    unreachable, so ``remember``/``recall`` are not part of the guaranteed
    surface the way RAG or the browser are. What must hold unconditionally is
    the wiring: give this agent a store and the memory tools appear.
    """
    missing = [n for n in ("remember", "recall") if n not in registered_tools]
    assert not missing, (
        f"memory (check-in): {missing} absent even with a live store — "
        f"GaiaAgent's registration path no longer reaches "
        f"MemoryMixin.register_memory_tools, so the check-in skill would load "
        f"(tools_required is advisory) and then fail mid-run."
    )


def test_memory_contributes_exactly_the_memory_tools(core_tools, registered_tools):
    """The 5-tool gap between the two surfaces is memory and nothing else."""
    assert set(registered_tools) - set(core_tools) == set(_MEMORY_TOOLS)


def test_context7_schema_requires_library(monkeypatch):
    from gaia.agents.base.tools import _TOOL_REGISTRY

    with isolated_registry():
        monkeypatch.setattr(shutil, "which", lambda name: "npx")
        monkeypatch.delenv("PERPLEXITY_API_KEY", raising=False)
        GaiaAgent._register_external_tools_conditional(object())
        params = _TOOL_REGISTRY["search_documentation"]["parameters"]
        assert params["library"]["required"]
        assert params["query"]["required"]


def test_profile_is_full_not_doc():
    """Pin the profile: 'doc' looks right and silently costs 17 tools."""
    assert GaiaAgentConfig().prompt_profile == "full"


# --------------------------------------------------------------------------
# Manifest honesty
# --------------------------------------------------------------------------


def test_manifest_tools_count_matches_real_registry(manifest, registered_tools):
    """The published number describes the agent with memory on.

    That is the state of any install that can actually run it — memory is a
    headline feature and it is on by default. ``core_tools`` (5 fewer) is the
    degraded-embedder floor, not what the hub page should advertise.
    """
    # The Context7 tool is only registered when npx is installed. Pin the
    # advertised full-capability count rather than the machine's PATH.
    has_npx = shutil.which("npx") is not None
    assert ("search_documentation" in registered_tools) == has_npx
    full_count = len(registered_tools) + int(not has_npx)
    assert manifest["tools_count"] == full_count, (
        f"gaia-agent.yaml tools_count={manifest['tools_count']} but the real "
        f"registry has {len(registered_tools)} tools "
        f"(npx available: {has_npx}). Hand-typed drift — the hub page "
        "would over- or under-claim what this agent can do."
    )


def test_registration_tools_count_matches_manifest(manifest):
    assert build_gaia().tools_count == manifest["tools_count"]


def test_registration_identity_matches_manifest(manifest):
    reg = build_gaia()
    assert reg.id == manifest["id"] == "gaia"
    assert reg.category == manifest["category"]
    assert reg.icon == manifest["icon"]


def test_manifest_declares_a_security_tier(manifest):
    """An omitted tier defaults to `experimental`, which makes install refuse
    without an explicit --trust opt-in."""
    assert manifest.get("security_tier") in {"verified", "community", "experimental"}


# --------------------------------------------------------------------------
# Skills wiring
# --------------------------------------------------------------------------


def test_skill_dirs_point_at_the_bundled_library():
    assert GaiaAgent.SKILL_DIRS, "no bundled skill root — SKILL_DIRS is empty"
    assert Path(GaiaAgent.SKILL_DIRS[0]).name == "skills"


def test_skill_manifest_resolves():
    assert GaiaAgent.SKILL_MANIFEST is not None
    assert Path(GaiaAgent.SKILL_MANIFEST).is_file()


def test_no_skill_set_loads_by_default(monkeypatch):
    """#2848 precedent: skill bodies cost prompt tokens and shrink the result
    envelope, so nothing loads until an eval measures the trade."""
    monkeypatch.delenv("GAIA_SKILL_SET", raising=False)
    agent = GaiaAgent.__new__(GaiaAgent)
    agent.config = GaiaAgentConfig()
    assert agent.select_skill_set() is None


def test_env_selects_a_skill_set(monkeypatch):
    monkeypatch.setenv("GAIA_SKILL_SET", "research")
    agent = GaiaAgent.__new__(GaiaAgent)
    agent.config = GaiaAgentConfig()
    assert agent.select_skill_set() == "research"


def test_explicit_config_beats_env(monkeypatch):
    monkeypatch.setenv("GAIA_SKILL_SET", "research")
    agent = GaiaAgent.__new__(GaiaAgent)
    agent.config = GaiaAgentConfig(skill_set="documents")
    assert agent.select_skill_set() == "documents"


def test_manifest_ships_default_skill_set_disabled(manifest):
    """The manifest may declare sets, but none may be active out of the box."""
    assert not manifest.get("default_skill_set"), (
        "default_skill_set is live — skills would load for every user before an "
        "eval has measured their prompt-token cost (see #2848)."
    )


# ---------------------------------------------------------------------------
# Construction contract
# ---------------------------------------------------------------------------


def test_passing_both_a_config_and_kwargs_is_refused():
    """``config or GaiaAgentConfig(**kwargs)`` dropped the kwargs on the floor,
    so a caller that set a field this way got an agent silently ignoring it."""
    with pytest.raises(TypeError) as exc:
        GaiaAgent(config=GaiaAgentConfig(), model_id="some-model")

    message = str(exc.value)
    assert "model_id" in message  # names what would have been dropped
    assert "not both" in message


def test_flagship_step_limit_defaults_to_1000(monkeypatch):
    """150 steps ended multi-part desktop tasks before the last part."""
    from gaia_reference.agent import FLAGSHIP_MAX_STEPS

    from gaia.agents.base.agent import DEFAULT_MAX_STEPS

    monkeypatch.delenv("GAIA_AGENT_MAX_STEPS", raising=False)
    assert FLAGSHIP_MAX_STEPS == 1000
    assert GaiaAgentConfig().max_steps == 1000
    assert DEFAULT_MAX_STEPS == 50  # other agents keep the fleet default


def test_the_flagship_limit_does_not_bring_the_wrap_up_notices_forward():
    """The notices count steps left, so a higher limit must not fire them early."""
    from gaia_reference.agent import FLAGSHIP_MAX_STEPS

    from gaia.agents.base.agent import _BUDGET_NOTICES, _budget_notice_trigger

    triggers = [
        _budget_notice_trigger(left, fraction, FLAGSHIP_MAX_STEPS)
        for left, fraction, _ in _BUDGET_NOTICES
    ]
    assert triggers == [20, 10, 5]


def test_flagship_step_limit_env_and_explicit_values_win(monkeypatch):
    monkeypatch.setenv("GAIA_AGENT_MAX_STEPS", "70")
    assert GaiaAgentConfig().max_steps == 70
    assert GaiaAgentConfig(max_steps=12).max_steps == 12


def test_an_unset_step_limit_resolves_to_the_flagship_default(monkeypatch):
    """The CLI passes ``max_steps=None`` when --max-steps is not given."""
    from gaia_reference.chat_agent import ChatAgent

    seen = {}

    def _capture(self, config=None, **_):
        seen["max_steps"] = config.max_steps
        self.config = config

    monkeypatch.delenv("GAIA_AGENT_MAX_STEPS", raising=False)
    monkeypatch.setattr(ChatAgent, "__init__", _capture)
    GaiaAgent(config=GaiaAgentConfig(max_steps=None))

    assert seen["max_steps"] == 1000


def test_the_readiness_probe_takes_no_request_parameters():
    """``init(response: Any = None)`` was unused, and FastAPI published it as a
    real query parameter — an argument callers could pass that does nothing."""
    from gaia_reference.server import build_app

    schema = build_app().openapi()
    operation = schema["paths"]["/v1/gaia/init"]["get"]
    assert operation.get("parameters", []) == []


# ---------------------------------------------------------------------------
# The fast conversational path (#4103)
# ---------------------------------------------------------------------------

#: The acceptance bar from #4103: a conversational turn on the flagship must
#: cost no more than ~2x what the retired ``chat`` agent charged for one, so
#: dropping the ``chat`` agent id costs users no speed. ``chat`` measures 1,484
#: tiktoken (cl100k) tokens of fixed prefill on this same construction.
#:
#: This is a ceiling, not a pin. A prompt edit that moves the number by fifty
#: tokens is fine; one that moves it by a thousand has given fast mode a tool
#: surface or a capability section back, which is the regression.
#:
#: Raised from 2500 when ``wait_for_condition`` (#3402) joined the ``shell``
#: bundle alongside ``run_shell_command`` — the two ship together, so the bare
#: chat profile picked it up too. Raised again from 2800 when #3335 put the
#: three ``cli_setup`` tools inside the chat profile's early return: their
#: schemas cost 497 tokens, measured, which took the bare profile to 2,860.
#: Raised again from 3100 when the persistent shell session's
#: ``get_shell_state`` / ``reset_shell_session`` (#3380) joined the same
#: ``register_shell_tools`` call the bare profile already makes unconditionally
#: — measured at 3,110 with both conditional tools present. Still under a fifth
#: of the default profile's 17,942; see
#: ``test_fast_mode_costs_a_fraction_of_the_default``. Raised from 3300 when
#: gaia-voice gained the never-deny-a-tool rule (#6701): measured at 3,321.
FAST_PREFILL_CEILING = 3350


@contextlib.contextmanager
def _agent(env=None, **overrides):
    """A real agent, with memory pinned off and the tool registry isolated.

    Memory off is the determinism pin the module docstring explains: a
    reachable embedder adds five tools and a memory prompt block, so a count
    taken on a dev box would not match CI. ``chat``'s 1,484-token reference was
    measured the same way, so the ratio is like-for-like.

    Yields inside the isolated registry rather than returning, because
    ``ChatAgent`` does not snapshot tools on the bare conversational profile —
    ``_tools_registry`` reads the process-global dict, which is restored the
    moment the context exits.
    """
    with isolated_registry(), pytest.MonkeyPatch.context() as mp:
        mp.setenv("GAIA_MEMORY_DISABLED", "1")
        mp.delenv("GAIA_FAST", raising=False)
        for key, value in (env or {}).items():
            mp.setenv(key, value)
        yield GaiaAgent(config=GaiaAgentConfig(silent_mode=True, **overrides))


def _fixed_prefill(agent):
    """Tokens re-read on every LLM call of a turn: system prompt + tool schemas.

    cl100k_base is a tokenizer-agnostic proxy, not Gemma's tokenizer — the
    ratio between configurations is what this measures, not an exact count.
    """
    import json as _json

    tiktoken = pytest.importorskip("tiktoken")
    enc = tiktoken.get_encoding("cl100k_base")
    return len(enc.encode(agent._compose_system_prompt())) + len(
        enc.encode(_json.dumps(agent._openai_tools or []))
    )


def test_default_construction_is_not_fast():
    """Fast mode is opt-in. A default flagship keeps its whole surface."""
    assert GaiaAgentConfig().fast is False
    assert GaiaAgentConfig().prompt_profile == "full"


def test_fast_mode_registers_only_the_conversational_surface():
    """The whole saving is here: the full surface collapses to a handful.

    ``prompt_profile="chat"`` alone used to leave 19 registered, because this
    agent's own extras — skill library, skill learning, code index, email —
    ran before ``super()._register_tools()`` and never read the profile. That
    absence is the invariant; the names below are ChatAgent's bare profile and
    move when ChatAgent does, which is a pin worth updating, not a bug.

    Asserted as a subset plus a size bound rather than an exact list, because
    two of the eight register conditionally on the environment:
    ``search_documentation`` needs ``npx`` on ``PATH`` and ``search_web`` needs
    a web client. An exact list flaps between CI and a dev box.
    """
    with _agent(fast=True) as agent:
        registered = sorted(agent._tools_registry)
    # Unconditional. `check_cli_setup`/`install_cli`/`sign_in_cli` joined the
    # bare profile in #3335 — a skill's CLI setup is conversational by design.
    # `get_shell_state`/`reset_shell_session` (#3380) ship in the same
    # `register_shell_tools` call as `run_shell_command`, so the bare profile
    # picked them up too.
    assert {
        "check_cli_setup",
        "get_shell_state",
        "install_cli",
        "read_tool_output",
        "reset_shell_session",
        "run_shell_command",
        "sign_in_cli",
        "wait_for_condition",
    } <= set(registered)
    assert set(registered) <= {
        "check_cli_setup",
        "get_shell_state",
        "install_cli",
        "read_tool_output",
        "reset_shell_session",
        "run_shell_command",
        "search_documentation",
        "search_web",
        "sign_in_cli",
        "wait_for_condition",
    }, f"fast mode grew a tool surface: {registered}"
    # The 17 this agent adds on every other profile. Any one of them back means
    # _profile_registers_tools stopped gating and the prefill budget is gone.
    for extra in (
        "list_skills",
        "remember_skill_lesson",
        "index_codebase",
        "list_inbox",
    ):
        assert extra not in registered


def test_fast_mode_meets_the_conversational_prefill_budget(monkeypatch):
    """#4103's acceptance criterion, measured rather than argued.

    The budget was set against the Linux environment block. Windows renders a
    ~170-token larger one (PowerShell recipes), which fast mode does not own, so
    the OS is pinned to keep the measurement the same on every dev box. The
    home folder and working directory are pinned too: the ceiling was measured
    without a working-directory line, and temp paths that differ between runs
    moved the count by a few tokens against a ceiling with no slack.
    """
    from pathlib import Path
    from types import SimpleNamespace

    from gaia_reference import chat_agent

    from gaia.agents.base import project_map

    home = Path("/home/user")
    monkeypatch.setattr(project_map, "working_directory_line", lambda *_: "")
    monkeypatch.delenv("GAIA_PROJECT_ROOT", raising=False)
    monkeypatch.setattr(
        chat_agent,
        "platform",
        SimpleNamespace(
            system=lambda: "Linux",
            version=lambda: "#1 SMP",
            release=lambda: "6.8.0",
            machine=lambda: "x86_64",
        ),
    )
    with _agent(fast=True) as agent:
        # Only around the render: construction writes under the real home.
        with monkeypatch.context() as mp:
            mp.setattr(Path, "home", classmethod(lambda cls: home))
            prefill = _fixed_prefill(agent)
    assert prefill <= FAST_PREFILL_CEILING, (
        f"fast mode costs {prefill} tiktoken tokens of fixed prefill, over the "
        f"{FAST_PREFILL_CEILING} budget from #4103. Something gave it a tool "
        f"surface or a capability prompt section back — check that "
        f"_apply_fast_mode still clears the enable_* flags and that "
        f"_profile_registers_tools still gates this agent's own registrations."
    )


def test_fast_mode_costs_a_fraction_of_the_default():
    """Guards the claim, not just the absolute number."""
    with _agent(fast=True) as agent:
        fast = _fixed_prefill(agent)
    with _agent() as agent:
        default = _fixed_prefill(agent)
    assert fast * 3 < default, (
        f"fast={fast} vs default={default} — fast mode is supposed to be the "
        f"reason a user would accept losing documents, files and the web for a "
        f"session. At this margin it is not worth the trade."
    )


def test_fast_mode_keeps_the_voice():
    """The persona is the one thing fast mode must NOT trade away.

    ``gaia-voice`` is loaded from the manifest's always-on ``skills:`` list and
    is what stops the agent claiming work it did not do. Per-turn skill
    selection is off in fast mode precisely so a greeting — the turn a semantic
    chooser scores lowest — cannot drop it.
    """
    with _agent(fast=True) as agent:
        assert "gaia-voice" in (agent.loaded_skills or [])
        agent._compose_system_prompt()
        assert "gaia-voice" in agent.session_context


def test_fast_mode_does_not_advertise_tools_it_removed():
    """Prompt text and tool registration move together, or the model is lied to.

    The ``enable_*`` flags add prompt sections and register nothing, so leaving
    them on would describe filesystem, scratchpad and browser tooling that fast
    mode does not carry — tokens spent inviting a call that fails.

    Two base mixins (file editing, vision) still render their prompt block
    unconditionally, so they are not asserted here. That predates this change
    and the ``chat`` agent carries both today; fixing it edits a prompt every
    shipped agent sees, which needs an eval run this change did not have.
    """
    with _agent(fast=True) as agent:
        prompt = agent._compose_system_prompt()
    for absent in ("create_table", "fetch_page", "query_documents"):
        assert absent not in prompt, (
            f"fast-mode prompt still names {absent!r}, which is not registered. "
            f"The model will call it and get an unknown-tool error."
        )


@pytest.mark.parametrize("value", ["1", "true", "YES", "on"])
def test_env_turns_fast_mode_on(value):
    with _agent(env={"GAIA_FAST": value}) as agent:
        assert agent.config.fast is True
        assert agent.config.prompt_profile == "chat"


def test_env_turns_fast_mode_off_again():
    """``GAIA_FAST`` wins in both directions, like ``GAIA_DYNAMIC_TOOLS``.

    A launcher that hard-codes ``fast=True`` must stay overridable from the
    shell, or a user who needs their documents back has to edit code.
    """
    with _agent(env={"GAIA_FAST": "0"}, fast=True) as agent:
        assert agent.config.fast is False
        assert "query_documents" in agent._tools_registry


# ---------------------------------------------------------------------------
# Mailbox consent contract
# ---------------------------------------------------------------------------


def _requirement(connector_id):
    return next(
        (cr for cr in GaiaAgent.REQUIRED_CONNECTORS if cr.connector_id == connector_id),
        None,
    )


def test_required_connectors_declare_gmail_read_compose_and_calendar_only():
    """One consent reads and writes mail, never modify, never permanent delete;
    calendar is requested, not required, so mail stays usable alone."""
    from gaia.agents.tools._calendar.scopes import SCOPE_GOOGLE_CALENDAR_EVENTS
    from gaia.agents.tools._email.scopes import (
        SCOPE_GMAIL_COMPOSE,
        SCOPE_GMAIL_MODIFY,
        SCOPE_GMAIL_READONLY,
    )

    google = _requirement("google")
    assert google is not None, "the flagship declares no Google mailbox requirement"
    assert list(google.scopes) == [
        SCOPE_GMAIL_READONLY,
        SCOPE_GMAIL_COMPOSE,
        SCOPE_GOOGLE_CALENDAR_EVENTS,
    ]
    assert list(google.required_scopes) == [SCOPE_GMAIL_READONLY, SCOPE_GMAIL_COMPOSE]
    assert SCOPE_GMAIL_MODIFY not in google.scopes
    assert "https://mail.google.com/" not in google.scopes


def test_microsoft_requires_mail_but_only_requests_calendar():
    from gaia.agents.tools._calendar.scopes import SCOPE_GRAPH_CALENDARS_READWRITE
    from gaia.agents.tools._email.scopes import (
        SCOPE_MAIL_READ,
        SCOPE_MAIL_READWRITE,
        SCOPE_MAIL_SEND,
    )

    microsoft = _requirement("microsoft")
    # Mail.Read is requested so a read-only Connect can ask for it alone.
    assert list(microsoft.scopes) == [
        SCOPE_MAIL_READ,
        SCOPE_MAIL_READWRITE,
        SCOPE_MAIL_SEND,
        SCOPE_GRAPH_CALENDARS_READWRITE,
    ]
    assert list(microsoft.required_scopes) == [SCOPE_MAIL_READWRITE, SCOPE_MAIL_SEND]


def test_both_mailbox_requirements_say_which_mailbox_they_are_for():
    """`reason` is the sentence shown in the OAuth consent dialog."""
    for connector_id, mailbox in (("google", "gmail"), ("microsoft", "outlook")):
        requirement = _requirement(connector_id)
        assert requirement is not None
        assert mailbox in requirement.reason.lower()


def test_every_declared_scope_has_a_consent_description():
    """A scope with no description renders as a raw URL to the user."""
    from gaia.connectors.providers.google import (
        SCOPE_DESCRIPTIONS as GOOGLE_DESCRIPTIONS,
    )
    from gaia.connectors.providers.microsoft import (
        SCOPE_DESCRIPTIONS as MICROSOFT_DESCRIPTIONS,
    )

    descriptions = {
        "google": GOOGLE_DESCRIPTIONS,
        "microsoft": MICROSOFT_DESCRIPTIONS,
    }
    for requirement in GaiaAgent.REQUIRED_CONNECTORS:
        known = descriptions.get(requirement.connector_id)
        if known is None:
            continue
        missing = [s for s in requirement.scopes if s not in known]
        assert not missing, (
            f"{requirement.connector_id} declares {missing} with no entry in that "
            "provider's SCOPE_DESCRIPTIONS, so the consent dialog would show the "
            "raw scope URL"
        )


def _triples(requirements):
    return sorted((cr.connector_id, tuple(cr.scopes), cr.reason) for cr in requirements)


def test_the_published_registration_declares_both_mailbox_requirements():
    """The registration is what the connectors CLI and the UI read. Publishing
    an empty list made `--grant-agent installed:gaia` refuse to run."""
    published = {cr.connector_id: cr for cr in build_gaia().required_connections}

    from gaia.agents.tools._email.scopes import DECLARED_SCOPES

    assert set(published) == {"google", "microsoft"}
    assert tuple(published["google"].required_scopes) == DECLARED_SCOPES["google"]
    assert tuple(published["microsoft"].required_scopes) == DECLARED_SCOPES["microsoft"]


def test_the_registration_and_the_class_cannot_drift():
    """Two hand-maintained copies is how the agent came to ask for one thing and
    publish another; this fails the moment they disagree."""
    assert _triples(build_gaia().required_connections) == _triples(
        GaiaAgent.REQUIRED_CONNECTORS
    )


def test_the_callable_entry_point_publishes_the_requirements_to_the_registry():
    """Through real entry-point discovery, because a stub registry is exactly
    what hid this: the callable form never consulted the agent class."""
    import importlib.metadata

    pytest.importorskip("gaiapy")
    installed = {ep.name for ep in importlib.metadata.entry_points(group="gaia.agent")}
    if "gaia" not in installed:
        pytest.fail(
            "the 'gaia' entry point is not installed, so this test cannot "
            f"exercise real discovery (group 'gaia.agent' has: {sorted(installed)}). "
            "Install the hub package: pip install -e hub/agents/gaia/python"
        )

    from gaia.agents.registry import AgentRegistry
    from gaia.connectors.api import resolve_declared_scopes

    registry = AgentRegistry()
    registry.discover_installed_agents()

    assert resolve_declared_scopes(registry, "google", ["installed:gaia"]) == {
        "installed:gaia": [
            "https://www.googleapis.com/auth/calendar.events",
            "https://www.googleapis.com/auth/gmail.compose",
            "https://www.googleapis.com/auth/gmail.readonly",
        ]
    }
    assert resolve_declared_scopes(registry, "microsoft", ["installed:gaia"]) == {
        "installed:gaia": [
            "https://graph.microsoft.com/Calendars.ReadWrite",
            "https://graph.microsoft.com/Mail.Read",
            "https://graph.microsoft.com/Mail.ReadWrite",
            "https://graph.microsoft.com/Mail.Send",
        ]
    }


def test_building_the_registration_does_not_import_the_heavy_agent_module():
    """Discovery runs on every CLI invocation that lists agents, so reading the
    requirements off the agent class would put its whole import cost there."""
    import os
    import subprocess
    import sys

    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
    probe = (
        "import sys\n"
        "from gaiapy import build_gaia\n"
        "build_gaia()\n"
        "print('gaia_reference.agent' in sys.modules)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert result.stdout.strip() == "False", result.stderr
