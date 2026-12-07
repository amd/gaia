# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Cloud providers a user adds: any OpenAI-compatible API, routed through Lemonade.

Fireworks and the AMD gateway are built in. Anything else with an
OpenAI-compatible ``/models`` and ``/chat/completions`` (Venice, OpenRouter,
Together, a company gateway) can be added by name, address and key. Lemonade
does the routing: each provider is registered as a cloud backend and its
models are listed as ``<id>.<model>``.

The non-secret part of each provider (id, name, address, auth header) is kept
in ``config.json``'s ``cloud_providers`` list, so GAIA can register it again on
a Lemonade that lost it. The key never goes there: it lives in the OS
credential store, like the built-in providers' keys (:mod:`gaia.llm.cloud_keys`).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from gaia.credential_shapes import redact_url_userinfo

#: Config key holding the user's providers (a list of entry dicts).
CONFIG_KEY = "cloud_providers"

#: Ids that already mean something: built-in providers, local backends, and the
#: ``user.`` prefix Lemonade gives added local models.
RESERVED_IDS = frozenset(
    {
        "local",
        "lemonade",
        "fireworks",
        "amd",
        "claude",
        "anthropic",
        "openai",
        "litellm",
        "user",
        "hybrid",
        "gaia",
        "flm",
    }
)

#: Lemonade's provider-name rule without '-', so ``LEMONADE_<ID>_API_KEY`` is a
#: valid environment variable; capped so it fits a tab.
_ID_RE = re.compile(r"[a-z0-9][a-z0-9_]{0,31}", re.ASCII)
#: An HTTP header name (RFC 9110 token).
_HEADER_NAME_RE = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}", re.ASCII)
_MAX_NAME = 40
_MAX_PREFIX = 128

DEFAULT_AUTH_HEADER_NAME = "Authorization"
DEFAULT_AUTH_HEADER_PREFIX = "Bearer "

_cache: Dict[str, Any] = {"key": None, "entries": []}


class CloudProviderError(ValueError):
    """A provider could not be added or removed, with what to do about it."""


def _entry_problem(entry: Any) -> Optional[str]:
    """Why *entry* is not a usable saved provider, or None."""
    if not isinstance(entry, dict):
        return "each entry must be an object"
    pid = entry.get("id")
    if not isinstance(pid, str) or not _ID_RE.fullmatch(pid):
        return f"id {pid!r} must be 1-32 lowercase letters, digits or '_'"
    if pid in RESERVED_IDS:
        return f"id {pid!r} is reserved"
    for key in ("name", "base_url", "auth_header_name"):
        if not isinstance(entry.get(key), str) or not entry[key].strip():
            return f"provider {pid!r} needs a non-empty {key}"
    if not isinstance(entry.get("auth_header_prefix"), str):
        return f"provider {pid!r} needs auth_header_prefix (may be empty)"
    try:
        check_base_url(entry["base_url"])
        check_auth_header(entry["auth_header_name"], entry["auth_header_prefix"])
    except CloudProviderError as e:
        return f"provider {pid!r}: {e}"
    return None


def validate_entries(value: Any, where: Any) -> List[Dict[str, Any]]:
    """*value* as a list of saved providers; raises ``GaiaConfigError`` otherwise."""
    problem = (
        "it must be a list"
        if not isinstance(value, list)
        else next((p for p in map(_entry_problem, value) if p), None)
    )
    if problem is None:
        ids = [e["id"] for e in value]
        if len(ids) != len(set(ids)):
            problem = "two providers share an id"
    if problem:
        from gaia.config import GaiaConfigError

        raise GaiaConfigError(
            f"GAIA config at {where}: '{CONFIG_KEY}' is not valid: {problem}. Fix "
            "it by hand. Deleting the key forgets every added cloud provider but "
            "leaves their API keys in the OS credential store."
        )
    return value


def check_base_url(base_url: str) -> str:
    """The normalized address; raises unless it is an https URL with a host."""
    url = (base_url or "").strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise CloudProviderError(
            f"The address {redact_url_userinfo(base_url)!r} must start with https:// and name a host, "
            "for example https://api.example.com/v1. Keys are never sent over "
            "plain http."
        )
    if parsed.query or parsed.fragment:
        raise CloudProviderError(
            f"The address {redact_url_userinfo(base_url)!r} must not carry a query or fragment; use "
            "the API's base path, for example https://api.example.com/v1."
        )
    return url


def check_auth_header(name: str, prefix: str) -> None:
    """Raise unless *name* is a header name and *prefix* has no control characters."""
    if not _HEADER_NAME_RE.fullmatch(name or ""):
        raise CloudProviderError(
            f"The key header {name!r} is not a valid HTTP header name. Most APIs "
            f"use {DEFAULT_AUTH_HEADER_NAME!r}."
        )
    if len(prefix) > _MAX_PREFIX or any(ord(c) < 32 or ord(c) == 127 for c in prefix):
        raise CloudProviderError(
            "The text before the key must be at most 128 characters with no "
            f"control characters. Most APIs use {DEFAULT_AUTH_HEADER_PREFIX!r}."
        )


def list_providers() -> List[Dict[str, Any]]:
    """The user's added providers, as saved; re-read only when the file changes."""
    from gaia.config import GaiaConfig

    path = GaiaConfig.config_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return []
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if _cache["key"] != key:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            from gaia.config import GaiaConfigError

            raise GaiaConfigError(
                f"GAIA config at {path} could not be read for its cloud providers: {e}"
            ) from e
        doc = GaiaConfig._parse_doc(text, path)
        entries = validate_entries(doc[CONFIG_KEY], path) if CONFIG_KEY in doc else []
        _cache.update(key=key, entries=entries)
    return [dict(e) for e in _cache["entries"]]


def provider_ids() -> List[str]:
    return [e["id"] for e in list_providers()]


def find(provider: Optional[str]) -> Optional[Dict[str, Any]]:
    if not provider:
        return None
    return next((e for e in list_providers() if e["id"] == provider), None)


def is_added(provider: Optional[str]) -> bool:
    return find(provider) is not None


def name_of(provider: str) -> Optional[str]:
    entry = find(provider)
    return entry["name"] if entry else None


def slug(name: str) -> str:
    """An id from a display name: "Venice AI" -> "venice_ai"."""
    text = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")
    return text[:32].strip("_")


def registration(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The body of Lemonade's ``POST /install`` for a saved provider."""
    return {
        "backend": "cloud",
        "provider": entry["id"],
        "wire_format": "openai",
        "base_url": entry["base_url"],
        "auth_header_name": entry["auth_header_name"],
        "auth_header_prefix": entry["auth_header_prefix"],
    }


def new_entry(
    name: str,
    base_url: str,
    auth_header_name: Optional[str] = None,
    auth_header_prefix: Optional[str] = None,
) -> Dict[str, Any]:
    """A checked entry for a provider about to be added; nothing is saved."""
    name = (name or "").strip()
    if not name or len(name) > _MAX_NAME:
        raise CloudProviderError(
            f"Give the provider a name of 1-{_MAX_NAME} characters, for example "
            "Venice or OpenRouter."
        )
    pid = slug(name)
    if not pid or not _ID_RE.fullmatch(pid):
        raise CloudProviderError(
            f"The name {name!r} needs at least one letter or digit (a-z, 0-9)."
        )
    if pid in RESERVED_IDS:
        raise CloudProviderError(
            f"{name!r} is already a provider GAIA knows or a reserved name. Pick "
            "another name."
        )
    header = (auth_header_name or DEFAULT_AUTH_HEADER_NAME).strip()
    prefix = (
        DEFAULT_AUTH_HEADER_PREFIX if auth_header_prefix is None else auth_header_prefix
    )
    check_auth_header(header, prefix)
    return {
        "id": pid,
        "name": name,
        "base_url": check_base_url(base_url),
        "auth_header_name": header,
        "auth_header_prefix": prefix,
    }


def save(entry: Dict[str, Any]) -> None:
    """Add *entry*; raises when one with its id is already saved."""
    from gaia.config import GaiaConfig

    def _apply(doc: Dict[str, Any]) -> None:
        current = validate_entries(doc.get(CONFIG_KEY, []), GaiaConfig.config_path())
        if any(e["id"] == entry["id"] for e in current):
            raise CloudProviderError(
                f"A provider named {entry['name']!r} is already added. Remove it "
                "first, or pick another name."
            )
        doc[CONFIG_KEY] = [*current, entry]

    GaiaConfig.edit_doc(_apply)


def forget(provider: str) -> List[str]:
    """Remove a saved provider; returns the config keys that pointed at it and were cleared.

    A ``default_model`` or ``last_model`` on that provider would name a model
    nothing can run any more, so it is cleared with it.
    """
    from gaia.config import GaiaConfig

    if not is_added(provider):
        raise CloudProviderError(
            f"{provider!r} is not a provider you added, so it can't be removed here."
        )
    cleared: List[str] = []

    def _apply(doc: Dict[str, Any]) -> None:
        current = validate_entries(doc.get(CONFIG_KEY, []), GaiaConfig.config_path())
        kept = [e for e in current if e["id"] != provider]
        if kept:
            doc[CONFIG_KEY] = kept
        else:
            doc.pop(CONFIG_KEY, None)
        for key in ("default_model", "last_model"):
            value = doc.get(key)
            if isinstance(value, str) and value.startswith(f"{provider}."):
                doc.pop(key, None)
                cleared.append(key)
        if doc.get("last_provider") == provider:
            doc.pop("last_provider", None)
            cleared.append("last_provider")

    GaiaConfig.edit_doc(_apply)
    return cleared


__all__ = [
    "CONFIG_KEY",
    "CloudProviderError",
    "RESERVED_IDS",
    "check_auth_header",
    "check_base_url",
    "find",
    "forget",
    "is_added",
    "list_providers",
    "name_of",
    "new_entry",
    "provider_ids",
    "registration",
    "save",
    "slug",
    "validate_entries",
]
