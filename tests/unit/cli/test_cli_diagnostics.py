# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``gaia diagnostics`` bundles the logs a bug report needs, and no secrets."""

import argparse
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from unittest.mock import Mock

import pytest

LEMONADE_KEY = "lemonade-key-must-not-ship"
DAEMON_TOKEN = "daemon-token-must-not-ship"


@pytest.fixture
def install(tmp_path, monkeypatch):
    """A GAIA home with a daemon, embedded Lemonade, sidecar and UI backend."""
    gaia_dir = tmp_path / ".gaia"
    daemon_dir = tmp_path / "daemon-home"
    for d in (gaia_dir / "lemonade", gaia_dir / "agents/gaia/logs", daemon_dir):
        d.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setenv("GAIA_HOME", str(gaia_dir))
    monkeypatch.delenv("GAIA_LOG_FILE", raising=False)
    monkeypatch.setenv("GAIA_DAEMON_HOME", str(daemon_dir))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)

    (gaia_dir / "gaia.log").write_bytes(b"gaia\n")
    (gaia_dir / "electron-updater.log").write_bytes(b"updater\n")
    (daemon_dir / "daemon.log").write_bytes(b"daemon\n")
    (daemon_dir / "daemon.log.1").write_bytes(b"daemon older\n")
    (daemon_dir / "instance.json").write_text(
        json.dumps({"pid": os.getpid(), "port": 51001, "token": DAEMON_TOKEN}),
        encoding="utf-8",
    )
    (gaia_dir / "lemonade" / "lemond.log").write_bytes(b"lemond\n")
    (gaia_dir / "lemonade" / "state.json").write_text(
        json.dumps({"pid": os.getpid(), "port": 51002, "api_key": LEMONADE_KEY}),
        encoding="utf-8",
    )
    sidecar = gaia_dir / "agents" / "gaia" / "logs" / "sidecar-51003.log"
    sidecar.write_bytes(b"sidecar\n")
    (gaia_dir / "backend.pid").write_text("4242\n", encoding="utf-8")
    (gaia_dir / "backend-pids").mkdir()
    (gaia_dir / "backend-pids" / "777.pid").write_text("4343", encoding="utf-8")

    calls = []

    def fake_run(cmd, **_):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    from gaia import cli

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    return tmp_path, calls


def _bundle(tmp_path, no_logs=False):
    from gaia import cli

    out = tmp_path / "bundle.tgz"
    cli.handle_diagnostics_command(argparse.Namespace(output=str(out), no_logs=no_logs))
    with tarfile.open(out) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


def test_bundles_daemon_lemonade_and_sidecar_logs(install):
    tmp_path, _ = install
    members = _bundle(tmp_path)

    assert {
        "gaia.log",
        "electron-updater.log",
        "host/daemon.log",
        "host/daemon.log.1",
        "lemonade/lemond.log",
        "agents/gaia/logs/sidecar-51003.log",
    } <= set(members)
    assert members["lemonade/lemond.log"] == b"lemond\n"


def test_a_moved_home_bundles_its_logs_and_the_older_ones(install, monkeypatch):
    tmp_path, _ = install
    logs = tmp_path / ".gaia" / "logs"
    logs.mkdir()
    (logs / "gaia-tui.log").write_bytes(b"older\n")
    moved = tmp_path / "moved"
    (moved / "logs").mkdir(parents=True)
    (moved / "logs" / "gaia-tui.log").write_bytes(b"current\n")
    monkeypatch.setenv("GAIA_HOME", str(moved))

    members = _bundle(tmp_path)
    assert members["logs/gaia-tui.log"] == b"current\n"
    assert members["older-logs/gaia-tui.log"] == b"older\n"


def test_no_secrets_and_no_state_files(install):
    tmp_path, _ = install
    members = _bundle(tmp_path)

    assert not any(name.endswith(("state.json", "instance.json")) for name in members)
    for blob in members.values():
        assert LEMONADE_KEY.encode() not in blob
        assert DAEMON_TOKEN.encode() not in blob


def test_no_logs_omits_every_log(install):
    tmp_path, _ = install
    members = _bundle(tmp_path, no_logs=True)

    assert not [name for name in members if ".log" in name]
    assert "LOGS-OMITTED.txt" in members


def test_macos_uses_macos_tools_and_gaias_real_ports(install, monkeypatch):
    tmp_path, calls = install
    # Only change the CLI's tool selection. GPU and PID checks need the real OS.
    monkeypatch.setattr("gaia.cli.sys", Mock(wraps=sys, platform="darwin"))
    info = _bundle(tmp_path)["system-info.txt"].decode()

    tools = {cmd[0] for cmd in calls}
    assert "lsb_release" not in tools and "ss" not in tools
    assert ["sw_vers"] in calls
    assert ["lsof", "-nP", "-iTCP:51001", "-sTCP:LISTEN"] in calls
    assert ["lsof", "-nP", "-iTCP:51002", "-sTCP:LISTEN"] in calls
    assert ["lsof", "-nP", "-a", "-p", "4242", "-iTCP", "-sTCP:LISTEN"] in calls
    assert not any("4200" in " ".join(cmd) for cmd in calls)
    assert "daemon: pid=" in info and "port=51001" in info
    assert "lemonade: pid=" in info and "port=51002" in info
    assert "ui backend: pid=4242" in info
    assert "ui backend: pid=4343" in info


def test_linux_keeps_its_tools(install, monkeypatch):
    tmp_path, calls = install
    monkeypatch.setattr("gaia.cli.sys", Mock(wraps=sys, platform="linux"))
    _bundle(tmp_path)

    assert ["lsb_release", "-a"] in calls
    assert ["ss", "-tlnp"] in calls
    assert ["sw_vers"] not in calls


def test_windows_skips_posix_tools(install, monkeypatch):
    tmp_path, calls = install
    monkeypatch.setattr("gaia.cli.sys", Mock(wraps=sys, platform="win32"))
    _bundle(tmp_path)

    tools = {cmd[0] for cmd in calls}
    assert tools == {"cmd", "netstat"}


def test_logs_are_redacted_for_sharing(install, monkeypatch):
    tmp_path, _ = install
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw-key-must-not-ship")
    gaia_dir = tmp_path / ".gaia"
    (gaia_dir / "gaia.log").write_bytes(
        b"sent Authorization: Bearer abcdef1234567\nused fw-key-must-not-ship\nplain\n"
    )
    (gaia_dir / "lemonade" / "lemond.log").write_bytes(
        f"started with {LEMONADE_KEY}\n".encode()
    )
    members = _bundle(tmp_path)

    assert members["gaia.log"] == (
        b"sent Authorization: [redacted]\nused [redacted]\nplain\n"
    )
    assert LEMONADE_KEY.encode() not in members["lemonade/lemond.log"]


def test_a_damaged_config_still_bundles_redacted_logs(install, monkeypatch):
    from gaia import config

    tmp_path, _ = install
    gaia_dir = tmp_path / ".gaia"
    (gaia_dir / "config.json").write_text("{bad", encoding="utf-8")
    monkeypatch.setattr(config, "GAIA_CONFIG_FILE", gaia_dir / "config.json")
    (gaia_dir / "gaia.log").write_bytes(b"sent Authorization: Bearer abcdef1234567\n")
    members = _bundle(tmp_path)

    assert members["gaia.log"] == b"sent Authorization: [redacted]\n"


def test_bundles_failure_records_but_not_with_no_logs(install):
    tmp_path, _ = install
    failures = tmp_path / ".gaia" / "failures"
    failures.mkdir()
    (failures / "GF-20261104-192233-3f2a.json").write_text("{}", encoding="utf-8")
    (failures / "notes.json").write_text("{}", encoding="utf-8")

    assert "failures/GF-20261104-192233-3f2a.json" in _bundle(tmp_path)
    assert "failures/notes.json" not in _bundle(tmp_path)
    assert not any(n.startswith("failures/") for n in _bundle(tmp_path, no_logs=True))


def test_failure_records_are_redacted_for_sharing(install):
    tmp_path, _ = install
    failures = tmp_path / ".gaia" / "failures"
    failures.mkdir()
    (failures / "GF-20261104-192233-3f2a.json").write_text(
        '{"log_tail": "sent Authorization: Bearer abcdef1234567"}', encoding="utf-8"
    )
    record = _bundle(tmp_path)["failures/GF-20261104-192233-3f2a.json"]

    assert b"abcdef1234567" not in record
    assert b"[redacted]" in record


def test_a_private_skill_is_left_out_of_every_file(install):
    from gaia.skills.lock import LockEntry, SkillLock

    tmp_path, _ = install
    gaia_dir = tmp_path / ".gaia"
    (gaia_dir / "skills").mkdir()
    lock = SkillLock.load(gaia_dir / "skills")
    lock.record(
        LockEntry(name="acme-tracker", version="1", source="captured", captured=True)
    )
    lock.save()
    line = b"ran acme-tracker --query plan\n"
    (gaia_dir / "gaia.log").write_bytes(b"gaia\n" + line)
    (tmp_path / "daemon-home" / "daemon.log").write_bytes(line)
    (gaia_dir / "setup-report.json").write_text(
        json.dumps({"skill": "acme-tracker"}), encoding="utf-8"
    )

    members = _bundle(tmp_path)
    assert members["gaia.log"].startswith(b"gaia\n")
    assert not [name for name, blob in members.items() if b"acme" in blob]


def test_no_bundle_when_private_skills_cant_be_told_apart(install, capsys):
    tmp_path, _ = install
    (tmp_path / ".gaia" / "skills").mkdir()
    (tmp_path / ".gaia" / "skills" / "skill-lock.json").write_text("{broken")
    with pytest.raises(SystemExit):
        _bundle(tmp_path)
    assert not (tmp_path / "bundle.tgz").exists()
    assert "private" in capsys.readouterr().out
