# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The Agent UI's accounts API: lock screen, switcher, management (#10108)."""

import pytest

pytest.importorskip("fastapi")

from starlette.testclient import TestClient  # noqa: E402

from gaia import home  # noqa: E402
from gaia.accounts import registry  # noqa: E402


def _client(account_id, monkeypatch):
    from gaia.ui.server import create_app

    monkeypatch.setenv(home.ACCOUNT_ENV, account_id)
    # From this PC: adding, opening and removing accounts refuse mobile access.
    return TestClient(create_app(db_path=":memory:"), client=("127.0.0.1", 50000))


def test_without_accounts_the_switcher_is_hidden(machine, monkeypatch):
    from gaia.ui.server import create_app

    client = TestClient(create_app(db_path=":memory:"))
    assert client.get("/api/accounts").json() == {
        "enabled": False,
        "current_id": None,
        "accounts": [],
    }


def test_a_locked_account_answers_only_its_lock_screen(accounts, monkeypatch):
    client = _client(accounts["admin"], monkeypatch)
    me = client.get("/api/accounts/me").json()
    assert me["locked"] is True and me["role"] == "admin"
    refused = client.get("/api/sessions")
    assert refused.status_code == 423
    assert refused.json()["code"] == "account_locked"
    listed = client.get("/api/accounts").json()
    assert [a["name"] for a in listed["accounts"]] == ["Me", "Sam"]
    assert all("restrictions" not in a and "lock" not in a for a in listed["accounts"])

    assert (
        client.post("/api/accounts/unlock", json={"secret": "0000"}).status_code == 403
    )
    assert (
        client.post("/api/accounts/unlock", json={"secret": "1234"}).status_code == 200
    )
    assert client.get("/api/sessions").status_code == 200
    client.post("/api/accounts/lock")
    assert client.get("/api/sessions").status_code == 423


def _tunnel_on(client, token="tunnel-secret"):
    tunnel = client.app.state.tunnel
    tunnel._url, tunnel._token = "https://t.ngrok-free.app", token
    tunnel._process = type("P", (), {"poll": lambda self: None})()


@pytest.mark.parametrize(
    "header", ["X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto"]
)
@pytest.mark.parametrize("tunnel_on", [False, True])
def test_a_forwarded_header_does_not_open_a_locked_account(
    accounts, monkeypatch, header, tunnel_on
):
    # Anyone at the PC can send these headers with the app token every
    # window carries; they must not pass for mobile access.
    client = _client(accounts["admin"], monkeypatch)
    if tunnel_on:
        _tunnel_on(client)
    assert client.get("/api/sessions", headers={header: "x"}).status_code == 423
    assert (
        client.patch(
            f"/api/accounts/{accounts['guest']}",
            headers={header: "x"},
            json={"restrictions": {"internet": True}},
        ).status_code
        == 423
    )


def test_mobile_access_is_not_held_by_the_pcs_lock(accounts, monkeypatch):
    client = _client(accounts["admin"], monkeypatch)
    _tunnel_on(client)
    phone = TestClient(client.app, client=("127.0.0.1", 50001))
    phone.headers.pop("authorization", None)
    phone.headers.update(
        {"x-forwarded-for": "203.0.113.7", "authorization": "Bearer tunnel-secret"}
    )
    assert phone.get("/api/sessions").status_code == 200
    assert client.get("/api/sessions").status_code == 423


def test_a_locked_account_shows_no_settings_details(accounts, monkeypatch):
    client = _client(accounts["admin"], monkeypatch)
    refused = client.get("/api/accounts?details=true")
    assert refused.status_code == 423
    assert refused.json()["code"] == "account_locked"
    client.post("/api/accounts/unlock", json={"secret": "1234"})
    rows = client.get("/api/accounts?details=true").json()["accounts"]
    assert all("storage_bytes" in row for row in rows)


def test_the_switcher_does_not_hold_up_other_requests(accounts, monkeypatch):
    """Other accounts' status is asked off the event loop (chats keep streaming)."""
    import asyncio
    import time
    from types import SimpleNamespace

    from gaia.ui.account_session import AccountSession
    from gaia.ui.routers import accounts as accounts_router

    def slow_status(account_id):
        time.sleep(0.4)
        return {"running": True, "busy": False, "needs_approval": 0, "reminders": 0}

    monkeypatch.setattr(accounts_router, "_sibling_status", slow_status)
    session = AccountSession(accounts["guest"])
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(account_session=session))
    )

    async def scenario():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1

        task = asyncio.create_task(ticker())
        listed = await accounts_router.list_accounts(request)
        task.cancel()
        return ticks, listed

    ticks, listed = asyncio.run(scenario())
    assert ticks >= 10, f"the event loop stalled while the switcher loaded ({ticks})"
    admin_row = next(a for a in listed["accounts"] if a["id"] == accounts["admin"])
    assert admin_row["status"]["running"] is True


def test_restricting_a_removed_account_answers_not_found(accounts, monkeypatch):
    client = _client(accounts["admin"], monkeypatch)
    client.post("/api/accounts/unlock", json={"secret": "1234"})
    r = client.patch(
        "/api/accounts/nosuchaccount1", json={"restrictions": {"internet": False}}
    )
    assert r.status_code == 404, r.text


def test_idle_time_locks_the_account(accounts):
    from gaia.ui.account_session import AccountSession

    now = [0.0]
    session = AccountSession(accounts["admin"], clock=lambda: now[0])
    session.unlock("1234")
    assert not session.is_locked()
    now[0] += registry.DEFAULT_IDLE_LOCK_MINUTES * 60 + 1
    assert session.is_locked()


def test_a_guest_is_refused_machine_settings_on_the_server(accounts, monkeypatch):
    client = _client(accounts["guest"], monkeypatch)
    r = client.post("/api/setup/models/remove", json={"model": "x"})
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "admin_only"
    r = client.post("/api/accounts", json={"name": "Kim"})
    assert r.status_code == 403
    assert client.get("/api/accounts?details=true").status_code == 403


def test_a_guest_meets_its_restrictions_with_the_reason(accounts, monkeypatch):
    registry.update(
        accounts["admin"],
        accounts["guest"],
        restrictions=registry.Restrictions(connectors=False),
    )
    client = _client(accounts["guest"], monkeypatch)
    r = client.post("/api/connectors/mcp-tavily/enable")
    assert r.status_code == 403
    detail = r.json()["detail"]
    assert detail["code"] == "account_restricted"
    assert detail["restriction"] == "connectors"
    assert "Your administrator turned this off" in detail["message"]
    r = client.put("/api/chat/permissions", json={"mode": "full_access"})
    assert r.status_code == 403
    assert r.json()["detail"]["restriction"] == "full_access"


def test_the_administrator_adds_and_manages_guests(accounts, monkeypatch):
    client = _client(accounts["admin"], monkeypatch)
    client.post("/api/accounts/unlock", json={"secret": "1234"})
    r = client.post(
        "/api/accounts",
        json={
            "name": "Kim",
            "color": "#2b8a3e",
            "restrictions": {"internet": False},
            "copy_preferences_from": accounts["admin"],
        },
    )
    assert r.status_code == 200, r.text
    kim = r.json()["account"]
    assert kim["role"] == "guest"
    rows = client.get("/api/accounts?details=true").json()["accounts"]
    row = next(a for a in rows if a["id"] == kim["id"])
    assert row["restrictions"]["internet"] is False and "storage_bytes" in row

    r = client.patch(
        f"/api/accounts/{kim['id']}", json={"restrictions": {"cloud_models": False}}
    )
    assert r.status_code == 200
    kim_now = registry.require().get(kim["id"])
    assert kim_now.restrictions.cloud_models is False
    assert kim_now.restrictions.internet is False

    r = client.post(f"/api/accounts/{kim['id']}/remove", json={"confirm_name": "kim"})
    assert r.status_code == 422
    r = client.post(f"/api/accounts/{kim['id']}/remove", json={"confirm_name": "Kim"})
    assert r.status_code == 200
    assert not home.account_home(kim["id"]).exists()


def test_the_first_guest_asks_the_administrator_to_set_a_lock(machine, monkeypatch):
    from gaia.accounts import migrate

    admin_id = migrate.ensure_accounts()
    client = _client(admin_id, monkeypatch)
    assert client.post("/api/accounts", json={"name": "Kim"}).status_code == 409
    r = client.post(
        "/api/accounts",
        json={"name": "Kim", "admin_lock": {"kind": "pin", "secret": "4321"}},
    )
    assert r.status_code == 200
    assert registry.require().admin().has_lock


def test_opening_another_account_locks_this_one(accounts, monkeypatch):
    from gaia.accounts import backends

    monkeypatch.setattr(backends, "ensure_backend", lambda account_id: 45678)
    client = _client(accounts["admin"], monkeypatch)
    client.post("/api/accounts/unlock", json={"secret": "1234"})
    r = client.post(f"/api/accounts/open/{accounts['guest']}")
    assert r.status_code == 200
    assert r.json()["port"] == 45678
    assert registry.require().last_account_id == accounts["guest"]
    assert client.get("/api/sessions").status_code == 423


def test_status_carries_counts_never_content(accounts, monkeypatch):
    client = _client(accounts["guest"], monkeypatch)
    status = client.get("/api/accounts/me/status").json()
    assert set(status) == {"busy", "needs_approval", "reminders"}
