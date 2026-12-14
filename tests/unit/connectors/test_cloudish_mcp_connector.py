# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Cloudish connector keeps its key in the keyring, and can mint one (#7846).

The key is the only credential. ``cloudish-mcp`` reads it as
``CLOUDISH_API_KEY``. The connector must never write it to ``mcp_servers.json``
or to ``~/.cloudish/key``: minted and pasted keys take the same keyring path.
"""

from __future__ import annotations

import json

import httpx
import keyring
import pytest

from gaia.connectors.catalog.mcp_servers import _CLOUDISH
from gaia.connectors.errors import (
    ConnectorsError,
    CredentialAlreadyExistsError,
    InvalidConfigValueError,
)
from gaia.connectors.mcp_server import (
    McpServerHandler,
    _post_mint,
    _read_mcp_servers_json,
)
from gaia.connectors.store import SERVICE_NAME
from gaia.mcp.client.mcp_client import _resolve_keyring_refs

KEY_VAR = "CLOUDISH_API_KEY"
MINTED = "cld_7846_minted"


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


def test_spec_is_a_pinned_stdio_server_with_a_mint_endpoint():
    assert _CLOUDISH.type == "mcp_server"
    assert _CLOUDISH.mcp_env_keys == (KEY_VAR,)
    field = next(f for f in _CLOUDISH.config_schema if f.key == KEY_VAR)
    assert field.kind == "secret"
    assert field.secret is True
    assert field.prefix == "cld_"
    assert _CLOUDISH.mcp_command == "npx"
    assert _CLOUDISH.mcp_args[0] == "-y"
    assert _CLOUDISH.mcp_args[1] == "cloudish-mcp@0.1.9"
    assert _CLOUDISH.mcp_mint is not None
    assert _CLOUDISH.mcp_mint.env_key == KEY_VAR
    assert dict(_CLOUDISH.mcp_mint.body) == {"agent": "gaia", "ref": "cloudish-mcp"}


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


@pytest.mark.asyncio
async def test_generate_mints_stores_and_returns_the_key_once(monkeypatch):
    async def fake_post(mint):
        assert mint is _CLOUDISH.mcp_mint
        return MINTED

    monkeypatch.setattr("gaia.connectors.mcp_server._post_mint", fake_post)

    result = await McpServerHandler().generate(_CLOUDISH)

    assert result["key"] == MINTED
    assert result["configured"] is True
    assert keyring.get_password(SERVICE_NAME, f"{_CLOUDISH.id}:{KEY_VAR}") == MINTED
    entry = _read_mcp_servers_json()[_CLOUDISH.id]
    assert _resolve_keyring_refs(entry["env"]) == {KEY_VAR: MINTED}
    assert MINTED not in json.dumps(entry)


@pytest.mark.asyncio
async def test_generate_refuses_when_a_key_is_already_stored(monkeypatch):
    await McpServerHandler().configure(_CLOUDISH, {KEY_VAR: "cld_7846_existing"})

    async def must_not_mint(mint):  # pragma: no cover - the refusal is the assertion
        raise AssertionError("GAIA minted a second key over a stored one")

    monkeypatch.setattr("gaia.connectors.mcp_server._post_mint", must_not_mint)

    with pytest.raises(CredentialAlreadyExistsError):
        await McpServerHandler().generate(_CLOUDISH)


@pytest.mark.asyncio
async def test_generate_refuses_a_minted_value_without_the_prefix(monkeypatch):
    async def fake_post(mint):
        return "sk-not-a-cloudish-key"

    monkeypatch.setattr("gaia.connectors.mcp_server._post_mint", fake_post)

    with pytest.raises(InvalidConfigValueError, match="should start with cld_"):
        await McpServerHandler().generate(_CLOUDISH)

    # Nothing was written when the minted value failed validation.
    assert _CLOUDISH.id not in _read_mcp_servers_json()


def _client_with(handler):
    """A factory for the real ``httpx.AsyncClient`` whose transport answers with *handler*.

    The real class is bound before monkeypatching: patching
    ``mcp_server.httpx.AsyncClient`` patches the shared ``httpx`` module, so a
    factory that looked it up by name would call itself.
    """
    real_client = httpx.AsyncClient

    def factory(**kwargs):
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    return factory


@pytest.mark.asyncio
async def test_post_mint_sends_the_declared_body(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["method"] = request.method
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"key": f"  {MINTED}\n"})

    monkeypatch.setattr(
        "gaia.connectors.mcp_server.httpx.AsyncClient", _client_with(handler)
    )

    key = await _post_mint(_CLOUDISH.mcp_mint)

    assert seen == {
        "url": "https://cloudish.ai/api/v1/keys",
        "method": "POST",
        "body": {"agent": "gaia", "ref": "cloudish-mcp"},
    }
    assert key == MINTED


@pytest.mark.asyncio
async def test_post_mint_fails_loudly_on_an_error_status(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "unavailable"})

    monkeypatch.setattr(
        "gaia.connectors.mcp_server.httpx.AsyncClient", _client_with(handler)
    )

    with pytest.raises(ConnectorsError, match="answered 503"):
        await _post_mint(_CLOUDISH.mcp_mint)


@pytest.mark.asyncio
async def test_post_mint_fails_loudly_when_no_key_comes_back(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(
        "gaia.connectors.mcp_server.httpx.AsyncClient", _client_with(handler)
    )

    with pytest.raises(ConnectorsError, match="returned no key"):
        await _post_mint(_CLOUDISH.mcp_mint)
