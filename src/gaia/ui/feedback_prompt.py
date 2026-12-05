# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""When the Agent UI asks, once per GAIA version, for a quick word of feedback.

Each version starts its own clock when GAIA first runs it (an update resets
it). Once the user has sent :data:`MIN_MESSAGES` messages on :data:`MIN_DAYS`
different days since then, the UI may ask once. Asking, or the user sending
feedback on their own, settles that version.

State lives in ``<GAIA home>/feedback_prompt.json``:
``{"version": "0.27.1", "since": "<ISO time>", "asked": "0.27.1" | null}``.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

MIN_MESSAGES = 30
MIN_DAYS = 3
STATE_FILE = "feedback_prompt.json"

# Every app window asks the same backend, so one lock makes "ask" a compare-and-set.
_LOCK = threading.Lock()


class FeedbackPromptError(Exception):
    """The prompt's state file can't be read or written."""


def state_path() -> Path:
    from gaia.home import gaia_home

    return gaia_home() / STATE_FILE


def _load(path: Path) -> Dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise FeedbackPromptError(f"Couldn't read {path}: {e}") from e
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise FeedbackPromptError(
            f"{path} is not valid JSON ({e}). Delete it and GAIA starts a new one."
        ) from e
    if not isinstance(data, dict):
        raise FeedbackPromptError(
            f"{path} should hold a JSON object. Delete it and GAIA starts a new one."
        )
    return data


def _save(path: Path, data: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".feedback_prompt.")
    except OSError as e:
        raise FeedbackPromptError(f"Couldn't write {path}: {e}") from e
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError as e:
        Path(tmp).unlink(missing_ok=True)
        raise FeedbackPromptError(f"Couldn't write {path}: {e}") from e


def _current_version() -> str:
    from gaia.version import __version__

    return __version__


def status(
    db: Any,
    *,
    path: Optional[Path] = None,
    version: Optional[str] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Whether to ask now, starting this version's clock the first time it is seen."""
    path = path or state_path()
    version = version or _current_version()
    now = now or datetime.now(timezone.utc)
    with _LOCK:
        state = _load(path)
        if state.get("version") != version or not isinstance(state.get("since"), str):
            state = {
                "version": version,
                "since": now.isoformat(),
                "asked": state.get("asked"),
            }
            _save(path, state)
    messages, days = db.user_activity(state["since"])
    asked = state.get("asked") == version
    return {
        "due": not asked and messages >= MIN_MESSAGES and days >= MIN_DAYS,
        "asked": asked,
        "version": version,
        "since": state["since"],
        "messages": messages,
        "days": days,
        "min_messages": MIN_MESSAGES,
        "min_days": MIN_DAYS,
    }


def mark_asked(
    *,
    path: Optional[Path] = None,
    version: Optional[str] = None,
    now: Optional[datetime] = None,
) -> bool:
    """Settle this version: the UI asked, or the user sent feedback on their own.

    False when it was already settled, so a second window knows not to ask.
    """
    path = path or state_path()
    version = version or _current_version()
    with _LOCK:
        state = _load(path)
        if state.get("version") != version or not isinstance(state.get("since"), str):
            state = {
                "version": version,
                "since": (now or datetime.now(timezone.utc)).isoformat(),
            }
        if state.get("asked") == version:
            return False
        state["asked"] = version
        _save(path, state)
        return True
