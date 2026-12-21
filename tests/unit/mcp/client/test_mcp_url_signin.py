# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""An MCP server URL's sign-in part is sent as a header and never shown."""

from __future__ import annotations

import base64
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gaia.mcp.client.transports.http import HTTPTransport, _split_userinfo

SECRET = "s3cr3t-Pa55"


class _Recorder(BaseHTTPRequestHandler):
    seen: list = []
    redirect_to: str = ""

    def do_POST(self):  # noqa: N802 - http.server API
        self.seen.append((self.path, self.headers.get("Authorization")))
        length = int(self.headers.get("Content-Length") or 0)
        request = json.loads(self.rfile.read(length) or b"{}")
        if self.redirect_to:
            self.send_response(302)
            self.send_header("Location", self.redirect_to)
            self.end_headers()
            return
        body = json.dumps({"jsonrpc": "2.0", "id": request.get("id"), "result": {}})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):  # noqa: N802 - http.server API
        self.seen.append((self.path, self.headers.get("Authorization")))
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    servers = []

    def start(redirect_to=""):
        handler = type(
            "Handler", (_Recorder,), {"seen": [], "redirect_to": redirect_to}
        )
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
        return httpd.server_address[1], handler.seen

    yield start
    for httpd in servers:
        httpd.shutdown()
        httpd.server_close()


def _basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


@pytest.mark.allow_network
def test_signin_is_sent_as_basic_auth_not_in_the_url(server):
    port, seen = server()
    transport = HTTPTransport(f"http://alice:{SECRET}@127.0.0.1:{port}/mcp")

    assert transport.send_request("ping")["result"] == {}
    assert seen == [("/mcp", _basic("alice", SECRET))]
    assert SECRET not in transport.url
    assert SECRET not in transport.display_url


@pytest.mark.allow_network
def test_url_without_signin_sends_no_authorization(server):
    port, seen = server()
    HTTPTransport(f"http://127.0.0.1:{port}/mcp").send_request("ping")
    assert seen == [("/mcp", None)]


@pytest.mark.allow_network
def test_redirect_never_carries_the_signin(server):
    other_port, other_seen = server()
    port, seen = server(redirect_to=f"http://127.0.0.1:{other_port}/elsewhere")
    transport = HTTPTransport(f"http://alice:{SECRET}@127.0.0.1:{port}/mcp")

    with pytest.raises(RuntimeError) as exc_info:
        transport.send_request("ping")

    assert seen[0][1] == _basic("alice", SECRET)
    assert other_seen and all(auth is None for _, auth in other_seen)
    assert SECRET not in str(exc_info.value)


@pytest.mark.parametrize(
    "url",
    [
        f"http://alice:{SECRET}@127.0.0.1:1/mcp",
        f"http://alice:{SECRET}@127.0.0.1/mcp",  # no port: urllib would read the secret as one
        f"http://{SECRET}@127.0.0.1:1/mcp",
        f"http://al@ice:{SECRET}@127.0.0.1:1/mcp",  # raw @ in the user name
        f"http://alice:{SECRET}@[::1]:1/mcp",
        f"HTTP://alice:{SECRET}@127.0.0.1:1/mcp?x=1#frag",
        f"http://127.0.0.1:1/mcp?token={SECRET}",
        f"http://127.0.0.1:1/mcp?a=1&API_KEY={SECRET}",
    ],
)
def test_failure_messages_never_show_the_secret(url, caplog):
    transport = HTTPTransport(url, timeout=2)
    transport.session_id = "sess"  # disconnect() then tries a DELETE and logs it
    with caplog.at_level(logging.DEBUG):
        with pytest.raises((RuntimeError, TimeoutError)) as exc_info:
            transport.send_request("ping")
        transport.disconnect()
    assert SECRET not in str(exc_info.value)
    assert SECRET not in transport.display_url
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    "url, clean, user, password",
    [
        ("http://u:p@h:8/m", "http://h:8/m", "u", "p"),
        ("http://u%40corp:p%3Aw%40@h/m", "http://h/m", "u@corp", "p:w@"),
        ("http://u:a:b@h/m", "http://h/m", "u", "a:b"),
        ("http://u@h/m", "http://h/m", "u", ""),
        ("http://:p@h/m", "http://h/m", "", "p"),
        ("http://u:p@[::1]:9/m?q=1", "http://[::1]:9/m?q=1", "u", "p"),
        ("http://a@b:p@h/m", "http://h/m", "a@b", "p"),
    ],
)
def test_split_userinfo_boundaries(url, clean, user, password):
    assert _split_userinfo(url) == (clean, _basic(user, password))


@pytest.mark.parametrize(
    "url",
    [
        "http://h/m",
        "http://h/m?next=user@example.com",
        "http://h/user@example.com",
        "http://h/m#frag@x",
    ],
)
def test_at_sign_outside_the_authority_is_not_signin(url):
    assert _split_userinfo(url) == (url, None)
