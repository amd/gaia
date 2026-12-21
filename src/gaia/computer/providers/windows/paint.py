# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Paint's visible canvas. Keep pixels local and confirm a shape before reporting it."""

import math
import re
import time
from dataclasses import replace

from gaia.computer.errors import NotConfirmed, Refused
from gaia.computer.providers.windows import gestures, visual


def visible_canvas(ui, hwnd):
    condition = ui.auto.CreatePropertyCondition(
        ui.U.UIA_AutomationIdPropertyId, "image"
    )
    matches = ui.auto.ElementFromHandle(hwnd).FindAllBuildCache(4, condition, ui.req)
    if matches.Length != 1:
        raise Refused("Cannot identify one Paint canvas.")
    element = matches.GetElement(0)
    item, state = ui.read(element)
    if (
        item.control_type != 50026
        or item.class_name != "NamedContainerAutomationPeer"
        or not item.runtime_id
        or state.get("offscreen") is not False
        or state.get("enabled") is not True
    ):
        raise Refused("Cannot identify one visible Paint canvas.")
    return element, item, state


def locate(ui, hwnd):
    element, item, state = visible_canvas(ui, hwnd)
    if item.name not in ("Using Rectangle tool on Canvas", "Using Oval tool on Canvas"):
        raise Refused("Select the Rectangle or Oval tool in Paint before drawing.")
    return element, replace(item, canvas=True), state


def endpoints(value, bounds):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{1,2},[0-9]{1,2} [0-9]{1,2},[0-9]{1,2}", value
    ):
        raise Refused("Use two canvas percentage pairs, for example 25,25 75,75.")
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top

    def point(pair):
        x, y = map(int, pair.split(","))
        px, py = round(width * x / 100), round(height * y / 100)
        if min(px, py, width - px, height - py) < 12:
            raise Refused("Leave space around the edges of the visible canvas.")
        return px, py

    first, last = value.split()
    points = [point(first), point(last)]
    if any(abs(a - b) < 40 for a, b in zip(*points)):
        raise Refused("Choose a larger shape so that its outline can be verified.")
    return points


def _outline_kind(mask, touches):
    """Match the full stroke, including the empty interior, against a template."""
    from PIL import Image, ImageChops, ImageDraw

    w, h = mask.size
    if min(w, h) < 36:
        return None
    # Estimate pen width on the two center lines. A clipped corner
    # contributes one crossing per axis instead of two.
    horizontal, vertical = touches
    x = mask.crop((0, h // 2, w, h // 2 + 1)).histogram()[255]
    y = mask.crop((w // 2, 0, w // 2 + 1, h)).histogram()[255]
    width = round((x + y) / (4 - bool(horizontal) - bool(vertical)))
    if not 1 <= width <= min(24, min(w, h) // 5):
        return None
    for kind in ("rectangle", "ellipse"):
        template = Image.new("L", mask.size)
        draw = ImageDraw.Draw(template)
        if horizontal or vertical:
            # Extending a straight edge is valid only for a rectangle.
            if kind != "rectangle":
                continue
            box = (
                -width if horizontal < 0 else 0,
                -width if vertical < 0 else 0,
                w - 1 + (width if horizontal > 0 else 0),
                h - 1 + (width if vertical > 0 else 0),
            )
            draw.rectangle(box, outline=255, width=width)
        else:
            getattr(draw, kind)((0, 0, w - 1, h - 1), outline=255, width=width)
        difference = ImageChops.difference(mask, template).histogram()[255]
        tolerance = 0.04 if kind == "rectangle" else 0.24
        if difference <= tolerance * template.histogram()[255]:
            return "partial rectangle" if horizontal or vertical else kind
    return None


def outline_description(frame, question):
    """Count isolated monochrome outlines only when every mark is explained."""
    from PIL import Image, ImageChops, ImageDraw

    if not isinstance(frame, Image.Image) or frame.width * frame.height > 4_000_000:
        return None
    if not re.search(r"\b(canvas|drawing|picture)\b", question, re.IGNORECASE):
        return None
    if not re.search(
        r"\b(what(?:'s| is| shapes)|describe|how many shapes)\b",
        question,
        re.IGNORECASE,
    ):
        return None
    if re.search(
        r"\b(colou?rs?|background|size|where|position|left|right|above|below|"
        r"selected|tool|text|top|bottom|larger|smaller|width|height|zoom|"
        r"dimensions|pixels?|center|centre|behind|inside|outside|written|says?|font|read|meaning|icon|button|pattern|direction|distance)\b",
        question,
        re.IGNORECASE,
    ):
        return None
    # Bound flood fill cost even on large or photographic canvases.
    if frame.mode in ("RGB", "RGBA"):
        red, green, blue = frame.convert("RGB").split()
        if (
            ImageChops.difference(red, green).getbbox()
            or ImageChops.difference(red, blue).getbbox()
        ):
            return None
    gray = frame.convert("L")
    histogram = gray.histogram()
    ink = sum(histogram[:128])
    if not 0 < ink <= 60000 or sum(histogram[128:245]) > ink // 3:
        return None
    # Horizontal expansion connects diagonal one-pixel strokes for PIL's
    # four-connected flood fill. Measure only original pixels below.
    original = gray.point(lambda v: 255 if v < 128 else 0)
    shifted = ImageChops.offset(original, 1, 0)
    shifted.paste(0, (0, 0, 1, frame.height))
    remaining = ImageChops.lighter(original, shifted)
    shapes = []
    while bounds := remaining.getbbox():
        if len(shapes) == 12:
            return None
        top = bounds[1]
        row = remaining.crop((0, top, frame.width, top + 1))
        seed = (row.getbbox()[0], top)
        ImageDraw.floodfill(remaining, seed, 128)
        region = remaining.point(lambda v: 255 if v == 128 else 0)
        component = ImageChops.darker(original, region)
        l, t, r, b = component.getbbox()
        if (l == 0 and r == frame.width) or (t == 0 and b == frame.height):
            return None
        edges = ((r == frame.width) - (l == 0), (b == frame.height) - (t == 0))
        kind = _outline_kind(component.crop((l, t, r, b)), edges)
        if not kind:
            return None
        shapes.append(kind)
        remaining.paste(0, mask=region)
    counts = []
    for kind in ("ellipse", "rectangle", "partial rectangle"):
        n = shapes.count(kind)
        if n:
            counts.append(f"{n} {kind}" + ("s" if n > 1 else ""))
    return "I see " + ", ".join(counts) + " on the visible canvas."


def verified(before, after, start, end, oval):
    """Require a new outline in all four quadrants, not just a changed frame."""
    from PIL import ImageChops

    if before.size != after.size:
        return False
    x1, x2 = sorted((start[0], end[0]))
    y1, y2 = sorted((start[1], end[1]))
    diff = ImageChops.difference(before.convert("RGB"), after.convert("RGB"))
    mask = diff.convert("L").point(lambda v: 255 if v >= 24 else 0)
    # WinUI draws a rotation handle above the selected shape. It isn't
    # part of the outline and may extend about 36 physical pixels at 100%.
    mid = (x1 + x2) // 2
    mask.paste(0, (mid - 26, max(0, y1 - 72), mid + 27, y1 - 9))
    if any(
        mask.crop(box).getbbox()
        for box in (
            (0, 0, mask.width, y1 - 10),
            (0, y2 + 11, mask.width, mask.height),
            (0, 0, x1 - 10, mask.height),
            (x2 + 11, 0, mask.width, mask.height),
        )
    ):
        return False

    def hit(x, y):
        x, y = round(x), round(y)
        return bool(mask.crop((x - 4, y - 4, x + 5, y + 5)).getbbox())

    # The dotted selection frame around an oval is itself rectangular.
    # Reject it as proof of a rectangle if a second, curved outline is inside.
    if not oval:
        interior = mask.crop((x1 + 10, y1 + 10, x2 - 9, y2 - 9))
        changed = interior.histogram()[255]
        if 0 < changed < 0.90 * interior.width * interior.height:
            return False

    for side in range(4):
        hits = 0
        for i in range(16):
            t = (i + 0.5) / 16
            if oval:
                angle = (side + t) * math.pi / 2
                u, v = (1 + math.cos(angle)) / 2, (1 + math.sin(angle)) / 2
            else:
                u, v = ((t, 0), (1, t), (t, 1), (0, t))[side]
            hits += hit(x1 + u * (x2 - x1), y1 + v * (y2 - y1))
        if hits < 13:
            return False
    return True


def draw(provider, hwnd, ident, value):
    guard = provider.input_guard
    win = provider.win
    if not guard or not win.ensure_dpi_aware():
        raise Refused("Drawing requires an interactive DPI-aware desktop.")
    check = guard.begin()
    if not provider.focus_window(hwnd, check):
        raise Refused("Paint must be in front to draw.")

    def current():
        provider._check_window(hwnd)
        if provider._require_visible(hwnd) != "mspaint":
            raise Refused("The Paint window changed.")
        fresh = provider._com(lambda ui: locate(ui, hwnd)[1])
        if (fresh.runtime_id, fresh.name) != (ident.runtime_id, ident.name):
            raise Refused("The canvas or tool changed. Inspect Paint again.")
        return fresh.rect

    bounds = current()
    start, end = endpoints(value, bounds)

    def window():
        rect = win.wt.RECT()
        if not win.user32.GetWindowRect(hwnd, win.ctypes.byref(rect)):
            raise Refused("Paint window unavailable.")
        return rect.left, rect.top, rect.right, rect.bottom

    frame = window()

    def surface():
        if window() != frame:
            raise Refused("Paint moved. Check the drawing before continuing.")
        return bounds

    def crop():
        image, (x, y) = visual.capture(hwnd)
        l, t, r, b = bounds
        if not (x <= l < r <= x + image.width and y <= t < b <= y + image.height):
            raise Refused("Paint canvas outside the captured window.")
        return image.crop((l - x, t - y, r - x, b - y))

    before = crop()
    if current() != bounds:
        raise Refused("Paint layout changed. Inspect the canvas again.")
    check()
    gestures.drag(win, hwnd, surface, start, end, guard, check=check)
    oval = ident.name == "Using Oval tool on Canvas"
    for delay in (0.10, 0.22):
        time.sleep(delay)
        if current() != bounds or win.foreground() != hwnd:
            break
        surface()
        if verified(before, crop(), start, end, oval):
            return {
                "confirmed": True,
                "shape": "Oval" if oval else "Rectangle",
                "detail": "Verified the new outline in Paint pixels. Do not repeat the drag.",
            }
    raise NotConfirmed("Paint canvas", "drag", ident.name, "no matching outline")
