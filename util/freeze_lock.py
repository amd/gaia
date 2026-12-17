#!/usr/bin/env python3
# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Write or check the hashed lock files release builds install from.

Each lock is compiled by ``uv pip compile --generate-hashes --universal`` from a
``.in`` file, so one lock covers every platform a build runs on:

    core           installer/core/requirements-freeze.txt   (build_core.yml)
    gaiapy         hub/agents/gaia/python/packaging/requirements-freeze.txt
                                                            (build_gaiapy.yml)
    release-tools  util/requirements-release-tools.txt      (publish jobs)

Usage::

    python util/freeze_lock.py                 # rewrite every lock, keeping current pins
    python util/freeze_lock.py --upgrade       # rewrite every lock at the newest versions
    python util/freeze_lock.py --check         # fail when a lock no longer matches its inputs
    python util/freeze_lock.py --check core    # one lock

``--check`` recompiles with the committed lock as the preferred pins, so it
fails only when an input changed (``setup.py``, a ``pyproject.toml``, a ``.in``
file), never because PyPI published something newer.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.12"


@dataclass(frozen=True)
class Lock:
    name: str
    source: str
    output: str
    # Local projects installed from the checkout with --no-deps, not from PyPI.
    local: tuple[str, ...]


LOCKS = (
    Lock(
        "core",
        "installer/core/requirements-freeze.in",
        "installer/core/requirements-freeze.txt",
        ("amd-gaia",),
    ),
    Lock(
        "gaiapy",
        "hub/agents/gaia/python/packaging/requirements-freeze.in",
        "hub/agents/gaia/python/packaging/requirements-freeze.txt",
        ("amd-gaia", "gaia-agent-gaia"),
    ),
    Lock(
        "release-tools",
        "util/requirements-release-tools.in",
        "util/requirements-release-tools.txt",
        (),
    ),
)


def _uv() -> str:
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit(
            "uv is not on PATH. Install it (https://docs.astral.sh/uv/) and re-run."
        )
    return uv


def compile_lock(lock: Lock, output: Path, upgrade: bool = False) -> None:
    cmd = [
        _uv(),
        "pip",
        "compile",
        lock.source,
        "--universal",
        "--python-version",
        PYTHON_VERSION,
        "--generate-hashes",
        "--quiet",
        "--custom-compile-command",
        "python util/freeze_lock.py",
        "-o",
        str(output),
    ]
    for package in lock.local:
        cmd += ["--no-emit-package", package]
    if upgrade:
        cmd.append("--upgrade")
    try:
        result = subprocess.run(cmd, cwd=REPO_ROOT, check=False, timeout=600)
    except subprocess.TimeoutExpired as e:
        raise SystemExit(
            f"uv pip compile for the {lock.name} lock did not finish in 10 minutes. "
            "Check network access to PyPI and re-run."
        ) from e
    if result.returncode != 0:
        raise SystemExit(
            f"uv pip compile failed for the {lock.name} lock ({lock.source}). "
            "On a network that intercepts TLS, set UV_NATIVE_TLS=1."
        )


def pins(path: Path) -> dict[str, frozenset[str]]:
    """{requirement: hashes}, ignoring comments and layout."""
    entries: dict[str, set[str]] = {}
    current = ""
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip().rstrip("\\").strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("--hash="):
            entries[current].add(line.removeprefix("--hash="))
            continue
        current = " ".join(line.split())
        entries[current] = set()
    return {req: frozenset(hashes) for req, hashes in entries.items()}


def check(lock: Lock) -> bool:
    committed = REPO_ROOT / lock.output
    if not committed.is_file():
        print(f"::error::{lock.output} is missing. Run: python util/freeze_lock.py")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        fresh = Path(tmp) / committed.name
        shutil.copyfile(committed, fresh)
        compile_lock(lock, fresh)
        want, got = pins(committed), pins(fresh)
    if want == got:
        print(f"ok  {lock.name}: {lock.output} matches {lock.source}")
        return True
    added = sorted(set(got) - set(want))
    removed = sorted(set(want) - set(got))
    rehashed = sorted(k for k in set(want) & set(got) if want[k] != got[k])
    print(
        f"::error::{lock.output} is stale: its inputs changed since it was compiled. "
        "Run `python util/freeze_lock.py` and commit the result."
    )
    for label, items in (("add", added), ("drop", removed), ("rehash", rehashed)):
        for item in items:
            print(f"    {label:6} {item}")
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "names", nargs="*", help="locks to process (default: all)", metavar="LOCK"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="fail on a stale lock")
    mode.add_argument(
        "--upgrade", action="store_true", help="re-pin to the newest versions"
    )
    args = parser.parse_args(argv)

    by_name = {lock.name: lock for lock in LOCKS}
    unknown = [n for n in args.names if n not in by_name]
    if unknown:
        parser.error(f"unknown lock(s) {unknown}; choose from {sorted(by_name)}")
    selected = [by_name[n] for n in args.names] or list(LOCKS)

    if args.check:
        results = [check(lock) for lock in selected]
        return 0 if all(results) else 1
    for lock in selected:
        compile_lock(lock, REPO_ROOT / lock.output, upgrade=args.upgrade)
        print(f"wrote {lock.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
