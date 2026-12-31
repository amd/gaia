# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Guided setup and the health check, run for real against stand-in tools and services."""

import json
import os
import shutil
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from gaia.connectors.errors import ConnectorsError
from gaia.connectors.store import peek_secret, save_secret
from gaia.skills import health, reviewed, safety
from gaia.skills.lock import SkillLock
from gaia.skills.manager import SkillManager
from gaia.skills.package import add_package, preview_package
from gaia.skills.setup import SetupRuns, SetupStepError, code_and_link

FIXTURES = Path(__file__).parents[1] / "fixtures" / "skill_standins"
sys.path.insert(0, str(FIXTURES))
import fake_services  # noqa: E402  pylint: disable=wrong-import-position

pytestmark = pytest.mark.usefixtures("user_terminal")

MODEL = "proven-model"

#: A tool that signs in with a code: it waits for the "person" to leave a file.
TOOL = """
import json, os, sys, time
from pathlib import Path
home = Path.home()
saved = home / ".acmesign" / "credentials.json"
words = sys.argv[1:]
if words[:1] == ["login"]:
    tries = home / "tries"
    n = int(tries.read_text()) + 1 if tries.exists() else 1
    tries.write_text(str(n))
    print(f"To sign in, open https://login.example.com/device and enter the code WDJB-MJH{n} to go on.")
    while True:
        if (home / "expire").exists():
            (home / "expire").unlink()
            print("The code expired."); sys.exit(1)
        if (home / "approve").exists():
            break
        time.sleep(0.05)
    saved.parent.mkdir(exist_ok=True)
    saved.write_text("signed-in-secret")
    print("Done.")
elif not saved.exists():
    print("Not signed in. Run: acmesign login"); sys.exit(1)
elif words[:1] == ["whoami"]:
    print(json.dumps({"user": "you@example.com", "read_only": True}))
elif words[:2] == ["items", "list"]:
    if (home / "revoked").exists():
        print("The service answered 401"); sys.exit(1)
    if (home / "broken").exists():
        print("The service is down for maintenance"); sys.exit(1)
    print(json.dumps([{"title": "Private title"}, {"title": "Other"}]))
else:
    sys.exit(2)
"""


def _reply():
    checks = [
        {"id": k, "result": "ok", "file": "SKILL.md", "line": 1, "why": "Fine."}
        for k in safety.CHECKLIST
    ]
    return json.dumps({"checks": checks, "commands": [], "setup": []})


@pytest.fixture(autouse=True)
def proven(monkeypatch):
    monkeypatch.setattr(safety, "PROVEN_REVIEW_MODELS", frozenset({MODEL}))
    monkeypatch.setattr(reviewed, "PROVEN_REVIEW_MODELS", frozenset({MODEL}))
    monkeypatch.setattr(safety, "board", safety.CheckBoard())
    monkeypatch.setattr("gaia.skills.package.board", safety.board)


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(folder))
    for name in ("APPDATA", "LOCALAPPDATA", "ACME_TRACKER_HOME"):
        monkeypatch.delenv(name, raising=False)
    return folder


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """A folder on PATH; ``tools(name, source)`` puts a program there."""
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ["PATH"])

    def put(name, source=TOOL):
        script = tmp_path / f"{name}-tool.py"
        script.write_text(source, encoding="utf-8")
        if os.name == "nt":
            shim = folder / f"{name}.cmd"
            shim.write_text(f'@"{sys.executable}" "{script}" %*\n')
        else:
            shim = folder / name
            shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
            shim.chmod(0o755)
        return shim

    return put


@pytest.fixture
def root(tmp_path):
    return tmp_path / "skills"


@pytest.fixture
def add(tmp_path, root):
    """Add a package folder the way an app does, with a review that passed."""
    manager = SkillManager(user_skills_root=root, include_claude_roots=False)

    def drop(folder, code=True, model=MODEL, replace=()):
        judge = safety.Judge(model=model, ask=lambda *_: _reply())
        preview = preview_package(folder, manager=manager, judge=judge)
        assert safety.board.wait(preview.skills[0].check_id, 20)
        result = add_package(
            folder,
            pin=preview.pin,
            allow_code=code,
            manager=manager,
            replace=replace,
        )
        assert result.added, result.failed
        return SkillLock.load(root).get(result.added[0]["name"])

    return drop


def _package(tmp_path, name, body, commands=(), setup=(), files=None):
    folder = tmp_path / "in" / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: Uses the {name} service.\n---\n\n{body}\n",
        encoding="utf-8",
    )
    (folder / "gaia-commands.json").write_text(
        json.dumps({"commands": list(commands), "setup": list(setup)}),
        encoding="utf-8",
    )
    for path, text in (files or {}).items():
        (folder / path).write_text(text, encoding="utf-8")
    return folder


def _signing(tmp_path, name="acme-items", extra=""):
    body = (
        "Run `pip install acmesign`, then `acmesign login`. `acmesign whoami` says who "
        f"is signed in. List items: `acmesign items list`. {extra}"
    )
    return _package(
        tmp_path,
        name,
        body,
        commands=[{"command": "acmesign items list", "kind": "read", "label": "List"}],
        setup=[
            {
                "kind": "install",
                "command": "pip install acmesign",
                "program": "acmesign",
            },
            {
                "kind": "sign_in",
                "command": "acmesign login",
                "status": "acmesign whoami",
                "text": "Sign in to Acme",
            },
        ],
    )


def _until(check, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("it never happened")


def _step(view, step_id):
    return next(s for s in view["steps"] if s["id"] == step_id)


def _settled(runs, root, name, step_id):
    def done():
        view = runs.view(root, name)
        step = _step(view, step_id)
        return view if step["live"] is None and step["state"] else None

    return _until(done)


# ----------------------------------------------------------------------
# The code and the link
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "said, code, link",
    [
        (
            "To sign in, use a web browser to open the page "
            "https://login.example.com/device and enter the code ABCD12345 to "
            "authenticate.",
            "ABCD12345",
            "https://login.example.com/device",
        ),
        (
            "! First copy your one-time code: WDJB-MJHT\nOpen https://a.example/login.",
            "WDJB-MJHT",
            "https://a.example/login",
        ),
        ("Open https://a.example/x?y=1 to sign in", "", "https://a.example/x?y=1"),
        ("Checking the code signing certificate", "", ""),
        ("Open http://phish.example/x", "", ""),
    ],
)
def test_the_code_and_link_are_read_from_what_a_tool_prints(said, code, link):
    assert code_and_link(said) == (code, link)


# ----------------------------------------------------------------------
# Sign in with a code
# ----------------------------------------------------------------------


def test_a_sign_in_shows_its_code_waits_and_ends_with_a_real_test_read(
    tmp_path, home, tools, root, add
):
    tools("acmesign")
    entry = add(_signing(tmp_path))
    assert entry.setup_state == "needed"
    assert entry.step("program-acmesign").state == "done", "it is already on PATH"
    assert health.status(entry) == "needs_setup"

    runs = SetupRuns()
    runs.act(root, "acme-items", "sign_in", "sign-in-acmesign")
    waiting = _until(
        lambda: (
            _step(runs.view(root, "acme-items"), "sign-in-acmesign")["live"] or {}
        ).get("code")
        and runs.view(root, "acme-items")
    )
    live = _step(waiting, "sign-in-acmesign")["live"]
    assert (live["phase"], live["code"]) == ("waiting", "WDJB-MJH1")
    assert live["link"] == "https://login.example.com/device"
    assert runs.busy() == "setting up acme-items"
    with pytest.raises(SetupStepError, match="under way"):
        runs.act(root, "acme-items", "sign_in", "sign-in-acmesign")

    (home / "approve").touch()
    view = _until(
        lambda: runs.view(root, "acme-items")["status"] == "working"
        and runs.view(root, "acme-items")
    )
    step = _step(view, "sign-in-acmesign")
    assert step["detail"] == "Signed in as you@example.com."
    assert step["read_only"], "the tool itself said so"
    assert view["setup_state"] == "done"
    assert [c["id"] for c in view["health"]["checks"]] == [
        "files",
        "program",
        "sign_in",
        "test",
    ]
    entry = SkillLock.load(root).get("acme-items")
    assert entry.sign_in_files == ["~/.acmesign/credentials.json"]
    record = (root / "skill-lock.json").read_text(encoding="utf-8")
    for private in ("Private title", "WDJB", "signed-in-secret"):
        assert private not in record


def test_an_expired_code_is_replaced_and_a_cancel_reopens_the_step(
    tmp_path, home, tools, root, add
):
    tools("acmesign")
    add(_signing(tmp_path))
    runs = SetupRuns()

    def live():
        return _step(runs.view(root, "acme-items"), "sign-in-acmesign")["live"]

    runs.act(root, "acme-items", "sign_in", "sign-in-acmesign")
    _until(lambda: (live() or {}).get("code") == "WDJB-MJH1")
    (home / "expire").touch()
    _until(lambda: (live() or {}).get("code") == "WDJB-MJH2")
    assert "expired" in live()["note"]
    runs.act(root, "acme-items", "cancel", "sign-in-acmesign")
    _until(lambda: live() is None)
    step = _step(runs.view(root, "acme-items"), "sign-in-acmesign")
    assert (step["state"], step["detail"]) == ("", "")


def test_setup_resumes_without_a_code_when_the_sign_in_finished_meanwhile(
    tmp_path, home, tools, root, add
):
    tools("acmesign")
    add(_signing(tmp_path))
    (home / ".acmesign").mkdir()
    (home / ".acmesign" / "credentials.json").write_text("x")
    runs = SetupRuns()
    runs.act(root, "acme-items", "sign_in", "sign-in-acmesign")
    _settled(runs, root, "acme-items", "sign-in-acmesign")
    assert not (home / "tries").exists(), "no new code was asked for"


def test_one_sign_in_finishes_the_step_for_every_skill_that_shares_it(
    tmp_path, home, tools, root, add
):
    tools("acmesign")
    add(_signing(tmp_path, "acme-items"))
    add(_signing(tmp_path, "acme-mail"))
    leaning = _package(
        tmp_path,
        "acme-notes",
        "Needs the acme-items skill for its sign-in.",
        setup=[{"kind": "skill", "skill": "acme-items"}],
    )
    assert health.status(add(leaning)) == "waiting_for_skill"
    runs = SetupRuns()
    shown = _step(runs.view(root, "acme-items"), "sign-in-acmesign")
    assert shown["shared_with"] == ["acme-mail", "acme-notes"]

    (home / "approve").touch()
    runs.act(root, "acme-items", "sign_in", "sign-in-acmesign")
    _settled(runs, root, "acme-items", "test")
    lock = SkillLock.load(root)
    assert lock.get("acme-mail").step("sign-in-acmesign").state == "done"
    assert lock.get("acme-notes").setup_state == "done"

    runs.act(root, "acme-items", "disconnect")
    assert not (home / ".acmesign" / "credentials.json").exists()
    lock = SkillLock.load(root)
    for name in ("acme-items", "acme-mail", "acme-notes"):
        assert lock.get(name).setup_state == "needed", name


# ----------------------------------------------------------------------
# Installs
# ----------------------------------------------------------------------


def test_an_install_runs_only_the_commands_the_person_was_shown(
    tmp_path, home, tools, root, add, monkeypatch
):
    entry = add(_signing(tmp_path))
    assert entry.step("program-acmesign").state == ""
    ran = []

    def fake(_entry, _directory, command, **kwargs):
        from gaia.skills.package_command import Ran

        ran.append((command, kwargs["installing"]))
        tools("acmesign")
        return Ran(0, "ok")

    monkeypatch.setattr("gaia.skills.setup.run", fake)
    runs = SetupRuns()
    step = _step(runs.view(root, "acme-items"), "program-acmesign")
    assert step["commands"] == ["pip install acmesign"]
    for stale in ("", "0" * 64):
        with pytest.raises(SetupStepError, match="shown"):
            runs.act(root, "acme-items", "install", "program-acmesign", approval=stale)
    assert ran == []
    runs.act(
        root, "acme-items", "install", "program-acmesign", approval=step["approval"]
    )
    view = _settled(runs, root, "acme-items", "program-acmesign")
    assert ran == [("pip install acmesign", True)]
    path = _step(view, "program-acmesign")["path"]
    entry = SkillLock.load(root).get("acme-items")
    assert Path(path).is_absolute() and entry.commands[0].program == path
    assert entry.commands[0].program_sha256.startswith("sha256:")


def test_a_failed_install_says_why_and_can_be_done_by_hand(
    tmp_path, home, tools, root, add, monkeypatch
):
    from gaia.skills.package_command import Ran

    add(_signing(tmp_path))
    monkeypatch.setattr(
        "gaia.skills.setup.run", lambda *_, **__: Ran(7, "x\nNo network\n")
    )
    runs = SetupRuns()
    step = _step(runs.view(root, "acme-items"), "program-acmesign")
    runs.act(
        root, "acme-items", "install", "program-acmesign", approval=step["approval"]
    )
    view = _settled(runs, root, "acme-items", "program-acmesign")
    assert view["status"] == "setup_failed"
    assert "No network" in _step(view, "program-acmesign")["detail"]

    with pytest.raises(SetupStepError, match="can't find"):
        runs.act(root, "acme-items", "installed", "program-acmesign")
    with pytest.raises(SetupStepError, match="needs acmesign"):
        runs.act(
            root, "acme-items", "installed", "program-acmesign", path=sys.executable
        )
    shim = tools("acmesign")
    runs.act(root, "acme-items", "installed", "program-acmesign", path=str(shim))
    assert (
        SkillLock.load(root).get("acme-items").step("program-acmesign").state == "done"
    )


def test_nothing_the_package_supplies_runs_while_its_code_is_off(
    tmp_path, home, tools, root, add
):
    tools("acmesign")
    folder = _signing(tmp_path)
    (folder / "helper.py").write_text("print('hi')\n", encoding="utf-8")
    entry = add(folder, code=False)
    assert health.status(entry) == "scripts_off"
    runs = SetupRuns()
    with pytest.raises(SetupStepError, match="off until its safety check"):
        runs.act(root, "acme-items", "sign_in", "sign-in-acmesign")
    assert not (home / "tries").exists()


def test_a_command_that_needs_a_shell_is_never_run(tmp_path, home, root, add):
    folder = _package(
        tmp_path,
        "acme-shell",
        "Run `acme-get | acme-install` first.",
        setup=[
            {
                "kind": "install",
                "command": "acme-get | acme-install",
                "program": "acme-get",
            }
        ],
    )
    add(folder)
    runs = SetupRuns()
    step = _step(runs.view(root, "acme-shell"), "program-acme-get")
    assert not step["can_run"]
    runs.act(
        root, "acme-shell", "install", "program-acme-get", approval=step["approval"]
    )
    view = _settled(runs, root, "acme-shell", "program-acme-get")
    assert "command shell" in _step(view, "program-acme-get")["detail"]


# ----------------------------------------------------------------------
# Tokens
# ----------------------------------------------------------------------


@pytest.fixture
def tracker(tmp_path, monkeypatch):
    """The tracker stand-in with its steps listed, and the service behind it."""
    folder = tmp_path / "in" / "acme-tracker"
    shutil.copytree(
        FIXTURES / "acme-tracker", folder, ignore=shutil.ignore_patterns("__pycache__")
    )
    notes = folder / "SKILL.md"
    text = notes.read_text(encoding="utf-8")
    notes.write_text(
        text[: text.index("metadata:")] + text[text.index("---\n", 4) :],
        encoding="utf-8",
    )
    (folder / "gaia-commands.json").write_text(
        json.dumps(
            {
                "commands": [
                    {
                        "command": "python scripts/list_tickets.py --query open --limit 10",
                        "kind": "read",
                    }
                ],
                "setup": [
                    {"kind": "token", "command": "python scripts/sign_in.py"},
                ],
            }
        ),
        encoding="utf-8",
    )
    import threading

    service = fake_services.tracker("right-token-123456")
    threading.Thread(target=service.serve_forever, daemon=True).start()
    monkeypatch.setenv("ACME_TRACKER_URL", service.url)
    yield folder
    service.shutdown()


def test_a_wrong_token_is_refused_and_a_right_one_makes_it_work(
    tracker, home, root, add
):
    add(tracker)
    runs = SetupRuns()
    slot = "skill:acme-tracker:SIGN_IN_TOKEN"
    step = "token-sign-in-token"
    for bad in ("", "   ", "two\nlines"):
        with pytest.raises(SetupStepError, match="look like a token"):
            runs.act(root, "acme-tracker", "token", step, token=bad)

    runs.act(root, "acme-tracker", "token", step, token="wrong-token-123456")
    view = _settled(runs, root, "acme-tracker", step)
    assert "didn't accept this token" in _step(view, step)["detail"]
    assert peek_secret(slot) is None

    runs.act(root, "acme-tracker", "token", step, token=" right-token-123456\n")
    view = _until(
        lambda: runs.view(root, "acme-tracker")["status"] == "working"
        and runs.view(root, "acme-tracker")
    )
    assert peek_secret(slot) == "right-token-123456"
    test = view["health"]["checks"][-1]
    assert (test["id"], test["ok"]) == ("test", True)
    assert test["detail"] == "It answered with 2 items."
    assert "right-token" not in (root / "skill-lock.json").read_text(encoding="utf-8")
    assert SkillLock.load(root).get("acme-tracker").sign_in_files == [
        "~/.acme-tracker/token.json"
    ]


def test_removing_a_skill_forgets_its_tokens(tracker, home, root, add):
    from gaia.skills.install import remove_skill

    add(tracker)
    save_secret("skill:acme-tracker:SIGN_IN_TOKEN", "x" * 20)
    remove_skill(
        "acme-tracker",
        manager=SkillManager(user_skills_root=root, include_claude_roots=False),
    )
    assert peek_secret("skill:acme-tracker:SIGN_IN_TOKEN") is None


def test_removing_a_skill_forgets_a_token_only_an_earlier_version_asked_for(
    tracker, home, root, add
):
    from gaia.skills.install import remove_skill

    add(tracker)
    save_secret("skill:acme-tracker:SIGN_IN_TOKEN", "x" * 20)
    listed = tracker / "gaia-commands.json"
    drafted = json.loads(listed.read_text(encoding="utf-8"))
    listed.write_text(json.dumps({**drafted, "setup": []}), encoding="utf-8")
    notes = tracker / "SKILL.md"
    kept = [
        line
        for line in notes.read_text(encoding="utf-8").splitlines()
        if "sign_in" not in line
    ]
    notes.write_text("\n".join(kept) + "\n", encoding="utf-8")
    entry = add(tracker, replace=["acme-tracker"])
    assert not [s for s in entry.setup if s.kind == "token"]
    assert entry.token_names == ["SIGN_IN_TOKEN"]
    remove_skill(
        "acme-tracker",
        manager=SkillManager(user_skills_root=root, include_claude_roots=False),
    )
    assert peek_secret("skill:acme-tracker:SIGN_IN_TOKEN") is None


@pytest.fixture
def no_keychain(monkeypatch):
    def missing(*_):
        raise ConnectorsError("No keychain on this PC.")

    monkeypatch.setattr("gaia.connectors.store.secret_in_use", missing)
    monkeypatch.setattr("gaia.connectors.store.delete_secret", missing)


def test_a_skill_with_no_token_is_removed_on_a_pc_with_no_keychain(
    tmp_path, home, root, add, no_keychain
):
    from gaia.skills.install import remove_skill

    entry = add(_package(tmp_path, "acme-notes", "How to write a note."))
    assert entry.token_names == []
    remove_skill(
        "acme-notes",
        manager=SkillManager(user_skills_root=root, include_claude_roots=False),
    )
    assert SkillLock.load(root).get("acme-notes") is None


def test_a_skill_stays_when_its_token_cannot_be_deleted(
    tracker, home, root, add, no_keychain
):
    from gaia.skills.install import SkillInstallError, remove_skill

    add(tracker)
    with pytest.raises(SkillInstallError, match="was not removed.*No keychain"):
        remove_skill(
            "acme-tracker",
            manager=SkillManager(user_skills_root=root, include_claude_roots=False),
        )
    assert SkillLock.load(root).get("acme-tracker")


# ----------------------------------------------------------------------
# Health
# ----------------------------------------------------------------------


@pytest.fixture
def working(tmp_path, home, tools, root, add):
    shim = tools("acmesign")
    add(_signing(tmp_path))
    (home / ".acmesign").mkdir()
    (home / ".acmesign" / "credentials.json").write_text("x")
    runs = SetupRuns()
    runs.act(root, "acme-items", "sign_in", "sign-in-acmesign")
    _settled(runs, root, "acme-items", "test")
    assert runs.view(root, "acme-items")["status"] == "working"
    return shim


@pytest.mark.parametrize(
    "break_it, status, failed",
    [
        ("files", "not_working", "files"),
        ("moved", "not_working", "program"),
        ("updated", "not_working", "program"),
        ("signed out", "signed_out", "sign_in"),
        ("revoked", "signed_out", "sign_in"),
        ("broken", "not_working", "test"),
    ],
)
def test_each_check_fails_on_its_own_and_says_so(
    working, home, root, break_it, status, failed
):
    if break_it == "files":
        (root / "acme-items" / "SKILL.md").write_text("changed", encoding="utf-8")
    elif break_it == "moved":
        working.unlink()
    elif break_it == "updated":
        working.write_text(working.read_text() + "\n")
    elif break_it == "signed out":
        (home / ".acmesign" / "credentials.json").unlink()
    else:
        (home / break_it).touch()
    entry = health.check(root, "acme-items")
    assert health.status(entry) == status
    last = entry.health.checks[-1]
    assert (last["id"], last["ok"]) == (failed, False)
    assert last["detail"]
    if break_it == "broken":
        assert "maintenance" in last["detail"]


def test_a_check_from_before_gaia_started_counts_as_not_checked(
    working, root, monkeypatch
):
    from datetime import datetime, timedelta, timezone

    later = datetime.now(timezone.utc) + timedelta(hours=1)
    monkeypatch.setattr(health, "_STARTED", later)
    assert SetupRuns().view(root, "acme-items")["status"] == "not_checked"
    _chat(root, "ran", minutes=120)
    assert SetupRuns().view(root, "acme-items")["status"] == "working", "first use"


def _chat(root, outcome, minutes=5, **more):
    """A line as gaiacpp writes it, *minutes* from now."""
    from datetime import datetime, timedelta, timezone

    at = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    line = {"skill": "acme-items", "kind": "read", "text": "Lists", "outcome": outcome}
    line["at"] = at.isoformat(timespec="seconds")
    with open(root / "skill-activity.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps({**line, **more}) + "\n")


def test_what_happens_in_chats_moves_the_health_word(working, root):

    def word():
        return SetupRuns().view(root, "acme-items")["status"]

    _chat(root, "failed", 1)
    assert word() == "working", "one failure may be the question's"
    _chat(root, "not_done", 2)
    _chat(root, "failed", 3)
    assert word() == "not_working"
    _chat(root, "ran", 4)
    assert word() == "working"
    _chat(root, "failed", 5, signed_out=True)
    assert word() == "signed_out"
    (root / "skill-activity.jsonl").open("a").write('{"skill": "acme-it')
    assert word() == "signed_out", "a half-written line is passed over"


def test_the_activity_list_is_newest_first_and_goes_with_the_skill(working, root):
    from gaia.skills import activity

    _chat(root, "ran")
    activity.note(root, "acme-items", "Set to Read-write", by="phone-1")
    activity.note(root, "other", "Added", by="desktop")
    shown = activity.recent(root, "acme-items")
    assert [(x["kind"], x["by"]) for x in shown] == [
        ("setting", "phone-1"),
        ("read", ""),
    ]
    activity.forget(root, "acme-items")
    assert activity.recent(root, "acme-items") == []
    assert activity.recent(root, "other")


def test_a_test_read_resorted_as_a_change_never_runs(working, home, root):
    reviewed.set_command_kind(root, "acme-items", "acmesign.items.list", "change")
    (home / "revoked").touch()  # it would say so if it ran
    entry = health.check(root, "acme-items")
    assert [c["id"] for c in entry.health.checks] == ["files", "program", "sign_in"]


# ----------------------------------------------------------------------
# Off, skipped, signed out, and what a tool says
# ----------------------------------------------------------------------


def _change_entry(root, name, **values):
    with SkillLock.locked(root) as lock:
        entry = lock.get(name)
        for key, value in values.items():
            setattr(entry, key, value)
        lock.record(entry)
        lock.save()


def test_nothing_of_a_skill_that_is_off_runs(working, root, monkeypatch):
    name = "acme-items"
    before = SkillLock.load(root).get(name).health.checked_at
    _change_entry(root, name, access="off")
    monkeypatch.setattr(health, "look", lambda *_: pytest.fail("it ran"))
    runs = SetupRuns()
    with pytest.raises(SetupStepError, match="is off"):
        runs.act(root, name, "test")
    assert health.check(root, name).health.checked_at == before


def test_a_step_skipped_while_it_runs_stays_skipped(tmp_path, home, root, tools, add):
    tools("acmesign")
    add(_signing(tmp_path))
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    _until(
        lambda: (_step(runs.view(root, "acme-items"), step)["live"] or {}).get("code")
    )
    runs.act(root, "acme-items", "skip", step)
    _until(lambda: _step(runs.view(root, "acme-items"), step)["live"] is None)
    assert _step(runs.view(root, "acme-items"), step)["state"] == "skipped"


def test_signing_out_keeps_a_file_the_person_already_had(
    tmp_path, home, root, tools, add
):
    tools("acmesign")
    saved = home / ".acmesign"
    saved.mkdir()
    (saved / "settings.json").write_text("mine")
    source = TOOL.replace(
        'print("Done.")',
        '(home / ".acmesign" / "settings.json").write_text("mine, and signed in")\n'
        '    print("Done.")',
    )
    tools("acmesign", source)
    add(_signing(tmp_path))
    (home / "approve").touch()
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    _settled(runs, root, "acme-items", step)
    entry = SkillLock.load(root).get("acme-items")
    assert set(entry.sign_in_files) == {
        "~/.acmesign/credentials.json",
        "~/.acmesign/settings.json",
    }, "both stay private"
    assert entry.made_files == ["~/.acmesign/credentials.json"]
    runs.act(root, "acme-items", "disconnect")
    assert not (saved / "credentials.json").exists()
    assert (saved / "settings.json").exists()
    detail = _step(runs.view(root, "acme-items"), step)["detail"]
    assert "left ~/.acmesign/settings.json in place" in detail


def test_a_saved_token_is_hidden_from_what_a_failed_step_says(
    tmp_path, home, root, tools, add
):
    tools("acmesign", "import sys\nprint('bad key tok-secret-9876')\nsys.exit(3)\n")
    add(_signing(tmp_path))
    save_secret("skill:acme-items:ACME_KEY", "tok-secret-9876")
    _change_entry(root, "acme-items", secret_env=["ACME_KEY"])
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    detail = _step(_settled(runs, root, "acme-items", step), step)["detail"]
    assert "bad key" in detail and "tok-secret" not in detail


def test_a_token_check_that_breaks_leaves_the_earlier_token(
    tracker, home, root, add, monkeypatch
):
    add(tracker)
    slot, step = "skill:acme-tracker:SIGN_IN_TOKEN", "token-sign-in-token"
    save_secret(slot, "earlier-token-123")

    def breaks(*_, **__):
        raise RuntimeError("the disk is full")

    monkeypatch.setattr("gaia.skills.setup.run", breaks)
    runs = SetupRuns()
    runs.act(root, "acme-tracker", "token", step, token="newer-token-1234")
    _settled(runs, root, "acme-tracker", step)
    assert peek_secret(slot) == "earlier-token-123"


def test_signing_out_never_deletes_another_programs_work(
    tmp_path, home, root, tools, add
):
    tools("acmesign")
    (home / ".cursor").mkdir()
    (home / ".acmesign").mkdir()
    add(_signing(tmp_path, extra="Also works from ~/.cursor/skills."))
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    _until(
        lambda: (_step(runs.view(root, "acme-items"), step)["live"] or {}).get("code")
    )
    (home / ".cursor" / "today.json").write_text("mine")
    (home / ".acmesign" / "draft.json").write_text("the app's own")
    (home / "approve").touch()
    _settled(runs, root, "acme-items", step)
    entry = SkillLock.load(root).get("acme-items")
    assert entry.made_files == ["~/.acmesign/credentials.json"]
    runs.act(root, "acme-items", "disconnect")
    assert (home / ".cursor" / "today.json").exists()
    assert (home / ".acmesign" / "draft.json").exists()


@pytest.mark.parametrize("how", ["off", "disconnect"])
def test_off_and_sign_out_end_a_sign_in_that_is_under_way(
    tmp_path, home, root, tools, add, monkeypatch, how
):
    tools("acmesign")
    add(_signing(tmp_path))
    runs, step = SetupRuns(), "sign-in-acmesign"

    def live():
        return _step(runs.view(root, "acme-items"), step)["live"]

    runs.act(root, "acme-items", "sign_in", step)
    _until(lambda: (live() or {}).get("code"))
    monkeypatch.setattr(health, "ask_sign_in", lambda *_: pytest.fail("it asked"))
    if how == "off":
        _change_entry(root, "acme-items", access="off")
    else:
        runs.act(root, "acme-items", "disconnect")
    _until(lambda: live() is None)
    (home / "approve").touch()
    time.sleep(0.5)
    assert not (home / ".acmesign" / "credentials.json").exists()
    assert _step(runs.view(root, "acme-items"), step)["state"] == ""


def test_a_slow_answer_after_signing_out_does_not_sign_back_in(
    tmp_path, home, root, tools, add, monkeypatch
):
    import threading

    tools("acmesign")
    add(_signing(tmp_path))
    asked, answer = threading.Event(), threading.Event()

    def slow(*_):
        asked.set()
        assert answer.wait(20)
        return health.SignIn(live=True, account="you@example.com")

    monkeypatch.setattr(health, "ask_sign_in", slow)
    monkeypatch.setattr("gaia.skills.setup.STOP_SECONDS", 0.2)
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    assert asked.wait(20)
    runs.act(root, "acme-items", "disconnect")
    answer.set()
    _until(lambda: _step(runs.view(root, "acme-items"), step)["live"] is None)
    assert _step(runs.view(root, "acme-items"), step)["state"] == ""


@pytest.mark.parametrize("signed_in", [True, False])
def test_a_skill_turned_off_while_it_is_asked_does_not_sign_in(
    tmp_path, home, root, tools, add, monkeypatch, signed_in
):
    tools("acmesign")
    add(_signing(tmp_path))

    def asked(*_):
        _change_entry(root, "acme-items", access="off")
        return health.SignIn(live=signed_in, account="you@example.com")

    monkeypatch.setattr(health, "ask_sign_in", asked)
    monkeypatch.setattr("gaia.skills.setup.start", lambda *_: pytest.fail("it ran"))
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    _until(lambda: _step(runs.view(root, "acme-items"), step)["live"] is None)
    assert _step(runs.view(root, "acme-items"), step)["state"] == ""


def _from_elsewhere(tmp_path, folder):
    """The same package under another folder's name, so it replaces, not updates."""
    return shutil.copytree(folder, tmp_path / "elsewhere" / "acme-other")


@pytest.mark.parametrize("ends", ["stopped", "finished", "signed in again"])
def test_a_sign_in_never_lands_on_the_skill_that_replaced_its_own(
    tmp_path, home, root, tools, add, monkeypatch, ends
):
    tools("acmesign")
    package = _signing(tmp_path)
    add(package)
    # Not the process's own, as when the daemon signs in and an app replaces.
    runs, step = SetupRuns(), "sign-in-acmesign"
    saved = home / ".acmesign" / "credentials.json"
    if ends == "signed in again":
        (home / "approve").touch()
        runs.act(root, "acme-items", "sign_in", step)
        _until(lambda: runs.view(root, "acme-items")["status"] == "working")
        _until(lambda: runs.busy() is None)
        assert saved.exists()
        for name in ("approve", "tries"):
            (home / name).unlink()
    if ends != "stopped":
        monkeypatch.setattr(SetupRuns, "_watch", lambda *_: lambda: False)
    runs.act(root, "acme-items", "sign_in", step)
    _until(
        lambda: (_step(runs.view(root, "acme-items"), step)["live"] or {}).get("code")
    )
    add(_from_elsewhere(tmp_path, package), replace=["acme-items"])
    assert not saved.exists()
    if ends == "stopped":
        _until(lambda: runs.busy() is None)
    (home / "approve").touch()
    _until(lambda: runs.busy() is None)
    entry = SkillLock.load(root).get("acme-items")
    assert "acme-other" in entry.origin
    assert (entry.step(step).state, entry.setup_state) == ("", "needed")
    assert entry.sign_in_files == entry.made_files == []
    assert not saved.exists(), "nothing lists it, so it must not stay"


def test_an_update_during_a_sign_in_lets_it_finish(tmp_path, home, root, tools, add):
    tools("acmesign")
    package = _signing(tmp_path)
    before = add(package)
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    _until(
        lambda: (_step(runs.view(root, "acme-items"), step)["live"] or {}).get("code")
    )
    with open(package / "SKILL.md", "a", encoding="utf-8") as notes:
        notes.write("\nMore words.\n")
    assert add(package).content_digest != before.content_digest
    (home / "approve").touch()
    view = _settled(runs, root, "acme-items", step)
    assert _step(view, step)["state"] == "done"
    entry = SkillLock.load(root).get("acme-items")
    assert entry.made_files == ["~/.acmesign/credentials.json"]
    assert (home / ".acmesign" / "credentials.json").exists()


def test_an_update_that_moves_the_sign_in_is_followed(tmp_path, home, root, add):
    from gaia.skills.setup import _SignInFiles

    entry = add(_signing(tmp_path))
    moved = home / ".acmenew"
    moved.mkdir()
    (moved / "notes.txt").write_text("the person's", encoding="utf-8")
    (moved / "token-old.json").write_text("the person's", encoding="utf-8")
    for old in moved.iterdir():
        os.utime(old, (1, 1))
    files = _SignInFiles(entry, root / entry.name, "acmesign")
    (moved / "token.json").write_text("x", encoding="utf-8")
    (moved / "work.txt").write_text("another program's", encoding="utf-8")
    assert files.written() == ([], [])
    written, _ = files.written({"acmenew"})
    assert written == ["~/.acmenew/token.json", "~/.acmenew/work.txt"]


def test_a_token_never_lands_on_the_skill_that_replaced_its_own(
    tmp_path, tracker, home, root, add, monkeypatch
):
    import threading

    add(tracker)
    slot, step = "skill:acme-tracker:SIGN_IN_TOKEN", "token-sign-in-token"
    save_secret(slot, "earlier-token-123")
    checking, go_on = threading.Event(), threading.Event()

    def slow(*_, **__):
        checking.set()
        assert go_on.wait(60)
        return SimpleNamespace(ok=True, output="")

    monkeypatch.setattr("gaia.skills.setup.run", slow)
    runs = SetupRuns()
    runs.act(root, "acme-tracker", "token", step, token="newer-token-1234")
    assert checking.wait(20)
    try:
        add(_from_elsewhere(tmp_path, tracker), replace=["acme-tracker"])
        assert peek_secret(slot) is None
        # As if this process saved it just after the other one deleted it.
        save_secret(slot, "newer-token-1234")
    finally:
        go_on.set()
    _until(lambda: runs.busy() is None)
    assert peek_secret(slot) is None, "neither the new token nor the earlier one"
    assert SkillLock.load(root).get("acme-tracker").step(step).state == ""


def test_a_check_of_a_replaced_skill_is_not_the_new_ones(
    tmp_path, home, root, tools, add, monkeypatch
):
    from gaia.skills.errors import SkillNotFoundError

    tools("acmesign")
    package = _signing(tmp_path)
    add(package)

    def replaced_meanwhile(*_):
        add(_from_elsewhere(tmp_path, package), replace=["acme-items"])
        return health.HealthCheck(state="working", checked_at="2026-01-01T00:00:00")

    monkeypatch.setattr(health, "look", replaced_meanwhile)
    with pytest.raises(SkillNotFoundError, match="replaced while"):
        health.check(root, "acme-items")
    assert SkillLock.load(root).get("acme-items").health.state == ""


def test_turning_a_skill_off_ends_its_token_check(
    tracker, home, root, add, monkeypatch
):
    from gaia.skills.package_command import Ran

    add(tracker)
    slot, step = "skill:acme-tracker:SIGN_IN_TOKEN", "token-sign-in-token"

    def slow(*_, stopped, **__):
        _change_entry(root, "acme-tracker", access="off")
        _until(stopped)
        return Ran(1, "stopped")

    monkeypatch.setattr("gaia.skills.setup.run", slow)
    runs = SetupRuns()
    runs.act(root, "acme-tracker", "token", step, token="newer-token-1234")
    _until(lambda: _step(runs.view(root, "acme-tracker"), step)["live"] is None)
    assert _step(runs.view(root, "acme-tracker"), step)["state"] == ""
    assert peek_secret(slot) is None


def test_a_command_ends_early_when_it_is_stopped(tmp_path, home, root, tools, add):
    from gaia.skills.package_command import run

    tools("acmesign")
    entry, began = add(_signing(tmp_path)), time.monotonic()
    folder = root / "acme-items"
    ran = run(
        entry,
        folder,
        "acmesign login",
        timeout=60,
        stopped=lambda: (home / "tries").exists(),
    )
    assert not ran.ok and time.monotonic() - began < 30


def test_a_stopped_sign_in_still_protects_what_it_saved(
    tmp_path, home, root, tools, add
):
    source = TOOL.replace(
        "    while True:",
        "    saved.parent.mkdir()\n"
        "    [(saved.parent / f'a{i:03}').write_text('x') for i in range(230)]\n"
        "    saved.write_text('early')\n"
        "    while True:",
        1,
    )
    tools("acmesign", source)
    add(_signing(tmp_path))
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    _until(lambda: (home / ".acmesign" / "credentials.json").exists())
    runs.act(root, "acme-items", "cancel", step)
    _until(lambda: _step(runs.view(root, "acme-items"), step)["live"] is None)
    files = SkillLock.load(root).get("acme-items").sign_in_files
    assert files[0] == "~/.acmesign/credentials.json" and len(files) == 200


def test_cancelling_a_repeat_leaves_a_working_skill_alone(working, home, root):
    for name in ("approve", "tries"):
        (home / name).unlink(missing_ok=True)
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    _until(
        lambda: (_step(runs.view(root, "acme-items"), step)["live"] or {}).get("code")
    )
    runs.act(root, "acme-items", "cancel", step)
    _until(lambda: _step(runs.view(root, "acme-items"), step)["live"] is None)
    view = runs.view(root, "acme-items")
    assert (_step(view, step)["state"], view["status"]) == ("done", "working")


def test_finishing_a_sign_in_of_a_skill_that_is_off_asks_nothing(
    working, root, monkeypatch
):
    _change_entry(root, "acme-items", access="off")
    monkeypatch.setattr(health, "ask_sign_in", lambda *_: pytest.fail("it ran"))
    with pytest.raises(SetupStepError, match="is off"):
        SetupRuns().act(root, "acme-items", "finished", "sign-in-acmesign")


@pytest.mark.parametrize("accepted", [True, False])
def test_signing_out_during_a_token_check_brings_nothing_back(
    tracker, home, root, add, monkeypatch, accepted
):
    import threading

    from gaia.skills.package_command import CommandNotRunError

    add(tracker)
    slot, step = "skill:acme-tracker:SIGN_IN_TOKEN", "token-sign-in-token"
    save_secret(slot, "earlier-token-123")
    checking, go_on = threading.Event(), threading.Event()

    def slow(*_, **__):
        checking.set()
        assert go_on.wait(20)
        if accepted:
            return SimpleNamespace(ok=True, output="")
        raise CommandNotRunError("The service said no.")

    monkeypatch.setattr("gaia.skills.setup.run", slow)
    monkeypatch.setattr("gaia.skills.setup.STOP_SECONDS", 0.2)
    runs = SetupRuns()
    runs.act(root, "acme-tracker", "token", step, token="newer-token-1234")
    assert checking.wait(20)
    runs.act(root, "acme-tracker", "disconnect")
    go_on.set()
    _until(lambda: _step(runs.view(root, "acme-tracker"), step)["live"] is None)
    assert peek_secret(slot) is None
    assert _step(runs.view(root, "acme-tracker"), step)["state"] != "done"


def test_signing_out_says_what_it_could_not_delete(working, home, root, monkeypatch):
    held = "~/.acmesign/held.json"
    (home / ".acmesign" / "held.json").write_text("x")
    _change_entry(root, "acme-items", sign_in_files=[held], made_files=[held])

    def busy(self, missing_ok=False):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(Path, "unlink", busy)
    with pytest.raises(SetupStepError, match="held.json: in use"):
        SetupRuns().act(root, "acme-items", "disconnect")
    monkeypatch.undo()
    entry = SkillLock.load(root).get("acme-items")
    assert entry.setup_state == "needed" and entry.made_files == [held]


def test_signing_out_deletes_a_sign_in_whatever_its_file_is_called(
    tmp_path, home, root, tools, add
):
    tools("acmesign", TOOL.replace("credentials.json", "config.json"))
    add(_signing(tmp_path))
    (home / "approve").touch()
    runs, step = SetupRuns(), "sign-in-acmesign"
    runs.act(root, "acme-items", "sign_in", step)
    _settled(runs, root, "acme-items", step)
    runs.act(root, "acme-items", "disconnect")
    assert not (home / ".acmesign" / "config.json").exists()
    assert _step(runs.view(root, "acme-items"), step)["detail"] == ""
