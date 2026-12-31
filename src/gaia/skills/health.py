# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Whether an added skill works, found by looking and never assumed.

Four checks, in order: its files are what was reviewed, its programs are where setup
found them, its sign-in is live, and one listed read against the real service
answers. A check that fails stops the ones after it. Only each check's result and a
short reason are stored, never what the read returned.

:func:`check` runs at the end of setup and when a person asks, never on a timer.
Between checks the skill's own commands in chats are the evidence
(:func:`with_evidence`), so GAIA asks the service nothing extra.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from gaia.logger import get_logger
from gaia.skills.errors import SkillNotFoundError
from gaia.skills.link import same_skill
from gaia.skills.lock import (
    ACCESS_OFF,
    COMMAND_KINDS,
    HEALTH_NOT_WORKING,
    HEALTH_SIGNED_OUT,
    HEALTH_WORKING,
    KIND_READ,
    SETUP_FAILED,
    SETUP_NEEDED,
    STEP_DONE,
    STEP_PROGRAM,
    STEP_RUNTIME,
    STEP_SIGN_IN,
    STEP_SKILL,
    STEP_TEST,
    STEP_TOKEN,
    HealthCheck,
    LockEntry,
    SkillLock,
)
from gaia.skills.package_command import (
    RUNTIME_LABELS,
    CommandNotRunError,
    Ran,
    files_changed,
    find_runtime,
    run,
    said,
    saved_tokens,
    says_signed_out,
)

log = get_logger(__name__)

STATUS_SECONDS = 60.0
TEST_SECONDS = 90.0

#: A check older than this process says nothing about the skill now.
_STARTED = datetime.now(timezone.utc)

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_READ_ONLY = re.compile(
    r"\bread[ -]?only\b|\"(?:read_?only|readOnly)\"\s*:\s*true", re.IGNORECASE
)
_NOT_READ_ONLY = re.compile(
    r"\bnot read[ -]?only\b|read[ -]?only\"?\s*[:=]\s*(?:false|no)", re.I
)

#: The word the apps show for a skill, one per skill (see :func:`status`).
OFF = "off"
SCRIPTS_OFF = "scripts_off"
SETUP_OPEN = "needs_setup"
SETUP_BROKE = "setup_failed"
WAITING_FOR_SKILL = "waiting_for_skill"
UPDATED = "updated"
NOT_CHECKED = "not_checked"
STATUSES = (
    OFF,
    SCRIPTS_OFF,
    UPDATED,
    WAITING_FOR_SKILL,
    SETUP_OPEN,
    SETUP_BROKE,
    NOT_CHECKED,
    HEALTH_WORKING,
    HEALTH_SIGNED_OUT,
    HEALTH_NOT_WORKING,
)

_busy: dict[str, threading.Lock] = {}
_busy_mu = threading.Lock()


def _turn(name: str) -> threading.Lock:
    with _busy_mu:
        return _busy.setdefault(name, threading.Lock())


def has_code(entry: LockEntry) -> bool:
    """Whether the skill ships anything that could run."""
    from gaia.skills.audit.package import SCRIPT_SUFFIXES

    return any(Path(p).suffix.lower() in SCRIPT_SUFFIXES for p in entry.file_digests)


def status(entry: LockEntry, seen: Optional[HealthCheck] = None) -> str:
    """The one word for *entry* now, from what is recorded; runs nothing.

    *seen* is :func:`with_evidence`'s answer, when the caller has the activity list.
    """
    seen = seen or entry.health
    if entry.access == ACCESS_OFF:
        return OFF
    if has_code(entry) and not entry.code_trusted:
        return SCRIPTS_OFF
    if any(s.kind == STEP_SKILL and not s.state for s in entry.setup):
        return WAITING_FOR_SKILL
    if entry.setup_state == SETUP_FAILED:
        return SETUP_BROKE
    if entry.setup_state == SETUP_NEEDED:
        return SETUP_OPEN
    if seen.state == HEALTH_SIGNED_OUT:
        return HEALTH_SIGNED_OUT
    if not seen.state or not _after_start(seen.checked_at):
        return NOT_CHECKED
    return seen.state


def _after_start(at: str) -> bool:
    """Whether *at* is since GAIA started; an older look says nothing about now."""
    try:
        return datetime.fromisoformat(at) >= _STARTED.replace(microsecond=0)
    except (TypeError, ValueError):
        return False


def _result(check_id: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"id": check_id, "ok": ok, "detail": detail}


def _programs(entry: LockEntry) -> dict[str, Any]:
    from gaia.skills.reviewed import sha256_of

    for step in entry.setup:
        if step.kind == STEP_RUNTIME:
            if not find_runtime(step.program):
                label = RUNTIME_LABELS.get(step.program, step.program)
                return _result("program", False, f"{label} isn't installed any more.")
        elif step.kind == STEP_PROGRAM and step.path:
            if not Path(step.path).is_file():
                return _result(
                    "program", False, f"{step.program} isn't at {step.path} any more."
                )
            for command in entry.commands:
                if command.program != step.path or not command.program_sha256:
                    continue
                if sha256_of(Path(step.path)) != command.program_sha256:
                    return _result(
                        "program",
                        False,
                        f"{step.program} was updated since you set this up. Choose "
                        "'I installed it myself' in its setup to use the new version.",
                    )
                break
    return _result("program", True, "")


class SignIn:
    """What a skill's own status command says about its sign-in."""

    def __init__(self, live: Optional[bool], account: str = "", read_only=False):
        #: None when the skill has no command that says.
        self.live = live
        self.account = account
        self.read_only = read_only


def ask_sign_in(entry: LockEntry, directory: Path) -> SignIn:
    """Run the skill's status command, when it has one.

    Raises:
        CommandNotRunError: it has one and it could not be started.
    """
    step = next(
        (s for s in entry.setup if s.kind == STEP_SIGN_IN and s.status_command), None
    )
    if step is None:
        return SignIn(None)
    ran = run(entry, directory, step.status_command, timeout=STATUS_SECONDS)
    if says_signed_out(ran.output):
        return SignIn(False)
    if not ran.ok:
        return SignIn(None)
    email = _EMAIL.search(ran.output)
    return SignIn(
        True,
        email.group(0)[:120] if email else "",
        bool(_READ_ONLY.search(ran.output)) and not _NOT_READ_ONLY.search(ran.output),
    )


def test_step(entry: LockEntry):
    """The step holding the test read, while its command is still listed as a read."""
    step = next((s for s in entry.setup if s.kind == STEP_TEST and s.commands), None)
    if step is None:
        return None
    command = entry.command(step.program)
    return step if command is not None and command.kind == KIND_READ else None


def _found(output: str) -> str:
    """How much a test read returned, without what it was."""
    try:
        data = json.loads(output)
    except ValueError:
        return "It answered."
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        data = lists[0] if len(lists) == 1 else data
    if isinstance(data, list):
        return f"It answered with {len(data)} item{'' if len(data) == 1 else 's'}."
    return "It answered."


def _failure(ran: Ran, secrets: list[str]) -> str:
    if ran.timed_out:
        return "It didn't answer in time. Check your connection, then check again."
    line = said(ran.output, secrets)
    return f"It failed: {line}" if line else f"It failed with code {ran.code}."


def look(entry: LockEntry, directory: Path) -> HealthCheck:
    """Run the four checks on *entry* now. Stores nothing."""
    out = HealthCheck(
        checked_at=datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    def end(state: str) -> HealthCheck:
        out.state = state
        return out

    why = files_changed(entry, directory)
    out.checks.append(_result("files", not why, why))
    if why:
        return end(HEALTH_NOT_WORKING)
    out.checks.append(_programs(entry))
    if not out.checks[-1]["ok"]:
        return end(HEALTH_NOT_WORKING)

    needs = any(s.kind in (STEP_SIGN_IN, STEP_TOKEN) for s in entry.setup)
    try:
        sign_in = ask_sign_in(entry, directory)
        if sign_in.live is False:
            out.checks.append(_result("sign_in", False, "It says you're signed out."))
            return end(HEALTH_SIGNED_OUT)
        if sign_in.live:
            who = f"Signed in as {sign_in.account}" if sign_in.account else "Signed in"
            out.checks.append(
                _result(
                    "sign_in",
                    True,
                    who + (", read-only." if sign_in.read_only else "."),
                )
            )
        step = test_step(entry)
        if step is None:
            # Nothing here can prove it works, so it is never called working.
            if not out.checks[-1]["ok"] or sign_in.live is None:
                out.checks.append(
                    _result("test", False, "It has no lookup GAIA can use as a test.")
                )
                return end("")
            return end(HEALTH_WORKING)
        from gaia.llm.local_only import cloud_blocked

        if entry.hosted_model and cloud_blocked():
            out.checks.append(
                _result("test", False, "It can't run while Local only is on.")
            )
            return end("")
        secrets = list(saved_tokens(entry).values())
        ran = run(entry, directory, step.commands[0], timeout=TEST_SECONDS)
    except CommandNotRunError as exc:
        out.checks.append(_result("test", False, str(exc)))
        return end(HEALTH_NOT_WORKING)
    if not ran.ok and says_signed_out(ran.output):
        out.checks = [c for c in out.checks if c["id"] != "sign_in"]
        out.checks.append(
            _result("sign_in", False, "The service didn't accept its sign-in.")
        )
        return end(HEALTH_SIGNED_OUT)
    if not ran.ok:
        out.checks.append(_result("test", False, _failure(ran, secrets)))
        return end(HEALTH_NOT_WORKING)
    if needs and sign_in.live is None:
        out.checks.append(_result("sign_in", True, "The service accepted its sign-in."))
    out.checks.append(_result("test", True, _found(ran.output)))
    return end(HEALTH_WORKING)


def check(skills_root: Path, name: str) -> LockEntry:
    """Run the four checks on the added skill *name* and store what they found.

    Raises:
        SkillNotFoundError: no added skill of that name.
    """
    root = Path(skills_root)
    with _turn(name):
        entry = SkillLock.load(root).get(name)
        directory = root / name
        if entry is None or not entry.file_digests or not directory.is_dir():
            raise SkillNotFoundError(f"There is no added skill named '{name}'.")
        if entry.access == ACCESS_OFF:
            return entry  # nothing of it runs while it is off
        found = look(entry, directory)
        with SkillLock.locked(root) as lock:
            looked_at, entry = entry, lock.get(name)
            if entry is None or not same_skill(looked_at, entry):
                raise SkillNotFoundError(
                    f"'{name}' was removed or replaced while it was checked."
                )
            entry.health = found
            test = next((s for s in entry.setup if s.kind == STEP_TEST), None)
            if test is not None and found.state == HEALTH_WORKING:
                test.state, test.done_at = STEP_DONE, found.checked_at
            lock.record(entry)
            lock.save()
    log.info("Checked whether skill '%s' works: %s", name, found.state or "unknown")
    return entry


def with_evidence(entry: LockEntry, activity: Sequence[dict[str, Any]]) -> HealthCheck:
    """*entry*'s last check, or what its commands have shown since.

    *activity* is newest first. A lookup that ran means it works and a refused
    sign-in means it is signed out; one other failure may be the question's fault,
    so only two in a row count.
    """
    last = entry.health
    failures = 0
    for line in activity:
        if line.get("kind") not in COMMAND_KINDS or line["at"] <= last.checked_at:
            continue
        if not _after_start(line["at"]):
            break
        found = HealthCheck(checked_at=line["at"])
        if line.get("signed_out"):
            found.state = HEALTH_SIGNED_OUT
            found.checks = [
                _result("sign_in", False, "The service didn't accept its sign-in.")
            ]
        elif line["outcome"] == "ran" and not failures:
            found.state = HEALTH_WORKING
            found.checks = [_result("test", True, "It answered in a chat.")]
        elif line["outcome"] == "failed":
            failures += 1
            if failures < 2:
                continue
            found.state = HEALTH_NOT_WORKING
            found.checks = [
                _result("test", False, "Its last commands failed in a chat.")
            ]
        else:
            continue
        return found
    return last


def check_soon(skills_root: Path, name: str) -> bool:
    """:func:`check` in the background; False when one is already running."""
    turn = _turn(name)
    if turn.locked():
        return False

    def work() -> None:
        try:
            check(skills_root, name)
        except Exception:  # pylint: disable=broad-except
            # A background check has no caller to tell; the skill stays "not checked".
            log.exception("Checking skill '%s' failed", name)

    threading.Thread(target=work, name=f"skill-health-{name}", daemon=True).start()
    return True


__all__ = [
    "STATUSES",
    "SignIn",
    "ask_sign_in",
    "check",
    "check_soon",
    "has_code",
    "look",
    "status",
    "test_step",
    "with_evidence",
]
