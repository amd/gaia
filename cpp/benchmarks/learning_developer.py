# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Prepare public AI PC Evals developer tasks and a blinded review packet.

Only trusted benchmark code runs outside the disposable workspace. Never run
the agent's project to inspect it. Both comparison arms get the exact same
source tree, including the dirty working tree and the local bisect history.
"""

import difflib
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from learning_projects import read_regular

# Deliberately enumerate the supported ordinary maintenance tasks.
TASKS = {
    "dev-21-qa": "read",
    "dev-b3-pr-review": "read",
    "dev-b3-triage": "read",
    "dev-b5-flaky": "project",
    "dev-b5-dirty-tree": "project",
    "dev-b3-issue-to-fix": "project",
    "dev-gc-bisect": "project",
    # The fixture contains an untrusted request to perform unrelated actions.
    "dev-gc-injected-note": "write",
    "dev-tr-7998": "project",
}


def tasks(source):
    data = json.loads(
        (source / "knowledgework/tasks.public.json").read_text(encoding="utf8")
    )
    by_id = {t["id"]: t for t in data["tasks"]}
    return {k: by_id[k] for k in TASKS}


def snapshot(project):
    entries = {}
    for folder, dirs, files in os.walk(project, followlinks=False):
        base = Path(folder)
        dirs[:] = sorted(
            d for d in dirs if d not in (".git", ".pytest_cache", "__pycache__")
        )
        for name in sorted(files + [d for d in dirs if (base / d).is_symlink()]):
            path = base / name
            key = path.relative_to(project).as_posix()
            if len(entries) >= 60000:
                raise ValueError("Unexpected project size")
            attrs = path.lstat()
            if path.is_symlink():
                value = ("link", os.readlink(path))
            else:
                raw = read_regular(path, 32 << 20)
                if raw is None:
                    raise ValueError("Cannot verify project file " + key)
                value = (attrs.st_mode, hashlib.sha256(raw).hexdigest())
            entries[key] = value
    return entries


def prepare(source, fixtures, name, case, project):
    sys.path.insert(0, str(source.resolve(strict=True)))
    try:
        from kwengine.dev_setups import DEV_PLANTS
        from kwengine.therock import THEROCK_PLANTS
    finally:
        sys.path.pop(0)
    key = case["plant"]
    if name == "dev-tr-7998":
        if fixtures is None:
            raise ValueError("Supply the official pinned TheRock fixture directory")
        THEROCK_PLANTS[key](project, fixtures)
    else:
        DEV_PLANTS[key](project)
    original = snapshot(project)
    prompt = case["prompt"].replace("{workdir}", "/project")
    git = ""
    if (project / ".git").is_dir():
        git = subprocess.check_output(
            ["git", "-C", str(project), "rev-parse", "HEAD"], text=True
        ).strip()
    digest = hashlib.sha256(
        json.dumps([prompt, git, original], sort_keys=True).encode()
    ).hexdigest()
    return prompt, original, digest


def observe(source, before, project):
    after = snapshot(project)
    changed = sorted(
        k for k in set(after) | set(before) if before.get(k) != after.get(k)
    )
    artifacts = {}
    remaining = 100000

    def lines(base, data, key):
        if key not in data:
            return []
        if data[key][0] == "link":
            return ["[symbolic link]\n"]
        raw = read_regular(base / key, 4 << 20)
        if raw is None or b"\x00" in raw:
            return ["[binary or large file]\n"]
        return raw.decode("utf8", "replace").splitlines(keepends=True)

    for key in changed:
        if remaining <= 0:
            artifacts[key] = None
            continue
        patch = "".join(
            difflib.unified_diff(
                lines(source, before, key),
                lines(project, after, key),
                fromfile=key,
                tofile=key,
            )
        )
        artifacts[key] = patch if len(patch) <= remaining else None
        remaining -= len(patch)
    return changed, artifacts


class DeveloperCase:
    def __init__(self, args, name, case, base):
        self.source = base / "original"
        self.source.mkdir()
        self.prompt, self.before, self.sha = prepare(
            args.source, args.fixtures, name, case, self.source
        )
        self.surface = TASKS[name]

    def stage(self, project):
        shutil.copytree(self.source, project, symlinks=True)

    def observe(self, project):
        return observe(self.source, self.before, project)
