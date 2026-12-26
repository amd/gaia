# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The daemon's Agent Hub control plane: ``/daemon/v1/catalog``,
``/daemon/v1/agents/{id}/install``, ``.../install-status`` and
``DELETE /daemon/v1/agents/{id}``.

Every test runs from the COLD state — an empty install root with no
``~/.gaia/agents/<id>/`` at all — because that is the state a new user is in and
the one a warm dev box hides. The hub is exercised through a real fixture
origin (a ``file://`` GAIA_HUB_URL serving genuine index/manifest JSON) rather
than a stubbed installer, so the assertions cover the SHAPE of what gets
requested and downloaded, not merely that a mock was called.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from gaia.daemon.sidecars import install as install_svc

# ---------------------------------------------------------------------------
# Fixture hub origin
# ---------------------------------------------------------------------------

BINARY_BYTES = b"fake-frozen-notes-agent-binary"
BINARY_SHA = hashlib.sha256(BINARY_BYTES).hexdigest()
PLATFORM_KEY = "darwin-arm64"
ARTIFACT_NAME = f"notes-agent-{PLATFORM_KEY}"


def _index(agent_ids=("notes",)) -> dict:
    return {
        "schema_version": 1,
        "generated_at": "2026-07-16T17:28:33.873Z",
        "agents": [
            {
                "id": aid,
                "name": f"{aid.title()} Agent",
                "description": f"the {aid} agent",
                "latest_version": "0.5.0",
                "language": "python",
                "security_tier": "experimental",
                "download_size_bytes": 32578800,
            }
            for aid in agent_ids
        ],
    }


def _manifest(agent_id="notes", sha=BINARY_SHA) -> dict:
    return {
        "id": agent_id,
        "name": "Email Triage",
        "language": "python",
        "latest_version": "0.5.0",
        "security_tier": "experimental",
        "versions": {
            "0.5.0": {
                "version": "0.5.0",
                "artifact": {
                    "filename": ARTIFACT_NAME,
                    "path": f"agents/{agent_id}/0.5.0/{ARTIFACT_NAME}",
                    "size_bytes": len(BINARY_BYTES),
                    "sha256": sha,
                },
                "artifacts": [
                    {
                        "filename": ARTIFACT_NAME,
                        "path": f"agents/{agent_id}/0.5.0/{ARTIFACT_NAME}",
                        "size_bytes": len(BINARY_BYTES),
                        "sha256": sha,
                    }
                ],
            }
        },
    }


class _RecordingFetcher:
    """A hub fetcher that records every URL it is asked for.

    Asserting on ``calls`` is how these tests check the outgoing request SHAPE
    (which manifest, which artifact path) instead of only that "something was
    fetched".
    """

    def __init__(self, files: dict):
        self.files = files
        self.calls: list = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        for suffix, payload in self.files.items():
            if url.endswith(suffix):
                return payload
        raise RuntimeError(f"404 fixture-hub has no object for {url}")


def _hub_files(*, agent_id="notes", sha=BINARY_SHA, index_ids=("notes",)) -> dict:
    return {
        "/index.json": json.dumps(_index(index_ids)).encode(),
        f"/agents/{agent_id}/manifest.json": json.dumps(
            _manifest(agent_id, sha)
        ).encode(),
        f"/agents/{agent_id}/0.5.0/{ARTIFACT_NAME}": BINARY_BYTES,
        f"/agents/{agent_id}/0.5.0/gaia-agent.yaml": b"id: notes\nversion: 0.5.0\n",
    }


# ---------------------------------------------------------------------------
# Fakes + fixtures
# ---------------------------------------------------------------------------


class _FakeRegistry:
    """Sidecar registry stub mirroring the real ``hold_for_mutation`` contract:
    stop + verify on entry, ensure blocked for the body."""

    def __init__(self, agent_ids=("notes",), *, stop_error=None):
        self._agent_ids = list(agent_ids)
        self._stop_error = stop_error
        self.stop_calls: list = []
        self.held: list = []

    def list_agents(self):
        return [{"agent_id": aid, "state": "stopped"} for aid in self._agent_ids]

    def stop(self, agent_id):
        self.stop_calls.append(agent_id)
        if agent_id not in self._agent_ids:
            from gaia.daemon.sidecars.errors import UnknownAgentError

            raise UnknownAgentError(f"unknown agent '{agent_id}'")
        if self._stop_error is not None:
            raise self._stop_error
        return {"agent_id": agent_id, "state": "stopped"}

    @contextmanager
    def hold_for_mutation(self, agent_id):
        self.stop(agent_id)
        self.held.append(agent_id)
        try:
            yield
        finally:
            self.held.remove(agent_id)


@pytest.fixture(autouse=True)
def _clean_state(tmp_path, monkeypatch):
    """Cold state: empty install root, no catalog cache, no progress carried in."""
    from gaia.hub import catalog as catalog_mod
    from gaia.hub import installer as installer_mod

    root = tmp_path / "agents"
    monkeypatch.setattr(installer_mod, "default_install_root", lambda: root)
    monkeypatch.setattr(
        catalog_mod, "default_cache_path", lambda: tmp_path / "catalog-cache.json"
    )
    catalog_mod.clear_cache()
    installer_mod.clear_progress()
    install_svc._QUEUED.clear()
    yield root
    catalog_mod.clear_cache()
    installer_mod.clear_progress()
    install_svc._QUEUED.clear()


@pytest.fixture()
def install_root(_clean_state):
    return _clean_state


def _client(registry, token="secret-tok"):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gaia.daemon.sidecars.routes import build_agents_router

    app = FastAPI()
    app.include_router(build_agents_router(token, registry))
    return TestClient(app, raise_server_exceptions=False)


def _auth(token="secret-tok"):
    return {"Authorization": f"Bearer {token}"}


def _post_install(client, agent_id="notes", *, trusted=True, **body):
    """POST an install. Defaults to trusted=True because the fixture agent is
    in the ``experimental`` tier — the refusal path is asserted explicitly in its
    own tests."""
    return client.post(
        f"/daemon/v1/agents/{agent_id}/install",
        headers=_auth(),
        json={"trusted": trusted, **body},
    )


def _patch_hub(monkeypatch, fetcher):
    """Route every hub read in the install service through *fetcher*."""
    real_start = install_svc.start_install
    real_catalog = install_svc.build_catalog

    def _catalog(**kwargs):
        kwargs.setdefault("fetcher", fetcher)
        return real_catalog(**kwargs)

    def _start(agent_id, **kwargs):
        kwargs.setdefault("fetcher", fetcher)
        return real_start(agent_id, **kwargs)

    monkeypatch.setattr(install_svc, "build_catalog", _catalog)
    monkeypatch.setattr(install_svc, "start_install", _start)
    # Route tests want the worker to finish before the assertions: run it inline.
    monkeypatch.setattr(install_svc, "_spawn_thread", lambda work: work())
    # Binary selection is platform-dependent; pin the host key so the fixture
    # artifact matches on every CI runner.
    monkeypatch.setattr(
        "gaia.hub.installer.current_platform_key", lambda *a, **k: PLATFORM_KEY
    )


# ===========================================================================
# Auth — every new route is behind the daemon client token
# ===========================================================================


@pytest.mark.parametrize(
    "method,url",
    [
        ("get", "/daemon/v1/catalog"),
        ("post", "/daemon/v1/agents/notes/install"),
        ("get", "/daemon/v1/agents/notes/install-status"),
        ("delete", "/daemon/v1/agents/notes"),
    ],
)
def test_hub_routes_require_a_token(method, url):
    client = _client(_FakeRegistry())
    r = getattr(client, method)(url)
    assert r.status_code == 401
    assert "Authorization" in r.json()["detail"]


@pytest.mark.parametrize(
    "method,url",
    [
        ("get", "/daemon/v1/catalog"),
        ("post", "/daemon/v1/agents/notes/install"),
        ("get", "/daemon/v1/agents/notes/install-status"),
        ("delete", "/daemon/v1/agents/notes"),
    ],
)
def test_hub_routes_reject_a_wrong_token(method, url):
    client = _client(_FakeRegistry())
    r = getattr(client, method)(url, headers={"Authorization": "Bearer nope"})
    assert r.status_code == 401


# ===========================================================================
# Catalog
# ===========================================================================


def test_catalog_returns_hub_agents_with_cold_installed_state(monkeypatch):
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    r = client.get("/daemon/v1/catalog", headers=_auth())
    assert r.status_code == 200
    body = r.json()
    entry = body["agents"][0]
    assert entry["id"] == "notes"
    assert entry["installed"] is False
    assert entry["installed_version"] is None
    assert entry["supervised"] is True
    assert body["offline"] is False
    # Shape of the outgoing call: the hub INDEX, not a per-agent manifest.
    assert fetcher.calls == [f"{_hub_base()}/index.json"]


def _hub_base():
    from gaia.hub import catalog as catalog_mod

    return catalog_mod.get_hub_base_url()


def test_catalog_reports_installed_version_from_the_sentinel(monkeypatch, install_root):
    _write_sentinel(install_root, "notes", "0.4.0")
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    entry = client.get("/daemon/v1/catalog", headers=_auth()).json()["agents"][0]
    assert entry["installed"] is True
    assert entry["installed_version"] == "0.4.0"
    assert entry["update_available"] is True


def test_catalog_filters_agents_the_daemon_cannot_supervise(monkeypatch):
    fetcher = _RecordingFetcher(_hub_files(index_ids=("notes", "spreadsheet")))
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry(agent_ids=("notes",)))

    body = client.get("/daemon/v1/catalog", headers=_auth()).json()
    assert [a["id"] for a in body["agents"]] == ["notes"]
    # Filtered, never silently: the client can say WHY it is missing.
    assert body["unsupervised_filtered"] == ["spreadsheet"]


def test_catalog_include_unsupervised_shows_them_flagged(monkeypatch):
    fetcher = _RecordingFetcher(_hub_files(index_ids=("notes", "spreadsheet")))
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry(agent_ids=("notes",)))

    body = client.get(
        "/daemon/v1/catalog?include_unsupervised=true", headers=_auth()
    ).json()
    flags = {a["id"]: a["supervised"] for a in body["agents"]}
    assert flags == {"notes": True, "spreadsheet": False}


def test_catalog_hides_deprecated_agents_nobody_installed(monkeypatch, install_root):
    files = _hub_files(index_ids=("notes",))
    index = _index(("notes",))
    index["agents"][0]["deprecated"] = True
    files["/index.json"] = json.dumps(index).encode()
    _patch_hub(monkeypatch, _RecordingFetcher(files))
    client = _client(_FakeRegistry())

    assert client.get("/daemon/v1/catalog", headers=_auth()).json()["agents"] == []

    # An installed one stays visible so it can be seen and removed.
    _write_sentinel(install_root, "notes", "0.5.0")
    entry = client.get("/daemon/v1/catalog", headers=_auth()).json()["agents"][0]
    assert entry["id"] == "notes" and entry["installed"] is True


def test_catalog_installed_only_answers_without_the_network(monkeypatch, install_root):
    """`gaia hub list --installed` is a local question and must not 503 offline."""
    _write_sentinel(install_root, "notes", "0.5.0")

    def _boom(url, timeout=10):
        raise AssertionError("installed_only must not touch the network")

    monkeypatch.setattr("gaia.hub.catalog.fetch_bytes", _boom)
    client = _client(_FakeRegistry())

    body = client.get("/daemon/v1/catalog?installed_only=true", headers=_auth()).json()
    assert body["source"] == "local"
    assert [a["id"] for a in body["agents"]] == ["notes"]
    assert body["agents"][0]["installed_version"] == "0.5.0"
    assert body["agents"][0]["supervised"] is True


def test_catalog_unreachable_hub_without_cache_is_503(monkeypatch):
    """Cold state (no on-disk cache) + no network = a loud 503, never an empty list."""

    def _boom(url, timeout=10):
        raise RuntimeError("network down")

    monkeypatch.setattr("gaia.hub.catalog.fetch_bytes", _boom)
    client = _client(_FakeRegistry())

    r = client.get("/daemon/v1/catalog", headers=_auth())
    assert r.status_code == 503
    detail = r.json()["detail"]
    assert "download server is unreachable" in detail and "no offline copy" in detail
    assert "Check your internet connection" in detail and "GAIA_HUB_URL" in detail
    assert _hub_base() in detail and "network down" in detail
    assert "Agent Hub" not in detail


# ===========================================================================
# Install
# ===========================================================================


def _write_sentinel(install_root: Path, agent_id: str, version: str) -> Path:
    d = install_root / agent_id
    d.mkdir(parents=True, exist_ok=True)
    (d / ".installed").write_text(
        json.dumps(
            {
                "id": agent_id,
                "version": version,
                "language": "python",
                "installed_at": "2026-07-01T00:00:00+00:00",
                "artifact_sha256": BINARY_SHA,
                "artifact_kind": "binary",
                "executable": "notes-agent",
            }
        ),
        encoding="utf-8",
    )
    return d


def test_install_queues_and_reaches_completed(monkeypatch, install_root):
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    r = _post_install(client)
    assert r.status_code == 202
    assert r.json()["agent_id"] == "notes"
    assert r.json()["status"] == "queued"

    status = client.get(
        "/daemon/v1/agents/notes/install-status", headers=_auth()
    ).json()
    assert status["agent_id"] == "notes"
    assert status["status"] == "completed"
    assert status["version"] == "0.5.0"
    assert status["error"] is None

    # The on-disk layout the daemon re-verifies before every spawn.
    sentinel = json.loads((install_root / "notes" / ".installed").read_text())
    assert sentinel["artifact_kind"] == "binary"
    assert sentinel["artifact_sha256"] == BINARY_SHA
    assert sentinel["executable"] == "notes-agent"
    assert (install_root / "notes" / "notes-agent").read_bytes() == BINARY_BYTES
    assert (install_root / "notes" / "gaia-agent.yaml").exists()

    # Outgoing call shape: manifest, then the version's artifact path, then yaml.
    base = _hub_base()
    assert fetcher.calls == [
        f"{base}/agents/notes/manifest.json",
        f"{base}/agents/notes/0.5.0/{ARTIFACT_NAME}",
        f"{base}/agents/notes/0.5.0/gaia-agent.yaml",
    ]


def test_install_stops_a_running_sidecar_before_touching_the_dir(
    monkeypatch, install_root
):
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    registry = _FakeRegistry()
    client = _client(registry)

    _post_install(client)
    # Once synchronously (so a survivor is a 500 on the request) and once around
    # the worker's mutation (so a mid-download ensure cannot respawn it).
    assert registry.stop_calls == ["notes", "notes"]
    assert registry.held == []  # released again afterwards


def test_install_aborts_when_the_sidecar_pid_survives(monkeypatch, install_root):
    from gaia.daemon.sidecars.errors import StopFailedError

    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    registry = _FakeRegistry(stop_error=StopFailedError("pid 4242 survived"))
    client = _client(registry)

    r = _post_install(client)
    assert r.status_code == 500
    assert "4242" in r.json()["detail"]
    # Nothing downloaded, nothing written: the artifact was never requested.
    assert not any(ARTIFACT_NAME in c for c in fetcher.calls)
    assert not (install_root / "notes").exists()


@pytest.mark.parametrize("bad_id", ["../evil", "..%2Fevil", "Email", "em ail"])
def test_mutating_routes_reject_a_malformed_agent_id(bad_id, install_root):
    """The id becomes a path segment under ~/.gaia/agents — a traversal attempt
    must be refused before it can reach the filesystem."""
    victim = install_root.parent / "evil"
    victim.mkdir(parents=True, exist_ok=True)
    (victim / ".installed").write_text("{}", encoding="utf-8")
    client = _client(_FakeRegistry())

    assert (
        client.post(f"/daemon/v1/agents/{bad_id}/install", headers=_auth()).status_code
        == 404
    )
    assert (
        client.delete(f"/daemon/v1/agents/{bad_id}", headers=_auth()).status_code == 404
    )
    assert victim.exists()


def test_worker_failure_always_reaches_a_terminal_status(monkeypatch, install_root):
    """A poller must never hang on 'queued': an error the installer does not
    record itself (e.g. another process holds the install slot) is still turned
    into a terminal failed state carrying the reason."""
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    def _slot_taken(agent_id, **kwargs):
        raise install_svc._installer().InstallInProgressError(
            "An install for 'notes' is already in progress."
        )

    monkeypatch.setattr("gaia.hub.installer.install", _slot_taken)
    _post_install(client)

    status = client.get(
        "/daemon/v1/agents/notes/install-status", headers=_auth()
    ).json()
    assert status["status"] == "failed"
    assert "already in progress" in status["error"]


def test_mutation_refuses_while_a_forgotten_process_runs_from_the_dir(
    monkeypatch, install_root
):
    """The registry only verifies the pid it still tracks. A sidecar the daemon
    lost track of (observed in the wild: a start path that replaced its process
    handle without killing the old child) must still block a mutation — the
    directory, not the bookkeeping, is what has to be safe.

    Uses a REAL child process executing a script inside the install dir, so the
    check is exercised against the OS rather than a mocked process table.
    """
    import os
    import signal
    import subprocess

    if os.name == "nt":
        pytest.skip("POSIX shebang stand-in for the frozen sidecar binary")

    _write_sentinel(install_root, "notes", "0.5.0")
    # Stands in for the frozen sidecar: an executable INSIDE the install dir,
    # so the running process's argv[0] is that file (what psutil reports for
    # the real notes-agent binary).
    stray = install_root / "notes" / "notes-agent"
    stray.write_text("#!/bin/sh\nsleep 120\n", encoding="utf-8")
    stray.chmod(0o755)
    # Own session, so the whole tree can be killed: /bin/sh forks `sleep`
    # rather than exec'ing it, and killing only the shell orphans the child.
    proc = subprocess.Popen([str(stray)], start_new_session=True)
    try:
        fetcher = _RecordingFetcher(_hub_files())
        _patch_hub(monkeypatch, fetcher)
        client = _client(_FakeRegistry())

        # The registry reports a clean stop, yet the mutation is still refused.
        r = client.delete("/daemon/v1/agents/notes", headers=_auth())
        assert r.status_code == 500
        assert str(proc.pid) in r.json()["detail"]
        assert (install_root / "notes" / ".installed").exists()

        r = _post_install(client)
        assert r.status_code == 500
        assert not any(ARTIFACT_NAME in c for c in fetcher.calls)
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=10)

    # With the stray gone, the same uninstall succeeds. Carry the refusal
    # detail into the message: a bare `500 == 200` names neither the pid that
    # blocked it nor which guard fired.
    final = client.delete("/daemon/v1/agents/notes", headers=_auth())
    assert final.status_code == 200, final.json().get("detail")


def test_install_sha_mismatch_is_a_hard_failure_leaving_nothing_installed(
    monkeypatch, install_root
):
    bad = "0" * 64
    fetcher = _RecordingFetcher(_hub_files(sha=bad))
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    r = _post_install(client)
    assert r.status_code == 202

    status = client.get(
        "/daemon/v1/agents/notes/install-status", headers=_auth()
    ).json()
    assert status["status"] == "failed"
    assert "checksum" in status["error"].lower()
    # No "use it anyway": no sentinel, no binary.
    assert not (install_root / "notes" / ".installed").exists()
    assert not (install_root / "notes" / "notes-agent").exists()


def test_install_without_trust_is_refused_with_403_naming_the_flag(
    monkeypatch, install_root
):
    """A non-verified agent runs third-party code, so the refusal is the
    DEFAULT: an omitted body, an empty body and an explicit false all 403, and
    nothing is downloaded or written."""
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    bodies = [None, {}, {"trusted": False}, {"trusted": "yes"}, {"version": "0.5.0"}]
    for body in bodies:
        r = client.post("/daemon/v1/agents/notes/install", headers=_auth(), json=body)
        assert r.status_code == 403, f"body {body!r} must not authorize an install"
        detail = r.json()["detail"]
        assert "experimental" in detail
        assert "trusted=true" in detail  # names the remedy
        assert "gaia hub" not in detail

    # The gate runs before any download and leaves nothing behind.
    assert not any(ARTIFACT_NAME in c for c in fetcher.calls)
    assert not (install_root / "notes").exists()
    assert install_svc.install_status("notes") is None
    assert install_svc._QUEUED == set()

    # ...and the same request WITH the opt-in completes.
    assert _post_install(client).status_code == 202
    assert (install_root / "notes" / ".installed").exists()


def test_verified_tier_agent_installs_without_a_trust_flag(monkeypatch, install_root):
    """The gate is tier-based, not blanket: a verified agent needs no opt-in."""
    files = _hub_files()
    manifest = _manifest()
    manifest["security_tier"] = "verified"
    files["/agents/notes/manifest.json"] = json.dumps(manifest).encode()
    _patch_hub(monkeypatch, _RecordingFetcher(files))
    client = _client(_FakeRegistry())

    r = client.post("/daemon/v1/agents/notes/install", headers=_auth(), json={})
    assert r.status_code == 202
    status = client.get(
        "/daemon/v1/agents/notes/install-status", headers=_auth()
    ).json()
    assert status["status"] == "completed"


def test_id_checks_run_before_the_trust_check(monkeypatch):
    """An unknown id must not be answered with a trust prompt — a client
    would render 'Trust & Install' for an agent that cannot exist."""
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry(agent_ids=("notes",)))

    assert _post_install(client, "nope", trusted=False).status_code == 404
    assert fetcher.calls == []  # never reached the hub


def test_install_unknown_agent_is_404_listing_installable_ids(monkeypatch):
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry(agent_ids=("notes",)))

    r = client.post("/daemon/v1/agents/nope/install", headers=_auth(), json={})
    assert r.status_code == 404
    assert "notes" in r.json()["detail"]
    # An unknown id must never reach the hub.
    assert fetcher.calls == []


def test_unknown_id_message_leads_with_the_actionable_clause(monkeypatch):
    """A typo must not be answered with a sentence about daemon internals.

    The user's next move (what IS installable, how to see the rest) leads; the
    internal symbol is a trailing developer note, not the headline.
    """
    _patch_hub(monkeypatch, _RecordingFetcher(_hub_files()))
    client = _client(_FakeRegistry(agent_ids=("notes",)))

    detail = client.post(
        "/daemon/v1/agents/nope/install", headers=_auth(), json={}
    ).json()["detail"]

    assert detail.startswith("no installable agent 'nope'")
    # The useful clause is up front, not buried behind the internals.
    assert detail.index("installable: notes") < detail.index("builtin_specs")
    assert "gaia hub" not in detail
    # The internal symbol survives only as an explicitly-labelled dev note.
    note = detail[detail.index("(Developer note:") :]
    assert "builtin_specs" in note
    assert not detail.startswith("the daemon has no sidecar spec")


@pytest.mark.parametrize(
    "probe,expected_lead",
    [
        ("installed", "is installed but the daemon does not supervise it"),
        ("hub", "is published but this GAIA build cannot run it"),
        ("agent", "is a GAIA agent but is not published as an installable sidecar"),
    ],
)
def test_a_real_agent_id_is_not_reported_as_a_typo(
    monkeypatch, install_root, probe, expected_lead
):
    """`chat` is a real agent; `nope` is a typo. They must not read the same."""
    _patch_hub(monkeypatch, _RecordingFetcher(_hub_files()))
    if probe == "installed":
        _write_sentinel(install_root, "chat", "1.0.0")
    elif probe == "hub":
        monkeypatch.setattr(
            "gaia.hub.catalog.cached_index_agents", lambda *a, **k: [{"id": "chat"}]
        )
    else:
        monkeypatch.setattr(
            install_svc, "_entry_point_agent_ids", lambda: {"chat", "bash"}
        )
    client = _client(_FakeRegistry(agent_ids=("notes",)))

    detail = client.post(
        "/daemon/v1/agents/chat/install", headers=_auth(), json={}
    ).json()["detail"]
    assert expected_lead in detail
    assert "installable: notes" in detail
    assert detail.index("installable: notes") < detail.index("builtin_specs")


def test_a_failing_classification_probe_still_refuses_loudly(monkeypatch, caplog):
    """Classification only enriches the message: if a probe blows up, the
    refusal still arrives (less specific) and the failure is logged, not eaten."""
    import logging

    _patch_hub(monkeypatch, _RecordingFetcher(_hub_files()))
    monkeypatch.setattr(
        install_svc,
        "_entry_point_agent_ids",
        lambda: (_ for _ in ()).throw(RuntimeError("dist-info is corrupt")),
    )
    client = _client(_FakeRegistry(agent_ids=("notes",)))

    caplog.set_level(logging.WARNING, logger="gaia")
    r = client.post("/daemon/v1/agents/chat/install", headers=_auth(), json={})
    assert r.status_code == 404
    assert r.json()["detail"].startswith("no installable agent 'chat'")
    assert "installable: notes" in r.json()["detail"]
    assert "dist-info is corrupt" in caplog.text


def test_install_hub_manifest_failure_is_502(monkeypatch):
    # index.json resolves but the per-agent manifest 404s.
    files = _hub_files()
    del files["/agents/notes/manifest.json"]
    fetcher = _RecordingFetcher(files)
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    r = _post_install(client)
    assert r.status_code == 502
    assert "manifest" in r.json()["detail"].lower()


def test_install_status_404_before_any_install_was_requested():
    client = _client(_FakeRegistry())
    r = client.get("/daemon/v1/agents/notes/install-status", headers=_auth())
    assert r.status_code == 404
    assert "install" in r.json()["detail"]


def test_concurrent_installs_of_the_same_id_serialize(monkeypatch, install_root):
    """The second POST while one is in flight is a loud 409, never a second
    worker racing the first one's download into the same directory."""
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    started = threading.Event()
    release = threading.Event()
    real_install = install_svc._installer().install

    def _blocking_install(agent_id, **kwargs):
        started.set()
        assert release.wait(5), "test deadlock: release never set"
        return real_install(agent_id, **kwargs)

    monkeypatch.setattr("gaia.hub.installer.install", _blocking_install)
    monkeypatch.setattr(
        install_svc,
        "_spawn_thread",
        lambda work: threading.Thread(target=work, daemon=True).start(),
    )

    first = _post_install(client)
    assert first.status_code == 202
    assert started.wait(5), "install worker never started"

    second = _post_install(client)
    assert second.status_code == 409
    assert "in progress" in second.json()["detail"]

    release.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = install_svc.install_status("notes")
        if state and state["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert install_svc.install_status("notes")["status"] == "completed"
    # Exactly one download happened.
    assert sum(1 for c in fetcher.calls if ARTIFACT_NAME in c) == 1


def test_install_arriving_during_an_uninstall_is_refused(monkeypatch, install_root):
    """Install and uninstall share the slot: a POST landing while a DELETE is
    removing the directory must 409, not queue a download into it."""
    _write_sentinel(install_root, "notes", "0.5.0")
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    in_uninstall = threading.Event()
    release = threading.Event()
    real_uninstall = install_svc._installer().uninstall

    def _slow_uninstall(agent_id, **kwargs):
        in_uninstall.set()
        assert release.wait(5), "test deadlock: release never set"
        return real_uninstall(agent_id, **kwargs)

    monkeypatch.setattr("gaia.hub.installer.uninstall", _slow_uninstall)
    result = {}
    t = threading.Thread(
        target=lambda: result.update(
            code=client.delete("/daemon/v1/agents/notes", headers=_auth()).status_code
        ),
        daemon=True,
    )
    t.start()
    assert in_uninstall.wait(5), "uninstall never started"

    r = _post_install(client)
    assert r.status_code == 409
    assert "in progress" in r.json()["detail"]
    # Nothing was downloaded into the directory being removed.
    assert not any(ARTIFACT_NAME in c for c in fetcher.calls)

    release.set()
    t.join(30)
    assert not t.is_alive(), "the uninstall had not finished 30 s after it was released"
    assert result.get("code") == 200, result


def test_a_runner_that_cannot_start_releases_the_slot(monkeypatch, install_root):
    """If the worker can never run, the id must not stay wedged as 'installing'
    for the life of the daemon."""
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)

    def _cannot_spawn(work):
        raise RuntimeError("can't start a thread")

    monkeypatch.setattr(install_svc, "_spawn_thread", _cannot_spawn)
    client = _client(_FakeRegistry())

    first = _post_install(client)
    assert first.status_code == 500
    assert install_svc._QUEUED == set()

    # A retry is accepted rather than wedged behind a phantom install.
    monkeypatch.setattr(install_svc, "_spawn_thread", lambda work: work())
    retry = _post_install(client)
    assert retry.status_code == 202
    assert (install_root / "notes" / ".installed").exists()


def test_install_held_by_another_process_is_409_and_keeps_the_sidecar(
    monkeypatch, install_root
):
    """The Agent UI or `gaia hub` installing this id must not have it stopped."""
    from gaia.utils.file_lock import file_lock

    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    registry = _FakeRegistry()
    client = _client(registry)
    taken, release = threading.Event(), threading.Event()

    def other_process():
        with file_lock(install_root / ".notes.install"):
            taken.set()
            release.wait(30)

    holder = threading.Thread(target=other_process)
    holder.start()
    assert taken.wait(10)
    try:
        r = _post_install(client)
    finally:
        release.set()
        holder.join()
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert "Another GAIA process" in detail
    # This daemon has no progress for an install another process runs.
    assert "install-status" not in detail
    assert registry.stop_calls == []
    assert install_svc._QUEUED == set()

    # Once the other install is done, this one goes through.
    retry = _post_install(client)
    assert retry.status_code == 202
    assert (install_root / "notes" / ".installed").exists()


def test_install_whose_slot_lock_cannot_be_made_is_500_naming_it(
    monkeypatch, install_root
):
    from gaia.hub import installer as installer_mod
    from gaia.utils.file_lock import FileLockError

    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    registry = _FakeRegistry()
    client = _client(registry)

    def unwritable(agent_id, install_root=None):
        raise FileLockError(
            "Cannot create the lock file /x/.notes.install.lock", Path("/x")
        )

    monkeypatch.setattr(installer_mod, "claim_install_slot", unwritable)
    r = _post_install(client)
    assert r.status_code == 500
    assert "Cannot create the lock file" in r.json()["detail"]
    assert registry.stop_calls == []
    assert install_svc._QUEUED == set()


def test_registry_hold_blocks_ensure_for_the_duration(monkeypatch):
    """The real registry contract behind the guard: while an install holds the
    agent, an ensure of that agent waits instead of respawning it mid-mutation
    (a different agent is unaffected)."""
    from gaia.daemon.sidecars import registry as registry_mod
    from gaia.daemon.sidecars.spec import AgentSidecarSpec

    spec = AgentSidecarSpec(
        agent_id="toy",
        service_id="gaia-agent-toy",
        display_name="Toy",
        expected_api_major="1",
        token_env_var="GAIA_TOY_SIDECAR_TOKEN",
        mode_env_var="GAIA_TOY_AGENT_MODE",
        cache_dir_name="toy",
    )

    class _Manager:
        def __init__(self, spec, mode=None, **kwargs):
            self.spec = spec
            self._running = False
            self.pid = None
            self.port = None
            self.base_url = None
            self.api_version = "1.0"
            self.agent_version = "0.1.0"
            self.resolved_mode = "user"
            self.auth_token = "tok"
            self.started_at = None
            self.mode = "user"

        uses_ignored_lemonade = False

        @property
        def is_running(self):
            return self._running

        def start(self):
            self._running = True
            self.pid = 4242
            self.port = 51000
            self.base_url = "http://127.0.0.1:51000"
            self.started_at = 1.0
            return self.base_url

        def shutdown(self):
            self._running = False

    reg = registry_mod.SidecarRegistry({"toy": spec})
    reg._manager_factory = _Manager
    monkeypatch.setattr(registry_mod, "pid_alive", lambda pid: False)
    reg.ensure("toy")

    ensured = threading.Event()
    released = threading.Event()
    order: list = []

    with reg.hold_for_mutation("toy"):
        assert reg.list_agents()[0]["state"] == "stopped"  # stopped on entry

        def _ensure():
            reg.ensure("toy")
            order.append("ensure")
            ensured.set()

        t = threading.Thread(target=_ensure, daemon=True)
        t.start()
        assert not ensured.wait(0.5), "ensure ran while the agent was held"
        order.append("mutation-done")
        released.set()

    assert ensured.wait(5), "ensure never completed after the hold released"
    t.join(5)
    assert order == ["mutation-done", "ensure"]


def _toy_spec():
    from gaia.daemon.sidecars.spec import AgentSidecarSpec

    return AgentSidecarSpec(
        agent_id="toy",
        service_id="gaia-agent-toy",
        display_name="Toy",
        expected_api_major="1",
        token_env_var="GAIA_TOY_SIDECAR_TOKEN",
        mode_env_var="GAIA_TOY_AGENT_MODE",
        cache_dir_name="toy",
    )


class _ToyManager:
    def __init__(self, spec, mode=None, **kwargs):
        self.spec = spec
        self._mode_override = mode
        self._running = False
        self.pid = None
        self.port = None
        self.base_url = None
        self.api_version = "1.0"
        self.agent_version = "0.1.0"
        self.resolved_mode = None
        self.auth_token = "tok"
        self.started_at = None

    @property
    def mode(self):
        return self._mode_override or "user"

    uses_ignored_lemonade = False
    exited_unexpectedly = False

    @property
    def is_running(self):
        return self._running

    def start(self):
        self._running = True
        self.pid = 4242
        self.port = 51000
        self.base_url = "http://127.0.0.1:51000"
        self.started_at = 1.0
        self.resolved_mode = self.mode
        return self.base_url

    def shutdown(self):
        self._running = False


def test_hold_stops_the_manager_that_replaced_the_one_it_first_read(monkeypatch):
    """``ensure(mode=...)`` REPLACES a stopped agent's manager. If the hold
    stops the object it read before taking the lock, it stops a stale manager
    whose is_running is already False and leaves the LIVE one running — the
    mutation would then proceed against a running sidecar."""
    from gaia.daemon.sidecars import registry as registry_mod

    spec = _toy_spec()
    monkeypatch.setattr(registry_mod, "pid_alive", lambda pid: False)

    class _RacyRegistry(registry_mod.SidecarRegistry):
        """Swaps the manager in exactly once, between the first holder read and
        the lock acquisition — the real interleaving, made deterministic."""

        swapped = False

        def _holder(self, agent_id, spec):
            holder = super()._holder(agent_id, spec)
            if not self.swapped:
                self.swapped = True
                self.ensure(agent_id, mode="dev")  # replaces + starts a NEW manager
            return holder

    reg = _RacyRegistry({"toy": spec})
    reg._manager_factory = _ToyManager
    reg.ensure("toy")
    reg.stop("toy")  # stopped manager built for "user" — the replaceable state

    with reg.hold_for_mutation("toy"):
        live = reg._managers["toy"][0]
        assert not live.is_running, (
            "the hold stopped a stale manager: the sidecar that replaced it is "
            "still running while its directory is about to be mutated"
        )


def test_install_honours_an_explicit_version(monkeypatch, install_root):
    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    r = client.post(
        "/daemon/v1/agents/notes/install",
        headers=_auth(),
        json={"version": "0.5.0", "trusted": True},
    )
    assert r.status_code == 202
    assert r.json()["version"] == "0.5.0"

    r = client.post(
        "/daemon/v1/agents/notes/install",
        headers=_auth(),
        json={"version": "9.9.9", "trusted": True},
    )
    status = client.get(
        "/daemon/v1/agents/notes/install-status", headers=_auth()
    ).json()
    assert status["status"] == "failed"
    assert "9.9.9" in status["error"]


# ===========================================================================
# Uninstall
# ===========================================================================


def test_uninstall_stops_the_sidecar_then_removes_the_dir(monkeypatch, install_root):
    _write_sentinel(install_root, "notes", "0.5.0")
    registry = _FakeRegistry()
    client = _client(registry)

    r = client.delete("/daemon/v1/agents/notes", headers=_auth())
    assert r.status_code == 200
    assert r.json() == {"agent_id": "notes", "status": "uninstalled"}
    assert registry.stop_calls == ["notes"]
    assert not (install_root / "notes").exists()


def test_uninstall_while_another_process_installs_is_409_and_keeps_the_sidecar(
    install_root,
):
    from gaia.utils.file_lock import file_lock

    _write_sentinel(install_root, "notes", "0.5.0")
    registry = _FakeRegistry()
    client = _client(registry)
    taken, release = threading.Event(), threading.Event()

    def other_process():
        with file_lock(install_root / ".notes.install"):
            taken.set()
            release.wait(30)

    holder = threading.Thread(target=other_process)
    holder.start()
    assert taken.wait(10)
    try:
        r = client.delete("/daemon/v1/agents/notes", headers=_auth())
    finally:
        release.set()
        holder.join()
    assert r.status_code == 409
    assert registry.stop_calls == []
    assert (install_root / "notes" / ".installed").exists()


def test_uninstall_whose_slot_lock_cannot_be_made_is_500_naming_it(
    monkeypatch, install_root
):
    from gaia.hub import installer as installer_mod
    from gaia.utils.file_lock import FileLockError

    _write_sentinel(install_root, "notes", "0.5.0")
    registry = _FakeRegistry()
    client = _client(registry)

    def unwritable(agent_id, install_root=None):
        raise FileLockError(
            "Cannot create the lock file /x/.notes.install.lock", Path("/x")
        )

    monkeypatch.setattr(installer_mod, "claim_install_slot", unwritable)
    r = client.delete("/daemon/v1/agents/notes", headers=_auth())
    assert r.status_code == 500
    assert "Cannot create the lock file" in r.json()["detail"]
    assert registry.stop_calls == []
    assert install_svc._QUEUED == set()
    assert (install_root / "notes" / ".installed").exists()


def test_uninstall_aborts_when_the_pid_survives_and_keeps_the_install(
    monkeypatch, install_root
):
    from gaia.daemon.sidecars.errors import StopFailedError

    _write_sentinel(install_root, "notes", "0.5.0")
    registry = _FakeRegistry(stop_error=StopFailedError("pid 4242 survived shutdown"))
    client = _client(registry)

    r = client.delete("/daemon/v1/agents/notes", headers=_auth())
    assert r.status_code == 500
    assert "4242" in r.json()["detail"]
    # The live process's directory is untouched.
    assert (install_root / "notes" / ".installed").exists()


def test_uninstall_not_installed_is_404(install_root):
    client = _client(_FakeRegistry())
    r = client.delete("/daemon/v1/agents/notes", headers=_auth())
    assert r.status_code == 404
    detail = r.json()["detail"]
    # Fail-loudly wants all three parts, and the installer's own message only
    # carries two: what failed, and where to look.
    assert "not installed" in detail  # what failed
    assert ".installed" in detail  # where to look
    assert "check the agent id" in detail  # what to do next


def test_uninstall_of_an_unsupervised_but_installed_agent_still_works(install_root):
    """An agent with no sidecar spec has nothing to stop — removal proceeds."""
    _write_sentinel(install_root, "spreadsheet", "0.1.0")
    registry = _FakeRegistry(agent_ids=("notes",))
    client = _client(registry)

    r = client.delete("/daemon/v1/agents/spreadsheet", headers=_auth())
    assert r.status_code == 200
    assert not (install_root / "spreadsheet").exists()


def test_uninstall_during_an_install_is_409(monkeypatch, install_root):
    _write_sentinel(install_root, "notes", "0.5.0")
    install_svc._QUEUED.add("notes")
    client = _client(_FakeRegistry())

    r = client.delete("/daemon/v1/agents/notes", headers=_auth())
    assert r.status_code == 409
    assert (install_root / "notes" / ".installed").exists()


# ===========================================================================
# The install must produce exactly what the spawn path re-verifies
# ===========================================================================


def test_installed_layout_is_what_the_sidecar_fetch_accepts(monkeypatch, install_root):
    """End-to-end contract: install through the daemon route, then let the real
    spawn-time fetch resolve the binary. It must short-circuit on the sentinel
    WITHOUT consulting binaries.lock.json (which is not wheel package data and
    still carries placeholder SHAs)."""
    from gaia.daemon.sidecars import fetch as fetchmod

    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())
    _post_install(client)

    result = fetchmod.fetch_binary(
        out_dir=install_root / "notes",
        platform_key=PLATFORM_KEY,
        lock_path=install_root / "no-such-lock.json",
        agent_dir_name="notes",
    )
    assert Path(result.binary_path) == install_root / "notes" / "notes-agent"
    assert result.sha256 == BINARY_SHA
    assert result.version == "0.5.0"


def test_cold_fetch_without_an_install_says_it_is_not_published(
    monkeypatch, install_root
):
    """No install and no lock (the pip-installed wheel's real state) must say
    the agent is not installed, not 'your binaries.lock.json is broken'."""
    from gaia.daemon.sidecars import fetch as fetchmod
    from gaia.daemon.sidecars.errors import BinaryNotFoundError

    monkeypatch.setattr(
        "gaia.daemon.sidecars.platform.default_lock_path",
        lambda agent_id="notes": install_root / "missing" / "binaries.lock.json",
    )
    with pytest.raises(BinaryNotFoundError, match="no 'notes' download"):
        fetchmod.fetch_binary(
            out_dir=install_root / "notes",
            platform_key=PLATFORM_KEY,
            agent_dir_name="notes",
        )


# ===========================================================================
# Token hygiene — no sidecar bearer may leak through the hub plane
# ===========================================================================


def test_no_route_response_contains_a_token(monkeypatch, install_root, caplog):
    """The sidecar bearer must never appear in a hub response body or a log line."""
    import logging

    secret = "SIDECAR-BEARER-DO-NOT-LEAK"

    class _TokenRegistry(_FakeRegistry):
        def list_agents(self):
            # A real registry entry never carries a token here; assert the hub
            # plane does not resurrect one even if the manager holds it.
            self.auth_token = secret
            return super().list_agents()

    fetcher = _RecordingFetcher(_hub_files())
    _patch_hub(monkeypatch, fetcher)
    registry = _TokenRegistry()
    client = _client(registry)

    # Set the level on the `gaia` logger itself: the child logger carries an
    # explicit level, so a root-level-only caplog would never see DEBUG records
    # and this assertion would be vacuous.
    caplog.set_level(logging.DEBUG, logger="gaia")
    with caplog.at_level(logging.DEBUG):
        bodies = [
            client.get("/daemon/v1/catalog", headers=_auth()).text,
            _post_install(client).text,
            client.get("/daemon/v1/agents/notes/install-status", headers=_auth()).text,
            client.delete("/daemon/v1/agents/notes", headers=_auth()).text,
        ]

    for body in bodies:
        assert secret not in body
        assert '"token"' not in body
    assert secret not in caplog.text


# ===========================================================================
# `gaia hub` CLI wiring
# ===========================================================================


def test_cli_parses_the_hub_subcommands():
    from gaia.cli import build_parser

    parser = build_parser()
    listed = parser.parse_args(["hub", "list", "--installed"])
    assert (listed.action, listed.hub_action, listed.installed) == ("hub", "list", True)

    inst = parser.parse_args(["hub", "install", "notes", "--version", "0.5.0"])
    assert (inst.action, inst.hub_action, inst.agent_id, inst.version) == (
        "hub",
        "install",
        "notes",
        "0.5.0",
    )

    rm = parser.parse_args(["hub", "uninstall", "notes"])
    assert (rm.action, rm.hub_action, rm.agent_id) == ("hub", "uninstall", "notes")


class _CannedResp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


def _canned_cli(monkeypatch, responses):
    """Drive the CLI handlers against a scripted sequence of daemon responses."""
    from gaia import cli as cli_mod

    class _Calls(list):
        """(method, path) tuples, with the request bodies alongside."""

        bodies: list = []

    calls = _Calls()
    bodies: list = []
    calls.bodies = bodies
    seq = list(responses)

    def _request(inst, method, path, **kwargs):
        calls.append((method, path))
        bodies.append(kwargs.get("json_body"))
        return seq.pop(0)

    monkeypatch.setattr(cli_mod, "_hub_daemon", lambda: object())
    monkeypatch.setattr(cli_mod, "_hub_request", _request)
    monkeypatch.setattr(cli_mod.time, "sleep", lambda _s: None)
    return cli_mod, calls


def test_cli_install_polls_until_completed(monkeypatch, capsys):
    import argparse

    cli_mod, calls = _canned_cli(
        monkeypatch,
        [
            _CannedResp(202, {"agent_id": "notes", "status": "queued"}),
            _CannedResp(
                200, {"status": "running", "phase": "downloading", "percent": 30}
            ),
            _CannedResp(
                200,
                {
                    "status": "completed",
                    "phase": "completed",
                    "percent": 100,
                    "version": "0.5.0",
                },
            ),
        ],
    )
    cli_mod._handle_hub_install(argparse.Namespace(agent_id="notes", version=None))

    out = capsys.readouterr().out
    assert "installed" in out and "0.5.0" in out
    assert calls[0] == ("POST", "/daemon/v1/agents/notes/install")
    assert calls[1] == ("GET", "/daemon/v1/agents/notes/install-status")


def test_cli_sends_trusted_only_when_the_flag_is_given(monkeypatch, capsys):
    """`--trust` is the user's opt-in: the CLI must never send true without it."""
    import argparse

    cli_mod, calls = _canned_cli(
        monkeypatch,
        [
            _CannedResp(202, {"agent_id": "notes", "status": "queued"}),
            _CannedResp(
                200, {"status": "completed", "phase": "completed", "version": "0.5.0"}
            ),
        ],
    )
    cli_mod._handle_hub_install(
        argparse.Namespace(agent_id="notes", version=None, trusted=True)
    )
    assert calls.bodies[0] == {"version": None, "trusted": True}

    cli_mod, calls = _canned_cli(
        monkeypatch,
        [_CannedResp(403, {"detail": "'notes' is a non-verified agent ... --trust"})],
    )
    with pytest.raises(SystemExit) as exc:
        cli_mod._handle_hub_install(
            argparse.Namespace(agent_id="notes", version=None, trusted=False)
        )
    assert exc.value.code == 1
    assert calls.bodies[0] == {"version": None, "trusted": False}
    err = capsys.readouterr().err
    assert "non-verified" in err
    assert "gaia hub install notes --trust" in err  # names the exact remedy


def test_cli_install_failure_exits_1_with_the_reason(monkeypatch, capsys):
    import argparse

    cli_mod, _ = _canned_cli(
        monkeypatch,
        [
            _CannedResp(202, {"agent_id": "notes", "status": "queued"}),
            _CannedResp(
                200,
                {
                    "status": "failed",
                    "phase": "failed",
                    "percent": 0,
                    "error": "Artifact checksum mismatch",
                },
            ),
        ],
    )
    with pytest.raises(SystemExit) as exc:
        cli_mod._handle_hub_install(argparse.Namespace(agent_id="notes", version=None))
    assert exc.value.code == 1
    assert "checksum mismatch" in capsys.readouterr().out


def test_cli_uninstall_reports_the_daemon_detail_and_exits_1(monkeypatch, capsys):
    import argparse

    cli_mod, calls = _canned_cli(
        monkeypatch, [_CannedResp(500, {"detail": "pid 4242 survived the tree-kill"})]
    )
    with pytest.raises(SystemExit) as exc:
        cli_mod._handle_hub_uninstall(argparse.Namespace(agent_id="notes"))
    assert exc.value.code == 1
    assert "4242" in capsys.readouterr().out
    assert calls == [("DELETE", "/daemon/v1/agents/notes")]


def test_cli_list_installed_asks_the_daemon_for_local_state(monkeypatch, capsys):
    import argparse

    cli_mod, calls = _canned_cli(
        monkeypatch,
        [_CannedResp(200, {"agents": [], "offline": False, "source": "local"})],
    )
    cli_mod._handle_hub_list(argparse.Namespace(installed=True, refresh=False))
    assert calls == [("GET", "/daemon/v1/catalog?installed_only=true")]


def test_cli_list_never_prints_a_token_even_if_one_appears_in_the_body(
    monkeypatch, capsys
):
    """Defense in depth: the renderer touches named fields only, so a token
    smuggled into a catalog entry can never reach the terminal."""
    import argparse

    from gaia import cli as cli_mod

    secret = "SIDECAR-BEARER-DO-NOT-LEAK"

    class _Resp:
        status_code = 200

        @staticmethod
        def json():
            return {
                "agents": [
                    {
                        "id": "notes",
                        "name": "Email Triage",
                        "latest_version": "0.5.0",
                        "installed": True,
                        "installed_version": "0.5.0",
                        "download_size_bytes": 32578800,
                        "token": secret,
                    }
                ],
                "offline": False,
                "unsupervised_filtered": [],
            }

    monkeypatch.setattr(cli_mod, "_hub_daemon", lambda: object())
    monkeypatch.setattr(
        cli_mod, "_hub_request", lambda *a, **k: _Resp()  # noqa: ARG005
    )
    cli_mod._handle_hub_list(argparse.Namespace(installed=False))

    out = capsys.readouterr().out
    assert "notes" in out and "0.5.0" in out
    assert secret not in out


# ===========================================================================
# min_gaia_version — never offer or install a version this core cannot run
# ===========================================================================


def _two_version_hub(newest_floor: str) -> dict:
    """notes 0.5.0 runs on any recent core; 0.6.0 needs *newest_floor*."""
    files = _hub_files()
    manifest = _manifest()
    manifest["versions"]["0.5.0"]["min_gaia_version"] = "0.22.0"
    newest = json.loads(json.dumps(manifest["versions"]["0.5.0"]))
    newest["version"] = "0.6.0"
    newest["min_gaia_version"] = newest_floor
    for art in [newest["artifact"], *newest["artifacts"]]:
        art["path"] = art["path"].replace("/0.5.0/", "/0.6.0/")
    manifest["versions"]["0.6.0"] = newest
    manifest["latest_version"] = "0.6.0"
    manifest["min_gaia_version"] = newest_floor
    files["/agents/notes/manifest.json"] = json.dumps(manifest).encode()

    index = _index(("notes",))
    index["agents"][0].update(
        latest_version="0.6.0",
        min_gaia_version=newest_floor,
        min_gaia_versions={"0.5.0": "0.22.0", "0.6.0": newest_floor},
    )
    files["/index.json"] = json.dumps(index).encode()
    return files


def test_catalog_does_not_offer_an_update_this_core_cannot_run(
    monkeypatch, install_root
):
    _write_sentinel(install_root, "notes", "0.5.0")
    _patch_hub(monkeypatch, _RecordingFetcher(_two_version_hub("99.0.0")))
    client = _client(_FakeRegistry())

    entry = client.get("/daemon/v1/catalog", headers=_auth()).json()["agents"][0]
    assert entry["latest_version"] == "0.6.0"
    assert entry["update_available"] is False
    assert entry["installable_version"] == "0.5.0"
    assert entry["requires_gaia_version"] == "99.0.0"


def test_install_takes_the_newest_version_this_core_runs(monkeypatch, install_root):
    fetcher = _RecordingFetcher(_two_version_hub("99.0.0"))
    _patch_hub(monkeypatch, fetcher)
    client = _client(_FakeRegistry())

    assert _post_install(client).status_code == 202
    status = client.get(
        "/daemon/v1/agents/notes/install-status", headers=_auth()
    ).json()
    assert status["status"] == "completed"
    assert status["version"] == "0.5.0"
    assert not any("/0.6.0/" in url for url in fetcher.calls)


def test_install_of_a_version_needing_a_newer_core_is_409_before_any_stop(
    monkeypatch, install_root
):
    fetcher = _RecordingFetcher(_two_version_hub("99.0.0"))
    _patch_hub(monkeypatch, fetcher)
    registry = _FakeRegistry()
    client = _client(registry)

    r = _post_install(client, version="0.6.0")
    assert r.status_code == 409
    assert "GAIA 99.0.0" in r.json()["detail"]
    assert "pip install --upgrade amd-gaia" in r.json()["detail"]
    # The running sidecar was never stopped and nothing was downloaded.
    assert registry.stop_calls == []
    assert not any(ARTIFACT_NAME in c for c in fetcher.calls)


def test_cold_fetch_of_the_flagship_names_gaia_init(monkeypatch, install_root):
    """The flagship installs with `gaia init`, which installs it whenever no
    sentinel is on disk; the daemon reads that install on the next start."""
    from gaia.daemon.sidecars import fetch as fetchmod
    from gaia.daemon.sidecars.errors import BinaryNotFoundError

    monkeypatch.setattr(
        "gaia.daemon.sidecars.platform.default_lock_path",
        lambda agent_id="notes": install_root / "missing" / "binaries.lock.json",
    )
    with pytest.raises(BinaryNotFoundError) as exc_info:
        fetchmod.fetch_binary(
            out_dir=install_root / "gaia",
            platform_key=PLATFORM_KEY,
            agent_dir_name="gaia",
        )
    msg = str(exc_info.value)
    assert "`gaia init`" in msg
    assert "gaia hub install gaia" not in msg


@pytest.mark.parametrize(
    "agent_id, expected",
    [("gaia", "gaia init"), ("notes", None)],
)
def test_install_command_names_init_only_for_the_flagship(agent_id, expected):
    from gaia.daemon.sidecars.fetch import install_command

    assert install_command(agent_id) == expected


@pytest.mark.parametrize("marker", ["1", "true", "0", " "])
def test_cli_hub_install_refuses_an_agent_started_process(monkeypatch, capsys, marker):
    """The daemon installs unmarked, so the caller's agent marker is checked first."""
    import argparse

    from gaia.skills.human_only import AGENT_CHILD_ENV

    cli_mod, calls = _canned_cli(
        monkeypatch, [_CannedResp(202, {"agent_id": "notes", "status": "queued"})]
    )
    monkeypatch.setenv(AGENT_CHILD_ENV, marker)
    with pytest.raises(SystemExit) as exc:
        cli_mod._handle_hub_install(
            argparse.Namespace(agent_id="notes", version=None, trusted=True)
        )
    assert exc.value.code == 1
    assert calls == []  # never reached the daemon
    assert "own terminal" in capsys.readouterr().err


def test_cli_hub_install_refuses_inside_an_in_process_agent_tool(monkeypatch, capsys):
    import argparse

    from gaia.skills.human_only import AGENT_CHILD_ENV, agent_tool_running

    cli_mod, calls = _canned_cli(
        monkeypatch, [_CannedResp(202, {"agent_id": "notes", "status": "queued"})]
    )
    monkeypatch.delenv(AGENT_CHILD_ENV, raising=False)
    with agent_tool_running(), pytest.raises(SystemExit):
        cli_mod._handle_hub_install(argparse.Namespace(agent_id="notes", version=None))
    assert calls == []
