# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Name the hardware and model an Agent UI Setup (Hardware) run really used.

A pass or fail of that lane says little without the configuration behind it:
two Strix Halo machines may have different memory settings and drivers, and
a run whose Loom backend never installed quietly tests the GGUF build instead
(issue #10981). Probe the running server before teardown, then combine those
readings with the run's own logs in the job summary.

- Lemonade's version and its view of the PC's memory (from ``lemond.log``);
- Windows driver and dedicated memory, alongside Lemonade's iGPU readings;
- the chat models Lemonade actually loaded, and the Loom runtime if any;
- the Loom runtime's IREE driver failures and the backend watchdog's resets.

Usage: python util/agent_ui_setup_hw_summary.py --gaia-home DIR [--gpu TEXT]...
"""

import argparse
import json
import math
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


def _gb(value) -> str:
    if type(value) not in (int, float) or value < 0 or not math.isfinite(value):
        return "not reported"
    return f"{value:g} GB"


def igpu_memory(info: dict) -> str:
    """Keep the reported numbers separate. Never infer the BIOS setting."""
    devices = info.get("devices") if isinstance(info, dict) else None
    readings = []
    if isinstance(devices, dict):
        for key in ("amd_gpu", "amd_igpu"):
            entries = devices.get(key)
            for gpu in entries if isinstance(entries, list) else [entries]:
                if not isinstance(gpu, dict) or gpu.get("available", True) is not True:
                    continue
                if key == "amd_gpu" and gpu.get("integrated") is not True:
                    continue
                readings.append(
                    f"VRAM {_gb(gpu.get('vram_gb'))}, "
                    f"virtual memory {_gb(gpu.get('virtual_mem_gb'))}"
                )
    return " / ".join(readings) or "no integrated AMD GPU reported"


def _probe_memory(home: Path) -> str:
    """Use only this job's existing server. Leave setup and teardown in charge."""
    from gaia.config import GaiaConfigError
    from gaia.home import runtime_home
    from gaia.llm.lemonade_client import (
        LemonadeAuthError,
        LemonadeClient,
        LemonadeClientError,
        LemonadeUnresponsiveError,
        running_embedded_lemonade_url,
    )

    try:
        if not os.environ.get("GAIA_HOME") or runtime_home() != home.resolve():
            return "setup home does not match"
        url = running_embedded_lemonade_url()
        if not url:
            return "server not running"
        client = LemonadeClient(base_url=url, verbose=False)
        # Keep the client's normal cold /system-info timeout. Never copy
        # exception text or response bodies into the workflow output.
        return igpu_memory(client.get_system_info())
    except GaiaConfigError:
        return "could not read setup configuration"
    except LemonadeAuthError:
        return "Lemonade rejected the request credentials"
    except LemonadeUnresponsiveError:
        return "Lemonade did not answer before the timeout"
    except LemonadeClientError as exc:
        if exc.http_status is not None:
            return f"Lemonade returned HTTP {exc.http_status}"
        return "could not read Lemonade system information"
    except (OSError, ValueError):
        return "could not read local setup state"


def render(
    run: Optional[LemonadeRun],
    gpu: List[str],
    default_model: Optional[str],
    memory: Optional[str] = None,
) -> str:
    rows = [
        ("GPU (Windows)", "; ".join(gpu) if gpu else "not reported"),
        ("AMD iGPU (Lemonade /system-info)", _cell(memory, "probe unavailable")),
    ]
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
        "--probe-memory",
        action="store_true",
        help="Record only the iGPU memory readings before setup stops Lemonade.",
    )
    parser.add_argument(
        "--gpu",
        action="append",
        default=[],
        help="One GPU fact, e.g. 'AMD Radeon 8060S, driver 32.0.x, 96 GB dedicated'",
    )
    args = parser.parse_args(argv)

    if args.probe_memory:
        reading = _probe_memory(args.gaia_home)
        print(f"Lemonade iGPU memory: {reading}")
        output = os.environ.get("GITHUB_OUTPUT")
        if output:
            with open(output, "a", encoding="utf-8") as fh:
                fh.write(f"igpu_memory={reading}\n")
        return 0

    log = args.gaia_home / "lemonade" / "lemond.log"
    run = (
        parse_lemond_log(log.read_text(encoding="utf-8", errors="replace"))
        if log.is_file()
        else None
    )
    # Even an unreadable config must leave the hardware evidence in the
    # summary. Propagate its original error after recording the readings.
    model = "config.json could not be read"
    try:
        model = _default_model(args.gaia_home)
    finally:
        text = render(run, args.gpu, model, os.environ.get("SETUP_IGPU_MEMORY"))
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
