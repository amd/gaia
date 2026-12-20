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

The lists are ``release_highlights.json`` beside this module: the last few final
releases, newest first, each added from its notes by
``util/release_versions.py --stamp``. An update that skipped releases lists each
final after the last version run, newest first. The Terminal UI embeds the same
file and keeps the same state file, so a list shows once across both apps.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gaia.utils.file_lock import replace_retrying

STATE_FILE = "whats_new.json"
HIGHLIGHTS_FILE = Path(__file__).with_name("release_highlights.json")
RELEASES_URL = "https://amd-gaia.ai/docs/releases"

# Past these, an update that skipped releases points at the full notes instead.
MAX_RELEASES = 3
MAX_ITEMS_EACH = 5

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
        replace_retrying(tmp, path)
    except OSError as e:
        Path(tmp).unlink(missing_ok=True)
        raise WhatsNewError(f"Couldn't write {path}: {e}") from e


def load_highlights(
    version: str, seen: str, path: Path = HIGHLIGHTS_FILE
) -> Tuple[List[Dict[str, Any]], int]:
    """The lists of every final after *seen* up to *version*, newest first.

    Returns at most ``MAX_RELEASES`` lists (each cut to ``MAX_ITEMS_EACH`` items
    when there are several) and how many more releases were left out. A file
    without *version*'s list is a build bug.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise WhatsNewError(
            f"Couldn't read the What's new list at {path}: {e}. The build is "
            "missing it; run `python util/release_versions.py --stamp`."
        ) from e
    if isinstance(data, dict) and isinstance(data.get("releases"), list):
        entries = data["releases"]
    elif isinstance(data, dict) and "version" in data:
        entries = [data]  # The one-release shape before the history was kept.
    else:
        entries = []
    entries = [e for e in entries if isinstance(e, dict)]
    if not any(e.get("version") == version for e in entries):
        raise WhatsNewError(
            f"The What's new list at {path} has no entry for GAIA {version}. Run "
            "`python util/release_versions.py --stamp` before building."
        )
    listed = sorted(
        (
            e
            for e in entries
            if is_final(str(e.get("version")))
            and _newer(e["version"], seen)
            and not _newer(e["version"], version)
        ),
        key=lambda e: _parse(e["version"])[0],
        reverse=True,
    )
    shown = listed[:MAX_RELEASES]
    if len(shown) > 1:
        shown = [_cut(e) for e in shown]
    return shown, len(listed) - len(shown)


def _cut(entry: Dict[str, Any]) -> Dict[str, Any]:
    """*entry* with at most ``MAX_ITEMS_EACH`` items, new ones first."""
    new = list(entry.get("new") or [])
    fixed = list(entry.get("fixed") or [])
    keep_new = new[:MAX_ITEMS_EACH]
    keep_fixed = fixed[: MAX_ITEMS_EACH - len(keep_new)]
    dropped = len(new) - len(keep_new) + len(fixed) - len(keep_fixed)
    return {
        **entry,
        "new": keep_new,
        "fixed": keep_fixed,
        "more": int(entry.get("more") or 0) + dropped,
    }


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
    """Whether to show the lists now, and the lists when they are due."""
    path = path or state_path()
    version = version or _current_version()
    with _LOCK:
        state = _load(path)
        due = _due(state, version)
        if not due and (state is None or state.get("seen") != version):
            # Fresh install, an RC, or no newer version: remember this one.
            _save(path, {"seen": version, "shown": (state or {}).get("shown")})
    releases, earlier = (
        load_highlights(version, state["seen"], highlights_path) if due else (None, 0)
    )
    return {
        "due": due,
        "version": version,
        "releases": releases,
        "earlier": earlier,
        "releases_url": RELEASES_URL,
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
