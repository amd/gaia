# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Will a local model fit and run on this machine, and with how large a window?

One rule, read off Lemonade's own ``/system-info``, so GAIA and the TUI agree
with the server that will actually load the model:

* **Memory** is the pool llama.cpp loads into. On an AMD APU (Strix Halo) that
  is the iGPU's dedicated VRAM plus its shared GTT memory — the same sum
  Lemonade's ``select_gpu_memory_pool`` uses. A discrete GPU contributes its
  VRAM; Apple Silicon its Metal working set. With no GPU, system RAM.
* **Disk** is the free space in Lemonade's model store.
* **NPU memory**, for FastFlowLM (``-FLM``) models, is the system RAM the OS
  sees: installed RAM less an APU's GPU carve-out. Only a PC whose Lemonade
  reports an available ``amd_npu`` has any.

A model fits when ``size * MEMORY_OVERHEAD_FACTOR + MEMORY_OVERHEAD_GB`` plus
its KV cache fits the memory pool, and its download fits the disk. The KV cache
grows linearly with the context window, so it is charged at the window the model
loads with (``ModelRequirement.kv_bytes_per_token``). :func:`largest_context`
turns the rule around: given the memory left after the weights, how large a
window the KV cache can take.

``tui/internal/lemonade/recommended_models.json`` carries the same fit constants for
the Go picker; ``tests/unit/test_model_fit.py`` fails if they drift.

Total memory says which models this machine can ever run. Before a load, what
is *free right now* decides too: other apps, and models another Lemonade holds,
take memory the total does not show. :func:`free_memory` reads it from the OS,
:func:`context_for_free_memory` shrinks a window to it (never below
``MIN_CONTEXT_TOKENS``), and :func:`check_free_memory` refuses a load that would
run the machine out of memory.
"""

from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from gaia.llm.display_adapters import iter_display_adapters
from gaia.logger import get_logger

logger = get_logger(__name__)

#: Multiplier on the weights' size for runtime buffers that scale with the model.
MEMORY_OVERHEAD_FACTOR = 1.05
#: Fixed headroom for compute buffers and a small KV cache.
MEMORY_OVERHEAD_GB = 1.0
#: What a Loom model holds beyond the weights, as a share of its download:
#: loom-serve's draft head, memory pool and KV cache. Qwen4-35B-A3B-Loom
#: (38.2 GB) held 48.4 GB through agent tasks on a Strix Halo.
LOOM_RUNTIME_FRACTION = 0.2
#: Share of RAM WDDM lets an integrated GPU use beyond its BIOS carve-out.
WINDOWS_IGPU_SHARED_RAM_FRACTION = 0.5
#: ``MachineCapacity.memory_source`` when no GPU holds the model.
SYSTEM_RAM = "System RAM"
#: ``memory_source`` of :func:`npu_capacity`.
NPU_RAM = "NPU, system RAM"
#: Share of the pool a window above a model's floor must leave free: the
#: desktop and driver, and llama.cpp compute buffers that grow with the window.
CONTEXT_HEADROOM_FRACTION = 0.10
#: Windows above the floor are whole multiples of this many tokens.
CONTEXT_STEP_TOKENS = 8192
#: The smallest window a chat model is shrunk to when free memory is short. The
#: flagship's system prompt and tools alone run ~20K tokens, so a smaller
#: window cannot hold a first turn; below this the load is refused instead.
MIN_CONTEXT_TOKENS = 32768
#: Free memory a shrunk window leaves for GAIA itself (UI, backend, indexes).
FREE_MEMORY_HEADROOM_GB = 1.0
#: Below this much system RAM, the Agent UI loads the chat model when the first
#: message is sent rather than at startup, so setup never races a preload.
EAGER_LOAD_MIN_RAM_GB = 24.0
#: Where a model shares the PC's RAM (an integrated GPU, a Mac, or no GPU at
#: all), GAIA keeps this much of the installed RAM for the OS and other apps and
#: chooses a model that fits in the rest: the larger of the two. A 16 GB laptop
#: running Windows, a browser and GAIA's own app already uses ~8-9 GB.
APP_RESERVE_MIN_GB = 10.0
APP_RESERVE_FRACTION = 0.25
#: Free space a model download should leave on its drive: OS updates, the paging
#: file and GAIA's own chats, logs and indexes all grow after setup.
DISK_RESERVE_GB = 10.0
#: ``memory_source`` values whose pool is the PC's own RAM.
SHARED_RAM_SOURCES = ("AMD iGPU", "Apple GPU", SYSTEM_RAM)


class ModelFitError(RuntimeError):
    """Lemonade's system info could not be read as a machine capacity."""


@dataclass(frozen=True)
class MachineCapacity:
    """What this machine can hold, as Lemonade reports it."""

    memory_gb: float
    #: Where ``memory_gb`` came from, for messages ("AMD iGPU", "System RAM"...).
    memory_source: str
    #: Free space in the model store, or ``None`` when Lemonade did not say.
    disk_free_gb: Optional[float]
    #: System RAM an FLM model loads into, or ``None`` when no NPU is reported.
    npu_memory_gb: Optional[float] = None
    #: The NPU is this Linux PC's, whose own setup decides whether FastFlowLM
    #: runs (:func:`npu_problems`); read only when an NPU model is judged.
    npu_setup_matters: bool = False
    #: Installed RAM, an APU's GPU carve-out included, or ``None`` when
    #: Lemonade did not say.
    installed_ram_gb: Optional[float] = None
    #: RAM kept for the OS and other apps by :func:`with_app_headroom`; 0 when
    #: ``memory_gb`` is the whole pool.
    kept_for_apps_gb: float = 0.0
    #: An AMD APU's BIOS carve-out: RAM reserved for the GPU that no other app
    #: can use; 0 without one.
    carve_out_gb: float = 0.0
    #: Lemonade's name for the GPU whose memory ``memory_gb`` is, or ``None``
    #: when the pool is system RAM or Lemonade named no device.
    gpu_name: Optional[str] = None

    @property
    def on_gpu(self) -> bool:
        """The memory pool is a GPU's, not system RAM on a CPU-only PC."""
        return self.memory_source not in (SYSTEM_RAM, NPU_RAM)

    @property
    def has_npu(self) -> bool:
        """Lemonade reports an available AMD NPU with memory to load into."""
        return bool(self.npu_memory_gb)


def app_reserve_gb(capacity: MachineCapacity) -> float:
    """RAM to keep for the OS and other apps when *capacity*'s model loads.

    0 on a discrete GPU, whose own memory holds the model, and when Lemonade
    did not report the installed RAM.
    """
    ram = capacity.installed_ram_gb
    if capacity.memory_source not in SHARED_RAM_SOURCES or not ram:
        return 0.0
    return max(APP_RESERVE_MIN_GB, APP_RESERVE_FRACTION * ram)


def with_app_headroom(capacity: MachineCapacity) -> MachineCapacity:
    """*capacity* less the RAM :func:`app_reserve_gb` keeps for other apps.

    How GAIA judges a default model and how far a model's window may grow, so
    the PC stays usable while the model is loaded. The user can still choose a
    model that only fits the whole pool.
    """
    kept = app_reserve_gb(capacity)
    if not kept or capacity.kept_for_apps_gb:
        return capacity
    budget = max(0.0, (capacity.installed_ram_gb or 0.0) - kept)
    return replace(
        capacity, memory_gb=min(capacity.memory_gb, budget), kept_for_apps_gb=kept
    )


def npu_capacity(capacity: MachineCapacity) -> Optional[MachineCapacity]:
    """*capacity* as an FLM model sees it, or ``None`` on a PC with no NPU."""
    if not capacity.has_npu:
        return None
    return MachineCapacity(
        memory_gb=capacity.npu_memory_gb,
        memory_source=NPU_RAM,
        disk_free_gb=capacity.disk_free_gb,
        npu_memory_gb=capacity.npu_memory_gb,
        npu_setup_matters=capacity.npu_setup_matters,
    )


def npu_problems(capacity: Optional[MachineCapacity]) -> List[Any]:
    """What stops a model running on this PC's NPU though it is there."""
    from gaia.llm import npu_linux

    if capacity is None or not capacity.has_npu or not capacity.npu_setup_matters:
        return []
    return npu_linux.problems()


def npu_not_ready_reason(capacity: Optional[MachineCapacity]) -> Optional[str]:
    """:func:`npu_problems` as one predicate ("needs ... set up first: ..."), or None."""
    from gaia.llm import npu_linux

    return npu_linux.summary(npu_problems(capacity))


@dataclass(frozen=True)
class FitVerdict:
    fits: bool
    #: Why not, in words a user can act on. Empty when it fits.
    reason: str = ""


def required_memory_gb(size_gb: float, kv_cache_gb: float = 0.0) -> float:
    """Memory a model of ``size_gb`` weights needs to load and run.

    ``kv_cache_gb`` is the model's KV cache at the window it loads with, when it
    is larger than the shared margin allows for.
    """
    return size_gb * MEMORY_OVERHEAD_FACTOR + MEMORY_OVERHEAD_GB + kv_cache_gb


def runtime_extra_gb(recipe: Optional[str], size_gb: float) -> float:
    """Memory an engine holds beyond what :func:`required_memory_gb` charges.

    Loom takes no window from GAIA and sizes its own cache and pool, so its
    download size alone undercounts it.
    """
    return size_gb * LOOM_RUNTIME_FRACTION if recipe == "loom" else 0.0


def kv_cache_gb(kv_bytes_per_token: int, ctx_size: int) -> float:
    """KV cache, in GB, for a window of ``ctx_size`` tokens."""
    return kv_bytes_per_token * ctx_size / 1e9


def largest_context(
    *,
    size_gb: float,
    kv_bytes_per_token: int,
    min_ctx: int,
    max_ctx: int,
    capacity: MachineCapacity,
    reserve_gb: float = 0.0,
) -> int:
    """The largest window in ``[min_ctx, max_ctx]`` this machine can hold.

    The weights and ``reserve_gb`` (models that stay loaded beside this one)
    come off the pool first; the KV cache may grow into what is left, less
    ``CONTEXT_HEADROOM_FRACTION`` of the pool. Never below ``min_ctx``: that is
    the window the model is registered with, which the default-model fit
    check already judged.
    """
    usable = capacity.memory_gb * (1.0 - CONTEXT_HEADROOM_FRACTION)
    room_gb = usable - reserve_gb - required_memory_gb(size_gb)
    if kv_bytes_per_token <= 0 or room_gb <= 0:
        return min_ctx
    tokens = int(room_gb * 1e9 // kv_bytes_per_token)
    tokens -= tokens % CONTEXT_STEP_TOKENS
    return max(min_ctx, min(max_ctx, tokens))


def _num(value: Any) -> float:
    """A plausible finite GiB value, or zero when the report is unusable."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    number = float(value)
    return number if math.isfinite(number) and 0.0 <= number <= 1024.0 else 0.0


def _physical_memory_gb(info: Dict[str, Any]) -> float:
    raw = str(info.get("Physical Memory") or "")
    match = re.search(r"([\d.]+)\s*GB", raw)
    try:
        return float(match.group(1)) if match else 0.0
    except ValueError:
        # Unreadable counts as absent; callers then raise ModelFitError.
        return 0.0


def format_gb(gb: float) -> str:
    """``gb`` for a message; under 1 GB keeps a decimal so 0.5 never reads as 0."""
    return f"{gb:.1f}" if 0 < gb < 1 else f"{gb:.0f}"


def _windows_shared_gb(physical_gb: float, carve_out_gb: float) -> float:
    """System RAM Windows lets an integrated GPU use beyond its carve-out.

    WDDM caps an adapter's shared system memory at half of the RAM Windows
    sees; it is the Windows counterpart of the GTT pool Lemonade adds to the
    carve-out on Linux. Lemonade's ``Physical Memory`` is installed RAM, which
    still counts the carve-out, so the carve-out comes off before halving.
    """
    return max(0.0, physical_gb - carve_out_gb) * WINDOWS_IGPU_SHARED_RAM_FRACTION


#: GPU keys Lemonade has used in ``devices``, with a label and whether an entry
#: under the key is an integrated (unified-memory) GPU by definition.
_GPU_KEYS = (
    ("amd_gpu", "AMD", False),
    ("amd_igpu", "AMD", True),
    ("amd_dgpu", "AMD", False),
    ("nvidia_gpu", "NVIDIA", False),
    ("metal", "Apple", False),
)


def _gpu_entries(devices: Dict[str, Any]) -> List[Tuple[str, bool, Dict[str, Any]]]:
    """Available GPU entries as ``(vendor, integrated, entry)``.

    Lemonade reports some keys as lists and others as one object; an entry with
    no ``available`` flag counts as available, as ``lemonade_manager`` treats it.
    """
    out = []
    for key, vendor, integrated_key in _GPU_KEYS:
        value = devices.get(key)
        for entry in value if isinstance(value, list) else [value]:
            if isinstance(entry, dict) and entry.get("available", True):
                out.append(
                    (vendor, integrated_key or bool(entry.get("integrated")), entry)
                )
    return out


def _load_entries(
    entries: List[Tuple[str, bool, Dict[str, Any]]],
) -> List[Tuple[str, bool, Dict[str, Any]]]:
    """The GPUs llama.cpp loads a model on: the discrete ones, else the integrated.

    llama.cpp's default device selection adds integrated GPUs only when it
    finds no discrete one (``llama_model_load_from_file`` in ``src/llama.cpp``).
    """
    discrete = [e for e in entries if not e[1]]
    return discrete or entries


def _device_name(gpu: Dict[str, Any]) -> Optional[str]:
    name = gpu.get("name")
    return (name.strip() or None) if isinstance(name, str) else None


def gpu_count(devices: Dict[str, Any]) -> int:
    """How many GPUs Lemonade's ``devices`` list as usable."""
    return len(_gpu_entries(devices))


@dataclass(frozen=True)
class GpuDevice:
    """One GPU Lemonade reports, with its own memory."""

    #: Lemonade's name for it, or ``None`` when it gave none.
    name: Optional[str]
    vendor: str
    integrated: bool
    #: GB it can load into (an AMD iGPU's carve-out plus shared RAM), or
    #: ``None`` when Lemonade did not report it.
    memory_gb: Optional[float]


def reported_gpus(info: Dict[str, Any]) -> List[GpuDevice]:
    """Every available GPU in Lemonade's ``/system-info``, in report order.

    Raises :class:`ModelFitError` where :func:`capacity_from_system_info`
    would: an AMD iGPU reported with no ``Physical Memory`` to size it by.
    """
    if not isinstance(info, dict):
        raise ModelFitError("Lemonade /system-info did not return an object")
    physical = _physical_memory_gb(info)
    gpus = []
    for vendor, integrated, gpu in _gpu_entries(info.get("devices") or {}):
        if vendor == "AMD" and integrated:
            split = _igpu_memory(gpu, physical)
            memory = split.carve_out_gb + split.shared_gb if split else None
        else:
            memory = _num(gpu.get("vram_gb")) or None
        gpus.append(GpuDevice(_device_name(gpu), vendor, integrated, memory))
    return gpus


_MEMORY_SIZE_VALUE = "HardwareInformation.qwMemorySize"


def _windows_adapter_memory_gb(name: Any) -> float:
    """The dedicated memory Windows records for the adapter *name*, or 0.

    Lemonade reports no memory for an integrated AMD GPU on Windows; the
    driver's ``HardwareInformation.qwMemorySize`` is that GPU's BIOS carve-out,
    the heap llama.cpp's Vulkan backend loads into.
    """
    if sys.platform != "win32" or not isinstance(name, str) or not name:
        return 0.0
    for values in iter_display_adapters(_MEMORY_SIZE_VALUE):
        if values["DriverDesc"] != name or _MEMORY_SIZE_VALUE not in values:
            continue
        size = values[_MEMORY_SIZE_VALUE]
        return int(size) / 1024**3 if isinstance(size, int) else 0.0
    return 0.0


@dataclass(frozen=True)
class IgpuMemory:
    """An AMD integrated GPU's memory, in GB: the pool is their sum."""

    #: Reserved for the GPU at boot (BIOS UMA / Windows Variable Graphics Memory).
    carve_out_gb: float
    #: System RAM it may also use: GTT on Linux, WDDM shared memory on Windows.
    shared_gb: float
    #: ``"lemonade"`` when Lemonade reported the split, ``"windows"`` from the driver.
    reported_by: str


def _igpu_memory(gpu: Dict[str, Any], physical_gb: float) -> Optional[IgpuMemory]:
    if _num(gpu.get("vram_gb")):
        return IgpuMemory(
            _num(gpu.get("vram_gb")), _num(gpu.get("virtual_mem_gb")), "lemonade"
        )
    carve_out = _windows_adapter_memory_gb(gpu.get("name"))
    if not carve_out:
        return None
    if physical_gb <= 0:
        raise ModelFitError(
            f"Lemonade reports an AMD integrated GPU ({gpu.get('name')}) "
            "but not this PC's 'Physical Memory', and the GPU's BIOS "
            "carve-out alone is not the memory it loads into, so GAIA "
            "cannot tell which models fit. Update Lemonade (`gaia init`) "
            "and retry, or choose the model yourself with "
            "`gaia config set default_model <model>`."
        )
    return IgpuMemory(carve_out, _windows_shared_gb(physical_gb, carve_out), "windows")


def integrated_gpu_memory(info: Dict[str, Any]) -> Optional[IgpuMemory]:
    """The first AMD integrated GPU's memory split, or ``None`` when there is none.

    The same split :func:`capacity_from_system_info` sums into the pool.
    """
    if not isinstance(info, dict):
        raise ModelFitError("Lemonade /system-info did not return an object")
    physical = _physical_memory_gb(info)
    for vendor, integrated, gpu in _gpu_entries(info.get("devices") or {}):
        if vendor == "AMD" and integrated:
            split = _igpu_memory(gpu, physical)
            if split is not None:
                return split
    return None


def physical_memory_gb(info: Dict[str, Any]) -> float:
    """Installed RAM from ``/system-info``, or 0 when Lemonade did not say."""
    return _physical_memory_gb(info) if isinstance(info, dict) else 0.0


def windows_shared_gb(physical_gb: float, carve_out_gb: float) -> float:
    """System RAM Windows lets an integrated GPU use beyond a carve-out."""
    return _windows_shared_gb(physical_gb, carve_out_gb)


def _gpu_pool(
    devices: Dict[str, Any], physical_gb: float
) -> Optional[Tuple[float, str, float, Optional[str]]]:
    """The memory llama.cpp loads into, as ``(GB, source, carve-out GB, GPU
    name)``, or ``None`` when no GPU is reported.

    On a PC with an integrated and a discrete GPU this is the discrete one's,
    where llama.cpp loads. Raises :class:`ModelFitError` when that GPU is
    reported without its memory: judging such a PC on system RAM would call
    an 82 GB model a fit for a 24 GB graphics card.
    """
    entries = _load_entries(_gpu_entries(devices))
    for vendor, integrated, gpu in entries:
        if vendor != "AMD" or not integrated:
            continue
        split = _igpu_memory(gpu, physical_gb)
        if split is not None:
            return (
                split.carve_out_gb + split.shared_gb,
                "AMD iGPU",
                split.carve_out_gb,
                _device_name(gpu),
            )
    for vendor, _, gpu in entries:
        if _num(gpu.get("vram_gb")):
            return _num(gpu.get("vram_gb")), f"{vendor} GPU", 0.0, _device_name(gpu)
    if entries:
        names = ", ".join(str(g.get("name") or vendor) for vendor, _, g in entries)
        raise ModelFitError(
            f"Lemonade reports a GPU ({names}) but not its memory, so GAIA cannot "
            "tell which models fit. Update Lemonade (`gaia init`) and retry."
        )
    return None


def capacity_from_system_info(info: Dict[str, Any]) -> MachineCapacity:
    """Read a :class:`MachineCapacity` from Lemonade's ``/system-info`` body.

    Raises :class:`ModelFitError` when the body names no memory at all — a
    capacity of zero would make every model look too big, and a guess would
    let one through that cannot load.
    """
    if not isinstance(info, dict):
        raise ModelFitError("Lemonade /system-info did not return an object")
    ram = _physical_memory_gb(info)
    pool = _gpu_pool(info.get("devices") or {}, ram)
    if pool is None:
        if ram <= 0:
            raise ModelFitError(
                "Lemonade /system-info reported neither GPU memory nor "
                "'Physical Memory', so GAIA cannot tell which models fit. "
                "Update Lemonade (`gaia init`) and retry."
            )
        pool = (ram, SYSTEM_RAM, 0.0, None)
    from gaia.llm import npu_linux

    disk, _ = model_store_free_gb(info)
    npu_gb = _npu_memory_gb(
        info.get("devices") or {}, ram, _physical_counts_carve_out(info)
    )
    return MachineCapacity(
        memory_gb=pool[0],
        memory_source=pool[1],
        disk_free_gb=disk,
        npu_memory_gb=npu_gb,
        npu_setup_matters=bool(npu_gb) and npu_linux.applies_to(info),
        installed_ram_gb=_installed_ram_gb(info, ram),
        carve_out_gb=pool[2],
        gpu_name=pool[3],
    )


def _installed_ram_gb(info: Dict[str, Any], physical_gb: float) -> Optional[float]:
    """Installed RAM: ``Physical Memory``, plus an APU's carve-out where the OS
    leaves it out (Linux), so a 32 GB Linux laptop is not judged a 24 GB one.
    Same rule as the NPU's figure (:func:`_physical_counts_carve_out`)."""
    if physical_gb <= 0:
        return None
    if _physical_counts_carve_out(info):
        return physical_gb
    for vendor, integrated, gpu in _gpu_entries(info.get("devices") or {}):
        if vendor == "AMD" and integrated:
            return physical_gb + _num(gpu.get("vram_gb"))
    return physical_gb


def _physical_counts_carve_out(info: Dict[str, Any]) -> bool:
    """Lemonade's ``Physical Memory`` includes an APU's GPU carve-out.

    True on Windows, where it is installed RAM; on Linux it is ``MemTotal``,
    which the carve-out is already out of. A report naming no OS counts as
    Windows, the reading that never overstates memory on either path.
    """
    os_version = str(info.get("OS Version") or "").strip().lower()
    return not os_version or os_version.startswith("windows")


def _npu_memory_gb(
    devices: Dict[str, Any], physical_gb: float, counts_carve_out: bool
) -> Optional[float]:
    """System RAM an FLM model can load into, or ``None`` with no NPU.

    The NPU shares the RAM the OS sees, so when *physical_gb* still counts an
    APU's GPU carve-out, it comes off first.
    """
    npu = devices.get("amd_npu")
    if not isinstance(npu, dict) or not npu.get("available") or physical_gb <= 0:
        return None
    if not counts_carve_out:
        return physical_gb
    carve_out = 0.0
    for vendor, integrated, gpu in _gpu_entries(devices):
        if vendor == "AMD" and integrated:
            carve_out = _num(gpu.get("vram_gb")) or _windows_adapter_memory_gb(
                gpu.get("name")
            )
            break
    return max(0.0, physical_gb - carve_out) or None


def model_store_free_gb(info: Dict[str, Any]) -> Tuple[Optional[float], Optional[str]]:
    """Free GB in Lemonade's model store and its path, from ``/system-info``.

    Either is ``None`` when Lemonade did not report it.
    """
    storage = (info.get("model_storage") if isinstance(info, dict) else None) or {}
    free = storage.get("free_bytes")
    disk = float(free) / 1e9 if isinstance(free, (int, float)) else None
    where = storage.get("path")
    return disk, where if isinstance(where, str) and where else None


def disk_shortage_gb(download_gb: float, disk_free_gb: Optional[float]) -> float:
    """Decimal GB to free so ``download_gb`` still leaves ``DISK_RESERVE_GB``.

    0 when there is room, when nothing is left to download, and when the free
    space is unknown.
    """
    if disk_free_gb is None or download_gb <= 0:
        return 0.0
    return max(0.0, round(download_gb + DISK_RESERVE_GB - disk_free_gb, 1))


def low_disk_text(
    download_gb: float,
    disk_free_gb: Optional[float],
    where: Optional[str] = None,
    or_else: str = "",
) -> Optional[str]:
    """The warning for a download :func:`disk_shortage_gb` finds no room for, or
    None. ``or_else`` continues its last sentence with what else would help."""
    short = disk_shortage_gb(download_gb, disk_free_gb)
    if not short:
        return None
    where = where or "the model drive"
    if download_gb > disk_free_gb:
        lead = (
            f"Needs {download_gb:.1f} GB; only {disk_free_gb:.1f} GB free on {where}."
        )
    else:
        left = disk_free_gb - download_gb
        lead = f"This download leaves only {left:.1f} GB free on {where}."
    return (
        f"{lead} Free {short:.1f} GB to keep {DISK_RESERVE_GB:.0f} GB spare{or_else}."
    )


def check_download_fits_disk(
    download_gb: float, disk_free_gb: Optional[float], store_path: Optional[str] = None
) -> FitVerdict:
    """Whether ``download_gb`` of models leaves ``DISK_RESERVE_GB`` in the model store.

    Unlike :func:`check_fit`, which judges one model, this is the whole set a
    setup is about to pull: each may fit alone while together they do not.
    """
    short = low_disk_text(
        download_gb, disk_free_gb, store_path, ", then re-run `gaia init`"
    )
    return FitVerdict(False, short.rstrip(".")) if short else FitVerdict(True)


def check_fit(
    size_gb: float, capacity: MachineCapacity, kv_cache_gb: float = 0.0
) -> FitVerdict:
    """Whether a local model of ``size_gb`` fits ``capacity``, and if not why.

    Disk rules a model out only when the download cannot fit at all. This
    verdict picks the saved default, so a drive that would merely be left short
    of ``DISK_RESERVE_GB`` must not downgrade it: the download asks instead
    (:func:`disk_shortage_gb`).
    """
    need = required_memory_gb(size_gb, kv_cache_gb)
    if need > capacity.memory_gb:
        kept = (
            f" once {format_gb(capacity.kept_for_apps_gb)} GB is kept for other apps"
            if capacity.kept_for_apps_gb
            else ""
        )
        needed, available = format_gb(need), format_gb(capacity.memory_gb)
        if needed == available:
            # Preserve the shortfall when both figures round to the same GB.
            needed, available = f"{need:.1f}", f"{capacity.memory_gb:.1f}"
        return FitVerdict(
            False,
            f"needs ~{needed} GB of memory; this PC has "
            f"{available} GB{kept} ({capacity.memory_source})",
        )
    if capacity.disk_free_gb is not None and size_gb > capacity.disk_free_gb:
        return FitVerdict(
            False,
            f"needs {size_gb:.0f} GB of disk; {capacity.disk_free_gb:.0f} GB free",
        )
    return FitVerdict(True)


def pick_default_model(candidates: Iterable[tuple], capacity: MachineCapacity) -> tuple:
    """First ``(model_id, size_gb[, kv_cache_gb])`` candidate that fits, with the
    skipped reasons.

    ``candidates`` runs largest-first and must end with the floor model, which
    is returned even when it does not fit: a machine too small for the floor
    already failed that way before this rule existed, and refusing to pick
    anything would leave ``gaia init`` with no chat model at all.

    Returns ``(model_id, skipped)`` where ``skipped`` lists ``(model_id,
    reason)`` for every larger candidate passed over.
    """
    items = list(candidates)
    if not items:
        raise ValueError("pick_default_model needs at least one candidate")
    skipped: List[Tuple[str, str]] = []
    for model_id, size_gb, *kv in items[:-1]:
        verdict = check_fit(size_gb, capacity, kv[0] if kv else 0.0)
        if verdict.fits:
            return model_id, skipped
        skipped.append((model_id, verdict.reason))
    return items[-1][0], skipped


# --- Free memory: what a load can take right now -------------------------------


@dataclass(frozen=True)
class GpuMemoryUse:
    """One AMD GPU's memory as the Linux ``amdgpu`` driver reports it, in GB."""

    vram_total_gb: float
    vram_used_gb: float
    gtt_total_gb: float
    gtt_used_gb: float


@dataclass(frozen=True)
class OsMemory:
    """Memory as the operating system reports it, in GB."""

    ram_total_gb: float
    #: Free plus reclaimable (page cache): what an allocation gets without swapping.
    ram_available_gb: float
    swap_free_gb: float = 0.0
    gpus: Tuple[GpuMemoryUse, ...] = ()
    #: Windows: (GPU name, GB of its own memory in use by every program).
    windows_gpu_used: Tuple[Tuple[str, float], ...] = ()
    #: Windows: (GPU name, GB of shared system RAM it has in use by every program).
    windows_gpu_shared_used: Tuple[Tuple[str, float], ...] = ()
    #: Windows: what it can still hand out, graphics memory included; None elsewhere.
    commit_room_gb: Optional[float] = None


@dataclass(frozen=True)
class FreeMemory:
    """Memory a model load can take now, in GB."""

    #: Without pushing other apps into swap: what a window is sized to.
    free_gb: float
    #: Counting free swap: past this, the load runs the machine out of memory.
    limit_gb: float
    #: Free too, but held back from ``free_gb`` for other apps.
    kept_gb: float = 0.0
    #: Graphics memory already in use on the GPU the model loads on.
    gpu_in_use_gb: float = 0.0

    @property
    def total_free_gb(self) -> float:
        """What is free, as shown to a person."""
        return self.free_gb + self.kept_gb


def _amdgpu_cards(drm: Path = Path("/sys/class/drm")) -> Tuple[GpuMemoryUse, ...]:
    """Every AMD GPU's VRAM and GTT use from Linux sysfs; empty elsewhere."""
    if not sys.platform.startswith("linux"):
        return ()
    cards = []
    for card in sorted(drm.glob("card*")):
        if not re.fullmatch(r"card\d+", card.name):
            continue
        dev = card / "device"
        names = ("vram_total", "vram_used", "gtt_total", "gtt_used")
        if not all((dev / f"mem_info_{n}").is_file() for n in names):
            continue  # Not an amdgpu card.
        gb = {}
        for n in names:
            path = dev / f"mem_info_{n}"
            try:
                gb[n] = int(path.read_text(encoding="ascii")) / 1e9
            except (OSError, ValueError) as e:
                raise ModelFitError(
                    f"Cannot read GPU memory use from {path}: {e}. Check that "
                    "this user can read /sys/class/drm, then retry."
                ) from e
        cards.append(
            GpuMemoryUse(
                vram_total_gb=gb["vram_total"],
                vram_used_gb=gb["vram_used"],
                gtt_total_gb=gb["gtt_total"],
                gtt_used_gb=gb["gtt_used"],
            )
        )
    return tuple(cards)


def _windows_gpu_used(shared: bool = False) -> Tuple[Tuple[str, float], ...]:
    """Each Windows GPU's own (or, with *shared*, shared) memory in use; empty
    elsewhere."""
    if sys.platform != "win32":
        return ()
    from gaia.llm import windows_gpu

    probe = (
        windows_gpu.gpu_shared_memory_in_use
        if shared
        else windows_gpu.gpu_memory_in_use
    )
    try:
        return probe()
    except (windows_gpu.ResourceProbeError, OSError) as e:
        # A VM or a Remote Desktop session has no GPU counters.
        logger.warning(
            "Cannot read how much %s GPU memory is in use (%s); judging models "
            "as if it were free.",
            "shared" if shared else "dedicated",
            e,
        )
        return ()


def _windows_commit_room() -> Optional[float]:
    """GB Windows can still hand out; None elsewhere."""
    if sys.platform != "win32":
        return None
    from gaia.llm.windows_commit import WindowsCommitError, commit_room_gb

    try:
        return commit_room_gb()
    except (WindowsCommitError, OSError) as e:
        logger.warning(
            "Cannot read how much memory Windows can still hand out (%s); judging "
            "models by free RAM and GPU memory alone.",
            e,
        )
        return None


def _within_commit(free: FreeMemory, os_memory: OsMemory) -> FreeMemory:
    """*free*, with windows sized to what Windows can hand out less
    ``APP_RESERVE_MIN_GB`` for other apps, which fail too once it runs out.

    ``limit_gb`` stays: how far the paging file really grows is Windows' call,
    so this makes a window smaller and never refuses a model.
    """
    if os_memory.commit_room_gb is None:
        return free
    room = max(0.0, os_memory.commit_room_gb)
    usable = min(free.free_gb, max(0.0, room - APP_RESERVE_MIN_GB))
    return replace(free, free_gb=usable, kept_gb=min(free.free_gb, room) - usable)


def _windows_used_on(readings: Tuple[Tuple[str, float], ...], name: Any) -> float:
    """GB in use on the GPU called *name*; 0 when no reading is surely its own."""
    used = [gb for gpu, gb in readings if not name or gpu == name]
    if len(used) == 1:
        return used[0]
    if readings:
        logger.warning(
            "No GPU memory reading is surely %r's (readings: %s); judging "
            "models as if its memory were free.",
            name,
            ", ".join(gpu for gpu, _ in readings),
        )
    return 0.0


def read_os_memory() -> OsMemory:
    """This machine's memory, as the OS reports it now."""
    import psutil

    ram = psutil.virtual_memory()
    return OsMemory(
        ram_total_gb=ram.total / 1e9,
        ram_available_gb=ram.available / 1e9,
        swap_free_gb=psutil.swap_memory().free / 1e9,
        gpus=_amdgpu_cards(),
        windows_gpu_used=_windows_gpu_used(),
        windows_gpu_shared_used=_windows_gpu_used(shared=True),
        commit_room_gb=_windows_commit_room(),
    )


def ram_total_gb() -> float:
    """This machine's installed RAM as the OS sees it, in GB."""
    import psutil

    return psutil.virtual_memory().total / 1e9


def preloads_chat_model(ram_gb: float) -> bool:
    """Whether to load the chat model at startup rather than on the first message."""
    return ram_gb >= EAGER_LOAD_MIN_RAM_GB


def _card_for(cards: Tuple[GpuMemoryUse, ...], vram_gb: float):
    """The sysfs card that is the GPU Lemonade reported, or None if unsure."""
    if vram_gb:
        close = [
            c
            for c in cards
            if abs(c.vram_total_gb - vram_gb) <= max(0.5, 0.1 * vram_gb)
        ]
        return close[0] if len(close) == 1 else None
    return cards[0] if len(cards) == 1 else None


def npu_free_memory(info: Dict[str, Any], os_memory: OsMemory) -> FreeMemory:
    """Memory an FLM model load can take now: the RAM the OS reports free.

    The NPU allocates from system RAM, which on an APU already excludes the
    GPU carve-out. Raises :class:`ModelFitError` when ``/system-info`` is
    unusable, as :func:`free_memory` does.
    """
    if not isinstance(info, dict):
        raise ModelFitError("Lemonade /system-info did not return an object")
    ram = os_memory.ram_available_gb
    return _within_commit(FreeMemory(ram, ram + os_memory.swap_free_gb), os_memory)


def free_memory(info: Dict[str, Any], os_memory: OsMemory) -> Optional[FreeMemory]:
    """Memory a model load on the pool of :func:`capacity_from_system_info` can take now.

    ``None`` when nothing reports it: a discrete GPU without Linux ``amdgpu``
    sysfs, or an integrated one whose carve-out neither Lemonade nor Windows
    records. Running out of VRAM there fails the load in Lemonade, not the app.
    Raises :class:`ModelFitError` when ``/system-info`` is unusable.
    """
    free = _pool_free_memory(info, os_memory)
    return None if free is None else _within_commit(free, os_memory)


def _pool_free_memory(
    info: Dict[str, Any], os_memory: OsMemory
) -> Optional[FreeMemory]:
    """:func:`free_memory` before Windows' overall limit."""
    if not isinstance(info, dict):
        raise ModelFitError("Lemonade /system-info did not return an object")
    ram = os_memory.ram_available_gb
    swap = os_memory.swap_free_gb
    entries = _load_entries(_gpu_entries(info.get("devices") or {}))
    if not entries:
        if _physical_memory_gb(info) <= 0:
            raise ModelFitError(
                "Lemonade /system-info reported neither GPU memory nor "
                "'Physical Memory', so GAIA cannot tell whether a model fits. "
                "Update Lemonade (`gaia init`) and retry."
            )
        return FreeMemory(ram, ram + swap)
    for vendor, integrated, gpu in entries:
        if vendor == "Apple":
            # Unified memory: Metal allocates from system RAM.
            return FreeMemory(ram, ram + swap)
        if vendor != "AMD" or not integrated:
            continue
        card = _card_for(os_memory.gpus, _num(gpu.get("vram_gb")))
        if card is not None:
            carve_out = max(0.0, card.vram_total_gb - card.vram_used_gb)
            gtt = max(0.0, card.gtt_total_gb - card.gtt_used_gb)
            return FreeMemory(
                carve_out + min(gtt, ram), carve_out + min(gtt, ram + swap)
            )
        # Windows: the BIOS carve-out is outside the RAM the OS reports, and
        # beyond it the GPU gets only its shared budget of RAM, which other
        # programs' shared GPU memory uses up too.
        name = gpu.get("name")
        used = _windows_used_on(os_memory.windows_gpu_used, name)
        shared_used = _windows_used_on(os_memory.windows_gpu_shared_used, name)
        carve_out = _num(gpu.get("vram_gb"))
        if carve_out:
            shared = _num(gpu.get("virtual_mem_gb"))
        else:
            carve_out = _windows_adapter_memory_gb(name)
            physical = _physical_memory_gb(info)
            if not carve_out or physical <= 0:
                # Unknown, like a discrete card's: judging on RAM alone would
                # shrink or refuse a model the GPU holds.
                return None
            shared = _windows_shared_gb(physical, carve_out)
        left = max(0.0, carve_out - used)
        shared = max(0.0, shared - shared_used)
        return FreeMemory(
            left + min(shared, ram),
            left + min(shared, ram + swap),
            gpu_in_use_gb=used + shared_used,
        )
    for vendor, _, gpu in entries:
        vram = _num(gpu.get("vram_gb"))
        if vendor == "AMD":
            card = _card_for(os_memory.gpus, vram)
            if card is not None:
                left = max(0.0, card.vram_total_gb - card.vram_used_gb)
                return FreeMemory(left, left)
        if vram:
            return None
    return None


def context_for_free_memory(
    *,
    size_gb: float,
    kv_bytes_per_token: int,
    ctx: int,
    free_gb: float,
    reserve_gb: float = 0.0,
) -> Optional[int]:
    """The largest window up to ``ctx`` that ``free_gb`` holds, or None.

    The weights, ``reserve_gb`` (models still to load beside this one) and
    ``FREE_MEMORY_HEADROOM_GB`` come off first. None means not even
    ``MIN_CONTEXT_TOKENS`` (or ``ctx``, if smaller) fits.
    """
    floor = min(MIN_CONTEXT_TOKENS, ctx)
    room = free_gb - FREE_MEMORY_HEADROOM_GB - reserve_gb - required_memory_gb(size_gb)
    if room < 0:
        return None
    if kv_bytes_per_token <= 0:
        return ctx
    tokens = int(room * 1e9 // kv_bytes_per_token)
    if tokens >= ctx:
        return ctx
    tokens -= tokens % CONTEXT_STEP_TOKENS
    return tokens if tokens >= floor else None


def check_free_memory(
    size_gb: float, kv_cache_gb: float, limit_gb: float, gpu_in_use_gb: float = 0.0
) -> FitVerdict:
    """Whether loading a model now leaves the machine with memory to spare.

    *gpu_in_use_gb*, the graphics memory other programs already hold, is named
    in the refusal so the user knows what to close.
    """
    need = required_memory_gb(size_gb, kv_cache_gb)
    if need > limit_gb:
        held = (
            f" ({gpu_in_use_gb:.1f} GB of graphics memory is already in use by "
            "other programs)"
            if gpu_in_use_gb >= 1.0
            else ""
        )
        return FitVerdict(
            False,
            f"it needs about {need:.1f} GB and only {max(limit_gb, 0.0):.1f} GB "
            f"is free{held}",
        )
    return FitVerdict(True)
