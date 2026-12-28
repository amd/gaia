# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Compare this build's gaiacpp with the last release's, model by model, on this machine.

For each model, both programs answer the same short question from a cold prompt
cache and then write a longer reply four times. The first turn is measured by its
first model call. Decode speed uses the longest reply of each subsequent turn.
Both programs run on the same box in the same minutes, alternating, so the gates
are ratios against the release and need no committed seconds that go stale when
the hardware changes.

When any decode speed differs from its build's median by more than the allowed
drop, both builds are measured again, up to ``--max-runs``. If more than a tenth of either
build's replies are still that far from its median, the speed is reported as
not measured. An unusable timing also fails the job. The JSON keeps completed
runs of an interrupted comparison in partial_runs for diagnosis only.

It fails when, on any model, this build:

* sends a bigger first-turn prompt than the release by more than ``--max-prompt-growth``;
* takes longer to its first token by more than ``--max-ttft-growth``; or
* decodes slower by ``--max-tps-drop`` or more.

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
import math
import os
import statistics
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

FIRST_TURN_PROMPT = "Reply with just the word: hi"
DECODE_PROMPT = "Count from 1 to 150, one number per line. Write nothing else."
#: One run of one program, model load included.
RUN_TIMEOUT_SECONDS = 900
#: A first turn that read more than this share of its prompt from the cache was not cold.
MAX_COLD_CACHE_SHARE = 0.1
#: Below this the first-token time is noise, so the ratio gate gets this much slack.
TTFT_SLACK_SECONDS = 0.5
#: Decode replies per load: enough that a slowdown in a third of the replies shows up.
DECODES_PER_RUN = 4
#: A build's speed is steady when at most this share of its replies is far from its median.
MAX_ODD_SHARE = 0.1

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


def parse_calls(
    stdout: str, binary: str, model: str, returncode: int, stderr: str
) -> Runs:
    """The model calls of one gaiacpp ``--output-format stream-json`` run, in order."""
    lines = [json.loads(x) for x in stdout.splitlines() if x.startswith("{")]
    result = next((x for x in lines if x.get("type") == "result"), None)
    if result is None:
        raise RuntimeError(
            f"{binary} on {model} printed no JSON result (exit {returncode}). Last of its stderr:\n{stderr[-1500:]}"
        )
    calls = [x for x in lines if x.get("kind") == "llm"]
    if result.get("is_error"):
        problem = (
            f"{binary} on {model} answered with an error: {result.get('result')!r}"
        )
        if not any(x.get("output_tokens") for x in calls):
            raise RuntimeError(problem)
        # A small model's wrong answer still took the time it took.
        print(f"{problem}; its timing still counts.", flush=True)
    if not calls:
        raise RuntimeError(f"{binary} on {model} reported no model call.")
    return calls


def _run(base: str, binary: str, model: str, prompt: str, home: str) -> Runs:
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
        [binary, "-p", prompt, "-m", model, "--output-format", "stream-json"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=RUN_TIMEOUT_SECONDS,
        check=False,
    )
    return parse_calls(proc.stdout, binary, model, proc.returncode, proc.stderr)


def decode_speed(model: str, calls: Runs) -> float:
    """Tokens a second of a turn's longest reply."""
    longest = max(calls, key=lambda c: c.get("output_tokens") or 0)
    ttft = float(longest.get("ttft_s") or 0.0)
    seconds = float(longest.get("wall_s") or 0.0) - ttft
    tokens = int(longest.get("output_tokens") or 0)
    speed = tokens / seconds if seconds > 0 else 0.0
    if not (0 < ttft < math.inf and 0 < speed < math.inf):
        raise RuntimeError(
            f"{model}: gaiacpp gave no decode timing ({tokens} tokens in {seconds:.2f} s). "
            "It times streamed replies only."
        )
    return speed


def cold_numbers(model: str, first: Runs, decodes: Iterable[Runs]) -> Dict[str, Any]:
    """One measurement from the model calls of a cold first turn and of each decode turn."""
    call = first[0]
    prompt_tokens = int(call.get("input_tokens") or 0)
    if not prompt_tokens:
        raise RuntimeError(
            f"{model}: gaiacpp reported no prompt size for the first turn."
        )
    cached = int(call.get("cached_tokens") or 0)
    if cached > prompt_tokens * MAX_COLD_CACHE_SHARE:
        raise RuntimeError(
            f"{model}: the first call read {cached} of {prompt_tokens} tokens from the cache after an unload "
            f"({call.get('llm_retries', 0)} retries), so its time to first token is not a cold one. "
            "Is another program using this Lemonade?"
        )
    ttft = float(call.get("ttft_s") or 0.0)
    if not 0 < ttft < math.inf:
        raise RuntimeError(
            f"{model}: gaiacpp gave no first-token timing. It times streamed replies only."
        )
    return {
        "prompt_tokens": prompt_tokens,
        "ttft_s": ttft,
        # Round only for display. Rounding here can hide a drop of exactly 10%.
        "tps": [decode_speed(model, calls) for calls in decodes],
    }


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
    """One cold first turn and the decode turns of ``binary`` on ``model``."""
    # Unloading drops every cached prompt; gaiacpp loads the model before it starts timing.
    unload(base, model)
    first = _run(base, binary, model, FIRST_TURN_PROMPT, home)
    if len(first) > 1:
        print(
            f"{model}: the first turn took {len(first)} model calls; measuring the first. "
            f"All of them: {json.dumps(first)}",
            flush=True,
        )
    # Validate the first turn and each reply before spending time on the next.
    decodes = (
        _run(base, binary, model, DECODE_PROMPT, home) for _ in range(DECODES_PER_RUN)
    )
    return cold_numbers(model, first, decodes)


def _median(runs: Runs, key: str) -> float:
    return statistics.median(r[key] for r in runs)


def _speeds(runs: Runs) -> List[float]:
    return [tps for run in runs for tps in run["tps"]]


def odd_share(runs: Runs, margin: float) -> float:
    """The share of replies whose speed is further than ``margin`` from the build's median."""
    speeds = _speeds(runs)
    middle = statistics.median(speeds)
    # A reply exactly at the margin is allowed, even with floating-point noise.
    limit = margin * middle + 1e-9
    return sum(abs(s - middle) > limit for s in speeds) / len(speeds)


def unstable(results: Results, max_tps_drop: float) -> Dict[str, str]:
    """The models whose decode speed can't be judged, each with the numbers that say so."""
    reasons = {}
    for model, legs in results.items():
        if any(odd_share(runs, max_tps_drop) > MAX_ODD_SHARE for runs in legs.values()):
            shown = "; ".join(
                f"{label} {' '.join(f'{s:.1f}' for s in _speeds(legs[leg]))} "
                f"(median {statistics.median(_speeds(legs[leg])):.1f})"
                for leg, label in (("old", "release"), ("new", "this build"))
            )
            reasons[model] = f"decode speed is unstable, tokens a second: {shown}"
    return reasons


def compare_model(
    model: str,
    measure_leg: Callable[[str], Dict[str, Any]],
    runs: int,
    max_runs: int,
    max_tps_drop: float,
    *,
    completed: Optional[Dict[str, Runs]] = None,
) -> Dict[str, Runs]:
    """Measure both builds ``runs`` times, or ``max_runs`` when either one's speeds disagree."""
    # Keep finished runs available to the caller even if a later one fails.
    legs = completed if completed is not None else {}
    legs.update(old=[], new=[])
    for run in range(max(runs, max_runs)):
        if run == runs:
            if not any(odd_share(r, max_tps_drop) for r in legs.values()):
                break
            print(
                f"{model}: decode speeds disagree, so both builds are measured {max_runs} times.",
                flush=True,
            )
        # Alternate which program goes first, so neither always meets a warmer GPU.
        for leg in ("old", "new") if run % 2 == 0 else ("new", "old"):
            legs[leg].append(measure_leg(leg))
            print(f"{model} {leg} run {run + 1}: {legs[leg][-1]}", flush=True)
    return legs


def judge(
    results: Results,
    max_prompt_growth: float,
    max_ttft_growth: float,
    max_tps_drop: float,
) -> List[str]:
    """Every gate this build fails, one line each. ``results[model]["old"|"new"]`` holds its runs."""
    failures = []
    no_speed = unstable(results, max_tps_drop)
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
        s_old, s_new = (statistics.median(_speeds(r)) for r in (old, new))
        # The tiny allowance keeps a drop of exactly the limit from passing on rounding.
        if model not in no_speed and s_new <= s_old * (1 - max_tps_drop) + 1e-9:
            failures.append(
                f"{model}: decoding fell from {s_old:.1f} to {s_new:.1f} tokens a second, "
                f"at or past the {max_tps_drop:.0%} limit."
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
            f"| {statistics.median(_speeds(old)):.1f} → {statistics.median(_speeds(new)):.1f} |"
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
        "--max-runs",
        type=int,
        default=5,
        help="Runs of each program when the decode speeds disagree",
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
    binaries = {"old": args.old, "new": args.new}
    results: Results = {}
    partial_runs: Results = {}
    not_measured: List[str] = []
    with tempfile.TemporaryDirectory(prefix="gaiacpp-release-compare-") as home:
        for model in args.models:
            completed: Dict[str, Runs] = {}
            try:
                results[model] = compare_model(
                    model,
                    lambda leg, model=model: measure(base, binaries[leg], model, home),
                    args.runs,
                    args.max_runs,
                    args.max_tps_drop,
                    completed=completed,
                )
            # What a run raises: RuntimeError, a timeout, no connection (OSError), bad JSON (ValueError).
            except (RuntimeError, subprocess.TimeoutExpired, OSError, ValueError) as e:
                if any(completed.values()):
                    partial_runs[model] = completed
                reason = str(e).removeprefix(f"{model}: ")
                not_measured.append(f"{model}: {reason}")

    for model, reason in unstable(results, args.max_tps_drop).items():
        not_measured.append(f"{model}: {reason}")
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
                    "partial_runs": partial_runs,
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
