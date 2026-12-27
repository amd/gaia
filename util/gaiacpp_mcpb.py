#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Pack a release's gaiacpp binaries as an MCP bundle and write its registry entry.

MCP clients and the official MCP Registry install servers from an ``.mcpb``
bundle: a zip with a ``manifest.json`` at its root. This packs the four bare
binaries ``gaiacpp_release_assets.py`` attached into one bundle that runs
``gaiacpp --mcp`` on Windows x64, Linux x64 and both Mac architectures, and
writes the ``server.json`` that ``mcp-publisher publish`` sends to the registry,
naming the bundle by its release URL and SHA-256.

Each binary must match the release's gaiacpp-SHA256SUMS.txt, so the bundle can
only carry what the release already verified.

Usage::

    python util/gaiacpp_mcpb.py --assets release-assets \\
        --tag v0.27.1 --version 0.27.1 --out release-assets
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gaiacpp_release_assets import (  # noqa: E402  pylint: disable=wrong-import-position
    PLATFORMS,
    REPO,
    SUMS_NAME,
    ReleaseAssetError,
    is_stamped,
    sha256_hex,
)

BUNDLE_NAME = "gaiacpp-mcp.mcpb"
SERVER_JSON = "gaiacpp-mcp-server.json"
REGISTRY_NAME = "io.github.amd/gaiacpp"
SERVER_SCHEMA = (
    "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
)
DESCRIPTION = "GAIA's local tools: files, shell, git, document and code search, keyless web search"
# Tools only: no helper agents, no image model, GAIA's memory left untouched.
MCP_ARGS = ["--mcp", "--max-helpers", "0", "--no-vision", "--no-memory"]
# MCPB dispatches by operating system only. A Mac client running under
# Rosetta gets the Intel executable, just like a native Intel process.
BINARIES = {
    "win32": "gaiacpp-windows-x64.exe",
    "linux": "gaiacpp-linux-x64",
    "darwin": "gaiacpp-darwin",
}
MAC_BINARIES = {"arm64": "gaiacpp-darwin-arm64", "x86_64": "gaiacpp-darwin-x64"}
MAC_LAUNCHER = """#!/bin/sh
set -eu
case "$(/usr/bin/uname -m)" in
    arm64) exec "${0%/*}/gaiacpp-darwin-arm64" "$@" ;;
    x86_64) exec "${0%/*}/gaiacpp-darwin-x64" "$@" ;;
    *) echo "GAIA requires an Apple Silicon or Intel Mac" >&2; exit 1 ;;
esac
"""
SEMVER = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$")


def manifest(version: str) -> dict:
    """The bundle's manifest.json, MCPB manifest version 0.3."""
    command = "${__dirname}/server/"
    return {
        "manifest_version": "0.3",
        "name": "gaiacpp",
        "display_name": "GAIA",
        "version": version,
        "description": DESCRIPTION,
        "long_description": (
            "gaiacpp, the native GAIA agent, serving its tools over MCP: one "
            "11 to 19 MB binary that starts in under 50 ms. The tools stay in the "
            "folder you choose, and a tool that changes something (a file write, "
            "a shell command that changes something) is refused."
        ),
        "author": {"name": "AMD", "url": "https://amd-gaia.ai"},
        "homepage": "https://amd-gaia.ai",
        "documentation": "https://amd-gaia.ai/docs/cpp/gaia-agent",
        "repository": {"type": "git", "url": f"https://github.com/{REPO}"},
        "license": "MIT",
        "keywords": [
            "local-ai-agent",
            "amd",
            "ryzen-ai",
            "document-search",
            "web-search",
        ],
        "server": {
            "type": "binary",
            "entry_point": f"server/{BINARIES['linux']}",
            "mcp_config": {
                "command": command + BINARIES["linux"],
                "args": MCP_ARGS + ["--cwd", "${user_config.workspace}"],
                "platform_overrides": {
                    "win32": {"command": command + BINARIES["win32"]},
                    "darwin": {"command": command + BINARIES["darwin"]},
                },
            },
        },
        "user_config": {
            "workspace": {
                "type": "directory",
                "title": "Folder",
                "description": "The folder GAIA's tools may read and search",
                "required": True,
            }
        },
        "compatibility": {"platforms": sorted(BINARIES)},
    }


def server_json(tag: str, version: str, bundle_sha256: str) -> dict:
    """The registry entry naming the bundle attached to the ``tag`` release."""
    return {
        "$schema": SERVER_SCHEMA,
        "name": REGISTRY_NAME,
        "title": "GAIA",
        "description": DESCRIPTION,
        "version": version,
        "websiteUrl": "https://amd-gaia.ai/docs/integrations/mcp",
        "repository": {"url": f"https://github.com/{REPO}", "source": "github"},
        "packages": [
            {
                "registryType": "mcpb",
                "identifier": (
                    f"https://github.com/{REPO}/releases/download/{tag}/{BUNDLE_NAME}"
                ),
                "version": version,
                "fileSha256": bundle_sha256,
                "transport": {"type": "stdio"},
            }
        ],
    }


def _sums(assets: Path) -> dict[str, str]:
    path = assets / SUMS_NAME
    if not path.is_file():
        raise ReleaseAssetError(
            f"{path} is missing; run util/gaiacpp_release_assets.py first"
        )
    sums = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        sums[name.strip()] = digest.strip()
    return sums


def _executable(bundle: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(f"server/{name}")
    info.create_system = 3  # Unix file mode even if a developer builds on Windows
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o100755 << 16
    bundle.writestr(info, data)


def build(assets: Path, tag: str, version: str, out: Path) -> list[str]:
    """Write the bundle and server.json into ``out``; returns their names."""
    if not SEMVER.match(version):
        raise ReleaseAssetError(f"{version!r} is not a semantic version")
    attached = {bare for _, bare in PLATFORMS.values()}
    binaries = {BINARIES["linux"], BINARIES["win32"], *MAC_BINARIES.values()}
    if binaries != attached:
        raise ReleaseAssetError(
            "the bundle's binaries no longer match the release's: "
            f"{sorted(binaries)} vs {sorted(attached)}"
        )
    sums = _sums(assets)
    out.mkdir(parents=True, exist_ok=True)
    bundle = out / BUNDLE_NAME
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest(version), indent=2) + "\n")
        _executable(z, BINARIES["darwin"], MAC_LAUNCHER.encode("utf-8"))
        for name in sorted(binaries):
            binary = assets / name
            if not binary.is_file():
                raise ReleaseAssetError(f"{binary} is missing")
            if sums.get(name) != sha256_hex(binary):
                raise ReleaseAssetError(f"{name} does not match {SUMS_NAME}")
            if not is_stamped(binary, version):
                raise ReleaseAssetError(f"{name} is not stamped 'gaiacpp {version}'")
            _executable(z, name, binary.read_bytes())
    entry = server_json(tag, version, sha256_hex(bundle))
    (out / SERVER_JSON).write_text(
        json.dumps(entry, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return [BUNDLE_NAME, SERVER_JSON]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--tag", required=True, help="release tag, e.g. v0.27.1")
    parser.add_argument("--version", required=True, help="stamped version, 0.27.1")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        written = build(args.assets, args.tag, args.version, args.out)
    except ReleaseAssetError as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1
    for name in written:
        print(f"wrote {name} ({(args.out / name).stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
