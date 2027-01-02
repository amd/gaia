#!/usr/bin/env python3
# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run a released gaiacpp on Terminal-Bench 2.1 with Harbor, and report it.

The steps of ``.github/workflows/eval_terminal_bench.yml``:

- ``plan``: check the pinned tasks and split the run across machines.
- ``model``: connect the embedded Lemonade to the provider and check it answers.
- ``run``: one machine's share. Every attempt runs in the task's own container
  under upstream's time limit and grader. The model is reached only through
  util/model_relay.py, which holds the spending cap, and the network only
  through Harbor's allowlist.
- ``report``: join the shares into one ``benchmark-terminal-bench.json``.
- ``check``: read the no-cost pipeline check that pull requests run.

Settings and the reasons for them: eval/tasks/terminal_bench.json.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import tomllib

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import benchmark_results as results  # noqa: E402
import benchmark_setup as setup  # noqa: E402
from model_relay import REFUSED_BY_PROVIDER, Meter, Relay  # noqa: E402

CONFIG = REPO / "eval" / "tasks" / "terminal_bench.json"
PRICING = REPO / "src" / "gaia" / "llm" / "pricing.py"
#: Docker's own bridge, which a container reaches on any network Compose makes.
GATEWAY = "172.17.0.1"
KEY_ENV = "GAIA_BENCH_KEY"
#: A hosted job is killed at 6 hours, setup and the last upload included.
DEFAULT_MINUTES = 315
#: Pulling the image, installing the agent and stopping the containers.
OVERHEAD_SECONDS = 600
#: The grader broke rather than the machine, so it is the attempt's own result.
GRADER_ERRORS = {
    "VerifierTimeoutError": "grader_timeout",
    "RewardFileNotFoundError": "no_grade",
    "RewardFileEmptyError": "no_grade",
    "VerifierOutputParseError": "no_grade",
}
MAX_REFUSALS = 2


class BenchError(RuntimeError):
    """A step cannot go on; the message says what to do."""


@dataclass(frozen=True)
class Task:
    id: str
    path: Path
    seconds: float
    grader_seconds: float
    cpus: float
    memory_mb: int
    image: str
    difficulty: str = "medium"
    category: str = "software-engineering"

    @property
    def start_seconds(self) -> float:
        """Time that must be left to start an attempt. Graders take minutes; their limits are hours."""
        return self.seconds + min(self.grader_seconds, 1800) + OVERHEAD_SECONDS

    def expected_seconds(self, attempt: int) -> float:
        """For balancing only: half the limit, plus the reference solution before attempt 1."""
        return self.seconds * (0.75 if attempt == 1 else 0.5) + OVERHEAD_SECONDS


def config(lane: str = "cloud") -> dict[str, Any]:
    """The settings; lane ``qwen4`` puts the local model's over the cloud one's."""
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    return {**cfg, **cfg["local"], "lane": lane} if lane == "qwen4" else cfg


def load_tasks(checkout: Path, cfg: dict[str, Any]) -> dict[str, Task]:
    """The pinned tasks, refused if the checkout is not the one the config describes."""
    tasks = {}
    for path in sorted((checkout / "tasks").glob("*/task.toml")):
        spec = tomllib.loads(path.read_text(encoding="utf-8"))
        env = spec["environment"]
        tasks[path.parent.name] = Task(
            id=path.parent.name,
            path=path.parent,
            seconds=float(spec["agent"]["timeout_sec"]),
            grader_seconds=float(spec["verifier"]["timeout_sec"]),
            cpus=float(env["cpus"]),
            memory_mb=int(env["memory_mb"]),
            image=env.get("docker_image") or "",
            difficulty=spec["metadata"]["difficulty"],
            category=spec["metadata"]["category"],
        )
    if len(tasks) != cfg["tasks"]:
        raise BenchError(
            f"{checkout} has {len(tasks)} tasks, not {cfg['tasks']}. Check out "
            f"{cfg['repo']} at {cfg['commit']}."
        )
    unknown = sorted(set(cfg["extra_hosts"]) - set(tasks))
    if unknown:
        raise BenchError(f"extra_hosts names unknown tasks: {', '.join(unknown)}.")
    want = small_set(tasks, cfg)
    if want != cfg["small"]:
        raise BenchError(
            f"The small set no longer follows its rule. {CONFIG.name} should list: {', '.join(want)}."
        )
    return tasks


def shares(values: list[str], count: int, floor: int) -> dict[str, int]:
    """Split *count* like *values* are split, by largest remainder, at least *floor* each."""
    seen = collections.Counter(values)
    exact = {k: count * n / len(values) for k, n in sorted(seen.items())}
    out = {k: max(int(v), floor) for k, v in exact.items()}
    by_remainder = sorted(exact, key=lambda k: (out[k] - exact[k], k))
    for key in by_remainder[: count - sum(out.values())]:
        out[key] += 1
    return out


def small_set(tasks: dict[str, Task], cfg: dict[str, Any]) -> list[str]:
    """The first tasks, by hash, whose mix of difficulty and category is the full benchmark's."""
    count = cfg["small_rule"]["count"]
    every = list(tasks.values())
    levels = shares([t.difficulty for t in every], count, 1)
    kinds = shares([t.category for t in every], count, 0)
    skip = set(cfg["small_rule"]["exclude"])
    pool = [t for t in every if t.id not in skip]
    pool.sort(key=lambda t: hashlib.sha256(t.id.encode()).hexdigest())

    def pick(start: int, left: int) -> list[str] | None:
        if not left:
            return []
        for i in range(start, len(pool)):
            task = pool[i]
            if not levels[task.difficulty] or not kinds[task.category]:
                continue
            levels[task.difficulty] -= 1
            kinds[task.category] -= 1
            rest = pick(i + 1, left - 1)
            if rest is not None:
                return [task.id, *rest]
            levels[task.difficulty] += 1
            kinds[task.category] += 1
        return None

    found = pick(0, count)
    if found is None:
        raise BenchError("No set of tasks matches the full benchmark's mix.")
    return sorted(found)


def allowed_hosts(task: str, cfg: dict[str, Any]) -> list[str]:
    """What the agent may reach while it works on *task*, the model relay included."""
    hosts = [GATEWAY, *cfg["package_hosts"]]
    for host in cfg["extra_hosts"].get(task, []):
        hosts += cfg["host_groups"][host[1:]] if host.startswith("@") else [host]
    return list(dict.fromkeys(hosts))


def restrict(task: Task, hosts: list[str], dest: Path) -> Path:
    """A copy of the task whose agent phase has an allowlist. Nothing else changes."""
    shutil.copytree(task.path, dest)
    path = dest / "task.toml"
    text = path.read_text(encoding="utf-8")
    rule = f'[agent]\nnetwork_mode = "allowlist"\nallowed_hosts = {json.dumps(hosts)}\n'
    text, count = re.subn(r"(?m)^\[agent\][ \t]*\n", lambda _: rule, text)
    if count != 1:
        raise BenchError(f"{task.id}: task.toml has {count} [agent] sections, not one.")
    path.write_text(text, encoding="utf-8", newline="\n")
    if tomllib.loads(text)["agent"].get("allowed_hosts") != hosts:
        raise BenchError(f"{task.id}: the network allowlist did not take.")
    return dest


# --- plan ---------------------------------------------------------------------


def split(
    tasks: list[Task], attempts: int, shards: int, budget: float | None
) -> list[dict[str, Any]]:
    """Balance the attempts over the shards, longest first, and share out the budget.

    Attempts of one task go to different shards where possible, so losing one
    machine never loses a task.
    """
    work = [
        (t.expected_seconds(n), t.id, n) for t in tasks for n in range(1, attempts + 1)
    ]
    work.sort(key=lambda w: (-w[0], w[1], w[2]))
    count = min(shards, len(work))
    out: list[dict[str, Any]] = [
        {"shard": i + 1, "seconds": 0.0, "work": []} for i in range(count)
    ]
    for seconds, task, attempt in work:
        free = [s for s in out if all(w["task"] != task for w in s["work"])] or out
        shard = min(free, key=lambda s: (s["seconds"], s["shard"]))
        shard["seconds"] += seconds
        shard["work"].append({"task": task, "attempt": attempt})
    total = sum(s["seconds"] for s in out)
    for s in out:
        part = s.pop("seconds") / total
        s["budget_usd"] = None if budget is None else round(budget * part - 0.00005, 4)
    return out


def plan(
    tasks: dict[str, Task],
    cfg: dict[str, Any],
    which: str,
    attempts: int | None,
    budget: float | None,
    names: str = "",
) -> dict[str, Any]:
    picked = [n.strip() for n in names.split(",") if n.strip()]
    if picked:
        unknown = sorted(set(picked) - set(tasks))
        if unknown:
            raise BenchError(f"No such task: {', '.join(unknown)}.")
        chosen, base = sorted(set(picked)), cfg["runs"]["small"]
        which = "custom"
    else:
        chosen = cfg["small"] if which == "small" else sorted(tasks)
        base = cfg["runs"][which]
    attempts = base["attempts"] if attempts is None else attempts
    local = cfg["runs_on"] == "local"
    if local and budget is not None:
        raise BenchError("A local model costs nothing, so leave the spending cap blank.")
    budget = base["budget_usd"] if budget is None else budget
    if not 1 <= attempts <= 5:
        raise BenchError(f"attempts must be 1 to 5, not {attempts}.")
    if not local and not 0 < budget <= 200:
        raise BenchError(f"The spending cap must be over 0 and at most 200, not {budget}.")
    shards = split([tasks[i] for i in chosen], attempts, base["shards"], budget)
    return {
        "lane": cfg.get("lane", "cloud"),
        "set": which,
        "attempts": attempts,
        "budget_usd": budget,
        "tasks": chosen,
        "shards": shards,
    }


# --- run ----------------------------------------------------------------------


def _harbor(
    cmd: list[str], timeout: float, env: dict[str, str], log: Path
) -> int | None:
    """Exit code, or None when Harbor had to be stopped."""
    with open(log, "w", encoding="utf-8") as out:
        try:
            return subprocess.run(
                cmd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                check=False,
            ).returncode
        except subprocess.TimeoutExpired:
            return None


def read_trial(job: Path) -> dict[str, Any]:
    """The one trial's outcome: reward, exception, agent seconds and gaiacpp's own record."""
    found = [p for p in job.glob("*/result.json") if p.parent != job]
    if len(found) != 1:
        return {"reward": None, "exception": "no_trial", "seconds": None, "record": {}}
    try:
        data = json.loads(found[0].read_text(encoding="utf-8"))
    except ValueError:  # cut short when Harbor was stopped
        return {"reward": None, "exception": "no_trial", "seconds": None, "record": {}}
    rewards = (data.get("verifier_result") or {}).get("rewards") or {}
    timing = data.get("agent_execution") or {}
    seconds = None
    if timing.get("started_at") and timing.get("finished_at"):
        start, end = (
            dt.datetime.fromisoformat(timing[k].replace("Z", "+00:00"))
            for k in ("started_at", "finished_at")
        )
        seconds = round((end - start).total_seconds(), 1)
    path = found[0].parent / "agent" / "gaiacpp.json"
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    try:
        record = json.loads(lines[-1]) if lines else {}
    except ValueError:
        record = {}
    return {
        "reward": rewards.get("reward"),
        "exception": (data.get("exception_info") or {}).get("exception_type"),
        "seconds": seconds,
        "record": record,
    }


def judge(trial: dict[str, Any], meter: Meter) -> tuple[str, str | None]:
    """(status, reason) of one attempt."""
    if meter.looked_up_benchmark:
        return "contaminated", None
    if trial["reward"] == 1:
        return "pass", None
    if meter.over_budget:
        return "not_run", "budget"
    if meter.last_status in REFUSED_BY_PROVIDER:
        return "error", "provider_refused"
    if meter.last_status and meter.last_status != 200:
        return "error", "provider_error"
    exc = trial["exception"]
    if exc == "AgentTimeoutError" or trial["record"].get("stop_reason") == "time":
        return "timeout", None
    if exc in GRADER_ERRORS:
        return "fail", GRADER_ERRORS[exc]
    if trial["reward"] is not None:
        return ("fail", None) if meter.calls else ("error", "no_model_call")
    return "error", exc or "no_grade"


class Runner:
    """One machine's share, one container at a time."""

    def __init__(
        self,
        *,
        cfg: dict[str, Any],
        tasks: dict[str, Task],
        relay: Relay,
        binary: Path,
        out: Path,
        harbor: str = "harbor",
        minutes: float = DEFAULT_MINUTES,
        call: Callable[..., int | None] = _harbor,
        clock: Callable[[], float] = time.monotonic,
        remove_image: Callable[[str], None] | None = None,
        has_image: Callable[[str], bool] | None = None,
        on_row: Callable[[list[dict[str, Any]]], None] = lambda rows: None,
    ) -> None:
        self.cfg, self.tasks, self.relay = cfg, tasks, relay
        self.binary, self.out, self.harbor = binary.resolve(), out.resolve(), harbor
        self.call, self.clock = call, clock
        self.end = clock() + minutes * 60
        self.remove_image = remove_image or _remove_image
        self.has_image = has_image or _has_image
        self.on_row = on_row
        #: Images this run pulled. One the machine already had is never removed.
        self.pulled: set[str] = set()
        self.known_bad: list[str] = []

    def _run(
        self, task: Task, path: Path, name: str, args: list[str], extra: dict[str, str]
    ) -> dict[str, Any]:
        jobs = self.out / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        cmd = [self.harbor, "run", "-p", str(path), "-k", "1", "-n", "1", "-y", "-q"]
        cmd += ["-o", str(jobs), "--job-name", name, *args]
        # Harbor passes nothing on by itself, but the agent class runs in this process.
        env = {
            k: v
            for k, v in os.environ.items()
            if not re.search(r"KEY|TOKEN|SECRET|PASS", k, re.I)
        }
        env |= {
            "HARBOR_TELEMETRY": "off",
            "PYTHONPATH": str(Path(__file__).resolve().parent),
            "PYTHONUTF8": "1",
            **extra,
        }
        limit = task.seconds + task.grader_seconds + 2 * OVERHEAD_SECONDS
        # Past the end by ten minutes at most, so the job still saves its results.
        limit = min(limit, self.end + 600 - self.clock())
        code = self.call(cmd, max(limit, 60), env, jobs / f"{name}.harbor.log")
        trial = read_trial(jobs / name)
        if code is None:
            trial["exception"] = trial["exception"] or "harbor_stuck"
        return trial

    def reference(self, task: Task) -> bool:
        """Whether upstream's own solution passes here. Tried twice before it counts as broken."""
        for n in (1, 2):
            trial = self._run(
                task, task.path, f"{task.id}.reference{n}", ["-a", "oracle"], {}
            )
            if trial["reward"] == 1:
                return True
        return False

    def attempt(self, task: Task, number: int) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for n in (1, 2):
            name = f"{task.id}.{number}" + (".retry" if n == 2 else "")
            path = restrict(
                task,
                allowed_hosts(task.id, self.cfg),
                self.out / "tasks" / name / task.id,
            )
            token, meter = self.relay.open()
            limit = max(60, int(task.seconds) - 30)
            args = ["-a", "terminal_bench_agent:GaiacppAgent", "-m", self.relay.model]
            url = f"http://{GATEWAY}:{self.relay.port}/api/v1"
            for kwarg in (
                f"binary={self.binary}",
                f"relay_url={url}",
                f"time_limit={limit}",
            ):
                args += ["--ak", kwarg]
            local = self.cfg["runs_on"] == "local"
            with setup.GpuPeak() as gpu:
                trial = self._run(task, path, name, args, {KEY_ENV: token})
                meter.drain(120)
            used = setup.from_record(trial["record"])
            now = self.model_state()
            missing = {
                **used["missing"],
                "quality": "graded-by-tests",
                "cost_usd": "local-model",
                "gpu_peak_gb": "not-reported" if local else "cloud-model",
                "other_models_loaded": "not-reported" if local else "cloud-model",
            }
            self.relay.close(token)
            status, reason = judge(trial, meter)
            result = {
                "status": status,
                "reason": reason,
                "seconds": trial["seconds"],
                **used,
                "missing": missing,
                "context_window": now.get("window"),
                "gpu_peak_gb": gpu.gb if local else None,
                "other_models_loaded": now.get("others") if local else None,
                # The relay's count, which also covers an attempt that was cut off.
                "model_calls": meter.calls,
                "input_tokens": meter.input_tokens,
                "cached_tokens": meter.cached_tokens,
                "output_tokens": meter.output_tokens,
                "cost_usd": (
                    None if self.cfg["runs_on"] == "local" else round(meter.cost_usd, 6)
                ),
            }
            # A broken machine or an unanswered call is worth one more try; a graded result never is.
            again = status == "error" or reason in GRADER_ERRORS.values()
            if not again or reason == "provider_refused" or not self.fits(task):
                break
        return result

    def model_state(self) -> dict[str, Any]:
        """The window the model has now, and how many others are loaded beside it."""
        url = os.environ.get("LEMONADE_BASE_URL")
        if not url:
            return {}
        entry = setup.loaded(url, os.environ["LEMONADE_API_KEY"], self.relay.model)
        window = (entry.get("parallel") or {}).get("context_tokens")
        if self.cfg["runs_on"] == "cloud":
            window = setup.cloud_window(
                url, os.environ["LEMONADE_API_KEY"], self.relay.model
            )
        return {"window": window, "others": entry["others"]}

    def fits(self, task: Task) -> bool:
        return self.clock() + task.start_seconds <= self.end

    def share(self, work: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows, refusals, stop = [], 0, None
        for i, item in enumerate(work):
            task = self.tasks[item["task"]]
            if not stop and self.relay.budget.exhausted:
                stop = "budget"
            if stop or not self.fits(task):
                result = {"status": "not_run", "reason": stop or "time"}
            else:
                if task.image and not self.has_image(task.image):
                    self.pulled.add(task.image)
                    self.out.mkdir(parents=True, exist_ok=True)
                    with open(self.out / "images.txt", "a", encoding="utf-8") as fh:
                        fh.write(task.image + "\n")
                if item["attempt"] == 1 and not self.reference(task):
                    self.known_bad.append(task.id)
                    print(f"{task.id}: the reference solution fails here", flush=True)
                if self.fits(task):
                    result = self.attempt(task, item["attempt"])
                else:
                    result = {"status": "not_run", "reason": "time"}
                if result["reason"] == "provider_refused":
                    refusals += 1
                    stop = "provider_refused" if refusals >= MAX_REFUSALS else None
                else:
                    refusals = 0
                if all(w["task"] != task.id for w in work[i + 1 :]):
                    if task.image in self.pulled:
                        self.remove_image(task.image)
            rows.append({**item, "result": result})
            self.on_row(rows)
            why = f" ({result['reason']})" if result["reason"] else ""
            spent = f", ${self.relay.budget.spent:.2f} of ${self.relay.budget.cap:.2f} spent"
            print(
                f"{task.id} attempt {item['attempt']}: {result['status']}{why}"
                + ("" if self.cfg["runs_on"] == "local" else spent),
                flush=True,
            )
        return rows


def _docker(*args: str, seconds: int = 120) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["docker", *args], check=False, capture_output=True, timeout=seconds
        )
    except subprocess.TimeoutExpired as e:
        raise BenchError(
            f"`docker {args[0]} {args[1]}` did not finish within {seconds} s. "
            "Restart Docker on this machine and run this again."
        ) from e


def _has_image(image: str) -> bool:
    return _docker("image", "inspect", image).returncode == 0


def _remove_image(image: str) -> None:
    _docker("image", "rm", "-f", image, seconds=300)


def check_lookups(docker: Callable[..., Any] = _docker) -> None:
    """Stop unless Docker looks names up through the host.

    Otherwise it asks an outside server from inside the task's own network, where
    Harbor's filter drops that, and the agent can reach no package mirror.
    """
    image, net = "busybox:1.37", f"terminal-bench-lookup-{os.getpid()}"
    had = _has_image(image)
    docker("network", "create", net)
    try:
        cmd = ["run", "--rm", "--network", net, image, "cat", "/etc/resolv.conf"]
        done = docker(*cmd, seconds=300)
    finally:
        docker("network", "rm", net)
        if not had:
            _remove_image(image)
    if done.returncode != 0:
        why = done.stderr.decode("utf-8", "replace").strip()[-300:]
        raise BenchError(f"Docker could not start a container here: {why}")
    found = re.search(rb"ExtServers: \[([^\]]*)\]", done.stdout)
    if not found or not found[1].startswith(b"host("):
        seen = found[1].decode() if found else "none listed"
        raise BenchError(
            f"Docker on this machine looks names up itself ({seen}), which the network "
            'filter blocks. Remove "dns" from /etc/docker/daemon.json, make the first '
            "nameserver in /etc/resolv.conf a local one (127.0.0.53 with "
            "systemd-resolved), and restart Docker."
        )


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def rates(model: str) -> tuple[float, float, float]:
    # By path: importing the gaia package needs its dependencies, which `plan` has not.
    spec = importlib.util.spec_from_file_location("pricing", PRICING)
    pricing = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pricing)
    card = pricing.rate_card(model)
    if card is None:
        raise BenchError(
            f"{model} has no price in src/gaia/llm/pricing.py, so the spending cap could not hold. "
            "Add its published price first."
        )
    return card


# --- report -------------------------------------------------------------------


def report(
    *,
    cfg: dict[str, Any],
    planned: dict[str, Any],
    shares: list[dict[str, Any]],
    release: dict[str, Any],
    sha256: str,
    run_url: str,
) -> dict[str, Any]:
    """Join the shares. A share that never arrived leaves its attempts ``not_run``."""
    done = {
        (r["task"], r["attempt"]): r["result"] for s in shares for r in s["attempts"]
    }
    lost = {"status": "not_run", "reason": "machine_lost"}
    tasks = [
        {
            "id": task,
            "group": None,
            "attempts": [
                done.get((task, n), lost) for n in range(1, planned["attempts"] + 1)
            ],
        }
        for task in planned["tasks"]
    ]
    stamps = [s["started_at"] for s in shares], [s["finished_at"] for s in shares]
    caveats = ["public-tasks", "narrowed-network"]
    if set(planned["tasks"]) & set(cfg["small_rule"]["exclude"]):
        caveats.append("tuned-on-some-tasks")
    if planned["set"] != "full":
        caveats.append("subset")
    if cfg["runs_on"] == "cloud" and any(s["estimated_calls"] for s in shares):
        caveats.append("some-costs-estimated")
    return results.build(
        benchmark={
            "id": "terminal-bench",
            "version": cfg["version"],
            "source": cfg["commit"],
            "fingerprint": hashlib.sha256(
                (cfg["commit"] + "\n" + "\n".join(planned["tasks"])).encode()
            ).hexdigest()[:16],
            "url": f"https://github.com/{cfg['repo']}/tree/{cfg['commit']}",
        },
        release=release,
        agent={
            "name": "gaiacpp",
            "version": release["version"],
            "sha256": sha256,
            "flags": ["--yolo", "--bare", "--max-steps", "--time-limit"],
        },
        model={
            "id": cfg["model"],
            "provider": cfg["provider"],
            "runs_on": cfg["runs_on"],
            "judge": "tests",
        },
        hardware=cfg["hardware"],
        setup=setup.merge(s["setup"] for s in shares),
        run={
            "url": run_url,
            "started_at": min(stamps[0]) if shares else _now(),
            "finished_at": max(stamps[1]) if shares else _now(),
            "set": planned["set"],
            "attempts_per_task": planned["attempts"],
            "budget_usd": planned["budget_usd"],
            # Retries and cut-off attempts included. Unknown once a share is lost.
            "spent_usd": (
                round(sum(s["spent_usd"] for s in shares), 6)
                if cfg["runs_on"] == "cloud"
                and len(shares) == len(planned["shards"])
                else None
            ),
            "isolation": "container",
        },
        tasks=tasks,
        caveats=caveats,
        known_bad_tasks=[t for s in shares for t in s["known_bad"]],
    )


def check_pipeline(share: dict[str, Any], jobs: Path) -> list[str]:
    """What is wrong with the no-cost pipeline check, whose stand-in model can't solve the task."""
    wrong = []
    if len(share["attempts"]) != 1:
        return ["the check should make exactly one attempt"]
    row = share["attempts"][0]
    result = row["result"]
    if share["known_bad"]:
        wrong.append("the reference solution did not pass")
    if result["status"] != "fail" or result["reason"]:
        wrong.append(
            f"the attempt is {result['status']} ({result['reason']}), not a graded fail"
        )
    for key in ("steps", "seconds", "input_tokens", "output_tokens", "cost_usd", "trace"):
        if not result.get(key):
            wrong.append(f"{key} was not recorded")
    found = list(jobs.glob(f"{row['task']}.1/*/agent/network.txt"))
    seen = found[0].read_text(encoding="utf-8").split() if found else []
    if seen != ["mirror=open", "github=blocked", "web=blocked"]:
        wrong.append(f"the agent's network was {' '.join(seen) or 'not recorded'}")
    return wrong


# --- command line -------------------------------------------------------------


def _output(**values: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT")
    text = "".join(f"{k}={v}\n" for k, v in values.items())
    print(text, end="")
    if target:
        with open(target, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(text)


def _number(text: str, kind: Callable[[str], Any], name: str) -> Any:
    try:
        return kind(text) if text.strip() else None
    except ValueError as e:
        raise BenchError(f"{name}: {text!r} is not a number.") from e


def cmd_plan(args: argparse.Namespace, cfg: dict[str, Any]) -> None:
    made = plan(
        load_tasks(args.checkout, cfg),
        cfg,
        args.set,
        _number(args.attempts, int, "attempts"),
        _number(args.budget, float, "budget"),
        args.tasks,
    )
    if cfg["runs_on"] == "cloud":
        rates(cfg["model"])
    args.out.write_text(json.dumps(made, indent=1), encoding="utf-8")
    _output(shards=json.dumps([s["shard"] for s in made["shards"]]))


def cmd_model(cfg: dict[str, Any]) -> None:
    import swebench_model_preflight as preflight  # pylint: disable=import-outside-toplevel

    url = os.environ["LEMONADE_BASE_URL"].rstrip("/")
    key = os.environ["LEMONADE_API_KEY"]
    if preflight.register_fireworks(url, key):
        raise BenchError(
            "The embedded Lemonade refused to register Fireworks; its reply is above."
        )
    status, _ = preflight.probe(f"{url}/chat/completions", key, cfg["model"])
    if status == 200:
        print(f"{cfg['model']} answered.")
        return
    direct, _ = preflight.probe(
        preflight.FIREWORKS_CHAT_URL,
        os.environ["LEMONADE_FIREWORKS_API_KEY"],
        preflight.fireworks_model_id(cfg["model"]),
    )
    raise BenchError(
        f"{cfg['model']} does not answer: HTTP {status} through Lemonade, HTTP {direct} from "
        "Fireworks. 401 or 403 means the FIREWORKS_API_KEY secret is wrong, 402 or 412 that the "
        "account is out of credit, 404 that the model was retired (change it in "
        f"{CONFIG.name} and add its price)."
    )


def cmd_run(args: argparse.Namespace) -> None:
    check_lookups()
    planned = json.loads(args.plan.read_text(encoding="utf-8"))
    cfg = config(planned["lane"])
    local = cfg["runs_on"] == "local"
    mine = next(s for s in planned["shards"] if s["shard"] == args.shard)
    started = _now()
    with Relay(
        upstream=os.environ["LEMONADE_BASE_URL"],
        key=os.environ["LEMONADE_API_KEY"],
        model=cfg["model"],
        # Free tokens never reach a cap, whatever it is.
        rates=(0.0, 0.0, 0.0) if local else rates(cfg["model"]),
        cap_usd=1.0 if local else mine["budget_usd"],
        host=GATEWAY,
    ) as relay:
        meters: list[Meter] = []
        opened = relay.open

        def tracked() -> tuple[str, Meter]:
            token, meter = opened()
            meters.append(meter)
            return token, meter

        relay.open = tracked  # type: ignore[method-assign]
        args.out.mkdir(parents=True, exist_ok=True)
        path = args.out / f"share-{args.shard}.json"

        def save(rows: list[dict[str, Any]]) -> None:
            """After every attempt, so a machine that dies loses only the one it was on."""
            share = {
                "shard": args.shard,
                "started_at": started,
                "finished_at": _now(),
                "attempts": rows,
                "known_bad": runner.known_bad,
                "spent_usd": round(relay.budget.spent, 6),
                "setup": setup.collect(
                    os.environ["LEMONADE_BASE_URL"],
                    os.environ["LEMONADE_API_KEY"],
                    cfg["model"],
                    relay.sampling or {},
                    None if local else rates(cfg["model"]),
                ),
                "estimated_calls": sum(m.estimated for m in meters),
            }
            part = path.with_suffix(".part")
            part.write_text(json.dumps(share, indent=1), encoding="utf-8")
            part.replace(path)

        runner = Runner(
            cfg=cfg,
            tasks=load_tasks(args.checkout, cfg),
            relay=relay,
            binary=args.binary,
            out=args.out,
            harbor=args.harbor,
            minutes=args.minutes,
            on_row=save,
        )
        runner.share(mine["work"])


def cmd_report(args: argparse.Namespace) -> None:
    planned = json.loads(args.plan.read_text(encoding="utf-8"))
    data = report(
        cfg=config(planned["lane"]),
        planned=planned,
        shares=[
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(args.shares.rglob("share-*.json"))
        ],
        release={
            "tag": args.tag,
            "version": args.version,
            "kind": args.kind,
            "commit": args.commit,
        },
        sha256=hashlib.sha256(args.binary.read_bytes()).hexdigest(),
        run_url=args.run_url,
    )
    results.save(data, args.out / results.asset("terminal-bench", data["model"]["id"]))
    print(results.markdown(data))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("plan")
    p.add_argument("--checkout", type=Path, required=True)
    p.add_argument("--set", choices=["small", "full"], default="small")
    p.add_argument("--lane", choices=["cloud", "qwen4"], default="cloud")
    p.add_argument("--attempts", default="")
    p.add_argument("--budget", default="")
    p.add_argument("--tasks", default="")
    p.add_argument("--out", type=Path, required=True)

    sub.add_parser("model")

    sub.add_parser("network")
    p = sub.add_parser("run")
    p.add_argument("--checkout", type=Path, required=True)
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--shard", type=int, required=True)
    p.add_argument("--binary", type=Path, required=True)
    p.add_argument("--harbor", default="harbor")
    p.add_argument("--minutes", type=float, default=DEFAULT_MINUTES)
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("report")
    p.add_argument("--plan", type=Path, required=True)
    p.add_argument("--shares", type=Path, required=True)
    p.add_argument("--binary", type=Path, required=True)
    for name in ("--tag", "--version", "--kind", "--commit", "--run-url"):
        p.add_argument(name, required=True)
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("check")
    p.add_argument("share", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            cmd_plan(args, config(args.lane))
        elif args.command == "model":
            cmd_model(config())
        elif args.command == "network":
            check_lookups()
        elif args.command == "run":
            cmd_run(args)
        elif args.command == "report":
            cmd_report(args)
        else:
            share = json.loads(args.share.read_text(encoding="utf-8"))
            wrong = check_pipeline(share, args.share.parent / "jobs")
            if wrong:
                raise BenchError("; ".join(wrong) + ".")
            print("The pipeline works end to end.")
    except (BenchError, results.ResultsError) as e:
        print(f"::error title=Terminal-Bench {args.command}::{e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
