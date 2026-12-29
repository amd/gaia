# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""AMD LLM gateway support, via Lemonade's cloud offload.

Lemonade >= 11.8 can register any OpenAI-compatible endpoint as a *cloud
provider* and expose its models in its own ``/api/v1/models`` under a
``<provider>.`` namespace. Registering the AMD gateway that way means every
GAIA agent can address a gateway model with no new LLM client — see
``docs/guides/llm-gateway.mdx``. Claude models are the exception in Python
clients: they go to the gateway's Anthropic route directly
(``GatewayClaudeProvider``), the only route that honours prompt caching.
gaiacpp reaches them through Lemonade, uncached.

**No API token is ever written to a GAIA file.** Tokens go straight to
Lemonade's ``POST /api/v1/cloud/auth``, which holds them in process memory only.
Because that is lost on restart, a copy also goes to the OS credential store
(DPAPI / Keychain / SecretService) and is replayed from there — encrypted at
rest, and refused outright if only a plaintext keyring backend is available.
``LEMONADE_AMD_API_KEY`` in Lemonade's environment still takes precedence. The
file this module writes (``~/.gaia/gateway.json``) records the base URL, which
models the user enabled, and learned model capabilities; it has no field a
secret could occupy.
"""

import json
import os
import socket
import sys
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

import requests

from gaia.config import GAIA_CONFIG_DIR
from gaia.credential_shapes import redact_url_userinfo
from gaia.daemon.paths import _replace_file
from gaia.llm.lemonade_client import (
    CLOUD_RECIPE,
    LemonadeClient,
    LemonadeClientError,
    LemonadeVersionError,
    catalog_context_window,
    check_lemonade_version,
    lemonade_auth_headers,
    resolve_lemonade_api_key,
)
from gaia.llm.lemonade_launcher import describe_start_hint
from gaia.llm.local_only import (
    CloudDisabledError,
    cloud_blocked,
    local_only_key_message,
)
from gaia.llm.retry import http_body_text
from gaia.llm.surface_hints import (
    TUI_GATEWAY_INSTALL_HINT,
    TUI_GATEWAY_KEY_HINT,
    TUI_MODEL_SWITCH_HINT,
)
from gaia.logger import get_logger
from gaia.this_pc import proxies_for
from gaia.version import LEMONADE_MIN_VERSION

log = get_logger(__name__)

# Lemonade namespaces discovered models as "<provider>.<id>", so this is also
# the prefix of every gateway model id GAIA will see.
GATEWAY_PROVIDER = "amd"

# The NAME of the env var Lemonade resolves for this provider — never its
# value, so it is safe to print. Set it in *Lemonade's* environment (not your
# shell) for a token that survives a restart.
GATEWAY_ENV_VAR = f"LEMONADE_{GATEWAY_PROVIDER.upper()}_API_KEY"

# AMD's gateway. `llm.amd.com` is the SSO-gated portal, not the API — every
# path there redirects to Okta. The OpenAI-compatible surface is the Unified
# API on a separate host, verified live: `<base>/models` lists 76 models and
# `<base>/chat/completions` returns real completions.
DEFAULT_GATEWAY_BASE_URL = os.getenv(
    "GAIA_GATEWAY_BASE_URL", "https://llm-api.amd.com/Unified/v1"
)

# The gateway is Azure API Management, which authenticates on its own
# subscription-key header rather than a bearer token. AMD's sample sends the key
# in `Authorization: Bearer` as well, but only because the OpenAI SDK requires
# an `api_key`; the gateway ignores it. Verified: the APIM header alone returns
# 200, and `Authorization: Bearer` alone returns 401 "missing subscription key".
# That matters because Lemonade can carry exactly one auth header.
DEFAULT_AUTH_HEADER_NAME = "Ocp-Apim-Subscription-Key"
DEFAULT_AUTH_HEADER_PREFIX = ""

# The gateway's Anthropic Messages route. Its OpenAI-style route, which
# Lemonade calls, ignores cache_control, so Python clients send Claude here: this
# route serves a repeated prompt prefix from cache. Same host, same APIM key.
GATEWAY_ANTHROPIC_ENV_VAR = "GAIA_GATEWAY_ANTHROPIC_BASE_URL"
AMD_GATEWAY_ANTHROPIC_BASE_URL = "https://llm-api.amd.com/Anthropic"

# Ordered preference for the picker, best first. The first match is what GAIA
# selects automatically when a gateway is connected with nothing chosen yet.
#
# `DeepSeek-V4.1-Flash` leads: it streams on the gateway (checked live) and is
# the fastest model in the agent benchmark. A default must stream — GAIA's agent
# path streams, and a model that returns zero tokens on a stream hands a new user
# an agent that produces nothing. `Gemma-4-31B` is the fallback: on-prem, no
# per-token cost. `deepseek-v4.1-flash` does not match `DeepSeek-V4-Flash`.
#
# Matching is lowercase-substring: the gateway mixes casing across its
# catalogue (`Claude-Opus-5` sits next to `claude-opus-4.8`).
PREFERRED_MODEL_HINTS = (
    "deepseek-v4.1-flash",
    "gemma-4-31b",
    "claude-opus-5",
    "claude-sonnet-5",
)

# Older name, kept so existing imports keep working.
RECOMMENDED_HINTS = PREFERRED_MODEL_HINTS


def preference_rank(model_id: str) -> int:
    """Position in ``PREFERRED_MODEL_HINTS``; unlisted models sort last.

    Explicit ranking rather than alphabetical: sorting the recommended models
    by name put `Claude-Opus-5` ahead of `Gemma-4-31B`, which made the one
    model that cannot stream the default.
    """
    lowered = model_id.lower()
    for i, hint in enumerate(PREFERRED_MODEL_HINTS):
        if hint in lowered:
            return i
    return len(PREFERRED_MODEL_HINTS)


GATEWAY_STATE_FILE = Path(
    os.getenv("GAIA_GATEWAY_FILE", str(GAIA_CONFIG_DIR / "gateway.json"))
)

_REQUEST_TIMEOUT = 30
# Reading Lemonade's auth state on the Claude route must not stall a chat turn.
STATUS_PROBE_TIMEOUT = 5
# Registration and auth trigger upstream model discovery, which is slower.
_DISCOVERY_TIMEOUT = 60
# Bounds the wait on a mistyped host: a DNS failure to a non-existent domain
# can otherwise take ~30s, which reads as a hang rather than an answer.
_PROBE_TIMEOUT = 12


# One reachability check: long enough for a slow link, short enough that an
# offline network answers before the user gives up on the list.
REACH_TIMEOUT = 4.0


class GatewayUnreachable(Exception):
    """The gateway's host does not resolve or does not answer. No key was sent."""

    def __init__(self, host: str, reason: str):
        self.host = host
        self.reason = reason
        super().__init__(f"Can't reach {host}. It needs AMD's network or VPN")


def check_reachable(base_url: Optional[str] = None) -> None:
    """Raise :class:`GatewayUnreachable` unless ``base_url``'s host answers.

    ``None`` checks :data:`DEFAULT_GATEWAY_BASE_URL`.
    """
    url = urlparse(base_url or DEFAULT_GATEWAY_BASE_URL)
    if not url.hostname:
        raise ValueError(
            f"gateway URL {redact_url_userinfo(base_url)!r} has no host to check"
        )
    port = url.port or (80 if url.scheme == "http" else 443)
    try:
        socket.create_connection((url.hostname, port), timeout=REACH_TIMEOUT).close()
    except OSError as e:
        raise GatewayUnreachable(url.hostname, str(e)) from e


class GatewayError(Exception):
    """Raised when a gateway operation fails.

    Messages name what failed, what to do about it, and where to look.
    """


class GatewayBlockedError(GatewayError, CloudDisabledError):
    """Local only is on, so no gateway token is handed to Lemonade."""


@dataclass
class GatewayModel:
    """A model discovered from the gateway."""

    id: str
    labels: List[str] = field(default_factory=list)
    ctx_size: Optional[int] = None

    @property
    def upstream_id(self) -> str:
        """The gateway's own name for this model, without GAIA's namespace."""
        prefix = f"{GATEWAY_PROVIDER}."
        return self.id[len(prefix) :] if self.id.startswith(prefix) else self.id

    @property
    def recommended(self) -> bool:
        lowered = self.id.lower()
        return any(hint in lowered for hint in RECOMMENDED_HINTS)

    @property
    def tool_calling(self) -> bool:
        return "tool-calling" in self.labels


@dataclass
class GatewayStatus:
    """Provider registration and auth state, from Lemonade's system-info."""

    installed: bool
    base_url: Optional[str] = None
    env_var_set: bool = False
    runtime_key_set: bool = False
    models_discovered: int = 0
    warnings: List[str] = field(default_factory=list)

    @property
    def authenticated(self) -> bool:
        return self.env_var_set or self.runtime_key_set


@dataclass
class GatewayState:
    """Non-secret gateway preferences persisted to ``~/.gaia/gateway.json``.

    There is deliberately no token field. Adding one would put a secret on
    disk, which the whole design exists to avoid.
    """

    base_url: str = DEFAULT_GATEWAY_BASE_URL
    enabled_models: List[str] = field(default_factory=list)
    active_model: Optional[str] = None
    # Models this gateway accepts a streaming request for and then sends no
    # tokens. Nothing advertises it, so it is learned by trying; remembering it
    # means the empty stream is paid once ever rather than once per launch.
    non_streaming_models: List[str] = field(default_factory=list)
    # Native tool calling, learned by one probe per model when the catalog's
    # labels don't say: the AMD gateway labels no model ``tool-calling``, yet
    # most take ``tools=``.
    tool_calling_models: List[str] = field(default_factory=list)
    no_tool_calling_models: List[str] = field(default_factory=list)
    # When a model's tool-calling probe last failed, ``{model_id: "<UTC ISO>"}``,
    # so a down gateway is not re-probed at every start.
    tool_calling_probe_failures: Dict[str, str] = field(default_factory=dict)
    # Whether a model reasons when sent ``reasoning_effort``, learned the same
    # way: the gateway's catalog says nothing about it.
    reasoning_models: List[str] = field(default_factory=list)
    no_reasoning_models: List[str] = field(default_factory=list)
    reasoning_probe_failures: Dict[str, str] = field(default_factory=dict)
    # Models whose last call came back "not found" (HTTP 404) from the cloud
    # provider, keyed by id: ``{"status": 404, "at": "<UTC ISO time>"}``. A
    # later successful call clears the entry. Nothing switches models on it —
    # it exists so the user is told before the next turn fails the same way.
    unavailable_models: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def unavailable(self, model_id: Optional[str]) -> Optional[Dict[str, Any]]:
        """The recorded failure for *model_id*, or None when none is recorded."""
        if not model_id:
            return None
        entry = self.unavailable_models.get(model_id)
        return dict(entry) if entry else None

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "GatewayState":
        target = path or GATEWAY_STATE_FILE
        if not target.exists():
            return cls()
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise GatewayError(
                f"Gateway settings at {target} could not be read: {e}. "
                f"Delete the file to start fresh, then re-run `gaia gateway install`."
            ) from e
        if not isinstance(raw, dict):
            raise GatewayError(
                f"Gateway settings at {target} hold a JSON "
                f"{type(raw).__name__}, not an object. Fix the file or delete it "
                f"to start fresh, then re-run `gaia gateway install`."
            )
        return cls(
            base_url=raw.get("base_url") or DEFAULT_GATEWAY_BASE_URL,
            enabled_models=list(raw.get("enabled_models") or []),
            active_model=raw.get("active_model"),
            non_streaming_models=list(raw.get("non_streaming_models") or []),
            tool_calling_models=list(raw.get("tool_calling_models") or []),
            no_tool_calling_models=list(raw.get("no_tool_calling_models") or []),
            tool_calling_probe_failures={
                str(k): str(v)
                for k, v in (raw.get("tool_calling_probe_failures") or {}).items()
            },
            # ``own_tool_markup_models`` is not read: own markup switches only
            # the session that wrote it, never later ones.
            reasoning_models=list(raw.get("reasoning_models") or []),
            no_reasoning_models=list(raw.get("no_reasoning_models") or []),
            reasoning_probe_failures={
                str(k): str(v)
                for k, v in (raw.get("reasoning_probe_failures") or {}).items()
            },
            unavailable_models={
                str(k): dict(v)
                for k, v in (raw.get("unavailable_models") or {}).items()
                if isinstance(v, dict)
            },
        )

    def save(self, path: Optional[Path] = None) -> None:
        target = path or GATEWAY_STATE_FILE
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "base_url": self.base_url,
            "enabled_models": self.enabled_models,
            "active_model": self.active_model,
            "non_streaming_models": sorted(self.non_streaming_models),
            "tool_calling_models": sorted(self.tool_calling_models),
            "no_tool_calling_models": sorted(self.no_tool_calling_models),
            "tool_calling_probe_failures": dict(
                sorted(self.tool_calling_probe_failures.items())
            ),
            "reasoning_models": sorted(self.reasoning_models),
            "no_reasoning_models": sorted(self.no_reasoning_models),
            "reasoning_probe_failures": dict(
                sorted(self.reasoning_probe_failures.items())
            ),
            "unavailable_models": dict(sorted(self.unavailable_models.items())),
        }
        # Another GAIA process reading mid-write must never see half a file.
        fd, tmp = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(payload, indent=2) + "\n")
            # Preferences, not secrets, but this sits next to config.json in a
            # user-private directory, so match its posture.
            try:
                os.chmod(tmp, 0o600)
            except OSError as e:
                log.debug(f"Could not tighten permissions on {tmp}: {e}")
            _replace_file(Path(tmp), target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError as e:
                log.debug(f"Could not remove {tmp}: {e}")
            raise


def clear_default_model_if(
    model_id: Optional[str], *, provider_removed: bool = False
) -> bool:
    """Clear saved choices that depended on a removed model or provider.

    Apps restore their last choice before checking the global default. Either
    choice can use the gateway even when it has no active model. Disabling a
    single model keeps its existing, narrower default-only behavior.
    """
    if not model_id and not provider_removed:
        return False

    from gaia.config import GaiaConfig, GaiaConfigError
    from gaia.llm.hybrid import HybridConfigError, HybridSettings, is_hybrid_model

    def uses_gateway(value: Optional[str], cfg: GaiaConfig) -> bool:
        if is_hybrid_model(value):
            settings = HybridSettings.load(cfg)
            routes = (
                settings.cheap_model,
                settings.strong_model,
                settings.classifier_model,
            )
            return any(
                route.strip().startswith(f"{GATEWAY_PROVIDER}.") for route in routes
            )
        return isinstance(value, str) and value.strip().startswith(
            f"{GATEWAY_PROVIDER}."
        )

    def changes(cfg: GaiaConfig) -> Dict[str, Any]:
        if not provider_removed:
            return {"default_model": ""} if cfg.default_model == model_id else {}
        patch: Dict[str, Any] = {}
        if uses_gateway(cfg.default_model, cfg):
            patch["default_model"] = ""
        if uses_gateway(cfg.last_model, cfg):
            patch.update(last_model=None, last_provider=None)
        # Switching back to Cloud can otherwise restore the removed model.
        for name in ("run_profiles", "remote_profiles"):
            profiles = cfg.get(name)
            retained = {
                mode: profile
                for mode, profile in profiles.items()
                if not uses_gateway(profile.get("chat"), cfg)
            }
            if retained != profiles:
                patch[name] = retained
        return patch

    cleared = False

    def clear(cfg: GaiaConfig) -> None:
        nonlocal cleared
        for key, value in changes(cfg).items():
            cfg.set(key, value)
            cleared = True

    try:
        # Avoid writing a config for unrelated choices. Recheck under the
        # settings lock so a newer choice made by another app survives.
        if not changes(GaiaConfig.load()):
            return False
        GaiaConfig.update(clear)
        return cleared
    except (GaiaConfigError, HybridConfigError, OSError) as e:
        # Surfaced rather than swallowed: the caller reports it alongside the
        # operation that triggered it.
        raise GatewayError(
            f"Removed the gateway model but could not clear GAIA's saved "
            f"model choices ({e}). {TUI_MODEL_SWITCH_HINT}"
        ) from e


def mark_model_unavailable(model_id: str, status: int = 404) -> None:
    """Record that the cloud provider answered *status* for *model_id*."""
    if not model_id:
        return
    state = GatewayState.load()
    state.unavailable_models[model_id] = {
        "status": status,
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    state.save()


def clear_model_unavailable(model_id: Optional[str]) -> bool:
    """Drop a recorded failure for *model_id*. True when one was recorded."""
    if not model_id:
        return False
    state = GatewayState.load()
    if state.unavailable_models.pop(model_id, None) is None:
        return False
    state.save()
    return True


def describe_unavailable(model_id: str, entry: Dict[str, Any]) -> str:
    """One plain line saying *model_id* last failed, and what to do about it."""
    when = str(entry.get("at") or "").replace("T", " ").rstrip("Z")
    when = f" on {when} UTC" if when else ""
    return (
        f"{model_id} answered HTTP {entry.get('status', 404)}{when} — it is not "
        f"deployed, was renamed, or your account lost access. Pick another with "
        f"`gaia gateway models` then `gaia gateway use <id>`, or recheck it with "
        f"`gaia gateway test --model {model_id}`."
    )


# Slot name in the OS credential store. Namespaced by provider so a second
# gateway would not collide.
GATEWAY_SECRET_NAME = f"gateway:{GATEWAY_PROVIDER}"


def remember_token(token: str) -> None:
    """Keep the token in the OS credential store so it survives a restart.

    Lemonade holds a token in memory only, which means re-entering it every
    time Lemonade restarts — several times a day for anyone running an agent
    harness. This is the one place GAIA persists it, and it is encrypted at
    rest by the OS (DPAPI on Windows, Keychain on macOS, SecretService on
    Linux). ``verify_keyring_backend`` refuses plaintext backends, so it cannot
    quietly become a readable file.

    Still never written to ``gateway.json`` or any other GAIA file.
    """
    from gaia.connectors.store import peek_secret, save_secret

    save_secret(GATEWAY_SECRET_NAME, token)
    # Read it back. keyring's null backend — which a headless Linux box or
    # PYTHON_KEYRING_BACKEND=null selects — accepts a write and stores nothing,
    # so the save "succeeds" and the user is told the token was remembered
    # right before being asked for it again. Fail loudly instead.
    if peek_secret(GATEWAY_SECRET_NAME) != token:
        raise GatewayError(_no_credential_store_message())


def _no_credential_store_message(platform: Optional[str] = None) -> str:
    """Why the token could not be remembered, and the fix for THIS platform.

    The remedy differs enough per platform to be worth branching on. The one
    that fits a machine with no desktop session is the environment variable:
    telling someone on a headless server to install and unlock gnome-keyring
    sends them to fix something they cannot fix, and should not want to — a
    machine-scoped credential belongs in the service's environment, not in a
    per-user login keyring.

    Args:
        platform: ``sys.platform`` override. A parameter so tests can pick a
            platform without reassigning the real ``sys.platform``, which
            makes stdlib internals reach for a ``_winapi`` that POSIX lacks.
    """
    platform = platform or sys.platform
    # Shell syntax matters here: a bash `export` line pasted into PowerShell
    # fails, and an error that tells you to run something that does not work
    # is barely better than no error.
    if platform == "win32":
        export = f"$env:{GATEWAY_ENV_VAR} = '<your-token>'"
    else:
        export = f"export {GATEWAY_ENV_VAR}=<your-token>"
    persist = (
        f"Set the token in *Lemonade's* environment instead — Lemonade reads it\n"
        f"  directly, so GAIA does not need to store anything:\n\n"
        f"      {export}\n\n"
        f"  It must be set for the Lemonade process, not just your shell, so set\n"
        f"  it before starting Lemonade: {describe_start_hint().instruction}"
    )

    if platform.startswith("linux"):
        return (
            "The OS credential store did not keep the token, so it cannot be "
            "remembered.\n"
            "  This is normal on a headless Linux session: there is no "
            "gnome-keyring or\n"
            "  kwallet to talk to, and keyring silently falls back to a store "
            "that discards\n"
            "  writes.\n\n"
            f"  {persist}\n\n"
            "  On a Linux desktop, installing and unlocking gnome-keyring or "
            "kwallet also\n"
            "  works. To skip storage entirely, use "
            "`gaia gateway auth --no-remember`."
        )
    if platform == "darwin":
        return (
            "The macOS Keychain did not keep the token, so it cannot be "
            "remembered.\n"
            "  Keychain is built in, so this usually means it is locked, or "
            "PYTHON_KEYRING_BACKEND\n"
            "  is pointing at a null backend — check that first.\n\n"
            f"  {persist}\n\n"
            "  To skip storage entirely, use `gaia gateway auth --no-remember`."
        )
    return (
        "The OS credential store did not keep the token, so it cannot be "
        "remembered.\n"
        "  Windows Credential Manager is built in, so this usually means "
        "PYTHON_KEYRING_BACKEND\n"
        "  is pointing at a null backend — check that first.\n\n"
        f"  {persist}\n\n"
        "  To skip storage entirely, use `gaia gateway auth --no-remember`."
    )


def read_stored_token() -> Optional[str]:
    """The remembered token, or None when none is stored.

    Raises ``GatewayError`` when the OS credential store can't be read, so a
    caller that has no prompt to fall back on can say why.
    """
    try:
        from gaia.connectors.store import peek_secret

        return peek_secret(GATEWAY_SECRET_NAME)
    except Exception as e:  # noqa: BLE001 - keyring backends raise anything
        raise GatewayError(
            f"Could not read the gateway token from the OS credential store: {e}. "
            f"Fix or unlock the credential store, or set {GATEWAY_ENV_VAR} or "
            f"GAIA_GATEWAY_TOKEN in GAIA's environment. "
            f"See https://amd-gaia.ai/docs/guides/llm-gateway."
        ) from e


def recall_token() -> Optional[str]:
    """The remembered token, or None when there is none.

    A keyring that cannot be opened is reported as "no stored token" rather
    than raised: the caller's next step is to prompt, which is the right
    outcome either way. The reason is logged.
    """
    try:
        return read_stored_token()
    except GatewayError as e:
        log.debug(str(e))
        return None


def forget_token() -> bool:
    """Remove the remembered token. True when one was actually stored."""
    from gaia.connectors.store import delete_secret, secret_in_use

    # A weak keyring refuses the read but not the delete.
    had = recall_token() is not None or secret_in_use(GATEWAY_SECRET_NAME)
    delete_secret(GATEWAY_SECRET_NAME)
    return had


def gateway_claude_upstream_id(model_id: Optional[str]) -> Optional[str]:
    """The Anthropic-route id for a gateway Claude model, else None.

    The route takes the catalog id lowercased: ``amd.Claude-Opus-5-5`` is
    ``claude-opus-5-5`` (checked live against every Claude in the catalog).
    """
    prefix = f"{GATEWAY_PROVIDER}."
    if not model_id or not model_id.startswith(prefix):
        return None
    upstream = model_id[len(prefix) :].lower()
    return upstream if upstream.startswith("claude-") else None


def is_amd_gateway(base_url: Optional[str]) -> bool:
    """True when *base_url* is on AMD's gateway host."""
    if not base_url:
        return False
    return (
        urlparse(base_url).hostname == urlparse(AMD_GATEWAY_ANTHROPIC_BASE_URL).hostname
    )


def gateway_anthropic_base_url(state: Optional[GatewayState] = None) -> str:
    """Base URL of the gateway's Anthropic Messages route.

    Only AMD's gateway has a known route. Any other registered gateway needs
    ``GAIA_GATEWAY_ANTHROPIC_BASE_URL``: guessing would send its token to a
    host it was never meant for.
    """
    override = os.getenv(GATEWAY_ANTHROPIC_ENV_VAR)
    if override:
        if urlparse(override).scheme != "https":
            raise GatewayError(
                f"{GATEWAY_ANTHROPIC_ENV_VAR} is {override!r}, but GAIA sends the "
                f"gateway token there, so it must be an https:// URL. Fix or unset it."
            )
        return override.rstrip("/")
    registered = (state or GatewayState.load()).base_url
    if is_amd_gateway(registered):
        return AMD_GATEWAY_ANTHROPIC_BASE_URL
    raise GatewayError(
        f"Claude gateway models are sent to the gateway's Anthropic Messages "
        f"route, and GAIA only knows that route for AMD's gateway — yours is "
        f"{registered}. Set {GATEWAY_ANTHROPIC_ENV_VAR} to its Anthropic base "
        f"URL (the one a Claude Code ANTHROPIC_BASE_URL would use), or pick a "
        f"non-Claude model. See https://amd-gaia.ai/docs/guides/llm-gateway."
    )


STORED_TOKEN_SOURCE = "OS credential store"

_TOKEN_SOURCE_LABELS = {
    GATEWAY_ENV_VAR: f"{GATEWAY_ENV_VAR} from GAIA's environment",
    "GAIA_GATEWAY_TOKEN": "GAIA_GATEWAY_TOKEN from GAIA's environment",
    STORED_TOKEN_SOURCE: "the gateway key GAIA stored in the OS credential store",
}


def describe_token_source(source: str) -> str:
    """A token source name as a user reads it. Never the token itself."""
    return _TOKEN_SOURCE_LABELS.get(source, source)


def _env_gateway_token() -> Optional[tuple[str, str]]:
    """GAIA's gateway token from its own environment, with the variable's name."""
    for name in (GATEWAY_ENV_VAR, "GAIA_GATEWAY_TOKEN"):
        value = os.getenv(name)
        if value and value.strip():
            return value.strip(), name
    return None


def resolve_gateway_token_with_source() -> tuple[str, str]:
    """GAIA's one gateway token, and the non-secret name of where it came from.

    Order: ``LEMONADE_AMD_API_KEY`` then ``GAIA_GATEWAY_TOKEN`` in GAIA's
    environment, then the OS credential store. The Claude route sends this
    token, and ``GatewayManager.ensure_authenticated`` hands Lemonade the same
    one, so the two routes share a single source.
    """
    from_env = _env_gateway_token()
    if from_env:
        return from_env
    token = read_stored_token()
    if token and token.strip():
        return token.strip(), STORED_TOKEN_SOURCE
    raise GatewayError(
        f"No AMD LLM gateway key found, and Claude gateway models need one "
        f"saved where GAIA itself can read it. {TUI_GATEWAY_KEY_HINT} Or set "
        f"{GATEWAY_ENV_VAR} or GAIA_GATEWAY_TOKEN in GAIA's environment. "
        f"See https://amd-gaia.ai/docs/guides/llm-gateway."
    )


def lemonade_token_with_source(
    recall: Optional[Callable[[], Optional[str]]] = None,
    lemonade_url: Optional[str] = None,
    *,
    warn: bool = True,
) -> Optional[tuple[str, str]]:
    """The token to hand Lemonade, and the non-secret name of where it came from.

    GAIA's environment token is the one for AMD's gateway, so, as on the Claude
    route, it goes to Lemonade only while the registered gateway is AMD's (and
    *lemonade_url*, the gateway Lemonade reports, when given). Any other
    gateway gets only the stored token, which ``gaia gateway install`` drops
    when the gateway URL changes. *recall* replaces :func:`recall_token`;
    *warn* False skips the warning about an environment token left unused.
    """
    from_env = _env_gateway_token()
    if from_env:
        registered = GatewayState.load().base_url
        if is_amd_gateway(registered) and (
            lemonade_url is None or is_amd_gateway(lemonade_url)
        ):
            return from_env
        if warn:
            log.warning(
                f"{from_env[1]} in GAIA's environment is used only with AMD's "
                f"gateway, and the registered one is {redact_url_userinfo(lemonade_url or registered)}, "
                f"so GAIA did not give it to Lemonade. Run `gaia gateway auth` "
                f"with a token for that gateway."
            )
    token = (recall or recall_token)()
    return (token, STORED_TOKEN_SOURCE) if token else None


def lemonade_key_conflict(source: str, status: GatewayStatus) -> Optional[str]:
    """Why a token from *source* may not be the key Lemonade uses, else None.

    Lemonade's own ``LEMONADE_AMD_API_KEY`` beats any token GAIA hands it, and
    no API reads it back, so the one copy GAIA can share with it is the same
    variable in GAIA's environment. Any other source is a second copy, which
    may match today and drift later.
    """
    if not status.env_var_set or source == GATEWAY_ENV_VAR:
        return None
    return (
        f"Claude gateway models send {describe_token_source(source)}, while "
        f"your other gateway models use the {GATEWAY_ENV_VAR} Lemonade reads "
        f"from its own environment, which GAIA cannot see. These are two "
        f"copies that can drift apart. To make them one, set {GATEWAY_ENV_VAR} "
        f"to the same key in GAIA's environment. "
        f"See https://amd-gaia.ai/docs/guides/llm-gateway."
    )


def warn_if_claude_token_may_drift(source: str) -> None:
    """Warn when the Claude route's token is a second copy of Lemonade's key.

    Only a warning: GAIA can't read Lemonade's key, so the copies may well
    match. A 401 then names this cause (``explain_rejected_token``).
    """
    try:
        status = GatewayManager().status(timeout=STATUS_PROBE_TIMEOUT)
    except GatewayError as e:
        # No Lemonade answering means no other gateway model is either; a 401
        # re-checks once it is back.
        log.debug(f"Could not read Lemonade's gateway auth state: {e}")
        return
    conflict = lemonade_key_conflict(source, status)
    if conflict:
        log.warning(conflict)


def explain_rejected_token(
    source: Optional[str], status: Optional[GatewayStatus]
) -> str:
    """What to do when the gateway rejects the Claude route's token.

    *status* is Lemonade's gateway auth state, or None when it couldn't be read.
    """
    generic = (
        f"{TUI_GATEWAY_KEY_HINT} If you set {GATEWAY_ENV_VAR} or "
        f"GAIA_GATEWAY_TOKEN, update it too."
    )
    if not source:
        return generic
    if status is not None:
        conflict = lemonade_key_conflict(source, status)
        if conflict:
            return (
                f"If other gateway models still work, those copies differ. {conflict}"
            )
    used = f"Claude used {describe_token_source(source)}."
    if status is None or not status.installed:
        return f"{used} {generic}"
    if status.env_var_set:
        return (
            f"{used} Lemonade reads {GATEWAY_ENV_VAR} from its own environment, "
            f"so if other gateway models still work, the value there differs from "
            f"the one in GAIA's environment. Set the same current key in both."
        )
    if status.runtime_key_set:
        return (
            f"{used} If other gateway models still work, the token Lemonade holds "
            f"is current and GAIA's has gone stale. {TUI_GATEWAY_KEY_HINT}"
        )
    return f"{used} {generic}"


class GatewayManager:
    """Talks to Lemonade's cloud-provider API on behalf of GAIA."""

    def __init__(self, client: Optional[LemonadeClient] = None):
        self.client = client or LemonadeClient(verbose=False)
        self.log = log

    # -- plumbing ---------------------------------------------------------

    @property
    def base_url(self) -> str:
        """Lemonade's own base URL (already ends in ``/api/v1``).

        Raises:
            GatewayError: GAIA's Lemonade is restarting, or the client points
                at a server that is not GAIA's; a token must not go there.
        """
        try:
            return self.client.credential_base_url()
        except LemonadeClientError as e:
            raise GatewayError(str(e)) from e

    @staticmethod
    def _headers(base_url: str) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            **lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url)),
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: Optional[Dict[str, Any]] = None,
        timeout: int = _REQUEST_TIMEOUT,
        redact: bool = False,
    ) -> Dict[str, Any]:
        from gaia.llm.lemonade_choice import setup_change_refusal

        base_url = self.base_url
        url = f"{base_url}/{path.lstrip('/')}"
        refusal = setup_change_refusal(url, method, payload)
        if refusal:
            raise GatewayError(refusal)
        self.log.debug(
            f"{method} {redact_url_userinfo(url)}"
            + ("" if redact else f" {payload or ''}")
        )
        try:
            response = requests.request(
                method,
                url,
                json=payload,
                headers=self._headers(base_url),
                timeout=timeout,
                proxies=proxies_for(url),
            )
        except requests.exceptions.RequestException as e:
            raise GatewayError(
                f"Lemonade Server is not reachable at {redact_url_userinfo(base_url)}: {e}. "
                f"{describe_start_hint().instruction} "
                f"Or point LEMONADE_BASE_URL at a server already running."
            ) from e

        if response.status_code >= 400:
            raise self._http_error(response, method, url)
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as e:
            raise GatewayError(
                f"Lemonade returned a non-JSON response to {method} {redact_url_userinfo(url)}: {e}"
            ) from e

    def _http_error(
        self, response: requests.Response, method: str, url: str
    ) -> GatewayError:
        """Translate a Lemonade error body into an actionable GatewayError."""
        detail = ""
        error_type = ""
        try:
            parsed = response.json()
        except ValueError:
            parsed = None
            detail = http_body_text(response).strip()[:400]
        # Lemonade's 401 says {"error": "<text>"}; its other errors nest an object.
        body = parsed.get("error", {}) if isinstance(parsed, dict) else parsed
        if isinstance(body, dict):
            detail = str(body.get("message", ""))
            error_type = str(body.get("type", ""))
        elif isinstance(body, str):
            detail = body.strip()[:400]

        if response.status_code == 409 and error_type == "auth_conflict":
            return GatewayError(
                f"{GATEWAY_ENV_VAR} is already set in Lemonade's environment, "
                f"so Lemonade refuses to accept a different token at runtime. "
                f"Either keep using that key, or unset {GATEWAY_ENV_VAR} and "
                f"restart Lemonade before setting one here. Claude gateway "
                f"models send the token from GAIA itself, so to keep that key "
                f"they need {GATEWAY_ENV_VAR} set to it in GAIA's environment too."
            )
        if response.status_code == 404 and "cloud" in url:
            # Lemonade answers this until POST /install registers a provider:
            # "Cloud provider 'amd' is not installed. Call POST /v1/install ..."
            # It carries no type of its own, so the message is the only marker.
            if "is not installed" in detail:
                return GatewayError(
                    f"Lemonade at {redact_url_userinfo(self.base_url)} has no cloud provider registered "
                    f"for this gateway, so it cannot accept a token yet. "
                    f"{TUI_GATEWAY_INSTALL_HINT}"
                )
            # An empty type is what an older server's 404 body looks like.
            if error_type in ("", "not_found"):
                from gaia.llm.lemonade_launcher import describe_upgrade_hint

                return GatewayError(
                    f"Lemonade at {redact_url_userinfo(self.base_url)} has no cloud-provider API, so it "
                    f"is older than v{LEMONADE_MIN_VERSION}, the oldest version GAIA "
                    f"supports. {describe_upgrade_hint(self.base_url)}"
                )
        return GatewayError(
            f"{method} {redact_url_userinfo(url)} failed with HTTP {response.status_code}"
            + (f": {detail}" if detail else "")
        )

    # -- provider lifecycle ----------------------------------------------

    def check_reachable(
        self, base_url: str, allow_insecure_http: bool = False
    ) -> Optional[int]:
        """Probe the gateway's own ``/models`` before registering it.

        Returns the number of models it lists, or ``None`` when the endpoint is
        real but wants credentials — which is the normal state before a token
        has been supplied, since a token cannot be set until the provider is
        registered.

        Redirects are deliberately NOT followed. AMD's gateway answers an
        unauthenticated request with ``302 -> /login``, and following that
        lands on an Okta HTML page: a ``200`` that parses as neither JSON nor a
        model list, which would report a correct URL as "not an
        OpenAI-compatible endpoint" and block registration entirely.
        """
        url = f"{base_url.rstrip('/')}/models"
        token = os.getenv(GATEWAY_ENV_VAR) or os.getenv("GAIA_GATEWAY_TOKEN")
        if token and url.lower().startswith("http://") and not allow_insecure_http:
            # Registration and token handoff both refuse plaintext without the
            # opt-in; the probe runs FIRST, so without this it is the one place
            # that puts the credential on the wire in the clear.
            raise GatewayError(
                f"Refusing to send your gateway token to {redact_url_userinfo(url)} over plaintext "
                f"HTTP, where anyone on the network path can read it. Use an "
                f"https:// URL, or pass --allow-insecure-http if this is a "
                f"trusted on-prem endpoint you control."
            )
        # Same header Lemonade will use, so the probe tests the real thing.
        headers = (
            {DEFAULT_AUTH_HEADER_NAME: f"{DEFAULT_AUTH_HEADER_PREFIX}{token}"}
            if token
            else {}
        )
        try:
            response = requests.get(
                url,
                headers=headers,
                timeout=_PROBE_TIMEOUT,
                allow_redirects=False,
                proxies=proxies_for(url),
            )
        except requests.exceptions.RequestException as e:
            raise GatewayError(
                f"Could not reach the gateway at {redact_url_userinfo(url)}: {e}. "
                f"Check the base URL and that you are on the network/VPN that "
                f"can see it."
            ) from e
        # A redirect to a login page and a 401 mean the same thing: the route
        # exists and wants credentials.
        if response.status_code in (301, 302, 303, 307, 308, 401, 403):
            return None
        if response.status_code >= 400:
            raise GatewayError(
                f"The gateway at {redact_url_userinfo(url)} returned HTTP {response.status_code}. "
                f"Check that the base URL includes the API path "
                f"(e.g. .../v1 — AMD's gateway serves /v1, not /api/v1)."
            )
        try:
            body = response.json()
        except ValueError as e:
            raise GatewayError(
                f"{redact_url_userinfo(url)} did not return JSON, so it is not an OpenAI-compatible "
                f"models endpoint: {e}"
            ) from e
        entries = body.get("data") if isinstance(body, dict) else body
        return len(entries) if isinstance(entries, list) else 0

    def install(
        self,
        base_url: str,
        *,
        api_key: Optional[str] = None,
        auth_header_name: Optional[str] = None,
        auth_header_prefix: Optional[str] = None,
        allow_insecure_http: bool = False,
    ) -> Dict[str, Any]:
        """Register the gateway with Lemonade as a cloud provider.

        ``auth_header_name`` / ``auth_header_prefix`` override the APIM
        subscription header GAIA sends by default. Pass
        ``("Authorization", "Bearer ")`` for a bearer-token gateway.

        ``allow_insecure_http`` is required before Lemonade will hold a token
        for an ``http://`` endpoint — it refuses by default rather than send a
        credential in the clear. Needed only for an on-prem gateway without
        TLS; AMD's is https and does not.
        """
        payload: Dict[str, Any] = {
            "backend": "cloud",
            "provider": GATEWAY_PROVIDER,
            "base_url": base_url.rstrip("/"),
            # GAIA's agents speak OpenAI chat completions end to end; the
            # anthropic wire format serves only /v1/messages.
            "wire_format": "openai",
            # Default to the APIM subscription header the gateway actually
            # checks. Sending a bearer token instead returns 401 and, because
            # Lemonade stores a key without validating it, that surfaces only
            # as an empty model list much later.
            "auth_header_name": DEFAULT_AUTH_HEADER_NAME,
            "auth_header_prefix": DEFAULT_AUTH_HEADER_PREFIX,
        }
        if auth_header_name is not None:
            payload["auth_header_name"] = auth_header_name
        if auth_header_prefix is not None:
            payload["auth_header_prefix"] = auth_header_prefix
        if allow_insecure_http:
            payload["allow_insecure_http"] = True
        if api_key:
            if cloud_blocked():
                raise GatewayBlockedError(local_only_key_message("AMD LLM Gateway"))
            payload["api_key"] = api_key

        self._refuse_an_unsupported_server()
        result = self._request(
            "POST", "install", payload=payload, timeout=_DISCOVERY_TIMEOUT, redact=True
        )
        self._reject_key_that_discovered_nothing(result, api_key)
        state = GatewayState.load()
        state.base_url = payload["base_url"]
        state.save()
        return result

    def _refuse_an_unsupported_server(self) -> None:
        """Refuse a Lemonade GAIA does not support before registering with it.

        An old one can answer the install 200 and discover nothing, which
        would otherwise read as a rejected key.
        """
        base_url = self.base_url
        try:
            health = self.client.health_check()
        except LemonadeClientError as e:
            raise GatewayError(
                f"Lemonade at {redact_url_userinfo(base_url)} did not answer its health check, so the "
                f"gateway was not registered: {e}"
            ) from e
        version = health.get("version") if isinstance(health, dict) else None
        try:
            check_lemonade_version(version, base_url)
        except LemonadeVersionError as e:
            raise GatewayError(str(e)) from e

    def _reject_key_that_discovered_nothing(
        self, install_result: Dict[str, Any], api_key: Optional[str]
    ) -> None:
        """Fail loudly when Lemonade took the key but the gateway listed nothing.

        Lemonade stores a key without validating it, so a ``status: success``
        with zero models means the gateway refused the key.

        Only decides when a key was supplied. Without one, zero models is the
        expected pre-auth state and means nothing about the server.
        """
        if not api_key:
            return
        if install_result.get("models_discovered"):
            return
        auth = install_result.get("auth_state") or {}
        if not (auth.get("runtime_key_set") or auth.get("env_var_set")):
            return
        raise GatewayError(
            "Lemonade accepted the gateway registration but discovered no "
            "models, so the gateway rejected the key. Check that the key is "
            "current; scripts/diagnose-gateway-auth.ps1 shows what the gateway "
            "answered."
        )

    def uninstall(
        self, *, on_selection_cleared: Optional[Callable[[], None]] = None
    ) -> Dict[str, Any]:
        """Remove the provider and report a change to saved model choices."""
        result = self._request(
            "POST",
            "uninstall",
            payload={"backend": "cloud", "provider": GATEWAY_PROVIDER},
        )
        state = GatewayState.load()
        previously_active = state.active_model
        state.enabled_models = []
        state.active_model = None
        state.save()
        cleared = clear_default_model_if(previously_active, provider_removed=True)
        if cleared and on_selection_cleared is not None:
            on_selection_cleared()
        return result

    def set_token(self, api_key: str) -> Dict[str, Any]:
        """Hand a token to Lemonade for this session.

        Lemonade keeps it in process memory and never writes it to disk, so it
        is gone on restart. Surviving that is a separate step, and this method
        is not it: callers use ``remember_token`` for the OS credential store,
        or ``LEMONADE_AMD_API_KEY`` in Lemonade's own environment.
        """
        if cloud_blocked():
            raise GatewayBlockedError(local_only_key_message("AMD LLM Gateway"))
        if not api_key or not api_key.strip():
            raise GatewayError(
                "No token supplied. Pass one to `gaia gateway auth`, or set "
                f"{GATEWAY_ENV_VAR} in Lemonade's environment."
            )
        payload: Dict[str, Any] = {
            "provider": GATEWAY_PROVIDER,
            "api_key": api_key.strip(),
        }
        # Lemonade refuses to hold a token for an http:// endpoint unless the
        # caller has opted in. Carry the opt-in already recorded at install so
        # `auth` does not fail on a provider registration that succeeded.
        if GatewayState.load().base_url.lower().startswith("http://"):
            payload["allow_insecure_http"] = True
        return self._request(
            "POST",
            "cloud/auth",
            payload=payload,
            timeout=_DISCOVERY_TIMEOUT,
            redact=True,
        )

    def clear_token(self) -> Dict[str, Any]:
        """Drop the session token. Does not affect the env var."""
        return self._request("DELETE", f"cloud/auth/{GATEWAY_PROVIDER}")

    def ensure_authenticated(
        self, recall: Optional[Callable[[], Optional[str]]] = None
    ) -> bool:
        """Give Lemonade GAIA's gateway token if it has none.

        Lemonade forgets its token on restart, so without this every restart
        means re-entering it. Returns True when the gateway is usable.

        The token is the one the Claude route sends: GAIA's environment first,
        then the remembered one, so both routes authenticate with one key. The
        environment token goes only to AMD's gateway
        (:func:`lemonade_token_with_source`).

        "Usable" means models were discovered, not merely that Lemonade holds a
        key: it stores one without validating it, so a revoked token reports
        authenticated and discovers nothing. Reporting that as success sends the
        caller looking for a missing model instead of an expired key.

        *recall* replaces :func:`recall_token`, so a caller that must not block
        on the credential store can bound the read.

        Raises:
            GatewayError: GAIA uses the user's own server, its gateway
                provider isn't working, and the user hasn't let GAIA set it up
                there; GAIA hands that server no token.
        """
        from gaia.llm.lemonade_choice import (
            is_users_server,
            provider_allowed_on_users_server,
        )

        if cloud_blocked():
            raise GatewayBlockedError(local_only_key_message("AMD LLM Gateway"))
        status = self.status()
        if (
            is_users_server(self.base_url)
            and not provider_allowed_on_users_server(GATEWAY_PROVIDER)
            and not (status.authenticated and status.models_discovered)
        ):
            from gaia.llm.cloud_keys import users_server_provider_message

            raise GatewayError(
                users_server_provider_message(self.base_url, GATEWAY_PROVIDER)
            )
        if not status.installed:
            return False
        if status.authenticated:
            if status.models_discovered:
                return True
            self.log.warning(
                f"The gateway holds a token but advertises no models — it is "
                f"almost certainly rejecting the key. Re-run `gaia gateway "
                f"auth`, or unset {GATEWAY_ENV_VAR} if it is stale."
            )
            return False
        found = lemonade_token_with_source(recall, status.base_url)
        if not found:
            return False
        token = found[0]
        del found
        try:
            result = self.set_token(token)
        except GatewayError as e:
            # A remembered token that the gateway now rejects is worth saying
            # out loud — silently prompting again hides a revoked key.
            self.log.warning(f"GAIA's gateway token was not accepted: {e}")
            return False
        del token
        # Lemonade stores a key without checking it, so this — not the 200 — is
        # where a revoked token first shows.
        if not (result or {}).get("models_discovered"):
            self.log.warning(
                "GAIA's gateway token was stored but discovered no "
                "models, which means the gateway rejected it. Re-run "
                "`gaia gateway auth` with a current token."
            )
            return False
        return True

    def status(self, *, timeout: int = _REQUEST_TIMEOUT) -> GatewayStatus:
        """Registration and auth state for the gateway provider."""
        info = self._request("GET", "system-info", timeout=timeout)
        providers = (info.get("cloud") or {}).get("providers") or []
        for entry in providers:
            if entry.get("name") != GATEWAY_PROVIDER:
                continue
            return GatewayStatus(
                installed=True,
                base_url=entry.get("base_url"),
                env_var_set=bool(entry.get("env_var_set")),
                runtime_key_set=bool(entry.get("runtime_key_set")),
                models_discovered=int(entry.get("models_discovered") or 0),
                warnings=list(entry.get("warnings") or []),
            )
        return GatewayStatus(installed=False)

    # -- models -----------------------------------------------------------

    def list_models(self) -> List[GatewayModel]:
        """Gateway models Lemonade has discovered, recommended ones first."""
        payload = self.client.list_models()
        models = [
            GatewayModel(
                id=entry["id"],
                labels=list(entry.get("labels") or []),
                ctx_size=catalog_context_window(entry),
            )
            for entry in payload.get("data", [])
            if isinstance(entry, dict)
            and entry.get("recipe") == CLOUD_RECIPE
            and str(entry.get("id", "")).startswith(f"{GATEWAY_PROVIDER}.")
        ]
        models.sort(key=lambda m: (preference_rank(m.id), m.id.lower()))
        return models

    def default_model(self) -> Optional[str]:
        """The model GAIA should pick when the user has not chosen one.

        The top-ranked discovered model, so a fresh connection lands on one
        that actually streams rather than the first name alphabetically.
        """
        models = self.list_models()
        return models[0].id if models else None

    def ensure_active_model(self) -> Optional[str]:
        """Select a sensible default if nothing is active yet.

        Returns the active model id, or None when the gateway has discovered
        nothing. Existing choices are never overridden.
        """
        state = GatewayState.load()
        if state.active_model:
            return state.active_model
        chosen = self.default_model()
        if chosen:
            self.set_active(chosen)
        return chosen

    def enable(self, model_id: str) -> GatewayState:
        """Enable a model, making it active if nothing else is."""
        state = GatewayState.load()
        if model_id not in state.enabled_models:
            state.enabled_models.append(model_id)
        if state.active_model is None:
            state.active_model = model_id
        state.save()
        return state

    def disable(self, model_id: str) -> GatewayState:
        state = GatewayState.load()
        state.enabled_models = [m for m in state.enabled_models if m != model_id]
        was_active = state.active_model == model_id
        if was_active:
            state.active_model = (
                state.enabled_models[0] if state.enabled_models else None
            )
        state.save()
        if was_active:
            if state.active_model:
                # Hand the global default to whatever took over.
                from gaia.config import GaiaConfig

                cfg = GaiaConfig.load()
                if cfg.get("default_model") == model_id:
                    cfg.set("default_model", state.active_model)
                    cfg.save()
            else:
                clear_default_model_if(model_id)
        return state

    def set_active(self, model_id: str) -> GatewayState:
        """Make *model_id* the model GAIA commands default to."""
        state = GatewayState.load()
        if model_id not in state.enabled_models:
            state.enabled_models.append(model_id)
        state.active_model = model_id
        state.save()
        return state
