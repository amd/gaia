# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Writing a safety check into an added skill's record, and running it again.

:func:`fill_record` stores the result, the command list and each file's fingerprint
when a skill is added. :func:`recheck` runs the check on the installed copy: once a
model is there for a skill added without one, and when the checklist changes. Its
result can turn the skill's code on only if the person agreed to the code when they
added it, and turns the code off when the result got worse.
"""

from __future__ import annotations

import copy
import hashlib
import os
import shutil
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from gaia.logger import get_logger
from gaia.skills import safety
from gaia.skills.commands import COMMANDS_FILENAME, CommandList
from gaia.skills.errors import SkillError, SkillNotFoundError
from gaia.skills.human_only import require_user_terminal
from gaia.skills.lock import (
    ACCESS_OFF,
    ACCESS_READ_ONLY,
    COMMAND_KINDS,
    KIND_READ,
    SAFETY_BLOCKED,
    SAFETY_PASSED,
    SAFETY_REVIEW,
    LockEntry,
    ReviewedCommand,
    SafetyCheck,
    SkillLock,
)
from gaia.skills.package_command import program_name
from gaia.skills.safety import (
    CHECKLIST_VERSION,
    PROVEN_REVIEW_MODELS,
    WHY_RUNNING,
    WHY_TEXT,
    WHY_UNPROVEN,
    Checked,
    Judge,
    check,
    read_material,
)

if TYPE_CHECKING:
    from gaia.skills.capture import PromoteResult
    from gaia.skills.manager import SkillManager

log = get_logger(__name__)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def file_digests(directory: Path) -> dict[str, str]:
    """``sha256:<hex>`` of every file in *directory* but Python's bytecode cache.

    gaiacpp compares the folder with these before it runs a skill's script.
    """
    directory = Path(directory)
    return {
        path.relative_to(directory).as_posix(): sha256_of(path)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
        and not path.is_symlink()
        and "__pycache__" not in path.relative_to(directory).parts
    }


def _pinned(command: ReviewedCommand, digests: dict[str, str]) -> ReviewedCommand:
    """*command* with the fingerprint, and for an installed program the path, it runs."""
    command = copy.deepcopy(command)
    if command.program in digests:
        command.program_sha256 = digests[command.program]
        return command
    found = shutil.which(command.program)
    if found:
        # Not where a link leads: npm's acme is a cli.js, and one launcher serves many.
        path = Path(os.path.abspath(found))
        command.program = str(path)
        command.program_sha256 = sha256_of(path)
    return command


def _same_action(a: ReviewedCommand, b: ReviewedCommand) -> bool:
    return a.id == b.id and _same_program(a, b) and a.subcommand == b.subcommand


def _same_program(a: ReviewedCommand, b: ReviewedCommand) -> bool:
    """The same one by name: an update can move a program to another folder."""
    if a.program == b.program:
        return True
    # A script of the package is known by its place in it; an installed program by name.
    installed = [
        Path(p).is_absolute() or not set(p) & set("/\\") for p in (a.program, b.program)
    ]
    return all(installed) and program_name(a.program) == program_name(b.program)


def _same_command(a: ReviewedCommand, b: ReviewedCommand) -> bool:
    return (
        _same_action(a, b)
        and a.program == b.program
        and a.program_sha256 == b.program_sha256
        and set(a.flags) == set(b.flags)
        and set(a.switches) == set(b.switches)
    )


def _keep_place(command: ReviewedCommand, old: ReviewedCommand) -> None:
    """Where the person said a program is, when it can't be found by its name."""
    if Path(command.program).is_absolute() or not Path(old.program).is_absolute():
        return
    if _same_program(command, old) and Path(old.program).is_file():
        command.program = old.program
        command.program_sha256 = sha256_of(Path(old.program))


def _code(digests: dict[str, str]) -> dict[str, str]:
    """*digests* without the files that only hold words."""
    return {
        path: digest
        for path, digest in digests.items()
        if not path.lower().endswith((".md", ".mdx", ".txt", ".rst"))
        and path != COMMANDS_FILENAME
    }


def apply_commands(
    entry: LockEntry,
    commands: CommandList,
    digests: dict[str, str],
    previous: Optional[LockEntry],
) -> None:
    """Set *entry*'s commands, keeping what the person chose for unchanged ones."""
    entry.commands = [_pinned(c, digests) for c in commands.commands]
    before = {c.id: c for c in previous.commands} if previous else {}
    # A script runs whatever its helpers say, so a yes to it covers them all.
    same_code = bool(previous) and _code(digests) == _code(previous.file_digests)
    scripts = {c.id for c in entry.commands if c.program in digests}
    for command in entry.commands:
        old = before.get(command.id)
        if old:
            _keep_place(command, old)
        if not (old and old.sorted_by_person and _same_action(old, command)):
            continue
        looser = COMMAND_KINDS.index(old.kind) < COMMAND_KINDS.index(command.kind)
        unchanged = _same_command(old, command) and (
            same_code or command.id not in scripts
        )
        if unchanged or not looser:
            command.kind = old.kind
            command.sorted_by_person = True
    now = {c.id: c.digest() for c in entry.commands}
    entry.always_run = [
        grant
        for grant in (previous.always_run if previous else [])
        # "Every change" was a yes to the commands of that version only.
        if not grant.all_changes
        and now.get(grant.action) == grant.command_digest
        and (same_code or grant.action not in scripts)
    ]


def fill_record(
    entry: LockEntry,
    directory: Path,
    checked: Checked,
    previous: Optional[LockEntry],
    *,
    code_agreed: bool,
) -> None:
    """Write *checked* into *entry*, for the skill just copied to *directory*."""
    digests = file_digests(directory)
    entry.file_digests = digests
    entry.goes_online = checked.material.goes_online
    entry.hosted_model = checked.material.hosted_model
    if previous is None or not previous.access:
        # A new skill starts Read-only, also while nothing has sorted its commands.
        entry.access = ACCESS_READ_ONLY
    entry.overlaps = list(checked.material.overlaps)
    entry.safety = checked.record(entry.content_digest)
    entry.safety.code_agreed = code_agreed
    if previous:
        # Its sign-in outlives an update, so the files holding it stay known.
        entry.sign_in_files = list(previous.sign_in_files)
        entry.made_files = list(previous.made_files)
        entry.token_names = _token_names(previous)
    apply_commands(entry, checked.commands, digests, previous)
    _plan_setup(entry, checked, previous.setup if previous else [])


def _token_names(entry: LockEntry) -> list[str]:
    from gaia.skills.setup import token_names

    return token_names(entry)


def _plan_setup(entry: LockEntry, checked: Checked, previous: list) -> None:
    from gaia.skills.setup import plan  # it reads this module's fingerprints

    plan(entry, checked, previous)
    entry.token_names = _token_names(entry)


def _only_unproven(was: SafetyCheck) -> bool:
    """Whether both tiers were clean, but by a model whose review can't clear a skill."""
    clean = was.scripted == was.review == SAFETY_PASSED
    return bool(was.digest) and clean and was.result == SAFETY_REVIEW


def needs_check(entry: LockEntry, model: str = "") -> bool:
    """Whether an added skill's review is missing, outdated, or could now count.

    *model* is the one that would review it now, when that is known.
    """
    was = entry.safety
    if not was.digest or was.scripted == SAFETY_BLOCKED:
        return False
    if not was.review or was.checklist != CHECKLIST_VERSION:
        return True
    return _only_unproven(was) and bool({was.model, model} & PROVEN_REVIEW_MODELS)


def shown_why(entry: LockEntry) -> str:
    """Why *entry*'s skill isn't cleared, as it is now; "" when nothing has checked it.

    A saved "running" only says its review hadn't ended when it was added.
    """
    if sweeper.checking(entry.name):
        return WHY_RUNNING
    return "" if entry.safety.why == WHY_RUNNING else entry.safety.why


def recheck(skills_root: Path, name: str, judge: Optional[Judge]) -> Checked:
    """Run both tiers on the installed skill and store what they say.

    With no answer from the review, an earlier one is kept, unless the scripted check
    is now stricter. If only a proven model was missing, why there was no answer is
    stored as the reason the code stays off.

    Raises:
        SkillNotFoundError: no added skill of that name.
        SkillError: its files changed since it was added, or while this ran.
    """
    require_user_terminal("gaia skill check")
    from gaia.skills.audit.findings import AUDIT_ENGINE, content_digest
    from gaia.skills.format import parse_skill_file
    from gaia.skills.package_command import files_changed

    entry = SkillLock.load(skills_root).get(name)
    directory = Path(skills_root) / name
    if entry is None or not entry.safety.digest or not directory.is_dir():
        raise SkillNotFoundError(
            f"'{name}' was not added from a file, so it has no safety check to run."
        )
    changed = SkillError(
        f"The files of '{name}' changed since you added it. Add it again to have the "
        "new version checked."
    )
    # The content digest leaves cache folders out; the file list doesn't.
    if content_digest(directory) != entry.content_digest or files_changed(
        entry, directory
    ):
        raise changed
    material = read_material(
        parse_skill_file(directory, check_directory_name=False), directory
    )
    with safety.board.turn:
        checked = check(material, judge)
    with SkillLock.locked(skills_root) as lock:
        entry = lock.get(name)
        if entry is None:
            raise SkillNotFoundError(f"'{name}' was removed while it was checked.")
        if content_digest(directory) != material.digest or files_changed(
            entry, directory
        ):
            raise changed
        if checked.review is None and entry.safety.review:
            if checked.scripted == entry.safety.scripted:
                if _only_unproven(entry.safety):
                    entry.safety.why = checked.why
                    lock.record(entry)
                    lock.save()
                return checked
        agreed, was = entry.safety.code_agreed, entry.safety.result
        entry.safety = checked.record(material.digest)
        entry.safety.code_agreed = agreed
        digests = file_digests(directory)
        entry.file_digests = digests
        entry.goes_online = material.goes_online
        entry.hosted_model = material.hosted_model
        if checked.review is not None or checked.commands.commands:
            apply_commands(entry, checked.commands, digests, copy.deepcopy(entry))
            _plan_setup(entry, checked, entry.setup)
        if checked.result == SAFETY_BLOCKED:
            entry.code_trusted, entry.code_digest = False, ""
            entry.access = ACCESS_OFF
        elif checked.result != SAFETY_PASSED:
            # Code a person trusted in a terminal despite "review needed" stays on.
            if was == SAFETY_PASSED:
                entry.code_trusted, entry.code_digest = False, ""
        elif agreed:
            entry.code_trusted, entry.code_digest = True, material.digest
        entry.digest_engine = AUDIT_ENGINE
        lock.record(entry)
        lock.save()
    log.info("Checked skill '%s' again: %s", name, checked.result)
    return checked


def trust_code(
    name: str,
    *,
    manager: Optional["SkillManager"] = None,
    judge: Optional[Callable[[], Judge]] = None,
) -> "PromoteResult":
    """Turn an added skill's code on, as a click in an app does.

    A skill added from a file needs a passed two-tier check of the files it has now;
    until then the person's yes is kept, so a later pass turns the code on. Any
    other skill needs a clean scripted check (:func:`gaia.skills.capture.promote_skill`).

    With *judge*, a check that is still owed starts in the background and the verdict
    is ``CHECKING``: a review can take minutes.
    """
    from gaia.skills.audit.findings import content_digest
    from gaia.skills.capture import PromoteResult, promote_skill
    from gaia.skills.manager import SkillManager
    from gaia.skills.package_command import files_changed

    require_user_terminal("gaia skill promote")
    resolver = manager if manager is not None else SkillManager()
    root = resolver.user_root
    entry = SkillLock.load(root).get(name)
    if entry is None or not entry.safety.digest:
        return promote_skill(name, manager=resolver)
    same = content_digest(root / name) == entry.safety.digest
    passed = entry.safety.result == SAFETY_PASSED
    model = judge() if judge is not None and same and not passed else None
    owed = model is not None and needs_check(entry, model.model)
    if owed and files_changed(entry, root / name):
        same = owed = False
    unproven = same and not owed and _only_unproven(entry.safety)
    if same and passed:
        result = promote_skill(name, manager=resolver)
        if not result.promoted:
            return result
    elif owed:
        result = PromoteResult(
            name=name,
            promoted=False,
            verdict="CHECKING",
            reason=WHY_TEXT[WHY_RUNNING],
        )
    else:
        why = WHY_UNPROVEN if unproven else shown_why(entry)
        result = PromoteResult(
            name=name,
            promoted=False,
            verdict="BLOCK" if entry.safety.result == SAFETY_BLOCKED else "REVIEW",
            reason=(
                WHY_TEXT.get(why, "")
                if same
                else "Its files changed since it was checked. Add it again."
            ),
        )
    landed = False
    with SkillLock.locked(root) as lock:
        entry = lock.get(name)
        if entry is not None:
            landed = same and not passed and entry.safety.result == SAFETY_PASSED
            entry.safety.code_agreed = True
            if unproven and not landed:
                entry.safety.why = WHY_UNPROVEN
            if not same:
                entry.code_trusted, entry.code_digest = False, ""
            lock.record(entry)
            lock.save()
    if landed:
        # A background check passed before this yes was saved, so it didn't see it.
        return trust_code(name, manager=resolver)
    if owed and model is not None:
        sweeper.check_now(root, name, model)
    return result


def set_command_kind(
    skills_root: Path, name: str, command_id: str, kind: str, *, confirmed: bool = False
) -> LockEntry:
    """Move one command between the reads and the changes, as the person sorted it.

    Raises:
        SkillAccessConfirmError: moving it to the reads, not yet confirmed.
    """
    from gaia.skills.access import SkillAccessConfirmError
    from gaia.skills.errors import SkillValidationError

    require_user_terminal("gaia skill access")
    if kind not in COMMAND_KINDS:
        raise SkillValidationError(
            f"{kind!r} is not a kind. Use one of {', '.join(COMMAND_KINDS)}."
        )
    with SkillLock.locked(skills_root) as lock:
        entry = lock.get(name)
        command = entry.command(command_id) if entry else None
        if entry is None or command is None:
            raise SkillNotFoundError(f"'{name}' has no command '{command_id}'.")
        if kind == KIND_READ and command.kind != KIND_READ and not confirmed:
            shown = " ".join([command.program, *command.subcommand])
            raise SkillAccessConfirmError(
                f"As a read, '{shown}' runs without asking you, even when the skill is "
                "Read-only. Confirm if it only looks things up."
            )
        if command.kind != kind:
            command.kind = kind
            command.sorted_by_person = True
            entry.always_run = [g for g in entry.always_run if g.action != command_id]
            lock.record(entry)
            lock.save()
        return entry


class Sweeper:
    """Runs the reviews still owed, one at a time, when a model is likely loaded."""

    def __init__(self) -> None:
        self._busy = threading.Lock()
        #: What was tried with no answer; not asked again until something changes.
        self._tried: set[tuple[str, str, str]] = set()
        self._mu = threading.Lock()
        self._checking: set[str] = set()
        #: Clicks made while their skill was being checked, for when that ends.
        self._asked: dict[str, tuple[Path, Judge]] = {}

    def checking(self, name: str) -> bool:
        """Whether skill *name* is being checked in this process now."""
        with self._mu:
            return name in self._checking

    def _claim(self, name: str) -> bool:
        with self._mu:
            if name in self._checking:
                return False
            self._checking.add(name)
            return True

    def check_now(self, skills_root: Path, name: str, judge: Judge) -> None:
        """Check *name* in the background, also when that was tried before.

        While another check of it runs, this one waits, and runs if still owed then.
        """
        with self._mu:
            if name in self._checking:
                self._asked[name] = (skills_root, judge)
                return
            self._checking.add(name)
        self._start(skills_root, name, judge)

    def _start(self, root: Path, name: str, judge: Judge) -> None:
        threading.Thread(
            target=self._check,
            args=(root, name, judge),
            name="skill-check",
            daemon=True,
        ).start()

    def _release(self, name: str) -> None:
        """End the claim on *name*, or hand it to the click that waited for it."""
        with self._mu:
            asked = self._asked.pop(name, None)
            if asked is None:
                self._checking.discard(name)
                return
        root, judge = asked
        self._start(root, name, judge)

    def _check(self, root: Path, name: str, judge: Judge) -> bool:
        """Check a claimed skill; False when it broke off, which is only logged."""
        try:
            entry = SkillLock.load(root).get(name)
            if entry is None or needs_check(entry, judge.model):
                recheck(root, name, judge)
            return True
        except SkillError as exc:
            log.warning("Couldn't check skill '%s': %s", name, exc)
        except Exception:  # pylint: disable=broad-except
            log.exception("Checking skill '%s' failed", name)
        finally:
            self._release(name)
        return False

    def kick(self, skills_root: Path, judge: Callable[[], Judge]) -> bool:
        """Start the reviews that may be owed in the background; False with none.

        One waiting for a proven model counts: which model is there now is only
        looked up in the background.
        """
        try:
            lock = SkillLock.load(skills_root)
        except SkillError as exc:
            log.warning("Can't look for skills to check: %s", exc)
            return False
        owed = [
            e
            for e in lock.entries.values()
            if needs_check(e) or _only_unproven(e.safety)
        ]
        if not owed or not self._busy.acquire(blocking=False):
            return False
        # At once: a page opened right after adding asks before the model is looked up.
        claimed = {
            e.name for e in owed if e.safety.why == WHY_RUNNING and self._claim(e.name)
        }
        thread = threading.Thread(
            target=self._run, args=(skills_root, owed, claimed, judge), daemon=True
        )
        thread.name = "skill-recheck"
        thread.start()
        return True

    def _run(
        self,
        root: Path,
        owed: list[LockEntry],
        claimed: set[str],
        judge: Callable[[], Judge],
    ) -> None:
        try:
            model = judge()
            for entry in owed:
                key = (entry.name, entry.content_digest, model.model)
                if not needs_check(entry, model.model):
                    continue
                # "running" was saved when it was added, so nothing has answered since.
                if key in self._tried and entry.safety.why != WHY_RUNNING:
                    continue
                if entry.name in claimed or self._claim(entry.name):
                    claimed.discard(entry.name)
                    if self._check(root, entry.name, model):
                        self._tried.add(key)
        except Exception:  # pylint: disable=broad-except
            # A background check has no caller to tell; the skill stays "review needed".
            log.exception("Checking added skills failed")
        finally:
            for name in claimed:
                self._release(name)
            self._busy.release()


sweeper = Sweeper()


def finish_owed_checks() -> None:
    """Review, in the background, any added skill still waiting for its check."""
    from gaia.skills.manager import user_skills_dir

    sweeper.kick(user_skills_dir(), safety.chat_judge)


__all__ = [
    "Sweeper",
    "apply_commands",
    "file_digests",
    "fill_record",
    "finish_owed_checks",
    "needs_check",
    "recheck",
    "set_command_kind",
    "sha256_of",
    "shown_why",
    "sweeper",
    "trust_code",
]
