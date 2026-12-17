# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""How web pages, tables, links and search results read as text."""

from unittest.mock import MagicMock

import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.browser_tools import BrowserToolsMixin
from gaia.web.client import WebClient

# Past the 100 characters below which extract_text reads the whole page.
FILLER = (
    "The harbour office opens at nine on weekdays and stays open until the last "
    "boat is in, except on public holidays."
)


@pytest.fixture
def client():
    client = WebClient()
    yield client
    client.close()


@pytest.fixture
def read(client):
    def _read(html, max_length=None):
        page = f"<html><body>{html}<p>{FILLER}</p></body></html>"
        text = client.extract_text(client.parse_html(page), max_length=max_length)
        if max_length is not None:
            return text
        assert text.endswith(FILLER)
        return text[: -len(FILLER)].strip("\n")

    return _read


@pytest.mark.parametrize(
    "html, expected",
    [
        (
            "<p>See the <a href='/d'>docs</a> for <b>more</b> details</p>",
            "See the docs for more details",
        ),
        (
            "<p>Now at v<b>2</b>.<i>1</i>, un<em>believ</em>able</p>",
            "Now at v2.1, unbelievable",
        ),
        ("<p>Split\n   over\t lines</p>", "Split over lines"),
        ("<p>12 Quay St<br>Portside</p>", "12 Quay St\nPortside"),
        ("<h3>Plan <em>B</em></h3>", "### Plan B"),
        ("<ul><li><div>Lamp</div><div>$5</div></li></ul>", "  - Lamp $5"),
        ("<p>Shown<!-- a note --></p>", "Shown"),
    ],
)
def test_text_is_spaced_as_the_page_shows_it(read, html, expected):
    assert read(html) == expected


def test_code_keeps_its_spaces_and_line_breaks(read):
    code = (
        "<pre><code><span>def</span> <span>area</span>(r):\n"
        "    <span>return</span> 3.14 * r\n\n\n"
        "<span>print</span>(area(2))\n</code></pre>"
    )
    assert read(code) == ("def area(r):\n    return 3.14 * r\n\n\nprint(area(2))")


def test_code_with_one_element_per_line_keeps_its_lines(read):
    html = "<pre><div>if ok:</div><div>    go()</div></pre>"
    assert read(html) == "if ok:\n    go()"


@pytest.mark.parametrize(
    "html, expected",
    [
        ("<ul><li><p>One</p></li><li>Two</li></ul>", "  - One\n  - Two"),
        (
            "<ul><li>Fruit<ul><li>Apple</li><li>Pear</li></ul></li></ul>",
            "  - Fruit\n  - Apple\n  - Pear",
        ),
        ("<blockquote><p>Well said.</p></blockquote>", "Well said."),
        ("<ul><li><h3>Title</h3><p>Blurb</p></li></ul>", "### Title\nBlurb"),
        ("<table><tr><td><p>Tea</p></td><td>$3</td></tr></table>", "Tea | $3"),
    ],
)
def test_nested_blocks_are_read_once(read, html, expected):
    assert read(html) == expected


def test_table_rows_are_read(read):
    html = (
        "<table><caption>Prices</caption>"
        "<thead><tr><th>Plan</th><th>Monthly</th></tr></thead>"
        "<tbody><tr><td>Basic</td><td>$<b>19</b></td></tr>"
        "<tr><td></td><td></td></tr></tbody></table>"
    )
    assert read(html) == "Prices\nPlan | Monthly\nBasic | $19"


def test_a_table_that_lays_out_the_page_is_read_as_a_page(read):
    html = (
        "<table><tr><td><div>Home</div></td><td><h2>News</h2><p>First.</p>"
        "<table><tr><td>Mon</td><td>Rain</td></tr></table></td></tr></table>"
    )
    assert read(html) == "News\n----\nFirst.\nMon | Rain"


def test_a_page_inside_one_form_is_read_without_its_controls(read):
    html = (
        "<form action='/page.aspx'><input type='hidden' value='STATE-1'>"
        "<h1>Tides</h1><p>High water at six.</p>"
        "<select><option>Pier 1</option></select>"
        "<datalist><option>Pier 2</option></datalist>"
        "<button>Submit</button><textarea>draft</textarea></form>"
    )
    assert read(html) == "Tides\n=====\nHigh water at six."


def test_navigation_is_still_left_out(read):
    html = (
        "<nav><table><tr><td>Home</td><td>About</td></tr></table></nav>"
        "<div role='navigation'><table><tr><td>See also</td></tr></table></div>"
        "<form role='search'><p>Search this site</p></form>"
        "<footer><p>Legal</p></footer><div>Cookie bar</div>"
    )
    assert read(html) == ""


def test_a_short_page_is_read_whole_without_split_sentences(client):
    html = "<title>Pier 9</title><div>Last <b>boat</b> at <i>11</i>:15</div>"
    text = client.extract_text(client.parse_html(html))
    assert text == "Pier 9\nLast boat at 11:15"


def test_long_tables_are_still_truncated(read):
    rows = "".join(f"<tr><td>Item {i}</td><td>${i}</td></tr>" for i in range(2000))
    text = read(f"<table>{rows}</table>", max_length=500)
    assert text.startswith("Item 0 | $0\nItem 1 | $1")
    assert text.endswith("... (truncated)") and len(text) <= 520


def test_deep_nesting_does_not_exhaust_the_stack(client):
    from bs4 import BeautifulSoup

    html = "<div>" * 5000 + "<p>deep</p>" + "</div>" * 5000
    assert client.extract_text(BeautifulSoup(html, "html.parser")) == "deep"


def test_tables_and_links_keep_word_spacing(client):
    soup = client.parse_html(
        "<table><caption>Our <b>best</b> plans</caption>"
        "<tr><th>Plan <i>name</i></th></tr><tr><td>Very <b>basic</b></td></tr></table>"
        "<a href='/x'>Read <b>more</b> here</a>"
    )
    assert client.extract_tables(soup) == [
        {"table_name": "Our best plans", "data": [{"Plan name": "Very basic"}]}
    ]
    assert client.extract_links(soup, "https://example.com")[0]["text"] == (
        "Read more here"
    )


@pytest.mark.parametrize(
    "endpoint, html",
    [
        (
            "html",
            "<div class='result'><a class='result__a' href='https://example.com/'>"
            "Night <b>ferry</b> times</a><a class='result__snippet'>The <b>night</b> "
            "<b>ferry</b> runs v<b>2</b>.</a></div>",
        ),
        (
            "lite",
            "<table><tr><td><a class='result-link' href='https://example.com/'>"
            "Night <b>ferry</b> times</a></td></tr><tr><td class='result-snippet'>The "
            "<b>night</b> <b>ferry</b> runs v<b>2</b>.</td></tr></table>",
        ),
    ],
)
def test_bolded_query_words_keep_their_spaces(client, endpoint, html):
    assert client._parse_ddg(endpoint, html, 5) == [
        {
            "title": "Night ferry times",
            "url": "https://example.com/",
            "snippet": "The night ferry runs v2.",
        }
    ]


@pytest.fixture
def fetch_page(client):
    class _Agent(BrowserToolsMixin):
        def __init__(self):
            self._web_client = client

    saved = dict(_TOOL_REGISTRY)
    _Agent().register_browser_tools()
    tool = _TOOL_REGISTRY["fetch_page"]["function"]
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)

    def _fetch(html, **kwargs):
        response = MagicMock(text=html, headers={"Content-Type": "text/html"})
        client.get = MagicMock(return_value=response)
        return tool("https://example.com/shop", **kwargs)

    return _fetch


def test_find_reaches_a_price_shown_in_a_table(fetch_page):
    html = (
        f"<p>{FILLER}</p><table><tr><th>Item</th><th>Price</th></tr>"
        "<tr><td>Lantern</td><td>$48.50</td></tr></table>"
    )
    result = fetch_page(html, find="$48.50")
    assert "Lantern | $48.50" in result and "No exact occurrence" not in result


def test_a_page_inside_one_form_is_not_blamed_on_javascript(fetch_page):
    result = fetch_page(f"<form><h1>Tides</h1><p>{FILLER}</p><p>{FILLER}</p></form>")
    assert FILLER in result and "JavaScript" not in result
