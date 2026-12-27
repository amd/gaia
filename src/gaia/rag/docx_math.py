# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""One-line text for the equations (OMML) stored in Word files."""

import re

_M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

#: The equation elements a Word paragraph can hold.
MATH_TAGS = (f"{_M}oMath", f"{_M}oMathPara")

# Tracked changes: a deleted part of an equation keeps ordinary text.
_SKIPPED = (f"{_W}del", f"{_W}moveFrom")


def _is_bracketed(text: str) -> bool:
    """Whether the parenthesis that opens *text* closes at its end."""
    depth = 0
    for index, char in enumerate(text):
        depth += (char == "(") - (char == ")")
        if depth <= 0:
            return char == ")" and index == len(text) - 1
    return False


def _group(text: str) -> str:
    """Parenthesize *text* unless it is a single name, number or group."""
    if re.fullmatch(r"[\d.]+|[^\W\d_]*", text) or _is_bracketed(text):
        return text
    return f"({text})"


def _marked(text: str, mark: str) -> str:
    """*text* under (or over) an accent, as people type it: x and a bar is x̄."""
    if not text or not mark:
        return text
    if len(text) > 1 and not _is_bracketed(text):
        text = f"({text})"
    return text + ("\u0304" if mark in "\u0305\u00af" else mark)


def equation_text(elem) -> str:
    """The text of an OMML element, with fractions, powers and roots on one line."""

    def part(name: str) -> str:
        child = elem.find(_M + name)
        return "" if child is None else equation_text(child)

    def prop(name: str, default: str) -> str:
        # A property without a value is an empty one, not the default.
        child = elem.find(f"{elem.tag}Pr/{_M}{name}")
        return default if child is None else child.get(f"{_M}val", "")

    def scripts() -> str:
        sub, sup = _group(part("sub")), _group(part("sup"))
        return (f"_{sub}" if sub else "") + (f"^{sup}" if sup else "")

    if elem.tag in _SKIPPED:
        return ""
    name = elem.tag.rpartition("}")[2] if isinstance(elem.tag, str) else ""
    if name and elem.find(f"{elem.tag}Pr/{_M}ctrlPr/{_W}del") is not None:
        # Its bar or sign was deleted; what is left of its parts stays.
        return "".join(equation_text(child) for child in elem)
    if name == "t":
        return elem.text or ""
    if name == "f":
        # Without a bar it is no division: "n choose k" is Word's own "n¦k".
        line = "¦" if prop("type", "bar") == "noBar" else "/"
        return f"{_group(part('num'))}{line}{_group(part('den'))}"
    if name == "acc":
        return _marked(part("e"), prop("chr", "\u0302"))
    if name == "bar":
        return _marked(part("e"), "\u0304" if prop("pos", "bot") == "top" else "\u0332")
    if name in ("sSup", "sSub", "sSubSup"):
        return _group(part("e")) + scripts()
    if name in ("limLow", "limUpp"):
        mark = "_" if name == "limLow" else "^"
        return f"{part('e')}{mark}{_group(part('lim'))}"
    if name == "rad":
        degree = part("deg")
        root = f"root {degree} of " if degree else "√"
        return f"{root}({part('e')})"
    if name == "nary":
        return f"{prop('chr', '∫')}{scripts()} {part('e')}"
    if name == "func":
        return f"{part('fName')}({part('e')})"
    children = [equation_text(child) for child in elem]
    if name == "d":
        inner = prop("sepChr", "|").join(filter(None, children))
        return f"{prop('begChr', '(')}{inner}{prop('endChr', ')')}"
    if name == "m":
        return "[" + "; ".join(filter(None, children)) + "]"
    if name == "mr":
        return ", ".join(children)
    if name in ("eqArr", "oMathPara"):
        return "\n".join(filter(None, children))
    return "".join(children)
