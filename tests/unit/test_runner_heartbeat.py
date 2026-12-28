# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""A shared pool can answer while jobs for a specific platform stay queued."""

import json
from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _jobs(filename):
    return yaml.safe_load((WORKFLOWS / filename).read_text(encoding="utf-8"))["jobs"]


def _probes():
    heartbeat = _jobs("runner_heartbeat.yml")["heartbeat"]
    assert heartbeat["runs-on"] == "${{ fromJSON(matrix.labels) }}"
    rows = heartbeat["strategy"]["matrix"]["include"]
    probes = {row["runner"]: json.loads(row["labels"]) for row in rows}
    assert len(probes) == len(rows)
    return probes


def test_pool_probes_keep_their_names_and_labels():
    probes = _probes()
    for pool in ("devlab-dispatch", "xsj-dispatch"):
        assert probes[pool] == ["self-hosted", pool]


@pytest.mark.parametrize(
    "probe, workflow, job",
    [
        ("linux-strix-halo", "test_linux_strix_halo.yml", "user-issues"),
        ("linux-strix-halo", "test_npu_agent_chat.yml", "linux"),
        ("windows-strix-halo", "test_npu_agent_chat.yml", "windows"),
        ("windows-strix-halo", "eval_flagship.yml", "agent-eval"),
        ("windows-strix-point", "eval_retrieval.yml", "retrieval-benchmark"),
        ("windows-strix-point", "build_cpp.yml", "integration-test"),
    ],
)
def test_hardware_probe_requires_every_job_label(probe, workflow, job):
    labels = _probes()[probe]
    assert len(labels) == 4
    assert labels == _jobs(workflow)[job]["runs-on"]


def test_watchdog_and_monitor_identify_each_probe_independently():
    jobs = _jobs("runner_heartbeat.yml")
    heartbeat = jobs["heartbeat"]
    assert heartbeat["strategy"]["fail-fast"] is False
    assert heartbeat["name"] == "heartbeat (${{ matrix.runner }})"
    assert 'startswith("heartbeat ")' in jobs["watchdog"]["steps"][0]["run"]
    upload = next(s for s in heartbeat["steps"] if "uses" in s)
    assert upload["with"]["name"] == "heartbeat-${{ matrix.runner }}"
    assert upload["with"]["path"] == "heartbeat-${{ matrix.runner }}.txt"

    steps = _jobs("monitor_selfhosted_runners.yml")["check"]["steps"]
    scripts = {s["id"]: s["run"] for s in steps if "id" in s}
    assert ".jobs.heartbeat.strategy.matrix.include" in scripts["runners"]
    assert ".runner" in scripts["runners"]
    assert "steps.runners.outputs.names" in scripts["check"]
    assert "artifacts?name=heartbeat-$r&" in scripts["check"]
    assert any(
        s.get("if") == "failure() && steps.check.outputs.missing != ''" for s in steps
    )
