# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Clean up Arabic text extracted from PDFs so it matches what people type."""

import re
import unicodedata
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from gaia.rag.pdf_utils import PageDamage

# Arabic Presentation Forms-A and -B: per-position glyph codes many PDF writers
# (Word, Chrome) emit instead of base letters. Chrome also reports some kanji
# as the CJK radical that looks the same (日 as U+2F47).
_PRESENTATION_FORMS = re.compile("[\u2e80-\u2fdf\ufb50-\ufdff\ufe70-\ufefe]+")

_ARABIC_YEH = "ي"
_SHARED_GLYPH_LETTERS = str.maketrans({"ی": _ARABIC_YEH, "ھ": "ه"})

# The Arabic block holds digits too; those read left to right.
_ARABIC_LETTER = re.compile("[؀-ٟ٪٭-ۯۺ-ۿﭐ-﷿ﹰ-﻾]")
_LATIN_LETTER = re.compile("[A-Za-z]")
_LTR_RUN = re.compile(r"[0-9A-Za-z٠-٩۰-۹]")

# pypdf reverses these as right-to-left text, but numbers are drawn left to right.
_ARABIC_INDIC_NUMBER = re.compile("[٠-٩۰-۹]+(?:[٫٬][٠-٩۰-۹]+)*")
# A hyphen or plus between numbers after Arabic words does not join them, so
# each number is its own run and the runs are laid out right to left.
_RUN_SEPARATORS = frozenset("-+−–")
_NUMBER_PIECE = re.compile(r"[0-9٠-٩۰-۹](?:[0-9٠-٩۰-۹.,٫٬]*[0-9٠-٩۰-۹])?")
_LATIN_EDGE = re.compile("[A-Za-z]")

_CLOSING_MARKS = ".,:;!?%)،؛؟٪"
_SHOW_TEXT_OPERATORS = (b"Tj", b"TJ", b"'", b'"')

# Points two text pieces' baselines can differ by and still sit on one line.
_SAME_LINE_PT = 2.0


def extract_pdf_page_text(page, damage: Optional["PageDamage"] = None) -> str:
    """A pypdf page's text, with right-to-left lines put in reading order.

    *damage*, from ``check_page_content``, learns what the text lost on the way.
    """
    pieces = []
    starts = []
    in_show = [False]

    def before_operator(operator, operands, cm, tm):
        if damage is not None:
            damage.before_operator(operator, operands)
        in_show[0] = operator in _SHOW_TEXT_OPERATORS
        if in_show[0]:
            starts.append(_device_position(cm, tm))

    def after_operator(operator, _operands, _cm, _tm):
        damage.after_operator(operator)

    # pypdf's own text position lags a piece behind, so take it from the operator.
    def collect(text, _cm, _tm, _font, _size):
        # A piece is flushed as the next show operator starts; that one is not in it.
        finished = starts[:-1] if in_show[0] else starts[:]
        del starts[: len(finished)]
        if text.strip() and finished:
            pieces.append((*finished[0], text))

    visitors = {} if damage is None else {"visitor_operand_after": after_operator}
    text = (
        page.extract_text(
            visitor_operand_before=before_operator, visitor_text=collect, **visitors
        )
        or ""
    )
    if damage is not None:
        damage.check_limits()
    return _repair_visual_order_lines(text, pieces) if pieces else text


def _device_position(cm, tm) -> tuple:
    return (
        tm[4] * cm[0] + tm[5] * cm[2] + cm[4],
        tm[4] * cm[1] + tm[5] * cm[3] + cm[5],
    )


def _repair_visual_order_lines(text: str, pieces: list) -> str:
    """Reverse the lines a PDF writer stored left to right on the page.

    Chrome and InDesign store an Arabic line's runs in on-screen order, so the
    text reads from its last clause and a number lands beside the wrong words.
    """
    start = 0
    # Lines come in text order; a phrase repeated down the page is not the same line.
    cursor = 0
    for end in range(1, len(pieces) + 1):
        if end < len(pieces) and abs(pieces[end][1] - pieces[start][1]) < _SAME_LINE_PT:
            continue
        line = pieces[start:end]
        start = end
        stored = re.compile(r"\s*".join(re.escape(piece[2].strip()) for piece in line))
        # pypdf now and then emits a line ahead of its place, so look back too.
        found = stored.search(text, cursor) or stored.search(text)
        if found is None:
            continue
        in_order = found.start() >= cursor
        if _is_visual_order(line):
            reading = _reading_order(line)
        else:
            reading = _numbers_put_back(found.group(), line)
        text = text[: found.start()] + reading + text[found.end() :]
        if in_order:
            cursor = found.start() + len(reading)
        else:
            cursor += len(reading) - len(found.group())
    return text


def _is_visual_order(line: list) -> bool:
    """True when every step between Arabic and a number moves left to right."""
    joined = "".join(piece[2] for piece in line)
    if len(_ARABIC_LETTER.findall(joined)) <= len(_LATIN_LETTER.findall(joined)):
        return False

    previous_x = None
    previous_arabic = False
    moved_right = False
    for x, _y, piece_text in line:
        arabic = bool(_ARABIC_LETTER.search(piece_text))
        # Quote marks and full stops sit either side of a run in any writer.
        if not arabic and not _LTR_RUN.search(piece_text):
            continue
        if previous_x is not None and arabic != previous_arabic:
            if x < previous_x:
                return False
            moved_right = True
        previous_x, previous_arabic = x, arabic
    return moved_right


def _numbers_in_order(text: str) -> str:
    return _ARABIC_INDIC_NUMBER.sub(lambda m: m.group()[::-1], text)


def _numbers_put_back(stored: str, line: list) -> str:
    """``stored`` with each piece's Arabic-Indic numbers back in reading order.

    Piece by piece, because pypdf reverses within one drawn string only.
    """
    rebuilt, at = "", 0
    for _x, _y, raw in line:
        piece = raw.strip()
        found = stored.find(piece, at)
        if not piece or found < 0:
            continue
        rebuilt += stored[at:found] + _numbers_in_order(piece)
        at = found + len(piece)
    return rebuilt + stored[at:]


def _reading_order(line: list) -> str:
    """Join a visual-order line right to left, keeping numbers left to right."""
    # Each part is a list of runs in page order; a hyphenated date has several.
    parts: list[list[str]] = []
    for index, (_x, _y, raw) in enumerate(line):
        piece = _numbers_in_order(raw.strip())
        previous = line[index - 1][2] if index else ""
        following = line[index + 1][2] if index + 1 < len(line) else ""
        last = parts[-1][-1] if parts else ""
        # Only when the run so far is a bare number; after a Latin word the
        # hyphen joins one left-to-right run.
        between_numbers = (
            piece in _RUN_SEPARATORS
            and _NUMBER_PIECE.fullmatch(last)
            and _NUMBER_PIECE.fullmatch(previous.strip())
            and _NUMBER_PIECE.fullmatch(following.strip())
        )
        in_number = (
            not _LTR_RUN.search(piece)
            and not _ARABIC_LETTER.search(piece)
            and _LTR_RUN.search(previous)
            and _LTR_RUN.search(following)
            and not _ARABIC_LETTER.search(previous + following)
        )
        continues_number = (
            parts
            and _LTR_RUN.search(piece)
            and not _ARABIC_LETTER.search(piece + last)
            and (_LTR_RUN.search(last) or last in _RUN_SEPARATORS)
        )
        if between_numbers or (
            continues_number
            and last in _RUN_SEPARATORS
            and len(parts[-1]) > 1
            and _NUMBER_PIECE.fullmatch(piece)
        ):
            parts[-1].append(piece)
        elif in_number:
            parts[-1][-1] += piece
        elif continues_number:
            # Chrome draws each Latin word alone and drops the space between them.
            spaced = _LATIN_EDGE.match(last[-1:]) and _LATIN_EDGE.match(piece[:1])
            parts[-1][-1] += f" {piece}" if spaced else piece
        else:
            parts.append([piece])

    joined = ""
    for runs in reversed(parts):
        part = "".join(reversed(runs))
        joined += part if not joined or part[0] in _CLOSING_MARKS else f" {part}"
    return joined


def normalize_arabic_pdf_text(text: str) -> str:
    """Map Arabic presentation-form glyphs to base letters (U+FEFB -> "لا"),
    and CJK radicals to the kanji they stand in for (U+2F47 -> "日").

    Only those code points are touched; NFKC on the whole string would also
    rewrite unrelated characters such as "²" or "ﬁ". Fonts share one glyph for
    Arabic and Persian medial yeh and heh, so some writers (Chrome) report the
    Persian letter mid-word; a page holding an Arabic yeh is not Persian, so
    those letters are put right there and left alone on Persian pages.
    """
    text = _PRESENTATION_FORMS.sub(
        lambda m: unicodedata.normalize("NFKC", m.group()), text
    )
    return text.translate(_SHARED_GLYPH_LETTERS) if _ARABIC_YEH in text else text
