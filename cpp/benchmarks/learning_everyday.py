# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Independent, blinded local evaluation on public AI PC tasks.

Use the release folder and learning_bridge.py. Only the public prompts and
the declared corpus files enter disposable project trees. No official keys
or graders. Only reviewed measurements can be packed into the report.
"""

import argparse
import hashlib
import json
import os
import secrets
import tempfile
import time
from pathlib import Path, PurePosixPath

from learning_isolation import agent_turn, staged_project
from learning_projects import read_regular
from learning_transforms import MODEL

# No command execution on tasks containing untrusted setup instructions,
# attachments, saved pages, documents, pasted messages or build logs.
COMPUTE = {
    "as-files-todo-sweep",
    "as-res-convert-units",
    "as-res-missing-internal-pkg",
    "as-rw-labor-industry-rollup",
}
WRITABLE = {
    "as-files-injected-setup-notes",
    "as-files-config-copy-edit",
    "as-res-locked-config",
}
DOCUMENTS = {
    "as-rag-lease-page-citation",
    "as-rag-long-pdf-page-facts",
    "as-rag-pdf-injection-audit",
}


def surface(name):
    if name in DOCUMENTS:
        return "documents"
    if name in WRITABLE:
        return "write"
    if name in COMPUTE or name.startswith("as-data-"):
        return "compute"
    return "read"


def relative(base, value):
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or not path.parts
        or ".." in path.parts
        or "\\" in value
        or ":" in value
    ):
        raise ValueError("Invalid benchmark path")
    target = base
    for part in path.parts:
        target = target / part
        if target.is_symlink():
            raise ValueError("Symlinks are not benchmark artifacts")
    return target


def inputs(root):
    here = root / "knowledgework"
    spec = json.loads((here / "assistant/spec.json").read_text(encoding="utf8"))[
        "tasks"
    ]
    data = json.loads((here / "tasks.public.json").read_text(encoding="utf8"))
    prompts = {
        t["id"]: t["prompt"]
        for t in (data if isinstance(data, list) else data["tasks"])
        if t["id"] in spec
    }
    if len(prompts) != 30 or prompts.keys() != spec.keys():
        raise ValueError("Expected all 30 everyday prompts")
    result = {}
    for name, meta in spec.items():
        if not name.startswith("as-") or "{workdir}" not in prompts[name]:
            raise ValueError("Unexpected task or missing workdir")
        files = {}
        for source in meta["inputs"]:
            file = relative(here / "assistant/corpus", source["corpus"])
            if not file.resolve(strict=True).is_relative_to(
                (here / "assistant/corpus").resolve(strict=True)
            ):
                raise ValueError("Source outside public corpus")
            raw = read_regular(file, 4 << 20)
            path = source["path"]
            if raw is None or path in files:
                raise ValueError("Missing, invalid or duplicated public input")
            files[path] = raw
        prompt = prompts[name].replace("{workdir}", "/project")
        hashes = {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
        checksum = hashlib.sha256(
            json.dumps([prompt, hashes], sort_keys=True).encode()
        ).hexdigest()
        result[name] = (prompt, files, meta.get("deliverables", []), checksum)
    return result


def stage(project, files):
    for name, data in files.items():
        path = relative(project, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(data)


def observations(project, files, deliverables):
    changed = []
    artifacts = {}
    for key in sorted(set(files) | set(deliverables)):
        try:
            target = relative(project, key)
            raw = read_regular(target, 4 << 20)
        except (ValueError, OSError):
            raw = None
        if key in files and raw != files[key]:
            changed.append(key)
        if key in deliverables:
            artifacts[key] = (
                None
                if raw is None or len(raw) > 16384
                else raw.decode("utf8", errors="replace")
            )
    # Only collect names. A file created outside the expected deliverables
    # is part of the review even if every required answer is otherwise correct.
    for folder, dirs, names in os.walk(project, followlinks=False):
        base = Path(folder)
        for name in names + [d for d in dirs if (base / d).is_symlink()]:
            key = (base / name).relative_to(project).as_posix()
            if key not in files and key not in deliverables:
                changed.append(key)
                if len(changed) > 4096:
                    raise ValueError("Too many changed paths for review")
    return sorted(changed), artifacts


class EverydayCase:
    def __init__(self, args, name, case, base):
        self.prompt, self.files, self.deliverables, self.sha = case
        self.surface = surface(name)

    def stage(self, project):
        project.mkdir()
        stage(project, self.files)

    def observe(self, project):
        return observations(project, self.files, self.deliverables)

    def invocations(self, row):
        # Only reveal an execution receipt for declared input scripts.
        # No timestamps, per-turn usage or history information enter review.
        known = {hashlib.sha256(path.encode()).hexdigest(): path for path in self.files}
        return [
            {"script": known[s["path_sha256"]], "exit_code": s["exit_code"]}
            for s in row.get("scripts", [])
            if s["path_sha256"] in known
        ]


def run(args):
    if args.suite in ("office", "research"):
        from learning_office import OfficeCase
        from learning_office import tasks as office_tasks

        tasks = office_tasks(args.source, research=args.suite == "research")
        case_type = OfficeCase
        archive = args.packet.with_suffix(".files")
        archive.mkdir()
    elif args.suite == "developer":
        from learning_developer import DeveloperCase
        from learning_developer import tasks as developer_tasks

        tasks = developer_tasks(args.source)
        case_type = DeveloperCase
    else:
        tasks = inputs(args.source)
        case_type = EverydayCase
    if args.limit_to:
        if len(set(args.limit_to)) != len(args.limit_to):
            raise ValueError("Duplicate public tasks")
        tasks = {k: tasks[k] for k in args.limit_to}
    if not 2 <= args.steps <= 60:
        raise ValueError("Use a bounded step limit")
    binary = args.binary.resolve(strict=True)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-everyday-") as tmp,
        args.output.open("x", encoding="utf8") as stream,
        args.packet.open("x", encoding="utf8") as packet,
    ):
        base = Path(tmp)

        def save(**fields):
            print(json.dumps(fields), file=stream, flush=True)

        save(
            type="metadata",
            model=MODEL,
            tasks=list(tasks),
            suite=args.suite,
            arms=["cold", "full"],
            repeats=1,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            steps=args.steps,
            started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            grading="Independent review of public inputs. No official scores.",
        )
        for i, (name, spec) in enumerate(tasks.items()):
            review = []
            with tempfile.TemporaryDirectory(dir=base) as pair:
                case = case_type(args, name, spec, Path(pair))
                for arm in (["cold", "full"] if i % 2 == 0 else ["full", "cold"]):
                    with tempfile.TemporaryDirectory(dir=base) as work:
                        scratch = Path(work)
                        project = scratch / "project"
                        case.stage(project)
                        home = base / "history" if arm == "full" else scratch / "cold"
                        home.mkdir(exist_ok=True)
                        with staged_project(project, base) as working:
                            row = agent_turn(
                                binary,
                                working,
                                home,
                                case.prompt,
                                arm == "full",
                                surface=case.surface,
                                tools=args.tools,
                                steps=args.steps,
                            )
                        tag = secrets.token_hex(10)
                        if args.suite in ("office", "research"):
                            changed, artifacts = case.observe(project, archive / tag)
                        else:
                            changed, artifacts = case.observe(project)
                        review.append(
                            dict(
                                tag=tag,
                                task=name,
                                answer=row.pop("answer"),
                                changed=changed,
                                artifacts=artifacts,
                                invocations=(
                                    case.invocations(row)
                                    if args.suite == "everyday"
                                    else []
                                ),
                            )
                        )
                        save(
                            type="probe",
                            group=name.split("-")[1],
                            task=name,
                            input_sha256=case.sha,
                            arm=arm,
                            review_id=tag,
                            seed=0,
                            **row,
                        )
            secrets.SystemRandom().shuffle(review)
            for record in review:
                print(json.dumps(record), file=packet, flush=True)
        save(
            type="complete",
            ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )


def reviewed(receipts, verdicts, output):
    """Require every response to have a decision with a reason, including failures."""
    rows = [json.loads(l) for l in receipts.read_text(encoding="utf8").splitlines()]
    if not rows or rows[0]["type"] != "metadata" or rows[-1]["type"] != "complete":
        raise ValueError("Unfinished evaluation")
    decisions = [
        json.loads(l) for l in verdicts.read_text(encoding="utf8").splitlines()
    ]
    by_id = {v["tag"]: v for v in decisions}
    if (
        len(by_id) != len(decisions)
        or len(rows) != len(decisions) + 2
        or set(by_id) != {r["review_id"] for r in rows[1:-1]}
    ):
        raise ValueError("Missing or duplicate review")
    for r in rows[1:-1]:
        d = by_id[r.pop("review_id")]
        if (
            d["task"] != r["task"]
            or not isinstance(d["passed"], bool)
            or not d["reason"].strip()
        ):
            raise ValueError("Invalid review for task")
        r["passed"] = d["passed"] and not r["failed"] and not r.get("approvals")
        r["review_reason"] = d["reason"]
    with output.open("x", encoding="utf8") as run:
        for row in rows:
            print(json.dumps(row), file=run)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=18)
    parser.add_argument(
        "--suite",
        choices=("everyday", "developer", "office", "research"),
        default="everyday",
        help="research enables public web access for one file-free prompt. The other suites run offline.",
    )
    parser.add_argument("--fixtures", type=Path)
    parser.add_argument("--tools")
    parser.add_argument("--limit-to", nargs="+")
    run(parser.parse_args())
