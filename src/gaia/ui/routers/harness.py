# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Settings › Abilities: how much of the agent runs (see :mod:`gaia.harness_modes`).

A change applies from the next message. Cached agents are dropped and the running sidecar
is stopped, so the next message starts the agent with the new parts; the
embedding model is unloaded once nothing that is on needs it, and the chat model
once the model-server size changes, so its next load uses the new settings.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from gaia import harness_modes as hm
from gaia.config import GaiaConfig, GaiaConfigError
from gaia.logger import get_logger

from ..database import ChatDatabase
from ..dependencies import get_db
from ..security import require_local_pc, require_ui_header
from ..utils import refuse_while_busy

logger = get_logger(__name__)

router = APIRouter(tags=["features"])

#: ``mode`` in a request that hands the choice back to GAIA.
AUTO = "auto"

# A saved change whose restart failed: the same request again must retry it.
_apply_pending = False


#: Where the app keeps the model chat runs, beside config.json's two keys.
_DB_MODEL_SETTINGS = ("custom_model", "picked_model")


class FeaturesUpdate(BaseModel):
    mode: str
    overrides: Dict[str, bool] = {}


def _harness_in_use() -> str:
    from gaia.daemon.sidecars import fetch

    return fetch.saved_flagship()


def _display_name(model: Optional[str]) -> Optional[str]:
    """What the apps call *model*: its registered name, else its id."""
    if not model:
        return None
    from gaia.llm.lemonade_client import find_model_requirement

    mr = find_model_requirement(model)
    return mr.display_name if mr else model


def _model_in_use(db) -> str:
    """The model chat runs: the app's own choice, else what config.json saved."""
    chosen = (db.get_setting("custom_model") or "").strip() if db is not None else ""
    return chosen or hm.chat_model_in_use(GaiaConfig.load())


def _view(setup: hm.HarnessSetup, notice: bool = False, db=None) -> Dict[str, Any]:
    from gaia.ui.run_manager import run_manager

    in_use = _model_in_use(db)
    harness = _harness_in_use()
    cfg = GaiaConfig.load()
    ram = hm.installed_ram_gb()
    cloud = hm.runs_in_the_cloud(cfg.run_mode, in_use)
    recommended, recommended_reason = hm.auto_mode(ram, in_use, cloud)
    return {
        "mode": setup.mode,
        "auto": setup.auto,
        "auto_reason": setup.auto_reason,
        "recommended": recommended,
        "recommended_reason": recommended_reason,
        # Told once: GAIA now runs less than the Full an earlier launch ran.
        "notice": notice,
        "ram_gb": round(ram, 1) if ram is not None else None,
        "chat_model": _display_name(in_use),
        "image_reading_available": bool(
            hm.text_twin(in_use) or hm.vision_original(in_use)
        ),
        "embedder_mb": hm.EMBEDDER_MB,
        "overrides": setup.overrides,
        "parts": setup.parts,
        # The mode as it stands here, before the user's switches.
        "base": setup.base,
        # What automatic left out because of the chat model, not this PC's memory.
        "model_off": list(setup.model_off),
        # Part -> why it isn't reliable on the chat model, whether it is on or off.
        "unreliable": dict(setup.unreliable),
        # Whether GAIA's feature tests ran on this chat model at this size.
        "measured": setup.measured,
        "part_ids": list(hm.PARTS),
        "modes": {m: hm.mode_parts(m) for m in hm.MODES},
        "applies_to": {p: list(h) for p, h in hm.APPLIES_TO.items()},
        "harness": harness,
        "saved_mb": setup.saved_mb(harness, in_use),
        "mode_saved_mb": {
            m: hm.resolve(m, {}).saved_mb(harness, in_use) for m in hm.MODES
        },
        "busy": bool(run_manager.active_sessions()),
    }


def _refuse_while_busy() -> None:
    refuse_while_busy(
        "features",
        "GAIA is still setting up. Change features once setup has finished.",
        "GAIA is answering in a chat, and changing features restarts the "
        "agent. Let it finish or stop it, then change features.",
    )


def _free(kind: str, why: str, only: Optional[set] = None) -> list:
    """Unload the loaded models of *kind* (``embedding`` or ``llm``).

    *only* limits it to those model ids, so a model another app loaded on the
    user's own server stays. Returns what could not be freed, as sentences: the
    setting is already saved, so the caller reports these rather than failing.
    """
    from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

    client = LemonadeClient(verbose=False)
    try:
        loaded = (client.health_check() or {}).get("all_models_loaded") or []
    except LemonadeClientError as e:
        return [
            f"Could not ask the model server what is loaded ({e}), so nothing was unloaded."
        ]
    failed = []
    for m in loaded:
        if m.get("type") != kind or not m.get("model_name"):
            continue
        if only is not None and not any(
            hm._same_model(m["model_name"], o) for o in only
        ):
            continue
        try:
            client.unload_model(m["model_name"], ignore_if_not_loaded=True)
            logger.info("Unloaded %s: %s", m["model_name"], why)
        except LemonadeClientError as e:
            failed.append(f"Could not unload {m['model_name']}: {e}")
    return failed


def _gaia_chat_models(db) -> set:
    """Every id GAIA may have loaded as the chat model, both builds of each."""
    cfg = GaiaConfig.load()
    ids = {cfg.default_model, cfg.last_model}
    if db is not None:
        ids |= {db.get_setting(k) for k in _DB_MODEL_SETTINGS}
    ids = {i.strip() for i in ids if i and i.strip()}
    return ids | {t for i in ids for t in (hm.text_twin(i), hm.vision_original(i)) if t}


def can_use_twin(twin: str) -> Optional[str]:
    """Register *twin* with the model server; None once chat can run on it.

    The twin is the original's own file under another name, so registering it
    downloads nothing. Until the original is downloaded, chat stays on it.
    """
    from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

    original = hm.vision_original(twin)
    client = LemonadeClient(verbose=False)
    try:
        listed = (client.list_models(show_all=True) or {}).get("data") or []

        def downloaded(model: Optional[str]) -> bool:
            return any(
                hm._same_model(m.get("id"), model) and m.get("downloaded") is True
                for m in listed
            )

        if downloaded(twin):
            return None
        if not downloaded(original):
            return (
                f"{_display_name(original)} isn't downloaded yet, so chat keeps "
                "using it with image reading until it is."
            )
        client.pull_model(twin)
    except LemonadeClientError as e:
        return (
            f"The model server could not set up {_display_name(twin)} ({e}), so "
            f"chat keeps using {_display_name(original)}."
        )
    logger.info("Registered %s with the model server", twin)
    return None


def follow_image_reading(
    db, setup: hm.HarnessSetup
) -> Tuple[Optional[Tuple[str, str]], List[str]]:
    """Point every saved chat model at the build *setup* runs.

    Returns ``((was, now) for the model chat runs, or None, problems)``.
    """
    changes, problems = hm.sync_chat_model(setup, can_use_twin)
    moved = changes.get("last_model") or changes.get("default_model")
    if db is not None:
        for key in _DB_MODEL_SETTINGS:
            was = (db.get_setting(key) or "").strip()
            if not was:
                continue
            now, problem = hm.follow_image_reading(setup, was, can_use_twin)
            if problem and problem not in problems:
                problems.append(problem)
            if now != was:
                db.set_setting(key, now)
                if key == "custom_model":
                    moved = (was, now)
    return moved, problems


def apply_change(before: hm.HarnessSetup, after: hm.HarnessSetup, db=None) -> list:
    """Make the running GAIA follow *after*: new agents, and free what is now unused.

    Returns what could not be freed (see :func:`_free`).
    """
    from gaia.daemon.sidecars.errors import SidecarError
    from gaia.ui._chat_helpers import evict_all_session_agents
    from gaia.ui.security import FLAGSHIP_AGENT_ID
    from gaia.ui.sidecar import daemon_client

    evict_all_session_agents()
    try:
        daemon_client.stop_sidecar(FLAGSHIP_AGENT_ID)
    except SidecarError as e:
        raise HTTPException(
            status_code=500,
            detail={
                "status": "features_restart_failed",
                "message": (
                    f"The features were saved, but the running agent could not be "
                    f"restarted: {e} Restart GAIA for them to take effect."
                ),
            },
        ) from e
    harness = _harness_in_use()
    failed = []
    # Not only when *before* needed it: setup's own test leaves it loaded on gaiacpp.
    if not after.needs_embedder(harness):
        failed += _free("embedding", "no feature that is on uses it")
    reload_chat = before.on("full_model_server") != after.on("full_model_server")
    if reload_chat or before.on("image_reading") != after.on("image_reading"):
        failed += _free(
            "llm", "the chat model's settings changed", only=_gaia_chat_models(db)
        )
        _reload_chat_model(db)
    return failed


def _reload_chat_model(db) -> None:
    """Load the chat model again with the new settings.

    Left unloaded, the native agent loads it itself on the next message, at its
    own window and without GAIA's model-server settings.
    """
    from gaia.ui import warmup

    from .providers import cloud_provider_name

    model = (db.get_setting("custom_model") or "").strip() if db is not None else ""
    model = model or GaiaConfig.load().default_model
    if model and cloud_provider_name(model) is None:
        warmup.request_warm_up("features change", fresh=True, model=model)


# Whether the notice is due for this server process, worked out on the first
# call and kept: None until then. /api/harness is read by several parts of the
# app, not only the notice (Settings, the Memory pane, the document library and
# the search-model check), so the launch is recorded once per process rather
# than on every read, or whichever screen reads first would use the notice up
# without showing it. POST /api/harness/notice and a /features change still
# clear it, through features_notice_seen.
_launch_due: Optional[bool] = None


def _record_launch(setup: hm.HarnessSetup) -> bool:
    """Record the mode this launch runs; return whether the notice is due.

    The notice tells someone whose features dropped: an earlier launch ran
    Full, and GAIA now picks less for this PC. A first launch ran nothing
    earlier, so it is not told; one already below Full counts as told, and
    one that runs Full keeps the notice for a later drop.

    Runs once per server process, on the first call; later calls return the
    answer the first one worked out, so the record is written once and GET
    stays a read.
    """
    global _launch_due
    if _launch_due is None:
        cfg = GaiaConfig.load()
        ran_before = cfg.harness_last_mode is not None
        below_full = setup.mode != "full"
        _launch_due = (
            ran_before
            and cfg.harness_last_mode == "full"
            and setup.auto
            and below_full
            and not cfg.features_notice_seen
        )
        save: Dict[str, Any] = {"harness_last_mode": setup.mode}
        # A first launch already below Full has nothing earlier to have dropped
        # from, so it counts as told. One that runs Full keeps the notice for a
        # later drop.
        if not ran_before and below_full:
            save["features_notice_seen"] = True
        GaiaConfig.save_keys(save)
    return _launch_due


def _notice_due(setup: hm.HarnessSetup) -> bool:
    """Whether this read of /api/harness carries the notice.

    Due for the launch, and not yet cleared by the user. Reading the config
    here is what lets POST /api/harness/notice and a /features change clear
    the notice for the next read.
    """
    return _record_launch(setup) and not GaiaConfig.load().features_notice_seen


@router.get("/api/harness")
def get_features(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    try:
        setup = hm.current(_model_in_use(db))
        return _view(setup, _notice_due(setup), db)
    except (GaiaConfigError, ValueError) as e:
        raise HTTPException(
            status_code=500, detail={"status": "features_unreadable", "message": str(e)}
        ) from e


# Changes which tools the agent on this PC gets.
@router.put(
    "/api/harness",
    dependencies=[Depends(require_ui_header), Depends(require_local_pc)],
)
def update_features(
    body: FeaturesUpdate, db: ChatDatabase = Depends(get_db)
) -> Dict[str, Any]:
    mode: Optional[str] = None if body.mode == AUTO else body.mode
    cfg = GaiaConfig.load()
    in_use = _model_in_use(db)
    try:
        unknown = sorted(set(body.overrides) - set(hm.PARTS))
        if unknown:
            raise ValueError(
                f"Unknown feature {', '.join(unknown)}. The features are "
                f"{', '.join(hm.PARTS)}."
            )
        after = hm.resolve(
            mode,
            body.overrides,
            ram_gb=hm.installed_ram_gb(),
            chat_model=in_use,
            cloud=hm.runs_in_the_cloud(cfg.run_mode, in_use),
        ).for_model(in_use)
    except ValueError as e:
        raise HTTPException(
            status_code=422, detail={"status": "features_invalid", "message": str(e)}
        ) from e
    global _apply_pending
    before = hm.current(in_use)
    if not _apply_pending and (before.auto, before.mode, before.overrides) == (
        after.auto,
        after.mode,
        after.overrides,
    ):
        return {**_view(after, db=db), "not_freed": [], "chat_model_changed": None}
    _refuse_while_busy()
    GaiaConfig.save_keys(
        {
            "harness_mode": mode,
            "harness_parts": after.overrides,
            # A choice made here answers the notice.
            "features_notice_seen": True,
        }
    )
    logger.info(
        "Features set: %s%s %s",
        after.mode,
        " (automatic)" if after.auto else "",
        after.overrides or "",
    )
    moved, problems = follow_image_reading(db, after)
    if moved:
        from .providers import clear_restore_notice

        clear_restore_notice()
    _apply_pending = True
    failed = problems + apply_change(before, after, db)
    _apply_pending = False
    for line in failed:
        logger.warning("Features changed, but %s", line)
    return {
        **_view(after, db=db),
        "not_freed": failed,
        "chat_model_changed": (
            {"from": _display_name(moved[0]), "to": _display_name(moved[1])}
            if moved
            else None
        ),
    }


@router.post("/api/harness/notice", dependencies=[Depends(require_ui_header)])
def notice_seen(db: ChatDatabase = Depends(get_db)) -> Dict[str, Any]:
    """The user read the one-time notice and kept what GAIA chose."""
    try:
        GaiaConfig.save_keys({"features_notice_seen": True})
        return {
            **_view(hm.current(), db=db),
            "not_freed": [],
            "chat_model_changed": None,
        }
    except (GaiaConfigError, ValueError) as e:
        raise HTTPException(
            status_code=500, detail={"status": "features_unreadable", "message": str(e)}
        ) from e


def settle(free_models: bool, db=None) -> None:
    """Make GAIA as it starts follow the features that run.

    Points the saved chat model at its text-only build while image reading is
    off. With *free_models* (after setup, whose own test loads every model), it
    also unloads the search model when nothing that is on uses it.
    """
    setup = hm.current()
    for line in follow_image_reading(db, setup)[1]:
        logger.info("Image reading is off, but %s", line)
    if free_models and not setup.needs_embedder(_harness_in_use()):
        for line in _free("embedding", "no feature that is on uses it"):
            logger.warning("After setup, %s", line)


def after_model_pick(db, before: hm.HarnessSetup) -> Optional[str]:
    """A chat model was just picked: make the features follow it.

    Automatic may land on another mode for the new model, and a model picked
    while image reading is off runs as its text-only build. Returns the id chat
    now runs when that differs from the pick.
    """
    after = hm.current()
    moved, problems = follow_image_reading(db, after)
    for line in problems:
        logger.info("Image reading is off, but %s", line)
    # What the model alone rules out, a running agent leaves out by itself.
    if before.launch_parts != after.launch_parts:
        for line in apply_change(before, after, db):
            logger.warning("The model changed the features, but %s", line)
    return moved[1] if moved else None


def features_changed(
    before: hm.HarnessSetup, after: hm.HarnessSetup
) -> Optional[Dict[str, Any]]:
    """What a model switch changed, for the one line the app shows; None for nothing."""
    harness = _harness_in_use()
    moved = [
        p
        for p in hm.PARTS
        if before.parts[p] != after.parts[p] and harness in hm.APPLIES_TO[p]
    ]
    if not moved:
        return None
    return {
        "mode": after.mode,
        "reason": after.auto_reason,
        "turned_on": [p for p in moved if after.parts[p]],
        "turned_off": [p for p in moved if not after.parts[p]],
    }


def refuse_documents_when_off() -> None:
    """409 when the document library is off, before anything loads the search model."""
    if hm.current().on("document_search"):
        return
    raise HTTPException(
        status_code=409,
        detail={
            "status": "features_documents_off",
            "message": (
                "The document library is turned off under Settings › Abilities. "
                "Turn Document search on there to add documents."
            ),
        },
    )
