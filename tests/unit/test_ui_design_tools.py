# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The ``ui-design`` starter skill: its lookup tools and its vendored data.

The tables in ``hub/skills/ui-design/data`` are third-party and replaced
wholesale on an update, so the tests here pin what the code needs from them
(columns, joins between tables, contrast of the palettes it hands out) rather
than any row's wording.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from gaia.skills import parse_skill_file, validate_skill
from gaia.skills.audit import audit_skill
from gaia.skills.loader import register_skill_tools, unregister_skill_tools

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "hub" / "skills" / "ui-design"
TOOL_NAMES = {"design_brief", "search_design_data", "check_contrast", "check_page"}

sys.path.insert(0, str(SKILL_DIR))
import design_data  # noqa: E402  (path set above)
import page_check  # noqa: E402  (path set above)

sys.path.remove(str(SKILL_DIR))


@pytest.fixture
def tools():
    from gaia.agents.base.tools import _TOOL_REGISTRY

    skill = parse_skill_file(SKILL_DIR)
    before = dict(_TOOL_REGISTRY)
    registered = register_skill_tools(skill)
    try:
        yield skill, {k.split("/", 1)[1]: v["function"] for k, v in registered.items()}
    finally:
        unregister_skill_tools(skill.name)
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(before)


# ----------------------------------------------------------------------
# The package
# ----------------------------------------------------------------------


def test_manifest_validates_and_registers_every_declared_tool(tools):
    skill, fns = tools
    validate_skill(skill, source=str(SKILL_DIR))

    assert set(fns) == TOOL_NAMES
    assert {t.name for t in skill.gaia.tools} == TOOL_NAMES
    assert not skill.parsed_permissions(), "the tools read only the skill's own data"


def test_the_skill_passes_the_bundled_audit_with_no_findings():
    report = audit_skill(SKILL_DIR)

    assert report.verdict == "ALLOW"
    assert not report.findings, [(f.severity, f.location) for f in report.findings]


def test_every_reference_the_body_names_ships_with_the_skill():
    body = parse_skill_file(SKILL_DIR).body
    named = set(re.findall(r"`(references/[a-z-]+\.md)`", body))

    assert named == {
        f"references/{p.name}" for p in (SKILL_DIR / "references").glob("*.md")
    }


def test_the_always_loaded_body_stays_small_enough_for_a_local_model():
    """Depth belongs in references/ and data/, which load only when read."""
    assert len(parse_skill_file(SKILL_DIR).body) < 6000
    for reference in (SKILL_DIR / "references").glob("*.md"):
        # The no-tools file carries eight ready palettes, so it gets more room.
        cap = 10000 if reference.name == "without-tools.md" else 6000
        assert len(reference.read_text(encoding="utf-8")) < cap, reference.name


# ----------------------------------------------------------------------
# Without the tools (the native gaiacpp agent cannot run tools.py)
# ----------------------------------------------------------------------

_DIRECTION = re.compile(
    r"^## (?P<label>.+?)\n\n(?P<note>.+?)\n\n```css\n(?P<css>.+?)\n```", re.M
)
_CSS_TOKEN = re.compile(r"(--[a-z-]+):(#[0-9A-F]{6});")


def _directions() -> list:
    text = (SKILL_DIR / "references" / "without-tools.md").read_text(encoding="utf-8")
    return list(_DIRECTION.finditer(text))


def _squash(css: str) -> str:
    return re.sub(r"\s+", "", css)


def test_the_body_says_what_to_do_when_its_tools_are_not_offered():
    body = parse_skill_file(SKILL_DIR).body

    assert "If that tool is not among your tools" in body
    assert "`references/without-tools.md`" in body
    for native_name in ("file_read", "file_write", "file_edit"):
        assert f"`{native_name}`" in body


def test_the_no_tools_reference_offers_several_unlike_directions():
    directions = _directions()

    assert len(directions) >= 6
    primaries = {
        dict(_CSS_TOKEN.findall(m["css"].split("@media")[0]))["--primary"]
        for m in directions
    }
    assert len(primaries) >= 5, "the directions should not all be one colour"


def test_every_no_tools_direction_is_what_design_brief_returns():
    """The file is generated from the data; a data update must regenerate it."""
    briefs = {
        _squash(design_data.design_brief(p["Product Type"])["tokens_css"])
        for p in design_data.load_rows("product")
    }

    for match in _directions():
        assert _squash(match["css"]) in briefs, (
            f"'{match['label']}' in references/without-tools.md no longer matches "
            "any design_brief output; regenerate the file from the current data."
        )


def test_every_no_tools_direction_passes_aa_in_both_themes():
    for match in _directions():
        light_css, dark_css = match["css"].split("@media")
        for theme in (
            dict(_CSS_TOKEN.findall(light_css)),
            dict(_CSS_TOKEN.findall(dark_css)),
        ):
            assert not design_data.low_contrast_pairs(theme), match["label"]


def test_vendored_data_carries_its_licence_and_source():
    licence = (SKILL_DIR / "data" / "LICENSE").read_text(encoding="utf-8")
    readme = (SKILL_DIR / "data" / "README.md").read_text(encoding="utf-8")
    notices = (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    assert licence.startswith("MIT License")
    assert "Copyright (c) 2024 Next Level Builder" in licence
    commit = re.search(r"`([0-9a-f]{40})`", readme)
    assert commit, "data/README.md must name the upstream commit the files came from"
    assert "nextlevelbuilder/ui-ux-pro-max-skill" in readme
    assert commit.group(1) in notices
    for spec in design_data.DOMAINS.values():
        assert f"`{spec.filename}`" in readme, f"{spec.filename} is not attributed"


# ----------------------------------------------------------------------
# The data the code depends on
# ----------------------------------------------------------------------


@pytest.mark.parametrize("domain", sorted(design_data.DOMAINS))
def test_every_table_loads_with_the_columns_the_code_reads(domain):
    rows = design_data.load_rows(domain)

    assert len(rows) >= 20
    spec = design_data.DOMAINS[domain]
    assert all(row[spec.search[0]].strip() for row in rows), "a row has no name"


def test_deprecated_styles_are_never_returned():
    assert all(r["Status"] != "deprecated" for r in design_data.load_rows("style"))


def test_every_product_type_joins_to_a_palette_and_a_style():
    for product in design_data.load_rows("product"):
        name = product["Product Type"]
        assert design_data._find_named("palette", "Product Type", name), name
        assert design_data._first_named(
            "style", "Style Category", product["Primary Style Recommendation"]
        ), name


def test_every_product_type_gets_a_layout():
    """Many product rows describe their pattern instead of naming a row."""
    layouts = {
        p["Product Type"]: design_data.design_brief(p["Product Type"]).get("layout", {})
        for p in design_data.load_rows("product")
    }

    assert all(layout.get("pattern") for layout in layouts.values())
    with_sections = [n for n, layout in layouts.items() if "section_order" in layout]
    # Feeds, timelines and viewers are not landing pages and get the name only.
    assert len(with_sections) >= len(layouts) - 10


def test_light_is_light_and_dark_is_dark_for_every_palette():
    """About a fifth of the table's palettes are dark; they must not be handed
    out as the light theme."""
    table_is_dark = 0
    for row in design_data.load_rows("palette"):
        light, dark = design_data.themes(row)
        assert not design_data.is_dark(light), row["Product Type"]
        assert design_data.is_dark(dark), row["Product Type"]
        table_is_dark += design_data.is_dark(design_data.table_tokens(row))

    assert table_is_dark >= 10, "the dark-table branch is no longer exercised"


def test_every_derived_theme_passes_aa_for_text():
    for row in design_data.load_rows("palette"):
        table = design_data.table_tokens(row)
        derived = design_data.derived_theme(table, dark=not design_data.is_dark(table))
        assert not design_data.low_contrast_pairs(derived), row["Product Type"]


def test_a_table_palette_below_aa_is_reported_in_the_brief():
    """Upstream values are not rewritten; the brief names the failing pair."""
    failing = [
        row["Product Type"]
        for row in design_data.load_rows("palette")
        if design_data.low_contrast_pairs(design_data.table_tokens(row))
    ]
    assert len(failing) <= 3, failing
    for product_type in failing:
        brief = design_data.design_brief(product_type)
        assert brief["product_type"] == product_type
        assert brief["palette"]["low_contrast"]


# ----------------------------------------------------------------------
# design_brief
# ----------------------------------------------------------------------


def test_brief_gives_one_direction_with_both_themes_ready_to_paste(tools):
    _skill, fns = tools

    brief = fns["design_brief"]("neighbourhood bike repair co-op")

    assert brief["status"] == "success"
    assert brief["product_type"]
    assert brief["style"]["name"] and brief["style"]["css"]
    assert brief["layout"]["section_order"]
    light, dark = brief["palette"]["light"], brief["palette"]["dark"]
    assert set(light) == set(dark)
    assert light["--bg"] != dark["--bg"]
    css = brief["tokens_css"]
    assert css.startswith(":root {") and "prefers-color-scheme: dark" in css
    for token, value in light.items():
        assert f"{token}: {value};" in css
    assert f"--font-heading: {brief['fonts']['heading_stack']};" in css
    # A page built from the stack still renders with no network.
    assert brief["fonts"]["heading_stack"].rstrip().endswith(("serif", "monospace"))


def test_brief_for_a_dashboard_names_a_dashboard_style_not_a_landing_pattern(tools):
    _skill, fns = tools

    brief = fns["design_brief"]("home solar energy monitor", page_type="dashboard")

    assert brief["status"] == "success"
    assert "dashboard_style" in brief["layout"]
    assert "section_order" not in brief["layout"]


def test_brief_differs_between_unlike_products(tools):
    """The point of the skill: not the same blue page for everything."""
    _skill, fns = tools

    law = fns["design_brief"]("law firm")
    toys = fns["design_brief"]("children's toy shop")

    assert law["palette"]["light"]["--primary"] != toys["palette"]["light"]["--primary"]
    assert law["fonts"]["pairing"] != toys["fonts"]["pairing"]


def test_brief_stays_small_enough_to_sit_in_a_local_models_context(tools):
    _skill, fns = tools

    assert len(str(fns["design_brief"]("online bookshop"))) < 4500


@pytest.mark.parametrize(
    "kwargs,needle",
    [
        ({"product": ""}, "product needs a few plain words"),
        ({"product": "the page"}, "product needs a few plain words"),
        ({"product": "bike shop", "page_type": "poster"}, "is not one of"),
        ({"product": "bike shop", "direction": "Space Opera"}, "is not a product type"),
    ],
)
def test_brief_refuses_with_what_to_send_instead(tools, kwargs, needle):
    _skill, fns = tools

    result = fns["design_brief"](**kwargs)

    assert result["status"] == "error"
    assert needle in result["error"]
    assert "palette" not in result


@pytest.mark.parametrize(
    "product,page_type,expected",
    [
        (
            "Spoke & Chain, a neighbourhood bike-repair co-op in Portland where "
            "members share tools and volunteers teach repair classes",
            "landing",
            "Hyperlocal Services",
        ),
        (
            "status dashboard for a home solar installation with a 13.5 kWh battery",
            "dashboard",
            "Sustainable Energy / Climate Tech",
        ),
        (
            "Loop, a startup that collects kitchen compost from city apartments "
            "by cargo bike",
            "slides",
            "Agriculture/Farm Tech",
        ),
        ("vegan bakery and coffee bar in Lisbon", "landing", "Bakery/Cafe"),
        ("personal budgeting and savings app", "app", "Banking/Traditional Finance"),
        (
            "command line tool for database migrations",
            "landing",
            "Developer Tool / IDE",
        ),
        ("guided hiking trails in the Lake District", "landing", "Road Trip Planner"),
        ("yoga and meditation studio", "landing", "Yoga & Stretching Guide"),
        ("family law solicitors in Bristol", "landing", "Legal Services"),
        (
            "pitch deck for a seed-stage B2B software startup",
            "slides",
            "SaaS (General)",
        ),
        ("SaaS (General)", "landing", "SaaS (General)"),
    ],
)
def test_brief_follows_the_subject(product, page_type, expected):
    brief = design_data.design_brief(product, page_type)

    assert brief["product_type"] == expected
    assert brief["why"]


def test_a_community_page_is_not_the_corporate_blue():
    """The v1 failure: a bike co-op got the same blue as a software company."""
    coop = design_data.design_brief("neighbourhood bike repair co-op")
    saas = design_data.design_brief("B2B software startup")

    assert (
        coop["palette"]["light"]["--primary"] != saas["palette"]["light"]["--primary"]
    )
    assert coop["fonts"]["heading_stack"].rstrip().endswith("serif")
    assert not coop["fonts"]["heading_stack"].rstrip().endswith("sans-serif")


def test_a_dashboard_heading_is_not_monospace():
    brief = design_data.design_brief("home solar energy monitor", "dashboard")

    assert not brief["fonts"]["heading_stack"].rstrip().endswith("monospace")


def test_an_unknown_subject_offers_directions_instead_of_guessing(tools):
    _skill, fns = tools

    result = fns["design_brief"]("zzqx vrrt")

    assert result["status"] == "choose"
    assert "Nothing in the design tables matches" in result["message"]
    assert 2 <= len(result["candidates"]) <= 3
    assert all(c["direction"] and c["why"] for c in result["candidates"])
    assert "palette" not in result


def test_a_tie_offers_the_tied_directions(tools):
    _skill, fns = tools

    result = fns["design_brief"]("kids coding club")

    assert result["status"] == "choose"
    offered = {c["direction"] for c in result["candidates"]}
    assert {"Kids Learning (ABC & Math)", "Developer Tool / IDE"} <= offered


def test_a_chosen_direction_is_used_as_given(tools):
    _skill, fns = tools
    chosen = fns["design_brief"]("zzqx vrrt")["candidates"][1]["direction"]

    brief = fns["design_brief"]("zzqx vrrt", direction=chosen)

    assert brief["status"] == "success"
    assert brief["product_type"] == chosen


# ----------------------------------------------------------------------
# search_design_data
# ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "domain,query,column,expected",
    [
        ("style", "brutalism raw", "Style Category", "Brutalism"),
        ("chart", "trend over time", "Best Chart Type", "Line Chart"),
        ("typography", "luxury elegant serif", "Category", "Serif"),
        ("palette", "restaurant food", "Product Type", "Restaurant"),
        ("ux", "color contrast", "Category", "Accessibility"),
        ("product", "legal law firm", "Product Type", "Legal"),
    ],
)
def test_search_ranks_the_obvious_row_first(tools, domain, query, column, expected):
    _skill, fns = tools

    result = fns["search_design_data"](query, domain)

    assert result["status"] == "success"
    assert expected in result["results"][0][column]


def test_search_caps_rows_and_field_length(tools):
    _skill, fns = tools

    result = fns["search_design_data"]("modern clean", "style", max_results=50)

    assert len(result["results"]) == design_data.MAX_RESULTS
    for row in result["results"]:
        assert all(len(v) <= design_data.MAX_FIELD_CHARS for v in row.values())


@pytest.mark.parametrize(
    "query,domain,needle",
    [
        ("calm", "colour", "Use one of:"),
        ("", "style", "at least one descriptive word"),
        ("zzqx", "chart", "Nothing in the chart table matches"),
    ],
)
def test_search_errors_name_the_fix(tools, query, domain, needle):
    _skill, fns = tools

    result = fns["search_design_data"](query, domain)

    assert result["status"] == "error"
    assert needle in result["error"]
    assert "results" not in result


def test_a_missing_data_file_is_an_error_not_an_empty_answer(monkeypatch, tmp_path):
    monkeypatch.setattr(design_data, "DATA_DIR", tmp_path)
    design_data.load_rows.cache_clear()
    try:
        with pytest.raises(design_data.DesignDataError, match="cannot be read"):
            design_data.search("style", "minimal")
    finally:
        design_data.load_rows.cache_clear()


def test_a_data_file_missing_a_column_is_refused(monkeypatch, tmp_path):
    (tmp_path / "charts.csv").write_text("Data Type,Keywords\nx,y\n", encoding="utf-8")
    monkeypatch.setattr(design_data, "DATA_DIR", tmp_path)
    design_data.load_rows.cache_clear()
    try:
        with pytest.raises(design_data.DesignDataError, match="has no column"):
            design_data.load_rows("chart")
    finally:
        design_data.load_rows.cache_clear()


# ----------------------------------------------------------------------
# check_contrast
# ----------------------------------------------------------------------


def test_contrast_matches_the_wcag_reference_values(tools):
    _skill, fns = tools

    assert fns["check_contrast"]("#000000", "#FFFFFF")["ratio"] == 21.0
    assert fns["check_contrast"]("#fff", "#FFFFFF")["ratio"] == 1.0
    # #767676 on white is the well-known lightest grey that passes AA.
    grey = fns["check_contrast"]("#767676", "#FFFFFF")
    assert grey["ratio"] == 4.54 and grey["passes_body_text"] and "fix" not in grey


def test_contrast_below_aa_says_so_and_how_to_fix_it(tools):
    _skill, fns = tools

    result = fns["check_contrast"]("#9CA3AF", "#FFFFFF")

    assert result["status"] == "success"
    assert result["passes_body_text"] is False
    assert "fix" in result


@pytest.mark.parametrize("bad", ["red", "#12", "rgb(0,0,0)", "", None])
def test_contrast_refuses_anything_but_a_hex_colour(tools, bad):
    _skill, fns = tools

    result = fns["check_contrast"](bad, "#FFFFFF")

    assert result["status"] == "error"
    assert "#RRGGBB" in result["error"]


# ----------------------------------------------------------------------
# check_page
# ----------------------------------------------------------------------

_GOOD_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Spoke &amp; Chain - bike repair co-op</title>
<style>
:root { --bg: #FFFFFF; --fg: #1A1A1A; --primary: #174F3E; --on-primary: #FFFFFF;
  --font-heading: "Iowan Old Style", Georgia, serif; --font-body: system-ui, sans-serif; }
@media (prefers-color-scheme: dark) { :root { --bg: #101412; --fg: #EEEEEE;
  --primary: #7FD1AE; --on-primary: #0B0F14; } }
body { background: var(--bg); color: var(--fg); font: 1rem/1.6 var(--font-body); }
h1 { font-family: var(--font-heading); font-size: clamp(2.6rem, 7vw, 4.5rem); }
h2 { font-family: var(--font-heading); font-size: 2rem; }
small { font-size: .8rem; }
.btn { background: var(--primary); color: var(--on-primary); font-size: 1.1rem; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr)); }
.scroll { overflow-x: auto; }
</style></head>
<body><h1>Fix your own bike.</h1>
<p>Eight repair stands on Alberta Street, open Tuesday to Sunday.</p>
<svg role="img" aria-label="A bike wheel" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4" stroke="currentColor"/></svg>
<div class="scroll"><table><tr><td>Day</td><td>Opens</td><td>Closes</td><td>Notes</td></tr></table></div>
</body></html>"""


def _rules_found(html: str) -> set:
    return {f.rule for f in page_check.check_page(html)}


def test_a_well_built_page_has_no_findings():
    assert page_check.check_page(_GOOD_PAGE) == []


_ROOT = ":root { --bg: #FFFFFF;"


@pytest.mark.parametrize(
    "rule,old,new",
    [
        ("title", "<title>Spoke &amp; Chain - bike repair co-op</title>", ""),
        (
            "viewport",
            '<meta name="viewport" content="width=device-width, initial-scale=1">',
            "",
        ),
        ("dark-theme", "@media (prefers-color-scheme: dark)", "@media print"),
        (
            "stray-colours",
            "small { font-size: .8rem; }",
            "small { font-size: .8rem; color: #777777; }",
        ),
        ("stray-colours", '<circle cx="5"', '<circle fill="#FF0000" cx="5"'),
        ("contrast", "--on-primary: #FFFFFF;", "--on-primary: #2A5F4E;"),
        ("contrast", "--on-primary: #0B0F14; }", "--on-primary: #8FE1BE; }"),
        ("typefaces", '"Iowan Old Style", Georgia, serif', "system-ui, sans-serif"),
        (
            "typefaces",
            "--font-body: system-ui, sans-serif;",
            '--font-body: "Iowan Old Style", Georgia, serif;',
        ),
        ("type-scale", "clamp(2.6rem, 7vw, 4.5rem)", "1.6rem"),
        (
            "type-scale",
            "h2 { font-family: var(--font-heading); font-size: 2rem; }\nsmall { font-size: .8rem; }",
            "",
        ),
        (
            "phone-width",
            ".scroll { overflow-x: auto; }",
            ".scroll { overflow-x: auto; } main { width: 1200px; }",
        ),
        (
            "phone-width",
            "repeat(auto-fit, minmax(min(100%, 240px), 1fr))",
            "320px 1fr 200px",
        ),
        ("phone-width", '<div class="scroll"><table>', "<div><table>"),
        ("alt-text", 'role="img" aria-label="A bike wheel" ', ""),
        ("alt-text", "</body>", '<img src="wheel.png" alt=""></body>'),
        ("placeholder-copy", "Eight repair stands", "Lorem ipsum stands"),
        ("emoji-icons", "Fix your own bike.", "\U0001f6b2 Fix your own bike."),
        ("identical-cards", "</body>", '<div class="card">x</div>' * 11 + "</body>"),
        (
            "network",
            "</body>",
            '<script src="https://cdn.example.com/x.js"></script></body>',
        ),
    ],
)
def test_check_page_finds_each_fault_and_says_how_to_fix_it(rule, old, new):
    assert old in _GOOD_PAGE
    findings = page_check.check_page(_GOOD_PAGE.replace(old, new, 1))

    matching = [f for f in findings if f.rule == rule]
    assert matching, f"{rule} not found in {[f.rule for f in findings]}"
    assert all(f.where and f.problem and f.fix for f in matching)
    assert {f.rule for f in findings} == {rule}, "one fault should be one finding"


def test_a_line_in_the_finding_points_at_the_fault():
    page = _GOOD_PAGE.replace(
        "small { font-size: .8rem; }", "small { color: #777777; font-size: .8rem; }"
    )
    line = page[: page.index("#777777")].count("\n") + 1

    (finding,) = page_check.check_page(page)

    assert f"line {line} small" in finding.where


def test_check_page_allows_what_reads_the_same_in_both_themes():
    page = _GOOD_PAGE.replace(
        ".scroll { overflow-x: auto; }",
        ".scroll { overflow-x: auto; box-shadow: 0 1px 2px rgba(0,0,0,.2); }"
        " .stage { width: 1280px; transform: scale(var(--k)); }"
        " @media (min-width: 1300px) { .wide { width: 1280px; } }",
    )

    assert page_check.check_page(page) == []


def test_the_font_shorthand_counts_as_a_typeface():
    page = _GOOD_PAGE.replace(
        "h2 { font-family: var(--font-heading); font-size: 2rem; }",
        "h2 { font: 700 2rem/1.1 var(--font-heading); }",
    )

    assert "typefaces" not in _rules_found(page)


@pytest.fixture
def skill_call(tmp_path):
    """A skill call whose agent may read ``tmp_path/site`` only."""
    from types import SimpleNamespace

    from gaia.security import PathValidator
    from gaia.skills import context

    site = tmp_path / "site"
    site.mkdir()
    validator = PathValidator(allowed_paths=[str(site)])
    validator.set_access_prompt(lambda path: False)
    agent = SimpleNamespace(path_validator=validator)
    with context.bind(agent, parse_skill_file(SKILL_DIR)):
        yield site


def test_check_page_tool_reads_the_file_and_lists_fixes(tools, skill_call):
    _skill, fns = tools
    page = skill_call / "index.html"
    page.write_text(
        _GOOD_PAGE.replace("<title>Spoke &amp; Chain - bike repair co-op</title>", ""),
        encoding="utf-8",
    )

    result = fns["check_page"](str(page))

    assert result["status"] == "success"
    assert result["passed"] is False
    assert [f["rule"] for f in result["findings"]] == ["title"]
    assert "check_page" in result["next"]


def test_check_page_tool_passes_a_clean_page(tools, skill_call):
    _skill, fns = tools
    page = skill_call / "index.html"
    page.write_text(_GOOD_PAGE, encoding="utf-8")

    result = fns["check_page"](str(page))

    assert result == {"status": "success", "passed": True, "findings": []}


@pytest.mark.parametrize(
    "name,content,needle",
    [
        ("notes.txt", "hello", "is not an .html file"),
        ("missing.html", None, "No file at"),
        ("latin.html", b"\xff\xfe<html>", "is not UTF-8"),
    ],
)
def test_check_page_tool_refuses_what_is_not_a_page(
    tools, skill_call, name, content, needle
):
    _skill, fns = tools
    path = skill_call / name
    if isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    elif content is not None:
        path.write_bytes(content)

    result = fns["check_page"](str(path))

    assert result["status"] == "error"
    assert needle in result["error"]


def test_check_page_tool_reads_only_inside_the_allowed_folders(tools, skill_call):
    from gaia.skills.errors import SkillPermissionError

    _skill, fns = tools
    outside = skill_call.parent / "index.html"
    outside.write_text(_GOOD_PAGE, encoding="utf-8")

    with pytest.raises(SkillPermissionError):
        fns["check_page"](str(outside))


def test_a_size_set_through_a_token_counts_for_the_type_scale():
    """The dashboard reference sizes its lead number as var(--t-num)."""
    page = _GOOD_PAGE.replace(
        "clamp(2.6rem, 7vw, 4.5rem); }",
        "1.5rem; }\n:root { --t-num: clamp(2.25rem, 5vw, 3.25rem); }\n"
        ".num { font: 700 var(--t-num)/1 var(--font-heading); }",
    )

    assert "type-scale" not in _rules_found(page)
