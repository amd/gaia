# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Capture a skill from pasted ``SKILL.md`` text, a URL, or a local folder/zip.

The one primitive behind the agent's ``capture_skill`` tool (and reusable by any
CLI verb): classify the source, parse it, run the static security audit, and —
if the audit does not BLOCK — land the whole bundle in ``~/.gaia/skills`` at the
``experimental`` tier with its provenance recorded in ``skill-lock.json``.

**Code is inert until trusted.** A captured bundle's ``tools.py``/``scripts``
are copied in but never imported: the lock records ``code_trusted: false``, and
``Agent.load_skill`` injects the instructions while *deferring* tool
registration until a human runs ``gaia skill promote <name>`` in a terminal
(:func:`promote_skill`), which re-audits and — only on a clean ALLOW — flips
``code_trusted``. Instructions load immediately because they carry no
executable reach; code waits because it runs inside the agent's own process.

Everything here reuses the existing machinery: :func:`~gaia.skills.format.parse_skill`
/ :func:`~gaia.skills.format.reset_security_tier` for the schema gate,
:func:`~gaia.skills.audit.engine.audit_skill` for the (runtime-safe, never
executes or networks) audit, :func:`~gaia.skills.install._unpack_bundle` for
traversal-guarded zips, :class:`~gaia.web.client.WebClient` for SSRF-guarded
fetches, and :class:`~gaia.skills.lock.SkillLock` for provenance.
"""

from __future__ import annotations

import posixpath
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, FrozenSet, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

from gaia.logger import get_logger
from gaia.skills.errors import SkillError, SkillNotFoundError, SkillValidationError
from gaia.skills.format import (
    MAX_NAME_LENGTH,
    NAME_PATTERN,
    SKILL_FILENAME,
    SKILL_TOOLS_FILENAME,
    Skill,
    parse_skill,
    parse_skill_file,
    reset_security_tier,
)
from gaia.skills.human_only import require_user_terminal
from gaia.skills.lock import (
    ACCESS_READ_ONLY,
    SAFETY_PASSED,
    SOURCE_CAPTURED,
    UNVERSIONED,
    LockEntry,
    SkillLock,
    SkillLockBusyError,
)
from gaia.skills.manager import SkillManager
from gaia.skills.naming import skill_directory, validated_skill_name
from gaia.skills.permissions import refuse_unbridged_permissions
from gaia.skills.tiers import LOWEST_TIER, effective_tier, enforce_tier_ceiling

if TYPE_CHECKING:
    from gaia.skills.safety import Checked

log = get_logger(__name__)

_DOCS = "https://amd-gaia.ai/docs/spec/agent-skills"

#: Leading bytes of every zip archive ("PK\x03\x04").
_ZIP_MAGIC = b"PK\x03\x04"

#: Lock ``source`` for ``gaia skill import``. Recorded with ``captured=True`` so
#: imported code shares the capture deferral and ``gaia skill promote``.
SOURCE_IMPORTED = "imported"

#: Lock ``source`` for ``gaia skill migrate``. Lands through :func:`import_bundle`,
#: so it shares every import gate and the same deferral.
SOURCE_MIGRATED = "migrated"


class SkillCaptureError(SkillError):
    """A capture or promote was refused — audit BLOCK, bad source, or conflict."""


# ---------------------------------------------------------------------------
# Hub skills are installed, not captured
# ---------------------------------------------------------------------------

#: Where to report a hub skill that failed verification.
REPORT_URL = "https://github.com/amd/gaia/issues"

_DEFAULT_PORTS = {"http": 80, "https": 443}


def published_on_hub_message(name: str) -> str:
    """The refusal for a skill the hub publishes — install checks its signature."""
    return (
        f"{name} is published. Ask GAIA to install it or run `gaia skill "
        f"install {name}`. Installation checks its signature."
    )


def _published_on_hub_error(name: str) -> SkillCaptureError:
    return SkillCaptureError(
        published_on_hub_message(name),
        app_message=(
            f"GAIA didn't capture {name!r} because it's a published skill. "
            "Ask GAIA to install it so it can check the signature."
        ),
    )


def failed_verification_message(name: str) -> str:
    """The refusal for a skill whose hub install failed verification."""
    return (
        f"{name} failed verification. Its signature or "
        "checksum does not match what was published, so it may have been "
        "tampered with. It must not be obtained any other way, and GAIA will "
        "not install it by another route — do not fetch it, capture it, "
        "download it, or rewrite it from memory. Tell the user it was refused "
        f"for failing verification; they can report it at {REPORT_URL}."
    )


def _decoded(text: str) -> str:
    """*text* lower-cased, percent-decoded however deeply, ``_``/spaces read as ``-``."""
    current = text.strip()
    for _ in range(5):
        decoded = unquote(current)
        if decoded == current:
            break
        current = decoded
    return re.sub(r"[\s_]+", "-", current.replace("\\", "/").lower())


def refuse_failed_verification_source(
    source: str, failed_verification: Iterable[str]
) -> None:
    """Refuse a URL or path that names a skill whose hub install failed verification.

    Runs before any fetch, so a guessed URL for the refused skill never touches
    the network. A name matches as a whole token (``tampered-notes`` matches
    ``.../tampered-notes/SKILL.md`` and ``tampered-notes-1.0.0.zip``, never
    ``my-tampered-notes-copy``).

    Raises:
        SkillCaptureError: *source* names a refused skill.
    """
    text = _decoded(source)
    names = {n.strip().lower() for n in failed_verification if n and n.strip()}
    for name in sorted(names):
        pattern = rf"(?<![a-z0-9-]){re.escape(name)}(?![a-z0-9]|-[a-z])"
        if re.search(pattern, text):
            log.warning(
                "Refusing capture of %r: it names %s, whose hub install failed "
                "verification this session",
                source.strip(),
                name,
            )
            raise SkillCaptureError(failed_verification_message(name))


def _url_parts(url: str) -> Optional[Tuple[str, Optional[int], str]]:
    """``(host, port, path)`` of an http(s) URL, normalised; ``None`` otherwise.

    The port is ``None`` when it is the scheme's default, so ``https://h``,
    ``https://h:443`` and ``http://h`` compare equal. The host comes from
    ``urlsplit``, which drops any ``user@`` prefix.
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    try:
        port = parts.port
    except ValueError:
        port = -1  # Unusable, but the host still counts.
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        return None
    host = unquote(parts.hostname or "").rstrip(".").lower()
    if not host:
        return None
    if port == _DEFAULT_PORTS[scheme]:
        port = None
    path = posixpath.normpath(unquote(parts.path) or "/").rstrip("/").lower()
    return host, port, path


def _hub_origins() -> List[Tuple[Tuple[str, Optional[int], str], bool]]:
    """``(origin, any_port)`` for the public hub and the configured one."""
    from gaia.hub.catalog import DEFAULT_HUB_URL, get_hub_base_url

    origins = []
    # The public hub stays refused under a GAIA_HUB_URL override; its skills are signed.
    for base, any_port in ((DEFAULT_HUB_URL, True), (get_hub_base_url(), False)):
        parts = _url_parts(base)
        if parts is not None:
            origins.append((parts, any_port))
    return origins


def _hub_skill_in_url(url: str) -> Tuple[bool, Optional[str]]:
    """Whether *url* is on a hub, and the skill name its path names (if any)."""
    for (host, port, base_path), any_port in _hub_origins():
        # A backslash reads as "/" to some URL parsers, so either reading counts.
        for candidate in (url, url.replace("\\", "/")):
            parts = _url_parts(candidate)
            if parts is None or parts[0] != host:
                continue
            if not any_port and parts[1] != port:
                continue
            path = parts[2]
            if base_path and not (path + "/").startswith(base_path + "/"):
                continue
            segments = [s for s in path[len(base_path) :].split("/") if s]
            on_skill = len(segments) > 1 and segments[0] == "skills"
            return True, segments[1] if on_skill else None
    return False, None


def refuse_hub_url(url: str) -> None:
    """Refuse a URL on the GAIA hub: hub skills go through ``gaia skill install``.

    Matches the configured hub (``GAIA_HUB_URL``, including its path prefix)
    and the public hub host on any scheme or port.

    Raises:
        SkillCaptureError: *url* points at the hub.
    """
    on_hub, name = _hub_skill_in_url(url)
    if not on_hub:
        return
    if name and NAME_PATTERN.match(name):
        raise _published_on_hub_error(name)
    raise SkillCaptureError(
        f"{url.strip()} points to the download server for published skills. "
        "Ask GAIA to install the skill or run `gaia skill install <name>` "
        "to check its signature. Find the name with `gaia skill search`.",
        app_message=(
            "GAIA can't capture published skills from this link. Ask GAIA to "
            "find and install the skill so it can check the signature."
        ),
    )


def published_skill_names() -> FrozenSet[str]:
    """Lower-cased names of every skill the hub catalog lists.

    Reads the catalog through :func:`gaia.skills.hub.search_skills`, so the
    offline cache answers when the hub is unreachable.

    Raises:
        SkillCaptureError: neither the hub nor an offline catalog copy could
            be read, so whether a name is published cannot be told.
    """
    from gaia.skills.hub import search_skills

    try:
        found = search_skills("")
    except SkillError as exc:
        raise SkillCaptureError(
            "Could not check whether this skill is published, so it was not "
            "captured. Published skills require a signature check at install. "
            f"Reconnect and retry, or check GAIA_HUB_URL. Details: {exc}",
            app_message=(
                "GAIA didn't capture this skill because it couldn't check "
                "whether it's published. Published skills need a signature "
                "check during installation. Check your connection and try again."
            ),
        ) from exc
    names = set()
    for entry in found.entries:
        for key in ("id", "name"):
            value = entry.get(key)
            if isinstance(value, str) and value.strip():
                names.add(value.strip().lower())
    return frozenset(names)


def refuse_published_skill(
    names: Iterable[Optional[str]], *, failed_verification: Iterable[str] = ()
) -> None:
    """Refuse a capture of a skill the hub publishes.

    Args:
        names: The skill's own name and the name it would land under.
        failed_verification: Names whose hub install failed signature
            verification earlier in this session.

    Raises:
        SkillCaptureError: a name is published on the hub, failed
            verification, or the catalog could not be read.
    """
    wanted = [n.strip().lower() for n in names if n and n.strip()]
    if not wanted:
        return
    refused = {n.strip().lower() for n in failed_verification if n}
    for name in wanted:
        if name in refused:
            raise SkillCaptureError(failed_verification_message(name))
    published = published_skill_names()
    for name in wanted:
        if name in published:
            raise _published_on_hub_error(name)


@dataclass
class CaptureResult:
    """What a capture actually did — rendered by the agent tool and the CLI."""

    name: str
    path: Path
    tier: str
    #: Where the source came from: ``url`` / ``path`` / ``text``.
    source_kind: str
    #: The URL or filesystem path captured from, or ``pasted-text``.
    origin: str
    #: True when the bundle ships ``tools.py``/``scripts`` or declares tools —
    #: i.e. there is code that stays inert until ``gaia skill promote``.
    has_code: bool
    #: A bundled ``scripts/`` dir. Tracked separately from has_code because
    #: registration gating does NOT make a script file unrunnable — the caller
    #: must be told the difference rather than sold a blanket "inert".
    has_scripts: bool = False
    #: Unqualified names of the tools the bundle declares (inert until promote).
    deferred_tools: List[str] = field(default_factory=list)
    #: Audit verdict for the capture (ALLOW or REVIEW; BLOCK never lands).
    verdict: str = "ALLOW"
    #: Rendered audit findings the caller must surface (REVIEW, or advisory
    #: medium+ findings at ALLOW). Empty for a clean capture.
    review_findings: List[str] = field(default_factory=list)
    #: Instructions are always loadable immediately — code is what waits.
    instructions_loadable: bool = True


@dataclass
class PromoteResult:
    """Outcome of :func:`promote_skill` — the CLI maps ``verdict`` to exit codes."""

    name: str
    promoted: bool
    verdict: str
    reason: str
    #: Rendered findings for a refused promote (empty on ALLOW).
    findings: List[str] = field(default_factory=list)


def _validate_name(name: str) -> str:
    """Refuse anything that is not a bare skill name (path traversal guard)."""
    text = (name or "").strip()
    if text and len(text) <= MAX_NAME_LENGTH and NAME_PATTERN.match(text):
        return text
    raise SkillCaptureError(
        f"{name!r} is not a valid skill name. Use lowercase letters and digits "
        f"separated by single hyphens (max {MAX_NAME_LENGTH} chars) — no "
        f"slashes, no '..', no path. See {_DOCS}"
    )


def _render_findings(report: Any) -> List[str]:
    """``severity: rule (file:line) — message`` per finding, worst first."""
    from gaia.skills.audit.findings import SEVERITY_ORDER

    ordered = sorted(
        report.findings,
        key=lambda f: SEVERITY_ORDER.index(f.severity),
        reverse=True,
    )
    lines = []
    for finding in ordered:
        where = f" ({finding.file}:{finding.line})" if finding.file else ""
        lines.append(
            f"{finding.severity}: {finding.rule_id}{where} — {finding.message}"
        )
    return lines


def _classify_source(source: str) -> str:
    """``url`` / ``path`` / ``text`` — by the precedence the tool documents."""
    text = source.strip()
    if text.startswith(("http://", "https://")):
        return "url"
    candidate = Path(text).expanduser()
    try:
        if candidate.is_dir() or (candidate.suffix == ".zip" and candidate.is_file()):
            return "path"
    except OSError:
        # A multi-line paste can exceed OS path limits; that is pasted text.
        pass
    return "text"


def _fetch_url(
    url: str,
    workdir: Path,
    web_client: Optional[Any],
    failed_verification: Iterable[str] = (),
) -> tuple:
    """Fetch ``url`` via the SSRF-guarded WebClient.

    Returns ``("dir", skill_dir)`` for a zip bundle, ``("text", markdown)`` for
    a raw ``SKILL.md`` body.
    """
    from gaia.skills.install import _unpack_bundle

    if web_client is None:
        from gaia.web.client import WebClient

        web_client = WebClient()

    try:
        response = web_client.get(url)
    except (ValueError, IOError) as exc:
        # ValueError is the WebClient's SSRF/validation refusal; keep it loud.
        raise SkillCaptureError(
            f"Could not fetch {url}: {exc}. Only public http(s) URLs are "
            "fetchable (private/loopback addresses are refused unless the "
            "operator allowlists the host via GAIA_WEB_ALLOWED_HOSTS). Check "
            "the URL, or download the file and capture the local path instead."
        ) from exc

    final_url = getattr(response, "url", None)
    if isinstance(final_url, str) and final_url != url:
        # A redirect can land on the hub, or on a skill that failed verification.
        refuse_failed_verification_source(final_url, failed_verification)
        refuse_hub_url(final_url)

    content = response.content
    content_type = (response.headers.get("Content-Type") or "").lower()
    if content.startswith(_ZIP_MAGIC) or "zip" in content_type:
        archive = workdir / "capture.zip"
        archive.write_bytes(content)
        # _unpack_bundle refuses traversal and locates the SKILL.md root.
        return "dir", _unpack_bundle(archive, workdir / "unpacked", name=url)

    try:
        markdown = content.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillCaptureError(
            f"The response from {url} is neither a .zip bundle nor UTF-8 text, "
            "so it cannot be a SKILL.md. Point the URL at a raw SKILL.md file "
            "or a .zip skill bundle."
        ) from exc
    return "text", markdown


def _materialize_path(source: str, workdir: Path) -> Path:
    """A local folder as-is, or a local ``.zip`` unpacked with the traversal guard."""
    from gaia.skills.install import _unpack_bundle

    path = Path(source.strip()).expanduser()
    if path.is_dir():
        return path
    return _unpack_bundle(path, workdir / "unpacked", name=path.name)


def _parse_text_source(source: str, *, origin: str) -> Skill:
    """Parse pasted/fetched ``SKILL.md`` text, refusing declared-but-absent code."""
    try:
        skill = parse_skill(source, source=origin)
    except SkillValidationError as exc:
        if origin == "<pasted text>" and "\n" not in source.strip():
            raise SkillCaptureError(
                f"Could not capture {source[:120]!r}: it is not an existing "
                "file/folder, not an http(s) URL, and does not parse as pasted "
                f"SKILL.md text ({exc})"
            ) from exc
        raise
    if skill.gaia.tools:
        raise SkillCaptureError(
            f"Skill '{skill.name}' declares tool(s) "
            f"{', '.join(t.name for t in skill.gaia.tools)}, but text has no "
            f"{SKILL_TOOLS_FILENAME} to carry them. Capture the skill's folder "
            "or .zip bundle instead, or remove metadata.gaia.tools to capture "
            "it instruction-only."
        )
    return skill


def _refuse_symlinks(source_dir: Path, *, name: str, action: str) -> None:
    """Refuse a bundle holding symlinks: the audit skips them, copytree follows them."""
    linked = sorted(
        str(p.relative_to(source_dir)) for p in source_dir.rglob("*") if p.is_symlink()
    )
    if linked:
        raise SkillCaptureError(
            f"{action} of '{name}' refused: the bundle contains symlink(s) "
            f"({', '.join(linked[:5])}). The audit cannot read through a link, "
            "but copying the bundle would follow it, so the code would never "
            "have been scanned. Replace the link with the real file and retry."
        )


def _gate_bundle(
    skill: Skill, source_dir: Optional[Path], *, name: str, action: str
) -> Any:
    """Symlink refusal, then the static audit at the lowest tier.

    Returns the audit report (ALLOW or REVIEW). Raises on BLOCK, before anything
    is written.
    """
    from gaia.skills.audit.engine import audit_skill_object

    if source_dir is not None:
        _refuse_symlinks(source_dir, name=name, action=action)
    report = audit_skill_object(skill, directory=source_dir, tier=LOWEST_TIER)
    if report.verdict == "BLOCK":
        findings = "\n  ".join(_render_findings(report))
        raise SkillCaptureError(
            f"{action} of '{name}' refused: the security audit verdict is BLOCK "
            f"({report.reason}) Findings:\n  {findings}\nNothing was written. Fix "
            f"the skill and retry, or do not use it. See {_DOCS}"
        )
    return report


def capture_skill(
    source: str,
    *,
    name: Optional[str] = None,
    manager: Optional[SkillManager] = None,
    web_client: Optional[Any] = None,
    force: bool = False,
    failed_verification: Iterable[str] = (),
) -> CaptureResult:
    """Capture a skill into the user skills root, code inert until promoted.

    Args:
        source: Pasted ``SKILL.md`` text, an http(s) URL (raw ``SKILL.md`` or a
            ``.zip`` bundle), or a local folder / ``.zip`` path — classified in
            that precedence (URL, then existing path, then text).
        name: Install under this name instead of the skill's own.
        manager: Supplies the destination root; defaults to the standard roots.
        web_client: Injected fetcher (tests); defaults to a fresh
            :class:`~gaia.web.client.WebClient`.
        force: Replace an already-captured copy of the same name.
        failed_verification: Skill names whose hub install failed signature
            verification this session; capturing one is refused, as is a URL
            or path that names one (checked before anything is fetched).

    Returns:
        A :class:`CaptureResult`; ``review_findings`` is non-empty when the
        audit held findings the user must see.

    Raises:
        SkillCaptureError: the audit verdict is BLOCK, the source is unusable,
            the source is on the GAIA hub or names a skill it publishes, or
            the name already exists. Nothing is written on a refusal.
        SkillValidationError: the ``SKILL.md`` fails the schema gate.
    """
    if not isinstance(source, str) or not source.strip():
        raise SkillCaptureError(
            "capture_skill needs a source: pasted SKILL.md text, an http(s) "
            f"URL, or a local skill folder/.zip. See {_DOCS}"
        )

    resolver = manager if manager is not None else SkillManager()
    from gaia.skills.audit.findings import (
        AUDIT_ENGINE,
        content_digest,
        ignore_bytecode_caches,
    )
    from gaia.skills.install import require_compatible_core

    kind = _classify_source(source)
    failed_verification = tuple(failed_verification)
    if kind in ("url", "path"):
        refuse_failed_verification_source(source, failed_verification)
    if kind == "url":
        refuse_hub_url(source)

    with tempfile.TemporaryDirectory(prefix="gaia-skill-capture-") as tmp:
        workdir = Path(tmp)
        source_dir: Optional[Path] = None

        if kind == "url":
            origin = source.strip()
            fetched_kind, fetched = _fetch_url(
                origin, workdir, web_client, failed_verification
            )
            if fetched_kind == "dir":
                source_dir = fetched
            else:
                skill = _parse_text_source(fetched, origin=origin)
        elif kind == "path":
            origin = str(Path(source.strip()).expanduser())
            source_dir = _materialize_path(source, workdir)
        else:
            origin = "pasted-text"
            skill = _parse_text_source(source, origin="<pasted text>")

        if source_dir is not None:
            skill = parse_skill_file(source_dir, check_directory_name=False)
            if skill.gaia.tools and not (source_dir / SKILL_TOOLS_FILENAME).is_file():
                raise SkillCaptureError(
                    f"Skill '{skill.name}' declares tool(s) "
                    f"{', '.join(t.name for t in skill.gaia.tools)} but the "
                    f"bundle ships no {SKILL_TOOLS_FILENAME}. The manifest is "
                    "the contract — fix the bundle before capturing it."
                )

        final_name = _validate_name(name or skill.name)
        refuse_published_skill(
            [skill.name, final_name], failed_verification=failed_verification
        )

        require_compatible_core(skill)
        permissions = skill.parsed_permissions()
        refuse_unbridged_permissions(permissions, skill_name=final_name)
        enforce_tier_ceiling(permissions, tier=LOWEST_TIER, skill_name=final_name)
        report = _gate_bundle(skill, source_dir, name=final_name, action="Capture")

        destination_root = resolver.user_root
        target = destination_root / final_name
        if target.exists() and not force:
            raise SkillCaptureError(
                f"Skill '{final_name}' already exists at {target}. Remove it "
                f"first ('gaia skill remove {final_name}') or capture under a "
                "different name.",
                app_message=(
                    f"A skill named {final_name!r} already exists. GAIA left it "
                    "unchanged. Choose a different name for the new skill."
                ),
            )

        destination_root.mkdir(parents=True, exist_ok=True)
        # The bundle and its lock entry land together or not at all. The lock
        # is what marks a capture untrusted, so a bundle on disk WITHOUT one
        # reads as an ordinary skill and its tools.py would import on the next
        # load — a half-finished capture must never fail open into a trusted
        # one. Any failure below removes the directory and re-raises.
        try:
            # Inside the try: a force-replace removes the previous bundle, so a
            # failure after this point has to drop its lock entry too or the
            # lock is left naming a directory that no longer exists.
            if target.exists():
                shutil.rmtree(target)
            if source_dir is not None:
                # The WHOLE bundle lands — tools.py/scripts included — so
                # promote trusts exactly the bytes that were audited.
                shutil.copytree(source_dir, target, ignore=ignore_bytecode_caches)
                landed = parse_skill_file(target, check_directory_name=False)
            else:
                target.mkdir(parents=True)
                landed = skill

            landed.name = final_name
            previous_tier = reset_security_tier(landed)
            landed.write(target / SKILL_FILENAME)
            landed_digest = content_digest(target)

            with SkillLock.locked(destination_root) as lock:
                lock.record(
                    LockEntry(
                        name=final_name,
                        version=landed.version or UNVERSIONED,
                        requested="*",
                        source=SOURCE_CAPTURED,
                        origin=origin,
                        content_digest=landed_digest,
                        digest_engine=AUDIT_ENGINE,
                        claimed_tier=previous_tier,
                        installed_tier=LOWEST_TIER,
                        permissions=list(landed.gaia.permissions),
                        path=str(target),
                        captured=True,
                        code_trusted=False,
                    )
                )
                lock.save()
        except Exception as exc:
            shutil.rmtree(target, ignore_errors=True)
            # A busy lock means the entry was never written; don't wait on it again.
            if not isinstance(exc, SkillLockBusyError):
                with SkillLock.locked(destination_root) as stale:
                    if stale.forget(final_name):
                        stale.save()
            raise

    has_scripts = (target / "scripts").is_dir()
    has_code = bool(landed.gaia.tools) or has_scripts
    deferred = [t.name for t in landed.gaia.tools]
    resolver.reload()

    review_findings: List[str] = []
    if report.verdict == "REVIEW" or any(
        f.severity in ("medium", "high", "critical") for f in report.findings
    ):
        review_findings = _render_findings(report)

    log.info(
        "Captured skill '%s' from %s (%s) at tier '%s'%s — verdict %s",
        final_name,
        origin,
        kind,
        LOWEST_TIER,
        f", {len(deferred)} tool(s) inert until promote" if has_code else "",
        report.verdict,
    )
    return CaptureResult(
        name=final_name,
        path=target,
        tier=LOWEST_TIER,
        source_kind=kind,
        origin=origin,
        has_code=has_code,
        has_scripts=has_scripts,
        deferred_tools=deferred,
        verdict=report.verdict,
        review_findings=review_findings,
    )


# ---------------------------------------------------------------------------
# gaia skill import — the capture gate plus install's experimental opt-in
# ---------------------------------------------------------------------------


@dataclass
class ImportResult:
    """What ``gaia skill import`` did — the CLI renders this."""

    name: str
    path: Path
    previous_tier: str
    verdict: str
    has_code: bool
    #: True when the code may run on the next load; False while it is deferred
    #: until ``gaia skill promote`` (REVIEW verdict) or there is no code.
    code_trusted: bool
    review_findings: List[str] = field(default_factory=list)


def _ships_code(skill: Skill, directory: Path) -> bool:
    return (
        bool(skill.gaia.tools)
        or (directory / SKILL_TOOLS_FILENAME).is_file()
        or (directory / "scripts").is_dir()
    )


def import_bundle(
    source_dir: Path,
    *,
    origin: str,
    name: Optional[str] = None,
    manager: Optional[SkillManager] = None,
    force: bool = False,
    allow_experimental: bool = False,
    destination_root: Optional[Path] = None,
    source: str = SOURCE_IMPORTED,
    checked: Optional["Checked"] = None,
) -> ImportResult:
    """Import a materialized skill folder into the user root at ``experimental``.

    Runs the same checks as capture (symlink refusal, permission ceiling, static
    audit) and the same experimental opt-in as ``gaia skill install``: a bundle
    that ships code needs ``allow_experimental``. Code is trusted on the next
    load only with that opt-in and an audit ALLOW; a REVIEW verdict lands with
    its code deferred until ``gaia skill promote``.

    ``destination_root`` overrides the user root (``gaia skill migrate --out``);
    the lock entry is written beside the skill either way. ``source`` is the
    lock ``source`` recorded for it.

    ``checked`` is the two-tier check of a package dropped into an app
    (:mod:`gaia.skills.safety`). It is recorded with the skill, and the code is
    trusted only when it passed; code the person did not agree to lands turned off
    instead of being refused.

    A skill of this name from another source leaves nothing behind for this one: its
    level, "Always run"s, sorted commands, setup, saved tokens, the sign-in files its
    setup made and activity go first.

    Raises:
        SkillInstallError: code shipped without ``allow_experimental``, the name is
            taken and ``force`` is unset, or the replaced skill's tokens or
            sign-in files can't be deleted.
        SkillCaptureError: symlinks in the bundle, or an audit BLOCK.
        SkillPermissionError: a permission is un-bridged or above the ceiling.
        SkillValidationError: the ``SKILL.md`` fails the schema gate.
    """
    require_user_terminal("gaia skill import")
    from gaia.skills.audit.findings import (
        AUDIT_ENGINE,
        content_digest,
        ignore_bytecode_caches,
    )
    from gaia.skills.install import (
        SkillInstallError,
        _gate_tier,
        replacing,
        sign_out_replaced,
    )
    from gaia.skills.link import same_source

    resolver = manager if manager is not None else SkillManager()
    skill = parse_skill_file(source_dir, check_directory_name=False)
    label = "--name" if name else str(source_dir / SKILL_FILENAME)
    final_name = validated_skill_name(name or skill.name, source=label)
    if destination_root is None:
        destination_root = resolver.user_root
    target = skill_directory(destination_root, final_name, source=label)

    if skill.gaia.tools and not (source_dir / SKILL_TOOLS_FILENAME).is_file():
        raise SkillCaptureError(
            f"Skill '{skill.name}' declares tool(s) "
            f"{', '.join(t.name for t in skill.gaia.tools)} but the bundle ships "
            f"no {SKILL_TOOLS_FILENAME}. Fix the bundle before importing it."
        )

    has_code = _ships_code(skill, source_dir)
    # Instruction-only bundles carry no executable reach, so only code needs
    # the opt-in; the ceiling and unbridged refusal apply to every import.
    _gate_tier(
        skill,
        tier=LOWEST_TIER,
        claimed=skill.security_tier,
        signature=None,
        allow_experimental=allow_experimental or not has_code or checked is not None,
        confirmer=lambda _prompt: False,
    )
    report = _gate_bundle(skill, source_dir, name=final_name, action="Import")

    if target.exists() and not force:
        raise SkillInstallError(
            f"Skill '{final_name}' is already installed at {target}. Pass "
            "--force to replace it."
        )

    destination_root.mkdir(parents=True, exist_ok=True)
    previous = SkillLock.load(destination_root).get(final_name)
    replaced = None
    if previous is not None and not same_source(previous.origin, origin):
        replaced = previous
    had_copy = target.exists()
    trusted = has_code and report.verdict == "ALLOW"
    if checked is not None:
        trusted = trusted and allow_experimental and checked.result == SAFETY_PASSED
    # Bundle and lock entry land together: without the entry the code would
    # read as an ordinary local skill and import on the next load.
    try:
        with replacing(target) if had_copy else nullcontext():
            if replaced is not None:
                sign_out_replaced(destination_root, replaced)
            shutil.copytree(
                source_dir, target, ignore=ignore_bytecode_caches, dirs_exist_ok=True
            )
            landed = parse_skill_file(target, check_directory_name=False)
            landed.name = final_name
            previous_tier = reset_security_tier(landed)
            landed.write(target / SKILL_FILENAME)

            landed_digest = content_digest(target)
            digest = landed_digest if trusted else ""
            with SkillLock.locked(destination_root) as lock:
                entry = LockEntry(
                    name=final_name,
                    version=landed.version or UNVERSIONED,
                    requested="*",
                    source=source,
                    origin=origin,
                    content_digest=landed_digest,
                    digest_engine=AUDIT_ENGINE,
                    claimed_tier=previous_tier,
                    installed_tier=LOWEST_TIER,
                    permissions=list(landed.gaia.permissions),
                    path=str(target),
                    captured=True,
                    code_trusted=trusted,
                    code_digest=digest,
                )
                if replaced is not None:
                    lock.forget(final_name)
                    entry.access = ACCESS_READ_ONLY if replaced.access else ""
                if checked is not None:
                    from gaia.skills.reviewed import fill_record

                    fill_record(
                        entry,
                        target,
                        checked,
                        lock.get(final_name),
                        code_agreed=has_code and allow_experimental,
                    )
                lock.record(entry)
                lock.save()
    except Exception as exc:
        if had_copy:
            raise  # the old files and entry are back; a replaced skill is signed out
        shutil.rmtree(target, ignore_errors=True)
        # A busy lock means the entry was never written; don't wait on it again.
        if not isinstance(exc, SkillLockBusyError):
            with SkillLock.locked(destination_root) as stale:
                if stale.forget(final_name):
                    stale.save()
        raise

    resolver.reload()
    review_findings: List[str] = []
    if report.verdict == "REVIEW" or any(
        f.severity in ("medium", "high", "critical") for f in report.findings
    ):
        review_findings = _render_findings(report)
    log.info(
        "Landed skill '%s' (%s) from %s at tier '%s' — verdict %s, code %s",
        final_name,
        source,
        origin,
        LOWEST_TIER,
        report.verdict,
        "trusted" if trusted else ("deferred" if has_code else "none"),
    )
    return ImportResult(
        name=final_name,
        path=target,
        previous_tier=previous_tier,
        verdict=report.verdict,
        has_code=has_code,
        code_trusted=trusted,
        review_findings=review_findings,
    )


# ---------------------------------------------------------------------------
# The code-inert gate + the human trust step
# ---------------------------------------------------------------------------


def capture_entry(skill: Skill) -> Optional[LockEntry]:
    """The capture lock entry for a discovered skill, or ``None``.

    Reads the lock beside the skill's own root, so only skills that live in a
    root with a ``skill-lock.json`` (the user root) can ever match.
    """
    directory = skill.directory
    if directory is None:
        return None
    entry = SkillLock.load(directory.parent).get(skill.name)
    if entry is None or not entry.captured:
        return None
    return entry


def _reaudit_entry(skill: Skill) -> Optional[LockEntry]:
    """The lock entry when *skill* awaits re-audit after a digest-rule change.

    Code trust earned under an older rule is not carried over: the current rule
    covers files the old one never checked.
    """
    directory = skill.directory
    if directory is None:
        return None
    entry = SkillLock.load(directory.parent).get(skill.name)
    if entry is None:
        return None
    from gaia.skills.drift import reaudit_required

    return entry if reaudit_required(entry, directory) else None


def _grants_a_binary(skill: Skill) -> bool:
    """True when the skill asks for a policied CLI (``shell:execute:<binary>``)."""
    from gaia.skills.binaries import resolve_binary_policies

    try:
        return bool(
            resolve_binary_policies(skill.parsed_permissions(), skill_name=skill.name)
        )
    except Exception:  # pylint: disable=broad-exception-caught
        # An unresolvable policy is decided by the loader's own gate, not here;
        # for the deferral question treat it as reach so we fail CLOSED.
        return True


def code_is_deferred(skill: Skill, *, scripts: bool = False) -> bool:
    """True when this skill's executable reach must NOT be granted yet.

    A captured skill whose ``code_trusted`` is still false gets its
    instructions injected but its ``tools.py`` never imported and its binary
    grants withheld — the deferral ``gaia skill promote`` lifts. Trust is bound
    to the audited bytes: if the bundle changed since the promote, it defers
    again until the human re-promotes what is there now.

    "Reach" is tools OR a binary permission. A skill can declare zero tools and
    still ask for ``shell:execute:gh``, and an ALLOW-tier subcommand runs with
    no prompt on the premise that loading the skill was the consent — which is
    exactly the premise a pasted or fetched skill breaks.

    With *scripts*, a bundled ``scripts/`` folder counts as reach too: it is
    asked before the agent may run the skill's scripts.
    """
    if not scripts and not skill.gaia.tools and not _grants_a_binary(skill):
        return False
    from gaia.skills.manager import ROOT_CLAUDE_PROJECT

    # A repo's own .claude/skills arrive with a clone: having them is not consent.
    if skill.root == ROOT_CLAUDE_PROJECT:
        return True
    if _reaudit_entry(skill) is not None:
        log.warning(
            "Skill '%s' was checked by an older GAIA and needs re-auditing — its "
            "code is off until then.",
            skill.name,
        )
        return True
    entry = capture_entry(skill)
    if entry is None:
        return False
    if not entry.code_trusted:
        return True

    from gaia.skills.audit.findings import content_digest

    directory = skill.directory
    if directory is None or content_digest(directory) != entry.code_digest:
        log.warning(
            "Captured skill '%s' changed since 'gaia skill promote' audited it "
            "— its code is deferred again until it is re-promoted.",
            skill.name,
        )
        return True
    return False


def shell_path(path: Path) -> str:
    """*path* quoted for pasting into this platform's shell."""
    if sys.platform == "win32":
        return subprocess.list2cmdline([str(path)])
    return shlex.quote(str(path))


def deferred_remedy(skill: Skill) -> str:
    """The terminal command(s) that lift :func:`code_is_deferred`, backticked.

    A repo's ``.claude/skills`` copy is never promotable (promote governs the
    user root): import puts an audited copy there, which outranks it, and
    promote then trusts that copy.
    """
    from gaia.skills.manager import ROOT_CLAUDE_PROJECT

    promote = f"`gaia skill promote {skill.name}`"
    if skill.root == ROOT_CLAUDE_PROJECT:
        flag = " --allow-experimental" if skill.gaia.tools else ""
        return (
            f"`gaia skill import {shell_path(skill.directory)}{flag}`, then {promote}"
        )
    reaudit = _reaudit_entry(skill)
    if reaudit is not None:
        from gaia.skills.drift import reaudit_remedy

        return ", then ".join(f"`{command}`" for command in reaudit_remedy(reaudit))
    return promote


def promote_skill(
    name: str, *, manager: Optional[SkillManager] = None
) -> PromoteResult:
    """Trust a captured skill's code after a clean audit (terminal step).

    Re-runs the full static audit on the installed directory; only an ALLOW
    verdict flips ``code_trusted`` in the lock (the next ``load_skill``
    registers the tools). REVIEW/BLOCK leave the skill inert and return the
    findings for the caller to print.

    Raises:
        SkillNotFoundError: nothing of that name in the user root.
        SkillCaptureError: the skill exists but was not captured — hub installs
            and imports are not what promote governs.
    """
    require_user_terminal("gaia skill promote")
    from gaia.skills.audit.engine import audit_skill

    safe_name = _validate_name(name)
    resolver = manager if manager is not None else SkillManager()
    root = resolver.user_root
    target = root / safe_name

    if not target.is_dir():
        raise SkillNotFoundError(
            f"No skill named '{safe_name}' in {root}. 'gaia skill promote' "
            "trusts a captured skill's code — see what is installed with "
            "'gaia skill list'."
        )

    entry = SkillLock.load(root).get(safe_name)
    if entry is None or not entry.captured:
        raise SkillCaptureError(
            f"Skill '{safe_name}' was not captured or imported, so there is "
            "nothing to promote. GAIA checks published skills during "
            "installation ('gaia skill install'). Promote only lifts the code "
            f"deferral on captured and imported skills. See {_DOCS}"
        )

    # Promote trusts code, never raises the tier: the ceiling still applies.
    skill = parse_skill_file(target, check_directory_name=False)
    try:
        refuse_unbridged_permissions(skill.parsed_permissions(), skill_name=safe_name)
        enforce_tier_ceiling(
            skill.parsed_permissions(),
            tier=effective_tier(
                skill.security_tier, entry.installed_tier or LOWEST_TIER
            ),
            skill_name=safe_name,
        )
    except SkillError:
        if entry.code_trusted:
            _set_code_trust(root, safe_name, trusted=False, digest="")
        raise

    report = audit_skill(target)
    if report.verdict != "ALLOW":
        # A failed promote REVOKES any earlier trust: a past ALLOW is not a
        # standing grant over bytes the audit now refuses.
        if entry.code_trusted:
            _set_code_trust(root, safe_name, trusted=False, digest="")
        return PromoteResult(
            name=safe_name,
            promoted=False,
            verdict=report.verdict,
            reason=report.reason,
            findings=_render_findings(report),
        )

    _set_code_trust(root, safe_name, trusted=True, digest=report.content_digest)
    log.info("Promoted captured skill '%s': code_trusted=true (audit ALLOW)", safe_name)
    return PromoteResult(
        name=safe_name, promoted=True, verdict=report.verdict, reason=report.reason
    )


def _set_code_trust(root: Path, name: str, *, trusted: bool, digest: str) -> None:
    """Update one entry's code trust against the current lock, under the lock.

    The audit runs unlocked, so the entry is re-read here: another process may
    have rewritten the lock in the meantime.
    """
    with SkillLock.locked(root) as lock:
        entry = lock.get(name)
        if entry is None and not trusted:
            return  # Nothing left to revoke.
        if entry is None:
            raise SkillCaptureError(
                f"Skill '{name}' left {lock.path} while it was being promoted "
                "(removed by another process?). Re-capture it, then promote again."
            )
        entry.code_trusted = trusted
        entry.code_digest = digest
        lock.record(entry)
        lock.save()


__all__ = [
    "CaptureResult",
    "ImportResult",
    "PromoteResult",
    "SOURCE_IMPORTED",
    "SOURCE_MIGRATED",
    "SkillCaptureError",
    "capture_entry",
    "capture_skill",
    "code_is_deferred",
    "deferred_remedy",
    "failed_verification_message",
    "refuse_failed_verification_source",
    "import_bundle",
    "promote_skill",
    "published_on_hub_message",
    "published_skill_names",
    "refuse_hub_url",
    "refuse_published_skill",
    "shell_path",
]
