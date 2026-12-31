# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
``skill-lock.json`` — the record of what ``gaia skill install`` actually installed.

Discovery (:class:`~gaia.skills.manager.SkillManager`) answers *what is on disk*.
The lock answers the questions a directory listing cannot: which hub version was
requested, which one resolved, what the artifact hashed to, who signed it, and
which tier it was **installed** at after the ceiling was applied. Without that,
``gaia skill install foo@^1.0`` is unauditable and unrepeatable — the front matter
alone cannot say whether a ``community`` stamp was earned or merely claimed.

The file lives at ``<skills root>/skill-lock.json`` (i.e. ``~/.gaia/skills/``, or
wherever ``GAIA_CONFIG_DIR`` points)::

    {
      "schema_version": 1,
      "generated_at": "2026-07-30T12:00:00+00:00",
      "skills": {
        "web-research": {
          "name": "web-research",
          "version": "1.2.0",
          "requested": "^1.0",
          "source": "hub",
          "hub_url": "https://hub.amd-gaia.ai",
          "artifact_sha256": "…",
          "artifact_filename": "web-research-1.2.0.zip",
          "content_digest": "sha256:…",
          "claimed_tier": "community",
          "installed_tier": "community",
          "attested_tier": "community",
          "signature": {"signed": true, "key_id": "…", "publisher": "acme",
                        "role": "publisher"},
          "permissions": ["network:read:*.brave.com"],
          "installed_at": "2026-07-30T12:00:00+00:00",
          "path": "/Users/me/.gaia/skills/web-research"
        }
      }
    }

``gaia skill install`` writes ``source: "hub"`` entries. A capture
(``source: "captured"``) records where the bundle came from (``origin``) and the
code-trust state (``captured`` / ``code_trusted``) that gates whether its
``tools.py`` may register — see :mod:`gaia.skills.capture`. A skill created with
``gaia skill create`` or copied in with ``gaia skill import`` has no provenance
of either kind, so neither path invents one; ``gaia skill lock --relock``
(:mod:`gaia.skills.drift`) may record it as ``source: "local"``, which asserts
exactly the origin it has and nothing more. Only a ``hub`` entry's tier is an
enforcement decision; any other source's is the author's own claim.

A skill a person adds from a file and reviews in an app also carries what that
review decided (#10659): its ``access`` level, the ``commands`` it may run and
what kind each is, its ``setup_state``, the ``safety`` check result, the
``always_run`` grants kept for every chat, per-file ``file_digests``, and the
``sign_in_files`` its setup wrote (``made_files`` are the ones it created in a
folder of its own, which signing out deletes). gaiacpp reads the same entries
(``cpp/src/skill_record.cpp``). An empty ``access`` means the skill was never
reviewed this way and keeps today's rules. Fields this build does not know are
kept when the lock is rewritten, so an older GAIA never strips a newer one's.

A missing lock file is an **empty** lock, not an error — that is a machine with no
hub-installed skills. A *corrupt* one raises: silently starting over would drop
the provenance of skills that are still installed.

The lock is only useful if something reads it back: :mod:`gaia.skills.drift`
compares it against what is actually on disk, and
:meth:`gaia.skills.manager.SkillManager.load` refuses a signature-backed skill
whose bytes no longer match.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from gaia.logger import get_logger
from gaia.skills.errors import SkillError, SkillValidationError
from gaia.utils.file_lock import FileLockError, file_lock, lock_dir_unwritable
from gaia.utils.file_lock import write_text_atomic as _write_text_atomic

log = get_logger(__name__)

#: Lock filename, in the user skills root.
LOCK_FILENAME = "skill-lock.json"

#: Bumped only for a breaking change to the entry shape.
LOCK_SCHEMA_VERSION = 1

#: ``source`` value for a skill pulled from the Agent Hub.
SOURCE_HUB = "hub"

#: ``source`` value for a skill captured from pasted text, a URL, or a folder.
SOURCE_CAPTURED = "captured"

#: ``source`` value for a skill that lives in the user root without hub
#: provenance — authored with ``gaia skill create``. Recorded only by
#: ``gaia skill lock --relock``, so drift detection covers it too; until then
#: the skill is held to the ``experimental`` ceiling at load.
SOURCE_LOCAL = "local"

#: ``version`` recorded for a skill whose ``SKILL.md`` declares none; an entry
#: needs one to load.
UNVERSIONED = "unversioned"


#: Access levels a person sets on a reviewed skill.
ACCESS_OFF = "off"
ACCESS_READ_ONLY = "read-only"
ACCESS_READ_WRITE = "read-write"
ACCESS_LEVELS = (ACCESS_OFF, ACCESS_READ_ONLY, ACCESS_READ_WRITE)

#: What running a reviewed command does.
KIND_READ = "read"
KIND_CHANGE = "change"
KIND_IRREVERSIBLE = "irreversible"
COMMAND_KINDS = (KIND_READ, KIND_CHANGE, KIND_IRREVERSIBLE)

#: Combined result of the scripted check and GAIA's review.
SAFETY_PASSED = "passed"
SAFETY_REVIEW = "review"
SAFETY_BLOCKED = "blocked"
SAFETY_RESULTS = (SAFETY_PASSED, SAFETY_REVIEW, SAFETY_BLOCKED)

#: Guided-setup progress.
SETUP_NEEDED = "needed"
SETUP_DONE = "done"
SETUP_FAILED = "failed"
SETUP_STATES = (SETUP_NEEDED, SETUP_DONE, SETUP_FAILED)

#: What a setup step does, in the order the steps run.
STEP_RUNTIME = "runtime"
STEP_PROGRAM = "program"
STEP_SKILL = "skill"
STEP_SIGN_IN = "sign_in"
STEP_TOKEN = "token"
STEP_TEST = "test"
STEP_KINDS = (
    STEP_RUNTIME,
    STEP_PROGRAM,
    STEP_SKILL,
    STEP_SIGN_IN,
    STEP_TOKEN,
    STEP_TEST,
)
STEP_DONE = "done"
STEP_SKIPPED = "skipped"
STEP_FAILED = "failed"
STEP_STATES = (STEP_DONE, STEP_SKIPPED, STEP_FAILED)

#: What the last test read of a skill found.
HEALTH_WORKING = "working"
HEALTH_SIGNED_OUT = "signed_out"
HEALTH_NOT_WORKING = "not_working"
HEALTH_STATES = (HEALTH_WORKING, HEALTH_SIGNED_OUT, HEALTH_NOT_WORKING)


_FIX = f" Fix the entry in {LOCK_FILENAME}, or remove and re-add the skill."


def _invalid_lock(message: str) -> SkillValidationError:
    """Keep file diagnostics for the CLI without inviting an app user to delete provenance."""
    return SkillValidationError(
        message,
        app_message=(
            "GAIA couldn't read the skill installation record. Keep the files "
            "intact and report the problem before trying again."
        ),
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# gaiacpp reads every field below with these same rules (cpp/src/skill_record.cpp):
# missing or null means the default, and a value of the wrong type is refused,
# never converted.


def _text(value: Any, field_name: str, where: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SkillValidationError(
            f"{where}: '{field_name}' must be a string. Fix the entry in "
            f"{LOCK_FILENAME}, or remove and re-add the skill."
        )
    return value


def _flag(value: Any, default: bool, field_name: str, where: str) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise SkillValidationError(
            f"{where}: '{field_name}' must be true or false. Fix the entry in "
            f"{LOCK_FILENAME}, or remove and re-add the skill."
        )
    return value


# The ending keeps a record from setting a variable that steers which program runs.
SECRET_VARIABLE = re.compile(r"[A-Z][A-Z0-9_]*(?:TOKEN|KEY|SECRET|PASSWORD)")
_DRIVE_RELATIVE = re.compile(r"^[A-Za-z]:(?![\\/])")


def _steps_outside(program: str) -> bool:
    """True for a ``..`` segment (Windows also drops trailing dots and spaces,
    so ``.. `` and ``...`` count) or a drive-relative path such as ``C:x``."""
    if _DRIVE_RELATIVE.match(program):
        return True
    for part in re.split(r"[\\/]", program):
        stripped = part.rstrip(". ")
        if not stripped and part.count(".") >= 2:
            return True
    return False


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _choice(value: Any, allowed: tuple[str, ...], field_name: str, where: str) -> str:
    text = _text(value, field_name, where)
    if text and text not in allowed:
        raise SkillValidationError(
            f"{where}: '{field_name}' is {text!r}; expected one of "
            f"{', '.join(allowed)}. Fix the entry in {LOCK_FILENAME}, or remove and "
            "re-add the skill."
        )
    return text


def _str_list(value: Any, field_name: str, where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _invalid_lock(
            f"{where}: '{field_name}' must be a list of strings." + _FIX
        )
    return list(value)


def _split_known(cls: type, data: dict[str, Any]) -> tuple[dict, dict]:
    # ``extra`` is the holder, not a field: a newer GAIA's "extra" key is kept in it.
    known = set(cls.__dataclass_fields__) - {"extra"}  # type: ignore[attr-defined]
    return (
        {k: v for k, v in data.items() if k in known},
        {k: v for k, v in data.items() if k not in known},
    )


def _with_extra(obj: Any) -> dict[str, Any]:
    fields = set(obj.__dataclass_fields__) - {"extra"}
    out = {k: v for k, v in obj.extra.items() if k not in fields}
    for name in obj.__dataclass_fields__:
        if name == "extra":
            continue
        value = getattr(obj, name)
        if isinstance(value, list):
            value = [v.to_dict() if hasattr(v, "to_dict") else v for v in value]
        elif hasattr(value, "to_dict"):
            value = value.to_dict()
        out[name] = value
    return out


@dataclass
class ReviewedCommand:
    """One command a reviewed skill may run, and what running it does."""

    #: Stable id for the action, e.g. ``ticket.comment``; ``always_run`` refers to it.
    id: str
    #: Script path relative to the skill folder, or the absolute path of a
    #: program this skill's setup installed.
    program: str
    kind: str = KIND_CHANGE
    #: Plain label for the action ("Add a comment").
    label: str = ""
    #: Plain sentence shown on the approval card; ``{--flag}`` and ``{1}``
    #: are filled from the real command.
    template: str = ""
    program_sha256: str = ""
    subcommand: list[str] = field(default_factory=list)
    #: The exact flags allowed; any other flag makes the command unknown.
    flags: list[str] = field(default_factory=list)
    #: The exact flags allowed that take no value, such as ``--json``.
    switches: list[str] = field(default_factory=list)
    #: The person moved it to this kind; an update keeps it for an unchanged command.
    sorted_by_person: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def digest(self) -> str:
        """``sha256:<hex>`` over the reviewed parts; gaiacpp's ``SkillGate::commandDigest`` matches it.

        An ``AlwaysRun.command_digest`` holds it, so a grant lapses when the
        command is reviewed differently.
        """
        parts = [
            self.id,
            self.program,
            self.kind,
            self.template,
            self.program_sha256,
            "\x1f".join(self.subcommand),
            "\x1f".join(self.flags),
        ]
        if self.switches:
            parts.append("\x1f".join(self.switches))
        text = "\n".join(parts)
        return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return _with_extra(self)

    @classmethod
    def from_dict(cls, data: Any, *, where: str) -> "ReviewedCommand":
        if not isinstance(data, dict):
            raise _invalid_lock(
                f"{where}: every 'commands' item must be an object." + _FIX
            )
        known, extra = _split_known(cls, data)
        cid = _text(known.get("id"), "id", where)
        program = _text(known.get("program"), "program", where)
        if not cid or not program:
            raise _invalid_lock(
                f"{where}: a reviewed command needs both 'id' and 'program'." + _FIX
            )
        if _steps_outside(program):
            raise _invalid_lock(
                f"{where}: command {cid!r} names {program!r}; a reviewed command may "
                "not step outside the skill folder with '..' or name a drive-relative "
                "path." + _FIX
            )
        return cls(
            id=cid,
            program=program,
            kind=_choice(known.get("kind"), COMMAND_KINDS, "kind", where)
            or KIND_CHANGE,
            label=_text(known.get("label"), "label", where),
            template=_text(known.get("template"), "template", where),
            program_sha256=_text(known.get("program_sha256"), "program_sha256", where),
            subcommand=_str_list(known.get("subcommand"), "subcommand", where),
            flags=_str_list(known.get("flags"), "flags", where),
            switches=_str_list(known.get("switches"), "switches", where),
            sorted_by_person=_flag(
                known.get("sorted_by_person"), False, "sorted_by_person", where
            ),
            extra=extra,
        )


@dataclass
class SafetyCheck:
    """What the two-tier safety check decided for these bytes."""

    #: The stricter of the two tiers.
    result: str = ""
    #: Tier 1, the scripted audit verdict.
    scripted: str = ""
    #: Tier 2, GAIA's review; empty until a model has run it.
    review: str = ""
    #: Model that ran the review, and the checklist version it followed.
    model: str = ""
    checklist: str = ""
    #: ``content_digest`` of the bundle that was checked.
    digest: str = ""
    checked_at: str = ""
    #: Why the result isn't ``passed`` (:mod:`gaia.skills.safety`'s ``WHY_`` codes).
    why: str = ""
    #: The person chose to add the skill with its code, so a later clean check may
    #: turn the code on without asking again.
    code_agreed: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return _with_extra(self)

    @classmethod
    def from_dict(cls, data: Any, *, where: str) -> "SafetyCheck":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise _invalid_lock(f"{where}: 'safety' must be an object." + _FIX)
        known, extra = _split_known(cls, data)
        return cls(
            result=_choice(known.get("result"), SAFETY_RESULTS, "safety.result", where),
            scripted=_choice(
                known.get("scripted"), SAFETY_RESULTS, "safety.scripted", where
            ),
            review=_choice(known.get("review"), SAFETY_RESULTS, "safety.review", where),
            model=_text(known.get("model"), "safety.model", where),
            checklist=_text(known.get("checklist"), "safety.checklist", where),
            digest=_text(known.get("digest"), "safety.digest", where),
            checked_at=_text(known.get("checked_at"), "safety.checked_at", where),
            why=_text(known.get("why"), "safety.why", where),
            code_agreed=_flag(
                known.get("code_agreed"), False, "safety.code_agreed", where
            ),
            extra=extra,
        )


@dataclass
class AlwaysRun:
    """A person's "Always run" kept for every chat."""

    #: A ``ReviewedCommand.id``; empty when ``all_changes`` covers the whole skill.
    action: str = ""
    all_changes: bool = False
    #: Fingerprint of the command the grant was given for; a change clears it.
    command_digest: str = ""
    granted_at: str = ""
    #: ``desktop``, ``tui``, or a paired device's id.
    via: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return _with_extra(self)

    @classmethod
    def from_dict(cls, data: Any, *, where: str) -> "AlwaysRun":
        if not isinstance(data, dict):
            raise _invalid_lock(
                f"{where}: every 'always_run' item must be an object." + _FIX
            )
        known, extra = _split_known(cls, data)
        action = _text(known.get("action"), "always_run.action", where)
        all_changes = _flag(
            known.get("all_changes"), False, "always_run.all_changes", where
        )
        if not action and not all_changes:
            raise _invalid_lock(
                f"{where}: an 'always_run' grant names no action and is not for all changes."
                + _FIX
            )
        return cls(
            action=action,
            all_changes=all_changes,
            command_digest=_text(
                known.get("command_digest"), "always_run.command_digest", where
            ),
            granted_at=_text(known.get("granted_at"), "always_run.granted_at", where),
            via=_text(known.get("via"), "always_run.via", where),
            extra=extra,
        )


@dataclass
class SetupStepRecord:
    """One step of an added skill's setup, and how far it got."""

    id: str
    kind: str
    #: What the person does, in the package's words.
    text: str = ""
    #: The package's own commands: what installs, signs in, takes a token, or tests.
    commands: list[str] = field(default_factory=list)
    program: str = ""
    #: Where the program was found, once it was.
    path: str = ""
    #: The environment variable the skill reads its token from.
    variable: str = ""
    url: str = ""
    skill: str = ""
    #: The package's own command that says who is signed in.
    status_command: str = ""
    #: Empty while the step is open.
    state: str = ""
    #: Why it failed, or what it found, in plain words.
    detail: str = ""
    #: The tool itself said this sign-in can only read.
    read_only: bool = False
    done_at: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = _with_extra(self)
        return {k: v for k, v in out.items() if v or k in ("id", "kind")}

    @classmethod
    def from_dict(cls, data: Any, *, where: str) -> "SetupStepRecord":
        if not isinstance(data, dict):
            raise _invalid_lock(
                f"{where}: every 'setup' item must be an object." + _FIX
            )
        known, extra = _split_known(cls, data)
        texts = {
            name: _text(known.get(name), f"setup.{name}", where)
            for name in (f.name for f in fields(cls))
            if name not in ("commands", "read_only", "extra", "kind", "state")
        }
        kind = _choice(known.get("kind"), STEP_KINDS, "setup.kind", where)
        if not texts["id"] or not kind:
            raise _invalid_lock(
                f"{where}: a setup step needs both 'id' and 'kind'." + _FIX
            )
        return cls(
            **texts,
            kind=kind,
            state=_choice(known.get("state"), STEP_STATES, "setup.state", where),
            commands=_str_list(known.get("commands"), "setup.commands", where),
            read_only=_flag(known.get("read_only"), False, "setup.read_only", where),
            extra=extra,
        )


@dataclass
class HealthCheck:
    """What the last look at a skill found; never what a test read returned."""

    state: str = ""
    checked_at: str = ""
    #: ``{"id", "ok", "detail"}`` for files, program, sign-in and test read, in order.
    checks: list[dict[str, Any]] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return _with_extra(self)

    @classmethod
    def from_dict(cls, data: Any, *, where: str) -> "HealthCheck":
        if data is None:
            return cls()
        if not isinstance(data, dict):
            raise _invalid_lock(f"{where}: 'health' must be an object." + _FIX)
        known, extra = _split_known(cls, data)
        checks = known.get("checks")
        checks = [] if checks is None else checks
        if not isinstance(checks, list) or not all(isinstance(c, dict) for c in checks):
            raise _invalid_lock(
                f"{where}: 'health.checks' must be a list of objects." + _FIX
            )
        return cls(
            state=_choice(known.get("state"), HEALTH_STATES, "health.state", where),
            checked_at=_text(known.get("checked_at"), "health.checked_at", where),
            checks=[
                {
                    "id": _text(c.get("id"), "health.checks.id", where),
                    "ok": _flag(c.get("ok"), False, "health.checks.ok", where),
                    "detail": _text(c.get("detail"), "health.checks.detail", where),
                }
                for c in checks
            ],
            extra=extra,
        )


# Fields gaiacpp also reads; an empty value means the default, as there.
_LEGACY_TEXT_DEFAULTS = {
    "source": SOURCE_HUB,
    "installed_tier": "",
    "content_digest": "",
    "code_digest": "",
}

_REVIEW_FIELDS = (
    "access",
    "commands",
    "setup_state",
    "setup",
    "health",
    "safety",
    "always_run",
    "file_digests",
    "sign_in_files",
    "made_files",
    "token_names",
    "goes_online",
    "hosted_model",
    "secret_env",
    "private",
    "overlaps",
    "replaces",
)


@dataclass
class LockEntry:
    """One installed skill's provenance."""

    name: str
    version: str
    #: The range the user or manifest asked for ("^1.0", ">=1.2.0", "*").
    requested: str = "*"
    source: str = SOURCE_HUB
    hub_url: str = ""
    artifact_sha256: str = ""
    artifact_filename: str = ""
    #: ``sha256:<hex>`` over the *installed* directory
    #: (:func:`gaia.skills.audit.findings.content_digest`), recorded after the
    #: tier re-stamp so it describes the bytes that actually landed. This is what
    #: makes post-install tampering detectable — ``artifact_sha256`` only covers
    #: the downloaded archive, which nobody re-reads once it is unpacked.
    content_digest: str = ""
    #: Tier the skill's own front matter claimed.
    claimed_tier: str = ""
    #: Highest tier its signature earned (see :func:`gaia.skills.signing.attested_tier`).
    attested_tier: str = ""
    #: Tier it was actually installed at — ``min(claimed, attested)``, and the
    #: tier stamped into the installed ``SKILL.md``.
    installed_tier: str = ""
    signature: dict[str, Any] = field(default_factory=dict)
    permissions: list[str] = field(default_factory=list)
    installed_at: str = field(default_factory=_now)
    path: str = ""
    #: Where a captured skill's bytes came from (URL, path, or "pasted-text").
    origin: str = ""
    #: True for skills brought in by :func:`gaia.skills.capture.capture_skill`.
    captured: bool = False
    #: False while a captured skill's ``tools.py``/scripts are inert; flipped by
    #: ``gaia skill promote`` after an audit ALLOW. Hub installs earned trust
    #: through the install gauntlet, so their default is True.
    code_trusted: bool = True
    #: Content digest of the bundle the promote audited. Trust is bound to
    #: these bytes: edit the skill after promoting and the code defers again.
    code_digest: str = ""
    #: The audit engine (:data:`gaia.skills.audit.findings.AUDIT_ENGINE`) whose
    #: digest rule computed ``content_digest``. Empty on entries written before
    #: this was recorded, which means the 0.1.0 rule.
    digest_engine: str = ""
    #: Set when a person reviewed the skill in an app; empty keeps today's rules.
    access: str = ""
    commands: list[ReviewedCommand] = field(default_factory=list)
    setup_state: str = ""
    #: The steps that get the skill working (:mod:`gaia.skills.setup`).
    setup: list[SetupStepRecord] = field(default_factory=list)
    health: HealthCheck = field(default_factory=HealthCheck)
    safety: SafetyCheck = field(default_factory=SafetyCheck)
    always_run: list[AlwaysRun] = field(default_factory=list)
    #: ``sha256:<hex>`` per file, relative to the skill folder.
    file_digests: dict[str, str] = field(default_factory=dict)
    #: Files the skill's setup keeps its sign-in in; no tool may read them.
    sign_in_files: list[str] = field(default_factory=list)
    made_files: list[str] = field(default_factory=list)
    #: Each name a token was asked for under, an earlier version's too, so removing
    #: the skill deletes them all. Never the token.
    token_names: list[str] = field(default_factory=list)
    #: Whether the skill's own code goes online, and whether it can reach a hosted
    #: model by itself. ``None`` (the review did not say) is treated as yes.
    goes_online: Optional[bool] = None
    hosted_model: Optional[bool] = None
    #: Environment variables a reviewed command gets its secrets in. Each value is
    #: kept in GAIA's secret store under ``skill:<skill>:<variable>``, never here.
    secret_env: list[str] = field(default_factory=list)
    #: Whether GAIA must refuse to share the skill. ``None`` (nobody chose) follows
    #: where it came from (:func:`gaia.skills.private.is_private`).
    private: Optional[bool] = None
    #: GAIA's own skills for the same service, and the ones the person chose this
    #: skill over (:mod:`gaia.skills.overlap`).
    overlaps: list[str] = field(default_factory=list)
    replaces: list[str] = field(default_factory=list)
    #: Fields this build does not know, kept so a rewrite does not drop them.
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        out = _with_extra(self)
        # A skill nobody reviewed is written exactly as before these fields existed.
        for name in _REVIEW_FIELDS:
            if name == "safety":
                empty = self.safety == SafetyCheck()
            elif name == "health":
                empty = self.health == HealthCheck()
            else:
                empty = out[name] is None or (not out[name] and out[name] is not False)
            if empty:
                del out[name]
        return out

    def step(self, step_id: str) -> Optional[SetupStepRecord]:
        return next((s for s in self.setup if s.id == step_id), None)

    def command(self, command_id: str) -> Optional[ReviewedCommand]:
        return next((c for c in self.commands if c.id == command_id), None)

    @classmethod
    def from_dict(cls, data: Any, *, where: str) -> "LockEntry":
        if not isinstance(data, dict):
            raise _invalid_lock(
                f"{where}: every entry of 'skills' must be a JSON object." + _FIX
            )
        name = _text(data.get("name"), "name", where)
        version = _text(data.get("version"), "version", where)
        if not name or not version:
            raise _invalid_lock(
                f"{where}: a lock entry is missing 'name' and/or 'version'. Delete "
                f"{LOCK_FILENAME} and reinstall to rebuild it."
            )
        kwargs, extra = _split_known(cls, data)
        kwargs["name"] = name
        kwargs["version"] = version
        here = f"{where} (skill {name!r})"
        for key, default in _LEGACY_TEXT_DEFAULTS.items():
            if key in kwargs:
                kwargs[key] = _text(kwargs[key], key, here) or default
        captured = _flag(kwargs.get("captured"), False, "captured", here)
        kwargs["captured"] = captured
        # A captured skill's code stays inert until a promote records True.
        kwargs["code_trusted"] = _flag(
            kwargs.get("code_trusted"), not captured, "code_trusted", here
        )
        kwargs["access"] = _choice(kwargs.get("access"), ACCESS_LEVELS, "access", here)
        kwargs["setup_state"] = _choice(
            kwargs.get("setup_state"), SETUP_STATES, "setup_state", here
        )
        commands = kwargs.get("commands")
        commands = [] if commands is None else commands
        if not isinstance(commands, list):
            raise _invalid_lock(f"{here}: 'commands' must be a list." + _FIX)
        kwargs["commands"] = [
            ReviewedCommand.from_dict(c, where=here) for c in commands
        ]
        ids = [c.id for c in kwargs["commands"]]
        if len(ids) != len(set(ids)):
            raise _invalid_lock(f"{here}: two reviewed commands share an 'id'." + _FIX)
        steps = kwargs.get("setup")
        steps = [] if steps is None else steps
        if not isinstance(steps, list):
            raise _invalid_lock(f"{here}: 'setup' must be a list." + _FIX)
        kwargs["setup"] = [SetupStepRecord.from_dict(s, where=here) for s in steps]
        kwargs["health"] = HealthCheck.from_dict(kwargs.get("health"), where=here)
        kwargs["safety"] = SafetyCheck.from_dict(kwargs.get("safety"), where=here)
        grants = kwargs.get("always_run")
        grants = [] if grants is None else grants
        if not isinstance(grants, list):
            raise _invalid_lock(f"{here}: 'always_run' must be a list." + _FIX)
        kwargs["always_run"] = [AlwaysRun.from_dict(g, where=here) for g in grants]
        for grant in kwargs["always_run"]:
            if grant.action and grant.action not in ids:
                raise SkillValidationError(
                    f"{here}: an 'always_run' grant names {grant.action!r}, which is "
                    "not one of its reviewed commands. Fix the entry in "
                    f"{LOCK_FILENAME}, or remove and re-add the skill."
                )
        digests = kwargs.get("file_digests")
        digests = {} if digests is None else digests
        if not isinstance(digests, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in digests.items()
        ):
            raise _invalid_lock(
                f"{here}: 'file_digests' must map file paths to digests." + _FIX
            )
        kwargs["file_digests"] = dict(digests)
        for key in (
            "sign_in_files",
            "made_files",
            "token_names",
            "overlaps",
            "replaces",
        ):
            kwargs[key] = _str_list(kwargs.get(key), key, here)
        kwargs["secret_env"] = _str_list(kwargs.get("secret_env"), "secret_env", here)
        for variable in kwargs["secret_env"]:
            if not SECRET_VARIABLE.fullmatch(variable):
                raise _invalid_lock(
                    f"{here}: 'secret_env' names {variable!r}; use a variable such as "
                    "ACME_TOKEN that ends in TOKEN, KEY, SECRET or PASSWORD." + _FIX
                )
        for key in ("goes_online", "hosted_model", "private"):
            if kwargs.get(key) is not None:
                kwargs[key] = _flag(kwargs[key], True, key, here)
        return cls(**kwargs, extra=extra)


@dataclass
class SkillLock:
    """The parsed ``skill-lock.json``, keyed by skill name."""

    entries: dict[str, LockEntry] = field(default_factory=dict)
    path: Optional[Path] = None
    #: Top-level fields this build does not know, kept on save.
    extra: dict[str, Any] = field(default_factory=dict)

    # -- io ----------------------------------------------------------------

    @classmethod
    @contextmanager
    def locked(cls, skills_root: Path) -> Iterator["SkillLock"]:
        """Load the lock and hold it against other processes until the block ends.

        Every read-modify-write goes through this, so two installs (the CLI and
        the Agent UI, say) cannot each save a copy missing the other's entry.
        The caller still calls :meth:`save`.
        """
        with _hold(lock_path(skills_root)):
            yield cls.load(skills_root)

    @classmethod
    def load(cls, skills_root: Path) -> "SkillLock":
        """Read the lock under *skills_root*; an absent file yields an empty lock."""
        path = lock_path(skills_root)
        try:
            # Only a missing file is empty; a folder or unreadable file must not be.
            if not stat.S_ISREG(path.stat().st_mode):
                raise OSError(f"{path} is not a regular file")
            text = _read_shared(path)
            data = json.loads(
                text[1:] if text.startswith("\ufeff") else text,
                parse_constant=_refuse_constant,
            )
        except (FileNotFoundError, NotADirectoryError):
            return cls(entries={}, path=path)
        except (OSError, ValueError) as exc:
            raise _invalid_lock(
                f"Skill lock {path} is not readable JSON: {exc}. Fix the file, or "
                "delete it and re-run 'gaia skill install' for each skill you want "
                "tracked — GAIA will not silently discard the provenance of skills "
                "that are still installed."
            ) from exc
        if not isinstance(data, dict):
            raise _invalid_lock(
                f"Skill lock {path} must contain a JSON object with a 'skills' map."
            )

        version = data.get("schema_version", LOCK_SCHEMA_VERSION)
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version != LOCK_SCHEMA_VERSION
        ):
            raise SkillValidationError(
                f"Skill lock {path} is schema v{version}; this GAIA build reads "
                f"v{LOCK_SCHEMA_VERSION}. Upgrade GAIA, or delete the lock and "
                "reinstall your skills.",
                app_message=(
                    "This version of GAIA cannot read the skill installation "
                    "record. Check for a GAIA update and keep the files intact."
                ),
            )

        raw_skills = data.get("skills")
        raw_skills = {} if raw_skills is None else raw_skills
        if not isinstance(raw_skills, dict):
            raise _invalid_lock(
                f"Skill lock {path}: 'skills' must be an object keyed by skill name."
            )
        entries = {
            str(name): LockEntry.from_dict(entry, where=str(path))
            for name, entry in raw_skills.items()
        }
        extra = {
            k: v
            for k, v in data.items()
            if k not in ("schema_version", "generated_at", "skills")
        }
        return cls(entries=entries, path=path, extra=extra)

    def save(self, path: Optional[Path] = None) -> Path:
        """Persist the lock. Returns the path written."""
        target = Path(path) if path is not None else self.path
        if target is None:
            raise SkillValidationError(
                "SkillLock.save() needs a path: this lock was built in memory rather "
                "than loaded from a skills root."
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        document = {
            **self.extra,
            "schema_version": LOCK_SCHEMA_VERSION,
            "generated_at": _now(),
            "skills": {
                name: self.entries[name].to_dict() for name in sorted(self.entries)
            },
        }
        with _hold(target):
            write_text_atomic(target, json.dumps(document, indent=2) + "\n")
        self.path = target
        log.debug("Wrote skill lock %s (%d entry/entries)", target, len(self.entries))
        return target

    # -- mutation ----------------------------------------------------------

    def record(self, entry: LockEntry) -> None:
        """Add or replace the entry for ``entry.name``.

        The access level and private mark the user chose outlive an update: new code
        from a skill they set to Off or Read-only must not come back with more.
        """
        previous = self.entries.get(entry.name)
        if previous is not None and not entry.access:
            entry.access = previous.access
        if previous is not None and entry.private is None:
            entry.private = previous.private
        if previous is not None and previous is not entry:
            entry.replaces = [s for s in previous.replaces if s in entry.overlaps]
        self.entries[entry.name] = entry

    def forget(self, name: str) -> bool:
        """Drop *name*. Returns True if it was tracked."""
        from gaia.skills.private import is_private

        entry = self.entries.pop(name, None)
        if entry is not None and is_private(entry):
            # Old logs still name it, so the diagnostics bundle must know to leave it out.
            names = {*self.removed_private(), name}
            self.extra["removed_private"] = sorted(names)
        return entry is not None

    def removed_private(self) -> list[str]:
        """Names of private skills that are no longer installed."""
        names = self.extra.get("removed_private")
        if not isinstance(names, list):
            return []
        return [n for n in names if isinstance(n, str)]

    def get(self, name: str) -> Optional[LockEntry]:
        return self.entries.get(name)

    def __contains__(self, name: object) -> bool:
        return name in self.entries


def write_text_atomic(target: Path, text: str) -> None:
    """Replace *target* with *text* so a crash never leaves a truncated file.

    A half-written lock fails every later load, so the old file stays until the
    new one is complete.
    """
    _write_text_atomic(target, text)


class SkillLockBusyError(SkillError):
    """The skill lock could not be taken (another process holds it, or no access)."""


@contextmanager
def _hold(path: Path) -> Iterator[None]:
    """Hold the cross-process lock on *path*, or raise SkillLockBusyError."""
    try:
        with file_lock(path):
            yield
    except FileLockError as exc:
        raise SkillLockBusyError(str(exc)) from exc


def _read_shared(path: Path) -> str:
    """Read *path* under its lock; a read-only skills root is read without it."""
    try:
        with file_lock(path):
            return path.read_text(encoding="utf-8")
    except FileLockError as exc:
        if not lock_dir_unwritable(exc):
            raise SkillLockBusyError(str(exc)) from exc
    return path.read_text(encoding="utf-8")


def lock_path(skills_root: Path) -> Path:
    """Path of the lock file for a skills root."""
    return Path(skills_root) / LOCK_FILENAME


def forget_skill(skills_root: Path, name: str) -> bool:
    """Drop *name* from the lock under *skills_root*; True if it was tracked.

    Every path that **replaces** a skill directory without hub provenance —
    ``import``, ``create --force``, ``migrate --force`` — must call this. The
    hub copy those bytes described is gone, so leaving its entry behind would
    have the lock asserting a version, tier, and signature over a different
    skill, which :mod:`gaia.skills.drift` would then (correctly) refuse to load.

    A root with no lock file is a no-op: nothing is created.
    """
    if not lock_path(skills_root).is_file():
        return False
    with SkillLock.locked(skills_root) as lock:
        if not lock.forget(name):
            return False
        lock.save()
    log.info("Dropped lock entry for '%s': it was replaced by a local copy", name)
    return True
