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


def strip_markdown_links(
    text: str,
    *,
    target_allows_whitespace: bool = True,
    on_link: Optional[Callable[[str, str], None]] = None,
) -> str:
    """Replace ``[label](target)`` and ``![alt](target)`` with their label.

    Brackets balance, so ``[report[1].pdf](u)`` keeps its whole label and an
    unclosed outer bracket like ``[a [b](u)`` resolves to its inner ``[b](u)``.
    A target may still contain ``[``, as an IPv6 URL does. Pass
    ``target_allows_whitespace=False`` for callers that only accept a
    single-token target, such as chat search.

    *on_link*, when given, is called with each link's label and target as the
    link is found, so a caller that needs the target does not have to scan the
    message again with a pattern that can backtrack.
    """
    if "[" not in text:
        return text

    matches = _match_brackets(text)
    out = []
    i = 0
    length = len(text)
    close_paren = -1
    next_space = -1
    space_scanned_to = -1
    no_paren = False

    while i < length:
        if text[i] != "[":
            out.append(text[i])
            i += 1
            continue

        close_bracket = matches[i]
        if (
            close_bracket < 0
            or close_bracket + 1 >= length
            or text[close_bracket + 1] != "("
        ):
            out.append(text[i])
            i += 1
            continue

        label = text[i + 1 : close_bracket]
        target_start = close_bracket + 2
        if close_paren < target_start and not no_paren:
            close_paren = text.find(")", target_start)
            if close_paren < 0:
                no_paren = True
        if no_paren or close_paren < target_start:
            out.append(text[i])
            i += 1
            continue

        # The optional ``!`` of an image is already in ``out``.
        if not target_allows_whitespace:
            # A target that spans a space is not a link; remember where the
            # next space is so a rejected candidate does not rescan its whole
            # target from every ``[`` it contains.
            if next_space < target_start or space_scanned_to < close_paren:
                next_space = -1
                for j in range(target_start, close_paren):
                    if text[j].isspace():
                        next_space = j
                        break
                space_scanned_to = close_paren
            if next_space >= 0:
                out.append(text[i])
                i += 1
                continue
        if out and out[-1] == "!":
            out.pop()
        if on_link is not None:
            on_link(label, text[target_start:close_paren])
        out.append(label)
        i = close_paren + 1

    return "".join(out)
