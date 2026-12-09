# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Cloudish connector is a keyless stdio server (#7846).

``cloudish-mcp`` mints and stores its own API key (``~/.cloudish/key``), so
GAIA passes no credential and the connector needs no keyring entry. GAIA only
pins the package and launches it.
"""

from __future__ import annotations

from gaia.connectors.catalog.mcp_servers import _CLOUDISH


def test_spec_is_a_keyless_pinned_stdio_server():
    assert _CLOUDISH.type == "mcp_server"
    assert _CLOUDISH.mcp_command == "npx"
    assert _CLOUDISH.mcp_args[0] == "-y"
    assert _CLOUDISH.mcp_args[1] == "cloudish-mcp@0.1.9"
    assert _CLOUDISH.mcp_env_keys == ()
    assert _CLOUDISH.config_schema == ()
