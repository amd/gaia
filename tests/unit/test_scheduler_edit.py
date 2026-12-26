# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""PATCH /api/schedules/{name}: change when a schedule runs and what it asks (#7428)."""

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.ui.database import ChatDatabase
from gaia.ui.routers.schedules import get_scheduler, router
from gaia.ui.scheduler import Scheduler, _parse_due


async def fake_executor(prompt: str) -> str:
    return f"ran: {prompt}"


@pytest.fixture
def setup():
    db = ChatDatabase(":memory:")
    scheduler = Scheduler(db=db, executor=fake_executor)
    loop = asyncio.new_event_loop()
    loop.run_until_complete(scheduler.start())
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_scheduler] = lambda: scheduler
    yield TestClient(app, client=("127.0.0.1", 50000)), scheduler, db
    loop.run_until_complete(scheduler.shutdown())
    loop.close()
    db.close()


def _create(client, name="report", interval="every 6h", prompt="Summarize"):
    resp = client.post(
        "/api/schedules",
        json={"name": name, "interval": interval, "prompt": prompt, "timezone": "UTC"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_schedule_desktop_permission_is_explicit_and_revocable(setup):
    client, _, db = setup
    body = {"name": "fares", "interval": "every day", "prompt": "Check prices"}
    assert (
        client.post("/api/schedules", json={**body, "allow_desktop": "yes"}).status_code
        == 422
    )
    saved = client.post("/api/schedules", json={**body, "allow_desktop": True})
    assert saved.json()["allow_desktop"] is True
    body.pop("name")
    edited = client.patch("/api/schedules/fares", json=body)
    assert edited.json()["allow_desktop"] is False


@pytest.mark.asyncio
async def test_restored_schedule_only_passes_desktop_grant_to_its_own_runs():
    calls = []

    async def run(prompt, **kwargs):
        calls.append((prompt, kwargs))
        return "done"

    db = ChatDatabase(":memory:")
    first = Scheduler(db, executor=run)
    await first.create_task("fares", "every day", "Check", allow_desktop=True)
    await first.create_task("other", "every day", "Read")
    restored = Scheduler(db, executor=run)
    await restored.start()
    try:
        for name in ("fares", "other"):
            await restored._execute_task(restored._tasks[name], reschedule=False)
        assert calls == [("Check", {"allow_desktop": True}), ("Read", {})]
    finally:
        await restored.shutdown()
        db.close()


def test_edit_changes_schedule_and_prompt_and_keeps_identity(setup):
    client, _, db = setup
    before = _create(client)

    resp = client.patch(
        "/api/schedules/report",
        json={
            "interval": "daily at 9am",
            "prompt": "Write the brief",
            "timezone": "UTC",
        },
    )

    assert resp.status_code == 200, resp.text
    after = resp.json()
    assert after["id"] == before["id"]
    assert after["name"] == "report"
    assert after["prompt"] == "Write the brief"
    assert after["interval_seconds"] == 86400
    assert json.loads(after["schedule_config"])["time_of_day"] == "09:00"
    assert after["description_parts"]["kind"] == "daily"
    assert after["next_run_at"].endswith("09:00:00+00:00")
    # Persisted, so a restart reads the edit back.
    row = next(r for r in db.list_scheduled_tasks() if r["id"] == before["id"])
    assert row["prompt"] == "Write the brief"
    assert row["interval_seconds"] == 86400
    assert row["next_run_at"] == after["next_run_at"]


def _pretend_next_run_is_in_an_hour(scheduler, name="report"):
    """Leave the task halfway through its wait, as it is some time after it was made."""
    task = scheduler._tasks[name]
    task.next_run_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    scheduler._db_update_task(task)
    return task.next_run_at


def test_editing_only_the_prompt_keeps_the_next_run_time(setup):
    client, scheduler, db = setup
    before = _create(client)
    waiting = _pretend_next_run_is_in_an_hour(scheduler)

    after = client.patch(
        "/api/schedules/report",
        json={"interval": "every 6h", "prompt": "Write the brief", "timezone": "UTC"},
    ).json()

    assert after["prompt"] == "Write the brief"
    assert after["next_run_at"] == waiting
    row = next(r for r in db.list_scheduled_tasks() if r["id"] == before["id"])
    assert row["next_run_at"] == waiting


def test_rewording_the_same_schedule_keeps_the_next_run_time(setup):
    client, scheduler, _ = setup
    _create(client)
    waiting = _pretend_next_run_is_in_an_hour(scheduler)

    after = client.patch(
        "/api/schedules/report",
        json={"interval": "every 6 hours", "prompt": "P", "timezone": "UTC"},
    ).json()

    assert after["next_run_at"] == waiting


def test_changing_the_interval_restarts_the_wait(setup):
    client, scheduler, _ = setup
    _create(client)
    waiting = _pretend_next_run_is_in_an_hour(scheduler)

    after = client.patch(
        "/api/schedules/report",
        json={"interval": "every 2h", "prompt": "P", "timezone": "UTC"},
    ).json()

    next_run = datetime.fromisoformat(after["next_run_at"])
    assert after["next_run_at"] != waiting
    assert next_run - datetime.now(timezone.utc) > timedelta(hours=1, minutes=59)


def test_changing_only_the_time_zone_of_a_daily_schedule_moves_the_next_run(setup):
    client, scheduler, _ = setup
    client.post(
        "/api/schedules",
        json={
            "name": "report",
            "interval": "daily at 9am",
            "prompt": "P",
            "timezone": "UTC",
        },
    )
    utc_run = scheduler._tasks["report"].next_run_at

    after = client.patch(
        "/api/schedules/report",
        json={
            "interval": "daily at 9am",
            "prompt": "P",
            "timezone": "Pacific/Auckland",
        },
    ).json()

    assert after["next_run_at"] != utc_run


def test_edit_keeps_a_paused_schedule_paused(setup):
    client, _, _ = setup
    _create(client)
    client.put("/api/schedules/report", json={"status": "paused"})

    after = client.patch(
        "/api/schedules/report", json={"interval": "every 2h", "prompt": "P"}
    ).json()

    assert after["status"] == "paused"
    assert after["next_run_at"] is None
    assert after["interval_seconds"] == 7200


def test_edit_restarts_the_timer_of_an_active_schedule(setup):
    client, scheduler, _ = setup
    _create(client)
    old_timer = scheduler._tasks["report"]._timer_task

    client.patch("/api/schedules/report", json={"interval": "every 2h", "prompt": "P"})

    task = scheduler._tasks["report"]
    assert old_timer is not None and old_timer.done()
    assert task._timer_task is not None and task._timer_task is not old_timer


def test_edit_rejects_a_schedule_it_cannot_read(setup):
    client, _, _ = setup
    _create(client)

    resp = client.patch(
        "/api/schedules/report", json={"interval": "whenever", "prompt": "P"}
    )

    assert resp.status_code == 400
    assert client.get("/api/schedules/report").json()["interval_seconds"] == 21600


def test_edit_rejects_an_empty_prompt(setup):
    client, _, _ = setup
    _create(client)

    resp = client.patch(
        "/api/schedules/report", json={"interval": "every 2h", "prompt": "   "}
    )

    assert resp.status_code == 400
    assert "prompt is empty" in resp.json()["detail"]


def test_edit_refuses_while_a_run_is_in_flight(setup):
    client, scheduler, _ = setup
    _create(client)
    scheduler._tasks["report"]._executing = True
    try:
        resp = client.patch(
            "/api/schedules/report", json={"interval": "every 2h", "prompt": "P"}
        )
        assert resp.status_code == 400
        assert "running now" in resp.json()["detail"]
    finally:
        scheduler._tasks["report"]._executing = False


def test_an_edit_on_one_server_reaches_another_sharing_the_database():
    async def scenario():
        db = ChatDatabase(":memory:")
        ran: list[str] = []

        async def recording_executor(prompt: str) -> str:
            ran.append(prompt)
            return "done"

        here = Scheduler(db=db, executor=recording_executor)
        there = Scheduler(db=db, executor=recording_executor)
        await here.start()
        await here.create_task("report", "every 6h", "Old prompt", tz="UTC")
        await there.start()
        stale = there._tasks["report"]
        try:
            await here.edit_task("report", interval="every 2h", prompt="New prompt")

            # The stale claim loses, and the losing server picks up the edit.
            await there._take_due_run(stale, _parse_due(stale))
            assert ran == []
            assert stale.prompt == "New prompt"
            assert stale.interval_seconds == 7200

            await there._take_due_run(stale, _parse_due(stale))
            assert ran == ["New prompt"]
        finally:
            await here.shutdown()
            await there.shutdown()
            db.close()

    asyncio.run(scenario())


def test_edit_unknown_schedule_is_404(setup):
    client, _, _ = setup
    resp = client.patch(
        "/api/schedules/ghost", json={"interval": "every 2h", "prompt": "P"}
    )
    assert resp.status_code == 404
