# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""No answer from the devices router may be cached, refusals included."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from gaia.config import GaiaConfig
from gaia.ui.devices import tailnet as tailnet_module
from gaia.ui.devices.access import DeviceAccess
from gaia.ui.server import create_app

from .fake_nics import fake_pc

pytestmark = pytest.mark.allow_network  # TestClient only; nothing leaves the machine

PC = ("127.0.0.1", 50000)


class _Listening:
    port = 4243
    running = True


@pytest.mark.parametrize(
    "case, pairing, method, path, status",
    [
        ("success", True, "GET", "/api/devices/status", 200),
        ("route refuses: no Tailscale", True, "POST", "/api/devices/routes/tailnet", 409),
        ("route dependency refuses the PC", True, "GET", "/api/devices/me/routes", 403),
        ("router dependency refuses: pairing off", False, "GET", "/api/devices/status", 403),
        ("request validation", True, "GET", "/api/devices/x/changes?limit=0", 422),
        ("wrong method", True, "PUT", "/api/devices/status", 405),
    ],
)  # fmt: skip
def test_no_store(tmp_path, monkeypatch, case, pairing, method, path, status):
    GaiaConfig.save_key("device_pairing", pairing)
    monkeypatch.setattr(tailnet_module, "tailnet_ipv4", lambda: None)
    fake_pc(monkeypatch)
    app = create_app(db_path=":memory:")
    access = DeviceAccess(app, folder=tmp_path / "devices")
    app.state.devices = access
    access._listener = _Listening()

    resp = TestClient(app, client=PC).request(method, path)

    assert resp.status_code == status, (case, resp.text)
    assert resp.headers.get("cache-control") == "no-store", case


@pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
def test_no_store_on_a_refused_feature_switch(method):
    app = create_app(db_path=":memory:")
    # Forwarded headers on loopback are how mobile access arrives: not the PC.
    client = TestClient(app, client=PC, headers={"X-Forwarded-For": "203.0.113.7"})

    resp = client.request(method, "/api/devices/feature", headers={"X-Gaia-UI": "1"})

    assert resp.status_code == 403, resp.text
    assert "Do this on the PC running GAIA" in resp.json()["detail"]
    assert resp.headers.get("cache-control") == "no-store"
