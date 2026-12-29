# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Find and remove the disk space release testing leaves behind.

Every test home that downloads its own models adds 25 to 50 GB, and nobody notices until
the disk is full and tests fail for the wrong reason. This lists, under the test root:

  copy     a model the shared models folder also holds (safe to delete)
  partial  an unfinished download nothing has written to for an hour (safe to delete)
  only     a model held nowhere else, even beside an unfinished file (listed, never deleted)

    disk_use.py C:/gaia-test             # list
    disk_use.py C:/gaia-test --delete    # delete copies and partials
    disk_use.py C:/gaia-test --gate      # for the end of a pass: exit 1 if any are left

It looks only under the test root, never follows links, and skips a home that is running.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

PARTIAL = (".incomplete", ".partial", ".part", ".crdownload", ".aria2")
#: Folders with thousands of small files and never a model.
SKIP = {"node_modules", ".venv", "venv", "site-packages"}
#: ROOT/<pass>/<home>/.cache/huggingface/hub/models--x is the deepest a test home goes.
DEPTH = 6
SETTLED_SECONDS = 3600
SMALL = 50_000_000
#: Below this, model downloads and loads start failing for lack of space.
LOW_GB = 30


def default_shared() -> Path:
    hub = os.environ.get("HF_HUB_CACHE")
    if hub:
        return Path(hub)
    home = os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface"
    return Path(home) / "hub"


def is_link(path: str) -> bool:
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda p: False)(path)


def measure(folder: str) -> tuple[int, float, bool]:
    """Bytes held, when last written, and whether a download in it is unfinished."""
    size, newest, partial = 0, 0.0, False
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not is_link(os.path.join(root, d))]
        for name in files:
            path = os.path.join(root, name)
            if is_link(path):
                continue
            try:
                st = os.stat(path)
            except OSError:
                continue
            size, newest = size + st.st_size, max(newest, st.st_mtime)
            partial = partial or name.lower().endswith(PARTIAL)
    return size, newest, partial


def find(root: Path, shared: Path, now: float | None = None) -> list[dict]:
    """Model folders and loose partial downloads under *root*, biggest first."""
    now = now or time.time()
    rows: list[dict] = []
    for base, dirs, files in os.walk(root):
        if (
            ".git" in files
            or ".git" in dirs
            or len(Path(base).relative_to(root).parts) >= DEPTH
        ):
            dirs[:] = []  # a source checkout, or too deep to be a models folder
            continue
        keep = []
        for d in dirs:
            path = os.path.join(base, d)
            if d in SKIP or is_link(path) or Path(path) == shared:
                continue
            if not d.startswith("models--"):
                keep.append(d)
                continue
            size, newest, partial = measure(path)
            if size < SMALL and not partial:
                continue
            kind = "copy" if complete(shared / d) else "only"
            if partial and (kind == "copy" or not finished(path)):
                kind = "partial"
            busy = now - newest < SETTLED_SECONDS
            rows.append({"path": path, "bytes": size, "kind": kind, "busy": busy})
        dirs[:] = keep
        for name in files:
            if name.lower().endswith(PARTIAL):
                path = os.path.join(base, name)
                st = os.stat(path)
                rows.append({"path": path, "bytes": st.st_size, "kind": "partial",
                             "busy": now - st.st_mtime < SETTLED_SECONDS})  # fmt: skip
    return sorted(rows, key=lambda r: -r["bytes"])


def finished(folder: str) -> bool:
    """Whether *folder* holds a finished file big enough to be weights."""
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not is_link(os.path.join(root, d))]
        for name in files:
            path = os.path.join(root, name)
            if name.lower().endswith(PARTIAL) or is_link(path):
                continue
            if os.path.getsize(path) >= SMALL:
                return True
    return False


def complete(model: Path) -> bool:
    if not model.is_dir():
        return False
    size, _, partial = measure(str(model))
    return size >= SMALL and not partial


def plain(path) -> str:
    return str(path).replace("\\", "/").lower()


def running_under(root: Path) -> list[str]:
    """Command lines of running programs that mention *root*."""
    import psutil

    needle, out = plain(root), []
    for proc in psutil.process_iter(["cmdline"]):
        if proc.pid == os.getpid():
            continue
        line = plain(" ".join(proc.info["cmdline"] or []))
        if needle in line:
            out.append(line)
    return out


def home_of(path: str, root: Path) -> str:
    """The folder just under *root* that holds *path*, ending in a slash."""
    return plain(root / Path(path).relative_to(root).parts[0]) + "/"


def remove(path: str) -> None:
    if os.path.isdir(path):
        shutil.rmtree(("\\\\?\\" if os.name == "nt" else "") + os.path.abspath(path))
    else:
        os.remove(path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("root", type=Path)
    ap.add_argument("--shared", type=Path, default=default_shared())
    ap.add_argument("--delete", action="store_true")
    ap.add_argument("--gate", action="store_true")
    a = ap.parse_args(argv)
    root = a.root.resolve()
    if not root.is_dir() or root == Path.home().resolve() or root == Path(root.anchor):
        ap.error(f"{root} is not a test folder; pass the one your test homes live in")
    rows, live = find(root, a.shared.resolve()), running_under(root)
    left = 0
    for r in rows:
        in_use = r["busy"] or any(home_of(r["path"], root) in plain(c) for c in live)
        note = "in use, kept" if in_use else ""
        if r["kind"] != "only" and not in_use:
            left += 1
            if a.delete:
                remove(r["path"])
                left, note = left - 1, "deleted"
        print(f"{r['bytes'] / 1e9:7.1f} GB  {r['kind']:<8}{note:<14}{r['path']}")
    free = shutil.disk_usage(root).free / 1e9
    print(
        f"{free:.0f} GB free" + (f" (low: under {LOW_GB} GB)" if free < LOW_GB else "")
    )
    if a.gate and left:
        print(f"{left} leftover(s): run again with --delete")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
