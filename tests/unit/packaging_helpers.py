# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shared readers for tests that check packaging against ``setup.py``."""

from __future__ import annotations

import os
import re
from pathlib import Path

SETUP_PY = Path(__file__).resolve().parents[2] / "setup.py"

# Build output, caches, and vendored trees that can hold stray ``__init__.py``
# files (e.g. npm's node-gyp under apps/webui/node_modules) but never ship.
NON_SOURCE_DIRS = frozenset(
    {
        "node_modules",
        "__pycache__",
        "dist",
        "build",
        ".venv",
        "venv",
        ".git",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
    }
)


def find_source_packages(src_dir: Path, excluded: frozenset[str] = frozenset()):
    """Dotted names of every package under ``src_dir``, skipping non-source trees.

    Prunes during the walk, so a populated ``node_modules`` is never descended.
    """
    skip = NON_SOURCE_DIRS | excluded
    packages = set()
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
        if "__init__.py" in files:
            packages.add(".".join(Path(root).relative_to(src_dir).parts))
    return packages


def parse_extra(name: str) -> list[str]:
    """Extract the requirement strings from a named extras_require block.

    Walks the file line by line so brackets that appear inside ``# comments``
    don't confuse a naive non-greedy regex match.
    """
    lines = SETUP_PY.read_text(encoding="utf-8").splitlines()
    in_block = False
    body: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if not in_block:
            if re.match(rf'"{re.escape(name)}"\s*:\s*\[', stripped):
                in_block = True
            continue
        if stripped.startswith("]"):
            break
        if stripped.startswith("#"):
            continue
        body.append(raw)
    assert in_block, f'Could not find "{name}" extra in setup.py extras_require'
    return re.findall(r'"([^"]+)"', "\n".join(body))
