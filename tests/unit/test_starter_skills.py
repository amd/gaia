# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Guards for the shipped starter skill pack (issue #893).

The pack is the product's first impression and doubles as documentation, so the
bar is higher than "the YAML parses": every skill must validate against the
Phase 1 contract, declare only permissions this phase can honor, and name only
tools that actually exist in the registry. A skill that parses but cannot run is
worse than a missing one.

Every generic guard iterates the hub's skills lane (``hub/skills/``) rather than
a hardcoded list, so a newly added skill — AMD's or a contributor's — is covered
automatically. Only the guards about AMD's own pack (starter-pack provenance and
the MIT license) are scoped to :data:`STARTER_PACK`, an explicit list rather than
"skills that declare provenance": a starter skill that lost its provenance block
would otherwise drop out of the check instead of failing it, and an outside skill
cannot claim the pack just by adding the block.

All roots are ``tmp_path``-scoped and every CLI subprocess runs with ``HOME``
and ``GAIA_CONFIG_DIR`` redirected, so nothing here reads or writes the
developer's real ``~/.gaia/skills`` or ``~/.claude/skills``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from gaia.skills import parse_skill_file, validate_skill
from gaia.skills.format import parse_skill
from gaia.skills.manager import SkillManager
from gaia.skills.permissions import (
    connector_requirements,
    refuse_unbridged_permissions,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
STARTER_ROOT = REPO_ROOT / "hub" / "skills"

#: Marks every skill in the pack, so consumers can group them (issue #893).
PROVENANCE_SOURCE = "starter-pack"

#: AMD's starter pack. Adding a skill to the pack means adding it here.
STARTER_PACK = frozenset(
    {
        "analyze-recording",
        "automations",
        "browser-pane",
        "calculators",
        "calendar",
        "check-in",
        "coding",
        "daily-brief",
        "data-explore",
        "dictation",
        "document-brief",
        "file-ops",
        "github-triage",
        "guides",
        "image-gen",
        "inbox-triage",
        "log-triage",
        "meeting-actions",
        "music-gen",
        "office-docs",
        "price-watch",
        "recommendations",
        "report-from-sources",
        "research-report",
        "rss-digest",
        "send-email",
        "slide-decks",
        "source-watch",
        "summarize",
        "transcribe-meeting",
    }
)


def _starter_dirs() -> list[Path]:
    """Every skill directory in the pack, sorted."""
    return sorted(d for d in STARTER_ROOT.iterdir() if (d / "SKILL.md").is_file())


def _ids(paths: list[Path]) -> list[str]:
    return [p.name for p in paths]


STARTER_DIRS = _starter_dirs()
PACK_DIRS = [d for d in STARTER_DIRS if d.name in STARTER_PACK]


def test_the_starter_pack_is_not_empty():
    """A globbed suite silently passes when the glob finds nothing."""
    assert STARTER_DIRS, f"No starter skills found under {STARTER_ROOT}"


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_parses_and_validates(skill_dir: Path):
    """The core guard: every shipped skill satisfies the Phase 1 contract.

    ``parse_skill_file`` also enforces ``name`` == directory name.
    """
    skill = parse_skill_file(skill_dir)
    validate_skill(skill, source=str(skill_dir))

    assert skill.name == skill_dir.name
    assert skill.description.strip()
    assert skill.body.strip(), "a starter skill with no procedure teaches nothing"


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_round_trips_byte_identical(skill_dir: Path):
    """Rewriting a skill must not lose the fields GAIA does not model."""
    skill = parse_skill_file(skill_dir)
    assert parse_skill(skill.to_markdown()) == skill


def test_every_starter_pack_skill_is_in_the_lane():
    """A pack name with no directory would leave its pack checks silently unrun."""
    missing = sorted(STARTER_PACK - {d.name for d in STARTER_DIRS})
    assert not missing, f"STARTER_PACK names skills not in {STARTER_ROOT}: {missing}"


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_skill_provenance_matches_the_starter_pack_list(skill_dir: Path):
    """Pack skills are attributable to it (issue #893); no other skill claims it."""
    skill = parse_skill_file(skill_dir)
    provenance = skill.gaia.extra.get("provenance") or {}

    if skill_dir.name in STARTER_PACK:
        assert provenance, f"{skill.name} is missing metadata.gaia.provenance"
        assert provenance.get("source") == PROVENANCE_SOURCE
    else:
        assert provenance.get("source") != PROVENANCE_SOURCE, (
            f"{skill.name} claims provenance.source {PROVENANCE_SOURCE!r} but is "
            "not in STARTER_PACK; drop the claim (only AMD's pack carries it)"
        )


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_skill_has_a_publishable_version(skill_dir: Path):
    """Release publishing refuses a missing or ``0.0.0`` version."""
    skill = parse_skill_file(skill_dir)

    assert skill.version and skill.version != "0.0.0"


@pytest.mark.parametrize("skill_dir", PACK_DIRS, ids=_ids(PACK_DIRS))
def test_starter_pack_skill_is_mit_licensed(skill_dir: Path):
    assert parse_skill_file(skill_dir).license == "MIT"


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_declares_no_refused_permission(skill_dir: Path):
    """v1 honors connector-bridged domains only.

    A skill declaring ``filesystem``/``shell``/``database``/``desktop``/``env``
    is refused at load, so shipping one would ship a skill that cannot run.
    """
    skill = parse_skill_file(skill_dir)
    refuse_unbridged_permissions(skill.parsed_permissions(), skill_name=skill.name)


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_permissions_resolve_against_the_real_catalog(skill_dir: Path):
    """``mcp:connect:<id>`` must name a connector that actually exists.

    Resolution runs against the live catalog (no injected ids), so a starter
    skill can never point at a connector the user cannot configure.
    """
    skill = parse_skill_file(skill_dir)
    requirements = connector_requirements(
        skill.parsed_permissions(), skill_name=skill.name
    )

    for permission in skill.parsed_permissions():
        if permission.domain == "mcp" and not permission.grants_nothing:
            assert any(
                r.connector_id == permission.scope for r in requirements
            ), f"{skill.name}: {permission} did not resolve to a connector requirement"


# ----------------------------------------------------------------------
# The honesty guard: tools_required must name tools that really exist
# ----------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry_tool_names(tmp_path_factory) -> frozenset[str]:
    """Tool names the mixins a starter skill may target actually register.

    Registrars are invoked on bare stubs — they only close over ``self`` inside
    the tool bodies — so this is the real registration path, not a copy of a
    name list that could drift.
    """
    from gaia.agents.base.memory import MemoryMixin
    from gaia.agents.base.tools import _TOOL_REGISTRY
    from gaia.agents.tools.audio_generation_tools import AudioGenerationToolsMixin
    from gaia.agents.tools.audio_tools import AudioToolsMixin
    from gaia.agents.tools.browser_tools import BrowserToolsMixin
    from gaia.agents.tools.cli_setup_tools import CliSetupToolsMixin
    from gaia.agents.tools.code_index_tools import CodeIndexToolsMixin
    from gaia.agents.tools.dictation_tools import DictationToolsMixin
    from gaia.agents.tools.email_tools import EmailToolsMixin
    from gaia.agents.tools.file_io_tools import FileIOToolsMixin
    from gaia.agents.tools.file_tools import FileSearchToolsMixin
    from gaia.agents.tools.filesystem_tools import FileSystemToolsMixin
    from gaia.agents.tools.rag_tools import RAGToolsMixin
    from gaia.agents.tools.scratchpad_tools import ScratchpadToolsMixin
    from gaia.agents.tools.shell_tools import ShellToolsMixin
    from gaia.agents.tools.user_input_tools import UserInputToolsMixin
    from gaia.agents.tools.wait_tools import WaitToolsMixin
    from gaia.sd.mixin import SDToolsMixin

    class _Stub:
        """Enough surface for the registrars.

        ``_memory_store`` must be non-None or memory registration is skipped;
        ``_bookmarks`` is read by the filesystem registrar, and
        ``_repeat_install_refusal`` by the CLI setup one.
        """

        _memory_store = object()
        _bookmarks = None
        _repeat_install_refusal = None

        def _get_memory_store(self):
            return self._memory_store

    registrars = [
        (BrowserToolsMixin, "register_browser_tools"),
        (RAGToolsMixin, "register_rag_tools"),
        (ScratchpadToolsMixin, "register_scratchpad_tools"),
        (FileIOToolsMixin, "register_file_io_tools"),
        (FileSearchToolsMixin, "register_file_search_tools"),
        (FileSystemToolsMixin, "register_filesystem_tools"),
        (ShellToolsMixin, "register_shell_tools"),
        (CodeIndexToolsMixin, "register_code_index_tools"),
        (AudioToolsMixin, "register_audio_tools"),
        (MemoryMixin, "register_memory_tools"),
        (EmailToolsMixin, "register_email_tools"),
        (WaitToolsMixin, "register_wait_tools"),
        (UserInputToolsMixin, "register_user_input_tools"),
        (DictationToolsMixin, "register_dictation_tools"),
        (CliSetupToolsMixin, "register_cli_setup_tools"),
    ]

    before = dict(_TOOL_REGISTRY)
    try:
        # Start from an empty registry: names left behind by an earlier test
        # must not count as "real tools" or the honesty guard passes vacuously.
        _TOOL_REGISTRY.clear()
        for mixin, method in registrars:
            getattr(mixin, method)(_Stub())
        # SD registers inside ``init_sd`` rather than a ``register_*`` method,
        # so it needs the initializer — and an explicit output_dir, or it
        # mkdirs ``.gaia/`` into the developer's cwd. No server is contacted.
        SDToolsMixin.init_sd(
            _Stub(), output_dir=str(tmp_path_factory.mktemp("sd-images"))
        )
        # Like SDToolsMixin, audio registers through an initializer. This only
        # creates a temporary directory; no Lemonade request is issued.
        AudioGenerationToolsMixin.init_audio_generation(
            _Stub(), output_dir=str(tmp_path_factory.mktemp("audio-generations"))
        )
        names = frozenset(_TOOL_REGISTRY)
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(before)
    return names | _chat_agent_inline_tools()


def _chat_agent_inline_tools() -> frozenset[str]:
    """Tools ChatAgent registers inline in ``_register_tools`` (no mixin).

    The flagship gaia agent inherits ChatAgent, so a starter skill may target
    these too. Instantiating ChatAgent here would drag in an LLM client, so
    each name is instead verified against the agent's source: the ``def``
    must exist in ``agent.py`` or the name is dropped — keeping this list
    incapable of drifting past a rename.
    """
    # Ships with the flagship gaia-agent-gaia wheel, which the core-only test
    # job does not install; skip rather than judge the list against nothing.
    gaiapy = pytest.importorskip("gaiapy")

    source = (
        Path(gaiapy.__file__).parent.parent / "gaia_reference" / "chat_agent.py"
    ).read_text(encoding="utf-8")
    inline = {
        "execute_python_file",
        "run_python",
        "list_files",
        "text_to_speech",
    }
    return frozenset(t for t in inline if f"def {t}(" in source)


def test_registry_fixture_actually_registered_something(registry_tool_names):
    """Guards the guard: an empty set would make the check below vacuous."""
    assert {
        "search_web",
        "fetch_page",
        "query_documents",
        "recall",
        # SD registers via init_sd, not a register_* method — if that call
        # starts failing quietly, image-gen's honesty check goes vacuous.
        "generate_image",
        "list_audio_generation_models",
        "generate_music",
        "generate_sound_effect",
    } <= registry_tool_names


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_tools_required_are_real_tools(
    skill_dir: Path, registry_tool_names
):
    """Every consumed tool name exists.

    ``tools_required`` is unvalidated by the Phase 1 loader, so a typo would
    ship silently and the skill's procedure would reference a tool the model
    never has. This test is what keeps the pack executable.
    """
    skill = parse_skill_file(skill_dir)
    unknown = sorted(set(skill.gaia.tools_required) - registry_tool_names)

    assert not unknown, (
        f"{skill.name} declares tools_required that no mixin registers: "
        f"{', '.join(unknown)}"
    )


def test_no_two_starter_skills_claim_the_same_loads_with_tool():
    """A tool that loads a skill must say which one; shared, it can't."""
    claims: dict[str, list[str]] = {}
    for skill_dir in STARTER_DIRS:
        for tool in parse_skill_file(skill_dir).gaia.loads_with:
            claims.setdefault(tool, []).append(skill_dir.name)

    shared = {tool: names for tool, names in claims.items() if len(names) > 1}
    assert not shared, f"loads_with tools claimed by more than one skill: {shared}"


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_with_a_shell_grant_declares_run_shell_command(skill_dir: Path):
    """A ``shell:execute:*`` grant is only usable through ``run_shell_command``.

    Loading a skill brings the tools it declares, so a shell grant without the
    one tool that consumes it leaves the model unable to run the command.
    """
    skill = parse_skill_file(skill_dir)
    shell_grants = [
        str(p)
        for p in skill.parsed_permissions()
        if p.domain == "shell" and not p.grants_nothing
    ]
    if not shell_grants:
        return

    assert "run_shell_command" in skill.gaia.tools_required, (
        f"{skill.name} grants {', '.join(shell_grants)} but does not declare "
        "run_shell_command in tools_required"
    )


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_body_mentions_the_tools_it_declares(skill_dir: Path):
    """A declared tool the procedure never uses is a stale manifest."""
    skill = parse_skill_file(skill_dir)
    unmentioned = [t for t in skill.gaia.tools_required if t not in skill.body]

    assert not unmentioned, (
        f"{skill.name} declares {', '.join(unmentioned)} in tools_required but "
        "never references them in the procedure"
    )


# ----------------------------------------------------------------------
# Semantic guards on the procedure text
#
# Naming a real tool is not enough — a body can call a real tool with an
# argument the tool rejects, which fails only at runtime in front of a user.
# ----------------------------------------------------------------------

_CATEGORY_ARG = re.compile(r"""category\s*=\s*["']([a-z_]+)["']""")
_SQL_FROM = re.compile(r"\bFROM\s+([A-Za-z_<][\w<>_]*)", re.IGNORECASE)


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_uses_only_real_memory_categories(skill_dir: Path):
    """``remember``/``recall`` reject an unknown category.

    ``remember`` returns a validation error and ``recall`` silently matches
    nothing, so an invented category breaks a memory skill in the one place a
    user would never think to look.
    """
    from gaia.agents.base.memory_store import VALID_CATEGORIES

    skill = parse_skill_file(skill_dir)
    used = set(_CATEGORY_ARG.findall(skill.body))
    unknown = sorted(used - set(VALID_CATEGORIES))

    assert not unknown, (
        f"{skill.name} passes category={unknown} to a memory tool, but the "
        f"store only accepts {sorted(VALID_CATEGORIES)}"
    )


_START_LINE_ARG = re.compile(r"\bstart_line\s*=\s*([^,)]+)")
_START_LINE_MINUS = re.compile(r"\w\s*-\s*\w")


def _unclamped_start_lines(text: str) -> list:
    """``start_line=`` values that subtract without a ``max(1, ...)`` floor."""
    return [
        arg.strip()
        for arg in _START_LINE_ARG.findall(text)
        if _START_LINE_MINUS.search(arg) and not arg.strip().startswith("max(1")
    ]


@pytest.mark.parametrize(
    "text, flagged",
    [
        ("read_file(p, start_line=line - 30, end_line=line + 10)", ["line - 30"]),
        ("read_file(p, start_line=n-5)", ["n-5"]),
        ("read_file(p, start_line=max(1, line - 30), end_line=line)", []),
        ("read_file(p, start_line=1, end_line=40)", []),
        ("read_file(p, start_line=line, end_line=line + 10)", []),
        ("start_line is 1-based", []),
    ],
)
def test_unclamped_start_line_detector(text: str, flagged: list):
    assert _unclamped_start_lines(text) == flagged


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_read_window_never_starts_below_line_one(skill_dir: Path):
    """``read_file`` rejects ``start_line`` below 1, so ``line - N`` needs a floor."""
    skill = parse_skill_file(skill_dir)
    bad = _unclamped_start_lines(skill.body)

    assert not bad, (
        f"{skill.name} computes start_line={bad} with no max(1, ...) floor; "
        "near the top of a file that asks read_file for line 0 or lower"
    )


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_references_never_start_below_line_one(skill_dir: Path):
    """Reference files are loaded into the turn too, so they need the same floor."""
    bad = {
        ref.name: found
        for ref in sorted((skill_dir / "references").glob("*.md"))
        if (found := _unclamped_start_lines(ref.read_text(encoding="utf-8")))
    }

    assert not bad, (
        f"{skill_dir.name} references compute start_line with no max(1, ...) "
        f"floor: {bad}"
    )


def test_data_explore_counts_records_before_inserting_them():
    """Three notes after twelve months inflated the count to fifteen on RC16."""
    body = " ".join(parse_skill_file(STARTER_ROOT / "data-explore").body.split())
    before, insert, after = body.partition("insert_data(")
    assert insert
    assert "Count the source records" in before
    assert "Set aside" in before and "footnotes" in before
    assert "Keep real records with missing fields" in before
    assert "Load everything" not in after
    assert "SELECT COUNT(*) FROM scratch_" in after


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_scratchpad_sql_uses_the_table_prefix(skill_dir: Path):
    """Scratchpad tables are only reachable through their ``scratch_`` prefix.

    A query without it errors, so example SQL that omits the prefix teaches the
    model the one thing guaranteed to fail.
    """
    from gaia.scratchpad.service import ScratchpadService

    skill = parse_skill_file(skill_dir)
    if "query_data" not in skill.gaia.tools_required:
        pytest.skip("not a scratchpad skill")

    prefix = ScratchpadService.TABLE_PREFIX
    unprefixed = [
        table
        for table in _SQL_FROM.findall(skill.body)
        if not table.lower().startswith(prefix)
    ]

    assert not unprefixed, (
        f"{skill.name} shows SQL selecting FROM {unprefixed} without the "
        f"{prefix!r} prefix; those queries cannot resolve"
    )


# ----------------------------------------------------------------------
# Discovery + loading through the shipped runtime
# ----------------------------------------------------------------------


@pytest.fixture
def installed_pack(tmp_path: Path) -> Path:
    """The whole pack copied into a tmp user root (never ``~/.gaia``)."""
    user_root = tmp_path / "gaia-home" / "skills"
    user_root.mkdir(parents=True)
    for skill_dir in STARTER_DIRS:
        shutil.copytree(skill_dir, user_root / skill_dir.name)
    return user_root


@pytest.fixture
def pack_manager(installed_pack: Path, tmp_path: Path) -> SkillManager:
    """A manager over the tmp pack, with Claude roots pointed at an empty dir."""
    return SkillManager(
        user_skills_root=installed_pack,
        claude_skill_dirs=[tmp_path / "claude-skills"],
    )


def test_every_starter_skill_is_discovered(pack_manager: SkillManager):
    discovered = pack_manager.discover()

    assert not pack_manager.discovery_errors
    assert set(discovered) == {d.name for d in STARTER_DIRS}


@pytest.mark.parametrize("skill_dir", STARTER_DIRS, ids=_ids(STARTER_DIRS))
def test_starter_skill_loads_with_its_body(skill_dir: Path, pack_manager: SkillManager):
    """Level 2 disclosure: the manager returns the full procedure."""
    skill = pack_manager.load(skill_dir.name)

    assert skill.root == "user"
    assert skill.body.strip()


def test_starter_skill_loads_into_an_agent(pack_manager: SkillManager):
    """``Agent.load_skill`` scopes an instruction-only skill's body in.

    Binds the real unbound methods so this covers the shipped code path rather
    than a reimplementation of it.
    """
    from gaia.agents.base.agent import Agent

    class _StubAgent:
        REQUIRED_CONNECTORS: list = []
        SKILL_DIRS: list = []
        _instance_tools = None
        _skill_manager = None
        _loaded_skills = None
        _active_skill_filter = None

        skill_manager = Agent.skill_manager
        loaded_skills = Agent.loaded_skills
        granted_binaries = Agent.granted_binaries
        _tools_registry = Agent._tools_registry
        _format_tools_for_prompt = Agent._format_tools_for_prompt
        _note_skill_active = Agent._note_skill_active
        _pin_skill_body = Agent._pin_skill_body
        load_skill = Agent.load_skill
        unload_skill = Agent.unload_skill
        _drop_skill_tools = Agent._drop_skill_tools
        get_skills_system_prompt = Agent.get_skills_system_prompt

        def rebuild_system_prompt(self):
            return None

    agent = _StubAgent()
    skill = agent.load_skill("research-report", manager=pack_manager)

    assert skill.name == "research-report"
    assert "Research Report" in agent.get_skills_system_prompt()
    # network:read bridges to a declared connector requirement.
    assert any(r.connector_id == "network" for r in agent.REQUIRED_CONNECTORS)

    assert agent.unload_skill("research-report") is True


def test_rss_digest_registers_its_declared_tool(pack_manager: SkillManager):
    """A tool-providing skill really registers its @tool.

    Proves the manifest matches ``tools.py`` — the loader refuses on any
    signature drift, so this is a live contract check, not a formality.
    """
    from gaia.agents.base.tools import _TOOL_REGISTRY
    from gaia.skills.loader import register_skill_tools, unregister_skill_tools

    skill = pack_manager.load("rss-digest")
    before = dict(_TOOL_REGISTRY)
    try:
        registered = register_skill_tools(skill)

        assert "rss-digest/fetch_rss" in registered
        entry = registered["rss-digest/fetch_rss"]
        assert set(entry["parameters"]) == {"url", "max_entries"}
        assert entry["parameters"]["url"]["required"] is True
        assert entry["parameters"]["max_entries"]["required"] is False

        # The tool runs and reports bad input instead of inventing a feed.
        result = entry["function"](url="https://example.invalid/feed", max_entries=0)
        assert "error" in result
    finally:
        unregister_skill_tools("rss-digest")
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(before)


def _load_rss_tools():
    """Import the skill's ``tools.py`` as a module, without registering it."""
    import importlib.util

    path = STARTER_ROOT / "rss-digest" / "tools.py"
    spec = importlib.util.spec_from_file_location("starter_rss_digest_tools", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_RSS_2_0 = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>Example Feed</title>
<item><title>First</title><link>https://example.com/1</link>
<pubDate>Mon, 01 Jan 2029 00:00:00 GMT</pubDate>
<description>One</description></item>
<item><title>Second</title><link>https://example.com/2</link></item>
</channel></rss>"""

_ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Atom Feed</title>
<entry><title>Alpha</title><link href="https://example.com/a"/>
<updated>2029-01-01T00:00:00Z</updated><summary>A</summary></entry>
</feed>"""


def test_fetch_rss_parses_rss_2_0():
    """The RSS branch, exercised without network."""
    result = _load_rss_tools().parse_feed(_RSS_2_0, source="x", max_entries=10)

    assert result["feed_title"] == "Example Feed"
    assert result["count"] == 2
    assert result["entries"][0]["title"] == "First"
    assert result["entries"][0]["link"] == "https://example.com/1"


def test_fetch_rss_parses_atom_and_reads_link_from_href():
    """Atom puts the URL in an attribute, not the element text."""
    result = _load_rss_tools().parse_feed(_ATOM, source="x", max_entries=10)

    assert result["feed_title"] == "Atom Feed"
    assert result["entries"][0]["link"] == "https://example.com/a"


def test_fetch_rss_honors_max_entries():
    result = _load_rss_tools().parse_feed(_RSS_2_0, source="x", max_entries=1)

    assert result["count"] == 1


@pytest.mark.parametrize(
    "payload, expected",
    [
        (b"<html><body>not a feed</body></html>", "no RSS <item>"),
        (b"<rss><channel><title>t</title></channel></rss>", "no RSS <item>"),
        (b"not xml at all <<<", "did not parse"),
        (
            b'<?xml version="1.0"?><!DOCTYPE l [<!ENTITY a "b">]><rss><item/></rss>',
            "DTD",
        ),
    ],
    ids=["html", "empty-feed", "malformed", "doctype"],
)
def test_fetch_rss_fails_loudly_instead_of_returning_an_empty_digest(
    payload: bytes, expected: str
):
    """ "Nothing published" and "I could not read this" must never look alike.

    The DTD case also covers the entity-expansion vector: stdlib ElementTree
    expands entities, so a feed carrying a DTD is refused rather than parsed.
    """
    result = _load_rss_tools().parse_feed(payload, source="x", max_entries=10)

    assert "error" in result, f"expected an error, got {result}"
    assert expected in result["error"]
    assert "entries" not in result


def test_fetch_rss_refuses_a_dtd_hidden_behind_prolog_padding():
    """The DTD guard must not be escapable by padding the prolog.

    A windowed scan of the first N bytes is bypassed by a large leading
    comment; the guard scans the whole prolog instead.
    """
    padded = (
        b'<?xml version="1.0"?>'
        + b"<!-- "
        + b"x" * 8000
        + b" -->"
        + b'<!DOCTYPE l [<!ENTITY a "b">]>'
        + b"<rss><item><title>t</title></item></rss>"
    )

    result = _load_rss_tools().parse_feed(padded, source="x", max_entries=10)

    assert "DTD" in result.get("error", "")


@pytest.mark.parametrize(
    "prolog_markup",
    [
        b"<!-- <a> -->",
        b"<!-- multi\nline <rss> -->",
        b"<?proc <a> ?>",
        b"<!-- unterminated <a>",
    ],
    ids=["comment", "multiline-comment", "processing-instruction", "unterminated"],
)
def test_fetch_rss_refuses_a_dtd_behind_prolog_markup_containing_a_tag(prolog_markup):
    """A comment or PI carrying a `<letter` run must not move the prolog boundary.

    Locating the root by searching for the first `<letter` lands inside such
    markup, leaving a following DOCTYPE outside the scanned prolog and back in
    the hands of ElementTree, which expands entities.
    """
    payload = (
        b'<?xml version="1.0"?>'
        + prolog_markup
        + b'<!DOCTYPE rss [<!ENTITY lol "LOL"><!ENTITY lol2 "&lol;&lol;">]>'
        + b"<rss><channel><item><title>&lol2;</title>"
        + b"<link>http://x</link></item></channel></rss>"
    )

    result = _load_rss_tools().parse_feed(payload, source="x", max_entries=10)

    assert "DTD" in result.get("error", "")
    # And nothing was expanded on the way to that refusal.
    assert "entries" not in result


def test_fetch_rss_still_parses_a_feed_with_an_ordinary_prolog_comment():
    """The stricter prolog scan must not start refusing legitimate feeds."""
    payload = (
        b'<?xml version="1.0"?>'
        b"<!-- generated by an ordinary feed builder -->"
        b"<rss><channel><title>Feed</title><item><title>Hello</title>"
        b"<link>http://x</link></item></channel></rss>"
    )

    result = _load_rss_tools().parse_feed(payload, source="x", max_entries=10)

    assert result.get("error") is None
    assert result["feed_title"] == "Feed"
    assert result["count"] == 1


@pytest.mark.parametrize(
    "description",
    [
        b"&lt;!DOCTYPE html&gt; escaped markup",
        b"<![CDATA[<!DOCTYPE html><p>x</p>]]>",
    ],
    ids=["escaped", "cdata"],
)
def test_fetch_rss_accepts_a_feed_whose_content_embeds_a_doctype(description: bytes):
    """Feeds routinely carry HTML in a description — that is content, not a DTD.

    Scanning the whole payload for ``<!DOCTYPE`` would reject these.
    """
    payload = (
        b'<?xml version="1.0"?><rss><channel><title>T</title><item>'
        b"<title>a</title><description>" + description + b"</description>"
        b"</item></channel></rss>"
    )

    result = _load_rss_tools().parse_feed(payload, source="x", max_entries=10)

    assert "error" not in result
    assert result["count"] == 1


# ----------------------------------------------------------------------
# price-watch step order
#
# A pre-fetch save fired on plain re-checks and, once refused, displaced the
# report; saving the fetched price on "watch this at $X" overwrote the user's
# baseline, and skipping the fetch left the user without today's price.
# ----------------------------------------------------------------------


def _price_watch_paths() -> tuple[str, str]:
    body = parse_skill_file(STARTER_ROOT / "price-watch").body
    watch = re.search(r"^### Watch\b(.+?)(?=^### |^## )", body, re.M | re.S)
    check = re.search(r"^### Check\b(.+?)(?=^### |^## )", body, re.M | re.S)
    assert watch and check, "price-watch lost its Watch / Check sections"
    return watch.group(1), check.group(1)


def test_price_watch_watch_path_saves_the_stated_price_then_checks_now():
    watch, _ = _price_watch_paths()

    assert "stated by the user" in watch
    assert watch.index("remember(") < watch.index("Check the page now")
    assert "without asking first" in watch
    assert "already below" in watch
    assert re.search(r"Do \*\*not\*\* save the price you fetched", watch)
    assert "Never save a price the user did not state" in watch


def test_price_watch_check_path_fetches_then_reports_then_saves():
    _, check = _price_watch_paths()
    steps = re.findall(r"^(\d+)\. \*\*(.+?)\*\*", check, re.M)
    titles = [title.lower() for _, title in steps]

    assert [int(n) for n, _ in steps] == list(range(1, len(steps) + 1))
    order = [
        next(i for i, t in enumerate(titles) if key in t)
        for key in ("recall", "fetch", "extract", "report", "update")
    ]
    assert order == sorted(order), f"check steps out of order: {titles}"

    assert check.index("recall(") < check.index("fetch_page(")
    assert check.index("fetch_page(") < check.index("remember(")
    assert check.count("remember(") == 1, "the check path writes memory once"


def test_price_watch_saves_on_a_check_only_for_a_new_low():
    _, check = _price_watch_paths()
    update = check[check.index("**Update the low") :]

    assert "only if it is lower" in update
    assert "Record every observation" not in check


def test_price_watch_first_check_with_no_history_builds_a_baseline():
    """A watch with no stated price must still record something to compare to."""
    _, check = _price_watch_paths()
    update = check[check.index("**Update the low") :]
    title = update.splitlines()[0]

    assert "or if no price is recorded yet" in title
    assert "no history" in update and "baseline" in update

    guide = (REPO_ROOT / "docs" / "guides" / "starter-skills.mdx").read_text(
        encoding="utf-8"
    )
    section = guide[guide.index("### price-watch") :]
    section = section[: section.index("\n### ")]
    assert "no price is recorded yet" in " ".join(section.split())


def test_price_watch_a_refused_save_never_replaces_the_report():
    body = parse_skill_file(STARTER_ROOT / "price-watch").body

    assert "never replaces the report" in body
    assert "Give the report\nanyway" in body or "Give the report anyway" in body
    assert "not saved" in body


@pytest.mark.parametrize(
    "stale_rule",
    [
        "before anything else",
        "before** you fetch",
        "before you fetch",
        "even if they have not asked you to check",
    ],
)
def test_price_watch_has_no_unconditional_pre_fetch_save(stale_rule: str):
    body = parse_skill_file(STARTER_ROOT / "price-watch").body
    assert stale_rule not in body


# ----------------------------------------------------------------------
# source-watch step order
#
# Its record step saved page text memory refuses unasked, so nothing was
# recalled and an unchanged page was re-listed as news.
# ----------------------------------------------------------------------


def _source_watch_steps() -> tuple[str, list[str], dict[str, str]]:
    body = parse_skill_file(STARTER_ROOT / "source-watch").body
    procedure = re.search(r"^## Procedure\b(.+?)(?=^## )", body, re.M | re.S)
    assert procedure, "source-watch lost its Procedure section"
    text = procedure.group(1)
    starts = list(re.finditer(r"^(\d+)\. \*\*(.+?)\*\*", text, re.M | re.S))
    titles = [" ".join(m.group(2).split()).lower() for m in starts]
    assert [int(m.group(1)) for m in starts] == list(range(1, len(starts) + 1))
    steps = {}
    for i, m in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        steps[titles[i]] = " ".join(text[m.start() : end].split())
    return text, titles, steps


def _step(steps: dict[str, str], key: str) -> str:
    return next(body for title, body in steps.items() if key in title)


def test_source_watch_recalls_fetches_reports_then_saves():
    text, titles, _ = _source_watch_steps()
    order = [
        next(i for i, t in enumerate(titles) if key in t)
        for key in ("recall what", "fetch", "extract", "match", "report or", "record")
    ]

    assert order == sorted(order), f"steps out of order: {titles}"
    assert text.index("recall(") < text.index("fetch_page(")
    assert text.index("fetch_page(") < text.index("remember(")
    assert text.count("remember(") == 1, "the procedure writes memory once"
    assert "Report before any memory write" in " ".join(text.split())


def test_source_watch_counts_this_conversations_reports_as_seen():
    """Memory can hold nothing; a re-check in the same chat must still dedupe."""
    _, _, steps = _source_watch_steps()
    recall = _step(steps, "recall what")

    assert "earlier in this conversation" in recall
    assert "even when memory holds nothing" in recall
    assert '"nothing new"' in _step(steps, "report or")


def test_source_watch_saves_only_identifiers_and_only_when_asked():
    _, _, steps = _source_watch_steps()
    record = _step(steps, "record")
    call = re.search(r"remember\(fact=\"([^\"]+)\"", record)

    assert "only if the user asked you to remember or keep track" in record
    assert '"watch" or "check" alone is not that ask' in record
    assert call and call.group(1) == "<memory key>: <identifier>"
    assert "summary" not in call.group(1)


def test_source_watch_never_asks_for_the_memory_key_up_front():
    """A plain check uses no key; asking for one stalls the first fetch."""
    body = parse_skill_file(STARTER_ROOT / "source-watch").body
    configure = body[body.index("## Configure") : body.index("## Procedure")]
    key_row = next(line for line in configure.splitlines() if "Memory key" in line)

    assert "ask for any that are missing" not in configure
    assert "Never ask for the memory key" in configure
    assert "Optional" in key_row and "keep track" in key_row

    guide = (REPO_ROOT / "docs" / "guides" / "starter-skills.mdx").read_text(
        encoding="utf-8"
    )
    section = guide[guide.index("### source-watch") :]
    section = " ".join(section[: section.index("\n### ")].split())
    assert "A memory key is optional" in section


def test_source_watch_a_refused_save_never_replaces_the_report():
    body = " ".join(parse_skill_file(STARTER_ROOT / "source-watch").body.split())

    assert "never replaces the report" in body
    assert "Give the report anyway" in body
    assert "not saved" in body
    assert "Do not retry the save or stop to ask about it" in body


@pytest.mark.parametrize(
    "stale_rule",
    ["<one-line summary>", 'say "no new matches"', "Step 1 and step 6 need memory"],
)
def test_source_watch_drops_the_unconditional_summary_save(stale_rule: str):
    body = parse_skill_file(STARTER_ROOT / "source-watch").body
    assert stale_rule not in body


def test_source_watch_guide_matches_the_skill():
    guide = (REPO_ROOT / "docs" / "guides" / "starter-skills.mdx").read_text(
        encoding="utf-8"
    )
    section = guide[guide.index("### source-watch") :]
    section = " ".join(section[: section.index("\n### ")].split())

    assert "same conversation count as seen" in section
    assert "before any memory write" in section
    assert "never replaces the report" in section
    assert "suppress anything already reported via memory" not in section


def test_the_guide_consumes_lists_match_the_manifests():
    """The guide names each skill's tools; drift makes it quietly wrong."""
    guide = (REPO_ROOT / "docs" / "guides" / "starter-skills.mdx").read_text(
        encoding="utf-8"
    )
    sections = re.split(r"^### ", guide, flags=re.MULTILINE)[1:]

    documented = {}
    for section in sections:
        name = section.splitlines()[0].strip()
        match = re.search(r"- \*\*Consumes\*\* —(.+?)(?=\n- \*\*|\n\n)", section, re.S)
        if match:
            documented[name] = set(re.findall(r"`([a-z_]+)`", match.group(1)))

    assert documented, "no '**Consumes**' bullets found — did the guide change shape?"

    for skill_dir in STARTER_DIRS:
        skill = parse_skill_file(skill_dir)
        if skill.name not in documented:
            continue
        assert documented[skill.name] == set(skill.gaia.tools_required), (
            f"the guide's Consumes list for {skill.name} disagrees with its "
            f"tools_required: guide={sorted(documented[skill.name])} "
            f"manifest={sorted(skill.gaia.tools_required)}"
        )


def test_daily_brief_and_guide_do_not_underclaim_tts_or_scheduling():
    """#4252: daily-brief and the guide once said TTS doesn't exist — it does.

    ``text_to_speech`` is a real, always-registered ChatAgent tool
    (``gaiapy/chat_agent.py``), so a doc listing it as a missing capability
    tells the model to under-promise. Skill-aware scheduling genuinely is still
    missing (``gaia schedule add --skill`` is rejected, #6470), so that claim
    must stay.
    """
    gaiapy = pytest.importorskip("gaiapy")
    source = (
        Path(gaiapy.__file__).parent.parent / "gaia_reference" / "chat_agent.py"
    ).read_text(encoding="utf-8")
    assert "def text_to_speech(" in source

    daily_brief = (STARTER_ROOT / "daily-brief" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    guide = (REPO_ROOT / "docs" / "guides" / "starter-skills.mdx").read_text(
        encoding="utf-8"
    )
    for doc_name, text in (("daily-brief/SKILL.md", daily_brief), ("guide", guide)):
        lowered = text.lower()
        assert "text-to-speech" not in lowered or "text_to_speech" in text, (
            f"{doc_name} still talks about text-to-speech without naming the "
            "text_to_speech tool that already provides it"
        )
        assert (
            "not exposed as an agent tool" not in lowered
        ), f"{doc_name} still claims TTS is not an agent tool"
        assert (
            "not a tool an agent can call" not in lowered
        ), f"{doc_name} still claims TTS is not callable by an agent"

    # The scheduling limitation is still real — don't let a future edit
    # accidentally claim it works before #6470 actually lands.
    assert "gaia schedule add" in daily_brief
    assert "gaia schedule add --skill" in guide
    # #1019 is closed; the limitation must point at the issue that tracks it.
    assert "issues/6470" in daily_brief
    assert "issues/1019" not in daily_brief


def test_the_guides_run_a_skill_snippet_still_type_checks():
    """Pins the API that ``docs/guides/starter-skills.mdx`` tells users to call.

    The guide's only runnable snippet is ``ChatAgent(...).load_skill(name)``
    followed by ``process_query``. Renaming any of those would leave the guide
    quietly wrong, which is worse than no guide at all.
    """
    chat_agent = pytest.importorskip("gaia_reference.chat_agent")

    assert hasattr(chat_agent.ChatAgent, "load_skill")
    assert hasattr(chat_agent.ChatAgent, "unload_skill")
    assert hasattr(chat_agent.ChatAgent, "process_query")
    assert not hasattr(chat_agent.ChatAgent, "query"), (
        "ChatAgent grew a 'query' method — the guide documents 'process_query'; "
        "reconcile the two"
    )
    # The guide claims the default profile is the one that registers the web,
    # RAG, scratchpad, and memory tools these skills consume.
    assert chat_agent.ChatAgentConfig().prompt_profile == "full"


# ----------------------------------------------------------------------
# An outside skill — the building-skills guide's example — clears the
# generic guards, so the guide's "run this test" step is passable.
# ----------------------------------------------------------------------

_GUIDE_EXAMPLE = re.compile(
    r"```yaml\n(---\nname: csv-quality-report\n.*?)```", re.DOTALL
)


@pytest.fixture
def guide_example_skill(tmp_path: Path) -> Path:
    guide = (REPO_ROOT / "docs" / "guides" / "building-skills.mdx").read_text(
        encoding="utf-8"
    )
    match = _GUIDE_EXAMPLE.search(guide)
    assert match, "building-skills.mdx no longer shows the csv-quality-report SKILL.md"
    skill_dir = tmp_path / "csv-quality-report"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(match.group(1), encoding="utf-8")
    return skill_dir


def test_an_outside_skill_passes_the_generic_guards(guide_example_skill: Path):
    assert guide_example_skill.name not in STARTER_PACK
    for check in (
        test_starter_skill_parses_and_validates,
        test_starter_skill_round_trips_byte_identical,
        test_skill_provenance_matches_the_starter_pack_list,
        test_skill_has_a_publishable_version,
        test_starter_skill_declares_no_refused_permission,
        test_starter_skill_permissions_resolve_against_the_real_catalog,
        test_starter_skill_with_a_shell_grant_declares_run_shell_command,
        test_starter_skill_body_mentions_the_tools_it_declares,
        test_starter_skill_uses_only_real_memory_categories,
        test_starter_skill_scratchpad_sql_uses_the_table_prefix,
    ):
        check(guide_example_skill)


def test_an_outside_skill_names_only_real_tools(
    guide_example_skill: Path, registry_tool_names
):
    test_starter_skill_tools_required_are_real_tools(
        guide_example_skill, registry_tool_names
    )


def test_an_outside_skill_cannot_claim_the_starter_pack(guide_example_skill: Path):
    manifest = guide_example_skill / "SKILL.md"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "  gaia:\n",
            "  gaia:\n    provenance:\n      source: starter-pack\n",
            1,
        ),
        encoding="utf-8",
    )
    assert parse_skill_file(guide_example_skill).gaia.extra["provenance"]

    with pytest.raises(AssertionError, match="not in STARTER_PACK"):
        test_skill_provenance_matches_the_starter_pack_list(guide_example_skill)


# ----------------------------------------------------------------------
# Forkability — the pack's whole reason to exist
# ----------------------------------------------------------------------


def test_forking_a_starter_skill_produces_a_working_variant(tmp_path: Path):
    """Copy the directory, rename it and ``name``, edit — it still validates.

    This is the acceptance criterion from #893: a fork must be a working
    personal variant, not a broken copy.
    """
    fork_root = tmp_path / "skills"
    fork_root.mkdir()
    fork = fork_root / "gpu-restock-watch"
    shutil.copytree(STARTER_ROOT / "source-watch", fork)

    manifest = fork / "SKILL.md"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            "name: source-watch", "name: gpu-restock-watch", 1
        ),
        encoding="utf-8",
    )

    forked = parse_skill_file(fork)
    validate_skill(forked, source=str(fork))

    assert forked.name == "gpu-restock-watch"
    # The fork inherits the parent's contract, provenance included.
    assert forked.gaia.extra["provenance"]["source"] == PROVENANCE_SOURCE
    assert forked.gaia.tools_required == ["fetch_page", "recall", "remember"]

    manager = SkillManager(
        user_skills_root=fork_root, claude_skill_dirs=[tmp_path / "empty"]
    )
    assert "gpu-restock-watch" in manager.discover()


def test_a_fork_that_forgets_to_rename_is_rejected(tmp_path: Path):
    """The directory/``name`` mismatch fails loudly, with a fixable message."""
    from gaia.skills.errors import SkillValidationError

    fork = tmp_path / "my-watcher"
    shutil.copytree(STARTER_ROOT / "source-watch", fork)

    with pytest.raises(SkillValidationError, match="my-watcher"):
        parse_skill_file(fork)


# ----------------------------------------------------------------------
# The real CLI, end to end
# ----------------------------------------------------------------------


def _cli_env(home: Path) -> dict:
    env = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "GAIA_CONFIG_DIR": str(home / ".gaia"),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "PYTHONPATH": str(REPO_ROOT / "src"),
        "GAIA_MEMORY_DISABLED": "1",
    }
    # Windows loads winsock via SystemRoot, and `import asyncio` needs it — a
    # fully hermetic env kills every subprocess here with WinError 10106.
    for name in ("SystemRoot", "SystemDrive"):
        if name in os.environ:
            env[name] = os.environ[name]
    return env


def _gaia(*args: str, home: Path) -> subprocess.CompletedProcess:
    """Run ``gaia <args>`` with every skill root redirected into ``home``."""
    return subprocess.run(
        [sys.executable, "-m", "gaia.cli", *args],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        cwd=home,
        env=_cli_env(home),
        timeout=180,
        check=False,
    )


# Runs each argv through the real ``gaia.cli.main`` in one interpreter, so a
# long command list pays the CLI's multi-second cold import once, not per call.
_BATCH_DRIVER = """
import contextlib, io, json, sys
from gaia.cli import main

commands_path, results_path = sys.argv[1:]
with open(commands_path, encoding="utf-8") as f:
    commands = json.load(f)
results = []
for argv in commands:
    out, err = io.StringIO(), io.StringIO()
    sys.argv = ["gaia", *argv]
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            main()
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else int(exc.code is not None)
    results.append({"returncode": code, "stdout": out.getvalue(), "stderr": err.getvalue()})
with open(results_path, "w", encoding="utf-8") as f:
    json.dump(results, f)
"""


def _gaia_batch(
    commands: list[list[str]], home: Path
) -> list[subprocess.CompletedProcess]:
    """Run several ``gaia`` commands in order, in one fresh interpreter."""
    commands_path = home.parent / "batch-commands.json"
    results_path = home.parent / "batch-results.json"
    commands_path.write_text(json.dumps(commands), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-c", _BATCH_DRIVER, str(commands_path), str(results_path)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        cwd=home,
        env=_cli_env(home),
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    results = json.loads(results_path.read_text(encoding="utf-8"))
    assert len(results) == len(commands), proc.stderr
    return [
        subprocess.CompletedProcess(argv, r["returncode"], r["stdout"], r["stderr"])
        for argv, r in zip(commands, results)
    ]


@pytest.fixture
def cli_home(tmp_path: Path) -> Path:
    """An empty HOME so the CLI starts from true cold state."""
    home = tmp_path / "home"
    home.mkdir()
    return home


def test_cli_starts_from_cold_state_with_no_skills(cli_home: Path):
    """The user's real first run: nothing installed, and it says so."""
    result = _gaia("skill", "list", home=cli_home)

    assert result.returncode == 0, result.stderr
    assert "No skills found" in result.stdout


def test_cli_import_list_info_round_trip(cli_home: Path):
    """The documented flow from the guide, exercised as a user runs it."""
    source = STARTER_ROOT / "research-report"

    imported = _gaia("skill", "import", str(source), home=cli_home)
    assert imported.returncode == 0, imported.stderr
    assert (cli_home / ".gaia" / "skills" / "research-report" / "SKILL.md").is_file()

    listed = _gaia("skill", "list", "--json", home=cli_home)
    assert listed.returncode == 0, listed.stderr
    payload = json.loads(listed.stdout)
    names = {s["name"] for s in payload["skills"]}
    assert "research-report" in names
    assert not payload["errors"]

    info = _gaia("skill", "info", "research-report", "--json", home=cli_home)
    assert info.returncode == 0, info.stderr
    manifest = json.loads(info.stdout)
    assert manifest["permissions"] == ["network:read"]
    assert manifest["frontmatter"]["metadata"]["gaia"]["provenance"] == {
        "source": PROVENANCE_SOURCE
    }
    # Imported skills re-earn trust regardless of the tier they claim.
    assert manifest["security_tier"] == "experimental"


def _within_experimental_ceiling(skill_dir: Path) -> bool:
    from gaia.skills.errors import SkillPermissionError
    from gaia.skills.tiers import LOWEST_TIER, enforce_tier_ceiling

    skill = parse_skill_file(skill_dir)
    try:
        enforce_tier_ceiling(
            skill.parsed_permissions(), tier=LOWEST_TIER, skill_name=skill.name
        )
    except SkillPermissionError:
        return False
    return True


def test_batched_cli_keeps_each_commands_own_exit_code_and_stderr(cli_home: Path):
    """Batching must not let one command's failure pass, or leak into the next."""
    missing = str(cli_home / "no-such-skill")
    alone = _gaia("skill", "import", missing, home=cli_home)

    failed, listed = _gaia_batch(
        [["skill", "import", missing], ["skill", "list", "--json"]], home=cli_home
    )

    assert alone.returncode != 0
    assert failed.returncode == alone.returncode
    assert "no-such-skill" in failed.stderr
    assert listed.returncode == 0, listed.stderr
    assert "no-such-skill" not in listed.stderr
    assert json.loads(listed.stdout)["skills"] == []


def test_cli_imports_every_starter_skill(cli_home: Path):
    """Every pack skill imports, except those asking for more than 'experimental'.

    An import lands at 'experimental', so a skill wanting a local CLI is refused
    at import rather than granted it — it has to come from the hub instead.
    """
    importable = {d.name for d in STARTER_DIRS if _within_experimental_ceiling(d)}
    assert importable and importable != {d.name for d in STARTER_DIRS}

    results = _gaia_batch(
        [["skill", "import", str(d), "--allow-experimental"] for d in STARTER_DIRS],
        home=cli_home,
    )
    for skill_dir, result in zip(STARTER_DIRS, results):
        if skill_dir.name in importable:
            assert result.returncode == 0, f"{skill_dir.name}: {result.stderr}"
        else:
            assert result.returncode == 4, f"{skill_dir.name}: {result.stdout}"
            assert "ceiling" in result.stderr

    listed = _gaia("skill", "list", "--json", home=cli_home)
    payload = json.loads(listed.stdout)

    assert listed.returncode == 0, listed.stderr
    assert not payload["errors"]
    assert {s["name"] for s in payload["skills"]} == importable
