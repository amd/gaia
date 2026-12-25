# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""What each paired device changed on the PC, and who may read it."""

from __future__ import annotations

import logging
import tempfile
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from gaia.config import GaiaConfig
from gaia.security import audit_logger
from gaia.ui import session_environment
from gaia.ui.devices import DEVICE_CHANGES_KEPT
from gaia.ui.devices.access import DeviceAccess
from gaia.ui.devices.changes import record_device_change
from gaia.ui.devices.listener import DeviceGate
from gaia.ui.routers import sessions as sessions_router
from gaia.ui.security import (
    DEVICE_SCOPE_KEY,
    LAN_LISTENER,
    LISTENER_SCOPE_KEY,
    DevicePrincipal,
    ListenerScopeMiddleware,
)
from gaia.ui.server import create_app

pytestmark = pytest.mark.allow_network  # TestClient only; nothing leaves the machine

PC = ("127.0.0.1", 50000)
DAY = 86400


class _Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def paired(tmp_path):
    GaiaConfig.save_key("device_pairing", True)
    app = create_app(db_path=":memory:")
    clock = _Clock()
    access = DeviceAccess(app, folder=tmp_path / "devices", clock=clock)
    app.state.devices = access
    tokens = {}
    for name in ("Phone", "Tablet"):
        invite, _ = access.pairing.open()
        device = access.redeem(invite, name, "ios", "192.168.1.20")
        access.allow(device["device_id"])
        tokens[name] = (device["device_id"], device["token"])

    tunnel = app.state.tunnel
    tunnel._url, tunnel._token = "https://fake.ngrok-free.app", str(uuid.uuid4())

    class _Running:
        def poll(self):
            return None

    tunnel._process = _Running()
    listener = ListenerScopeMiddleware(DeviceGate(app, access, allow_loopback=True))
    clients = {
        "pc": TestClient(app, client=PC),
        "tunnel": TestClient(
            app,
            client=PC,
            headers={
                "X-Forwarded-For": "203.0.113.7",
                "Authorization": f"Bearer {tunnel._token}",
            },
        ),
        "phone": TestClient(
            listener,
            client=PC,
            headers={"Authorization": f"Bearer {tokens['Phone'][1]}"},
        ),
    }
    return app, clock, clients, tokens["Phone"][0], tokens["Tablet"][0]


@pytest.fixture
def home_folder(monkeypatch):
    """A folder in the test's home, where a paired device may pick."""
    # No daemon in unit tests: the new chat's folders are checked in-process.
    monkeypatch.setattr(session_environment, "relayed", lambda _session: False)
    path = Path(tempfile.mkdtemp(dir=Path.home())) / "project"
    path.mkdir()
    return path


@pytest.fixture
def audit_lines():
    lines = []

    class _Capture(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    handler, level = _Capture(), audit_logger.level
    audit_logger.addHandler(handler)
    audit_logger.setLevel(logging.INFO)
    yield lines
    audit_logger.removeHandler(handler)
    audit_logger.setLevel(level)


def _as(app, caller, device_id=None):
    """A request from *caller*: the PC, or the allowed device *device_id*."""
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [],
        "client": PC,
        "app": app,
    }
    if caller in ("device", "pending"):
        scope[LISTENER_SCOPE_KEY] = LAN_LISTENER
        scope[DEVICE_SCOPE_KEY] = DevicePrincipal(device_id, caller == "device")
    elif caller == "tunnel":
        scope["headers"] = [(b"x-forwarded-for", b"203.0.113.7")]
    return Request(scope)


def test_device_reads_only_its_own_changes_and_tunnel_is_refused(paired):
    app, _, clients, phone, tablet = paired
    record_device_change(_as(app, "device", phone), "deviceRemoved", device="X")
    record_device_change(_as(app, "device", tablet), "pairingClosed")
    record_device_change(_as(app, "pc"), "deviceRemoved", device="Z")

    own = clients["phone"].get(f"/api/devices/{phone}/changes")
    assert own.status_code == 200
    assert own.json()["total"] == 1
    assert own.json()["changes"][0]["kind"] == "deviceRemoved"
    assert own.json()["changes"][0]["params"] == {"device": "X"}

    assert clients["phone"].get(f"/api/devices/{tablet}/changes").status_code == 403
    assert clients["tunnel"].get(f"/api/devices/{phone}/changes").status_code == 403

    pc = clients["pc"].get(f"/api/devices/{tablet}/changes").json()
    assert [c["kind"] for c in pc["changes"]] == ["pairingClosed"]
    counts = {
        d["id"]: d["changes_count"]
        for d in clients["pc"].get("/api/devices").json()["devices"]
    }
    assert counts == {phone: 1, tablet: 1}


def test_cap_and_retention_after_removal(paired):
    app, clock, clients, phone, _ = paired
    for i in range(DEVICE_CHANGES_KEPT + 5):
        record_device_change(_as(app, "device", phone), "deviceRemoved", device=f"s{i}")

    page = clients["pc"].get(f"/api/devices/{phone}/changes?limit=200").json()
    assert page["total"] == DEVICE_CHANGES_KEPT
    assert page["changes"][0]["params"]["device"] == f"s{DEVICE_CHANGES_KEPT + 4}"
    assert page["changes"][-1]["params"]["device"] == "s5"
    assert (
        clients["pc"].get(f"/api/devices/{phone}/changes?limit=201").status_code == 422
    )

    removed = clients["pc"].delete(f"/api/devices/{phone}")
    assert removed.json() == {"changes_count": DEVICE_CHANGES_KEPT}

    clock.now += 89 * DAY
    kept = clients["pc"].get(f"/api/devices/{phone}/changes").json()
    assert kept["total"] == DEVICE_CHANGES_KEPT
    clock.now += 2 * DAY
    assert clients["pc"].get(f"/api/devices/{phone}/changes").json()["total"] == 0


def test_retention_clock_starts_when_the_device_is_unpaired(paired):
    """Not when the list is next read: nobody reads it for 91 days here."""
    app, clock, clients, phone, tablet = paired
    record_device_change(_as(app, "device", phone), "pairingClosed")
    record_device_change(_as(app, "device", tablet), "pairingClosed")
    app.state.devices.revoke(phone)
    clock.now += 91 * DAY
    assert clients["pc"].get(f"/api/devices/{phone}/changes").json()["total"] == 0
    # The tablet idled past 90 days, so its clock only starts now.
    assert clients["pc"].get(f"/api/devices/{tablet}/changes").json()["total"] == 1


def test_a_secret_never_lands_in_a_change_row(paired):
    app, _, _, phone, _ = paired
    key = "fw_live_secret_value"
    for name in ("key", "apiKey", "TOKEN", "client_secret", "passwordHint", "bearer"):
        with pytest.raises(ValueError, match="never a key"):
            record_device_change(
                _as(app, "device", phone), "deviceRemoved", **{name: key}
            )
    with pytest.raises(ValueError):
        record_device_change(_as(app, "device", phone), "x", nested={"key": key})
    rows = app.state.db._conn.execute("SELECT * FROM device_changes").fetchall()
    assert rows == []


def test_a_device_closing_pairing_or_unpairing_another_is_listed(paired):
    """Each is audited and listed under the device that did it; the PC's own isn't."""
    app, _, clients, phone, tablet = paired
    ui = {"X-Gaia-UI": "1"}
    assert (
        clients["phone"].delete("/api/devices/pairing", headers=ui).status_code == 200
    )
    removed = clients["phone"].delete(f"/api/devices/{tablet}", headers=ui)
    assert removed.status_code == 200, removed.text
    assert clients["pc"].delete("/api/devices/pairing", headers=ui).status_code == 200

    changes = clients["pc"].get(f"/api/devices/{phone}/changes").json()["changes"]
    assert [(c["kind"], c["params"]) for c in changes] == [
        ("deviceRemoved", {"device_id": tablet, "device": "Tablet"}),
        ("pairingClosed", {}),
    ]
    listed = {d["id"] for d in clients["pc"].get("/api/devices").json()["devices"]}
    assert listed == {phone}


def test_a_device_never_opens_pairing_or_allows_a_device(paired):
    _, _, clients, phone, _ = paired
    ui = {"X-Gaia-UI": "1"}
    assert clients["phone"].post("/api/devices/pairing", headers=ui).status_code == 403
    assert (
        clients["phone"].post(f"/api/devices/{phone}/allow", headers=ui).status_code
        == 403
    )
    assert (
        clients["phone"].post("/api/devices/routes/tailnet", headers=ui).status_code
        == 403
    )


def _removed(app):
    rows = app.state.db._conn.execute(
        "SELECT device_id, removed_at FROM device_changes"
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def test_an_unreadable_paired_list_starts_no_retention_clock(paired, tmp_path):
    app, clock, clients, phone, tablet = paired
    record_device_change(_as(app, "device", phone), "pairingClosed")
    record_device_change(_as(app, "device", tablet), "pairingClosed")

    access = app.state.devices
    access._store.close()
    access._store = None
    for extra in ("paired.db-wal", "paired.db-shm"):
        (tmp_path / "devices" / extra).unlink(missing_ok=True)
    (tmp_path / "devices" / "paired.db").write_bytes(b"not a database " * 100)

    assert clients["pc"].get("/api/devices").json() == {"devices": []}
    assert clients["pc"].get(f"/api/devices/{phone}/changes").status_code == 200
    record_device_change(_as(app, "device", phone), "pairingClosed")
    assert _removed(app) == {phone: None, tablet: None}


def test_an_unpaired_device_still_gets_its_retention_clock(paired):
    app, clock, clients, phone, tablet = paired
    record_device_change(_as(app, "device", phone), "pairingClosed")
    record_device_change(_as(app, "device", tablet), "pairingClosed")

    assert app.state.devices._store.revoke(tablet)
    clients["pc"].get("/api/devices")
    assert _removed(app) == {phone: None, tablet: clock.now}


def test_a_folder_a_phone_gives_a_new_chat_is_listed_by_name(paired, home_folder):
    app, _, clients, phone, _ = paired
    ui = {"X-Gaia-UI": "1"}
    body = {"folders": [str(home_folder)]}
    assert clients["pc"].post("/api/sessions", json=body, headers=ui).status_code == 200
    assert app.state.db.device_changes(phone, 20)[1] == 0

    created = clients["phone"].post("/api/sessions", json=body, headers=ui)
    assert created.status_code == 200, created.text

    changes, _ = app.state.db.device_changes(phone, 20)
    assert [(c["kind"], c["params"]) for c in changes] == [
        ("folderAdded", {"folder": "project"})
    ]


def test_a_folder_refused_at_create_leaves_no_change(paired, home_folder):
    app, _, clients, phone, _ = paired
    body = {"folders": [str(home_folder), str(home_folder.parent / "nope")]}
    refused = clients["phone"].post(
        "/api/sessions", json=body, headers={"X-Gaia-UI": "1"}
    )
    assert refused.status_code == 400
    assert app.state.db.device_changes(phone, 20)[1] == 0


def test_a_grant_that_fails_partway_is_audited_but_not_listed(
    paired, home_folder, audit_lines, monkeypatch
):
    app, _, clients, phone, _ = paired
    other = home_folder.parent / "taxes"
    other.mkdir()
    grant = session_environment.grant_folder

    def refuse_the_second(db, session_id, folder):
        if folder == str(other):
            raise session_environment.EnvironmentChangeError("refused")
        return grant(db, session_id, folder)

    monkeypatch.setattr(session_environment, "grant_folder", refuse_the_second)
    refused = clients["phone"].post(
        "/api/sessions",
        json={"folders": [str(home_folder), str(other)]},
        headers={"X-Gaia-UI": "1"},
    )
    assert refused.status_code == 400
    assert any(f"folder {home_folder} given to chat" in line for line in audit_lines)
    assert app.state.db.device_changes(phone, 20)[1] == 0


def test_a_new_chat_folder_is_named_by_where_it_resolves(paired, home_folder):
    app, _, clients, phone, _ = paired
    (home_folder / "sub").mkdir()
    created = clients["phone"].post(
        "/api/sessions",
        json={"folders": [str(home_folder / "sub" / "..")]},
        headers={"X-Gaia-UI": "1"},
    )
    assert created.status_code == 200, created.text
    changes, _ = app.state.db.device_changes(phone, 20)
    assert [c["params"] for c in changes] == [{"folder": "project"}]


def test_a_new_chat_that_fails_to_answer_leaves_no_change(
    paired, home_folder, monkeypatch
):
    app, _, clients, phone, _ = paired

    async def broken(_db, _session):
        raise RuntimeError("no response")

    monkeypatch.setattr(sessions_router, "_session_response", broken)
    failed = clients["phone"].post(
        "/api/sessions",
        json={"folders": [str(home_folder)]},
        headers={"X-Gaia-UI": "1"},
    )
    assert failed.status_code == 500
    assert app.state.db.device_changes(phone, 20)[1] == 0
