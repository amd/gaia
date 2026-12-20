# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Text of parsed HTML, spaced the way a browser shows it.

Inline tags (``<a>``, ``<b>``) never add or remove a space; block tags and
``<br>`` separate.
"""

import re
from typing import Iterator, List

from bs4 import CData, NavigableString

_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_CELLS = ("td", "th")
#: Blocks whose text is content; text elsewhere (a bare ``<div>``) often is not.
_CONTENT = frozenset({"p", "li", "blockquote", "caption", *_CELLS})
_BLOCKS = frozenset(
    {
        "address",
        "article",
        "aside",
        "body",
        "center",
        "dd",
        "details",
        "dialog",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "head",
        "header",
        "hr",
        "html",
        "legend",
        "main",
        "nav",
        "ol",
        "option",
        "pre",
        "section",
        "summary",
        "table",
        "tbody",
        "tfoot",
        "thead",
        "title",
        "tr",
        "ul",
        *_CONTENT,
        *_HEADINGS,
    }
)
#: In a cell, these mean the table lays out a page rather than holding data.
_LAYOUT = ["table", "tr", "pre", "blockquote", *sorted(_HEADINGS)]

_EDGE = object()
_BREAK = object()


def _is_text(node) -> bool:
    # Exact types: no comments, doctype, script or style text.
    return type(node) in (NavigableString, CData)


def _pieces(root) -> Iterator[object]:
    """Strings under *root* in order, with ``_EDGE`` and ``_BREAK`` between."""
    stack = list(reversed(root.contents))
    while stack:
        node = stack.pop()
        if node is _EDGE:
            yield _EDGE
        elif isinstance(node, NavigableString):
            if _is_text(node):
                yield str(node)
        elif node.name == "br":
            yield _BREAK
        else:
            if node.name in _BLOCKS:
                yield _EDGE
                stack.append(_EDGE)
            stack.extend(reversed(node.contents))


def inline_text(root) -> str:
    """Everything under *root* on one line."""
    parts = (piece if isinstance(piece, str) else " " for piece in _pieces(root))
    return " ".join("".join(parts).split())


def _preformatted(root) -> str:
    """Text of a ``<pre>`` with its spaces and line breaks."""
    parts: List[str] = []
    for piece in _pieces(root):
        if piece is _BREAK:
            parts.append("\n")
        elif piece is not _EDGE:
            parts.append(piece)
        elif parts and not parts[-1].endswith("\n"):
            parts.append("\n")
    text = "".join(parts).replace("\r\n", "\n")
    return re.sub(r"\A(?:[ \t]*\n)+", "", text).rstrip()


def _is_layout(row, cells) -> bool:
    return (
        row.find(_LAYOUT) is not None
        or any(len(cell.find_all("p", limit=2)) > 1 for cell in cells)
        or (len(cells) == 1 and row.find("li") is not None)
    )


def _heading(name: str, text: str) -> List[str]:
    if name == "h1":
        return [f"\n{text}", "=" * min(len(text), 60)]
    if name == "h2":
        return [f"\n{text}", "-" * min(len(text), 60)]
    return [f"\n### {text}"]


def page_text(soup, whole_page: bool = False) -> str:
    """Readable text of a page, each passage once and one block per line.

    Reads headings, paragraphs, list items, quotes, code and table rows
    (``cell | cell``). *whole_page* also takes text outside those, as plain
    lines with no heading or list marks.
    """
    lines: List[str] = []
    parts: List[str] = []
    bullet = ""

    def flush() -> None:
        nonlocal bullet
        for line in "".join(parts).split("\n"):
            line = " ".join(line.split())
            if line:
                lines.append(bullet + line)
                bullet = ""
        parts.clear()

    # A node with whether its text is content, or a closing mark with its tag.
    # Iterative, so a deeply nested page cannot exhaust the recursion limit.
    # A layout cell's own text is content; a <div> inside it is judged afresh.
    stack = [(soup, "")]
    while stack:
        node, inside = stack.pop()
        if node is _EDGE:
            if inside == "space":
                parts.append(" ")
            else:
                flush()
                if inside == "li":
                    bullet = ""
            continue
        if isinstance(node, NavigableString):
            if _is_text(node) and (inside or whole_page):
                parts.append(re.sub(r"\s+", " ", node))
            continue
        name = node.name
        if name == "br":
            parts.append("\n")
            continue
        if name in _HEADINGS:
            flush()
            bullet = ""
            text = inline_text(node)
            if text:
                lines.extend([text] if whole_page else _heading(name, text))
            continue
        if name == "pre":
            flush()
            bullet = ""
            text = _preformatted(node)
            if text:
                lines.append(text)
            continue
        if name == "tr":
            cells = node.find_all(_CELLS, recursive=False)
            if cells and not _is_layout(node, cells):
                flush()
                texts = [inline_text(cell) for cell in cells]
                if any(texts):
                    lines.append(bullet + " | ".join(texts))
                    bullet = ""
                continue
        if name in _CONTENT:
            flush()
            if name == "li":
                bullet = "" if whole_page else "  - "
            stack.append((_EDGE, name))
            inside = "cell" if name in _CELLS else "block"
        elif name in _BLOCKS:
            if inside == "block":
                parts.append(" ")
                stack.append((_EDGE, "space"))
            else:
                flush()
                stack.append((_EDGE, name))
                inside = ""
        stack.extend((child, inside) for child in reversed(node.contents))
    flush()
    return "\n".join(lines).strip("\n")
