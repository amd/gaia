#!/usr/bin/env python
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Build the app-help catalog the ``app_help`` tool searches, from the guides.

    python util/build_app_help.py           # rewrite the catalog
    python util/build_app_help.py --check   # exit 1 when it is out of date

The guides under ``docs/guides/`` are the only source. The catalog is a copy cut
into sections and written as a Python module, so it ships in the wheel and the
agent binary, which carry no docs and no data files. The same catalog, with the
places and controls of ``app_help.py``, is also written as C++ data for gaiacpp,
with a fixture of what the Python tool answers that gaiacpp's tests hold it to.
``tests/unit/test_app_help_catalog.py`` fails when any of them differ.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

REPO = Path(__file__).resolve().parents[1]
CATALOG = REPO / "src" / "gaia" / "agents" / "tools" / "app_help_sections.py"
CPP_CATALOG = REPO / "cpp" / "agents" / "gaiacpp" / "app_help_data.inc"
CASES = REPO / "tests" / "fixtures" / "app_help_cases.json"

#: Topics whose Python answers gaiacpp's tests compare against, on each surface.
CASE_TOPICS: Tuple[str, ...] = (
    "turn on dark mode",
    "turn off memory",
    "connect Gmail",
    "where do I add an API key",
    "switch models",
    "pin a chat",
    "what does full access mean",
    "reopen a session",
    "keyboard shortcuts",
    "change the language to Arabic",
    "local only",
    "schedule a task every morning",
    "show resource usage",
    "xyzzy frobnicate",
)
CASE_SURFACES: Tuple[str, ...] = ("agent_ui", "tui", "cli")

#: Each guide and the app it describes.
GUIDES: Tuple[Tuple[str, str], ...] = (
    ("docs/guides/agent-ui.mdx", "agent_ui"),
    ("docs/guides/agent-ui/getting-started.mdx", "agent_ui"),
    ("docs/guides/agent-ui/features.mdx", "agent_ui"),
    ("docs/guides/agent-ui/chat.mdx", "agent_ui"),
    ("docs/guides/agent-ui/documents.mdx", "agent_ui"),
    ("docs/guides/agent-ui/control.mdx", "agent_ui"),
    ("docs/guides/agent-ui/extend.mdx", "agent_ui"),
    ("docs/guides/agent-ui/desktop.mdx", "agent_ui"),
    ("docs/guides/agent-ui/settings.mdx", "agent_ui"),
    ("docs/guides/tui.mdx", "tui"),
    ("docs/guides/tui/getting-started.mdx", "tui"),
    ("docs/guides/tui/features.mdx", "tui"),
    ("docs/guides/tui/chat.mdx", "tui"),
    ("docs/guides/tui/commands.mdx", "tui"),
    ("docs/guides/tui/models.mdx", "tui"),
    ("docs/guides/tui/permissions.mdx", "tui"),
    ("docs/guides/tui/settings.mdx", "tui"),
)

#: Heading depth given to a titled tag, below any markdown heading.
_TAG_LEVEL = 9

#: Guide sections about asking GAIA for help: they quote the very questions
#: they describe, so they would crowd out the answer.
SKIPPED_HEADINGS = frozenset(
    {"Ask GAIA about the app", "Asking GAIA about the terminal app"}
)

#: Longest text one catalog entry holds; a longer section is cut at paragraphs.
MAX_CHARS = 1600

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_HEADING = re.compile(r"^(#{2,4})\s+(.+?)\s*$")
_TITLED_TAG = re.compile(r"^\s*<(?:Accordion|Step|Tab|Card)\b[^>]*\btitle=\"([^\"]+)\"")
_TITLED_TAG_END = re.compile(r"^\s*</(?:Accordion|Step|Tab|Card)>")
_DROPPED_BLOCK = re.compile(r"<(Frame|small)\b.*?</\1>", re.S)
_TAG = re.compile(r"</?[A-Za-z][^>\n]*>")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_FENCE = re.compile(r"^\s*(?:```|~~~)")
_FENCED_CODE = re.compile(
    r"(?ms)^[ \t]*(?P<fence>(?P<char>`|~)(?P=char){2,})[^\n]*\n"
    r".*?^[ \t]*(?P=char){3,}[ \t]*(?:\n|\Z)"
)
_INLINE_CODE = re.compile(r"(?P<ticks>`+)(?P<code>.+?)(?P=ticks)")


def _title(text: str, path: str) -> str:
    front = _FRONTMATTER.match(text)
    found = (
        re.search(r'^title:\s*"?(.*?)"?\s*$', front.group(1), re.M) if front else None
    )
    if not found:
        raise ValueError(f"{path} has no title in its frontmatter")
    return found.group(1)


def _strip_tags(text: str) -> str:
    """Remove JSX tags, but keep angle-bracket placeholders inside code."""
    saved: List[str] = []

    def keep(match: re.Match[str]) -> str:
        saved.append(match.group(0))
        return f"\x00{len(saved) - 1}\x00"

    text = _FENCED_CODE.sub(keep, text)
    text = _INLINE_CODE.sub(keep, text)
    text = _TAG.sub("", text)
    for index, code in enumerate(saved):
        text = text.replace(f"\x00{index}\x00", code)
    return text


def _clean(lines: List[str]) -> str:
    """Guide text as plain markdown: no JSX tags, no link targets, no blank runs."""
    text = _LINK.sub(r"\1", "\n".join(lines))
    text = _strip_tags(text)
    text = "\n".join(line.rstrip() for line in text.splitlines())
    # Text nested in a Step or an Accordion is indented in the guide's source.
    paragraphs = [textwrap.dedent(p) for p in re.split(r"\n{2,}", text)]
    return "\n\n".join(p for p in paragraphs if p.strip()).strip()


def _split(text: str) -> Iterator[str]:
    """*text* in pieces of at most ``MAX_CHARS``, cut between paragraphs."""
    piece = ""
    for paragraph in text.split("\n\n"):
        while len(paragraph) > MAX_CHARS:
            cut = paragraph.rfind("\n", 0, MAX_CHARS)
            cut = cut if cut > 0 else MAX_CHARS
            if piece:
                yield piece
                piece = ""
            yield paragraph[:cut]
            paragraph = paragraph[cut:].lstrip("\n")
        if piece and len(piece) + len(paragraph) + 2 > MAX_CHARS:
            yield piece
            piece = paragraph
        else:
            piece = f"{piece}\n\n{paragraph}" if piece else paragraph
    if piece:
        yield piece


def sections_of(path: str, app: str) -> List[Dict[str, str]]:
    """One guide as catalog entries: a heading path and the text under it."""
    raw = (REPO / path).read_text(encoding="utf-8")
    guide = _title(raw, path)
    body = _DROPPED_BLOCK.sub("", _FRONTMATTER.sub("", raw, count=1))
    trail: List[Tuple[int, str]] = []
    block: List[str] = []
    out: List[Dict[str, str]] = []
    in_fence = False

    def flush() -> None:
        text = _clean(block)
        block.clear()
        if not text:
            return
        if any(name in SKIPPED_HEADINGS for _, name in trail):
            return
        heading = " › ".join([guide] + [name for _, name in trail])
        for piece in _split(text):
            out.append({"app": app, "title": heading, "text": piece})

    for line in body.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        heading = None if in_fence else _HEADING.match(line)
        tagged = None if in_fence else _TITLED_TAG.match(line)
        if heading:
            flush()
            level = len(heading.group(1))
            trail[:] = [(lv, name) for lv, name in trail if lv < level]
            trail.append((level, _LINK.sub(r"\1", heading.group(2))))
        elif tagged:
            flush()
            # A titled tag nests under the heading, or the tag, it sits in.
            trail.append(
                (max(_TAG_LEVEL, trail[-1][0] + 1 if trail else 0), tagged.group(1))
            )
            if line.rstrip().endswith("/>"):
                trail.pop()
        elif not in_fence and _TITLED_TAG_END.match(line):
            flush()
            if trail and trail[-1][0] >= _TAG_LEVEL:
                trail.pop()
        else:
            block.append(line)
    flush()
    return out


def build() -> List[Dict[str, str]]:
    """Every guide's entries, in guide order."""
    return [entry for path, app in GUIDES for entry in sections_of(path, app)]


_HEADER = '''# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The app guides, cut into sections for the ``app_help`` tool.

Generated from ``docs/guides`` by ``util/build_app_help.py``. Do not edit:
change the guide and run the script.
"""

# pylint: disable=line-too-long,too-many-lines

#: ``(app, title, text)`` for each guide section, in guide order.
SECTIONS = (
'''


def _literal(text: str) -> str:
    """*text* as a string literal, with the quotes black would pick."""
    body = json.dumps(text, ensure_ascii=False)[1:-1]
    if text.count('"') <= text.count("'"):
        return f'"{body}"'
    return "'" + body.replace('\\"', '"').replace("'", "\\'") + "'"


def render(entries: List[Dict[str, str]]) -> str:
    """The catalog module's source, laid out the way black leaves it."""
    rows = []
    for entry in entries:
        fields = (entry["app"], entry["title"], entry["text"])
        lines = "".join(f"        {_literal(field)},\n" for field in fields)
        rows.append(f"    (\n{lines}    ),\n")
    return _HEADER + "".join(rows) + ")\n"


def _cpp_literal(text: str) -> str:
    """*text* as C++ string literals, one per line of it, bytes outside ASCII in octal."""
    out = []
    for line in text.encode("utf-8").splitlines(keepends=True):
        body = ""
        for byte in line:
            char = chr(byte)
            if char in '\\"?':
                body += "\\" + char
            elif char == "\n":
                body += "\\n"
            elif char == "\t":
                body += "\\t"
            elif 32 <= byte < 127:
                body += char
            else:
                body += f"\\{byte:03o}"
        out.append(f'"{body}"')
    return "\n         ".join(out) if out else '""'


def _joined(names: Any) -> str:
    """*names* as one ``|``-separated C++ literal."""
    names = list(names)
    for name in names:
        if "|" in name:
            raise ValueError(
                f"{name!r} holds a '|', which separates names in {CPP_CATALOG}"
            )
    return _cpp_literal("|".join(names))


_CPP_HEADER = """// Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
// SPDX-License-Identifier: MIT
//
// The app guides, cut into sections, and the places and controls app_help may
// name: the same catalog as src/gaia/agents/tools/app_help_sections.py and
// app_help.py. Generated by util/build_app_help.py. Do not edit: change the
// guide (or app_help.py) and run the script.
//
// Lists of names are one string, separated by '|'.

// clang-format off
"""


def render_cpp() -> str:
    """The C++ catalog gaiacpp compiles in, from the Python one."""
    from gaia.agents.tools import app_help

    rows = [_CPP_HEADER, "\nconstexpr SettingsTab kSettingsTabs[] = {\n"]
    for tab, label in app_help.SETTINGS_TABS.items():
        rows.append(f"    {{{_cpp_literal(tab)}, {_cpp_literal(label)}}},\n")
    rows.append("};\n\nconstexpr PlaceEntry kPlaces[] = {\n")
    for pid, place in app_help.PLACES.items():
        rows.append(
            f"    {{{_cpp_literal(pid)}, {_cpp_literal(place.name)}, "
            f"{_joined(place.keywords)}}},\n"
        )
    rows.append("};\n\nconstexpr ControlEntry kControls[] = {\n")
    for cid, control in app_help.CONTROLS.items():
        rows.append(
            f"    {{{_cpp_literal(cid)}, {_cpp_literal(control.name)}, "
            f"{_cpp_literal(control.place)}, {_joined(control.keywords)}, "
            f"{_joined(control.choices)}}},\n"
        )
    rows.append("};\n\nconstexpr SectionEntry kSections[] = {\n")
    for section in app_help.load_sections():
        rows.append(
            f"    {{{_cpp_literal(section.app)},\n"
            f"     {_cpp_literal(section.title)},\n"
            f"     {_cpp_literal(section.text)},\n"
            f"     {_joined(section.title_places)},\n"
            f"     {_joined(section.places)}}},\n"
        )
    rows.append("};\n\n// clang-format on\n")
    return "".join(rows)


def render_cases() -> str:
    """What the Python tool answers for each case topic, section text as its size."""
    from types import SimpleNamespace

    from gaia.agents.tools.app_help_tools import AppHelpToolsMixin

    class _Agent(AppHelpToolsMixin):
        def __init__(self, surface: str) -> None:
            self.config = SimpleNamespace(surface=surface)

    cases = []
    for topic in CASE_TOPICS:
        for surface in CASE_SURFACES:
            result = _Agent(surface)._app_help(topic)
            for section in result["sections"]:
                section["text_bytes"] = len(section.pop("text").encode("utf-8"))
            cases.append({"topic": topic, "surface": surface, "result": result})
    doc = {
        "_comment": (
            "What the Python app_help tool answers, generated by "
            "util/build_app_help.py. cpp/tests/test_app_help.cpp holds gaiacpp's "
            "app_help to it. Each section's text is given as its size in UTF-8 bytes."
        ),
        "cases": cases,
    }
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def _outputs(built: str) -> Dict[Path, str]:
    """Every generated file and what it should hold, from the Python catalog *built*."""
    if str(REPO / "src") not in sys.path:
        sys.path.insert(0, str(REPO / "src"))
    current = CATALOG.read_text(encoding="utf-8") if CATALOG.exists() else ""
    if current != built:
        raise RuntimeError(f"{CATALOG} must be written before the files built from it")
    return {CPP_CATALOG: render_cpp(), CASES: render_cases()}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when out of date")
    args = parser.parse_args()
    built = render(build())
    if args.check:
        stale = [CATALOG] if _read(CATALOG) != built else []
        if not stale:
            stale = [p for p, text in _outputs(built).items() if _read(p) != text]
        for path in stale:
            print(
                f"{path.relative_to(REPO)} is out of date with docs/guides. "
                "Run: python util/build_app_help.py",
                file=sys.stderr,
            )
        return 1 if stale else 0
    CATALOG.write_text(built, encoding="utf-8")
    for path, text in _outputs(built).items():
        path.write_bytes(text.encode("utf-8"))
    print(
        f"Wrote {built.count(chr(10) + '    (' + chr(10))} sections to {CATALOG.relative_to(REPO)}, "
        f"{CPP_CATALOG.relative_to(REPO)} and {CASES.relative_to(REPO)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
