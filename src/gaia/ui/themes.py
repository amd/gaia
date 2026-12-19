# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Custom Agent UI theme bundles under ``~/.gaia/themes/``.

Pure validation and filesystem helpers (standard library only):

- Each theme lives at ``<themes_dir>/<theme-id>/theme.json`` with optional local
  wallpaper assets inside the same theme directory.
- Only strict hex color seeds are accepted; unknown keys are ignored.
- Wallpaper paths must stay inside the theme directory (no remote URLs, no path
  traversal, no symlinks escaping the folder), respect format and size limits,
  and SVGs must be well-formed XML without DTDs, scripts, event handlers,
  ``<foreignObject>``, or external references.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple
from xml.etree import ElementTree as ET

from gaia.home import gaia_home

THEME_FILENAME = "theme.json"
THEME_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
RESERVED_THEME_IDS = frozenset(
    {
        "default",
        "stone",
        "marble",
        "glacier",
        "forest",
        "sage",
        "basalt",
        "gold",
        "dusk",
        "custom",
    }
)

MAX_THEME_JSON_BYTES = 64 * 1024
MAX_SVG_BYTES = 512 * 1024
MAX_RASTER_BYTES = 4 * 1024 * 1024
MAX_LABEL_LEN = 80
MAX_DESCRIPTION_LEN = 240

ALLOWED_WALLPAPER_EXTS: Dict[str, str] = {
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
WALLPAPER_SURFACES = ("home", "chat")

CORE_SEEDS = ("background", "foreground", "primary", "primaryForeground")
OPAQUE_EXTRA_SEEDS = (
    "sidebar",
    "card",
    "codeBackground",
    "codeForeground",
    "codeAccent",
    "success",
    "warning",
    "error",
)
ALPHA_EXTRA_SEEDS = ("border", "homeGlow")
ALL_SEEDS = CORE_SEEDS + OPAQUE_EXTRA_SEEDS + ALPHA_EXTRA_SEEDS

HEX_RGB_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
HEX_RGBA_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")
_FORBIDDEN_SVG_TAGS = frozenset({"script", "foreignobject"})
_EXTERNAL_URI_RE = re.compile(r"^\s*(?:https?:|javascript:|vbscript:|file:)", re.I)
_CSS_URL_EXTERNAL_RE = re.compile(
    r"url\(\s*['\"]?\s*(?:https?:|javascript:|file:)", re.I
)

_MODE_DEFAULTS: Dict[str, Tuple[str, str, str]] = {
    # (background, primary, foreground) for fallback preview swatches.
    "light": ("#FAF9F7", "#B08D57", "#1F1D1A"),
    "dark": ("#1A1917", "#D4B47E", "#EAE7E2"),
}

ThemeMode = Literal["light", "dark"]
WallpaperRendering = Literal["auto", "pixelated"]


class ThemeError(RuntimeError):
    """Base error for custom theme operations."""


class ThemeNotFoundError(ThemeError):
    """No installed theme matched the requested ID or asset."""


class ThemeValidationError(ThemeError):
    """A theme definition or asset path failed validation."""


@dataclass(frozen=True)
class ThemeWallpaperSpec:
    src: str
    opacity: float = 1.0
    rendering: WallpaperRendering = "auto"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "src": self.src,
            "opacity": self.opacity,
            "rendering": self.rendering,
        }


@dataclass(frozen=True)
class CustomThemeRecord:
    id: str
    label: str
    mode: ThemeMode
    seeds: Dict[str, str]
    swatch: List[str]
    wallpapers: Dict[str, ThemeWallpaperSpec] = field(default_factory=dict)
    description: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "id": self.id,
            "label": self.label,
            "mode": self.mode,
            "seeds": dict(self.seeds),
            "swatch": list(self.swatch),
            "wallpapers": {k: v.to_dict() for k, v in self.wallpapers.items()},
            "warnings": list(self.warnings),
        }
        if self.description is not None:
            data["description"] = self.description
        return data

    def to_normalized_json(self) -> str:
        payload: Dict[str, Any] = {
            "id": self.id,
            "label": self.label,
            "mode": self.mode,
            "seeds": dict(self.seeds),
        }
        if self.description is not None:
            payload["description"] = self.description
        if self.wallpapers:
            payload["wallpapers"] = {k: v.to_dict() for k, v in self.wallpapers.items()}
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


@dataclass(frozen=True)
class ThemesDiscovery:
    themes: List[CustomThemeRecord]
    invalid: Dict[str, str]
    themes_dir: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "themes": [t.to_dict() for t in self.themes],
            "invalid": dict(self.invalid),
            "themes_dir": self.themes_dir,
        }


def themes_dir(home: Optional[Path] = None) -> Path:
    """Resolve ``<GAIA_HOME>/themes`` on each call so env overrides apply."""
    return (home or gaia_home()) / "themes"


def validate_theme_id(theme_id: str) -> str:
    """Validate and return a safe, non-reserved theme identifier."""
    candidate = (theme_id or "").strip()
    if not THEME_ID_RE.match(candidate):
        raise ThemeValidationError(
            f"Invalid theme id {theme_id!r}: use 1-64 lowercase letters, digits, "
            "hyphens, or underscores starting with a letter or digit."
        )
    if candidate in RESERVED_THEME_IDS:
        raise ThemeValidationError(
            f"Theme id {candidate!r} is reserved for a built-in palette."
        )
    return candidate


def _strip_jsonc_comments(raw: str) -> str:
    """Strip ``//`` and ``/* ... */`` comments outside double-quoted strings."""
    out: List[str] = []
    i = 0
    length = len(raw)
    in_string = False
    while i < length:
        ch = raw[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < length:
                out.append(raw[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < length and raw[i + 1] == "/":
            i += 2
            while i < length and raw[i] not in ("\n", "\r"):
                i += 1
            continue
        if ch == "/" and i + 1 < length and raw[i + 1] == "*":
            end = raw.find("*/", i + 2)
            if end == -1:
                raise ThemeValidationError("Unterminated block comment in theme JSON.")
            i = end + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def loads_jsonc(raw: str) -> Any:
    """Parse JSONC (comments and trailing commas allowed)."""
    cleaned = _strip_jsonc_comments(raw)
    cleaned = _TRAILING_COMMA_RE.sub(r"\1", cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise ThemeValidationError(f"Could not parse theme JSON: {exc}") from exc


def normalize_hex_color(value: Any, *, allow_alpha: bool = False) -> Optional[str]:
    """Normalize ``#rgb``, ``#rrggbb``, or (when allowed) ``#rrggbbaa``."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    pattern = HEX_RGBA_RE if allow_alpha else HEX_RGB_RE
    match = pattern.match(text)
    if not match:
        return None
    digits = match.group(1).upper()
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    return f"#{digits}"


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def validate_svg_bytes(data: bytes) -> None:
    """Reject DTDs, scripts, event handlers, foreignObject, and external URIs."""
    if len(data) > MAX_SVG_BYTES:
        raise ThemeValidationError(
            f"SVG wallpaper exceeds {MAX_SVG_BYTES // 1024} KiB limit."
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ThemeValidationError("SVG wallpaper must be valid UTF-8.") from exc
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ThemeValidationError("SVG wallpaper must not contain a DTD or entities.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ThemeValidationError(
            f"SVG wallpaper is not well-formed XML: {exc}"
        ) from exc
    if _local_tag(root.tag) != "svg":
        raise ThemeValidationError("SVG wallpaper root element must be <svg>.")
    for elem in root.iter():
        tag = _local_tag(elem.tag)
        if tag in _FORBIDDEN_SVG_TAGS:
            raise ThemeValidationError(f"SVG wallpaper must not contain <{tag}>.")
        for attr, value in elem.attrib.items():
            attr_name = _local_tag(attr)
            if attr_name.startswith("on"):
                raise ThemeValidationError(
                    "SVG wallpaper must not contain event handler "
                    f"attribute {attr_name!r}."
                )
            if attr_name in ("href", "src") and isinstance(value, str):
                if _EXTERNAL_URI_RE.match(value):
                    raise ThemeValidationError(
                        "SVG wallpaper must not reference external or script URIs."
                    )
            if attr_name == "style" and isinstance(value, str):
                if _CSS_URL_EXTERNAL_RE.search(value) or "@import" in value.lower():
                    raise ThemeValidationError(
                        "SVG wallpaper style must not load external resources."
                    )
        if tag == "style" and elem.text:
            if _CSS_URL_EXTERNAL_RE.search(elem.text) or "@import" in elem.text.lower():
                raise ThemeValidationError(
                    "SVG wallpaper <style> must not load external resources."
                )


def _normalize_relative_asset_path(raw: str) -> str:
    if not isinstance(raw, str):
        raise ThemeValidationError("Wallpaper src must be a string path.")
    text = raw.strip()
    if not text or "\\" in text or "\x00" in text:
        raise ThemeValidationError(f"Invalid wallpaper path {raw!r}.")
    if text.startswith("/"):
        raise ThemeValidationError(f"Wallpaper path {raw!r} must be relative.")
    parts = text.split("/")
    if ":" in parts[0]:
        raise ThemeValidationError(f"Wallpaper path {raw!r} must be a local file.")
    if any(p in ("", ".", "..") for p in parts):
        raise ThemeValidationError(f"Wallpaper path {raw!r} must not traverse folders.")
    return "/".join(parts)


def resolve_contained_asset(root: Path, rel_src: str) -> Tuple[Path, str, str]:
    """Validate and resolve a wallpaper path contained inside *root*."""
    rel = _normalize_relative_asset_path(rel_src)
    ext = Path(rel).suffix.lower()
    media_type = ALLOWED_WALLPAPER_EXTS.get(ext)
    if media_type is None:
        raise ThemeValidationError(
            f"Unsupported wallpaper format {ext or '(none)'} in {rel!r}."
        )
    try:
        root_resolved = root.resolve(strict=True)
    except OSError as exc:
        raise ThemeNotFoundError(f"Theme folder {root} is missing.") from exc
    candidate = root / rel
    if candidate.is_symlink():
        target = candidate.resolve()
        if not target.is_relative_to(root_resolved):
            raise ThemeValidationError(
                f"Wallpaper symlink {rel!r} escapes the theme folder."
            )
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ThemeNotFoundError(f"Wallpaper asset {rel!r} not found.") from exc
    except OSError as exc:
        raise ThemeValidationError(f"Could not read wallpaper {rel!r}: {exc}") from exc
    if not resolved.is_relative_to(root_resolved):
        raise ThemeValidationError(f"Wallpaper {rel!r} escapes the theme folder.")
    if not resolved.is_file():
        raise ThemeValidationError(f"Wallpaper {rel!r} must be a regular file.")
    size = resolved.stat().st_size
    if ext == ".svg":
        if size > MAX_SVG_BYTES:
            raise ThemeValidationError(
                f"SVG wallpaper {rel!r} exceeds {MAX_SVG_BYTES // 1024} KiB limit."
            )
        validate_svg_bytes(resolved.read_bytes())
    elif size > MAX_RASTER_BYTES:
        raise ThemeValidationError(
            f"Wallpaper {rel!r} exceeds {MAX_RASTER_BYTES // (1024 * 1024)} MiB limit."
        )
    return resolved, rel, media_type


def _validate_wallpaper(
    asset_root: Optional[Path], entry: Any
) -> Tuple[Optional[ThemeWallpaperSpec], Optional[str]]:
    if not isinstance(entry, dict):
        return None, "must be an object with a src path"
    src = entry.get("src")
    if asset_root is None:
        return None, "wallpapers are not supported for standalone theme JSON links"
    try:
        _, rel, _ = resolve_contained_asset(asset_root, src)
    except ThemeError as exc:
        return None, str(exc)
    raw_opacity = entry.get("opacity", 1.0)
    if (
        isinstance(raw_opacity, (int, float))
        and not isinstance(raw_opacity, bool)
        and 0 < float(raw_opacity) <= 1.0
    ):
        opacity = float(raw_opacity)
    else:
        opacity = 1.0
    raw_rendering = entry.get("rendering", "auto")
    rendering: WallpaperRendering = (
        "pixelated" if raw_rendering == "pixelated" else "auto"
    )
    return ThemeWallpaperSpec(src=rel, opacity=opacity, rendering=rendering), None


def parse_theme_data(
    raw_data: Any,
    *,
    asset_root: Optional[Path],
    fallback_id: Optional[str] = None,
) -> CustomThemeRecord:
    """Validate parsed JSON data into a :class:`CustomThemeRecord`."""
    if not isinstance(raw_data, dict):
        raise ThemeValidationError("Theme file must be a JSON object.")

    raw_id = raw_data.get("id")
    if isinstance(raw_id, str) and raw_id.strip():
        theme_id = validate_theme_id(raw_id)
    elif fallback_id is not None:
        theme_id = validate_theme_id(fallback_id)
    else:
        raise ThemeValidationError("Theme is missing a valid id.")

    raw_label = raw_data.get("label")
    label = (
        raw_label.strip()[:MAX_LABEL_LEN]
        if isinstance(raw_label, str) and raw_label.strip()
        else theme_id
    )

    raw_desc = raw_data.get("description")
    description = (
        raw_desc.strip()[:MAX_DESCRIPTION_LEN]
        if isinstance(raw_desc, str) and raw_desc.strip()
        else None
    )

    raw_mode = raw_data.get("mode", "dark")
    mode: ThemeMode = (
        "light"
        if isinstance(raw_mode, str) and raw_mode.strip().lower() == "light"
        else "dark"
    )

    raw_seeds = raw_data.get("seeds")
    if not isinstance(raw_seeds, dict):
        raise ThemeValidationError("Theme must declare a seeds object with colors.")

    seeds: Dict[str, str] = {}
    warnings: List[str] = []
    for key in ALL_SEEDS:
        if key not in raw_seeds:
            continue
        normalized = normalize_hex_color(
            raw_seeds[key], allow_alpha=key in ALPHA_EXTRA_SEEDS
        )
        if normalized is None:
            warnings.append(f"Ignored invalid color for seed {key!r}.")
            continue
        seeds[key] = normalized

    if not seeds:
        raise ThemeValidationError("Theme seeds contain no valid hex colors.")

    default_bg, default_primary, default_fg = _MODE_DEFAULTS[mode]
    swatch = [
        seeds.get("background", default_bg),
        seeds.get("primary", default_primary),
        seeds.get("foreground", default_fg),
    ]

    wallpapers: Dict[str, ThemeWallpaperSpec] = {}
    raw_wallpapers = raw_data.get("wallpapers")
    if isinstance(raw_wallpapers, dict):
        for surface in WALLPAPER_SURFACES:
            if surface not in raw_wallpapers:
                continue
            spec, err = _validate_wallpaper(asset_root, raw_wallpapers[surface])
            if err is not None:
                warnings.append(f"Dropped {surface} wallpaper: {err}")
            elif spec is not None:
                wallpapers[surface] = spec

    return CustomThemeRecord(
        id=theme_id,
        label=label,
        mode=mode,
        seeds=seeds,
        swatch=swatch,
        wallpapers=wallpapers,
        description=description,
        warnings=warnings,
    )


def parse_theme_file(
    theme_json: Path,
    *,
    asset_root: Optional[Path] = None,
    fallback_id: Optional[str] = None,
) -> CustomThemeRecord:
    """Read, size-check, parse, and validate a ``theme.json`` file."""
    effective_root = asset_root if asset_root is not None else theme_json.parent
    try:
        root_resolved = effective_root.resolve(strict=True)
        resolved = theme_json.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ThemeNotFoundError(f"Theme file {theme_json} not found.") from exc
    except OSError as exc:
        raise ThemeValidationError(f"Could not access {theme_json}: {exc}") from exc

    if not resolved.is_relative_to(root_resolved):
        raise ThemeValidationError("Theme file escapes its containing folder.")
    if not resolved.is_file():
        raise ThemeValidationError("Theme file must be a regular file.")
    if resolved.stat().st_size > MAX_THEME_JSON_BYTES:
        raise ThemeValidationError(
            f"Theme file exceeds {MAX_THEME_JSON_BYTES // 1024} KiB limit."
        )
    try:
        raw_text = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ThemeValidationError(f"Could not read theme file: {exc}") from exc

    data = loads_jsonc(raw_text)
    return parse_theme_data(
        data,
        asset_root=effective_root,
        fallback_id=fallback_id or theme_json.parent.name,
    )


def _find_installed_theme(
    theme_id: str, home: Optional[Path] = None
) -> Tuple[Path, CustomThemeRecord]:
    safe_id = validate_theme_id(theme_id)
    root = themes_dir(home)
    if not root.is_dir():
        raise ThemeNotFoundError(f"Theme {safe_id!r} is not installed.")
    root_resolved = root.resolve()
    direct = root / safe_id / THEME_FILENAME
    if direct.is_file() and not (root / safe_id).is_symlink():
        record = parse_theme_file(
            direct, asset_root=root / safe_id, fallback_id=safe_id
        )
        return root / safe_id, record
    for entry in sorted(root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        if not entry.resolve().is_relative_to(root_resolved):
            continue
        manifest = entry / THEME_FILENAME
        if not manifest.is_file():
            continue
        try:
            record = parse_theme_file(
                manifest, asset_root=entry, fallback_id=entry.name
            )
        except ThemeError:
            continue
        if record.id == safe_id:
            return entry, record
    raise ThemeNotFoundError(f"Theme {safe_id!r} is not installed.")


def list_themes(home: Optional[Path] = None) -> ThemesDiscovery:
    """List all valid custom themes under ``<GAIA_HOME>/themes``."""
    root = themes_dir(home)
    themes: List[CustomThemeRecord] = []
    invalid: Dict[str, str] = {}
    seen_ids: set[str] = set()
    if root.is_dir():
        root_resolved = root.resolve()
        for entry in sorted(root.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_dir():
                continue
            if not entry.resolve().is_relative_to(root_resolved):
                invalid[entry.name] = "Theme folder escapes the themes directory."
                continue
            manifest = entry / THEME_FILENAME
            if not manifest.is_file():
                continue
            try:
                record = parse_theme_file(
                    manifest, asset_root=entry, fallback_id=entry.name
                )
            except ThemeError as exc:
                invalid[entry.name] = str(exc)
                continue
            if record.id in seen_ids:
                invalid[entry.name] = f"Duplicate theme id {record.id!r}."
                continue
            seen_ids.add(record.id)
            themes.append(record)
    return ThemesDiscovery(themes=themes, invalid=invalid, themes_dir=str(root))


def resolve_theme_asset(
    theme_id: str, asset_path: str, home: Optional[Path] = None
) -> Tuple[Path, str]:
    """Return ``(resolved_path, media_type)`` for a theme's wallpaper asset."""
    folder, _ = _find_installed_theme(theme_id, home=home)
    resolved, _, media_type = resolve_contained_asset(folder, asset_path)
    return resolved, media_type


def delete_theme(theme_id: str, home: Optional[Path] = None) -> str:
    """Remove an installed custom theme folder under ``<GAIA_HOME>/themes``."""
    folder, record = _find_installed_theme(theme_id, home=home)
    root_resolved = themes_dir(home).resolve()
    if folder.is_symlink() or folder.resolve().parent != root_resolved:
        raise ThemeValidationError(
            "Refusing to remove a folder outside ~/.gaia/themes."
        )
    shutil.rmtree(folder)
    return record.id


def export_theme_zip(theme_id: str, home: Optional[Path] = None) -> Tuple[bytes, str]:
    """Package a valid installed theme and its referenced assets as a ``.zip``."""
    folder, record = _find_installed_theme(theme_id, home=home)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(THEME_FILENAME, record.to_normalized_json())
        written_assets: set[str] = set()
        for spec in record.wallpapers.values():
            if spec.src in written_assets:
                continue
            resolved, rel, _ = resolve_contained_asset(folder, spec.src)
            zf.writestr(rel, resolved.read_bytes())
            written_assets.add(rel)
    return buf.getvalue(), f"{record.id}.zip"


def write_theme_bundle(
    record: CustomThemeRecord,
    source_root: Optional[Path],
    *,
    force: bool = False,
    home: Optional[Path] = None,
) -> Tuple[Path, bool]:
    """Atomically install a validated theme record and its referenced assets."""
    root = themes_dir(home)
    root.mkdir(parents=True, exist_ok=True)
    target = root / record.id
    updated = target.exists()
    if updated and not force:
        raise ThemeValidationError(f"Theme {record.id!r} is already installed.")
    if target.is_symlink():
        raise ThemeValidationError(f"Refusing to overwrite symlink at {target}.")
    staging = root / f".{record.id}.{os.getpid()}.tmp"
    if staging.exists():
        shutil.rmtree(staging)
    try:
        staging.mkdir(parents=True)
        (staging / THEME_FILENAME).write_text(
            record.to_normalized_json(), encoding="utf-8"
        )
        copied: set[str] = set()
        for spec in record.wallpapers.values():
            if spec.src in copied or source_root is None:
                continue
            src_file, rel, _ = resolve_contained_asset(source_root, spec.src)
            dest = staging / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src_file.read_bytes())
            copied.add(rel)
        if target.exists():
            shutil.rmtree(target)
        staging.rename(target)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging)
        raise
    return target, updated
