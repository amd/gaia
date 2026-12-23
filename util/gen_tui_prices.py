#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Write the TUI's built-in model prices from ``gaia.llm.pricing``.

Usage:
    python util/gen_tui_prices.py          # rewrite the file
    python util/gen_tui_prices.py --check  # exit 1 when it is stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TARGET = REPO_ROOT / "tui" / "internal" / "ui" / "chat" / "model_prices.json"
sys.path.insert(0, str(REPO_ROOT / "src"))

# pylint: disable=wrong-import-position
from gaia.llm.pricing import (  # noqa: E402
    PRICES_AS_OF,
    PRICES_SOURCE,
    priced_ids,
    rate_card,
)


def render() -> str:
    models = {}
    for name in priced_ids():
        uncached, cached, output = rate_card(name)
        models[f"fireworks.{name}"] = {
            "input_per_mtok": uncached,
            "output_per_mtok": output,
            "cached_per_mtok": cached,
        }
    doc = {"as_of": PRICES_AS_OF, "source": PRICES_SOURCE, "models": models}
    return json.dumps(doc, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail when stale")
    args = parser.parse_args()
    text = render()
    rel = TARGET.relative_to(REPO_ROOT).as_posix()
    if args.check:
        if not TARGET.is_file() or TARGET.read_text(encoding="utf-8") != text:
            print(f"{rel} differs from src/gaia/llm/pricing.py", file=sys.stderr)
            return 1
        return 0
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
