# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Name the hardware and model an Agent UI Setup (Hardware) run really used.

A pass or fail of that lane says little without the configuration behind it:
the same Strix Halo SKU passes or fails depending on its graphics-memory
carve-out and driver, and a run whose Loom backend never installed quietly
tests the GGUF build instead (issue #10981). This reads the run's own logs and
writes one table to the job summary:

- Lemonade's version and its view of the PC's memory (from ``lemond.log``);
- the GPU, its driver and dedicated memory (passed in by the workflow);
- the chat models Lemonade actually loaded, and the Loom runtime if any;
- the Loom runtime's IREE driver failures and the backend watchdog's resets.

Usage: python util/agent_ui_setup_hw_summary.py --gaia-home DIR [--gpu TEXT]...
"""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

_VERSION = re.compile(r"\(main\)\s+Version:\s*(\S+)")
_RAM = re.compile(r"System RAM:\s*(.+?)\s*$")
_POOL = re.compile(r"Largest memory pool:\s*(.+?)\s*$")
_LOOM_INSTALL_START = re.compile(r"Installing backend: loom:")
_LOOM_SERVE = re.compile(r"Installing loom-serve \(version: ([^)]+)\)")
_LOADED = re.compile(r"Ensuring model loaded:\s*(\S+)")
_DRIVER_EVENT = re.compile(r"IREE HAL device event: type=driver_failure")
_DRIVER_FAILURE = re.compile(r"driver_failure: status=(\S+) .*?message=\"(.*)")
_WATCHDOG = re.compile(r"Pruning unavailable backend for model: (\S+) \(state=(\w+)\)")
_FIRST_FAILURE_CHARS = 300


@dataclass
class LemonadeRun:
    """What one run's ``lemond.log`` says about the PC and the models it ran."""

    version: Optional[str] = None
    system_ram: Optional[str] = None
    largest_pool: Optional[str] = None
    loom_install_started: bool = False
    loom_serve: Optional[str] = None
    chat_models: List[str] = field(default_factory=list)
    driver_failures: int = 0
    first_driver_failure: Optional[str] = None
    watchdog_resets: List[str] = field(default_factory=list)


def _is_chat_model(model_id: str) -> bool:
    return "embed" not in model_id.lower()


def parse_lemond_log(text: str) -> LemonadeRun:
    run = LemonadeRun()
    for line in text.splitlines():
        if run.version is None and (m := _VERSION.search(line)):
            run.version = m.group(1)
        elif run.system_ram is None and (m := _RAM.search(line)):
            run.system_ram = m.group(1)
        elif run.largest_pool is None and (m := _POOL.search(line)):
            run.largest_pool = m.group(1)
        elif _LOOM_INSTALL_START.search(line):
            run.loom_install_started = True
        elif m := _LOOM_SERVE.search(line):
            run.loom_serve = m.group(1)
        elif m := _LOADED.search(line):
            model = m.group(1)
            if _is_chat_model(model) and model not in run.chat_models:
                run.chat_models.append(model)
        elif _DRIVER_EVENT.search(line):
            run.driver_failures += 1
        elif m := _DRIVER_FAILURE.search(line):
            if run.first_driver_failure is None:
                message = m.group(2).rstrip('"')
                run.first_driver_failure = (
                    f"{m.group(1)}: {message[:_FIRST_FAILURE_CHARS]}"
                )
        elif m := _WATCHDOG.search(line):
            run.watchdog_resets.append(f"{m.group(1)} ({m.group(2)})")
    return run


def _cell(value: Optional[str], missing: str = "not in the log") -> str:
    return (value or missing).replace("|", "\\|")


def render(
    run: Optional[LemonadeRun], gpu: List[str], default_model: Optional[str]
) -> str:
    rows = [("GPU", "; ".join(gpu) if gpu else "not reported")]
    if run is None:
        rows.append(("Lemonade", "lemond.log was not written"))
    else:
        if run.loom_serve:
            loom = f"loom-serve {run.loom_serve}"
        elif run.loom_install_started:
            loom = "install started but loom-serve never installed"
        else:
            loom = "not installed"
        rows += [
            ("Lemonade", _cell(run.version)),
            ("System RAM (Lemonade)", _cell(run.system_ram)),
            ("Largest memory pool (Lemonade, GB)", _cell(run.largest_pool)),
            ("Loom runtime", loom),
            ("Chat models Lemonade loaded", ", ".join(run.chat_models) or "none"),
            ("Loom/IREE driver failures", str(run.driver_failures)),
            ("Backend watchdog resets", ", ".join(run.watchdog_resets) or "none"),
        ]
    rows.append(("Saved default_model", _cell(default_model, "not saved")))
    lines = [
        "## Hardware and model this run used",
        "",
        "| | |",
        "|---|---|",
        *(f"| {k} | {v} |" for k, v in rows),
        "",
    ]
    if run is not None and run.first_driver_failure:
        lines += [
            "First driver failure:",
            "",
            "```",
            run.first_driver_failure,
            "```",
            "",
        ]
    if (
        run is not None
        and run.loom_install_started
        and not run.loom_serve
        and not any(m.endswith("-Loom") for m in run.chat_models)
    ):
        lines += [
            "> **This run did not test Loom.** Lemonade started installing the "
            "Loom backend but never finished, so setup picked a llama.cpp model "
            "instead. A pass here says nothing about Qwen4 on Loom.",
            "",
        ]
    return "\n".join(lines)


def _default_model(gaia_home: Path) -> Optional[str]:
    path = gaia_home / "config.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise SystemExit(f"{path} is not valid JSON: {e}") from e
    value = data.get("default_model") if isinstance(data, dict) else None
    return value if isinstance(value, str) else None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--gaia-home", type=Path, required=True)
    parser.add_argument(
        "--gpu",
        action="append",
        default=[],
        help="One GPU fact, e.g. 'AMD Radeon 8060S, driver 32.0.x, 96 GB dedicated'",
    )
    args = parser.parse_args(argv)

    log = args.gaia_home / "lemonade" / "lemond.log"
    run = (
        parse_lemond_log(log.read_text(encoding="utf-8", errors="replace"))
        if log.is_file()
        else None
    )
    text = render(run, args.gpu, _default_model(args.gaia_home))
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
    if run is not None and run.driver_failures:
        print(
            f"::warning::loom-serve logged {run.driver_failures} IREE driver "
            "failure(s); see the job summary and lemond.log (issue #10981)."
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
