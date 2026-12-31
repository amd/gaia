# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
``gaia skill install`` / ``remove`` — resolve, verify, gate, then write.

Every check runs **before** anything lands in the skills root, so a refused skill
leaves no partial install behind (the same property the loader guarantees for
tools). In order:

1. **Resolve** the version from the hub's per-skill manifest against the SemVer
   range the caller pinned (:mod:`gaia.skills.versions`).
2. **Download + checksum** the bundle against ``versions[v].artifact.sha256``.
3. **Unpack** into a temp dir, refusing any archive entry that escapes it.
4. **Parse** the raw ``SKILL.md`` — fetched from ``GET
   /skills/<name>/<version>/SKILL.md``, never from the catalog's ``readme``,
   which is a front-matter-stripped rendering.
5. **Verify the signature** over every bundled file, and resolve the trust role of
   the signing key (:mod:`gaia.skills.signing`).
6. **Collapse the tier** to ``min(claimed, attested)`` — this is what makes "no
   unsigned skill installs as ``verified``" structural rather than a rule someone
   has to remember.
7. **Refuse un-bridged permissions.** v1 bridges connector-backed domains only; a
   skill wanting ``filesystem``/``shell``/``database``/``desktop``/``env`` is
   refused, because the sandbox that would contain it does not exist yet (#888).
   A tier stamp is not a substitute for it.
8. **Enforce the permission ceiling** for the effective tier, then prompt for
   dangerous grants (``community``) or require ``--allow-experimental``.
9. **Copy in and re-stamp** the effective tier into the installed ``SKILL.md``,
   and record the whole decision in ``skill-lock.json`` — including a digest of
   the bytes that landed, which is what lets :mod:`gaia.skills.drift` notice if
   they change afterwards.

Steps 4/9 reuse ``gaia skill import``'s materialize → parse → copy → re-stamp
shape on purpose: one save path with one security behavior. Import always stamps
``experimental`` (it has no provenance to reason about); install stamps the tier
the signature earned.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional

from gaia.hub.catalog import Fetcher, core_satisfies, get_hub_base_url
from gaia.logger import get_logger
from gaia.skills.audit.findings import (
    AUDIT_ENGINE,
    content_digest,
    ignore_bytecode_caches,
)
from gaia.skills.errors import SkillError, SkillNotFoundError, SkillValidationError
from gaia.skills.format import (
    SKILL_FILENAME,
    SKILL_TOOLS_FILENAME,
    Skill,
    parse_skill,
    validate_skill,
)
from gaia.skills.hub import (
    download_artifact,
    fetch_skill_doc,
    fetch_skill_manifest,
)
from gaia.skills.human_only import require_user_terminal
from gaia.skills.lock import SOURCE_HUB, LockEntry, SkillLock
from gaia.skills.manager import SkillManager
from gaia.skills.naming import artifact_path, skill_directory
from gaia.skills.permissions import refuse_unbridged_permissions
from gaia.skills.signing import (
    SIGNATURE_FILENAME,
    TrustStore,
    VerifiedSignature,
    attested_tier,
    verify_bundle,
)
from gaia.skills.tiers import (
    LOWEST_TIER,
    dangerous_grants,
    effective_tier,
    enforce_tier_ceiling,
)
from gaia.utils.archive import ArchiveError, ArchiveSizeError, safe_extract
from gaia.utils.file_lock import replace_retrying

log = get_logger(__name__)

_DOCS = "https://amd-gaia.ai/docs/plans/skill-format#security-tiers"

#: Confirmation callback: ``(prompt) -> approved``. Defaults to an interactive
#: prompt; ``--yes`` substitutes an auto-approve, and a non-TTY refuses.
Confirmer = Callable[[str], bool]


class SkillInstallError(SkillError):
    """An install was refused, or could not complete."""


def forget_replaced(lock: SkillLock, entry: LockEntry) -> None:
    """Sign *entry*'s skill out and delete its activity: another one takes its name.

    Saves *lock*.

    Raises:
        SkillInstallError: a token or sign-in file couldn't be deleted, so the skill
            must stay.
    """
    from gaia.connectors.errors import ConnectorsError
    from gaia.skills.activity import forget
    from gaia.skills.setup import sign_out

    stays = f"The '{entry.name}' you have was not replaced"
    try:
        held = sign_out(lock, entry)
    except ConnectorsError as exc:
        raise SkillInstallError(
            f"{stays}: its saved tokens couldn't be deleted. {exc}"
        ) from exc
    root = lock.save().parent
    if held:
        raise SkillInstallError(
            f"{stays}. GAIA forgot its tokens but couldn't delete its sign-in at "
            f"{held}. Close the program using it, then try again."
        )
    forget(root, entry.name)


def sign_out_replaced(skills_root: Path, entry: LockEntry) -> None:
    """:func:`forget_replaced` for *entry*, ending a sign-in of it under way here first.

    One under way in another process ends itself once the record is another skill's.
    """
    from gaia.skills.setup import runs

    if entry.setup:
        runs.stop_sign_ins(skills_root, entry.name)
    with SkillLock.locked(skills_root) as lock:
        forget_replaced(lock, lock.get(entry.name) or entry)


class SkillBundleMismatchError(SkillValidationError):
    """What the hub served for a skill does not agree with its own bundle."""


def parse_skill_ref(reference: str) -> tuple[str, str]:
    """Split ``name[@version-range]`` into ``(name, spec)``.

    ``"web-research"`` → ``("web-research", "*")``;
    ``"web-research@^1.2"`` → ``("web-research", "^1.2")``.
    """
    text = (reference or "").strip()
    if not text:
        raise SkillValidationError(
            "No skill named. Use 'gaia skill install <name>' or "
            "'<name>@<version-range>', e.g. 'web-research@^1.0'."
        )
    if "@" not in text:
        return text, "*"
    name, _, spec = text.partition("@")
    name, spec = name.strip(), spec.strip()
    if not name or not spec:
        raise SkillValidationError(
            f"Could not read the skill reference {reference!r}. Expected "
            "'<name>@<version-range>', e.g. 'web-research@^1.0' or "
            "'web-research@1.2.3'."
        )
    return name, spec


@dataclass
class InstallResult:
    """What an install actually did — the CLI and the UI both render this."""

    name: str
    version: str
    path: Path
    requested: str = "*"
    claimed_tier: str = ""
    attested_tier: str = ""
    installed_tier: str = ""
    signature: Optional[VerifiedSignature] = None
    permissions: list[str] = field(default_factory=list)
    replaced_version: str = ""

    @property
    def downgraded(self) -> bool:
        """True when the signature did not support the tier the skill claimed."""
        return bool(self.claimed_tier) and self.claimed_tier != self.installed_tier


def _interactive_confirm(prompt: str) -> bool:
    """Ask on the terminal; refuse when there is no terminal to ask."""
    from gaia.utils.terminal import stdin_is_interactive

    if not stdin_is_interactive():
        return False
    try:
        answer = input(f"{prompt} [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("y", "yes")


def install_skill(
    reference: str,
    *,
    manager: Optional[SkillManager] = None,
    base_url: Optional[str] = None,
    fetcher: Optional[Fetcher] = None,
    allow_experimental: bool = False,
    force: bool = False,
    confirm: Optional[Confirmer] = None,
    assume_yes: bool = False,
    check_only: bool = False,
) -> InstallResult:
    """Install ``name[@version-range]`` from the hub into the user skills root.

    Args:
        reference: ``name`` or ``name@<semver-range>``.
        manager: Supplies the destination root; defaults to the standard roots.
        base_url: Hub origin override.
        fetcher: Injected transport for catalog/artifact reads.
        allow_experimental: Required to install a skill whose effective tier is
            ``experimental`` — unattested code does not install by accident.
        force: Replace an already-installed copy.
        confirm: Prompt callback for dangerous grants at ``community``.
        assume_yes: Pre-approve dangerous grants (``--yes``, for CI).
        check_only: Run every check and stop before anything is written, so a
            caller can ask a person about an install only when it would go
            through. The result describes what the install would do.

    Returns:
        An :class:`InstallResult` describing the version, tier, and signature.

    Raises:
        SkillInstallError: the install was refused (tier opt-in missing, a
            dangerous grant declined, the skill is already installed, or the sign-in
            of a skill added from elsewhere can't be deleted to replace it).
        SkillPermissionError: a permission is un-bridged or above the ceiling.
        SkillSignatureError: a present signature does not verify.
        SkillNotFoundError: no published version satisfies the pin.
    """
    if allow_experimental or assume_yes:
        # Unsigned code, or a dangerous grant nobody is asked about.
        require_user_terminal("gaia skill install")
    name, spec = parse_skill_ref(reference)
    resolver = manager if manager is not None else SkillManager()
    destination_root = resolver.user_root
    target = skill_directory(destination_root, name, source=f"install {reference!r}")

    previous = SkillLock.load(destination_root).get(name)
    if target.exists() and not force:
        installed = f" (version {previous.version})" if previous else ""
        raise SkillInstallError(
            f"Skill '{name}' is already installed at {target}{installed}. Pass "
            f"--force to replace it, or remove it first with "
            f"'gaia skill remove {name}'.",
            app_message=(
                f"Skill '{name}' is already installed{installed}. GAIA kept "
                "the existing copy. Load that copy to use its instructions."
            ),
        )

    if previous is not None and previous.source != SOURCE_HUB:
        # It deletes that skill's sign-in and the level the person set.
        require_user_terminal("gaia skill install --force")

    remote = fetch_skill_manifest(name, base_url=base_url, fetcher=fetcher)
    version = remote.resolve(spec)
    artifact = remote.artifact(version)
    log.info("Resolved skill '%s' %s from pin %r", name, version, spec)

    confirmer = confirm or (
        (lambda _prompt: True) if assume_yes else _interactive_confirm
    )

    with tempfile.TemporaryDirectory(prefix="gaia-skill-install-") as tmp:
        workdir = Path(tmp)
        bundle = download_artifact(
            name,
            version,
            artifact,
            artifact_path(
                workdir,
                artifact.filename,
                origin=f"manifest for '{name}' {version}",
            ),
            base_url=base_url,
            fetcher=fetcher,
        )
        source_dir = _unpack_bundle(bundle, workdir / "unpacked", name=name)

        # The raw SKILL.md from R2 is authoritative. The bundle ships one too; if
        # they disagree, the bundle was repacked after publish and we stop.
        skill_markdown = fetch_skill_doc(
            name, version, base_url=base_url, fetcher=fetcher
        )
        source = f"Downloaded SKILL.md for '{name}' {version}"
        skill = parse_skill(skill_markdown, source=source)
        validate_skill(skill, source=source)
        _assert_matches_bundle(skill, source_dir, name=name, version=version)

        if skill.name != name:
            raise SkillBundleMismatchError(
                f"The downloaded SKILL.md names '{skill.name}', which disagrees with "
                f"the requested skill '{name}'. Refusing to install. Report this "
                "with both names."
            )
        if skill.version and skill.version != version:
            raise SkillBundleMismatchError(
                f"The downloaded SKILL.md for '{name}' {version} declares "
                f"version {skill.version!r}. Refusing to install a version "
                "mismatch — report this with the skill name and both versions."
            )

        signature = verify_bundle(
            source_dir,
            name=name,
            version=version,
            trust_store=TrustStore.load(destination_root),
        )
        claimed = skill.security_tier
        attested = attested_tier(signature)
        tier = effective_tier(claimed, attested)
        log.info(
            "Skill '%s' %s: claimed=%s attested=%s effective=%s (%s)",
            name,
            version,
            claimed,
            attested,
            tier,
            signature.describe(),
        )

        _gate_tier(
            skill,
            tier=tier,
            claimed=claimed,
            signature=signature,
            allow_experimental=allow_experimental,
            confirmer=confirmer,
        )

        result = InstallResult(
            name=name,
            version=version,
            path=target,
            requested=spec,
            claimed_tier=claimed,
            attested_tier=attested,
            installed_tier=tier,
            signature=signature,
            permissions=list(skill.gaia.permissions),
            replaced_version=previous.version if previous else "",
        )
        if check_only:
            return result

        # Built in a staging directory and swapped in whole, so a loader in
        # another process sees the old copy or the new one, never a partial one.
        staging = _staging_dir(destination_root, name)
        retired = staging / f"{name}.replaced"
        undo_incomplete = False
        try:
            staged = staging / name
            shutil.copytree(source_dir, staged, ignore=ignore_bytecode_caches)

            # Re-stamp only when the signature did not support the claim, so
            # `gaia skill info` and the loader read the enforced tier rather than the
            # publisher's. Rewriting SKILL.md invalidates the bundled
            # SIGNATURE.json's digest for that file, which is why an install that
            # honored the claim is left byte-identical and still verifiable; a
            # downgraded one records its verified provenance in the lock instead.
            if tier != claimed:
                signed_md = staged / SKILL_FILENAME
                restamped = parse_skill(
                    signed_md.read_text(encoding="utf-8"), source=str(signed_md)
                )
                restamped.gaia.security_tier = tier
                restamped.path = target / SKILL_FILENAME
                restamped.write(signed_md)
                log.info(
                    "Re-stamped '%s' %s from claimed tier '%s' to enforced '%s'; the "
                    "bundled %s no longer matches the rewritten %s (its verified "
                    "provenance is recorded in the skill lock)",
                    name,
                    version,
                    claimed,
                    tier,
                    SIGNATURE_FILENAME,
                    SKILL_FILENAME,
                )

            # Hashed after the re-stamp so the digest describes the bytes that land,
            # not the ones in the archive. `gaia skill lock` compares against this.
            installed_digest = content_digest(staged)

            if previous is not None and previous.source != SOURCE_HUB:
                from gaia.skills.setup import runs

                if previous.setup:
                    runs.stop_sign_ins(destination_root, name)
            with SkillLock.locked(destination_root) as lock:
                if target.exists() and not force:
                    raise SkillInstallError(
                        f"Skill '{name}' was installed at {target} by another "
                        "process while this install ran. Pass --force to "
                        "replace it.",
                        app_message=(
                            f"Another process just installed '{name}'. GAIA "
                            "kept that copy. Check it before using it."
                        ),
                    )
                previous = lock.get(name) or previous
                replaces_other = previous is not None and previous.source != SOURCE_HUB
                _swap_in(staged, target, retired)
                try:
                    if previous is not None and replaces_other:
                        forget_replaced(lock, previous)
                        lock.forget(name)
                    lock.record(
                        LockEntry(
                            name=name,
                            version=version,
                            requested=spec,
                            source=SOURCE_HUB,
                            # Record the origin actually fetched from, not the flag: `base_url` is
                            # None whenever the hub came from GAIA_HUB_URL or the default, and
                            # "which hub did this come from" is the provenance the lock exists for.
                            hub_url=base_url or get_hub_base_url(),
                            artifact_sha256=artifact.sha256,
                            artifact_filename=artifact.filename,
                            content_digest=installed_digest,
                            digest_engine=AUDIT_ENGINE,
                            claimed_tier=claimed,
                            attested_tier=attested,
                            installed_tier=tier,
                            signature={
                                "signed": signature.signed,
                                "key_id": signature.key_id,
                                "publisher": signature.publisher,
                                "role": signature.role,
                            },
                            permissions=list(skill.gaia.permissions),
                            path=str(target),
                        )
                    )
                    lock.save()
                except BaseException:
                    undo_incomplete = not _swap_back(
                        target, retired, staging / f"{name}.failed"
                    )
                    raise
        finally:
            _remove_staging(staging, target, retired, undo_incomplete)
    resolver.reload()

    # Read again under the lock: another process may have replaced the copy.
    result.replaced_version = previous.version if previous else ""
    return result


#: Directory under a skills root holding installs in progress. Discovery reads
#: only immediate children that hold a SKILL.md, so it is never loaded.
STAGING_DIRNAME = ".staging"


def _staging_dir(destination_root: Path, name: str) -> Path:
    """A fresh directory on the skills root's filesystem, so the swap is a rename."""
    parent = destination_root / STAGING_DIRNAME
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{name}.", dir=parent))


@contextmanager
def replacing(target: Path) -> Iterator[None]:
    """Empty *target* for new contents; if the block fails, its old ones come back.

    The folder itself stays: on Windows it can't be moved or deleted while a sign-in
    of the skill runs in it.

    Raises:
        SkillInstallError: something in it is in use, so nothing was moved.
    """
    staging = _staging_dir(target.parent, target.name)
    retired = staging / "replaced"
    failed = staging / "failed"
    retired.mkdir()
    failed.mkdir()
    emptied = done = False
    try:
        try:
            _move_contents(target, retired)
        except OSError as exc:
            raise SkillInstallError(
                f"Could not replace {target}: {exc}. Close anything using files in it "
                "(an editor, a running tool), then try again."
            ) from exc
        emptied = True
        yield
        done = True
    except BaseException as exc:
        try:
            # Until the folder was emptied, what is still in it is the old skill's.
            if emptied:
                _move_contents(target, failed)
            _move_contents(retired, target)
        except OSError as undo_exc:
            if isinstance(exc, Exception):
                raise SkillInstallError(
                    f"{exc} Putting the previous copy back also failed ({undo_exc}); "
                    f"it is kept at {retired}. Move it back to {target}."
                ) from exc
        raise
    finally:
        _remove_staging(staging, target, retired, not done and any(retired.iterdir()))


def _move_contents(source: Path, target: Path) -> None:
    """Move everything in *source* to *target*, or nothing."""
    names = [child.name for child in sorted(source.iterdir())]
    try:
        for name in names:
            replace_retrying(source / name, target / name)
    except BaseException:
        for name in names:
            if (target / name).exists() and not (source / name).exists():
                replace_retrying(target / name, source / name)
        raise


def _swap_in(staged: Path, target: Path, retired: Path) -> None:
    """Replace *target* with *staged* by two renames, restoring it if the second fails."""
    if target.exists():
        try:
            replace_retrying(target, retired)
        except OSError as exc:
            raise SkillInstallError(
                f"Could not move the installed copy at {target} aside to replace "
                f"it: {exc}. Close anything using files in it (an editor, a "
                "running tool) and retry the install."
            ) from exc
    try:
        replace_retrying(staged, target)
    except OSError as exc:
        kept = ""
        if retired.exists():
            try:
                replace_retrying(retired, target)
            except OSError as restore_exc:
                kept = (
                    f" Restoring the previous copy also failed ({restore_exc}); it "
                    f"is kept at {retired} — move it back to {target}."
                )
        raise SkillInstallError(
            f"Could not move the new copy into {target}: {exc}.{kept} Close "
            "anything using the skills folder and retry the install."
        ) from exc


def _swap_back(target: Path, retired: Path, failed: Path) -> bool:
    """Undo a swap whose lock entry could not be saved, so files and lock agree.

    The new copy is renamed aside rather than deleted, so a file in it that
    another program holds open cannot leave a half-deleted skill in place.
    Returns False when the previous copy is not back at *target*.
    """
    try:
        replace_retrying(target, failed)
        if retired.exists():
            replace_retrying(retired, target)
        return True
    except OSError as exc:
        log.error(
            "Could not undo the install at %s after its lock entry failed to save: "
            "%s. The previous copy is kept at %s; move it back to %s by hand.",
            target,
            exc,
            retired,
            target,
        )
        return False


def _remove_staging(
    staging: Path, target: Path, retired: Path, undo_incomplete: bool
) -> None:
    if undo_incomplete or (retired.exists() and not target.exists()):
        # Holds the only copy of the previous install; never delete it.
        log.error(
            "Kept %s: it holds the previous copy of %s, which could not be put "
            "back. Move it back by hand.",
            retired,
            target,
        )
        return
    try:
        shutil.rmtree(staging)
    except OSError as exc:
        log.warning(
            "Could not remove the skill staging directory %s: %s. It holds no "
            "installed skill; delete it by hand.",
            staging,
            exc,
        )


def _move_aside_for_removal(root: Path, name: str, target: Path) -> Path:
    """Rename *target* into the staging area so a removal is all or nothing."""
    parent = root / STAGING_DIRNAME
    parent.mkdir(parents=True, exist_ok=True)
    retired = Path(tempfile.mkdtemp(prefix=f"{name}.removed.", dir=parent))
    retired.rmdir()
    try:
        replace_retrying(target, retired)
    except OSError as exc:
        held = _find_held_file(target)
        what = f"{held} is open in another program" if held else f"{exc}"
        raise SkillInstallError(
            f"Could not remove skill '{name}': {what}. Nothing was deleted. "
            f"Close the program using files in {target} (an editor, a terminal "
            "open in that folder, a running tool) and try again."
        ) from exc
    return retired


def _find_held_file(directory: Path) -> Optional[Path]:
    """The first file under *directory* that cannot be renamed, if any.

    Each file is renamed to a sibling name and straight back, which Windows
    refuses for a file another program holds open.
    """
    try:
        files = [p for p in sorted(directory.rglob("*")) if p.is_file()]
    except OSError:
        return None
    for path in files:
        probe = path.with_name(path.name + ".gaia-remove-probe")
        try:
            os.replace(path, probe)
        except OSError:
            return path
        try:
            os.replace(probe, path)
        except OSError as exc:
            raise SkillInstallError(
                f"Could not remove skill: checking {path} for a lock renamed it to "
                f"{probe}, and renaming it back failed ({exc}). Rename {probe} "
                f"back to {path.name}, close the program using it, and try again."
            ) from exc
    return None


def require_compatible_core(skill: Skill) -> None:
    """Refuse an incompatible install, import or capture before touching the old copy."""
    from gaia.version import __version__

    minimum = skill.gaia.min_gaia_version
    try:
        compatible = core_satisfies(minimum, __version__)
    except ValueError as exc:
        raise SkillInstallError(
            f"Cannot check GAIA compatibility for skill '{skill.name}': {exc}"
        ) from exc
    if not compatible:
        message = (
            f"Skill '{skill.name}' requires GAIA {minimum} or later. "
            f"You're running {__version__}. Update GAIA first, then try again."
        )
        raise SkillInstallError(message, app_message=message)


def _gate_tier(
    skill: Skill,
    *,
    tier: str,
    claimed: str,
    signature: Optional[VerifiedSignature],
    allow_experimental: bool,
    confirmer: Confirmer,
) -> None:
    """Run the core version, tier and permission gates before install or import.

    ``signature`` is ``None`` for ``gaia skill import``, which has no hub
    provenance to verify and always lands at the lowest tier.
    """
    require_compatible_core(skill)
    permissions = skill.parsed_permissions()

    # v1 has no local-capability sandbox, so a skill wanting one is refused at
    # every tier. A 'verified' stamp does not conjure an enforcement layer.
    refuse_unbridged_permissions(permissions, skill_name=skill.name)

    enforce_tier_ceiling(permissions, tier=tier, skill_name=skill.name)

    if tier == LOWEST_TIER and not allow_experimental:
        if signature is None:
            why = "it was imported, and nothing attests to an imported skill"
        elif claimed != tier:
            why = f"its signature attests only to '{tier}' ({signature.describe()})"
        else:
            why = "it is published at that tier"
        # Name the concrete risk when the skill ships code. "Unsandboxed" is
        # abstract; "its tools.py runs in your agent's process" is the decision the
        # user is actually being asked to make.
        code_warning = (
            f" This skill ships {SKILL_TOOLS_FILENAME} providing "
            f"{', '.join(skill.tool_names)} — that Python is imported and run "
            "in your agent's own process, with your agent's access, the first "
            "time the skill loads."
            if skill.gaia.tools
            else " This skill is instruction-only: it ships no code, but its "
            "instructions still reach the model."
        )
        raise SkillInstallError(
            f"Skill '{skill.name}' installs at '{LOWEST_TIER}' because {why}. "
            f"Experimental skills are neither signed by a publisher GAIA trusts nor "
            f"audited, and v1 has no sandbox to contain one.{code_warning} "
            "Installing is therefore an explicit choice: re-run with "
            f"--allow-experimental if you trust the source. See {_DOCS}",
            app_message=(
                f"GAIA did not install '{skill.name}'. It is experimental because "
                f"{why}.{code_warning} Chat cannot approve experimental skills. "
                "Choose a verified skill instead."
            ),
        )

    risky = dangerous_grants(permissions)
    if risky and tier != "verified":
        listed = ", ".join(str(p) for p in risky)
        approved = confirmer(
            f"Skill '{skill.name}' ({tier}) requests dangerous permission(s): "
            f"{listed}. Grant them?"
        )
        if not approved:
            raise SkillInstallError(
                f"Install of '{skill.name}' declined: the dangerous permission(s) "
                f"{listed} were not granted. Only a 'verified' (AMD-signed, "
                "audited) skill has these pre-approved; at "
                f"'{tier}' they need your explicit consent. Re-run with --yes to "
                f"grant them non-interactively. See {_DOCS}",
                app_message=(
                    f"GAIA did not install '{skill.name}'. Chat cannot grant "
                    f"the requested permissions ({listed}). Choose a skill that "
                    "doesn't need those permissions."
                ),
            )


def _assert_matches_bundle(
    skill: Skill, source_dir: Path, *, name: str, version: str
) -> None:
    """Refuse when the bundle's own SKILL.md differs from the one R2 served.

    The signature covers the bundle's copy; the R2 object is what we parse. If
    they diverge, one of them was changed after publish, and we cannot tell which
    — so neither is trustworthy.
    """
    bundled = source_dir / SKILL_FILENAME
    if not bundled.is_file():
        raise SkillValidationError(
            f"The bundle for '{name}' {version} contains no {SKILL_FILENAME}. A "
            "skill bundle must ship its manifest — refusing to install."
        )
    bundled_skill = parse_skill(
        bundled.read_text(encoding="utf-8"), source=str(bundled)
    )
    if (
        bundled_skill.name != skill.name
        or bundled_skill.security_tier != skill.security_tier
        or bundled_skill.gaia.min_gaia_version != skill.gaia.min_gaia_version
        or sorted(bundled_skill.gaia.permissions) != sorted(skill.gaia.permissions)
    ):
        raise SkillBundleMismatchError(
            f"The {SKILL_FILENAME} inside the bundle for '{name}' {version} "
            "disagrees with the published copy (name, min_gaia_version, security_tier, or "
            "permissions differ). One of them was modified after publish — "
            "refusing to install either. Report this with the skill name and "
            "version."
        )


#: Unpacked-size caps for a skill bundle; real skills are under 1 MB.
BUNDLE_MAX_MEMBER_BYTES = 100 * 1024 * 1024
BUNDLE_MAX_TOTAL_BYTES = 500 * 1024 * 1024


def _unpack_bundle(archive: Path, destination: Path, *, name: str) -> Path:
    """Extract a skill bundle, refusing unsafe entries, and return its root."""
    destination = Path(destination)
    try:
        safe_extract(
            archive,
            destination,
            kind="zip",
            max_member_bytes=BUNDLE_MAX_MEMBER_BYTES,
            max_total_bytes=BUNDLE_MAX_TOTAL_BYTES,
        )
    except ArchiveSizeError as exc:
        raise SkillValidationError(
            f"Refusing to extract the bundle for '{name}': {exc}. The bundle is "
            "larger than GAIA allows for a skill; nothing was installed."
        ) from exc
    except ArchiveError as exc:
        raise SkillValidationError(
            f"Refusing to extract the bundle for '{name}': {exc}. The bundle is "
            "malformed or hostile; nothing was installed."
        ) from exc
    except zipfile.BadZipFile as exc:
        raise SkillValidationError(
            f"The bundle downloaded for '{name}' is not a valid .zip: {exc}. Retry "
            "the install; if it persists the published artifact is corrupt — report "
            "it with the skill name and version."
        ) from exc

    if (destination / SKILL_FILENAME).is_file():
        return destination
    candidates = sorted(destination.glob(f"*/{SKILL_FILENAME}"))
    if len(candidates) == 1:
        return candidates[0].parent
    if not candidates:
        raise SkillValidationError(
            f"No {SKILL_FILENAME} in the bundle for '{name}'. A published skill "
            f"bundle must contain {SKILL_FILENAME} at its root or one level down."
        )
    found = ", ".join(c.parent.name for c in candidates)
    raise SkillValidationError(
        f"The bundle for '{name}' contains more than one skill ({found}). A "
        "published bundle must hold exactly one."
    )


# ---------------------------------------------------------------------------
# Remove
# ---------------------------------------------------------------------------


@dataclass
class RemoveResult:
    """What ``gaia skill remove`` deleted."""

    name: str
    path: Path
    version: str = ""
    was_locked: bool = False


def remove_skill(name: str, *, manager: Optional[SkillManager] = None) -> RemoveResult:
    """Delete an installed skill from the user root and drop its lock entry.

    Only the writable user root is touched. An agent-bundled or Claude-imported
    skill is refused with the reason — deleting files inside an installed agent
    package or a user's ``.claude/skills`` is not this command's business.

    Raises:
        SkillNotFoundError: nothing of that name is installed in the user root.
        SkillInstallError: the skill exists but lives in a read-only root, or a token
            it has saved couldn't be deleted.
        SkillValidationError: ``name`` is not a bare skill name — ``.``, ``..``
            and absolute paths all resolve to a real directory outside the root.
    """
    resolver = manager if manager is not None else SkillManager()
    root = resolver.user_root
    target = skill_directory(root, name, source=f"remove {name!r}")

    if not target.is_dir():
        discovered = resolver.discover().get(name)
        if discovered is not None:
            raise SkillInstallError(
                f"Skill '{name}' is not installed in {root} — it comes from the "
                f"'{discovered.root}' root ({discovered.directory}). "
                "'gaia skill remove' only deletes skills you installed. Remove an "
                "agent-bundled skill by uninstalling its agent; a Claude Code "
                "import by deleting it from .claude/skills/.",
                app_message=(
                    f"GAIA didn't remove '{name}'. It comes from '{discovered.root}'. "
                    "GAIA can remove only skills you installed."
                ),
            )
        raise SkillNotFoundError(
            f"No installed skill named '{name}' in {root}. List what is installed "
            "with 'gaia skill list'.",
            app_message=(
                f"No installed skill named {name!r}. Nothing was removed. "
                "Check the skill name."
            ),
        )

    with SkillLock.locked(root) as lock:
        entry = lock.get(name)
        if entry is not None:
            from gaia.connectors.errors import ConnectorsError
            from gaia.skills.setup import forget_tokens

            # First: a token left behind would outlive the only thing that lists it.
            try:
                forget_tokens(entry)
            except ConnectorsError as exc:
                raise SkillInstallError(
                    f"'{name}' was not removed: its saved tokens couldn't be deleted. "
                    f"{exc}"
                ) from exc
        # One rename takes the whole folder or none of it; rmtree alone can
        # stop halfway on a file another program holds open (Windows).
        retired = _move_aside_for_removal(root, name, target)
        was_locked = lock.forget(name)
        if was_locked:
            lock.save()
    try:
        shutil.rmtree(retired)
    except OSError as exc:
        log.warning(
            "Removed skill '%s', but could not delete its old files at %s: %s. "
            "GAIA no longer loads them; delete the folder by hand.",
            name,
            retired,
            exc,
        )
    from gaia.skills.activity import forget

    forget(root, name)
    resolver.reload()
    log.info("Removed skill '%s' from %s", name, target)

    return RemoveResult(
        name=name,
        path=target,
        version=entry.version if entry else "",
        was_locked=was_locked,
    )


__all__ = [
    "Confirmer",
    "InstallResult",
    "RemoveResult",
    "SkillBundleMismatchError",
    "SkillInstallError",
    "install_skill",
    "parse_skill_ref",
    "remove_skill",
]
