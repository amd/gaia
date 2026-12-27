# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""gaiapy and gaiacpp refuse writes into the same self-running folders.

A folder only one harness guards is one the other writes to on request, so
the two lists are compared entry for entry.
"""

import re
from pathlib import Path

from gaia import security

CPP = Path(__file__).resolve().parents[2] / "cpp" / "src" / "file_tools.cpp"


def _cpp_markers(source: str) -> set:
    body = re.search(
        r"startupFolderMarkers\(\)\s*\{.*?markers\s*=\s*\{(.*?)\};", source, re.S
    )
    assert body, f"no startupFolderMarkers() list in {CPP}"
    text = re.sub(r"//[^\n]*", "", body.group(1))
    return {
        tuple(re.findall(r'"([^"]*)"', group))
        for group in re.findall(r"\{([^{}]*)\}", text)
    }


def test_cpp_marker_list_parses():
    markers = _cpp_markers(CPP.read_text(encoding="utf-8"))
    assert (".git",) in markers
    assert all(markers), "an empty marker would match every path"


def test_python_and_cpp_guard_the_same_folders():
    cpp = _cpp_markers(CPP.read_text(encoding="utf-8"))
    python = set(security._STARTUP_EXECUTION_DIR_MARKERS)

    assert python - cpp == set(), "only gaiapy refuses these; add them to gaiacpp"
    assert cpp - python == set(), "only gaiacpp refuses these; add them to gaiapy"
