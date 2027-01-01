#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Write every GAIA logo file from the drawings in ``installer/logo/``.

Usage::

    python util/build_logo.py            # write the files
    python util/build_logo.py --check    # exit 1 if a committed file differs

``--check`` compares decoded pixels, so another Pillow version's compression
never fails it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable, Dict, List

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "installer"))
from brand_art import (  # noqa: E402  pylint: disable=wrong-import-position
    LOGO_DIR,
    logo,
)

#: The Agent UI's dark canvas, behind icons a platform crops or flattens.
TILE = (0x20, 0x20, 0x1E)
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
#: The macOS slots Pillow writes, in real pixels.
ICNS_SIZES = (32, 64, 128, 256, 512, 1024)
#: Apple's icon template: an 824 px rounded square on a 1024 px canvas.
MAC_TILE = 824 / 1024
MAC_CORNER = 185 / 1024

WEBUI = "src/gaia/apps/webui"
MOBILE = "src/gaia/apps/mobile"
TUI_ART = "tui/internal/ui/brand/logo.txt"


def centred(size: int, art: Image.Image) -> Image.Image:
    img = Image.new("RGBA", (size, size))
    offset = (size - art.width) // 2
    img.paste(art, (offset, offset))
    return img


def on_tile(size: int, art_size: int) -> Image.Image:
    """The logo on a solid square, with no alpha channel."""
    img = Image.new("RGB", (size, size), TILE)
    art = logo(art_size)
    offset = (size - art_size) // 2
    img.paste(art, (offset, offset), art)
    return img


def mac_icon(size: int) -> Image.Image:
    """The logo on a rounded tile with Apple's margin around it."""
    scale = 8
    mask = Image.new("L", (size * scale, size * scale))
    side = round(size * MAC_TILE) * scale
    start = (size * scale - side) // 2
    ImageDraw.Draw(mask).rounded_rectangle(
        (start, start, start + side - 1, start + side - 1),
        radius=round(size * MAC_CORNER) * scale,
        fill=255,
    )
    img = Image.new("RGBA", (size, size), (*TILE, 0))
    img.putalpha(mask.resize((size, size), Image.Resampling.BOX))
    art_size = {32: 24, 64: 32, 128: 64, 256: 160, 512: 320, 1024: 640}[size]
    img.alpha_composite(centred(size, logo(art_size)))
    return img


def ico() -> List[Image.Image]:
    return [logo(size) for size in ICO_SIZES]


#: Every PNG, and what it shows.
PNGS: Dict[str, Callable[[], Image.Image]] = {
    # Link previews flatten transparency to black or white, so this one is solid.
    "docs/assets/logo/dark.png": lambda: on_tile(1024, 768),
    "installer/linux/gaia-agent-ui.png": lambda: logo(512),
    "installer/tui/linux/gaia-cli.png": lambda: logo(256),
    "plugins/gaia/.claude-plugin/icon.png": lambda: logo(512),
    "plugins/gaia-embed/.claude-plugin/icon.png": lambda: logo(512),
    "src/gaia/img/gaia.png": lambda: logo(512),
    f"{WEBUI}/assets/icon.png": lambda: logo(512),
    f"{WEBUI}/assets/launcher-icon.png": lambda: logo(256),
    f"{WEBUI}/assets/notification-icon.png": lambda: logo(256),
    f"{WEBUI}/assets/tray-icon-16.png": lambda: logo(16),
    f"{WEBUI}/assets/tray-icon-20.png": lambda: centred(20, logo(16)),
    f"{WEBUI}/assets/tray-icon-24.png": lambda: logo(24),
    f"{WEBUI}/assets/tray-icon.png": lambda: logo(32),
    f"{WEBUI}/assets/tray-icon@2x.png": lambda: logo(64),
    f"{WEBUI}/assets/tray-iconTemplate.png": lambda: logo(16, mono=True),
    f"{WEBUI}/assets/tray-iconTemplate@2x.png": lambda: logo(32, mono=True),
    f"{WEBUI}/public/favicon.png": lambda: logo(32),
    f"{WEBUI}/public/icons/apple-touch-icon.png": lambda: on_tile(180, 128),
    f"{WEBUI}/public/icons/icon-192.png": lambda: logo(192),
    f"{WEBUI}/public/icons/icon-512.png": lambda: logo(512),
    f"{WEBUI}/public/icons/icon-maskable-192.png": lambda: on_tile(192, 128),
    f"{WEBUI}/public/icons/icon-maskable-512.png": lambda: on_tile(512, 320),
    # Shown at 24 px in both apps; six times that is sharp at 1x, 2x and 3x.
    f"{WEBUI}/src/assets/gaia-robot.png": lambda: logo(144, grid=24),
    f"{MOBILE}/assets/icon.png": lambda: on_tile(1024, 768),
    # Android may crop an adaptive icon to its middle 66 of 108 dp.
    f"{MOBILE}/assets/adaptive-icon-foreground.png": lambda: centred(1024, logo(448)),
    # Shown 200 dp wide; Android's splash screen crops it to a 192 dp circle.
    f"{MOBILE}/assets/splash-logo.png": lambda: centred(1024, logo(768)),
}
ICOS = (
    "docs/assets/favicon.ico",
    "installer/nsis/icon.ico",
    "src/gaia/img/gaia.ico",
    f"{WEBUI}/assets/icon.ico",
)
ICNS = "installer/macos/icon.icns"


def expected() -> Dict[str, List[Image.Image]]:
    """Each logo file's images, smallest first."""
    out = {path: [draw()] for path, draw in PNGS.items()}
    out.update({path: ico() for path in ICOS})
    out[ICNS] = [mac_icon(size) for size in ICNS_SIZES]
    return out


def decoded(path: Path) -> List[Image.Image]:
    """The images a committed file holds, smallest first, one per pixel size."""
    with Image.open(path) as img:
        if img.format == "ICO":
            frames = [img.ico.getimage(s) for s in sorted(img.ico.sizes())]
        elif img.format == "ICNS":
            by_width = {w * scale: (w, h, scale) for w, h, scale in img.info["sizes"]}
            frames = [img.icns.getimage(by_width[w]) for w in sorted(by_width)]
        else:
            frames = [img]
        return [frame.copy() for frame in frames]


def same(a: List[Image.Image], b: List[Image.Image]) -> bool:
    return [(i.mode, i.size, i.tobytes()) for i in a] == [
        (i.mode, i.size, i.tobytes()) for i in b
    ]


def stale(root: Path = REPO_ROOT) -> List[str]:
    """The logo files that are missing or differ from the drawings."""
    out = [
        rel
        for rel, images in expected().items()
        if not (root / rel).is_file() or not same(decoded(root / rel), images)
    ]
    if (root / TUI_ART).read_text(encoding="utf-8") != tui_art():
        out.append(TUI_ART)
    return out


def tui_art() -> str:
    return (LOGO_DIR / "32.txt").read_text(encoding="utf-8")


def write(root: Path = REPO_ROOT) -> None:
    for rel, images in expected().items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        largest, rest = images[-1], images[:-1]
        if path.suffix == ".ico":
            sizes = [i.size for i in images]
            largest.save(path, sizes=sizes, append_images=rest)
        elif path.suffix == ".icns":
            largest.save(path, append_images=rest)
        else:
            largest.save(path, optimize=True)
    art = root / TUI_ART
    art.parent.mkdir(parents=True, exist_ok=True)
    art.write_text(tui_art(), encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="report stale files, write nothing"
    )
    if parser.parse_args().check:
        changed = stale()
        for rel in changed:
            print(f"{rel} is not the logo drawn in installer/logo/")
        return 1 if changed else 0
    write()
    print(f"wrote {len(expected()) + 1} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
