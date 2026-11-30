# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tools provided by the ``ui-design`` starter skill.

A model asked for "a nice page" picks the same blue, the same system font and
the same three cards every time. These tools give it a decision to build from
and a check to hold the result to: ``design_brief`` turns what the page is
about into one style, layout, palette (light and dark, contrast checked) and
font pairing, and offers candidates instead of guessing when the subject is
unclear; ``search_design_data`` looks up one more style, palette, pairing,
chart type or UX rule; ``check_contrast`` measures a colour pair the model
chose itself; and ``check_page`` reads the finished file and lists what to fix.

The lookup and the checker live in the sibling ``design_data`` and
``page_check`` modules so they can be tested without registering the tools.
The skill loader puts this folder on ``sys.path`` while it imports
``tools.py``, which is what makes the plain imports work. The tables in
``data/`` ship with the skill; ``check_page`` reads the one file it is given,
through the agent's allowed-folders check, and never the network.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import design_data
import page_check

from gaia.agents.base.tools import tool
from gaia.skills.context import open_read


def _error(e: Exception) -> Dict[str, Any]:
    return {"status": "error", "error": str(e)}


@tool(display_label="Choosing a design direction")
def design_brief(
    product: str, page_type: str = "landing", direction: str = ""
) -> Dict[str, Any]:
    """Get the style, layout, colours and fonts for a page before writing its HTML.

    Call once, first, for any page, dashboard, mockup or HTML slide deck.

    Args:
        product: What the page is about and who it is for, in plain words,
            e.g. "neighbourhood bike repair co-op" or "home solar monitor".
        page_type: "landing" (a site or marketing page), "dashboard", "slides"
            (an HTML deck) or "app" (an app screen or mockup).
        direction: Only after a "choose" result: the ``direction`` of the
            candidate you picked, exactly as written.

    Returns:
        ``status`` "success" with ``product_type``, ``why``, ``style``,
        ``layout``, ``palette`` (``light`` and ``dark`` colour tokens),
        ``fonts`` and ``tokens_css`` — a ``:root`` block to paste into the
        page's ``<style>`` unchanged. ``status`` "choose" when the subject
        fits no direction clearly: pick one of ``candidates`` and call again
        with ``direction``. ``status`` "error" names what to send instead.
    """
    try:
        return {
            "status": "success",
            **design_data.design_brief(product, page_type, direction),
        }
    except design_data.NeedsChoice as e:
        return {"status": "choose", "message": str(e), "candidates": e.candidates}
    except design_data.DesignDataError as e:
        return _error(e)


@tool(display_label="Searching design data")
def search_design_data(query: str, domain: str, max_results: int = 3) -> Dict[str, Any]:
    """Look up one design table: a style, palette, font pairing, chart type or UX rule.

    Args:
        query: Two to five descriptive words, e.g. "calm wellness serif",
            "compare parts of a whole", "form error message".
        domain: "style", "palette", "typography", "ux", "chart", "landing" or
            "product".
        max_results: How many rows to return, 1 to 5.

    Returns:
        ``status`` "success" with ``results``, best match first. ``status``
        "error" names the valid domains or a better query.
    """
    try:
        results = design_data.search(domain, query, max_results)
    except design_data.DesignDataError as e:
        return _error(e)
    return {"status": "success", "domain": domain, "results": results}


@tool(display_label="Checking colour contrast")
def check_contrast(foreground: str, background: str) -> Dict[str, Any]:
    """Measure the contrast of a text colour on a background colour (WCAG 2).

    Use it for any colour pair that did not come from ``design_brief``.

    Args:
        foreground: Text or icon colour as #RRGGBB.
        background: The colour behind it as #RRGGBB.

    Returns:
        ``status`` "success" with ``ratio``, ``passes_body_text`` (4.5:1) and
        ``passes_large_text_and_icons`` (3:1). ``status`` "error" when a value
        is not a hex colour.
    """
    try:
        report = design_data.contrast_report(foreground, background)
    except design_data.DesignDataError as e:
        return _error(e)
    if not report["passes_body_text"]:
        report["fix"] = (
            "Too low for body text. Darken the darker colour or lighten the "
            "lighter one and check again."
        )
    return {"status": "success", **report}


@tool(display_label="Checking the page")
def check_page(file_path: str) -> Dict[str, Any]:
    """Check a saved HTML page for design faults; run it after writing the file.

    Finds, without rendering: a missing title or viewport tag, no dark theme,
    colours outside the tokens, text under 4.5:1 on its background, a single
    typeface, no type scale, widths that scroll sideways on a 390px phone,
    pictures with no text alternative, placeholder copy, emoji icons, one box
    repeated down the page, and files loaded from the internet.

    Args:
        file_path: Absolute path of the .html file you wrote.

    Returns:
        ``status`` "success" with ``passed`` and ``findings``; each finding
        has ``rule``, ``where``, ``problem`` and ``fix``. Fix every finding
        with edit_file and run the check once more. ``status`` "error" when
        the file cannot be read as an HTML page.
    """
    path = Path(file_path)
    if path.suffix.lower() not in (".html", ".htm"):
        return {
            "status": "error",
            "error": f"{path.name} is not an .html file. Pass the page you saved.",
        }
    try:
        with open_read(path, "rb") as handle:
            raw = handle.read(page_check.MAX_PAGE_BYTES + 1)
    except FileNotFoundError:
        return {
            "status": "error",
            "error": f"No file at {path}. Pass the absolute path write_file returned.",
        }
    if len(raw) > page_check.MAX_PAGE_BYTES:
        return {
            "status": "error",
            "error": (
                f"{path.name} is over {page_check.MAX_PAGE_BYTES // (1024 * 1024)} MB, "
                "too large to be a hand-written page. Check the page itself, "
                "without embedded data."
            ),
        }
    try:
        html = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return {
            "status": "error",
            "error": f"{path.name} is not UTF-8 text ({e}). Save the page as UTF-8.",
        }
    findings = [f.as_dict() for f in page_check.check_page(html)]
    result: Dict[str, Any] = {
        "status": "success",
        "passed": not findings,
        "findings": findings,
    }
    if findings:
        result["next"] = (
            "Fix each finding with edit_file, then call ui-design/check_page "
            "once more. After the second check, report any that remain."
        )
    return result
