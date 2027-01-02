# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Keep a cloud provider's API key across Lemonade restarts and TUI instances.

Lemonade holds a pasted key (``POST /api/v1/cloud/auth``) in process memory
only. So a Fireworks key typed into one TUI worked until that Lemonade stopped,
and every TUI started afterwards — or pointed at a freshly started embedded
Lemonade — had to be given it again.

This saves a copy in the encrypted vault and replays it into any Lemonade
that has the provider registered but no key. The OS credential store protects
the vault key. ``LEMONADE_<PROVIDER>_API_KEY`` in Lemonade's own
environment still takes precedence, and is the remedy where no credential store
exists.

The AMD gateway already had this (``gaia.llm.gateway``); its slot and replay are
reused here so both providers answer to one implementation.
"""

from __future__ import annotations

import os
import sys
from typing import Any, Callable, Dict, List, Optional

import requests

from gaia.credential_shapes import redact_url_userinfo
from gaia.llm.gateway import GATEWAY_PROVIDER, GATEWAY_SECRET_NAME
from gaia.llm.lemonade_client import (
    LemonadeClient,
    LemonadeClientError,
    lemonade_auth_headers,
    resolve_lemonade_api_key,
)
from gaia.llm.local_only import (
    CloudDisabledError,
    cloud_blocked,
    local_only_key_message,
)
from gaia.llm.providers.fireworks import API_KEY_SECRET_NAME
from gaia.logger import get_logger
from gaia.this_pc import proxies_for

log = get_logger(__name__)

#: Credential-store slot per provider. Fireworks' slot is the one
#: ``gaia.llm.providers.fireworks`` already reads, so a key saved from the TUI
#: also serves GAIA's own Fireworks catalogue and metering.
_SECRET_NAMES = {
    "fireworks": API_KEY_SECRET_NAME,
    GATEWAY_PROVIDER: GATEWAY_SECRET_NAME,
}

#: The built-in providers. :func:`known_providers` adds the ones the user added.
PROVIDERS = tuple(_SECRET_NAMES)

_LABELS = {"fireworks": "Fireworks AI", GATEWAY_PROVIDER: "AMD LLM Gateway"}


def known_providers() -> tuple:
    """Every cloud provider GAIA keeps keys for: built in, then user-added."""
    from gaia.llm import cloud_providers

    return (*PROVIDERS, *cloud_providers.provider_ids())


def label_for(provider: str) -> str:
    """The provider's name as people know it."""
    from gaia.llm import cloud_providers

    return _LABELS.get(provider) or cloud_providers.name_of(provider) or provider


_TIMEOUT = 60


class CloudKeyError(Exception):
    """A key could not be kept or replayed, with what to do about it."""


class CloudKeyBlockedError(CloudKeyError, CloudDisabledError):
    """Local only is on, so no cloud key is handed to Lemonade."""


def _check(provider: str) -> str:
    if provider in _SECRET_NAMES:
        return _SECRET_NAMES[provider]
    from gaia.llm import cloud_providers

    if cloud_providers.is_added(provider):
        return f"cloud_provider_{provider}_api_key"
    raise CloudKeyError(
        f"Unknown cloud provider {provider!r}. Known: {', '.join(known_providers())}."
    )


def env_var_for(provider: str) -> str:
    """The variable Lemonade reads for this provider — safe to print."""
    _check(provider)
    return f"LEMONADE_{provider.upper()}_API_KEY"


def remember_key(provider: str, key: str) -> None:
    """Keep *key* in the encrypted vault. Raises when it was not kept.

    Read back after writing: keyring's null backend (headless Linux,
    ``PYTHON_KEYRING_BACKEND=null``) accepts a write and stores nothing, and
    telling the user their key was saved right before asking for it again is
    the failure this module exists to remove.
    """
    from gaia.connectors.errors import ConnectorsError
    from gaia.connectors.store import peek_secret, save_secret

    slot = _check(provider)
    key = (key or "").strip()
    if not key:
        raise CloudKeyError("No key given, so there is nothing to keep.")
    try:
        save_secret(slot, key)
        kept = peek_secret(slot) == key
    except ConnectorsError as e:
        raise CloudKeyError(_no_store_message(provider, str(e))) from e
    if not kept:
        raise CloudKeyError(_no_store_message(provider, "the write was discarded"))


def recall_key(provider: str) -> Optional[str]:
    """The kept key, or None when none is stored or the store cannot be read.

    An unreadable store is "nothing stored": the caller's next step is to ask
    for the key, which is right either way. The reason is logged.
    """
    from gaia.connectors.errors import ConnectorsError
    from gaia.connectors.store import peek_secret

    slot = _check(provider)
    try:
        value = peek_secret(slot)
    except ConnectorsError as e:
        log.debug(f"Could not read the stored {provider} key: {e}")
        return None
    return value.strip() if value and value.strip() else None


def forget_key(provider: str) -> bool:
    """Remove the kept key. True when one was stored."""
    from gaia.connectors import keyring_access, vault
    from gaia.connectors.errors import ConnectorsError
    from gaia.connectors.store import delete_secret, no_credential_store, secret_in_use

    slot = _check(provider)
    keyring_access.check_delete()
    if no_credential_store():
        path = vault.vault_path()
        if not path.exists():
            return False
        # It can hold a key from when this PC had a store; null would ignore the delete.
        raise ConnectorsError(
            f"No credential store is available to open {path}, so a saved "
            f"{provider} key in it could not be removed. Turn the credential store "
            "back on (check PYTHON_KEYRING_BACKEND) and try again."
        )
    # A weak keyring refuses the read but not the delete.
    had = recall_key(provider) is not None or secret_in_use(slot)
    delete_secret(slot)
    return had


def ensure_authenticated(
    provider: str,
    client: Optional[LemonadeClient] = None,
    *,
    recall: Optional[Callable[[], Optional[str]]] = None,
) -> bool:
    """Give Lemonade the kept key if it has the provider but no key.

    True when the provider is usable afterwards — models discovered, not merely
    a key held: Lemonade stores a key without checking it, so a revoked one
    reports authenticated and discovers nothing.

    *recall* replaces :func:`recall_key` for reading the kept key, so a caller
    that must not block on the credential store can bound the read.
    """
    from gaia.llm.lemonade_choice import (
        is_users_server,
        provider_allowed_on_users_server,
    )

    _check(provider)
    if cloud_blocked():
        raise CloudKeyBlockedError(local_only_key_message(provider))
    client = client or LemonadeClient(verbose=False)
    try:
        base_url = client.credential_base_url()
    except LemonadeClientError as e:
        raise CloudKeyError(str(e)) from e
    if is_users_server(base_url) and not provider_allowed_on_users_server(provider):
        # Use the provider as the user's server has it; never hand it a key.
        entry = _provider_entry(base_url, provider)
        if provider_usable(entry):
            return True
        raise CloudKeyError(users_server_provider_message(base_url, provider))
    if provider == GATEWAY_PROVIDER:
        from gaia.llm.gateway import GatewayManager

        return GatewayManager(client).ensure_authenticated(recall=recall)

    entry = _provider_entry(base_url, provider)
    if entry is None:
        return False
    if entry.get("env_var_set") or entry.get("runtime_key_set"):
        return bool(entry.get("models_discovered"))
    key = recall() if recall else recall_key(provider)
    if not key:
        return False
    result = _request(
        base_url, "POST", "cloud/auth", {"provider": provider, "api_key": key}
    )
    del key
    if not result.get("models_discovered"):
        log.warning(
            f"The stored {provider} key was handed to Lemonade but no models were "
            f"discovered. Either {provider} rejected it or its model list is "
            f"failing. Check the key in the TUI's /provider panel."
        )
        return False
    return True


def env_key(provider: str) -> Optional[str]:
    """A key for *provider* set in GAIA's own environment, else None."""
    _check(provider)
    if provider != "fireworks":
        return None
    from gaia.llm.providers.fireworks import API_KEY_ENV_VARS

    for name in API_KEY_ENV_VARS:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return None


def provider_lost(provider: str, client: Optional[LemonadeClient] = None) -> bool:
    """Whether the Lemonade *client* uses has *provider* unregistered or keyless,
    as a restarted Lemonade does. A held key that finds no models is not lost."""
    _check(provider)
    client = client or LemonadeClient(verbose=False)
    try:
        base_url = client.credential_base_url()
    except LemonadeClientError as e:
        raise CloudKeyError(str(e)) from e
    entry = _provider_entry(base_url, provider)
    return not (entry and (entry.get("env_var_set") or entry.get("runtime_key_set")))


def provider_found_no_models(
    provider: str, client: Optional[LemonadeClient] = None
) -> bool:
    """Whether *provider* holds a key but listed no models: Lemonade could not
    reach it (offline when it started) or the provider refused the key."""
    _check(provider)
    client = client or LemonadeClient(verbose=False)
    try:
        base_url = client.credential_base_url()
    except LemonadeClientError as e:
        raise CloudKeyError(str(e)) from e
    entry = _provider_entry(base_url, provider)
    return bool(
        entry
        and (entry.get("env_var_set") or entry.get("runtime_key_set"))
        and not entry.get("models_discovered")
    )


def rediscover_models(provider: str, client: Optional[LemonadeClient] = None) -> bool:
    """Hand a keyed provider its key again so Lemonade reads the model list once
    more. Only on a Lemonade GAIA runs itself; True when it now finds models."""
    from gaia.llm.lemonade_launcher import gaia_runs_lemonade

    _check(provider)
    if cloud_blocked():
        raise CloudKeyBlockedError(local_only_key_message(provider))
    client = client or LemonadeClient(verbose=False)
    try:
        base_url = client.credential_base_url()
    except LemonadeClientError as e:
        raise CloudKeyError(str(e)) from e
    if not gaia_runs_lemonade(base_url):
        return False
    if provider == GATEWAY_PROVIDER:
        from gaia.llm.gateway import GatewayManager, lemonade_token_with_source

        found = lemonade_token_with_source(lemonade_url=None, warn=False)
        if not found:
            return False
        token = found[0]
        del found
        result = GatewayManager(client).set_token(token)
        del token
        return bool((result or {}).get("models_discovered"))
    key = recall_key(provider) or env_key(provider)
    if not key:
        return False
    result = _request(
        base_url, "POST", "cloud/auth", {"provider": provider, "api_key": key}
    )
    del key
    return bool(result.get("models_discovered"))


def reconnect_provider(provider: str, client: Optional[LemonadeClient] = None) -> bool:
    """Bring *provider* back on a Lemonade that restarted: register it, then key it.

    A restarted Lemonade forgets its keys but keeps its providers in its
    ``config.json``. One that was reset or replaced has neither, and
    :func:`ensure_authenticated` keys only a provider that is still registered.
    Fireworks and providers the user added are registered again, only on a
    Lemonade GAIA runs itself and only when GAIA holds a key for it (saved,
    else in GAIA's environment); the gateway's address lives in Lemonade, so
    it is not.
    True when the provider is usable afterwards.
    """
    from gaia.llm.lemonade_launcher import gaia_runs_lemonade

    _check(provider)
    if cloud_blocked():
        raise CloudKeyBlockedError(local_only_key_message(provider))
    registration = registration_for(provider)
    if registration is None:
        return (
            ensure_authenticated(provider, client=client)
            if client
            else ensure_authenticated(provider)
        )
    client = client or LemonadeClient(verbose=False)

    def key() -> Optional[str]:
        return recall_key(provider) or env_key(provider)

    try:
        base_url = client.credential_base_url()
    except LemonadeClientError as e:
        raise CloudKeyError(str(e)) from e
    if gaia_runs_lemonade(base_url) and _provider_entry(base_url, provider) is None:
        if not key():
            return False
        _request(base_url, "POST", "install", registration)
    return ensure_authenticated(provider, client=client, recall=key)


def registration_for(provider: str) -> Optional[Dict[str, Any]]:
    """Lemonade's ``POST /install`` body for a provider GAIA knows the address of.

    None for the AMD gateway, whose address is the user's and lives in Lemonade.
    """
    from gaia.llm import cloud_providers

    if provider == "fireworks":
        return _fireworks_registration()
    entry = cloud_providers.find(provider)
    return cloud_providers.registration(entry) if entry else None


def _fireworks_registration() -> Dict[str, Any]:
    from gaia.llm.providers.fireworks import FIREWORKS_BASE_URL

    return {
        "backend": "cloud",
        "provider": "fireworks",
        "wire_format": "openai",
        "base_url": FIREWORKS_BASE_URL,
        "auth_header_name": "Authorization",
        "auth_header_prefix": "Bearer ",
    }


def users_lemonade_url() -> Optional[str]:
    """The Lemonade the user chose — ``LEMONADE_BASE_URL`` or the saved one — else None.

    GAIA never takes keys back from it: other apps may share that server.

    Raises:
        CloudKeyError: The saved choice is unusable (external with no URL).
    """
    from gaia.llm.lemonade_choice import LemonadeChoiceError
    from gaia.llm.lemonade_client import configured_lemonade_url

    try:
        return configured_lemonade_url()
    except LemonadeChoiceError as e:
        raise CloudKeyError(str(e)) from e


def drop_runtime_keys() -> List[str]:
    """Take back the keys a running GAIA Lemonade holds; return those providers.

    Local only stops new keys at the source; this removes the ones Lemonade
    already holds in memory. A Lemonade that isn't running holds none, and a
    server the user chose (:func:`users_lemonade_url`) is never changed.

    Raises:
        CloudKeyError: Lemonade could not be asked or refused the removal.
    """
    from gaia.llm.lemonade_client import (
        resolve_lemonade_base_url,
        running_embedded_lemonade_url,
    )
    from gaia.llm.lemonade_launcher import gaia_runs_lemonade

    if users_lemonade_url():
        return []
    if gaia_runs_lemonade():
        base_url = running_embedded_lemonade_url()
        if base_url is None:
            return []
    else:
        base_url = resolve_lemonade_base_url(None)
    dropped = []
    for provider in known_providers():
        entry = _provider_entry(base_url, provider)
        if entry and entry.get("runtime_key_set"):
            _request(base_url, "DELETE", f"cloud/auth/{provider}")
            dropped.append(provider)
    return dropped


def provider_usable(entry: Optional[Dict[str, Any]]) -> bool:
    """A ``/system-info`` cloud entry that holds a key and found models."""
    return bool(
        entry
        and (entry.get("env_var_set") or entry.get("runtime_key_set"))
        and entry.get("models_discovered")
    )


def users_server_provider_message(base_url: str, provider: str) -> str:
    """Why a provider can't be connected on the user's own server, and what to do."""
    from gaia.llm.lemonade_choice import SWITCH_BACK_HINT, users_server_route

    match = users_server_route(base_url)
    server = match[0] if match else base_url
    return (
        f"Your Lemonade Server at {server} has no working "
        f"{label_for(provider)} provider, "
        "and GAIA does not change your server's setup unless you let it. "
        f"Connect {label_for(provider)} in Settings > Models > Model provider and allow "
        "GAIA to add it there, set it up on your server yourself (its key goes "
        f"in {env_var_for(provider)} where your server runs), or "
        f"{SWITCH_BACK_HINT}."
    )


def users_server_ask_message(
    base_url: str, provider: str, name: Optional[str] = None
) -> str:
    """The question before GAIA sets *provider* up on the user's own server."""
    from gaia.llm.lemonade_choice import users_server_route

    match = users_server_route(base_url)
    server = match[0] if match else base_url
    return (
        f"Your Lemonade Server at {server} doesn't have {name or label_for(provider)} "
        "set up. GAIA can add it there and keep its key, and changes nothing "
        "else on your server."
    )


def _provider_entry(base_url: str, provider: str) -> Optional[Dict[str, Any]]:
    info = _request(base_url, "GET", "system-info")
    for entry in (info.get("cloud") or {}).get("providers") or []:
        if entry.get("name") == provider:
            return entry
    return None


def _request(
    base_url: str, method: str, path: str, payload: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    from gaia.llm.lemonade_choice import setup_change_refusal

    url = f"{base_url.rstrip('/')}/{path}"
    refusal = setup_change_refusal(url, method, payload)
    if refusal:
        raise CloudKeyError(refusal)
    headers = {
        "Content-Type": "application/json",
        **lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url)),
    }
    try:
        response = requests.request(
            method,
            url,
            json=payload,
            headers=headers,
            timeout=_TIMEOUT,
            allow_redirects=False,
            proxies=proxies_for(url),
        )
    except requests.RequestException as e:
        raise CloudKeyError(
            f"Lemonade is not reachable at {redact_url_userinfo(base_url)}: {e}"
        ) from e
    if response.status_code >= 400:
        # The body can echo the request; it is never included.
        raise CloudKeyError(
            f"Lemonade answered {method} /{path} with HTTP {response.status_code}."
        )
    try:
        return response.json() if response.content else {}
    except ValueError as e:
        raise CloudKeyError(f"Lemonade returned a non-JSON reply to /{path}.") from e


def _no_store_message(provider: str, reason: str) -> str:
    var = env_var_for(provider)
    export = (
        f"$env:{var} = '<your-key>'"
        if sys.platform == "win32"
        else f"export {var}=<your-key>"
    )
    return (
        f"The OS credential store did not keep the {provider} key ({reason}), so "
        f"it works for this Lemonade session only. To keep it, set it in "
        f"Lemonade's own environment before starting Lemonade: {export}"
    )


__all__ = [
    "CloudKeyError",
    "PROVIDERS",
    "ensure_authenticated",
    "env_key",
    "env_var_for",
    "forget_key",
    "known_providers",
    "label_for",
    "provider_lost",
    "recall_key",
    "reconnect_provider",
    "registration_for",
    "remember_key",
    "users_lemonade_url",
]
