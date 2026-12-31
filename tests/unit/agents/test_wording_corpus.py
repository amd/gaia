# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Shared ordinary-wording corpus for small agent checks, with no model.

Each JSON file under ``tests/fixtures/wording_corpus/`` pins one wording
surface. Cases include ordinary English phrasings, non-English messages and
unrelated text that must not trigger the check. Adding a phrasing is a data
change, not a new test.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from gaia.agents.base.completion import save_obligations
from gaia.agents.base.memory import declined_details, fact_to_keep
from gaia.agents.base.skill_suggester import asks_about_a_topic

CORPUS_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "wording_corpus"
FILES = {
    "fact_to_keep": CORPUS_DIR / "memory_fact_to_keep.json",
    "declined_detail": CORPUS_DIR / "memory_declined_detail.json",
    "topic_question": CORPUS_DIR / "skill_topic_question.json",
    "save_obligations": CORPUS_DIR / "save_file_type_before_file.json",
}
TOP_KEYS = {"finding", "kind", "cases"}
COMMON_CASE_KEYS = {"id", "lang", "message"}


def _load(kind: str) -> dict:
    path = FILES[kind]
    data = json.loads(path.read_text(encoding="utf-8"))
    if set(data) != TOP_KEYS:
        raise ValueError(f"{path.name}: top-level keys must be {sorted(TOP_KEYS)}")
    if data["kind"] != kind:
        raise ValueError(f"{path.name}: expected kind {kind!r}, got {data['kind']!r}")
    if not re.fullmatch(r"amd/gaia#\d+", data["finding"]):
        raise ValueError(f"{path.name}: finding must name an issue")
    if not isinstance(data["cases"], list) or not data["cases"]:
        raise ValueError(f"{path.name}: cases must be a non-empty list")
    return data


def _all_cases():
    cases = []
    for kind in FILES:
        data = _load(kind)
        for index, case in enumerate(data["cases"]):
            if not isinstance(case, dict):
                raise ValueError(f"{kind}[{index}] must be an object")
            missing = COMMON_CASE_KEYS - set(case)
            if missing:
                raise ValueError(f"{kind}[{index}] missing {sorted(missing)}")
            for key in ("id", "lang", "message"):
                if not isinstance(case[key], str) or not case[key].strip():
                    raise ValueError(f"{kind}[{index}].{key} must be non-empty")
            cases.append((kind, case))
    return cases


CASES = _all_cases()


@pytest.mark.parametrize(
    ("kind", "case"),
    CASES,
    ids=[f"{kind}:{case['id']}" for kind, case in CASES],
)
def test_wording_corpus_case(kind, case):
    message = case["message"]

    optional_keys = {"note", "note_kind"}

    if kind == "fact_to_keep":
        assert set(case) <= COMMON_CASE_KEYS | {"expected"} | optional_keys
        assert fact_to_keep(message) == case["expected"]

    elif kind == "declined_detail":
        assert set(case) <= COMMON_CASE_KEYS | {"expected_details"} | optional_keys
        assert declined_details(message) == case["expected_details"]

    elif kind == "topic_question":
        assert set(case) <= COMMON_CASE_KEYS | {"expected_topic"} | optional_keys
        assert asks_about_a_topic(message) is case["expected_topic"]

    elif kind == "save_obligations":
        assert (
            set(case)
            <= COMMON_CASE_KEYS
            | {
                "expected_paths",
                "expected_requested",
            }
            | optional_keys
        )
        paths, requested = save_obligations(message)
        assert paths == case["expected_paths"]
        assert requested is case["expected_requested"]

    else:  # pragma: no cover - guarded by FILES
        raise AssertionError(f"unknown corpus kind: {kind}")


def _is_positive(kind: str, case: dict) -> bool:
    if kind == "fact_to_keep":
        return bool(case["expected"])
    if kind == "declined_detail":
        return bool(case["expected_details"])
    if kind == "topic_question":
        return case["expected_topic"] is True
    if kind == "save_obligations":
        return case["expected_requested"] is True or bool(case["expected_paths"])
    raise AssertionError(f"unknown corpus kind: {kind}")


def test_corpus_cannot_silently_shrink_or_duplicate():
    by_kind = {kind: _load(kind)["cases"] for kind in FILES}

    for kind, cases in by_kind.items():
        assert len(cases) >= 15, f"{kind} has only {len(cases)} cases"
        positives = [case for case in cases if _is_positive(kind, case)]
        negatives = [case for case in cases if not _is_positive(kind, case)]
        assert len(positives) >= 4, f"{kind} needs positive trigger coverage"
        assert len(negatives) >= 4, f"{kind} needs non-trigger coverage"

        non_english = [case for case in cases if case["lang"] != "en"]
        assert len(non_english) >= 5, f"{kind} needs non-English coverage"
        assert (
            len({case["lang"] for case in non_english}) >= 5
        ), f"{kind} needs language diversity"
        for case in cases:
            note = case.get("note")
            note_kind = case.get("note_kind")
            if note is not None or note_kind is not None:
                assert (
                    isinstance(note, str) and note.strip()
                ), f"{kind}:{case['id']} note must be non-empty"
                assert note_kind in {
                    "supported",
                    "boundary",
                    "known_gap",
                }, f"{kind}:{case['id']} has invalid note_kind {note_kind!r}"
        for case in non_english:
            assert isinstance(case.get("note"), str) and case["note"].strip(), (
                f"{kind}:{case['id']} must state whether it is supported, an "
                "intentional boundary, or a known gap"
            )
            if _is_positive(kind, case):
                assert case.get("note_kind") == "supported", (
                    f"{kind}:{case['id']} positive non-English coverage needs "
                    "note_kind=supported"
                )
            else:
                assert case.get("note_kind") in {"boundary", "known_gap"}, (
                    f"{kind}:{case['id']} negative non-English coverage needs "
                    "note_kind=boundary or known_gap"
                )

        ids = [case["id"] for case in cases]
        assert len(ids) == len(set(ids)), f"duplicate ids in {kind}"
        messages = [case["message"] for case in cases]
        assert len(messages) == len(set(messages)), f"duplicate messages in {kind}"


def test_every_corpus_file_is_registered():
    on_disk = {path.name for path in CORPUS_DIR.glob("*.json")}
    registered = {path.name for path in FILES.values()}
    assert on_disk == registered
