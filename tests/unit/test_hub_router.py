# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Unit tests for the Agent Hub HTTP router (gaia.ui.routers.hub)."""

import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from gaia.agents.registry import AgentRegistry
from gaia.hub import catalog as catalog_mod
from gaia.hub import installer as installer_mod
from gaia.hub.catalog import UnifiedCatalog
from gaia.hub.installer import NotInstalledError
from gaia.ui.routers import hub as hub_router
from gaia.ui.server import create_app
from gaia.ui.sidecar import daemon_client as daemon_client_module

UI = {"X-Gaia-UI": "1"}


@pytest.fixture
def app():
    app = create_app(db_path=":memory:")
    app.state.agent_registry = MagicMock(spec=AgentRegistry)
    yield app


#: The desktop app's own peer: the routes' real local-PC guard runs.
LOCAL_PEER = ("127.0.0.1", 50000)


@pytest.fixture
def client(app):
    return TestClient(app, client=LOCAL_PEER)


@pytest.fixture
def client_no_ui_header(app):
    """Client that opts out of ``tests/conftest.py``'s ``X-Gaia-UI`` default.

    Used by the tests that assert the CSRF guard refuses an unheadered
    request -- they would otherwise pass for the wrong reason.
    """
    client = TestClient(app, client=LOCAL_PEER)
    client.headers.pop("x-gaia-ui", None)
    return client


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    # The install endpoint takes a real cross-process slot under this root.
    monkeypatch.setattr(installer_mod, "default_install_root", lambda: tmp_path)
    installer_mod.clear_progress()
    installer_mod._IN_PROGRESS.clear()  # noqa: SLF001
    yield
    installer_mod.clear_progress()
    installer_mod._IN_PROGRESS.clear()  # noqa: SLF001


def _slot_is_free(agent_id: str) -> bool:
    """Whether *agent_id*'s slot can be claimed right now (and give it back)."""
    try:
        installer_mod.claim_install_slot(agent_id).release()
    except installer_mod.InstallInProgressError:
        return False
    return True


def _wait_for_worker(agent_id: str) -> None:
    """Wait for the install worker the endpoint started to give its slot back."""
    import time

    deadline = time.monotonic() + 30
    while installer_mod.is_installing(agent_id):
        assert time.monotonic() < deadline, f"install worker for {agent_id} hung"
        time.sleep(0.01)


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def test_catalog_returns_merged_list(client, monkeypatch):
    fake = UnifiedCatalog(
        agents=[{"id": "demo", "status": "available"}],
        offline=False,
        generated_at="2026-06-03T00:00:00Z",
    )
    monkeypatch.setattr(catalog_mod, "build_catalog", lambda *a, **k: fake)
    resp = client.get("/api/agents/catalog")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["agents"][0]["id"] == "demo"
    assert body["offline"] is False


def test_catalog_offline_503_when_no_cache(client, monkeypatch):
    def boom(*a, **k):
        raise catalog_mod.CatalogError("no network and no cache")

    monkeypatch.setattr(catalog_mod, "build_catalog", boom)
    resp = client.get("/api/agents/catalog")
    assert resp.status_code == 503


def test_catalog_malformed_offline_cache_keeps_local_view(
    client, app, monkeypatch, tmp_path
):
    cache = tmp_path / "catalog-cache.json"
    cache.write_text("[]", encoding="utf-8")
    catalog_mod.clear_cache()
    app.state.agent_registry.list.return_value = [
        SimpleNamespace(
            id="local",
            name="Local",
            description="",
            category="general",
            icon="",
            language="python",
            source="builtin",
            hidden=False,
        )
    ]
    monkeypatch.setattr(catalog_mod, "default_cache_path", lambda: cache)

    def offline(url):
        raise ConnectionError("offline fixture")

    monkeypatch.setattr(catalog_mod, "fetch_bytes", offline)
    resp = client.get("/api/agents/catalog?refresh=true")

    assert resp.status_code == 200
    assert resp.json()["offline"] is True
    assert [agent["id"] for agent in resp.json()["agents"]] == ["local"]


# ---------------------------------------------------------------------------
# Install + status
# ---------------------------------------------------------------------------


def test_install_returns_202_and_schedules(client, monkeypatch):
    called = {}

    def fake_install(agent_id, **kwargs):
        called["id"] = agent_id
        called["trusted"] = kwargs.get("trusted")

    monkeypatch.setattr(
        catalog_mod,
        "fetch_manifest",
        lambda *a, **k: {"id": "demo", "language": "python"},
    )
    monkeypatch.setattr(installer_mod, "install", fake_install)
    resp = client.post(
        "/api/agents/install", json={"id": "demo", "trust_native": True}, headers=UI
    )
    assert resp.status_code == 202
    assert resp.json()["status"] == "queued"
    _wait_for_worker("demo")
    assert called.get("id") == "demo"
    assert called.get("trusted") is True


def test_install_non_verified_python_refused_403(client, monkeypatch):
    # A non-verified PYTHON (community) agent without the trust opt-in is refused
    # synchronously at the router — the gate is not native-only.
    monkeypatch.setattr(
        catalog_mod,
        "fetch_manifest",
        lambda *a, **k: {
            "id": "demo",
            "language": "python",
            "security_tier": "community",
        },
    )
    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 403
    assert "trust" in resp.json()["detail"].lower()


def test_install_native_non_verified_allowed_with_trust(client, monkeypatch):
    called = {}
    monkeypatch.setattr(
        catalog_mod,
        "fetch_manifest",
        lambda *a, **k: {
            "id": "native",
            "language": "cpp",
            "security_tier": "community",
        },
    )
    monkeypatch.setattr(
        installer_mod, "install", lambda agent_id, **k: called.update(id=agent_id)
    )
    resp = client.post(
        "/api/agents/install",
        json={"id": "native", "trust_native": True},
        headers=UI,
    )
    assert resp.status_code == 202
    _wait_for_worker("native")
    assert called.get("id") == "native"


_FORWARDED = [
    {"X-Forwarded-For": "203.0.113.7"},
    {"X-Forwarded-Host": "abc.ngrok-free.app"},
    {"X-Forwarded-Proto": "https"},
    # A forged loopback address is still a forwarded request.
    {"X-Forwarded-For": "127.0.0.1"},
    {"x-forwarded-for": ""},
]


def _refuse_any_install(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("a refused request reached the installer")

    monkeypatch.setattr(installer_mod, "install", boom)
    monkeypatch.setattr(installer_mod, "uninstall", boom)
    monkeypatch.setattr(catalog_mod, "fetch_manifest", boom)


@pytest.mark.parametrize("forwarded", _FORWARDED)
def test_install_over_mobile_access_is_refused(app, monkeypatch, forwarded):
    _refuse_any_install(monkeypatch)
    resp = TestClient(app, client=LOCAL_PEER).post(
        "/api/agents/install",
        json={"id": "demo", "trust_native": True},
        headers={**UI, **forwarded},
    )
    assert resp.status_code == 403
    assert "PC running GAIA" in resp.json()["detail"]
    assert not installer_mod.is_installing("demo")


@pytest.mark.parametrize("forwarded", _FORWARDED)
def test_uninstall_over_mobile_access_is_refused(app, monkeypatch, forwarded):
    _refuse_any_install(monkeypatch)
    resp = TestClient(app, client=LOCAL_PEER).delete(
        "/api/agents/demo", headers={**UI, **forwarded}
    )
    assert resp.status_code == 403


@pytest.mark.parametrize(
    "peer",
    [
        ("192.168.1.20", 50000),
        ("10.0.0.2", 50000),
        ("::ffff:192.168.1.20", 50000),
        ("testclient", 50000),
        ("localhost.evil.example", 50000),
        ("", 50000),
    ],
)
def test_install_and_uninstall_from_another_computer_are_refused(
    app, monkeypatch, peer
):
    _refuse_any_install(monkeypatch)
    c = TestClient(app, client=peer)
    assert (
        c.post("/api/agents/install", json={"id": "demo"}, headers=UI).status_code
        == 403
    )
    assert c.delete("/api/agents/demo", headers=UI).status_code == 403


def test_uninstall_from_ipv6_loopback_is_allowed(app, monkeypatch):
    monkeypatch.setattr(installer_mod, "uninstall", lambda *a, **k: None)
    resp = TestClient(app, client=("::1", 50000)).delete("/api/agents/demo", headers=UI)
    assert resp.status_code == 200


def test_install_duplicate_returns_409(client):
    with installer_mod.claim_install_slot("demo"):
        resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 409


@pytest.fixture
def slot_held_elsewhere(tmp_path, monkeypatch):
    """Another GAIA process (`gaia hub install demo`, say) holds demo's slot."""
    import threading

    from gaia.utils.file_lock import file_lock

    monkeypatch.setattr(installer_mod, "default_install_root", lambda: tmp_path)
    taken, release = threading.Event(), threading.Event()

    def other_process():
        with file_lock(tmp_path / ".demo.install"):
            taken.set()
            release.wait(30)

    holder = threading.Thread(target=other_process)
    holder.start()
    taken.wait(10)
    yield
    release.set()
    holder.join()


def test_install_held_by_another_process_returns_409(
    client, monkeypatch, slot_held_elsewhere
):
    monkeypatch.setattr(
        installer_mod.catalog_mod, "fetch_manifest", lambda _id: {"id": "demo"}
    )
    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 409
    assert "another GAIA process" in resp.json()["detail"]


def test_the_worker_runs_under_the_endpoints_slot_and_frees_it(client, monkeypatch):
    seen = {}

    def fake_install(agent_id, **kwargs):
        seen["slot_held"] = kwargs["slot"].held
        raise installer_mod.InstallError("download failed")

    monkeypatch.setattr(
        catalog_mod,
        "fetch_manifest",
        lambda *a, **k: {"id": "demo", "security_tier": "verified"},
    )
    monkeypatch.setattr(installer_mod, "install", fake_install)
    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 202
    _wait_for_worker("demo")
    assert seen == {"slot_held": True}
    assert installer_mod.get_install_status("demo")["status"] == "failed"
    assert _slot_is_free("demo")


def _catalog_down(*a, **k):
    raise catalog_mod.CatalogError("hub unreachable")


@pytest.mark.parametrize(
    "patch_target, replacement, status",
    [
        ((catalog_mod, "fetch_manifest"), _catalog_down, 502),
        (
            (catalog_mod, "fetch_manifest"),
            lambda *a, **k: {"id": "demo", "security_tier": "community"},
            403,
        ),
    ],
)
def test_a_refused_install_gives_the_slot_back(
    client, monkeypatch, patch_target, replacement, status
):
    monkeypatch.setattr(
        catalog_mod,
        "fetch_manifest",
        lambda *a, **k: {"id": "demo", "security_tier": "verified"},
    )
    monkeypatch.setattr(*patch_target, replacement)
    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == status
    assert _slot_is_free("demo")


class _ThreadThatCannotStart(threading.Thread):
    def start(self):
        raise RuntimeError("can't start new thread")


def test_a_worker_that_cannot_start_reports_failed(client, monkeypatch):
    monkeypatch.setattr(
        catalog_mod,
        "fetch_manifest",
        lambda *a, **k: {"id": "demo", "security_tier": "verified"},
    )
    monkeypatch.setattr(
        hub_router, "threading", SimpleNamespace(Thread=_ThreadThatCannotStart)
    )
    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 500
    assert installer_mod.get_install_status("demo")["status"] == "failed"
    assert _slot_is_free("demo")


def test_install_requires_ui_header(client_no_ui_header):
    resp = client_no_ui_header.post("/api/agents/install", json={"id": "demo"})
    assert resp.status_code == 403


def test_install_status_polling(client):
    installer_mod._set_progress(  # noqa: SLF001
        "demo", status="running", phase="downloading", percent=30
    )
    resp = client.get("/api/agents/demo/install-status")
    assert resp.status_code == 200
    assert resp.json()["phase"] == "downloading"


def test_install_status_unknown_404(client):
    resp = client.get("/api/agents/nope/install-status")
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Uninstall
# ---------------------------------------------------------------------------


def test_uninstall_success(client, monkeypatch):
    monkeypatch.setattr(installer_mod, "uninstall", lambda *a, **k: None)
    resp = client.delete("/api/agents/demo", headers=UI)
    assert resp.status_code == 200
    assert resp.json()["status"] == "uninstalled"


def test_uninstall_not_installed_404(client, monkeypatch):
    def boom(*a, **k):
        raise NotInstalledError("not installed")

    monkeypatch.setattr(installer_mod, "uninstall", boom)
    resp = client.delete("/api/agents/demo", headers=UI)
    assert resp.status_code == 404


def test_uninstall_requires_ui_header(client_no_ui_header):
    resp = client_no_ui_header.delete("/api/agents/demo")
    assert resp.status_code == 403


def test_uninstall_while_another_process_installs_returns_409(
    client, slot_held_elsewhere
):
    resp = client.delete("/api/agents/demo", headers=UI)
    assert resp.status_code == 409
    assert "another GAIA process" in resp.json()["detail"]


def test_uninstall_runs_under_the_endpoints_slot_and_frees_it(client, monkeypatch):
    seen = {}

    def fake_uninstall(agent_id, **kwargs):
        seen["slot_held"] = kwargs["slot"].held

    monkeypatch.setattr(installer_mod, "uninstall", fake_uninstall)
    resp = client.delete("/api/agents/demo", headers=UI)
    assert resp.status_code == 200
    assert seen == {"slot_held": True}
    assert _slot_is_free("demo")


def test_a_slot_whose_lock_file_cannot_be_made_is_a_500_naming_it(client, monkeypatch):
    from pathlib import Path

    from gaia.utils.file_lock import FileLockError

    def unwritable(agent_id, install_root=None):
        raise FileLockError(
            "Cannot create the lock file /x/.demo.install.lock", Path("/x")
        )

    monkeypatch.setattr(installer_mod, "claim_install_slot", unwritable)
    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 500
    assert "Cannot create the lock file" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# Platform-selection binary installs (#2084)
# ---------------------------------------------------------------------------


def test_install_error_surfaces_via_install_status(client, monkeypatch):
    # Real InstallError from the platform-selection path (no artifact on this
    # host's platform) must flow through the existing progress-tracking
    # machinery unmodified — this drives the REAL installer.install(), not a
    # mock, so it also proves the new error path wires into _set_progress.
    bad_artifact = {
        "filename": "demo-agent-nonexistent-plat",
        "path": "agents/demo/0.1.0/demo-agent-nonexistent-plat",
        "size_bytes": 4,
        "sha256": "0" * 64,
        "content_type": "application/octet-stream",
    }
    manifest = {
        "id": "demo",
        "language": "python",
        "security_tier": "verified",  # isolate this test from the trust gate
        "latest_version": "0.1.0",
        "requirements": {"platforms": []},
        "versions": {
            "0.1.0": {
                "version": "0.1.0",
                "artifact": bad_artifact,
                "artifacts": [bad_artifact],
            }
        },
    }
    monkeypatch.setattr(catalog_mod, "fetch_manifest", lambda *a, **k: manifest)

    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 202

    status_resp = client.get("/api/agents/demo/install-status")
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body["status"] == "failed"
    assert body["error"]
    assert "demo" in body["error"]


class _StopSidecarRecorder:
    """Fake ``daemon_client.stop_sidecar`` that records every call."""

    def __init__(self):
        self.calls = []

    def __call__(self, agent_id):
        self.calls.append(agent_id)


def test_install_does_not_stop_any_sidecar(client, monkeypatch):
    recorder = _StopSidecarRecorder()
    monkeypatch.setattr(daemon_client_module, "stop_sidecar", recorder)
    monkeypatch.setattr(
        catalog_mod,
        "fetch_manifest",
        lambda *a, **k: {
            "id": "demo",
            "language": "python",
            "security_tier": "verified",
        },
    )
    monkeypatch.setattr(installer_mod, "install", lambda agent_id, **k: None)
    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 202
    assert recorder.calls == []


def test_an_update_the_core_cannot_run_is_409_and_keeps_the_sidecar(
    client, monkeypatch
):
    recorder = _StopSidecarRecorder()
    monkeypatch.setattr(daemon_client_module, "stop_sidecar", recorder)
    monkeypatch.setattr(catalog_mod, "_running_core_version", lambda: "0.24.1")
    monkeypatch.setattr(
        catalog_mod,
        "fetch_manifest",
        lambda *a, **k: {
            "id": "demo",
            "language": "python",
            "security_tier": "verified",
            "latest_version": "0.7.0",
            "versions": {"0.7.0": {"version": "0.7.0", "min_gaia_version": "0.25.0"}},
        },
    )
    called = {}
    monkeypatch.setattr(
        installer_mod, "install", lambda agent_id, **k: called.update(id=agent_id)
    )
    resp = client.post("/api/agents/install", json={"id": "demo"}, headers=UI)
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert "GAIA 0.25.0" in detail and "pip install --upgrade amd-gaia" in detail
    assert recorder.calls == []
    assert called == {}
