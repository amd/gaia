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
import re
import stat
import uuid
from pathlib import Path
from typing import Optional

#: Lemonade's own value for "the Hugging Face default".
DEFAULT_MODELS_DIR = "auto"

#: How Lemonade's model folders start, from Hugging Face and from ModelScope.
_MODEL_PREFIXES = ("models--", "modelscope--models--")

#: What the system keeps on an otherwise empty drive. macOS adds a ``._`` twin
#: of a file on drives it can't store extra attributes on.
_DRIVE_ENTRY = re.compile(
    r"System Volume Information|\$RECYCLE\.BIN|lost\+found|\.Trash(?:es|-\d+)?"
    r"|\.Spotlight-V100|\.fseventsd|\.TemporaryItems|\.DocumentRevisions-V100|\._.+",
    re.IGNORECASE,
)


class ModelsFolderError(Exception):
    """The folder can't be used; the message says why and what to pick."""


def _has_models(folder: Path) -> bool:
    try:
        # os.path.isdir: Path.is_dir() raises for a link GAIA can't follow.
        return any(
            p.name.startswith(_MODEL_PREFIXES) and os.path.isdir(p)
            for p in folder.iterdir()
        )
    except OSError:
        return False


def _cant_open(folder: Path, e: OSError) -> ModelsFolderError:
    return ModelsFolderError(
        f"GAIA can't open {folder} ({e.strerror or e}). Choose a folder you can "
        "open and write to."
    )


def _other_file(folder: Path) -> Optional[str]:
    """The first thing in *folder* that a models folder or empty drive wouldn't hold."""
    from gaia.installer.uninstall_command import _HUB_FILE, _HUB_REPO

    try:
        names = sorted(p.name for p in folder.iterdir())
    except OSError as e:
        raise _cant_open(folder, e) from e
    for name in names:
        if name == ".locks" or _DRIVE_ENTRY.fullmatch(name):
            continue
        if not (_HUB_REPO.fullmatch(name) or _HUB_FILE.fullmatch(name)):
            return name
    return None


def resolve_models_folder(raw: str) -> Path:
    """The folder to use for *raw*: the folder of models in it, or itself if empty.

    Raises:
        ModelsFolderError: Not a full path, not a folder GAIA can open, or it
            holds other files and no models.
    """
    text = (raw or "").strip().strip('"')
    if not text:
        raise ModelsFolderError("Choose the folder to keep models in.")
    folder = Path(text).expanduser()
    if not folder.is_absolute():
        raise ModelsFolderError(
            f"{text} isn't a full path. Choose the folder, or paste its whole path."
        )
    try:
        is_folder = stat.S_ISDIR(folder.stat().st_mode)
    except PermissionError as e:
        raise _cant_open(folder, e) from e
    except OSError:
        is_folder = False
    if not is_folder:
        raise ModelsFolderError(f"{folder} isn't a folder on this PC.")
    for candidate in (folder, folder / "hub", folder / "huggingface" / "hub"):
        if _has_models(candidate):
            return candidate.resolve()
    other = _other_file(folder)
    if other:
        raise ModelsFolderError(
            f"{folder} has other files in it, such as {other}, and no Lemonade "
            "models. Choose an empty folder, or the folder that holds folders "
            "named models--…."
        )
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
