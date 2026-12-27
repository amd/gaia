# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The mobile-access routes answer with what the tunnel manager returns.

The routes declare a response model, so a field the model requires and the
manager never sends turns every answer into an HTTP 500.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.ui.routers import tunnel as tunnel_router
from gaia.ui.tunnel import NGROK_NOT_INSTALLED, TunnelManager

pytestmark = pytest.mark.allow_network  # TestClient only; nothing leaves the machine


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(tunnel_router.router)
    app.state.tunnel = TunnelManager(port=4200)
    return TestClient(app)


def test_status_of_a_stopped_tunnel_is_served(client):
    response = client.get("/api/tunnel/status")

    assert response.status_code == 200, response.text
    assert response.json() == client.app.state.tunnel.get_status()


def test_start_without_ngrok_returns_the_install_hint(client, monkeypatch):
    monkeypatch.setattr(TunnelManager, "_find_ngrok", lambda self: None)

    response = client.post("/api/tunnel/start")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["active"] is False
    assert body["reason"] == NGROK_NOT_INSTALLED
    assert body["error"]
    assert body["installCommands"]
