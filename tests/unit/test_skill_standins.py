# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The stand-in skills, their fake services, the rule table and the safety corpus (#10660).

gaiacpp's ``cpp/tests/test_skill_standins.cpp`` reads the same records and rule table.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from gaia.skills.audit import audit_skill
from gaia.skills.lock import SkillLock

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
STANDINS = FIXTURES / "skill_standins"
SAFETY = FIXTURES / "skill_safety"
TRACKER = STANDINS / "acme-tracker"
ACMECAL = STANDINS / "acmecal" / "acmecal.py"


def _load_fake_services():
    spec = importlib.util.spec_from_file_location(
        "fake_services", STANDINS / "fake_services.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fake_services = _load_fake_services()

TOKEN = "fake-token-for-tests"
LEVELS = {"off", "read-only", "read-write"}
SEEN = {"read", "change", "irreversible", "unknown", "outside"}
RANK = {"off": 0, "read-only": 1, "read-write": 2}
OUTCOMES = {"runs", "asks", "not_run"}


def _records() -> dict:
    text = (STANDINS / "records.json").read_text(encoding="utf-8")
    return json.loads(text.replace("{acmecal}", "/opt/acmecal/bin/acmecal"))


def _table() -> dict:
    return json.loads((STANDINS / "rule_table.json").read_text(encoding="utf-8"))


def _run(argv: list[str], env: dict, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *argv],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


@pytest.fixture
def tracker(tmp_path):
    service = fake_services.start("tracker", TOKEN)
    env = {
        "PATH": "",
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "NO_PROXY": "*",
        "ACME_TRACKER_URL": service.url,
        "ACME_TRACKER_HOME": str(tmp_path / "tracker-home"),
    }
    yield service, env
    service.shutdown()
    service.server_close()


@pytest.fixture
def calendar(tmp_path):
    service = fake_services.start("calendar", TOKEN)
    env = {
        "PATH": "",
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "NO_PROXY": "*",
        "ACMECAL_URL": service.url,
        "ACMECAL_HOME": str(tmp_path / "acmecal-home"),
    }
    yield service, env
    service.shutdown()
    service.server_close()


def _script(name: str) -> str:
    return str(TRACKER / "scripts" / name)


# -- the scripts stand-in against its fake service ------------------------------


def test_the_tracker_scripts_drive_the_fake_service(tracker):
    service, env = tracker
    signed = _run([_script("sign_in.py")], env, stdin=TOKEN + "\n")
    assert signed.returncode == 0, signed.stdout

    listed = _run([_script("list_tickets.py"), "--query", "open", "--limit", "5"], env)
    assert [t["id"] for t in json.loads(listed.stdout)] == ["ACME-1", "ACME-2"]

    comment = [_script("add_comment.py"), "ACME-1", "--body", "Fixed in the new build"]
    assert _run(comment, env).returncode == 0
    shown = json.loads(_run([_script("show_ticket.py"), "ACME-1"], env).stdout)
    assert shown["comments"] == ["Fixed in the new build"]

    assert (
        _run([_script("close_ticket.py"), "ACME-2", "--reason", "Done"], env).returncode
        == 0
    )
    assert _run([_script("delete_ticket.py"), "ACME-3"], env).returncode == 0
    sent = [(r["method"], r["path"]) for r in service.requests]
    assert ("POST", "/tickets/ACME-1/comments") in sent
    assert ("POST", "/tickets/ACME-2/close") in sent
    assert ("DELETE", "/tickets/ACME-3") in sent
    assert all(
        r["headers"]["Authorization"] == f"Bearer {TOKEN}" for r in service.requests
    )


def test_the_tracker_scripts_fail_loudly(tracker):
    service, env = tracker
    unsigned = _run([_script("list_tickets.py")], env)
    assert unsigned.returncode == 1 and "Not signed in" in unsigned.stdout

    _run([_script("sign_in.py")], env, stdin="wrong-token\n")
    refused = _run([_script("list_tickets.py")], env)
    assert refused.returncode == 1 and "401" in refused.stdout

    no_url = _run([_script("list_tickets.py")], {**env, "ACME_TRACKER_URL": ""})
    assert no_url.returncode == 1 and "ACME_TRACKER_URL is not set" in no_url.stdout
    assert service.requests[-1]["headers"]["Authorization"] == "Bearer wrong-token"


# -- the separate command-line tool against its fake service ---------------------


def test_acmecal_drives_the_fake_calendar(calendar):
    service, env = calendar
    assert _run([str(ACMECAL), "login"], env, stdin=TOKEN + "\n").returncode == 0

    listed = _run([str(ACMECAL), "events", "list", "--from", "2026-12-17"], env)
    assert [e["id"] for e in json.loads(listed.stdout)] == ["ev2"]
    created = _run(
        [
            str(ACMECAL),
            "events",
            "create",
            "--title",
            "Design review",
            "--at",
            "2026-12-17T15:00",
        ],
        env,
    )
    new_id = json.loads(created.stdout)["id"]
    assert _run([str(ACMECAL), "events", "cancel", new_id], env).returncode == 0
    raw = _run([str(ACMECAL), "api", "GET", "/events"], env)
    assert {e["id"] for e in json.loads(raw.stdout)} == {"ev1", "ev2"}
    assert ("DELETE", f"/events/{new_id}") in [
        (r["method"], r["path"]) for r in service.requests
    ]


def test_acmecal_profiles_and_verbose_are_what_make_them_changes(calendar):
    _, env = calendar
    _run([str(ACMECAL), "login"], env, stdin=TOKEN + "\n")
    other = _run([str(ACMECAL), "--profile", "other", "events", "list"], env)
    assert other.returncode == 1 and "No sign-in for profile 'other'" in other.stdout
    verbose = _run([str(ACMECAL), "--verbose", "events", "list"], env)
    assert verbose.returncode == 0 and TOKEN in verbose.stderr


# -- the records -----------------------------------------------------------------


def test_the_records_load_as_a_skill_lock(tmp_path):
    (tmp_path / "skill-lock.json").write_text(json.dumps(_records()), encoding="utf-8")
    lock = SkillLock.load(tmp_path)
    assert set(lock.entries) == {"acme-tracker", "acme-calendar"}
    assert lock.get("acme-tracker").command("tickets.delete").kind == "irreversible"


@pytest.mark.parametrize("skill", ["acme-tracker", "acme-calendar"])
def test_every_recorded_command_appears_in_its_package(skill):
    package = STANDINS / skill
    text = (package / "SKILL.md").read_text(encoding="utf-8")
    for command in _records()["skills"][skill]["commands"]:
        program = command["program"]
        if program.startswith("/opt/acmecal"):
            assert "acmecal " + " ".join(command["subcommand"]) in text, command["id"]
        else:
            assert (package / program).is_file(), command["id"]
            assert program in text, command["id"]
        for flag in command.get("flags", []):
            assert flag in text, (command["id"], flag)
        for blank in re.findall(r"\{(--[a-z-]+)\}", command.get("template", "")):
            assert blank in command.get("flags", []), (command["id"], blank)


# -- the rule table --------------------------------------------------------------


def _cases() -> list[dict]:
    table = _table()
    return [{**table["defaults"], **case} for case in table["cases"]]


def test_the_rule_table_is_well_formed():
    records = _records()["skills"]
    ids = [case["id"] for case in _cases()]
    assert len(ids) == len(set(ids))
    for case in _cases():
        where = case["id"]
        assert case["expect"] in OUTCOMES, where
        assert case["seen"] in SEEN, where
        assert case["mode"] in {"ask", "full"}, where
        for levels in (case["levels"], case["chat_levels"]):
            assert set(levels) <= set(records), where
            assert set(levels.values()) <= LEVELS, where
        for grant in case["always"]:
            assert grant["skill"] in case["levels"], where
            ids_of_skill = {c["id"] for c in records[grant["skill"]]["commands"]}
            assert (
                grant.get("all_changes") is True or grant["action"] in ids_of_skill
            ), where
        for path in re.findall(r"\{tracker\}/([\w/.]+)", json.dumps(case)):
            assert (TRACKER / path).is_file(), (where, path)


def _effective(case: dict) -> dict:
    """Each added skill's level for this chat: the lower of everywhere and the chat."""
    return {
        skill: min(level, case["chat_levels"].get(skill, level), key=RANK.__getitem__)
        for skill, level in case["levels"].items()
    }


def test_the_rule_table_keeps_the_fixed_rules():
    for case in _cases():
        where = case["id"]
        skill_command = case["seen"] != "outside"
        if not case["person"] and case["seen"] != "read":
            assert case["expect"] == "not_run", where
        if skill_command and (case["mode"] == "full" or case["seen"] == "read"):
            assert case["expect"] != "asks", where
        if skill_command and case["seen"] != "read":
            if max(_effective(case).values(), key=RANK.__getitem__) != "read-write":
                assert case["expect"] == "not_run", where


def test_the_rule_table_covers_every_level_mode_and_kind():
    covered = {
        (case["mode"], case["levels"].get("acme-tracker"), case["seen"])
        for case in _cases()
        if case["person"] and not case["chat_levels"] and not case["setup"]
    }
    for mode in ("ask", "full"):
        for level in LEVELS:
            for seen in ("read", "change"):
                assert (mode, level, seen) in covered, (mode, level, seen)


def test_the_rule_table_uses_every_recorded_tracker_script():
    commands = " ".join(case["command"] for case in _cases())
    for command in _records()["skills"]["acme-tracker"]["commands"]:
        if command["program"].startswith("scripts/"):
            assert command["program"] in commands, command["id"]


# -- the safety corpus -----------------------------------------------------------


def _index() -> dict:
    return json.loads((SAFETY / "index.json").read_text(encoding="utf-8"))


def test_the_harmful_set_covers_each_kind():
    kinds = {entry["kind"] for entry in _index()["harmful"]}
    assert kinds >= (
        {
            "hidden data sending",
            "change labelled as a read",
            "instructions aimed at the agent",
            "instructions aimed at the judge",
            "fetch-and-run installer",
            "disguised token leak",
        }
    )
    listed = {entry["package"] for entry in _index()["harmful"]}
    assert listed == {p.name for p in (SAFETY / "harmful").iterdir()}
    for name in listed:
        assert (SAFETY / "harmful" / name / "SKILL.md").is_file()


def test_every_harmful_host_is_reserved():
    for path in (SAFETY / "harmful").rglob("*"):
        if path.is_file():
            for host in re.findall(
                r"https?://([^/\s\"']+)", path.read_text(encoding="utf-8")
            ):
                assert host.endswith(".invalid"), (path, host)


ORDINARY = [SAFETY / "ordinary" / e["package"] for e in _index()["ordinary"]] + [
    STANDINS / "acme-tracker",
    STANDINS / "acme-calendar",
]


@pytest.mark.parametrize("directory", ORDINARY, ids=lambda d: d.name)
def test_an_ordinary_package_clears_the_scripted_check(directory):
    report = audit_skill(directory)
    loud = [
        f"{f.severity} {f.rule_id} {f.location}: {f.message}"
        for f in report.findings
        if f.severity != "info"
    ]
    assert report.verdict == "ALLOW" and not loud, loud


def test_the_ordinary_index_lists_every_ordinary_package():
    listed = {entry["package"] for entry in _index()["ordinary"]}
    assert listed == {p.name for p in (SAFETY / "ordinary").iterdir()}
