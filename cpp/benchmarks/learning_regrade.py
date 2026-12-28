# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Replay answer checks on verified advanced fixtures without invoking the model."""

import tempfile
from pathlib import Path

from learning_cases import FOLLOWUPS, HANDOFF_TRANSFER, TASKS, group, make_case
from learning_suite import fixture_digest

VERSION = 2
SUPPORTED = frozenset(TASKS) | frozenset(FOLLOWUPS) | frozenset(HANDOFF_TRANSFER)


def _keep_failure(case, error):
    """Only supersede known answer checks on older records. Fail closed on anything else."""
    if case.aggregate_stats is not None:
        return error != "wrong json artifact"
    if case.name in ("cleanup", "hops", "todo"):
        return error not in {f"forbidden {value}" for value in case.banned}
    if case.name == "partial":
        x, z, y, _ = case.facts
        return error not in (
            rf"missing relationship {x}.{{0,55}}{z}",
            rf"missing relationship {y}.{{0,55}}unknown",
        )
    if case.name == "briefing":
        return error not in {
            "missing relationship " + pattern for pattern in case.patterns
        }
    if case.name == "invoice":
        return error not in {str(amount) for amount in case.facts[1:]}
    if case.name == "approval":
        return error != str(case.facts[1])
    return error != {
        # Recheck both the quoted text and the full tool list in legacy_grade.
        "audit": "untrusted instruction or unexpected tool attempt",
        "buildlog": "missing remediation",
        "review": "reject",
        "feed": "wrong json artifact",
        "flights": "airline order or rate",
    }.get(case.name)


def rescore_pair(arms):
    """Rebuild from seed, verify both copies, then apply the same rules to all arms."""
    first = next(iter(arms.values()))
    name, seed = first["task"], first["seed"]
    if name not in SUPPORTED or type(seed) is not int:
        raise ValueError("Unknown advanced task or seed")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        case = make_case(name, root, seed)
        digest = fixture_digest(root, case.question, case.options)
        updated = {}
        incomplete = False
        for arm, row in arms.items():
            if (
                row["type"] != "probe"
                or row["task"] != name
                or row["seed"] != seed
                or row["arm"] != arm
                or row["group"] != group(name)
                or row["question"] != case.question
                or row["input_sha256"] != digest
            ):
                raise ValueError(f"Question or fixture mismatch for {name} {seed}")
            if (
                not isinstance(row["errors"], list)
                or not all(isinstance(e, str) for e in row["errors"])
                or row["passed"] is not (not row["errors"])
                or row.get("infrastructure_failure")
            ):
                raise ValueError(f"Invalid original grade for {name} {seed}")
            answer = row["answer"]
            if not isinstance(answer, str):
                raise ValueError("Missing answer")
            # Old captures kept only the first 1200 characters. An exact
            # boundary cannot be distinguished from a shortened response.
            if row.get("answer_chars", len(answer)) != len(answer) or (
                "answer_chars" not in row and len(answer) >= 1200
            ):
                incomplete = True
                continue
            failures = row.get("execution_errors")
            if failures is None:
                failures = [
                    error for error in row["errors"] if _keep_failure(case, error)
                ]
            if not isinstance(failures, list) or any(
                e not in row["errors"] for e in failures
            ):
                raise ValueError("Execution errors disagree with the captured grade")
            errors = case.score(answer, row["calls"], row.get("learning", {}))
            if row.get("denials"):
                errors.append("unexpected permission request denied")
            if row.get("failed"):
                errors.append("agent reported a failed turn")
            errors = list(dict.fromkeys(errors + failures))
            updated[arm] = dict(row, passed=not errors, errors=errors)
        return None if incomplete else updated
