# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The harness label a scorecard records comes from an authenticated backend."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from gaia.eval import runner

pytestmark = pytest.mark.allow_network

TOKEN = "test-ui-token"


def _serve(flagship_agent):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.server API)
            if self.path != "/api/settings":
                self.send_response(404)
                self.end_headers()
                return
            if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                self.send_response(401)
                self.end_headers()
                return
            body = json.dumps({"flagship_agent": flagship_agent}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def token_file(tmp_path, monkeypatch):
    path = tmp_path / "agent-ui-token"
    path.write_text(TOKEN, encoding="utf-8")
    monkeypatch.setenv("GAIA_UI_TOKEN_FILE", str(path))
    return path


@pytest.mark.parametrize("flagship", ["gaiapy", "gaiacpp"])
def test_records_the_harness_the_backend_runs(token_file, flagship):
    server = _serve(flagship)
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        assert runner.backend_harness(url) == flagship
    finally:
        server.shutdown()


def test_no_token_file_records_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_UI_TOKEN_FILE", str(tmp_path / "missing"))
    server = _serve("gaiapy")
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        assert runner.backend_harness(url) == runner.UNKNOWN_HARNESS
    finally:
        server.shutdown()
