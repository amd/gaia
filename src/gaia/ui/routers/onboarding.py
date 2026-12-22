# Copyright(C) 2024-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""First-run hardware pre-flight for the GAIA Agent UI (#1726, #1727).

``GET /api/onboarding/preflight`` scans RAM, disk, NPU, and GPU VRAM, classifies
a hardware *tier*, recommends a first-run profile/model, and runs the shared
:func:`gaia.hub.compatibility.check_compatibility` so the setup screen shows the
*same* blockers/warnings the hub install path would. Detected NPU/GPU are fed
into the checker so a no-NPU machine gets a real warning instead of "couldn't
verify" (#1727).

No silent fallbacks: a shortage of disk is a hard blocker with the exact GB
figures; anything we cannot probe becomes a named warning, never a silent pass.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from gaia.config import GaiaConfig, GaiaConfigError, gaia_home
from gaia.hub.compatibility import check_compatibility
from gaia.hub.manifest import Requirements
from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_NAME,
    _model_ids_match,
    find_model_requirement,
    is_cloud_model_entry,
    lemonade_auth_headers,
    resolve_default_chat_model,
    resolve_lemonade_api_key,
    resolve_lemonade_base_url,
    runs_on_npu,
)
from gaia.llm.lemonade_manager import gpu_display_info, gpu_names
from gaia.llm.model_fit import model_store_free_gb
from gaia.logger import get_logger

from ..database import ChatDatabase
from ..dependencies import get_db
from ..models import WireModel

logger = get_logger(__name__)

router = APIRouter(tags=["onboarding"])

# Disk the floor model's first-run download needs (model + embedder + headroom).
# Deliberately conservative so we block *before* a half-finished pull fills the
# disk rather than after.
_RECOMMENDED_DISK_GB = 6.0
# RAM below which the floor model is likely to swap/fail to load.
_RECOMMENDED_MEMORY_GB = 8.0
# Embedder plus room for a pull's partial files, on top of a model's weights.
_DOWNLOAD_HEADROOM_GB = 2.0


def _recommended_download(
    downloaded_models: Optional[List[str]] = None,
) -> tuple[str, float]:
    """The model chat will load here, and the disk its download needs.

    The same ``resolve_default_chat_model`` every agent uses, so setup pulls the
    model the first chat asks for — on a 64 GB machine that is not the floor.
    When that model is already downloaded on disk, only headroom is needed.
    Memory stays at the floor: ``gaia init`` fit-checked this model against the
    pool that holds it (GPU memory), which system RAM here does not measure.
    """
    model = resolve_default_chat_model()
    if downloaded_models and any(_model_ids_match(m, model) for m in downloaded_models):
        return model, _DOWNLOAD_HEADROOM_GB
    requirement = find_model_requirement(model)
    if requirement is None or not requirement.size_gb:
        return model, _RECOMMENDED_DISK_GB
    return model, max(_RECOMMENDED_DISK_GB, requirement.size_gb + _DOWNLOAD_HEADROOM_GB)


def _models_disk_dir(lemonade_store_path: Optional[str] = None) -> Path:
    """Directory whose drive holds downloaded models, falling back to GAIA home."""
    from gaia.llm.models_folder import (  # pylint: disable=import-outside-toplevel
        chosen_models_folder,
    )

    try:
        configured = chosen_models_folder()
    except GaiaConfigError:
        configured = None
    if configured:
        return configured
    if lemonade_store_path:
        return Path(lemonade_store_path)
    return gaia_home()


_LEMONADE_SYSTEM_INFO_ERROR = "Lemonade system-info query failed"


async def _probe_lemonade_devices() -> Dict[str, Any]:
    """Best-effort NPU/GPU probe via Lemonade's ``/system-info``.

    Returns ``{"lemonade_running": bool, "npu_detected": Optional[bool],
    "gpu_name": Optional[str], "gpu_vram_gb": Optional[float],
    "gpu_names": List[str], "lemonade_error": Optional[str]}``. A ``None`` for
    a device means we could not determine it (Lemonade down, or it did not
    report that device) — the caller turns that into a "couldn't verify"
    warning rather than assuming the hardware is present. A ``None`` GPU name
    likewise means "not detected"; it is never the empty string, which the UI
    would render as a successfully-detected but nameless GPU.

    GPU shape handling is delegated to :func:`gpu_display_info` so this probe,
    the ``/api/system/status`` probe, and the CLI all agree on what counts as
    an available GPU (live Lemonade reports ``amd_gpu`` as a *list*; Apple
    Silicon reports ``metal``).
    """
    result: Dict[str, Any] = {
        "lemonade_running": False,
        "npu_detected": None,
        "gpu_name": None,
        "gpu_vram_gb": None,
        "gpu_names": [],
        "lemonade_error": None,
        "downloaded_models": [],
        "model_store_path": None,
    }
    try:
        import httpx  # pylint: disable=import-outside-toplevel

        base_url = resolve_lemonade_base_url()
        auth = lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url))
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(f"{base_url}/system-info", headers=auth)
            if resp.status_code != 200:
                result["lemonade_error"] = _LEMONADE_SYSTEM_INFO_ERROR
                return result
            result["lemonade_running"] = True
            payload = resp.json()
            devices = payload.get("devices", {})
            _, store_path = model_store_free_gb(payload)
            result["model_store_path"] = store_path
            # Once Lemonade reports its device table we *do* know whether an NPU
            # is present — so absence becomes a definite False, not None.
            npu_seen = False
            result["gpu_name"], result["gpu_vram_gb"] = gpu_display_info(devices)
            result["gpu_names"] = gpu_names(devices)
            for key, dev in devices.items():
                if not isinstance(dev, dict):
                    continue
                if "npu" in key.lower():
                    npu_seen = True
                    if dev.get("available"):
                        result["npu_detected"] = True
            if result["npu_detected"] is None and npu_seen:
                result["npu_detected"] = False
            try:
                models_resp = await client.get(
                    f"{base_url}/models",
                    params={"show_all": "true"},
                    headers=auth,
                )
                if models_resp.status_code == 200:
                    result["downloaded_models"] = [
                        entry["id"]
                        for entry in models_resp.json().get("data", [])
                        if isinstance(entry, dict)
                        and entry.get("id")
                        and entry.get("downloaded")
                        and not is_cloud_model_entry(entry)
                    ]
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("onboarding: lemonade models probe failed: %s", exc)
    except httpx.ConnectError as exc:
        # A refused connection is a confirmed "not running" result, not an
        # ambiguous probe failure. Keep the existing not-running/unknown copy.
        logger.debug("onboarding: Lemonade is not running: %s", exc)
    except Exception as exc:  # pylint: disable=broad-except
        logger.debug("onboarding: lemonade device probe failed: %s", exc)
        result["lemonade_error"] = _LEMONADE_SYSTEM_INFO_ERROR
    return result


def _decimal_gb(gib: Optional[float]) -> Optional[float]:
    """GiB from the compatibility probe as the decimal GB setup shows next to model sizes."""
    return round(gib * 1024**3 / 1e9, 1) if gib is not None else None


def _classify_tier(ram_gb: Optional[float], npu: Optional[bool]) -> str:
    """Coarse hardware tier used only to phrase the recommendation."""
    if ram_gb is None:
        return "unknown"
    if ram_gb >= 32 and npu:
        return "full"
    if ram_gb >= 16:
        return "standard"
    if ram_gb >= _RECOMMENDED_MEMORY_GB:
        return "light"
    return "insufficient"


class PreflightReport(BaseModel):
    """Result of the first-run hardware scan."""

    os: Optional[str] = None
    detected_platform: Optional[str] = None
    ram_gb: Optional[float] = None
    disk_free_gb: Optional[float] = None
    npu_detected: Optional[bool] = None
    gpu_name: Optional[str] = None
    gpu_vram_gb: Optional[float] = None
    #: Every available GPU, the one ``gpu_name`` names first.
    gpu_names: List[str] = Field(default_factory=list)
    lemonade_running: bool = False
    lemonade_error: Optional[str] = None
    tier: str = "unknown"
    recommended_profile: str = "chat"
    recommended_model: str = DEFAULT_MODEL_NAME
    required_disk_gb: float = _RECOMMENDED_DISK_GB
    required_memory_gb: float = _RECOMMENDED_MEMORY_GB
    # ``compatible`` is False only when there is a hard blocker (e.g. no disk).
    compatible: bool = True
    blockers: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


@router.get("/api/onboarding/preflight", response_model=PreflightReport)
async def onboarding_preflight() -> PreflightReport:
    """Scan hardware and report whether this machine can run the first-run model.

    Reuses :func:`check_compatibility` so the blockers/warnings match the hub
    install path exactly, then layers a tier + model recommendation on top.
    """
    devices = await _probe_lemonade_devices()

    npu_detected = devices["npu_detected"]
    gpu_vram = devices["gpu_vram_gb"]

    # Synthesize the recommended first-run download's requirements and run the
    # shared checker. Only an NPU build of the model asks for an NPU (advisory) —
    # a GGUF model runs on the GPU or CPU, so an absent NPU is nothing to report.
    # The report carries the detected RAM/disk, so we surface those values from
    # the *same* scan that produced the blockers/warnings — one detection, no
    # drift between what we display and what we gate on.
    model, disk_gb = _recommended_download(devices.get("downloaded_models"))
    install_dir = _models_disk_dir(devices.get("model_store_path"))
    reqs = Requirements(
        min_memory_gb=_RECOMMENDED_MEMORY_GB,
        min_disk_gb=disk_gb,
        npu=runs_on_npu(model),
        platforms=[],  # cross-platform; don't block on the platform triple here
    )
    report = check_compatibility(
        reqs,
        install_dir=install_dir,
        detected_npu=npu_detected,
        detected_gpu_vram_gb=gpu_vram,
        npu_probe_error=devices.get("lemonade_error"),
        # No agent has been chosen yet during first-run setup — frame the warnings
        # around the recommended model, not "This agent" (#2396).
        subject="The recommended model",
    )

    ram_gb = report.total_memory_gb

    return PreflightReport(
        os=report.detected_platform,
        detected_platform=report.detected_platform,
        ram_gb=_decimal_gb(ram_gb),
        disk_free_gb=_decimal_gb(report.free_disk_gb),
        npu_detected=npu_detected,
        gpu_name=devices["gpu_name"],
        gpu_vram_gb=gpu_vram,
        gpu_names=devices["gpu_names"],
        lemonade_running=devices["lemonade_running"],
        lemonade_error=devices.get("lemonade_error"),
        tier=_classify_tier(ram_gb, npu_detected),
        recommended_profile="chat",
        recommended_model=model,
        required_disk_gb=disk_gb,
        required_memory_gb=_RECOMMENDED_MEMORY_GB,
        compatible=report.compatible,
        blockers=list(report.blockers),
        warnings=list(report.warnings),
    )


class StartCardView(WireModel):
    """A task a new chat offers."""

    skill: str
    title: str
    note: str
    prompt: str
    needs_input: bool


class StartWorkingFolder(WireModel):
    """The folder a new chat's agent works in."""

    path: str
    name: str
    gaia_folder: bool
    choosable: bool


class StartScreenResponse(WireModel):
    """A new chat's task cards and working folder; ``skills_error`` says why there are no cards."""

    cards: List[StartCardView]
    working_folder: StartWorkingFolder
    skills_error: Optional[str]


@router.get(
    "/api/onboarding/start",
    response_model=StartScreenResponse,
    response_model_exclude_unset=True,
)
def new_chat_start(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """A new chat's task cards and working folder, from what is set up here.

    When the agent can't list its skills, or be asked whether it takes
    folders, it can't run a task either, so there are no cards, the folder
    can't be changed, and ``skills_error`` carries why. ``agent_problem`` is
    ``{"code", "detail"}`` when the agent the user chose is the reason (see
    ``agent_programs.chosen_agent_problem``), so the screen can offer its fix.
    """
    from gaia.ui.routers.agent_programs import chosen_agent_problem
    from gaia.ui.routers.skills import list_skills
    from gaia.ui.security import FLAGSHIP_AGENT_ID
    from gaia.ui.session_environment import EnvironmentChangeError, takes_folders
    from gaia.ui.start_screen import start_screen, working_folder

    try:
        skills = list_skills()["skills"]
        choosable = takes_folders(FLAGSHIP_AGENT_ID)
    except (HTTPException, EnvironmentChangeError) as e:
        detail = str(e.detail if isinstance(e, HTTPException) else e)
        logger.warning("New-chat cards unavailable: %s", detail)
        return {
            "cards": [],
            "working_folder": working_folder(choosable=False),
            "skills_error": detail,
            "agent_problem": chosen_agent_problem(),
        }
    return {
        **start_screen(db, skills, choosable),
        "skills_error": None,
        "agent_problem": None,
    }
