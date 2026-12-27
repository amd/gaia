# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Per-agent grants ledger at ``<gaia_home>/connectors/grants.json``
(``~/.gaia/connectors/grants.json`` unless ``GAIA_HOME`` moves it).

Schema::

    {
      "<connector_id>": {
        "<namespaced_agent_id>": ["<scope-1>", "<scope-2>"]
      }
    }

Where ``namespaced_agent_id`` is ``installed:<id>`` for installed agents
(including the flagship ``installed:gaia`` and hub sidecars),
``native:<id>`` for binary agents, and ``custom:<sha256-prefix>:<id>`` for
custom agents under ``~/.gaia/agents/`` (per plan amendment A9).

Atomicity guarantees:

- Writes go to a unique tempfile via ``tempfile.mkstemp(dir=parent)``,
  then an atomic rename over the ledger. Windows refuses that rename while
  another program has the ledger open, so it is retried for a bounded time
  (``file_lock.replace_retrying``); a read that lands mid-rename waits too.
- The tempfile is opened with ``0o600`` from the start (``O_EXCL`` mode
  on the file descriptor) so there is no window where the file briefly
  has a default mode.
- A per-process ``asyncio.Lock`` serializes concurrent writes from the
  same event loop. Cross-process concurrency is documented as a v1
  limitation in ``connections/__init__.py``.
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
from gaia.connectors.errors import (
    AuthRequiredError,
    ConnectorsError,
    ScopeNotAllowedError,
    UnknownConnectorError,
)
from gaia.utils.file_lock import (
    READ_RENAME_SECONDS,
    read_bytes_retrying,
    replace_retrying,
)

logger = logging.getLogger(__name__)


# Per-process write lock. Both an asyncio.Lock and a threading.Lock are
# needed because grant_agent is sync but may be invoked from multiple
# threads (CLI worker thread + UI server thread + test driver). The
# threading.Lock is sufficient; the asyncio.Lock would only matter for
# native-async callers, which serialize anyway under our usage pattern.
_write_lock = threading.Lock()


def _grants_path() -> Path:
    """Resolve on each call, so a later ``GAIA_HOME`` or a patched ``Path.home`` applies."""
    return gaia_home() / "connectors" / "grants.json"


def _ensure_parent(path: Path) -> None:
    """Create the parent directory with mode 0700 if missing (POSIX)."""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    if sys.platform != "win32":
        # mkdir's mode honors the umask; chmod explicitly to 0o700.
        try:
            # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- private dir mode 0o700 by design
            os.chmod(parent, 0o700)
        except OSError as e:
            # Windows or restricted filesystems — not fatal; log and continue.
            logger.warning("grants: could not chmod %s: %s", parent, e)


def load_grants() -> Dict[str, Dict[str, List[str]]]:
    """
    Read and return the grants ledger. Returns an empty dict if no file.

    A corrupted file raises ``ConnectorsError`` with the path and the
    rm command for recovery (A7).
    """
    path = _grants_path()
    if not path.exists():
        return {}
    try:
        text = read_bytes_retrying(path, wait=READ_RENAME_SECONDS).decode("utf-8")
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ConnectorsError(
            f"Grants ledger at {path} is corrupted ({e.msg} at line "
            f"{e.lineno}). Delete the file to reset all per-agent grants: "
            f"  rm {path}\n"
            "You will need to re-grant scopes from Settings → Connectors "
            "or via `gaia connectors grants grant ...`."
        ) from e
    except OSError as e:
        raise ConnectorsError(
            f"Could not read grants ledger at {path}: {e}. Check file "
            "permissions; the parent directory should be 0700 and the "
            "file 0600."
        ) from e
    if not isinstance(data, dict):
        raise ConnectorsError(
            f"Grants ledger at {path} has the wrong shape (expected a "
            f"JSON object). Delete with `rm {path}` to reset."
        )
    return data


def _save_grants_locked(data: Dict[str, Dict[str, List[str]]]) -> None:
    """
    Write the grants ledger to disk atomically. Caller MUST hold ``_write_lock``.

    Tempfile is created with mode 0600 from the start.
    """
    path = _grants_path()
    _ensure_parent(path)

    # mkstemp returns an OS-level fd opened with O_EXCL — no other process
    # can attach to the same name. The fd is opened with mode 0600 by
    # mkstemp on POSIX.
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".grants_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, sort_keys=True, indent=2)
        if sys.platform != "win32":
            # mkstemp sets 0600 on POSIX, but be defensive in case the
            # kernel returned a different mode (e.g. on tmpfs).
            os.chmod(tmp_path, 0o600)
        replace_retrying(tmp_path, path)
        # The rename inherits the destination's prior mode (or umask for new
        # files); enforce 0600 on the destination explicitly so prior runs
        # with a permissive umask don't leave the grants file world-readable.
        if sys.platform != "win32":
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    except Exception:
        # Clean up the tempfile on any failure path so we don't leak.
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def resolve_spec(connector_id: str):
    """Return the catalog ``ConnectorSpec`` for ``connector_id``.

    Raises ``UnknownConnectorError`` — not the registry's bare ``KeyError``,
    which would reach an HTTP boundary as an unhandled 500 and a CLI as a
    traceback.

    Importing the catalog here (deferred — it imports the handlers, which
    import this module) means every caller gets a populated REGISTRY without
    each entry point having to remember, exactly as
    ``api._require_mcp_server_for_activation`` does for activations.

    Only WIDENING operations call this. Revoking must never depend on the
    catalog — see the note on ``revoke_agent_grant``.
    """
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.registry import REGISTRY

    try:
        return REGISTRY.get(connector_id)
    except KeyError as e:
        known = [spec.id for spec in REGISTRY.all()]
        raise UnknownConnectorError(connector_id, known) from e


def _check_oauth_connection_scopes(
    connector_id: str,
    provider_ref: str,
    agent_id: str,
    scopes: List[str],
) -> None:
    """Verify an ``oauth_pkce`` connector has an active stored connection
    covering ``scopes``.

    Deferred imports keep the lazy-keyring contract intact: importing
    ``grants`` or granting an ``mcp_server`` connector never touches the
    keyring or account index.
    """
    from gaia.connectors.accounts import list_accounts
    from gaia.connectors.store import peek_connection

    stored = list_accounts(provider_ref)
    active_blobs = []
    for acct in stored:
        if acct.status != "ok":
            continue
        blob = peek_connection(provider_ref, slot=acct.slot)
        if blob is not None:
            active_blobs.append(blob)

    if not active_blobs:
        reason = (
            AuthRequiredError.Reason.REAUTH_REQUIRED
            if stored and any(a.status == "reauth_required" for a in stored)
            else AuthRequiredError.Reason.NOT_CONNECTED
        )
        raise AuthRequiredError(
            reason,
            provider=connector_id,
            agent_id=agent_id,
        )

    # Unioning across active accounts is intentional: grants.json is keyed by
    # (connector_id, agent_id), and per-account scope enforcement happens at
    # token fetch time.
    connected_scopes: set[str] = set()
    for blob in active_blobs:
        connected_scopes.update(blob.get("scopes", []))

    missing = list(dict.fromkeys(s for s in scopes if s not in connected_scopes))
    if missing:
        raise AuthRequiredError(
            AuthRequiredError.Reason.CONNECTION_MISSING_SCOPES,
            provider=connector_id,
            agent_id=agent_id,
            missing_scopes=missing,
            full_scopes=sorted(connected_scopes | set(missing)),
        )


def grant_agent(connector_id: str, agent_id: str, scopes: List[str]) -> None:
    """
    Grant ``agent_id`` (already namespaced) the given scopes for ``connector_id``.

    Overwrites any existing scopes for the same ``(connector_id, agent_id)`` pair.
    The full load-modify-save sequence is performed under the per-process
    write lock so concurrent grants from multiple threads don't lose updates.

    All authorization gates live HERE rather than at each call site, so the
    Agent UI route, the CLI, and the SDK cannot drift apart (#915, #3247):

    - an id the catalog does not publish raises ``UnknownConnectorError`` —
      otherwise a typo'd connector persists a phantom ledger key nothing will
      ever read;
    - a scope outside ``spec.scope_ceiling()`` raises ``ScopeNotAllowedError``
      — otherwise the ledger can be set to scopes the connector never
      advertised, and ``check_agent_grant`` would then approve token requests
      for them. This is the same ceiling ``flow._reject_scopes_outside_catalog``
      applies to the OAuth authorize path;
    - for ``oauth_pkce`` connectors, an active stored connection must exist
      (else ``AuthRequiredError(NOT_CONNECTED)`` or ``REAUTH_REQUIRED``) and
      its granted scopes must cover every requested scope (else
      ``AuthRequiredError(CONNECTION_MISSING_SCOPES)``) — a grant cannot ask
      for more than the connection carries.
    """
    spec = resolve_spec(connector_id)
    disallowed = sorted(set(scopes) - set(spec.scope_ceiling()))
    if disallowed:
        raise ScopeNotAllowedError(agent_id, connector_id, disallowed)
    if spec.type == "oauth_pkce":
        existing = set(list_agent_grants(connector_id).get(agent_id, []))
        # Narrowing (or keeping) an existing grant only removes access and
        # should never require a live connection (e.g. while reauth_required).
        if not (existing and set(scopes) <= existing):
            _check_oauth_connection_scopes(
                connector_id, spec.oauth_provider_ref or spec.id, agent_id, scopes
            )

    with _write_lock:
        data = load_grants()
        data.setdefault(connector_id, {})[agent_id] = list(scopes)
        _save_grants_locked(data)
    logger.debug(
        "grants: granted connector_id=%s agent_id=%s scopes=%d",
        connector_id,
        agent_id,
        len(scopes),
    )


def revoke_agent_grant(connector_id: str, agent_id: str) -> None:
    """
    Remove an agent's grant for ``connector_id``. Idempotent — silently no-ops
    if the agent has no grant.

    Deliberately NOT catalog-gated, unlike ``grant_agent``. Taking authority
    away must always be possible: a connector dropped from the catalog would
    otherwise strand grants that can never be cleared — a security regression
    in the opposite direction. Only widening is gated.
    """
    with _write_lock:
        data = load_grants()
        if connector_id in data and agent_id in data[connector_id]:
            del data[connector_id][agent_id]
            if not data[connector_id]:
                del data[connector_id]
            _save_grants_locked(data)
            logger.debug(
                "grants: revoked connector_id=%s agent_id=%s", connector_id, agent_id
            )


def revoke_all_grants_for(connector_id: str) -> List[str]:
    """
    Remove every agent grant for ``connector_id``.

    Not catalog-gated, for the same reason as ``revoke_agent_grant``: this
    runs on disconnect, including for a connector that is on its way out of
    the catalog, and must clear the ledger regardless.

    Called on connector ``disconnect()`` to prevent silent grant inheritance
    when a connector with the same id is later re-added (which would otherwise
    re-attach the previous user's consent to the new connector with no
    confirmation prompt — a real security bypass).

    Returns the list of agent_ids whose grants were revoked, useful for
    callers that want to log or audit the revocation.
    """
    with _write_lock:
        data = load_grants()
        if connector_id not in data:
            return []
        revoked = sorted(data[connector_id].keys())
        del data[connector_id]
        _save_grants_locked(data)
        logger.info(
            "grants: revoked all agent grants for connector_id=%s (%d agents: %s)",
            connector_id,
            len(revoked),
            revoked,
        )
        return revoked


def list_agent_grants(connector_id: str) -> Dict[str, List[str]]:
    """Return ``{agent_id: [scopes]}`` for ``connector_id``, or empty dict."""
    return dict(load_grants().get(connector_id, {}))


def check_agent_grant(
    connector_id: str, agent_id: str, required_scopes: List[str]
) -> bool:
    """
    Return True if ``agent_id`` has been granted a superset of
    ``required_scopes`` for ``connector_id``.
    """
    granted = set(list_agent_grants(connector_id).get(agent_id, []))
    return set(required_scopes) <= granted
