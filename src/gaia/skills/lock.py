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

A missing lock file is an **empty** lock, not an error — that is a machine with no
hub-installed skills. A *corrupt* one raises: silently starting over would drop
the provenance of skills that are still installed.

The lock is only useful if something reads it back: :mod:`gaia.skills.drift`
compares it against what is actually on disk, and
:meth:`gaia.skills.manager.SkillManager.load` refuses a signature-backed skill
whose bytes no longer match.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Any, *, where: str) -> "LockEntry":
        if not isinstance(data, dict):
            raise _invalid_lock(
                f"{where}: every entry of 'skills' must be a JSON object."
            )
        name = str(data.get("name") or "")
        version = str(data.get("version") or "")
        if not name or not version:
            raise _invalid_lock(
                f"{where}: a lock entry is missing 'name' and/or 'version'. Delete "
                f"{LOCK_FILENAME} and reinstall to rebuild it."
            )
        known = {f for f in cls.__dataclass_fields__}  # pylint: disable=no-member
        kwargs = {k: v for k, v in data.items() if k in known}
        kwargs["name"] = name
        kwargs["version"] = version
        return cls(**kwargs)


@dataclass
class SkillLock:
    """The parsed ``skill-lock.json``, keyed by skill name."""

    entries: dict[str, LockEntry] = field(default_factory=dict)
    path: Optional[Path] = None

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
        if not path.is_file():
            return cls(entries={}, path=path)
        try:
            data = json.loads(_read_shared(path))
        except FileNotFoundError:
            return cls(entries={}, path=path)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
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
        if version != LOCK_SCHEMA_VERSION:
            raise SkillValidationError(
                f"Skill lock {path} is schema v{version}; this GAIA build reads "
                f"v{LOCK_SCHEMA_VERSION}. Upgrade GAIA, or delete the lock and "
                "reinstall your skills.",
                app_message=(
                    "This version of GAIA cannot read the skill installation "
                    "record. Check for a GAIA update and keep the files intact."
                ),
            )

        raw_skills = data.get("skills") or {}
        if not isinstance(raw_skills, dict):
            raise _invalid_lock(
                f"Skill lock {path}: 'skills' must be an object keyed by skill name."
            )
        entries = {
            str(name): LockEntry.from_dict(entry, where=str(path))
            for name, entry in raw_skills.items()
        }
        return cls(entries=entries, path=path)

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
        """Add or replace the entry for ``entry.name``."""
        self.entries[entry.name] = entry

    def forget(self, name: str) -> bool:
        """Drop *name*. Returns True if it was tracked."""
        return self.entries.pop(name, None) is not None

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
