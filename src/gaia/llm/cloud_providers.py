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
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from gaia.credential_shapes import redact_url_userinfo
from gaia.this_pc import proxies_for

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

_VISION_CACHE_TTL_S = 600.0
_VISION_ERROR_TTL_S = 60.0
_VISION_FETCH_TIMEOUT_S = 5.0
_vision_lock = threading.Lock()
_vision_generation = 0
_vision_cache: Dict[str, Tuple[float, str, Optional[frozenset[str]]]] = {}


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


def label(provider: str) -> str:
    """*provider*'s name for a person: the one it was added under, else its id."""
    return name_of(provider) or (
        provider.capitalize() if provider.isalpha() else provider
    )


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
    clear_vision_cache(entry["id"])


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
    clear_vision_cache(provider)
    return cleared


def clear_vision_cache(provider: Optional[str] = None) -> None:
    """Drop cached upstream vision capabilities for *provider*, or all providers."""
    global _vision_generation
    with _vision_lock:
        _vision_generation += 1
        if provider is None:
            _vision_cache.clear()
        else:
            _vision_cache.pop(provider, None)


def _modalities_include_image(value: Any) -> bool:
    return isinstance(value, list) and any(
        isinstance(item, str) and item.strip().lower() == "image" for item in value
    )


def _modality_includes_image(value: Any) -> bool:
    if isinstance(value, str):
        input_side = value.split("->", 1)[0].lower()
        return "image" in re.split(r"[+,\s]+", input_side)
    return _modalities_include_image(value)


def _capabilities_support_vision(caps: Any) -> bool:
    return isinstance(caps, dict) and (
        caps.get("vision") is True
        or caps.get("supportsVision") is True
        or caps.get("supports_vision") is True
        or _modalities_include_image(caps.get("input_modalities"))
        or _modalities_include_image(caps.get("modalities"))
    )


def _entry_supports_vision(entry: Any) -> bool:
    """True when an upstream ``/models`` entry's structured metadata declares vision."""
    if not isinstance(entry, dict):
        return False
    if _capabilities_support_vision(entry):
        return True
    if _capabilities_support_vision(entry.get("capabilities")):
        return True
    model_spec = entry.get("model_spec")
    if isinstance(model_spec, dict) and _capabilities_support_vision(
        model_spec.get("capabilities")
    ):
        return True
    architecture = entry.get("architecture")
    if isinstance(architecture, dict) and (
        _modalities_include_image(architecture.get("input_modalities"))
        or _modality_includes_image(architecture.get("modality"))
    ):
        return True
    return False


def _fetch_vision_models(entry: Dict[str, Any]) -> Optional[frozenset[str]]:
    """Query an added provider's ``/models`` endpoint for vision-capable model ids."""
    import os

    import requests

    from gaia.llm import cloud_keys, local_only
    from gaia.logger import get_logger

    if local_only.cloud_blocked():
        return None

    log = get_logger(__name__)
    redacted_url = redact_url_userinfo(entry.get("base_url", ""))
    try:
        base_url = check_base_url(entry["base_url"])
        redacted_url = redact_url_userinfo(base_url)
        headers: Dict[str, str] = {"Accept": "application/json"}
        key: Optional[str] = None
        try:
            key = cloud_keys.recall_key(entry["id"])
        except cloud_keys.CloudKeyError:
            key = None
        if not key:
            try:
                env_name = cloud_keys.env_var_for(entry["id"])
            except cloud_keys.CloudKeyError:
                env_name = None
            key = (os.environ.get(env_name) or "").strip() or None if env_name else None
        if key:
            headers[entry["auth_header_name"]] = f"{entry['auth_header_prefix']}{key}"

        resp = requests.get(
            f"{base_url}/models",
            headers=headers,
            timeout=_VISION_FETCH_TIMEOUT_S,
            allow_redirects=False,
            proxies=proxies_for(base_url),
        )
        if resp.status_code != 200:
            log.warning(
                "Could not read vision capabilities from %s/models (HTTP %s)",
                redacted_url,
                resp.status_code,
            )
            return None
        payload = resp.json()
        data = (
            payload.get("data")
            if isinstance(payload, dict)
            else payload if isinstance(payload, list) else None
        )
        if not isinstance(data, list):
            log.warning(
                "Unexpected /models response shape from %s",
                redacted_url,
            )
            return None
        return frozenset(
            item["id"].strip().lower()
            for item in data
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].strip()
            and _entry_supports_vision(item)
        )
    except (requests.RequestException, ValueError, CloudProviderError) as e:
        log.warning(
            "Could not read vision capabilities from %s/models: %s",
            redacted_url,
            redact_url_userinfo(str(e)),
        )
        return None


def model_supports_vision(model_id: Optional[str]) -> Optional[bool]:
    """Whether an added provider's upstream ``/models`` says *model_id* has vision.

    Returns ``None`` when *model_id* does not belong to a user-added provider,
    Local only blocks cloud requests, or the upstream catalog could not be read.
    """
    provider, sep, upstream_id = (model_id or "").partition(".")
    if not sep or not upstream_id.strip():
        return None
    entry = find(provider)
    if entry is None:
        return None

    from gaia.llm import local_only

    if local_only.cloud_blocked():
        return None

    normalized_id = upstream_id.strip().lower()
    now = time.monotonic()
    with _vision_lock:
        generation = _vision_generation
        cached = _vision_cache.get(provider)
        if cached is not None:
            expires_at, cached_base_url, vision_ids = cached
            if cached_base_url == entry["base_url"] and now < expires_at:
                return (normalized_id in vision_ids) if vision_ids is not None else None

    result = _fetch_vision_models(entry)
    ttl = _VISION_CACHE_TTL_S if result is not None else _VISION_ERROR_TTL_S
    with _vision_lock:
        if _vision_generation == generation:
            _vision_cache[provider] = (
                time.monotonic() + ttl,
                entry["base_url"],
                result,
            )
    return (normalized_id in result) if result is not None else None


__all__ = [
    "CONFIG_KEY",
    "CloudProviderError",
    "RESERVED_IDS",
    "check_auth_header",
    "check_base_url",
    "clear_vision_cache",
    "find",
    "forget",
    "is_added",
    "list_providers",
    "model_supports_vision",
    "name_of",
    "new_entry",
    "provider_ids",
    "registration",
    "save",
    "slug",
    "validate_entries",
]
