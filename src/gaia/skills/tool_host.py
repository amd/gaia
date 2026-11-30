# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Serve one skill's own tools to another program, over MCP on stdio.

A skill may ship tools as Python (``tools.py``). The Python agent imports them
into its own process. An agent that is not Python, such as ``gaiacpp``, cannot,
so it starts this host (``gaia skill tool-host --skill-dir <dir>``) and talks
to it like any MCP server: ``initialize``, ``tools/list``, ``tools/call``, one
JSON-RPC message per line.

The host loads the skill the way the Python agent does
(:func:`gaia.skills.loader.register_skill_tools`), so the manifest check, the
permission gate and the tier ceiling all apply, and runs each call inside
:func:`gaia.skills.context.bind`, so a tool's file access goes through a real
:class:`gaia.security.PathValidator`. That validator is given the folders the
caller named (``--allow-dir``) and nobody to ask: a path outside them is
refused, never prompted for. A tool that needs a person's approval, a
connector the Python agent holds, or the agent's own state is refused the same
way, with the tool's own error.

stdout carries only the protocol. Anything a tool prints goes to stderr.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import IO, Any, Dict, List, Optional

from gaia.logger import get_logger

logger = get_logger(__name__)

PROTOCOL_VERSION = "2024-11-05"

#: Printed by ``--probe``: a caller checks this before offering skills that need it.
PROBE_MARKER = "gaia-skill-tool-host"

_JSON_TYPES = {"string", "integer", "number", "boolean", "array", "object"}


class _HostAgent:
    """What a skill tool sees as its agent: the caller's folders, nobody to ask."""

    def __init__(
        self,
        allowed_dirs: List[str],
        private: bool = False,
        offline: bool = False,
        model: str = "",
    ) -> None:
        from gaia.security import PathValidator

        #: The caller runs with the web off: nothing here may go online.
        self.offline = offline
        #: The model the caller chats with, for a tool that asks a model itself
        #: (rewording a document to be read aloud, tidying a transcript).
        self.model_id = model or None
        # Counted by the caller's turns (the ``gaia/turn`` request): the mail
        # tools reset their per-turn reading budget when it changes.
        self._turn_seq = 0

        self.path_validator = PathValidator(
            allowed_paths=list(allowed_dirs), interactive_check=lambda: False
        )
        # Some tool sets read the validator under this name (the download tool):
        # with only one of the two set, they would check nothing.
        self._path_validator = self.path_validator
        self._completion_evidence = None
        # Read by memory_writes_refused: a private or memory-off chat saves nothing.
        self._incognito = private

    def _make_extraction_chat(self) -> Any:
        return _extraction_chat(self)

    def init_sd_like_the_flagship(self) -> None:
        """The image tools as the Python agent sets them up: following the saved
        image model, size and steps (Settings > Images), so either agent makes
        the same image."""
        self.init_sd(follow_user_settings=True)  # pylint: disable=no-member


def _extraction_chat(agent: Any) -> Any:
    """A fresh model client for a tool that asks the model a question itself.

    The Python agent hands such a tool a copy of its own chat client. Here it
    is one on the caller's model, so the question goes to the model that is
    already loaded and not to a second one.
    """
    from gaia.chat.sdk import AgentConfig, AgentSDK

    options: Dict[str, Any] = {"temperature": 0}
    if agent.model_id:
        options["model"] = agent.model_id
    return AgentSDK(AgentConfig(**options))


#: The scope the flagship's learned skill changes sit under, whichever program runs it.
FLAGSHIP_SCOPE = "installed:gaia"
#: The scope the Python flagship used before it carried an id; those lessons still apply.
LEGACY_FLAGSHIP_SCOPE = "GaiaAgent"
#: What a caller may say about its turn; anything else is "unknown", and refused.
_PROVENANCES = ("user_instruction", "tool_content")


class _LearningAgent(_HostAgent):
    """The stand-in the lesson tool runs on.

    The caller says, before each call, which skills it has loaded and whether
    anything but the user has spoken this turn (``gaia/learning``). Until it
    does, nothing is loaded and the turn's provenance is unknown, so a lesson
    is refused. Lessons go to the flagship's own scope in this user's memory,
    so one taught to either program applies in both.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.loaded_skills: Dict[str, Any] = {}
        self.overlaid_skills: Dict[str, List[str]] = {}
        self._provenance = "unknown"
        self._effective_skill_cache: Dict[Any, str] = {}
        self._store: Any = None

    @property
    def _memory_store(self) -> Any:
        # A private or memory-off chat changes nothing stored, not even by reading it.
        if self._incognito:
            return None
        if self._store is None:
            from gaia.agents.base.memory_store import MemoryStore

            self._store = MemoryStore()
        return self._store

    def learned_skills_enabled(self) -> bool:
        from gaia.agents.base.agent import Agent

        return Agent.learned_skills_enabled(self)

    def learned_skill_scope(self) -> str:
        return FLAGSHIP_SCOPE

    def learned_skill_scopes(self) -> tuple:
        return (FLAGSHIP_SCOPE, LEGACY_FLAGSHIP_SCOPE)

    def turn_content_provenance(self) -> str:
        return self._provenance


def _take_learning_state(agent: Any, params: Dict[str, Any]) -> None:
    """Record what the caller says of its turn: the loaded skills, and who has spoken."""
    from types import SimpleNamespace

    loaded: Dict[str, Any] = {}
    for item in params.get("loaded") or []:
        if not isinstance(item, dict):
            continue
        name, body, version = item.get("name"), item.get("body"), item.get("version")
        if isinstance(name, str) and name and isinstance(body, str):
            loaded[name] = SimpleNamespace(
                name=name,
                body=body,
                version=version if isinstance(version, str) and version else None,
            )
    agent.loaded_skills = loaded
    # The chat's memory mode can change after this host started: the caller's word now counts.
    if isinstance(params.get("private"), bool):
        agent._incognito = params["private"]
    said = params.get("provenance")
    agent._provenance = said if said in _PROVENANCES else "unknown"


def _effective_body(agent: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """A skill's body with this user's learned changes applied, and which applied."""
    from types import SimpleNamespace

    from gaia.agents.base.agent import effective_skill_body

    name, body = params["name"], params["body"]
    # Read fresh: a change undone from the command line since the last load counts.
    agent._effective_skill_cache.clear()
    agent.overlaid_skills.pop(name, None)
    resolved = effective_skill_body(agent, SimpleNamespace(name=name, body=body))
    return {"body": resolved, "applied": agent.overlaid_skills.get(name, [])}


def needs_confirmation(agent: Any, name: str, arguments: Dict[str, Any]) -> bool:
    """Whether the user must approve this call first, by the tool set's own hooks.

    The same hooks the Python agent consults (``CONFIRMATION_HOOKS``: a browser
    click on a signed-in site, a sign-in). A hook that fails says yes: a gate
    that opens when it is confused is not a gate.
    """
    # Every class's hooks, as Agent.confirmation_hooks gathers them.
    hooks: List[str] = []
    for klass in type(agent).__mro__:
        for declared in getattr(klass, "CONFIRMATION_HOOKS", ()) or ():
            if declared not in hooks:
                hooks.append(declared)
    for hook in hooks:
        check = getattr(agent, hook, None)
        if not callable(check):
            continue
        try:
            if check(name, arguments):
                return True
        except Exception as exc:  # noqa: BLE001 - the call is asked about instead
            logger.warning(
                "%s could not judge %s (%s); the user is asked first", hook, name, exc
            )
            return True
    return False


def close(host: Any) -> None:
    """Release what a tool set holds open, such as a browser."""
    cleanup = getattr(getattr(host, "agent", None), "cleanup_browser_use", None)
    if callable(cleanup):
        cleanup()


def online_refusal(agent: Any, arguments: Dict[str, Any]) -> Optional[str]:
    """Why this call may not run with the web off, or ``None``.

    The caller keeps its own online tools away from the model when the web is
    off, but cannot see inside a tool it only hosts, so an argument that is a
    web address is refused here.
    """
    if not getattr(agent, "offline", False):
        return None

    def addresses(value: Any):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from addresses(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                yield from addresses(item)

    for text in addresses(arguments):
        if text.strip().lower().startswith(("http://", "https://", "ftp://")):
            return (
                "The web is off for this run, so a tool may not be given a web "
                f"address ({text.strip()[:80]}). Tell the user it needs the web."
            )
    return None


def input_schema(entry: Dict[str, Any], declared: Dict[str, Dict[str, Any]]) -> dict:
    """The JSON schema for one tool, from its registered parameters.

    *declared* is the manifest's ``parameters`` for the same tool, which the
    loader has already held the function's signature to; it fills in a type the
    function left unannotated.
    """
    properties: Dict[str, Any] = {}
    required: List[str] = []
    for name, info in (entry.get("parameters") or {}).items():
        kind = info.get("type") or (declared.get(name) or {}).get("type")
        prop: Dict[str, Any] = {"type": kind} if kind in _JSON_TYPES else {}
        if info.get("description"):
            prop["description"] = info["description"]
        if info.get("enum"):
            prop["enum"] = list(info["enum"])
        properties[name] = prop
        if info.get("required", (declared.get(name) or {}).get("required", False)):
            required.append(name)
    return {"type": "object", "properties": properties, "required": required}


class ToolHost:
    """One skill's tools, answering MCP requests."""

    def __init__(
        self,
        skill_dir: str,
        allowed_dirs: List[str],
        private: bool = False,
        offline: bool = False,
        model: str = "",
    ) -> None:
        from gaia.skills.capture import code_is_deferred, deferred_remedy
        from gaia.skills.errors import SkillPermissionError
        from gaia.skills.format import parse_skill_file
        from gaia.skills.loader import register_skill_tools
        from gaia.skills.manager import ROOT_USER, user_skills_dir

        folder = Path(skill_dir).resolve()
        user_root = user_skills_dir().resolve()
        installed = folder.parent == user_root
        self.skill = parse_skill_file(folder, root=ROOT_USER if installed else None)
        # The gates the Python agent applies before it imports a skill's code:
        # an installed skill must still match what its signature covered, and a
        # captured skill's code stays inert until a person promotes it.
        if installed:
            from gaia.skills.drift import assert_no_fatal_drift

            assert_no_fatal_drift(user_root, self.skill)
        if code_is_deferred(self.skill):
            raise SkillPermissionError(
                f"Skill '{self.skill.name}' ships code nobody has approved yet, so "
                f"its tools are not run. Review it, then run "
                f"{deferred_remedy(self.skill)} in a terminal."
            )
        # Raises SkillValidationError / SkillPermissionError: a skill whose tools
        # can't be trusted to load serves nothing.
        entries = register_skill_tools(self.skill)
        prefix = self.skill.name + "/"
        self.tools = {name[len(prefix) :]: entry for name, entry in entries.items()}
        self.declared = {tool.name: tool.parameters for tool in self.skill.gaia.tools}
        self.server_name = f"gaia-skill-{self.skill.name}"
        self.agent = _HostAgent(allowed_dirs, private, offline, model)

    def listing(self) -> List[dict]:
        return [
            {
                "name": name,
                "description": entry.get("description") or "",
                "inputSchema": input_schema(entry, self.declared.get(name, {})),
            }
            for name, entry in sorted(self.tools.items())
        ]

    def call(self, name: str, arguments: Dict[str, Any]) -> dict:
        """Run one tool. A failure is the result, marked ``isError``, never a crash."""
        from gaia.skills import context

        entry = self.tools.get(name)
        if entry is None:
            return _text(
                f"The '{self.skill.name}' skill has no tool named '{name}'. "
                f"Its tools: {', '.join(sorted(self.tools)) or 'none'}.",
                error=True,
            )
        # As the Python agent does before any skill tool runs: a path argument
        # outside the caller's folders never reaches the tool body.
        blocked = online_refusal(self.agent, arguments)
        if blocked is not None:
            return _text(blocked, error=True)
        refusal = context.path_argument_refusal(self.agent, arguments)
        if refusal is not None:
            return _text(json.dumps(refusal, ensure_ascii=False), error=True)
        try:
            with context.bind(self.agent, self.skill) as call:
                result = call.wrap(entry["function"])(**arguments)
        except (SystemExit, KeyboardInterrupt) as exc:
            # A tool must not be able to end the host for the skill's other tools.
            return _text(f"{name} tried to exit ({type(exc).__name__}).", error=True)
        except TypeError as exc:
            # Almost always the model's arguments: say which, so it can call again.
            return _text(f"{name} could not be called: {exc}", error=True)
        except (
            Exception
        ) as exc:  # noqa: BLE001 - reported to the caller as the tool's error
            return _text(f"{name} failed: {type(exc).__name__}: {exc}", error=True)
        if isinstance(result, str):
            return _text(result)
        try:
            body = json.dumps(result, ensure_ascii=False, default=str)
        except (TypeError, ValueError) as exc:
            return _text(
                f"{name} returned something that is not JSON: {exc}", error=True
            )
        out = _text(body)
        if isinstance(result, dict):
            out["structuredContent"] = json.loads(body)
        return out


def _web_client(host: Any) -> None:
    from gaia.web.client import WebClient

    host._web_client = WebClient()


#: The front-ends app_help can answer for, as ``gaia/surface`` names them.
APP_SURFACES = frozenset({"agent_ui", "tui", "cli", "messaging"})


def _app_surface(host: Any) -> None:
    # app_help reads ``config.surface``; the caller sets it per call (``gaia/surface``).
    from types import SimpleNamespace

    host.config = SimpleNamespace(surface=None)


#: The Python agent's own tool sets another agent may ask this host to serve,
#: by their name in ``gaia.agents.registry.KNOWN_TOOLS``: the method that
#: registers the set's tools on its host, and what must be set up first.
TOOL_SETS: Dict[str, tuple] = {
    "app_help": ("register_app_help_tools", _app_surface),
    "audio": ("register_audio_tools", None),
    "audio_generation": ("init_audio_generation", None),
    "browser": ("register_browser_tools", _web_client),
    # Registers nothing where Playwright is not installed, so it is then not listed.
    "browser_use": ("register_browser_use_tools", None),
    "dictation": ("register_dictation_tools", None),
    "email": ("register_email_tools", None),
    "sd": ("init_sd_like_the_flagship", None),
    "skill_learning": ("register_skill_learning_tools", None),
}
#: Sets whose every tool goes online: not served at all with the web off.
ONLINE_TOOL_SETS = frozenset({"browser", "browser_use", "email"})


class ToolSetHost:
    """One of the Python agent's own tool sets, answering MCP requests.

    The tools are the same functions the Python agent registers, on a stand-in
    host that holds what they read off their agent: the caller's folders and
    whether the chat saves anything. They reach the model server, the user's
    connected accounts and local models the same way, through this user's GAIA
    home and environment.
    """

    def __init__(
        self,
        name: str,
        allowed_dirs: List[str],
        private: bool = False,
        offline: bool = False,
        model: str = "",
    ) -> None:
        from gaia.agents.base.tools import _TOOL_REGISTRY
        from gaia.agents.registry import KNOWN_TOOLS

        if name not in TOOL_SETS:
            raise ValueError(
                f"'{name}' is not a tool set this host serves. It serves: "
                f"{', '.join(sorted(TOOL_SETS))}."
            )
        if offline and name in ONLINE_TOOL_SETS:
            raise ValueError(
                f"The {name} tools go online, and the web is off for this run."
            )
        import importlib

        module, class_name = KNOWN_TOOLS[name]
        mixin = getattr(importlib.import_module(module), class_name)
        register, setup = TOOL_SETS[name]
        base = _LearningAgent if name == "skill_learning" else _HostAgent
        host = type("ToolSetHostAgent", (mixin, base), {})(
            allowed_dirs, private, offline, model
        )
        if setup is not None:
            setup(host)
        before = dict(_TOOL_REGISTRY)
        try:
            getattr(host, register)()
            self.tools = {
                tool: entry
                for tool, entry in _TOOL_REGISTRY.items()
                if tool not in before or entry is not before[tool]
            }
        finally:
            # Served from here, not left in the process-wide registry.
            _TOOL_REGISTRY.clear()
            _TOOL_REGISTRY.update(before)
        from gaia.agents.base.model_features import platform_withheld_tools

        # What the Python agent withholds on this PC is withheld here too.
        not_here = platform_withheld_tools()
        reasons = [not_here[tool] for tool in sorted(self.tools) if tool in not_here]
        self.tools = {t: e for t, e in self.tools.items() if t not in not_here}
        if reasons and not self.tools:
            raise ValueError(reasons[0])
        self.name = name
        self.agent = host
        self.server_name = f"gaia-tools-{name}"

    def listing(self) -> List[dict]:
        return [
            {
                "name": tool,
                "description": entry.get("description") or "",
                "inputSchema": input_schema(entry, {}),
            }
            for tool, entry in sorted(self.tools.items())
        ]

    def call(self, name: str, arguments: Dict[str, Any]) -> dict:
        """Run one tool. A failure is the result, marked ``isError``, never a crash."""
        from gaia.skills import context

        entry = self.tools.get(name)
        if entry is None:
            return _text(
                f"The {self.name} tools have no '{name}'. They are: "
                f"{', '.join(sorted(self.tools))}.",
                error=True,
            )
        blocked = online_refusal(self.agent, arguments)
        if blocked is not None:
            return _text(blocked, error=True)
        refusal = context.path_argument_refusal(self.agent, arguments)
        if refusal is not None:
            return _text(json.dumps(refusal, ensure_ascii=False), error=True)
        try:
            result = entry["function"](**arguments)
        except (SystemExit, KeyboardInterrupt) as exc:
            return _text(f"{name} tried to exit ({type(exc).__name__}).", error=True)
        except TypeError as exc:
            return _text(f"{name} could not be called: {exc}", error=True)
        except (
            Exception
        ) as exc:  # noqa: BLE001 - reported to the caller as the tool's error
            return _text(f"{name} failed: {type(exc).__name__}: {exc}", error=True)
        if isinstance(result, str):
            return _text(result)
        try:
            body = json.dumps(result, ensure_ascii=False, default=str)
        except (TypeError, ValueError) as exc:
            return _text(
                f"{name} returned something that is not JSON: {exc}", error=True
            )
        out = _text(body)
        if isinstance(result, dict):
            out["structuredContent"] = json.loads(body)
        return out


def tool_sets() -> Dict[str, List[str]]:
    """Every tool set this host serves, with the tools it brings.

    A set that cannot be built here (a missing optional package) is left out,
    with the reason on stderr.
    """
    found: Dict[str, List[str]] = {}
    for name in sorted(TOOL_SETS):
        try:
            tools = sorted(ToolSetHost(name, []).tools)
            if tools:  # a set that registers nothing here is not offered
                found[name] = tools
        except (
            Exception
        ) as exc:  # noqa: BLE001 - one unusable set must not hide the rest
            sys.stderr.write(f"tool set '{name}' is not available here: {exc}\n")
    return found


def _text(text: str, *, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _reply(request_id: Any, result: Any = None, error: Optional[dict] = None) -> dict:
    message: Dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
    if error is not None:
        message["error"] = error
    else:
        message["result"] = result
    return message


def handle(host: Any, message: Dict[str, Any]) -> Optional[dict]:
    """The reply to one JSON-RPC message, or ``None`` for a notification."""
    method = message.get("method")
    if "id" not in message:
        return None
    request_id = message["id"]
    params = message.get("params") or {}
    if not isinstance(params, dict):
        return _reply(
            request_id,
            error={"code": -32602, "message": "params must be an object."},
        )
    if method == "initialize":
        from gaia.version import __version__

        return _reply(
            request_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": host.server_name,
                    "version": __version__,
                },
            },
        )
    if method == "ping":
        return _reply(request_id, {})
    if method == "gaia/surface" and getattr(host, "name", "") == "app_help":
        surface = params.get("surface")
        if surface not in APP_SURFACES and surface not in ("", None):
            return _reply(
                request_id,
                error={
                    "code": -32602,
                    "message": f"gaia/surface needs one of {sorted(APP_SURFACES)}, "
                    f"or an empty string for none; got {surface!r}.",
                },
            )
        host.agent.config.surface = surface or None
        return _reply(request_id, {})
    if method == "gaia/turn":
        # The caller began a new turn: what a tool keeps per turn starts over.
        host.agent._turn_seq += 1
        return _reply(request_id, {})
    if method in ("gaia/learning", "gaia/effective_body") and isinstance(
        getattr(host, "agent", None), _LearningAgent
    ):
        if method == "gaia/learning":
            _take_learning_state(host.agent, params)
            return _reply(request_id, {})
        if not isinstance(params.get("name"), str) or not isinstance(
            params.get("body"), str
        ):
            return _reply(
                request_id,
                error={
                    "code": -32602,
                    "message": "gaia/effective_body needs a skill name and its body.",
                },
            )
        return _reply(request_id, _effective_body(host.agent, params))
    if method == "gaia/needs_confirmation":
        name, arguments = params.get("name"), params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return _reply(
                request_id,
                error={
                    "code": -32602,
                    "message": "gaia/needs_confirmation needs a tool name and an object of arguments.",
                },
            )
        return _reply(
            request_id, {"confirm": needs_confirmation(host.agent, name, arguments)}
        )
    if method == "tools/list":
        return _reply(request_id, {"tools": host.listing()})
    if method == "tools/call":
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(params.get("name"), str) or not isinstance(arguments, dict):
            return _reply(
                request_id,
                error={
                    "code": -32602,
                    "message": "tools/call needs a tool name and an object of arguments.",
                },
            )
        return _reply(request_id, host.call(params["name"], arguments))
    return _reply(
        request_id, error={"code": -32601, "message": f"Unknown method: {method}"}
    )


def serve(host: Any, lines: IO[str], out: IO[str]) -> None:
    """Answer requests from *lines* on *out* until the caller closes its end."""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply: Optional[dict] = _reply(
                None, error={"code": -32700, "message": "That line is not JSON."}
            )
        else:
            reply = handle(host, message) if isinstance(message, dict) else None
        if reply is not None:
            out.write(json.dumps(reply, ensure_ascii=False) + "\n")
            out.flush()


def main(
    skill_dir: Optional[str],
    allowed_dirs: List[str],
    private: bool = False,
    tool_set: Optional[str] = None,
    offline: bool = False,
    model: str = "",
) -> int:
    """Run the host on this process's stdin and stdout."""
    # Keep the protocol's stdout to ourselves: a tool's print() must not corrupt it.
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    from gaia.logger import route_console_logging_to_stderr

    route_console_logging_to_stderr()
    host: Any
    if tool_set is not None:
        host = ToolSetHost(tool_set, allowed_dirs, private, offline, model)
    else:
        assert skill_dir is not None
        host = ToolHost(skill_dir, allowed_dirs, private, offline, model)
    stdin = open(sys.stdin.fileno(), "r", encoding="utf-8", closefd=False)
    try:
        serve(host, stdin, protocol)
    finally:
        close(host)
    return 0


__all__ = [
    "PROBE_MARKER",
    "PROTOCOL_VERSION",
    "ToolHost",
    "handle",
    "input_schema",
    "main",
    "serve",
]
