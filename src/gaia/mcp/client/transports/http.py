# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""HTTP transport for MCP protocol communication."""

import base64
import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, Optional, TypeVar

from gaia.credential_shapes import redact_credentials
from gaia.logger import get_logger
from gaia.this_pc import urlopen

from .base import MCPTransport

logger = get_logger(__name__)

T = TypeVar("T")


class HTTPTransport(MCPTransport):
    """HTTP-based transport for remote MCP servers.

    Speaks MCP's streamable HTTP transport: every message is a POST, the
    server answers with JSON or an SSE stream, and a session id it hands out
    on ``initialize`` is sent back on every later request.

    Args:
        url: HTTP URL of the MCP server (e.g., "http://localhost:8080/mcp")
        timeout: Request timeout in seconds (default: 30)
        debug: Enable debug logging (default: False)
    """

    def __init__(self, url: str, timeout: int = 30, debug: bool = False):
        self.url, self._authorization = _split_userinfo(url.rstrip("/"))
        # Messages and logs name the server by this; a ?token= in the URL stays out.
        self.display_url = redact_credentials(self.url)
        self.timeout = timeout
        self.debug = debug
        self._request_id = 0
        self._connected = False
        self.session_id: Optional[str] = None
        self.protocol_version: Optional[str] = None

    def connect(self) -> bool:
        """Mark the transport ready; HTTP has no session to open.

        The MCP handshake (``initialize`` then ``notifications/initialized``)
        is :meth:`MCPClient.connect`'s job, so an unreachable server surfaces
        there as an error naming the URL.

        Returns:
            bool: Always True
        """
        self._connected = True
        return True

    def disconnect(self) -> None:
        """End the server session, if one was opened, and mark closed."""
        if self.session_id:
            self._end_session()
        self.session_id = None
        self.protocol_version = None
        self._connected = False
        logger.debug(f"Disconnected from {self.display_url}")

    def _end_session(self) -> None:
        """DELETE the session so the server can free it."""
        req = self._request(headers=self._headers(), method="DELETE")
        try:
            with urlopen(req, timeout=self.timeout):
                pass
        except urllib.error.HTTPError as e:
            # 405: the server doesn't let clients end sessions. 404: already gone.
            if e.code not in (404, 405):
                logger.warning(
                    f"MCP server at {self.display_url} refused to end the session: "
                    f"HTTP {e.code}"
                )
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            TimeoutError,
            ConnectionError,
        ) as e:
            logger.warning(f"Could not end the MCP session at {self.display_url}: {e}")

    def send_request(
        self, method: str, params: Dict[str, Any] = None
    ) -> Dict[str, Any]:
        """Send a JSON-RPC request via HTTP POST.

        Args:
            method: JSON-RPC method name
            params: Optional parameters dictionary

        Returns:
            dict: JSON-RPC response

        Raises:
            RuntimeError: If connection failed
            TimeoutError: If request times out
            ValueError: If response is invalid JSON
        """
        # Build JSON-RPC request
        request = {
            "jsonrpc": "2.0",
            "id": self._request_id,
            "method": method,
            "params": params or {},
        }
        self._request_id += 1

        if self.debug:
            logger.debug(f"Sending HTTP request: {json.dumps(request, indent=2)}")

        if method == "initialize":
            # A new session starts without the old one's headers.
            self.session_id = None
            self.protocol_version = None

        response_json = self._post(
            request, lambda response: self._read_reply(response, request["id"])
        )

        if self.debug:
            logger.debug(f"Received response: {json.dumps(response_json, indent=2)}")

        if method == "initialize":
            result = response_json.get("result")
            if isinstance(result, dict) and isinstance(
                result.get("protocolVersion"), str
            ):
                self.protocol_version = result["protocolVersion"]

        return response_json

    def _read_reply(self, response: Any, request_id: int) -> Dict[str, Any]:
        """Read the JSON-RPC reply to ``request_id`` from a POST response."""
        if "text/event-stream" in response.headers.get("Content-Type", ""):
            return self._reply_from_sse(response, request_id)
        try:
            return json.loads(response.read().decode("utf-8"))
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON response: {e}")

    def _reply_from_sse(self, response: Any, request_id: int) -> Dict[str, Any]:
        """Return the message answering ``request_id`` from an SSE stream.

        Reads one event at a time and stops at the reply, since the server
        may keep the stream open after it. The stream can carry the server's
        own notifications before the reply, so those are skipped. An error
        with a null id is the server refusing the request itself, so it is
        returned.
        """
        data_lines = []
        while True:
            raw = response.readline()
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.startswith("data:"):
                data_lines.append(line[5:].removeprefix(" "))
            if line and raw:
                continue
            # A blank line ends an event; so does the end of the stream.
            message = self._sse_message("\n".join(data_lines))
            data_lines = []
            if message is not None and (
                message.get("id") == request_id
                or (message.get("id") is None and "error" in message)
            ):
                return message
            if not raw:
                break
        raise ValueError(
            f"MCP server at {self.display_url} closed the SSE stream without "
            f"answering request {request_id}. Resuming a stream with "
            f"Last-Event-ID is not supported yet."
        )

    def _sse_message(self, data: str) -> Optional[Dict[str, Any]]:
        """Parse one SSE event's data; None for events that carry no message."""
        if not data:
            return None
        try:
            message = json.loads(data)
        except json.JSONDecodeError as e:
            raise ValueError(f"Invalid JSON in SSE event from {self.display_url}: {e}")
        return message if isinstance(message, dict) else None

    def send_notification(self, method: str, params: Dict[str, Any] = None) -> None:
        """POST a JSON-RPC notification; the server answers 202 with no body.

        Raises:
            RuntimeError: If the request failed or the server answered the
                notification with a JSON-RPC error
            TimeoutError: If request times out
        """
        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params:
            message["params"] = params

        if self.debug:
            logger.debug(f"Sending HTTP notification: {json.dumps(message, indent=2)}")

        body = self._post(
            message, lambda response: response.read().decode("utf-8")
        ).strip()
        if not body:
            return
        try:
            reply = json.loads(body)
        except json.JSONDecodeError:
            reply = None
        if isinstance(reply, dict) and "error" in reply:
            error = reply["error"]
            detail = error.get("message") if isinstance(error, dict) else error
            raise RuntimeError(
                f"MCP server at {self.display_url} rejected '{method}': {detail}"
            )

    def _headers(self) -> Dict[str, str]:
        headers = {}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version:
            headers["MCP-Protocol-Version"] = self.protocol_version
        return headers

    def _request(self, **kwargs: Any) -> urllib.request.Request:
        req = urllib.request.Request(self.url, **kwargs)
        if self._authorization:
            # Unredirected: a redirect to another host must not carry the sign-in.
            req.add_unredirected_header("Authorization", self._authorization)
        return req

    def _post(self, message: Dict[str, Any], read: Callable[[Any], T]) -> T:
        """POST one JSON-RPC message and return ``read(response)``."""
        req = self._request(
            data=json.dumps(message).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                **self._headers(),
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=self.timeout) as response:
                session_id = response.headers.get("Mcp-Session-Id")
                if session_id:
                    self.session_id = session_id
                return read(response)
        except urllib.error.URLError as e:
            if getattr(e, "code", None) == 404 and self.session_id:
                self.session_id = None
                self.protocol_version = None
                self._connected = False
                raise RuntimeError(
                    f"MCP server at {self.display_url} no longer knows this session. "
                    f"Reconnect to start a new one."
                ) from e
            raise RuntimeError(f"HTTP request to {self.display_url} failed: {e}") from e
        except TimeoutError:
            raise TimeoutError(
                f"Request to {self.display_url} timed out after {self.timeout}s"
            )
        except ConnectionError as e:
            # http.client.RemoteDisconnected escapes URLError - see do_open().
            raise RuntimeError(
                f"HTTP request to {self.display_url} dropped mid-flight: {e}. The MCP "
                f"server closed the connection - retry, or check it is still "
                f"running with: gaia mcp status"
            ) from e

    def is_connected(self) -> bool:
        """Check if HTTP connection is active.

        Returns:
            bool: True if connected
        """
        return self._connected


def _split_userinfo(url: str) -> "tuple[str, Optional[str]]":
    """*url* without its ``user:password@`` part, and that part as a Basic auth header.

    urllib can't send a sign-in written into the URL; it would read it as the
    host and echo it in its errors.
    """
    parts = urllib.parse.urlsplit(url)
    userinfo, at, host = parts.netloc.rpartition("@")
    if not at:
        return url, None
    user, _, password = userinfo.partition(":")
    pair = f"{urllib.parse.unquote(user)}:{urllib.parse.unquote(password)}"
    token = base64.b64encode(pair.encode("utf-8")).decode("ascii")
    return urllib.parse.urlunsplit(parts._replace(netloc=host)), f"Basic {token}"
