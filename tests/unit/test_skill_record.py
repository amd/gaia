# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The reviewed-skill fields of ``skill-lock.json`` (#10659).

The fixtures are shared with gaiacpp's ``cpp/tests/test_skill_record.cpp``.
"""

import json
import shutil
from pathlib import Path

import pytest

from gaia.skills.errors import SkillValidationError
from gaia.skills.lock import (
    ACCESS_READ_ONLY,
    KIND_CHANGE,
    KIND_IRREVERSIBLE,
    KIND_READ,
    LOCK_FILENAME,
    SAFETY_PASSED,
    SETUP_DONE,
    LockEntry,
    ReviewedCommand,
    SkillLock,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "skill_record"


def _root(tmp_path: Path, fixture: str = "skill-lock.json") -> Path:
    shutil.copy(FIXTURES / fixture, tmp_path / LOCK_FILENAME)
    return tmp_path


def _write(tmp_path: Path, document: dict) -> Path:
    (tmp_path / LOCK_FILENAME).write_text(json.dumps(document), encoding="utf-8")
    return tmp_path


def _one(entry: dict) -> dict:
    return {
        "schema_version": 1,
        "skills": {"x": {"name": "x", "version": "1", **entry}},
    }


# -- the shared fixture -------------------------------------------------------


def test_reviewed_skill_fields_parse(tmp_path):
    entry = SkillLock.load(_root(tmp_path)).get("acme-tracker")
    assert entry.access == ACCESS_READ_ONLY
    assert entry.setup_state == SETUP_DONE
    assert [c.id for c in entry.commands] == [
        "ticket.list",
        "ticket.comment",
        "ticket.delete",
    ]
    assert [c.kind for c in entry.commands] == [
        KIND_READ,
        KIND_CHANGE,
        KIND_IRREVERSIBLE,
    ]
    comment = entry.command("ticket.comment")
    assert comment.program == "/opt/acme/bin/acme"
    assert comment.subcommand == ["ticket", "comment"]
    assert comment.flags == ["--body"]
    assert comment.template == "Posts this comment on {1}: {--body}"
    assert entry.command("missing") is None
    assert entry.safety.result == SAFETY_PASSED
    assert entry.safety.model == "example-model"
    assert [(g.action, g.all_changes) for g in entry.always_run] == [
        ("ticket.comment", False),
        ("", True),
    ]
    assert entry.file_digests["scripts/list_tickets.py"] == "sha256:3333"
    assert entry.sign_in_files == ["~/.acme/token.json"]


def test_entries_without_review_keep_todays_meaning(tmp_path):
    lock = SkillLock.load(_root(tmp_path))
    for name in ("web-research", "pasted-notes"):
        entry = lock.get(name)
        assert entry.access == ""
        assert entry.commands == [] and entry.always_run == []
        assert entry.safety.result == ""
    assert lock.get("pasted-notes").code_trusted is False


def test_unknown_fields_survive_a_rewrite(tmp_path):
    root = _root(tmp_path)
    SkillLock.load(root).save()
    saved = json.loads((root / LOCK_FILENAME).read_text(encoding="utf-8"))
    assert saved["written_by"] == "a newer GAIA"
    assert saved["skills"]["acme-tracker"]["future_field"] == {"kept": True}


def test_unknown_fields_inside_commands_and_grants_survive(tmp_path):
    doc = _one(
        {
            "access": "read-write",
            "commands": [{"id": "a", "program": "run.py", "kind": "read", "new": 1}],
            "always_run": [{"action": "a", "new": 2}],
            "safety": {"result": "review", "new": 3},
        }
    )
    root = _write(tmp_path, doc)
    SkillLock.load(root).save()
    saved = json.loads((root / LOCK_FILENAME).read_text(encoding="utf-8"))["skills"][
        "x"
    ]
    assert saved["commands"][0]["new"] == 1
    assert saved["always_run"][0]["new"] == 2
    assert saved["safety"]["new"] == 3


def test_round_trip_is_stable(tmp_path):
    root = _root(tmp_path)
    first = SkillLock.load(root)
    first.save()
    second = SkillLock.load(root)
    assert {n: e.to_dict() for n, e in first.entries.items()} == {
        n: e.to_dict() for n, e in second.entries.items()
    }


def test_a_legacy_entry_is_saved_without_review_fields(tmp_path):
    root = _write(tmp_path, _one({}))
    SkillLock.load(root).save()
    saved = json.loads((root / LOCK_FILENAME).read_text(encoding="utf-8"))["skills"][
        "x"
    ]
    for name in (
        "access",
        "commands",
        "setup_state",
        "safety",
        "always_run",
        "file_digests",
        "sign_in_files",
        "made_files",
    ):
        assert name not in saved


def test_a_new_entry_built_in_code_has_no_review():
    entry = LockEntry(name="x", version="1")
    assert entry.access == "" and entry.extra == {}
    assert "safety" not in entry.to_dict()


def test_a_newer_field_named_extra_survives_a_rewrite(tmp_path):
    doc = _one(
        {
            "extra": {"kept": True},
            "commands": [{"id": "a", "program": "run.py", "extra": 1}],
            "safety": {"result": "passed", "extra": [1]},
        }
    )
    root = _write(tmp_path, doc)
    SkillLock.load(root).save()
    saved = json.loads((root / LOCK_FILENAME).read_text(encoding="utf-8"))["skills"][
        "x"
    ]
    assert saved["extra"] == {"kept": True}
    assert saved["commands"][0]["extra"] == 1
    assert saved["safety"]["extra"] == [1]


def test_a_safety_object_holding_only_a_newer_field_is_kept(tmp_path):
    root = _write(tmp_path, _one({"safety": {"future": 0}}))
    SkillLock.load(root).save()
    saved = json.loads((root / LOCK_FILENAME).read_text(encoding="utf-8"))["skills"][
        "x"
    ]
    assert saved["safety"]["future"] == 0


def test_a_skills_root_that_is_a_file_has_no_records(tmp_path):
    (tmp_path / "skills").write_text("", encoding="utf-8")
    assert SkillLock.load(tmp_path / "skills").entries == {}


def test_reading_a_missing_lock_creates_nothing(tmp_path):
    assert SkillLock.load(tmp_path / "skills").entries == {}
    assert not (tmp_path / "skills").exists()


def test_a_lock_path_that_is_a_folder_is_refused(tmp_path):
    (tmp_path / LOCK_FILENAME).mkdir()
    with pytest.raises(SkillValidationError, match="not readable"):
        SkillLock.load(tmp_path)


# -- refusals: a bad record fails loudly, naming the field ---------------------


@pytest.mark.parametrize(
    "fixture, fragment",
    [
        ("bad-access.json", "'access' is 'read-mostly'"),
        ("bad-command-path.json", "may not step outside the skill folder"),
        ("bad-schema.json", "schema v2"),
    ],
)
def test_shared_bad_fixtures_are_refused(tmp_path, fixture, fragment):
    with pytest.raises(SkillValidationError, match=fragment.replace("(", r"\(")):
        SkillLock.load(_root(tmp_path, fixture))


CASES = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))


def _case_root(tmp_path: Path, case: dict) -> Path:
    if "text" in case:
        (tmp_path / LOCK_FILENAME).write_text(case["text"], encoding="utf-8")
        return tmp_path
    doc = case["document"] if "document" in case else _one(case["entry"])
    return _write(tmp_path, doc)


def _case_id(case: dict) -> str:
    return json.dumps(case.get("entry", case.get("document", case.get("text"))))


@pytest.mark.parametrize(
    "case",
    CASES["refused"],
    ids=_case_id,
)
def test_shared_refused_cases(tmp_path, case):
    with pytest.raises(SkillValidationError) as caught:
        SkillLock.load(_case_root(tmp_path, case))
    assert case["error"] in str(caught.value)
    assert LOCK_FILENAME in str(caught.value)


@pytest.mark.parametrize(
    "case",
    CASES["accepted"],
    ids=_case_id,
)
def test_shared_accepted_cases(tmp_path, case):
    lock = SkillLock.load(_case_root(tmp_path, case))
    expect = case.get("expect", {})
    if not expect:
        return
    entry = lock.get("x")
    for key in ("source", "code_trusted", "captured", "access"):
        if key in expect:
            assert getattr(entry, key) == expect[key], key
    for key in ("kind", "program"):
        if key in expect:
            assert getattr(entry.commands[0], key) == expect[key], key


def test_command_digest_matches_gaiacpp():
    """cpp/tests/test_skill_gate.cpp pins the same value for the same command."""
    command = ReviewedCommand(
        id="tickets.comment",
        program="scripts/add_comment.py",
        kind=KIND_CHANGE,
        template="Posts this comment on {1}: {--body}",
        flags=["--body"],
        subcommand=["a", "b"],
    )
    assert command.digest() == (
        "sha256:f3f0675f9a37a6e8e8948fa2bfd910227659d7651aacc4acc01b2dcff2fbbf8b"
    )
    command.switches = ["--json", "--quiet"]
    assert command.digest() == (
        "sha256:1a8ae9c5f3b3bc3ecd2a013f359d18be5280dd927971470c0b689c575a3a783e"
    )


def test_command_digest_changes_with_any_reviewed_part():
    base = ReviewedCommand(id="a", program="p", flags=["--x"])
    variants = [
        ReviewedCommand(id="b", program="p", flags=["--x"]),
        ReviewedCommand(id="a", program="q", flags=["--x"]),
        ReviewedCommand(id="a", program="p", flags=["--x", "--y"]),
        ReviewedCommand(id="a", program="p", flags=["--x"], kind=KIND_READ),
        ReviewedCommand(id="a", program="p", flags=["--x"], template="t"),
        ReviewedCommand(id="a", program="p", flags=["--x"], program_sha256="sha256:1"),
        ReviewedCommand(id="a", program="p", flags=["--x"], subcommand=["s"]),
        ReviewedCommand(id="a", program="p", flags=["--x"], switches=["--s"]),
    ]
    assert len({base.digest(), *(v.digest() for v in variants)}) == len(variants) + 1
    assert (
        ReviewedCommand(id="a", program="p", flags=["--x"], label="new").digest()
        == base.digest()
    )
