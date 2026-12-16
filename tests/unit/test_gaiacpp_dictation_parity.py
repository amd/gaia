# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp's dictation rules say a document the way gaiapy's do.

``cpp/src/dictation.cpp`` is a port of ``gaia.audio.dictation``. The cases in
``tests/fixtures/dictation_parity.json`` hold gaiapy's answers; this test keeps
them current, and ``DictationParity`` in ``cpp/tests/test_dictation.cpp`` checks
gaiacpp against the same file. Regenerate with ``python {this file} --write``.
"""

import json
import sys
from pathlib import Path

from gaia.audio import dictation

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "dictation_parity.json"

SPEAKABLE = [
    "Growth was 3.5 percent and 12.75 the year before.",
    "It cost $237.50, then $12.00, then $0.05.",
    "Revenue hit $4.2 billion; costs were $900 million.",
    "See p. 14, pp. 20\u201322 and No. 7 in Fig. 3.",
    "Sales rose 4%.[1] Costs fell 2%,[12] and margins held\u00b2.",
    "Sales rose sharply.3 The rest held; see p.4 Then stop.",
    "Upgrade to v2.4.1 at 10.0.0.1 by 12.05.2026.",
    "Meet Aug 4, Sept 9 or Dec. 1.",
    "Add 1/2 a cup, 3/4 of the rest, not 11/2.",
    "It is 3x faster and 4 \u00d7 5 is 20, ~30 total.",
    "Ticket #42 & item&co #A; e.g. this, i.e. that, cats vs. dogs.",
    "Visit https://example.com/a or http://x.org today.",
    "Version 1.2.3.4.5 and IP 192.168.1.1 and 3.14159.",
    "A  wide\t\tgap   here.",
    "Prices fell 3%.[2] Then rose.",
    "Numbers 1,234.56 and 1.2.3 and 10\u201312 and 2020\u20142026.",
]

PLAIN = [
    "[Page 1]\nQuarterly Review\nThe team shipped the new\nbuild on time and under bud-\nget.\n\nNext Steps\nWe will hire two engineers.\n1",
    "[Page 1]\nThe results were\n[Page 2]\nbetter than planned.",
    "Totals follow.\n120\n130\n145\n160\nThat is all.",
    "\u2022 First point here.\n- Second point here.\n\u2013 Third point.",
    "[Page 3]\nRegion\nNorth\nSouth\nEast\nWest\nThe end of the list.\n3",
    "[Sheet: Budget]\nItem Cost\nRent 1200\nFood 300",
    "Intro text without an ending\n\nnext part continues here.",
    "[Page 2]\n2\nTitle Line\nBody text follows here.",
    "[Page 4]\nBody text here.\nPage 4 of 10",
    "Emissions were CO\u2082-\nneutral by 2030.",
    "[Page 0]\nCover\n[Page 1]\nFirst page body text.",
]

MARKDOWN = [
    "# Plan *for* Q3\n\nRead the **full** [report](https://x.example/r).\n\n- One item\n2. Two item\n---\nDone `now`.",
    "## C#\n### Heading ###\nPlain ~~struck~~ __under__ text\nwrapped line.\n\n* star item\n+ plus item",
    "![chart](c.png) shows growth.\n\n1) first\n10. tenth",
    "\t# Indented title\nBody.",
]

REASONS = [
    "The meeting went well.",
    "Region | Q1 | Q2 | Q3\nNorth | 120 | 130 | 145\nSouth | 98 | 101 | 110",
    "Sales rose 4%.[1] The rest held.",
    "Sales rose sharply.3 The rest held.",
    "See p.3 For details.",
    "Details at https://example.com or mail a.b@example.org.",
    "Order part QX-4471-B or INV-00123 before Friday.",
    "COVID-19 and A-1 are ordinary words.",
    "Figure 3 shows the trend.\nTable 2 lists it.",
    "* Note: this is a footnote.",
    "Revenue grew 12%.3\nThe board approved it.",
    "As shown in\nTable\n3 below.",
]

FIGURES = [
    "13,100 and thirteen thousand one hundred",
    "twenty-two, then two twenty",
    "in twenty twenty-six and nineteen ninety",
    "[Page 7]\nthe third item, 007",
    "three hundred and five, and five",
    "two million three hundred thousand and forty",
    "1,2,3 and 12,345,678",
]

FIGURE_PAIRS = [
    (
        "[Page 12]\nRevenue was 13,100 in FY26 and 10k units.",
        "Revenue was thirteen thousand one hundred in 2026 and 10000 units.",
    ),
    (
        "[Page 12]\nRevenue was 13,100 in FY26 and 10k units.",
        "Revenue was 13,100 in 2026, 14,000 planned, and 10000 units.",
    ),
]

PAGE_PICKS = [
    ("[Page 0]\nCover\n[Page 1]\nOne.\n[Page 2]\nTwo.\n[Page 3]\nThree.", "2 \u2013 3"),
    ("[Page 1]\nOne.\n[Page 2]\nTwo.", " 2 "),
]


def compute():
    def blocks(found):
        return [[b.text, b.heading] for b in found]

    return {
        "speakable": [[t, dictation.speakable(t)] for t in SPEAKABLE],
        "plain_blocks": [[t, blocks(dictation.plain_blocks(t))] for t in PLAIN],
        "markdown_blocks": [
            [t, blocks(dictation.markdown_blocks(t))] for t in MARKDOWN
        ],
        "listening_reasons": [[t, dictation.listening_reasons(t)] for t in REASONS],
        "figures": [[t, [str(n) for n in dictation.figures(t)]] for t in FIGURES],
        "figure_differences": [
            [
                source,
                script,
                [
                    [str(n) for n in side]
                    for side in dictation.figure_differences(source, script)
                ],
            ]
            for source, script in FIGURE_PAIRS
        ],
        "select_pages": [
            [text, pages, dictation.select_pages(text, pages, "doc.pdf")]
            for text, pages in PAGE_PICKS
        ],
    }


def test_the_fixture_holds_gaiapys_answers():
    stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert stored == compute(), (
        "gaiapy's dictation changed: run "
        "python tests/unit/test_gaiacpp_dictation_parity.py --write, then make "
        "cpp/src/dictation.cpp match"
    )


if __name__ == "__main__" and "--write" in sys.argv:
    FIXTURE.write_text(
        json.dumps(compute(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
