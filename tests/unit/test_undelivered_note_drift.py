# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Agent UI translates gaiacpp's undelivered-reminder note by its exact text."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _quoted(path: Path, pattern: str) -> str:
    match = re.search(pattern, path.read_text(encoding="utf-8"))
    assert match, f"{pattern} not found in {path}"
    return match.group(1)


def test_the_ui_matches_the_harness_note_word_for_word():
    cpp = _quoted(
        ROOT / "cpp" / "include" / "gaia" / "automation_store.h",
        r'kUndeliveredNote\s*=\s*"([^"]+)"',
    )
    ui = _quoted(
        ROOT / "src" / "gaia" / "apps" / "webui" / "src" / "components" / "riskNote.ts",
        r'const UNDELIVERED = "([^"]+)"',
    )
    assert cpp == ui
