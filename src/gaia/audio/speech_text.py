# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Turning a reply's markdown into text a voice can read.

speakable_text mirrors src/gaia/apps/webui/src/utils/speechText.ts and
tui/internal/speech/text.go.
"""

import re

from gaia.utils.markdown_text import strip_markdown_links

_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)

# Order matters: a table's rule line goes before its rows are read as cells.
_MARKS = (
    (re.compile(r"</?[a-z][^>]*>", re.I), ""),
    (re.compile(r"https?://\S+"), ""),
    (re.compile(r"`([^`]*)`"), r"\1"),
    (re.compile(r"^[ \t]*(?:[-*_][ \t]*){3,}$", re.M), ""),
    (re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+", re.M), ""),
    (re.compile(r"^[ \t]*>[ \t]?", re.M), ""),
    (re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+", re.M), ""),
    (re.compile(r"^[ \t]*\|?[ \t:|-]+\|[ \t:|-]*$", re.M), ""),
    (
        re.compile(r"^[ \t]*\|(.*?)\|?[ \t]*$", re.M),
        lambda m: ", ".join(filter(None, map(str.strip, m[1].split("|")))),
    ),
    (re.compile(r"(\*\*|\*|~~)(\S(?:.*?\S)??)\1", re.S), r"\2"),
    # Underscores mark emphasis only outside a word, never in snake_case.
    (
        re.compile(
            r"(?<![A-Za-z0-9_])(__|_)(\S(?:.*?\S)??)\1(?![A-Za-z0-9_])",
            re.S,
        ),
        r"\2",
    ),
)

_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(\S.*?)(?:[ \t]+#+)?[ \t]*$", re.M)
_IMAGE = re.compile(r"!\[([^\]\n]*)\]\((?:[^()\n]|\([^()\n]*\))*\)")
# The outer bars are optional, and a table can start on a list item's own line.
_TABLE = re.compile(
    r"^(?:[ \t]*(?:[-*+]|\d+[.)])[ \t]+)?(?=.*\|)(.+)\n"
    r"(?=.*\|)[ \t:|]*-[ \t:|-]*(?:\n|\Z)"
    r"((?:(?=.*\|).+(?:\n|\Z))*)",
    re.M,
)

#: A longer table is cut off here, because listening to every row takes minutes.
_MAX_SPOKEN_ROWS = 5


def _cells(row: str) -> list[str]:
    row = row.strip().removeprefix("|").removesuffix("|")
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", row)]


def _describe_table(match: re.Match) -> str:
    columns = _cells(match[1])
    # A no-break space in front keeps "> 16 GB" or "1. Install" from being read as a
    # quote or list mark at the start of a cell or row. speakable_text strips it.
    rows = [
        [speakable_text(f"\xa0{c}") for c in _cells(row)]
        for row in match[2].splitlines()
    ]
    size = " and ".join(
        f"{n} {word}" + ("" if n == 1 else "s")
        for n, word in ((len(rows), "row"), (len(columns), "column"))
    )
    lines = [f"Table with {size}: {', '.join(filter(None, columns))}"]
    for row in rows[:_MAX_SPOKEN_ROWS]:
        pairs = [(c, v) for c, v in zip(columns, row) if v]
        lines.append("\xa0" + ", ".join(f"{c}: {v}" if c else v for c, v in pairs))
    if len(rows) > _MAX_SPOKEN_ROWS:
        lines.append(f"And {len(rows) - _MAX_SPOKEN_ROWS} more")
    return "\n".join(lines) + "\n"


def spoken_reply(markdown: str) -> str:
    """What the voice says for a reply: also tells what is a heading, image or table."""
    text = _HEADING.sub(r"Heading: \1", markdown.replace("\r\n", "\n"))
    text = _IMAGE.sub(lambda m: m[1] and f"Image: {m[1].rstrip('.')}.", text)
    return speakable_text(_TABLE.sub(_describe_table, text))


def speakable_text(markdown: str) -> str:
    """The words of a markdown reply, as a person would read them aloud.

    Code blocks, images, raw URLs and table rules are skipped; links read as
    their text; list, heading and emphasis marks are dropped.
    """
    text = _FENCE.sub("\n", markdown.replace("\r\n", "\n"))
    text = strip_markdown_links(text, drop_images=True, allow_empty_link=False)
    for pattern, replacement in _MARKS:
        text = pattern.sub(replacement, text)
    return "\n".join(filter(None, map(str.strip, text.split("\n"))))
