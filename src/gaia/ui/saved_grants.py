# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

""" "Always allow" answers kept for every chat, across restarts.

A chat's own grants (:mod:`gaia.ui.permissions`) end with the chat or the
backend run. These are the ones the person chose to keep: answered at a prompt
with "in every chat" ticked, listed in Settings › Safety and privacy, and removed only
there. Each covers exactly what its prompt offered — the same narrow scope a
chat grant has (``gh issue list``, changes inside one folder), never a tool.

Two kinds of run consult them:

- **in-process** runs check a call against grant *families*
  (:func:`gaia.agents.base.tool_grants.grant_scope`), so a saved grant records
  its ``keys`` and :class:`~gaia.ui.permissions.SessionPermissions` hands them
  to each turn's handler.
- **relayed** runs (a sidecar agent such as gaiacpp) prompt with the tool and
  the scope the sidecar offers; :func:`allows` matches that pair exactly.

A damaged file is moved aside and reported once; until then nothing is
pre-approved, so the person is asked rather than silently trusted.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from gaia.automations.files import read_json_or_set_aside, write_json
from gaia.logger import get_logger

logger = get_logger(__name__)

WHAT = '"Always allow" rules'


#: Overrides where the saved grants live (tests point it at a tmp file).
STORE_ENV = "GAIA_ALWAYS_ALLOW_FILE"


def store_path() -> Path:
    """``~/.gaia/always_allow.json``; honours ``GAIA_ALWAYS_ALLOW_FILE`` and ``GAIA_HOME``."""
    from gaia.home import gaia_home

    override = os.environ.get(STORE_ENV, "").strip()
    if override:
        return Path(os.path.expanduser(override))
    return gaia_home() / "always_allow.json"


def grant_id(tool: str, scope: str, keys: Sequence[str] = ()) -> str:
    """The id one saved grant is listed and removed by.

    An in-process grant is named by the families it covers, since two calls can
    share a label; a relayed one by the scope its sidecar offered.
    """
    if keys:
        return "|".join(sorted(set(keys)))
    return f"sidecar:{tool}:{scope}"


def _read() -> Dict[str, Dict[str, Any]]:
    data = read_json_or_set_aside(store_path(), WHAT) or {}
    grants = data.get("grants")
    if not isinstance(grants, dict):
        return {}
    clean: Dict[str, Dict[str, Any]] = {}
    for gid, entry in grants.items():
        if not (isinstance(gid, str) and isinstance(entry, dict)):
            continue
        tool, scope = entry.get("tool"), entry.get("scope")
        if not (isinstance(tool, str) and tool and isinstance(scope, str) and scope):
            continue
        keys = entry.get("keys")
        at = entry.get("at")
        clean[gid] = {
            "tool": tool,
            "scope": scope,
            "label": str(entry.get("label") or scope),
            "keys": (
                [k for k in keys if isinstance(k, str) and k]
                if isinstance(keys, list)
                else []
            ),
            "at": (
                at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0
            ),
        }
    return clean


def _write(grants: Dict[str, Dict[str, Any]]) -> None:
    if grants:
        write_json(store_path(), {"version": 1, "grants": grants})
    else:
        store_path().unlink(missing_ok=True)


def saved() -> List[Dict[str, Any]]:
    """Every saved grant, oldest first: ``{key, tool, scope, label, keys, at}``.

    Raises :class:`~gaia.automations.files.StateFileError` when the file can't
    be read; a damaged one is moved aside and reported once.
    """
    grants = _read()
    rows = [{"key": gid, **entry} for gid, entry in grants.items()]
    rows.sort(key=lambda r: r["at"])
    return rows


def saved_or_none_on_error() -> List[Dict[str, Any]]:
    """:func:`saved` for a turn in flight: an unreadable file pre-approves nothing.

    Logged as an error; Settings › Safety and privacy reports it to the person.
    """
    from gaia.automations.files import StateFileError

    try:
        return saved()
    except StateFileError as exc:
        logger.error("Asking for every gated call: %s", exc)
        return []


def families() -> set:
    """The grant families every in-process turn starts with."""
    return {k for row in saved_or_none_on_error() for k in row["keys"]}


def allows(tool: str, scope: Optional[str]) -> bool:
    """True when a saved grant covers a relayed prompt for *tool* offering *scope*.

    Only grants saved from a relayed prompt count: an in-process one names its
    scope in GAIA's words, not the sidecar's.
    """
    if not tool or not scope:
        return False
    return any(
        row["tool"] == tool and row["scope"] == scope and not row["keys"]
        for row in saved_or_none_on_error()
    )


def save(
    tool: str, scope: str, label: str, keys: Sequence[str] = ()
) -> Tuple[str, bool]:
    """Keep one grant for every chat. Returns its id and whether it is new.

    Saving one that exists already changes nothing.
    """
    from gaia.utils.file_lock import file_lock

    if not tool or not scope:
        raise ValueError(
            "A saved grant needs the tool and the scope its prompt offered."
        )
    keys = sorted({k for k in keys if k})
    gid = grant_id(tool, scope, keys)
    with file_lock(store_path()):
        grants = _read()
        if gid in grants:
            return gid, False
        grants[gid] = {
            "tool": tool,
            "scope": scope,
            "label": label or scope,
            "keys": keys,
            "at": time.time(),
        }
        _write(grants)
    logger.info("Saved an always-allow for every chat: %s", label or scope)
    return gid, True


def remove(key: Optional[str] = None) -> List[Dict[str, Any]]:
    """Remove one saved grant, or all with *key* None. Returns what was removed."""
    from gaia.utils.file_lock import file_lock

    with file_lock(store_path()):
        grants = _read()
        targets = list(grants) if key is None else [key]
        removed = [{"key": k, **grants.pop(k)} for k in targets if k in grants]
        if removed:
            _write(grants)
    return removed
