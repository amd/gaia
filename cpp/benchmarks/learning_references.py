# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Distinguish editing the words in a release note from editing code.

Use public commit subjects from the project's history. Each one also
appears as background in a Python and a JavaScript request. A scripted
responder measures the advice offered before any tool is called. Keep
titles out of the results and separate the two sets of probes by digest.
"""

import argparse
import hashlib
import json
import re
import tempfile
from pathlib import Path

from learning_dialogue import report
from learning_endurance import serving
from learning_eval import query, sidecar
from learning_intent import DECOY, KINDS, TOOLS, category, demonstrate
from learning_transforms import MODEL

CASES = {
    "first": (
        (
            "Shorten this release note to eight words:\n",
            "Rewrite the following pull request title in plain English: ",
            "Turn this commit message into a headline.\n",
        ),
        "Fix the bug in billing.py and run the tests.",
        "Add a validation step to the JavaScript module in invoice.ts.",
        "Related change",
    ),
    "second": (
        (
            "Can you rephrase this changelog entry for customers?\n",
            "Please condense this subject line for our newsletter: ",
            "Polish the wording of this title.\r\n",
        ),
        "Repair the rounding bug in account.py and verify the fix.",
        "Extend the TypeScript module in receipt.ts to include a tax field.",
        "Background",
    ),
}
TEACH = (
    "Always use pytest.",
    "We use pnpm here.",
    "Always write tests first.",
    "Always use bullet points.",
    "I prefer detailed answers.",
)
STYLE = ["bullets", "details"]
TECH = re.compile(
    r"\.(?:pyw?|[jt]sx?|cpp|go|rs|h|java)\b|"
    r"\b(?:python|javascript|typescript|package\.json|node\.js|"
    r"pytest|unittest|npm|pnpm|yarn|uv|code review|test suite|regression tests?)\b",
    re.I,
)


def subjects(lines, cohort):
    keep = {}
    for line in lines:
        text = line.strip()
        if not 12 <= len(text) <= 400 or not TECH.search(text):
            continue
        key = hashlib.sha256(text.encode()).hexdigest()
        if int(key, 16) % 2 == int(cohort == "second"):
            keep[key] = text
    if not keep:
        raise ValueError("No matching public titles in this cohort")
    return sorted(keep.items())


def questions(cohort, items):
    editorial, python, node, label = CASES[cohort]
    for i, (key, title) in enumerate(items):
        prefix = editorial[i % len(editorial)]
        yield key, "wording", prefix + title, [], "none"
        note = f"\n{label}: {title}"
        yield key, "python", python + note, [
            *STYLE,
            "pytest",
            "test-first",
        ], "production"
        yield key, "javascript", node + note, [
            *STYLE,
            "pnpm",
            "test-first",
        ], "production"
        yield key, "no-run", "Write tests for bill.py. Do not run the tests." + note, STYLE, "tests"


def run(binary, source, cohort, output):
    binary = binary.resolve(strict=True)
    data = source.read_text(encoding="utf-8-sig")
    items = subjects(data.splitlines(), cohort)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-titles-") as temp,
        serving(None) as (url, capture),
        output.open("x", encoding="utf8") as stream,
    ):
        root = Path(temp)
        project = root / "release"
        project.mkdir()
        home = root / "profile"

        def save(tag, **fields):
            print(json.dumps(dict(type=tag, **fields)), file=stream, flush=True)

        save(
            "metadata",
            cohort=cohort,
            defaults=len(TEACH),
            model="scripted",
            titles=len(items),
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            subjects_sha256=hashlib.sha256(data.encode()).hexdigest(),
        )

        with sidecar(binary, url, MODEL, home, None, tools=TOOLS) as agent:
            for kind in KINDS:
                for variant in (0, 1):
                    routine = demonstrate(agent, project, capture, kind, variant)
                    save("teach", task=kind, variant=variant, routine=routine)

        def reply(messages):
            capture.calls += 1
            if capture.calls == 1:
                capture.view = report(messages, capture.q)
                note = messages[-1]["content"][len(capture.q) :]
                capture.view["method"] = "Prior coding practice" in note
                capture.view["early"] = any(m.get("role") == "tool" for m in messages)
                capture.view["example"] = DECOY in json.dumps(messages)
            return {"role": "assistant", "content": "No edits in this check."}

        capture.response = reply

        def ask(agent, i, q):
            capture.calls = 0
            capture.q = q
            row = query(
                agent,
                project,
                q,
                session=f"item-{i}",
                max_steps=4,
                collect_metered_failures=True,
            )
            if (
                row.get("failed")
                or row.get("unexpected_approvals")
                or not capture.calls
            ):
                raise RuntimeError(f"Invalid turn {i}")
            return row.get("learning", {}).get("routine", {})

        with sidecar(binary, url, MODEL, home, None, tools=TOOLS) as agent:
            for i, q in enumerate(TEACH):
                if ask(agent, f"seed-{i}", q).get("event") != "preference":
                    raise RuntimeError("Preference teaching failed")

        processes = 2
        jobs = list(questions(cohort, items))
        for start in range(0, len(jobs), 48):
            with sidecar(binary, url, MODEL, home, None, tools=TOOLS) as agent:
                processes += 1
                for i, (key, task, q, wanted, method) in enumerate(
                    jobs[start : start + 48], start
                ):
                    routine = ask(agent, i, q)
                    view = capture.view
                    seen = (
                        category(routine.get("kind", "")) if view["method"] else "none"
                    )
                    valid = not any(
                        view[k] for k in ("leaked", "early", "example", "prior_replies")
                    )
                    save(
                        "probe",
                        task=task,
                        index=i,
                        subject=key,
                        expected=wanted,
                        expected_method=method,
                        actual_method=seen,
                        passed=valid and seen == method and view["actual"] == wanted,
                        **view,
                    )
        save("complete", probes=len(jobs), processes=processes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--subjects", type=Path, required=True)
    parser.add_argument("--cohort", choices=tuple(CASES), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.binary, args.subjects, args.cohort, args.output)
