# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""MCP server exposing GAIA computer use to other local MCP clients.

A thin wrapper: it serves exactly the functions
:func:`gaia.computer.tools.build_tools` returns, so the tools' names,
descriptions and parameters are the flagship's own. The engine still checks
the capability level and app grants on every call. The one tool of its own is
``request_app_access``, the only way an MCP client can get an app granted.

It starts only when computer use is on (its level is not off) and the user has
also turned on this server (``GAIA_COMPUTER_MCP=1``). It never raises the
level: the level saved by ``gaia computer-use enable`` is the ceiling.

A call a person must approve, and every app grant, is confirmed through MCP
elicitation; when the client cannot ask, the call is refused. Elicitation is
answered by the client, so an approval is only as trustworthy as the client
that relays it: a client that answers "yes" itself instead of asking its user
defeats the prompt. GAIA's own clients put the question to a real person; only
connect clients you trust to do the same.

Usage:
    GAIA_COMPUTER_MCP=1 python -m gaia.mcp.servers.computer_mcp   # stdio only
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

import anyio
from mcp.server import MCPServer
from mcp.server.elicitation import render_elicitation_schema
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.exceptions import MCPError, NoBackChannelError
from mcp.types import (
    CallToolResult,
    ClientCapabilities,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
    ToolAnnotations,
)
from mcp.types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from gaia.computer.engine import MAX_STEPS, Computer
from gaia.computer.gate import (
    TIER_CLICK,
    TIER_CONFIRM,
    TIER_FULL,
    TIER_NEVER,
    TIER_VIEW,
    CapabilityStore,
    Gate,
    PersonApproval,
    app_key,
    tier_of,
)
from gaia.computer.model import Level, Risk
from gaia.computer.names import READ_ONLY_TOOLS, REQUEST_TOOLS
from gaia.computer.tools import BatchStep, build_tools
from gaia.logger import get_logger

logger = get_logger(__name__)

SERVER_NAME = "gaia-computer"
_BATCH_STEPS = TypeAdapter(List[BatchStep])
#: Turns this server on. Off unless set; computer use itself must be on too.
MCP_SWITCH_ENV = "GAIA_COMPUTER_MCP"
_ON = {"1", "true", "on", "yes"}
#: The only request tool served; the level is never raised over MCP.
REQUEST_APP_TOOL = REQUEST_TOOLS[1]
#: Key of the confirmation question in a 2026-07-28 ``InputRequiredResult``.
_CONFIRM_KEY = "confirm"
#: Unanswered confirmations kept at once, and how long each stays answerable.
PENDING_LIMIT = 64
PENDING_SECONDS = 120.0
#: Where a person turns computer use on or up: the app's control first.
_IN_THE_APP = (
    "in GAIA's Settings under Computer use, or `/computer-use` in the terminal app"
)
_ENABLE_HINT = (
    f"a person turns it on {_IN_THE_APP} (an agent cannot do it for them). "
    "With no GAIA app, they run `gaia computer-use enable` in a terminal"
)
#: Over MCP there is no tool that raises the level, so a refusal names what does.
_HOW_TO_RAISE = (
    f"they raise it themselves {_IN_THE_APP}. With no GAIA app, they run "
    "`gaia computer-use enable` in a terminal (add `--level apps` for the "
    "controls inside apps). Tell them that; nothing you can call raises it."
)
_TRUST_NOTE = (
    "Approval over MCP is answered by the connected app, so it is only as "
    "trustworthy as that app."
)
# Keep the full UTF-8 question within gaiacpp's kMaxMcpElicitationMessageBytes.
_MAX_QUESTION_BYTES = 64 * 1024

_RISK_WHY = {
    Risk.UNRESTORABLE: "What it replaces cannot be put back automatically.",
    Risk.CONSEQUENTIAL: (
        "It cannot be undone, or GAIA could not tell exactly what it would do."
    ),
    Risk.ADMIN: "It needs administrator rights.",
}
_TIER_ALLOWS = {
    TIER_FULL: "read its windows and press and type in them",
    TIER_CONFIRM: "read its windows; every click or change in them asks you first",
    TIER_CLICK: "read its windows and click in them, but not type",
    TIER_VIEW: "read its windows, but not click or type in them",
}
_REASON_CHARS = 200


class ComputerMCPDisabled(RuntimeError):
    """The server may not start: computer use or this server is switched off."""


class Approval(BaseModel):
    """The one answer the confirmation form asks for."""

    approve: bool = Field(description="Allow this")


def saved_store() -> CapabilityStore:
    """The store holding the computer-use level the user saved for the flagship.

    The OS credential store, where only ``gaia computer-use enable`` at an
    interactive terminal writes it; the simulated PC has its own.
    """
    from gaia.computer import store

    return store.saved_store()


def mcp_switch_on() -> bool:
    """Whether the user has turned on serving computer use over MCP."""
    return os.environ.get(MCP_SWITCH_ENV, "").strip().lower() in _ON


def require_enabled(gate: Gate) -> None:
    """Raise :class:`ComputerMCPDisabled` naming what the user must turn on."""
    missing: List[str] = []
    if gate.level() is Level.OFF:
        missing.append(f"computer use is off; {_ENABLE_HINT}")
    if not mcp_switch_on():
        missing.append(
            f"serving it to other apps is off; set {MCP_SWITCH_ENV}=1 for this server"
        )
    if missing:
        raise ComputerMCPDisabled(
            "GAIA's computer-use MCP server did not start: "
            + "; and ".join(missing)
            + ". Both must be on. "
            + _TRUST_NOTE
        )


def _canonical_call(name: str, arguments: Dict[str, Any]) -> bytes:
    return json.dumps(
        {"tool": name, "args": arguments},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


class PendingConfirmations:
    """Confirmations this server asked for and has not yet seen answered.

    Each is a random nonce bound to one exact call by an HMAC under a secret
    that never leaves this process. An answer counts only for a nonce issued
    here, for the same call, before it expires; it is spent on first use.
    """

    def __init__(
        self,
        limit: int = PENDING_LIMIT,
        ttl: float = PENDING_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._secret = secrets.token_bytes(32)
        self._limit, self._ttl, self._clock = limit, ttl, clock
        self._pending: "OrderedDict[str, Tuple[bytes, float]]" = OrderedDict()
        self._lock = threading.Lock()

    def _mac(self, nonce: str, name: str, arguments: Dict[str, Any]) -> bytes:
        message = nonce.encode("ascii") + b"\0" + _canonical_call(name, arguments)
        return hmac.new(self._secret, message, hashlib.sha256).digest()

    def _drop_expired(self, now: float) -> None:
        for nonce in [n for n, (_, until) in self._pending.items() if until <= now]:
            del self._pending[nonce]

    def issue(self, name: str, arguments: Dict[str, Any]) -> str:
        """A fresh nonce for *name* with *arguments*."""
        nonce = secrets.token_urlsafe(24)
        with self._lock:
            now = self._clock()
            self._drop_expired(now)
            while len(self._pending) >= self._limit:
                self._pending.popitem(last=False)
            self._pending[nonce] = (self._mac(nonce, name, arguments), now + self._ttl)
        return nonce

    def spend(self, nonce: Any, name: str, arguments: Dict[str, Any]) -> str:
        """Spend *nonce* for this call: ``"ok"``, ``"unknown"`` or ``"other_call"``.

        ``"unknown"`` covers a nonce never issued here, already spent, expired
        or pushed out by newer ones.
        """
        if not isinstance(nonce, str):
            return "unknown"
        with self._lock:
            self._drop_expired(self._clock())
            entry = self._pending.pop(nonce, None)
        if entry is None:
            return "unknown"
        if not hmac.compare_digest(entry[0], self._mac(nonce, name, arguments)):
            return "other_call"
        return "ok"

    def __len__(self) -> int:
        with self._lock:
            return len(self._pending)


def _can_elicit_form(caps: Optional[ClientCapabilities]) -> bool:
    # An empty ``elicitation`` capability means form mode, per the spec.
    elicitation = caps.elicitation if caps is not None else None
    if elicitation is None:
        return False
    return elicitation.form is not None or elicitation.url is None


def _refusal(name: str, reason: str) -> ToolError:
    return ToolError(
        f"{name} was not run: it needs a person's approval, and {reason}. "
        "Approve it in GAIA itself, or use an MCP client that asks its user to "
        f"confirm (MCP elicitation). {_TRUST_NOTE}"
    )


def _not_approved(name: str) -> ToolError:
    # A negative answer is final. Only a missing client capability calls for
    # advice about how to get a prompt in another client.
    return ToolError(
        f"{name} was not run: the user did not approve this change. "
        "Do not retry it or try another way. Tell the user it was not done."
    )


def _short(value: Any, limit: int) -> str:
    text = repr(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _describe_step(verb: str, args: Dict[str, Any]) -> str:
    verb = str(verb).removeprefix("pc_")
    address = args.get("address", "")
    if verb == "set":
        return f"set {args.get('property', '?')} of {address} to {args.get('value')!r}"
    if verb == "act":
        extra = f" with {args['value']!r}" if args.get("value") else ""
        return f"{args.get('action', '?')} {address}{extra}"
    if verb == "restore":
        handle = args.get("handle") or "last"
        return (
            "undo the most recent change"
            if handle == "last"
            else f"put back what was saved as {handle}"
        )
    return f"{verb} " + ", ".join(
        f"{k}={v!r}" for k, v in sorted(args.items()) if k != "do"
    )


def describe_call(name: str, arguments: Dict[str, Any]) -> str:
    """Exactly what a call will do, in words a person can judge."""
    if name == "pc_batch":
        steps = arguments.get("steps")
        if isinstance(steps, list):
            shown = [
                _describe_step(s.get("do", "?"), s) if isinstance(s, dict) else "?"
                for s in steps
            ]
            lines = (f"{n}. {step}" for n, step in enumerate(shown, 1))
            return f"run {len(steps)} steps in order\n" + "\n".join(lines)
    return _describe_step(name, arguments)


def tool_annotations(name: str) -> ToolAnnotations:
    """MCP hints for a served tool, from :mod:`gaia.computer.names`."""
    if name == REQUEST_APP_TOOL:
        return ToolAnnotations(read_only_hint=False, destructive_hint=False)
    read_only = name in READ_ONLY_TOOLS
    return ToolAnnotations(read_only_hint=read_only, destructive_hint=not read_only)


class ComputerMCPServer(MCPServer):
    """Serves the computer-use tools and confirms risky calls with the client's user."""

    def __init__(
        self, computer: Computer, pending: Optional[PendingConfirmations] = None
    ) -> None:
        super().__init__(name=SERVER_NAME)
        self.computer = computer
        self.pending = pending if pending is not None else PendingConfirmations()
        tools = build_tools(computer)
        self.engine_tools = tuple(fn.__name__ for fn in tools)
        for fn in tools:
            self.tool(annotations=tool_annotations(fn.__name__))(fn)
        self.tool(annotations=tool_annotations(REQUEST_APP_TOOL))(
            self._app_access_tool()
        )

    async def call_tool(
        self,
        name: str,
        arguments: Dict[str, Any],
        context: Optional[Context] = None,
    ) -> Union[CallToolResult, InputRequiredResult]:
        if name == "pc_batch":
            # MCP validates the typed tool after elicitation. Bind the question,
            # approval and execution to the same values, including 10 vs 10.0.
            steps = arguments.get("steps")
            if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
                raise ToolError(f"pc_batch needs 1 to {MAX_STEPS} steps.")
            try:
                arguments = {**arguments, "steps": _BATCH_STEPS.validate_python(steps)}
            except ValidationError as exc:
                first = exc.errors(include_input=False)[0]
                number = first["loc"][0] + 1
                raise ToolError(f"Invalid step {number}. {first['msg']}") from exc
        if name in self.engine_tools:
            question = await anyio.to_thread.run_sync(
                self._question_if_needed, name, dict(arguments)
            )
            if question is not None:
                pending = await self.confirm(name, arguments, context, question)
                if pending is not None:
                    return pending
                await anyio.to_thread.run_sync(
                    self.computer.approve_call, name, dict(arguments)
                )
        return await super().call_tool(name, arguments, context)

    def _question_if_needed(
        self, name: str, arguments: Dict[str, Any]
    ) -> Optional[str]:
        if not self.computer.needs_person(name, arguments):
            return None
        why = _RISK_WHY.get(
            self.computer.classify(name, arguments), _RISK_WHY[Risk.CONSEQUENTIAL]
        )
        # Keep each action and its full value together. A preview could hide
        # the part of a value that determines what a person is approving.
        return (
            f"An app connected to GAIA wants to {describe_call(name, arguments)} "
            f"on this PC (tool {name}).\n{why}\nGAIA always asks a person before "
            "a change like this.\nAllow it once?"
        )

    def _app_access_tool(self) -> Callable[..., Any]:
        server = self

        async def request_app_access(
            app: str, reason: str, ctx: Context
        ) -> Union[Dict[str, Any], InputRequiredResult]:
            """Ask the user to let you read and operate one app's windows on this PC.

            Call this when a pc_ tool says an app is not granted. The user is
            always asked; the grant lasts until this server stops. Some apps
            are never granted (password managers, banking, GAIA itself), and
            browsers are view-only.

            Args:
                app: The app named in the error, e.g. 'notepad'
                reason: What you want to do in it, in plain words
            """
            arguments = {"app": app, "reason": reason}
            key = app_key(app)
            tier = tier_of(app)
            if not key or tier == TIER_NEVER:
                raise ToolError(
                    f"GAIA never controls the app {app!r}: it is a kind of app "
                    "(passwords, money, security prompts, GAIA itself) no grant covers."
                )
            gate = server.computer.gate
            if not gate.level().allows(Level.APPS):
                raise ToolError(
                    "Controlling an app's windows needs computer use at the 'apps' "
                    f"level, and it is at {gate.level().value!r}. GAIA does not raise "
                    f"the level over MCP; a person sets it {_IN_THE_APP}. With no "
                    "GAIA app, they run `gaia computer-use enable --level apps` "
                    "in a terminal."
                )
            current = gate.tier(key)
            if current is not None:
                return {"status": "granted", "app": key, "tier": current}
            question = (
                f"An app connected to GAIA asks to control {key} on this PC.\n"
                f"It says: {_short(str(reason), _REASON_CHARS)}.\n"
                f"If you allow it, it can {_TIER_ALLOWS[tier]} until this GAIA "
                "computer-use server stops.\nAllow it?"
            )
            pending = await server.confirm(REQUEST_APP_TOOL, arguments, ctx, question)
            if pending is not None:
                return pending
            granted = gate.grant_app(key, PersonApproval("mcp elicitation"))
            logger.info("App %s granted (%s) over MCP: %s", key, granted, reason)
            return {
                "status": "granted",
                "app": key,
                "tier": granted,
                "message": f"The user let you {_TIER_ALLOWS[granted]}.",
            }

        return request_app_access

    async def confirm(
        self,
        name: str,
        arguments: Dict[str, Any],
        context: Optional[Context],
        question: str,
    ) -> Optional[InputRequiredResult]:
        """Return ``None`` once the client's user approved; raise when not.

        Returns an ``InputRequiredResult`` while a 2026-07-28 connection's
        answer is still to come, so the client asks its user and retries.
        """
        if len(question.encode("utf-8")) > _MAX_QUESTION_BYTES:
            raise ToolError(
                f"{name} was not run. The full approval question exceeds "
                f"{_MAX_QUESTION_BYTES:,} UTF-8 bytes. Shorten the request or "
                "use fewer steps. No changes were made."
            )
        unconnected = "this call did not come from a connected client"
        if context is None:
            raise _refusal(name, unconnected)
        try:
            caps = context.client_capabilities
        except ValueError as e:
            raise _refusal(name, unconnected) from e
        if not _can_elicit_form(caps):
            raise _refusal(name, "this MCP client cannot ask its user to confirm")
        if context.protocol_version in MODERN_PROTOCOL_VERSIONS:
            return self.confirm_by_round_trip(name, arguments, context, question)
        try:
            answer = await context.elicit(question, Approval)
        except (NoBackChannelError, MCPError, ValueError) as e:
            raise _refusal(name, f"asking the user failed: {e}") from e
        if answer.action != "accept" or not answer.data.approve:
            raise _not_approved(name)
        logger.info("Computer-use MCP call %s approved by the client's user", name)
        return None

    def _ask(
        self, name: str, arguments: Dict[str, Any], question: str
    ) -> InputRequiredResult:
        return InputRequiredResult(
            input_requests={
                _CONFIRM_KEY: ElicitRequest(
                    params=ElicitRequestFormParams(
                        message=question,
                        requested_schema=render_elicitation_schema(Approval),
                    )
                )
            },
            request_state=self.pending.issue(name, arguments),
        )

    def confirm_by_round_trip(
        self,
        name: str,
        arguments: Dict[str, Any],
        context: Any,
        question: str,
    ) -> Optional[InputRequiredResult]:
        """The 2026-07-28 form: ask in the result, accept only our own nonce back."""
        responses = context.input_responses or {}
        if context.request_state is None or _CONFIRM_KEY not in responses:
            return self._ask(name, arguments, question)
        verdict = self.pending.spend(context.request_state, name, arguments)
        if verdict == "unknown":
            logger.warning(
                "Computer-use MCP answer for %s matched no question this server "
                "asked (forged, replayed or expired); asking again",
                name,
            )
            return self._ask(name, arguments, question)
        if verdict != "ok":
            raise _refusal(name, "the answer was for a different call")
        answer = responses[_CONFIRM_KEY]
        if not isinstance(answer, ElicitResult) or answer.action != "accept":
            raise _not_approved(name)
        try:
            approved = Approval.model_validate(answer.content or {}).approve
        except ValidationError as e:
            raise _refusal(name, "the confirmation form came back malformed") from e
        if not approved:
            raise _not_approved(name)
        logger.info("Computer-use MCP call %s approved by the client's user", name)
        return None


def build_computer(store: Optional[CapabilityStore] = None) -> Computer:
    """The engine for this machine, gated by the saved level.

    Raises :class:`ComputerMCPDisabled` when computer use or this server is
    off, or when this PC has nothing computer use can drive.
    """
    from gaia.computer import build
    from gaia.connectors.app_routes import connector_hint

    gate = Gate(store if store is not None else saved_store(), _HOW_TO_RAISE)
    require_enabled(gate)
    # The same engine any host gets: the user's action log, connector hints.
    computer = build(gate, hint_fn=connector_hint)
    if not computer.kinds():
        computer.close()
        raise ComputerMCPDisabled(
            "GAIA's computer-use MCP server did not start: computer use is not "
            "available on this system (it is supported on Windows)."
        )
    return computer


def create_computer_mcp(computer: Computer) -> ComputerMCPServer:
    """Create the MCP server for *computer*."""
    return ComputerMCPServer(computer)


def refuse_first_request(reason: str, stdin: Any, stdout: Any) -> None:
    """Answer the client's first request with *reason* as a JSON-RPC error.

    A server that only exits looks to its client like a crash. This way the
    client can show why it did not start. Nothing is served.
    """
    if stdin.isatty():
        return
    try:
        request = json.loads(stdin.readline())
    except (OSError, ValueError):
        return
    if not isinstance(request, dict) or "id" not in request:
        return
    error = {"code": -32000, "message": reason}
    reply = {"jsonrpc": "2.0", "id": request["id"], "error": error}
    stdout.write(json.dumps(reply) + "\n")
    stdout.flush()


def main(argv: Optional[List[str]] = None) -> None:
    """Run the computer-use MCP server over stdio."""
    import argparse
    import sys

    from gaia.mcp.servers.tui_mcp import route_logging_to_stderr

    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    route_logging_to_stderr()
    try:
        computer = build_computer()
    except ComputerMCPDisabled as e:
        refuse_first_request(str(e), sys.stdin, sys.stdout)
        raise SystemExit(str(e)) from e
    try:
        logger.info("Serving computer use over stdio. %s", _TRUST_NOTE)
        create_computer_mcp(computer).run(transport="stdio")
    finally:
        computer.close()


if __name__ == "__main__":
    main()
