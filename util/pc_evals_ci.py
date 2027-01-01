#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The steps of ``.github/workflows/eval_pc_evals.yml``, the AI PC evals run for each release.

ai-pc-evals keeps its answers secret and this repository's logs and artifacts
are public. So the agent runs before any passphrase is on the machine, grading
output stays in a file the job deletes, and ``check`` refuses to upload
anything but the one results file.

- ``unlock``: the passphrase opens the pinned benchmark's answers (in memory).
- ``run``: gaiacpp on each suite of the set, ungraded, with no credentials.
- ``grade``: grade the recorded suites and write their answer-free scoreboards.
- ``report``: ``benchmark-ai-pc-evals.json`` and the job summary.
- ``check``: the upload folder holds only that file.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import benchmark_results as results  # noqa: E402
import benchmark_setup as setup  # noqa: E402

HARNESS = "gaiacpp"
#: A full release measures every model GAIA picks by itself, each on its own PC.
#: Candidates come several a day, so they measure the main one.
MODELS = {
    "rc": ("Qwen4-35B-A3B-GGUF",),
    "final": ("Qwen4-35B-A3B-GGUF", "Gemma-4-E4B-it-GGUF", "Qwen3.5-2B-GGUF"),
}
#: What gaiacpp's benchmark adapter does not offer, so these tasks can't be measured.
UNSUPPORTED_NEEDS = frozenset({"web", "connectors", "multimodal"})
#: Warm-ups check the setup; the benchmark's own totals leave them out too.
WARM_UP = "verify-"
#: Longest last, so a run that hits its time limit has measured the rest.
SETS = {
    "small": ("everyday",),
    "full": ("everyday", "developer", "portable", "knowledgework"),
}
MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
#: The flags the pinned benchmark's gaiacpp adapter passes.
FLAGS = ["--no-memory", "--no-skills", "--no-web"]
SECRET_ENVS = (
    "KW_ANSWERS_PASSPHRASE",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN_SECONDARY",
    "ANTHROPIC_API_KEY",
)


class CIError(RuntimeError):
    """A step cannot go on; the message says what to do."""


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CIError(f"Cannot read {path}: {e}") from e


def unlock(bench: Path, passphrase: str) -> None:
    """Decrypt the answers in memory and drop them: a wrong passphrase fails now, not after hours of agent time."""
    if not passphrase:
        raise CIError(
            "KW_ANSWERS_PASSPHRASE is empty. Set the repository secret AI_PC_EVALS_ANSWERS_PASSPHRASE to the "
            "ai-pc-evals answers passphrase (its maintainers have it)."
        )
    sys.path.insert(0, str(bench / "tools"))
    import keys  # pylint: disable=import-error,import-outside-toplevel

    blob = (bench / "secrets" / "answers.enc").read_bytes().replace(b"\r\n", b"\n")
    try:
        keys.unseal(blob, passphrase)
    except keys.KeysError:
        # Not chained: the original could describe what it opened.
        raise CIError(
            "The passphrase does not open the pinned benchmark's answers. Update the repository secret "
            "AI_PC_EVALS_ANSWERS_PASSPHRASE; it can change with a benchmark release."
        ) from None
    print("The passphrase opens the answers.")


def suite_tasks(bench: Path, suite: str) -> dict[str, set[str]]:
    """The suite's task ids and what each needs, warm-ups left out."""
    data = _read(bench / "knowledgework" / "tasks.public.json")
    if suite not in data["suites"]:
        raise CIError(
            f"The pinned benchmark has no suite {suite!r}. Update SETS in util/pc_evals_ci.py with the pin."
        )
    needs = {t["id"]: set(t.get("needs") or []) for t in data["tasks"]}
    return {i: needs[i] for i in data["suites"][suite] if not i.startswith(WARM_UP)}


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- run and grade ------------------------------------------------------------


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                check=False,
                capture_output=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired as e:
            raise CIError(
                f"taskkill did not stop process {proc.pid} within 60 s, so it may still be running. "
                "Restart the runner before the next run."
            ) from e
    else:
        proc.kill()
    proc.wait()


def _call(cmd: list[str], bench: Path, timeout: float, log: Path | None = None) -> int:
    """Exit code of *cmd*, or -1 when it ran out of time. With *log*, its output goes there only."""
    # Through GITHUB_ENV or GITHUB_PATH the agent could change the steps that hold the passphrase.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("GITHUB_", "ACTIONS_"))
    }
    env["PYTHONUTF8"] = "1"
    out = open(log, "a", encoding="utf-8") if log else None
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=bench,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT if out else None,
        )
        try:
            return proc.wait(timeout=max(timeout, 1))
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            return -1
    finally:
        if out:
            out.close()


def run_suites(
    *,
    bench: Path,
    python: str,
    work: Path,
    model: str,
    which: str,
    minutes: float,
    call: Callable[..., int] = _call,
    clock: Callable[[], float] = time.monotonic,
) -> list[str]:
    """gaiacpp on every suite, ungraded. Returns the problems; one bad suite never stops the next."""
    present = [n for n in SECRET_ENVS if os.environ.get(n)]
    if present:
        raise CIError(
            f"{', '.join(present)} is set, and the agent runs shell commands. Keep it out of this step."
        )
    if not MODEL.match(model):
        raise CIError(
            f"model: {model!r} is not a Lemonade model id such as Qwen4-35B-A3B-GGUF."
        )
    end, problems = clock() + minutes * 60, []
    times = {"started_at": _now()}
    for suite in SETS[which]:
        left = end - clock()
        if left <= 0:
            problems.append(f"{suite} did not start: the {minutes:g} minutes ran out")
            continue
        cmd = [python, "tools/run_eval.py", "--agent", HARNESS, "--model", model]
        cmd += ["--suite", suite, "--out", str(work / "runs" / suite), "--no-grade"]
        # GPU memory, the context window and the server's settings, per task.
        cmd += ["--telemetry"]
        print(f"=== {suite}", flush=True)
        code = call(cmd, bench, left)
        if code == -1:
            problems.append(f"{suite} was stopped at the {minutes:g} minute limit")
        elif code:
            problems.append(f"{suite} exited {code}")
    times["finished_at"] = _now()
    sampling = work / "sampling.json"
    found = setup.collect(
        os.environ["LEMONADE_BASE_URL"],
        os.environ["LEMONADE_API_KEY"],
        model,
        _read(sampling) if sampling.is_file() else {},
    )
    (work / "setup.json").write_text(json.dumps(found), encoding="utf-8")
    (work / "times.json").write_text(json.dumps(times), encoding="utf-8")
    return problems


def grade_runs(
    *,
    bench: Path,
    python: str,
    work: Path,
    judge_model: str,
    minutes: float,
    call: Callable[..., int] = _call,
    clock: Callable[[], float] = time.monotonic,
) -> list[str]:
    """Grade every recorded suite, then write its answer-free scoreboard to ``boards/<suite>.json``."""
    graded = Path(os.environ["KW_GRADED_HOME"])
    graded.mkdir(parents=True, exist_ok=True)
    # It can quote the answers, so nothing in it is ever printed.
    log = graded / "grading.log"
    runs = [p.parent for p in sorted((work / "runs").glob("*/kw-run.json"))]
    if not runs:
        raise CIError(f"No recorded run in {work / 'runs'}; see the agent step for why.")
    end, problems = clock() + minutes * 60, []
    for run in runs:
        cmd = [python, "tools/run_eval.py", "--grade-only", str(run)]
        cmd += ["--judge-model", judge_model]
        code = call(cmd, bench, end - clock(), log)
        if code != 0:
            why = (
                "ran out of time"
                if code == -1
                else f"exited {code}"
            )
            problems.append(f"grading {run.name} {why}")
        # run_eval.py puts it in <the run's parent folder>/<the run>.
        card = graded / run.parent.name / run.name
        if not (card / "scorecard.json").is_file():
            problems.append(f"{run.name} has no graded result")
            continue
        cmd = [python, "tools/results_tables.py", "--from-graded", f"{card}={HARNESS}"]
        cmd += ["--scoreboard-out", str(work / "boards" / f"{run.name}.json")]
        code = call(cmd, bench, 300, log)
        if code != 0:
            problems.append(f"the scoreboard for {run.name} exited {code}")
    return problems


# --- report -------------------------------------------------------------------


def _number(value: Any) -> float | None:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    return value if ok else None


def attempt(task: dict[str, Any] | None, needs: set[str]) -> dict[str, Any]:
    """One task's result. The scoreboard's notes are read here and never copied."""
    if task is None:
        if needs & UNSUPPORTED_NEEDS:
            return {"status": "not_supported", "reason": None}
        return {"status": "not_run", "reason": "not_run"}
    note, passed, reason = task.get("note"), task.get("pass"), None
    if note == "contaminated":
        status = "contaminated"
    elif passed is True:
        status = "pass"
    elif passed is False or note == "not recorded":
        status = "timeout" if task.get("timed_out") is True else "fail"
    else:
        status, reason = "error", "not_graded"
    return {
        "status": status,
        "reason": reason,
        "seconds": _number(task.get("wall_s")),
        "cost_usd": _number(task.get("cost_usd")),
        "quality": _number(task.get("quality")),
    }


def with_usage(row: dict[str, Any], records: Path) -> dict[str, Any]:
    """*row* with what the task used, from the runner's own record and gaiacpp's last line."""
    if row["status"] not in results.MEASURED:
        return row
    path, log = records / "result.json", records / "gaiacpp.log"
    record = _read(path) if path.is_file() else {}
    final: dict[str, Any] = {}
    text = log.read_text(encoding="utf-8") if log.is_file() else ""
    for line in reversed(text.split("\n--- stderr ---\n")[0].splitlines()):
        if line.startswith('{"') and '"num_steps"' in line:
            final = json.loads(line)
            break
    used = setup.from_record(final)
    measured = record.get("telemetry") or {}
    gpu, context = measured.get("gpu") or {}, measured.get("context") or {}
    parts = [_number(gpu.get("vram_peak_gb")), _number(gpu.get("shared_peak_gb"))]
    known = [p for p in parts if p is not None]
    servers = (record.get("server") or {}).get("servers") or []
    return {
        **used,
        **row,
        "context_window": _number(context.get("window")),
        "gpu_peak_gb": round(sum(known), 2) if known else None,
        "other_models_loaded": max(len(servers) - 1, 0) if servers else None,
        "missing": {
            **used["missing"],
            "cost_usd": "local-model",
            "context_window": "not-reported",
            "gpu_peak_gb": "not-reported",
            "other_models_loaded": "not-reported",
        },
    }


def read_board(path: Path, model: str, planned: dict[str, set[str]]) -> dict[str, Any]:
    """One suite's tasks, isolation and benchmark version, refused if anything is unexpected."""
    board = _read(path)
    if len(board["arms"]) != 1:
        raise CIError(f"{path.name} holds {len(board['arms'])} runs, not one.")
    arm = next(iter(board["arms"].values()))
    if arm["model"] != model:
        raise CIError(
            f"The run was on {arm['model']!r}, not {model!r}. Nothing is published."
        )
    done = {i: t for i, t in arm["tasks"].items() if not i.startswith(WARM_UP)}
    if any(t.get("set") == "heldout" for t in done.values()) or set(done) - set(planned):
        raise CIError(
            "The scoreboard has tasks outside the public suite. Nothing is published."
        )
    version = arm.get("eval") or board["eval"]
    return {
        "tasks": done,
        # "separate-user:<name>" names a local account, which stays on the machine.
        "isolation": str(arm.get("isolation") or "same-user").split(":", 1)[0],
        "version": (version["version"], version["tasks"]),
    }


def report(
    *,
    bench: Path,
    work: Path,
    which: str,
    model: str,
    judge_model: str,
    bench_url: str,
    bench_sha: str,
    release: dict[str, Any],
    binary: Path,
    run_url: str,
) -> dict[str, Any]:
    tasks, boards = [], []
    for suite in SETS[which]:
        planned = suite_tasks(bench, suite)
        path, done = work / "boards" / f"{suite}.json", {}
        if path.is_file():
            boards.append(read_board(path, model, planned))
            done = boards[-1]["tasks"]
        tasks += [
            {"id": i, "group": suite, "attempts": [with_usage(attempt(done.get(i), needs), work / "runs" / suite / ".records" / i)]}
            for i, needs in planned.items()
        ]
    versions = {b["version"] for b in boards}
    if len(versions) != 1:
        raise CIError(
            f"The graded suites name {len(versions)} benchmark versions, not one."
        )
    version, fingerprint = versions.pop()
    kinds = {b["isolation"] for b in boards}
    isolation = "separate-user" if kinds == {"separate-user"} else "same-user"
    return results.build(
        benchmark={
            "id": "ai-pc-evals",
            "version": version,
            "source": bench_sha,
            "fingerprint": fingerprint,
            "url": bench_url,
        },
        release=release,
        agent={
            "name": HARNESS,
            "version": release["version"],
            "sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
            "flags": FLAGS,
        },
        model={
            "id": model,
            "provider": "lemonade",
            "runs_on": "local",
            "judge": judge_model,
        },
        hardware="AMD Ryzen AI Max (Strix Halo), Windows, llama.cpp on Vulkan",
        setup=_read(work / "setup.json"),
        run={
            "url": run_url,
            **_read(work / "times.json"),
            "set": which,
            "attempts_per_task": 1,
            "budget_usd": None,
            "spent_usd": None,
            "isolation": isolation,
        },
        tasks=tasks,
        caveats=[] if isolation == "separate-user" else ["same-user-isolation"],
    )


# --- check --------------------------------------------------------------------


def results_file() -> str:
    return results.asset("ai-pc-evals", os.environ["PC_EVALS_MODEL"])


def models(kind: str, asked: str) -> list[str]:
    """The models to measure: the ones *asked* for, else what this kind of build gets."""
    picked = [m.strip() for m in asked.split(",") if m.strip()]
    bad = [m for m in picked if not MODEL.match(m)]
    if bad:
        raise CIError(f"model: {bad[0]!r} is not a Lemonade model id such as Qwen4-35B-A3B-GGUF.")
    return list(dict.fromkeys(picked)) or list(MODELS.get(kind, MODELS["rc"]))


def check_folder(folder: Path) -> dict[str, Any]:
    """Raise unless *folder* holds the results file and nothing else."""
    entries = sorted(folder.rglob("*")) if folder.is_dir() else []
    want = results_file()
    if [p.name for p in entries] != [want] or entries[0].is_symlink():
        raise CIError(
            f"{folder.name} must hold {want} and nothing else. Nothing is uploaded."
        )
    return results.load(entries[0])


# --- command line -------------------------------------------------------------


def _finish(problems: list[str], step: str) -> int:
    for p in problems:
        print(f"::error title=AI PC evals {step}::{p}")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("unlock")
    p.add_argument("--bench", type=Path, required=True)
    p = sub.add_parser("models")
    p.add_argument("--kind", required=True)
    p.add_argument("--asked", default="")
    for name in ("run", "grade"):
        p = sub.add_parser(name)
        p.add_argument("--bench", type=Path, required=True)
        p.add_argument("--python", required=True)
        p.add_argument("--work", type=Path, required=True)
        p.add_argument("--minutes", type=float, required=True)
    p = sub.add_parser("report")
    p.add_argument("--bench", type=Path, required=True)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    sub.add_parser("check").add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    env = os.environ
    try:
        if args.command == "models":
            line = f"models={json.dumps(models(args.kind, args.asked.strip()))}\n"
            print(line, end="")
            with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
                fh.write(line)
        elif args.command == "unlock":
            for suite in SETS["full"]:
                suite_tasks(args.bench, suite)
            unlock(args.bench, env.get("KW_ANSWERS_PASSPHRASE", ""))
        elif args.command == "run":
            return _finish(
                run_suites(
                    bench=args.bench,
                    python=args.python,
                    work=args.work,
                    model=env["PC_EVALS_MODEL"],
                    which=env["PC_EVALS_SET"],
                    minutes=args.minutes,
                ),
                "run",
            )
        elif args.command == "grade":
            return _finish(
                grade_runs(
                    bench=args.bench,
                    python=args.python,
                    work=args.work,
                    judge_model=env["JUDGE_MODEL"],
                    minutes=args.minutes,
                ),
                "grading",
            )
        elif args.command == "report":
            data = report(
                bench=args.bench,
                work=args.work,
                which=env["PC_EVALS_SET"],
                model=env["PC_EVALS_MODEL"],
                judge_model=env["JUDGE_MODEL"],
                bench_url=f"https://github.com/{env['BENCH_REPO']}/tree/{env['BENCH_SHA']}",
                bench_sha=env["BENCH_SHA"],
                release={
                    "tag": env["RELEASE_TAG"],
                    "version": env["RELEASE_VERSION"],
                    "kind": env["RELEASE_KIND"],
                    "commit": env["RELEASE_COMMIT"],
                },
                binary=args.binary,
                run_url=env["RUN_URL"],
            )
            results.save(data, args.out / results_file())
        else:
            check_folder(args.folder)
            print(f"Only {results_file()}.")
    except (CIError, results.ResultsError) as e:
        print(f"::error title=AI PC evals {args.command}::{e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
