# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Fail when a Claude Code CLI ran a model it does not know.

A CLI older than the model still sends the request, but caps output at 32K and
picks its own effort, so every job stays green on worse settings. The run's own
usage record shows the cap.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

#: What a CLI assumes for a model it has never heard of.
UNKNOWN_MODEL_CAP = 32_000


def output_cap(log: Path, model: str) -> int:
    """The output limit the CLI applied to ``model`` in this execution log."""
    entries = json.loads(log.read_text(encoding="utf-8"))
    for entry in entries if isinstance(entries, list) else [entries]:
        if not isinstance(entry, dict) or entry.get("type") != "result":
            continue
        for name, usage in (entry.get("modelUsage") or {}).items():
            if name == model or name.startswith((f"{model}-", f"{model}[")):
                cap = usage.get("maxOutputTokens")
                if isinstance(cap, int):
                    return cap
    raise ValueError(f"no usage record for {model}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", required=True)
    parser.add_argument("logs", nargs="*", type=Path)
    args = parser.parse_args(argv)

    caps = []
    for log in args.logs:
        try:
            caps.append(output_cap(log, args.model))
        except (OSError, ValueError) as exc:
            print(f"{log.name}: {exc}")
    if not caps:
        print(
            f"::error::No probe recorded a run on {args.model}, so nothing shows the "
            "pinned CLI knows it. | WHAT TO DO: read the probe steps' logs."
        )
        return 1
    if min(caps) <= UNKNOWN_MODEL_CAP:
        print(
            f"::error::The pinned CLI capped {args.model} at {min(caps)} output tokens, "
            "which is what it does for a model it does not know. | WHAT TO DO: move the "
            "claude-code-action pin to a build whose CLI lists the model, in the same "
            "change as the model. (Models before Opus 4.7 really are capped here.)"
        )
        return 1
    print(f"The pinned CLI knows {args.model}: up to {min(caps)} output tokens.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
