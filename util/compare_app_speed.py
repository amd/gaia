# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Time what a person waits for in the app, on this build and on the last release.

Each build runs as the desktop app runs it (its own backend, daemon and gaiacpp, in an
empty home) against the same Lemonade on the same machine, one after the other. For
each model, at the size GAIA gives it on this PC, the script times: the app's start, the
first message after unloading the models, three one-word messages in a new chat, the pause
after a tool step, the pause after a large command result, and how fast a reply is
written. ``eval/ux_gates.json`` holds every limit: how much worse than the release a
number may be, and the most a person would put up with.

A number past its limit is measured again, up to twice, on both builds, and the best of
each is judged: a busy moment slows one run, a regression slows them all.

The job fails if either build has a missing measurement after retries. Exit 2
means data is missing. Exit 3 means a measured wait exceeded its limit, even if
another step was missing.

Needs a running Lemonade that GAIA started (its ``state.json``), the models downloaded,
and the GPU to itself::

    python util/compare_app_speed.py --new cpp/build/gaiacpp.exe \\
        --old release/gaiacpp-windows-x64.exe --old-src release/source \\
        --models Qwen4-35B-A3B-GGUF Qwen4-35B-A3B-Loom --out speed.json

``--sizes light balanced full`` times other sizes than the one GAIA picks. With no
``--old`` it only applies the fixed limits: use that to measure a baseline.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "src")]

from gaia.harness_modes import (  # noqa: E402
    MODES,
    chat_model_for,
    installed_ram_gb,
    resolve,
)
from gaia.run_modes import same_model  # noqa: E402
from tests.integration.harness_contract.world import World, sse_events  # noqa: E402
from util.ux_gates import UxGateFailure, gate  # noqa: E402

STATE = Path.home() / ".gaia" / "lemonade" / "state.json"
#: A cold load of the largest model, and its first read of the prompt.
TURN_TIMEOUT_S = 600
#: Between messages, as a person reads the answer. Background requests run in it.
READING_S = 4
#: What shows a person that the model has started: its thinking or its answer.
STARTED = ("thinking", "reasoning", "chunk")
COUNT = "Count from 1 to 150, one number per line. Write nothing else."
BIG_LOG_CHARS = 80_000
#: How many more times to measure a model before a number past its limit counts.
EXTRA_ROUNDS = 2
LAUNCH = "The launch code word is marigold."
EXIT_NOT_MEASURED = 2
EXIT_REGRESSED = 3
EXPECTED = {
    "app_start_s",
    "cold_reply_s",
    "one_word_turn_s",
    "tool_step_s",
    "large_result_s",
    "writing_speed",
    *(f"first_word_s/message-{n}" for n in (1, 2, 3)),
}

Numbers = Dict[str, float]


@dataclass
class Leg:
    """One build's numbers for one model at one size."""

    numbers: Numbers = field(default_factory=dict)
    #: Metric or step -> why it has no number.
    missing: Dict[str, str] = field(default_factory=dict)
    selected: Optional[str] = None


class App(World):
    """GAIA as the desktop app runs it, on a real Lemonade."""

    def __init__(self, root: Path, src: Path, gaiacpp: Path) -> None:
        super().__init__(root, src=src, source_agent=False)
        self.harness = "gaiacpp"
        self.gaiacpp = gaiacpp

    def env(self, **extra: str) -> Dict[str, str]:
        env = super().env(**extra)
        # The size GAIA picks for this PC, not the test suite's fixed one.
        env.pop("GAIA_HARNESS_RAM_GB", None)
        # Memory is on for people, and what it adds to a prompt can cost a re-read.
        env.pop("GAIA_MEMORY_DISABLED", None)
        return env

    def connect(self, state: Dict[str, Any]) -> None:
        """Record the running Lemonade as this home's own."""
        folder = self.gaia_home / "lemonade"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")
        (folder / "last_port.json").write_text(
            json.dumps({"port": state["port"]}), encoding="utf-8"
        )

    def new_chat(self) -> str:
        reply = self.api("POST", "/api/sessions", json={})
        reply.raise_for_status()
        session = reply.json()["id"]
        self.api(
            "PUT", f"/api/chat/permissions/{session}", json={"mode": "full_access"}
        ).raise_for_status()
        return session

    def send(self, session: str, text: str) -> List[Dict[str, Any]]:
        """One message; each event with ``at``, the seconds since it was sent."""
        body = {"session_id": session, "message": text, "stream": True}
        sent, events = time.monotonic(), []
        with self.api(
            "POST", "/api/chat/send", json=body, stream=True, timeout=TURN_TIMEOUT_S
        ) as reply:
            reply.raise_for_status()
            for event in sse_events(reply):
                events.append({**event, "at": time.monotonic() - sent})
        return events


def check_reply(
    events: List[Dict[str, Any]], model: str, word: Optional[str] = None
) -> None:
    """Confirm which model answered and what the user actually received."""
    last = events[-1] if events else {}
    if (
        last.get("type") != "done"
        or last.get("failed")
        or last.get("cancelled")
        or any(e.get("type") in ("agent_error", "error") for e in events)
    ):
        raise RuntimeError("turn failed, was cancelled or did not finish")
    stats = last.get("stats") or {}
    actual = stats.get("measured_model") or stats.get("model")
    if not isinstance(actual, str) or not same_model(model, actual):
        raise RuntimeError(f"expected {model}, measured {actual!r}")
    answer = (last.get("content") or "").strip()
    if word is not None:
        if answer.strip(" .!").casefold() != word:
            raise RuntimeError(f"expected a one-word reply of {word!r}")
    elif answer.split() != [str(n) for n in range(1, 151)]:
        raise RuntimeError("expected a count from 1 to 150")


def first_sign(events: List[Dict[str, Any]], after: float = 0) -> float:
    """Seconds until the model's first words after *after*."""
    for event in events:
        if (
            event["at"] > after
            and event["type"] in STARTED
            and event.get("content", "").strip()
        ):
            return event["at"] - after
    raise RuntimeError(f"the model wrote nothing after {after:.1f} s")


def after_tool(
    events: List[Dict[str, Any]], fixture: Path, command: Optional[str] = None
) -> float:
    """Time one verified read or command. Extra tools change the workload."""
    calls = [e for e in events if e["type"] == "tool_args"]
    results = [e for e in events if e["type"] == "tool_result"]
    if len(calls) != 1 or len(results) != 1:
        raise RuntimeError("expected exactly one tool call and result")
    call, result = calls[0], results[0]
    if (
        result.get("success") is not True
        or result.get("tool") != call.get("tool")
        or result["at"] < call["at"]
    ):
        raise RuntimeError("tool failed or did not match its call")
    args, data = call.get("args") or {}, result.get("data") or {}
    if not isinstance(args, dict) or not isinstance(data, dict):
        raise RuntimeError("missing tool arguments or result data")
    if command:
        output = data.get("stdout") or (result.get("command_output") or {}).get(
            "stdout"
        )
        if (
            call.get("tool") != "run_shell_command"
            or args.get("command") != command
            or data.get("exit_code") != 0
            or data.get("timed_out")
            or not isinstance(output, str)
            or output.splitlines() != fixture.read_text(encoding="utf-8").splitlines()
        ):
            raise RuntimeError("the command did not return the staged build log")
    else:
        requested = args.get("path") or args.get("file_path")
        if (
            call.get("tool") != "read_file"
            or not isinstance(requested, str)
            or (fixture.parent / requested).resolve() != fixture.resolve()
            or data.get("truncated")
            or (data.get("content") or "").strip() != LAUNCH
        ):
            raise RuntimeError("the file tool did not read the launch file")
    return first_sign(events, result["at"])


def writing_speed(events: List[Dict[str, Any]]) -> float:
    """Characters of the answer written each second, the first piece left out."""
    pieces = [e for e in events if e["type"] == "chunk" and e.get("content")]
    if len(pieces) < 20:
        raise RuntimeError(f"the reply came in {len(pieces)} pieces: too few to time")
    seconds = pieces[-1]["at"] - pieces[0]["at"]
    if seconds <= 0:
        raise RuntimeError("no time elapsed between streamed pieces")
    streamed = "".join(e["content"] for e in pieces)
    if streamed.split() != [str(n) for n in range(1, 151)]:
        raise RuntimeError("incomplete streamed count")
    return sum(len(e["content"]) for e in pieces[1:]) / seconds


def _unload(state: Dict[str, Any]) -> None:
    """Empty Lemonade, so each build loads the model with its own options."""
    reply = requests.post(
        f"http://127.0.0.1:{state['port']}/api/v1/unload",
        json={},
        headers={"Authorization": f"Bearer {state['api_key']}"},
        timeout=120,
    )
    if reply.status_code not in (200, 404):
        raise RuntimeError(f"Lemonade refused to unload: HTTP {reply.status_code}")


def _write_files(folder: Path) -> str:
    """The files the tool steps use; the command that prints the big one."""
    (folder / "launch.txt").write_text(LAUNCH + "\n", encoding="utf-8")
    lines, size = [], 0
    while size < BIG_LOG_CHARS:
        lines.append(f"{len(lines):05d} build step {len(lines) * 7919 % 9973} ok")
        size += len(lines[-1]) + 1
    (folder / "build.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    # Use the same command on Windows and Linux, including paths with spaces.
    program = folder / "show_log.py"
    program.write_text(
        "from pathlib import Path\n"
        "print(Path(__file__).with_name('build.log').read_text(encoding='utf-8'), end='')\n",
        encoding="utf-8",
    )
    return f'"{Path(sys.executable).as_posix()}" "{program.as_posix()}"'


def selected_model(model: str, size: Optional[str], saved: Optional[str]) -> str:
    """The backend may register this model without its vision projector at startup."""
    setup = resolve(size, {}, ram_gb=installed_ram_gb(), chat_model=model)
    if saved and (
        same_model(saved, model) or same_model(saved, chat_model_for(setup, model))
    ):
        return saved
    raise RuntimeError(f"requested {model} at {setup.mode}, backend selected {saved!r}")


def measure(app: App, state: Dict[str, Any], model: str, size: Optional[str]) -> Leg:
    leg = Leg()

    def step(name: str, take: Callable[[], Numbers]) -> None:
        try:
            leg.numbers.update(take())
        except (RuntimeError, requests.RequestException) as e:
            leg.missing[name] = (str(e) or repr(e)).splitlines()[0][:300]

    app.connect(state)
    app.configure(
        default_model=model,
        last_model=model,
        flagship_agent="gaiacpp",
        harness_mode=size,
    )
    app.mark_agent_installed()
    command = _write_files(app.work)
    _unload(state)

    began = time.monotonic()
    app.start_backend(working_dir=app.work)
    leg.numbers["app_start_s"] = time.monotonic() - began
    selected = selected_model(model, size, app.config().get("last_model"))
    leg.selected = selected

    def cold() -> Numbers:
        events = app.send(app.new_chat(), "Reply with only the word walrus")
        check_reply(events, selected, "walrus")
        return {"cold_reply_s": first_sign(events)}

    def chat() -> Numbers:
        session = app.new_chat()
        for n, word in enumerate(("otter", "lynx", "heron"), start=1):
            time.sleep(READING_S)
            events = app.send(session, f"Reply with only the word {word}")
            check_reply(events, selected, word)
            # A later failure must not erase a measured slow follow-up.
            leg.numbers[f"first_word_s/message-{n}"] = first_sign(events)
            if n == 2:
                leg.numbers["one_word_turn_s"] = events[-1]["at"]
        return {}

    def tool() -> Numbers:
        path = app.work / "launch.txt"
        ask = f"Read the file {path.as_posix()} using file_read. Reply with only the launch code word."
        events = app.send(app.new_chat(), ask)
        check_reply(events, selected, "marigold")
        return {"tool_step_s": after_tool(events, path)}

    def large() -> Numbers:
        ask = f"Run this command, then say done: {command}"
        events = app.send(app.new_chat(), ask)
        check_reply(events, selected, "done")
        return {"large_result_s": after_tool(events, app.work / "build.log", command)}

    def write() -> Numbers:
        events = app.send(app.new_chat(), COUNT)
        check_reply(events, selected)
        return {"writing_speed": writing_speed(events)}

    step("cold_reply_s", cold)
    step("first_word_s", chat)
    step("tool_step_s", tool)
    step("large_result_s", large)
    step("writing_speed", write)
    return leg


def different_models(new: Leg, old: Leg) -> bool:
    return bool(
        old.selected and new.selected and not same_model(old.selected, new.selected)
    )


def judge(case: str, new: Leg, old: Optional[Leg]) -> List[str]:
    """Every gate *new* fails, as the messages to print."""
    failures = []
    if old and different_models(new, old):
        old = None  # Still check fixed ceilings. Comparing unlike builds would be misleading.
    for name, value in new.numbers.items():
        metric, _, part = name.partition("/")
        before = old.numbers.get(name) if old else None
        try:
            gate(metric).check_release(f"{case}/{part}".rstrip("/"), value, before)
        except UxGateFailure as e:
            failures.append(str(e))
    return failures


def gaps(case: str, legs: Dict[str, Leg]) -> List[str]:
    """Check the full list even when the same step failed on both builds."""
    problems = []
    if "old" in legs and different_models(legs["new"], legs["old"]):
        problems.append(
            f"{case} used different models: {legs['old'].selected} and {legs['new'].selected}"
        )
    for build, leg in legs.items():
        missing = sorted(EXPECTED - leg.numbers.keys())
        if missing:
            reasons = "; ".join(f"{step}: {why}" for step, why in leg.missing.items())
            problems.append(
                f"{case} ({build}) missing {', '.join(missing)}. {reasons}".rstrip()
            )
    return problems


def size_for(model: str, size: Optional[str]) -> str:
    """The size *model* runs at here: the one asked for, or GAIA's own pick."""
    return resolve(size, {}, ram_gb=installed_ram_gb(), chat_model=model).mode


def best(legs: List[Leg]) -> Leg:
    """The best of several runs. A step any run could time is measured."""
    out = Leg(selected=next((leg.selected for leg in legs if leg.selected), None))
    if any(different_models(out, leg) for leg in legs):
        return Leg(missing={"model": "different models answered between runs"})
    for name in {n for leg in legs for n in leg.numbers}:
        values = []
        metric = gate(name.partition("/")[0])
        for leg in legs:
            if name in leg.numbers:
                try:
                    metric.validate(name, leg.numbers[name])
                except UxGateFailure as exc:
                    out.missing[name] = str(exc)
                else:
                    values.append(leg.numbers[name])
        if not values:
            continue
        out.missing.pop(name, None)
        out.numbers[name] = max(values) if name == "writing_speed" else min(values)
    timed = set(out.numbers)
    if all(f"first_word_s/message-{n}" in timed for n in (1, 2, 3)):
        timed.add("first_word_s")
    for leg in legs:
        out.missing.update({k: v for k, v in leg.missing.items() if k not in timed})
    return out


def _run_once(
    root: Path,
    build: Tuple[Path, Path],
    state: Dict[str, Any],
    model: str,
    size: Optional[str],
) -> Leg:
    app = App(root / uuid.uuid4().hex[:8], *build)
    try:
        leg = measure(app, state, model, size)
    except (RuntimeError, AssertionError, OSError) as e:
        traceback.print_exc()
        leg = Leg(missing={"everything": (str(e) or repr(e)).splitlines()[0][:300]})
    finally:
        app.stop()
    if leg.missing:
        print(app.describe(), file=sys.stderr)
    return leg


def table(results: Dict[str, Dict[str, Leg]]) -> str:
    lines = [
        "| Model and size | What | Last release | This build |",
        "|---|---|--:|--:|",
    ]
    for case, legs in results.items():
        old, new = legs.get("old", Leg()), legs["new"]
        lines.append(
            f"| {case} | Selected model | {old.selected or '-'} | {new.selected or '-'} |"
        )
        for name in sorted({*old.numbers, *new.numbers}):
            cells = [
                f"{leg.numbers[name]:.2f}" if name in leg.numbers else "NOT MEASURED"
                for leg in (old, new)
            ]
            lines.append(f"| {case} | {name} | {' | '.join(cells)} |")
        for build, leg in legs.items():
            for name, why in leg.missing.items():
                lines.append(f"| {case} | {name} | NOT MEASURED ({build}) | {why} |")
    return "\n".join(lines)


def _commit() -> str:
    done = subprocess.run(
        ["git", "rev-parse", "--short=10", "HEAD"],
        cwd=REPO,
        timeout=30,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() or "unknown: not a git checkout"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--new", type=Path, required=True, help="this build's gaiacpp")
    parser.add_argument("--old", type=Path, help="the last release's gaiacpp")
    parser.add_argument("--old-src", type=Path, help="the last release's source tree")
    parser.add_argument("--models", nargs="+", required=True)
    parser.add_argument(
        "--sizes", nargs="+", choices=MODES, help="default: GAIA's own pick"
    )
    parser.add_argument("--runs", type=int, default=1, help="the best is judged")
    parser.add_argument("--state", type=Path, default=STATE, help="Lemonade's record")
    parser.add_argument("--out", type=Path, help="write every number here as JSON")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least one")
    if (args.old is None) != (args.old_src is None):
        parser.error("--old and --old-src go together: the release's app is both.")
    for path in filter(None, (args.new, args.old, args.old_src, args.state)):
        if not path.exists():
            parser.error(f"{path} doesn't exist.")
    state = json.loads(args.state.read_text(encoding="utf-8"))
    builds = {"new": (REPO, args.new.resolve())}
    if args.old:
        builds["old"] = (args.old_src.resolve(), args.old.resolve())

    results: Dict[str, Dict[str, Leg]] = {}
    failures: List[str] = []
    incomplete: List[str] = []
    with tempfile.TemporaryDirectory(
        prefix="gaia-app-speed-",
        dir=os.environ.get("RUNNER_TEMP"),
        ignore_cleanup_errors=True,
    ) as root:
        for model in args.models:
            for size in args.sizes or [None]:
                case = f"{model}/{size_for(model, size)}"
                legs: Dict[str, List[Leg]] = {build: [] for build in builds}
                failed: List[str] = []
                missing: List[str] = []
                for run in range(args.runs + EXTRA_ROUNDS):
                    if run >= args.runs and not (failed or missing):
                        break
                    # The release first, then this build, then the other way round.
                    for build in list(builds) if run % 2 else list(reversed(builds)):
                        leg = _run_once(Path(root), builds[build], state, model, size)
                        legs[build].append(leg)
                        print(f"{case} {build}: {leg}", flush=True)
                    results[case] = {b: best(runs) for b, runs in legs.items()}
                    new = results[case]["new"]
                    failed = judge(case, new, results[case].get("old"))
                    missing = gaps(case, results[case])
                failures += failed
                incomplete += missing

    report = table(results)
    print(report)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "build": _commit(),
            "date": datetime.date.today().isoformat(),
            "machine": (
                f"{platform.processor() or platform.machine()}, {ram:.1f} GB"
                if (ram := installed_ram_gb()) is not None
                else f"{platform.machine()}, unknown RAM"
            ),
            "run": os.environ.get("GITHUB_RUN_ID", "local"),
            "results": {
                case: {b: vars(leg) for b, leg in legs.items()}
                for case, legs in results.items()
            },
            "failures": failures,
            "not_measured": incomplete,
        }
        args.out.write_text(json.dumps(record, indent=2), encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("## How long the app makes a person wait\n\n" + report + "\n\n")
            fh.writelines(f"- {f.splitlines()[0]}\n" for f in failures)
            fh.writelines(f"- NOT MEASURED: {why}\n" for why in incomplete)
    for why in incomplete:
        print(f"NOT MEASURED: {why}", file=sys.stderr)
    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    if failures:
        return EXIT_REGRESSED
    return EXIT_NOT_MEASURED if incomplete else 0


if __name__ == "__main__":
    sys.exit(main())
