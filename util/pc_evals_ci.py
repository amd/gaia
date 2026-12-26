#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The steps of ``.github/workflows/eval_pc_evals.yml``, the AI PC evals run.

ai-pc-evals keeps its answers secret and this repository's logs and artifacts
are public. So the agent runs before any passphrase is on the machine, grading
output stays in a file the job deletes, and ``check`` refuses to upload
anything but the files ``pc_evals_summary.py`` writes.

- ``unlock``: the passphrase opens the pinned benchmark's answers (in memory).
- ``plan``: turn the dispatch inputs into suites, a tier and a skip reason.
- ``run``: gaiacpp on each suite, ungraded, with no credentials.
- ``grade``: grade the recorded runs and write one scoreboard per suite.
- ``report``: ``pc-evals-summary.json`` and the job summary.
- ``history``: earlier runs that measured the same thing, for the stability file.
- ``check``: the upload folder holds only the contract files.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pc_evals_summary as contract  # noqa: E402

WORKFLOW_FILE = "eval_pc_evals.yml"
SUMMARY_ARTIFACT = "pc-evals-summary"
HARNESS = "gaiacpp"
#: Longest last, so a run that hits its time limit has measured the rest.
SUITES = ("smoke", "everyday", "developer", "portable", "knowledgework")
#: What gaiacpp's benchmark adapter does not offer, so these tasks are listed as not run.
UNSUPPORTED_NEEDS = frozenset({"web", "connectors", "multimodal"})
MAX_REPETITIONS = 5
MAX_HISTORY = 30
MAX_FILE_BYTES = 1_000_000
MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
SECRET_ENVS = (
    "KW_ANSWERS_PASSPHRASE",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN_SECONDARY",
    "ANTHROPIC_API_KEY",
)

#: Every key each contract file may hold, at any depth.
CONTRACT_FILES: dict[str, tuple[str, frozenset[str]]] = {
    "pc-evals-summary.json": (
        contract.SUMMARY_SCHEMA,
        frozenset(
            "schema leg tier benchmark version tasks_fingerprint harness agent_model judge_model "
            "isolation audit skipped minutes queue setup agent grading tasks id suite status "
            "seconds".split()
        ),
    ),
    "pc-evals-stability.json": (
        contract.STABILITY_SCHEMA,
        frozenset(
            "schema tasks_fingerprint tasks id suite graded_runs fails_last_10 stable protected".split()
        ),
    ),
    "pc-evals-verdict.json": (
        contract.VERDICT_SCHEMA,
        frozenset("schema verdict enforced reasons code task waiver_by".split()),
    ),
}


class CIError(RuntimeError):
    """A step cannot go on; the message says what to do."""


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CIError(f"Cannot read {path}: {e}") from e


def _output(**values: str) -> None:
    lines = "".join(f"{k}={v}\n" for k, v in values.items())
    print(lines, end="")
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(lines)


# --- unlock and plan ----------------------------------------------------------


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


def choose_suites(tasks_file: dict[str, Any], wanted: str) -> list[dict[str, Any]]:
    """``[{suite, tasks}]`` in run order; ``tasks`` is None for a whole suite.

    *wanted* is comma-separated: suite names, task ids or globs; blank means every suite.
    """
    missing = [s for s in SUITES if s not in tasks_file["suites"]]
    if missing:
        raise CIError(
            f"The pinned benchmark has no suite {', '.join(missing)}. Update SUITES in util/pc_evals_ci.py "
            "together with the pin."
        )
    tokens = [t.strip() for t in wanted.split(",") if t.strip()]
    if not tokens:
        return [{"suite": s, "tasks": None} for s in SUITES]
    needs = {t["id"]: set(t.get("needs") or []) for t in tasks_file["tasks"]}
    whole = {t for t in tokens if t in SUITES}
    picked: dict[str, list[str]] = {}
    for token in tokens:
        if token in whole:
            continue
        hits = [
            (s, i)
            for s in SUITES
            for i in tasks_file["suites"][s]
            if fnmatch.fnmatchcase(i, token)
        ]
        if not any(not needs[i] & UNSUPPORTED_NEEDS for _, i in hits):
            why = (
                "matches only tasks gaiacpp's adapter can't run"
                if hits
                else "matches nothing"
            )
            raise CIError(
                f"tasks: {token!r} {why}. Use suite names ({', '.join(SUITES)}), task ids or globs from "
                "knowledgework/tasks.public.json in ai-pc-evals."
            )
        for suite, task_id in hits:
            if task_id not in picked.setdefault(suite, []):
                picked[suite].append(task_id)
    out: list[dict[str, Any]] = []
    for suite in SUITES:
        if suite in whole:
            out.append({"suite": suite, "tasks": None})
        elif any(not needs[i] & UNSUPPORTED_NEEDS for i in picked.get(suite, [])):
            out.append({"suite": suite, "tasks": picked[suite]})
    return out


def check_inputs(model: str, tasks: str, repetitions: str) -> int:
    if not MODEL.match(model):
        raise CIError(
            f"model: {model!r} is not a Lemonade model id such as Qwen4-35B-A3B-GGUF."
        )
    if not repetitions.isascii() or not repetitions.isdigit():
        raise CIError(f"repetitions: {repetitions!r} is not a whole number.")
    count = int(repetitions)
    if not 1 <= count <= MAX_REPETITIONS:
        raise CIError(f"repetitions: {count} is not between 1 and {MAX_REPETITIONS}.")
    if count > 1 and not tasks.strip():
        raise CIError(
            "repetitions above 1 need `tasks`: one full run already takes most of the job's time limit. "
            "Name a suite (everyday) or tasks (dev-*)."
        )
    return count


# --- run ----------------------------------------------------------------------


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
    suites: list[dict[str, Any]],
    repetitions: int,
    budget_minutes: float,
    call: Callable[..., int] = _call,
    clock: Callable[[], float] = time.monotonic,
) -> list[str]:
    """gaiacpp on every suite, ungraded. Returns the problems; one bad suite never stops the next."""
    present = [n for n in SECRET_ENVS if os.environ.get(n)]
    if present:
        raise CIError(
            f"{', '.join(present)} is set, and the agent runs shell commands. Keep it out of this step."
        )
    start, problems = clock(), []
    for rep in range(1, repetitions + 1):
        for item in suites:
            left = budget_minutes * 60 - (clock() - start)
            name = f"{item['suite']} (repetition {rep})"
            if left <= 0:
                problems.append(
                    f"{name} did not start: the {budget_minutes:g} minute limit was reached"
                )
                continue
            cmd = [python, "tools/run_eval.py", "--agent", HARNESS, "--model", model]
            cmd += ["--suite", item["suite"]]
            if item["tasks"]:
                cmd += ["--tasks", ",".join(item["tasks"])]
            cmd += [
                "--out",
                str(work / "runs" / f"r{rep}" / item["suite"]),
                "--no-grade",
            ]
            print(f"=== {name}", flush=True)
            code = call(cmd, bench, left)
            if code == -1:
                problems.append(
                    f"{name} was stopped at the {budget_minutes:g} minute limit"
                )
            elif code != 0:
                problems.append(f"{name} exited {code}")
    _save_minutes(work, agent=(clock() - start) / 60)
    return problems


def _save_minutes(work: Path, **minutes: float) -> None:
    path = work / "minutes.json"
    data = _read(path) if path.is_file() else {}
    data.update({k: round(v, 1) for k, v in minutes.items()})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


# --- grade --------------------------------------------------------------------


def _error_line(log: Path, offset: int) -> str:
    """The runner's own ``ERROR:`` line. Nothing else of a grading log may be printed: it can quote the answers."""
    text = log.read_bytes()[offset:].decode("utf-8", "replace") if log.is_file() else ""
    found = [line for line in text.splitlines() if line.startswith("ERROR: ")]
    return f": {found[-1][7:300]}" if found else ""


def grade_runs(
    *,
    bench: Path,
    python: str,
    work: Path,
    judge_model: str,
    budget_minutes: float,
    call: Callable[..., int] = _call,
    clock: Callable[[], float] = time.monotonic,
) -> list[str]:
    """Grade every recorded suite, then write its answer-free scoreboard to ``boards/rN/<suite>.json``."""
    graded = Path(os.environ["KW_GRADED_HOME"])
    graded.mkdir(parents=True, exist_ok=True)
    log = graded / "grading.log"
    runs = sorted((work / "runs").glob("r*/*/kw-run.json"))
    if not runs:
        raise CIError(
            f"No recorded run under {work / 'runs'}; see the agent step for why."
        )
    start, problems = clock(), []
    for marker in runs:
        folder = marker.parent
        rep, suite = folder.parent.name, folder.name
        name = f"{suite} (repetition {rep[1:]})"
        left = budget_minutes * 60 - (clock() - start)
        if left <= 0:
            problems.append(
                f"{name} was not graded: the {budget_minutes:g} minute limit was reached"
            )
            continue
        offset = log.stat().st_size if log.is_file() else 0
        cmd = [python, "tools/run_eval.py", "--grade-only", str(folder)]
        code = call([*cmd, "--judge-model", judge_model], bench, left, log)
        if code != 0:
            why = (
                "ran out of time"
                if code == -1
                else f"exited {code}{_error_line(log, offset)}"
            )
            problems.append(f"grading {name} {why}")
        if not (graded / rep / suite / "scorecard.json").is_file():
            problems.append(f"{name} has no graded result")
            continue
        board = work / "boards" / rep / f"{suite}.json"
        cmd = [
            python,
            "tools/results_tables.py",
            "--from-graded",
            f"{graded / rep / suite}={HARNESS}",
        ]
        code = call([*cmd, "--scoreboard-out", str(board)], bench, 300, log)
        if code != 0:
            problems.append(f"the scoreboard for {name} exited {code}")
            continue
        print(f"graded {name}", flush=True)
    _save_minutes(work, grading=(clock() - start) / 60)
    return problems


# --- report -------------------------------------------------------------------


def _arm(board: Path) -> dict[str, Any]:
    return next(iter(_read(board)["arms"].values()))


def _duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    return f"{minutes // 60}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"


def _row(name: str, tasks: list[dict[str, Any]], not_run: int) -> str:
    graded = [t for t in tasks if isinstance(t.get("pass"), bool)]
    scores = [
        t["quality"]
        for t in graded
        if isinstance(t.get("quality"), (int, float))
        and t.get("note") != "contaminated"
    ]
    quality = f"{sum(scores) / len(scores):.1f}" if scores else "-"
    passed = sum(t["pass"] for t in graded)
    seconds = sum(t.get("wall_s") or 0 for t in tasks)
    unmeasured = len(tasks) - len(graded) + not_run
    return f"| {name} | {passed}/{len(graded)} | {quality} | {_duration(seconds)} | {unmeasured} |"


def markdown(
    boards: dict[int, dict[str, Path]], *, version: str, model: str, tier: str
) -> str:
    """The job summary: counts, scores and times only, never a note or an answer."""
    lines = [
        f"## AI PC evals {version}: gaiacpp on {model} ({tier})",
        "",
        "| Suite | Passed | Quality (1-5) | Agent time | Not measured |",
        "|---|---|---|---|---|",
    ]
    every: list[dict[str, Any]] = []
    not_run_total = 0
    for suite, path in boards[1].items():
        arm = _arm(path)
        tasks = [
            t for i, t in arm["tasks"].items() if not i.startswith(contract.WARM_UP)
        ]
        not_run = len((arm.get("summary") or {}).get("not_run") or [])
        every += tasks
        not_run_total += not_run
        lines.append(_row(suite, tasks, not_run))
    lines.append(_row("**All**", every, not_run_total))
    if len(boards) > 1:
        results: dict[str, list[bool]] = {}
        for suites in boards.values():
            for path in suites.values():
                for task_id, task in _arm(path)["tasks"].items():
                    if isinstance(task.get("pass"), bool) and not task_id.startswith(
                        contract.WARM_UP
                    ):
                        results.setdefault(task_id, []).append(task["pass"])
        lines += ["", f"Passes over {len(boards)} repetitions (the table is the first)"]
        lines += ["", "| Task | Passed |", "|---|---|"]
        lines += [f"| {i} | {sum(r)}/{len(r)} |" for i, r in sorted(results.items())]
    return "\n".join(lines) + "\n"


def report(
    *,
    work: Path,
    out: Path,
    model: str,
    judge_model: str,
    tier: str,
    suites: list[dict[str, Any]],
) -> str:
    """Write ``pc-evals-summary.json`` from the first repetition; return the job summary."""
    boards: dict[int, dict[str, Path]] = {}
    order = {s: i for i, s in enumerate(SUITES)}
    for path in sorted(
        (work / "boards").glob("r*/*.json"), key=lambda p: order[p.stem]
    ):
        boards.setdefault(int(path.parent.name[1:]), {})[path.stem] = path
    if 1 not in boards:
        raise CIError(
            "The first repetition has no graded suite, so there is nothing to publish."
        )
    # A suite that never finished would read as a full run with tasks missing.
    if set(boards[1]) != {s["suite"] for s in suites}:
        tier = "partial"
    minutes = _read(work / "minutes.json")
    data = contract.build_summary(
        leg="strix-halo-1",
        suites=list(boards[1].items()),
        tier=tier,
        harness=HARNESS,
        judge_model=judge_model,
        minutes=minutes,
    )
    if data["agent_model"] != model:
        raise CIError(
            f"The run was on {data['agent_model']!r}, not {model!r}. Nothing is published."
        )
    out.mkdir(parents=True, exist_ok=True)
    (out / "pc-evals-summary.json").write_text(
        json.dumps(data, indent=2) + "\n", encoding="utf-8"
    )
    return markdown(
        boards, version=data["benchmark"]["version"], model=model, tier=tier
    )


# --- history ------------------------------------------------------------------


def comparable(run: list[dict[str, Any]], current: dict[str, Any]) -> bool:
    """A full, measured run of the same agent and model. The fingerprint is checked by pc_evals_summary."""
    return bool(run) and all(
        s.get("tier") == "full"
        and not s.get("skipped")
        and s.get("harness") == current["harness"]
        and s.get("agent_model") == current["agent_model"]
        for s in run
    )


def _gh(*args: str) -> str:
    try:
        done = subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=300,
        )
    except subprocess.TimeoutExpired as e:
        raise CIError(
            f"`gh {' '.join(args[:3])}` did not finish within 300 s. "
            "Check GitHub's status, then re-run the job."
        ) from e
    if done.returncode != 0:
        raise CIError(
            f"`gh {' '.join(args[:3])}` failed (exit {done.returncode}): {done.stderr.strip()}. "
            "Check the job's GH_TOKEN and its `actions: read` permission."
        )
    return done.stdout


def fetch_history(
    *,
    repo: str,
    run_id: str,
    current: Path,
    dest: Path,
    gh: Callable[..., str] = _gh,
) -> int:
    """Download main's earlier comparable summaries into one folder per run, named by its start time."""
    now = _read(current / "pc-evals-summary.json")
    dest.mkdir(parents=True, exist_ok=True)
    listed = json.loads(
        gh(
            "api",
            f"repos/{repo}/actions/workflows/{WORKFLOW_FILE}/runs?branch=main&status=completed&per_page=100",
        )
    )["workflow_runs"]
    kept = 0
    for run in listed:
        if kept == MAX_HISTORY:
            break
        if str(run["id"]) == str(run_id):
            continue
        found = json.loads(
            gh("api", f"repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=100")
        )["artifacts"]
        if not any(a["name"] == SUMMARY_ARTIFACT and not a["expired"] for a in found):
            continue
        folder = dest / re.sub(r"[-:]", "", run["created_at"])
        gh(
            "run",
            "download",
            str(run["id"]),
            "--repo",
            repo,
            "-n",
            SUMMARY_ARTIFACT,
            "-D",
            str(folder),
        )
        check_files(folder)
        summaries = [_read(p) for p in folder.rglob("pc-evals-summary.json")]
        if comparable(summaries, now):
            kept += 1
        else:
            for path in folder.rglob("*.json"):
                path.unlink()
            folder.rmdir()
    return kept


# --- check --------------------------------------------------------------------


def _strings(value: Any, keys: frozenset[str], where: str) -> None:
    if isinstance(value, dict):
        extra = sorted(set(value) - keys)
        if extra:
            raise CIError(
                f"{where} has keys outside the contract: {len(extra)} of them."
            )
        for k, v in value.items():
            _strings(v, keys, f"{where}.{k}" if k in keys else where)
    elif isinstance(value, list):
        for v in value:
            _strings(v, keys, where)
    elif isinstance(value, str) and not contract.CODE.match(value):
        # The value is not quoted: this log is public.
        raise CIError(f"{where} holds text that is not an identifier.")


def check_files(folder: Path) -> list[str]:
    """Raise unless *folder* holds contract files and nothing else. Returns their names."""
    entries = sorted(folder.rglob("*")) if folder.is_dir() else []
    if not entries:
        raise CIError(f"{folder} is empty: there is nothing to upload.")
    secrets = [v for v in (os.environ.get(n) for n in SECRET_ENVS) if v]
    for path in entries:
        if path.is_symlink() or not path.is_file() or path.parent != folder:
            raise CIError(
                f"{path.name} is not a plain file at the top of {folder}. Nothing is uploaded."
            )
        if path.name not in CONTRACT_FILES:
            raise CIError(
                f"{path.name} is not one of {', '.join(CONTRACT_FILES)}. Nothing is uploaded."
            )
        if path.stat().st_size > MAX_FILE_BYTES:
            raise CIError(
                f"{path.name} is over {MAX_FILE_BYTES} bytes. Nothing is uploaded."
            )
        text = path.read_text(encoding="utf-8")
        if any(s in text for s in secrets):
            raise CIError(f"{path.name} holds a credential. Rotate it.")
        schema, keys = CONTRACT_FILES[path.name]
        data = _read(path)
        if not isinstance(data, dict) or data.get("schema") != schema:
            raise CIError(f"{path.name} does not have schema {schema}.")
        _strings(data, keys, path.name)
    return [p.name for p in entries]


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

    p = sub.add_parser("plan")
    p.add_argument("--bench", type=Path, required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--tasks", default="")
    p.add_argument("--repetitions", default="1")
    p.add_argument("--yield-to-flagship", action="store_true")

    p = sub.add_parser("run")
    p.add_argument("--bench", type=Path, required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--budget-minutes", type=float, required=True)

    p = sub.add_parser("grade")
    p.add_argument("--bench", type=Path, required=True)
    p.add_argument("--python", required=True)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--judge-model", required=True)
    p.add_argument("--budget-minutes", type=float, required=True)

    p = sub.add_parser("report")
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--judge-model", required=True)
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("history")
    p.add_argument("--current", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("check")
    p.add_argument("folder", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "unlock":
            unlock(args.bench, os.environ.get("KW_ANSWERS_PASSPHRASE", ""))
        elif args.command == "plan":
            check_inputs(args.model, args.tasks, args.repetitions)
            suites = choose_suites(
                _read(args.bench / "knowledgework" / "tasks.public.json"), args.tasks
            )
            skip = ""
            if args.yield_to_flagship:
                import eval_tiers  # pylint: disable=import-outside-toplevel

                busy = eval_tiers.busy_runs(
                    os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"]
                )
                if busy:
                    skip = "POOL_BUSY"
                    print(f"::notice::The flagship eval holds the pool: {busy[0]}.")
            _output(
                suites=json.dumps(suites, separators=(",", ":")),
                tier="partial" if args.tasks.strip() else "full",
                skip=skip,
            )
        elif args.command == "run":
            _save_minutes(
                args.work,
                setup=(time.time() - float(os.environ["PC_EVALS_STARTED"])) / 60,
            )
            return _finish(
                run_suites(
                    bench=args.bench,
                    python=args.python,
                    work=args.work,
                    model=os.environ["PC_EVALS_MODEL"],
                    suites=json.loads(os.environ["PC_EVALS_SUITES"]),
                    repetitions=int(os.environ["PC_EVALS_REPETITIONS"]),
                    budget_minutes=args.budget_minutes,
                ),
                "run",
            )
        elif args.command == "grade":
            return _finish(
                grade_runs(
                    bench=args.bench,
                    python=args.python,
                    work=args.work,
                    judge_model=args.judge_model,
                    budget_minutes=args.budget_minutes,
                ),
                "grading",
            )
        elif args.command == "report":
            text = report(
                work=args.work,
                out=args.out,
                model=os.environ["PC_EVALS_MODEL"],
                judge_model=args.judge_model,
                tier=os.environ["PC_EVALS_TIER"],
                suites=json.loads(os.environ["PC_EVALS_SUITES"]),
            )
            print(text)
            target = os.environ.get("GITHUB_STEP_SUMMARY")
            if target:
                with open(target, "a", encoding="utf-8") as fh:
                    fh.write(text)
        elif args.command == "history":
            kept = fetch_history(
                repo=os.environ["GITHUB_REPOSITORY"],
                run_id=os.environ["GITHUB_RUN_ID"],
                current=args.current,
                dest=args.out,
            )
            print(f"{kept} earlier comparable run(s).")
        else:
            print(f"Only contract files: {', '.join(check_files(args.folder))}")
    except (CIError, contract.ContractError) as e:
        print(f"::error title=AI PC evals {args.command}::{e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
