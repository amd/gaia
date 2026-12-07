# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""One-pass removal of inline Markdown links from user text.

The obvious pattern, ``!?\\[([^\\]]*)\\]\\([^)]*\\)``, rescans the rest of the
message from every ``[`` when there is no closing delimiter, so a bracket-heavy
message takes seconds. This scan keeps the label bounded: it ends at the first
``]`` and may not contain another ``[``. A failed delimiter search is
remembered, so every character is visited once.
"""

from __future__ import annotations


def strip_markdown_links(text: str, *, target_allows_whitespace: bool = True) -> str:
    """Replace ``[label](target)`` and ``![alt](target)`` with their label.

    A label containing ``[`` is not a link, so a nested shape like
    ``[a [b](u)`` resolves to its inner ``[b](u)``. That is the one deliberate
    difference from the old unbounded pattern, which treated the whole thing as
    one link. A target may still contain ``[``, as an IPv6 URL does. Pass
    ``target_allows_whitespace=False`` for callers that only accept a
    single-token target, such as chat search.
    """
    if "[" not in text:
        return text

    out = []
    i = 0
    length = len(text)
    close_bracket = -1
    close_paren = -1
    next_space = -1
    space_scanned_to = -1
    no_bracket = False
    no_paren = False

    while i < length:
        if text[i] != "[":
            out.append(text[i])
            i += 1
            continue

        if close_bracket < i + 1 and not no_bracket:
            close_bracket = text.find("]", i + 1)
            if close_bracket < 0:
                no_bracket = True
        if no_bracket or close_bracket < i + 1:
            out.append(text[i:])
            break

        if (
            text.find("[", i + 1, close_bracket) >= 0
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
        out.append(label)
        i = close_paren + 1

    return "".join(out)
