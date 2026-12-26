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
Only what is still to download counts, on the drive the models go to.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from gaia.config import gaia_home
from gaia.hub.compatibility import check_compatibility
from gaia.hub.manifest import Requirements
from gaia.llm.lemonade_client import (
    DEFAULT_MODEL_NAME,
    find_model_requirement,
    lemonade_auth_headers,
    resolve_default_chat_model,
    resolve_lemonade_api_key,
    resolve_lemonade_base_url,
    runs_on_npu,
)
from gaia.llm.lemonade_manager import gpu_display_info, gpu_names
from gaia.logger import get_logger
from gaia.this_pc import direct_mounts
from gaia.tls import client_ssl_context

from .. import setup_plan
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
# Also what setup itself needs free when the model is already here.
_DOWNLOAD_HEADROOM_GB = 2.0


def _recommended_download() -> tuple[str, float]:
    """The model chat will load here, and the disk its whole download needs.

    The same ``resolve_default_chat_model`` every agent uses, so setup pulls the
    model the first chat asks for — on a 64 GB machine that is not the floor.
    Memory stays at the floor: ``gaia init`` fit-checked this model against the
    pool that holds it (GPU memory), which system RAM here does not measure.
    """
    model = resolve_default_chat_model()
    requirement = find_model_requirement(model)
    if requirement is None or not requirement.size_gb:
        return model, _RECOMMENDED_DISK_GB
    return model, max(_RECOMMENDED_DISK_GB, requirement.size_gb + _DOWNLOAD_HEADROOM_GB)


def _model_download_check(model: str, full_gb: float) -> Dict[str, Any]:
    """What *model* still needs on the models drive, and what to say if it's short.

    Returns ``{"required_gb", "free_gb", "blocker", "warning", "short"}``. Until the
    model server can say whether the model is here, only a drive too full for
    setup itself blocks; a drive too small for a whole download is a warning,
    and the setup screen reads this again once the server answers.
    """
    result: Dict[str, Any] = {
        "required_gb": full_gb,
        "free_gb": None,
        "blocker": None,
        "warning": None,
        "short": None,
    }
    try:
        state = setup_plan.model_disk_state(model)
    except setup_plan.SetupPlanError as exc:
        logger.warning("onboarding: could not check the models drive: %s", exc)
        result["warning"] = f"Could not check whether {model} is downloaded: {exc}"
        return result
    free = result["free_gb"] = state["disk"]["free_gb"]
    where = state["disk"]["path"] or "the models drive"
    if state["downloaded"]:
        # The plan warns about anything smaller still to download.
        result["required_gb"] = _DOWNLOAD_HEADROOM_GB
        if free is not None and free < _DOWNLOAD_HEADROOM_GB:
            result["short"] = _disk_short(_DOWNLOAD_HEADROOM_GB, free, where)
            result["blocker"] = (
                f"Not enough disk space: {model} is downloaded, but setup still "
                f"needs about {_DOWNLOAD_HEADROOM_GB:.1f} GB, and only {free:.1f} GB "
                f"is free on {where}."
            )
        return result
    known = state["downloaded"] is not None
    need = max(_DOWNLOAD_HEADROOM_GB, full_gb - state["on_disk_gb"])
    result["required_gb"] = round(need, 1)
    if free is None:
        result["warning"] = (
            "Could not read the free space where models are downloaded; "
            f"{model} needs about {need:.1f} GB."
        )
    elif free < (need if known else _DOWNLOAD_HEADROOM_GB):
        result["short"] = _disk_short(need, free, where, model)
        result["blocker"] = (
            f"Not enough disk space: downloading {model} needs about {need:.1f} GB, "
            f"but only {free:.1f} GB is free on {where}."
        )
    elif free < need:
        result["warning"] = (
            f"GAIA can't tell yet whether {model} is already downloaded. If it "
            f"isn't, the download needs about {need:.1f} GB, and only {free:.1f} GB "
            f"is free on {where}."
        )
    return result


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
    }
    try:
        import httpx  # pylint: disable=import-outside-toplevel

        base_url = resolve_lemonade_base_url()
        auth = lemonade_auth_headers(resolve_lemonade_api_key(base_url=base_url))
        async with httpx.AsyncClient(
            timeout=3.0, verify=await client_ssl_context(), mounts=direct_mounts()
        ) as client:
            resp = await client.get(f"{base_url}/system-info", headers=auth)
            if resp.status_code != 200:
                result["lemonade_error"] = _LEMONADE_SYSTEM_INFO_ERROR
                return result
            result["lemonade_running"] = True
            devices = resp.json().get("devices", {})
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


class DiskShort(BaseModel):
    """A drive setup needs more free space on, in decimal GB."""

    need_gb: float
    free_gb: float
    free_up_gb: float
    path: str
    #: The chat model the space is for; None when GAIA itself needs it.
    model: Optional[str] = None


def _disk_short(
    need_gb: float, free_gb: float, path: str, model: Optional[str] = None
) -> DiskShort:
    return DiskShort(
        need_gb=round(need_gb, 1),
        free_gb=round(free_gb, 1),
        # Never 0: a shortage too small to show still needs clearing.
        free_up_gb=max(0.1, round(need_gb - free_gb, 1)),
        path=path,
        model=model,
    )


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
    #: The drive a disk blocker is about, GAIA's own before the models'.
    disk_short: Optional[DiskShort] = None


@router.get("/api/onboarding/preflight", response_model=PreflightReport)
async def onboarding_preflight() -> PreflightReport:
    """Scan hardware and report whether this machine can run the first-run model.

    Reuses :func:`check_compatibility` so the blockers/warnings match the hub
    install path exactly, then layers the model's own download, a tier and a
    model recommendation on top.
    """
    devices = await _probe_lemonade_devices()

    npu_detected = devices["npu_detected"]
    gpu_vram = devices["gpu_vram_gb"]

    # Synthesize the recommended first-run download's requirements and run the
    # shared checker. Only an NPU build of the model asks for an NPU (advisory) —
    # a GGUF model runs on the GPU or CPU, so an absent NPU is nothing to report.
    # The shared checker covers GAIA's own drive; _model_download_check, the models'.
    model, full_gb = _recommended_download()
    download = await asyncio.to_thread(_model_download_check, model, full_gb)
    reqs = Requirements(
        min_memory_gb=_RECOMMENDED_MEMORY_GB,
        min_disk_gb=_DOWNLOAD_HEADROOM_GB,
        npu=runs_on_npu(model),
        platforms=[],  # cross-platform; don't block on the platform triple here
    )
    report = check_compatibility(
        reqs,
        install_dir=gaia_home(),
        detected_npu=npu_detected,
        detected_gpu_vram_gb=gpu_vram,
        npu_probe_error=devices.get("lemonade_error"),
        # No agent has been chosen yet during first-run setup — frame the warnings
        # around the recommended model, not "This agent" (#2396).
        subject="The recommended model",
    )

    ram_gb = report.total_memory_gb
    blockers = [*report.blockers, *filter(None, [download["blocker"]])]
    warnings = [*report.warnings, *filter(None, [download["warning"]])]
    free_gb = download["free_gb"]
    disk_short = download["short"]
    if not report.disk_ok:
        disk_short = _disk_short(
            _decimal_gb(_DOWNLOAD_HEADROOM_GB),
            _decimal_gb(report.free_disk_gb),
            str(gaia_home()),
        )

    return PreflightReport(
        os=report.detected_platform,
        detected_platform=report.detected_platform,
        ram_gb=_decimal_gb(ram_gb),
        disk_free_gb=(
            free_gb if free_gb is not None else _decimal_gb(report.free_disk_gb)
        ),
        npu_detected=npu_detected,
        gpu_name=devices["gpu_name"],
        gpu_vram_gb=gpu_vram,
        gpu_names=devices["gpu_names"],
        lemonade_running=devices["lemonade_running"],
        lemonade_error=devices.get("lemonade_error"),
        tier=_classify_tier(ram_gb, npu_detected),
        recommended_profile="chat",
        recommended_model=model,
        required_disk_gb=download["required_gb"],
        required_memory_gb=_RECOMMENDED_MEMORY_GB,
        compatible=not blockers,
        blockers=blockers,
        warnings=warnings,
        disk_short=disk_short,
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
