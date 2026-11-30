# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Read a finished HTML page and list what is concretely wrong with it.

Nothing is rendered: the page is parsed with the standard library and its
``<style>`` blocks are split into rules with regular expressions. That is
enough for the faults a model makes most often when it writes a page in one
go (no dark theme, colours outside the tokens, a button whose text matches its
fill, one typeface, a fixed-width grid that scrolls sideways on a phone,
placeholder copy), and each finding names where it is and how to fix it.

It is a checker for pages written the way the ``ui-design`` skill teaches
(colours as custom properties on ``:root``); it does not claim a page is good,
only that these faults are absent.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

import design_data

#: Largest page read; a hand-written page is far smaller.
MAX_PAGE_BYTES = 2 * 1024 * 1024
#: Narrowest phone the page must fit without scrolling sideways.
PHONE_WIDTH = 390
#: Blocks sharing one card class before the page reads as a wall of boxes.
MAX_SAME_CARDS = 10
#: A table with fewer columns than this fits a phone without its own scrollbar.
WIDE_TABLE_COLUMNS = 4
MIN_FONT_SIZES = 4
MAX_FONT_SIZES = 24
#: A headline smaller than this (in rem) gives the page no focal point.
MIN_DISPLAY_REM = 2.25
#: Findings listed per rule; the rest are counted.
MAX_EXAMPLES = 4


@dataclass
class Finding:
    """One fault: the rule broken, where, what is wrong and how to fix it."""

    rule: str
    where: str
    problem: str
    fix: str

    def as_dict(self) -> Dict[str, str]:
        return {
            "rule": self.rule,
            "where": self.where,
            "problem": self.problem,
            "fix": self.fix,
        }


@dataclass
class _Element:
    tag: str
    attrs: Dict[str, str]
    line: int
    parents: Tuple[int, ...]


@dataclass
class _Document:
    elements: List[_Element] = field(default_factory=list)
    title: str = ""
    css: List[Tuple[str, int]] = field(default_factory=list)
    text: List[Tuple[str, int]] = field(default_factory=list)


_VOID = frozenset(
    "area base br col embed hr img input link meta source track wbr".split()
)


class _Reader(HTMLParser):
    """Collects elements with their line and ancestors, the title, CSS and text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.doc = _Document()
        self._open: List[int] = []
        self._in: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        element = _Element(
            tag, {k: (v or "") for k, v in attrs}, self.getpos()[0], tuple(self._open)
        )
        self.doc.elements.append(element)
        if tag in ("style", "title", "script"):
            self._in = tag
        if tag not in _VOID:
            self._open.append(len(self.doc.elements) - 1)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        self.doc.elements.append(
            _Element(
                tag,
                {k: (v or "") for k, v in attrs},
                self.getpos()[0],
                tuple(self._open),
            )
        )

    def handle_endtag(self, tag: str) -> None:
        if tag == self._in:
            self._in = None
        for depth in range(len(self._open) - 1, -1, -1):
            if self.doc.elements[self._open[depth]].tag == tag:
                del self._open[depth:]
                break

    def handle_data(self, data: str) -> None:
        line = self.getpos()[0]
        if self._in == "style":
            self.doc.css.append((data, line))
        elif self._in == "title":
            self.doc.title += data
        elif self._in != "script" and data.strip():
            # Text inside an <svg> is a label, checked like any other copy.
            self.doc.text.append((data, line))


# ---------------------------------------------------------------------------
# CSS
# ---------------------------------------------------------------------------


@dataclass
class _Rule:
    selector: str
    body: str
    line: int
    #: The at-rules this rule sits inside, outermost first.
    context: Tuple[str, ...]


_COMMENT = re.compile(r"/\*.*?\*/", re.S)


def _rules(css: str, first_line: int) -> List[_Rule]:
    """Flat style rules of *css*, each with the ``@media`` blocks around it."""
    css = _COMMENT.sub(lambda m: "\n" * m.group().count("\n"), css)
    rules: List[_Rule] = []
    context: List[str] = []
    depth_of_context: List[int] = []
    depth = 0
    start = 0
    for index, char in enumerate(css):
        if char == "{":
            prelude = css[start:index].strip()
            line = first_line + css.count("\n", 0, index)
            end = _matching_brace(css, index)
            if prelude.startswith("@") and not prelude.startswith(
                ("@font-face", "@page")
            ):
                context.append(prelude)
                depth_of_context.append(depth)
                depth += 1
                start = index + 1
                continue
            body = css[index + 1 : end]
            if "{" not in body:
                rules.append(_Rule(prelude, body, line, tuple(context)))
            depth += 1
            start = index + 1
        elif char == "}":
            depth -= 1
            if depth_of_context and depth == depth_of_context[-1]:
                context.pop()
                depth_of_context.pop()
            start = index + 1
    return rules


def _matching_brace(css: str, opening: int) -> int:
    depth = 0
    for index in range(opening, len(css)):
        if css[index] == "{":
            depth += 1
        elif css[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return len(css)


def _declarations(body: str) -> Dict[str, str]:
    found: Dict[str, str] = {}
    for part in body.split(";"):
        name, colon, value = part.partition(":")
        if colon and name.strip():
            found[name.strip().lower()] = value.strip()
    return found


_HEX_COLOUR = re.compile(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b")
_COLOUR_FUNCTION = re.compile(r"\b(?:rgba?|hsla?)\([^)]*\)")
_VAR = re.compile(r"var\(\s*(--[\w-]+)")
_VAR_CALL = re.compile(r"var\(\s*(--[\w-]+)[^)]*\)")
_NEUTRAL_SHADOW = re.compile(r"rgba?\(\s*0\s*[, ]\s*0\s*[, ]\s*0\b")
_SIX_HEX = re.compile(r"\A#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")


def _is_token_block(rule: _Rule) -> bool:
    """*rule* defines theme tokens: ``:root``, ``html``, or a theme selector."""
    selector = rule.selector.strip()
    return bool(selector) and all(
        re.fullmatch(
            r"(:root|html|body)?(\[data-theme[^\]]*\]|\.dark|\.light)?", part.strip()
        )
        and part.strip()
        for part in selector.split(",")
    )


def _is_dark_context(rule: _Rule) -> bool:
    if any("prefers-color-scheme" in c and "dark" in c for c in rule.context):
        return True
    return bool(re.search(r"data-theme[^\]]*dark|\.dark\b", rule.selector))


def _tokens(rules: List[_Rule]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """``(light, dark)`` custom properties; dark starts from the light values."""
    light: Dict[str, str] = {}
    dark: Dict[str, str] = {}
    for rule in rules:
        if not _is_token_block(rule):
            continue
        target = dark if _is_dark_context(rule) else light
        for name, value in _declarations(rule.body).items():
            if name.startswith("--"):
                target[name] = value
    return light, {**light, **dark}


def _colour_of(value: str, tokens: Dict[str, str]) -> Optional[str]:
    """The hex colour *value* resolves to through ``var()``, if it is one."""
    for _ in range(4):
        value = value.strip()
        if _SIX_HEX.match(value):
            return value
        match = _VAR.match(value)
        if not match or match.group(1) not in tokens:
            return None
        value = tokens[match.group(1)]
    return None


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

_PLACEHOLDER = re.compile(
    r"lorem ipsum|dolor sit amet|\byour (?:text|title|company|name) here\b|"
    r"\bplaceholder\b|\b(?:feature|item|card|section|slide) (?:title|one|two|three|\d)\b|"
    r"\bjohn doe\b|\bjane doe\b|\btodo\b|\bxxx+\b|\bheadline goes here\b",
    re.I,
)
_EMOJI = re.compile(
    "[\U0001f300-\U0001faff\U00002600-\U000027bf\U0001f000-\U0001f2ff⭐✅]"
)
_GENERIC_FAMILIES = frozenset(
    "system-ui -apple-system blinkmacsystemfont sans-serif serif monospace "
    "ui-sans-serif ui-serif ui-monospace ui-rounded inherit initial arial "
    "helvetica roboto".split()
)
_LENGTH = re.compile(r"(-?\d*\.?\d+)(px|rem|em)\b")
_CARD_CLASS = re.compile(r"card|tile|panel|box\b")


def _first_family(value: str, tokens: Dict[str, str]) -> str:
    for _ in range(3):
        match = _VAR.match(value.strip())
        if not match:
            break
        value = tokens.get(match.group(1), "")
    return value.split(",")[0].strip().strip("\"'").lower()


_FONT_SIZE_PART = re.compile(
    r"[\d.]+(?:px|rem|em|%|pt)?(?:\s*/\s*[\d.]+(?:px|rem|em|%)?)?\s+"
)


def _shorthand_family(font: str) -> str:
    """The family part of a ``font`` shorthand: "700 1rem/1.2 var(--x)" -> "var(--x)"."""
    if "var(" in font:
        return font[font.index("var(") :]
    sizes = list(_FONT_SIZE_PART.finditer(font))
    return font[sizes[-1].end() :] if sizes else font


def _rem(value: str) -> Optional[float]:
    """The largest length in *value*, in rem (16px each), if it has one."""
    sizes = [
        float(number) / (16 if unit == "px" else 1)
        for number, unit in _LENGTH.findall(value)
    ]
    return max(sizes) if sizes else None


def _in_wide_only_media(rule: _Rule) -> bool:
    """*rule* applies only above phone width."""
    for context in rule.context:
        match = re.search(r"min-width:\s*(\d+)px", context)
        if match and int(match.group(1)) > PHONE_WIDTH:
            return True
    return False


def _in_narrow_media(rule: _Rule) -> bool:
    """*rule* applies at phone width only because a ``max-width`` query says so."""
    for context in rule.context:
        match = re.search(r"max-width:\s*(\d+)px", context)
        if match and int(match.group(1)) >= PHONE_WIDTH:
            return True
    return False


def _widest_row(doc: _Document, table: int) -> int:
    """The most cells any row of the table at index *table* has."""
    cells: Dict[int, int] = {}
    for element in doc.elements:
        if element.tag in ("td", "th") and table in element.parents:
            row = element.parents[-1]
            cells[row] = cells.get(row, 0) + 1
    return max(cells.values(), default=0)


def check_page(html: str) -> List[Finding]:
    """Every fault found in *html*, most serious first."""
    reader = _Reader()
    reader.feed(html)
    reader.close()
    doc = reader.doc
    rules = [r for css, line in doc.css for r in _rules(css, line)]
    light, dark = _tokens(rules)
    findings: List[Finding] = []

    def add(rule: str, where: str, problem: str, fix: str) -> None:
        findings.append(Finding(rule, where, problem, fix))

    # -- document ----------------------------------------------------------
    if not doc.title.strip():
        add(
            "title",
            "<head>",
            "The page has no <title>.",
            "Add <title>What the page is - Brand</title> inside <head>.",
        )
    if not any(
        e.tag == "meta" and e.attrs.get("name", "").lower() == "viewport"
        for e in doc.elements
    ):
        add(
            "viewport",
            "<head>",
            "No viewport meta tag, so a phone shows the desktop layout shrunk.",
            'Add <meta name="viewport" content="width=device-width, initial-scale=1">.',
        )

    # -- themes ------------------------------------------------------------
    has_dark = any(_is_dark_context(r) for r in rules)
    if not has_dark:
        add(
            "dark-theme",
            "<style>",
            "No dark theme: nothing under @media (prefers-color-scheme: dark).",
            "Redefine the colour tokens for dark inside "
            "@media (prefers-color-scheme: dark) { :root { ... } }.",
        )

    # -- colours outside the tokens -----------------------------------------
    stray: List[str] = []
    for rule in rules:
        if _is_token_block(rule):
            continue
        for name, value in _declarations(rule.body).items():
            literals = _HEX_COLOUR.findall(value) + _COLOUR_FUNCTION.findall(value)
            # A translucent black shadow reads the same in both themes.
            if name in ("box-shadow", "text-shadow", "filter"):
                literals = [c for c in literals if not _NEUTRAL_SHADOW.match(c)]
            if literals and not name.startswith("--"):
                stray.append(
                    f"line {rule.line} {rule.selector[:40]} {{ {name}: {literals[0]} }}"
                )
    for element in doc.elements:
        for attribute in ("style", "fill", "stroke", "stop-color", "color"):
            value = element.attrs.get(attribute, "")
            literals = _HEX_COLOUR.findall(value) + _COLOUR_FUNCTION.findall(value)
            if literals:
                stray.append(
                    f"line {element.line} <{element.tag} {attribute}=...{literals[0]}>"
                )
    if stray:
        add(
            "stray-colours",
            "; ".join(stray[:MAX_EXAMPLES])
            + (
                f"; and {len(stray) - MAX_EXAMPLES} more"
                if len(stray) > MAX_EXAMPLES
                else ""
            ),
            f"{len(stray)} colour value(s) are written outside :root, so they do "
            "not change with the theme.",
            "Use a token (var(--fg), var(--primary) ...) or add a new token to "
            "both the light and the dark :root block. In SVG use "
            'fill="currentColor" or style="fill:var(--primary)".',
        )

    # -- contrast ----------------------------------------------------------
    pairs: Dict[Tuple[str, str], str] = {}
    for foreground, background in design_data._TEXT_PAIRS:
        if foreground in light and background in light:
            pairs[(f"var({foreground})", f"var({background})")] = ":root tokens"
    for rule in rules:
        declared = _declarations(rule.body)
        background = declared.get("background-color") or declared.get("background", "")
        if declared.get("color") and background:
            pairs.setdefault(
                (declared["color"], background.split()[0] if background else ""),
                f"line {rule.line} {rule.selector[:40]}",
            )
    low: List[str] = []
    for (foreground, background), where in pairs.items():
        for theme_name, theme in (("light", light), ("dark", dark)):
            if theme_name == "dark" and not has_dark:
                continue
            fg_hex, bg_hex = _colour_of(foreground, theme), _colour_of(
                background, theme
            )
            if fg_hex is None or bg_hex is None:
                continue
            ratio = design_data.contrast_ratio(fg_hex, bg_hex)
            if ratio < design_data.AA_NORMAL:
                low.append(
                    f"{where}: {foreground} on {background} is {ratio:.1f}:1 "
                    f"in the {theme_name} theme"
                )
    if low:
        add(
            "contrast",
            "; ".join(low[:MAX_EXAMPLES])
            + (
                f"; and {len(low) - MAX_EXAMPLES} more"
                if len(low) > MAX_EXAMPLES
                else ""
            ),
            "Text is below 4.5:1 against its background.",
            "Use the token made for that surface (--on-primary on --primary, "
            "--on-band on --band, --card-fg on --card) or change the token's "
            "value in the theme where it fails.",
        )

    # -- typefaces ---------------------------------------------------------
    families = set()
    for rule in rules:
        declared = _declarations(rule.body)
        value = declared.get("font-family", "")
        if not value and "font" in declared:
            # The shorthand ends with the family: "700 1rem/1.2 var(--font-heading)".
            value = _shorthand_family(declared["font"])
        if value:
            families.add(_first_family(value, light))
    named = {f for f in families if f and f not in _GENERIC_FAMILIES}
    if len(named) == 0:
        add(
            "typefaces",
            "font-family declarations",
            "Only default system fonts are used, so the page has no typographic character.",
            "Give headings a display face with fallbacks, e.g. font-family: "
            '"Iowan Old Style", Palatino, Georgia, serif, and keep body text in a '
            "second family.",
        )
    elif len(families - {""}) < 2:
        add(
            "typefaces",
            "font-family declarations",
            "One typeface does every job: headings and body are the same family.",
            "Use two families with roles: var(--font-heading) on h1-h3 and big "
            "numbers, var(--font-body) on everything else.",
        )

    # -- type scale --------------------------------------------------------
    sizes = set()
    largest = 0.0
    for rule in rules:
        declared = _declarations(rule.body)
        value = declared.get("font-size", "")
        if not value and "font" in declared and "/" in declared["font"]:
            value = declared["font"].split("/")[0]
        if value:
            sizes.add(re.sub(r"\s+", "", value))
            resolved = _VAR_CALL.sub(lambda m: light.get(m.group(1), ""), value)
            largest = max(largest, _rem(resolved) or 0.0)
    if sizes and len(sizes) < MIN_FONT_SIZES:
        add(
            "type-scale",
            "font-size declarations",
            f"Only {len(sizes)} font size(s): headings, body and labels look alike.",
            "Use a scale: about .8rem labels, 1.06rem body, 1.3rem h3, "
            "clamp(1.9rem, 4.5vw, 2.75rem) h2, clamp(2.6rem, 7.5vw, 4.75rem) h1.",
        )
    elif len(sizes) > MAX_FONT_SIZES:
        add(
            "type-scale",
            "font-size declarations",
            f"{len(sizes)} different font sizes: there is no scale.",
            "Reduce to six or seven sizes and reuse them.",
        )
    if sizes and largest < MIN_DISPLAY_REM:
        add(
            "type-scale",
            "h1 or the lead number",
            f"The largest text is {largest:g}rem, too small to lead the page.",
            "Make the main heading clamp(2.6rem, 7.5vw, 4.75rem) with line-height "
            "1.05; on a dashboard, make the one number the reader came for at "
            "least 2.5rem.",
        )

    # -- sideways scroll on a phone ----------------------------------------
    wide: List[str] = []
    class_overflow = set()
    # What a phone-width media query sets again no longer applies on a phone.
    reset_on_phone = {
        (rule.selector, name)
        for rule in rules
        if _in_narrow_media(rule)
        for name in _declarations(rule.body)
    }
    for rule in rules:
        declared = _declarations(rule.body)
        if re.search(
            r"auto|scroll", declared.get("overflow-x", declared.get("overflow", ""))
        ):
            class_overflow.update(re.findall(r"\.([\w-]+)", rule.selector))
            class_overflow.update(re.findall(r"^\s*([a-z]+)\s*$", rule.selector))
        if _in_wide_only_media(rule) or _in_narrow_media(rule):
            continue
        # A fixed stage scaled to the window by transform never overflows it.
        if "scale(" in declared.get("transform", ""):
            continue
        for name in ("width", "min-width"):
            if (rule.selector, name) in reset_on_phone:
                continue
            value = declared.get(name, "")
            match = re.fullmatch(r"(\d+)px", value)
            if match and int(match.group(1)) > PHONE_WIDTH:
                wide.append(
                    f"line {rule.line} {rule.selector[:40]} {{ {name}: {value} }}"
                )
        columns = declared.get("grid-template-columns", "")
        if columns and (rule.selector, "grid-template-columns") not in reset_on_phone:
            flat = re.sub(r"min\([^()]*\)", "", columns)
            fixed = [int(n) for n in re.findall(r"(?<![\w.])(\d+)px", flat)]
            repeats = "repeat(auto" in columns
            if (repeats and fixed and max(fixed) > PHONE_WIDTH - 60) or (
                not repeats and sum(fixed) > PHONE_WIDTH - 110
            ):
                wide.append(
                    f"line {rule.line} {rule.selector[:40]} "
                    f"{{ grid-template-columns: {columns[:50]} }}"
                )
    for position, element in enumerate(doc.elements):
        if element.tag not in ("table", "pre"):
            continue
        if element.tag == "table" and _widest_row(doc, position) < WIDE_TABLE_COLUMNS:
            continue
        contained = False
        for index in (*element.parents, position):
            ancestor = doc.elements[index]
            classes = set(ancestor.attrs.get("class", "").split()) | {ancestor.tag}
            if classes & class_overflow or re.search(
                r"overflow(-x)?\s*:\s*(auto|scroll)", ancestor.attrs.get("style", "")
            ):
                contained = True
        if not contained:
            wide.append(f"line {element.line} <{element.tag}> has no scrolling wrapper")
    if wide:
        add(
            "phone-width",
            "; ".join(wide[:MAX_EXAMPLES])
            + (
                f"; and {len(wide) - MAX_EXAMPLES} more"
                if len(wide) > MAX_EXAMPLES
                else ""
            ),
            f"These can be wider than a {PHONE_WIDTH}px phone and make the page "
            "scroll sideways.",
            "Use max-width instead of width; write grid tracks as "
            "minmax(min(100%, 240px), 1fr) or collapse them to 1fr under "
            "@media (max-width: 700px); wrap a <table> or <pre> in "
            '<div style="overflow-x:auto">.',
        )

    # -- pictures ----------------------------------------------------------
    unlabelled: List[str] = []
    for element in doc.elements:
        hidden = (
            element.attrs.get("aria-hidden") == "true"
            or element.attrs.get("role") == "presentation"
        )
        if (
            element.tag == "img"
            and not element.attrs.get("alt", "").strip()
            and not hidden
        ):
            unlabelled.append(f"line {element.line} <img>")
        if (
            element.tag == "svg"
            and not hidden
            and not element.attrs.get("aria-label")
            and not element.attrs.get("aria-labelledby")
            and not any(
                doc.elements[i].attrs.get("aria-hidden") == "true"
                for i in element.parents
            )
        ):
            unlabelled.append(f"line {element.line} <svg>")
    if unlabelled:
        add(
            "alt-text",
            "; ".join(unlabelled[:MAX_EXAMPLES])
            + (
                f"; and {len(unlabelled) - MAX_EXAMPLES} more"
                if len(unlabelled) > MAX_EXAMPLES
                else ""
            ),
            f"{len(unlabelled)} picture(s) have no text alternative.",
            'Describe it (alt="..." or role="img" aria-label="...") or, if it only '
            'decorates, add aria-hidden="true".',
        )

    # -- copy --------------------------------------------------------------
    filler = [
        f"line {line}: {match.group(0)!r}"
        for text, line in doc.text
        for match in [_PLACEHOLDER.search(text)]
        if match
    ]
    if filler:
        add(
            "placeholder-copy",
            "; ".join(filler[:MAX_EXAMPLES]),
            "Placeholder text is still on the page.",
            "Replace it with a specific line about this subject: a real price, "
            "time, place or number.",
        )
    emoji = [f"line {line}" for text, line in doc.text if _EMOJI.search(text)]
    if emoji:
        add(
            "emoji-icons",
            ", ".join(emoji[:MAX_EXAMPLES]),
            "Emoji are used as icons; they render differently on every system.",
            'Draw a small inline <svg> with stroke="currentColor" instead.',
        )

    # -- sameness ----------------------------------------------------------
    counts: Dict[str, int] = {}
    for element in doc.elements:
        for name in element.attrs.get("class", "").split():
            if _CARD_CLASS.search(name):
                counts[name] = counts.get(name, 0) + 1
    repeated = {name: n for name, n in counts.items() if n > MAX_SAME_CARDS}
    if repeated:
        name, number = max(repeated.items(), key=lambda item: item[1])
        add(
            "identical-cards",
            f".{name} ({number} times)",
            "Most of the page is the same box repeated, so no section stands out.",
            "Keep cards for one section. Turn the others into a different form: "
            "a table for hours or prices, ruled rows for a list of classes, "
            "numbered steps, or columns with a top rule and no box.",
        )

    # -- network -----------------------------------------------------------
    remote = [
        f"line {e.line} <{e.tag}>"
        for e in doc.elements
        if (
            e.tag in ("script", "img", "iframe")
            and e.attrs.get("src", "").startswith(("http", "//"))
        )
        or (
            e.tag == "link"
            and "stylesheet" in e.attrs.get("rel", "")
            and e.attrs.get("href", "").startswith(("http", "//"))
        )
    ]
    if remote:
        add(
            "network",
            "; ".join(remote[:MAX_EXAMPLES]),
            "The page loads files from the internet, so it breaks offline.",
            "Inline the CSS and scripts and draw pictures as inline SVG. Keep a "
            "web-font <link> only if the user asked for web fonts.",
        )
    return findings
