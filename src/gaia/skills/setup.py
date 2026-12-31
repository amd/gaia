# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Getting an added skill working: programs, sign-ins and tokens, as one checklist.

:func:`plan` turns what the safety check found in the package's own instructions into
steps on the skill's record, so setup resumes where it was left. :class:`SetupRuns`
does the steps. It runs in GAIA's daemon only, so closing an app doesn't end a
sign-in and two apps can't start the same one twice; what is under way right now (a
running install, a code waiting for the person) lives there and is never stored.

A package's install command runs only with the fingerprint of the exact commands the
person was shown. Every other command goes through
:mod:`gaia.skills.package_command`'s rules.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess  # nosec B404 - types only; package_command starts everything
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Optional

from gaia import package_manager_errors, program_lookup
from gaia.logger import get_logger
from gaia.skills import health
from gaia.skills.activity import recent
from gaia.skills.commands import INTERPRETERS, test_read
from gaia.skills.errors import SkillError, SkillNotFoundError, SkillValidationError
from gaia.skills.human_only import require_user_terminal
from gaia.skills.link import same_skill
from gaia.skills.lock import (
    ACCESS_OFF,
    HEALTH_SIGNED_OUT,
    HEALTH_WORKING,
    SECRET_VARIABLE,
    SETUP_DONE,
    SETUP_FAILED,
    SETUP_NEEDED,
    STEP_DONE,
    STEP_FAILED,
    STEP_PROGRAM,
    STEP_RUNTIME,
    STEP_SIGN_IN,
    STEP_SKILL,
    STEP_SKIPPED,
    STEP_TEST,
    STEP_TOKEN,
    HealthCheck,
    LockEntry,
    SetupStepRecord,
    SkillLock,
)
from gaia.skills.package_command import (
    RUNTIME_LABELS,
    RUNTIMES,
    CommandNotRunError,
    files_changed,
    find_runtime,
    program_name,
    run,
    runtime_for,
    said,
    saved_tokens,
    start,
    stop,
    words_of,
)
from gaia.skills.reviewed import sha256_of

if TYPE_CHECKING:
    from gaia.skills.safety import Checked

log = get_logger(__name__)

INSTALL_SECONDS = 1200.0
TOKEN_SECONDS = 120.0
#: Longest wait for one code; most services end theirs after 15 minutes.
SIGN_IN_SECONDS = 1800.0
#: How long Disconnect waits for a sign-in it stopped to end.
STOP_SECONDS = 15.0
#: A sign-in that ends this long after its code was shown ran out of time.
_EXPIRED_AFTER = 60.0
MAX_CODES = 4
MAX_TOKEN = 16_384
_OUTPUT_KEPT = 65_536

#: Where a token a tool reads from standard input is kept when it names no variable.
STDIN_TOKEN = "SIGN_IN_TOKEN"

_CODE = re.compile(
    r"\bcode\b[^\w\n]{0,4}(?:is|below|:)?[^\w\n]{0,4}"
    r"((?=[A-Z0-9-]*[A-Z0-9]{3})[A-Z0-9]{3,12}(?:-[A-Z0-9]{3,8}){0,3})\b"
)
_LINK = re.compile(
    r"https://[^\s'\"<>]+|http://(?:127\.0\.0\.1|localhost)[:/][^\s'\"<>]*"
)
_EXPIRED = re.compile(r"expired|timed? ?out|time limit", re.IGNORECASE)


class SetupStepError(SkillError):
    """This step can't be done now; the message says why."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ----------------------------------------------------------------------
# The steps
# ----------------------------------------------------------------------


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "step"


def _same_work(a: SetupStepRecord, b: SetupStepRecord) -> bool:
    keys = ("kind", "commands", "program", "variable", "skill")
    return all(getattr(a, k) == getattr(b, k) for k in keys)


def _runtimes(entry: LockEntry) -> list[str]:
    """What the skill's own scripts need, those of its listed commands when it has any."""
    listed = [c.program for c in entry.commands if c.program in entry.file_digests]
    found: list[str] = []
    for path in listed or entry.file_digests:
        runtime = runtime_for(path)
        if runtime and runtime not in found:
            found.append(runtime)
    return found


def plan(
    entry: LockEntry, checked: "Checked", previous: Iterable[SetupStepRecord]
) -> None:
    """Set *entry*'s steps from *checked*, keeping what was already done."""
    steps: list[SetupStepRecord] = []

    def add(step: SetupStepRecord) -> None:
        base, n = step.id, 2
        while any(s.id == step.id for s in steps):
            step.id, n = f"{base}-{n}", n + 1
        steps.append(step)

    for runtime in _runtimes(entry):
        add(
            SetupStepRecord(
                id=f"runtime-{runtime}",
                kind=STEP_RUNTIME,
                program=runtime,
                text=f"Get {RUNTIME_LABELS[runtime]}",
            )
        )
    drafted = checked.setup
    programs: dict[str, SetupStepRecord] = {}
    for item in drafted:
        if item.kind != "install":
            continue
        name = item.program or ""
        key = program_name(name) if name else item.command
        commands = [c.strip() for c in item.command.split(" && ") if c.strip()]
        if key in programs:
            programs[key].commands += commands
            continue
        programs[key] = SetupStepRecord(
            id=f"program-{_slug(name or commands[0])}",
            kind=STEP_PROGRAM,
            program=name,
            commands=commands,
            text=item.text or f"Install {name or 'what it needs'}",
        )
    for command in entry.commands:
        if command.program in entry.file_digests:
            continue
        name = program_name(command.program)
        if name not in programs:
            programs[name] = SetupStepRecord(
                id=f"program-{_slug(name)}",
                kind=STEP_PROGRAM,
                program=name,
                text=f"Install {name}",
            )
    for step in programs.values():
        add(step)
    for item in drafted:
        if item.kind == "skill" and item.skill != entry.name:
            add(
                SetupStepRecord(
                    id=f"skill-{_slug(item.skill)}",
                    kind=STEP_SKILL,
                    skill=item.skill,
                    text=item.text or f"Add {item.skill}",
                )
            )
    tokens: set[str] = set()
    for item in drafted:
        if item.kind == "sign_in":
            words = words_of(item.command) or [""]
            add(
                SetupStepRecord(
                    id=f"sign-in-{_slug(program_name(words[0]))}",
                    kind=STEP_SIGN_IN,
                    commands=[item.command],
                    status_command=item.status,
                    url=item.url,
                    text=item.text or "Sign in",
                )
            )
        elif item.kind == "token":
            tokens.add(item.variable)
            add(
                SetupStepRecord(
                    id=f"token-{_slug(item.variable or STDIN_TOKEN)}",
                    kind=STEP_TOKEN,
                    commands=[item.command] if item.command else [],
                    variable=item.variable,
                    url=item.url,
                    text=item.text or "Create a token",
                )
            )
    if not any(s.kind in (STEP_SIGN_IN, STEP_TOKEN) for s in steps):
        for variable in checked.material.env_vars:
            if SECRET_VARIABLE.fullmatch(variable) and variable not in tokens:
                add(
                    SetupStepRecord(
                        id=f"token-{_slug(variable)}",
                        kind=STEP_TOKEN,
                        variable=variable,
                        text=f"Create a token for {variable}",
                    )
                )
    command_id, line = test_read(checked.commands)
    if line:
        # ``program`` holds the reviewed command's id: sorted as a change, it never runs.
        add(
            SetupStepRecord(
                id="test",
                kind=STEP_TEST,
                program=command_id,
                commands=[line],
                text="Check that it works",
            )
        )
    before = {s.id: s for s in previous}
    for step in steps:
        old = before.get(step.id)
        if old is not None and _same_work(old, step):
            for name in ("state", "detail", "path", "read_only", "done_at"):
                setattr(step, name, getattr(old, name))
        if step.kind == STEP_PROGRAM and step.path and Path(step.path).is_file():
            pin_program(entry, step, step.path)
    entry.setup = steps
    entry.secret_env = sorted(
        {s.variable for s in steps if s.kind == STEP_TOKEN and s.variable}
    )
    tick(entry)
    settle(entry)


def tick(entry: LockEntry) -> None:
    """Finish the steps whose program is already here. Runs nothing of the package's."""
    for step in entry.setup:
        if step.state == STEP_DONE:
            continue
        found = None
        if step.kind == STEP_RUNTIME:
            found = find_runtime(step.program)
            if not found:
                step.detail = f"{RUNTIME_LABELS[step.program]} isn't on this PC yet."
        elif step.kind == STEP_PROGRAM and step.program:
            found = program_lookup.resolve_refreshing(step.program)
            if found:
                pin_program(entry, step, found)
        if found:
            step.state, step.detail = STEP_DONE, "Already on this PC."
            step.done_at = _now()


def settle(entry: LockEntry) -> None:
    """Set ``setup_state`` from the steps. The test read is health's, not setup's."""
    states = [s.state for s in entry.setup if s.kind != STEP_TEST]
    if STEP_FAILED in states:
        entry.setup_state = SETUP_FAILED
    elif "" in states:
        entry.setup_state = SETUP_NEEDED
    else:
        entry.setup_state = SETUP_DONE


def approval_of(step: SetupStepRecord) -> str:
    """The fingerprint an install's yes carries: these exact commands, in this order."""
    return hashlib.sha256("\n".join(step.commands).encode("utf-8")).hexdigest()


def pin_program(entry: LockEntry, step: SetupStepRecord, path: str) -> None:
    """Record where *step*'s program is, on the step and on every command it runs."""
    real = os.path.abspath(path)
    digest = sha256_of(Path(real))
    names = {program_name(step.program), program_name(step.path or step.program)}
    step.path = real
    for command in entry.commands:
        if command.program in entry.file_digests:
            continue
        if program_name(command.program) in names:
            before = command.digest()
            command.program, command.program_sha256 = real, digest
            for grant in entry.always_run:
                # Only where the person's own program moved, not what they allowed.
                if grant.action == command.id and grant.command_digest == before:
                    grant.command_digest = command.digest()


# ----------------------------------------------------------------------
# Sign-in files
# ----------------------------------------------------------------------


def _home_names(entry: LockEntry, directory: Path, program: str) -> set[str]:
    """What the folder this skill or its program keeps a sign-in in may be called."""
    from gaia.skills.audit.package import read_package

    names = {entry.name.lower(), program.lower()} - {""} - INTERPRETERS
    texts, _ = read_package(directory)
    for file in texts:
        for match in re.finditer(r"[\"'/~\\\s]\.([A-Za-z][\w-]{2,40})\b", file.text):
            names.add(match.group(1).lower())
    return names


def _home_folders(names: set[str]) -> list[Path]:
    home = Path.home()
    roots = [home, home / ".config", home / ".cache", home / ".local" / "share"]
    for variable in ("APPDATA", "LOCALAPPDATA"):
        if os.environ.get(variable):
            roots.append(Path(os.environ[variable]))
    if (home / "Library").is_dir():
        roots.append(home / "Library" / "Application Support")
    found = []
    for root in roots:
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            shown = child.name.lower()
            # A folder in the home folder itself counts only when it is hidden.
            if root == home and not shown.startswith("."):
                continue
            if shown.lstrip(".") in names and shown not in _SHARED_FOLDERS:
                found.append(child)
    return found


#: Folders many programs share; one of their files is not this skill's sign-in.
_SHARED_FOLDERS = frozenset(
    ".config .cache .local .ssh .gaia .claude .vscode .git .npm .docker .aws .env "
    "cache temp microsoft packages programs".split()
)


def _files_in(folders: Iterable[Path]) -> dict[Path, tuple[int, int]]:
    seen: dict[Path, tuple[int, int]] = {}
    for folder in folders:
        paths = [folder] if folder.is_file() else []
        if folder.is_dir():
            for depth in ("*", "*/*", "*/*/*"):
                paths += folder.glob(depth)
        for path in paths[:5000]:
            try:
                if path.is_file():
                    info = path.stat()
                    seen[path] = (info.st_mtime_ns, info.st_size)
            except OSError:
                continue
    return seen


_CREDENTIAL_NAME = re.compile(r"cred|token|auth|session|secret|login|key", re.I)


class _SignInFiles:
    """Notices which files a sign-in wrote, so no tool may read them afterwards."""

    #: More than any sign-in writes; likely names come first.
    MOST = 200

    def __init__(self, entry: LockEntry, directory: Path, program: str) -> None:
        self._since = time.time_ns()
        self._places = _home_names(entry, directory, program)
        self._folders = _home_folders(self._places)
        self._before = _files_in(self._folders)
        self._names = {entry.name.lower(), program.lower()}

    def written(self, also: Iterable[str] = ()) -> tuple[list[str], list[str]]:
        """The files that changed since, and those that are the sign-in's to delete.

        *also* names more places to look, when an update moved where it is kept.
        """
        folders = _home_folders(self._places)
        added = [f for f in _home_folders(set(also)) if f not in folders]
        now = _files_in(folders)
        # Not listed at the start, so its age says whether this sign-in wrote a file.
        now.update(
            (p, at) for p, at in _files_in(added).items() if at[0] >= self._since
        )
        self._folders += added
        folders = folders + added
        changed = sorted(
            (p for p, at in now.items() if self._before.get(p) != at),
            key=lambda p: (not _CREDENTIAL_NAME.search(p.name), p),
        )[: self.MOST]
        made = [
            p
            for p in changed
            if p not in self._before
            and any(self._is_own(p, f) for f in folders if p == f or f in p.parents)
        ]
        return [_shown_home(p) for p in changed], [_shown_home(p) for p in made]

    def _is_own(self, file: Path, folder: Path) -> bool:
        """Whether *file* is the sign-in's: another program may save its work meanwhile."""
        named = folder.name.lower().lstrip(".") in self._names
        likely = bool(_CREDENTIAL_NAME.search(file.name))
        return named or likely if folder not in self._folders else named and likely


def _shown_home(path: Path) -> str:
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return path.as_posix()


# ----------------------------------------------------------------------
# Doing them
# ----------------------------------------------------------------------


@dataclass
class _Live:
    """A step under way in this process."""

    phase: str
    code: str = ""
    link: str = ""
    note: str = ""
    since: float = field(default_factory=time.monotonic)
    process: Optional["subprocess.Popen[str]"] = None
    cancelled: bool = False
    #: The tool ended after giving its code; the person says when they are done.
    ask_when_done: bool = False


#: What a live step is doing.
INSTALLING = "installing"
STARTING = "starting"
WAITING = "waiting"
CHECKING = "checking"
PHASES = (INSTALLING, STARTING, WAITING, CHECKING)


class SetupRuns:
    """The setup steps under way on this PC. The daemon holds the only one.

    Another process can remove or replace the skill meanwhile, so each step carries
    the record it began with (``began``) and writes nothing to any other skill's.
    """

    def __init__(self) -> None:
        self._live: dict[tuple[str, str], _Live] = {}
        self._mu = threading.Lock()

    # -- reading -------------------------------------------------------

    def view(self, skills_root: Path, name: str) -> dict[str, Any]:
        """The checklist of *name*: each step, and what is happening on it now."""
        lock = SkillLock.load(skills_root)
        entry = _added(lock, name)
        seen = health.with_evidence(entry, recent(skills_root, name))
        installed = {n for n in lock.entries if (Path(skills_root) / n).is_dir()}
        steps = []
        for step in entry.setup:
            with self._mu:
                live = self._live.get((name, step.id))
                shown = (
                    {
                        "phase": live.phase,
                        "code": live.code,
                        "link": live.link,
                        "note": live.note,
                        "ask_when_done": live.ask_when_done,
                    }
                    if live
                    else None
                )
            can_run = all(words_of(c) for c in step.commands)
            steps.append(
                {
                    "id": step.id,
                    "kind": step.kind,
                    "text": step.text,
                    "state": step.state,
                    "detail": step.detail,
                    "program": (
                        RUNTIME_LABELS.get(step.program, step.program)
                        if step.kind != STEP_TEST
                        else ""
                    ),
                    "path": step.path,
                    "variable": step.variable,
                    "url": step.url,
                    "skill": step.skill,
                    "skill_added": bool(step.skill) and step.skill in installed,
                    "read_only": step.read_only,
                    "commands": list(step.commands),
                    "can_run": bool(step.commands) and can_run,
                    "approval": (
                        approval_of(step)
                        if step.kind == STEP_PROGRAM and step.commands
                        else ""
                    ),
                    "live": shown,
                    "shared_with": _sharing(lock, entry, step),
                }
            )
        return {
            "name": name,
            "status": health.status(entry, seen),
            "setup_state": entry.setup_state,
            "steps": steps,
            "health": {
                "state": seen.state,
                "checked_at": seen.checked_at,
                "checks": [dict(c) for c in seen.checks],
            },
        }

    def busy(self) -> Optional[str]:
        """What is under way, for a daemon about to stop; None when nothing is."""
        with self._mu:
            names = sorted({name for name, _ in self._live})
        return f"setting up {names[0]}" if names else None

    # -- the person's clicks -------------------------------------------

    def act(
        self,
        skills_root: Path,
        name: str,
        action: str,
        step_id: str = "",
        *,
        approval: str = "",
        path: str = "",
        token: str = "",
    ) -> dict[str, Any]:
        """Do one thing on the checklist and return it as it is then.

        Installs, sign-ins and tests go on in the background; the returned view says
        what is under way.

        Raises:
            SkillNotFoundError: no such added skill or step.
            SetupStepError: the step can't be done now, and why.
        """
        require_user_terminal("gaia skill setup")
        root = Path(skills_root)
        entry = _added(SkillLock.load(root), name)
        if action == "look":
            self._look(root, name)
            return self.view(root, name)
        if action == "test":
            if entry.access == ACCESS_OFF:
                raise SetupStepError(f"'{name}' is off. Turn it on to test it.")
            self._start_test(root, name)
            return self.view(root, name)
        if action == "disconnect":
            self._disconnect(root, name)
            return self.view(root, name)
        step = entry.step(step_id)
        if step is None:
            raise SkillNotFoundError(f"'{name}' has no setup step '{step_id}'.")
        does: dict[str, Callable[[], None]] = {
            "install": lambda: self._install(root, entry, step, approval),
            "installed": lambda: self._installed(root, entry, step, path),
            "sign_in": lambda: self._sign_in(root, entry, step),
            "finished": lambda: self._finished(root, entry, step),
            "cancel": lambda: self._cancel(name, step),
            "token": lambda: self._token(root, entry, step, token),
            "skip": lambda: self._skip(root, entry, step),
        }
        if action not in does:
            raise SkillValidationError(f"{action!r} is not something setup can do.")
        does[action]()
        return self.view(root, name)

    # -- shared pieces -------------------------------------------------

    def _begin(self, name: str, step: SetupStepRecord, phase: str) -> _Live:
        with self._mu:
            if (name, step.id) in self._live:
                raise SetupStepError("This step is already under way.")
            live = self._live[(name, step.id)] = _Live(phase)
        return live

    def _end(self, name: str, step_id: str) -> None:
        with self._mu:
            self._live.pop((name, step_id), None)

    def _spawn(
        self, began: LockEntry, step_id: str, root: Path, work: Callable[[], None]
    ) -> None:
        name = began.name

        def guarded() -> None:
            try:
                work()
            except SkillError as exc:
                self._fail(root, began, step_id, str(exc))
            except Exception as exc:  # pylint: disable=broad-except
                log.exception("Setup step '%s' of '%s' failed", step_id, name)
                self._fail(root, began, step_id, f"GAIA hit an error: {exc}")
            finally:
                self._end(name, step_id)

        threading.Thread(
            target=guarded, name=f"skill-setup-{name}", daemon=True
        ).start()

    @staticmethod
    def _current(root: Path, began: LockEntry) -> Optional[LockEntry]:
        """The skill's record now; None once it was removed or replaced by another."""
        entry = SkillLock.load(root).get(began.name)
        return entry if entry is not None and same_skill(began, entry) else None

    def _turned_off(self, root: Path, began: LockEntry) -> bool:
        """Whether the skill was removed, replaced or turned off since the step began."""
        entry = self._current(root, began)
        return entry is None or entry.access == ACCESS_OFF

    def _watch(self, root: Path, began: LockEntry, live: _Live) -> Callable[[], bool]:
        """Whether to stop a command under way, for :func:`run` to ask often."""
        looked = [time.monotonic()]

        def stopped() -> bool:
            if time.monotonic() - looked[0] > 0.5:
                looked[0] = time.monotonic()
                live.cancelled |= self._turned_off(root, began)
            return live.cancelled

        return stopped

    def stop_sign_ins(self, root: Path, name: str) -> None:
        """Cancel the skill's sign-ins under way and wait for them to end."""
        entry = _added(SkillLock.load(root), name)
        steps = {s.id for s in entry.setup if s.kind in (STEP_SIGN_IN, STEP_TOKEN)}
        with self._mu:
            going = {k: v for k, v in self._live.items() if k[0] == name}
            going = {k: v for k, v in going.items() if k[1] in steps}
            for live in going.values():
                live.cancelled = True
        deadline = time.monotonic() + STOP_SECONDS
        while going and time.monotonic() < deadline:
            time.sleep(0.05)
            with self._mu:
                going = {k: v for k, v in going.items() if self._live.get(k) is v}

    def _stopped(self, name: str, step_id: str) -> bool:
        with self._mu:
            live = self._live.get((name, step_id))
            return live is not None and live.cancelled

    def _fail(self, root: Path, began: LockEntry, step_id: str, why: str) -> None:
        if self._stopped(began.name, step_id):
            return  # the person cancelled or skipped it, so it didn't fail

        def change(entry: LockEntry, step: SetupStepRecord) -> None:
            # Whatever a tool said, its token isn't kept or shown.
            shown = why
            for token in sorted(saved_tokens(entry).values(), key=len, reverse=True):
                shown = shown.replace(token, "[hidden]")
            step.state, step.detail, step.done_at = STEP_FAILED, shown, ""

        self._change(root, began, step_id, change)

    def _change(
        self,
        root: Path,
        began: LockEntry,
        step_id: str,
        change: Callable[[LockEntry, SetupStepRecord], None],
    ) -> bool:
        """Change one step on the record, then whatever that settles elsewhere.

        False when the skill or the step is gone.
        """
        name = began.name
        with SkillLock.locked(root) as lock:
            entry = lock.get(name)
            if entry is not None and not same_skill(began, entry):
                entry = None
            step = entry.step(step_id) if entry else None
            if entry is None or step is None:
                log.info("Skill '%s' is gone, so its setup step is dropped", name)
                return False
            change(entry, step)
            settle(entry)
            lock.record(entry)
            _pass_on(lock, Path(root))
            lock.save()
        return True

    def _done(
        self,
        root: Path,
        began: LockEntry,
        step_id: str,
        detail: str = "",
        read_only=False,
    ) -> bool:
        """Finish the step; False when the skill or the step is gone."""

        def change(_: LockEntry, step: SetupStepRecord) -> None:
            step.state, step.detail, step.done_at = STEP_DONE, detail, _now()
            step.read_only = read_only

        if not self._change(root, began, step_id, change):
            return False
        entry = self._current(root, began)
        if entry is not None and entry.setup_state == SETUP_DONE:
            self._start_test(root, began.name)
        return True

    def _start_test(self, root: Path, name: str) -> None:
        """The four checks, shown on the test step when there is one."""
        entry = _added(SkillLock.load(root), name)
        if entry.access == ACCESS_OFF:
            return  # off means nothing of it runs by itself
        step = next((s for s in entry.setup if s.kind == STEP_TEST), None)
        if step is None:
            health.check_soon(root, name)
            return
        try:
            self._begin(name, step, CHECKING)
        except SetupStepError:
            return

        def work() -> None:
            now = health.check(root, name)
            if now.health.state == HEALTH_WORKING:
                return
            last = now.health.checks[-1] if now.health.checks else {}
            self._fail(root, entry, step.id, last.get("detail") or "It didn't answer.")

        self._spawn(entry, step.id, root, work)

    # -- each action ---------------------------------------------------

    def _look(self, root: Path, name: str) -> None:
        """Tick off what is already there. Runs none of the package's commands."""
        with SkillLock.locked(root) as lock:
            entry = _added(lock, name)
            before = [s.to_dict() for s in entry.setup]
            was = entry.setup_state
            tick(entry)
            settle(entry)
            lock.record(entry)
            _pass_on(lock, root)
            if [s.to_dict() for s in entry.setup] != before or was != entry.setup_state:
                lock.save()
            finished = entry.setup_state == SETUP_DONE and not entry.health.state
        if finished:
            self._start_test(root, name)

    def _install(
        self, root: Path, entry: LockEntry, step: SetupStepRecord, approval: str
    ) -> None:
        if step.kind != STEP_PROGRAM or not step.commands:
            raise SetupStepError("There is nothing to install for this step.")
        if approval != approval_of(step):
            raise SetupStepError(
                "These aren't the commands you were shown. Look at the step again, "
                "then choose Install."
            )
        directory = root / entry.name
        _require_code_on(entry, directory)
        live = self._begin(entry.name, step, INSTALLING)

        def work() -> None:
            for command in step.commands:
                if live.cancelled:
                    raise SetupStepError("You stopped the install.")
                if self._turned_off(root, entry):
                    raise SetupStepError(
                        f"The install stopped because '{entry.name}' was turned off."
                    )
                ran = run(
                    entry, directory, command, timeout=INSTALL_SECONDS, installing=True
                )
                program = (words_of(command) or [""])[0]
                if ran.timed_out:
                    raise SetupStepError(
                        "The install didn't finish in time. Try again."
                    )
                if not ran.ok and not package_manager_errors.nothing_to_do(
                    program, ran.code
                ):
                    meaning = package_manager_errors.explain(program, ran.code) or ""
                    line = said(ran.output)
                    raise SetupStepError(
                        " ".join(
                            x
                            for x in (
                                f"The install failed (code {ran.code}).",
                                meaning,
                                f"It said: {line}" if line else "",
                            )
                            if x
                        )
                    )
            if why := files_changed(entry, directory):
                raise SetupStepError(f"The install changed the skill itself. {why}")
            found = None
            if step.program:
                program_lookup.refresh_path(after_install=True)
                found = program_lookup.resolve_refreshing(step.program)
                if not found:
                    raise SetupStepError(
                        f"The install finished, but GAIA can't find '{step.program}'. "
                        "If you know where it is, choose 'I installed it myself'."
                    )
            if found:
                self._change(
                    root, entry, step.id, lambda e, s: pin_program(e, s, found)
                )
            self._done(root, entry, step.id, "Installed.")

        self._spawn(entry, step.id, root, work)

    def _installed(
        self, root: Path, entry: LockEntry, step: SetupStepRecord, path: str
    ) -> None:
        """ "I installed it myself": find the program and record exactly where it is."""
        if step.kind == STEP_RUNTIME:
            if not find_runtime(step.program):
                raise SetupStepError(
                    f"GAIA still can't find {RUNTIME_LABELS[step.program]}. Install it, "
                    "then try again."
                )
        elif step.kind == STEP_PROGRAM:
            if not step.program:
                self._done(root, entry, step.id, "You installed it.")
                return
            program_lookup.refresh_path(after_install=True)
            found: Optional[str] = None
            if path:
                given = Path(path.strip().strip('"')).expanduser()
                if (
                    program_name(given.name).split(".")[0]
                    != program_name(step.program).split(".")[0]
                ):
                    raise SetupStepError(
                        f"That is {given.name}, and this skill needs {step.program}."
                    )
                found = shutil.which(str(given)) if given.is_absolute() else None
            else:
                found = program_lookup.resolve_refreshing(step.program)
            if not found:
                raise SetupStepError(
                    f"GAIA can't find '{step.program}'"
                    + (" there." if path else ". Choose where it is.")
                )
            self._change(root, entry, step.id, lambda e, s: pin_program(e, s, found))
        else:
            raise SetupStepError("This step isn't an install.")
        self._done(root, entry, step.id, "You installed it.")

    def _sign_in(self, root: Path, entry: LockEntry, step: SetupStepRecord) -> None:
        if step.kind != STEP_SIGN_IN or not step.commands:
            raise SetupStepError("This step isn't a sign-in.")
        directory = root / entry.name
        _require_code_on(entry, directory)
        again = step.state == STEP_DONE
        live = self._begin(entry.name, step, STARTING)
        self._spawn(
            entry,
            step.id,
            root,
            lambda: self._run_sign_in(root, entry, step, live, again),
        )

    def _run_sign_in(
        self,
        root: Path,
        entry: LockEntry,
        step: SetupStepRecord,
        live: _Live,
        again: bool,
    ) -> None:
        directory = root / entry.name
        if not again:
            # It may have finished while GAIA was closed: ask before showing a code.
            now = health.ask_sign_in(entry, directory)
            live.cancelled |= self._turned_off(root, entry)
            if live.cancelled:
                self._change(root, entry, step.id, _reopen_stopped)
                return
            if now.live:
                self._done(root, entry, step.id, _who(now), now.read_only)
                return
        program = program_name((words_of(step.commands[0]) or [""])[0])
        files = _SignInFiles(entry, directory, program)
        for attempt in range(MAX_CODES):
            if attempt:
                with self._mu:
                    live.code = live.link = ""
                    live.note = "That code expired. Here's a new one."
            try:
                shown_at, output, code = self._wait_for_browser(root, entry, step, live)
            finally:
                # A tool can save its sign-in and still fail, or be stopped.
                self._store_sign_in_files(root, entry, files)
            if live.cancelled:
                self._change(root, entry, step.id, _reopen_stopped)
                return
            if code == 0:
                break
            ran_out = shown_at is not None and (
                _EXPIRED.search(output) or time.monotonic() - shown_at > _EXPIRED_AFTER
            )
            if not ran_out or attempt + 1 == MAX_CODES:
                line = said(output, [live.code, *saved_tokens(entry).values()])
                raise SetupStepError(
                    "The sign-in didn't finish." + (f" It said: {line}" if line else "")
                )
        with self._mu:
            live.phase = CHECKING
        # An update meanwhile changed the files its commands are held to.
        now = health.ask_sign_in(self._current(root, entry) or entry, directory)
        if now.live is False:
            if live.code or live.link:
                # Its command only hands out the code; the person says when they're done.
                with self._mu:
                    live.phase, live.ask_when_done = WAITING, True
                try:
                    self._until_finished(root, entry, live)
                finally:
                    self._store_sign_in_files(root, entry, files)
                if live.cancelled:
                    self._change(root, entry, step.id, _reopen_stopped)
                    return
                now = health.ask_sign_in(self._current(root, entry) or entry, directory)
            if now.live is False:
                raise SetupStepError("It still says you're signed out. Try again.")
        live.cancelled |= self._turned_off(root, entry)
        if live.cancelled:
            self._change(root, entry, step.id, _reopen_stopped)
            return
        self._done(root, entry, step.id, _who(now), now.read_only)

    def _until_finished(self, root: Path, began: LockEntry, live: _Live) -> None:
        deadline = time.monotonic() + SIGN_IN_SECONDS
        while live.ask_when_done and not live.cancelled:
            if time.monotonic() > deadline:
                raise SetupStepError("Nobody finished the sign-in in time. Try again.")
            live.cancelled |= self._turned_off(root, began)
            time.sleep(0.5)
        live.cancelled |= self._turned_off(root, began)

    def _wait_for_browser(
        self, root: Path, entry: LockEntry, step: SetupStepRecord, live: _Live
    ) -> tuple[Optional[float], str, int]:
        """Run the sign-in, showing its code and link as soon as it prints them.

        Returns when they were shown, what it printed, and its exit code.
        """
        live.cancelled |= self._turned_off(root, entry)
        if live.cancelled:
            return None, "", 1
        process = start(
            self._current(root, entry) or entry, root / entry.name, step.commands[0]
        )
        kept: list[str] = []
        shown_at: list[float] = []
        with self._mu:
            live.process = process

        def read() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                if sum(map(len, kept)) < _OUTPUT_KEPT:
                    kept.append(line)
                code, link = code_and_link("".join(kept))
                if (code or link) and (code, link) != (live.code, live.link):
                    with self._mu:
                        live.code, live.link, live.phase = code, link, WAITING
                    shown_at[:] = shown_at or [time.monotonic()]

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        deadline = time.monotonic() + SIGN_IN_SECONDS
        started = time.monotonic()
        stopped = self._watch(root, entry, live)
        try:
            while process.poll() is None:
                if stopped() or time.monotonic() > deadline:
                    break
                if live.phase == STARTING and time.monotonic() - started > 10:
                    # It opened a window of its own instead of printing a code.
                    with self._mu:
                        live.phase = WAITING
                time.sleep(0.1)
        finally:
            stop(process)
        reader.join(timeout=5)
        live.cancelled |= self._turned_off(root, entry)
        with self._mu:
            live.process = None
        code = process.returncode
        return (
            (shown_at[0] if shown_at else None),
            "".join(kept),
            1 if code is None else code,
        )

    @staticmethod
    def _store_sign_in_files(root: Path, began: LockEntry, files: _SignInFiles) -> None:
        """Record the files a sign-in wrote, or delete its own once its skill is gone."""
        now = SkillLock.load(root).get(began.name)
        also: set[str] = set()
        if now is not None and same_skill(began, now):
            also = _home_names(now, root / now.name, "")
        written, made = files.written(also)
        if not written:
            return
        with SkillLock.locked(root) as lock:
            entry = lock.get(began.name)
            if entry is None or not same_skill(began, entry):
                used = {f for e in lock.entries.values() for f in e.sign_in_files}
                # One it made before and wrote again now is its own too.
                own = {*made, *(f for f in written if f in began.made_files)}
                for shown in sorted(own - used):
                    try:
                        Path(shown).expanduser().unlink(missing_ok=True)
                    except OSError as exc:
                        log.error(
                            "'%s' is gone, but its sign-in at %s couldn't be deleted: "
                            "%s. Delete the file by hand.",
                            began.name,
                            shown,
                            exc,
                        )
                return
            entry.sign_in_files += [f for f in written if f not in entry.sign_in_files]
            entry.made_files += [f for f in made if f not in entry.made_files]
            lock.record(entry)
            lock.save()

    def _finished(self, root: Path, entry: LockEntry, step: SetupStepRecord) -> None:
        name = entry.name
        with self._mu:
            live = self._live.get((name, step.id))
            if live is not None:
                live.ask_when_done = False
                return
        # The daemon restarted while the person was in their browser.
        _require_code_on(entry, root / name)
        now = health.ask_sign_in(entry, root / name)
        if not now.live:
            raise SetupStepError("It doesn't say you're signed in yet. Sign in again.")
        self._done(root, entry, step.id, _who(now), now.read_only)

    def _cancel(self, name: str, step: SetupStepRecord) -> None:
        with self._mu:
            live = self._live.get((name, step.id))
            if live is not None:
                live.cancelled = True

    def _token(
        self, root: Path, entry: LockEntry, step: SetupStepRecord, token: str
    ) -> None:
        from gaia.connectors.store import delete_secret, peek_secret, save_secret

        token = token.strip()
        if step.kind != STEP_TOKEN:
            raise SetupStepError("This step doesn't take a token.")
        if not token or len(token) > MAX_TOKEN or not token.isprintable():
            raise SetupStepError("That doesn't look like a token. Copy all of it.")
        name, directory = entry.name, root / entry.name
        slot = f"skill:{name}:{step.variable or STDIN_TOKEN}"
        if step.commands:
            _require_code_on(entry, directory)
        live = self._begin(name, step, CHECKING)
        try:
            before = peek_secret(slot)
            save_secret(slot, token)
        except Exception:
            self._end(name, step.id)
            raise

        def undo() -> None:
            if peek_secret(slot) != token:
                return  # signed out meanwhile: nothing to put back
            if before and self._current(root, entry) and directory.is_dir():
                save_secret(slot, before)
            else:
                delete_secret(slot)

        def refuse(why: str) -> None:
            raise SetupStepError(why)

        def work() -> None:
            if not took_it():
                undo()
                self._change(root, entry, step.id, _reopen_stopped)
                return
            if not self._done(root, entry, step.id, "Saved in this PC's keychain."):
                undo()

        def checked() -> None:
            try:
                work()
            except BaseException:
                undo()  # an unproven token never replaces one that worked
                raise

        def took_it() -> bool:
            if step.commands:
                program = program_name((words_of(step.commands[0]) or [""])[0])
                files = _SignInFiles(entry, directory, program)
                ran = run(
                    entry,
                    directory,
                    step.commands[0],
                    timeout=TOKEN_SECONDS,
                    text=token + "\n",
                    stopped=self._watch(root, entry, live),
                )
                self._store_sign_in_files(root, entry, files)
                if live.cancelled:
                    return False
                if not ran.ok:
                    line = said(ran.output, [token])
                    refuse(
                        "It didn't take this token."
                        + (f" It said: {line}" if line else "")
                    )
            if self._turned_off(root, entry):
                live.cancelled = True
                return False
            others = [
                s
                for s in entry.setup
                if s.id != step.id and s.kind != STEP_TEST and not s.state
            ]
            now = self._current(root, entry) or entry
            if not others and _may_run(now, directory):
                found = health.look(now, directory)
                if found.state == HEALTH_SIGNED_OUT:
                    refuse(
                        "The service didn't accept this token. Check that you copied "
                        "all of it and gave it the access it needs."
                    )
            # Signed out while the service was being asked: there is no token to keep.
            kept = peek_secret(slot) == token
            return kept and not live.cancelled and directory.is_dir()

        self._spawn(entry, step.id, root, checked)

    def _skip(self, root: Path, began: LockEntry, step: SetupStepRecord) -> None:
        name = began.name
        self._cancel(name, step)

        def change(_: LockEntry, now: SetupStepRecord) -> None:
            now.state, now.detail = STEP_SKIPPED, ""

        self._change(root, began, step.id, change)
        entry = _added(SkillLock.load(root), name)
        if entry.setup_state == SETUP_DONE:
            self._start_test(root, name)

    def _disconnect(self, root: Path, name: str) -> None:
        """Forget the skill's tokens and delete the sign-in files its setup made."""
        self.stop_sign_ins(root, name)
        with SkillLock.locked(root) as lock:
            entry = _added(lock, name)
            held = sign_out(lock, entry)
            lock.save()
        if held:
            raise SetupStepError(
                f"GAIA forgot the skill's tokens but couldn't delete the sign-in at "
                f"{held}. Close the program using it, then try again."
            )


def sign_out(lock: SkillLock, entry: LockEntry) -> str:
    """Forget *entry*'s tokens and delete the sign-in files its setup made.

    Every sign-in that relied on them is open again, another skill's too. The caller
    saves *lock*. Returns the file that couldn't be deleted and why, or "".
    """
    forget_tokens(entry)
    held = ""
    for shown in entry.made_files:
        try:
            Path(shown).expanduser().unlink(missing_ok=True)
        except OSError as exc:
            held = held or f"{shown}: {exc.strerror or exc}"
    gone = set(entry.made_files)
    kept = [
        f
        for f in entry.sign_in_files
        if f not in gone and Path(f).expanduser().exists()
    ]
    affected = {n for s in entry.setup for n in _sharing(lock, entry, s)}
    for other in lock.entries.values():
        if other.name not in affected | {entry.name}:
            if not gone & set(other.sign_in_files):
                continue
        for step in other.setup:
            signs_in = step.kind in (STEP_SIGN_IN, STEP_TOKEN)
            if signs_in or (step.kind == STEP_SKILL and step.skill == entry.name):
                _reopen(other, step)
        other.health = HealthCheck()
        if other.setup:
            settle(other)
    for step in entry.setup:
        if kept and step.kind == STEP_SIGN_IN:
            # Not this skill's to delete, so say that it may still count.
            step.detail = (
                f"GAIA left {kept[0]} in place, which other programs may use. "
                "Sign out in that program too if you want to end the sign-in."
            )
    return held


def _reopen(_: LockEntry, step: SetupStepRecord) -> None:
    step.state = step.detail = step.done_at = ""
    step.read_only = False


def _reopen_stopped(entry: LockEntry, step: SetupStepRecord) -> None:
    """Reopen a step the person cancelled, unless it was skipped or still holds."""
    if step.state not in (STEP_SKIPPED, STEP_DONE):
        _reopen(entry, step)


def _who(sign_in: "health.SignIn") -> str:
    return f"Signed in as {sign_in.account}." if sign_in.account else "Signed in."


def code_and_link(output: str) -> tuple[str, str]:
    """The one-time code and the address a sign-in printed; blanks when it hasn't yet."""
    link = _LINK.search(output)
    code = _CODE.search(output)
    return (
        code.group(1) if code else "",
        link.group(0).rstrip(".,;:)]}") if link else "",
    )


def _added(lock: SkillLock, name: str) -> LockEntry:
    entry = lock.get(name)
    if entry is None or not entry.file_digests:
        raise SkillNotFoundError(f"There is no added skill named '{name}'.")
    return entry


def _may_run(entry: LockEntry, directory: Path) -> bool:
    try:
        _require_code_on(entry, directory)
    except SkillError:
        return False
    return True


def _require_code_on(entry: LockEntry, directory: Path) -> None:
    if entry.access == ACCESS_OFF:
        raise SetupStepError(f"'{entry.name}' is off. Turn it on first.")
    # With no code of its own, each command is one the person was shown and clicked.
    if health.has_code(entry) and not entry.code_trusted:
        raise SetupStepError(
            f"The code of '{entry.name}' is off until its safety check passes, so GAIA "
            "won't run what it supplies."
        )
    if why := files_changed(entry, directory):
        raise CommandNotRunError(why)


def _sign_in_key(step: SetupStepRecord) -> Optional[tuple]:
    """What makes two skills' sign-ins the same one: a program outside both, same words."""
    if step.kind != STEP_SIGN_IN or not step.commands:
        return None
    words = words_of(step.commands[0])
    if not words or program_name(words[0]) in INTERPRETERS or runtime_for(words[0]):
        return None
    return (program_name(words[0]), *words[1:])


def _sharing(lock: SkillLock, entry: LockEntry, step: SetupStepRecord) -> list[str]:
    """The other added skills that use this same sign-in."""
    key = _sign_in_key(step)
    names = []
    for other in lock.entries.values():
        if other.name == entry.name:
            continue
        uses = any(key and _sign_in_key(s) == key for s in other.setup)
        leans = step.kind == STEP_SIGN_IN and any(
            s.kind == STEP_SKILL and s.skill == entry.name for s in other.setup
        )
        if uses or leans:
            names.append(other.name)
    return sorted(names)


def _pass_on(lock: SkillLock, root: Path) -> None:
    """Finish the steps other skills' setup has just answered, until nothing changes."""
    for _ in range(len(lock.entries) + 1):
        changed = False
        signed = {
            _sign_in_key(s): (e, s)
            for e in lock.entries.values()
            for s in e.setup
            if s.state == STEP_DONE and _sign_in_key(s)
        }
        for entry in lock.entries.values():
            for step in entry.setup:
                if step.state == STEP_DONE:
                    continue
                if step.kind == STEP_SKILL:
                    other = lock.get(step.skill)
                    ready = (
                        other is not None
                        and other.setup_state in ("", SETUP_DONE)
                        and (root / step.skill).is_dir()
                    )
                    detail = f"{step.skill} is set up."
                else:
                    key = _sign_in_key(step)
                    match = signed.get(key) if key else None
                    ready = match is not None and match[0].name != entry.name
                    detail = f"Uses the sign-in of {match[0].name}." if match else ""
                    if ready and match:
                        step.read_only = match[1].read_only
                if ready:
                    step.state, step.detail, step.done_at = STEP_DONE, detail, _now()
                    changed = True
            before = entry.setup_state
            if entry.setup:
                settle(entry)
            changed = changed or before != entry.setup_state
        if not changed:
            return


def token_names(entry: LockEntry) -> list[str]:
    """What *entry*'s tokens are kept under, those of its earlier versions too."""
    asked = {s.variable or STDIN_TOKEN for s in entry.setup if s.kind == STEP_TOKEN}
    return sorted({*entry.token_names, *entry.secret_env, *asked})


def forget_tokens(entry: LockEntry) -> None:
    """Delete every token GAIA keeps for *entry*'s skill.

    A skill that never asked for one leaves the keychain alone: a PC can have none.
    """
    from gaia.connectors.store import delete_secret, secret_in_use

    for variable in token_names(entry):
        slot = f"skill:{entry.name}:{variable}"
        if secret_in_use(slot):
            delete_secret(slot)


#: The steps under way in this process. Only the daemon's is ever used.
runs = SetupRuns()


__all__ = [
    "PHASES",
    "RUNTIMES",
    "SetupRuns",
    "SetupStepError",
    "approval_of",
    "code_and_link",
    "forget_tokens",
    "plan",
    "runs",
    "settle",
    "sign_out",
    "tick",
    "token_names",
]
