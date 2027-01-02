# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Do the figures in the files this turn wrote rest on what its tools saw?

The answer checks in :mod:`gaia.agents.base.grounding` read the chat reply
only, so a price invented inside ``run_python`` and saved to ``bom.xlsx``
went unseen. This reads each deliverable the turn wrote — text formats and
the cells of .xlsx/.docx/.pptx, bounded in size — and finds its money,
percentages and unit quantities. Each must appear in a tool result this turn,
an input file, or the conversation, or follow from ones that do: a line
total, a column sum, a share, a per-unit split. A figure the file itself
marks as an estimate is left alone.

Evidence is what tools *returned*, never what the call sent: a search that
echoes its query, a script's own literals, and reading back the file this
turn wrote prove nothing about where a figure came from.

A finding only reaches the answer's "not confirmed" note. The model is never
asked to change the file, so a false positive cannot damage a correct
deliverable, and nothing here edits it.
"""

from __future__ import annotations

import ast
import builtins
import csv
import decimal
import functools
import io
import json
import logging
import math
import os
import re
import string
import sys
import zipfile
from dataclasses import dataclass
from types import MappingProxyType
from typing import (
    Any,
    Collection,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from gaia.agents.base.claims import admits_unverified
from gaia.agents.base.egress import arg_strings
from gaia.agents.base.grounding import (
    _EXEC_WORDS,
    _MAGNITUDES,
    _TABLE_RULE,
    Finding,
    _args_text,
    _Corpus,
    _has,
    _name,
    _ran,
    _rounds_to,
    _Value,
    _value,
    evidence_text,
)

logger = logging.getLogger(__name__)

FILE = "file"

#: Formats whose figures are read; anything else is not a deliverable here.
DELIVERABLE_SUFFIXES = frozenset(
    {".md", ".markdown", ".txt", ".csv", ".tsv", ".json", ".xlsx", ".docx", ".pptx"}
)
MAX_FILE_BYTES = 5_000_000
MAX_TEXT_CHARS = 400_000
MAX_ROWS = 2_000
MAX_COLS = 40
MAX_SHEETS = 10
MAX_CLAIMS = 200
#: Values named per file in the correction and the note.
_SHOWN = 5
#: Room the listed figures may take, so the note's own cap never cuts one.
_SHOWN_CHARS = 60


@dataclass
class Block:
    """A table (``header`` + rows of cells) or prose (one-cell rows)."""

    rows: List[List[str]]
    header: Optional[List[str]] = None
    table: bool = False


# ---------------------------------------------------------------------------
# Reading a file into blocks
# ---------------------------------------------------------------------------

_PURE_NUMBER = re.compile(r"^\s*-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*$")


def _table(rows: List[List[str]]) -> Block:
    """A table whose header is its first row of labels, if one comes early."""
    rows = [r[:MAX_COLS] for r in rows[:MAX_ROWS] if any(c.strip() for c in r)]
    for index, row in enumerate(rows[:5]):
        filled = [c for c in row if c.strip()]
        if len(filled) >= 2 and not any(_PURE_NUMBER.match(c) for c in filled):
            return Block(rows[:index] + rows[index + 1 :], row, True)
    return Block(rows, None, True)


def _md_cells(line: str) -> List[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _markdown_blocks(text: str) -> List[Block]:
    blocks: List[Block] = []
    prose: List[List[str]] = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        rule = index + 1 < len(lines) and _TABLE_RULE.match(lines[index + 1])
        if line.strip().startswith("|") and rule:
            header = _md_cells(line)
            index += 2
            rows = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                rows.append(_md_cells(lines[index]))
                index += 1
            blocks.append(Block(rows[:MAX_ROWS], header, True))
            continue
        if line.strip():
            prose.append([line])
        index += 1
    if prose:
        blocks.insert(0, Block(prose[:MAX_ROWS]))
    return blocks


def _scalar(value: Any) -> bool:
    return value is None or isinstance(value, (str, int, float, bool))


def _json_cell(value: Any) -> str:
    return "" if value is None else str(value)


def _json_blocks(data: Any, out: List[Block], depth: int = 0) -> None:
    if depth > 20 or len(out) > 500:
        return
    if isinstance(data, list):
        dicts = [d for d in data[:MAX_ROWS] if isinstance(d, dict)]
        keys = list(dict.fromkeys(k for d in dicts for k, v in d.items() if _scalar(v)))
        if keys:
            out.append(
                Block(
                    [[_json_cell(d.get(k)) for k in keys] for d in dicts],
                    [str(k) for k in keys],
                    True,
                )
            )
        strings = [[s] for s in data[:MAX_ROWS] if isinstance(s, str)]
        if strings:
            out.append(Block(strings))
        for item in data[:MAX_ROWS]:
            children = item.values() if isinstance(item, dict) else [item]
            for child in children:
                if not _scalar(child):
                    _json_blocks(child, out, depth + 1)
    elif isinstance(data, dict):
        keys = [k for k, v in data.items() if _scalar(v)]
        if keys:
            out.append(
                Block(
                    [[_json_cell(data[k]) for k in keys]], [str(k) for k in keys], True
                )
            )
        for value in data.values():
            if not _scalar(value):
                _json_blocks(value, out, depth + 1)


def text_blocks(text: str, suffix: str) -> List[Block]:
    """*text* as blocks, read the way its *suffix* says."""
    text = text[:MAX_TEXT_CHARS]
    if suffix in (".csv", ".tsv"):
        delimiter = "\t" if suffix == ".tsv" else ","
        try:
            rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        except csv.Error:
            return _markdown_blocks(text)
        return [_table(rows)] if rows else []
    if suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return _markdown_blocks(text)
        out: List[Block] = []
        _json_blocks(data, out)
        return out
    return _markdown_blocks(text)


def _format_decimals(section: str, value: Any) -> int:
    match = re.search(r"\.(0+)", section)
    if match:
        return len(match.group(1))
    if isinstance(value, float) and not value.is_integer():
        digits = repr(value)
        if "e" in digits or "." not in digits:
            return 2
        return min(len(digits.split(".", 1)[1]), 4)
    return 0


def _xlsx_cell(cell: Any) -> str:
    value = cell.value
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    section = (getattr(cell, "number_format", None) or "General").split(";")[0]
    if "%" in section:
        return f"{value * 100:.{_format_decimals(section, value * 100)}f}%"
    decimals = _format_decimals(section, value)
    text = f"{value:,.{decimals}f}" if "," in section else f"{value:.{decimals}f}"
    symbol = re.search(r"[$€£¥]", section)
    return symbol.group(0) + text if symbol else text


def _xlsx_blocks(path: str) -> List[Block]:
    import openpyxl  # pylint: disable=import-outside-toplevel

    # Formulas stay formulas: a computed cell is derived by construction.
    book = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        blocks = []
        for sheet in book.worksheets[:MAX_SHEETS]:
            rows = [
                [_xlsx_cell(c) for c in row]
                for row in sheet.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS)
            ]
            if any(any(r) for r in rows):
                blocks.append(_table(rows))
        return blocks
    finally:
        book.close()


def _docx_blocks(path: str) -> List[Block]:
    from docx import Document  # pylint: disable=import-outside-toplevel

    document = Document(path)
    prose = [[p.text] for p in document.paragraphs[: MAX_ROWS * 2] if p.text.strip()]
    blocks = [Block(prose)] if prose else []
    for table in document.tables[:50]:
        rows = [[c.text for c in r.cells[:MAX_COLS]] for r in table.rows[:MAX_ROWS]]
        if rows:
            blocks.append(_table(rows))
    return blocks


def _pptx_blocks(path: str) -> List[Block]:
    from pptx import Presentation  # pylint: disable=import-outside-toplevel

    blocks = []
    for slide in list(Presentation(path).slides)[:200]:
        prose = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                for paragraph in shape.text_frame.paragraphs:
                    text = "".join(run.text for run in paragraph.runs)
                    if text.strip():
                        prose.append([text])
            if getattr(shape, "has_table", False):
                rows = [[c.text for c in r.cells] for r in shape.table.rows]
                if rows:
                    blocks.append(_table(rows))
        if prose:
            blocks.append(Block(prose))
    return blocks


_OFFICE_SUFFIXES = (".xlsx", ".docx", ".pptx")


def read_blocks(path: str) -> List[Block]:
    """The figures-bearing content of the file at *path*, bounded in size.

    ``[]`` for an unsupported, oversized or unreadable file, logged: this is
    an advisory check and must never fail the turn.
    """
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in DELIVERABLE_SUFFIXES:
        return []
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            logger.info(
                "Not checking figures in %s: larger than %d bytes", path, MAX_FILE_BYTES
            )
            return []
        if suffix in _OFFICE_SUFFIXES and not zipfile.is_zipfile(path):
            # Text saved under an Office name: python-docx and python-pptx raise
            # their own error class for it, which the handlers below don't name.
            logger.warning("Not checking figures in %s: not an Office file", path)
            return []
        if suffix == ".xlsx":
            return _xlsx_blocks(path)
        if suffix == ".docx":
            return _docx_blocks(path)
        if suffix == ".pptx":
            return _pptx_blocks(path)
        with open(path, encoding="utf-8", errors="replace") as handle:
            return text_blocks(handle.read(MAX_TEXT_CHARS), suffix)
    except ImportError as error:
        logger.info("Not checking figures in %s: %s is not installed", path, error.name)
    except Exception as error:  # a parser's own error class: the check is advisory
        logger.warning(
            "Could not read %s to check its figures: %s: %s",
            path,
            type(error).__name__,
            error,
        )
    return []


def blocks_text(blocks: Sequence[Block]) -> str:
    """*blocks* as plain lines, cells joined by `` | `` so rows stay tabular."""
    lines = []
    for block in blocks:
        if block.header:
            lines.append("| " + " | ".join(block.header) + " |")
        lines.extend("| " + " | ".join(row) + " |" for row in block.rows)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Which tool calls and files point at inputs
# ---------------------------------------------------------------------------

_PATH_ARGS = ("file_path", "path", "input_path", "source", "filename", "file")


def input_paths(records: Sequence[Dict[str, Any]]) -> List[str]:
    """Deliverable-format files this turn's tools were pointed at, in order.

    Path arguments, plus string literals in code a tool ran — a script that
    reads ``prices.csv`` makes that file an input even if nothing printed it.
    """
    found: List[str] = []
    for record in records:
        if not _ran(record) or record.get("failed"):
            continue
        args = record.get("args") or {}
        if not isinstance(args, dict):
            continue
        for key in _PATH_ARGS:
            if isinstance(args.get(key), str):
                found.append(args[key])
        code = args.get("code")
        if isinstance(code, str):
            tree = _parsed(code)
            if tree is None:
                continue
            found.extend(
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "\n" not in node.value
                and len(node.value) < 1024
            )
    return [
        p
        for p in dict.fromkeys(found)
        if "\x00" not in p and os.path.splitext(p)[1].lower() in DELIVERABLE_SUFFIXES
    ]


# ---------------------------------------------------------------------------
# Figures in the file
# ---------------------------------------------------------------------------

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CODES = r"USD|EUR|GBP|CAD|AUD|JPY|CHF|CNY|INR"
_SYMBOLS = r"US\$|C\$|A\$|\$|€|£|¥"
_MAG = r"(?i:thousand|million|billion|trillion|mil|mn|mm|bn|tn|[kmbt])(?!\w)"
_MONEY = re.compile(
    rf"(?:{_SYMBOLS}|\b(?:{_CODES})\s?)\s?(?P<a>{_NUM})(?:\s?(?P<ma>{_MAG}))?"
    rf"|(?<![\w.,])(?P<b>{_NUM})(?:\s?(?P<mb>{_MAG}))?"
    rf"\s?(?:€|£|\b(?:{_CODES})\b|(?i:\s?(?:dollars?|euros?)\b))"
)
#: "$3–5M", "$3M-$5M", "$3 to 5 million": both ends take the closing scale.
_MONEY_RANGE = re.compile(
    rf"(?:{_SYMBOLS})\s?(?P<lo>{_NUM})(?:\s?(?P<lomag>{_MAG}))?"
    rf"\s?(?:-|–|—|to)\s?(?:{_SYMBOLS})?\s?(?P<hi>{_NUM})\s?(?P<mag>{_MAG})"
)
_WORD_UNITS = (
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_WORD_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
#: "twelve percent", "twenty-five per cent", "three million dollars".
_WORD_FIGURE = re.compile(
    rf"\b(?P<w>(?:{'|'.join(_WORD_TENS)})(?:[- ](?:{'|'.join(_WORD_UNITS[1:10])}))?"
    rf"|{'|'.join(sorted(_WORD_UNITS, key=len, reverse=True))})\s+"
    r"(?:(?P<pct>percent|per\s+cent)\b|(?P<mag>thousand|million|billion)\b"
    r"(?P<cur>\s+(?:dollars?|euros?)\b)?)",
    re.I,
)


def _magnitude_value(number: str, magnitude: Optional[str]) -> _Value:
    """*number* scaled by *magnitude*; its precision scales with it.

    "$14.5M" is 14,500,000 to the nearest 100,000, so a source saying
    "$14,500,000" (or "$14,480,000") supports it.
    """
    value = _value(number)
    scale = _MAGNITUDES.get((magnitude or "").lower())
    if not scale or value.number is None:
        return value
    places = value.decimals - round(math.log10(scale))
    return _Value(_plain(value.number * scale), value.number * scale, places)


def _plain(number: float) -> str:
    return f"{number:.6f}".rstrip("0").rstrip(".")


def _word_number(word: str) -> int:
    parts = re.split(r"[- ]", word.lower())
    total = 0
    for part in parts:
        if part in _WORD_TENS:
            total += 20 + 10 * _WORD_TENS.index(part)
        elif part in _WORD_UNITS:
            total += _WORD_UNITS.index(part)
    return total


def _spelled_out(text: str) -> str:
    """*text* with each scaled or spelled-out figure also written in full.

    "$14.5 million" gains "($14500000)" and "twelve percent" gains "(12%)", so
    a file that writes the other form finds it.
    """
    if not text:
        return text

    def full(match: re.Match) -> str:
        groups = match.groupdict()
        if "lo" in groups:
            mag = groups["lomag"] or groups["mag"]
            lo = _magnitude_value(groups["lo"], mag).text
            hi = _magnitude_value(groups["hi"], groups["mag"]).text
            return f"{match.group(0)} (${lo} ${hi})"
        number = groups.get("a") or groups.get("b")
        mag = groups.get("ma") or groups.get("mb")
        if not mag:
            return match.group(0)
        return f"{match.group(0)} (${_magnitude_value(number, mag).text})"

    def words(match: re.Match) -> str:
        number = _word_number(match.group("w"))
        if match.group("pct"):
            return f"{match.group(0)} ({number}%)"
        scaled = _plain(number * _MAGNITUDES[match.group("mag").lower()])
        return f"{match.group(0)} ({'$' if match.group('cur') else ''}{scaled})"

    text = _MONEY_RANGE.sub(full, text)
    text = _MONEY.sub(full, text)
    return _WORD_FIGURE.sub(words, text)


_PERCENT = re.compile(rf"(?<![\w.,])({_NUM})\s?%")
_UNIT = re.compile(
    rf"(?<![\w.,])({_NUM})\s?(kW|mW|W|mV|V|mAh|Ah|mA|A|GHz|MHz|kHz|Hz|TB|GB|MB|KB|kB|"
    r"Gbps|Mbps|ms|µs|ns|°C|mm|cm|kg)(?![\w/])"
)
_ANY_NUMBER = re.compile(rf"(?<![\w.,])(?:{_NUM})(?![\w]|\.\d)")
#: A column of money: "Unit price", "Line total (USD)", "Cost $".
_MONEY_HEADER = re.compile(
    r"price|cost|total|amount|subtotal|budget|fee|msrp|spend|revenue|usd|eur|gbp|[$€£]",
    re.I,
)
#: ...unless it counts or measures something else: "Total qty", "Total time (s)".
_COUNT_HEADER = re.compile(
    r"qty|quantity|\bunits\b|\bcount\b|\bpcs\b|hours|%|percent|#|number of|time|"
    r"\bsecs?\b|seconds|\bms\b|duration|size|bytes|weight|tokens|score",
    re.I,
)
#: The file itself says the figure is not confirmed.
_MARKER = re.compile(
    r"\b(?:est\.?|estimated?|estimates?|approx\.?|approximate(?:ly)?|unverified|"
    r"not\s+verified|unconfirmed|assumed|assumption|tbd|tbc|placeholder|ballpark|"
    r"indicative)(?!\w)|~|≈",
    re.I,
)
#: "All prices are estimates", "Figures below are unverified".
_BLANKET = re.compile(
    r"\b(?:all|these|the|listed|above|below)\s+(?:\w+\s+){0,2}"
    r"(?:prices?|costs?|values?|figures?|numbers?|amounts?|totals?)\b[^.\n]{0,60}?"
    r"\b(?:estimat\w*|unverified|not\s+verified|approximat\w*|indicative|placeholders?)",
    re.I,
)


@dataclass
class _Claim:
    #: ``"money"``, ``"percent"``, or the unit symbol.
    kind: str
    value: _Value
    shown: str
    #: The column or paragraph it sits in, and its place there.
    seq: Tuple[int, int]
    pos: int
    row: int
    #: The file says it is an estimate: never reported, still an operand.
    marked: bool = False
    #: Another reading of the same text: "14.5mm" may be millimetres or
    #: millions in a finance memo.
    alt: Optional[_Value] = None
    #: Leave unrecognized or ambiguous conversions to the ordinary figure checks.
    conversion_sourced: Optional[bool] = None


def _number(text: str) -> float:
    return float(text.replace(",", ""))


def _scan(blocks: Sequence[Block]) -> Tuple[List[_Claim], List[List[float]], List[str]]:
    """``(claims, numbers per row, every plain number's text)``."""
    claims: List[_Claim] = []
    rows: List[List[float]] = []
    plain: List[str] = []
    for b, block in enumerate(blocks):
        header = block.header or []
        money_cols = {
            j
            for j, h in enumerate(header)
            if _MONEY_HEADER.search(h) and not _COUNT_HEADER.search(h)
        }
        marked_cols = {j for j, h in enumerate(header) if _MARKER.search(h)}
        place = 0
        for i, row in enumerate(block.rows):
            row_text = " | ".join(row)
            numbers = _ANY_NUMBER.findall(row_text)
            plain.extend(numbers)
            rows.append([_number(n) for n in numbers])
            row_marked = bool(_MARKER.search(row_text))
            for j, cell in enumerate(row):
                if cell.lstrip().startswith("="):
                    continue
                for kind, value, shown in _cell_figures(cell, j in money_cols):
                    if not shown:
                        shown = f"{value.text} ({header[j].strip()})"
                    pos = i if block.table else place
                    place += 1
                    seq = (b, j if block.table else -1)
                    marked = row_marked or j in marked_cols
                    alt = (
                        _magnitude_value(value.text, "mm")
                        if kind == "mm" and shown.endswith("mm")
                        else None
                    )
                    claims.append(
                        _Claim(kind, value, shown, seq, pos, len(rows) - 1, marked, alt)
                    )
    return claims[:MAX_CLAIMS], rows, plain


def _cell_figures(cell: str, money_column: bool) -> List[Tuple[str, _Value, str]]:
    """``(kind, value, shown)`` per figure in *cell*; ``shown`` is ``""`` for a
    bare number in a money column, which the caller labels with the header.

    A scale after a money figure ("$14.5M", "$500k") is part of its value.
    """
    figures: List[Tuple[str, _Value, str]] = []
    taken: List[Tuple[int, int]] = []
    for m in _MONEY_RANGE.finditer(cell):
        mag = m.group("lomag") or m.group("mag")
        figures.append(("money", _magnitude_value(m.group("lo"), mag), m.group(0)))
        figures.append(
            ("money", _magnitude_value(m.group("hi"), m.group("mag")), m.group(0))
        )
        taken.append(m.span())
    for m in _MONEY.finditer(cell):
        if any(start <= m.start() < end for start, end in taken):
            continue
        number = m.group("a") or m.group("b")
        mag = m.group("ma") or m.group("mb")
        figures.append(("money", _magnitude_value(number, mag), m.group(0).strip()))
        taken.append(m.span())
    if not figures and money_column and _PURE_NUMBER.match(cell):
        figures.append(("money", _value(cell.strip()), ""))
    figures += [
        ("percent", _value(m.group(1), "%"), m.group(0).strip())
        for m in _PERCENT.finditer(cell)
    ]
    figures += [
        (m.group(2), _value(m.group(1)), m.group(0).strip())
        for m in _UNIT.finditer(cell)
        if not any(start <= m.start() < end for start, end in taken)
    ]
    return figures


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------

_WRITE_WORDS = (
    "write",
    "edit",
    "save",
    "create",
    "append",
    "export",
    "replace",
    "insert",
)
_MONEY_WORDS = re.compile(
    r"price|pricing|cost|msrp|subtotal|quote|\bfee\b|usd|eur|gbp", re.I
)
#: A data row: CSV (commas, never ", " as prose has), tabs, or a pipe table.
_TABULAR = re.compile(r"^(?!.*, )[^,]+,|\t|\|.*\|")


def _money_evidence(text: str) -> str:
    """The numbers in *text* that can be a price.

    Tagged with a currency, on a short line that talks about price, in a
    data row (CSV, tab, pipe table), or the value under a ``price`` key. A
    datasheet's "60 Hz" is not a source for $60.
    """
    text = _spelled_out(text)
    parts = [m.group("a") or m.group("b") for m in _MONEY.finditer(text)]
    previous = ""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if len(stripped) <= 400 and _TABULAR.search(stripped):
            parts.append(stripped)
        elif len(stripped) <= 200 and _MONEY_WORDS.search(stripped):
            parts.append(stripped)
        elif _PURE_NUMBER.match(stripped) and _MONEY_WORDS.search(previous):
            parts.append(stripped)
        previous = stripped
    return "\n".join(parts)


def _basename(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1].lower()


#: Calls that bring a file into a script; each must name it as a literal.
_PY_READERS = {
    "open",
    "read_csv",
    "read_excel",
    "read_json",
    "read_table",
    "read_parquet",
    "load_workbook",
    "Path",
    "PdfReader",
    "Document",
    "Presentation",
    "loadtxt",
    "genfromtxt",
}
#: Ways a script reaches data without naming a file the turn read.
_PY_UNSEEN = {
    "glob",
    "iglob",
    "rglob",
    "listdir",
    "scandir",
    "walk",
    "iterdir",
    "requests",
    "urllib",
    "urlopen",
    "httpx",
    "subprocess",
    "system",
    "popen",
    "environ",
    "getenv",
    "input",
    "stdin",
    "sqlite3",
    "eval",
    "exec",
    "compile",
}
#: The largest figure a script may type itself: a count, an index, a rounding.
_SMALL_INT = 10
#: ``5,000`` is one number, not a 5 and a 0.
_DIGITS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
#: Type names such as ``'int64'`` or ``'float32'``: no figure.
_DTYPE = re.compile(
    r"(?:u?int|float|complex|Int|UInt|Float)(?:8|16|32|64|128)"
    r"|(?:datetime|timedelta)64(?:\[\w+\])?"
)
#: ``%10.2f`` and ``{:>12}`` size a column; they type no figure.
_FORMAT_DIRECTIVE = re.compile(
    r"%[-+ #0]*\d*(?:\.\d+)?[sdifeEgGxXr%]|\{[\w.\[\]]*(?:![rsa])?(?::[^{}]*)?\}"
)
#: Builtins that turn literals into a figure: ``int('9' + '5')``, ``ord('_')``.
_PY_FOLDERS = {
    "int",
    "float",
    "str",
    "Decimal",
    "ord",
    "chr",
    "len",
    "abs",
    "round",
    "sum",
    "max",
    "min",
}
_PY_OPEN_MODULES = {"io", "codecs"}
#: Calls whose literal arguments pick rows or dates, never a figure the
#: script outputs: ``head(20)``, ``nlargest(25, ...)``, ``date(2026, 3, 1)``.
_PY_SELECTORS = {
    "head",
    "tail",
    "nlargest",
    "nsmallest",
    "sample",
    "quantile",
    "between",
    "isin",
    "startswith",
    "endswith",
    "date",
    "datetime",
    "Timestamp",
    "to_datetime",
    "strptime",
    "strftime",
    "fromisoformat",
    "date_range",
    "period_range",
    "Period",
    "DateOffset",
    "timedelta",
}
#: An ISO date in a string names a day, not an amount.
_DATE_TEXT = re.compile(
    r"(?<![\d-])(?:19|20)\d{2}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12]\d|3[01]))?"
    r"(?:[T ]\d{2}:\d{2}(?::\d{2})?)?(?![\d-])"
)
_YEAR = re.compile(r"(?:19|20)\d{2}")
_SEQUENCES = (str, list, tuple)


#: Past this a folded value is no figure anyone typed; stop folding it.
_FOLD_LIMIT = 10**15
_FOLD_ITEMS = 10_000


class _Unfoldable(Exception):
    """The expression depends on something other than the script's literals."""


class _Bound:
    """Names assigned once, folded on first use: ``a = 9; b = 10``."""

    def __init__(self, values: Dict[str, Any]):
        self.values = values
        self.folded: Dict[str, Any] = {}

    def __contains__(self, name: str) -> bool:
        return name in self.values

    def fold(self, name: str, depth: int) -> Any:
        if name not in self.folded:
            self.folded[name] = _Unfoldable
            try:
                self.folded[name] = (_fold(self.values[name], depth + 1, self),)
            except _Unfoldable:
                pass
        if self.folded[name] is _Unfoldable:
            raise _Unfoldable
        return self.folded[name][0]


#: ``%200000000s`` and ``%*s``: a width that would build a huge string.
_PERCENT_SPEC = re.compile(r"%(?:\([^)]*\))?[-+ #0]*(?:\*|\d+)?(?:\.(?:\*|\d+))?")
#: String methods that pad their receiver to a width.
_PY_PADDERS = ("ljust", "rjust", "center", "zfill")


def _fold_size(value: Any) -> int:
    """Characters and items in *value*, counted until past ``_FOLD_ITEMS``."""
    total = 0
    pending = [value]
    while pending and total <= _FOLD_ITEMS:
        item = pending.pop()
        if isinstance(item, str):
            total += len(item)
        elif isinstance(item, (list, tuple)):
            total += len(item)
            if total <= _FOLD_ITEMS:
                pending.extend(item)
    return total


def _capped(value: Any) -> Any:
    if isinstance(value, _SEQUENCES) and _fold_size(value) > _FOLD_ITEMS:
        raise _Unfoldable
    return value


def _wide(spec: str) -> bool:
    """*spec* pads or rounds past ``_FOLD_ITEMS``, or takes its width from
    an argument."""
    return (
        "{" in spec
        or "*" in spec
        or any(len(n) > 6 or int(n) > _FOLD_ITEMS for n in re.findall(r"\d+", spec))
    )


def _huge_decimal(value: Any) -> bool:
    """``Decimal('1e10000000')``: turning it into an int would take minutes."""
    return (
        isinstance(value, decimal.Decimal)
        and value.is_finite()
        and value.adjusted() > 15
    )


def _fold(node: Any, depth: int = 0, bound: Optional[_Bound] = None) -> Any:
    """The value of an expression built only from literals, ``9*10+5``.

    *bound* maps names assigned once to the expression they hold, so
    ``a = 9; b = 10; a*b+5`` folds too. A string or list past
    ``_FOLD_ITEMS`` does not fold: building it would stall the turn.
    """
    if depth > 32:
        raise _Unfoldable
    return _capped(_fold_value(node, depth, bound))


def _fold_value(node: Any, depth: int, bound: Optional[_Bound]) -> Any:
    def sub(child: Any) -> Any:
        return _fold(child, depth + 1, bound)

    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float, str)):
        return node.value
    if isinstance(node, ast.Name) and bound is not None and node.id in bound:
        return bound.fold(node.id, depth)
    try:
        if isinstance(node, (ast.List, ast.Tuple)):
            items = [sub(e) for e in node.elts]
            return items if isinstance(node, ast.List) else tuple(items)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = sub(node.operand)
            return -value if isinstance(node.op, ast.USub) else +value
        if isinstance(node, ast.BinOp):
            left, right = sub(node.left), sub(node.right)
            if isinstance(node.op, ast.Pow) and (abs(right) > 64 or abs(left) > 1e6):
                raise _Unfoldable
            if isinstance(node.op, ast.Mult) and isinstance(
                left, _SEQUENCES
            ) != isinstance(right, _SEQUENCES):
                seq, times = (
                    (left, right)
                    if isinstance(left, _SEQUENCES)
                    else (
                        right,
                        left,
                    )
                )
                if abs(times) > 1000 or _fold_size(seq) * abs(times) > _FOLD_ITEMS:
                    raise _Unfoldable
            if isinstance(node.op, ast.Mod) and isinstance(left, str):
                if any(_wide(m.group(0)) for m in _PERCENT_SPEC.finditer(left)):
                    raise _Unfoldable
            ops = {
                ast.Add: lambda a, b: a + b,
                ast.Sub: lambda a, b: a - b,
                ast.Mult: lambda a, b: a * b,
                ast.Div: lambda a, b: a / b,
                ast.FloorDiv: lambda a, b: a // b,
                ast.Mod: lambda a, b: a % b,
                ast.Pow: lambda a, b: a**b,
            }
            if type(node.op) not in ops:
                raise _Unfoldable
            value = ops[type(node.op)](left, right)
            if isinstance(value, (int, float)) and abs(value) > _FOLD_LIMIT:
                raise _Unfoldable
            return value
        if isinstance(node, ast.JoinedStr):
            parts = []
            for part in node.values:
                if isinstance(part, ast.FormattedValue):
                    parts.append(str(sub(part.value)))
                else:
                    parts.append(str(sub(part)))
            if sum(len(p) for p in parts) > _FOLD_ITEMS:
                raise _Unfoldable
            return "".join(parts)
        if isinstance(node, ast.Call) and not node.keywords:
            func = node.func
            # Methods and map() before the arguments: a list argument or a
            # bare ``str`` must not stop ``''.join(map(str, [9, 5])))``.
            if isinstance(func, ast.Attribute) and func.attr in (
                "join",
                "format",
                *_PY_PADDERS,
            ):
                receiver = sub(func.value)
                if not isinstance(receiver, str):
                    raise _Unfoldable
                if func.attr == "join" and len(node.args) == 1:
                    items = sub(node.args[0])
                    joints = len(receiver) * max(len(items) - 1, 0)
                    if joints + _fold_size(items) > _FOLD_ITEMS:
                        raise _Unfoldable
                    return receiver.join(items)
                if func.attr == "format":
                    fields = string.Formatter().parse(receiver)
                    if any(spec and _wide(spec) for _, _, spec, _ in fields):
                        raise _Unfoldable
                    return receiver.format(*[sub(a) for a in node.args])
                if func.attr in _PY_PADDERS and 1 <= len(node.args) <= 2:
                    args = [sub(a) for a in node.args]
                    if not isinstance(args[0], int) or args[0] > _FOLD_ITEMS:
                        raise _Unfoldable
                    return getattr(receiver, func.attr)(*args)
                raise _Unfoldable
            if isinstance(func, ast.Name) and func.id == "map" and len(node.args) == 2:
                mapper = node.args[0]
                if not (isinstance(mapper, ast.Name) and mapper.id in _PY_FOLDERS):
                    raise _Unfoldable
                convert = getattr(builtins, mapper.id, None) or decimal.Decimal
                values = sub(node.args[1])
                if any(_huge_decimal(v) for v in values):
                    raise _Unfoldable
                return [convert(v) for v in values]
            if isinstance(func, ast.Name) and func.id in _PY_FOLDERS:
                args = [sub(a) for a in node.args]
                if any(_huge_decimal(a) for a in args):
                    raise _Unfoldable
                if func.id == "Decimal":
                    return decimal.Decimal(*args)
                return getattr(builtins, func.id)(*args)
    except _Unfoldable:
        raise
    except Exception as e:  # noqa: BLE001 - a literal that won't evaluate types nothing
        raise _Unfoldable from e
    raise _Unfoldable


def _types_a_figure(value: Any) -> bool:
    """*value* holds a number larger than a count: ``95``, ``'$95.00'``."""
    if isinstance(value, bool):
        return False
    if isinstance(value, str):
        if _DTYPE.fullmatch(value.strip()):
            return False
        text = _DATE_TEXT.sub(" ", _FORMAT_DIRECTIVE.sub(" ", value))
        return any(
            float(n.replace(",", "")) > _SMALL_INT for n in _DIGITS.findall(text)
        )
    if isinstance(value, (list, tuple)):
        return any(_types_a_figure(v) for v in value)
    if isinstance(value, decimal.Decimal):
        return not value.is_finite() or value.copy_abs() > _SMALL_INT
    try:
        return abs(value) > _SMALL_INT
    except TypeError:
        return False


def _bound_once(tree: ast.AST) -> _Bound:
    """Names assigned exactly once, mapped to the expression they hold."""
    stores: Dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            stores[node.id] = stores.get(node.id, 0) + 1
    return _Bound(
        {
            node.targets[0].id: node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and stores.get(node.targets[0].id) == 1
        }
    )


def _titled(node: Any) -> bool:
    """A printed or written string whose only numbers are years:
    ``'Revenue 2026'``."""
    if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return False
    text = _DATE_TEXT.sub(" ", _FORMAT_DIRECTIVE.sub(" ", node.value))
    return all(
        _YEAR.fullmatch(n)
        for n in _DIGITS.findall(text)
        if float(n.replace(",", "")) > _SMALL_INT
    )


def _call_name(call: ast.Call) -> Optional[str]:
    return getattr(call.func, "id", getattr(call.func, "attr", None))


def _selecting(tree: ast.AST, bound: _Bound) -> Set[int]:
    """Nodes whose literals pick rows, dates or a layout, not a figure.

    Comparisons (``r['date'] >= '2026-03-01'``, ``year == 2026``), subscripts
    and slices (``rows[:25]``), the arguments of a selector call
    (``nlargest(25, ...)``, ``date(2026, 3, 1)``, ``round(x, 2)``, a ``range``
    a loop walks), format specs, padding widths (``ljust(20)``), pandas
    display options, encodings and ``'=' * 40``. A name bound
    once counts when every use of it is one of these.
    """
    roots: List[Any] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            roots += [node.left, *node.comparators]
        elif isinstance(node, ast.Subscript):
            roots.append(node.slice)
        elif isinstance(node, ast.Call):
            name = _call_name(node)
            if name in _PY_SELECTORS:
                roots += list(node.args) + [k.value for k in node.keywords]
            elif name == "round":
                roots += node.args[1:]
            elif name in ("print", "write"):
                roots += [n for a in node.args for n in ast.walk(a) if _titled(n)]
            elif name in _PY_PADDERS:
                roots += node.args[:1]
            elif name == "set_option":
                roots += list(node.args) + [k.value for k in node.keywords]
            roots += [k.value for k in node.keywords if k.arg == "encoding"]
        elif isinstance(node, (ast.For, ast.comprehension)):
            loop = node.iter
            if isinstance(loop, ast.Call) and _call_name(loop) == "range":
                roots += loop.args
        elif isinstance(node, ast.FormattedValue) and node.format_spec is not None:
            roots.append(node.format_spec)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
            for side, other in ((node.left, node.right), (node.right, node.left)):
                if isinstance(side, ast.Constant) and isinstance(side.value, str):
                    roots.append(other)
    picked = {
        id(n)
        for root in roots
        if not any(isinstance(n, ast.NamedExpr) for n in ast.walk(root))
        for n in ast.walk(root)
    }
    loads: Dict[str, List[int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            loads.setdefault(node.id, []).append(id(node))
    for name, value in bound.values.items():
        uses = loads.get(name)
        if uses and all(u in picked for u in uses):
            picked |= {id(n) for n in ast.walk(value)}
    return picked


def _percent_scales(tree: ast.AST) -> Set[int]:
    """The ``100`` constants that turn a ratio into a percentage (``a / b *
    100``, ``share * 100`` for a ``share = v / total``) or a price into cents
    and back (``round(p * 100) ... / 100``)."""

    def is_hundred(node: Any) -> bool:
        return isinstance(node, ast.Constant) and node.value == 100

    ratio_names: Set[str] = set()

    def is_ratio(node: Any) -> bool:
        return any(
            (
                isinstance(n, ast.BinOp)
                and isinstance(n.op, ast.Div)
                and not _foldable(n.right)
            )
            or (isinstance(n, ast.Name) and n.id in ratio_names)
            for n in ast.walk(node)
        )

    for _ in range(2):
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and is_ratio(node.value)
            ):
                ratio_names.add(node.targets[0].id)

    scales = set()
    times: Set[int] = set()
    over: Set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.BinOp):
            continue
        if isinstance(node.op, ast.Mult):
            for side, other in ((node.left, node.right), (node.right, node.left)):
                if is_hundred(side):
                    times.add(id(side))
                    if is_ratio(other):
                        scales.add(id(side))
        elif isinstance(node.op, (ast.Div, ast.FloorDiv)):
            if is_hundred(node.right) and not _foldable(node.left):
                over.add(id(node.right))
            if (
                isinstance(node.op, ast.Div)
                and isinstance(node.left, ast.BinOp)
                and isinstance(node.left.op, ast.Mult)
                and not _foldable(node.right)
            ):
                for side in (node.left.left, node.left.right):
                    if is_hundred(side):
                        scales.add(id(side))
    if times and over:
        scales |= times | over
    return scales


def _foldable(node: Any) -> bool:
    try:
        _fold(node)
    except _Unfoldable:
        return False
    return True


def _string_names(tree: ast.AST) -> Dict[str, str]:
    """Names bound once, to a string literal: ``csv_path = r"...orders.csv"``."""
    stores: Dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            stores[node.id] = stores.get(node.id, 0) + 1
    return {
        node.targets[0].id: node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and stores.get(node.targets[0].id) == 1
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }


def _computed(
    record: Dict[str, Any],
    read_names: Set[str],
    written: Set[str] = frozenset(),
    copied: FrozenSet[float] = frozenset(),
) -> bool:
    """*record* is a script whose output can only come from files read this turn.

    Every file it opens other than one the turn wrote was read this turn, and
    every figure it types is in *copied*: one a tool showed this turn.
    """
    opened = _script_opens(record, copied)
    read = [name for name in opened or () if name not in written]
    return bool(read) and all(name in read_names for name in read)


def _script_opens(
    record: Dict[str, Any], copied: FrozenSet[float] = frozenset()
) -> Optional[List[str]]:
    """The files a ``run_python`` script opens, or ``None`` when its figures
    may not come from them."""
    io = _script_io(record, copied)
    return None if io is None else io[0]


def _script_wrote(
    record: Dict[str, Any], copied: FrozenSet[float] = frozenset()
) -> Set[str]:
    """The files a computing script created or overwrote, not just read or
    appended to."""
    io = _script_io(record, copied)
    return set() if io is None else io[1]


#: Methods that replace the file their path names: ``df.to_csv(path)``.
_PY_SAVERS = {
    "to_csv",
    "to_excel",
    "to_markdown",
    "to_json",
    "to_html",
    "to_parquet",
    "save",
}


def _literal_path(node: Any, named: Dict[str, str]) -> Optional[str]:
    if isinstance(node, ast.Name) and node.id in named:
        return named[node.id]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_arg(call: ast.Call, index: int, keyword: str) -> Any:
    if len(call.args) > index:
        return call.args[index]
    return next((k.value for k in call.keywords if k.arg == keyword), None)


def _is_open(func: Any) -> bool:
    """``open``, ``io.open`` or ``codecs.open``: the same path-then-mode call."""
    return isinstance(func, ast.Name) or (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in _PY_OPEN_MODULES
    )


def _is_print(call: ast.Call) -> bool:
    return isinstance(call.func, ast.Name) and call.func.id == "print"


def _truncates(call: ast.Call, named: Dict[str, str]) -> Optional[str]:
    """The path *call* replaces: ``open(p, 'w')``, ``Path(p).write_text``,
    ``df.to_csv(p)``. Not a read, and not an append."""
    func = call.func
    ident = getattr(func, "id", getattr(func, "attr", None))
    if ident == "open" and _is_open(func):
        mode = _call_arg(call, 1, "mode")
        if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
            if set(mode.value) & {"w", "x"}:
                return _literal_path(_call_arg(call, 0, "file"), named)
        return None
    if ident in ("write_text", "write_bytes") and isinstance(func, ast.Attribute):
        receiver = func.value
        if isinstance(receiver, ast.Call) and receiver.args:
            return _literal_path(receiver.args[0], named)
        return None
    if ident in _PY_SAVERS:
        mode = next((k.value for k in call.keywords if k.arg == "mode"), None)
        if isinstance(mode, ast.Constant) and "a" in str(mode.value):
            return None
        target = (call.args or [k.value for k in call.keywords] or [None])[0]
        return _literal_path(target, named)
    return None


def _reads(call: ast.Call, named: Dict[str, str]) -> Optional[str]:
    """The path *call* reads: ``open(p)``, ``Path(p).read_text()``,
    ``pd.read_csv(p)``."""
    func = call.func
    ident = getattr(func, "id", getattr(func, "attr", None))
    if ident == "open" and _is_open(func):
        return _literal_path(_call_arg(call, 0, "file"), named)
    if ident in ("read_text", "read_bytes") and isinstance(func, ast.Attribute):
        receiver = func.value
        if isinstance(receiver, ast.Call) and receiver.args:
            return _literal_path(receiver.args[0], named)
        return None
    if ident in _PY_READERS - {"open", "Path"}:
        target = (call.args or [k.value for k in call.keywords] or [None])[0]
        return _literal_path(target, named)
    return None


def _script_io(
    record: Dict[str, Any], copied: FrozenSet[float] = frozenset()
) -> Optional[Tuple[List[str], Set[str]]]:
    """``(files opened, files replaced)`` by a ``run_python`` script, or
    ``None`` when its figures may not come from those files.

    A file the script read and then saved back is not one it replaced: what
    it patched in place, another tool wrote.

    Each file it opens is named, as a literal or a name bound once to one; it
    reaches no other data; and it types no figure beyond a small count —
    ``v*40``, ``1500 - 90``, ``9*10+5`` or ``'CM5,95'.split(',')`` invents its
    result rather than computing it. A decimal in *copied* is exempt:
    a rate a tool printed this turn, typed into the script, was copied.
    """
    if _name(record) != "run_python":
        return None
    code = (record.get("args") or {}).get("code")
    if not isinstance(code, str):
        return None
    io = _analysed(code)
    if io is None or io[2] - copied:
        return None
    return list(io[0]), set(io[1])


@functools.lru_cache(maxsize=16)
def _parsed(code: str) -> Optional[ast.AST]:
    """*code*'s syntax tree, or ``None`` when it cannot be analysed."""
    try:
        return ast.parse(code)
    except (
        SyntaxError,
        ValueError,
        RecursionError,
        UnicodeEncodeError,
        MemoryError,
    ) as error:
        logger.warning(
            "Cannot analyse a %d-character run_python script: %s: %s",
            len(code),
            type(error).__name__,
            error,
        )
        return None


@functools.lru_cache(maxsize=128)
def _analysed(
    code: str,
) -> Optional[Tuple[Tuple[str, ...], FrozenSet[str], FrozenSet[float]]]:
    """``(files opened, files replaced, figures typed)`` for *code*."""
    tree = _parsed(code)
    if tree is None:
        return None
    opened: List[str] = []
    replaced: Set[str] = set()
    read_from: Set[str] = set()
    named = _string_names(tree)
    bound = _bound_once(tree)
    untyped = _percent_scales(tree) | _selecting(tree, bound)
    typed_strings: Set[str] = set()
    typed: Set[float] = set()
    paths: Set[str] = set()
    refs: Dict[str, int] = {}
    truncations: Dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, str) and value.lower().startswith(("http:", "https:")):
                return None
            # '$95.00', "CM5,95,40" or json.loads('{"cm5": 95}') types a price
            # as surely as 95 does, unless the string is a path the script opens.
            if isinstance(value, str) and id(node) not in untyped:
                if _types_a_figure(value):
                    typed_strings.add(value)
            if isinstance(value, (int, float, complex)) and not isinstance(value, bool):
                if id(node) in untyped:
                    continue
                if isinstance(value, complex):
                    return None
                if isinstance(value, int) or value.is_integer():
                    if abs(value) > _SMALL_INT:
                        return None
                    continue
                # A whole number matches a date or count by chance; a rate
                # like 1.0842 does not, so only that can be judged copied.
                if not math.isfinite(value):
                    return None
                typed.add(value)
        elif (
            isinstance(node, (ast.BinOp, ast.UnaryOp, ast.JoinedStr, ast.Call))
            and id(node) not in untyped
        ):
            # 9*10+5, int('9'+'5') or a=9; b=10; a*b+5: small literals that
            # make a price.
            try:
                if _types_a_figure(_fold(node, bound=bound)):
                    return None
            except _Unfoldable:
                pass
        if isinstance(node, (ast.Name, ast.Attribute)):
            if (node.id if isinstance(node, ast.Name) else node.attr) in _PY_UNSEEN:
                return None
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = [a.name for a in node.names] + [
                getattr(node, "module", None) or ""
            ]
            if any(m.split(".")[0] in _PY_UNSEEN for m in modules):
                return None
        if isinstance(node, ast.Call):
            wrote = _truncates(node, named)
            if wrote is not None:
                replaced.add(_basename(wrote))
                paths.add(wrote)
                truncations[_basename(wrote)] = truncations.get(_basename(wrote), 0) + 1
            else:
                source = _reads(node, named)
                if source is not None:
                    read_from.add(_basename(source))
                    paths.add(source)
            for arg in list(node.args) + [k.value for k in node.keywords]:
                ref = _literal_path(arg, named)
                if ref is not None and not _is_print(node):
                    refs[_basename(ref)] = refs.get(_basename(ref), 0) + 1
            func = node.func
            if getattr(func, "id", getattr(func, "attr", None)) not in _PY_READERS:
                continue
            target = (node.args or [k.value for k in node.keywords] or [None])[0]
            path = _literal_path(target, named)
            if path is None:
                return None
            opened.append(_basename(path))
            paths.add(path)
    if typed_strings - paths:
        return None
    # A path handed to any call besides the overwrite, Path(p).read_text()
    # through a variable included, may have read the file first.
    read_from |= {name for name in replaced if refs.get(name, 0) > truncations[name]}
    return tuple(opened), frozenset(replaced - read_from), frozenset(typed)


def _script_written(
    files: Mapping[str, Sequence[Block]],
    records: Sequence[Dict[str, Any]],
    read_names: Set[str],
    written: Set[str],
    copied: Mapping[int, FrozenSet[float]] = MappingProxyType({}),
) -> List[str]:
    """What a computing script wrote straight into a file in *files*, minus
    its own literals — the file was its output, as stdout would have been.

    Only when the script created or overwrote that file and nothing wrote it
    after: a script that read or appended to it did not write what is there.
    """
    texts = []
    for path, blocks in files.items():
        name = _basename(path)
        last = None
        for record in records:
            if not _ran(record) or record.get("failed"):
                continue
            numbers = copied.get(id(record), frozenset())
            if _computed(record, read_names, written, numbers) and name in (
                _script_wrote(record, numbers)
            ):
                last = record
            elif _may_change(record, name):
                last = None
        if last is not None:
            output = {**last, "observed": blocks_text(blocks)}
            texts.append(_spelled_out(evidence_text(output, code_literals=True)))
    return texts


_PATH_BREAK = re.compile(r"[^\w.\\/:~-]+")


def _mentions(text: str, name: str) -> bool:
    """*text* names the file called *name*, as a path or a bare file name."""
    return any(_basename(t) == name for t in _PATH_BREAK.split(text) if t)


def _may_change(record: Dict[str, Any], name: str) -> bool:
    """*record* is a write or a run that names the file called *name*, other
    than a script that only reads it."""
    if not _has(_name(record), _WRITE_WORDS + _EXEC_WORDS):
        return False
    args = record.get("args") or {}
    if not any(_mentions(text, name) for text in arg_strings(args)):
        return False
    code = args.get("code") if isinstance(args, dict) else None
    if _name(record) == "run_python" and isinstance(code, str):
        tree = _parsed(code)
        return tree is None or not _only_reads(tree, name)
    return True


def _read_target(call: ast.Call) -> Any:
    """The path argument of a *call* that only reads it: ``open(p)``,
    ``Path(p).read_text()``, ``pd.read_csv(p)``. Not a write or an append."""
    func = call.func
    ident = getattr(func, "id", getattr(func, "attr", None))
    if ident == "open" and _is_open(func):
        mode = _call_arg(call, 1, "mode")
        if mode is None or (
            isinstance(mode, ast.Constant)
            and isinstance(mode.value, str)
            and not set(mode.value) & {"w", "x", "a", "+"}
        ):
            return _call_arg(call, 0, "file")
        return None
    if ident in ("read_text", "read_bytes") and isinstance(func, ast.Attribute):
        receiver = func.value
        if isinstance(receiver, ast.Call) and receiver.args:
            return receiver.args[0]
        return None
    if ident in _PY_READERS - {"open", "Path"}:
        return (call.args or [k.value for k in call.keywords] or [None])[0]
    return None


def _only_reads(tree: ast.AST, name: str) -> bool:
    """Every place the script names the file called *name* is a call that
    reads it."""
    named = _string_names(tree)
    read = {
        id(target)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for target in [_read_target(node)]
        if target is not None
    }
    bindings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id in named
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            mention = id(node) not in bindings and _mentions(node.value, name)
        elif (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in named
        ):
            mention = _mentions(named[node.id], name)
        else:
            continue
        if mention and id(node) not in read:
            return False
    return True


def _read_names(records: Sequence[Dict[str, Any]], written: Set[str]) -> Set[str]:
    """Names of the files a read tool returned this turn, other than *written*."""
    names = set()
    for record in records:
        name = _name(record)
        if not _ran(record) or record.get("failed"):
            continue
        if _has(name, _WRITE_WORDS + _EXEC_WORDS):
            continue
        args = record.get("args") or {}
        for key in _PATH_ARGS:
            if isinstance(args, dict) and isinstance(args.get(key), str):
                names.add(_basename(args[key]))
    return names - written


def _source_records(
    records: Sequence[Dict[str, Any]], written: Set[str]
) -> List[Dict[str, Any]]:
    """The tool results this turn that can source a figure in *written*.

    Not a write tool's reply, not a failed call, and not a read of a written
    file once it was written — a read-back shows the file, not its source.
    """
    first_write: Dict[str, int] = {}
    for index, record in enumerate(records):
        if _has(_name(record), _WRITE_WORDS + _EXEC_WORDS):
            args = _args_text(record)
            for name in written:
                if name in args:
                    first_write.setdefault(name, index)
    first_exec = next(
        (i for i, r in enumerate(records) if _has(_name(r), _EXEC_WORDS)),
        len(records),
    )
    sources = []
    for index, record in enumerate(records):
        name = _name(record)
        if not _ran(record) or record.get("failed"):
            continue
        if _has(name, _WRITE_WORDS) and not _has(name, _EXEC_WORDS):
            continue
        args = _args_text(record)
        if any(
            name_ in args and index > first_write.get(name_, first_exec - 1)
            for name_ in written
        ):
            continue
        sources.append(record)
    return sources


def _copied_numbers(
    sources: Sequence[Dict[str, Any]], shown: Iterable[str]
) -> Dict[int, FrozenSet[float]]:
    """Per script in *sources* (by ``id``), the numbers it could have copied:
    those another source or a *shown* text holds. Never its own output."""
    own = {
        id(record): frozenset(
            _number(n)
            for n in _ANY_NUMBER.findall(
                _spelled_out(evidence_text(record, code_literals=True))
            )
        )
        for record in sources
    }
    common = frozenset(_number(n) for text in shown for n in _ANY_NUMBER.findall(text))
    return {
        id(record): common.union(
            *(numbers for key, numbers in own.items() if key != id(record))
        )
        for record in sources
        if _name(record) == "run_python"
    }


def _evidence_texts(
    records: Sequence[Dict[str, Any]],
    written: Set[str],
    read_names: Set[str],
    copied: Mapping[int, FrozenSet[float]] = MappingProxyType({}),
) -> List[Tuple[str, bool]]:
    """``(text, computed)`` per tool result this turn that can source a figure
    in *written*; *computed* marks a script that computed from *read_names*.

    See :func:`_source_records` for which count. The script that wrote a
    file still counts for what it computed, minus its own literals.
    """
    return [
        (
            evidence_text(record, code_literals=True),
            _computed(record, read_names, written, copied.get(id(record), frozenset())),
        )
        for record in _source_records(records, written)
    ]


# ---------------------------------------------------------------------------
# Derivation
# ---------------------------------------------------------------------------


def _any_rounds(results: Iterable[float], value: _Value) -> bool:
    return any(_rounds_to(r, value) for r in results)


def _run_sums(
    index: int, claims: Sequence[_Claim], known: Sequence[bool], backward_only: bool
) -> bool:
    """*claims[index]* is the sum of the known figures just before (or after)
    it, or of the leading rows of another table column — a total in prose."""
    claim = claims[index]
    peers = [
        k
        for k, c in enumerate(claims)
        if c.seq == claim.seq and c.kind == claim.kind and k != index
    ]
    before = [k for k in peers if claims[k].pos < claim.pos][::-1]
    after = [k for k in peers if claims[k].pos > claim.pos]
    runs = [before] if backward_only else [before, after]
    columns: Dict[Tuple[int, int], List[int]] = {}
    for k, c in enumerate(claims):
        if c.seq != claim.seq and c.seq[1] >= 0 and c.kind == claim.kind:
            columns.setdefault(c.seq, []).append(k)
    runs.extend(columns.values())
    for run in runs:
        total = 0.0
        for k in run:
            if not known[k]:
                break
            total += claims[k].value.number
            if _rounds_to(total, claim.value):
                return True
    return False


def _follows(
    index: int,
    claims: Sequence[_Claim],
    known: Sequence[bool],
    rows: Sequence[Sequence[float]],
    request_numbers: Sequence[float],
    plain_known: Sequence[float],
) -> bool:
    """*claims[index]* follows from known figures by one arithmetic step."""
    claim = claims[index]
    value = claim.value
    same = list(
        dict.fromkeys(
            c.value.number
            for k, c in enumerate(claims)
            if known[k] and k != index and c.kind == claim.kind
        )
    )[:40]
    if _any_rounds(same, value):
        return True
    for i, a in enumerate(same):
        for b in same[i + 1 :]:
            if _any_rounds((a + b, abs(a - b), (a + b) / 2), value):
                return True
    multipliers = {
        m
        for m in list(rows[claim.row]) + list(request_numbers)
        if m not in (0.0, 1.0) and m <= 100_000 and m != value.number
    }
    percents = [
        c.value.number for k, c in enumerate(claims) if known[k] and c.kind == "percent"
    ]
    for a in same:
        if _any_rounds((r for m in multipliers for r in (a * m, a / m)), value):
            return True
        if _any_rounds(
            (
                r
                for p in percents
                for r in (a * p / 100, a * (1 + p / 100), a * (1 - p / 100))
            ),
            value,
        ):
            return True
    if _run_sums(index, claims, known, backward_only=False):
        return True
    if claim.kind == "percent":
        money = [
            c.value.number
            for k, c in enumerate(claims)
            if known[k] and c.kind == "money"
        ]
        pool = list(dict.fromkeys(money + list(plain_known)))[:40]
        for a in pool:
            for b in pool:
                if (
                    b
                    and a != b
                    and _any_rounds((100 * a / b, 100 * abs(a - b) / b), value)
                ):
                    return True
    return False


def _downstream(
    index: int,
    claims: Sequence[_Claim],
    rows: Sequence[Sequence[float]],
    request_numbers: Sequence[float],
) -> bool:
    """A total or line amount computed from other figures, sourced or not.

    Listing it beside the unit price it was computed from is noise: fixing
    the price fixes it. Only multiplication and running sums, so an invented
    price is never excused as the difference of two others.
    """
    claim = claims[index]
    known = [True] * len(claims)
    known[index] = False
    others = list(
        dict.fromkeys(
            c.value.number
            for k, c in enumerate(claims)
            if k != index and c.kind == claim.kind
        )
    )[:60]
    multipliers = {
        m
        for m in list(rows[claim.row]) + list(request_numbers)
        if m not in (0.0, 1.0) and m <= 100_000 and m != claim.value.number
    }
    if _any_rounds((a * m for a in others for m in multipliers), claim.value):
        return True
    return _run_sums(index, claims, known, backward_only=True)


def _holds(corpus: _Corpus, value: _Value) -> bool:
    """*corpus* holds *value*; a scaled figure ("$14.5M") only to its precision.

    The corpus's "0.45 may be shown as 45%" reading is not applied to a scaled
    figure, where it would let "$30,000" source "$3M".
    """
    if value.decimals >= 0:
        return corpus.holds(value)
    return any(_rounds_to(n, value) for n in corpus.numbers)


#: An amount this large matches a spec's number only by design, not chance.
_BARE_AMOUNT_MIN = 1e6


def _bare_amount_holds(corpus: _Corpus, value: _Value) -> bool:
    """A source states *value* as a bare number: "293,500,000,000" for "$293.5B"."""
    return abs(value.number) >= _BARE_AMOUNT_MIN and any(
        _rounds_to(n, value) for n in corpus.numbers
    )


@functools.lru_cache(maxsize=16)
def _rate_factors(code: str) -> FrozenSet[Tuple[str, float, bool]]:
    """Currency literals used as a multiplier or divisor, not just defined."""
    tree = _parsed(code)
    if tree is None:
        return frozenset()
    names = _bound_once(tree).values

    def assigned(node: ast.AST) -> ast.AST:
        return names.get(node.id, node) if isinstance(node, ast.Name) else node

    factors = set()
    for op in ast.walk(tree):
        if not isinstance(op, ast.BinOp) or not isinstance(op.op, (ast.Mult, ast.Div)):
            continue
        divide = isinstance(op.op, ast.Div)
        for term in ([op.right] if divide else [op.left, op.right]):
            lookup = assigned(term)
            key = None
            if isinstance(lookup, ast.Subscript):
                table, key = lookup.value, lookup.slice
            elif (
                isinstance(lookup, ast.Call)
                and isinstance(lookup.func, ast.Attribute)
                and lookup.args
            ):
                if lookup.func.attr == "get":
                    table, key = lookup.func.value, lookup.args[0]
                elif lookup.func.attr == "map":
                    table = lookup.args[0]
                else:
                    continue
            else:
                continue
            table = assigned(table)
            if not isinstance(table, ast.Dict):
                continue
            rates = {
                k.value: v.value
                for k, v in zip(table.keys, table.values)
                if isinstance(k, ast.Constant)
                and isinstance(k.value, str)
                and re.fullmatch("[A-Z]{3}", k.value)
                and isinstance(v, ast.Constant)
                and isinstance(v.value, (int, float))
                and not isinstance(v.value, bool)
                and 0 < v.value <= sys.float_info.max
            }
            if len(rates) != len(table.keys):
                continue
            for currency, rate in rates.items():
                if rate != 1 and (
                    not isinstance(key, ast.Constant) or key.value == currency
                ):
                    factors.add((currency, rate, divide))
    return frozenset(factors)


_RATE_QUOTE = re.compile(
    rf"""(?:["']([A-Z]{{3}})["'] *:|\b([A-Z]{{3}}) *=) *["']?({_NUM})(?!\w|\.\d| *[-/]\d)"""
)


_RATE_LIST_START = r"[ \t]*(?:\r?\n[ \t]*(?:[-*•][ \t]+)?)?(?:[([][ \t]*)?\Z"
_RATE_LABEL = re.compile(
    r"\brates?\b(?:[ \t]+(?:of|are|is)\b)?(?:[ \t]*:)?" + _RATE_LIST_START,
    re.I,
)
_RATE_INTRO = re.compile(
    r"(?:\b(at|use|using|with)\b *(?:: *)?|(?:^|[.!?;]) *)\Z", re.I
)
_STATED_RATE = re.compile(
    rf"\b([A-Z]{{3}})(?: *: *| +(?:(?i:at) +)?)({_NUM})(?!\w|\.\d| *[-/]\d)"
)
_RATE_END = re.compile(r" *(?:[.!?;\n]|$)")
_NEXT_RATE = re.compile(r"(?: *, *| +)(?:and +)?")
_NEXT_RATE_LINE = re.compile(r"[ \t]*(?:,[ \t]*)?\r?\n[ \t]*(?:[-*•][ \t]+)?")
_PAIR = re.compile(
    rf"\b([A-Z]{{3}}) */ *([A-Z]{{3}})(?: *[:=] *| +(?i:at) +| *)({_NUM})(?!\w|\.\d| *[-/]\d)"
)
# ISO 4217 codes from CLDR 48 and ICU's fund and metal units, followed by
# common non-ISO labels. Provider names in brackets are not currency codes.
_RATE_CODES = "|".join(
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND "
    "BOB BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF CHW CLF CLP CNY COP COU "
    "CRC CUC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS "
    "GIP GMD GNF GTQ GYD HKD HNL HRK HTG HUF IDR ILS INR IQD IRR ISK JMD JOD "
    "JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL "
    "MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR "
    "NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG "
    "SEK SGD SHP SLE SLL SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY "
    "TTD TWD TZS UAH UGX USD USN UYI UYU UYW UZS VED VES VND VUV WST XAF XAG "
    "XAU XBA XBB XBC XBD XCD XCG XDR XOF XPD XPF XPT XSU XUA YER ZAR ZMW ZWG "
    "ZWL "
    "BTC CNH ETH RMB".split()
)
# Interpret names and symbols only within a currency pair. A price such as
# "¥150" alone says nothing about how much a dollar buys.
_SHORT_RATE_NAMES = {"dollar": "USD", "pound": "GBP", "rupee": "INR"}
_RATE_NAMES = {
    "us dollar": "USD",
    "u.s. dollar": "USD",
    "canadian dollar": "CAD",
    "australian dollar": "AUD",
    "singapore dollar": "SGD",
    "japanese yen": "JPY",
    "yen": "JPY",
    "chinese yuan": "CNY",
    "yuan": "CNY",
    "renminbi": "CNY",
    "euro": "EUR",
    "british pound": "GBP",
    "swiss franc": "CHF",
    "indian rupee": "INR",
    **_SHORT_RATE_NAMES,
}
_RATE_SIGNS = {
    "US$": "USD",
    "C$": "CAD",
    "A$": "AUD",
    "$": "USD",
    "¥": "JPY",
    "€": "EUR",
    "£": "GBP",
}
_RATE_NAME = "|".join(map(re.escape, _RATE_NAMES))
_RATE_CURRENCY = rf"(?=[A-Za-z])(?:{_RATE_CODES}|(?i:(?:{_RATE_NAME})s?))\b"
_RATE_SIGN = "|".join(map(re.escape, _RATE_SIGNS))
# A source note such as "(ECB rate)" can follow the number. A unit such
# as "(pesos)" or a different currency's rate must not pass as a note.
_RATE_SOURCE = rf"(?i:(?!{_RATE_CURRENCY})[A-Z]{{3}})\b"
_RATE_NOTE = (
    rf"{_RATE_SOURCE}|"
    rf"(?i:(?:(?:{_RATE_SOURCE}|bank|daily|exchange|market|official|spot)[ \t]+)?(?:rate|quote))"
    r"|(?i:(?:as[ \t]+of[ \t]+)?today|source:[ \t]*[\w.-]+)"
)
_BRACKETED_NOTE = rf"[([][ \t]*(?:{_RATE_NOTE})[ \t]*[)\]]"
_RATE_BOUNDARY = re.compile(
    rf"[ \t]*(?:{_BRACKETED_NOTE}[ \t]*)?"
    r"(?:[,.;!?\r\n)\]]|(?i:and|as[ \t]+of|today|"
    r"for[ \t]+(?:(?:all|these|each|every|this|the)[ \t]+)?(?:invoices?|rows?|today))\b|$)"
)
# "150 JPY per USD" has the same direction as "USD/JPY 150".
_PER_RATE = re.compile(
    rf"(?<![\w.,+−$€£¥-])(?:(?P<sign>{_RATE_SIGN})[ \t]*(?P<price>{_NUM})"
    rf"|(?P<value>{_NUM})[ \t]+(?P<quote>{_RATE_CURRENCY}))"
    rf"[ \t]+(?i:per)[ \t]+(?:1[ \t]+)?(?P<base>{_RATE_CURRENCY})"
    rf"(?={_RATE_BOUNDARY.pattern})"
)
# Without a quote currency the same wording can be a batch size, as in
# "150 per USD invoice". Require the same context as a list of single rates.
_BARE_PER_RATE = re.compile(
    rf"(?<![\w.,+−$€£¥-])({_NUM})[ \t]+(?i:per)[ \t]+([A-Z]{{3}})\b"
    r"(?=[ \t]*(?:[,.;!?\r\n)\]]|(?i:and)\b|$))"
)
_UNIT_RATE = re.compile(
    rf"(?<![\w.,+−$€£¥-])(?:1[ \t]+(?P<base>{_RATE_CURRENCY})|(?P<unit>{_RATE_SIGN})[ \t]*1)"
    rf"(?:[ \t]*(?:=|(?P<approx>[≈~→]))[ \t]*|[ \t]+(?i:is|equals)[ \t]+)"
    rf"(?:(?P<qualifier>(?i:about|around|approx\.|[a-z]{{1,20}}ly))[ \t]+)?"
    rf"(?:(?P<sign>{_RATE_SIGN})[ \t]*|(?P<prefix>{_RATE_CURRENCY})[ \t]+)?"
    rf"(?P<value>{_NUM})(?!\w|\.\d| *[-/]\d)"
    rf"(?:[ \t]+(?P<quote>{_RATE_CURRENCY}))?"
    rf"(?:[ \t]*(?:{_BRACKETED_NOTE}[ \t]*)?[([][ \t]*(?P<label>(?i:{_RATE_CURRENCY}))"
    rf"(?:[ \t]+(?i:rate|quote))?[ \t]*[)\]])?"
)
# A qualified pair may describe the same exchange. Never borrow a number
# after unrelated text such as "USD/JPY unavailable. Invoice total 150".
_UNCLEAR_PAIR = re.compile(
    rf"\b([A-Z]{{3}})[ \t]*/[ \t]*([A-Z]{{3}})[ \t]*"
    rf"(?:[≈~→]|(?i:(?:[a-z]+-)?market|rate|quote|indicative)\b)[ \t]*"
    rf"({_NUM})(?!\w|\.\d| *[-/]\d)(?={_RATE_BOUNDARY.pattern})"
)
_BASE_RATES = re.compile(
    r"""\{[^{}]*["']rates["']\s*:\s*\{(?P<rates>[^{}]*)\}[^{}]*\}"""
)
_RATE_BASE = re.compile(
    r"""["'](?:base|base_code)["']\s*:\s*(?:["']([A-Za-z]{3})["'])?"""
)


def _has_rate_label(prefix: str) -> bool:
    """A heading can give the target or instructions after the word 'rates'."""
    if _RATE_LABEL.search(prefix):
        return True
    heading, colon, gap = prefix.rpartition(":")
    if not colon or not re.fullmatch(_RATE_LIST_START, gap):
        return False
    # Don't carry "find rates" over to a separate "Invoice totals:" heading.
    title = re.split(r"[.!?;:\r\n]", heading)[-1]
    return bool(re.search(r"\brates?\b", title, re.I))


def _rate_instruction(
    prefix: str, first: str, many: bool, request: bool, ends: bool
) -> bool:
    """A list of invoice totals is not a list of exchange rates."""
    intro = _RATE_INTRO.search(prefix.rstrip(" (["))
    label = (intro[1] or "").lower() if intro else ""
    if intro and ":" in first:
        return True
    if many and (label in ("at", "use") or (request and intro)):
        return True
    # A dot in a file name does not end a conversion instruction.
    sentence = re.split(r"[.!?](?=\s)|\n", prefix)[-1]
    converts = re.search(r"\bconvert\b", sentence, re.I)
    # "Convert USD 150, EUR 162 to yen" names amounts. A bracketed
    # list after the conversion instruction can instead give the rates.
    if many and request and converts and prefix.rstrip().endswith(("(", "[")):
        # When the destination comes after the list, the bracketed
        # amounts are the input, even though the sentence says "convert".
        return bool(re.search(r"\b(?:to|into)\s+\w", sentence[converts.end() :], re.I))
    return ends and (
        label == "use" or (label in ("at", "using", "with") and bool(converts))
    )


def _stated_rates(text: str, *, request: bool = False) -> Iterable[Tuple[str, float]]:
    """Read single rates without borrowing the quote currency of a pair."""
    text = _UNIT_RATE.sub(" ", _PER_RATE.sub(" ", _PAIR.sub(" ", text)))
    text = _BARE_PER_RATE.sub(r"\2 \1", text)
    matches = iter(_STATED_RATE.finditer(text))
    first = next(matches, None)
    previous_end = 0
    while first:
        last = first
        rates = [(first[1], _number(first[2]))]
        following = next(matches, None)
        prefix = text[previous_end : first.start()]
        # Only an explicit rate label extends over consecutive lines. A blank
        # line or a new heading ends the list before any invoice amounts.
        labelled = _has_rate_label(prefix)
        while following and (
            _NEXT_RATE.fullmatch(text, last.end(), following.start())
            or (
                labelled
                and _NEXT_RATE_LINE.fullmatch(text, last.end(), following.start())
            )
        ):
            rates.append((following[1], _number(following[2])))
            last = following
            following = next(matches, None)

        if labelled or _rate_instruction(
            prefix,
            first[0],
            len(rates) > 1,
            request,
            bool(_RATE_END.match(text, last.end())),
        ):
            yield from rates
        previous_end = last.end()
        first = following


_RatePairs = Dict[Tuple[str, float, bool], Set[str]]


def _rate_code(code: str) -> str:
    """RMB names the yuan. Keep explicitly offshore CNH quotes distinct."""
    return "CNY" if code == "RMB" else code


def _rate_evidence(
    sources: Sequence[str],
) -> Tuple[Set[Tuple[str, float]], _RatePairs, _RatePairs]:
    """Keep both currencies and direction when the source names a pair.

    A/B 150 means multiply A by 150 or divide B by 150. Remove the pair
    before reading single rates so its number cannot support A/C as well.
    """
    targets: _RatePairs = {}
    unclear: _RatePairs = {}
    quotes: Set[Tuple[str, float]] = set()

    def currency(name: str) -> str:
        return _RATE_NAMES.get(name.lower().removesuffix("s"), name.upper())

    def add(base: str, quote: str, value: str, *, uncertain: bool = False) -> str:
        base, quote = _rate_code(base), _rate_code(quote)
        pairs = unclear if uncertain else targets
        pairs.setdefault((base, _number(value), False), set()).add(quote)
        if quote:
            pairs.setdefault((quote, _number(value), True), set()).add(base)
        return " "

    def reply(response: re.Match) -> str:
        bases = {code.upper() for code in _RATE_BASE.findall(response[0])}
        if not bases:
            return response[0]
        if len(bases) != 1 or "" in bases:
            return " "
        base = bases.pop()
        for quote, code, value in _RATE_QUOTE.findall(response["rates"]):
            add(base, quote or code, value)
        return " "

    def equation(m: re.Match) -> str:
        base = currency(m["base"]) if m["base"] else _RATE_SIGNS[m["unit"]]
        # The name, symbol and any parenthesized unit must agree.
        units = {
            _rate_code(currency(v)) for v in (m["prefix"], m["quote"], m["label"]) if v
        }
        if m["sign"]:
            units.add(_RATE_SIGNS[m["sign"]])
        if len(units) > 1:
            return " "
        # An unknown unit or a qualification such as "dollars CAD" must
        # not turn into a targetless rate or a US dollar quote.
        name = (m["quote"] or m["prefix"] or "").lower().removesuffix("s")
        if (not name or name in _SHORT_RATE_NAMES) and not _RATE_BOUNDARY.match(
            m.string, m.end()
        ):
            return " "
        uncertain = bool(m["approx"] or m["qualifier"])
        if not units and (uncertain or m["base"] != base):
            return " "
        return add(base, next(iter(units), ""), m["value"], uncertain=uncertain)

    # A truncated response must not borrow a base or a rates table from a
    # different lookup, the request, or a previous turn.
    for text in sources:
        text = _BASE_RATES.sub(reply, text)
        text = _PER_RATE.sub(
            lambda m: add(
                currency(m["base"]),
                currency(m["quote"]) if m["quote"] else _RATE_SIGNS[m["sign"]],
                m["value"] or m["price"],
            ),
            text,
        )
        text = _PAIR.sub(lambda m: add(m[1], m[2], m[3]), text)
        text = _UNIT_RATE.sub(equation, text)
        text = _UNCLEAR_PAIR.sub(lambda m: add(m[1], m[2], m[3], uncertain=True), text)
        quotes.update(_quoted_rates(text))
    return quotes, targets, unclear


def _conversion_target(blocks: Sequence[Block], claim: _Claim) -> str:
    """A named output column such as amount_jpy disambiguates the pair."""
    block, col = claim.seq
    header = blocks[block].header or []
    if not 0 <= col < len(header):
        return ""
    target = re.fullmatch(
        rf"(?:(?:amount|total)[ _-])?({_RATE_CODES})", header[col].strip(), re.I
    )
    return _rate_code(target[1].upper()) if target else ""


def _quoted_rates(text: str) -> Set[Tuple[str, float]]:
    """Currency quotes and labeled decimal lists (empty currency).
    An invoice amount alone is insufficient.
    """
    quotes = {
        (key or code, _number(value)) for key, code, value in _RATE_QUOTE.findall(text)
    }
    columns: Tuple[int, ...] = ()
    for line in text.splitlines():
        if columns and _TABLE_RULE.match(line):
            continue
        label, _, values = line.partition(":")
        if label.strip().lower() in ("rates", "exchange rates") and re.fullmatch(
            r"\s*\d+\.\d+(?:[,\s]+\d+\.\d+)*\s*", values
        ):
            for value in re.findall(r"\d+\.\d+", values):
                if not float(value).is_integer():
                    quotes.add(("", float(value)))
        cells = [
            cell.strip().strip('"')
            for cell in re.split(r"[,|\t]", line.strip().strip("|"), maxsplit=MAX_COLS)
        ]
        if columns and max(columns) < len(cells):
            key, value = (cells[i] for i in columns)
            if re.fullmatch("[A-Z]{3}", key) and _PURE_NUMBER.match(value):
                quotes.add((key, _number(value)))
                continue
        header = {c.lower().replace("_", " "): i for i, c in enumerate(cells)}
        code = header.get("currency", header.get("code"))
        rate = header.get("rate", header.get("exchange rate"))
        columns = (code, rate) if code is not None and rate is not None else ()
    return quotes


def _conversion_rows(
    blocks: Sequence[Block],
    claims: Sequence[_Claim],
    factors: Set[Tuple[str, float, bool]],
) -> Iterable[Tuple[str, float, bool, List[_Claim]]]:
    """Compare only the money claims in a scanned row, even in a wide table."""
    by_row: Dict[int, List[_Claim]] = {}
    for claim in claims:
        block, col = claim.seq
        if (
            claim.kind == "money"
            and col >= 0
            and _PURE_NUMBER.match(blocks[block].rows[claim.pos][col])
        ):
            by_row.setdefault(claim.row, []).append(claim)
    for amounts in by_row.values():
        first = amounts[0]
        row = blocks[first.seq[0]].rows[first.pos]
        cells = {cell.strip() for cell in row}
        for currency, rate, divide in factors:
            if currency in cells:
                yield _rate_code(currency), rate, divide, amounts


def _mark_conversions(
    path: str,
    blocks: Sequence[Block],
    claims: Sequence[_Claim],
    records: Sequence[Dict[str, Any]],
    sources: Sequence[Dict[str, Any]],
    shown: Sequence[str],
    query: str,
    context: str,
) -> None:
    """Check all successful writers, even after a failed or partial write.

    The earlier cutoff for evidence still excludes read-backs of partial files.
    No attempt can establish a rate by printing its own output.
    """
    name = _basename(path)
    factors = set()
    for record in records:
        if _name(record) != "run_python" or not _ran(record) or record.get("failed"):
            continue
        args = record.get("args")
        code = args.get("code") if isinstance(args, dict) else None
        if isinstance(code, str) and "{" in code and _may_change(record, name):
            factors.update(_rate_factors(code))
    if not factors:
        return
    independent = [
        *shown,
        *(
            evidence_text(r, code_literals=True)
            for r in sources
            if not _may_change(r, name)
        ),
    ]
    # Earlier messages can provide a rate without making a prior result
    # independent evidence for the new file or a copied script literal.
    quotes, pairs, unclear = _rate_evidence([*independent, context])
    quotes.update(_stated_rates(query, request=True))
    quotes.update(_stated_rates(context))
    quotes = {(_rate_code(code), value) for code, value in quotes}
    amounts = _Corpus(_money_evidence("\n\n".join(independent))).numbers
    for currency, rate, divide, row in _conversion_rows(blocks, claims, factors):
        targets = pairs.get((currency, rate, divide), set())
        possible = unclear.get((currency, rate, divide), set())
        quoted = (currency, rate) in quotes or ("", rate) in quotes or "" in targets
        for original in row:
            number = original.value.number
            if number not in amounts:
                continue
            result = number / rate if divide else number * rate
            for claim in row:
                if claim.conversion_sourced or number == claim.value.number:
                    continue
                if not _rounds_to(result, claim.value):
                    continue
                target = (
                    _conversion_target(blocks, claim) if targets or possible else ""
                )
                if (
                    quoted
                    or (targets and (not target or target in targets))
                    or claim.value.number in amounts
                ):
                    claim.conversion_sourced = True
                elif not possible or (target and target not in possible):
                    claim.conversion_sourced = False


def _unsupported(
    claims: Sequence[_Claim],
    rows: Sequence[Sequence[float]],
    plain: Sequence[str],
    general: _Corpus,
    money: _Corpus,
    request_numbers: Sequence[float],
    data_numbers: Sequence[float] = (),
) -> List[_Claim]:
    """Figures in *claims* with no source, minus totals computed from them.

    *data_numbers* — numbers from data rows the tools returned — may be the
    operands of a percentage the file shows without them.
    """
    known = [
        c.marked
        or _holds(money if c.kind == "money" else general, c.value)
        or (c.alt is not None and _holds(money, c.alt))
        or (c.kind == "money" and _bare_amount_holds(general, c.value))
        for c in claims
    ]
    for i, claim in enumerate(claims):
        if claim.conversion_sourced is not None:
            known[i] = claim.marked or claim.conversion_sourced
    plain_known = list(
        dict.fromkeys(
            [v.number for v in (_value(t) for t in plain) if general.holds(v)]
            + list(data_numbers)
        )
    )[:40]
    for _ in range(4):
        changed = False
        for index in range(len(claims)):
            # The rate printed beside a conversion is not a second source.
            if known[index] or claims[index].conversion_sourced is not None:
                continue
            if _follows(index, claims, known, rows, request_numbers, plain_known):
                known[index] = changed = True
        if not changed:
            break
    missing = [k for k, ok in enumerate(known) if not ok]
    # A coincidental request number (say, "150 rows") cannot justify a
    # script-supplied conversion by making it look like a derived total.
    roots = [
        k
        for k in missing
        if claims[k].conversion_sourced is False
        or not _downstream(k, claims, rows, request_numbers)
    ]
    return [claims[k] for k in (roots or missing)]


# ---------------------------------------------------------------------------
# The check
# ---------------------------------------------------------------------------


_GLUED_UNIT = re.compile(r"(\d)([A-Za-zµμ°])")

#: Dates and clock times in the request are not quantities to multiply by.
_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"|(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)"
)


def _typed_numbers(records: Sequence[Dict[str, Any]]) -> FrozenSet[float]:
    """Every number the model typed into a call this turn: in a script, a
    command, or any other argument. The text of a document or data file it
    wrote by hand is left out; that file is not one a program built."""
    numbers: Set[float] = set()
    for record in records:
        name = _name(record)
        args = record.get("args") or {}
        if _has(name, _WRITE_WORDS) and not _has(name, _EXEC_WORDS):
            target = args.get("file_path") if isinstance(args, dict) else None
            suffix = os.path.splitext(str(target or ""))[1].lower()
            if suffix in DELIVERABLE_SUFFIXES:
                continue
        for text in arg_strings(args):
            for n in _ANY_NUMBER.findall(_spelled_out(text)):
                numbers.add(_number(n))
    return frozenset(numbers)


def _mentioned(claim: _Claim, answer: str) -> bool:
    named = {_number(n) for n in _ANY_NUMBER.findall(_spelled_out(answer))}
    return claim.value.number in named


#: A script the request names is how the file gets built, not where figures come from.
_CODE_SUFFIXES = frozenset({".py", ".js", ".ts", ".sh", ".ps1", ".bat", ".ipynb"})


#: Tools that bring in outside data: a web page, a download, an indexed document.
_LOOKUP_WORDS = ("web", "fetch", "download", "query")


def _data_source(path: str) -> bool:
    """A file figures could come from: not a script, not a skill's own pages."""
    parts = [p.lower() for p in re.split(r"[\\/]", path) if p]
    return (
        bool(parts)
        and os.path.splitext(parts[-1])[1] not in _CODE_SUFFIXES
        and parts[-1] != "skill.md"
        and "skills" not in parts[:-1]
    )


def _outside_sources(
    records: Sequence[Dict[str, Any]], input_names: Sequence[str], written: Set[str]
) -> bool:
    """The turn read a data file other than *written*, or looked something up."""
    paths = list(input_names)
    for record in records:
        name = _name(record)
        if not _ran(record) or record.get("failed"):
            continue
        if _has(name, _LOOKUP_WORDS):
            return True
        if _has(name, _WRITE_WORDS + _EXEC_WORDS):
            continue
        args = record.get("args") or {}
        paths += [
            args[key]
            for key in _PATH_ARGS
            if isinstance(args, dict) and isinstance(args.get(key), str)
        ]
    return any(_basename(p) not in written and _data_source(p) for p in paths)


#: Longer requests are never exempted, so the scan below stays bounded.
_MAX_REQUEST = 4000
#: Words, file names ("sales.csv") and the punctuation that ends a phrase.
_TOKEN = re.compile(r"[\w'&]+(?:[.-][\w'&]+)*|[.,;:!?]")
_FILE_TOKEN = re.compile(r"[\w'&-]+(?:\.[\w-]+)*\.[A-Za-z][A-Za-z0-9]{1,5}")
_DATA_WORDS = frozenset(
    "data dataset datasets row rows record records entry entries figure figures "
    "number numbers value values amount amounts sale sales price prices "
    "transaction transactions order orders invoice invoices expense expenses "
    "budget budgets spreadsheet spreadsheets table tables workbook workbooks csv "
    "content list lists customer customers user users name names email emails "
    "balance balances account accounts contact contacts employee employees "
    "salary salaries revenue revenues profit profits cost costs score scores "
    "grade grades reading readings measurement measurements log logs stats "
    "statistics metrics inventory receipts receipt quotes listings".split()
)
#: Words that only ever mean invented data, when a data word follows:
#: "fake customer list", "dummy data", "made-up numbers".
_INVENTION_WORDS = frozenset(
    "fake faked dummy mock mocked mock-up mockup made-up make-believe invented "
    "fictional fictitious fabricated imaginary placeholder placeholders "
    "synthetic".split()
)
#: Verbs that ask for invention: "make up 10 orders", "invent some prices".
_INVENTION_VERBS = frozenset("invent fabricate".split())
#: "make up" only as a request, not "the products that make up our revenue".
_MAKE_UP_LEAD = frozenset(
    ", ; : . ! ? please pls just and then to can could would will you i we "
    "also simply so or".split()
)
_FILLERS = frozenset(
    "a an some few several more the test sample example demo customer product "
    "user employee transaction financial contact new extra up".split()
)
_KEEP_HYPHENATED = frozenset("made-up mock-up make-believe".split())
_NEGATIONS = frozenset(
    "no not never without avoid nothing none nor neither instead rather cannot "
    "dont".split()
)
#: Any of these means the figures are meant to be real.
_REAL_WORDS = frozenset(
    "actual actually real genuine verified verifiable current currently today "
    "todays tonight yesterday live latest official true accurate factual "
    "authentic existing recent recently historical published reported "
    "documented sourced cited stock msrp market database db crm erp from via "
    "census correct".split()
)
#: First person beside a data word means the user's own figures: "our sales",
#: "the prices we charge", "my expenses".
_OWNERS = frozenset("our ours my mine we us".split())
_OWNER_REACH = 3
#: A clause after one of these is judged on its own: "fake names, but the
#: prices must be correct", "dummy layout, then fill in my expenses".
_CONTRASTS = frozenset("but then except however though although".split())
_CLAUSE_ENDS = frozenset(".;:!?")
#: Data words that name a container, not the figures in it.
_CONTAINER_WORDS = frozenset(
    "content list lists table tables spreadsheet spreadsheets workbook "
    "workbooks csv".split()
)
_PERIOD_UNITS = frozenset("week month year quarter season weekend".split())
_FINANCE_WORDS = frozenset(
    "revenue revenues earnings sales profit profits income stock shares share "
    "price prices results guidance margin margins".split()
)
_PERIOD_TOKEN = re.compile(r"(?:19|20)\d\d|q[1-4]|h[12]|fy\d{0,4}")


def _word(token: str) -> str:
    """*token* lowercased, without a trailing possessive: "today's" -> "today"."""
    word = token.lower().strip("'")
    return word[:-2] if word.endswith("'s") else word


def _negation(word: str) -> bool:
    return word in _NEGATIONS or word.endswith("n't")


def _is_period(word: str) -> bool:
    return bool(_PERIOD_TOKEN.fullmatch(word))


def _request_tokens(text: str) -> List[str]:
    """Split *text* once; hyphenated words are split unless they are one idea."""
    tokens: List[str] = []
    for token in _TOKEN.findall(text.replace("’", "'")):
        if "-" in token and "." not in token and token.lower() not in _KEEP_HYPHENATED:
            tokens += [part for part in token.split("-") if part]
        else:
            tokens.append(token)
    return tokens


def _invention_at(words: Sequence[str], i: int) -> int:
    """Where an unambiguous ask for invented data starting at ``words[i]`` ends.

    The data word must follow at once or after a few filler words ("a fake
    customer list", "make up 10 sample orders"), so "fake Rolex prices" and
    "the regions that make up our sales" don't count. Returns the index just
    past the invented data words ("fake customer data"), or 0 for none.
    """
    word = words[i]
    if word in ("make", "makes", "making"):
        if words[i + 1 : i + 2] != ["up"] or (i and words[i - 1] not in _MAKE_UP_LEAD):
            return 0
        start = i + 2
    elif word == "made" and words[i + 1 : i + 2] == ["up"]:
        start = i + 2
    elif word in _INVENTION_WORDS or word in _INVENTION_VERBS:
        start = i + 1
    elif word == "random":
        if words[i + 1 : i + 2] == [] or words[i + 1] not in _DATA_WORDS:
            return 0
        start = i + 1
    else:
        return 0
    for j in range(start, min(start + 4, len(words))):
        if words[j] in _DATA_WORDS:
            end = j + 1
            while end < min(j + 4, len(words)) and words[end] in _DATA_WORDS:
                end += 1
            return end
        if words[j] not in _FILLERS and not words[j].isdigit():
            return 0
    return 0


def _invented(words: Sequence[str]) -> List[bool]:
    """Which words sit inside an invention phrase ("our *fake numbers*")."""
    covered = [False] * len(words)
    for i in range(len(words)):
        for j in range(i, _invention_at(words, i)):
            covered[j] = True
    return covered


def _own_figures(words: Sequence[str], covered: Sequence[bool]) -> bool:
    """The request wants the user's own figures beside the invented parts.

    A data word outside every invention phrase counts when first person sits
    within ``_OWNER_REACH`` words ("our price list", "the prices we charge"),
    when "keep" or "fill in" leads to it, or when it is in a clause after
    "but" or "then" that invents nothing ("fake names, but the prices must
    be correct"). Container words ("table", "list") don't count.
    """
    figure = [
        w in _DATA_WORDS and w not in _CONTAINER_WORDS and not c
        for w, c in zip(words, covered)
    ]
    contrast = invents = names_figures = False
    last_figure = last_owner = -_OWNER_REACH - 1
    for i, word in enumerate(words):
        if word in _CLAUSE_ENDS or word in _CONTRASTS:
            if contrast and names_figures and not invents:
                return True
            contrast = word in _CONTRASTS
            invents = names_figures = False
            if word in _CLAUSE_ENDS:
                last_figure = last_owner = -_OWNER_REACH - 1
            continue
        invents = invents or covered[i]
        names_figures = names_figures or figure[i]
        if word in _OWNERS:
            if i - last_figure <= _OWNER_REACH:
                return True
            last_owner = i
        if figure[i]:
            if i - last_owner <= _OWNER_REACH:
                return True
            last_figure = i
        leads = word == "keep" or (word == "fill" and words[i + 1 : i + 2] == ["in"])
        if leads and any(figure[i + 1 : i + 2 + _OWNER_REACH]):
            return True
    return contrast and names_figures and not invents


def _points_at_real_data(
    tokens: Sequence[str], words: Sequence[str], written: Set[str]
) -> bool:
    """Anything in the request says the figures should be real.

    A named company or product counts in two shapes only: a capitalised name
    with "'s" before a finance word ("Apple's revenue"), or a capitalised,
    all-caps or camelCase name right before a number ("RTX 4090", "iPhone
    16"). A lowercase or bare name ("nvidia sales", "Microsoft") is not seen.
    """
    sentence_start = True
    for i, (token, word) in enumerate(zip(tokens, words)):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        capital_next = tokens[i + 1][:1].isupper() if nxt else False
        negated = any(_negation(w) for w in words[max(0, i - 2) : i])
        if word in _REAL_WORDS and not negated and (word, nxt) != ("from", "scratch"):
            return True
        if _is_period(word) or (
            word in ("this", "last", "past") and nxt in _PERIOD_UNITS
        ):
            return True
        if word == "per" and (nxt == "the" or capital_next):
            return True
        if word in ("at", "on") and capital_next:
            return True
        if word in ("according", "based") and nxt in ("to", "on"):
            return True
        if (
            token.lower().endswith("'s")
            and token[:1].isupper()
            and nxt in _FINANCE_WORDS
        ):
            return True
        if nxt.isdigit() and (
            (token[:1].isupper() and not sentence_start)
            or (len(token) > 1 and token.isupper())
            or (token[:1].islower() and any(c.isupper() for c in token[1:]))
        ):
            return True
        if _FILE_TOKEN.fullmatch(token):
            name = token.lower()
            if _data_source(name) and name not in written:
                return True
        sentence_start = token in (".", "!", "?", ";")
    return False


def asks_for_invented_data(query: str, written: Collection[str] = ()) -> bool:
    """*query* clearly asks for invented data to be put in a file.

    Only explicit invention counts: "fake", "dummy", "mock", "made-up",
    "make up", "invent", "fictional", "placeholder", "synthetic", and
    "random" right before a data word. "Sample", "example", "demo" and
    "test" are ambiguous and don't. Any negation ("no fake numbers") or
    sign of real figures means warn: a source, "actual" or "correct", a
    period such as "Q3" or "2024", a named input file, a URL, the user's
    own figures beside the invented ones (:func:`_own_figures`), or a named
    company in the shapes :func:`_points_at_real_data` lists. Linear in the
    request, and a request over ``_MAX_REQUEST`` characters is never exempted.
    """
    text = query or ""
    if len(text) > _MAX_REQUEST:
        return False
    lowered = text.lower()
    if "http://" in lowered or "https://" in lowered or "www." in lowered:
        return False
    tokens = _request_tokens(text)
    words = [_word(t) for t in tokens]
    real_negations = {
        j
        for j, w in enumerate(words)
        if _negation(w) and any(x in _REAL_WORDS for x in words[j + 1 : j + 3])
    }
    if any(_negation(w) and j not in real_negations for j, w in enumerate(words)):
        return False
    covered = _invented(words)
    if not any(covered) or _own_figures(words, covered):
        return False
    known = {name.lower() for name in written}
    return not _points_at_real_data(tokens, words, known)


def _listed(values: Sequence[str], room: Optional[int] = None) -> str:
    """Up to :data:`_SHOWN` whole *values*, within *room* characters, then a count."""
    kept: List[str] = []
    for value in values[:_SHOWN]:
        if kept and room is not None and len(", ".join([*kept, value])) > room:
            break
        kept.append(value)
    rest = len(values) - len(kept)
    return ", ".join(kept) + (f" and {rest} more" if rest else "")


def file_findings(
    files: Mapping[str, Sequence[Block]],
    records: Sequence[Dict[str, Any]],
    *,
    query: str = "",
    context: str = "",
    inputs: Sequence[str] = (),
    input_names: Sequence[str] = (),
    answer: str = "",
    built: Collection[str] = (),
) -> List[Finding]:
    """Figures in *files* (path → blocks) that nothing this turn supports.

    Evidence is the tool results in *records*, the text of *inputs* (files
    the tools were pointed at), the request (*query*) and earlier turns
    (*context*). A script's output sources an amount only when it computed
    from files read this turn (*input_names* are the files *inputs* hold).
    An answer that says its figures are unverified and names a
    value has already told the user about it. A request that clearly asks for
    invented data ("fake", "dummy", "make up") has no source to find, so
    nothing is reported, unless the turn read another file or looked
    something up: the figures were meant to come from it. Which requests
    count, and which signs of real figures (the user's own data, a named
    company in two shapes only) cancel that, is :func:`asks_for_invented_data`.

    *built* are the paths in *files* a script or a tool produced, rather than
    the model typing their text. A figure in one of those is the program's
    output unless the call typed the figure or a rate the file itself
    shows was used to compute it.
    """
    if not files:
        return []
    typed = _typed_numbers(records) if built else frozenset()
    written = {_basename(path) for path in files}
    read_names = _read_names(records, written) | (
        {_basename(n) for n in input_names} - written
    )
    if not _outside_sources(records, input_names, written) and asks_for_invented_data(
        query, written
    ):
        return []
    input_texts = [_spelled_out(t) for t in inputs]
    sources = _source_records(records, written)
    shown_inputs = [_spelled_out(query or "")] + input_texts
    copied = _copied_numbers(sources, shown_inputs)
    found = [
        (_spelled_out(t), c)
        for t, c in _evidence_texts(records, written, read_names, copied)
    ]
    texts = [t for t, _ in found] + input_texts
    query = _spelled_out(query or "")
    context = _spelled_out(context or "")
    # "27W", "8GB": a unit glued to its number still shows the number.
    general = _Corpus(_GLUED_UNIT.sub(r"\1 \2", "\n".join([context, query] + texts)))
    # An amount a script computed from this turn's files sources a money
    # figure; one it echoed from them, or a "60 Hz", still doesn't.
    seen = {
        _number(n)
        for t in [context] + [t for t, c in found if not c] + input_texts
        for n in _ANY_NUMBER.findall(t)
    }
    computed = [
        _ANY_NUMBER.sub(
            lambda m: " " if _number(m.group(0)) in seen else m.group(0),
            _UNIT.sub(" ", t),
        )
        for t in [t for t, c in found if c]
        + _script_written(files, records, read_names, written, copied)
    ]
    money = _Corpus(
        "\n".join([query] + [_money_evidence(t) for t in [context] + texts] + computed)
    )
    request_numbers = [
        _number(n) for n in _ANY_NUMBER.findall(_TIMESTAMP.sub(" ", query or ""))
    ][:20]
    data_numbers = list(
        dict.fromkeys(
            _number(n)
            for t in texts
            for line in t.splitlines()
            if len(line) <= 400 and _TABULAR.search(line)
            for n in re.split(r"[,;\t|]", line)
            if _PURE_NUMBER.match(n)
        )
    )[:20]
    admitted = admits_unverified(answer or "")
    findings: List[Finding] = []
    for path, blocks in files.items():
        if _BLANKET.search(blocks_text(blocks)):
            continue
        claims, rows, plain = _scan(blocks)
        if not claims:
            continue
        _mark_conversions(
            path, blocks, claims, records, sources, shown_inputs, query, context
        )
        missing = _unsupported(
            claims, rows, plain, general, money, request_numbers, data_numbers
        )
        if admitted:
            missing = [c for c in missing if not _mentioned(c, answer)]
        if path in built:
            missing = [
                c
                for c in missing
                if c.value.number in typed or c.conversion_sourced is not None
            ]
        if not missing:
            continue
        shown = list(dict.fromkeys(c.shown for c in missing))
        listed = _listed(shown, _SHOWN_CHARS)
        name = re.split(r"[\\/]", path.rstrip("\\/"))[-1]
        findings.append(
            Finding(
                FILE,
                f"`{name}` has figures no tool result this turn supports: "
                f"{_listed(shown)}.",
                f"`{name}` has figures I found no source for this turn: {listed}",
            )
        )
    return findings
