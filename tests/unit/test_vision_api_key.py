# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""``LemonadeProvider(api_key=...).vision()`` sends the key on every request.

A stand-in Lemonade that answers 401 without it, with no model loaded, so the
whole load path runs: window sizing, free memory, load, then the image.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest

from gaia.llm import hardware_facts, model_fit
from gaia.llm.lemonade_client import LemonadeClient, LemonadeClientError
from gaia.llm.providers.lemonade import LemonadeProvider
from tests.unit.image_bytes import PNG

# real_free_memory: the free-memory reads must run, on the figures set below.
pytestmark = [pytest.mark.allow_network, pytest.mark.real_free_memory]

KEY = "test-key"


@pytest.fixture
def server(monkeypatch):
    refused = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self._answer()

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self._answer()

        def _answer(self):
            ok = self.headers.get("Authorization") == f"Bearer {KEY}"
            if not ok:
                refused.append(self.path)
            body = {
                "status": "success",
                "all_models_loaded": [],
                "data": [],
                "Physical Memory": "64 GB",
            }
            if "chat/completions" in self.path:
                body = {"choices": [{"message": {"content": "a red square"}}]}
            data = json.dumps(body).encode()
            self.send_response(200 if ok else 401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    monkeypatch.delenv("LEMONADE_API_KEY", raising=False)
    monkeypatch.setattr(
        model_fit,
        "read_os_memory",
        lambda: model_fit.OsMemory(ram_total_gb=64.0, ram_available_gb=48.0),
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/api/v1", refused
    httpd.shutdown()
    httpd.server_close()


def test_vision_loads_the_model_and_reads_with_the_providers_key(server):
    url, refused = server

    answer = LemonadeProvider(base_url=url, api_key=KEY).vision([PNG], "What is it?")

    assert answer == "a red square"
    assert refused == []


def test_hardware_lookup_does_not_join_a_request_made_without_the_key(server):
    url, _ = server
    release = threading.Event()

    def unkeyed(timeout=None):
        release.wait(10)
        raise LemonadeClientError("401 Unauthorized")

    hardware_facts._join_or_start(url, unkeyed)
    threading.Timer(0.2, release.set).start()

    client = LemonadeClient(base_url=url, api_key=KEY, verbose=False)

    assert client.get_hardware_info()["Physical Memory"] == "64 GB"


def test_gaias_own_server_is_not_asked_with_the_key_of_the_last_one(server):
    url, refused = server
    client = LemonadeClient(base_url=url, api_key="old-server-key", verbose=False)

    with patch("gaia.llm.lemonade_client._embedded_lemonade_api_key", return_value=KEY):
        client._point_at_gaia_lemonade(url)
        client._check_free_memory("Gemma-4-E4B-it-GGUF", 4096)

    assert client.given_api_key is None
    assert refused == []
