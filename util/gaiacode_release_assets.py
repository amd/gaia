#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Turn build_agents.yml's gaiacode archives into the files a GitHub release carries.

A release, final or candidate, attaches one archive per platform (the program
and its skills) and one checksum list, which the Agent UI and the terminal UI
download and verify against.

Nothing is attached on trust: every platform's archive must be present, hold
the program at its root stamped with this release's version, and hold its
skills. A release that would carry another build's gaiacode fails here, before
anything is published.

Usage::

    python util/gaiacode_release_assets.py --bundle bundle/gaiacode-release \\
        --version 0.27.0-rc.1 --out release-assets
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

AGENT_ID = "gaiacode"
SUMS_NAME = "gaiacode-SHA256SUMS.txt"

# archive -> name of the program at its root
PLATFORMS = {
    "gaiacode-windows-x64.zip": "gaiacode.exe",
    "gaiacode-linux-x64.tar.gz": "gaiacode",
    "gaiacode-darwin-arm64.tar.gz": "gaiacode",
}


class ReleaseAssetError(Exception):
    """The bundle is not this release's gaiacode."""


def release_files() -> list[str]:
    """Every gaiacode file a release must carry."""
    return sorted([SUMS_NAME, *PLATFORMS])


def sha256_hex(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _contents(archive: Path, member: str) -> tuple[bytes, list[str]]:
    """The program's bytes and every member name in *archive*."""
    try:
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                return z.read(member), z.namelist()
        with tarfile.open(archive, "r:gz") as t:
            handle = t.extractfile(member)
            if handle is None:
                raise KeyError(member)
            return handle.read(), t.getnames()
    except KeyError as e:
        raise ReleaseAssetError(
            f"{archive.name} has no {member} at its root; rebuild it with "
            "cpp/packaging/package_gaiacode.py"
        ) from e
    except (zipfile.BadZipFile, tarfile.TarError) as e:
        raise ReleaseAssetError(f"{archive.name} cannot be read: {e}") from e


def is_stamped(program: bytes, version: str) -> bool:
    """Whether the program carries ``gaiacode <version>`` as a whole string."""
    return f"{AGENT_ID} {version}\n".encode() in program


def collect(bundle: Path, version: str, out: Path) -> list[str]:
    """Verify the bundle and write this release's gaiacode files into ``out``.

    Returns the names written. Raises ReleaseAssetError naming what is wrong.
    """
    out.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    for archive_name, member in PLATFORMS.items():
        archive = bundle / archive_name
        if not archive.is_file() or archive.stat().st_size == 0:
            raise ReleaseAssetError(
                f"the bundle has no {archive_name}; re-run the failed "
                "'Package' leg of build_agents.yml, then this job"
            )
        program, names = _contents(archive, member)
        if not is_stamped(program, version):
            raise ReleaseAssetError(
                f"the {member} in {archive_name} is not stamped "
                f"'{AGENT_ID} {version}'; it was built for another version"
            )
        if not any(n.startswith("skills/") and n.endswith("/SKILL.md") for n in names):
            raise ReleaseAssetError(
                f"{archive_name} holds no skills; rebuild it with "
                "cpp/packaging/package_gaiacode.py"
            )
        shutil.copyfile(archive, out / archive_name)
        written.append(archive_name)

    lines = [f"{sha256_hex(out / name)}  {name}\n" for name in sorted(written)]
    (out / SUMS_NAME).write_text("".join(lines), encoding="utf-8", newline="\n")
    written.append(SUMS_NAME)
    return sorted(written)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--version", required=True, help="stamped version, 0.27.0-rc.1")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        written = collect(args.bundle, args.version, args.out)
    except ReleaseAssetError as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1
    for name in written:
        print(f"attached {name} ({(args.out / name).stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
