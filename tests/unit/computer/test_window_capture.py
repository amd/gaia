# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Window images share the pointer's physical coordinates, including virtualized DPI."""

import ctypes
from types import SimpleNamespace

import pytest

from gaia.computer.errors import ComputerError
from gaia.computer.providers.windows import visual
from gaia.computer.providers.windows import windows as w


class Draw:
    """Paint an off-centre light target in the application's drawing coordinates."""

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_int)]

    def __init__(self, physical, local, origin):
        self.physical = physical
        self.local = local
        self.origin = origin
        self.context = -4
        self.released = []
        self.owner = -1
        self.shift = False
        self.painted = False

    def rect(self, hwnd):
        x, y = self.origin
        if self.context == self.owner:
            x, y, (dx, dy) = 10, 20, self.local
        else:
            dx, dy = self.physical
            if self.painted and self.shift:
                x += 20
        return x, y, x + dx, y + dy

    def SetThreadDpiAwarenessContext(self, context):
        old, self.context = self.context, context
        return old

    def GetWindowDpiAwarenessContext(self, hwnd):
        return self.owner

    def IsWindow(self, hwnd):
        return True

    def IsIconic(self, hwnd):
        return False

    def GetWindowDC(self, hwnd):
        return 1

    def CreateCompatibleDC(self, dc):
        return 2

    def CreateCompatibleBitmap(self, dc, width, height):
        assert (width, height) == self.local
        return 3

    def SelectObject(self, dc, item):
        return 4

    def PrintWindow(self, hwnd, dc, style):
        assert self.context == -4
        self.painted = True
        return 1

    def GetDIBits(self, dc, bmp, start, height, buf, info, usage):
        from PIL import Image

        image = Image.new("RGB", self.local, "black")
        image.paste("white", (68, 34, 78, 44))
        buf.raw = image.tobytes("raw", "BGRX")
        return height

    def DeleteObject(self, item):
        self.released.append(item)

    DeleteDC = DeleteObject

    def ReleaseDC(self, hwnd, dc):
        self.released.append(dc)


def capture(monkeypatch, api):
    monkeypatch.setattr(w, "_api", lambda: api)
    provider = w.WindowProvider()
    provider._desk = api
    return provider.capture_frame("window:12")


@pytest.mark.parametrize(
    "size", [(100, 60), (125, 75), (150, 90), (200, 120), (80, 48)]
)
def test_capture_preserves_physical_origin_and_scales_pixels(monkeypatch, size):
    api = Draw(size, (100, 60), (-843, -51))
    image, origin = capture(monkeypatch, api)
    assert origin == api.origin and image.size == size
    assert image.getpixel((round(0.73 * size[0]), round(0.65 * size[1]))) == (
        255,
        255,
        255,
    )
    assert api.context == -4 and api.released == [3, 2, 1]


def test_moved_capture_and_invalid_context_do_not_yield_targets(monkeypatch):
    api = Draw((125, 75), (100, 60), (0, 0))
    api.shift = True
    with pytest.raises(ComputerError, match="moved"):
        capture(monkeypatch, api)
    assert api.context == -4 and api.released == [3, 2, 1]
    api.owner = None
    with pytest.raises(ComputerError, match="scaling"):
        capture(monkeypatch, api)


def test_failed_native_measurement_restores_coordinates():
    api = Draw((125, 75), (100, 60), (0, 0))

    def measure(hwnd):
        if api.context == api.owner:
            raise ComputerError("closed")
        return api.rect(hwnd)

    with pytest.raises(ComputerError, match="closed"):
        w._print_area(api, SimpleNamespace(rect=measure), 12)
    assert api.context == -4


@pytest.mark.parametrize(
    "size,expected",
    [
        ((1210, 869), (1210, 869)),
        ((600, 300), (900, 450)),
        ((65, 36), (130, 72)),
        ((3300, 2200), (2200, 1467)),
    ],
)
def test_ocr_keeps_native_detail_without_doubling_large_labels(size, expected):
    assert visual._ocr_size(size, 4096) == expected
    assert max(visual._ocr_size(size, 512)) <= 512


def test_rows_retain_repeated_states_in_visual_order():
    def row(y, name, state):
        return [
            visual.Label(t, (x, y, x + 52, y + 14), False)
            for x, t in zip((5, 85, 166), (name, state, "42 min"))
        ]

    first, second = row(20, "One", "Ready"), row(45, "Two", "Ready")
    assert visual.aligned_rows([*reversed(second), *first]) == [
        ["One", "Ready", "42 min"],
        ["Two", "Ready", "42 min"],
    ]
    assert visual.aligned_rows(first) == []
    assert visual.aligned_rows(first + first + second) == []
    assert visual.aligned_rows(first + row(29, "Overlaps", "Ready")) == []
    assert (
        visual.aligned_rows(
            first + second + [visual.Label("Unrelated", (6, 14, 58, 28), False)]
        )
        == []
    )
    assert (
        visual.aligned_rows(
            [v for y in range(10) for v in row(20 * y, "Too many", "Ready")]
        )
        == []
    )
