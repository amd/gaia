# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
# pylint: disable=protected-access

"""Runtime access to the skill library — discover, install, load, unload.

Makes the skill library reachable *from the conversation*: the model can see
what is installed, search the hub, install into ``~/.gaia/skills``, and activate
or deactivate a skill mid-session with the system prompt rebuilt underneath it —
no manifest edit, no restart.

Everything here is a thin, model-facing surface over machinery that already
exists — :class:`~gaia.skills.manager.SkillManager` for discovery,
:func:`gaia.skills.hub.search_skills` for the hub lane,
:func:`gaia.skills.install.install_skill` for the trust path, and the base
``Agent.load_skill`` / ``unload_skill`` for activation. Nothing is
reimplemented, and in particular **no check is re-derived**: an install from
here runs the same signature → tier → permission gauntlet as
``gaia skill install``.

Four deliberate refusals
------------------------
Trust decisions stay with the human, so these fail closed rather than prompting
a model that would happily approve itself:

* ``install_skill`` refuses an **experimental** (unsigned, unaudited) skill. Its
  ``tools.py`` would be imported into this process with this agent's access, so
  the opt-in belongs at a terminal (``gaia skill install <name>
  --allow-experimental``).
* ``install_skill`` refuses a **dangerous permission** grant — it passes a
  confirmer that always says no, so the interactive ``input()`` prompt in
  :mod:`gaia.skills.install` can never be answered by the chat stream.
* ``load_skill`` refuses a **code-bearing skill from ``.claude/skills``**. That
  root is a read-only import of another marketplace that GAIA's install path
  never signature-, tier-, or audit-checked, and the shared loader has no tier
  gate of its own (verified, not assumed) — so it would import that Python on a
  model-issued call. Instruction-only imports still load.
* Every disk-touching tool refuses a **name that is not a bare skill name**.
  :mod:`gaia.skills.naming` guards the substrate's own joins now, but this layer
  keeps its check: ``load_skill`` resolves through the manager and never reaches
  those joins, and the model needs a structured tool error naming the fix rather
  than a raised ``SkillValidationError``.

Each surfaces as an error naming what would proceed instead.

A fifth boundary defers rather than refuses: ``capture_skill`` lands a skill
from pasted text, a URL, or a folder, but any code it carries stays **inert**
(``gaia.skills.capture`` — instructions load, ``tools.py`` never imports) until
the human runs ``gaia skill promote <name>`` in a terminal.

Loading stays opt-in
--------------------
Registering these tools does not load anything. Skill bodies cost prompt tokens
(#2848), so the agent starts with no task skills active (always-on manifest
skills excepted); the model — or the user through it — has to ask.

Once loaded, a skill's body is not permanently resident either. GaiaAgent
re-evaluates every loaded skill each turn (``gaia.agents.base.skill_loader``)
and collapses an irrelevant one to a one-line menu entry instead of its full
body — a loaded GitHub skill no longer costs 15KB on a turn about something
else. ``load_skill`` is also the reactivation path: calling it again on a
skill that is already loaded brings its body straight back, whether or not
this turn's query matched it.
"""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path
from typing import Any, Dict, List, Set

from gaia.agents.base.model_features import FULL
from gaia.agents.base.surfaces import in_app
from gaia.agents.tools.search_scope import in_env_scope
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Registry names of every tool this mixin registers, in registration order.
#: ``gaia-agent.yaml``'s ``tools_count`` includes these, so this tuple is the one
#: place that has to change when the surface grows.
SKILL_LIBRARY_TOOL_NAMES = (
    "list_skills",
    "search_skill_hub",
    "install_skill",
    "capture_skill",
    "remove_skill",
    "load_skill",
    "unload_skill",
    "skill_status",
)

_DOCS_URL = "https://amd-gaia.ai/docs/spec/agent-skills"


#: "add the skill at C:/x/receipt-format", "install the skill from ~/skills/foo".
_SKILL_AT_PATH = re.compile(
    r"\b(?:add|install|capture|import)\b[^.?!\n]{0,30}?\bskill\b[^.?!\n]{0,20}?"
    r"\b(?:at|from|in)\s+(?:([`'\"])((?:[A-Za-z]:[\\/]|~[\\/]|/)[^`'\"\n]+)\1"
    r"|((?:[A-Za-z]:[\\/]|~[\\/]|/)[^\s`'\"]+))",
    re.IGNORECASE,
)
_DONT = re.compile(r"\b(?:don'?t|do\s+not|never|not\s+yet)\b", re.IGNORECASE)
#: Before the match in its sentence: a colon or open quote (pasted text) or "how".
_NOT_ASKED = re.compile(r"[:\"`“]|(?:^|\s)'|\bhow\b", re.IGNORECASE)


def uncaptured_skill_path(request: str, tools_called: Set[str]) -> str:
    """The folder the user asked to add as a skill when capture_skill never ran, or ""."""
    if "capture_skill" in tools_called:
        return ""
    from gaia.agents.base.memory import _own_words

    match, text = None, ""
    for part in _own_words(request or ""):
        for found in _SKILL_AT_PATH.finditer(part):
            # Pasted text or a how-to question names a path; it asks for nothing.
            if not _NOT_ASKED.search(re.split(r"[.?!\n]", part[: found.start()])[-1]):
                match, text = found, part
                break
        if match:
            break
    if not match:
        return ""
    # A "don't" near the request may hold it back; stay quiet rather than guess.
    if _DONT.search(text[max(0, match.start() - 40) : match.start()]) or _DONT.search(
        text[match.end() :]
    ):
        return ""
    return (match.group(2) or match.group(3)).rstrip(".,;:)?!")


def estimate_prompt_tokens(text: str) -> int:
    """Approximate prompt tokens for *text*, one per CJK character, else 4 chars."""
    from gaia.rag.text_units import estimate_tokens

    return estimate_tokens(text)


def _failure(action: str, exc: Exception, *, agent: Any) -> Dict[str, Any]:
    """Use the skills runtime's own advice for the caller's front-end."""
    from gaia.skills.errors import SkillError, SkillNotFoundError

    logger.warning("%s failed: %s: %s", action, type(exc).__name__, exc)
    app_message = (
        exc.app_message if in_app(agent) and isinstance(exc, SkillError) else None
    )
    if (
        app_message
        and action in ("load_skill", "remove_skill")
        and isinstance(exc, SkillNotFoundError)
    ):
        # An installed tool may be denied or absent from this turn's tool list.
        listed = getattr(agent, "_active_tool_filter", None)
        if (
            "list_skills" in agent._tools_registry
            and agent._tool_permitted("list_skills")
            and (listed is None or "list_skills" in listed)
        ):
            app_message += " Call list_skills to see the available skills."
    return {
        "status": "error",
        "action": action,
        "error_type": type(exc).__name__,
        "error": app_message or str(exc),
    }


def _failed_verification(agent: Any) -> Set[str]:
    """Skill names whose hub install failed verification in this agent session."""
    session = getattr(getattr(agent, "current_session", None), "session_id", None)
    state = getattr(agent, "_skills_failed_verification", None)
    if state is None or state[0] != session:
        state = (session, set())
        agent._skills_failed_verification = state
    return state[1]


def _reject_bad_name(
    action: str, name: str, *, plugin_skill: bool = False
) -> Dict[str, Any] | None:
    """Refuse anything that is not a bare skill name; ``None`` when it is fine.

    With *plugin_skill*, a Claude Code plugin's ``<plugin>:<skill>`` passes too:
    those are read-only, so only loading takes one, never a path join.

    The substrate validates the same names now (:mod:`gaia.skills.naming`); this
    stays so the model gets a structured tool error naming the fix rather than a
    raised exception. Validated against the canonical ``NAME_PATTERN`` rather
    than a hand-rolled check, so the two can't drift.
    """
    from gaia.skills.format import NAME_PATTERN, PLUGIN_SKILL_NAME_PATTERN

    text = (name or "").strip()
    if text and NAME_PATTERN.match(text):
        return None
    if text and plugin_skill and PLUGIN_SKILL_NAME_PATTERN.match(text):
        return None
    logger.warning("%s: refusing skill name %r", action, name)
    return {
        "status": "error",
        "action": action,
        "error": (
            f"{name!r} is not a skill name. A skill name is lowercase letters, "
            "digits, and internal hyphens — no slashes, no '..', no path. Pass "
            "the name exactly as list_skills or search_skill_hub reported it, "
            f"e.g. 'web-research'. See {_DOCS_URL}"
        ),
    }


def hub_install(
    agent: Any, name: str, version: str = "*", *, check_only: bool = False
) -> tuple[Any, Dict[str, Any] | None]:
    """Install a published skill for *agent*: ``(result, None)`` or ``(None, refusal)``.

    With *check_only* every install check runs and nothing is written, so a
    caller can refuse before it asks a person. Either way a skill that fails
    verification is remembered, and capture_skill will not bring it in.
    """
    from gaia.skills.capture import failed_verification_message
    from gaia.skills.errors import SkillError
    from gaia.skills.hub import SkillChecksumError
    from gaia.skills.install import SkillBundleMismatchError
    from gaia.skills.install import install_skill as _hub_install
    from gaia.skills.signing import SkillSignatureError

    rejection = _reject_bad_name("install_skill", name)
    if rejection is not None:
        return None, rejection
    skill_name = name.strip()
    pin = (version or "*").strip() or "*"
    reference = skill_name if pin == "*" else f"{skill_name}@{pin}"

    def _refuse_dangerous_grant(prompt: str) -> bool:
        """Never grant a dangerous permission on the model's say-so."""
        logger.warning(
            "Refusing dangerous-permission grant requested during an "
            "agent-driven install: %s",
            prompt,
        )
        return False

    install = partial(_hub_install, check_only=True) if check_only else _hub_install
    try:
        result = install(
            reference,
            manager=agent.skill_manager,
            confirm=_refuse_dangerous_grant,
        )
    except (
        SkillSignatureError,
        SkillChecksumError,
        SkillBundleMismatchError,
    ) as exc:
        _failed_verification(agent).add(skill_name)
        payload = _failure("install_skill", exc, agent=agent)
        payload["error"] = (
            f"{payload['error']} {failed_verification_message(skill_name)}"
        )
        return None, payload
    except SkillError as exc:
        return None, _failure("install_skill", exc, agent=agent)
    return result, None


def _refuse_ungated_code(skill: Any, *, app: bool) -> Dict[str, Any]:
    """Refuse to import code from a root GAIA's install path never checked.

    ``.claude/skills`` is a read-only import of somebody else's marketplace: no
    signature, no tier, no audit ran on it, yet ``register_skill_tools`` will
    import its ``tools.py`` into this process (verified — the base loader has no
    tier gate). Declaring the skill in ``gaia-agent.yaml``, or importing it into
    ``~/.gaia/skills``, keeps that decision with the human where it belongs.
    """
    from gaia.skills.capture import shell_path

    logger.warning(
        "Refusing model-issued load of '%s': it ships tool(s) %s from the "
        "un-gated '%s' root",
        skill.name,
        ", ".join(skill.tool_names),
        skill.root,
    )
    if app:
        return {
            "status": "error",
            "action": "load_skill",
            "error_type": "SkillPermissionError",
            "error": (
                f"GAIA can't load '{skill.name}' because it includes unchecked "
                f"Python tools ({', '.join(skill.tool_names)}). Choose a skill "
                "that contains instructions only."
            ),
        }
    import_command = (
        f"gaia skill import {shell_path(skill.directory)} --allow-experimental"
    )
    return {
        "status": "error",
        "action": "load_skill",
        "error_type": "SkillPermissionError",
        "error": (
            f"Refusing to load '{skill.name}': it provides tool(s) "
            f"{', '.join(skill.tool_names)}, which means importing its Python "
            f"into this agent's own process, and it comes from "
            f"{skill.directory} — a read-only .claude/skills import that GAIA's "
            "install path never signature-, tier-, or audit-checked. Ask the "
            f"user to run `{import_command}` to bring it under ~/.gaia/skills "
            "deliberately, or to add it to the agent's "
            f"gaia-agent.yaml. Instruction-only imported skills still load "
            f"normally. See {_DOCS_URL}"
        ),
    }


#: How much of a skill's description the LIST view carries. Skills written for
#: other agents can have very long trigger descriptions — one of Anthropic's is
#: over 1,000 characters — and a catalogue of those overflows the tool-result
#: budget, at which point whole skills are dropped from the end. A truncated
#: sentence still identifies a skill; a missing skill cannot be chosen at all.
#: The full text is always available from ``skill_status`` and on load.
_LIST_DESCRIPTION_CHARS = 240


def _summarize(description: str) -> str:
    text = (description or "").strip()
    if len(text) <= _LIST_DESCRIPTION_CHARS:
        return text
    return text[:_LIST_DESCRIPTION_CHARS].rstrip() + "… (full text via skill_status)"


def _describe(skill: Any, *, loaded: bool) -> Dict[str, Any]:
    """One skill as the model sees it: what it is, where from, how trusted."""
    return {
        "name": skill.name,
        "description": _summarize(skill.description),
        "version": skill.version or "",
        "root": skill.root or "",
        "security_tier": skill.security_tier,
        "provides_tools": list(skill.tool_names),
        "permissions": list(skill.gaia.permissions),
        "loaded": loaded,
    }


class SkillLibraryToolsMixin:
    """Agent-callable discovery, install, and activation for SKILL.md skills.

    Compose it onto an agent and call :meth:`register_skill_library_tools` from
    ``_register_tools``. The mixin holds no state of its own — the loaded set
    lives on the agent (``Agent.loaded_skills``) and the installed set lives on
    disk, so the tools stay a view over the real thing.
    """

    def activate_skill(self, name: str, how: str = "model") -> Dict[str, Any]:
        """Turn on installed skill *name* for this chat and report the result.

        What the ``load_skill`` tool returns, shared with a ``/<name>`` command
        the user types. *how* is who asked: ``"model"`` or ``"user"``.
        """
        from gaia.skills.errors import SkillError
        from gaia.skills.manager import CLAUDE_ROOTS

        rejection = _reject_bad_name("load_skill", name, plugin_skill=True)
        if rejection is not None:
            return rejection
        skill_name = name.strip()
        already_loaded = skill_name in self.loaded_skills
        try:
            # Rescan and re-parse rather than trusting cached frontmatter:
            # the gate below has to see the SKILL.md that is on disk now, not
            # the one discovery read before the last list_skills.
            self.skill_manager.reload()
            candidate = self.skill_manager.load(skill_name)
        except SkillError as exc:
            return _failure("load_skill", exc, agent=self)

        if candidate.gaia.tools and candidate.root in CLAUDE_ROOTS:
            return _refuse_ungated_code(candidate, app=in_app(self))

        try:
            skill = self.load_skill(skill_name)
        except SkillError as exc:
            return _failure("load_skill", exc, agent=self)
        # Tools the framework supplies for this skill register now, so the
        # unmet-tools warning below describes what the model can really call.
        activate = getattr(self, "_activate_extraction_skills", None)
        if callable(activate):
            activate(skill_name)
        self._announce_skill(skill.name, how)
        # The user typed /<name> and knows; a load the model chose is shown.
        granted = (
            self._announce_skill_grants(skill.name)
            if how != "user" and not already_loaded
            else []
        )

        # Captured-but-unpromoted code never registered (gaia.skills.capture)
        # — report that honestly instead of listing tools that do not exist.
        from gaia.skills.capture import code_is_deferred

        deferred = code_is_deferred(skill)

        payload: Dict[str, Any] = {
            "status": "success",
            "name": skill.name,
            "already_loaded": already_loaded,
            "security_tier": skill.security_tier,
            # Where the skill lives, because most skills ship helper files
            # and refer to them by RELATIVE path. Without this the model
            # cannot resolve them: asked for a PDF, it tried to run
            # `scripts/reportlab_creator.py`, got nothing, and fell back to
            # hand-writing raw PDF that no reader could open. The pdf skill
            # ships eight working scripts in exactly that folder.
            "directory": str(skill.directory),
            "resolving_paths": (
                f"Paths in this skill's instructions are relative to "
                f"{skill.directory} — join them onto it before use."
            ),
            "registered_tools": (
                []
                if deferred
                else [skill.namespaced_tool_name(t) for t in skill.tool_names]
            ),
            "loaded_skills": sorted(self.loaded_skills),
            "prompt_tokens_estimate": estimate_prompt_tokens(
                self.get_skills_system_prompt()
            ),
        }
        if granted:
            payload["command_grants"] = granted
        from gaia.agents.base.skill_catalog import companions

        unloaded_companions = [
            other
            for other in companions(
                self.skill_manager.discover(),
                skill.name,
                self._lists_project_skills(),
            )
            if other not in self.loaded_skills
        ]
        if unloaded_companions:
            payload["companion_skills"] = unloaded_companions
            payload["companion_hint"] = (
                f"'{skill.name}' pairs with {', '.join(unloaded_companions)}, "
                "not loaded yet. If the request also involves what one of them "
                "covers, load it too before starting."
            )
        if deferred:
            from gaia.skills.capture import deferred_remedy

            inert = (
                f"its {len(skill.tool_names)} tool(s) "
                f"({', '.join(skill.tool_names)}) did NOT register"
                if skill.tool_names
                else "the commands it asks to run without a prompt were " "NOT granted"
            )
            payload["deferred_tools"] = list(skill.tool_names)
            payload["warning"] = (
                f"Skill '{skill.name}' is not yet trusted: {inert}. Its "
                "instructions are loaded and usable. "
            )
            if in_app(self):
                payload["warning"] += "Chat cannot enable this code."
            else:
                payload["warning"] += (
                    f"Tell the user this stays inert until they run {deferred_remedy(skill)} "
                    "in a terminal — do not claim it works."
                )

        # What the model can call now, by name: "registered_tools: []" alone
        # reads as "no tools" for a skill that uses the agent's own.
        report = self.skill_tool_report(skill)
        if report["available"]:
            payload["tools_available"] = report["available"]
            payload["tools_hint"] = (
                "These tools are on your tool list now and stay there for this "
                "chat. Call them directly, as the skill's instructions say."
            )
        unlisted = [*report["blocked"], *report["unlisted"]]
        if unlisted:
            payload["unavailable_tools"] = unlisted
            unlisted_warning = (
                f"Skill '{skill.name}' names tool(s) {', '.join(unlisted)}, "
                "which are turned off or not on the tool list in this chat, so "
                "you cannot call them. The parts of its instructions that use "
                "them cannot run — say so instead of improvising a substitute."
            )
            existing = payload.get("warning")
            payload["warning"] = (
                f"{existing} {unlisted_warning}" if existing else unlisted_warning
            )

        # tools_required is advisory at load time — the base loader logs the
        # gap and loads anyway, so surface it here or the model discovers it
        # mid-recipe as a missing tool.
        unmet = [
            required
            for required in skill.gaia.tools_required
            if required not in self._tools_registry
        ]
        if unmet:
            payload["unmet_tools_required"] = unmet
            unmet_warning = (
                f"Skill '{skill.name}' expects tool(s) {', '.join(unmet)}, which "
                "this agent does not have registered. The parts of its "
                "instructions that use them cannot run — say so instead of "
                "improvising a substitute."
            )
            existing = payload.get("warning")
            payload["warning"] = (
                f"{existing} {unmet_warning}" if existing else unmet_warning
            )

        from gaia.skills import unavailable_binaries

        missing = unavailable_binaries(skill.parsed_permissions())
        if missing:
            payload["unavailable_commands"] = [p.binary for p in missing]
            notes = " ".join(p.unavailable_note() for p in missing)
            payload["warning"] = f"{payload.get('warning', '')} {notes}".strip()
        return payload

    def register_skill_library_tools(self, *, registry=None) -> None:
        """Register the eight skill-library tools onto this agent.

        Call this **before** ``super()._register_tools()``: ChatAgent's
        registration ends by snapshotting the global registry, and a tool added
        after that snapshot never reaches the composed prompt.
        """
        from gaia.agents.base.tools import tool

        agent = self

        # ------------------------------------------------------------------
        # Discovery
        # ------------------------------------------------------------------

        @tool(atomic=True, registry=registry)
        def list_skills() -> dict:
            """List the skills installed on this machine, loaded or not.

            Call before load_skill to see what you can activate. Never touches
            the network — use search_skill_hub for skills not installed yet.
            Present as a markdown list, one backticked name per line, loaded
            ones first.

            Returns:
                Each skill (name, version, tier, tools, loaded) and any folder
                that failed to parse.
            """
            from gaia.skills.errors import SkillError

            manager = agent.skill_manager
            try:
                # Rescan rather than serve the cache: a skill the user dropped
                # in by hand between turns must show up.
                discovered = manager.reload()
            except SkillError as exc:
                return _failure("list_skills", exc, agent=agent)

            loaded = set(agent.loaded_skills)
            skills = [
                _describe(skill, loaded=skill.name in loaded)
                for skill in sorted(discovered.values(), key=lambda s: s.name)
            ]
            payload: Dict[str, Any] = {
                "status": "success",
                "count": len(skills),
                "skills": skills,
                "loaded": sorted(loaded),
                "roots_searched": [str(root.path) for root in manager.roots],
            }
            invalid = manager.discovery_errors
            if invalid:
                payload["invalid"] = invalid
                payload["warning"] = (
                    f"{len(invalid)} skill folder(s) failed to parse and were "
                    "skipped — they are listed under 'invalid'. Tell the user; "
                    "a broken skill is missing, not absent."
                )
            folder = manager.withheld_project_folder()
            withheld = manager.withheld_project_skills(folder) if folder else []
            if withheld:
                if in_app(agent):
                    noun = "skill" if len(withheld) == 1 else "skills"
                    payload["project_skills_withheld"] = (
                        f"GAIA withheld {len(withheld)} project {noun} in {folder} "
                        "because the folder is untrusted. Choose a skill from a "
                        "trusted source."
                    )
                else:
                    from gaia.skills.manager import untrusted_project_remedy

                    payload["project_skills_withheld"] = (
                        f"{len(withheld)} skill(s) in {folder} are not listed: the "
                        "user has not trusted that folder. If they ask for one, "
                        f"tell them so; {untrusted_project_remedy(folder)}"
                    )
            hub_offered = getattr(agent, "model_features", FULL).skill_hub
            if not skills and hub_offered:
                payload["hint"] = (
                    "No skills are installed. Use search_skill_hub to see what "
                    f"is published, then install_skill to add one. See {_DOCS_URL}"
                )
            elif not skills:
                payload["hint"] = (
                    "No skills are installed. Tell the user they need a larger "
                    "model to find or install published skills. A skill they "
                    "paste or point to can still be added with capture_skill. "
                    f"See {_DOCS_URL}"
                )
            elif not hub_offered:
                payload["hint"] = (
                    "You can't search for or install new skills: that needs a "
                    "larger model. Asked for a skill not listed here, say so and "
                    "name both ways to get it: a larger model (the user picks one "
                    "in the model list), or adding it in Settings > Abilities > Skills > Add "
                    "skills. Don't offer a workaround instead."
                )
            return payload

        @tool(atomic=True, registry=registry)
        def search_skill_hub(query: str = "") -> dict:
            """Search published GAIA skills you could install.

            Needs network access. No skill is downloaded or activated.
            Use install_skill to add a result.

            Args:
                query: Words to match against skill name, description, and the
                    tool names a skill provides. Leave empty to list every
                    published skill.

            Returns:
                Matching entries (name, description, version, tier, whether
                already installed), plus a warning when the results came from
                the offline cache and may be stale.
            """
            from gaia.skills.errors import SkillError
            from gaia.skills.hub import search_skills

            try:
                found = search_skills(query)
            except SkillError as exc:
                return _failure("search_skill_hub", exc, agent=agent)

            installed = set(agent.skill_manager.discover())
            entries: List[Dict[str, Any]] = []
            for entry in found.entries:
                metadata = entry.get("skill_metadata") or {}
                name = str(entry.get("id") or entry.get("name") or "")
                entries.append(
                    {
                        "name": name,
                        "title": entry.get("name") or name,
                        "description": entry.get("description") or "",
                        # Catalog entries carry latest_version; ``version`` is the
                        # per-agent-package spelling.
                        "version": entry.get("latest_version")
                        or entry.get("version")
                        or "",
                        "security_tier": entry.get("security_tier")
                        or metadata.get("security_tier")
                        or "",
                        "installed": name in installed,
                    }
                )

            payload: Dict[str, Any] = {
                "status": "success",
                "query": query,
                "count": len(entries),
                "results": entries,
            }
            if found.offline:
                payload["warning"] = (
                    "GAIA couldn't refresh the list of skills. These results come "
                    f"from an offline copy generated {found.generated_at or 'at an unknown time'}. "
                    "New skills may be missing and some results may no longer "
                    "be available. Say so before acting on them."
                )
            return payload

        # ------------------------------------------------------------------
        # Install / remove
        # ------------------------------------------------------------------

        @tool(registry=registry)
        def install_skill(name: str, version: str = "*") -> dict:
            """Download a published skill into ~/.gaia/skills.

            Installing does not activate it — call load_skill after. An
            unsigned skill or a dangerous permission is refused. Chat cannot
            grant those approvals. Report the refusal and stop. A skill
            that fails verification is refused for good: never get it
            another way (capture, fetch, download, or writing a copy).

            Args:
                name: Skill name exactly as search_skill_hub reported it.
                version: SemVer version or range to pin, e.g. "1.2.0" or
                    "^1.0". The default "*" installs the newest published
                    version.

            Returns:
                Version, path, the tier it landed on, and its permissions.
            """
            from gaia.skills.manager import ROOT_USER

            result, refusal = hub_install(agent, name, version)
            if refusal is not None:
                return refusal

            payload: Dict[str, Any] = {
                "status": "success",
                "name": result.name,
                "version": result.version,
                "requested": result.requested,
                "path": str(result.path),
                "security_tier": result.installed_tier,
                "permissions": list(result.permissions),
                "next_step": (
                    f"Installed but not active. Call load_skill('{result.name}') "
                    "to use it in this session."
                ),
            }
            winner = agent.skill_manager.discover().get(result.name)
            if winner is None:
                payload["next_step"] = (
                    f"Installed, but this agent has '{result.name}' turned off, so "
                    "load_skill cannot use it here. Tell the user so."
                )
            elif winner.root != ROOT_USER:
                # Precedence is unchanged: a higher root's copy is what loads.
                bundled = winner.version or "(unversioned)"
                payload["shadowed_by"] = {
                    "root": winner.root,
                    "version": winner.version,
                    "path": str(winner.directory),
                }
                payload["next_step"] = (
                    f"GAIA already includes '{result.name}' {bundled}, and "
                    f"load_skill('{result.name}') loads that copy, not this "
                    f"install. The installed {result.version} is only used by "
                    "agents that don't include it. Tell the user so."
                )
            if result.downgraded:
                payload["warning"] = (
                    f"'{result.name}' claimed tier '{result.claimed_tier}' but its "
                    f"signature only attests to '{result.installed_tier}', so it "
                    "was installed at the lower tier. Mention this to the user."
                )
            return payload

        @tool(registry=registry)
        def capture_skill(source: str, name: str = "") -> dict:
            """Capture a skill from pasted SKILL.md text, a URL, or a local path into ~/.gaia/skills.

            The user approves first, and a BLOCK from the security audit
            refuses the capture. Chat cannot enable bundled code. Never
            claim those tools work before the user has approved the code.

            Args:
                source: Pasted SKILL.md text, an http(s) URL, or a local path.
                name: Optional name to install under instead of the skill's own.

            Returns:
                Name, path, tier, whether code is inert, and audit findings.
            """
            from gaia.skills.capture import _classify_source
            from gaia.skills.capture import capture_skill as _capture
            from gaia.skills.errors import SkillError

            if name:
                rejection = _reject_bad_name("capture_skill", name)
                if rejection is not None:
                    return rejection

            # A local source may sit outside the allowed folders: every capture
            # is confirmed by the user with the source shown, and is never grantable.
            # GAIA_ALLOWED_PATHS is the exception — a confined run must not copy
            # a folder from outside its scope and then load it.
            if _classify_source(source) == "path" and not in_env_scope(
                agent, Path(source.strip()).expanduser()
            ):
                return {
                    "status": "error",
                    "action": "capture_skill",
                    "error_type": "PermissionError",
                    "error": (
                        f"'{source.strip()}' is outside GAIA_ALLOWED_PATHS, which "
                        "confines this session's file access. Capture a skill "
                        "from inside that scope, or from a URL or pasted text."
                    ),
                }
            try:
                result = _capture(
                    source,
                    name=name.strip() or None,
                    manager=agent.skill_manager,
                    failed_verification=_failed_verification(agent),
                    offline=getattr(
                        getattr(agent, "config", None), "skill_catalog_offline", False
                    ),
                )
            except SkillError as exc:
                return _failure("capture_skill", exc, agent=agent)

            payload: Dict[str, Any] = {
                "status": "success",
                "name": result.name,
                "path": str(result.path),
                "security_tier": result.tier,
                "source_kind": result.source_kind,
                "has_code": result.has_code,
                "next_step": (
                    f"Captured but not active. Call load_skill('{result.name}') "
                    "to use its instructions in this session."
                ),
            }
            if result.has_code:
                payload["deferred_tools"] = list(result.deferred_tools)
                # State exactly what is withheld. Registration and binary grants
                # are enforced; a bundled scripts/ file is still a file on disk
                # that the shell tool can be asked to run, so calling it "inert"
                # would be a promise this code does not keep.
                remedy = (
                    "Chat cannot enable this code."
                    if in_app(agent)
                    else f"To enable them, the user runs `gaia skill promote {result.name}` in a terminal."
                )
                payload["code_inert"] = (
                    "GAIA withheld this skill's binary grants. Bundled tools "
                    f"were not registered. {remedy} Its instructions can load, "
                    "but its tools do not work. Do not claim they work."
                )
                if result.has_scripts:
                    payload["scripts_warning"] = (
                        "It also ships a scripts/ directory. Those files are on "
                        "disk and are NOT execution-gated — do not run them, and "
                        "do not describe them as safe, until it is promoted."
                    )
            if result.review_findings:
                payload["audit_findings"] = list(result.review_findings)
                payload["warning"] = (
                    f"The security audit flagged {len(result.review_findings)} "
                    "finding(s) (listed under 'audit_findings'). The capture "
                    "landed, but tell the user about them before using it."
                )
            return payload

        @tool(registry=registry)
        def remove_skill(name: str) -> dict:
            """Delete an installed skill from ~/.gaia/skills.

            The user approves first. Removes downloaded or captured
            skills only; a bundled skill, or one imported from
            .claude/skills, is refused with the reason. A loaded skill is
            unloaded on the way out.

            Args:
                name: Skill name, as shown by list_skills.

            Returns:
                Dictionary with the deleted path and version.
            """
            from gaia.skills.errors import SkillError
            from gaia.skills.install import remove_skill as _hub_remove

            rejection = _reject_bad_name("remove_skill", name)
            if rejection is not None:
                return rejection
            skill_name = name.strip()
            try:
                # Delete first, unload second: a refused delete (read-only root)
                # must not leave the session stripped of a skill that is still
                # installed.
                result = _hub_remove(skill_name, manager=agent.skill_manager)
            except SkillError as exc:
                return _failure("remove_skill", exc, agent=agent)

            unloaded = agent.unload_skill(skill_name)
            return {
                "status": "success",
                "name": result.name,
                "version": result.version,
                "path": str(result.path),
                "unloaded_from_session": unloaded,
            }

        # ------------------------------------------------------------------
        # Activation
        # ------------------------------------------------------------------

        # A model not offered install_skill gets Agent._fit_load_skill_hint's
        # ``name`` wording instead.
        @tool(registry=registry)
        def load_skill(name: str) -> dict:
            """Activate an installed skill and show its full instructions now.

            Registers the tools it provides for the session. Its instructions
            collapse to a one-line reminder once the topic moves on; call
            load_skill again to bring them back.

            Args:
                name: Skill name, as shown by list_skills. Install it first
                    with install_skill if list_skills does not show it.

            Returns:
                Tier, directory (resolve relative paths against it), tools
                registered, unloaded companion skills, and a warning for a
                missing tool or a substituted command. A missing command
                with no substitute refuses the load.
            """
            return agent.activate_skill(name)

        @tool(registry=registry)
        def unload_skill(name: str) -> dict:
            """Fully deregister a loaded skill — its tools and instructions.

            Stronger than the automatic per-turn hide: this removes the
            skill's tools too, not just its body. The skill stays installed —
            load_skill brings it all the way back.

            Args:
                name: Skill name, as shown by skill_status.

            Returns:
                Dictionary with what is still loaded and the prompt-token cost
                after unloading.
            """
            skill_name = (name or "").strip()
            if not agent.unload_skill(skill_name):
                loaded = sorted(agent.loaded_skills)
                return {
                    "status": "error",
                    "action": "unload_skill",
                    "error": (
                        f"Skill '{skill_name}' is not loaded, so there is nothing "
                        f"to unload. Currently loaded: "
                        f"{', '.join(loaded) if loaded else '(none)'}. Call "
                        "skill_status to see the active set, or list_skills to "
                        "see what is installed."
                    ),
                }
            return {
                "status": "success",
                "name": skill_name,
                "loaded_skills": sorted(agent.loaded_skills),
                "prompt_tokens_estimate": estimate_prompt_tokens(
                    agent.get_skills_system_prompt()
                ),
            }

        @tool(atomic=True, registry=registry)
        def skill_status() -> dict:
            """Report which skills are loaded right now and what they cost.

            Use to decide whether to unload something before loading more.

            Returns:
                Per loaded skill, its prompt-token estimate and whether its
                body is showing this turn ("active_this_turn" — an inactive
                one collapses to a menu line; load_skill brings it back), plus
                how many skills are installed but not loaded.
            """
            loaded = agent.loaded_skills
            skill_filter = getattr(agent, "_active_skill_filter", None)
            always_on = agent._always_on_skill_names
            showing = None if skill_filter is None else set(skill_filter) | always_on
            active = [
                {
                    "name": skill.name,
                    "description": skill.description,
                    "security_tier": skill.security_tier,
                    "prompt_tokens_estimate": estimate_prompt_tokens(skill.body),
                    "active_this_turn": showing is None or skill.name in showing,
                }
                for skill in sorted(loaded.values(), key=lambda s: s.name)
            ]
            installed = agent.skill_manager.discover()
            return {
                "status": "success",
                "loaded_count": len(active),
                "loaded": active,
                "total_prompt_tokens_estimate": estimate_prompt_tokens(
                    agent.get_skills_system_prompt()
                ),
                "active_skill_set": agent.active_skill_set or "",
                "installed_not_loaded": sorted(set(installed) - set(loaded)),
            }


__all__ = [
    "SkillLibraryToolsMixin",
    "SKILL_LIBRARY_TOOL_NAMES",
    "estimate_prompt_tokens",
]
