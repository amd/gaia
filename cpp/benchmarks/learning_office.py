# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Offline document and data work from the public AI PC Evals prompts.

Use only pre-staged public inputs. Keep binary artifacts in an unserved,
private review directory, outside every agent project. Never execute a
deliverable or embed its content in the public performance report.
"""

import hashlib
import json
import os
import shutil
import stat
import sys
from pathlib import Path

from learning_everyday import relative
from learning_projects import read_regular

SUPPORTED = (
    "kw-03-term-sheet-memo",
    "kw-04-airline-ontime-workbook",
    "kw-05-hmrc-ap-reconcile",
    "kw-06-expense-audit",
    "kw-07-fdic-qbr-deck",
    "kw-08-gsa-invoices",
    "kw-09-incident-logs",
    "kw-10-pii-redaction",
    "kw-11-contract-review",
    "kw-12-walmart-dashboard",
    "kw-13-w3c-action-tracker",
    "kw-14-downloads-folder",
    "kw-15-scans-charts",
    "kw-17-phone-3d-asset",
    "pc-01-halo-pm-report",
    "pc-06-cfo-day1",
    "pc-06-cfo-day4",
    "pc-10-personal-ai-slide",
)


RESEARCH = "kw-01-multihop-research"


def tasks(source, *, research=False):
    public = json.loads(
        (source / "knowledgework/tasks.public.json").read_text(encoding="utf8")
    )
    rows = {r["id"]: r for r in public["tasks"]}
    return {name: rows[name] for name in ((RESEARCH,) if research else SUPPORTED)}


def fingerprint(path):
    attrs = path.lstat()
    if (
        not stat.S_ISREG(attrs.st_mode)
        or attrs.st_nlink != 1
        or attrs.st_size > 256 << 20
    ):
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while data := stream.read(1 << 20):
            digest.update(data)
    return digest.hexdigest()


def inventory(project):
    entries = {}
    for folder, dirs, files in os.walk(project, followlinks=False):
        base = Path(folder)
        for name in files + [d for d in dirs if (base / d).is_symlink()]:
            path = base / name
            if len(entries) >= 4096:
                raise ValueError("Too many files for independent review")
            key = path.relative_to(project).as_posix()
            entries[key] = fingerprint(path)
    return entries


class OfficeCase:
    surface = "project"

    def __init__(self, args, name, case, base):
        if name == RESEARCH:
            if case["inputs"] or case.get("plant"):
                raise ValueError("The research task never receives files")
            self.surface = "public_research"
        elif args.fixtures is None:
            raise ValueError("Supply a folder of public inputs")
        self.source = base / "original"
        self.source.mkdir()
        if case["id"] != name or name not in (*SUPPORTED, RESEARCH):
            raise ValueError("Unsupported public task")
        self.before = {}
        for item in case["inputs"]:
            key = item["path"]
            origin = relative(args.fixtures / name, key)
            target = relative(self.source, key)
            if key in self.before or not origin.resolve(strict=True).is_relative_to(
                args.fixtures.resolve(strict=True)
            ):
                raise ValueError("Duplicate or out-of-tree public input")
            if "url" not in item and item.get("source") != "fixtures":
                raise ValueError("Unrecognized input source")
            if not fingerprint(origin):
                raise ValueError("Invalid input file")
            target.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(origin, target)
            digest = fingerprint(target)
            if not digest or ("url" in item and item.get("sha256") != digest):
                raise ValueError("Public input does not match its pin")
            self.before[key] = digest
        if case.get("plant"):
            if case["plant"] != "download_times":
                raise ValueError("Unsupported task preparation")
            sys.path.insert(0, str(args.source.resolve(strict=True)))
            try:
                from kwengine.plants import plant_download_times
            finally:
                sys.path.pop(0)
            plant_download_times(self.source)
        self.outputs = [
            d["path"] if isinstance(d, dict) else d for d in case["deliverables"]
        ]
        self.prompt = case["prompt"].replace("{workdir}", "/project")
        self.sha = hashlib.sha256(
            json.dumps([self.prompt, self.before], sort_keys=True).encode()
        ).hexdigest()

    def stage(self, project):
        shutil.copytree(self.source, project)

    def observe(self, project, archive):
        after = inventory(project)
        changed = {
            k: after.get(k)
            for k in sorted(set(after) | set(self.before))
            if k not in self.before or self.before[k] != after.get(k)
        }
        artifacts = {}
        remaining = 64 << 20
        for key in self.outputs:
            artifacts[key] = None
            if not after.get(key):
                continue
            raw = read_regular(relative(project, key), remaining)
            if raw is None:
                continue
            target = relative(archive, key)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(raw)
            remaining -= len(raw)
            artifacts[key] = dict(size=len(raw), sha256=after[key])
        return changed, artifacts
