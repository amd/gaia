# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Excel formulas saved without a result, as openpyxl and most exporters write them."""

import re
import zipfile
from typing import Any, BinaryIO, Iterator, Optional, Tuple, Union
from xml.etree.ElementTree import Element, iterparse

from gaia.utils.parsing import one_line

NOT_CALCULATED = "(not calculated)"

_SHEET_PART = re.compile(r"xl/worksheets/[^/]+\.xml", re.I)


class UncalculatedFormula(str):
    """The text shown for a formula with no saved result. Never a value to total."""


def _tag(element: Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def is_uncalculated(cell: Element) -> bool:
    """Whether a sheet XML ``<c>`` element is a formula with no saved result.

    openpyxl writes an empty ``<v/>``. A ``t="str"`` cell with an empty value
    is a formula whose result is the empty text.
    """
    if cell.get("t") == "str":
        return False
    parts = {_tag(child): child.text for child in cell}
    return "f" in parts and not parts.get("v")


def has_uncalculated_formulas(source: Union[str, BinaryIO]) -> bool:
    """Whether any sheet of the .xlsx *source* holds such a formula."""
    with zipfile.ZipFile(source) as archive:
        for name in archive.namelist():
            if not _SHEET_PART.fullmatch(name):
                continue
            with archive.open(name) as sheet:
                for _event, element in iterparse(sheet):
                    tag = _tag(element)
                    if tag == "c" and is_uncalculated(element):
                        return True
                    if tag == "row":
                        element.clear()
    return False


def uncalculated_formula(saved: Any, source: Any) -> Optional[UncalculatedFormula]:
    """What to show for an openpyxl cell whose formula has no saved result, else None.

    *saved* is the cell from a ``data_only=True`` workbook and *source* the
    same cell from one loaded with its formulas.
    """
    if source.data_type != "f" or saved.value is not None or saved.data_type == "str":
        return None
    # An array formula is an object holding its text; a data table has none.
    formula = getattr(source.value, "text", source.value)
    if not isinstance(formula, str) or formula.strip() in ("", "="):
        formula = "formula"
    return UncalculatedFormula(f"{one_line(formula)} {NOT_CALCULATED}")


def rows_with_formulas(saved: Any, formulas: Any = None) -> Iterator[Tuple[Any, ...]]:
    """Each row's values from a read-only sheet, uncalculated formulas shown as text.

    *formulas* is the same sheet loaded with its formulas, or None when the
    workbook has no uncalculated ones.
    """
    if formulas is None:
        yield from saved.iter_rows(values_only=True)
        return
    for cells, sources in zip(saved.iter_rows(), formulas.iter_rows()):
        yield tuple(
            cell.value if text is None else text
            for cell, text in (
                (cell, uncalculated_formula(cell, source))
                for cell, source in zip(cells, sources)
            )
        )
