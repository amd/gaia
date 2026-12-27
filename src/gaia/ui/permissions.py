# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Per-chat permission state for the Agent UI: the permission mode and grants.

Each turn gets a fresh ``SSEOutputHandler``. The UI keeps permission decisions
here across turns. The native GAIA agent owns its session grants and reports
them to the UI through the sidecar relay.

- **ask**: every confirmation-gated tool call asks. A chat created in this
  backend run starts on it when ``ask_mode`` is set in ``~/.gaia/config.json``;
  a chat from an earlier run reopens in it.
- **auto** (the default for a new chat): GAIA decides which gated calls need
  the person (:mod:`gaia.ui.auto_mode`): routine work runs, and a call that
  could do lasting harm, reach outside the chat's folders or go beyond what
  was asked is asked about, with the reason.
- **workspace**: inside the chat's folders, file edits run without asking and
  so do shell commands, in the OS sandbox
  (:mod:`gaia.agents.base.workspace_sandbox`) that lets them write those
  folders and nothing else. Everything else asks as in ask, with the same
  timeout. Set per chat only: it covers that chat's folders.
- **full access**: gated calls run without asking and the shell runs any
  command, exactly as the TUI's ``/full-access``. A chat created in this backend
  run starts on it only when ``full_access`` is set in ``~/.gaia/config.json``
  (``gaia config set full_access true`` or the TUI's ``/full-access always``);
  a chat from an earlier run reopens in ask.
- **grants**: "always allow" answers, scoped to the invocation by
  :func:`gaia.agents.base.tool_grants.grant_scope`. They last until the chat is
  deleted or the backend restarts, and can be listed and revoked.
- **relayed grants**: "always allow" answers a relayed sidecar agent holds in
  its own session. Kept here as the sidecar reported them, so the chat lists
  them beside its own; revoking one goes through the sidecar.
- **saved grants**: "always allow" answers the person chose to keep for every
  chat (:mod:`gaia.ui.saved_grants`). Every turn starts with them, and adding
  or removing one reaches turns already running.

A chat's own state is in memory only on purpose: consent given in one chat or
run of GAIA carries over only where the person said so, as a saved grant.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from gaia.agents.base.tool_grants import GrantScope, grant_scope
from gaia.logger import get_logger
from gaia.ui import saved_grants

logger = get_logger(__name__)

MODE_ASK = "ask"
MODE_AUTO = "auto"
MODE_WORKSPACE = "workspace"
MODE_FULL_ACCESS = "full_access"
MODES = (MODE_ASK, MODE_AUTO, MODE_WORKSPACE, MODE_FULL_ACCESS)
#: What a new chat can start in: every mode but workspace, which covers one
#: chat's own folders.
DEFAULT_MODES = (MODE_ASK, MODE_AUTO, MODE_FULL_ACCESS)

#: How long a permission prompt waits for the person, as in the TUI. Expiry denies.
CONFIRM_TIMEOUT_SECONDS = 600


def default_mode() -> str:
    """The mode a new chat starts in: ``full_access``, else ``ask_mode``, in the config, else auto."""
    from gaia.config import GaiaConfig

    config = GaiaConfig.load()
    if config.full_access:
        return MODE_FULL_ACCESS
    return MODE_ASK if config.ask_mode else MODE_AUTO


def _check_mode(mode: str) -> None:
    if mode not in MODES:
        raise ValueError(
            f"Unknown permission mode {mode!r}. Known: {', '.join(MODES)}."
        )


class SessionPermissions:
    """The permission mode and "always allow" grants of one chat."""

    def __init__(self, full_access: bool = False, mode: Optional[str] = None) -> None:
        mode = mode or (MODE_FULL_ACCESS if full_access else MODE_ASK)
        _check_mode(mode)
        self._lock = threading.Lock()
        self._mode = mode
        self._workspace_roots: Tuple[str, ...] = ()
        self._workspace_commands_ask: Optional[str] = None
        self._grants: Dict[str, GrantScope] = {}
        self._relayed: Dict[str, str] = {}
        self._relayed_agent: Optional[str] = None
        self._relayed_from_saved: Set[str] = set()
        self._handler: Any = None

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def mode_for_turn(self, handler: Any) -> Optional[str]:
        """Read the current choice only for this chat's attached turn."""
        with self._lock:
            return self._mode if self._handler is handler else None

    def set_mode(self, mode: str) -> None:
        _check_mode(mode)
        with self._lock:
            self._mode = mode
            if self._handler is not None:
                self._apply(self._handler)
        if mode == MODE_FULL_ACCESS:
            logger.warning("Agent UI full access ENABLED")
        else:
            logger.info("Agent UI permission mode set to %s", mode)

    @property
    def workspace_roots(self) -> Tuple[str, ...]:
        with self._lock:
            return self._workspace_roots

    def set_workspace_commands_ask(self, reason: Optional[str]) -> None:
        with self._lock:
            self._workspace_commands_ask = reason

    @property
    def workspace_commands_ask(self) -> Optional[str]:
        with self._lock:
            return self._workspace_commands_ask

    def set_workspace_roots(self, folders: Iterable[str]) -> None:
        """The chat's folders: what workspace access covers, from the next step."""
        with self._lock:
            self._workspace_roots = tuple(folders)
            if self._handler is not None:
                self._handler.edit_roots = self._workspace_roots

    def grants(self) -> List[Dict[str, str]]:
        """Every grant in this chat: its own, then the relayed agent's."""
        with self._lock:
            merged = {
                **{k: scope.label for k, scope in self._grants.items()},
                **self._relayed,
            }
            return [{"key": k, "label": v} for k, v in merged.items()]

    @property
    def relayed_agent(self) -> Optional[str]:
        """The sidecar agent holding this chat's relayed grants, if any."""
        with self._lock:
            return self._relayed_agent if self._relayed else None

    def relayed_keys(self) -> List[str]:
        with self._lock:
            return list(self._relayed)

    def set_relayed_grants(self, agent_id: str, grants: List[Dict[str, str]]) -> None:
        """Replace the relayed grants with what *agent_id*'s sidecar reported."""
        with self._lock:
            self._relayed = {str(g["key"]): str(g["label"]) for g in grants}
            self._relayed_agent = agent_id

    def note_relayed_from_saved(self, scope: str) -> None:
        """The agent holds *scope* because it was kept for every chat."""
        with self._lock:
            self._relayed_from_saved.add(scope)

    def relayed_from_saved(self, scopes: Set[str]) -> List[str]:
        """Keys of the agent's grants that go when saved *scopes* are removed."""
        with self._lock:
            mine = self._relayed_from_saved & scopes
            return [k for k, label in self._relayed.items() if label in mine]

    def forget_relayed(self, key: Optional[str] = None) -> int:
        """Drop relayed grants the sidecar no longer holds. Returns the count."""
        with self._lock:
            keys = list(self._relayed) if key is None else [key]
            return sum(self._relayed.pop(k, None) is not None for k in keys)

    def grant(self, tool_name: str, tool_args: Any) -> Optional[str]:
        """Record an "always" answer for this call; None when it has no scope."""
        scope = grant_scope(tool_name, tool_args)
        if scope is None:
            return None
        with self._lock:
            self._grants[scope.key] = scope
        return scope.label

    def revoke(self, key: Optional[str] = None) -> int:
        """Revoke one grant, or every grant when *key* is None. Returns the count.

        Takes effect on the next gated call, including one in a running turn.
        A family another remaining grant also covers stays granted.
        """
        with self._lock:
            targets = list(self._grants) if key is None else [key]
            removed = [self._grants.pop(k) for k in targets if k in self._grants]
            if self._handler is not None and removed:
                # The turn checks calls against each family, not the combined key.
                kept = {f for scope in self._grants.values() for f in scope.keys}
                kept |= saved_grants.families()
                dropped = {f for scope in removed for f in scope.keys} - kept
                self._handler.session_grants().difference_update(dropped)
                for scope in removed:
                    self._handler.session_grant_scopes().pop(scope.key, None)
            return len(removed)

    def attach(self, handler: Any) -> None:
        """Give a turn's handler this chat's mode and grants."""
        with self._lock:
            self._apply(handler)
            handler.session_grants().update(
                f for scope in self._grants.values() for f in scope.keys
            )
            handler.session_grants().update(saved_grants.families())
            handler.session_grant_scopes().update(self._grants)
            handler.confirm_timeout_seconds = CONFIRM_TIMEOUT_SECONDS
            self._handler = handler

    def detach(self, handler: Any) -> None:
        with self._lock:
            if self._handler is handler:
                self._handler = None

    def saved_grants_changed(self, added: Set[str], removed: Set[str]) -> None:
        """Carry a saved grant added or removed to this chat's running turn.

        A removed family stays when this chat's own grant, or another saved
        grant, still covers it.
        """
        with self._lock:
            if self._handler is None:
                return
            grants = self._handler.session_grants()
            grants.update(added)
            kept = {f for scope in self._grants.values() for f in scope.keys}
            kept |= saved_grants.families()
            grants.difference_update(removed - kept)

    def _apply(self, handler: Any) -> None:
        full = self._mode == MODE_FULL_ACCESS
        handler.auto_approve_gated_tools = full
        handler.full_access = full
        handler.auto_mode = self._mode == MODE_AUTO
        handler.workspace_access = self._mode == MODE_WORKSPACE
        handler.edit_roots = self._workspace_roots


_registry: Dict[str, SessionPermissions] = {}
_registry_lock = threading.Lock()


def for_session(session_id: str) -> SessionPermissions:
    """The permission state of *session_id*, created in ask on first use."""
    with _registry_lock:
        perms = _registry.get(session_id)
        if perms is None:
            perms = SessionPermissions()
            _registry[session_id] = perms
        return perms


def seed_new_session(session_id: str, mode: str) -> SessionPermissions:
    """Start a chat created just now in *mode*, normally :func:`default_mode`."""
    perms = SessionPermissions(mode=mode)
    with _registry_lock:
        _registry[session_id] = perms
        return perms


def get(session_id: str) -> Optional[SessionPermissions]:
    """The permission state of *session_id*, or None; never creates it."""
    with _registry_lock:
        return _registry.get(session_id)


def all_sessions() -> Dict[str, SessionPermissions]:
    """Every chat that has permission state in this backend run."""
    with _registry_lock:
        return dict(_registry)


def forget_session(session_id: str) -> None:
    """Drop a deleted chat's permissions so its grants cannot outlive it."""
    with _registry_lock:
        _registry.pop(session_id, None)


def saved_grants_changed(
    added: Set[str] = frozenset(), removed: Set[str] = frozenset()
) -> None:
    """Tell every chat's running turn that saved grant families changed."""
    for perms in all_sessions().values():
        perms.saved_grants_changed(set(added), set(removed))


def reset_all() -> None:
    """Clear every chat's permission state. Tests only."""
    with _registry_lock:
        _registry.clear()
