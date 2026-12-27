#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Rewrite the release fixture pull-request CI reads instead of the GitHub API.

    GH_TOKEN=$(gh auth token) python installer/headless/refresh_release_fixture.py

Run it after a final release publishes, and after a candidate that ships a new
installer asset. It keeps the newest complete release of each kind, and the
final before the newest one, which the upgrade rows install first. Only the
fields the installer journeys and the website read are kept.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import resolve_release as resolve

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "fixtures"
    / "github"
    / "releases.json"
)
ABOUT = (
    "GitHub API snapshot that pull-request CI reads instead of the live API. Do not "
    "edit by hand: run installer/headless/refresh_release_fixture.py after a final "
    "release, and after a candidate that ships a new installer asset."
)
RELEASE_FIELDS = ("tag_name", "draft", "prerelease", "published_at", "html_url")
ASSET_FIELDS = ("name", "browser_download_url", "size", "download_count")


def select(releases: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The releases the fixture needs, newest version first."""
    by_tag = {r["tag_name"]: r for r in releases}
    finals = [r for r in releases if not r["prerelease"]]
    candidates = [r for r in releases if r["prerelease"]]
    newest = resolve.pick_default(releases)
    tags = {newest, resolve.pick_default(finals), resolve.pick_default(candidates)}
    previous = resolve.previous_stable(releases, newest)
    if previous:
        tags.add(previous["tag_name"])
    return [by_tag[t] for t in sorted(tags, key=resolve.sort_key, reverse=True)]


def build(repo: Dict[str, Any], releases: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "about": ABOUT,
        "repo": {k: repo[k] for k in ("stargazers_count", "forks_count")},
        "releases": [
            {
                **{k: r[k] for k in RELEASE_FIELDS},
                "assets": [{k: a[k] for k in ASSET_FIELDS} for a in r["assets"]],
            }
            for r in select(releases)
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--out", type=Path, default=FIXTURE)
    args = ap.parse_args(argv)

    # Set, it would make the fixture its own source.
    os.environ.pop(resolve.FIXTURE_ENV, None)
    data = build(resolve._get(resolve.API), resolve.list_releases())
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"{args.out}: {', '.join(r['tag_name'] for r in data['releases'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
