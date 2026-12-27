# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Strip what a terminal would act on from untrusted text before printing it.

Twin of ``tui/internal/textutil/terminal.go``; both are pinned by
``tests/fixtures/terminal_text_vectors.json``.
"""

_STRING_INTRODUCERS = {"]", "P", "X", "^", "_"}
_C1_STRING_STARTS = {"\x9d", "\x90", "\x98", "\x9e", "\x9f"}


def _is_bidi_control(ch: str) -> bool:
    cp = ord(ch)
    return 0x202A <= cp <= 0x202E or 0x2066 <= cp <= 0x2069


def _skip_csi(s: str, j: int) -> int:
    n = len(s)
    while j < n and 0x20 <= ord(s[j]) <= 0x3F:
        j += 1
    while j < n and 0x20 <= ord(s[j]) <= 0x2F:
        j += 1
    if j < n and 0x40 <= ord(s[j]) <= 0x7E:
        return j + 1
    return j


def _skip_string(s: str, j: int, no_stop: list) -> int:
    # Unterminated, only the introducer goes; the rest is harmless once ESC is gone.
    # no_stop[0]: past it there is no BEL/ST/ESC, so hostile input stays linear.
    if j >= no_stop[0]:
        return j
    n = len(s)
    for k in range(j, n):
        ch = s[k]
        if ch in ("\x07", "\x9c"):
            return k + 1
        if ch == "\x1b":
            if k + 1 < n and s[k + 1] == "\\":
                return k + 2
            return j
    no_stop[0] = j
    return j


def _skip_escape(s: str, i: int, no_stop: list) -> int:
    n = len(s)
    if i + 1 >= n:
        return i + 1
    nxt = s[i + 1]
    if nxt == "[":
        return _skip_csi(s, i + 2)
    if nxt in _STRING_INTRODUCERS:
        return _skip_string(s, i + 2, no_stop)
    j = i + 1
    while j < n and 0x20 <= ord(s[j]) <= 0x2F:
        j += 1
    if j < n and 0x30 <= ord(s[j]) <= 0x7E:
        return j + 1
    return i + 1


def sanitize_terminal_text(text: str) -> str:
    """Remove escape sequences, C0/C1 controls, DEL and bidi overrides.

    Newlines and tabs are kept. Apply before adding the app's own styling.
    """
    if not text:
        return text
    out = []
    i = 0
    n = len(text)
    no_stop = [n + 1]
    while i < n:
        ch = text[i]
        cp = ord(ch)
        if ch == "\x1b":
            i = _skip_escape(text, i, no_stop)
        elif ch == "\x9b":
            i = _skip_csi(text, i + 1)
        elif ch in _C1_STRING_STARTS:
            i = _skip_string(text, i + 1, no_stop)
        elif ch in ("\n", "\t"):
            out.append(ch)
            i += 1
        elif cp < 0x20 or 0x7F <= cp <= 0x9F or _is_bidi_control(ch):
            i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)
