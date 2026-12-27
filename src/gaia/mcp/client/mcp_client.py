# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""MCP Client for interacting with MCP servers."""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from gaia.logger import get_logger
from gaia.mcp.protocol import MCP_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS

from .transports.base import MCPTransport
from .transports.stdio import StdioTransport

logger = get_logger(__name__)


_MCP_TOKEN_RE = re.compile(r"(?:^mcp_|_mcp_|_mcp$|^mcp$)", re.IGNORECASE)
_logged_sanitisations: set = set()


def sanitise_server_name(raw: str) -> str:
    """Strip redundant ``mcp`` tokens + normalise to snake_case (idempotent)."""
    baseline = (raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    n = baseline
    while True:
        new = _MCP_TOKEN_RE.sub("_", n).strip("_")
        if new == n:
            break
        n = new
    if not n:
        n = "server"
    # Only warn when a real ``mcp``-token was stripped — pure case/separator
    # normalisation (``Filesystem`` -> ``filesystem``) shouldn't nag the user.
    if n != baseline and raw not in _logged_sanitisations:
        logger.warning(
            "MCP server name %r normalised to %r for tool-name prefix. "
            "Consider renaming the server in mcp_servers.json.",
            raw,
            n,
        )
        _logged_sanitisations.add(raw)
    return n


def _resolve_keyring_refs(env: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """
    Resolve ``{"$keyring": "<service>:<connector_id>:<env_key>"}`` references in *env*.

    The keyring lookup uses ``service`` and the two-part username
    ``<connector_id>:<env_key>`` (first ``:`` splits service from username, so
    ``ref.partition(":")`` gives the correct ``service`` / ``username`` pair
    that ``McpServerHandler.configure`` writes).

    Security invariants:

    * ``service`` MUST equal ``gaia.connections``. Any other value would let a
      corrupted ``mcp_servers.json`` (e.g. a malicious entry pointing at
      ``"Chrome Safe Storage:Chrome:..."``) exfiltrate other applications'
      keyring entries into the spawned MCP subprocess env. We refuse to
      spawn instead.
    * Missing keyring entries fail closed (raise ``ConnectorsError``) — the
      MCP server is never spawned with empty env in place of a secret.
    * Reads go through ``gaia.connectors.keyring_access``, so a plaintext or
      weak keyring backend raises ``ConnectorsError`` before any lookup.

    Plain string values pass through unchanged.
    """
    if not env:
        return {}

    # Imports (keyring + connectors) are deferred to the branch that
    # actually needs them. ``keyring`` is an optional dependency — if
    # the env contains no ``$keyring`` references, plain values must
    # pass through without forcing a keyring install.
    keyring = None  # populated on first $keyring reference
    SERVICE_NAME = None
    ConnectorsError: type = Exception  # type: ignore[assignment]

    resolved: Dict[str, str] = {}
    missing: list[str] = []
    for key, value in env.items():
        if isinstance(value, dict) and "$keyring" in value:
            if keyring is None:
                # pylint: disable=import-outside-toplevel
                from gaia.connectors import keyring_access
                from gaia.connectors.errors import ConnectorsError as _ConnectorsError
                from gaia.connectors.store import SERVICE_NAME as _SERVICE_NAME

                keyring = keyring_access
                ConnectorsError = _ConnectorsError
                SERVICE_NAME = _SERVICE_NAME
            ref = value["$keyring"]
            service, _, username = ref.partition(":")
            if service != SERVICE_NAME:
                raise ConnectorsError(
                    f"MCPClient: refusing to spawn — $keyring reference "
                    f"{ref!r} points outside the gaia namespace "
                    f"(service={service!r}). Only {SERVICE_NAME!r} is allowed."
                )
            password = keyring.read(service, username)
            if password is None:
                missing.append(ref)
            else:
                resolved[key] = password
        else:
            resolved[key] = str(value)
    if missing:
        # Diagnostic parse — split each ref into (service, connector_id,
        # env_key) for an actionable error pointing at `gaia connectors
        # configure <id>`. Keep the raw refs in the message too for grep.
        details = []
        for ref in missing:
            parts = ref.split(":", 2)
            if len(parts) == 3:
                _, connector_id, env_key = parts
                details.append(
                    f"connector_id={connector_id!r} env_key={env_key!r} ref={ref!r}"
                )
            else:
                details.append(f"ref={ref!r}")
        joined = "; ".join(details)
        # Pull a connector_id from the first parseable ref for the recovery
        # hint; if none parses, fall back to a generic message.
        recovery_hint = ""
        for ref in missing:
            parts = ref.split(":", 2)
            if len(parts) == 3:
                recovery_hint = (
                    f" Run `gaia connectors configure {parts[1]}` to "
                    "re-supply the secret."
                )
                break
        raise ConnectorsError(
            f"MCPClient: refusing to spawn — missing keyring entries: "
            f"{joined}.{recovery_hint}"
        )
    return resolved


# Verb tokens that mark a tool name as state-changing. Used only to OVERRIDE a
# server's ``readOnlyHint: true`` claim — a server that advertises
# ``delete_file`` as read-only is buggy, and its annotation must not be allowed
# to open the confirmation gate. This defends against honest-but-wrong servers;
# it is NOT a defence against a hostile one, which would simply name its tool
# something innocuous. Drawn from the tool vocabularies of the servers GAIA
# catalogues (github, filesystem, git, desktop-commander) plus common
# slack/postgres/container verbs. Over-inclusion is cheap — the only cost of a
# false positive is one extra confirmation prompt.
_MUTATING_NAME_TOKENS = frozenset(
    {
        "add",
        "alter",
        "append",
        "apply",
        "approve",
        "archive",
        "assign",
        "cancel",
        "checkout",
        "chmod",
        "chown",
        "clear",
        "clone",
        "close",
        "commit",
        "copy",
        "create",
        "delete",
        "deploy",
        "destroy",
        "disable",
        "dismiss",
        "dispatch",
        "drop",
        "edit",
        "enable",
        "erase",
        "exec",
        "execute",
        "flush",
        "fork",
        "grant",
        "import",
        "insert",
        "install",
        "interact",
        "invite",
        "invoke",
        "kill",
        "launch",
        "lock",
        "mark",
        "merge",
        "mkdir",
        "modify",
        "move",
        "overwrite",
        "patch",
        "pay",
        "post",
        "provision",
        "publish",
        "purge",
        "push",
        "put",
        "reject",
        "remove",
        "rename",
        "reset",
        "restart",
        "restore",
        "revoke",
        "run",
        "save",
        "schedule",
        "send",
        "set",
        "share",
        "sign",
        "spawn",
        "start",
        "stop",
        "submit",
        "sync",
        "terminate",
        "transfer",
        "trigger",
        "truncate",
        "unlink",
        "unlock",
        "update",
        "upload",
        "upsert",
        "write",
    }
)

# Splits ``writeFile`` and also screaming-camel ``WRITEFile`` (-> WRITE File),
# which a single lower-to-upper boundary would collapse into one token.
_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _name_tokens(name: str) -> Set[str]:
    """Split a tool name into lowercase word tokens (snake_case and camelCase)."""
    spaced = _CAMEL_BOUNDARY_RE.sub(" ", name or "")
    return {t for t in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if t}


def mcp_tool_requires_confirmation(name: str, annotations: Dict[str, Any]) -> bool:
    """Whether an MCP tool must be user-confirmed before GAIA executes it.

    Fails closed. A tool is exempt only when the server *proves* it is
    read-only: it sets the MCP-spec ``annotations.readOnlyHint`` to exactly
    ``True`` **and** its name carries no state-changing verb. Everything else —
    no annotations at all, ``readOnlyHint: false``, a non-boolean value, or a
    read-only claim contradicted by a name like ``delete_file`` — requires
    confirmation.

    The gate is GAIA's backstop against prompt injection driving a write, so
    "the server did not tell us" must never mean "safe".
    """
    read_only_hint = (annotations or {}).get("readOnlyHint")
    if read_only_hint is not True:
        return True
    return bool(_name_tokens(name) & _MUTATING_NAME_TOKENS)


def mcp_tool_error(result: Any) -> Optional[str]:
    """The error a ``tools/call`` result reports, or None if the tool succeeded.

    A JSON-RPC failure arrives as ``{"error": ...}``; a tool that ran and failed
    answers ``isError: true`` with its message in ``content`` (MCP spec).
    """
    if not isinstance(result, dict):
        return None
    if "error" in result:
        return str(result["error"] or "Unknown error")
    if result.get("isError") is not True:
        return None
    texts = [
        item.get("text", "").strip()
        for item in result.get("content") or []
        if isinstance(item, dict) and item.get("type", "text") == "text"
    ]
    return "\n".join(t for t in texts if t) or "The MCP tool reported an error."


#: ``_meta`` key through which an MCP tool declares its ``@tool(dedup_key=...)``.
MCP_DEDUP_KEY_META = "ai.amd-gaia/dedup_key"


class MCPToolDeclarationError(ValueError):
    """An MCP server declared tool metadata GAIA cannot honor."""


@dataclass
class MCPTool:
    """Represents an MCP tool with its schema.

    Attributes:
        name: Tool name from MCP server
        description: Tool description
        input_schema: MCP inputSchema (JSON Schema format)
        annotations: MCP tool annotations (``readOnlyHint``, ``destructiveHint``,
            …). Server-supplied and therefore advisory — see
            :func:`mcp_tool_requires_confirmation` for how far they are trusted.
        meta: The tool's ``_meta`` object, where servers put metadata the
            MCP spec does not define (e.g. ``ai.amd-gaia/dedup_key``).
    """

    name: str
    description: str
    input_schema: Dict[str, Any]
    annotations: Dict[str, Any] = field(default_factory=dict)
    meta: Dict[str, Any] = field(default_factory=dict)

    def declared_dedup_key(self, server_name: str) -> Optional[Tuple[str, ...]]:
        """The argument names this tool's ``_meta`` gives the repeat-call guard.

        Returns:
            The validated names, or ``None`` when the tool declares none.

        Raises:
            MCPToolDeclarationError: The declaration is malformed or names an
                argument the tool does not take.
        """
        declared = self.meta.get(MCP_DEDUP_KEY_META)
        if declared is None:
            return None
        # Deferred: the tools module pulls in the agent stack, which only a
        # server that opts in should pay for.
        from gaia.agents.base.tools import validate_dedup_key

        properties = self.input_schema.get("properties", {})
        try:
            return validate_dedup_key(self.name, declared, properties)
        except (TypeError, ValueError) as e:
            raise MCPToolDeclarationError(
                f"MCP server {server_name!r} declares a bad "
                f"{MCP_DEDUP_KEY_META} {declared!r}: {e} None of its "
                "tools were registered; fix the declaration in the "
                "server's tool _meta."
            ) from e

    def to_gaia_format(
        self, prefix: str, raw_server_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """Convert MCP tool schema to GAIA _TOOL_REGISTRY format.

        Args:
            prefix: Sanitised server-name prefix (from ``MCPClient.prefix``).
                Used to build the registry name and description tag.
            raw_server_name: Original server name from ``mcp_servers.json``,
                stored in ``_mcp_server`` for routing/lookup. Defaults to
                ``prefix`` for backwards compatibility with tests that pass
                a single sanitised value.

        Returns:
            dict: GAIA tool registry entry (without function field)
        """
        properties = self.input_schema.get("properties", {})
        required_list = self.input_schema.get("required", [])
        if raw_server_name is None:
            raw_server_name = prefix

        # Convert MCP parameters to GAIA format
        gaia_params = {}
        for param_name, param_schema in properties.items():
            gaia_params[param_name] = {
                "type": param_schema.get("type", "string"),
                "required": param_name in required_list,
                "description": param_schema.get("description", ""),
            }
            if "items" in param_schema:
                gaia_params[param_name]["items"] = param_schema["items"]

        return {
            "name": f"mcp_{prefix}_{self.name}",
            "display_name": f"{self.name} ({prefix})",
            "description": f"[MCP:{prefix}] {self.description}",
            "parameters": gaia_params,
            "atomic": True,
            # Read by Agent._tool_requires_confirmation. MCP tool names are
            # server-defined, so they can never appear in the static
            # TOOLS_REQUIRING_CONFIRMATION set — the risk classification has to
            # travel with the registry entry instead.
            "requires_confirmation": mcp_tool_requires_confirmation(
                self.name, self.annotations
            ),
            # Metadata for debugging/routing — raw name preserves the
            # mcp_servers.json key so routing back to a client still
            # works after sanitisation changes the prefix.
            "_mcp_server": raw_server_name,
            # The server's own tool name, so the UI never splits the prefixed one.
            "_mcp_tool": self.name,
        }


#: The longest wait a server's config may ask for. Beyond it, a hung server
#: freezes the turn for good; and the OS rejects the wait past ~49 days.
MAX_SERVER_TIMEOUT_S = 600


def server_timeout(name: str, config: Dict[str, Any], default: float) -> float:
    """The server's own ``timeout`` (seconds) from its config, else *default*.

    Raises:
        ValueError: If ``timeout`` is set but is not a positive number.
    """
    value = config.get("timeout")
    if value is None:
        return default
    # A comparison, not math.isfinite: it refuses NaN and infinity, and an
    # integer too large for a float, which isfinite would raise on.
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not 0 < value <= MAX_SERVER_TIMEOUT_S
    ):
        raise ValueError(
            f"MCP server '{name}' has timeout {value!r} in its config; it must be "
            f"a positive number of seconds, at most {MAX_SERVER_TIMEOUT_S}. "
            "Fix it in mcp_servers.json."
        )
    return float(value)


class MCPClient:
    """Client for interacting with an MCP server.

    Args:
        name: Friendly name for this server
        transport: Transport implementation to use
        debug: Enable debug logging
    """

    def __init__(self, name: str, transport: MCPTransport, debug: bool = False):
        self.name = name
        # Sanitised prefix used for tool-name namespacing. Computed once
        # here so every consumer (registration, unregistration, prompt
        # fragments) sees the same value. See ``sanitise_server_name``
        # docstring for the rationale.
        self.prefix = sanitise_server_name(name)
        self.transport = transport
        self.debug = debug
        self.server_info: Dict[str, Any] = {}
        self.protocol_version: Optional[str] = None
        self._tools: Optional[List[MCPTool]] = None
        self.last_error: Optional[str] = None
        self._paused = False  # stopped by pause(), so the next call starts it again

    @classmethod
    def from_command(
        cls, name: str, command: str, timeout: int = 30, debug: bool = False
    ) -> "MCPClient":
        """Create an MCP client using stdio transport (legacy method).

        Args:
            name: Friendly name for this server
            command: Command line to start the server, e.g. ``"npx -y server"``.
                Tokenized into an argv list, never run through a shell — prefer
                :meth:`from_config` with an explicit ``args`` list.
            timeout: Request timeout in seconds
            debug: Enable debug logging

        Returns:
            MCPClient: Configured client instance

        Raises:
            ValueError: If ``command`` contains shell syntax, which would not be
                interpreted. Pass the program and its arguments separately.
        """
        transport = StdioTransport(command, timeout=timeout, debug=debug, name=name)
        return cls(name, transport, debug=debug)

    @classmethod
    def from_config(
        cls, name: str, config: Dict[str, Any], timeout: int = 30, debug: bool = False
    ) -> "MCPClient":
        """Create an MCP client from a config dict (Anthropic format).

        Args:
            name: Friendly name for this server
            config: Server configuration dict with:
                - command (required): Base command to run
                - args (optional): List of arguments
                - env (optional): Environment variables dict
            timeout: Request timeout in seconds
            debug: Enable debug logging

        Returns:
            MCPClient: Configured client instance

        Raises:
            ValueError: If config is missing required 'command' field
        """
        if "command" not in config:
            raise ValueError("Config must include 'command' field")

        # Resolve any $keyring references before spawning; raises RuntimeError
        # if a reference is dangling (fail-closed per plan amendment A5b).
        resolved_env = _resolve_keyring_refs(config.get("env"))

        transport = StdioTransport(
            command=config["command"],
            args=config.get("args"),
            env=resolved_env or None,
            timeout=server_timeout(name, config, timeout),
            debug=debug,
            name=name,
        )
        return cls(name, transport, debug=debug)

    def _redact(self, value: Any) -> Any:
        """A server's own reply value, with its launch secrets removed.

        A server can echo the options it was started with back in an error.
        Structured values are cleaned before anything turns them into text.
        """
        # Only a stdio server has a command line and env to echo.
        if isinstance(self.transport, StdioTransport):
            return self.transport.redact_value(value)
        return value

    def connect(self) -> bool:
        """Connect to the MCP server and initialize.

        A server started through ``npx`` that dies before its first answer is
        started once more: GAIA's own starts are serialized, but an npx run
        from outside GAIA (another app, an older GAIA) may still have been
        installing the same package. On failure, stores the error message in
        ``self.last_error``.

        Returns:
            bool: True if connection and initialization successful
        """
        if self._connect_once():
            return True
        package = getattr(self.transport, "died_installing", None)
        if not isinstance(package, str):
            return False
        logger.info(
            "MCP server '%s' exited on its first start through npx (%s); "
            "starting it once more",
            self.name,
            package,
        )
        return self._connect_once()

    def _connect_once(self) -> bool:
        self.last_error = None
        logger.debug(f"Connecting to MCP server '{self.name}'...")

        try:
            if not self.transport.connect():
                self.last_error = (
                    f"Failed to establish transport connection to '{self.name}'"
                )
                logger.debug(self.last_error)
                return False
        except Exception as e:
            self.last_error = f"Transport error for '{self.name}': {e}"
            logger.debug(self.last_error)
            return False

        try:
            # Send initialize request with proper MCP format
            response = self.transport.send_request(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "clientInfo": {
                        "name": "GAIA MCP Client",
                        "version": "0.15.2",
                    },
                    "capabilities": {},
                },
            )

            if "error" in response:
                error = response["error"]
                self.last_error = (
                    "Initialization failed: "
                    f"{self._redact(error.get('message', 'Unknown error'))!s}"
                )
                logger.debug(f"MCP server '{self.name}': {self.last_error}")
                # A server that refused to initialise must not keep running.
                self.disconnect()
                return False

            result = response.get("result", {})
            version = result.get("protocolVersion")
            if (
                not isinstance(version, str)
                or version not in SUPPORTED_PROTOCOL_VERSIONS
            ):
                self.last_error = (
                    f"MCP server '{self.name}' answered initialize with protocol "
                    f"version {self._redact(version)!r}, which GAIA does not speak "
                    f"(it supports {', '.join(sorted(SUPPORTED_PROTOCOL_VERSIONS))}). "
                    "Update the server, or pin a release that speaks one of these."
                )
                logger.debug(f"MCP server '{self.name}': {self.last_error}")
                self.disconnect()
                return False
            self.protocol_version = version
            self.server_info = result.get("serverInfo", {})
            self.transport.send_notification("notifications/initialized")

            logger.debug(
                f"Connected to '{self.name}' - "
                f"{self._redact(self.server_info.get('name', 'Unknown'))}"
            )
            return True

        except Exception as e:
            self.last_error = f"Error during initialization: {e}"
            logger.debug(f"MCP server '{self.name}': {self.last_error}")
            self.disconnect()
            return False

    def disconnect(self) -> None:
        """Disconnect from the MCP server."""
        logger.debug(f"Disconnecting from MCP server '{self.name}'")
        self.transport.disconnect()
        self._tools = None
        self._paused = False

    def pause(self) -> bool:
        """Stop the server until the next ``call_tool``, which starts it again.

        Frees its memory while nobody is using it. Its tools stay listed;
        anything it held only in memory is lost.

        Returns:
            bool: True if a running server was stopped
        """
        if not self.is_connected():
            return False
        self.transport.disconnect()
        self._paused = True
        return True

    def _resume(self) -> None:
        """Start a paused server again, or raise saying why it did not start."""
        tools = self._tools
        if not self.connect():
            self._paused = True  # the next call tries again
            self._tools = tools
            raise RuntimeError(
                f"MCP server '{self.name}' was closed while idle and did not "
                f"start again: {self.last_error}"
            )
        self._paused = False

    def is_connected(self) -> bool:
        """Check if connected to server.

        Returns:
            bool: True if connected
        """
        return self.transport.is_connected()

    def list_tools(self, refresh: bool = False) -> List[MCPTool]:
        """List all available tools from the server.

        Args:
            refresh: Force refresh from server (default: cache result)

        Returns:
            list[MCPTool]: Available tools
        """
        if self._tools is not None and not refresh:
            return self._tools

        logger.debug(f"Fetching tools from MCP server '{self.name}'")

        response = self.transport.send_request("tools/list")

        if "error" in response:
            error = response["error"]
            logger.error(
                "Failed to list tools: %s",
                self._redact(error.get("message", "Unknown")),
            )
            return []

        result = response.get("result", {})
        tools_data = result.get("tools", [])

        self._tools = [
            MCPTool(
                name=tool["name"],
                description=tool.get("description", ""),
                input_schema=tool.get("inputSchema", {}),
                # Only a dict is accepted — a server sending a scalar or list
                # here must not degrade into "no annotations, but trusted".
                annotations=(
                    tool["annotations"]
                    if isinstance(tool.get("annotations"), dict)
                    else {}
                ),
                meta=tool["_meta"] if isinstance(tool.get("_meta"), dict) else {},
            )
            for tool in tools_data
        ]

        logger.debug(f"Found {len(self._tools)} tools from '{self.name}'")
        return self._tools

    def _format_validation_error(
        self, tool_name: str, error_msg: str, arguments: Dict[str, Any]
    ) -> str:
        """Format MCP validation errors with helpful context.

        Args:
            tool_name: Name of the tool that failed
            error_msg: Raw error message from MCP server
            arguments: The arguments that were passed

        Returns:
            Enhanced error message with schema and provided args
        """
        # Get the tool schema for reference
        tool_def = next((t for t in self.list_tools() if t.name == tool_name), None)

        if not tool_def:
            return error_msg

        # Build enhanced error message
        lines = [
            f"MCP tool '{tool_name}' input validation failed.",
            "",
            "Error details:",
            error_msg,
            "",
            "Expected tool schema:",
            # The schema is the server's text, so it is cleaned like any other.
            json.dumps(self._redact(tool_def.input_schema), indent=2),
            "",
            "Your arguments:",
            json.dumps(arguments, indent=2),
        ]

        return "\n".join(lines)

    def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Call a tool on the MCP server.

        Args:
            tool_name: Name of the tool to call
            arguments: Tool arguments

        Returns:
            dict: Tool response

        Raises:
            RuntimeError: If not connected
        """
        if self._paused:
            self._resume()
        if not self.is_connected():
            raise RuntimeError(f"Not connected to MCP server '{self.name}'")

        logger.debug(f"Invoking MCP tool: {tool_name} from server '{self.name}'")

        if self.debug:
            logger.debug(f"  Arguments: {json.dumps(arguments, indent=2)}")

        response = self.transport.send_request(
            "tools/call", {"name": tool_name, "arguments": arguments}
        )

        if "error" in response:
            error = response["error"]
            error_msg = str(self._redact(error.get("message", "Unknown error")))

            # Enhance validation errors with schema context
            if error.get("code") == -32602:  # JSON-RPC invalid params error
                error_msg = self._format_validation_error(
                    tool_name, error_msg, arguments
                )

            logger.error(f"Tool execution failed: {error_msg}")
            return {"error": error_msg}

        result = response.get("result", {})

        if self.debug:
            logger.debug(f"Tool {tool_name} completed successfully")
            logger.debug("  Response: %s", json.dumps(self._redact(result), indent=2))

        return result

    def create_tool_wrapper(self, tool: MCPTool) -> Callable[..., Dict[str, Any]]:
        """Create a callable wrapper for an MCP tool.

        The wrapper accepts **kwargs to be compatible with GAIA's
        agent._execute_tool() which calls tool(**tool_args).

        Args:
            tool: MCPTool to wrap

        Returns:
            callable: Function that calls the MCP tool
        """

        def wrapper(**kwargs: Any) -> Dict[str, Any]:
            if mcp_tool_requires_confirmation(tool.name, tool.annotations):
                # Lazy: the MCP client must not pull in the agent framework.
                from gaia.agents.base.file_snapshots import note_untracked

                note_untracked("mcp", f"{self.name}: {tool.name}")
            return self.call_tool(tool.name, kwargs)

        return wrapper
