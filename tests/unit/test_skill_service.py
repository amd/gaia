# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Native package helper delegates only audited operations."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.skill_service import SkillService
from gaia.skills import hub, install


@pytest.fixture
def packages(tmp_path, monkeypatch):
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GAIA_ALLOWED_PATHS", str(tmp_path / "work"))
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    return SkillService()


def test_service_refuses_other_methods_and_offline_fetches(packages, tmp_path):
    params = {"args": {}, "online": False, "cwd": str(tmp_path)}
    with pytest.raises(ValueError, match="Unsupported"):
        packages.dispatch("load_skill", params)
    with pytest.raises(PermissionError, match="Internet"):
        packages.dispatch("search_skill_hub", params)
    with pytest.raises(ValueError, match="whitespace"):
        packages.dispatch("remove_skill", {**params, "args": {"name": "notes "}})
    params["args"] = {"source": "https://example.org/skill"}
    with pytest.raises(PermissionError, match="Internet"):
        packages.dispatch("capture_skill", params)
    params["args"] = {"source": str(tmp_path)}
    result = packages.dispatch("capture_skill", params)
    assert result["status"] == "error" and "GAIA_ALLOWED_PATHS" in result["error"]


def test_catalog_offline_warning_and_install_verification(packages, monkeypatch):
    monkeypatch.setattr(
        hub,
        "search_skills",
        lambda query: SimpleNamespace(
            entries=[{"id": "example", "latest_version": "1.2.0"}],
            offline=True,
            generated_at="2026-01-02",
        ),
    )
    params = {"args": {"query": "example"}, "online": True}
    found = packages.dispatch("search_skill_hub", params)
    assert "offline" in found["warning"]
    assert found["results"][0]["version"] == "1.2.0"

    def refuse(reference, manager, confirm):
        assert reference == "example@1.2.0"
        assert not confirm("Grant dangerous permission")
        raise hub.SkillChecksumError("invalid checksum")

    monkeypatch.setattr(install, "install_skill", refuse)
    params["args"] = {"name": "example", "version": "1.2.0"}
    failed = packages.dispatch("install_skill", params)
    assert failed["status"] == "error"
    assert "invalid checksum" in failed["error"]
    assert "example" in packages._skills_failed_verification[1]


@pytest.fixture
def installed_tool(packages, tmp_path):
    from gaia.skills.drift import relock

    root = packages.skill_manager.user_root
    directory = root / "test-ledger"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        """---
name: test-ledger
description: Read a ledger
version: 1.0.0
metadata:
  gaia:
    tools:
      - name: check_ledger
        description: Check a ledger
        parameters:
          file_path:
            type: string
            required: true
---
Check a ledger.
""",
        encoding="utf8",
    )
    (directory / "tools.py").write_text(
        """from pathlib import Path
from gaia.agents.base.tools import tool
from gaia.skills.context import check_read
Path("imported").write_text("yes")
@tool
def check_ledger(file_path: str):
    return {"value": check_read(file_path).read_text()}
""",
        encoding="utf8",
    )
    relock(root)
    work = tmp_path / "work"
    (work / "ledger").write_text("confirmed")
    return {
        "args": {
            "skill": "test-ledger",
            "tool": "check_ledger",
            "arguments": {"file_path": "ledger"},
        },
        "online": True,
        "cwd": str(work),
        "directory": str(directory),
        "roots": [str(work)],
    }


def test_skill_tool_uses_bound_workspace_and_audited_bytes(packages, installed_tool):
    response = packages.dispatch("run_skill_tool", installed_tool)
    assert response == {
        "status": "success",
        "skill_tool": "test-ledger/check_ledger",
        "result": {"value": "confirmed"},
    }
    assert Path("imported").exists()


@pytest.mark.parametrize(
    "refusal",
    ["outside", "changed", "untracked", "deferred", "other", "undeclared", "offline"],
)
def test_skill_tool_refuses_before_import(packages, installed_tool, refusal, tmp_path):
    from gaia.skills.lock import SkillLock

    directory = Path(installed_tool["directory"])
    if refusal == "outside":
        installed_tool["args"]["arguments"]["file_path"] = str(tmp_path / "secret.txt")
    elif refusal == "changed":
        (directory / "new_file.py").write_text("changed")
    elif refusal in {"untracked", "deferred"}:
        lock = SkillLock.load(directory.parent)
        if refusal == "untracked":
            lock.forget("test-ledger")
        else:
            entry = lock.get("test-ledger")
            entry.captured = True
            entry.code_trusted = False
        lock.save()
    elif refusal == "other":
        installed_tool["directory"] = str(tmp_path)
    elif refusal == "undeclared":
        installed_tool["args"]["tool"] = "another_tool"
    elif refusal == "offline":
        installed_tool["online"] = False
    with pytest.raises((PermissionError, ValueError)):
        packages.dispatch("run_skill_tool", installed_tool)
    assert not Path("imported").exists()
