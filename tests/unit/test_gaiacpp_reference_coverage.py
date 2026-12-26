# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiacpp's reference page names every flag and settings key the program reads."""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN = REPO_ROOT / "cpp" / "agents" / "gaiacpp" / "main.cpp"
TYPES = REPO_ROOT / "cpp" / "src" / "types.cpp"
PAGE = REPO_ROOT / "docs" / "cpp" / "gaiacpp-reference.mdx"


def _section(path: Path, start: str, end: str) -> str:
    text = path.read_text(encoding="utf-8")
    assert start in text, f"{path.name} no longer holds {start!r}: update this test"
    return text.split(start, 1)[1].split(end, 1)[0]


def _code_spans() -> str:
    return "\n".join(re.findall(r"`([^`\n]+)`", PAGE.read_text(encoding="utf-8")))


def _missing(names: set) -> list:
    spans = _code_spans()
    return sorted(
        n for n in names if not re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", spans)
    )


def test_every_flag_is_on_the_page():
    flags = set(
        re.findall(r'a == "(-[^"]+)"', _section(MAIN, "Cli parseArgs(", "\n}\n"))
    )
    assert len(flags) > 50, "parseArgs no longer compares flags this way"
    assert not _missing(flags), "document these flags in docs/cpp/gaiacpp-reference.mdx"


def test_every_settings_key_is_on_the_page():
    known = re.search(
        r"known = \{(.*?)\};", _section(MAIN, "warnUnknownSettings(", "\n}\n"), re.S
    )
    assert known, "warnUnknownSettings no longer lists its keys this way"
    extra = set(re.findall(r'"(\w+)"', known.group(1)))
    config = set(
        re.findall(
            r'\{"(\w+)",', _section(TYPES, "json AgentConfig::toJson() const", "\n}\n")
        )
    )
    assert extra and len(config) > 20
    assert not _missing(
        extra | config
    ), "document these settings in docs/cpp/gaiacpp-reference.mdx"
