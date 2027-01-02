# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check the live hub serves every skill under ``hub/skills/`` as users get it.

Run after ``util/publish_skills.py``. For each skill in the repo it confirms the
hub catalogue lists the expected version, then installs by name into a
throwaway skills folder through the same installer users run, which downloads
the bundle, checks its digest and verifies its signature. A skill passes only
when the signature is GAIA's built-in AMD key and the installed tier is the one
the skill claims.

Read-only on the hub; nothing touches the real ``~/.gaia``.

Usage::

    python util/verify_published_skills.py                 # GAIA_HUB_URL or production
    python util/verify_published_skills.py --hub-url URL --only rss-digest
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SKILLS_DIR = REPO_ROOT / "hub" / "skills"

# Older clients ignore min_gaia_version. Keep their last working downloads live.
LAST_UNCHECKED_CORE = "0.28.2"
HELD_VERSIONS = {
    # name: (bundled version, version served by the hub)
    "data-explore": ("1.0.3", "1.0.2"),
    "log-triage": ("1.2.5", "1.2.3"),
    "report-from-sources": ("1.1.3", "1.1.0"),
    "send-email": ("1.0.3", "1.0.1"),
    "slide-decks": ("1.0.5", "1.0.1"),
}


def discover(skills_dir: Path, only: Sequence[str]) -> List[Path]:
    """A full release must still account for each held skill."""
    from gaia.skills.errors import SkillValidationError

    found = sorted(p.parent for p in skills_dir.glob("*/SKILL.md"))
    required = set(only)
    if not only and skills_dir.resolve() == DEFAULT_SKILLS_DIR:
        required.update(HELD_VERSIONS)
    missing = required - {d.name for d in found}
    if missing:
        raise SkillValidationError(
            f"No skill folder under {skills_dir} for: {', '.join(sorted(missing))}"
        )
    if not found:
        raise SkillValidationError(f"No skills (*/SKILL.md) under {skills_dir}.")
    return [d for d in found if not only or d.name in required]


def release_version(skill) -> str:
    """The exact version the shared catalogue may offer to unpinned installs."""
    from gaia.hub.catalog import core_satisfies
    from gaia.skills.errors import SkillValidationError

    # The publisher accepts an omitted floor only for unchanged signed bundles.
    minimum = skill.gaia.min_gaia_version or LAST_UNCHECKED_CORE
    held = HELD_VERSIONS.get(skill.name)
    if held and skill.version == held[0] and minimum == "0.28.3":
        return held[1]
    if held or not core_satisfies(minimum, LAST_UNCHECKED_CORE):
        raise SkillValidationError(
            f"Review compatibility with GAIA {LAST_UNCHECKED_CORE} before publishing "
            f"'{skill.name}' {skill.version} (min_gaia_version: {minimum}). "
            "Check HELD_VERSIONS in util/verify_published_skills.py."
        )
    return str(skill.version)


def check_starter_versions(skills_dir: Path, base_dir: Path) -> None:
    """Apply release policy offline, comparing versions with the PR's base."""
    from gaia.skills.errors import SkillValidationError
    from gaia.skills.format import parse_skill_file
    from gaia.skills.publish import require_publishable_version

    for directory in discover(skills_dir, ()):
        skill = parse_skill_file(directory)
        require_publishable_version(skill, directory)
        release_version(skill)
        if skill.gaia.min_gaia_version:
            continue
        # Grandfather only existing versions whose signed files omit the field.
        previous = base_dir / directory.name / "SKILL.md"
        if previous.is_file():
            old = parse_skill_file(previous)
            if old.version == skill.version and not old.gaia.min_gaia_version:
                continue
        raise SkillValidationError(
            f"Set metadata.gaia.min_gaia_version in {directory / 'SKILL.md'} "
            "to the oldest GAIA version tested with this skill."
        )


@dataclass
class Check:
    name: str
    version: str
    ok: bool
    detail: str = ""


def verify_skill(
    directory: Path, catalog: dict, *, hub_url: str, home: Path, fetcher=None
) -> Check:
    from gaia.hub.catalog import core_satisfies
    from gaia.skills.errors import SkillError
    from gaia.skills.format import parse_skill_file
    from gaia.skills.hub import fetch_skill_manifest
    from gaia.skills.install import install_skill
    from gaia.skills.manager import SkillManager
    from gaia.skills.signing import ROLE_AMD

    skill = parse_skill_file(directory)
    name, version = skill.name, release_version(skill)

    entry = catalog.get(name)
    if entry is None:
        return Check(name, version, False, "not in the hub catalogue")
    listed = str(entry.get("latest_version") or entry.get("version") or "")
    if listed != version:
        return Check(name, version, False, f"hub lists {listed or 'no version'}")

    manager = SkillManager(
        user_skills_root=home / name / "skills", claude_skill_dirs=[home / "none"]
    )
    try:
        # gaiacpp reads latest_version. Python resolves the highest stable version.
        manifest = fetch_skill_manifest(name, base_url=hub_url, fetcher=fetcher)
        if manifest.latest_version != version:
            return Check(
                name, version, False, f"manifest lists {manifest.latest_version}"
            )
        selected = manifest.resolve("*")
        if selected != version:
            return Check(name, version, False, f"unpinned install selects {selected}")
        result = install_skill(
            name,
            manager=manager,
            base_url=hub_url,
            fetcher=fetcher,
            assume_yes=True,
        )
        minimum = parse_skill_file(result.path).gaia.min_gaia_version
        if not core_satisfies(minimum, LAST_UNCHECKED_CORE):
            return Check(
                name,
                version,
                False,
                f"Download requires GAIA {minimum}, above {LAST_UNCHECKED_CORE}",
            )
    except SkillError as exc:
        return Check(name, version, False, f"install failed: {exc}")

    if result.version != version:
        return Check(name, version, False, f"install selected {result.version}")
    signature = result.signature
    if signature is None or not signature.signed:
        return Check(name, version, False, "installed unsigned")
    if signature.role != ROLE_AMD:
        return Check(
            name,
            version,
            False,
            f"signed by {signature.key_id} (role {signature.role or 'untrusted'}), "
            "not GAIA's built-in AMD key",
        )
    if result.downgraded:
        return Check(
            name,
            version,
            False,
            f"installed as {result.installed_tier}, claims {result.claimed_tier}",
        )
    return Check(name, version, True, f"{result.installed_tier}, AMD-signed")


def run(
    skills_dir: Path,
    hub_url: str,
    only: Sequence[str] = (),
    *,
    fetcher=None,
    cache_path: Optional[Path] = None,
) -> List[Check]:
    from gaia.skills.hub import search_skills

    directories = discover(skills_dir, only)

    with tempfile.TemporaryDirectory(prefix="gaia-verify-skills-") as tmp:
        home = Path(tmp)
        found = search_skills(
            "",
            base_url=hub_url,
            fetcher=fetcher,
            cache_path=cache_path or home / "catalog-cache.json",
            force=True,
        )
        if found.offline:
            raise SystemExit(
                f"The hub at {hub_url} did not answer; refusing to verify against "
                "a cached catalogue."
            )
        catalog = {str(e.get("id") or e.get("name")): e for e in found.entries}
        return [
            verify_skill(d, catalog, hub_url=hub_url, home=home, fetcher=fetcher)
            for d in directories
        ]


def main(argv: Optional[Sequence[str]] = None) -> int:
    from gaia.hub.catalog import get_hub_base_url

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hub-url", default=get_hub_base_url())
    parser.add_argument("--skills-dir", type=Path, default=DEFAULT_SKILLS_DIR)
    parser.add_argument("--only", nargs="*", default=[], help="Skill names")
    args = parser.parse_args(argv)

    from gaia.skills.errors import SkillError

    hub_url = args.hub_url.rstrip("/")
    try:
        checks = run(args.skills_dir, hub_url, args.only)
    except SkillError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Hub: {hub_url}\n\n{'SKILL':<22} {'VERSION':<10} RESULT")
    for c in checks:
        print(f"{c.name:<22} {c.version:<10} {'ok' if c.ok else 'FAIL'}  {c.detail}")
    failed = [c for c in checks if not c.ok]
    if failed:
        print(
            f"\n{len(failed)} of {len(checks)} skill(s) are not served as shipped. "
            "Re-run release_skills.yml, or bump the skill's version if its "
            "published contents differ.",
            file=sys.stderr,
        )
        return 1
    print(f"\nAll {len(checks)} skills install from the hub, AMD-signed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
