# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A non-activating, click-through Windows target indicator for UI Automation."""

import ctypes
import threading
import time
from functools import lru_cache
from pathlib import Path

from gaia.computer.providers.windows.input_guard import last_input
from gaia.logger import get_logger

logger = get_logger(__name__)


def opacity(elapsed, remaining, animate):
    """120 ms ease-in/out, with an instant handoff when motion is disabled."""
    if min(elapsed, remaining) <= 0:
        return 0
    if not animate:
        return 255
    t = min(1, elapsed / 0.12, remaining / 0.12)
    return round(255 * t * t * (3 - 2 * t))


# Browser pane cursor-world.js, amd/gaia#9571 (3ea19546ea). All dimensions
# are logical pixels. The shadow margin is never part of the hotspot.
_MARGIN = 14
_WIDTH, _HEIGHT = 112, 80


def _placement(x, y, dpi):
    scale = dpi / 96
    return (x - round((_MARGIN + 4) * scale), y - round((_MARGIN + 3) * scale))


def _target_dpi(x, y):
    import win32api
    import win32con

    monitor = win32api.MonitorFromPoint((x, y), win32con.MONITOR_DEFAULTTONEAREST)
    horizontal, vertical = ctypes.c_uint(), ctypes.c_uint()
    if (
        ctypes.windll.shcore.GetDpiForMonitor(
            ctypes.c_void_p(int(monitor)),
            0,
            ctypes.byref(horizontal),
            ctypes.byref(vertical),
        )
        or not horizontal.value
    ):
        raise OSError("Windows did not report the target display's scale.")
    return horizontal.value


@lru_cache(maxsize=1)
def _artwork():
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    # Rasterize the browser arrow and pill just once, at 4x resolution.
    size = (_WIDTH * 4, _HEIGHT * 4)

    def pt(x, y):
        return (round((x + _MARGIN) * 4), round((y + _MARGIN) * 4))

    points = [
        pt(4.5, 3.2),
        pt(19.6, 10.9),
        pt(20, 11.5),
        pt(19.4, 12.3),
        pt(13.1, 13.8),
        pt(10.3, 19.9),
        pt(9.5, 20.35),
        pt(8.8, 19.8),
        pt(4, 4.1),
        pt(4, 3.35),
    ]
    arrow = Image.new("L", size)
    ImageDraw.Draw(arrow).polygon(points, fill=255)
    pill = pt(15, 21) + pt(86, 47)
    mask = Image.new("L", size)
    ImageDraw.Draw(mask).rounded_rectangle(pill, radius=52, fill=255)
    image = Image.new("RGBA", size)
    for shape, color, amount, dy in (
        (mask, (0, 0, 0, 112), 7, 5),
        (mask, (69, 200, 222, 40), 6, 0),
        (arrow, (0, 0, 0, 122), 4, 3),
        (arrow, (212, 180, 126, 158), 5, 0),
    ):
        layer = Image.new("RGBA", size, color)
        layer.putalpha(
            shape.filter(ImageFilter.GaussianBlur(amount * 4)).point(
                lambda a, strength=color[3]: a * strength // 255
            )
        )
        image.alpha_composite(layer, (0, dy * 4))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(
        pill, radius=52, fill=(18, 17, 15, 237), outline=(105, 87, 61, 240), width=4
    )
    font = ImageFont.truetype("seguisb.ttf", 46)
    draw.text(pt(46, 34), "GAIA", font=font, fill="#F5F2EB", anchor="lm")
    # Project each pixel onto the browser SVG's (4,3) -> (19,20) gradient.
    for y in range(12, 83):
        for x in range(14, 82):
            pos = (x + 4 * _MARGIN, y + 4 * _MARGIN)
            if arrow.getpixel(pos):
                t = max(0, min(1, ((x / 4 - 4) * 15 + (y / 4 - 3) * 17) / 514))
                if t < 0.55:
                    a, b, weight = (248, 210, 134), (229, 181, 103), t / 0.55
                else:
                    a, b, weight = (229, 181, 103), (200, 148, 70), (t - 0.55) / 0.45
                image.putpixel(
                    pos, tuple(round(i + (j - i) * weight) for i, j in zip(a, b))
                )
    draw.line(points + points[:2], fill="#FFF9EC", width=7, joint="curve")
    return image


@lru_cache(maxsize=1)
def _eyes():
    from PIL import Image

    sheet = Path(__file__).resolve().parents[3] / "apps/webui/src/assets/gaia-eyes.png"
    with Image.open(sheet) as source:
        return source.convert("RGBA").getchannel("A")


@lru_cache(maxsize=4)
def _base_image(dpi):
    from PIL import Image

    return _artwork().resize(
        (round(_WIDTH * dpi / 96), round(_HEIGHT * dpi / 96)), Image.Resampling.LANCZOS
    )


def _frame(dpi, index):
    from PIL import Image

    image = _base_image(dpi).copy()
    x, y = (index % 48) * 16, (index // 48) * 16
    side = round(16 * dpi / 96)
    mask = (
        _eyes()
        .crop((x, y, x + 16, y + 16))
        .resize((side, side), Image.Resampling.NEAREST)
    )
    left, top = round((_MARGIN + 23) * dpi / 96), round((_MARGIN + 26) * dpi / 96)
    image.paste("#45C8DE", (left, top, left + side, top + side), mask)
    return image


def _bitmap(dpi, index):
    image = _frame(dpi, index)
    data = image.convert("RGBa").tobytes("raw", "BGRa")
    create = ctypes.windll.gdi32.CreateBitmap
    create.restype = ctypes.c_void_p
    handle = create(image.width, image.height, 1, 32, data)
    if not handle:
        raise OSError("Could not create the GAIA pointer bitmap")
    return handle


class _Transition:
    """Fade from the last displayed frame if input arrives mid-entrance."""

    def __init__(self, start, animate, duration=0.65):
        self.start = start
        self.end = start + duration
        self.animate = animate
        self.interrupted = None
        self.level = 0

    def frame(self, now, active):
        remaining = self.end - now
        if remaining <= 0:
            return None
        if active and self.interrupted is None:
            self.interrupted = now
        if self.interrupted is not None:
            if not self.animate or not self.level:
                return None
            tail = self.interrupted + 0.12 - now
            return (
                min(
                    opacity(1, remaining, True),
                    round(self.level * opacity(1, tail, True) / 255),
                )
                or None
            )
        self.level = opacity(now - self.start, remaining, self.animate)
        return self.level


class TargetPointer:
    """One overlay worker per provider. Only the latest verified target matters."""

    def __init__(self):
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._target = None
        self._thread = None

    def show(self, x, y, marker, *, duration=0.65):
        self._target = (x, y, marker, time.monotonic(), duration)
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="gaia-pointer"
            )
            self._thread.start()
        self._wake.set()

    def close(self):
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(1)

    def _run(self):
        try:
            self._render()
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("GAIA could not draw the desktop pointer")

    def _render(self):
        import win32con as con
        import win32gui as gui

        user = ctypes.windll.user32
        user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        motion = ctypes.c_int()
        user.SystemParametersInfoW(0x1042, 0, ctypes.byref(motion), 0)
        style = (
            con.WS_EX_LAYERED
            | con.WS_EX_TRANSPARENT
            | con.WS_EX_TOOLWINDOW
            | con.WS_EX_TOPMOST
            | 0x08000000
        )
        hwnd = gui.CreateWindowEx(
            style, "STATIC", "", con.WS_POPUP, 0, 0, 1, 1, 0, 0, 0, None
        )
        dc = bitmap = old = None
        try:
            dc = gui.CreateCompatibleDC(0)
            index = None
            while not self._stop.is_set():
                self._wake.wait()
                self._wake.clear()
                if self._stop.is_set():
                    break
                x, y, marker, start, duration = self._target
                dpi = _target_dpi(x, y)
                position = _placement(x, y, dpi)
                dimensions = _base_image(dpi).size
                transition = _Transition(start, motion.value, duration)
                while not self._wake.is_set():
                    gui.PumpWaitingMessages()
                    fade = transition.frame(time.monotonic(), last_input()[0] != marker)
                    if fade is None:
                        gui.ShowWindow(hwnd, con.SW_HIDE)
                        break
                    frame = 624 + (
                        int((time.monotonic() - start) * 40) % 76
                        if motion.value
                        else 20
                    )
                    if (dpi, frame) != index:
                        next_bitmap = _bitmap(dpi, frame)
                        try:
                            previous = gui.SelectObject(dc, next_bitmap)
                        except Exception:
                            gui.DeleteObject(next_bitmap)
                            raise
                        if bitmap is None:
                            old = previous
                        else:
                            gui.DeleteObject(bitmap)
                        bitmap, index = next_bitmap, (dpi, frame)
                    gui.UpdateLayeredWindow(
                        hwnd,
                        0,
                        position,
                        dimensions,
                        dc,
                        (0, 0),
                        0,
                        (0, 0, fade, 1),
                        2,
                    )
                    gui.ShowWindow(hwnd, con.SW_SHOWNOACTIVATE)
                    self._wake.wait(0.016)
        finally:
            gui.DestroyWindow(hwnd)
            if old:
                gui.SelectObject(dc, old)
            if bitmap:
                gui.DeleteObject(bitmap)
            if dc:
                gui.DeleteDC(dc)
