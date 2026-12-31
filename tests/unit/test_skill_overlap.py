# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""An added skill is used over GAIA's own only once the person says so."""

import pytest

from gaia.skills.errors import SkillNotFoundError, SkillValidationError
from gaia.skills.lock import LockEntry, SkillLock
from gaia.skills.overlap import SERVICES, overlaps_with, use_instead

pytestmark = pytest.mark.usefixtures("user_terminal")


@pytest.mark.parametrize(
    "name, description, expected",
    [
        ("acme-mail", "Read your Acme inbox.", ["inbox-triage", "send-email"]),
        ("team-calendar", "Look up meetings.", ["calendar"]),
        ("acme-tracker", "Search tickets.", []),
        ("calendar", "Calendar.", []),
    ],
)
def test_the_overlap_comes_from_what_the_skill_says(name, description, expected):
    assert overlaps_with(name, description) == expected


def test_every_named_skill_ships_with_gaia():
    from pathlib import Path

    shipped = {p.name for p in (Path(__file__).parents[2] / "hub/skills").iterdir()}
    assert {s for _, skills in SERVICES for s in skills} <= shipped


def test_the_choice_moves_between_skills_and_survives_an_update(tmp_path):
    with SkillLock.locked(tmp_path) as lock:
        for name in ("one", "two"):
            lock.record(LockEntry(name=name, version="1", overlaps=["calendar"]))
        lock.record(LockEntry(name="other", version="1"))
        lock.save()
    assert use_instead(tmp_path, "one", True).replaces == ["calendar"]
    use_instead(tmp_path, "two", True)
    assert SkillLock.load(tmp_path).get("one").replaces == []

    with SkillLock.locked(tmp_path) as lock:
        lock.record(LockEntry(name="two", version="2", overlaps=["calendar"]))
        lock.save()
    assert SkillLock.load(tmp_path).get("two").replaces == ["calendar"]
    assert use_instead(tmp_path, "two", False).replaces == []
    with pytest.raises(SkillValidationError):
        use_instead(tmp_path, "other", True)
    with pytest.raises(SkillNotFoundError):
        use_instead(tmp_path, "gone", True)
