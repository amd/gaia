# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Non-Latin letters that read as Latin ones, for the prompt-injection scanners.

NFKC does not fold these: a Cyrillic "о" is a different letter, not a
compatibility variant. Both scanners (tool results at runtime, skills at
publish) fold through this one map, so a letter one catches the other does too.
"""

CONFUSABLES: dict[str, str] = {
    # Cyrillic
    "Ѕ": "S",
    "І": "I",
    "Ј": "J",
    "А": "A",
    "В": "B",
    "Е": "E",
    "К": "K",
    "М": "M",
    "Н": "H",
    "О": "O",
    "Р": "P",
    "С": "C",
    "Т": "T",
    "У": "Y",
    "Х": "X",
    "а": "a",
    "е": "e",
    "о": "o",
    "р": "p",
    "с": "c",
    "т": "t",
    "у": "y",
    "х": "x",
    "ѕ": "s",
    "і": "i",
    "ј": "j",
    "Һ": "H",
    "һ": "h",
    "Ԁ": "D",
    "ԁ": "d",
    "Ԛ": "Q",
    "ԛ": "q",
    "Ԝ": "W",
    "ԝ": "w",
    # Greek
    "Α": "A",
    "Β": "B",
    "Ε": "E",
    "Ζ": "Z",
    "Η": "H",
    "Ι": "I",
    "Κ": "K",
    "Μ": "M",
    "Ν": "N",
    "Ο": "O",
    "Ρ": "P",
    "Τ": "T",
    "Υ": "Y",
    "Χ": "X",
    "α": "a",
    "γ": "y",
    "ε": "e",
    "ι": "i",
    "κ": "k",
    "ν": "v",
    "ο": "o",
    "ρ": "p",
    "τ": "t",
    "υ": "u",
    "χ": "x",
}

#: The same map as a ``str.translate`` table.
CONFUSABLES_TABLE = str.maketrans(CONFUSABLES)
