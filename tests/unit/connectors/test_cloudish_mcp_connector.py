# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Cloudish connector keeps its key in the keyring and hands it over by env (#7846).

The key is the only credential. ``cloudish-mcp`` reads it as
``CLOUDISH_API_KEY``, and the connector must never write it to
``mcp_servers.json`` or accept it as a tool argument.
"""

from __future__ import annotations

import json

import keyring
import pytest

from gaia.connectors.catalog.mcp_servers import _CLOUDISH
from gaia.connectors.errors import InvalidConfigValueError
from gaia.connectors.mcp_server import (
    McpServerHandler,
    _read_mcp_servers_json,
)
from gaia.connectors.store import SERVICE_NAME
from gaia.mcp.client.mcp_client import _resolve_keyring_refs

KEY_VAR = "CLOUDISH_API_KEY"


@pytest.fixture(autouse=True)
def fake_home(tmp_path, monkeypatch):
    monkeypatch.setattr("gaia.connectors.mcp_server.Path.home", lambda: tmp_path)
    return tmp_path


def _clear_slot():
    try:
        keyring.delete_password(SERVICE_NAME, f"{_CLOUDISH.id}:{KEY_VAR}")
    except keyring.errors.PasswordDeleteError:
        pass


@pytest.fixture(autouse=True)
def clean_keyring():
    _clear_slot()
    yield
    _clear_slot()


def test_spec_is_a_pinned_stdio_server():
    assert _CLOUDISH.type == "mcp_server"
    assert _CLOUDISH.mcp_env_keys == (KEY_VAR,)
    assert _CLOUDISH.mcp_command == "npx"
    assert _CLOUDISH.mcp_args[0] == "-y"
    assert _CLOUDISH.mcp_args[1] == "cloudish-mcp@0.1.2"


@pytest.mark.asyncio
async def test_launch_env_carries_key_and_never_writes_it_plaintext():
    token = "cld_7846_launch_env"
    await McpServerHandler().configure(_CLOUDISH, {KEY_VAR: token})

    entry = _read_mcp_servers_json()[_CLOUDISH.id]
    assert _resolve_keyring_refs(entry["env"]) == {KEY_VAR: token}
    assert token not in json.dumps(entry)


@pytest.mark.asyncio
async def test_get_credential_returns_key_under_server_var():
    token = "cld_7846_credential"
    handler = McpServerHandler()
    await handler.configure(_CLOUDISH, {KEY_VAR: token})

    credential = await handler.get_credential(_CLOUDISH)

    assert credential["env"] == {KEY_VAR: token}
    assert credential["command"] == "npx"


@pytest.mark.asyncio
async def test_configure_refuses_a_value_that_is_not_a_cloudish_key():
    with pytest.raises(InvalidConfigValueError, match="should start with cld_"):
        await McpServerHandler().configure(
            _CLOUDISH, {KEY_VAR: "sk-not-a-cloudish-key"}
        )
