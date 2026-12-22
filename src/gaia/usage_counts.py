# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Count this install, if its user said yes, without identifying it.

Off until the user turns it on. This PC remembers when it was last counted and
says only "this is my first count today / this week / this month", so the server
can add up active installs with no ID to tell them apart. :func:`build_payload`
is everything that is ever sent. What it is for and what was rejected:
``docs/plans/usage-counts.md``; for users: ``docs/guides/privacy.mdx``.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from gaia.config import GaiaConfig, GaiaConfigError
from gaia.home import gaia_home
from gaia.logger import get_logger
from gaia.utils.file_lock import write_text_atomic

log = get_logger(__name__)

URL = "https://hub.amd-gaia.ai/usage"
STATE_FILE = "usage-counts.json"
#: Every key of the one message; Settings shows a line for each.
PAYLOAD_KEYS = ("v", "app", "version", "os", "first", "age")

FIRST_CHECK_S = 10.0
CHECK_EVERY_S = 3600.0
TIMEOUT_S = (5.0, 5.0)

#: Set to anything but an "off" word, these stop every send.
_OPT_OUT_VARS = ("DO_NOT_TRACK", "GAIA_NO_USAGE_COUNTS")
_CI_VARS = ("CI", "GITHUB_ACTIONS")
_OFF_WORDS = frozenset({"", "0", "false", "no", "off"})

#: What the server accepts: a release or a release candidate, never a dev build.
_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-rc\.\d+|rc\d+)?$")

# Guards the setting and the state file together, so turning counts off can't
# lose a race with a send that is finishing.
_LOCK = threading.Lock()
_SENDING = threading.Lock()
#: The UTC day this process last tried to send; a failure waits for the next.
_tried_on: Optional[date] = None


class UsageCountsError(Exception):
    """The local state file can't be read or removed."""


def state_path() -> Path:
    return gaia_home() / STATE_FILE


@lru_cache(maxsize=1)
def _build() -> Dict[str, Optional[str]]:
    from gaia.version import build_info

    return build_info()


def _today() -> date:
    return datetime.now(timezone.utc).date()


def blocked_by() -> Optional[Dict[str, str]]:
    """What stops this install from ever being counted, whatever the setting.

    ``{"kind": "env", "name": <variable>}``, ``{"kind": "dev_build"}``,
    ``{"kind": "test"}`` or ``None``.
    """
    for name in _OPT_OUT_VARS:
        if os.environ.get(name, "").strip().lower() not in _OFF_WORDS:
            return {"kind": "env", "name": name}
    for name in _CI_VARS:
        if os.environ.get(name):
            return {"kind": "env", "name": name}
    if "pytest" in sys.modules or "PYTEST_CURRENT_TEST" in os.environ:
        return {"kind": "test"}
    build = _build()
    published = build["kind"] in ("release", "release_candidate")
    if not published or not _VERSION.match(build["version"] or ""):
        return {"kind": "dev_build"}
    return None


def _load_state() -> Dict[str, Any]:
    """The saved state, ``{}`` before the first count."""
    path = state_path()
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        date.fromisoformat(state["first_counted"])
        date.fromisoformat(state["last_sent"])
        if not isinstance(state["last_payload"], dict):
            raise ValueError("last_payload is not an object")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise UsageCountsError(
            f"Can't read {path}: {e!r}. Turn usage counts off and on again in "
            "Settings › Safety and privacy › Privacy to start it afresh."
        ) from e
    return state


def _delete_state() -> None:
    path = state_path()
    try:
        path.unlink(missing_ok=True)
    except OSError as e:
        raise UsageCountsError(f"Can't delete {path}: {e}. Delete it by hand.") from e


def first_periods(last_sent: Optional[date], today: date) -> List[str]:
    """The periods *today* is the first count in: UTC day, Monday week, month."""
    if last_sent is None:
        return ["day", "week", "month"]
    if today <= last_sent:  # already counted today, or the clock went back
        return []
    periods = ["day"]
    if today.isocalendar()[:2] != last_sent.isocalendar()[:2]:
        periods.append("week")
    if (today.year, today.month) != (last_sent.year, last_sent.month):
        periods.append("month")
    return periods


def install_age(first_counted: Optional[date], today: date) -> str:
    """``new`` for days 1-7 since the first count, ``month`` for 8-35, else ``older``."""
    day = 1 if first_counted is None else (today - first_counted).days + 1
    if day <= 7:
        return "new"
    return "month" if day <= 35 else "older"


def _os_name() -> str:
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")


def build_payload(state: Dict[str, Any], today: date) -> Optional[Dict[str, Any]]:
    """The whole message for *today*, or ``None`` when it was already counted."""
    first_counted, last_sent = (
        date.fromisoformat(state[key]) if state else None
        for key in ("first_counted", "last_sent")
    )
    first = first_periods(last_sent, today)
    if not first:
        return None
    return {
        "v": 1,
        "app": "desktop",
        "version": _build()["version"],
        "os": _os_name(),
        "first": first,
        "age": install_age(first_counted, today),
    }


def _post(payload: Dict[str, Any]) -> None:
    """Send *payload*; raises ``requests.RequestException`` unless it was counted."""
    import requests

    with requests.Session() as session:
        # Only these headers: requests' own would add its version, and an auth
        # hook that does nothing keeps a .netrc login from being attached.
        session.headers.clear()
        response = session.post(
            URL,
            data=json.dumps(payload, separators=(",", ":")),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "gaia-usage-counts",
            },
            auth=lambda request: request,
            timeout=TIMEOUT_S,
            allow_redirects=False,
        )
    if response.status_code != 204:
        raise requests.HTTPError(f"HTTP {response.status_code} from {URL}")


def send_if_due() -> bool:
    """Count this install if it is allowed and due today. True when it was counted."""
    global _tried_on
    import requests

    if blocked_by() or not _SENDING.acquire(blocking=False):
        return False
    try:
        with _LOCK:
            if GaiaConfig.load().usage_counts is not True:
                _delete_state()  # turned off outside Settings
                return False
            state = _load_state()
        today = _today()
        payload = build_payload(state, today)
        if payload is None or _tried_on == today:
            return False
        _tried_on = today
        _post(payload)
        with _LOCK:
            if GaiaConfig.load().usage_counts is not True:
                return True  # turned off while sending: keep nothing
            saved = {
                "first_counted": state.get("first_counted", today.isoformat()),
                "last_sent": today.isoformat(),
                "last_payload": payload,
            }
            write_text_atomic(state_path(), json.dumps(saved, indent=2) + "\n")
        return True
    except requests.RequestException as e:
        log.debug("Usage count not sent; trying again tomorrow: %s", e)
        return False
    except (GaiaConfigError, UsageCountsError, OSError) as e:
        # A background thread has no caller to raise to: the log is where it shows.
        log.warning("Usage counts: %s", e)
        return False
    finally:
        _SENDING.release()


def _send_soon() -> None:
    # Daemon: a slow network never holds up the app or its shutdown.
    threading.Thread(target=send_if_due, name="usage-counts", daemon=True).start()


def start() -> Optional[threading.Event]:
    """Check now and hourly in the background. Set the returned event to stop.

    ``None`` when this install can never be counted: no thread is started.
    """
    if blocked_by():
        return None
    stop = threading.Event()

    def run() -> None:
        wait = FIRST_CHECK_S
        while not stop.wait(wait):
            send_if_due()
            wait = CHECK_EVERY_S

    threading.Thread(target=run, name="usage-counts", daemon=True).start()
    return stop


def set_enabled(enabled: bool) -> None:
    """Save the user's answer. No also deletes everything kept about counting."""
    global _tried_on
    with _LOCK:
        GaiaConfig.save_key("usage_counts", enabled)
        if not enabled:
            _delete_state()
    if enabled:
        _tried_on = None
        _send_soon()


def mark_asked() -> bool:
    """Record that the question is being shown, as a no until they say yes.

    False when it was already asked or answered, so it is never shown twice.
    """
    asked = False

    def claim(doc: Dict[str, Any]) -> None:
        nonlocal asked
        if doc.get("usage_counts") is None:
            doc["usage_counts"] = False
            asked = True

    with _LOCK:
        GaiaConfig.edit_doc(claim)
    return asked


def status() -> Dict[str, Any]:
    """What Settings and the one-time question show."""
    enabled = GaiaConfig.load().usage_counts
    state: Dict[str, Any] = {}
    error = None
    if enabled:
        try:
            with _LOCK:
                state = _load_state()
        except UsageCountsError as e:
            log.warning("Usage counts: %s", e)
            error = str(e)
    return {
        "enabled": enabled,
        "blocked_by": blocked_by(),
        "example": build_payload({}, _today()),
        "last_payload": state.get("last_payload"),
        "last_sent": state.get("last_sent"),
        "error": error,
    }
