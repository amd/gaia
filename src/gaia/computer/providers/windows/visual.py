# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Match a requested label locally in a granted window. Never return its OCR transcript."""

import asyncio
import math
import re
from dataclasses import dataclass
from typing import Tuple

from gaia.computer.errors import ComputerError


@dataclass(frozen=True)
class Label:
    text: str
    rect: Tuple[int, int, int, int]
    standalone: bool


async def _recognize(image):
    from winrt.windows.graphics.imaging import (
        BitmapAlphaMode,
        BitmapPixelFormat,
        SoftwareBitmap,
    )
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise ComputerError("Windows has no OCR language installed for this profile.")
    scale = min(
        2, 2200 / max(image.size), OcrEngine.max_image_dimension / max(image.size)
    )
    scaled = image.resize(tuple(max(1, round(d * scale)) for d in image.size))
    writer = DataWriter()
    writer.write_bytes(scaled.tobytes("raw", "BGRX"))
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        writer.detach_buffer(),
        BitmapPixelFormat.BGRA8,
        *scaled.size,
        BitmapAlphaMode.IGNORE,
    )
    try:
        result = await engine.recognize_async(bitmap)
        return [
            [(word.text, word.bounding_rect) for word in line.words]
            for line in result.lines
        ], scaled.size
    finally:
        bitmap.close()
        writer.close()


def match(lines, query, origin, size, scaled):
    """Only a unique, complete line is clickable. A substring is evidence only."""
    terms = query.casefold().split()
    if not terms:
        return None
    matches = []
    for line in lines:
        for start in range(len(line) - len(terms) + 1):
            span = line[start : start + len(terms)]
            if [text.casefold() for text, _ in span] != terms:
                continue
            if matches:
                raise ComputerError(
                    "More than one visual match. Specify a longer label."
                )
            boxes = [box for _, box in span]
            sx, sy = size[0] / scaled[0], size[1] / scaled[1]
            left = math.floor(min(b.x for b in boxes) * sx)
            top = math.floor(min(b.y for b in boxes) * sy)
            right = math.ceil(max(b.x + b.width for b in boxes) * sx)
            bottom = math.ceil(max(b.y + b.height for b in boxes) * sy)
            if not (0 <= left < right <= size[0] and 0 <= top < bottom <= size[1]):
                raise ComputerError("The visual match was outside the captured window.")
            x, y = origin
            standalone = len(span) == len(line) and all(
                b.x - (a.x + a.width) <= max(a.height, b.height)
                for a, b in zip(boxes, boxes[1:])
            )
            matches.append(
                Label(
                    " ".join(text for text, _ in span),
                    (x + left, y + top, x + right, y + bottom),
                    standalone,
                )
            )
    return matches[0] if matches else None


def _lines(image):
    from gaia.computer.providers.windows._com import COM

    try:
        lines, scaled = COM.call(
            lambda: asyncio.run(asyncio.wait_for(_recognize(image), timeout=3)),
            timeout=4,
        )
    except (ImportError, OSError, RuntimeError, asyncio.TimeoutError) as exc:
        raise ComputerError(f"Windows could not read the window image: {exc}") from exc
    return lines, scaled


def overview(image, origin):
    """Locate short label candidates. Keep paragraphs and raw pixels local."""
    lines, (sw, sh) = _lines(image)
    x, y = origin
    sx, sy = image.width / sw, image.height / sh
    for line in lines:
        if not 1 <= len(line) <= 5:
            continue
        words, boxes = zip(*line)
        text = " ".join(" ".join(words).split())
        if not 2 <= len(text) <= 40 or not any(c.isalpha() for c in text):
            continue
        # Repeated swatches and segmented dividers often become "OOOOOO".
        if re.search(r"(.)\1{3,}", text.casefold().replace(" ", "")):
            continue
        if any(len(word) > 20 for word in words) or not all(
            c.isalnum() or c in " &+/-'’()" for c in text
        ):
            continue
        if any(
            b.x - a.x - a.width > 2 * max(a.height, b.height)
            for a, b in zip(boxes, boxes[1:])
        ):
            continue
        left = math.floor(min(b.x for b in boxes) * sx)
        top = math.floor(min(b.y for b in boxes) * sy)
        right = math.ceil(max(b.x + b.width for b in boxes) * sx)
        bottom = math.ceil(max(b.y + b.height for b in boxes) * sy)
        if 0 <= left < right <= image.width and 0 <= top < bottom <= image.height:
            yield Label(text, (x + left, y + top, x + right, y + bottom), False)


def read(image, origin, query, *, verify=False, whole_line=False, presence_only=False):
    lines, scaled = _lines(image)
    if verify and not any(lines):
        raise ComputerError("No readable text in the new window image.")
    if whole_line:
        # A heading such as Display may also occur inside its own subtitle.
        # Only a complete line can verify the outcome. Preserve all matches
        # for pointer targeting, where ambiguity must still stop the click.
        count = len(query.split())
        lines = [line for line in lines if len(line) == count]
    if presence_only:
        # A tab may repeat a label in its heading and filter. For a
        # presence check, compare the same occurrence across frames.
        # Never use this result for input or interactive target discovery.
        if not (whole_line and verify):
            raise ValueError("Presence checks require whole-line verification.")
        for line in lines:
            found = match([line], query, origin, image.size, scaled)
            if found and found.standalone:
                return found
        return None
    return match(lines, query, origin, image.size, scaled)


BLANK_WINDOW = "The app window shows only a blank frame. Wait for its content to load before trying again."


def read_small_label(frame, origin, rect, query):
    """Magnify a small region of the same capture. Return only an exact OCR match."""
    from PIL import ImageOps

    left, top, right, bottom = rect
    x, y = origin
    width, height = right - left, bottom - top
    if not (
        0 < width <= 320
        and 0 < height <= 200
        and x <= left
        and y <= top
        and right <= x + frame.width
        and bottom <= y + frame.height
    ):
        return None
    crop = frame.crop((left - x, top - y, right - x, bottom - y))
    high_contrast = ImageOps.autocontrast(crop.convert("L")).convert("RGB")
    scale = 4
    zoom = high_contrast.resize((width * scale, height * scale))
    found = read(zoom, (0, 0), query)
    if not found or not found.standalone:
        return None
    lft, tp, rgt, btm = found.rect
    return Label(
        found.text,
        (
            left + lft // scale,
            top + tp // scale,
            left + math.ceil(rgt / scale),
            top + math.ceil(btm / scale),
        ),
        False,
    )


def blank_content(frame):
    """An Electron client can be solid even though Windows drew caption buttons."""
    w, h = frame.size
    if w < 400 or h < 160:
        return False
    # Ignore the resizable border and the top-right caption buttons only.
    # Keep the rest of the toolbar and the full width of the content area.
    regions = ((10, 8, w - 160, 48), (10, 48, w - 10, h - 10))
    top, body = (frame.crop(rect).getextrema() for rect in regions)
    return top == body and all(low == high for low, high in body)


def capture(hwnd):
    from gaia.computer.providers.windows.windows import WindowProvider

    return WindowProvider().capture_frame(f"window:{hwnd}")
