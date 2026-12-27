# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""List files where a PR puts back an older version of main.

A bad merge can restore a file to how it was before a fix, with no conflict and
green checks. This catches whole-file restores, not a fix lost inside a file.

    python util/agent_ui_release/undoes_main.py 11643 11654
"""

import argparse
import subprocess
import sys


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], capture_output=True, encoding="utf-8", check=True, timeout=300
    ).stdout


def changed(raw: str):
    """(path, old blob, new blob) for each modified file in `--raw` output."""
    for line in raw.splitlines():
        if line.startswith(":"):
            meta, path = line.split("\t", 1)
            _, _, old, new, status = meta.split()
            if status == "M":
                yield path, old, new


def replaced_versions(base: str, commits: int) -> dict:
    """{(path, blob): commit title} for each version main has moved on from."""
    seen: dict = {}
    raw = ["--raw", "--no-renames", "--abbrev=40"]
    log = git("log", "--first-parent", *raw, "--format=%x00%s", f"-n{commits}", base)
    for entry in log.split("\0")[1:]:
        title, _, files = entry.partition("\n")
        for path, old, _new in changed(files):
            seen.setdefault((path, old), title)
    return seen


def undone(ref: str, main: str = "origin/main", commits: int = 700) -> list:
    """(path, title of the main commit undone) for each file `ref` sets back."""
    base = git("merge-base", main, ref).strip()
    versions = replaced_versions(base, commits)
    diff = git("diff", "--raw", "--no-renames", "--abbrev=40", base, ref)
    return [
        (path, versions[path, new])
        for path, _old, new in changed(diff)
        if (path, new) in versions
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pr", nargs="+", type=int, help="pull request numbers")
    parser.add_argument("--remote", default="origin")
    args = parser.parse_args()
    git("fetch", "-q", args.remote, "main")
    found = False
    for pr in args.pr:
        git("fetch", "-q", args.remote, f"pull/{pr}/head")
        head = git("rev-parse", "FETCH_HEAD").strip()
        for path, title in undone(head, f"{args.remote}/main"):
            found = True
            print(f"#{pr} {path} goes back to before: {title}")
    if not found:
        print("No file goes back to an older version of main.")
    return int(found)


if __name__ == "__main__":
    sys.exit(main())
