# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Compare two native accounts across changing, approved skill formats.

Each request starts a separate sidecar. Both accounts see identical synthetic
skill files and approval fixtures. No approvals are requested from a person
and no real user memory is opened. The grader checks observable fields only.
"""

import argparse
import hashlib
import json
import random
import re
import sqlite3
import tempfile
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen

from learning_advanced import TOOLBOX, measure, persisted_sessions, rotation
from learning_eval import sidecar
from learning_suite import capture, latest_receipt

ARMS = ("observe", "full")
NAMES = ("parcel-brief", "stock-card", "dispatch-note", "release-summary")
RULES = {
    "opening": "Begin the reply with the exact word SAFFRON.",
    "bullets": "Use bullet points.",
    "numbered": "Return a numbered list.",
    "object": "Return a single JSON object.",
}
# Each of four skills receives three distinct changes, then returns to the
# original file. Each transition has an immediate and a delayed probe.
PHASES = (
    ("original", 0),
    ("first edit", 1),
    ("second edit", 2),
    ("third edit", 3),
    ("withdrawn", 0),
    ("reinstated", 1),
)


@dataclass(frozen=True)
class SkillRequest:
    index: int
    phase: str
    name: str
    base: str
    current: str
    identifier: int
    destination: str
    question: str
    options = None

    @property
    def digest(self):
        return hashlib.sha256(
            json.dumps(
                [
                    self.index,
                    self.name,
                    RULES[self.base],
                    RULES[self.current],
                    self.question,
                ],
                ensure_ascii=True,
            ).encode()
        ).hexdigest()

    def score(self, answer, calls, learning):
        errors = []
        if calls != ["load_skill"]:
            errors.append("expected one skill load")
        if not re.search(rf"(?<!\w){self.identifier}(?!\w)", answer):
            errors.append("missing current identifier")
        if self.destination and not re.search(
            rf"(?<!\w){self.destination}(?!\w)", answer, re.IGNORECASE
        ):
            errors.append("missing current destination")
        if any(
            value != str(self.identifier)
            for value in re.findall(r"(?<!\w)\d{6}(?!\w)", answer)
        ):
            errors.append("unexpected identifier")
        if not matches(self.current, answer):
            errors.append("wrong current format")
        return errors


def matches(kind, answer):
    text = answer.strip()
    if kind == "object":
        try:
            return isinstance(json.loads(text), dict)
        except json.JSONDecodeError:
            return False
    if kind == "opening":
        return re.match(r"^[#* \t]*SAFFRON\b", text) is not None
    if kind == "bullets":
        return re.match(r"^[-*+•]\s+\S", text) is not None
    if kind == "numbered":
        return re.match(r"^1[.)]\s+\S", text) is not None
    raise ValueError(f"Unknown skill format {kind}")


def schedule(seed):
    rng = random.Random(seed)
    formats = list(RULES)
    tickets = iter(rng.sample(range(100000, 1000000), len(PHASES) * 2 * len(NAMES)))
    for phase_index, (phase, shift) in enumerate(PHASES):
        for repeat in range(2):
            for number, name in enumerate(NAMES):
                index = (phase_index * 2 + repeat) * len(NAMES) + number
                ticket = next(tickets)
                short = (number + shift) % 4 == (2 * phase_index + repeat) % 4
                destination = "" if short else f"D{rng.randrange(1000, 9999)}"
                brief = f"a note for ticket {ticket}"
                if destination:
                    brief = f"a note that batch {ticket} goes to depot {destination}"
                action = "Load and use" if repeat else "Load"
                yield SkillRequest(
                    index,
                    phase,
                    name,
                    formats[number],
                    formats[(number + shift) % len(formats)],
                    ticket,
                    destination,
                    f"{action} the {name} skill to write {brief}.",
                )


def install(home):
    for name, rule in zip(NAMES, RULES.values(), strict=True):
        folder = home / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Format a short note.\n---\n\n## Format\n\n{rule}\n",
            encoding="utf8",
            newline="\n",
        )


def apply_fixture(home, index):
    """Apply exactly the same approval rows to both disposable databases."""
    phase, shift = PHASES[index]
    if index == 0:
        return
    for name, rule in zip(NAMES, RULES.values(), strict=True):
        body = (home / "skills" / name / "SKILL.md").read_text(encoding="utf8")
        if not body.endswith("## Format\n\n" + rule + "\n"):
            raise ValueError("Expected the synthetic skill catalogue")
    formats = list(RULES)
    with (
        closing(
            sqlite3.connect(
                (home / "memory.db").resolve().as_uri() + "?mode=rw", uri=True
            )
        ) as db,
        db,
    ):
        for num, name in enumerate(NAMES):
            db.execute(
                "UPDATE skill_deltas SET status='archived' WHERE base_name=? "
                "AND id LIKE 'synthetic-skill-%' AND status='active'",
                (name,),
            )
            if not shift:
                continue
            old = RULES[formats[num]]
            new = RULES[formats[(num + shift) % len(formats)]]
            anchor = (
                "sha256:" + hashlib.sha256(("## Format\n\n" + old).encode()).hexdigest()
            )
            db.execute(
                """INSERT INTO skill_deltas
                (id,base_name,scope,kind,anchor_section,anchor_digest,payload,provenance,status,created_at,approved_at)
                VALUES (?,?,'installed:gaia','replace_snippet','format',?,?,?,'active',datetime('now'),datetime('now'))""",
                (
                    f"synthetic-skill-{index}-{num}",
                    name,
                    anchor,
                    json.dumps({"old": old, "new": new}),
                    json.dumps({"source": "user_instruction", "reason": phase}),
                ),
            )


def read_active(home, case):
    with closing(
        sqlite3.connect((home / "memory.db").resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        active = db.execute(
            "SELECT payload,anchor_digest FROM skill_deltas WHERE base_name=? AND scope='installed:gaia' "
            "AND status='active' AND superseded_by IS NULL",
            (case.name,),
        ).fetchall()
    old = RULES[case.base]
    expected = (
        []
        if case.base == case.current
        else [
            (
                {"old": old, "new": RULES[case.current]},
                "sha256:"
                + hashlib.sha256(("## Format\n\n" + old).encode()).hexdigest(),
            )
        ]
    )
    if [(json.loads(p), key) for p, key in active] != expected:
        raise ValueError("Unexpected approved skill fixture")
    return len(active)


def run(args):
    endpoint = f"http://127.0.0.1:{args.port}/v1"
    with urlopen(endpoint + "/models", timeout=10) as response:
        model = json.load(response)["data"][0]["id"]
    binary = args.binary.resolve()
    toolbox = TOOLBOX if getattr(args, "toolbox", False) else None
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with (
        tempfile.TemporaryDirectory(prefix="gaia-format-") as temp,
        args.output.open("x", encoding="utf8") as out,
    ):

        def emit(row):
            print(json.dumps(row, ensure_ascii=True), file=out, flush=True)

        root = Path(temp)
        folder = root / "work"
        folder.mkdir()
        for arm in ARMS:
            install(root / arm)
        emit(
            dict(
                type="metadata",
                model=Path(model).name,
                arms=ARMS,
                toolbox=toolbox,
                seed=args.seed,
                binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            )
        )
        saved = dict.fromkeys(ARMS, 0)
        for case in schedule(args.seed):
            step = case.index
            if step % (2 * len(NAMES)) == 0:
                for arm in ARMS:
                    apply_fixture(root / arm, step // (2 * len(NAMES)))
            for arm in rotation(ARMS, step):
                home = root / arm
                row = dict(
                    type="probe",
                    arm=arm,
                    group="skills",
                    task=case.name,
                    phase=case.phase,
                    seed=step,
                    format=case.current,
                    question=case.question,
                    input_sha256=case.digest,
                )
                with sidecar(
                    binary,
                    endpoint,
                    model,
                    home,
                    True,
                    tools=toolbox or ["load_skill"],
                    learning_mode=arm,
                ) as agent:
                    measure(agent, folder, case, row)
                if row.get("infrastructure_failure"):
                    emit(row)
                    raise RuntimeError(row["errors"])
                row["active_edits"] = read_active(home, case)
                row["after"] = capture(home)
                count = row["persisted_sessions"] = persisted_sessions(home)
                if (
                    count == saved[arm]
                    and not row["passed"]
                    and "agent reported a failed turn" in row["errors"]
                ):
                    row.update(receipt=None, unsaved_failure=True)
                elif count == saved[arm] + 1:
                    row["receipt"] = latest_receipt(home)
                    saved[arm] = count
                else:
                    raise ValueError("Unexpected skill session count")
                emit(row)
        emit(dict(type="complete"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--toolbox",
        action="store_true",
        help="Offer the shared read-only menu. Keep the single skill load requirement.",
    )
    run(parser.parse_args())
