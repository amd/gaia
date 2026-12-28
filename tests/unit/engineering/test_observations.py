# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Automatic proposals have separate permission, source and budget limits."""

import errno
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from gaia import developer_mode
from gaia.engineering import coder, native
from gaia.engineering.observations import WINDOW, Proposals


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    monkeypatch.setenv("GAIA_ENGINEERING_HOME", str(tmp_path / "private"))
    monkeypatch.setattr(developer_mode, "saved_coder", lambda: "gaia")
    return native.EngineeringHost()


@pytest.mark.parametrize("model", developer_mode.CODER_MODELS)
def test_background_trigger_uses_only_categories_and_never_executes_the_patch(
    host, monkeypatch, model
):
    monkeypatch.setattr(developer_mode, "saved_coder_model", lambda: model)
    calls = []

    def collect(*args, **kwargs):
        calls.append((args, kwargs))
        return {"fix_id": "a" * 32}

    monkeypatch.setattr(host.repairs, "start", collect)
    auto = Proposals(host.repairs)
    assert auto.status() == {"enabled": False, "remaining": 2}
    a, b = native.Finding("inbox", "failed"), native.Finding("files", "slow")
    host.observe([a])
    host.observe([a])
    assert not calls
    auto.configure(True)
    host.observe([b, b])
    assert not calls
    host.observe([b, a])
    assert calls == [
        (
            (b, "gaia", model),
            {"run_tests": False, "automatic": True},
        )
    ]
    host.observe([b])
    assert len(calls) == 1
    host.observe([a])
    assert len(calls) == 2
    assert auto.status()["remaining"] == 0
    auto.configure(False)
    auto.configure(True)
    assert auto.status()["remaining"] == 0
    assert native.EngineeringHost().execute("engineering_status", {})["findings"] == []


def test_an_absent_file_keeps_context_but_never_starts_an_automatic_proposal(host):
    auto = Proposals(host.repairs)
    auto.configure(True)
    for _ in range(3):
        assert not auto.observe([native.Finding("files", "missing")])
    assert auto.status()["remaining"] == 2
    assert host.findings.list()[0]["count"] == 3
    assert not host.repairs.list()


def test_unresolved_category_does_not_spend_again_when_the_daily_limit_resets(
    host, monkeypatch
):
    jobs = []
    monkeypatch.setattr(
        host.repairs, "start", lambda event, *a, **kw: jobs.append(event.code)
    )
    auto = Proposals(host.repairs)
    auto.configure(True)
    event = native.Finding("inbox", "failed")
    auto.observe([event])
    auto.observe([event])
    tomorrow = time.time() + WINDOW + 1
    monkeypatch.setattr("gaia.engineering.observations.time.time", lambda: tomorrow)
    auto = Proposals(host.repairs)
    auto.observe([event])
    assert jobs == [event.code]
    assert auto.status()["remaining"] == 2
    assert host.findings.list()[0]["count"] == 3
    auto.dismiss(event.code)
    assert not host.findings.list()
    auto.observe([event])
    assert jobs == [event.code]
    auto.observe([event])
    assert jobs == [event.code, event.code]
    auto.dismiss(event.code)
    auto.observe([event])
    auto.observe([event])
    assert len(jobs) == 2
    assert auto.status()["remaining"] == 1


def test_shared_rate_limit_survives_concurrent_chats(host, monkeypatch):
    auto = Proposals(host.repairs)
    auto.configure(True)
    events = [native.Finding(area, "failed") for area in ("skills", "inbox", "files")]
    calls = []

    def collect(event, *args, **kwargs):
        calls.append(event.code)
        return {"fix_id": "a" * 32}

    monkeypatch.setattr(host.repairs, "start", collect)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: auto.observe(events), range(5)))
    assert len(set(calls)) == len(calls) == 2
    tomorrow = time.time() + WINDOW + 1
    monkeypatch.setattr("gaia.engineering.observations.time.time", lambda: tomorrow)
    assert auto.status()["remaining"] == 2
    auto.observe(events)
    assert len(set(calls)) == len(calls) == 3


def test_a_disabled_or_ineligible_actor_cannot_reuse_a_grant(host, monkeypatch):
    auto = Proposals(host.repairs)
    model = developer_mode.ULTRAFAST_MODEL
    monkeypatch.setattr(developer_mode, "saved_coder_model", lambda: model)
    task = native.Finding("files", "failed")
    with pytest.raises(PermissionError):
        host.repairs.start(task, "gaia", model, run_tests=False, automatic=True)
    auto.configure(True)
    with pytest.raises(PermissionError):
        host.repairs.start(task, "gaia", model, run_tests=True, automatic=True)
    with pytest.raises(PermissionError):
        host.repairs.start(
            task,
            "gaia",
            developer_mode.RECOMMENDED_MODEL,
            run_tests=False,
            automatic=True,
        )
    monkeypatch.setattr(developer_mode, "saved_coder", lambda: "claude-code")
    with pytest.raises(PermissionError):
        auto.require()
    with pytest.raises(ValueError):
        auto.configure(True)
    auto.configure(False)
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "0")
    with pytest.raises(PermissionError):
        auto.observe([task])
    with pytest.raises(PermissionError):
        native.EngineeringHost()


def test_coder_cleans_up_when_a_stopped_child_briefly_holds_a_file(
    tmp_path, monkeypatch
):
    import tempfile

    cleanup = tempfile.TemporaryDirectory.cleanup
    attempts = []

    def busy_once(folder):
        if Path(folder.name).name.startswith("gaia-coder-"):
            attempts.append(Path(folder.name))
            if len(attempts) == 1:
                raise PermissionError(errno.EACCES, "private-output")
        cleanup(folder)

    def stop(*args, **kwargs):
        raise coder.process_tree.Stopped("private-diagnostic")

    monkeypatch.setattr(tempfile.TemporaryDirectory, "cleanup", busy_once)
    monkeypatch.setattr(coder.process_tree, "launch", stop)
    with pytest.raises(coder.CoderError, match="revoked"):
        coder._run_coder(
            ["unused"],
            require=lambda: None,
            cwd=tmp_path,
            env={},
            timeout=5,
            input="synthetic",
        )
    assert len(attempts) == 2 and not attempts[-1].exists()


def test_worker_revocation_stops_an_active_process(host, tmp_path):
    auto = Proposals(host.repairs)
    auto.configure(True)
    calls = []

    def require():
        calls.append(1)
        if len(calls) == 3:
            auto.configure(False)
        auto.require()

    from gaia.engineering.isolation import isolated_profile

    start = time.monotonic()
    with isolated_profile() as env, pytest.raises(coder.CoderError, match="revoked"):
        coder._run_coder(
            [sys.executable, "-c", "import time;time.sleep(25)"],
            require=require,
            cwd=str(tmp_path),
            timeout=20,
            env=env,
            input="synthetic",
        )
    assert time.monotonic() - start < 12
