# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

import logging
import re
import subprocess
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as get_package_version_metadata
from pathlib import Path
from typing import Dict, Optional, Tuple

__version__ = "0.28.1"

# Lemonade version used across CI and installer
LEMONADE_VERSION = "2026.50.10"

# Oldest Lemonade Server GAIA runs against. Anything older is refused, and
# GAIA's own embedded server is upgraded on start. Raised by hand, never by a
# LEMONADE_VERSION bump.
LEMONADE_MIN_VERSION = "2026.44.1"


def base_version(version: str) -> str:
    """The release a version names, without its ``~``/``+`` build suffix.

    Lemonade's dev and PPA builds report ``2026.48.0~1809.2d1f23e4``; that is
    release ``2026.48.0``.
    """
    return re.split(r"[~+]", str(version).strip().lstrip("v"), maxsplit=1)[0].strip()


def parse_version(version: Optional[str]) -> Optional[Tuple[int, ...]]:
    """Parse a dotted version into a comparable int tuple, or None.

    Drops a build suffix first (see :func:`base_version`), so Lemonade's CalVer
    development builds (``2026.39.0~12.abc1234``) compare by their release
    instead of reading as unknown, and a suffix never leaks into a component.

    The frozen sidecars vendor their own copy — they cannot import this — and
    ``tests/unit/test_lemonade_calver.py`` holds them to it.
    """
    if not version:
        return None
    try:
        parts = base_version(version).split(".")[:3]
        return tuple(int(re.match(r"\s*(\d+)", p).group(1)) for p in parts)
    except (ValueError, IndexError, AttributeError):
        return None


def get_package_version() -> str:
    """Return the installed ``amd-gaia`` version, else this tree's ``__version__``.

    A source checkout or frozen binary has no package metadata; ``setup.py``
    builds the wheel version from ``__version__``, so it is the same answer.
    """
    try:
        return get_package_version_metadata("amd-gaia")
    except PackageNotFoundError:
        # stdlib logger on purpose: importing gaia.logger here installs handlers.
        logging.getLogger(__name__).debug(
            "amd-gaia package metadata not found; using source version %s",
            __version__,
        )
        return __version__


def get_git_hash(hash_length: int = 8, cwd: Optional[str] = None) -> str:
    """Get the current git hash.

    Args:
        hash_length: Length of the hash to return
        cwd: The checkout to ask; the current directory when None

    Returns:
        str: The git hash, or "" when this is not a git checkout or git is missing
    """
    try:
        git_hash = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
            cwd=cwd,
        ).strip()
        return git_hash[:hash_length]
    except (OSError, subprocess.SubprocessError) as e:
        logging.warning("Failed to get Git hash: %s", e)
        return ""


def runs_from_checkout() -> bool:
    """True when this code runs from a source checkout rather than a published build.

    Code outside any site-packages runs from a checkout, whatever the package
    metadata says; a frozen binary is a published build.
    """
    if getattr(sys, "frozen", False):
        return False
    here = {part.lower() for part in Path(__file__).resolve().parts}
    return not here & {"site-packages", "dist-packages"}


def checkout_root() -> Optional[Path]:
    """The source checkout this GAIA runs from (the folder holding ``cpp/``); else ``None``."""
    if not runs_from_checkout():
        return None
    # src/gaia/version.py -> the repository root.
    root = Path(__file__).resolve().parents[2]
    return root if (root / "cpp" / "CMakeLists.txt").is_file() else None


def build_info() -> Dict[str, Optional[str]]:
    """Which GAIA is running: a published ``release`` or ``release_candidate``,
    a ``local`` build installed from a wheel file, or ``source`` run from a
    checkout (with its commit). Read from what pip recorded at install time."""
    import json
    from importlib.metadata import distribution

    current = get_package_version()
    kind = "release"
    try:
        recorded = distribution("amd-gaia").read_text("direct_url.json")
    except PackageNotFoundError:
        # No package metadata at all: running straight from a checkout.
        recorded, kind = None, "source"
    if getattr(sys, "frozen", False):
        # A packaged build carries the build machine's own install record.
        recorded, kind = None, "release"
    if recorded:
        origin = json.loads(recorded)
        if (origin.get("dir_info") or {}).get("editable"):
            kind = "source"
        elif str(origin.get("url", "")).startswith("file:"):
            kind = "local"
    if runs_from_checkout():
        kind = "source"
    commit = None
    if kind == "source":
        # The metadata may belong to another install; a checkout's version is its own.
        current = __version__
        commit = get_git_hash(cwd=str(Path(__file__).resolve().parent)) or None
    rc = re.search(r"rc(\d+)$", current)
    if rc and kind == "release":
        kind = "release_candidate"
    return {
        "version": current,
        "kind": kind,
        "rc": rc.group(1) if rc else None,
        "commit": commit,
    }


# For regular package usage - just version number
version = get_package_version()
