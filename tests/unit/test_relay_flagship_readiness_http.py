# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The flagship readiness probe observes HTTP, not a model-server process name."""

import asyncio
import json
import socket
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from gaia.llm import lemonade_client, lemonade_launcher
from gaia.version import LEMONADE_VERSION


@pytest.mark.allow_network
@pytest.mark.parametrize(
    "present,version,ready,compatible",
    [
        (True, LEMONADE_VERSION, True, True),
        (False, LEMONADE_VERSION, False, True),
        (True, "1.0.0", False, False),
        (True, None, True, None),
    ],
    ids=["ready", "model-missing", "version-too-old", "version-unknown"],
)
def test_init_probes_a_live_http_server(
    monkeypatch, present, version, ready, compatible
):
    # The core unit lane omits the optional flagship; the relay lane installs
    # it and then runs test_relay_*.py on Linux, macOS and Windows.
    pytest.importorskip(
        "gaiapy", reason="optional flagship is tested in the relay lane"
    )
    from gaia_reference import server as flagship

    monkeypatch.setattr(flagship, "start_advice", lambda: "Start test server.")
    requests_seen = []

    class ModelServer(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            requests_seen.append((self.command, self.path))
            if self.headers.get("Authorization") != "Bearer test-readiness-key":
                self.send_error(401)
                return
            if self.path == "/api/v1/models":
                payload = {
                    "data": [{"id": "test-model", "ctx_size": 8192}] if present else []
                }
            elif self.path == "/api/v1/health":
                payload = {"status": "ok", "version": version}
            else:
                self.send_error(404)
                return
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), ModelServer) as http_server:
        base = f"http://127.0.0.1:{http_server.server_port}/api/v1"
        original_connect = socket.socket.connect

        def connect_only_to_fixture(sock, address):
            assert address == ("127.0.0.1", http_server.server_port)
            return original_connect(sock, address)

        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        monkeypatch.setattr(lemonade_client, "configured_lemonade_url", lambda: base)
        monkeypatch.setattr(
            lemonade_client, "resolve_default_chat_model", lambda: "test-model"
        )
        monkeypatch.setattr(
            lemonade_client,
            "resolve_lemonade_api_key",
            lambda **_kwargs: "test-readiness-key",
        )
        monkeypatch.setattr(
            lemonade_launcher, "describe_upgrade_hint", lambda _base: "Upgrade server."
        )
        monkeypatch.setattr(
            lemonade_launcher,
            "describe_client_hint",
            lambda *_args: SimpleNamespace(command=["pull"], instruction="Pull model"),
        )
        thread = threading.Thread(
            target=lambda: http_server.serve_forever(poll_interval=0.01), daemon=True
        )
        # Windows creates the loop's self-pipe through a separate TCP port.
        # Build it before restricting HTTP connections to the fixture's port.
        with closing(asyncio.new_event_loop()) as loop:
            monkeypatch.setattr(socket.socket, "connect", connect_only_to_fixture)
            thread.start()
            try:
                # Keep requests.get, the probe and endpoint handler real. The local
                # server accepts only authenticated GETs at the exact API paths.
                response = loop.run_until_complete(flagship.init())
            finally:
                http_server.shutdown()
                thread.join(timeout=5)
                loop.run_until_complete(loop.shutdown_asyncgens())
                loop.run_until_complete(loop.shutdown_default_executor())
                assert not thread.is_alive()

    body = json.loads(response.body)
    assert response.status_code == (200 if ready else 503)
    assert body["ready"] is ready
    assert body["lemonade"]["reachable"] is True
    assert body["lemonade"]["base_url"] == base
    assert body["lemonade"]["version"] == version
    assert body["lemonade"]["compatible"] is compatible
    assert body["model"]["present"] is present
    assert body["model"]["ctx_size"] == (8192 if present else None)
    assert requests_seen == [("GET", "/api/v1/models"), ("GET", "/api/v1/health")]
    if ready:
        assert body["hint"] is None
    elif not present:
        assert "not downloaded" in body["hint"]
    else:
        assert "older than" in body["hint"]
