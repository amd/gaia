# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What the local model server is running, read from Lemonade's own reports.

One reading of ``/health`` and ``/system-info`` answers the questions a user
asks when inference is slow or odd: which Lemonade is this (GAIA's own or the
user's), where is it, and is llama.cpp running on Vulkan, ROCm or the CPU.
Nothing here guesses: a field Lemonade did not report stays ``None``, which
every surface renders as "unknown".
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from gaia.credential_shapes import redact_url_userinfo

#: llama.cpp backends Lemonade's ``/load`` accepts as ``llamacpp_backend``.
LLAMACPP_BACKENDS = ("vulkan", "rocm", "metal", "cpu")
#: Any safe backend name Lemonade reports when ``experimental_backends`` is on.
_BACKEND_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

#: ``/system-info`` backend states that a load can use: installed now, or
#: fetched by Lemonade on first use. ``unsupported`` is never offered.
_USABLE_STATES = frozenset(
    {"installed", "installable", "update_required", "update_available"}
)

#: Shown with the backend when GAIA keeps its embedder off a ROCm GPU.
EMBEDDER_ON_CPU_WITH_ROCM = (
    "Embedding model runs on the CPU with ROCm to avoid a known GPU driver issue."
)

#: Model types that are never the chat model.
_NON_CHAT_TYPES = frozenset(
    {
        "embedding",
        "embed",
        "reranking",
        "rerank",
        "transcription",
        "asr",
        "stt",
        "image",
        "tts",
        "speech",
        "audio",
    }
)


def is_chat_model_entry(entry: Any) -> bool:
    """True for an ``all_models_loaded`` entry that can be the chat model.

    Speech, transcription, embedding, reranking and image models never are,
    whatever loaded last.
    """
    return (
        isinstance(entry, dict)
        and str(entry.get("type") or "").lower() not in _NON_CHAT_TYPES
    )


#: Recipes whose window is set by the model bundle, not by ``/load``: they take
#: no ``ctx_size`` and report the window as the entry's ``max_context_window``.
FIXED_WINDOW_RECIPES = frozenset({"loom"})


def _positive_int(value: Any) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def entry_ctx_size(entry: Any) -> Optional[int]:
    """The window a loaded ``/health`` entry runs at, or None when unreported.

    ``recipe_options.ctx_size`` for recipes that take one. A Loom model's
    window is fixed by its bundle, so it reports none there and gives
    ``max_context_window`` instead; for other recipes that field is only the
    model's ceiling, never the loaded window.
    """
    if not isinstance(entry, dict):
        return None
    ctx = _positive_int(_as_dict(entry.get("recipe_options")).get("ctx_size"))
    if ctx is not None:
        return ctx
    if entry.get("recipe") in FIXED_WINDOW_RECIPES:
        return _positive_int(entry.get("max_context_window"))
    return None


def entry_request_window(entry: Any) -> Optional[int]:
    """The window one request gets on a loaded ``/health`` entry, or None.

    With parallel requests that is ``parallel.context_tokens``: a llama.cpp
    started with ``-np`` and no unified KV cache splits ``ctx_size`` between
    its slots. Otherwise the loaded window (:func:`entry_ctx_size`).
    """
    if not isinstance(entry, dict):
        return None
    per_request = _positive_int(_as_dict(entry.get("parallel")).get("context_tokens"))
    return per_request if per_request is not None else entry_ctx_size(entry)


def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def llamacpp_recipe(system_info: Any) -> Dict[str, Any]:
    """``recipes.llamacpp`` from ``/system-info``, or ``{}`` when absent."""
    return _as_dict(_as_dict(_as_dict(system_info).get("recipes")).get("llamacpp"))


def default_llamacpp_backend(system_info: Any) -> Optional[str]:
    """The backend Lemonade picks when a load names none, or None if unreported."""
    backend = llamacpp_recipe(system_info).get("default_backend")
    return backend if isinstance(backend, str) and backend else None


def embedder_avoids_rocm(
    default_backend: Optional[str], preferred_backend: Optional[str]
) -> bool:
    """Whether GAIA loads its embedder on the CPU because llama.cpp uses ROCm.

    With the chat model and the embedder both on a ROCm GPU, an amdgpu driver
    issue can hold the GPU at 100% while idle (#5267).
    """
    return "rocm" in (default_backend, preferred_backend)


def available_llamacpp_backends(
    system_info: Any, *, experimental: bool
) -> List[Dict[str, Any]]:
    """The llama.cpp backends a user may choose on this machine.

    Only ones in a state Lemonade can run, and only ones GAIA has tested
    unless *experimental*, which offers every one Lemonade reports that
    ``/load`` takes by name.
    """
    from gaia.llm.backend_support import llamacpp_backend_untested

    backends = _as_dict(llamacpp_recipe(system_info).get("backends"))
    usable = []
    for name, info in backends.items():
        if not isinstance(name, str):
            continue
        state = _as_dict(info).get("state")
        tested = not llamacpp_backend_untested(name)
        valid_name = (
            bool(_BACKEND_NAME_RE.fullmatch(name.lower()))
            if experimental
            else name in LLAMACPP_BACKENDS
        )
        if state in _USABLE_STATES and valid_name and (tested or experimental):
            usable.append({"name": name, "state": state, "tested": tested})
    return sorted(usable, key=lambda b: not b["tested"])


def _backend_from_launch(launch_command: Any) -> Optional[str]:
    """The backend named by the llama-server path Lemonade launched, if any.

    Lemonade installs each backend in a directory named after it, so a path
    component equal to a backend name identifies it.
    """
    if not isinstance(launch_command, list) or not launch_command:
        return None
    program = str(launch_command[0]).replace("\\", "/").lower()
    parts = set(program.split("/"))
    for name in LLAMACPP_BACKENDS:
        if name in parts:
            return name
    return None


def describe_loaded_model(
    entry: Dict[str, Any], system_info: Any, *, is_cloud: bool = False
) -> Dict[str, Any]:
    """Name, backend and context window of one ``all_models_loaded`` entry.

    ``backend`` is ``remote`` for a cloud model, ``npu`` for an NPU recipe, a
    llama.cpp backend name, or None when Lemonade did not say.
    ``backend_source`` records how it was learned: ``requested`` (the load
    named it), ``launch`` (the llama-server path), or ``lemonade_default``.
    ``experimental`` marks a model the panel tags Experimental.
    """
    from gaia.llm.backend_support import model_experimental
    from gaia.llm.lemonade_client import resolve_effective_ctx_size

    name = entry.get("model_name") or entry.get("id") or None
    model_type = entry.get("type") if isinstance(entry.get("type"), str) else None
    recipe = entry.get("recipe") if isinstance(entry.get("recipe"), str) else None
    device = entry.get("device") if isinstance(entry.get("device"), str) else None
    options = _as_dict(entry.get("recipe_options"))
    info: Dict[str, Any] = {
        "name": name,
        "model_type": model_type,
        "recipe": recipe,
        "device": device,
        "backend": None,
        "backend_source": None,
        "ctx_size": None,
        "experimental": model_experimental(name),
    }
    if is_cloud or recipe == "cloud":
        info["backend"] = "remote"
        return info

    ctx = entry_ctx_size(entry)
    if ctx is not None:
        info["ctx_size"] = resolve_effective_ctx_size(
            ctx, entry.get("max_context_window")
        )

    if recipe == "llamacpp":
        requested = options.get("llamacpp_backend")
        launched = _backend_from_launch(entry.get("launch_command"))
        if isinstance(requested, str) and requested:
            info["backend"], info["backend_source"] = requested, "requested"
        elif launched:
            info["backend"], info["backend_source"] = launched, "launch"
        else:
            default = default_llamacpp_backend(system_info)
            if default:
                info["backend"], info["backend_source"] = default, "lemonade_default"
    elif device and "npu" in device.lower():
        info["backend"] = "npu"
    elif recipe:
        info["backend"] = recipe
    return info


def _model_key(name: Any) -> str:
    """Lemonade lists a ``user.X`` model as ``X``; compare without the prefix."""
    lowered = str(name or "").lower()
    return lowered[len("user.") :] if lowered.startswith("user.") else lowered


def _chat_entry(
    health: Dict[str, Any], chat_model_id: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """The loaded chat model.

    With ``chat_model_id`` (the model GAIA chats with), only that model, else
    None: on a shared server the root ``model_loaded`` may be another app's.
    Without it, the root ``model_loaded`` if it is a chat model, else the first.
    """
    loaded = [
        m for m in health.get("all_models_loaded") or [] if is_chat_model_entry(m)
    ]
    wanted = _model_key(chat_model_id or health.get("model_loaded"))
    for m in loaded:
        if wanted and _model_key(m.get("model_name")) == wanted:
            return m
    if chat_model_id:
        return None
    return loaded[0] if loaded else None


def _embedder_entry(health: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for m in health.get("all_models_loaded") or []:
        if isinstance(m, dict) and m.get("type") == "embedding":
            return m
    return None


def _other_loaded_entries(
    health: Dict[str, Any], chat: Optional[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Loaded models not already shown as the selected chat or embedding model."""
    shown = (chat, _embedder_entry(health))
    return [
        m
        for m in health.get("all_models_loaded") or []
        if isinstance(m, dict) and not any(m is entry for entry in shown)
    ]


def server_owner(base_url: str, embedded_port: Optional[int]) -> str:
    """``gaia`` for GAIA's own embedded Lemonade, ``user`` for another local one,
    ``remote`` for one on another machine."""
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    if host not in {"localhost", "127.0.0.1", "::1"}:
        return "remote"
    if embedded_port is not None and parsed.port == embedded_port:
        return "gaia"
    return "user"


def describe_model_server(
    *,
    base_url: str,
    owner: str,
    health: Dict[str, Any],
    system_info: Optional[Dict[str, Any]],
    preferred_backend: Optional[str],
    is_cloud_model=lambda _name: False,
    chat_model_id: Optional[str] = None,
    experimental: bool = False,
) -> Dict[str, Any]:
    """Everything the "Model server" panel and the TUI status line show.

    ``system_info`` is None when ``/system-info`` could not be read: the
    loaded models still show, and nothing is offered to choose.
    ``chat_model_id`` is the model GAIA chats with; ``chat_model`` is None
    while it is not loaded, and every other loaded model is listed apart.
    ``experimental`` is the Experimental backends switch.
    """
    parsed = urlparse(base_url)
    chat = _chat_entry(health, chat_model_id)
    embed = _embedder_entry(health)
    other_loaded = _other_loaded_entries(health, chat)
    sysinfo = system_info or {}
    version = health.get("version")
    default_backend = default_llamacpp_backend(sysinfo)
    from gaia.llm.backend_support import llamacpp_backend_untested
    from gaia.llm.lemonade_client import (
        DEFAULT_EMBEDDING_MODEL,
        manages_embedder_backend,
    )

    embedder_on_cpu = manages_embedder_backend(
        DEFAULT_EMBEDDING_MODEL
    ) and embedder_avoids_rocm(default_backend, preferred_backend)
    return {
        "reachable": True,
        "error": None,
        "base_url": redact_url_userinfo(base_url),
        "port": parsed.port,
        "owner": owner,
        "version": version if isinstance(version, str) and version else None,
        "chat_model": (
            describe_loaded_model(
                chat, sysinfo, is_cloud=bool(is_cloud_model(chat.get("model_name")))
            )
            if chat
            else None
        ),
        "embedding_model": describe_loaded_model(embed, sysinfo) if embed else None,
        "loaded_models": [
            describe_loaded_model(
                entry,
                sysinfo,
                is_cloud=bool(is_cloud_model(entry.get("model_name"))),
            )
            for entry in other_loaded
        ],
        "embedding_note": EMBEDDER_ON_CPU_WITH_ROCM if embedder_on_cpu else None,
        "default_backend": default_backend,
        "available_backends": available_llamacpp_backends(
            sysinfo, experimental=experimental
        ),
        "preferred_backend": preferred_backend,
        "preferred_backend_tested": not llamacpp_backend_untested(preferred_backend),
        "experimental_backends": experimental,
    }
