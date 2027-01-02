# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One-pass removal of inline Markdown links from user text.

The obvious pattern, ``!?\\[([^\\]]*)\\]\\([^)]*\\)``, rescans the rest of the
message from every ``[`` when there is no closing delimiter, so a bracket-heavy
message takes seconds. This scan matches each opening bracket to its closing
bracket once, then looks for the ``(target)`` that follows. A failed ``)``
search is remembered, so every character is visited once.
"""

from __future__ import annotations

from typing import Callable, List, Optional


def _match_brackets(text: str) -> List[int]:
    """For each ``[``, the index of its matching ``]``, or -1."""
    matches = [-1] * len(text)
    stack: List[int] = []
    for index, char in enumerate(text):
        if char == "[":
            stack.append(index)
        elif char == "]" and stack:
            matches[stack.pop()] = index
    return matches


def _next_close_parens(text: str) -> List[int]:
    """For each index, the index of the next ``)`` at or after it, or -1."""
    length = len(text)
    next_paren = [-1] * length
    pos = 0
    while pos < length:
        found = text.find(")", pos)
        if found < 0:
            break
        next_paren[pos : found + 1] = [found] * (found + 1 - pos)
        pos = found + 1
    return next_paren


def _next_spaces(text: str) -> List[int]:
    """For each index, the index of the next whitespace at or after it, or -1."""
    length = len(text)
    next_space = [-1] * length
    last_space = -1
    for index in range(length - 1, -1, -1):
        if text[index].isspace():
            last_space = index
        next_space[index] = last_space
    return next_space


def strip_markdown_links(
    text: str,
    *,
    target_allows_whitespace: bool = True,
    drop_images: bool = False,
    allow_empty_link: bool = True,
    on_link: Optional[Callable[[str, str], None]] = None,
) -> str:
    """Replace ``[label](target)`` and ``![alt](target)`` with their label.

    Brackets balance, so ``[report[1].pdf](u)`` keeps its whole label and an
    unclosed outer bracket like ``[a [b](u)`` resolves to its inner ``[b](u)``.
    A target may still contain ``[``, as an IPv6 URL does. Pass
    ``target_allows_whitespace=False`` for callers that only accept a
    single-token target, such as chat search. *drop_images* removes an image
    with its alt text, and ``allow_empty_link=False`` leaves ``[](target)`` as is.

    *on_link*, when given, is called with each link's label and target as the
    link is found, so a caller that needs the target does not have to scan the
    message again with a pattern that can backtrack.
    """
    if "[" not in text or "](" not in text or ")" not in text:
        return text

    matches = _match_brackets(text)
    next_paren = _next_close_parens(text)
    next_space = None if target_allows_whitespace else _next_spaces(text)
    out: List[str] = []
    i = 0
    length = len(text)

    while i < length:
        if text[i] != "[":
            out.append(text[i])
            i += 1
            continue

        # Only a literal ``!`` immediately before ``[`` in the source text
        # marks an image; a ``!`` emitted as the previous link's label stays.
        image = i > 0 and text[i - 1] == "!"
        close_bracket = matches[i]
        if (
            close_bracket < 0
            or close_bracket + 1 >= length
            or text[close_bracket + 1] != "("
            or (close_bracket == i + 1 and not image and not allow_empty_link)
        ):
            out.append(text[i])
            i += 1
            continue

        target_start = close_bracket + 2
        close_paren = next_paren[target_start] if target_start < length else -1
        if close_paren < 0:
            out.append(text[i])
            i += 1
            continue

        if next_space is not None:
            space_at = next_space[target_start] if target_start < close_paren else -1
            if 0 <= space_at < close_paren:
                out.append(text[i])
                i += 1
                continue

        if image:
            out.pop()
        label = text[i + 1 : close_bracket]
        if on_link is not None:
            on_link(label, text[target_start:close_paren])
        if not (image and drop_images):
            out.append(label)
        i = close_paren + 1

    return "".join(out)
