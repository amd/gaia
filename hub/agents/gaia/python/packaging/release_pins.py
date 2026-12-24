# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Find and hash the published programs ``binaries.lock.json`` pins but this package does not build.

* ``tui`` -- the newest ``terminal-hub`` on the hub.
* ``gaiacpp`` -- the newest final core GAIA release on GitHub, the build
  ``gaia init`` and the daemon download.

``newest`` prints ``key=value`` lines for ``$GITHUB_OUTPUT``. It resolves what
is published now instead of reading the committed pin, which once stayed four
releases behind. ``gaiacpp-metas`` downloads one release's binaries, checks each
against that release's own SHA-256 list, and writes the metas
``gen_binaries_lock.py`` reads.

Usage::

    release_pins.py newest --lock PATH
    release_pins.py gaiacpp-metas --version X.Y.Z --out DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gen_binaries_lock import GAIACPP_ARTIFACT_NAMES  # noqa: E402

CORE_VERSION_FILE = Path(__file__).resolve().parents[5] / "src/gaia/version.py"
LATEST_RELEASE_URL = "https://api.github.com/repos/amd/gaia/releases/latest"
RELEASES_DOWNLOAD_URL = "https://github.com/amd/gaia/releases/download"
SUMS_NAME = "gaiacpp-SHA256SUMS.txt"
# The WAF in front of hub.amd-gaia.ai 403s urllib's default User-Agent.
USER_AGENT = "gaia-release/1 (+https://github.com/amd/gaia)"
_CORE_VERSION_RE = re.compile(r'(?m)^__version__\s*=\s*"([^"]+)"')
_FINAL_RE = re.compile(r"^\d+\.\d+\.\d+$")
_SUM_RE = re.compile(r"^([0-9a-f]{64})\s+\*?(\S+)$")
_ATTEMPTS = 5


def _get(url: str) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    token = os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            missing = isinstance(e, urllib.error.HTTPError) and e.code == 404
            if missing or attempt == _ATTEMPTS:
                raise SystemExit(f"error: could not download {url}: {e}") from e
            print(f"  attempt {attempt} for {url} failed: {e}", file=sys.stderr)
            time.sleep(10)
    raise AssertionError("unreachable")


def _key(version: str) -> tuple[int, ...]:
    if not _FINAL_RE.match(version):
        raise SystemExit(f"error: {version!r} is not a final X.Y.Z version.")
    return tuple(int(n) for n in version.split("."))


def newest_pins(lock: dict, get=_get) -> dict[str, str]:
    """The newest published version and base URL of ``tui`` and ``gaiacpp``."""
    tui = lock["components"]["tui"]
    hub_dir = tui["baseUrl"].rstrip("/").rsplit("/", 1)[0]
    tui_version = json.loads(get(f"{hub_dir}/manifest.json"))["latest_version"]
    tag = json.loads(get(LATEST_RELEASE_URL))["tag_name"]
    gaiacpp_version = tag.removeprefix("v")
    for component, version in (("tui", tui_version), ("gaiacpp", gaiacpp_version)):
        pinned = lock["components"][component]["componentVersion"]
        if _key(version) < _key(pinned):
            raise SystemExit(
                f"error: the newest published {component} is {version}, older than "
                f"the {pinned} binaries.lock.json already pins. Refusing to move "
                "users back; check what was published."
            )
    return {
        "tui_version": tui_version,
        "tui_base_url": f"{hub_dir}/{tui_version}",
        "gaiacpp_version": gaiacpp_version,
        "gaiacpp_base_url": f"{RELEASES_DOWNLOAD_URL}/v{gaiacpp_version}",
    }


def gaiacpp_metas(version: str, get=_get) -> list[dict]:
    """One checked lock record per platform the release attaches a gaiacpp for."""
    _key(version)
    base = f"{RELEASES_DOWNLOAD_URL}/v{version}"
    sums = {}
    listing = get(f"{base}/{SUMS_NAME}").decode("utf-8")
    for line in listing.splitlines():
        m = _SUM_RE.match(line.strip())
        if m:
            name = m.group(2)
            if name in sums:
                raise SystemExit(f"error: duplicate {name} in {SUMS_NAME}.")
            sums[name] = m.group(1)
    metas = []
    for platform, filename in sorted(GAIACPP_ARTIFACT_NAMES.items()):
        # The first native flagship must precede the final carrying Intel.
        # Only an absent Intel entry on a known older release is optional.
        # A malformed or advertised entry still has to verify.
        if (
            platform == "darwin-x64"
            and _key(version) <= (0, 28, 1)
            and filename not in listing
        ):
            print(
                f"::notice::Core {version} predates Intel gaiacpp. No Intel pin "
                "will be generated. Regenerate the lock after the core release.",
                file=sys.stderr,
            )
            continue
        data = get(f"{base}/{filename}")
        actual = hashlib.sha256(data).hexdigest()
        if actual != sums.get(filename):
            raise SystemExit(
                f"error: {base}/{filename} has sha256 {actual}, but {SUMS_NAME} "
                f"says {sums.get(filename)}. Refusing to pin it."
            )
        metas.append(
            {
                "component": "gaiacpp",
                "platform": platform,
                "filename": filename,
                "executable": (
                    "gaiacpp.exe" if filename.endswith(".exe") else "gaiacpp"
                ),
                "sha256": actual,
                "size": len(data),
            }
        )
    return metas


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    newest = sub.add_parser("newest")
    newest.add_argument("--lock", required=True, type=Path)
    metas = sub.add_parser("gaiacpp-metas")
    metas.add_argument("--version", required=True)
    metas.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)

    if args.cmd == "newest":
        pins = newest_pins(json.loads(args.lock.read_text(encoding="utf-8")))
        core = _CORE_VERSION_RE.search(CORE_VERSION_FILE.read_text(encoding="utf-8"))[1]
        if pins["tui_version"] != core:
            print(
                f"::warning::the newest terminal-hub is {pins['tui_version']}, but this "
                f"commit is GAIA {core}. If this flagship ships with core "
                f"{core}, stop: publish terminal-hub {core} "
                "first (dispatch release_components.yml), or the final core release "
                "will refuse this flagship.",
                file=sys.stderr,
            )
        for key, value in pins.items():
            print(f"{key}={value}")
        return 0

    args.out.mkdir(parents=True, exist_ok=True)
    for meta in gaiacpp_metas(args.version):
        path = args.out / f"gaiacpp-{meta['platform']}.meta.json"
        path.write_text(json.dumps([meta], indent=2), encoding="utf-8")
        print(f"  ok  gaiacpp/{meta['platform']}  {meta['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
