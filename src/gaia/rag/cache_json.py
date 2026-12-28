# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Write and read a document's cache as JSON without freezing the server.

``json.dumps`` and ``json.loads`` hold the interpreter lock for the whole
call, so on a large document every other request waits, whichever thread they
run on. These do the same work in short calls.
"""

import codecs
import json
import re
from typing import Any, Dict, Iterator, Tuple

#: Characters handled in one call: well under a millisecond's work.
_SLICE_CHARS = 64 * 1024
_SLICE_ITEMS = 32

_DECODE = json.JSONDecoder().raw_decode
_SPACE = re.compile(r"[ \t\n\r]*")
#: Part of a string's body, never cut inside an escape or a surrogate pair.
_STRING_RUN = re.compile(
    r'(?:[^"\\\x00-\x1f]{1,256}'
    r"|\\u[dD][89abAB][0-9a-fA-F]{2}\\u[dD][c-fC-F][0-9a-fA-F]{2}"
    r"|\\u[0-9a-fA-F]{4}"
    r'|\\["\\/bfnrt]){1,256}'
)


def dump_pieces(data: Dict[str, Any]) -> Iterator[bytes]:
    """Encode a string-keyed cache object like ``json.dumps`` with UTF-8 text.

    Raises:
        TypeError: If a top-level cache key is not a string.
    """

    def encode(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False)

    if not data:
        yield b"{"
    opening = "{"
    for key, value in data.items():
        if not isinstance(key, str):
            raise TypeError("Document cache keys must be strings")
        yield f"{opening}{encode(key)}: ".encode("utf-8")
        opening = ", "
        if isinstance(value, str):
            yield b'"'
            for start in range(0, len(value), _SLICE_CHARS):
                piece = encode(value[start : start + _SLICE_CHARS])
                yield piece[1:-1].encode("utf-8")
            yield b'"'
        elif isinstance(value, list):
            yield b"["
            for start in range(0, len(value), _SLICE_ITEMS):
                piece = encode(value[start : start + _SLICE_ITEMS])
                yield ((", " if start else "") + piece[1:-1]).encode("utf-8")
            yield b"]"
        else:
            yield encode(value).encode("utf-8")
    yield b"}"


def load(raw: bytes) -> Any:
    """``json.loads(raw)``, reading the outer object's lists and strings in pieces.

    Raises:
        json.JSONDecodeError: When *raw* is not valid JSON.
        UnicodeDecodeError: When *raw* is not UTF-8.
    """
    decoder = codecs.getincrementaldecoder("utf-8")()
    view = memoryview(raw)
    parts = [
        decoder.decode(view[start : start + _SLICE_CHARS])
        for start in range(0, len(raw), _SLICE_CHARS)
    ]
    parts.append(decoder.decode(b"", final=True))
    text = "".join(parts)
    del parts  # Release the decoded slices before building the document.

    at = _skip(text, 0)
    if text[at : at + 1] != "{":
        return json.loads(text)
    result: Dict[str, Any] = {}
    at = _skip(text, at + 1)
    more = text[at : at + 1] != "}"
    while more:
        key, at = _DECODE(text, at)
        if not isinstance(key, str):
            raise json.JSONDecodeError("Expecting a property name", text, at)
        at = _expect(text, _skip(text, at), ":")
        result[key], at = _value(text, at)
        more = text[at : at + 1] == ","
        if more:
            at = _skip(text, at + 1)
    at = _expect(text, at, "}")
    if at != len(text):
        raise json.JSONDecodeError("Extra data", text, at)
    return result


def _skip(text: str, at: int) -> int:
    return _SPACE.match(text, at).end()


def _expect(text: str, at: int, mark: str) -> int:
    if text[at : at + 1] != mark:
        raise json.JSONDecodeError(f"Expecting {mark!r}", text, at)
    return _skip(text, at + 1)


def _value(text: str, at: int) -> Tuple[Any, int]:
    """The value starting at *at*, and where the next token starts."""
    first = text[at : at + 1]
    if first == '"':
        pieces = []
        at += 1
        while run := _STRING_RUN.match(text, at):
            pieces.append(json.loads(f'"{run[0]}"'))
            at = run.end()
        return "".join(pieces), _expect(text, at, '"')
    if first == "[":
        items = []
        at = _skip(text, at + 1)
        more = text[at : at + 1] != "]"
        while more:
            item, at = _DECODE(text, at)
            items.append(item)
            at = _skip(text, at)
            more = text[at : at + 1] == ","
            if more:
                at = _skip(text, at + 1)
        return items, _expect(text, at, "]")
    value, at = _DECODE(text, at)
    return value, _skip(text, at)
