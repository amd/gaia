#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Prepare the Intel Mac (darwin-x64) files for a release that is already out.

publish.yml never waits for the Intel Mac runner: it publishes the release
without darwin-x64 and a late job attaches whatever that build delivered. This
script decides what that job uploads and what the release notes say:

* ``gaia-core-darwin-x64.tar.gz``, with ``gaia-core-SHA256SUMS.txt`` rewritten
  to cover it (install.sh refuses a file with no checksum line);
* ``gaia-<version>-darwin-x64.pkg``, with ``gaia-installers-SHA256SUMS.txt``
  rewritten the same way, when the release ships one for Intel at all;
* for an RC, ``gaia-agent-darwin-x64`` and a ``gaia-agent-release.json`` that
  lists it, so the RC core on an Intel Mac can install its agent.

Whatever is missing is named in one marked block at the end of the release
notes. A re-run replaces that block, or removes it once nothing is missing.

It reads the release's current checksum files and notes from ``--current`` and
writes everything to upload into ``--out``, listed in ``upload.txt``, plus
``body.md`` when the notes change. The job does the ``gh`` calls.

Usage::

    python util/intel_mac_release_assets.py --tag v0.28.0-rc7 \\
        --version 0.28.0-rc.7 --commit "$GITHUB_SHA" --package true \\
        --installers-attached true --core-dir core --pkg-dir pkg \\
        --flagship-dir flagship --current current --out attach
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "installer" / "tui"))
sys.path.insert(0, str(REPO_ROOT / "util"))

import artifacts  # noqa: E402
import gaiapy_rc_assets  # noqa: E402

PLATFORM = "darwin-x64"
CORE = f"gaia-core-{PLATFORM}.tar.gz"
CORE_SUMS = "gaia-core-SHA256SUMS.txt"
INSTALLER_SUMS = "gaia-installers-SHA256SUMS.txt"
NOTES_START = "<!-- intel-mac:start -->"
NOTES_END = "<!-- intel-mac:end -->"
_NOTES_BLOCK_RE = re.compile(
    r"\n*" + re.escape(NOTES_START) + r".*?" + re.escape(NOTES_END) + r"\n*",
    re.DOTALL,
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def with_checksum(sums: str, name: str, sha256: str) -> str:
    """``sums`` with ``name``'s line replaced by (or extended with) ``sha256``."""
    kept = [
        line
        for line in sums.splitlines()
        if line.split(maxsplit=1)[1:] not in ([name], [f"*{name}"])
    ]
    return "\n".join([*kept, f"{sha256}  {name}"]) + "\n"


def notes_with(body: str, missing: list[str]) -> str:
    """``body`` with its Intel Mac block replaced, or removed when nothing is missing."""
    body = _NOTES_BLOCK_RE.sub("\n", body).rstrip("\n")
    if not missing:
        return body + "\n"
    names = ", ".join(f"`{n}`" for n in missing)
    return (
        f"{body}\n\n{NOTES_START}\n"
        f"> [!NOTE]\n> **Intel Mac:** {names} did not build in time and "
        "is not attached. Publishing does not wait for the Intel Mac runner; "
        "every other platform is complete.\n"
        f"{NOTES_END}\n"
    )


def _find(root: Path, name: str) -> Path | None:
    if not root.is_dir():
        return None
    return next((p for p in sorted(root.rglob(name)) if p.is_file()), None)


def _sums(current: Path, name: str) -> str:
    path = current / name
    if not path.is_file():
        raise SystemExit(
            f"::error::the release has no {name} to add the Intel Mac checksum to. "
            "Re-run the job that attaches it ('GitHub Release' for the core, "
            "'Attach terminal installers' for the packages), then this one."
        )
    return path.read_text(encoding="utf-8")


def prepare(
    *,
    tag: str,
    version: str,
    commit: str,
    package: bool,
    installers_attached: bool,
    core_dir: Path,
    pkg_dir: Path,
    flagship_dir: Path | None,
    current: Path,
    out: Path,
) -> tuple[list[str], list[str], bool]:
    """Stage the uploads in ``out``. Returns (uploads, missing, notes_changed)."""
    out.mkdir(parents=True, exist_ok=True)
    uploads: list[str] = []
    missing: list[str] = []

    core = _find(core_dir, CORE)
    if core:
        shutil.copyfile(core, out / CORE)
        sums = with_checksum(_sums(current, CORE_SUMS), CORE, _sha256(core))
        (out / CORE_SUMS).write_text(sums, encoding="utf-8")
        uploads += [CORE, CORE_SUMS]
    else:
        missing.append(CORE)

    if package:
        (pkg_name, _), *_ = artifacts.artifacts_for(PLATFORM, version)
        pkg = _find(pkg_dir, pkg_name)
        if pkg and installers_attached:
            shutil.copyfile(pkg, out / pkg_name)
            sums = with_checksum(_sums(current, INSTALLER_SUMS), pkg_name, _sha256(pkg))
            (out / INSTALLER_SUMS).write_text(sums, encoding="utf-8")
            uploads += [pkg_name, INSTALLER_SUMS]
        else:
            missing.append(pkg_name)

    if flagship_dir is not None:
        agent = f"gaia-agent-{PLATFORM}"
        found = gaiapy_rc_assets.collect(flagship_dir) if flagship_dir.is_dir() else {}
        if PLATFORM in found:
            with tempfile.TemporaryDirectory() as tmp:
                manifest = gaiapy_rc_assets.build_release(
                    flagship_dir,
                    tag,
                    commit,
                    Path(tmp),
                    gaiapy_rc_assets.agent_version(),
                )
                filename = manifest["platforms"][PLATFORM]["filename"]
                for name in (filename, gaiapy_rc_assets.RELEASE_MANIFEST_NAME):
                    shutil.copyfile(Path(tmp) / name, out / name)
                    uploads.append(name)
        else:
            missing.append(agent)

    body_path = current / "body.md"
    body = body_path.read_text(encoding="utf-8") if body_path.is_file() else ""
    notes = notes_with(body, missing)
    changed = notes.rstrip("\n") != body.rstrip("\n")
    if changed:
        (out / "body.md").write_text(notes, encoding="utf-8")
    (out / "upload.txt").write_text(
        "".join(f"{u}\n" for u in uploads), encoding="utf-8"
    )
    return uploads, missing, changed


def _flag(value: str) -> bool:
    if value not in ("true", "false", ""):
        raise argparse.ArgumentTypeError(f"expected true or false, got '{value}'")
    return value == "true"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--version", required=True, help="npm version, e.g. 0.28.0-rc.7")
    ap.add_argument("--commit", required=True)
    ap.add_argument(
        "--package",
        type=_flag,
        required=True,
        help="true when the release ships an Intel Mac .pkg at all",
    )
    ap.add_argument(
        "--installers-attached",
        type=_flag,
        required=True,
        help="true when 'Attach terminal installers' published its checksum file",
    )
    ap.add_argument("--core-dir", type=Path, required=True)
    ap.add_argument("--pkg-dir", type=Path, required=True)
    ap.add_argument(
        "--flagship-dir", type=Path, help="an RC's gaia-agent-* artifacts (RC only)"
    )
    ap.add_argument("--current", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)

    uploads, missing, changed = prepare(
        tag=args.tag,
        version=args.version,
        commit=args.commit,
        package=args.package,
        installers_attached=args.installers_attached,
        core_dir=args.core_dir,
        pkg_dir=args.pkg_dir,
        flagship_dir=args.flagship_dir,
        current=args.current,
        out=args.out,
    )
    print(f"attach: {' '.join(uploads) or 'nothing'}")
    if missing:
        print(
            f"::warning::{args.tag} is published without its Intel Mac "
            f"{' '.join(missing)}: that build failed or timed out. The release notes "
            "say so. 'Re-run failed jobs' once the Intel Mac runner is healthy to "
            "attach them."
        )
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"uploads={'true' if uploads else 'false'}\n")
            f.write(f"notes={'true' if changed else 'false'}\n")
            f.write(f"missing={' '.join(missing)}\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(
                f"**Intel Mac:** attached {' '.join(f'`{u}`' for u in uploads) or 'nothing'}"
                + (
                    f"; not attached: {' '.join(f'`{m}`' for m in missing)}"
                    if missing
                    else ""
                )
                + "\n"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
