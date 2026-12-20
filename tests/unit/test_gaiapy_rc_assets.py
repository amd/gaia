# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A release candidate ships the flagship built from its own commit.

Covers util/gaiapy_rc_assets.py (the pre-release packager) and the workflow
wiring that makes an RC unpublishable without that build.
"""

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"


def _load():
    spec = importlib.util.spec_from_file_location(
        "gaiapy_rc_assets", REPO_ROOT / "util" / "gaiapy_rc_assets.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


assets = _load()


def _leg(root: Path, platform: str, data: bytes = b"bin", sha: str | None = None):
    exe = platform.startswith("win32")
    filename = f"gaia-agent-{platform}{'.exe' if exe else ''}"
    leg = root / f"gaia-agent-{platform}"
    leg.mkdir(parents=True)
    (leg / filename).write_bytes(data)
    meta = {
        "component": "sidecar",
        "platform": platform,
        "filename": filename,
        "executable": "gaia-agent.exe" if exe else "gaia-agent",
        "sha256": sha or hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }
    (leg / f"sidecar-{platform}.meta.json").write_text(json.dumps([meta]))


@pytest.fixture
def artifacts(tmp_path):
    root = tmp_path / "artifacts"
    for p in assets.REQUIRED_PLATFORMS:
        _leg(root, p, data=p.encode())
    return root


def test_release_attaches_every_build_and_describes_it(artifacts, tmp_path):
    out = tmp_path / "out"
    manifest = assets.build_release(artifacts, "v0.25.0-rc3", "deadbeef", out, "0.3.0")

    assert manifest["releaseTag"] == "v0.25.0-rc3"
    assert manifest["agentVersion"] == "0.3.0"
    assert manifest["commit"] == "deadbeef"
    assert sorted(manifest["platforms"]) == sorted(assets.REQUIRED_PLATFORMS)
    for entry in manifest["platforms"].values():
        data = (out / entry["filename"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"]
    assert (out / assets.AGENT_YAML_ASSET_NAME).is_file()
    on_disk = json.loads((out / assets.RELEASE_MANIFEST_NAME).read_text())
    assert on_disk == manifest


def test_a_missing_required_build_stops_the_release(tmp_path):
    root = tmp_path / "artifacts"
    _leg(root, "win32-x64")
    _leg(root, "linux-x64")
    with pytest.raises(SystemExit):
        assets.build_release(root, "v0.25.0-rc3", "x", tmp_path / "out", "0.3.0")


def test_a_binary_that_does_not_match_its_freeze_hash_is_refused(artifacts, tmp_path):
    _leg(artifacts, "darwin-x64", data=b"real", sha="0" * 64)
    with pytest.raises(SystemExit):
        assets.build_release(artifacts, "v0.25.0-rc3", "x", tmp_path / "out", "0.3.0")


def test_a_final_tag_is_refused(artifacts, tmp_path):
    with pytest.raises(SystemExit):
        assets.build_release(artifacts, "v0.25.0", "x", tmp_path / "out", "0.3.0")


def test_stage_writes_the_installed_name(artifacts, tmp_path):
    dest = assets.stage(artifacts, "win32-x64", tmp_path / "stage", "0.3.0")
    assert dest.name == "gaia-agent.exe"
    assert dest.read_bytes() == b"win32-x64"


def test_stage_records_the_build_the_daemon_will_verify(artifacts, tmp_path):
    from gaia.daemon.sidecars import fetch

    dest = assets.stage(artifacts, "linux-x64", tmp_path / "stage", "0.3.0-rc.2")
    record = json.loads((dest.parent / fetch.INSTALL_RECORD_NAME).read_text())
    assert record == {
        "id": "gaia",
        "version": "0.3.0-rc.2",
        "sha256": hashlib.sha256(b"linux-x64").hexdigest(),
    }
    assert assets.INSTALL_RECORD_NAME == fetch.INSTALL_RECORD_NAME


def test_stage_records_nothing_for_a_build_that_fails_its_hash(tmp_path):
    root = tmp_path / "artifacts"
    _leg(root, "linux-x64", data=b"real", sha="0" * 64)
    with pytest.raises(SystemExit):
        assets.stage(root, "linux-x64", tmp_path / "stage", "0.3.0")
    assert not (tmp_path / "stage" / assets.INSTALL_RECORD_NAME).exists()


def test_packager_and_runtime_agree_on_the_contract():
    from gaia.hub import prerelease

    assert assets.RELEASE_MANIFEST_NAME == prerelease.RELEASE_MANIFEST_NAME
    assert assets.AGENT_YAML_ASSET_NAME == prerelease.AGENT_YAML_ASSET_NAME
    assert assets.SCHEMA_VERSION == prerelease.SCHEMA_VERSION


def _jobs(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))["jobs"]


def test_an_rc_cannot_be_approved_or_released_without_its_flagship():
    jobs = _jobs("publish.yml")
    flagship = jobs["rc-flagship"]
    assert flagship["uses"] == "./.github/workflows/build_gaiapy.yml"
    assert "is_rc == 'true'" in flagship["if"]
    for name in ("approve-publish-rc", "github-release-rc", "github-release"):
        assert "rc-flagship" in jobs[name]["needs"]
        assert "needs.rc-flagship.result == 'success'" in jobs[name]["if"]


def test_the_rc_windows_setup_bundles_this_runs_flagship():
    setup = _jobs("publish.yml")["windows-setup"]
    assert "rc-flagship" in setup["needs"]
    assert setup["with"]["sidecar"].startswith(
        "${{ needs.validate.outputs.is_rc == 'true' && 'artifact'"
    )


def test_the_rc_release_attaches_the_flagship():
    steps = _jobs("publish.yml")["github-release"]["steps"]
    attach = next(
        s for s in steps if s.get("name", "").startswith("Attach the flagship")
    )
    assert "gaiapy_rc_assets.py release" in attach["run"]


def test_frozen_core_checks_its_own_native_build_before_publication():
    jobs = _jobs("build_core.yml")
    name = "${{ inputs.artifact_prefix }}engine-check-${{ matrix.key }}"
    freeze = jobs["freeze"]["steps"]
    real = jobs["real-engine"]["steps"]
    build = next(s["run"] for s in freeze if "--target gaiacpp" in s.get("run", ""))
    # Rocky's compiler has a shared C++ runtime. The static archive is separate.
    assert "GAIA_STATIC_CXX_RUNTIME=ON" not in build
    for steps, action in ((freeze, "upload"), (real, "download")):
        assert any(
            step.get("uses", "").startswith(f"actions/{action}-artifact@")
            and step["with"]["name"] == name
            for step in steps
        )
    check = next(s for s in real if "real_engine_check.sh" in s.get("run", ""))
    assert "export GAIA_GAIACPP_PATH=" in check["run"]
    script = (REPO_ROOT / "installer/core/real_engine_check.sh").read_text()
    assert "flagship_agent gaiacpp" in script
    assert "chat --list-tools" in script


def test_the_rc_real_engine_check_installs_this_runs_flagship():
    # rc14: every real-engine row 404'd on the pre-release its own run publishes.
    from gaia.hub import prerelease

    core = _jobs("build_core.yml")
    pack = "\n".join(s.get("run", "") for s in core["rc-flagship"]["steps"])
    assert "gaiapy_rc_assets.py release" in pack
    assert "inputs.flagship == 'artifact'" in core["rc-flagship"]["if"]

    real = core["real-engine"]
    assert "rc-flagship" in real["needs"]
    assert "needs.rc-flagship.result == 'success'" in real["if"]
    check = next(s for s in real["steps"] if "real_engine_check.sh" in s.get("run", ""))
    assert f"export {prerelease.ASSETS_URL_ENV}=" in check["run"]


def test_every_rc_core_build_waits_for_and_gets_the_flagship():
    publish = _jobs("publish.yml")
    # The freeze needs no flagship; only its real-engine check installs one.
    freeze, check = publish["core"], publish["core-check"]
    assert freeze["needs"] == "validate"
    assert freeze["with"]["stage"] == "freeze"
    assert check["with"]["stage"] == "check"
    assert set(check["needs"]) == {"validate", "core", "rc-flagship"}
    assert "needs.core.result == 'success'" in check["if"]
    assert "needs.rc-flagship.result == 'success'" in check["if"]
    assert check["with"]["flagship"].startswith(
        "${{ needs.validate.outputs.is_rc == 'true' && 'artifact'"
    )
    # Nothing packs a core before that check passed.
    desktop = publish["build-desktop-installers"]
    assert "core-check" in desktop["needs"]
    assert "needs.core-check.result == 'success'" in desktop["if"]
    assert _jobs("build-installers.yml")["core"]["with"]["flagship"] == (
        "${{ inputs.flagship }}"
    )
    for name in ("tui_installers.yml", "windows_setup.yml"):
        assert _jobs(name)["core"]["with"]["flagship"] == (
            "${{ inputs.sidecar == 'artifact' && 'artifact' || '' }}"
        )
    dry = _jobs("release_train_dryrun.yml")
    assert "sidecar" in dry["core-rc-check"]["needs"]
    assert "needs.sidecar.result == 'success'" in dry["core-rc-check"]["if"]
    assert dry["core-rc-check"]["with"]["flagship"] == "artifact"
    assert "core-rc-check" in dry["ui-rc"]["needs"]
    assert "needs.core-rc-check.result == 'success'" in dry["ui-rc"]["if"]


def test_flagship_releases_freeze_through_the_same_workflow():
    assert (
        _jobs("release_agent_gaia.yml")["freeze"]["uses"]
        == "./.github/workflows/build_gaiapy.yml"
    )
    freeze = _jobs("build_gaiapy.yml")["freeze"]
    runs = "\n".join(s.get("run", "") for s in freeze["steps"])
    assert re.search(r"freeze\.py\"? --onefile", runs)
    assert "smoke_test.py" in runs
