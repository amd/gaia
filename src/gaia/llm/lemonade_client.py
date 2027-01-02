#!/usr/bin/env python
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Lemonade Server Client for GAIA.

This module provides a client for interacting with the Lemonade server's
OpenAI-compatible API and additional functionality.
"""

import atexit
import base64
import contextvars
import json
import logging
import os
import platform
import queue
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import weakref
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from threading import Event, Thread
from typing import (
    Any,
    Callable,
    Dict,
    Generator,
    Iterable,
    Iterator,
    List,
    Optional,
    Set,
    Tuple,
    Union,
)

import requests

from gaia.credential_shapes import redact_url_userinfo
from gaia.env import child_env, load_env
from gaia.harness_modes import (
    COMPACT_CONTEXT,
    COMPACT_LLAMACPP_ARGS,
    vision_original,
)
from gaia.home import default_gaia_home, runtime_home
from gaia.llm import call_ledger, stream_watchdog
from gaia.llm.degenerate_output import DegenerateOutput, DegenerateOutputGuard
from gaia.llm.hardware_facts import read_system_info
from gaia.llm.lazy_openai import OpenAI, loaded_openai_errors, openai
from gaia.llm.lemonade_defaults import (
    DEFAULT_HOST,
    DEFAULT_LEMONADE_URL,
    DEFAULT_PORT,
    LEMONADE_API_VERSION,
)
from gaia.llm.lemonade_launcher import (
    build_start_command,
    describe_start_hint,
    describe_upgrade_hint,
    gaia_runs_lemonade,
    get_installed_version,
    resolve_lemonade,
)
from gaia.llm.lemonade_tls import explain_tls_failure
from gaia.llm.local_only import guard_inference
from gaia.llm.model_fit import MIN_CONTEXT_TOKENS
from gaia.llm.model_server_info import (
    EMBEDDER_ON_CPU_WITH_ROCM,
    embedder_avoids_rocm,
    entry_ctx_size,
    entry_request_window,
)
from gaia.llm.retry import (
    HOSTED_REPLY_TIMEOUT_ENV,
    LOAD_WAIT_ENV,
    ModelCallRetrier,
    RetryNotice,
    RetryPolicy,
    RetryState,
    StreamCancelledError,
    StreamStalledError,
    attach_retry_state,
    classify_exception,
    current_cancel_check,
    current_retry_listener,
    hosted_reply_timeout,
    http_body_text,
    model_retry_notices,
    retry_state_of,
    sleep_unless_cancelled,
    stopped_by_user,
    tag_http_failure,
)
from gaia.llm.stream_watchdog import (
    STREAM_READ_BACKSTOP,
    ByteActivity,
    stall_limits,
    watch_stream,
)
from gaia.llm.surface_hints import (
    APP_RESTART_HINT,
    TUI_CLOUD_MODEL_CHOICE_HINT,
    TUI_PROVIDER_AUTH_HINT,
    TUI_PROVIDER_SETTINGS,
    TUI_SETUP_HINT,
)
from gaia.logger import get_logger
from gaia.ports import (
    is_gaia_process,
    is_killable_process,
    listeners_on_port,
    terminate_pid,
)
from gaia.this_pc import proxies_for
from gaia.utils import awake_clock, perf_trace
from gaia.utils.file_lock import READ_RENAME_SECONDS, read_bytes_retrying
from gaia.utils.process_tree import taskkill_exe
from gaia.utils.terminal import windows_hidden_popen_kwargs
from gaia.version import base_version, parse_version

# For the module-level helpers; the client class keeps its own ``self.log``.
log = get_logger(__name__)

# Load environment variables from .env file
load_env()

#: How long a request waits for GAIA's own server to answer again once it has
#: stopped answering, before it fails.
GAIA_LEMONADE_RECONNECT_SECONDS = 60.0
#: How often that wait asks the daemon for the server again.
GAIA_LEMONADE_RECONNECT_POLL_SECONDS = 2.0
#: What a front-end shows while it waits.
RECONNECTING_MESSAGE = "Reconnecting to the model server…"
#: Retry reasons that mean nothing answered at all (see ``classify_exception``).
_CONNECT_FAILURES = frozenset({"connection error", "connect timeout"})
#: Connect timeout of the one check that tells a dead server from a dropped
#: request, after a request could not connect.
SERVER_DOWN_PROBE_SECONDS = 2.0
#: Set on a failed request whose server accepted no connection at all.
_SERVER_DOWN_ATTR = "_gaia_lemonade_server_down"


def _embedded_lemonade_url() -> str:
    """The embedded server's base URL, or the packaged default.

    ``gaia lemonade embedded`` binds a port chosen at start time and records it
    alongside its API key. Nothing exports either, so a client that assumed the
    default port looked at an address with nothing on it and reported the models
    as missing — while the embedded server held every one of them.

    A stopped embedded server resolves to the port it last ran on, where the
    daemon starts it again, never to the default port: another Lemonade may be
    listening there, and it is not the one this install was set up with.
    """
    state = _read_embedded_lemonade_state()
    port = state.get("port") if state else None
    if isinstance(port, int) and port > 0:
        return f"http://{DEFAULT_HOST}:{port}"
    port = _stopped_gaia_lemonade_port()
    if port is not None:
        return f"http://{DEFAULT_HOST}:{port}"
    return DEFAULT_LEMONADE_URL


def _stopped_gaia_lemonade_port() -> Optional[int]:
    """The port GAIA's own installed server last ran on, or None.

    None too when GAIA's server is not installed, or has never started.
    """
    from gaia.llm.lemonade_embedded import EmbeddedLemonade, is_gaias_to_start

    embedded = EmbeddedLemonade()
    if not is_gaias_to_start(embedded):
        return None
    port = embedded.last_port()
    return port if isinstance(port, int) and not isinstance(port, bool) else None


def _selected_embedded_state_path(home: Optional[Path] = None) -> Optional[Path]:
    """The state file for an explicit owner, otherwise the current runtime."""
    if home is None:
        if not os.environ.get("GAIA_HOME", "").strip():
            return EMBEDDED_LEMONADE_STATE
        home = runtime_home()
    return home / "lemonade" / "state.json"


def _read_embedded_lemonade_state(
    home: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Read the selected GAIA home's embedded server, without crossing homes.

    Args:
        home: Read this GAIA home's server instead -- one a client under another
            ``GAIA_HOME`` was pointed at (see ``owning_daemon_dir``).
    """
    state_path = _selected_embedded_state_path(home)
    if state_path is None:
        return None
    try:
        # UI probes read this on the event loop. Wait only for a brief rename.
        state = json.loads(read_bytes_retrying(state_path, wait=READ_RENAME_SECONDS))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    port = state.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return None
    pid = state.get("pid")
    if isinstance(pid, int) and not isinstance(pid, bool):
        from gaia.llm.lemonade_embedded import pid_exists

        # A server killed without `stop` (a CI job ending, a crash) leaves its
        # record behind; following it would send every client to a dead port.
        if not pid_exists(pid):
            return None
    return state


def gaia_lemonade_port() -> Optional[int]:
    """The port of GAIA's own server: where it runs, or last ran while stopped."""
    state = _read_embedded_lemonade_state()
    return state["port"] if state else _stopped_gaia_lemonade_port()


def running_embedded_lemonade_url() -> Optional[str]:
    """Base URL of GAIA's own server while it runs, else None."""
    state = _read_embedded_lemonade_state()
    if state is None:
        return None
    return resolve_lemonade_base_url(f"http://{DEFAULT_HOST}:{state['port']}")


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _same_local_server(url_a: str, url_b: str) -> bool:
    """Do two Lemonade URLs name the same server on this machine?"""
    from urllib.parse import urlparse

    a, b = urlparse(url_a), urlparse(url_b)
    return (
        (a.hostname or "").lower() in _LOOPBACK_HOSTS
        and (b.hostname or "").lower() in _LOOPBACK_HOSTS
        and a.port is not None
        and a.port == b.port
    )


def embedded_lemonade_log_path(base_url: Optional[str] = None) -> Optional[Path]:
    """``lemond.log`` of GAIA's own server when *base_url* is that server.

    *base_url* None means the server GAIA is set to use. Returns None for any
    other server: an installed Lemonade keeps its log wherever its installer
    put it, so it is not guessed.
    """
    embedded = running_embedded_lemonade_url()
    if embedded is None:
        return None
    if base_url is None:
        from gaia.config import GaiaConfigError
        from gaia.llm.lemonade_choice import LemonadeChoiceError

        try:
            base_url = resolve_lemonade_base_url()
        except (GaiaConfigError, LemonadeChoiceError) as e:
            log.warning("Cannot tell which Lemonade server is in use: %s", e)
            return None
    if not _same_local_server(base_url, embedded):
        return None
    state_path = _selected_embedded_state_path()
    return state_path.with_name("lemond.log") if state_path is not None else None


def _server_log_size(base_url: str) -> Optional[int]:
    """Bytes before this load, or None if we can't identify the new lines."""
    try:
        path = embedded_lemonade_log_path(base_url)
        if path is None:
            return None
        # is_file() can hide an access error. Only a missing file is a new log.
        try:
            info = path.stat()
        except FileNotFoundError as exc:
            log.debug("No Lemonade log yet at load start: %s", exc)
            return 0
        return info.st_size if stat.S_ISREG(info.st_mode) else None
    except OSError as exc:
        log.warning("Could not check the Lemonade log before loading: %s", exc)
        return None


def _server_log_since(base_url: str, start: Optional[int]) -> str:
    """What GAIA's own server logged after byte *start* (its last 256 KB)."""
    if start is None:
        return ""
    try:
        path = embedded_lemonade_log_path(base_url)
        if path is None or not stat.S_ISREG(path.stat().st_mode):
            return ""
        with path.open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            if size < start:  # rotated since
                start = 0
            length = min(size - start, 256 * 1024)
            f.seek(size - length)
            return f.read(length).decode("utf-8", errors="replace")
    except OSError as exc:
        log.warning("Could not read the Lemonade log after loading failed: %s", exc)
        return ""


def lemonade_log_hint(base_url: Optional[str] = None) -> str:
    """One sentence saying where the Lemonade server at *base_url* logs."""
    path = embedded_lemonade_log_path(base_url)
    if path is not None:
        return f"GAIA's Lemonade log has the full error: {path}."
    return "Lemonade's server log has the full error."


def _get_lemonade_config() -> tuple:
    """
    Get Lemonade host, port, and base_url from environment or defaults.

    Parses LEMONADE_BASE_URL env var if set, otherwise uses defaults.
    Adds /api/v1 to bare origins, preserving explicitly configured API paths.

    Returns:
        Tuple of (host, port, base_url)
    """
    from urllib.parse import urlparse

    base_url = resolve_lemonade_base_url(
        configured_lemonade_url() or _embedded_lemonade_url()
    )
    # Parse the URL to extract host and port for backwards compatibility
    parsed = urlparse(base_url)
    host = parsed.hostname or DEFAULT_HOST
    if parsed.port is not None:
        port = parsed.port
    elif parsed.scheme == "https":
        port = 443
    elif host != DEFAULT_HOST:
        port = 80
    else:
        port = DEFAULT_PORT
    return (host, port, base_url)


def configured_lemonade_url() -> Optional[str]:
    """The Lemonade server the user chose, if any.

    ``LEMONADE_BASE_URL`` wins; otherwise the saved ``lemonade_mode:
    external`` choice in ``~/.gaia/config.json`` (read on every call, so a
    changed setting takes effect without a restart). None means GAIA runs its
    own server.

    Values exported by GAIA's own credentials file (marked with
    ``GAIA_LEMONADE_EMBEDDED``) describe GAIA's server, whose port and key
    change on every restart, so they are not a choice: GAIA follows its
    recorded state instead. Nor is a value the person chose GAIA's own over
    in the app (``lemonade_env_url_ignored``).
    """
    from gaia.llm.lemonade_choice import _env_url, external_lemonade_url

    return _env_url() or external_lemonade_url()


def resolve_lemonade_base_url(base_url: Optional[str] = None) -> str:
    """Resolve the Lemonade base URL: argument, env var, embedded server, default.

    The public counterpart to :func:`resolve_lemonade_api_key`, and the only
    thing callers should use to answer "where is Lemonade?".

    Bare origins gain ``/api/<version>``. Explicit API paths, such as ``/v1``
    or a reverse proxy's prefix, are preserved. Callers append endpoint paths
    directly without adding another API prefix.

    Callers that instead wrote ``os.getenv("LEMONADE_BASE_URL", "http://…")``
    inline could not see GAIA's own embedded server, which binds a port chosen
    at start time. Every one of those copies had to be found and changed for
    the embedded server to be usable at all.
    """
    from urllib.parse import urlparse

    if base_url is None or not base_url.strip():
        return _get_lemonade_config()[2]
    trimmed = base_url.strip().rstrip("/")
    parsed = urlparse(trimmed)
    if parsed.hostname and not parsed.path:
        return parsed._replace(path=f"/api/{LEMONADE_API_VERSION}").geturl()
    return trimmed


def _embedded_lemonade_state_path() -> Optional[Path]:
    """``~/.gaia/lemonade/state.json``, or None when home is unresolvable.

    ``Path.home()`` raises on Windows when neither ``USERPROFILE`` nor
    ``HOMEDRIVE``+``HOMEPATH`` is set. At module scope that turns a missing
    optional credential into an ``import gaia`` failure (see
    ``gaia.logger._home_log_file`` for the same guard).
    """
    try:
        return default_gaia_home() / "lemonade" / "state.json"
    except RuntimeError:
        return None


#: Where GAIA's embedded Lemonade records the credential it generated.
#: None when the home directory cannot be resolved.
EMBEDDED_LEMONADE_STATE = _embedded_lemonade_state_path()


def _embedded_lemonade_api_key(
    base_url: Optional[str] = None, home: Optional[Path] = None
) -> Optional[str]:
    """The key GAIA's own embedded Lemonade generated for itself, if present.

    ``gaia lemonade embedded`` starts a private server that mints an API key
    and writes it here. Nothing exports it, so every GAIA client that resolved
    the key from the environment alone got 401 from a server that was healthy
    and serving — which the readiness screen then reported as "Lemonade not
    running", and offered to install a second one onto the same port.
    """
    state = (
        _read_embedded_lemonade_state(home) if home else _read_embedded_lemonade_state()
    )
    if state is None:
        return None
    from urllib.parse import urlparse

    try:
        parsed = urlparse(resolve_lemonade_base_url(base_url))
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.port != state["port"]
            or parsed.username is not None
            or parsed.query
            or parsed.fragment
        ):
            return None
    except ValueError:
        return None
    key = state.get("api_key")
    return key.strip() or None if isinstance(key, str) else None


def resolve_lemonade_api_key(
    api_key: Optional[str] = None, *, base_url: Optional[str] = None
) -> Optional[str]:
    """Resolve the Lemonade API key: argument, env var, saved key, embedded, None.

    Empty or whitespace-only env values are treated as unset to avoid
    sending a malformed ``Bearer `` header to authenticated Lemonade
    servers (which would reject it).

    An explicit argument or env var always wins — a configured credential must
    never be overridden by whatever a local state file happens to hold.
    The key saved with ``gaia lemonade connect`` is only sent to the server it
    was saved for, and the embedded key only to its recorded local HTTP
    endpoint. Callers
    with an explicit endpoint must pass ``base_url``; omitted uses the configured
    Lemonade URL. ``GAIA_HOME`` selects the embedded state directory.
    """
    if api_key is not None:
        return api_key
    from gaia.llm.lemonade_choice import env_url_ignored, external_api_key

    env_value = os.getenv("LEMONADE_API_KEY")
    own_credentials = os.getenv("GAIA_LEMONADE_EMBEDDED", "").strip() == "1"
    if env_value is not None and env_value.strip() and not own_credentials:
        # The key goes with the env server; GAIA's own chosen over it never gets it.
        if not env_url_ignored():
            return env_value.strip()

    target = resolve_lemonade_base_url(base_url)
    return external_api_key(target) or _embedded_lemonade_api_key(base_url)


def lemonade_auth_headers(api_key: Optional[str]) -> Dict[str, str]:
    """Return ``Authorization`` headers for Lemonade, or empty when unauthenticated."""
    if not api_key:
        return {}
    return {"Authorization": f"Bearer {api_key}"}


# =========================================================================
# Model Configuration Defaults
# =========================================================================
# Default model for `gaia llm` queries AND for every agent that does not pin
# its own model. One model everywhere is the point: a second model id would
# make agent switching evict and cold-reload. The UI default lives in
# ui/routers/system.py.
DEFAULT_MODEL_NAME = "Gemma-4-E4B-it-GGUF"

# The default on a 64 GB+ Strix Halo, or any GPU that holds it — 37.1 GB of
# weights and vision projector plus a ~1.7 GB KV cache at its 64K floor
# (~42 GB), so a 48 GB GPU but not a 32 GB one, which gets Gemma. Its window then grows with memory, to its native 1M. A
# CPU-only PC keeps Gemma: it could fit in RAM but decodes too slowly to be the
# default. A Lemonade built-in MoE (3B active) since Lemonade 2026.50.3, whose
# llama.cpp (b12969+) is the first to load it. ``gaia init`` picks it only when
# gaia.llm.model_fit says it fits, and records the pick as ``default_model``.
LARGE_DEFAULT_MODEL_NAME = "Qwen4-35B-A3B-GGUF"

# The same Qwen4 compiled for Loom, AMD's HRX runtime, offered where Lemonade
# runs Loom (Strix Halo and Radeon gfx120X) and the ~49 GB it holds fits beside
# other apps, which takes a 128 GB Strix Halo. Experimental: offered with a
# warning, never picked for the user (EXPERIMENTAL_CHAT_MODELS). Lemonade
# 2026.50.10 is the first to serve it.
LOOM_DEFAULT_MODEL_NAME = "Qwen4-35B-A3B-Loom"

# The large default before Qwen4: out of the ladder, still offered as an
# option. `gaia init` moves a saved ``default_model`` of it to Qwen4 once, where
# Qwen4 is the pick (``gaia.installer.init_command._retired_default_upgrade``).
RETIRED_LARGE_DEFAULT_MODEL_NAME = "Qwen3.6-35B-A3B-GGUF"

# The default where Gemma does not fit the memory left once other apps get
# theirs (``model_fit.with_app_headroom``), such as a GPU with 8 GB of its own:
# ~7 GB at a 64K window against Gemma's ~8.5 GB. Matched Gemma on GAIA's
# flagship benchmark with thinking off. A Lemonade built-in (UD-Q4_K_XL +
# vision projector), pulled by name.
SMALL_DEFAULT_MODEL_NAME = "Qwen3.5-4B-GGUF"

# The floor: the default on a PC with 16 GB of RAM or less, where a larger
# model would leave other apps too little (~3.8 GB at 64K). A Lemonade
# built-in, pulled by name.
TINY_DEFAULT_MODEL_NAME = "Qwen3.5-2B-GGUF"
#: The same weights registered without the vision projector, about 1 GB lighter
#: once loaded. The chat model while Settings › Abilities has image reading off.
SMALL_TEXT_MODEL_NAME = "user.Qwen3.5-4B-Text-GGUF"
TINY_TEXT_MODEL_NAME = "user.Qwen3.5-2B-Text-GGUF"

# The multimodal big-PC alternative: a 125B MoE with 6B active. Not a
# Lemonade built-in — registered as a ``user.`` model on first pull (see its
# MODELS entry). Not auto-selected by ``gaia init`` — switch to it explicitly
# with `gaia config set default_model` when vision/reasoning matters more
# than decode speed.
FLASH_OPTION_MODEL_NAME = "user.Qwen3.8-Flash-Next-GGUF"

# Gemma built for the Ryzen AI NPU (FastFlowLM). It loads into the system RAM
# the OS sees, not the GPU's, so it leaves the iGPU free, and is judged against
# that RAM (``model_fit.npu_capacity``). Qwen3.6's FLM build was too slow per
# agent turn to ship.
NPU_DEFAULT_MODEL_NAME = "gemma4-it-e4b-FLM"

# Qwen4 built for the NPU, in FastFlowLM 1.0.15 (Lemonade 2026.51.5). An option
# beside Gemma, never the NPU pick: no agent evals have run on it yet.
NPU_LARGE_MODEL_NAME = "qwen4-35b-a3b-FLM"

# Meta's agent-tuned 30B: dense, so it decodes slower than a 3B-active MoE such
# as Qwen4 on Strix Halo, but needs ~24 GB where Qwen4 needs ~42. A Lemonade built-in
# (pulled by name). Opt-in only — choose it with `gaia config set default_model`.
MUSE_GLIMMER_MODEL_NAME = "Muse-Glimmer-30B-GGUF"

# gpt-oss always reasons; its template grades how much. "medium" is the
# template's own default.
GPT_OSS_REASONING_EFFORT = "medium"
GPT_OSS_20B_MODEL_NAME = "user.ggml-gpt-oss-20b-MXFP4-GGUF"
REASONING_EFFORTS = ("low", "medium", "high")


def resolve_default_chat_model() -> str:
    """The chat model an agent uses when nobody passed one.

    ``~/.gaia/config.json``'s ``default_model`` — which ``gaia init`` sets from
    the hardware — else :data:`DEFAULT_MODEL_NAME`. Every agent resolves the
    same way, so switching agents never evicts the resident model.

    A ``hybrid`` default resolves to its cheap model here: only the flagship
    agent routes per turn, and it reads ``default_model`` itself.
    """
    from gaia.config import GaiaConfig
    from gaia.llm.hybrid import start_model

    config = GaiaConfig.load()
    return start_model(config.resolve_model(None, DEFAULT_MODEL_NAME), config)


def resolve_local_chat_model() -> str:
    """The local model a Lemonade-only caller runs when none was passed.

    :func:`resolve_default_chat_model` when that is a local model (on a small
    PC, the Qwen3.5 pick setup saved), else Gemma: a Claude or cloud default
    is not something Lemonade can load.
    """
    model = resolve_default_chat_model()
    if model.startswith("claude-") or cloud_model_provider(model):
        return DEFAULT_MODEL_NAME
    return model


def resolve_chat_model() -> str:
    """The model chat reopens on: ``last_model``, the user's last pick in the
    Agent UI or TUI, else :func:`resolve_default_chat_model`. May be a cloud model.
    """
    from gaia.config import GaiaConfig
    from gaia.llm.hybrid import start_model

    config = GaiaConfig.load()
    return start_model(config.last_model, config) or resolve_default_chat_model()


#: Default chat models that also read images, so indexing a scan loads no second model.
VISION_CHAT_MODELS = frozenset(
    {
        DEFAULT_MODEL_NAME,
        LARGE_DEFAULT_MODEL_NAME,
        LOOM_DEFAULT_MODEL_NAME,
        RETIRED_LARGE_DEFAULT_MODEL_NAME,
        FLASH_OPTION_MODEL_NAME,
        MUSE_GLIMMER_MODEL_NAME,
        SMALL_DEFAULT_MODEL_NAME,
        TINY_DEFAULT_MODEL_NAME,
        NPU_DEFAULT_MODEL_NAME,
        NPU_LARGE_MODEL_NAME,
    }
)


#: Why there is no vision model: chat runs on an NPU model that doesn't read images.
VISION_OFF_ON_NPU = (
    "GAIA can't read images with this chat model: it runs on the NPU and "
    "doesn't read images. To read images, pick Gemma 4 E4B NPU, or a model on "
    "the GPU, as the chat model in Settings > Models > Model provider."
)

#: Why there is no vision model on the NPU when none that reads images is downloaded.
VISION_NOT_INSTALLED = (
    "No image-reading model is installed on this PC, and the chat model runs on "
    "the NPU and doesn't read images. To read images, pick Gemma 4 E4B as the "
    "chat model in Settings > Models > Model provider (GAIA offers to download it), then ask again."
)


def vision_off_reason(
    base_url: Optional[str] = None, api_key: Optional[str] = None
) -> str:
    """Why reading images is off, once :func:`resolve_default_vision_model` gave None.

    Switching chat to the GPU installs nothing, so with no image-reading model
    downloaded the remedy names the download too.
    """
    from gaia.config import GaiaConfig
    from gaia.installer.model_choice import VISION_ONLY_MODELS

    readers = [*VISION_CHAT_MODELS, *VISION_ONLY_MODELS]
    chosen = GaiaConfig.load().vision_model
    if chosen:
        readers.append(chosen)
    try:
        catalog = LemonadeClient(
            base_url=base_url, api_key=api_key, verbose=False
        ).list_models()
    except LemonadeClientError as e:
        return (
            "GAIA can't read this image: it couldn't check which models are "
            f"installed on this PC ({e}). Ask again in a moment. {APP_RESTART_HINT}"
        )
    installed = any(
        _model_ids_match(entry.get("id"), reader)
        for entry in catalog.get("data", [])
        for reader in readers
    )
    return VISION_OFF_ON_NPU if installed else VISION_NOT_INSTALLED


def resolve_default_vision_model(chat_model: Optional[str] = None) -> Optional[str]:
    """The model that reads text in scans and images when nobody passed one.

    *chat_model* is the model chat runs now, for a session that switched;
    default: the model chat reopens on.

    While the chat model runs on the NPU no second model is loaded next to it:
    the chat model reads images itself when it can, else None
    (:func:`vision_off_reason` says why). A cloud chat leaves the NPU idle, so
    images are read there.
    Otherwise ``vision_model`` from setup when the user chose one; else the
    active cloud chat model when Lemonade's cached catalog marks it with the
    ``vision`` label (or, for a user-added provider whose catalog entry omits
    ``vision``, the provider's upstream ``/models`` capability metadata says
    so); else the model chat reopens on, then the default chat model, whichever
    reads images first, because those are already downloaded; else
    :data:`DEFAULT_MODEL_NAME`. When that isn't downloaded, the VLM client reads
    with :func:`downloaded_vision_model` instead.
    """
    from gaia.config import GaiaConfig

    config = GaiaConfig.load()
    model = resolve_default_chat_model()
    current = chat_model or config.last_model or model
    cloud = current.startswith("claude-") or bool(
        cloud_model_provider(current) or is_cloud_model(current)
    )
    chosen = config.vision_model
    # The catalog only changes the answer for an -FLM id, so only that asks it.
    if not cloud and runs_on_npu(current):
        if not is_cloud_model_with_catalog(current):
            if current in VISION_CHAT_MODELS or (
                chosen and _model_ids_match(chosen, current)
            ):
                return current
            return None
        cloud = True
    if chosen:
        return chosen
    if cloud:
        info = cloud_model_info(current)
        if (info and _entry_has_vision_label(info)) or _added_provider_has_vision(
            current
        ):
            return current
    if not cloud and current in VISION_CHAT_MODELS:
        return current
    return model if model in VISION_CHAT_MODELS else DEFAULT_MODEL_NAME


def resolve_local_vision_model(chat_model: Optional[str] = None) -> Optional[str]:
    """:func:`resolve_default_vision_model` for a caller that passed no model.

    *chat_model* defaults to ``default_model``, not the model the apps reopen
    on. Images go to a cloud model only when it is the saved ``vision_model``,
    never because chat runs on one.
    """
    from gaia.config import GaiaConfig

    default = resolve_default_chat_model()
    picked = resolve_default_vision_model(chat_model or default)
    if (
        picked is None
        or picked in VISION_CHAT_MODELS
        or _model_ids_match(GaiaConfig.load().vision_model, picked)
    ):
        return picked
    return default if default in VISION_CHAT_MODELS else DEFAULT_MODEL_NAME


def _added_provider_has_vision(
    model_id: str, entry: Optional[Dict[str, Any]] = None
) -> bool:
    """True when an added provider's upstream ``/models`` says *model_id* has vision."""
    if not cloud_model_provider(model_id, entry):
        return False
    from gaia.config import GaiaConfigError
    from gaia.llm import cloud_providers

    try:
        return bool(cloud_providers.model_supports_vision(model_id))
    except GaiaConfigError as e:
        log.warning("Checking added-provider vision for %s: %s", model_id, e)
        return False


def _entry_has_vision_label(entry: Optional[Dict[str, Any]]) -> bool:
    return isinstance(entry, dict) and any(
        str(label).lower() == "vision" for label in (entry.get("labels") or ())
    )


def _find_catalog_entry(entries: list, model_id: str) -> Optional[Dict[str, Any]]:
    return next(
        (
            m
            for m in entries
            if isinstance(m, dict) and _model_ids_match(m.get("id"), model_id)
        ),
        None,
    )


def resident_vision_model(
    configured: str,
    base_url: Optional[str] = None,
    client: Optional["LemonadeClient"] = None,
    catalog_entries: Optional[list] = None,
) -> str:
    """The already-loaded local vision model to read images with, else ``configured``.

    Reading an image with a model that is already loaded spares a reload and
    evicting chat. Checks GAIA's tested ``VISION_CHAT_MODELS`` first, then any
    loaded local LLM whose Lemonade catalog entry carries the ``vision`` label.
    Cloud models and an explicitly pinned ``vision_model`` are never replaced,
    and a ``configured`` model outside ``VISION_CHAT_MODELS`` stays. The server
    asked is *client*'s when given, else the one at *base_url*.
    """
    from gaia.config import GaiaConfig

    if configured not in VISION_CHAT_MODELS:
        return configured
    if _model_ids_match(GaiaConfig.load().vision_model, configured):
        return configured
    srv = client or LemonadeClient(base_url=base_url)
    try:
        loaded = srv.health_check()
    except LemonadeClientError as e:
        # VLMClient.check_availability reports the unreachable server next.
        log.warning("Could not read the loaded models from Lemonade: %s", e)
        return configured
    loaded_entries = loaded.get("all_models_loaded") or []
    candidate_names: List[str] = []
    for entry in loaded_entries:
        if not isinstance(entry, dict):
            continue
        name = entry.get("model_name")
        if (
            not isinstance(name, str)
            or not name
            or is_cloud_model_entry(entry)
            or is_cloud_model(name)
            or cloud_model_provider(name)
        ):
            continue
        if name in VISION_CHAT_MODELS:
            return name
        if entry.get("type") in (None, "llm") and not runs_on_npu(name):
            candidate_names.append(name)
    if candidate_names:
        if catalog_entries is not None:
            entries = catalog_entries
        else:
            try:
                catalog = srv.list_models(show_all=True)
            except LemonadeClientError as e:
                log.warning(
                    "Could not read Lemonade model labels for loaded models: %s", e
                )
                return configured
            entries = (catalog.get("data") or []) if isinstance(catalog, dict) else []
        for name in candidate_names:
            cat = _find_catalog_entry(entries, name)
            if (
                cat is not None
                and _entry_has_vision_label(cat)
                and not is_cloud_model_entry(cat)
                and not cloud_model_provider(name, cat)
            ):
                return name
    return configured


def downloaded_vision_model(
    configured: str, catalog_entries: list, client: "LemonadeClient"
) -> Optional[str]:
    """A downloaded :data:`VISION_CHAT_MODELS` entry to read images with instead
    of ``configured``, which the catalog lists as not downloaded; else None.

    Any :data:`VISION_CHAT_MODELS` name is replaced, whoever passed it, except
    ``vision_model`` from setup; a model outside the set never is. A loaded
    candidate wins, then the order below.
    """
    from gaia.config import GaiaConfig

    if configured not in VISION_CHAT_MODELS:
        return None
    candidates = [
        name
        for name in (
            DEFAULT_MODEL_NAME,
            LARGE_DEFAULT_MODEL_NAME,
            LOOM_DEFAULT_MODEL_NAME,
            RETIRED_LARGE_DEFAULT_MODEL_NAME,
            FLASH_OPTION_MODEL_NAME,
            MUSE_GLIMMER_MODEL_NAME,
            SMALL_DEFAULT_MODEL_NAME,
            TINY_DEFAULT_MODEL_NAME,
        )
        if not _model_ids_match(name, configured)
        and any(
            isinstance(entry, dict)
            and _model_ids_match(entry.get("id"), name)
            and entry.get("downloaded") is True
            for entry in catalog_entries
        )
    ]
    if not candidates or _model_ids_match(GaiaConfig.load().vision_model, configured):
        return None
    if len(candidates) > 1:
        try:
            loaded = client.health_check().get("all_models_loaded") or []
        except LemonadeClientError as e:
            log.warning("Could not read the loaded models from Lemonade: %s", e)
            loaded = []
        for entry in loaded:
            for name in candidates:
                if _model_ids_match(entry.get("model_name"), name):
                    return name
    return candidates[0]


def vision_reader(
    chat_model: Optional[str], client: "LemonadeClient"
) -> Tuple[Optional[str], Optional[str]]:
    """The model to read images with while *chat_model* chats, for a harness
    that can't pick one itself (gaiacpp, in every app).

    Returns ``(model, None)``, or ``(None, why)`` when no model can read them.
    When no separate ``vision_model`` is pinned and *chat_model*'s Lemonade
    catalog entry carries the ``vision`` label (cloud, or downloaded local) —
    or, for a user-added cloud provider whose catalog entry omits ``vision``,
    the provider's upstream ``/models`` metadata reports vision — the active
    chat model reads images directly so it isn't evicted. Otherwise falls back to
    :func:`resolve_default_vision_model`, a loaded vision model
    first (:func:`resident_vision_model`), and a downloaded tested model when
    the pick isn't (:func:`downloaded_vision_model`). Only a catalog entry that
    says ``downloaded: false`` refuses, as in the VLM client; a catalog that
    can't be read leaves the request to report what fails.
    """
    from gaia.config import GaiaConfig
    from gaia.llm.surface_hints import VISION_DOWNLOAD_HINT

    # Keep any active vision-labeled model (cloud or downloaded local) when no
    # separate vision_model is pinned so image reading never evicts chat.
    config = GaiaConfig.load()
    effective_chat = chat_model or config.last_model or resolve_default_chat_model()
    entries: Optional[list] = None
    catalog_failed = False

    if effective_chat and not config.vision_model:
        try:
            catalog = client.list_models(show_all=True)
            entries = (catalog.get("data") or []) if isinstance(catalog, dict) else []
        except LemonadeClientError as e:
            catalog_failed = True
            log.warning("Could not check vision labels for %s: %s", effective_chat, e)
        if entries is not None:
            entry = _find_catalog_entry(entries, effective_chat)
            is_cloud = bool(
                cloud_model_provider(effective_chat, entry)
                or is_cloud_model(effective_chat)
            )
            # On the NPU only tested models read images (else VISION_OFF_ON_NPU).
            untested_npu = (
                not is_cloud
                and runs_on_npu(effective_chat)
                and effective_chat not in VISION_CHAT_MODELS
            )
            if (
                entry is not None
                and not untested_npu
                and (is_cloud or entry.get("downloaded") is not False)
                and (
                    _entry_has_vision_label(entry)
                    or (is_cloud and _added_provider_has_vision(effective_chat, entry))
                )
            ):
                return effective_chat, None

    picked = resolve_default_vision_model(chat_model)
    if picked is None:
        return None, vision_off_reason(client.base_url)
    picked = resident_vision_model(
        picked,
        client=client,
        catalog_entries=(
            entries if entries is not None else ([] if catalog_failed else None)
        ),
    )
    if entries is None:
        if catalog_failed:
            return picked, None
        try:
            catalog = client.list_models(show_all=True)
        except LemonadeClientError as e:
            log.warning("Could not check that %s is downloaded: %s", picked, e)
            return picked, None
        entries = (catalog.get("data") or []) if isinstance(catalog, dict) else []
    entry = _find_catalog_entry(entries, picked)
    if (
        entry is None
        or entry.get("downloaded") is not False
        or cloud_model_provider(picked, entry)
    ):
        return picked, None
    substitute = downloaded_vision_model(picked, entries, client)
    if substitute:
        return substitute, None
    return None, (
        f"GAIA can't read this image yet: it reads images with {picked}, which "
        f"isn't downloaded, and it won't send them to this chat model. "
        f"{VISION_DOWNLOAD_HINT}"
    )


# Default embedding model: EmbeddingGemma 300M (768-dim). Not a Lemonade
# built-in — registered as a ``user.`` custom model on first pull via
# checkpoint + recipe + the ``embedding`` label (see MODELS entry).
DEFAULT_EMBEDDING_MODEL = "user.embeddinggemma-300m-GGUF"
DEFAULT_EMBEDDING_CHECKPOINT = "ggml-org/embeddinggemma-300M-GGUF:Q8_0"

#: Embedders whose llama.cpp backend GAIA chooses: the GPU, falling back to the
#: CPU only when the GPU load fails (#5049) — or the CPU with ROCm (#5267).
EMBEDDER_MODELS = frozenset(
    {DEFAULT_EMBEDDING_MODEL, DEFAULT_EMBEDDING_MODEL.removeprefix("user.")}
)

#: The embedder's input limit in tokens: llama-server rejects an input longer
#: than its ubatch (default 512), so every embedder load carries this one.
EMBEDDER_UBATCH_TOKENS = 2048
EMBEDDER_LLAMACPP_ARGS = f"--ubatch-size {EMBEDDER_UBATCH_TOKENS}"
#: A reranker scores query + chunk as one input, which must fit one ubatch; the
#: ubatch cannot exceed the batch (default 2048), so both are raised together.
RERANKER_BATCH_TOKENS = 4096
RERANKER_LLAMACPP_ARGS = (
    f"--batch-size {RERANKER_BATCH_TOKENS} --ubatch-size {RERANKER_BATCH_TOKENS}"
)
#: Longest query sent to the reranker, so a full chunk plus it fits the ubatch.
RERANK_QUERY_MAX_CHARS = 1024
#: Headroom for the BOS/EOS tokens the server adds to every input.
_EMBED_RESERVED_TOKENS = 48
#: Worst realistic ratio: Gemma's tokenizer gives every digit its own token.
_EMBED_MIN_CHARS_PER_TOKEN = 1.0
#: Longest text that embeds whole. No chunk is cut longer than this.
EMBED_MAX_CHARS = int(
    (EMBEDDER_UBATCH_TOKENS - _EMBED_RESERVED_TOKENS) * _EMBED_MIN_CHARS_PER_TOKEN
)


def preferred_llamacpp_backend() -> Optional[str]:
    """The llama.cpp backend the user chose for chat models, or None for auto.

    ``llamacpp_backend`` in ``~/.gaia/config.json``, set from Settings →
    Advanced or ``gaia config set llamacpp_backend <name>``.
    """
    from gaia.config import GaiaConfig

    return GaiaConfig.load().llamacpp_backend


def manages_embedder_backend(model_name: Optional[str]) -> bool:
    """Whether GAIA picks *model_name*'s llama.cpp backend and saves it.

    macOS is left to Lemonade, which runs everything on Metal. The embedder's
    ubatch is saved on every platform all the same.
    """
    return platform.system() != "Darwin" and model_name in EMBEDDER_MODELS


#: ``(base_url, model)`` pairs whose embedder options this process has saved.
_PINNED_BACKENDS: set = set()
#: ``(base_url, model)`` pairs whose GPU load failed in this process; they go
#: straight to the CPU backend instead of crashing the GPU one again.
_CPU_FALLBACK_EMBEDDERS: set = set()
_PINNED_BACKENDS_LOCK = threading.Lock()


def cloud_model_provider(
    model_id: Optional[str], metadata: Optional[Dict[str, Any]] = None
) -> Optional[str]:
    """Identify Lemonade cloud models without mistaking dotted local ids for cloud.

    Lemonade uses ``<provider>.<upstream-id>`` (cloud.md in lemonade-sdk/lemonade).
    Known GAIA providers work before discovery; other providers require catalog
    metadata or a record that the provider served a model here
    (:mod:`gaia.llm.model_origin`), since ``user.*`` and local model version
    numbers also contain dots.
    """
    if not model_id:
        return None
    provider, separator, upstream_id = model_id.partition(".")
    if not separator or not upstream_id:
        return None
    if metadata is not None and metadata.get("recipe") == "cloud":
        return metadata.get("cloud_provider") or provider
    if provider in {"fireworks", "amd"}:
        return provider
    from gaia.config import GaiaConfigError
    from gaia.llm.cloud_providers import is_added
    from gaia.llm.model_origin import recorded_cloud_provider

    try:
        if is_added(provider):
            return provider
        # Listed under a local recipe, it runs here whatever the name suggests.
        if metadata is not None and metadata.get("recipe"):
            return None
        return recorded_cloud_provider(model_id)
    except GaiaConfigError as e:
        # Reported where config.json is read; an error path must keep its own message.
        log.warning("Classifying %s without added providers: %s", model_id, e)
        return None


#: Lowest ``reasoning_effort`` each cloud model family accepts, matched as a
#: case-insensitive prefix of the upstream id. Gateways 400 on values a model
#: doesn't support, so a model missing here gets no ``reasoning_effort`` at all.
_CLOUD_LOWEST_REASONING_EFFORT = (
    ("claude-opus-5", "none"),
    ("deepseek-v4", "none"),
    ("qwen3.8-flash-next", "low"),
)


def cloud_lowest_reasoning_effort(model_id: Optional[str]) -> Optional[str]:
    """The lowest ``reasoning_effort`` cloud *model_id* is known to accept, or None."""
    if not cloud_model_provider(model_id):
        return None
    upstream_id = model_id.partition(".")[2].lower()
    for prefix, effort in _CLOUD_LOWEST_REASONING_EFFORT:
        if upstream_id.startswith(prefix):
            return effort
    return None


def _model_ids_match(a: Optional[str], b: Optional[str]) -> bool:
    """Compare two Lemonade model names, tolerating the ``user.`` namespace.

    A model registered as ``user.embeddinggemma-300m-GGUF`` is listed by
    ``/v1/models`` under the *stripped* id ``embeddinggemma-300m-GGUF`` — but
    ``/load`` and ``/embeddings`` accept either form. Comparing the raw strings
    would make availability checks miss the registered model and re-pull forever.
    Strip a leading ``user.`` from both sides and compare case-insensitively.
    """

    def norm(n: Optional[str]) -> str:
        n = (n or "").strip()
        if n.lower().startswith("user."):
            n = n[len("user.") :]
        return n.lower()

    return norm(a) == norm(b)


def is_llm_model_entry(model: Dict[str, Any]) -> bool:
    """True if *model* is an LLM entry, not embedding/image/transcription/etc.

    Accepts either a raw ``all_models_loaded`` entry (has ``type``) or an
    enriched ``loaded_models`` entry (may have ``type is None`` for
    catalog-derived rows lacking health data). ``type == "llm"`` is the
    precise check; the label fallback covers those catalog-only rows.
    """
    if model.get("type") is not None:
        return model.get("type") == "llm"
    labels = model.get("labels") or []
    return "image" not in labels and "embeddings" not in labels


def is_cloud_model_entry(entry: Dict[str, Any]) -> bool:
    """True when a loaded-model entry is gateway-routed rather than local.

    Accepts a raw ``all_models_loaded`` entry or an enriched ``loaded_models``
    one. Its ``ctx_size`` is a 4096 placeholder, never a local window.
    """
    raw = entry.get("_health") or {}
    name = entry.get("model_name") or entry.get("id") or ""
    provider, _, upstream = name.partition(".")
    return (
        CLOUD_RECIPE in (entry.get("recipe"), raw.get("recipe"))
        or "cloud" in (entry.get("labels") or [])
        or cloud_model_provider(name) is not None
        or (
            "none" in (entry.get("device"), raw.get("device"))
            and bool(upstream)
            and provider.lower() != "user"
        )
    )


def loaded_ctx_size(
    entries: Optional[List[Dict[str, Any]]], model: Optional[str] = None
) -> Optional[int]:
    """The ``ctx_size`` *model* is loaded at, read from its own entry.

    With no *model*, the first local LLM entry that reports one. None when the
    entry is missing or reports no window; a cloud entry never answers.
    """
    for entry in entries or []:
        if not isinstance(entry, dict) or is_cloud_model_entry(entry):
            continue
        if model is not None:
            if not _model_ids_match(entry.get("model_name") or entry.get("id"), model):
                continue
        elif not is_llm_model_entry(entry):
            continue
        ctx = entry_ctx_size(entry)
        if ctx is not None:
            return ctx
        if model is not None:
            return None
    return None


# Minimum context window (in tokens) that GAIA agents assume is loaded: the
# same floor ``resolve_ctx_size`` shrinks a window to (model_fit says why).
# Below it llama.cpp silently truncates the prompt and answers empty.
# Consumed by:
#   - ``gaia.llm.lemonade_manager`` — re-exported as ``DEFAULT_CONTEXT_SIZE``.
#   - ``gaia.ui.routers.system`` — drives the "context window too small"
#     banner and the pre-flight load ctx requirement.
DEFAULT_CONTEXT_SIZE = MIN_CONTEXT_TOKENS

# Context window per device profile, for callers that size a window without
# naming a model. With a model, ``resolve_ctx_size`` reads its MODELS entry.
#
# These are deliberately NOT one global number: collapsing them to FastFlowLM's
# default would cap GPU doc-Q&A at 32K and re-open the #1030 context overflow.
# An FLM model that declares its memory cost scales like a GPU model.
GPU_CTX_SIZE = 65536  # GPU/CPU — Gemma-4-E4B-it-GGUF (llama.cpp)
NPU_CTX_SIZE = 32768  # NPU — FastFlowLM's default, for builds without memory figures
NPU_BACKEND_INSTALL_TIMEOUT = 600  # seconds; the FastFlowLM release download

# Match gaiacpp's kSmallestSharedWindow (cpp/agents/gaiacpp/gaia_setup.h).
# Chat never resizes a model already loaded on a saved "Use mine" server.
SMALLEST_SHARED_WINDOW = 8192

# llama.cpp flags for a chat model. One slot meant every side request with its
# own prompt (memory extraction, titles) first saved the conversation's cache to
# host RAM — ~87s for a 30K-token Qwen3-30B context on a Radeon 8060S. A second
# slot over one shared KV pool keeps the conversation resident, so the RAM copy
# buys nothing; the similarity floor keeps a short side prompt off its slot. The
# third slot holds the full tool list primed, out of the side jobs' way.
# llama.cpp keeps up to 32 context checkpoints per slot in host RAM (63 MB each
# for Qwen3.6-35B); 16 halves that and re-reads no more tokens on a new chat,
# an edit or a regenerate.
# llama.cpp's warm-up run at load leaves ~250 MB of GPU memory allocated and
# makes the first reply no faster.
# An 8-bit KV cache takes half the GPU memory of the 16-bit default (0.5 GB at
# 64K for Gemma-4-E4B, 2.5 GB at 262K for Qwen3.6-35B).
# Args the user saved for the model in Lemonade win (users_llamacpp_args).
CHAT_LLAMACPP_ARGS = (
    "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 "
    "--ctx-checkpoints 16 --no-warmup --cache-type-k q8_0 --cache-type-v q8_0"
)
#: Slots requests are pinned to (llama.cpp ``id_slot``). Left to LRU, a memory
#: extraction landed on the conversation's slot and overwrote it, and the next
#: turn re-read 28K tokens (109s). llama.cpp defers a request pinned to a slot
#: it lacks forever, so the side slot is used only when the load reports it. A
#: session that moves to the full tool list continues on ``FULL_TOOLS_SLOT``.
CONVERSATION_SLOT = 0
SIDE_SLOT = 1
FULL_TOOLS_SLOT = 2


def full_model_server_on() -> bool:
    """Whether Settings › Abilities runs the full-size model server."""
    from gaia import harness_modes

    return harness_modes.current().on("full_model_server")


#: llama.cpp also holds token-embedding tables in host RAM (2.2 GB for Gemma-4-E4B);
#: on Vulkan they live on the GPU alone, which the fit check already charges.
GPU_TOKEN_EMBD_ARGS = "--override-tensor token_embd=Vulkan0"
#: Models whose per-layer token table is a single tensor larger than one Vulkan
#: buffer may be (Qwen4's is 11.5 GB); llama-server can't start with it on the GPU.
CPU_TOKEN_EMBD_MODELS = frozenset({"qwen4-35b-a3b-gguf"})

#: How llama-server's log says a load ran out of memory.
_OUT_OF_MEMORY_WORDS = (
    "out of memory",
    "failed to allocate",
    "unable to allocate",
    "cannot allocate memory",
    "bad_alloc",
)


def with_gpu_token_embd(args: str) -> str:
    """*args* with the token-embedding tables placed on the Vulkan GPU."""
    flags = args.split()
    if "--override-tensor" in flags or "-ot" in flags:
        return args
    return f"{args} {GPU_TOKEN_EMBD_ARGS}".strip()


def without_gpu_token_embd(args: str) -> str:
    """*args* without GAIA's Vulkan placement, for a load on another backend."""
    return " ".join(args.replace(GPU_TOKEN_EMBD_ARGS, " ").split())


def chat_llamacpp_args() -> str:
    """GAIA's llama.cpp flags for a chat model: compact when Settings › Abilities says so."""
    return CHAT_LLAMACPP_ARGS if full_model_server_on() else COMPACT_LLAMACPP_ARGS


#: Chat flags GAIA has saved into Lemonade's recipe_options.json itself: the
#: current set and the ones before it. Saved args outside this set are the
#: user's, and a chat load keeps them instead of sending GAIA's.
_GAIA_SAVED_CHAT_ARGS = frozenset(
    {
        CHAT_LLAMACPP_ARGS,
        COMPACT_LLAMACPP_ARGS,
        with_gpu_token_embd(CHAT_LLAMACPP_ARGS),
        with_gpu_token_embd(COMPACT_LLAMACPP_ARGS),
        "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 "
        "--ctx-checkpoints 16",
        with_gpu_token_embd(
            "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5 "
            "--ctx-checkpoints 16"
        ),
        "--parallel 3 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5",
        "--parallel 2 --kv-unified --cache-ram 0 --slot-prompt-similarity 0.5",
        "--parallel 1",
    }
)


def saved_llamacpp_backend(catalog_entry: Optional[Dict[str, Any]]) -> Optional[str]:
    """The llama.cpp backend saved for a model in Lemonade, if any."""
    options = (catalog_entry or {}).get("recipe_options")
    if not isinstance(options, dict):
        return None
    backend = options.get("llamacpp_backend")
    if not isinstance(backend, str) or not backend.strip():
        return None
    return backend.strip().lower()


def users_llamacpp_args(catalog_entry: Optional[Dict[str, Any]]) -> Optional[str]:
    """The llama.cpp args saved for a model in Lemonade by someone other than GAIA.

    Read from the model's ``/models`` entry (``recipe_options.llamacpp_args``:
    the model's registry options with ``recipe_options.json`` on top). None
    when nothing is saved, the value is blank, or it is GAIA's own chat flags.
    """
    options = (catalog_entry or {}).get("recipe_options")
    if not isinstance(options, dict):
        return None
    args = options.get("llamacpp_args")
    if not isinstance(args, str) or not args.strip():
        return None
    if " ".join(args.split()) in _GAIA_SAVED_CHAT_ARGS:
        return None
    return args.strip()


#: How long a load that crashed llama-server through all its retries is refused
#: when asked again unchanged. Every chat turn asks for the load, so without
#: this a model that can never start re-crashed llama-server on every message.
MODEL_LOAD_CRASH_COOLDOWN_S = 120.0

LOAD_CRASH_HELP_URL = "https://amd-gaia.ai/docs/reference/troubleshooting"

#: (base_url, model, load options) -> (monotonic time it failed, its error).
_CRASHED_LOADS: Dict[Tuple[str, str, str], Tuple[float, str]] = {}
_CRASHED_LOADS_LOCK = threading.Lock()


def _crashed_load_key(
    base_url: str, request_data: Dict[str, Any], users_args: Optional[str]
) -> tuple:
    """Identify a load by everything that decides how llama-server starts,
    including the args saved in Lemonade that a request without its own uses."""
    model = (request_data.get("model_name") or "").lower().removeprefix("user.")
    options = {
        k: v for k, v in request_data.items() if k not in ("model_name", "save_options")
    }
    options["saved_llamacpp_args"] = users_args
    return (base_url, model, json.dumps(options, sort_keys=True))


def _remember_crashed_load(key: tuple, message: str) -> None:
    with _CRASHED_LOADS_LOCK:
        _CRASHED_LOADS[key] = (time.monotonic(), message)


def _forget_crashed_loads(base_url: str, model_name: str) -> None:
    """Drop every remembered crash of *model_name*: it has just loaded."""
    model = (model_name or "").lower().removeprefix("user.")
    with _CRASHED_LOADS_LOCK:
        for key in [k for k in _CRASHED_LOADS if k[:2] == (base_url, model)]:
            del _CRASHED_LOADS[key]


def _recent_crash(key: tuple) -> Optional[Tuple[float, str]]:
    """``(seconds since, error)`` if this exact load crashed within the cooldown."""
    with _CRASHED_LOADS_LOCK:
        seen = _CRASHED_LOADS.get(key)
        if seen is None:
            return None
        ago = time.monotonic() - seen[0]
        if ago >= MODEL_LOAD_CRASH_COOLDOWN_S:
            del _CRASHED_LOADS[key]
            return None
        return ago, seen[1]


def _load_args_hint(sent_args: Optional[str], users_args: Optional[str]) -> str:
    """Which llama.cpp args the failed load used, and how the user changes them."""
    if sent_args and without_gpu_token_embd(sent_args) in (
        CHAT_LLAMACPP_ARGS,
        COMPACT_LLAMACPP_ARGS,
    ):
        return (
            f" GAIA started it with its chat flags (llamacpp_args "
            f"'{sent_args}'), which some models and llama.cpp builds "
            "cannot start with. To use your own llama.cpp arguments instead, "
            "save them for the model in Lemonade (its model settings, or a "
            "load with save_options); GAIA then loads it with those. See "
            f"{LOAD_CRASH_HELP_URL}"
        )
    if users_args:
        return (
            " It was started with the llama.cpp arguments saved for it in "
            f"Lemonade ('{users_args}'); change them in the model's settings "
            "in Lemonade."
        )
    return ""


class _ModelRequestGate:
    """Lets in as many of this process's requests to one model as it serves at once.

    Re-entrant per thread, like a ``threading.RLock``: a thread already inside
    enters again at once. ``acquire(capacity=n)`` waits while *n* requests are
    in, or fewer when one inside asked for less; capacity one waits until it is
    alone, and requests arriving while it waits queue behind it.

    A thread inside that waits for or checks a load of the model sends it
    nothing meanwhile, so it steps aside (:meth:`step_aside`). A load or unload
    (:meth:`begin_load`) waits until every other thread inside has stepped
    aside or left, so it never cuts off a reply; while it waits and runs, no
    request enters or steps back. A load nests in a load the same thread runs
    (an unload and load that must happen together). A thread steps back
    (:meth:`step_back`) only with room under what the model serves now, which
    the load may have changed.
    """

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._depth: Dict[int, int] = {}
        self._capacity: Dict[int, int] = {}
        self._alone_waiting = 0
        self._aside: Dict[int, int] = {}
        self._loads_waiting = 0
        self._loading: Optional[int] = None
        self._load_depth = 0

    def acquire(
        self, blocking: bool = True, timeout: float = -1, *, capacity: int = 1
    ) -> bool:
        me = threading.get_ident()
        with self._cv:
            if me in self._depth:
                self._depth[me] += 1
                return True
            alone = capacity <= 1
            deadline = None if timeout < 0 else time.monotonic() + timeout
            if alone:
                self._alone_waiting += 1
            try:
                while not self._has_room(me, capacity, alone):
                    remaining = (
                        None if deadline is None else deadline - time.monotonic()
                    )
                    if not blocking or (remaining is not None and remaining <= 0):
                        return False
                    self._cv.wait(remaining)
            finally:
                if alone:
                    self._alone_waiting -= 1
            self._depth[me] = 1
            self._capacity[me] = capacity
            return True

    def release(self) -> None:
        me = threading.get_ident()
        with self._cv:
            if me not in self._depth:
                raise RuntimeError("cannot release un-acquired lock")
            self._depth[me] -= 1
            if self._depth[me]:
                return
            del self._depth[me]
            del self._capacity[me]
            self._cv.notify_all()

    def _has_room(self, me: int, capacity: int, alone: bool) -> bool:
        if self._loading == me:
            return True
        # Before the empty check: a load run by a thread that is not inside
        # still keeps newcomers out.
        if self._load_pending():
            return False
        if not self._depth:
            return True
        if alone or self._alone_waiting:
            return False
        return len(self._depth) < min(capacity, *self._capacity.values())

    def _load_pending(self) -> bool:
        return bool(self._loads_waiting) or self._loading is not None

    def held_here(self) -> bool:
        """Whether the calling thread is inside."""
        with self._cv:
            return threading.get_ident() in self._depth

    def _using(self, me: int) -> List[int]:
        """The other threads inside that have not stepped aside."""
        return [t for t in self._depth if t != me and t not in self._aside]

    def _wait_until(self, ready: Callable[[], bool], timeout: float) -> bool:
        if ready():
            return True
        deadline = time.monotonic() + timeout
        while not ready():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._cv.wait(remaining)
        return True

    def step_aside(self) -> bool:
        """Mark the calling thread inside as not using the model; False when
        it is not inside. Nested calls count, like the gate itself."""
        me = threading.get_ident()
        with self._cv:
            if me not in self._depth:
                return False
            self._aside[me] = self._aside.get(me, 0) + 1
            self._cv.notify_all()
            return True

    def step_back(self, timeout: float, *, capacity: int = 1) -> bool:
        """Use the model again after :meth:`step_aside`.

        Waits while a load is pending or running, and until the threads using
        the model leave room under *capacity*, what the model serves now (never
        more than this thread entered with). False on timeout, still aside.
        """
        me = threading.get_ident()
        with self._cv:
            if self._aside[me] > 1:
                self._aside[me] -= 1
                return True
            capacity = min(capacity, self._capacity[me])

            def ready() -> bool:
                if self._load_pending():
                    return False
                using = self._using(me)
                if not using:
                    return True
                return len(using) < min(capacity, *(self._capacity[t] for t in using))

            if not self._wait_until(ready, timeout):
                return False
            del self._aside[me]
            self._capacity[me] = capacity
            self._cv.notify_all()
            return True

    def leave_aside(self) -> None:
        """Undo one :meth:`step_aside` without waiting, as a thread does on its
        way out after a failure."""
        me = threading.get_ident()
        with self._cv:
            count = self._aside.get(me, 0)
            if count > 1:
                self._aside[me] = count - 1
            elif count:
                del self._aside[me]
            self._cv.notify_all()

    def want_load(self) -> None:
        """Announce a load or unload: from now on nobody enters or steps back
        until :meth:`end_load`."""
        with self._cv:
            self._loads_waiting += 1

    def begin_load(self, timeout: float) -> bool:
        """After :meth:`want_load`: wait until no other thread inside uses the
        model and no other load runs, then run this one. False on timeout.
        Inside a load of its own the thread nests at once."""
        me = threading.get_ident()
        with self._cv:
            if self._loading == me:
                self._loads_waiting -= 1
                self._load_depth += 1
                return True
            if not self._wait_until(
                lambda: self._loading is None and not self._using(me), timeout
            ):
                return False
            self._loads_waiting -= 1
            self._loading = me
            return True

    def end_load(self) -> None:
        """Finish the calling thread's load, or give up its :meth:`want_load`."""
        me = threading.get_ident()
        with self._cv:
            if self._loading == me and self._load_depth:
                self._load_depth -= 1
            elif self._loading == me:
                self._loading = None
            else:
                self._loads_waiting -= 1
            self._cv.notify_all()


#: This process's requests to each local model. With --kv-unified every slot is
#: promised the whole window from one shared pool, and two active requests that
#: together outgrow it both fail with "Context size has been exceeded" (llama.cpp
#: never evicts an active slot), so a model runs one request at a time unless
#: Lemonade reports it serves more safely (see
#: :meth:`LemonadeClient.parallel_capacity`). The daemon's broker lease does the
#: same across processes.
_LOCAL_REQUEST_LOCKS: Dict[str, _ModelRequestGate] = {}
_LOCAL_REQUEST_LOCKS_GUARD = threading.Lock()

#: One check-and-load per local model at a time in this process, so requests
#: sharing a model never load it twice at once.
_MODEL_LOAD_LOCKS: Dict[str, threading.RLock] = {}


def _local_model_key(model: str) -> str:
    return model[len("user.") :] if model.startswith("user.") else model


def _local_request_lock(model: str) -> _ModelRequestGate:
    """The gate for this process's requests to local *model*."""
    with _LOCAL_REQUEST_LOCKS_GUARD:
        return _LOCAL_REQUEST_LOCKS.setdefault(
            _local_model_key(model), _ModelRequestGate()
        )


def _model_load_lock(model: str) -> threading.RLock:
    """The lock around this process's check-and-load of local *model*."""
    with _LOCAL_REQUEST_LOCKS_GUARD:
        return _MODEL_LOAD_LOCKS.setdefault(_local_model_key(model), threading.RLock())


#: Replies per model still being read after their caller left (``watch_stream``
#: drains NPU streams); the model is busy until they end.
_DRAINING: Dict[str, int] = {}
_DRAINING_CHANGED = threading.Condition()


def _begin_drain(model: str) -> Callable[[], None]:
    """Count a drain of *model*'s stream; returns the call that ends it."""
    key = _local_model_key(model)
    with _DRAINING_CHANGED:
        _DRAINING[key] = _DRAINING.get(key, 0) + 1

    def end() -> None:
        with _DRAINING_CHANGED:
            _DRAINING[key] -= 1
            if not _DRAINING[key]:
                del _DRAINING[key]
            _DRAINING_CHANGED.notify_all()

    return end


def _wait_for_drains(model: str) -> None:
    """Wait, reported and cancellable, until no reply of *model* is draining."""
    key = _local_model_key(model)
    with _DRAINING_CHANGED:
        if not _DRAINING.get(key):
            return
    from gaia.daemon import broker_client

    started = time.monotonic()
    limit, source = broker_client.current_wait_limit()
    next_update = started
    while True:
        now = time.monotonic()
        waited = now - started
        if limit is not None and waited >= limit:
            raise broker_client.BrokerUnavailableError(
                f"no turn on '{model}' within the {limit:g}s wait limit: a "
                "stopped reply in this process is still finishing. The model is "
                "busy, not broken." + broker_client.wait_limit_hint(source),
                status_code=504,
            )
        with _DRAINING_CHANGED:
            if not _DRAINING.get(key):
                break
            wait = broker_client.LOCAL_WAIT_POLL_S
            if limit is not None:
                wait = min(wait, limit - waited)
            _DRAINING_CHANGED.wait(wait)
        now = time.monotonic()
        if now >= next_update:
            broker_client.notify_wait(
                {
                    "event": "queued",
                    "scope": "process",
                    "model": model,
                    "position": 1,
                    "queue_length": 1,
                    "waited_s": now - started,
                    "reason": "it is finishing a reply that was stopped",
                }
            )
            next_update = now + broker_client.LOCAL_WAIT_UPDATE_EVERY_S
        broker_client.check_cancelled(f"'{model}' (finishing a stopped reply)")
    broker_client.notify_wait(
        {
            "event": "granted",
            "scope": "process",
            "model": model,
            "waited_s": time.monotonic() - started,
        }
    )


#: Time a model-slot lease allows on top of the request budget for the load it
#: may do first. The broker's fixed TTL, which a load always had before.
LEASE_LOAD_MARGIN_S = 900


@contextmanager
def _holding_local_request_lock(model: str, capacity: int = 1):
    """Hold *model*'s gate; a wait for it is reported and cancellable.

    Reported and cancelled like a broker wait (see
    :func:`gaia.daemon.broker_client.lease_wait_listener`), so a request queued
    behind another in this process reads as waiting, and a stopped turn stops.
    *capacity* is how many requests may hold it together (see
    :class:`_ModelRequestGate`).
    """
    lock = _local_request_lock(model)
    # Only a gate takes a capacity; one admits a single holder like any lock.
    share = {"capacity": capacity} if capacity > 1 else {}
    if not lock.acquire(blocking=False, **share):
        _wait_in_process(
            model,
            lambda wait: lock.acquire(timeout=wait, **share),
            undo=lock.release,
            busy="another request in this process is still using it",
            reason="another request in this process is using it",
            cancel_label=f"'{model}' (in use by this process)",
        )
    try:
        _wait_for_drains(model)
        yield
    finally:
        lock.release()


def _wait_in_process(
    model: str,
    attempt: Callable[[float], bool],
    *,
    undo: Optional[Callable[[], None]] = None,
    busy: str,
    reason: str,
    cancel_label: str,
) -> None:
    """Retry *attempt* until it succeeds, reported and cancellable like a broker wait.

    *attempt* waits up to the seconds it is given and says whether it got what
    it waits for. The wait limit raises :class:`BrokerUnavailableError` naming
    *busy*; queue updates name *reason*. *undo* gives back what the last
    attempt got if reporting the grant fails.
    """
    from gaia.daemon import broker_client

    limit, source = broker_client.current_wait_limit()
    started = time.monotonic()
    next_update = started
    while True:
        now = time.monotonic()
        if limit is not None and now - started >= limit:
            raise broker_client.BrokerUnavailableError(
                f"no turn on '{model}' within the {limit:g}s wait limit: "
                f"{busy}. The model is busy, not broken."
                + broker_client.wait_limit_hint(source),
                status_code=504,
            )
        if now >= next_update:
            broker_client.notify_wait(
                {
                    "event": "queued",
                    "scope": "process",
                    "model": model,
                    "position": 1,
                    "queue_length": 1,
                    "waited_s": now - started,
                    "reason": reason,
                }
            )
            next_update = now + broker_client.LOCAL_WAIT_UPDATE_EVERY_S
        broker_client.check_cancelled(cancel_label)
        if attempt(broker_client.LOCAL_WAIT_POLL_S):
            break
    try:
        broker_client.notify_wait(
            {
                "event": "granted",
                "scope": "process",
                "model": model,
                "waited_s": time.monotonic() - started,
            }
        )
    except BaseException:
        if undo is not None:
            undo()
        raise


@contextmanager
def _stepped_aside(model: str, capacity: Callable[[], int]):
    """Step this thread's request to local *model* aside while it waits for or
    checks a load (see :class:`_ModelRequestGate`), and back in afterwards with
    room under *capacity*, read once the load is done."""
    gate = _local_request_lock(model)
    if not gate.step_aside():
        yield
        return
    try:
        yield
    except BaseException:
        gate.leave_aside()
        raise
    try:
        if not gate.step_back(0, capacity=capacity()):
            _wait_in_process(
                model,
                lambda wait: gate.step_back(wait, capacity=capacity()),
                busy=(
                    "other requests in this process are using it, and it now "
                    "serves fewer at once"
                ),
                reason="other requests in this process are using it",
                cancel_label=f"'{model}' (in use by this process)",
            )
    except BaseException:
        gate.leave_aside()
        raise


@contextmanager
def _holding_model_alone(model: str, action: str = "load"):
    """Keep this process's other requests off local *model* while this thread
    loads or unloads it (*action*, for the messages).

    Waits, reported and cancellable, until every other request using it has
    finished its reply; the wait limit fails this load rather than cutting a
    reply off. Requests waiting for a load of their own have stepped aside and
    do not count. Nobody enters or steps back meanwhile. Nests in a load this
    thread already runs.
    """
    gate = _local_request_lock(model)
    aside = gate.step_aside()
    try:
        with _model_load_lock(model):
            gate.want_load()
            try:
                if not gate.begin_load(0):
                    _wait_in_process(
                        model,
                        gate.begin_load,
                        busy=(
                            "other requests in this process are still using it, "
                            f"and {action}ing it now would cut them off"
                        ),
                        reason=(
                            "it waits for the other requests in this process "
                            f"to finish before {action}ing"
                        ),
                        cancel_label=(
                            f"'{model}' (to {action} once its replies finish)"
                        ),
                    )
                _wait_for_drains(model)
                yield
            finally:
                gate.end_load()
    finally:
        if aside:
            gate.leave_aside()


@contextmanager
def _unloading_alone(model: Optional[str]):
    """Hold each local model an unload removes alone, as a load does, when the
    calling thread is inside a request to it (every such model when *model* is
    None, a global unload).

    A request sharing the model would otherwise unload it under the others'
    replies. An unload from outside any request to the model runs at once, as
    it always has.
    """
    with _LOCAL_REQUEST_LOCKS_GUARD:
        gates = dict(_LOCAL_REQUEST_LOCKS)
    if model is not None:
        key = _local_model_key(model)
        gates = {key: gates[key]} if key in gates else {}
    with ExitStack() as stack:
        # One order for every thread, so two global unloads never deadlock.
        for key in sorted(k for k, gate in gates.items() if gate.held_here()):
            stack.enter_context(_holding_model_alone(key, action="unload"))
        yield


def _capacity_from_parallel(parallel: Any) -> int:
    """Requests a model serves at once without one failing another, from the
    ``parallel`` object Lemonade's ``/health`` reports for it; one otherwise."""
    if not isinstance(parallel, dict):
        return 1
    requests = parallel.get("requests")
    if isinstance(requests, bool) or not isinstance(requests, int) or requests < 2:
        return 1
    # Each request has its own context, or a full pool makes it wait, not fail.
    if parallel.get("kv") == "per_request" or parallel.get("on_overflow") == "queue":
        return requests
    return 1


#: (base_url, model) -> capacity of each model the last ``/health`` listed.
_PARALLEL_CAPACITY: Dict[Tuple[str, str], int] = {}


def _forget_parallel_capacity(base_url: str, model: Optional[str] = None) -> None:
    """Forget what *base_url* served for *model* (every model when None), as a
    load or unload in this process changes it; the next ``/health`` reads it."""
    with _LOCAL_REQUEST_LOCKS_GUARD:
        for key in list(_PARALLEL_CAPACITY):
            if key[0] == base_url and (
                model is None or key[1] == _local_model_key(model)
            ):
                del _PARALLEL_CAPACITY[key]


def _remember_parallel_capacity(base_url: str, health: Any) -> None:
    """Record the capacity of every model *health* lists as loaded, and forget
    the models it no longer lists."""
    if not isinstance(health, dict):
        return
    loaded = {}
    for entry in health.get("all_models_loaded") or []:
        if not isinstance(entry, dict):
            continue
        capacity = _capacity_from_parallel(entry.get("parallel"))
        for name in (entry.get("model_name"), entry.get("id")):
            if isinstance(name, str) and name:
                loaded[(base_url, _local_model_key(name))] = capacity
    with _LOCAL_REQUEST_LOCKS_GUARD:
        for key in [k for k in _PARALLEL_CAPACITY if k[0] == base_url]:
            del _PARALLEL_CAPACITY[key]
        _PARALLEL_CAPACITY.update(loaded)


def _slots_in_flags(flags: List[str]) -> Optional[int]:
    """The ``--parallel`` / ``-np`` value in llama-server *flags*, if any."""
    for i, flag in enumerate(flags):
        name, _, inline = flag.partition("=")
        if name not in ("--parallel", "-np"):
            continue
        value = inline or (flags[i + 1] if i + 1 < len(flags) else "")
        try:
            return int(value)
        except ValueError:
            return None
    return None


# Called with the model's name after this process loads a model.
_MODEL_LOAD_LISTENERS: List[Callable[[str], None]] = []


def add_model_load_listener(listener: Callable[[str], None]) -> None:
    """Call *listener(model_name)* after every model this process loads.

    How the Agent UI keeps count of the models it loaded itself, including
    the ones its agents reload mid-turn.
    """
    if listener not in _MODEL_LOAD_LISTENERS:
        _MODEL_LOAD_LISTENERS.append(listener)


def profile_ctx_size(device: Optional[str]) -> int:
    """Context window for *device*'s profile.

    With a model in hand, use :func:`resolve_ctx_size`, which sizes the window
    to that model and this machine's memory.
    """
    return NPU_CTX_SIZE if (device or "").strip().lower() == "npu" else GPU_CTX_SIZE


def npu_default_ctx(model: Optional[str] = None) -> int:
    """The window *model* gets before this machine's memory is known: FastFlowLM's
    default, or its MODELS floor when that is larger."""
    requirement = find_model_requirement(model) if model else None
    return max(NPU_CTX_SIZE, requirement.min_ctx_size if requirement else 0)


def runs_on_npu(model: Optional[str]) -> bool:
    """Whether Lemonade runs *model* on the NPU (a FastFlowLM ``-FLM`` build).

    Only these carry the NPU's context ceiling. A GGUF model runs on llama.cpp
    whatever ``default_device`` says, so the ceiling must never reach it.
    """
    return bool(model) and str(model).strip().lower().endswith("-flm")


#: (base_url, capacity) pairs already read from Lemonade in this process.
_CAPACITY_CACHE: Dict[str, Any] = {}
#: (base_url, /system-info body) pairs already read in this process.
_SYSTEM_INFO_CACHE: Dict[str, Any] = {}
_CAPACITY_LOCK = threading.Lock()


def _key_arg(api_key: Optional[str]) -> Dict[str, str]:
    """``api_key=`` for a helper below, only when the caller was given one."""
    return {"api_key": api_key} if api_key else {}


def _system_info(url: str, api_key: Optional[str] = None) -> Dict[str, Any]:
    """Lemonade's ``/system-info`` at *url*, read once per process.

    While Lemonade does not answer, the hardware it last reported, which is not
    cached here so its next answer replaces it.
    """
    with _CAPACITY_LOCK:
        if url in _SYSTEM_INFO_CACHE:
            return _SYSTEM_INFO_CACHE[url]
    client = LemonadeClient(base_url=url, verbose=False, **_key_arg(api_key))
    info, live = read_system_info(url, client.get_system_info, **_key_arg(api_key))
    if live:
        with _CAPACITY_LOCK:
            _SYSTEM_INFO_CACHE[url] = info
    return info


def machine_capacity(base_url: Optional[str] = None, api_key: Optional[str] = None):
    """This machine's :class:`~gaia.llm.model_fit.MachineCapacity`, from Lemonade.

    Read once per server per process. Raises :class:`LemonadeClientError` when
    the server does not answer and :class:`~gaia.llm.model_fit.ModelFitError`
    when its answer names no memory; neither is cached, so a server that starts
    later is read then.
    """
    from gaia.llm.model_fit import capacity_from_system_info

    url = base_url or resolve_lemonade_base_url()
    with _CAPACITY_LOCK:
        if url in _CAPACITY_CACHE:
            return _CAPACITY_CACHE[url]
    capacity = capacity_from_system_info(_system_info(url, **_key_arg(api_key)))
    with _CAPACITY_LOCK:
        if url in _SYSTEM_INFO_CACHE:
            _CAPACITY_CACHE[url] = capacity
    return capacity


#: Where the "not enough free memory" error sends a user.
FREE_MEMORY_HELP_URL = (
    "https://amd-gaia.ai/docs/reference/troubleshooting#not-enough-free-memory"
)
#: (base_url, model_id, requested ctx) -> the window free memory allowed.
_FITTED_CTX_CACHE: Dict[Tuple[str, str, int], int] = {}
#: The :data:`_FITTED_CTX_CACHE` keys whose window is a loaded one that was kept.
_KEPT_RESIDENT_KEYS: Set[Tuple[str, str, int]] = set()


def _is_local_url(url: str) -> bool:
    """Whether *url* is a Lemonade on this machine, whose memory the OS reports."""
    from urllib.parse import urlparse

    if not isinstance(url, str):
        return False
    host = (urlparse(url).hostname or "").lower()
    return host in ("localhost", "::1", "0.0.0.0") or host.startswith("127.")


def _free_memory_for(url: str, model_id: str, api_key: Optional[str] = None):
    """:func:`_free_memory_snapshot` on the pool *model_id* loads into: the
    system RAM the OS reports free for an NPU model, else the GPU's."""
    if not runs_on_npu(model_id):
        return _free_memory_snapshot(url, **_key_arg(api_key))
    from gaia.llm.model_fit import npu_free_memory, read_os_memory

    _, resident = _free_memory_snapshot(url, **_key_arg(api_key))
    return (
        npu_free_memory(_system_info(url, **_key_arg(api_key)), read_os_memory()),
        resident,
    )


class _Resident(dict):
    """``{loaded model: ctx}``, plus the chat models a chat-model load unloads."""

    #: Lemonade keeps one chat model: loading another unloads these first.
    replaced_by_chat_load: Tuple[str, ...] = ()
    #: The GPU pool's free memory once the NPU models among them are unloaded.
    #: Their memory is RAM, which is only part of what a GPU pool counts.
    free_without_npu_chat: Any = None


def _free_memory_snapshot(url: str, api_key: Optional[str] = None):
    """``(FreeMemory or None, {loaded model: ctx})`` for the Lemonade at *url*.

    Raises :class:`LemonadeClientError` when Lemonade does not answer and
    :class:`~gaia.llm.model_fit.ModelFitError` when its ``/system-info`` is
    unusable.
    """
    import dataclasses

    from gaia.llm.model_fit import free_memory, read_os_memory

    os_memory = read_os_memory()
    free = free_memory(_system_info(url, **_key_arg(api_key)), os_memory)
    client = LemonadeClient(base_url=url, verbose=False, **_key_arg(api_key))
    health = client.health_check(timeout=10)
    resident = _Resident()
    chat = []
    for entry in health.get("all_models_loaded") or []:
        name = entry.get("model_name") or entry.get("id")
        if name:
            resident[name] = entry_ctx_size(entry) or 0
            if entry.get("type") in ("llm", "vlm") and entry.get("recipe") != "cloud":
                chat.append(name)
    if (health.get("max_models") or {}).get("llm") == 1:
        resident.replaced_by_chat_load = tuple(chat)
        npu_gb = 0.0
        for name in chat:
            leaving = find_model_requirement(name)
            if leaving is not None and leaving.size_gb and runs_on_npu(name):
                npu_gb += _footprint_gb(leaving, resident[name] or leaving.min_ctx_size)
        if npu_gb and free is not None:
            room = os_memory.commit_room_gb
            resident.free_without_npu_chat = free_memory(
                _system_info(url, **_key_arg(api_key)),
                dataclasses.replace(
                    os_memory,
                    ram_available_gb=os_memory.ram_available_gb + npu_gb,
                    commit_room_gb=None if room is None else room + npu_gb,
                ),
            )
    return free, resident


def _footprint_gb(requirement: "ModelRequirement", ctx: int) -> float:
    """Memory *requirement*'s model holds when loaded with a *ctx* window."""
    from gaia.llm.model_fit import kv_cache_gb, required_memory_gb

    return required_memory_gb(
        requirement.loaded_gb or 0.0,
        kv_cache_gb(requirement.kv_bytes_per_token, ctx) + requirement.engine_extra_gb,
    )


def _with_own_memory(free, resident, requirement: "ModelRequirement"):
    """*free* plus the memory this load gets back: what *requirement*'s model
    already holds (a reload replaces it), and what the chat model it replaces
    holds, which Lemonade unloads first. Without the second, switching between
    a model's NPU and GPU builds is sized against the build being left.
    """
    import dataclasses

    back = 0.0
    for name, ctx in resident.items():
        if _model_ids_match(name, requirement.model_id):
            back += _footprint_gb(requirement, ctx or requirement.min_ctx_size)
    if requirement.model_type in (ModelType.LLM, ModelType.VLM):
        on_npu = runs_on_npu(requirement.model_id)
        if not on_npu:
            free = getattr(resident, "free_without_npu_chat", None) or free
        for name in getattr(resident, "replaced_by_chat_load", ()):
            leaving = find_model_requirement(name)
            if (
                leaving is None
                or not leaving.size_gb
                or _model_ids_match(name, requirement.model_id)
                # Across the two pools the snapshot's own figure applies, or none.
                or runs_on_npu(name) != on_npu
            ):
                continue
            back += _footprint_gb(leaving, resident[name] or leaving.min_ctx_size)
    if not back:
        return free
    return dataclasses.replace(
        free,
        free_gb=free.free_gb + back,
        limit_gb=free.limit_gb + back,
        gpu_in_use_gb=max(0.0, free.gpu_in_use_gb - back),
    )


def free_memory_verdict(
    url: str,
    requirement: "ModelRequirement",
    window: int,
    api_key: Optional[str] = None,
):
    """Whether *requirement*'s model, at a *window*-token context, fits the
    memory free now on the Lemonade at *url*.

    The rule every load is refused by, so a choice made up front cannot
    disagree with it. None when this machine does not report free memory for
    that pool. Raises like :func:`_free_memory_snapshot`.
    """
    return _verdict_for(
        *_free_memory_for(url, requirement.model_id, **_key_arg(api_key)),
        requirement,
        window,
    )


def _verdict_for(free, resident, requirement: "ModelRequirement", window: int):
    """:func:`free_memory_verdict` on an already-read snapshot."""
    from gaia.llm.model_fit import check_free_memory, kv_cache_gb

    if free is None:
        return None
    free = _with_own_memory(free, resident, requirement)
    return check_free_memory(
        requirement.loaded_gb or 0.0,
        kv_cache_gb(requirement.kv_bytes_per_token, window)
        + requirement.engine_extra_gb,
        free.limit_gb,
        free.gpu_in_use_gb,
    )


def _forget_fitted_ctx(url: str, model_id: str) -> None:
    """Drop the windows decided for *model_id* at *url*, so they are re-measured."""
    requirement = find_model_requirement(model_id)
    if requirement is not None:
        model_id = requirement.model_id
    url = url.rstrip("/")
    with _CAPACITY_LOCK:
        for key in [k for k in _FITTED_CTX_CACHE if k[:2] == (url, model_id)]:
            del _FITTED_CTX_CACHE[key]
            _KEPT_RESIDENT_KEYS.discard(key)


def _forget_outgrown_kept_ctx(url: str, model: str) -> bool:
    """Forget a kept loaded window for *model* at *url*; True when there was one.

    Called once the server reports a larger window than that, so another
    process (the Agent UI's Settings reload) has since grown the load.
    """
    requirement = find_model_requirement(model)
    if requirement is None:
        return False
    url = url.rstrip("/")
    with _CAPACITY_LOCK:
        kept = any(k[:2] == (url, requirement.model_id) for k in _KEPT_RESIDENT_KEYS)
    if kept:
        _forget_fitted_ctx(url, requirement.model_id)
    return kept


def _abort_stream(response: Optional["requests.Response"]) -> None:
    """End a streaming response's blocked read from another thread.

    ``response.close()`` would wait on the lock the blocked read holds.
    ``shutdown()`` ends the read on Linux; on Windows only releasing the
    socket does, which closing the ``SocketIO`` under the reader (not the
    locked buffer around it) does. The reader then fails with an I/O error.
    """
    socket_io = getattr(
        getattr(getattr(getattr(response, "raw", None), "_fp", None), "fp", None),
        "raw",
        None,
    )
    sock = getattr(socket_io, "_sock", None)
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # already shut down or reset: the close below still applies
    socket_io.close()


def _lines_unless_stopped(
    response: "requests.Response", is_stopped: Callable[[], bool]
) -> Iterator[bytes]:
    """``response.iter_lines()``, read on a worker so Stop is seen within
    ``_STOP_CHECK_SECONDS`` even where hanging up does not wake a blocked read.

    The worker closes *response* when its read ends; the caller must not,
    since closing waits on the lock that read holds. Read errors are
    re-raised here, on the caller's thread.
    """
    lines: "queue.Queue[Tuple[str, Any]]" = queue.Queue()

    def read() -> None:
        try:
            for line in response.iter_lines():
                lines.put(("line", line))
            lines.put(("end", None))
        except BaseException as e:  # pylint: disable=broad-except
            lines.put(("error", e))  # re-raised on the caller's thread below
        finally:
            response.close()

    threading.Thread(target=read, name="gaia-pull-read", daemon=True).start()
    while True:
        try:
            kind, value = lines.get(timeout=_STOP_CHECK_SECONDS)
        except queue.Empty:
            if is_stopped():
                return
            continue
        if kind == "end":
            return
        if kind == "error":
            raise value
        yield value


def fit_ctx_to_free_memory(
    model: Optional[str],
    ctx: int,
    base_url: Optional[str] = None,
    *,
    keep_resident: bool = True,
    api_key: Optional[str] = None,
) -> int:
    """*ctx*, shrunk to the largest window the memory free right now holds.

    Only for a model GAIA knows the size of, on a Lemonade on this machine, and
    never when ``GAIA_CTX_SIZE`` pins the window. The answer is kept for the
    process, so a loaded model is not reloaded as free memory moves; a load
    refused for memory forgets it, so the next try measures again. A model
    already loaded at or above its floor keeps its window in a new process too. When not
    even ``MIN_CONTEXT_TOKENS`` fits, that floor is returned and the load
    decides (``LemonadeClient._check_free_memory``).

    *keep_resident* False is for a reload the user asked for: it measures
    again and grows a loaded window rather than keeping it.
    """
    from gaia.llm.model_fit import (
        ModelFitError,
        context_for_free_memory,
        required_memory_gb,
    )

    requirement = find_model_requirement(model)
    if (
        requirement is None
        or not requirement.size_gb
        or os.environ.get("GAIA_CTX_SIZE", "").strip()
    ):
        return ctx
    url = (base_url or resolve_lemonade_base_url()).rstrip("/")
    if not _is_local_url(url):
        return ctx
    key = (url, requirement.model_id, ctx)
    if not keep_resident:
        _forget_fitted_ctx(url, requirement.model_id)
    with _CAPACITY_LOCK:
        if key in _FITTED_CTX_CACHE:
            return _FITTED_CTX_CACHE[key]
    log = get_logger(__name__)
    try:
        free, resident = _free_memory_for(
            url, requirement.model_id, **_key_arg(api_key)
        )
    except (LemonadeClientError, ModelFitError) as e:
        # Not a guess: the load re-reads free memory and refuses if it cannot.
        log.warning(
            "Cannot read free memory (%s); asking for a %d-token window for %s.",
            e,
            ctx,
            requirement.model_id,
        )
        return ctx
    if free is not None:
        free = _with_own_memory(free, resident, requirement)
        reserve = 0.0
        for co_id in CO_RESIDENT_MODELS:
            co = find_model_requirement(co_id)
            if (
                co is not None
                and co.size_gb
                and not _model_ids_match(co.model_id, requirement.model_id)
                and not any(_model_ids_match(n, co.model_id) for n in resident)
            ):
                reserve += required_memory_gb(co.size_gb, co.engine_extra_gb)
        fitted = context_for_free_memory(
            size_gb=requirement.loaded_gb,
            kv_bytes_per_token=requirement.kv_bytes_per_token,
            ctx=ctx,
            free_gb=free.free_gb,
            reserve_gb=reserve,
        )
        if fitted is None:
            # The load decides at this floor; a refusal forgets it (below).
            fitted = min(MIN_CONTEXT_TOKENS, ctx)
        elif fitted < ctx:
            log.warning(
                "Only %.1f GB of memory is free, so %s loads with a %d-token "
                "window instead of %d. Close other apps for a larger window "
                "the next time it loads.",
                free.free_gb,
                requirement.model_id,
                fitted,
                ctx,
            )
        ctx = fitted
    kept = None
    if keep_resident:
        kept = _resident_window_to_keep(resident, requirement, ctx)
    if kept is not None:
        log.info(
            "%s is already loaded with a %d-token window; keeping it rather than "
            "reloading for %d because more memory is free now.",
            requirement.model_id,
            kept,
            ctx,
        )
        ctx = kept
    with _CAPACITY_LOCK:
        _FITTED_CTX_CACHE[key] = ctx
        if kept is not None:
            _KEPT_RESIDENT_KEYS.add(key)
    return ctx


def _resident_window_to_keep(
    resident, requirement: "ModelRequirement", ctx: int
) -> Optional[int]:
    """The window *requirement*'s model is loaded with, when a reload would only grow it.

    A loaded window at or above the model's guaranteed floor already serves
    every turn; reloading only because memory freed up since it loaded (setup
    sized it with other models still resident) costs a full reload and re-read
    of the prompt. None when it is not loaded, below the floor, or not smaller.
    """
    floor = min(requirement.min_ctx_size, ctx)
    loaded = [
        window
        for name, window in resident.items()
        if window and _model_ids_match(name, requirement.model_id)
    ]
    if not loaded:
        return None
    window = max(loaded)
    if floor <= window < ctx:
        return window
    return None


#: Models GAIA keeps loaded beside the chat model in a normal session, so a
#: window sized for the chat model must leave room for them.
CO_RESIDENT_MODELS = (DEFAULT_EMBEDDING_MODEL,)


def co_resident_reserve_gb(_capacity) -> float:
    """Memory the ``CO_RESIDENT_MODELS`` take from *capacity*'s pool.

    They load on the GPU (or system RAM on a CPU-only PC), the same pool the
    chat model's window is sized from.
    Every pool pays it, so the capacity itself does not change the amount.
    """
    from gaia.llm.model_fit import required_memory_gb

    total = 0.0
    for model_id in CO_RESIDENT_MODELS:
        mr = find_model_requirement(model_id)
        if mr is not None and mr.size_gb:
            total += required_memory_gb(mr.size_gb, mr.engine_extra_gb)
    return total


# Peak private memory through 200 turns on a Radeon 8060S, Vulkan. The
# 64K, three-slot Qwen3.5 2B vision server and its search server were
# measured separately. Neither number includes the rest of the app.
TINY_VISION_PEAK_MIB = 5674
EMBEDDING_GEMMA_MIB = 795


def kv_cache_for(
    requirement: "ModelRequirement",
    capacity,
    *,
    size_gb: Optional[float] = None,
    embedder_available: bool = True,
) -> float:
    """Memory beyond the weights and standard buffers for the fit check.

    Includes the KV cache at the chosen window and any extra runtime memory.
    *size_gb* is the weight size being judged when it came from the server.
    Setup knows when the embedder is neither installed nor selected. Without
    that evidence leave room for it whenever document search is enabled.
    """
    from gaia.llm.model_fit import kv_cache_gb, required_memory_gb

    window = context_for_capacity(requirement, capacity)
    extra = (
        kv_cache_gb(requirement.kv_bytes_per_token, window)
        + requirement.engine_extra_gb
    )
    if (
        requirement.model_id != TINY_DEFAULT_MODEL_NAME
        or capacity.memory_source != "AMD iGPU"
        or not capacity.installed_ram_gb
    ):
        return extra

    from gaia import harness_modes
    from gaia.config import GaiaConfig

    cfg = GaiaConfig.load()
    setup = harness_modes.resolve(
        cfg.harness_mode,
        cfg.harness_parts,
        ram_gb=capacity.installed_ram_gb,
        chat_model=requirement.model_id,
    )
    if setup.on("full_model_server") and setup.on("image_reading"):
        # The high-water mark already includes the weights, projector and KV.
        base = required_memory_gb(size_gb or requirement.size_gb)
        extra = max(extra, TINY_VISION_PEAK_MIB / 1024 - base)
    if embedder_available and setup.needs_embedder("gaiacpp"):
        # The context calculation leaves room for search but does not charge it.
        extra += EMBEDDING_GEMMA_MIB / 1024
    return extra


def context_for_capacity(requirement: "ModelRequirement", capacity) -> int:
    """The window *requirement*'s model loads with on a machine of *capacity*.

    A model that declares ``max_ctx_size`` and ``kv_bytes_per_token`` gets the
    largest window its KV cache can take after the weights and the co-resident
    models, from ``min_ctx_size`` up to its native maximum, in the memory it
    loads into. Any other model loads at ``min_ctx_size``. The default-model fit
    check and the load both call this, so they charge the same KV cache.
    The user's ``max_context_tokens`` lowers that maximum, never the floor.
    """
    if not requirement.scales_with_memory:
        return requirement.min_ctx_size
    from gaia.llm.context_choice import capped
    from gaia.llm.model_fit import largest_context, npu_capacity, with_app_headroom

    if runs_on_npu(requirement.model_id):
        capacity = npu_capacity(capacity)
        if capacity is None:
            return requirement.min_ctx_size
    else:
        # The window grows only into memory other apps can spare.
        capacity = with_app_headroom(capacity)
    return largest_context(
        size_gb=requirement.size_gb,
        kv_bytes_per_token=requirement.kv_bytes_per_token,
        min_ctx=requirement.min_ctx_size,
        max_ctx=capped(requirement.max_ctx_size, requirement.min_ctx_size),
        capacity=capacity,
        reserve_gb=co_resident_reserve_gb(capacity),
    )


def _model_ctx_size(
    requirement: "ModelRequirement",
    base_url: Optional[str],
    api_key: Optional[str] = None,
) -> int:
    """``context_for_capacity`` on this machine, reading its capacity from Lemonade.

    A server that cannot report its memory gets the model's registered floor,
    logged: the floor is the window GAIA guaranteed before windows scaled.
    """
    if not requirement.scales_with_memory:
        return requirement.min_ctx_size
    from gaia.llm.model_fit import ModelFitError

    try:
        capacity = machine_capacity(base_url, **_key_arg(api_key))
    except (LemonadeClientError, ModelFitError) as e:
        get_logger(__name__).warning(
            "Cannot read this machine's memory from Lemonade (%s); loading %s at "
            "its %d-token floor instead of sizing the window to memory.",
            e,
            requirement.model_id,
            requirement.min_ctx_size,
        )
        return requirement.min_ctx_size
    return context_for_capacity(requirement, capacity)


def _chosen_ctx_size(
    model: str, base_url: Optional[str], api_key: Optional[str] = None
) -> Optional[int]:
    """The window the user chose for *model* in Settings, checked against this PC.

    Raises :class:`LemonadeClientError` when the saved size no longer fits.
    """
    from gaia.llm.context_choice import (
        ContextChoiceError,
        check_saved_size,
        saved_context_size,
    )
    from gaia.llm.model_fit import ModelFitError

    tokens = saved_context_size(model)
    if tokens is None:
        return None
    if find_model_requirement(model) is None:
        # No memory figures to check against; only the 32K floor applies.
        try:
            check_saved_size(model, tokens, None)
        except ContextChoiceError as e:
            raise LemonadeClientError(str(e)) from e
        return tokens
    try:
        capacity = machine_capacity(base_url, **_key_arg(api_key))
    except (LemonadeClientError, ModelFitError) as e:
        raise LemonadeClientError(
            f"GAIA can't read this PC's memory ({e}), so it can't check that the "
            f"{tokens // 1024}K context size you chose for {model} fits, and won't "
            "load it unchecked. Choose Automatic in Settings › Models, or set "
            "GAIA_CTX_SIZE to pin a size yourself."
        ) from e
    try:
        check_saved_size(model, tokens, capacity)
    except ContextChoiceError as e:
        raise LemonadeClientError(str(e)) from e
    return tokens


def _noted_stream(stream: Generator, noted: Dict[str, Any]) -> Generator:
    """*stream*, closing its call-ledger entry when it ends, fails or is dropped."""
    try:
        yield from stream
    except GeneratorExit:
        call_ledger.end(noted, outcome="closed by caller")
        raise
    except Exception as e:
        call_ledger.end(noted, error=e)
        raise
    call_ledger.end(noted)


#: (model, cap) pairs already warned about a cap below the model's floor.
_CAP_BELOW_FLOOR_WARNED: set = set()


def resolve_ctx_size(
    model: Optional[str] = None,
    device: Optional[str] = None,
    base_url: Optional[str] = None,
    *,
    keep_resident: bool = True,
    api_key: Optional[str] = None,
) -> int:
    """Resolve the requested local window for startup and subsequent reloads.

    With *model*: its MODELS entry decides, sized to this machine's memory when
    the entry opts in (``context_for_capacity``) and shrunk to the memory free
    now (``fit_ctx_to_free_memory``); an unregistered model gets
    ``NPU_CTX_SIZE`` on the NPU and ``GPU_CTX_SIZE`` elsewhere, lowered to
    ``max_context_tokens`` but not below 32K. *device* is not
    consulted then: where a model runs is a property of the model, and a GGUF
    model on an NPU-profile machine still runs on llama.cpp. Without a model,
    the *device* profile (default: ``GaiaConfig.default_device``) decides.

    On a saved "Use mine" server automatic chat loads must fit the first turn.
    An explicit size in Settings or ``GAIA_CTX_SIZE`` takes precedence.
    *base_url* is the Lemonade asked for this machine's memory.
    *keep_resident* False grows a window already loaded instead of keeping it
    (``fit_ctx_to_free_memory``), for a reload the user asked for in Settings.
    An explicit client ``ctx_size_override`` remains a separate exact pin.
    """
    if model:
        requirement = find_model_requirement(model)
        # GAIA_CTX_SIZE (applied below) wins, so it can rescue a size that no longer fits.
        pinned = bool(os.environ.get("GAIA_CTX_SIZE", "").strip())
        chosen = (
            None if pinned else _chosen_ctx_size(model, base_url, **_key_arg(api_key))
        )
        inputs: Dict[str, Any] = {}
        if chosen is not None:
            # The user's pick is not shrunk to free memory; the load refuses instead.
            ctx, how = chosen, "chosen in Settings"
        elif requirement is not None:
            from gaia.llm.context_choice import cap_below_floor, context_cap

            sized = _model_ctx_size(requirement, base_url, **_key_arg(api_key))
            ctx = fit_ctx_to_free_memory(
                model, sized, base_url, keep_resident=keep_resident, **_key_arg(api_key)
            )
            how = "sized to this PC's memory, then to memory free now"
            cap = context_cap()
            inputs = {
                "for_capacity": sized,
                "after_free_memory": ctx,
                "min_ctx_size": requirement.min_ctx_size,
                "scales_with_memory": requirement.scales_with_memory,
                "max_context_tokens": cap,
            }
            # Setup and the next chat after an idle unload need the same window.
            if (
                not pinned
                and ctx < SMALLEST_SHARED_WINDOW
                and requirement.model_type in (ModelType.LLM, ModelType.VLM)
            ):
                from gaia.llm.lemonade_choice import (
                    external_mode_active,
                    is_users_server,
                )

                shared = (
                    is_users_server(base_url) if base_url else external_mode_active()
                )
                if shared:
                    ctx = SMALLEST_SHARED_WINDOW
                    how += ", raised to the minimum for chat on your server"
            below = cap_below_floor(cap, requirement.min_ctx_size, model)
            if below and (model, cap) not in _CAP_BELOW_FLOOR_WARNED:
                _CAP_BELOW_FLOOR_WARNED.add((model, cap))
                get_logger(__name__).warning("%s", below)
        else:
            from gaia.llm.context_choice import UNREGISTERED_MIN_CTX, capped

            on_npu = runs_on_npu(model)
            ctx = capped(NPU_CTX_SIZE if on_npu else GPU_CTX_SIZE, UNREGISTERED_MIN_CTX)
            how = "NPU default" if on_npu else "GPU default"
        # The compact server is llama.cpp's; an NPU model keeps its own window.
        compact = not runs_on_npu(model) and not full_model_server_on()
        if chosen is None and not pinned and compact:
            ctx = min(ctx, COMPACT_CONTEXT)
            how += ", capped by the compact model server (Settings › Abilities)"
    else:
        if device is None:
            from gaia.config import GaiaConfig

            device = GaiaConfig.load().default_device
        ctx = profile_ctx_size(device)
        how = f"{device} profile"

    override = os.environ.get("GAIA_CTX_SIZE", "").strip()
    if override:
        try:
            ctx = int(override)
        except ValueError as exc:
            raise LemonadeClientError(
                "GAIA_CTX_SIZE must be a positive integer (tokens); fix or unset it."
            ) from exc
        if ctx <= 0:
            raise LemonadeClientError(
                "GAIA_CTX_SIZE must be a positive integer (tokens); fix or unset it."
            )

    if override and ctx < DEFAULT_CONTEXT_SIZE:
        get_logger(__name__).warning(
            "GAIA_CTX_SIZE=%d is below the recommended %d tokens; agent prompts "
            "may be truncated. Increase or unset GAIA_CTX_SIZE if replies are empty.",
            ctx,
            DEFAULT_CONTEXT_SIZE,
        )
    if model:
        call_ledger.note_ctx_choice(
            model, ctx, "GAIA_CTX_SIZE" if override else how, **inputs
        )
    return ctx


def active_profile_ctx_size() -> int:
    """Context window this machine's configured device profile expects.

    For callers that must judge a reported ``n_ctx`` but carry no device of
    their own — the context-overflow classifiers. A machine runs one profile,
    so the persisted ``GaiaConfig.default_device`` is the answer; deriving it
    here is what keeps a correctly loaded NPU model at ``NPU_CTX_SIZE`` from
    reading as an undersized load.
    """
    from gaia.config import GaiaConfig, GaiaConfigError

    try:
        device = GaiaConfig.load().default_device
    except GaiaConfigError as exc:
        raise GaiaConfigError(
            f"Cannot resolve the inference device to size the expected context "
            f"window: {exc} Fix or delete {GaiaConfig.config_path()}, or run "
            "`gaia config set default_device gpu`."
        ) from exc
    return profile_ctx_size(device)


def resolve_effective_ctx_size(
    requested_ctx: int, max_context_window: Optional[int]
) -> int:
    """The ctx_size actually in force for a load of *requested_ctx* (#2992).

    ``profile_ctx_size`` picks a flat per-device value with no knowledge of
    the model being loaded. Lemonade's own llama.cpp backend already caps an
    over-large request at the model's trained context internally (logging
    ``n_ctx_seq > n_ctx_train``) — but it keeps *reporting* the requested
    value in ``recipe_options.ctx_size``, a config echo, not a measurement.
    Clamp against the model's real ``max_context_window`` so GAIA requests
    and reports the true ceiling instead of relying on — and repeating —
    that silent server-side cap.

    ``max_context_window`` of ``None`` or ``0`` means "unknown" (Lemonade
    hasn't resolved the model's metadata yet, e.g. before first download) —
    never treat that as "no ceiling"; the caller is responsible for warning
    when the ceiling can't be determined.
    """
    if not max_context_window or max_context_window <= 0:
        return requested_ctx
    return min(requested_ctx, max_context_window)


# ``_handle_large_tool_result``'s truncation trigger/target were tuned as a
# flat 30000/20000 chars for the NPU's 32768 ctx (#2620). Keep that profile
# exact and scale the same ratio to the active device's window instead of
# inventing a new budget.
_TRUNCATE_THRESHOLD_RATIO = 30000 / NPU_CTX_SIZE  # chars per ctx token
_TRUNCATE_TARGET_FRACTION = 2 / 3  # 20000 / 30000


def budget_for_ctx(ctx_size: int) -> Tuple[int, int]:
    """(threshold, target) char budget for a model with *ctx_size* tokens.

    The ratio is the NPU profile's tuned 30000/20000 for a 32768 window (#2620),
    scaled — so a bigger context earns a proportionally bigger allowance instead
    of a newly invented number.
    """
    threshold = round(ctx_size * _TRUNCATE_THRESHOLD_RATIO)
    target = round(threshold * _TRUNCATE_TARGET_FRACTION)
    return threshold, target


def truncation_budget(device: Optional[str]) -> Tuple[int, int]:
    """(threshold, target) char budget for large tool-result truncation.

    Deliberately more conservative than ``profile_ctx_size``: an unset or
    unrecognized *device* resolves to the NPU profile (today's flat
    30000/20000), never the larger GPU one. Handing an unconfirmed device
    the bigger budget would reopen the #1030 context-overflow class if the
    caller turns out to actually be running on NPU — only an explicit
    non-NPU device earns the larger allowance.

    This is the LOCAL profile. A remote model has its own, much larger window and
    must not be squeezed into local hardware's budget — see
    ``Agent._truncation_budget``.
    """
    return budget_for_ctx(truncation_ctx_size(device))


def truncation_ctx_size(device: Optional[str]) -> int:
    """The context window, in tokens, that ``truncation_budget`` sizes for *device*.

    NPU for an unset or unrecognized device, for the reason given there.
    """
    normalized = (device or "").strip().lower()
    return NPU_CTX_SIZE if not normalized or normalized == "npu" else GPU_CTX_SIZE


def split_backend_spec(spec: str) -> Tuple[str, str]:
    """Split a ``recipe:backend`` spec into its two parts.

    ``/install`` and ``/uninstall`` take the halves as separate fields and
    reject a combined one with a 400 naming the missing ``backend``.
    """
    recipe, _, backend = (spec or "").partition(":")
    if not recipe or not backend:
        raise ValueError(
            f"Invalid backend spec {spec!r}: expected 'recipe:backend' "
            "(e.g. 'flm:npu', 'llamacpp:vulkan')"
        )
    return recipe, backend


# =========================================================================
# Request Configuration Defaults
# =========================================================================
# Default timeout in seconds for regular API requests
# Increased to accommodate long-running coding and evaluation tasks
DEFAULT_REQUEST_TIMEOUT = 900

#: ``(connect, read)`` seconds for a status probe. ``/health`` answers in
#: milliseconds; a server that accepted the connection and is silent this long
#: is busy (usually loading a model for another app), not worth 900s of waiting.
PROBE_TIMEOUT = (3.05, 5.0)
#: ``/system-info`` enumerates devices, which can take seconds on a cold call.
SYSTEM_INFO_TIMEOUT = (3.05, 15.0)
#: ``/models``; with ``show_all`` it lists the whole catalog.
CATALOG_TIMEOUT = (3.05, 30.0)
#: Shortest timeout ``create_lemonade_client`` gives a load of an on-disk model.
_MIN_LOAD_SECONDS = 60.0
#: Seconds between status probes while a busy server is waited for.
_BUSY_POLL_SECONDS = 5.0
#: Longest Stop goes unseen while a status probe made during a wait runs.
_STOP_CHECK_SECONDS = 0.5
#: ``/health`` per-model ``status`` of a model taking or leaving the LLM slot.
#: A download holds no slot (and can take hours), so it is not one of them.
_LOADING_STATES = frozenset({"loading", "evicting", "pending", "queued"})

# Upstream's own per-request default (resources/defaults.json), and the ceiling
# it uses for long validation legs. A wedged request must still end.
_UPSTREAM_GLOBAL_TIMEOUT = 600
_MAX_REQUEST_BUDGET = 3600
# Assumed FLOOR for prefill throughput, tokens/second — deliberately pessimistic.
# Overshooting costs wall-clock only on a request that was already failing;
# undershooting truncates a real answer.
_MIN_PREFILL_TOKENS_PER_SECOND = 32
#: Raises the budget on a machine slower than that floor. Honored by BOTH ends,
#: so the server and the client cannot be set to disagree.
REQUEST_BUDGET_ENV = "GAIA_LEMONADE_REQUEST_BUDGET"


def request_budget_seconds(ctx_size: Optional[int] = None) -> int:
    """Seconds one chat request may take, scaled to the window in use.

    Follows ``budget_for_ctx``: derive from the context size rather than invent a
    second number that can drift from it. A long document arrives as one large
    prefill, and 65536 tokens on a slow machine does not finish inside the 600s
    Lemonade allows by default — the request dies and the answer is truncated.

    Never returns less than ``DEFAULT_REQUEST_TIMEOUT``, so this only ever raises
    the ceiling. Both ends use it: lemond's ``global_timeout`` and the client's
    own read timeout, which otherwise caps the server's budget at 900s and
    reintroduces exactly the drift this removes.

    ``GAIA_LEMONADE_REQUEST_BUDGET`` overrides it outright. An unusable value
    raises rather than falling back — a timeout quietly other than the one you
    set is worse than being told to fix it.
    """
    override = os.environ.get(REQUEST_BUDGET_ENV, "").strip()
    if override:
        try:
            seconds = int(override)
        except ValueError as e:
            raise LemonadeClientError(
                f"{REQUEST_BUDGET_ENV} must be a whole number of seconds; got "
                f"{override!r}. Fix or unset it."
            ) from e
        if seconds <= 0:
            raise LemonadeClientError(
                f"{REQUEST_BUDGET_ENV} must be greater than 0; got {seconds}."
            )
        return seconds

    if ctx_size is None:
        ctx_size = resolve_ctx_size()
    budget = -(-max(ctx_size, 0) // _MIN_PREFILL_TOKENS_PER_SECOND)  # ceil
    budget = max(_UPSTREAM_GLOBAL_TIMEOUT, min(_MAX_REQUEST_BUDGET, budget))
    return max(DEFAULT_REQUEST_TIMEOUT, budget)


# Default timeout in seconds for model loading operations
# Increased for large model downloads and loading (10x increase for streaming stability)
DEFAULT_MODEL_LOAD_TIMEOUT = 12000

# Resilience to the transient AMD-Vulkan "llama-server failed to start" fault:
# the same load succeeds on a retry once the GPU/driver state settles. The fault
# is "windowed" (a bad period of consecutive failures that then clears), so the
# retry uses an ESCALATING backoff to give a short window time to pass. Bounded
# and explicit (callers can override via load_model(load_retries=)). With 3
# retries the backoff is 8s, 16s, 24s (~48s total) before failing loudly -- a
# one-time model load can afford that; a longer active window needs an upstream
# fix, not unbounded waiting.
DEFAULT_MODEL_LOAD_RETRIES = 3
MODEL_LOAD_RETRY_BACKOFF = 8  # base seconds; escalates as backoff * attempt

# Exact-pin settle deadlines (#1892). Lemonade's /load and /unload are
# ASYNCHRONOUS (observed on 10.7): /load on an already-loaded model can no-op
# with status success, and /health transiently drops the entry mid-reload. A
# pinned reload therefore polls /health until each phase settles.
PIN_UNLOAD_SETTLE_DEADLINE_S = 120.0
PIN_LOAD_SETTLE_DEADLINE_S = 300.0  # big GGUF loads are slow
PIN_SETTLE_POLL_INTERVAL_S = 2.0


# =========================================================================
# Model Types and Agent Profiles
# =========================================================================


class ModelType(Enum):
    """Types of models supported by Lemonade"""

    LLM = "llm"  # Large Language Model for chat/reasoning
    EMBEDDING = "embed"  # Embedding model for RAG
    VLM = "vlm"  # Vision-Language Model for image understanding
    ASR = "asr"  # Automatic Speech Recognition
    TTS = "tts"  # Text-to-Speech


@dataclass
class ModelRequirement:
    """Defines a model requirement for an agent"""

    model_type: ModelType
    model_id: str
    display_name: str
    required: bool = True
    min_ctx_size: int = 4096  # Minimum context size needed
    tool_calling: bool = (
        True  # True for GGUF models via Lemonade --jinja (Tier 0 empirical)
    )
    # For custom (``user.``-namespaced) models that must be registered on first
    # pull: the HuggingFace checkpoint and recipe. Built-in models leave these
    # None and are pulled by name only (passing recipe 400s on built-ins, #1655).
    checkpoint: Optional[str] = None
    recipe: Optional[str] = None
    # Marks an embedding model — sets the ``embedding`` flag on /v1/pull so
    # Lemonade applies the ``embeddings`` label explicitly (avoids the #1745
    # auto-label-from-name bug).
    embedding: bool = False
    # Custom multimodal / reasoning registration: the vision projector file in
    # the checkpoint's repo, and the labels Lemonade cannot infer for a user model.
    mmproj: Optional[str] = None
    vision: bool = False
    reasoning: bool = False
    # Download size in GB, vision projector included, for the fit check and
    # memory sizing (gaia.llm.model_fit).
    size_gb: Optional[float] = None
    # RAM the loaded model holds, where it is less than the download (part of
    # the model is read from disk). Unset: ``size_gb``.
    ram_gb: Optional[float] = None
    # The model's native context. With ``kv_bytes_per_token`` and ``size_gb``
    # it makes the window grow from ``min_ctx_size`` toward this as memory
    # allows (``context_for_capacity``). None keeps the window at the floor.
    max_ctx_size: Optional[int] = None
    # KV cache bytes per token of context, at llama.cpp's f16 cache. The fit
    # check charges it at the window the model loads with.
    kv_bytes_per_token: int = 0
    # Sent as ``chat_template_kwargs.enable_thinking`` on every request, so the
    # mode is GAIA's choice rather than the chat template's default. None sends
    # nothing, for models whose template has no such switch.
    thinking: Optional[bool] = None
    # With thinking off, still think on a turn's first reply, where the model
    # decides which call the request needs.
    think_first_reply: bool = False
    # How the model is asked for a chat's title and icon: a key of
    # ``gaia.ui.chat_icons.TITLE_STYLES``.
    title_style: str = "title_then_icon"
    # Sent as ``chat_template_kwargs.reasoning_effort`` (``low``/``medium``/
    # ``high``) for templates that grade reasoning instead of switching it.
    reasoning_effort: Optional[str] = None
    # Levels the user may choose in Settings (``gaia.llm.thinking_choice``),
    # sent as the request's top-level ``reasoning_effort``. Only levels the
    # model was tested at; empty offers no choice.
    thinking_levels: Tuple[str, ...] = ()
    # ``chat_template_kwargs`` for the least reasoning the template allows, for
    # a model that cannot switch reasoning off and grades it under another name.
    least_reasoning: Optional[Dict[str, str]] = None
    # Which agent features the model gets (``gaia.agents.base.model_features``).
    # A capability of the model, not the device: Gemma gets "compact" on the
    # GPU and the NPU alike.
    feature_tier: str = "full"

    @property
    def engine_extra_gb(self) -> float:
        """Memory the engine holds beyond the weights and window (Loom's runtime)."""
        from gaia.llm.model_fit import runtime_extra_gb

        return runtime_extra_gb(self.recipe, self.size_gb or 0.0)

    @property
    def loaded_gb(self) -> Optional[float]:
        """Memory the weights hold once loaded, for the free-memory checks."""
        return self.ram_gb or self.size_gb

    @property
    def scales_with_memory(self) -> bool:
        """The window is sized to this machine's memory, not fixed."""
        return bool(
            self.max_ctx_size
            and self.max_ctx_size > self.min_ctx_size
            and self.kv_bytes_per_token > 0
            and self.size_gb
        )

    def pull_kwargs(self) -> Dict[str, Any]:
        """Registration fields for ``ensure_model_downloaded`` on a ``user.`` model.

        Built-ins get none: passing ``recipe`` for one 400s (#1655).
        """
        if not self.model_id.startswith("user."):
            return {}
        return {
            "checkpoint": self.checkpoint,
            "recipe": self.recipe,
            "embedding": self.embedding or None,
            "mmproj": self.mmproj,
            "vision": self.vision or None,
            "reasoning": self.reasoning or None,
        }


@dataclass
class AgentProfile:
    """Defines the requirements for an agent"""

    name: str
    display_name: str
    models: list = field(default_factory=list)
    min_ctx_size: int = 4096
    description: str = ""


#: How long a window read from the user's server is trusted before re-reading.
_USERS_WINDOW_TTL_S = 5.0


@dataclass
class LemonadeStatus:
    """Status of Lemonade Server"""

    running: bool = False
    url: str = field(default_factory=resolve_lemonade_base_url)
    version: Optional[str] = None
    context_size: int = 0
    loaded_models: list = field(default_factory=list)
    health_data: dict = field(default_factory=dict)
    error: Optional[str] = None
    #: Accepted the connection but did not answer the probe: up and busy (or
    #: stuck), so neither ready nor down. ``running`` stays False.
    busy: bool = False


# Define available models
MODELS = {
    # --- Built-in speech model used by the talk profile ---
    "kokoro-v1": ModelRequirement(
        model_type=ModelType.TTS,
        model_id="kokoro-v1",
        display_name="Kokoro TTS",
    ),
    # --- Primary model: Gemma 4 E4B (default for all roles) ---
    # Floor 64K: doc-Q&A (RAG results + history + tool result + system prompt)
    # routinely crosses 32K (#1030). It grows toward its native 128K as memory
    # allows; with too little free memory the window shrinks
    # (``fit_ctx_to_free_memory``); ``GAIA_CTX_SIZE`` pins it.
    "gemma-4-e4b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="Gemma-4-E4B-it-GGUF",
        display_name="Gemma 4 E4B (Multimodal)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        # Q4_K_M weights (4.98 GB) plus the F16 vision projector (0.99 GB).
        size_gb=5.97,
        # 24 of 42 layers keep their own KV (the last 18 reuse it); 4 of those
        # are full attention: 2 KV heads x 512 dims x K+V x f16 = 16 KiB/token,
        # 1.1 GB at 64K, 2.1 GB at 128K. The sliding-window layers hold 512
        # tokens each.
        max_ctx_size=131072,
        kv_bytes_per_token=16384,
        feature_tier="compact",
    ),
    # --- Qwen3.5 4B and 2B: the defaults below Gemma ---
    # Lemonade built-ins on llama.cpp (UD-Q4_K_XL + F16 vision projector), so
    # pulled by name. Three of every four layers are Gated DeltaNet, whose state
    # does not grow; the rest carry 256-dim K and V heads in f16. Thinking is
    # off: on GAIA's agent benchmark both looped in their reasoning with it on.
    "qwen3.5-4b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=SMALL_DEFAULT_MODEL_NAME,
        display_name="Qwen3.5 4B (Multimodal)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        thinking=False,
        title_style="labelled_lines",
        # Weights 2.91 + vision projector 0.67 GB: the size Lemonade lists.
        size_gb=3.58,
        # 8 of 32 layers: 4 KV heads x 256 dims x K+V x f16 = 32 KiB/token,
        # 2.1 GB at 64K, 8.6 GB at its native 256K.
        max_ctx_size=262144,
        kv_bytes_per_token=32768,
        feature_tier="compact",
    ),
    "qwen3.5-2b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=TINY_DEFAULT_MODEL_NAME,
        display_name="Qwen3.5 2B (Multimodal)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        thinking=False,
        # Saves memories on 74% of asks thinking, 10% not (small_models_2026-11.md).
        think_first_reply=True,
        # Asked for an icon too, it named none in 50 and cut titles to a word.
        title_style="title_only",
        # Weights 1.34 + vision projector 0.67 GB: the size Lemonade lists.
        size_gb=2.01,
        # 6 of 24 layers: 2 KV heads x 256 dims x K+V x f16 = 12 KiB/token,
        # 0.8 GB at 64K, 3.2 GB at its native 256K.
        max_ctx_size=262144,
        kv_bytes_per_token=12288,
        feature_tier="compact",
    ),
    # --- Text-only twins: the weights above, no vision projector ---
    "qwen3.5-4b-text": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=SMALL_TEXT_MODEL_NAME,
        display_name="Qwen3.5 4B (text only)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        thinking=False,
        title_style="labelled_lines",
        checkpoint="unsloth/Qwen3.5-4B-GGUF:Qwen3.5-4B-UD-Q4_K_XL.gguf",
        recipe="llamacpp",
        size_gb=2.91,
        max_ctx_size=262144,
        kv_bytes_per_token=32768,
        feature_tier="compact",
    ),
    "qwen3.5-2b-text": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=TINY_TEXT_MODEL_NAME,
        display_name="Qwen3.5 2B (text only)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        thinking=False,
        # Saves memories on 74% of asks thinking, 10% not (small_models_2026-11.md).
        think_first_reply=True,
        # Asked for an icon too, it named none in 50 and cut titles to a word.
        title_style="title_only",
        checkpoint="unsloth/Qwen3.5-2B-GGUF:Qwen3.5-2B-UD-Q4_K_XL.gguf",
        recipe="llamacpp",
        size_gb=1.34,
        max_ctx_size=262144,
        kv_bytes_per_token=12288,
        feature_tier="compact",
    ),
    # --- Qwen3.8-Flash-Next: opt-in on a 128 GB Strix Halo, never a default ---
    # 125B MoE (6B active) + 51B n-gram embedding; needs llama.cpp's qwen4exp
    # (llama.cpp #27742, in b10825), first bundled in Lemonade v2026.39.1.
    # UD-IQ3_XXS (82 GB, three shards in one repo folder) is the largest quant
    # whose ~90 GB need fits a 96 GB GPU carve-out, so the OS keeps all of its
    # own RAM. Its MTP head is not in llama.cpp yet. Not in
    # DEFAULT_MODEL_LADDER — choose it with `gaia config set default_model`.
    "qwen3.8-flash": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=FLASH_OPTION_MODEL_NAME,
        display_name="Qwen3.8 Flash Next (Multimodal)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        checkpoint="unsloth/Qwen3.8-Flash-Next-GGUF:UD-IQ3_XXS",
        recipe="llamacpp",
        mmproj="mmproj-F16.gguf",
        vision=True,
        reasoning=True,
        thinking=True,
        # Three model shards plus the 0.9 GB vision projector, as Lemonade counts it.
        size_gb=82.86,
        # 12 of 48 layers are Sparse Attention; the rest are Gated DeltaNet, whose
        # state does not grow: 2 KV heads x 256 dims x K+V x f16 = 24 KiB/token,
        # 1.6 GB at 64K, 6.4 GB at its native 256K.
        max_ctx_size=262144,
        kv_bytes_per_token=24576,
    ),
    # --- Qwen4 35B A3B: the default on a 64 GB+ Strix Halo ---
    # 35B MoE (3B active), a Lemonade built-in on llama.cpp's qwen4exp
    # (UD-Q4_K_XL in two shards + F16 vision projector), so it is pulled by
    # name. Its built-in MTP head is not used: speculative decoding is
    # unmeasured on Lemonade's Vulkan build.
    "qwen4-35b-a3b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=LARGE_DEFAULT_MODEL_NAME,
        display_name="Qwen4 35B A3B (Multimodal)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        # Sends enable_thinking only, never reasoning_effort: its template
        # raises on "medium" and on an effort that contradicts the switch.
        # On is the template's "high"; off is its "off".
        thinking=True,
        # As the request's own reasoning_effort it takes these and refuses "medium".
        thinking_levels=("low", "high", "xhigh"),
        # As Lemonade lists it: 24.72 + 11.52 GB of shards + 0.9 GB projector.
        size_gb=37.1,
        # Its native 1M window, taken where memory holds the cache (26.8 GB at 1M).
        max_ctx_size=1048576,
        # 10 of its 40 layers are sparse attention; the 30 Gated DeltaNet layers
        # keep a fixed-size state. Per token, llama.cpp caches on each sparse
        # layer 2 KV heads x 256 dims x K+V x f16 (2 KiB) plus one 128-dim
        # indexer key stored raw and pooled at f16 (0.5 KiB): 25 KiB/token,
        # 1.7 GB at 64K, 6.7 GB at 256K.
        kv_bytes_per_token=25600,
    ),
    # --- Qwen4 35B A3B on Loom: experimental, offered where Loom runs and it fits ---
    # The same model as above, compiled for Loom and pulled by name. Its bundle
    # fixes the window (1M) and Loom sizes its own cache: Lemonade ignores the
    # ctx_size GAIA sends, and the fit check charges Loom's runtime instead
    # (model_fit.runtime_extra_gb).
    "qwen4-35b-a3b-loom": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=LOOM_DEFAULT_MODEL_NAME,
        display_name="Qwen4 35B A3B on Loom (Multimodal)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        thinking=True,
        thinking_levels=("low", "high", "xhigh"),
        recipe="loom",
        # As Lemonade lists it.
        size_gb=38.2,
    ),
    # --- Qwen3.6 35B A3B: the retired large default, never picked now ---
    # 35B MoE (3B active), a Lemonade built-in on llama.cpp (UD-Q4_K_XL +
    # vision projector), so it is pulled by name. The "-MTP" variant is left
    # out until its speculative decoding is measured on Lemonade's Vulkan build.
    "qwen3.6-35b-a3b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=RETIRED_LARGE_DEFAULT_MODEL_NAME,
        display_name="Qwen3.6 35B A3B (Multimodal)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        thinking=True,
        size_gb=23.3,
        # Native window. 30 of its 40 layers are Gated DeltaNet, whose state does
        # not grow; the other 10 carry 2 KV heads x 256 dims x K+V x f16 =
        # 20 KiB/token: 1.3 GB at 64K, 2.7 GB at 128K, 5.4 GB at 256K.
        max_ctx_size=262144,
        kv_bytes_per_token=20480,
    ),
    # --- Muse Glimmer 30B: opt-in, never a default ---
    # Dense 30B with a vision encoder, a Lemonade built-in on llama.cpp
    # (UD-Q4_K_XL + BF16 vision projector + DFlash draft), so it is
    # pulled by name. Its template sets reasoning from ``reasoning_strength``
    # (default "high"), not ``reasoning_effort``, so turns run at the default.
    # It cannot be switched off: "low" reasons less than the default, not zero.
    "muse-glimmer-30b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=MUSE_GLIMMER_MODEL_NAME,
        display_name="Muse Glimmer 30B (Multimodal)",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        # Weights 15.88 + vision projector 3.85 + DFlash draft 1.63 GB: the
        # 19.9 GiB Lemonade lists.
        size_gb=21.36,
        # Native window. 13 of its 52 layers are global attention; the rest
        # slide over 2048 tokens: 2 KV heads x 128 dims x K+V x f16 =
        # 13 KiB/token, 0.9 GB at 64K, 1.7 GB at 128K.
        max_ctx_size=131072,
        kv_bytes_per_token=13312,
        least_reasoning={"reasoning_strength": "low"},
    ),
    # --- gpt-oss: Lemonade built-ins on llama.cpp, pulled by name ---
    # Alternate layers attend over a 128-token sliding window, so only the
    # full-attention half grows with context: 8 KV heads x 64 dims x K+V x f16
    # = 2 KiB per full layer per token. 20B: 12 of 24 layers, 24 KiB/token,
    # 1.6 GB at 64K, 3.2 GB at its native 128K.
    # Registered by file, not as Lemonade's built-in gpt-oss-20b-mxfp4-GGUF:
    # that entry names the whole repo, and Lemonade (v2026.40.0) launches the
    # repo's EAGLE3 draft head as the model, which fails to start.
    "gpt-oss-20b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=GPT_OSS_20B_MODEL_NAME,
        display_name="gpt-oss 20B",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        checkpoint="ggml-org/gpt-oss-20b-GGUF:gpt-oss-20b-MXFP4.gguf",
        recipe="llamacpp",
        reasoning=True,
        reasoning_effort=GPT_OSS_REASONING_EFFORT,
        size_gb=12.1,
        max_ctx_size=131072,
        kv_bytes_per_token=24576,
    ),
    "gpt-oss-20b-q4": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="gpt-oss-20b-GGUF",
        display_name="gpt-oss 20B Q4_K_M",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        reasoning_effort=GPT_OSS_REASONING_EFFORT,
        size_gb=11.6,
        max_ctx_size=131072,
        kv_bytes_per_token=24576,
    ),
    # 120B: 18 of 36 layers, 36 KiB/token, 2.4 GB at 64K, 4.8 GB at 128K.
    "gpt-oss-120b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="gpt-oss-120b-mxfp-GGUF",
        display_name="gpt-oss 120B",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        reasoning_effort=GPT_OSS_REASONING_EFFORT,
        size_gb=63.4,
        max_ctx_size=131072,
        kv_bytes_per_token=36864,
    ),
    "gpt-oss-120b-q4": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="gpt-oss-120b-GGUF",
        display_name="gpt-oss 120B Q4_K_M",
        min_ctx_size=GPU_CTX_SIZE,
        tool_calling=True,
        reasoning_effort=GPT_OSS_REASONING_EFFORT,
        size_gb=62.8,
        max_ctx_size=131072,
        kv_bytes_per_token=36864,
    ),
    # --- Gemma 4 E2B: the small on-device NPU model ---
    # Issue #1282. This is the NPU-native FastFlowLM build (checkpoint
    # ``gemma4-it:e2b``), NOT the llama.cpp GGUF variant — only the FLM build
    # runs on the Strix Halo NPU. Validated on hardware: device=npu,
    # recipe=flm, served at :13305. ctx_size defaults to 32768 to match
    # GPU/CPU (issue #1745) — the prior 4096 pin caused a config/runtime
    # mismatch where ``gaia init --profile npu`` reported 4096 but the load
    # path requested 32768. The triage classifier clips email bodies to 4000
    # chars, so a single email + the triage system prompt fit either window.
    # The E2B *FLM* accuracy baseline is a follow-up:
    # baseline_accuracy_e2b.json was recorded on the GGUF build, a different
    # variant.
    # Native tool calls work on FLM v1.0.7, streamed or not. Without them the
    # flagship's JSON-in-text fallback came back as a bare "```json" (#6008).
    "gemma-4-e2b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="gemma4-it-e2b-FLM",
        display_name="Gemma 4 E2B (NPU/FLM)",
        min_ctx_size=NPU_CTX_SIZE,
        # No size_gb: the email agent runs it, and a size adds memory refusals.
        max_ctx_size=131072,
        tool_calling=True,
        feature_tier="compact",
    ),
    # --- NPU twin of the GPU default (FastFlowLM build, a Lemonade built-in) ---
    # Native tool calls work (FLM v1.0.7), as for E2B above.
    "gemma-4-e4b-npu": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=NPU_DEFAULT_MODEL_NAME,
        display_name="Gemma 4 E4B NPU",
        # The flagship's prompt and tools alone run ~20K tokens. Lemonade reports
        # 128K native; 22 KiB/token measured on FLM v1.0.7 (Strix Halo).
        min_ctx_size=GPU_CTX_SIZE,
        max_ctx_size=131072,
        kv_bytes_per_token=22528,
        tool_calling=True,
        vision=True,
        size_gb=9.1,
        feature_tier="compact",
    ),
    # --- Qwen4 35B A3B on the NPU (FastFlowLM build, a Lemonade built-in) ---
    # 45 GB on disk: FastFlowLM loads about 25 GB and reads a 22 GB token table
    # from disk. Offering it by the 45 keeps it to the 64 GB PCs FastFlowLM asks for.
    "qwen4-35b-a3b-npu": ModelRequirement(
        model_type=ModelType.LLM,
        model_id=NPU_LARGE_MODEL_NAME,
        display_name="Qwen4 35B A3B NPU",
        min_ctx_size=GPU_CTX_SIZE,
        max_ctx_size=131072,
        kv_bytes_per_token=25600,
        tool_calling=True,
        vision=True,
        reasoning=True,
        thinking=True,
        size_gb=45.0,
        ram_gb=25.0,
    ),
    # --- Legacy Qwen models: kept so existing pinned sessions/configs don't break ---
    "qwen3.5-35b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="Qwen3.5-35B-A3B-GGUF",
        display_name="Qwen3.5 35B",
        min_ctx_size=32768,
        tool_calling=True,
    ),
    "qwen3-coder-30b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="Qwen3.5-35B-A3B-GGUF",
        display_name="Qwen3.5 35B",
        min_ctx_size=32768,
        tool_calling=True,
    ),
    "qwen3-0.6b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="Qwen3-0.6B-GGUF",
        display_name="Qwen3 0.6B (Fast)",
        min_ctx_size=4096,
        tool_calling=True,
    ),
    "qwen3-vl-4b": ModelRequirement(
        model_type=ModelType.VLM,
        model_id="Qwen3-VL-4B-Instruct-GGUF",
        display_name="Qwen3 VL 4B",
        min_ctx_size=8192,
        tool_calling=True,
    ),
    "qwen3-8b": ModelRequirement(
        model_type=ModelType.LLM,
        model_id="Qwen3-8B-GGUF",
        display_name="Qwen3 8B",
        min_ctx_size=16384,
        tool_calling=True,
    ),
    # Embedding Models
    # EmbeddingGemma 300M (768-dim). Custom user-model: registered on first pull
    # from the HF checkpoint with the ``embedding`` label.
    "embeddinggemma": ModelRequirement(
        model_type=ModelType.EMBEDDING,
        model_id=DEFAULT_EMBEDDING_MODEL,
        display_name="EmbeddingGemma 300M",
        min_ctx_size=2048,
        tool_calling=False,
        checkpoint=DEFAULT_EMBEDDING_CHECKPOINT,
        recipe="llamacpp",
        embedding=True,
        # Q8_0 weights; held in memory beside the chat model (CO_RESIDENT_MODELS).
        size_gb=0.33,
    ),
    # --- NPU-native FLM embedder (#1744) ---
    # EmbeddingGemma 300M built for FastFlowLM. No profile uses it: its search
    # ranked at chance on FLM 1.0.7 (GaiaConfig.TESTED_EMBEDDING_DEVICES).
    # Built-in Lemonade *-FLM model: pull by name only (no recipe — #1655).
    "embed-gemma-flm": ModelRequirement(
        model_type=ModelType.EMBEDDING,
        model_id="embed-gemma-300m-FLM",
        display_name="EmbeddingGemma 300M (NPU/FLM)",
        min_ctx_size=2048,
        tool_calling=False,
    ),
}


def find_model_requirement(model_id: Optional[str]) -> Optional[ModelRequirement]:
    """The MODELS entry for ``model_id``, tolerating the ``user.`` namespace.

    A model the user added from a Hugging Face link resolves too.
    """
    for mr in MODELS.values():
        if _model_ids_match(mr.model_id, model_id):
            return mr
    from gaia.llm.custom_models import find_custom_model, requirement_for

    entry = find_custom_model(model_id)
    return requirement_for(entry) if entry is not None else None


def model_load_id(model_name: str) -> str:
    """The id /load uses, including the user. prefix a registered model needs."""
    requirement = find_model_requirement(model_name)
    if requirement and requirement.pull_kwargs():
        return requirement.model_id
    return model_name


def listed_download_gb(model_id: Optional[str], listed_size: Any) -> Any:
    """*listed_size* (Lemonade's catalog ``size``), or GAIA's own figure for a model
    whose download is larger than what it loads, since Lemonade lists the smaller.

    For the bytes a pull fetches. The pickers show ``model_choice.download_size_gb``,
    GAIA's figure for every model it lists, which agrees with this for such a model.
    """
    mr = find_model_requirement(model_id)
    if mr is not None and mr.ram_gb and mr.size_gb:
        return mr.size_gb
    return listed_size


def _pull_registration(
    model_name: str, given: Dict[str, Any]
) -> Tuple[str, Dict[str, Any]]:
    """The name and registration fields a pull of *model_name* sends.

    A ``user.`` model Lemonade has not seen needs its registration on the first
    pull, under its ``user.`` name even when asked for without it. *given* is
    what the caller passed: a checkpoint there means the caller registers the
    model itself, and any other field it set wins over the model's own.
    """
    if given.get("checkpoint"):
        return model_name, given
    mr = find_model_requirement(model_name)
    registration = mr.pull_kwargs() if mr else {}
    if not registration:
        return model_name, given
    filled = dict(registration)
    filled.update({k: v for k, v in given.items() if v not in (None, "")})
    return mr.model_id, filled


# Sampling for a local model with no published profile below: low temperature
# plus penalties stop small models looping on tables and paragraphs.
# repeat_penalty / repeat_last_n are llama.cpp-native.
LOCAL_SAMPLING_DEFAULTS: Dict[str, Any] = {
    "temperature": 0.1,
    "frequency_penalty": 0.3,
    "presence_penalty": 0.1,
    "repeat_penalty": 1.1,
    "repeat_last_n": 256,
}


@dataclass(frozen=True)
class CardSampling:
    """Sampling a model's card publishes, per thinking mode.

    A mode the model lacks is ``None``. The profile is picked from the request's
    own ``enable_thinking`` switch, so sampling always matches the mode that runs.
    """

    thinks_by_default: bool
    thinking: Optional[Dict[str, Any]] = None
    non_thinking: Optional[Dict[str, Any]] = None

    def for_mode(self, enable_thinking: Optional[bool]) -> Dict[str, Any]:
        thinking = (
            self.thinks_by_default if enable_thinking is None else enable_thinking
        )
        chosen = self.thinking if thinking else self.non_thinking
        # A single-mode model's template ignores the switch, so it keeps its mode.
        return dict(chosen or self.thinking or self.non_thinking)


# https://huggingface.co/Qwen/Qwen3.6-35B-A3B thinks unless the request sends
# chat_template_kwargs {"enable_thinking": false}. Thinking uses the card's
# "coding / precise" profile: GAIA's work is tool calls and file edits.
# repetition_penalty is llama.cpp's repeat_penalty.
_QWEN3_6_35B_A3B = CardSampling(
    thinks_by_default=True,
    thinking={
        "temperature": 0.6,
        "top_p": 0.95,
        "top_k": 20,
        "min_p": 0.0,
        "presence_penalty": 0.0,
        "repeat_penalty": 1.0,
    },
    non_thinking={
        "temperature": 0.7,
        "top_p": 0.8,
        "top_k": 20,
        "min_p": 0.0,
        "presence_penalty": 1.5,
        "repeat_penalty": 1.0,
    },
)

# https://huggingface.co/Qwen/Qwen4-35B-A3B "Best Practices". Thinking is on
# unless the request sends chat_template_kwargs {"enable_thinking": false},
# which its template reads as reasoning_effort "off".
_QWEN4_35B_A3B = CardSampling(
    thinks_by_default=True,
    thinking={
        "temperature": 1.0,
        "top_p": 0.95,
        "top_k": 20,
        "min_p": 0.0,
        "presence_penalty": 0.0,
        "repeat_penalty": 1.0,
    },
    non_thinking={
        "temperature": 0.7,
        "top_p": 0.8,
        "top_k": 20,
        "min_p": 0.0,
        "presence_penalty": 1.5,
        "repeat_penalty": 1.0,
    },
)

# A model's own published sampling, keyed by Lemonade model id. A profile here
# REPLACES ``LOCAL_SAMPLING_DEFAULTS``: penalties the card does not name are not
# sent. Kept apart from ``MODELS`` because an entry there also pins ctx size.
# Every value must trace to the model's card. ``min_p`` is always sent because
# llama.cpp's own default is not 0.
MODEL_SAMPLING_PROFILES: Dict[str, CardSampling] = {
    # https://huggingface.co/Qwen/Qwen3-30B-A3B-Instruct-2507 "Best Practices":
    # Temperature=0.7, TopP=0.8, TopK=20, MinP=0; presence_penalty 0-2 against
    # endless repetition, higher values costing quality. 1.0 is what Unsloth's
    # guide runs this GGUF with; mid-range, since edits copy text verbatim.
    "Qwen3-30B-A3B-Instruct-2507-GGUF": CardSampling(
        thinks_by_default=False,
        non_thinking={
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.0,
        },
    ),
    # https://github.com/openai/gpt-oss "Recommended Sampling Parameters":
    # temperature=1.0, top_p=1.0. It always reasons; effort is graded instead.
    **{
        model_id: CardSampling(
            thinks_by_default=True,
            thinking={"temperature": 1.0, "top_p": 1.0, "min_p": 0.0},
        )
        for model_id in (
            GPT_OSS_20B_MODEL_NAME,
            "gpt-oss-20b-GGUF",
            "gpt-oss-120b-mxfp-GGUF",
            "gpt-oss-120b-GGUF",
        )
    },
    # https://huggingface.co/Qwen/Qwen3.5-4B "Best Practices": the 4B thinks by
    # default, the 2B does not; GAIA runs both with thinking off. Non-thinking
    # uses the 4B card's general profile, which is the 2B card's VL-task one:
    # the 2B's text profile adds presence_penalty 2.0, too strong for edits
    # that copy text verbatim.
    SMALL_DEFAULT_MODEL_NAME: CardSampling(
        thinks_by_default=True,
        thinking={
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.5,
            "repeat_penalty": 1.0,
        },
        non_thinking={
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.5,
            "repeat_penalty": 1.0,
        },
    ),
    TINY_DEFAULT_MODEL_NAME: CardSampling(
        thinks_by_default=False,
        thinking={
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.5,
            "repeat_penalty": 1.0,
        },
        non_thinking={
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.5,
            "repeat_penalty": 1.0,
        },
    ),
    LARGE_DEFAULT_MODEL_NAME: _QWEN4_35B_A3B,
    LOOM_DEFAULT_MODEL_NAME: _QWEN4_35B_A3B,
    # The MTP build is the same weights plus a speculative-decoding head.
    "Qwen3.6-35B-A3B-GGUF": _QWEN3_6_35B_A3B,
    "Qwen3.6-35B-A3B-MTP-GGUF": _QWEN3_6_35B_A3B,
    # https://huggingface.co/Qwen/Qwen3.8-Flash-Next thinks unless the request
    # sends chat_template_kwargs {"enable_thinking": false}; the card gives no
    # repetition penalty for either mode.
    FLASH_OPTION_MODEL_NAME: CardSampling(
        thinks_by_default=True,
        thinking={
            "temperature": 1.0,
            "top_p": 0.95,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 0.0,
        },
        non_thinking={
            "temperature": 0.7,
            "top_p": 0.8,
            "top_k": 20,
            "min_p": 0.0,
            "presence_penalty": 1.5,
        },
    ),
    # https://huggingface.co/meta-models/Muse-Glimmer-30B generation_config.json:
    # temperature 1.0, top_p 0.95, top_k 64. It always reasons.
    MUSE_GLIMMER_MODEL_NAME: CardSampling(
        thinks_by_default=True,
        thinking={"temperature": 1.0, "top_p": 0.95, "top_k": 64, "min_p": 0.0},
    ),
}


def local_sampling_defaults(
    model_id: Optional[str], enable_thinking: Optional[bool] = None
) -> Dict[str, Any]:
    """Default sampling for a local *model_id*: its card's, else GAIA's generic.

    *enable_thinking* is the request's ``chat_template_kwargs`` switch; ``None``
    means the model runs in its default mode.
    """
    # A text-only twin samples as the model it shares weights with.
    model_id = vision_original(model_id) or model_id
    for registered, card in MODEL_SAMPLING_PROFILES.items():
        if _model_ids_match(registered, model_id):
            return card.for_mode(enable_thinking)
    return dict(LOCAL_SAMPLING_DEFAULTS)


def requested_thinking(
    model_id: Optional[str], chat_template_kwargs: Optional[Dict[str, Any]] = None
) -> Optional[bool]:
    """The thinking mode a request to a local *model_id* runs in.

    The caller's ``enable_thinking`` when it set one; else, for a model with that
    switch, the caller's ``reasoning_effort`` ("off" or "none" is off, other levels on);
    else GAIA's choice for the model (``ModelRequirement.thinking``); else None:
    the template's default. Sampling and the request both read this, so they
    cannot disagree.
    """
    explicit = (chat_template_kwargs or {}).get("enable_thinking")
    if isinstance(explicit, bool):
        return explicit
    mr = find_model_requirement(model_id)
    if mr is None or mr.thinking is None:
        return None
    effort = (chat_template_kwargs or {}).get("reasoning_effort")
    if isinstance(effort, str) and effort.strip():
        # Qwen4's template raises when the switch contradicts the effort.
        return effort.strip().lower() not in ("off", "none")
    return mr.thinking


#: Cloud models known to accept ``chat_template_kwargs.enable_thinking``: a part
#: of the model id, and the providers it was tried on. Others can answer HTTP 400.
_THINKING_SWITCH_MODELS = {
    "deepseek": frozenset({"fireworks", "amd"}),
    "hy4-flash": frozenset({"fireworks"}),
}


def no_thinking_kwargs(model_id: Optional[str]) -> Dict[str, Any]:
    """Request fields that turn thinking off for a short, structured side call.

    A thinking model bills its reasoning against ``max_tokens``, so a side call
    that wants a few hundred tokens of JSON instead reasons until the cap and
    returns nothing. Empty for local models whose template has no thinking switch
    (``requested_thinking`` is None). A cloud model gets ``reasoning_effort=None``
    so no configured effort is added and it runs in its provider's own mode;
    the models in ``_THINKING_SWITCH_MODELS`` also get the thinking switch off,
    since they reason hard by default (DeepSeek spent 7,274 of 8,192 tokens on
    one reply). Other models and providers may reject the unknown
    ``chat_template_kwargs`` field (HTTP 400), so they never get it.
    """
    if not isinstance(model_id, str):
        return {}
    provider = cloud_model_provider(model_id)
    if provider:
        if any(
            name in model_id.lower() and provider in providers
            for name, providers in _THINKING_SWITCH_MODELS.items()
        ):
            return {
                "chat_template_kwargs": {"enable_thinking": False},
                "reasoning_effort": None,
            }
        return {"reasoning_effort": None}
    mr = find_model_requirement(model_id)
    if mr is not None and mr.reasoning_effort:
        # Reasoning cannot be switched off here; "low" is the least there is.
        return {"chat_template_kwargs": {"reasoning_effort": "low"}}
    if mr is not None and mr.least_reasoning:
        return {"chat_template_kwargs": dict(mr.least_reasoning)}
    if requested_thinking(model_id) is None:
        return {}
    return {"chat_template_kwargs": {"enable_thinking": False}}


def reasoning_headroom(model_id: Optional[str]) -> int:
    """Tokens a short side call adds to ``max_tokens`` for a local model that
    reasons even at its least, so the reasoning does not eat the answer.

    gpt-oss at "low" reasons only briefly; Muse Glimmer at "low" still reasons
    at length. 0 for every other model.
    """
    mr = find_model_requirement(model_id) if isinstance(model_id, str) else None
    if mr is None or cloud_model_provider(model_id):
        return 0
    if mr.least_reasoning:
        return 360
    return 72 if mr.reasoning_effort else 0


def requested_reasoning_effort(
    model_id: Optional[str], chat_template_kwargs: Optional[Dict[str, Any]] = None
) -> Optional[str]:
    """The ``reasoning_effort`` a request to a local *model_id* sends, or None.

    The caller's value when it set one, else ``GAIA_REASONING_EFFORT``, else
    the model's registered effort. None for models that do not grade reasoning.
    """
    mr = find_model_requirement(model_id)
    if mr is None or not mr.reasoning_effort:
        return None
    explicit = (chat_template_kwargs or {}).get("reasoning_effort")
    if explicit is not None:
        effort = explicit.strip().lower() if isinstance(explicit, str) else explicit
    else:
        effort = os.environ.get("GAIA_REASONING_EFFORT", "").strip().lower() or (
            mr.reasoning_effort
        )
    if effort not in REASONING_EFFORTS:
        raise LemonadeClientError(
            f"reasoning_effort {effort!r} is not one of {', '.join(REASONING_EFFORTS)}; "
            "fix GAIA_REASONING_EFFORT or the request's chat_template_kwargs."
        )
    return effort


# A gpt-oss control token (``<|channel|>``, ``<|message|>``, ``<|call|>`` ...).
_HARMONY_TOKEN_RE = re.compile(r"<\|(?=[A-Za-z0-9_]{1,40}\|>)")


def uses_harmony_format(model_id: Optional[str]) -> bool:
    """Whether *model_id* is a gpt-oss model, which reads text in its channel format."""
    return "gpt-oss" in (model_id or "").lower()


def defang_harmony_tokens(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """*messages* with every gpt-oss control token in their text broken up.

    A tool result holding ``<|channel|>final<|message|>`` (a file, a web page)
    is read as real channel markup: the reply comes back empty, or llama.cpp
    500s on output it cannot parse. ``< |`` reads the same and is plain text.
    """

    def defang(text: Any) -> Any:
        return _HARMONY_TOKEN_RE.sub("< |", text) if isinstance(text, str) else text

    out = []
    for message in messages:
        if not isinstance(message, dict):
            out.append(message)
            continue
        fixed = dict(message)
        for key in ("content", "reasoning_content"):
            if key not in fixed:
                continue
            content = fixed[key]
            if isinstance(content, list):
                fixed[key] = [
                    (
                        {**part, "text": defang(part.get("text"))}
                        if isinstance(part, dict) and "text" in part
                        else part
                    )
                    for part in content
                ]
            else:
                fixed[key] = defang(content)
        # A file the model wrote comes back in its own call's arguments.
        if isinstance(fixed.get("tool_calls"), list):
            fixed["tool_calls"] = [
                (
                    {
                        **call,
                        "function": {
                            **call["function"],
                            "arguments": defang(call["function"].get("arguments")),
                        },
                    }
                    if isinstance(call, dict) and isinstance(call.get("function"), dict)
                    else call
                )
                for call in fixed["tool_calls"]
            ]
        out.append(fixed)
    return out


_TRAILING_ASSISTANT_CONTINUATION = (
    "Continue from the preceding assistant context and provide the next response."
)


def normalize_trailing_assistant_messages(
    messages: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Normalize an invalid assistant-only request suffix.

    Recovery paths can append a synthetic assistant message immediately after
    the model's assistant reply. llama-server rejects two or more assistant
    messages at the end of a request, and thinking models also reject an
    assistant prefill. Coalesce only that invalid suffix; the request boundary
    adds a continuation user turn after the coalesced history. User/tool order
    before the suffix is untouched and the input is never mutated.
    """
    trailing_start = len(messages)
    while trailing_start and messages[trailing_start - 1].get("role") == "assistant":
        trailing_start -= 1
    if len(messages) - trailing_start < 2:
        return messages

    merged: Dict[str, Any] = dict(messages[trailing_start])
    text_parts: List[Any] = []
    reasoning_parts: List[str] = []
    tool_calls: List[Any] = []
    saw_content = False
    saw_reasoning = False
    saw_tool_calls = False

    for message in messages[trailing_start:]:
        if "content" in message:
            saw_content = True
            content = message.get("content")
            if content not in (None, ""):
                text_parts.append(content)
        if "reasoning_content" in message:
            saw_reasoning = True
            reasoning = message.get("reasoning_content")
            if reasoning:
                reasoning_parts.append(str(reasoning))
        calls = message.get("tool_calls")
        if calls:
            saw_tool_calls = True
            tool_calls.extend(calls)

    if saw_content:
        if all(isinstance(part, str) for part in text_parts):
            merged["content"] = "\n\n".join(text_parts)
        elif text_parts:
            # OpenAI multimodal content is a flat list. Preserve existing
            # parts and represent any text from a neighbouring turn as a text
            # part instead of creating a nested list.
            flattened: List[Any] = []
            for part in text_parts:
                if isinstance(part, list):
                    flattened.extend(part)
                elif isinstance(part, str):
                    flattened.append({"type": "text", "text": part})
                else:
                    flattened.append(part)
            merged["content"] = flattened
        else:
            merged["content"] = None
    if saw_reasoning:
        merged["reasoning_content"] = "\n\n".join(reasoning_parts) or None
    if saw_tool_calls:
        merged["tool_calls"] = tool_calls

    return [*messages[:trailing_start], merged]


# Define agent profiles with their model requirements
AGENT_PROFILES = {
    "chat": AgentProfile(
        name="chat",
        display_name="Chat Agent",
        models=["gemma-4-e4b", "embeddinggemma"],
        # 64K so doc-Q&A (RAG retrieval + history) doesn't crush the
        # window. See ``gemma-4-e4b`` ModelRequirement note.
        min_ctx_size=GPU_CTX_SIZE,
        description="Interactive chat with RAG and vision support",
    ),
    "talk": AgentProfile(
        name="talk",
        display_name="Talk Agent",
        models=["gemma-4-e4b", "kokoro-v1"],
        min_ctx_size=GPU_CTX_SIZE,
        description="Voice-enabled chat with local Kokoro speech",
    ),
    "rag": AgentProfile(
        name="rag",
        display_name="RAG System",
        models=["gemma-4-e4b", "embeddinggemma"],
        # 64K — doc Q&A is the headline use case here; smaller windows
        # break summarize_document and large multi-chunk retrievals.
        min_ctx_size=GPU_CTX_SIZE,
        description="Document Q&A with retrieval and vision",
    ),
    "vlm": AgentProfile(
        name="vlm",
        display_name="Vision Agent",
        models=["gemma-4-e4b"],
        min_ctx_size=GPU_CTX_SIZE,
        description="Image understanding and analysis",
    ),
    "minimal": AgentProfile(
        name="minimal",
        display_name="Minimal (Fast)",
        models=["gemma-4-e4b"],
        min_ctx_size=GPU_CTX_SIZE,
        description="Fast responses with Gemma 4 E4B",
    ),
    "mcp": AgentProfile(
        name="mcp",
        display_name="MCP Bridge",
        models=["gemma-4-e4b", "embeddinggemma"],
        min_ctx_size=GPU_CTX_SIZE,
        description="Model Context Protocol bridge server with vision",
    ),
    "sd": AgentProfile(
        name="sd",
        display_name="Stable Diffusion tools",
        models=["gemma-4-e4b"],
        min_ctx_size=GPU_CTX_SIZE,
        description="Image generation via the SD tool mixin",
    ),
}


def lemonade_server_version(client: "LemonadeClient") -> Optional[str]:
    """The version a running Lemonade reports on ``/health``, or None."""
    try:
        health = client.health_check()
    except LemonadeClientError:
        # Setup then shows "version not reported" beside the server it found.
        return None
    version = health.get("version") if isinstance(health, dict) else None
    return str(version) if version else None


#: The oldest Lemonade that can download and load each ladder model it names.
#: An older server is not offered it, so setup never fails at the download.
MIN_LEMONADE_FOR_MODEL = {
    LARGE_DEFAULT_MODEL_NAME: "2026.50.3",
    LOOM_DEFAULT_MODEL_NAME: "2026.50.10",
}


def lemonade_too_old_for(client, model_id: str) -> Optional[str]:
    """Why *client*'s server is too old for *model_id*, or None when it is not."""
    needed = next(
        (v for m, v in MIN_LEMONADE_FOR_MODEL.items() if _model_ids_match(m, model_id)),
        None,
    )
    if needed is None or client is None:
        return None
    found = lemonade_server_version(client)
    parsed = parse_version(found)
    if parsed is not None and parsed >= parse_version(needed):
        return None
    running = (
        f"this PC's Lemonade is {found}"
        if found
        else "this PC's Lemonade reports no version"
    )
    return (
        f"it needs Lemonade {needed} or newer, and {running}. Update Lemonade to get it"
    )


#: Largest-first default chat models; the last is the floor every machine gets.
#: An experimental one is judged like the rest but never picked for the user.
DEFAULT_MODEL_LADDER = (
    LOOM_DEFAULT_MODEL_NAME,
    LARGE_DEFAULT_MODEL_NAME,
    DEFAULT_MODEL_NAME,
    SMALL_DEFAULT_MODEL_NAME,
    TINY_DEFAULT_MODEL_NAME,
)

#: Models every picker tags Experimental with a crash warning, and setup never
#: picks on its own: Qwen4 on Loom can crash mid-chat. One the user chose stays.
EXPERIMENTAL_CHAT_MODELS = frozenset({LOOM_DEFAULT_MODEL_NAME})

#: Why the pick passed over an experimental model. Shown in the Agent UI too,
#: so it names no command.
EXPERIMENTAL_PASSED_OVER = (
    "experimental: it may crash mid-chat, so GAIA never picks it for you, "
    "but you can still choose it as your chat model"
)

#: NPU chat models the pickers offer. Only models whose agent evals ran on the
#: NPU belong here.
NPU_MODEL_LADDER = (NPU_DEFAULT_MODEL_NAME,)

#: NPU chat models GAIA hasn't run its evals on. Offered only with Experimental
#: backends on (or once chosen), tagged Untested backend, and only once
#: Lemonade lists them; never picked for the user.
NPU_OPTIONAL_CHAT_MODELS = (NPU_LARGE_MODEL_NAME,)

#: Every NPU chat model the pickers may offer, the pick first.
NPU_OFFERED_MODELS = (*NPU_MODEL_LADDER, *NPU_OPTIONAL_CHAT_MODELS)

#: Models GAIA's evals cover; setup labels every other chat or vision model Untested.
VERIFIED_MODELS = frozenset(
    {
        *DEFAULT_MODEL_LADDER,
        *NPU_MODEL_LADDER,
        DEFAULT_EMBEDDING_MODEL,
        RETIRED_LARGE_DEFAULT_MODEL_NAME,
    }
)

#: A GPU default's NPU twin: the same model, built for FastFlowLM.
NPU_TWINS = {DEFAULT_MODEL_NAME: NPU_DEFAULT_MODEL_NAME}

#: Supported chat models the pickers offer for download beside the defaults,
#: on machines they fit. Never picked as a default.
OPTIONAL_CHAT_MODELS = (
    RETIRED_LARGE_DEFAULT_MODEL_NAME,
    GPT_OSS_20B_MODEL_NAME,
    MUSE_GLIMMER_MODEL_NAME,
    "gpt-oss-120b-mxfp-GGUF",
)


NPU_BACKEND_SPEC = "flm:npu"

#: Backend states Lemonade fixes itself through ``/install``.
_BACKEND_FIXABLE_STATES = frozenset(
    {"installable", "update_required", "update_available"}
)


def _backend_entry(system_info: Any, recipe: str, backend: str) -> Dict[str, Any]:
    """``recipes.<recipe>.backends.<backend>`` from ``/system-info``, or ``{}``."""
    recipes = system_info.get("recipes") if isinstance(system_info, dict) else None
    entry = recipes.get(recipe) if isinstance(recipes, dict) else None
    backends = entry.get("backends") if isinstance(entry, dict) else None
    found = backends.get(backend) if isinstance(backends, dict) else None
    return found if isinstance(found, dict) else {}


def npu_runtime_not_ready(backend: Dict[str, Any]) -> str:
    """Why Lemonade's FLM backend *backend* can't run NPU models, and what to do."""
    version = str(backend.get("version") or "").strip()
    runtime = f"FastFlowLM {version}" if version else "FastFlowLM"
    state = str(backend.get("state") or "not reported")
    detail = str(backend.get("message") or "").strip().rstrip(".")
    said = f"{state}: {detail}" if detail else state
    release = str(backend.get("release_url") or "").strip()
    if state in _BACKEND_FIXABLE_STATES:
        todo = (
            "GAIA couldn't update it to the release Lemonade needs"
            + (f" ({release})" if release else "")
            + ". Check that this PC can reach github.com, then try again"
        )
    else:
        todo = "Restart Lemonade and try again"
    return (
        f"Lemonade's NPU runtime ({runtime}) isn't ready ({said}). {todo}; if it "
        "still fails, Lemonade's log names the reason, and "
        "https://amd-gaia.ai/docs/guides/npu has the setup steps."
    )


#: Engines Lemonade installs on a model's first load unless GAIA installs them
#: first. Installing before the pull means a refused install costs no download.
PREINSTALLED_ENGINE_RECIPES = frozenset({"loom"})

#: How long one engine install may take; it downloads a release from GitHub.
ENGINE_BACKEND_INSTALL_TIMEOUT = 900  # seconds


def preinstalled_engine_recipe(model_name: str) -> Optional[str]:
    """The engine GAIA can prepare for this built-in before a pull."""
    mr = find_model_requirement(model_name)
    recipe = (mr.recipe or "").lower() if mr else ""
    return recipe if recipe in PREINSTALLED_ENGINE_RECIPES else None


def hidden_engine_models(system_info: Any, version: Optional[str]) -> Dict[str, str]:
    """Known built-ins hidden until their experimental engine is installed.

    Lemonade 2026.52 omits these from show_all. Older servers can report
    the same engine and tier but lack the model itself.
    """
    parsed = parse_version(version)
    if parsed is None or parsed < parse_version("2026.52.0"):
        return {}
    if not isinstance(system_info, dict):
        return {}
    recipes = system_info.get("recipes")
    if not isinstance(recipes, dict):
        return {}
    hidden = {}
    for model_id in DEFAULT_MODEL_LADDER:
        recipe = preinstalled_engine_recipe(model_id)
        if not recipe or recipe in (system_info.get("unavailable_recipes") or []):
            continue
        entry = recipes.get(recipe)
        backends = entry.get("backends") if isinstance(entry, dict) else None
        if not isinstance(backends, dict):
            continue
        supported = [
            b
            for b in backends.values()
            if isinstance(b, dict) and b.get("state") != "unsupported"
        ]
        if supported and all(
            b.get("tier") in ("experimental", "guest")
            and b.get("state") == "installable"
            for b in supported
        ):
            hidden[model_id] = recipe
    return hidden


def engine_download_hint(recipe: str) -> str:
    """What to do when Lemonade couldn't download its *recipe* engine."""
    return (
        f"Lemonade downloads its {recipe} engine from GitHub. Check that this PC "
        "can reach github.com and try again later: GitHub limits how often one "
        "network may ask, so a shared office, campus or CI network can be refused "
        "for up to an hour."
    )


def optional_chat_models_that_fit(
    capacity: Any,
    listed: Optional[Iterable[str]] = None,
    *,
    experimental: bool,
    keep: Iterable[str] = (),
) -> List[str]:
    """``OPTIONAL_CHAT_MODELS`` that fit *capacity*, KV cache at their floor
    included, then the NPU models that fit its NPU memory. *listed*,
    *experimental* and *keep* are :func:`npu_chat_models_that_fit`'s."""
    from gaia.llm.model_fit import check_fit, kv_cache_gb

    out = []
    for model_id in OPTIONAL_CHAT_MODELS:
        mr = find_model_requirement(model_id)
        kv = kv_cache_gb(mr.kv_bytes_per_token, mr.min_ctx_size)
        if check_fit(mr.size_gb, capacity, kv).fits:
            out.append(model_id)
    return out + npu_chat_models_that_fit(
        capacity, listed, experimental=experimental, keep=keep
    )


def npu_chat_models_that_fit(
    capacity: Any,
    listed: Optional[Iterable[str]] = None,
    *,
    experimental: bool,
    keep: Iterable[str] = (),
) -> List[str]:
    """``NPU_OFFERED_MODELS`` this PC's NPU memory holds, KV cache at their
    floor included; none without an NPU, or one not set up to run them yet.

    An optional one needs its id in *listed*, the ids Lemonade lists: an older
    Lemonade cannot pull it. It is also untested, so it needs *experimental*
    (the Experimental backends switch) or its id in *keep*, the models the user
    already chose. A ladder model is offered unlisted, since its download
    installs the NPU backend that lists it."""
    from gaia.llm.model_fit import (
        check_fit,
        kv_cache_gb,
        npu_capacity,
        npu_not_ready_reason,
    )

    npu = npu_capacity(capacity)
    if npu is None or npu_not_ready_reason(npu):
        return []
    listed = list(listed or ())
    keep = list(keep)
    out = []
    for model_id in NPU_OFFERED_MODELS:
        if model_id in NPU_OPTIONAL_CHAT_MODELS and not (
            any(_model_ids_match(model_id, m) for m in listed)
            and (experimental or any(_model_ids_match(model_id, k) for k in keep))
        ):
            continue
        mr = find_model_requirement(model_id)
        kv = kv_cache_gb(mr.kv_bytes_per_token, mr.min_ctx_size)
        if check_fit(mr.size_gb, npu, kv).fits:
            out.append(model_id)
    return out


def recommend_npu_chat_model(client: "LemonadeClient") -> Tuple[str, list, Any]:
    """:func:`recommend_default_chat_model` for ``--profile npu``.

    Always picks ``NPU_DEFAULT_MODEL_NAME``. Raises :class:`~gaia.llm.model_fit.ModelFitError` on a PC whose report
    names no NPU, since the NPU model cannot run there.
    """
    from gaia.llm.model_fit import (
        ModelFitError,
        capacity_from_system_info,
        npu_capacity,
        npu_not_ready_reason,
        pick_default_model,
    )

    try:
        capacity = capacity_from_system_info(client.get_system_info(timeout=15))
    except (ModelFitError, LemonadeClientError):
        return NPU_DEFAULT_MODEL_NAME, [], None
    npu = npu_capacity(capacity)
    if npu is None:
        raise ModelFitError(
            "Lemonade reports no available AMD NPU on this PC, so the NPU models "
            f"({', '.join(NPU_MODEL_LADDER)}) cannot run. Run `gaia init` without "
            "`--profile npu` to use the GPU, or see "
            "https://amd-gaia.ai/docs/guides/npu for supported processors."
        )
    not_ready = npu_not_ready_reason(npu)
    if not_ready:
        raise ModelFitError(
            f"The NPU model {not_ready}. Run `gaia init` "
            "without `--profile npu` to use the GPU meanwhile, or see "
            "https://amd-gaia.ai/docs/guides/npu#linux."
        )
    model = NPU_DEFAULT_MODEL_NAME
    candidates = [(model, find_model_requirement(model).size_gb, 0.0)]
    model_id, skipped = pick_default_model(candidates, npu)
    return model_id, skipped, npu


def below_gemma(model_id: str) -> bool:
    """A ladder model smaller than Gemma: the default on a PC Gemma is too big for."""
    return model_id in DEFAULT_MODEL_LADDER and DEFAULT_MODEL_LADDER.index(
        model_id
    ) > DEFAULT_MODEL_LADDER.index(DEFAULT_MODEL_NAME)


def above_gemma(model_id: str) -> bool:
    """A ladder model larger than Gemma, the default every PC had before the
    ladder knew small models."""
    return model_id in DEFAULT_MODEL_LADDER and DEFAULT_MODEL_LADDER.index(
        model_id
    ) < DEFAULT_MODEL_LADDER.index(DEFAULT_MODEL_NAME)


def free_memory_shortfall(client, requirement, capacity) -> Optional[str]:
    """Why the memory free now cannot load *requirement*'s model, or None.

    Judged at the smallest window a load shrinks to, so a model refused here
    is one setup's verify step would also refuse.

    Raises ``ModelFitError`` or ``LemonadeClientError`` when the free memory
    cannot be read, so the caller decides what to show.
    """
    url = getattr(client, "base_url", None)
    if not _is_local_url(url):
        return None
    window = min(MIN_CONTEXT_TOKENS, context_for_capacity(requirement, capacity))
    free, resident = _free_memory_for(url, requirement.model_id)
    verdict = _verdict_for(free, resident, requirement, window)
    if verdict is None or verdict.fits:
        return None
    others = [n for n in resident if not _model_ids_match(n, requirement.model_id)]
    holder = (
        f"Lemonade has {', '.join(others)} loaded, which may be holding it. "
        "Unload it or close apps that use a lot of memory"
        if others
        else "Close apps that use a lot of memory"
    )
    return (
        f"not enough free memory to load it now: {verdict.reason}. {holder}, "
        "then choose it in the model settings"
    )


def _engine_unavailable_for(client, requirement) -> Optional[str]:
    """Why this PC can't run *requirement*'s engine, for a ladder model off llama.cpp.

    Lemonade's ``/system-info`` says which GPUs each engine runs on; Loom's
    lists Strix Halo and Radeon gfx120X only. A default needs a backend
    Lemonade reports as usable here, not merely none reported as unusable.
    """
    from gaia.llm.model_device import recipe_unavailable_reason
    from gaia.llm.model_server_info import _USABLE_STATES

    recipe = requirement.recipe if requirement else None
    if recipe in (None, "llamacpp"):
        return None
    if client is None:
        return f"Lemonade has not said whether this PC runs {recipe} models"
    try:
        info = client.get_system_info()
    except LemonadeClientError as e:
        return f"Lemonade did not say whether this PC runs {recipe} models: {e}"
    reason = recipe_unavailable_reason(recipe, info)
    if reason:
        return reason
    recipes = info.get("recipes") if isinstance(info, dict) else None
    entry = recipes.get(recipe) if isinstance(recipes, dict) else None
    backends = entry.get("backends") if isinstance(entry, dict) else None
    if isinstance(backends, dict) and any(
        isinstance(b, dict) and b.get("state") in _USABLE_STATES
        for b in backends.values()
    ):
        return None
    return f"this Lemonade reports no {recipe} backend for this PC"


def ladder_verdict(
    client,
    model_id: str,
    capacity,
    judge_free_memory: bool = True,
    *,
    embedder_available: bool = True,
) -> Tuple[Optional[bool], Optional[str]]:
    """Whether ladder model *model_id* may be the default on *capacity*.

    ``(True, None)``; ``(False, why)``; or ``(None, why)`` when the memory free
    now could not be read. The pick and the setup screen's options both ask
    this, so they never disagree. Judged against the memory left once other
    apps get theirs (``model_fit.with_app_headroom``). Disk space and the memory
    free right now rule out only models above Gemma: both pass in minutes, while
    the pick is saved as this PC's default.
    """
    from gaia.llm.model_fit import ModelFitError, check_fit, with_app_headroom

    mr = find_model_requirement(model_id)
    size = (mr.size_gb if mr else None) or 0.0
    if not size:
        # A size of 0 would fit every PC; never guess a larger model in.
        return False, "GAIA does not know its download size"
    too_old = lemonade_too_old_for(client, model_id)
    if too_old:
        return False, too_old
    engine = _engine_unavailable_for(client, mr)
    if engine:
        return False, engine
    if above_gemma(model_id) and not capacity.on_gpu:
        # A product rule, not a fit rule: a CPU-only PC could hold it in RAM
        # but runs it too slowly to be the default.
        return False, (
            "the default only where a GPU holds it; this PC has no GPU memory "
            f"to report. Choose it yourself with "
            f"`gaia config set default_model {model_id}`"
        )
    above = above_gemma(model_id)
    judged = with_app_headroom(capacity)
    if not above:
        judged = replace(judged, disk_free_gb=None)
    kv = kv_cache_for(mr, judged, embedder_available=embedder_available)
    verdict = check_fit(size, judged, kv)
    if not verdict.fits and judged.disk_free_gb is not None and client is not None:
        # A model already on disk needs no room to download.
        no_disk = replace(judged, disk_free_gb=None)
        no_disk_verdict = check_fit(size, no_disk, kv)
        if no_disk_verdict.fits and client.check_model_available(model_id):
            judged, verdict = no_disk, no_disk_verdict
    if not verdict.fits:
        return False, verdict.reason
    if not (above and judge_free_memory):
        return True, None
    try:
        short = free_memory_shortfall(client, mr, capacity)
    except (ModelFitError, LemonadeClientError) as e:
        return None, (
            "could not read this PC's free memory, so cannot confirm it would "
            f"load: {e}"
        )
    return (False, short) if short else (True, None)


def recommend_default_chat_model(
    client: "LemonadeClient",
    judge_free_memory: bool = True,
    ruled_out: Optional[Dict[str, str]] = None,
) -> Tuple[str, list, Any]:
    """Pick the default chat model this machine can run, from Lemonade's view of it.

    Returns ``(model_id, skipped, capacity)``: ``skipped`` lists
    ``(model_id, reason)`` for each larger model passed over, so the caller can
    say why a big machine did not get the big model. When Lemonade's report
    does not say how much memory this PC has, the floor model is picked —
    the model every PC ran before this choice existed — with that as the
    reason, and ``capacity`` is None. ``judge_free_memory=False`` judges
    capacity alone, a pick that does not move as apps open and close.
    ``ruled_out`` maps a model to why it can't be picked now, such as an
    engine Lemonade couldn't install. An ``EXPERIMENTAL_CHAT_MODELS`` model is
    always passed over: only the user picks it.
    """
    from gaia.llm.model_fit import (
        ModelFitError,
        capacity_from_system_info,
        pick_default_model,
        with_app_headroom,
    )

    floor = DEFAULT_MODEL_LADDER[-1]
    try:
        capacity = capacity_from_system_info(client.get_system_info(timeout=15))
    except (ModelFitError, LemonadeClientError) as e:
        # An unanswered request is as unjudgeable as an unreadable answer: fall
        # back to the model every PC ran before the ladder knew its memory.
        return DEFAULT_MODEL_NAME, [(LARGE_DEFAULT_MODEL_NAME, str(e))], None
    candidates, unsupported = [], []
    for model_id in DEFAULT_MODEL_LADDER:
        mr = find_model_requirement(model_id)
        if model_id in EXPERIMENTAL_CHAT_MODELS:
            unsupported.append((model_id, EXPERIMENTAL_PASSED_OVER))
            continue
        if model_id != floor and model_id in (ruled_out or {}):
            unsupported.append((model_id, ruled_out[model_id]))
            continue
        if model_id != floor:
            fits, reason = ladder_verdict(client, model_id, capacity, judge_free_memory)
            if not fits:
                unsupported.append((model_id, reason))
                continue
        size = (mr.size_gb if mr else None) or 0.0
        candidates.append((model_id, size, kv_cache_for(mr, capacity) if mr else 0.0))
    # Every candidate before the floor already passed, so the first one wins.
    judged = replace(with_app_headroom(capacity), disk_free_gb=None)
    model_id, skipped = pick_default_model(candidates, judged)
    return model_id, unsupported + skipped, capacity


# Recipe Lemonade stamps on a cloud-offloaded model (>= 11.8). Such a model is
# proxied to a remote gateway: no local weights, no router slot, and it can be
# neither pulled nor loaded. See ``docs/guides/llm-gateway.mdx``.
CLOUD_RECIPE = "cloud"

# Cloud models are discovered live from the gateway, so there is no static
# registry to consult. Populated from every ``/api/v1/models`` response and read
# by ``is_cloud_model`` / ``is_tool_calling_model``.
#
# Rebound wholesale under ``_CLOUD_LOCK`` rather than mutated in place, so a
# concurrent reader always sees a complete map. Readers take no lock: reading a
# module global is atomic and a slightly stale map is harmless, whereas a
# half-built one is not.
_CLOUD_MODELS: Dict[str, Dict[str, Any]] = {}
# The provider namespaces present in the catalog, e.g. ``{"amd"}``. Lets an
# unknown id be attributed to a registered gateway instead of guessing from
# punctuation alone.
_CLOUD_PROVIDERS: frozenset = frozenset()
# Lowercased ids any catalog listed under a local recipe. Only grows: a model
# deleted since is still one that ran on this PC.
_LISTED_LOCAL: frozenset = frozenset()
_CLOUD_LOCK = threading.Lock()

# Gateway models observed to answer a streaming request with no tokens at all.
# The AMD gateway does this for some models (Gemma-4-31B and DeepSeek-V4.1-Flash
# stream): a stream returns 200 and then nothing, while the same prompt non-streaming
# works. Nothing in the catalogue advertises this, so it can only be learned by
# trying. Remembered so the empty stream is paid once per model, not per turn.
_CLOUD_NON_STREAMING: set = set()


_NON_STREAMING_LOADED = False

# Native tool-calling support learned by probe, ``{model_id: bool}``. Consulted
# only when the catalog's labels don't advertise ``tool-calling``.
_CLOUD_TOOL_CALLING: Dict[str, bool] = {}
# When each model's probe last failed, as epoch seconds.
_CLOUD_PROBE_FAILURES: Dict[str, float] = {}
_TOOL_CALLING_LOADED = False


def _parse_utc(value: str) -> Optional[float]:
    try:
        return (
            datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
            .replace(tzinfo=timezone.utc)
            .timestamp()
        )
    except (TypeError, ValueError):
        log.warning(
            f"Ignoring an unreadable probe-failure time in gateway.json: {value!r}"
        )
        return None


def _load_tool_calling() -> None:
    """Seed the learned tool-calling map from ``gateway.json``, once per process."""
    global _TOOL_CALLING_LOADED
    if _TOOL_CALLING_LOADED:
        return
    try:
        from gaia.llm.gateway import GatewayState

        state = GatewayState.load()
    except Exception as e:  # noqa: BLE001 - a learned preference, never fatal
        log.warning(f"Could not read learned tool-calling support: {e}")
        _TOOL_CALLING_LOADED = True  # an unreadable file is not retried per call
        return
    with _CLOUD_LOCK:
        # Probed answers from this process win over the file's older ones.
        loaded = {m: True for m in state.tool_calling_models}
        loaded.update({m: False for m in state.no_tool_calling_models})
        loaded.update(_CLOUD_TOOL_CALLING)
        _CLOUD_TOOL_CALLING.update(loaded)
        for model, at in state.tool_calling_probe_failures.items():
            when = _parse_utc(at)
            if when is not None and model not in _CLOUD_PROBE_FAILURES:
                _CLOUD_PROBE_FAILURES[model] = when
        # Marked only once filled, so a concurrent reader never sees it empty.
        _TOOL_CALLING_LOADED = True


def learned_tool_calling(model_id: Optional[str]) -> Optional[bool]:
    """What a probe found about *model_id*'s native tool calling, or None."""
    if not model_id:
        return None
    _load_tool_calling()
    return _CLOUD_TOOL_CALLING.get(model_id)


def record_tool_calling(model_id: str, supported: bool) -> None:
    """Remember a probe result, in memory and in ``gateway.json``."""
    _load_tool_calling()
    with _CLOUD_LOCK:
        _CLOUD_TOOL_CALLING[model_id] = supported
        _CLOUD_PROBE_FAILURES.pop(model_id, None)
        yes = sorted(m for m, ok in _CLOUD_TOOL_CALLING.items() if ok)
        no = sorted(m for m, ok in _CLOUD_TOOL_CALLING.items() if not ok)
    try:
        from gaia.llm.gateway import GatewayState

        state = GatewayState.load()
        state.tool_calling_models, state.no_tool_calling_models = yes, no
        state.tool_calling_probe_failures.pop(model_id, None)
        state.save()
    except Exception as e:  # noqa: BLE001 - the in-memory map still holds
        log.warning(f"Could not persist tool-calling support for {model_id}: {e}")


_PROBE_TOOL = {
    "type": "function",
    "function": {
        "name": "report_ready",
        "description": "Report that you are ready.",
        "parameters": {
            "type": "object",
            "properties": {"ready": {"type": "boolean"}},
            "required": ["ready"],
        },
    },
}


#: The probe runs while a caller waits on readiness; it must not hang it.
#: One attempt may take ``PROBE_TIMEOUT_S``, and no retry starts after that
#: much time has passed, so the whole probe ends within twice that.
PROBE_TIMEOUT_S = 15

#: A failed or inconclusive probe is not repeated for this long, so a down
#: gateway costs one slow start, not one per launch.
PROBE_RETRY_AFTER_S = 60 * 60


def _probe_failure_age(model_id: str) -> Optional[float]:
    """Seconds since *model_id*'s tool-calling probe last failed, or None."""
    _load_tool_calling()
    with _CLOUD_LOCK:
        at = _CLOUD_PROBE_FAILURES.get(model_id)
    return None if at is None else max(0.0, time.time() - at)


def probe_recently_failed(model_id: Optional[str]) -> bool:
    """Whether *model_id*'s probe failed within ``PROBE_RETRY_AFTER_S``."""
    if not model_id:
        return False
    age = _probe_failure_age(model_id)
    return age is not None and age < PROBE_RETRY_AFTER_S


def record_probe_failure(model_id: str) -> None:
    """Remember that *model_id*'s probe failed, in memory and in ``gateway.json``."""
    _load_tool_calling()
    now = time.time()
    with _CLOUD_LOCK:
        _CLOUD_PROBE_FAILURES[model_id] = now
    try:
        from gaia.llm.gateway import GatewayState

        state = GatewayState.load()
        state.tool_calling_probe_failures[model_id] = datetime.fromtimestamp(
            now, timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        state.save()
    except Exception as e:  # noqa: BLE001 - the in-memory record still holds
        log.warning(f"Could not persist the failed probe of {model_id}: {e}")


#: Monotonic clock for the probe's retry cut-off; tests replace it.
_probe_clock = time.monotonic

#: Hard limit on the whole probe: an attempt started just before the retry
#: cut-off still gets its own ``PROBE_TIMEOUT_S``.
PROBE_DEADLINE_S = 2 * PROBE_TIMEOUT_S
_PROBE_POLL_S = 0.25

# Set while the probe runs: a stall there is the probe's to report, not a
# turn the user must resend.
_QUIET_STALL: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "gaia_quiet_stall", default=False
)


def _bounded_probe_request(
    client: "LemonadeClient", model_id: str, what: str, **request: Any
) -> Dict[str, Any]:
    """One non-streaming probe request to *model_id*, bounded in time.

    The whole call ends within ``PROBE_DEADLINE_S``, however the gateway
    behaves: no retry starts after ``PROBE_TIMEOUT_S``, and a request still open
    at the deadline is abandoned. *what* names the probe in every error.
    """
    started = _probe_clock()
    outer_cancel = current_cancel_check()
    abandoned = threading.Event()

    def stopped() -> bool:
        return outer_cancel is not None and bool(outer_cancel())

    def out_of_time() -> bool:
        return (
            abandoned.is_set()
            or stopped()
            or _probe_clock() - started >= PROBE_TIMEOUT_S
        )

    listener = current_retry_listener() or (lambda _notice: None)
    outcome: Dict[str, Any] = {}
    done = threading.Event()

    def run() -> None:
        _QUIET_STALL.set(True)
        try:
            with model_retry_notices(listener, is_cancelled=out_of_time):
                outcome["response"] = client.chat_completions(
                    model=model_id,
                    stream=False,
                    auto_download=False,
                    timeout=PROBE_TIMEOUT_S,
                    **request,
                )
        except BaseException as e:  # pylint: disable=broad-except
            outcome["error"] = e  # re-raised on the caller's thread below
        finally:
            done.set()

    context = contextvars.copy_context()
    threading.Thread(
        target=context.run, args=(run,), name="gaia-cloud-probe", daemon=True
    ).start()
    deadline = time.monotonic() + PROBE_DEADLINE_S
    while not done.wait(_PROBE_POLL_S):
        if stopped() or time.monotonic() >= deadline:
            abandoned.set()  # the worker starts no further attempt
            if stopped():
                raise CloudProbeStopped(f"{what} for {model_id} was stopped")
            raise LemonadeClientError(
                f"{what} for {model_id} got no answer within {PROBE_DEADLINE_S} s"
            )

    error = outcome.get("error")
    if error is not None:
        if stopped():
            raise CloudProbeStopped(f"{what} for {model_id} was stopped") from error
        stall = error if isinstance(error, StreamStalledError) else error.__cause__
        if isinstance(stall, StreamStalledError):
            raise LemonadeClientError(
                f"{what} for {model_id} got no answer within {PROBE_TIMEOUT_S} s"
            ) from error
        if isinstance(error, LemonadeClientError):
            raise error
        if isinstance(
            error, (requests.exceptions.RequestException, StreamCancelledError)
        ):
            raise LemonadeClientError(
                f"{what} for {model_id} failed after "
                f"{_probe_clock() - started:.0f}s: {error}"
            ) from error
        raise error
    return outcome["response"]


def probe_cloud_tool_calling(client: "LemonadeClient", model_id: str) -> Optional[bool]:
    """Ask *model_id* to call a trivial tool once; record and return whether it did.

    ``None`` when the reply proves nothing (cut off at the token limit, or
    empty, as a reasoning model can be): no answer is recorded. Raises
    ``LemonadeClientError`` when the request itself fails, so a network error
    is never recorded as "no tool calling". Bounded by ``PROBE_DEADLINE_S``.
    """
    response = _bounded_probe_request(
        client,
        model_id,
        "Native tool-calling probe",
        messages=[
            {"role": "user", "content": "Call the report_ready tool with ready=true."}
        ],
        tools=[_PROBE_TOOL],
        max_tokens=1024,
        # The provider's own mode: this asks about tools, not reasoning.
        reasoning_effort=None,
    )
    choice = (response.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    calls = message.get("tool_calls") or []
    if any((c.get("function") or {}).get("name") == "report_ready" for c in calls):
        supported = True
    elif choice.get("finish_reason") == "stop" and (message.get("content") or calls):
        supported = False  # answered, cleanly and fully, without calling it
    else:
        log.info(
            f"Native tool-calling probe for {model_id} was inconclusive "
            f"(finish_reason={choice.get('finish_reason')!r}); not recorded"
        )
        return None
    record_tool_calling(model_id, supported)
    log.info(f"Native tool calling for {model_id}: {supported} (probed)")
    return supported


class _LearnedCapability:
    """A yes/no a probe learns per cloud model, kept in ``gateway.json``.

    *yes_field*, *no_field* and *failures_field* name the ``GatewayState``
    fields holding the models found capable, not capable, and when each
    model's probe last failed (UTC ISO time).
    """

    def __init__(
        self, name: str, yes_field: str, no_field: str, failures_field: str
    ) -> None:
        self.name = name
        self._fields = (yes_field, no_field, failures_field)
        self._known: Dict[str, bool] = {}
        self._failures: Dict[str, float] = {}
        self._loaded = False
        self._lock = threading.Lock()

    def _load(self) -> None:
        if self._loaded:
            return
        yes_field, no_field, failures_field = self._fields
        try:
            from gaia.llm.gateway import GatewayState

            state = GatewayState.load()
        except Exception as e:  # noqa: BLE001 - a learned preference, never fatal
            log.warning(f"Could not read learned {self.name} support: {e}")
            self._loaded = True  # an unreadable file is not retried per call
            return
        with self._lock:
            loaded = {m: True for m in getattr(state, yes_field)}
            loaded.update({m: False for m in getattr(state, no_field)})
            loaded.update(self._known)  # this process's answers are newer
            self._known.update(loaded)
            for model, at in getattr(state, failures_field).items():
                when = _parse_utc(at)
                if when is not None and model not in self._failures:
                    self._failures[model] = when
            self._loaded = True

    def get(self, model_id: Optional[str]) -> Optional[bool]:
        """What a probe found about *model_id*, or None when nothing was found."""
        if not model_id:
            return None
        self._load()
        return self._known.get(model_id)

    def _save(self, mutate: Callable[[Any], None], what: str) -> None:
        try:
            from gaia.llm.gateway import GatewayState

            state = GatewayState.load()
            mutate(state)
            state.save()
        except Exception as e:  # noqa: BLE001 - the in-memory record still holds
            log.warning(f"Could not persist {what}: {e}")

    def record(self, model_id: str, supported: bool) -> None:
        """Remember a probe's answer, in memory and in ``gateway.json``."""
        self._load()
        yes_field, no_field, failures_field = self._fields
        with self._lock:
            self._known[model_id] = supported
            self._failures.pop(model_id, None)

        def mutate(state: Any) -> None:
            # Only this model's entry: another process may have probed others.
            yes = set(getattr(state, yes_field)) - {model_id}
            no = set(getattr(state, no_field)) - {model_id}
            (yes if supported else no).add(model_id)
            setattr(state, yes_field, sorted(yes))
            setattr(state, no_field, sorted(no))
            getattr(state, failures_field).pop(model_id, None)

        self._save(mutate, f"{self.name} support for {model_id}")

    def record_failure(self, model_id: str) -> None:
        """Remember that *model_id*'s probe failed, so it is not re-run at once."""
        self._load()
        now = time.time()
        with self._lock:
            self._failures[model_id] = now
        stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        def mutate(state: Any) -> None:
            getattr(state, self._fields[2])[model_id] = stamp

        self._save(mutate, f"the failed {self.name} probe of {model_id}")

    def recently_failed(self, model_id: Optional[str]) -> bool:
        """Whether *model_id*'s probe failed within ``PROBE_RETRY_AFTER_S``."""
        if not model_id:
            return False
        self._load()
        with self._lock:
            at = self._failures.get(model_id)
        return at is not None and time.time() - at < PROBE_RETRY_AFTER_S


#: Whether a cloud model reasons when sent ``reasoning_effort``.
_CLOUD_REASONING = _LearnedCapability(
    "reasoning", "reasoning_models", "no_reasoning_models", "reasoning_probe_failures"
)

#: Effort the reasoning probe asks for when no level is given.
_REASONING_PROBE_EFFORT = "high"


def learned_reasoning(model_id: Optional[str]) -> Optional[bool]:
    """Whether a probe saw *model_id* reason when asked, or None if not probed."""
    return _CLOUD_REASONING.get(model_id)


def probe_cloud_reasoning(
    client: "LemonadeClient", model_id: str, effort: str = _REASONING_PROBE_EFFORT
) -> Optional[bool]:
    """Ask *model_id* to reason once at *effort*; record and return whether it did.

    Probe at the level GAIA will send: a provider may accept one effort and
    reject another.

    True when the reply carries ``reasoning_content``. False when it answers
    cleanly without any, or the provider rejects the request (HTTP 400/422):
    ``reasoning_effort`` is the only field in it a provider could object to.
    ``None`` when the reply proves nothing, and nothing is recorded. Any other
    failure is raised, never recorded as "no reasoning".
    """
    try:
        response = _bounded_probe_request(
            client,
            model_id,
            "Reasoning probe",
            messages=[
                {
                    "role": "user",
                    "content": "What is 17 * 23? Reply with the number only.",
                }
            ],
            max_tokens=1024,
            reasoning_effort=effort,
        )
    except CloudProbeStopped:
        raise
    except LemonadeClientError as e:
        status = getattr(e, "http_status", None)
        if status not in (400, 422):
            raise
        log.warning(
            f"{model_id} rejected reasoning_effort={effort} (HTTP {status}), so "
            "GAIA will not ask it to reason. Remove it from no_reasoning_models in "
            "~/.gaia/gateway.json to probe it again."
        )
        _CLOUD_REASONING.record(model_id, False)
        return False
    choice = (response.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        supported = True
    elif choice.get("finish_reason") == "stop" and message.get("content"):
        supported = False  # answered, cleanly, without reasoning
    else:
        log.info(
            f"Reasoning probe for {model_id} was inconclusive "
            f"(finish_reason={choice.get('finish_reason')!r}); not recorded"
        )
        return None
    _CLOUD_REASONING.record(model_id, supported)
    log.info(f"Reasoning on request for {model_id}: {supported} (probed)")
    return supported


def reasoning_probe_recently_failed(model_id: Optional[str]) -> bool:
    """Whether *model_id*'s reasoning probe failed within ``PROBE_RETRY_AFTER_S``."""
    return _CLOUD_REASONING.recently_failed(model_id)


def record_reasoning_probe_failure(model_id: str) -> None:
    """Remember that *model_id*'s reasoning probe failed."""
    _CLOUD_REASONING.record_failure(model_id)


def cloud_reasoning_effort(model_id: Optional[str]) -> Optional[str]:
    """The ``reasoning_effort`` GAIA sends *model_id* by default, or None.

    Only a cloud model a probe saw reason gets one, at the user's
    ``cloud_reasoning_effort`` (``gaia config``); ``off`` sends none.
    """
    if learned_reasoning(model_id) is not True:
        return None
    from gaia.config import GaiaConfig

    effort = GaiaConfig.load().cloud_reasoning_effort
    return None if effort == "off" else effort


def _load_non_streaming() -> None:
    """Seed the learned set from ``~/.gaia/gateway.json``, once per process.

    Imported here rather than at module scope because ``gaia.llm.gateway``
    depends on this module; the direction only inverts for this one preference.
    """
    global _NON_STREAMING_LOADED
    if _NON_STREAMING_LOADED:
        return
    _NON_STREAMING_LOADED = True
    try:
        from gaia.llm.gateway import GatewayState

        stored = GatewayState.load().non_streaming_models
    except Exception as e:  # noqa: BLE001 - a preference, never fatal
        log.debug(f"Could not read the learned non-streaming models: {e}")
        return
    with _CLOUD_LOCK:
        _CLOUD_NON_STREAMING.update(m for m in stored if m)


def mark_non_streaming(model_id: str) -> None:
    """Record that *model_id* returns nothing when streamed, for good."""
    if not model_id:
        return
    _load_non_streaming()
    with _CLOUD_LOCK:
        if model_id in _CLOUD_NON_STREAMING:
            return
        _CLOUD_NON_STREAMING.add(model_id)
        learned = sorted(_CLOUD_NON_STREAMING)
    try:
        from gaia.llm.gateway import GatewayState

        state = GatewayState.load()
        state.non_streaming_models = learned
        state.save()
    except Exception as e:  # noqa: BLE001 - the in-memory set still holds
        log.debug(f"Could not persist the learned non-streaming models: {e}")


def streams_ok(model_id: Optional[str]) -> bool:
    """False when *model_id* is known to return nothing on a streaming call."""
    if not model_id:
        return False
    _load_non_streaming()
    return model_id not in _CLOUD_NON_STREAMING


def remember_cloud_availability(model_id: Optional[str], ok: bool) -> None:
    """Record a cloud model's 404 in ``gateway.json``, or clear it on success.

    A bookkeeping failure must not replace the call's own outcome, so it is
    logged as a warning rather than raised.
    """
    if not model_id:
        return
    try:
        from gaia.llm.gateway import clear_model_unavailable, mark_model_unavailable

        if ok:
            clear_model_unavailable(model_id)
        else:
            mark_model_unavailable(model_id, 404)
    except Exception as e:  # noqa: BLE001 - the request's result still stands
        log.warning(f"Could not record availability of {model_id}: {e}")


def catalog_context_window(entry: Dict[str, Any]) -> Optional[int]:
    """The context window one ``/api/v1/models`` entry should be shown with.

    A cloud entry's ``context_length`` is the window Lemonade last "loaded" it
    at (4096 once used), not the provider's; ``max_context_window`` is the
    provider's. A local entry's ``context_length`` is its configured window.
    """

    def positive(value: Any) -> Optional[int]:
        ok = isinstance(value, int) and not isinstance(value, bool) and value > 0
        return value if ok else None

    if entry.get("recipe") == CLOUD_RECIPE or entry.get("cloud_provider"):
        return positive(entry.get("max_context_window"))
    return positive(entry.get("context_length"))


def _json_type_name(value: Any) -> str:
    """The JSON name for a decoded value's type, e.g. ``array`` for a list."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def record_cloud_models(models_payload: Optional[Dict[str, Any]]) -> None:
    """Remember which ids in a ``/api/v1/models`` payload are cloud-routed.

    Rebuilds the map wholesale so uninstalling a gateway provider drops its
    models instead of leaving them classified as cloud forever.
    """
    if not isinstance(models_payload, dict):
        return
    entries = models_payload.get("data")
    if not isinstance(entries, list):
        return
    discovered: Dict[str, Dict[str, Any]] = {}
    local = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model_id = entry.get("id")
        if not model_id:
            continue
        if entry.get("recipe") != CLOUD_RECIPE:
            if entry.get("recipe"):
                local.add(str(model_id).lower())
            continue
        labels = entry.get("labels") or []
        discovered[model_id] = {
            "tool_calling": "tool-calling" in labels,
            "labels": list(labels),
            "ctx_size": catalog_context_window(entry),
        }
    # Rebind rather than clear()+update(): the UI and daemon call list_models()
    # from several threads, and a reader landing between the two saw an empty
    # map and routed a gateway model down the local download path. Rebinding is
    # atomic, so a reader sees either the old map or the new one.
    global _CLOUD_MODELS, _CLOUD_PROVIDERS, _LISTED_LOCAL
    with _CLOUD_LOCK:
        _CLOUD_MODELS = discovered
        _LISTED_LOCAL = _LISTED_LOCAL | local
        _CLOUD_PROVIDERS = frozenset(
            mid.split(".", 1)[0] for mid in discovered if "." in mid
        )


def is_cloud_model(model_id: Optional[str]) -> bool:
    """True when *model_id* is served by a Lemonade cloud provider.

    Only meaningful once a ``/api/v1/models`` response has been seen; a caller
    that must be correct on a cold cache should list models first.
    """
    return bool(model_id) and model_id in _CLOUD_MODELS


def is_listed_local_model(model_id: Optional[str]) -> bool:
    """True when a catalog this process read listed *model_id* as a local model."""
    return bool(model_id) and model_id.lower() in _LISTED_LOCAL


class UnknownUserModelError(ValueError):
    """A ``user.`` id missing from ``MODELS``; Lemonade may still list it by name."""


def pull_request_body(model_id: str, registered: Iterable[str] = ()) -> Dict[str, Any]:
    """JSON body for Lemonade ``POST /pull``.

    Built-ins are name only — a ``recipe`` makes Lemonade read the call as a
    new registration and 400 (#1655). A ``user.`` model is not registered yet,
    so the body carries its checkpoint and recipe, plus the labels Lemonade
    cannot infer (``embedding``, ``mmproj``, ``vision``, ``reasoning``).
    A gateway model has no weights and raises ``RuntimeError`` before any
    request. A ``user.`` id GAIA doesn't know goes out name only when it is in
    *registered* (see :func:`registered_model_ids`), since Lemonade already
    holds its checkpoint; otherwise it raises ``UnknownUserModelError`` instead
    of a pull Lemonade answers with HTTP 500. Lemonade lists such a model
    without its ``user.`` prefix, so the match ignores it and the body keeps
    the prefix with Lemonade's casing.

    Known gateway namespaces (``amd.``, ``fireworks.``) are refused even before
    the catalog has been read. Any other gateway id is refused once
    :func:`record_cloud_models` has seen it.
    """
    if is_cloud_model(model_id) or cloud_model_provider(model_id):
        raise RuntimeError(
            f"'{model_id}' is hosted on a gateway, so there is nothing to download."
        )

    requirement = find_model_requirement(model_id)
    if requirement is not None and requirement.model_id.startswith("user."):
        body: Dict[str, Any] = {"model_name": requirement.model_id}
        body.update(
            {k: v for k, v in requirement.pull_kwargs().items() if v is not None}
        )
        if not body.get("checkpoint") or not body.get("recipe"):
            raise ValueError(_unknown_user_model_message(model_id))
        return body
    if requirement is not None:
        return {"model_name": requirement.model_id}

    if model_id.lower().startswith("user."):
        for name in registered:
            if _model_ids_match(name, model_id):
                bare = (
                    name[len("user.") :] if name.lower().startswith("user.") else name
                )
                return {"model_name": f"user.{bare}"}
        raise UnknownUserModelError(_unknown_user_model_message(model_id))
    return {"model_name": model_id}


def registered_model_ids(listing: Any) -> List[str]:
    """Model ids from a Lemonade ``GET /models?show_all=true`` JSON body.

    Entries that aren't objects with a string ``id`` are skipped. Raises
    ``ValueError`` when the body has no ``data`` list.
    """
    data = listing.get("data") if isinstance(listing, dict) else None
    if not isinstance(data, list):
        raise ValueError(
            f"Lemonade's model list has no 'data' list (got {type(listing).__name__})"
        )
    return [
        m["id"] for m in data if isinstance(m, dict) and isinstance(m.get("id"), str)
    ]


def _unknown_user_model_message(model_id: str) -> str:
    return (
        f"Can't download '{model_id}': GAIA doesn't know where it comes from. "
        "Add it from its Hugging Face link, then download it: in the Agent UI "
        "use Settings > Models > Model provider > Add a model from Hugging Face; in the terminal "
        "app use /provider, choose Local, then ctrl+a."
    )


def cloud_model_info(model_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Discovered capability metadata for a cloud model, or None."""
    if not model_id:
        return None
    info = _CLOUD_MODELS.get(model_id)
    return dict(info) if info is not None else None


def known_cloud_providers() -> frozenset:
    """Provider namespaces seen in the catalog, e.g. ``{"amd"}``."""
    return _CLOUD_PROVIDERS


def may_be_cloud_model(model_id: Optional[str]) -> bool:
    """Cheap pre-filter: could *model_id* possibly be cloud-routed?

    Cloud models are namespaced ``<provider>.<id>``, so anything without a dot
    or already in ``MODELS`` is local and costs no network call to rule out.

    A dot alone is NOT enough to conclude "cloud" — plenty of legitimate local
    checkpoints carry one (``Qwen3.5-35B-A3B``). This only says "worth asking
    the catalog"; the answer comes from the catalog itself.
    """
    if not model_id or "." not in model_id:
        return False
    return not any(mr.model_id == model_id for mr in MODELS.values())


def is_cloud_model_with_catalog(
    model_id: Optional[str], base_url: Optional[str] = None
) -> bool:
    """Classify a model even before this process has read Lemonade's catalog.

    Built-in, known-cloud and known-local ids incur no request. Ambiguous ids
    read the catalog once and fail loudly if it is unavailable rather than
    silently taking a gateway model down a local hardware path.
    """
    if cloud_model_provider(model_id) or is_cloud_model(model_id):
        return True
    # A user-added model is local by declaration even when its id contains a
    # dot. Do not ask a stopped Lemonade server to classify it as a gateway
    # model; callers must retain the normal local startup/setup path.
    if not may_be_cloud_model(model_id) or find_model_requirement(model_id) is not None:
        return False
    return LemonadeClient(base_url=base_url, verbose=False)._is_cloud_model(model_id)


def is_tool_calling_model(model_id: Optional[str]) -> bool:
    """Return True if model_id supports native OpenAI tool_calls via Lemonade.

    Defaults to True for unknown GGUF models — Tier 0 empirical testing showed
    every Lemonade GGUF variant returns tool_calls when tools=[] is passed and
    the embedded-JSON system prompt is NOT present.
    """
    if not model_id:
        return False
    for mr in MODELS.values():
        if _model_ids_match(mr.model_id, model_id):
            return mr.tool_calling
    cloud = _CLOUD_MODELS.get(model_id)
    if cloud is not None:
        # A label is authoritative; without one, what a probe learned decides.
        if cloud["tool_calling"]:
            return True
        return bool(learned_tool_calling(model_id))
    from gaia.llm.custom_models import find_custom_model

    added = find_custom_model(model_id)
    if added is not None:
        # An FLM server 500s on a tools payload for a model without tool support.
        return bool(added.get("tool_calling", True))
    return True  # Unknown GGUF: optimistic default per Tier 0 findings


def uses_native_tool_calls(model_id: Optional[str]) -> bool:
    """Whether an agent should hand *model_id* its tools as ``tools=`` schemas.

    Local models and catalog-labelled cloud models: whenever they take tools.
    Any other cloud model starts each session on the in-text format (~12K
    fewer tokens per call, calls batched in a plan); an agent moves it to
    native calls for that session only if it writes its own tool-call markup.
    Gateway Claude always gets ``tools=``: its Anthropic route takes native
    calls and caches the schemas, and on the text format it invents results.
    """
    from gaia.llm.gateway import gateway_claude_upstream_id

    if gateway_claude_upstream_id(model_id):
        return True
    if not is_tool_calling_model(model_id):
        return False
    cloud = _CLOUD_MODELS.get(model_id)
    if cloud is not None and cloud["tool_calling"]:
        return True
    # A gateway id is cloud before this process has read the catalog, too.
    if cloud is None and cloud_model_provider(model_id) is None:
        return True
    return False


def _usage_dict(usage: Any) -> Dict[str, Any]:
    """The SDK's usage object as a plain dict, nested details included.

    ``model_dump`` where the SDK offers it, attribute reads otherwise, so a
    provider that returns a shape the SDK does not model (Fireworks' cached and
    reasoning counts live in nested ``*_details`` objects) still survives the
    trip to the caller.
    """
    if hasattr(usage, "model_dump"):
        return usage.model_dump(exclude_none=True)
    out: Dict[str, Any] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = getattr(usage, key, None)
        if value is not None:
            out[key] = value
    for key in ("prompt_tokens_details", "completion_tokens_details"):
        details = getattr(usage, key, None)
        if details is None:
            continue
        if hasattr(details, "model_dump"):
            out[key] = details.model_dump(exclude_none=True)
        else:
            out[key] = {k: v for k, v in vars(details).items() if not k.startswith("_")}
    return out


def _tool_call_deltas(delta: Any) -> Optional[List[Dict[str, Any]]]:
    """Plain-dict form of one streamed frame's ``tool_calls``, or ``None``.

    Only a real sequence is unpacked — the OpenAI SDK hands back pydantic models
    here, and a test double's auto-created attribute would otherwise reach the
    accumulator as a fragment it cannot read.
    """
    raw = getattr(delta, "tool_calls", None)
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    return [tc.model_dump() if hasattr(tc, "model_dump") else dict(tc) for tc in raw]


def _chunk_carries_output(chunk: Any) -> bool:
    """Whether a converted stream chunk hands the caller anything to show or
    act on: answer text, reasoning, a tool-call fragment, or completion text.

    A role-only opening frame or a usage frame does not, so a stream that dies
    after only those can still be retried without duplicating output.
    """
    if not isinstance(chunk, dict):
        return True
    for choice in chunk.get("choices") or ():
        if not isinstance(choice, dict):
            return True
        if choice.get("text"):
            return True
        delta = choice.get("delta") or {}
        if not isinstance(delta, dict):
            return True
        if (
            delta.get("content")
            or delta.get("reasoning_content")
            or delta.get("tool_calls")
        ):
            return True
    return False


def _validate_profile_model_registry() -> None:
    """Fail loudly at import time if AGENT_PROFILES references an undeclared model."""
    for agent_name, profile in AGENT_PROFILES.items():
        for key in profile.models:
            if key not in MODELS:
                raise ValueError(
                    f"AGENT_PROFILES['{agent_name}'] references model key '{key}' "
                    f"which is not declared in MODELS. Add it or fix the typo."
                )
            mr = MODELS[key]
            if mr.tool_calling is None:
                raise ValueError(
                    f"AGENT_PROFILES['{agent_name}'] -> MODELS['{key}'].tool_calling "
                    f"is None. Set explicitly to True or False."
                )


_validate_profile_model_registry()


def backend_crash_remedy(model: str) -> str:
    """What to do when Lemonade is up but llama-server dies loading ``model``."""
    return (
        f"Lemonade is running, but llama.cpp exited while loading '{model}'. "
        "On an AMD Radeon GPU with the Vulkan backend, a possible cause is "
        "llama.cpp's cooperative-matrix crash: start Lemonade with "
        "GGML_VK_DISABLE_COOPMAT=1 (every model then runs slower). Otherwise, "
        "Lemonade's server log has "
        "llama-server's own output."
    )


def _embedder_on_cpu_remedy(model: str) -> str:
    """What to do when the embedder GAIA moved off ROCm fails on the CPU."""
    return (
        f"GAIA loads '{model}' on llama.cpp's CPU backend because llama.cpp "
        "uses ROCm here, where the chat and embedding models together can hold "
        "the GPU at 100% (a known amdgpu driver issue). Lemonade's server log "
        "has llama-server's own output; see "
        "https://amd-gaia.ai/docs/reference/troubleshooting."
    )


#: Longest a model pull may send nothing. Lemonade is silent while it hashes a
#: finished file (~2.5 min for the 22 GB Qwen3.6, ~9 min for 82 GB), and a
#: client that hangs up then cancels the rest of the pull.
PULL_IDLE_TIMEOUT_S = 30 * 60


def _chosen_backend_hint(backend: Optional[str]) -> str:
    """How to undo the user's backend choice, appended to a failed load."""
    if not backend:
        return ""
    from gaia.config import GaiaConfig

    if backend.lower() in GaiaConfig.TESTED_LLAMACPP_BACKENDS:
        # Already the tested backend: sending the user back to it goes in a circle.
        return (
            f" GAIA ran llama.cpp on {backend}, the GPU backend it has tested, "
            "and it couldn't load this model. Pick a smaller model in Settings → "
            "Models → Model provider, or update your graphics driver."
        )
    return (
        f" GAIA asked for llama.cpp's {backend} backend, which GAIA hasn't "
        "tested, as set in Settings → Advanced → Model server (llamacpp_backend "
        "in ~/.gaia/config.json). Choose Vulkan there, the GPU backend GAIA has "
        "tested."
    )


def _untested_engine_hint(
    recipe: Optional[str], model_name: Optional[str] = None
) -> str:
    """Names an engine GAIA hasn't tested, appended to a failed load on it.

    A model GAIA's evals cover is tested on its own engine (Qwen4 on Loom),
    so its failure names no engine.
    """
    from gaia.llm.backend_support import TESTED_CHAT_RECIPES

    if not recipe or recipe.lower() in TESTED_CHAT_RECIPES or recipe == CLOUD_RECIPE:
        return ""
    if any(_model_ids_match(m, model_name) for m in VERIFIED_MODELS):
        return ""
    return (
        f" This model runs on Lemonade's {recipe} backend, which GAIA hasn't "
        "tested (it is offered under Settings → Advanced → Model server → "
        "Experimental backends). Choose a model on llama.cpp or FastFlowLM, "
        "the backends GAIA has tested."
    )


def _untested_tool_call_hint(recipe: Optional[str]) -> str:
    """Names an untested engine or llama.cpp backend when a tool-call request fails."""
    from gaia.llm.backend_support import (
        TESTED_CHAT_RECIPES,
        llamacpp_backend_untested,
    )

    if recipe and recipe.lower() not in TESTED_CHAT_RECIPES and recipe != CLOUD_RECIPE:
        return (
            f" (running on Lemonade's {recipe} backend, which GAIA hasn't tested "
            "for tool calling)"
        )
    # Only a llama.cpp model runs on the saved llama.cpp backend; FLM and cloud don't.
    if (recipe or "").lower() != "llamacpp":
        return ""
    llamacpp_backend = preferred_llamacpp_backend()
    if llamacpp_backend and llamacpp_backend_untested(llamacpp_backend):
        return (
            f" (running on llama.cpp's {llamacpp_backend} backend, which GAIA hasn't "
            "tested for tool calling)"
        )
    return ""


class LemonadeClientError(Exception):
    """Base exception for Lemonade client errors."""

    #: HTTP status of the reply that raised it, when there was one.
    http_status: Optional[int] = None


class CloudProbeStopped(LemonadeClientError):
    """The user pressed Stop during a probe: it proved nothing about the model."""


ToolCallingProbeStopped = CloudProbeStopped


class LemonadeAuthError(LemonadeClientError):
    """Lemonade refused GAIA's API key: 401 (wrong or missing), or a 403
    ``admin_required`` (the request needs the server's admin key)."""


class AdminKeyRequiredError(LemonadeAuthError):
    """Lemonade's 403 ``admin_required``: only its admin key may send these load options."""


class ModelListShapeError(LemonadeClientError):
    """The server answered ``/models``, but not with a list of model objects."""


class LemonadeUnresponsiveError(LemonadeClientError):
    """Lemonade accepted the connection but sent no answer before the read
    timeout: it is up and busy (often loading a model), or stuck — not down."""


class LemonadeServerDownError(LemonadeClientError):
    """Nothing accepts a connection at the Lemonade address.

    Every request goes through that server, cloud models included, so the
    cloud provider was never reached and retrying it cannot help.
    """

    def __init__(
        self,
        endpoint: Optional[str] = None,
        provider: Optional[str] = None,
        message: Optional[str] = None,
    ):
        self.endpoint = endpoint
        self.provider = provider
        if message is None:
            host = (endpoint or "").rsplit(":", 1)[0].strip("[]").lower()
            local = not endpoint or host in ("localhost", "127.0.0.1", "::1")
            server = "The local model server" if local else "The model server"
            where = f" at {endpoint}" if endpoint else ""
            reached = f", so the message never reached {provider}" if provider else ""
            message = (
                f"{server}{where} isn't answering{reached}. Start the model "
                "server, then send the message again."
            )
        super().__init__(message)


class GaiaLemonadeNotAnsweringError(LemonadeClientError):
    """GAIA's own server is up but not answering yet; the daemon left it be."""


class GaiaLemonadeStartError(LemonadeClientError):
    """The daemon tried to start GAIA's own server and could not.

    Sending the request again repeats the same failed start, so this is not
    a transient failure: the install needs repairing. ``reason`` is what the
    daemon said went wrong; ``log_file`` is the daemon log with the rest.
    """

    def __init__(self, message: str, reason: str, log_file: Path):
        super().__init__(message)
        self.reason = reason
        self.log_file = log_file


#: Why GAIA's model server last failed to start, until one answers again.
_ENGINE_START_FAILURE: Optional[str] = None


def remember_engine_start_failure(reason: Optional[str]) -> None:
    """Record why the model server could not be started; None clears it.

    The next model call then fails at once with that reason instead of
    polling a server that is not there.
    """
    global _ENGINE_START_FAILURE  # pylint: disable=global-statement
    _ENGINE_START_FAILURE = reason


def engine_start_failure() -> Optional[str]:
    """The reason the model server last failed to start, or None."""
    return _ENGINE_START_FAILURE


class CloudModelUnavailableError(LemonadeClientError):
    """A cloud provider answered 404 for the requested model.

    The model is not deployed, was renamed, or the account has no access to it.
    Distinct from an auth failure (401/403), which says nothing about the model.
    """

    def __init__(
        self,
        message: str,
        model_id: Optional[str] = None,
        provider: Optional[str] = None,
    ):
        super().__init__(message)
        self.model_id = model_id
        self.provider = provider
        self.status = 404


class CloudContextOverflowError(LemonadeClientError):
    """A cloud provider refused the request as longer than the model's window.

    The message is fixed (never the provider's body) and names "maximum context
    length", so :func:`is_context_overflow_error` matches it after any wrapping.
    """

    def __init__(self, status: Optional[int]):
        super().__init__(
            f"The conversation is too long for the cloud model (HTTP {status}): "
            "the prompt exceeds the model's maximum context length. Start a "
            "fresh task, or ask about less at once."
        )
        self.status = status


class CloudContentFilteredError(LemonadeClientError):
    """A cloud provider's content filter refused the request.

    Gateways in front of Azure OpenAI answer this with a 403, the same status
    as a denied key, so it must not be reported as an access problem.
    """

    def __init__(self, status: Optional[int], provider_label: str, jailbreak: bool):
        verdict = " as a possible jailbreak" if jailbreak else ""
        super().__init__(
            f"{provider_label}'s content filter blocked this request{verdict} "
            f"(HTTP {status}), so the model never saw it. Your key and model "
            "access are fine; reconnecting won't help. Reword the message, "
            "especially any part that tells the model exactly how to reply, "
            "or switch to another model."
        )
        self.status = status
        self.jailbreak = jailbreak


class CloudProviderDisconnectedError(LemonadeClientError):
    """GAIA's Lemonade lost a cloud provider (a restart) and could not get it back.

    The 404 it answered says nothing about the model, so it is not reported as one.
    """

    def __init__(self, provider: str, model_id: Optional[str], reason: str):
        from gaia.llm.inference_location import provider_phrase

        where = provider_phrase(provider)
        super().__init__(
            f"GAIA's AI engine lost its connection to {where} (it may have "
            f"restarted), and {reason}. Reconnect {where} {TUI_PROVIDER_SETTINGS}, "
            "then send your message again."
        )
        self.provider = provider
        self.model_id = model_id


class CloudProviderUnreachableError(LemonadeClientError):
    """GAIA's Lemonade holds the provider's key but found no models on it, so the
    404 is its own: it could not reach the provider, or the key was refused."""

    def __init__(self, provider: str, model_id: Optional[str]):
        from gaia.llm.inference_location import provider_phrase

        where = provider_phrase(provider)
        super().__init__(
            f"GAIA's AI engine couldn't get the list of models from {where}, so "
            "this message wasn't sent. Check your internet connection, then send "
            f"it again. If you are online, check the {where} key "
            f"{TUI_PROVIDER_SETTINGS}."
        )
        self.provider = provider
        self.model_id = model_id


def describe_version_refusal(
    found_version: Optional[str], min_version: str, url: Optional[str] = None
) -> str:
    """Why a Lemonade reporting *found_version* is refused, naming what it said."""
    server = (
        f"Lemonade Server at {redact_url_userinfo(url)}" if url else "Lemonade Server"
    )
    if not found_version:
        return (
            f"{server} reports no version, so GAIA cannot confirm it is "
            f"v{min_version} or newer."
        )
    if parse_version(found_version) is None:
        return (
            f"{server} reports version {found_version!r}, which GAIA cannot "
            f"read, so it cannot confirm it is v{min_version} or newer."
        )
    return (
        f"{server} is v{found_version}, older than v{min_version}, the oldest "
        "version GAIA supports."
    )


class LemonadeVersionError(LemonadeClientError):
    """Raised when Lemonade Server is older than GAIA supports, or reports no
    version GAIA can read."""

    def __init__(
        self,
        found_version: Optional[str],
        min_version: str,
        remedy: str,
        url: Optional[str] = None,
    ):
        self.found_version = found_version
        self.min_version = min_version
        super().__init__(
            f"{describe_version_refusal(found_version, min_version, url)} {remedy}"
        )


def check_lemonade_version(
    found_version: Optional[str], base_url: Optional[str] = None
) -> None:
    """Refuse a server below ``LEMONADE_MIN_VERSION`` or one with no readable version.

    Every supported Lemonade reports its version on ``/health``; CalVer
    development builds (``2026.44.1~3.abc1234``) compare by their release.

    Raises:
        LemonadeVersionError: Named both versions, or what the server reported.
    """
    from gaia.version import LEMONADE_MIN_VERSION

    found = parse_version(found_version)
    if found is not None and found >= parse_version(LEMONADE_MIN_VERSION):
        return
    raise LemonadeVersionError(
        found_version,
        LEMONADE_MIN_VERSION,
        describe_upgrade_hint(base_url),
        url=base_url,
    )


class ModelDownloadCancelledError(LemonadeClientError):
    """Raised when a model download is cancelled by user."""


class InsufficientDiskSpaceError(LemonadeClientError):
    """Raised when there's not enough disk space for model download."""


class EngineBackendError(LemonadeClientError):
    """Lemonade could not install the engine a model runs on, before its download."""


class InsufficientMemoryError(LemonadeClientError):
    """Raised instead of a load that would run this machine out of memory."""


class LoadedModelMissingError(LemonadeClientError):
    """A load returned, but ``/health`` does not list the model it loaded."""


class ContextReloadUnverifiedError(LemonadeClientError):
    """Reloads at a larger ``ctx_size`` keep reporting a smaller window."""


#: Said when a reply stream turned into noise (``degenerate_output``).
OUTPUT_CORRUPTED_MESSAGE = (
    "The model's answer came back corrupted, so GAIA stopped it. "
    "Send your message again."
)


class ModelOutputCorruptedError(LemonadeClientError):
    """A streamed reply turned into noise and was stopped before it was shown."""

    def __init__(self, message: str = OUTPUT_CORRUPTED_MESSAGE):
        super().__init__(message)


class UsersServerUnchangedError(LemonadeClientError):
    """A request would change the setup of the user's own Lemonade Server.

    Raised before anything is sent, in saved ``external`` mode only.
    """


def _cloud_error_status(error: "openai.APIError") -> Optional[int]:
    """Read numeric status fields; never interpret or display upstream text."""
    status = getattr(error, "status_code", None)
    if (
        isinstance(status, int)
        and not isinstance(status, bool)
        and 400 <= status <= 599
    ):
        return status
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        envelope = body.get("error", body)
        if isinstance(envelope, dict):
            details = envelope.get("details")
            # Lemonade's mid-stream error frame puts status_code on the
            # envelope itself; its HTTP error body nests it under details.
            candidates = [envelope.get("status_code")]
            if isinstance(details, dict):
                candidates.insert(0, details.get("status_code"))
            for status in candidates:
                if (
                    isinstance(status, int)
                    and not isinstance(status, bool)
                    and 400 <= status <= 599
                ):
                    return status
    return None


#: Where a user adds funds, for cloud providers whose billing page is known.
_CLOUD_BILLING = {"fireworks": ("Fireworks AI", "https://fireworks.ai/account/billing")}


def _endpoint_label(base_url: Optional[str]) -> Optional[str]:
    """``host:port`` of *base_url* for an error message; never credentials or query."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(base_url or "")
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host:
        return None
    if ":" in host:
        host = f"[{host}]"
    return f"{host}:{port}" if port else host


#: Provider error codes/types meaning the prompt outgrew the model's window
#: (OpenAI-compatible gateways and vLLM; Anthropic's 413 type).
_OVERFLOW_ERROR_CODES = frozenset({"context_length_exceeded", "request_too_large"})
#: Most of an error body read for classification; a real one is under 1 KB.
_MAX_ERROR_BODY_CHARS = 16384


def _error_body_fields(node: Any, depth: int = 0) -> Iterator[Tuple[str, str]]:
    """``("code", value)`` and ``("message", text)`` pairs from an error body.

    Walks the shapes providers and Lemonade use: ``{"error": {...}}``,
    Anthropic's ``{"type": "error", "error": {...}}`` and Lemonade's
    ``details.response`` wrapping of the upstream body. Other fields (an echoed
    request, ``param``) are never read.
    """
    if depth > 8:
        return
    if isinstance(node, str):
        text = node[:_MAX_ERROR_BODY_CHARS]
        if text.lstrip().startswith("{"):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                yield from _error_body_fields(parsed, depth + 1)
                return
        yield ("message", text)
        return
    if not isinstance(node, dict):
        return
    for key in ("code", "type"):
        value = node.get(key)
        if isinstance(value, str):
            yield ("code", value)
    if isinstance(node.get("message"), str):
        yield from _error_body_fields(node["message"], depth + 1)
    for key in ("error", "details", "response"):
        if key in node:
            yield from _error_body_fields(node[key], depth + 1)


def is_provider_context_overflow(status: Optional[int], body: Any) -> bool:
    """Whether a provider's HTTP *status* and error *body* say the prompt is too long.

    Only a 400 or 413 counts, and only the error's code, type and message are
    read (see :func:`_error_body_fields`); *body* may be the text, parsed JSON,
    or an SDK exception's ``.body``. Any 413 is too large by definition.
    """
    if status == 413:
        return True
    if status != 400 or body is None:
        return False
    if isinstance(body, bytes):
        body = body[:_MAX_ERROR_BODY_CHARS].decode("utf-8", errors="replace")
    for kind, value in _error_body_fields(body):
        lowered = value.lower()
        if kind == "code" and lowered in _OVERFLOW_ERROR_CODES:
            return True
        if kind == "message" and any(p in lowered for p in CONTEXT_OVERFLOW_PHRASES):
            return True
    return False


#: Wording of a content-filter refusal (Azure OpenAI and gateways that relay it).
_CONTENT_FILTER_PHRASES = (
    "content_filter",
    "content filtering",
    "content management policy",
    "responsibleaipolicyviolation",
)


def provider_content_filter_verdict(body: Any) -> Optional[str]:
    """``"jailbreak"`` or ``"filtered"`` when *body* is a content-filter refusal.

    Only the error's code, type and message are read (:func:`_error_body_fields`).
    """
    if body is None:
        return None
    if isinstance(body, bytes):
        body = body[:_MAX_ERROR_BODY_CHARS].decode("utf-8", errors="replace")
    filtered = False
    for _kind, value in _error_body_fields(body):
        lowered = value.lower()
        if any(phrase in lowered for phrase in _CONTENT_FILTER_PHRASES):
            if "jailbreak" in lowered:
                return "jailbreak"
            filtered = True
    return "filtered" if filtered else None


#: How providers say an account has no credit left behind a status that also means
#: something else: OpenAI's 429 codes, Anthropic's 400 message. Never match "exceeded
#: your current quota": Gemini says it for a per-minute limit too.
_NO_CREDIT_PHRASES = (
    "insufficient_quota",
    "credit_balance_exhausted",
    "spend_limit_exceeded",
    "usage_limit_exceeded",
    "credit balance is too low",
)


def provider_out_of_credit(status: Optional[int], body: Any) -> bool:
    """Whether a provider's 400 or 429 means the account is out of credit."""
    return status in {400, 429} and any(
        phrase in value.lower()
        for _kind, value in _error_body_fields(body)
        for phrase in _NO_CREDIT_PHRASES
    )


def _provider_key_missing(body: Any) -> bool:
    """The model server says it holds no key for the cloud provider."""
    return any(
        kind == "message" and "no api key for cloud provider" in value.lower()
        for kind, value in _error_body_fields(body)
    )


#: Said when the model server's own key check refuses GAIA, not a provider.
OWN_KEY_REFUSED = (
    "GAIA's model server refused GAIA's access key (HTTP 401), so the request "
    "never reached the cloud provider. The server was most likely restarted "
    "with a new key: restart GAIA so it picks the new one up. If you set "
    "LEMONADE_API_KEY yourself, update it to the server's current key."
)


#: Said when a server with its own admin key refuses GAIA's llama.cpp flags.
ADMIN_KEY_REQUIRED = (
    "Lemonade Server refused the llama.cpp settings GAIA starts models with "
    "(HTTP 403, admin_required). The server has a separate admin key "
    "(LEMONADE_ADMIN_API_KEY), and only that key may set them. Set GAIA's "
    "LEMONADE_API_KEY to the server's admin key, which also works for every "
    "other request. See https://lemonade-server.ai/docs/guide/configuration/"
    "#admin-api-key"
)


def _admin_key_required(status: int, body: str) -> bool:
    """Lemonade 2026.49+ answers backend args without its admin key this way."""
    return status == 403 and any(
        kind == "code" and value == "admin_required"
        for kind, value in _error_body_fields(body)
    )


def _own_key_refused(body: Any) -> bool:
    """The model server's key check answered a 401, not a provider behind it.

    Lemonade's own refusal is a bare string (``{"error": "Invalid or missing
    API key"}``); a provider error it forwards is a structured object.
    """
    if isinstance(body, dict):
        body = body.get("error")
    return isinstance(body, str)


def _cloud_request_error(
    status: Optional[int],
    provider: Optional[str] = None,
    reason: Optional[str] = None,
    model: Optional[str] = None,
    endpoint: Optional[str] = None,
    body: Any = None,
) -> LemonadeClientError:
    """Actionable cloud failures without reflecting provider response bodies.

    *reason* is the retry classifier's verdict (``gaia.llm.retry``); it tells a
    status-less hop failure apart from an unexplained one. *endpoint* is the
    ``host:port`` the request went to (:func:`_endpoint_label`). *body* is the
    provider's error body, read only to classify the failure.
    """
    if is_provider_context_overflow(status, body):
        return CloudContextOverflowError(status)
    if provider and _provider_key_missing(body):
        return CloudProviderDisconnectedError(
            provider, model, "it holds no key for it now"
        )
    filtered = provider_content_filter_verdict(body) if status in {400, 403} else None
    if filtered:
        label = _CLOUD_BILLING.get(provider or "", (None,))[0]
        if provider == "amd":
            label = "The AMD LLM Gateway"
        return CloudContentFilteredError(
            status, label or "The cloud provider", filtered == "jailbreak"
        )
    if status in {401, 403}:
        return LemonadeAuthError(
            f"Cloud authentication or access was denied (HTTP {status}). "
            f"{TUI_PROVIDER_AUTH_HINT}"
        )
    if status == 404:
        return CloudModelUnavailableError(
            "The selected cloud model is unavailable (HTTP 404). It may need "
            "deployment or access for your account. "
            f"{TUI_CLOUD_MODEL_CHOICE_HINT}",
            model_id=model,
            provider=provider,
        )
    out_of_credit = provider_out_of_credit(status, body)
    if status == 429 and not out_of_credit:
        return LemonadeClientError(
            "Cloud rate limit reached (HTTP 429). Wait before retrying; "
            "check your provider's usage limits and account "
            f"{TUI_PROVIDER_SETTINGS}."
        )
    if status in {402, 412} or out_of_credit:
        # Fireworks answers a suspended or over-limit account with 412.
        name, billing = _CLOUD_BILLING.get(
            provider or "",
            (f"The {provider} provider" if provider else "The cloud provider", None),
        )
        where = f"at {billing}" if billing else "in your provider's billing console"
        return LemonadeClientError(
            f"{name} refused the request (HTTP {status}): the account may be "
            "suspended, out of credit, or over its spending limit. Retrying will "
            f"not help. Add funds or raise the limit {where}, then send your "
            "message again, or switch to a local model "
            f"{TUI_PROVIDER_SETTINGS} to keep working now."
        )
    label = _CLOUD_BILLING.get(provider or "", (provider,))[0]
    noun = f"{label} cloud request" if label else "cloud request"
    via = f" through {endpoint}" if endpoint else ""
    server = f"the server at {endpoint}" if endpoint else "the model server"
    if status is None:
        if reason == "upstream timeout":
            return LemonadeClientError(
                f"The cloud model did not answer within the time limit of {server}. "
                "Send your message again; if it keeps happening the provider "
                "is overloaded, so wait a few minutes or pick another model."
            )
        if reason in ("connection dropped", "upstream failure"):
            return LemonadeClientError(
                "The cloud provider dropped the connection before the model "
                f"finished answering (the {noun}{via}); no error code came "
                "back. This is usually momentary, so send your message again."
            )
        return LemonadeClientError(
            f"The {noun}{via} failed without an error code. Send your message "
            "again; if it fails the same way, check that the server is "
            f"reachable and the provider connection {TUI_PROVIDER_SETTINGS}."
        )
    return LemonadeClientError(
        f"The {noun}{via} failed (HTTP {status}). Check that the server is "
        "reachable, and the provider connection and selected model "
        f"{TUI_PROVIDER_SETTINGS}."
    )


# Phrases indicating a backend rejected a request because the prompt plus
# conversation history exceeded the loaded model's context window.
# Case-insensitive; matched against the backend's own error message once
# extracted from a Lemonade error envelope (see ``is_context_overflow_error``
# below). A new backend's overflow wording only needs a new entry here, not
# a new classification branch (#2513: FastFlowLM's "Max length reached!"
# matched none of the original llama.cpp-only phrasings, so the agent's
# trim-and-retry recovery never engaged on NPU).
CONTEXT_OVERFLOW_PHRASES = (
    "exceed_context_size",
    "exceeds the available context size",
    "got too long",
    "max length reached",
    # Cloud providers: OpenAI-compatible gateways, vLLM and Fireworks; Anthropic.
    "context_length_exceeded",
    "maximum context length",
    "prompt is too long",
)

#: llama.cpp's words when a decode step found no free cell in the KV cache. It
#: fails every request running at that moment, and with ``--kv-unified`` one
#: request alone always fits (a full slot stops with ``finish_reason=length``),
#: so this means requests running together outgrew the shared pool — not that
#: any one conversation is too long. It clears once the other request ends.
KV_CACHE_SHARED_PHRASES = (
    "context size has been exceeded",
    "failed to find free space in the kv cache",
)


def is_kv_cache_shared_error(error_text: str) -> bool:
    """Whether *error_text* is the KV pool running out under concurrent
    requests (:data:`KV_CACHE_SHARED_PHRASES`), not a context overflow."""
    if not error_text:
        return False
    message = _extract_backend_error_message(error_text)
    haystack = (message or error_text).lower()
    return any(phrase in haystack for phrase in KV_CACHE_SHARED_PHRASES)


def _extract_backend_error_message(error_text: str) -> Optional[str]:
    """Pull the backend's own ``message`` out of a Lemonade JSON error
    envelope embedded in *error_text*, preferring the nested
    ``details.response.error`` shape used for backend-wrapped failures
    (e.g. FastFlowLM) over the outer envelope. Returns ``None`` when no
    envelope can be located/parsed so the caller falls back to scanning
    the raw text.
    """
    start = error_text.find("{")
    if start == -1:
        return None
    try:
        payload = json.loads(error_text[start:])
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    err = payload.get("error")
    if not isinstance(err, dict):
        return None
    nested = None
    details = err.get("details")
    if isinstance(details, dict):
        response = details.get("response")
        if isinstance(response, dict):
            nested = response.get("error")
    source = nested if isinstance(nested, dict) else err
    message = source.get("message")
    return str(message) if message else None


def is_context_overflow_error(error_text: str) -> bool:
    """Classify a stringified backend error as context overflow.

    Structure first, text second: when *error_text* embeds a Lemonade JSON
    error envelope, phrase-matching runs against just that envelope's own
    message — so unrelated text elsewhere (e.g. an echoed request body)
    can't produce a false positive. Falls back to scanning the raw text
    when no envelope can be parsed, which keeps non-JSON backend phrasings
    working. Shared by the agent loop's streaming and non-streaming retry
    paths so every backend benefits from one classifier (#2513).
    """
    if not error_text:
        return False
    message = _extract_backend_error_message(error_text)
    haystack = (message or error_text).lower()
    return any(phrase in haystack for phrase in CONTEXT_OVERFLOW_PHRASES)


@dataclass
class DownloadTask:
    """Represents an ongoing model download."""

    model_name: str
    size_gb: float = 0.0
    start_time: float = field(default_factory=time.time)
    cancel_event: Event = field(default_factory=Event)
    progress_percent: float = 0.0

    def cancel(self):
        """Cancel this download."""
        self.cancel_event.set()

    def is_cancelled(self) -> bool:
        """Check if download was cancelled."""
        return self.cancel_event.is_set()


def _supports_unicode() -> bool:
    """
    Check if the terminal supports Unicode output.

    Returns:
        True if UTF-8 encoding is supported, False otherwise
    """
    try:
        # Check stdout encoding
        encoding = sys.stdout.encoding
        if encoding and "utf" in encoding.lower():
            return True
        # Try encoding a test emoji
        "✓".encode(encoding or "utf-8")
        return True
    except (UnicodeEncodeError, AttributeError, LookupError):
        return False


# Cache unicode support check
_UNICODE_SUPPORTED = _supports_unicode()


def _emoji(unicode_char: str, ascii_fallback: str) -> str:
    """
    Return emoji if terminal supports unicode, otherwise ASCII fallback.

    Args:
        unicode_char: Unicode emoji character
        ascii_fallback: ASCII fallback string

    Returns:
        Unicode emoji or ASCII fallback

    Examples:
        _emoji("✅", "[OK]")    # Returns "✅" or "[OK]"
        _emoji("❌", "[X]")     # Returns "❌" or "[X]"
        _emoji("📥", "[DL]")    # Returns "📥" or "[DL]"
    """
    return unicode_char if _UNICODE_SUPPORTED else ascii_fallback


def _prompt_user_for_download(
    model_name: str, size_gb: float, estimated_minutes: int
) -> bool:
    """
    Prompt user for confirmation before downloading a large model.

    Args:
        model_name: Name of the model to download
        size_gb: Size in gigabytes
        estimated_minutes: Estimated download time in minutes

    Returns:
        True if user confirms, False otherwise
    """
    # Check if we're in an interactive terminal
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        # Non-interactive environment - auto-approve
        return True

    print("\n" + "=" * 60)
    print(f"{_emoji('📥', '[DOWNLOAD]')} Model Download Required")
    print("=" * 60)
    print(f"Model: {model_name}")
    print(f"Size: {size_gb:.1f} GB")
    print(f"Estimated time: ~{estimated_minutes} minutes (@ 100Mbps)")
    print("=" * 60)

    while True:
        response = input("Download this model? [Y/n]: ").strip().lower()
        if response in ("", "y", "yes"):
            return True
        elif response in ("n", "no"):
            return False
        else:
            print("Please enter 'y' or 'n'")


def _prompt_user_for_repair(model_name: str) -> bool:
    """
    Prompt user for confirmation before deleting and re-downloading a corrupt model.

    Args:
        model_name: Name of the model to repair

    Returns:
        True if user confirms, False otherwise
    """
    # Check if we're in an interactive terminal
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        # Non-interactive environment - auto-approve
        return True

    # Try to use rich for nice formatting, fall back to plain text
    try:
        from rich.console import Console
        from rich.panel import Panel
        from rich.table import Table

        console = Console()
        console.print()

        # Create info table
        table = Table(show_header=False, box=None, padding=(0, 1))
        table.add_column(style="dim")
        table.add_column()
        table.add_row("Model:", model_name)
        table.add_row(
            "Status:", "[yellow]Download incomplete or files corrupted[/yellow]"
        )
        table.add_row(
            "Action:",
            "[green]Resume download (Lemonade will continue where it left off)[/green]",
        )
        table.add_row(
            "",
            "[dim]To force redownload from scratch, use: [cyan]gaia init --force-models[/cyan][/dim]",
        )

        console.print(
            Panel(
                table,
                title="[bold yellow]⚠️  Incomplete Model Download Detected[/bold yellow]",
                border_style="yellow",
            )
        )
        console.print()

        while True:
            response = input("Resume download? [Y/n]: ").strip().lower()
            if response in ("", "y", "yes"):
                console.print("[green]✓[/green] Resuming download...")
                return True
            elif response in ("n", "no"):
                console.print("[dim]Cancelled.[/dim]")
                return False
            else:
                console.print("[dim]Please enter 'y' or 'n'[/dim]")

    except ImportError:
        # Fall back to plain text formatting
        print("\n" + "=" * 60)
        print(f"{_emoji('⚠️', '[WARNING]')} Incomplete Model Download Detected")
        print("=" * 60)
        print(f"Model: {model_name}")
        print("Status: Download incomplete or files corrupted")
        print("Action: Resume download (Lemonade will continue where it left off)")
        print()
        print("To force redownload from scratch, use: gaia init --force-models")
        print("=" * 60)

        while True:
            response = input("Resume download? [Y/n]: ").strip().lower()
            if response in ("", "y", "yes"):
                return True
            elif response in ("n", "no"):
                return False
            else:
                print("Please enter 'y' or 'n'")


def _prompt_user_for_delete(model_name: str) -> bool:
    """
    Prompt user for confirmation to delete a model and re-download from scratch.

    Args:
        model_name: Name of the model to delete

    Returns:
        True if user confirms, False if user declines
    """
    # Check if we're in an interactive terminal — mirror the guard on
    # _prompt_user_for_download / _prompt_user_for_repair. Without it this
    # would call input() in a non-interactive backend (FastAPI lifespan
    # threadpool, no TTY) and raise EOFError, dead-ending first boot (#1293).
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        # Non-interactive environment - auto-proceed with the recovery.
        return True

    # Get model storage paths
    if sys.platform == "win32":
        lemonade_cache = os.path.expandvars("%LOCALAPPDATA%\\lemonade\\")
        hf_cache = os.path.expandvars("%USERPROFILE%\\.cache\\huggingface\\hub\\")
    else:
        lemonade_cache = os.path.expanduser("~/.local/share/lemonade/")
        hf_cache = os.path.expanduser("~/.cache/huggingface/hub/")

    try:
        from rich.console import Console
        from rich.panel import Panel
        from rich.table import Table

        console = Console()
        console.print()

        table = Table(show_header=False, box=None, padding=(0, 1))
        table.add_column(style="dim")
        table.add_column()
        table.add_row("Model:", f"[cyan]{model_name}[/cyan]")
        table.add_row(
            "Status:", "[yellow]Resume failed, files may be corrupted[/yellow]"
        )
        table.add_row("Action:", "[red]Delete model and download fresh[/red]")
        table.add_row("", "")
        table.add_row("Storage:", f"[dim]{lemonade_cache}[/dim]")
        table.add_row("", f"[dim]{hf_cache}[/dim]")

        console.print(
            Panel(
                table,
                title="[bold yellow]⚠️  Delete and Re-download?[/bold yellow]",
                border_style="yellow",
            )
        )

        while True:
            response = (
                input("Delete and re-download from scratch? [y/N]: ").strip().lower()
            )
            if response in ("y", "yes"):
                console.print("[green]✓[/green] Deleting and re-downloading...")
                return True
            elif response in ("", "n", "no"):
                console.print("[dim]Cancelled.[/dim]")
                return False
            else:
                console.print("[dim]Please enter 'y' or 'n'[/dim]")

    except ImportError:
        print("\n" + "=" * 60)
        print(f"{_emoji('⚠️', '[WARNING]')} Resume failed")
        print(f"Model: {model_name}")
        print(f"Storage: {lemonade_cache}")
        print(f"         {hf_cache}")
        print("Delete and download fresh?")
        print("=" * 60)

        while True:
            response = (
                input("Delete and re-download from scratch? [y/N]: ").strip().lower()
            )
            if response in ("y", "yes"):
                return True
            elif response in ("", "n", "no"):
                return False
            else:
                print("Please enter 'y' or 'n'")


def _check_disk_space(size_gb: float, free_bytes: int, path: str) -> bool:
    """
    Check that a download leaves the server's model cache room to spare.

    Args:
        size_gb: Download size in GB
        free_bytes: Free bytes in the model cache, from ``/system-info``
        path: Model cache path, named in the error

    Returns:
        True if enough space available

    Raises:
        InsufficientDiskSpaceError: If not enough space
    """
    from gaia.llm.model_fit import low_disk_text
    from gaia.llm.surface_hints import TUI_LOW_DISK_HINT

    # Decimal GB, like size_gb.
    short = low_disk_text(
        size_gb, free_bytes / 1e9, f"Lemonade's model drive ({path})", ", then retry"
    )
    if short:
        raise InsufficientDiskSpaceError(
            f"Not enough disk space to download the model. {short} "
            f"{TUI_LOW_DISK_HINT}"
        )
    return True


#: Bound at import so a test patching ``subprocess.Popen`` cannot make a mock
#: pass for a process this client started.
_REAL_POPEN = subprocess.Popen


def _create_time(pid: int) -> Optional[float]:
    """The OS start time of *pid*, or ``None`` when no such process exists."""
    import psutil

    try:
        return psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return None


@dataclass
class OwnedServerProcess:
    """A Lemonade server process one ``LemonadeClient`` started itself.

    Only these are ever terminated: a server the client attached to, or a
    pid that now belongs to some other program, never matches.
    """

    popen: subprocess.Popen
    pid: int
    create_time: float
    #: The client that launched it; at exit its ``keep_alive`` is honoured.
    owner: Optional["weakref.ref"] = None

    @classmethod
    def record(cls, proc: Any) -> Optional["OwnedServerProcess"]:
        """Ownership of *proc*, or ``None`` when it is not a live real child."""
        if not isinstance(proc, _REAL_POPEN) or not isinstance(proc.pid, int):
            return None
        started = _create_time(proc.pid)
        if started is None or proc.poll() is not None:
            return None
        return cls(popen=proc, pid=proc.pid, create_time=started)

    def is_alive(self) -> bool:
        """Still running, and still the same process (not a reused pid)."""
        if self.popen.poll() is not None:
            return False
        return _create_time(self.pid) == self.create_time

    def kill_tree(self, log) -> None:
        """Terminate the server and the backends it spawned (llama-server)."""
        if not self.is_alive():
            log.debug(f"Lemonade server PID {self.pid} already exited")
            return
        if sys.platform.startswith("win"):
            subprocess.run(
                [taskkill_exe(), "/F", "/PID", str(self.pid), "/T"],
                shell=False,
                check=False,
                **windows_hidden_popen_kwargs(),
            )
        else:
            # It leads its own group, so its pid is the group id; never
            # getpgid(), which can resolve to the caller's group.
            # pylint: disable=no-member  # POSIX-only names, linted on Windows too
            try:
                os.killpg(self.pid, signal.SIGTERM)
                try:
                    self.popen.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                log.debug(f"Lemonade server group {self.pid} already gone")
            except OSError as e:
                log.warning(f"Could not signal group {self.pid} ({e}); killing PID")
                self.popen.kill()
        try:
            self.popen.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log.warning(
                f"Lemonade server PID {self.pid} did not exit within 5s; "
                "stop it with `gaia kill`"
            )

    def stop_at_exit(self) -> None:
        """atexit hook: stop the server unless its client asked to keep it."""
        client = self.owner() if self.owner is not None else None
        if client is not None and client.keep_alive:
            return
        self.kill_tree(get_logger(__name__))


#: Largest source image /images/variations is sent; the file is uploaded whole.
IMAGE_VARIATION_MAX_BYTES = 20 * 1024 * 1024
#: Largest output side accepted for a variation; Lemonade's image models are
#: tuned for 512-1024 and a huge size only fails slowly on the server.
IMAGE_VARIATION_MAX_SIDE = 4096
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def check_image_variation_request(
    image_path: Union[str, Path], n: int, size: Optional[str]
) -> Path:
    """Validate an ``/images/variations`` request; return the image path.

    Reads only the file's size and first 8 bytes, so it is cheap to call before
    any model load.

    Raises:
        LemonadeClientError: A missing, oversized or non-PNG file, *n* outside
            1-10, or a *size* that is not ``WIDTHxHEIGHT`` within
            ``IMAGE_VARIATION_MAX_SIDE``.
    """
    path = Path(image_path).expanduser()
    if not path.is_file():
        raise LemonadeClientError(f"Image file does not exist: {path}")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 10:
        raise LemonadeClientError(
            f"Image variations need n between 1 and 10, got {n!r}."
        )
    if size is not None:
        match = re.fullmatch(r"([1-9][0-9]*)x([1-9][0-9]*)", size)
        if not match:
            raise LemonadeClientError(
                f"Image size must be WIDTHxHEIGHT, e.g. 512x512, got {size!r}."
            )
        if max(int(match.group(1)), int(match.group(2))) > IMAGE_VARIATION_MAX_SIDE:
            raise LemonadeClientError(
                f"Image size {size} is too large; each side must be at most "
                f"{IMAGE_VARIATION_MAX_SIDE}."
            )
    try:
        file_size = path.stat().st_size
        if file_size > IMAGE_VARIATION_MAX_BYTES:
            raise LemonadeClientError(
                f"Image '{path.name}' is {file_size} bytes; image variations "
                f"accept at most {IMAGE_VARIATION_MAX_BYTES} bytes."
            )
        with path.open("rb") as handle:
            signature = handle.read(len(_PNG_SIGNATURE))
    except OSError as exc:
        raise LemonadeClientError(f"Cannot read image {path}: {exc}") from exc
    if signature != _PNG_SIGNATURE:
        raise LemonadeClientError(
            f"Image variations need a PNG, and '{path.name}' is not one. "
            "Lemonade's variations endpoint accepts PNG only."
        )
    return path


class LemonadeClient:
    """Client for interacting with the Lemonade server REST API."""

    #: Retries the most recent chat/text completion needed (0 when the first
    #: attempt succeeded), and the running total for this client. A request is
    #: retried only on a transient failure; see :mod:`gaia.llm.retry`.
    last_request_retries: int = 0
    total_request_retries: int = 0

    #: Retry budget for this client's completions; ``None`` reads
    #: ``GAIA_LLM_RETRY_*`` per request (:meth:`RetryPolicy.from_env`).
    retry_policy: Optional[RetryPolicy] = None

    #: Injection points for tests; ``None`` means the real clock and sleep.
    _retry_sleep: Optional[Callable[[float], None]] = None
    _retry_clock: Optional[Callable[[], float]] = None
    _retry_rng: Any = None
    _reconnect_sleep: Optional[Callable[[float], None]] = None
    _reconnect_clock: Optional[Callable[[], float]] = None

    #: True while this client is aimed at GAIA's own server, so it follows that
    #: server to whatever port and key the daemon last started it with.
    follows_gaia_lemonade: bool = False
    #: Set when that server belongs to another GAIA home than this process's:
    #: the home, and the directory of the daemon that owns it.
    _gaia_lemonade_home: Optional[Path] = None
    _gaia_daemon_dir: Optional[Path] = None

    #: The key the caller passed in, for helpers that build their own client.
    given_api_key: Optional[str] = None

    def __init__(
        self,
        model: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        base_url: Optional[str] = None,
        verbose: bool = True,
        keep_alive: bool = False,
        api_key: Optional[str] = None,
        ctx_size_override: Optional[int] = None,
        model_lease_priority: Optional[str] = None,
    ):
        """
        Initialize the Lemonade client.

        Args:
            model: Name of the model to load (optional)
            host: Host address of the Lemonade server (defaults to LEMONADE_BASE_URL env var)
            port: Port number of the Lemonade server (defaults to LEMONADE_BASE_URL env var)
            base_url: Base URL for the Lemonade server (defaults to LEMONADE_BASE_URL env var)
            verbose: If False, reduce logging verbosity during initialization
            keep_alive: If True, leave a server this client launched running
                after ``close()`` and at interpreter exit. A client never
                stops a server it did not launch, whatever this is set to.
            api_key: API key for an authenticated Lemonade server (defaults to
                LEMONADE_API_KEY env var; ``None`` for unauthenticated)
            ctx_size_override: Pin every model load THIS client performs to this
                exact ctx_size (#1892). Instance-scoped — other clients in the
                same process keep the MODELS-registry floor semantics. With an
                override set, ``_ensure_model_loaded`` reloads whenever the
                loaded ctx differs from the override (exact-pin, not floor),
                so a ctx sweep can step DOWN as well as up.
        """
        from urllib.parse import urlparse

        # Use provided host/port, or get from env var, or use defaults
        env_host, env_port, env_base_url = _get_lemonade_config()

        # Determine base_url with priority: explicit params > base_url param > env
        if host is not None or port is not None:
            # Explicit host/port provided - construct URL from them
            self.host = host if host is not None else env_host
            self.port = port if port is not None else env_port
            self.base_url = f"http://{self.host}:{self.port}/api/{LEMONADE_API_VERSION}"
        elif base_url is not None:
            # base_url parameter provided - normalize and use it
            base_url = resolve_lemonade_base_url(base_url)
            self.base_url = base_url
            # Parse for backwards compatibility with code accessing self.host/self.port
            parsed = urlparse(base_url)
            self.host = parsed.hostname or DEFAULT_HOST
            self.port = parsed.port or DEFAULT_PORT
        else:
            # Use environment config
            self.base_url = env_base_url
            self.host = env_host
            self.port = env_port
        self.model = model
        self._model_metadata: Dict[str, Dict[str, Any]] = {}
        self.server_process = None
        self._owned_server: Optional[OwnedServerProcess] = None
        self.log = get_logger(__name__)
        # Gateway models already announced as non-streaming, so the reason is
        # given once rather than before every answer.
        self._announced_non_streaming: set = set()
        self.keep_alive = keep_alive
        self._log_file = None
        self.given_api_key = api_key
        self.api_key = resolve_lemonade_api_key(api_key, base_url=self.base_url)
        # GAIA's own server gets a new key, and a new port if its last one was
        # taken, each time the daemon (re)starts it. A client aimed at it --
        # running, or stopped at the default address -- follows it there.
        if api_key is not None or configured_lemonade_url() is not None:
            self.follows_gaia_lemonade = False
        elif self.api_key is not None:
            embedded_key = _embedded_lemonade_api_key(self.base_url)
            self.follows_gaia_lemonade = self.api_key == embedded_key
        else:
            # A resolved default URL dates from a restart; the server may be
            # back on another port already, so it no longer compares equal.
            self.follows_gaia_lemonade = gaia_runs_lemonade(self.base_url) or (
                host is None
                and port is None
                and self.base_url == DEFAULT_LEMONADE_URL
                and gaia_runs_lemonade()
            )
        if not self.follows_gaia_lemonade and api_key is None:
            self._adopt_owning_gaia_home()
        if self.follows_gaia_lemonade:
            from gaia.llm.lemonade_service import lease_gaia_lemonade

            # Lease it for this process's life, so an idle stop never lands
            # under a process that is still using it.
            lease_gaia_lemonade(self._gaia_daemon_dir)
        # Instance-scoped exact-pin ctx override (#1892). Never a class-level
        # default or MODELS mutation — chat/RAG clients sharing this process
        # must keep their own floor semantics.
        self.ctx_size_override = ctx_size_override
        # Priority this client's model loads request from the host broker
        # (#2151 / V2-11): "interactive" for a user-facing turn, "background"
        # for autonomous jobs. ``None`` defers to the GAIA_MODEL_LEASE_PRIORITY
        # env default. Only consulted when the broker is configured
        # (GAIA_MODEL_BROKER_URL set); standalone loads are unaffected.
        self.model_lease_priority = model_lease_priority

        # Track active downloads for cancellation support
        self.active_downloads: Dict[str, DownloadTask] = {}
        self._downloads_lock = threading.Lock()

        # Models already warned about a floor-vs-ceiling clamp (#2992), so the
        # warning fires once per model instead of on every already-loaded call.
        self._ceiling_clamp_warned: set = set()

        # Wall-clock seconds the most recent ``_ensure_model_loaded`` call
        # spent actually loading the model (None when that call found the
        # model already resident, so no load happened). Lemonade's own
        # ``/stats`` never reports load time — this is why cold-load ttft
        # was silently mis-reported as the warm generation-only figure
        # (#2924). Reset at the top of every ``_ensure_model_loaded_locked``
        # call so a later warm call never leaks a stale value.
        self._last_model_load_seconds: Optional[float] = None

        # Called as (model, state) around a load this client actually performs:
        # "downloading" or "loading" before it, "loaded" after it succeeds. A
        # cold load is the longest silent wait a chat turn has. Also called
        # with "reconnecting" while a request waits for GAIA's server to return,
        # and "starting_server" before the daemon is asked to start it.
        self.model_load_listener: Optional[Callable[[str, str], None]] = None

        # Set logging level based on verbosity
        if not verbose:
            self.log.setLevel(logging.WARNING)

        self.log.debug(f"Initialized Lemonade client for {host}:{port}")
        if model:
            self.log.debug(f"Initial model set to: {model}")
        if self.api_key:
            # Never log the key value itself — only its presence.
            self.log.debug("Lemonade API key configured")

    #: Hostnames that mean "this machine", so launching a server here can
    #: actually satisfy this client.
    _LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", ""})

    def _targets_this_machine(self) -> bool:
        """True when this client's server would run on the local host."""
        return (self.host or "").strip().lower() in self._LOCAL_HOSTS

    def _classify_port_listeners(
        self,
    ) -> Tuple[List[Tuple[int, str]], List[Tuple[int, str]]]:
        """Split this port's listeners into ``(stoppable, foreign)``.

        Classifying before killing keeps the decision atomic: a caller that
        refuses to proceed on a foreign listener can do so without having
        already killed the stoppable ones. The calling process is never
        included.
        """
        try:
            listeners = listeners_on_port(self.port)
        except (OSError, subprocess.SubprocessError) as e:
            raise LemonadeClientError(
                f"Could not list the processes listening on port {self.port}: "
                f"{e}. Install lsof (or netstat) so GAIA can free the port."
            ) from e
        stoppable: List[Tuple[int, str]] = []
        foreign: List[Tuple[int, str]] = []
        for pid, name in listeners:
            if pid == os.getpid():
                continue
            (stoppable if is_killable_process(name) else foreign).append((pid, name))
        return stoppable, foreign

    def _stop_listeners(self, listeners: List[Tuple[int, str]]) -> None:
        """Kill each ``(pid, name)``, tolerating one that exits on its own.

        A stale server shutting down as GAIA reaches for it is the very case
        this path exists to handle, so losing that race is success, not a
        crash. Only a pid still holding the port after a failed kill is fatal.
        """
        for pid, name in listeners:
            if not is_gaia_process(name):
                # python/node match the killable set without being GAIA's.
                self.log.warning(
                    f"Stopping {name} (PID {pid}) on port {self.port}: GAIA "
                    "cannot tell it apart from its own server, which runs "
                    "under the same interpreter."
                )
            try:
                terminate_pid(pid)
            except (OSError, subprocess.SubprocessError) as e:
                if any(p == pid for p, _ in listeners_on_port(self.port)):
                    raise LemonadeClientError(
                        f"Could not stop {name or 'the process'} (PID {pid}) "
                        f"holding port {self.port}: {e}. Stop it yourself, or "
                        "point GAIA at another port with LEMONADE_BASE_URL."
                    ) from e
                self.log.debug(f"PID {pid} exited before GAIA could stop it")
                continue
            self.log.info(f"Stopped {name} (PID {pid}) listening on port {self.port}")

    def current_base_url(self) -> str:
        """Where this client sends requests now.

        Follows GAIA's own server to the port the daemon last started it on,
        as every request does; any other server is returned as configured.

        Raises:
            LemonadeClientError: GAIA's server is gone and the daemon could not
                start it.
        """
        self._follow_gaia_lemonade()
        return self.base_url

    def credential_base_url(self) -> str:
        """Where this client may send a cloud provider key.

        While GAIA runs Lemonade itself, only its own running server qualifies:
        a client resolved during a restart sits at the default port, where some
        other Lemonade may be listening. Follows GAIA's server first, so a
        restart in progress is waited out through the daemon.

        Raises:
            LemonadeClientError: GAIA's server is restarting and is not back
                yet, or this client points at a server that is not GAIA's.
        """
        base_url = self.current_base_url()
        if not gaia_runs_lemonade():
            return base_url
        own = running_embedded_lemonade_url()
        if base_url == own:
            return base_url
        if own is None:
            raise LemonadeClientError(
                "GAIA's Lemonade Server is restarting and is not back yet. Try "
                f"again in a moment. {APP_RESTART_HINT}"
            )
        raise LemonadeClientError(
            f"{redact_url_userinfo(base_url)} is not GAIA's Lemonade Server (that runs at {redact_url_userinfo(own)}), so "
            "GAIA did not send it a cloud key. To use that server instead, set "
            "LEMONADE_BASE_URL to it."
        )

    def _adopt_owning_gaia_home(self) -> None:
        """Follow another GAIA home's server when ``LEMONADE_BASE_URL`` names it.

        A process under its own ``GAIA_HOME`` pointed at the default home's
        embedded server otherwise keeps a port and key that a restart retires,
        and every request after it fails with a refused connection or a 401.
        """
        from gaia.llm.lemonade_service import owning_daemon_dir

        owner = owning_daemon_dir(self.base_url)
        if owner is None:
            return
        self._gaia_daemon_dir = owner
        self._gaia_lemonade_home = owner.parent
        self.follows_gaia_lemonade = True

    def _gaia_lemonade_state(self) -> Optional[Dict[str, Any]]:
        """The recorded state of the GAIA server this client follows."""
        if self._gaia_lemonade_home is None:
            return _read_embedded_lemonade_state()
        return _read_embedded_lemonade_state(self._gaia_lemonade_home)

    def _gaia_lemonade_gone(self) -> bool:
        """Whether the GAIA server this client follows stopped or moved.

        True when no server is recorded, the recorded one is not the port and
        key this client uses, or nothing accepts a connection on that port.
        """
        state = self._gaia_lemonade_state()
        if state is None:
            return True
        key = state.get("api_key")
        if state["port"] != self.port or (
            isinstance(key, str) and key.strip() != self.api_key
        ):
            return True
        try:
            with socket.create_connection((DEFAULT_HOST, state["port"]), timeout=2):
                return False
        except OSError:
            return True

    def gaia_lemonade_stopped(self) -> bool:
        """Whether this client follows GAIA's own server and it is not answering.

        False for a server GAIA does not run: only GAIA's own is restarted by
        the daemon.
        """
        return self.follows_gaia_lemonade and self._gaia_lemonade_gone()

    def _gone_handoff(self) -> threading.local:
        """Per-thread: the retrier handed this thread's failure to the
        reconnect wait because GAIA's server was gone."""
        # Lazy: tests build clients with ``__new__``, skipping ``__init__``.
        state = self.__dict__.get("_gone_handoff_state")
        if state is None:
            state = self.__dict__.setdefault("_gone_handoff_state", threading.local())
        return state

    def _recover_stopped_gaia_lemonade(self, error: Exception, model: str) -> bool:
        """Bring GAIA's server back after it stopped under a request.

        Returns:
            True if the server is back (restarted, or followed to where the
            daemon restarted it) and the request may be sent once more; False
            when *error* had another cause.

        Raises:
            LemonadeClientError: It stopped and the daemon could not start it,
                or it did not answer again within the reconnect wait.
        """
        handoff = self._gone_handoff()
        handed_off = getattr(handoff, "pending", False)
        handoff.pending = False
        if not self.follows_gaia_lemonade:
            return False
        # The daemon already tried to start it and said why it can't.
        if isinstance(error, GaiaLemonadeStartError):
            return False
        # Handed off as gone, it is resent even if it is back by now: the
        # retries that would have covered a quick restart were skipped.
        if not handed_off and not self._gaia_lemonade_gone():
            return False
        self.log.warning(
            f"GAIA's Lemonade Server stopped during this request "
            f"({type(error).__name__}); waiting for it and retrying once."
        )
        listener = self.model_load_listener
        self.wait_for_gaia_lemonade(
            model,
            on_status=(
                (lambda _message: listener(model, "reconnecting")) if listener else None
            ),
        )
        return True

    def wait_for_gaia_lemonade(
        self,
        model: Optional[str] = None,
        *,
        timeout: float = GAIA_LEMONADE_RECONNECT_SECONDS,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> bool:
        """Wait, up to *timeout* seconds, for GAIA's own server to answer again.

        Asks the daemon for the server it runs now, every
        :data:`GAIA_LEMONADE_RECONNECT_POLL_SECONDS`, and follows it there. The
        daemon starts one only when none is running and never stops one, so a
        server another process is using is never restarted from here. A server
        the user runs, or a remote ``LEMONADE_BASE_URL``, is never waited on.

        Args:
            model: The model the caller is about to use; a cloud model's kept
                key is handed to a restarted server.
            timeout: The bound on the wait.
            on_status: Called once with :data:`RECONNECTING_MESSAGE` when the
                wait begins, so a front-end can show it.

        Returns:
            True if this client now reaches the server after waiting for it or
            following it to a new address; False when it is not GAIA's own
            server, or that server answered where this client already pointed.

        Raises:
            LemonadeClientError: The daemon could not start the server, or it
                did not answer within *timeout*; the message names what to do.
        """
        if not self.follows_gaia_lemonade:
            return False
        was = (self.base_url, self.api_key)
        if self._gaia_lemonade_state() is not None:
            self._follow_gaia_lemonade(model)
        if not self._gaia_lemonade_gone():
            return (self.base_url, self.api_key) != was
        clock = self._reconnect_clock or time.monotonic
        sleep = self._reconnect_sleep or time.sleep
        deadline = clock() + timeout
        self.log.warning(
            f"GAIA's Lemonade Server at {redact_url_userinfo(self.base_url)} is not answering; waiting "
            f"up to {timeout:.0f}s for the GAIA daemon to bring it back."
        )
        if on_status is not None:
            on_status(RECONNECTING_MESSAGE)
        last: Optional[GaiaLemonadeNotAnsweringError] = None
        while True:
            try:
                # With nothing recorded, following already asks for a start.
                asked = self._gaia_lemonade_state() is None
                self._follow_gaia_lemonade(model)
                if not asked and self._gaia_lemonade_gone():
                    self._start_gaia_lemonade()
                    self._replay_cloud_key(model)
                if not self._gaia_lemonade_gone():
                    self.log.info(
                        f"GAIA's Lemonade Server is back at {redact_url_userinfo(self.base_url)}"
                    )
                    return True
            except GaiaLemonadeNotAnsweringError as e:
                last = e
            remaining = deadline - clock()
            if remaining <= 0:
                break
            sleep(min(GAIA_LEMONADE_RECONNECT_POLL_SECONDS, remaining))
        from gaia.daemon.paths import log_path

        reason = f" The daemon reports: {str(last).rstrip('.')}." if last else ""
        raise LemonadeServerDownError(
            _endpoint_label(self.base_url),
            message=f"GAIA's Lemonade Server at {redact_url_userinfo(self.base_url)} stopped answering and "
            f"was not back within {timeout:.0f}s.{reason} {APP_RESTART_HINT} "
            f"The daemon log at {log_path()} says why it stopped.",
        ) from last

    def _survive_gaia_lemonade_stop(self, call: Callable[[], Any], model: str) -> Any:
        """``call()``, sent once more if GAIA's server stopped under it."""
        self._gone_handoff().pending = False
        try:
            return call()
        except (
            LemonadeClientError,
            requests.exceptions.RequestException,
            *loaded_openai_errors("APIError"),
        ) as e:
            if not self._recover_stopped_gaia_lemonade(e, model):
                raise
        return call()

    def _stream_surviving_gaia_lemonade_stop(
        self, first: Iterator[Dict[str, Any]], start: Callable[[], Any], model: str
    ) -> Generator[Dict[str, Any], None, None]:
        """Stream *first*, starting over with ``start()`` once if GAIA's server
        stopped before its first chunk. A stream under way is never replayed."""
        yielded = False
        try:
            for chunk in first:
                yielded = True
                yield chunk
            return
        except (
            LemonadeClientError,
            requests.exceptions.RequestException,
            *loaded_openai_errors("APIError"),
        ) as e:
            if yielded or not self._recover_stopped_gaia_lemonade(e, model):
                raise
        try:
            yield from start()
        finally:
            # The resend bypasses _survive_*, so clear a hand-off it left set.
            self._gone_handoff().pending = False

    def _start_gaia_lemonade(self) -> None:
        """Have the daemon start GAIA's own server, then point this client at it.

        Raises:
            GaiaLemonadeNotAnsweringError: it is running but not answering yet.
            GaiaLemonadeStartError: the daemon tried to start it and could not.
            LemonadeClientError: the daemon could not be asked (unreachable,
                busy, out of date) or has no server of its own to start. There
                is no retry against a system install.
        """
        from gaia.daemon.client import ensure_lemonade
        from gaia.daemon.errors import (
            DaemonError,
            LemonadeNotAnsweringError,
            LemonadeStartFailedError,
        )
        from gaia.daemon.paths import log_path

        self.log.info("Asking the GAIA daemon to start GAIA's Lemonade Server...")
        try:
            served = (
                ensure_lemonade(host_dir=self._gaia_daemon_dir)
                if self._gaia_daemon_dir
                else ensure_lemonade()
            )
        except LemonadeNotAnsweringError as e:
            raise GaiaLemonadeNotAnsweringError(str(e)) from e
        except LemonadeStartFailedError as e:
            remember_engine_start_failure(e.reason)
            log_file = (
                Path(self._gaia_daemon_dir) / "daemon.log"
                if self._gaia_daemon_dir
                else log_path()
            )
            raise GaiaLemonadeStartError(
                f"Could not start GAIA's Lemonade Server: {e}",
                reason=e.reason,
                log_file=log_file,
            ) from e
        except DaemonError as e:
            raise LemonadeClientError(
                f"Could not start GAIA's Lemonade Server: {e}"
            ) from e
        remember_engine_start_failure(None)
        self._point_at_gaia_lemonade(served["base_url"])

    def _point_at_gaia_lemonade(self, base_url: str) -> None:
        """Talk to GAIA's own server at *base_url*, with the key it recorded."""
        from urllib.parse import urlparse

        self.base_url = resolve_lemonade_base_url(base_url)
        parsed = urlparse(self.base_url)
        self.host = parsed.hostname or DEFAULT_HOST
        self.port = parsed.port or DEFAULT_PORT
        self.api_key = (
            _embedded_lemonade_api_key(self.base_url, self._gaia_lemonade_home)
            if self._gaia_lemonade_home
            else _embedded_lemonade_api_key(self.base_url)
        )
        # The caller's key was for the server this client just left.
        self.given_api_key = None
        self.follows_gaia_lemonade = True

    def _follow_gaia_lemonade(self, model: Optional[str] = None) -> None:
        """Re-point at GAIA's own server if the daemon restarted it elsewhere.

        A long-lived client (a cached chat agent, a sidecar) otherwise keeps
        calling the port and key of a server that no longer exists. Clients
        configured for any other server are left alone. When *model* is a
        cloud model, the restarted server also gets the kept provider key back.

        Raises:
            LemonadeClientError: the server is gone and the daemon could not
                start it; the message names why.
        """
        if not self.follows_gaia_lemonade:
            return
        state = self._gaia_lemonade_state()
        if state is None:
            # base_url may be the default port and never GAIA's: a client built
            # while no server was recorded has no other address to hold.
            self.log.warning(
                "No GAIA Lemonade Server is running (this client last used "
                f"{redact_url_userinfo(self.base_url)}); asking the GAIA daemon for the one it runs now."
            )
            # The daemon's start can take minutes; say so before it begins.
            if self.model_load_listener is not None:
                self.model_load_listener(model or self.model or "", "starting_server")
            self._start_gaia_lemonade()
            self.log.info(
                f"Now using GAIA's Lemonade Server at {redact_url_userinfo(self.base_url)}"
            )
            self._replay_cloud_key(model)
            return
        recorded_key = state.get("api_key")
        if isinstance(recorded_key, str):
            recorded_key = recorded_key.strip()
        if state["port"] == self.port and recorded_key == self.api_key:
            return
        previous = self.base_url
        self._point_at_gaia_lemonade(f"http://{DEFAULT_HOST}:{state['port']}")
        where = (
            f"came back at {redact_url_userinfo(self.base_url)}"
            if previous == self.base_url
            else f"moved from {redact_url_userinfo(previous)} to {redact_url_userinfo(self.base_url)}"
        )
        self.log.warning(
            f"GAIA's Lemonade Server {where} (the daemon restarted it); following it."
        )
        self._replay_cloud_key(model)

    def _replay_cloud_key(self, model: Optional[str]) -> bool:
        """Give a restarted server the kept key for *model*'s cloud provider.

        Lemonade holds cloud keys in memory only, so without this every cloud
        model 404s until the user relaunches. A failed replay is logged and the
        turn goes ahead: its own error then names the unavailable model.

        Returns whether the provider is usable afterwards (True when *model*
        needs no kept key).
        """
        from gaia.llm.cloud_keys import (
            CloudKeyError,
            known_providers,
            reconnect_provider,
        )
        from gaia.llm.gateway import GatewayError

        provider = self.cloud_model_provider(model or self.model or "")
        if provider not in known_providers():
            return True
        try:
            usable = reconnect_provider(provider, client=self)
        except (CloudKeyError, GatewayError, requests.RequestException) as e:
            self.log.warning(
                f"Could not give the restarted Lemonade Server the kept {provider} "
                f"key: {e}"
            )
            return False
        if not usable:
            self.log.warning(
                f"The restarted Lemonade Server still lists no {provider} models; "
                f"reconnect {provider} in the TUI's /provider panel or the Agent "
                "UI's Settings > Models > Model provider."
            )
        return bool(usable)

    def launch_server(self, log_level="info", background="none", ctx_size=None):
        """
        Launch the Lemonade server using subprocess.

        Args:
            log_level: Logging level for the server
                       ('critical', 'error', 'warning', 'info', 'debug', 'trace').
                       Defaults to 'info'.
            background: How to run the server:
                       - "terminal": Launch in a new terminal window
                       - "silent": Run in background with output to log file
                       - "none": Run in foreground (default)
            ctx_size: Context size for the model (default: None, uses server default).
                     For chat/RAG applications, use 32768 or higher.

        Where ``gaia init`` installed GAIA's own server, the daemon starts that
        one instead and this client is re-pointed at the port it binds;
        ``log_level``, ``background`` and ``ctx_size`` do not apply to it.

        Raises:
            LemonadeClientError: this client is pointed at a server on another
                host — launching is a local act (it frees a local port and
                starts a local process), so it can only ever satisfy a local
                client (#3558) — or the daemon could not start GAIA's own server.
        """
        from gaia.llm.lemonade_choice import (
            external_down_message,
            external_mode_active,
        )

        if external_mode_active():
            raise LemonadeClientError(external_down_message(self.base_url))
        if not self._targets_this_machine():
            raise LemonadeClientError(
                f"Refusing to start a local Lemonade server: this client is "
                f"configured for {redact_url_userinfo(self.base_url)}, which is not on this machine. "
                f"Launching would free local port {self.port} and start a "
                "server the client would not talk to. Start Lemonade on that "
                "host, or unset LEMONADE_BASE_URL to use a local one."
            )

        if gaia_runs_lemonade(self.base_url):
            self._start_gaia_lemonade()
            return

        self.log.info("Starting Lemonade server...")

        # Skip the port takeover when a healthy server is already listening —
        # never kill a server the user didn't ask to restart.
        try:
            health = self.health_check()
        except LemonadeUnresponsiveError as e:
            # Up and busy (often loading another app's model): taking the port
            # over would kill it mid-load.
            self.log.warning(f"Not restarting Lemonade on port {self.port}: {e}")
            return
        except Exception as e:
            self.log.debug(f"No healthy server detected before launch: {e}")
            health = None
        if isinstance(health, dict) and health.get("status") == "ok":
            self.log.info(
                f"Lemonade server already healthy on port {self.port} — "
                "skipping launch"
            )
            return

        # Classify before killing: the launch cannot succeed while a foreign
        # listener holds the port, so killing the stoppable ones first would
        # leave the user with fewer servers and still no launch.
        stoppable, foreign = self._classify_port_listeners()
        if foreign:
            held_by = ", ".join(
                f"PID {pid} ({name or 'unknown process'})" for pid, name in foreign
            )
            raise LemonadeClientError(
                f"Cannot start Lemonade Server: port {self.port} is held by "
                f"{held_by}, which GAIA will not stop for you. Stop it, or "
                "point GAIA at another port with LEMONADE_BASE_URL."
            )
        self._stop_listeners(stoppable)

        tooling = resolve_lemonade()
        if not tooling.found:
            raise LemonadeClientError(
                "Lemonade Server not found (no install at its canonical "
                f"path). {TUI_SETUP_HINT} Or set LEMONADE_SERVER_PATH to the "
                "server executable."
            )

        spec = build_start_command(tooling)
        if ctx_size is not None:
            self.log.info(f"Context size set to: {ctx_size}")
        if log_level != "info":
            self.log.debug(
                f"log_level={log_level!r} is not supported by the Lemonade "
                "launcher; ignoring"
            )

        # Merge — never replace — the parent environment; the child loses
        # PATH/LOCALAPPDATA otherwise and LemonadeServer.exe breaks.
        popen_env = child_env(spec.env)
        # Own process group, so terminate_server's group kill can't reach the caller.
        session = {} if sys.platform.startswith("win") else {"start_new_session": True}
        hidden = windows_hidden_popen_kwargs()

        if background == "terminal":
            # New console window on Windows; argv-only — a resolved path must
            # never pass through a shell=True string.
            self.server_process = subprocess.Popen(
                spec.argv,
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
                env=popen_env,
                **session,
            )
        elif background == "silent":
            self._log_file = self._open_server_log(spec.argv)
            try:
                self.server_process = subprocess.Popen(
                    spec.argv,
                    stdout=self._log_file,
                    stderr=self._log_file,
                    text=True,
                    bufsize=1,
                    env=popen_env,
                    **session,
                    **hidden,
                )
            except Exception:
                self._log_file.close()
                self._log_file = None
                raise
        else:  # "none" or any other value
            # Run in foreground with real-time output
            self.server_process = subprocess.Popen(
                spec.argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
                env=popen_env,
                **session,
                **hidden,
            )

            # Print stdout and stderr in real-time only for foreground mode
            def print_output():
                while True:
                    if self.server_process is None:
                        break
                    try:
                        stdout = self.server_process.stdout.readline()
                        stderr = self.server_process.stderr.readline()
                        if stdout:
                            self.log.debug(f"[Server stdout] {stdout.strip()}")
                        if stderr:
                            self.log.warning(f"[Server stderr] {stderr.strip()}")
                        if (
                            not stdout
                            and not stderr
                            and self.server_process is not None
                            and self.server_process.poll() is not None
                        ):
                            break
                    except AttributeError:
                        # This happens if server_process becomes None
                        # while we're executing this function
                        break

            output_thread = Thread(target=print_output, daemon=True)
            output_thread.start()

        self._owned_server = OwnedServerProcess.record(self.server_process)
        if self._owned_server is not None:
            self._owned_server.owner = weakref.ref(self)
            atexit.register(self._owned_server.stop_at_exit)

        # Wait for the server to start by checking port
        start_time = time.time()
        while True:
            if time.time() - start_time > 60:
                self.log.error("Server failed to start within 60 seconds")
                raise TimeoutError("Server failed to start within 60 seconds")
            try:
                conn = socket.create_connection((self.host, self.port))
                conn.close()
                break
            except socket.error:
                time.sleep(1)

        # Wait a few other seconds after the port is available
        time.sleep(5)
        self.log.info("Lemonade server started successfully")

    def _open_server_log(self, argv: List[str]):
        """Open GAIA's Lemonade log for a silent launch, never one in the CWD."""
        from gaia import config
        from gaia.log_rotation import rotate_if_oversized

        path = Path(config.GAIA_CONFIG_DIR) / "logs" / "lemonade.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            rotate_if_oversized(path)
        except OSError as e:
            self.log.warning(f"Could not rotate {path} ({e}); appending to it.")
        handle = open(path, "a", encoding="utf-8", errors="replace")
        handle.write(f"\n=== LemonadeClient start: {' '.join(argv)} ===\n")
        handle.flush()
        self.log.info(f"Lemonade server output: {path}")
        return handle

    def terminate_server(self):
        """Stop the Lemonade server this client launched, and nothing else.

        A server the client attached to, or a ``server_process`` it did not
        start itself, is left running: nothing is ever stopped by port.
        """
        owned, self._owned_server = self._owned_server, None
        proc, self.server_process = self.server_process, None
        try:
            if owned is None or owned.popen is not proc:
                if proc is not None:
                    self.log.debug(
                        "Not stopping the Lemonade server: this client did not "
                        "launch it"
                    )
                return
            atexit.unregister(owned.stop_at_exit)
            if not owned.is_alive():
                # e.g. `systemctl --user start lemond` exits once the service runs.
                self.log.info(
                    f"Not stopping the Lemonade server: its launcher (PID "
                    f"{owned.pid}) already exited, so the server is not this "
                    "client's to stop. Stop it with `gaia kill` if you need to."
                )
                return
            self.log.info(f"Terminating Lemonade server (PID {owned.pid})...")
            owned.kill_tree(self.log)
            self.log.info("Lemonade server terminated")
        finally:
            if self._log_file is not None:
                self._log_file.close()
                self._log_file = None

    def close(self) -> None:
        """Release this client: stops a server it launched unless ``keep_alive``."""
        if self.keep_alive:
            if self._owned_server is not None:
                self.log.info("Leaving Lemonade server running: keep_alive=True")
            return
        self.terminate_server()

    def __enter__(self) -> "LemonadeClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def _known_recipe(self, model_name: str) -> Optional[str]:
        """The recipe this client already read for *model_name*, without asking."""
        for model_id, entry in self._model_metadata.items():
            if entry.get("recipe") and _model_ids_match(model_id, model_name):
                return entry["recipe"]
        return None

    def _model_recipe(self, model_name: str) -> Optional[str]:
        """The catalog's recipe for *model_name* (``llamacpp``, ``flm``, ``cloud``…)."""
        known = self._known_recipe(model_name)
        if known:
            return known
        for model in self.list_models(show_all=True).get("data", []):
            if _model_ids_match(model.get("id"), model_name):
                return model.get("recipe")
        return None

    def _saved_llamacpp_options(
        self, model_name: str
    ) -> Tuple[Optional[str], Optional[str]]:
        """The user's saved llama.cpp args and backend for *model_name*, read fresh.

        Fresh because the user may have saved them since this client last
        listed the catalog. Sending args replaces the saved ones for the load.

        Raises:
            LemonadeClientError: If the catalog can't be read; loading with
                GAIA's flags instead could override the user's.
        """
        try:
            catalog = self.list_models(show_all=True)
        except LemonadeAuthError:
            raise
        except LemonadeClientError as e:
            raise LemonadeClientError(
                f"Could not read the model catalog at {redact_url_userinfo(self.base_url)}/models to "
                f"check for llama.cpp arguments saved for {model_name}, so it "
                f"was not loaded: {e} Try again in a moment. {APP_RESTART_HINT}"
            ) from e
        for entry in catalog.get("data", []):
            if _model_ids_match(entry.get("id"), model_name):
                return users_llamacpp_args(entry), saved_llamacpp_backend(entry)
        return None, None

    def slot_count(self, model_name: str) -> int:
        """How many llama.cpp slots the loaded *model_name* serves.

        Read from ``/health``: the launch command Lemonade actually ran, else
        the ``llamacpp_args`` it was loaded with. A model that isn't loaded, or
        names no ``--parallel``, counts as one slot.

        Raises:
            LemonadeClientError: If the health check fails
        """
        return self._stated_slots(model_name) or 1

    def has_one_slot(self, model_name: str) -> bool:
        """Whether the loaded *model_name* was started with ``--parallel 1``.

        False when it names no ``--parallel``: another engine, or llama.cpp
        picking its own count.

        Raises:
            LemonadeClientError: If the health check fails
        """
        return self._stated_slots(model_name, require_llamacpp=True) == 1

    def _stated_slots(
        self, model_name: str, *, require_llamacpp: bool = False
    ) -> Optional[int]:
        """The ``--parallel`` the loaded *model_name* was started with, if any."""
        for entry in self.health_check().get("all_models_loaded", []):
            if not (
                _model_ids_match(entry.get("model_name"), model_name)
                or _model_ids_match(entry.get("id"), model_name)
            ):
                continue
            # A different backend can have saved llama.cpp flags. They say
            # nothing about its ability to serve a second request.
            if require_llamacpp and entry.get("recipe") != "llamacpp":
                continue
            launch = entry.get("launch_command") or []
            args = (entry.get("recipe_options") or {}).get("llamacpp_args") or ""
            for flags in ([str(f) for f in launch], args.split()):
                slots = _slots_in_flags(flags)
                if slots is not None:
                    return slots
        return None

    def parallel_capacity(self, model_name: str) -> int:
        """How many requests the loaded *model_name* serves at once.

        Lemonade's ``/health`` reports it per loaded model (``parallel``); it
        counts only when each request has its own context or a full pool makes
        requests wait (:func:`_capacity_from_parallel`). Taken from the last
        ``/health`` this process read, which every request's load check
        refreshes, so it costs no request of its own. A model that read did not
        list counts as one, so its load runs alone.
        """
        with _LOCAL_REQUEST_LOCKS_GUARD:
            return _PARALLEL_CAPACITY.get(
                (self.base_url, _local_model_key(model_name)), 1
            )

    def get_model_info(self, model_name: str) -> Dict[str, Any]:
        """
        Get a model's download size and status from the server's catalog.

        Args:
            model_name: Name of the model

        Returns:
            Dict with ``id``, ``downloaded``, ``size_gb`` — the catalog's
            ``size``, else the size GAIA has on record for the model, else a
            name-based estimate — and ``listed``, False when the catalog
            doesn't know the model at all

        Raises:
            LemonadeClientError: If the catalog can't be fetched
        """
        # Without show_all, /models omits every model that isn't downloaded yet.
        for model in self.list_models(show_all=True).get("data", []):
            if _model_ids_match(model.get("id"), model_name):
                size = listed_download_gb(model_name, model.get("size"))
                return {
                    "id": model.get("id"),
                    "size_gb": (
                        float(size) if size else self._known_model_size(model_name)
                    ),
                    "downloaded": bool(model.get("downloaded", False)),
                    "listed": True,
                }

        return {
            "id": model_name,
            "size_gb": self._known_model_size(model_name),
            "downloaded": False,
            "listed": False,
        }

    def _known_model_size(self, model_name: str) -> float:
        """*model_name*'s size in GB as GAIA records it, else a name-based estimate."""
        mr = find_model_requirement(model_name)
        if mr is not None and mr.size_gb:
            return float(mr.size_gb)
        return self._estimate_model_size(model_name)

    def _model_storage_free_bytes(self) -> Tuple[int, str]:
        """Free bytes and path of the server's model cache, from ``/system-info``.

        Raises:
            LemonadeClientError: If the server doesn't report ``model_storage``
        """
        storage = self.get_system_info().get("model_storage") or {}
        free_bytes = storage.get("free_bytes")
        if not isinstance(free_bytes, (int, float)):
            raise LemonadeClientError(
                f"Lemonade at {redact_url_userinfo(self.base_url)} did not report "
                f"model_storage.free_bytes in /system-info, so GAIA can't check "
                f"that the model cache has room for a download. Update Lemonade "
                f"Server (run `gaia init`) and retry."
            )
        return int(free_bytes), storage.get("path") or "path not reported"

    def _estimate_model_size(self, model_name: str) -> float:
        """
        Estimate model size in GB based on model name.

        Args:
            model_name: Name of the model

        Returns:
            Estimated size in GB
        """
        model_lower = model_name.lower()

        # Check for MoE models first (e.g., "30b-a3b" = 30B total, 3B active)
        # MoE models are smaller than their total parameter count suggests
        if "a3b" in model_lower or "a2b" in model_lower:
            return 18.0  # MoE models like Qwen3.5-35B-A3B are ~18GB

        # Billion-parameter count (dense models). The whole number is read, so
        # "27b" is 27 and not the "7b" inside it.
        count = re.search(r"(?<![\d.])(\d+(?:\.\d+)?)b(?![a-z0-9])", model_lower)
        billions = float(count.group(1)) if count else None
        if billions in (70, 72):
            return 40.0  # ~40GB for 70B models
        elif billions in (30, 34):
            return 18.0  # ~18GB for 30B models
        elif billions in (13, 14):
            return 8.0  # ~8GB for 13B models
        elif billions in (7, 8):
            return 5.0  # ~5GB for 7-8B models
        elif billions == 4:
            return 2.5  # ~2.5GB for 4B models (e.g., Qwen3-VL-4B)
        elif billions == 3:
            return 2.0  # ~2GB for 3B models
        elif billions is not None and billions <= 1:
            return 1.0  # ~1GB for small models
        elif billions is not None:
            return round(billions * 0.6, 1)  # ~0.6GB per billion at 4-bit
        elif "embed" in model_lower:
            return 0.5  # Embedding models are usually small
        else:
            return 10.0  # Conservative default

    def _estimate_download_time(self, size_gb: float, mbps: int = 100) -> int:
        """
        Estimate download time in minutes.

        Args:
            size_gb: Size in gigabytes
            mbps: Connection speed in megabits per second

        Returns:
            Estimated time in minutes
        """
        # Convert GB to megabits: 1 GB = 8000 megabits
        megabits = size_gb * 8000
        # Time in seconds
        seconds = megabits / mbps
        # Convert to minutes and round up
        return int(seconds / 60) + 1

    def _extract_error_info(self, error: Union[str, Dict, Exception]) -> Dict[str, Any]:
        """
        Extract structured error information from various error formats.

        Lemonade server returns errors in two formats:
        1. Structured: {"error": {"message": "...", "type": "not_found"}}
        2. Operation: {"status": "error", "message": "..."}

        Args:
            error: Error as string, dict, or exception

        Returns:
            Dict with normalized error info:
            - message: Error message text
            - type: Error type if available (e.g., "not_found")
            - code: Error code if available
            - is_structured: Whether error had type/code field

        Examples:
            # From exception
            info = self._extract_error_info(LemonadeClientError("Model not found"))
            # Returns: {"message": "Model not found", "type": None, ...}

            # From structured response
            response = {"error": {"message": "Not found", "type": "not_found"}}
            info = self._extract_error_info(response)
            # Returns: {"message": "Not found", "type": "not_found", ...}
        """
        result = {
            "message": "",
            "type": None,
            "code": None,
            "is_structured": False,
        }

        # Handle exception objects
        if isinstance(error, Exception):
            error = str(error)

        # Handle string errors
        if isinstance(error, str):
            result["message"] = error
            # "Request failed with status 404: {...}" carries Lemonade's own body.
            brace = error.find("{")
            if brace >= 0:
                try:
                    body = json.loads(error[brace:])
                except ValueError:
                    return result
                if isinstance(body, dict) and isinstance(body.get("error"), dict):
                    result["type"] = body["error"].get("type")
                    result["code"] = body["error"].get("code")
                    result["is_structured"] = True
            return result

        # Handle dict responses
        if isinstance(error, dict):
            # Format 1: {"error": {"message": "...", "type": "..."}}
            if "error" in error and isinstance(error["error"], dict):
                error_obj = error["error"]
                result["message"] = error_obj.get("message", "")
                result["type"] = error_obj.get("type")
                result["code"] = error_obj.get("code")
                result["is_structured"] = (
                    result["type"] is not None or result["code"] is not None
                )

            # Format 2: {"status": "error", "message": "..."}
            elif error.get("status") == "error":
                result["message"] = error.get("message", "")

            # Fallback: use the dict as string
            else:
                result["message"] = str(error)

        return result

    def _is_model_error(self, error: Union[str, Dict, Exception]) -> bool:
        """
        Check if an error is related to model not being loaded.

        Uses structured error types when available (e.g., type="not_found"),
        falls back to string matching for unstructured errors.

        Args:
            error: Error as string, dict, or exception

        Returns:
            True if this is a model loading error

        Examples:
            # Structured error (preferred)
            error = {"error": {"message": "...", "type": "not_found"}}
            is_model_error = self._is_model_error(error)  # Returns True

            # String error (fallback)
            is_model_error = self._is_model_error("model not loaded")  # Returns True
        """
        # Extract structured error info
        error_info = self._extract_error_info(error)

        # Check structured error type first (more reliable)
        error_type = error_info.get("type")
        if error_type:
            error_type_lower = error_type.lower()
            if error_type_lower in ["not_found", "model_not_found", "model_not_loaded"]:
                return True
        if str(error_info.get("code") or "").lower() == "model_not_found":
            return True

        # Fallback to string matching for unstructured errors
        error_message = error_info.get("message") or ""
        error_message = error_message.lower()
        return any(
            phrase in error_message
            for phrase in [
                "model not loaded",
                "no model loaded",
                "model not found",
                "model is not loaded",
                "model does not exist",
                "model not available",
            ]
        )

    # Phrases Lemonade uses ONLY for genuinely corrupt/incomplete downloads.
    _CORRUPT_DOWNLOAD_PHRASES = (
        "download validation failed",
        "files are incomplete",
        "files are missing",
        "incomplete or missing",
        "corrupted download",
    )

    # Phrases that signal a TRANSIENT backend-startup failure — the same load
    # typically succeeds on a retry once the GPU/driver state settles. The
    # canonical case is the AMD Vulkan iGPU intermittently aborting
    # ``llama-server`` startup for some models (upstream llama.cpp #16301 /
    # lemonade #612, not a GAIA defect). Deliberately narrow: a corrupt or
    # missing-model failure is NOT transient and must not be retried here.
    _TRANSIENT_LOAD_PHRASES = (
        "llama-server failed to start",
        "llama_server failed to start",
    )

    def _is_corrupt_download_error(self, error: Union[str, Dict, Exception]) -> bool:
        """
        Check if an error indicates a corrupt or incomplete model download.

        ``llama-server failed to start`` is deliberately NOT a signal here:
        Lemonade emits it for many non-corruption failures (resource limits,
        ctx_size, backend startup, port conflicts), so matching it routed
        ordinary load failures into the destructive delete + re-download path.

        Args:
            error: Error as string, dict, or exception

        Returns:
            True if this is a corrupt/incomplete download error
        """
        error_info = self._extract_error_info(error)
        error_message = (error_info.get("message") or "").lower()

        return any(phrase in error_message for phrase in self._CORRUPT_DOWNLOAD_PHRASES)

    # Phrases that signal a deterministic CLI argument rejection by llama-server
    # (e.g. ``--override-tensor token_embd=Vulkan0`` when no Vulkan0 buffer exists).
    # Never transient: retrying the same flags wastes backoff time.
    _CLI_ARG_LOAD_PHRASES = (
        "error while handling argument",
        "unknown buffer type",
    )

    def _is_cli_arg_load_error(self, error: Union[str, Dict, Exception]) -> bool:
        """Check whether llama-server rejected a CLI argument deterministically."""
        error_info = self._extract_error_info(error)
        error_message = (error_info.get("message") or "").lower()
        return any(phrase in error_message for phrase in self._CLI_ARG_LOAD_PHRASES)

    def _is_transient_load_error(self, error: Union[str, Dict, Exception]) -> bool:
        """Check whether a load failure is a transient backend-startup fault.

        See :attr:`_TRANSIENT_LOAD_PHRASES`. Corrupt-download and deterministic
        CLI argument errors are explicitly excluded so they never waste retries.
        """
        if self._is_corrupt_download_error(error) or self._is_cli_arg_load_error(error):
            return False
        error_info = self._extract_error_info(error)
        error_message = (error_info.get("message") or "").lower()
        return any(phrase in error_message for phrase in self._TRANSIENT_LOAD_PHRASES)

    def _post_load_with_transient_retry(
        self,
        url: str,
        request_data: Dict[str, Any],
        timeout: int,
        model_name: str,
        load_retries: int,
    ) -> Dict[str, Any]:
        """POST /load, retrying the transient backend-startup fault.

        Retries only :meth:`_is_transient_load_error` failures (e.g. the AMD
        Vulkan iGPU intermittently aborting llama-server), with an escalating
        backoff, then re-raises the last error so the caller's existing
        handling (corrupt repair, auto-download, fail-loud re-raise) takes
        over. Non-transient failures raise immediately.
        """
        try:
            response = self._send_request("post", url, request_data, timeout=timeout)
            _forget_crashed_loads(self.base_url, model_name)
            return response
        except Exception as e:
            if not (load_retries > 0 and self._is_transient_load_error(e)):
                raise
            last_error = e
            for retry_num in range(1, load_retries + 1):
                backoff = MODEL_LOAD_RETRY_BACKOFF * retry_num
                self.log.warning(
                    f"{_emoji('⚠️', '[RETRY]')} Transient load failure for "
                    f"'{model_name}' (retry {retry_num}/{load_retries}): "
                    f"{last_error}. Backing off "
                    f"{backoff}s for the backend to recover..."
                )
                time.sleep(backoff)
                try:
                    response = self._send_request(
                        "post", url, request_data, timeout=timeout
                    )
                    _forget_crashed_loads(self.base_url, model_name)
                    self.log.info(
                        f"{_emoji('✅', '[OK]')} Loaded {model_name} after "
                        f"{retry_num} retr{'y' if retry_num == 1 else 'ies'}"
                    )
                    return response
                except Exception as retry_err:  # noqa: BLE001
                    last_error = retry_err
                    if not self._is_transient_load_error(retry_err):
                        break
            # Retries exhausted (or the error changed nature): surface the
            # latest error to the caller's handling. Fail-loudly is preserved.
            raise last_error

    def _model_retrier(
        self, model: Optional[str] = None, gone_server_waits: bool = False
    ) -> ModelCallRetrier:
        """The retry runner every completion path goes through.

        The policy is read per request (``GAIA_LLM_RETRY_*``), like the request
        budget. A missing-model error is never retried here: it has its own
        recovery (:meth:`_execute_with_auto_download`), which must see it at
        once rather than after a round of backoff.

        Args:
            model: The request's model. A local one waits out a model load the
                server reports; a cloud one, which no local load blocks, does not.
            gone_server_waits: The caller recovers a stopped GAIA server itself
                (:meth:`_survive_gaia_lemonade_stop`), so a failed connection
                to one, before any output, is handed to that bounded wait
                instead of backed off here.
        """

        def classify(error: BaseException) -> Optional[str]:
            if self._is_model_error(error):
                return None
            return classify_exception(error)

        def hand_off(error: BaseException, reason: str) -> bool:
            if reason not in _CONNECT_FAILURES:
                return False
            if (
                gone_server_waits
                and self.follows_gaia_lemonade
                and self._gaia_lemonade_gone()
            ):
                self._gone_handoff().pending = True
                return True
            if self._server_accepts_connections():
                return False
            # Backing off cannot bring a stopped server back: fail now.
            setattr(error, _SERVER_DOWN_ATTR, True)
            return True

        return ModelCallRetrier(
            self.retry_policy or RetryPolicy.from_env(),
            sleep=self._retry_sleep or time.sleep,
            # A request the PC slept through still has its retry budget.
            clock=self._retry_clock or awake_clock.monotonic,
            rng=self._retry_rng,
            server_loading=(
                self._server_load_in_progress
                if model
                and not (self.cloud_model_provider(model) or is_cloud_model(model))
                else None
            ),
            log=self.log,
            classify=classify,
            hand_off=hand_off,
        )

    def _server_accepts_connections(self) -> bool:
        """One quick connect to the server, after a request could not connect."""
        from urllib.parse import urlsplit

        try:
            parts = urlsplit(self.base_url)
            host = parts.hostname or self.host
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            host, port = self.host, self.port
        try:
            with socket.create_connection(
                (host, port), timeout=SERVER_DOWN_PROBE_SECONDS
            ):
                return True
        except OSError as e:
            self.log.warning(
                f"Lemonade at {redact_url_userinfo(self.base_url)} accepts no connection ({e}); "
                "not retrying the request."
            )
            return False

    def _server_down_error(
        self, error: BaseException, model: Optional[str]
    ) -> Optional[LemonadeServerDownError]:
        """The error to raise for *error* when its server accepted no connection."""
        if not getattr(error, _SERVER_DOWN_ATTR, False):
            return None
        from gaia.llm.inference_location import provider_phrase

        provider = self.cloud_model_provider(model) if model else None
        return LemonadeServerDownError(
            _endpoint_label(self.base_url),
            provider_phrase(provider) if provider else None,
        )

    def _server_load_in_progress(self) -> Optional[str]:
        """What the server says it is loading, for the retrier's load wait.

        ``None`` when it reports no load, or cannot be reached at all (then the
        ordinary retry policy applies). A server that accepts the probe and
        does not answer it counts as busy loading.
        """
        try:
            health = self._unless_stopped(self.health_check)
        except LemonadeUnresponsiveError:
            return "Lemonade is busy and not answering status checks"
        except LemonadeClientError as e:
            self.log.debug(
                f"No load-state probe at {redact_url_userinfo(self.base_url)}: {e}"
            )
            return None
        entries = health.get("all_models_loaded") if isinstance(health, dict) else None
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or entry.get("recipe") == CLOUD_RECIPE:
                continue
            # Only the LLM slot pool's churn can evict or queue a chat request.
            if entry.get("type") != "llm":
                continue
            if str(entry.get("status") or "").lower() in _LOADING_STATES:
                name = entry.get("model_name") or "a model"
                return f"Lemonade is loading {name}"
        return None

    def _wait_while_busy(self, model: str) -> LemonadeStatus:
        """Poll a server that is up but not answering until it answers.

        Bounded by ``GAIA_LLM_LOAD_WAIT`` (see :class:`RetryPolicy`), said
        through the retry notice (so a front-end shows it as waiting, not
        hung), and ended by Stop within half a second, even while a probe is
        blocked on the server. A probe gets the full ``PROBE_TIMEOUT``, so a
        server that is slow to answer, not silent, ends the wait.

        Raises:
            LemonadeUnresponsiveError: It did not answer within that limit.
            StreamCancelledError: Stop was pressed during the wait.
        """
        limit = RetryPolicy.from_env().load_wait
        clock = self._retry_clock or awake_clock.monotonic
        sleep = self._retry_sleep or time.sleep
        is_cancelled = current_cancel_check()
        listener = current_retry_listener()
        reason = "Lemonade is busy and not answering status checks"
        self.log.warning(f"{reason}; '{model}' waits for it, up to {limit:.0f}s.")
        if listener is not None:
            listener(
                RetryNotice(
                    reason=reason, delay=_BUSY_POLL_SECONDS, retry=0, max_retries=0
                )
            )
        started = clock()
        while True:
            waited = clock() - started
            if waited >= limit:
                raise LemonadeUnresponsiveError(
                    f"Lemonade at {redact_url_userinfo(self.base_url)} has not answered for "
                    f"{waited:.0f}s, so '{model}' was not loaded. It may be "
                    "stuck: check the Lemonade server log, or set "
                    f"{LOAD_WAIT_ENV} (seconds) to wait longer for a slow load."
                )
            if not sleep_unless_cancelled(
                sleep, min(_BUSY_POLL_SECONDS, limit - waited), is_cancelled
            ):
                raise StreamCancelledError(
                    f"Stopped while waiting for a busy Lemonade to load '{model}'."
                )
            status = self._unless_stopped(
                lambda: self.get_status(include_catalog=False)
            )
            if not status.busy:
                return status

    def _unless_stopped(self, probe: Callable[[], Any]) -> Any:
        """``probe()``, but Stop ends the wait for it within half a second.

        A status probe can block for its whole read timeout on a server that
        accepted and went quiet; it runs on a worker thread so Stop (see
        :func:`gaia.llm.retry.model_retry_notices`) is not held up by it. The
        abandoned probe finishes on its own and is discarded.

        Raises:
            StreamCancelledError: Stop was pressed while it ran.
        """
        is_cancelled = current_cancel_check()
        if is_cancelled is None:
            return probe()
        outcome: Dict[str, Any] = {}
        done = threading.Event()

        def run() -> None:
            try:
                outcome["value"] = probe()
            except BaseException as e:  # pylint: disable=broad-except
                outcome["error"] = e  # re-raised on the caller's thread below
            finally:
                done.set()

        threading.Thread(target=run, name="gaia-lemonade-probe", daemon=True).start()
        while not done.wait(_STOP_CHECK_SECONDS):
            if is_cancelled():
                raise StreamCancelledError(
                    "Stopped while waiting for Lemonade to answer a status check."
                )
        if "error" in outcome:
            raise outcome["error"]
        return outcome["value"]

    def _record_retries(self, state: RetryState) -> None:
        self.last_request_retries = state.retries
        self.total_request_retries += state.retries

    def _call_with_retry(
        self,
        api_call: Callable[[], Any],
        what: str,
        model: Optional[str] = None,
        gone_server_waits: bool = False,
    ) -> Any:
        """``api_call()`` with transient failures retried (see
        :class:`gaia.llm.retry.ModelCallRetrier` and :meth:`_model_retrier`)."""
        state = RetryState()
        try:
            return self._model_retrier(model, gone_server_waits).call(
                api_call, what=what, state=state
            )
        except Exception as e:
            down = self._server_down_error(e, model)
            if down is None:
                raise
            raise down from e
        finally:
            self._record_retries(state)

    def chosen_backend_for(self, model_name: str) -> Optional[str]:
        """The user's llama.cpp backend for *model_name*, if it is a llama.cpp model."""
        backend = preferred_llamacpp_backend()
        if not backend:
            return None
        try:
            recipe = self._model_recipe(model_name)
        except LemonadeAuthError:
            raise
        except LemonadeClientError as e:
            raise LemonadeClientError(
                f"Could not read the model catalog at {redact_url_userinfo(self.base_url)}/models to "
                f"check whether {model_name} runs on llama.cpp, so GAIA cannot "
                f"apply your llama.cpp backend choice ({backend}): {e}"
            ) from e
        return backend if recipe == "llamacpp" else None

    def _default_llamacpp_backend(self) -> Optional[str]:
        """The llama.cpp backend Lemonade picks for this machine (``vulkan``...).

        Named explicitly in an embedder load so it replaces a saved CPU pin.
        None when the server does not say; the load then omits the backend.
        """
        try:
            info = self.get_hardware_info()
        except LemonadeAuthError:
            raise
        except LemonadeClientError as e:
            self.log.warning(
                f"Could not read {redact_url_userinfo(self.base_url)}/system-info to pick the embedding "
                f"model's llama.cpp backend ({e}); letting Lemonade choose it."
            )
            return None
        llamacpp = (info.get("recipes") or {}).get("llamacpp") or {}
        backend = llamacpp.get("default_backend")
        return backend if isinstance(backend, str) and backend else None

    def _token_tables_go_on_gpu(self, backend: Optional[str]) -> bool:
        """Whether a load on *backend* (None: Lemonade's default) has a GPU for its tables.

        ``Vulkan0`` must name the one GPU there is, or llama-server won't start:
        so not with no GPU, not with several, and not on a server GAIA doesn't
        run here, whose devices and driver limits it can't vouch for.
        """
        from gaia.llm.model_fit import gpu_count

        if self.is_users_server() or not _is_local_url(self.base_url):
            return False
        try:
            info = self.get_hardware_info()
        except LemonadeAuthError:
            raise
        except LemonadeClientError as e:
            self.log.warning(
                f"Could not read {redact_url_userinfo(self.base_url)}/system-info ({e}); loading with "
                "llama.cpp's own placement of the token-embedding tables, in RAM."
            )
            return False
        if backend is None:
            llamacpp = (info.get("recipes") or {}).get("llamacpp") or {}
            backend = llamacpp.get("default_backend")
        if backend != "vulkan" or gpu_count(info.get("devices") or {}) != 1:
            return False
        blocked = self._gpu_access_problem()
        if blocked:
            self.log.warning(f"Chat models will run on the CPU, slowly. {blocked}")
            return False
        return True

    def _gpu_access_problem(self) -> Optional[str]:
        """Why this account can't open the GPU GAIA's own server here would use."""
        from gaia.llm import gpu_linux

        if self.is_users_server() or not _is_local_url(self.base_url):
            return None
        return gpu_linux.access_problem()

    def _unusable_gpu_hint(
        self, request_data: Dict[str, Any], error: Exception, log_start: Optional[int]
    ) -> str:
        """Says llama.cpp had no usable GPU for a failed load, or "" when it did.

        Lemonade reports only "llama-server failed to start"; what llama-server
        said is in the log GAIA's own server wrote after *log_start*.
        """
        if (request_data.get("llamacpp_backend") or "vulkan") != "vulkan":
            return ""
        blocked = self._gpu_access_problem()
        if blocked:
            said = f"{error}\n{_server_log_since(self.base_url, log_start)}".lower()
            if any(words in said for words in _OUT_OF_MEMORY_WORDS):
                return (
                    " This PC ran out of memory loading it. Close other apps or pick "
                    f"a smaller model. Models also run on the CPU here: {blocked}"
                )
            return (
                f" {blocked} If it still fails after that, this PC may be short of "
                f"memory. {lemonade_log_hint(self.base_url)}"
            )
        if GPU_TOKEN_EMBD_ARGS not in (request_data.get("llamacpp_args") or ""):
            return ""
        said = f"{error}\n{_server_log_since(self.base_url, log_start)}"
        if "unknown buffer type" not in said.lower():
            return ""
        return (
            " llama.cpp found no GPU it can use, though Lemonade lists one. Install "
            "or update the GPU's Vulkan driver (on Linux, mesa-vulkan-drivers on "
            "Ubuntu and Fedora, vulkan-radeon on Arch), then restart the PC."
        )

    def _post_embedder_load(
        self,
        url: str,
        request_data: Dict[str, Any],
        timeout: int,
        model_name: str,
        load_retries: int,
    ) -> Dict[str, Any]:
        """Load an embedder on the GPU, falling back to the CPU when it won't start.

        Only a backend-startup failure falls back — a missing or corrupt model
        is raised for the caller's download/repair handling. The fallback is
        logged as a warning and saved in Lemonade like any embedder load.
        """
        try:
            return self._post_load_with_transient_retry(
                url, request_data, timeout, model_name, min(load_retries, 1)
            )
        except Exception as e:
            # Deterministic CLI arg errors are not transient and raise immediately;
            # GAIA no longer adds Vulkan0 to embedders, so only explicit caller args reach here.
            if not self._is_transient_load_error(e):
                raise
            backend = request_data.get("llamacpp_backend") or "default"
            self.log.warning(
                f"Embedding model '{model_name}' failed to load on llama.cpp's "
                f"{backend} backend ({e}). Loading it on the CPU backend instead: "
                "memory and document search keep working, but indexing uses the "
                "CPU. GAIA tries the GPU again next time it starts; see "
                "https://amd-gaia.ai/docs/reference/troubleshooting if it keeps "
                "failing."
            )
            with _PINNED_BACKENDS_LOCK:
                _CPU_FALLBACK_EMBEDDERS.add((self.base_url, model_name))
            request_data["llamacpp_backend"] = "cpu"
            if request_data.get("llamacpp_args"):
                request_data["llamacpp_args"] = without_gpu_token_embd(
                    request_data["llamacpp_args"]
                )
            return self._post_load_with_transient_retry(
                url, request_data, timeout, model_name, load_retries
            )

    def _execute_with_auto_download(
        self,
        api_call: Callable,
        model: str,
        auto_download: bool = True,
        *,
        error: Exception,
    ):
        """
        Recover from a failed API call by auto-downloading/loading the
        model — but ONLY when *error* is actually the missing-model
        condition this exists for.

        Every caller invokes this from an ``except`` block after
        ``api_call()`` already failed once; *error* is that failure.
        This used to retry ``api_call()`` unconditionally before even
        looking at *error*, so any failure — context overflow included —
        silently repeated the identical request. #2513 measured that as
        two identical 400s per turn on the NPU/FastFlowLM backend.
        Anything that isn't a missing-model error is re-raised immediately
        instead of retried.

        Args:
            api_call: Function to call (should raise exception if model not loaded)
            model: Model name
            auto_download: Whether to auto-download on model error
            error: The exception the caller's own first attempt raised

        Returns:
            Result of api_call()

        Raises:
            ModelDownloadCancelledError: If a corrupt-download repair is
                cancelled (the download itself never prompts here)
            InsufficientDiskSpaceError: If not enough disk space
            LemonadeClientError: If download/load fails, or if *error* is
                not a missing-model error (re-raised unchanged)
        """
        if self.cloud_model_provider(model) or not (
            auto_download and self._is_model_error(error)
        ):
            # Not the missing-model condition this recovery is for --
            # retrying would just repeat the same failing request.
            raise error

        if is_cloud_model(model):
            # There is nothing to download. A missing-model error here means the
            # gateway rejected the id or lost its key — surface that, don't
            # bury it under a download attempt that cannot succeed.
            raise error

        self.log.info(
            f"{_emoji('📥', '[AUTO-DOWNLOAD]')} Model '{model}' not loaded, "
            f"attempting auto-download and load..."
        )

        # Load at GAIA's ctx, or the next request cold-reloads it at that size.
        # force: the caller's request already failed, so a "still loaded" status
        # is stale here and would make this recovery a no-op.
        self._ensure_model_loaded(model, auto_download=True, force=True)

        # Retry the API call
        self.log.info(
            f"{_emoji('🔄', '[RETRY]')} Retrying API call with model: {model}"
        )
        return api_call()

    @guard_inference()
    def chat_completions(
        self,
        model: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_completion_tokens: Optional[int] = None,
        max_tokens: Optional[int] = None,
        stop: Optional[Union[str, List[str]]] = None,
        stream: bool = False,
        timeout: Optional[int] = None,
        logprobs: Optional[bool] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        auto_download: bool = True,
        tool_choice: Optional[Union[str, Dict[str, Any]]] = None,
        reconnect_on_failure: bool = True,
        **kwargs,
    ) -> Union[Dict[str, Any], Generator[Dict[str, Any], None, None]]:
        """
        Call the chat completions endpoint.

        If the model is not loaded, it will be automatically downloaded and loaded.

        Args:
            model: The model to use for completion
            messages: List of conversation messages with 'role' and 'content'
            temperature: Controls randomness (higher = more random)
            max_completion_tokens: Maximum number of output tokens to generate (preferred)
            max_tokens: Maximum number of output tokens to generate
                        (deprecated, use max_completion_tokens)
            stop: Sequences where generation should stop
            stream: Whether to stream the response
            timeout: Request timeout in seconds. Defaults to
                ``request_budget_seconds()``, which scales with the context window.
            logprobs: Whether to include log probabilities
            tools: List of tools the model may call
            auto_download: Automatically download model if not available (default: True)
            tool_choice: OpenAI ``tool_choice`` ("none", "auto", "required", or
                a named function), sent unchanged. Requires ``tools``.
            reconnect_on_failure: Reconnect and send the request once more when
                GAIA's server or a cloud provider went away under it. False
                raises instead, for a caller that can't wait for that.
            **kwargs: Additional parameters to pass to the API

        Returns:
            For non-streaming: Dict with completion data
            For streaming: Generator yielding completion chunks

        Example response (non-streaming):
        {
          "id": "0",
          "object": "chat.completion",
          "created": 1742927481,
          "model": "model-name",
          "choices": [{
            "index": 0,
            "message": {
              "role": "assistant",
              "content": "Response text here"
            },
            "finish_reason": "stop"
          }]
        }
        """

        # A stop of GAIA's server under this request restarts it and sends the
        # request once more, so an idle stop never costs the turn.
        def _call():
            return self._chat_completions_once(
                model,
                messages,
                temperature=temperature,
                max_completion_tokens=max_completion_tokens,
                max_tokens=max_tokens,
                stop=stop,
                stream=stream,
                timeout=timeout,
                logprobs=logprobs,
                tools=tools,
                auto_download=auto_download,
                tool_choice=tool_choice,
                **kwargs,
            )

        noted = call_ledger.begin(
            "chat",
            url=f"{getattr(self, 'base_url', None)}/chat/completions",
            model=model,
            **call_ledger.chat_shape(
                messages, tools, max_completion_tokens or max_tokens, stream
            ),
        )
        try:
            if not reconnect_on_failure:
                first = _call()
            else:
                try:
                    first = self._survive_gaia_lemonade_stop(_call, model)
                except CloudModelUnavailableError as e:
                    if not self._reconnected_cloud_provider(e, model):
                        raise
                    first = self._survive_gaia_lemonade_stop(_call, model)
        except Exception as e:
            call_ledger.end(noted, error=e)
            raise
        if not stream:
            call_ledger.end(noted)
            return first
        if reconnect_on_failure and self.follows_gaia_lemonade:
            first = self._stream_surviving_cloud_disconnect(
                self._stream_surviving_gaia_lemonade_stop(first, _call, model),
                lambda: self._stream_surviving_gaia_lemonade_stop(
                    _call(), _call, model
                ),
                model,
            )
        return _noted_stream(first, noted)

    def _stream_surviving_cloud_disconnect(
        self,
        first: Iterator[Dict[str, Any]],
        start: Callable[[], Iterator[Dict[str, Any]]],
        model: str,
    ) -> Generator[Dict[str, Any], None, None]:
        """Stream *first*, starting over once with ``start()`` if it 404ed
        before its first chunk because GAIA's server had lost the provider."""
        yielded = False
        try:
            for chunk in first:
                yielded = True
                yield chunk
            return
        except CloudModelUnavailableError as e:
            if yielded or not self._reconnected_cloud_provider(e, model):
                raise
        yield from start()

    def _reconnected_cloud_provider(
        self, error: CloudModelUnavailableError, model: str
    ) -> bool:
        """After a cloud 404: True when GAIA's server had lost the provider and
        has it back, so the request may be sent once more; False when it still
        held the provider's key and the 404 is about the model.

        Raises:
            CloudProviderDisconnectedError: it was lost and could not be brought back.
            CloudProviderUnreachableError: it holds a key but lists no models.
        """
        from gaia.llm.cloud_keys import (
            CloudKeyError,
            known_providers,
            provider_found_no_models,
            provider_lost,
            reconnect_provider,
            rediscover_models,
        )
        from gaia.llm.gateway import GatewayError
        from gaia.llm.local_only import CloudDisabledError

        provider = error.provider or self.cloud_model_provider(model)
        if not self.follows_gaia_lemonade or provider not in known_providers():
            return False
        try:
            if not provider_lost(provider, client=self):
                if not provider_found_no_models(provider, client=self):
                    return False
                try:
                    found = rediscover_models(provider, client=self)
                except (CloudKeyError, GatewayError, requests.RequestException) as e:
                    if isinstance(e, CloudDisabledError):
                        raise
                    remember_cloud_availability(model, ok=True)
                    raise CloudProviderUnreachableError(provider, model) from e
                if not found:
                    # The 404 was Lemonade's own; it says nothing about the model.
                    remember_cloud_availability(model, ok=True)
                    raise CloudProviderUnreachableError(provider, model) from error
                self.log.warning(
                    f"GAIA's Lemonade Server had found no {provider} models; it "
                    "found them now, sending the request once more."
                )
                return True
            if reconnect_provider(provider, client=self):
                reason = None
            elif provider == "amd":
                reason = "GAIA does not set the gateway up again on its own"
            else:
                reason = "GAIA could not give it a working key"
        except (CloudKeyError, GatewayError, requests.RequestException) as e:
            if isinstance(e, CloudDisabledError):
                raise
            reason = f"reconnecting failed: {str(e).rstrip('.')}"
        if reason is not None:
            raise CloudProviderDisconnectedError(provider, model, reason) from error
        self.log.warning(
            f"GAIA's Lemonade Server had lost the {provider} provider; reconnected "
            "it and sending the request once more."
        )
        return True

    def _chat_completions_once(
        self,
        model: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_completion_tokens: Optional[int] = None,
        max_tokens: Optional[int] = None,
        stop: Optional[Union[str, List[str]]] = None,
        stream: bool = False,
        timeout: Optional[int] = None,
        logprobs: Optional[bool] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        auto_download: bool = True,
        tool_choice: Optional[Union[str, Dict[str, Any]]] = None,
        **kwargs,
    ) -> Union[Dict[str, Any], Generator[Dict[str, Any], None, None]]:
        """One :meth:`chat_completions` call, without the restart guard."""
        self._follow_gaia_lemonade(model)
        if timeout is None:
            # Resolved per call, not as a default argument: GAIA_CTX_SIZE and the
            # device profile can change between calls, and the budget follows them.
            timeout = request_budget_seconds()

        normalized_messages = normalize_trailing_assistant_messages(messages)
        if normalized_messages is not messages:
            self.log.debug(
                "Coalesced %d trailing assistant messages before chat request",
                len(messages) - len(normalized_messages) + 1,
            )
            messages = [
                *normalized_messages,
                {
                    "role": "user",
                    "content": _TRAILING_ASSISTANT_CONTINUATION,
                },
            ]
        if uses_harmony_format(model):
            messages = defang_harmony_tokens(messages)
        if self.cloud_model_provider(model):
            # llama.cpp-only fields; a cloud provider rejects the request (HTTP 400).
            kwargs.pop("repeat_penalty", None)
            kwargs.pop("repeat_last_n", None)
            kwargs.pop("id_slot", None)
            # An explicit None asks for the provider's own mode: send nothing.
            if "reasoning_effort" in kwargs:
                if kwargs["reasoning_effort"] is None:
                    del kwargs["reasoning_effort"]
            else:
                effort = cloud_reasoning_effort(model)
                if effort is not None:
                    kwargs["reasoning_effort"] = effort
        else:
            thinking = requested_thinking(model, kwargs.get("chat_template_kwargs"))
            if thinking is not None:
                template_kwargs = dict(kwargs.get("chat_template_kwargs") or {})
                template_kwargs["enable_thinking"] = thinking
                kwargs["chat_template_kwargs"] = template_kwargs
            effort = requested_reasoning_effort(
                model, kwargs.get("chat_template_kwargs")
            )
            if effort is not None:
                template_kwargs = dict(kwargs.get("chat_template_kwargs") or {})
                template_kwargs["reasoning_effort"] = effort
                kwargs["chat_template_kwargs"] = template_kwargs
            # A call that turns thinking off has no level to think at.
            if "reasoning_effort" not in kwargs and thinking is not False:
                from gaia.llm.thinking_choice import (
                    ThinkingChoiceError,
                    saved_thinking_level,
                )

                try:
                    level = saved_thinking_level(model)
                except ThinkingChoiceError as e:
                    raise LemonadeClientError(str(e)) from e
                if level is not None:
                    kwargs["reasoning_effort"] = level

        if tool_choice is not None:
            if not tools:
                raise ValueError(
                    f"tool_choice={tool_choice!r} was passed without tools. "
                    "OpenAI-compatible servers reject tool_choice on a request "
                    "that offers no tools; pass tools= as well, or drop "
                    "tool_choice."
                )
            kwargs["tool_choice"] = tool_choice

        # Handle max_tokens vs max_completion_tokens
        if max_completion_tokens is None and max_tokens is None:
            max_completion_tokens = 1000  # Default value
        elif max_completion_tokens is not None and max_tokens is not None:
            self.log.warning(
                "Both max_completion_tokens and max_tokens provided. Using max_completion_tokens."
            )
        elif max_tokens is not None:
            max_completion_tokens = max_tokens

        # Use the OpenAI client for streaming if requested
        if stream:
            return self._stream_chat_completions_with_openai(
                model=model,
                messages=messages,
                temperature=temperature,
                max_completion_tokens=max_completion_tokens,
                stop=stop,
                timeout=timeout,
                logprobs=logprobs,
                tools=tools,
                auto_download=auto_download,
                **kwargs,
            )

        # Note: self.base_url already includes /api/v1
        url = f"{self.base_url}/chat/completions"
        data = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_completion_tokens": max_completion_tokens,
            "stream": stream,
            **kwargs,
        }

        if stop:
            data["stop"] = stop

        if logprobs:
            data["logprobs"] = logprobs

        if tools:
            data["tools"] = tools

        # A hosted reply needs no local prefill budget: bound it by its length.
        hosted = bool(self.cloud_model_provider(model) or is_cloud_model(model))
        read_limit = (
            min(hosted_reply_timeout(max_completion_tokens), timeout)
            if hosted
            else timeout
        )

        # Helper function for the actual API call
        def _make_request():
            self.log.debug(f"Sending chat completion request to model: {model}")
            try:
                response = requests.post(
                    url,
                    json=data,
                    headers={
                        "Content-Type": "application/json",
                        **self._auth_headers(),
                    },
                    timeout=read_limit,
                    proxies=proxies_for(url),
                )
            except requests.exceptions.ReadTimeout as e:
                if not hosted:
                    raise
                raise StreamStalledError(
                    limit=read_limit,
                    remote=True,
                    before_output=True,
                    setting=HOSTED_REPLY_TIMEOUT_ENV,
                ) from e

            if response.status_code == 401:
                if self.cloud_model_provider(model):
                    try:
                        refused = _own_key_refused(response.json())
                    except ValueError:
                        refused = False
                    if refused:
                        raise LemonadeAuthError(OWN_KEY_REFUSED)
                    raise _cloud_request_error(
                        response.status_code, self.cloud_model_provider(model)
                    )
                raise LemonadeAuthError(
                    "Lemonade returned 401 Unauthorized for /chat/completions. "
                    "Verify LEMONADE_API_KEY is correct (currently "
                    f"{'set' if self.api_key else 'unset'})."
                )

            if response.status_code != 200:
                body = http_body_text(response)
                # The retry verdict is read from the body here, before the
                # cloud branch drops it (provider bodies are never reflected).
                if self.cloud_model_provider(model):
                    raise tag_http_failure(
                        self._cloud_failure(
                            response.status_code,
                            model,
                            reasoning_effort=data.get("reasoning_effort"),
                            body=body,
                        ),
                        response.status_code,
                        body,
                        response.headers,
                    )
                # The body stays last: the overflow classifier parses JSON from
                # its first brace to the end of the text.
                tool_hint = (
                    _untested_tool_call_hint(self._known_recipe(model)) if tools else ""
                )
                error_msg = (
                    f"Error in chat completions "
                    f"(status {response.status_code}){self._from_server()}{tool_hint}: "
                    f"{body}"
                )
                self.log.error(error_msg)
                raise tag_http_failure(
                    LemonadeClientError(error_msg),
                    response.status_code,
                    body,
                    response.headers,
                )

            result = response.json()
            if "choices" in result and len(result["choices"]) > 0:
                token_count = len(
                    result["choices"][0].get("message", {}).get("content") or ""
                )
                self.log.debug(
                    f"Chat completion successful. "
                    f"Approximate response length: {token_count} characters"
                )
            if self.cloud_model_provider(model):
                remember_cloud_availability(model, ok=True)

            return result

        # Hold the model-slot lease across BOTH the pre-flight load and the
        # inference request (#2380). The broker hands out one lease at a time and
        # its contract is that the holder does the load AND the inference before
        # releasing; a lease dropped after the load lets another sidecar acquire
        # it and evict this model mid-generation. Re-entrant per thread, so the
        # load's own inner lease folds into this one.
        #
        # The ensure below also re-checks ctx: an embedder warm-up can unload the LLM.
        with self._model_slot_lease(model, request_timeout=timeout, shared=True):
            if auto_download:
                self._ensure_model_loaded(model, auto_download=True)

            # Transient failures (dropped connection, 429/502/503/504, a 500
            # that isn't a verdict on the request) are retried with backoff;
            # a missing model goes to the auto-download recovery instead.
            def _request_with_retry():
                return self._call_with_retry(
                    _make_request,
                    "Chat completion",
                    model=model,
                    gone_server_waits=True,
                )

            try:
                result = _request_with_retry()
            except StreamStalledError as e:
                state = retry_state_of(e)
                message = e.describe(state.attempts if state else 1)
                (self.log.debug if _QUIET_STALL.get() else self.log.error)(message)
                if state is None:
                    raise LemonadeClientError(message) from e
                raise attach_retry_state(LemonadeClientError(message), state) from e
            except (requests.exceptions.RequestException, LemonadeClientError) as e:
                # Use helper to handle auto-download and retry. Passing the
                # already-caught error lets it skip the retry entirely for
                # non-missing-model failures (#2513) instead of repeating
                # the identical request first.
                return self._execute_with_auto_download(
                    _request_with_retry, model, auto_download, error=e
                )
            return result

    def _stream_chat_completions_with_openai(
        self,
        model: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_completion_tokens: int = 1000,
        stop: Optional[Union[str, List[str]]] = None,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
        logprobs: Optional[bool] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        auto_download: bool = True,
        **kwargs,
    ) -> Generator[Dict[str, Any], None, None]:
        """
        Stream chat completions using the OpenAI client.

        Returns chunks in the format:
        {
            "id": "...",
            "object": "chat.completion.chunk",
            "created": 1742927481,
            "model": "...",
            "choices": [{
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "content": "..."
                },
                "finish_reason": null
            }]
        }
        """
        # Hold the model-slot lease across BOTH the load and the entire
        # generation (#2380). The broker's contract is that one holder does the
        # load AND the inference before releasing; a lease dropped after the
        # load lets another sidecar acquire it and evict this model mid-stream.
        # Re-entrant per thread, so the load's own inner lease folds into this.
        # As a generator the lease is acquired on first iteration and released
        # when the consumer finishes or closes the stream.
        with self._model_slot_lease(model, request_timeout=timeout, shared=True):
            self._ensure_model_loaded(model, auto_download)
            from gaia.daemon.broker_client import check_cancelled

            # A caller that gave up while the model loaded must send nothing.
            check_cancelled(f"'{model}' to load")

            # Known not to stream: go straight to the non-streaming call rather
            # than making the user wait for an empty stream every turn.
            if is_cloud_model(model) and not streams_ok(model):
                # Said once per process, not once per turn: the console handler
                # writes INFO to stdout, so repeating it would interleave a log
                # line with every streamed reply in `gaia chat`.
                if model not in self._announced_non_streaming:
                    self._announced_non_streaming.add(model)
                    self.log.info(
                        f"'{model}' does not support streaming on this gateway; "
                        f"answering without streaming instead."
                    )
                yield from self._chat_completion_as_single_chunk(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_completion_tokens=max_completion_tokens,
                    stop=stop,
                    timeout=timeout,
                    tools=tools,
                    **kwargs,
                )
                return

            def _open_chunks():
                return self._stream_chat_chunks(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_completion_tokens=max_completion_tokens,
                    stop=stop,
                    timeout=timeout,
                    logprobs=logprobs,
                    tools=tools,
                    **kwargs,
                )

            produced = False
            try:
                for chunk in _open_chunks():
                    produced = True
                    yield chunk
            except LemonadeClientError as e:
                if produced:
                    raise

                # A client outside the lease can evict the model after the
                # check above; reload once, as chat_completions does.
                def _reopen_chunks():
                    check_cancelled(f"'{model}' to reload")
                    return _open_chunks()

                for chunk in self._execute_with_auto_download(
                    _reopen_chunks, model, auto_download, error=e
                ):
                    produced = True
                    yield chunk

            # A cloud model that streamed nothing has not "finished" — the
            # gateway accepted the request and sent no tokens. Falling back is
            # announced, never silent: the user is told what happened and why,
            # and the model is remembered so the next turn skips the empty
            # stream entirely.
            if not produced and is_cloud_model(model):
                mark_non_streaming(model)
                self._announced_non_streaming.add(model)
                self.log.warning(
                    f"'{model}' returned no tokens when streamed. This gateway "
                    f"does not stream that model; retrying without streaming. "
                    f"Later turns will skip streaming for it automatically."
                )
                yield from self._chat_completion_as_single_chunk(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_completion_tokens=max_completion_tokens,
                    stop=stop,
                    timeout=timeout,
                    tools=tools,
                    **kwargs,
                )

    def _chat_completion_as_single_chunk(
        self,
        model: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_completion_tokens: int = 1000,
        stop: Optional[Union[str, List[str]]] = None,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
        tools: Optional[List[Dict[str, Any]]] = None,
        **kwargs,
    ) -> Generator[Dict[str, Any], None, None]:
        """Run a non-streaming completion, shaped like one streaming chunk.

        Lets a caller that asked to stream consume a model that cannot, without
        the caller having to know the difference.
        """
        response = self.chat_completions(
            model=model,
            messages=messages,
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            stop=stop,
            stream=False,
            timeout=timeout,
            tools=tools,
            auto_download=False,  # already ensured by the caller
            **kwargs,
        )
        choice = (response.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        delta = {
            "role": message.get("role", "assistant"),
            "content": message.get("content") or "",
            "reasoning_content": message.get("reasoning_content") or None,
        }
        # Without this a tool call on a non-streaming model reaches the agent as
        # an empty turn. The index is required, not cosmetic: consumers key
        # fragments by it, so N unindexed calls would all fold into slot 0 and
        # concatenate into one unparseable call.
        if message.get("tool_calls"):
            delta["tool_calls"] = [
                {**call, "index": call.get("index", i)}
                for i, call in enumerate(message["tool_calls"])
            ]
        yield {
            "id": response.get("id", ""),
            "object": "chat.completion.chunk",
            "model": response.get("model", model),
            "choices": [
                {
                    "index": 0,
                    "delta": delta,
                    "finish_reason": choice.get("finish_reason", "stop"),
                }
            ],
            "usage": response.get("usage"),
            **(
                {"x_lemonade_context": response["x_lemonade_context"]}
                if isinstance(response.get("x_lemonade_context"), dict)
                else {}
            ),
        }

    def _stream_chat_chunks(
        self,
        model: str,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_completion_tokens: int = 1000,
        stop: Optional[Union[str, List[str]]] = None,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
        logprobs: Optional[bool] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        **kwargs,
    ) -> Generator[Dict[str, Any], None, None]:
        """Stream chat chunks from Lemonade's OpenAI-compatible endpoint.

        The caller (:meth:`_stream_chat_completions_with_openai`) holds the
        model-slot lease across the whole iteration so the model cannot be
        evicted mid-stream (#2380).
        """
        # Separate OpenAI-standard params from llama.cpp-specific params.
        # The OpenAI client validates parameters strictly, so non-standard
        # ones (repeat_penalty, repeat_last_n, etc.) must go via extra_body.
        _OPENAI_STANDARD = {
            "frequency_penalty",
            "presence_penalty",
            "top_p",
            "n",
            "seed",
            "user",
            "response_format",
            "logit_bias",
            "tool_choice",
        }
        extra_body = {}
        standard_kwargs = {}
        for k, v in kwargs.items():
            if k in _OPENAI_STANDARD:
                standard_kwargs[k] = v
            else:
                extra_body[k] = v

        # Create request parameters
        request_params = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_completion_tokens": max_completion_tokens,
            "stream": True,
            # An OpenAI-compatible stream sends its token accounting only if
            # asked, in one final chunk that carries no choices. Without this a
            # streamed turn reports no tokens at all — invisible locally, where
            # llama.cpp answers the /stats poll instead, and total for a
            # cloud-routed model whose /stats is all zeros. That is backwards:
            # the counts matter most where the tokens are billed.
            "stream_options": {"include_usage": True},
            **standard_kwargs,
        }

        if extra_body:
            request_params["extra_body"] = extra_body

        if stop:
            request_params["stop"] = stop

        if logprobs:
            request_params["logprobs"] = logprobs

        if tools:
            request_params["tools"] = tools

        limits = stall_limits(
            remote=bool(self.cloud_model_provider(model) or is_cloud_model(model)),
            request_budget=timeout,
        )

        recorder = perf_trace.current()

        def _open_stream() -> Iterator[Dict[str, Any]]:
            """One attempt: open the stream and convert its chunks, ending it
            once it has been silent longer than *limits* allow."""
            from gaia.llm.stream_http import activity_http_client

            activity = ByteActivity()
            http_client = activity_http_client(activity, self.base_url)
            # ``api_key`` is required by the OpenAI SDK (rejects None/""); the
            # placeholder is ignored by an unauthenticated Lemonade.
            # ``max_retries=0``: transient failures are retried by
            # ``_model_retrier`` (classified, with backoff and a deadline). The
            # SDK's own retries would run inside each of those attempts and
            # multiply them.
            client = OpenAI(
                base_url=self.base_url,
                api_key=self.api_key or "lemonade",
                # A backstop only: the watchdog ends a silent stream first.
                timeout=timeout + STREAM_READ_BACKSTOP,
                max_retries=0,
                http_client=http_client,
            )

            def produce() -> Generator[Dict[str, Any], None, None]:
                try:
                    t0 = time.perf_counter()
                    stream = client.chat.completions.create(**request_params)
                    if recorder is not None:
                        # Runs on the stream worker thread, so the turn's
                        # recorder is captured rather than read thread-locally.
                        recorder.note_client("http_open_s", time.perf_counter() - t0)
                    try:
                        yield from _convert(stream)
                    finally:
                        close = getattr(stream, "close", None)
                        if callable(close):
                            close()
                finally:
                    http_client.close()

            def _on_drain() -> Callable[[], None]:
                """Keep both local and cross-process ownership through a drain."""
                local_end = _begin_drain(model)
                from gaia.daemon.broker_client import defer_lease_release

                lease_end = defer_lease_release()

                def end() -> None:
                    try:
                        local_end()
                    finally:
                        lease_end()

                return end

            return watch_stream(
                produce,
                limits=limits,
                activity=activity,
                is_output=_chunk_carries_output,
                # FastFlowLM's engine restarts when a reply is cut off mid-stream.
                drain_on_abandon=runs_on_npu(model),
                on_drain=_on_drain,
            )

        def _convert(stream) -> Generator[Dict[str, Any], None, None]:
            for chunk in stream:
                # The usage chunk is the last one and carries no choices:
                # forward it as its own frame rather than dropping it on the
                # floor with the rest of the non-choice chunks.
                usage = getattr(chunk, "usage", None)
                if usage is not None and not chunk.choices:
                    yield {
                        "id": chunk.id,
                        "object": "chat.completion.chunk",
                        "created": chunk.created,
                        "model": chunk.model,
                        "choices": [],
                        "usage": _usage_dict(usage),
                        # llama.cpp's own prefill/decode split for this request.
                        "timings": getattr(chunk, "timings", None),
                    }
                    continue

                # Convert to dict format expected by our API
                converted = {
                    "id": chunk.id,
                    "object": "chat.completion.chunk",
                    "created": chunk.created,
                    "model": chunk.model,
                    "choices": [
                        {
                            "index": choice.index,
                            "delta": {
                                "role": (
                                    choice.delta.role
                                    if hasattr(choice.delta, "role")
                                    and choice.delta.role
                                    else None
                                ),
                                "content": (
                                    choice.delta.content
                                    if hasattr(choice.delta, "content")
                                    and choice.delta.content
                                    else None
                                ),
                                "reasoning_content": (
                                    getattr(choice.delta, "reasoning_content", None)
                                    or None
                                ),
                                # Native tool_calls arrive as fragments (name in
                                # the first frame, arguments split across the
                                # rest). Dropping them here is what made a
                                # tool-calling turn unstreamable.
                                "tool_calls": _tool_call_deltas(choice.delta),
                            },
                            "finish_reason": choice.finish_reason,
                        }
                        for choice in chunk.choices
                    ],
                    "usage": (
                        chunk.usage.model_dump()
                        if getattr(chunk, "usage", None) is not None
                        else None
                    ),
                }
                # Lemonade's count of this request, on its final choice chunk.
                context = getattr(chunk, "x_lemonade_context", None)
                if isinstance(context, dict):
                    converted["x_lemonade_context"] = context
                yield converted

        credit_checked = False

        def _open_stream_naming_empty_account():
            """The stream, whose 429 or 400 names an account out of credit.

            Such an account shares those with a rate limit and a bad request, and
            the stream drops the reason. Asked once, before any retry.
            """
            nonlocal credit_checked
            try:
                yield from _open_stream()
            except openai.APIError as e:
                status = _cloud_error_status(e)
                if (
                    not credit_checked
                    and status in {400, 429}
                    and self.cloud_model_provider(model)
                    and not provider_out_of_credit(status, e.body)
                ):
                    credit_checked = True
                    # An empty account is refused whatever it asks: send no chat.
                    probe = {
                        "model": model,
                        "messages": [{"role": "user", "content": "hi"}],
                    }
                    reason = self._cloud_refusal_body(probe, status)
                    if provider_out_of_credit(status, reason):
                        e.body = {"status_code": status, "response": reason}
                raise

        # A transient failure before the first token is retried with backoff;
        # one after it is not, because the caller already has that output.
        # The give-up error carries the retry state (gaia.llm.retry) through
        # the translations below, which deliberately cut the cause chain.
        state = RetryState()
        try:
            # Use the client to stream responses
            self.log.debug(f"Starting streaming chat completion with model: {model}")
            tokens_generated = 0
            guard = DegenerateOutputGuard()
            chunks = self._model_retrier(model, gone_server_waits=True).stream(
                _open_stream_naming_empty_account,
                is_output=_chunk_carries_output,
                what="Streaming chat completion",
                state=state,
            )
            try:
                for chunk in chunks:
                    for out in guard.feed(chunk):
                        tokens_generated += 1
                        yield out
                for out in guard.flush():
                    tokens_generated += 1
                    yield out
            except DegenerateOutput as noise:
                chunks.close()
                raise self._corrupted_output(
                    model, messages, noise, tokens_generated
                ) from noise

            self.log.debug(
                f"Completed streaming chat completion. Generated {tokens_generated} tokens."
            )
            if tokens_generated and self.cloud_model_provider(model):
                remember_cloud_availability(model, ok=True)

        except ModelOutputCorruptedError:
            raise
        except openai.AuthenticationError as e:
            if self.cloud_model_provider(model):
                if _own_key_refused(getattr(e, "body", None)):
                    raise LemonadeAuthError(OWN_KEY_REFUSED) from None
                raise _cloud_request_error(401) from None
            # Fixed-string error: do NOT include str(e), as the OpenAI SDK's
            # exception may stringify the failing request including its
            # Authorization header.
            raise LemonadeAuthError(
                "Lemonade rejected the API key (401 Unauthorized) on "
                "streaming chat completions. Verify LEMONADE_API_KEY is correct."
            )
        except StreamStalledError as e:
            message = e.describe(state.attempts)
            self.log.error(message)
            raise attach_retry_state(LemonadeClientError(message), state) from e
        except (openai.APIError, openai.APIConnectionError, openai.RateLimitError) as e:
            down = self._server_down_error(e, model)
            if down is not None:
                raise down from e
            if self.cloud_model_provider(model):
                status = _cloud_error_status(e)
                body = getattr(e, "body", None)
                if status == 403 and not provider_content_filter_verdict(body):
                    # A stream's error frame drops the provider's reason, and a
                    # content filter answers 403 just like a denied key.
                    body = self._cloud_refusal_body(request_params) or body
                raise attach_retry_state(
                    self._cloud_failure(
                        status,
                        model,
                        classify_exception(e),
                        reasoning_effort=extra_body.get("reasoning_effort"),
                        body=body,
                    ),
                    state,
                ) from None
            error_type = e.__class__.__name__
            tool_hint = (
                _untested_tool_call_hint(self._known_recipe(model)) if tools else ""
            )
            error_msg = f"OpenAI {error_type}{self._from_server()}{tool_hint}: {e}"
            self.log.error(error_msg)
            raise attach_retry_state(LemonadeClientError(error_msg), state)
        except Exception as e:
            down = self._server_down_error(e, model)
            if down is not None:
                raise down from e
            if stopped_by_user(e):
                self.log.info("Streaming stopped by the user: %s", e)
            else:
                self.log.error(f"Error using OpenAI client for streaming: {str(e)}")
            label = _endpoint_label(self.base_url)
            # An inner error from this client already names the server.
            where = "" if label and label in str(e) else self._from_server()
            raise attach_retry_state(
                LemonadeClientError(f"Streaming request failed{where}: {e}"), state
            )
        finally:
            self._record_retries(state)

    def _corrupted_output(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        noise: DegenerateOutput,
        chunks_shown: int,
    ) -> ModelOutputCorruptedError:
        """Log a reply that turned into noise and unload the model that sent it.

        The noise outlived new conversations on the same loaded model, so the
        next message must get a freshly loaded one.
        """
        chars = sum(len(str(m.get("content") or "")) for m in messages)
        self.log.error(
            "%s's reply turned into noise (%s %r) after %d chunk(s); stopped it. "
            "Request: %d messages, %d chars (~%d tokens).",
            model,
            noise.reason,
            noise.token[:40],
            chunks_shown,
            len(messages),
            chars,
            chars // 4,
        )
        if self.cloud_model_provider(model) or is_cloud_model(model):
            return ModelOutputCorruptedError()
        if self.is_users_server():
            self.log.error(
                "Left %s loaded: GAIA does not unload models on your own "
                "Lemonade Server. Unload or reload it there if this repeats.",
                model,
            )
            return ModelOutputCorruptedError()
        from gaia.daemon.broker_client import BrokerUnavailableError

        try:
            # Other requests sharing the model finish their replies first.
            with _holding_model_alone(model):
                self.unload_model(model, ignore_if_not_loaded=True)
        except (LemonadeClientError, BrokerUnavailableError) as e:
            self.log.error(
                "Could not unload %s after its corrupted reply, so the next "
                "message may reuse the same state: %s",
                model,
                e,
            )
        return ModelOutputCorruptedError()

    @guard_inference()
    def completions(
        self,
        model: str,
        prompt: str,
        temperature: float = 0.7,
        max_tokens: int = 1000,
        stop: Optional[Union[str, List[str]]] = None,
        stream: bool = False,
        echo: bool = False,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
        logprobs: Optional[bool] = None,
        auto_download: bool = True,
        **kwargs,
    ) -> Union[Dict[str, Any], Generator[Dict[str, Any], None, None]]:
        """
        Call the completions endpoint.

        If the model is not loaded, it will be automatically downloaded and loaded.

        Args:
            model: The model to use for completion
            prompt: The prompt to generate a completion for
            temperature: Controls randomness (higher = more random)
            max_tokens: Maximum number of tokens to generate (including input tokens)
            stop: Sequences where generation should stop
            stream: Whether to stream the response
            echo: Whether to include the prompt in the response
            timeout: Request timeout in seconds
            logprobs: Whether to include log probabilities
            auto_download: Automatically download model if not available (default: True)
            **kwargs: Additional parameters to pass to the API

        Returns:
            For non-streaming: Dict with completion data
            For streaming: Generator yielding completion chunks

        Example response:
        {
          "id": "0",
          "object": "text_completion",
          "created": 1742927481,
          "model": "model-name",
          "choices": [{
            "index": 0,
            "text": "Response text here",
            "finish_reason": "stop"
          }]
        }
        """
        # Use the OpenAI client for streaming if requested
        if stream:
            return self._stream_completions_with_openai(
                model=model,
                prompt=prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                stop=stop,
                echo=echo,
                timeout=timeout,
                logprobs=logprobs,
                auto_download=auto_download,
                **kwargs,
            )

        # Note: self.base_url already includes /api/v1
        url = f"{self.base_url}/completions"
        data = {
            "model": model,
            "prompt": prompt,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
            "echo": echo,
            **kwargs,
        }

        if stop:
            data["stop"] = stop

        if logprobs:
            data["logprobs"] = logprobs

        # Helper function for the actual API call
        def _make_request():
            self.log.debug(f"Sending text completion request to model: {model}")
            response = requests.post(
                url,
                json=data,
                headers={"Content-Type": "application/json", **self._auth_headers()},
                timeout=timeout,
                proxies=proxies_for(url),
            )

            if response.status_code == 401:
                raise LemonadeAuthError(
                    "Lemonade returned 401 Unauthorized for /completions. "
                    "Verify LEMONADE_API_KEY is correct (currently "
                    f"{'set' if self.api_key else 'unset'})."
                )

            if response.status_code != 200:
                body = http_body_text(response)
                error_msg = (
                    f"Error in completions (status {response.status_code}): {body}"
                )
                self.log.error(error_msg)
                raise tag_http_failure(
                    LemonadeClientError(error_msg),
                    response.status_code,
                    body,
                    response.headers,
                )

            result = response.json()
            if "choices" in result and len(result["choices"]) > 0:
                token_count = len(result["choices"][0].get("text", ""))
                self.log.debug(
                    f"Text completion successful. "
                    f"Approximate response length: {token_count} characters"
                )

            return result

        def _request_with_retry():
            return self._call_with_retry(_make_request, "Text completion", model=model)

        # Same lease as chat: a request beside another one on a unified KV
        # pool can exhaust it and fail both.
        with self._model_slot_lease(model, shared=True):
            try:
                return _request_with_retry()
            except (requests.exceptions.RequestException, LemonadeClientError) as e:
                # Use helper to handle auto-download and retry (#2513: only
                # when *e* is actually the missing-model condition).
                return self._execute_with_auto_download(
                    _request_with_retry, model, auto_download, error=e
                )

    def _stream_completions_with_openai(
        self, model: str, **kwargs
    ) -> Generator[Dict[str, Any], None, None]:
        """:meth:`_stream_completions_leased`, holding the model's lease for
        the whole stream, as chat streaming does."""
        with self._model_slot_lease(model, shared=True):
            yield from self._stream_completions_leased(model=model, **kwargs)

    def _stream_completions_leased(
        self,
        model: str,
        prompt: str,
        temperature: float = 0.7,
        max_tokens: int = 1000,
        stop: Optional[Union[str, List[str]]] = None,
        echo: bool = False,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
        logprobs: Optional[bool] = None,
        auto_download: bool = True,
        **kwargs,
    ) -> Generator[Dict[str, Any], None, None]:
        """
        Stream completions using the OpenAI client.

        Returns chunks in the format:
        {
            "id": "...",
            "object": "text_completion",
            "created": 1742927481,
            "model": "...",
            "choices": [{
                "index": 0,
                "text": "...",
                "finish_reason": null
            }]
        }
        """
        # Proactively ensure model is loaded before making request
        self._ensure_model_loaded(model, auto_download)

        # max_retries=0: retried by _model_retrier, as in _stream_chat_chunks.
        client = OpenAI(
            base_url=self.base_url,
            api_key=self.api_key or "lemonade",
            timeout=timeout,
            max_retries=0,
        )

        state = RetryState()
        try:
            self.log.debug(f"Starting streaming text completion with model: {model}")
            # Create request parameters
            request_params = {
                "model": model,
                "prompt": prompt,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stop": stop,
                "echo": echo,
                "stream": True,
                **kwargs,
            }

            if logprobs is not None:
                request_params["logprobs"] = logprobs

            def _open_stream() -> Generator[Dict[str, Any], None, None]:
                response = client.completions.create(**request_params)
                try:
                    for chunk in response:
                        yield chunk.model_dump()
                finally:
                    close = getattr(response, "close", None)
                    if callable(close):
                        close()

            tokens_generated = 0
            for chunk in self._model_retrier(model).stream(
                _open_stream,
                is_output=_chunk_carries_output,
                what="Streaming text completion",
                state=state,
            ):
                tokens_generated += 1
                yield chunk

            self.log.debug(
                f"Completed streaming text completion. Generated {tokens_generated} tokens."
            )

        except openai.AuthenticationError:
            raise LemonadeAuthError(
                "Lemonade rejected the API key (401 Unauthorized) on "
                "streaming text completions. Verify LEMONADE_API_KEY is correct."
            )
        except (openai.APIError, openai.APIConnectionError, openai.RateLimitError) as e:
            error_type = e.__class__.__name__
            self.log.error(f"OpenAI {error_type}: {str(e)}")
            raise attach_retry_state(
                LemonadeClientError(f"OpenAI {error_type}: {str(e)}"), state
            )
        except Exception as e:
            self.log.error(f"Error in OpenAI completion streaming: {str(e)}")
            raise attach_retry_state(
                LemonadeClientError(f"Error in OpenAI completion streaming: {str(e)}"),
                state,
            )
        finally:
            self._record_retries(state)

    @guard_inference(default_model=lambda self: self.model or DEFAULT_EMBEDDING_MODEL)
    def embeddings(
        self,
        input_texts: Union[str, List[str]],
        model: Optional[str] = None,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
    ) -> Dict[str, Any]:
        """
        Generate embeddings for input text(s) using Lemonade server.

        Args:
            input_texts: Single string or list of strings to embed
            model: Embedding model to use (defaults to self.model or DEFAULT_EMBEDDING_MODEL)
            timeout: Request timeout in seconds

        Returns:
            Dict with 'data' containing list of embedding vectors
        """
        embedding_model = model or self.model or DEFAULT_EMBEDDING_MODEL
        # Memory and RAG embed first in a session: a restart of GAIA's server
        # under them is waited out like a chat turn's.
        return self._survive_gaia_lemonade_stop(
            lambda: self._embeddings_once(input_texts, embedding_model, timeout),
            embedding_model,
        )

    def _embeddings_once(
        self, input_texts: Union[str, List[str]], embedding_model: str, timeout: int
    ) -> Dict[str, Any]:
        """One :meth:`embeddings` call, without the restart guard."""
        self._follow_gaia_lemonade()
        try:
            # Ensure input is a list
            if isinstance(input_texts, str):
                input_texts = [input_texts]

            self._pin_llamacpp_backend(embedding_model)

            payload = {"model": embedding_model, "input": input_texts}

            url = f"{self.base_url}/embeddings"
            try:
                return self._send_request("POST", url, data=payload, timeout=timeout)
            except Exception as e:
                if embedding_model not in EMBEDDER_MODELS or not self._is_model_error(
                    e
                ):
                    raise
                # Another GAIA process reloads the embedder around an indexing
                # job; a request landing in that gap finds no model loaded.
                self.log.warning(
                    f"Embedding model '{embedding_model}' was not loaded when the "
                    f"request arrived ({e}); loading it and sending the request "
                    "once more."
                )
            active_model = self.model
            try:
                self.load_model(embedding_model, prompt=False)
            finally:
                self.model = active_model
            return self._send_request("POST", url, data=payload, timeout=timeout)

        except Exception as e:
            self.log.error(f"Error generating embeddings: {str(e)}")
            raise LemonadeClientError(f"Error generating embeddings: {str(e)}") from e

    def _pin_llamacpp_backend(self, model_name: str) -> None:
        """Load *model_name* once per process on its backend, saving the choice.

        ``/embeddings`` makes Lemonade load the model itself from its saved
        options, so the saved backend must be one that loads on this machine —
        and a CPU pin saved by an older GAIA is replaced by the GPU here. On
        the user's own server, where nothing is saved, it is loaded whenever
        it isn't resident. On macOS only the ubatch is saved.
        """
        if model_name not in EMBEDDER_MODELS:
            return
        if self.is_users_server():
            # Nothing is saved on a server the user runs, so a reload Lemonade
            # does on its own would drop GAIA's options: load it here instead.
            if self.check_model_loaded(model_name):
                return
        else:
            with _PINNED_BACKENDS_LOCK:
                if (self.base_url, model_name) in _PINNED_BACKENDS:
                    return
        active_model = self.model
        try:
            self.load_model(model_name, prompt=False)
        finally:
            self.model = active_model

    @guard_inference()
    def rerank(
        self,
        query: str,
        documents: List[str],
        model: str,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
    ) -> Dict[str, Any]:
        """Score *documents* against *query* with a downloaded Lemonade reranker.

        The caller chooses a model from the downloaded catalog. This method does
        not pull models, so a retrieval feature can never start a surprise model
        download.
        """
        if not query.strip():
            raise ValueError("Reranking query must not be empty.")
        if not documents:
            raise ValueError("Reranking requires at least one document.")
        if not model.strip():
            raise ValueError("Reranking requires a model ID.")
        return self._send_request(
            "POST",
            f"{self.base_url}/rerank",
            data={"model": model, "query": query, "documents": documents},
            timeout=timeout,
        )

    @guard_inference()
    def generate_audio(
        self,
        payload: Dict[str, Any],
        output_path: Union[str, Path],
        *,
        timeout: int = 1800,
    ) -> None:
        """Stream WAV bytes with the model-slot lease held through the last chunk.

        Lemonade loads a downloaded audio model on the generation request. The
        lease covers both that implicit load and the full response transfer.
        Validation and the final atomic rename are the caller's responsibility.
        """
        from gaia.daemon.broker_client import BrokerUnavailableError, LeaseWaitCancelled

        model = payload.get("model")
        if not isinstance(model, str) or not model:
            raise LemonadeClientError("Audio generation requires a model ID.")
        try:
            with self._model_slot_lease(model, request_timeout=timeout):
                with requests.post(
                    f"{self.base_url}/audio/generations",
                    json=payload,
                    headers={
                        "Content-Type": "application/json",
                        **self._auth_headers(),
                    },
                    timeout=(10, timeout),
                    stream=True,
                    proxies=proxies_for(self.base_url),
                ) as response:
                    if response.status_code == 401:
                        raise LemonadeAuthError("Lemonade rejected the API key (401).")
                    if response.status_code >= 400:
                        raise LemonadeClientError(
                            f"Lemonade audio generation failed ({response.status_code}): "
                            f"{response.text[:600]}"
                        )
                    if "json" in response.headers.get("Content-Type", "").lower():
                        raise LemonadeClientError(
                            "Expected WAV audio but received a JSON response from Lemonade."
                        )
                    with Path(output_path).open("wb") as output:
                        for chunk in response.iter_content(chunk_size=64 * 1024):
                            if chunk:
                                output.write(chunk)
        except requests.RequestException as exc:
            raise LemonadeClientError(f"Lemonade audio request failed: {exc}") from exc
        except (BrokerUnavailableError, LeaseWaitCancelled) as exc:
            raise LemonadeClientError(f"Audio model-slot lease failed: {exc}") from exc

    # =========================================================================
    # Image Generation (Stable Diffusion)
    # =========================================================================

    # Supported SD configurations
    SD_MODELS = ["SD-1.5", "SD-Turbo", "SDXL-Base-1.0", "SDXL-Turbo"]
    SD_SIZES = ["512x512", "768x768", "1024x1024"]

    # Model-specific defaults
    SD_MODEL_DEFAULTS = {
        "SD-1.5": {"steps": 20, "cfg_scale": 7.5, "size": "512x512"},
        "SD-Turbo": {"steps": 4, "cfg_scale": 1.0, "size": "512x512"},
        "SDXL-Base-1.0": {"steps": 20, "cfg_scale": 7.5, "size": "1024x1024"},
        "SDXL-Turbo": {"steps": 4, "cfg_scale": 1.0, "size": "512x512"},
    }

    @guard_inference()
    def generate_image(
        self,
        prompt: str,
        model: str = "SDXL-Turbo",
        size: Optional[str] = None,
        steps: Optional[int] = None,
        cfg_scale: Optional[float] = None,
        seed: Optional[int] = None,
        timeout: int = 300,
    ) -> Dict[str, Any]:
        """
        Generate an image with a downloaded Lemonade image model.

        Args:
            prompt: Text description of the image to generate
            model: Exact model ID (legacy Stable Diffusion or downloaded TheNoise)
            size: Optional WIDTHxHEIGHT; legacy SD models have historical defaults
            steps: Optional steps; legacy SD models have historical defaults
            cfg_scale: Optional guidance; legacy SD models have historical defaults
            seed: Optional reproducibility seed (randomized for legacy SD)
            timeout: Request timeout in seconds

        Returns:
            Dict with 'data' containing list of generated images in b64_json format

        Raises:
            LemonadeClientError: If generation fails or invalid parameters

        Example:
            # Photorealistic with SDXL-Base-1.0 (auto-settings)
            result = client.generate_image(
                prompt="a sunset over mountains, golden hour, photorealistic",
                model="SDXL-Base-1.0"
            )

            # Fast stylized with SDXL-Turbo
            result = client.generate_image(
                prompt="cyberpunk city",
                model="SDXL-Turbo"
            )
        """
        # Lemonade routes image models by deployment label, not by the SD
        # engine. TheNoise models belong here too. Discover non-legacy models
        # instead of imposing the fixed SD-1.5 / SDXL model allowlist on them.
        legacy_sd = model in self.SD_MODELS
        if not legacy_sd and not any(
            entry.get("id") == model for entry in self.list_sd_models()
        ):
            raise LemonadeClientError(
                f"Invalid or not downloaded image model '{model}'. "
                "Use list_sd_models() to choose a downloaded image model."
            )

        # Preserve historical defaults for the four legacy models. Newer
        # recipes (including thenoise) declare their own image_defaults in
        # Lemonade; sending 20 steps / CFG 7.5 would break distilled models.
        if legacy_sd:
            defaults = self.SD_MODEL_DEFAULTS[model]
            size = size or defaults["size"]
            steps = steps if steps is not None else defaults["steps"]
            cfg_scale = cfg_scale if cfg_scale is not None else defaults["cfg_scale"]
            if size not in self.SD_SIZES:
                raise LemonadeClientError(
                    f"Invalid size '{size}'. Choose from: {self.SD_SIZES}"
                )
        elif size is not None and not re.fullmatch(r"[1-9]\d{1,4}x[1-9]\d{1,4}", size):
            raise LemonadeClientError(f"Invalid size '{size}'. Expected WIDTHxHEIGHT.")

        try:
            # Keep the historical random-seed behaviour for legacy SD, but
            # omit the field for new models so their backend may choose.
            import random

            if legacy_sd and seed is None:
                seed = random.randint(0, 2**32 - 1)

            payload = {
                "prompt": prompt,
                "model": model,
                "n": 1,
                "response_format": "b64_json",
            }
            for key, value in (
                ("size", size),
                ("cfg_scale", cfg_scale),
                ("steps", steps),
                ("seed", seed),
            ):
                if value is not None:
                    payload[key] = value

            self.log.info(
                f"Generating image: model={model}, size={size}, steps={steps}, cfg={cfg_scale}"
            )
            url = f"{self.base_url}/images/generations"
            response = self._send_request("POST", url, data=payload, timeout=timeout)

            return response

        except LemonadeClientError:
            raise
        except Exception as e:
            self.log.error(f"Error generating image: {str(e)}")
            raise LemonadeClientError(f"Error generating image: {str(e)}")

    IMAGE_EDIT_DEFAULT_MODEL = "Flux-2-Klein-4B"
    IMAGE_UPSCALE_DEFAULT_MODEL = "RealESRGAN-x4plus"

    @staticmethod
    def _image_path(
        image_path: Union[str, Path], *, allowed_suffixes: set[str], endpoint: str
    ) -> Path:
        """Return an existing source image accepted by one image endpoint."""
        path = Path(image_path).expanduser()
        if not path.is_file():
            raise LemonadeClientError(f"Image file does not exist: {path}")
        if path.suffix.lower() not in allowed_suffixes:
            suffixes = ", ".join(sorted(allowed_suffixes))
            raise LemonadeClientError(
                f"{endpoint} requires an image with one of: {suffixes}."
            )
        return path

    def _image_response(
        self, response: requests.Response, *, endpoint: str
    ) -> Dict[str, Any]:
        """Return a JSON image response without exposing credential-bearing errors."""
        if response.status_code == 401:
            raise LemonadeAuthError(
                "Lemonade returned 401 Unauthorized. Verify LEMONADE_API_KEY."
            )
        if response.status_code >= 400:
            raise LemonadeClientError(
                f"Request to {endpoint} failed with status {response.status_code}: "
                f"{http_body_text(response)}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise LemonadeClientError(
                "Lemonade returned a non-JSON image response."
            ) from exc

    def _post_image_multipart(
        self,
        endpoint: str,
        image_path: Union[str, Path],
        fields: Dict[str, Any],
        *,
        timeout: int,
    ) -> Dict[str, Any]:
        """POST an image and fields to a Lemonade multipart endpoint."""
        from gaia.llm.lemonade_choice import setup_change_refusal

        path = self._image_path(
            image_path,
            allowed_suffixes={".png", ".jpg", ".jpeg"},
            endpoint="Image editing",
        )
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        refusal = setup_change_refusal(url, "POST", fields)
        if refusal:
            raise UsersServerUnchangedError(refusal)
        try:
            with path.open("rb") as image_file:
                response = requests.post(
                    url,
                    data=fields,
                    files={
                        "image": (path.name, image_file, "application/octet-stream")
                    },
                    headers=self._auth_headers(),
                    timeout=(10, timeout),
                    proxies=proxies_for(url),
                )
            return self._image_response(response, endpoint=endpoint)
        except requests.RequestException as exc:
            raise LemonadeClientError(f"Lemonade image request failed: {exc}") from exc

    def _post_image_json(
        self,
        endpoint: str,
        payload: Dict[str, Any],
        *,
        timeout: int,
    ) -> Dict[str, Any]:
        """POST a JSON request to a Lemonade image endpoint."""
        from gaia.llm.lemonade_choice import setup_change_refusal

        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        refusal = setup_change_refusal(url, "POST", payload)
        if refusal:
            raise UsersServerUnchangedError(refusal)
        try:
            response = requests.post(
                url,
                json=payload,
                headers={"Content-Type": "application/json", **self._auth_headers()},
                timeout=(10, timeout),
                proxies=proxies_for(url),
            )
            return self._image_response(response, endpoint=endpoint)
        except requests.RequestException as exc:
            raise LemonadeClientError(f"Lemonade image request failed: {exc}") from exc

    @guard_inference()
    def edit_image(
        self,
        image_path: Union[str, Path],
        prompt: str,
        model: str = IMAGE_EDIT_DEFAULT_MODEL,
        size: Optional[str] = None,
        n: int = 1,
        timeout: int = 900,
    ) -> Dict[str, Any]:
        """Edit a PNG or JPEG with Lemonade's OpenAI-compatible endpoint."""
        if not isinstance(prompt, str) or not prompt.strip():
            raise LemonadeClientError("Image editing requires a non-empty prompt.")
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 10:
            raise LemonadeClientError("Image editing requires n between 1 and 10.")
        if size is not None and not re.fullmatch(r"[1-9]\d{0,3}x[1-9]\d{0,3}", size):
            raise LemonadeClientError(
                "Image editing size must use WIDTHxHEIGHT, e.g. 1024x1024."
            )
        fields: Dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "n": n,
            "response_format": "b64_json",
        }
        if size is not None:
            fields["size"] = size
        return self._post_image_multipart(
            "images/edits", image_path, fields, timeout=timeout
        )

    @guard_inference()
    def upscale_image(
        self,
        image_path: Union[str, Path],
        model: str = IMAGE_UPSCALE_DEFAULT_MODEL,
        timeout: int = 900,
    ) -> Dict[str, Any]:
        """Upscale a PNG through Lemonade's base64-JSON endpoint."""
        path = self._image_path(
            image_path,
            allowed_suffixes={".png"},
            endpoint="Image upscaling",
        )
        payload = {
            "image": base64.b64encode(path.read_bytes()).decode("ascii"),
            "model": model,
        }
        return self._post_image_json("images/upscale", payload, timeout=timeout)

    @guard_inference()
    def generate_3d_model(
        self,
        image: str,
        model: str = "TRELLIS-3D",
        resolution: int = 512,
        seed: int = 42,
        bg_removal: str = "threshold",
        timeout: int = 1800,
    ) -> bytes:
        """Generate a GLB mesh from a base64-encoded input image.

        The 3D endpoint is deliberately opt-in and never downloads a model on
        behalf of an agent.  Lemonade returns a binary glTF (GLB) document.
        """
        if not isinstance(image, str) or not image:
            raise LemonadeClientError("3D generation requires a base64 image.")
        if resolution not in {512, 1024, 1536}:
            raise LemonadeClientError("3D resolution must be 512, 1024, or 1536.")
        if not isinstance(seed, int):
            raise LemonadeClientError("3D seed must be an integer.")
        if bg_removal not in {"threshold", "rembg", "none"}:
            raise LemonadeClientError(
                "3D background removal must be threshold, rembg, or none."
            )

        catalog = self.list_models(show_all=True)
        entries = catalog.get("data") or []
        selected = next((entry for entry in entries if entry.get("id") == model), None)
        if selected is None:
            raise LemonadeClientError(
                f"3D model '{model}' is not registered in Lemonade. "
                "Install/register a TRELLIS model, then retry."
            )
        if selected.get("downloaded") is not True:
            raise LemonadeClientError(
                f"3D model '{model}' is not downloaded. Download it in Lemonade "
                "first; GAIA will not silently download a multi-GB 3D model."
            )
        labels = set(selected.get("labels") or [])
        if "3d" not in labels and selected.get("recipe") != "trellis":
            raise LemonadeClientError(
                f"Lemonade model '{model}' is not labelled as a TRELLIS 3D model."
            )

        payload = {
            "model": model,
            "image": image,
            "resolution": resolution,
            "seed": seed,
            "bg_removal": bg_removal,
        }
        try:
            response = requests.post(
                f"{self.base_url}/3d/generations",
                json=payload,
                headers={"Content-Type": "application/json", **self._auth_headers()},
                timeout=(10, timeout),
                proxies=proxies_for(self.base_url),
            )
            if response.status_code == 401:
                raise LemonadeAuthError("Lemonade rejected the API key (401).")
            if response.status_code >= 400:
                raise LemonadeClientError(
                    f"Lemonade 3D generation failed ({response.status_code}): "
                    f"{http_body_text(response)[:600]}"
                )
            mesh = response.content
            if not mesh.startswith(b"glTF"):
                raise LemonadeClientError(
                    "Lemonade returned a non-GLB response for 3D generation."
                )
            return mesh
        except LemonadeClientError:
            raise
        except requests.RequestException as exc:
            raise LemonadeClientError(f"Lemonade 3D request failed: {exc}") from exc

    IMAGE_VARIATION_DEFAULT_MODEL = "Flux-2-Klein-4B"

    @guard_inference()
    def create_image_variation(
        self,
        image_path: Union[str, Path],
        model: str = IMAGE_VARIATION_DEFAULT_MODEL,
        size: Optional[str] = None,
        n: int = 1,
        timeout: int = 900,
    ) -> Dict[str, Any]:
        """Generate *n* variations of a PNG with ``POST /images/variations``.

        Args:
            image_path: Local PNG to vary. Lemonade's variations endpoint
                accepts PNG only.
            model: Image model, e.g. ``Flux-2-Klein-4B`` or ``SD-Turbo``.
            size: Output ``WIDTHxHEIGHT``; Lemonade defaults to ``512x512``.
            n: Number of variations, 1-10 (Lemonade rejects anything else).
            timeout: Request timeout in seconds; CPU inference takes minutes.

        Returns:
            The server reply: ``{"data": [{"b64_json": ...}, ...]}``.

        Raises:
            LemonadeClientError: Bad arguments, a missing or non-PNG file, or a
                failed request.
        """
        path = check_image_variation_request(image_path, n, size)

        fields: Dict[str, Any] = {
            "model": model,
            "n": str(n),
            "response_format": "b64_json",
        }
        if size is not None:
            fields["size"] = size

        url = f"{self.base_url}/images/variations"
        self.log.info(f"Creating {n} image variation(s): model={model}, size={size}")
        try:
            with path.open("rb") as image_file:
                response = requests.post(
                    url,
                    data=fields,
                    files={"image": (path.name, image_file, "image/png")},
                    headers=self._auth_headers(),
                    timeout=(10, timeout),
                    proxies=proxies_for(url),
                )
        except requests.RequestException as exc:
            raise LemonadeClientError(
                f"Lemonade image-variation request failed: {exc}"
            ) from exc

        if response.status_code == 401:
            raise LemonadeAuthError(
                "Lemonade returned 401 Unauthorized. Verify LEMONADE_API_KEY."
            )
        if response.status_code >= 400:
            raise LemonadeClientError(
                f"Lemonade image variation failed ({response.status_code}): "
                f"{http_body_text(response)[:600]}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise LemonadeClientError(
                "Lemonade returned a non-JSON reply for image variations."
            ) from exc

    def list_sd_models(self, show_all: bool = False) -> List[Dict[str, Any]]:
        """Discover image-generation models served by Lemonade, including TheNoise.

        By default list only downloaded models, so an agent does not silently
        start a multi-GB download. Use ``show_all=True`` for discovery.
        """
        try:
            models = self.list_models(show_all=show_all)
            sd_models = [
                m
                for m in models.get("data", [])
                if m.get("id") in self.SD_MODELS
                or "image" in (m.get("labels") or [])
                or m.get("recipe") in {"sd-cpp", "thenoise"}
            ]
            return sd_models
        except Exception as e:
            self.log.error(f"Error listing SD models: {str(e)}")
            raise LemonadeClientError(f"Error listing SD models: {str(e)}")

    def list_models(
        self, show_all: bool = False, timeout=CATALOG_TIMEOUT
    ) -> Dict[str, Any]:
        """
        List available models from the server.

        Args:
            show_all: If True, returns full catalog including models not yet downloaded.
                      If False (default), returns only downloaded models.
                      When True, response includes additional fields:
                      - name: Human-readable model name
                      - downloaded: Boolean indicating local availability
                      - labels: Array of descriptive tags (e.g., "hot", "cpu", "hybrid")

        Returns:
            Dict containing the list of available models

        Examples:
            # List only downloaded models
            downloaded = client.list_models()

            # List full catalog for model discovery
            all_models = client.list_models(show_all=True)
            available = [m for m in all_models["data"] if not m.get("downloaded")]
        """
        url = f"{self.base_url}/models"
        if show_all:
            url += "?show_all=true"
        catalog = self._send_request("get", url, timeout=timeout)
        self._check_model_list_shape(catalog)
        self.remember_model_metadata(catalog["data"])
        record_cloud_models(catalog)
        return catalog

    def remember_model_metadata(self, entries: Iterable[Dict[str, Any]]) -> None:
        """Cache ``/models`` entries already read, exactly as ``list_models`` does.

        Lets ``cloud_model_provider`` name a runtime-discovered provider for these
        ids without reading the catalog again.
        """
        for entry in entries:
            if entry.get("id"):
                self._model_metadata.setdefault(entry["id"], {}).update(entry)

    def _check_model_list_shape(self, catalog: Any) -> None:
        """Raise ``LemonadeClientError`` unless *catalog* is ``{"data": [{...}]}``."""
        if not isinstance(catalog, dict):
            got = f"a JSON {_json_type_name(catalog)}"
        elif not isinstance(catalog.get("data"), list):
            got = (
                f"'data' as a JSON {_json_type_name(catalog['data'])}"
                if "data" in catalog
                else "an object with no 'data' field"
            )
        else:
            bad = next(
                (
                    (i, e)
                    for i, e in enumerate(catalog["data"])
                    if not isinstance(e, dict)
                ),
                None,
            )
            if bad is None:
                return
            got = f"entry {bad[0]} of 'data' as a JSON {_json_type_name(bad[1])}"
        raise ModelListShapeError(
            f"The model list{self._from_server()} isn't in the expected shape: "
            f"expected an object whose 'data' is a list of model objects, got "
            f"{got}. Check that LEMONADE_BASE_URL points at Lemonade Server and "
            "that it is up to date; see "
            "https://amd-gaia.ai/docs/reference/troubleshooting"
        )

    def cloud_model_provider(self, model: str) -> Optional[str]:
        """Return the provider for a built-in or previously discovered cloud model.

        The catalog is shared across clients, so a new client still recognises a
        model another client discovered, before it has read the catalog itself.
        """
        metadata = self._model_metadata.get(model)
        if metadata is None and is_cloud_model(model):
            metadata = {"recipe": CLOUD_RECIPE}
        return cloud_model_provider(model, metadata)

    def _from_server(self) -> str:
        """`` from the model server at host:port`` for an error, or ``""``.

        Says "model server", not Lemonade: the base URL may be any
        OpenAI-compatible endpoint, and nothing here tells them apart.
        """
        label = _endpoint_label(self.base_url)
        return f" from the model server at {label}" if label else ""

    def _cloud_refusal_body(
        self, request_params: Dict[str, Any], refused: int = 403
    ) -> Optional[str]:
        """The provider's error body for a stream it refused with status *refused*.

        Sends *request_params* once without streaming, capped at one output
        token, only to read why; its answer is never used. ``None`` when it
        does not come back with that status and a body.
        """
        payload = {
            k: v
            for k, v in request_params.items()
            if k not in ("stream", "stream_options", "extra_body")
        }
        payload.update(request_params.get("extra_body") or {})
        payload.update(stream=False, max_completion_tokens=1)
        try:
            response = requests.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers={"Content-Type": "application/json", **self._auth_headers()},
                timeout=30,
                proxies=proxies_for(self.base_url),
            )
        except requests.exceptions.RequestException as e:
            self.log.warning(
                "Could not ask the cloud provider why it refused the stream "
                "(HTTP %s): %s",
                refused,
                type(e).__name__,
            )
            return None
        if response.status_code != refused:
            self.log.warning(
                "The cloud provider refused a stream with HTTP %s but answered "
                "a one-token check with HTTP %s.",
                refused,
                response.status_code,
            )
            return None
        return http_body_text(response)

    def _cloud_failure(
        self,
        status: Optional[int],
        model: str,
        reason: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        body: Any = None,
    ) -> LemonadeClientError:
        """The error for a failed cloud call; a 404 is also recorded per model.

        *reasoning_effort* is the effort the request sent, if any: a 400 then
        names it, since the provider body that would say why is not shown.
        *body* is the provider's error body, read only to classify the failure.
        """
        error = _cloud_request_error(
            status,
            self.cloud_model_provider(model),
            reason,
            model,
            endpoint=_endpoint_label(self.base_url),
            body=body,
        )
        # Status and GAIA's own reading only: an upstream body can reflect secrets, so it never reaches disk.
        log.warning(
            "Cloud call to %s failed (HTTP %s, %s)",
            model,
            status,
            type(error).__name__,
        )
        if (
            status == 400
            and reasoning_effort is not None
            and not isinstance(
                error, (CloudContextOverflowError, CloudContentFilteredError)
            )
        ):
            error = LemonadeClientError(
                f"{error} The request asked {model} to reason "
                f"(reasoning_effort={reasoning_effort}), which it may not accept "
                "at that level. If you set cloud_reasoning_effort, change it to "
                "another level, or to off, in ~/.gaia/config.json."
            )
        if isinstance(error, CloudModelUnavailableError):
            remember_cloud_availability(model, ok=False)
        error.http_status = status
        return error

    def refresh_cloud_models(self) -> Dict[str, Dict[str, Any]]:
        """Re-read the catalog so cloud-model classification is current.

        Returns the discovered cloud models keyed by id.
        """
        self.list_models()
        # Snapshot the global first: iterating it directly can raise
        # "dictionary changed size" if another thread rebuilds mid-iteration.
        snapshot = _CLOUD_MODELS
        return {mid: dict(info) for mid, info in snapshot.items()}

    def _is_cloud_model(self, model: str) -> bool:
        """Cloud check that warms the catalog once when the id could match.

        Local ids short-circuit on ``may_be_cloud_model`` without any request.

        An id the catalog does not list is treated as cloud only when its
        namespace matches a REGISTERED gateway provider. Discovery runs only
        once a provider has a working token, so an absent or expired one leaves
        gateway models out of the catalog — and falling through to the local
        path then reports "model not found, run `gaia init` to reinstall it",
        sending the user to fix the wrong thing.

        Matching on the provider namespace rather than "has a dot" matters: a
        legitimate local checkpoint like ``Llama-3.2-1B-Instruct-Hybrid`` can be
        missing from a device-filtered catalog, and calling it cloud would
        silently skip the download it actually needs.
        """
        if is_cloud_model(model):
            return True
        if not may_be_cloud_model(model):
            return False
        try:
            catalog = self.list_models()
        except LemonadeClientError as e:
            # Re-raise with context rather than guessing. Returning False here
            # sent gateway models down the local download path, which fails
            # with an unrelated message.
            raise LemonadeClientError(
                f"Could not read Lemonade's model catalog at {redact_url_userinfo(self.base_url)} to "
                f"determine whether '{model}' is gateway-hosted: {e}. "
                f"Try again in a moment. {APP_RESTART_HINT}"
            ) from e
        if is_cloud_model(model):
            return True

        # Not in the catalog. Only claim it for a gateway whose namespace is
        # actually registered.
        provider = model.split(".", 1)[0]
        if provider not in known_cloud_providers():
            return False
        known_locally = any(
            _model_ids_match(entry.get("id"), model)
            for entry in (catalog.get("data") or [])
        )
        if not known_locally:
            self.log.debug(
                f"'{model}' names registered gateway provider '{provider}' but "
                f"is absent from the catalog; treating it as gateway-hosted so "
                f"the error names the real cause"
            )
        return not known_locally

    def get_model_max_context_window(
        self,
        model_id: str,
        status: Optional["LemonadeStatus"] = None,
        *,
        allow_catalog_lookup: bool = True,
    ) -> Optional[int]:
        """Trained context ceiling for *model_id* (Lemonade's ``max_context_window``).

        The value is read from the model's own GGUF metadata, not GAIA's
        requested ctx_size — it's only populated once Lemonade has resolved
        that metadata (already loaded, or previously downloaded). Returns
        ``None`` when unresolved (e.g. an undownloaded model); callers must
        treat that as "unknown", never as "no ceiling" (#2992).

        Args:
            model_id: Model identifier to look up.
            status: An already-fetched :class:`LemonadeStatus` — checked
                first (no extra HTTP call) via its enriched ``loaded_models``.
            allow_catalog_lookup: When the model isn't in *status*, fall back
                to a ``list_models(show_all=True)`` catalog query. Set False
                for a best-effort, no-network-call check (e.g. a hot loop
                that already pays for one HTTP round trip per call).
        """
        if status is not None:
            entry = self._find_loaded_entry(status, model_id)
            if entry is not None:
                ceiling = entry.get("max_context_window")
                if ceiling:
                    return int(ceiling)

        if not allow_catalog_lookup:
            return None

        try:
            catalog = self.list_models(show_all=True).get("data", [])
        except LemonadeClientError as e:
            self.log.debug(f"Could not query model catalog for {model_id!r}: {e}")
            return None
        for m in catalog:
            if _model_ids_match(m.get("id"), model_id):
                ceiling = m.get("max_context_window")
                return int(ceiling) if ceiling else None
        return None

    def pull_model(
        self,
        model_name: str,
        checkpoint: Optional[str] = None,
        recipe: Optional[str] = None,
        reasoning: Optional[bool] = None,
        mmproj: Optional[str] = None,
        embedding: Optional[bool] = None,
        timeout: int = DEFAULT_MODEL_LOAD_TIMEOUT,
        vision: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Install a model on the server.

        Args:
            model_name: Model name to install
            checkpoint: HuggingFace checkpoint to install (for registering new models)
            recipe: Lemonade API recipe to load the model with (for registering new models)
            reasoning: Whether the model is a reasoning model (for registering new models)
            mmproj: Multimodal Projector file for vision models (for registering new models)
            embedding: Whether the model is an embedding model — sets the
                'embeddings' label on registration (for registering new models)
            timeout: Request timeout in seconds (longer for model installation)
            vision: Whether the model accepts images (for registering new models)

        Returns:
            Dict containing the status of the pull operation

        Raises:
            LemonadeClientError: If the model installation fails
        """
        if self.cloud_model_provider(model_name):
            raise LemonadeClientError(
                f"Cloud model '{model_name}' cannot be downloaded. "
                "Connect its provider in the TUI provider settings, then select "
                "a discovered model with /model."
            )
        self.log.info(f"Installing {model_name}")
        self.ensure_npu_backend(model_name)
        self.ensure_engine_backend(model_name)

        model_name, registration = _pull_registration(
            model_name,
            {
                "checkpoint": checkpoint,
                "recipe": recipe,
                "reasoning": reasoning,
                "mmproj": mmproj,
                "embedding": embedding,
                "vision": vision,
            },
        )
        checkpoint, recipe = registration["checkpoint"], registration["recipe"]
        reasoning, mmproj = registration["reasoning"], registration["mmproj"]
        embedding, vision = registration["embedding"], registration["vision"]

        request_data = {"model_name": model_name}

        if checkpoint:
            request_data["checkpoint"] = checkpoint
        if recipe:
            request_data["recipe"] = recipe
        if reasoning is not None:
            request_data["reasoning"] = reasoning
        if mmproj:
            request_data["mmproj"] = mmproj
        if embedding is not None:
            request_data["embedding"] = embedding
        if vision is not None:
            request_data["vision"] = vision

        url = f"{self.base_url}/pull"
        try:
            response = self._send_request("post", url, request_data, timeout=timeout)
            self.log.info(f"Installed {model_name} successfully: response={response}")
            return response
        except Exception as e:
            message = explain_tls_failure(f"Failed to install {model_name}: {e}")
            self.log.error(message)
            raise LemonadeClientError(message)

    def install_backend(
        self, spec: str, force: bool = False, timeout: int = 300
    ) -> Dict[str, Any]:
        """Install a Lemonade backend.

        Args:
            spec: Backend specification in recipe:backend format
                (e.g. 'flm:npu', 'llamacpp:vulkan')
            force: Bypass hardware filtering checks, and download even when
                Lemonade would keep an installed older version
            timeout: Request timeout in seconds (backend installation can be slow)

        Returns:
            Dict containing installation status

        Raises:
            ValueError: If *spec* is not in ``recipe:backend`` form
            LemonadeClientError: If the installation fails

        Examples:
            client.install_backend("flm:npu")
            client.install_backend("llamacpp:vulkan")
            client.install_backend("llamacpp:rocm", force=True)
        """
        self.log.info(f"Installing backend: {spec}")
        recipe, backend = split_backend_spec(spec)
        request_data: Dict[str, Any] = {"recipe": recipe, "backend": backend}
        if force:
            request_data["force"] = True
        url = f"{self.base_url}/install"
        try:
            response = self._send_request("post", url, request_data, timeout=timeout)
            self.log.info(f"Installed backend {spec}: {response}")
            return response
        except Exception as e:
            raise LemonadeClientError(
                explain_tls_failure(f"Failed to install backend {spec}: {e}")
            ) from e

    def install_backend_current(self, spec: str, timeout: int = 300) -> Dict[str, Any]:
        """Install or update *spec*, and return its ``/system-info`` status after.

        Lemonade can report success yet keep an older backend, so one still
        short of ``installed`` is installed once more with ``force``.
        """
        recipe, backend = split_backend_spec(spec)
        self.install_backend(spec, timeout=timeout)
        status = _backend_entry(self.get_system_info(), recipe, backend)
        if status.get("state") in _BACKEND_FIXABLE_STATES:
            self.log.warning(
                "Lemonade kept %s at %s (%s) after installing it; installing "
                "again with force",
                spec,
                status.get("version") or "no version",
                status.get("state"),
            )
            self.install_backend(spec, force=True, timeout=timeout)
            status = _backend_entry(self.get_system_info(), recipe, backend)
        return status

    def ensure_npu_backend(self, model_name: str) -> None:
        """Make the FLM backend *model_name* needs ready, if it is an FLM model.

        Lemonade lists FLM models only while its backend state is exactly
        ``installed``, and answers a pull for an unlisted one with a misleading
        ``user`` namespace error. So the backend is installed or updated
        (:meth:`install_backend_current`) and checked again. Raises
        :class:`LemonadeClientError` on a PC that cannot run the backend, or
        when it is still not ready.
        """
        from gaia.llm.model_device import recipe_unavailable_reason

        if not runs_on_npu(model_name):
            return
        info = self.get_system_info()
        reason = recipe_unavailable_reason("flm", info)
        if reason:
            raise LemonadeClientError(f"{model_name} {reason}.")
        backend = _backend_entry(info, "flm", "npu")
        if backend.get("state") in _BACKEND_FIXABLE_STATES:
            backend = self.install_backend_current(
                NPU_BACKEND_SPEC, timeout=NPU_BACKEND_INSTALL_TIMEOUT
            )
        if backend.get("state") != "installed":
            raise LemonadeClientError(
                f"{model_name} can't download: {npu_runtime_not_ready(backend)}"
            )

    def ensure_engine_backend(self, model_name: str) -> None:
        """Install the engine *model_name* runs on, before its download.

        Lemonade installs Loom only on a model's first load, after the download;
        when GitHub refuses that install, the download was wasted. Installing it
        first fails in seconds instead. Raises :class:`EngineBackendError` when
        no backend for the engine ends up installed.
        """
        recipe = preinstalled_engine_recipe(model_name)
        # A user's own server may list the model before installing the
        # engine. Leave the setup to that server and only request a pull.
        if recipe and not self.is_users_server():
            self.ensure_recipe_backend(model_name, recipe)

    def ensure_recipe_backend(self, model_name: str, recipe: str) -> None:
        """Install a backend for a known recipe before an explicit download.

        Lemonade can hide the model until its engine is installed. Callers
        such as the media eval lane already know which recipe the model uses.
        """
        from gaia.llm.model_device import recipe_unavailable_reason

        info = self.get_system_info()
        reason = recipe_unavailable_reason(recipe, info)
        if reason:
            raise EngineBackendError(f"{model_name} can't download: {reason}.")
        recipes = info.get("recipes") if isinstance(info, dict) else None
        entry = recipes.get(recipe) if isinstance(recipes, dict) else None
        backends = entry.get("backends") if isinstance(entry, dict) else None
        backends = backends if isinstance(backends, dict) else {}
        if any(
            isinstance(b, dict) and b.get("state") == "installed"
            for b in backends.values()
        ):
            return
        choices = sorted(
            n
            for n, b in backends.items()
            if isinstance(b, dict) and b.get("state") in _BACKEND_FIXABLE_STATES
        )
        if not choices:
            raise EngineBackendError(
                f"{model_name} can't download: this Lemonade reports no {recipe} "
                "backend it can install on this PC. Update Lemonade, or choose "
                "another model."
            )
        preferred = entry.get("default_backend")
        name = preferred if preferred in choices else choices[0]
        spec = f"{recipe}:{name}"
        try:
            status = self.install_backend_current(
                spec, timeout=ENGINE_BACKEND_INSTALL_TIMEOUT
            )
        except LemonadeClientError as e:
            raise EngineBackendError(
                f"Lemonade couldn't install its {recipe} engine ({spec}), which "
                f"{model_name} runs on, so nothing was downloaded: {e}. "
                f"{engine_download_hint(recipe)}"
            ) from e
        if status.get("state") != "installed":
            detail = str(status.get("message") or "").strip().rstrip(".")
            said = str(status.get("state") or "not reported") + (
                f": {detail}" if detail else ""
            )
            raise EngineBackendError(
                f"Lemonade's {recipe} engine ({spec}), which {model_name} runs on, "
                f"isn't ready after installing it ({said}), so nothing was "
                f"downloaded. {engine_download_hint(recipe)}"
            )

    def get_recipe_status(self, recipe: str) -> Optional[Dict[str, Any]]:
        """Get the status of a specific recipe from system-info.

        The /v1/system-info endpoint returns a 'recipes' dict with per-recipe
        backend status including default_backend, backends state
        (unsupported/installable/update_required/installed), and compatible
        devices.

        Args:
            recipe: Recipe name (e.g. 'flm', 'llamacpp', 'whispercpp')

        Returns:
            Dict with recipe status, or None if recipe not found

        Examples:
            status = client.get_recipe_status("flm")
            if status and status.get("backends", {}).get("npu", {}).get("state") == "installed":
                print("FLM NPU backend is ready")
        """
        try:
            sysinfo = self.get_system_info()
            recipes = sysinfo.get("recipes", {})
            return recipes.get(recipe)
        except Exception as e:
            self.log.warning(f"Failed to get recipe status for {recipe}: {e}")
            return None

    def pull_model_stream(
        self,
        model_name: str,
        checkpoint: Optional[str] = None,
        recipe: Optional[str] = None,
        reasoning: Optional[bool] = None,
        vision: Optional[bool] = None,
        embedding: Optional[bool] = None,
        reranking: Optional[bool] = None,
        mmproj: Optional[str] = None,
    ) -> Generator[Dict[str, Any], None, None]:
        """
        Install a model on the server with streaming progress updates.

        This method streams Server-Sent Events (SSE) during the download,
        providing real-time progress information.

        Args:
            model_name: Model name to install
            checkpoint: HuggingFace checkpoint to install (for registering new models)
            recipe: Lemonade API recipe to load the model with (for registering new models)
            reasoning: Whether the model is a reasoning model (for registering new models)
            vision: Whether the model has vision capabilities (for registering new models)
            embedding: Whether the model is an embedding model (for registering new models)
            reranking: Whether the model is a reranking model (for registering new models)
            mmproj: Multimodal Projector file for vision models (for registering new models)

        Yields:
            Dict containing progress event data with fields:
            - event: "progress", "complete", or "error"
            - For "progress": file, file_index, total_files, bytes_downloaded, bytes_total, percent
            - For "complete": file_index, total_files, percent (100)
            - For "error": error message

        Raises:
            LemonadeClientError: If the model installation fails

        Example:
            for event in client.pull_model_stream("Qwen3-0.6B-GGUF"):
                if event["event"] == "progress":
                    print(f"Downloading: {event['percent']}%")
                elif event["event"] == "complete":
                    print("Done!")
        """
        if self.cloud_model_provider(model_name):
            raise LemonadeClientError(
                f"Cloud model '{model_name}' cannot be downloaded. "
                "Connect its provider in the TUI provider settings, then select "
                "a discovered model with /model."
            )
        self.log.info(f"Installing {model_name} with streaming progress")
        self.ensure_npu_backend(model_name)
        self.ensure_engine_backend(model_name)

        model_name, registration = _pull_registration(
            model_name,
            {
                "checkpoint": checkpoint,
                "recipe": recipe,
                "reasoning": reasoning,
                "mmproj": mmproj,
                "embedding": embedding,
                "vision": vision,
            },
        )
        checkpoint, recipe = registration["checkpoint"], registration["recipe"]
        reasoning, mmproj = registration["reasoning"], registration["mmproj"]
        embedding, vision = registration["embedding"], registration["vision"]

        request_data = {"model_name": model_name, "stream": True}

        if checkpoint:
            request_data["checkpoint"] = checkpoint
        if recipe:
            request_data["recipe"] = recipe
        if reasoning is not None:
            request_data["reasoning"] = reasoning
        if vision is not None:
            request_data["vision"] = vision
        if embedding is not None:
            request_data["embedding"] = embedding
        if reranking is not None:
            request_data["reranking"] = reranking
        if mmproj:
            request_data["mmproj"] = mmproj

        url = f"{self.base_url}/pull"

        connect_timeout = 30
        read_timeout = PULL_IDLE_TIMEOUT_S

        response = None
        reading = False
        is_cancelled = current_cancel_check()
        stopped = threading.Event()
        finished = threading.Event()

        def stop_watch() -> None:
            # A silent pull blocks in a read for up to PULL_IDLE_TIMEOUT_S;
            # closing the response is the only way to end that read early.
            while not finished.wait(_STOP_CHECK_SECONDS):
                if is_cancelled():
                    stopped.set()
                    _abort_stream(response)
                    return

        def cancelled() -> ModelDownloadCancelledError:
            return ModelDownloadCancelledError(
                f"Download of {model_name} stopped at your request."
            )

        def send() -> "requests.Response":
            return requests.post(
                url,
                json=request_data,
                headers={"Content-Type": "application/json", **self._auth_headers()},
                timeout=(connect_timeout, read_timeout),
                stream=True,
                proxies=proxies_for(url),
            )

        def send_unless_stopped() -> "requests.Response":
            """``send()`` on a worker, so Stop is not held up while Lemonade
            sits on the request before sending headers.

            After a Stop in that window the worker's POST stays open until
            headers arrive (then it is closed at once) or its read timeout
            (``PULL_IDLE_TIMEOUT_S``) ends it: bounded, and off the caller's
            thread.
            """
            outcome: Dict[str, Any] = {}
            answered = threading.Event()
            # Whoever runs second under this lock closes the response: the
            # worker if Stop came first, the caller if the answer did.
            handoff = threading.Lock()

            def run() -> None:
                try:
                    reply = send()
                    with handoff:
                        outcome["response"] = reply
                        if stopped.is_set():
                            reply.close()
                except BaseException as e:  # pylint: disable=broad-except
                    outcome["error"] = e  # re-raised on the caller's thread
                finally:
                    answered.set()

            threading.Thread(target=run, name="gaia-pull-send", daemon=True).start()
            while not answered.wait(_STOP_CHECK_SECONDS):
                if is_cancelled():
                    with handoff:
                        stopped.set()
                        if "response" in outcome:
                            outcome["response"].close()
                    raise cancelled()
            if "error" in outcome:
                raise outcome["error"]
            return outcome["response"]

        try:
            if is_cancelled is None:
                response = send()
            else:
                response = send_unless_stopped()
                threading.Thread(
                    target=stop_watch, name="gaia-pull-stop", daemon=True
                ).start()

            if response.status_code == 401:
                raise LemonadeAuthError(
                    "Lemonade returned 401 Unauthorized for /pull. "
                    "Verify LEMONADE_API_KEY is correct (currently "
                    f"{'set' if self.api_key else 'unset'})."
                )

            if response.status_code != 200:
                error_msg = f"Error pulling model (status {response.status_code}): {http_body_text(response)}"
                self.log.error(error_msg)
                raise LemonadeClientError(error_msg)

            # Parse SSE stream
            event_type = None
            received_complete = False

            if is_cancelled is None:
                lines = response.iter_lines()
            else:
                reading = True

                def stop_seen() -> bool:
                    if is_cancelled():
                        stopped.set()
                    return stopped.is_set()

                lines = _lines_unless_stopped(response, stop_seen)
            try:
                for line_bytes in lines:
                    if not line_bytes:
                        continue

                    line = line_bytes.decode("utf-8", errors="replace")

                    if line.startswith("event:"):
                        event_type = line[6:].strip()
                    elif line.startswith("data:"):
                        data_str = line[5:].strip()
                        if stopped.is_set() or (is_cancelled and is_cancelled()):
                            raise cancelled()
                        try:
                            data = json.loads(data_str)
                            data["event"] = event_type or "progress"
                            if event_type == "error" and isinstance(
                                data.get("error"), str
                            ):
                                data["error"] = explain_tls_failure(data["error"])

                            # Yield all events - let the consumer handle throttling
                            yield data

                            if event_type == "complete":
                                received_complete = True
                            elif event_type == "error":
                                raise LemonadeClientError(
                                    data.get("error", "Unknown error during model pull")
                                )

                        except json.JSONDecodeError:
                            self.log.warning(f"Failed to parse SSE data: {data_str}")
                            continue
            except requests.exceptions.ChunkedEncodingError:
                if stopped.is_set():
                    raise cancelled() from None
                if not received_complete:
                    raise
            except (AttributeError, OSError, ValueError) as e:
                # What a read raises once the watcher closed the response.
                if stopped.is_set():
                    raise cancelled() from None
                if isinstance(e, OSError):
                    message = f"Failed to install {model_name}: connection lost ({e})"
                    self.log.error(message)
                    raise LemonadeClientError(message) from e
                raise
            if stopped.is_set():
                raise cancelled()
            if not received_complete:
                raise LemonadeClientError(
                    f"The download of {model_name} ended before it was complete. "
                    "Try again to resume it."
                )

            self.log.info(f"Installed {model_name} successfully via streaming")

        except requests.exceptions.RequestException as e:
            if stopped.is_set():
                raise cancelled() from e
            message = f"Failed to install {model_name}: {e}"
            self.log.error(message)
            raise LemonadeClientError(message) from e
        finally:
            finished.set()
            # Also on an early close (Stop): hanging up is what cancels the pull.
            if reading:
                _abort_stream(response)  # the reader closes it once its read ends
            elif response is not None:
                response.close()

    def delete_model(
        self,
        model_name: str,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
    ) -> Dict[str, Any]:
        """
        Delete a model from the server.

        Args:
            model_name: Model name to delete
            timeout: Request timeout in seconds

        Returns:
            Dict containing the status of the delete operation

        Raises:
            LemonadeClientError: If the model deletion fails
        """
        self.log.info(f"Deleting {model_name}")

        request_data = {"model_name": model_name}

        url = f"{self.base_url}/delete"
        try:
            response = self._send_request("post", url, request_data, timeout=timeout)
            self.log.info(f"Deleted {model_name} successfully: response={response}")
            return response
        except Exception as e:
            message = f"Failed to delete {model_name}: {e}"
            self.log.error(message)
            raise LemonadeClientError(message)

    def ensure_model_downloaded(
        self,
        model_name: str,
        show_progress: bool = True,
        timeout: int = 7200,
        checkpoint: Optional[str] = None,
        recipe: Optional[str] = None,
        embedding: Optional[bool] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        mmproj: Optional[str] = None,
        vision: Optional[bool] = None,
        reasoning: Optional[bool] = None,
    ) -> bool:
        """
        Ensure a model is downloaded, downloading if necessary.

        This method checks if the model is available on the server,
        and if not, downloads it via the /api/v1/pull endpoint.

        Large models can be 100GB+ and take hours to download on typical connections.

        Args:
            model_name: Model name to ensure is downloaded
            show_progress: Show progress messages during download
            timeout: Download timeout in seconds (default: 7200 = 2 hours)
            checkpoint: HuggingFace checkpoint — required to register a custom
                (``user.``-namespaced) model on first pull. Built-ins omit it.
            recipe: Lemonade recipe for a custom-model registration (e.g. ``llamacpp``).
            embedding: Set True for a custom embedding model so the ``embeddings``
                label is applied on registration.
            on_progress: When given, the pull is streamed and every
                ``pull_model_stream`` event (progress, complete, error) is
                passed to it, so the caller can show the download live.
            mmproj: Vision projector file in the checkpoint's repo, for a custom
                multimodal model's registration.
            vision: Set True for a custom model that accepts images.
            reasoning: Set True for a custom model that emits reasoning.

        Returns:
            True if the model is available (already downloaded or successfully
            downloaded).

        Raises:
            LemonadeClientError: If the model cannot be downloaded or the
                download does not complete before the timeout.
            ModelDownloadCancelledError: If the user cancels the download.

        Example:
            client = LemonadeClient()
            client.ensure_model_downloaded("Qwen3-0.6B-GGUF")
            client.load_model("Qwen3-0.6B-GGUF")
        """
        if self.cloud_model_provider(model_name):
            catalog = self.list_models(show_all=True)
            if any(m.get("id") == model_name for m in catalog.get("data", [])):
                return True
            raise LemonadeClientError(
                f"Cloud model '{model_name}' is not in Lemonade's catalog. "
                "Connect its provider in the TUI provider settings and select "
                "a discovered model with /model."
            )
        try:
            # Check if model is already downloaded
            models_response = self.list_models()
            # list_models() refreshed the cloud map — a gateway model is
            # "available" the moment it is discovered; there is nothing to pull.
            if is_cloud_model(model_name):
                if show_progress:
                    self.log.info(
                        f"{_emoji('☁️', '[CLOUD]')} Model is gateway-hosted, "
                        f"no download needed: {model_name}"
                    )
                return True
            for model in models_response.get("data", []):
                if _model_ids_match(model.get("id"), model_name):
                    if model.get("downloaded", False):
                        if show_progress:
                            self.log.info(
                                f"{_emoji('✅', '[OK]')} Model already downloaded: {model_name}"
                            )
                        return True

            # Model not downloaded - attempt download
            if show_progress:
                self.log.info(
                    f"{_emoji('📥', '[DOWNLOADING]')} Downloading model: {model_name}"
                )
                self.log.info(
                    "   This may take minutes to hours depending on model size..."
                )

            if on_progress is not None:
                complete = reported_error = False
                try:
                    for event in self.pull_model_stream(
                        model_name,
                        checkpoint=checkpoint,
                        recipe=recipe,
                        embedding=embedding,
                        mmproj=mmproj,
                        vision=vision,
                        reasoning=reasoning,
                    ):
                        on_progress(event)
                        complete = complete or event.get("event") == "complete"
                        reported_error = reported_error or event.get("event") == "error"
                except ModelDownloadCancelledError:
                    # Stop is not a failed download: callers need to stop their
                    # own work instead of treating it as a retryable error.
                    raise
                except LemonadeClientError as e:
                    if not reported_error:
                        on_progress({"event": "error", "error": str(e)})
                    raise LemonadeClientError(
                        f"Failed to download model '{model_name}': {e}"
                    ) from e
                if not complete:
                    raise LemonadeClientError(
                        f"Download did not complete for model '{model_name}': "
                        "Lemonade ended the stream without reporting it done. "
                        "Retry to resume from the partial file."
                    )
                return True

            # Download via pull_model. checkpoint/recipe/embedding register a
            # custom ``user.`` model on first pull; built-ins pull by name only.
            self.pull_model(
                model_name,
                checkpoint=checkpoint,
                recipe=recipe,
                embedding=embedding,
                mmproj=mmproj,
                vision=vision,
                reasoning=reasoning,
                timeout=timeout,
            )

            # Use the centralized download waiter
            return self._wait_for_model_download(
                model_name, timeout=timeout, show_progress=show_progress
            )

        except ModelDownloadCancelledError:
            raise
        except LemonadeClientError:
            raise
        except Exception as e:
            message = f"Failed to ensure model '{model_name}' is downloaded: {e}"
            self.log.error(message)
            raise LemonadeClientError(message) from e

    @guard_inference()
    def responses(
        self,
        model: str,
        input: Union[str, List[Dict[str, str]]],
        temperature: float = 0.7,
        max_output_tokens: Optional[int] = None,
        stream: bool = False,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
        **kwargs,
    ) -> Union[Dict[str, Any], Generator[Dict[str, Any], None, None]]:
        """
        Call the responses endpoint.

        Args:
            model: The model to use for the response
            input: A string or list of dictionaries input for the model to respond to
            temperature: Controls randomness (higher = more random)
            max_output_tokens: Maximum number of output tokens to generate
            stream: Whether to stream the response
            timeout: Request timeout in seconds
            **kwargs: Additional parameters to pass to the API

        Returns:
            For non-streaming: Dict with response data
            For streaming: Generator yielding response events

        Example response (non-streaming):
        {
          "id": "0",
          "created_at": 1746225832.0,
          "model": "model-name",
          "object": "response",
          "output": [{
            "id": "0",
            "content": [{
              "annotations": [],
              "text": "Response text here"
            }]
          }]
        }
        """
        # Note: self.base_url already includes /api/v1
        url = f"{self.base_url}/responses"
        data = {
            "model": model,
            "input": input,
            "temperature": temperature,
            "stream": stream,
            **kwargs,
        }

        if max_output_tokens:
            data["max_output_tokens"] = max_output_tokens

        try:
            self.log.debug(f"Sending responses request to model: {model}")
            response = requests.post(
                url,
                json=data,
                headers={"Content-Type": "application/json", **self._auth_headers()},
                timeout=timeout,
                proxies=proxies_for(url),
            )

            if response.status_code == 401:
                raise LemonadeAuthError(
                    "Lemonade returned 401 Unauthorized for /responses. "
                    "Verify LEMONADE_API_KEY is correct (currently "
                    f"{'set' if self.api_key else 'unset'})."
                )

            if response.status_code != 200:
                error_msg = f"Error in responses (status {response.status_code}): {http_body_text(response)}"
                self.log.error(error_msg)
                raise LemonadeClientError(error_msg)

            if stream:
                # For streaming responses, we need to handle server-sent events
                # This is a simplified implementation - full SSE parsing might be needed
                return self._parse_sse_stream(response)
            else:
                result = response.json()
                if "output" in result and len(result["output"]) > 0:
                    content = result["output"][0].get("content", [])
                    if content and len(content) > 0:
                        text_length = len(content[0].get("text", ""))
                        self.log.debug(
                            f"Response successful. "
                            f"Approximate response length: {text_length} characters"
                        )
                return result

        except requests.exceptions.RequestException as e:
            self.log.error(f"Request failed: {str(e)}")
            raise LemonadeClientError(f"Request failed: {str(e)}")

    def _parse_sse_stream(self, response) -> Generator[Dict[str, Any], None, None]:
        """
        Parse server-sent events from streaming responses endpoint.

        This is a simplified implementation that may need enhancement
        for full SSE specification compliance.
        """
        # Decoded here: requests reads text/event-stream as ISO-8859-1.
        for raw in response.iter_lines():
            line = raw.decode("utf-8", errors="replace")
            if line.startswith("data: "):
                try:
                    data = line[6:]  # Remove "data: " prefix
                    if data.strip() == "[DONE]":
                        break
                    yield json.loads(data)
                except json.JSONDecodeError:
                    continue

    def _wait_for_model_download(
        self,
        model_name: str,
        timeout: int = 7200,
        show_progress: bool = True,
        download_task: Optional[DownloadTask] = None,
    ) -> bool:
        """
        Wait for a model download to complete by polling the models endpoint.

        Large models (up to 100GB) can take hours to download on typical connections:
        - 100GB @ 100Mbps = ~2-3 hours
        - 100GB @ 1Gbps = ~15-20 minutes

        Args:
            model_name: Model name to wait for
            timeout: Maximum time to wait in seconds (default: 7200 = 2 hours)
            show_progress: Show progress messages
            download_task: Optional DownloadTask for cancellation support

        Returns:
            True if model download completed.

        Raises:
            LemonadeClientError: If the download does not complete before the
                timeout. A failed status check is logged and polling continues.
            ModelDownloadCancelledError: If download is cancelled
        """
        poll_interval = 30  # Check every 30 seconds for large downloads
        elapsed = 0

        while elapsed < timeout:
            # Check for cancellation
            if download_task and download_task.is_cancelled():
                if show_progress:
                    self.log.warning(
                        f"{_emoji('🚫', '[CANCELLED]')} Download cancelled for {model_name}"
                    )
                raise ModelDownloadCancelledError(f"Download cancelled: {model_name}")

            time.sleep(poll_interval)
            elapsed += poll_interval

            try:
                # Check if model is now downloaded
                models_response = self.list_models()
                for model in models_response.get("data", []):
                    if _model_ids_match(model.get("id"), model_name):
                        if model.get("downloaded", False):
                            if show_progress:
                                minutes = elapsed // 60
                                seconds = elapsed % 60
                                self.log.info(
                                    f"{_emoji('✅', '[OK]')} Model downloaded successfully: "
                                    f"{model_name} ({minutes}m {seconds}s)"
                                )
                            return True

                if show_progress and elapsed % 60 == 0:  # Show every 60s
                    minutes = elapsed // 60
                    self.log.info(
                        f"   {_emoji('⏳', '[WAIT]')} Downloading... {minutes} minutes elapsed"
                    )
            except ModelDownloadCancelledError:
                raise  # Re-raise cancellation
            except Exception as e:
                self.log.warning(f"Error checking download status: {e}")

        # Timeout reached
        if show_progress:
            minutes = timeout // 60
            self.log.warning(
                f"{_emoji('⏰', '[TIMEOUT]')} Download timeout ({minutes} minutes) "
                f"reached for {model_name}"
            )
        raise LemonadeClientError(
            f"Download of '{model_name}' did not finish within {timeout} seconds."
        )

    @staticmethod
    def _find_loaded_entry(status: "LemonadeStatus", model: str) -> Optional[dict]:
        """The /health entry for ``model`` in ``status.loaded_models``, or None.

        Matches tolerantly via ``_model_ids_match`` (#1952: strips the
        ``user.`` prefix, case-insensitive) — a strict ``==`` here would miss
        a model reported back with the ``user.`` prefix Lemonade adds to
        locally-registered GGUFs.
        """
        for _m in status.loaded_models:
            if _model_ids_match(_m.get("id"), model) or _model_ids_match(
                _m.get("model_name"), model
            ):
                return _m
        return None

    def _wait_model_state(
        self, model: str, *, present: bool, deadline_s: float
    ) -> Optional[dict]:
        """Poll /health until ``model`` is (not) loaded; loud on deadline (#1892).

        Lemonade's /load and /unload are asynchronous — the only way to know a
        phase completed is to watch /health settle. Returns the loaded entry
        when waiting for presence, None when waiting for absence.

        A failed probe (``get_status().running is False``) is UNKNOWN, not
        "confirmed absent": ``get_status()`` swallows probe exceptions into
        ``running=False`` / ``loaded_models=[]``, so treating that as absence
        would let ``present=False`` settle on a server that's merely mid-
        teardown and unresponsive right now — re-enabling the stale-ctx no-op
        this state machine exists to prevent. Only a successful probe that
        actually shows the model gone satisfies ``present=False``.

        Raises:
            LemonadeClientError: if the state does not settle within
                ``deadline_s`` — the message names the deadline and the
                /health state actually observed.
        """
        start = time.monotonic()
        while True:
            status = self.get_status()
            entry = self._find_loaded_entry(status, model) if status.running else None
            if present and entry is not None:
                return entry
            if not present and status.running and entry is None:
                return None
            if time.monotonic() - start > deadline_s:
                observed = [
                    {
                        "model": _m.get("model_name") or _m.get("id"),
                        "ctx_size": entry_ctx_size(_m),
                    }
                    for _m in status.loaded_models
                ]
                raise LemonadeClientError(
                    f"Timed out after {deadline_s:.0f}s waiting for model "
                    f"'{model}' to become {'loaded' if present else 'unloaded'} "
                    f"on {redact_url_userinfo(self.base_url)}. /health currently reports loaded "
                    f"models: {observed or '[]'}. Lemonade's /load and /unload "
                    f"are asynchronous — the server may be stuck mid-reload; "
                    f"check the Lemonade server logs or restart it, then retry."
                )
            time.sleep(PIN_SETTLE_POLL_INTERVAL_S)

    def _ensure_pinned_load(self, model: str) -> None:
        """Load ``model`` at exactly ``self.ctx_size_override``, settling each
        phase against /health (#1892).

        Observed on Lemonade 10.7: /load and /unload are asynchronous, and
        /load on an already-loaded model can no-op with ``status: success`` —
        a plain reload can leave the STALE ctx window in place while /health
        transiently drops the entry. The only reliable re-pin is:
        unload → poll until ABSENT → load with ctx_size → poll until PRESENT
        → verify the settled ``recipe_options.ctx_size``.

        Raises:
            LemonadeClientError: on settle-deadline exhaustion (distinct
                message naming the observed /health state) or when the settled
                ctx differs from the pin (possible model ctx-ceiling clamp).
        """
        pin = self.ctx_size_override
        status = self.get_status()
        entry = self._find_loaded_entry(status, model)
        if entry is not None:
            loaded_ctx = entry_ctx_size(entry) or 0
            if loaded_ctx == pin:
                self.log.debug(
                    f"Model '{model}' already loaded at ctx={loaded_ctx} "
                    f"(pinned == {pin})"
                )
                return
            # Divergence from an exact pin mid-run means something else
            # reloaded this model on the shared server — loud.
            self.log.warning(
                f"Model '{model}' found at ctx={loaded_ctx} but this client "
                f"pins ctx={pin} (#1892 override); re-pinning via "
                f"unload/settle/load. Another process likely reloaded it."
            )

        # The re-pin replaces the model under every request using it.
        with _holding_model_alone(model):
            self.unload_model(model, ignore_if_not_loaded=True)
            self._wait_model_state(
                model, present=False, deadline_s=PIN_UNLOAD_SETTLE_DEADLINE_S
            )
            # A test pin must not become the window Lemonade reloads at afterwards.
            self.load_model(
                model,
                auto_download=True,
                prompt=False,
                ctx_size=pin,
                save_options=False,
            )
            settled = self._wait_model_state(
                model, present=True, deadline_s=PIN_LOAD_SETTLE_DEADLINE_S
            )
        settled_ctx = entry_ctx_size(settled) or 0
        if settled_ctx != pin:
            raise LemonadeClientError(
                f"ctx pin failed for '{model}': requested ctx_size={pin} but "
                f"the model settled at ctx_size={settled_ctx} after a fresh "
                f"unload/load cycle. The model may clamp ctx to its own "
                f"ceiling, or another process re-loaded it mid-pin — the run "
                f"would measure the wrong window."
            )
        self.log.info(f"Model '{model}' pinned at ctx={settled_ctx} (#1892)")

    def _model_slot_lease(
        self,
        model: str,
        request_timeout: Optional[float] = None,
        *,
        shared: bool = False,
    ):
        """Hold a host-broker model-slot lease across a load (#2151 / V2-11).

        The lease declares how long its holder may keep the slot: one request
        of *request_timeout* (the request budget when not given), the retry
        deadline after which no new attempt starts, a model load, and the
        bounded NPU reply-drain window after a caller stops reading.

        Serializes this load against every other process sharing the
        single-tenant Lemonade slot, and every request to a local model against
        the others in this process (``_local_request_lock``). A *shared* lease,
        for an inference request, lets this process's requests to *model* run
        side by side up to :meth:`parallel_capacity`. The broker part is
        a no-op when the broker is not configured (standalone ``gaia llm`` etc.)
        — that is the absence of a broker, not a silent fallback. When the broker IS configured but unreachable, the
        underlying context manager raises loudly rather than racing the slot.

        Cloud-routed models occupy no slot, so leasing one would stall every
        local agent for the length of a remote request.

        The cloud check WARMS the catalog rather than reading the cache. The
        callers that matter — ``chat_completions`` and its streaming twin —
        take this lease *before* ``_ensure_model_loaded`` runs, so on a fresh
        process the cache is still cold here. Reading it strictly meant the
        first gateway turn of every process held the single local slot for the
        whole remote request, which is the exact stall this exists to avoid.

        Deferred import keeps ``gaia.daemon`` off the standalone import path.
        """
        # A built-in provider namespace answers without any request; anything
        # else needs the catalog warmed, which is what _is_cloud_model does.
        if self.cloud_model_provider(model) or self._is_cloud_model(model):
            return nullcontext()

        from gaia.daemon.broker_client import model_lease, waits_are_listened

        def _on_wait(reason: str) -> None:
            self.log.info(f"Model slot busy — {reason}")
            if waits_are_listened():
                return  # the turn's own stream shows it
            try:
                from rich.console import Console

                Console().print(f"[bold yellow]⏳ {reason}[/bold yellow]")
            except ImportError:
                print(f"⏳ {reason}")

        capacity = self.parallel_capacity(model) if shared else 1
        lease = model_lease(
            model,
            priority=self.model_lease_priority,
            on_wait=_on_wait,
            max_hold_s=(request_timeout or request_budget_seconds())
            + RetryPolicy.from_env().deadline
            + LEASE_LOAD_MARGIN_S
            # A stopped NPU reply may keep the lease while the worker drains it.
            + stream_watchdog.DRAIN_LIMIT_S,
            shares=capacity,
        )

        @contextmanager
        def _held():
            # Broker first: a thread holding the broker lease must never wait on
            # this lock while its holder waits on the broker.
            t0 = time.perf_counter()
            with lease:
                t1 = time.perf_counter()
                with _holding_local_request_lock(model, capacity):
                    perf_trace.note_wait("lease_wait_s", t1 - t0)
                    perf_trace.note_wait("lock_wait_s", time.perf_counter() - t1)
                    yield

        return _held()

    def _ensure_model_loaded(
        self,
        model: str,
        auto_download: bool = True,
        *,
        force: bool = False,
        resize: bool = False,
    ) -> None:
        """Ensure a model is loaded on the server before making requests.

        This method proactively checks if the model is loaded and loads it if not,
        preventing 404 errors when making completions requests. Downloads are
        automatic without user prompts when auto_download is enabled.

        When the host model-slot broker is configured (#2151 / V2-11), the whole
        check-and-load runs while holding a broker lease so it serializes against
        other processes sharing Lemonade's single model slot — no race-evict, and
        no #1030 ctx-cap regression from a concurrent load at the wrong ctx.

        Args:
            model: Model name to ensure is loaded
            auto_download: If True, download the model if not present (without prompting)
            force: Load even when the server reports the model already resident
                at a sufficient ctx. Only for error-recovery callers, where that
                report has just been contradicted by a failed request.
            resize: Load at the size Settings shows, growing a loaded window
                GAIA would otherwise keep. Only for a reload the user asked for.

        Note:
            This method is called at the start of streaming methods to ensure
            the model is ready before making API requests. When a model is explicitly
            requested via CLI flags, it downloads automatically without user confirmation.
        """
        if self.cloud_model_provider(model) or not auto_download:
            return  # Skip if auto_download disabled

        # A cloud model is proxied to a gateway: nothing to download, no local
        # slot to pin. Taking the lease here would stall local agents for the
        # length of a remote request.
        if self._is_cloud_model(model):
            self.log.debug(f"'{model}' is cloud-routed; skipping download/load")
            return

        self._fail_fast_if_engine_cannot_start()
        with self._model_slot_lease(model):
            t0 = time.perf_counter()
            try:
                # Checking sends the model nothing, so requests sharing it go
                # on meanwhile; a load itself waits until they finish
                # (_holding_model_alone), and this request then goes on with
                # the room the model has after it.
                with _stepped_aside(model, lambda: self.parallel_capacity(model)):
                    with _model_load_lock(model):
                        self._ensure_model_loaded_locked(
                            model, force=force, resize=resize
                        )
            finally:
                perf_trace.note_wait("ensure_loaded_s", time.perf_counter() - t0)

    def _fail_fast_if_engine_cannot_start(self) -> None:
        """Ask the daemon again while a failed start of GAIA's server still holds.

        The daemon answers at once, so the call fails with
        :class:`GaiaLemonadeStartError` instead of polling an absent server. A
        server that answers again clears the record.
        """
        if engine_start_failure() is None or not self.follows_gaia_lemonade:
            return
        if self._server_accepts_connections():
            remember_engine_start_failure(None)
            return
        self._start_gaia_lemonade()

    def _ensure_model_loaded_locked(
        self, model: str, *, force: bool = False, resize: bool = False
    ) -> None:
        """The check-and-load body of :meth:`_ensure_model_loaded`, run while
        holding the broker lease (when configured)."""
        # Reset every call: only set below when THIS call actually performs a
        # load, so a warm call (model already resident) never reports a
        # stale load duration from an earlier cold call (#2924).
        self._last_model_load_seconds = None

        # Defence in depth for direct callers: this must precede the pinned-load
        # branch below, which would otherwise unload the resident local model to
        # pin a ctx window a cloud model does not have.
        if is_cloud_model(model):
            return

        # Exact-pin path (#1892): async-safe unload→settle→load→settle. Its
        # failures PROPAGATE — never the best-effort debug-swallow below (a
        # silently unpinned eval run would measure the wrong window).
        if self.ctx_size_override is not None:
            if self._users_server_entry(model) is not None:
                self.log.debug(f"'{model}' is loaded on your server; left as it is")
                return
            _pin_load_start = time.monotonic()
            self._ensure_pinned_load(model)
            self._last_model_load_seconds = time.monotonic() - _pin_load_start
            return

        expected_ctx = resolve_ctx_size(
            model=model,
            base_url=self.base_url,
            keep_resident=not resize,
            **_key_arg(self.given_api_key),
        )

        # Pre-flight probe (#2053): skip a redundant /load when the model is
        # already loaded at a sufficient ctx. An unanswered probe is "unknown",
        # not "absent": fall through to the load, whose failure propagates and
        # which a busy server answers once it is free.
        status: Optional["LemonadeStatus"]
        try:
            status = self.get_status(include_catalog=False)
        except LemonadeAuthError:
            raise
        except LemonadeClientError as e:
            status = LemonadeStatus(running=False, error=str(e))
        if status.busy:
            status = self._wait_while_busy(model)
        if not status.running:
            self.log.info(
                f"Could not confirm '{model}' is loaded "
                f"({status.error or 'no answer'}); sending the load request."
            )
            status = None

        # Best-effort floor-vs-ceiling conflict check (#2992): if the MODELS
        # registry requires more context than the model can actually train
        # on, clamp to the model's real ceiling rather than raise — this must
        # agree with LemonadeManager._report_capped_at_ceiling, which treats
        # the identical situation as "proceed capped", not fatal. No extra
        # HTTP call here (``allow_catalog_lookup=False``) — this only catches
        # the conflict when the model happens to already be loaded (and thus
        # in ``status``); an undownloaded model's ceiling is unknown anyway.
        # Resolved BEFORE the already-loaded comparison below, so a model
        # resident at its (clamped) ceiling short-circuits instead of
        # reloading forever at the same ceiling every call.
        # Probe failure stays non-fatal here, same as the get_status() above —
        # only the load below is allowed to abort the call.
        try:
            _ceiling = self.get_model_max_context_window(
                model, status=status, allow_catalog_lookup=False
            )
        except Exception as e:  # pylint: disable=broad-except
            self.log.debug(f"Could not resolve max_context_window for {model!r}: {e}")
            _ceiling = None
        if _ceiling and expected_ctx > _ceiling:
            if model not in self._ceiling_clamp_warned:
                self.log.warning(
                    f"'{model}' requires ctx_size={expected_ctx} (MODELS "
                    f"registry min_ctx_size), but its trained context ceiling "
                    f"is {_ceiling} tokens (max_context_window); loading at "
                    f"{_ceiling} instead. Use a model with a larger trained "
                    f"context if more is needed — no server restart or config "
                    f"change raises a GGUF's trained context."
                )
                self._ceiling_clamp_warned.add(model)
            expected_ctx = _ceiling
        elif _ceiling is None:
            # Not an error — the common case for a model not yet loaded (its
            # metadata isn't resolvable without a catalog round trip, which
            # this best-effort check intentionally skips). Named at debug so
            # the "unknown, proceeding anyway" choice is traceable, not a
            # silent no-op (#2992).
            self.log.debug(
                f"No max_context_window resolvable for '{model}' from the "
                f"current status; proceeding with ctx_size={expected_ctx} "
                f"without a floor/ceiling check."
            )

        if status is not None:
            try:
                loaded_entry = self._find_loaded_entry(status, model)

                if loaded_entry is not None:
                    loaded_ctx = entry_ctx_size(loaded_entry) or 0
                    # The user's server keeps the window its owner loaded the
                    # model at; even a forced recovery never reloads it there.
                    if self.is_users_server():
                        self.log.debug(
                            f"Model '{model}' is loaded on your server at "
                            f"ctx={loaded_ctx}; not reloading it."
                        )
                        return
                    if (
                        loaded_ctx > expected_ctx
                        and not resize
                        and _forget_outgrown_kept_ctx(self.base_url, model)
                    ):
                        # Another process grew the load; history sizes from this window.
                        expected_ctx = resolve_ctx_size(
                            model=model,
                            base_url=self.base_url,
                            **_key_arg(self.given_api_key),
                        )
                    if loaded_ctx >= expected_ctx and not force:
                        self.log.debug(
                            f"Model '{model}' already loaded at ctx={loaded_ctx} "
                            f"(expected >= {expected_ctx})"
                        )
                        return
                    if force and loaded_ctx >= expected_ctx:
                        # The caller's request just failed against this
                        # "resident" model, so the report is stale (dead
                        # llama-server child). Reload instead of trusting it.
                        self.log.info(
                            f"Model '{model}' reported loaded at ctx={loaded_ctx} "
                            f"but a request against it failed; reloading."
                        )
                    # Loaded but under-sized — fall through to the reload path
                    # which calls /load with explicit ctx_size.
                    self.log.info(
                        f"Model '{model}' loaded at ctx={loaded_ctx} but GAIA "
                        f"expects ctx={expected_ctx}; reloading."
                    )
                else:
                    self.log.debug(f"Model '{model}' not loaded, loading...")
            except Exception as e:  # pylint: disable=broad-except
                self.log.debug(f"Could not pre-check model status: {e}")

        # Distinguish "needs download" from "needs memory-map" so the user
        # sees an honest expectation. Only ``show_all`` lists undownloaded
        # models. If we can't tell, fall through to the generic loading
        # message — the load_model call below still auto-downloads when needed.
        is_downloaded: Optional[bool] = None
        try:
            models_data = self.list_models(show_all=True)
            for _m in models_data.get("data", []):
                if _model_ids_match(_m.get("id"), model):
                    is_downloaded = bool(_m.get("downloaded", False))
                    break
        except Exception as _e:  # pylint: disable=broad-except
            self.log.debug(f"Could not probe model download state: {_e}")

        try:
            from rich.console import Console

            # Progress, not output: stdout stays clean for `gaia chat -q` pipes.
            console = Console(stderr=True)
            if is_downloaded is False:
                console.print(
                    f"[bold yellow]📥 Downloading model:[/bold yellow] "
                    f"[cyan]{model}[/cyan] (first run — this can take "
                    f"several minutes on a typical connection)..."
                )
            else:
                console.print(
                    f"[bold blue]🔄 Loading model:[/bold blue] [cyan]{model}[/cyan]..."
                )
        except ImportError:
            console = None
            if is_downloaded is False:
                print(
                    f"📥 Downloading model: {model} (first run — this can "
                    f"take several minutes)...",
                    file=sys.stderr,
                )
            else:
                print(f"🔄 Loading model: {model}...", file=sys.stderr)

        # The actual load failure is the one this method must NOT swallow
        # (#2053): a model that is present but fails to load (bad recipe, OOM,
        # corrupt checkpoint) previously got hidden by a blanket
        # ``except Exception: log.debug(...)``, so the downstream chat call
        # failed generically with no model id, URL, or fix. Surface it loudly.
        # A (re)load replaces the model under every request using it, so it
        # waits until this process's other requests on it have finished.
        with _holding_model_alone(model):
            if self.model_load_listener is not None:
                self.model_load_listener(
                    model, "downloading" if is_downloaded is False else "loading"
                )
            _load_start = time.monotonic()
            try:
                self.load_model(
                    model, auto_download=True, prompt=False, ctx_size=expected_ctx
                )
            except (
                ModelDownloadCancelledError,
                InsufficientDiskSpaceError,
                InsufficientMemoryError,
            ):
                # Already specific + actionable — propagate unchanged.
                raise
            except LemonadeClientError as e:
                raise LemonadeClientError(
                    f"Failed to load model '{model}' on {redact_url_userinfo(self.base_url)}: {e} "
                    f"Check that the model is available and the Lemonade server "
                    f"has enough memory. {lemonade_log_hint(self.base_url)} "
                    f"{TUI_SETUP_HINT}"
                ) from e
            # Recorded only after a successful load — a failed/cancelled load
            # raises above and never reaches here, so it can't be misattributed
            # as ttft on a request that never got a response.
            self._last_model_load_seconds = time.monotonic() - _load_start
            if self.model_load_listener is not None:
                self.model_load_listener(model, "loaded")

        # Print model ready message
        try:
            if console:
                console.print(
                    f"[bold green]✅ Model loaded:[/bold green] [cyan]{model}[/cyan]"
                )
            else:
                print(f"✅ Model loaded: {model}", file=sys.stderr)
        except Exception as exc:
            get_logger(__name__).warning(
                "Could not display model load confirmation: %s", exc
            )

    def _consume_pull_stream(self, model_name: str, phase: str) -> bool:
        """Drive ``pull_model_stream`` to completion, logging progress at INFO.

        Used by the corrupt-download auto-heal path so a non-interactive boot
        (whose log the UI tails) shows download movement instead of looking
        frozen. ``phase`` is a short label like "resume" or "fresh download".

        Returns:
            True if the stream reported completion.

        Raises:
            LemonadeClientError: if the stream emits an ``error`` event.
            ModelDownloadCancelledError: Stop was pressed (see
                :func:`gaia.llm.retry.model_retry_notices`).
        """
        download_complete = False
        last_logged_percent = -10  # Log at 0%, 10%, 20%, ...
        is_cancelled = current_cancel_check()
        events = self.pull_model_stream(model_name=model_name)
        for event in events:
            if is_cancelled is not None and is_cancelled():
                # Closing the stream hangs up, which cancels Lemonade's pull.
                close = getattr(events, "close", None)
                if close is not None:
                    close()
                raise ModelDownloadCancelledError(
                    f"Download of {model_name} stopped at your request."
                )
            event_type = event.get("event")
            if event_type == "progress":
                percent = event.get("percent", 0)
                if percent >= last_logged_percent + 10:
                    bytes_dl = event.get("bytes_downloaded", 0)
                    bytes_total = event.get("bytes_total", 0)
                    if bytes_total > 0:
                        gb_dl = bytes_dl / (1024**3)
                        gb_total = bytes_total / (1024**3)
                        self.log.info(
                            f"   {_emoji('📥', '[PROGRESS]')} {phase}: "
                            f"{percent}% ({gb_dl:.1f}/{gb_total:.1f} GB)"
                        )
                    else:
                        self.log.info(
                            f"   {_emoji('📥', '[PROGRESS]')} {phase}: {percent}%"
                        )
                    last_logged_percent = percent
            elif event_type == "complete":
                download_complete = True
            elif event_type == "error":
                raise LemonadeClientError(event.get("error", "Unknown"))
        return download_complete

    def _check_free_memory(self, model_name: str, ctx_size: Optional[int]) -> None:
        """Refuse a load that would run this machine out of memory.

        Only for a model GAIA knows the size of, on a Lemonade on this machine.
        Raises :class:`InsufficientMemoryError` with what to close,
        :class:`LemonadeServerDownError` when no server accepts a connection,
        and :class:`LemonadeClientError` when free memory cannot be read
        otherwise: loading blind is what let the kernel kill the app on a 16 GB
        PC.
        """
        requirement = find_model_requirement(model_name)
        if (
            requirement is None
            or not requirement.size_gb
            or not _is_local_url(self.base_url)
        ):
            return
        from gaia.llm.model_fit import ModelFitError

        window = ctx_size or requirement.min_ctx_size
        try:
            verdict = free_memory_verdict(
                self.base_url,
                requirement,
                window,
                self.given_api_key,
            )
        except ModelFitError as e:
            raise LemonadeClientError(
                f"Cannot tell whether {model_name} fits in memory, so it was not "
                f"loaded: {e}"
            ) from e
        except LemonadeClientError as e:
            if (
                isinstance(e.__cause__, requests.exceptions.ConnectionError)
                and not self._server_accepts_connections()
            ):
                raise LemonadeServerDownError(_endpoint_label(self.base_url)) from e
            raise LemonadeClientError(
                f"Cannot read free memory from Lemonade at {redact_url_userinfo(self.base_url)} before "
                f"loading {model_name}: {e} Try again in a moment. "
                f"{APP_RESTART_HINT}"
            ) from e
        call_ledger.note_memory_check(
            model_name,
            window=window,
            size_gb=requirement.loaded_gb,
            fits=None if verdict is None else verdict.fits,
            reason=None if verdict is None else verdict.reason,
        )
        if verdict is None:
            self.log.debug(
                f"Free GPU memory is not reported here; loading {model_name} "
                "without a free-memory check (Lemonade fails a load that does "
                "not fit the GPU)."
            )
            return
        if not verdict.fits:
            _forget_fitted_ctx(self.base_url, requirement.model_id)
            raise InsufficientMemoryError(
                f"Not enough free memory to load {model_name} with a "
                f"{window:,}-token window: {verdict.reason}. Close apps that use "
                "a lot of memory (web browsers, games, other AI apps, or another "
                "Lemonade server and the models it holds), then try again. "
                f"See {FREE_MEMORY_HELP_URL}"
            )

    def load_model(
        self,
        model_name: str,
        timeout: int = DEFAULT_MODEL_LOAD_TIMEOUT,
        auto_download: bool = False,
        _download_timeout: int = 7200,  # Reserved for future use
        llamacpp_args: Optional[str] = None,
        ctx_size: Optional[int] = None,
        save_options: Optional[bool] = None,
        prompt: bool = True,
        load_retries: int = DEFAULT_MODEL_LOAD_RETRIES,
    ) -> Dict[str, Any]:
        """Load a model on the server, holding a broker model-slot lease.

        This is the single chokepoint where a load actually reaches Lemonade, so
        it is where the lease belongs (#2248). Every direct caller — the UI
        backend's startup preload, the per-request pre-flight, the RAG and
        code-index embedder warm-ups, the VLM client — serializes against sidecar
        loads without each having to remember to wrap itself.

        The lease is re-entrant per thread: callers that must make a multi-step
        sequence atomic (``unload`` → ``load``) take an outer lease themselves,
        and the one taken here folds into it. See
        :func:`gaia.daemon.broker_client.model_lease`. A no-op when no broker is
        configured.

        The load replaces the model under every request using it, so it also
        waits until this process's other requests on it have finished, or fails
        at the wait limit (:func:`_holding_model_alone`). That holds for a
        caller inside a request sharing the model too, whose lease folds in.

        See :meth:`_load_model_leased` for the full parameter documentation.
        """
        if self.cloud_model_provider(model_name):
            raise LemonadeClientError(
                f"Cloud model '{model_name}' does not use local model loading. "
                "Send chat requests through Lemonade; select its provider in "
                "the TUI provider settings if it is not connected."
            )
        model_name = model_load_id(model_name)
        with self._model_slot_lease(model_name), _holding_model_alone(model_name):
            response = self._load_model_leased(
                model_name,
                timeout=timeout,
                auto_download=auto_download,
                _download_timeout=_download_timeout,
                llamacpp_args=llamacpp_args,
                ctx_size=ctx_size,
                save_options=save_options,
                prompt=prompt,
                load_retries=load_retries,
            )
        if model_name in EMBEDDER_MODELS:
            with _PINNED_BACKENDS_LOCK:
                _PINNED_BACKENDS.add((self.base_url, model_name))
        for listener in list(_MODEL_LOAD_LISTENERS):
            try:
                listener(model_name)
            except Exception as e:  # pylint: disable=broad-except
                # The model is loaded; a bookkeeping failure must not undo that.
                self.log.warning(f"Model-load listener failed for {model_name}: {e}")
        return response

    def _load_model_leased(
        self,
        model_name: str,
        timeout: int = DEFAULT_MODEL_LOAD_TIMEOUT,
        auto_download: bool = False,
        _download_timeout: int = 7200,  # Reserved for future use
        llamacpp_args: Optional[str] = None,
        ctx_size: Optional[int] = None,
        save_options: Optional[bool] = None,
        prompt: bool = True,
        load_retries: int = DEFAULT_MODEL_LOAD_RETRIES,
    ) -> Dict[str, Any]:
        """
        Load a model on the server. Body of :meth:`load_model`, run while holding
        the broker's model-slot lease.

        If auto_download is enabled and the model is not available:
        1. Prompts user for confirmation (with size and ETA) - unless prompt=False
        2. Validates disk space
        3. Downloads model with cancellation support
        4. Retries loading

        Args:
            model_name: Model name to load
            timeout: Request timeout in seconds (longer for model loading)
            auto_download: If True, automatically download the model if not available
            download_timeout: Timeout for model download in seconds (default: 7200 = 2 hours)
                             Large models can be 100GB+ and take hours to download
            llamacpp_args: Optional llama.cpp arguments (e.g., "--ubatch-size 2048").
                          Used to configure model loading parameters like batch sizes.
            ctx_size: Context size for the model in tokens (e.g., 8192, 32768).
                     Overrides the default value for this model.
            save_options: If True, persists ctx_size and llamacpp_args to config file.
                         Model will use these settings on future loads.
                         Always on for GAIA's embedder (``EMBEDDER_MODELS``),
                         so Lemonade's own reloads keep its ubatch. None (the default)
                         saves whenever *ctx_size* is given, except on a server
                         the user runs.
            prompt: If True, prompt user before downloading (default: True).
                   Set to False to download automatically without user confirmation.
            load_retries: Number of times to retry on a TRANSIENT backend-startup
                         failure (``llama-server failed to start``) before giving
                         up. The same load typically succeeds once the GPU/driver
                         state settles, with an escalating backoff (8s, 16s,
                         24s...). Default 3; pass 0 to disable. Only the
                         transient fault is retried — corrupt/missing-model errors
                         fail through to their normal handling immediately.
                         Applies to every load attempt in this call, including
                         the reload after an auto-download or corrupt repair.
                         A load that still fails this way is refused, unsent,
                         if asked for again unchanged within
                         MODEL_LOAD_CRASH_COOLDOWN_S.

        Returns:
            Dict containing the status of the load operation

        Raises:
            ModelDownloadCancelledError: If user declines download or cancels
            InsufficientDiskSpaceError: If not enough disk space
            LemonadeClientError: If model loading fails
        """
        self.log.debug(f"Loading {model_name}")
        self._check_free_memory(model_name, ctx_size)

        managed_embedder = manages_embedder_backend(model_name)
        users_args: Optional[str] = None
        saved_backend: Optional[str] = None
        recipe: Optional[str] = None
        gaia_chat_args = False
        # An embedder load saves its options; never save the chat flags.
        if (
            llamacpp_args is None
            and ctx_size is not None
            and model_name not in EMBEDDER_MODELS
        ):
            # The chat flags are a speed-up; an unreadable catalog must not
            # block the load itself, which only needs POST /load.
            try:
                recipe = self._model_recipe(model_name)
            except LemonadeAuthError:
                raise
            except LemonadeClientError as e:
                recipe = None
                self.log.warning(
                    f"Could not read the model catalog at {redact_url_userinfo(self.base_url)}/models "
                    f"to check {model_name}'s recipe ({e}); loading it without "
                    "the multi-slot chat flags, so side requests will evict the "
                    "conversation cache."
                )
            if recipe == "llamacpp":
                # Unlike the recipe, this read failing raises: guessing could
                # send GAIA's flags over the user's own.
                users_args, saved_backend = self._saved_llamacpp_options(model_name)
                if users_args:
                    self.log.info(
                        f"Loading {model_name} with the llama.cpp arguments saved "
                        f"for it in Lemonade ('{users_args}') instead of GAIA's "
                        "chat flags."
                    )
                else:
                    llamacpp_args = chat_llamacpp_args()
                    gaia_chat_args = True
        # Saved args are left for Lemonade to apply, exactly as a load the user
        # runs: request args would replace them and the architecture defaults.
        if llamacpp_args is None and not users_args and model_name in EMBEDDER_MODELS:
            llamacpp_args = EMBEDDER_LLAMACPP_ARGS

        request_data = {"model_name": model_name}
        # The user's choice is for chat models; the embedder keeps its own.
        chosen_backend = (
            None
            if model_name in EMBEDDER_MODELS
            else self.chosen_backend_for(model_name)
        )
        if chosen_backend:
            request_data["llamacpp_backend"] = chosen_backend
        avoiding_rocm = False
        if managed_embedder:
            with _PINNED_BACKENDS_LOCK:
                fell_back = (self.base_url, model_name) in _CPU_FALLBACK_EMBEDDERS
            backend = "cpu" if fell_back else self._default_llamacpp_backend()
            if not fell_back and embedder_avoids_rocm(
                backend, preferred_llamacpp_backend()
            ):
                avoiding_rocm = True
                self.log.info(
                    f"Loading '{model_name}' on llama.cpp's CPU backend: "
                    f"{EMBEDDER_ON_CPU_WITH_ROCM}"
                )
                backend = "cpu"
            if backend:
                request_data["llamacpp_backend"] = backend
        if model_name in EMBEDDER_MODELS:
            # Saved so Lemonade's own auto-loads (``/embeddings``) keep the
            # ubatch too; never into the config of a server the user runs.
            save_options = not self.is_users_server()
        elif save_options is None:
            # Lemonade's auto-load after an eviction would otherwise auto-tune
            # the window, to 4096 for a model with no saved options.
            save_options = ctx_size is not None and not self.is_users_server()
        if users_args:
            # A save replaces the model's whole entry, so one the user
            # configured is left alone whatever the caller asked for.
            save_options = False
        # Only GAIA's own chat flag sets: embedders are tiny and never need
        # --override-tensor token_embd=Vulkan0 (which fails with unknown buffer
        # type when Vulkan0 isn't exposed), and callers' explicit args stay as-is.
        if not users_args and gaia_chat_args:
            backend = request_data.get("llamacpp_backend") or saved_backend
            tables_in_ram = (
                model_name.lower().removeprefix("user.") in CPU_TOKEN_EMBD_MODELS
            )
            if (
                (backend is None or backend == "vulkan")
                # With the GPU blocked, the check below is what warns about it.
                and (not tables_in_ram or self._gpu_access_problem())
                and self._token_tables_go_on_gpu(backend)
            ):
                llamacpp_args = with_gpu_token_embd(llamacpp_args)
        if llamacpp_args:
            request_data["llamacpp_args"] = llamacpp_args
        if ctx_size is not None:
            request_data["ctx_size"] = ctx_size
        if save_options:
            request_data["save_options"] = save_options
        url = f"{self.base_url}/load"

        crash_key = _crashed_load_key(self.base_url, request_data, users_args)
        crashed = _recent_crash(crash_key)
        if crashed is not None:
            ago, message = crashed
            wait = int(MODEL_LOAD_CRASH_COOLDOWN_S - ago) + 1
            self.log.warning(
                f"Not loading {model_name}: the same load failed {int(ago)}s ago."
            )
            raise LemonadeClientError(
                f"Not loading {model_name} again yet: the same load failed "
                f"{int(ago)}s ago. {message} GAIA tries this load again in "
                f"{wait}s, or at once if the model's load options change."
            )

        _forget_parallel_capacity(self.base_url, model_name)
        noted = call_ledger.begin(
            "load", url=url, request=dict(request_data), timeout_s=timeout
        )
        log_start = _server_log_size(self.base_url)
        try:
            if managed_embedder and request_data.get("llamacpp_backend") != "cpu":
                response = self._post_embedder_load(
                    url, request_data, timeout, model_name, load_retries
                )
            else:
                response = self._post_load_with_transient_retry(
                    url, request_data, timeout, model_name, load_retries
                )
            call_ledger.end(noted)
            self.log.debug(f"Loaded {model_name} successfully: response={response}")
            self.model = model_name
            return response
        except Exception as e:
            call_ledger.end(noted, error=e)
            original_error = str(e)

            # Check if this is a corrupt/incomplete download error
            is_corrupt = self._is_corrupt_download_error(e)
            if is_corrupt:
                self.log.warning(
                    f"{_emoji('⚠️', '[INCOMPLETE]')} Model '{model_name}' has incomplete "
                    f"or corrupted files"
                )
                self.log.debug(
                    f"Corrupt-download classified from load error: {original_error}. "
                    f"Repairing (resume, then one delete + re-download if needed)."
                )

                # Honor `prompt`: a non-interactive caller (boot init in the
                # FastAPI lifespan threadpool) passes prompt=False — never call
                # input() there. Auto-proceed through the bounded recovery
                # instead of dead-ending on EOFError (#1293).
                if prompt and not _prompt_user_for_repair(model_name):
                    raise ModelDownloadCancelledError(
                        f"User declined to repair incomplete model: {model_name}"
                    )

                # Try to resume download first (Lemonade handles partial files)
                self.log.info(
                    f"{_emoji('📥', '[RESUME]')} Resuming download to repair "
                    f"'{model_name}'..."
                )

                try:
                    # First attempt: resume download
                    if self._consume_pull_stream(model_name, "resume"):
                        # Retry loading
                        response = self._post_load_with_transient_retry(
                            url, request_data, timeout, model_name, load_retries
                        )
                        self.log.info(
                            f"{_emoji('✅', '[OK]')} Loaded {model_name} after resume"
                        )
                        self.model = model_name
                        return response

                except ModelDownloadCancelledError:
                    # Stop is the user's choice, not a failed resume: never
                    # go on to delete the model.
                    raise
                except Exception as resume_error:
                    # A resume that failed while Stop was pressed (a timeout
                    # racing it) is still a Stop: check before deleting.
                    stop_pressed = current_cancel_check()
                    if stop_pressed is not None and stop_pressed():
                        raise ModelDownloadCancelledError(
                            f"Repair of {model_name} stopped at your request; "
                            "the model was left as it is."
                        ) from resume_error
                    self.log.warning(
                        f"{_emoji('⚠️', '[RETRY]')} Resume failed: {resume_error}"
                    )

                    if self.is_users_server():
                        from gaia.llm.lemonade_choice import users_server_repair_message

                        raise UsersServerUnchangedError(
                            users_server_repair_message(
                                self.base_url, model_name, resume_error
                            )
                        ) from resume_error

                    # Honor `prompt` before the destructive delete too.
                    if prompt and not _prompt_user_for_delete(model_name):
                        raise LemonadeClientError(
                            f"Resume download failed for '{model_name}'. "
                            f"You can manually delete the model and try again."
                        )

                    # Second (and final) attempt: delete and re-download from
                    # scratch. Bounded to ONE delete + re-download — no loops.
                    try:
                        self.log.info(
                            f"{_emoji('🗑️', '[DELETE]')} Resume failed; deleting "
                            f"corrupt '{model_name}' and re-downloading once..."
                        )
                        self.delete_model(model_name)

                        self.log.info(
                            f"{_emoji('📥', '[FRESH]')} Starting fresh download..."
                        )
                        if self._consume_pull_stream(model_name, "fresh download"):
                            # Retry loading
                            response = self._post_load_with_transient_retry(
                                url, request_data, timeout, model_name, load_retries
                            )
                            self.log.info(
                                f"{_emoji('✅', '[OK]')} Loaded {model_name} after fresh download"
                            )
                            self.model = model_name
                            return response

                        # Stream ended without a completion event — treat the
                        # bounded recovery as exhausted (fall through to raise).
                        raise LemonadeClientError(
                            f"Fresh download did not complete for '{model_name}'"
                        )

                    except ModelDownloadCancelledError:
                        raise
                    except Exception as fresh_error:
                        self.log.error(
                            f"{_emoji('❌', '[FAIL]')} Fresh download also failed: {fresh_error}"
                        )
                        raise LemonadeClientError(
                            f"Failed to repair model '{model_name}' after resume and one "
                            f"delete + re-download attempt ({fresh_error}). "
                            f"Try the Force-redownload action in the Agent UI, or manually "
                            f"delete the model and re-run. "
                            f"{lemonade_log_hint(self.base_url)}"
                        ) from fresh_error

            # Check if this is a "model not found" error and auto_download is enabled
            if not (auto_download and self._is_model_error(e)):
                # Not a model error or auto_download disabled - re-raise
                self.log.error(f"Failed to load {model_name}: {original_error}")
                if avoiding_rocm and not isinstance(e, LemonadeAuthError):
                    raise LemonadeClientError(
                        f"Failed to load {model_name}: {original_error}. "
                        f"{_embedder_on_cpu_remedy(model_name)}"
                    ) from e
                gpu_hint = (
                    self._unusable_gpu_hint(request_data, e, log_start)
                    if self._is_cli_arg_load_error(e)
                    or self._is_transient_load_error(e)
                    else ""
                )
                if not isinstance(e, LemonadeAuthError) and self._is_cli_arg_load_error(
                    e
                ):
                    # Deterministic CLI arg rejection: lead with the flag hint, not GPU-crash advice.
                    engine_hint = _untested_engine_hint(
                        recipe or self._known_recipe(model_name), model_name
                    )
                    message = (
                        f"Failed to load {model_name}: {original_error}."
                        f"{_load_args_hint(llamacpp_args, users_args)}"
                        f"{gpu_hint or _chosen_backend_hint(chosen_backend)}"
                        f"{engine_hint}"
                    )
                    _remember_crashed_load(
                        _crashed_load_key(self.base_url, request_data, users_args),
                        message,
                    )
                    raise LemonadeClientError(message) from e
                if self._is_transient_load_error(e):
                    # Outlived any retries, so name the likely cause.
                    engine_hint = _untested_engine_hint(
                        recipe or self._known_recipe(model_name), model_name
                    )
                    advice = gpu_hint or (
                        f" {backend_crash_remedy(model_name)}"
                        f"{_load_args_hint(llamacpp_args, users_args)}"
                        f"{_chosen_backend_hint(chosen_backend)}"
                    )
                    message = (
                        f"Failed to load {model_name}: {original_error}."
                        f"{advice}{engine_hint}"
                    )
                    # Re-keyed: an embedder's CPU fallback changes the backend.
                    _remember_crashed_load(
                        _crashed_load_key(self.base_url, request_data, users_args),
                        message,
                    )
                    raise LemonadeClientError(message) from e
                if chosen_backend and not isinstance(e, LemonadeAuthError):
                    raise LemonadeClientError(
                        f"Failed to load {model_name}: {original_error}."
                        f"{_chosen_backend_hint(chosen_backend)}"
                    ) from e
                engine_hint = (
                    ""
                    if isinstance(e, LemonadeAuthError)
                    else _untested_engine_hint(
                        recipe or self._known_recipe(model_name), model_name
                    )
                )
                if engine_hint and (
                    e.__class__ is LemonadeClientError
                    or not isinstance(e, LemonadeClientError)
                ):
                    raise LemonadeClientError(
                        f"Failed to load {model_name}: {original_error}.{engine_hint}"
                    ) from e
                if isinstance(e, LemonadeClientError):
                    raise
                raise LemonadeClientError(
                    f"Failed to load {model_name}: {original_error}"
                )

            # Auto-download flow
            self.log.info(
                f"{_emoji('📥', '[AUTO-DOWNLOAD]')} Model '{model_name}' not found, "
                f"initiating auto-download..."
            )

            # Get model info and size estimate
            model_info = self.get_model_info(model_name)
            size_gb = model_info["size_gb"]
            estimated_minutes = self._estimate_download_time(size_gb)

            # Prompt user for confirmation (if prompt=True)
            if prompt:
                if not _prompt_user_for_download(
                    model_name, size_gb, estimated_minutes
                ):
                    raise ModelDownloadCancelledError(
                        f"User declined download of {model_name}"
                    )
            else:
                # Log the download info without prompting
                self.log.info(
                    f"   {_emoji('📦', '[SIZE]')} Model size: {size_gb:.1f} GB"
                )
                self.log.info(
                    f"   {_emoji('⏱️', '[ETA]')} Estimated time: ~{estimated_minutes} minutes"
                )

            free_bytes, storage_path = self._model_storage_free_bytes()
            _check_disk_space(size_gb, free_bytes, storage_path)

            # Create and track download task
            download_task = DownloadTask(model_name=model_name, size_gb=size_gb)
            with self._downloads_lock:
                self.active_downloads[model_name] = download_task

            try:
                # Use streaming download for better performance and no timeouts
                self.log.info(
                    f"   {_emoji('⏳', '[DOWNLOAD]')} Downloading model with streaming..."
                )

                # Stream download with simple progress logging
                download_complete = False
                last_logged_percent = -10  # Log at 0%, 10%, 20%, etc.

                for event in self.pull_model_stream(model_name=model_name):
                    # Check for cancellation
                    if download_task and download_task.is_cancelled():
                        raise ModelDownloadCancelledError(
                            f"Download cancelled: {model_name}"
                        )

                    event_type = event.get("event")
                    if event_type == "progress":
                        percent = event.get("percent", 0)
                        # Log every 10%
                        if percent >= last_logged_percent + 10:
                            bytes_dl = event.get("bytes_downloaded", 0)
                            bytes_total = event.get("bytes_total", 0)
                            if bytes_total > 0:
                                gb_dl = bytes_dl / (1024**3)
                                gb_total = bytes_total / (1024**3)
                                self.log.info(
                                    f"   {_emoji('📥', '[PROGRESS]')} "
                                    f"{percent}% ({gb_dl:.1f}/{gb_total:.1f} GB)"
                                )
                            last_logged_percent = percent
                    elif event_type == "complete":
                        download_complete = True
                    elif event_type == "error":
                        raise LemonadeClientError(
                            f"Download failed: {event.get('error', 'Unknown error')}"
                        )

                if download_complete:
                    # Retry loading after successful download
                    self.log.info(
                        f"{_emoji('🔄', '[RETRY]')} Retrying model load: {model_name}"
                    )
                    response = self._post_load_with_transient_retry(
                        url, request_data, timeout, model_name, load_retries
                    )
                    self.log.info(
                        f"{_emoji('✅', '[OK]')} Loaded {model_name} successfully after download"
                    )
                    self.model = model_name
                    return response
                else:
                    raise LemonadeClientError(
                        f"Model download did not complete for '{model_name}'"
                    )

            except ModelDownloadCancelledError:
                self.log.warning(f"Download cancelled for {model_name}")
                raise
            except InsufficientDiskSpaceError:
                self.log.error(f"Insufficient disk space for {model_name}")
                raise
            except Exception as download_error:
                self.log.error(f"Auto-download failed: {download_error}")
                raise LemonadeClientError(
                    f"Failed to auto-download '{model_name}': {download_error}"
                )
            finally:
                # Clean up download task
                with self._downloads_lock:
                    self.active_downloads.pop(model_name, None)

    def unload_model(
        self,
        model_name: Optional[str] = None,
        *,
        ignore_if_not_loaded: bool = False,
    ) -> Dict[str, Any]:
        """
        Unload a model from the server.

        Args:
            model_name: Unload ONLY this model — Lemonade's /unload leaves any
                other loaded models resident. If None, unload all models
                (global), the historical behavior other callers rely on.
            ignore_if_not_loaded: When True and a scoped unload targets a model
                that isn't currently loaded, treat Lemonade's 404 "Model not
                loaded" as a successful no-op instead of raising. For callers
                that unload only to force a fresh reload (e.g. RAG's embedder
                refresh), an empty slot on a cold start is expected, not an
                error. Any other failure (server down, auth, 500) still raises.

        Called inside a request to the model, the unload first waits until this
        process's other requests sharing it have finished, or fails at the wait
        limit, rather than cutting their replies off (:func:`_unloading_alone`).

        Returns:
            Dict containing the status of the unload operation
        """
        url = f"{self.base_url}/unload"
        data = {"model_name": model_name} if model_name else None
        try:
            with _unloading_alone(model_name or None):
                response = self._send_request("post", url, data)
        except LemonadeClientError as e:
            if ignore_if_not_loaded and model_name and "not loaded" in str(e).lower():
                self.log.info("Model %s not loaded; nothing to unload", model_name)
                return {"status": "not_loaded", "model_name": model_name}
            raise
        _forget_parallel_capacity(self.base_url, model_name)
        if model_name is None or self.model == model_name:
            self.model = None
        self.log.info(f"Model unloaded successfully: {response}")
        return response

    def health_check(self, timeout=None) -> Dict[str, Any]:
        """
        Check server health.

        Args:
            timeout: Optional requests-style timeout — a scalar, or a
                ``(connect, read)`` tuple. Defaults to ``PROBE_TIMEOUT``, so a
                server that accepts and then never answers (mid-model-load)
                fails the probe in seconds instead of blocking it.

        Returns:
            Dict containing the server status and loaded model

        Raises:
            LemonadeUnresponsiveError: The server accepted but did not answer.
            LemonadeClientError: If the health check fails
        """
        url = f"{self.base_url}/health"
        health = self._send_request("get", url, timeout=timeout or PROBE_TIMEOUT)
        _remember_parallel_capacity(self.base_url, health)
        return health

    def get_stats(self) -> Dict[str, Any]:
        """
        Get performance statistics from the last request.

        Lemonade's ``/stats`` only ever measures generation (prefill + decode)
        — it has no notion of the model-load latency that precedes a cold
        request, so a cold turn's ``time_to_first_token`` alone silently
        undercounts (#2924). When THIS client itself loaded the model for
        the request whose stats these are, ``model_load_seconds`` (measured
        client-side around the ``/load`` call) is merged in so a caller can
        attribute that latency instead of dropping it.

        Returns:
            Dict containing performance statistics, plus ``model_load_seconds``
            when a model load happened as part of the most recent request.
        """
        url = f"{self.base_url}/stats"
        stats = self._send_request("get", url)
        if isinstance(stats, dict) and self._last_model_load_seconds is not None:
            stats = dict(stats)
            stats["model_load_seconds"] = self._last_model_load_seconds
        return stats

    def get_system_info(
        self, verbose: bool = False, timeout=SYSTEM_INFO_TIMEOUT
    ) -> Dict[str, Any]:
        """
        Get system hardware information and device enumeration.

        Args:
            verbose: If True, returns additional details like Python packages
                     and extended system information

        Returns:
            Dict containing system information:
            - OS Version
            - Processor details
            - Physical Memory (RAM)
            - devices: Dictionary with device information
              - cpu: Name, cores, threads, availability
              - amd_igpu: AMD integrated GPU name, VRAM, driver version, availability
              - amd_dgpu: AMD discrete GPU list
              - amd_npu: AMD NPU name, driver version, power mode, availability
            - model_storage: the model cache's ``path``, ``free_bytes``,
              ``total_bytes``, and ``used_bytes``

        Examples:
            # Check available devices
            sysinfo = client.get_system_info()
            devices = sysinfo.get("devices", {})

            # Select best device
            if devices.get("amd_npu", {}).get("available"):
                print("Using NPU for acceleration")
            elif devices.get("amd_igpu", {}).get("available"):
                print("Using iGPU for acceleration")
            else:
                print("Using CPU")

            # Get detailed info
            detailed = client.get_system_info(verbose=True)
        """
        url = f"{self.base_url}/system-info"
        if verbose:
            url += "?verbose=true"
        return self._send_request("get", url, timeout=timeout)

    def get_hardware_info(self, first_wait: Optional[float] = None) -> Dict[str, Any]:
        """This PC's devices, memory and default llama.cpp backend, within seconds.

        Like :meth:`get_system_info`, but when Lemonade does not answer (it can
        take a minute with no internet) this returns the hardware it last
        reported. Use it for anything a chat waits on; use
        :meth:`get_system_info` for install, disk or cloud state.
        *first_wait* caps the wait when nothing was reported before.
        """
        info, _live = read_system_info(
            self.base_url,
            self.get_system_info,
            first_wait=first_wait,
            **_key_arg(self.given_api_key),
        )
        return info

    def validate_context_size(
        self,
        required_tokens: int = 32768,
        quiet: bool = False,
    ) -> tuple:
        """
        Validate that Lemonade server has sufficient context size.

        Checks the /health endpoint to verify the server's context size
        meets the required minimum.

        Args:
            required_tokens: Minimum required context size in tokens (default: 32768)
            quiet: Suppress output messages

        Returns:
            Tuple of (success: bool, error_message: Optional[str])
            - success: True if context size is sufficient
            - error_message: Description of the issue if validation failed, None if successful

        Example:
            client = LemonadeClient()
            success, error = client.validate_context_size(required_tokens=32768)
            if not success:
                print(f"Context validation failed: {error}")
                sys.exit(1)
        """
        try:
            health = self.health_check()

            reported_ctx = loaded_ctx_size(health.get("all_models_loaded")) or 0

            if reported_ctx >= required_tokens:
                self.log.debug(
                    f"Context size validated: {reported_ctx} >= {required_tokens}"
                )
                return True, None
            else:
                error_msg = (
                    f"Insufficient context size: server has {reported_ctx} tokens, "
                    f"but {required_tokens} tokens are required. Restart Lemonade "
                    f"Server. {self._start_command_hint(required_tokens)}"
                )
                if not quiet:
                    print(f"❌ {error_msg}")
                return False, error_msg

        except Exception as e:
            self.log.warning(f"Context validation failed: {e}")
            if not quiet:
                print(f"⚠️  Context validation failed: {e}")
            return True, None  # Don't block on connection errors

    def get_status(self, include_catalog: bool = True) -> LemonadeStatus:
        """
        Get comprehensive Lemonade status.

        Args:
            include_catalog: Also read ``/models`` to give loaded entries their
                catalog ``labels`` and ``recipe``. A residency check needs only
                ``/health``, so it skips the second round trip.

        Returns:
            LemonadeStatus with server status and loaded models; ``busy`` when
            the server accepted the probe but did not answer it in time.
        """
        status = LemonadeStatus(url=f"http://{self.host}:{self.port}")

        try:
            health = self.health_check()
            status.running = True
            status.health_data = health
            status.version = health.get("version")

            # The first local LLM's window: speech, embedding and cloud entries
            # can sort first and carry a placeholder ctx_size.
            all_models = health.get("all_models_loaded") or []
            status.context_size = loaded_ctx_size(all_models) or 0

            # Loaded models: ``/health.all_models_loaded`` should be used,
            # NOT ``/models`` (`/health.all_models_loaded`` gets what is in
            # current memory, not the full catalog).
            #
            # We enrich each health entry with the matching catalog entry's
            # ``labels`` so the existing label-based filters (``"image" not in
            # labels``) keep working, and expose both ``id`` (catalog-style)
            # and ``model_name`` (health-style) so all known consumers parse
            # correctly.
            try:
                catalog_by_id = (
                    {m.get("id"): m for m in self.list_models().get("data", [])}
                    if include_catalog
                    else {}
                )
            except LemonadeClientError as exc:
                # Loaded models still report; only their labels/recipe go blank.
                self.log.warning(
                    "Lemonade model catalog lookup failed; loaded models are "
                    "listed without labels or recipe: %s",
                    exc,
                )
                catalog_by_id = {}

            loaded_enriched = []
            for hm in all_models:
                name = hm.get("model_name") or hm.get("checkpoint", "")
                catalog = catalog_by_id.get(name, {})
                loaded_enriched.append(
                    {
                        "id": name,  # catalog-style key for backward compat
                        "model_name": name,
                        "type": hm.get("type"),
                        "labels": catalog.get("labels", []),
                        # Carried through so consumers can tell a gateway-routed
                        # model from a local one. Without it every ctx-size and
                        # slot decision downstream treats a cloud model as local.
                        "recipe": catalog.get("recipe") or hm.get("recipe", ""),
                        "device": hm.get("device"),
                        "recipe_options": hm.get("recipe_options", {}),
                        "checkpoint": hm.get("checkpoint", ""),
                        # Trained-context ceiling (#2992) — ``/health`` reports
                        # this directly on the loaded entry, so no second
                        # catalog round trip is needed once a model is loaded.
                        "max_context_window": hm.get("max_context_window")
                        or catalog.get("max_context_window"),
                        "_health": hm,
                    }
                )
            status.loaded_models = loaded_enriched
        except LemonadeAuthError:
            raise  # propagate auth errors; don't misreport as "server not running"
        except LemonadeUnresponsiveError as e:
            self.log.warning(str(e))
            status.running = False
            status.busy = True
            status.error = str(e)
        except Exception as e:
            self.log.debug(f"Failed to get status: {e}")
            status.running = False
            status.error = str(e)

        return status

    def get_agent_profile(self, agent: str) -> Optional[AgentProfile]:
        """
        Get agent profile by name.

        Args:
            agent: Name of the agent (chat, rag, talk, vlm, etc.)

        Returns:
            AgentProfile if found, None otherwise
        """
        return AGENT_PROFILES.get(agent.lower())

    def list_agents(self) -> List[str]:
        """
        List all available agent profiles.

        Returns:
            List of agent profile names
        """
        return list(AGENT_PROFILES.keys())

    def get_required_models(self, agent: str = "all") -> List[str]:
        """
        Get list of model IDs required for an agent or all agents.

        Args:
            agent: Agent name or "all" for all unique models

        Returns:
            List of model IDs (e.g., ["Gemma-4-E4B-it-GGUF", ...])
        """
        model_ids = set()

        if agent.lower() == "all":
            # Collect all unique models across all agents
            for profile in AGENT_PROFILES.values():
                for model_key in profile.models:
                    if model_key in MODELS:
                        model_ids.add(MODELS[model_key].model_id)
        else:
            # Get models for specific agent
            profile = self.get_agent_profile(agent)
            if profile:
                for model_key in profile.models:
                    if model_key in MODELS:
                        model_ids.add(MODELS[model_key].model_id)

        return list(model_ids)

    def check_model_available(self, model_id: str) -> bool:
        """
        Check if a model is available (downloaded) on the server.

        Args:
            model_id: Model ID to check

        Returns:
            True if model is available, False otherwise
        """
        try:
            # Use list_models with show_all=True to get download status
            models = self.list_models(show_all=True)
            for model in models.get("data", []):
                if _model_ids_match(model.get("id"), model_id):
                    return bool(
                        model.get("downloaded", False)
                        or cloud_model_provider(model_id, model)
                    )
        except LemonadeClientError as exc:
            self.log.warning(
                "Could not check model availability (%s). "
                "Check the Lemonade connection and authentication, then retry.",
                type(exc).__name__,
            )
        return False

    def check_model_loaded(self, model_id: str) -> bool:
        """
        Check if a specific model is loaded in memory (not merely downloaded).

        Args:
            model_id: Model ID to check

        Returns:
            True if ``/health`` lists the model as loaded, False otherwise

        Raises:
            LemonadeClientError: If the health check fails
        """
        loaded = self.health_check().get("all_models_loaded", [])
        return any(_model_ids_match(m.get("model_name"), model_id) for m in loaded)

    def _check_lemonade_installed(self) -> bool:
        """
        Check if lemonade-server is available.

        Checks in this order:
        1. Try health check on configured URL (LEMONADE_BASE_URL or default)
        2. If GAIA's own server (``gaia init``) is the one to start, True
        3. If localhost and health check fails, check if binary is in PATH (for auto-start)
        4. If remote server and health check fails, return False (can't auto-start)

        Returns:
            True if server is available or can be started, False otherwise
        """
        # First, always try health check to see if server is already running
        try:
            health = self.health_check()
            if health.get("status") == "ok":
                return True
        except LemonadeUnresponsiveError:
            return True  # up but busy; initialize() reports it as such
        except Exception as exc:
            get_logger(__name__).debug(
                "Lemonade health check failed before installation check: %s", exc
            )

        if gaia_runs_lemonade(self.base_url):
            return True

        # Health check failed - determine if we can auto-start
        is_localhost = self.host in ("localhost", "127.0.0.1", "::1")

        if is_localhost:
            # Local server not running - check if tooling is installed for
            # auto-start (modern LemonadeServer.exe/lemond or legacy CLI)
            return resolve_lemonade().found
        else:
            # Remote server not responding and we can't auto-start it
            return False

    def get_lemonade_version(self) -> Optional[str]:
        """
        Get the installed Lemonade version.

        Returns:
            Version string (e.g., "10.7.0") or None if unable to determine
        """
        return get_installed_version(resolve_lemonade())

    @staticmethod
    def _start_command_hint(ctx_size: Optional[int]) -> str:
        """Platform-accurate "here's how to start it" text for the user.

        Delegates to the shared resolver so modern installs aren't told to
        run the removed ``lemonade-server`` CLI, and so platforms started
        from a GUI get prose instead of an invented shell command.
        """
        return describe_start_hint(ctx_size).instruction

    def _check_version_compatibility(
        self,
        expected_version: str,
        actual_version: Optional[str] = None,
        quiet: bool = False,
    ) -> Optional[bool]:
        """Check a Lemonade Server version against ``LEMONADE_MIN_VERSION``.

        Args:
            expected_version: The version GAIA installs (e.g. ``LEMONADE_VERSION``);
                a supported version that differs only gets a note.
            actual_version: The version a running server reported. If None,
                the installed Lemonade CLI is asked, before a start.
            quiet: Suppress console output (the log still records it).

        Returns:
            True when the version meets the floor. None only when no server is
            running and the CLI's version cannot be read: the server's own
            report is checked once it answers.

        Raises:
            LemonadeVersionError: The version is below the floor, or a running
                server reported none GAIA can read.
        """
        if actual_version is None:
            actual_version = self.get_lemonade_version()
            if parse_version(actual_version) is None:
                self.log.info(
                    "Installed Lemonade reports no readable version (%r); "
                    "checking the server's once it answers",
                    actual_version,
                )
                return None

        check_lemonade_version(actual_version, self.base_url)

        if base_version(actual_version) != base_version(expected_version) and not quiet:
            print(
                f"{_emoji('⚠️', '[WARN]')}  Lemonade Server version: "
                f"v{actual_version} (expected v{expected_version})"
            )
            print("   Consider updating: https://lemonade-server.ai")
        return True

    def _version_error_status(
        self, status: LemonadeStatus, error: LemonadeVersionError, quiet: bool
    ) -> LemonadeStatus:
        """Report a too-old server on ``status`` and the console."""
        self.log.error(str(error))
        if not quiet:
            print(f"{_emoji('❌', '[ERROR]')} {error}")
        status.error = str(error)
        return status

    def initialize(
        self,
        agent: str = "mcp",
        ctx_size: Optional[int] = None,
        auto_start: bool = True,
        timeout: int = 120,
        verbose: bool = False,  # pylint: disable=unused-argument
        quiet: bool = False,
    ) -> LemonadeStatus:
        """
        Initialize Lemonade Server for a specific agent.

        This method:
        1. Checks if lemonade-server is installed
        2. Checks if server is running (health endpoint)
        3. Auto-starts the server if not running
        4. Validates context size and shows warning if too small

        With auto-download enabled, models are downloaded on-demand when needed,
        so we don't validate model availability during initialization.

        Args:
            agent: Agent name (gaia, chat, email, rag, talk, vlm, minimal, mcp)
            ctx_size: Override context size (default: 32768 for most agents)
            auto_start: Automatically start server if not running
            timeout: Timeout in seconds for server startup
            verbose: Enable verbose output
            quiet: Suppress output (only errors)

        Returns:
            LemonadeStatus with server status and loaded models

        Example:
            client = LemonadeClient()
            status = client.initialize(agent="chat")

            # Initialize with custom context size
            status = client.initialize(agent="chat", ctx_size=65536)
        """
        profile = self.get_agent_profile(agent)
        if not profile:
            if not quiet:
                print(
                    f"{_emoji('⚠️', '[WARN]')}  Unknown agent '{agent}', using 'mcp' profile"
                )
            profile = AGENT_PROFILES["mcp"]

        # Use 32768 as default context size for all agents (suitable for most tasks)
        # User can override with ctx_size parameter if needed
        required_ctx = ctx_size or 32768

        if not quiet:
            print(f"🍋 Initializing Lemonade for {profile.display_name}")
            print(f"   Context size: {required_ctx}")

        # Check if lemonade-server is installed
        if not self._check_lemonade_installed():
            status = LemonadeStatus(url=f"http://{self.host}:{self.port}")
            status.running = False
            configured = configured_lemonade_url()
            if configured:
                status.error = f"Lemonade Server at {configured} not reachable"
                if not quiet:
                    print(f"{_emoji('❌', '[ERROR]')} {status.error}")
                    print(
                        "   Start Lemonade on that host, or unset "
                        "LEMONADE_BASE_URL to use GAIA's own server."
                    )
                    print("")
                return status
            if not quiet:
                print(f"{_emoji('❌', '[ERROR]')} Lemonade Server is not installed")
                print("")
                print(
                    f"{_emoji('📥', '[DOWNLOAD]')} Install GAIA's Lemonade Server "
                    "with: gaia init"
                )
                print("")
            status.error = "Lemonade Server not installed"
            return status

        from gaia.version import LEMONADE_VERSION

        # Check current status
        status = self.get_status()

        if status.busy:
            if not quiet:
                print(f"⏳ {status.error}")
            return status

        if status.running:
            if not quiet:
                print("✅ Lemonade Server is running")
                if status.version:
                    print(f"   Server version: {status.version}")
                print(f"   Current context size: {status.context_size}")

            # The running server's version is the one that matters; the CLI's
            # is only consulted when the server does not report one.
            try:
                self._check_version_compatibility(
                    LEMONADE_VERSION, actual_version=status.version, quiet=quiet
                )
            except LemonadeVersionError as e:
                return self._version_error_status(status, e, quiet)

            # Check context size (warning only, not fatal)
            if status.context_size < required_ctx:
                if not quiet:
                    print("")
                    print(
                        f"{_emoji('⚠️', '[WARN]')}  Context size ({status.context_size}) "
                        f"is less than recommended ({required_ctx})"
                    )
                    print(
                        f"   For better performance, restart Lemonade Server. "
                        f"{self._start_command_hint(required_ctx)}"
                    )
                    print("")

            return status

        # Server not running
        if not auto_start:
            if not quiet:
                print(f"{_emoji('❌', '[ERROR]')} Lemonade Server is not running")
                print(f"   {self._start_command_hint(required_ctx)}")
            status.error = "Server not running"
            return status

        # Refuse to start a server already known to be below the floor.
        try:
            self._check_version_compatibility(LEMONADE_VERSION, quiet=quiet)
        except LemonadeVersionError as e:
            return self._version_error_status(status, e, quiet)

        # Auto-start server
        if not quiet:
            print(f"{_emoji('🚀', '[START]')} Starting Lemonade Server...")

        try:
            self.launch_server(ctx_size=required_ctx, background="terminal")

            # Wait for server to be ready
            start_time = time.time()
            while time.time() - start_time < timeout:
                try:
                    health = self.health_check()
                    if health.get("status") == "ok":
                        if not quiet:
                            print(
                                f"{_emoji('✅', '[OK]')} Lemonade Server started successfully"
                            )
                        status = self.get_status()
                        status.running = True
                        try:
                            check_lemonade_version(status.version, self.base_url)
                        except LemonadeVersionError as e:
                            return self._version_error_status(status, e, quiet)
                        return status
                except Exception as exc:
                    get_logger(__name__).debug(
                        "Lemonade startup health probe failed: %s", exc
                    )
                time.sleep(2)

            if not quiet:
                print(f"{_emoji('❌', '[ERROR]')} Failed to start Lemonade Server")
            status.error = "Failed to start server"
        except Exception as e:
            self.log.error(f"Failed to start server: {e}")
            if not quiet:
                print(f"{_emoji('❌', '[ERROR]')} Failed to start Lemonade Server: {e}")
            status.error = str(e)

        return status

    def is_users_server(self) -> bool:
        """True when this client talks to the user's own server ("Use mine").

        GAIA uses that server but never changes its setup: see
        :func:`gaia.llm.lemonade_choice.setup_change_refusal`.
        """
        from gaia.llm.lemonade_choice import is_users_server

        return is_users_server(self.base_url)

    def _users_server_entry(self, model: str) -> Optional[dict]:
        """*model*'s /health entry when it is loaded on the user's own server."""
        if not self.is_users_server():
            return None
        status = self.get_status(include_catalog=False)
        return self._find_loaded_entry(status, model) if status.running else None

    def users_server_window(self, model: str) -> Optional[int]:
        """The window one request to *model* gets on the user's own server, else None.

        GAIA never reloads a model there, so that window is the one in force;
        with parallel requests it is one request's share. None on GAIA's own
        server, when the model isn't loaded, or when its entry reports no window.
        """
        if not self.is_users_server():
            return None
        # History reads this several times a step; one /health per few seconds.
        cache = self.__dict__.setdefault("_users_window_cache", {})
        hit = cache.get(model)
        now = time.monotonic()
        if hit is not None and now - hit[0] < _USERS_WINDOW_TTL_S:
            return hit[1]
        status = self.get_status(include_catalog=False)
        if not status.running:
            return None
        entry = self._find_loaded_entry(status, model)
        window = entry_request_window(entry) if entry is not None else None
        cache[model] = (now, window)
        return window

    def _auth_headers(self) -> Dict[str, str]:
        """Authorization headers for this client's configured API key."""
        return lemonade_auth_headers(self.api_key)

    def _send_request(
        self,
        method: str,
        url: str,
        data: Optional[Dict[str, Any]] = None,
        timeout: int = DEFAULT_REQUEST_TIMEOUT,
    ) -> Dict[str, Any]:
        """
        Send a request to the server and return the response.

        Args:
            method: HTTP method (get, post, etc.)
            url: URL to send the request to
            data: Request payload
            timeout: Request timeout in seconds

        Returns:
            Response as a dict

        Raises:
            LemonadeClientError: If the request fails
        """
        from gaia.llm.lemonade_choice import setup_change_refusal

        refusal = setup_change_refusal(url, method, data)
        if refusal:
            raise UsersServerUnchangedError(refusal)
        try:
            headers = {"Content-Type": "application/json", **self._auth_headers()}

            if method.lower() == "get":
                response = requests.get(
                    url, headers=headers, timeout=timeout, proxies=proxies_for(url)
                )
            elif method.lower() == "post":
                response = requests.post(
                    url,
                    json=data,
                    headers=headers,
                    timeout=timeout,
                    proxies=proxies_for(url),
                )
            else:
                raise LemonadeClientError(f"Unsupported HTTP method: {method}")

            # 401 must be caught BEFORE the generic 4xx branch so the wrong-key
            # error never includes ``response.text`` — some misconfigured
            # reverse proxies reflect the request Authorization header in the
            # 401 body, which would leak the key into our user-visible error.
            # Also keeps ``_execute_with_auto_download._is_model_error`` from
            # substring-matching an auth message into a model-not-found retry.
            if response.status_code == 401:
                error = LemonadeAuthError(
                    "Lemonade returned 401 Unauthorized. Verify LEMONADE_API_KEY "
                    f"is correct (currently {'set' if self.api_key else 'unset'}). "
                    "See https://lemonade-server.ai/docs/guide/configuration/"
                    "#api-key-and-security"
                )
                error.http_status = response.status_code
                raise error

            if response.status_code >= 400:
                body = http_body_text(response)
                if _admin_key_required(response.status_code, body):
                    error = AdminKeyRequiredError(ADMIN_KEY_REQUIRED)
                else:
                    error = LemonadeClientError(
                        f"Request failed with status {response.status_code}: "
                        f"{_brief_body(body, self.base_url)}"
                    )
                # Kept so a caller can tell a busy server (5xx) from a stopped
                # one without reading the message.
                error.http_status = response.status_code
                raise error

            return response.json()

        except (
            requests.exceptions.InvalidSchema,
            requests.exceptions.MissingSchema,
        ) as e:
            raise LemonadeClientError(
                f"The Lemonade address {redact_url_userinfo(self.base_url)} has no "
                "http:// or https://. Give the full address, for example "
                "http://localhost:13305, wherever it was set (for example "
                "LEMONADE_BASE_URL or --lemonade-url)."
            ) from e

        except requests.exceptions.ReadTimeout as e:
            if method.lower() != "get":
                raise LemonadeClientError(f"Request failed: {str(e)}") from e
            read = timeout[1] if isinstance(timeout, tuple) else timeout
            raise LemonadeUnresponsiveError(
                f"Request failed: {e}. Lemonade at {redact_url_userinfo(self.base_url)} accepted the "
                f"connection but did not answer within {read:g}s: it is busy (for "
                "example loading a model) or stuck. If it persists, check the "
                "Lemonade server log."
            ) from e
        except requests.exceptions.RequestException as e:
            raise LemonadeClientError(f"Request failed: {str(e)}") from e
        except json.JSONDecodeError as e:
            raise LemonadeClientError(
                "Failed to parse response as JSON: "
                f"{_brief_body(http_body_text(response), self.base_url)}"
            ) from e


_HTML_BODY_RE = re.compile(r"^\s*<(!doctype\s+html|html)\b", re.IGNORECASE)


def _brief_body(body: str, base_url: str) -> str:
    """*body* for an error message; a web page is named, not dumped."""
    if _HTML_BODY_RE.match(body or ""):
        return (
            f"{redact_url_userinfo(base_url)} answered with a web page, not "
            "Lemonade's API. Check that the address points at a Lemonade Server."
        )
    return body


def create_lemonade_client(
    model: Optional[str] = None,
    host: Optional[str] = None,
    port: Optional[int] = None,
    auto_start: bool = False,
    auto_load: bool = False,
    auto_pull: bool = True,
    verbose: bool = True,
    background: str = "terminal",
    keep_alive: bool = False,
    api_key: Optional[str] = None,
    ctx_size_override: Optional[int] = None,
    model_lease_priority: Optional[str] = None,
) -> LemonadeClient:
    """
    Factory function to create and configure a LemonadeClient instance.

    This function provides a simplified way to create a LemonadeClient instance
    with proper configuration from environment variables and/or explicit parameters.

    Args:
        model: Name of the model to use
               (defaults to env var LEMONADE_MODEL or DEFAULT_MODEL_NAME)
        host: Host address for the Lemonade server
              (defaults to env var LEMONADE_HOST; see the note below)
        port: Port number for the Lemonade server
              (defaults to env var LEMONADE_PORT; see the note below)
        auto_start: Automatically start the server
        auto_load: Automatically load the model
        auto_pull: Whether to automatically pull the model if it's not available
                   (when auto_load=True)
        verbose: Whether to enable verbose logging
        background: How to run the server if auto_start is True:
                   - "terminal": Launch in a new terminal window (default)
                   - "silent": Run in background with output to log file
                   - "none": Run in foreground
        keep_alive: If True, leave a server this client launched running
                    after ``close()`` and at interpreter exit
        api_key: API key for an authenticated Lemonade server
                 (defaults to env var LEMONADE_API_KEY; ``None`` for unauthenticated)
        ctx_size_override: Instance-scoped exact-pin ctx override (#1892) —
                 forwarded verbatim to ``LemonadeClient``
        model_lease_priority: Broker lease priority for this client's model
                 loads ("interactive"|"background") — forwarded verbatim to
                 ``LemonadeClient`` (#2151 / V2-11)

    Address resolution:
        When neither ``host``/``port`` nor ``LEMONADE_HOST``/``LEMONADE_PORT``
        names an address, the client resolves it: ``LEMONADE_BASE_URL``, then
        GAIA's own embedded server's recorded port, then
        ``DEFAULT_HOST``/``DEFAULT_PORT``. A named host or port outranks
        ``LEMONADE_BASE_URL``.

    Returns:
        A configured LemonadeClient instance
    """
    # Get configuration from environment variables with fallbacks to defaults
    env_model = os.environ.get("LEMONADE_MODEL")
    env_host = os.environ.get("LEMONADE_HOST")
    env_port = os.environ.get("LEMONADE_PORT")

    # Prioritize explicit parameters over environment variables over defaults
    model_name = model or env_model or DEFAULT_MODEL_NAME
    server_host = host or env_host or DEFAULT_HOST
    server_port = port or (int(env_port) if env_port else DEFAULT_PORT)

    # A named host or port wins; otherwise let the client resolve the address
    # itself — LEMONADE_BASE_URL, then GAIA's own embedded server's dynamic
    # port, then the default. Passing host/port unconditionally pinned every
    # caller to localhost:13305: a documented remote setup was contacted on the
    # developer's own machine, and the embedded server (whose port is chosen at
    # start time, and whose generated API key is keyed to it) was unreachable
    # (#3558).
    client_kwargs = {
        "verbose": verbose,
        "keep_alive": keep_alive,
        "api_key": api_key,
        "ctx_size_override": ctx_size_override,
        "model_lease_priority": model_lease_priority,
    }
    if host is not None or port is not None or env_host or env_port:
        client_kwargs["host"] = server_host
        client_kwargs["port"] = server_port

    # Create the client
    client = LemonadeClient(model=model_name, **client_kwargs)

    # Auto-start server if requested
    if auto_start:
        try:
            # Check if server is already running
            try:
                client.health_check()
                client.log.info("Lemonade server is already running")
            except LemonadeUnresponsiveError as e:
                client.log.warning(f"Lemonade server is running but busy: {e}")
            except LemonadeClientError:
                # Server not running, start it
                client.log.info(
                    f"Starting Lemonade server at {redact_url_userinfo(client.base_url)}"
                )
                client.launch_server(background=background)

                # Perform a health check to verify the server is running
                client.health_check()
        except Exception as e:
            client.log.error(f"Failed to start Lemonade server: {str(e)}")
            raise LemonadeClientError(f"Failed to start Lemonade server: {str(e)}")

    # Cloud models have no local weights or context to preload.
    if auto_load and not client.cloud_model_provider(model_name):
        try:
            # A gateway model has no local weights and no slot — pulling and
            # loading are both meaningless, and load would evict the resident
            # local model to pin a window this model does not have.
            if client._is_cloud_model(model_name):
                client.log.info(
                    f"Model '{model_name}' is gateway-hosted; skipping pull/load"
                )
                return client

            # Check if auto_pull is enabled and model needs to be pulled first
            if auto_pull:
                # Check if model is available
                models_response = client.list_models()
                available_models = [
                    model.get("id", "") for model in models_response.get("data", [])
                ]

                if model_name not in available_models:
                    client.log.info(
                        f"Model '{model_name}' not found in registry. "
                        f"Available models: {available_models}"
                    )
                    client.log.info(
                        f"Attempting to pull model '{model_name}' before loading..."
                    )

                    # Streamed: progress is logged, a silent server ends it after
                    # PULL_IDLE_TIMEOUT_S, and Stop hangs up (which cancels it).
                    try:
                        finished = client._consume_pull_stream(model_name, "download")
                    except ModelDownloadCancelledError:
                        raise
                    except LemonadeClientError as pull_error:
                        raise LemonadeClientError(
                            f"Failed to load {model_name}: could not download it "
                            f"from {redact_url_userinfo(client.base_url)} ({pull_error}). Check the "
                            "model name and your connection, then try again."
                        ) from pull_error
                    if not finished:
                        raise LemonadeClientError(
                            f"Failed to load {model_name}: the download from "
                            f"{redact_url_userinfo(client.base_url)} did not finish (the server ended "
                            "it without reporting completion). Run the command "
                            "again to resume it, or check the Lemonade server log."
                        )
                else:
                    client.log.info(
                        f"Model '{model_name}' found in registry, proceeding with load"
                    )

            # GAIA_LLM_LOAD_WAIT, floored at the time a load alone needs: 0
            # means "don't wait on a busy server", not "no time to load".
            load_timeout = max(RetryPolicy.from_env().load_wait, _MIN_LOAD_SECONDS)
            client.load_model(model_name, timeout=load_timeout)
        except ModelDownloadCancelledError:
            raise
        except LemonadeClientError as e:
            # Re-raised as is: callers branch on its type (auth, memory, disk).
            client.log.error(f"Failed to load {model_name}: {e}")
            raise

    return client
