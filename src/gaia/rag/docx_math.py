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


def _group(text: str) -> str:
    """Parenthesize *text* unless it is a single name or number."""
    return text if re.fullmatch(r"[\d.]+|[^\W\d_]*", text) else f"({text})"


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
    if name == "t":
        return elem.text or ""
    if name == "f":
        return f"{_group(part('num'))}/{_group(part('den'))}"
    if name in ("sSup", "sSub", "sSubSup"):
        return _group(part("e")) + scripts()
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
