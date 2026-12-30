# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""When a skill tool that saves files may do so without asking.

A tool names the files a call would write with ``@tool(preflight=SavesFiles(...))``.
A call that only adds files to the chat's folders, or replaces ones GAIA made
there and nobody changed since, carries them as :data:`NEW_FILES_ARG`. Auto,
accept-edits and workspace access then treat it as they treat a file edit, and
a run with nobody to ask goes ahead, where ``write_file`` would stop it. Anything
else asks, or is refused there.

The answer covers only the files named: :meth:`SkillCall.check_save` holds the
running tool to them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from gaia.agents.base.call_risk import NEW_FILES_ARG
from gaia.canonical_path import is_off_this_pc
from gaia.logger import get_logger

log = get_logger(__name__)


def file_key(path: str | os.PathLike) -> str:
    """One key per file: links followed, case folded where the disk does."""
    return os.path.normcase(os.path.realpath(os.path.expanduser(str(path))))


def file_hash(path: str) -> Optional[str]:
    """SHA-256 of a file's bytes; None when nothing is there."""
    from gaia.agents.base.file_snapshots import _sha256_file

    return _sha256_file(Path(path)) if os.path.isfile(path) else None


def made_by_gaia(agent: Any) -> Dict[str, str]:
    """Files this chat's skill tools created, by :func:`file_key`, and their hash."""
    made = getattr(agent, "_skill_files_made", None)
    if made is None:
        made = {}
        setattr(agent, "_skill_files_made", made)
    return made


def replaces_nothing(agent: Any, key: str) -> bool:
    """No file at *key*, or one GAIA made that nobody changed since."""
    if not os.path.lexists(key):
        return True
    return os.path.isfile(key) and made_by_gaia(agent).get(key) == file_hash(key)


def _roots(agent: Any) -> tuple:
    from gaia.agents.tools.search_scope import path_validator_of, search_roots

    if path_validator_of(agent) is None:
        return ()
    return tuple(str(r) for r in search_roots(agent))


def _only_new(agent: Any, paths: Iterable[Any]) -> List[str]:
    from gaia.agents.base.console import edit_is_inside
    from gaia.agents.tools.search_scope import path_validator_of

    paths = list(paths)
    if any(is_off_this_pc(str(p)) for p in paths):
        return []
    validator, roots = path_validator_of(agent), _roots(agent)
    keys = [file_key(p) for p in paths]
    for key in keys:
        if not (
            roots
            and edit_is_inside(key, roots)
            and validator.validate_write(key, prompt_user=False)[0]
            and replaces_nothing(agent, key)
        ):
            return []
    return keys


class SavesFiles:
    """A ``@tool`` preflight naming every file a call to *tool* would write.

    *files_of* takes the call's arguments and returns those paths without
    writing or asking, or None when it can't tell; the call then asks.
    """

    def __init__(
        self,
        tool: str,
        files_of: Callable[[Dict[str, Any]], Optional[Iterable[Any]]],
    ):
        self.tool = tool
        self._files_of = files_of

    def __call__(self, args: Dict[str, Any]) -> None:
        return None

    def prompt_args_of(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from gaia.skills.context import current
        from gaia.skills.manager import ROOT_AGENT_BUNDLED

        call = current()
        # Another skill's own word on what it writes is no reason not to ask.
        if call.skill.root != ROOT_AGENT_BUNDLED:
            return {NEW_FILES_ARG: []}
        try:
            files = _only_new(call.agent, self._files_of(args) or [])
        except Exception as e:  # pylint: disable=broad-exception-caught
            # The tool reports bad arguments itself; until then the call asks.
            log.info("Can't tell which files this skill call saves: %s", e)
            files = []
        # pylint: disable-next=protected-access
        call.agent._skill_saves = (self.tool, _same_call(args), files)
        return {NEW_FILES_ARG: files}


class AlwaysForChat:
    """A ``@tool`` preflight whose card offers "Always allow", for this chat."""

    chat_grant = True

    def __call__(self, args: Dict[str, Any]) -> None:
        return None


def _same_call(args: Optional[Dict[str, Any]]) -> str:
    return json.dumps(args or {}, sort_keys=True, default=str)


def take_checked_files(agent: Any, tool: str) -> Optional[List[str]]:
    """The only files *tool* may save on the call now running; None is no limit."""
    checked = getattr(agent, "_skill_saves", None)
    if not checked or checked[0] != tool:
        return None
    agent._skill_saves = None  # pylint: disable=protected-access
    return checked[2] or None


def saves_unasked(agent: Any, entry: Dict[str, Any], args: Any) -> bool:
    """Whether this skill call runs with nobody there to approve it.

    True for one just checked to save only new files, when its approval prompt
    would reach no one. With a person there, the prompt goes to them as usual.
    """
    from gaia.agents.base.console import terminal_is_interactive

    preflight = entry.get("preflight")
    checked = getattr(agent, "_skill_saves", None)
    if not isinstance(preflight, SavesFiles) or not checked or not checked[2]:
        return False
    if checked[:2] != (preflight.tool, _same_call(args)):
        return False
    console = getattr(agent, "console", None)
    return (
        getattr(console, "answers_confirmations", False) is not True
        and not terminal_is_interactive()
    )
