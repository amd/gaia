# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Pack and fetch the prebuilt static OpenSSL that gaiacpp links.

cpp/prebuilt/openssl.json pins one archive per vcpkg triplet by SHA-256. A
triplet with a pin is downloaded and checked; a triplet without one is built
from source by the caller. A pinned archive that is missing or does not match
its checksum is an error, never a reason to build from source instead.

    python util/openssl_prebuilt.py pack  --triplet T --installed DIR --out DIR
    python util/openssl_prebuilt.py fetch --triplet T --dest DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

REPO = "amd/gaia"
PIN_FILE = Path(__file__).resolve().parents[1] / "cpp" / "prebuilt" / "openssl.json"
RELEASE_PREFIX = "deps-openssl-"
RELEASE_RE = re.compile(r"^deps-openssl-[0-9][\w.]*-[0-9]+$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TRIPLET_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)+$")
HOW_TO_FIX = (
    "Fix cpp/prebuilt/openssl.json from the summary of a "
    "build_openssl_prebuilt.yml run, or remove the triplet to build from source."
)


class PrebuiltError(Exception):
    """A pin, archive or download that must stop the build."""


def asset_name(triplet: str) -> str:
    return f"openssl-{triplet}.tar.gz"


def load_pins(path: Path | None = None) -> dict:
    """The pin file, checked: {"release": tag, "triplets": {triplet: sha256}}."""
    path = PIN_FILE if path is None else path
    try:
        pins = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise PrebuiltError(f"cannot read the OpenSSL pins at {path}: {e}") from e
    if not isinstance(pins, dict) or set(pins) != {"release", "triplets"}:
        raise PrebuiltError(f'{path} must hold exactly "release" and "triplets"')
    release, triplets = pins["release"], pins["triplets"]
    if not isinstance(triplets, dict):
        raise PrebuiltError(f'{path}: "triplets" must map a triplet to its SHA-256')
    if triplets and not (isinstance(release, str) and RELEASE_RE.match(release)):
        raise PrebuiltError(
            f'{path}: "release" is {release!r}; pinned triplets need a tag like '
            f"{RELEASE_PREFIX}<openssl version>-<build number>"
        )
    for triplet, digest in triplets.items():
        if not TRIPLET_RE.match(triplet):
            raise PrebuiltError(f"{path}: {triplet!r} is not a vcpkg triplet name")
        if not (isinstance(digest, str) and SHA256_RE.match(digest)):
            raise PrebuiltError(
                f"{path}: {triplet} needs a lowercase 64-character SHA-256, "
                f"got {digest!r}. {HOW_TO_FIX}"
            )
    return pins


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def pack(triplet: str, installed: Path, out: Path) -> tuple[Path, str]:
    """Archive installed/<triplet> as <triplet>/... and return (archive, sha256)."""
    root = installed / triplet
    libs = list((root / "lib").glob("libssl.*")) if root.is_dir() else []
    if not libs or not (root / "include" / "openssl" / "ssl.h").is_file():
        raise PrebuiltError(
            f"{root} holds no static OpenSSL (lib/libssl.* and "
            f"include/openssl/ssl.h); run `vcpkg install openssl:{triplet}` "
            f"with --x-install-root={installed} first"
        )
    if (root / "debug").exists():
        raise PrebuiltError(
            f"{root} holds a debug build; the triplet in cpp/triplets must set "
            "VCPKG_BUILD_TYPE release"
        )
    out.mkdir(parents=True, exist_ok=True)
    archive = out / asset_name(triplet)
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(root, arcname=triplet)
    return archive, sha256_of(archive)


def download(url: str, dest: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "gaia-build"})
    with urllib.request.urlopen(request, timeout=120) as response:
        with dest.open("wb") as f:
            while block := response.read(1 << 20):
                f.write(block)


def _extract(archive: Path, triplet: str, dest: Path) -> None:
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            parts = Path(member.name).parts
            if (
                not parts
                or parts[0] != triplet
                or ".." in parts
                or Path(member.name).is_absolute()
                or not (member.isfile() or member.isdir())
            ):
                raise PrebuiltError(
                    f"{archive.name} holds {member.name!r}, which is not a plain "
                    f"file or folder under {triplet}/; refusing to unpack it"
                )
        tar.extractall(dest, filter="data")


def fetch(
    triplet: str, dest: Path, pins: dict | None = None, fetcher=download
) -> Path | None:
    """Unpack the pinned archive under dest; None when the triplet has no pin."""
    pins = load_pins() if pins is None else pins
    want = pins["triplets"].get(triplet)
    if want is None:
        return None
    name = asset_name(triplet)
    url = f"https://github.com/{REPO}/releases/download/{pins['release']}/{name}"
    dest.mkdir(parents=True, exist_ok=True)
    archive = dest / name
    try:
        fetcher(url, archive)
    except OSError as e:
        raise PrebuiltError(
            f"could not download the pinned OpenSSL for {triplet} from {url}: {e}. "
            f"Check that release {pins['release']} exists in {REPO} and holds {name}."
        ) from e
    got = sha256_of(archive)
    if got != want:
        archive.unlink()
        raise PrebuiltError(
            f"{url} has SHA-256 {got}, but cpp/prebuilt/openssl.json pins {want}. "
            f"The archive is not the one that was pinned. {HOW_TO_FIX}"
        )
    _extract(archive, triplet, dest)
    archive.unlink()
    if not (dest / triplet / "include" / "openssl" / "ssl.h").is_file():
        raise PrebuiltError(f"{name} unpacked without {triplet}/include/openssl/ssl.h")
    return dest


def _set_output(name: str, value: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pack", help="archive a vcpkg install tree")
    p.add_argument("--triplet", required=True)
    p.add_argument("--installed", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    f = sub.add_parser("fetch", help="download and verify the pinned archive")
    f.add_argument("--triplet", required=True)
    f.add_argument("--dest", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "pack":
            archive, digest = pack(args.triplet, args.installed, args.out)
            print(f"{digest}  {archive.name}")
            _set_output("sha256", digest)
            return 0
        installed = fetch(args.triplet, args.dest)
    except PrebuiltError as e:
        print(f"::error::{e}", file=sys.stderr)
        return 1
    if installed is None:
        print(f"No pinned OpenSSL for {args.triplet}; it is built from source.")
        _set_output("installed_dir", "")
    else:
        print(f"Pinned OpenSSL for {args.triplet} verified and unpacked.")
        _set_output("installed_dir", installed.resolve().as_posix())
    return 0


if __name__ == "__main__":
    sys.exit(main())
