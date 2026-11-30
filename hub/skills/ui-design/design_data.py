# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Search and combine the design tables in ``data/`` for the ``ui-design`` skill.

The tables (styles, palettes, font pairings, UX guidelines, chart types, landing
patterns, product types) are vendored unmodified from the MIT-licensed
ui-ux-pro-max-skill project; ``data/README.md`` names the commit. Everything in
this module is GAIA's own: a small BM25 ranker, the join that turns a product
description into one brief, a dark palette derived from the light one, and WCAG
contrast maths. It imports nothing outside the standard library so it can be
tested without loading the skill.
"""

from __future__ import annotations

import colorsys
import csv
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

DATA_DIR = Path(__file__).resolve().parent / "data"

MAX_RESULTS = 5
#: Longest value returned per field; the style table has cells of 1,500+ characters.
MAX_FIELD_CHARS = 360

AA_NORMAL = 4.5
AA_LARGE = 3.0


class DesignDataError(Exception):
    """The request cannot be answered; the message says what to send instead."""


class NeedsChoice(DesignDataError):
    """No direction clearly fits; ``candidates`` are the ones worth choosing from."""

    def __init__(self, message: str, candidates: List[Dict[str, str]]):
        super().__init__(message)
        self.candidates = candidates


@dataclass(frozen=True)
class Domain:
    """One searchable table: its file, the columns ranked, the columns returned."""

    filename: str
    search: Tuple[str, ...]
    show: Tuple[str, ...]
    about: str


DOMAINS: Dict[str, Domain] = {
    "style": Domain(
        "styles.csv",
        ("Style Category", "Keywords", "Best For", "Type", "Aliases"),
        (
            "Style Category",
            "Keywords",
            "Primary Colors",
            "Effects & Animation",
            "Best For",
            "Do Not Use For",
            "CSS/Technical Keywords",
            "Implementation Checklist",
        ),
        "visual styles (minimalism, glassmorphism, brutalism, bento grid ...)",
    ),
    "palette": Domain(
        "colors.csv",
        ("Product Type", "Notes"),
        (
            "Product Type",
            "Primary",
            "On Primary",
            "Secondary",
            "Accent",
            "Background",
            "Foreground",
            "Card",
            "Muted",
            "Muted Foreground",
            "Border",
            "Destructive",
            "Notes",
        ),
        "colour palettes by product type",
    ),
    "typography": Domain(
        "typography.csv",
        ("Font Pairing Name", "Category", "Mood/Style Keywords", "Best For"),
        (
            "Font Pairing Name",
            "Category",
            "Heading Font",
            "Body Font",
            "Mood/Style Keywords",
            "Best For",
            "Notes",
        ),
        "heading and body font pairings",
    ),
    "ux": Domain(
        "ux-guidelines.csv",
        ("Category", "Issue", "Description", "Platform"),
        ("Category", "Issue", "Platform", "Description", "Do", "Don't", "Severity"),
        "UX and accessibility rules with a do and a don't",
    ),
    "chart": Domain(
        "charts.csv",
        ("Data Type", "Keywords", "Best Chart Type", "When to Use"),
        (
            "Data Type",
            "Best Chart Type",
            "Secondary Options",
            "When to Use",
            "When NOT to Use",
            "Color Guidance",
            "Accessibility Notes",
            "A11y Fallback",
        ),
        "which chart fits which data",
    ),
    "landing": Domain(
        "landing.csv",
        ("Pattern Name", "Keywords", "Aliases"),
        (
            "Pattern Name",
            "Section Order",
            "Primary CTA Placement",
            "Color Strategy",
            "Conversion Optimization",
        ),
        "landing-page section orders",
    ),
    "product": Domain(
        "products.csv",
        ("Product Type", "Keywords"),
        (
            "Product Type",
            "Primary Style Recommendation",
            "Secondary Styles",
            "Landing Page Pattern",
            "Dashboard Style (if applicable)",
            "Color Palette Focus",
            "Key Considerations",
        ),
        "product types with the style, pattern and palette that suit them",
    ),
}

_TOKEN = re.compile(r"[a-z0-9]+")
#: Words too common in a request to say anything about the design.
_STOPWORDS = frozenset(
    "a an and app application are as at be build by create design for from html in "
    "is it make of on one or page site that the this to ui web website with".split()
)


#: Spellings a request uses for a word the tables spell the other way.
_SPELLINGS = {
    "neighbourhood": "neighborhood",
    "colour": "color",
    "centre": "center",
    "theatre": "theater",
    "jewellery": "jewelry",
    "programme": "program",
}
_COOP = re.compile(r"\bco[- ]?ops?\b|\bcooperatives?\b")


def tokens(text: str) -> List[str]:
    """Word tokens of *text* for matching: lower case, one spelling, no plural ``s``.

    The words every request has ("page", "website") are dropped.
    """
    words = []
    for word in _TOKEN.findall(_COOP.sub("coop", text.lower())):
        word = _SPELLINGS.get(word, word)
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        if word not in _STOPWORDS:
            words.append(word)
    return words


@lru_cache(maxsize=None)
def load_rows(domain: str) -> Tuple[Dict[str, str], ...]:
    """Every row of *domain*'s table.

    Raises:
        DesignDataError: the domain is unknown, or the skill's data file is
            missing or lacks a column this module reads.
    """
    if domain not in DOMAINS:
        raise DesignDataError(
            f"Unknown domain {domain!r}. Use one of: {', '.join(sorted(DOMAINS))}."
        )
    spec = DOMAINS[domain]
    path = DATA_DIR / spec.filename
    try:
        with path.open(encoding="utf-8", newline="") as handle:
            rows = tuple(csv.DictReader(handle))
    except OSError as e:
        raise DesignDataError(
            f"The ui-design skill's data file {path} cannot be read ({e}). "
            "Reinstall the skill: gaia skill install ui-design."
        ) from e
    if not rows:
        raise DesignDataError(
            f"The ui-design skill's data file {path} is empty. "
            "Reinstall the skill: gaia skill install ui-design."
        )
    missing = [c for c in (*spec.search, *spec.show) if c not in rows[0]]
    if missing:
        raise DesignDataError(
            f"The ui-design skill's data file {path} has no column "
            f"{', '.join(missing)}; this copy does not match the skill's code. "
            "Reinstall the skill: gaia skill install ui-design."
        )
    if domain == "style":
        # Upstream keeps retired styles in the table, each naming its replacement.
        rows = tuple(r for r in rows if r.get("Status", "active") != "deprecated")
    return rows


def _bm25(
    documents: Sequence[List[str]], query: List[str], k1: float = 1.5, b: float = 0.75
) -> List[float]:
    """Okapi BM25 score of every document for *query*."""
    count = len(documents)
    average = sum(len(d) for d in documents) / count if count else 0.0
    containing: Dict[str, int] = {}
    for doc in documents:
        for term in set(doc):
            containing[term] = containing.get(term, 0) + 1
    scores = []
    for doc in documents:
        score = 0.0
        for term in query:
            frequency = doc.count(term)
            if not frequency:
                continue
            idf = math.log(
                1 + (count - containing[term] + 0.5) / (containing[term] + 0.5)
            )
            norm = frequency + k1 * (1 - b + b * len(doc) / average)
            score += idf * frequency * (k1 + 1) / norm
        scores.append(score)
    return scores


def rank(domain: str, query: str) -> List[Tuple[float, Dict[str, str]]]:
    """Rows of *domain* that share a word with *query*, best first."""
    rows = load_rows(domain)
    spec = DOMAINS[domain]
    # The first search column is the row's name, so it counts three times.
    documents = [
        tokens(" ".join([row[spec.search[0]]] * 3 + [row[c] for c in spec.search[1:]]))
        for row in rows
    ]
    scores = _bm25(documents, tokens(query))
    hits = [(s, r) for s, r in zip(scores, rows) if s > 0]
    hits.sort(key=lambda hit: -hit[0])
    return hits


def _clip(value: str) -> str:
    value = " ".join(value.split())
    if len(value) <= MAX_FIELD_CHARS:
        return value
    return value[: MAX_FIELD_CHARS - 3].rstrip() + "..."


def search(domain: str, query: str, max_results: int = 3) -> List[Dict[str, str]]:
    """The best *max_results* rows of *domain* for *query*, trimmed for a prompt.

    Raises:
        DesignDataError: an unknown domain, an empty query, or no row matches.
    """
    if not isinstance(query, str) or not tokens(query):
        raise DesignDataError(
            "query needs at least one descriptive word, e.g. 'calm wellness' or "
            "'form validation'."
        )
    if isinstance(max_results, bool) or not isinstance(max_results, int):
        raise DesignDataError(
            f"max_results must be a whole number from 1 to {MAX_RESULTS}; "
            f"got {max_results!r}."
        )
    hits = rank(domain, query)
    if not hits:
        raise DesignDataError(
            f"Nothing in the {domain} table matches {query!r}. It holds "
            f"{DOMAINS[domain].about}. Try two or three plainer words."
        )
    spec = DOMAINS[domain]
    limit = max(1, min(max_results, MAX_RESULTS))
    return [
        {column: _clip(row[column]) for column in spec.show if row[column].strip()}
        for _, row in hits[:limit]
    ]


# ---------------------------------------------------------------------------
# Colour
# ---------------------------------------------------------------------------

_HEX = re.compile(r"\A#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})\Z")


def parse_hex(value: Any) -> Tuple[float, float, float]:
    """``#RGB`` or ``#RRGGBB`` as red, green, blue in 0..1.

    Raises:
        DesignDataError: *value* is not a hex colour.
    """
    match = _HEX.match(value.strip()) if isinstance(value, str) else None
    if match is None:
        raise DesignDataError(
            f"{value!r} is not a hex colour. Send #RRGGBB or #RGB, e.g. #1F2937."
        )
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    red, green, blue = (int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return red, green, blue


def to_hex(rgb: Sequence[float]) -> str:
    return "#" + "".join(f"{round(max(0.0, min(1.0, c)) * 255):02X}" for c in rgb)


def _luminance(rgb: Sequence[float]) -> float:
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(foreground: str, background: str) -> float:
    """WCAG 2 contrast ratio of two hex colours, 1.0 to 21.0."""
    first = _luminance(parse_hex(foreground))
    second = _luminance(parse_hex(background))
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def contrast_report(foreground: str, background: str) -> Dict[str, Any]:
    """The ratio of a colour pair and which WCAG AA text sizes it passes."""
    ratio = contrast_ratio(foreground, background)
    return {
        "ratio": round(ratio, 2),
        "passes_body_text": ratio >= AA_NORMAL,
        "passes_large_text_and_icons": ratio >= AA_LARGE,
    }


def _shade(hue: float, lightness: float, saturation: float) -> str:
    return to_hex(colorsys.hls_to_rgb(hue, lightness, saturation))


def _readable_on(background: str) -> str:
    """Near-black or white, whichever reads better on *background*."""
    dark, light = "#0B0F14", "#FFFFFF"
    if contrast_ratio(dark, background) >= contrast_ratio(light, background):
        return dark
    return light


def _move(colour: str, background: str, lighten: bool) -> str:
    """*colour* lightened or darkened just enough to reach AA on *background*."""
    hue, lightness, saturation = colorsys.rgb_to_hls(*parse_hex(colour))
    candidate = to_hex(parse_hex(colour))
    step = 0.03 if lighten else -0.03
    while contrast_ratio(candidate, background) < AA_NORMAL and 0.03 < lightness < 0.97:
        lightness = max(0.03, min(0.97, lightness + step))
        candidate = _shade(hue, lightness, saturation)
    return candidate


#: CSS custom property for each palette column.
_TOKEN_COLUMNS = (
    ("--bg", "Background"),
    ("--fg", "Foreground"),
    ("--card", "Card"),
    ("--card-fg", "Card Foreground"),
    ("--muted", "Muted"),
    ("--muted-fg", "Muted Foreground"),
    ("--border", "Border"),
    ("--primary", "Primary"),
    ("--on-primary", "On Primary"),
    ("--accent", "Accent"),
    ("--on-accent", "On Accent"),
    ("--danger", "Destructive"),
    ("--on-danger", "On Destructive"),
)

#: Text-on-surface pairs every page uses; each must pass AA for body text.
_TEXT_PAIRS = (
    ("--fg", "--bg"),
    ("--card-fg", "--card"),
    ("--muted-fg", "--bg"),
    ("--on-primary", "--primary"),
    ("--on-accent", "--accent"),
    ("--on-band", "--band"),
    ("--band-accent", "--band"),
)


def table_tokens(palette_row: Dict[str, str]) -> Dict[str, str]:
    """The palette row under GAIA's token names, as the table gives it."""
    return {
        token: palette_row[column].strip().upper() for token, column in _TOKEN_COLUMNS
    }


def is_dark(theme: Dict[str, str]) -> bool:
    """*theme* has a dark page background."""
    return _luminance(parse_hex(theme["--bg"])) < 0.18


#: Lightness of each surface in a derived theme: (dark theme, light theme).
_SURFACES = {
    "--bg": (0.07, 0.97),
    "--card": (0.11, 1.0),
    "--muted": (0.16, 0.93),
    "--border": (0.24, 0.86),
    "--fg": (0.93, 0.12),
    "--muted-fg": (0.68, 0.36),
}


def derived_theme(source: Dict[str, str], dark: bool) -> Dict[str, str]:
    """The other theme for *source*, in the same hue family, text pairs at AA.

    The palette table has one theme per product. Surfaces take the primary's
    hue at low saturation so both themes look like one brand; brand colours
    are lightened (or darkened) until they read on the new surfaces.
    """
    hue, _, saturation = colorsys.rgb_to_hls(*parse_hex(source["--primary"]))
    tint = min(saturation, 0.22)

    def surface(token: str, cap: float = tint) -> str:
        return _shade(hue, _SURFACES[token][0 if dark else 1], min(saturation, cap))

    background, card = surface("--bg"), surface("--card")
    # Text must read on both surfaces; the harder one is the card when dark
    # (it is lighter than the page) and the page when light.
    hardest = card if dark else background
    primary = _move(source["--primary"], hardest, lighten=dark)
    accent = _move(source["--accent"], hardest, lighten=dark)
    danger = _move(source["--danger"], hardest, lighten=dark)
    text = surface("--fg", 0.10)
    return {
        "--bg": background,
        "--fg": text,
        "--card": card,
        "--card-fg": text,
        "--muted": surface("--muted"),
        "--muted-fg": _move(surface("--muted-fg", 0.12), hardest, lighten=dark),
        "--border": surface("--border"),
        "--primary": primary,
        "--on-primary": _readable_on(primary),
        "--accent": accent,
        "--on-accent": _readable_on(accent),
        "--danger": danger,
        "--on-danger": _readable_on(danger),
    }


def themes(palette_row: Dict[str, str]) -> Tuple[Dict[str, str], Dict[str, str]]:
    """``(light, dark)`` for a palette row: the table's theme and its derived twin.

    Most rows are light. A few (dashboards, gaming) are dark in the table, so
    the light theme is the derived one.
    """
    table = table_tokens(palette_row)
    if is_dark(table):
        light, dark = derived_theme(table, dark=False), table
    else:
        light, dark = table, derived_theme(table, dark=True)
    return _with_band(light, dark=False), _with_band(dark, dark=True)


def _with_band(theme: Dict[str, str], dark: bool) -> Dict[str, str]:
    """*theme* plus a deep brand surface for full-width sections.

    A page built only from page, card and muted surfaces has no section that
    carries the brand colour. ``--band`` is the primary's hue taken deep
    enough for light text, ``--on-band`` the text on it, and ``--band-accent``
    the accent lightened until it reads there.
    """
    hue, _, saturation = colorsys.rgb_to_hls(*parse_hex(theme["--primary"]))
    band = _shade(hue, 0.15 if dark else 0.20, min(saturation, 0.45 if dark else 0.55))
    return {
        **theme,
        "--band": band,
        "--on-band": _shade(hue, 0.95, min(saturation, 0.25)),
        "--band-accent": _move(theme["--accent"], band, lighten=True),
    }


def low_contrast_pairs(theme: Dict[str, str]) -> List[str]:
    """Text pairs of *theme* below AA for body text, as ``"--fg on --bg (3.9:1)"``."""
    failing = []
    for foreground, background in _TEXT_PAIRS:
        if foreground not in theme or background not in theme:
            continue
        ratio = contrast_ratio(theme[foreground], theme[background])
        if ratio < AA_NORMAL:
            failing.append(f"{foreground} on {background} ({ratio:.1f}:1)")
    return failing


# ---------------------------------------------------------------------------
# Fonts
# ---------------------------------------------------------------------------

#: Fonts already on the user's PC, per kind, so a page reads the same offline.
SYSTEM_STACKS = {
    "serif": '"Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif',
    "sans": 'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif',
    "mono": 'ui-monospace, "SF Mono", "Cascadia Code", Menlo, Consolas, monospace',
    "display": '"Avenir Next", "Segoe UI Variable Display", "Gill Sans", "Trebuchet MS", system-ui, sans-serif',
    "script": '"Snell Roundhand", "Segoe Script", "Brush Script MT", cursive',
}


def _font_kind(category_part: str) -> str:
    words = category_part.lower()
    for kind in ("mono", "script", "serif", "display"):
        # "sans" contains no other kind's name, so order only matters for "serif".
        if kind in words and not (kind == "serif" and "sans" in words):
            return kind
    return "sans"


def font_stacks(pairing: Dict[str, str]) -> Dict[str, str]:
    """CSS ``font-family`` values for a pairing: its font, then installed ones."""
    parts = [p for p in pairing["Category"].split("+") if p.strip()]
    heading_kind = _font_kind(parts[0]) if parts else "sans"
    body_kind = _font_kind(parts[1]) if len(parts) > 1 else heading_kind
    return {
        "heading": f'"{pairing["Heading Font"]}", {SYSTEM_STACKS[heading_kind]}',
        "body": f'"{pairing["Body Font"]}", {SYSTEM_STACKS[body_kind]}',
    }


# ---------------------------------------------------------------------------
# What the page is about
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Subject:
    """A kind of page, the words people use for it, and the table row that suits it.

    The product table names software categories ("Hyperlocal Services") and
    lists a dozen keywords each, so a plain description ("neighbourhood bike
    co-op") shares at most one incidental word with it. These map everyday
    subjects onto the row whose palette and style fit, and name the font
    pairing (a ``typography.csv`` row) that suits the subject.
    """

    name: str
    product_type: str
    why: str
    pairing: str
    words: FrozenSet[str]


def _subject(
    name: str, product_type: str, why: str, pairing: str, words: str
) -> Subject:
    return Subject(name, product_type, why, pairing, frozenset(tokens(words)))


SUBJECTS: Tuple[Subject, ...] = (
    _subject(
        "community",
        "Hyperlocal Services",
        "a neighbourhood or member-run group: approachable green, one warm orange action",
        "News Editorial",
        "neighborhood community coop collective volunteer member membership club "
        "mutual nonprofit charity grassroots share shared lending donate donation "
        "resident association society",
    ),
    _subject(
        "growing and low-carbon living",
        "Agriculture/Farm Tech",
        "growing, composting, cycling and reuse: earth green with harvest gold",
        "Wellness Calm",
        "compost composting garden gardening plant farm farming soil recycle "
        "recycling reuse waste sustainable sustainability organic bike bicycle "
        "cycling cargo allotment harvest orchard beekeeping scrap",
    ),
    _subject(
        "energy",
        "Sustainable Energy / Climate Tech",
        "solar, batteries and power use: clean green on a light, data-first page",
        "Tech Startup",
        "solar battery energy power grid kwh panel photovoltaic inverter "
        "electricity renewable wind turbine heat pump meter charging charger",
    ),
    _subject(
        "outdoors",
        "Road Trip Planner",
        "trails, trips and time outside: adventure orange on warm paper",
        "Bold Statement",
        "hiking hike trail camping camp outdoor mountain climbing kayak canoe "
        "adventure walk walking route surf ski",
    ),
    _subject(
        "food and drink",
        "Bakery/Cafe",
        "somewhere people eat or bake: warm brown on cream",
        "Restaurant Menu",
        "bakery cafe coffee restaurant bistro menu recipe cooking baking kitchen "
        "food meal pizza bread pastry brunch tea diner",
    ),
    _subject(
        "money",
        "Banking/Traditional Finance",
        "money people must trust you with: navy with a restrained gold",
        "Financial Trust",
        "bank banking budget budgeting finance financial money saving invest "
        "investment accounting tax loan mortgage pension payroll",
    ),
    _subject(
        "health care",
        "Medical Clinic",
        "clinical care: calm teal with a health green",
        "Medical Clean",
        "health clinic doctor medical patient hospital nurse dentist pharmacy "
        "physiotherapy therapy surgery",
    ),
    _subject(
        "wellness",
        "Yoga & Stretching Guide",
        "slow, calm practice: sage neutrals with a quiet teal",
        "Wellness Calm",
        "yoga meditation mindfulness spa massage wellness retreat pilates "
        "breathing stretching",
    ),
    _subject(
        "developer tools",
        "Developer Tool / IDE",
        "something developers read and run: code-dark surfaces, run-green accent",
        "Developer Mono",
        "developer cli api sdk code coding programming terminal command library "
        "framework compiler devops git documentation repository database "
        "migration backend deploy deployment debugger linter",
    ),
    _subject(
        "teaching",
        "Online Course/E-learning",
        "courses and classes: progress teal with an achievement orange",
        "Academic/Research",
        "school course student lesson teacher tutor tutoring university college "
        "training learn learning curriculum academy",
    ),
    _subject(
        "children",
        "Kids Learning (ABC & Math)",
        "made for children: bright primary blue with playful pink",
        "Kids/Education",
        "kid child children toy toddler baby nursery playground preschool",
    ),
    _subject(
        "creative work",
        "Portfolio/Personal",
        "work that should speak for itself: monochrome with one blue accent",
        "Magazine Style",
        "portfolio photographer photography artist illustrator designer gallery "
        "exhibition filmmaker",
    ),
    _subject(
        "professional services",
        "Legal Services",
        "advice people pay for: authority navy with a trust gold",
        "Legal Professional",
        "law legal lawyer attorney solicitor consulting consultancy accountant "
        "firm notary advisor",
    ),
    _subject(
        "software business",
        "SaaS (General)",
        "a software product or startup: trust blue with an orange call to action",
        "Tech Startup",
        "saas b2b software enterprise startup",
    ),
    _subject(
        "travel",
        "Travel/Tourism Agency",
        "trips and places to stay: sky blue with an adventure orange",
        "Bold Statement",
        "travel trip holiday tour tourism flight vacation destination",
    ),
)

#: Words that fit so many rows that one of them alone says nothing about the subject.
_WEAK_WORDS = frozenset(
    tokens(
        "home tool guide studio shop personal service platform management "
        "tracker online digital local dashboard status monitor system manager "
        "general center portal builder landing deck pitch slides mockup screen "
        "installation company business new small free"
    )
)

#: Offered when nothing in a description matches, so the choice is still explicit.
_GENERAL_DIRECTIONS = (
    (
        "B2B Service",
        "a safe default for a business or product page: navy with a blue action",
    ),
    (
        "Hyperlocal Services",
        "friendly and local: approachable green with a warm orange action",
    ),
    ("Portfolio/Personal", "quiet and editorial: monochrome with a single blue accent"),
)


@dataclass(frozen=True)
class Direction:
    """A product row that could suit a description, and the evidence for it."""

    row_name: str
    matched: Tuple[str, ...]
    names_it: bool
    why: str
    pairing: str = ""

    @property
    def strength(self) -> Tuple[int, bool]:
        # A curated subject is as strong as a word in the row's own name: the
        # tables' keyword lists are long enough to share a word by accident.
        return (len(self.matched), self.names_it or bool(self.pairing))


def directions_for(product: str) -> List[Direction]:
    """Every row with a meaningful word in common with *product*, strongest first.

    Evidence is the number of distinct, non-generic words shared; a word that
    is in the row's own name breaks a tie. A row reached both ways keeps the
    stronger evidence and the subject's rationale and font pairing.
    """
    named = _find_named("product", "Product Type", product)
    if named is not None:
        subject = next(
            (s for s in SUBJECTS if s.product_type == named["Product Type"]), None
        )
        return [
            Direction(
                named["Product Type"],
                (),
                True,
                subject.why if subject else "the product type named exactly",
                subject.pairing if subject else "",
            )
        ]
    asked = set(tokens(product)) - _WEAK_WORDS
    found: Dict[str, Direction] = {}

    for subject in SUBJECTS:
        matched = tuple(sorted(asked & subject.words))
        if matched:
            found[subject.product_type] = Direction(
                subject.product_type, matched, False, subject.why, subject.pairing
            )
    for _, row in rank("product", product)[:6]:
        name = row["Product Type"]
        name_words = set(tokens(name))
        matched = tuple(sorted(asked & (name_words | set(tokens(row["Keywords"])))))
        if not matched:
            continue
        names_it = bool(set(matched) & name_words)
        known = found.get(name)
        if known is not None:
            if (len(matched), names_it) > known.strength:
                found[name] = Direction(
                    name, matched, names_it, known.why, known.pairing
                )
            continue
        palette = _find_named("palette", "Product Type", name)
        note = palette["Notes"].split("[")[0].strip().lower() if palette else ""
        found[name] = Direction(
            name, matched, names_it, f"the design tables' own '{name}' entry: {note}"
        )
    return sorted(found.values(), key=lambda d: d.strength, reverse=True)


def _candidate(direction: Direction) -> Dict[str, str]:
    matched = ", ".join(direction.matched)
    return {
        "direction": direction.row_name,
        "why": direction.why + (f" (matched: {matched})" if matched else ""),
    }


def choose_direction(product: str) -> Direction:
    """The one direction *product* clearly points at.

    Raises:
        NeedsChoice: nothing matches, or the best matches tie; its
            ``candidates`` are two or three directions with a reason each.
    """
    found = directions_for(product)
    if found and (len(found) == 1 or found[0].strength > found[1].strength):
        return found[0]
    candidates = [_candidate(d) for d in found[:3]]
    for row_name, why in _GENERAL_DIRECTIONS:
        if len(candidates) >= (3 if not found else 2):
            break
        if row_name not in {c["direction"] for c in candidates}:
            candidates.append({"direction": row_name, "why": why})
    reason = (
        f"{product!r} fits more than one direction equally well"
        if found
        else f"Nothing in the design tables matches {product!r}"
    )
    raise NeedsChoice(
        f"{reason}. Pick the candidate that suits the page and call "
        "ui-design/design_brief again with the same product and "
        "direction=<its direction>.",
        candidates,
    )


# ---------------------------------------------------------------------------
# The brief
# ---------------------------------------------------------------------------

PAGE_TYPES = ("landing", "dashboard", "slides", "app")


def _find_named(domain: str, column: str, name: str) -> Optional[Dict[str, str]]:
    wanted = name.strip().lower()
    for row in load_rows(domain):
        names = [row[column]] + row.get("Aliases", "").split(",")
        if wanted in {n.strip().lower() for n in names if n.strip()}:
            return row
    return None


def _first_named(domain: str, column: str, combined: str) -> Optional[Dict[str, str]]:
    """The first ``A + B`` part of *combined* that names a row of *domain*."""
    for part in combined.split("+"):
        row = _find_named(domain, column, part)
        if row is not None:
            return row
    return None


#: Words added to the font query so a dashboard or deck gets a pairing made for one.
_PAGE_TYPE_FONT_WORDS = {
    "landing": "",
    "app": "mobile app",
    "dashboard": "dashboard data analytics",
    "slides": "presentation pitch",
}


def _pick_pairing(
    product_row: Dict[str, str], page_type: str, named: str = ""
) -> Optional[Dict[str, str]]:
    """The font pairing for a page: *named* when given, else the best match.

    Matching is on each pairing's stated uses. A landing page or deck takes a
    pairing whose heading face is not a plain sans when one matches, since two
    system sans faces read as no choice at all; script headings are never
    picked, because their installed fallbacks are hard to read.

    Raises:
        DesignDataError: *named* is not a row of the typography table.
    """
    if named:
        pairing = _find_named("typography", "Font Pairing Name", named)
        if pairing is None:
            raise DesignDataError(
                f"The typography table has no pairing {named!r}; the skill's data "
                "files do not match its code. Reinstall: gaia skill install ui-design."
            )
        return pairing
    rows = [
        r
        for r in load_rows("typography")
        # The "... Mobile" pairings are tuned for native app text scaling.
        if (page_type == "app" or "mobile" not in r["Font Pairing Name"].lower())
        and _font_kind(r["Category"].split("+")[0]) != "script"
    ]
    documents = [
        tokens(" ".join([r["Best For"]] * 2 + [r["Mood/Style Keywords"]])) for r in rows
    ]
    query = tokens(
        f"{product_row['Product Type']} {product_row['Key Considerations']} "
        f"{_PAGE_TYPE_FONT_WORDS[page_type]}"
    )
    scores = _bm25(documents, query)
    order = sorted(range(len(rows)), key=scores.__getitem__, reverse=True)
    if scores[order[0]] <= 0:
        return None
    if page_type in ("landing", "slides"):
        for index in order:
            if scores[index] <= 0:
                break
            if _font_kind(rows[index]["Category"].split("+")[0]) != "sans":
                return rows[index]
    return rows[order[0]]


def _tokens_css(
    light: Dict[str, str], dark: Dict[str, str], fonts: Optional[Dict[str, str]]
) -> str:
    """A ``:root`` block for both themes, ready to paste into ``<style>``."""

    def block(theme: Dict[str, str], indent: str) -> str:
        return "\n".join(f"{indent}{name}: {value};" for name, value in theme.items())

    font_lines = ""
    if fonts:
        font_lines = (
            f"\n  --font-heading: {fonts['heading']};\n  --font-body: {fonts['body']};"
        )
    return (
        ":root {\n  color-scheme: light dark;\n"
        f"{block(light, '  ')}{font_lines}\n}}\n"
        "@media (prefers-color-scheme: dark) {\n  :root {\n"
        f"{block(dark, '    ')}\n  }}\n}}"
    )


def design_brief(
    product: str, page_type: str = "landing", direction: str = ""
) -> Dict[str, Any]:
    """One design direction for *product*: style, layout, palette and fonts.

    Args:
        product: What the page is for, in plain words.
        page_type: One of :data:`PAGE_TYPES`.
        direction: A product type to use as is, from a ``NeedsChoice``
            candidate or the product table; empty to match *product*.

    Raises:
        NeedsChoice: *product* does not point at one direction.
        DesignDataError: *page_type* or *direction* is unknown, or *product*
            is empty.
    """
    if page_type not in PAGE_TYPES:
        raise DesignDataError(
            f"page_type {page_type!r} is not one of {', '.join(PAGE_TYPES)}."
        )
    if not isinstance(product, str) or not tokens(product):
        raise DesignDataError(
            "product needs a few plain words saying what the page is for, e.g. "
            "'neighbourhood bike repair shop' or 'home solar energy monitor'."
        )
    if isinstance(direction, str) and direction.strip():
        row = _find_named("product", "Product Type", direction)
        if row is None:
            raise DesignDataError(
                f"direction {direction!r} is not a product type. Use a 'direction' "
                "from the candidates exactly as written, or leave it out."
            )
        subject = next(
            (s for s in SUBJECTS if s.product_type == row["Product Type"]), None
        )
        chosen = Direction(
            row["Product Type"],
            (),
            False,
            subject.why if subject else "chosen by name",
            subject.pairing if subject else "",
        )
    else:
        chosen = choose_direction(product)
        row = _find_named("product", "Product Type", chosen.row_name)
        if row is None:
            raise DesignDataError(
                f"The product table has no row {chosen.row_name!r}; the skill's data "
                "files do not match its code. Reinstall: gaia skill install ui-design."
            )
    product_type = row["Product Type"]

    brief: Dict[str, Any] = {
        "product_type": product_type,
        "why": chosen.why,
        "matched_on": list(chosen.matched),
        "considerations": _clip(row["Key Considerations"]),
    }

    style = _first_named("style", "Style Category", row["Primary Style Recommendation"])
    if style is not None:
        brief["style"] = {
            "name": style["Style Category"],
            "keywords": _clip(style["Keywords"]),
            "effects": _clip(style["Effects & Animation"]),
            "css": _clip(style["CSS/Technical Keywords"]),
            "avoid_for": _clip(style["Do Not Use For"]),
        }

    if page_type == "dashboard" and not row[
        "Dashboard Style (if applicable)"
    ].startswith("N/A"):
        brief["layout"] = {"dashboard_style": row["Dashboard Style (if applicable)"]}
    elif page_type in ("landing", "app"):
        wanted = row["Landing Page Pattern"]
        pattern = _first_named("landing", "Pattern Name", wanted)
        if pattern is None:
            # About a third of the product rows describe a pattern in words
            # ("Trust & Authority + Social Proof") instead of naming one.
            described = rank("landing", wanted)
            pattern = described[0][1] if described else None
        if pattern is None:
            # A few products are not landing pages at all ("Feed + Thread View").
            brief["layout"] = {"pattern": wanted}
        else:
            brief["layout"] = {
                "pattern": pattern["Pattern Name"],
                "section_order": _clip(pattern["Section Order"]),
                "call_to_action": _clip(pattern["Primary CTA Placement"]),
            }

    palette_row = _find_named("palette", "Product Type", product_type)
    if palette_row is None:
        raise DesignDataError(
            f"The palette table has no row for {product_type!r}; the skill's data "
            "files do not match each other. Reinstall: gaia skill install ui-design."
        )
    light, dark = themes(palette_row)
    brief["palette"] = {
        "light": light,
        "dark": dark,
        "note": _clip(palette_row["Notes"]),
    }
    failing = low_contrast_pairs(light) + low_contrast_pairs(dark)
    if failing:
        brief["palette"]["low_contrast"] = failing

    fonts = None
    pairing = _pick_pairing(row, page_type, chosen.pairing)
    if pairing is not None:
        fonts = font_stacks(pairing)
        brief["fonts"] = {
            "pairing": pairing["Font Pairing Name"],
            "mood": _clip(pairing["Mood/Style Keywords"]),
            "heading_stack": fonts["heading"],
            "body_stack": fonts["body"],
            "online_font_url": pairing["Google Fonts URL"],
        }

    brief["tokens_css"] = _tokens_css(light, dark, fonts)
    return brief
