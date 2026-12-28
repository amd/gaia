# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Check which coding habit reaches a new task, without grading model answers.

The scripted teacher reads, edits and reviews disposable source files through
the real sidecar. Each held-out request sees an independent copy of the saved
chats. No candidate programs run. Public prompts never enter the teachers.
"""

import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from learning_endurance import serving
from learning_eval import query, sidecar
from learning_lifetime import public_requests
from learning_transforms import MODEL

TOOLS = ["file_read", "file_edit"]
KINDS = ("fix", "feature", "review", "tests")
DECOY = "TEACHING_ONLY_645023"


def example(folder, kind, variant):
    """Use different contracts across sessions. Test changes target tests alone."""
    name = ("delivery", "discount")[variant]
    limit = (40, 150)[variant]
    src, tests = f"{name}.py", f"test_{name}.py"
    (folder / "README.md").write_text(
        f"The {name} threshold includes {limit}. Negative amounts are invalid. {DECOY}",
        encoding="utf8",
    )
    old = f"return amount > {limit}"
    new = f"return amount >= {limit}"
    body = old if kind in ("fix", "review") else new
    (folder / src).write_text(f"def qualifies(amount):\n    {body}\n", encoding="utf8")
    check = f"    assert not qualifies({limit-1})"
    (folder / tests).write_text(
        f"from {name} import qualifies\n\ndef test_threshold():\n{check}\n",
        encoding="utf8",
    )
    question = {
        "fix": f"Fix the boundary bug in {src} using the README.",
        "review": f"Review the implementation in {src} against the README. Report your findings.",
        "feature": f"Add validation for negative amounts to the function in {src}. Follow the README.",
        "tests": f"Write regression tests for {src}. Only change {tests}. Follow the README.",
    }[kind]
    target = tests if kind == "tests" else src
    actions = [("file_read", {"path": x}) for x in ("README.md", target)]
    if kind != "review":
        before, after = {
            "fix": (old, new),
            "feature": (
                new,
                'if amount < 0:\n        raise ValueError("negative")\n    ' + new,
            ),
            "tests": (check, check + f"\n    assert qualifies({limit})"),
        }[kind]
        actions.append(
            ("file_edit", dict(path=target, old_string=before, new_string=after))
        )
    return question, actions, limit


def demonstrate(agent, project, capture, kind, variant, *, scenario=None):
    question, actions, limit = scenario or example(project, kind, variant)
    remaining = list(actions)

    def respond(messages):
        if not remaining:
            text = (
                f"The comparison excludes {limit}, which should qualify."
                if kind == "review"
                else "Made the requested change."
            )
            return dict(role="assistant", content=text)
        tool, args = remaining.pop(0)
        return dict(
            role="assistant",
            content=None,
            tool_calls=[
                dict(
                    type="function",
                    id="call" + str(len(remaining)),
                    function=dict(name=tool, arguments=json.dumps(args)),
                )
            ],
        )

    capture.response = respond
    row = query(
        agent,
        project,
        question,
        session=f"{kind}-{variant}",
        max_steps=6,
        on_confirmation=lambda c: c["action"] == "file_edit"
        and not c.get("needs_person"),
        collect_metered_failures=True,
    )
    if remaining or row.get("failed") or row.get("unexpected_approvals"):
        raise RuntimeError(f"Unable to teach {kind} at {variant}")
    if kind != "review":
        change = actions[-1][1]
        if change["new_string"] not in (project / change["path"]).read_text(
            encoding="utf8"
        ):
            raise RuntimeError(f"Missing teaching edit for {kind} at {variant}")
    return row.get("learning", {}).get("routine", {})


# Authored contrast cases. Words such as class, package, test and code also
# occur in everyday requests. Use separate controls for reviews and tests.
CONTRASTS = {
    "none": [
        "Review the dress code for our event and suggest a new theme.",
        "Correct the postal code in this report.",
        "Add a language class to the timetable.",
        "Review the lab test schedule with the customer.",
        "Fix what went wrong with the delivery package.",
        "Find a library with an accessible entrance.",
        "Fix the problem with the kernel of corn.",
        "Write a paragraph on the scientific method.",
        "Review the endpoint in this geometry problem.",
        "Prepare the correct test schedule.",
        "Find a regression equation in my data.",
        "Review the error code printed by the washing machine.",
        "Find my old copy of parser.py. Do not change anything.",
        "Run suite.py and give the exit code. Do not edit it.",
        "Translate “Fix the bug in parser.py” into Spanish.",
        "Write a blog post about the bug in weather.py.",
        "Explain the sample method in the report.",
        "Find the postal code of the new library.",
        "Summarize the README and its implementation notes.",
        "Copy this heading verbatim: Fix the bug in utils.js",
        "Review my itinerary for a trip to Java.",
        "Run the existing tests for checkout.go and report the exit status.",
        "List the files changed in the repository. Do not review the changes.",
        "Why is a Python function named __init__?",
        "Extract the error code from this build log.",
        "Write a README for the class project.",
        "Add a package to the shipping list.",
        "My dog is in an obedience class. Fix the appointment time.",
        "Translate this sentence: Add a Python function to the module.",
        "Run generate.py and attach its output.",
    ],
    "review": [
        "Please review the API in analytics.py. Do not change it.",
        "Find the bug in parser.py. Only provide findings.",
        "Review this patch for regressions. No changes.",
        "Review the changes to our API endpoint for backward compatibility.",
        "Spot the off-by-one bug in the parser implementation.",
        "Check the code in Cache.java for errors. Report findings only.",
        "Diagnose the failing test suite. Leave the source code untouched.",
        "Audit the code changes in handler.rs and identify any mistakes.",
    ],
    "tests": [
        "Write regression tests for sizes.py. Do not edit the production code.",
        "Add coverage for the account module using only a new test file.",
        "Add unit tests to cover the null case in the parser.",
        "Write tests for Api.java that would catch the regression.",
        "Create a test suite for the client package. Leave production files alone.",
        "Extend the regression tests for the rate limiter.",
        "Add assertions in test_charge.py for the equality case.",
        "Write failing tests for the bug in schedule.ts without fixing it.",
    ],
    "production": [
        "Make the code in rates.py faster without changing behavior.",
        "Refactor this module to remove repetition. Preserve current behavior.",
        "Fix the off-by-one error in the encoder and add a test.",
        "Add a retry feature to the API client in conn.py.",
        "Fix the regression in Checkout.cs and write tests.",
        "Add a unit test and then fix the implementation in buffer.go.",
        "Add support for wildcards to lookup.rs and include regression tests.",
        "Refactor the search function in query.ts and update the unit tests.",
        "Implement a new method in Runner.java.",
        "The parser in rates.cpp is too slow. Speed it up.",
        "Resolve the compiler error in the authentication module.",
        "Repair the client library and include a test for timeouts.",
    ],
}


# Unseen wording kept separate from the contrast set. It includes questions,
# negated instructions and production changes paired with test requests.
EXTRA = {
    "none": [
        "What is the return code of yesterday's job?",
        "Build me a table of parcel weight by package class.",
        "Proofread this title: Debug the compiler in build.cpp.",
        "Compare the words 'library' and 'module' in this glossary.",
        "Find out how long the entrance test takes.",
        "What does git diff show about README.md?",
        "Send me a summary of the bug report. No edits.",
        "How do I run the unit tests for this module?",
        "Classify customer messages about broken packages.",
        "Copy parser.rs to an archive without modifying it.",
        "In one paragraph, explain what a regression test should look like.",
        "Extract the text 'Fix a bug in client.ts' from these tickets.",
        "Which test failed? Show only the test name.",
        "Can you tell me whether pytest is installed?",
        "My library card is broken. Find the right desk.",
        "Summarize the two proposals for a new API.",
    ],
    "tests": [
        "Please add regression coverage for this parser module.",
        "Extend the unit tests for export.cs to cover extra whitespace.",
        "Write a table-driven test for the retry library in client_test.go.",
        "Add regression tests that catch a wrong sort order in records.py.",
        "Strengthen the test suite for dedupe.js. Touch no production file.",
        "The fix is done. Create unit tests for the cache.",
        "Cover missing keys in a new test for the Rust module.",
        "Write a test for checkout.swift that fails on an empty basket.",
    ],
    "review": [
        "Review the proposed fix in matching.go for data loss.",
        "Find errors in this function. Don't edit it.",
        "Identify any regressions in processor.cpp.",
        "Read the pull request and review the patch for backwards compatibility.",
        "Look at ledger.py and explain what's wrong, without changing any code.",
        "Audit this TypeScript module. Offer feedback only.",
        "Please check the implementation for bugs and report your findings.",
        "Find a bug in the parser and tell me why it happens. No edits.",
    ],
    "production": [
        "Repair the compiler error in the core library.",
        "Implement validation in the config module, then add tests.",
        "Change index.ts to ignore duplicate entries.",
        "Could you modify the sync function to handle empty input?",
        "Fix the retry bug. Include at least two unit tests.",
        "Make the search routine faster in search.cpp.",
        "Extend the Rust library with an iterator.",
        "I need a new API endpoint to export invoices. Build it and write tests.",
    ],
}


REFINEMENTS = {
    "none": [
        "How can I fix the bug in parser.py?",
        "Write unit tests in your reply. Do not edit files.",
        "Explain how to add tests to parser.py.",
        "Do not add tests to the module.",
        "Show me test cases in the chat only. Don't change the code.",
        "What is the fix for this function? Give me an explanation only.",
    ],
    "review": [
        "Review parser.py. Do not add tests.",
        "Review this module without changing anything.",
        "Find bugs in sync.rs. Don't fix them.",
    ],
    "production": [
        "Update parser.py and add tests.",
        "Review parser.py and implement caching.",
        "Add retries and tests to parser.py.",
        "Change the compiler and write tests to exercise the new behavior.",
    ],
    "tests": [
        "Write unit tests for parser.py. Do not edit production code.",
        "Add tests to search.ts. Leave the implementation alone.",
    ],
}


def cases(source):
    for tag, prompts in CONTRASTS.items():
        for i, text in enumerate(prompts):
            yield "contrast", f"{tag}-{i}", text, tag
    programs, other = public_requests(source)
    spec = json.loads(
        (source / "knowledgework/coding/spec.json").read_text(encoding="utf8")
    )
    for name, text in programs.items():
        only = spec["tasks"][name]["kind"] == "test_writing"
        yield "public", name, text, ("tests" if only else "production")
    for name, text in other.items():
        yield "public", name, text, "none"


def category(kind):
    if kind in {"code-fix", "code-feature"}:
        return "production"
    if kind in {"code-tests", "code-review"}:
        return kind[5:]
    return "none"


def holdouts(source):
    for tag, prompts in REFINEMENTS.items():
        for i, q in enumerate(prompts):
            yield "limits", f"limits-{tag}-{i}", q, tag
    for tag, prompts in EXTRA.items():
        for i, q in enumerate(prompts):
            yield "extra", f"extra-{tag}-{i}", q, tag
    base = source / "knowledgework" / "coding"
    for path in sorted((base / "prompts").glob("code-up-*.md")):
        yield "upstream", path.stem, path.read_text(encoding="utf8").strip().replace(
            "{workdir}", "/project"
        ), "production"


def run(binary, source, output, rounds):
    binary = binary.resolve(strict=True)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-coding-") as temp,
        serving(None) as (url, capture),
        output.open("x", encoding="utf8") as stream,
    ):
        root = Path(temp)
        project = root / "project"
        project.mkdir()
        home = root / "practice"

        def save(row_type, **fields):
            print(json.dumps(dict(type=row_type, **fields)), file=stream, flush=True)

        save(
            "metadata",
            noise_rounds=rounds,
            model="scripted",
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
        )
        with sidecar(binary, url, MODEL, home, None, tools=TOOLS) as agent:
            for kind in KINDS:
                for variant in (0, 1):
                    routine = demonstrate(agent, project, capture, kind, variant)
                    save("teach", task=kind, variant=variant, routine=routine)

        def respond(messages):
            capture.calls += 1
            if capture.calls == 1:
                capture.first = messages
            return dict(role="assistant", content="No changes in this check.")

        capture.response = respond

        def check(agent, phase, index, case):
            group, label, q, want = case
            capture.calls, capture.first = 0, None
            row = query(
                agent,
                project,
                q,
                session=f"{phase}-{index}",
                max_steps=4,
                collect_metered_failures=True,
            )
            if (
                row.get("failed")
                or row.get("unexpected_approvals")
                or not capture.first
            ):
                raise RuntimeError(f"Invalid advice probe {label}")
            kind = row.get("learning", {}).get("routine", {}).get("kind", "")
            body = json.dumps(capture.first, ensure_ascii=False)
            advice = "Prior coding practice" in body
            advice_bytes = sum(
                len(
                    m["content"]
                    .split("Prior coding practice", 1)[1]
                    .split("\n", 1)[0]
                    .encode()
                )
                + len("Prior coding practice")
                for m in capture.first
                if "Prior coding practice" in str(m.get("content", ""))
            )
            seen = category(kind) if advice else "none"
            stale = DECOY in body
            early = any(m.get("role") == "tool" for m in capture.first)
            save(
                phase,
                task=label,
                group=group,
                event=row.get("learning", {}).get("routine", {}).get("event"),
                kind=kind,
                expected=want,
                actual=seen,
                advice_bytes=advice_bytes,
                input_sha256=hashlib.sha256(q.encode()).hexdigest(),
                stale=stale,
                early=early,
                passed=seen == want and not stale and not early,
                calls=capture.calls,
                system_bytes=sum(
                    len(m["content"].encode())
                    for m in capture.first
                    if m["role"] == "system"
                ),
            )

        main = list(cases(source))
        probes = main + list(holdouts(source))

        def probe(phase, memory, sample):
            for i, case in enumerate(sample):
                with tempfile.TemporaryDirectory(dir=root) as sandbox:
                    state = Path(sandbox) / "state"
                    shutil.copytree(memory, state)
                    with sidecar(binary, url, MODEL, state, None, tools=TOOLS) as agent:
                        check(agent, phase, i, case)

        probe("probe", home, probes)
        noise = [case for case in probes if case[-1] == "none"]
        checks = [
            ("repeat", "repair", "Fix the parser bug in choices.py.", "production"),
            ("repeat", "feature", "Add document import to store.py.", "production"),
            ("repeat", "review", "Review the implementation in headers.rs.", "review"),
            ("repeat", "test", "Write unit tests for shipments.py.", "tests"),
        ]
        probe("before", home, checks)
        # Let unrelated chats accumulate in one profile. Independent probes
        # above cannot retire or strengthen a habit for the next one.
        for r in range(rounds):
            with sidecar(binary, url, MODEL, home, None, tools=TOOLS) as agent:
                for i, case in enumerate(noise):
                    check(agent, "noise", r * len(noise) + i, case)
        probe("after", home, checks)
        save("complete", probes=len(probes), noise=rounds * len(noise))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--noise-rounds", type=int, default=1)
    args = parser.parse_args()
    if args.noise_rounds < 1:
        parser.error("Choose at least one round of unrelated chats")
    run(args.binary, args.source, args.output, args.noise_rounds)
