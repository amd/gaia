#!/usr/bin/env python
#
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""
GAIA MCP Bridge - HTTP Native Implementation
No WebSockets, just clean HTTP + JSON-RPC for maximum compatibility
"""

import io
import json
import os
import secrets
import select
import socket
import sys
import threading
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

# Add GAIA to path
sys.path.insert(
    0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
)

from gaia.api.local_http import (  # pylint: disable=wrong-import-position
    is_allowed_origin,
    is_loopback_bind,
    origin_is_rejected,
)
from gaia.llm import create_client  # pylint: disable=wrong-import-position
from gaia.llm.lemonade_client import (  # pylint: disable=wrong-import-position
    resolve_default_chat_model,
    resolve_lemonade_base_url,
)
from gaia.llm.reasoning import (  # pylint: disable=wrong-import-position
    strip_reasoning,
)
from gaia.llm.retry import (  # pylint: disable=wrong-import-position
    model_retry_notices,
)
from gaia.logger import get_logger  # pylint: disable=wrong-import-position
from gaia.mcp.ports import MCP_BRIDGE_PORT  # pylint: disable=wrong-import-position
from gaia.mcp.protocol import (  # pylint: disable=wrong-import-position
    MCP_PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
)

# pylint: enable=wrong-import-position

logger = get_logger(__name__)

# Global verbose flag for request logging
VERBOSE = False

# Environment variable used to hand the bridge its auth token without exposing
# it in the process command line.
AUTH_TOKEN_ENV_VAR = "GAIA_MCP_AUTH_TOKEN"

# Paths reachable without credentials even when a token is configured. /health
# returns only liveness plus agent/tool counts, so orchestrator probes and
# `gaia mcp status` keep working. Matching is exact — every other path,
# including unknown ones, is authenticated. (CORS preflight is also exempt, but
# via do_OPTIONS: browsers never send Authorization on a preflight.)
PUBLIC_PATHS = frozenset({"/health"})

# Extra browser origins allowed to call the bridge (comma-separated). Loopback
# origins are always allowed; everything else is refused, token or not.
ALLOWED_ORIGINS_ENV_VAR = "GAIA_MCP_ALLOWED_ORIGINS"

# How long a client may go silent while sending its request. It bounds socket
# reads only, never the tool call, which can wait minutes on a busy Lemonade.
REQUEST_READ_TIMEOUT_SECONDS = 30

# Largest request body the bridge reads; tool arguments are small JSON.
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
MAX_BODY_BYTES_ENV_VAR = "GAIA_MCP_MAX_BODY_BYTES"


def resolve_max_body_bytes():
    """The body-size limit: ``$GAIA_MCP_MAX_BODY_BYTES``, else 1 MiB."""
    raw = os.environ.get(MAX_BODY_BYTES_ENV_VAR, "").strip()
    if not raw:
        return DEFAULT_MAX_BODY_BYTES
    try:
        limit = int(raw)
    except ValueError as e:
        raise ValueError(
            f"{MAX_BODY_BYTES_ENV_VAR} must be a whole number of bytes; got "
            f"{raw!r}. Fix or unset it."
        ) from e
    if limit <= 0:
        raise ValueError(
            f"{MAX_BODY_BYTES_ENV_VAR} must be greater than 0; got {limit}."
        )
    return limit


# How often a call queued for its turn checks that its client is still there.
QUEUE_CHECK_SECONDS = 0.5


class ClientDisconnected(Exception):
    """The MCP client hung up before its tool call finished."""


def _never_gone():
    return False


def _readable_now(sock) -> bool:
    """Whether *sock* has data or an EOF waiting, without blocking."""
    # poll has no fd ceiling; select() refuses descriptors past 1023 on Linux.
    if hasattr(select, "poll"):
        poller = select.poll()
        poller.register(sock, select.POLLIN)
        return bool(poller.poll(0))
    readable, _, _ = select.select([sock], [], [], 0)
    return bool(readable)


@contextmanager
def _in_turn(lock, what, client_gone=_never_gone):
    """Hold *lock*, logging when the caller has to queue for it.

    A caller whose client hangs up while it waits leaves the queue.
    """
    if not lock.acquire(blocking=False):
        logger.info("MCP %s queued behind another request on the bridge", what)
        while not lock.acquire(timeout=QUEUE_CHECK_SECONDS):
            if client_gone():
                raise ClientDisconnected(f"the {what} was still queued")
    try:
        yield
    finally:
        lock.release()


class GAIAMCPBridge:
    """HTTP-native MCP Bridge for GAIA - no WebSockets needed!"""

    def __init__(
        self,
        host: str = "localhost",
        port: int = MCP_BRIDGE_PORT,
        base_url: str = None,
        verbose: bool = False,
        auth_token: str = None,
    ):
        self.host = host
        self.port = port
        self.base_url = resolve_lemonade_base_url(base_url)
        self.auth_token = auth_token or None
        self.agents = {}
        self.tools = {}
        self.llm_client = None
        self.chat_sdk = None  # Lazy initialized in _execute_chat
        self.verbose = verbose
        # Requests run on their own threads. The provider keeps per-call state on
        # the instance, so queries take turns; local models run one at a time anyway.
        self._llm_lock = threading.Lock()
        # One AgentSDK holds one conversation, so chats take turns writing it.
        self._chat_lock = threading.Lock()
        global VERBOSE
        VERBOSE = verbose

        # Initialize on creation
        self._initialize_agents()
        self._register_tools()

    def _initialize_agents(self):
        """Initialize all GAIA agents."""
        self.agents["llm"] = {
            "module": "gaia.apps.llm.app",
            "function": "main",
            "description": "Direct LLM interaction",
            "capabilities": ["query", "stream", "model_selection"],
        }
        self.agents["chat"] = {
            "module": "gaia.chat.sdk",
            "class": "AgentSDK",
            "description": "Interactive chat",
            "capabilities": ["conversation", "history", "context_management"],
        }
        logger.info(f"Initialized {len(self.agents)} agents")

    def _register_tools(self):
        """Register available tools."""
        self.tools = {
            "gaia.query": {
                "name": "gaia.query",
                "description": "Direct LLM query with no conversation context",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "Prompt text"},
                        "model": {
                            "type": "string",
                            "description": "Model id; defaults to the server's",
                        },
                        "max_tokens": {"type": "integer", "default": 500},
                    },
                    "required": ["query"],
                },
            },
            "gaia.chat": {
                "name": "gaia.chat",
                "description": "Conversational chat that keeps history across calls",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "User message"},
                    },
                    "required": ["query"],
                },
            },
        }

    def execute_tool(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        client_gone: Callable[[], bool] = _never_gone,
    ) -> Dict[str, Any]:
        """Execute a tool and return results.

        Raises ``ClientDisconnected`` once *client_gone* says the caller hung
        up; the LLM client's waits (a busy server, a retry, a model load) end
        early through the same check.
        """
        try:
            with model_retry_notices(lambda _notice: None, is_cancelled=client_gone):
                if tool_name == "gaia.query":
                    return self._execute_query(arguments, client_gone)
                elif tool_name == "gaia.chat":
                    return self._execute_chat(arguments, client_gone)
                else:
                    return {"error": f"Tool not implemented: {tool_name}"}
        except ClientDisconnected:
            raise
        except Exception as e:
            if client_gone():
                raise ClientDisconnected(str(e)) from e
            logger.error(f"Tool execution error: {e}")
            return {"error": str(e)}

    def _execute_query(
        self, args: Dict[str, Any], client_gone: Callable[[], bool] = _never_gone
    ) -> Dict[str, Any]:
        """Execute LLM query."""
        with _in_turn(self._llm_lock, "query", client_gone):
            if not self.llm_client:
                self.llm_client = create_client("lemonade", base_url=self.base_url)
            # Streamed so a hang-up can end the reply: closing it hangs up on Lemonade.
            model = args.get("model") or resolve_default_chat_model()
            reply = self.llm_client.generate(
                prompt=args.get("query", ""),
                model=model,
                max_tokens=args.get("max_tokens", 500),
                stream=True,
            )
            response = self._answer_from(reply, client_gone, model)

        return {"success": True, "result": response}

    def _answer_from(
        self, reply, client_gone: Callable[[], bool], model: Optional[str] = None
    ) -> str:
        """Read a streamed *reply* into the answer a non-streamed call returns."""
        if isinstance(reply, str):
            return reply
        parts = []
        try:
            for piece in reply:
                if client_gone():
                    raise ClientDisconnected("the query was mid-reply")
                parts.append(piece)
        finally:
            close = getattr(reply, "close", None)
            if callable(close):
                close()
        answer = strip_reasoning("".join(parts))
        # Matches the unstreamed reply: a finished answer a local model sent as
        # reasoning wins, but a cloud model's reasoning is never the answer.
        if (
            not answer
            and self.llm_client.get_last_finish_reason() == "stop"
            and not self.llm_client.cloud_model_provider(model)
        ):
            answer = self.llm_client.get_last_reasoning() or ""
        return answer

    def _execute_chat(
        self, args: Dict[str, Any], client_gone: Callable[[], bool] = _never_gone
    ) -> Dict[str, Any]:
        """Execute chat interaction with conversation context."""
        try:
            from gaia.chat.sdk import AgentConfig, AgentSDK

            query = args.get("query", "")

            with _in_turn(self._chat_lock, "chat", client_gone):
                if self.chat_sdk is None:
                    # AgentSDK uses the global LLM configuration, not a base_url
                    self.chat_sdk = AgentSDK(
                        config=AgentConfig(model=resolve_default_chat_model())
                    )
                chat_response = self.chat_sdk.send(query)

            # Extract the text response
            if hasattr(chat_response, "text"):
                response = chat_response.text
            elif hasattr(chat_response, "content"):
                response = chat_response.content
            else:
                response = str(chat_response)

            return {"success": True, "result": response}
        except ClientDisconnected:
            raise
        except Exception as e:
            if client_gone():
                raise ClientDisconnected(str(e)) from e
            logger.error(f"Chat execution error: {e}")
            return {"success": False, "error": str(e)}


class MCPHTTPHandler(BaseHTTPRequestHandler):
    """HTTP handler for MCP protocol."""

    # Socket timeout: a client that stops sending mid-request is dropped instead
    # of holding its handler thread forever.
    timeout = REQUEST_READ_TIMEOUT_SECONDS
    max_body_bytes = DEFAULT_MAX_BODY_BYTES

    def __init__(
        self, *args, bridge: GAIAMCPBridge = None, max_body_bytes=None, **kwargs
    ):
        self.bridge = bridge or GAIAMCPBridge()
        if max_body_bytes is not None:
            self.max_body_bytes = max_body_bytes
        super().__init__(*args, **kwargs)

    def parse_request(self):
        """Answer 408 when a client stops sending partway through its headers."""
        try:
            return super().parse_request()
        except TimeoutError:
            self.close_connection = True
            self.send_error(
                HTTPStatus.REQUEST_TIMEOUT,
                f"Request headers not received within {self.timeout}s",
            )
            return False

    def _content_length(self):
        """The declared body size, or None after replying 400/411/413."""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self.send_json(
                411,
                {
                    "error": (
                        "Chunked or other Transfer-Encoding bodies are not "
                        "supported. Send the body with a Content-Length header."
                    )
                },
            )
            return None
        values = {v.strip() for v in self.headers.get_all("Content-Length", [])}
        if len(values) > 1:
            self.close_connection = True
            self.send_json(400, {"error": "Conflicting Content-Length headers"})
            return None
        raw = values.pop() if values else "0"
        try:
            length = int(raw)
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            self.send_json(
                400, {"error": f"Invalid Content-Length header: {raw[:32]!r}"}
            )
            return None
        if length > self.max_body_bytes:
            logger.warning(
                "Rejected oversized MCP request: %s %r (Content-Length %d > %d)",
                self.command,
                self.path,
                length,
                self.max_body_bytes,
            )
            self.close_connection = True
            self.send_json(
                413,
                {
                    "error": (
                        f"Request body of {length} bytes exceeds the bridge's "
                        f"{self.max_body_bytes}-byte limit. Send a smaller "
                        f"request, or raise {MAX_BODY_BYTES_ENV_VAR}."
                    )
                },
            )
            return None
        return length

    def log_request_details(self, method, path, body=None):
        """Log incoming request details if verbose mode is enabled."""
        if VERBOSE:
            client_addr = self.client_address[0] if self.client_address else "unknown"
            logger.info(f"MCP Request: {method} {path} from {client_addr}")
            if body:
                logger.debug(f"Request body: {json.dumps(body, indent=2)}")

    def _check_auth(self):
        """Classify the request's credentials.

        Returns ``None`` when the request may proceed, otherwise an
        ``(http_status, message)`` pair to send back.
        """
        if not self.bridge.auth_token:
            return None

        header = self.headers.get("Authorization", "")
        if not header:
            return 401, "Missing Authorization header. Expected: Bearer <token>"

        scheme, _, presented = header.partition(" ")
        if scheme.lower() != "bearer" or not presented:
            return 401, "Malformed Authorization header. Expected: Bearer <token>"

        # compare_digest keeps the check constant-time so a network caller
        # can't recover the token byte-by-byte from response timing. Compare as
        # bytes — the str form rejects non-ASCII input with a TypeError.
        if not secrets.compare_digest(
            presented.encode("utf-8", "surrogateescape"),
            self.bridge.auth_token.encode("utf-8", "surrogateescape"),
        ):
            return 403, "Invalid authentication token"

        return None

    def _request_origin(self):
        return self.headers.get("Origin", "") if self.headers else ""

    def _send_cors_headers(self):
        """Echo the caller's Origin only when it is allow-listed. Never ``*``."""
        origin = self._request_origin()
        if origin and is_allowed_origin(origin, ALLOWED_ORIGINS_ENV_VAR):
            self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")

    def _reject_foreign_origin(self):
        """Send 403 for a request from an untrusted browser origin. True when rejected.

        Requests with no Origin (curl, MCP clients, n8n) are not browser
        requests and pass. A page elsewhere on the web is refused before any
        tool runs, whether or not an auth token is configured.
        """
        origin = self._request_origin()
        if not origin_is_rejected(origin, ALLOWED_ORIGINS_ENV_VAR):
            return False
        logger.warning(
            "Rejected cross-origin MCP request: %s %s from origin %r",
            self.command,
            self.path,
            origin,
        )
        self._drain_request_body()
        self.send_json(
            403,
            {
                "error": (
                    f"Cross-origin request from {origin!r} rejected. Only "
                    f"loopback origins may call the MCP bridge; add yours to "
                    f"{ALLOWED_ORIGINS_ENV_VAR} (comma-separated) to allow it."
                )
            },
        )
        return True

    def _drain_request_body(self):
        """Consume any pending request body so the client can read our reply.

        An oversized or stalled body is left unread and the connection closed
        after the reply, so a rejected request never holds its thread.
        """
        self.close_connection = True
        try:
            length = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            return
        if length > self.max_body_bytes:
            return
        try:
            while length > 0:
                chunk = self.rfile.read(min(length, 65536))
                if not chunk:
                    break
                length -= len(chunk)
        except TimeoutError:
            logger.warning(
                "Rejected MCP request's body not received within %ss: %s %r",
                self.timeout,
                self.command,
                self.path,
            )

    def _reject_unauthenticated(self, path):
        """Send 401/403 for a credential-less request. True when rejected."""
        if path in PUBLIC_PATHS:
            return False

        failure = self._check_auth()
        if failure is None:
            return False

        status, message = failure
        client_addr = self.client_address[0] if self.client_address else "unknown"
        logger.warning(
            "Rejected unauthenticated MCP request: %s %s from %s (%s)",
            self.command,
            path,
            client_addr,
            message,
        )
        self._drain_request_body()
        self.send_json(status, {"error": message})
        return True

    def do_GET(self):
        """Handle GET requests."""
        self.log_request_details("GET", self.path)
        parsed = urlparse(self.path)

        if self._reject_foreign_origin():
            return
        if self._reject_unauthenticated(parsed.path):
            return

        if parsed.path == "/health":
            self.send_json(
                200,
                {
                    "status": "healthy",
                    "service": "GAIA MCP Bridge (HTTP)",
                    "agents": len(self.bridge.agents),
                    "tools": len(self.bridge.tools),
                },
            )
        elif parsed.path == "/tools" or parsed.path == "/v1/tools":
            self.send_json(200, {"tools": list(self.bridge.tools.values())})
        elif parsed.path == "/status":
            # Comprehensive status endpoint with all details
            agents_info = {}
            for name, agent in self.bridge.agents.items():
                agents_info[name] = {
                    "description": agent.get("description", ""),
                    "capabilities": agent.get("capabilities", []),
                    "type": "class" if "class" in agent else "module",
                }

            tools_info = {}
            for name, tool in self.bridge.tools.items():
                tools_info[name] = {
                    "description": tool.get("description", ""),
                    "inputSchema": tool.get("inputSchema", {}),
                }

            self.send_json(
                200,
                {
                    "status": "healthy",
                    "service": "GAIA MCP Bridge (HTTP)",
                    "version": "2.0.0",
                    "host": self.bridge.host,
                    "port": self.bridge.port,
                    "llm_backend": self.bridge.base_url,
                    "agents": agents_info,
                    "tools": tools_info,
                    "endpoints": {
                        "health": "GET /health - Health check",
                        "status": "GET /status - Detailed status (this endpoint)",
                        "tools": "GET /tools - List available tools",
                        "chat": "POST /chat - Interactive chat",
                        "llm": "POST /llm - Direct LLM queries",
                        "jsonrpc": "POST / - JSON-RPC endpoint",
                    },
                },
            )
        else:
            self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        """Handle POST requests - main MCP endpoint."""
        parsed = urlparse(self.path)

        # Origin and auth are checked before the body is read or any tool runs.
        if self._reject_foreign_origin():
            return
        if self._reject_unauthenticated(parsed.path):
            return

        content_length = self._content_length()
        if content_length is None:
            return
        ctype = self.headers.get("content-type", "")

        if ctype.startswith("application/json") and content_length > 0:
            try:
                body = self.rfile.read(content_length)
            except TimeoutError:
                logger.warning(
                    "MCP request body not received within %ss: %s %r",
                    self.timeout,
                    self.command,
                    self.path,
                )
                self.close_connection = True
                self.send_json(
                    408,
                    {
                        "error": (
                            f"Request body not received within {self.timeout}s "
                            f"(Content-Length {content_length}). Send the whole "
                            "body, or fix the Content-Length header."
                        )
                    },
                )
                return
            try:
                data = json.loads(body.decode("utf-8"))
                self.log_request_details("POST", self.path, data)
            except json.JSONDecodeError:
                self.log_request_details("POST", self.path)
                logger.error("Invalid JSON in request body")
                self.send_json(400, {"error": "Invalid JSON"})
                return
        else:
            data = {}
            self.log_request_details("POST", self.path)

        # Handle different endpoints
        if parsed.path in ["/", "/v1/messages", "/rpc"]:
            # JSON-RPC endpoint
            self.handle_jsonrpc(data)
        elif parsed.path == "/chat":
            # Direct chat endpoint for conversations
            result = self._run_tool("gaia.chat", data)
            if result is not None:
                self.send_json(200 if result.get("success") else 500, result)
        elif parsed.path == "/llm":
            # Direct LLM endpoint (no conversation context)
            result = self._run_tool("gaia.query", data)
            if result is not None:
                self.send_json(200 if result.get("success") else 500, result)
        else:
            self.send_json(404, {"error": "Not found"})

    def handle_jsonrpc(self, data):
        """Handle JSON-RPC requests.

        Protocol-level errors ride a 200 with a JSON-RPC error body: Streamable
        HTTP reads any non-2xx as a TRANSPORT failure, so a 4xx makes an SDK
        client raise instead of surfacing the error code it knows how to report.
        """
        # Validate that data is a dict (JSON-RPC requires an object)
        if not isinstance(data, dict):
            self.send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "error": {
                        "code": -32600,
                        "message": "Invalid Request: expected JSON object",
                    },
                    "id": None,
                },
            )
            return
        # Validate JSON-RPC
        if "jsonrpc" not in data or data["jsonrpc"] != "2.0":
            self.send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "error": {"code": -32600, "message": "Invalid Request"},
                    "id": data.get("id"),
                },
            )
            return

        method = data.get("method")
        params = data.get("params", {})
        request_id = data.get("id")

        # Notifications carry no id and must not get a JSON-RPC reply.
        if isinstance(method, str) and method.startswith("notifications/"):
            self.send_accepted()
            return

        # Route methods
        if method == "initialize":
            requested = params.get("protocolVersion")
            result = {
                "protocolVersion": (
                    requested
                    if requested in SUPPORTED_PROTOCOL_VERSIONS
                    else MCP_PROTOCOL_VERSION
                ),
                "serverInfo": {"name": "GAIA MCP Bridge", "version": "2.0.0"},
                "capabilities": {"tools": {}},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": list(self.bridge.tools.values())}
        elif method == "tools/call":
            tool_name = params.get("name")
            if tool_name not in self.bridge.tools:
                self.send_json(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "error": {
                            "code": -32602,
                            "message": f"Unknown tool: {tool_name}",
                        },
                        "id": request_id,
                    },
                )
                return
            arguments = params.get("arguments", {})
            tool_result = self._run_tool(tool_name, arguments)
            if tool_result is None:
                return
            result = {
                "content": [{"type": "text", "text": json.dumps(tool_result)}],
                "isError": "error" in tool_result
                or tool_result.get("success") is False,
            }
        else:
            self.send_json(
                200,
                {
                    "jsonrpc": "2.0",
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                    "id": request_id,
                },
            )
            return

        # Send response
        self.send_json(200, {"jsonrpc": "2.0", "result": result, "id": request_id})

    def do_OPTIONS(self):
        """Handle OPTIONS for CORS."""
        self.log_request_details("OPTIONS", self.path)
        if self._reject_foreign_origin():
            return
        self.send_response(200)
        self._send_cors_headers()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.end_headers()

    def send_accepted(self):
        """Send 202 with no body, the Streamable HTTP reply to a notification."""
        self.send_response(202)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _client_gone(self) -> bool:
        """True once the client has closed its end of the connection.

        A client that half-closes after sending its request counts as gone.
        """
        try:
            if not _readable_now(self.connection):
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except ConnectionError:
            return True

    def _run_tool(self, tool_name, arguments):
        """Run a tool call; None when the client hung up, which needs no reply."""
        try:
            return self.bridge.execute_tool(
                tool_name, arguments, client_gone=self._client_gone
            )
        except ClientDisconnected as e:
            logger.warning(
                "MCP client disconnected; stopped its %s call (%s)", tool_name, e
            )
            self.close_connection = True
            return None

    def send_json(self, status, data):
        """Send JSON response."""
        if VERBOSE:
            logger.info(f"MCP Response: Status {status}")
            logger.debug(f"Response body: {json.dumps(data, indent=2)}")

        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(json.dumps(data).encode("utf-8"))
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            logger.warning(
                "MCP client disconnected before its reply to %s %s was sent",
                self.command,
                self.path,
            )
            self.close_connection = True

    def log_error(self, format, *args):
        """Always log errors (timeouts, malformed requests), verbose or not."""
        client_addr = self.client_address[0] if self.client_address else "unknown"
        logger.warning("MCP bridge HTTP error from %s: %s", client_addr, format % args)

    def log_message(self, format, *args):
        """Override to control standard HTTP logging."""
        # In verbose mode, skip the built-in HTTP logging since we have custom logging
        if VERBOSE:
            # We already log detailed info in log_request_details and send_json
            pass
        # Skip health checks; errors arrive through log_error instead.
        elif "/health" not in str(args[0] if args else ""):
            super().log_message(format, *args)


class BridgeBindError(ValueError):
    """A non-loopback bind without the opt-in and token it requires."""


def resolve_bind_host(host, authenticated=False, allow_remote=False):
    """Map the requested host to the address the socket actually binds.

    "localhost" must never widen beyond loopback. On non-Windows it resolves to
    127.0.0.1 (Python may otherwise bind ::1, which curl can't reach by
    default). Any address beyond loopback -- a wildcard or a LAN IP -- is
    refused unless the caller opts in with ``allow_remote`` AND a token is
    configured: the bridge keeps one conversation for every caller, so an open
    network bind lets one device read another's chat and use this machine's
    model.
    """
    if host == "localhost" and sys.platform != "win32":
        return "127.0.0.1"
    if is_loopback_bind(host):
        return host
    if not allow_remote or not authenticated:
        missing = (
            "--allow-remote and an auth token"
            if not allow_remote and not authenticated
            else ("--allow-remote" if not allow_remote else "an auth token")
        )
        raise BridgeBindError(
            f"Refusing to bind the MCP bridge to {host!r}: it is reachable from "
            f"the network, and that needs {missing}. Use --host localhost, or "
            f"pass --allow-remote with --auth-token (or ${AUTH_TOKEN_ENV_VAR}). "
            "See https://amd-gaia.ai/docs/integrations/mcp."
        )
    logger.warning(
        "MCP bridge binding to %s, reachable from the network, with "
        "authentication enabled.",
        host,
    )
    return host


def create_server(bridge, bind_host, port):
    """Build the bridge's HTTP server: one thread per request.

    A tool call can sit behind another app's request on a shared Lemonade for
    minutes, so ``/health`` and ``/status`` must not queue behind it.
    """
    max_body_bytes = resolve_max_body_bytes()

    def handler(*args, **kwargs):
        return MCPHTTPHandler(
            *args, bridge=bridge, max_body_bytes=max_body_bytes, **kwargs
        )

    server = ThreadingHTTPServer((bind_host, port), handler)
    server.daemon_threads = True
    return server


def start_server(
    host="localhost",
    port=MCP_BRIDGE_PORT,
    base_url=None,
    verbose=False,
    auth_token=None,
    allow_remote=False,
):
    """Start the HTTP MCP server."""
    auth_token = auth_token or os.environ.get(AUTH_TOKEN_ENV_VAR) or None
    bind_host = resolve_bind_host(
        host, authenticated=bool(auth_token), allow_remote=allow_remote
    )

    # Fix Windows Unicode
    if sys.platform == "win32":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

    logger.info(f"Creating MCP bridge for {host}:{port}")

    # Create bridge with verbose flag
    bridge = GAIAMCPBridge(host, port, base_url, verbose=verbose, auth_token=auth_token)

    # Start server - use bind_host for actual socket binding
    logger.info(f"Creating HTTP server on {bind_host}:{port}")
    try:
        server = create_server(bridge, bind_host, port)
        logger.info(
            f"HTTP server created successfully, listening on {bind_host}:{port}"
        )
    except Exception as e:
        logger.error(f"Failed to create HTTP server: {e}")
        raise

    print("=" * 60, flush=True)
    print("🚀 GAIA MCP Bridge - HTTP Native")
    print("=" * 60)
    print(f"Server: http://{host}:{port}")
    print(f"LLM Backend: {bridge.base_url}")
    print(f"Agents: {list(bridge.agents.keys())}")
    print(f"Tools: {list(bridge.tools.keys())}")
    if bridge.auth_token:
        print("Auth: 🔒 Bearer token required (/health stays public)")
    else:
        print("Auth: ⚠️  none - every endpoint is open to any client that can reach it")
        print(
            f"      Set --auth-token or ${AUTH_TOKEN_ENV_VAR} to require a Bearer token."
        )
        logger.warning(
            "MCP bridge is running with NO authentication: any local process can "
            "call its tools and share its one conversation. Pass --auth-token "
            "or set %s.",
            AUTH_TOKEN_ENV_VAR,
        )
    print(
        "Browser origins: loopback only"
        + (
            f" + ${ALLOWED_ORIGINS_ENV_VAR}"
            if os.environ.get(ALLOWED_ORIGINS_ENV_VAR)
            else ""
        )
    )
    if verbose:
        print("\n🔍 Verbose Mode: ENABLED")
        print("   All requests will be logged to console and gaia.log")
        logger.info("MCP Bridge started in VERBOSE mode - all requests will be logged")
    print("\n📍 Endpoints:")
    print(f"  GET  http://{host}:{port}/health     - Health check")
    print(
        f"  GET  http://{host}:{port}/status      - Detailed status with agents & tools"
    )
    print(f"  GET  http://{host}:{port}/tools      - List tools")
    print(f"  POST http://{host}:{port}/           - JSON-RPC")
    print(f"  POST http://{host}:{port}/chat       - Chat (with context)")
    print(f"  POST http://{host}:{port}/llm        - Direct LLM (no context)")
    print("\n🔧 Usage Examples:")
    print(
        '  Chat: curl -X POST http://localhost:8765/chat -d \'{"query":"Hello GAIA!"}\''
    )
    print('  n8n: HTTP Request → POST /chat → {"query": "..."}')
    print("  MCP: JSON-RPC to / with method: tools/call")
    print("=" * 60)
    print("\nPress Ctrl+C to stop\n", flush=True)

    logger.info(f"Starting serve_forever() on {bind_host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n✅ Server stopped")


def build_parser():
    """Build the ``gaia-mcp`` console-script argument parser."""
    import argparse

    parser = argparse.ArgumentParser(description="GAIA MCP Bridge - HTTP Native")
    parser.add_argument("--host", default="localhost", help="Host to bind to")
    parser.add_argument(
        "--port", type=int, default=MCP_BRIDGE_PORT, help="Port to listen on"
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="LLM server URL (default: LEMONADE_BASE_URL, else GAIA's own Lemonade)",
    )
    parser.add_argument(
        "--verbose", action="store_true", help="Enable verbose logging for all requests"
    )
    parser.add_argument(
        "--auth-token",
        help=(
            "Require 'Authorization: Bearer <token>' on every request except "
            f"/health. Defaults to ${AUTH_TOKEN_ENV_VAR}."
        ),
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow a non-loopback --host. Requires an auth token.",
    )
    return parser


def main():
    from gaia.logger import configure

    configure()
    from gaia.login_path import apply_login_path
    from gaia.tls import use_os_trust_store

    use_os_trust_store()
    parser = build_parser()
    args = parser.parse_args()
    apply_login_path()
    try:
        start_server(
            args.host,
            args.port,
            args.base_url,
            args.verbose,
            auth_token=args.auth_token,
            allow_remote=args.allow_remote,
        )
    except BridgeBindError as e:
        print(f"Error: {e}", file=sys.stderr)
        raise SystemExit(2) from e


if __name__ == "__main__":
    main()
