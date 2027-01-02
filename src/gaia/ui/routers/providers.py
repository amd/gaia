# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""AI provider and model selection for the Agent UI — the TUI's ``/provider``.

Every provider is served through Lemonade: **Local** (models on this PC),
**Fireworks AI** and the **AMD LLM Gateway** (built in), and any
OpenAI-compatible API the user adds (:mod:`gaia.llm.cloud_providers`), each
registered in Lemonade as a cloud backend with a key. The calls mirror ``tui/internal/lemonade/cloud.go`` and
``tui/internal/ui/providers`` so both clients configure Lemonade identically:

- Keys go to the local Lemonade only (``POST /cloud/auth``) and, once they
  discover models, into the OS credential store via :mod:`gaia.llm.cloud_keys`,
  the same slot the TUI uses — a key saved in one client works in the other.
  A key is never echoed back, logged, or accepted through the mobile tunnel.
- The chosen model is written to ``last_provider`` / ``last_model`` in
  ``~/.gaia/config.json`` (shared with the TUI, #4497) and to the Agent UI's
  ``custom_model`` setting, which is what a chat turn runs.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple, Union
from urllib.parse import urlparse

import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StrictBool

from gaia.llm.hybrid import HybridConfigError, is_hybrid_model
from gaia.llm.local_only import (
    blocked_reason,
    cloud_blocked,
    local_only_key_message,
    recipes_confirm_local,
    recipes_in_catalog,
)
from gaia.llm.surface_hints import (
    AGENT_UI_LOCAL_ONLY_HINT,
    APP_OTHER_SERVER_START_HINT,
    APP_RESTART_HINT,
    surface_wording,
)
from gaia.logger import get_logger
from gaia.this_pc import proxies_for

from ..database import ChatDatabase
from ..dependencies import get_db
from ..local_models import DOWNLOADED, LOADED, NOT_DOWNLOADED
from ..models import DownloadProgress, WireModel
from ..security import (
    on_device_listener,
    refuse_on_device_listener,
    require_ui_header,
    via_tunnel,
)
from .spending import PriceCard

logger = get_logger(__name__)

router = APIRouter(tags=["providers"])

LOCAL = "local"
FIREWORKS = "fireworks"
AMD = "amd"
PROVIDER_IDS = (LOCAL, FIREWORKS, AMD)
BUILT_IN_CLOUD = (FIREWORKS, AMD)

_NAMES = {LOCAL: "Local", FIREWORKS: "Fireworks AI", AMD: "AMD LLM Gateway"}

#: Shown before a cloud provider is used; same wording as the TUI.
_PRIVACY = {
    LOCAL: "Runs on this PC. Nothing leaves your machine.",
    FIREWORKS: "Chat history is sent to Fireworks AI. Usage may incur charges.",
    AMD: "Chat history is sent to your configured AMD gateway.",
}


def _added_ids() -> List[str]:
    """Providers the user added. Raises ``GaiaConfigError`` when config.json is unreadable."""
    from gaia.llm.cloud_providers import provider_ids

    return provider_ids()


def _cloud_ids() -> Tuple[str, ...]:
    return (*BUILT_IN_CLOUD, *_added_ids())


def _provider_ids() -> Tuple[str, ...]:
    return (LOCAL, *_cloud_ids())


def _name(provider: str) -> str:
    from gaia.llm.cloud_providers import label

    return _NAMES.get(provider) or label(provider)


def _privacy(provider: str) -> str:
    if provider in _PRIVACY:
        return _PRIVACY[provider]
    from gaia.llm.cloud_providers import find

    entry = find(provider)
    host = urlparse(entry["base_url"]).hostname if entry else None
    return (
        f"Chat history is sent to {_name(provider)} ({host}). Usage may incur charges."
        if host
        else f"Chat history is sent to {_name(provider)}. Usage may incur charges."
    )


_TIMEOUT = 60


class ProviderError(Exception):
    """A provider call failed, with the remedy."""

    def __init__(
        self,
        message: str,
        status: int = 502,
        *,
        waiting: bool = False,
        reason: Optional[str] = None,
    ):
        super().__init__(message)
        self.status = status
        # The OS is showing a key-store prompt: the screen asks again, nothing failed.
        self.waiting = waiting
        # A machine-readable cause the Agent UI words in the user's language.
        self.reason = reason


class _ModelListFailed(ProviderError):
    """The model server answered ``/models`` with a 5xx: its own state, no verdict on a model."""


# ── Lemonade access ────────────────────────────────────────────────────────


def _base_url() -> str:
    from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

    try:
        return LemonadeClient(verbose=False).credential_base_url().rstrip("/")
    except LemonadeClientError as e:
        raise ProviderError(str(e), status=503) from e


def _is_local_url(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").lower()
    return host in ("localhost", "127.0.0.1", "::1")


def _server_owner(base_url: str) -> str:
    """``gaia`` for GAIA's own Lemonade, ``user`` for another local one, ``remote``."""
    from gaia.llm.lemonade_client import gaia_lemonade_port
    from gaia.llm.model_server_info import server_owner

    return server_owner(base_url, gaia_lemonade_port())


def _require_loopback(base_url: str) -> None:
    if not _is_local_url(base_url):
        raise ProviderError(
            f"Lemonade is configured at {base_url}, which is not on this PC, so "
            "GAIA will not send it a provider key. Point LEMONADE_BASE_URL at a "
            "local Lemonade, or configure the provider on that server directly.",
            status=409,
        )


def _lemonade(
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    timeout: Any = _TIMEOUT,
) -> Tuple[int, Dict[str, Any]]:
    from gaia.llm.lemonade_choice import setup_change_refusal
    from gaia.llm.lemonade_client import lemonade_auth_headers, resolve_lemonade_api_key

    base = _base_url()
    refusal = setup_change_refusal(f"{base}/{path}", method, payload)
    if refusal:
        raise ProviderError(refusal, status=409)
    try:
        resp = requests.request(
            method,
            f"{base}/{path}",
            json=payload,
            headers={
                "Content-Type": "application/json",
                **lemonade_auth_headers(resolve_lemonade_api_key(base_url=base)),
            },
            timeout=timeout,
            allow_redirects=False,
            proxies=proxies_for(base),
        )
    except requests.RequestException as e:
        from gaia.llm.lemonade_launcher import gaia_runs_lemonade

        logger.warning("Model server at %s not reachable: %s", base, e)
        # GAIA restarts its own server; one the user runs is theirs to start.
        advice = (
            APP_RESTART_HINT
            if gaia_runs_lemonade(base)
            else f"{APP_OTHER_SERVER_START_HINT}, then try again."
        )
        raise ProviderError(
            f"The local model server is not reachable at {base}. {advice}",
            status=503,
        ) from e
    try:
        body = resp.json() if resp.content else {}
    except ValueError:
        body = {}
    return resp.status_code, body if isinstance(body, dict) else {"data": body}


def _cloud_error(
    provider: str,
    status: int,
    body: Dict[str, Any],
    echo_body: bool = True,
    *,
    install: bool = False,
) -> ProviderError:
    """*echo_body* False for calls that carried a key: Lemonade may echo the request.

    *install* is set for ``POST /install``, where a 404 means the endpoint is
    missing and the version hint is always right. On the auth routes a 404 can
    also mean the provider was never registered, which needs a registration hint.
    """
    name = _name(provider)
    if status in (401, 403):
        return ProviderError(f"{name} rejected the key. Check it and try again.", 401)
    detail = body.get("error")
    detail = detail if isinstance(detail, dict) else {}
    message = detail.get("message")
    error_type = detail.get("type")
    if status == 404:
        from gaia.llm.lemonade_launcher import describe_upgrade_hint
        from gaia.version import LEMONADE_MIN_VERSION

        if not install and isinstance(message, str) and "is not installed" in message:
            return ProviderError(
                f"Lemonade has no cloud provider registered for {name}, so it "
                "cannot accept a key yet. Open Settings > Models > Model provider and connect it "
                "again, then try again.",
                409,
            )
        if install or not error_type or error_type == "not_found":
            return ProviderError(
                "This Lemonade cannot register cloud providers, so it is older than "
                f"v{LEMONADE_MIN_VERSION}, the oldest version GAIA supports. "
                f"{describe_upgrade_hint()}",
                409,
            )
    if status == 409:
        from gaia.llm.cloud_keys import env_var_for

        return _env_key_in_the_way(name, env_var_for(provider))
    message = (message if echo_body else None) or f"HTTP {status}"
    return ProviderError(f"Lemonade could not configure {name}: {message}.", 502)


def _env_key_in_the_way(name: str, env_var: str) -> ProviderError:
    """A pasted key Lemonade won't take; worded for a first add and a reconnect."""
    return ProviderError(
        f"Lemonade already has a key for {name} in the environment variable "
        f"{env_var}, and uses it instead of a pasted one, so your key was not "
        f"saved. If you are adding {name}, clear the key field and try again to "
        f"use that key. If {name} is already in your provider list, reopen "
        "Settings to use it. For a different key, change or remove the variable "
        "and restart Lemonade.",
        409,
    )


def _cloud_entries() -> Dict[str, Dict[str, Any]]:
    """Every cloud provider Lemonade has registered, by name, in one request."""
    status, info = _lemonade("GET", "system-info")
    if status >= 400:
        raise ProviderError(f"Lemonade answered /system-info with HTTP {status}.")
    listed = (info.get("cloud") or {}).get("providers") or []
    return {entry["name"]: entry for entry in listed if entry.get("name")}


def _cloud_entry(provider: str) -> Optional[Dict[str, Any]]:
    return _cloud_entries().get(provider)


def _registration(provider: str, body: "ConnectRequest") -> Dict[str, Any]:
    from gaia.llm import cloud_providers
    from gaia.llm.gateway import (
        DEFAULT_AUTH_HEADER_NAME,
        DEFAULT_AUTH_HEADER_PREFIX,
        DEFAULT_GATEWAY_BASE_URL,
    )
    from gaia.llm.providers.fireworks import FIREWORKS_BASE_URL

    if provider == FIREWORKS:
        return {
            "base_url": FIREWORKS_BASE_URL,
            "auth_header_name": "Authorization",
            "auth_header_prefix": "Bearer ",
        }
    entry = cloud_providers.find(provider)
    if entry is not None:
        reg = cloud_providers.registration(entry)
        return {
            k: reg[k] for k in ("base_url", "auth_header_name", "auth_header_prefix")
        }
    return {
        "base_url": (body.base_url or DEFAULT_GATEWAY_BASE_URL).strip(),
        "auth_header_name": (body.auth_header_name or DEFAULT_AUTH_HEADER_NAME).strip(),
        "auth_header_prefix": (
            body.auth_header_prefix
            if body.auth_header_prefix is not None
            else DEFAULT_AUTH_HEADER_PREFIX
        ),
    }


# ── Views ──────────────────────────────────────────────────────────────────


_KEY_HINT_LENGTH = 4
#: A shorter key would give away too much of itself.
_MIN_KEY_LENGTH_FOR_HINT = 16

#: ``key_state`` while the OS holds the stored-key read for the user's permission.
KEY_WAITING = "waiting_for_os_permission"
#: ``key_state`` once the user closed the store's unlock prompt; GAIA holds off asking.
KEY_LOCKED = "store_locked"


def _key_slot(provider: str) -> str:
    return f"cloud-key:{provider}"


def _bounded_recall(provider: str) -> Optional[str]:
    """The stored key; raises ``CredentialStoreWaiting`` while the OS is prompting."""
    from gaia.connectors.credential_wait import read_within
    from gaia.llm import cloud_keys

    return read_within(
        _key_slot(provider),
        lambda: cloud_keys.recall_key(provider),
        f"your saved {_name(provider)} key",
    )


def _env_key(provider: str) -> Optional[Tuple[str, str]]:
    """``(variable, key)`` for a key set in GAIA's own environment, else None."""
    if provider != FIREWORKS:
        return None
    from gaia.llm.providers.fireworks import API_KEY_ENV_VARS

    for name in API_KEY_ENV_VARS:
        value = (os.environ.get(name) or "").strip()
        if value:
            return name, value
    return None


#: The environment key GAIA last handed Lemonade, per provider, so a key the
#: user typed is never labelled as the environment's.
_HANDED_ENV_KEYS: Dict[str, str] = {}


def _usable_key(provider: str) -> Optional[str]:
    """Return a saved key first, otherwise use GAIA's environment key.

    A key entered in Settings must continue to win after Lemonade restarts;
    the environment key is only the fallback when no saved key exists.
    """
    saved = _bounded_recall(provider)
    if saved:
        return saved
    env = _env_key(provider)
    if env:
        _HANDED_ENV_KEYS[provider] = env[1]
        return env[1]
    return None


def _known_models_active(provider: str) -> bool:
    """Whether GAIA's server is serving known models through a list outage."""
    if provider != FIREWORKS:
        return False
    from gaia.llm.fireworks_known_models import KnownModelsError, is_active
    from gaia.llm.lemonade_embedded import EmbeddedLemonade
    from gaia.llm.lemonade_launcher import gaia_runs_lemonade

    if not gaia_runs_lemonade():
        return False
    try:
        return is_active(EmbeddedLemonade().config_dir)
    except KnownModelsError as e:
        logger.warning("Could not check for known Fireworks models: %s", e)
        return False


def _key_source(
    entry: Optional[Dict[str, Any]], provider: str, known_models: bool = False
) -> Optional[str]:
    # Known-model mode uses the same precedence as normal reconnect: a saved
    # key wins after a restart, and GAIA's environment key is only a fallback.
    env = _env_key(provider)
    if known_models:
        return (
            "stored" if _bounded_recall(provider) else ("environment" if env else None)
        )
    if entry and entry.get("env_var_set"):
        return "environment"
    if entry and entry.get("runtime_key_set"):
        # Distinguish a process key GAIA replayed from a key the user entered
        # explicitly. The latter may intentionally override the environment for
        # this Lemonade session and must not be relabelled as environment-owned.
        handed = bool(env) and _HANDED_ENV_KEYS.get(provider) == env[1]
        return "environment" if handed else "lemonade"
    if _bounded_recall(provider):
        return "stored"
    return "environment" if env else None


def _key_hint(
    provider: str, key_source: Optional[str], lemond_env: bool = False
) -> Optional[str]:
    """The key's last characters, so the user can tell which key it is."""
    from gaia.connectors.credential_wait import CredentialStoreWaiting

    if key_source == "environment":
        # Lemonade's own environment may hold a different key than GAIA's.
        env = None if lemond_env else _env_key(provider)
        key = env[1] if env else None
    elif key_source not in ("stored", "lemonade"):
        return None
    else:
        try:
            key = _bounded_recall(provider)
        except CredentialStoreWaiting:
            return None
    if not key or len(key) < _MIN_KEY_LENGTH_FOR_HINT:
        return None
    return key[-_KEY_HINT_LENGTH:]


def _provider_view(provider: str, entry: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    from gaia.connectors.credential_wait import (
        CredentialStoreLocked,
        CredentialStoreWaiting,
    )
    from gaia.llm.cloud_keys import env_var_for

    view: Dict[str, Any] = {
        "id": provider,
        "name": _name(provider),
        "remote": provider != LOCAL,
        "privacy_notice": _privacy(provider),
        "custom": provider not in PROVIDER_IDS,
    }
    if provider == LOCAL:
        return view
    known_models = _known_models_active(provider)
    try:
        key_source, key_state, key_message = (
            _key_source(entry, provider, known_models),
            "read",
            None,
        )
    except CredentialStoreLocked as e:
        key_source, key_state, key_message = None, KEY_LOCKED, str(e)
    except CredentialStoreWaiting as e:
        # Unknown, not absent: the UI must not offer "Add your key" here.
        key_source, key_state, key_message = None, KEY_WAITING, str(e)
    env = _env_key(provider)
    lemond_env = bool(entry and entry.get("env_var_set"))
    from_gaia_env = bool(env) and key_source == "environment" and not lemond_env
    view.update(
        {
            "registered": entry is not None,
            "blocked": cloud_blocked(),
            "blocked_reason": (
                "Local only is on; turn it off in Settings to use cloud models."
                if cloud_blocked()
                else None
            ),
            "key_source": key_source,
            "key_hint": _key_hint(provider, key_source, lemond_env),
            "key_state": key_state,
            "key_message": key_message,
            "models_discovered": bool(entry and entry.get("models_discovered")),
            "known_models": known_models,
            "env_var": env[0] if from_gaia_env else env_var_for(provider),
            # GAIA handed this key over, so a key the user types can replace it.
            "key_from_gaia_env": from_gaia_env,
            "base_url": (entry.get("base_url") if entry else _saved_base_url(provider)),
        }
    )
    return view


def _saved_base_url(provider: str) -> Optional[str]:
    """The address saved for a provider the user added, else None."""
    from gaia.llm.cloud_providers import find

    entry = find(provider)
    return entry["base_url"] if entry else None


def check_gateway_reachable(base_url: Optional[str] = None) -> None:
    """Raise ``GatewayUnreachable`` unless the AMD gateway's host answers."""
    from gaia.llm.gateway import check_reachable

    check_reachable(base_url)


def _gateway_check_applies() -> bool:
    """A dial from this PC only says something when Lemonade, which sends the
    gateway's requests, runs here and no proxy carries this PC's traffic."""
    import urllib.request

    try:
        local = _is_local_url(_base_url())
    except ProviderError as e:
        # An unreadable Lemonade address is reported by the provider list itself.
        logger.info("Not checking the AMD gateway's network: %s", e)
        return False
    return local and not urllib.request.getproxies()


def _gateway_network(base_url: Optional[str]) -> Dict[str, Any]:
    """Whether the AMD gateway can be reached, and why not; ``None`` when unchecked."""
    from gaia.llm.gateway import GatewayUnreachable

    if not _gateway_check_applies():
        return {"reachable": None, "detail": None}
    try:
        check_gateway_reachable(base_url)
    except (GatewayUnreachable, ValueError) as e:
        return {"reachable": False, "detail": str(e)}
    return {"reachable": True, "detail": None}


def _with_network(view: Dict[str, Any]) -> Dict[str, Any]:
    """Say whether the AMD gateway can be reached, before anyone picks it."""
    view["network"] = _gateway_network(view.get("base_url"))
    return view


def _is_chat_model(model: Dict[str, Any]) -> bool:
    from gaia.installer.model_choice import NON_CHAT_LABELS

    labels = {str(label).lower() for label in model.get("labels") or []}
    if "single-turn" in labels:
        # FLM builds that answer one message at a time cannot hold a conversation.
        return False
    # ``chat`` wins: FLM omni models are labeled both ``chat`` and ``audio``.
    return "chat" in labels or not labels & NON_CHAT_LABELS


def _suggested_local_models() -> set:
    """Not-yet-downloaded local models still worth offering: the defaults."""
    from gaia.config import GaiaConfigError
    from gaia.llm.lemonade_client import DEFAULT_MODEL_LADDER

    from ..database import resolved_default_model

    try:
        default = resolved_default_model()
    except GaiaConfigError as e:
        # The active view reports the broken config; the list still shows the ladder.
        logger.warning("Listing models without the configured default: %s", e)
        default = DEFAULT_MODEL_LADDER[-1]
    return {m.lower() for m in (*DEFAULT_MODEL_LADDER, default)}


def _list_models(
    provider: str,
    *,
    offer_optional: bool = True,
    listed: Optional[List[Dict[str, Any]]] = None,
    hardware: Optional[Callable[[], Dict[str, Any]]] = None,
    health: Optional[Callable[[], Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Chat models for *provider*; *offer_optional* adds the optional ones that fit.

    *hardware* and *health* are server reads already under way.
    """
    from gaia.installer import model_choice
    from gaia.llm.backend_support import (
        model_experimental,
        npu_build_untested,
        recipe_untested,
    )
    from gaia.llm.lemonade_client import (
        _model_ids_match,
        catalog_context_window,
        find_model_requirement,
        runs_on_npu,
    )
    from gaia.llm.recommended_models import rank

    from ..spending import price_card

    if listed is None:
        listed = _lemonade_catalog()
    experimental, saved = (
        _untested_engines_offered() if provider == LOCAL else (True, [])
    )
    offered: List[str] = []
    hidden: Dict[str, str] = {}
    if provider == LOCAL:
        offered = [*_suggested_local_models()]
        if offer_optional:
            optional, hidden = _local_download_options(
                [str(m.get("id")) for m in listed if m.get("id")],
                experimental=experimental,
                keep=saved,
                hardware=hardware,
                version=health().get("version") if health else None,
            )
            offered += [*optional, *hidden]
    added = _added_models() if provider == LOCAL else []
    offered += [e["id"] for e in added]
    npu_kept = [*offered, *_last_local_model()]
    out: List[Dict[str, Any]] = []
    for m in listed:
        model_id = str(m.get("id") or "")
        if not model_id or not _is_chat_model(m):
            continue
        is_cloud = m.get("recipe") == "cloud" or bool(m.get("cloud_provider"))
        if provider == LOCAL:
            if is_cloud or not (
                m.get("downloaded")
                or any(_model_ids_match(model_id, o) for o in offered)
            ):
                continue
            # Only the NPU builds GAIA offers, or one the user already chose.
            if model_choice.withheld_npu_build(model_id, npu_kept):
                continue
            # Setup's rule: an untested engine only when asked for, or already chosen.
            if not model_choice.is_chat_catalog_entry(
                m,
                experimental=experimental
                or any(_model_ids_match(model_id, k) for k in saved),
            ):
                continue
        elif not model_id.startswith(f"{provider}."):
            continue
        ranked = rank(model_id)
        out.append(
            {
                "id": model_id,
                "context_length": catalog_context_window(m),
                "downloaded": bool(m.get("downloaded")) or is_cloud,
                "labels": list(m.get("labels") or []),
                "recipe": m.get("recipe"),
                "backend_untested": provider == LOCAL and recipe_untested(m),
                "experimental": provider == LOCAL and model_experimental(model_id),
                "size_gb": model_choice.download_size_gb(model_id, m.get("size")),
                "rank": ranked[0] if ranked else None,
                "note": ranked[1].note if ranked else None,
                "evidence": ranked[1].evidence if ranked else None,
                # List price per million tokens; None when unknown, never $0.
                "price": None if provider == LOCAL else price_card(model_id),
            }
        )
    # A custom model may need registration. The FLM and experimental
    # downloads below install the missing backend before the pull.
    for model_id in offered:
        unlisted = (
            model_id.startswith("user.") or runs_on_npu(model_id) or model_id in hidden
        )
        if unlisted and not any(_model_ids_match(model_id, m["id"]) for m in out):
            req = find_model_requirement(model_id)
            out.append(
                {
                    "id": model_id,
                    "context_length": None,
                    "downloaded": False,
                    "labels": [],
                    "recipe": (req.recipe if req else None)
                    or ("flm" if runs_on_npu(model_id) else None),
                    "backend_untested": npu_build_untested(model_id),
                    "experimental": model_experimental(model_id),
                    "size_gb": model_choice.download_size_gb(model_id, None),
                    "rank": None,
                    "note": None,
                    "evidence": None,
                    "price": None,
                }
            )
    for m in out:
        entry = next((e for e in added if _model_ids_match(e["id"], m["id"])), None)
        m["custom"] = entry is not None
        m["source_url"] = entry["source_url"] if entry else None
        if provider != LOCAL:
            # The bare model name, whatever the provider's prefix is.
            m["display_name"] = m["id"].split(".", 1)[1].rsplit("/", 1)[-1]
    if provider != LOCAL and out:
        from gaia.llm.gateway import GatewayError, GatewayState

        try:
            availability = GatewayState.load()
        except GatewayError as exc:
            logger.warning("Could not read cloud model availability: %s", exc)
        else:
            for m in out:
                entry = availability.unavailable(m["id"])
                if entry and entry.get("status") == 404:
                    m["provider_missing"] = True
    if provider == AMD:
        _rank_gateway_models(out)
    if provider == LOCAL:
        for m in out:
            m["support"] = model_choice.support_label(m["id"])
        order = _setup_chat_order()
        out.sort(
            key=lambda x: (
                x["support"] != "verified",
                next(
                    (i for i, o in enumerate(order) if _model_ids_match(x["id"], o)),
                    len(order),
                ),
                x["id"].lower(),
            )
        )
        return out
    out.sort(key=lambda x: (x["rank"] is None, x["rank"] or 0, x["id"].lower()))
    return out


def _setup_chat_order() -> List[str]:
    """GAIA's chat models in the order setup lists them, NPU ones included."""
    from gaia.llm.lemonade_client import NPU_OFFERED_MODELS
    from gaia.ui.setup_plan import _known_chat_models

    order = _known_chat_models()
    return [*order, *(m for m in NPU_OFFERED_MODELS if m not in order)]


def _model_entries(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The model entries of a ``/models`` answer; a malformed one is named, not a 500."""
    from .system import _catalog_entries

    try:
        return _catalog_entries(body)
    except ValueError as e:
        raise ProviderError(str(e)) from e


def _last_local_model() -> List[str]:
    """The model the user last switched to, as config.json remembers it."""
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        last = (GaiaConfig.load().last_model or "").strip()
    except GaiaConfigError as e:
        # The active view reports the broken config; the list still shows the rest.
        logger.warning("Listing models without the one last used: %s", e)
        return []
    return [last] if last else []


def _untested_engines_offered() -> Tuple[bool, List[str]]:
    """The Experimental backends switch, and the models the user already chose.

    An unreadable config.json offers neither: the active view reports it.
    """
    from gaia.config import GaiaConfigError
    from gaia.installer import model_choice
    from gaia.llm.backend_support import experimental_backends_on

    try:
        return experimental_backends_on(), model_choice.saved_chat_models()
    except GaiaConfigError as e:
        logger.warning("Listing only tested engines: %s", e)
        return False, []


def _added_models() -> List[Dict[str, Any]]:
    """Models the user added from a link; none when config.json can't be read."""
    from gaia.config import GaiaConfigError
    from gaia.llm.custom_models import list_custom_models

    try:
        return list_custom_models()
    except GaiaConfigError as e:
        # The active view reports the broken config; the list still shows the rest.
        logger.warning("Listing models without the ones you added: %s", e)
        return []


def _local_download_options(
    listed: List[str],
    *,
    experimental: bool,
    keep: List[str],
    version: Optional[str],
    hardware: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Tuple[List[str], Dict[str, str]]:
    """Optional models that fit and built-ins hidden until engine installation.
    *listed* is the ids Lemonade lists; an untested NPU build also needs
    *experimental* (the Experimental backends switch) or to be in *keep*."""
    from gaia.llm.lemonade_client import (
        hidden_engine_models,
        optional_chat_models_that_fit,
    )
    from gaia.llm.model_fit import ModelFitError, capacity_from_system_info

    try:
        info = (hardware or _read_hardware)()
        capacity = capacity_from_system_info(info)
    except (ModelFitError, ProviderError) as e:
        # Not offering what may not fit; downloaded models still list.
        logger.warning("Not offering optional local models: %s", e)
        return [], {}
    optional = optional_chat_models_that_fit(
        capacity, listed, experimental=experimental, keep=keep
    )
    hidden = hidden_engine_models(info, version)
    # GAIA does not install backends on the user's own server.
    if hidden and _uses_users_server():
        hidden = {}
    return optional, hidden


def _rank_gateway_models(models: List[Dict[str, Any]]) -> None:
    """Rank AMD gateway models by ``gateway.PREFERRED_MODEL_HINTS``.

    The recommendation table covers Fireworks only, so without this every
    gateway model is unranked and setup auto-picks whichever sorts first.
    """
    from gaia.llm.gateway import PREFERRED_MODEL_HINTS, preference_rank

    preferred = sorted(
        (m for m in models if preference_rank(m["id"]) < len(PREFERRED_MODEL_HINTS)),
        key=lambda m: (preference_rank(m["id"]), m["id"].lower()),
    )
    for i, m in enumerate(preferred, start=1):
        m["rank"] = i
        m["note"] = "recommended"


def provider_of(model_id: str) -> str:
    """The provider a model id belongs to; its prefix wins, as in the TUI."""
    from gaia.config import GaiaConfigError

    prefix = model_id.split(".", 1)[0] if "." in model_id else ""
    if prefix in BUILT_IN_CLOUD or not prefix:
        return prefix or LOCAL
    try:
        return prefix if prefix in _added_ids() else LOCAL
    except GaiaConfigError as e:
        # config.json errors are reported where it is read; naming a model must not fail on it.
        logger.warning("Classifying %s without added providers: %s", model_id, e)
        return LOCAL


def cloud_provider_name(model_id: str) -> Optional[str]:
    """Who answers cloud *model_id*, or None for a local one.

    Also names a provider GAIA only learned from Lemonade's model list.
    """
    from .._chat_helpers import _ui_cloud_provider

    provider = provider_of(model_id)
    if provider != LOCAL:
        return _name(provider)
    cloud = _ui_cloud_provider(model_id)
    return _name(cloud) if cloud else None


def is_local_model(model_id: str) -> bool:
    """Whether *model_id* is known to run on this PC; False when GAIA can't tell."""
    from gaia.llm.model_origin import model_place

    return is_hybrid_model(model_id) or model_place(model_id) == "local"


def _saved_provider(model_id: str) -> Optional[str]:
    """What ``last_provider`` records for *model_id*; None when GAIA can't tell."""
    from .._chat_helpers import _ui_cloud_provider

    if is_hybrid_model(model_id):
        return LOCAL
    return _ui_cloud_provider(model_id) or (LOCAL if is_local_model(model_id) else None)


def _is_cloud_model(model_id: str) -> bool:
    """Whether *model_id* is a cloud model, asking Lemonade's list when only it can say.

    Right after a restart nothing has taught the in-memory cloud check yet.

    Raises:
        ProviderError: the list was needed and couldn't be read.
    """
    from gaia.llm.lemonade_client import find_model_requirement, may_be_cloud_model

    if cloud_provider_name(model_id) is not None:
        return True
    if not may_be_cloud_model(model_id) or find_model_requirement(model_id) is not None:
        return False
    return _listed_as_cloud(model_id)


def _learn_cloud_models(model_id: str) -> None:
    """Teach the in-memory cloud check about *model_id* before it is shown."""
    try:
        _is_cloud_model(model_id)
    except ProviderError as e:
        logger.info("Could not tell whether %s is a cloud model: %s", model_id, e)


def _is_cloud(model_id: str) -> bool:
    """True when a cloud provider answers *model_id*, reading Lemonade's list if needed."""
    _learn_cloud_models(model_id)
    return cloud_provider_name(model_id) is not None


def model_label(model_id: str) -> str:
    cloud = cloud_provider_name(model_id)
    if cloud is None:
        return f"{model_id} · local" if is_local_model(model_id) else model_id
    return f"{display_name(model_id)} · {cloud}"


def display_name(model_id: str) -> str:
    """The name a person reads: friendly for local models, bare for cloud ones."""
    from ..local_models import friendly_name

    if is_hybrid_model(model_id):
        return "Hybrid"
    if cloud_provider_name(model_id) is None:
        return friendly_name(model_id) if is_local_model(model_id) else model_id
    return model_id.split(".", 1)[1].rsplit("/", 1)[-1]


def _active_view(db: ChatDatabase) -> Dict[str, Any]:
    from gaia.config import GaiaConfigError

    from ..database import resolved_default_model

    chosen = (db.get_setting("custom_model") or "").strip()
    try:
        # The model a new chat starts on, so the chip never names another.
        model = chosen or resolved_default_model()
        _learn_cloud_models(model)
        cloud = cloud_provider_name(model)
    except (GaiaConfigError, HybridConfigError) as e:
        # A new chat cannot start either; say why rather than name a model.
        return {
            "provider": LOCAL,
            "model": None,
            "display_name": None,
            "label": None,
            "remote": False,
            "provider_name": None,
            "is_default": True,
            "config_error": str(e),
            "place": None,
        }
    return {
        # The provider tab; ``local`` for a cloud provider GAIA has no tab for.
        "provider": provider_of(model),
        "model": model,
        "display_name": display_name(model),
        "label": model_label(model),
        "remote": cloud is not None,
        "provider_name": cloud,
        "is_default": not chosen,
        "config_error": None,
        # None when GAIA can't tell; ``remote`` alone would read as local.
        "place": "cloud" if cloud else "local" if is_local_model(model) else None,
        **_new_chat_location(model, chosen or None),
    }


def _new_chat_location(model: str, custom_model: Optional[str]) -> Dict[str, Any]:
    """Where a new chat would be answered, by the rule session locations use.

    Lets the chip say "Local" before the first chat exists, from the backend.
    """
    from .._chat_helpers import session_inference_location
    from ..warmup import NEW_CHAT_AGENT

    loc = session_inference_location(
        {"agent_type": NEW_CHAT_AGENT, "model": model}, custom_model
    )
    if loc is None:
        return {"inference_remote": None, "inference_description": None}
    return {
        "inference_remote": loc.remote,
        "inference_description": loc.notice() if loc.model else None,
    }


# ── Last-model memory (#4497) ──────────────────────────────────────────────


def _write_config_keys(values: Dict[str, Any]) -> None:
    """Save *values* to ``config.json`` under its lock, keeping every other key."""
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        GaiaConfig.save_keys(values)
    except GaiaConfigError as e:
        raise ProviderError(
            f"The model choice was not saved: {e} Then pick the model again.",
            500,
        ) from e


# Keep changes to the active model and the saved pick together. Local only
# may call select_model and a pick clears the restore notice in the same worker.
model_choice_lock = threading.RLock()
_restore_result: Optional[Dict[str, Any]] = None

#: How long a key Lemonade holds may go without listed models before it counts as broken.
KEY_SETTLE_SECONDS = 15.0
_key_settle_started: Dict[str, float] = {}


class _ServerNotReady(Exception):
    """The model server is not answering yet; the question can be asked again."""


def _key_still_settling(provider: str) -> bool:
    """True while Lemonade holds *provider*'s key and has not listed its models yet.

    Lemonade stores a key before the provider answers with its models, so a
    restore that lands in between would call a good key broken.
    """
    entry = _cloud_entry(provider) or {}
    held = entry.get("env_var_set") or entry.get("runtime_key_set")
    if not held or entry.get("models_discovered"):
        _key_settle_started.pop(provider, None)
        return False
    started = _key_settle_started.setdefault(provider, time.monotonic())
    return time.monotonic() - started < KEY_SETTLE_SECONDS


def _listed_as_cloud(model_id: str) -> bool:
    """True when the model server's own list has *model_id* as a cloud model.

    Reads the list, which also teaches the in-memory cloud check every other
    part of the UI classifies by.
    """
    from gaia.llm.lemonade_client import (
        CLOUD_RECIPE,
        _model_ids_match,
        record_cloud_models,
    )

    status, body = _lemonade("GET", "models?show_all=true")
    if status >= 400:
        raise ProviderError(
            f"Lemonade answered /models with HTTP {status}. {APP_RESTART_HINT}"
        )
    record_cloud_models(body)
    # Match as the server does (case, ``user.`` prefix), or a retyped id slips by.
    entries = body.get("data") if isinstance(body, dict) else None
    return any(
        isinstance(e, dict)
        and e.get("recipe") == CLOUD_RECIPE
        and _model_ids_match(e.get("id"), model_id)
        for e in entries or []
    )


# Reasons the Agent UI words itself, keyed by the code it reads.
_LOCAL_ONLY = "Local only is on, so cloud models can't run"
_NO_KEY = "it has no working key"
_NOT_LISTED = "the model is no longer listed"
_NOT_DOWNLOADED = "the model is not downloaded"
_PROVIDER_GONE = "its provider isn't connected any more"
_NOT_OFFERED = "its provider no longer offers it"
_NOT_FOUND = "GAIA can't find it"
_REASON_CODES = {
    _PROVIDER_GONE: "provider_gone",
    _NOT_OFFERED: "not_offered",
    _NOT_FOUND: "not_found",
    _LOCAL_ONLY: "local_only",
    _NO_KEY: "no_key",
    _NOT_LISTED: "not_listed",
    _NOT_DOWNLOADED: "not_downloaded",
}


def _why_lost(model_id: str, fresh: bool = False) -> Optional[str]:
    """Why *model_id* is gone from the model server, or None when it isn't.

    A model known to run on this PC is never lost, only not downloaded. The
    server's list is read when memory doesn't settle it, or when *fresh*.

    Raises:
        ProviderError: the list couldn't be read, or isn't filled in yet.
    """
    from gaia.llm import lemonade_client
    from gaia.llm.model_origin import provider_prefix
    from gaia.run_modes import same_model

    from .._chat_helpers import _ui_cloud_provider

    if is_hybrid_model(model_id) or _known_local_without_catalog(model_id):
        return None
    if provider_prefix(model_id) is None:
        return None

    def siblings() -> List[str]:
        prefix = f"{provider_prefix(model_id)}."
        return [m for m in lemonade_client._CLOUD_MODELS if m.startswith(prefix)]

    def offered() -> bool:
        return any(same_model(m, model_id) for m in siblings())

    if not fresh and offered():
        return None
    managed = provider_of(model_id) != LOCAL
    if managed and (offered() or not siblings()):
        # Set up in GAIA and listing nothing: it needs its key, it isn't gone.
        return None
    if _listed_as_cloud(model_id) or offered():
        return None
    if siblings():
        return _NOT_OFFERED
    provider = _ui_cloud_provider(model_id)
    if provider is None:
        return None if is_local_model(model_id) else _NOT_FOUND
    if _key_still_settling(provider):
        raise ProviderError(f"{_name(provider)} hasn't listed its models yet", 503)
    return None if managed else _PROVIDER_GONE


def lost_model_text(model_id: str, reason: str) -> str:
    """What happened to a model :func:`_why_lost` gave *reason* for, and the next step."""
    name, provider = display_name(model_id), cloud_provider_name(model_id)
    if reason == _PROVIDER_GONE and cloud_blocked():
        return (
            f"{provider} isn't connected any more, so {name} can't run, and Local "
            "only is on. Pick a model on this PC."
        )
    if reason == _PROVIDER_GONE:
        return (
            f"{provider} isn't connected any more, so {name} can't run. "
            f"Reconnect {provider}, or pick another model."
        )
    if reason == _NOT_OFFERED:
        return f"{provider} no longer offers {name}. Pick another model."
    return (
        f"GAIA can't find {name}. Its cloud provider may not be connected any "
        "more, or the model was removed from this PC. Pick another model."
    )


def lost_model(
    model_id: Optional[str], fresh: bool = False
) -> Optional[Dict[str, Any]]:
    """What to tell the user about a model that is gone, or None while it isn't.

    None too while the model server can't say.
    """
    if not model_id:
        return None
    try:
        reason = _why_lost(model_id, fresh)
    except ProviderError as e:
        logger.info("Could not tell whether %s is still there: %s", model_id, e)
        return None
    if reason is None:
        return None
    code = _REASON_CODES[reason]
    if reason == _PROVIDER_GONE and cloud_blocked():
        code = "provider_gone_local_only"
    return {
        "reason_code": code,
        "message": lost_model_text(model_id, reason),
        "name": display_name(model_id),
        "provider_name": cloud_provider_name(model_id),
    }


def _adopt_cloud_answers(db: ChatDatabase) -> None:
    """Learn from the chat history which providers answered here.

    Older versions saved ``last_provider: local`` for a provider only the model
    server knew, so a ``last_model`` the history shows was a cloud one is put right.
    """
    from gaia.config import GaiaConfig
    from gaia.llm.model_origin import recorded_cloud_provider, remember_cloud_answers

    remember_cloud_answers(db.cloud_answer_providers())
    config = GaiaConfig.load()
    if config.last_provider in (None, LOCAL):
        provider = recorded_cloud_provider((config.last_model or "").strip())
        if provider:
            GaiaConfig.save_keys({"last_provider": provider})


def _check_model_available(model_id: str) -> Optional[str]:
    """None when *model_id* can run now, else why not.

    Raises :class:`_ServerNotReady` while the local model server is still
    starting, which is not an answer about the model.
    """
    from gaia.llm.cloud_keys import CloudKeyError, ensure_authenticated

    provider = provider_of(model_id)
    cloud = _is_cloud(model_id)
    if cloud and cloud_blocked():
        return _LOCAL_ONLY
    try:
        if provider == LOCAL:
            lost = _why_lost(model_id)
            if lost:
                return lost
        if cloud and provider == LOCAL:
            # A provider GAIA has no tab for: Lemonade listed it and relays it.
            return None
        if provider != LOCAL:
            base_url = _base_url()
            _require_loopback(base_url)
            entry = _cloud_entry(provider)
            # The restore can run before /api/providers registers Fireworks.
            if entry is None and _needs_key(
                provider, entry, _key_source(entry, provider)
            ):
                _register_on_gaias_server(provider, base_url)
            if not ensure_authenticated(provider, recall=lambda: _usable_key(provider)):
                if _key_still_settling(provider):
                    raise _ServerNotReady(
                        f"{_name(provider)} hasn't listed its models yet; "
                        "try again in a few seconds"
                    )
                return _NO_KEY
        models = _list_models(provider)
        found = _listed(models, model_id)
        if found is None:
            # The local list leaves out cloud entries from a provider with no tab.
            if provider == LOCAL and _listed_as_cloud(model_id):
                if cloud_blocked():
                    return _LOCAL_ONLY
                return None
            return _NOT_LISTED if provider == LOCAL else _NOT_OFFERED
        if provider != LOCAL:
            return None
        if not found["downloaded"]:
            return _NOT_DOWNLOADED
        # Refuse only what nothing here can run; a memory estimate stays a caveat.
        return _local_unavailable(models, model_id)
    except ProviderError as e:
        if e.status == 503 or isinstance(e, _ModelListFailed):
            raise _ServerNotReady(str(e)) from e
        # Callers end the sentence themselves.
        return str(e).rstrip(".")
    except CloudKeyError as e:
        if "not reachable" in str(e):
            raise _ServerNotReady(str(e)) from e
        return str(e)
    except requests.RequestException as e:
        return str(e)


#: ``moved_from``/``moved_to`` names once this run moved a retired choice.
_retired_move: Dict[str, str] = {}


def _move_retired_choice(db: ChatDatabase) -> None:
    """Move saved choices off a model its provider is removing."""
    from gaia.config import GaiaConfig
    from gaia.llm.retired_models import FIREWORKS_PATH, RETIRED_MODELS, replacement

    try:
        moved = GaiaConfig.move_retired_models()
    except OSError as e:
        # Every load of the config already reads the replacement.
        logger.warning("Could not save the replacement for a retired model: %s", e)
        moved = []
    for key in ("custom_model", PICKED_MODEL_SETTING):
        old = db.get_setting(key) or ""
        if replacement(old) != old:
            db.set_setting(key, replacement(old))
            moved.append((old, replacement(old)))
    for old, new in RETIRED_MODELS.items():
        db.replace_session_model(old, new)
        db.replace_session_model(old.replace("fireworks.", FIREWORKS_PATH, 1), new)
    if moved:
        old, new = moved[0]
        logger.info("Moved the saved model from %s to %s, which replaces it", old, new)
        _retired_move.update(moved_from=_bare(old), moved_to=_bare(new))


def _bare(model_id: str) -> str:
    return model_id.partition(".")[2].rsplit("/", 1)[-1]


#: The model itself is gone, so chat stops on it until the user picks another.
_GONE = (_PROVIDER_GONE, _NOT_OFFERED, _NOT_FOUND, _NOT_LISTED, _NOT_DOWNLOADED)


def _use_last_model(db: ChatDatabase, last: str) -> None:
    """Make *last*, the user's newest pick, the model the app names and runs."""
    if custom_model_override(db) is None:
        # Picked elsewhere (the TUI): it is the pick, not a Custom model ID.
        db.set_setting(PICKED_MODEL_SETTING, last)
    db.set_setting("custom_model", last)


def restore_last_model(db: ChatDatabase, load: bool = True) -> Dict[str, Any]:
    """Apply ``last_model`` from config.json once per backend run.

    Never runs a different model quietly: when the saved one is gone it still
    becomes the active one, so messages are refused until the user picks. The
    result says why. A restore that changes the model loads it, unless *load*
    is False (start-up loads it itself).
    """
    global _restore_result
    with model_choice_lock:
        # A cloud model can start working later (a key arrives); check it again.
        if _restore_result is not None and not _restore_result.get("retry"):
            return _restore_result
        from gaia.config import GaiaConfig, GaiaConfigError

        last = ""
        try:
            from . import harness as features

            _move_retired_choice(db)
            # The model server may only now be up: the text-only build can register.
            features.settle(free_models=False, db=db)
            _adopt_cloud_answers(db)
            last = (GaiaConfig.load().last_model or "").strip()
        except (GaiaConfigError, ValueError) as e:
            _restore_result = {
                "status": "failed",
                "message": f"Your last model was not restored: {e}. Pick a model.",
                "model": model_label(last) if last else None,
                "reason": str(e),
                "reason_code": "config_error",
                "model_id": last or None,
            }
            return _restore_result
        if not last:
            _restore_result = {"status": "none", "message": None}
            return _restore_result
        from gaia.connectors.credential_wait import CredentialStoreWaiting

        try:
            reason = _check_model_available(last)
        except (_ServerNotReady, CredentialStoreWaiting):
            # Not cached: the UI asks again once the server is up or the OS answers.
            return {"status": "pending", "message": None}
        except GaiaConfigError as e:
            _restore_result = {
                "status": "failed",
                "message": f"Your last model was not restored: {e}. Pick a model.",
                "model": model_label(last),
                "reason": str(e),
                "reason_code": "config_error",
                "model_id": last,
            }
            return _restore_result
        if reason is None:
            from gaia.llm.lemonade_client import (
                _model_ids_match,
                resolve_default_chat_model,
            )

            current = (db.get_setting("custom_model") or "").strip()
            unchanged = _model_ids_match(last, current or resolve_default_chat_model())
            _use_last_model(db, last)
            if load and not unchanged and provider_of(last) == LOCAL:
                from gaia.ui import warmup

                # Start-up may have loaded the model this replaces.
                warmup.request_warm_up("restored model", fresh=True, model=last)
            _restore_result = {
                "status": "restored",
                # Nothing to announce when the model was going to run anyway.
                "message": None if unchanged else "Restored your last model.",
            }
        else:
            if reason in _GONE:
                if (GaiaConfig.load().last_model or "").strip() != last:
                    # Another model was picked during the check; look at that one.
                    return {"status": "pending", "message": None}
                _use_last_model(db, last)
            label = model_label(last)
            _restore_result = {
                "status": "failed",
                "message": (
                    lost_model_text(last, reason)
                    if reason in (_PROVIDER_GONE, _NOT_OFFERED, _NOT_FOUND)
                    else f"Couldn't restore your last model, {label}: {reason}. "
                    "Pick a model to continue."
                ),
                "model": label,
                "reason": reason,
                "reason_code": _REASON_CODES.get(reason),
                "retry": not is_local_model(last) and not cloud_blocked(),
                "model_id": last,
            }
        return _restore_result


def reset_restore_state() -> None:
    """Forget the once-per-run restore result. Tests only."""
    global _restore_result
    _retired_move.clear()
    with model_choice_lock:
        _restore_result = None
        _key_settle_started.clear()
        _pending_context_reload.clear()


# ── Response shapes ────────────────────────────────────────────────────────

_Number = Union[int, float]
# Built-ins plus any OpenAI-compatible provider the user added.
_ProviderId = str


class ProviderNetwork(WireModel):
    """Whether the AMD gateway's host can be reached; None when not checked."""

    reachable: Optional[bool]
    detail: Optional[str]


class ProviderView(WireModel):
    """A provider and its connection state; Local carries only the first four fields."""

    id: _ProviderId
    name: str
    remote: bool
    privacy_notice: str
    registered: Optional[bool] = None
    blocked: Optional[bool] = None
    blocked_reason: Optional[str] = None
    key_source: Optional[Literal["stored", "environment", "lemonade"]] = None
    key_hint: Optional[str] = None
    key_state: Optional[Literal["read", KEY_WAITING, KEY_LOCKED]] = None
    key_message: Optional[str] = None
    models_discovered: Optional[bool] = None
    known_models: Optional[bool] = None
    env_var: Optional[str] = None
    key_from_gaia_env: Optional[bool] = None
    base_url: Optional[str] = None
    error: Optional[str] = None
    network: Optional[ProviderNetwork] = None


class ProviderActiveView(WireModel):
    """The model new turns run, and where a new chat would be answered."""

    provider: _ProviderId
    model: Optional[str]
    display_name: Optional[str]
    label: Optional[str]
    remote: bool
    provider_name: Optional[str]
    is_default: bool
    config_error: Optional[str]
    place: Optional[Literal["local", "cloud"]] = None
    inference_remote: Optional[bool] = None
    inference_description: Optional[str] = None


class ProviderListResponse(WireModel):
    """Every provider with its connection state, and the active model."""

    providers: List[ProviderView]
    active: ProviderActiveView
    lemonade_error: Optional[str]


class ProviderRestoreNotice(WireModel):
    """Whether last run's model was restored; ``retry`` is set only on a failure."""

    status: Literal["failed", "none", "restored", "pending"]
    message: Optional[str]
    retry: Optional[bool] = None
    #: Set when the saved model is being retired and GAIA moved to another.
    moved_from: Optional[str] = None
    moved_to: Optional[str] = None


class LostModel(WireModel):
    """Why the active model is gone, worded for the user; the UI translates by code."""

    reason_code: Literal[
        "provider_gone", "provider_gone_local_only", "not_offered", "not_found"
    ]
    message: str
    name: str
    provider_name: Optional[str]


class ActiveModelResponse(ProviderActiveView):
    """The active model, whether it is downloaded, and the restore notice."""

    is_custom: bool = False
    downloaded: Optional[bool]
    lost: Optional[LostModel]
    restore: ProviderRestoreNotice


class ProviderConnectResponse(ProviderView):
    """The connected provider, and whether its key was kept."""

    remembered: bool
    remember_error: Optional[str]


class ProviderKeyForgotten(WireModel):
    """Whether a stored key was removed."""

    removed: bool


class ProviderKeyStoreRetry(WireModel):
    """Acknowledges that the next key read may ask the OS again."""

    retrying: bool


class ProviderPlacement(WireModel):
    """Device and backend a model runs on, reported or expected."""

    device: Optional[str]
    backend: Optional[str]
    label: Optional[str]
    source: Optional[Literal["reported", "expected"]]
    warning: Optional[str]


class ProviderNpuProblem(WireModel):
    """Something that keeps the NPU from running a model, and its fix."""

    code: str
    title: str
    fix: str
    params: Dict[str, str]


class ProviderModelEntry(WireModel):
    """A chat model; the local-only fields are absent from cloud lists."""

    id: str
    context_length: Optional[int]
    downloaded: bool
    labels: List[str]
    recipe: Optional[str]
    size_gb: Optional[_Number]
    rank: Optional[int]
    note: Optional[str]
    evidence: Optional[str]
    price: Optional[PriceCard]
    custom: bool
    source_url: Optional[str]
    # A provider still lists this model after returning 404. It can be retried.
    provider_missing: bool = False
    display_name: Optional[str] = None
    state: Optional[Literal[LOADED, DOWNLOADED, NOT_DOWNLOADED]] = None
    placement: Optional[ProviderPlacement] = None
    fits: Optional[bool] = None
    available: Optional[bool] = None
    unavailable_reason: Optional[str] = None
    npu_problems: Optional[List[ProviderNpuProblem]] = None
    tokens_per_second: Optional[float] = None
    download_progress: Optional[DownloadProgress] = None


class ProviderModelsResponse(WireModel):
    """A provider's chat models; ``blocked`` marks cloud under Local only, and the
    memory fields come with the local list."""

    provider: _ProviderId
    models: List[ProviderModelEntry]
    blocked: Optional[bool] = None
    blocked_reason: Optional[str] = None
    memory_gb: Optional[float] = None
    capacity_gb: Optional[float] = None
    memory_source: Optional[str] = None
    capacity_error: Optional[str] = None


class LocalContextView(WireModel):
    """The context sizes a model may use on this PC, and the one in force."""

    model: str
    display_name: str
    chosen: Optional[int]
    automatic: int
    min: Optional[int]
    max_fit: Optional[int]
    options: List[int]
    loaded_ctx: Optional[int]
    memory_source: str
    note: Optional[str]


class LocalContextReload(WireModel):
    """Whether saving a size reloaded the loaded model, and why not."""

    started: bool
    reason: Optional[
        Literal["already_loaded", "not_gaias_server", "warm_up", "busy", "restarting"]
    ]


class LocalContextResponse(LocalContextView):
    """The saved context view; ``reload`` is None when the model isn't loaded."""

    reload: Optional[LocalContextReload]


class CustomModelCheck(WireModel):
    """One thing verified about a pasted link."""

    id: str
    label: str
    ok: bool
    detail: str


class CustomModelVariant(WireModel):
    """One quantization of a pasted model and whether it fits."""

    quant: str
    file: str
    size_gb: float
    fits: bool
    reason: Optional[str]


class CustomModelReport(WireModel):
    """What checking a pasted link found; the model fields are set once it is read."""

    ok: bool
    url: str
    checks: List[CustomModelCheck]
    warnings: List[str]
    variants: List[CustomModelVariant]
    error: Optional[str]
    repo: Optional[str] = None
    llamacpp_version: Optional[str] = None
    flm_version: Optional[str] = None
    architecture: Optional[str] = None
    model_id: Optional[str] = None
    display_name: Optional[str] = None
    quant: Optional[str] = None
    file: Optional[str] = None
    checkpoint: Optional[str] = None
    recipe: Optional[str] = None
    mmproj: Optional[str] = None
    vision: Optional[bool] = None
    reasoning: Optional[bool] = None
    tool_calling: Optional[bool] = None
    size_gb: Optional[_Number] = None
    context_length: Optional[int] = None


class CustomModelEntry(WireModel):
    """A model the user added from a link, as saved in config.json."""

    id: str
    display_name: str
    checkpoint: str
    recipe: str
    mmproj: Optional[str]
    vision: bool
    reasoning: bool
    tool_calling: bool
    size_gb: Optional[_Number]
    architecture: Optional[str]
    context_length: Optional[int]
    source_url: str
    added_at: int


class CustomModelAdded(WireModel):
    """The saved model and the check that passed it."""

    model: CustomModelEntry
    report: CustomModelReport


class CustomModelRemoved(WireModel):
    """The removed model, and the config keys that pointed at it and were cleared."""

    removed: str
    display_name: str
    cleared: List[Literal["default_model", "last_model"]]


class LocalMemoryView(WireModel):
    """Total and free memory of the pool models load into, and this model's share."""

    source: str
    total_gb: float
    free_gb: Optional[float]
    model_gb: Optional[float]


class LocalStatusResponse(WireModel):
    """Live state of the local model server and its chat model."""

    state: Literal["stopped", "idle", "warming", "loaded"]
    active_model: Optional[str]
    active_display_name: Optional[str]
    active_remote: bool
    model: Optional[str]
    display_name: Optional[str]
    placement: Optional[ProviderPlacement]
    ctx_size: Optional[int]
    memory: Optional[LocalMemoryView]
    memory_error: Optional[str]
    error: Optional[str]
    error_detail: Optional[str]
    base_url: Optional[str]
    owner: Optional[Literal["gaia", "user", "remote"]]
    busy: bool
    busy_reason: Optional[Literal["warm_up", "request"]]
    restarting: bool
    restart_error: Optional[str]


class LocalRestartResponse(WireModel):
    """A restart was started, and whether it also starts the stopped server."""

    status: Literal["restarting"]
    model: str
    starting_server: bool


# ── Routes ─────────────────────────────────────────────────────────────────


OS_PROMPT_WAITING = "os_prompt_waiting"
# A keyed cloud provider listed no models; Lemonade can't say if the key or the provider failed.
CLOUD_NO_MODELS = "cloud_no_models"


def _raise(e: ProviderError) -> None:
    detail: Any = surface_wording(str(e), "agent_ui")
    if e.waiting:
        detail = {"status": OS_PROMPT_WAITING, "message": detail}
    elif e.reason:
        detail = {"status": e.reason, "message": detail}
    raise HTTPException(status_code=e.status, detail=detail) from e


def _known(provider: str) -> None:
    from gaia.config import GaiaConfigError

    if provider in PROVIDER_IDS:
        return
    try:
        known = _provider_ids()
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    if provider not in known:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown provider {provider!r}. Known: {', '.join(known)}.",
        )


# Re-sends a stored key to Lemonade, so a cross-site GET must not reach it.
@router.get(
    "/api/providers",
    dependencies=[Depends(require_ui_header), Depends(refuse_on_device_listener)],
    response_model=ProviderListResponse,
    response_model_exclude_unset=True,
)
def list_providers(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """Every provider with its connection state, and the active model."""
    from gaia.connectors.credential_wait import (
        CredentialStoreLocked,
        CredentialStoreWaiting,
    )
    from gaia.llm.cloud_keys import CloudKeyError, ensure_authenticated

    providers = [_provider_view(LOCAL, None)]
    lemonade_error = None
    cloud_ids = _cloud_ids()
    try:
        # /system-info can take seconds, so one answer serves every provider.
        entries = _cloud_entries()
        for provider in cloud_ids:
            entry = entries.get(provider)
            view = _provider_view(provider, entry)
            # Hand a kept or environment key to a Lemonade that lacks it.
            if _needs_key(provider, entry, view["key_source"]):
                try:
                    base_url = _base_url()
                    _require_loopback(base_url)
                    if entry is None:
                        _register_on_gaias_server(provider, base_url)
                    found = ensure_authenticated(
                        provider, recall=lambda p=provider: _usable_key(p)
                    )
                    view = _provider_view(provider, _cloud_entry(provider))
                    if not found:
                        view["error"] = _no_models_message(provider, view)
                except CredentialStoreWaiting as e:
                    locked = isinstance(e, CredentialStoreLocked)
                    view.update(
                        key_source=None,
                        key_state=KEY_LOCKED if locked else KEY_WAITING,
                        key_message=str(e),
                    )
                except (ProviderError, CloudKeyError, requests.RequestException) as e:
                    view["error"] = str(e)
            providers.append(view)
    except ProviderError as e:
        lemonade_error = str(e)
        listed = {view["id"] for view in providers}
        providers += [_provider_view(p, None) for p in cloud_ids if p not in listed]
    providers = [_with_network(v) if v["id"] == AMD else v for v in providers]
    return {
        "providers": providers,
        "active": _active_view(db),
        "lemonade_error": lemonade_error,
    }


class ProviderSummaryNetwork(BaseModel):
    """``reachable`` is None when the check doesn't apply to this PC."""

    reachable: Optional[bool]


class ProviderSummary(BaseModel):
    """A provider as a paired device may see it: no key, key hint or address."""

    id: str
    name: str
    remote: bool
    privacy_notice: str
    #: Lemonade has it registered and it lists models; always true for local.
    configured: bool
    #: Local only is on, so this cloud provider can't be used.
    blocked: bool
    #: AMD only: whether its gateway answers; no detail, which can name the address.
    network: Optional[ProviderSummaryNetwork] = None


class ProviderSummaryList(BaseModel):
    providers: List[ProviderSummary]
    #: Set when Lemonade could not be read; cloud providers then show unconfigured.
    lemonade_error: Optional[str] = None


@router.get(
    "/api/providers/list",
    response_model=ProviderSummaryList,
    dependencies=[Depends(require_ui_header)],
)
def list_provider_summaries() -> Dict[str, Any]:
    """Every provider and whether it is set up, with no key or address."""
    entries: Dict[str, Dict[str, Any]] = {}
    lemonade_error = None
    try:
        entries = _cloud_entries()
    except ProviderError as e:
        lemonade_error = str(e)
    blocked = cloud_blocked()
    summaries = []
    for provider in PROVIDER_IDS:
        entry = entries.get(provider)
        summaries.append(
            {
                "id": provider,
                "name": _NAMES[provider],
                "remote": provider != LOCAL,
                "privacy_notice": _PRIVACY[provider],
                "configured": provider == LOCAL
                or bool(entry and entry.get("models_discovered")),
                "blocked": provider != LOCAL and blocked,
                "network": (
                    {
                        "reachable": _gateway_network(
                            entry.get("base_url") if entry else None
                        )["reachable"]
                    }
                    if provider == AMD
                    else None
                ),
            }
        )
    return {"providers": summaries, "lemonade_error": lemonade_error}


def _needs_key(
    provider: str, entry: Optional[Dict[str, Any]], key_source: Optional[str]
) -> bool:
    """Whether GAIA should hand Lemonade a key it has, registering Fireworks first."""
    # Listing providers must remain read-only under Local only: in particular,
    # it must not replay a saved key merely because Lemonade lost its entry.
    if cloud_blocked():
        return False
    if key_source not in ("stored", "environment"):
        return False
    if entry is None:
        # Fireworks and added providers have an address GAIA can register on its own.
        return provider != AMD and not cloud_blocked()
    if entry.get("env_var_set"):
        # Lemonade's own environment is authoritative for that server.
        return False
    if entry.get("runtime_key_set"):
        env = _env_key(provider)
        return bool(env) and _HANDED_ENV_KEYS.get(provider) != env[1]
    return True


def _no_models_message(provider: str, view: Dict[str, Any]) -> str:
    source = (
        f"The key in {view['env_var']}"
        if view.get("key_source") == "environment"
        else "Your saved key"
    )
    return (
        f"{source} reached {_name(provider)}, but no models were found. "
        "Select Reconnect to check it again, or replace the key."
    )


def _register_on_gaias_server(provider: str, base_url: str) -> None:
    from gaia.llm.cloud_keys import users_server_provider_message
    from gaia.llm.lemonade_choice import (
        is_users_server,
        provider_allowed_on_users_server,
    )

    if is_users_server(base_url) and not provider_allowed_on_users_server(provider):
        raise ProviderError(users_server_provider_message(base_url, provider), 409)
    _install(provider, ConnectRequest())


def _install(provider: str, body: "ConnectRequest") -> None:
    """Register *provider* as a cloud backend in Lemonade."""
    status, result = _lemonade(
        "POST",
        "install",
        {
            "backend": "cloud",
            "provider": provider,
            "wire_format": "openai",
            **_registration(provider, body),
        },
    )
    if status >= 400:
        raise _cloud_error(provider, status, result, install=True)


# Can restore and persist the last model, so a cross-site GET must not reach it.
@router.get(
    "/api/providers/active",
    dependencies=[Depends(require_ui_header)],
    response_model=ActiveModelResponse,
    response_model_exclude_unset=True,
)
def active_model(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """The model new turns run, plus the once-per-run restore notice."""
    restore = restore_last_model(db, load=False)
    view = _active_view(db)
    return {
        **view,
        "is_custom": view["model"] is not None
        and custom_model_override(db) == view["model"],
        "downloaded": _local_downloaded(view),
        "lost": lost_model(view["model"]),
        "restore": {**restore, **_retired_move},
    }


def _local_downloaded(view: Dict[str, Any]) -> Optional[bool]:
    """Whether the active local model is on disk; None for cloud, for one GAIA
    can't place, or while the server starts."""
    if view["remote"] or not view["model"] or not is_local_model(view["model"]):
        return None
    try:
        models = _list_models(LOCAL, offer_optional=False)
    except ProviderError as e:
        # Unknown, not an error: the chip simply makes no download claim.
        logger.info("Could not tell whether %s is downloaded: %s", view["model"], e)
        return None
    found = _listed(models, view["model"])
    return bool(found and found["downloaded"])


def _listed(models: List[Dict[str, Any]], model_id: str) -> Optional[Dict[str, Any]]:
    """*model_id*'s entry in *models*; Lemonade lists ``user.X`` as ``X``."""
    from gaia.llm.lemonade_client import _model_ids_match

    return next((m for m in models if _model_ids_match(m["id"], model_id)), None)


class ConnectRequest(BaseModel):
    """Register a cloud provider in Lemonade; ``api_key`` blank keeps the current key."""

    api_key: Optional[str] = None
    base_url: Optional[str] = None
    auth_header_name: Optional[str] = None
    auth_header_prefix: Optional[str] = None
    # The user said yes to setting the provider up on their own Lemonade Server.
    allow_server_change: bool = False


@router.post(
    "/api/providers/{provider}/connect",
    response_model=ProviderConnectResponse,
    response_model_exclude_unset=True,
)
def connect_provider(
    provider: str, body: ConnectRequest, request: Request
) -> Dict[str, Any]:
    """Register the provider and hand Lemonade the key; keep a key that works."""
    if on_device_listener(request) and body.model_fields_set:
        raise HTTPException(
            status_code=403,
            detail="A paired device reconnects with what the PC saved. Enter "
            "keys and connection settings on the PC running GAIA.",
        )
    # A new key gets its own settle window.
    _key_settle_started.pop(provider, None)
    _known(provider)
    if provider == LOCAL:
        raise HTTPException(status_code=422, detail="Local models need no connection.")
    if cloud_blocked():
        raise HTTPException(
            status_code=409,
            detail=surface_wording(local_only_key_message(_name(provider)), "agent_ui"),
        )
    key = (body.api_key or "").strip()
    if key and via_tunnel(request):
        raise HTTPException(
            status_code=403,
            detail="Enter provider keys on the PC running GAIA, not over mobile access.",
        )
    from gaia.connectors.store import retry_keyring

    # Connecting needs the key store, so it may ask the OS again.
    retry_keyring()
    if key:
        from gaia.connectors.credential_wait import discard

        # A read from before this key was pasted must not be served after it.
        discard(_key_slot(provider))
    if provider == AMD and _gateway_check_applies():
        from gaia.llm.gateway import GatewayUnreachable

        try:
            check_gateway_reachable(_registration(provider, body)["base_url"])
        except GatewayUnreachable as e:
            raise HTTPException(
                status_code=503,
                detail=f"{e}. Connect to it, then try again.",
            ) from e
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    granted = False
    if _uses_users_server():
        settled, granted = _connect_on_users_server(provider, body.allow_server_change)
        if settled is not None:
            return settled
    try:
        return _connect_here(provider, body, key)
    except (
        Exception
    ) as failure:  # pylint: disable=broad-exception-caught  # re-raised below
        # A yes counts only once the provider works on their server.
        _take_back_from_users_server(provider, granted, failure)
        raise


def _connect_here(provider: str, body: ConnectRequest, key: str) -> Dict[str, Any]:
    """Register *provider* on the Lemonade GAIA may set up, hand it the key, and check it."""
    from gaia.llm.cloud_keys import (
        CloudKeyError,
        ensure_authenticated,
        env_var_for,
        remember_key,
    )

    try:
        _require_loopback(_base_url())
        if key and _known_models_active(provider):
            _leave_known_models()
        _install(provider, body)
        remembered, remember_error = False, None
        if key:
            _HANDED_ENV_KEYS.pop(provider, None)
            status, result = _lemonade(
                "POST", "cloud/auth", {"provider": provider, "api_key": key}
            )
            if status >= 400:
                raise _cloud_error(provider, status, result, echo_body=False)
            if not result.get("models_discovered"):
                # Lemonade stores a key without checking it; don't leave a dud behind.
                _lemonade("DELETE", f"cloud/auth/{provider}")
                _use_known_models(provider, key)
                remembered = True
            else:
                try:
                    remember_key(provider, key)
                    remembered = True
                except CloudKeyError as e:
                    # The reason can carry the OS's own error text.
                    logger.warning("Could not keep the %s key: %s", provider, e)
                    remember_error = (
                        "The OS credential store did not keep the key. GAIA's log "
                        f"says why. To keep it, set {env_var_for(provider)} where "
                        "Lemonade runs and restart it."
                    )
        else:
            from gaia.connectors.credential_wait import (
                CredentialStoreLocked,
                CredentialStoreWaiting,
            )

            try:
                ensure_authenticated(provider, recall=lambda: _usable_key(provider))
            except CredentialStoreLocked as e:
                # Not 409: the screen would ask again, reopening the prompt.
                raise ProviderError(str(e), 423) from e
            except CredentialStoreWaiting as e:
                # 409, not a failure: the screen shows this and asks again.
                raise ProviderError(str(e), 409, waiting=True) from e
            except (CloudKeyError, requests.RequestException) as e:
                raise ProviderError(str(e), 502) from e
            if provider == FIREWORKS and not (_cloud_entry(provider) or {}).get(
                "models_discovered"
            ):
                try:
                    stored = _usable_key(provider)
                except CredentialStoreLocked as e:
                    raise ProviderError(str(e), 423) from e
                except CredentialStoreWaiting as e:
                    raise ProviderError(str(e), 409, waiting=True) from e
                if stored:
                    env = _env_key(provider)
                    # Do not copy a GAIA environment key into the credential
                    # store, but keep a user-saved key durable when it is the
                    # one being replayed.
                    persist_key = not (env and stored == env[1])
                    _use_known_models(provider, stored, persist_key=persist_key)
                del stored
        del key
        entry = _cloud_entry(provider)
    except ProviderError as e:
        _raise(e)
    view = _provider_view(provider, entry)
    if not view["models_discovered"]:
        raise HTTPException(
            status_code=401,
            detail=(
                f"{_name(provider)} is registered but discovered no models. "
                "Paste a valid API key."
            ),
        )
    return {**view, "remembered": remembered, "remember_error": remember_error}


def _use_known_models(provider: str, key: str, *, persist_key: bool = True) -> None:
    """After no models came back: serve known ones, or say what actually failed."""
    from gaia.credential_shapes import redact_url_userinfo
    from gaia.llm.cloud_keys import CloudKeyError, ensure_authenticated, remember_key
    from gaia.llm.fireworks_known_models import KnownModelsError, use_known_models
    from gaia.llm.lemonade_embedded import EmbeddedLemonade, EmbeddedLemonadeError
    from gaia.llm.lemonade_launcher import gaia_runs_lemonade
    from gaia.llm.providers.fireworks import ModelListState, check_model_list

    name = _name(provider)
    runs_lemonade = gaia_runs_lemonade(_base_url())
    ca_problem = EmbeddedLemonade().ca_problem() if runs_lemonade else None
    if ca_problem:
        raise ProviderError(ca_problem, 503)
    saved_url = _saved_base_url(provider)
    if saved_url:
        raise ProviderError(
            f"{name} listed no models at {redact_url_userinfo(saved_url)}. Check "
            "that the address is the API's base URL (it usually ends in /v1) and "
            "that the key is right, then try again.",
            401,
        )
    check = check_model_list(key) if provider == FIREWORKS else None
    if check is not None and check.state is ModelListState.OK:
        from gaia.llm import lemonade_client

        log = lemonade_client.embedded_lemonade_log_path(_base_url())
        where = str(log) if log else "The model server's log"
        raise ProviderError(
            f"{name} accepted that key, but the model server discovered no "
            f"models with it, so the key is not the problem. {where} says why; "
            "paste the key again once that is fixed.",
            502,
        )
    if check is None or check.state is not ModelListState.FAILING:
        raise ProviderError(
            f"{name} did not accept that key (no models were discovered). "
            "Check the key and try again.",
            401,
        )
    outage = (
        f"{name} could not list its models ({check.detail}). It did not reject "
        "your key, so there is no need to replace it."
    )
    if persist_key:
        try:
            remember_key(provider, key)
        except CloudKeyError as e:
            raise ProviderError(f"{outage} GAIA could not keep it: {e}", 503) from e
    kept = (
        "GAIA kept it."
        if persist_key
        else (
            f"It remains available from {_env_key(provider)[0]}."
            if _env_key(provider)
            else "It was not copied into GAIA's credential store."
        )
    )
    if not runs_lemonade:
        raise ProviderError(f"{outage} {kept} Connect again when {name} recovers.", 503)
    try:
        use_known_models(EmbeddedLemonade())
        ensure_authenticated(provider, recall=lambda: key)
    except (
        CloudKeyError,
        EmbeddedLemonadeError,
        KnownModelsError,
        requests.RequestException,
    ) as e:
        raise ProviderError(
            f"{outage} {kept[:-1] if kept.endswith('.') else kept}, but could not "
            f"switch to the models it already knows: {e}",
            503,
        ) from e


def _leave_known_models() -> None:
    from gaia.llm.fireworks_known_models import (
        KnownModelsError,
        stop_using_known_models,
    )
    from gaia.llm.lemonade_embedded import EmbeddedLemonade, EmbeddedLemonadeError

    try:
        stop_using_known_models(EmbeddedLemonade())
    except (EmbeddedLemonadeError, KnownModelsError) as e:
        raise ProviderError(
            f"Could not restart GAIA's model server to change the key: {e}", 503
        ) from e


def _uses_users_server() -> bool:
    from gaia.llm.lemonade_choice import is_users_server

    try:
        return is_users_server(_base_url())
    except ProviderError as e:
        _raise(e)


USERS_SERVER_ASK = "users_server_ask"


def _connect_on_users_server(
    provider: str, allow_change: bool
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Connect on the user's own server.

    Returns ``(view, granted)``: a view when their server already serves the
    provider, else None to set it up as on GAIA's own; ``granted`` is True when
    this call saved the user's yes, which the caller takes back if the connect
    fails. Without the yes, a missing provider gets a question, not a change.
    """
    from gaia.llm.cloud_keys import provider_usable, users_server_ask_message
    from gaia.llm.lemonade_choice import provider_allowed_on_users_server

    if provider_allowed_on_users_server(provider):
        return None, False
    try:
        entry = _cloud_entry(provider)
    except ProviderError as e:
        _raise(e)
    if provider_usable(entry):
        return (
            {
                **_provider_view(provider, entry),
                "remembered": False,
                "remember_error": None,
            },
            False,
        )
    return None, _ask_or_allow(
        provider, allow_change, users_server_ask_message(_base_url(), provider)
    )


def _ask_or_allow(provider: str, allow_change: bool, question: str) -> bool:
    """Ask before changing the user's server; on their yes, save it and return True.

    A server GAIA can't hand a key to (another PC) is refused before the question.
    """
    from gaia.llm.lemonade_choice import allow_provider_on_users_server

    try:
        _require_loopback(_base_url())
    except ProviderError as e:
        _raise(e)
    if not allow_change:
        raise HTTPException(
            status_code=409,
            detail={"status": USERS_SERVER_ASK, "message": question},
        )
    allow_provider_on_users_server(provider)
    return True


@router.delete(
    "/api/providers/{provider}/key",
    response_model=ProviderKeyForgotten,
    response_model_exclude_unset=True,
    dependencies=[Depends(refuse_on_device_listener)],
)
def forget_provider_key(provider: str) -> Dict[str, Any]:
    """Clear the key from Lemonade and from the OS credential store."""
    from gaia.connectors.credential_wait import discard
    from gaia.connectors.errors import ConnectorsError
    from gaia.llm.cloud_keys import forget_key

    _known(provider)
    if provider == LOCAL:
        raise HTTPException(status_code=422, detail="Local models have no key.")
    try:
        # The user's own server keeps its keys; only GAIA's copy is removed.
        if not _uses_users_server():
            if _known_models_active(provider):
                _leave_known_models()
            status, body = _lemonade("DELETE", f"cloud/auth/{provider}")
            if status >= 400 and status != 404:
                raise _cloud_error(provider, status, body)
        removed = forget_key(provider)
        discard(_key_slot(provider))
    except ProviderError as e:
        _raise(e)
    except ConnectorsError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    return {"removed": removed}


class AddProviderRequest(BaseModel):
    """An OpenAI-compatible provider to add: its name, API address and key."""

    name: str
    base_url: str
    # Blank uses the key Lemonade already has for this provider.
    api_key: str
    auth_header_name: Optional[str] = None
    auth_header_prefix: Optional[str] = None
    # The user said yes to setting the provider up on their own Lemonade Server.
    allow_server_change: bool = False


@router.post("/api/providers", dependencies=[Depends(require_ui_header)])
def add_provider(body: AddProviderRequest, request: Request) -> Dict[str, Any]:
    """Save, register and connect an OpenAI-compatible provider.

    Nothing is kept unless its key lists models, so a typo leaves no dead tab.
    A provider or key Lemonade had before the add is never changed or removed.
    """
    from gaia.config import GaiaConfigError
    from gaia.llm import cloud_providers

    name = (body.name or "").strip() or "this provider"
    if cloud_blocked():
        raise HTTPException(
            status_code=409,
            detail=surface_wording(local_only_key_message(name), "agent_ui"),
        )
    key = (body.api_key or "").strip()
    if via_tunnel(request):
        raise HTTPException(
            status_code=403,
            detail="Add providers on the PC running GAIA, not over mobile access.",
        )
    try:
        entry = cloud_providers.new_entry(
            body.name, body.base_url, body.auth_header_name, body.auth_header_prefix
        )
    except cloud_providers.CloudProviderError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if entry["id"] in _provider_ids():
        raise HTTPException(
            status_code=409,
            detail=(
                f"A provider named {entry['name']!r} is already in the list. Pick "
                "another name, or remove that one first."
            ),
        )
    try:
        existing = _cloud_entry(entry["id"])
        if existing is not None:
            _check_existing_registration(entry, existing, key)
    except ProviderError as e:
        _raise(e)
    # Using what Lemonade already has changes nothing there, so there is nothing to ask.
    consented = (
        _consent_to_add_on_users_server(entry, body.allow_server_change)
        if key or existing is None
        else False
    )
    try:
        cloud_providers.save(entry)
    except cloud_providers.CloudProviderError as e:
        _forget_consent(entry["id"], consented)
        raise HTTPException(status_code=409, detail=str(e)) from e
    except GaiaConfigError as e:
        _forget_consent(entry["id"], consented)
        raise HTTPException(status_code=500, detail=str(e)) from e
    try:
        if key:
            return connect_provider(entry["id"], ConnectRequest(api_key=key), request)
        return _connect_with_lemonades_key(entry, existing)
    except HTTPException as e:
        left = _undo_add(entry["id"], consented, existing)
        if left:
            raise HTTPException(
                status_code=e.status_code, detail=f"{e.detail} {left}"
            ) from e
        raise
    except Exception:  # pylint: disable=broad-exception-caught  # re-raised below
        # Not an answer the route words itself: take the provider back, then let it surface.
        _undo_add(entry["id"], consented, existing)
        raise


def _holds_key(existing: Optional[Dict[str, Any]]) -> bool:
    return bool(
        existing and (existing.get("env_var_set") or existing.get("runtime_key_set"))
    )


def _check_existing_registration(
    entry: Dict[str, Any], existing: Dict[str, Any], key: str
) -> None:
    """Refuse an add that would change a provider or key Lemonade already has.

    Registering again would point Lemonade's key at the typed address, and a
    replaced key can't be put back.
    """
    from gaia.credential_shapes import redact_url_userinfo

    name = entry["name"]
    registered = str(existing.get("base_url") or "").rstrip("/")
    if registered != entry["base_url"]:
        raise ProviderError(
            f"Lemonade already has {name} set up at "
            f"{redact_url_userinfo(registered) or 'another address'}, not at "
            f"{redact_url_userinfo(entry['base_url'])}. GAIA won't send its key to "
            'a different address. Under "Another OpenAI-compatible API", enter the '
            "address Lemonade has, or use another name.",
            409,
        )
    if existing.get("wire_format", "openai") != "openai":
        raise ProviderError(
            f"Lemonade already has {name} set up with an API format GAIA can't "
            'use. Add it under another name with "Another OpenAI-compatible API".',
            409,
        )
    header = existing.get("auth_header_name", entry["auth_header_name"])
    prefix = existing.get("auth_header_prefix", entry["auth_header_prefix"])
    if (header, prefix) != (entry["auth_header_name"], entry["auth_header_prefix"]):
        raise ProviderError(
            f"Lemonade already has {name} set up with the key header {header!r} "
            f'and {prefix!r} before the key. Under "Another OpenAI-compatible '
            'API", enter the same under Key header, or use another name.',
            409,
        )
    if not key:
        _check_lemonades_key(entry, existing)
    elif existing.get("env_var_set"):
        raise _env_key_in_the_way(name, f"LEMONADE_{entry['id'].upper()}_API_KEY")
    elif existing.get("runtime_key_set"):
        raise ProviderError(
            f"Lemonade already has a key for {name}, so your key was not saved. "
            "Clear the key field and connect again to use that key. To use a "
            'different key, add it under another name with "Another '
            'OpenAI-compatible API", or remove the key from Lemonade first.',
            409,
        )


def _check_lemonades_key(
    entry: Dict[str, Any], existing: Optional[Dict[str, Any]]
) -> None:
    """Raise unless Lemonade has a key for the provider that lists models."""
    from gaia.credential_shapes import redact_url_userinfo

    name = entry["name"]
    if not _holds_key(existing):
        raise ProviderError(
            f"Lemonade has no key for {name} yet. Paste {name}'s API key, or set "
            f"LEMONADE_{entry['id'].upper()}_API_KEY where Lemonade runs and "
            "restart it.",
            422,
        )
    if not existing.get("models_discovered"):
        raise ProviderError(
            f"Lemonade has a key for {name}, but it listed no models at "
            f"{redact_url_userinfo(entry['base_url'])}. Check that key and the "
            "address, restart Lemonade, then try again.",
            401,
        )


def _connect_with_lemonades_key(
    entry: Dict[str, Any], existing: Optional[Dict[str, Any]]
) -> Dict[str, Any]:
    """Connect a just-saved provider with the key Lemonade has; GAIA sends none."""
    from gaia.connectors.errors import ConnectorsError
    from gaia.connectors.store import retry_keyring
    from gaia.llm.cloud_keys import CloudKeyError

    provider = entry["id"]
    # The user just asked, so the key store may prompt again.
    retry_keyring()
    try:
        # A key left from an earlier add would later be sent to this address.
        _forget_saved_key(provider)
    except (ConnectorsError, CloudKeyError, OSError) as e:
        logger.warning("Could not remove the old saved key of %s: %s", provider, e)
        raise HTTPException(
            status_code=503,
            detail=(
                f"GAIA could not remove an old saved key for {entry['name']} from "
                "the OS credential store, so the provider was not added. Make "
                "sure the credential store is available and unlocked, then try "
                "again."
            ),
        ) from e
    try:
        if existing is None:
            # Lemonade reports an environment key only for a registered provider.
            _require_loopback(_base_url())
            _install(provider, ConnectRequest())
            existing = _cloud_entry(provider)
            _check_lemonades_key(entry, existing)
    except ProviderError as e:
        _raise(e)
    return {
        **_provider_view(provider, existing),
        "remembered": False,
        "remember_error": None,
    }


def _consent_to_add_on_users_server(entry: Dict[str, Any], allow_change: bool) -> bool:
    """On the user's own server, ask before adding; True when this add saved their yes."""
    from gaia.llm.cloud_keys import users_server_ask_message
    from gaia.llm.lemonade_choice import provider_allowed_on_users_server

    if not _uses_users_server() or provider_allowed_on_users_server(entry["id"]):
        return False
    return _ask_or_allow(
        entry["id"],
        allow_change,
        users_server_ask_message(_base_url(), entry["id"], entry["name"]),
    )


def _take_back_from_users_server(
    provider: str, consented: bool, failure: Exception
) -> None:
    """Leave the user's server as it was after a connect their yes allowed failed.

    The provider was not there before the yes, so what GAIA added comes off again,
    then the yes is dropped. A connect still waiting on the OS keeps the setup.
    """
    if not consented:
        return
    if not getattr(failure, "waiting", False):
        try:
            _unregister(provider)
        except (ProviderError, requests.RequestException) as e:
            logger.warning(
                "Could not remove %s from the user's Lemonade Server after a failed "
                "connect; remove it there by hand: %s",
                provider,
                e,
            )
    _forget_consent(provider, consented)


def _forget_consent(provider: str, consented: bool) -> None:
    from gaia.llm.lemonade_choice import forget_provider_on_users_server

    if consented:
        forget_provider_on_users_server(provider)


def _undo_add(
    provider: str,
    consented: bool = False,
    existing: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Take back a provider whose connection failed.

    *existing* is what Lemonade had for it before the add, which stays.
    Each step runs on its own, so one failure doesn't leave the rest behind.
    Returns a sentence naming what is left, or None when nothing is.
    """
    from gaia.config import GaiaConfigError
    from gaia.connectors.errors import ConnectorsError
    from gaia.llm.cloud_keys import CloudKeyError
    from gaia.llm.cloud_providers import CloudProviderError, forget

    expected = (
        ProviderError,
        ConnectorsError,
        GaiaConfigError,
        CloudProviderError,
        CloudKeyError,
        requests.RequestException,
        OSError,
    )

    def undo_in_lemonade() -> None:
        # A key held before the add is not the add's to remove.
        if not _holds_key(existing):
            _unregister(provider, key_only=existing is not None)

    in_lemonade = "its key in Lemonade" if existing else "its registration in Lemonade"
    entry_step = "its entry in config.json"
    left = []
    for label, step in (
        (in_lemonade, undo_in_lemonade),
        ("its saved key", lambda: _forget_saved_key(provider)),
        (entry_step, lambda: forget(provider)),
        # Last: the registration above needs this yes to reach the user's server.
        (
            "your permission to set it up on your Lemonade Server",
            lambda: _forget_consent(provider, consented),
        ),
    ):
        try:
            step()
        except expected as e:
            logger.warning("Could not remove %s of %s: %s", label, provider, e)
            left.append(label)
    if not left:
        return None
    if entry_step not in left:
        # The provider is no longer listed, so there is nothing to remove in Settings.
        return f"GAIA could not remove {', '.join(left)}; GAIA's log says why."
    return (
        f"GAIA could not remove {', '.join(left)}; remove the provider under "
        "Settings > Models > Model provider."
    )


def _unregister(provider: str, *, key_only: bool = False) -> None:
    """Drop *provider* and its key from Lemonade, or only the key.

    The user's own server is left alone unless they let GAIA set *provider* up there.
    """
    from gaia.llm.lemonade_choice import provider_allowed_on_users_server

    if _uses_users_server() and not provider_allowed_on_users_server(provider):
        return
    status, body = _lemonade("DELETE", f"cloud/auth/{provider}")
    if status >= 400 and status != 404:
        raise _cloud_error(provider, status, body)
    if key_only:
        return
    status, body = _lemonade(
        "POST", "uninstall", {"backend": "cloud", "provider": provider}
    )
    if status >= 400 and status != 404:
        raise _cloud_error(provider, status, body)


def _forget_saved_key(provider: str) -> None:
    from gaia.connectors.credential_wait import discard
    from gaia.llm.cloud_keys import forget_key

    forget_key(provider)
    discard(_key_slot(provider))


@router.delete("/api/providers/{provider}", dependencies=[Depends(require_ui_header)])
def remove_provider(
    provider: str, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Remove a provider the user added: its registration, key and saved entry.

    A chat model on it stops being the pick; chat goes back to the model picked
    before, as removing an added local model does.
    """
    with model_choice_lock:
        return _remove_provider(provider, db)


def _remove_provider(provider: str, db: ChatDatabase) -> Dict[str, Any]:
    from gaia.config import GaiaConfigError
    from gaia.connectors.errors import ConnectorsError
    from gaia.llm import cloud_providers
    from gaia.llm.lemonade_choice import provider_allowed_on_users_server

    _known(provider)
    if not cloud_providers.is_added(provider):
        raise HTTPException(
            status_code=422,
            detail=f"{_name(provider)} is built in, so it can't be removed. Remove its key instead.",
        )
    before = _running_model(db)
    try:
        _unregister(provider)
        _forget_saved_key(provider)
        cleared = cloud_providers.forget(provider)
        # A provider added again later asks again before touching the user's server.
        _forget_consent(provider, provider_allowed_on_users_server(provider))
    except ProviderError as e:
        _raise(e)
    except ConnectorsError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    on_it = f"{provider}."
    if (db.get_setting(PICKED_MODEL_SETTING) or "").startswith(on_it):
        db.set_setting(PICKED_MODEL_SETTING, None)
    if (db.get_setting("custom_model") or "").startswith(on_it):
        after = model_after_clearing_custom(db, removing=True)
        db.set_setting("custom_model", after)
        if after:
            try:
                _write_config_keys(
                    {"last_provider": _saved_provider(after), "last_model": after}
                )
            except ProviderError as e:
                _raise(e)
    now = _running_model(db)
    if now and provider_of(now) == LOCAL and now != before:
        from gaia.ui import warmup

        warmup.request_warm_up("provider removed", fresh=True, model=now)
    return {"removed": provider, "cleared": cleared}


@router.post(
    "/api/providers/key-store/retry",
    dependencies=[Depends(require_ui_header), Depends(refuse_on_device_listener)],
    response_model=ProviderKeyStoreRetry,
    response_model_exclude_unset=True,
)
def retry_key_store() -> Dict[str, Any]:
    """Let the next read ask the OS to unlock the key store again (Try again)."""
    from gaia.connectors.store import retry_keyring

    retry_keyring()
    return {"retrying": True}


@router.get(
    "/api/providers/{provider}/models",
    response_model=ProviderModelsResponse,
    response_model_exclude_unset=True,
)
def provider_models(
    provider: str, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Chat models for the provider, recommended ones first with their evidence.

    Local models also carry their state, device, fit, size and measured speed.
    """
    _known(provider)
    if provider != LOCAL and cloud_blocked():
        return {
            "provider": provider,
            "models": [],
            "blocked": True,
            "blocked_reason": "Local only is on; turn it off in Settings to use cloud models.",
        }
    try:
        if provider != LOCAL:
            models = _list_models(provider)
            return {"provider": provider, "models": models, "blocked": False}
        # Each read can take seconds on a busy model server, so they overlap.
        with ThreadPoolExecutor(max_workers=2) as pool:
            hardware = pool.submit(_read_hardware).result
            health = pool.submit(_read_health).result
            catalog = _lemonade_catalog()
            models = _list_models(
                LOCAL, listed=catalog, hardware=hardware, health=health
            )
            return {
                "provider": LOCAL,
                **_local_report(
                    models, db, catalog=catalog, hardware=hardware, health=health
                ),
            }
    except ProviderError as e:
        _raise(e)


def _no_models_on_refresh(provider: str) -> ProviderError:
    # Lemonade reports a count, not why discovery failed, so name both causes.
    return ProviderError(
        f"{_name(provider)} found no models: the key may be wrong, "
        f"or {_name(provider)} didn't answer. Try again, or check "
        "the key in Settings.",
        502,
        reason=CLOUD_NO_MODELS,
    )


def _refreshed(provider: str) -> Dict[str, Any]:
    """The provider's model list after a refresh; an empty one is a failed refresh."""
    models = _list_models(provider)
    if not models:
        raise _no_models_on_refresh(provider)
    return {"provider": provider, "models": models, "blocked": False}


@router.post(
    "/api/providers/{provider}/refresh",
    response_model=ProviderModelsResponse,
    response_model_exclude_unset=True,
    dependencies=[Depends(require_ui_header)],
)
def refresh_provider_models(provider: str) -> Dict[str, Any]:
    """Return a connected cloud provider's current model list from Lemonade.

    A key GAIA has is sent again, so Lemonade asks the provider afresh. On a key
    only Lemonade has, this lists the models Lemonade already found.
    """
    _known(provider)
    if provider == LOCAL:
        raise HTTPException(status_code=422, detail="Local models need no refresh.")
    if cloud_blocked():
        raise HTTPException(
            status_code=409,
            detail=surface_wording(local_only_key_message(_name(provider)), "agent_ui"),
        )
    if _uses_users_server():
        try:
            return _refreshed(provider)
        except ProviderError as e:
            _raise(e)
    from gaia.connectors.credential_wait import (
        CredentialStoreLocked,
        CredentialStoreWaiting,
    )
    from gaia.llm.cloud_keys import CloudKeyError

    try:
        _require_loopback(_base_url())
        # Re-auth would replace the known list with the outage's empty one.
        if _known_models_active(provider):
            return _refreshed(provider)
        try:
            key = _usable_key(provider)
        except CredentialStoreLocked as e:
            raise ProviderError(str(e), 423) from e
        except CredentialStoreWaiting as e:
            raise ProviderError(str(e), 409) from e
        except CloudKeyError as e:
            raise ProviderError(str(e), 502) from e
        if key:
            status, result = _lemonade(
                "POST", "cloud/auth", {"provider": provider, "api_key": key}
            )
            del key
            if status >= 400:
                raise _cloud_error(provider, status, result, echo_body=False)
            if not result.get("models_discovered"):
                raise _no_models_on_refresh(provider)
        elif not _holds_key(_cloud_entry(provider)):
            raise ProviderError(
                f"No saved key for {_name(provider)}. Connect it in Settings first.",
                409,
            )
        return _refreshed(provider)
    except ProviderError as e:
        _raise(e)


def _read_system_info() -> Dict[str, Any]:
    status, info = _lemonade("GET", "system-info")
    if status >= 400:
        # A 5xx is the server's own state, not an answer about any model: 503.
        raise ProviderError(
            f"Lemonade answered /system-info with HTTP {status}.",
            503 if status >= 500 else 502,
        )
    return info


def _read_hardware() -> Dict[str, Any]:
    """This PC's devices, memory and engines, within seconds even with no internet.

    See :mod:`gaia.llm.hardware_facts`. It may lack disk, download and cloud
    state; :func:`_read_system_info` has those.
    """
    from gaia.llm.hardware_facts import read_system_info
    from gaia.llm.lemonade_client import (
        LemonadeAuthError,
        LemonadeClientError,
        LemonadeUnresponsiveError,
    )

    def fetch(timeout: Any) -> Dict[str, Any]:
        # A chat may be waiting on this same request, so it fails with the
        # client's own errors, not this router's.
        try:
            status, body = _lemonade("GET", "system-info", timeout=timeout)
        except ProviderError as e:
            unanswered = isinstance(e.__cause__, requests.ReadTimeout)
            kind = LemonadeUnresponsiveError if unanswered else LemonadeClientError
            raise kind(str(e)) from (e.__cause__ or e)
        if status >= 400:
            refused = status in (401, 403)
            error = (LemonadeAuthError if refused else LemonadeClientError)(
                f"Lemonade answered /system-info with HTTP {status}."
            )
            error.http_status = status
            raise error
        return body

    try:
        info, _live = read_system_info(_base_url(), fetch)
    except LemonadeClientError as e:
        answered = getattr(e, "http_status", None)
        raise ProviderError(
            str(e), 502 if answered is not None and answered < 500 else 503
        ) from e
    return info


def _read_health() -> Dict[str, Any]:
    status, health = _lemonade("GET", "health")
    if status >= 400:
        raise ProviderError(
            f"Lemonade answered /health with HTTP {status}.",
            503 if status >= 500 else 502,
        )
    return health


def _preferred_backend() -> Optional[str]:
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        return GaiaConfig.load().llamacpp_backend
    except GaiaConfigError as e:
        raise ProviderError(str(e), 500) from e


def _annotate_local(
    models: List[Dict[str, Any]],
    *,
    preferred_backend: Optional[str],
    speeds: Dict[str, float],
    embedder_available: bool = True,
    hardware: Optional[Callable[[], Dict[str, Any]]] = None,
    health: Optional[Callable[[], Dict[str, Any]]] = None,
):
    """``annotate_local_models`` over this Lemonade's state.

    Returns ``(rows, capacity, capacity_error, system_info)``.
    """
    from gaia.llm.model_fit import ModelFitError, capacity_from_system_info

    from ..local_models import annotate_local_models

    system_info = (hardware or _read_hardware)()
    health_body = (health or _read_health)()
    capacity, capacity_error = None, None
    try:
        capacity = capacity_from_system_info(system_info)
    except ModelFitError as e:
        capacity_error = str(e)
    annotated = annotate_local_models(
        models,
        health=health_body,
        system_info=system_info,
        capacity=capacity,
        preferred_backend=preferred_backend,
        speeds=speeds,
        embedder_available=embedder_available,
    )
    return annotated, capacity, capacity_error, system_info


def _local_unavailable(models: List[Dict[str, Any]], model_id: str) -> Optional[str]:
    """Why nothing on this PC can run *model_id*; None if something can.

    Setup's rule: only a missing NPU or backend refuses. A model that may
    not fit in memory still runs when picked, with the Settings list's caveat.
    """
    from gaia.installer import model_choice

    # The backend preference only places a model; it never decides availability.
    annotated, capacity, _, system_info = _annotate_local(
        models, preferred_backend=None, speeds={}
    )
    row = _listed(annotated, model_id)
    if row is None or row["available"]:
        return None
    return model_choice.cant_run_reason(
        model_choice.backend_fit(
            model_choice.memory_fit(
                row["id"], row["size_gb"], capacity, row.get("recipe")
            ),
            row.get("recipe"),
            system_info,
        )
    )


def device_unavailable_reason(recipe: str) -> Optional[str]:
    """Why this PC can't run a model with *recipe*, judged by its hardware.

    For a model the chat list leaves out, such as an embedder: no NPU, an NPU
    that isn't set up, or no backend for *recipe*. Raises
    :class:`ProviderError` when Lemonade can't be read.
    """
    from gaia.installer.model_choice import backend_fit, cant_run_reason
    from gaia.llm.model_fit import (
        ModelFitError,
        capacity_from_system_info,
        npu_capacity,
        npu_not_ready_reason,
    )

    system_info = _read_hardware()
    if recipe == "flm":
        try:
            capacity = capacity_from_system_info(system_info)
        except ModelFitError:
            # No memory figures: the backend check below still decides.
            capacity = None
        if capacity is not None:
            npu = npu_capacity(capacity)
            if npu is None:
                return "Lemonade reports no Ryzen AI NPU on this PC"
            reason = npu_not_ready_reason(npu)
            if reason:
                return reason
    fit = {"fits": None, "fit_reason": None, "fit_code": None}
    return cant_run_reason(backend_fit(fit, recipe, system_info))


def local_unavailable_reason(model_id: str) -> Optional[str]:
    """Why nothing on this PC can run local *model_id*; None if something can.

    A memory shortfall is not a reason. None too when Lemonade doesn't list
    the model (its load says why). Raises :class:`ProviderError` when
    Lemonade can't be read.
    """
    return _local_unavailable(_list_models(LOCAL, offer_optional=False), model_id)


def _local_report(
    models: List[Dict[str, Any]],
    db: ChatDatabase,
    *,
    catalog: List[Dict[str, Any]],
    hardware: Callable[[], Dict[str, Any]],
    health: Callable[[], Dict[str, Any]],
) -> Dict[str, Any]:
    from gaia.installer.model_choice import embedder_available, ids_match, to_decimal_gb
    from gaia.llm.lemonade_client import DEFAULT_EMBEDDING_MODEL
    from gaia.llm.model_fit import with_app_headroom

    from ..local_models import measured_speeds
    from .system import _get_download_progress

    # Chat rows exclude embedding models. Use the same server snapshot as the
    # picker so an installed model still counts after its download is skipped.
    installed = any(
        m.get("downloaded") and ids_match(m.get("id"), DEFAULT_EMBEDDING_MODEL)
        for m in catalog
    )
    annotated, capacity, capacity_error, _ = _annotate_local(
        models,
        preferred_backend=_preferred_backend(),
        speeds=measured_speeds(db.recent_inference_stats()),
        embedder_available=embedder_available(None, installed=installed),
        hardware=hardware,
        health=health,
    )
    for m in annotated:
        m["download_progress"] = _get_download_progress(m["id"])
    return {
        "models": annotated,
        # Both are decimal GB. Keep device memory for existing clients and
        # expose the same smaller model budget as setup on shared memory.
        "capacity_gb": (
            round(to_decimal_gb(with_app_headroom(capacity).memory_gb), 1)
            if capacity
            else None
        ),
        "memory_gb": (
            round(to_decimal_gb(capacity.memory_gb), 1) if capacity else None
        ),
        "memory_source": capacity.memory_source if capacity else None,
        "capacity_error": capacity_error,
    }


def require_runnable(model_id: str) -> bool:
    """Raise the HTTP error that says why *model_id* can't run now.

    Returns whether it runs in the cloud.
    """
    refuse_blocked_cloud_model(model_id)
    cloud = _is_cloud(model_id)
    from gaia.config import GaiaConfigError
    from gaia.connectors.credential_wait import (
        CredentialStoreLocked,
        CredentialStoreWaiting,
    )
    from gaia.connectors.store import retry_keyring

    if provider_of(model_id) != LOCAL:
        # Picking a cloud model needs its key, so it may ask the OS again.
        retry_keyring()
    try:
        reason = _check_model_available(model_id)
    except _ServerNotReady as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except CredentialStoreLocked as e:
        raise HTTPException(status_code=423, detail=str(e)) from e
    except CredentialStoreWaiting as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    if reason is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Can't switch to {model_label(model_id)}: {reason}.",
        )
    return cloud


def _save_pick(model_id: str, leaving: Optional[str]) -> None:
    """Remember *model_id* as the model chat reopens on, and the run mode it sets.

    *leaving* is the model chat ran until now. When the pick changes the run
    mode, the mode being left keeps *leaving*, so going back reopens on it.
    """
    from gaia.config import GaiaConfig, GaiaConfigError
    from gaia.run_modes import mode_for, record_pick, with_chat

    try:
        try:
            remote: Optional[bool] = _is_cloud_model(model_id)
        except ProviderError as e:
            # A Custom model ID saves with no model server up; the mode is read
            # off the model in use, so only its bookkeeping waits.
            logger.info("Saving %s without its run mode: %s", model_id, e)
            remote = None
        left = None
        if leaving and remote is not None:
            try:
                left = _is_cloud_model(leaving)
                if not left and not is_local_model(leaving):
                    left = None  # filing it under Local would claim it runs here
            except ProviderError as e:
                # Bookkeeping for the mode being left; never a reason to refuse the pick.
                logger.info("Not remembering %s for its run mode: %s", leaving, e)

        def _apply(doc: dict) -> None:
            provider = _saved_provider(model_id)
            if provider:
                doc["last_provider"] = provider
            else:
                doc.pop("last_provider", None)
            doc["last_model"] = model_id
            if remote is None:
                return
            if left is not None and left != remote:
                doc["run_profiles"] = with_chat(
                    doc.get("run_profiles") or {}, mode_for(left), leaving
                )
            record_pick(doc, model_id, remote)

        GaiaConfig.edit_doc(_apply)
    except (GaiaConfigError, HybridConfigError) as e:
        raise ProviderError(
            f"The model choice was not saved: {e} Then pick the model again.",
            500,
        ) from e


class SelectModelRequest(BaseModel):
    model: str


@router.post(
    "/api/providers/select",
    response_model=ProviderActiveView,
    response_model_exclude_unset=True,
)
def select_model(
    body: SelectModelRequest, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Make *model* the one new turns run, and remember it across restarts."""
    model_id = body.model.strip()
    if not model_id:
        raise HTTPException(status_code=422, detail="No model given.")
    from gaia import harness_modes
    from gaia.config import GaiaConfigError

    from . import harness as features

    with model_choice_lock:
        try:
            cloud = require_runnable(model_id)
        except GaiaConfigError as e:
            raise HTTPException(status_code=500, detail=str(e)) from e
        before = harness_modes.current()
        try:
            _save_pick(model_id, _active_view(db)["model"])
        except ProviderError as e:
            _raise(e)
        db.set_setting("custom_model", model_id)
        db.set_setting(PICKED_MODEL_SETTING, model_id)
        # While image reading is off the pick runs as its text-only build.
        model_id = features.after_model_pick(db, before) or model_id
        clear_restore_notice()
    if not cloud:
        from gaia.ui import warmup

        # Load it now: nothing else would until the next message is sent.
        warmup.request_warm_up("model pick", fresh=True, model=model_id)
    return _active_view(db)


#: The model picked under Model, which a cleared Custom model ID goes back to.
PICKED_MODEL_SETTING = "picked_model"


def custom_model_override(db: ChatDatabase) -> Optional[str]:
    """The Custom model ID in force; None while the picked model runs."""
    custom = (db.get_setting("custom_model") or "").strip()
    picked = (db.get_setting(PICKED_MODEL_SETTING) or "").strip()
    return custom if custom and custom != picked else None


def model_after_clearing_custom(
    db: ChatDatabase, *, removing: bool = False
) -> Optional[str]:
    """The model a cleared Custom model ID leaves running; None is the default.

    The model picked under Model. With no pick on record, a cloud user keeps
    their model unless the local default is on disk. A removed model or
    provider can never be kept in place of the default.
    """
    from gaia.config import GaiaConfigError

    from ..database import resolved_default_model

    picked = (db.get_setting(PICKED_MODEL_SETTING) or "").strip()
    current = "" if removing else (db.get_setting("custom_model") or "").strip()
    for model in (picked, current):
        if model:
            _learn_cloud_models(model)
    if picked and not (cloud_blocked() and cloud_provider_name(picked)):
        return picked
    if not current or cloud_provider_name(current) is None or cloud_blocked():
        return None
    try:
        default = {"remote": False, "model": resolved_default_model()}
    except GaiaConfigError as e:
        logger.info("Keeping %s: the default model can't be read: %s", current, e)
        return current
    return None if _local_downloaded(default) else current


def clear_restore_notice() -> None:
    """A model the user picks now supersedes this run's restore notice."""
    global _restore_result
    with model_choice_lock:
        _restore_result = {"status": "none", "message": None}


def _known_local_without_catalog(model_id: str) -> bool:
    """True when *model_id* is local by shape or by declaration.

    A bare id names no namespaced model, and an id GAIA declares is local
    by declaration. Saving one must work without asking the model server.
    """
    from gaia.llm.lemonade_client import find_model_requirement, may_be_cloud_model

    return (
        not may_be_cloud_model(model_id) or find_model_requirement(model_id) is not None
    )


def refuse_blocked_cloud_model(model_id: str) -> None:
    """Refuse *model_id* when Local only can't vouch that it runs here.

    Raises 409 for a cloud model or a router collection, and 503 when only
    the model server's list could say and it can't be read.
    """
    if not cloud_blocked():
        return
    try:
        cloud = _is_cloud_model(model_id)
        recipes = (
            None
            if cloud or _known_local_without_catalog(model_id)
            else _catalog_recipes(model_id)
        )
    except ProviderError as e:
        raise HTTPException(
            status_code=503,
            detail=(
                f"Can't switch to {model_id}: Local only is on and GAIA couldn't "
                f"check that it isn't a cloud model. {e}"
            ),
        ) from e
    if cloud:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Can't switch to {model_label(model_id)}: Local only is on, so it "
                f"was blocked: it is a cloud model. {AGENT_UI_LOCAL_ONLY_HINT}"
            ),
        )
    # A router collection can forward to a cloud member, so the catalog must
    # confirm every recipe it lists runs on this PC: the same allowlist the
    # per-turn guard applies, so the two checks can't disagree.
    if recipes is not None and not recipes_confirm_local(recipes):
        raise HTTPException(
            status_code=409,
            detail=(
                f"Can't switch to {model_id}: Local only is on, so it was blocked: "
                f"{blocked_reason(recipes)}. {AGENT_UI_LOCAL_ONLY_HINT}"
            ),
        )


# ── Context size (#5213) ───────────────────────────────────────────────────


def _loaded_ctx(health: Dict[str, Any], model_id: str) -> Optional[int]:
    from gaia.llm.model_device import find_loaded, loaded_entries
    from gaia.llm.model_server_info import entry_ctx_size

    entry = find_loaded(loaded_entries(health), model_id)
    if entry is None:
        return None
    return entry_ctx_size(entry)


_CLOUD_CONTEXT_DETAIL = (
    "Cloud models run at their provider's context size; there is nothing to choose."
)


def _trained_window(model_id: str) -> Optional[int]:
    """The window Lemonade's catalog says *model_id* was trained for, if GAIA has no entry."""
    from gaia.llm.lemonade_client import _model_ids_match, find_model_requirement

    if find_model_requirement(model_id) is not None:
        return None
    status, body = _lemonade("GET", "models?show_all=true")
    if status >= 400:
        raise ProviderError(
            f"Lemonade answered /models with HTTP {status}, so GAIA can't read "
            f"the context sizes {model_id} was trained for. Try again once the "
            "local model server is answering."
        )
    for m in _model_entries(body):
        if _model_ids_match(str(m.get("id") or ""), model_id):
            # ``context_length`` is the configured window; this is the trained one.
            window = m.get("max_context_window")
            ok = isinstance(window, int) and not isinstance(window, bool)
            return window if ok and window > 0 else None
    return None


def _context_note(span: Optional[Dict[str, Any]], name: str) -> Optional[str]:
    if span is None:
        return (
            "GAIA doesn't know how much memory this model needs per token, "
            "so it keeps the automatic size."
        )
    if not span["fit_checked"]:
        return (
            f"Up to {span['max_fit'] // 1024}K, the most {name} was trained for. "
            "GAIA doesn't know how much memory it needs per token, so it can't "
            "check these fit this PC; a size too large fails to load and says so."
        )
    return None


def _context_view(model_id: str) -> Dict[str, Any]:
    from gaia.config import GaiaConfigError
    from gaia.llm.context_choice import context_range, saved_context_size
    from gaia.llm.model_fit import ModelFitError, capacity_from_system_info

    if _is_cloud(model_id):
        raise HTTPException(status_code=422, detail=_CLOUD_CONTEXT_DETAIL)
    try:
        capacity = capacity_from_system_info(_read_hardware())
        loaded_ctx = _loaded_ctx(_read_health(), model_id)
        chosen = saved_context_size(model_id)
        trained = _trained_window(model_id)
    except ProviderError as e:
        _raise(e)
    except (ModelFitError, GaiaConfigError) as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    from gaia.llm.lemonade_client import GPU_CTX_SIZE, npu_default_ctx, runs_on_npu
    from gaia.llm.model_fit import NPU_RAM

    span = context_range(model_id, capacity, trained)
    # A model GAIA has no entry for loads at its device's flat window.
    flat = npu_default_ctx(model_id) if runs_on_npu(model_id) else GPU_CTX_SIZE
    name = display_name(model_id)
    automatic = span["automatic"] if span else flat
    # GAIA doesn't reload on the user's server, so the loaded window is the one in force.
    if loaded_ctx and chosen is None and _uses_users_server():
        automatic = loaded_ctx
    return {
        "model": model_id,
        "display_name": name,
        "chosen": chosen,
        "automatic": automatic,
        "min": span["min"] if span else None,
        "max_fit": span["max_fit"] if span else None,
        "options": span["options"] if span else [],
        "loaded_ctx": loaded_ctx,
        "memory_source": NPU_RAM if runs_on_npu(model_id) else capacity.memory_source,
        "note": _context_note(span, name),
    }


@router.get(
    "/api/providers/local/context",
    response_model=LocalContextView,
    response_model_exclude_unset=True,
)
def get_context(model: str) -> Dict[str, Any]:
    """The context sizes *model* may use on this PC, and the one in force."""
    return _context_view(model.strip())


class ContextRequest(BaseModel):
    """``ctx_size`` None returns the model to GAIA's automatic size."""

    model: str
    ctx_size: Optional[int] = None


@router.put(
    "/api/providers/local/context",
    response_model=LocalContextResponse,
    response_model_exclude_unset=True,
)
def set_context(body: ContextRequest) -> Dict[str, Any]:
    """Remember a context size for a model; says whether the loaded model must reload."""
    from gaia.config import GaiaConfigError
    from gaia.llm.context_choice import ContextChoiceError, save_context_size
    from gaia.llm.model_fit import ModelFitError, capacity_from_system_info

    model_id = body.model.strip()
    if not model_id:
        raise HTTPException(status_code=422, detail="No model given.")
    if _is_cloud(model_id):
        raise HTTPException(status_code=422, detail=_CLOUD_CONTEXT_DETAIL)
    try:
        capacity = capacity_from_system_info(_read_hardware())
        trained = _trained_window(model_id) if body.ctx_size is not None else None
        save_context_size(model_id, body.ctx_size, capacity, trained)
    except ProviderError as e:
        _raise(e)
    except ContextChoiceError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except (ModelFitError, GaiaConfigError) as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    view = _context_view(model_id)
    reload = None
    if view["loaded_ctx"]:
        try:
            entry = _chat_entry(_read_health(), model_id)
        except ProviderError as e:
            _raise(e)
        busy_reason = _busy_reason(entry, _warming_up())
        if view["loaded_ctx"] == (view["chosen"] or view["automatic"]):
            # Already loaded at that size: a reload would only stall chat.
            reload = {"started": False, "reason": "already_loaded"}
        elif _uses_users_server():
            reload = {"started": False, "reason": "not_gaias_server"}
        elif busy_reason in ("warm_up", "request"):
            # Applied once the model is free: nothing else would shrink a window.
            _pending_context_reload.add(model_id)
            reload = {
                "started": False,
                "reason": "warm_up" if busy_reason == "warm_up" else "busy",
            }
        elif _start_reload(model_id, server_up=True):
            reload = {"started": True, "reason": None}
        else:
            reload = {"started": False, "reason": "restarting"}
    else:
        reload = _wait_for_first_load(model_id)
    return {**view, "reload": reload}


def _wait_for_first_load(model_id: str) -> Optional[Dict[str, Any]]:
    """Queue a size picked while the boot preload, a warm-up or a turn loads the model.

    That load lists no model yet and finishes at the size it started with; the
    warm-up that follows a boot preload, or the turn's end, applies the queue.
    """
    from .._chat_helpers import _active_sse_handlers, model_load_lock

    if _warming_up() or model_load_lock.locked():
        reason = "warm_up"
    elif _active_sse_handlers:
        reason = "busy"
    else:
        return None
    _pending_context_reload.add(model_id)
    return {"started": False, "reason": reason}


class ContextCapRequest(BaseModel):
    """``max_context_tokens`` None or 0 removes the cap."""

    max_context_tokens: Optional[int] = None
    #: The model the settings page shows, so the reply can say whether the cap
    #: reaches it.
    model: Optional[str] = None


def _reply_limit_override() -> Optional[int]:
    """The native agent takes its launch override ahead of the saved setting."""
    from gaia.config import GaiaConfigError

    raw = os.environ.get("GAIA_MAX_TOKENS", "").strip()
    if not raw:
        return None
    if (
        raw.isascii()
        and raw.isdecimal()
        and len(raw) <= 10
        and 0 < int(raw) <= 2_147_483_647
    ):
        return int(raw)
    raise GaiaConfigError(
        "GAIA_MAX_TOKENS must be a positive whole number that fits a signed 32-bit integer."
    )


def _context_cap_view(model_id: Optional[str]) -> Dict[str, Any]:
    from gaia.config import MAX_CONTEXT_TOKENS_MAX, MAX_CONTEXT_TOKENS_MIN
    from gaia.llm.context_choice import (
        CONTEXT_STEPS,
        UNREGISTERED_MIN_CTX,
        cap_below_floor,
        context_cap,
    )
    from gaia.llm.lemonade_client import find_model_requirement

    cap = context_cap()
    note = None
    # A local model has a floor the cap can't go below; a cloud model has none.
    req = find_model_requirement(model_id) if model_id else None
    if req is not None:
        note = cap_below_floor(cap, req.min_ctx_size, display_name(model_id))
    elif model_id and not _is_cloud(model_id):
        note = cap_below_floor(cap, UNREGISTERED_MIN_CTX, display_name(model_id))
    from gaia.llm.per_model_config import per_model_value
    from gaia.llm.thinking_choice import cloud_thinking_levels

    view: Dict[str, Any] = {
        "cloud_thinking": bool(cloud_thinking_levels(model_id)),
        "max_context_tokens": cap,
        "min": MAX_CONTEXT_TOKENS_MIN,
        "max": MAX_CONTEXT_TOKENS_MAX,
        "options": list(CONTEXT_STEPS),
        "note": note,
    }
    # Hybrid picks a serving model per request. Only that model's limit applies.
    if not is_hybrid_model(model_id):
        override = _reply_limit_override()
        view["reply_limit"] = override or per_model_value(
            "reply_token_limits", model_id
        )
        view["reply_limit_locked"] = override is not None
    return view


@router.get("/api/providers/context-cap")
def get_context_cap(model: Optional[str] = None) -> Dict[str, Any]:
    """The largest window GAIA gives any model on its own; None is no cap."""
    from gaia.config import GaiaConfigError

    try:
        return _context_cap_view((model or "").strip() or None)
    except GaiaConfigError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


@router.put("/api/providers/context-cap")
def set_context_cap(body: ContextCapRequest) -> Dict[str, Any]:
    """Save ``max_context_tokens``; it applies the next time a model loads."""
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        GaiaConfig.save_key("max_context_tokens", body.max_context_tokens or 0)
    except GaiaConfigError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    try:
        return _context_cap_view((body.model or "").strip() or None)
    except GaiaConfigError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


class ReplyLimitRequest(BaseModel):
    """A positive limit in tokens. An explicit null restores automatic sizing."""

    model: str = Field(min_length=1, max_length=512)
    reply_limit: Optional[int] = Field(..., strict=True, gt=0, le=2_147_483_647)


@router.put("/api/providers/reply-limit")
def set_reply_limit(body: ReplyLimitRequest) -> Dict[str, Any]:
    """Save the next turn's output budget without changing the context window."""
    from gaia.config import GaiaConfigError
    from gaia.llm.per_model_config import set_per_model_value

    model_id = body.model.strip()
    if not model_id:
        raise HTTPException(status_code=422, detail="A model ID is required.")
    if is_hybrid_model(model_id):
        raise HTTPException(
            status_code=422,
            detail="Set the reply limit on each model used by Hybrid.",
        )
    try:
        if _reply_limit_override() is not None:
            raise HTTPException(
                status_code=409, detail="GAIA_MAX_TOKENS sets the reply limit."
            )
        set_per_model_value("reply_token_limits", model_id, body.reply_limit)
        return _context_cap_view(model_id)
    except GaiaConfigError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e


_CLOUD_THINKING_DETAIL = "GAIA has no tested thinking choices for this cloud model."


def _reported_levels(model_id: str) -> List[str]:
    """Lemonade advertises native efforts only on the loaded model in /health."""
    from gaia.llm.chat_sampling import native_levels

    try:
        status, health = _lemonade("GET", "health", timeout=2)
    except ProviderError as exc:
        logger.info("Cannot read Lemonade thinking levels for %s: %s", model_id, exc)
        return []
    if status >= 400:
        logger.info("Lemonade thinking discovery returned HTTP %s", status)
        return []
    return native_levels(health, model_id)


def _thinking_options(model_id: str) -> Tuple[List[str], bool]:
    from gaia.llm.lemonade_client import find_model_requirement
    from gaia.llm.thinking_choice import cloud_thinking_levels, thinking_levels

    if not model_id:
        raise HTTPException(status_code=422, detail="No model given.")
    if levels := cloud_thinking_levels(model_id):
        return list(levels), False
    if _is_cloud(model_id):
        raise HTTPException(status_code=422, detail=_CLOUD_THINKING_DETAIL)

    # The small Qwen3.5 models looped in GAIA's benchmark with thinking on.
    requirement = find_model_requirement(model_id)
    if requirement is not None and requirement.thinking is False:
        return ["off"], False
    native = _reported_levels(model_id)
    # Match Lemonade App's binary switch for ungraded models. Older servers
    # can still use the verified levels registered in GAIA.
    return native or list(thinking_levels(model_id)) or ["on", "off"], bool(native)


def _thinking_view(model_id: str, options: List[str], native: bool) -> Dict[str, Any]:
    from gaia.config import GaiaConfigError
    from gaia.llm.chat_sampling import LIMITS, overrides
    from gaia.llm.lemonade_client import (
        MODEL_SAMPLING_PROFILES,
        _model_ids_match,
        requested_thinking,
    )
    from gaia.llm.thinking_choice import cloud_thinking_levels, stored_thinking_level

    hosted = bool(cloud_thinking_levels(model_id))
    try:
        settings = {} if hosted else overrides(model_id)
        stored = settings.get("reasoning_effort") or stored_thinking_level(model_id)
    except GaiaConfigError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    if "enable_thinking" in settings:
        stored = "on" if settings["enable_thinking"] else "off"
    # Loading a model can replace the binary choices with native levels.
    # Never mislabel a saved switch as an effort or mark it stale. Conversely,
    # unloading loses the native list, not the user's last native choice.
    if "enable_thinking" in settings or (not native and "reasoning_effort" in settings):
        if stored not in options:
            options = [*options, stored]
    chosen = stored if stored in options else None
    view = {
        "model": model_id,
        "display_name": display_name(model_id),
        "chosen": chosen,
        "stale": stored if stored is not None and not chosen else None,
        "options": options,
    }
    if hosted:
        return view
    defaults = {}
    for name, profile in MODEL_SAMPLING_PROFILES.items():
        if _model_ids_match(name, model_id):
            mode = (
                requested_thinking(model_id)
                if chosen is None
                else chosen not in ("off", "none")
            )
            defaults = {k: v for k, v in profile.for_mode(mode).items() if k in LIMITS}
            break
    return {
        **view,
        "sampling": {k: v for k, v in settings.items() if k in LIMITS},
        "defaults": defaults,
    }


@router.get("/api/providers/local/thinking")
def get_thinking(model: str) -> Dict[str, Any]:
    """Supported thinking levels and, for local models, chat sampling."""
    model_id = model.strip()
    options, native = _thinking_options(model_id)
    return _thinking_view(model_id, options, native)


class ThinkingRequest(BaseModel, extra="forbid"):
    """Replace one group at a time. Empty sampling resets only that group."""

    model: str
    level: Optional[str] = None
    sampling: Optional[Dict[str, Any]] = None
    reset: StrictBool = False


@router.put("/api/providers/local/thinking")
def set_thinking(body: ThinkingRequest) -> Dict[str, Any]:
    """Remember the choice for the next Agent UI turn."""
    from gaia.config import GaiaConfigError
    from gaia.llm.chat_sampling import save_chat_choice, validate_sampling
    from gaia.llm.thinking_choice import cloud_thinking_levels

    model_id = body.model.strip()
    options, native = _thinking_options(model_id)
    try:
        if body.model_fields_set == {"model", "reset"} and not body.reset:
            raise ValueError("Use reset: true to restore this model's defaults.")
        if body.reset and body.model_fields_set.intersection({"level", "sampling"}):
            raise ValueError("Reset cannot be combined with other changes.")
        if "sampling" in body.model_fields_set:
            if cloud_thinking_levels(model_id):
                raise ValueError(
                    "Sampling settings are only available for local models."
                )
            if "level" in body.model_fields_set:
                raise ValueError("Save thinking and sampling separately.")
            validate_sampling(body.sampling)
        elif body.level is not None and body.level not in options:
            raise ValueError(
                f"Invalid thinking level for {model_id}. Choose one of: {', '.join(options)}."
            )
        save_chat_choice(
            model_id,
            sampling=body.sampling,
            level=body.level,
            native=native,
            reset=body.reset,
        )
    except GaiaConfigError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    return _thinking_view(model_id, options, native)


#: Models whose chosen context size waits for the model to stop being busy.
_pending_context_reload: set = set()


def apply_pending_context_reload() -> List[str]:
    """Reload each model whose context size was chosen while it was busy.

    Called when a chat turn or a warm-up ends. A model that is busy again, or
    a reload already running, keeps waiting. Returns the models reloaded.

    Raises:
        ProviderError: Lemonade could not be read; the models keep waiting.
    """
    if not _pending_context_reload:
        return []
    from .._chat_helpers import _active_sse_handlers

    if _active_sse_handlers or _warming_up():
        return []
    from gaia.llm.lemonade_choice import is_users_server

    health = _read_health()
    if is_users_server(_base_url()):
        logger.info(
            "Not reloading %s for a new context size: GAIA is set to use your "
            "own Lemonade. The size applies the next time the model loads.",
            ", ".join(sorted(_pending_context_reload)),
        )
        _pending_context_reload.clear()
        return []
    started = []
    for model_id in sorted(_pending_context_reload):
        try:
            view = _context_view(model_id)
        except HTTPException as e:
            if e.status_code == 503:
                continue  # Lemonade is briefly unreadable; try after the next turn.
            # Said once, not after every turn: the size applies at its next load.
            logger.warning(
                "Not reloading %s for its new context size: %s. The size "
                "applies the next time the model loads.",
                model_id,
                e.detail,
            )
            _pending_context_reload.discard(model_id)
            continue
        wanted = view["chosen"] or view["automatic"]
        if not view["loaded_ctx"] or view["loaded_ctx"] == wanted:
            _pending_context_reload.discard(model_id)
            continue
        if _busy_reason(_chat_entry(health, model_id), False) is not None:
            continue
        # Again, after the reads above: a turn may have started meanwhile.
        if _active_sse_handlers or _warming_up():
            break
        if not _start_reload(model_id, server_up=True):
            break
        _pending_context_reload.discard(model_id)
        started.append(model_id)
    return started


# ── Models the user adds from a Hugging Face link ─────────────────────────


class CustomModelRequest(BaseModel):
    """``quant`` picks a quantization; None lets GAIA choose one that fits."""

    url: str
    quant: Optional[str] = None


def _inspect_custom(body: CustomModelRequest) -> Dict[str, Any]:
    from gaia.config import GaiaConfigError
    from gaia.llm.custom_models import inspect_link

    try:
        system_info = _read_system_info()
        backend = _preferred_backend()
        catalog = _lemonade_catalog()
    except ProviderError as e:
        _raise(e)
    try:
        return inspect_link(
            body.url,
            system_info=system_info,
            preferred_backend=backend,
            variant=(body.quant or "").strip() or None,
            catalog=catalog,
        )
    except GaiaConfigError as e:
        # A broken custom_models entry: say how to fix it, not a bare 500.
        raise HTTPException(status_code=500, detail=str(e)) from e


def _lemonade_catalog() -> List[Dict[str, Any]]:
    status, body = _lemonade("GET", "models?show_all=true")
    if status >= 400:
        failed = _ModelListFailed if status >= 500 else ProviderError
        raise failed(f"Lemonade answered /models with HTTP {status}.")
    return _model_entries(body)


def _catalog_recipes(model_id: str) -> List[Optional[str]]:
    """Recipes Lemonade's catalog lists for *model_id*.

    The same allowlist the per-turn guard applies, so a model the guard
    would refuse can never be saved as the Custom model ID.
    """
    catalog = _lemonade_catalog()
    entries = {e["id"]: e for e in catalog if isinstance(e, dict) and e.get("id")}
    return recipes_in_catalog(model_id, entries, lambda: {"data": catalog})


@router.post(
    "/api/providers/local/custom/check",
    response_model=CustomModelReport,
    response_model_exclude_unset=True,
)
def check_custom_model(body: CustomModelRequest) -> Dict[str, Any]:
    """Check a pasted link without saving or downloading anything."""
    return _inspect_custom(body)


@router.post(
    "/api/providers/local/custom",
    response_model=CustomModelAdded,
    response_model_exclude_unset=True,
)
def add_custom_model(body: CustomModelRequest) -> Dict[str, Any]:
    """Check a pasted link and, when it passes, add the model to the list."""
    from gaia.config import GaiaConfigError
    from gaia.llm.custom_models import CustomModelError
    from gaia.llm.custom_models import add_custom_model as save

    report = _inspect_custom(body)
    if not report["ok"]:
        raise HTTPException(status_code=422, detail=report["error"])
    try:
        entry = save(report)
    except CustomModelError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {"model": entry, "report": report}


def _delete_from_lemonade(entry: Dict[str, Any]) -> None:
    """Delete an added model from Lemonade if it registered it; nothing otherwise."""
    from gaia.llm.custom_models import listed_entry

    listed = listed_entry(_lemonade_catalog(), entry)
    if listed is None:
        return
    status, result = _lemonade("POST", "delete", {"model_name": listed})
    if status >= 400:
        detail = (result.get("error") or {}) if isinstance(result, dict) else {}
        message = detail.get("message") if isinstance(detail, dict) else detail
        raise ProviderError(
            f"Lemonade could not delete {listed} (HTTP {status}): "
            f"{message or 'no reason given'}. The model is still in your list; "
            "try again once nothing is using it.",
            status=502,
        )


@router.delete(
    "/api/providers/local/custom/{model_id}",
    response_model=CustomModelRemoved,
    response_model_exclude_unset=True,
)
def remove_custom_model(
    model_id: str, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Remove a model the user added, and delete its download."""
    with model_choice_lock:
        return _remove_custom_model(model_id, db)


def _remove_custom_model(model_id: str, db: ChatDatabase) -> Dict[str, Any]:
    from gaia.config import GaiaConfigError
    from gaia.llm.custom_models import CustomModelError
    from gaia.llm.custom_models import remove_custom_model as forget
    from gaia.llm.lemonade_client import _model_ids_match

    before = _running_model(db)
    try:
        result = forget(model_id, _delete_from_lemonade)
    except CustomModelError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ProviderError as e:
        _raise(e)
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    if _model_ids_match(db.get_setting(PICKED_MODEL_SETTING), result["removed"]):
        db.set_setting(PICKED_MODEL_SETTING, None)
    if _model_ids_match(db.get_setting("custom_model"), result["removed"]):
        # Back to the model picked under Model, as clearing the field does.
        after = model_after_clearing_custom(db, removing=True)
        db.set_setting("custom_model", after)
        if after:
            try:
                _write_config_keys(
                    {"last_provider": _saved_provider(after), "last_model": after}
                )
            except ProviderError as e:
                _raise(e)
    now = _running_model(db)
    if now and provider_of(now) == LOCAL and not _model_ids_match(now, before):
        from gaia.ui import warmup

        # Chat moved to another model: load it, as picking it would.
        warmup.request_warm_up("model removed", fresh=True, model=now)
    return result


def _running_model(db: ChatDatabase) -> Optional[str]:
    """The model new turns run on; None when the config can't say."""
    from gaia.config import GaiaConfigError

    from ..database import resolved_default_model

    chosen = (db.get_setting("custom_model") or "").strip()
    try:
        return chosen or resolved_default_model()
    except GaiaConfigError as e:
        # The model list reports the config; nothing is loaded meanwhile.
        logger.warning("Can't tell which model chat runs on: %s", e)
        return None


# ── Live status of the local model (sidebar popover) ──────────────────────


def _chat_entry(
    health: Dict[str, Any], expected: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """The loaded local chat model: *expected* when it is loaded, else the root's."""
    from gaia.llm.lemonade_client import _model_ids_match
    from gaia.llm.model_server_info import is_chat_model_entry

    loaded = [
        m
        for m in health.get("all_models_loaded") or []
        if is_chat_model_entry(m) and m.get("recipe") != "cloud"
    ]
    for m in loaded:
        if expected and _model_ids_match(m.get("model_name"), expected):
            return m
    root = str(health.get("model_loaded") or "").lower()
    for m in loaded:
        if root and str(m.get("model_name") or "").lower() == root:
            return m
    return loaded[0] if loaded else None


def _memory_view(
    system_info: Dict[str, Any], model_id: Optional[str], ctx: Optional[int]
) -> Dict[str, Any]:
    """Total and free memory of the pool models load into, and this model's share."""
    from gaia.llm.lemonade_client import find_model_requirement
    from gaia.llm.model_fit import (
        capacity_from_system_info,
        free_memory,
        kv_cache_gb,
        read_os_memory,
        required_memory_gb,
        runtime_extra_gb,
    )

    capacity = capacity_from_system_info(system_info)
    # This PC's free memory says nothing about a Lemonade on another machine.
    free = (
        free_memory(system_info, read_os_memory())
        if _is_local_url(_base_url())
        else None
    )
    req = find_model_requirement(model_id) if model_id else None
    model_gb = None
    if req is not None and req.loaded_gb:
        model_gb = required_memory_gb(
            req.loaded_gb, kv_cache_gb(req.kv_bytes_per_token, ctx or req.min_ctx_size)
        )
    elif model_id:
        # Unknown KV cost: weights, the shared margin and Loom's own runtime.
        row = _listed(_list_models(LOCAL, offer_optional=False), model_id) or {}
        size = row.get("size_gb")
        if isinstance(size, (int, float)) and size > 0:
            model_gb = required_memory_gb(
                size, runtime_extra_gb(row.get("recipe"), size)
            )
    return {
        "source": capacity.memory_source,
        "total_gb": round(capacity.memory_gb, 1),
        # The OS also counts RAM outside the GPU pool, so free is bounded by what
        # the pool has left once this model is in it.
        "free_gb": (
            round(
                min(
                    free.total_free_gb, max(0.0, capacity.memory_gb - (model_gb or 0.0))
                ),
                1,
            )
            if free
            else None
        ),
        "model_gb": round(model_gb, 1) if model_gb else None,
    }


#: Why Restart waits, worded for each cause of a busy model.
_BUSY_DETAIL = {
    "warm_up": "GAIA is getting the model ready for a new chat. Restart it once that finishes.",
    "request": "The model is answering a request. Restart it once that finishes.",
}


def _warming_up() -> bool:
    from .. import warmup

    return warmup.warm_up_status().get("state") == warmup.WARMING


def _busy_reason(entry: Optional[Dict[str, Any]], warming: bool) -> Optional[str]:
    """``warm_up`` while GAIA primes a new chat, ``request`` while it answers one."""
    # The warm-up's first load lists no model yet, so it counts with or without one.
    if warming:
        return "warm_up"
    return "request" if entry and entry.get("is_busy") else None


#: ``all_models_loaded[].status`` values for a model that cannot answer yet.
_LOADING_STATUSES = frozenset({"loading", "starting", "initializing", "warming"})


@router.get(
    "/api/providers/local/status",
    dependencies=[Depends(require_ui_header)],
    response_model=LocalStatusResponse,
    response_model_exclude_unset=True,
)
def local_status(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """Loaded / warming / idle / stopped, with device, memory and context window."""
    from gaia.llm.model_device import describe_placement
    from gaia.llm.model_fit import ModelFitError
    from gaia.llm.model_server_info import entry_ctx_size

    from .. import warmup

    active = _active_view(db)
    view: Dict[str, Any] = {
        "state": "stopped",
        "active_model": active["model"],
        "active_display_name": active["display_name"],
        "active_remote": active["remote"],
        "model": None,
        "display_name": None,
        "placement": None,
        "ctx_size": None,
        "memory": None,
        "memory_error": None,
        "error": None,
        "error_detail": None,
        # "model_server_down" lets the UI word that failure in its own language.
        "error_cause": None,
        "base_url": None,
        "owner": None,
        "busy": False,
        "busy_reason": None,
        "restarting": _restart_lock.locked(),
        "restart_error": _restart_error,
    }
    try:
        view["base_url"] = _base_url()
        view["owner"] = _server_owner(view["base_url"])
        health = _read_health()
        system_info = _read_hardware()
    except ProviderError as e:
        down = e.status == 503 and view["base_url"]
        view["error"] = (
            f"The model server isn't answering at {view['base_url']}. "
            + (
                "Restart starts it."
                if view["owner"] == "gaia"
                else "GAIA doesn't start a server it doesn't run; start it yourself."
            )
            if down
            else str(e)
        )
        view["error_detail"] = str(e)
        view["error_cause"] = "model_server_down" if down else None
        return view
    entry = _chat_entry(health, active["model"])
    warming = warmup.warm_up_status().get("state") == warmup.WARMING
    if entry is None:
        view["state"] = "warming" if warming else "idle"
        view["busy"] = warming
        view["busy_reason"] = _busy_reason(None, warming)
    else:
        name = str(entry.get("model_name") or "")
        # "in_use" is a loaded model answering a request, not one still loading.
        loading = entry.get("status") in _LOADING_STATUSES
        view["state"] = "warming" if loading or warming else "loaded"
        busy_reason = _busy_reason(entry, warming)
        view["busy"] = busy_reason is not None
        view["busy_reason"] = busy_reason
        view["model"] = name
        view["display_name"] = display_name(name)
        try:
            backend = _preferred_backend()
        except ProviderError as e:
            view["error"] = str(e)
            backend = None
        view["placement"] = describe_placement(
            entry.get("recipe"), entry, system_info, backend
        )
        view["ctx_size"] = entry_ctx_size(entry)
    try:
        view["memory"] = _memory_view(system_info, view["model"], view["ctx_size"])
    except (ModelFitError, ProviderError) as e:
        view["memory_error"] = str(e)
    return view


_restart_lock = threading.Lock()
#: Why the last restart failed, shown in the status popover until the next one.
_restart_error: Optional[str] = None


def _restart_job(model_id: str, server_up: bool) -> None:
    """Reload *model_id* through GAIA's checked load path, then free ``_restart_lock``."""
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        _forget_fitted_ctx,
        resolve_lemonade_base_url,
    )
    from gaia.llm.lemonade_manager import LemonadeManager

    global _restart_error
    try:
        if server_up:
            # pylint: disable=protected-access
            # A reload the user asked for loads at the size Settings shows.
            LemonadeClient(verbose=False)._ensure_model_loaded(
                model_id, force=True, resize=True
            )
        else:
            # A start-up load re-measures too, rather than reuse this process's window.
            _forget_fitted_ctx(resolve_lemonade_base_url(), model_id)
            if not LemonadeManager.ensure_ready(quiet=True, model=model_id):
                raise RuntimeError(
                    "the model server did not start; see ~/.gaia/gaia.log for "
                    "why, then press Restart again"
                )
    except Exception as e:  # noqa: BLE001 - surfaced in /local/status and the log
        logger.error("Restarting the local model %s failed: %s", model_id, e)
        _restart_error = f"Restarting {display_name(model_id)} failed: {e}"
    finally:
        _restart_lock.release()


def _start_reload(model_id: str, server_up: bool) -> bool:
    """Start a reload in the background; False when one is already running."""
    global _restart_error
    if not _restart_lock.acquire(blocking=False):
        return False
    _restart_error = None
    threading.Thread(
        target=_restart_job,
        args=(model_id, server_up),
        daemon=True,
        name="gaia-model-restart",
    ).start()
    return True


class RestartRequest(BaseModel):
    """``confirm`` is required to reload a model on a server GAIA does not run."""

    confirm: bool = False


@router.post(
    "/api/providers/local/restart",
    status_code=202,
    response_model=LocalRestartResponse,
    response_model_exclude_unset=True,
)
def restart_local(
    body: Optional[RestartRequest] = None, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Start the model server if it is stopped, then reload the chat model.

    Reloads the model already loaded (or the active one), so nothing another
    session relies on is swapped out.
    """
    active = _active_view(db)
    try:
        health = _read_health()
        entry = _chat_entry(health)
        busy_reason = _busy_reason(entry, _warming_up())
        if busy_reason is not None:
            raise HTTPException(status_code=409, detail=_BUSY_DETAIL[busy_reason])
        model_id = str(entry.get("model_name")) if entry else active["model"]
        server_up = True
    except ProviderError as e:
        if e.status != 503:
            _raise(e)
        model_id, server_up = active["model"], False
    if not model_id:
        raise HTTPException(status_code=409, detail=active["config_error"])
    try:
        base = _base_url()
    except ProviderError as e:
        _raise(e)
    owner = _server_owner(base)
    if owner != "gaia" and not server_up:
        raise HTTPException(
            status_code=409,
            detail=(
                f"The model server at {base} isn't GAIA's, so GAIA doesn't start "
                "it. Start it the way you usually do."
            ),
        )
    if owner != "gaia" and not (body and body.confirm):
        raise HTTPException(
            status_code=409,
            detail=(
                f"This reloads {display_name(model_id)} on your Lemonade at {base}. "
                "Other apps using it are interrupted while it reloads. Confirm to "
                "go ahead."
            ),
        )
    # A stopped server is started even for a cloud model: it relays that model too.
    if server_up and _is_cloud(model_id):
        raise HTTPException(
            status_code=422,
            detail="The active model runs in the cloud; nothing to restart.",
        )
    if not _start_reload(model_id, server_up):
        raise HTTPException(status_code=409, detail="A restart is already running.")
    return {"status": "restarting", "model": model_id, "starting_server": not server_up}
