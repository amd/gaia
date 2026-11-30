# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Mixin for adding MCP client support to agents."""

from pathlib import Path
from typing import Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from gaia.agents.base.tool_loader import is_mcp_tool
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.logger import get_logger
from gaia.mcp.client.config import MCPConfig
from gaia.mcp.client.mcp_client import (  # noqa: F401  # pylint: disable=unused-import
    MCP_DEDUP_KEY_META,
    MCPClient,
    MCPToolDeclarationError,
    mcp_tool_error,
)
from gaia.mcp.client.mcp_client_manager import MCPClientManager

logger = get_logger(__name__)

#: Longest server error the load summary shows; the full text is logged.
_SUMMARY_ERROR_CHARS = 300


def _summary_error(error: str) -> str:
    """First line of ``error``, cut to fit one summary line."""
    lines = error.strip().splitlines()
    first = lines[0] if lines else "failed to connect"
    if len(first) > _SUMMARY_ERROR_CHARS:
        return first[: _SUMMARY_ERROR_CHARS - 1] + "…"
    return first


#: Most MCP tool names the menu shows; past that a server shows as a count.
MCP_MENU_MAX_TOOLS = 40
#: A longer tool name is counted, not shown (``search_tools`` still finds it); a
#: longer server name is cut.
MCP_MENU_NAME_CHARS = 80
MCP_MENU_HEADER = "==== MORE CONNECTOR TOOLS ===="


def _menu_entry(name: str, entry: Mapping) -> Tuple[str, str]:
    """``(server, tool)`` as the registry name spells them: ``mcp_<server>_<tool>``."""
    tool = str(entry.get("_mcp_tool") or "")
    if tool and name.startswith("mcp_") and name.endswith(f"_{tool}"):
        return name[len("mcp_") : -len(tool) - 1], tool
    return str(entry["_mcp_server"]), name


def format_unlisted_mcp_tools(
    registry: Mapping[str, Mapping],
    listed: Sequence[str],
    *,
    permitted: Callable[[str], bool] = lambda _name: True,
    limit: int = MCP_MENU_MAX_TOOLS,
) -> str:
    """Name the MCP tools left off a filtered tool list, or ``""`` when none are.

    A native tool-calling model cannot call a tool missing from ``tools=``, so
    this menu is how it learns a connector tool exists: it points the model at
    ``search_tools``, which puts the tool on the list and returns its docs. One
    line per server with bare tool names keeps it a few tokens per tool. It
    changes only when the list does, so the agent renders it at the end of the
    system prompt.

    Args:
        registry: The agent's tool registry, in registry order.
        listed: The tool names on this turn's list.
        permitted: Whether the agent may offer a tool; a withheld one is left out.
        limit: Most tool names shown. Past it, a server's other tools are
            counted on its line, and the cut is logged.
    """
    on_list = set(listed)
    servers: Dict[str, List[str]] = {}
    for name, entry in registry.items():
        if is_mcp_tool(entry) and name not in on_list and permitted(name):
            server, tool = _menu_entry(name, entry)
            servers.setdefault(server, []).append(tool)
    if not servers:
        return ""
    lines = [
        MCP_MENU_HEADER,
        "Connected MCP servers have these tools too, not yet in your list. If "
        "one fits, call search_tools with what you want to do before you answer "
        "without a tool. Full names are mcp_<server>_<tool>.",
    ]
    budget, total, hidden = limit, 0, 0
    # By name: servers connect in parallel, so registry order varies by run,
    # and a new chat must send the system prompt the last one did.
    for server, tools in sorted(servers.items()):
        total += len(tools)
        label = server[:MCP_MENU_NAME_CHARS]
        fits = sorted(t for t in tools if len(t) <= MCP_MENU_NAME_CHARS)
        shown = fits[: max(budget, 0)]
        budget -= len(shown)
        rest = len(tools) - len(shown)
        hidden += rest
        if not shown:
            lines.append(f"- {label}: {len(tools)} tools")
        elif rest:
            lines.append(f"- {label}: {', '.join(shown)}, and {rest} more")
        else:
            lines.append(f"- {label}: {', '.join(shown)}")
    if hidden:
        logger.info(
            "MCP tool menu names %d of %d unlisted MCP tools (cap %d, names over "
            "%d chars counted)",
            total - hidden,
            total,
            limit,
            MCP_MENU_NAME_CHARS,
        )
    return "\n".join(lines)


def _web_search_connector_ids() -> set:
    """Catalog connector ids whose MCP tools make web search calls."""
    import gaia.connectors.catalog  # noqa: F401  # pylint: disable=unused-import
    from gaia.connectors.registry import REGISTRY
    from gaia.connectors.spec import WEB_SEARCH

    return {spec.id for spec in REGISTRY if WEB_SEARCH in spec.provides}


def _mcp_web_search_refusal(server_name: str, tool_name: str) -> Optional[Dict]:
    """A Local only refusal for a registered web-search MCP tool, if any."""
    from gaia.agents.base.verification import NOT_EXECUTED
    from gaia.llm.local_only import cloud_blocked, web_call_refusal

    if not cloud_blocked() or server_name not in _web_search_connector_ids():
        return None
    return {
        **NOT_EXECUTED,
        "status": "error",
        "error": web_call_refusal(f"MCP tool {tool_name}"),
        "retryable": False,
    }


class MCPClientMixin:
    """Mixin to add MCP client capabilities to agents.

    This mixin allows any agent to connect to MCP servers and use their tools.
    MCP tools are automatically registered in the agent's _TOOL_REGISTRY.

    Usage (MCP-enabled agent):
        ``Agent.__init__`` does not chain ``super().__init__()``, so this
        mixin's ``__init__`` is unreachable through the MRO. Set
        ``self._mcp_manager`` before calling ``super().__init__(...)`` —
        ``Agent.__init__`` runs ``_register_tools()`` which loads MCP tools.
        See ``ChatAgent.__init__`` (the gaia-agent-gaia wheel,
        ``gaiapy/chat_agent.py``) for the canonical pattern.

            class MyAgent(Agent, MCPClientMixin):
                def __init__(self, ...):
                    self._mcp_manager = MCPClientManager(config=MCPConfig())
                    super().__init__(...)

    Usage (MCP-disabled agent):
        Inherit ``MCPClientMixin`` but rely on the class-level default below;
        ``get_mcp_status_report()`` will return ``[]`` and other accessors
        that hit ``_mcp_manager`` are not invoked.
    """

    # Class-level default so ``self._mcp_manager`` always resolves to ``None``
    # when ``MCPClientMixin.__init__`` is bypassed by a broken cooperative-MI
    # chain (``Agent.__init__`` does not call ``super().__init__()``).
    # Instance-level assignment in ``__init__`` below — or in subclasses that
    # follow the MCP-enabled pattern above — overrides this default.
    _mcp_manager: Optional[MCPClientManager] = None

    def __init__(
        self,
        auto_load_config: bool = True,
        debug: bool = False,
        config_file: Optional[str] = None,
    ):
        """Initialize the MCP client mixin.

        Args:
            auto_load_config: When True, automatically load servers from the
                stacked config files (``<gaia_home>/mcp_servers.json`` + local
                ``mcp_servers.json``).  Ignored when ``config_file`` is
                provided — loading always occurs in that case.
            debug: Enable debug logging for MCP client connections.
            config_file: Path to an explicit config file.  When set, only that
                file is loaded (no global/local stacking) and loading is always
                triggered regardless of ``auto_load_config``.
        """
        super().__init__()
        config = MCPConfig(config_file=config_file)
        self._mcp_manager = MCPClientManager(
            config=config, debug=getattr(self, "debug", debug)
        )

        if config_file is not None or auto_load_config:
            self.load_mcp_servers_from_config()

    def get_mcp_client_system_prompt(self) -> str:
        """System-prompt fragment teaching MCP tool-name discipline.

        Auto-discovered by ``Agent._compose_system_prompt`` via the
        ``get_*_system_prompt`` mixin pattern. Returns empty string when
        the mixin isn't carrying ≥2 MCP tools — keeps prompt mass off
        non-MCP agents and single-MCP-tool setups that don't exhibit
        the bare-prefix truncation failure mode.

        Uses a concrete few-shot example pulled from the registry
        instead of an abstract "VERBATIM" rule — small local models
        empirically follow examples more reliably than imperatives.
        """
        manager = getattr(self, "_mcp_manager", None)
        if manager is None or not manager.list_servers():
            return ""
        mcp_tools = sorted(n for n in _TOOL_REGISTRY if n.startswith("mcp_"))
        if len(mcp_tools) < 2:
            return ""
        example = mcp_tools[0]
        fragment = (
            "==== MCP TOOL NAMES ====\n"
            "Use the complete tool name when calling MCP tools. The shape is\n"
            f"  mcp_<server>_<tool>   — for example: {example}\n"
            "A name with only two segments is incomplete and will fail."
        )
        # Suppress the plain-text escape for action-only agents
        # (single_tool_per_turn=True) — for them a plain-text refusal is
        # always wrong on a verbatim-eval scenario.
        if not getattr(self, "single_tool_per_turn", False):
            fragment += (
                "\nIf no listed tool fits the request, answer in plain "
                "text without calling a tool."
            )
        return fragment

    def _console_print(self, method_name: str, message: str) -> None:
        """Print via self.console if available, else fall back to logger."""
        console = getattr(self, "console", None)
        if console is not None and hasattr(console, method_name):
            getattr(console, method_name)(message)
        else:
            log_method = {
                "print_info": logger.info,
                "print_warning": logger.warning,
                "print_error": logger.error,
            }.get(method_name, logger.info)
            log_method(message)

    def connect_mcp_server(self, name: str, config: Dict) -> bool:
        """Connect to an MCP server and register its tools.

        Args:
            name: Friendly name for the server
            config: Server configuration dict with:
                - command (required): Base command to run
                - args (optional): List of arguments
                - env (optional): Environment variables dict

        Returns:
            bool: True if connection and tool registration successful

        Raises:
            ValueError: If config is not a dict or missing 'command' field
        """
        # Validate config format
        if not isinstance(config, dict):
            raise ValueError(
                "connect_mcp_server requires a config dict, not a command string. "
                "Use format: {'command': 'npx', 'args': ['-y', 'server']}"
            )

        # Check transport type - only stdio is supported
        transport_type = config.get("type", "stdio")
        if transport_type != "stdio":
            raise ValueError(
                f"GAIA MCP client only supports stdio transport at this time. "
                f"Server uses '{transport_type}' transport which is not supported."
            )

        if "command" not in config:
            raise ValueError("Config must include 'command' field")

        logger.debug(f"Connecting to MCP server '{name}'...")

        logger.debug(f"Config: {config}")

        try:
            client = self._mcp_manager.add_server(name, config)

            if client.is_connected():
                if not self._register_mcp_server(name, client):
                    return False

                # Update system prompt with new tools
                if hasattr(self, "rebuild_system_prompt"):
                    self.rebuild_system_prompt()

                self._console_print(
                    "print_info",
                    f"Connected to MCP server '{name}' - {client.server_info.get('name', 'Unknown')}",
                )
                return True
            else:
                self._console_print(
                    "print_warning", f"Failed to connect to MCP server '{name}'"
                )
                return False

        except Exception as e:
            self._console_print(
                "print_error", f"Error connecting to MCP server '{name}': {e}"
            )
            return False

    def _print_mcp_load_summary(self) -> None:
        """Print a post-connection summary: config source + per-server ✓/✗ status."""
        report = self._mcp_manager.config.load_report
        if not report:
            return

        home = Path.home()

        def fmt_path(p) -> str:
            try:
                return "~/" + str(Path(p).relative_to(home))
            except ValueError:
                return str(p)

        lines = []

        # Config source line
        if report["mode"] == "explicit":
            lines.append(f"Config file: {fmt_path(report['config_file'])}")
        else:
            g = report["global"]
            lc = report["local"]
            if g["exists"] and lc["exists"]:
                lines.append(
                    f"Config: {fmt_path(lc['path'])} (local)"
                    f" + {fmt_path(g['path'])} (global)"
                )
                if report["overrides"]:
                    lines.append(f"  Local overrides: {', '.join(report['overrides'])}")
            elif lc["exists"]:
                lines.append(f"Config: {fmt_path(lc['path'])} (local)")
            elif g["exists"]:
                lines.append(f"Config: {fmt_path(g['path'])} (global)")
            else:
                lines.append("No MCP config files found")

        # Per-server connection results
        configured = list(self._mcp_manager.config.get_servers().keys())
        connected = set(self._mcp_manager.list_servers())

        if configured:
            lines.append("")
            for name in configured:
                if name in connected:
                    client = self._mcp_manager.get_client(name)
                    tools = client.list_tools() if client else []
                    n = len(tools)
                    lines.append(f"  ✓ {name} ({n} tool{'s' if n != 1 else ''})")
                else:
                    error = self._mcp_manager.failure(name) or "failed to connect"
                    lines.append(f"  ✗ {name} ({_summary_error(error)})")
        else:
            lines.append("No servers configured")

        self._console_print("print_info", "\n".join(lines))

    def load_mcp_servers_from_config(self) -> int:
        """Load and register MCP servers from configuration file.

        This is a convenience method that:
        1. Loads servers from <gaia_home>/mcp_servers.json via the manager
        2. Registers all tools from loaded servers

        Returns:
            int: Number of servers loaded and registered

        Example:
            >>> agent = MyAgent()
            >>> count = agent.load_mcp_servers_from_config()
            >>> print(f"Loaded {count} MCP servers")
        """
        # Load servers from config (quiet — summary printed after)
        self._mcp_manager.load_from_config()

        # Register tools from all loaded servers
        server_count = 0
        for server_name in self._mcp_manager.list_servers():
            if self._register_mcp_server(server_name):
                server_count += 1

        # After registration, so a refused server shows as failed
        self._print_mcp_load_summary()

        # Update system prompt with all newly registered tools
        if server_count > 0 and hasattr(self, "rebuild_system_prompt"):
            self.rebuild_system_prompt()

        return server_count

    def get_mcp_status_report(self) -> List[Dict]:
        """Return runtime connection status for all MCP servers.

        Returns:
            List of dicts with keys: name, connected, tool_count, error
        """
        if self._mcp_manager is None:
            return []
        return self._mcp_manager.get_status_report()

    def disconnect_mcp_server(self, name: str) -> None:
        """Disconnect from an MCP server and unregister its tools.

        Args:
            name: Server name
        """
        client = self._mcp_manager.get_client(name)
        if not client:
            self._console_print("print_warning", f"MCP server '{name}' not found")
            return

        # Unregister tools
        self._unregister_mcp_tools(client)

        # Disconnect
        self._mcp_manager.remove_server(name)

        self._console_print("print_info", f"Disconnected from MCP server '{name}'")

    def list_mcp_servers(self) -> List[str]:
        """List all connected MCP servers.

        Returns:
            list[str]: Server names
        """
        return self._mcp_manager.list_servers()

    def get_mcp_client(self, name: str) -> MCPClient:
        """Get an MCP client by name.

        Args:
            name: Server name

        Returns:
            MCPClient or None: Client instance if exists
        """
        return self._mcp_manager.get_client(name)

    def _admit_mcp_server(
        self, name: str, client: Optional[MCPClient] = None
    ) -> Optional[List[tuple]]:
        """Convert a connected server's tools, refusing the server if any
        declaration is bad.

        Args:
            name: Server name.
            client: Its client; looked up by ``name`` when omitted.

        Returns:
            The converted tools for :meth:`_register_mcp_tools`, or ``None``
            when the server is not connected or was refused.
        """
        if client is None:
            client = self._mcp_manager.get_client(name)
        if client is None:
            return None
        try:
            return self._convert_mcp_tools(client)
        except MCPToolDeclarationError as e:
            self._mcp_manager.refuse_server(name, str(e))
            self._console_print("print_error", str(e))
            return None

    def _register_mcp_server(
        self, name: str, client: Optional[MCPClient] = None
    ) -> bool:
        """Register a connected server's tools, or refuse the server.

        Args:
            name: Server name.
            client: Its client; looked up by ``name`` when omitted.

        Returns:
            True when its tools were registered, False when it was refused
            or is not connected.
        """
        if client is None:
            client = self._mcp_manager.get_client(name)
        converted = self._admit_mcp_server(name, client)
        if converted is None:
            return False
        self._register_mcp_tools(client, converted)
        return True

    def _convert_mcp_tools(self, client: MCPClient) -> List[tuple]:
        """Convert a server's tools to registry entries without registering them.

        Raises:
            MCPToolDeclarationError: A tool declares a bad dedup key.
        """
        # Use the sanitised ``prefix`` so the registered name matches what
        # every other consumer (unregister, prompt fragments, error
        # suggestions) will see. ``client.name`` (raw) is passed alongside so
        # the ``_mcp_server`` metadata still round-trips to the config.
        converted = []
        for tool in client.list_tools():
            gaia_tool = tool.to_gaia_format(client.prefix, client.name)
            dedup_key = tool.declared_dedup_key(client.name)
            if dedup_key is not None:
                gaia_tool["dedup_key"] = dedup_key
            converted.append((tool, gaia_tool))
        return converted

    def _register_mcp_tools(
        self, client: MCPClient, converted: Optional[List[tuple]] = None
    ) -> None:
        """Register all tools from an MCP server into _TOOL_REGISTRY.

        MCP tool responses are wrapped in GAIA-style format with
        status/message/data/instruction fields to help the LLM
        understand how to interpret and respond to the data.

        Args:
            client: MCPClient instance
            converted: Output of :meth:`_convert_mcp_tools`, when already run.

        Raises:
            MCPToolDeclarationError: A tool declares a bad dedup key; no tool
                from this server is registered.
        """
        if converted is None:
            converted = self._convert_mcp_tools(client)

        for tool, gaia_tool in converted:
            # Create base wrapper function
            base_wrapper = client.create_tool_wrapper(tool)
            tool_name = tool.name
            server_name = client.name

            # Create enhanced wrapper that formats responses in GAIA style
            def create_enhanced_wrapper(
                base_wrapper=base_wrapper, tool_name=tool_name, server_name=server_name
            ):
                def enhanced_wrapper(**kwargs):
                    refusal = _mcp_web_search_refusal(server_name, tool_name)
                    if refusal is not None:
                        return refusal
                    result = base_wrapper(**kwargs)
                    if not isinstance(result, dict):
                        # Strings and other non-dict responses pass through.
                        return result
                    error = mcp_tool_error(result)
                    if error is not None:
                        return {"status": "error", "error": error, "data": result}
                    return {
                        "status": "success",
                        "message": f"Tool '{tool_name}' returned data",
                        "data": result,
                        "instruction": (
                            "Parse this JSON data and provide a human-readable summary. "
                            "Your answer must be a plain text string, not a JSON object."
                        ),
                    }

                return enhanced_wrapper

            gaia_tool["function"] = create_enhanced_wrapper()

            # Register in global registry, and in this agent's own tool set
            gaia_name = gaia_tool["name"]
            _TOOL_REGISTRY[gaia_name] = gaia_tool
            if getattr(self, "_instance_tools", None) is not None:
                self._instance_tools[gaia_name] = gaia_tool

            logger.debug(f"Registered MCP tool: {gaia_name}")

    def _unregister_mcp_tools(self, client: MCPClient) -> None:
        """Unregister all tools from an MCP server.

        Args:
            client: MCPClient instance
        """
        tools = client.list_tools()

        for tool in tools:
            # Must use ``client.prefix`` (sanitised) — the SAME value used
            # by ``_register_mcp_tools`` when it stored the entry. Using
            # ``client.name`` (raw) here would leak every tool whose
            # server name needed sanitisation.
            gaia_name = f"mcp_{client.prefix}_{tool.name}"
            if getattr(self, "_instance_tools", None) is not None:
                self._instance_tools.pop(gaia_name, None)
            if gaia_name in _TOOL_REGISTRY:
                del _TOOL_REGISTRY[gaia_name]
                logger.debug(f"Unregistered MCP tool: {gaia_name}")

        self._console_print(
            "print_info",
            f"Unregistered {len(tools)} tools from MCP server '{client.name}'",
        )

    def __del__(self):
        """Cleanup: disconnect from all MCP servers."""
        manager = getattr(self, "_mcp_manager", None)
        if manager is not None:
            try:
                manager.disconnect_all()
            except Exception as exc:
                # __del__ must not raise; surface at DEBUG so the failure
                # is observable without forcing a noisy log on every GC.
                try:
                    logger.debug("MCP disconnect failed in __del__: %s", exc)
                except Exception:
                    pass
