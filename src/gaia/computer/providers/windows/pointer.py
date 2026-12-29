# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A non-activating, click-through Windows target indicator for UI Automation."""

import ctypes
import math
import threading
import time
from functools import lru_cache
from pathlib import Path

from gaia.computer.providers.windows.input_guard import last_input
from gaia.logger import get_logger

logger = get_logger(__name__)


def opacity(elapsed, remaining, animate, ramp=0.12):
    """120 ms ease-in/out, with an instant handoff when motion is disabled."""
    if min(elapsed, remaining) <= 0:
        return 0
    if not animate:
        return 255
    t = min(1, elapsed / ramp, remaining / ramp)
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


@lru_cache(maxsize=3)
def _artwork(label="GAIA", *, tip_only=False):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    # Rasterize the browser arrow and pill just once, at 4x resolution.
    font = ImageFont.truetype("seguisb.ttf", 46)
    extra = max(0, math.ceil((font.getlength(label) - font.getlength("GAIA")) / 4))
    size = ((_WIDTH + extra) * 4, _HEIGHT * 4)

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
    pill = pt(15, 21) + pt(86 + extra, 47)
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
    if not tip_only:
        draw.rounded_rectangle(
            pill, radius=52, fill=(18, 17, 15, 237), outline=(105, 87, 61, 240), width=4
        )
        draw.text(pt(46, 34), label, font=font, fill="#F5F2EB", anchor="lm")
        return image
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
def _base_image(dpi, label="GAIA"):
    from PIL import Image

    art = _artwork(label)
    return art.resize(
        (round(art.width * dpi / 384), round(_HEIGHT * dpi / 96)),
        Image.Resampling.LANCZOS,
    )


def _frame(dpi, index, label="GAIA"):
    from PIL import Image

    image = _base_image(dpi, label).copy()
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


def _glide(origin, destination, elapsed):
    """Minimum-jerk motion with zero velocity and acceleration at each end."""
    seconds = min(0.32, 0.12 + math.dist(origin, destination) / 7000)
    u = max(0.0, min(1.0, elapsed / seconds))
    blend = u**3 * (10 + u * (6 * u - 15))
    return tuple(round(a + (b - a) * blend) for a, b in zip(origin, destination))


_ORB_PAD = 34


@lru_cache(maxsize=3)
def _sunrise(dpi):
    """A soft amber wash with no disc, rim or bright central hotspot."""
    from PIL import Image, ImageFilter

    radius = round(49 * dpi / 96)
    side = 2 * radius + 1
    mask = Image.new("L", (side, side))
    falloff = [math.exp(-4.8 * ((x - radius) / radius) ** 2) for x in range(side)]
    mask.putdata([round(60 * a * b) for a in falloff for b in falloff])
    image = Image.new("RGBA", mask.size, (249, 158, 90))
    image.putalpha(mask.filter(ImageFilter.GaussianBlur(max(1, radius / 12))))
    return image


@lru_cache(maxsize=1)
def _tip():
    # 44 logical pixels with the arrow tip at (12, 12), rasterized at 4x.
    return _artwork(tip_only=True).crop((24, 20, 200, 196))


@lru_cache(maxsize=16)
def _scaled_tip(size):
    from PIL import Image

    return _tip().resize((size, size), Image.Resampling.LANCZOS)


def _pointer_size(dpi, label):
    pad = round(_ORB_PAD * dpi / 96)
    width, height = _base_image(dpi, label).size
    return width + pad, height + pad


def _pointer_image(dpi, frame, pulse, label="GAIA"):
    from PIL import Image

    pad = round(_ORB_PAD * dpi / 96)
    image = Image.new("RGBA", _pointer_size(dpi, label))
    x, y = _placement(0, 0, dpi)
    glow = _sunrise(dpi)
    amount = 0.0
    if pulse is not None:
        # A quiet swell, without a ring or an abrupt change of colour.
        amount = math.sin(math.pi * pulse) ** 2
        glow = glow.copy()
        glow.putalpha(
            glow.getchannel("A").point(lambda a: round(a * (1 + 1.1 * amount)))
        )
        span = round(glow.width * (1 + 0.24 * amount))
        glow = glow.resize((span, span), Image.Resampling.BILINEAR)
    image.alpha_composite(glow, (pad - x - glow.width // 2, pad - y - glow.height // 2))
    image.alpha_composite(_frame(dpi, frame, label), (pad, pad))
    # Scale about the hotspot, independently of the label and animated eyes.
    size = round(44 * dpi / 96 * (1 - 0.22 * amount))
    offset = round(size * 12 / 44)
    image.alpha_composite(_scaled_tip(size), (pad - x - offset, pad - y - offset))
    return image


def _image_bitmap(image):
    data = image.convert("RGBa").tobytes("raw", "BGRa")
    create = ctypes.windll.gdi32.CreateBitmap
    create.restype = ctypes.c_void_p
    handle = create(image.width, image.height, 1, 32, data)
    if not handle:
        raise OSError("Could not create the GAIA pointer bitmap")
    return handle


class _Transition:
    """Fade from the last displayed frame if input arrives mid-entrance."""

    def __init__(self, start, animate, duration=0.65, ramp=0.12):
        self.ramp = ramp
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
        self.level = opacity(now - self.start, remaining, self.animate, self.ramp)
        return self.level


class TargetPointer:
    """One overlay worker per provider. Only the latest verified target matters."""

    def __init__(self):
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._target = None
        self._thread = None
        self._pulse = None

    def show(self, x, y, marker, *, duration=1.35, label="GAIA"):
        arrived = threading.Event()
        self._target = (x, y, marker, time.monotonic(), duration, label, arrived)
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._run, daemon=True, name="gaia-pointer"
            )
            self._thread.start()
        self._wake.set()
        return arrived

    def pulse(self, marker):
        """Called after dispatch, never during hit testing or a denied action."""
        self._pulse = (self._target, marker, time.monotonic())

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
        import win32api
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
            previous_point = None
            previous_marker = None
            while not self._stop.is_set():
                self._wake.wait()
                self._wake.clear()
                if self._stop.is_set():
                    break
                target = self._target
                x, y, marker, start, duration, label, arrived = target
                dpi = _target_dpi(x, y)
                pad = round(_ORB_PAD * dpi / 96)
                dimensions = _pointer_size(dpi, label)
                origin = (
                    previous_point
                    if previous_marker == marker
                    else win32api.GetCursorPos()
                )
                destination = (x, y)
                if not motion.value:
                    origin = destination
                transition = _Transition(start, motion.value, duration)
                while not self._wake.is_set():
                    gui.PumpWaitingMessages()
                    now = time.monotonic()
                    pulse = None
                    signal = self._pulse
                    if signal and signal[0] is target:
                        marker = signal[1]
                        age = now - signal[2]
                        if motion.value and 0 <= age < 0.32:
                            pulse = age / 0.32
                    fade = transition.frame(now, last_input()[0] != marker)
                    if fade is None:
                        gui.ShowWindow(hwnd, con.SW_HIDE)
                        break
                    if transition.interrupted is None:
                        previous_point = _glide(origin, destination, now - start)
                        previous_marker = marker
                    left, top = _placement(*previous_point, dpi)
                    position = (left - pad, top - pad)
                    frame = 624 + (
                        int((time.monotonic() - start) * 40) % 76
                        if motion.value
                        else 20
                    )
                    if (dpi, frame, pulse, label) != index:
                        next_bitmap = _image_bitmap(
                            _pointer_image(dpi, frame, pulse, label)
                        )
                        try:
                            previous = gui.SelectObject(dc, next_bitmap)
                        except Exception:
                            gui.DeleteObject(next_bitmap)
                            raise
                        if bitmap is None:
                            old = previous
                        else:
                            gui.DeleteObject(bitmap)
                        bitmap, index = next_bitmap, (dpi, frame, pulse, label)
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
                    if (
                        not arrived.is_set()
                        and previous_point == destination
                        and fade == 255
                        and transition.interrupted is None
                        and self._target is target
                    ):
                        arrived.set()
                    self._wake.wait(max(0, 1 / 60 - (time.monotonic() - now)))
        finally:
            gui.DestroyWindow(hwnd)
            if old:
                gui.SelectObject(dc, old)
            if bitmap:
                gui.DeleteObject(bitmap)
            if dc:
                gui.DeleteDC(dc)


def _visible_frame(hwnd):
    """DWM excludes the invisible resize gutters included in GetWindowRect."""
    from ctypes import wintypes

    import win32gui

    rect = wintypes.RECT()
    status = ctypes.windll.dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd), 9, ctypes.byref(rect), ctypes.sizeof(rect)
    )
    if status == 0 and rect.right > rect.left and rect.bottom > rect.top:
        return rect.left, rect.top, rect.right, rect.bottom
    return win32gui.GetWindowRect(hwnd)


def _edge_boxes(size, dpi):
    """Only the four narrow edges own pixels, including space for the pill."""
    width, height = size
    top = min(height // 2, round(30 * dpi / 96))
    edge = min(width // 3, height // 3, round(10 * dpi / 96))
    return (
        (0, 0, width, top),
        (0, height - edge, width, height),
        (0, top, edge, height - edge),
        (width - edge, top, width, height - edge),
    )


def _edge_image(size, dpi, box):
    from PIL import Image, ImageDraw

    width, height = size
    scale = dpi / 96
    x, y, right, bottom = box
    image = Image.new("RGBA", (right - x, bottom - y))
    draw = ImageDraw.Draw(image)
    colors = ("#FFF9EC", "#F8D286", "#E5B567", "#C89446", "#69573D")
    for inset, color in enumerate(colors):
        d = round(inset * scale)
        draw.rounded_rectangle(
            (d - x, d - y, width - 1 - d - x, height - 1 - d - y),
            radius=max(0, round(9 * scale) - d),
            outline=color,
            width=max(1, round((inset + 1) * scale) - d),
        )
    if not y and width >= round(140 * scale):
        badge = _frame(dpi, 644).crop(
            tuple(round(v * scale) for v in (29, 35, 101, 62))
        )
        mask = Image.new("L", badge.size)
        ImageDraw.Draw(mask).rounded_rectangle(
            (0, 0, badge.width - 1, badge.height - 1),
            radius=badge.height // 2,
            fill=255,
        )
        badge.putalpha(mask)
        image.alpha_composite(badge, ((width - badge.width) // 2, round(2 * scale)))
    return image


class _Edge:
    def __init__(self, gui, style, popup):
        self.gui = gui
        self.hwnd = gui.CreateWindowEx(
            style, "STATIC", "", popup, 0, 0, 1, 1, 0, 0, 0, None
        )
        self.dc = gui.CreateCompatibleDC(0)
        self.old = self.bitmap = None
        self.size = (0, 0)
        self.dx = self.dy = 0

    def prepare(self, size, dpi, box):
        image = _edge_image(size, dpi, box)
        self.size = image.size
        self.dx, self.dy = box[:2]
        handle = _image_bitmap(image)
        try:
            previous = self.gui.SelectObject(self.dc, handle)
        except Exception:
            self.gui.DeleteObject(handle)
            raise
        if self.bitmap is None:
            self.old = previous
        else:
            self.gui.DeleteObject(self.bitmap)
        self.bitmap = handle

    def draw(self, x, y, alpha):
        self.gui.UpdateLayeredWindow(
            self.hwnd,
            0,
            (x + self.dx, y + self.dy),
            self.size,
            self.dc,
            (0, 0),
            0,
            (0, 0, alpha, 1),
            2,
        )
        if not self.gui.IsWindowVisible(self.hwnd):
            self.gui.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE

    def close(self):
        self.gui.DestroyWindow(self.hwnd)
        if self.old:
            self.gui.SelectObject(self.dc, self.old)
        if self.bitmap:
            self.gui.DeleteObject(self.bitmap)
        self.gui.DeleteDC(self.dc)


class WindowOutline(TargetPointer):
    """Show only the foreground target. Renew reads without restarting the fade."""

    def mark(self, hwnd, acting=False):
        marker, idle = last_input()
        if idle < 0.35:
            return
        self.show(hwnd, acting, marker, duration=2.6)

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
        edges = []

        def hide():
            for edge in edges:
                gui.ShowWindow(edge.hwnd, con.SW_HIDE)

        key = transition = None
        try:
            for _ in range(4):
                edges.append(_Edge(gui, style, con.WS_POPUP))
            while not self._stop.is_set():
                self._wake.wait()
                self._wake.clear()
                if self._stop.is_set():
                    break
                target, _, marker, start, duration = self._target[:5]
                if gui.GetForegroundWindow() != target or not gui.IsWindow(target):
                    hide()
                    transition = None
                    continue
                rect = _visible_frame(target)
                x, y, right, bottom = rect
                size = (right - x, bottom - y)
                if min(size) < 64 or size[0] * size[1] > 17000000:
                    hide()
                    transition = None
                    continue
                dpi = user.GetDpiForWindow(target) or 96
                if key != (size, dpi):
                    for edge, box in zip(edges, _edge_boxes(size, dpi)):
                        edge.prepare(size, dpi, box)
                    key = (size, dpi)
                if transition is None or transition.interrupted is not None:
                    transition = _Transition(
                        time.monotonic(), motion.value, duration, ramp=0.28
                    )
                else:
                    transition.end = start + duration
                previous_alpha = None
                while not self._wake.is_set():
                    gui.PumpWaitingMessages()
                    if (
                        gui.GetForegroundWindow() != target
                        or not gui.IsWindow(target)
                        or _visible_frame(target) != rect
                    ):
                        break
                    now = time.monotonic()
                    fade = transition.frame(now, last_input()[0] != marker)
                    if fade is None:
                        break
                    alpha = fade
                    if previous_alpha != alpha:
                        for edge in edges:
                            edge.draw(x, y, alpha)
                        previous_alpha = alpha
                    self._wake.wait(
                        0.06
                        if alpha == 255 and transition.end - now > 0.34
                        else max(0, 1 / 60 - (time.monotonic() - now))
                    )
                if not self._wake.is_set():
                    hide()
                    transition = None
        finally:
            for edge in edges:
                edge.close()
