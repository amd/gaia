# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""The GAIA logo and the pieces the installer artwork generators share.

The logo is drawn by hand in ``installer/logo/<size>.txt``, one letter per pixel.
``util/build_logo.py`` writes every icon in the repo from those drawings.
"""

from pathlib import Path

from PIL import Image

LOGO_DIR = Path(__file__).resolve().parent / "logo"
#: The sizes with their own drawing. Every other size is a whole multiple of one.
LOGO_GRIDS = (16, 24, 32, 64)
#: One letter per colour; "." is transparent. The TUI's theme.go mirrors these.
LOGO_COLORS = {
    "k": "#0A0D1C",  # outline
    "d": "#042436",  # visor
    "q": "#1E5254",  # visor reflection
    "t": "#067A86",  # eye glow
    "c": "#22DCE0",  # eye
    "w": "#FFFFFF",  # eye core
    "y": "#DEDC58",  # shell
    "h": "#FBFBE0",  # shell highlight
    "l": "#F2EE74",  # shell rim light
    "m": "#8FA048",  # shell shade
    "s": "#55692F",  # shell deep shade
    "x": "#55692F",  # shell dither
    "g": "#3A4658",  # ear
    "r": "#E2493F",  # ear ring and rivets
}
#: What stays solid when there is only one colour: the shell and the eyes.
LOGO_INK = frozenset("cwyhlmsxr")

BG_TOP = (8, 8, 13)  # --bg-sidebar #08080d
BG_BOTTOM = (14, 14, 22)  # --bg-primary #0e0e16


def logo_rows(grid: int) -> list[str]:
    """The hand-drawn logo at ``grid`` pixels, as rows of colour letters."""
    path = LOGO_DIR / f"{grid}.txt"
    rows = path.read_text(encoding="utf-8").split()
    unknown = set("".join(rows)) - set(LOGO_COLORS) - {"."}
    if len(rows) != grid or any(len(r) != grid for r in rows) or unknown:
        raise ValueError(
            f"{path} must be {grid} rows of {grid} letters from "
            f"{''.join(LOGO_COLORS)}. (unknown: {sorted(unknown)})"
        )
    return rows


def logo(size: int, *, grid: int | None = None, mono: bool = False) -> Image.Image:
    """The logo at ``size`` pixels, scaled from a drawing by a whole number.

    ``mono`` keeps only the shell and eyes, in black, for a one-colour icon.
    """
    if grid is None:
        fits = [n for n in LOGO_GRIDS if size % n == 0]
        if not fits:
            raise ValueError(f"no logo drawing scales to {size} px by a whole number")
        grid = max(fits)
    elif size % grid:
        raise ValueError(f"the {grid} px drawing does not scale to {size} px")
    img = Image.new("RGBA", (grid, grid))
    for y, row in enumerate(logo_rows(grid)):
        for x, letter in enumerate(row):
            if letter == "." or (mono and letter not in LOGO_INK):
                continue
            colour = "#000000" if mono else LOGO_COLORS[letter]
            img.putpixel((x, y), (*bytes.fromhex(colour[1:]), 255))
    return img.resize((size, size), Image.Resampling.NEAREST)


def vertical_gradient(width: int, height: int) -> Image.Image:
    """BG_TOP to BG_BOTTOM, top to bottom: restrained, like the Agent UI's sidebar-to-content edge."""
    img = Image.new("RGB", (width, height), BG_TOP)
    pixels = img.load()
    for y in range(height):
        t = y / (height - 1)
        row = tuple(round(BG_TOP[i] * (1 - t) + BG_BOTTOM[i] * t) for i in range(3))
        for x in range(width):
            pixels[x, y] = row
    return img
