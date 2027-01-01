# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Every GAIA icon is the one logo drawn in ``installer/logo/``."""

import re
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO_ROOT / "util"), str(REPO_ROOT / "installer")]

import brand_art  # noqa: E402  pylint: disable=wrong-import-position
import build_logo  # noqa: E402  pylint: disable=wrong-import-position

SIDEBAR = "installer/nsis/installer-sidebar.bmp"
#: Where an image is an icon by its place. A new file here must come from the
#: generator, or be named below with what it is instead of a logo.
ICON_GLOBS = (
    "docs/assets/*.ico",
    "docs/assets/logo/*",
    "installer/*.png",
    "installer/*.ico",
    "installer/*.icns",
    "installer/*.bmp",
    "plugins/*.png",
    "src/gaia/img/*",
    "src/gaia/apps/webui/assets/*",
    "src/gaia/apps/webui/public/*.png",
    "src/gaia/apps/webui/src/assets/*.png",
    "src/gaia/apps/mobile/*.png",
    "src/vscode/*.png",
)
NOT_THE_LOGO = {
    "installer/macos/dmg-background.png": "an empty backdrop",
    SIDEBAR: "the logo plus text; test_the_installer_sidebar_shows_the_logo",
    "src/gaia/apps/webui/src/assets/gaia-eyes.png": "the status animation",
}


def test_committed_icons_match_the_drawings():
    assert (
        build_logo.stale() == []
    ), "Run `python util/build_logo.py` and commit the result."


def test_a_changed_icon_is_reported(tmp_path):
    build_logo.write(tmp_path)
    assert build_logo.stale(tmp_path) == []
    for rel in ("src/gaia/img/gaia.png", "src/gaia/img/gaia.ico", build_logo.ICNS):
        Image.new("RGBA", (256, 256), "red").save(tmp_path / rel)
        assert build_logo.stale(tmp_path) == [rel]
        build_logo.write(tmp_path)
    (tmp_path / build_logo.TUI_ART).write_text("...\n", encoding="utf-8")
    assert build_logo.stale(tmp_path) == [build_logo.TUI_ART]


def test_no_stray_icon():
    out = subprocess.run(
        ["git", "ls-files", "--", *ICON_GLOBS],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    stray = set(out.split()) - set(build_logo.expected()) - set(NOT_THE_LOGO)
    assert not stray, (
        f"{sorted(stray)} did not come from util/build_logo.py. Add it there if it "
        "is the logo, or to NOT_THE_LOGO with what it is."
    )


def test_the_installer_sidebar_shows_the_logo():
    with Image.open(REPO_ROOT / SIDEBAR) as img:
        assert (img.size, img.mode) == ((164, 314), "RGB")
        art = brand_art.logo(128)
        shown = img.crop((18, 24, 146, 152))
    for x in range(128):
        for y in range(128):
            *colour, alpha = art.getpixel((x, y))
            if alpha:
                assert shown.getpixel((x, y)) == tuple(colour), (x, y)


@pytest.mark.parametrize("size", [192, 512])
def test_maskable_icons_stay_inside_the_safe_circle(size):
    """Android may crop a maskable icon to a circle 80% of its width."""
    path = f"src/gaia/apps/webui/public/icons/icon-maskable-{size}.png"
    with Image.open(REPO_ROOT / path) as img:
        far = max(
            (x + 0.5 - size / 2) ** 2 + (y + 0.5 - size / 2) ** 2
            for x in range(size)
            for y in range(size)
            if img.getpixel((x, y)) != build_logo.TILE
        )
    assert far**0.5 <= size * 0.4


def test_the_android_icon_stays_inside_the_safe_circle():
    """Android may crop an adaptive icon to a circle 66 of its 108 dp wide."""
    path = f"{build_logo.MOBILE}/assets/adaptive-icon-foreground.png"
    with Image.open(REPO_ROOT / path) as img:
        size = img.width
        far = max(
            (x + 0.5 - size / 2) ** 2 + (y + 0.5 - size / 2) ** 2
            for x in range(size)
            for y in range(size)
            if img.getpixel((x, y))[3]
        )
    assert far**0.5 <= size * 33 / 108


def test_the_terminal_app_uses_the_same_colours():
    theme = (REPO_ROOT / "tui/internal/ui/theme/theme.go").read_text(encoding="utf-8")
    used = set(re.findall(r'^\tLogo\w+\s*= logo\("(#\w{6})"\)', theme, re.MULTILINE))
    assert used == set(brand_art.LOGO_COLORS.values())


def test_a_size_no_drawing_fits_is_refused():
    with pytest.raises(ValueError, match="whole number"):
        brand_art.logo(100)
