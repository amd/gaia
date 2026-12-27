# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The phones and tablets switch: the PC reads and sets ``device_pairing``.

Every test points the config at a fresh file under ``tmp_path``, which is a
fresh install, and keeps the device folder there too.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from gaia import config as config_module
from gaia.config import GaiaConfig
from gaia.ui.devices import tailnet as tailnet_module
from gaia.ui.devices.access import DeviceAccess
from gaia.ui.devices.listener import DeviceGate
from gaia.ui.devices.pairing import PairingRefused
from gaia.ui.security import ListenerScopeMiddleware
from gaia.ui.server import create_app

from .fake_nics import fake_pc
from .pinned_client import call

pytestmark = pytest.mark.allow_network  # TestClient and TLS on 127.0.0.1 only

PC = ("127.0.0.1", 50000)
FEATURE = "/api/devices/feature"
#: Sent on every call, so a refusal comes from the route, not the CSRF check.
UI = {"X-Gaia-UI": "1"}


class _Running:
    def poll(self):
        return None


@pytest.fixture
def fresh_config(tmp_path, monkeypatch):
    path = tmp_path / "gaia-home" / "config.json"
    path.parent.mkdir()
    monkeypatch.setattr(config_module, "GAIA_CONFIG_FILE", path)
    assert not path.exists()
    return path


@pytest.fixture
def app(tmp_path, fresh_config):
    app = create_app(db_path=":memory:")
    app.state.devices = DeviceAccess(app, folder=tmp_path / "devices", port=0)
    return app


def _clients(app):
    """The PC, mobile access (loopback with forwarded headers and its token),
    and an allowed paired device on its listener."""
    access = app.state.devices
    invite, _ = access.pairing.open()
    paired = access.redeem(invite, "Phone", "ios", "192.168.1.20")
    access.allow(paired["device_id"])
    tunnel = app.state.tunnel
    tunnel._url, tunnel._token = "https://fake.ngrok-free.app", str(uuid.uuid4())
    tunnel._process = _Running()
    listener = ListenerScopeMiddleware(DeviceGate(app, access, allow_loopback=True))
    forwarded = {"X-Forwarded-For": "203.0.113.7"}
    return SimpleNamespace(
        pc=TestClient(app, client=PC, headers=UI),
        tunnel=TestClient(
            app,
            client=PC,
            headers={**UI, **forwarded, "Authorization": f"Bearer {tunnel._token}"},
        ),
        device=TestClient(
            listener,
            client=PC,
            headers={**UI, "Authorization": f"Bearer {paired['token']}"},
        ),
    )


def test_fresh_install_is_off_and_the_pc_can_read_it(app, fresh_config):
    pc = TestClient(app, client=PC, headers=UI)

    resp = pc.get(FEATURE)
    assert resp.status_code == 200
    assert resp.json() == {"enabled": False}
    assert resp.headers["cache-control"] == "no-store"
    # Every other device route still refuses while the switch is off.
    assert pc.get("/api/devices/status").status_code == 403
    assert not fresh_config.exists()
    assert not app.state.devices.listening


@pytest.mark.parametrize("enabled", [False, True])
def test_only_the_pc_reads_or_sets_the_switch(app, enabled):
    GaiaConfig.save_key("device_pairing", enabled)
    clients = _clients(app)

    for name in ("tunnel", "device"):
        client = getattr(clients, name)
        for method in ("GET", "POST", "DELETE"):
            assert client.request(method, FEATURE).status_code == 403, (name, method)
    assert GaiaConfig.load().device_pairing is enabled
    assert app.state.devices.paired_ids()
    assert clients.pc.get(FEATURE).json() == {"enabled": enabled}


def test_the_pc_turns_it_on_and_off_without_a_restart(app):
    pc = TestClient(app, client=PC, headers=UI)

    resp = pc.post(FEATURE)
    assert resp.status_code == 200 and resp.json() == {"enabled": True}
    assert GaiaConfig.load().device_pairing is True
    assert pc.get(FEATURE).json() == {"enabled": True}
    status = pc.get("/api/devices/status")
    assert status.status_code == 200 and status.json()["listening"] is False

    resp = pc.delete(FEATURE)
    assert resp.status_code == 200 and resp.json() == {"enabled": False}
    assert GaiaConfig.load().device_pairing is False
    assert pc.get("/api/devices/status").status_code == 403


def test_turning_it_on_opens_no_port_until_connect_is_allowed(app):
    pc = TestClient(app, client=PC, headers=UI)
    pc.post(FEATURE)

    access = app.state.devices
    assert not access.listening
    assert not access.folder.exists()

    # The PC turned connect off earlier: turning the feature on again keeps it off.
    access._open_store().set_setting("listener", "off")
    pc.delete(FEATURE)
    pc.post(FEATURE)
    assert not access.listening
    assert pc.get("/api/devices/status").json()["listening"] is False


def test_turning_it_off_through_the_route_denies_waiting_devices(app):
    GaiaConfig.save_key("device_pairing", True)
    access = app.state.devices
    invite, _ = access.pairing.open()
    allowed = access.redeem(invite, "Phone", "ios", "192.168.1.20")
    access.allow(allowed["device_id"])
    invite, _ = access.pairing.open()
    waiting = access.redeem(invite, "Tablet", "ipados", "192.168.1.21")
    code, _ = access.pairing.open()

    pc = TestClient(app, client=PC, headers=UI)
    assert pc.delete(FEATURE).status_code == 200

    assert [d.id for d in access.devices()] == [allowed["device_id"]]
    assert access.authenticate(waiting["token"]) is None
    assert access.pairing.expires_at() is None
    with pytest.raises(PairingRefused):
        access.redeem(code, "Other", "android", "192.168.1.22")


@pytest.fixture
def served(tmp_path, monkeypatch, fresh_config):
    """A real listener on 127.0.0.1, on its own loop, as the backend runs it."""
    fake_pc(monkeypatch)
    GaiaConfig.save_key("device_pairing", True)
    app = create_app(db_path=":memory:")
    access = DeviceAccess(app, folder=tmp_path / "devices", host="127.0.0.1", port=0)
    app.state.devices = access
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, name="feature-test", daemon=True)
    thread.start()

    def run(coroutine, timeout=30):
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout)

    run(access.start())
    try:
        yield SimpleNamespace(app=app, access=access, run=run, loop=loop)
    finally:
        run(access.shutdown())
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


def test_turning_it_off_stops_serving_and_keeps_pairings(served):
    access, run = served.access, served.run
    port, pin = access.status()["port"], access.open_pairing()["pin"]
    invite = access.open_pairing()["invite"]
    allowed = access.redeem(invite, "Pixel 9", "android", "192.168.1.20")
    access.allow(allowed["device_id"])
    invite = access.open_pairing()["invite"]
    waiting = access.redeem(invite, "iPad", "ipados", "192.168.1.21")
    code = access.open_pairing()["invite"]
    assert access.status()["pairing_open"]

    async def open_request():
        ended = asyncio.Event()
        access.requests.add(allowed["device_id"], asyncio.get_running_loop(), ended)
        return ended

    ended = run(open_request())
    assert call(port, pin, "GET", "/api/sessions", token=allowed["token"])[0] == 200

    GaiaConfig.save_key("device_pairing", False)
    denied = run(access.disable())

    assert denied == [waiting["device_id"]]
    assert run(asyncio.wait_for(ended.wait(), 5)) is True
    assert not access.listening
    assert access.status()["pairing_open"] is False
    with pytest.raises(PairingRefused):
        access.redeem(code, "Other", "android", "192.168.1.22")
    with pytest.raises(OSError):
        call(port, pin, "GET", "/api/sessions", token=allowed["token"])
    assert [d.id for d in access.devices()] == [allowed["device_id"]]

    # Back on: the connect choice was remembered, and the paired phone works again.
    GaiaConfig.save_key("device_pairing", True)
    run(access.resume())
    assert access.listening
    port = access.status()["port"]
    assert call(port, pin, "GET", "/api/sessions", token=allowed["token"])[0] == 200


def test_off_stops_a_waiting_away_route_and_on_restores_it(served, monkeypatch):
    access, run = served.access, served.run
    address = {"value": "100.64.0.9"}
    monkeypatch.setattr(tailnet_module, "tailnet_ipv4", lambda: address["value"])
    run(access.set_route("tailnet", True))
    address["value"] = None  # Tailscale goes down: the route keeps waiting
    route = access.routes.get("tailnet")
    assert (route.on, route.wanted) == (False, True)

    GaiaConfig.save_key("device_pairing", False)
    run(access.disable())
    assert route.wanted is False

    GaiaConfig.save_key("device_pairing", True)
    run(access.resume())
    assert (route.on, route.wanted) == (False, True)
