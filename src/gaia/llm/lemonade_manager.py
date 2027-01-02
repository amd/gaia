# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Lazy Lemonade Server Manager for GAIA.

Provides singleton initialization shared by CLI and SDK flows.
Operates at the LLM level (not agent level) for flexibility with community agents.
"""

import math
import sys
import threading
import time
from enum import Enum
from typing import Any, Dict, Iterator, List, Optional, Tuple

from gaia.credential_shapes import redact_url_userinfo
from gaia.llm.lemonade_client import (
    DEFAULT_CONTEXT_SIZE,
    DEFAULT_MODEL_NAME,
    PROBE_TIMEOUT,
    ContextReloadUnverifiedError,
    InsufficientMemoryError,
    LemonadeAuthError,
    LemonadeClient,
    LemonadeClientError,
    LemonadeStatus,
    LoadedModelMissingError,
    _model_ids_match,
    check_lemonade_version,
    cloud_model_provider,
    configured_lemonade_url,
    fit_ctx_to_free_memory,
    is_cloud_model_entry,
    is_llm_model_entry,
    lemonade_log_hint,
    loaded_ctx_size,
    remember_engine_start_failure,
    resolve_ctx_size,
    resolve_default_chat_model,
    resolve_effective_ctx_size,
    resolve_lemonade_base_url,
    running_embedded_lemonade_url,
    runs_on_npu,
)
from gaia.llm.lemonade_launcher import describe_start_hint, gaia_runs_lemonade
from gaia.llm.surface_hints import surface_wording
from gaia.logger import get_logger


def _preload_model() -> str:
    """The local model an idle server is seeded with: this machine's default
    chat model, or Gemma when that default is a cloud model (nothing to load)."""
    model = resolve_default_chat_model()
    return DEFAULT_MODEL_NAME if cloud_model_provider(model) else model


#: Seconds between "still waiting" log lines while another preload runs.
_PRELOAD_NOTICE_INTERVAL = 15.0

# Device capability priority (high -> low)
_DEVICE_PRIORITY = ["amd_npu", "amd_igpu", "amd_dgpu", "cpu"]

# Map the high-level device selector ('cpu'/'gpu'/'npu') exposed to users
# (Agent UI dropdown, CLI ``--device``) to the minimum detected-device tier
# required to satisfy it.  A GPU requirement is met by EITHER integrated or
# discrete Radeon graphics, so it maps to the lowest GPU tier (``amd_dgpu``):
# ``_DEVICE_PRIORITY`` orders igpu above dgpu and the satisfaction check is
# ``detected_idx <= req_idx``, so requiring ``amd_dgpu`` accepts an iGPU-only
# box too.  Mapping ``gpu`` to ``amd_igpu`` (the old value) would wrongly
# reject a discrete-Radeon-only host.
_DEVICE_TO_MIN = {
    "cpu": "cpu",
    "gpu": "amd_dgpu",
    "npu": "amd_npu",
}

# User-facing remedy for each device when the host can't satisfy it.
_DEVICE_REMEDY = {
    "npu": (
        "NPU not available on this host; run `gaia init --profile npu` to set "
        "up NPU acceleration, or choose --device gpu"
    ),
    "gpu": (
        "No AMD GPU available on this host; run `gaia init` to set up GPU "
        "acceleration"
    ),
    "cpu": "CPU is unavailable on this host",
}


def _device_is_available(info) -> bool:
    """Whether a ``get_system_info()`` device entry counts as usable hardware.

    The contract of ``get_system_info()`` is that availability lives in the
    per-device ``available`` boolean, so a present-but-``available: false``
    entry (e.g. an NPU listed but disabled/unpowered) is NOT detected. A
    missing ``available`` flag is treated as available for backwards
    compatibility with sysinfo payloads that omit it.
    """
    if isinstance(info, dict):
        return bool(info.get("available", True))
    if isinstance(info, list):
        # amd_dgpu can be a list of GPUs — detected if any entry is available.
        return any(_device_is_available(x) for x in info)
    return True


def _is_gpu_device_key(key: str) -> bool:
    """Whether a ``devices`` key names a GPU accelerator.

    Matches any key containing ``"gpu"`` (``amd_gpu``/``nvidia_gpu`` and the
    legacy ``amd_igpu``/``amd_dgpu``) plus ``"metal"`` — Apple Silicon reports
    its GPU under ``metal``, which has no ``"gpu"`` substring.
    """
    k = key.lower()
    return "gpu" in k or k == "metal"


def system_info_has_gpu(devices) -> bool:
    """Whether a ``get_system_info()`` ``devices`` payload reports a usable GPU.

    Availability is delegated to :func:`_device_is_available`, so list-shaped
    entries are handled — live Lemonade returns ``amd_gpu``/``nvidia_gpu`` as
    *lists*, and a present-but-``available: false`` GPU (e.g. an absent discrete
    NVIDIA card) is correctly not counted. Reuses the single availability check
    rather than re-implementing it inline.
    """
    if isinstance(devices, dict):
        return any(
            _is_gpu_device_key(k) and _device_is_available(v)
            for k, v in devices.items()
        )
    if isinstance(devices, list):
        for item in devices:
            if not isinstance(item, dict) or not _device_is_available(item):
                continue
            for k in ("device_type", "type", "id", "name"):
                if k in item and _is_gpu_device_key(str(item[k])):
                    return True
    return False


def _iter_gpu_entries(devices) -> Iterator[Dict[str, Any]]:
    """Yield every per-GPU entry in a ``devices`` payload, shape-agnostic.

    Live Lemonade reports ``amd_gpu``/``nvidia_gpu`` as *lists* of entries
    while ``metal`` and the legacy ``amd_igpu``/``amd_dgpu`` keys are single
    dicts; both are flattened here so callers never branch on shape. A
    top-level *list* payload — where GPU-ness lives in the entry rather than
    the key — is handled the same way :func:`system_info_has_gpu` handles it,
    so the two helpers agree on every shape.
    """
    if isinstance(devices, dict):
        for key, value in devices.items():
            if not _is_gpu_device_key(key):
                continue
            for entry in value if isinstance(value, list) else [value]:
                if isinstance(entry, dict):
                    yield entry
    elif isinstance(devices, list):
        for entry in devices:
            if not isinstance(entry, dict):
                continue
            if any(
                k in entry and _is_gpu_device_key(str(entry[k]))
                for k in ("device_type", "type", "id", "name")
            ):
                yield entry


def _coerce_vram_gb(raw) -> Optional[float]:
    """Parse a plausible finite ``vram_gb``, or ``None`` when it is unusable.

    Lemonade's device contract is GiB. A malformed byte count can otherwise be
    displayed as exabytes and drive an unsafe context recommendation, so reject
    values outside the largest plausible single-GPU range instead of guessing a
    unit conversion.
    """
    if raw is None or isinstance(raw, bool):
        return None
    try:
        vram_gb = float(raw)
    except (TypeError, ValueError):
        vram_gb = None
    if vram_gb is None or not math.isfinite(vram_gb) or not 0.0 <= vram_gb <= 1024.0:
        log = get_logger(__name__)
        log.warning(
            "Lemonade reported an implausible vram_gb (%r); "
            "reporting VRAM as undetected rather than guessing.",
            raw,
        )
        return None
    return vram_gb


def _gpu_rank(entry: Dict[str, Any]) -> Tuple[int, float, int, int]:
    """Sort key picking the GPU a user would call "their" GPU (highest wins).

    Ordered: not-integrated, then most VRAM, then carries discrete-card
    identity, then named. The identity term matters on real Windows payloads,
    where an APU's iGPU and a discrete card are both listed with neither
    ``vram_gb`` nor ``integrated`` — only the discrete entry reports a
    ``family``/``driver_version``, so without it a 7900 XTX owner would be
    told they have "AMD Radeon(TM) Graphics". It ranks below VRAM so a larger
    card still wins when both report VRAM.
    """
    vram = _coerce_vram_gb(entry.get("vram_gb"))
    has_discrete_identity = bool(
        str(entry.get("family") or "").strip() or entry.get("driver_version")
    )
    return (
        0 if entry.get("integrated") else 1,
        vram if vram is not None else -1.0,
        1 if has_discrete_identity else 0,
        1 if str(entry.get("name") or "").strip() else 0,
    )


def gpu_display_info(devices) -> Tuple[Optional[str], Optional[float]]:
    """``(name, vram_gb)`` for the GPU a UI should name, from ``get_system_info()``.

    Returns ``(None, None)`` when no *available* GPU is reported, so callers can
    say "not detected" honestly. Never returns a blank string: an entry whose
    ``name`` is empty (real Lemonade does this for an absent NVIDIA card) yields
    ``None``, because a blank name renders as success in the UI when it is not.

    Availability and GPU-key matching reuse :func:`_device_is_available` and
    :func:`_is_gpu_device_key` — the same checks :func:`system_info_has_gpu`
    uses — so the UI and CLI cannot disagree about what counts as a GPU.
    When several GPUs are available, :func:`_gpu_rank` picks the one the user
    would call theirs (the discrete card over an APU's integrated graphics).
    """
    available = [e for e in _iter_gpu_entries(devices) if _device_is_available(e)]
    if not available:
        return None, None
    best = max(available, key=_gpu_rank)
    name = str(best.get("name") or "").strip() or None
    return name, _coerce_vram_gb(best.get("vram_gb"))


def gpu_names(devices) -> List[str]:
    """Names of every available GPU in ``get_system_info()``'s ``devices``.

    Ordered like :func:`gpu_display_info` (the discrete card first); nameless
    entries are left out rather than shown blank.
    """
    available = [e for e in _iter_gpu_entries(devices) if _device_is_available(e)]
    ranked = sorted(available, key=_gpu_rank, reverse=True)
    return [n for n in (str(e.get("name") or "").strip() for e in ranked) if n]


def _format_device_error(
    device: Optional[str], required_min_device: Optional[str], detected
) -> str:
    """Build an actionable message for an unmet hardware requirement.

    Names the requested device and the concrete remedy when a high-level
    ``device`` selector was supplied; falls back to the raw tier comparison
    for callers that passed only ``required_min_device`` (e.g. a static
    ``REQUIRED_HARDWARE`` floor).
    """
    detected_list = sorted(str(d) for d in detected)
    if device and device in _DEVICE_REMEDY:
        return (
            f"Requested device '{device}' is not available on this host "
            f"(detected: {detected_list}). {_DEVICE_REMEDY[device]}."
        )
    return (
        f"Hardware requirement not met: required={required_min_device}, "
        f"detected={detected_list}"
    )


class HardwareRequirementError(Exception):
    """Raised when an agent's hardware requirement is not met by the host."""


# Re-export for backwards compatibility — existing callers import
# ``DEFAULT_CONTEXT_SIZE`` from this module. Single source of truth lives
# in ``gaia.llm.lemonade_client``.
__all__ = ["DEFAULT_CONTEXT_SIZE", "LemonadeManager", "MessageType"]


class MessageType(Enum):
    """Message type for context size notifications."""

    ERROR = "error"
    WARNING = "warning"


class LemonadeManager:
    """Singleton manager for lazy Lemonade server initialization.

    Operates at the LLM level, not tied to specific agent implementations.
    This allows community agents to use GAIA without being hardcoded into profiles.

    Example:
        # Basic usage - just ensure Lemonade is running (default: 32768 context)
        if LemonadeManager.ensure_ready():
            print("Lemonade is ready")

        # With smaller context size for simple tasks
        LemonadeManager.ensure_ready(min_context_size=4096)

        # CLI usage (verbose)
        LemonadeManager.ensure_ready(quiet=False)

        # Get base URL after initialization if needed
        base_url = LemonadeManager.get_base_url()
    """

    _initialized = False
    _base_url: Optional[str] = None
    _follows_gaia_lemonade = False
    _context_size: int = 0
    # The loaded model's trained-context ceiling (``max_context_window``),
    # once discovered (#2992). Lets the recheck fast-path recognize
    # "already at the model's real max" and stop retrying a reload that
    # would just hit the same wall every time.
    _context_ceiling: Optional[int] = None
    # The model id ``_context_ceiling`` was measured against. A long-lived
    # process (e.g. ``gaia.ui.server``) can switch to a roomier model after
    # caching a small model's ceiling — without this, the fast path would
    # keep reporting the old model's cap forever (#2992).
    _context_ceiling_model: Optional[str] = None
    _lock = threading.Lock()
    # Set while an idle-server preload runs with ``_lock`` released; other
    # callers wait on it instead of sending a second /load.
    _preload_in_flight: Optional[threading.Event] = None
    # Server confirmed up for a cloud-model caller. Kept apart from
    # ``_initialized`` so a later local-model caller still gets the idle preload.
    _ready_for_cloud = False
    # What the last ensure_ready said about a server that is up but busy.
    _busy_notice: Optional[str] = None
    # Models whose skipped tool-calling probe was already reported.
    _probe_skip_reported: set = set()
    _log = get_logger(__name__)

    # Rate-limit the per-turn context re-check that fires when context_size==0.
    # Without this, every single message triggers 2 HTTP calls to /health and
    # /models just to re-validate context size — even for "cool" or "no" replies.
    _last_recheck_time: float = 0.0
    _RECHECK_INTERVAL: float = 30.0  # seconds between re-checks

    # (model id, requested ctx) -> (reloads the server answered with a smaller
    # window, the window it last reported, when). Bounds a reload that never takes.
    _unverified_reloads: Dict[Tuple[str, int], Tuple[int, int, float]] = {}
    _MAX_UNVERIFIED_RELOADS = 2
    # After the bound, one more reload is allowed per this many seconds, so
    # freeing memory gets the user unstuck without restarting GAIA.
    _UNVERIFIED_RELOAD_RETRY_AFTER: float = 60.0

    # Device tiers (``amd_npu``/``amd_dgpu``/``cpu``/…) already validated OK on
    # this host. Hardware is static per process, so once a tier passes we never
    # re-probe it — but a NEWLY requested tier (e.g. the user switching the UI
    # device dropdown to NPU after the manager warmed up on GPU) is still
    # validated, which the ``_initialized`` fast-path would otherwise skip.
    _validated_min_devices: set = set()

    @classmethod
    def is_lemonade_installed(cls) -> bool:
        """Check if Lemonade server is installed (GAIA's own or a system one)."""
        if gaia_runs_lemonade():
            return True
        client = LemonadeClient(verbose=False)
        return client.get_lemonade_version() is not None

    @classmethod
    def start_embedded_if_stopped(cls) -> bool:
        """Have the daemon start GAIA's embedded Lemonade when it is stopped.

        A running version that differs from this GAIA's target is handed to the
        daemon too, which repairs it. Does nothing when ``LEMONADE_BASE_URL``
        names another server, when GAIA's own server is not installed
        (``gaia init`` installs it), or when the current version is already
        running -- so only a machine that set GAIA up ever talks to the daemon
        here.

        Returns:
            True if the daemon started the server.

        Raises:
            DaemonError: The daemon could not start it; the message names why.
        """
        if not gaia_runs_lemonade():
            return False
        from gaia.llm.lemonade_embedded import EmbeddedLemonade

        embedded = EmbeddedLemonade()
        status = embedded.status()
        if status.running and not embedded.is_version_mismatch(status.version):
            return False
        from gaia.daemon.client import ensure_lemonade

        if status.running:
            cls._log.info(
                "GAIA's Lemonade Server is v%s; asking the daemon to replace it "
                "with v%s",
                status.version,
                embedded.version,
            )
        else:
            cls._log.info(
                "GAIA's Lemonade Server is stopped; asking the daemon to start it"
            )
        return bool(ensure_lemonade().get("started"))

    @classmethod
    def _wait_for_gaia_lemonade(cls, quiet: bool) -> bool:
        """Wait, bounded, for GAIA's server that is running but not answering yet.

        Returns:
            True once it answers; False after printing why it did not.
        """
        client = LemonadeClient(keep_alive=True, verbose=not quiet)
        on_status = None if quiet else (lambda msg: print(msg, file=sys.stderr))
        try:
            # False means "not GAIA's server" too; callers check gaia_runs_lemonade first.
            client.wait_for_gaia_lemonade(on_status=on_status)
        except LemonadeClientError as e:
            cls._log.error("%s", e)
            if not quiet:
                print(f"❌ {surface_wording(str(e), 'cli')}", file=sys.stderr)
            return False
        return True

    @classmethod
    def print_server_error(cls, min_context_size: int = DEFAULT_CONTEXT_SIZE):
        """Print informative error when Lemonade server is not running.

        Shared by CLI and SDK for consistent error messages.

        Args:
            min_context_size: Context size to recommend in error message.
        """
        # A server the user chose isn't GAIA's to install or start.
        configured = configured_lemonade_url()
        if configured:
            from gaia.llm.lemonade_choice import unreachable_server_message

            print(
                f"❌ Error: {unreachable_server_message(configured)}",
                file=sys.stderr,
            )
            return

        print(
            "❌ Error: Lemonade server is not running or not accessible.",
            file=sys.stderr,
        )
        print("", file=sys.stderr)

        if not cls.is_lemonade_installed():
            print(
                "📥 Lemonade server is not installed on your system.", file=sys.stderr
            )
            print("", file=sys.stderr)
            print("To install GAIA's Lemonade Server, run:", file=sys.stderr)
            print("  gaia init", file=sys.stderr)
            print("", file=sys.stderr)
            print("Then try your command again.", file=sys.stderr)
        else:
            print("Lemonade server is installed but not running.", file=sys.stderr)
            print("", file=sys.stderr)
            print("To start it:", file=sys.stderr)
            print(
                f"  {describe_start_hint(min_context_size).instruction}",
                file=sys.stderr,
            )
            print("", file=sys.stderr)
            if min_context_size >= 32768:
                print(
                    f"Note: GAIA requires larger context size ({min_context_size} tokens)",
                    file=sys.stderr,
                )
                print("", file=sys.stderr)
            base_url = resolve_lemonade_base_url()
            print(
                f"The server should be accessible at {redact_url_userinfo(base_url)}/health",
                file=sys.stderr,
            )
            print("Then try your command again.", file=sys.stderr)

    @classmethod
    def print_context_message(
        cls,
        current_size: int,
        required_size: int,
        message_type: MessageType = MessageType.ERROR,
    ):
        """Print message when context size is insufficient.

        Shared by CLI and SDK for consistent messages.

        Args:
            current_size: Current server context size in tokens.
            required_size: Required context size in tokens.
            message_type: MessageType.WARNING for warning, MessageType.ERROR for error.
        """
        if message_type == MessageType.WARNING:
            symbol = "⚠️ "
            label = "Context size below recommended"
        else:
            symbol = "❌"
            label = "Insufficient context size"

        print("", file=sys.stderr)
        print(f"{symbol} {label}.", file=sys.stderr)
        print(
            f"   Current: {current_size} tokens, Required: {required_size} tokens",
            file=sys.stderr,
        )
        print("", file=sys.stderr)
        print("   To fix this issue:", file=sys.stderr)
        print("   1. Stop the Lemonade server (if running)", file=sys.stderr)
        print(
            f"   2. {describe_start_hint(required_size).instruction}",
            file=sys.stderr,
        )
        print("", file=sys.stderr)

    @classmethod
    def print_ceiling_message(cls, current_size: int, requested_size: int):
        """Print the message for a model already at its trained-context ceiling.

        Distinct from :meth:`print_context_message` (#2992): that message's
        remediation — stop the server, restart with a bigger ctx_size — does
        nothing here, because the shortfall is a property of the *model*
        (its GGUF's ``n_ctx_train``), not the server configuration. No
        restart, flag, or `gaia init` raises a model's trained context.
        """
        print("", file=sys.stderr)
        print(
            f"⚠️  This model's trained context is {current_size} tokens "
            f"(requested {requested_size}); that is the maximum available "
            f"regardless of configuration.",
            file=sys.stderr,
        )
        print(
            "   Use a model with a larger trained context if you need more.",
            file=sys.stderr,
        )
        print("", file=sys.stderr)

    @classmethod
    def warn_no_llm_loaded(
        cls,
        loaded_models: list,
        base_url: str,
        min_context_size: int,
        quiet: bool = False,
    ) -> None:
        """Report a Lemonade server that has no LLM loaded.

        A server running only an embedding/image/transcription model reports no
        context size at all, which must never be read as "context is fine".

        Args:
            loaded_models: ``LemonadeStatus.loaded_models`` entries.
            base_url: Server URL to name in the message.
            min_context_size: Context size GAIA requires.
            quiet: Log only; skip the stderr message.
        """
        others = ", ".join(
            m.get("model_name") or m.get("id") or "?" for m in loaded_models
        )
        loaded_desc = f"only non-LLM models loaded: {others}" if others else "no models"
        message = (
            f"Lemonade Server at {redact_url_userinfo(base_url)} has no LLM loaded ({loaded_desc}), so "
            f"GAIA cannot confirm the {min_context_size}-token context it needs and "
            f"has no model to answer with.\n"
            f"To fix: run `gaia init` to install and load {_preload_model()}, or "
            f"load an LLM yourself "
            f"({describe_start_hint(min_context_size).instruction}).\n"
            f"{lemonade_log_hint(base_url)}"
        )
        cls._log.warning(message)
        if not quiet:
            print("", file=sys.stderr)
            print(f"⚠️  {message}", file=sys.stderr)
            print("", file=sys.stderr)

    @classmethod
    def report_busy(cls, base_url: str, quiet: bool = True) -> None:
        """Say that the server is up but busy, so a caller treats it as waiting.

        Args:
            base_url: Server URL to name in the message.
            quiet: Log only; skip the stderr message.
        """
        message = (
            f"Lemonade Server at {redact_url_userinfo(base_url)} is busy: it accepted the connection "
            f"but did not answer a status check within {PROBE_TIMEOUT[1]:g}s, "
            "usually because it is loading a model for another app. Continuing; "
            "the first request waits until it is free. If it never answers, "
            "check the Lemonade server log."
        )
        cls._busy_notice = message
        cls._log.warning(message)
        if not quiet:
            print(f"⏳ {message}", file=sys.stderr, flush=True)

    @classmethod
    def busy_notice(cls) -> Optional[str]:
        """The busy message from the last ``ensure_ready``, or None if it wasn't busy."""
        return cls._busy_notice

    @classmethod
    def _wait_for_preload(cls, preload_done: threading.Event) -> None:
        """Wait for another caller's preload, saying so while it runs.

        Bounded by that preload's own load timeout: it sets *preload_done*
        when its load returns or raises.
        """
        started = time.monotonic()
        while not preload_done.wait(_PRELOAD_NOTICE_INTERVAL):
            cls._log.info(
                "Waiting for a model load another caller in this process "
                "started (%.0fs so far)",
                time.monotonic() - started,
            )

    @classmethod
    def _validate_device_requirement(cls, client, required_min_device, device):
        """Raise ``HardwareRequirementError`` if *required_min_device* isn't met.

        Resolves detected devices via ``client.get_system_info()`` and compares
        capability tiers. Raises only on a *genuine* hardware shortfall — any
        failure reaching the server (connection refused, timeout) propagates
        unchanged so the caller can treat it as "not reachable yet" rather than
        mislabelling a down server as missing hardware.
        """
        sys_info = client.get_hardware_info(first_wait=15)
        devices = sys_info.get("devices", {})
        detected = set()
        # devices may be a dict or a list; handle both. A device only counts as
        # detected when its ``available`` flag is truthy — present-but-disabled
        # hardware must not satisfy a REQUIRED_HARDWARE floor.
        if isinstance(devices, dict):
            detected = {
                name for name, info in devices.items() if _device_is_available(info)
            }
        elif isinstance(devices, list):
            if all(isinstance(x, str) for x in devices):
                detected = set(devices)
            else:
                for item in devices:
                    if isinstance(item, dict):
                        if not _device_is_available(item):
                            continue
                        # Prefer explicit device_type when available.
                        for k in ("device_type", "type", "id", "name"):
                            if k in item:
                                detected.add(str(item[k]))
                                break
        # Live Lemonade groups AMD/NVIDIA GPUs under amd_gpu/nvidia_gpu (a list),
        # and Apple Silicon uses 'metal' — none are in _DEVICE_PRIORITY's legacy
        # amd_igpu/amd_dgpu keys. Normalize any detected GPU to the generic GPU
        # tier so a present dGPU isn't rejected and forced to CPU.
        if any(_is_gpu_device_key(d) for d in detected):
            detected.add("amd_dgpu")
        # Find highest-capability detected device
        highest = None
        for dev in _DEVICE_PRIORITY:
            if dev in detected:
                highest = dev
                break
        if highest is None:
            # assume CPU-only host if nothing reported
            highest = "cpu"

        # Check capability ordering: lower index == higher capability
        req_idx = (
            _DEVICE_PRIORITY.index(required_min_device)
            if required_min_device in _DEVICE_PRIORITY
            else len(_DEVICE_PRIORITY) - 1
        )
        detected_idx = (
            _DEVICE_PRIORITY.index(highest)
            if highest in _DEVICE_PRIORITY
            else len(_DEVICE_PRIORITY) - 1
        )
        if detected_idx <= req_idx:
            cls._log.debug(f"Hardware requirement satisfied: {highest}")
        else:
            raise HardwareRequirementError(
                _format_device_error(device, required_min_device, detected)
            )

    @classmethod
    def _maybe_validate_device(
        cls, required_min_device, device, base_url, host, port, quiet
    ):
        """Validate the requested device on EVERY ensure_ready call.

        The ``_initialized`` singleton fast-path skips the full init block, so
        without this a device switch after the manager is already warm (the UI
        dropdown case) would never be checked. Memoised per tier so a passing
        device is probed at most once per process. Caller must hold ``_lock``.
        """
        if not required_min_device:
            return
        if required_min_device in cls._validated_min_devices:
            return
        try:
            if base_url:
                probe = LemonadeClient(
                    base_url=base_url, keep_alive=True, verbose=not quiet
                )
            else:
                probe = LemonadeClient(
                    host=host, port=port, keep_alive=True, verbose=not quiet
                )
            cls._validate_device_requirement(probe, required_min_device, device)
        except HardwareRequirementError:
            raise
        except Exception as e:
            # A server that's merely unreachable (connection refused / timeout)
            # is expected and soft — don't mislabel it as missing hardware; the
            # down server is surfaced by the init path (or the model load).
            # Anything else (e.g. a malformed system-info response, a bug in
            # _validate_device_requirement) is logged at WARNING so it stays
            # visible instead of silently skipping validation.
            msg = str(e)
            is_conn = (
                "Request failed:" in msg
                or "refused" in msg.lower()
                or "timeout" in msg.lower()
                or "timed out" in msg.lower()
            )
            if is_conn:
                cls._log.debug("Skipping device validation (not reachable yet): %s", e)
            else:
                cls._log.warning(
                    "Skipping device validation (unexpected probe error): %s", e
                )
            return
        cls._validated_min_devices.add(required_min_device)

    @classmethod
    def ensure_ready(
        cls,
        min_context_size: Optional[int] = None,
        quiet: bool = True,
        base_url: Optional[str] = None,
        host: Optional[str] = None,
        port: Optional[int] = None,
        required_min_device: Optional[str] = None,
        device: Optional[str] = None,
        model: Optional[str] = None,
        preload: bool = True,
    ) -> bool:
        """Ensure Lemonade server is running with sufficient context size.

        This is the main entry point for both CLI and SDK flows.
        Safe to call multiple times - validates context size on each call.
        An explicit ``min_context_size=None`` (callers threading through an
        unset config value) means "the default floor", never a crash.

        Args:
            min_context_size: Minimum context size; unset resolves the configured device and override.
            quiet: Suppress output (default: True for SDK, set False for CLI)
            base_url: Full base URL (e.g., "http://localhost:13305/api/v1").
                     If provided, host and port are parsed from it.
            host: Override host (default: from LEMONADE_BASE_URL env or localhost)
            port: Override port (default: from LEMONADE_BASE_URL env or 13305)
            required_min_device: Optional device tier required by the caller.
                If provided, Lemonade is queried at runtime via
                `LemonadeClient.get_system_info()` and the detected device
                capability is compared against `required_min_device`. NOTE:
                This method queries the running Lemonade server at runtime; it
                does NOT read or write a local `~/.gaia/` hardware config.
                The resolved `recipe` is computed and logged for debugging,
                but is NOT applied to the Lemonade server by this method.
            device: High-level device selector ('cpu', 'gpu', 'npu').
                When set, maps to the appropriate ``required_min_device``
                value.  Explicit ``required_min_device`` takes precedence.
            model: The chat model the caller will run; unset means this
                machine's default (``resolve_default_chat_model``). An idle
                server is seeded with it. A cloud model is never preloaded and
                skips the context check — it has no local window to size.
            preload: False makes an idle server a reachability check only:
                nothing is loaded or downloaded, and the manager stays
                uninitialised so the next caller seeds the model itself.

        Returns:
            True if Lemonade server is ready, False otherwise.
            Use get_base_url() to retrieve the server URL after initialization.

        Note:
            The Lemonade server must be running before calling this method.
            :func:`gaia.llm.lemonade_launcher.describe_start_hint` renders the
            platform-correct way to start it.
        """
        # Callers thread config values through verbatim — an unset (None)
        # floor means the default, never a TypeError at the ctx comparison.
        cls._busy_notice = None
        requested_ctx = min_context_size
        chat_model = model or resolve_default_chat_model()
        is_cloud = cloud_model_provider(chat_model) is not None
        own_window_of = None
        if min_context_size is None and runs_on_npu(chat_model):
            # An FLM model's window is its own; the device profile's would reload it.
            own_window_of = chat_model
            min_context_size = resolve_ctx_size(model=chat_model, base_url=base_url)
        elif min_context_size is None:
            min_context_size = resolve_ctx_size(device=device)
            if not is_cloud:
                # Never resize the model this one is about to replace.
                own_window_of = chat_model
                # The window the chat model's own load gets when memory is short.
                min_context_size = fit_ctx_to_free_memory(
                    chat_model, min_context_size, base_url
                )
        # Map high-level device selector to required_min_device when the
        # caller didn't pass an explicit required_min_device.
        if device and not required_min_device:
            required_min_device = _DEVICE_TO_MIN.get(device)
        # Parse host and port from base_url if provided
        if base_url and (host is None or port is None):
            from urllib.parse import urlparse

            parsed = urlparse(base_url)
            if host is None:
                host = parsed.hostname
            if port is None:
                port = parsed.port
        with cls._lock:
            # A preload in flight will change what the server reports, so wait
            # for it and read the state it leaves behind.
            while cls._preload_in_flight is not None:
                preload_done = cls._preload_in_flight
                cls._lock.release()
                try:
                    cls._wait_for_preload(preload_done)
                finally:
                    cls._lock.acquire()

            # Validate the requested device first — runs on every call (not just
            # first init) so a UI device switch after the manager is warm is
            # still checked. Memoised per tier, so this is at most one probe per
            # distinct device per process. Raises HardwareRequirementError when
            # the device is genuinely absent.
            cls._maybe_validate_device(
                required_min_device, device, base_url, host, port, quiet
            )

            # The cached server is gone: initialize again, which has the
            # daemon start GAIA's server on its new port.
            if (
                (cls._initialized or cls._ready_for_cloud)
                and cls._follows_gaia_lemonade
                and running_embedded_lemonade_url() is None
            ):
                cls._log.warning(
                    "GAIA's Lemonade Server at %s has stopped; starting it again",
                    cls._base_url,
                )
                cls._initialized = False
                cls._ready_for_cloud = False

            if is_cloud and (cls._initialized or cls._ready_for_cloud):
                return True

            # If already initialized, just verify context size
            if cls._initialized:
                # Already at the model's real ceiling (#2992): further
                # reload attempts would just hit the same wall, so accept
                # the capped reality instead of retrying every recheck.
                at_known_ceiling = (
                    cls._context_ceiling is not None
                    and cls._context_size >= cls._context_ceiling
                )
                # A cached ceiling is only trustworthy for the model it was
                # measured against — a long-lived process (e.g.
                # gaia.ui.server) can switch to a roomier model between
                # calls (#2992). There's no live model id here without a
                # status call, so require one periodically rather than
                # trusting the cached ceiling forever; the fall-through
                # below is itself rate-limited by _RECHECK_INTERVAL, so this
                # doesn't add an unconditional get_status() to every call.
                now = time.monotonic()
                ceiling_needs_reconfirm = (
                    at_known_ceiling
                    and now - cls._last_recheck_time >= cls._RECHECK_INTERVAL
                )
                if cls._context_size >= min_context_size or (
                    at_known_ceiling and not ceiling_needs_reconfirm
                ):
                    cls._log.debug(
                        "Lemonade already initialized with sufficient context"
                    )
                    return True
                else:
                    # Context size is below minimum — may be cached from before
                    # models were loaded.  Rate-limit re-checks: without this guard,
                    # every single chat message triggers 2 HTTP calls (/health +
                    # /models) just to re-validate context size, adding 40-200 ms of
                    # blocking overhead even for trivial replies like "cool".
                    if now - cls._last_recheck_time < cls._RECHECK_INTERVAL:
                        cls._log.debug(
                            "Skipping context re-check (%.1fs ago, interval=%.1fs)",
                            now - cls._last_recheck_time,
                            cls._RECHECK_INTERVAL,
                        )
                        return True
                    cls._last_recheck_time = now

                    # Re-check current status to see if models are loaded now
                    try:
                        if base_url:
                            client = LemonadeClient(
                                base_url=base_url,
                                keep_alive=True,
                                verbose=not quiet,
                            )
                        else:
                            client = LemonadeClient(
                                host=host,
                                port=port,
                                keep_alive=True,
                                verbose=not quiet,
                            )
                        status = client.get_status()
                        if status.busy:
                            # Says nothing about what is loaded; keep the cache.
                            cls.report_busy(client.base_url, quiet)
                            return True
                        # Defensive normalisation: some Lemonade versions can
                        # return `loaded_models: null`, which would crash the
                        # `any(...)` and `_find_loaded_llm_id` calls below.
                        if status.loaded_models is None:
                            status.loaded_models = []
                        # Update cached context size — clamped against the
                        # loaded model's real ceiling, never a bare echo of
                        # what the server reports back (#2992).
                        _raw_ctx = status.context_size or 0
                        cls._context_size = (
                            cls._honest_context_size(client, status, _raw_ctx)
                            if _raw_ctx
                            else 0
                        )

                        # Only LLM entries carry a meaningful ctx_size; an
                        # embedding, image, or transcription model says nothing
                        # about chat capacity — and neither does a gateway
                        # model, which is resident nowhere local.
                        llm_models_loaded = any(
                            is_llm_model_entry(model)
                            and not is_cloud_model_entry(model)
                            for model in (status.loaded_models or [])
                        )

                        if not llm_models_loaded:
                            # No chat model at all — say so rather than letting
                            # ctx_size==0 read as "context is fine".
                            cls.warn_no_llm_loaded(
                                status.loaded_models or [],
                                client.base_url,
                                min_context_size,
                                quiet,
                            )
                        elif cls._context_size == 0:
                            # LLM loaded but the server doesn't report ctx_size
                            # (Lemonade 10+): treat it as sufficient so the fast
                            # path is taken on subsequent calls.
                            cls._log.debug(
                                "LLM models loaded but context_size not reported by server; "
                                "assuming context is sufficient (min=%d)",
                                min_context_size,
                            )
                            cls._context_size = min_context_size
                        elif cls._context_size < min_context_size:
                            # Same wasted-reload trap as the init block below
                            # (#2992): already at the model's known ceiling,
                            # so a reload would just redo the identical load.
                            if (
                                cls._context_ceiling is not None
                                and cls._context_size >= cls._context_ceiling
                            ):
                                cls._report_capped_at_ceiling(min_context_size, quiet)
                                return True

                            if cls._try_reload_with_ctx(
                                client,
                                status,
                                min_context_size,
                                quiet,
                                cls._lock,
                                own_window_of=own_window_of,
                            ):
                                return True
                            # The reload can have failed because it just
                            # discovered the model's real ceiling (#2992) —
                            # in that case "restart with a bigger ctx_size"
                            # is wrong advice, so report the cap instead.
                            if (
                                cls._context_ceiling is not None
                                and cls._context_size >= cls._context_ceiling
                            ):
                                cls._report_capped_at_ceiling(
                                    min_context_size, quiet, already_announced=True
                                )
                                return True
                            cls._log.warning(
                                f"Lemonade running with {cls._context_size} tokens, "
                                f"but {min_context_size} requested. Restart Lemonade "
                                f"Server. "
                                f"{describe_start_hint(min_context_size).instruction}"
                            )
                            if not quiet:
                                cls.print_context_message(
                                    cls._context_size,
                                    min_context_size,
                                    MessageType.WARNING,
                                )
                    except LemonadeClientError:
                        # Auth and other client errors say the server is not
                        # usable; propagate like the first-init path below.
                        raise
                    except Exception as e:
                        # Nothing was verified: report not-ready, and re-initialize next call.
                        cls._initialized = False
                        cls._log.warning(f"Failed to re-check Lemonade status: {e}")
                        if not quiet:
                            cls.print_server_error(min_context_size)
                        return False
                    return True

            cls._log.debug(f"Initializing Lemonade (min context: {min_context_size})")

            try:
                # When base_url is provided, pass it directly to LemonadeClient
                # so it preserves the full URL (including https:// for ngrok, etc.)
                # rather than reconstructing from host/port with http://
                if base_url:
                    client = LemonadeClient(
                        base_url=base_url,
                        keep_alive=True,
                        verbose=not quiet,
                    )
                else:
                    client = LemonadeClient(
                        host=host,
                        port=port,
                        keep_alive=True,
                        verbose=not quiet,
                    )

                pinned = base_url is not None or host is not None or port is not None
                if gaia_runs_lemonade(client.base_url if pinned else None):
                    from gaia.daemon.errors import (
                        DaemonError,
                        LemonadeNotAnsweringError,
                        LemonadeStartFailedError,
                    )

                    try:
                        cls.start_embedded_if_stopped()
                    except LemonadeNotAnsweringError:
                        if not cls._wait_for_gaia_lemonade(quiet):
                            return False
                    except DaemonError as e:
                        if isinstance(e, LemonadeStartFailedError):
                            remember_engine_start_failure(e.reason)
                        cls._log.error("Could not start GAIA's Lemonade Server: %s", e)
                        if not quiet:
                            print(
                                f"❌ Could not start GAIA's Lemonade Server: {e}",
                                file=sys.stderr,
                            )
                        return False
                    # Its port is chosen at start, so re-resolve instead of
                    # keeping the stopped-state default the caller passed.
                    client = LemonadeClient(keep_alive=True, verbose=not quiet)
                    # Stopped again since: wait on the daemon, not the default port.
                    client.current_base_url()

                # Just check server status - no agent profile required
                status = client.get_status()

                if status.busy:
                    # Up but not answering: not something to start, and not
                    # ready to cache. The next caller checks again.
                    cls.report_busy(client.base_url, quiet)
                    return True

                if not status.running:
                    # GAIA manages Lemonade — a stopped server is something to
                    # start, not something to tell the user about.
                    if not cls._autostart(client, min_context_size, quiet, cls._lock):
                        return False
                    status = client.get_status()
                    if not status.running:
                        cls._log.warning(
                            "Lemonade server still not running after auto-start"
                        )
                        if not quiet:
                            cls.print_server_error(min_context_size)
                        return False

                check_lemonade_version(status.version, client.base_url)

                if is_cloud:
                    # Lemonade holds cloud keys in memory only; a fresh start has none.
                    if client._replay_cloud_key(chat_model):
                        # After the key replay: without a key it can only fail.
                        cls.learn_tool_calling(client, chat_model, key_replayed=True)
                        cls.learn_reasoning(client, chat_model, key_replayed=True)
                    cls._ready_for_cloud = True
                    cls._remember_server(client)
                    cls._log.debug(
                        "Lemonade ready at %s; not preloading a local chat "
                        "model because the chat model %r is a cloud model",
                        cls._base_url,
                        chat_model,
                    )
                    return True

                # Defensive normalisation: some Lemonade versions can return
                # `loaded_models: null` in their JSON, which would crash the
                # `any(... for model in ...)` calls below.
                if status.loaded_models is None:
                    status.loaded_models = []

                # Snapshot context size — we may overwrite it below if the
                # preload helper successfully seeds the server. Clamped
                # against the loaded model's real ceiling (#2992): a model
                # already resident from an earlier process life can report a
                # ctx_size echo that Lemonade silently capped lower, and that
                # must not be trusted just because it's already "sufficient".
                _raw_ctx = status.context_size or 0
                context_size_value = (
                    cls._honest_context_size(client, status, _raw_ctx)
                    if _raw_ctx
                    else 0
                )

                # Detect LLM-loaded state once for the branch decisions below.
                llm_models_loaded = any(
                    # A gateway model is resident nowhere local, so it must
                    # not count as "an LLM is loaded" for context-size decisions.
                    is_llm_model_entry(model) and not is_cloud_model_entry(model)
                    for model in status.loaded_models
                )

                if not preload and context_size_value == 0 and not llm_models_loaded:
                    cls._remember_server(client)
                    cls._log.info(
                        "Lemonade reachable at %s with no chat model loaded; "
                        "not loading %s (preload disabled by the caller)",
                        redact_url_userinfo(client.base_url),
                        chat_model,
                    )
                    return True

                # Idle server (no model loaded, no ctx reported): proactively
                # load the default model with the required ctx_size.  Without
                # this, the user would land on a server with a too-small
                # default ctx and be told to manually stop and restart it
                # (issue #839).  We run this BEFORE setting cls._initialized
                # so a failed preload leaves the singleton retryable instead
                # of poisoned with (initialized=True, ctx=0).
                just_preloaded = False
                if context_size_value == 0 and not llm_models_loaded:
                    # Seed the model at its own window (an explicit floor
                    # wins), so its first chat does not reload it.
                    preload_ctx = requested_ctx or resolve_ctx_size(
                        model=chat_model, base_url=client.base_url
                    )
                    context_size_value, status = cls._try_preload_with_ctx(
                        client, preload_ctx, quiet, cls._lock, model=chat_model
                    )
                    just_preloaded = True
                    # ``_try_preload_with_ctx`` already re-fetched status
                    # post-load (needed for its own honest reporting) — reuse
                    # it here instead of a second get_status() round trip.
                    if status.loaded_models is None:
                        status.loaded_models = []
                    llm_models_loaded = any(
                        is_llm_model_entry(model) and not is_cloud_model_entry(model)
                        for model in status.loaded_models
                    )

                # Cache server state for subsequent calls.  Setting
                # _initialized=True after the preload guard ensures a failed
                # preload does NOT poison the singleton: ensure_ready will
                # re-enter this block on the next call.
                cls._initialized = True
                cls._remember_server(client)
                cls._context_size = context_size_value

                cls._log.debug(
                    f"Lemonade ready at {redact_url_userinfo(cls._base_url)} "
                    f"(context: {cls._context_size} tokens)"
                )

                # Device requirement is validated up-front by
                # ``_maybe_validate_device`` (runs on every call, before this
                # init block), so there is nothing to re-check here.

                # A just-completed preload used the window GAIA chose for this
                # model, so never reload it here. Blame the model's trained
                # context only when that is what capped it.
                if (
                    just_preloaded
                    and cls._context_size > 0
                    and cls._context_size < min_context_size
                    and llm_models_loaded
                ):
                    if (
                        cls._context_ceiling is not None
                        and cls._context_size >= cls._context_ceiling
                    ):
                        cls._report_capped_at_ceiling(min_context_size, quiet)
                    else:
                        cls._log.info(
                            "%s loaded with the %d-token window GAIA chose for "
                            "it, below the device profile's %d; settings or free "
                            "memory set that window, not the model's limit.",
                            chat_model,
                            cls._context_size,
                            min_context_size,
                        )
                    return True

                # Only warn if:
                # 1. Context size is non-zero (0 means no model loaded or model still loading)
                # 2. Context size is less than required
                # 3. LLM models are loaded (SD models don't have context size)
                if (
                    not just_preloaded
                    and cls._context_size > 0
                    and cls._context_size < min_context_size
                    and llm_models_loaded
                ):
                    # ``_honest_context_size`` above already resolved this
                    # model's ceiling against the same ``status`` a reload
                    # attempt would use — if we're already sitting at it, a
                    # reload can't raise the effective context. Skip the
                    # (real, blocking) model reload entirely rather than
                    # doing one that is guaranteed to reproduce the exact
                    # same result (#2992): every ``gaia <cmd>`` invocation is
                    # a fresh process, so an unconditional reload here would
                    # fire on every single command, not just once.
                    at_known_ceiling = (
                        cls._context_ceiling is not None
                        and cls._context_size >= cls._context_ceiling
                    )
                    if at_known_ceiling:
                        cls._report_capped_at_ceiling(min_context_size, quiet)
                        return True

                    if cls._try_reload_with_ctx(
                        client,
                        status,
                        min_context_size,
                        quiet,
                        cls._lock,
                        own_window_of=own_window_of,
                    ):
                        return True
                    # As above (#2992): a reload that failed because it just
                    # discovered the model's real ceiling should report the
                    # cap, not tell the user to restart the server.
                    if (
                        cls._context_ceiling is not None
                        and cls._context_size >= cls._context_ceiling
                    ):
                        cls._report_capped_at_ceiling(
                            min_context_size, quiet, already_announced=True
                        )
                        return True
                    cls._log.warning(
                        f"Context size {cls._context_size} is less than "
                        f"requested {min_context_size}. Some features may not work correctly."
                    )
                    if not quiet:
                        cls.print_context_message(
                            cls._context_size, min_context_size, MessageType.WARNING
                        )
                    return True

                return True

            except (LemonadeClientError, HardwareRequirementError):
                # Actionable errors - propagate so callers see the cause and
                # can handle/report it (no silent fallbacks).
                raise
            except Exception as e:
                cls._log.warning(f"Failed to initialize Lemonade: {e}")
                if not quiet:
                    cls.print_server_error(min_context_size)
                return False

    @staticmethod
    def _find_loaded_llm_id(status: "LemonadeStatus") -> Optional[str]:
        """The model id of the first loaded local LLM, or None."""
        llm_models = [
            m
            for m in status.loaded_models
            if is_llm_model_entry(m) and not is_cloud_model_entry(m)
        ]
        if not llm_models:
            return None
        return llm_models[0].get("model_name") or llm_models[0].get("id") or None

    @classmethod
    def _honest_context_size(
        cls, client: "LemonadeClient", status: "LemonadeStatus", reported_ctx: int
    ) -> int:
        """Clamp `reported_ctx` (a `/health` config echo) against the loaded
        model's real `max_context_window` ceiling, if discoverable (#2992).

        Lemonade can report a model loaded with the ctx_size that was
        *requested* even when it silently capped the actual window lower —
        this closes that gap for every code path that reads
        ``status.context_size`` and is tempted to trust it outright,
        including the "already sufficient, no reload needed" fast paths that
        a reload-triggered clamp alone would never reach.
        """
        model_id = cls._find_loaded_llm_id(status)
        if not model_id:
            return reported_ctx
        ceiling = client.get_model_max_context_window(model_id, status=status)
        if ceiling:
            cls._context_ceiling = ceiling
            cls._context_ceiling_model = model_id
        honest_ctx = resolve_effective_ctx_size(reported_ctx, ceiling)
        if honest_ctx < reported_ctx:
            cls._log.warning(
                "%s reports ctx_size=%d, but its trained context ceiling is "
                "%d tokens; using the real value.",
                model_id,
                reported_ctx,
                ceiling,
            )
        return honest_ctx

    @classmethod
    def _report_capped_at_ceiling(
        cls,
        min_context_size: int,
        quiet: bool,
        already_announced: bool = False,
    ) -> None:
        """Tell the truth once about a model already at its real ceiling.

        Shared by every call site that finds ``cls._context_size`` pinned at
        ``cls._context_ceiling`` below ``min_context_size`` (#2992) — a
        reload can't raise a value already at the model's trained-context
        ceiling, so none of these call sites should attempt one.

        Args:
            already_announced: True when the caller already printed the
                ceiling message itself (e.g. ``_try_reload_with_ctx`` on the
                reload attempt that just discovered the ceiling) — skips the
                user-facing print to avoid showing it twice, but still logs.
        """
        cls._log.warning(
            f"Lemonade running with {cls._context_size} tokens, capped by "
            f"the model's trained context (requested {min_context_size})."
        )
        if not quiet and not already_announced:
            cls.print_ceiling_message(cls._context_size, min_context_size)

    @classmethod
    def learn_tool_calling(
        cls, client: "LemonadeClient", model: str, key_replayed: bool = False
    ) -> None:
        """Probe a cloud model's native tool calling once, when nothing says.

        A failed or inconclusive probe is logged and remembered for
        ``PROBE_RETRY_AFTER_S``, so a down gateway is not probed again at every
        start; until a probe succeeds the model runs on the in-text tool format.
        """
        from gaia.llm.lemonade_client import (
            PROBE_RETRY_AFTER_S,
            ToolCallingProbeStopped,
            cloud_model_info,
            learned_tool_calling,
            probe_cloud_tool_calling,
            probe_recently_failed,
            record_probe_failure,
        )

        info = cloud_model_info(model)
        if (
            info is None
            or info.get("tool_calling")
            or learned_tool_calling(model) is not None
        ):
            return
        retry_in = f"{PROBE_RETRY_AFTER_S // 60} minutes"
        if probe_recently_failed(model):
            if model not in cls._probe_skip_reported:
                cls._probe_skip_reported.add(model)
                cls._log.warning(
                    "The native tool-calling probe for %s failed within the last "
                    "%s; it runs on the in-text tool format until the next try. "
                    "Remove it from tool_calling_probe_failures in "
                    "~/.gaia/gateway.json to probe it now.",
                    model,
                    retry_in,
                )
            return
        # A restarted server has no key until it is replayed, and a keyless
        # probe can only fail; that is not the model's answer.
        if not key_replayed and not client._replay_cloud_key(model):
            cls._log.warning(
                "Skipped the native tool-calling probe for %s: its cloud provider "
                "has no usable key on this server yet.",
                model,
            )
            return
        try:
            supported = probe_cloud_tool_calling(client, model)
        except ToolCallingProbeStopped as e:
            cls._log.info("%s; it is probed again at the next start.", e)
            return
        except LemonadeClientError as e:
            record_probe_failure(model)
            cls._log.warning(
                "Could not probe native tool calling for %s (%s); it runs on the "
                "in-text tool format, and the probe is retried in %s.",
                model,
                e,
                retry_in,
            )
            return
        if supported is None:
            record_probe_failure(model)
            cls._log.warning(
                "The native tool-calling probe for %s was inconclusive; it runs "
                "on the in-text tool format, and the probe is retried in %s.",
                model,
                retry_in,
            )

    @classmethod
    def learn_reasoning(
        cls, client: "LemonadeClient", model: str, key_replayed: bool = False
    ) -> None:
        """Probe once whether a cloud model reasons when sent ``reasoning_effort``.

        Runs only when ``cloud_reasoning_effort`` is not ``off``. Until a probe
        says yes the model is sent no effort and runs in its provider's default
        mode. A failed or inconclusive probe is logged and not repeated for
        ``PROBE_RETRY_AFTER_S``.
        """
        from gaia.config import GaiaConfig
        from gaia.llm.lemonade_client import (
            PROBE_RETRY_AFTER_S,
            CloudProbeStopped,
            cloud_model_info,
            learned_reasoning,
            probe_cloud_reasoning,
            reasoning_probe_recently_failed,
            record_reasoning_probe_failure,
        )

        if cloud_model_info(model) is None or learned_reasoning(model) is not None:
            return
        effort = GaiaConfig.load().cloud_reasoning_effort
        if effort == "off":
            return
        retry_in = f"{PROBE_RETRY_AFTER_S // 60} minutes"
        if reasoning_probe_recently_failed(model):
            if ("reasoning", model) not in cls._probe_skip_reported:
                cls._probe_skip_reported.add(("reasoning", model))
                cls._log.warning(
                    "The reasoning probe for %s failed within the last %s; it "
                    "runs without reasoning_effort until the next try. Remove it "
                    "from reasoning_probe_failures in ~/.gaia/gateway.json to "
                    "probe it now.",
                    model,
                    retry_in,
                )
            return
        if not key_replayed and not client._replay_cloud_key(model):
            cls._log.warning(
                "Skipped the reasoning probe for %s: its cloud provider has no "
                "usable key on this server yet.",
                model,
            )
            return
        try:
            supported = probe_cloud_reasoning(client, model, effort)
        except CloudProbeStopped as e:
            cls._log.info("%s; it is probed again at the next start.", e)
            return
        except LemonadeClientError as e:
            record_reasoning_probe_failure(model)
            cls._log.warning(
                "Could not probe reasoning for %s (%s); it runs without "
                "reasoning_effort, and the probe is retried in %s.",
                model,
                e,
                retry_in,
            )
            return
        if supported is None:
            record_reasoning_probe_failure(model)
            cls._log.warning(
                "The reasoning probe for %s was inconclusive; it runs without "
                "reasoning_effort, and the probe is retried in %s.",
                model,
                retry_in,
            )

    @classmethod
    def _autostart(
        cls,
        client: "LemonadeClient",
        min_context_size: int,
        quiet: bool,
        lock: "threading.Lock",
    ) -> bool:
        """Start Lemonade Server for a caller who found it down.

        The work belongs to the daemon, which owns the process — this asks it
        (:func:`gaia.llm.lemonade_service.ensure_lemonade_running`) rather than
        spawning anything, so a CLI and a UI starting at the same moment cannot
        produce two servers.

        Returns True when a server is answering afterwards. Returns False after
        printing and logging the actionable reason it could not be started —
        ``ensure_ready``'s contract is a bool, so the failure is surfaced in
        full rather than raised past callers that cannot handle it.

        Releases *lock* for the duration: a cold start takes tens of seconds and
        must not stall status pollers or concurrent ``ensure_ready`` callers.
        Mirrors the lock discipline of :meth:`_try_preload_with_ctx`.
        """
        from gaia.llm.lemonade_service import (
            LemonadeStartError,
            ensure_lemonade_running,
        )

        cls._log.info(
            "Lemonade server is not running at %s — starting it",
            redact_url_userinfo(client.base_url),
        )
        if not quiet:
            print(
                "\n⏳ Lemonade Server is not running — starting it...",
                flush=True,
            )

        lock.release()
        try:
            result = ensure_lemonade_running(
                ctx_size=min_context_size, base_url=client.base_url
            )
        except LemonadeStartError as e:
            cls._log.error("Could not start the local model server: %s", e)
            if not quiet:
                print(
                    f"\n❌ {surface_wording(str(e), 'cli')}",
                    file=sys.stderr,
                    flush=True,
                )
            return False
        finally:
            lock.acquire()

        if not quiet and result.started:
            print(
                f"✅ Lemonade Server is up at {redact_url_userinfo(result.base_url)} "
                f"({result.waited_seconds:.0f}s).",
                flush=True,
            )
        return True

    @classmethod
    def _try_preload_with_ctx(
        cls,
        client: "LemonadeClient",
        min_context_size: int,
        quiet: bool,
        lock: "threading.Lock",
        model: Optional[str] = None,
    ) -> Tuple[int, "LemonadeStatus"]:
        """Load *model* (default: this machine's default local LLM) with the
        required ctx_size on an idle server.

        Closes the gap left by `_try_reload_with_ctx`, which only handles the
        "model already loaded with too-small ctx" path.  When the server is
        running but idle (no model loaded, no ctx reported), this helper
        proactively seeds it so the user does not see the "restart with a
        bigger context" message at all (issue #839).

        Releases `lock` for the duration of the blocking `load_model` call —
        important because `auto_download=True` means a first-run user pays a
        full model-download window (potentially minutes), and we must not
        block other threads (status pollers) for that long.  Parallel
        `ensure_ready` callers wait on `_preload_in_flight` rather than
        sending a second /load.  Mirrors the lock discipline of
        `_try_reload_with_ctx`.

        Returns:
            A ``(ctx_size, status)`` pair: the ctx_size actually in force
            after the load (#2992) — `min_context_size` clamped to the
            model's Lemonade-reported `max_context_window` ceiling when
            known, so callers cache and report the real window instead of
            echoing back the request — and the post-load status, so the
            caller doesn't pay for a second `get_status()` round trip.

        Raises:
            LemonadeClientError: if `load_model` fails. Carries an actionable
                message (Lemonade / ctx_size= / the platform's real start
                command) so the user can recover manually if the auto-preload
                cannot.
        """
        model = model or _preload_model()
        # Proactive clamp (#2992): a model already downloaded from a prior
        # run has its ceiling in the catalog before we ever call /load, so
        # request the real value up front instead of relying on Lemonade's
        # own internal cap (which loads fine but keeps echoing the
        # over-large request back in status).
        ceiling = client.get_model_max_context_window(model)
        requested_ctx = resolve_effective_ctx_size(min_context_size, ceiling)
        if ceiling is None:
            cls._log.warning(
                "Lemonade reported no max_context_window for %s (metadata "
                "not yet resolved); proceeding with ctx_size=%d — the "
                "effective window may be capped lower once loaded.",
                model,
                min_context_size,
            )
        elif requested_ctx < min_context_size:
            cls._log.warning(
                "%s's trained context caps at %d tokens; requested %d, "
                "loading at %d instead.",
                model,
                ceiling,
                min_context_size,
                requested_ctx,
            )

        cls._log.info(
            "Preloading '%s' with ctx_size=%d on idle Lemonade server",
            model,
            requested_ctx,
        )
        if not quiet:
            print(
                f"\n⏳ Loading {model} with ctx_size={requested_ctx} "
                f"tokens. This may take a moment (first run downloads the model)...",
                flush=True,
            )

        # Release the lock for the duration of the blocking call so
        # concurrent callers and status-pollers are not stalled.  The
        # `finally` block re-acquires before any exception propagates back
        # up to the surrounding `with cls._lock:` context manager.
        preload_done = threading.Event()
        cls._preload_in_flight = preload_done
        lock.release()
        try:
            client.load_model(
                model,
                ctx_size=requested_ctx,
                prompt=False,
                auto_download=True,
            )
        except (InsufficientMemoryError, LemonadeAuthError):
            # Each names its own remedy (memory, the server's key); a restart would not help.
            raise
        except Exception as e:
            raise LemonadeClientError(
                f"Failed to preload Lemonade model {model!r} with "
                f"ctx_size={requested_ctx} on idle server at "
                f"{redact_url_userinfo(client.base_url)}: {e}\n"
                f"To recover manually: stop the running server, then restart it "
                f"({describe_start_hint(requested_ctx).instruction}) and "
                f"re-run your GAIA command.\n"
                f"{lemonade_log_hint(client.base_url)}"
            ) from e
        finally:
            lock.acquire()
            cls._preload_in_flight = None
            preload_done.set()

        # Honest post-load report (#2992): loading resolves the model's
        # metadata, so a ceiling unknown before download (the common
        # first-run case) may now be known — re-check rather than trust the
        # pre-load guess.
        final_status = client.get_status()
        final_ceiling = (
            client.get_model_max_context_window(model, status=final_status) or ceiling
        )
        effective_ctx = resolve_effective_ctx_size(requested_ctx, final_ceiling)
        if final_ceiling:
            cls._context_ceiling = final_ceiling
            cls._context_ceiling_model = model

        if not quiet:
            if effective_ctx < min_context_size:
                print(
                    f"⚠️  Loaded {model} with ctx_size={effective_ctx} "
                    f"tokens (requested {min_context_size}; the model's trained "
                    f"context caps it at {effective_ctx}).",
                    flush=True,
                )
            else:
                print(
                    f"✅ Loaded {model} with ctx_size={effective_ctx}.",
                    flush=True,
                )
        return effective_ctx, final_status

    @classmethod
    def _try_reload_with_ctx(
        cls,
        client: "LemonadeClient",
        status,
        min_context_size: int,
        quiet: bool,
        lock: "threading.Lock",
        own_window_of: Optional[str] = None,
    ) -> bool:
        """Attempt to reload the current LLM model with a larger context size.

        Temporarily releases `lock` during the blocking load_model() call so
        other threads are not stalled for the duration of the reload.

        Returns True if reload succeeded and context is now sufficient.
        """
        # Same predicate get_status() uses for context_size — one source of
        # truth. A gateway-routed model has no local weights and no context to
        # pin — its window is whatever the gateway serves. Reloading one is a
        # no-op that reports back the default 4096 and then tells the user to
        # restart Lemonade over a size it does not control.
        llm_models = [
            m
            for m in status.loaded_models
            if is_llm_model_entry(m) and not is_cloud_model_entry(m)
        ]
        if not llm_models:
            return False

        model_id = llm_models[0].get("model_name") or llm_models[0].get("id", "")
        if not model_id:
            return False
        if own_window_of and not _model_ids_match(model_id, own_window_of):
            # The window is the incoming model's; its load replaces this one.
            return True

        from gaia.llm.lemonade_choice import is_users_server

        if is_users_server(client.base_url):
            # "Use mine": the owner picked this window; a reload would evict their load.
            message = (
                f"'{model_id}' is loaded on your Lemonade Server at "
                f"{cls._context_size} tokens; GAIA asks for {min_context_size} "
                "but does not reload models on your server. Long chats may not "
                "fit: reload it there with a larger ctx_size if they don't."
            )
            cls._log.warning(message)
            if not quiet:
                print(f"\n⚠️  {message}", file=sys.stderr, flush=True)
            return True

        # Proactive clamp (#2992): the model is already loaded, so its
        # catalog entry (and often ``status`` itself) already carries its
        # real ceiling — request that instead of relying on Lemonade's
        # internal cap-and-echo.
        ceiling = client.get_model_max_context_window(model_id, status=status)
        requested_ctx = resolve_effective_ctx_size(min_context_size, ceiling)
        if ceiling is None:
            cls._log.warning(
                "Lemonade reported no max_context_window for %s (metadata "
                "not yet resolved); proceeding with ctx_size=%d — the "
                "effective window may be capped lower once reloaded.",
                model_id,
                min_context_size,
            )
        elif requested_ctx < min_context_size:
            cls._log.warning(
                "%s's trained context caps at %d tokens; requested %d, "
                "reloading at %d instead.",
                model_id,
                ceiling,
                min_context_size,
                requested_ctx,
            )

        reload_key = (model_id, requested_ctx)
        attempts, last_reported, last_time = cls._unverified_reloads.get(
            reload_key, (0, 0, 0.0)
        )
        if attempts >= cls._MAX_UNVERIFIED_RELOADS:
            waited = time.monotonic() - last_time
            if waited >= cls._UNVERIFIED_RELOAD_RETRY_AFTER:
                attempts = cls._MAX_UNVERIFIED_RELOADS - 1
        if attempts >= cls._MAX_UNVERIFIED_RELOADS:
            raise ContextReloadUnverifiedError(
                cls._unverified_reload_message(
                    client.base_url,
                    model_id,
                    requested_ctx,
                    last_reported,
                    min_context_size,
                    attempts,
                )
            )

        cls._log.info(
            f"Auto-reloading '{model_id}' with ctx_size={requested_ctx} "
            f"(was {cls._context_size})"
        )
        if not quiet:
            print(
                f"\n⏳ Reloading model with ctx_size={requested_ctx} tokens "
                f"(was {cls._context_size}). This may take a moment...",
                file=sys.stderr,
                flush=True,
            )

        # Release the lock for the duration of the blocking model reload so
        # other threads (e.g. status polling) are not stalled.
        lock.release()
        try:
            client.load_model(model_id, ctx_size=requested_ctx, prompt=False)
            # Re-check what the server actually has in force. ``context_size``
            # is a config echo of the request (``recipe_options.ctx_size``),
            # not a measurement — clamp it against the model's real ceiling
            # (now resolvable, since loading forces Lemonade to read the
            # GGUF metadata) so the cached/reported value is honest (#2992).
            new_status = client.get_status()
            if not any(
                _model_ids_match(m.get("model_name") or m.get("id"), model_id)
                for m in new_status.loaded_models or []
            ):
                raise LoadedModelMissingError(
                    f"Lemonade at {redact_url_userinfo(client.base_url)} accepted the load of "
                    f"{model_id} at ctx_size={requested_ctx}, but its /health "
                    f"no longer lists {model_id}, so its context window is "
                    f"unknown. Another load may have evicted it. "
                    f"{lemonade_log_hint(client.base_url)}"
                )
            reported_ctx = loaded_ctx_size(new_status.loaded_models, model_id) or 0
            new_ceiling = (
                client.get_model_max_context_window(model_id, status=new_status)
                or ceiling
            )
            effective_ctx = resolve_effective_ctx_size(
                reported_ctx or requested_ctx, new_ceiling
            )
            if new_ceiling:
                cls._context_ceiling = new_ceiling
                cls._context_ceiling_model = model_id
            cls._context_size = effective_ctx
            success = effective_ctx >= min_context_size
            if success:
                cls._unverified_reloads.pop(reload_key, None)
                cls._log.info(
                    f"Model reloaded successfully with ctx_size={effective_ctx}"
                )
                if not quiet:
                    print(f"✅ Context size updated to {effective_ctx} tokens.")
            elif new_ceiling:
                cls._log.warning(
                    "ctx_size after reload: effective=%d (need %d), capped by "
                    "%s's trained context ceiling of %d.",
                    effective_ctx,
                    min_context_size,
                    model_id,
                    new_ceiling,
                )
                if not quiet:
                    print(
                        f"⚠️  Context size updated to {effective_ctx} tokens "
                        f"(requested {min_context_size}; capped by the model's "
                        f"trained context of {new_ceiling})."
                    )
            else:
                # No ceiling explains the shortfall, so nothing else stops the
                # recheck reloading again; count it and stop at the bound.
                attempts += 1
                cls._unverified_reloads[reload_key] = (
                    attempts,
                    reported_ctx,
                    time.monotonic(),
                )
                message = cls._unverified_reload_message(
                    client.base_url,
                    model_id,
                    requested_ctx,
                    reported_ctx,
                    min_context_size,
                    attempts,
                )
                if attempts >= cls._MAX_UNVERIFIED_RELOADS:
                    raise ContextReloadUnverifiedError(message)
                cls._log.warning(message)
            return success
        except (LoadedModelMissingError, ContextReloadUnverifiedError):
            raise
        except Exception as e:
            cls._log.warning(f"Auto-reload failed: {e}")
            return False
        finally:
            # Re-acquire before returning to the `with cls._lock:` block.
            lock.acquire()

    @staticmethod
    def _unverified_reload_message(
        base_url: str,
        model_id: str,
        requested_ctx: int,
        reported_ctx: int,
        min_context_size: int,
        attempts: int,
    ) -> str:
        return (
            f"Lemonade at {redact_url_userinfo(base_url)} was asked to load {model_id} with "
            f"ctx_size={requested_ctx}, but reports a {reported_ctx}-token "
            f"window after {attempts} reload(s); GAIA needs {min_context_size}. "
            "Free memory by closing other models or apps, or lower the context "
            "size in Settings > Models; GAIA tries the reload again after about "
            f"a minute. {lemonade_log_hint(base_url)}"
        )

    @classmethod
    def is_initialized(cls) -> bool:
        """Check if Lemonade has been initialized."""
        return cls._initialized

    @classmethod
    def _remember_server(cls, client: LemonadeClient) -> None:
        remember_engine_start_failure(None)
        cls._base_url = client.base_url
        cls._follows_gaia_lemonade = client.follows_gaia_lemonade is True

    @classmethod
    def get_base_url(cls) -> Optional[str]:
        """Get the base URL if initialized.

        GAIA's own server is followed to the port the daemon last restarted it
        on; a URL the caller configured is returned as recorded.
        """
        if cls._follows_gaia_lemonade:
            current = running_embedded_lemonade_url()
            if current is not None and current != cls._base_url:
                cls._log.info(
                    "GAIA's Lemonade Server moved from %s to %s; following it",
                    cls._base_url,
                    current,
                )
                cls._base_url = current
        return cls._base_url

    @classmethod
    def get_context_size(cls) -> int:
        """Get the current context size."""
        return cls._context_size

    @classmethod
    def reset(cls):
        """Reset initialization state.

        Primarily used for testing to allow re-initialization.
        """
        with cls._lock:
            cls._initialized = False
            cls._ready_for_cloud = False
            cls._busy_notice = None
            cls._base_url = None
            cls._follows_gaia_lemonade = False
            cls._context_size = 0
            cls._context_ceiling = None
            cls._context_ceiling_model = None
            cls._last_recheck_time = 0.0
            cls._unverified_reloads = {}
            cls._validated_min_devices = set()
            # Signal before dropping it: waiters hold their own reference, and
            # the preload that would have set it is gone.
            if cls._preload_in_flight is not None:
                cls._preload_in_flight.set()
                cls._preload_in_flight = None
            cls._log.debug("LemonadeManager state reset")
