# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Run modes for the Agent UI: Local, Hybrid or Cloud, and what each one runs.

The rules live in :mod:`gaia.run_modes`. Switching a mode goes through
:func:`gaia.ui.routers.providers.select_model`, so the availability check, the
Local only refusal, the key replay and the model warm-up are the model
picker's own. A switch that can't run is refused and the mode stays put.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import requests
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from gaia import run_modes
from gaia.config import GaiaConfig, GaiaConfigError
from gaia.llm.hybrid import HybridConfigError
from gaia.logger import get_logger

from ..database import ChatDatabase
from ..dependencies import get_db
from ..security import require_ui_header
from . import providers

logger = get_logger(__name__)

router = APIRouter(tags=["run-modes"])

_NAMES = {
    run_modes.LOCAL: "Local",
    run_modes.HYBRID: "Hybrid",
    run_modes.CLOUD: "Cloud",
}


def _config() -> GaiaConfig:
    try:
        return GaiaConfig.load()
    except GaiaConfigError as e:
        raise HTTPException(status_code=500, detail=str(e)) from e


def _listed_id(model_id: str) -> str:
    """*model_id* as the model server lists it, when it lists it under another id.

    Fireworks lists ``fireworks.x`` as ``fireworks.accounts/fireworks/models/x``
    on some keys, and the pick has to name the listed one. An unreadable list
    leaves the id as is: the switch then reports why the model can't run.
    """
    provider = providers.provider_of(model_id)
    if provider == providers.LOCAL:
        return model_id
    try:
        models = providers._list_models(provider)
    except (providers.ProviderError, requests.RequestException) as e:
        logger.info("Could not look %s up in the model list: %s", model_id, e)
        return model_id
    return next(
        (m["id"] for m in models if run_modes.same_model(m["id"], model_id)),
        model_id,
    )


def _is_cloud(model_id: str) -> bool:
    try:
        return providers._is_cloud_model(model_id)
    except providers.ProviderError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from e


def _chat_entry(chat: str, default: str) -> Dict[str, Any]:
    return {
        "model": chat,
        "display_name": providers.display_name(chat),
        "provider": providers.provider_of(chat),
        "provider_name": providers.cloud_provider_name(chat),
        "default_model": default,
        "default_display_name": providers.display_name(default),
        "customized": not run_modes.same_model(chat, default),
    }


def _capabilities(mode: str, chat: str) -> list:
    return [
        {**row, "display_name": row["model"] and providers.display_name(row["model"])}
        for row in run_modes.capability_rows(mode, chat)
    ]


def _hybrid_entry(config: GaiaConfig, active: bool) -> Dict[str, Any]:
    from gaia.llm.hybrid import (
        DEFAULT_POLICY,
        DEFAULT_STRONG_MODEL,
        HYBRID_MODEL_ID,
        POLICIES,
        HybridSettings,
        default_cheap_model,
    )

    try:
        run_modes.require_routing_agent(config)
        unavailable = None
    except run_modes.RunModeError:
        unavailable = "agent"
    settings = HybridSettings.load(config)
    weak = _chat_entry(settings.cheap_model, default_cheap_model(config))
    strong = _chat_entry(settings.strong_model, DEFAULT_STRONG_MODEL)
    entry = _chat_entry(HYBRID_MODEL_ID, HYBRID_MODEL_ID)
    entry["customized"] = (
        weak["customized"] or strong["customized"] or settings.policy != DEFAULT_POLICY
    )
    return {
        "id": run_modes.HYBRID,
        "active": active,
        "chat": entry,
        "routing": {
            "weak": {**weak, "remote": _is_cloud(settings.cheap_model)},
            "strong": {**strong, "remote": _is_cloud(settings.strong_model)},
            "policy": settings.policy,
            "policies": list(POLICIES),
            "default_policy": DEFAULT_POLICY,
        },
        "unavailable": unavailable,
        "capabilities": _capabilities(run_modes.HYBRID, settings.cheap_model),
    }


def _view(db: ChatDatabase) -> Dict[str, Any]:
    active = providers._active_view(db)
    if active["config_error"]:
        raise HTTPException(status_code=500, detail=active["config_error"])
    config = _config()
    modes = []
    try:
        mode = run_modes.mode_of(active["model"], active["remote"])
        for candidate in run_modes.MODES:
            if candidate == run_modes.HYBRID:
                modes.append(_hybrid_entry(config, mode == run_modes.HYBRID))
                continue
            chat = (
                active["model"]
                if candidate == mode
                else run_modes.chat_for(config.run_profiles, candidate)
            )
            modes.append(
                {
                    "id": candidate,
                    "active": candidate == mode,
                    "chat": _chat_entry(chat, run_modes.default_chat(candidate)),
                    "unavailable": None,
                    "capabilities": _capabilities(candidate, chat),
                }
            )
    except (GaiaConfigError, HybridConfigError) as e:
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {"active": mode, "modes": modes}


def _mode(mode: str) -> str:
    try:
        return run_modes.check_mode(mode)
    except run_modes.RunModeError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


def _edit(mode: str, apply) -> None:
    try:
        GaiaConfig.edit_doc(apply)
    except (GaiaConfigError, HybridConfigError, run_modes.RunModeError) as e:
        raise HTTPException(
            status_code=500, detail=f"The {_NAMES[mode]} mode was not saved: {e}"
        ) from e


def _save_profile(mode: str, model: Optional[str]) -> None:
    def _apply(doc: dict) -> None:
        profiles = run_modes.with_chat(doc.get("run_profiles") or {}, mode, model)
        if profiles:
            doc["run_profiles"] = profiles
        else:
            doc.pop("run_profiles", None)

    _edit(mode, _apply)


@router.get("/api/run-modes")
def get_run_modes(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """Every mode, which one is in use, and what serves each capability."""
    return _view(db)


class SelectModeRequest(BaseModel):
    mode: str
    #: A chat model to set for the mode on the way in; None keeps the mode's own.
    chat: Optional[str] = None


def _require_kind(mode: str, model: str) -> None:
    """Refuse *model* as *mode*'s chat model when it runs in the other place."""
    if mode == run_modes.HYBRID:
        raise HTTPException(status_code=422, detail=run_modes.HYBRID_HAS_NO_CHAT)
    cloud = _is_cloud(model)
    if cloud != (mode == run_modes.CLOUD):
        place, other = ("in the cloud", "Cloud") if cloud else ("on this PC", "Local")
        raise HTTPException(
            status_code=422,
            detail=f"{providers.display_name(model)} runs {place}, so it can't be "
            f"{_NAMES[mode]}'s chat model. Set it under {other} instead.",
        )


def _select_hybrid(db: ChatDatabase) -> Dict[str, Any]:
    """Switch to Hybrid: the agent must route, and both of its models must run."""
    from gaia.llm.hybrid import HYBRID_MODEL_ID, HybridSettings

    config = _config()
    try:
        run_modes.require_routing_agent(config)
    except run_modes.RunModeError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    settings = HybridSettings.load(config)
    # Named as each provider lists it, or the check can't find it.
    weak = _listed_id(settings.cheap_model)
    strong = _listed_id(settings.strong_model)
    starts_in_cloud = providers.require_runnable(weak)
    providers.require_runnable(strong)
    if settings.classifier_model not in (settings.cheap_model, settings.strong_model):
        # Set by hand to a third model; it reads every request, so it must run too.
        providers.require_runnable(_listed_id(settings.classifier_model))
    renamed = {
        key: listed
        for key, listed, saved in (
            ("hybrid_cheap_model", weak, settings.cheap_model),
            ("hybrid_strong_model", strong, settings.strong_model),
        )
        if listed != saved
    }
    if renamed:
        _edit(run_modes.HYBRID, lambda doc: doc.update(renamed))
    providers.switch_to(HYBRID_MODEL_ID, starts_in_cloud, db)
    return _view(db)


@router.post("/api/run-modes/select", dependencies=[Depends(require_ui_header)])
def select_run_mode(
    body: SelectModeRequest, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Switch to *mode* by running its chat model; refused when that can't run.

    With *chat*, that model becomes the mode's chat model as part of the switch.
    """
    target = _mode(body.mode)
    chat = (body.chat or "").strip() or None
    if chat:
        _require_kind(target, chat)
    view = _view(db)
    if view["active"] == target and not chat:
        return view
    if target == run_modes.HYBRID:
        return _select_hybrid(db)
    leaving = next(m for m in view["modes"] if m["active"])
    arriving = next(m for m in view["modes"] if m["id"] == target)
    model = _listed_id(chat or arriving["chat"]["model"])
    if run_modes.same_model(leaving["chat"]["model"], model):
        return view
    providers.select_model(providers.SelectModelRequest(model=model), db)
    return _view(db)


class ModeUpdate(BaseModel):
    #: Local's or Cloud's chat model.
    chat: Optional[str] = None
    #: Hybrid's weak model, which takes the turns it is judged fit for.
    weak: Optional[str] = None
    #: Hybrid's strong model, which takes every other turn.
    strong: Optional[str] = None
    #: Hybrid's routing policy, one of :data:`gaia.llm.hybrid.POLICIES`.
    policy: Optional[str] = None


def _update_hybrid(body: ModeUpdate, db: ChatDatabase) -> Dict[str, Any]:
    """Set Hybrid's weak model, strong model and/or policy; each is checked first."""
    from gaia.llm.hybrid import DEFAULT_POLICY, POLICIES, HybridSettings

    if body.chat:
        raise HTTPException(status_code=422, detail=run_modes.HYBRID_HAS_NO_CHAT)
    weak = (body.weak or "").strip() or None
    strong = (body.strong or "").strip() or None
    policy = (body.policy or "").strip() or None
    if not (weak or strong or policy):
        raise HTTPException(
            status_code=422, detail="Nothing to change: give weak, strong or policy."
        )
    if policy and policy not in POLICIES:
        raise HTTPException(
            status_code=422,
            detail=f"{policy!r} is not a Hybrid policy. Choose one of: {', '.join(POLICIES)}.",
        )
    current = HybridSettings.load(_config())
    weak = _listed_id(weak) if weak else None
    strong = _listed_id(strong) if strong else None
    if run_modes.same_model(
        weak or current.cheap_model, strong or current.strong_model
    ):
        raise HTTPException(
            status_code=422,
            detail="Hybrid's weak and strong models must differ, or there is nothing to "
            "route between. Pick another model for one of them.",
        )
    for model in (weak, strong):
        if model:
            providers.require_runnable(model)

    def _apply(doc: dict) -> None:
        if weak:
            doc["hybrid_cheap_model"] = weak
            # The weak model decides which turns it takes.
            doc.pop("hybrid_classifier_model", None)
        if strong:
            doc["hybrid_strong_model"] = strong
        if policy == DEFAULT_POLICY:
            doc.pop("hybrid_policy", None)
        elif policy:
            doc["hybrid_policy"] = policy

    _edit(run_modes.HYBRID, _apply)
    return _view(db)


@router.put("/api/run-modes/{mode}", dependencies=[Depends(require_ui_header)])
def update_run_mode(
    mode: str, body: ModeUpdate, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    """Set Local's or Cloud's chat model, or Hybrid's weak model, strong model and policy.

    In Local or Cloud in use, a new chat model switches now. A Hybrid change
    reaches its chats on their next turn.
    """
    mode = _mode(mode)
    if mode == run_modes.HYBRID:
        return _update_hybrid(body, db)
    model = (body.chat or "").strip()
    if not model:
        raise HTTPException(status_code=422, detail="No model given.")
    _require_kind(mode, model)
    if _view(db)["active"] == mode:
        providers.select_model(providers.SelectModelRequest(model=model), db)
    else:
        providers.require_runnable(model)
        _save_profile(mode, model)
    return _view(db)


@router.post("/api/run-modes/{mode}/reset", dependencies=[Depends(require_ui_header)])
def reset_run_mode(mode: str, db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """Put *mode* back on its defaults.

    Local and Cloud go back to their default chat model; in the mode in use the
    default has to be able to run, or nothing changes. Hybrid goes back to this
    PC's local model as weak, DeepSeek V4.1 Flash as strong, and the quality
    policy.
    """
    mode = _mode(mode)
    if mode == run_modes.HYBRID:

        def _apply(doc: dict) -> None:
            for key in run_modes.HYBRID_KEYS:
                doc.pop(key, None)

        _edit(mode, _apply)
        return _view(db)
    view = _view(db)
    entry = next(m for m in view["modes"] if m["id"] == mode)
    if entry["active"] and entry["chat"]["customized"]:
        default = _listed_id(entry["chat"]["default_model"])
        providers.select_model(providers.SelectModelRequest(model=default), db)
    _save_profile(mode, None)
    return _view(db)
