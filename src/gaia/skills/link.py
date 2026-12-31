# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Add skills from a pasted link — one skill or a whole library.

Accepted links:

* ``https://github.com/<owner>/<repo>`` — every ``SKILL.md`` in the repo
* ``https://github.com/<owner>/<repo>/tree/<ref>/<path>`` — only under ``path``
* ``https://github.com/<owner>/<repo>/blob/<ref>/<path>/SKILL.md`` — that skill
* ``<owner>/<repo>`` shorthand, as ``npx skills add`` takes it
* ``https://skills.sh/<owner>/<repo>[/<skill>]`` — the GitHub repo it lists
* any other ``https://…/*.zip`` — a bundle holding one or more skills

:func:`preview_link` downloads and audits without writing anything, so a UI can
show what a library holds — and what its audit found — before the user agrees.
:func:`add_from_link` then imports the chosen skills through
:func:`gaia.skills.capture.import_bundle`, the same gate ``gaia skill import``
uses: every skill lands ``experimental``, a BLOCK verdict never lands, and code
(``tools.py`` or ``scripts/``) needs an explicit opt-in.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional
from urllib.parse import quote, urlparse

from gaia.logger import get_logger
from gaia.skills.errors import SkillError
from gaia.skills.format import SKILL_FILENAME, parse_skill_file
from gaia.skills.manager import SkillManager
from gaia.utils.archive import ArchiveError, safe_extract

if TYPE_CHECKING:
    from gaia.skills.lock import LockEntry
    from gaia.skills.safety import Checked, Material

log = get_logger(__name__)

#: Shown before anything from a link is added. Every surface renders this text.
SECURITY_WARNING = (
    "Skills from a link are written by someone else. A skill's instructions steer "
    "what GAIA does with your files, shell, and accounts, and a skill that ships "
    "code (tools.py or scripts/) runs that code on this PC. GAIA audits each skill "
    "and refuses anything the audit blocks, but an audit is not a guarantee. Only "
    "add skills from people you trust, and read what they do first."
)

#: One-click libraries. Each name also works anywhere a link does
#: (``/skills add pstack``), and always fetches the library's latest version.
FEATURED_LIBRARIES: List[Dict[str, str]] = [
    {
        "id": "pstack",
        "name": "pstack",
        "url": "https://github.com/michael-denyer/pstack-claude",
        "description": "Engineering workflows: design, review, CI fixes, TDD, "
        "PR hygiene (MIT)",
    },
]

#: Largest download accepted, and largest unpacked size: a skills library is text.
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
MAX_UNPACKED_BYTES = 300 * 1024 * 1024
#: More SKILL.md files than this is not a skills library.
MAX_SKILLS = 500

#: Licence and notice files carried into every skill installed from a library,
#: so an MIT-style notice travels with each copy.
_NOTICE_PREFIXES = ("license", "licence", "notice", "copying")

#: Prefix of the origin recorded for a skill added from a file or folder on this PC.
LOCAL_ORIGIN = "local:"
#: The end of ``tracker-1.2``, ``tracker_v2``, ``tracker (1)`` and ``tracker - Copy``.
_VERSION_OR_COPY = re.compile(
    r"(?<=\w)(?:[\s._-]+v?\d+(?:\.\d+)*(?:[.-]?(?:alpha|beta|rc|dev)[.-]?\d*)?"
    r"|\s*\(\d+\)|[\s._-]+copy)$"
)

#: Where an archive is unpacked inside the work dir.
_UNPACKED = "unpacked"

_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}
_REPO_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
#: A preview's pin, as :func:`_archive_pin` writes it.
_PIN = re.compile(r"commit:[0-9a-f]{40}|sha256:[0-9a-f]{64}")


class SkillLinkError(SkillError):
    """A link could not be read as a skill or skills library."""


class NoSkillFoundError(SkillLinkError):
    """What was given holds no ``SKILL.md``."""


class SkillLinkNotFoundError(SkillLinkError):
    """The download URL answered 404."""

    def __init__(self, message: str, link: str, hint: Optional[str] = None):
        super().__init__(message)
        #: The link named in *message*, for a surface that words the error itself.
        self.link = link
        self.hint = hint


_PRIVATE_REPO = (
    "Check the link — a private repository can't be read without signing in."
)


#: How a GAIA app user adds a skill they have a copy of: no terminal involved.
APP_LOCAL_COPY_REMEDY = (
    "If you have a copy of the skill, put its folder in the skills folder "
    "inside .gaia in your home folder."
)

#: The same, for someone at the gaia command line.
CLI_LOCAL_COPY_REMEDY = "Add it from a local copy with 'gaia skill import <folder>'."


class SkillLinkChangedError(SkillLinkError):
    """What the link serves now is not what the user previewed."""


@dataclass
class LinkSource:
    """Where a pasted link resolves to."""

    #: What the user pasted, recorded as each skill's origin.
    link: str
    #: The https URL of the zip actually downloaded.
    download_url: str
    #: Path inside the archive to search (``""`` = all of it).
    subpath: str = ""
    #: Only this skill, when the link named one.
    only_skill: Optional[str] = None
    #: ``owner/repo`` for a GitHub source, for display.
    repo: Optional[str] = None


@dataclass
class LinkSkill:
    """One skill found behind a link, and what its audit said."""

    name: str
    description: str
    #: Folder of the skill, relative to the library root.
    path: str
    has_code: bool = False
    #: What the skill declares it may do: ``{"grant": ..., "text": ...}`` with
    #: the raw grant and a plain-language sentence, in declared order.
    permissions: List[Dict[str, str]] = field(default_factory=list)
    #: The permissions could not be read, so ``permissions`` being empty does
    #: not mean the skill declares none.
    permissions_unreadable: bool = False
    verdict: str = ""
    findings: List[str] = field(default_factory=list)
    version: str = ""
    installed: bool = False
    #: What is installed now under this name, and where it came from.
    installed_version: str = ""
    installed_from: str = ""
    #: Installed from this same source, so adding it again updates it in place.
    update: bool = False
    #: Why this skill cannot be added (unparseable, BLOCK, duplicate name).
    error: Optional[str] = None
    #: The two-tier safety check so far, for a package dropped into an app.
    safety: Optional[Dict[str, Any]] = None
    #: Ask for the review's result with this; empty when none is running.
    check_id: str = ""
    #: What about the package GAIA hasn't tested (:data:`gaia.skills.shapes.UNTESTED`).
    untested: List[str] = field(default_factory=list)


@dataclass
class LinkPreview:
    link: str
    source: str
    skills: List[LinkSkill]
    #: What was audited: ``commit:<sha>`` for a GitHub archive, else
    #: ``sha256:<digest>`` of the downloaded bytes. Pass it to
    #: :func:`add_from_link` so what lands is exactly what the user reviewed.
    pin: str = ""
    warning: str = SECURITY_WARNING

    def to_dict(self) -> Dict[str, Any]:
        view = asdict(self)
        for skill in view["skills"]:
            if skill["safety"] is None:
                del skill["safety"], skill["check_id"]
            if not skill["untested"]:
                del skill["untested"]
        return view


@dataclass
class LinkAddResult:
    added: List[Dict[str, Any]] = field(default_factory=list)
    failed: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def resolve_link(link: str) -> LinkSource:
    """Turn a pasted link into the zip to download and the part of it to read."""
    text = (link or "").strip().rstrip("/")
    if not text:
        raise SkillLinkError("Paste a link to a skill or skills library.")
    featured = {f["id"]: f["url"] for f in FEATURED_LIBRARIES}
    if text.lower() in featured:
        text = featured[text.lower()]

    # A link copied from a browser address bar carries a query and a fragment
    # (?tab=readme-ov-file, #readme). Neither names a folder, and left on they
    # make a repo read as "repo.git" and the owner/repo shorthand fail the https
    # check, so read the repository out of the link without them. A .zip link
    # keeps its query, which is often the signed token that makes it download.
    bare = text.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    if bare.endswith(".git"):
        bare = bare[: -len(".git")]

    shorthand = bare.split("/")
    if (
        "://" not in bare
        and len(shorthand) == 2
        and all(_REPO_PART.match(p) for p in shorthand)
    ):
        return _github(text, shorthand[0], shorthand[1], ref="HEAD", rest=[])

    if bare.startswith(("github.com/", "skills.sh/")):
        bare = "https://" + bare
    parsed = urlparse(bare)
    if "://" not in bare:
        raise SkillLinkError(
            f"{link!r} doesn't look like a link. Paste a full https:// GitHub, "
            "skills.sh or .zip link."
        )
    if parsed.scheme != "https":
        raise SkillLinkError(
            f"Refusing {link!r}: only https links are accepted, because a skill "
            "fetched over an unencrypted connection can be altered in transit."
        )
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]

    if host in ("github.com", "www.github.com"):
        if len(parts) < 2:
            raise SkillLinkError(
                f"{link!r} is not a repository link. Use "
                "https://github.com/<owner>/<repo>."
            )
        owner, repo = parts[0], parts[1]
        if len(parts) >= 4 and parts[2] in ("tree", "blob"):
            return _github(text, owner, repo, ref=parts[3], rest=parts[4:])
        if len(parts) == 2:
            return _github(text, owner, repo, ref="HEAD", rest=[])
        raise SkillLinkError(
            f"{link!r} points at a GitHub page that is not a repository, folder, or "
            "file. Paste the repository link, or a /tree/<branch>/<folder> link."
        )

    if host in ("skills.sh", "www.skills.sh"):
        if len(parts) < 2:
            raise SkillLinkError(
                f"{link!r} is not a skills.sh skill or repository page. Use "
                "https://skills.sh/<owner>/<repo>/<skill>."
            )
        source = _github(text, parts[0], parts[1], ref="HEAD", rest=[])
        source.only_skill = parts[2] if len(parts) >= 3 else None
        return source

    if parsed.path.lower().endswith(".zip"):
        return LinkSource(link=text, download_url=text)

    raise SkillLinkError(
        f"GAIA can't read skills from {link!r}. Paste a GitHub repository or folder "
        "link, a skills.sh link, or an https link to a .zip."
    )


def _github(
    link: str, owner: str, repo: str, *, ref: str, rest: List[str]
) -> LinkSource:
    if not all(_REPO_PART.match(p) and p not in (".", "..") for p in (owner, repo)):
        raise SkillLinkError(f"{link!r} does not name a GitHub repository.")
    subpath = "/".join(rest)
    if rest and rest[-1] == SKILL_FILENAME:
        subpath = "/".join(rest[:-1])
    return LinkSource(
        link=link,
        download_url=(
            f"https://codeload.github.com/{owner}/{repo}/zip/{quote(ref, safe='')}"
        ),
        subpath=subpath,
        repo=f"{owner}/{repo}",
    )


def _download(url: str, destination: Path) -> Path:
    """Fetch *url* to *destination* through GAIA's SSRF-guarded web client.

    The client refuses hosts that resolve to private, loopback or link-local
    addresses — on every redirect hop — so a pasted link can't reach this PC's
    own services or the local network.
    """
    import requests

    from gaia.web.client import WebClient

    log.info("Downloading skills from %s", url)
    try:
        WebClient().download(
            url,
            save_dir=str(destination.parent),
            filename=destination.name,
            max_size=MAX_DOWNLOAD_BYTES,
        )
    except ValueError as exc:
        raise SkillLinkError(
            f"Refusing {url}: {exc} Skills can only be added from public https "
            "addresses."
        ) from exc
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        if status == 404:
            # Neutral: each surface adds the local-copy remedy its user can follow.
            raise SkillLinkNotFoundError(
                f"Nothing found at {url}. {_PRIVATE_REPO}", url
            ) from exc
        raise SkillLinkError(f"Could not download {url}: {exc}.") from exc
    except (requests.RequestException, IOError) as exc:
        raise SkillLinkError(
            f"Could not download {url}: {exc}. Check the link and your network."
        ) from exc
    return destination


def _archive_pin(archive: Path, source: LinkSource) -> str:
    """``commit:<sha>`` for a GitHub archive, else the sha256 of the archive bytes.

    Only a GitHub source may pin by commit: the add re-downloads codeload at that
    commit. Any other host can stamp the same zip comment on a different archive.
    """
    with zipfile.ZipFile(archive) as zf:
        comment = zf.comment.decode("ascii", "ignore").strip()
    if source.repo and re.fullmatch(r"[0-9a-f]{40}", comment):
        return f"commit:{comment}"
    return "sha256:" + hashlib.sha256(archive.read_bytes()).hexdigest()


def _skip_links(archive: Path) -> Path:
    """Rewrite *archive* without symlink members, which a skill can't ship anyway."""
    with zipfile.ZipFile(archive) as src:
        links = [
            i for i in src.infolist() if (i.external_attr >> 16) & 0o170000 == 0o120000
        ]
        if not links:
            return archive
        cleaned = archive.with_name("nolinks.zip")
        with zipfile.ZipFile(cleaned, "w", zipfile.ZIP_DEFLATED) as dst:
            for info in src.infolist():
                if info not in links:
                    dst.writestr(info, src.read(info))
    log.info("Skipped %d symlink(s) in %s", len(links), archive)
    return cleaned


def fetch_library(
    source: LinkSource, workdir: Path, *, expect_pin: Optional[str] = None
) -> tuple:
    """Download and unpack *source*; return ``(directory to search, pin)``.

    Raises:
        SkillLinkChangedError: *expect_pin* was given and the download does not
            match it. Checked before anything is unpacked.
    """
    try:
        archive = _download(source.download_url, workdir / "library.zip")
    except SkillLinkNotFoundError as exc:
        # Name the link the user pasted, not the archive URL it resolved to.
        message = f"Nothing found at {source.link}. {_PRIVATE_REPO}"
        slashed_branch = bool(source.repo and re.search(r"/(tree|blob)/", source.link))
        if slashed_branch:
            message += (
                f" If the branch name in {source.link} contains a '/', the "
                "link can't tell it from the folder: paste the repository link "
                "instead, or a link on a branch without a '/'."
            )
        raise SkillLinkNotFoundError(
            message, source.link, hint="slashed_branch" if slashed_branch else None
        ) from exc
    try:
        pin = _archive_pin(archive, source)
    except zipfile.BadZipFile as exc:
        raise SkillLinkError(
            f"{source.link} did not download as a valid zip: {exc}."
        ) from exc
    if expect_pin is not None and pin != expect_pin:
        raise SkillLinkChangedError(
            f"{source.link} changed since you previewed it, so nothing was "
            "added. Read the link again to review the current version."
        )
    unpacked = workdir / _UNPACKED
    try:
        safe_extract(
            _skip_links(archive),
            unpacked,
            kind="zip",
            max_total_bytes=MAX_UNPACKED_BYTES,
        )
    except (ArchiveError, zipfile.BadZipFile) as exc:
        raise SkillLinkError(
            f"{source.link} did not download as a valid zip: {exc}."
        ) from exc

    root = unpacked
    # GitHub archives wrap everything in one <repo>-<ref>/ folder.
    children = [c for c in root.iterdir()]
    if source.repo and len(children) == 1 and children[0].is_dir():
        root = children[0]
    if source.subpath:
        root = (root / source.subpath).resolve()
        if not root.is_dir() or unpacked.resolve() not in root.parents:
            raise SkillLinkError(
                f"{source.subpath!r} is not a folder in {source.repo or source.link}."
            )
    return root, pin


def source_key(source: LinkSource) -> str:
    """The same library, however it was pasted — ``owner/repo`` or its full URL."""
    return f"https://github.com/{source.repo}" if source.repo else source.download_url


def _source_of(origin: str) -> str:
    """*origin* without the path inside the library that GAIA adds after a ``#``.

    A folder given to ``gaia skill import`` is recorded as it is, ``#`` and all.
    """
    if origin.startswith((LOCAL_ORIGIN, "https://")):
        return origin.split("#", 1)[0]
    return origin


def _package_name(origin: str) -> str:
    """A local package's file or folder name, less its version and copy marks."""
    name = _source_of(origin)[len(LOCAL_ORIGIN) :].casefold()
    name = name.removesuffix(".zip").strip()
    while (shorter := _VERSION_OR_COPY.sub("", name)) != name:
        name = shorter
    return name


def same_source(a: str, b: str) -> bool:
    """Whether skills with these origins are versions of one another.

    For a file on this PC that is a matter of its name: ``tracker-1.2.zip`` is a newer
    ``tracker.zip``. A lone ``SKILL.md`` has no name of its own, so it never is.
    """
    if a.startswith(LOCAL_ORIGIN) and b.startswith(LOCAL_ORIGIN):
        name = _package_name(a)
        return name == _package_name(b) and name != SKILL_FILENAME.casefold()
    return bool(a) and _source_of(a) == _source_of(b)


def same_skill(before: "LockEntry", now: "LockEntry") -> bool:
    """Whether *now* is still the skill *before* was: its own record, or an update."""
    if same_source(before.origin, now.origin):
        return True
    return (before.origin, before.installed_at, before.content_digest) == (
        now.origin,
        now.installed_at,
        now.content_digest,
    )


def _is_notice(path: Path) -> bool:
    return path.is_file() and path.name.lower().startswith(_NOTICE_PREFIXES)


def _is_licence(path: Path) -> bool:
    return _is_notice(path) and not path.name.lower().startswith("notice")


def _carry_notices(directory: Path, top: Path) -> None:
    """Copy the nearest licence/notice files from the library into *directory*.

    A skill's own licence wins: the library's is only added when the skill has
    none. Notice files are added unless one of the same name is already there.
    """
    import shutil

    has_licence = any(_is_licence(p) for p in directory.iterdir())
    for ancestor in directory.parents:
        if ancestor == top.parent or top not in (ancestor, *ancestor.parents):
            return
        notices = [p for p in ancestor.iterdir() if _is_notice(p)]
        if notices:
            for notice in notices:
                if (has_licence and _is_licence(notice)) or (
                    directory / notice.name
                ).exists():
                    continue
                shutil.copy2(notice, directory / notice.name)
            return


def _said_origin(entry: Any) -> str:
    """Where an installed skill came from, as a person would name it."""
    if entry is None:
        return "a folder on this PC"
    origin = _source_of(entry.origin)
    if origin.startswith(LOCAL_ORIGIN):
        return origin[len(LOCAL_ORIGIN) :]
    return origin or entry.hub_url or "GAIA's skill library"


def find_skill_dirs(root: Path) -> List[Path]:
    """Every folder under *root* holding a ``SKILL.md``, sorted."""
    found = []
    for path in sorted(root.rglob(SKILL_FILENAME)):
        if not path.is_file() or any(p in _SKIP_DIRS for p in path.parts):
            continue
        found.append(path.parent)
        if len(found) > MAX_SKILLS:
            raise SkillLinkError(
                f"More than {MAX_SKILLS} skills found — that is not a skills "
                "library. Paste a link to the folder that holds the skills you want."
            )
    return found


def _scan(
    root: Path,
    source: LinkSource,
    manager: Optional[SkillManager] = None,
    materials: Optional[Dict[str, "Material"]] = None,
) -> Dict[str, tuple]:
    """``name -> (LinkSkill, directory)`` for every skill under *root*.

    *materials* is filled with what the two-tier safety check reads of each skill.

    Licence files are copied in first, so the audit sees the bundle that lands.
    """
    from gaia.skills.audit.engine import audit_skill_object
    from gaia.skills.capture import _render_findings, _ships_code
    from gaia.skills.install import require_compatible_core
    from gaia.skills.lock import SkillLock
    from gaia.skills.permissions import (
        describe_permissions,
        refuse_unbridged_permissions,
    )
    from gaia.skills.tiers import LOWEST_TIER, enforce_tier_ceiling

    dirs = find_skill_dirs(root)
    if not dirs:
        raise NoSkillFoundError(
            f"No {SKILL_FILENAME} found at {source.link}. A skill is a folder whose "
            f"one required file is {SKILL_FILENAME}."
        )
    resolver = manager or SkillManager()
    installed = set(resolver.discover())
    lock = SkillLock.load(resolver.user_root)
    # Licences sit at the top of the archive, above any folder the link named.
    top = next((p for p in (root, *root.parents) if p.name == _UNPACKED), root)
    scanned: Dict[str, tuple] = {}
    for directory in dirs:
        rel = directory.relative_to(root).as_posix() or "."
        try:
            skill = parse_skill_file(directory, check_directory_name=False)
        except SkillError as exc:
            if source.only_skill and source.only_skill != directory.name:
                continue
            scanned[f"?{rel}"] = (
                LinkSkill(
                    name=directory.name,
                    description="",
                    path=rel,
                    permissions_unreadable=True,
                    error=str(exc),
                ),
                directory,
            )
            continue
        if source.only_skill and source.only_skill not in (skill.name, directory.name):
            continue
        locked = lock.get(skill.name)
        entry = LinkSkill(
            name=skill.name,
            description=skill.description,
            path=rel,
            has_code=_ships_code(skill, directory),
            version=skill.version or "",
            installed=skill.name in installed,
            update=bool(locked and same_source(locked.origin, source_key(source))),
        )
        if entry.installed:
            entry.installed_from = _said_origin(locked)
            entry.installed_version = _installed_version(resolver, skill.name)
        try:
            permissions = skill.parsed_permissions()
        except SkillError as exc:
            permissions, permission_error = None, str(exc)
            entry.permissions_unreadable = True
        else:
            permission_error = None
            entry.permissions = describe_permissions(permissions)
        if skill.name in scanned:
            entry.error = (
                f"Another skill in this library is also named '{skill.name}' "
                f"({scanned[skill.name][0].path}); only the first is added."
            )
            scanned[f"?{rel}"] = (entry, directory)
            continue
        _carry_notices(directory, top)
        report = audit_skill_object(skill, directory=directory, tier=LOWEST_TIER)
        entry.verdict = report.verdict
        entry.findings = _render_findings(report)
        if report.verdict == "BLOCK":
            entry.error = f"Blocked by the security audit: {report.reason}"
        elif permissions is None:
            entry.error = permission_error
        else:
            try:
                require_compatible_core(skill)
                refuse_unbridged_permissions(permissions, skill_name=skill.name)
                enforce_tier_ceiling(
                    permissions, tier=LOWEST_TIER, skill_name=skill.name
                )
            except SkillError as exc:
                entry.error = str(exc)
        if materials is not None:
            from gaia.config import GaiaConfig
            from gaia.skills.safety import read_material
            from gaia.skills.shapes import refuse_untested, untested_shapes

            try:
                materials[skill.name] = read_material(skill, directory, report)
            except SkillError as exc:
                entry.error = entry.error or str(exc)
            else:
                entry.untested = untested_shapes(skill, materials[skill.name])
                if entry.untested and not GaiaConfig.load().experimental_skill_shapes:
                    entry.error = entry.error or refuse_untested(entry.untested)
        scanned[skill.name] = (entry, directory)
    if source.only_skill and not any(not k.startswith("?") for k in scanned):
        raise SkillLinkError(
            f"No skill named '{source.only_skill}' at {source.repo or source.link}."
        )
    return scanned


def _installed_version(resolver: SkillManager, name: str) -> str:
    try:
        return resolver.load(name).version or ""
    except SkillError as exc:
        log.warning("Could not read the installed version of %s: %s", name, exc)
        return ""


def preview_link(link: str, *, manager: Optional[SkillManager] = None) -> LinkPreview:
    """List and audit the skills behind *link* without installing any."""
    source = resolve_link(link)
    with tempfile.TemporaryDirectory(prefix="gaia-skill-link-") as tmp:
        root, pin = fetch_library(source, Path(tmp))
        scanned = _scan(root, source, manager)
    return LinkPreview(
        link=source.link,
        source=source.repo or source.download_url,
        skills=[entry for entry, _ in scanned.values()],
        pin=pin,
    )


def _match(scanned: Dict[str, tuple], wanted: str) -> Optional[str]:
    """The scanned key for *wanted*, by skill name or by folder name."""
    if wanted in scanned:
        return wanted
    for key, (entry, _directory) in scanned.items():
        if Path(entry.path).name == wanted or entry.name == wanted:
            return key
    return None


def add_from_link(
    link: str,
    names: Optional[Iterable[str]] = None,
    *,
    allow_code: bool = False,
    force: bool = False,
    pin: str,
    manager: Optional[SkillManager] = None,
) -> LinkAddResult:
    """Import the skills behind *link* — all of them, or just *names*.

    Each skill is imported independently, so one refusal never stops the rest;
    refusals are returned in ``failed`` with the reason.

    Args:
        names: Skill or folder names to add; ``None`` adds every addable one.
        allow_code: Allow skills that ship ``tools.py`` or ``scripts/``. Off, they
            are refused rather than landing with code the user never agreed to.
        force: Replace a skill of the same name that came from somewhere else.
            One added earlier from this same source is always updated in place,
            which is how a library is brought up to its latest version.
        pin: The preview's ``pin``, required. A ``commit:`` pin on a GitHub
            source downloads that exact commit; every other pin is the sha256 of
            the archive bytes, and a re-download that hashes differently adds
            nothing — so what lands is what the user reviewed.

    Raises:
        SkillLinkError: *pin* is missing or malformed — preview the link first.
        SkillLinkChangedError: the link no longer serves what was previewed.
    """
    if not _PIN.fullmatch(pin or ""):
        raise SkillLinkError(
            f"Refusing to add skills from {link} without a reviewed version. "
            "Preview the link first (gaia skill add <link> --list, /skills add "
            "<link> in the TUI, or Read in the Agent UI), then add what it showed."
        )
    source = resolve_link(link)
    if pin.startswith("commit:") and source.repo:
        owner, repo = source.repo.split("/")
        pinned = _github(source.link, owner, repo, ref=pin[len("commit:") :], rest=[])
        source.download_url = pinned.download_url
    with tempfile.TemporaryDirectory(prefix="gaia-skill-link-") as tmp:
        root, _ = fetch_library(source, Path(tmp), expect_pin=pin)
        return import_scanned(
            _scan(root, source, manager),
            source,
            names,
            allow_code=allow_code,
            replaces=lambda _name: force,
            taken=lambda _entry: (
                "A skill with this name is already installed from somewhere "
                "else. Remove it first, or pass --force to replace it."
            ),
            manager=manager,
        )


def import_scanned(
    scanned: Dict[str, tuple],
    source: LinkSource,
    names: Optional[Iterable[str]],
    *,
    allow_code: bool,
    replaces: Callable[[str], bool],
    taken: Callable[[LinkSkill], str],
    manager: Optional[SkillManager] = None,
    checked: Optional[Dict[str, "Checked"]] = None,
) -> LinkAddResult:
    """Import what :func:`_scan` found, or just *names*, one skill at a time.

    ``replaces(name)`` says whether a skill of that name from another source may
    be replaced; ``taken(entry)`` words the refusal when it may not. ``checked``
    holds each skill's two-tier safety check, when it had one.
    """
    from gaia.skills.capture import import_bundle

    result = LinkAddResult()
    wanted = None
    if names is not None:
        wanted = set()
        for name in names:
            key = _match(scanned, name)
            if key is None:
                result.failed[name] = f"No skill named '{name}' at {source.link}."
            elif key.startswith("?"):
                result.failed[name] = scanned[key][0].error or "Could not be read."
            else:
                wanted.add(key)
    for key, (entry, directory) in scanned.items():
        if key.startswith("?") or (wanted is not None and key not in wanted):
            if key.startswith("?") and wanted is None:
                result.failed[entry.path] = entry.error or "Could not be read."
            continue
        if entry.error:
            result.failed[entry.name] = entry.error
            continue
        replace = entry.update or replaces(entry.name)
        if entry.installed and not replace:
            result.failed[entry.name] = taken(entry)
            continue
        safety = checked.get(entry.name) if checked else None
        try:
            imported = import_bundle(
                directory,
                origin=f"{source_key(source)}#{entry.path}",
                manager=manager,
                force=replace,
                allow_experimental=allow_code,
                checked=safety,
            )
        except SkillError as exc:
            result.failed[entry.name] = str(exc)
            continue
        added = {
            "name": imported.name,
            "updated": entry.installed,
            "path": str(imported.path),
            "verdict": imported.verdict,
            "has_code": imported.has_code,
            "code_trusted": imported.code_trusted,
            "findings": imported.review_findings,
        }
        if safety is not None:
            added["safety"] = safety.to_dict()
        result.added.append(added)
    log.info(
        "Added %d skill(s) from %s; %d refused",
        len(result.added),
        source.link,
        len(result.failed),
    )
    return result


__all__ = [
    "FEATURED_LIBRARIES",
    "LOCAL_ORIGIN",
    "SECURITY_WARNING",
    "LinkAddResult",
    "LinkPreview",
    "LinkSkill",
    "LinkSource",
    "NoSkillFoundError",
    "SkillLinkChangedError",
    "SkillLinkError",
    "SkillLinkNotFoundError",
    "add_from_link",
    "fetch_library",
    "find_skill_dirs",
    "import_scanned",
    "same_skill",
    "same_source",
    "preview_link",
    "resolve_link",
    "source_key",
]
