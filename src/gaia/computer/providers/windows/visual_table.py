# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read a single small, column-aligned table from a granted window image.

A layout observation, never a source of control references. OCR on a whole
window often loses short values separated by wide gaps. Measure the header
and row spacing first, then read compact copies of the same visible cells.
"""

import re
import time
from collections import Counter
from dataclasses import dataclass
from statistics import median

from gaia.computer.errors import Refused

from . import visual
from .controls import looks_secret

_UNCLEAR = (
    "I couldn't verify one clear table with short column headings in this window."
)
_UNSTABLE = "The table changed during the read. Inspect the current window again."
_MAX_ROWS = 16
_MAX_CELLS = 128
_SIDE_PITCHES = 12


@dataclass(frozen=True)
class Word:
    x: int
    y: int
    right: int
    bottom: int
    text: str

    @property
    def center(self):
        return (self.y + self.bottom) // 2

    @property
    def height(self):
        return self.bottom - self.y


@dataclass
class Grid:
    indices: list
    headings: list
    centers: list
    pitch: int
    right: int
    spaced: bool = False


def _words(image, scale=1.0):
    from PIL import Image

    view = image
    if scale != 1.0:
        size = tuple(int(x * scale) for x in image.size)
        view = image.resize(size, Image.Resampling.LANCZOS)
    lines, (w, h) = visual._lines(view)
    result = []
    for line in lines:
        for label, b in line:
            x, y = round(b.x * image.width / w), round(b.y * image.height / h)
            r, d = round((b.x + b.width) * image.width / w), round(
                (b.y + b.height) * image.height / h
            )
            if (
                not 0 <= x < r <= image.width
                or not 0 <= y < d <= image.height
                or len(result) >= 1200
            ):
                raise Refused(_UNCLEAR)
            result.append(Word(x, y, r, d, label))
    return result


def _layout(words):
    rows = []
    for word in sorted(words, key=lambda item: item.center):
        if rows:
            last = rows[-1][0]
            if abs(word.center - last.center) <= max(word.height, last.height) * 0.42:
                rows[-1].append(word)
                continue
        rows.append([word])
    return [sorted(row, key=lambda item: item.x) for row in rows]


def _headings(line):
    # A numbered gutter is outside the table. A second pane may share
    # the row. Only consider a contiguous sequence of compact headings.
    group = []
    for item in line:
        if group and item.x - group[-1].right > 4 * max(item.height, group[-1].height):
            yield group
            group = []
        group.append(item)
    if group:
        yield group


def _grids(layout):
    for index, line in enumerate(layout):
        for head in _headings(line):
            if head[0].text.isdigit():
                head = head[1:]
            if not 3 <= len(head) <= 10 or not all(
                re.fullmatch(r"[A-Za-z][A-Za-z-]{0,19}", w.text) for w in head
            ):
                continue
            h = median(w.height for w in head)
            if (
                h < 7
                or h > 54
                or any(b.x - a.right < h * 0.25 for a, b in zip(head, head[1:]))
            ):
                continue
            start = head[0].x
            end = head[-1].right
            centers = [round(median(w.center for w in head))]
            indices = [index]
            for pos, row in enumerate(layout[index + 1 :], index + 1):
                current = [
                    w for w in row if start - h * 0.35 <= w.x < head[-1].right + 8 * h
                ]
                # A sidebar can have text between two table rows.
                # Only the row spacing inside this grid determines continuity.
                if not current or current[0].x >= head[-1].x:
                    continue
                if len(current) < 2 or abs(current[0].x - start) > h * 0.5:
                    break
                stamp = round(median(w.center for w in current))
                gap = stamp - centers[-1]
                if not h * 1.04 <= gap <= 2.8 * h:
                    break
                if len(centers) > 1 and abs(gap - (centers[1] - centers[0])) > h * 0.38:
                    break
                hits = sum(
                    any(
                        min(abs(a.x - b.x), abs(a.right - b.right)) <= h * 0.88
                        for b in current
                    )
                    for a in head
                )
                if hits < max(2, len(head) * 0.47):
                    break
                end = max(end, current[-1].right)
                centers.append(stamp)
                indices.append(pos)
            count = len(centers) - 1
            if count > _MAX_ROWS or count * len(head) > _MAX_CELLS:
                raise Refused(_UNCLEAR)
            if count >= 3:
                pitch = round((centers[-1] - centers[0]) / count)
                yield Grid(indices, head, centers, pitch, end)


def _ink(image):
    # The glyph can cover more than half a narrow tile. Sample the margins.
    border = image.crop((0, 0, image.width, 1)).histogram()
    bottom = image.crop((0, image.height - 1, image.width, image.height)).histogram()
    bg = max(range(256), key=lambda i: border[i] + bottom[i])
    return image.point(lambda v: 255 if abs(v - bg) > 73 else 0)


def _spell(words, pitch):
    # Repacking can close the gap between words in a sensitive label.
    if looks_secret(" ".join(w.text for w in words)):
        raise Refused(_UNCLEAR)
    parts = []
    for i, word in enumerate(words):
        if i and word.x - words[i - 1].right > pitch * 0.18:
            parts.append(" ")
        parts.append(word.text)
    return "".join(parts)


def _alignment(a, b, centered):
    distance = min(abs(a.x - b.x), abs(a.right - b.right))
    if centered:
        return min(distance, abs(a.x + a.right - b.x - b.right) / 2)
    return distance


def _check_cuts(line, cuts, grid):
    # A right-aligned number can begin to the left of its column heading.
    # Never split one word into two valid-looking values.
    words = [w for w in line if w.x < cuts[-1] and w.right > cuts[0]]
    if any(w.x < edge < w.right for w in words for edge in cuts):
        raise Refused(_UNCLEAR)
    tail = [w for w in words if w.x >= cuts[-2]]
    last = grid.headings[-1]
    if len(tail) > 1 or (
        tail and _alignment(tail[0], last, grid.spaced) > grid.pitch * 0.6
    ):
        raise Refused(_UNCLEAR)
    return [
        _spell([w for w in words if a <= w.x < b], grid.pitch)
        for a, b in zip(cuts, cuts[1:])
    ]


def _check_sides(frame, grid, cuts):
    """A missing outer column can disappear from every OCR line."""
    pitch = grid.pitch
    for left, right in (
        (max(0, cuts[0] - _SIDE_PITCHES * pitch), cuts[0]),
        (cuts[-1], min(frame.width, cuts[-1] + _SIDE_PITCHES * pitch)),
    ):
        if right - left < 3:
            continue
        hits = 0
        for y in grid.centers:
            top = y - pitch // 2
            mask = _ink(frame.crop((left, top, right, top + pitch)).convert("L"))
            # A continuous window border is not a character.
            for span in re.finditer(b"\\x01+", bytes(mask.getprojection()[0])):
                bounds = mask.crop((span.start(), 0, span.end(), pitch)).getbbox()
                if bounds and pitch * 0.3 <= bounds[3] - bounds[1] < pitch:
                    hits += 1
                    break
            if hits >= 2:
                raise Refused(_UNCLEAR)


def _cut(frame, grid, layout):
    pad = max(3, grid.pitch // 6)
    cuts = [w.x - pad for w in grid.headings] + [grid.right + pad]
    top = grid.centers[0] - grid.pitch // 2
    bottom = grid.centers[-1] + (grid.pitch + 1) // 2
    if not 0 < cuts[0] < cuts[-1] < frame.width or not 0 < top < bottom < frame.height:
        raise Refused(_UNCLEAR)
    # If OCR missed the last row, do not silently return a valid-looking
    # prefix. Check the pixels at the next expected row before accepting it.
    if bottom + grid.pitch > frame.height:
        raise Refused(_UNCLEAR)
    if grid.spaced:
        _check_sides(frame, grid, cuts)
        anchors = [[(w.x, w.right, (w.x + w.right) / 2)] for w in grid.headings]
    ink_below = 0
    for a, b in zip(cuts, cuts[1:]):
        bounds = _ink(
            frame.crop((a, bottom, b, bottom + grid.pitch)).convert("L")
        ).getbbox()
        if bounds and bounds[3] - bounds[1] >= grid.pitch * 0.3:
            ink_below += 1
    if ink_below >= max(2, len(grid.headings) // 2):
        raise Refused(_UNCLEAR)
    cells = []
    spelling = []
    for index, y in zip(grid.indices[1:], grid.centers[1:]):
        spelling.append(_check_cuts(layout[index], cuts, grid))
        row = []
        for a, b in zip(cuts, cuts[1:]):
            if b - a < 4:
                raise Refused(_UNCLEAR)
            box = (a, y - grid.pitch // 2, b, y + (grid.pitch + 1) // 2)
            tile = frame.crop(box).convert("L")
            mask = _ink(tile)
            bounds = mask.getbbox()
            if (
                not bounds
                or min(bounds[:2]) < 1
                or bounds[2] >= tile.width
                or bounds[3] >= tile.height
            ):
                raise Refused(_UNCLEAR)
            # A detached group of ink may be an adjacent pane, not a cell.
            projection = bytes(mask.getprojection()[0])[bounds[0] : bounds[2]]
            if bytes(max(4, grid.pitch // 3)) in projection:
                raise Refused(_UNCLEAR)
            if grid.spaced:
                left, right = a + bounds[0], a + bounds[2]
                anchors[len(row)].append((left, right, (left + right) / 2))
            row.append(tile.crop((bounds[0], 0, bounds[2], tile.height)))
        cells.append(row)
    if grid.spaced:
        # Every visible cell, even one omitted by full-window OCR, must
        # share a left, center or right anchor with its column heading.
        tolerance = median(w.height for w in grid.headings) * 0.5
        for column in anchors:
            if all(max(axis) - min(axis) > tolerance for axis in zip(*column)):
                raise Refused(_UNCLEAR)
    return cells, spelling, (cuts[0], top, cuts[-1], bottom)


def _pass(cells, gap, scale):
    from PIL import Image

    pitch = cells[0][0].height
    width = max(sum(c.width + gap for c in row) for row in cells) + gap * 2
    image = Image.new(
        "L", (width, pitch * len(cells) + 20), cells[0][0].getpixel((0, 0))
    )
    slots = []
    for j, row in enumerate(cells):
        left = gap
        top = 10 + j * pitch
        for i, tile in enumerate(row):
            image.paste(tile, (left, top))
            slots.append((j, i, left, top, left + tile.width, top + pitch))
            left += tile.width + gap
    result = [[[] for cell in row] for row in cells]
    for word in sorted(_words(image, scale), key=lambda w: w.x):
        matches = [
            (j, i)
            for j, i, l, t, r, b in slots
            if l - 2 <= word.x < word.right <= r + 2 and t <= word.y < word.bottom <= b
        ]
        if len(matches) != 1:
            # An OCR word spanning two cells is not evidence for either.
            return [["" for cell in row] for row in cells]
        j, i = matches[0]
        result[j][i].append(word)
    return [[_spell(group, pitch) for group in row] for row in result]


def _glyphs(tile):
    ink = _ink(tile)
    columns = bytes(ink.getprojection()[0])
    for part in re.finditer(b"\x01+", columns):
        glyph = ink.crop((part.start(), 0, part.end(), ink.height))
        yield glyph.crop(glyph.getbbox())


def _digit_hints(cells, rows):
    """Offer shape evidence for short codes. Never rewrite an OCR identifier."""
    from PIL import ImageChops, ImageStat

    samples = {}
    for tiles, values in zip(cells, rows):
        for tile, value in zip(tiles, values):
            if re.fullmatch(r"\d{1,3}", value):
                glyphs = list(_glyphs(tile))
                if len(glyphs) == len(value):
                    for digit, glyph in zip(value, glyphs):
                        samples.setdefault(digit, []).append(glyph)
    hints = []
    for tiles, values in zip(zip(*cells), zip(*rows)):
        prefixes = {v[:-1] for v in values if re.fullmatch(r"[A-Za-z]{1,4}\d", v)}
        for tile, value in zip(tiles, values):
            if value[:-1] not in prefixes or value[-1] not in "OIl":
                continue
            digit = "0" if value[-1] == "O" else "1"
            if digit not in samples:
                continue
            glyphs = list(_glyphs(tile))
            if len(glyphs) != len(value):
                continue
            last = glyphs[-1]
            if last.width < 5 or last.height < 8:
                continue
            close = {
                number
                for number, group in samples.items()
                for glyph in group
                if glyph.size == last.size
                and ImageStat.Stat(ImageChops.difference(glyph, last)).mean[0]
                <= 0.09 * 255
            }
            if close == {digit}:
                hint = [value, value[:-1] + digit]
                if hint not in hints:
                    hints.append(hint)
    return hints


def _choose(values):
    # Ignore missing OCR votes, never a disagreement without a majority.
    choices = Counter(v.casefold() for v in values if v)
    if not choices:
        raise Refused(_UNCLEAR)
    key, count = choices.most_common(1)[0]
    if count < 2:
        raise Refused(_UNCLEAR)
    return next(v for v in values if v.casefold() == key)


def _safe(text):
    return bool(
        len(text) <= 96
        and not looks_secret(text)
        and re.fullmatch(r"[A-Za-z0-9 #£$€%&+,'’():.-]+", text)
        and not re.search(r"\d{4}|\S{24}|(?:\d[ -]?){9}", text)
    )


def _safe_caption(text, items, pitch):
    if _safe(text):
        return True
    # A single spaced slash can separate two plain labels. Do not open up
    # general path characters, URLs or numbers, or split a sensitive phrase.
    # OCR can tokenize a path at a slash even when there is no visible space.
    slashes = [i for i, item in enumerate(items) if item.text == "/"]
    if len(slashes) != 1 or not 0 < slashes[0] < len(items) - 1:
        return False
    i = slashes[0]
    if min(items[i].x - items[i - 1].right, items[i + 1].x - items[i].right) < max(
        4, pitch * 0.2
    ):
        return False
    return bool(
        len(text) <= 96
        and re.fullmatch(
            r"[A-Za-z]{2,}(?: [A-Za-z]+)* / [A-Za-z]{2,}(?: [A-Za-z]+)*", text
        )
        and _safe(text.replace(" / ", " "))
    )


def _captions(layout, grid, region):
    # Read only adjacent short labels aligned with the same left edge.
    # Blank lines may have numbers in a separate gutter.
    l, top, r, bottom = region
    output = []
    incomplete = False
    for start, direction, limit in (
        (grid.indices[0], -1, 5),
        (grid.indices[-1], 1, 3),
    ):
        values = []
        last = grid.centers[0 if direction < 0 else -1]
        for k in range(1, limit * 3 + 2):
            index = start + direction * k
            if index < 0 or index >= len(layout) or len(values) == limit:
                break
            line = layout[index]
            items = [w for w in line if l <= w.x < r]
            if not items:
                continue
            first = items[0]
            if (
                abs(first.x - grid.headings[0].x) > grid.pitch * 0.3
                or abs(first.center - last) > 2.45 * grid.pitch
            ):
                break
            spacing = 1.15 * grid.pitch
            # A word just past a crop edge may negate the entire statement.
            # Do not include any part of such a label.
            if (
                any(w.x < l and first.x - w.right <= spacing for w in line)
                or any(w.x >= r and w.x - items[-1].right <= spacing for w in line)
                or any(w.y < top or w.bottom > bottom or w.right > r for w in items)
                or any(y.x - x.right > spacing for x, y in zip(items, items[1:]))
            ):
                incomplete = True
                break
            label = " ".join(w.text for w in items)
            if not _safe_caption(label, items, grid.pitch):
                incomplete = True
                break
            values.append(label)
            last = first.center
        output.extend(values[::direction])
    return output, incomplete


def check_stable(expected, box, size, origin, capture, check):
    """Allow a blinking caret time to return, without masking changed pixels."""
    from PIL import ImageChops

    for pause in (0, 0.15, 0.18, 0.2):
        check()
        if pause:
            time.sleep(pause)
            check()
        fresh, position, verify = capture()
        if position != origin or fresh.size != size:
            raise Refused(_UNSTABLE)
        delta = ImageChops.difference(
            expected, fresh.crop(box).convert("RGB")
        ).getbbox()
        del fresh
        verify()
        if not delta:
            return
        left, top, right, bottom = delta
        if right - left > 4 or not 8 <= bottom - top <= 72:
            break
    raise Refused(_UNSTABLE)


def _list_line(line):
    """Locate a short ID-bearing description and its adjacent column."""
    ids = [w.text for w in line if re.fullmatch(r"[A-Za-z]{2,10}-?[0-9]{1,3}", w.text)]
    if len(ids) != 1:
        return None
    # Never bridge an intervening column or combine adjacent text blocks.
    height = median(w.height for w in line)
    gaps = [
        i for i in range(1, len(line)) if line[i].x - line[i - 1].right >= 3 * height
    ]
    if not gaps:
        return None
    left = line[: gaps[0]]
    right = line[gaps[0] : gaps[1] if len(gaps) > 1 else len(line)]
    if not 2 <= len(left) <= 10 or ids[0] not in (w.text for w in left[:3]):
        return None
    return ids[0], left, right


def _divided(frame, box, left, right):
    """A persistent vertical edge in the gutter can separate independent panes."""
    from PIL import Image, ImageChops

    start = max(row[-1].right for row in left)
    end = min(row[0].x for row in right)
    if end - start < 3:
        return True
    gap = frame.crop((start, box[1], end, box[3])).convert("RGB")
    delta = ImageChops.difference(
        gap.crop((1, 0, gap.width, gap.height)),
        gap.crop((0, 0, gap.width - 1, gap.height)),
    )
    for channel in delta.split():
        edges = channel.point(lambda v: 255 if v >= 10 else 0)
        if (
            edges.resize((edges.width, 1), resample=Image.Resampling.BOX).getextrema()[
                1
            ]
            >= 204
        ):
            return True
    return False


def _spaced_grids(frame, layout):
    """Recognize widely spaced columns with independent cell verification."""
    for index, head in enumerate(layout):
        if not 3 <= len(head) <= 10 or not all(
            re.fullmatch(r"[A-Za-z][A-Za-z-]{0,19}", w.text) for w in head
        ):
            continue
        h = median(w.height for w in head)
        gaps = [b.x - a.right for a, b in zip(head, head[1:])]
        if not 7 <= h <= 54 or min(gaps) < h or max(gaps) > 9 * h:
            continue
        centers = [round(median(w.center for w in head))]
        columns = [[w] for w in head]
        for row in layout[index + 1 :]:
            center = round(median(w.center for w in row))
            if center - centers[-1] > 2.8 * h:
                break
            if (
                not max(2, len(head) // 2) <= len(row) <= len(head)
                or center - centers[-1] < 1.04 * h
            ):
                break
            # Index each observed word by geometry, never by its order in
            # incomplete OCR. A real blank still fails the ink test in _cut.
            matches = [
                [j for j, a in enumerate(head) if _alignment(a, b, True) <= h * 0.5]
                for b in row
            ]
            if any(len(m) != 1 for m in matches) or any(
                a >= b for a, b in zip(matches, matches[1:])
            ):
                break
            for (j,), item in zip(matches, row):
                columns[j].append(item)
            centers.append(center)
        n = len(centers) - 1
        if n < 3:
            continue
        if n > _MAX_ROWS or n * len(head) > _MAX_CELLS:
            raise Refused(_UNCLEAR)
        pitch = round((centers[-1] - centers[0]) / n)
        if any(abs(b - a - pitch) > 0.2 * pitch for a, b in zip(centers, centers[1:])):
            raise Refused(_UNCLEAR)
        # A short/misaligned final row must not look like the end of a table.
        if (
            index + n + 1 < len(layout)
            and layout[index + n + 1][0].center - centers[-1] <= 1.4 * pitch
        ):
            raise Refused(_UNCLEAR)
        if any(len(column) < 3 for column in columns):
            raise Refused(_UNCLEAR)
        box = (0, centers[0] - pitch // 2, frame.width, centers[-1] + pitch // 2)
        if any(
            _divided(frame, box, [[w] for w in left], [[w] for w in right])
            for left, right in zip(columns, columns[1:])
        ):
            raise Refused(_UNCLEAR)
        yield Grid(
            list(range(index, index + n + 1)),
            head,
            centers,
            pitch,
            max(w.right for w in columns[-1]),
            spaced=True,
        )


def _list_excerpt(frame, layout, budget):
    """Read only a continuous run of repeated two-column rows without headers."""
    candidates = [
        (i, parts) for i, line in enumerate(layout) if (parts := _list_line(line))
    ]
    if not 3 <= len(candidates) <= _MAX_ROWS:
        raise Refused(_UNCLEAR)
    indices, parts = zip(*candidates)
    if indices[-1] - indices[0] + 1 != len(parts):
        raise Refused(_UNCLEAR)
    keys, left, right = zip(*parts)
    if len(set(keys)) < 2:
        raise Refused(_UNCLEAR)
    for a, b in zip(left, right):
        if any(re.search(r"[@<>]", w.text) for w in a):
            raise Refused(_UNCLEAR)
        source = " ".join(w.text for w in a + b)
        if looks_secret(source) or re.search(r"\d{4}|[\\/]", source):
            raise Refused(_UNCLEAR)
        if any(
            w.y < 1 or w.bottom >= frame.height or w.x < 1 or w.right >= frame.width
            for w in a + b
        ):
            raise Refused(_UNCLEAR)
    centers = [line[0].center for line in left]
    pitch = median(b - a for a, b in zip(centers, centers[1:]))
    if not 10 <= pitch <= 50 or any(
        abs(b - a - pitch) > pitch * 0.2 for a, b in zip(centers, centers[1:])
    ):
        raise Refused(_UNCLEAR)
    for col in (left, right):
        starts = [line[0].x for line in col]
        if max(starts) - min(starts) > pitch * 0.5:
            raise Refused(_UNCLEAR)
    box = (
        max(0, min(row[0].x for row in left) - 5),
        max(0, round(centers[0] - pitch * 0.55)),
        min(frame.width, max(row[-1].right for row in right) + 5),
        min(frame.height, round(centers[-1] + pitch * 0.55)),
    )
    if box[2] - box[0] > 960 or box[3] - box[1] > 720:
        raise Refused(_UNCLEAR)
    if any(
        w.y < box[1] or w.bottom > box[3]
        for col in (left, right)
        for row in col
        for w in row
    ):
        raise Refused(_UNCLEAR)
    divided = _divided(frame, box, left, right)
    crop = frame.crop(box)
    readings = []
    for scale in (1.9, 2.25):
        budget()
        lines = _layout(_words(crop, scale))
        if len(lines) != len(keys):
            raise Refused(_UNCLEAR)
        values = []
        for i, line in enumerate(lines):
            match = _list_line(line)
            if (
                not match
                or match[0] != keys[i]
                or abs(line[0].center + box[1] - centers[i]) > pitch * 0.25
            ):
                raise Refused(_UNCLEAR)
            _, a, b = match
            if abs(b[0].x + box[0] - right[i][0].x) > pitch * 0.5:
                raise Refused(_UNCLEAR)
            if abs(a[0].x + box[0] - left[i][0].x) > pitch * 1.5:
                raise Refused(_UNCLEAR)
            title = " ".join(w.text for w in a)
            label = " ".join(w.text for w in b)
            # Never return an address with a display name.
            label = re.sub(r" <[^<>\s]+@[^<>\s]+>$", "", label)
            original = " ".join(w.text for w in right[i])
            if any(c in original for c in "@<>") and (
                not re.fullmatch(r"[^@<>]+ <[^<>\s]+@[^<>\s]+>", original)
                or label != original.split(" <", 1)[0]
            ):
                raise Refused(_UNCLEAR)
            if not _safe(title + " " + label) or len(label) > 32:
                raise Refused(_UNCLEAR)
            values.append([title] if divided else [title, label])
        readings.append(values)
    budget()
    if readings[0] != readings[1]:
        raise Refused(_UNCLEAR)
    return {
        "columns": ["Left"] if divided else ["Left", "Right"],
        "rows": readings[0],
        "nearby_labels": [],
        "excerpt": True,
    }, box


def read(frame, check):
    """Return a limited structured observation and the region to recheck."""
    start = time.monotonic()
    if frame.width * frame.height > 16_000_000:
        raise Refused(_UNCLEAR)

    def budget():
        check()
        if time.monotonic() - start > 4.5:
            raise Refused("Reading the window took too long. Try a smaller view.")

    budget()
    layout = _layout(_words(frame))
    budget()
    grids = list(_grids(layout))
    if not grids:
        grids = list(_spaced_grids(frame, layout))
    if not grids:
        return _list_excerpt(frame, layout, budget)
    if len(grids) != 1:
        raise Refused(_UNCLEAR)
    grid = grids[0]
    headings = [w.text for w in grid.headings]
    if not _safe(" ".join(headings)):
        raise Refused(_UNCLEAR)
    cells, spelling, bounds = _cut(frame, grid, layout)
    passes = []
    for space, scale in ((0.375, 1.9), (0.34, 1.65), (0.375, 2.4)):
        budget()
        passes.append(_pass(cells, max(5, round(grid.pitch * space)), scale))
    budget()
    rows = [[_choose(col) for col in zip(*lines)] for lines in zip(*passes)]
    # Only use the original spelling in that same cell, including its case.
    for row, original in zip(rows, spelling):
        for i, value in enumerate(original):
            if grid.spaced and value and value.casefold() != row[i].casefold():
                raise Refused(_UNCLEAR)
            if looks_secret(value):
                raise Refused(_UNCLEAR)
            if value.casefold() == row[i].casefold():
                row[i] = value
    if not all(_safe(" ".join(row)) for row in rows) or not any(
        any(c.isdigit() for c in cell) for row in rows for cell in row
    ):
        raise Refused(_UNCLEAR)
    # Bind even initially blank caption space so a new deadline, status or
    # row appearing between the two observations invalidates this read.
    region = (
        bounds[0],
        max(0, bounds[1] - 6 * grid.pitch),
        min(frame.width, bounds[2] + _SIDE_PITCHES * grid.pitch),
        min(frame.height, bounds[3] + 4 * grid.pitch),
    )
    labels, incomplete = _captions(layout, grid, region)
    table = {"columns": headings, "rows": rows, "nearby_labels": labels}
    if incomplete:
        table["incomplete_labels"] = True
    hints = _digit_hints(cells, rows)
    if hints:
        table["possible_digits"] = hints
    # Also recheck the narrow margins used to rule out continuations.
    border = round(grid.pitch * 1.15) + 1
    return table, (
        max(0, region[0] - (_SIDE_PITCHES * grid.pitch if grid.spaced else border)),
        region[1],
        min(frame.width, region[2] + border),
        region[3],
    )
