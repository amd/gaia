# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The engineering service behind gaiacpp, without contacting coding apps."""

import io
import json
import time

import pytest

from gaia import developer_mode
from gaia.engineering import native


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_ENGINEERING_HOME", str(tmp_path / "jobs"))
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    return native.EngineeringHost()


def test_self_tests_only_start_with_exact_fresh_permission(host, monkeypatch):
    action = "start_gaia_self_test"
    with pytest.raises(ValueError):
        host.prepare(action, {"suite": "arbitrary", "repair": True})
    approved = host.prepare(
        action, {"suite": "all", "repair": True, "scope": "private-78"}
    )
    assert "Fireworks" in approved["scope"] and "private-78" not in str(approved)
    with pytest.raises(PermissionError):
        host.execute(action, dict(approved, suite="quick"))
    called = []

    def start(tests, suite, *, repair):
        called.append((suite, repair))
        return tests._create(suite, repair)

    monkeypatch.setattr(native.SelfTests, "start", start)
    shown = host.prepare(action, {"suite": "quick"})
    assert host.execute(action, shown)["status"] == "running"
    assert called == [("quick", False)]
    assert len(host.execute("engineering_status", {})["self_tests"]) == 1
    assert not native.EngineeringHost().execute("engineering_status", {})["self_tests"]
    with pytest.raises(PermissionError):
        host.execute(action, shown)


def test_approval_is_one_use_and_cannot_change_the_recipient(host):
    action = "share_engineering_context"
    shown = host.prepare(
        action,
        dict(
            summary="Inbox timeout for private-user",
            backend="codex",
            context="private-marker",
            disclosure="trust me",
        ),
    )
    assert "model provider" in shown["disclosure"]
    assert "private" not in str(shown)
    assert shown["summary"] == "inbox/timeout"
    with pytest.raises(PermissionError):
        host.execute(action, dict(shown, backend="claude"))
    with pytest.raises(PermissionError):
        host.execute(action, shown)
    assert not list(host.service.store.jobs.iterdir())


def test_revision_and_coding_app_are_from_the_store(host):
    job = host.service.store.create("claude", "symptom", "context", {})
    action = "append_engineering_context"
    shown = host.prepare(
        action,
        dict(
            job_id=job["id"], context="inbox update private-marker", recipient="codex"
        ),
    )
    assert "private-marker" not in str(shown)
    assert shown["recipient"] == "claude"
    assert host.execute(action, shown)["revision"] > job["revision"]
    with pytest.raises(PermissionError):
        host.execute(action, shown)
    action = "approve_engineering_code"
    shown = host.prepare(action, dict(job_id=job["id"], revision=0))
    assert shown["revision"] > job["revision"]
    host.service.append(job["id"], "changed after the prompt")
    with pytest.raises((ValueError, PermissionError, RuntimeError)):
        host.execute(action, shown)
    assert not host.service.status(job["id"])["code_approved"]


@pytest.mark.parametrize(
    "kind", ["limit", "timeout", "source_or_privacy", "no_changes", "private-details"]
)
def test_status_has_safe_recovery_guidance(host, kind):
    item = host.repairs.create(None, "gaia")
    host.repairs.save(
        item, status="failed", failure_kind=kind, error="private-diagnostic"
    )
    chat = host._fix_status(item["fix_id"])
    assert "private-" not in str(chat)
    if kind == "private-details":
        assert "prerequisites" in chat["error"]
    else:
        assert "prerequisites" not in chat["error"]


def test_status_never_returns_publication_or_local_diagnostics_to_chat(host):
    item = host.repairs.create(None, "gaia")
    key = item["fix_id"]
    host.fixes.add(key)
    host.repairs.save(
        item,
        status="failed",
        error="private-error",
        approval="private-approval",
        pr="private-url",
        scenes=["private-scene"],
        commit="private-sha",
    )
    for args in ({}, dict(fix_id=key)):
        result = host.execute("gaia_fix_status", args)
        assert "failed" in str(result)
        assert "private-" not in str(result)


def test_background_fix_keeps_approved_coder_and_reports_failures(host, monkeypatch):
    monkeypatch.setattr(
        native.coder, "coder_command", lambda *args: ([], "approved-model")
    )

    calls = []

    def fail(problem, coder, model, **kwargs):
        calls.append((problem, coder, model))
        raise RuntimeError("private-user entered a personal code")

    monkeypatch.setattr(native.coder, "start_fix", fail)
    action = "start_gaia_fix"
    shown = host.prepare(
        action,
        dict(problem="fix this for private-user", coder="gaia"),
        previous="inbox/failed",
    )
    assert "private-user" not in str(shown)
    assert shown["finding"] == "inbox/failed"
    result = host.execute(action, shown)
    deadline = time.monotonic() + 3
    while result["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.01)
        result = host.execute("gaia_fix_status", dict(fix_id=result["fix_id"]))
    assert result["status"] == "failed"
    assert "prerequisites" in result["error"]
    assert calls == [(shown["problem"], "gaia", "approved-model")]
    assert "private-user" not in str(result)
    assert all(
        "private-user" not in p.read_text() for p in host.service.root.rglob("*.json")
    )


@pytest.mark.parametrize(
    "enabled,model,accepted",
    [
        ("0", developer_mode.RECOMMENDED_MODEL, False),
        ("1", "local", False),
        ("1", developer_mode.RECOMMENDED_MODEL, True),
    ],
)
def test_protocol_rechecks_the_launch_and_chat_before_creating_a_store(
    tmp_path, monkeypatch, enabled, model, accepted
):
    root = tmp_path / "private"
    monkeypatch.setenv("GAIA_ENGINEERING_HOME", str(root))
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", enabled)
    request = dict(
        id=2,
        method="execute",
        params=dict(model=model, name="engineering_status", args={}),
    )
    output = io.StringIO()
    native.serve([json.dumps(request)], output)
    reply = json.loads(output.getvalue())
    assert reply["id"] == 2
    assert ("result" in reply) == accepted
    assert root.exists() == accepted
