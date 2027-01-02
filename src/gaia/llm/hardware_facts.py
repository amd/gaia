# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""This PC's hardware as Lemonade reports it, without waiting on the internet.

Lemonade looks up release files online inside ``GET /system-info``. With no
working internet each call takes up to a minute, and calls are answered one at
a time, so a chat that asks per message never gets its answer.

:func:`read_system_info` makes one request per server at a time and gives it a
few seconds. After that it answers with the hardware this PC's Lemonade last
reported, kept on disk, as long as the PC still has the same memory and GPUs.
Free memory is never kept: callers read it from the OS at the time of the check.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from gaia.logger import get_logger

log = get_logger(__name__)

#: How long a caller waits for a live answer when kept facts can stand in.
LIVE_WAIT_S = 3.0
#: How long a caller waits when this PC has no kept facts yet.
FIRST_READ_WAIT_S = 90.0
#: The same for a server on another PC, which never has kept facts.
REMOTE_READ_WAIT_S = 15.0
#: The same for one that leaves ``/health`` unanswered too: busy or hung, not offline.
SILENT_READ_WAIT_S = 15.0
#: The request itself outlives its callers, so its answer serves the next one.
REQUEST_TIMEOUT = (3.05, 180.0)
#: Lemonade finishes requests nobody waits for, so an unanswered one is not
#: repeated sooner than this.
RETRY_AFTER_S = 60.0

FACTS_FILE = Path("cache") / "lemonade-hardware.json"

#: The parts of ``/system-info`` that only change with the hardware or Lemonade.
_KEPT_KEYS = (
    "OS Version",
    "Processor",
    "Physical Memory",
    "devices",
    "unavailable_recipes",
)
#: Kept per backend: whether this PC can run it. Not its version or download.
_KEPT_BACKEND_KEYS = ("state", "message")


@dataclass
class _Request:
    started: float = field(default_factory=time.monotonic)
    done: threading.Event = field(default_factory=threading.Event)
    ended: float = 0.0
    info: Optional[Dict[str, Any]] = None
    error: Optional[BaseException] = None


_REQUESTS: Dict[Any, _Request] = {}
_LOCK = threading.Lock()
#: Held across a read-modify-write of the facts file.
_FILE_LOCK = threading.Lock()


def read_system_info(
    url: str,
    fetch: Callable[..., Dict[str, Any]],
    *,
    first_wait: Optional[float] = None,
    api_key: Optional[str] = None,
) -> Tuple[Dict[str, Any], bool]:
    """``(facts, live)`` for the Lemonade at *url*.

    *live* is True for its full ``/system-info`` body, and False for the kept
    hardware facts, which carry no download, disk or cloud state. *fetch* makes
    the request (``LemonadeClient.get_system_info``) and its errors are raised
    as they are, except "no answer", which kept facts replace. With none kept,
    waits up to *first_wait* seconds (:data:`FIRST_READ_WAIT_S`, or
    :data:`REMOTE_READ_WAIT_S` for a server on another PC, or
    :data:`SILENT_READ_WAIT_S` when it answers nothing at all) and then raises
    :class:`~gaia.llm.lemonade_client.LemonadeUnresponsiveError`.
    """
    from gaia.llm.lemonade_client import LemonadeUnresponsiveError, _is_local_url

    # A caller with its own key doesn't share a request, or its 401, with others.
    own = {"slot": (url, hash(api_key))} if api_key else {}
    request = _join_or_start(url, fetch, **own)
    if _wait_until(request, request.started + LIVE_WAIT_S):
        if request.error is None:
            return request.info, True
        if not isinstance(request.error, LemonadeUnresponsiveError):
            raise request.error
    kept = kept_facts(url)
    if kept is not None:
        log.info(
            "Lemonade has not answered /system-info; using the hardware it last "
            "reported for this PC"
        )
        return kept, False
    if first_wait is None:
        first_wait = REMOTE_READ_WAIT_S
        if _is_local_url(url):
            answers = _answers_health(url)
            first_wait = FIRST_READ_WAIT_S if answers else SILENT_READ_WAIT_S
    if _wait_until(request, request.started + first_wait):
        if request.error is None:
            return request.info, True
        if not isinstance(request.error, LemonadeUnresponsiveError):
            raise request.error
    # No cause and no "timeout": that reads as a slow model, and none was asked.
    raise LemonadeUnresponsiveError(
        "The model server is running but has not said what hardware this PC has. "
        "It looks up files online first, which is slow when the internet is not "
        "working. Try again in a minute, or reconnect to the internet once."
    ) from None


def _answers_health(url: str) -> bool:
    """False when the server at *url* leaves its health check unanswered."""
    from gaia.llm.lemonade_client import (
        LemonadeClient,
        LemonadeClientError,
        LemonadeUnresponsiveError,
    )

    try:
        LemonadeClient(base_url=url, verbose=False).health_check()
    except LemonadeUnresponsiveError:
        return False
    except LemonadeClientError as e:
        log.debug("Health check at %s answered with an error: %s", url, e)
    return True


def _wait_until(request: _Request, deadline: float) -> bool:
    return request.done.wait(max(0.0, deadline - time.monotonic()))


def _join_or_start(
    url: str, fetch: Callable[..., Dict[str, Any]], slot: Any = None
) -> _Request:
    """The request in flight for *url*, one that just went unanswered, or a new one."""
    from gaia.llm.lemonade_client import LemonadeUnresponsiveError

    slot = slot or url
    with _LOCK:
        request = _REQUESTS.get(slot)
        if request is not None:
            if not request.done.is_set():
                return request
            if (
                isinstance(request.error, LemonadeUnresponsiveError)
                and time.monotonic() - request.ended < RETRY_AFTER_S
            ):
                return request
        request = _REQUESTS[slot] = _Request()
    threading.Thread(
        target=_run, args=(request, url, fetch), name="lemonade-facts", daemon=True
    ).start()
    return request


def _run(request: _Request, url: str, fetch: Callable[..., Dict[str, Any]]) -> None:
    try:
        request.info = fetch(timeout=REQUEST_TIMEOUT)
    except BaseException as e:  # pylint: disable=broad-exception-caught
        # Handed to every waiting caller, which raises it.
        request.error = e
    request.ended = time.monotonic()
    request.done.set()
    if request.error is None:
        _keep(url, request.info)


# -- the kept facts --------------------------------------------------------------


def _facts_path() -> Path:
    from gaia.home import gaia_home

    return gaia_home() / FACTS_FILE


def _this_pc() -> Dict[str, Any]:
    """What must be unchanged for kept facts to still describe this PC."""
    from gaia.llm import model_fit

    return {"ram_gb": round(model_fit.ram_total_gb(), 1), "gpus": _os_gpus()}


def _os_gpus() -> List[str]:
    """The GPUs plugged in now, read without Lemonade. Empty on macOS."""
    if sys.platform == "win32":
        from gaia.llm.display_adapters import present_display_adapter_ids

        # PCI only: a USB monitor or remote desktop adds an adapter that is no GPU.
        return sorted(
            i for i in present_display_adapter_ids() if i.upper().startswith("PCI\\")
        )
    found = []
    for card in Path("/sys/class/drm").glob("card[0-9]*/device"):
        try:
            found.append(
                f"{(card / 'vendor').read_text().strip()}:"
                f"{(card / 'device').read_text().strip()}"
            )
        except OSError:
            continue  # A connector or a virtual card names no PCI device.
    return sorted(found)


def _is_gaias_server(url: str) -> bool:
    from urllib.parse import urlparse

    from gaia.llm.lemonade_client import gaia_lemonade_port

    try:
        port = urlparse(url).port
    except ValueError:
        return False
    return port is not None and port == gaia_lemonade_port()


def _read_file() -> Dict[str, Any]:
    path = _facts_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        log.warning("Ignoring unreadable %s: %s", path, e)
        return {}
    return data if isinstance(data, dict) else {}


def kept_facts(url: str) -> Optional[Dict[str, Any]]:
    """The hardware the Lemonade at *url* last reported, or None.

    None for a server on another PC, and once this PC's memory or GPUs changed.
    GAIA's own server is recognised whatever port it runs on now.
    """
    from gaia.llm.lemonade_client import _is_local_url

    if not _is_local_url(url):
        return None
    entries = _read_file()
    entry = entries.get(url)
    if entry is None and _is_gaias_server(url):
        entry = next(
            (e for e in entries.values() if isinstance(e, dict) and e.get("gaia")),
            None,
        )
    if not isinstance(entry, dict) or not isinstance(entry.get("info"), dict):
        return None
    try:
        unchanged = entry.get("pc") == _this_pc()
    except OSError as e:
        log.warning("Not using the kept hardware facts: %s", e)
        return None
    if not unchanged:
        log.info("This PC's memory or GPUs changed; not using its kept hardware facts")
        return None
    return entry["info"]


def _kept_recipes(recipes: Any) -> Dict[str, Any]:
    """Which engines run on this PC, without what an install or update changes."""
    kept = {}
    for name, entry in (recipes if isinstance(recipes, dict) else {}).items():
        if not isinstance(entry, dict):
            continue
        out = {k: entry[k] for k in ("default_backend", "display_name") if entry.get(k)}
        backends = entry.get("backends")
        if isinstance(backends, dict):
            out["backends"] = {
                backend: {k: b[k] for k in _KEPT_BACKEND_KEYS if k in b}
                for backend, b in backends.items()
                if isinstance(b, dict)
            }
        kept[name] = out
    return kept


def _keep(url: str, info: Any) -> None:
    """Save *info*'s hardware facts for a time Lemonade can't answer."""
    from gaia.daemon.paths import atomic_write_json
    from gaia.llm.lemonade_client import _is_local_url

    if not _is_local_url(url) or not isinstance(info, dict):
        return
    facts = {key: info[key] for key in _KEPT_KEYS if key in info}
    if not facts:
        return
    recipes = _kept_recipes(info.get("recipes"))
    if recipes:
        facts["recipes"] = recipes
    try:
        gaias = _is_gaias_server(url)
        entry = {"gaia": gaias, "pc": _this_pc(), "info": facts}
        with _FILE_LOCK:
            entries = _read_file()
            if entries.get(url) == entry:
                return
            if gaias:
                # Its port can change, so only the newest entry is its own.
                entries = {
                    k: v
                    for k, v in entries.items()
                    if not (isinstance(v, dict) and v.get("gaia"))
                }
            entries[url] = entry
            atomic_write_json(_facts_path(), entries)
    except (OSError, TypeError, ValueError) as e:
        log.warning("Could not save this PC's hardware facts: %s", e)
