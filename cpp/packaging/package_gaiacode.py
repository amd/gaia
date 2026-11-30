#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Package gaiacode as the archive GAIA's apps download.

gaiacode reads its skills from a ``skills`` folder beside the program, so it
ships as one archive per platform with both at the archive root::

    gaiacode[.exe]
    skills/<name>/SKILL.md
    LICENSE.md
    THIRD_PARTY_NOTICES.md

``gaia.daemon.sidecars.gaiacpp_fetch`` unpacks it into a folder of its own
(``<GAIA home>/bin/gaiacode/``). Each platform is built on its own machine::

    python cpp/packaging/package_gaiacode.py --build-dir cpp/build \\
        --os linux --arch x64 --out dist/gaiacode-release

writes ``dist/gaiacode-release/gaiacode-linux-x64.tar.gz``.
"""

from __future__ import annotations

import argparse
import io
import stat
import sys
import tarfile
import zipfile
from pathlib import Path

AGENT_ID = "gaiacode"
OSES = ("linux", "darwin", "windows")
ARCHES = ("x64", "arm64")
REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = REPO_ROOT / "cpp" / "agents" / AGENT_ID / "skills"
EXTRA_FILES = ("LICENSE.md", "THIRD_PARTY_NOTICES.md")
_SKIP_DIRS = {"CMakeFiles", "_deps", "vcpkg_installed", "Testing"}


def asset_name(os_name: str, arch: str) -> str:
    return f"{AGENT_ID}-{os_name}-{arch}" + (
        ".zip" if os_name == "windows" else ".tar.gz"
    )


def exe_name(os_name: str) -> str:
    return AGENT_ID + (".exe" if os_name == "windows" else "")


def find_binary(build_dir: Path, os_name: str) -> Path:
    """The built gaiacode under *build_dir*; exactly one must be there."""
    name = exe_name(os_name)
    found = [
        p
        for p in build_dir.rglob(name)
        if p.is_file() and not _SKIP_DIRS.intersection(p.parts)
    ]
    if len(found) != 1:
        raise SystemExit(
            f"error: expected one {name} under {build_dir}, found {len(found)}: "
            f"{[str(p) for p in found]}. Build the gaiacode target first."
        )
    return found[0]


def skill_files(skills: Path) -> list[tuple[Path, str]]:
    """Every skill file with its path inside the archive, in a fixed order."""
    files = [
        (p, "skills/" + p.relative_to(skills).as_posix())
        for p in sorted(skills.rglob("*"))
        if p.is_file()
    ]
    if not any(name.endswith("/SKILL.md") for _, name in files):
        raise SystemExit(
            f"error: {skills} holds no SKILL.md; gaiacode ships with its skills"
        )
    return files


def build_archive(
    binary: Path, os_name: str, out: Path, skills: Path = SKILLS_DIR
) -> Path:
    extras = [(REPO_ROOT / name, name) for name in EXTRA_FILES]
    for extra, _ in extras:
        if not extra.is_file():
            raise SystemExit(
                f"error: {extra} is missing; the archive must carry the license files"
            )
    plain = skill_files(skills) + extras
    out.parent.mkdir(parents=True, exist_ok=True)
    if os_name == "windows":
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(binary, exe_name(os_name))
            for path, name in plain:
                z.write(path, name)
    else:
        with tarfile.open(out, "w:gz") as t:
            info = t.gettarinfo(str(binary), exe_name(os_name))
            info.mode = 0o755
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            with binary.open("rb") as f:
                t.addfile(info, f)
            for path, name in plain:
                data = path.read_bytes()
                ti = tarfile.TarInfo(name)
                ti.size = len(data)
                ti.mtime = info.mtime
                ti.mode = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH
                t.addfile(ti, io.BytesIO(data))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--build-dir", type=Path, required=True)
    ap.add_argument("--os", choices=OSES, required=True)
    ap.add_argument("--arch", choices=ARCHES, required=True)
    ap.add_argument("--out", type=Path, default=Path("dist/gaiacode-release"))
    args = ap.parse_args(argv)

    binary = find_binary(args.build_dir, args.os)
    archive = build_archive(binary, args.os, args.out / asset_name(args.os, args.arch))
    print(f"[package] {archive} ({archive.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
