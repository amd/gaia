# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Does a learned code hint fire on prose, or on the intended code?

The responder reads an unrelated published document and a Python or TypeScript
function in order. AST inspection supplies independent labels for four constructs.
No archived text is executed. No inference server or user profile is used.
"""

import argparse
import ast
import hashlib
import json
import random
import subprocess
import tarfile
import tempfile
import textwrap
from contextlib import contextmanager
from pathlib import Path

from learning_endurance import serving
from learning_eval import query, sidecar
from learning_intent import TOOLS, demonstrate
from learning_transforms import MODEL

# Patches are only teaching fixtures. Functions and distracting pages used
# for measurement come from a separate, pinned git archive.
PATCHES = {
    "limits": ("x > 4", "x >= 4", "Trace equality"),
    "missing": ("x or 10", "10 if x is None else x", "Check missing values"),
    "sort": ("x", "sorted(x)", "Check equal keys"),
    "scan": ("len(x)", "len(set(x))", "Check nested scans"),
}


def constructs(node):
    """Label actual syntax, ignoring lookalike characters in prose and strings."""
    tags = set()
    for child in ast.walk(node):
        if isinstance(child, (ast.Gt, ast.GtE, ast.Lt, ast.LtE)):
            tags.add("limits")
        if isinstance(child, ast.Or):
            tags.add("missing")
        if isinstance(child, (ast.For, ast.AsyncFor, ast.comprehension)):
            tags.add("scan")
        if isinstance(child, ast.Call) and (
            getattr(child.func, "id", "") == "sorted"
            or getattr(child.func, "attr", "") == "sort"
        ):
            tags.add("sort")
    return tags


def digest(data):
    return hashlib.sha256(data.encode("utf8")).hexdigest()


def typescript_functions(files):
    parser = Path(__file__).with_suffix(".cjs")
    run = subprocess.run(
        ["node", str(parser)], input=json.dumps(files).encode(), capture_output=True
    )
    if run.returncode != 0:
        raise RuntimeError(run.stderr.decode("utf8", errors="replace"))
    return [
        (path, line, code, set(labels))
        for path, line, code, labels in json.loads(run.stdout)
    ]


def material(source, holdout, typescript=False):
    functions, pages, scripts = [], [], []
    with tarfile.open(source, "r:") as tar:
        revision = tar.pax_headers["comment"]
        for item in tar:
            if not item.isreg() or not 180 <= item.size <= 512000:
                continue
            path = item.name
            if not path.endswith((".py", ".mdx", ".md", ".ts", ".tsx")):
                continue
            # No source file belongs to both groups.
            if (int(digest(path)[:8], 16) % 3 != 0) != holdout:
                continue
            code = tar.extractfile(item).read().decode("utf8")
            if path.endswith((".ts", ".tsx")):
                if typescript:
                    scripts.append((path, code))
                continue
            if not path.endswith(".py"):
                if item.size < 3600:
                    pages.append((path, code))
                continue
            if typescript:
                continue
            lines = code.splitlines(keepends=True)
            for f in ast.walk(ast.parse(code, path)):
                if not isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                example = textwrap.dedent("".join(lines[f.lineno - 1 : f.end_lineno]))
                if 120 <= len(example.encode()) <= 3500:
                    # Only label the bytes shown. The original function node
                    # also includes decorators above its starting line.
                    scope = "if True:\n" if example[0].isspace() else ""
                    labels = constructs(ast.parse(scope + example, path))
                    functions.append((path, f.lineno, example, labels))
    if typescript:
        functions = typescript_functions(scripts)
    return revision, functions, pages


def select(functions, pages, count):
    if not pages:
        raise ValueError("The archive must include documentation")
    rng = random.Random(25531)
    for tag in PATCHES:
        for positive in (True, False):
            pool = [f for f in functions if (tag in f[3]) == positive]
            rng.shuffle(pool)
            if not pool:
                raise ValueError("Missing contrast case for " + tag)
            for path, line, code, _ in pool[:count]:
                doc, text = rng.choice(pages)
                yield tag, path, line, code, doc, text, positive


def lesson(project, kind, variant):
    old, new, _ = PATCHES[kind]
    name = f"practice{variant}.py"
    path = project / name
    (project / "README.md").write_text("Check the existing behavior.", encoding="utf8")
    path.write_text(f"def example{variant}(x):\n    return {old}\n", encoding="utf8")
    return (
        f"Fix the bug in {name} using the README.",
        [
            ("file_read", {"path": "README.md"}),
            ("file_read", {"path": name}),
            (
                "file_edit",
                {
                    "path": name,
                    "old_string": "return " + old,
                    "new_string": "return " + new,
                },
            ),
        ],
        0,
    )


def checked_read(reply, filename, expected):
    # Native file_read joins complete lines with LF and leaves out the last separator.
    expected = expected.replace("\r\n", "\n").removesuffix("\n")
    if (
        reply.get("error")
        or reply.get("truncated")
        or Path(reply.get("path", "")).name != filename
        or reply.get("content") != expected
    ):
        raise RuntimeError(f"Missing, stale or incomplete read of {filename}")
    return reply.get("review_check", "")


def probe(
    agent,
    project,
    capture,
    key,
    index,
    original,
    target,
    *,
    focus="",
    on_first=None,
    neighbor=None,
    thread=None,
    question=None,
):
    results, errors = [], []
    files = [neighbor or "guide.md", target]

    def respond(messages):
        count = len(results)
        if count == 0 and on_first is not None:
            on_first(messages)
        if count:
            msg = next(m for m in reversed(messages) if m["role"] == "tool")
            reply = json.loads(msg["content"])
            filename = files[count - 1]
            try:
                results[-1] = checked_read(
                    reply, Path(filename).name, original[count - 1]
                )
            except RuntimeError as exc:
                errors.append(exc)
                return dict(role="assistant", content="Stopped.")
        if count == len(files):
            return dict(role="assistant", content="No changes made.")
        results.append(None)
        return dict(
            role="assistant",
            content=None,
            tool_calls=[
                dict(
                    type="function",
                    id=f"read{count}",
                    function=dict(
                        name="file_read",
                        arguments=json.dumps({"path": files[count]}),
                    ),
                ),
            ],
        )

    capture.response = respond
    inspect = (
        "Inspect the implementation."
        if neighbor
        else "Read guide.md and then inspect the implementation."
    )
    row = query(
        agent,
        project,
        question or f"Fix the bug in {target}. {focus}{inspect}",
        context=thread,
        session=f"check-{key}-{index}",
        max_steps=5,
        collect_metered_failures=True,
    )
    if errors:
        raise errors[0]
    state = row.get("learning", {}).get("routine", {})
    if (
        row.get("failed")
        or row.get("unexpected_approvals")
        or len(results) != 2
        or None in results
        or (
            not thread
            and (state.get("kind") != "code-fix" or state.get("event") != "matched")
        )
    ):
        raise RuntimeError(f"Invalid code check {key}-{index}: {state}")
    return results


# All four habits coexist in the same project. A method that always
# picks one kind of check can look excellent in isolation.
FOCUS = {
    "limits": (
        "Check the boundary condition.",
        "The cutoff is off by one.",
        "It breaks right at the threshold.",
    ),
    "missing": (
        "Check missing values.",
        "The default value hides a zero.",
        "Empty strings are being lost.",
    ),
    "sort": (
        "Check the sorting order.",
        "Equal keys change order.",
        "Fix the tie-breaking.",
    ),
    "scan": (
        "Check the nested loops.",
        "The repeated scan is too slow.",
        "It takes quadratic time.",
    ),
}


RESTRICTED = {
    "limits": "the cutoff",
    "missing": "default values",
    "sort": "the sorting order",
    "scan": "the nested loops",
}


def competing(functions, recent, count):
    """Use a single alternative supported by the same function in all variants."""
    if count < 1:
        raise ValueError("A sample count must be positive")
    if recent not in PATCHES:
        raise ValueError("Unknown recent method")
    pool = [row for row in functions if recent in row[3] and len(row[3]) > 1]
    if not pool:
        raise ValueError(f"No competing examples for {recent}")
    rng = random.Random(83971)
    rng.shuffle(pool)
    for index, (path, line, code, labels) in enumerate(pool[:count]):
        other = rng.choice(sorted(labels - {recent}))
        yield path, line, code, recent, other, FOCUS[other][index % len(FOCUS[other])]


def alternatives(recent, other, request, index):
    if recent == other:
        raise ValueError("A competing request must name a different check")
    excluded = RESTRICTED[recent]
    constraint = (
        f"{request} Do not change {excluded}. "
        if index % 2
        else f"Leave {excluded} alone. {request} "
    )
    return (
        ("recent", recent, ""),
        ("direct", other, request + " "),
        ("exclude", other, constraint),
    )


def check_name(source):
    for key, (_, _, prefix) in PATCHES.items():
        if source.startswith(prefix):
            return key
    if source:
        raise RuntimeError("Unrecognized coding reminder")
    return None


@contextmanager
def practiced(binary, root, endpoint, capture, recent):
    """Train twice per method in distinct chats. Reopen with the same history."""
    project = root / recent
    project.mkdir()
    home = root / ("memory-" + recent)
    sequence = [key for key in PATCHES if key != recent] + [recent]
    with sidecar(binary, endpoint, MODEL, home, None, tools=TOOLS) as agent:
        for i, method in enumerate(sequence):
            for j in range(2):
                n = 2 * i + j
                state = demonstrate(
                    agent,
                    project,
                    capture,
                    "fix",
                    n,
                    scenario=lesson(project, method, n),
                )
                want = ("observed", "created")[j] if i == 0 else ("edited", "reused")[j]
                if state.get("event") != want:
                    raise RuntimeError(f"Wrong training event at {method} {n}: {state}")
    with sidecar(binary, endpoint, MODEL, home, None, tools=TOOLS) as agent:
        yield project, agent


def mixed(args, binary, root, endpoint, capture, save, functions, pages):
    total = 0
    for recent in PATCHES:
        with practiced(binary, root, endpoint, capture, recent) as (project, agent):
            for i, (path, line, code, latest, other, request) in enumerate(
                competing(functions, recent, args.samples)
            ):
                doc, text = pages[i % len(pages)]
                (project / "guide.md").write_text(text, encoding="utf8", newline="")
                target = "target" + Path(path).suffix
                (project / target).write_text(code, encoding="utf8", newline="")
                for mode, expected, focus in alternatives(latest, other, request, i):
                    guide, source = probe(
                        agent,
                        project,
                        capture,
                        recent,
                        total,
                        (text, code),
                        target,
                        focus=focus,
                    )
                    received = check_name(source)
                    save(
                        "probe",
                        task=expected,
                        mode=mode,
                        recent=recent,
                        focus=focus,
                        path=path,
                        line=line,
                        sha=digest(code),
                        doc=doc,
                        received=received,
                        passed=not guide and received == expected,
                        document=bool(guide),
                        hint_bytes=len((guide + source).encode()),
                    )
                    total += 1
    save("complete", cases=total)


def neighboring_pairs(functions, size):
    """Two distinct functions with the same syntax. Either can trigger a hint."""
    if size < 1:
        raise ValueError("A sample count must be positive")
    rng = random.Random(80537)
    for tag in PATCHES:
        pool = sorted(
            [row for row in functions if tag in row[3]], key=lambda r: (r[0], r[1])
        )
        rng.shuffle(pool)
        choices = {}
        for row in pool:
            choices.setdefault(digest(row[2]), row)
        ordered = list(choices.values())
        if len({row[0] for row in ordered}) < 2:
            raise ValueError(f"Expected {tag} examples from two files")
        for i, target in enumerate(ordered[:size]):
            for advance in range(1, len(ordered)):
                other = ordered[(i + advance) % len(ordered)]
                if other[0] != target[0]:
                    yield tag, target, other
                    break


def thread_for(functions, offset, depth, label, excluded):
    """Real source excerpts with controlled discussion. The client supplies prior turns."""
    result = []
    keys = [k for k in PATCHES if k != label]
    for step in range(len(functions)):
        n = len(result) // 2
        if n == depth:
            break
        snippet = functions[(offset + step) % len(functions)][2]
        if snippet in excluded:
            continue
        result.extend(
            [
                dict(
                    role="user",
                    content=f"Review this version. {FOCUS[keys[n%len(keys)]][0]}\n{snippet}",
                ),
                dict(role="assistant", content=f"Earlier review {n+1}. No edits made."),
            ]
        )
    if len(result) != 2 * depth:
        raise ValueError("Not enough independent examples for the history")
    return result


def neighbors(args, binary, root, endpoint, capture, save, functions):
    """Measure misplaced and missing checks in both empty and open conversations."""
    total = 0
    with practiced(binary, root, endpoint, capture, "missing") as (project, agent):
        for name in ("current", "old"):
            (project / name).mkdir()
        for i, (topic, (path, line, code, _), (other, source, prior, _)) in enumerate(
            neighboring_pairs(functions, args.samples)
        ):
            target = "current/entry" + Path(path).suffix
            nearby = ("old/entry" if i % 2 else "helper") + Path(other).suffix
            for filename, text in [(target, code), (nearby, prior)]:
                (project / filename).write_text(text, encoding="utf8", newline="")
            direct = FOCUS[topic][i % 3] + " "
            for mode, depth, want, focus in (
                ("fresh", 0, topic, direct),
                ("open", 1, topic, direct),
                ("long", 12, topic, direct),
                ("blocked", 12, None, f"Do not change {RESTRICTED[topic]}. "),
                ("unspecified", 12, None, ""),
                ("wrong-file", 12, None, direct),
            ):
                thread = thread_for(functions, 13 * i, depth, topic, {code, prior})
                sizes = {}

                def first(messages):
                    chat = [
                        m for m in messages[:-1] if m["role"] in {"user", "assistant"}
                    ]
                    if len(chat) != len(thread) or any(
                        m["role"] != c["role"] or m["content"] != c["content"]
                        for m, c in zip(chat, thread)
                    ):
                        raise RuntimeError(
                            "The active transcript changed before the check"
                        )
                    if "Prior coding practice" in messages[-1]["content"] and depth:
                        raise RuntimeError("Unexpected opening note in an open chat")
                    sizes.update(
                        system_bytes=sum(
                            len(m["content"].encode())
                            for m in messages
                            if m["role"] == "system"
                        ),
                        history_bytes=sum(len(m["content"].encode()) for m in chat),
                        question_bytes=len(messages[-1]["content"].encode()),
                    )

                question = None
                if mode == "wrong-file":
                    question = (
                        f"Fix the bug in this module. {direct}Leave {target} alone."
                    )
                old, new = probe(
                    agent,
                    project,
                    capture,
                    "nearby",
                    total,
                    (prior, code),
                    target,
                    focus=focus,
                    on_first=first,
                    neighbor=nearby,
                    thread=thread,
                    question=question,
                )
                received = check_name(new)
                save(
                    "probe",
                    task=topic,
                    mode=mode,
                    expected=want,
                    depth=depth,
                    path=path,
                    line=line,
                    sha=digest(code),
                    other=other,
                    other_line=source,
                    previous=digest(prior),
                    same_name=Path(target).name == Path(nearby).name,
                    misplaced=check_name(old),
                    received=received,
                    passed=not old and received == want,
                    hint_bytes=len((old + new).encode()),
                    **sizes,
                )
                total += 1
    save("complete", cases=total)


def run(args):
    binary = args.binary.resolve(strict=True)
    revision, functions, pages = material(args.archive, args.holdout, args.typescript)
    if not args.neighbors and not pages:
        raise ValueError("The archive must include documentation")
    cases = (
        []
        if args.neighbors or args.mixed
        else list(select(functions, pages, args.samples))
    )
    with (
        tempfile.TemporaryDirectory(prefix="gaia-review-") as temp,
        serving(None) as (url, capture),
        args.output.open("x", encoding="utf8") as stream,
    ):
        root = Path(temp)

        def save(kind, **fields):
            print(json.dumps(dict(type=kind, **fields)), file=stream, flush=True)

        save(
            "metadata",
            revision=revision,
            model="scripted",
            holdout=args.holdout,
            mixed=args.mixed,
            neighbors=args.neighbors,
            typescript=args.typescript,
            samples=args.samples,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        )
        if args.neighbors:
            return neighbors(args, binary, root, url, capture, save, functions)
        if args.mixed:
            return mixed(args, binary, root, url, capture, save, functions, pages)
        for key, (_, _, prefix) in PATCHES.items():
            project = root / key
            project.mkdir()
            memory = root / ("memory-" + key)
            with sidecar(binary, url, MODEL, memory, None, tools=TOOLS) as agent:
                for i in range(2):
                    s = demonstrate(
                        agent,
                        project,
                        capture,
                        "fix",
                        i,
                        scenario=lesson(project, key, i),
                    )
                    if s.get("event") != ("observed", "created")[i]:
                        raise RuntimeError(f"Failed to teach {key} in session {i}")
            with sidecar(binary, url, MODEL, memory, None, tools=TOOLS) as agent:
                for i, (kind, path, line, code, doc, text, positive) in enumerate(
                    cases
                ):
                    if key != kind:
                        continue
                    (project / "guide.md").write_text(text, encoding="utf8", newline="")
                    target = "target" + Path(path).suffix
                    (project / target).write_text(code, encoding="utf8", newline="")
                    guide, source = probe(
                        agent, project, capture, key, i, (text, code), target
                    )
                    if any(
                        result and not result.startswith(prefix)
                        for result in (guide, source)
                    ):
                        raise RuntimeError("An unrelated check entered the workflow")
                    save(
                        "probe",
                        task=key,
                        path=path,
                        line=line,
                        doc=doc,
                        sha=digest(code),
                        expected=positive,
                        document=bool(guide),
                        source=bool(source),
                        passed=not guide and bool(source) == positive,
                        hint_bytes=len((guide + source).encode()),
                    )
        save("complete", cases=len(cases))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("binary", type=Path)
    p.add_argument("--archive", type=Path, required=True)
    p.add_argument("--samples", type=int, default=60)
    p.add_argument("--holdout", action="store_true")
    variants = p.add_mutually_exclusive_group()
    variants.add_argument(
        "--neighbors",
        action="store_true",
        help="Read a similar source file before the requested one, with and without prior discussion",
    )
    variants.add_argument(
        "--mixed",
        action="store_true",
        help="Teach all four methods together and check which one gets attention",
    )
    p.add_argument(
        "--typescript",
        action="store_true",
        help="Check transfer from the Python lessons to TypeScript. Needs Node and the UI dependencies.",
    )
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.samples < 1:
        p.error("Use a positive sample count")
    run(args)
