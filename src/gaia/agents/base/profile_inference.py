# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""What profile inference reads from this PC, and the prompt it builds.

Shared by ``gaia memory bootstrap --infer`` and the Agent UI's Run Inference.
The data stays on this PC: call :func:`gaia.llm.local_model.local_chat_model`
for the model to send the prompt to.
"""

from __future__ import annotations

from typing import Callable, Dict, Iterator, List, Optional, Tuple

_PERSONAL_FILES = "PERSONAL FILES:"
_PERSONAL_FOCUS = (
    "- Personal file landscape (config files, writing, creative projects, "
    "data analysis)\n"
)

INFER_PROMPT = """\
You are analyzing a user's computing environment to generate personalized profile insights.

Based on the data below, generate 5-10 concise profile facts about this user. Focus on:
- Professional role or domain (e.g. software developer, data scientist, designer)
- Key technologies, languages, and tools they regularly use
- Technical interests and areas of focus
- Non-technical interests or hobbies (if clearly evident)
{personal}
Raw data:
{sections}

Respond with a JSON array of insight objects. Each object must have:
  "content"    - A clear, specific fact about the user (1 sentence, ≤120 chars)
  "confidence" - Float 0.0-1.0 (how confident you are, given the evidence)
  "domain"     - One of: "work", "technical", "personal", "general"

Rules:
- Only state what the data clearly supports - do not guess.
- Skip generic facts that apply to almost everyone.
- Return ONLY the JSON array, no other text, no markdown fences.

Example output:
[
  {{"content": "Primarily a Python developer with strong AI/ML focus", "confidence": 0.9, "domain": "work"}},
  {{"content": "Regularly contributes to open-source projects on GitHub", "confidence": 0.8, "domain": "technical"}}
]"""


def scan_or_reason(
    source_key: str,
    scanner: Callable[[], List[Dict]],
    on_failure: Callable[[str, Exception], str],
) -> Tuple[List[Dict], Optional[str]]:
    """Run *scanner*, unless this platform has no branch for *source_key*.

    Callers that invoke a scanner directly bypass the ``scan_all`` platform
    gate, so a source with no branch here would read as "you have none" rather
    than "GAIA cannot look here".

    Args:
        source_key: A discovery source name as used by ``scan_all``.
        scanner: Zero-argument callable returning the scanner's fact dicts.
        on_failure: Records a scanner's failure and returns the line to show.

    Returns:
        ``(items, message)``. *message* is a line to show when the source cannot
        run or failed, and is None when the scan succeeded.
    """
    from gaia.agents.base.discovery import covered_by_twin, unsupported_reason

    if covered_by_twin(source_key):
        return [], None
    reason = unsupported_reason(source_key)
    if reason:
        return [], f"  {reason}"
    try:
        return scanner(), None
    except Exception as e:  # noqa: BLE001 - reported through on_failure
        return [], on_failure(source_key, e)


def _lines(items: List[Dict]) -> str:
    return "\n".join(f"  {item['content']}" for item in items)


def _shareable(items: List[Dict]) -> List[Dict]:
    return [i for i in items if not i.get("sensitive") and i.get("content")]


def collect_sections(
    discovery,
    sections: List[str],
    *,
    include_browser: bool,
    include_personal_files: bool,
    on_failure: Callable[[str, Exception], str],
) -> Iterator[str]:
    """Scan this PC, appending prompt sections to *sections*; yield progress lines.

    Browser history and personal files are read only when the caller asks for
    them, which it may do only where the user agreed to it.
    """

    def scan(source_key, scanner):
        return scan_or_reason(source_key, scanner, on_failure)

    if include_browser:
        yield "Reading browser history..."
        items, message = scan(
            "browser_history", lambda: discovery.scan_browser_history(days=30)
        )
        if message:
            yield message
        elif items:
            sections.append(
                "BROWSER HISTORY (top domains, last 30 days):\n" + _lines(items[:40])
            )
            yield f"  Collected {len(items)} domains"

    yield "Collecting installed apps..."
    items, message = scan("installed_apps", discovery.scan_installed_apps)
    prefix = "Installed app: "
    apps = [
        item["content"][len(prefix) :].strip()
        for item in items
        if item.get("content", "").startswith(prefix)
    ]
    if message:
        yield message
    elif apps:
        sections.append("INSTALLED APPS:\n  " + ", ".join(apps))
        yield f"  Found {len(apps)} apps"

    yield "Scanning recent file types..."
    items, message = scan("recent_file_types", discovery.scan_recent_file_types)
    if message:
        yield message
    elif items:
        sections.append("RECENT FILE TYPES:\n" + _lines(items))

    yield "Scanning gaming & media..."
    items, message = scan("gaming_and_media", discovery.scan_gaming_and_media)
    if message:
        yield message
    elif items:
        sections.append("GAMING AND MEDIA:\n" + _lines(items))

    if include_personal_files:
        yield "Scanning personal files..."
        items, message = scan("personal_files", discovery.scan_personal_files)
        if message:
            yield message
        elif items:
            sections.append(_PERSONAL_FILES + "\n" + _lines(items))
            yield f"  Found {len(items)} personal file insights"

    yield "Scanning app usage frequency..."
    usage: List[Dict] = []
    for source_key, scanner in (
        ("windows_userassist", discovery.scan_windows_userassist),
        ("macos_app_usage", discovery.scan_macos_app_usage),
    ):
        items, message = scan(source_key, scanner)
        if message:
            yield message
        usage.extend(items)
    if usage:
        sections.append("FREQUENTLY USED APPS:\n" + _lines(usage[:20]))
        yield f"  Found {len(usage)} usage signals"

    yield "Collecting git identity & projects..."
    items, message = scan("git_identity", discovery.scan_git_identity)
    if message:
        yield message
    if _shareable(items):
        sections.append("GIT IDENTITY:\n" + _lines(_shareable(items)))

    items, message = scan("project_manifests", discovery.scan_project_manifests)
    if message:
        yield message
    if _shareable(items):
        sections.append(
            "PROJECT MANIFESTS (sample):\n" + _lines(_shareable(items)[:10])
        )


def build_prompt(sections: List[str]) -> str:
    """The inference prompt for *sections*."""
    personal = any(s.startswith(_PERSONAL_FILES) for s in sections)
    return INFER_PROMPT.format(
        sections="\n\n".join(sections),
        personal=_PERSONAL_FOCUS if personal else "",
    )
