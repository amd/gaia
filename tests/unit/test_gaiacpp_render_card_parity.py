# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""gaiacpp draws the same tool results as cards that gaiapy does.

``cpp/src/render_cards.cpp`` holds gaiacpp's copy of the tool-to-card map in
``SSEOutputHandler._RENDER_TOOL_TO_LANG``. A tool added to one without the
other would draw a card under one harness and plain text under the other.
"""

import re
from pathlib import Path

from gaia.ui.sse_handler import SSEOutputHandler

ROOT = Path(__file__).resolve().parents[2]
CPP_MAP = ROOT / "cpp" / "src" / "render_cards.cpp"

# Tools gaiacpp has not ported yet; each leaves this list when it lands there.
NOT_YET_IN_GAIACPP = {"get_thread"}  # mail, batch H


def _cpp_card_tools() -> dict:
    text = CPP_MAP.read_text(encoding="utf-8")
    body = text[text.index("cardTools()") :]
    body = body[: body.index("return kinds;")]
    return dict(re.findall(r'\{"([^"]+)",\s*"([^"]+)"\}', body))


def test_gaiacpp_draws_every_card_gaiapy_draws():
    python = {
        tool: kind
        for tool, kind in SSEOutputHandler._RENDER_TOOL_TO_LANG.items()
        if tool not in NOT_YET_IN_GAIACPP
    }
    assert _cpp_card_tools() == python


def test_the_not_yet_list_names_only_cards_gaiapy_still_draws():
    assert NOT_YET_IN_GAIACPP <= set(SSEOutputHandler._RENDER_TOOL_TO_LANG)
