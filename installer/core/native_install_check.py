# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Exercise clean native setup, repair and offline reuse through a frozen core."""

import argparse
import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

from gaia.daemon.sidecars.gaiacpp_fetch import asset_name
from installer.core.smoke_test import Smoke


def verify(core: Path, engine: Path, root: Path) -> bool:
    smoke = Smoke(core, root)
    home = root / ".gaia"
    mirror = root / "assets"
    mirror.mkdir()
    asset = asset_name()
    staged = mirror / asset
    shutil.copyfile(engine, staged)
    digest = hashlib.sha256(staged.read_bytes()).hexdigest()
    (mirror / "gaiacpp-SHA256SUMS.txt").write_text(
        f"{digest}  {asset}\n", encoding="utf-8"
    )
    absent = (root / "offline").as_uri()
    smoke.env.update(
        GAIA_HOME=str(home),
        GAIA_HUB_URL=absent,
        GAIA_RC_FLAGSHIP_URL=absent,
        GAIA_GAIACPP_ASSETS_URL=mirror.as_uri(),
    )
    program = home / "bin" / ("gaiacpp.exe" if os.name == "nt" else "gaiacpp")
    # A local Windows development binary can have adjacent OpenSSL DLLs.
    if os.name == "nt":
        program.parent.mkdir(parents=True)
        for dll in engine.parent.glob("lib*.dll"):
            shutil.copyfile(dll, program.parent / dll.name)
    record = program.with_name("gaiacpp.install.json")

    def refresh(step: str) -> bool:
        result = smoke.run("init", "--agent-only")
        passed = (
            result.returncode == 0
            and program.is_file()
            and hashlib.sha256(program.read_bytes()).hexdigest() == digest
            and record.is_file()
            and json.loads(record.read_text(encoding="utf-8"))["sha256"] == digest
            and not (home / "agents" / "gaia" / ".installed").exists()
        )
        smoke.check(step, passed, result.stdout + result.stderr)
        return passed

    if not refresh("clean installation without a Python launcher or Hub"):
        return False
    program.write_bytes(b"damaged")
    if not refresh("repair a modified engine before reuse"):
        return False
    smoke.env["GAIA_GAIACPP_ASSETS_URL"] = absent
    if not refresh("current engine starts with the release mirror offline"):
        return False
    result = smoke.run("chat", "--list-tools")
    smoke.check(
        "native tools available from the installed core",
        result.returncode == 0 and "bash_execute" in result.stdout,
        result.stdout + result.stderr,
    )
    return not smoke.failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("core", type=Path)
    parser.add_argument("engine", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="gaia-native-install-") as tmp:
        ok = verify(args.core.resolve(), args.engine.resolve(), Path(tmp))
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
