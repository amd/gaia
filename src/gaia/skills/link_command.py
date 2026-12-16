# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``/skills add <link>`` in the terminal app: preview what a link holds, then add it on confirm.

One copy for both harnesses: gaiapy calls :func:`run_add`, and gaiacpp reaches it
through the tool host (``python -m gaia.toolhost --builtin skill_link``).
"""

from __future__ import annotations

from typing import Any, Dict, List, MutableMapping

from gaia.logger import get_logger
from gaia.skills import link
from gaia.skills.errors import SkillError

log = get_logger(__name__)

CONFIRM_WORD = "confirm"
ALLOW_CODE_FLAG = "--allow-code"


def usage() -> str:
    return (
        "`/skills` lists installed skills. `/skills add <link>` shows what a skill "
        "or skills library holds — a GitHub repo or folder, `owner/repo`, a "
        "skills.sh page, or an https .zip — then `/skills add <link> confirm` adds "
        "it. Add `--allow-code` to also add skills that ship scripts."
    )


def format_preview(preview: Any, allow_code: bool) -> List[str]:
    """Markdown lines for each skill behind a link: what it is, may do, and the audit."""
    lines = [f"**Skills at {preview.source}** ({len(preview.skills)}):"]
    for s in preview.skills:
        if s.error:
            lines.append(f"- ✗ `{s.name}` — {s.error}")
        else:
            notes = []
            if s.has_code:
                notes.append("ships code" + ("" if allow_code else ", skipped"))
            if s.installed:
                notes.append("will update" if s.update else "installed from elsewhere")
            if s.verdict == "REVIEW":
                notes.append("audit: review")
            suffix = f" ({', '.join(notes)})" if notes else ""
            lines.append(f"- `{s.name}`{suffix} — {s.description}")
        if s.permissions:
            lines.append("  - Can:")
            lines.extend(f"    - {g['text']} (`{g['grant']}`)" for g in s.permissions)
        elif s.permissions_unreadable:
            lines.append("  - Can: unknown (permissions could not be read)")
        else:
            lines.append(
                "  - Can: nothing beyond GAIA's own tools (no permissions declared)"
            )
        lines.extend(f"  - Audit: {f}" for f in s.findings)
    return lines


def run_add(
    args: List[str], pins: MutableMapping[str, str], manager: Any
) -> Dict[str, Any]:
    """Answer ``/skills add`` with *args* (the words after ``add``).

    Without ``confirm``, or with no preview of this link yet, it previews and keeps
    the preview's pin in *pins*; with ``confirm`` it adds exactly that pinned
    version, or nothing. Returns one terminal event: ``{"type": "final",
    "answer": ..., "added": bool}`` or ``{"type": "error", "detail": ...}``.
    ``added`` is true when an add ran, so the caller re-reads its skills.
    """
    allow_code = ALLOW_CODE_FLAG in args
    rest = [a for a in args if a != ALLOW_CODE_FLAG]
    confirmed = bool(rest) and rest[-1] == CONFIRM_WORD
    if confirmed:
        rest = rest[:-1]
    if len(rest) != 1:
        return {"type": "error", "detail": usage()}
    url = rest[0]
    pin = pins.get(url)
    try:
        if not confirmed or not pin:
            preview = link.preview_link(url, manager=manager)
            # The confirm turn installs exactly this version, or nothing.
            pins[url] = preview.pin
            lines = []
            if confirmed:
                lines.append(
                    "**Nothing was added yet.** Review what this link holds first, "
                    "then confirm again.\n"
                )
            lines.extend(format_preview(preview, allow_code))
            flag = f" {ALLOW_CODE_FLAG}" if allow_code else ""
            lines.append(f"\n⚠️ {link.SECURITY_WARNING}")
            lines.append(
                f"\nTo add them, send `/skills add {url}{flag} {CONFIRM_WORD}`."
            )
            return {"type": "final", "answer": "\n".join(lines), "added": False}
        result = link.add_from_link(
            url, allow_code=allow_code, pin=pin, manager=manager
        )
    except SkillError as exc:
        if isinstance(exc, link.SkillLinkChangedError):
            # A stale pin can never match again; the next confirm previews anew.
            pins.pop(url, None)
        log.warning("/skills add %s failed: %s", url, exc)
        detail = str(exc)
        if isinstance(exc, link.SkillLinkNotFoundError):
            detail = f"{detail} {link.APP_LOCAL_COPY_REMEDY}"
        return {"type": "error", "detail": detail}
    # One preview covers one add; a later add of the same link previews again.
    pins.pop(url, None)
    lines = [f"Added {len(result.added)} skill(s) from {url}."]
    if result.added:
        lines.append(", ".join(f"`{a['name']}`" for a in result.added))
    if result.failed:
        lines.append(f"\nNot added ({len(result.failed)}):")
        lines.extend(f"- `{name}` — {why}" for name, why in result.failed.items())
    return {"type": "final", "answer": "\n".join(lines), "added": True}
