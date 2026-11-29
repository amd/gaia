# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Tools provided by the ``ui-design`` starter skill.

A model asked for "a nice page" picks the same blue, the same system font and
the same three cards every time. These tools give it a decision to build from
instead: ``design_brief`` turns what the page is for into one style, layout,
palette (light and dark, contrast checked) and font pairing; ``search_design_data``
looks up one more style, palette, pairing, chart type or UX rule; and
``check_contrast`` measures a colour pair the model chose itself.

The lookup lives in the sibling ``design_data`` module so it can be tested
without registering the tools. The skill loader puts this folder on
``sys.path`` while it imports ``tools.py``, which is what makes the plain
import work. Nothing here reads the user's files or the network: the tables in
``data/`` ship with the skill.
"""

from __future__ import annotations

from typing import Any, Dict

import design_data

from gaia.agents.base.tools import tool


def _error(e: design_data.DesignDataError) -> Dict[str, Any]:
    return {"status": "error", "error": str(e)}


@tool(display_label="Choosing a design direction")
def design_brief(product: str, page_type: str = "landing") -> Dict[str, Any]:
    """Get the style, layout, colours and fonts for a page before writing its HTML.

    Call once, first, for any page, dashboard, mockup or HTML slide deck.

    Args:
        product: A few plain words on what the page is for and who reads it,
            e.g. "neighbourhood bike repair co-op" or "home solar monitor".
        page_type: "landing" (a site or marketing page), "dashboard", "slides"
            (an HTML deck) or "app" (an app screen or mockup).

    Returns:
        ``status`` "success" with ``product_type``, ``style``, ``layout``,
        ``palette`` (``light`` and ``dark`` colour tokens), ``fonts`` and
        ``tokens_css`` — a ``:root`` block to paste into the page's ``<style>``
        unchanged. ``status`` "error" names what to send instead.
    """
    try:
        return {"status": "success", **design_data.design_brief(product, page_type)}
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
