# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Print a GGUF file's tokenizer.chat_template.

usage: gguf_template.py FILE.gguf > template.jinja
"""

import struct
import sys

STRING, ARRAY = 8, 9
SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


def _read(f, fmt):
    return struct.unpack("<" + fmt, f.read(struct.calcsize(fmt)))[0]


def _read_str(f):
    return f.read(_read(f, "Q")).decode("utf-8")


def _skip(f, t):
    if t == STRING:
        f.seek(_read(f, "Q"), 1)
    elif t == ARRAY:
        et, n = _read(f, "I"), _read(f, "Q")
        if et in SIZES:
            f.seek(SIZES[et] * n, 1)
        else:
            for _ in range(n):
                _skip(f, et)
    else:
        f.seek(SIZES[t], 1)


def chat_template(f):
    """The chat template from an open GGUF (binary) file; ValueError if it has none."""
    if f.read(4) != b"GGUF":
        raise ValueError("not a GGUF file")
    _read(f, "I")  # version
    _read(f, "Q")  # tensor count
    for _ in range(_read(f, "Q")):
        key, t = _read_str(f), _read(f, "I")
        if key == "tokenizer.chat_template" and t == STRING:
            return _read_str(f)
        _skip(f, t)
    raise ValueError("no tokenizer.chat_template in this GGUF")


def main():
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    with open(sys.argv[1], "rb") as f:
        try:
            sys.stdout.write(chat_template(f))
        except ValueError as e:
            raise SystemExit(f"{sys.argv[1]}: {e}") from e


if __name__ == "__main__":
    main()
