# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""An added skill stays on the PC until a person says it may be shared."""

import json
import shutil

import pytest

from gaia.skills.cli import handle
from gaia.skills.lock import LockEntry, SkillLock
from gaia.skills.manager import SkillManager
from gaia.skills.package import add_package, preview_package
from gaia.skills.private import (
    MASKED,
    PrivateSkillMask,
    SkillPrivateError,
    is_private,
    private_skill_mask,
    set_private,
)
from gaia.skills.publish import publish_skill

pytestmark = pytest.mark.usefixtures("user_terminal")

SKILL = (
    "---\nname: acme-tracker\ndescription: Looks up Acme tickets.\n"
    'version: "1.0.0"\n---\n\nRun scripts/find_ticket.py.\n'
)


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A GAIA home whose one added skill came from a folder on this PC."""
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("GAIA_CONFIG_DIR", raising=False)
    source = tmp_path / "download" / "acme-tracker"
    (source / "scripts").mkdir(parents=True)
    (source / "SKILL.md").write_text(SKILL, encoding="utf-8")
    (source / "scripts" / "find_ticket.py").write_text("print('x')\n", encoding="utf-8")
    manager = SkillManager()
    pin = preview_package(source, manager=manager).pin
    result = add_package(source, pin=pin, manager=manager, allow_code=True)
    assert not result.failed
    return manager.user_root


def _run(*argv):
    import argparse

    from gaia.skills.cli import add_subparser

    parser = argparse.ArgumentParser()
    add_subparser(parser.add_subparsers())
    return handle(parser.parse_args(["skill", *argv]))


def test_an_added_skill_is_private_until_the_person_says_otherwise(
    root, tmp_path, capsys
):
    out = tmp_path / "out.zip"
    assert _run("export", "acme-tracker", "--output", str(out)) != 0
    assert "gaia skill private acme-tracker --off" in capsys.readouterr().err
    assert not out.exists()

    assert _run("private", "acme-tracker", "--off") == 0
    assert _run("export", "acme-tracker", "--output", str(out)) == 0
    assert out.is_file()

    assert _run("private", "acme-tracker") == 0
    assert is_private(SkillLock.load(root).get("acme-tracker"))


@pytest.mark.parametrize("where", ["installed", "copy", "renamed"])
def test_publish_refuses_it_and_its_copies(root, tmp_path, where):
    folder = root / "acme-tracker"
    if where != "installed":
        folder = tmp_path / where
        shutil.copytree(root / "acme-tracker", folder)
    if where == "renamed":
        # Same bytes, but its entry was made under another name.
        with SkillLock.locked(root) as lock:
            entry = lock.entries.pop("acme-tracker")
            entry.name = "something-else"
            lock.entries["something-else"] = entry
            lock.save()
    with pytest.raises(SkillPrivateError, match="is private"):
        publish_skill(folder, token="t", dry_run=True, unsigned=True)


def test_where_a_skill_came_from_decides_until_a_person_does():
    hub = LockEntry(name="a", version="1", source="hub")
    own = LockEntry(name="a", version="1", source="local")
    added = LockEntry(name="a", version="1", source="captured", captured=True)
    assert [is_private(e) for e in (hub, own, added)] == [False, False, True]
    hub.private, added.private = True, False
    assert [is_private(e) for e in (hub, added)] == [True, False]


def test_an_update_keeps_the_choice(root):
    set_private(root, "acme-tracker", False)
    lock = SkillLock.load(root)
    lock.record(LockEntry(name="acme-tracker", version="2", source="captured"))
    assert lock.get("acme-tracker").private is False


def test_the_mask_drops_every_line_that_names_it(root):
    mask = private_skill_mask(root)
    log = (
        b"10:00 started\n"
        b"10:01 loaded skill Acme_Tracker\n"
        b"10:02 bash: python scripts\\find_ticket.py --query SECRET-PLAN\n"
        b"10:03 path C:\\x\\skills\\acme-tracker\\SKILL.md\n"
        b"10:04 src/gaia/scripts/find_ticket.py is GAIA's own\n"
        b"10:05 acme-trackers is another word\n"
    )
    kept = mask.lines(log).decode()
    assert kept.count(MASKED) == 3
    for gone in ("SECRET-PLAN", "Acme_Tracker", "SKILL.md"):
        assert gone not in kept
    for stays in ("10:00", "10:04", "10:05"):
        assert stays in kept
    assert kept.count("\n") == log.count(b"\n")

    record = {"skill": "acme-tracker", "log": "fine", "n": [1, "run acme-tracker"]}
    masked = json.loads(mask.json(json.dumps(record).encode()))
    assert masked == {"skill": MASKED, "log": "fine", "n": [1, MASKED]}


def test_a_removed_skill_is_still_masked(root):
    assert _run("remove", "acme-tracker") == 0
    assert b"acme" not in private_skill_mask(root).lines(b"ran acme-tracker\n")


def test_no_private_skill_leaves_text_as_it_was():
    assert PrivateSkillMask([]).lines(b"a\nb") == b"a\nb"
