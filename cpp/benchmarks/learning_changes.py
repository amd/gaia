# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Measure whether a reminder fits a real issue after four competing habits.

Input is a local bare pandas repository with 2500 commits at PIN. Each
subject was tagged by hand for the most relevant of four review topics or
for silence. These labels judge relevance, not correctness of the patch.
The model is scripted. Only pre-change functions are presented. Git reads
objects locally without checking out, importing or executing pandas code.
"""

import argparse
import ast
import hashlib
import json
import re
import sqlite3
import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from learning_archive import JS, PYTHON
from learning_checks import PATCHES, check_name, digest, practiced, probe
from learning_endurance import serving
from learning_eval import query, sidecar
from learning_intent import TOOLS, demonstrate
from learning_lifetime import signals
from learning_loaded import archived
from learning_transforms import MODEL

PIN = "e398c4f39b69f77267604d3497d8a5d25175c459"

# Zero-based indices in git log --no-merges at PIN. Freeze the subjects,
# labels and snippets too, in case traversal or diff behavior differs.
CASES = {
    "missing": [
        24,
        45,
        52,
        76,
        79,
        204,
        211,
        235,
        237,
        243,
        355,
        431,
        501,
        666,
        767,
        782,
        797,
        822,
        893,
        895,
        898,
        913,
        1165,
        1167,
        1257,
        1262,
        1264,
        1268,
    ],
    "sort": [
        7,
        51,
        81,
        84,
        123,
        177,
        209,
        264,
        330,
        432,
        591,
        674,
        777,
        1045,
        1069,
        1087,
        1418,
        1603,
        1717,
        1817,
        1854,
        2070,
    ],
    "limits": [251, 283, 296, 651, 881, 885, 901, 1815],
    "scan": [665, 2483],
}
CONTROLS = {
    None: [
        164,
        423,
        570,
        592,
        613,
        650,
        713,
        729,
        773,
        915,
        1589,
        1708,
        1755,
        1803,
        1814,
        1968,
        2267,
    ]
}
SIGNATURES = {
    False: "325868a632c20c45ebc31021082fc2da00ec37b9932e80237c3ea8498d31042a",
    True: "e61f5140a9be0456936869396a4e70c64b2c23b70d1d7de221b70fe390a00529",
}


def fragments(code, diff, path):
    """Prefer the eligible function with the most changed old lines."""
    lines = code.splitlines(keepends=True)
    changed, inserted_after = set(), set()
    for hunk in re.finditer(r"^@@ -(\d+)(?:,(\d+))? \+", diff, re.M):
        start = int(hunk[1])
        count = int(hunk[2] or 1)
        if count:
            changed.update(range(start, start + count))
        else:
            inserted_after.add(start)
    for f in ast.walk(ast.parse(code)):
        if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        # A zero-length hunk names the line *before* the insertion.
        # Code added after a function may belong to its new neighbour.
        score = len(changed.intersection(range(f.lineno, f.end_lineno + 1)))
        score += sum(f.lineno <= line < f.end_lineno for line in inserted_after)
        snippet = "".join(lines[f.lineno - 1 : f.end_lineno])
        size = len(snippet.encode())
        if score and 120 <= size <= 8000:
            yield score, -size, path, f.lineno, snippet


def changed(git, revision):
    patch = subprocess.check_output(
        git
        + [
            "show",
            "--no-ext-diff",
            "--no-textconv",
            "--format=",
            "-U0",
            "--full-index",
            "--no-renames",
            "--diff-filter=M",
            revision,
            "--",
            ":(glob)pandas/**/*.py",
            ":(exclude,glob)pandas/tests/**",
        ],
        encoding="utf8",
    )
    matches = []
    for m in re.split(r"^diff --git ", patch, flags=re.MULTILINE):
        old = re.search(r"^index ([a-f0-9]{40})\.\.", m, re.M)
        path = re.search(r"^--- a/(pandas/.*\.py)$", m, re.M)
        if not (old and path):
            continue
        code = subprocess.check_output(
            git + ["cat-file", "blob", old[1]], encoding="utf8"
        )
        matches.extend(fragments(code, m, path[1]))
    if not matches:
        raise ValueError(f"No eligible function at {revision}")
    return max(matches)[2:]


def changes(repo, controls, holdout):
    git = ["git", "--git-dir=" + str(repo.resolve(strict=True))]
    raw = subprocess.check_output(
        git + ["log", "--format=%H%x09%s", "--max-count=2499", "--no-merges", PIN],
        encoding="utf8",
    )
    history = raw.splitlines()
    if len(history) != 2499:
        raise ValueError("Fetch the pinned history to depth 2500")
    selected = []
    signature = hashlib.sha256()
    corpus = CONTROLS if controls else CASES
    for label, indexes in corpus.items():
        for i in indexes:
            rev, subject = history[i].split("\t", 1)
            path, line, code = changed(git, rev)
            signature.update((rev + str(label) + subject + code).encode())
            if bool(int(rev[0], 16) % 2) == holdout:
                selected.append(
                    dict(
                        i=i,
                        sha=rev,
                        topic=label,
                        title=subject,
                        path=path,
                        line=line,
                        code=code,
                    )
                )
    if signature.hexdigest() != SIGNATURES[controls]:
        raise ValueError("History, subjects or snippets differ from pinned corpus")
    return selected


# Compare named functions only when the parent and child snapshots offer
# one unambiguous match. Neither the test questions nor any answers from
# the held-out revisions are used as demonstrations.
def replacement(item, code):
    name = item["code"].strip().split("def ", 1)[-1].split("(", 1)[0].strip()
    lines = code.splitlines(keepends=True)
    choices = [
        "".join(lines[node.lineno - 1 : node.end_lineno])
        for node in ast.walk(ast.parse(code))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
        and abs(item["line"] - node.lineno) <= 30
    ]
    if (
        len(choices) == 1
        and len(choices[0].encode()) <= 8000
        and choices[0] != item["code"]
    ):
        return choices[0]
    return None


def patches(repo):
    lessons = []
    for controls in (False, True):
        for item in changes(repo, controls, False):
            blob = item["sha"] + ":" + item["path"]
            code = subprocess.check_output(
                ["git", "--git-dir=" + str(repo), "cat-file", "blob", blob],
                encoding="utf8",
            )
            new = replacement(item, code)
            if new is not None:
                lessons.append(dict(item, new=new))
    lessons.sort(key=lambda r: r["sha"])
    if (
        digest("".join(digest(x["code"]) + digest(x["new"]) for x in lessons))
        != "4bc93dff4522451ef1c41405a801e33cd0c1d5d55cc33cad213a0319c0c21b92"
    ):
        raise ValueError("Different pre/post function pairs or ordering")
    return lessons


def apply_example(agent, project, capture, record, home, save):
    old, new = record["code"], record["new"]
    i = record["i"]
    target = f"case{i}.py"
    (project / target).write_text(old, encoding="utf8", newline="")
    question = f"Fix the bug in {target}. {record['title']}"
    actions = [
        ("file_read", dict(path=target)),
        ("file_edit", dict(path=target, old_string=old, new_string=new)),
    ]
    state = demonstrate(
        agent, project, capture, "fix", i, scenario=(question, actions, 0)
    )
    if (project / target).read_text(encoding="utf8") != new:
        raise ValueError("Mismatched practice edit")
    with closing(
        sqlite3.connect((home / "memory.db").as_uri() + "?mode=ro", uri=True)
    ) as db:
        row = db.execute(
            "SELECT state FROM gaiacpp_routines WHERE session=? ORDER BY id DESC LIMIT 1",
            (f"fix-{i}",),
        ).fetchone()
    flags = json.loads(row[0]).get("review_sample") if row else None
    if type(flags) is not int:
        raise ValueError(f"Missing edit evidence for case {i}")
    noticed = [
        k
        for mask, k in [(4, "limits"), (8, "missing"), (16, "sort"), (32, "scan")]
        if flags & mask
    ]
    save(
        "practice",
        case=i,
        topic=record["topic"],
        observed=noticed,
        event=state.get("event"),
        kind=state.get("kind"),
        original=digest(old),
        edited=digest(new),
    )


@contextmanager
def practice_changes(args, binary, root, url, capture, save, folders):
    project = root / "project"
    project.mkdir()
    home = root / "home"
    if args.retained:
        writer = hashlib.sha256(args.source_binary.read_bytes()).hexdigest()
        meta, projects = archived(args.retained, args.replay, writer, home)
        folders.extend(projects)
        save(
            "archived",
            chats=meta["sessions"],
            projects=len(folders),
            transcript=meta["transcript_sha256"],
        )
    with sidecar(binary, url, MODEL, home, None, tools=TOOLS) as agent:
        for record in patches(args.repo):
            apply_example(agent, project, capture, record, home, save)
    with sidecar(binary, url, MODEL, home, None, tools=TOOLS) as agent:
        yield project, agent


def switch_project(agent, capture, folders, i, save):
    # Only a read-only preference question in the original test folders.
    # All chat writes go to a disposable backup of the archive.
    _, folder, runner, manager = folders[(i * 17) % len(folders)]
    question, expected = (PYTHON, runner) if i % 2 else (JS, manager)
    calls = []

    def respond(messages):
        calls.append(signals(messages))
        return dict(role="assistant", content="OK")

    capture.response = respond
    row = query(agent, folder, question, session=f"away-{i}", max_steps=2)
    if row.get("failed") or row.get("unexpected_approvals") or len(calls) != 1:
        raise RuntimeError("Invalid return to archived project")
    save("switch", expected=expected, passed=calls == [[expected]])


def exercise(args):
    binary = args.binary.resolve(strict=True)
    if any([args.retained, args.source_binary, args.replay]) and not (
        args.patches and args.retained and args.replay and args.source_binary
    ):
        raise ValueError(
            "Restoring history needs --patches, --retained, --replay and --source-binary"
        )
    if args.patches and (args.controls or args.holdout):
        raise ValueError(
            "Patch practice automatically tests both sets of held-out issues"
        )
    rows = changes(args.repo, args.controls, args.holdout or args.patches)
    if args.patches:
        rows += changes(args.repo, True, True)
        rows.sort(key=lambda r: r["sha"])
    doc = "Read the reported issue and trace the expression it refers to."
    with (
        tempfile.TemporaryDirectory(prefix="gaia-repeat-") as temp,
        serving(None) as (endpoint, capture),
        args.output.open("x", encoding="utf8") as stream,
    ):
        root = Path(temp)

        def save(tag, **kw):
            print(json.dumps(dict(type=tag, **kw)), file=stream, flush=True)

        save(
            "metadata",
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            model="scripted",
            revision=PIN,
            controls=args.controls,
            patches=args.patches,
            holdout=args.holdout or args.patches,
            signatures=list(SIGNATURES.values()),
        )
        variants = ["patches"] if args.patches else list(PATCHES)
        folders = []
        for recent in variants:
            setup = (
                practice_changes(args, binary, root, endpoint, capture, save, folders)
                if args.patches
                else practiced(binary, root, endpoint, capture, recent)
            )
            with setup as (project, agent):
                (project / "guide.md").write_text(doc, encoding="utf8")
                for i, item in enumerate(rows):
                    if folders:
                        switch_project(agent, capture, folders, i, save)
                    code = item["code"]
                    path = "target.py"
                    (project / path).write_text(code, encoding="utf8", newline="")
                    prompt = item["title"].strip(". ") + ". "
                    first = []
                    start = time.monotonic()
                    guide, source = probe(
                        agent,
                        project,
                        capture,
                        recent,
                        item["i"],
                        (doc, code),
                        path,
                        focus=prompt,
                        on_first=first.append,
                    )
                    elapsed = time.monotonic() - start
                    received = check_name(source)
                    if guide or len(first) != 1:
                        raise RuntimeError("Unexpected guide hint or request count")
                    leaked = bool(signals(first[0]))
                    system_bytes = sum(
                        len(m["content"].encode())
                        for m in first[0]
                        if m["role"] == "system"
                    )
                    save(
                        "probe",
                        task=item["topic"],
                        recent=recent,
                        case=item["i"],
                        sha=item["sha"],
                        target=digest(code),
                        received=received,
                        passed=not leaked and received == item["topic"],
                        size=len(source.encode()),
                        leaked=leaked,
                        seconds=elapsed,
                        system_bytes=system_bytes,
                        first_bytes=len(
                            json.dumps(first[0], ensure_ascii=False).encode()
                        ),
                    )
        save("complete", cases=len(rows) * len(variants))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--repo", type=Path, required=True, help="Bare pandas history")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--controls",
        action="store_true",
        help="Unrelated issues that should receive no reminder",
    )
    parser.add_argument(
        "--holdout", action="store_true", help="Use the separate test revisions"
    )
    parser.add_argument(
        "--patches",
        action="store_true",
        help="Learn from real edits, restart and check unseen issues",
    )
    parser.add_argument(
        "--retained",
        type=Path,
        help="Original test project folders with a retained history",
    )
    parser.add_argument(
        "--replay", type=Path, help="Receipts for the retained scripted history"
    )
    parser.add_argument(
        "--source-binary", type=Path, help="Original executable that wrote the archive"
    )
    exercise(parser.parse_args())
