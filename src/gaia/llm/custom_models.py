# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Local models a user adds by pasting a Hugging Face link.

A pasted link is checked before anything is saved or downloaded: a GGUF repo must
be public and hold GGUF weights with a chat template, its architecture must be
one the llama.cpp build Lemonade runs can load, and the chosen quantization
must fit this PC. A model that passes is kept in ``config.json``'s
``custom_models`` list and registered with Lemonade as a ``user.`` model on its
first download, like GAIA's own custom entries in ``MODELS``. The Agent UI, the
TUI and the CLI all read and change the same list, so a model added in one
shows up in the others.

The architecture check reads the architecture table of the exact llama.cpp
release Lemonade reports in ``/system-info``, so it answers for the build that
will load the model, not for llama.cpp in general. The tables of the pinned
Lemonade ship in ``lemonade_model_support``, so checking needs no GitHub.

A FastFlowLM NPU repo (``.q4nx`` weights) is no registration: only models in the
FastFlowLM release Lemonade runs can load, and Lemonade already names each one.
So the link is looked up in that release's model list and the entry saved is
that built-in, pulled by name like any other.
"""

from __future__ import annotations

import copy
import json
import re
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple
from urllib.parse import quote, unquote, urlparse

from gaia.this_pc import proxies_for

#: Config key holding the user's models (a list of entry dicts).
CONFIG_KEY = "custom_models"

HF_HOSTS = ("huggingface.co", "hf.co")
HF_API = "https://huggingface.co/api/models/{repo}?blobs=true"
HF_FILE = "https://huggingface.co/{repo}/resolve/main/{path}"
#: Most of a GGUF file read for its header; the token lists alone take several MB.
GGUF_HEADER_CAP = 64 * 1024 * 1024
#: Where each llama.cpp release's architecture names live.
LLAMA_ARCH_SOURCE = (
    "https://raw.githubusercontent.com/ggml-org/llama.cpp/{tag}/src/llama-arch.cpp"
)
#: What each FastFlowLM release can run, with the repo each tag comes from.
FLM_MODEL_LIST = (
    "https://raw.githubusercontent.com/ROCm/FastFlowLM/{tag}/src/model_list.json"
)
HTTP_TIMEOUT = 20
#: Window an added model loads with (or its own, if smaller). Its KV cache per
#: token is unknown, so it is not grown with memory like GAIA's own models.
ADDED_MODEL_CTX = 32768

#: Quantizations tried first when the link names none: the usual quality/size
#: sweet spot, then progressively larger ones. Anything else is picked by size.
PREFERRED_QUANTS = (
    "Q4_K_M",
    "UD-Q4_K_XL",
    "Q4_K_XL",
    "Q4_K_S",
    "IQ4_XS",
    "Q4_0",
    "MXFP4",
    "Q5_K_M",
    "UD-Q5_K_XL",
    "Q6_K",
    "UD-Q6_K_XL",
    "Q8_0",
)

#: Hugging Face repo names are ASCII; fullmatch so a trailing newline is no repo.
_REPO_RE = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+", re.ASCII)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
#: First path segments on huggingface.co that are not a model owner.
_NOT_OWNERS = {
    "blog",
    "collections",
    "datasets",
    "docs",
    "enterprise",
    "join",
    "learn",
    "login",
    "organizations",
    "papers",
    "posts",
    "pricing",
    "settings",
    "spaces",
    "tasks",
}
_SHARD_RE = re.compile(r"-(\d{5})-of-(\d{5})$", re.IGNORECASE)
_QUANT_RE = re.compile(
    r"(?:^|[-_.])((?:UD-)?(?:I?Q\d+(?:_[A-Z0-9]+)*|BF16|F16|F32|MXFP4(?:_MOE)?|"
    r"TQ\d_\d))$",
    re.IGNORECASE,
)
_ARCH_ENTRY_RE = re.compile(r"\{\s*LLM_ARCH_\w+\s*,\s*\"([^\"]+)\"\s*\}")
#: A llama.cpp release tag; it names a cache file and a URL path, so nothing else.
_TAG_RE = re.compile(r"b\d{1,6}")
#: A FastFlowLM release tag; a cache file and URL path too.
_FLM_TAG_RE = re.compile(r"v\d{1,4}\.\d{1,4}\.\d{1,4}", re.ASCII)
#: A Lemonade model id made from a FastFlowLM tag.
_FLM_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*-FLM", re.ASCII)
#: FastFlowLM labels of a build that cannot hold a conversation.
_FLM_NOT_CHAT = frozenset(
    {
        "embeddings",
        "realtime-transcription",
        "single-turn",
        "transcription",
        "translation",
    }
)


class CustomModelError(ValueError):
    """A link cannot be added, removed or checked, with what to do about it."""


# ── Links ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class HFLink:
    """A Hugging Face repo, and the file or quantization the link names, if any."""

    repo: str
    variant: Optional[str] = None


def parse_link(text: str) -> HFLink:
    """Read a pasted Hugging Face link, ``owner/repo`` or ``owner/repo:QUANT``.

    Any page of a model repo names that repo — its card, ``/tree/``,
    ``/discussions``, ``/commits``, with query strings and fragments — and so do
    ``hf.co`` short links. ``/blob/`` and ``/resolve/`` links to a ``.gguf`` file
    also pick that file.
    """
    raw = (text or "").strip()
    if not raw:
        raise CustomModelError("Paste a Hugging Face link to a model.")
    # The link is saved and shown in the TUI, so a control character is refused.
    if _CONTROL_RE.search(raw) or _CONTROL_RE.search(unquote(raw)):
        raise CustomModelError(
            "That link contains control characters. Copy the model's page link "
            "from https://huggingface.co again and paste it."
        )
    if "://" not in raw and not raw.lower().startswith(HF_HOSTS):
        repo, _, variant = raw.partition(":")
        if _REPO_RE.fullmatch(repo) and repo.split("/")[1] not in (".", ".."):
            return HFLink(repo, variant or None)
        raise CustomModelError(
            f"'{raw}' is not a Hugging Face link. Paste one like "
            "https://huggingface.co/unsloth/Qwen3-4B-GGUF, or owner/repo."
        )
    url = urlparse(raw if "://" in raw else f"https://{raw}")
    if url.scheme.lower() not in ("http", "https"):
        raise CustomModelError(
            f"Only https:// Hugging Face links can be added, not {url.scheme}://. "
            "Paste the model's page link, such as "
            "https://huggingface.co/unsloth/Qwen3-4B-GGUF."
        )
    host = (url.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host not in HF_HOSTS:
        raise CustomModelError(
            f"Only Hugging Face links can be added, and this one points at "
            f"{host or 'nothing'}. Find the model on https://huggingface.co and "
            "paste its page link."
        )
    parts = [unquote(p) for p in url.path.split("/") if p]
    if parts and parts[0] in ("models", "api"):
        parts = parts[1:] if parts[0] == "models" else parts[2:]
    if len(parts) < 2 or parts[0].lower() in _NOT_OWNERS:
        raise CustomModelError(
            f"{raw} is not a model page. Paste the link of a model repository, "
            "such as https://huggingface.co/unsloth/Qwen3-4B-GGUF."
        )
    repo = f"{parts[0]}/{parts[1]}"
    if not _REPO_RE.fullmatch(repo) or parts[1] in (".", ".."):
        raise CustomModelError(f"'{repo}' is not a Hugging Face repository name.")
    variant = None
    # /blob/<rev>/<path> and /resolve/<rev>/<path> name one file.
    if len(parts) >= 5 and parts[2] in ("blob", "resolve"):
        path = "/".join(parts[4:])
        if path.lower().endswith(".gguf"):
            variant = path
    return HFLink(repo, variant)


# ── GGUF files in a repo ───────────────────────────────────────────────────


@dataclass(frozen=True)
class Variant:
    """One downloadable quantization: a single file, or the shards of one."""

    quant: str
    files: Tuple[str, ...]
    size_bytes: int
    #: The repo folder holding these shards and no other weights, else empty.
    folder: str = ""

    @property
    def size_gb(self) -> float:
        return self.size_bytes / 1e9

    @property
    def checkpoint_variant(self) -> str:
        """What follows ``repo:`` in a Lemonade checkpoint for this variant.

        A single file is named exactly. Shards are named by their folder's path
        from the repo root, or by their quantization at the root or in a folder
        with other weights, since Lemonade downloads every GGUF in a folder.
        """
        return self.files[0] if len(self.files) == 1 else self.folder or self.quant


def quant_of(path: str) -> str:
    """``UD-Q4_K_XL`` for ``flint-UD-Q4_K_XL.gguf``; the file stem when unrecognised."""
    stem = path.rsplit("/", 1)[-1]
    stem = stem[: -len(".gguf")] if stem.lower().endswith(".gguf") else stem
    stem = _SHARD_RE.sub("", stem)
    match = _QUANT_RE.search(stem)
    return match.group(1).upper() if match else stem


def _is_projector(path: str) -> bool:
    return "mmproj" in path.rsplit("/", 1)[-1].lower()


def _own_folder(shards: List[str], weights: List[str]) -> str:
    """The folder *shards* sit in, or empty at the root or beside other *weights*."""
    folder = shards[0].rpartition("/")[0]
    # Lemonade matches folder names case-insensitively, subfolders included.
    prefix = f"{folder}/".lower()
    inside = [p for p in weights if p.lower().startswith(prefix)]
    return folder if folder and len(inside) == len(shards) else ""


def gguf_variants(siblings: List[Dict[str, Any]]) -> Tuple[List[Variant], List[Dict]]:
    """The repo's weight variants, and its vision projector files."""
    groups: Dict[str, List[Tuple[str, int]]] = {}
    projectors = []
    weights = []
    for s in siblings:
        path = str(s.get("rfilename") or "")
        if not path.lower().endswith(".gguf"):
            continue
        size = int(s.get("size") or 0)
        if _is_projector(path):
            projectors.append({"file": path, "size": size})
            continue
        weights.append(path)
        if "imatrix" in path.lower():
            continue
        stem = path[: -len(".gguf")]
        key = _SHARD_RE.sub("", stem)
        groups.setdefault(key, []).append((path, size))
    variants = [
        Variant(
            quant=quant_of(key + ".gguf"),
            files=tuple(sorted(p for p, _ in files)),
            size_bytes=sum(n for _, n in files),
            folder=_own_folder([p for p, _ in files], weights),
        )
        for key, files in groups.items()
    ]
    variants.sort(key=lambda v: v.size_bytes)
    return variants, projectors


def _pick_projector(projectors: List[Dict]) -> Optional[Dict]:
    for want in ("f16", "bf16", "f32"):
        for p in projectors:
            if want in p["file"].lower().rsplit("/", 1)[-1]:
                return p
    return projectors[0] if projectors else None


def _find_variant(variants: List[Variant], wanted: str) -> Variant:
    w = wanted.strip().lower()
    for v in variants:
        if w in (v.quant.lower(), *(f.lower() for f in v.files)):
            return v
    names = ", ".join(v.quant for v in variants)
    raise CustomModelError(f"This repo has no '{wanted}' GGUF. Choose one of: {names}.")


def _default_variant(
    variants: List[Variant], fits: Callable[[Variant], bool]
) -> Variant:
    by_quant = {v.quant.upper(): v for v in variants}
    for q in PREFERRED_QUANTS:
        v = by_quant.get(q)
        if v is not None and fits(v):
            return v
    fitting = [v for v in variants if fits(v)]
    # The largest that fits is the best quality this PC can hold.
    return fitting[-1] if fitting else variants[0]


# ── GGUF headers ───────────────────────────────────────────────────────────

_GGUF_STRING, _GGUF_ARRAY = 8, 9
#: struct format of each fixed-size GGUF metadata value type.
_GGUF_SCALARS = {
    0: "<B",
    1: "<b",
    2: "<H",
    3: "<h",
    4: "<I",
    5: "<i",
    6: "<f",
    7: "<?",
    10: "<Q",
    11: "<q",
    12: "<d",
}


class _GgufReader:
    """Reads GGUF values from a download, pulling only the bytes it needs."""

    def __init__(self, chunks: Iterator[bytes]):
        self._chunks = chunks
        self._buf = bytearray()
        self._pos = 0

    def take(self, n: int) -> bytes:
        end = self._pos + n
        if end > GGUF_HEADER_CAP:
            raise ValueError(f"its header is over {GGUF_HEADER_CAP >> 20} MB")
        while len(self._buf) < end:
            chunk = next(self._chunks, None)
            if chunk is None:
                raise ValueError("the download ended inside its header")
            self._buf += chunk
        out = bytes(self._buf[self._pos : end])
        self._pos = end
        return out

    def scalar(self, fmt: str) -> Any:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        return self.take(self.scalar("<Q")).decode("utf-8", errors="replace")

    def value(self, kind: int) -> Any:
        """The next value; an array is skipped and reads as None."""
        if kind == _GGUF_STRING:
            return self.string()
        if kind == _GGUF_ARRAY:
            item, count = self.scalar("<I"), self.scalar("<Q")
            if item == _GGUF_STRING:
                for _ in range(count):
                    self.take(self.scalar("<Q"))
            else:
                self.take(struct.calcsize(self._format(item)) * count)
            return None
        return self.scalar(self._format(kind))

    @staticmethod
    def _format(kind: int) -> str:
        if kind not in _GGUF_SCALARS:
            raise ValueError(f"its header has an unknown value type {kind}")
        return _GGUF_SCALARS[kind]


def _context_length(value: Any) -> Optional[int]:
    """*value* when it is a usable context length, else None."""
    usable = isinstance(value, int) and not isinstance(value, bool) and value > 0
    return value if usable else None


def parse_gguf_header(chunks: Iterator[bytes]) -> Dict[str, Any]:
    """``architecture``, ``chat_template`` and ``context_length`` of a GGUF file.

    A value the header doesn't have, or a context length that isn't a positive
    integer, is None. Raises ``ValueError`` when the header can't be read to its
    end, so a missing value is never a truncated read.
    """
    reader = _GgufReader(chunks)
    if reader.take(4) != b"GGUF":
        raise ValueError("it is not a GGUF file")
    version = reader.scalar("<I")
    if version not in (2, 3):
        raise ValueError(f"GAIA can't read GGUF version {version}")
    reader.take(8)  # tensor count
    architecture = template = None
    windows: Dict[str, Optional[int]] = {}
    for _ in range(reader.scalar("<Q")):
        key = reader.string()
        value = reader.value(reader.scalar("<I"))
        if key == "general.architecture":
            architecture = value
        elif key == "tokenizer.chat_template":
            template = value
        elif key == f"{architecture}.context_length":
            windows[key] = _context_length(value)
        elif architecture is None and key.endswith(".context_length"):
            # Held until the architecture is known; capped against a crafted file.
            if len(windows) < 8:
                windows[key] = _context_length(value)
        if template and f"{architecture}.context_length" in windows:
            break
    return {
        "architecture": architecture,
        "chat_template": template,
        "context_length": windows.get(f"{architecture}.context_length"),
    }


def _fetch_gguf_header(repo: str, path: str) -> Dict[str, Any]:
    """:func:`parse_gguf_header` of one file in a repo, without downloading it all."""
    import requests

    try:
        with _http_get(
            HF_FILE.format(repo=repo, path=quote(path)),
            headers={
                "Range": f"bytes=0-{GGUF_HEADER_CAP - 1}",
                "Accept-Encoding": "identity",
            },
            stream=True,
        ) as resp:
            if resp.status_code not in (200, 206):
                raise CustomModelError(
                    f"Hugging Face answered HTTP {resp.status_code} for {path} in "
                    f"{repo}, so GAIA can't check the model. Try again later."
                )
            return parse_gguf_header(resp.iter_content(chunk_size=256 * 1024))
    except requests.RequestException as e:
        raise CustomModelError(
            f"Could not read {path} from Hugging Face ({e}), so GAIA can't check "
            "the model. Check your internet connection and try again."
        ) from e
    except ValueError as e:
        if isinstance(e, CustomModelError):
            raise
        raise CustomModelError(
            f"GAIA could not read the header of {path} in {repo}: {e}. Try again, "
            "or pick another file or repo of this model."
        ) from e


# ── llama.cpp architecture support ─────────────────────────────────────────


def llamacpp_release(
    system_info: Dict[str, Any], preferred_backend: Optional[str]
) -> str:
    """The llama.cpp release tag (``b10825``) Lemonade loads GGUF models with."""
    recipe = ((system_info or {}).get("recipes") or {}).get("llamacpp") or {}
    backends = recipe.get("backends") or {}
    name = preferred_backend or recipe.get("default_backend")
    entry = backends.get(name) if name else None
    version = (entry or {}).get("version")
    if not version:
        raise CustomModelError(
            "Lemonade did not say which llama.cpp release it runs, so GAIA cannot "
            "check that it loads this model. Update Lemonade with `gaia init`, "
            "then try again."
        )
    if not _TAG_RE.fullmatch(str(version)):
        raise CustomModelError(
            f"Lemonade reports llama.cpp version {version!r}, which is not a "
            "llama.cpp release tag (like b11393), so GAIA cannot look up which "
            "architectures it loads. Report this at https://github.com/amd/gaia/issues."
        )
    return str(version)


def _http_get(
    url: str, headers: Optional[Dict[str, str]] = None, *, stream: bool = False
):
    import requests

    return requests.get(
        url,
        headers=headers or {},
        timeout=HTTP_TIMEOUT,
        proxies=proxies_for(url),
        stream=stream,
    )


def _arch_cache_path(tag: str) -> Path:
    from gaia.config import gaia_home

    return gaia_home() / "cache" / "llamacpp-arch" / f"{tag}.json"


def parse_architectures(source: str) -> set:
    """The architecture names in llama.cpp's ``llama-arch.cpp``."""
    return {n for n in _ARCH_ENTRY_RE.findall(source) if n != "(unknown)"}


def supported_architectures(tag: str) -> frozenset:
    """Architecture names llama.cpp release *tag* can load.

    GAIA ships the list for the Lemonade it pins. Another release's list is read
    from llama.cpp's source on GitHub, once.
    """
    import requests

    from gaia.llm.lemonade_model_support import LLAMACPP_ARCHITECTURES

    if tag in LLAMACPP_ARCHITECTURES:
        return frozenset(LLAMACPP_ARCHITECTURES[tag])
    cache = _arch_cache_path(tag)
    if cache.is_file():
        try:
            return frozenset(json.loads(cache.read_text(encoding="utf-8")))
        except (OSError, ValueError) as e:
            raise CustomModelError(
                f"The saved architecture list for llama.cpp {tag} at {cache} is "
                f"unreadable ({e}). Delete that file and try again."
            ) from e
    url = LLAMA_ARCH_SOURCE.format(tag=tag)
    try:
        resp = _http_get(url)
    except requests.RequestException as e:
        raise CustomModelError(
            f"Could not fetch llama.cpp {tag}'s architecture list from GitHub "
            f"({e}), so GAIA cannot check this model will load. Check your "
            "internet connection and try again."
        ) from e
    if resp.status_code != 200:
        raise CustomModelError(
            f"GitHub answered HTTP {resp.status_code} for llama.cpp {tag}'s "
            f"architecture list ({url}), so GAIA cannot check this model will "
            "load. Try again later."
        )
    names = parse_architectures(resp.text)
    if not names:
        raise CustomModelError(
            f"llama.cpp {tag}'s source at {url} lists no architectures; its "
            "layout may have changed. Report this at "
            "https://github.com/amd/gaia/issues."
        )
    from gaia.utils.file_lock import write_text_atomic

    cache.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(cache, json.dumps(sorted(names)))
    return frozenset(names)


# ── FastFlowLM NPU builds ──────────────────────────────────────────────────


def has_npu_weights(siblings: List[Dict[str, Any]]) -> bool:
    """Whether a repo holds FastFlowLM's ``.q4nx`` NPU weights."""
    return any(
        str(s.get("rfilename") or "").lower().endswith(".q4nx") for s in siblings
    )


def flm_release(system_info: Dict[str, Any]) -> str:
    """The FastFlowLM release tag (``v1.0.7``) Lemonade runs NPU models with."""
    recipe = ((system_info or {}).get("recipes") or {}).get("flm") or {}
    backend = (recipe.get("backends") or {}).get("npu") or {}
    version = str(backend.get("version") or "")
    if not version:
        raise CustomModelError(
            "Lemonade did not say which FastFlowLM release it runs, so GAIA cannot "
            "check that it loads this model. Update GAIA, then try again."
        )
    tag = version if version.startswith("v") else f"v{version}"
    if not _FLM_TAG_RE.fullmatch(tag):
        raise CustomModelError(
            f"Lemonade reports FastFlowLM version {version!r}, which is not a "
            "release tag (like v1.0.7), so GAIA cannot look up which models it "
            "runs. Report this at https://github.com/amd/gaia/issues."
        )
    return tag


def _flm_builds(doc: Any) -> List[Dict[str, Any]]:
    """One record per tag in a FastFlowLM ``model_list.json``."""
    families = doc.get("models") if isinstance(doc, dict) else None
    out: List[Dict[str, Any]] = []
    for family, sizes in (families if isinstance(families, dict) else {}).items():
        for size, model in (sizes if isinstance(sizes, dict) else {}).items():
            if not isinstance(model, dict):
                continue
            model_id = f"{family}-{size}-FLM"
            try:
                repo = parse_link(str(model.get("url") or "")).repo
            except CustomModelError:
                continue
            if not _FLM_ID_RE.fullmatch(model_id):
                continue
            label = model.get("label")
            labels = [str(x) for x in label] if isinstance(label, list) else []
            out.append(
                {
                    "tag": f"{family}:{size}",
                    "model_id": model_id,
                    "repo": repo,
                    "name": _CONTROL_RE.sub("", str(model.get("name") or size)),
                    "labels": labels,
                    "size_gb": model.get("footprint"),
                    "context_length": model.get("default_context_length"),
                    "vision": bool(model.get("vlm")),
                    "reasoning": "reasoning" in labels,
                }
            )
    return out


def _flm_cache_path(tag: str) -> Path:
    from gaia.config import gaia_home

    return gaia_home() / "cache" / "flm-models" / f"{tag}.json"


def flm_builds(tag: str) -> List[Dict[str, Any]]:
    """The models FastFlowLM release *tag* runs: shipped for the pinned Lemonade,
    else read from GitHub once."""
    import requests

    from gaia.llm.lemonade_model_support import FLM_BUILDS

    if tag in FLM_BUILDS:
        return copy.deepcopy(FLM_BUILDS[tag])
    cache = _flm_cache_path(tag)
    if cache.is_file():
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise CustomModelError(
                f"The saved model list for FastFlowLM {tag} at {cache} is unreadable "
                f"({e}). Delete that file and try again."
            ) from e
    url = FLM_MODEL_LIST.format(tag=tag)
    try:
        resp = _http_get(url)
    except requests.RequestException as e:
        raise CustomModelError(
            f"Could not fetch FastFlowLM {tag}'s model list from GitHub ({e}), so "
            "GAIA cannot check this model will load. Check your internet "
            "connection and try again."
        ) from e
    if resp.status_code != 200:
        raise CustomModelError(
            f"GitHub answered HTTP {resp.status_code} for FastFlowLM {tag}'s model "
            f"list ({url}), so GAIA cannot check this model will load. Try again "
            "later."
        )
    try:
        builds = _flm_builds(resp.json())
    except ValueError as e:
        raise CustomModelError(
            f"FastFlowLM {tag}'s model list at {url} is not JSON ({e}). Report "
            "this at https://github.com/amd/gaia/issues."
        ) from e
    if not builds:
        raise CustomModelError(
            f"FastFlowLM {tag}'s model list at {url} names no models; its layout "
            "may have changed. Report this at https://github.com/amd/gaia/issues."
        )
    from gaia.utils.file_lock import write_text_atomic

    cache.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(cache, json.dumps(builds))
    return builds


# ── Checking a link ────────────────────────────────────────────────────────


def _fetch_repo(repo: str) -> Dict[str, Any]:
    """The repo as anyone sees it: no token, so a private repo reads as absent."""
    import requests

    try:
        resp = _http_get(HF_API.format(repo=repo))
    except requests.RequestException as e:
        raise CustomModelError(
            f"Could not reach Hugging Face ({e}). Check your internet connection "
            "and try again."
        ) from e
    if resp.status_code in (401, 404):
        raise CustomModelError(
            f"Hugging Face has no public model '{repo}'. Check the link; private "
            "models can't be added."
        )
    if resp.status_code != 200:
        raise CustomModelError(
            f"Hugging Face answered HTTP {resp.status_code} for {repo}. Try "
            "again later."
        )
    try:
        info = resp.json()
    except ValueError as e:
        raise CustomModelError(
            f"Hugging Face answered {repo} with something that is not JSON ({e}). "
            "Try again later."
        ) from e
    if not isinstance(info, dict):
        raise CustomModelError(
            f"Hugging Face answered {repo} with a {type(info).__name__}, not a "
            "model description. Check the link."
        )
    return info


def _repo_base(repo: str) -> str:
    """``flint`` for ``unsloth/flint-GGUF``."""
    return re.sub(r"[-_.]gguf$", "", repo.split("/", 1)[1], flags=re.IGNORECASE)


def _model_name(repo: str, quant: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{_repo_base(repo)}-{quant}-GGUF")
    return f"user.{name}"


def _check(checks: List[Dict], cid: str, label: str, ok: bool, detail: str) -> bool:
    checks.append({"id": cid, "label": label, "ok": ok, "detail": detail})
    return ok


def inspect_link(
    text: str,
    *,
    system_info: Dict[str, Any],
    preferred_backend: Optional[str] = None,
    variant: Optional[str] = None,
    catalog: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Check a pasted link and describe the model it would add.

    *catalog* is Lemonade's ``/models?show_all=true`` list, so a name Lemonade
    already uses for another model is refused. *variant* is a quantization or
    one of its file names. Returns a JSON-ready report whose ``ok`` says
    whether it can be added and whose ``checks`` say what was verified;
    ``error`` is the first failure. Nothing is saved or downloaded.
    """
    from gaia.llm.model_fit import (
        ModelFitError,
        capacity_from_system_info,
        check_fit,
        low_disk_text,
    )

    checks: List[Dict[str, Any]] = []
    report: Dict[str, Any] = {
        "ok": False,
        "url": text,
        "checks": checks,
        "warnings": [],
        "variants": [],
        "error": None,
    }

    def fail(cid: str, label: str, detail: str) -> Dict[str, Any]:
        _check(checks, cid, label, False, detail)
        report["error"] = detail
        return report

    try:
        link = parse_link(text)
    except CustomModelError as e:
        return fail("link", "Hugging Face link", str(e))
    report["repo"] = link.repo
    _check(checks, "link", "Hugging Face link", True, link.repo)

    try:
        info = _fetch_repo(link.repo)
    except CustomModelError as e:
        return fail("repo", "Public repository", str(e))
    if info.get("gated"):
        return fail(
            "repo",
            "Public repository",
            f"{link.repo} is gated: Hugging Face asks you to accept its terms "
            "before downloading, which GAIA can't do for you. Pick an ungated "
            "copy of the model.",
        )
    if info.get("disabled"):
        return fail(
            "repo", "Public repository", f"Hugging Face has disabled {link.repo}."
        )
    _check(checks, "repo", "Public repository", True, link.repo)

    siblings = info.get("siblings") or []
    variants, projectors = gguf_variants(siblings)
    if not variants and has_npu_weights(siblings):
        return _inspect_npu_repo(link, report, fail, system_info, variant, catalog)
    if not variants:
        return fail(
            "gguf",
            "GGUF weights",
            f"{link.repo} has no GGUF files or FastFlowLM NPU weights, the formats "
            "GAIA runs. Look for a repo whose name ends in -GGUF or -NPU2.",
        )
    try:
        chosen_hint = _find_variant(variants, link.variant) if link.variant else None
        if variant:
            chosen_hint = _find_variant(variants, variant)
    except CustomModelError as e:
        return fail("gguf", "GGUF weights", str(e))
    _check(
        checks,
        "gguf",
        "GGUF weights",
        True,
        f"{len(variants)} quantization{'s' if len(variants) != 1 else ''}",
    )

    projector = _pick_projector(projectors)
    extra = projector["size"] if projector else 0
    try:
        capacity = capacity_from_system_info(system_info)
    except ModelFitError as e:
        return fail("fit", "Fits this PC", str(e))

    def verdict(v: Variant):
        return check_fit((v.size_bytes + extra) / 1e9, capacity)

    chosen = chosen_hint or _default_variant(variants, lambda v: verdict(v).fits)

    gguf = dict(info.get("gguf") or {})
    gguf["context_length"] = _context_length(gguf.get("context_length"))
    # Hugging Face leaves these out for some repos, such as ones with subfolders.
    fields = ("chat_template", "architecture", "context_length")
    missing = [k for k in fields if not gguf.get(k)]
    if missing:
        try:
            header = _fetch_gguf_header(link.repo, chosen.files[0])
            gguf.update({k: header[k] for k in missing})
        except CustomModelError as e:
            # A model runs without a known context length; the report warns below.
            if missing != ["context_length"]:
                return fail("chat", "Chat model", str(e))
    template = str(gguf.get("chat_template") or "")
    if not template:
        return fail(
            "chat",
            "Chat model",
            f"{link.repo} has no chat template, so it is a base model that can't "
            "hold a conversation. Pick the instruct or chat version.",
        )
    _check(checks, "chat", "Chat model", True, "has a chat template")

    architecture = str(gguf.get("architecture") or "")
    try:
        if not architecture:
            raise CustomModelError(
                f"{chosen.files[0]} in {link.repo} doesn't name its architecture, "
                "so GAIA can't check that llama.cpp loads it. Pick another GGUF "
                "repo of this model."
            )
        tag = llamacpp_release(system_info, preferred_backend)
        report["llamacpp_version"] = tag
        if architecture not in supported_architectures(tag):
            raise CustomModelError(
                f"This model's architecture, '{architecture}', is not supported by "
                f"llama.cpp {tag}, the build your Lemonade runs. It needs a newer "
                "llama.cpp: update Lemonade (`gaia init` installs the newest one "
                "GAIA supports), then add the model again."
            )
    except CustomModelError as e:
        report["architecture"] = architecture or None
        return fail("architecture", "Supported architecture", str(e))
    report["architecture"] = architecture
    _check(
        checks,
        "architecture",
        "Supported architecture",
        True,
        f"{architecture} runs on llama.cpp {tag}",
    )

    report["variants"] = [
        {
            "quant": v.quant,
            "file": v.files[0],
            "size_gb": round((v.size_bytes + extra) / 1e9, 1),
            "fits": verdict(v).fits,
            "reason": verdict(v).reason or None,
        }
        for v in variants
    ]
    size_gb = round((chosen.size_bytes + extra) / 1e9, 1)
    tool_calling = "tools" in template
    report.update(
        {
            "model_id": _model_name(link.repo, chosen.quant),
            "display_name": f"{_repo_base(link.repo)} {chosen.quant}",
            "quant": chosen.quant,
            "file": chosen.files[0],
            "checkpoint": f"{link.repo}:{chosen.checkpoint_variant}",
            "recipe": "llamacpp",
            "mmproj": projector["file"] if projector else None,
            "vision": projector is not None,
            "reasoning": any(
                k in template
                for k in ("<think>", "reasoning_content", "enable_thinking")
            ),
            "tool_calling": tool_calling,
            "size_gb": size_gb,
            "context_length": gguf["context_length"],
        }
    )
    fit = verdict(chosen)
    if not fit.fits:
        return fail(
            "fit",
            "Fits this PC",
            f"{chosen.quant} ({size_gb} GB) {fit.reason}. Pick a smaller "
            "quantization.",
        )
    _check(checks, "fit", "Fits this PC", True, f"{chosen.quant}, {size_gb} GB")
    low_disk = low_disk_text(size_gb, capacity.disk_free_gb)
    if low_disk:
        report["warnings"].append(low_disk)

    if not gguf["context_length"]:
        report["warnings"].append(
            "GAIA couldn't find its context length, so it loads with a "
            f"{ADDED_MODEL_CTX:,}-token window. If the model was made for less, long "
            "chats may fail or give poor answers."
        )
    if not tool_calling:
        report["warnings"].append(
            "Its chat template has no tool support, so GAIA can chat with it but "
            "can't use tools (files, web, documents) through it."
        )

    listed = _already_listed(report, catalog)
    if listed:
        return fail("new", "Not already listed", listed)
    report["ok"] = True
    return report


def _already_listed(
    report: Dict[str, Any],
    catalog: Optional[List[Dict[str, Any]]],
    *,
    shipped: bool = True,
) -> Optional[str]:
    """Why the model in *report* can't be added beside what is listed, if so.

    *shipped* False skips ``MODELS``, which holds models the lists don't offer too.
    """
    from gaia.llm.lemonade_client import (
        DEFAULT_MODEL_LADDER,
        MODELS,
        OPTIONAL_CHAT_MODELS,
        _model_ids_match,
    )

    for req in MODELS.values() if shipped else ():
        if _model_ids_match(req.model_id, report["model_id"]) or (
            req.checkpoint and req.checkpoint.lower() == report["checkpoint"].lower()
        ):
            return f"GAIA already offers this model as {req.display_name}."
    added = find_custom_model(report["model_id"])
    if added is not None:
        same = added["checkpoint"].lower() == report["checkpoint"].lower()
        return (
            f"You already added {report['display_name']}."
            if same
            else f"You already added a model named {report['model_id']} from "
            f"{added['source_url']}. Remove it first to add this one."
        )
    for m in catalog or []:
        listed = str(m.get("id") or "")
        theirs = str(m.get("checkpoint") or "")
        if _model_ids_match(listed, report["model_id"]) and (
            theirs.lower() != report["checkpoint"].lower()
        ):
            return (
                f"Lemonade already has another model named {listed}, so this "
                "one can't be added under the same name."
            )
        repo, _, variant = theirs.lower().partition(":")
        same_model = theirs.lower() == report["checkpoint"].lower() or (
            bool(report.get("quant"))
            and repo == report["repo"].lower()
            and variant == report["quant"].lower()
        )
        # Only refuse entries the user can actually pick (downloaded or offered
        # in GAIA's model lists); MODELS also holds legacy entries that stay
        # hidden until downloaded, and show_all includes Lemonade built-ins.
        offered = any(
            _model_ids_match(listed, o)
            for o in (*DEFAULT_MODEL_LADDER, *OPTIONAL_CHAT_MODELS)
        )
        if (
            theirs
            and same_model
            and not _model_ids_match(listed, report["model_id"])
            and (bool(m.get("downloaded")) or offered)
        ):
            return (
                f"Lemonade already offers this model as {listed}, so it "
                "doesn't need to be added."
            )
    return None


def _inspect_npu_repo(
    link: HFLink,
    report: Dict[str, Any],
    fail: Callable[[str, str, str], Dict[str, Any]],
    system_info: Dict[str, Any],
    variant: Optional[str],
    catalog: Optional[List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """:func:`inspect_link` for a FastFlowLM repo, which resolves to a built-in."""
    from gaia.llm.lemonade_client import (
        NPU_OFFERED_MODELS,
        NPU_OPTIONAL_CHAT_MODELS,
        _model_ids_match,
        find_model_requirement,
    )
    from gaia.llm.model_device import recipe_unavailable_reason
    from gaia.llm.model_fit import (
        ModelFitError,
        capacity_from_system_info,
        check_fit,
        kv_cache_gb,
        low_disk_text,
        npu_capacity,
    )

    checks = report["checks"]
    if variant or link.variant:
        return fail(
            "npu",
            "NPU build",
            f"{link.repo} is one NPU build, with no quantizations to choose from. "
            "Paste the link on its own.",
        )
    reason = recipe_unavailable_reason("flm", system_info)
    if reason:
        return fail("npu", "NPU on this PC", f"This model {reason}.")
    try:
        npu = npu_capacity(capacity_from_system_info(system_info))
    except ModelFitError as e:
        return fail("fit", "Fits this PC", str(e))
    if npu is None:
        return fail(
            "npu",
            "NPU on this PC",
            "This model runs on a Ryzen AI NPU, and Lemonade reports none on this PC.",
        )
    _check(checks, "npu", "NPU on this PC", True, "Ryzen AI NPU")

    try:
        tag = flm_release(system_info)
        builds = [b for b in flm_builds(tag) if b["repo"].lower() == link.repo.lower()]
    except CustomModelError as e:
        return fail("flm", "FastFlowLM build", str(e))
    report["flm_version"] = tag
    if not builds:
        return fail(
            "flm",
            "FastFlowLM build",
            f"FastFlowLM {tag}, the build your Lemonade runs, has no model from "
            f"{link.repo}. It may need a newer FastFlowLM, which comes with a newer "
            "GAIA.",
        )
    # One repo can back several tags: a chat build and a single-turn one.
    chats = [b for b in builds if not _FLM_NOT_CHAT & set(b["labels"])]
    if not chats:
        return fail(
            "chat",
            "Chat model",
            f"{link.repo} is not a chat model ({', '.join(builds[0]['labels'])}), so "
            "it can't hold a conversation.",
        )
    build = max(chats, key=lambda b: "tool-calling" in b["labels"])
    _check(checks, "flm", "FastFlowLM build", True, f"{build['tag']} in {tag}")
    _check(checks, "chat", "Chat model", True, "holds a conversation")

    size = build["size_gb"]
    if not isinstance(size, (int, float)) or isinstance(size, bool) or size <= 0:
        return fail(
            "fit",
            "Fits this PC",
            f"FastFlowLM {tag} doesn't say how much memory {build['tag']} needs, so "
            "GAIA can't check it fits. Report this at "
            "https://github.com/amd/gaia/issues.",
        )
    tool_calling = "tool-calling" in build["labels"]
    offered = next(
        (m for m in NPU_OFFERED_MODELS if _model_ids_match(m, build["model_id"])), None
    )
    # GAIA's own figure counts what the model reads from disk as well.
    known = find_model_requirement(offered) if offered else None
    size = (known.size_gb if known else None) or size
    kv = kv_cache_gb(known.kv_bytes_per_token, known.min_ctx_size) if known else 0.0
    report.update(
        {
            "model_id": build["model_id"],
            "display_name": f"{re.sub(r'-NPU2$', '', build['name'])} NPU".replace(
                "-", " "
            ),
            "quant": None,
            "file": None,
            "checkpoint": build["tag"],
            "recipe": "flm",
            "mmproj": None,
            "vision": build["vision"],
            "reasoning": build["reasoning"],
            "tool_calling": tool_calling,
            "size_gb": size,
            "context_length": build["context_length"],
        }
    )
    fit = check_fit(size, npu, kv)
    if not fit.fits:
        return fail("fit", "Fits this PC", f"{size} GB {fit.reason}.")
    _check(checks, "fit", "Fits this PC", True, f"{size} GB, in system RAM")
    low_disk = low_disk_text(size, npu.disk_free_gb)
    if low_disk:
        report["warnings"].append(low_disk)
    if not tool_calling:
        report["warnings"].append(
            "It has no tool support, so GAIA can chat with it but can't use tools "
            "(files, web, documents) through it."
        )
    window = build["context_length"]
    if isinstance(window, int) and window < ADDED_MODEL_CTX:
        report["warnings"].append(
            f"It loads with a {window:,}-token window, which GAIA's instructions and "
            "tools can fill on their own, so its answers may fail or cut off."
        )

    name = (
        find_model_requirement(offered).display_name
        if offered
        else report["display_name"]
    )
    for m in catalog or []:
        if m.get("downloaded") and _model_ids_match(
            str(m.get("id") or ""), build["model_id"]
        ):
            return fail(
                "new",
                "Not already listed",
                f"{name} is already downloaded. Pick it from your model list.",
            )
    if offered in NPU_OPTIONAL_CHAT_MODELS:
        # The list shows it only where this PC and its Lemonade can run it.
        return fail(
            "new",
            "Not already listed",
            f"{name} is one of GAIA's own models, so it is not added from a link. "
            "GAIA hasn't tested it, so your model list shows it only with "
            "Experimental backends on (Settings → Advanced → Model server), when "
            "this PC's NPU memory holds it and its Lemonade lists it; download it "
            "from there.",
        )
    if offered:
        return fail(
            "new",
            "Not already listed",
            f"{name} is already in your model list. Download it from there.",
        )
    listed = _already_listed(report, catalog, shipped=False)
    if listed:
        return fail("new", "Not already listed", listed)
    report["ok"] = True
    return report


# ── The saved list ─────────────────────────────────────────────────────────

_ENTRY_KEYS = {
    "id": str,
    "display_name": str,
    "checkpoint": str,
    "recipe": str,
    "source_url": str,
}

_cache: Dict[str, Any] = {"key": None, "entries": []}


def validate_entries(value: Any, where: Path) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or not all(
        isinstance(e, dict)
        and all(isinstance(e.get(k), t) and e.get(k) for k, t in _ENTRY_KEYS.items())
        and (str(e["id"]).startswith("user.") or _FLM_ID_RE.fullmatch(e["id"]))
        for e in value
    ):
        from gaia.config import GaiaConfigError

        raise GaiaConfigError(
            f"GAIA config at {where}: '{CONFIG_KEY}' must be a list of added "
            "models, each with id (starting 'user.', or ending '-FLM'), "
            "display_name, checkpoint, recipe and source_url. Fix it by hand, or "
            "delete the key to forget "
            "every added model."
        )
    return value


def list_custom_models() -> List[Dict[str, Any]]:
    """The user's added models, as saved; re-read only when the file changes."""
    from gaia.config import GaiaConfig

    path = GaiaConfig.config_path()
    try:
        stat = path.stat()
    except FileNotFoundError:
        return []
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if _cache["key"] != key:
        doc = GaiaConfig._parse_doc(path.read_text(encoding="utf-8"), path)
        entries = validate_entries(doc[CONFIG_KEY], path) if CONFIG_KEY in doc else []
        _cache.update(key=key, entries=entries)
    return [dict(e) for e in _cache["entries"]]


def find_custom_model(model_id: Optional[str]) -> Optional[Dict[str, Any]]:
    from gaia.llm.lemonade_client import _model_ids_match

    if not model_id:
        return None
    for e in list_custom_models():
        if _model_ids_match(e["id"], model_id):
            return e
    return None


def requirement_for(entry: Dict[str, Any]):
    """The :class:`ModelRequirement` an added model loads and downloads with."""
    from gaia.llm.lemonade_client import ModelRequirement, ModelType

    native = entry.get("context_length")
    native = native if isinstance(native, int) and native > 0 else None
    return ModelRequirement(
        model_type=ModelType.LLM,
        model_id=entry["id"],
        display_name=entry["display_name"],
        min_ctx_size=min(ADDED_MODEL_CTX, native) if native else ADDED_MODEL_CTX,
        tool_calling=bool(entry.get("tool_calling", True)),
        checkpoint=entry["checkpoint"],
        recipe=entry["recipe"],
        mmproj=entry.get("mmproj"),
        vision=bool(entry.get("vision")),
        reasoning=bool(entry.get("reasoning")),
        size_gb=entry.get("size_gb"),
        max_ctx_size=native,
    )


def add_custom_model(report: Dict[str, Any]) -> Dict[str, Any]:
    """Save a model :func:`inspect_link` passed. Returns the saved entry."""
    from gaia.config import GaiaConfig

    if not report.get("ok"):
        raise CustomModelError(
            report.get("error") or "The link has not passed its checks yet."
        )
    entry = {
        "id": report["model_id"],
        "display_name": report["display_name"],
        "checkpoint": report["checkpoint"],
        "recipe": report["recipe"],
        "mmproj": report.get("mmproj"),
        "vision": bool(report.get("vision")),
        "reasoning": bool(report.get("reasoning")),
        "tool_calling": bool(report.get("tool_calling")),
        "size_gb": report.get("size_gb"),
        "architecture": report.get("architecture"),
        "context_length": report.get("context_length"),
        "source_url": report["url"],
        "added_at": int(time.time()),
    }

    def _apply(doc: Dict[str, Any]) -> None:
        from gaia.llm.lemonade_client import _model_ids_match

        current = validate_entries(doc.get(CONFIG_KEY, []), GaiaConfig.config_path())
        if any(_model_ids_match(e["id"], entry["id"]) for e in current):
            raise CustomModelError(f"You already added {entry['display_name']}.")
        doc[CONFIG_KEY] = [*current, entry]

    GaiaConfig.edit_doc(_apply)
    return entry


def remove_custom_model(
    model_id: str, delete_from_server: Callable[[Dict[str, Any]], None]
) -> Dict[str, Any]:
    """Forget an added model and delete its download through *delete_from_server*.

    *delete_from_server* gets the saved entry and must delete it from Lemonade
    when Lemonade has it (and do nothing when it never downloaded). A model
    that was the default or the last one picked stops being either.
    """
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_client import _model_ids_match

    entry = find_custom_model(model_id)
    if entry is None:
        raise CustomModelError(
            f"{model_id} is not a model you added, so it can't be removed here."
        )
    delete_from_server(entry)
    cleared: List[str] = []

    def _apply(doc: Dict[str, Any]) -> None:
        current = validate_entries(doc.get(CONFIG_KEY, []), GaiaConfig.config_path())
        kept = [e for e in current if not _model_ids_match(e["id"], entry["id"])]
        if kept:
            doc[CONFIG_KEY] = kept
        else:
            doc.pop(CONFIG_KEY, None)
        for key in ("default_model", "last_model"):
            if _model_ids_match(doc.get(key), entry["id"]):
                doc.pop(key, None)
                cleared.append(key)
        if "last_model" in cleared:
            doc.pop("last_provider", None)

    GaiaConfig.edit_doc(_apply)
    return {
        "removed": entry["id"],
        "display_name": entry["display_name"],
        "cleared": cleared,
    }


def listed_entry(catalog: List[Dict[str, Any]], entry: Dict[str, Any]) -> Optional[str]:
    """The id Lemonade lists *entry* under, matched by name and checkpoint.

    The checkpoint keeps a remove from deleting another model that happens to
    share the name without its ``user.`` prefix. Lemonade lists an FLM built-in
    whether or not it is downloaded, and has nothing to delete until it is.
    """
    from gaia.llm.lemonade_client import _model_ids_match

    for m in catalog:
        listed = str(m.get("id") or "")
        if _model_ids_match(listed, entry["id"]) and (
            str(m.get("checkpoint") or "").lower() == entry["checkpoint"].lower()
        ):
            if entry.get("recipe") == "flm" and not m.get("downloaded"):
                return None
            return listed
    return None
