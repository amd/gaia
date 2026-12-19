# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Tests for custom Agent UI themes storage, validation, link import, and API."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gaia.ui.server import create_app
from gaia.ui.themes import (
    MAX_THEME_JSON_BYTES,
    ThemeNotFoundError,
    ThemeValidationError,
    delete_theme,
    export_theme_zip,
    list_themes,
    parse_theme_file,
    resolve_theme_asset,
)
from gaia.ui.themes_link import (
    ThemeLinkChangedError,
    add_themes_from_link,
    preview_theme_link,
)

VALID_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
    '<rect width="10" height="10" fill="#123456"/></svg>'
)
PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture
def gaia_home_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "gaia-home"
    home.mkdir()
    monkeypatch.setenv("GAIA_HOME", str(home))
    return home


@pytest.fixture
def client(gaia_home_dir: Path) -> TestClient:
    app = create_app(db_path=":memory:")
    return TestClient(app)


def _write_theme(
    home: Path,
    folder: str,
    raw: str,
    assets: dict[str, bytes | str] | None = None,
) -> Path:
    theme_dir = home / "themes" / folder
    theme_dir.mkdir(parents=True, exist_ok=True)
    (theme_dir / "theme.json").write_text(raw, encoding="utf-8")
    for rel, content in (assets or {}).items():
        dest = theme_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            dest.write_bytes(content)
        else:
            dest.write_text(content, encoding="utf-8")
    return theme_dir


def _build_zip(path: Path, files: dict[str, bytes | str]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def test_parse_jsonc_and_normalize_hex(gaia_home_dir: Path) -> None:
    folder = _write_theme(
        gaia_home_dir,
        "sunset-dusk",
        """
        {
          // JSONC comment allowed
          "id": "sunset-dusk",
          "label": "Sunset Dusk",
          "mode": "DARK",
          "description": "Warm dusk palette",
          "seeds": {
            "background": "#123",
            "foreground": "#eee",
            "primary": "#ff8844",
            "border": "#ffffff33",
            "codeBackground": "not-a-color",
          },
          "wallpapers": {
            "home": { "src": "assets/bg.svg", "opacity": 0.6, "rendering": "pixelated", },
            "chat": { "src": "assets/bad.gif", "opacity": 2, },
          },
        }
        """,
        assets={"assets/bg.svg": VALID_SVG, "assets/bad.gif": b"GIF89a"},
    )
    record = parse_theme_file(folder / "theme.json")
    assert record.id == "sunset-dusk"
    assert record.mode == "dark"
    assert record.seeds["background"] == "#112233"
    assert record.seeds["foreground"] == "#EEEEEE"
    assert record.seeds["primary"] == "#FF8844"
    assert record.seeds["border"] == "#FFFFFF33"
    assert "codeBackground" not in record.seeds
    assert record.wallpapers["home"].src == "assets/bg.svg"
    assert record.wallpapers["home"].opacity == 0.6
    assert record.wallpapers["home"].rendering == "pixelated"
    assert "chat" not in record.wallpapers
    assert any("codeBackground" in w for w in record.warnings)
    assert any("chat wallpaper" in w for w in record.warnings)


@pytest.mark.parametrize(
    "bad_id", ["../evil", "UpperCase", "marble", "default", "custom"]
)
def test_rejects_invalid_and_reserved_theme_ids(
    gaia_home_dir: Path, bad_id: str
) -> None:
    folder = _write_theme(
        gaia_home_dir,
        "bad",
        json.dumps({"id": bad_id, "seeds": {"background": "#111111"}}),
    )
    with pytest.raises(ThemeValidationError):
        parse_theme_file(folder / "theme.json")


def test_rejects_oversized_theme_json(gaia_home_dir: Path) -> None:
    big = json.dumps(
        {
            "id": "too-big",
            "seeds": {"background": "#111111"},
            "pad": "x" * (MAX_THEME_JSON_BYTES + 100),
        }
    )
    folder = _write_theme(gaia_home_dir, "too-big", big)
    with pytest.raises(ThemeValidationError, match="limit"):
        parse_theme_file(folder / "theme.json")


@pytest.mark.parametrize(
    "svg_payload",
    [
        '<!DOCTYPE svg [<!ENTITY xxe "bad">]><svg xmlns="http://www.w3.org/2000/svg"/>',
        '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
        '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><image href="https://evil.test/x.png"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><style>@import url("https://evil.test/a.css");</style></svg>',
    ],
)
def test_rejects_unsafe_svg_wallpapers(gaia_home_dir: Path, svg_payload: str) -> None:
    _write_theme(
        gaia_home_dir,
        "unsafe-svg",
        json.dumps(
            {
                "id": "unsafe-svg",
                "seeds": {"background": "#111111"},
                "wallpapers": {"home": {"src": "assets/bg.svg"}},
            }
        ),
        assets={"assets/bg.svg": svg_payload},
    )
    listing = list_themes(home=gaia_home_dir)
    assert len(listing.themes) == 1
    assert "home" not in listing.themes[0].wallpapers
    assert any("Dropped home wallpaper" in w for w in listing.themes[0].warnings)
    with pytest.raises(ThemeValidationError):
        resolve_theme_asset("unsafe-svg", "assets/bg.svg", home=gaia_home_dir)


def test_rejects_remote_traversal_and_escaping_symlink_wallpapers(
    gaia_home_dir: Path, tmp_path: Path
) -> None:
    secret = tmp_path / "secret.png"
    secret.write_bytes(PNG_BYTES)
    folder = _write_theme(
        gaia_home_dir,
        "escape-test",
        json.dumps(
            {
                "id": "escape-test",
                "seeds": {"background": "#111111"},
                "wallpapers": {
                    "home": {"src": "https://example.com/bg.png"},
                    "chat": {"src": "../secret.png"},
                },
            }
        ),
    )
    assets_dir = folder / "assets"
    assets_dir.mkdir()
    link = assets_dir / "link.png"
    link.symlink_to(secret)

    listing = list_themes(home=gaia_home_dir)
    assert listing.themes[0].wallpapers == {}
    assert len(listing.themes[0].warnings) == 2
    with pytest.raises(ThemeValidationError, match="symlink"):
        resolve_theme_asset("escape-test", "assets/link.png", home=gaia_home_dir)


def test_api_list_asset_export_and_delete(
    gaia_home_dir: Path, client: TestClient
) -> None:
    _write_theme(
        gaia_home_dir,
        "oregon",
        json.dumps(
            {
                "id": "oregon",
                "label": "Oregon",
                "mode": "dark",
                "seeds": {
                    "background": "#12211B",
                    "foreground": "#ECF3EE",
                    "primary": "#58B37C",
                },
                "wallpapers": {"home": {"src": "assets/pine.svg", "opacity": 0.5}},
            }
        ),
        assets={"assets/pine.svg": VALID_SVG, "evil.py": "print('nope')"},
    )
    _write_theme(gaia_home_dir, "broken", "{not json")

    res = client.get("/api/themes")
    assert res.status_code == 200
    body = res.json()
    assert [t["id"] for t in body["themes"]] == ["oregon"]
    assert "broken" in body["invalid"]

    asset = client.get("/api/themes/oregon/assets/assets/pine.svg")
    assert asset.status_code == 200
    assert asset.headers["content-type"].startswith("image/svg+xml")
    assert asset.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in asset.headers["content-security-policy"]

    blocked = client.get("/api/themes/oregon/assets/evil.py")
    assert blocked.status_code == 400

    exported = client.get("/api/themes/oregon/export")
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(exported.content)) as zf:
        names = set(zf.namelist())
    assert names == {"theme.json", "assets/pine.svg"}

    deleted = client.delete("/api/themes/oregon")
    assert deleted.status_code == 200
    assert deleted.json() == {"removed": "oregon"}
    with pytest.raises(ThemeNotFoundError):
        delete_theme("oregon", home=gaia_home_dir)

    payload, _ = export_theme_zip_setup(gaia_home_dir)
    assert payload


def export_theme_zip_setup(home: Path) -> tuple[bytes, str]:
    _write_theme(
        home,
        "vermont",
        json.dumps(
            {"id": "vermont", "seeds": {"background": "#101815", "primary": "#6AB07E"}}
        ),
    )
    return export_theme_zip("vermont", home=home)


def test_link_preview_and_pinned_install_supports_both_layouts(
    gaia_home_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_path = _build_zip(
        tmp_path / "pack.zip",
        {
            "pack/maine/theme.json": json.dumps(
                {
                    "id": "maine",
                    "label": "Maine",
                    "mode": "dark",
                    "seeds": {"background": "#101920", "primary": "#6AA9D8"},
                    "wallpapers": {"home": {"src": "assets/coast.png"}},
                }
            ),
            "pack/maine/assets/coast.png": PNG_BYTES,
            "pack/maine/evil.sh": "echo hacked",
            "pack/themes/vermont.json": json.dumps(
                {
                    "id": "vermont",
                    "label": "Vermont",
                    "mode": "light",
                    "seeds": {"background": "#F5F7F4", "primary": "#2D6A4F"},
                    "wallpapers": {"chat": {"src": "assets/maple.svg"}},
                }
            ),
            "pack/assets/maple.svg": VALID_SVG,
        },
    )

    def _fake_download(url: str, destination: Path) -> Path:
        destination.write_bytes(zip_path.read_bytes())
        return destination

    monkeypatch.setattr("gaia.skills.link._download", _fake_download)

    preview = preview_theme_link("https://example.com/states.zip", home=gaia_home_dir)
    assert preview.pin.startswith("sha256:")
    assert {t.id for t in preview.themes} == {"maine", "vermont"}
    assert all(not t.installed for t in preview.themes)

    with pytest.raises(ThemeLinkChangedError):
        add_themes_from_link(
            "https://example.com/states.zip",
            ["maine"],
            pin="sha256:" + "0" * 64,
            home=gaia_home_dir,
        )

    result = add_themes_from_link(
        "https://example.com/states.zip",
        ["maine", "vermont"],
        pin=preview.pin,
        home=gaia_home_dir,
    )
    assert {a["id"] for a in result.added} == {"maine", "vermont"}
    assert not result.failed
    assert (gaia_home_dir / "themes" / "maine" / "assets" / "coast.png").is_file()
    assert not (gaia_home_dir / "themes" / "maine" / "evil.sh").exists()
    assert (gaia_home_dir / "themes" / "vermont" / "assets" / "maple.svg").is_file()


def test_direct_json_link_rejects_wallpapers(
    gaia_home_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = json.dumps(
        {
            "id": "solo-json",
            "label": "Solo JSON",
            "mode": "dark",
            "seeds": {"background": "#121212", "primary": "#AA88FF"},
            "wallpapers": {"home": {"src": "assets/bg.svg"}},
        }
    ).encode("utf-8")

    def _fake_download_json(url: str, workdir: Path) -> tuple[bytes, str]:
        import hashlib

        return payload, "sha256:" + hashlib.sha256(payload).hexdigest()

    monkeypatch.setattr("gaia.ui.themes_link._download_json_bytes", _fake_download_json)
    preview = preview_theme_link("https://example.com/solo.json", home=gaia_home_dir)
    assert len(preview.themes) == 1
    assert preview.themes[0].has_wallpapers is False
