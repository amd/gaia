# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which models setup downloads, which the user skipped, and why each matters.

Shared by ``gaia init``, ``gaia init --plan`` (the TUI) and the Agent UI's
setup and Settings screens, so all three describe a model, a skip, a fit and a
disk shortfall in the same words and numbers. Nothing here downloads a model.
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from gaia.disk_full import DISK_FULL, says_disk_full
from gaia.logger import get_logger

log = get_logger(__name__)

ROLE_CHAT = "chat"
ROLE_VISION = "vision"
ROLE_EMBEDDING = "embedding"
ROLE_SPEECH = "speech"
ROLE_VOICE = "voice"
ROLE_IMAGE_CREATION = "image_creation"

_PURPOSE = {
    ROLE_CHAT: "Answers your messages and runs GAIA's tools",
    ROLE_VISION: "Reads images and screenshots",
    ROLE_EMBEDDING: "Searches your documents and remembers things",
    ROLE_SPEECH: "Turns speech and recordings into text",
    ROLE_VOICE: "Reads answers aloud",
    ROLE_IMAGE_CREATION: "Creates pictures from a description",
}

#: Optional models setup offers, off by default. A test pins them to the audio
#: and image defaults, which import heavy packages this module must not.
OPTIONAL_MODELS = {
    "Whisper-Large-v3-Turbo": ROLE_SPEECH,
    "kokoro-v1": ROLE_VOICE,
    "SDXL-Turbo": ROLE_IMAGE_CREATION,
}

#: Vision-only models the user can pick besides a chat model that reads images.
VISION_ONLY_MODELS = ("Qwen3-VL-4B-Instruct-GGUF",)

#: How long an opted-in "keep trying" waits out a dropped connection.
KEEP_TRYING_S = 120
_RETRY_PAUSE_S = 5.0


class RetryBudget:
    """One ``--keep-trying`` window shared by a run's downloads.

    It opens at the first dropped connection, so a network that stays down
    costs the run *seconds* once, not once per model.
    """

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.deadline: Optional[float] = None


#: Lemonade model labels that never make a chat model.
NON_CHAT_LABELS = frozenset(
    {
        "embeddings",
        "embedding",
        "image",
        "reranker",
        "reranking",
        "audio",
        "tts",
        "stt",
        "transcription",
        "realtime-transcription",
        "classification",
        "video",
        "image-to-video",
        "3d",
        "audio-generation",
        "voice-design",
        "upscaling",
    }
)
_NETWORK_RE = re.compile(
    r"connection|connect|timed out|timeout|network|reset by peer|"
    r"temporarily unavailable|name resolution|unreachable|remote end closed|"
    r"curl error|resolve host|\bssl\b|certificate|\bproxy\b|service unavailable",
    re.IGNORECASE,
)
# Reads as "can't reach the server" but waiting never clears it.
_PERMANENT_NETWORK_RE = re.compile(
    r"\bssl\b|certificate|\bproxy\b|unsupported protocol", re.IGNORECASE
)
# Windows' 260-character path limit; retrying can never get past it.
_PATH_TOO_LONG_RE = re.compile(
    r"filename or extension is too long|winerror 206", re.IGNORECASE
)


class NeedsAcknowledgement(Exception):
    """A choice that may not work out; the caller confirms or picks again.

    ``detail`` is the JSON body shown to the user: ``code``, ``message``, the
    numbers behind it, and ``acknowledge``, the field that confirms it.
    """

    def __init__(self, detail: Dict[str, Any]):
        super().__init__(detail["message"])
        self.detail = detail


def ids_match(a: Optional[str], b: Optional[str]) -> bool:
    from gaia.llm.lemonade_client import _model_ids_match

    return _model_ids_match(a, b)


def is_chat_catalog_entry(entry: Dict[str, Any], *, experimental: bool) -> bool:
    """True for a Lemonade ``/models`` entry that can be the chat model.

    One on an engine GAIA hasn't tested passes only when *experimental*.
    """
    from gaia.llm.backend_support import recipe_untested

    labels = {str(label).lower() for label in entry.get("labels") or []}
    if recipe_untested(entry) and not experimental:
        return False
    # A collection routes to other models; it is never one itself.
    if str(entry.get("recipe") or "").startswith("collection."):
        return False
    if "embed" in str(entry.get("id") or "").lower():
        return False
    # ``chat`` wins: FLM omni models are labeled both ``chat`` and ``audio``.
    return "chat" in labels or not labels & NON_CHAT_LABELS


def withheld_npu_build(model_id: str, chosen: Iterable[str]) -> bool:
    """True for an NPU build no list offers: not one of ``NPU_OFFERED_MODELS``
    and not in *chosen*, the models the user already picked or added."""
    from gaia.llm.lemonade_client import NPU_OFFERED_MODELS, runs_on_npu

    return runs_on_npu(model_id) and not any(
        ids_match(model_id, m) for m in (*NPU_OFFERED_MODELS, *chosen)
    )


def roles_for(model_id: str, chat_model: Optional[str]) -> List[str]:
    """What *model_id* does in this setup: chat, vision, embedding."""
    from gaia.installer.init_command import is_embedding_model_id
    from gaia.llm.lemonade_client import DEFAULT_MODEL_NAME

    if is_embedding_model_id(model_id):
        return [ROLE_EMBEDDING]
    optional = optional_role(model_id)
    if optional:
        return [optional]
    roles = []
    if chat_model and ids_match(model_id, chat_model):
        roles.append(ROLE_CHAT)
    if ids_match(model_id, DEFAULT_MODEL_NAME) or is_vision_only(model_id):
        roles.append(ROLE_VISION)
    return roles or [ROLE_CHAT]


def optional_role(model_id: str) -> Optional[str]:
    """Speech, voice or image creation for one of :data:`OPTIONAL_MODELS`."""
    return next((r for m, r in OPTIONAL_MODELS.items() if ids_match(model_id, m)), None)


def withheld_reason(model_id: str) -> Optional[str]:
    """Why setup doesn't offer *model_id* on this PC, or None when it does.

    Only the read-aloud voice is withheld, where GAIA hasn't proven it.
    """
    if optional_role(model_id) != ROLE_VOICE:
        return None
    from gaia.config import speech_output_unproven_reason

    return speech_output_unproven_reason()


def is_vision_only(model_id: str) -> bool:
    return any(ids_match(model_id, m) for m in VISION_ONLY_MODELS)


def support_label(model_id: str) -> Optional[str]:
    """``verified`` for a model GAIA's evals cover, ``untested`` for any other
    chat or vision model, None for an optional model, which has no such label."""
    from gaia.llm.lemonade_client import VERIFIED_MODELS

    if optional_role(model_id):
        return None
    verified = any(ids_match(model_id, m) for m in VERIFIED_MODELS)
    return "verified" if verified else "untested"


def reads_images(model_id: str) -> bool:
    """Whether GAIA reads images with *model_id* itself, so no second model loads."""
    from gaia.llm.lemonade_client import VISION_CHAT_MODELS

    return any(ids_match(model_id, m) for m in VISION_CHAT_MODELS)


def creates_images(model_id: str) -> bool:
    """Whether automatic features include creating pictures on *model_id*."""
    from gaia import harness_modes

    return "pictures" not in harness_modes.auto_parts_off(model_id)


def reads_mail(model_id: str) -> bool:
    """Whether automatic features include email on *model_id*."""
    from gaia import harness_modes

    return "email" not in harness_modes.auto_parts_off(model_id)


def purpose(roles: Iterable[str]) -> str:
    return "; ".join(_PURPOSE[r] for r in roles)


def if_skipped(model_id: str, roles: Iterable[str]) -> Optional[str]:
    """What stops working without *model_id*, in plain words."""
    roles = list(roles)
    lost = []
    if ROLE_CHAT in roles:
        lost.append(
            "GAIA has no local chat model, so pick another one or a cloud provider"
        )
    if ROLE_VISION in roles:
        lost.append("GAIA can't read images or screenshots")
    if ROLE_EMBEDDING in roles:
        lost.append("GAIA can't search your documents or remember things")
    if not lost:
        return None
    return (
        f"Without {model_id}, {' and '.join(lost)}. Download it later in "
        f"Settings or with `gaia init --download-model {model_id}`."
    )


# ── the skip list ──────────────────────────────────────────────────────────


def skipped_models() -> List[str]:
    from gaia.config import GaiaConfig

    return list(GaiaConfig.load().skipped_models)


def saved_chat_models() -> List[str]:
    """``default_model`` and ``last_model``: chosen already, so always listed."""
    from gaia.config import GaiaConfig

    config = GaiaConfig.load()
    return [m for m in (config.default_model, config.last_model) if m]


def is_skipped(model_id: str, skipped: Iterable[str]) -> bool:
    return any(ids_match(model_id, s) for s in skipped)


def embedder_available(
    client,
    selected: Optional[Iterable[str]] = None,
    *,
    installed: Optional[bool] = None,
) -> bool:
    """Will the default search model be on disk after setup?

    Skipping a download leaves installed copies usable by the sidecar.
    *selected* includes any unsaved changes being previewed.
    *installed* reuses a catalog the caller has already read.
    """
    from gaia.llm.lemonade_client import DEFAULT_EMBEDDING_MODEL

    pending = (
        any(ids_match(m, DEFAULT_EMBEDDING_MODEL) for m in selected)
        if selected is not None
        else not is_skipped(DEFAULT_EMBEDDING_MODEL, skipped_models())
    )
    if installed is not None:
        return pending or installed
    return pending or bool(
        client and client.check_model_available(DEFAULT_EMBEDDING_MODEL)
    )


def split_skipped(model_ids, skipped) -> Tuple[List[str], List[str]]:
    """``(kept, dropped)``: *model_ids* without, and with, the user's skips."""
    kept = [m for m in model_ids if not is_skipped(m, skipped)]
    dropped = [m for m in model_ids if is_skipped(m, skipped)]
    return kept, dropped


def set_skipped(model_id: str, skipped: bool) -> List[str]:
    """Add *model_id* to, or take it off, ``skipped_models``; returns the list."""
    from gaia.config import GaiaConfig

    def mutate(doc: dict) -> None:
        current = [m for m in doc.get("skipped_models") or [] if isinstance(m, str)]
        current = [m for m in current if not ids_match(m, model_id)]
        if skipped:
            current.append(model_id)
        doc["skipped_models"] = current

    return list(GaiaConfig.edit_doc(mutate).skipped_models)


# ── fit and disk ───────────────────────────────────────────────────────────


def download_size_gb(model_id: str, lemonade_size: Any) -> Optional[float]:
    """The size to show for *model_id*: GAIA's own figure, else Lemonade's catalog size.

    Lemonade lists GiB, so one model would read 21.7 in one place and 23.3 in another.
    """
    from gaia.llm.lemonade_client import find_model_requirement

    requirement = find_model_requirement(model_id)
    if requirement is not None and requirement.size_gb:
        return requirement.size_gb
    if isinstance(lemonade_size, (int, float)) and not isinstance(lemonade_size, bool):
        return float(lemonade_size)
    return None


def to_decimal_gb(model_fit_gb: float) -> float:
    """A model_fit memory figure (Lemonade's GiB) in decimal GB, as the plan reports it.

    A need and the memory it is judged against both come from model_fit in
    the same unit, so scaling both keeps every verdict as it was.
    """
    from gaia.llm.gpu_memory import GB_PER_GIB

    return model_fit_gb * GB_PER_GIB


def memory_reason(need_gb: float, capacity) -> str:
    """Why a model may not fit, in the decimal GB the plan reports, rounded to
    0.1 like ``need_gb`` and ``capacity_gb`` so the sentence and numbers agree."""
    return (
        f"needs about {to_decimal_gb(need_gb):.1f} GB of memory; this PC has "
        f"{to_decimal_gb(capacity.memory_gb):.1f} GB ({capacity.memory_source})"
    )


#: Why a model doesn't fit: too little memory, no usable NPU, or no backend for its kind.
FIT_MEMORY, FIT_NPU, FIT_BACKEND = "memory", "npu", "backend"


def cant_run_reason(fit: Dict[str, Any]) -> Optional[str]:
    """Why nothing on this PC can run the model *fit* describes, or None.

    Only a missing NPU or backend counts. A memory shortfall is an estimate
    the user may accept, so it is never a reason to refuse the model.
    """
    if fit.get("fit_code") in (FIT_NPU, FIT_BACKEND):
        return fit["fit_reason"]
    return None


def memory_fit(
    model_id: str,
    size_gb: Optional[float],
    capacity,
    recipe: Optional[str] = None,
    *,
    embedder_available: bool = True,
) -> Dict[str, Any]:
    """``fits`` / ``need_gb`` / ``capacity_gb`` / ``fit_reason`` / ``fit_code`` for one model.

    *recipe* is the Lemonade engine that runs it: Loom holds more than its
    download size (``model_fit.runtime_extra_gb``).

    Memory only: a model already on disk costs no disk, so disk is judged on
    the whole selection instead (:func:`disk_shortfall`). ``fits`` is None
    when either the size or this PC's memory is unknown. The verdict is
    model_fit's; the numbers are converted to decimal GB.
    """
    from gaia.llm.lemonade_client import (
        find_model_requirement,
        kv_cache_for,
        runs_on_npu,
    )
    from gaia.llm.model_fit import (
        MachineCapacity,
        check_fit,
        npu_capacity,
        npu_not_ready_reason,
        required_memory_gb,
        runtime_extra_gb,
        with_app_headroom,
    )

    if capacity is None or not size_gb:
        return {
            "fits": None,
            "need_gb": None,
            "capacity_gb": (
                round(to_decimal_gb(capacity.memory_gb), 1) if capacity else None
            ),
            "fit_reason": None,
            "fit_code": None,
            "tight": False,
        }
    if runs_on_npu(model_id):
        capacity = npu_capacity(capacity)
        if capacity is None:
            return {
                "fits": False,
                "need_gb": None,
                "capacity_gb": None,
                "fit_reason": "runs on a Ryzen AI NPU, and Lemonade reports none "
                "on this PC",
                "fit_code": FIT_NPU,
                "tight": False,
            }
        not_ready = npu_not_ready_reason(capacity)
        if not_ready:
            return {
                "fits": False,
                "need_gb": None,
                "capacity_gb": None,
                "fit_reason": not_ready,
                "fit_code": FIT_NPU,
                "tight": False,
            }
    mr = find_model_requirement(model_id)
    # A MODELS entry's charge already holds its engine's extra memory.
    kv = (
        kv_cache_for(
            mr, capacity, size_gb=size_gb, embedder_available=embedder_available
        )
        if mr
        else runtime_extra_gb(recipe, float(size_gb))
    )
    memory_only = MachineCapacity(capacity.memory_gb, capacity.memory_source, None)
    verdict = check_fit(float(size_gb), memory_only, kv)
    need = required_memory_gb(float(size_gb), kv)
    roomy = with_app_headroom(capacity)
    return {
        "fits": verdict.fits,
        "need_gb": round(to_decimal_gb(need), 1),
        "capacity_gb": round(to_decimal_gb(capacity.memory_gb), 1),
        "fit_reason": None if verdict.fits else memory_reason(need, capacity),
        "fit_code": None if verdict.fits else FIT_MEMORY,
        "tight": verdict.fits and need > roomy.memory_gb,
    }


def backend_fit(
    fit: Dict[str, Any], recipe: Optional[str], system_info
) -> Dict[str, Any]:
    """*fit* from :func:`memory_fit`, unless no backend for *recipe* runs here.

    Lemonade can see an NPU with room for a model while its FastFlowLM backend
    can't run on this PC; such a model doesn't fit, whatever its size.
    *system_info* None (unread) leaves the memory verdict as it is.
    """
    from gaia.llm.model_device import NPU_RECIPES, recipe_unavailable_reason

    if system_info is None:
        return fit
    reason = recipe_unavailable_reason(recipe, system_info)
    if reason is None:
        return fit
    return {
        **fit,
        "fits": False,
        "fit_reason": reason,
        "fit_code": FIT_NPU if recipe in NPU_RECIPES else FIT_BACKEND,
        "tight": False,
    }


def _hf_hub_cache() -> Path:
    from gaia.llm.models_folder import chosen_models_folder

    chosen = chosen_models_folder()
    if chosen:
        return chosen
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def _free_gb_at(path: Path) -> Optional[float]:
    """Free GB on the drive holding *path*, which need not exist yet."""
    probe = path
    try:
        while not probe.exists():
            if probe.parent == probe:
                return None
            probe = probe.parent
        return shutil.disk_usage(probe).free / 1e9
    except OSError as e:
        log.warning("Could not read free space at %s: %s", probe, e)
        return None


def model_store(system_info: Optional[Dict[str, Any]], local: bool) -> Dict[str, Any]:
    """The drive Lemonade writes models to and its free GB.

    Lemonade's ``/system-info`` says where its store is when it runs. GAIA's
    own server, before it runs, writes to this PC's Hugging Face cache, so that
    drive is read here. Anything else (a server on another PC that does not
    say) is unknown: None, never a guess.
    """
    from gaia.llm.model_fit import model_store_free_gb

    if system_info:
        free, path = model_store_free_gb(system_info)
        if free is not None or path:
            return {
                "path": path,
                "free_gb": round(free, 1) if free is not None else None,
                "source": "lemonade",
            }
    if local:
        path = _hf_hub_cache()
        free = _free_gb_at(path)
        return {
            "path": str(path),
            "free_gb": round(free, 1) if free is not None else None,
            "source": "local",
        }
    return {"path": None, "free_gb": None, "source": None}


def disk_shortfall(
    selected: Iterable[Tuple[str, Optional[float]]], disk: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """The low-disk warning for downloading *selected*, or None when it fits.

    *selected* is ``(model_id, gb still to download)``. The warning names how
    much to free and, when skipping the largest pending model alone makes it
    fit, that model.
    """
    pending = [(m, s) for m, s in selected if s]
    need = round(sum(s for _, s in pending), 1)
    free = disk.get("free_gb")
    if free is None or need <= free:
        return None
    short = round(need - free, 1)
    where = disk.get("path") or "the model drive"
    largest = max(pending, key=lambda p: p[1])
    drop = [largest[0]] if largest[1] >= short else []
    advice = (
        f"Free {short:.1f} GB or skip {drop[0]} (saves "
        f"{dict(pending)[drop[0]]:.1f} GB)."
        if drop
        else f"Free {short:.1f} GB, or skip more models."
    )
    return {
        "code": "low_disk",
        "message": f"Needs {need:.1f} GB; only {free:.1f} GB free on {where}. {advice}",
        "need_gb": need,
        "free_gb": free,
        "free_up_gb": short,
        "path": disk.get("path"),
        "drop": drop,
        "acknowledge": "acknowledge_low_disk",
    }


# ── pulls ──────────────────────────────────────────────────────────────────


def error_kind(message: Optional[str]) -> Optional[str]:
    """Why a pull failed: disk_full, path_too_long, network or lemonade."""
    if not message:
        return None
    if _PATH_TOO_LONG_RE.search(message):
        return "path_too_long"
    if says_disk_full(message):
        return DISK_FULL
    if _NETWORK_RE.search(message):
        return "network"
    return "lemonade"


def pull_kwargs_for(model_id: str) -> Dict[str, Any]:
    """Registration fields and timeout for one pull (built-ins get none, #1655)."""
    from gaia.llm.lemonade_client import find_model_requirement

    mr = find_model_requirement(model_id)
    kwargs = mr.pull_kwargs() if mr else {}
    # Two hours covers a few GB on any link; a larger model gets ~5 MB/s.
    if mr and mr.size_gb:
        kwargs["timeout"] = max(7200, int(mr.size_gb * 200))
    return kwargs


def pull_model(
    client,
    model_id: str,
    on_progress: Callable[[Dict[str, Any]], None],
    *,
    keep_trying_s: float = 0,
    on_retry: Optional[Callable[[float], None]] = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    budget: Optional[RetryBudget] = None,
    **pull_kwargs,
) -> bool:
    """Pull *model_id*; with *keep_trying_s*, wait out a dropped connection.

    The wait is opt-in and bounded: only a network failure is retried, for at
    most *keep_trying_s* after it first fails, and Lemonade resumes from the
    partial file. *budget* replaces *keep_trying_s* with a window shared across
    calls. *on_retry* is told the deadline before each wait; *on_progress*
    sees only the failure it gives up on, not each one it retried.
    """
    from gaia.llm.lemonade_client import (
        LemonadeClientError,
        ModelDownloadCancelledError,
    )

    if budget is None:
        budget = RetryBudget(keep_trying_s)
    last_error: Dict[str, Optional[str]] = {"message": None}
    held: List[Dict[str, Any]] = []

    def track(event: Dict[str, Any]) -> None:
        if event.get("event") == "error":
            last_error["message"] = str(event.get("error") or "")
            if budget.seconds > 0:
                # Shown only if this is the failure setup gives up on.
                held.append(event)
                return
        on_progress(event)

    def give_up() -> bool:
        for event in held:
            on_progress(event)
        return False

    while True:
        last_error["message"] = None
        held.clear()
        try:
            downloaded = client.ensure_model_downloaded(
                model_id, on_progress=track, **pull_kwargs
            )
        except ModelDownloadCancelledError:
            raise
        except LemonadeClientError as exc:
            # The client now raises after reporting streamed failures. Keep the
            # old installer contract here so retry and per-model setup can
            # classify the failure and continue with later models.
            if not last_error["message"]:
                track({"event": "error", "error": str(exc)})
            downloaded = False
        if downloaded:
            return True
        if budget.seconds <= 0 or error_kind(last_error["message"]) != "network":
            return give_up()
        if _PERMANENT_NETWORK_RE.search(last_error["message"] or ""):
            return give_up()
        now = clock()
        if budget.deadline is None:
            budget.deadline = now + budget.seconds
        if now >= budget.deadline:
            return give_up()
        if on_retry is not None:
            on_retry(time.time() + (budget.deadline - now))
        sleep(min(_RETRY_PAUSE_S, budget.deadline - now))
