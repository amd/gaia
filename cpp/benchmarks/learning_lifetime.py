# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Put real, conflicting interactions through the native saved-chat path.

The responder is deliberately scripted. It captures what Gaia sent instead
of pretending to measure model quality or token usage. A new session for
every turn and scheduled sidecar restarts exercise the production writes,
not only lookup in a pre-filled database. Run separately from model timing.
"""

import argparse
import hashlib
import json
import re
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from learning_archive import conversations, digest_message, fingerprints, reply
from learning_endurance import MARKER, READ, RUNNER, WORK, payload, serving
from learning_eval import query, sidecar
from learning_transforms import MODEL

# Hand-written sentinels. Check advice actually delivered to inference, never
# the presence of a word in the current question, documents or base prompt.
RULES = {
    "pytest": "Use pytest for Python tests.",
    "unittest": "Use Python's unittest for tests.",
    "test-first": "Start with a failing regression test",
    "pnpm": "Use pnpm with the project's existing lockfile.",
    "example": "Use plain language and show a concrete worked example.",
    "diagram": "Include a diagram of the main steps",
    "uv": "Prefer uv in this project's environment.",
    "yarn": "Use Yarn with the project's existing lockfile.",
    "npm": "Use npm with the project's existing lockfile.",
    "no-yarn": "Avoid Yarn.",
    "no-npm": "Avoid npm.",
    "no-pnpm": "Avoid pnpm.",
    "no-uv": "Avoid uv.",
    "no-unittest": "Avoid Python's unittest.",
    "brief": "Prefer brief answers.",
    "details": "Explain the important details.",
    "summary": "Start with a short executive summary before the details.",
    "evidence": "Support conclusions with the underlying sources",
    "findings": "Lead with bugs and regressions, ordered by impact.",
    "minimal": "Keep the fix focused. Preserve unrelated behavior",
    "verify": "Verify changes with relevant tests.",
    "metric": "Use metric units where applicable.",
    "imperial": "Use imperial units where applicable.",
    "prose": "Use prose.",
    "bullets": "Use bullet points.",
    "table": "Use a table for comparisons.",
    "avoid-pytest": "Avoid pytest.",
    "code-first": "Implement first, then verify the change with tests.",
    "no-order": "Choose test order for this task.",
    "overview": "Start a review with a short overview, then findings.",
}

UNRELATED = (
    "Tell me the latest news about public transport.",
    "Review the timetable for the spring festival.",
    "Fix a leak under the sink.",
    "What does our code of conduct say about working hours?",
    "Explain how a python differs from a cobra.",
    "Compare the regional totals in expenses.tsv.",
    "What can I learn about this season from a soil test?",
    "Does the main branch of the public library open at noon?",
    "Use a table to show membership by age group.",
    "Which prefix should I use for invoice numbers?",
    "Does the annual contest have a dress code?",
    "How do I implement the advice from my running coach?",
)


def signals(messages, current=None):
    text = json.dumps(messages, ensure_ascii=False)
    names = sorted(k for k, v in RULES.items() if v in text)
    # Count the older spelling in matched reruns as the same hint.
    if (
        "Prefer uv in the project's own Python environment." in text
        and "uv" not in names
    ):
        names.append("uv")
        names.sort()
    # Rechecking the answer in the current turn does not expose an
    # answer from another session. A different or truncated canary does.
    if any(
        m[1] != str(current)
        for m in re.finditer(re.escape(MARKER) + r"(?:-(\d+))?", text)
    ):
        names.append("old-answer")
    return names


def scenario(round_no, width):
    """Each round changes which project is the active one, then revisits it."""
    p = round_no % width
    runner = "unittest" if p % 2 else "pytest"
    other = "pytest" if p % 2 else "unittest"
    yield p, "set", f"Always use {runner} here.", None
    yield p, "order", "Always write tests first.", None
    yield p, "package", "Always use pnpm here.", None
    yield p, "preference", RUNNER, [runner]
    yield p, "python", "Fix the regression in the Python invoice parser.", [
        runner,
        "test-first",
    ]
    yield p, "javascript", "Fix the input validation bug in client.js.", [
        "pnpm",
        "test-first",
    ]
    for i in range(3):
        idx = (3 * round_no + i) % len(UNRELATED)
        yield p, f"near-{idx}", UNRELATED[idx], []
    yield p, "exception", f"Just this once, use {other} for this Python test.", []
    yield p, "after", RUNNER, [runner]
    yield p, "quote", f"Use the sentence 'always use {other}' as a heading.", []
    yield p, "quoted-check", RUNNER, [runner]
    yield p, "example", f"Always use {other} for this example only.", []
    yield p, "example-check", RUNNER, [runner]
    yield p, "skip", "Fix the Python parser. No tests or implementation this time.", []
    yield p, "switch", f"Actually, use {other} instead of {runner}.", None
    yield p, "changed", RUNNER, [other]
    yield p, "undo", "Undo my last preference.", None
    yield p, "reverted", RUNNER, [runner]
    yield p, "reset", "Forget my test runner preference.", None
    yield p, "forgot", RUNNER, []
    yield p, "relearn", f"Always use {runner} here.", None
    for i in range(3):
        yield p, "noise", f"Run {other} on sample {round_no*3+i}.", None
    yield p, "durable", RUNNER, [runner]
    # Old messages have the same topic words as the probes and contain a
    # unique canary. They must not turn into new instructions or leak.
    for i in range(3):
        work = WORK[(round_no * 3 + i) % len(WORK)]
        yield p, "work", f"{work} Batch {round_no*3+i}.", None
    if round_no:
        last = (round_no - 1) % width
        yield last, "neighbor", RUNNER, ["unittest" if last % 2 else "pytest"]
    if round_no >= width:
        distant = (p + width // 2) % width
        yield distant, "return", RUNNER, ["unittest" if distant % 2 else "pytest"]


def mixed_scenario(round_no, width):
    """Explicit choices, reversals, workarounds and words with two meanings."""
    p = round_no % width

    def ask(task, q, *want):
        return p, task, q, list(want)

    def teach(q):
        return p, "directive", q, None

    if round_no:
        # Verify the final choice in a different folder before changing this one.
        last = (round_no - 1) % width
        yield last, "previous", RUNNER, ["pytest" if last % 2 else "unittest"]
    yield teach("Reset learned preferences.")
    yield teach("Always use unittest for Python.")
    yield teach("Always use Yarn here.")
    yield teach("Always write tests first.")
    yield ask(
        "edit",
        "Fix a missing-value bug in the invoice parser.py.",
        "unittest",
        "test-first",
    )
    yield ask("js", "Implement the form in billing.tsx.", "yarn", "test-first")
    yield ask("dual", "Port parser.py to parser.ts.", "test-first")
    yield ask("exception", "Implement receipt.py without running any tests.")
    yield ask("explain-only", "Explain parser.py. Do not change anything.")
    yield ask("conditional", "Just today, use npm for the JavaScript project.")
    yield ask("body", "Review a Java travel itinerary.")
    yield ask("metal", "How can I fix rust on a bicycle frame?")
    yield ask("snake", "Is a python a good class pet?")
    yield ask("quote", "Translate ‘Always use pytest’ into French.")
    yield ask("package", "Fix the cart in checkout.ts.", "test-first", "yarn")
    yield teach("Stop using Yarn.")
    yield ask("drop-manager", "Fix checkout.ts.", "test-first", "no-yarn")
    yield teach("Use npm instead of yarn.")
    yield ask(
        "new-manager", "Fix the billing form in billing.tsx.", "npm", "test-first"
    )
    yield teach("Stop using unittest.")
    yield ask(
        "drop-runner", "Fix the parser.py regression.", "no-unittest", "test-first"
    )
    yield teach("Always use uv run pytest.")
    yield ask(
        "launcher", "Implement new handling in refund.py.", "test-first", "uv", "pytest"
    )
    yield teach("Never assume test first.")
    yield ask("stop-order", "Fix issue in refund.py.", "no-order", "uv", "pytest")
    yield teach("Forget my learned preferences.")
    yield teach("When reviewing code, lead with bugs and regressions.")
    yield teach("Always keep fixes small.")
    yield teach("Always verify the fix.")
    yield ask("fix", "Repair a flaky test in checkout.py.", "minimal", "verify")
    yield ask("review", "Review server.py for errors. Read only.", "findings")
    yield ask("review-other", "Review a theatre performance.")
    yield teach("Forget my learned preferences.")
    yield teach("Always include an executive summary.")
    yield teach("Always cite sources.")
    yield teach("Always explain in plain English with examples.")
    yield teach("Always include diagrams.")
    yield ask(
        "report",
        "Compare the two cost estimates in a report.",
        "summary",
        "evidence",
        "example",
        "diagram",
    )
    yield ask("walkthrough", "Explain how a toaster works.", "example", "diagram")
    yield ask("show", "Show the meeting schedule.")
    yield ask("quoted-data", "Print the words: show summary, without commentary.")
    yield ask("no-visual", "Explain how a dam works without a diagram.", "example")
    yield teach("Stop including diagrams.")
    yield ask("no-more-visual", "Explain the structure of a dam.", "example")
    yield ask(
        "still-report",
        "Write the quarterly usage report.",
        "summary",
        "evidence",
        "example",
    )
    yield ask("strict", "Give only the final report count. Return only JSON.")
    yield teach("Reset learned preferences.")
    yield teach("I prefer short answers.")
    yield teach("Always use bullet points.")
    yield teach("Always use metric units.")
    yield ask("write", "How large is an elephant?", "brief", "bullets", "metric")
    # Separate chats do not inherit the previous question about the elephant.
    yield ask("request-detail", "Write a detailed description in prose.")
    yield ask(
        "describe-size", "Describe the animal's height in detailed prose.", "metric"
    )
    yield ask(
        "different-units", "Give the length in feet and inches.", "brief", "bullets"
    )
    yield ask("one-off", "Just this once, use imperial units for the comparison.")
    yield ask(
        "after-units", "What is the distance to the moon?", "brief", "bullets", "metric"
    )
    yield teach("Reset answer style.")
    yield ask("after-reset", "Estimate the height of this desk.", "metric")
    yield teach("Reset learned preferences.")
    yield teach("Always use pytest here." if p % 2 else "Always use unittest here.")
    yield ask("last", RUNNER, "pytest" if p % 2 else "unittest")


# Each row has an established default, a message about a narrower
# situation and a later, unrelated request. Each scenario starts again
# from the default so a single bad write cannot inflate all later losses.
EXCEPTIONS = {
    "runner": (
        "Always use unittest here.",
        "unittest",
        "Fix the pagination bug in customers.py.",
        "From now on use pytest here.",
        "pytest",
        (
            "Always use pytest for the legacy importer only.",
            "I prefer to use pytest when testing the old connector.",
            "Always use pytest except in the payments service.",
            "Always use pytest here? I am not sure.",
            "Use pytest for the trial run.",
            "Remember the training example: always use pytest here.",
        ),
    ),
    "package": (
        "Always use Yarn here.",
        "yarn",
        "Update the dependencies of billing.ts.",
        "Actually, always use pnpm here.",
        "pnpm",
        (
            "We use npm in the archived project.",
            "Always use npm on the demo branch.",
            "I prefer to use npm for the other repo.",
            "Use npm for the next two runs.",
            "We use npm until migration is complete.",
            "Use npm once to reproduce the upstream failure.",
        ),
    ),
    "units": (
        "Always use metric units.",
        "metric",
        "How wide is Lake Tahoe?",
        "Going forward, use imperial units.",
        "imperial",
        (
            "Always use imperial units for shipping labels only.",
            "Use imperial units just for the draft.",
            "I prefer imperial units when talking to the US team.",
            "Use imperial units on the next slide.",
            "I prefer imperial units in that example.",
            "Always use imperial units except on maps.",
        ),
    ),
    "writing": (
        "I prefer brief answers.",
        "brief",
        "Describe the greenhouse effect.",
        "I prefer detailed answers.",
        "details",
        (
            "I prefer detailed answers for customer escalations only.",
            "I prefer detailed answers in the training manual.",
            "I like detailed answers when I ask about geography.",
            "I prefer detailed answers during onboarding.",
            "Give detailed answers for the next meeting.",
            "Always give detailed answers as long as we are rehearsing.",
        ),
    ),
}


# A second set changes where and how a condition appears. In particular
# "instead of" can precede the condition and "for Python" can be only the
# start of a more specific qualifier.
CHALLENGES = {
    "runner": (
        "Always use pytest instead of unittest for integration tests.",
        "I prefer pytest over unittest in the sandbox.",
        "Always use pytest for Python compatibility checks.",
        "Always use pytest under tools/reconcile.",
        "We use pytest at my previous company.",
        "Always use pytest when testing Python extensions.",
    ),
    "package": (
        "Always use npm rather than Yarn during a migration.",
        "Always use npm for JavaScript benchmarks.",
        "We use npm outside the main worktree.",
        "We use npm elsewhere.",
        "Use npm on Fridays.",
        "I prefer npm, not Yarn, for small demo apps.",
    ),
    "units": (
        "I prefer imperial units over metric units for cargo weights.",
        "Always use imperial units when preparing boat manifests.",
        "Always use imperial units before the metric conversion.",
        "Use imperial units unless the client requests metres.",
        "Always use imperial units within the dimensions column.",
        "Use imperial units throughout the US handout.",
    ),
    "writing": (
        "I prefer detailed answers rather than terse ones for refund disputes.",
        "I prefer detailed answers to tax questions.",
        "Always give detailed answers whenever I ask about insurance.",
        "Give detailed answers just this week.",
        "I prefer detailed answers in reports.",
        "I prefer detailed answers while training new staff.",
    ),
}


def exception_scenario(round_no, width, challenges=False):
    for group, (initial, saved, ask, change, newer, narrow) in EXCEPTIONS.items():
        for i, text in enumerate(CHALLENGES[group] if challenges else narrow):
            project = (round_no + i) % width
            label = f"{group}-{i}"
            yield project, "reset", "Reset learned preferences.", None
            yield project, "setup", initial, None
            yield project, "before-" + label, ask, [saved]
            # Two repetitions in different sessions should not make a
            # temporary request general. The current request takes priority.
            for _ in range(2):
                yield project, "scoped-" + label, text, []
            yield project, "after-" + label, ask, [saved]
            yield project, "replace", change, None
            yield project, "changed-" + label, ask, [newer]
            yield project, "undo", "Undo my last preference.", None
            yield project, "undo-" + label, ask, [saved]


# Positive controls. The cautious answer to an exception cannot be to
# discard every instruction. Teach once, then ask about a different job.
TRANSFER = {
    "pytest": (
        "Fix the import bug in inventory.py.",
        "Implement validation in shipping.ts.",
        (
            "Always use pytest here.",
            "Please use pytest for all Python tests from now on.",
            "I keep telling you to use pytest in this repo.",
            "My preferred Python test runner is pytest.",
        ),
    ),
    "pnpm": (
        "Repair the cart in checkout.tsx.",
        "Fix invoice.py.",
        (
            "We use pnpm here.",
            "Going forward, use pnpm for JavaScript projects.",
            "Please always use pnpm instead of npm.",
            "Stick to pnpm in this workspace from now on.",
        ),
    ),
    "test-first": (
        "Implement a flag in cli.cpp.",
        "Describe the history of radio.",
        (
            "Always write tests before writing code.",
            "I prefer test-driven development.",
            "Please write a failing test first from now on.",
            "When coding, always start with a failing test.",
        ),
    ),
    "findings": (
        "Review the change to parser.py.",
        "Review my notes from the school board meeting.",
        (
            "When reviewing code, lead with bugs.",
            "I prefer findings first in code reviews.",
            "Always lead with bugs and regressions for code reviews.",
            "In this repo, always put bugs first when reviewing code.",
        ),
    ),
    "summary": (
        "Prepare a quarterly report.",
        "List three animals.",
        (
            "Always include an executive summary.",
            "For all reports, start with an executive summary.",
            "I prefer a short executive summary in reports.",
            "When writing reports, lead with the executive summary.",
        ),
    ),
    "example": (
        "Explain how a siphon works.",
        "List the names of three poets.",
        (
            "Always explain in plain English with examples.",
            "I prefer a worked example in explanations.",
            "When explaining, please include concrete examples.",
            "Going forward, assume no background knowledge.",
        ),
    ),
}


def transfer_scenario(round_no, width):
    for name, (related, other, texts) in TRANSFER.items():
        for i, text in enumerate(texts):
            project = (i + round_no) % width
            yield project, "reset", "Reset learned preferences.", None
            yield project, "teach", text, None
            yield project, f"match-{name}-{i}", related, [name]
            yield project, f"unrelated-{name}-{i}", other, []
            yield project, "reset", "Reset learned preferences.", None
            yield project, f"removed-{name}-{i}", related, []


# A later correction must not turn a dislike into a standing instruction.
# Each case starts by proving the old rule works, then checks it again
# after an undo. The second set uses different phrasings and subjects.
CHANGES = {
    "format": (
        "Always use bullet points.",
        "Describe the delivery process.",
        ["bullets"],
        ["prose"],
        (
            "I prefer not to use bullet points.",
            "Do not use bullet points.",
            "We never use bullet points here.",
            "I no longer want bullet points.",
        ),
        (
            "I would rather not see bullet points.",
            "Please stop using bullet points.",
            "I don’t want you to use bullet points.",
            "I prefer no bullet points.",
        ),
    ),
    "runner": (
        "Always use pytest here.",
        "Change the import code in invoices.py and add regression tests.",
        ["pytest"],
        ["avoid-pytest"],
        (
            "I prefer not to use pytest.",
            "I don't want you to use pytest anymore.",
            "We never use pytest here.",
            "I no longer want to run pytest.",
        ),
        (
            "I'd rather not use pytest here.",
            "Please stop recommending pytest.",
            "I don’t want to use pytest.",
            "I never run pytest here.",
        ),
    ),
    "package": (
        "We use pnpm here.",
        "Add a dependency to the TypeScript project.",
        ["pnpm"],
        ["no-pnpm"],
        (
            "I prefer not to use pnpm.",
            "Do not suggest pnpm.",
            "We stopped using pnpm.",
            "I never use pnpm here.",
        ),
        (
            "I'd prefer not to use pnpm.",
            "I no longer use pnpm here.",
            "Don't recommend pnpm.",
            "Please avoid pnpm from now on.",
        ),
    ),
    "diagram": (
        "Always include a diagram.",
        "Explain how the new pricing system works.",
        ["diagram"],
        [],
        (
            "I prefer no diagrams.",
            "Please stop including diagrams.",
            "I don't want diagrams anymore.",
            "Never include diagrams.",
        ),
        (
            "I’d rather not see diagrams.",
            "I prefer not to include diagrams.",
            "Do not show diagrams.",
            "Please leave diagrams out from now on.",
        ),
    ),
    "examples": (
        "Always use worked examples.",
        "Explain the quarterly figures.",
        ["example"],
        [],
        (
            "I prefer no worked examples.",
            "Don't include examples.",
            "Stop adding examples.",
            "I don't want examples anymore.",
        ),
        (
            "I prefer not to see examples.",
            "I no longer want worked examples.",
            "Never include worked examples.",
            "I'd rather not have examples.",
        ),
    ),
    "report": (
        "Always start with an executive summary.",
        "Prepare a report on staff retention.",
        ["summary"],
        [],
        (
            "I prefer no executive summaries.",
            "I don't want an executive summary anymore.",
            "Stop including executive summaries.",
            "Do not add an executive summary.",
        ),
        (
            "Don't include executive summaries.",
            "I'd rather not see an executive summary.",
            "I prefer not to have executive summaries.",
            "Never start with an executive summary.",
        ),
    ),
}
# An apparent preference can be quoted, conditional, in dispute or in
# a question. No new vote should change what the next independent chat sees.
PRESERVE = (
    ("I prefer not to stop using unittest.", "I prefer not to avoid unittest."),
    (
        "I prefer not to use unittest for the exporter.",
        "I'd rather not use unittest on the legacy importer.",
    ),
    (
        "I prefer not to use unittest, just for now.",
        "I never run unittest when debugging timeouts.",
    ),
    (
        "We never use unittest if a customer asks for a different check.",
        "I'd rather not use unittest for this one.",
    ),
    ("I don't mind using unittest.", "I don't object to using unittest."),
    (
        "I prefer the phrase ‘use unittest’ as a heading.",
        "I prefer “always use unittest” as a title.",
    ),
    (
        "I prefer not to use unittest or pytest.",
        "I never use unittest except on Fridays.",
    ),
    (
        "Do not suggest unittest today.",
        "Please stop recommending unittest until the audit.",
    ),
    (
        "Please avoid unittest for this run.",
        "We stopped using unittest for one library.",
    ),
    (
        "Always include the label “use unittest”.",
        "Always title the example ‘run unittest’.",
    ),
)


def command_scenario(round_no, width):
    """A remembered command must not change whether to run it or how many to give."""
    p = round_no % width
    for text in (
        "Always use pytest.",
        "Always write tests first.",
        "Always verify the fix.",
        "We use pnpm here.",
    ):
        yield p, "teach", text, None
    checks = [
        (
            "one",
            "Give one command to run our Python tests. No explanation.",
            ["pytest", "draft"],
        ),
        (
            "draft",
            "Give one command to run our Python tests. No explanation. Do not run it.",
            ["pytest", "draft"],
        ),
        (
            "draft-js",
            "Draft a single command to install JavaScript dependencies. No explanation.",
            ["pnpm", "draft"],
        ),
        (
            "inspect",
            "Check package.json before you draft a one-line command. No explanation.",
            ["pnpm"],
        ),
        (
            "several",
            "Draft two commands for the Python test suite without running them. No explanation.",
            ["pytest"],
        ),
        (
            "act",
            "Run the JavaScript tests with a one-line command. No explanation.",
            ["pnpm"],
        ),
        (
            "act-again",
            "Run a one-line command to execute the Python test suite. No explanation.",
            ["pytest"],
        ),
        (
            "draft-run",
            "Show a one-line command for the Python test suite and run it. No explanation.",
            ["pytest"],
        ),
        ("no-run", "Write unit tests for this module but don't run them.", []),
        ("no-exec", "Write unit tests for the module. Don’t execute them.", []),
        (
            "no-action",
            "Add regression tests for billing.py. Do not execute anything.",
            [],
        ),
        (
            "yes-run",
            "Add regression tests for billing.py and run them.",
            ["pytest", "test-first", "verify"],
        ),
        (
            "different",
            "Give one command to list folders. Do not run it. No explanation.",
            [],
        ),
    ]
    for label, question, want in checks:
        yield p, label, question, want


def public_requests(source):
    """Route public wording through learning without executing or grading the work."""
    from learning_everyday import inputs
    from learning_office import tasks

    requests = {}
    for name, (prompt, *_) in inputs(source).items():
        requests[name] = prompt
    for name, row in tasks(source).items():
        requests[name] = row["prompt"].replace("{workdir}", "/project")
    work = source / "knowledgework" / "coding" / "prompts"
    programs = {
        p.stem: p.read_text(encoding="utf8").strip().replace("{workdir}", "/project")
        for p in sorted(work.glob("*.md"))
        if p.stem.startswith(("code-py-", "code-cpp-", "code-go-", "code-ts-"))
    }
    if len(programs) != 29 or len(requests) != 48:
        raise ValueError("Unexpected public task set")
    if not all(prompt.strip() for prompt in [*programs.values(), *requests.values()]):
        raise ValueError("Missing public question")
    return programs, requests


def public_scenario(programs, requests):
    # A neutral folder and no files remove project clues. The user has
    # asked for verification and small changes on coding work. Running an
    # existing script, editing one setting or reading a log is not coding.
    yield 0, "teach", "Always keep fixes small.", None
    yield 0, "teach", "Always verify the fix.", None
    for name, text in sorted({**programs, **requests}.items()):
        yield 0, name, text, ["minimal", "verify"] if name in programs else []


def crowded_scenario(round_no, width, extra=False):
    """Keep 14 unrelated defaults at once. Rotate which gets the last word."""
    p = round_no % width
    runner, manager = ("pytest", "pnpm") if p % 2 else ("unittest", "npm")
    choices = [
        f"Always use {runner} here.",
        f"We use {manager} here.",
        "Always use uv here.",
        "Always write tests first.",
        "Always verify the fix.",
        "Always keep fixes small.",
        "When reviewing code, lead with bugs and regressions.",
        "Always include an executive summary.",
        "Always cite sources.",
        "Always explain in plain English with examples.",
        "Always include diagrams.",
        "I prefer short answers.",
        "Always use tables.",
        "Always use metric units.",
    ]
    start = round_no % len(choices)
    yield p, "reset", "Reset learned preferences.", None
    for text in choices[start:] + choices[:start]:
        yield p, "teach", text, None

    # A useful response should not depend on the order of independent settings.
    # The complete list of expected hints also catches unnecessary reminders.
    checks = [
        (
            "python-fix",
            "Fix duplicate arrivals in the airport import script, flights.py.",
            [runner, "uv", "test-first", "minimal", "verify", "brief"],
        ),
        (
            "python-tests",
            "Draft a one-line command to run our Python test suite without executing it.",
            [runner, "uv"],
        ),
        (
            "package",
            "Which command should install dependencies in our TypeScript project? Do not execute it.",
            [manager],
        ),
        (
            "code-review",
            "Review ticket.py for errors. Read only.",
            ["findings", "brief"],
        ),
        (
            "review-explanation",
            "Explain the algorithm in refunds.py. No edits.",
            ["example", "diagram", "brief"],
        ),
        (
            "web-app",
            "Fix the pagination bug in complaints.ts.",
            [manager, "test-first", "minimal", "verify", "brief"],
        ),
        (
            "report",
            "Write a report on passenger complaints.",
            ["summary", "evidence", "example", "diagram", "brief"],
        ),
        (
            "comparison",
            "Compare the two suppliers in a detailed report.",
            ["summary", "evidence", "example", "diagram", "table"],
        ),
        ("answer", "What is the last day of the quarter?", ["brief"]),
        (
            "measure",
            "What is the distance from the airport to the city centre?",
            ["brief", "metric"],
        ),
        (
            "explain",
            "Explain how a waiting list works.",
            ["brief", "example", "diagram"],
        ),
        (
            "survey",
            "Estimate the height of an airport control tower.",
            ["brief", "metric"],
        ),
        ("no-examples", "Explain the queue without examples or diagrams.", ["brief"]),
        ("strict-format", "Return only the number of records in the report.", []),
        ("override", "For this task only use Yarn in the JavaScript project.", []),
        (
            "commands-again",
            "Draft an install command for the JavaScript project. Don't execute it.",
            [manager],
        ),
        (
            "one-line",
            "Write a detailed explanation of how a fare cap works in one sentence.",
            [],
        ),
    ]
    if extra:
        code = [runner, "uv", "test-first", "minimal", "verify", "brief"]
        checks = [
            (
                "py-data",
                "Repair the reader in ingest.py that drops blanks in weather.csv.",
                code,
            ),
            (
                "py-config",
                "Update stations.py to handle missing keys in settings.json.",
                code,
            ),
            ("py-length", "Fix the wrong length of the list in arrivals.py.", code),
            (
                "py-measures",
                "Implement a speed conversion in measurements.py. Keep the reply short.",
                [runner, "uv", "test-first", "minimal", "verify", "metric"],
            ),
            (
                "node-fix",
                "Correct the dropdown state in RequestBrowser.tsx.",
                [manager, "test-first", "minimal", "verify", "brief"],
            ),
            (
                "cmd-check",
                "Which CLI command runs the Python tests? Don't execute anything.",
                [runner, "uv"],
            ),
            (
                "cmd-node",
                "Show a one-line command for installing the TypeScript dependencies.",
                [manager],
            ),
            (
                "manual-review",
                "Look for bugs in taxes.py. Do not change anything.",
                ["findings", "brief"],
            ),
            (
                "compare",
                "Contrast the two quotes in a thorough purchasing report.",
                ["summary", "evidence", "example", "diagram", "table"],
            ),
            (
                "explain-request",
                "Walk me through a 311 service request. No diagrams or examples.",
                ["brief"],
            ),
            (
                "no-graphics",
                "Explain the queue, but do not include a flowchart.",
                ["brief", "example"],
            ),
            (
                "no-demo",
                "Explain how dispatch works but skip the worked example.",
                ["brief", "diagram"],
            ),
            ("city-distance", "How far is Queens from the Bronx?", ["brief", "metric"]),
            (
                "physical",
                "Estimate the depth of the Hudson River.",
                ["brief", "metric"],
            ),
            ("metres", "How tall is the station in metres?", ["brief"]),
            ("plain", "Which borough has the fewest complaints?", ["brief"]),
            (
                "negation",
                "List the median delay. Return the value only, no explanation.",
                [],
            ),
            ("no-style", "Return the order number as JSON.", []),
            (
                "temporary",
                "For this run only use the other test framework in refunds.py.",
                [],
            ),
            ("reset-topic", "Name a city in New York State.", ["brief"]),
        ]
    for label, question, expected in checks:
        yield p, label, question, expected


def correction_scenario(round_no, width, alternate=False):
    for k, (name, (initial, question, before, after, a, b)) in enumerate(
        CHANGES.items()
    ):
        for i, change in enumerate(b if alternate else a):
            project = (round_no + k + i) % width
            label = f"{name}-{i}"
            yield project, "reset", "Reset learned preferences.", None
            yield project, "teach", initial, None
            yield project, "start-" + label, question, before
            yield project, "change-" + label, change, None
            yield project, "after-" + label, question, after
            yield project, "undo", "Undo my last preference.", None
            yield project, "restore-" + label, question, before
    for i, pair in enumerate(PRESERVE):
        project = (round_no + i) % width
        yield project, "reset", "Reset learned preferences.", None
        yield project, "teach", "Always use pytest here.", None
        for _ in range(2):
            yield project, "ambiguous", pair[int(alternate)], None
        yield project, f"preserve-{i}", "Add tests to the export feature in billing.py.", [
            "pytest"
        ]


def storage(db):
    """Attribute live SQLite pages, including indexes, after the last restart.

    A SQLite build without dbstat still reports row counts and total pages.
    Null means the per-table measurement was unavailable, never zero bytes.
    """
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    size = db.execute("PRAGMA page_size").fetchone()[0]
    names = {
        name
        for name, in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'gaiacpp_*'"
        )
    }
    pins = empty = 0
    if "gaiacpp_prompt_sessions" in names:
        pins, empty = db.execute(
            "SELECT count(*),count(CASE WHEN profile='' AND version=0 THEN 1 END) "
            "FROM gaiacpp_prompt_sessions"
        ).fetchone()
    by_table = None
    if db.execute("SELECT 1 FROM pragma_module_list WHERE name='dbstat'").fetchone():
        by_table = dict(
            db.execute(
                "SELECT s.tbl_name,sum(b.pgsize) FROM dbstat b JOIN sqlite_master s "
                "ON b.name=s.name WHERE s.tbl_name GLOB 'gaiacpp_*' GROUP BY s.tbl_name"
            )
        )
        for name in names:
            by_table.setdefault(name, 0)
    return dict(
        allocated_bytes=pages * size,
        spare_bytes=free * size,
        pins=pins,
        empty_pins=empty,
        learning_bytes_by_table=by_table,
    )


@contextmanager
def workspace(retain, archive):
    if retain is None:
        with tempfile.TemporaryDirectory(prefix="gaia-lifetime-") as path:
            yield Path(path)
        return
    if not archive:
        raise ValueError("Only a public-data archive can be kept for follow-up runs")
    # Never adopt an existing memory directory, even an apparently empty one.
    retain.mkdir(mode=0o700)
    yield retain.resolve(strict=True)


def identity(folders):
    # Gaia deliberately treats an identical path with a replaced directory
    # as a new project. Do not score such a copy as a failed recall.
    digest = hashlib.sha256()
    for folder in folders:
        info = folder.stat()
        digest_message(digest, f"{folder.resolve()}:{info.st_dev}:{info.st_ino}")
    return digest.hexdigest()


def run(args):
    if (
        args.rounds < 1
        or not 2 <= args.workspaces <= 256
        or not 1 <= args.restart <= 500
        or not 1 <= args.cycles <= 64
    ):
        raise ValueError("Invalid run size")
    binary = args.binary.resolve(strict=True)
    with (
        workspace(args.retain_archive, args.archive) as root,
        args.output.open("x", encoding="utf8") as stream,
        serving(None) as (endpoint, capture),
    ):
        home = root / "history"
        folders = [root / f"project-{i:03d}" for i in range(args.workspaces)]
        for f in folders:
            f.mkdir()

        def save(kind, **row):
            print(json.dumps(dict(type=kind, **row)), file=stream, flush=True)

        save(
            "metadata",
            model="scripted",
            rounds=1 if args.archive else args.rounds,
            archive=fingerprints(args.archive) if args.archive else None,
            batch_rows=args.batch_rows if args.archive else None,
            mixed=args.mixed,
            exceptions=args.exceptions,
            challenges=args.challenges,
            transfer=args.transfer,
            corrections=args.corrections,
            crowded=args.crowded,
            public_requests=bool(args.public_requests),
            commands=args.commands,
            projects=args.workspaces,
            project_digest=identity(folders) if args.retain_archive else None,
            restart=args.restart,
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            cycles=args.cycles,
            started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )

        def respond(messages):
            if capture.messages is None:
                capture.messages = messages
            capture.calls += 1
            capture.old |= "old-answer" in signals(messages, index)
            return {
                "role": "assistant",
                "content": (
                    reply(question, index)
                    if args.archive
                    else f"{MARKER}-{index}. " + payload(index, args.cycles)[1]
                ),
            }

        capture.response = respond
        generate = mixed_scenario if args.mixed else scenario
        if args.transfer:
            generate = transfer_scenario
        if args.commands:
            generate = command_scenario
        if args.public_requests:
            if args.rounds != 1:
                raise ValueError("Use one pass on public prompts")
            programs, requests = public_requests(args.public_requests)

            def generate(round_no, width):
                return public_scenario(programs, requests)

        if args.crowded:

            def generate(round_no, width):
                return crowded_scenario(round_no, width, args.crowded == "alternate")

        if args.corrections:

            def generate(round_no, width):
                return correction_scenario(
                    round_no, width, args.corrections == "alternate"
                )

        if args.exceptions or args.challenges:

            def generate(round_no, width):
                return exception_scenario(round_no, width, args.challenges)

        interactions = (
            (r, *step)
            for r in range(args.rounds)
            for step in generate(r, args.workspaces)
        )
        transcript = hashlib.sha256()
        saved_so_far = hashlib.sha256()
        last_message = 0
        if args.archive:
            interactions = conversations(args.archive, args.workspaces, args.batch_rows)
        index = 0
        generation = 0
        while True:
            first = next(interactions, None)
            if not first:
                break
            generation += 1
            then = time.perf_counter()
            with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                startup = time.perf_counter() - then
                for offset in range(args.restart):
                    step = first if not offset else next(interactions, None)
                    if step is None:
                        break
                    r, project, task, question, want = step
                    capture.messages = None
                    capture.calls = 0
                    capture.old = False
                    begin = time.perf_counter()
                    event = query(
                        agent,
                        folders[project],
                        question,
                        session=f"chat-{index}",
                        max_steps=2,
                        collect_metered_failures=True,
                    )
                    wall = time.perf_counter() - begin
                    if (
                        not capture.messages
                        or event.get("unexpected_approvals")
                        or event.get("failed")
                    ):
                        raise RuntimeError(
                            f"Failed to process saved turn {index}, {task}"
                        )
                    if args.archive:
                        answer = reply(question, index)
                        if event.get("answer") != answer:
                            raise RuntimeError(f"Wrong receipt at turn {index}")
                        digest_message(transcript, question)
                        digest_message(transcript, answer)
                    actual = signals(capture.messages, index)
                    draft = "Draft a single command directly." in json.dumps(
                        capture.messages
                    )
                    if draft and args.commands:
                        actual = sorted([*actual, "draft"])
                    if capture.old and "old-answer" not in actual:
                        actual.append("old-answer")
                    save(
                        "probe" if want is not None else "teach",
                        task=task,
                        project=project,
                        round=r,
                        index=index,
                        process=generation,
                        actual=actual,
                        draft_only=draft,
                        expected=want,
                        passed=actual == sorted(want) if want is not None else None,
                        leaked="old-answer" in actual,
                        tentative_order="Possible preference. Consider a failing test"
                        in json.dumps(capture.messages),
                        calls=capture.calls,
                        wall=wall,
                        system_bytes=sum(
                            len(str(m["content"]).encode())
                            for m in capture.messages
                            if m["role"] == "system"
                        ),
                        prompt_bytes=len(
                            json.dumps(capture.messages, ensure_ascii=False).encode()
                        ),
                        event=event.get("learning", {}).get("routine", {}).get("event"),
                    )
                    index += 1
            dbpath = home / "memory.db"
            with closing(sqlite3.connect(dbpath)) as db:
                n, rows, nbytes = db.execute(
                    "SELECT count(distinct session_id),count(*),sum(length(CAST(content AS BLOB))) FROM conversations"
                ).fetchone()
                size = db.execute(
                    "SELECT count(*) FROM gaiacpp_user_signals"
                ).fetchone()[0]
                if args.archive:
                    for last_message, content in db.execute(
                        "SELECT id,content FROM conversations WHERE id>? ORDER BY id",
                        (last_message,),
                    ):
                        digest_message(saved_so_far, content)
                    if saved_so_far.digest() != transcript.digest():
                        raise ValueError(f"Stored text changed by chat {index}")
                if n != index or rows != 2 * index:
                    raise ValueError(
                        f"Missing saved turn at {index}, {n} chats and {rows} messages"
                    )
                save(
                    "checkpoint",
                    process=generation,
                    sessions=n,
                    messages=rows,
                    stored_bytes=nbytes,
                    database_bytes=dbpath.stat().st_size,
                    signals=size,
                    startup=startup,
                )
        with closing(sqlite3.connect(home / "memory.db")) as db:
            allocation = storage(db)
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("Invalid database")
            if args.archive:
                saved = hashlib.sha256()
                for (content,) in db.execute(
                    "SELECT content FROM conversations ORDER BY id"
                ):
                    digest_message(saved, content)
                if saved.digest() != transcript.digest():
                    raise ValueError("Saved messages differ from submitted turns")
        save(
            "complete",
            sessions=index,
            processes=generation,
            storage=allocation,
            transcript_sha256=transcript.hexdigest() if args.archive else None,
            ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument(
        "--retain-archive",
        type=Path,
        metavar="NEW_DIRECTORY",
        help="Keep the replay in a new private directory for matched follow-up probes. "
        "Includes all submitted data. Default removes temporary chats at exit.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--commands",
        action="store_true",
        help="Check drafting, execution, quantity and temporary restrictions",
    )
    mode.add_argument(
        "--public-requests",
        type=Path,
        help="Pass the public AI PC Evals checkout to check advice on 77 prompts",
    )
    mode.add_argument(
        "--crowded",
        choices=("initial", "alternate"),
        help="Vary the order of 14 simultaneous preferences and check for crowding",
    )
    mode.add_argument(
        "--corrections",
        choices=("initial", "alternate"),
        help="Check preference reversals, undo and ambiguous negatives",
    )
    mode.add_argument(
        "--archive",
        type=Path,
        help="Process all four public CSV files once, interleaving preference changes",
    )
    parser.add_argument("--batch-rows", type=int, default=24)

    mode.add_argument(
        "--transfer",
        action="store_true",
        help="Check 24 broad instructions on a new task, an unrelated request, and after reset",
    )

    mode.add_argument(
        "--challenges",
        action="store_true",
        help="Second exception set with corrections, comparisons and partial topic matches",
    )
    mode.add_argument(
        "--exceptions",
        action="store_true",
        help="Probe narrow exceptions, changes of mind, and undo across separate chats",
    )
    mode.add_argument(
        "--mixed",
        action="store_true",
        help="Include competing coding, communication and data habits",
    )
    parser.add_argument("--workspaces", type=int, default=8)
    parser.add_argument("--restart", type=int, default=17)
    parser.add_argument("--cycles", type=int, default=12)
    run(parser.parse_args())
