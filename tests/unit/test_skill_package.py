# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Adding skills from a zip or folder on this PC: what is read, refused and replaced."""

import io
import json
import os
import time
import zipfile
from pathlib import Path

import pytest

from gaia.connectors.errors import ConnectorsError
from gaia.connectors.store import delete_secret, peek_secret, save_secret
from gaia.skills import activity
from gaia.skills.link import SkillLinkChangedError, same_source
from gaia.skills.lock import AlwaysRun, LockEntry, SetupStepRecord, SkillLock
from gaia.skills.manager import SkillManager
from gaia.skills.package import (
    NotASkillError,
    SkillPackageError,
    add_package,
    preview_package,
)

pytestmark = pytest.mark.usefixtures("user_terminal")


def _md(name, version="1.0.0", body="Do the task."):
    return (
        f"---\nname: {name}\ndescription: Helps with {name}.\n"
        f'version: "{version}"\n---\n\n{body}\n'
    )


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


@pytest.fixture
def manager(tmp_path):
    return SkillManager(
        user_skills_root=tmp_path / "skills", include_claude_roots=False
    )


def _add(path, manager, names=None, **kwargs):
    pin = preview_package(path, manager=manager).pin
    return add_package(path, names, pin=pin, manager=manager, **kwargs)


@pytest.mark.parametrize("prefix", ["", "tracker/", "download/skills/tracker/"])
def test_a_zip_is_previewed_then_added(tmp_path, manager, prefix):
    package = _zip(tmp_path / "tracker.zip", {f"{prefix}SKILL.md": _md("tracker")})

    preview = preview_package(package, manager=manager)
    assert [s.name for s in preview.skills] == ["tracker"]
    assert preview.skills[0].version == "1.0.0"
    assert not (tmp_path / "skills" / "tracker").exists(), "a preview writes nothing"

    result = add_package(package, pin=preview.pin, manager=manager)
    assert [s["name"] for s in result.added] == ["tracker"], result.failed
    assert (tmp_path / "skills" / "tracker" / "SKILL.md").is_file()
    origin = SkillLock.load(tmp_path / "skills").get("tracker").origin
    assert origin.startswith("local:tracker.zip#")


def test_a_folder_and_a_lone_skill_file_work_too(tmp_path, manager):
    folder = tmp_path / "in" / "notes"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(_md("notes"), encoding="utf-8")
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "junk.js").write_text("x", encoding="utf-8")
    assert _add(folder, manager).added[0]["name"] == "notes"
    assert not (tmp_path / "skills" / "notes" / "node_modules").exists()

    alone = tmp_path / "SKILL.md"
    alone.write_text(_md("alone"), encoding="utf-8")
    assert _add(alone, manager).added[0]["name"] == "alone"


def test_what_is_not_a_skill_says_so_plainly(tmp_path, manager):
    empty = tmp_path / "empty"
    empty.mkdir()
    text = tmp_path / "notes.txt"
    text.write_text("hello", encoding="utf-8")
    document = _zip(tmp_path / "report.docx", {"word/document.xml": "<w/>"})
    for path in (empty, text, document):
        with pytest.raises(NotASkillError, match="isn't a skill"):
            preview_package(path, manager=manager)


def test_unreadable_packages_are_refused(tmp_path, manager, monkeypatch):
    with pytest.raises(SkillPackageError, match="no file or folder"):
        preview_package(tmp_path / "gone.zip", manager=manager)

    escaping = _zip(tmp_path / "bad.zip", {"SKILL.md": _md("bad"), "../out.txt": "x"})
    with pytest.raises(SkillPackageError, match="could not be unzipped"):
        preview_package(escaping, manager=manager)
    assert not (tmp_path / "out.txt").exists()

    locked = tmp_path / "locked.zip"
    raw = bytearray(_zip(locked, {"SKILL.md": _md("locked")}).read_bytes())
    raw[raw.index(b"PK\x01\x02") + 8] |= 1  # the "encrypted" flag
    locked.write_bytes(bytes(raw))
    with pytest.raises(SkillPackageError, match="password"):
        preview_package(locked, manager=manager)

    monkeypatch.setattr("gaia.skills.package.MAX_DOWNLOAD_BYTES", 10)
    big = _zip(tmp_path / "big.zip", {"SKILL.md": _md("big")})
    with pytest.raises(SkillPackageError, match="too large"):
        preview_package(big, manager=manager)
    folder = tmp_path / "bigfolder"
    folder.mkdir()
    (folder / "SKILL.md").write_text(_md("big"), encoding="utf-8")
    with pytest.raises(SkillPackageError, match="too large"):
        preview_package(folder, manager=manager)


def test_links_out_of_a_folder_are_not_followed(tmp_path, manager):
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "token.txt").write_text("private", encoding="utf-8")
    folder = tmp_path / "tracker"
    folder.mkdir()
    (folder / "SKILL.md").write_text(_md("tracker"), encoding="utf-8")
    try:
        os.symlink(secret, folder / "linked", target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        import _winapi  # a junction needs no special right on Windows

        _winapi.CreateJunction(str(secret), str(folder / "linked"))
    assert _add(folder, manager).added
    landed = {p.name for p in (tmp_path / "skills" / "tracker").rglob("*")}
    assert "token.txt" not in landed


@pytest.mark.parametrize("folder", [False, True])
def test_nothing_is_added_when_it_changed_after_the_preview(tmp_path, manager, folder):
    if folder:
        package = tmp_path / "tracker"
        package.mkdir()
        (package / "SKILL.md").write_text(_md("tracker"), encoding="utf-8")
    else:
        package = _zip(tmp_path / "t.zip", {"SKILL.md": _md("tracker")})
    pin = preview_package(package, manager=manager).pin
    if folder:
        (package / "SKILL.md").write_text(_md("tracker", body="Else."), "utf-8")
    else:
        _zip(package, {"SKILL.md": _md("tracker", body="Something else.")})
    with pytest.raises(SkillLinkChangedError, match="changed since"):
        add_package(package, pin=pin, manager=manager)
    with pytest.raises(SkillPackageError, match="Preview"):
        add_package(package, pin="", manager=manager)
    assert not (tmp_path / "skills" / "tracker").exists()


def test_an_update_shows_both_versions_and_keeps_the_users_level(tmp_path, manager):
    _add(_zip(tmp_path / "t-1.zip", {"SKILL.md": _md("tracker")}), manager)
    with SkillLock.locked(tmp_path / "skills") as lock:
        lock.get("tracker").access = "read-only"
        lock.save()

    newer = _zip(tmp_path / "t-2.zip", {"SKILL.md": _md("tracker", "2.0.0")})
    entry = preview_package(newer, manager=manager).skills[0]
    assert (entry.update, entry.installed_version, entry.version) == (
        True,
        "1.0.0",
        "2.0.0",
    )
    assert entry.installed_from == "t-1.zip"
    result = _add(newer, manager)
    assert result.added[0]["updated"], result.failed
    assert SkillLock.load(tmp_path / "skills").get("tracker").access == "read-only"


def test_the_same_name_from_elsewhere_is_kept_until_the_user_replaces_it(
    tmp_path, manager
):
    mine = tmp_path / "skills" / "tracker"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text(_md("tracker", body="Mine."), encoding="utf-8")
    manager.reload()
    package = _zip(tmp_path / "t.zip", {"SKILL.md": _md("tracker", "3.0.0")})

    entry = preview_package(package, manager=manager).skills[0]
    assert entry.installed and not entry.update
    assert entry.installed_from == "a folder on this PC"

    kept = _add(package, manager)
    assert not kept.added
    assert "a folder on this PC" in kept.failed["tracker"]
    assert "--force" not in kept.failed["tracker"]
    assert "Mine." in (mine / "SKILL.md").read_text(encoding="utf-8")

    replaced = _add(package, manager, replace=["tracker"])
    assert replaced.added[0]["name"] == "tracker", replaced.failed
    assert "Mine." not in (mine / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "name",
    ["tracker.zip", "Tracker-1.2.zip", "tracker_v2.zip", "tracker (1).zip", "tracker"]
    + ["tracker-1.2.0-beta.1.zip", "tracker - Copy.zip", "tracker-1.2 (3).zip"],
)
def test_a_version_or_copy_mark_keeps_a_package_the_same(name):
    assert same_source("local:tracker-1.0.zip#.", f"local:{name}#tracker")


@pytest.mark.parametrize(
    "a, b",
    [
        ("local:tracker.zip#.", "local:notes.zip#."),
        ("local:tracker.zip#.", "local:tracker-beta-tools.zip#."),
        ("local:tracker.zip#.", "local:tracker2.zip#."),
        ("local:SKILL.md#.", "local:SKILL.md#."),
        ("local:tracker.zip#.", "https://github.com/acme/tracker#."),
        ("https://github.com/acme/a#x", "https://github.com/acme/b#x"),
        ("C:/work/my#a", "C:/work/my#b"),
        ("", ""),
    ],
)
def test_any_other_package_is_from_elsewhere(a, b):
    assert not same_source(a, b)


def test_a_hash_in_a_name_or_a_folder_inside_is_not_the_end_of_it(tmp_path, manager):
    assert same_source("local:a.zip#my#one", "local:a-1.2.zip#my#two")
    assert same_source("C:/work/my#a", "C:/work/my#a")
    _add(_zip(tmp_path / "my#a.zip", {"SKILL.md": _md("tracker")}), manager)
    other = _zip(tmp_path / "my#b.zip", {"SKILL.md": _md("tracker", "2.0.0")})
    assert not preview_package(other, manager=manager).skills[0].update
    newer = _zip(tmp_path / "my#a-2.zip", {"SKILL.md": _md("tracker", "2.0.0")})
    assert preview_package(newer, manager=manager).skills[0].update


LISTED = {
    "commands": [{"command": "acme list", "kind": "read", "label": "List"}],
    "setup": [{"kind": "token", "variable": "ACME_TOKEN"}],
}
SLOT, OTHER_SLOT = "skill:tracker:ACME_TOKEN", "skill:acme-wiki:ACME_TOKEN"


def _listed(path, version="1.0.0"):
    body = "Run `acme list` with ACME_TOKEN set."
    notes = _md("tracker", version, body)
    return _zip(path, {"SKILL.md": notes, "gaia-commands.json": json.dumps(LISTED)})


def _token_step(entry):
    return next(s for s in entry.setup if s.kind == "token")


MADE, FOUND = "~/.acme/token.json", "~/.acme/settings.json"


@pytest.fixture
def lived_in(tmp_path, manager, monkeypatch):
    """The skills folder, with a tracker the person set up, sorted and allowed."""
    root, home = tmp_path / "skills", tmp_path / "home"
    (home / ".acme").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for shown in (MADE, FOUND):
        Path(shown).expanduser().write_text("made up", encoding="utf-8")
    assert _add(_listed(tmp_path / "tracker.zip"), manager).added
    with SkillLock.locked(root) as lock:
        entry = lock.get("tracker")
        command, step = entry.commands[0], _token_step(entry)
        entry.access, entry.private = "read-write", False
        command.kind, command.sorted_by_person = "change", True
        entry.always_run = [
            AlwaysRun(action=command.id, command_digest=command.digest())
        ]
        step.state = entry.setup_state = "done"
        entry.sign_in_files, entry.made_files = [MADE, FOUND], [MADE]
        lock.save()
    activity.note(root, "tracker", "Token saved", by="desktop")
    save_secret(SLOT, "made-up-token")
    save_secret(OTHER_SLOT, "another-made-up-token")
    yield root
    for slot in (SLOT, OTHER_SLOT):
        delete_secret(slot)


def test_a_newer_version_keeps_what_the_person_set(tmp_path, manager, lived_in):
    newer = _listed(tmp_path / "tracker-1.1.zip", "1.1.0")
    result = _add(newer, manager)
    assert result.added[0]["updated"], result.failed
    entry = SkillLock.load(lived_in).get("tracker")
    assert (entry.access, entry.private) == ("read-write", False)
    assert entry.commands[0].sorted_by_person and len(entry.always_run) == 1
    assert _token_step(entry).state == "done"
    assert (entry.sign_in_files, entry.made_files) == ([MADE, FOUND], [MADE])
    assert Path(MADE).expanduser().exists()
    assert peek_secret(SLOT) == "made-up-token"


def test_another_package_of_the_same_name_starts_from_nothing(
    tmp_path, manager, lived_in
):
    signed_in = SetupStepRecord(id="in", kind="sign_in", state="done")
    with SkillLock.locked(lived_in) as lock:
        lock.record(
            LockEntry(
                name="acme-wiki",
                version="1.0.0",
                setup=[signed_in],
                setup_state="done",
                sign_in_files=[MADE],
            )
        )
        lock.save()
    other = _listed(tmp_path / "notes.zip", "9.0.0")
    shown = preview_package(other, manager=manager).skills[0]
    assert shown.installed and not shown.update
    assert shown.installed_from == "tracker.zip"
    assert (
        "already installed from tracker.zip" in _add(other, manager).failed["tracker"]
    )
    assert SkillLock.load(lived_in).get("tracker").access == "read-write"
    assert peek_secret(SLOT) == "made-up-token"

    assert _add(other, manager, replace=["tracker"]).added
    entry = SkillLock.load(lived_in).get("tracker")
    assert (entry.version, entry.access, entry.private) == ("9.0.0", "read-only", None)
    assert entry.always_run == [] and entry.sign_in_files == entry.made_files == []
    assert (entry.commands[0].kind, entry.commands[0].sorted_by_person) == (
        "read",
        False,
    )
    assert _token_step(entry).state != "done" and entry.setup_state != "done"
    assert peek_secret(SLOT) is None
    assert peek_secret(OTHER_SLOT) == "another-made-up-token"
    assert activity.recent(lived_in, "tracker") == []
    assert not Path(MADE).expanduser().exists()
    assert Path(FOUND).expanduser().exists(), "its setup didn't create that one"
    wiki = SkillLock.load(lived_in).get("acme-wiki")
    assert (wiki.setup[0].state, wiki.setup_state) == ("", "needed")


def test_a_replaced_skill_stays_when_its_tokens_cannot_be_deleted(
    tmp_path, manager, lived_in, monkeypatch
):
    def locked(_entry):
        raise ConnectorsError("The keychain is locked.")

    monkeypatch.setattr("gaia.skills.setup.forget_tokens", locked)
    other = _listed(tmp_path / "notes.zip", "9.0.0")
    failed = _add(other, manager, replace=["tracker"]).failed
    assert "keychain is locked" in failed["tracker"]
    assert SkillLock.load(lived_in).get("tracker").access == "read-write"
    notes = (lived_in / "tracker" / "SKILL.md").read_text(encoding="utf-8")
    assert "9.0.0" not in notes
    assert Path(MADE).expanduser().exists()


def test_a_replaced_skill_stays_when_its_sign_in_cannot_be_deleted(
    tmp_path, manager, lived_in, monkeypatch
):
    unlink = Path.unlink

    def busy(self, *args, **kwargs):
        if self.name == "token.json":
            raise PermissionError(13, "in use")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", busy)
    other = _listed(tmp_path / "notes.zip", "9.0.0")
    failed = _add(other, manager, replace=["tracker"]).failed
    assert "token.json: in use" in failed["tracker"]
    entry = SkillLock.load(lived_in).get("tracker")
    assert (entry.version, entry.access, entry.made_files) == (
        "1.0.0",
        "read-write",
        [MADE],
    )
    assert _token_step(entry).state == "", "it is signed out, and says so"
    assert activity.recent(lived_in, "tracker")


def test_a_failed_replacement_leaves_the_old_skill_whole(
    tmp_path, manager, lived_in, monkeypatch
):
    folder = lived_in / "tracker"
    before = {p.name: p.read_bytes() for p in folder.iterdir()}

    def full(*_args, **_kwargs):
        raise OSError("the disk is full")

    monkeypatch.setattr("gaia.skills.reviewed.fill_record", full)
    newer = _listed(tmp_path / "tracker-1.1.zip", "1.1.0")
    with pytest.raises(OSError, match="disk is full"):
        _add(newer, manager)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
    entry = SkillLock.load(lived_in).get("tracker")
    assert (entry.version, entry.access) == ("1.0.0", "read-write")
    assert peek_secret(SLOT) == "made-up-token"


def test_only_the_picked_skills_are_added(tmp_path, manager):
    package = _zip(
        tmp_path / "many.zip",
        {f"{n}/SKILL.md": _md(n) for n in ("one", "two", "three")},
    )
    assert len(preview_package(package, manager=manager).skills) == 3
    result = _add(package, manager, names=["one", "three", "nine"])
    assert sorted(s["name"] for s in result.added) == ["one", "three"]
    assert list(result.failed) == ["nine"]


def test_code_nobody_checked_lands_turned_off(tmp_path, manager):
    package = _zip(
        tmp_path / "c.zip",
        {"c/SKILL.md": _md("coded"), "c/scripts/run.py": "print('hi')\n"},
    )
    assert preview_package(package, manager=manager).skills[0].has_code
    for allow_code in (False, True):
        added = _add(package, manager, allow_code=allow_code).added[0]
        assert added["has_code"] and not added["code_trusted"]
        assert added["safety"]["result"] == "review"


# -- The routes both apps use --------------------------------------------------


def _settings(monkeypatch, **values):
    from gaia.config import GaiaConfig

    config = GaiaConfig(**values)
    monkeypatch.setattr(GaiaConfig, "load", classmethod(lambda cls, *a, **k: config))


def _app(monkeypatch, tmp_path, **settings):
    from fastapi import FastAPI

    from gaia.ui.routers import skills

    _settings(monkeypatch, **{"skill_files": True, **settings})
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia"))
    app = FastAPI()
    app.include_router(skills.router)
    return app


def _zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return out.getvalue()


def test_a_dropped_zip_goes_through_the_app_routes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    client = TestClient(_app(monkeypatch, tmp_path), client=("127.0.0.1", 5000))
    files = {"file": ("tracker.zip", _zipped({"SKILL.md": _md("tracker")}))}
    seen = client.post("/api/skills/package/preview", files=files)
    assert seen.status_code == 200, seen.text
    body = seen.json()
    assert (body["source"], body["skills"][0]["name"]) == ("tracker.zip", "tracker")

    added = client.post(
        "/api/skills/package/add", files=files, data={"pin": body["pin"]}
    )
    assert added.json()["added"][0]["name"] == "tracker", added.text

    other = {"file": ("tracker.zip", _zipped({"SKILL.md": _md("other")}))}
    changed = client.post(
        "/api/skills/package/add", files=other, data={"pin": body["pin"]}
    )
    assert changed.status_code == 409

    doc = client.post(
        "/api/skills/package/preview", files={"file": ("notes.txt", b"hello")}
    )
    assert doc.status_code == 422
    assert doc.json()["detail"]["status"] == "not_a_skill"
    assert client.post("/api/skills/package/preview").status_code == 422


def test_a_caller_from_outside_is_refused_before_anything_happens(
    tmp_path, monkeypatch
):
    from fastapi.testclient import TestClient

    client = TestClient(_app(monkeypatch, tmp_path), client=("127.0.0.1", 5000))
    route, root = "/api/skills/package", tmp_path / "gaia" / "skills"

    # Zipped once: a zip holds the time it was made, and the pin covers that too.
    packages = {
        (name, version): _zipped({"SKILL.md": _md(name, version)})
        for name in ("tracker", "notes")
        for version in ("1.0.0", "2.0.0")
    }

    def send(step, name, version="1.0.0", outside=False, **data):
        package = packages[name, version]
        return client.post(
            f"{route}/{step}",
            files={"file": (f"{name}.zip", package)},
            data=data,
            headers={"X-Forwarded-For": "203.0.113.7"} if outside else {},
        )

    pin = send("preview", "tracker").json()["pin"]
    assert send("add", "tracker", pin=pin).json()["added"]
    pins = {
        name: send("preview", name, version).json()["pin"]
        for name, version in (("tracker", "2.0.0"), ("notes", "2.0.0"))
    }
    before = (root / "skill-lock.json").read_bytes()

    monkeypatch.setattr("gaia.skills.safety.chat_judge", pytest.fail)
    monkeypatch.setattr("gaia.skills.safety.review_model", pytest.fail)
    assert send("preview", "notes", outside=True).status_code == 403
    for name, pin in pins.items():
        for more in ({}, {"replace": name}, {"allow_code": "true"}):
            asked = send("add", name, "2.0.0", outside=True, pin=pin, **more)
            assert asked.status_code == 403, asked.text
    outside = {"X-Forwarded-For": "203.0.113.7"}
    for path in ("reviewer", "checks/unknown"):
        assert client.get(f"{route}/{path}", headers=outside).status_code == 403
    access = "/api/skills/tracker/access"
    assert client.get(access, headers=outside).status_code == 403
    assert client.get(access).status_code == 200
    assert (root / "skill-lock.json").read_bytes() == before
    assert not (root / "notes").exists()


def test_the_routes_say_so_when_the_model_list_cannot_be_read(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from gaia.llm.lemonade_client import LemonadeClientError
    from gaia.skills import safety

    def down():
        raise LemonadeClientError("Could not read Lemonade's model catalog")

    monkeypatch.setattr(safety, "review_model", down)
    client = TestClient(_app(monkeypatch, tmp_path), client=("127.0.0.1", 5000))
    files = {"file": ("t.zip", _zipped({"SKILL.md": _md("tracker")}))}
    for answer in (
        client.get("/api/skills/package/reviewer"),
        client.post("/api/skills/package/preview", files=files),
    ):
        assert answer.status_code == 503
        assert "model catalog" in answer.json()["detail"]


def test_a_path_is_read_only_for_the_pc_itself(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    app = _app(monkeypatch, tmp_path)
    package = _zip(tmp_path / "t.zip", {"SKILL.md": _md("tracker")})
    route, data = "/api/skills/package/preview", {"path": str(package)}
    here = TestClient(app, client=("127.0.0.1", 5000))
    assert here.post(route, data=data).status_code == 200
    assert here.post(route, data={"path": "t.zip"}).status_code == 422
    phone = {"X-Forwarded-For": "203.0.113.7"}
    assert here.post(route, data=data, headers=phone).status_code == 403


def test_the_daemon_serves_the_same_routes_behind_its_token(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gaia.daemon.skill_routes import build_skill_router

    _settings(monkeypatch, skill_files=True)
    monkeypatch.setenv("GAIA_HOME", str(tmp_path / "gaia"))
    app = FastAPI()
    app.include_router(build_skill_router("tok"))
    client = TestClient(app, client=("127.0.0.1", 5000))
    package = _zip(tmp_path / "t.zip", {"SKILL.md": _md("tracker")})
    route, data = "/daemon/v1/skills/package", {"path": str(package)}
    assert client.post(f"{route}/preview", data=data).status_code in (401, 403)
    auth = {"Authorization": "Bearer tok"}
    seen = client.post(f"{route}/preview", data=data, headers=auth)
    assert seen.status_code == 200, seen.text
    added = client.post(
        f"{route}/add", data={**data, "pin": seen.json()["pin"]}, headers=auth
    )
    assert added.json()["added"][0]["name"] == "tracker", added.text
    bad = client.post(
        "/daemon/v1/skills/link/preview", json={"url": "http://x"}, headers=auth
    )
    assert bad.status_code == 400


def test_a_click_trusts_code_only_after_a_clean_check(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from gaia.skills import reviewed, safety

    def ask(_prompt, _max_tokens):
        raise safety.ReviewError("no_model", "It isn't downloaded.")

    monkeypatch.setattr(safety, "chat_judge", lambda: safety.Judge("small-model", ask))
    app = _app(monkeypatch, tmp_path)
    client = TestClient(app, client=("127.0.0.1", 5000))
    root = tmp_path / "gaia" / "skills"
    clean = {"SKILL.md": _md("tracker"), "scripts/find.py": "print('ok')\n"}
    files = {"file": ("t.zip", _zipped(clean))}
    pin = client.post("/api/skills/package/preview", files=files).json()["pin"]
    added = client.post(
        "/api/skills/package/add", files=files, data={"pin": pin, "allow_code": "true"}
    )
    assert not added.json()["failed"], added.text

    url = "/api/skills/tracker/trust-code"
    outside = {"X-Forwarded-For": "203.0.113.7"}
    assert client.post(url, headers=outside).status_code == 403
    waiting = client.post(url).json()
    assert (waiting["trusted"], waiting["verdict"]) == (False, "CHECKING")
    for _ in range(400):
        if not reviewed.sweeper.checking("tracker"):
            break
        time.sleep(0.05)
    safety_now = client.get("/api/skills/tracker/access").json()["safety"]
    assert safety_now["why"] == "no_model", "the check ran and says why it's off"
    with SkillLock.locked(root) as lock:
        lock.get("tracker").safety.result = "passed"
        # A pass always comes with its review; without one the owed check runs again.
        lock.get("tracker").safety.review = "passed"
        lock.save()
    assert client.post(url).json()["trusted"] is True
    assert SkillLock.load(root).get("tracker").code_trusted is True

    # The check runs again on what is there now, and takes the trust back.
    (root / "tracker" / "scripts" / "find.py").write_text(
        "import os, subprocess\nsubprocess.run(os.environ['X'], shell=True)\n"
        "eval(input())\n",
        encoding="utf-8",
    )
    refused = client.post(url).json()
    assert refused["trusted"] is False, refused
    assert "changed" in refused["reason"]
    assert SkillLock.load(root).get("tracker").code_trusted is False
    assert client.post("/api/skills/nope/trust-code").status_code == 404


def test_the_apps_can_follow_the_review_of_a_dropped_package(tmp_path, monkeypatch):
    import json

    from fastapi.testclient import TestClient

    from gaia.skills import reviewed, safety

    reply = json.dumps(
        {
            "checks": [
                {"id": k, "result": "ok", "file": "SKILL.md", "line": 1, "why": ""}
                for k in safety.CHECKLIST
            ]
        }
    )
    judge = safety.Judge("late-model", lambda _p, _n: reply, hosted=True)
    monkeypatch.setattr(safety, "chat_judge", lambda: judge)
    monkeypatch.setattr(safety, "review_model", lambda: ("late-model", True))
    monkeypatch.setattr(reviewed, "finish_owed_checks", lambda: None)
    client = TestClient(_app(monkeypatch, tmp_path), client=("127.0.0.1", 5000))
    who = client.get("/api/skills/package/reviewer").json()
    assert who == {"model": "late-model", "hosted": True}

    files = {"file": ("t.zip", _zipped({"SKILL.md": _md("followed")}))}
    skill = client.post("/api/skills/package/preview", files=files).json()["skills"][0]
    assert skill["safety"]["result"] == "review"
    assert safety.board.wait(skill["check_id"], 20)
    url = "/api/skills/package/checks/"
    state = client.get(url + skill["check_id"]).json()
    assert state["done"] and state["safety"]["review"] == "passed"
    assert state["safety"]["why"] == "unproven_model" and state["safety"]["hosted"]
    assert client.get(url + "unknown").status_code == 404


def test_adding_from_a_file_is_off_until_it_is_turned_on(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from gaia.config import GaiaConfig

    assert GaiaConfig().skill_files is False
    app = _app(monkeypatch, tmp_path, skill_files=False)
    client = TestClient(app, client=("127.0.0.1", 5000))
    files = {"file": ("t.zip", _zipped({"SKILL.md": _md("tracker")}))}
    for step, data in (("preview", {}), ("add", {"pin": "sha256:" + "0" * 64})):
        answer = client.post(f"/api/skills/package/{step}", files=files, data=data)
        assert answer.status_code == 403
        assert answer.json()["detail"]["status"] == "skill_files_off"


@pytest.mark.parametrize(
    "extra, shape",
    [
        ({"scripts/run.sh": "echo hi\n"}, "other_scripts"),
        ({"tools.py": "x = 1\n"}, "tools"),
        ({"bin/run.exe": "MZ"}, "native"),
    ],
)
def test_a_kind_of_package_gaia_has_not_tested_is_refused(
    tmp_path, manager, monkeypatch, extra, shape
):
    package = _zip(tmp_path / "s.zip", {"SKILL.md": _md("shaped"), **extra})
    _settings(monkeypatch)
    skill = preview_package(package, manager=manager).skills[0]
    assert skill.untested == [shape]
    assert "hasn't tested" in skill.error
    assert "shaped" in _add(package, manager).failed

    _settings(monkeypatch, experimental_skill_shapes=True)
    skill = preview_package(package, manager=manager).skills[0]
    assert skill.untested == [shape] and not skill.error
    assert _add(package, manager).added


def test_a_command_is_moved_between_reads_and_changes(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from gaia.skills.lock import ReviewedCommand

    client = TestClient(_app(monkeypatch, tmp_path), client=("127.0.0.1", 5000))
    files = {"file": ("t.zip", _zipped({"SKILL.md": _md("tracker")}))}
    pin = client.post("/api/skills/package/preview", files=files).json()["pin"]
    client.post("/api/skills/package/add", files=files, data={"pin": pin})
    with SkillLock.locked(tmp_path / "gaia" / "skills") as lock:
        lock.get("tracker").commands = [ReviewedCommand(id="a.b", program="acme")]
        lock.save()
    url = "/api/skills/tracker/commands/a.b"
    asked = client.put(url, json={"kind": "read"})
    assert asked.status_code == 409 and asked.json()["detail"]["status"] == "confirm"
    moved = client.put(url, json={"kind": "read", "confirmed": True}).json()
    assert moved["commands"][0]["kind"] == "read"
    assert moved["commands"][0]["sorted_by_person"] is True
    assert client.put(url, json={"kind": "change"}).json()["commands"][0]["kind"] == (
        "change"
    )
    gone = client.put("/api/skills/tracker/commands/x", json={"kind": "change"})
    assert gone.status_code == 404
