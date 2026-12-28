# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Observe workers in other GAIA sessions without storing process details."""

import os
import time

import pytest

from gaia.engineering.repairs import Repairs
from gaia.engineering.repository import repository_lock
from gaia.engineering.self_test import SelfTests
from gaia.engineering.service import EngineeringService


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_DEVELOPER_MODE", "1")
    return Repairs(EngineeringService(tmp_path / "dev", developer_mode=True))


@pytest.mark.parametrize("state", ["running", "checking", "self-test"])
def test_abandoned_work_is_detected_without_a_pid_or_timer(manager, state):
    if state == "self-test":
        reader = SelfTests(manager)
        key = reader._create("quick", False)["test_id"]
    else:
        reader = manager
        record = manager.create(None, "gaia")
        key = record["fix_id"]
        manager.save(record, status=state)
    path = reader.path(key)
    lease = path.with_suffix(".lock" if state == "checking" else ".active")
    # A job may take hours on a busy machine. A live owner must never lose it.
    with repository_lock(lease):
        os.utime(path, (1, 1))
        assert reader.get(key)["status"] in ("running", "checking")
        assert reader.list()[0]["status"] in ("running", "checking")
    result = reader.get(key)
    assert (
        result["status"]
        == {"checking": "failed_checks", "running": "failed", "self-test": "error"}[
            state
        ]
    )
    assert not result.get("verified")
    assert result["failure_kind"] == "interrupted"
    assert "pid" not in result
    assert reader.list()[0] == result


def test_chained_check_is_owned_between_verification_locks(manager):
    job = manager.create(None, "gaia")
    path = manager.path(job["fix_id"])
    with repository_lock(path.with_suffix(".active")):
        # The previous verification is complete and the correction worker
        # still owns this job. A reader must not report an interrupted run.
        with repository_lock(path.with_suffix(".lock")):
            manager.save(job, status="checking", attempts=2)
        os.utime(path, (1, 1))
        assert manager.list()[0] == job
    assert manager.get(job["fix_id"])["failure_kind"] == "interrupted"


def test_never_scheduled_job_expires_but_publishing_remains_recoverable(manager):
    item = manager.create(None, "gaia")
    key = item["fix_id"]
    assert manager.get(key)["status"] == "running"
    old = time.time() - 60
    os.utime(manager.path(key), (old, old))
    assert manager.get(key)["status"] == "failed"
    manager.save(item, status="publishing")
    os.utime(manager.path(key), (old, old))
    assert manager.get(key)["status"] == "publishing"
