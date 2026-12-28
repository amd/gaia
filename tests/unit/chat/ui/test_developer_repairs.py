# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Only the local authenticated UI can control developer workflows."""

import json
import sys
import threading
import time

import psutil
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gaia.engineering.isolation import Workers
from gaia.engineering.preview import Preview
from gaia.ui.api_token import load_or_create_secret_file
from gaia.ui.routers import developer as api

BASE = "/api/developer"
HEADER = {"X-Gaia-UI": "1"}
KEY = "a" * 32
REVISION = "b" * 40


@pytest.fixture
def private(tmp_path, monkeypatch):
    root = tmp_path / "private"
    monkeypatch.setenv("GAIA_ENGINEERING_HOME", str(root))
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setattr(api.developer_mode, "saved_coder", lambda: "gaia")
    monkeypatch.setattr(
        api.developer_mode,
        "saved_coder_model",
        lambda: api.developer_mode.RECOMMENDED_MODEL,
    )
    monkeypatch.setattr(
        api.preflight, "readiness", lambda check_github=False: {"checked": check_github}
    )
    return root


@pytest.fixture
def client(private):
    app = FastAPI()
    app.state.developer_preview = Preview(load_or_create_secret_file)
    app.state.developer_workers = Workers(keep_previews=True)
    app.include_router(api.router)
    with TestClient(app, client=("127.0.0.1", 15321), headers=HEADER) as local:
        yield local
    app.state.developer_workers.close()


def test_every_route_requires_mode_header_and_local_computer(
    client, private, monkeypatch
):
    for route in api.router.routes:
        path = route.path.format(key=KEY, scene="chat-light", kind="tests")
        method = next(iter(route.methods))
        assert (
            client.request(method, path, headers={"X-Gaia-UI": "0"}).status_code == 403
        )
        assert (
            client.request(
                method, path, headers={"X-Forwarded-For": "192.0.2.1"}
            ).status_code
            == 403
        )
        monkeypatch.setenv("GAIA_DEVELOPER_MODE", "0")
        assert client.request(method, path).status_code == 403
        monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    assert not private.exists()


def test_safe_repair_diagnostics_are_selected_by_the_host():
    from gaia.ui.routers.developer import _public_status

    fields = dict(status="failed", error="private-diagnostic")
    for kind in (
        "limit",
        "timeout",
        "source_or_privacy",
        "no_changes",
        "private-message",
    ):
        status = _public_status(dict(fields, failure_kind=kind))
        assert "private-" not in str(status)
        assert status.get("reason") == (None if kind == "private-message" else kind)


def test_settings_status_no_network_and_feedback_is_never_returned_or_stored(
    client, private
):
    response = client.get(BASE + "/status")
    assert response.json()["readiness"] == {"checked": False}
    assert response.headers["cache-control"] == "no-store"
    assert not response.json()["proposals"]["enabled"]
    assert client.post(BASE + "/doctor").json()["checked"] is True
    message = "mail search hung for my customer PrivateX-2326 at name@example.invalid"
    result = client.post(BASE + "/feedback", json={"text": message}).json()
    assert result["code"] == "mail-search/timeout"
    assert "PrivateX-2326" not in str(result)
    bad = client.post(BASE + "/feedback", json={"text": message, "task": message})
    assert bad.status_code == 422 and "PrivateX-2326" not in bad.text
    assert client.get(BASE + "/status").json()["findings"] == [dict(result, count=1)]
    assert not any("PrivateX-2326" in p.read_text() for p in private.rglob("*.json"))
    code = result["code"]
    assert client.post(BASE + "/dismiss", json={"code": code}).status_code == 200
    assert not client.get(BASE + "/status").json()["findings"]
    assert (
        client.post(
            BASE + "/repair", json={"code": code, "allow_code": False}
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    ("problem", "code"),
    [
        ("my inbox showed a result twice", "inbox/duplicate"),
        ("the repair preview helper stays alive when I close it", "preview/cleanup"),
    ],
)
def test_only_a_known_reproduction_can_be_scheduled(client, monkeypatch, problem, code):
    calls = []

    def start(self, event, coder, model, *, run_tests):
        calls.append((event.task(), coder, model, run_tests))
        return dict(fix_id=KEY)

    monkeypatch.setattr(api.Repairs, "start", start)
    problem = "private-token-733 " + problem
    scope = client.post(BASE + "/feedback", json={"text": problem}).json()
    assert scope["code"] == code
    assert (
        client.post(
            BASE + "/repair", json={"code": scope["code"], "allow_code": "yes"}
        ).status_code
        == 422
    )
    assert not calls
    assert client.post(
        BASE + "/repair", json={"code": scope["code"], "allow_code": True}
    ).json() == dict(fix_id=KEY)
    assert calls == [
        (scope["task"], "gaia", api.developer_mode.RECOMMENDED_MODEL, True)
    ]
    assert "private-token-733" not in str(calls)
    assert client.post(BASE + "/proposals", json={"enabled": True}).json()["enabled"]
    assert not client.post(BASE + "/proposals", json={"enabled": False}).json()[
        "enabled"
    ]


@pytest.mark.parametrize("grant", [False, 1, "True", None])
def test_no_execution_without_an_explicit_true(client, grant):
    assert (
        client.post(
            BASE + "/self-test", json=dict(suite="quick", allow_code=grant)
        ).status_code
        == 422
    )
    for op in ("preview", "verify", "correct"):
        assert (
            client.post(
                f"{BASE}/repairs/{KEY}/{op}",
                json=dict(revision=REVISION, allow_code=grant),
            ).status_code
            == 422
        )


def test_reconcile_uses_only_the_pending_job_id(client, monkeypatch):
    job = api._public_status(
        dict(
            status="publishing",
            checks=["stale"],
            verification_version=0,
            commit="private-id",
        )
    )
    assert job == dict(
        status="publishing", needs_reconciliation=True, checks=[], scenes=[]
    )

    def find(repairs, key):
        assert key == KEY
        return dict(
            status="published",
            pr="https://github.com/amd/gaia/pull/123",
            commit="private-id",
        )

    monkeypatch.setattr(api.publication, "reconcile", find)
    response = client.post(f"{BASE}/repairs/{KEY}/reconcile", json={})
    assert response.status_code == 200 and response.json() == dict(
        status="published", pr="https://github.com/amd/gaia/pull/123"
    )


def test_correct_requires_separate_model_and_test_consent(client, monkeypatch):
    calls = []

    def correct(self, key, revision, *, started):
        calls.append((key, revision))
        started(dict(status="running", attempts=2, error="private-marker"))

    monkeypatch.setattr(api.Repairs, "correct", correct)
    path = f"{BASE}/repairs/{KEY}/correct"
    grant = dict(revision=REVISION, allow_code=True, confirmation="CORRECT")
    for change in (
        {"confirmation": "TEST"},
        {"allow_code": 1},
        {"task": "private-marker"},
    ):
        denied = client.post(path, json={**grant, **change})
        assert denied.status_code == 422 and "private-marker" not in denied.text
    assert not calls
    accepted = client.post(path, json=grant)
    assert accepted.status_code == 202
    assert accepted.json() == dict(status="running", attempts=2)
    assert calls == [(KEY, REVISION)]


def test_verification_responds_after_the_claim_and_before_test_completion(
    client, monkeypatch
):
    release = threading.Event()
    done = threading.Event()

    def run(repairs, key, revision, *, started):
        if revision != REVISION:
            raise ValueError("private-diagnostic")
        started(dict(status="checking", revision=revision))
        release.wait(8)
        done.set()

    monkeypatch.setattr(api.checks, "verify", run)
    path = f"{BASE}/repairs/{KEY}/verify"
    try:
        rejected = client.post(path, json=dict(revision="c" * 40, allow_code=True))
        assert rejected.status_code == 422 and "private-diagnostic" not in rejected.text
        accepted = client.post(path, json=dict(revision=REVISION, allow_code=True))
        assert accepted.status_code == 202
        assert accepted.json() == dict(status="checking", revision=REVISION)
        assert not done.is_set()
    finally:
        release.set()
    assert done.wait(5)


@pytest.mark.parametrize("phase", ["tests", "fetch", "repair"])
def test_host_shutdown_reaps_workers_during_an_active_child(
    client, tmp_path, monkeypatch, phase
):
    from gaia.engineering import coder, repository
    from gaia.engineering.isolation import isolated_profile

    marker = tmp_path / "child"
    command = [
        sys.executable,
        "-I",
        "-c",
        "import os,sys,time,pathlib;pathlib.Path(sys.argv[1]).write_text(str(os.getpid()));time.sleep(50)",
        str(marker),
    ]

    def check(self, record):
        with isolated_profile() as env:
            if phase == "fetch":
                repository._run_git(command, env, timeout=40, raw=False)
            else:
                api.checks.run(command, tmp_path, env, timeout=40)

    def edit(*args, require_grant, **kwargs):
        with isolated_profile() as env:
            return coder._run_coder(
                command,
                env=env,
                cwd=tmp_path,
                timeout=40,
                input="",
                require=require_grant,
            )

    workers = client.app.state.developer_workers
    if phase == "repair":
        monkeypatch.setattr(coder, "start_fix", edit)
        item = client.post(
            BASE + "/feedback", json={"text": "Inbox duplicates a thread"}
        ).json()
        request = client.post(
            BASE + "/repair", json={"code": item["code"], "allow_code": True}
        )
        field = "fix_id"
    else:
        monkeypatch.setattr(api.SelfTests, "_check", check)
        request = client.post(
            BASE + "/self-test", json={"suite": "quick", "allow_code": True}
        )
        field = "test_id"
    assert request.status_code == 200
    key = request.json()[field]
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not (
        marker.exists() and marker.stat().st_size
    ):
        time.sleep(0.05)
    pid = int(marker.read_text())
    assert psutil.pid_exists(pid)
    workers.close()
    assert not psutil.pid_exists(pid)
    with pytest.raises(PermissionError):
        workers.start("unexpected", lambda: None)
    new = api.Repairs(api.EngineeringService(developer_mode=True))
    status = (new if field == "fix_id" else api.SelfTests(new)).get(key)["status"]
    assert status == ("failed" if phase == "repair" else "error")


def test_self_test_exposes_only_predefined_screenshot_names(client, monkeypatch):
    monkeypatch.setattr(
        api.SelfTests, "start", lambda self, suite, repair: self._create(suite, repair)
    )
    result = client.post(BASE + "/self-test", json=dict(suite="ui", allow_code=True))
    key = result.json()["test_id"]
    root = api.SelfTests(api._repairs(client)).root
    screen = f"{BASE}/screens/tests/{key}/chat-dark"
    assert client.get(screen).status_code == 404
    path = root / (key + ".json")
    path.write_text(json.dumps(dict(result.json(), scenes=[{"scene": "chat-dark"}])))
    (root / key).mkdir()
    (root / key / "chat-dark.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    res = client.get(screen)
    assert res.headers["content-type"] == "image/png"
    assert res.headers["cache-control"] == "no-store"
    assert client.get(f"{BASE}/screens/tests/{key}/secret").status_code == 404


def test_repair_screenshots_belong_to_the_recorded_revision(client):
    repairs = api._repairs(client)
    record = repairs.create(None, "gaia")
    key = record["fix_id"]
    path = f"{BASE}/screens/repairs/{key}/chat-dark"
    for rev in (REVISION, "c" * 40):
        output = repairs.root / key / rev
        output.mkdir(parents=True)
        (output / "chat-dark.png").write_bytes(b"\x89PNG\r\n\x1a\n" + rev.encode())
        repairs.save(record, revision=rev, scenes=[{"scene": "chat-dark"}])
        assert client.get(path).content.endswith(rev.encode())
    for rev in (None, "../earlier"):
        repairs.save(record, revision=rev)
        assert client.get(path).status_code == 404


def test_approval_and_publication_are_distinct_from_local_review(client, monkeypatch):
    approval = "c" * 64
    calls = []

    def publish(repairs, key, token):
        calls.append((key, token))
        return dict(
            status="published",
            approval=token,
            stamp=123,
            pr="https://github.com/amd/gaia/pull/1",
        )

    monkeypatch.setattr(api.publication, "publish", publish)
    monkeypatch.setattr(api.publication, "preview", lambda *a: {"approval": approval})
    base = f"{BASE}/repairs/{KEY}"
    assert client.post(base + "/submission").json() == {"approval": approval}
    assert (
        client.post(base + "/publish", json={"approval": approval}).status_code == 422
    )
    assert not calls
    res = client.post(
        base + "/publish", json=dict(approval=approval, confirmation="PUBLISH")
    )
    assert calls == [(KEY, approval)] and res.json()["status"] == "published"
    assert approval not in res.text and "stamp" not in res.text


def test_host_failures_and_local_details_are_never_reflected(client, monkeypatch):
    def fail(*a):
        raise RuntimeError("name@private.invalid")

    monkeypatch.setattr(api.candidate, "current", fail)
    res = client.get(f"{BASE}/repairs/{KEY}/review")
    assert res.status_code == 409 and "private.invalid" not in res.text
