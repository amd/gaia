# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Guards gaiacpp's look-alike letter table against drift from Python.

``canonical()`` in ``cpp/src/planted_instructions.cpp`` folds Cyrillic and
Greek look-alikes before the injection scan. A letter missing there lets a
planted instruction past gaiacpp that the Python scanners catch.
"""

import re
from pathlib import Path

from gaia.utils.confusables import CONFUSABLES

CPP_PATH = (
    Path(__file__).resolve().parents[2] / "cpp" / "src" / "planted_instructions.cpp"
)
TABLE_RE = re.compile(
    r"std::map<unsigned, char> confusables = \{(?P<body>.*?)\};", re.DOTALL
)
ENTRY_RE = re.compile(r"\{0x([0-9A-Fa-f]+),\s*'(.)'\}")


def _cpp_entries():
    match = TABLE_RE.search(CPP_PATH.read_text(encoding="utf-8"))
    assert match, f"no confusables table found in {CPP_PATH}"
    return [(chr(int(cp, 16)), ch) for cp, ch in ENTRY_RE.findall(match["body"])]


def test_the_cpp_table_has_no_duplicate_letters():
    letters = [letter for letter, _ in _cpp_entries()]
    assert len(letters) == len(set(letters))


def test_the_cpp_table_equals_the_python_map():
    assert dict(_cpp_entries()) == CONFUSABLES
