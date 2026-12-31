# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Where one chat may reach: its folders and its internet switch (#5276).

The settings live in the chat database. They are applied to the chat's agent
before every turn and, when the user changes one, to the cached agent right
away — the agent's path checks and tool policy read them on every call, so a
change takes effect on the next step without a restart. A relayed turn already
running is told of an Internet change over its sidecar session.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set

from gaia.folder_note import (  # noqa: F401  # pylint: disable=unused-import
    with_folder_note,
    without_folder_note,
)
from gaia.logger import get_logger
from gaia.security import AllowedPathsEnvError, env_allowed_paths

from .database import ChatDatabase
from .sidecar.profiles import profile_for

logger = get_logger(__name__)


class EnvironmentChangeError(ValueError):
    """A change to the chat's folders or internet that cannot be made."""

    def __init__(
        self,
        message: str,
        *,
        code: Optional[str] = None,
        target: Optional[str] = None,
        protected_path: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.target = target
        self.protected_path = protected_path


class RelayedSwitchError(RuntimeError):
    """The Internet switch is saved, but the relayed turn running now wasn't told."""


def _shorten(path: str) -> str:
    return path if len(path) <= 120 else path[:120] + "…"


def path_error_reason(error: Exception) -> str:
    """Why a path failed, without the path: POSIX errors repeat it in full."""
    return getattr(error, "strerror", None) or str(error)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.expanduser(path)))


def within(child: str, parent: str) -> bool:
    child, parent = _norm(child), _norm(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def load(db: ChatDatabase, session_id: str) -> Dict[str, Any]:
    return db.get_session_environment(session_id)


def apply_to_agent(agent: Any, env: Dict[str, Any]) -> bool:
    """Give *agent* the chat's folders and internet switch.

    Returns:
        Whether the folder settings are enforced: False for an agent with no
        path validator (a relayed sidecar keeps its own scope).
    """
    agent.internet_off = bool(env["internet_off"])
    validator = getattr(agent, "path_validator", None)
    if validator is None:
        if env["folders"] or env["withheld"]:
            logger.warning(
                "%s has no path validator; this chat's folder settings are not "
                "enforced for it",
                type(agent).__name__,
            )
        return False
    for path in env["folders"]:
        validator.release_path(path)
        validator.add_allowed_path(path)
    for path in env["withheld"]:
        validator.withhold_path(path)
    return True


def apply_environment(agent: Any, session_id: str, db: ChatDatabase) -> None:
    """Called before every turn, beside the memory state."""
    apply_to_agent(agent, load(db, session_id))


def relayed(session: Dict[str, Any]) -> bool:
    """Whether the chat's agent runs as its own process, out of GAIA's reach."""
    from ._chat_helpers import _should_relay_to_sidecar, get_agent_registry

    return _should_relay_to_sidecar(
        session.get("agent_type") or "chat", get_agent_registry()
    )


def takes_folders(agent_type: Optional[str]) -> bool:
    """Whether a chat with *agent_type* can be given folders.

    An in-process agent always can. A relayed one can when the running
    sidecar's contract says it takes the chat's file scope on every turn.

    Raises:
        EnvironmentChangeError: The relayed agent could not be started to ask.
    """
    from gaia.daemon.sidecars.errors import SidecarError

    from .sidecar import daemon_client
    from .sidecar.profiles import profile_for, scope_supported

    agent_type = agent_type or "chat"
    if not relayed({"agent_type": agent_type}):
        return True
    profile = profile_for(agent_type)
    if profile is None or profile.min_scope_api_version is None:
        return False
    try:
        handle = daemon_client.acquire_handle(profile.agent_id)
    except SidecarError as e:
        logger.error("Could not start the %s agent to check folders: %s", agent_type, e)
        raise EnvironmentChangeError(profile.start_failed_text(e.kind, str(e))) from e
    return scope_supported(profile, handle.api_version)


def workspace_refusal(
    agent_type: Optional[str], *, session_id: Optional[str] = None
) -> Optional[str]:
    """Why a relayed chat's agent can't take Workspace mode, or None when it can.

    Asked of the running sidecar's contract, as :func:`takes_folders` asks it.

    Raises:
        EnvironmentChangeError: The relayed agent could not be started to ask.
    """
    from gaia.daemon.sidecars.errors import SidecarError

    from .sidecar import daemon_client
    from .sidecar.profiles import workspace_supported

    agent_type = agent_type or "chat"
    profile = profile_for(agent_type)
    if profile is None or profile.min_workspace_api_version is None:
        return (
            "Workspace access isn't available for this chat's agent. Use Ask or "
            "Full access."
        )
    try:
        handle = daemon_client.acquire_handle(profile.agent_id)
        if workspace_supported(profile, handle.api_version):
            return None
        if profile.agent_id == "gaia":
            capabilities = handle.proxy().capabilities()
            if capabilities.get("workspace_folders") is True:
                if session_id:
                    from . import permissions

                    permissions.for_session(session_id).set_workspace_commands_ask(
                        capabilities.get("workspace_commands_ask")
                    )
                return None
    except SidecarError as e:
        logger.error(
            "Could not start the %s agent to check Workspace: %s", agent_type, e
        )
        raise EnvironmentChangeError(profile.start_failed_text(e.kind, str(e))) from e
    if profile.agent_id == "gaia":
        return (
            "The installed native (C++) GAIA agent does not advertise Workspace access. "
            "Update GAIA or use Ask."
        )
    return (
        "The installed GAIA agent is too old for Workspace access. Update GAIA "
        "to the latest version, or use Ask or Full access."
    )


def folders_refusal(agent_type: Optional[str]) -> str:
    """What to tell the user when *agent_type* can't be given folders."""
    from .sidecar.profiles import profile_for

    profile = profile_for(agent_type or "chat")
    if profile is not None and profile.min_scope_api_version is not None:
        return (
            f"The installed {profile.display_name} agent is too old to be given "
            "folders. Update GAIA to the latest version, then try again."
        )
    return (
        "This chat's agent runs as its own process and can't be given folders. "
        "Start a chat with the GAIA agent to use them."
    )


def withheld_refusal() -> str:
    """What to tell the user when a relayed chat has folders taken away."""
    return (
        "This chat had folders taken away while its agent ran inside GAIA. The "
        "agent now runs as its own process, which can't be kept out of them. "
        "Start a new chat to keep working."
    )


def _require_folders(agent_type: Optional[str]) -> None:
    if not takes_folders(agent_type):
        raise EnvironmentChangeError(folders_refusal(agent_type))


def _require_holdable(session: Dict[str, Any]) -> None:
    if relayed(session):
        raise EnvironmentChangeError(
            "This chat's agent runs as its own process, so GAIA can't take a "
            "folder away from it. To work without a folder, start a new chat."
        )


def _require_enforceable(db: ChatDatabase, session_id: str) -> None:
    session = db.get_session(session_id)
    if session is not None:
        _require_holdable(session)


def check_new_chat_folders(agent_type: Optional[str], folders: List[str]) -> None:
    """Refuse folders a chat about to be made with *agent_type* could not be given.

    Checked before the chat exists, so a refused folder leaves no chat behind.

    Raises:
        EnvironmentChangeError: The agent can't be given folders, or a
            folder is missing or too broad.
    """
    if not folders:
        return
    _require_folders(agent_type)
    for path in folders:
        check_folder(path)


def internet_enforceable(session: Dict[str, Any]) -> bool:
    """Whether GAIA can hold the chat's agent to its Internet switch.

    True in process, and for a relayed agent whose contract carries the switch.
    """
    if not relayed(session):
        return True
    profile = profile_for(session.get("agent_type") or "chat")
    return profile is not None and profile.min_internet_api_version is not None


def _require_internet_enforceable(db: ChatDatabase, session_id: str) -> None:
    session = db.get_session(session_id)
    if session is not None and not internet_enforceable(session):
        raise EnvironmentChangeError(
            "This chat's agent keeps its own network rules, so GAIA can't switch "
            "its internet on or off here."
        )


def _live_agent(session_id: str) -> Optional[Any]:
    from ._chat_helpers import cached_session_agent

    return cached_session_agent(session_id)


def _computed_scope(db: ChatDatabase, session: Dict[str, Any]) -> List[str]:
    """The scope a new agent for this chat would get, before the user's changes."""
    from ._chat_helpers import _compute_allowed_paths, _resolve_rag_paths

    held = []
    rag, library = _resolve_rag_paths(db, session.get("document_ids", []), held=held)
    return _compute_allowed_paths(rag + library, held=bool(held))


# Paths approved at a relayed agent's prompt; its sidecar holds the grant itself.
_approved_paths: Dict[str, List[str]] = {}
# Paths approved since the current turn began, including re-approvals.
_approved_this_turn: Dict[str, Set[str]] = {}
_approved_guard = threading.Lock()


def note_approved_path(session_id: str, path: str) -> None:
    """Record that the user let *session_id*'s relayed agent open *path*."""
    with _approved_guard:
        paths = _approved_paths.setdefault(session_id, [])
        if path not in paths:
            paths.append(path)
        _approved_this_turn.setdefault(session_id, set()).add(path)


def forget_session(session_id: str) -> None:
    """Drop what *session_id*'s relayed agent was allowed at its prompts."""
    with _approved_guard:
        _approved_paths.pop(session_id, None)
        _approved_this_turn.pop(session_id, None)
    with _switch_locks_guard:
        _switch_locks.pop(session_id, None)


def begin_turn(session_id: str) -> List[str]:
    """Start tracking a new turn's approvals; returns what was approved before it."""
    with _approved_guard:
        _approved_this_turn.pop(session_id, None)
        return list(_approved_paths.get(session_id, []))


def forget_approved_before(session_id: str, before: List[str]) -> None:
    """Drop *session_id*'s approved paths that were already approved in
    *before* (the :func:`begin_turn` snapshot), keeping any approved
    since, or approved again, in this turn.

    Used when the agent was rebuilt partway through a turn: *before* is
    stale — it belongs to the agent instance that is now gone — but a path
    the live turn just approved is not, and must not be dropped with it.
    """
    if not before:
        return
    with _approved_guard:
        # A path approved again this turn belongs to the new agent too.
        stale = set(before) - _approved_this_turn.get(session_id, set())
        paths = _approved_paths.get(session_id)
        if not paths:
            return
        remaining = [p for p in paths if p not in stale]
        if remaining:
            _approved_paths[session_id] = remaining
        else:
            _approved_paths.pop(session_id, None)


def _approved(session_id: str) -> List[str]:
    with _approved_guard:
        return list(_approved_paths.get(session_id, []))


def _env_scope_entries() -> List[Path]:
    """The ``GAIA_ALLOWED_PATHS`` entries, or none when it is unset or invalid."""
    try:
        return env_allowed_paths() or []
    except AllowedPathsEnvError:
        return []


def describe(db: ChatDatabase, session: Dict[str, Any]) -> Dict[str, Any]:
    """What the session panel shows: every folder and file the chat may touch.

    Raises:
        AllowedPathsEnvError: When ``GAIA_ALLOWED_PATHS`` holds an invalid value.
    """
    from ._chat_helpers import (
        _effective_scope,
        _managed_documents_dir,
        default_working_dir,
    )

    session_id = session["id"]
    env = load(db, session_id)
    agent = _live_agent(session_id)
    validator = getattr(agent, "path_validator", None) if agent else None
    if validator is not None:
        scope = [str(p) for p in validator.allowed_paths]
        scratch = str(validator.scratch_dir) if validator.scratch_dir else None
    else:
        # What a new agent's validator would hold, GAIA_ALLOWED_PATHS applied.
        scope = _effective_scope(_computed_scope(db, session) + list(env["folders"]))
        scope += _approved(session_id)
        scratch = None

    added = {_norm(p) for p in env["folders"]}
    managed = _norm(str(_managed_documents_dir()))
    # A library copy's file name carries an id prefix; the person knows the original.
    doc_names = {
        _norm(d["filepath"]): d.get("filename")
        for d in db.get_session_documents(session_id)
        if d.get("filepath")
    }
    doc_paths = set(doc_names)
    cwd = _norm(str(default_working_dir()))
    from_env = {_norm(str(p)) for p in _env_scope_entries()}
    approved = {_norm(p) for p in _approved(session_id)}
    entries: Dict[str, Dict[str, Any]] = {}
    for path in scope:
        key = _norm(path)
        if key in entries or any(within(path, w) for w in env["withheld"]):
            continue
        if key in added:
            source = "added"
        elif key == managed:
            source = "gaia_documents"
        elif scratch and key == _norm(scratch):
            source = "scratch"
        elif key in doc_paths:
            source = "document"
        elif key == cwd:
            source = "working_folder"
        elif key in from_env:
            source = "allowed_paths"
        elif validator is not None or key in approved:
            source = "approved"
        else:
            source = "document"
        entries[key] = {
            "path": str(Path(path)),
            "name": doc_names.get(key) or None,
            "kind": "file" if Path(path).is_file() else "folder",
            "source": source,
            # An attached document is removed from the chat's documents, which
            # also drops it from search; withholding the file alone would not.
            "removable": source != "document",
        }
    return {
        "session_id": session_id,
        "folders": sorted(
            entries.values(),
            key=lambda e: (
                e["kind"] != "folder",
                (e["name"] or Path(e["path"]).name).lower(),
                e["path"].lower(),
            ),
        ),
        "removed": list(env["withheld"]),
        "internet": not env["internet_off"],
        "enforced": not relayed(session) and (validator is not None or agent is None),
        "internet_enforced": internet_enforceable(session),
    }


def check_folder(path: str) -> Path:
    """*path* resolved, if a chat may be given it.

    Raises:
        EnvironmentChangeError: It is not a folder, or too broad to grant.
    """
    from ._chat_helpers import (
        _unsafe_directory_grant_detail,
        _unsafe_directory_grant_reason,
    )

    try:
        target = Path(os.path.expanduser(path)).resolve()
        is_dir = target.is_dir()
    except (ValueError, OSError) as e:  # a null byte, or a path too long for the OS
        raise EnvironmentChangeError(
            f"{_shorten(path)!r} is not a path this PC can open: "
            f"{path_error_reason(e)}."
        ) from e
    if not is_dir:
        raise EnvironmentChangeError(
            f"{_shorten(str(target))} is not a folder on this PC."
        )
    detail = _unsafe_directory_grant_detail(target)
    if detail:
        code, blocked = detail
        reason = _unsafe_directory_grant_reason(target)
        raise EnvironmentChangeError(
            f"GAIA can't be given {target}: {reason}. Pick a narrower folder.",
            code=code,
            target=str(target),
            protected_path=blocked,
        )
    return target


def add_folder(db: ChatDatabase, session_id: str, path: str) -> None:
    """Let the chat read and write *path*, now and in later turns."""
    session = db.get_session(session_id)
    if session is not None:
        _require_folders(session.get("agent_type"))
    grant_folder(db, session_id, path)


def grant_folder(db: ChatDatabase, session_id: str, path: str) -> None:
    """:func:`add_folder` for a chat whose agent is known to take folders.

    A new chat's agent was asked once, by :func:`check_new_chat_folders`.
    """
    target = check_folder(path)
    env = load(db, session_id)
    covering = [
        w
        for w in env["withheld"]
        if within(str(target), w) and _norm(w) != _norm(str(target))
    ]
    if covering:
        raise EnvironmentChangeError(
            f"{target} is inside {covering[0]}, which you removed from this chat. "
            "Add that folder back instead."
        )
    withheld = [w for w in env["withheld"] if not within(w, str(target))]
    folders = [f for f in env["folders"] if _norm(f) != _norm(str(target))]
    folders.append(str(target))
    db.set_session_environment(
        session_id,
        folders=folders,
        withheld=withheld,
        internet_off=env["internet_off"],
    )
    agent = _live_agent(session_id)
    validator = getattr(agent, "path_validator", None) if agent else None
    if validator is not None:
        for w in env["withheld"]:
            if w not in withheld:
                validator.release_path(w)
        validator.add_allowed_path(str(target))
    logger.info("Chat %s may now use %s", session_id, target)
    _update_workspace(session_id, folders)
    _widen_running_relay_workspace(session_id, folders)


def remove_folder(db: ChatDatabase, session_id: str, path: str) -> None:
    """Take *path* away from the chat; enforced from the agent's next step."""
    _require_enforceable(db, session_id)
    target = str(Path(os.path.expanduser(path)).resolve())
    env = load(db, session_id)
    folders = [f for f in env["folders"] if not within(f, target)]
    withheld = [w for w in env["withheld"] if not within(w, target)]
    withheld.append(target)
    db.set_session_environment(
        session_id,
        folders=folders,
        withheld=withheld,
        internet_off=env["internet_off"],
    )
    agent = _live_agent(session_id)
    validator = getattr(agent, "path_validator", None) if agent else None
    if validator is not None:
        validator.withhold_path(target)
    logger.info("Chat %s may no longer use %s", session_id, target)
    _update_workspace(session_id, folders)


def _update_workspace(session_id: str, folders: List[str]) -> None:
    """Workspace access covers the chat's folders from the agent's next step."""
    from . import permissions

    perms = permissions.get(session_id)
    if perms is not None:
        perms.set_workspace_roots(folders)


def _widen_running_relay_workspace(session_id: str, folders: List[str]) -> None:
    """Give a relayed turn running in Workspace the folder just added.

    Only ever a widening: a relayed chat can't have a folder taken away
    (:func:`_require_enforceable`).

    Raises:
        RelayedSwitchError: The running agent couldn't be told; the folder is
            covered from the next message.
    """
    from gaia.daemon.sidecars.errors import SidecarError

    from . import permissions
    from ._chat_helpers import _active_sse_handlers

    perms = permissions.get(session_id)
    if perms is None or perms.mode != permissions.MODE_WORKSPACE:
        return
    handler = _active_sse_handlers.get(session_id)
    proxy = getattr(handler, "active_relay_proxy", None)
    sidecar_session = getattr(handler, "active_relay_workspace_session", None)
    if proxy is None or sidecar_session is None:
        return
    try:
        proxy.set_workspace(sidecar_session, list(folders))
    except SidecarError as exc:
        raise RelayedSwitchError(
            f"The folder is added, but the running agent couldn't be told "
            f"({exc}), so Workspace covers it from the next message."
        ) from exc


_switch_locks: Dict[str, threading.Lock] = {}
_switch_locks_guard = threading.Lock()


def _switch_lock(session_id: str) -> threading.Lock:
    with _switch_locks_guard:
        return _switch_locks.setdefault(session_id, threading.Lock())


@contextmanager
def held_internet_off(db: ChatDatabase, session_id: str) -> Iterator[bool]:
    """The chat's saved ``internet_off``, with no switch landing until the block exits.

    A relayed turn reads it once its sidecar has applied the turn's body, so a
    switch flipped while the turn was starting is not lost.
    """
    with _switch_lock(session_id):
        yield bool(load(db, session_id)["internet_off"])


def set_internet(db: ChatDatabase, session_id: str, on: bool) -> None:
    """Turn the chat's internet on or off; enforced from the agent's next step."""
    _require_internet_enforceable(db, session_id)
    # Saving and telling the running turn as one step keeps two quick flips in order.
    with _switch_lock(session_id):
        env = load(db, session_id)
        db.set_session_environment(
            session_id,
            folders=env["folders"],
            withheld=env["withheld"],
            internet_off=not on,
        )
        agent = _live_agent(session_id)
        if agent is not None:
            agent.internet_off = not on
        logger.info("Chat %s internet %s", session_id, "on" if on else "off")
        _tell_running_relay(session_id, internet_off=not on)


@contextmanager
def held_skill_levels(db: ChatDatabase, session_id: str) -> Iterator[Dict[str, str]]:
    """The chat's own skill levels, with no change landing until the block exits."""
    with _switch_lock(session_id):
        yield db.get_session_skill_levels(session_id)


def set_skill_level(
    db: ChatDatabase, session_id: str, skill: str, level: Optional[str]
) -> Dict[str, str]:
    """Set this chat's own level for *skill*, or clear it with ``None``.

    It only ever lowers what the skill may do. A turn running now is told, and an
    approval waiting for the skill is closed.

    Raises:
        RelayedSwitchError: Saved, but the running turn couldn't be told and ended.
    """
    with _switch_lock(session_id):
        levels = dict(db.get_session_skill_levels(session_id))
        if level is None:
            levels.pop(skill, None)
        else:
            levels[skill] = level
        db.set_session_skill_levels(session_id, levels)
        _tell_running_relay_skills(session_id, levels)
    if level is not None:
        from gaia.daemon.sidecars.errors import SidecarError

        from ._chat_helpers import _active_sse_handlers

        handler = _active_sse_handlers.get(session_id)
        try:
            if handler is not None:
                handler.deny_relay_for_skill(skill)
        except SidecarError as exc:
            # The agent checks the level again before it runs anything.
            logger.warning("Couldn't close a card waiting for %s: %s", skill, exc)
    return levels


def _tell_running_relay_skills(session_id: str, levels: Dict[str, str]) -> None:
    from gaia.daemon.sidecars.errors import SidecarError

    from ._chat_helpers import _active_sse_handlers

    handler = _active_sse_handlers.get(session_id)
    proxy = getattr(handler, "active_relay_proxy", None)
    sidecar_session = getattr(handler, "active_relay_skill_session", None)
    if proxy is None or sidecar_session is None:
        return
    try:
        proxy.set_skill_levels(sidecar_session, levels)
    except SidecarError as exc:
        if _active_sse_handlers.get(session_id) is not handler:
            return
        handler.cancelled.set()
        handler.close_active_relay_response()
        raise RelayedSwitchError(
            "The change applies from the next message, but the running agent "
            f"couldn't be told ({exc}), so the Agent UI ended its turn. Send the "
            "message again."
        ) from exc


def _tell_running_relay(session_id: str, internet_off: bool) -> None:
    """Carry the switch to a relayed turn of this chat that is running now.

    With no turn running there is nothing to tell: the next turn sends the saved
    value, and a turn still starting reads it through :func:`held_internet_off`.
    A turn that can't be told it is offline is ended, as a full-access run is
    when Ask can't reach it.

    Raises:
        RelayedSwitchError: When the running turn's sidecar couldn't be told.
    """
    from gaia.daemon.sidecars.errors import SidecarError

    from ._chat_helpers import _active_sse_handlers

    handler = _active_sse_handlers.get(session_id)
    if internet_off and getattr(handler, "relay_ignores_internet", False) is True:
        handler.cancelled.set()
        handler.close_active_relay_response()
        raise RelayedSwitchError(
            "Internet is off from the next message, but the running agent is too "
            "old to be told, so the Agent UI ended its turn. Update GAIA to the "
            "latest version, then send the message again."
        )
    proxy = getattr(handler, "active_relay_proxy", None)
    sidecar_session = getattr(handler, "active_relay_internet_session", None)
    if proxy is None or sidecar_session is None:
        return
    try:
        proxy.set_internet(sidecar_session, internet_off)
    except SidecarError as exc:
        if not (
            _active_sse_handlers.get(session_id) is handler
            and handler.active_relay_internet_session == sidecar_session
        ):
            logger.info(
                "Chat %s: the relayed turn ended before it could be told the "
                "internet switch (%s); the next turn carries it",
                session_id,
                exc,
            )
            return
        if internet_off:
            handler.cancelled.set()
            handler.close_active_relay_response()
            raise RelayedSwitchError(
                f"Internet is off from the next message, but the running agent "
                f"couldn't be told ({exc}), so the Agent UI ended its turn. Send "
                "the message again."
            ) from exc
        raise RelayedSwitchError(
            f"Internet is on from the next message, but the running agent "
            f"couldn't be told ({exc}), so Internet stays off for this turn."
        ) from exc
