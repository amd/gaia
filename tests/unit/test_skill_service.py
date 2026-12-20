# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Native package helper delegates only audited operations."""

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
