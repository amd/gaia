#!/usr/bin/env python
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Build the app-help catalog the ``app_help`` tool searches, from the guides.

    python util/build_app_help.py           # rewrite the catalog
    python util/build_app_help.py --check   # exit 1 when it is out of date

The guides under ``docs/guides/`` are the only source. The catalog is a copy cut
into sections and written as a Python module, so it ships in the wheel and the
agent binary, which carry no docs and no data files.
``tests/unit/test_app_help_catalog.py`` fails when the two differ.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

REPO = Path(__file__).resolve().parents[1]
CATALOG = REPO / "src" / "gaia" / "agents" / "tools" / "app_help_sections.py"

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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when out of date")
    args = parser.parse_args()
    built = render(build())
    if args.check:
        current = CATALOG.read_text(encoding="utf-8") if CATALOG.exists() else ""
        if current != built:
            print(
                f"{CATALOG.relative_to(REPO)} is out of date with docs/guides. "
                "Run: python util/build_app_help.py",
                file=sys.stderr,
            )
            return 1
        return 0
    CATALOG.write_text(built, encoding="utf-8")
    print(
        f"Wrote {built.count(chr(10) + '    (' + chr(10))} sections to {CATALOG.relative_to(REPO)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
