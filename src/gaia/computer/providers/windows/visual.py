# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Match a requested label locally in a granted window. Never return its OCR transcript."""

import asyncio
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Tuple

from gaia.computer.errors import ComputerError


@dataclass(frozen=True)
class Label:
    text: str
    rect: Tuple[int, int, int, int]
    standalone: bool
    stroke: bool = False


def _ocr_size(size, limit):
    """Keep readable UI at its native scale. Magnify only small surfaces."""
    edge = max(size)
    scale = min(2, max(1, 900 / edge), 2200 / edge, limit / edge)
    return tuple(max(1, round(d * scale)) for d in size)


def same_columns(a, b):
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        left, top, right, bottom = x.rect
        x1, y1, x2, y2 = y.rect
        if max(top, y1) < min(bottom, y2):
            return False
        if min(abs(left - x1), abs(right - x2)) > min(bottom - top, y2 - y1):
            return False
    return True


def _one_group(line, image, origin):
    # Two lists with matching baselines can masquerade as a single table.
    # Six or more cells are read-only. A wide action needs a single panel
    # spanning every column with only its last label on a distinct button.
    steps = [b.rect[0] - a.rect[0] for a, b in zip(line, line[1:])]
    if len(line) > 5 or max(steps) > 2 * min(steps):
        return False
    x, y = origin
    left, right = line[0].rect[0] - x, line[-1].rect[2] - x
    top = min(cell.rect[1] for cell in line) - y
    bottom = max(cell.rect[3] for cell in line) - y
    height = bottom - top
    if not (
        0 <= left < right <= image.width
        and 2 <= top < bottom <= image.height - 2
        and 6 <= height <= 96
    ):
        return False

    colors = []
    for cell in line:
        l, t, r, b = cell.rect
        cx = (l + r) // 2 - x
        above = image.getpixel((cx, t - y - 2))
        if above != image.getpixel((cx, b - y + 1)):
            return False
        colors.append(above)
    panel = colors[0]
    if any(c != panel for c in colors[:-1]):
        return False
    # Even a one-pixel divider may stop short of both outer bands. The
    # space between the labels must be clear all the way to the button.
    middle = (top + bottom) // 2
    for a, b in zip(line, line[1:]):
        start, stop = a.rect[2] - x, b.rect[0] - x
        if stop - start <= 4:
            return False
        # Check the margins above and below the text. Font smoothing can
        # spill past an OCR box. An inset separator continues through it.
        for i in (start, start + 1, stop - 2, stop - 1):
            background = colors[-1] if b is line[-1] and i >= stop - 2 else panel
            if all(
                image.getpixel((i, yy)) != background
                for yy in (top - 2, middle, bottom + 1)
            ):
                return False
        start += 2
        stop -= 2
        if b is line[-1] and colors[-1] != panel:
            while stop > start and image.getpixel((stop - 1, middle)) == colors[-1]:
                stop -= 1
            # Windows scales some apps with a short gradient at the button
            # edge. Allow only a monotone transition, never a separate stroke.
            color = colors[-1]
            for _ in range(6):
                if stop <= start:
                    return False
                pixel = image.getpixel((stop - 1, middle))
                if pixel == panel:
                    break
                if any(
                    not min(a, b) <= channel <= max(a, b)
                    for a, b, channel in zip(panel, color, pixel)
                ):
                    return False
                color = pixel
                stop -= 1
        if stop <= start or any(
            image.getpixel((i, middle)) != panel for i in range(start, stop)
        ):
            return False
    if len(line) == 3:
        return True
    if colors[-1] == panel:
        return False

    def edge(start, step):
        # Verify a continuous band between the first and last cells, and
        # that it stops before the next row. Avoid another image capture.
        seen = False
        for i in range(0, 3 * height, 2):
            yy = start + i * step
            if yy < 0 or yy + 2 > image.height:
                return False
            if image.getpixel((left, yy)) != panel:
                return seen and image.getpixel((right - 1, yy)) != panel
            if not seen and image.getpixel((right - 1, yy)) == panel:
                band = image.crop((left, yy, right, yy + 2))
                seen = all(lo == hi for lo, hi in band.getextrema())
        return False

    # Leave a little room for font smoothing beyond the OCR bounding box.
    return edge(top - 4, -1) and edge(bottom + 2, 1)


def _aligned_labels(labels):
    """Group by shared baselines and repeated column positions."""
    if not 6 <= len(labels) <= 96:
        return []
    # Windows may order whole columns before their neighbours. Regroup only
    # non-overlapping labels that share a centre line and repeat horizontally.
    lines = []
    for label in sorted(labels, key=lambda v: v.rect[1] + v.rect[3]):
        _, top, _, bottom = label.rect
        if lines:
            _, y, _, end = lines[-1][0].rect
            if abs(top + bottom - y - end) <= min(bottom - top, end - y):
                lines[-1].append(label)
                continue
        lines.append([label])

    candidates = []
    for line in lines:
        if not 3 <= len(line) <= 6:
            continue
        line.sort(key=lambda v: v.rect[0])
        if any(a.rect[2] >= b.rect[0] for a, b in zip(line, line[1:])):
            continue
        candidates.append(line)

    result = []
    for line in candidates:
        if any(other is not line and same_columns(line, other) for other in candidates):
            result.append(line)
    if len(result) > 8 or sum(len(t.text) for line in result for t in line) > 768:
        return []
    return result


def aligned_rows(labels):
    """Report left-to-right evidence without actionable coordinates."""
    return [[v.text for v in line] for line in _aligned_labels(labels)]


def _repeated_strip(mark, line, rows, image, origin):
    """A tall margin color strip can be read as 'I'. Verify it in the pixels."""
    x, top, end, bottom = mark.rect
    width, height = end - x, bottom - top
    if not mark.stroke or not 4 <= width <= height / 4 or height > 160:
        return False
    # The strip must be outside the data, taller than its labels, and
    # repeated in the same gutter beside at least two other records.
    if end + width >= line[0].rect[0] or any(
        height < 1.4 * (cell.rect[3] - cell.rect[1]) for cell in line
    ):
        return False
    cx = (x + end) // 2 - origin[0]
    if not width <= cx < image.width - width:
        return False

    def solid(cy):
        if not height // 2 <= cy < image.height - height // 2:
            return False
        color = image.getpixel((cx, cy))
        return all(
            image.getpixel((cx, yy)) == color
            and image.getpixel((cx - width, yy)) != color
            and image.getpixel((cx + width, yy)) != color
            for yy in range(cy - height // 3, cy + height // 3 + 1)
        )

    return (
        solid((top + bottom) // 2 - origin[1])
        and sum(
            solid((first.rect[1] + first.rect[3]) // 2 - origin[1])
            for first, *rest in rows
            if len(rest) + 1 == len(line)
            and first is not line[0]
            and abs(first.rect[0] - line[0].rect[0]) <= width
            and same_columns(line, [first, *rest])
        )
        >= 2
    )


def action_rows(labels, image, origin):
    """Return only unique complete records with a separate trailing caption."""
    if len(labels) > 96:
        return []
    counts = Counter(item.text.casefold() for item in labels)
    blocked = [item for item in labels if not item.text]
    rows = _aligned_labels([item for item in labels if item.text])
    result = []
    for line in rows:
        if not _one_group(line, image, origin):
            continue
        first, last = line[0], line[-1]
        if (
            counts[first.text.casefold()] != 1
            or not first.standalone
            or not last.standalone
        ):
            continue
        if any(cell.text.casefold() == last.text.casefold() for cell in line[:-1]):
            continue
        if any(
            any(
                mark.rect[1] < cell.rect[3] and mark.rect[3] > cell.rect[1]
                for cell in line
            )
            and not _repeated_strip(mark, line, rows, image, origin)
            for mark in blocked
        ):
            continue
        result.append(line)
    return result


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
    size = _ocr_size(image.size, OcrEngine.max_image_dimension)
    scaled = image if size == image.size else image.resize(size)
    if scaled.mode != "RGB":
        scaled = scaled.convert("RGB")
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


def _short_text(words, boxes):
    if len(words) > 5:
        return ""
    text = " ".join(" ".join(words).split())
    if not 2 <= len(text) <= 40 or not any(c.isalpha() for c in text):
        return ""
    # Repeated swatches and segmented dividers often become "OOOOOO".
    if re.search(r"(.)\1{3,}", text.casefold().replace(" ", "")):
        return ""
    if any(len(word) > 20 for word in words) or not all(
        c.isalnum() or c in " &+/-'’()" for c in text
    ):
        return ""
    if any(
        b.x - a.x - a.width > 2 * max(a.height, b.height)
        for a, b in zip(boxes, boxes[1:])
    ):
        return ""
    return text


def overview(image, origin, *, mark_standalone=False):
    """Locate short labels. For action checks retain excluded spans as local geometry only."""
    lines, (sw, sh) = _lines(image)
    x, y = origin
    sx, sy = image.width / sw, image.height / sh
    for line in lines:
        if not line:
            continue
        words, boxes = zip(*line)
        text = _short_text(words, boxes)
        if not text and not mark_standalone:
            continue
        left = math.floor(min(b.x for b in boxes) * sx)
        top = math.floor(min(b.y for b in boxes) * sy)
        right = math.ceil(max(b.x + b.width for b in boxes) * sx)
        bottom = math.ceil(max(b.y + b.height for b in boxes) * sy)
        rect = (x + left, y + top, x + right, y + bottom)
        if (
            text
            and 0 <= left < right <= image.width
            and 0 <= top < bottom <= image.height
        ):
            standalone = mark_standalone and all(
                b.x - a.x - a.width <= max(a.height, b.height)
                for a, b in zip(boxes, boxes[1:])
            )
            yield Label(text, rect, standalone)
        elif mark_standalone:
            # A price or numeric ID must not disappear from the action identity.
            stroke = len(words) == 1 and words[0] in ("I", "l", "|", "│")
            yield Label("", rect, False, stroke)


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
