# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Which Lemonade Server GAIA uses — the Agent UI's "use my Lemonade" switch.

Same choice, same checks as ``gaia lemonade connect`` and ``gaia config set
lemonade_mode``: see :mod:`gaia.llm.lemonade_choice`. Switching tells a running
daemon, which stops GAIA's own server (or starts it again), and drops cached
agents so the next turn talks to the new server.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from gaia.llm.lemonade_choice import (
    BAD_KEY,
    MODE_EXTERNAL,
    MODE_GAIA,
    NEEDS_KEY,
    NOT_LEMONADE,
    OK,
    TOO_OLD,
    UNREACHABLE,
)
from gaia.logger import get_logger

from ..models import WireModel
from ..security import (
    refuse_on_device_listener,
    require_admin,
    require_ui_header,
    via_tunnel,
)

logger = get_logger(__name__)

router = APIRouter(tags=["lemonade"])

#: What GAIA does on a server it does not own, shown before the user switches.
WHAT_GAIA_DOES = (
    "GAIA downloads and runs its models on your server. It leaves your "
    "server's settings and your own models as they are."
)


class LemonadeTarget(WireModel):
    """The Lemonade GAIA uses now, who chose it, and whether to offer a switch."""

    mode: Literal[MODE_GAIA, MODE_EXTERNAL]
    saved_mode: Optional[str]
    source: Literal["env", "config", "gaia"]
    base_url: Optional[str]
    saved_base_url: Optional[str]
    api_key_stored: bool
    env_url_ignored: Optional[str]
    env_override: Optional[str]
    gaia_installed: bool
    offer: bool
    what_gaia_does: str


class LemonadeTargetSwitched(LemonadeTarget):
    """The new target, and what the daemon did (None when none runs)."""

    daemon: Optional[Dict[str, Any]]


class LemonadeProbe(WireModel):
    """What answered at a URL, and whether GAIA can use it."""

    url: str
    status: Literal[OK, NEEDS_KEY, BAD_KEY, TOO_OLD, NOT_LEMONADE, UNREACHABLE]
    version: Optional[str]
    minimum: Optional[str]
    message: str


class LemonadeDetection(WireModel):
    """A Lemonade found on the default ports, and the ports that didn't answer in time."""

    found: Optional[LemonadeProbe]
    unchecked: List[str]


def _target() -> Dict[str, Any]:
    from gaia.config import GaiaConfigError
    from gaia.llm import lemonade_choice as choice
    from gaia.llm.lemonade_embedded import EmbeddedLemonade

    try:
        info = choice.describe()
    except (choice.LemonadeChoiceError, GaiaConfigError) as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    return {
        **info,
        "env_override": choice.env_override_note(),
        "gaia_installed": EmbeddedLemonade().is_installed(),
        # Nobody has chosen yet, and the environment isn't choosing for them.
        "offer": info["saved_mode"] is None and info["source"] != "env",
        "what_gaia_does": WHAT_GAIA_DOES,
    }


@router.get(
    "/api/lemonade/target",
    dependencies=[Depends(require_ui_header)],
    response_model=LemonadeTarget,
    response_model_exclude_unset=True,
)
def get_target() -> Dict[str, Any]:
    """The Lemonade GAIA uses now, who chose it, and whether to offer a switch."""
    return _target()


# Probes local ports, so a cross-site GET must not reach it.
@router.get(
    "/api/lemonade/detect",
    dependencies=[Depends(require_ui_header)],
    response_model=LemonadeDetection,
    response_model_exclude_unset=True,
)
def detect() -> Dict[str, Any]:
    """A Lemonade the user already runs on this PC's default ports, if any."""
    from gaia.llm.lemonade_choice import detect_lemonade

    detection = detect_lemonade()
    found = detection.found
    # "unchecked" ports didn't answer in time: the UI says so and offers a retry.
    return {
        "found": found.to_dict() if found else None,
        "unchecked": list(detection.unchecked),
    }


class TargetRequest(BaseModel):
    """``mode`` "gaia" or "external"; the URL and key only for "external"."""

    mode: str
    base_url: Optional[str] = None
    api_key: Optional[str] = None


@router.post(
    "/api/lemonade/target",
    dependencies=[
        Depends(require_ui_header),
        Depends(refuse_on_device_listener),
        Depends(require_admin),
    ],
    response_model=LemonadeTargetSwitched,
    response_model_exclude_unset=True,
)
def set_target(body: TargetRequest, request: Request) -> Dict[str, Any]:
    """Switch servers. Nothing is saved unless the user's server checks out."""
    from gaia.config import GaiaConfigError
    from gaia.daemon.errors import DaemonError
    from gaia.llm import lemonade_choice as choice

    if via_tunnel(request):
        raise HTTPException(
            status_code=403,
            detail="Change the model server on the PC running GAIA, not over "
            "mobile access.",
        )
    try:
        previous_mode = choice.saved_mode()
        over_env = body.mode == choice.MODE_GAIA and choice.configured_source() == "env"
        if body.mode == choice.MODE_EXTERNAL:
            if not (body.base_url or "").strip():
                raise choice.LemonadeChoiceError(
                    "Enter your Lemonade Server's address, e.g. "
                    "http://localhost:13305."
                )
            choice.use_external(body.base_url, body.api_key)
        elif not over_env:
            # Over LEMONADE_BASE_URL it is saved with the switch, so a failed start undoes both.
            choice.set_mode(body.mode)
    except choice.LemonadeChoiceError as e:
        raise HTTPException(
            status_code=422, detail={"message": str(e), "status": e.status}
        ) from e
    except GaiaConfigError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e

    _drop_cached_agents()
    applied = None
    try:
        if over_env:
            applied = choice.switch_to_gaia_over_env()
        elif body.mode == choice.MODE_GAIA:
            applied = choice.apply_gaia_switch(previous_mode)
        else:
            applied = choice.apply_to_daemon()
    except GaiaConfigError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except DaemonError as e:
        if body.mode != choice.MODE_GAIA:
            raise HTTPException(
                status_code=502,
                detail=f"Saved, but the GAIA daemon did not switch: {e}",
            ) from e
        # The previous mode is back: never report "GAIA's own" unless it runs.
        _drop_cached_agents()
        raise HTTPException(
            status_code=502,
            detail=f"GAIA could not switch to its own Lemonade Server: {e} "
            "Nothing was changed.",
        ) from e
    return {**_target(), "daemon": applied}


def _drop_cached_agents() -> None:
    """Cached agents and the model manager point at the old server."""
    from gaia.llm.lemonade_manager import LemonadeManager

    from .._chat_helpers import evict_all_session_agents

    evicted = evict_all_session_agents()
    LemonadeManager.reset()
    logger.info("Lemonade switched; dropped %d cached agent(s)", evicted)
