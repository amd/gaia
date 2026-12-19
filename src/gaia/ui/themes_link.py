# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Preview and install custom themes from a pasted HTTPS link.

Supported links:
- GitHub repository or folder URLs and ``owner/repo`` shorthand (via
  :func:`gaia.skills.link.resolve_link` / :func:`gaia.skills.link.fetch_library`).
- Direct ``https://.../*.zip`` theme packs.
- Direct ``https://.../*.json`` single-theme definitions (no remote assets).

Supports both ``<dir>/theme.json`` bundles and ``themes/<id>.json`` pack
layouts (with sibling ``assets/``). Only normalized ``theme.json`` files and
validated referenced wallpaper assets are copied into ``~/.gaia/themes/``.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from gaia.skills.link import (
    LinkSource,
    SkillLinkChangedError,
    SkillLinkError,
    fetch_library,
    resolve_link,
)

from .themes import (
    MAX_THEME_JSON_BYTES,
    THEME_FILENAME,
    CustomThemeRecord,
    ThemeError,
    ThemeValidationError,
    list_themes,
    loads_jsonc,
    parse_theme_data,
    parse_theme_file,
    write_theme_bundle,
)

_PIN_RE = re.compile(r"^(?:commit:[0-9a-f]{40}|sha256:[0-9a-f]{64})$")
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})
MAX_LINK_THEMES = 100


class ThemeLinkError(ThemeError):
    """A theme link could not be fetched or parsed."""


class ThemeLinkChangedError(ThemeLinkError):
    """The remote archive changed since the preview was generated."""


@dataclass(frozen=True)
class ThemeLinkEntry:
    id: str
    label: str
    mode: str
    swatch: List[str]
    has_wallpapers: bool
    installed: bool
    description: Optional[str] = None
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "id": self.id,
            "label": self.label,
            "mode": self.mode,
            "swatch": list(self.swatch),
            "has_wallpapers": self.has_wallpapers,
            "installed": self.installed,
        }
        if self.description is not None:
            data["description"] = self.description
        if self.error is not None:
            data["error"] = self.error
        return data


@dataclass(frozen=True)
class ThemeLinkPreview:
    link: str
    source: str
    themes: List[ThemeLinkEntry]
    pin: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "link": self.link,
            "source": self.source,
            "themes": [t.to_dict() for t in self.themes],
            "pin": self.pin,
        }


@dataclass(frozen=True)
class ThemeLinkAddResult:
    added: List[Dict[str, Any]] = field(default_factory=list)
    failed: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "added": list(self.added),
            "failed": dict(self.failed),
        }


def _is_direct_json_link(link: str) -> bool:
    text = (link or "").strip()
    if "://" not in text:
        return False
    parsed = urlparse(text)
    return parsed.scheme == "https" and parsed.path.lower().endswith(".json")


def _download_json_bytes(url: str, workdir: Path) -> Tuple[bytes, str]:
    import requests

    from gaia.web.client import WebClient

    dest = workdir / "theme.json"
    try:
        WebClient().download(
            url,
            save_dir=str(workdir),
            filename=dest.name,
            max_size=MAX_THEME_JSON_BYTES,
        )
    except ValueError as exc:
        raise ThemeLinkError(
            f"Refusing {url}: {exc} Themes can only be added from public https "
            "addresses."
        ) from exc
    except requests.HTTPError as exc:
        raise ThemeLinkError(f"Could not download {url}: {exc}.") from exc
    except (requests.RequestException, IOError) as exc:
        raise ThemeLinkError(
            f"Could not download {url}: {exc}. Check the link and your network."
        ) from exc
    data = dest.read_bytes()
    pin = "sha256:" + hashlib.sha256(data).hexdigest()
    return data, pin


def _resolve_theme_source(url: str) -> Tuple[Optional[LinkSource], bool]:
    """Return ``(archive_source, is_direct_json)``."""
    text = (url or "").strip()
    if not text:
        raise ThemeLinkError(
            "Paste a link to a theme repository, .zip pack, or .json theme file."
        )
    if _is_direct_json_link(text):
        return None, True
    try:
        return resolve_link(text), False
    except SkillLinkError as exc:
        raise ThemeLinkError(str(exc)) from exc


def _discover_theme_files(root: Path) -> List[Tuple[Path, Path, str]]:
    """Find ``(manifest_path, asset_root, fallback_id)`` entries under *root*.

    Supports both ``<dir>/theme.json`` and ``themes/<id>.json`` layouts.
    """
    found: List[Tuple[Path, Path, str]] = []
    seen: set[Path] = set()
    root_resolved = root.resolve()

    def _skip(path: Path) -> bool:
        try:
            rel = path.resolve().relative_to(root_resolved)
        except ValueError:
            return True
        return any(part in _SKIP_DIRS for part in rel.parts)

    for manifest in sorted(root.rglob(THEME_FILENAME)):
        if manifest.is_symlink() or not manifest.is_file() or _skip(manifest):
            continue
        asset_root = manifest.parent
        fallback = manifest.parent.name if manifest.parent != root else "custom-theme"
        found.append((manifest, asset_root, fallback))
        seen.add(manifest.resolve())

    for themes_folder in sorted(root.rglob("themes")):
        if not themes_folder.is_dir() or themes_folder.is_symlink():
            continue
        if _skip(themes_folder):
            continue
        pack_root = themes_folder.parent
        for json_file in sorted(themes_folder.glob("*.json")):
            if json_file.is_symlink() or not json_file.is_file():
                continue
            resolved = json_file.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            found.append((json_file, pack_root, json_file.stem))

    return found[:MAX_LINK_THEMES]


def _load_candidates_from_link(
    url: str, workdir: Path, *, expect_pin: Optional[str] = None
) -> Tuple[
    str,
    str,
    List[Tuple[Optional[CustomThemeRecord], Optional[Path], str, Optional[str]]],
]:
    """Fetch *url* and return ``(source_label, pin, candidates)``.

    Each candidate is ``(record_or_none, asset_root, fallback_id, error_or_none)``.
    """
    source, is_json = _resolve_theme_source(url)
    if is_json:
        raw_bytes, pin = _download_json_bytes(url.strip(), workdir)
        if expect_pin is not None and pin != expect_pin:
            raise ThemeLinkChangedError(
                f"{url} changed since you previewed it, so nothing was added."
            )
        fallback_id = Path(urlparse(url.strip()).path).stem or "theme"
        try:
            data = loads_jsonc(raw_bytes.decode("utf-8"))
            record = parse_theme_data(data, asset_root=None, fallback_id=fallback_id)
            return url.strip(), pin, [(record, None, record.id, None)]
        except (UnicodeDecodeError, ThemeError) as exc:
            return url.strip(), pin, [(None, None, fallback_id, str(exc))]

    assert source is not None
    try:
        root, pin = fetch_library(source, workdir, expect_pin=expect_pin)
    except SkillLinkChangedError as exc:
        raise ThemeLinkChangedError(str(exc)) from exc
    except SkillLinkError as exc:
        raise ThemeLinkError(str(exc)) from exc

    source_label = (
        f"https://github.com/{source.repo}" if source.repo else source.download_url
    )
    entries = _discover_theme_files(root)
    if not entries:
        raise ThemeLinkError(
            "No theme.json or themes/*.json files were found behind that link."
        )

    candidates: List[
        Tuple[Optional[CustomThemeRecord], Optional[Path], str, Optional[str]]
    ] = []
    seen_ids: set[str] = set()
    for manifest, asset_root, fallback_id in entries:
        try:
            record = parse_theme_file(
                manifest, asset_root=asset_root, fallback_id=fallback_id
            )
        except ThemeError as exc:
            candidates.append((None, asset_root, fallback_id, str(exc)))
            continue
        if record.id in seen_ids:
            candidates.append(
                (None, asset_root, record.id, f"Duplicate theme id {record.id!r}.")
            )
            continue
        seen_ids.add(record.id)
        candidates.append((record, asset_root, record.id, None))
    return source_label, pin, candidates


def preview_theme_link(url: str, home: Optional[Path] = None) -> ThemeLinkPreview:
    """Download and validate themes behind *url* without installing anything."""
    installed_ids = {t.id for t in list_themes(home=home).themes}
    with tempfile.TemporaryDirectory(prefix="gaia-theme-preview-") as tmp:
        source_label, pin, candidates = _load_candidates_from_link(url, Path(tmp))
    entries: List[ThemeLinkEntry] = []
    for record, _, fallback_id, error in candidates:
        if record is None:
            entries.append(
                ThemeLinkEntry(
                    id=fallback_id,
                    label=fallback_id,
                    mode="dark",
                    swatch=["#1A1917", "#D4B47E", "#EAE7E2"],
                    has_wallpapers=False,
                    installed=fallback_id in installed_ids,
                    error=error or "Invalid theme file.",
                )
            )
        else:
            entries.append(
                ThemeLinkEntry(
                    id=record.id,
                    label=record.label,
                    mode=record.mode,
                    description=record.description,
                    swatch=record.swatch,
                    has_wallpapers=bool(record.wallpapers),
                    installed=record.id in installed_ids,
                )
            )
    return ThemeLinkPreview(
        link=url.strip(),
        source=source_label,
        themes=entries,
        pin=pin,
    )


def add_themes_from_link(
    url: str,
    ids: Optional[List[str]] = None,
    *,
    pin: str,
    force: bool = False,
    home: Optional[Path] = None,
) -> ThemeLinkAddResult:
    """Install selected themes from *url* verified against *pin*."""
    if not _PIN_RE.match((pin or "").strip()):
        raise ThemeLinkError(
            "Preview the theme link before adding so GAIA can verify its pin."
        )
    wanted = set(ids) if ids is not None else None
    added: List[Dict[str, Any]] = []
    failed: Dict[str, str] = {}

    with tempfile.TemporaryDirectory(prefix="gaia-theme-add-") as tmp:
        _, _, candidates = _load_candidates_from_link(
            url, Path(tmp), expect_pin=pin.strip()
        )
        matched: set[str] = set()
        for record, asset_root, fallback_id, error in candidates:
            key = record.id if record is not None else fallback_id
            if wanted is not None and key not in wanted:
                continue
            matched.add(key)
            if record is None:
                failed[key] = error or "Invalid theme file."
                continue
            try:
                path, updated = write_theme_bundle(
                    record, asset_root, force=force, home=home
                )
            except ThemeValidationError as exc:
                failed[record.id] = str(exc)
                continue
            added.append(
                {
                    "id": record.id,
                    "label": record.label,
                    "updated": updated,
                    "path": str(path),
                }
            )
        if wanted is not None:
            for missing in sorted(wanted - matched):
                failed[missing] = "Theme was not found behind that link."
    return ThemeLinkAddResult(added=added, failed=failed)
