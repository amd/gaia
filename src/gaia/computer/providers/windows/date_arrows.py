# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Local recognition of paired, unlabeled day steppers beside date fields."""

from dataclasses import dataclass, field
from datetime import date, timedelta
from statistics import median


def _chevron(strip, direction):
    """Find two thin diagonal strokes meeting at a tip in a normalized strip."""
    background = median(strip.tobytes())
    rows = []
    for y in range(strip.height):
        ink = [
            x
            for x in range(strip.width)
            if abs(strip.getpixel((x, y)) - background) >= 70
        ]
        if not ink:
            continue
        if ink[-1] - ink[0] > 4 or ink[0] == 0 or ink[-1] == strip.width - 1:
            return None
        rows.append((y, (ink[0] + ink[-1]) / 2))
    if not 9 <= len(rows) <= 16 or rows[-1][0] - rows[0][0] + 1 != len(rows):
        return None
    mid = (rows[0][0] + rows[-1][0]) / 2
    if abs(mid - strip.height / 2) > 2:
        return None
    # For a right arrow the tip is rightmost, for a left arrow leftmost.
    tips = [x + direction * abs(y - mid) for y, x in rows]
    if max(tips) - min(tips) > 2.5:
        return None
    return (min(x for _, x in rows) + max(x for _, x in rows)) / 2, mid


def day_arrows(image, origin, rect):
    """Match both chevrons as a pair. Return screen bounds only on a clear match."""
    _, top, right, bottom = rect
    height = bottom - top
    scale = height / 54
    if not 24 <= height <= 216:
        return None
    x = right - origin[0]
    y = (top + bottom) // 2 - origin[1]
    box = (x, y - round(12 * scale), x + round(60 * scale), y + round(12 * scale))
    if box[0] < 0 or box[1] < 0 or box[2] > image.width or box[3] > image.height:
        return None
    strip = image.crop(box).convert("L").resize((60, 24))
    hits = []
    for offset, direction in ((0, -1), (30, 1)):
        point = _chevron(strip.crop((offset, 0, offset + 30, 24)), direction)
        if not point:
            return None
        hits.append((offset + point[0], point[1]))
    if abs(hits[1][0] - hits[0][0] - 30) > 3 or abs(hits[1][1] - hits[0][1]) > 1:
        return None
    boxes = []
    for px, py in hits:
        cx = right + round((px + 0.5) * scale)
        cy = origin[1] + box[1] + round((py + 0.5) * scale)
        radius = round(8 * scale)
        boxes.append((cx - radius, cy - radius, cx + radius, cy + radius))
    return boxes


def shifted_dates(dates, field, step):
    days = list(map(date.fromisoformat, dates))
    days[field] += timedelta(days=step)
    if days[0] > days[1]:
        return None
    return tuple(day.isoformat() for day in days)


@dataclass(frozen=True)
class DayStep:
    route: tuple
    before: tuple
    after: tuple
    # The cards may repaint during pointer travel without moving the arrow.
    prior_fare: int = field(default=0, compare=False)

    def matches(self, search):
        return bool(
            search
            and search.get("trip") == "Round trip"
            and (search.get("from"), search.get("to")) == self.route
            and tuple(search.get("dates_iso", ())) == self.after
        )
