# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Enter one line in a freshly located blank Impress placeholder."""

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
    children = lists[0].FindAll(u.TreeScope_Children, ui.auto.CreateTrueCondition())
    number = pages[0]
    if (
        number > children.Length
        or children.GetElement(number - 1).CurrentName != f"Slide {number}"
    ):
        return None
    if (
        children.GetElement(children.Length - 1).CurrentName
        != f"Slide {children.Length}"
    ):
        return None
    return number, children.Length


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


def _empty_caret(image, point, height):
    """Require a single narrow insertion bar on blank paper at the click."""
    x, y = point
    if height < 8 or not (
        height < x < image.width - height and height < y < image.height - height
    ):
        return False
    half = height // 2
    patch = image.crop((x - height, y - half, x + height, y + half)).convert("L")
    # Ignore antialiasing, but reject glyphs, selection fills and box edges.
    dark = patch.point(lambda v: 255 if v < 110 else 0)
    bounds = dark.getbbox()
    if not bounds:
        return False
    left, top, right, bottom = bounds
    return (
        right - left <= max(2, height // 7)
        and abs((left + right) // 2 - height) <= height // 3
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
    if type(release) is not int or not ident.slide_placeholder:
        raise Refused("Could not verify the placeholder click. No text sent.")
    owner = provider._table.owner(hwnd)
    x, y = ident.centre()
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
        if _empty_caret(frame, (x - origin[0], y - origin[1]), height) and _editing(
            frame
        ):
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
        hit = visual.read(frame, origin, text, whole_line=True)
        check()
        if (
            hit
            and hit.rect[0] <= x <= hit.rect[2]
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
