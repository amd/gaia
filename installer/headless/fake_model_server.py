#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A stand-in Lemonade Server for the installer journeys: no model, no GPU.

It answers the Lemonade and OpenAI-compatible endpoints GAIA's clients call --
health, the model list, load/unload, chat completions (streamed or not) and
embeddings -- with fixed, well-formed replies, so an installed gaia-cli and its
gaia-agent can complete one real turn on a hosted runner. Every model id it is
asked about counts as downloaded and loaded.

What it proves: the installed programs start, find each other, and complete a
turn over the real wire format. What it does not: that a model downloads or
runs. That needs hardware and is the job of the eval and hardware lanes.

    python fake_model_server.py --port-file port.txt --log requests.jsonl
    # then LEMONADE_BASE_URL=http://127.0.0.1:<port>/api/v1

Every request is appended to --log, so a turn that fails shows which endpoint
the client wanted and what it was told. A chat request's line also carries the
start of its first message (``opening``), so a test can tell what asked.

With --api-key it is a server that has a key, as GAIA's own Lemonade does: a
request without ``Authorization: Bearer <key>`` gets 401, and each log line
says whether the key was ``ok``, ``missing`` or ``wrong`` (never the key).
With --admin-key as well it has Lemonade's separate admin key: that key works
for every request, and a /load that sets llama.cpp options without it gets
Lemonade's 403 ``admin_required``.
With --api-key-header NAME as well it plays an API gateway that checks
``NAME: <key>`` instead, and refuses a request that also sends Authorization.

With --script FILE the chat endpoint plays a model that calls tools. The file
is JSON, read on every request so a test can rewrite it between turns: a list
of rules; a rule applies to the conversation whose user message contains its
``when`` text, so give each turn a text of its own.
Set ``error`` to return its text as an HTTP 400. Two rules with ``pair`` set
to true wait for one another before answering, to test overlapping chats.
``requires`` rejects the turn if the agent never supplied the specified
text anywhere in the messages, such as the instructions for a command.

    [{"when": "write the note",
      "tool_calls": [{"name": "write_file", "arguments": {"path": "a.txt"}}],
      "then": "Done."}]

The rule's ``tool_calls`` are the reply to the user's message; once their
results are in the conversation the reply is ``then``, followed by what the
tools returned (without its JSON punctuation) when ``echo_results`` is true, so
a test reads what the model was told. Use ``tool_sequence`` for one call per
model round, advancing after each result. A rule's ``reasoning`` comes before its
answer as ``reasoning_content``. With neither field the rule answers ``then``
immediately (an empty one stops at the length limit, as a model that spent its
limit thinking does). Each reply waits ``delay`` seconds when specified.

With --catalog it plays a Lemonade on a PC that has downloaded nothing, for the
first-run setup journey. Only --model ids start downloaded. /pull streams
Lemonade's progress events, slowly enough for a bar to move, and refuses the
calls the real server refuses, so a request it accepts is one Lemonade would
take. Anything that needs a model it does not have fails, and only a model
labelled vision accepts an image. Environment:

    FAKE_LEMONADE_PULL_SECONDS     how long each pull takes (default 2)
    FAKE_LEMONADE_PULL_FAIL        disk_full | network | lemonade: pulls stop partway
    FAKE_LEMONADE_PULL_FAIL_TIMES  how many pulls fail before they work (default 1)
    FAKE_LEMONADE_LOAD_SECONDS     how long each /load takes (default 0)
    FAKE_LEMONADE_LOAD_FAIL        comma-separated model ids whose /load fails
    FAKE_LEMONADE_GPU              discrete (default) | igpu | igpu+dgpu, what
                                   /system-info reports; with two GPUs a load naming
                                   Vulkan0 fails, as llama-server can on such a PC
    FAKE_LEMONADE_LLAMACPP_BACKEND llama.cpp's default backend (default cpu)
    FAKE_LEMONADE_DISK_FREE_GB     free space in the model store (default 500)
    FAKE_LEMONADE_MAX_LLM          chat models kept loaded; a load past it unloads
                                   the oldest, as Lemonade's one chat slot does
                                   (default: no limit)
    FAKE_LEMONADE_NPU              1: /system-info reports a ready NPU
    FAKE_LEMONADE_FLM_STATE       installed (default) | installable | update_required |
                                   unsupported: what /system-info says of flm:npu. Unless
                                   it is installed, the real server hides FLM models and
                                   400s their pull, and so does this one
    FAKE_LEMONADE_LOAD_ERROR      comma-separated model ids whose /load answers 200 with
                                   {"status": "error", "message": ...}, as the real one can
    FAKE_LEMONADE_TOKENIZE_UNSUPPORTED
                                   comma-separated model ids whose /tokenize answers the
                                   real 400 unsupported_operation; * for every model
    FAKE_LEMONADE_EMPTY_CATALOG   1: /models lists nothing, as a server with no catalog
    FAKE_LEMONADE_LOG_SYSTEM      1: the request log also keeps each chat request's
                                   system prompt, so a test can read what the agent
                                   put there (its saved memories, say)
    FAKE_LEMONADE_PROMPT_CACHE    1: remember prompts as each engine does (see
                                   PromptCache), and report in the log and in
                                   ``usage`` how many words of each chat request
                                   were cached and how many had to be read
    FAKE_LEMONADE_SLOTS           how many llama.cpp slots /health reports, and the
                                   prompt cache keeps (default: with the prompt
                                   cache on, the --parallel the model was loaded
                                   with; else none reported)
    FAKE_LEMONADE_SHARED_WINDOW   1: a llama.cpp model's slots share its window, as
                                   with --kv-unified: each slot answers one request
                                   at a time, and running requests that together
                                   outgrow the window all fail
    FAKE_LEMONADE_LOG_OPTIONS     1: keep the model, load and thinking options from
                                   /load and /chat/completions for contract tests
    FAKE_LEMONADE_PARALLEL        number of independent requests each loaded model
                                   reports it can serve at once in /health

A model whose id ends in -FLM is a FastFlowLM one: recipe flm, on the NPU.

A discrete GPU keeps a run the same on every runner: GAIA reads no free memory
for one, and it would otherwise refuse a load on a small hosted machine.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import socket
import socketserver
import struct
import sys
import tempfile
import threading
import time
import zlib
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

ANSWER = "Hello from the fake model server. The install works."
EMBED_DIM = 768
DEFAULT_CTX = 65536
VISION_ANSWER = "red"
TRANSCRIPT = "This is a test."

#: What a pull stops with, by FAKE_LEMONADE_PULL_FAIL.
PULL_ERRORS = {
    "disk_full": "No space left on device while writing the model file",
    "network": "Connection reset by peer while downloading the model file",
    "lemonade": "The model repository answered 500",
}

_CHAT_LABELS = ["chat", "tool-calling"]
#: --catalog's built-ins, with the ids, sizes and labels the real server lists.
CATALOG: Dict[str, Dict[str, Any]] = {
    "Gemma-4-E4B-it-GGUF": {
        "size": 5.56,
        "labels": ["chat", "tool-calling", "vision", "llamacpp"],
        "checkpoint": "unsloth/gemma-4-E4B-it-GGUF:Q4_K_M",
    },
    "Qwen4-35B-A3B-GGUF": {
        "size": 37.1,
        "labels": ["chat", "vision", "tool-calling"],
        "checkpoint": "unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL",
    },
    "Qwen3.5-4B-GGUF": {
        "size": 3.58,
        "labels": ["chat", "vision", "tool-calling"],
        "checkpoint": "unsloth/Qwen3.5-4B-GGUF:Qwen3.5-4B-UD-Q4_K_XL.gguf",
    },
    "Qwen3.5-2B-GGUF": {
        "size": 2.01,
        "labels": ["chat", "vision", "tool-calling"],
        "checkpoint": "unsloth/Qwen3.5-2B-GGUF:Qwen3.5-2B-UD-Q4_K_XL.gguf",
    },
    "gpt-oss-120b-mxfp-GGUF": {
        "size": 63.4,
        "labels": ["chat", "reasoning", "tool-calling"],
        "checkpoint": "ggml-org/gpt-oss-120b-GGUF:gpt-oss-120b-MXFP4.gguf",
    },
    "Qwen3-VL-4B-Instruct-GGUF": {
        "size": 3.1,
        "labels": ["chat", "vision", "tool-calling"],
        "checkpoint": "Qwen/Qwen3-VL-4B-Instruct-GGUF:Q4_K_M",
    },
    "Qwen3-0.6B-GGUF": {
        "size": 0.38,
        "labels": ["chat", "reasoning"],
        "checkpoint": "unsloth/Qwen3-0.6B-GGUF:Q4_0",
    },
    "Whisper-Large-v3-Turbo": {
        "size": 1.51,
        "labels": ["transcription", "realtime-transcription"],
        "recipe": "whispercpp",
        "checkpoint": "ggerganov/whisper.cpp:ggml-large-v3-turbo.bin",
    },
    "kokoro-v1": {
        "size": None,
        "labels": ["tts"],
        "recipe": "kokoro",
        "checkpoint": "mikkoph/kokoro-onnx",
    },
    # GAIA's one tested model on Lemonade's Loom engine.
    "Qwen4-35B-A3B-Loom": {
        "size": 4.0,
        "labels": ["chat", "vision", "tool-calling"],
        "recipe": "loom",
        "checkpoint": "loom-fun/Qwen-Qwen4-35B-A3B-loom:chat",
    },
    # A Loom model GAIA hasn't tested: offered only with Experimental backends on.
    "Qwen3-8B-Loom": {
        "size": 4.0,
        "labels": ["chat", "vision", "tool-calling"],
        "recipe": "loom",
        "checkpoint": "loom-fun/Qwen-Qwen3-8B-loom:chat",
    },
    "SDXL-Turbo": {
        "size": 6.46,
        "labels": ["image"],
        "recipe": "sd-cpp",
        "checkpoint": "stabilityai/sdxl-turbo:sd_xl_turbo_1.0_fp16.safetensors",
    },
    # An image model on a user's own server, from Lemonade's TheNoise engine.
    "TheNoise-Flux-Schnell": {
        "size": 8.0,
        "labels": ["image"],
        "recipe": "thenoise",
        "checkpoint": "thenoise/flux-schnell",
        "image_defaults": {"width": 1024, "height": 1024, "steps": 4},
    },
}

_lock = threading.Lock()
_loaded: Dict[str, int] = {}  # model id -> ctx_size
_log_path: Optional[Path] = None
_lemonade_version = "0.0.0"
_chat_pair = threading.Barrier(2, timeout=20)
#: What --catalog lists; empty means every model id counts as downloaded.
_catalog: Dict[str, Dict[str, Any]] = {}
_downloaded: Dict[str, bool] = {}
_installed_backends: Dict[str, bool] = {}
_pull_failures_left = 0
#: --api-key: the bearer token every request must carry; empty means none.
_api_key = ""
_api_key_header = ""
_admin_key = ""
_script_path: Optional[Path] = None


def _log(entry: Dict[str, Any]) -> None:
    if _log_path is None:
        return
    with _lock, _log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name) or default)


def _listed_id(model_id: Optional[str]) -> str:
    """The id a model is listed under: a registered ``user.`` model drops the prefix."""
    return (model_id or "").removeprefix("user.")


def _recipe(model_id: str) -> str:
    known = _catalog.get(_listed_id(model_id), {})
    return known.get("recipe") or (
        "flm" if model_id.lower().endswith("-flm") else "llamacpp"
    )


def _model_entry(model_id: str) -> Dict[str, Any]:
    embed = "embed" in model_id.lower()
    known = _catalog.get(_listed_id(model_id), {})
    entry = {
        "id": model_id,
        "object": "model",
        "created": 1700000000,
        "owned_by": "lemonade",
        "checkpoint": known.get("checkpoint", f"fake/{model_id}"),
        "recipe": _recipe(model_id),
        "downloaded": _is_downloaded(model_id),
        "suggested": True,
        "labels": known.get(
            "labels", ["embeddings"] if embed else ["llm", "tool-calling"]
        ),
        "size": known.get("size", 0.1),
    }
    if "image_defaults" in known:
        entry["image_defaults"] = known["image_defaults"]
    if _catalog:
        with _lock:
            ctx = _loaded.get(_listed_id(model_id))
        entry["recipe_options"] = {"ctx_size": ctx} if ctx else {}
    return entry


def _load_fails(model_id: Optional[str]) -> bool:
    """Whether FAKE_LEMONADE_LOAD_FAIL names *model_id*."""
    failing = os.environ.get("FAKE_LEMONADE_LOAD_FAIL") or ""
    names = {m.strip() for m in failing.split(",") if m.strip()}
    return _listed_id(model_id) in names


def _is_downloaded(model_id: Optional[str]) -> bool:
    return not _catalog or bool(_downloaded.get(_listed_id(model_id)))


def _flm_state() -> str:
    """The flm:npu state /system-info reports."""
    return os.environ.get("FAKE_LEMONADE_FLM_STATE") or "installed"


def _flm_hidden() -> bool:
    """The real server lists FLM models only when the state is exactly installed."""
    return _flm_state() != "installed"


def _is_flm(model_id: Optional[str]) -> bool:
    return bool(model_id) and _recipe(model_id) == "flm"


def _named_models(name: str) -> set:
    """The model ids in the comma-separated list *name*, or {"*"} for all."""
    return {m.strip() for m in (os.environ.get(name) or "").split(",") if m.strip()}


def _known_models(show_all: bool = False) -> List[str]:
    with _lock:
        if not _catalog:
            return sorted(_loaded)
        ids = sorted(_catalog) if show_all else sorted(_downloaded)
    if os.environ.get("FAKE_LEMONADE_EMPTY_CATALOG") == "1":
        return []
    if _flm_hidden():
        ids = [m for m in ids if not _is_flm(m)]
    return ids


def _fake_png() -> bytes:
    """A small two-colour PNG: GAIA rejects one flat colour as a failed generation."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    size = 8
    rows = b"".join(
        b"\x00" + b"".join(bytes((x * 30, 0, 200)) for x in range(size))
        for _ in range(size)
    )
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def _has_image(body: Dict[str, Any]) -> bool:
    for message in body.get("messages") or []:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url"
            for part in content
        ):
            return True
    return False


_IGPU = {
    "available": True,
    "family": "gfx1151",
    "integrated": True,
    "name": "Fake Radeon 8060S Graphics",
    "vram_gb": 8.0,
}
_DGPU = {
    "available": True,
    "family": "gfx1201",
    "integrated": False,
    "name": "Fake Radeon AI PRO R9700",
    "vram_gb": 32.0,
}


def _gpu_devices() -> Dict[str, Any]:
    if os.environ.get("FAKE_LEMONADE_GPU") == "igpu+dgpu":
        return {"amd_gpu": [_IGPU, _DGPU]}
    if os.environ.get("FAKE_LEMONADE_GPU") == "igpu":
        return {
            "amd_gpu": [
                {
                    "available": True,
                    "family": "gfx1151",
                    "integrated": True,
                    "name": "Fake Radeon Graphics",
                    "vram_gb": 8.0,
                }
            ]
        }
    return {
        "nvidia_gpu": [{"available": True, "name": "Fake GeForce", "vram_gb": 16.0}]
    }


def _system_info() -> Dict[str, Any]:
    def backend(recipe: str, name: str) -> Dict[str, Any]:
        installed = _installed_backends.get(f"{recipe}:{name}", not _catalog)
        return {
            "devices": ["cpu"],
            "format": "native",
            "state": "installed" if installed else "installable",
            "tier": "core",
        }

    def recipe(name: str, default: str) -> Dict[str, Any]:
        return {
            "default_backend": default,
            "backends": {default: backend(name, default)},
        }

    free = int(_env_float("FAKE_LEMONADE_DISK_FREE_GB", 500) * 1e9)
    npu = os.environ.get("FAKE_LEMONADE_NPU") == "1"
    return {
        "OS Version": "fake",
        "Processor": "fake CPU",
        "Physical Memory": "64.0 GB",
        "devices": {
            "cpu": {"name": "fake CPU", "available": True},
            **_gpu_devices(),
            **({"amd_npu": {"name": "fake NPU", "available": True}} if npu else {}),
        },
        "model_storage": {
            "path": str(Path(tempfile.gettempdir()) / "fake-lemonade-store"),
            "free_bytes": free,
            "total_bytes": free * 2,
            "used_bytes": free,
        },
        "recipes": {
            "llamacpp": recipe(
                "llamacpp", os.environ.get("FAKE_LEMONADE_LLAMACPP_BACKEND") or "cpu"
            ),
            "whispercpp": recipe("whispercpp", "cpu"),
            "kokoro": recipe("kokoro", "cpu"),
            "sd-cpp": recipe("sd-cpp", "cpu"),
            "loom": recipe("loom", "cpu"),
            **(
                {
                    "flm": {
                        "default_backend": "npu",
                        "backends": {
                            "npu": {
                                "devices": ["amd_npu"],
                                "state": _flm_state(),
                                "tier": "core",
                            }
                        },
                    }
                }
                if npu
                else {}
            ),
        },
    }


def _pull_problem(body: Dict[str, Any], model: Optional[str]) -> Optional[str]:
    """Why Lemonade would refuse this /pull, or None."""
    if not model:
        return "/pull needs a model_name"
    if model.startswith("user."):
        if not (body.get("checkpoint") and body.get("recipe")):
            return f"registering {model} needs both checkpoint and recipe"
        return None
    if body.get("checkpoint") or body.get("recipe"):
        return f"{model} is built in: a new registration needs the user. prefix"
    if model not in _catalog:
        return f"{model} is not in the model catalog"
    return None


def _pull_failure() -> Optional[str]:
    """The message this pull stops with, while FAKE_LEMONADE_PULL_FAIL has any left."""
    global _pull_failures_left
    kind = os.environ.get("FAKE_LEMONADE_PULL_FAIL")
    if not kind:
        return None
    with _lock:
        if _pull_failures_left <= 0:
            return None
        _pull_failures_left -= 1
    return PULL_ERRORS[kind]


def _multipart_fields(raw: bytes) -> Dict[str, Any]:
    """A multipart body's field names, with the text of its ``model`` field."""
    fields: Dict[str, Any] = {
        name.decode("ascii"): True for name in re.findall(rb'name="([^"]+)"', raw)
    }
    model = re.search(rb'name="model"\r\n\r\n([^\r]+)\r\n', raw)
    if model:
        fields["model"] = model.group(1).decode("utf-8")
    return fields


def _is_chat_model(model_id: str) -> bool:
    return "embed" not in model_id.lower() and _recipe(model_id) in ("llamacpp", "flm")


def _remember(model_id: Optional[str], ctx: Optional[int] = None) -> None:
    if not model_id:
        return
    cap = int(os.environ.get("FAKE_LEMONADE_MAX_LLM") or 0)
    with _lock:
        if model_id not in _loaded and cap and _is_chat_model(model_id):
            chat = [m for m in _loaded if _is_chat_model(m)]
            for oldest in chat[: max(0, len(chat) - cap + 1)]:
                del _loaded[oldest]
        _loaded[model_id] = int(ctx or _loaded.get(model_id) or DEFAULT_CTX)


def _embedding(text: str) -> List[float]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    raw = [
        ((digest[i % len(digest)] + i) % 251) / 251.0 - 0.5 for i in range(EMBED_DIM)
    ]
    norm = math.sqrt(sum(v * v for v in raw)) or 1.0
    return [v / norm for v in raw]


_NEEDS_A_DOWNLOADED_MODEL = frozenset(
    {
        "/load",
        "/chat/completions",
        "/completions",
        "/embeddings",
        "/audio/transcriptions",
        "/audio/speech",
        "/images/generations",
        "/images/edits",
        "/images/upscale",
        "/3d/generations",
    }
)


def _catalog_id(model: Optional[str]) -> Optional[str]:
    """*model* as /health should name it: as listed once --catalog knows it."""
    return _listed_id(model) if _catalog and model else model


def _finish_pull(model: str, body: Dict[str, Any]) -> None:
    listed = _listed_id(model)
    with _lock:
        _downloaded[listed] = True
        if listed not in _catalog:
            _catalog[listed] = {
                "size": 0.311 if body.get("embedding") else 11.3,
                "labels": (
                    ["custom", "embeddings"]
                    if body.get("embedding")
                    else ["custom", *_CHAT_LABELS]
                ),
                "recipe": body.get("recipe"),
                "checkpoint": body.get("checkpoint"),
            }


def _text(content: Any) -> str:
    """A message's text, whether it is a string or a list of parts."""
    if isinstance(content, list):
        return " ".join(
            str(part.get("text", "")) for part in content if isinstance(part, dict)
        )
    return "" if content is None else str(content)


def _opening(body: Dict[str, Any]) -> str:
    """The first 80 characters of a chat request's first message."""
    first = (body.get("messages") or [None])[0]
    return _text(first.get("content") if isinstance(first, dict) else None)[:80]


def _system(body: Dict[str, Any]) -> str:
    """Every system message of a chat request, joined."""
    return "\n".join(
        _text(m.get("content"))
        for m in body.get("messages") or []
        if isinstance(m, dict) and m.get("role") == "system"
    )


def _request_options(body: dict[str, Any]) -> dict[str, Any]:
    """Keep absent, false and null distinct without logging prompts or tool results."""
    keys = (
        "model",
        "model_name",
        "llamacpp_args",
        "llamacpp_backend",
        "ctx_size",
        "reasoning_effort",
        "enable_thinking",
    )
    options = {key: body[key] for key in keys if key in body}
    kwargs = body.get("chat_template_kwargs")
    if isinstance(kwargs, dict) and "enable_thinking" in kwargs:
        options["chat_template_kwargs"] = {"enable_thinking": kwargs["enable_thinking"]}
    return options


def _scripted(body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The --script reply to this chat request: ``content`` or ``tool_calls``."""
    if _script_path is None or not _script_path.is_file():
        return None
    rules = json.loads(_script_path.read_text(encoding="utf-8"))
    messages = [m for m in body.get("messages") or [] if isinstance(m, dict)]
    rule, asked = None, 0
    for i, message in enumerate(messages):
        if message.get("role") != "user":
            continue
        text = _text(message.get("content"))
        rule = next((r for r in rules if r.get("when") and r["when"] in text), None)
        if rule is not None:
            # The first message that says it: an agent may quote the request
            # back in a later user-role note about a failed tool.
            asked = i
            break
    if rule is None:
        return None
    if rule.get("error"):
        return {"error": rule["error"]}
    if rule.get("requires") and not any(
        rule["requires"] in _text(m.get("content")) for m in messages
    ):
        return {"error": "The message is missing required instructions"}
    if rule.get("pair"):
        try:
            _chat_pair.wait()
        except threading.BrokenBarrierError:
            return {"error": "Two chats did not reach the model server together"}
    results = [
        _text(m.get("content"))
        for m in messages[asked + 1 :]
        if m.get("role") == "tool"
    ]
    delay = float(rule.get("delay") or 0)
    # One call per model round lets the next request see an older result.
    sequence = rule.get("tool_sequence", [])
    if len(results) < len(sequence):
        return {"tool_calls": [sequence[len(results)]], "delay": delay}
    if rule.get("tool_calls") and not results:
        return {
            "tool_calls": rule["tool_calls"],
            "delay": delay,
            "reasoning": rule.get("reasoning", ""),
        }
    answer = rule.get("then", ANSWER)
    if rule.get("echo_results"):
        # Plain words: an agent reads braces in an answer as a tool call.
        answer = " ".join([answer, *(re.sub(r'[{}\[\]"\\]', " ", r) for r in results)])
    return {
        "content": answer,
        "delay": delay,
        "reasoning": rule.get("reasoning", ""),
    }


def _tool_calls(calls: List[Dict[str, Any]], streamed: bool) -> List[Dict[str, Any]]:
    return [
        {
            **({"index": i} if streamed else {}),
            "id": f"call_fake_{i}",
            "type": "function",
            "function": {
                "name": call["name"],
                "arguments": json.dumps(call.get("arguments") or {}),
            },
        }
        for i, call in enumerate(calls)
    ]


def _words(messages: List[Dict[str, Any]], tools: Any, keep: bool) -> List[str]:
    """The prompt a chat template makes of *messages*, a word standing for a token.

    A template drops the reasoning of replies before the last user message,
    unless *keep* (Qwen4 on Loom keeps it).
    """
    last_user = max(
        (i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1
    )
    text = [json.dumps(tools or [], sort_keys=True)]
    for i, message in enumerate(messages):
        said = [f"<{message.get('role')}>"]
        if keep or i > last_user:
            said.append(_text(message.get("reasoning_content")))
        said.append(_text(message.get("content")))
        for call in message.get("tool_calls") or []:
            said.append(json.dumps(call.get("function"), sort_keys=True))
        text.append(" ".join(said))
    return " ".join(text).split()


class PromptCache:
    """What a model server remembers of the prompts it read, by engine.

    - llama.cpp: one prompt per slot; the next request there reuses the words
      both start with. A request that names no slot takes the one that shares
      most with it, else the one idle longest.
    - FastFlowLM: up to 8 saved prompts (the system prompt, the chat before the
      last question, the whole prompt); a request resumes only from one it
      starts with *all* of.
    - Loom: 4 rows, each what it read and wrote, reasoning included; likewise
      all or nothing.
    """

    #: --slot-prompt-similarity, as GAIA loads a chat model.
    SIMILAR = 0.5

    def __init__(self, recipe: str, slots: int) -> None:
        self.recipe = recipe
        self.room = {"loom": 4, "flm": 8}.get(recipe, max(1, slots))
        self.kept: List[List[str]] = [[] for _ in range(self.room)]
        #: Slot numbers, idle longest first.
        self.order = list(range(self.room))

    def read(self, body: Dict[str, Any], reply: Dict[str, Any]) -> Tuple[int, int]:
        """Read *body*'s prompt and write *reply*: (words cached, words in it)."""
        messages = [m for m in body.get("messages") or [] if isinstance(m, dict)]
        tools, loom = body.get("tools"), self.recipe == "loom"
        prompt = _words(messages, tools, keep=loom)
        written = _words([*messages, reply], tools, keep=loom)
        if self.recipe not in ("loom", "flm"):
            slot = self._slot_for(body.get("id_slot"), prompt)
            cached = self._shared(self.kept[slot], prompt)
            self._keep(slot, written)
            return cached, len(prompt)
        whole = [i for i in self.order if self.kept[i] == prompt[: len(self.kept[i])]]
        slot = max(whole, key=lambda i: len(self.kept[i]), default=self.order[0])
        cached = len(self.kept[slot]) if whole else 0
        if loom:
            self._keep(slot if cached else self.order[0], written)
            return cached, len(prompt)
        last_user = max(
            (i for i, m in enumerate(messages) if m.get("role") == "user"), default=0
        )
        for part in (messages[:1], messages[:last_user], messages):
            saved = _words(part, tools, keep=False)
            if saved not in self.kept:
                self._keep(self.order[0], saved)
        return cached, len(prompt)

    def _slot_for(self, named: Any, prompt: List[str]) -> int:
        if isinstance(named, int) and 0 <= named < self.room:
            return named
        likest = max(self.order, key=lambda i: self._shared(self.kept[i], prompt))
        if self._shared(self.kept[likest], prompt) > self.SIMILAR * len(prompt):
            return likest
        return self.order[0]

    @staticmethod
    def _shared(kept: List[str], prompt: List[str]) -> int:
        same = 0
        for a, b in zip(kept, prompt):
            if a != b:
                break
            same += 1
        return same

    def _keep(self, slot: int, words: List[str]) -> None:
        self.kept[slot] = words
        self.order.remove(slot)
        self.order.append(slot)


_prompt_caches: Dict[str, PromptCache] = {}


class SharedWindow:
    """One window for all of a model's slots, as llama.cpp's --kv-unified has."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._running: Dict[int, int] = {}  # slot -> tokens
        self._failed: set = set()

    @staticmethod
    def tokens(body: Dict[str, Any]) -> int:
        """One token for each digit and for every four other characters."""
        text = json.dumps([body.get("messages"), body.get("tools")])
        digits = sum(c.isdigit() for c in text)
        return digits + (len(text) - digits) // 4

    @contextmanager
    def hold(self, slot: int, tokens: int, window: int) -> Iterator[Callable[[], bool]]:
        """Run in *slot* once it is free; yields whether the window overflowed."""
        with self._changed:
            self._changed.wait_for(lambda: slot not in self._running)
            self._running[slot] = tokens
            if sum(self._running.values()) > window:
                self._failed.update(self._running)
        try:
            yield lambda: slot in self._failed
        finally:
            with self._changed:
                del self._running[slot]
                self._failed.discard(slot)
                self._changed.notify_all()


_shared_window = SharedWindow()


#: The llama.cpp flags each model was last loaded with, prompt cache on.
_loaded_args: Dict[str, str] = {}


def _slot_args(model: str) -> str:
    """The llama.cpp flags /health reports for *model*; "" for none."""
    named = int(os.environ.get("FAKE_LEMONADE_SLOTS") or 0)
    return f"--parallel {named}" if named else _loaded_args.get(_listed_id(model), "")


def _slots(model: str) -> int:
    found = re.search(r"--parallel (\d+)", _slot_args(model))
    return int(found.group(1)) if found else 0


def _loaded_with(model: str, args: str) -> None:
    """A load starts the engine again: new flags, and nothing remembered."""
    if os.environ.get("FAKE_LEMONADE_PROMPT_CACHE") == "1":
        with _lock:
            _loaded_args[_listed_id(model)] = args
            _prompt_caches.pop(_listed_id(model), None)


def _read_prompt(
    model: str, body: Dict[str, Any], reply: Dict[str, Any]
) -> Optional[Tuple[int, int]]:
    """(cached, total) words of *body*'s prompt; None with no prompt cache on."""
    if os.environ.get("FAKE_LEMONADE_PROMPT_CACHE") != "1":
        return None
    with _lock:
        cache = _prompt_caches.setdefault(
            _listed_id(model), PromptCache(_recipe(model), _slots(model))
        )
        return cache.read(body, reply)


class LoopbackServer(ThreadingHTTPServer):
    """HTTPServer without the reverse-DNS lookup in server_bind.

    The stock server_bind calls socket.getfqdn(), which stalls for seconds on
    hosted macOS runners -- long enough that the journey gave up waiting for
    the port file. A loopback test server has no use for its own FQDN.
    """

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = str(host)
        self.server_port = port


class LoopbackServerV6(LoopbackServer):
    address_family = socket.AF_INET6


def _also_on_ipv6(port: int) -> Optional[LoopbackServer]:
    """Answer on ::1 too, as lemond does: Windows tries ``localhost`` there first
    and waits ~2 s per request before falling back to 127.0.0.1."""
    if not socket.has_ipv6:
        return None
    try:
        server = LoopbackServerV6(("::1", port), Handler)
    except OSError as e:
        # No IPv6 loopback on this host, so ``localhost`` never resolves to it.
        print(f"fake Lemonade: not on [::1]:{port} ({e})", flush=True)
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "FakeLemonade/1"
    #: Set per request; ``send_response`` logs the request once, then clears it.
    _unrecorded = False
    _request_body: Optional[Dict[str, Any]] = None
    #: (cached, total) words of the chat request being answered.
    _prompt_words: Optional[Tuple[int, int]] = None
    #: Its tokens and the window, when the model's slots share one.
    _prompt_tokens: Optional[Tuple[int, int]] = None

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - stdlib name
        sys.stderr.write("[fake-lemonade] " + fmt % args + "\n")

    # ── plumbing ──
    def _path(self) -> str:
        path = self.path.split("?", 1)[0]
        # /api/v1/x, /api/v0/x and /v1/x are all the same endpoint here.
        return re.sub(r"^/(api/)?v\d+", "", path) or "/"

    def _query(self, name: str) -> Optional[str]:
        return (parse_qs(urlsplit(self.path).query).get(name) or [None])[0]

    def _body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        if (self.headers.get("Content-Type") or "").startswith("multipart/form-data"):
            return _multipart_fields(raw)
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def _json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _refuse(self, status: int, message: str, body: Dict[str, Any]) -> None:
        self._json(status, {"error": {"message": message}})

    def send_response(self, code: int, message: Optional[str] = None) -> None:
        # Log before any reply byte leaves, so a client that has its answer
        # always finds its request in the log.
        if self._unrecorded:
            self._unrecorded = False
            self._record(self._request_body, code)
        super().send_response(code, message)

    def _record(self, body: Optional[Dict[str, Any]], status: int) -> None:
        _log(
            {
                "t": time.time(),
                "method": self.command,
                "path": self.path,
                "status": status,
                "body_keys": sorted(body) if body else [],
                "model": (body or {}).get("model") or (body or {}).get("model_name"),
                **(
                    {"options": _request_options(body)}
                    if body is not None
                    and self._path() in ("/load", "/chat/completions")
                    and os.environ.get("FAKE_LEMONADE_LOG_OPTIONS") == "1"
                    else {}
                ),
                **(
                    {"opening": _opening(body)} if body and body.get("messages") else {}
                ),
                **(
                    {"system": _system(body)}
                    if body
                    and body.get("messages")
                    and os.environ.get("FAKE_LEMONADE_LOG_SYSTEM") == "1"
                    else {}
                ),
                **({"auth": self._auth()} if _api_key else {}),
                **(
                    {
                        "words_read": self._prompt_words[1] - self._prompt_words[0],
                        "words": self._prompt_words[1],
                        "tools": bool(body and body.get("tools")),
                    }
                    if self._prompt_words
                    else {}
                ),
                **(
                    {"tokens": self._prompt_tokens[0], "window": self._prompt_tokens[1]}
                    if self._prompt_tokens
                    else {}
                ),
                **(
                    {"llamacpp_args": body["llamacpp_args"]}
                    if body and body.get("llamacpp_args")
                    else {}
                ),
            }
        )

    def _auth(self) -> str:
        if _api_key_header:
            # A gateway that checks a named header takes the bare key and no Authorization.
            sent = (self.headers.get(_api_key_header) or "").strip()
            if not sent:
                return "missing"
            if self.headers.get("Authorization"):
                return "wrong"
            return "ok" if sent == _api_key else "wrong"
        sent = (self.headers.get("Authorization") or "").strip()
        if not sent:
            return "missing"
        if _admin_key and sent == f"Bearer {_admin_key}":
            return "admin"
        return "ok" if sent == f"Bearer {_api_key}" else "wrong"

    def _refused_for_key(self) -> bool:
        """Answer 401 when --api-key is set and this request lacks it."""
        if not _api_key or self._auth() in ("ok", "admin"):
            return False
        self._json(401, {"error": {"message": "Invalid or missing API key"}})
        return True

    # ── GET ──
    def do_GET(self) -> None:  # noqa: N802 - stdlib name
        self._request_body, self._unrecorded = None, True
        self._prompt_words = self._prompt_tokens = None
        path = self._path()
        if self._refused_for_key():
            return
        if path == "/health":
            with _lock:
                models = sorted(_loaded)
            parallel = int(os.environ.get("FAKE_LEMONADE_PARALLEL", "0"))
            payload = {
                "status": "ok",
                "version": _lemonade_version,
                "model_loaded": models[0] if models else None,
                "all_models_loaded": [
                    {
                        "model_name": m,
                        "checkpoint": f"fake/{m}",
                        "type": "embedding" if "embed" in m.lower() else "llm",
                        "device": "npu" if _recipe(m) == "flm" else "gpu",
                        "recipe": _recipe(m),
                        "recipe_options": {
                            "ctx_size": _loaded[m],
                            **(
                                {"llamacpp_args": _slot_args(m)}
                                if _slot_args(m) and _recipe(m) == "llamacpp"
                                else {}
                            ),
                        },
                        **(
                            {"parallel": {"requests": parallel, "kv": "per_request"}}
                            if parallel
                            else {}
                        ),
                        "backend_url": "http://127.0.0.1:0",
                    }
                    for m in models
                ],
                "max_models": {"llm": 4, "embedding": 2, "reranking": 1},
            }
            self._json(200, payload)
        elif path == "/models":
            show_all = self._query("show_all") == "true"
            self._json(
                200,
                {
                    "object": "list",
                    "data": [_model_entry(m) for m in _known_models(show_all)],
                },
            )
        elif path.startswith("/models/"):
            model_id = path[len("/models/") :]
            if (
                os.environ.get("FAKE_LEMONADE_EMPTY_CATALOG") == "1"
                or (_flm_hidden() and _is_flm(model_id))
                or (_catalog and _listed_id(model_id) not in _catalog)
            ):
                self._refuse(404, f"no model {model_id}", {})
                return
            if not _catalog:
                _remember(model_id)
            self._json(200, _model_entry(model_id))
        elif path == "/system-info":
            self._json(200, _system_info())
        else:
            self._json(
                404, {"error": {"message": f"fake server has no GET {self.path}"}}
            )

    # ── POST ──
    def do_POST(self) -> None:  # noqa: N802 - stdlib name
        path = self._path()
        body = self._body()
        self._request_body, self._unrecorded = body, True
        self._prompt_words = self._prompt_tokens = None
        if self._refused_for_key():
            return
        model = body.get("model") or body.get("model_name")
        if path in _NEEDS_A_DOWNLOADED_MODEL and not _is_downloaded(model):
            self._refuse(404, f"{model} is not downloaded", body)
            return
        if path == "/pull" and _flm_hidden() and _is_flm(model):
            # The real server refuses a model it does not list.
            self._refuse(
                400,
                f"{model} needs the FLM backend, which is {_flm_state()}, not installed",
                body,
            )
            return
        if path == "/pull" and _catalog:
            problem = _pull_problem(body, model)
            if problem:
                self._refuse(400, problem, body)
                return
            self._pull(body, str(model))
            return
        if path == "/load":
            time.sleep(_env_float("FAKE_LEMONADE_LOAD_SECONDS", 0))
        if (
            path == "/load"
            and _admin_key
            and body.get("llamacpp_args")
            and self._auth() != "admin"
        ):
            self._json(
                403,
                {
                    "error": "The request changes backend arguments or a collection "
                    "manifest source without admin authorization",
                    "code": "admin_required",
                },
            )
            return
        if (
            path == "/load"
            and os.environ.get("FAKE_LEMONADE_GPU") == "igpu+dgpu"
            and "token_embd=Vulkan0" in str(body.get("llamacpp_args") or "")
        ):
            self._refuse(500, f"llama-server failed to start for {model}", body)
            return
        if path in ("/load", "/chat/completions") and _load_fails(model):
            # A chat request loads its model first, as Lemonade's does.
            self._refuse(500, f"llama-server failed to start for {model}", body)
            return
        if path == "/load" and _listed_id(model) in _named_models(
            "FAKE_LEMONADE_LOAD_ERROR"
        ):
            # Lemonade can report a failed load inside an HTTP 200, which the
            # client reads as {"status": "error", "message": ...}.
            self._json(
                200, {"status": "error", "message": f"Failed to load model {model}"}
            )
            return
        if path == "/load":
            _loaded_with(model, str(body.get("llamacpp_args") or ""))
        if path in ("/load", "/pull"):
            _remember(_catalog_id(model), body.get("ctx_size"))
            self._json(200, {"status": "success", "message": f"{path[1:]}ed {model}"})
        elif path in ("/unload", "/delete"):
            with _lock:
                _loaded.pop(_catalog_id(model), None)
                if path == "/delete":
                    _downloaded.pop(_listed_id(model), None)
            self._json(200, {"status": "success"})
        elif path == "/chat/completions":
            if _catalog and _has_image(body):
                if "vision" not in _model_entry(str(model))["labels"]:
                    self._refuse(400, f"{model} does not accept images", body)
                    return
            _remember(_catalog_id(model))
            self._chat(body, model or "fake-model")
        elif path == "/completions":
            _remember(model)
            self._json(
                200,
                {
                    "id": "cmpl-fake",
                    "object": "text_completion",
                    "created": int(time.time()),
                    "model": model,
                    "choices": [{"index": 0, "text": ANSWER, "finish_reason": "stop"}],
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 10,
                        "total_tokens": 11,
                    },
                },
            )
        elif path == "/embeddings":
            _remember(_catalog_id(model))
            inputs = body.get("input")
            items = inputs if isinstance(inputs, list) else [inputs or ""]
            self._json(
                200,
                {
                    "object": "list",
                    "model": model,
                    "data": [
                        {
                            "object": "embedding",
                            "index": i,
                            "embedding": _embedding(str(t)),
                        }
                        for i, t in enumerate(items)
                    ],
                    "usage": {"prompt_tokens": len(items), "total_tokens": len(items)},
                },
            )
        elif path == "/audio/transcriptions":
            if not body.get("file"):
                self._refuse(400, "the transcription request has no audio file", body)
                return
            _remember(_catalog_id(model))
            self._json(
                200,
                {
                    "text": TRANSCRIPT,
                    "language": "en",
                    "duration": 1.0,
                    "segments": [{"start": 0.0, "end": 1.0, "text": TRANSCRIPT}],
                },
            )
        elif path == "/audio/speech":
            _remember(_catalog_id(model))
            self._pcm()
        elif path == "/3d/generations":
            if model != "TRELLIS-3D" or not body.get("image"):
                self._refuse(400, "A TRELLIS model and image are required", body)
                return
            _remember(_catalog_id(model))
            # GLB 2.0 container with a single padded JSON chunk.
            asset = b'{"asset":{"version":"2.0"}} '
            header = struct.pack(
                "<4sIII4s", b"glTF", 2, 20 + len(asset), len(asset), b"JSON"
            )
            self.send_response(200)
            self.send_header("Content-Type", "model/gltf-binary")
            self.send_header("Content-Length", str(len(header) + len(asset)))
            self.end_headers()
            self.wfile.write(header + asset)
        elif path in ("/images/generations", "/images/edits", "/images/upscale"):
            if path != "/images/generations" and not body.get("image"):
                self._refuse(400, "missing source image", body)
                return
            if path == "/images/edits" and not body.get("prompt"):
                self._refuse(400, "missing edit prompt", body)
                return
            _remember(_catalog_id(model))
            image = base64.b64encode(_fake_png()).decode("ascii")
            self._json(
                200, {"created": int(time.time()), "data": [{"b64_json": image}]}
            )
        elif path == "/install":
            _installed_backends[f"{body.get('recipe')}:{body.get('backend')}"] = True
            self._json(200, {"status": "success"})
        elif path == "/tokenize":
            unsupported = _named_models("FAKE_LEMONADE_TOKENIZE_UNSUPPORTED")
            if "*" in unsupported or _listed_id(model) in unsupported:
                # The real server has no tokenizer for an NPU model (#10089).
                self._json(
                    400,
                    {
                        "error": {
                            "message": f"Operation 'tokenize' is not supported for model {model}",
                            "type": "unsupported_operation",
                        }
                    },
                )
                return
            text = str(body.get("content") or "")
            self._json(200, {"tokens": list(range(len(text.split()) or 1))})
        elif path in ("/params", "/uninstall"):
            self._json(200, {"status": "success"})
        else:
            self._json(
                404, {"error": {"message": f"fake server has no POST {self.path}"}}
            )

    def _pcm(self) -> None:
        """A quarter second of a 440 Hz tone, as Lemonade's ``pcm`` format sends it."""
        rate = 24000
        samples = (
            int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(rate // 4)
        )
        body = b"".join(struct.pack("<h", s) for s in samples)
        self.send_response(200)
        self.send_header("Content-Type", f"audio/l16;rate={rate}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse(self, event: str, data: Dict[str, Any]) -> None:
        payload = f"event: {event}\ndata: {json.dumps(data)}\n\n"
        self.wfile.write(payload.encode("utf-8"))
        self.wfile.flush()

    def _pull(self, body: Dict[str, Any], model: str) -> None:
        """Lemonade's /pull: ``progress`` per file, then ``complete`` or ``error``."""
        if not body.get("stream"):
            _finish_pull(model, body)
            self._json(200, {"status": "success", "message": f"pulled {model}"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        size = int(float(_catalog.get(model, {}).get("size") or 0.3) * 1e9)
        files = [(f"{_listed_id(model)}.gguf", size - 1024), ("config.json", 1024)]
        try:
            if self._stream_pull(size, files, _pull_failure()):
                return
            _finish_pull(model, body)
            self._sse(
                "complete",
                {"file_index": len(files), "total_files": len(files), "percent": 100},
            )
        except (BrokenPipeError, ConnectionError):
            # Hanging up is how a client cancels a pull: nothing was downloaded.
            self.log_message("the client hung up on the pull of %s", model)

    def _stream_pull(
        self, size: int, files: List[Tuple[str, int]], failure: Optional[str]
    ) -> bool:
        """Send the progress events; True when *failure* stopped the pull."""
        ticks = 8
        pause = _env_float("FAKE_LEMONADE_PULL_SECONDS", 2) / ticks
        done_before = 0
        for index, (name, file_size) in enumerate(files, start=1):
            steps = ticks if index == 1 else 1
            for step in range(1, steps + 1):
                part = file_size * step // steps
                self._sse(
                    "progress",
                    {
                        "file": name,
                        "file_index": index,
                        "total_files": len(files),
                        "bytes_downloaded": part,
                        "bytes_total": file_size,
                        "total_download_size": size,
                        "percent": (done_before + part) * 100 // size,
                    },
                )
                if failure and step * 2 >= steps:
                    self._sse("error", {"error": failure})
                    return True
                time.sleep(pause)
            done_before += file_size
        return False

    def _chat(self, body: Dict[str, Any], model: str) -> None:
        created = int(time.time())
        usage = {"prompt_tokens": 12, "completion_tokens": 12, "total_tokens": 24}
        answer = VISION_ANSWER if _has_image(body) else ANSWER
        scripted = _scripted(body) or {}
        if "error" in scripted:
            self._refuse(400, scripted["error"], body)
            return
        window = _loaded.get(_catalog_id(model), 0)
        if (
            os.environ.get("FAKE_LEMONADE_SHARED_WINDOW") == "1"
            and _slots(model) > 1
            and window
        ):
            usage["prompt_tokens"] = _shared_window.tokens(body)
            self._prompt_tokens = (usage["prompt_tokens"], window)
            slot = body.get("id_slot")
            slot = slot if isinstance(slot, int) else _slots(model) - 1
            with _shared_window.hold(slot, usage["prompt_tokens"], window) as overflow:
                time.sleep(scripted.get("delay", 0))
                if overflow():
                    self._refuse(500, "Context size has been exceeded.", body)
                    return
        else:
            time.sleep(scripted.get("delay", 0))
        answer = scripted.get("content", answer)
        reasoning = scripted.get("reasoning", "")
        thought = {"reasoning_content": reasoning} if reasoning else {}
        finish = "stop" if answer else "length"
        calls = scripted.get("tool_calls")
        self._prompt_words = _read_prompt(
            model,
            body,
            {
                "role": "assistant",
                "content": None if calls else answer,
                "tool_calls": _tool_calls(calls or [], False),
                **thought,
            },
        )
        if self._prompt_words:
            cached, total = self._prompt_words
            if os.environ.get("FAKE_LEMONADE_SHARED_WINDOW") != "1":
                usage["prompt_tokens"] = total
            usage.update(
                total_tokens=usage["prompt_tokens"] + usage["completion_tokens"],
                prompt_tokens_details={"cached_tokens": cached},
            )
        if calls:
            self._call_tools(body, model, calls, created, usage, thought)
            return
        if not body.get("stream"):
            self._json(
                200,
                {
                    "id": "chatcmpl-fake",
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": finish,
                            "message": {
                                "role": "assistant",
                                "content": answer,
                                **thought,
                            },
                        }
                    ],
                    "usage": usage,
                },
            )
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        base = {
            "id": "chatcmpl-fake",
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
        }
        chunks = [
            {
                **base,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": ""},
                        "finish_reason": None,
                    }
                ],
            },
            *(
                [
                    {
                        **base,
                        "choices": [
                            {"index": 0, "delta": thought, "finish_reason": None}
                        ],
                    }
                ]
                if thought
                else []
            ),
            *[
                {
                    **base,
                    "choices": [
                        {"index": 0, "delta": {"content": w}, "finish_reason": None}
                    ],
                }
                for w in re.findall(r"\S+\s*", answer)
            ],
            {
                **base,
                "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                "usage": usage,
            },
        ]
        for chunk in chunks:
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True

    def _call_tools(
        self,
        body: Dict[str, Any],
        model: str,
        calls: List[Dict[str, Any]],
        created: int,
        usage: Dict[str, int],
        thought: Dict[str, str],
    ) -> None:
        """Reply with tool calls instead of text, in OpenAI's wire format."""
        streamed = bool(body.get("stream"))
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": _tool_calls(calls, streamed),
            **thought,
        }
        if not streamed:
            self._json(
                200,
                {
                    "id": "chatcmpl-fake",
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [
                        {"index": 0, "finish_reason": "tool_calls", "message": message}
                    ],
                    "usage": usage,
                },
            )
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        base = {
            "id": "chatcmpl-fake",
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
        }
        for choice in (
            {"index": 0, "delta": message, "finish_reason": None},
            {"index": 0, "delta": {}, "finish_reason": "tool_calls"},
        ):
            chunk = {**base, "choices": [choice]}
            if choice["finish_reason"]:
                chunk["usage"] = usage
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def main(argv: Optional[List[str]] = None) -> int:
    global _log_path, _lemonade_version, _pull_failures_left, _api_key, _script_path
    global _api_key_header, _admin_key
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=0, help="0 picks a free port")
    ap.add_argument("--port-file", help="write the bound port here once listening")
    # A venv's python.exe on Windows runs the server as its child: the caller's pid isn't it.
    ap.add_argument("--pid-file", help="write this process's pid here once listening")
    ap.add_argument("--log", help="append one JSON line per request here")
    ap.add_argument(
        "--lemonade-version",
        default="",
        help="version /health reports; default: LEMONADE_VERSION from src/gaia/version.py",
    )
    ap.add_argument(
        "--model", action="append", default=[], help="model ids to list from the start"
    )
    ap.add_argument(
        "--catalog",
        action="store_true",
        help="play a PC with nothing downloaded: only --model ids start downloaded",
    )
    ap.add_argument(
        "--api-key", default="", help="refuse requests without this bearer token"
    )
    ap.add_argument(
        "--admin-key",
        default="",
        help="Lemonade's admin key: only it may send llama.cpp options to /load",
    )
    ap.add_argument(
        "--api-key-header",
        default="",
        help="check --api-key in this header (e.g. api-key) instead of a bearer token",
    )
    ap.add_argument(
        "--script", help="JSON rules for chat replies that call tools; see above"
    )
    args = ap.parse_args(argv)
    _api_key = args.api_key
    _api_key_header = args.api_key_header
    _admin_key = args.admin_key
    _script_path = Path(args.script) if args.script else None
    fail = os.environ.get("FAKE_LEMONADE_PULL_FAIL")
    if fail and fail not in PULL_ERRORS:
        print(
            f"error: FAKE_LEMONADE_PULL_FAIL={fail!r} is not one of "
            f"{sorted(PULL_ERRORS)}",
            file=sys.stderr,
        )
        return 1

    _log_path = Path(args.log) if args.log else None
    version = args.lemonade_version
    if not version:
        version_py = Path(__file__).resolve().parents[2] / "src" / "gaia" / "version.py"
        m = re.search(
            r'LEMONADE_VERSION = "([^"]+)"', version_py.read_text(encoding="utf-8")
        )
        if not m:
            print(
                f"error: no LEMONADE_VERSION in {version_py}; pass --lemonade-version",
                file=sys.stderr,
            )
            return 1
        version = m.group(1)
    _lemonade_version = version
    if args.catalog:
        _catalog.update(CATALOG)
        for name, labels in (
            ("Flux-2-Klein-4B", ["image"]),
            ("RealESRGAN-x4plus", ["image", "upscaling"]),
        ):
            if name in args.model:
                _catalog[name] = {
                    "size": None,
                    "labels": labels,
                    "recipe": "sd-cpp",
                    "checkpoint": "test/" + name,
                }
        if "TRELLIS-3D" in args.model:
            _catalog["TRELLIS-3D"] = {
                "size": None,
                "labels": ["3d"],
                "recipe": "trellis",
                "checkpoint": "test/trellis",
            }
        for m_id in args.model:
            _finish_pull(m_id, {"embedding": "embed" in m_id.lower()})
    else:
        for m_id in args.model:
            _remember(m_id)
    _pull_failures_left = int(os.environ.get("FAKE_LEMONADE_PULL_FAIL_TIMES") or 1)

    server = LoopbackServer((args.host, args.port), Handler)
    port = server.server_address[1]
    if args.host == "127.0.0.1":
        _also_on_ipv6(port)
    if args.port_file:
        Path(args.port_file).write_text(str(port), encoding="utf-8")
    if args.pid_file:
        Path(args.pid_file).write_text(str(os.getpid()), encoding="utf-8")
    print(
        f"fake Lemonade {version} listening on http://{args.host}:{port}/api/v1",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
