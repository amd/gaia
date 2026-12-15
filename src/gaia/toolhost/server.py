# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The tool host: one skill's ``tools.py``, served to gaiacpp over MCP stdio.

One process serves one skill. gaiacpp owns the approval card and the folders a
call may touch; this side imports the tools through ``register_skill_tools``
(tier, permissions and manifest checks), refuses a path argument outside the
folders gaiacpp sends with each call, and runs the tool bound to a stand-in agent
whose only scope is those folders. It never asks the user anything itself.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import traceback
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, TextIO

from gaia.agents.base.tool_grants import BROWSER_PANE_SKILL

#: Skills whose tools drive the Python agent itself, with what they would need.
#: gaiacpp names them as not yet available instead of loading half a skill.
NEEDS_FULL_AGENT: Dict[str, str] = {
    "calendar": "a connected calendar account",
    "send-email": "a connected mailbox",
}

_SERVER_INFO = {"name": "gaia-toolhost", "version": "1"}
_ALLOWED_PATHS_KEY = "gaia/allowed_paths"
_FULL_ACCESS_KEY = "gaia/full_access"
_ASKS_FIRST_KEY = "gaia/asksFirst"
_CONFIRMATION_METHOD = "gaia/confirmation"
_UNDO_STAGING_KEY = "gaia/undo_staging"
_UNDO_RECORD_KEY = "gaia/undo"
_REQUEST_KEY = "gaia/request"
_SEEN_SOURCES_KEY = "gaia/seen_sources"


class _Refused(Exception):
    """A request this host answers with a JSON-RPC error."""


class _RelayRecorder:
    """Stands in for gaiapy's turn recorder while gaiacpp records a turn.

    A tool's ``before_change`` copies the file into the staging folder gaiacpp
    named; the records go back with the result, and gaiacpp adds them to the
    turn it records. ``note_untracked`` is relayed the same way.
    """

    def __init__(self, staging: Path) -> None:
        self._staging = staging
        self.files: list = []
        self.untracked: list = []
        self._seen: set = set()

    def capture(self, path: Any, tool: Optional[str] = None) -> None:
        import shutil
        import stat

        from gaia.agents.base.file_snapshots import SnapshotError, _missing_parents
        from gaia.utils.hashing import sha256_file

        target = Path(os.path.realpath(os.fspath(path)))
        key = os.path.normcase(str(target))
        if key in self._seen:
            return
        entry: Dict[str, Any] = {"path": str(target), "tool": tool, "existed": False}
        try:
            if target.is_dir():
                raise SnapshotError(
                    f"{target} is a folder; only files can be saved for undo."
                )
            if target.exists():
                self._staging.mkdir(parents=True, exist_ok=True)
                # Unique: several skills' tools may stage into one turn at once.
                staged = self._staging / f"{uuid.uuid4().hex}.staged"
                shutil.copyfile(target, staged)
                entry.update(
                    existed=True,
                    staged=str(staged),
                    before_sha256=sha256_file(staged),
                    before_size=target.stat().st_size,
                    mode=stat.S_IMODE(target.stat().st_mode),
                )
            else:
                entry["created_dirs"] = _missing_parents(target)
        except OSError as exc:
            raise SnapshotError(
                f"Could not save a copy of {target} before changing it, so it "
                f"was left unchanged: {exc}."
            ) from exc
        self._seen.add(key)
        self.files.append(entry)

    def note_untracked(
        self,
        kind: str,
        detail: str,
        paths: Optional[list] = None,
        may_write: bool = True,
    ) -> None:
        self.untracked.append(
            {
                "kind": kind,
                "detail": detail[:500],
                "paths": list(paths or []),
                "may_write": may_write,
            }
        )


class _HostAgent:
    """What a skill tool may read of the agent it runs for: its folders.

    One per host, so what a tool keeps on it lasts as long as the chat. An
    attribute the Python agent has and this host does not raises AttributeError,
    so ``getattr(agent, name, default)`` gets its default and a direct use fails
    loudly instead of acting on a made-up value.
    """

    def __init__(self, skill: Any) -> None:
        self.path_validator: Any = None
        self.loaded_skills = {skill.name: skill}

    def take_conversation(self, meta: Dict[str, Any]) -> None:
        """This call's request and the chat's user messages and tool results, when gaiacpp sent them.

        Sent only to skills that check facts against the chat (slide-decks); without
        them ``seen_sources`` stays missing, as on an agent that keeps none.

        Raises:
            ValueError: they are not the shapes gaiacpp sends.
        """
        for key in ("_original_user_input", "seen_sources"):
            self.__dict__.pop(key, None)
        if _SEEN_SOURCES_KEY not in meta and _REQUEST_KEY not in meta:
            return
        request = meta.get(_REQUEST_KEY, "")
        seen = meta.get(_SEEN_SOURCES_KEY, [])
        well_formed = isinstance(request, str) and isinstance(seen, list)
        sources = []
        for entry in seen if well_formed else []:
            if not (
                isinstance(entry, list)
                and len(entry) == 3
                and isinstance(entry[0], str)
                and isinstance(entry[1], dict)
                and isinstance(entry[2], str)
            ):
                well_formed = False
                break
            sources.append((entry[0], entry[1], entry[2]))
        if not well_formed:
            raise ValueError(
                f"_meta['{_REQUEST_KEY}'] must be text and _meta['{_SEEN_SOURCES_KEY}'] "
                "a list of [source, args, text]."
            )
        self.__dict__["_original_user_input"] = request
        self.__dict__["seen_sources"] = lambda: list(sources)

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(
            f"'{name}' is not available to a skill tool run by gaiacpp's tool host"
        )


def _input_schema(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The JSON schema the Python agent sends the model for *entry*."""
    properties: Dict[str, Any] = {}
    required = []
    for name, info in (entry.get("parameters") or {}).items():
        prop: Dict[str, Any] = {"type": info.get("type") or "string"}
        if info.get("description"):
            prop["description"] = info["description"]
        if info.get("enum"):
            prop["enum"] = list(info["enum"])
        if prop["type"] == "array":
            prop["items"] = dict(info.get("items") or {})
        properties[name] = prop
        if info.get("required", True):
            required.append(name)
    return {"type": "object", "properties": properties, "required": required}


def _call_result(result: Any, *, is_error: bool = False) -> Dict[str, Any]:
    """A ``tools/call`` result: the tool's value as text, and as an object when it is one."""
    if not isinstance(result, str):
        try:
            # Paths and dates become text; NaN has no JSON form and is refused.
            result = json.loads(json.dumps(result, default=str, allow_nan=False))
        except ValueError as exc:
            result = {
                "status": "error",
                "error": f"The tool's result is not JSON: {exc}",
            }
            is_error = True
    text = result if isinstance(result, str) else json.dumps(result)
    out: Dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    if isinstance(result, dict):
        out["structuredContent"] = result
    if is_error:
        out["isError"] = True
    return out


def _failed(result: Any) -> bool:
    return isinstance(result, dict) and result.get("status") == "error"


class ToolHost:
    """Serve the tools of the skill in *skill_dir* (found under root *root*).

    With *builtin* instead, serve one of GAIA's own Python tools: ``python``
    serves ``run_python``, ``skills`` serves ``capture_skill`` and ``skill_link`` serves the terminal app's
    ``/skills add``. ``fence`` and ``memory`` serve no tool: they answer
    workspace mode's ``gaia/fence/*`` and memory upkeep's ``gaia/memory/*``
    requests.
    """

    BUILTINS = ("python", "skills", "skill_link", "browser", "fence", "memory")

    def __init__(
        self,
        skill_dir: Optional[Path] = None,
        root: str = "",
        builtin: Optional[str] = None,
    ) -> None:
        if (skill_dir is None) == (builtin is None):
            raise ValueError("ToolHost serves either a skill or a builtin")
        if builtin is not None and builtin not in self.BUILTINS:
            raise ValueError(f"Unknown builtin '{builtin}'")
        self._skill_dir = Path(skill_dir) if skill_dir is not None else None
        self._root = root
        self._builtin = builtin
        self._builtin_host: Any = None
        self._skill: Any = None
        self._agent: Optional[_HostAgent] = None
        self._tools: Dict[str, Dict[str, Any]] = {}
        self._validators: Dict[tuple, Any] = {}

    @property
    def _loaded(self) -> bool:
        return self._skill is not None or self._builtin_host is not None

    # -- loading ---------------------------------------------------------

    def _load(self) -> None:
        if self._builtin is not None:
            if self._builtin == "python":
                from gaia.toolhost.python_host import PythonHost

                host: Any = PythonHost(self._validator)
            elif self._builtin == "skills":
                from gaia.toolhost.skill_capture_host import SkillCaptureHost

                host = SkillCaptureHost(self._validator)
            elif self._builtin == "skill_link":
                from gaia.toolhost.skill_link_host import SkillLinkHost

                host = SkillLinkHost()
            elif self._builtin == "browser":
                from gaia.toolhost.browser_host import BrowserHost

                host = BrowserHost(self._validator)
            elif self._builtin == "memory":
                from gaia.toolhost.memory_host import MemoryHost

                host = MemoryHost()
            else:  # "fence": the constructor took only BUILTINS
                from gaia.toolhost.fence_host import FenceHost

                host = FenceHost()
            host.load()
            self._builtin_host = host
            self._tools = host.tools
            return
        from gaia.skills.capture import code_is_deferred
        from gaia.skills.format import parse_skill_file
        from gaia.skills.loader import register_skill_tools

        skill = parse_skill_file(self._skill_dir, root=self._root)
        # Both refusals come before register_skill_tools: it imports tools.py.
        if self._root.startswith("claude-"):
            raise _Refused(
                f"Skill '{skill.name}' comes from a .claude folder, whose code GAIA "
                "never checked, so its tools stay off. Its instructions still apply."
            )
        if code_is_deferred(skill):
            raise _Refused(
                f"Skill '{skill.name}' was captured, not installed, and its code "
                "stays off until it is promoted. Its instructions still apply."
            )
        if skill.name == BROWSER_PANE_SKILL:
            raise _Refused(
                f"Skill '{skill.name}' drives GAIA desktop's browser pane, so the "
                "browser host (--builtin browser) serves its tools."
            )
        if skill.name in NEEDS_FULL_AGENT:
            raise _Refused(
                f"Skill '{skill.name}' needs {NEEDS_FULL_AGENT[skill.name]}, which "
                "gaiacpp does not run skill tools with yet. Its instructions still apply."
            )
        prefix = f"{skill.name}/"
        entries = register_skill_tools(skill)
        self._skill = skill
        self._agent = _HostAgent(skill)
        self._tools = {key[len(prefix) :]: entry for key, entry in entries.items()}

    # -- requests --------------------------------------------------------

    def handle(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """The result of one request; raises _Refused for a JSON-RPC error."""
        if method == "initialize":
            try:
                self._load()
            except _Refused:
                raise
            except Exception as exc:  # the reason reaches gaiacpp's load_skill
                raise _Refused(f"{type(exc).__name__}: {exc}") from exc
            requested = params.get("protocolVersion")
            return {
                "protocolVersion": (
                    requested if isinstance(requested, str) else "2025-06-18"
                ),
                "capabilities": {"tools": {}},
                "serverInfo": _SERVER_INFO,
            }
        if method == "ping":
            return {}
        if not self._loaded:
            raise _Refused("The tool host was not initialized.")
        if method == "tools/list":
            return {"tools": [self._describe(n, e) for n, e in self._tools.items()]}
        if method == "tools/call":
            return self._call(params)
        if method == _CONFIRMATION_METHOD:
            return self._confirmation(params)
        own = getattr(self._builtin_host, "methods", {}).get(method)
        if own is not None:
            try:
                return own(params)
            except Exception as exc:  # gaiacpp reports it; nothing runs on a guess
                raise _Refused(f"{type(exc).__name__}: {exc}") from exc
        raise _Refused(f"Method not found: {method}")

    def _confirmation(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """Whether a call needs the user's OK first: {"needed": bool, "note": str}."""
        ask = getattr(self._builtin_host, "confirmation", None)
        if ask is None:
            raise _Refused(
                f"{_CONFIRMATION_METHOD} is answered by the browser host only."
            )
        name = params.get("name")
        args = params.get("arguments")
        meta = params.get("_meta")
        refusal = getattr(self._builtin_host, "refusal", None)
        if isinstance(name, str) and refusal is not None and refusal(name):
            # Nothing can run: the call itself says what is missing, with nothing to approve.
            return {"needed": False, "note": ""}
        if not isinstance(name, str) or name not in self._tools:
            raise _Refused(f"{_CONFIRMATION_METHOD}: unknown tool {name!r}.")
        if not isinstance(args, dict) or not isinstance(meta, dict):
            raise _Refused(f"{_CONFIRMATION_METHOD} needs arguments and _meta objects.")
        try:
            self._builtin_host.prepare(meta)
            return ask(name, args)
        except Exception as exc:  # gaiacpp asks the user when no answer comes
            raise _Refused(f"{type(exc).__name__}: {exc}") from exc

    def _describe(self, name: str, entry: Dict[str, Any]) -> Dict[str, Any]:
        from gaia.agents.base.agent import TOOLS_REQUIRING_CONFIRMATION

        # Named like a gated core tool: gaiapy asks before every call, so gaiacpp must.
        return {
            "name": name,
            "description": entry.get("description") or "",
            "inputSchema": _input_schema(entry),
            "annotations": {
                "readOnlyHint": bool(getattr(self._builtin_host, "READ_ONLY", False)),
                _ASKS_FIRST_KEY: (
                    self._builtin_host.ASKS_FIRST
                    if self._builtin_host is not None
                    else name in TOOLS_REQUIRING_CONFIRMATION
                ),
            },
        }

    def _validator(self, meta: Any) -> Any:
        from gaia.security import PathValidator

        if isinstance(meta, dict) and meta.get(_FULL_ACCESS_KEY) is True:
            return None  # gaiacpp runs with full access: no folder is checked
        folders = meta.get(_ALLOWED_PATHS_KEY) if isinstance(meta, dict) else None
        if not isinstance(folders, list) or not all(
            isinstance(f, str) and f.strip() for f in folders
        ):
            raise _Refused(
                f"tools/call needs _meta['{_ALLOWED_PATHS_KEY}']: the folders this "
                f"call may touch, as a list of paths (or _meta['{_FULL_ACCESS_KEY}'])."
            )
        key = tuple(folders)
        validator = self._validators.get(key)
        if validator is None:
            try:
                validator = PathValidator(
                    allowed_paths=list(folders), interactive_check=lambda: False
                )
                if self._skill is not None:
                    validator.add_read_only_path(str(self._skill.directory))
            except Exception as exc:
                raise _Refused(
                    f"The folders this call may touch can't be checked: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            self._validators[key] = validator
        return validator

    def _call(self, params: Dict[str, Any]) -> Dict[str, Any]:
        from gaia.skills.context import path_argument_refusal
        from gaia.skills.errors import SkillPermissionError

        name = params.get("name")
        entry = self._tools.get(name) if isinstance(name, str) else None
        refusal = getattr(self._builtin_host, "refusal", None)
        missing = refusal(name) if entry is None and refusal is not None else None
        if missing:
            return _call_result({"status": "error", "error": missing}, is_error=True)
        if entry is None:
            known = ", ".join(sorted(self._tools)) or "(none)"
            owner = "This skill" if self._skill is not None else "This host"
            return _call_result(
                {
                    "status": "error",
                    "error": f"Unknown tool '{name}'. {owner} has: {known}.",
                },
                is_error=True,
            )
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return _call_result(
                {"status": "error", "error": "Tool arguments must be an object."},
                is_error=True,
            )
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        if self._builtin_host is not None:
            try:
                self._builtin_host.prepare(meta)
            except Exception as exc:  # answered, never a dead host
                return _call_result(
                    {"status": "error", "error": str(exc)}, is_error=True
                )
        else:
            agent = self._agent
            try:
                agent.path_validator = self._validator(params.get("_meta"))
                agent.take_conversation(meta)
                refusal = path_argument_refusal(agent, args)
            except Exception as exc:  # answered, never a dead host
                return _call_result(
                    {"status": "error", "error": str(exc)}, is_error=True
                )
            if refusal is not None:
                return _call_result(refusal, is_error=True)
        staging = meta.get(_UNDO_STAGING_KEY)
        relay = _RelayRecorder(Path(staging)) if isinstance(staging, str) else None
        owner = f"skill '{self._skill.name}'" if self._skill is not None else "GAIA"
        try:
            with _relaying(relay), self._bound() as wrap:
                result = wrap(entry["function"])(**args)
        except SkillPermissionError as exc:
            out = _call_result({"status": "error", "error": str(exc)}, is_error=True)
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            out = _call_result(
                {
                    "status": "error",
                    "error": f"Tool '{name}' of {owner} failed: "
                    f"{type(exc).__name__}: {exc}",
                },
                is_error=True,
            )
        else:
            out = _call_result(result, is_error=_failed(result))
        if relay is not None and (relay.files or relay.untracked):
            # Sent even when the tool failed: it may have changed files part-way.
            out["_meta"] = {
                _UNDO_RECORD_KEY: {"files": relay.files, "untracked": relay.untracked}
            }
        return out

    @contextlib.contextmanager
    def _bound(self) -> Iterator[Any]:
        """How a tool function is called: a skill's inside its declared permissions."""
        if self._skill is None:
            yield lambda function: function
            return
        from gaia.skills.context import bind

        with bind(self._agent, self._skill) as call:
            yield call.wrap


@contextlib.contextmanager
def _relaying(relay: Optional[_RelayRecorder]) -> Iterator[None]:
    """Make *relay* the turn recorder the skill's ``before_change`` calls reach."""
    if relay is None:
        yield
        return
    from gaia.agents.base import file_snapshots

    token = file_snapshots._ACTIVE.set(relay)  # pylint: disable=protected-access
    try:
        yield
    finally:
        file_snapshots._ACTIVE.reset(token)  # pylint: disable=protected-access


def serve(host: ToolHost, reader: TextIO, writer: TextIO) -> None:
    """Answer newline-delimited JSON-RPC requests from *reader* until it closes."""

    def send(message: Dict[str, Any]) -> None:
        writer.write(json.dumps(message) + "\n")
        writer.flush()

    for line in reader:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": str(exc)},
                }
            )
            continue
        if not isinstance(message, dict) or "method" not in message:
            continue
        if "id" not in message:  # a notification: nothing to answer
            continue
        params = message.get("params")
        try:
            result = host.handle(
                str(message["method"]), params if isinstance(params, dict) else {}
            )
        except _Refused as exc:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "error": {"code": -32603, "message": str(exc)},
                }
            )
            continue
        send({"jsonrpc": "2.0", "id": message["id"], "result": result})


def _protocol_stdin() -> TextIO:
    """The real stdin, kept for the protocol; fd 0 then reads nothing.

    A tool that calls ``input()``, or a program it starts, would otherwise read
    gaiacpp's next request.
    """
    protocol = io.TextIOWrapper(
        os.fdopen(os.dup(sys.stdin.fileno()), "rb"), encoding="utf-8"
    )
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, sys.stdin.fileno())
    os.close(null)
    sys.stdin = open(
        os.devnull, encoding="utf-8"
    )  # pylint: disable=consider-using-with
    return protocol


def _protocol_stdout() -> TextIO:
    """The real stdout, kept for the protocol; fd 1 then points at stderr.

    A tool that prints, or a library that writes to fd 1, would otherwise put
    text in the middle of a JSON-RPC message.
    """
    protocol = os.fdopen(
        os.dup(sys.stdout.fileno()), "w", encoding="utf-8", newline="\n"
    )
    sys.stdout.flush()
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    return protocol


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m gaia.toolhost",
        description="Serve one skill's Python tools, or one of GAIA's own, to gaiacpp over MCP on stdio.",
    )
    served = parser.add_mutually_exclusive_group(required=True)
    served.add_argument("--skill", help="The skill's folder (holding SKILL.md).")
    served.add_argument(
        "--builtin",
        choices=ToolHost.BUILTINS,
        help="One of GAIA's own Python tools instead: python serves run_python, "
        "skills serves capture_skill, skill_link serves "
        "the terminal app's /skills add, browser serves the live browser tools, "
        "fence answers workspace mode's sandbox requests, memory runs "
        "memory upkeep.",
    )
    parser.add_argument(
        "--root",
        help="Label of the skill root it was found under, e.g. agent-bundled or user.",
    )
    args = parser.parse_args(argv)
    if args.skill and not args.root:
        parser.error("--skill needs --root")
    host = (
        ToolHost(Path(args.skill), args.root)
        if args.skill
        else ToolHost(builtin=args.builtin)
    )
    writer = _protocol_stdout()
    reader = _protocol_stdin()
    serve(host, reader, writer)
    return 0
