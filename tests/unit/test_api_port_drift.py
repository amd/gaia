# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The VS Code extension's copies of `gaia api`'s default port, pinned to Python.

``gaia.ports.API_SERVER_PORT`` owns the value. The extension can't import it,
so each of its three files keeps one copy, read here from source.
"""

import re
from pathlib import Path

import pytest

from gaia.ports import API_SERVER_PORT

REPO = Path(__file__).resolve().parents[2]

# (file, pattern whose one group is the copy of API_SERVER_PORT)
API_PORT_COPIES = [
    (
        "src/vscode/gaia/src/provider.ts",
        r'const DEFAULT_BASE_URL = "http://localhost:(\d+)";',
    ),
    (
        "src/vscode/gaia/src/extension.ts",
        r'const defaultUrl = "http://localhost:(\d+)";',
    ),
    ("src/vscode/gaia/diagnose.js", r"const apiUrl = 'http://localhost:(\d+)';"),
]


@pytest.mark.parametrize(
    "rel,pattern", API_PORT_COPIES, ids=[c[0] for c in API_PORT_COPIES]
)
def test_vscode_extension_targets_the_api_server_port(rel, pattern):
    found = re.findall(pattern, (REPO / rel).read_text(encoding="utf-8"))
    assert len(found) == 1, f"{rel}: expected one match for {pattern!r}, got {found}"
    assert int(found[0]) == API_SERVER_PORT, (
        f"{rel} points at a different port than gaia.ports.API_SERVER_PORT "
        "(`gaia api`'s default); change both together."
    )
