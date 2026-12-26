# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Let the agent improve a loaded skill from what it learned (#2674).

One model-facing tool, ``remember_skill_lesson``. It writes to the **learned
overlay** in agent memory; the authored ``SKILL.md`` on disk is never touched.

A correction **applies immediately** — an agent that has to ask permission to
act on what it just learned is not adaptive. What replaces the permission
prompt is transparency: every write says what changed, and a terminal caller
also gets the exact command that undoes it. Nothing is deleted.

Four limits, each closing a way this could go wrong:

* **Replace only, never remove.** The model may correct a command or rewrite a
  procedure that does not fit; it may not delete a section. Removal is a human
  action through ``gaia skill deltas`` — otherwise a confidently wrong model
  could quietly drop the rules that constrain it.
* **The user's words, not a fetched page's.** A stored lesson outlives the turn
  it arrived in, so it may only come from a turn in which nothing but the user
  has spoken. ``Agent.turn_content_provenance`` reports that, and
  ``validate_delta`` refuses anything else — which is what stops a web page, an
  email, or an issue body from writing itself into the agent's standing
  instructions.
* **Undoable, and said out loud.** The tool announces the write. The CLI also
  names ``gaia skill deltas <skill> --revert <id>``. Reverting archives the row
  rather than deleting it, and ``--reset`` returns the skill to as-shipped.
* **Bounded.** A lesson that would make the resolved skill materially larger
  than the authored one is refused at write time with the reason, rather than
  silently trimmed later. Learning is not allowed to become a prompt tax — the
  case that motivated this feature was a skill hand-patched to fit, which made
  it permanently longer without making it a better match.

Kept out of :mod:`gaia.agents.tools.skill_library_tools` on purpose: that mixin
is composed by every agent that wants skills, and one more always-registered
tool schema costs prompt tokens for agents that will never learn. This one is
opt-in as ``KNOWN_TOOLS["skill_learning"]``.
"""

from __future__ import annotations

import logging
from typing import Any, Dict

from gaia.agents.base.surfaces import in_app

logger = logging.getLogger(__name__)

#: Canonical names, so callers configure the set without importing the mixin.
SKILL_LEARNING_TOOL_NAMES = ("remember_skill_lesson",)


def _failure(message: str, **extra: Any) -> Dict[str, Any]:
    """A refusal the model can act on, message intact."""
    out: Dict[str, Any] = {"status": "error", "message": message}
    out.update(extra)
    return out


def _retire(store: Any, delta_id: str, skill: str, scope: str) -> None:
    """Put a row that never activated beyond reach of resolution.

    Archiving is refused for an already-superseded row, which is one of the
    ways activation declines — that row is inert anyway, so note it and move on
    rather than reporting a cleanup that did not happen.
    """
    if not store.archive_delta(delta_id, base_name=skill, scope=scope):
        logger.info(
            "[SkillLearning] %s was not archived after a failed activation; "
            "it is already retired, so it cannot resolve",
            delta_id,
        )


class SkillLearningToolsMixin:
    """Adds ``remember_skill_lesson`` — the write half of adaptive skills.

    Compose onto an agent and call :meth:`register_skill_learning_tools` from
    ``_register_tools``, before ``super()._register_tools()`` so the tool is in
    the registry snapshot that reaches the composed prompt.
    """

    def register_skill_learning_tools(self) -> None:
        """Register the skill-learning tool onto this agent."""
        from gaia.agents.base.tools import tool

        agent = self

        # Why the `remember` routing line is worth its characters: a fact in
        # memory sits alongside the skill's own words and loses to them, so a
        # standing preference stored there never changes what the agent does.
        @tool
        def remember_skill_lesson(
            skill: str,
            section: str,
            corrected_text: str,
            replaces: str = "",
            reason: str = "",
        ) -> dict:
            """Change a loaded skill's instructions to match what the user wants.

            For a wrong instruction, or one not how they want it. Applies at
            once; the shipped file is untouched.

            Use this, not `remember`, for a standing preference about a loaded
            skill's instructions.

            Only how a skill should run, per the user — never their own data
            or content, page or output text, task notes, or one failure.

            Args:
                skill: A loaded skill's name.
                section: The section to change — its heading, e.g. "Brief shape"
                    or "brief-shape". A wrong value is refused with the valid ones.
                corrected_text: The replacement text. Cannot be empty.
                replaces: The text to swap out, quoted from the skill. Prefer
                    this — leave empty only to rewrite the whole section. Quote
                    the words; line breaks need not match.
                reason: One sentence on what was wrong, shown to the user.

            Returns:
                What changed and, on the command line, how to undo it.
            """
            from dataclasses import replace as _replace

            from gaia.agents.base.skill_deltas import (
                KIND_REPLACE_SECTION,
                KIND_REPLACE_SNIPPET,
                STATUS_ACTIVE,
                DeltaRefused,
                SkillDelta,
                approve_delta,
                resolve_skill_body,
                retire_staged_siblings,
                sanitized,
                supersession_key,
                validate_delta,
            )
            from gaia.skills.sections import find_section, parse_sections

            loaded = getattr(agent, "loaded_skills", None) or {}
            target = loaded.get(skill)
            if target is None:
                return _failure(
                    f"No skill named {skill!r} is loaded. "
                    f"Loaded now: {', '.join(sorted(loaded)) or '(none)'}. "
                    "Load it with load_skill. A loaded skill's text is tool "
                    "content, so after loading, the lesson can only be saved on "
                    "the user's next message: tell them, and save it when they "
                    "reply.",
                    loaded=sorted(loaded),
                )

            store = getattr(agent, "_memory_store", None)
            if store is None:
                return _failure(
                    "Memory is unavailable, so a lesson cannot be saved. It "
                    "would be forgotten at the end of this session, so nothing "
                    "was stored."
                )
            from gaia.agents.base.memory_privacy import memory_writes_refused

            if (refused := memory_writes_refused(agent)) is not None:
                return _failure(
                    f"{refused} Ask the user to repeat the "
                    "correction once memory is on if they want it to stick."
                )
            # The off-switch means "no learned changes", not "learn silently
            # into a store nothing reads" — resolution ignores the overlay
            # under the switch, so a row written now would change nothing and
            # say it had.
            switch = getattr(agent, "learned_skills_enabled", None)
            app = in_app(agent)
            if callable(switch) and not switch():
                if app:
                    return _failure(
                        "Learning is off for this chat. GAIA did not save the "
                        "correction. Follow it for this chat only."
                    )
                return _failure(
                    "Learned skill changes are switched off for this session "
                    "(--no-learned-skills or GAIA_NO_LEARNED_SKILLS), so "
                    "nothing was stored. Tell the user the correction so they "
                    "can apply it, or ask them to re-run without the switch."
                )

            # An empty replacement is a deletion wearing a rewrite's clothes:
            # it would blank the section while reporting "corrected". Removal
            # stays a human action, so refuse it here rather than let the model
            # quietly strip the rules that constrain it.
            if not corrected_text.strip():
                if app:
                    return _failure(
                        "An empty correction would delete the section, which "
                        "this chat can't do. Ask for replacement text."
                    )
                return _failure(
                    "corrected_text is empty, which would delete the "
                    f"{section!r} section rather than correct it. Pass the "
                    "replacement text. To remove a section entirely, the user "
                    "does that themselves with `gaia skill deltas "
                    f"{sanitized(skill)} --scope "
                    f"{sanitized(agent.learned_skill_scope())} "
                    "--drop-section <section>`."
                )

            base_body = target.body or ""
            sections = parse_sections(base_body)
            anchored = find_section(sections, section)
            if anchored is None:
                return _failure(
                    f"{skill!r} has no section {section!r}. "
                    f"Valid sections: {', '.join(s.slug for s in sections)}.",
                    valid_sections=[s.slug for s in sections],
                )

            # Anchor on the resolved slug, never the spelling that was passed:
            # find_section accepts "Brief shape" for "brief-shape", and storing
            # the caller's spelling would write a row that resolution — which
            # matches slugs exactly — orphans on sight.
            section = anchored.slug

            # A whole-section rewrite has to carry the section's heading, or the
            # section merges into the one above it. Restore it when the
            # replacement has no heading at all: the intent is unambiguous
            # (these words, in this section), and refusing over a line the
            # caller never meant to drop just costs a round trip that ends in
            # the same text. Text that already opens with a heading is left
            # exactly as written — this fills a gap, it never overrides.
            if not replaces and anchored.heading:
                written = parse_sections(corrected_text)
                if not written or written[0].is_preamble:
                    heading_line = f"{'#' * anchored.level} {anchored.heading}"
                    corrected_text = f"{heading_line}\n\n{corrected_text.lstrip()}"

            kind = KIND_REPLACE_SNIPPET if replaces else KIND_REPLACE_SECTION
            payload = (
                {"old": replaces, "new": corrected_text}
                if replaces
                else {"body": corrected_text}
            )
            scope = agent.learned_skill_scope()

            existing_rows = store.search_deltas(
                base_name=skill, scope=scope, status=STATUS_ACTIVE, limit=None
            )
            existing = [SkillDelta.from_row(r) for r in existing_rows]

            # A revision quotes the words as an earlier correction left them:
            # it changes what that correction replaced.
            if replaces:
                quoted = " ".join(replaces.split())
                revised = [
                    d
                    for d in existing
                    if d.is_resolvable
                    and d.kind == KIND_REPLACE_SNIPPET
                    and isinstance(d.payload, dict)
                    and d.anchor_section == section
                    and " ".join(str(d.payload.get("new", "")).split()) == quoted
                ]
                if len(revised) == 1:
                    replaces = str(revised[0].payload.get("old", ""))
                    payload = {"old": replaces, "new": corrected_text}
                    if " ".join(replaces.split()) == " ".join(corrected_text.split()):
                        return _failure(
                            "This puts back the words an earlier correction "
                            "replaced, so nothing was stored. Going back to "
                            "them means undoing that earlier correction "
                            f"({revised[0].id}), not adding another."
                        )

            # Asked, never assumed. An agent that cannot answer reports
            # "unknown" and validate_delta refuses it, so a composer that
            # predates this cannot inherit trust by omission.
            provenance_of = getattr(agent, "turn_content_provenance", None)
            source = provenance_of() if callable(provenance_of) else "unknown"

            candidate = SkillDelta(
                id="candidate",
                base_name=skill,
                scope=scope,
                kind=kind,
                anchor_section=section,
                anchor_digest=anchored.digest,
                payload=payload,
                provenance={
                    "source": source,
                    "reason": reason,
                    "skill_version": getattr(target, "version", None),
                },
            )

            # Supersede rather than stack: a revised correction to the same
            # target retires the earlier one, so N corrections cost what one
            # costs. This is what keeps the prompt flat as the agent learns.
            key = supersession_key(candidate)
            supersedes = [d for d in existing if supersession_key(d) == key]
            survivors = [d for d in existing if supersession_key(d) != key]

            try:
                validate_delta(base_body, candidate, existing=survivors)
            except DeltaRefused as exc:
                return _failure(exc.reason if app else str(exc))

            delta_id = store.put_delta(
                base_name=skill,
                scope=scope,
                kind=kind,
                anchor_section=section,
                anchor_digest=anchored.digest,
                payload=payload,
                provenance=candidate.provenance,
                base_root=getattr(target, "root", None),
                base_version=getattr(target, "version", None),
            )
            retire_staged_siblings(store, _replace(candidate, id=delta_id))

            # Activate it. approve_delta also retires the live rows this
            # replaces, so the corrected text stands alone rather than beside
            # the text it corrects.
            try:
                activated = approve_delta(
                    store, delta_id, base_body, base_name=skill, scope=scope
                )
            except DeltaRefused as exc:
                _retire(store, delta_id, skill, scope)
                return _failure(exc.reason if app else str(exc))
            if activated is None:
                _retire(store, delta_id, skill, scope)
                if app:
                    return _failure(
                        "GAIA couldn't activate the correction. The skill hasn't "
                        "changed. Ask the user to repeat the correction."
                    )
                return _failure(
                    f"stored {delta_id} but could not activate it, so nothing "
                    f"changed. `gaia skill deltas {skill} --archived` and "
                    "`--pending` between them will show where the row ended up."
                )

            # Drop the cached resolution so the correction applies from the next
            # step, not the next launch. Safe for the KV cache:
            # get_skills_system_prompt is declared volatile, so this fragment
            # already renders after the stable head.
            cache = getattr(agent, "_effective_skill_cache", None)
            if cache is not None:
                cache.clear()
            rebuild = getattr(agent, "rebuild_system_prompt", None)
            if callable(rebuild):
                rebuild()

            # Composed from what is already in hand rather than re-read: the
            # row is live from here on, so a database hiccup below must not be
            # able to turn an applied change into a reported failure.
            resolved = resolve_skill_body(
                base_body,
                survivors + [_replace(candidate, id=delta_id, status=STATUS_ACTIVE)],
            )
            # The console and tool payload both reach the app. Keep the command
            # out of both, including the structured field the model can quote.
            notice = (
                f"Learned: section {sanitized(section)!r} of the "
                f"{sanitized(skill)!r} skill is corrected on this machine (the "
                "shipped file is unchanged)."
            )
            undo = None
            if not app:
                undo = f"gaia skill deltas {sanitized(skill)} --revert {delta_id}"
                notice += f" Undo, which takes effect when GAIA next starts: {undo}"
            if reason.strip():
                notice += (". " if undo else " ") + f"Why: {sanitized(reason)[:200]}"

            # Three surfaces, because none is reliable alone: the console
            # (a status line in the TUI and Agent UI, a panel in the CLI, and a
            # no-op under SilentConsole), the returned message (durable in the
            # transcript as a tool result, and what the model relays), and the
            # log (all that survives a headless run). The change is already
            # live, so a console that throws must not turn it into a reported
            # failure — announce as far as we can and say so.
            logger.info("[SkillLearning] %s (%+d tokens)", notice, resolved.token_delta)
            console = getattr(agent, "console", None)
            if console is not None and hasattr(console, "print_info"):
                try:
                    console.print_info(notice)
                except Exception:  # noqa: BLE001 - the change applied regardless
                    logger.warning(
                        "[SkillLearning] could not announce %s on the console; "
                        "the user may only see it in the tool result",
                        delta_id,
                        exc_info=True,
                    )
            return {
                "status": "success",
                "skill": skill,
                "section": section,
                "change": kind,
                "delta_id": delta_id,
                "applied": True,
                "superseded": [d.id for d in supersedes],
                "token_delta_vs_authored": resolved.token_delta,
                "learned_changes_on_this_skill": len(resolved.applied),
                **({"undo_command": undo} if undo else {}),
                "message": notice,
            }

        self._skill_learning_tools_registered = True
