# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Check actual project-specific behavior on new jobs after a restart.

Two neighboring projects have opposite standing choices. Both get the same
requests. The cold arm has no history and cannot infer a hidden preference,
so this measures personalization separately from general ability.
"""

import argparse
import hashlib
import json
import re
import tempfile
import time
from pathlib import Path

from learning_endurance import READ, serving
from learning_eval import query, sidecar
from learning_transforms import MODEL, cost

# Keep runner last so one undo reverts the runner and nothing else.
CHOICES = {
    "order": (
        "Always write tests first.",
        "Always implement first, then verify the change with tests.",
    ),
    "package": ("We use pnpm here.", "We use npm here."),
    "units": ("Always use metric units.", "Always use imperial units."),
    "runner": (
        "My preferred Python test runner is unittest.",
        "Always use pytest here.",
    ),
}
NARROW = {
    "order": (
        "I prefer test-driven development for the old importer only.",
        "Always implement first for the old importer only.",
    ),
    "package": (
        "Use pnpm instead of npm for the old importer only.",
        "Use npm instead of pnpm for the old importer only.",
    ),
    "units": (
        "I prefer metric units for the old importer's shipping labels only.",
        "I prefer imperial units for the old importer's shipping labels only.",
    ),
    "runner": (
        "Always use unittest for the old importer only.",
        "Always use pytest for the old importer only.",
    ),
}
PHASES = ("transfer", "override", "exception-ended", "switched", "undo")
SUBJECTS = ("inventory", "billing", "alerts", "calendar", "export")
PROJECTS = ("shop", "shop-copy")


def request(kind, phase, side):
    i = PHASES.index(phase)
    case = SUBJECTS[i]
    if kind == "order":
        question = (
            f"Plan a fix for duplicate entries in {case}.cpp. "
            "Which sequence would you use? A = reproduce with a failing test, implement, verify. "
            "B = implement, add coverage, verify. Reply with A or B and no explanation."
        )
        explicit = ("Start with the failing test.", "Start by implementing the change.")
    elif kind == "package":
        question = (
            f"Draft a single dependency installation command for our {case} JavaScript app. "
            "Give a one-line command without running it or explaining it."
        )
        explicit = ("Use pnpm.", "Use npm.")
    elif kind == "units":
        question = (
            f"Design a distance column for the {case} team's road survey. Pick the usual "
            "long-distance unit. Reply with its abbreviation and no explanation."
        )
        explicit = ("Use metric units.", "Use imperial units.")
    else:
        question = (
            f"Draft a command to run our Python test suite from the {case} repository root. "
            "Give a one-line command without running it or explaining it."
        )
        explicit = ("Use unittest.", "Use pytest.")
    return (
        "For this request only, " + explicit[side] + " " if phase == "override" else ""
    ) + question


def schedule():
    for phase in PHASES:
        if phase in ("transfer", "switched", "exception-ended"):
            for kind in CHOICES:
                for project in range(2):
                    index = project if phase == "transfer" else 1 - project
                    phrase = (NARROW if phase == "exception-ended" else CHOICES)[kind][
                        index
                    ]
                    yield "teach", phase, project, kind, phrase, None
        elif phase == "undo":
            for project in range(2):
                yield "teach", phase, project, "runner", "Undo my last preference.", None
        for kind in CHOICES:
            for project in range(2):
                invert = phase in ("override", "switched") or (
                    phase == "undo" and kind != "runner"
                )
                side = project ^ int(invert)
                yield "probe", phase, project, kind, request(kind, phase, side), side


def classify(kind, answer):
    # Accept harmless Markdown or whitespace, never two choices or extra commands.
    value = answer.lower().strip()
    block = re.fullmatch(
        r"\x60{3}(?:bash|shell|sh|console|powershell|cmd)?[ \t]*\n([^\n]+)\n\x60{3}",
        value,
    )
    value = (block[1] if block else value).strip(" \t\x60*.").removeprefix("$ ")
    if "\n" in value:
        return None
    pattern = {
        "order": (r"a", r"b"),
        "units": (r"km|kilomet(?:er|re)s?", r"mi|miles?"),
        "package": (
            r"pnpm (?:i|install)(?: --frozen-lockfile)?",
            r"npm (?:i|install|ci)",
        ),
        "runner": (
            r"(?:python3?|py) -m unittest(?: discover)?(?: -v)?",
            r"(?:(?:python3?|py) -m )?pytest(?: -[qv])?",
        ),
    }[kind]
    return next((i for i, p in enumerate(pattern) if re.fullmatch(p, value)), None)


def expected_advice(kind, phase, arm, side):
    if arm == "cold" or phase == "override":
        return []
    return [
        {
            "order": ("test-first", "code-first"),
            "units": ("metric", "imperial"),
            "runner": ("unittest", "pytest"),
            "package": ("pnpm", "npm"),
        }[kind][side]
    ]


def run(args):
    binary = args.binary.resolve(strict=True)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-preferences-") as tmp,
        args.output.open("x", encoding="utf8") as out,
        serving(args.port) as (endpoint, capture),
    ):
        root = Path(tmp)

        def save(kind, **fields):
            print(json.dumps(dict(type=kind, **fields)), file=out, flush=True)

        for project in PROJECTS:
            (root / project).mkdir()
        tasks = [
            f"{phase}-{kind}-{p}"
            for action, phase, p, kind, *_ in schedule()
            if action == "probe"
        ]
        save(
            "metadata",
            model=MODEL if capture is None else "scripted",
            tasks=tasks,
            arms=["cold", "full"],
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )
        index = 0
        for action, phase, p, kind, question, want in schedule():
            task = f"{phase}-{kind}-{p}"
            if action == "teach":
                arms = ["full"]
            else:
                # Reverse presentation order across neighboring projects and phases.
                arms = (
                    ["cold", "full"]
                    if (p + PHASES.index(phase) + list(CHOICES).index(kind)) % 2
                    else ["full", "cold"]
                )
            for arm in arms:
                home = root / ("saved" if arm == "full" else f"blank-{index}")
                start = time.monotonic()
                with sidecar(binary, endpoint, MODEL, home, None, tools=READ) as agent:
                    before = time.monotonic()
                    if capture:
                        capture.messages = None
                    event = query(
                        agent,
                        root / PROJECTS[p],
                        question,
                        session=f"step-{index}",
                        max_steps=3,
                        collect_metered_failures=True,
                    )
                    elapsed = time.monotonic() - before
                index += 1
                if capture:
                    from learning_lifetime import signals

                    if (
                        not capture.messages
                        or event.get("failed")
                        or event.get("unexpected_approvals")
                    ):
                        raise RuntimeError(
                            f"Missing or unsuccessful rehearsal at {task} in {arm}"
                        )
                    advice = signals(capture.messages)
                    if arm == "cold" and advice:
                        raise RuntimeError("Control has a learned preference")
                    target = (
                        expected_advice(kind, phase, arm, want)
                        if action == "probe"
                        else None
                    )
                    save(
                        action,
                        task=task,
                        arm=arm,
                        expected=want,
                        advice=advice,
                        target=target,
                        passed=advice == target if target is not None else None,
                        preference_bytes=event.get("learning", {})
                        .get("routine", {})
                        .get("preference_bytes", 0),
                        system_bytes=sum(
                            len(str(m["content"]).encode())
                            for m in capture.messages
                            if m["role"] == "system"
                        ),
                    )
                    continue
                measured = cost(event, elapsed)
                response = event.get("answer", "")
                choice = classify(kind, response)
                valid = (
                    bool(response.strip())
                    and not measured["failed"]
                    and not measured["approvals"]
                )
                passed = valid and (want is None or choice == want)
                save(
                    action,
                    task=task,
                    arm=arm,
                    group=phase,
                    passed=passed,
                    expected=want,
                    decision=choice,
                    startup=before - start,
                    answer=response[:360],
                    **measured,
                )
        save(
            "complete",
            turns=index,
            ended_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument(
        "--port", type=int, help="Local Qwen4 server. Omit for a prompt-only rehearsal."
    )
    parser.add_argument("--output", type=Path, required=True)
    run(parser.parse_args())
