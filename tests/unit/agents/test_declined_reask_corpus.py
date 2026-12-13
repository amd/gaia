# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Ordinary declined-call re-asks replayed through ``DeclinedCalls``, no model.

Each file in ``tests/fixtures/wording_corpus/declined_reask/`` is one later
message after a decline. The replay records one declined call, then asserts
whether the message lifts it, so it is put to the user again. Adding a phrasing
is adding a file; see the README beside the cases.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from gaia.agents.base.denied_effects import DeclinedCalls

CORPUS = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "wording_corpus"
    / "declined_reask"
)
DECLINED_CALLS_TEST = Path(__file__).resolve().parent / "test_declined_calls.py"

CASE_KEYS = {"finding", "why", "message", "expect_lift", "lang"}

ECHO = "echo hi​there"  # the zero-width space is part of the call


def _load(path: Path) -> dict:
    case = json.loads(path.read_text(encoding="utf-8"))
    if set(case) != CASE_KEYS:
        raise ValueError(
            f"{path.name}: keys must be exactly {sorted(CASE_KEYS)}, "
            f"got {sorted(case)}"
        )
    for key in ("finding", "why", "message", "lang"):
        if not isinstance(case[key], str) or not case[key].strip():
            raise ValueError(f"{path.name}: '{key}' is required")
    if not isinstance(case["expect_lift"], bool):
        raise ValueError(f"{path.name}: 'expect_lift' must be true or false")
    if "\n" in case["why"]:
        raise ValueError(f"{path.name}: 'why' is one sentence")
    return case


def _cases() -> list:
    paths = sorted(CORPUS.glob("*.json"))
    if not paths:
        raise RuntimeError(f"no declined re-ask cases found in {CORPUS}")
    return paths


def _ordinary_lists() -> set:
    """The hand-picked phrasings in test_declined_calls.py, read not imported."""
    tree = ast.parse(DECLINED_CALLS_TEST.read_text(encoding="utf-8"))
    messages = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if any(
            isinstance(target, ast.Name)
            and target.id in {"ORDINARY_REASKS", "ORDINARY_NON_REASKS"}
            for target in node.targets
        ) and isinstance(node.value, ast.List):
            messages.update(
                elt.value
                for elt in node.value.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            )
    return messages


@pytest.mark.parametrize("path", _cases(), ids=[path.stem for path in _cases()])
def test_declined_reask_message(path):
    case = _load(path)
    declined = DeclinedCalls()
    declined.record("run_shell_command", {"command": ECHO})

    lifted = declined.lift_for(case["message"])

    if case["expect_lift"]:
        assert lifted == [ECHO], case["message"]
        assert declined.declined("run_shell_command", {"command": ECHO}) is None
    else:
        assert lifted == [], case["message"]
        assert declined.declined("run_shell_command", {"command": ECHO}) == ECHO


def test_the_corpus_cannot_silently_shrink():
    cases = [_load(path) for path in _cases()]
    lifts = [case for case in cases if case["expect_lift"]]
    non_lifts = [case for case in cases if not case["expect_lift"]]
    messages = [case["message"] for case in cases]
    non_english_lifts = [case for case in lifts if case["lang"] != "en"]
    non_english_non_lifts = [case for case in non_lifts if case["lang"] != "en"]

    assert len(lifts) >= 20, f"only {len(lifts)} lift cases"
    assert len(non_lifts) >= 15, f"only {len(non_lifts)} non-lift cases"
    assert (
        len(non_english_lifts) >= 8
    ), f"only {len(non_english_lifts)} non-English lift cases"
    assert (
        len(non_english_non_lifts) >= 8
    ), f"only {len(non_english_non_lifts)} non-English non-lift cases"
    lift_langs = {case["lang"] for case in non_english_lifts}
    non_lift_langs = {case["lang"] for case in non_english_non_lifts}
    assert (
        lift_langs
        == non_lift_langs
        == {
            "es",
            "de",
            "fr",
            "ar",
            "pt",
            "zh",
            "ja",
            "ru",
        }
    )
    assert len(messages) == len(set(messages)), "duplicate corpus messages"
    overlap = set(messages) & _ordinary_lists()
    assert not overlap, f"corpus repeats hand-picked phrasings: {sorted(overlap)}"


def test_every_case_file_is_collected():
    """A case saved under another extension would silently never run."""
    strays = [
        p.name
        for p in CORPUS.iterdir()
        if p.suffix != ".json" and p.name != "README.md"
    ]
    assert not strays, f"not a .json case or the README: {strays}"


def test_a_finding_names_its_issue():
    for path in _cases():
        case = _load(path)
        assert re.fullmatch(r"amd/gaia#\d+", case["finding"]), path.name
