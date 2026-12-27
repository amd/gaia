# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Per-agent activations ledger at ``<gaia_home>/connectors/activations.json``
(``~/.gaia/connectors/activations.json`` unless ``GAIA_HOME`` moves it).

Activations are the second axis of the connectors authorization model, and
they apply to **MCP-server connectors only**. The first axis is
:mod:`gaia.connectors.grants` — "agent X is *allowed* to use connector Y's
credentials" — and it applies to every connector type. Activations answer
a narrower question: "agent X *currently has* MCP connector Y's tools
surfaced in its toolset."

A tool from an MCP connector is visible to an agent if and only if::

    grant exists for (connector_id, agent_id)  AND  is_agent_active(...)

OAuth connectors (e.g. Google) have no MCP tool surface — agents reach them
through native Python ``@tool`` functions that call ``get_credential_sync``
directly — so this ledger does not apply to them. The orchestration layer
(:func:`gaia.connectors.api.activate` / :func:`gaia.connectors.api.deactivate`)
enforces that invariant by rejecting non-``mcp_server`` connector ids with
``ConfigurationError``; this module itself stays type-agnostic so the ledger
remains a pure key/value store.

Activations default to **False** when absent — least-privilege opt-in. The
ledger only stores explicit True/False entries; an unknown ``(connector_id,
agent_id)`` pair returns ``is_agent_active == False``.

One default differs: an MCP server the user added to ``mcp_servers.json``
themselves (its id is not in the connector catalog) is on for the flagship
until they turn it off — see :func:`is_mcp_server_active`. Writing the entry
was the user's opt-in, and the ledger has no other way to learn about a
project-local file. Turning one off stores an explicit ``false``.

Schema::

    {
      "version": 1,
      "activations": {
        "<connector_id>": {
          "<namespaced_agent_id>": true
        }
      }
    }

``version`` reserves a forward-compat lever for future schema evolution.

Atomicity guarantees mirror :mod:`gaia.connectors.grants`:

- Writes go to a unique tempfile via ``tempfile.mkstemp(dir=parent)``,
  then an atomic rename over the ledger, retried for a bounded time while
  another program has the ledger open on Windows.
- Tempfile opened with mode ``0o600`` from creation (``O_EXCL``).
- Per-process ``threading.Lock`` serializes load-modify-save under
  concurrent callers (CLI worker + UI server + tests).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Dict, List

from gaia.config import gaia_home
from gaia.connectors.errors import ConnectorsError
from gaia.utils.file_lock import (
    READ_RENAME_SECONDS,
    read_bytes_retrying,
    replace_retrying,
)

logger = logging.getLogger(__name__)


SCHEMA_VERSION = 1

#: The flagship agent's id in this ledger (``GaiaAgentConfig.namespaced_agent_id``).
FLAGSHIP_AGENT_ID = "installed:gaia"


# Per-process write lock. ``threading.Lock`` is sufficient for the CLI worker
# thread + UI server thread + test driver case; async callers serialize on
# the same lock through ``asyncio.to_thread``.
_write_lock = threading.Lock()


class ActivationsLedgerCorrupt(ConnectorsError):
    """The ledger exists but isn't valid JSON of the expected shape; deleting it resets it."""

    def __init__(self, message: str, path: Path) -> None:
        super().__init__(message)
        self.path = path


def activations_path() -> Path:
    """Where the activation ledger lives, resolved now."""
    return _activations_path()


def _activations_path() -> Path:
    """Resolve on each call, so a later ``GAIA_HOME`` or a patched ``Path.home`` applies."""
    return gaia_home() / "connectors" / "activations.json"


def _ensure_parent(path: Path) -> None:
    """Create the parent directory with mode 0700 if missing (POSIX)."""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        try:
            # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- private dir mode 0o700 by design
            os.chmod(parent, 0o700)
        except OSError as e:
            logger.warning("activations: could not chmod %s: %s", parent, e)


def _empty_ledger() -> Dict[str, object]:
    return {"version": SCHEMA_VERSION, "activations": {}}


def _load_activations_raw() -> Dict[str, object]:
    """
    Read and return the full ledger document (including ``version``).

    Returns an empty ledger if the file does not exist.
    Raises ``ConnectorsError`` on malformed JSON or wrong top-level shape,
    with an actionable message naming the path and the ``rm`` recovery hint.
    """
    path = _activations_path()
    if not path.exists():
        return _empty_ledger()
    try:
        text = read_bytes_retrying(path, wait=READ_RENAME_SECONDS).decode("utf-8")
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ActivationsLedgerCorrupt(
            f"Activations ledger at {path} is corrupted ({e.msg} at line "
            f"{e.lineno}). Delete the file to reset every per-agent "
            f"activation:\n"
            f"  rm {path}\n"
            "You will need to re-activate connectors from Settings → "
            "Connectors → Active for, or via "
            "`gaia connectors activations activate ...`.",
            path,
        ) from e
    except UnicodeDecodeError as e:
        raise ActivationsLedgerCorrupt(
            f"Activations ledger at {path} is not valid UTF-8 ({e.reason}). "
            f"Delete it with `rm {path}` to reset every per-agent activation.",
            path,
        ) from e
    except OSError as e:
        raise ConnectorsError(
            f"Could not read activations ledger at {path}: {e}. Check "
            "file permissions; the parent directory should be 0700 and "
            "the file 0600."
        ) from e
    if not isinstance(data, dict):
        raise ActivationsLedgerCorrupt(
            f"Activations ledger at {path} has the wrong shape (expected "
            f"a JSON object). Delete with `rm {path}` to reset.",
            path,
        )
    # Tolerate older / forward versions silently — readers must keep
    # working even if a future version adds new fields.
    activations = data.get("activations", {})
    if not isinstance(activations, dict):
        raise ActivationsLedgerCorrupt(
            f"Activations ledger at {path} has the wrong shape "
            f"(expected an 'activations' object). Delete with "
            f"`rm {path}` to reset.",
            path,
        )
    return data


def load_activations() -> Dict[str, Dict[str, bool]]:
    """
    Return ``{connector_id: {agent_id: bool}}``.

    Returns an empty dict if no file exists. Raises ``ConnectorsError`` on
    a corrupted ledger (same actionable-error template as grants).
    """
    data = _load_activations_raw()
    activations = data.get("activations", {})
    # Defensive copy — callers must not mutate our cached structure.
    result: Dict[str, Dict[str, bool]] = {}
    for connector_id, agents in activations.items():
        if not isinstance(agents, dict):
            # Skip malformed sub-entry rather than reject the whole file;
            # the corrupted-file path above already covered the common
            # cases. This guards against partial hand-edits.
            continue
        result[connector_id] = {
            agent_id: bool(active) for agent_id, active in agents.items()
        }
    return result


def _save_activations_locked(data: Dict[str, Dict[str, bool]]) -> None:
    """
    Write the activations ledger atomically. Caller MUST hold ``_write_lock``.

    The on-disk shape always includes ``version`` so future readers can
    detect schema migrations.
    """
    path = _activations_path()
    _ensure_parent(path)

    payload = {"version": SCHEMA_VERSION, "activations": data}
    fd, tmp_path = tempfile.mkstemp(
        dir=path.parent, prefix=".activations_", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, sort_keys=True, indent=2)
        if sys.platform != "win32":
            os.chmod(tmp_path, 0o600)
        replace_retrying(tmp_path, path)
        if sys.platform != "win32":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def activate_agent(connector_id: str, agent_id: str) -> None:
    """
    Mark ``(connector_id, agent_id)`` active.

    Idempotent — re-activating an already-active pair is a no-op write.
    """
    with _write_lock:
        data = load_activations()
        data.setdefault(connector_id, {})[agent_id] = True
        _save_activations_locked(data)
    logger.debug(
        "activations: activated connector_id=%s agent_id=%s",
        connector_id,
        agent_id,
    )


def deactivate_agent(connector_id: str, agent_id: str) -> None:
    """
    Record ``(connector_id, agent_id)`` as off. Idempotent.

    An explicit ``false`` is stored rather than deleting the entry: a server
    the user added themselves is on for the flagship until decided, so the
    decision to turn it off has to be remembered.
    """
    with _write_lock:
        data = load_activations()
        if data.get(connector_id, {}).get(agent_id) is not False:
            data.setdefault(connector_id, {})[agent_id] = False
            _save_activations_locked(data)
            logger.debug(
                "activations: deactivated connector_id=%s agent_id=%s",
                connector_id,
                agent_id,
            )


def revoke_all_activations_for(connector_id: str) -> List[str]:
    """
    Remove every agent activation for ``connector_id``.

    Called on connector ``disconnect()`` to prevent silent inheritance when
    a connector with the same id is later re-added — symmetric to
    :func:`gaia.connectors.grants.revoke_all_grants_for`.

    Returns the list of agent_ids whose activations were cleared.
    """
    with _write_lock:
        data = load_activations()
        if connector_id not in data:
            return []
        revoked = sorted(data[connector_id].keys())
        del data[connector_id]
        _save_activations_locked(data)
        logger.info(
            "activations: cleared all agent activations for connector_id=%s "
            "(%d agents: %s)",
            connector_id,
            len(revoked),
            revoked,
        )
        return revoked


def list_agent_activations(connector_id: str) -> Dict[str, bool]:
    """Return ``{agent_id: bool}`` for ``connector_id``, or empty dict."""
    return dict(load_activations().get(connector_id, {}))


def _in_catalog(connector_id: str) -> bool:
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.registry import REGISTRY

    return connector_id in REGISTRY


def effective_activations(connector_id: str) -> Dict[str, bool]:
    """Return ``{agent_id: bool}`` as agents see it, defaults included.

    The stored entries, plus the flagship's default for a user-added server
    it has no entry for (see :func:`is_mcp_server_active`). This is what
    Settings and ``gaia connectors list`` show.
    """
    entries = list_agent_activations(connector_id)
    if FLAGSHIP_AGENT_ID not in entries and not _in_catalog(connector_id):
        entries[FLAGSHIP_AGENT_ID] = True
    return entries


def is_mcp_server_active(server_id: str, agent_id: str) -> bool:
    """
    Return True if ``agent_id`` sees MCP server ``server_id``'s tools.

    An explicit ledger entry always wins. Without one, a catalog connector is
    off (opt-in), and a server the user added to ``mcp_servers.json``
    themselves is on for the flagship and off for every other agent.
    """
    return bool(effective_activations(server_id).get(agent_id, False))


def is_agent_active(connector_id: str, agent_id: str) -> bool:
    """
    Return True if ``agent_id`` is explicitly active for ``connector_id``.

    Absence in the ledger returns False — activations are opt-in. This reads
    the ledger only; tool visibility is :func:`is_mcp_server_active`.
    """
    return bool(load_activations().get(connector_id, {}).get(agent_id, False))


__all__ = [
    "FLAGSHIP_AGENT_ID",
    "SCHEMA_VERSION",
    "activate_agent",
    "activations_path",
    "deactivate_agent",
    "effective_activations",
    "is_agent_active",
    "is_mcp_server_active",
    "list_agent_activations",
    "load_activations",
    "revoke_all_activations_for",
]
