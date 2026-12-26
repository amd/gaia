#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Keep one verified copy of the release files pull requests install.

    python release_mirror.py fill  --dir release-mirror scripts:linux-x64 win-setup
    python release_mirror.py pick  --dir release-mirror --out picked scripts:linux-x64
    python release_mirror.py check --dir release-mirror

Every download of a release asset adds to GAIA's public download count, so a
pull-request run of test_installers_headless.yml fetches a file here once and
every row installs that copy. The release is the one the checked-in fixture
names, and each file must match the SHA-256 the fixture records for it (the
`digest` GitHub publishes per asset).

What to fetch is named by `scripts:<platform>`, everything install.sh,
install.ps1 and the desktop app's setup download there, or by an installer id
from resolve_release.py, such as win-setup.

Files land at <dir>/download/<tag>/<name>, the path they have under
github.com/amd/gaia/releases, so file://<dir> works as GAIA_RELEASES_URL and
file://<dir>/download/<tag> as GAIA_RC_FLAGSHIP_URL.

`fill` replaces a copy that fails its checksum, with a warning. `pick` and
`check` never download: a missing or bad file is an error.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import resolve_release  # noqa: E402

FIXTURE = HERE.parents[1] / "tests" / "fixtures" / "github" / "releases.json"

# The platform's name in gaia-cli-* and gaiacpp-*; the rest use the key itself.
PLATFORMS = {
    "linux-x64": ("linux-amd64", "linux-x64"),
    "darwin-arm64": ("darwin-arm64", "darwin-arm64"),
    "darwin-x64": ("darwin-amd64", None),
    "win32-x64": ("windows-amd64.exe", "windows-x64.exe"),
}
_DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
ATTEMPTS = 4
BACKOFF_SECONDS = 5.0


def load_release() -> Dict[str, Any]:
    """The fixture release the journeys test: its tag and assets by name."""
    os.environ.setdefault(resolve_release.FIXTURE_ENV, str(FIXTURE))
    releases = resolve_release.list_releases()
    tag = resolve_release.pick_default(releases)
    release = next(r for r in releases if r["tag_name"] == tag)
    return {"tag": tag, "assets": {a["name"]: a for a in release["assets"]}}


def script_files(platform: str, published: Dict[str, Any]) -> List[str]:
    """What the install scripts and the app's setup fetch on *platform*."""
    if platform not in PLATFORMS:
        raise SystemExit(
            f"error: no platform {platform!r}; expected one of {', '.join(PLATFORMS)}"
        )
    cli, gaiacpp = PLATFORMS[platform]
    exe = ".exe" if platform.startswith("win32") else ""
    names = [
        "gaia-core-SHA256SUMS.txt",
        f"gaia-core-{platform}.tar.gz",
        "gaia-tui-SHA256SUMS.txt",
        f"gaia-cli-{cli}",
        "gaia-agent-release.json",
        "gaia-agent.yaml",
        f"gaia-agent-{platform}{exe}",
    ]
    # The scripts carry on without gaiacpp, so its absence is only right on a
    # release that has none.
    if gaiacpp and "gaiacpp-SHA256SUMS.txt" in published:
        names += ["gaiacpp-SHA256SUMS.txt", f"gaiacpp-{gaiacpp}"]
    return names


def wanted(release: Dict[str, Any], wants: List[str]) -> List[str]:
    """Asset names for *wants*, each once; one the release lacks is an error."""
    assets = release["assets"]
    ids = resolve_release.expected_assets(release["tag"], assets)
    names: List[str] = []
    for want in wants:
        if want.startswith("scripts:"):
            names += script_files(want.split(":", 1)[1], assets)
        elif want in ids:
            names.append(ids[want])
        else:
            raise SystemExit(
                f"error: unknown file set {want!r}; expected scripts:<platform> "
                f"or one of {', '.join(sorted(ids))}"
            )
    missing = sorted(set(names) - set(assets))
    if missing:
        raise SystemExit(f"error: {release['tag']} publishes no {', '.join(missing)}")
    return list(dict.fromkeys(names))


def problem_with(path: Path, asset: Dict[str, Any]) -> Optional[str]:
    """Why *path* is not the published file, or None when it is."""
    m = _DIGEST_RE.match(str(asset.get("digest", "")))
    if not m:
        raise SystemExit(
            f"error: the release fixture has no sha256 digest for {asset['name']}; "
            f"copy `digest` from the GitHub releases API into {FIXTURE}"
        )
    if not path.is_file():
        return "is missing"
    sha = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            sha.update(block)
    if sha.hexdigest() != m.group(1):
        return f"has SHA-256 {sha.hexdigest()}, expected {m.group(1)}"
    return None


def download(url: str, dest: Path) -> None:
    """*url* to *dest*, retried on a dropped connection or a 5xx, not a 4xx."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp, dest.open("wb") as fh:
                shutil.copyfileobj(resp, fh, 1 << 20)
            return
        except OSError as exc:  # URLError, HTTPError and timeouts are OSErrors
            final = isinstance(exc, urllib.error.HTTPError) and exc.code < 500
            if final or attempt == ATTEMPTS:
                raise SystemExit(
                    f"error: could not download {url} (attempt {attempt}): {exc}"
                ) from exc
            wait = BACKOFF_SECONDS * 2 ** (attempt - 1)
            print(f"{url}: {exc}; retrying in {wait:.0f} s", flush=True)
            time.sleep(wait)


def folder(root: Path, tag: str) -> Path:
    return root / "download" / tag


def fill(root: Path, release: Dict[str, Any], names: List[str]) -> List[str]:
    """Make *root* hold every file, verified. Returns the names it downloaded."""
    dest = folder(root, release["tag"])
    dest.mkdir(parents=True, exist_ok=True)
    fetched = []
    for name in names:
        asset = release["assets"][name]
        path = dest / name
        problem = problem_with(path, asset)
        if problem is None:
            print(f"have {name}", flush=True)
            continue
        if path.exists():
            print(
                f"::warning::the cached {name} {problem}; downloading it again",
                flush=True,
            )
        part = dest / f"{name}.part"
        print(f"GET {asset['browser_download_url']}", flush=True)
        download(asset["browser_download_url"], part)
        problem = problem_with(part, asset)
        if problem:
            part.unlink()
            raise SystemExit(f"error: the downloaded {name} {problem}")
        os.replace(part, path)
        fetched.append(name)
    print(f"{len(fetched)} of {len(names)} file(s) downloaded from GitHub", flush=True)
    return fetched


def require(root: Path, release: Dict[str, Any], names: List[str]) -> None:
    for name in names:
        problem = problem_with(
            folder(root, release["tag"]) / name, release["assets"][name]
        )
        if problem:
            raise SystemExit(f"error: {name} in {root} {problem}")


def pick(root: Path, out: Path, release: Dict[str, Any], names: List[str]) -> None:
    require(root, release, names)
    dest = folder(out, release["tag"])
    dest.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copyfile(folder(root, release["tag"]) / name, dest / name)


def check(root: Path, release: Dict[str, Any]) -> List[str]:
    """Verify every file under *root*; one the release does not list is an error."""
    dest = folder(root, release["tag"])
    found = sorted(p for p in root.rglob("*") if p.is_file())
    if not found:
        raise SystemExit(f"error: {root} holds no release files")
    for path in found:
        if path.parent != dest or path.name not in release["assets"]:
            raise SystemExit(f"error: {path} is not a file of {release['tag']}")
    names = [p.name for p in found]
    require(root, release, names)
    return names


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="command", required=True)
    for command in ("fill", "pick", "check"):
        p = sub.add_parser(command)
        p.add_argument("--dir", required=True, type=Path)
        if command == "pick":
            p.add_argument("--out", required=True, type=Path)
        if command != "check":
            p.add_argument("wants", nargs="+", metavar="scripts:<platform>|<id>")
    args = ap.parse_args(argv)

    release = load_release()
    if args.command == "check":
        names = check(args.dir, release)
        print(f"{len(names)} file(s) of {release['tag']} verified")
        return 0
    names = wanted(release, args.wants)
    if args.command == "fill":
        fill(args.dir, release, names)
    else:
        pick(args.dir, args.out, release, names)
    return 0


if __name__ == "__main__":
    sys.exit(main())
