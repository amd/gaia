# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Add skills from a file or folder on this PC: a zip, a skill folder, or one ``SKILL.md``.

:func:`preview_package` shows what it holds and what the audit found, writing
nothing. :func:`add_package` then adds the chosen skills through the same gate a
pasted link uses (:mod:`gaia.skills.link`). Both read a private copy, so what is
audited, pinned and installed is one set of bytes whatever happens to the original.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

from gaia.skills.format import SKILL_FILENAME
from gaia.skills.link import (
    _PIN,
    _SKIP_DIRS,
    _UNPACKED,
    LOCAL_ORIGIN,
    MAX_DOWNLOAD_BYTES,
    MAX_UNPACKED_BYTES,
    LinkAddResult,
    LinkPreview,
    LinkSkill,
    LinkSource,
    NoSkillFoundError,
    SkillLinkChangedError,
    SkillLinkError,
    _scan,
    _skip_links,
    import_scanned,
)
from gaia.skills.lock import SAFETY_BLOCKED
from gaia.skills.manager import SkillManager
from gaia.skills.safety import Checked, Judge, Material, board
from gaia.utils.archive import ArchiveError, safe_extract

#: More files than this is not a skill folder; someone dropped their home folder.
MAX_FILES = 5000


class SkillPackageError(SkillLinkError):
    """A file or folder could not be read as a skill package."""


class NotASkillError(SkillPackageError):
    """It was read, and it holds no skill."""


def _shown(name: str) -> str:
    # The name goes into the lock's origin, where '#' starts the path inside.
    return "".join(c for c in name if c.isprintable() and c != "#").strip() or "package"


def _too_big(name: str) -> SkillPackageError:
    return SkillPackageError(
        f"{name} is too large to be a skill. A skill can be up to "
        f"{MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB."
    )


def _copy_folder(folder: Path, destination: Path, name: str) -> str:
    """Copy *folder*'s regular files to *destination*; return their combined sha256."""
    digest = hashlib.sha256()
    files = total = 0
    for current, dirs, names in os.walk(folder):
        here = Path(current)
        dirs[:] = sorted(
            d for d in dirs if d not in _SKIP_DIRS and not _is_link(here / d)
        )
        for filename in sorted(names):
            path = here / filename
            if _is_link(path) or not path.is_file():
                continue
            files += 1
            total += path.stat().st_size
            if files > MAX_FILES or total > MAX_DOWNLOAD_BYTES:
                raise _too_big(name)
            relative = path.relative_to(folder)
            data = path.read_bytes()
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            label = relative.as_posix().encode("utf-8", "surrogatepass")
            digest.update(len(label).to_bytes(8, "big") + label)
            digest.update(hashlib.sha256(data).digest())
    return digest.hexdigest()


def _is_link(path: Path) -> bool:
    """A symlink or a Windows junction: either can lead out of the folder."""
    info = path.lstat()
    reparse = getattr(info, "st_file_attributes", 0) & getattr(
        stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0
    )
    tag = getattr(info, "st_reparse_tag", 0)
    return path.is_symlink() or bool(
        reparse and tag == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)
    )


def _unpack(archive: Path, destination: Path, name: str) -> None:
    try:
        with zipfile.ZipFile(archive) as zf:
            members = zf.infolist()
            if any(m.flag_bits & 0x1 for m in members):
                raise SkillPackageError(
                    f"{name} is protected with a password. Unzip it, then add the folder."
                )
            if not any(
                m.filename.replace("\\", "/").rsplit("/", 1)[-1] == SKILL_FILENAME
                for m in members
            ):
                raise _not_a_skill(name)
            if len(members) > MAX_FILES:
                raise _too_big(name)
        safe_extract(
            _skip_links(archive),
            destination,
            kind="zip",
            max_total_bytes=MAX_UNPACKED_BYTES,
        )
    except (ArchiveError, zipfile.BadZipFile, NotImplementedError) as exc:
        raise SkillPackageError(f"{name} could not be unzipped: {exc}.") from exc


def _not_a_skill(name: str) -> NotASkillError:
    return NotASkillError(
        f"{name} isn't a skill. A skill is a folder or zip with a {SKILL_FILENAME} "
        "file in it."
    )


def _stage(path: Path, name: str, workdir: Path) -> Tuple[Path, str]:
    """A private copy of what *path* holds, and the pin of exactly those bytes."""
    root = workdir / _UNPACKED
    root.mkdir()
    try:
        if path.is_dir():
            return root, "sha256:" + _copy_folder(path, root, name)
        if not path.is_file():
            raise SkillPackageError(
                f"There is no file or folder at {path}. Check the path and try again."
            )
        if path.stat().st_size > MAX_DOWNLOAD_BYTES:
            raise _too_big(name)
        copy = workdir / "package.zip"
        shutil.copyfile(path, copy)
    except OSError as exc:
        raise SkillPackageError(f"GAIA could not read {name}: {exc}.") from exc
    digest = hashlib.sha256(copy.read_bytes()).hexdigest()
    if zipfile.is_zipfile(copy):
        _unpack(copy, root, name)
    elif name == SKILL_FILENAME:
        shutil.move(str(copy), root / SKILL_FILENAME)
    else:
        raise _not_a_skill(name)
    return root, "sha256:" + digest


def _taken(entry: LinkSkill) -> str:
    return (
        f"{entry.name} is already installed from {entry.installed_from}. Replace it "
        "with this copy, or keep the one you have."
    )


def _harmful(checked: Checked) -> Optional[str]:
    """Why a package the review found harmful can't be added; None for any other."""
    if checked.result != SAFETY_BLOCKED:
        return None
    return f"Blocked by GAIA's safety check: {checked.detail}"


def _read(
    path: Path, name: Optional[str], workdir: Path, manager: Optional[SkillManager]
) -> tuple:
    """``(source, pin, scanned, materials)`` of the package at *path*."""
    shown = _shown(name or path.name)
    source = LinkSource(link=shown, download_url=LOCAL_ORIGIN + shown)
    root, pin = _stage(path, shown, workdir)
    try:
        materials: Dict[str, Material] = {}
        return source, pin, _scan(root, source, manager, materials), materials
    except NoSkillFoundError as exc:
        raise _not_a_skill(shown) from exc


def preview_package(
    path: Path,
    *,
    name: Optional[str] = None,
    manager: Optional[SkillManager] = None,
    judge: Optional[Judge] = None,
) -> LinkPreview:
    """List and check the skills in the zip or folder at *path*, adding none.

    ``name`` is what the person knows it as, when *path* is an upload's copy. With
    *judge*, each skill the scripted check doesn't block is also reviewed in the
    background; its ``check_id`` on :data:`gaia.skills.safety.board` has the result.

    Raises:
        NotASkillError: it holds no ``SKILL.md``.
        SkillPackageError: it can't be read, or is too large or locked.
    """
    with tempfile.TemporaryDirectory(prefix="gaia-skill-package-") as tmp:
        source, pin, scanned, materials = _read(Path(path), name, Path(tmp), manager)
    for entry, _ in scanned.values():
        material = materials.get(entry.name)
        if material is None or entry.error:
            continue
        entry.check_id = board.start(material, judge) or ""
        checked = board.result_for(material)
        entry.safety = checked.to_dict()
        entry.error = _harmful(checked)
    return LinkPreview(
        link=source.link,
        source=source.link,
        skills=[entry for entry, _ in scanned.values()],
        pin=pin,
    )


def add_package(
    path: Path,
    names: Optional[Iterable[str]] = None,
    *,
    pin: str,
    allow_code: bool = False,
    replace: Iterable[str] = (),
    name: Optional[str] = None,
    manager: Optional[SkillManager] = None,
) -> LinkAddResult:
    """Add the skills at *path*, or just *names*, as :func:`preview_package` showed them.

    Args:
        pin: The preview's ``pin``; different bytes add nothing.
        allow_code: Turn on the code of skills that pass the safety check. Without
            it, or with a check that didn't pass, they are added with their code off.
        replace: Skills whose installed copy from another source may be replaced.

    Raises:
        SkillLinkChangedError: *path* is not what was previewed.
        SkillPackageError: *pin* is malformed, or *path* can't be read.
    """
    if not _PIN.fullmatch(pin or ""):
        raise SkillPackageError("Preview the package first, then add what it showed.")
    replaced = set(replace)
    with tempfile.TemporaryDirectory(prefix="gaia-skill-package-") as tmp:
        source, found, scanned, materials = _read(Path(path), name, Path(tmp), manager)
        if found != pin:
            raise SkillLinkChangedError(
                f"{source.link} changed since you looked at it, so nothing was "
                "added. Look at it again, then add it."
            )
        checked = {n: board.result_for(m) for n, m in materials.items()}
        for entry, _ in scanned.values():
            if entry.name in checked and not entry.error:
                entry.error = _harmful(checked[entry.name])
        return import_scanned(
            scanned,
            source,
            names,
            allow_code=allow_code,
            replaces=replaced.__contains__,
            taken=_taken,
            manager=manager,
            checked=checked,
        )


__all__ = [
    "NotASkillError",
    "SkillPackageError",
    "add_package",
    "preview_package",
]
