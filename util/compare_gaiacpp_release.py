# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Compare this build's gaiacpp with the last release's, model by model, on this machine.

For each model, both programs answer the same short question from a cold prompt
cache and then write a longer reply. Lemonade's ``/stats`` gives the time to first
token and the decode speed of each, and gaiacpp's JSON result the prompt size.
Both programs run on the same box in the same minutes, alternating, so the gates
are ratios against the release and need no committed seconds that go stale when
the hardware changes.

It fails when, on any model, this build:

* sends a bigger first-turn prompt than the release by more than ``--max-prompt-growth``;
* takes longer to its first token by more than ``--max-ttft-growth``; or
* decodes slower by more than ``--max-tps-drop``.

Exit codes: 0 every model measured and within the margins, 3 a regression, 2 a model
that could not be measured. Any other code is a crash, which measured nothing either.

Needs a running Lemonade with the models downloaded, and the GPU to itself.

Usage::

    python util/compare_gaiacpp_release.py --new cpp/build/gaiacpp.exe \\
        --old release/gaiacpp-windows-x64.exe \\
        --models Gemma-4-E4B-it-GGUF Qwen4-35B-A3B-GGUF --out first_token.json
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

FIRST_TURN_PROMPT = "Reply with just the word: hi"
DECODE_PROMPT = "Count from 1 to 150, one number per line. Write nothing else."
#: One run of one program, model load included.
RUN_TIMEOUT_SECONDS = 900
#: A first turn that read more than this share of its prompt from the cache was not cold.
MAX_COLD_CACHE_SHARE = 0.1
#: Below this the first-token time is noise, so the ratio gate gets this much slack.
TTFT_SLACK_SECONDS = 0.5

EXIT_NOT_MEASURED = 2
#: Not 1, which is also what Python exits with when this script crashes.
EXIT_REGRESSED = 3

Runs = List[Dict[str, Any]]
Results = Dict[str, Dict[str, Runs]]


def base_url(url: Optional[str]) -> str:
    base = (url or os.environ.get("LEMONADE_BASE_URL") or "").rstrip("/")
    if not base:
        raise SystemExit(
            "No Lemonade to measure against: pass --base-url or set LEMONADE_BASE_URL "
            "(for example http://127.0.0.1:13305/api/v1)."
        )
    return base if base.endswith("/api/v1") else base + "/api/v1"


def _request(
    base: str, method: str, path: str, body: Optional[dict] = None
) -> Dict[str, Any]:
    headers = {"Content-Type": "application/json"}
    key = os.environ.get("LEMONADE_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=300) as response:
        text = response.read().decode() or "{}"
    return json.loads(text)


def parse_result(
    stdout: str, binary: str, model: str, returncode: int, stderr: str
) -> Dict[str, Any]:
    """gaiacpp's ``--output-format json`` result: the first line that is a JSON object."""
    for line in stdout.splitlines():
        if line.startswith("{"):
            result = json.loads(line)
            if result.get("is_error"):
                raise RuntimeError(
                    f"{binary} on {model} answered with an error: {result.get('result')!r}"
                )
            return result
    raise RuntimeError(
        f"{binary} on {model} printed no JSON result (exit {returncode}). Last of its stderr:\n{stderr[-1500:]}"
    )


def _run(base: str, binary: str, model: str, prompt: str, home: str) -> Dict[str, Any]:
    env = dict(os.environ)
    # A scratch home: no memories, skills or chats of the runner's reach the prompt.
    env.update(
        {"HOME": home, "USERPROFILE": home, "GAIA_HOME": str(Path(home) / ".gaia")}
    )
    # GAIA's env.ps1 sets this marker, which makes gaiacpp ignore LEMONADE_BASE_URL and
    # look for the server under GAIA_HOME; the scratch home has none.
    env.pop("GAIA_LEMONADE_EMBEDDED", None)
    env["LEMONADE_BASE_URL"] = base
    proc = subprocess.run(
        [binary, "-p", prompt, "-m", model, "--output-format", "json"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=RUN_TIMEOUT_SECONDS,
        check=False,
    )
    return parse_result(proc.stdout, binary, model, proc.returncode, proc.stderr)


def cold_numbers(
    model: str, first: Dict[str, Any], cold: Dict[str, Any], decode: Dict[str, Any]
) -> Dict[str, Any]:
    """One measurement from a first-turn result and the two ``/stats`` reads after it."""
    prompt_tokens = int(first.get("input_tokens") or cold.get("prompt_tokens") or 0)
    if not prompt_tokens:
        raise RuntimeError(
            f"{model}: neither gaiacpp nor Lemonade reported a prompt size for the first turn."
        )
    cached = int(cold.get("cache_tokens") or 0)
    if cached > prompt_tokens * MAX_COLD_CACHE_SHARE:
        raise RuntimeError(
            f"{model}: the first turn read {cached} of {prompt_tokens} tokens from the cache after an unload, "
            "so its time to first token is not a cold one. Is another program using this Lemonade?"
        )
    ttft = float(cold.get("time_to_first_token") or 0.0)
    tps = float(decode.get("tokens_per_second") or 0.0)
    if ttft <= 0 or tps <= 0:
        raise RuntimeError(
            f"{model}: Lemonade's /stats gave no timing (first token {ttft}, tokens/s {tps}). "
            "Its backend may not report them (Loom doesn't); compare on a llama.cpp (GGUF) model."
        )
    return {"prompt_tokens": prompt_tokens, "ttft_s": ttft, "tps": tps}


def unload(base: str, model: str) -> None:
    """Drop ``model`` and every prompt it cached. Lemonade answers 404 when it is not loaded."""
    try:
        _request(base, "POST", "/unload", {"model_name": model})
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise RuntimeError(
                f"Lemonade refused to unload {model}: HTTP {e.code}"
            ) from e


def measure(base: str, binary: str, model: str, home: str) -> Dict[str, Any]:
    """One cold first turn and one decode run of ``binary`` on ``model``."""
    # Unloading drops every cached prompt; /stats never counts the reload.
    # /stats holds only a run's last request, so both prompts must answer in one model call;
    # a second call reads warm, and cold_numbers refuses it.
    unload(base, model)
    first = _run(base, binary, model, FIRST_TURN_PROMPT, home)
    cold = _request(base, "GET", "/stats")
    _run(base, binary, model, DECODE_PROMPT, home)
    decode = _request(base, "GET", "/stats")
    return cold_numbers(model, first, cold, decode)


def _median(runs: Runs, key: str) -> float:
    return statistics.median(r[key] for r in runs)


def judge(
    results: Results,
    max_prompt_growth: float,
    max_ttft_growth: float,
    max_tps_drop: float,
) -> List[str]:
    """Every gate this build fails, one line each. ``results[model]["old"|"new"]`` holds its runs."""
    failures = []
    for model, legs in results.items():
        old, new = legs["old"], legs["new"]
        p_old, p_new = _median(old, "prompt_tokens"), _median(new, "prompt_tokens")
        if p_new > p_old * (1 + max_prompt_growth):
            failures.append(
                f"{model}: the first-turn prompt grew from {p_old:.0f} to {p_new:.0f} tokens "
                f"(+{p_new / p_old - 1:.0%}), past the {max_prompt_growth:.0%} allowed."
            )
        t_old, t_new = _median(old, "ttft_s"), _median(new, "ttft_s")
        if t_new > t_old * (1 + max_ttft_growth) + TTFT_SLACK_SECONDS:
            failures.append(
                f"{model}: time to first token rose from {t_old:.2f} s to {t_new:.2f} s, "
                f"past the {max_ttft_growth:.0%} allowed."
            )
        s_old, s_new = _median(old, "tps"), _median(new, "tps")
        if s_new < s_old * (1 - max_tps_drop):
            failures.append(
                f"{model}: decoding fell from {s_old:.1f} to {s_new:.1f} tokens a second, "
                f"past the {max_tps_drop:.0%} drop allowed."
            )
    return failures


def table(results: Results) -> str:
    lines = [
        "| Model | Prompt tokens (release → this build) | First token, s | Tokens/s |",
        "|---|---|---|---|",
    ]
    for model, legs in results.items():
        old, new = legs["old"], legs["new"]
        lines.append(
            f"| {model} | {_median(old, 'prompt_tokens'):.0f} → {_median(new, 'prompt_tokens'):.0f} "
            f"| {_median(old, 'ttft_s'):.2f} → {_median(new, 'ttft_s'):.2f} "
            f"| {_median(old, 'tps'):.1f} → {_median(new, 'tps'):.1f} |"
        )
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--new", required=True, help="This build's gaiacpp")
    parser.add_argument("--old", required=True, help="The last release's gaiacpp")
    parser.add_argument(
        "--models",
        nargs="+",
        required=True,
        help="Models to measure, each already downloaded",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=2,
        help="Runs of each program per model; the median is judged",
    )
    parser.add_argument(
        "--base-url", help="Lemonade's API (default: LEMONADE_BASE_URL)"
    )
    parser.add_argument("--max-prompt-growth", type=float, default=0.05)
    parser.add_argument("--max-ttft-growth", type=float, default=0.20)
    parser.add_argument("--max-tps-drop", type=float, default=0.10)
    parser.add_argument(
        "--out", type=Path, help="Write every run and the verdict here as JSON"
    )
    args = parser.parse_args(argv)

    for label, path in (("--new", args.new), ("--old", args.old)):
        if not Path(path).is_file():
            print(
                f"{label} {path} is not a file. Build gaiacpp, or download the release's, first.",
                file=sys.stderr,
            )
            return EXIT_NOT_MEASURED
    base = base_url(args.base_url)
    results: Results = {}
    not_measured: List[str] = []
    with tempfile.TemporaryDirectory(prefix="gaiacpp-release-compare-") as home:
        for model in args.models:
            legs: Dict[str, Runs] = {"old": [], "new": []}
            try:
                for run in range(args.runs):
                    # Alternate which program goes first, so neither always meets a warmer GPU.
                    order = ("old", "new") if run % 2 == 0 else ("new", "old")
                    for leg in order:
                        binary = args.old if leg == "old" else args.new
                        legs[leg].append(measure(base, binary, model, home))
                        print(
                            f"{model} {leg} run {run + 1}: {legs[leg][-1]}", flush=True
                        )
            # What a run raises: RuntimeError, a timeout, no connection (OSError), bad JSON (ValueError).
            except (RuntimeError, subprocess.TimeoutExpired, OSError, ValueError) as e:
                not_measured.append(f"{model}: {e}")
                continue
            results[model] = legs

    failures = judge(
        results, args.max_prompt_growth, args.max_ttft_growth, args.max_tps_drop
    )
    print(table(results))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(
                {
                    "results": results,
                    "failures": failures,
                    "not_measured": not_measured,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(
                "## gaiacpp against the last release\n\n" + table(results) + "\n\n"
            )
            lines = [f"- {f}" for f in failures]
            lines += [f"- Not measured: {n}" for n in not_measured]
            fh.write("\n".join(lines) or "No regressions past the allowed margins.")
            fh.write("\n")
    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    for reason in not_measured:
        print(f"NOT MEASURED: {reason}", file=sys.stderr)
    if failures:
        return EXIT_REGRESSED
    return EXIT_NOT_MEASURED if not_measured else 0


if __name__ == "__main__":
    sys.exit(main())
