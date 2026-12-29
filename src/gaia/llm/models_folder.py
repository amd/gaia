# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Choose the folder GAIA's own Lemonade keeps its models in.

Lemonade keeps downloads in a Hugging Face hub folder (``models--org--name``
inside), and every version since 10 uses that layout. Pointing GAIA's own
Lemonade's ``models_dir`` at an empty folder puts new downloads there, such as
on a bigger drive. Pointing it at the folder another Lemonade filled makes those
models count as downloaded under their usual names, so setup skips them.

Only GAIA's own server: a Lemonade the user runs keeps its own setting.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Optional

#: Lemonade's own value for "the Hugging Face default".
DEFAULT_MODELS_DIR = "auto"


class ModelsFolderError(Exception):
    """The folder can't be used; the message says why and what to pick."""


def _has_models(folder: Path) -> bool:
    try:
        return any(
            p.is_dir() and p.name.startswith("models--") for p in folder.iterdir()
        )
    except OSError:
        return False


def resolve_models_folder(raw: str) -> Path:
    """The folder to use for *raw*: itself, or the ``hub`` folder of models in it.

    Raises:
        ModelsFolderError: Not a full path, or not a folder.
    """
    text = (raw or "").strip().strip('"')
    if not text:
        raise ModelsFolderError("Choose the folder to keep models in.")
    folder = Path(text).expanduser()
    if not folder.is_absolute():
        raise ModelsFolderError(
            f"{text} isn't a full path. Choose the folder, or paste its whole path."
        )
    if not folder.is_dir():
        raise ModelsFolderError(f"{folder} isn't a folder on this PC.")
    for candidate in (folder, folder / "hub"):
        if candidate.is_dir() and _has_models(candidate):
            return candidate.resolve()
    return folder.resolve()


def _require_usable(folder: Path) -> None:
    """Raise :class:`ModelsFolderError` unless GAIA can save models in *folder*."""
    from gaia.installer.model_choice import _free_gb_at
    from gaia.llm.model_fit import DISK_RESERVE_GB

    # A real file: os.access() ignores a Windows folder's permissions.
    probe = folder / f".gaia-{uuid.uuid4().hex}.tmp"
    try:
        try:
            probe.write_bytes(b"gaia")
        finally:
            probe.unlink(missing_ok=True)
    except OSError as e:
        raise ModelsFolderError(
            f"GAIA can't save files in {folder} ({e.strerror or e}). Choose a "
            "folder you can write to."
        ) from e
    # Models already there still load from a full drive.
    if _has_models(folder):
        return
    free = _free_gb_at(folder)
    if free is not None and free < DISK_RESERVE_GB:
        raise ModelsFolderError(
            f"Only {free:.1f} GB is free where {folder} is, and GAIA needs at "
            f"least {DISK_RESERVE_GB:.0f} GB. Free some space there, or choose a "
            "folder on another drive."
        )


def models_cache_dir() -> Path:
    """Where Lemonade keeps models: the chosen folder, else the default."""
    chosen = chosen_models_folder()
    if chosen:
        return chosen
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def chosen_models_folder() -> Optional[Path]:
    """The folder the user chose, while GAIA runs its own server; else None."""
    from gaia.config import GaiaConfig
    from gaia.llm.lemonade_choice import MODE_GAIA, describe

    chosen = GaiaConfig.load().lemonade_models_dir
    if not chosen or describe()["mode"] != MODE_GAIA:
        return None
    return Path(chosen)


def _require_own_server() -> None:
    from gaia.llm.lemonade_choice import MODE_GAIA, describe

    if describe()["mode"] != MODE_GAIA:
        raise ModelsFolderError(
            "GAIA is using your own Lemonade Server, which keeps its models where "
            "it is set to. Change its models_dir there: lemonade config set "
            "models_dir=<folder>."
        )


def _set_live(models_dir: str) -> None:
    from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError

    client = LemonadeClient(verbose=False)
    root = client.base_url.split("/api/", 1)[0]
    try:
        client._send_request(
            "post", f"{root}/internal/set", {"models_dir": models_dir}, timeout=30
        )
    except LemonadeClientError as e:
        raise ModelsFolderError(
            f"GAIA's Lemonade Server at {root} didn't take the models folder: {e}"
        ) from e


def use_models_folder(raw: Optional[str]) -> Optional[Path]:
    """Keep models in *raw*'s folder, or None to go back to the default.

    The running server switches at once; the choice is saved so GAIA writes it
    into its Lemonade's config on every start.

    Raises:
        ModelsFolderError: The folder can't be used, GAIA isn't running its own
            server, or the server refused (nothing is saved).
    """
    from gaia.config import GaiaConfig, GaiaConfigError

    _require_own_server()
    folder = resolve_models_folder(raw) if raw is not None else None
    if folder:
        _require_usable(folder)
    _set_live(str(folder) if folder else DEFAULT_MODELS_DIR)
    try:
        GaiaConfig.save_keys({"lemonade_models_dir": str(folder) if folder else None})
    except GaiaConfigError as e:
        raise ModelsFolderError(
            f"Lemonade now uses {folder or 'its default folder'}, but GAIA couldn't "
            f"save the choice, so its next start goes back: {e}"
        ) from e
    return folder
