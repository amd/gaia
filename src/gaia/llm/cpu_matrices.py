# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which of a model's matrices to keep off an AMD GPU under Vulkan on Windows.

llama.cpp multiplies a prompt piece of a few tokens by a 16-bit matrix (``f16``
or ``bf16``) with a shader built for that exact number of tokens. AMD's Windows
driver can crash compiling one of them, taking the model server with it. Kept on
the CPU, the shader is never asked for; bigger pieces are still multiplied on
the GPU. The names come from the model file's own tensor list, so a model GAIA
has never heard of is covered too. gaiacpp's copy is ``cpp/src/cpu_matrices.cpp``.
"""

from __future__ import annotations

import math
import os
import re
import struct
from pathlib import Path
from typing import BinaryIO, Dict, Iterable, List

from gaia.llm.custom_models import quant_of
from gaia.logger import get_logger

log = get_logger(__name__)

#: Above this the matrices are the model, not a few helpers, and stay on the GPU.
MAX_CPU_MATRIX_BYTES = 256 * 1024 * 1024

_F16, _BF16 = 1, 30
_STRING, _ARRAY = 8, 9
_VALUE_BYTES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
#: Counts and lengths past these mean the file isn't what it says.
_MAX_ITEMS, _MAX_TEXT = 1 << 20, 1 << 26

_GAIA_CPU_PLACEMENT = re.compile(
    r"\^(?:blk\[\.\]\[0-9\]\+\[\.\])?[A-Za-z0-9_]+(?:\[\.\][A-Za-z0-9_]+)*\[\.\]weight\$=CPU"
)


def _read(f: BinaryIO, kind: str) -> int:
    size = struct.calcsize("<" + kind)
    data = f.read(size)
    if len(data) != size:
        raise ValueError("the file ends inside its header")
    return struct.unpack("<" + kind, data)[0]


def _count(f: BinaryIO, limit: int) -> int:
    n = _read(f, "Q")
    if n > limit:
        raise ValueError(f"a count of {n} in its header")
    return n


def _text(f: BinaryIO) -> str:
    return f.read(_count(f, _MAX_TEXT)).decode("utf-8", "replace")


def _skip_value(f: BinaryIO, kind: int) -> None:
    if kind == _STRING:
        f.seek(_count(f, _MAX_TEXT), os.SEEK_CUR)
    elif kind == _ARRAY:
        item, n = _read(f, "I"), _count(f, _MAX_TEXT)
        if item in _VALUE_BYTES:
            f.seek(_VALUE_BYTES[item] * n, os.SEEK_CUR)
        elif item == _STRING:
            for _ in range(n):
                _skip_value(f, item)
        else:
            raise ValueError(f"an array of type {item} in its header")
    elif kind in _VALUE_BYTES:
        f.seek(_VALUE_BYTES[kind], os.SEEK_CUR)
    else:
        raise ValueError(f"a value of type {kind} in its header")


def tensor_sizes(path: Path) -> Dict[str, int]:
    """Every tensor in the GGUF file at *path*: bytes for a 16-bit matrix, else 0.

    Raises:
        OSError, ValueError: The file can't be read, or isn't a GGUF file.
    """
    with open(path, "rb") as f:
        if f.read(4) != b"GGUF":
            raise ValueError("not a GGUF file")
        _read(f, "I")
        tensors, values = _count(f, _MAX_ITEMS), _count(f, _MAX_ITEMS)
        for _ in range(values):
            _text(f)
            _skip_value(f, _read(f, "I"))
        found = {}
        for _ in range(tensors):
            name = _text(f)
            dimensions = _read(f, "I")
            if dimensions > 8:
                raise ValueError("too many dimensions in a tensor")
            if name in found:
                raise ValueError("duplicate tensor in the model file")
            shape = [_read(f, "Q") for _ in range(dimensions)]
            kind = _read(f, "I")
            _read(f, "Q")
            half = kind in (_F16, _BF16) and len([n for n in shape if n > 1]) > 1
            found[name] = 2 * math.prod(shape) if half else 0
        return found


def _hub_folder(models_dir: str) -> Path:
    """Where Lemonade keeps downloads: *models_dir*, or its Hugging Face default."""
    if models_dir and models_dir != "auto":
        return Path(models_dir)
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


_SHARD = re.compile(r"-(\d{5})-of-(\d{5})$", re.ASCII | re.I)


def _weight_set(path: Path) -> List[Path]:
    """A named file or all of its shards, in order, never a partial model."""
    shard = _SHARD.search(path.stem)
    if not shard:
        return [path]
    prefix = path.stem[: shard.start()]
    total = int(shard[2])
    if not 1 <= int(shard[1]) <= total:
        raise ValueError("invalid model shard number")
    files = []
    for i in range(1, total + 1):
        name = f"{prefix}-{i:05}-of-{total:05}{path.suffix}"
        part = path.with_name(name)
        if not part.is_file():
            raise ValueError("incomplete model shards")
        files.append(part)
    return files


def model_files(checkpoint: str, models_dir: str) -> List[Path]:
    """Use one unambiguous model revision and quantization, including its shards."""
    if checkpoint.lower().endswith(".gguf") and Path(checkpoint).is_file():
        return _weight_set(Path(checkpoint))
    repo, _, variant = checkpoint.partition(":")
    cache = _hub_folder(models_dir) / f"models--{repo.replace('/', '--')}"
    snapshots = cache / "snapshots"
    ref = cache / "refs" / "main"
    revision = ref.read_text(encoding="utf-8").strip() if ref.is_file() else None
    wanted = variant.lower()
    selected: List[Path] = []
    for path in snapshots.glob("*/**/*"):
        if path.suffix.lower() != ".gguf" or not path.is_file():
            continue
        relative = path.relative_to(snapshots)
        if revision is not None and relative.parts[0] != revision:
            continue
        inside = Path(*relative.parts[1:]).as_posix().lower()
        if "mmproj" in path.name.lower() or "imatrix" in inside:
            continue
        if wanted and wanted not in (
            inside,
            path.name.lower(),
            quant_of(inside).lower(),
        ):
            continue
        if not selected:
            selected = _weight_set(path)
        elif path not in selected:
            raise ValueError("ambiguous model files in the download cache")
    return selected


def cpu_placements(files: Iterable[Path]) -> List[str]:
    """``--override-tensor`` entries that keep the files' 16-bit matrices on the CPU."""
    sizes: Dict[str, int] = {}
    for path in files:
        tensors = tensor_sizes(path)
        if any(name in sizes for name in tensors):
            raise ValueError("duplicate tensor across model files")
        sizes.update(tensors)
    total = sum(sizes.values())
    if total > MAX_CPU_MATRIX_BYTES:
        log.info(
            "The model's 16-bit matrices take %d MB, so they stay on the GPU.",
            total >> 20,
        )
        return []
    # llama.cpp treats every override as a regular expression. Group layers
    # only if the same tensor in every other layer also belongs on the CPU.
    layer = re.compile(r"^blk\.[0-9]+\.")
    on_gpu = {
        layer.sub("", name)
        for name, size in sizes.items()
        if not size and layer.match(name)
    }
    names = set()
    for name, size in sizes.items():
        if not size or not name.endswith(".weight"):
            continue
        if not re.fullmatch(r"[a-zA-Z0-9_.]+", name):
            raise ValueError("unexpected characters in a matrix name")
        kind = layer.sub("", name)
        if kind != name and kind not in on_gpu:
            pattern = "blk[.][0-9]+[.]" + kind.replace(".", "[.]")
        else:
            pattern = name.replace(".", "[.]")
        names.add(f"^{pattern}$")
    return sorted(f"{name}=CPU" for name in names)


def with_cpu_matrices(args: str, placements: List[str]) -> str:
    """*args* with *placements* added to its tensor override, or as a new one."""
    if not placements:
        return args
    extra = ",".join(placements)
    flags = args.split()
    if "--override-tensor" in flags:
        at = flags.index("--override-tensor") + 1
        flags[at] = f"{flags[at]},{extra}"
        return " ".join(flags)
    return f"{args} --override-tensor {extra}".strip()


def without_cpu_matrices(args: str) -> str:
    """*args* without what :func:`with_cpu_matrices` added."""

    flags = args.split()
    if len(flags) < 2 or flags[-2] != "--override-tensor":
        return " ".join(flags)
    entries = flags[-1].split(",")
    tables = entries[0] == "token_embd=Vulkan0"
    placed = entries[1:] if tables else entries
    # Only undo a list we could have generated, in the same order.
    if (
        not placed
        or placed != sorted(set(placed))
        or not all(_GAIA_CPU_PLACEMENT.fullmatch(p) for p in placed)
    ):
        return " ".join(flags)
    if tables:
        flags[-1] = entries[0]
    else:
        del flags[-2:]
    return " ".join(flags)
