# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Whether a chat model runs on this PC, and the one to use for data that stays here."""

from __future__ import annotations

from typing import Optional

from gaia.llm.hybrid import (
    HybridConfigError,
    candidate_models,
    is_hybrid_model,
)
from gaia.logger import get_logger

logger = get_logger(__name__)


class LocalModelError(RuntimeError):
    """No local model can be used. ``model`` is the one that was refused."""

    def __init__(self, model: str, reason: str):
        super().__init__(f"'{model}' {reason}")
        self.model = model


class LocalModelUncheckedError(LocalModelError):
    """Lemonade's model list couldn't be read; the cause is chained."""

    def __init__(self, model: str):
        super().__init__(
            model, "couldn't be checked: Lemonade's model list didn't load"
        )


class NotALocalModelError(LocalModelError):
    """The default chat model isn't one this PC runs."""

    def __init__(self, model: str):
        super().__init__(model, "isn't a model this PC runs")


class LocalModelNotDownloadedError(LocalModelError):
    """The model would have to be downloaded first."""

    def __init__(self, model: str):
        super().__init__(model, "isn't downloaded on this PC")


def cloud_provider_of(model_id: str) -> Optional[str]:
    """Classify *model_id*, also recognising cloud ids already seen in the catalog.

    ``hybrid`` is cloud when any model it may route to is: some turns leave the PC.

    Raises:
        HybridConfigError: *model_id* is ``hybrid`` and its settings are unusable.
    """
    from gaia.llm.lemonade_client import cloud_model_provider, is_cloud_model

    if is_hybrid_model(model_id):
        providers = (cloud_provider_of(m) for m in candidate_models(model_id))
        return next(filter(None, providers), None)
    metadata = {"recipe": "cloud"} if is_cloud_model(model_id) else None
    return cloud_model_provider(model_id, metadata)


def runs_on_this_pc(model_id: Optional[str], *, catalog: Optional[dict] = None) -> bool:
    """True only when *model_id* is confirmed to run locally; for data that stays here.

    A model GAIA declares in ``MODELS`` (exact id) is local without a network
    call unless a supplied catalog says otherwise. Every other id must pass
    the Local only rule. Each catalog entry it names must have a known local
    recipe, so an unlisted id, a ``collection.*`` router or an id also listed
    as cloud all count as leaving the PC.

    Raises:
        LemonadeClientError: the catalog couldn't be read, or wasn't a model list.
    """
    from gaia.llm.lemonade_client import MODELS, LemonadeClient, LemonadeClientError
    from gaia.llm.local_only import recipes_confirm_local, recipes_in_catalog

    model_id = (model_id or "").strip()
    if not model_id or model_id.lower().startswith("claude"):
        return False
    if cloud_provider_of(model_id):
        return False
    declared = any(req.model_id == model_id for req in MODELS.values())
    if declared and catalog is None:
        return True

    def fetch_catalog() -> dict:
        listing = catalog
        if listing is None:
            listing = LemonadeClient(verbose=False).list_models(show_all=True)
        data = listing.get("data") if isinstance(listing, dict) else None
        if not isinstance(data, list) or not all(isinstance(e, dict) for e in data):
            raise LemonadeClientError(
                "Lemonade's model list came back in an unexpected shape, so GAIA "
                f"can't confirm '{model_id}' runs on this PC. Restart Lemonade in "
                "Settings > Models > Setup and try again."
            )
        return listing

    recipes = recipes_in_catalog(model_id, {}, fetch_catalog)
    if declared and recipes == [None]:
        return True
    if not recipes_confirm_local(recipes):
        return False
    # Reading the catalog records the cloud ids it lists.
    return not cloud_provider_of(model_id)


def downloaded_on_this_pc(model_id: str, *, catalog: Optional[dict] = None) -> bool:
    """True when the supplied or default Lemonade catalog lists a downloaded copy.

    Raises:
        LemonadeClientError: the catalog couldn't be read, or wasn't a model list.
    """
    from gaia.llm.lemonade_client import LemonadeClient, _model_ids_match

    # list_models raises on anything but {"data": [{...}, ...]}.
    if catalog is None:
        catalog = LemonadeClient(verbose=False).list_models(show_all=True)
    # Match recipes_in_catalog: an exact id takes precedence over aliases.
    # Otherwise any matching entry could be served, so all must be on disk.
    entries = catalog["data"]
    matches = [entry for entry in entries if entry.get("id") == model_id] or [
        entry for entry in entries if _model_ids_match(entry.get("id"), model_id)
    ]
    return bool(matches) and all(entry.get("downloaded") is True for entry in matches)


def local_chat_model() -> str:
    """The downloaded local chat model to use for data that must stay on this PC.

    The model chat runs, so no second one loads; the machine's default when that
    pick is a cloud one. Never a model Lemonade would download on first use.

    Raises:
        LocalModelError: a subclass naming what is wrong with the model.
    """
    from gaia.llm.hybrid import start_model
    from gaia.llm.lemonade_client import (
        LemonadeClientError,
        resolve_chat_model,
        resolve_default_chat_model,
    )

    model = resolve_default_chat_model()
    try:
        try:
            picked = start_model(resolve_chat_model())
        except HybridConfigError as e:
            # The default stays local and on disk; say why the pick wasn't used.
            logger.warning("Using %s: the hybrid setting can't be read (%s)", model, e)
            picked = model
        if (
            picked != model
            and runs_on_this_pc(picked)
            and downloaded_on_this_pc(picked)
        ):
            return picked
        if picked != model:
            logger.info(
                "Using %s for on-PC work: the chat model %s isn't a downloaded "
                "local model",
                model,
                picked,
            )
        if not runs_on_this_pc(model):
            raise NotALocalModelError(model)
        if not downloaded_on_this_pc(model):
            raise LocalModelNotDownloadedError(model)
    except LemonadeClientError as e:
        raise LocalModelUncheckedError(model) from e
    return model
