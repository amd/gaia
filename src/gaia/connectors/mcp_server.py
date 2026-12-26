# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
McpServerHandler — ConnectorHandler implementation for ``type="mcp_server"``.

Manages MCP server connectors: stores secret env-var values in the OS keyring
under ``$keyring`` references, writes ``<gaia_home>/mcp_servers.json`` atomically,
and signals ``MCPClientManager.reload()`` so new tools materialize without
restarting GAIA (plan amendment A5).

Keyring storage layout:
  - Service: ``gaia.connections`` (same service as OAuth tokens, per A3)
  - Username: ``<connector_id>:<env_key>``  (e.g. ``"mcp-github:GITHUB_PERSONAL_ACCESS_TOKEN"``)

``mcp_servers.json`` env block uses ``$keyring`` references (plan amendment A4):
  ``{"env": {"GITHUB_PERSONAL_ACCESS_TOKEN": {"$keyring": "gaia.connections:mcp-github:GITHUB_PERSONAL_ACCESS_TOKEN"}}}``
``MCPClient.from_config()`` resolves references at spawn time and fails closed
if a referenced keyring entry is missing (plan amendment A5b).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

import httpx

from gaia.config import mcp_servers_path
from gaia.connectors import keyring_access
from gaia.connectors._keyring import keyring  # actionable error if missing (#1621)
from gaia.connectors.errors import (
    ConnectorsError,
    CredentialAlreadyExistsError,
    InvalidConfigValueError,
)
from gaia.connectors.handler import register_handler
from gaia.connectors.spec import ConnectorSpec, MintSpec
from gaia.connectors.store import SERVICE_NAME
from gaia.utils.file_lock import (
    READ_RENAME_SECONDS,
    read_bytes_retrying,
    replace_retrying,
)

logger = logging.getLogger(__name__)


def _mcp_servers_path() -> Path:
    """Resolve on each call so ``GAIA_HOME`` set after import is honored."""
    return mcp_servers_path()


def _keyring_ref(connector_id: str, env_key: str) -> str:
    """Return the ``$keyring`` reference string for a given env key."""
    return f"{SERVICE_NAME}:{connector_id}:{env_key}"


def _checked_value(spec: ConnectorSpec, env_key: str, raw: Any) -> str:
    # A pasted token often carries a stray space or newline, which the service rejects.
    value = str(raw).strip()
    field = next((f for f in spec.config_schema if f.key == env_key), None)
    prefix = field.prefix if field else ""
    if not value or not value.startswith(prefix):
        label = field.label if field else env_key
        expected = f" should start with {prefix}" if prefix else " is empty"
        raise InvalidConfigValueError(
            f"The {label}{expected}. Copy it again from the setup steps."
        )
    return value


async def _post_mint(mint: MintSpec) -> str:
    """Ask the service to create a credential; return the key it sends back.

    The key is returned to this process only, so the caller can store it in the
    keyring and show it once. Nothing here logs it.
    """
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(mint.url, json=dict(mint.body))
    except httpx.HTTPError as e:
        raise ConnectorsError(
            f"Could not reach {mint.url} to create a key: {e}. Check your "
            "network and try again, or paste a key you already have."
        ) from e
    if response.status_code >= 400:
        raise ConnectorsError(
            f"Could not create a key: {mint.url} answered "
            f"{response.status_code}. Try again, or paste a key you already have."
        )
    try:
        payload = response.json()
    except ValueError as e:
        raise ConnectorsError(
            f"{mint.url} did not answer with JSON, so GAIA cannot read the key "
            "it created. Try again, or paste a key you already have."
        ) from e
    key = payload.get("key") if isinstance(payload, dict) else None
    if not isinstance(key, str) or not key.strip():
        raise ConnectorsError(
            f"{mint.url} returned no key. Try again, or paste a key you "
            "already have."
        )
    return key.strip()


def _write_mcp_servers_json(servers: Dict[str, Any]) -> None:
    """Atomically overwrite ``mcp_servers.json`` with *servers* dict.

    File is written mode 0600 (parent 0700). The rename would otherwise
    inherit the destination's prior mode (or umask for new files), which on a
    multi-user machine leaves any plaintext env value (custom MCP entries
    that escape the keyring path, ChatAgent dynamic registrations, etc.)
    world-readable.
    """
    path = _mcp_servers_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- private dir mode 0o700 by design
        os.chmod(path.parent, 0o700)
    except OSError:  # Windows or read-only mount
        pass
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".mcp_servers_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"mcpServers": servers}, f, indent=2)
            f.write("\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:  # Windows
            pass
        replace_retrying(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_mcp_servers_json() -> Dict[str, Any]:
    """Return the servers dict from ``mcp_servers.json``, or {} if missing."""
    path = _mcp_servers_path()
    if not path.exists():
        return {}
    try:
        text = read_bytes_retrying(path, wait=READ_RENAME_SECONDS).decode("utf-8")
        data = json.loads(text)
        return data.get("mcpServers", data.get("servers", {}))
    except (json.JSONDecodeError, OSError) as e:
        raise ConnectorsError(
            f"mcp_servers.json at {path} is unreadable: {e}. "
            "Delete to reset or fix the JSON."
        ) from e


# Held from the read to the write, so two updates on different threads can't
# each save their own copy and drop the other's change.
_servers_lock = threading.Lock()


def _update_mcp_servers(change: Callable[[Dict[str, Any]], bool]) -> None:
    """Let *change* edit the saved servers in place; save them if it returns True.

    Blocking: async callers run it in a thread, since the save can wait on
    another program that has the file open.
    """
    with _servers_lock:
        servers = _read_mcp_servers_json()
        if change(servers):
            _write_mcp_servers_json(servers)


def _saved_keyring_usernames(connector_id: str, entry: Any) -> List[str]:
    """Return keyring usernames a saved entry references in ``connector_id``'s own namespace."""
    env = entry.get("env") if isinstance(entry, dict) else None
    if not isinstance(env, dict):
        return []
    prefix = f"{SERVICE_NAME}:{connector_id}:"
    usernames = []
    for value in env.values():
        ref = value.get("$keyring") if isinstance(value, dict) else None
        if isinstance(ref, str) and ref.startswith(prefix):
            usernames.append(ref[len(SERVICE_NAME) + 1 :])
    return usernames


def _rederived_env(spec: ConnectorSpec, entry: Dict[str, Any]) -> Dict[str, Any]:
    """Build *spec*'s ``$keyring`` env block; a renamed key reads its old slot."""
    saved = set(_saved_keyring_usernames(spec.id, entry))
    stale = sorted(saved - {f"{spec.id}:{env_key}" for env_key in spec.mcp_env_keys})
    unsaved = [k for k in spec.mcp_env_keys if f"{spec.id}:{k}" not in saved]
    env: Dict[str, Any] = {
        env_key: {"$keyring": _keyring_ref(spec.id, env_key)}
        for env_key in spec.mcp_env_keys
    }
    # One key gone and one new: a rename, so the secret is still under the old name.
    if len(stale) == 1 and len(unsaved) == 1:
        env[unsaved[0]] = {"$keyring": f"{SERVICE_NAME}:{stale[0]}"}
    return env


def rederive_catalog_entries(servers: Dict[str, Any]) -> Dict[str, Any]:
    """
    Return *servers* with each catalog connector's entry rebuilt from the catalog.

    A saved entry holds what ``configure`` wrote at the time, so catalog fixes
    (a version pin, a new command, a renamed env var) never reached people who
    had already connected. The catalog-owned fields (``command``, ``args`` and
    the ``env`` keys it defines) are rebuilt; the user's own (``disabled``,
    ``timeout``, plain env values they added) are kept, and secrets stay in the
    keyring.

    Ids the catalog doesn't know (hand-added servers) are returned unchanged.
    Nothing is written back: ``configure`` / ``disconnect`` stay the only writers.
    """
    # Imported here: the catalog imports this module to register the handler.
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.registry import REGISTRY

    rebuilt = dict(servers)
    for connector_id, entry in servers.items():
        if connector_id not in REGISTRY or not isinstance(entry, dict):
            continue
        spec = REGISTRY.get(connector_id)
        if spec.type != "mcp_server":
            continue
        saved_env = entry.get("env")
        env = {
            key: value
            for key, value in (saved_env if isinstance(saved_env, dict) else {}).items()
            if key not in spec.mcp_env_keys and isinstance(value, str)
        }
        env.update(_rederived_env(spec, entry))
        rebuilt[connector_id] = {
            **entry,
            "command": spec.mcp_command,
            "args": list(spec.mcp_args),
            "env": env,
        }
    return rebuilt


def _saved_secret(spec: ConnectorSpec, env_key: str) -> Optional[str]:
    """Return *env_key*'s secret; a renamed key reads the slot it was saved under."""
    value = keyring_access.read(SERVICE_NAME, f"{spec.id}:{env_key}")
    if value is not None:
        return value
    entry = _read_mcp_servers_json().get(spec.id)
    if not isinstance(entry, dict):
        return None
    _, _, username = _rederived_env(spec, entry)[env_key]["$keyring"].partition(":")
    if username == f"{spec.id}:{env_key}":
        return None
    return keyring_access.read(SERVICE_NAME, username)


def _delete_keyring_slots(usernames: Iterable[str]) -> None:
    """Delete each ``gaia.connections`` keyring slot; absent slots are already gone."""
    for username in sorted(usernames):
        try:
            keyring_access.delete(SERVICE_NAME, username)
        except keyring.errors.PasswordDeleteError:
            pass


def is_mcp_server_configured(connector_id: str) -> bool:
    """
    True if ``connector_id`` has an entry in ``mcp_servers.json``.

    Source-of-truth lookup for the catalog UI / `gaia connectors list` —
    no separate state cache is maintained for MCP servers; the file
    written by ``configure`` is itself the configured-state ledger. A
    corrupt mcp_servers.json bubbles up as ``ConnectorsError`` so the
    UI can show an actionable error rather than a silent "not configured".
    """
    return connector_id in _read_mcp_servers_json()


def is_mcp_server_enabled(connector_id: str) -> bool:
    """False only when ``connector_id`` is configured and switched off."""
    entry = _read_mcp_servers_json().get(connector_id)
    return not (entry or {}).get("disabled", False)


def custom_mcp_specs() -> List[ConnectorSpec]:
    """
    Return a spec for each server the user added to ``mcp_servers.json`` themselves.

    These are the entries whose id the catalog doesn't know. They are listed
    and switched on or off like a catalog server, but GAIA holds no setup form
    or credentials for them: the user's own entry is the whole configuration.
    """
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.registry import REGISTRY

    specs = []
    for name, entry in sorted(_read_mcp_servers_json().items()):
        if name in REGISTRY or not isinstance(entry, dict):
            continue
        args = entry.get("args")
        specs.append(
            ConnectorSpec(
                id=name,
                display_name=name,
                icon="",
                category="custom",
                tier=9,
                type="mcp_server",
                description="",
                mcp_command=str(entry.get("command", "")),
                mcp_args=tuple(str(a) for a in args) if isinstance(args, list) else (),
            )
        )
    return specs


def find_connector_spec(connector_id: str) -> ConnectorSpec:
    """
    Return the catalog spec for ``connector_id``, or a user-added server's.

    Raises ``KeyError`` when it is neither.
    """
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.registry import REGISTRY

    if connector_id in REGISTRY:
        return REGISTRY.get(connector_id)
    for spec in custom_mcp_specs():
        if spec.id == connector_id:
            return spec
    raise KeyError(connector_id)


def is_custom_mcp_server(connector_id: str) -> bool:
    """True if ``connector_id`` is a server the user added to ``mcp_servers.json``."""
    return any(spec.id == connector_id for spec in custom_mcp_specs())


class McpServerHandler:
    """
    Handles ``type="mcp_server"`` connectors.

    ``get_credential`` resolves keyring refs and returns an env dict.
    ``configure`` stores secret env values in keyring and writes
    ``mcp_servers.json`` with ``$keyring`` placeholders.
    ``disconnect`` removes the entry from ``mcp_servers.json`` and deletes
    keyring slots.

    The handler accepts an optional *reload_callback* that is called after
    ``configure`` and ``disconnect`` so the live ``MCPClientManager``
    instance can reload without restarting GAIA (plan amendment A5).
    """

    def __init__(self, reload_callback: Optional[Callable[[], None]] = None) -> None:
        self._reload = reload_callback

    def set_reload_callback(self, callback: Optional[Callable[[], None]]) -> None:
        """Attach (or replace) the reload callback after construction.

        The handler singleton is registered at module-import time, well before
        the FastAPI app's ``MCPClientManager`` exists. The lifespan startup
        hook calls this setter to wire ``manager.reload`` so a subsequent
        ``configure`` / ``disconnect`` / ``set_enabled`` makes new tools
        materialize without restarting GAIA (#1004).
        """
        self._reload = callback

    # ------------------------------------------------------------------
    # ConnectorHandler Protocol implementation
    # ------------------------------------------------------------------

    async def get_credential(  # pylint: disable=unused-argument
        self,
        spec: ConnectorSpec,
        *,
        required_scopes: Optional[List[str]] = None,
        account_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Return resolved env-var values for the MCP server.

        Resolves every key in ``spec.mcp_env_keys`` from the keyring.
        Raises ``ConnectorsError`` if any key is missing (fail-closed).
        """
        env: Dict[str, str] = {}
        missing: List[str] = []
        for env_key in spec.mcp_env_keys:
            value = _saved_secret(spec, env_key)
            if value is None:
                missing.append(_keyring_ref(spec.id, env_key))
            else:
                env[env_key] = value

        if missing:
            raise ConnectorsError(
                f"MCP server connector '{spec.id}' has missing keyring entries: "
                f"{missing!r}. Reconfigure via Settings → Connectors or "
                f"`gaia connectors configure {spec.id}`."
            )

        return {
            "env": env,
            "command": spec.mcp_command,
            "args": list(spec.mcp_args),
        }

    async def generate(self, spec: ConnectorSpec) -> Dict[str, Any]:
        """
        Mint the credential ``spec.mcp_mint`` names and store it in the keyring.

        Refuses when a key is already stored: minting again would switch the
        account to a new owner and orphan what was deployed under the old key.
        The returned ``key`` is the one-time reveal the UI shows; it is never
        logged and lives nowhere but the keyring afterwards.
        """
        mint = spec.mcp_mint
        if mint is None:
            raise ConnectorsError(
                f"{spec.id!r} declares no mcp_mint endpoint, so GAIA cannot "
                "create its credential. Paste a key instead."
            )
        # Also covers a locked/unusable keyring: read() raises rather than
        # looking empty, so GAIA never mints a key it cannot store.
        if _saved_secret(spec, mint.env_key) is not None:
            raise CredentialAlreadyExistsError(spec.id, spec.display_name)
        key = _checked_value(spec, mint.env_key, await _post_mint(mint))
        state = await self.configure(spec, {mint.env_key: key})
        return {**state, "key": key}

    async def configure(
        self,
        spec: ConnectorSpec,
        config: Dict[str, Any],
    ) -> Dict[str, Any]:
        """
        Store env-var values in keyring and write ``mcp_servers.json``.

        ``config`` must contain a value for every key in ``spec.mcp_env_keys``.
        Plain (non-secret) env values not in ``mcp_env_keys`` are written
        directly to ``mcp_servers.json`` (not to the keyring).

        After writing, calls the reload callback (if registered) so running
        agents pick up new tools without restart.
        """
        # Validate all required env keys are supplied.
        missing_keys = [k for k in spec.mcp_env_keys if k not in config]
        if missing_keys:
            raise ConnectorsError(
                f"configure({spec.id!r}): missing required env keys {missing_keys!r}. "
                "Supply them in the config dict."
            )

        values = {k: _checked_value(spec, k, config[k]) for k in spec.mcp_env_keys}

        # Store secret env values in keyring + build $keyring reference env block.
        env_block: Dict[str, Any] = {}
        for env_key in spec.mcp_env_keys:
            value = values[env_key]
            username = f"{spec.id}:{env_key}"
            keyring_access.write(SERVICE_NAME, username, str(value))
            env_block[env_key] = {"$keyring": _keyring_ref(spec.id, env_key)}

        stale = set()

        def save(servers: Dict[str, Any]) -> bool:
            stale.update(_saved_keyring_usernames(spec.id, servers.get(spec.id)))
            servers[spec.id] = {
                "command": spec.mcp_command,
                "args": list(spec.mcp_args),
                "env": env_block,
                "disabled": config.get("disabled", False),
            }
            return True

        await asyncio.to_thread(_update_mcp_servers, save)
        _delete_keyring_slots(
            stale - {f"{spec.id}:{env_key}" for env_key in spec.mcp_env_keys}
        )

        logger.info(
            "mcp_server: configured connector_id=%s command=%s",
            spec.id,
            spec.mcp_command,
        )

        if self._reload is not None:
            self._reload()

        return {
            "configured": True,
            "connector_id": spec.id,
            "command": spec.mcp_command,
            "args": list(spec.mcp_args),
        }

    async def disconnect(  # pylint: disable=unused-argument
        self,
        spec: ConnectorSpec,
        *,
        account_id: Optional[str] = None,
    ) -> None:
        """Remove the MCP server entry, keyring slots, and per-agent grants."""
        # Checked first so an unusable keyring leaves mcp_servers.json untouched.
        keyring_access.check_delete()
        usernames = {f"{spec.id}:{env_key}" for env_key in spec.mcp_env_keys}

        def remove(servers: Dict[str, Any]) -> bool:
            if spec.id not in servers:
                return False
            # The saved entry may reference slots under env names the catalog has since renamed.
            usernames.update(_saved_keyring_usernames(spec.id, servers[spec.id]))
            del servers[spec.id]
            return True

        await asyncio.to_thread(_update_mcp_servers, remove)
        _delete_keyring_slots(usernames)

        # Wipe per-agent grants AND activations. If the same connector_id is
        # re-added later the new connector must NOT inherit the previous user's
        # consent (grant) or tool visibility (activation) without explicit
        # re-grant + re-activate.
        from gaia.connectors.activations import revoke_all_activations_for
        from gaia.connectors.grants import revoke_all_grants_for

        await asyncio.to_thread(revoke_all_grants_for, spec.id)
        await asyncio.to_thread(revoke_all_activations_for, spec.id)

        logger.info("mcp_server: disconnected connector_id=%s", spec.id)

        if self._reload is not None:
            self._reload()

    async def set_enabled(self, connector_id: str, enabled: bool) -> None:
        """
        Flip the ``disabled`` flag on an existing entry in ``mcp_servers.json``.

        Unlike ``configure``/``disconnect`` this method touches **only** the
        ``disabled`` field — keyring entries, env block ``$keyring`` references,
        command, args, and per-agent grants are all preserved. The reload
        callback fires so live agents pick up the change without a restart.

        Raises ``ConnectorsError`` if ``connector_id`` is not present in
        ``mcp_servers.json`` (the toggle is meaningful only for already-
        configured connectors).
        """

        def toggle(servers: Dict[str, Any]) -> bool:
            if connector_id not in servers:
                raise ConnectorsError(
                    f"set_enabled({connector_id!r}, enabled={enabled}): "
                    f"connector is not configured. Configure it first via "
                    f"Settings → Connectors or `gaia connectors configure {connector_id}`."
                )
            servers[connector_id]["disabled"] = not enabled
            return True

        await asyncio.to_thread(_update_mcp_servers, toggle)

        logger.info(
            "mcp_server: %s connector_id=%s",
            "enabled" if enabled else "disabled",
            connector_id,
        )

        if self._reload is not None:
            self._reload()
        else:
            logger.warning(
                "McpServerHandler.set_enabled: reload_callback not set; "
                "the toggle has been persisted but the running agent's tool list "
                "will not reflect the change until GAIA is restarted."
            )

    async def test(self, spec: ConnectorSpec) -> Dict[str, Any]:
        """
        Check the saved launch against the catalog before starting the server once.

        A server that checks its token at startup (Slack) fails here on a bad
        one. A server that only checks it on a tool call (GitHub) still passes.
        ``reason`` is ``"timeout"`` when it was too slow to tell (a first
        ``npx`` download), so callers don't blame the token.
        """
        from gaia.connectors.registry import REGISTRY

        servers = _read_mcp_servers_json()
        entry = rederive_catalog_entries(servers).get(spec.id)
        if entry is not None:
            if not isinstance(entry, dict):
                return {
                    "ok": False,
                    "detail": "Invalid connector entry in mcp_servers.json",
                }
            if entry.get("disabled"):
                return {
                    "ok": False,
                    "reason": "disabled",
                    "detail": "turned off; turn it on to use and check it",
                }
            # Native chat reads the saved launch. Checking a different command
            # would report a false success. Never run an edited catalog command.
            changed = (
                _launch_difference(servers[spec.id], entry)
                if spec.id in REGISTRY
                else None
            )
            if changed:
                repair = (
                    "enter your credentials again in Settings > Connectors and save"
                    if spec.mcp_env_keys
                    else f"run `gaia connectors configure {spec.id}`"
                )
                return {
                    "ok": False,
                    "reason": "settings_changed",
                    "detail": (
                        f"Chat uses the {changed} saved in mcp_servers.json. It differs "
                        "from the catalog, so GAIA skipped this check. "
                        f"To restore the catalog settings, {repair}."
                    ),
                }

        missing = [k for k in spec.mcp_env_keys if _saved_secret(spec, k) is None]
        if missing:
            return {"ok": False, "detail": f"missing keyring entries: {missing!r}"}
        if entry is None:
            return {"ok": False, "detail": "not configured"}
        return await asyncio.to_thread(_start_once, spec.id, entry)


def _launch_difference(saved: Dict[str, Any], catalog: Dict[str, Any]) -> Optional[str]:
    # Return only field names. Launch settings can contain secrets.
    # Native chat requires an explicit type if both command and URL are present.
    if saved.get("type", "stdio") != "stdio" or (
        "url" in saved and "type" not in saved
    ):
        return "transport"
    if saved.get("command") != catalog["command"]:
        return "command"
    if saved.get("args", []) != catalog["args"]:
        return "argument list"
    if saved.get("env", {}) != catalog["env"]:
        return "environment"
    return None


def _start_once(name: str, entry: Dict[str, Any]) -> Dict[str, Any]:
    from gaia.mcp.client.mcp_client import MCPClient, server_timeout
    from gaia.mcp.client.mcp_client_manager import _CONNECT_TIMEOUT_S

    try:
        deadline = server_timeout(name, entry, _CONNECT_TIMEOUT_S)
        client = MCPClient.from_config(name, entry)
    except (ValueError, RuntimeError) as e:
        return {"ok": False, "detail": str(e)}

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        if not pool.submit(client.connect).result(timeout=deadline):
            return {"ok": False, "detail": client.last_error or "did not start"}
        count = len(client.list_tools())
        return {"ok": True, "detail": f"started, {count} tool{'s' * (count != 1)}"}
    except FutureTimeoutError:
        return {
            "ok": False,
            "reason": "timeout",
            "detail": f"did not start within {deadline:.0f} seconds",
        }
    finally:
        # Stopping the process also unblocks a connect still waiting on it.
        client.disconnect()
        pool.shutdown(wait=False)


# Register the handler singleton at import time.
register_handler("mcp_server", McpServerHandler())
