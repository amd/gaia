# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Custom Agent UI themes API: discovery, assets, export, delete, link install."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel

from ..models import WireModel
from ..security import refuse_on_device_listener
from ..themes import (
    ThemeError,
    ThemeNotFoundError,
    ThemeValidationError,
    delete_theme,
    export_theme_zip,
    list_themes,
    resolve_theme_asset,
)
from ..themes_link import (
    ThemeLinkChangedError,
    ThemeLinkError,
    add_themes_from_link,
    preview_theme_link,
)

router = APIRouter(tags=["themes"])

_ASSET_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    "Cache-Control": "private, max-age=60",
}


class ThemeWallpaperSpec(WireModel):
    """A validated local wallpaper reference inside a theme folder."""

    src: str
    opacity: float
    rendering: Literal["auto", "pixelated"]


class ThemeWallpapers(WireModel):
    """Optional Home and Chat wallpapers declared by a custom theme."""

    home: Optional[ThemeWallpaperSpec] = None
    chat: Optional[ThemeWallpaperSpec] = None


class CustomThemeEntry(WireModel):
    """One valid custom theme discovered under ``~/.gaia/themes/``."""

    id: str
    label: str
    mode: Literal["light", "dark"]
    description: Optional[str] = None
    seeds: Dict[str, str]
    swatch: List[str]
    wallpapers: ThemeWallpapers
    warnings: List[str]


class ThemesListResponse(WireModel):
    """Installed custom themes and any folders skipped during validation."""

    themes: List[CustomThemeEntry]
    invalid: Dict[str, str]
    themes_dir: str


class ThemeRemoveResponse(WireModel):
    """Result of ``DELETE /api/themes/{theme_id}``."""

    removed: str


class ThemeLinkRequest(BaseModel):
    url: str


class ThemeLinkAddRequest(ThemeLinkRequest):
    pin: str
    ids: Optional[List[str]] = None
    force: bool = False


class ThemeLinkEntry(WireModel):
    """One theme found behind a pasted link."""

    id: str
    label: str
    mode: Literal["light", "dark"]
    description: Optional[str] = None
    swatch: List[str]
    has_wallpapers: bool
    installed: bool
    error: Optional[str] = None


class ThemeLinkPreviewResponse(WireModel):
    """Result of ``POST /api/themes/link/preview``; ``pin`` goes back on add."""

    link: str
    source: str
    themes: List[ThemeLinkEntry]
    pin: str


class ThemeLinkAdded(WireModel):
    """One theme installed into ``~/.gaia/themes/``."""

    id: str
    label: str
    updated: bool
    path: str


class ThemeLinkAddResponse(WireModel):
    """Result of ``POST /api/themes/link/add``."""

    added: List[ThemeLinkAdded]
    failed: Dict[str, str]


@router.get("/api/themes", response_model=ThemesListResponse)
def get_themes() -> Dict[str, Any]:
    """List valid custom themes and any invalid folders under ``~/.gaia/themes``."""
    return list_themes().to_dict()


@router.get("/api/themes/{theme_id}/assets/{asset_path:path}")
def get_theme_asset(theme_id: str, asset_path: str) -> Response:
    """Serve a validated local wallpaper asset from an installed theme folder."""
    try:
        resolved, media_type = resolve_theme_asset(theme_id, asset_path)
    except ThemeNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ThemeValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=resolved.read_bytes(),
        media_type=media_type,
        headers=_ASSET_HEADERS,
    )


@router.get("/api/themes/{theme_id}/export")
def export_theme(theme_id: str) -> Response:
    """Export an installed custom theme and its referenced assets as a ``.zip``."""
    try:
        payload, filename = export_theme_zip(theme_id)
    except ThemeNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ThemeValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(
        content=payload,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/api/themes/link/preview", response_model=ThemeLinkPreviewResponse)
def preview_themes_from_link(body: ThemeLinkRequest) -> Dict[str, Any]:
    """Download and validate themes behind a pasted link without installing them."""
    try:
        return preview_theme_link(body.url).to_dict()
    except ThemeLinkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ThemeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post(
    "/api/themes/link/add",
    dependencies=[Depends(refuse_on_device_listener)],
    response_model=ThemeLinkAddResponse,
)
def install_themes_from_link(body: ThemeLinkAddRequest) -> Dict[str, Any]:
    """Install selected themes behind a pasted link verified against its pin."""
    try:
        return add_themes_from_link(
            body.url,
            body.ids,
            pin=body.pin,
            force=body.force,
        ).to_dict()
    except ThemeLinkChangedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ThemeLinkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ThemeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete(
    "/api/themes/{theme_id}",
    dependencies=[Depends(refuse_on_device_listener)],
    response_model=ThemeRemoveResponse,
)
def remove_theme(theme_id: str) -> Dict[str, str]:
    """Remove an installed custom theme folder."""
    try:
        removed = delete_theme(theme_id)
    except ThemeNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ThemeValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"removed": removed}
