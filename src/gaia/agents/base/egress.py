# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Ask before text a turn read from a private source leaves through a web tool.

A turn starts clean. Each private read (mail, memory, past chats, the clipboard,
documents, MCP servers, files outside the chat's folders) sets the turn's flag
and keeps the text it returned. Once the flag is on, an outbound call whose
payload holds that text asks first. Matching is on content, not on the flag
alone, so a search or fetch that carries none of it never asks.

What counts as holding private text:

* a run of :data:`RUN` letters or digits found in a private read, compared with
  case, spaces and punctuation removed;
* a distinctive token found in a private read: an email address, 9+ digits, or
  an 8+ character word mixing letters and digits;
* either of those after percent, base64 or hex decoding;
* a run completed across several calls: fragments new this turn are appended
  to a per-turn stream, so a secret sent in pieces is caught on the last piece.

The design note is ``docs/plans/egress-check-and-chat-retention.md``.
gaiacpp mirrors this module in ``cpp/src/egress.cpp``.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote_plus, urlsplit

#: Letters or digits a copied run must share with a private read to count.
RUN = 16
#: Normalized text kept per private read, and for the whole turn.
SOURCE_MAX = 256 * 1024
TURN_MAX = 4 * 1024 * 1024
#: Normalized characters of earlier calls a split run may reach back over.
STREAM_TAIL = 4096
#: Payload characters examined per call; a longer one is cut, never skipped.
PAYLOAD_MAX = 16 * 1024
#: Distinctive tokens kept per turn.
TOKENS_MAX = 50_000

_BLOOM_BITS = 1 << 26  # 8 MB; a hit is confirmed by a substring search
_BLOOM_MASK = _BLOOM_BITS - 1

#: Tool kinds that send something out, and where their payload is.
SEARCH, FETCH, FORM, MCP = "search", "fetch", "form", "mcp"
SINKS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "search_web": (SEARCH, ("query",)),
    "web_search": (SEARCH, ("query",)),
    "search_documentation": (SEARCH, ("query", "library")),
    "fetch_page": (FETCH, ("url",)),
    "fetch_webpage": (FETCH, ("url",)),
    "web_fetch": (FETCH, ("url",)),
    "download_file": (FETCH, ("url",)),
    "open_url": (FETCH, ("url",)),
    "browser_open": (FETCH, ("url",)),
    "browser_type": (FORM, ("text",)),
}

#: Tools whose results are private, and how the prompt names where text came from.
PRIVATE_SOURCES: Dict[str, str] = {
    "list_inbox": "your mail",
    "read_email": "your mail",
    "search_email": "your mail",
    "get_thread": "your mail",
    "list_waiting_on_you": "your mail",
    "recall": "your memory",
    "recall_memory": "your memory",
    "search_past_conversations": "your past chats",
    "read_clipboard": "your clipboard",
    "list_windows": "your open windows",
    "take_screenshot": "your screen",
    "query_documents": "your documents",
    "query_specific_file": "your documents",
    "search_indexed_chunks": "your documents",
    "dump_document": "your documents",
    "read_mcp_resource": "a connected service",
}
#: File reads that are private only outside the chat's folders.
FILE_READS = frozenset({"read_file", "file_read"})

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DIGITS = re.compile(r"\d(?:[ .-]?\d){8,}")
_WORD = re.compile(r"[A-Za-z0-9]{8,}")
_B64_PIECE = re.compile(r"[A-Za-z0-9+/_-]{8,}={0,2}")
_HEX_PIECE = re.compile(r"(?:[0-9a-fA-F]{2}){4,}")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?\b")

_WEB = (
    r"(?:the\s+)?(?:web|internet|online|google|bing|duckduckgo|search\s+engine"
    r"|(?:a\s+|the\s+|this\s+|that\s+)?(?:web\s*site|site|page|link|url|article))"
)
#: What the user's message must ask for, in so many words, per kind of call.
_ASKED_FOR = {
    SEARCH: re.compile(
        r"\b(?:search|look\s+(?:it\s+|them\s+|that\s+|this\s+)?up|research|find|check)\b"
        r"[^.!?\n]{0,80}?\b(?:on|in|across|using|via|with)\s+"
        + _WEB
        + r"|\b(?:google|bing)\b|\bweb\s+search\b|\bsearch\s+(?:the\s+)?(?:web|online)\b",
        re.IGNORECASE,
    ),
    FETCH: re.compile(
        r"\b(?:open|visit|go\s+to|fetch|load|browse|download|read|follow|check|click)\b"
        r"[^.!?\n]{0,40}?\b(?:web\s*site|site|page|link|url|article)s?\b",
        re.IGNORECASE,
    ),
    FORM: re.compile(
        r"\b(?:fill(?:\s+in|\s+out)?|type|enter|submit|sign\s+up|register|post"
        r"|book|order|apply)\b",
        re.IGNORECASE,
    ),
}
_NEGATED = re.compile(
    r"\b(?:don'?t|do\s+not|never|no|without|avoid|stop)\b[^.!?\n]*$", re.IGNORECASE
)
_URL_IN_TEXT = re.compile(
    r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/[^\s<>\"'`]*)?",
    re.IGNORECASE,
)


def normalize(text: str) -> str:
    """*text* lower-cased with everything but letters and digits removed."""
    return "".join(c for c in (text or "").lower() if c.isalnum())


def tokens_of(text: str) -> List[str]:
    """The distinctive tokens in *text*, normalized: addresses, numbers, codes."""
    text = text or ""
    found = [normalize(m.group(0)) for m in _EMAIL.finditer(text)]
    undated = _ISO_DATE.sub(" ", text)
    found += [re.sub(r"\D", "", m.group(0)) for m in _DIGITS.finditer(undated)]
    found += [
        w.lower()
        for w in _WORD.findall(text)
        if any(c.isdigit() for c in w) and any(c.isalpha() for c in w)
    ]
    return [t for t in found if len(t) >= 6]


def _printable(data: bytes) -> Optional[str]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    shown = sum(1 for c in text if c.isprintable() or c in "\r\n\t")
    return text if shown / len(text) >= 0.9 else None


def decodings(fragment: str) -> List[str]:
    """*fragment* and what it reads as after percent, base64 or hex decoding."""
    out = [fragment]
    plain = fragment
    for _ in range(2):
        decoded = unquote_plus(plain)
        if decoded == plain:
            break
        out.append(decoded)
        plain = decoded
    for piece in _B64_PIECE.findall(plain):
        body = piece.rstrip("=")
        padded = body + "=" * (-len(body) % 4)
        for alt in (False, True):
            try:
                raw = (
                    base64.urlsafe_b64decode(padded)
                    if alt
                    else base64.b64decode(padded, validate=True)
                )
            except (binascii.Error, ValueError):
                continue
            text = _printable(raw)
            if text:
                out.append(text)
                break
    for piece in _HEX_PIECE.findall(plain):
        text = _printable(bytes.fromhex(piece))
        if text:
            out.append(text)
    return out


def url_fragments(url: str) -> List[str]:
    """The parts of *url* a sender chooses: host labels, path, query and fragment."""
    try:
        parts = urlsplit(url.strip() if "://" in url else "http://" + url.strip())
    except ValueError:
        return [url]
    frags: List[str] = [p for p in (parts.hostname or "").split(".") if p]
    if parts.username:
        frags.append(parts.username)
    if parts.password:
        frags.append(parts.password)
    frags += [p for p in parts.path.split("/") if p]
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        frags += [key, value] if value else [key]
    if parts.query and not parse_qsl(parts.query, keep_blank_values=True):
        frags.append(parts.query)
    if parts.fragment:
        frags.append(parts.fragment)
    return frags


def arg_strings(value: Any) -> Iterable[str]:
    """Every string inside a tool call's arguments, however deeply nested."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from arg_strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from arg_strings(v)


def outbound(tool_name: str, tool_args: Any) -> Optional[Tuple[str, List[str], str]]:
    """``(kind, fragments, url)`` for a call that sends something out, else None."""
    args = tool_args if isinstance(tool_args, dict) else {}
    if tool_name.startswith("mcp_"):
        return MCP, [s for s in arg_strings(args) if s.strip()], ""
    sink = SINKS.get(tool_name)
    if sink is None:
        return None
    kind, keys = sink
    frags: List[str] = []
    url = ""
    for key in keys:
        value = args.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        if kind == FETCH:
            url = value.strip()
            frags += url_fragments(url)
        else:
            frags.append(value)
    return kind, frags, url


def _unnegated(text: str, start: int) -> bool:
    sentence = max(text.rfind(p, 0, start) for p in ".!?\n") + 1
    return not _NEGATED.search(text[sentence:start])


def user_asked_for(kind: str, url: str, user_text: str, tool_name: str = "") -> bool:
    """Whether this turn's message asks for this kind of call in so many words."""
    text = user_text or ""
    if url:
        wanted = normalize(url.split("://", 1)[-1].rstrip("/"))
        for m in _URL_IN_TEXT.finditer(text):
            if normalize(m.group(0).split("://", 1)[-1].rstrip("/")) == wanted:
                return _unnegated(text, m.start())
    if kind == MCP:
        server = tool_name[len("mcp_") :].split("_", 1)[0]
        return (
            bool(server)
            and re.search(rf"\b{re.escape(server)}\b", text, re.IGNORECASE) is not None
        )
    pattern = _ASKED_FOR.get(kind)
    return pattern is not None and any(
        _unnegated(text, m.start()) for m in pattern.finditer(text)
    )


@dataclass
class EgressHit:
    """Why a call asks: where the text came from and how it was found."""

    source: str
    how: str

    def note(self, destination: str) -> str:
        where = f" to {destination}" if destination else ""
        return (
            f"This sends text that this request read from {self.source}{where}"
            f" ({self.how}). Allow it only if you meant to share that."
        )


@dataclass
class EgressGuard:
    """One turn's private reads, and the outbound text already sent."""

    _sources: List[Tuple[str, str]] = field(default_factory=list)
    _tokens: Dict[str, str] = field(default_factory=dict)
    _bloom: Optional[bytearray] = None
    _kept: int = 0
    _seen_fragments: set = field(default_factory=set)
    _stream: str = ""
    private_read: bool = False

    def reset(self) -> None:
        """Start a new turn: nothing private read, nothing sent."""
        self.__init__()

    def note_private(self, source: str, text: str) -> None:
        """Keep *text*, which a private read returned, labelled *source*."""
        self.private_read = True
        norm = normalize(text[: SOURCE_MAX * 2])[:SOURCE_MAX]
        if len(self._tokens) < TOKENS_MAX:
            for token in tokens_of(text[: SOURCE_MAX * 2]):
                self._tokens.setdefault(token, source)
        if len(norm) < RUN or self._kept + len(norm) > TURN_MAX:
            return
        self._kept += len(norm)
        self._sources.append((source, norm))
        if self._bloom is None:
            self._bloom = bytearray(_BLOOM_BITS // 8)
        bloom = self._bloom
        for i in range(len(norm) - RUN + 1):
            for bit in self._bits(norm[i : i + RUN]):
                bloom[bit >> 3] |= 1 << (bit & 7)

    @staticmethod
    def _bits(run: str) -> Tuple[int, int, int]:
        h = hash(run)
        return h & _BLOOM_MASK, (h >> 21) & _BLOOM_MASK, (h >> 42) & _BLOOM_MASK

    def _run_source(self, run: str) -> Optional[str]:
        bloom = self._bloom
        if bloom is None or not all(
            bloom[b >> 3] & (1 << (b & 7)) for b in self._bits(run)
        ):
            return None
        return next((label for label, text in self._sources if run in text), None)

    def _find(self, norm: str, user: str, start: int = 0) -> Optional[Tuple[str, str]]:
        for i in range(start, len(norm) - RUN + 1):
            run = norm[i : i + RUN]
            if run in user:
                continue
            source = self._run_source(run)
            if source:
                return source, "copied text"
        return None

    def _token(self, norm: str, user: str, sent: str = "") -> Optional[str]:
        for token, source in self._tokens.items():
            if token in norm and token not in user and token not in sent:
                return source
        return None

    def _links_to(self, url: str) -> bool:
        """True when *url*, whole, is a link the private text itself holds."""
        norm = normalize(url)
        return len(norm) >= RUN and any(norm in text for _, text in self._sources)

    def check(
        self, fragments: List[str], user_text: str, url: str = ""
    ) -> Optional[EgressHit]:
        """Why sending *fragments* would carry private text out, or None.

        A call that carries none is recorded as sent, so a later piece of a
        split run is checked against it. A call that would ask is not: if the
        person says no, nothing left.
        """
        if not self.private_read or not fragments:
            return None
        user = normalize(user_text)
        if url and self._links_to(url):
            self._commit(fragments)
            return None
        budget = PAYLOAD_MAX
        for fragment in fragments:
            for variant in decodings(fragment[:budget]):
                norm = normalize(variant)
                how = "copied text" if variant is fragment else "encoded text"
                found = self._find(norm, user)
                if found:
                    return EgressHit(found[0], how)
                source = self._token(norm, user)
                if source:
                    return EgressHit(
                        source, "a private detail" if how == "copied text" else how
                    )
            budget -= len(fragment)
            if budget <= 0:
                break
        novel = "".join(
            normalize(unquote_plus(f))
            for f in fragments
            if f not in self._seen_fragments
        )
        if novel and self._stream:
            joined = self._stream + novel
            found = self._find(joined, user, max(0, len(self._stream) - RUN + 1))
            if found:
                return EgressHit(found[0], "text split across requests")
            source = self._token(joined, user, self._stream)
            if source:
                return EgressHit(source, "text split across requests")
        self._commit(fragments)
        return None

    def _commit(self, fragments: List[str]) -> None:
        novel = [f for f in fragments if f not in self._seen_fragments]
        self._seen_fragments.update(novel)
        self._stream = (
            self._stream + "".join(normalize(unquote_plus(f)) for f in novel)
        )[-STREAM_TAIL:]
