# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""util/gaiacpp_mcpb.py packs only what the release verified, in a form MCP clients run."""

import hashlib
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "util"))

import gaiacpp_mcpb as mcpb  # noqa: E402

TAG = "v0.27.1"
VERSION = "0.27.1"


def _assets(tmp_path: Path, version: str = VERSION) -> Path:
    """The bare binaries and checksum list gaiacpp_release_assets.py attaches."""
    assets = tmp_path / "assets"
    assets.mkdir()
    lines = []
    for _, name in mcpb.PLATFORMS.values():
        data = f"binary {name} gaiacpp {version}\n".encode()
        (assets / name).write_bytes(data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    (assets / mcpb.SUMS_NAME).write_text("".join(lines), encoding="utf-8")
    return assets


def test_bundle_carries_the_manifest_and_every_binary_executable(tmp_path):
    out = tmp_path / "out"
    assert mcpb.build(_assets(tmp_path), TAG, VERSION, out) == [
        mcpb.BUNDLE_NAME,
        mcpb.SERVER_JSON,
    ]
    with zipfile.ZipFile(out / mcpb.BUNDLE_NAME) as z:
        names = set(z.namelist())
        assert names == {"manifest.json"} | {
            f"server/{b}" for _, b in mcpb.PLATFORMS.values()
        } | {"server/gaiacpp-darwin"}
        for info in z.infolist():
            if info.filename.startswith("server/"):
                assert (info.external_attr >> 16) & 0o111, info.filename
        manifest = json.loads(z.read("manifest.json"))
    assert manifest["version"] == VERSION
    config = manifest["server"]["mcp_config"]
    commands = [config["command"]] + [
        o["command"] for o in config["platform_overrides"].values()
    ]
    for command in commands:
        assert command.startswith("${__dirname}/server/")
        assert f"server/{command.rsplit('/', 1)[1]}" in names
    assert set(manifest["compatibility"]["platforms"]) == set(mcpb.BINARIES)


@pytest.mark.skipif(sys.platform == "win32", reason="executes a POSIX Mac launcher")
@pytest.mark.parametrize("arch", ["arm64", "x86_64", "unknown"])
def test_mac_dispatch_uses_verified_sibling_and_forwards_arguments(tmp_path, arch):
    out = tmp_path / "with spaces"
    mcpb.build(_assets(tmp_path), TAG, VERSION, out)
    with zipfile.ZipFile(out / mcpb.BUNDLE_NAME) as z:
        script = z.read("server/gaiacpp-darwin").decode("utf-8")
        for binary in mcpb.MAC_BINARIES.values():
            assert (
                z.read("server/" + binary)
                == (tmp_path / "assets" / binary).read_bytes()
            )
            stub = out / binary
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$0" "$@"\n', encoding="utf-8")
            stub.chmod(0o755)
    launcher = out / "gaiacpp-darwin"
    launcher.write_text(
        script.replace("/usr/bin/uname -m", f"echo {arch}"), encoding="utf-8"
    )
    launcher.chmod(0o755)
    args = ["--mcp", "--cwd", "some folder *"]
    result = subprocess.run(
        [launcher, *args], capture_output=True, text=True, check=False
    )
    if arch == "unknown":
        assert result.returncode and "requires" in result.stderr
    else:
        assert result.returncode == 0
        assert result.stdout.splitlines() == [str(out / mcpb.MAC_BINARIES[arch]), *args]


def test_bundle_keeps_the_approval_gate_and_the_folder_scope():
    args = mcpb.manifest(VERSION)["server"]["mcp_config"]["args"]
    assert args[0] == "--mcp"
    assert args[args.index("--cwd") + 1] == "${user_config.workspace}"
    for flag in ("--dangerously-skip-permissions", "--full-access", "--yolo"):
        assert flag not in args


def test_server_json_names_the_bundle_by_release_url_and_digest(tmp_path):
    out = tmp_path / "out"
    mcpb.build(_assets(tmp_path), TAG, VERSION, out)
    entry = json.loads((out / mcpb.SERVER_JSON).read_text(encoding="utf-8"))
    assert re.fullmatch(r"[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+", entry["name"])
    assert len(entry["description"]) <= 100
    assert entry["version"] == VERSION
    (package,) = entry["packages"]
    assert package["registryType"] == "mcpb"
    assert package["identifier"] == (
        f"https://github.com/amd/gaia/releases/download/{TAG}/{mcpb.BUNDLE_NAME}"
    )
    # The official registry accepts an .mcpb only from a URL containing "mcp".
    assert "mcp" in package["identifier"].rsplit("/", 1)[1]
    digest = hashlib.sha256((out / mcpb.BUNDLE_NAME).read_bytes()).hexdigest()
    assert package["fileSha256"] == digest
    assert package["transport"] == {"type": "stdio"}


@pytest.mark.parametrize("binary", ["gaiacpp-linux-x64", "gaiacpp-darwin-x64"])
def test_refuses_a_binary_the_checksum_list_does_not_vouch_for(tmp_path, binary):
    assets = _assets(tmp_path)
    (assets / binary).write_bytes(b"tampered gaiacpp 0.27.1\n")
    with pytest.raises(mcpb.ReleaseAssetError, match="does not match"):
        mcpb.build(assets, TAG, VERSION, tmp_path / "out")


def test_refuses_a_binary_built_for_another_version(tmp_path):
    with pytest.raises(mcpb.ReleaseAssetError, match="not stamped"):
        mcpb.build(_assets(tmp_path, "0.27.0"), TAG, VERSION, tmp_path / "out")


def test_refuses_a_version_that_is_not_semver(tmp_path):
    with pytest.raises(mcpb.ReleaseAssetError, match="semantic version"):
        mcpb.build(_assets(tmp_path), TAG, "v0.27.1", tmp_path / "out")


def test_main_reports_a_missing_checksum_list(tmp_path, capsys):
    assets = _assets(tmp_path)
    (assets / mcpb.SUMS_NAME).unlink()
    code = mcpb.main(
        ["--assets", str(assets), "--tag", TAG, "--version", VERSION]
        + ["--out", str(tmp_path / "out")]
    )
    assert code == 1
    assert "gaiacpp_release_assets.py" in capsys.readouterr().err


def test_every_release_packs_the_bundle_after_it_verifies_gaiacpp():
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "publish.yml").read_text("utf-8")
    )
    steps = workflow["jobs"]["github-release"]["steps"]
    names = [s.get("name", "") for s in steps]
    attach = names.index("Attach and checksum gaiacpp")
    pack = names.index("Pack gaiacpp as an MCP bundle")
    create = next(i for i, n in enumerate(names) if "Create GitHub Release" in n)
    assert attach < pack < create
    step = steps[pack]
    assert "if" not in step and not step.get("continue-on-error")
    assert "util/gaiacpp_mcpb.py" in step["run"]
    assert "--assets release-assets" in step["run"]
    assert "--out release-assets" in step["run"]
