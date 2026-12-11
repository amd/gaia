#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Fail when the C++ code grows its own copy of a shared helper or setting read.

gaia_core and gaiacpp once carried ~60 private lowercase, trim, split and join
helpers under a dozen names, each a chance to drift (one trimmed form feeds,
another didn't), and read GAIA's environment variables by name in a dozen files.
They now share `cpp/src/text_util.h` and `cpp/src/settings.cpp`. This check keeps
it that way by flagging, in `cpp/src`, `cpp/include` and `cpp/agents/gaiacpp`:

- a function or lambda defined under one of the helper names below;
- a whole-string lowercase written out by hand (`std::transform` over a whole
  string with `tolower`, or a `for` loop that lowers every character);
- a read of a variable in `settings.cpp`'s table by its literal name
  (`getEnvVar("GAIA_MODEL_ID")`, `paths::envValue("GAIACPP_CONFIG")`), outside
  `settings.cpp`. A variable that is not in the table is left alone.

Lowering one character (`std::tolower(c)` inside a tokenizer) is fine.

Blocking in `util/lint.py` (`--cpp-helpers`, and part of `--all`). Run directly
with `python util/check_cpp_helpers.py`.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ("cpp/src", "cpp/include", "cpp/agents/gaiacpp")
HELPERS_HOME = "cpp/src/text_util.h"
SETTINGS_HOME = "cpp/src/settings.cpp"

# Files that keep their own copies, each with the reason.
ALLOWLIST = {
    # PR #10059 rewrites this file's error handling; it moves over after that lands.
    "cpp/src/lemonade_client.cpp",
}
# Public headers can't include the internal settings.h, so they may read by name.
SETTINGS_EXEMPT_PREFIXES = ("cpp/include/",)

HELPER_NAMES = (
    "toLower",
    "lowerAscii",
    "lowered",
    "asciiLower",
    "lower",
    "loweredCode",
    "trim",
    "trimmed",
    "trimCopy",
    "trimmedCopy",
    "trimAscii",
    "trimSpace",
    "trimAllSpace",
    "strip",
    "stripWhitespace",
    "join",
    "joinStrings",
    "joinLines",
    "splitLines",
    "splitNonEmpty",
    "startsWith",
    "endsWith",
)
_NAMES = "|".join(HELPER_NAMES)

# `std::string trim(` at the start of a line: a namespace-scope definition or
# declaration. Qualified members (`Foo::toLower`) and calls don't match.
_FUNCTION = re.compile(
    r"^[ \t]*(?:static[ \t]+|inline[ \t]+)*"
    r"(?:std::string|std::vector<std::string>|bool|std::string_view)[ \t]+"
    rf"(?P<name>{_NAMES})[ \t]*\(",
    re.M,
)
_FORWARDER = re.compile(r"\{\s*return\s+(?:gaia::)?detail::\w+\([^;{}]*\);\s*\}")
_LAMBDA = re.compile(rf"\bauto[ \t]+(?P<name>{_NAMES})[ \t]*=[ \t]*\[", re.M)
_TRANSFORM = re.compile(
    r"std::transform\(\s*(?P<v>[\w.\[\]>-]+)\.begin\(\)\s*,\s*(?P=v)\.end\(\)\s*,"
    r"\s*(?P=v)\.begin\(\)\s*,[^;]*?\btolower\b",
    re.S,
)
_FOR_LOOP = re.compile(
    r"for\s*\(\s*(?:const\s+)?(?:auto|char|unsigned\s+char)\s*&?\s*(?P<c>\w+)\s*:\s*[\w.\[\]>-]+\s*\)"
    r"\s*\w+\s*(?:=|\+=|\.push_back\()[^;]*?\btolower\(\s*(?:static_cast<unsigned char>\(\s*)?(?P=c)\b",
)
_TABLE_ROW = re.compile(r'\{\s*Setting::\w+\s*,\s*"(?P<name>[A-Z][A-Z0-9_]*)"')
_ENV_READ = re.compile(
    r'\b(?:getEnvVar|readEnvVar|getenv|_wgetenv|readEnv|envValue|isSet)\(\s*L?"(?P<name>[A-Z][A-Z0-9_]*)"'
)

HELPERS_FIX = (
    "Use gaia::detail:: from cpp/src/text_util.h (lowerAscii, trim, trimAllSpace, "
    "splitLines, splitNonEmpty, join, startsWith, endsWith), or add the helper there."
)
SETTINGS_FIX = (
    "Read it with gaia::setting(gaia::Setting::...) or an EnvSettings snapshot "
    "from cpp/src/settings.h."
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    what: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.what}"


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _is_copy(text: str, after_name: int) -> bool:
    """False for a declaration, or a body that only forwards to text_util.h."""
    brace, semi = text.find("{", after_name), text.find(";", after_name)
    if brace == -1 or (semi != -1 and semi < brace):
        return False
    return not _FORWARDER.match(text, brace)


def setting_names(settings_cpp: str) -> set[str]:
    """The variable names in settings.cpp's table."""
    names = {m["name"] for m in _TABLE_ROW.finditer(settings_cpp)}
    if not names:
        raise ValueError(
            f'No rows like {{Setting::X, "NAME", ...}} in {SETTINGS_HOME}; '
            "update _TABLE_ROW in util/check_cpp_helpers.py to match the table."
        )
    return names


def scan_helpers(rel: str, text: str) -> list[Finding]:
    """Every local helper copy in one file's source."""
    found: list[Finding] = []
    for m in _FUNCTION.finditer(text):
        if _is_copy(text, m.end()):
            found.append(
                Finding(rel, _line_of(text, m.start()), f"local helper '{m['name']}'")
            )
    for m in _LAMBDA.finditer(text):
        found.append(
            Finding(
                rel, _line_of(text, m.start()), f"local helper lambda '{m['name']}'"
            )
        )
    for pattern in (_TRANSFORM, _FOR_LOOP):
        for m in pattern.finditer(text):
            found.append(
                Finding(rel, _line_of(text, m.start()), "whole-string tolower by hand")
            )
    return found


def scan_settings(rel: str, text: str, names: set[str]) -> list[Finding]:
    """Every read of a table variable by its literal name in one file's source."""
    return [
        Finding(rel, _line_of(text, m.start()), f"reads {m['name']} by name")
        for m in _ENV_READ.finditer(text)
        if m["name"] in names
    ]


def scan(root: Path = REPO_ROOT) -> tuple[list[Finding], list[Finding]]:
    names = setting_names((root / SETTINGS_HOME).read_text(encoding="utf-8"))
    helpers: list[Finding] = []
    settings: list[Finding] = []
    for d in SCAN_DIRS:
        base = root / d
        if not base.is_dir():
            raise FileNotFoundError(
                f"{base} is missing; check_cpp_helpers.py scans {', '.join(SCAN_DIRS)}. "
                "Update SCAN_DIRS in util/check_cpp_helpers.py if the C++ tree moved."
            )
        for path in sorted(base.rglob("*")):
            if path.suffix not in (".cpp", ".h", ".hpp", ".cc"):
                continue
            rel = path.relative_to(root).as_posix()
            if rel in ALLOWLIST:
                continue
            text = path.read_text(encoding="utf-8")
            if rel != HELPERS_HOME:
                helpers.extend(scan_helpers(rel, text))
            if rel != SETTINGS_HOME and not rel.startswith(SETTINGS_EXEMPT_PREFIXES):
                settings.extend(scan_settings(rel, text, names))
    key = lambda f: (f.path, f.line)  # noqa: E731
    return sorted(helpers, key=key), sorted(settings, key=key)


def run_check(root: Path = REPO_ROOT) -> int:
    helpers, settings = scan(root)
    for f in helpers + settings:
        print(f"  FAIL   {f}")
    if helpers:
        print(f"\n{len(helpers)} local helper copy(ies). {HELPERS_FIX}")
    if settings:
        print(f"\n{len(settings)} setting read(s) by name. {SETTINGS_FIX}")
    if helpers or settings:
        return 1
    print("  OK     no local helper copies or setting reads by name")
    return 0


if __name__ == "__main__":
    sys.exit(run_check())
