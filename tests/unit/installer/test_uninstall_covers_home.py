# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia uninstall --purge`` accounts for everything GAIA writes in its home.

The names come from the source: every path built from the GAIA home in Python,
C++, Go and the desktop shell, and every ``~/.gaia/<name>`` a comment or
message mentions. A new one fails here until it is purged or kept on purpose.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Iterator, Tuple

import pytest

from gaia.installer import uninstall_command as uc

ROOT = Path(__file__).resolve().parents[3]

_NAME = r"[A-Za-z0-9_.-]+"
_CONSTANT = r"[A-Z][A-Z0-9_]{3,}"
_PY_HOME = (
    r"(?:(?:_ui_)?gaia_home\(\)|GAIA_CONFIG_DIR\b|[\"']\.gaia[\"']|\bgaia_dir\b)\)*"
)
_JS_HOME = (
    r"(?:[\"']\.gaia[\"']|\b_?GAIA_(?:DIR|HOME)\b|gaiaHome\([^()]*\)|\bgaiaDir\b)"
)
_CPP_HOME = r"(?:u8path\((?:home|own|dir)\)|\"\.gaia\"|\bhome \+ sep)\)*"
_GO_HOME = r"(?:\"\.gaia\"|gaiahome\.Dir\(\)|\bgaiaHome\(\))"

#: ``(folder, file patterns, path expression)``: group 1 is a literal name,
#: group 2 a constant defined in the same file.
_SOURCES = (
    (
        "src/gaia",
        ("*.py",),
        rf"{_PY_HOME}\s*/\s*(?:f?[\"']([\w.{{}}-]+)[\"']|({_CONSTANT})\b)",
    ),
    (
        "src/gaia/apps/webui",
        ("*.cjs",),
        rf"{_JS_HOME},\s*(?:[\"'`]([\w.${{}}-]+)[\"'`]|({_CONSTANT})\b)",
    ),
    ("cpp/src", ("*.cpp", "*.h"), rf"{_CPP_HOME}\s*[/+]\s*\"({_NAME})\"()"),
    ("cpp/agents", ("*.cpp", "*.h"), rf"{_CPP_HOME}\s*[/+]\s*\"({_NAME})\"()"),
    ("tui", ("*.go",), rf"{_GO_HOME},\s*\"({_NAME})\"()"),
)
_MENTION = re.compile(rf"~/\.gaia/({_NAME})(?![\w.<-])()")
_SKIPPED_FOLDERS = {"node_modules", "dist", "tests", "__tests__", "testdata"}

#: Matches that are not entries of the GAIA home.
_NOT_IN_THE_HOME = {
    "launch.json": "in a project's own .gaia folder",
    ".write-test-1": "deleted as soon as it is written",
    ".gaia": "the home itself",
    ".claude": "Claude Code's own folder",
    "gaiacpp-no-folders": "a folder that is never made: it stands for no access",
    "git": "the git program, looked up in each folder on PATH",
}


def _constant(name: str, text: str) -> str:
    found = re.search(
        rf"^(?:export )?(?:const )?{name}\s*(?::[^=\n]+)?=\s*(?:Path\()?[\"']([^\"']+)",
        text,
        re.MULTILINE,
    )
    return found.group(1) if found else ""


def _sources() -> Iterator[Tuple[Path, str, "re.Pattern[str]"]]:
    for folder, globs, pattern in _SOURCES:
        regex = re.compile(pattern)
        for glob in globs:
            for path in sorted((ROOT / folder).rglob(glob)):
                parts = path.relative_to(ROOT).parts
                if _SKIPPED_FOLDERS.intersection(parts) or "_test." in path.name:
                    continue
                yield path, path.read_text(encoding="utf-8", errors="replace"), regex


@pytest.fixture(scope="module")
def written() -> Dict[str, str]:
    """Each first-level name GAIA uses in its home, and one place that does."""
    names: Dict[str, str] = {}
    for path, text, pattern in _sources():
        for regex in (pattern, _MENTION):
            for match in regex.finditer(text):
                name = match.group(1) or _constant(match.group(2), text)
                # f"diagnostics-{timestamp}.tgz" and `x-${pid}` as one real name.
                name = re.sub(r"\$?\{[^}]*\}", "1", name).rstrip(".")
                if not name:
                    continue
                line = text.count("\n", 0, match.start()) + 1
                names.setdefault(name, f"{path.relative_to(ROOT).as_posix()}:{line}")
    return names


def test_the_scan_finds_names_from_every_language(written):
    for name in (
        "history_summaries",  # Python
        "agent-ui-token",  # a Python constant
        "schedules.toml",  # only ever written as ~/.gaia/schedules.toml
        "tray-config.json",  # the desktop shell
        "security",  # C++
        "paste",  # Go
    ):
        assert name in written, f"the scan no longer sees {name}"


def test_purge_removes_or_keeps_on_purpose_everything_gaia_writes(
    tmp_path, monkeypatch, written
):
    for var in (
        "GAIA_HOME",
        "GAIA_CONFIG_DIR",
        "GAIA_CONFIG_FILE",
        "GAIA_DAEMON_HOME",
        "HF_HUB_CACHE",
        "HF_HOME",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    gaia = tmp_path / ".gaia"
    gaia.mkdir()
    names = {n: at for n, at in written.items() if n not in _NOT_IN_THE_HOME}
    for name in names:
        (gaia / name).write_text("{}" if name == "config.json" else "x")

    plan = uc.build_plan(
        venv=False,
        purge=True,
        purge_lemonade=False,
        purge_models=False,
        home=tmp_path,
    )
    removed = {
        path.relative_to(gaia).parts[0]
        for path in plan.unique_paths()
        if path.is_relative_to(gaia)
    }
    kept = set(getattr(uc, "_KEPT_ON_PURPOSE", ()))
    unaccounted = {
        name: at
        for name, at in names.items()
        if name not in removed and name not in kept
    }
    assert not unaccounted, (
        "GAIA writes these in its home, but `gaia uninstall --purge` neither "
        "removes them (_USER_DATA_NAMES or _purge_paths) nor keeps them on "
        f"purpose (_KEPT_ON_PURPOSE): {unaccounted}"
    )
    assert not removed & kept
