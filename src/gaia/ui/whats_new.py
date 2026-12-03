# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The Agent UI's "What's new" list: once, on the first start after an update.

Only a final release shows it (``0.28.0``, never ``0.28.0rc3`` or a dev build),
and only after an update: a fresh install has no earlier version to compare.
Going from an RC to its final shows the final's list.

State lives in ``<GAIA home>/whats_new.json``:
``{"seen": "<version last run>", "shown": "<version whose list was shown>"}``.
``seen`` moves on only once the list is shown (or when no list is due), so an
update whose list never got a quiet moment still shows it next start.

The list itself is ``release_highlights.json`` beside this module, written from
the release's notes by ``util/release_versions.py --stamp``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

STATE_FILE = "whats_new.json"
HIGHLIGHTS_FILE = Path(__file__).with_name("release_highlights.json")

# Every app window asks the same backend, so one lock makes "shown" a compare-and-set.
_LOCK = threading.Lock()

_VERSION = re.compile(r"^v?(\d+(?:\.\d+)*)(.*)$")


class WhatsNewError(Exception):
    """The state file or the bundled list can't be read or written."""


def state_path() -> Path:
    from gaia.home import gaia_home

    return gaia_home() / STATE_FILE


def _current_version() -> str:
    from gaia.version import __version__

    return __version__


def _parse(version: str) -> Optional[Tuple[Tuple[int, ...], bool]]:
    """(release numbers, is_final), or None for a string that isn't a version."""
    m = _VERSION.match(str(version).strip())
    if not m:
        return None
    return tuple(int(p) for p in m.group(1).split(".")), m.group(2) == ""


def is_final(version: str) -> bool:
    parsed = _parse(version)
    return parsed is not None and parsed[1]


def _newer(current: str, previous: str) -> bool:
    """True when *current* is a later release than *previous* (a final beats its RCs)."""
    cur, prev = _parse(current), _parse(previous)
    if cur is None or prev is None:
        return False
    return (cur[0], cur[1]) > (prev[0], prev[1])


def _load(path: Path) -> Optional[Dict[str, Any]]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise WhatsNewError(f"Couldn't read {path}: {e}") from e
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise WhatsNewError(
            f"{path} is not valid JSON ({e}). Delete it and GAIA starts a new one."
        ) from e
    if not isinstance(data, dict):
        raise WhatsNewError(
            f"{path} should hold a JSON object. Delete it and GAIA starts a new one."
        )
    return data


def _save(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".whats_new.")
    except OSError as e:
        raise WhatsNewError(f"Couldn't write {path}: {e}") from e
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError as e:
        Path(tmp).unlink(missing_ok=True)
        raise WhatsNewError(f"Couldn't write {path}: {e}") from e


def load_highlights(version: str, path: Path = HIGHLIGHTS_FILE) -> Dict[str, Any]:
    """The bundled list for *version*. A list for another version is a build bug."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise WhatsNewError(
            f"Couldn't read the What's new list at {path}: {e}. The build is "
            "missing it; run `python util/release_versions.py --stamp`."
        ) from e
    if data.get("version") != version:
        raise WhatsNewError(
            f"The What's new list at {path} is for {data.get('version')!r}, but this "
            f"is GAIA {version}. Run `python util/release_versions.py --stamp` "
            "before building."
        )
    return data


def _due(state: Optional[Dict[str, Any]], version: str) -> bool:
    if state is None or not is_final(version) or state.get("shown") == version:
        return False
    seen = state.get("seen")
    return isinstance(seen, str) and _newer(version, seen)


def status(
    *,
    path: Optional[Path] = None,
    version: Optional[str] = None,
    highlights_path: Path = HIGHLIGHTS_FILE,
) -> Dict[str, Any]:
    """Whether to show the list now, and the list when it is due."""
    path = path or state_path()
    version = version or _current_version()
    with _LOCK:
        state = _load(path)
        due = _due(state, version)
        if not due and (state is None or state.get("seen") != version):
            # Fresh install, an RC, or no newer version: remember this one.
            _save(path, {"seen": version, "shown": (state or {}).get("shown")})
    return {
        "due": due,
        "version": version,
        "highlights": load_highlights(version, highlights_path) if due else None,
    }


def mark_shown(*, path: Optional[Path] = None, version: Optional[str] = None) -> bool:
    """Record that this version's list is being shown.

    False when it isn't due (already shown, maybe by another window), so the
    caller knows not to show it.
    """
    path = path or state_path()
    version = version or _current_version()
    with _LOCK:
        state = _load(path)
        if not _due(state, version):
            return False
        _save(path, {"seen": version, "shown": version})
        return True
