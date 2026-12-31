# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Replacing a skill's files keeps the old copy whole, wherever it goes wrong."""

import pytest

from gaia.skills import install as install_mod
from gaia.skills.install import STAGING_DIRNAME, SkillInstallError, replacing

OLD = {"SKILL.md": "old", "assets/a.txt": "a", "scripts/run.py": "r"}


@pytest.fixture
def skill(tmp_path):
    root = tmp_path / "tracker"
    for name, text in OLD.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


def _held(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
        for p in folder.rglob("*")
        if p.is_file()
    }


def _fail_on(monkeypatch, wrong):
    real = install_mod.replace_retrying

    def move(source, target):
        error = wrong(source, target)
        if error is not None:
            raise error
        real(source, target)

    monkeypatch.setattr(install_mod, "replace_retrying", move)


def test_a_replacement_that_works_leaves_only_the_new_files(skill):
    with replacing(skill):
        (skill / "SKILL.md").write_text("new", encoding="utf-8")
    assert _held(skill) == {"SKILL.md": "new"}
    assert not any((skill.parent / STAGING_DIRNAME).iterdir())


@pytest.mark.parametrize("error", [KeyboardInterrupt(), PermissionError(13, "in use")])
def test_stopped_while_moving_the_old_files_aside(skill, monkeypatch, error):
    once = [error]
    _fail_on(
        monkeypatch,
        lambda source, _: once.pop() if source.name == "scripts" and once else None,
    )
    with pytest.raises((KeyboardInterrupt, SkillInstallError)) as said:
        with replacing(skill):
            raise AssertionError("nothing may be written yet")
    assert _held(skill) == OLD
    if isinstance(error, OSError):
        assert "then try again" in str(said.value)
        assert "is kept at" not in str(said.value)


def test_a_failure_after_the_new_files_puts_the_old_ones_back(skill):
    with pytest.raises(RuntimeError, match="disk full"):
        with replacing(skill):
            (skill / "SKILL.md").write_text("new", encoding="utf-8")
            (skill / "README.md").write_text("new", encoding="utf-8")
            raise RuntimeError("disk full")
    assert _held(skill) == OLD


def test_a_new_file_in_use_never_costs_the_old_copy(skill, monkeypatch):
    _fail_on(
        monkeypatch,
        lambda source, _: (
            PermissionError(13, "in use") if source.name == "README.md" else None
        ),
    )
    with pytest.raises(SkillInstallError, match="disk full.*is kept at") as said:
        with replacing(skill):
            (skill / "SKILL.md").write_text("new", encoding="utf-8")
            (skill / "README.md").write_text("new", encoding="utf-8")
            raise RuntimeError("disk full")
    (kept,) = (skill.parent / STAGING_DIRNAME).glob("*/replaced")
    assert str(kept) in str(said.value)
    assert _held(kept) == OLD


def test_an_undo_that_fails_says_where_the_rest_is_kept(skill, monkeypatch):
    stuck = []

    def wrong(source, target):
        if source.name == "scripts":
            stuck.append(source)
        return PermissionError(13, "in use") if stuck else None

    _fail_on(monkeypatch, wrong)
    with pytest.raises(SkillInstallError) as said:
        with replacing(skill):
            raise AssertionError("nothing may be written yet")
    (kept,) = (skill.parent / STAGING_DIRNAME).glob("*/replaced")
    assert str(said.value).count(f"is kept at {kept}") == 1
    assert {**_held(skill), **_held(kept)} == OLD
