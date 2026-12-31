# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
A token pasted into chat while an added skill's setup waits for one.

:func:`take` runs before a message is stored, logged or sent to a model. It hands
the token to that skill's setup and returns the message with a marker in its place.
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from gaia.credential_shapes import TOKEN_SHAPES
from gaia.skills.errors import SkillError
from gaia.skills.lock import (
    ACCESS_OFF,
    STEP_DONE,
    STEP_SKIPPED,
    STEP_TOKEN,
    SkillLock,
)

_SHAPES = tuple(re.compile(p, re.IGNORECASE) for p in TOKEN_SHAPES) + (
    re.compile(r"(?<![\w-])eyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"),  # JWT
    re.compile(r"(?<![\w-])ATATT3[\w=-]{20,}"),  # Atlassian
)
#: What a token is called, also at the end of a name: ACME_TOKEN, apiKey.
_CALLED = (
    r"(?:(?<![A-Za-z0-9])(?:token|api[ _-]?key|access[ _-]?key|key|secret|credential"
    r"|password|passcode|pat|bearer)|(?-i:(?<=[a-z0-9])(?:Token|Key|Secret|Password)))"
    r"(?![A-Za-z0-9])"
)
_MENTION = re.compile(_CALLED, re.IGNORECASE)
_MARKS = "[\"'`*_\u201c\u201d\u2018\u2019]{0,3}"
#: In front of a value, which may itself begin with `_`.
_OPENS = "[\"'`*\u201c\u201d\u2018\u2019]{0,3}"
#: "my token is X", "ACME_TOKEN=X", "**api key**: X", "Bearer X".
_NAMED = re.compile(
    r"(?P<name>"
    + _CALLED
    + r")"
    + _MARKS
    + r"\s{0,3}(?P<says>(?:is|was)\b|[-=]>|[:=])?"
    + _OPENS
    + r"\s{0,3}"
    + _OPENS
    + r"(?P<value>[!#-&*+\-./0-9:=?@A-Z\\^_a-z|~]{12,})",
    re.IGNORECASE,
)
_WORD = re.compile(r"[!#-&*+\-./0-9:=?@A-Z\\^_a-z|~]+")
#: The label of `ACME_TOKEN=X` and `token:X`, not the scheme of a link.
_LABEL = re.compile(
    r"\W{0,8}(?:[A-Za-z_][\w-]*[:=]|[\w.+-]+@[\w-]+(?:\.[\w-]+)+:)(?=[^=/])"
)
#: "here it is X", "here you go: X".
_LEADS_IN = re.compile(
    r"\b(?:here(?:'s| is| it is| you go| you are)?(?: it)?|(?:this|it)(?: is|'s)(?: it)?)"
    r"\W*$",
    re.IGNORECASE,
)
_EMAIL_FIRST = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+:(?=[^/])")
#: https://jane:X@git.acme.example/repo.git
_IN_LINK = re.compile(r"://[^/\s@]{12,}@")
_SHORTCUT = re.compile(r"(?:ctrl|alt|shift|cmd|command|win|super|meta|fn)\+", re.I)
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_DATE = re.compile(r"\d{4}-\d\d(?:-\d\d)?(?:[T_ -]?\d\d[:.-]?\d\d.*)?")
#: A long hex value here is a revision or a checksum.
_REVISION = re.compile(
    r"\b(?:commit|sha-?\d*|hash|checksum|digest|md5|revision|rev)\b", re.IGNORECASE
)
_PIECE = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")

#: Hashes of the tokens this process handed over: a resend must not carry one.
_taken: Dict[bytes, str] = {}


class PastedTokenError(SkillError):
    """A message holds a token GAIA couldn't hand over, so it was not sent."""


@dataclass(frozen=True)
class Taken:
    """A message whose token went to *skill*'s setup."""

    text: str
    skill: str


def waiting(skills_root: Path) -> List[Tuple[str, str]]:
    """``(skill, step id)`` of every token step still open on a skill that is on."""
    root = Path(skills_root)
    return [
        (entry.name, step.id)
        for entry in SkillLock.load(root).entries.values()
        if entry.access != ACCESS_OFF and (root / entry.name).is_dir()
        for step in entry.setup
        if step.kind == STEP_TOKEN and step.state not in (STEP_DONE, STEP_SKIPPED)
    ]


def _mixed(word: str) -> bool:
    """Letters with digits, or a long jumble of upper and lower case."""
    if any(c.isdigit() for c in word):
        return any(c.isalpha() for c in word)
    return len(word) >= 24 and _cased(word) and _wordy(word) < 0.65


def _is_place(word: str) -> bool:
    """A link, a path, an address, a file name or a date rather than a token."""
    return (
        "://" in word
        or word.startswith(("/", "./", "../", "~", "www."))
        or bool(re.match(r"[A-Za-z]:[\\/]", word))
        or bool(re.fullmatch(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", word))
        or bool(re.search(r"\.[A-Za-z][A-Za-z0-9]{0,4}$", word))
        or bool(_DATE.fullmatch(word))
        or bool(_SHORTCUT.match(word))
        or bool(re.search(r"-(?:GGUF|FLM)\b", word))  # a model's name
    )


def _wordy(word: str) -> float:
    """How much of *word* is whole words, as in a model, a function or a slug."""
    pieces = _PIECE.findall(word)
    words = [p for p in pieces if len(p) >= 4 and re.search("[aeiouy]", p.lower())]
    return sum(map(len, words)) / max(1, sum(map(len, pieces)))


def _random(word: str) -> Optional[bool]:
    """Whether *word* is a value no one would type by hand; None when unclear."""
    if re.fullmatch(r"(?:[0-9a-f]{24,}|[0-9A-F]{24,})", word):
        return True
    if len(word) < 20 or _UUID.fullmatch(word):
        return False
    # acme_live_9f8e7d6c5b4a3210ffee: words in front, the secret after them.
    if any(
        len(p) >= 16 and _mixed(p) and _wordy(p) < 0.45
        for p in re.split(r"[^A-Za-z0-9]", word)
    ):
        return True
    wordy = _wordy(word)
    if wordy >= 0.65:
        # fake044notreal6example4made: made of syllables, but no one names things so.
        odd = len(re.findall(r"\d+", word)) > 2 or word == word.lower()
        return None if word.isalnum() and odd else False
    if not (_cased(word) or word.isalnum()):
        return False
    return True if wordy < 0.45 else None


def _cased(word: str) -> bool:
    return any(c.isupper() for c in word) and any(c.islower() for c in word)


def _named_value(name: str, says: str, value: str) -> Optional[bool]:
    """Whether *value*, right after *name*, is that token; None when unclear."""
    wordy = _wordy(value)
    random = _random(value)
    if random or _UUID.fullmatch(value) or (value.isalnum() and wordy < 0.65):
        return True
    if not says or random is None:
        return None
    if wordy < 0.5:
        return None if name == "key" else True
    # "the secret is base64-encoded", "token = tokenizer.encode_v2"
    asks = name == "key" or says in ("is", "was") or "." in value
    return False if asks else None


def _label_ends(word: str) -> int:
    """How much of *word* is a label or an email in front of the value."""
    label = _LABEL.match(word)
    if label is None:
        return 0
    name = label.group()
    if "@" not in name and any(map(str.isdigit, name)) and _wordy(name) < 0.65:
        return 0  # part of the value: a token can have a `=` or a `:` of its own
    return label.end()


def _trimmed(text: str, m: "re.Match[str]") -> Tuple[int, int]:
    """Where the value of the word *m* is, less its label, marks and punctuation."""
    start = m.start() + _label_ends(m.group())
    word = text[start : m.end()].rstrip(".:!?")
    for mark in ("***", "**", "*", "__", "_"):
        if len(word) > 2 * len(mark) and word.startswith(mark) and word.endswith(mark):
            return start + len(mark), start + len(word) - len(mark)
    return start, start + len(word)


def _find(text: str) -> Tuple[List[Tuple[int, int]], bool]:
    """Where *text* holds a token, and whether something in it might be one."""
    words = list(_WORD.finditer(text))
    found: List[Tuple[int, int]] = []
    unsure = bool(_IN_LINK.search(text))
    starts = [m.start() for m in words]
    ends: Dict[int, int] = {}  # where each word looked at ends, less its punctuation
    for shape in _SHAPES:
        for m in shape.finditer(text):
            start, end = m.span()
            # A newer format can go on past what its shape knows.
            at = bisect_right(starts, start) - 1
            if at >= 0 and start < words[at].end():
                if at not in ends:
                    link = "://" in words[at].group()
                    ends[at] = 0 if link else _trimmed(text, words[at])[1]
                end = max(end, ends[at])
            found.append((start, end))
    for m in _NAMED.finditer(text):
        start, end = m.span("value")
        value = m["value"]
        if "://" in text[:start].rsplit(None, 1)[-1]:
            value = re.split(r"[&#]", value)[0]  # one of a link's parameters
        email = _EMAIL_FIRST.match(value)
        start += email.end() if email else 0
        value = value[email.end() if email else 0 :].rstrip(".:?*")
        if value.rstrip("!").isalnum():
            value = value.rstrip("!")
        end = start + len(value)
        if not _mixed(value) or _is_place(value):
            continue
        sure = _named_value(m["name"].lower(), (m["says"] or "").lower(), value)
        if sure:
            found.append((start, end))
        unsure = unsure or sure is None
    mentioned = bool(_MENTION.search(text))
    revision = bool(_REVISION.search(text))
    for m in words:
        start, end = _trimmed(text, m)
        word = text[start:end]
        if not _mixed(word) or _is_place(word):
            continue
        alone = len(words) == 1 and len(word) >= 16
        before = text[max(0, start - 40) : start]
        said = bool(_LEADS_IN.search(before))
        named = bool(_MENTION.search(before)) and not revision
        random = _random(word)
        uuid = bool(_UUID.fullmatch(word))
        if (random and (alone or said or named)) or (uuid and named):
            found.append((start, end))
        elif random:
            unsure = unsure or mentioned or not revision
        elif random is None or alone or (uuid and (said or mentioned)):
            unsure = True
    found.sort()
    spans: List[Tuple[int, int]] = []
    for start, end in found:
        if spans and start < spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
    return spans, unsure and not spans


def token_spans(text: str) -> List[Tuple[int, int]]:
    """Where *text* holds what reads as a token, while a setup step waits for one."""
    return _find(text)[0]


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _without(text: str, spans: List[Tuple[int, int]], name: str) -> str:
    for start, end in reversed(spans):
        text = f"{text[:start]}[token removed: given to {name}'s setup]{text[end:]}"
    return text


def _known(text: str) -> List[Tuple[int, int]]:
    """Where *text* holds a token that was handed over before."""
    if not _taken:
        return []
    spans = {*token_spans(text), *(_trimmed(text, m) for m in _WORD.finditer(text))}
    out: List[Tuple[int, int]] = []
    for a, b in sorted(s for s in spans if _hash(text[slice(*s)]) in _taken):
        if not out or a >= out[-1][1]:
            out.append((a, b))
    return out


def may_hold_token(text: str) -> bool:
    """Whether *text* is worth asking :func:`take` about; reads no files."""
    spans, unsure = _find(text)
    return bool(spans or unsure or _known(text))


def holds_token(skills_root: Path, text: str) -> bool:
    """Whether :func:`take` would change or refuse *text*."""
    return may_hold_token(text) and bool(_known(text) or waiting(skills_root))


def take(
    skills_root: Path, text: str, save: Callable[[str, str, str], object]
) -> Optional[Taken]:
    """Hand a token in *text* to the setup waiting for it; None when there is none.

    *save* is called with the skill, its step and the token, and raises when setup
    can't take it. A token taken before is removed again even when nothing waits.

    Raises:
        PastedTokenError: *text* may hold a token but it isn't clear whose it is.
    """
    known = _known(text)
    spans, unsure = _find(text)
    steps = waiting(skills_root) if known or spans or unsure else []
    if not steps:
        if not known:
            return None
        names = [_taken[_hash(text[a:b])] for a, b in known]
        for span, name in zip(reversed(known), reversed(names)):
            text = _without(text, [span], name)
        return Taken(text, names[0])
    spans = spans or known
    tokens = {text[a:b] for a, b in spans}
    owners = {_taken.get(_hash(token)) for token in tokens} - {None}
    # Another skill's token, sent again or meant for this one too: the user knows.
    unsure = unsure or not owners <= {name for name, _ in steps}
    if unsure or len(steps) > 1 or len(tokens) > 1:
        names = ", ".join(sorted({name for name, _ in steps}))
        raise PastedTokenError(
            "This message was not sent because it looks like it holds a token, and "
            "GAIA can't tell "
            + ("whether it is one" if unsure and not owners else "where it belongs")
            + f". Setup is waiting for one for {names}. Enter it in the skill's "
            "setup, or skip that step to send the message as it is."
        )
    name, step = steps[0]
    token = tokens.pop()
    save(name, step, token)
    _taken[_hash(token)] = name
    return Taken(_without(text, spans, name), name)


__all__ = [
    "PastedTokenError",
    "Taken",
    "holds_token",
    "may_hold_token",
    "take",
    "token_spans",
    "waiting",
]
