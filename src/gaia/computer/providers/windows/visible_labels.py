# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read the labels on a small native form without turning text into actions."""

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Tuple

from .controls import (
    BUTTON,
    CHECKBOX,
    DOCUMENT,
    TABLE,
    TEXT,
    TOGGLE_STATES,
    Identity,
    looks_secret,
)

# A bounded form read, never the text of a long document. Omit a large
# observation as a whole rather than silently cutting a price or a row.
MAX_ITEMS = 256
# Dense tables expose a separate caption for every cell. The character
# budget still bounds text even if a form has many short columns.
MAX_LABELS = 96
MAX_CHARS = 1600


@dataclass(frozen=True)
class RowKey:
    """Evidence of other records observed together, before a submission."""

    family: bytes
    fingerprint: Optional[bytes]
    alternatives: FrozenSet[bytes]

    @classmethod
    def from_window_rows(cls, selected, rows):
        """Pair a full OCR record with the other complete records on this screen."""

        def digest(row):
            return _digest(tuple(cell.text.casefold() for cell in row))

        caption = selected[-1].text.casefold()
        siblings = frozenset(
            digest(other)
            for other in rows
            if len(other) == len(selected)
            and other[-1].text.casefold() == caption
            and other[0].text.casefold() != selected[0].text.casefold()
        )
        return cls(_digest(("visual row", caption)), digest(selected), siblings)

    def distinct_from(self, later):
        return (
            later is not None
            and self.fingerprint is not None
            and later.family == self.family
            and later.fingerprint in self.alternatives
        )


@dataclass
class Labels:
    lines: List[str] = field(default_factory=list)
    beside: Dict[str, Tuple[str, ...]] = field(default_factory=dict)
    # Private to this worker. Never put a window handle on the wire.
    window: Optional[Tuple[int, int, str]] = None
    identities: Dict[str, Tuple] = field(
        default_factory=dict, compare=False, repr=False
    )
    has_table: bool = False
    row_keys: Dict[str, RowKey] = field(default_factory=dict, repr=False, compare=False)
    inputs: Optional[bytes] = field(default=None, repr=False, compare=False)
    preview: Optional[bytes] = field(default=None, repr=False, compare=False)
    switches: Tuple[Tuple[str, str], ...] = field(default=(), repr=False, compare=False)
    has_document: bool = False


def _inside(rect, frame):
    x, y, width, height = frame
    left, top, right, bottom = rect
    return x <= left < right <= x + width and y <= top < bottom <= y + height


def _button_caption(button, label, value):
    # WPF often exposes the very same label twice, once as a button
    # name and again as a child TextBlock. Keep separate adjacent text.
    x, y, right, bottom = button.rect
    return _inside(label.rect, (x, y, right - x, bottom - y)) and (
        value == " ".join(button.name.split())
    )


def _aligned(button, label):
    a, b, c, d = button.rect
    x, y, u, v = label.rect
    # The text must lie outside the control, on the same baseline. Never
    # assign a large paragraph spanning several rows to one of them.
    return (
        (c <= x or u <= a)
        and v - y <= 2 * (d - b)
        and 2 * abs((b + d) - (y + v)) <= min(d - b, v - y)
    )


def button_key(item: Identity):
    return item.control_type, item.name, item.automation_id, item.runtime_id


def _digest(values):
    return hashlib.sha256(repr(values).encode("utf8", "surrogatepass")).digest()


def _row_keys(groups, refs):
    """A different record must match a complete, previously seen sibling."""
    by_action = defaultdict(dict)
    for key, captions in groups.items():
        # Group identical buttons and numbered actions like "Open T37".
        # Keep the full name in the fingerprint. A price or status can
        # change to a sibling's previous value without changing records.
        name = " ".join(key[1].casefold().split())
        family = _digest(re.sub(r"\d+", "#", name))
        values = tuple(value.casefold() for _, value in sorted(captions))
        by_action[family][key] = _digest((name, values))

    result = {}
    for family, rows in by_action.items():
        counts = Counter(rows.values())
        unique = frozenset(k for k, count in counts.items() if count == 1)
        for key, fingerprint in rows.items():
            if key in refs:
                result[refs[key]] = RowKey(
                    family,
                    fingerprint if fingerprint in unique else None,
                    unique - {fingerprint},
                )
    return result


def arrange(elements, frame, listed: Dict[str, Identity]) -> Labels:
    """Associate unambiguous rows. Window coordinates never leave the worker."""
    if len(elements) > MAX_ITEMS:
        return Labels()
    texts = []
    buttons = []
    inputs = []
    switches = []
    has_table = False
    documents = 0
    total = 0
    for item, state, _ in elements:
        if state.get("offscreen") is not False:
            continue
        if item.is_password or looks_secret(item.name, item.automation_id):
            # A caption may describe a secret in a *different* text element.
            return Labels()
        if not _inside(item.rect, frame):
            continue
        # These values come from a private, unfiltered UIA walk, before
        # shortening values or assigning aliases for the model. Never hash
        # the window title, transient status or runtime ID as an input.
        if "toggle" in state:
            inputs.append((item.control_type, "toggle", state["toggle"]))
            if item.control_type == CHECKBOX:
                switches.append(
                    (" ".join(item.name.split()), TOGGLE_STATES.get(state["toggle"]))
                )
        if not item.read_only:
            for prop in ("value", "range", "selected"):
                if prop in state:
                    inputs.append((item.control_type, prop, state[prop]))
        if item.control_type == TABLE:
            has_table = True
        elif item.control_type == DOCUMENT:
            documents += 1
        elif item.control_type == BUTTON:
            buttons.append(item)
        elif item.control_type == TEXT and item.name and not item.patterns:
            value = " ".join(item.name.split())
            if not value:
                continue
            total += len(value)
            if len(value) > 240 or total > MAX_CHARS or len(texts) == MAX_LABELS:
                return Labels()
            texts.append((item, value))
    keys = Counter(button_key(item) for item in buttons)
    refs = {button_key(item): ref for ref, item in listed.items() if item.runtime_id}
    groups = defaultdict(list)
    result = Labels(has_table=has_table, has_document=documents == 1 and not has_table)
    result.identities = {ref: key for key, ref in refs.items() if keys[key] == 1}

    if inputs:
        result.inputs = _digest(inputs)
        result.switches = tuple(switches)
    # Captions help detect a record change during pointer travel. They
    # deliberately do not make a later resend into a different draft.
    if result.identities:
        result.preview = _digest((inputs, [value for _, value in texts]))
    for caption, value in sorted(texts, key=lambda t: (t[0].rect[1], t[0].rect[0])):
        if any(_button_caption(button, caption, value) for button in buttons):
            continue
        matches = [button for button in buttons if _aligned(button, caption)]
        if len(matches) != 1:
            result.lines.append(value)
            continue
        key = button_key(matches[0])
        if keys[key] == 1 and matches[0].runtime_id:
            groups[key].append((caption.rect[0], value))
    # Never include captions on unlisted rows in the page or action log.
    result.row_keys = _row_keys(groups, refs)
    result.beside = {
        refs[k]: tuple(v for _, v in sorted(cells))
        for k, cells in groups.items()
        if k in refs
    }
    return result
