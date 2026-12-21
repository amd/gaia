# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Check Impress slide position and enter text in blank placeholders."""

import re
import time

from gaia.computer.errors import NotConfirmed, Refused
from gaia.computer.providers.windows import visual


def position(ui, hwnd):
    """Cross-check the active page against the thumbnail pane in Normal view."""
    u = ui.U
    root = ui.auto.ElementFromHandle(hwnd)
    panes = root.FindAll(
        u.TreeScope_Descendants,
        ui.auto.CreatePropertyCondition(
            u.UIA_ControlTypePropertyId, u.UIA_CustomControlTypeId
        ),
    )
    pages, lists = [], []
    for i in range(panes.Length):
        pane = panes.GetElement(i)
        name = pane.CurrentName or ""
        match = re.fullmatch(r"PageShape: Slide ([1-9][0-9]*)", name)
        if match and not pane.CurrentIsOffscreen:
            pages.append(int(match[1]))
        if name == "Slides View" and not pane.CurrentIsOffscreen:
            lists.append(pane)
    if len(pages) != 1 or len(lists) != 1:
        return None
    # The pane virtualizes thumbnails in both directions. Its length is
    # not the deck size, even when the first slide is still visible.
    children = lists[0].FindAll(u.TreeScope_Children, ui.auto.CreateTrueCondition())
    number = pages[0]
    if not children.Length:
        return None
    first = re.fullmatch(
        r"Slide ([1-9][0-9]*)", children.GetElement(0).CurrentName or ""
    )
    if not first:
        return None
    start = int(first[1])
    last = start + children.Length - 1
    if (
        not start <= number <= last
        or children.GetElement(number - start).CurrentName != f"Slide {number}"
        or children.GetElement(children.Length - 1).CurrentName != f"Slide {last}"
    ):
        return None
    # Impress may leave the previous slide count painted indefinitely
    # after Invoke. A selected last thumbnail and a scrollbar at its lower
    # limit give independent evidence without waiting on the stale label.
    if number == last and at_end(
        ui, root, hwnd, lists[0], children.GetElement(children.Length - 1)
    ):
        return number, last
    bars = root.FindAll(
        u.TreeScope_Descendants,
        ui.auto.CreatePropertyCondition(
            u.UIA_ControlTypePropertyId, u.UIA_StatusBarControlTypeId
        ),
    )
    if bars.Length != 1 or bars.GetElement(0).CurrentIsOffscreen:
        return None
    rect = bars.GetElement(0).CurrentBoundingRectangle
    return read_counter(
        hwnd, number, last, (rect.left, rect.top, rect.right, rect.bottom)
    )


def at_end(ui, root, hwnd, view, thumbnail):
    u = ui.U
    state = thumbnail.GetCurrentPropertyValue(u.UIA_LegacyIAccessibleStatePropertyId)
    if not isinstance(state, int) or not state & 2:  # STATE_SYSTEM_SELECTED
        return False
    pane = view.CurrentBoundingRectangle
    tile = thumbnail.CurrentBoundingRectangle
    if not pane.top <= tile.top < tile.bottom <= pane.bottom:
        return False
    scrollbars = root.FindAll(
        u.TreeScope_Descendants,
        ui.auto.CreatePropertyCondition(
            u.UIA_ControlTypePropertyId, u.UIA_ScrollBarControlTypeId
        ),
    )
    for index in range(scrollbars.Length):
        bar = scrollbars.GetElement(index)
        rect = bar.CurrentBoundingRectangle
        width = rect.right - rect.left
        if (
            bar.CurrentIsOffscreen
            or not 8 <= width <= 64
            or (rect.left, rect.top, rect.bottom) != (pane.right, pane.top, pane.bottom)
            or pane.bottom - tile.bottom > width
        ):
            continue
        frame, (x, y) = visual.capture(hwnd)
        if not (
            x <= rect.left < rect.right <= x + frame.width
            and y <= rect.top < rect.bottom <= y + frame.height
        ):
            return False
        return thumb_at_bottom(
            frame.crop((rect.left - x, rect.top - y, rect.right - x, rect.bottom - y))
        )
    return False


def thumb_at_bottom(strip):
    """Impress reserves one square at each end of the narrow scroll track."""
    width, height = strip.size
    if height < 5 * width:
        return False
    gray = strip.convert("L")
    center = width // 2
    # Sample a thin, contiguous thumb against the adjacent track. A flat
    # or fully highlighted track is not evidence of the scroll position.
    pixels = gray.load()
    active = [
        abs(pixels[center, y] - pixels[width // 4, y]) >= 45 for y in range(height)
    ]
    if not any(active):
        return False
    start = active.index(True)
    stop = height - active[::-1].index(True)
    return (
        start >= width
        and stop - start >= width
        and abs(height - stop - width) <= 1
        and all(active[start:stop])
    )


def read_counter(hwnd, number, last, bounds):
    """Read only the status bar. Never trust slide-like text on the canvas."""
    frame, (x, y) = visual.capture(hwnd)
    left, top, right, bottom = bounds
    if not (
        x <= left < right <= x + frame.width and y <= top < bottom <= y + frame.height
    ):
        return None
    # Include a few pixels of padding around the small status font.
    strip = frame.crop(
        (
            left - x,
            max(0, top - y - 6),
            min(right - x, left - x + 10 * (bottom - top)),
            min(frame.height, bottom - y + 2),
        )
    )
    # Magnify the small status font before the normal OCR pass.
    lines, _ = visual._lines(strip.resize((2 * strip.width, 2 * strip.height)))
    counts = []
    for line in lines:
        text = " ".join(word for word, _ in line)
        match = re.match(
            r"^Slide\s+([1-9Iil][0-9Iil]{0,6})\s*of\s*([1-9Iil][0-9Iil]{0,6})(?:\s|$)",
            text,
        )
        if match:
            # OCR often sees the narrow digit one as a vertical letter.
            current, total = (
                int(v.translate(str.maketrans("Iil", "111"))) for v in match.groups()
            )
            if current != number or total < last:
                return None
            counts.append(total)
    return (number, counts[0]) if len(counts) == 1 else None


def confirm_insert(previous, read):
    """Never repeat the edit. The page and thumbnails can update separately."""
    number, total = previous
    for delay in (0, 0.04, 0.08, 0.16, 0.24, 0.32):
        if delay:
            time.sleep(delay)
        if read() == (number + 1, total + 1):
            return {
                "confirmed": True,
                "now": f"Slide {number+1} of {total+1}",
                "previous_total": total,
                "slide_number": number + 1,
                "slide_total": total + 1,
            }
    raise NotConfirmed(
        "control", "press", "New Slide", "slide count or position not verified"
    )


def bullet_field(ui, hwnd, label):
    """Only promote the prompt at the top left of an Impress body shape."""
    u = ui.U
    root = ui.auto.ElementFromHandle(hwnd)
    shapes = root.FindAll(
        u.TreeScope_Descendants,
        ui.auto.CreatePropertyCondition(
            u.UIA_ControlTypePropertyId, u.UIA_CustomControlTypeId
        ),
    )
    left, top, right, bottom = label.rect
    height = bottom - top
    matches = 0
    for i in range(shapes.Length):
        shape = shapes.GetElement(i)
        if (
            shape.CurrentName or ""
        ).strip() != "PresentationOutliner" or shape.CurrentIsOffscreen:
            continue
        box = shape.CurrentBoundingRectangle
        if (
            height <= left - box.left <= 2 * height
            and 0 <= top - box.top <= height
            and right <= box.right
            and bottom <= box.bottom
        ):
            matches += 1
    return matches == 1


def bullet_line(frame, origin, rect, text):
    """Read the line without the bullet glyph or neighboring lines."""
    left, top, _, bottom = rect
    x, y = origin
    h = bottom - top
    a, b = max(0, left - x - h // 3), max(0, top - y - h // 2)
    crop = frame.crop((a, b, frame.width, min(frame.height, bottom - y + h // 2)))
    return visual.read(crop, (x + a, y + b), text, whole_line=True)


def _empty_caret(image, point, height, *, bullet=False):
    """Require a single narrow insertion bar on blank paper at the click."""
    x, y = point
    if height < 8 or not (
        height < x < image.width - height and height < y < image.height - height
    ):
        return False
    half = height // 2
    # Exclude the dot to the left, keeping the full trailing glyph check.
    margin = half if bullet else height
    patch = image.crop((x - margin, y - half, x + height, y + half)).convert("L")
    # Ignore antialiasing, but reject glyphs, selection fills and box edges.
    dark = patch.point(lambda v: 255 if v < 110 else 0)
    bounds = dark.getbbox()
    if not bounds:
        return False
    left, top, right, bottom = bounds
    return (
        right - left <= max(2, height // 7)
        and abs((left + right) // 2 - margin) <= height // 3
        and top == 0
        and bottom == patch.height
        and dark.histogram()[255] >= patch.height
    )


def _editing(frame):
    # The Windows accessibility focus is SALFRAME even in text edit mode.
    # Impress exposes the editing state in its status bar instead.
    strip = frame.crop((0, max(0, frame.height - 36), frame.width, frame.height))
    return any(
        line and line[0][0].casefold() == "textedit:"
        for line in visual._lines(strip)[0]
    )


def enter_text(provider, hwnd, ident, release, text):
    win = provider.win
    if (
        not isinstance(release, int)
        or isinstance(release, bool)
        or not ident.slide_placeholder
    ):
        raise Refused("Could not verify the placeholder click. No text sent.")
    owner = provider._table.owner(hwnd)
    x, y = ident.centre()
    if ident.slide_bullet:
        x = ident.rect[0]
    height = ident.rect[3] - ident.rect[1]

    def after_click():
        provider.input_guard.check_since(release)

    watch = after_click

    def check():
        watch()
        if (
            win.foreground() != hwnd
            or provider._require_visible(hwnd) != "simpress"
            or owner != (win.pid(hwnd), win.class_name(hwnd))
            or win.window_frame(hwnd) != ident.visual_frame
        ):
            raise Refused("The presentation changed during text entry.")

    for delay in (0.10, 0.16, 0.20, 0.24, 0.28):
        time.sleep(delay)
        check()
        frame, origin = visual.capture(hwnd)
        if (*origin, *frame.size) != ident.visual_frame:
            raise Refused("The slide moved. No text sent.")
        if _empty_caret(
            frame, (x - origin[0], y - origin[1]), height, bullet=ident.slide_bullet
        ) and _editing(frame):
            break
    else:
        raise Refused("No insertion point in the blank placeholder. No text sent.")

    win.type_query(hwnd, check, text)
    watch = provider.input_guard.watch()
    # A stationary insertion bar can look like a trailing I in captured
    # frames. Leave edit mode once, only while the editor still owns input.
    time.sleep(0.16)
    check()
    frame, origin = visual.capture(hwnd)
    if (*origin, *frame.size) == ident.visual_frame and _editing(frame):
        win.dismiss(hwnd, check)
        watch = provider.input_guard.watch()
    for delay in (0.16, 0.24, 0.36):
        time.sleep(delay)
        check()
        frame, origin = visual.capture(hwnd)
        if (*origin, *frame.size) != ident.visual_frame:
            break
        hit = (
            bullet_line(frame, origin, ident.rect, text)
            if ident.slide_bullet
            else visual.read(frame, origin, text, whole_line=True)
        )
        check()
        if (
            hit
            and (
                abs(hit.rect[0] - x) <= height // 2
                if ident.slide_bullet
                else hit.rect[0] <= x <= hit.rect[2]
            )
            and hit.rect[1] <= y <= hit.rect[3]
            and win.foreground() == hwnd
        ):
            if hit.text == text:
                return {"confirmed": True, "detail": "Verified the text on the slide."}
            # Impress can capitalize the first word after a space is typed.
            # Do not fold acronyms or accept any other change to the line.
            if (
                text[:1].isascii()
                and text[:1].islower()
                and hit.text == text[0].upper() + text[1:]
            ):
                return {
                    "confirmed": True,
                    "initial_capitalized": True,
                    "detail": "The slide shows the text with a capital first letter.",
                }
    raise NotConfirmed(
        "control", "type", "slide text", "Check the slide before typing again."
    )
