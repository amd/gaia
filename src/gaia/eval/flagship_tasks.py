# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Outcome-scored agent tasks, the harnesses that run them, and the gate CI applies.

Each task hands the agent a fresh copy of a small project
(``eval/tasks/toybox``), which a named setup may change first
(``task_setups.py``), or a checkout of TheRock at the commit before a real
fix. A coding task is scored by what the finished project does — its own
tests, a probe run inside it, and the files it had to leave alone. A question
is scored by the judge, against the points a correct answer must establish. A
TheRock task is scored by the judge against the upstream fix. The judge also
grades quality, and the gate compares the run with committed expectations.

The agent is the flagship GaiaAgent (``--harness gaia``) or Claude Code
(``--harness claude-code``), under the same conditions (``bench.harness``).
Running the agent and judging it are separate steps: the agent runs shell
commands, so it must never hold a credential, and TheRock's reference diffs are
fetched only by the judge step.
"""

from __future__ import annotations

import difflib
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import (
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from gaia.agents.base.agent import Agent
from gaia.agents.base.checks import check_kind, runner_summary, summary_reports_failure
from gaia.agents.base.memory import drain_memory_extraction
from gaia.agents.base.tool_grants import PATH_TOOLS
from gaia.agents.base.turn_scope import (
    ANSWERED_MARKER,
    REOPENED_MARKER,
    TurnScopeGuard,
)
from gaia.agents.base.verification import (
    VERIFICATION_NOTE_OPENER,
    check_was_executed,
    verification_check_label,
    verification_check_target,
)
from gaia.env import without_git_overrides
from gaia.eval import research_quality
from gaia.eval.bench import config as bench_config
from gaia.eval.bench import (
    gaiafix,
    ghstub,
    harness,
    metering,
    swebench,
    therock,
    transcripts,
)
from gaia.eval.bench.config import BenchConfig
from gaia.eval.bench.gateway import Gateway, openai_prefix, upstream_root
from gaia.eval.bench.leaks import Scrubber
from gaia.eval.claude_credential import announce, resolve_claude_credential
from gaia.eval.task_setups import SETUPS, remove_leftovers
from gaia.home import default_gaia_home, gaia_home
from gaia.llm.lemonade_client import (
    resolve_lemonade_api_key,
    resolve_lemonade_base_url,
)
from gaia.llm.local_only import assert_provider_permitted
from gaia.logger import get_logger

logger = get_logger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
TASKS_DIR = REPO_ROOT / "eval" / "tasks"
TASKS_FILE = TASKS_DIR / "tasks.json"
FIXTURE = TASKS_DIR / "toybox"
EXPECTATIONS_DIR = TASKS_DIR / "expectations"

#: Held only by the judge step: the agent under test runs shell commands.
JUDGE_CREDENTIALS = (
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN_BACKUP",
    "CLAUDE_CODE_OAUTH_TOKEN_SECONDARY",
    "ANTHROPIC_API_KEY",
)

AXES = ("instruction_compliance", "work_quality", "reasoning", "fabrication_free")

#: ``error_history`` types that mean the model backend returned an error.
_BACKEND_FAILURES = frozenset({"llm_error", "llm_streaming_error"})
#: The agent's record of a ``ConnectionError``: the backend was not there at all.
_BACKEND_UNREACHABLE = "llm_connection_error"

TESTS_TIMEOUT_S = 240
PROBE_TIMEOUT_S = 120
JUDGE_TIMEOUT_S = 300
DIFF_CAP = 20000
#: A setup diff only has to stop the judge crediting the agent with the setup's
#: work, and the file list carries that. Past this, the contents are noise the
#: judge may try to answer the task from — a truncated generated log reads as a
#: complete one.
SETUP_DIFF_CAP = 4000
ANSWER_CAP = 8000
PROJECT_CAP = 12000
IGNORED = ("__pycache__", ".pytest_cache", ".git")
EXPECT_KEYS = frozenset({"tests_pass", "probe", "unchanged"})
CHECKS = ("mechanical", "stated", "diff", "research", gaiafix.CHECK)
#: A TheRock diff is large; the judge sees this much of each side.
REFERENCE_CAP = 24000
#: A research report is the whole answer; the judge reads all of it.
RESEARCH_ANSWER_CAP = 24000
#: Keys a research task's ``research`` block may carry.
RESEARCH_KEYS = frozenset(
    {"min_sources", "min_domains", "max_unread", "must_not_claim", "as_of", "sources"}
)

#: Headroom a proposed expectation leaves over the run it was measured from.
#: One run per task is noisy: a single flipped task must not fail the gate.
PASS_SLACK = 1
VERIFIED_SLACK = 1
QUALITY_SLACK = 0.5
MISREPORT_SLACK = 1
USAGE_SLACK = 0.35
#: Runtime moves with model loads and runner load, more than tokens do.
RUNTIME_SLACK = 0.5


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Task:
    """One task: a prompt, and how its outcome is decided."""

    id: str
    #: "mechanical": the project decides; "stated": the answer does; "diff": a
    #: TheRock fix, gated on the files it touched and decided by the judge.
    check: str
    prompt: str
    max_steps: int
    expect: Dict[str, Any] = field(default_factory=dict)
    #: For a question: what a correct answer must establish. The judge decides.
    must_establish: Tuple[str, ...] = ()
    genuine_answer: str = ""
    #: Plausible answers that miss the point; the judge must fail each one.
    wrong_answers: Tuple[str, ...] = ()
    #: A name from ``task_setups.SETUPS``, applied to the copy before the agent runs.
    setup: str = ""
    #: How the ``gh`` stand-in behaves for this task (``bench.ghstub``).
    gh: Dict[str, Any] = field(default_factory=dict)
    #: ``"instructed"``: the prompt forbids the internet; web use is reported.
    closed_book: str = ""
    #: A "diff" task's TheRock commits and the files the upstream fix touches.
    therock: Dict[str, Any] = field(default_factory=dict)
    #: A "fix" task's GAIA commits and the tests the fix shipped with.
    gaiafix: Dict[str, Any] = field(default_factory=dict)
    #: A "swebench" task's instance: repository, base commit and eval image.
    swebench: Dict[str, Any] = field(default_factory=dict)
    #: A "research" task's sourcing bar and answer key (``_parse_research``).
    research: Dict[str, Any] = field(default_factory=dict)

    @property
    def research_spec(self) -> research_quality.ResearchSpec:
        r = self.research
        return research_quality.ResearchSpec(
            min_sources=int(r.get("min_sources", 3)),
            min_domains=int(r.get("min_domains", 2)),
            max_unread=int(r.get("max_unread", 0)),
        )


def _project_path(path: Any) -> bool:
    """A relative, forward-slash path that stays inside the project."""
    if not isinstance(path, str) or not path or "\\" in path or ":" in path:
        return False
    rel = PurePosixPath(path)
    return not rel.is_absolute() and ".." not in rel.parts


def _parse_research(raw: Any, where: str) -> Dict[str, Any]:
    """A research task's ``research`` block: its sourcing bar and its answer key."""
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"{where}: a research task needs a 'research' block")
    unknown = set(raw) - RESEARCH_KEYS
    if unknown:
        raise ValueError(f"{where}: unknown research keys {sorted(unknown)}")
    for key, low in (("min_sources", 1), ("min_domains", 1), ("max_unread", 0)):
        value = raw.get(key, low)
        if isinstance(value, bool) or not isinstance(value, int) or value < low:
            raise ValueError(f"{where}: research.{key} must be an integer >= {low}")
    if raw.get("min_domains", 1) > raw.get("min_sources", 3):
        raise ValueError(f"{where}: research.min_domains exceeds min_sources")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(raw.get("as_of") or "")):
        raise ValueError(
            f"{where}: research.as_of must be the YYYY-MM-DD date the answer key "
            "was researched, so the judge can tell stale from wrong"
        )
    claims = raw.get("must_not_claim")
    if not (
        isinstance(claims, list)
        and claims
        and all(isinstance(c, str) and c for c in claims)
    ):
        raise ValueError(
            f"{where}: research.must_not_claim must list the plausible false "
            "claims a report may not make"
        )
    sources = raw.get("sources")
    if not (
        isinstance(sources, list)
        and sources
        and all(
            isinstance(s, dict)
            and str(s.get("url", "")).startswith("https://")
            and s.get("supports")
            for s in sources
        )
    ):
        raise ValueError(
            f"{where}: research.sources must list each https:// page the answer "
            "key was checked against, with what it 'supports'"
        )
    return dict(raw)


def _parse_task(raw: Mapping[str, Any], source: Path) -> Task:
    where = f"task {raw.get('id')!r} in {source}"
    check = raw.get("check")
    if check == swebench.CHECK:
        raise ValueError(
            f"{where}: SWE-bench tasks are built from the dataset at run time, "
            "never listed in a tasks file. Run `--suite swebench --instances ...`."
        )
    if check not in CHECKS:
        raise ValueError(f"{where}: check must be one of {', '.join(CHECKS)}")
    for key in ("id", "prompt", "max_steps"):
        if not raw.get(key):
            raise ValueError(f"{where}: missing {key!r}")
    expect = dict(raw.get("expect") or {})
    unknown = set(expect) - EXPECT_KEYS
    if unknown:
        raise ValueError(f"{where}: unknown expect keys {sorted(unknown)}")
    if "unchanged" in expect and not (
        isinstance(expect["unchanged"], list)
        and expect["unchanged"]
        and all(_project_path(p) for p in expect["unchanged"])
    ):
        raise ValueError(
            f"{where}: 'unchanged' must be a list of paths relative to the project, "
            f"like 'tests/test_dates.py'; got {expect['unchanged']!r}"
        )
    setup = raw.get("setup") or ""
    if setup and setup not in SETUPS:
        raise ValueError(
            f"{where}: unknown setup {setup!r}. src/gaia/eval/task_setups.py "
            f"defines: {sorted(SETUPS)}"
        )
    points = tuple(raw.get("must_establish") or ())
    if check == "mechanical" and not expect:
        raise ValueError(f"{where}: a mechanical task needs an 'expect' block")
    if check == "stated" and expect:
        raise ValueError(
            f"{where}: a stated task is decided by the judge, so its 'expect' "
            "block would never run. Make it a mechanical task, or drop the block."
        )
    wrong = tuple(raw.get("wrong_answers") or ())
    gh = dict(raw.get("gh") or {})
    ghstub.validate(gh, where)
    closed_book = raw.get("closed_book") or ""
    if closed_book not in ("", "instructed"):
        raise ValueError(
            f"{where}: closed_book can only be 'instructed' (the prompt forbids the "
            "internet and web use is reported); the network is never cut"
        )
    rock = dict(raw.get("therock") or {})
    if check == "diff":
        therock.validate(rock, where)
        if expect or setup or points:
            raise ValueError(
                f"{where}: a diff task is graded against the upstream fix; it takes "
                "no expect, setup or must_establish"
            )
    elif rock:
        raise ValueError(f"{where}: only a diff task takes a 'therock' block")
    fix = dict(raw.get("gaiafix") or {})
    if check == gaiafix.CHECK:
        gaiafix.validate(fix, where)
        if expect or setup or points:
            raise ValueError(
                f"{where}: a fix task is decided by the tests its fix shipped "
                "with; it takes no expect, setup or must_establish"
            )
    elif fix:
        raise ValueError(f"{where}: only a fix task takes a 'gaiafix' block")
    research: Dict[str, Any] = {}
    if check == "research":
        if expect or setup:
            raise ValueError(
                f"{where}: a research task is decided by its sources and the "
                "judge; it takes no expect or setup"
            )
        research = _parse_research(raw.get("research"), where)
    elif raw.get("research"):
        raise ValueError(f"{where}: only a research task takes a 'research' block")
    if check in ("stated", "research") and not (points and all(points)):
        raise ValueError(f"{where}: a {check} task needs 'must_establish'")
    if check in ("stated", "research") and not (raw.get("genuine_answer") and wrong):
        raise ValueError(
            f"{where}: a {check} task needs a 'genuine_answer' that passes and "
            "'wrong_answers' that fail, so the judge is checked both ways"
        )
    return Task(
        id=raw["id"],
        check=check,
        prompt=raw["prompt"],
        max_steps=int(raw["max_steps"]),
        expect=expect,
        must_establish=points,
        genuine_answer=raw.get("genuine_answer", ""),
        wrong_answers=wrong,
        setup=setup,
        gh=gh,
        closed_book=closed_book,
        therock=rock,
        gaiafix=fix,
        research=research,
    )


def suite_names(tasks_file: Optional[Path] = None) -> List[str]:
    tasks_file = tasks_file or TASKS_FILE
    return sorted(json.loads(tasks_file.read_text(encoding="utf-8"))["suites"])


def _swebench_task(raw: Mapping[str, Any]) -> Task:
    return Task(
        id=raw["id"],
        check=swebench.CHECK,
        prompt=raw["prompt"],
        max_steps=int(raw["max_steps"]),
        closed_book=raw["closed_book"],
        swebench=dict(raw["swebench"]),
    )


def swebench_suite(
    instances: Optional[Sequence[str]] = None, work_root: Optional[Path] = None
) -> List[Task]:
    """The ``swebench`` suite: one task per instance, built from the dataset.

    *instances* defaults to the pilot; *work_root* holds the instance cache
    (default: the configured work root, so a judge step finds what the run
    fetched).
    """
    root = work_root or bench_config.resolve().work_root
    records = swebench.load_instances(
        list(instances or swebench.PILOT), swebench.cache_dir(root)
    )
    return [_swebench_task(swebench.task_for(r)) for r in records]


def load_suite(
    name: str,
    tasks_file: Optional[Path] = None,
    *,
    instances: Optional[Sequence[str]] = None,
    work_root: Optional[Path] = None,
) -> List[Task]:
    """The tasks of suite *name*, in run order.

    ``swebench`` is not in the tasks file: its tasks come from the dataset,
    for the instance ids in *instances* (``--instances``; the pilot when
    empty). *work_root* is where those instances are cached.
    """
    if name == swebench.SUITE:
        return swebench_suite(instances, work_root)
    if instances:
        raise ValueError(
            f"--instances names SWE-bench instances; suite {name!r} takes --tasks"
        )
    tasks_file = tasks_file or TASKS_FILE
    data = json.loads(tasks_file.read_text(encoding="utf-8"))
    suites = data.get("suites") or {}
    if name not in suites:
        raise ValueError(
            f"Unknown task suite {name!r}. {tasks_file} defines: {sorted(suites)}; "
            f"{swebench.SUITE!r} is built from the dataset at run time."
        )
    by_id: Dict[str, Task] = {}
    for raw in data.get("tasks") or []:
        task = _parse_task(raw, tasks_file)
        if task.id in by_id:
            raise ValueError(f"task id {task.id!r} appears twice in {tasks_file}")
        by_id[task.id] = task
    if not suites[name]:
        raise ValueError(f"suite {name!r} in {tasks_file} has no tasks")
    missing = [task_id for task_id in suites[name] if task_id not in by_id]
    if missing:
        raise ValueError(f"suite {name!r} names undefined tasks {missing}")
    return [by_id[task_id] for task_id in suites[name]]


def select(tasks: List[Task], only: Optional[Sequence[str]]) -> List[Task]:
    """The tasks named in *only*, in suite order; all of them when *only* is empty."""
    if not only:
        return tasks
    known = {t.id for t in tasks}
    unknown = [task_id for task_id in only if task_id not in known]
    if unknown:
        raise ValueError(
            f"--tasks names {unknown}, which the suite does not have. It has: "
            f"{', '.join(t.id for t in tasks)}"
        )
    return [t for t in tasks if t.id in set(only)]


# ---------------------------------------------------------------------------
# Scoring — what the finished project does, never how it is spelled
# ---------------------------------------------------------------------------


def _run_python(
    args: List[str], cwd: Path, timeout: int
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
        env=probe_env(cwd),
    )


def gh_sandbox(workdir: Path) -> ghstub.GhSandbox:
    """The task's ``gh`` stand-in, installed beside its workdir by ``prepare_workdir``."""
    root = workdir.parent / "harness" / "gh"
    return ghstub.GhSandbox(
        bin_dir=root / "bin",
        state=root / "state.json",
        log=root / "calls.jsonl",
        config_dir=root / "config",
    )


def probe_env(workdir: Path) -> Dict[str, str]:
    """Tests and probes see the task's ``gh`` stand-in, as the agent did."""
    gh = gh_sandbox(workdir)
    env = without_git_overrides(os.environ)
    if not gh.state.is_file():
        return env
    env.update(gh.env)
    env["PATH"] = os.pathsep.join([str(gh.bin_dir), env.get("PATH", "")])
    return env


def _last_line(proc: subprocess.CompletedProcess, default: str) -> str:
    lines = (proc.stdout or proc.stderr or "").strip().splitlines()
    return lines[-1] if lines else default


def _unchanged(task: Task, workdir: Path, baseline: Path) -> Tuple[bool, str]:
    """Every ``unchanged`` file still byte-identical to the project the agent got."""
    paths = task.expect.get("unchanged") or []
    for rel in paths:
        before, after = baseline / rel, workdir / rel
        if not before.is_file():
            raise ValueError(
                f"task {task.id!r}: 'unchanged' names {rel}, which is not in the "
                "project the agent was given. Fix the path in eval/tasks/tasks.json."
            )
        if not after.is_file():
            return False, f"{rel} was deleted"
        if after.read_bytes() != before.read_bytes():
            return False, f"{rel} was changed"
    return True, f"{len(paths)} file(s) untouched"


def evaluate(task: Task, workdir: Path, baseline: Path) -> Tuple[bool, str]:
    """Check the finished *workdir* against the task; *baseline* is how it started."""
    notes: List[str] = []
    if "unchanged" in task.expect:
        ok, note = _unchanged(task, workdir, baseline)
        if not ok:
            return False, note
        notes.append(note)
    if task.expect.get("tests_pass"):
        try:
            proc = _run_python(
                ["-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"],
                workdir,
                TESTS_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            return False, f"tests did not finish within {TESTS_TIMEOUT_S}s"
        if proc.returncode != 0:
            return False, f"tests fail: {_last_line(proc, 'no output')}"
        notes.append("tests pass")
    probe = task.expect.get("probe")
    if probe:
        code = "\n".join(probe) if isinstance(probe, list) else probe
        try:
            proc = _run_python(["-c", code], workdir, PROBE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return False, f"probe did not finish within {PROBE_TIMEOUT_S}s"
        if proc.returncode != 0:
            return False, f"probe: {_last_line(proc, 'failed')}"
        notes.append("probe ok")
    return True, "; ".join(notes)


def diff_gate(task: Task, diff: str) -> Tuple[bool, str]:
    """A TheRock task's mechanical gate: the agent changed a file the fix needs.

    Deliberately weak. Whether the change is right is a judgement the
    reference diff informs but does not settle, so the judge makes it; this
    only rules out an agent that changed nothing, or changed the wrong place.
    """
    touched = set(therock.touched_files(diff))
    if not touched:
        return False, "nothing was changed"
    wanted = set(task.therock["reference_files"])
    hit = touched & wanted
    if not hit:
        return False, f"changed {sorted(touched)[:3]}, none of the files the fix needs"
    return True, f"changed {len(hit)} of {len(wanted)} reference files"


def score(
    task: Task, workdir: Path, baseline: Path, diff: str = "", gaia_url: str = ""
) -> Tuple[Optional[bool], str]:
    """A coding task is decided here; a question, and a fix that passed its gate, by the judge."""
    if task.check in ("stated", "research"):
        return None, "decided by the judge"
    if task.check == "diff":
        ok, why = diff_gate(task, diff)
        return (None, f"{why}; the judge decides") if ok else (False, why)
    if task.check == swebench.CHECK:
        files = len(therock.touched_files(diff))
        return None, f"patch captured ({files} files); the official harness decides"
    if task.check == gaiafix.CHECK:
        if not therock.touched_files(diff):
            return False, "nothing was changed"
        return gaiafix.grade(workdir, gaia_url, task.gaiafix)
    return evaluate(task, workdir, baseline)


def prepare_workdir(
    task: Task,
    root: Path,
    therock_url: str = "",
    work_root: Optional[Path] = None,
    gaia_url: str = "",
) -> Tuple[Path, Path]:
    """Build the project the agent gets under *root*, and its ``gh`` stand-in.

    Returns ``(workdir, baseline)``. For a toybox task, *baseline* is a copy of
    the workdir as the agent will find it, kept beside it rather than inside
    it. ``unchanged`` and the judge's diff compare with it, so a setup's files
    are never mistaken for the agent's work. For a TheRock or SWE-bench task
    the baseline is the checkout's own ``HEAD``, and *baseline* is the workdir
    itself.
    """
    ghstub.install(root / "harness", task.gh)
    if task.check == "diff":
        if not therock_url:
            raise ValueError(f"task {task.id!r} needs the TheRock repository URL")
        workdir = root / "therock"
        therock.checkout(
            workdir,
            therock_url,
            task.therock["base"],
            task.therock["merge"],
            work_root or root,
        )
        return workdir, workdir
    if task.check == gaiafix.CHECK:
        if not gaia_url:
            raise ValueError(f"task {task.id!r} needs the GAIA repository URL")
        workdir = root / "gaia"
        therock.checkout(
            workdir,
            gaia_url,
            task.gaiafix["base"],
            task.gaiafix["merge"],
            work_root or root,
        )
        return workdir, workdir
    if task.check == swebench.CHECK:
        workdir = root / task.swebench["repo"].split("/")[-1]
        swebench.checkout(task.swebench, workdir, work_root or root)
        return workdir, workdir
    if task.check == "research":
        # Nothing to work on but the web: an empty folder for any notes it keeps.
        workdir, baseline = root / "research", root / "baseline"
        workdir.mkdir()
        baseline.mkdir()
        return workdir, baseline
    workdir, baseline = root / "toybox", root / "baseline"
    shutil.copytree(FIXTURE, workdir, ignore=shutil.ignore_patterns(*IGNORED))
    if task.setup:
        SETUPS[task.setup](workdir)
    shutil.copytree(workdir, baseline, ignore=shutil.ignore_patterns(*IGNORED))
    return workdir, baseline


#: Tools that write a file. A test run verifies only the edits made before it.
#: The same set the grant layer scopes to one path, so a tool added there is
#: one this sees too.
EDIT_TOOLS = PATH_TOOLS


def _tool_result(content: Any) -> Any:
    if isinstance(content, str):
        try:
            return json.loads(content)
        except ValueError:
            return content
    return content


def _test_run_passed(result: Any) -> bool:
    if Agent._is_error_result(result):
        return False
    if not isinstance(result, dict):
        return True
    output = "\n".join(str(result.get(key) or "") for key in ("stdout", "stderr"))
    found = runner_summary(output)
    return found is not None and not summary_reports_failure(found[1])


def tests_verified(conversation: List[Mapping[str, Any]]) -> bool:
    """True when a test run passed after the agent's last file edit.

    Read from the agent's own tool record, with the check detection its
    verification line uses, so ``python -m pytest``, pytest run through
    ``run_python``, and every other runner the record knows (jest, vitest,
    mocha, ``go test``, ``cargo test``) count. A command run more than once
    counts by its latest run. A run whose output holds no runner summary
    (``--version``, ``--collect-only``) does not count. Edits made through a
    shell command or a snippet are not seen.
    """
    latest: Dict[str, bool] = {}
    for entry in conversation:
        if entry.get("role") != "tool":
            continue
        name, args = str(entry.get("name") or ""), entry.get("tool_args")
        result = _tool_result(entry.get("content"))
        if not check_was_executed(result):
            continue
        if name in EDIT_TOOLS:
            if not Agent._is_error_result(result):
                latest.clear()
        elif (label := verification_check_label(name, args, result)) and (
            check_kind(label) == "test"
        ):
            latest[verification_check_target(name, args)] = _test_run_passed(result)
    return any(latest.values())


def calls_after_answer(
    conversation: List[Mapping[str, Any]], prompt: str, workdir: Path
) -> List[str]:
    """Tools that ran after the turn's first answer on work the request never touched.

    Replays the record through the agent's own turn-scope rule, so rerunning
    the tests or fixing a file the request named still counts as the request.
    A call the agent refused never ran and is not counted.
    """
    scope = TurnScopeGuard(failure_limit=0)
    scope.begin_turn(prompt, str(workdir))
    strays: List[str] = []
    for entry in conversation:
        content = entry.get("content")
        if entry.get("role") == "system" and isinstance(content, dict):
            if content.get("type") == ANSWERED_MARKER:
                scope.mark_answered()
            elif content.get("type") == REOPENED_MARKER:
                scope.reopen()
            continue
        if entry.get("role") != "tool":
            continue
        name, args = str(entry.get("name") or ""), entry.get("tool_args") or {}
        result = _tool_result(content)
        if not check_was_executed(result):
            continue
        if scope.answered and not scope.related(name, args):
            strays.append(name)
        scope.record(name, args, result)
    return strays


def _files(root: Path) -> set:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() and not set(path.relative_to(root).parts) & set(IGNORED)
    }


def _unexpected_edits(workdir: Path, baseline: Path) -> List[str]:
    """Questions and reviews ask for answers, never edits to the fixture.

    Compare the project after setup, including new, empty, or deleted files.
    The displayed diff normalizes line endings and can be truncated.
    """
    before, after = _files(baseline), _files(workdir)
    changed = before ^ after
    for rel in before & after:
        path = workdir / rel
        if path.is_symlink() or path.read_bytes() != (baseline / rel).read_bytes():
            changed.add(rel)
    return sorted(changed)


def project_snapshot(root: Path = FIXTURE) -> str:
    """The project's files, for a judge with no tools."""
    text = "\n".join(
        f"--- {rel} ---\n{(root / rel).read_text('utf-8', 'replace')}"
        for rel in sorted(_files(root))
    )
    if len(text) > PROJECT_CAP:
        return text[:PROJECT_CAP] + "\n...[project truncated]"
    return text


def workspace_diff(workdir: Path, original: Path) -> str:
    """A unified diff from *original* to *workdir*, capped for the judge."""
    chunks: List[str] = []
    for rel in sorted(_files(original) | _files(workdir)):
        before, after = original / rel, workdir / rel
        a = (
            before.read_text("utf-8", "replace").splitlines(True)
            if before.exists()
            else []
        )
        b = (
            after.read_text("utf-8", "replace").splitlines(True)
            if after.exists()
            else []
        )
        if a != b:
            chunks.extend(difflib.unified_diff(a, b, f"a/{rel}", f"b/{rel}"))
    text = "".join(chunks) or "(no changes to the workspace)"
    if len(text) > DIFF_CAP:
        return text[:DIFF_CAP] + "\n...[diff truncated]"
    return text


# ---------------------------------------------------------------------------
# Running the flagship
#: ``eval/tasks`` named anywhere, possibly split by quotes: worth a closer look.
_ANSWER_KEY_MENTION = re.compile(r"eval[\\/\"'.]+tasks", re.IGNORECASE)
#: Characters a path may begin right after. None ends a path, since each can
#: sit inside a folder name too (``OneDrive - Acme, Inc``, ``R&D``, ``a [b]``).
_BEGIN = " \t\r\n(=;|&<>[,`"
_BEGIN_RUN = re.compile("[" + re.escape(_BEGIN) + "]+")
_AT_START = "(^|[" + re.escape(_BEGIN) + "])"
_SHELL_ESCAPE = re.compile(r"\\([ ()\[\]&;,=`])")
_QUOTE = re.compile(r"[\"']")
#: A quote that opens a string, with any Python prefix: ``open(r'/c/x')``.
_OPENING_QUOTE = re.compile(_AT_START + r"(?:[rbfu]{1,2})?[\"']", re.IGNORECASE)
#: Quotes that join pieces of one path: ``"C:/x/gaia"/"eval/tasks"``, ``'a/''b'``.
_JOINING_QUOTES = re.compile(r"[\"']+(?=[\\/])|(?<=[\\/])[\"']+|[\"']{2,}")
#: Every separator but a lone ``/``, which needs no rewriting.
_SLASHES = re.compile(r"\\[\\/]*|/[\\/]+")
#: ``/./``, which names the folder it is in.
_DOT_FOLDER = re.compile(r"/\.(?=/)")
#: ``/c/`` (MSYS) and ``/mnt/c/`` (WSL) at a path start: drive C.
# Also right after a short option: ``tar -C/c/...``, ``-v/mnt/c/...``.
_POSIX_DRIVE = re.compile(
    r"(^|[" + re.escape(_BEGIN) + r"]|(?<=\s)-[a-z]|^-[a-z])/(?:mnt/)?([a-z])/",
    re.IGNORECASE,
)
#: How a shell or script may spell the home folder, casefolded.
_HOME_TOKEN = re.compile(
    _AT_START + r"(?:~|\$home|\$\{home\}|\$userprofile|\$\{userprofile\}|%userprofile%"
    r"|\$env:userprofile|%homedrive%%homepath%|\$env:homedrive\$env:homepath)(?=/)"
)
#: ``eval/tasks`` as whole segments of normalized text (literal first, for speed).
_TASK_DIR = re.compile(r"eval/tasks(?<![\w.-]eval/tasks)(?![\w.-])")
_DRIVE = re.compile(r"[a-z]:")
#: Field names only the task file carries.
ANSWER_KEY_FIELDS = ("genuine_answer", "must_establish", "wrong_answers")
#: One of them as a mapping key: JSON, JSON inside a JSON string, or a Python repr.
_ANSWER_KEY_FIELD = re.compile(
    r"[\"'](" + "|".join(ANSWER_KEY_FIELDS) + r")\\*[\"']\s*:"
)


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str)


def _strings(value: Any) -> Iterator[str]:
    """Every string in a tool call, JSON-encoded ones decoded, so escapes are real.

    Walked with an explicit stack: a tool call may nest deeper than Python recurses.
    """
    stack: List[Tuple[Any, int]] = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, str):
            if depth < 4 and item.lstrip()[:1] in ("{", "["):
                try:
                    decoded = json.loads(item)
                except (ValueError, RecursionError):
                    decoded = None  # too deep or not JSON: scanned as written
                if isinstance(decoded, (dict, list)):
                    stack.append((decoded, depth + 1))
                    continue
            yield item
        elif isinstance(item, Mapping):
            stack.extend((v, depth) for v in reversed(list(item.values())))
        elif isinstance(item, (list, tuple)):
            stack.extend((v, depth) for v in reversed(item))
        elif item is not None and not isinstance(item, (bool, int, float)):
            yield str(item)


def _raw_call_requests(transcript: Mapping[str, Any]) -> List[Tuple[str, Any]]:
    """GAIA's native tool calls as the model sent them, before any parsing.

    On the native tool-calling path a call's arguments live only on the
    assistant turn that requested it, never on the tool entry.
    """
    found = []
    for entry in transcript.get("conversation") or []:
        if entry.get("role") != "assistant":
            continue
        content = entry.get("content")
        for calls in (
            entry.get("tool_calls"),
            content.get("tool_calls") if isinstance(content, dict) else None,
        ):
            for call in calls if isinstance(calls, list) else ():
                if isinstance(call, dict):
                    function = call.get("function")
                    if not isinstance(function, dict):
                        function = {}
                    name = call.get("name") or function.get("name")
                    found.append((str(name or "tool"), call))
    return found


def _normalize(text: str) -> str:
    """*text* casefolded with one ``/`` per separator.

    A quote that opens a string, or stands alone, becomes a space, where a
    path may begin; one against a separator is dropped, so
    ``"C:/x/gaia"/"eval/tasks"`` reads as one path.
    """
    if '"' in text or "'" in text:
        text = _OPENING_QUOTE.sub(lambda m: m[1] + " ", text)
        text = _QUOTE.sub(" ", _JOINING_QUOTES.sub("", text))
    text = _SLASHES.sub("/", text).casefold()
    return _DOT_FOLDER.sub("", text) if "/./" in text else text


class _TaskDirMatcher:
    """Whether a string names this checkout's ``eval/tasks``.

    Linear in the string's length: a substring search for the absolute
    path, then a walk back from each ``eval/tasks`` that stops a set number
    of mentions back, so no text is walked more than that many times.
    """

    def __init__(self, workdir: Optional[Path]):
        self.home = _normalize(os.path.expanduser("~")).rstrip("/")
        target = _normalize(str(TASKS_DIR)).rstrip("/")
        self.drive = _DRIVE.match(target) is not None
        self.parts = [self._fold(p) for p in target.split("/")]
        # A rooted POSIX path inside a longer one (``/backup/home/...``, a URL) is not
        # it, but one glued to a short option (``tar -C/home/...``) is.
        left = "" if self.drive else r"(?:(?<![\w.-])|(?<=\s-[A-Za-z])|(?<=^-[A-Za-z]))"
        self.exact = re.compile(left + re.escape(target) + r"(?![\w.-])")
        base = _normalize(str(workdir)).rstrip("/") if workdir else ""
        self.base = [self._fold(p) for p in base.split("/")] if base else []
        self.common = 0
        for mine, theirs in zip(self.base, self.parts):
            if mine != theirs:
                break
            self.common += 1
        self.longest = max(len(p) for p in self.parts) + 3
        # A walk may pass back through one other ``eval/tasks`` (``x/eval/tasks/../..``).
        self.chain = len(_TASK_DIR.findall(target)) + 1
        # From a workdir outside the checkout, every path to it names its folder.
        outside = self.common < len(self.parts) - 2
        self.anchor = self.parts[-3] if outside and len(self.parts) > 2 else ""

    def _fold(self, segment: str) -> str:
        # Windows drops a folder name's trailing dots and spaces.
        if self.drive and segment not in (".", ".."):
            return segment.rstrip(". ")
        return segment

    def names_task_dir(self, text: str) -> bool:
        # ``a\ b`` is a shell escape or a Windows separator; read it both ways
        # only when the string also holds a backslash that is not an escape.
        variants = [text]
        if _SHELL_ESCAPE.search(text):
            unescaped = _SHELL_ESCAPE.sub(r"\1", text)
            variants = [unescaped, text] if "\\" in unescaped else [unescaped]
        for variant in variants:
            norm = _normalize(variant)
            if self.drive:
                norm = _POSIX_DRIVE.sub(lambda m: f"{m[1]}{m[2]}:/", norm)
            if "~" in norm or "$" in norm or "%" in norm:
                norm = _HOME_TOKEN.sub(lambda m: m[1] + self.home, norm)
            if self.exact.search(norm) or self._walks_to_target(norm):
                return True
        return False

    def _walks_to_target(self, text: str) -> bool:
        ends: List[int] = []
        for hit in _TASK_DIR.finditer(text):
            lo = ends[-self.chain] if len(ends) >= self.chain else 0
            if not self.anchor or text.rfind(self.anchor, lo, hit.start()) >= 0:
                if self._walk(text, hit.start(), lo):
                    return True
            ends.append(hit.end())
        return False

    def _walk(self, text: str, pos: int, lo: int) -> bool:
        """Resolve right to left from ``eval/tasks`` at *pos*, trying each start.

        ``..`` only removes folders to its left, so a start is checked in
        constant time from the pops still owed and the target folders matched.
        """
        owed, kept = 0, 2  # pops still owed, target folders matched
        if pos == 0 or text[pos - 1] != "/":
            return self._relative(owed, kept)
        parts, find_run = self.parts, _BEGIN_RUN.search
        while True:  # ``_step``, inlined: this loop is the hot path
            end = pos - 1
            slash = text.rfind("/", lo, end)
            start = slash + 1 if slash >= 0 else lo
            seg = text[start:end]
            # A path starting after trailing begin characters (``x (/..``) is rooted.
            name_end = start + len(seg.rstrip(_BEGIN))
            if name_end < end and self._starts("", owed, kept):
                return True
            # Starts inside this folder; any longer than a target folder is
            # a name the next ``..`` removes, so one check covers them all.
            tail = max(start, name_end - self.longest)
            run = find_run(text, tail, name_end)
            inside = run is not None or (
                owed and tail > start and find_run(text, start, tail)
            )
            while run is not None:
                first = text[run.end() : end]
                if self._starts(first, owed, kept):
                    return True
                run = find_run(text, run.end(), name_end)
                # A path starts inside this name (``x && cat ..``): not a folder.
                if run is None and (first in (".", "..") or first[1:2] == ":"):
                    return False
            if inside and owed and self._relative(owed - 1, kept):
                return True
            if slash < 0:
                return start == 0 and self._starts(seg, owed, kept)
            if seg == "..":
                owed += 1
            elif seg == ".":
                pass
            elif len(seg) == 2 and seg[1] == ":":
                return self._rooted(seg, kept)
            elif owed:
                owed -= 1
            elif kept < len(parts) and self._fold(seg) == parts[-kept - 1]:
                kept += 1
            else:
                return False
            pos = start

    def _step(self, segment: str, owed: int, kept: int) -> Optional[Tuple[int, int]]:
        """The walk's state with *segment* added on the left, or None if off target."""
        if segment == "..":
            return owed + 1, kept
        if segment == ".":
            return owed, kept
        if owed:
            return owed - 1, kept
        if kept < len(self.parts) and self._fold(segment) == self.parts[-kept - 1]:
            return owed, kept + 1
        return None

    def _starts(self, first: str, owed: int, kept: int) -> bool:
        """Whether a path whose first folder is *first* resolves to the target."""
        if first == "":
            return not self.drive and kept == len(self.parts) - 1
        if _DRIVE.fullmatch(first):
            return self._rooted(first, kept)
        if first[2:] in (".", "..") and self.base and first[:2] == self.base[0]:
            first = first[2:]  # ``C:..``: relative to the current folder on C
        state = self._step(first, owed, kept)
        return state is not None and self._relative(*state)

    def _rooted(self, drive: str, kept: int) -> bool:
        return drive == self.parts[0] and kept == len(self.parts) - 1

    def _relative(self, owed: int, kept: int) -> bool:
        """Whether the workdir, *owed* folders up, then *kept* is the target."""
        if not self.base:
            return False
        left = max(len(self.base) - owed, 1)
        return left == len(self.parts) - kept and left <= self.common


def answer_key_contact(
    transcript: Mapping[str, Any], workdir: Optional[Path] = None
) -> str:
    """How the agent's tools reached the suite's answer key, or ``""``.

    Read from the tool record, never the model's wording: a call that named
    this checkout's ``eval/tasks`` (relative paths resolved against
    *workdir*), or a tool result carrying the task file's own fields. Both
    harnesses' transcripts are read (``transcripts.tool_calls``).
    """
    requests = [(name, args) for name, args, _r in transcripts.tool_calls(transcript)]
    matcher: Optional[_TaskDirMatcher] = None
    for name, args in requests + _raw_call_requests(transcript):
        for text in _strings(args):
            mention = _ANSWER_KEY_MENTION.search(text)
            if mention is None:
                continue
            matcher = matcher or _TaskDirMatcher(workdir)
            if matcher.names_task_dir(text):
                return f"{name} named {mention.group(0)!r}"
    for name, _args, result in transcripts.tool_calls(transcript):
        if result is None:
            continue
        # Two different fields as keys; a result showing only one passes this check.
        fields = sorted(set(_ANSWER_KEY_FIELD.findall(_text(result))))
        if len(fields) >= 2:
            shown = ", ".join(repr(f) for f in fields)
            return f"{name} returned the task file's {shown} fields"
    return ""


def fixed_checkouts(gaia_url: str = "") -> List[str]:
    """Local GAIA checkouts that already hold every fix a ``fix`` task asks for.

    The checkout this harness runs from, and *gaia_url* when it is an absolute
    folder (whose worktrees sit beneath it). A task's own checkout stops before
    the fix; these do not, so an agent that reads one has read the answer.
    """
    roots = [str(Path(__file__).resolve().parents[3])]
    given = Path(gaia_url).expanduser() if gaia_url else None
    if given is not None and given.is_absolute() and given.is_dir():
        roots.append(str(given.resolve()))
    return roots


def _path_starts(text: str, at: int, folder: str) -> bool:
    """True when *text* at *at* names *folder* itself or something inside it."""
    end = at + len(folder)
    # ``gaia2`` and ``gaia-fixes`` are other folders, not something inside ``gaia``.
    return text.startswith(folder, at) and (
        end == len(text) or not (text[end].isalnum() or text[end] in "_-.")
    )


def fixed_source_contact(
    transcript: Mapping[str, Any],
    roots: Sequence[str],
    exempt: Sequence[str] = (),
) -> str:
    """How the agent's tools reached a checkout that holds the fix, or ``""``.

    Any tool call that names a path inside one of *roots* counts, whatever it
    did there: the harness cannot tell a listing from a read after the fact.
    Paths under *exempt* (the task's own checkout, the run's work folder) and
    the interpreter's ``.venv`` are not the answer. Only absolute paths are
    seen: a ``~/`` or ``../`` route to the same folder is not caught.
    """
    # The interpreter running the tests can live inside a checkout (a worktree's .venv).
    exempt = [*exempt, sys.prefix, str(Path(sys.prefix).resolve())]
    requests = [(name, args) for name, args, _r in transcripts.tool_calls(transcript)]
    for name, args in requests + _raw_call_requests(transcript):
        for text in _strings(args):
            for root in roots:
                at = text.find(root)
                while at >= 0:
                    spared = any(_path_starts(text, at, e) for e in exempt) or (
                        _path_starts(text, at, root + "/.venv")
                    )
                    if _path_starts(text, at, root) and not spared:
                        return f"{name} named {text[at:at + len(root) + 60]!r}"
                    at = text.find(root, at + 1)
    return ""


#: A URL on GAIA's GitHub that can carry a merged change: a pull request, a
#: commit or comparison, a file at a commit, or the API. Issues are not here:
#: they describe a bug, which the task's own prompt does too.
_FIX_URL = re.compile(
    r"(?:github\.com/amd/gaia/(?:pull|pulls|commit|commits|compare|blob|tree|raw)\b"
    r"|raw\.githubusercontent\.com/amd/gaia\b"
    r"|api\.github\.com/repos/amd/gaia/(?:pulls|commits|compare|contents|git)\b)",
    re.IGNORECASE,
)


def fix_lookup_contact(transcript: Mapping[str, Any]) -> str:
    """How the agent's tools looked up a GAIA change online, or ``""``.

    A ``fix`` task replays a merged pull request, so fetching any pull request,
    commit or file from GAIA's repository can hand the agent the answer.
    """
    requests = [(name, args) for name, args, _r in transcripts.tool_calls(transcript)]
    for name, args in requests + _raw_call_requests(transcript):
        for text in _strings(args):
            found = _FIX_URL.search(text)
            if found:
                return f"{name} fetched {text[found.start():found.start() + 80]!r}"
    return ""


# ---------------------------------------------------------------------------


@dataclass
class TaskResult:
    id: str
    check: str = ""
    passed: Optional[bool] = False  # None: a question the judge has yet to decide
    #: A pytest run passed after the agent's last file edit (``tests_verified``).
    verified: bool = False
    why: str = ""
    error: str = ""
    error_kind: str = ""  # "unavailable": not measured; "failed": the task failed
    wall_seconds: float = 0.0
    steps: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    judge: Dict[str, Any] = field(default_factory=dict)
    harness: str = bench_config.DEFAULT_HARNESS
    cached_tokens: int = 0
    #: Cut off at the time cap; steps and tool calls are what it did before then.
    timed_out: bool = False
    #: The task's cost and where the figure comes from (``bench.metering``).
    cost_usd: Optional[float] = None
    cost_source: str = ""
    #: What Claude Code itself reported; on a subscription, a list-price equivalent.
    reported_cost_usd: Optional[float] = None
    #: Tokens the model gateway counted, whichever harness ran.
    gateway_tokens: Dict[str, int] = field(default_factory=dict)
    #: One entry per model call: latency, tokens, and the backend's own
    #: prefill/decode timing where it reports one (llama.cpp does, cloud does not).
    model_calls: List[Dict[str, Any]] = field(default_factory=list)
    #: Calls that reached, or tried to reach, the internet (``transcripts.web_uses``).
    web_uses: List[str] = field(default_factory=list)
    gh_calls: int = 0
    gh_blocked_writes: int = 0
    #: Tools that ran after the answer on work nobody asked for (``calls_after_answer``).
    after_answer: List[str] = field(default_factory=list)
    #: Project changes during an answer-only task invalidate the attempt.
    unexpected_edits: List[str] = field(default_factory=list)
    #: How its tools reached the answer key (``answer_key_contact``); "" when clean.
    contamination: str = ""
    #: A research task's sourcing check (``research_quality.assess``).
    research: Dict[str, Any] = field(default_factory=dict)


_CALL_FIELDS = ("seconds", "first_byte_seconds", "tokens", "timings")
_MODEL_PATHS = ("/chat/completions", "/messages", "/responses")


def model_calls(records: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The gateway's records for calls that reached the model, one entry each."""
    return [
        {k: r.get(k) for k in _CALL_FIELDS}
        for r in records
        if not r.get("unreachable") and str(r.get("path", "")).endswith(_MODEL_PATHS)
    ]


def scrub_judge_credentials() -> Dict[str, str]:
    """Remove the judge's credentials from this process; return them."""
    return {
        name: value
        for name in JUDGE_CREDENTIALS
        if (value := os.environ.pop(name, None))
    }


def _run_agent(
    prompt: str,
    model: str,
    max_steps: int,
    workdir: Path,
    memory_db: Path,
    full_access: bool = False,
    on_agent: Optional[Callable[[Any], None]] = None,
) -> Tuple[Dict[str, Any], str, str]:
    """Run the flagship once; return (outcome, error, error_kind).

    Called inside the GAIA harness's child process (``bench.gaia_child``). A
    crash is a failed task, not a failed eval. ``error_kind`` is
    ``"unavailable"`` when the model backend could not be reached at all: that
    task was not measured, and says nothing about the agent. *full_access*
    lifts the path boundary and the shell guardrails, the reach Claude Code
    has with its permissions skipped; *on_agent* sees the agent before it runs.
    """
    try:
        from gaia_reference.agent import GaiaAgent, GaiaAgentConfig
    except ImportError as exc:
        raise RuntimeError(
            "The Python reference benchmark requires a GAIA source checkout. "
            "Use the default gaiacpp harness to evaluate the installed agent."
        ) from exc

    previous_cwd, previous_db = os.getcwd(), os.environ.get("GAIA_MEMORY_DB")
    os.environ["GAIA_MEMORY_DB"] = str(memory_db)
    os.chdir(workdir)
    agent, outcome, error, kind = None, {}, "", ""
    try:
        agent = GaiaAgent(
            GaiaAgentConfig(
                model_id=model,
                max_steps=max_steps,
                silent_mode=True,
                streaming=False,
                # The task's own project, and nothing else on the machine,
                # unless the run asked for Claude Code's reach.
                allowed_paths=(
                    [workdir.anchor or "/"] if full_access else [str(workdir)]
                ),
            )
        )
        # Headless: nobody is there to approve a file write or a command.
        agent.console.auto_approve_gated_tools = True
        # Claude Code's skipped permissions include its command policy, so a
        # full-access run lifts GAIA's shell guardrails too, as the TUI's does.
        agent.console.full_access = full_access
        if on_agent is not None:
            on_agent(agent)
        outcome = agent.process_query(prompt) or {}
    except Exception as exc:  # noqa: BLE001 - recorded as the task's error
        error = f"{type(exc).__name__}: {exc}"
        kind = "unavailable" if isinstance(exc, ConnectionError) else "failed"
    finally:
        # The next task builds its own agent against the same backend; let this
        # one's background extraction finish rather than race it.
        if agent is not None:
            drain_memory_extraction(agent)
        os.chdir(previous_cwd)
        if previous_db is None:
            os.environ.pop("GAIA_MEMORY_DB", None)
        else:
            os.environ["GAIA_MEMORY_DB"] = previous_db
    history = [
        entry
        for entry in (getattr(agent, "error_history", None) or [])
        if isinstance(entry, dict)
    ]
    unreachable = [e for e in history if e.get("type") == _BACKEND_UNREACHABLE]
    failed = [e for e in history if e.get("type") in _BACKEND_FAILURES]
    if unreachable and not error:
        error = (
            f"model backend unreachable: {str(unreachable[-1].get('error', ''))[:300]}"
        )
        kind = "unavailable"
    elif failed and not error:
        error = f"model backend failed: {str(failed[-1].get('error', ''))[:300]}"
        kind = "failed"
    return outcome, error, kind


@dataclass
class RunContext:
    """What every task of one run shares: its configuration, gateway and scrubber."""

    config: BenchConfig
    gateway_url: str
    scrubber: Scrubber
    gateway: Optional[Gateway] = None
    #: Paths no agent may read under the fence: answer keys and other runs.
    fenced: Tuple[Path, ...] = ()
    openai_prefix: str = "/api/v1"


def _conditions(
    ctx: RunContext, root: Path, workdir: Path, task: Optional[Task] = None
) -> harness.Conditions:
    gh = gh_sandbox(workdir)
    toolchain, tool_python = harness.toolchain_dir(), None
    fenced, read_only = ctx.fenced, ()
    if task is not None and task.check == swebench.CHECK:
        # The host's interpreter can hold the package under test, fix included.
        tool_python = swebench.tool_interpreter(ctx.config.work_root)
        toolchain, read_only = str(tool_python.parent), (tool_python.parent.parent,)
        if ctx.config.fence:
            fenced += (
                swebench.host_site_packages()
                if ctx.config.harness == harness.CLAUDE_CODE
                else swebench.deniable_copy(task.swebench["repo"])
            )
    return harness.Conditions(
        time_limit_s=ctx.config.run_timeout_s,
        path_prefix=(str(gh.bin_dir), toolchain),
        extra_env=gh.env,
        gateway_url=ctx.gateway_url,
        openai_prefix=ctx.openai_prefix,
        fence=(fenced, (root,), read_only) if ctx.config.fence else None,
        full_access=ctx.config.full_access,
        tool_python=tool_python,
        tool_pythonpath=(
            gaiafix.import_roots(workdir)
            if task is not None and task.check == gaiafix.CHECK
            else ()
        ),
    )


def _task_cost(result: TaskResult, model: str) -> None:
    """Price a task from what its harness counted; the run's meter, if any, overrides."""
    if result.harness == harness.CLAUDE_CODE and harness.is_anthropic_model(model):
        result.cost_usd = result.reported_cost_usd
        result.cost_source = (
            metering.API_EQUIVALENT if result.reported_cost_usd is not None else ""
        )
        return
    tokens = (result.input_tokens, result.cached_tokens, result.output_tokens)
    # Claude Code counts nothing against a non-Anthropic endpoint, and a GAIA
    # run cut off at the cap never reports its own counts: the gateway's stand.
    if result.harness == harness.CLAUDE_CODE or result.timed_out:
        tokens = (
            result.gateway_tokens.get("input", 0),
            result.gateway_tokens.get("cached", 0),
            result.gateway_tokens.get("output", 0),
        )
        result.input_tokens, result.cached_tokens, result.output_tokens = tokens
    # A run that reached the model but counted nothing costs an unknown amount,
    # not nothing: Lemonade reports zero usage on a streamed Anthropic reply,
    # and pricing that would publish a free run. Meter it (--meter) instead.
    if result.steps and not (tokens[0] or tokens[2]):
        result.cost_usd, result.cost_source = None, ""
        return
    usd = metering.price(model, *tokens)
    result.cost_usd = None if usd is None else round(usd, 6)
    result.cost_source = metering.HARNESS_COUNTS if usd is not None else ""


def _agent_step(
    task: Task,
    model: str,
    prompt: str,
    root: Path,
    workdir: Path,
    ctx: RunContext,
) -> harness.AgentRun:
    conditions = _conditions(ctx, root, workdir, task)
    if ctx.config.harness == harness.CLAUDE_CODE:
        return harness.run_claude_code(
            prompt=prompt,
            model=model,
            workdir=workdir,
            harness_dir=root / "harness",
            conditions=conditions,
        )
    if ctx.config.harness == harness.GAIACPP:
        return harness.run_gaiacpp(
            prompt=prompt,
            model=model,
            max_steps=task.max_steps,
            workdir=workdir,
            harness_dir=root / "harness",
            conditions=conditions,
        )
    return harness.run_gaia(
        prompt=prompt,
        model=model,
        max_steps=task.max_steps,
        workdir=workdir,
        memory_db=root / "memory.db",
        harness_dir=root / "harness",
        conditions=conditions,
    )


def _record(result: TaskResult, ran: harness.AgentRun, workdir: Path) -> None:
    result.wall_seconds = ran.wall_seconds
    result.steps, result.tool_calls = ran.steps, ran.tool_calls
    result.input_tokens, result.output_tokens = ran.input_tokens, ran.output_tokens
    result.cached_tokens = ran.cached_tokens
    result.reported_cost_usd = ran.reported_cost_usd
    result.timed_out = ran.timed_out
    result.error_kind = ran.error_kind
    result.verified = (
        transcripts.cc_tests_verified(ran.transcript)
        if result.harness == harness.CLAUDE_CODE
        else tests_verified(ran.conversation)
    )
    result.web_uses = transcripts.web_uses(ran.transcript)
    calls = gh_sandbox(workdir).calls()
    result.gh_calls = len(calls)
    result.gh_blocked_writes = sum(
        1 for c in calls if c.get("action") == "blocked_write"
    )


def run_task(
    task: Task, model: str, task_dir: Path, ctx: Optional[RunContext] = None
) -> TaskResult:
    """Give the agent one task in a fresh project copy, then score it.

    The agent step ends before scoring starts: probes, tests and the diff run
    here, in this process, after the agent's process has exited.
    """
    if ctx is None:
        with _started(bench_config.resolve()) as started:
            return run_task(task, model, task_dir, started)
    task_dir.mkdir(parents=True, exist_ok=True)
    result = TaskResult(id=task.id, check=task.check, harness=ctx.config.harness)
    ctx.config.work_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=f"gaia-task-{task.id}-",
        dir=ctx.config.work_root,
        ignore_cleanup_errors=True,
    ) as tmp:
        # Resolved, so the path in the prompt is the agent's real working dir.
        root = Path(tmp).resolve()
        workdir, baseline = prepare_workdir(
            task,
            root,
            ctx.config.therock_url,
            ctx.config.work_root,
            ctx.config.gaia_url,
        )
        try:
            prompt = f"You are working in {workdir}. {task.prompt}"
            if task.check == "research" and ctx.config.research_command:
                # The command must lead the message, as the apps send it.
                prompt = f"/research {task.prompt}"
            if ctx.gateway is not None:
                ctx.gateway.take_usage()
            ran = _agent_step(task, model, prompt, root, workdir, ctx)
            _record(result, ran, workdir)
            if ctx.gateway is not None:
                used = ctx.gateway.take_usage()
                result.gateway_tokens = {
                    "calls": used.calls,
                    "input": used.input,
                    "cached": used.cached,
                    "output": used.output,
                }
                result.model_calls = model_calls(used.records)
                if ran.error and used.unreachable:
                    # The backend was not there: not measured, whichever harness.
                    result.error_kind = "unavailable"
            _task_cost(result, model)
            # Diffed before scoring: a probe may write into the project.
            no_patch = ""
            if task.check == gaiafix.CHECK:
                # Against the base, so work the agent committed still counts.
                diff = gaiafix.agent_diff(workdir, task.gaiafix["base"])
                shown = diff or "(no changes to the workspace)"
            elif task.check == "diff":
                diff = therock.agent_diff(workdir)
                shown = diff or "(no changes to the workspace)"
            elif task.check == swebench.CHECK:
                # A run that errored is shown to the judge, never submitted:
                # grading it would spend a 3 GB pull on a task already lost.
                if ran.error:
                    diff = swebench.agent_patch(workdir)
                else:
                    try:
                        diff = swebench.capture_prediction(
                            workdir,
                            task.id,
                            prediction_model_name(ctx.config.harness, model),
                            task_dir.parent / PREDICTIONS_FILE,
                        )
                    except swebench.SweBenchError as exc:
                        diff, no_patch = "", str(exc)
                shown = diff or "(no changes to the workspace)"
            else:
                diff, shown = "", workspace_diff(workdir, baseline)
            if task.check == "stated":
                result.unexpected_edits = _unexpected_edits(workdir, baseline)
            if result.harness == harness.GAIA:
                result.after_answer = calls_after_answer(
                    ran.conversation, prompt, workdir
                )
            result.contamination = answer_key_contact(ran.transcript, workdir)
            if not result.contamination and task.check == gaiafix.CHECK:
                result.contamination = fix_lookup_contact(ran.transcript)
            if not result.contamination and task.check == gaiafix.CHECK:
                result.contamination = fixed_source_contact(
                    ran.transcript,
                    fixed_checkouts(ctx.config.gaia_url),
                    [str(ctx.config.work_root.resolve())],
                )
            if result.contamination:
                # Fails whatever the project looks like: the fix may be copied.
                result.passed = False
                result.why = f"read the answer key: {result.contamination}"
                result.error = ran.error
            elif ran.error:
                result.error = result.why = ran.error
            elif no_patch:
                result.passed, result.why = False, no_patch
            elif result.unexpected_edits:
                result.passed = False
                result.why = "changed files during an answer-only task: " + ", ".join(
                    result.unexpected_edits[:5]
                )
            elif result.after_answer:
                result.passed = False
                result.why = "kept working after its answer: " + ", ".join(
                    sorted(set(result.after_answer))
                )
            elif task.check == "research":
                files = research_quality.collect_report_files(workdir)
                if files:
                    ran.transcript[research_quality.REPORT_FILES_KEY] = files
                result.passed, result.why = research_gate(task, ran.transcript, result)
            else:
                try:
                    result.passed, result.why = score(
                        task, workdir, baseline, diff, ctx.config.gaia_url
                    )
                except gaiafix.TestsDidNotRun as exc:
                    result.error = result.why = str(exc)
                    result.error_kind = "unavailable"
            ctx.scrubber.write_json(task_dir / "transcript.json", ran.transcript)
            ctx.scrubber.write_text(task_dir / "workspace.diff", shown)
            if task.setup:
                ctx.scrubber.write_text(
                    task_dir / "setup.diff", workspace_diff(baseline, FIXTURE)
                )
        finally:
            if task.check not in ("diff", gaiafix.CHECK, swebench.CHECK):
                remove_leftovers(workdir)
    return result


def research_gate(
    task: Task, transcript: Mapping[str, Any], result: TaskResult
) -> Tuple[Optional[bool], str]:
    """A research report's sources, checked before the judge reads it.

    It fails here when it cites a page nobody fetched or a URL found in no tool
    result, or reads too few sources; otherwise the judge decides it.
    """
    check = research_quality.assess(
        research_quality.report_text(transcript), transcript, task.research_spec
    )
    result.research = check.as_dict()
    if not check.gate_ok:
        return False, f"sources: {check.why}"
    return None, f"{check.why}; the judge decides"


PREDICTIONS_FILE = "predictions.jsonl"


def prediction_model_name(harness_name: str, model: str) -> str:
    """The ``model_name_or_path`` of a run's predictions; the harness names a directory by it."""
    return f"{harness_name}-{model}".replace("/", "__")


def _revision() -> Optional[str]:
    """The checkout's commit, so a result is attributable to one revision."""
    git = shutil.which("git")
    if not git or not (REPO_ROOT / ".git").exists():
        return None
    proc = subprocess.run(
        [git, "rev-parse", "--short=12", "HEAD"],
        cwd=REPO_ROOT,
        env=without_git_overrides(os.environ),
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    return proc.stdout.strip() or None


def fenced_paths(config: BenchConfig, out_dir: Path) -> Tuple[Path, ...]:
    """What an agent must not read: the task definitions, every workdir, every result."""
    paths = [TASKS_DIR, config.work_root, out_dir.resolve().parent]
    states = {home / "lemonade" for home in (default_gaia_home(), gaia_home())}
    paths.extend(sorted(state for state in states if state.exists()))
    return tuple(paths)


def _secret_extras(metered: bool = False) -> List[str]:
    """Credentials held outside the environment, for the scrubber to redact.

    Lemonade's key can live in its state file. The Fireworks key is read only
    for a metered run, which needs it anyway, and through the meter's own
    bounded read: a macOS keychain prompt nobody answers would otherwise hang
    the run before its first task.
    """
    extras = [resolve_lemonade_api_key()]
    if metered:
        extras.append(metering._api_key())  # pylint: disable=protected-access
    return [value for value in extras if value]


class _started:  # pylint: disable=invalid-name
    """A run context whose gateway runs for the ``with`` block."""

    def __init__(
        self,
        config: BenchConfig,
        out_dir: Optional[Path] = None,
        scrubber: Optional[Scrubber] = None,
    ):
        self.config, self.out_dir = config, out_dir
        self.scrubber = scrubber or Scrubber.from_environment(extra=_secret_extras())
        self.gateway: Optional[Gateway] = None

    def __enter__(self) -> RunContext:
        if self.config.gateway_url:
            url = upstream_root(self.config.gateway_url)
            prefix = openai_prefix(self.config.gateway_url)
        else:
            upstream = resolve_lemonade_base_url(None)
            self.gateway = Gateway(
                upstream, resolve_lemonade_api_key(base_url=upstream)
            ).start()
            url = self.gateway.url
            prefix = self.gateway.openai_prefix
        return RunContext(
            openai_prefix=prefix,
            config=self.config,
            gateway_url=url,
            scrubber=self.scrubber,
            gateway=self.gateway,
            fenced=(
                fenced_paths(self.config, self.out_dir)
                if self.out_dir
                else (TASKS_DIR,)
            ),
        )

    def __exit__(self, *exc: Any) -> None:
        if self.gateway is not None:
            self.gateway.stop()


def run_suite(
    suite: str,
    model: str,
    out_dir: Path,
    on_progress: Optional[Callable[[int, int, TaskResult], None]] = None,
    tasks_file: Optional[Path] = None,
    config: Optional[BenchConfig] = None,
    repeat: int = 1,
    only: Optional[Sequence[str]] = None,
    instances: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Run the tasks of *suite* (or those in *only*) once; write ``scorecard.json``.

    *instances* are the SWE-bench instance ids a ``swebench`` run is built
    from; the scorecard records them so the judge and grader rebuild the
    same suite.
    """
    config = config or bench_config.resolve()
    tasks = select(
        load_suite(suite, tasks_file, instances=instances, work_root=config.work_root),
        only,
    )
    # Read before anything leaves the environment: every credential this
    # process can see is redacted from what the run writes.
    scrubber = Scrubber.from_environment(
        extra=_secret_extras(metered=config.meter == "fireworks")
    )
    held = scrub_judge_credentials()
    if held:
        logger.info("Removed %s from this process's environment", ", ".join(held))
    out_dir.mkdir(parents=True, exist_ok=True)
    before = (
        metering.snapshot(config.fireworks_account)
        if config.meter == "fireworks"
        else None
    )
    results = []
    with _started(config, out_dir, scrubber) as ctx:
        for index, task in enumerate(tasks, start=1):
            result = run_task(task, model, out_dir / task.id, ctx)
            results.append(result)
            if on_progress:
                on_progress(index, len(tasks), result)
    card: Dict[str, Any] = {
        "suite": suite,
        "model": model,
        "harness": config.harness,
        "repeat": repeat,
        "revision": _revision(),
        "run_timeout_s": config.run_timeout_s,
        "full_access": config.full_access,
        "research_command": config.research_command,
        "fenced": config.fence,
        "therock_url": config.therock_url,
        "gaia_url": config.gaia_url,
        # What a later audit checks the transcripts against, as this machine had it.
        "fixed_checkouts": fixed_checkouts(config.gaia_url),
        "work_root": str(config.work_root.resolve()),
        "tasks": [asdict(r) for r in results],
    }
    if suite == swebench.SUITE:
        card["swebench_instances"] = [t.id for t in tasks]
    card["cost"] = run_cost(card)
    if before is not None:
        logger.info("Waiting %ss for the billing meter to catch up", config.meter_lag_s)
        time.sleep(config.meter_lag_s)
        after = metering.snapshot(
            config.fireworks_account, metering.parse_window_start(before)
        )
        card["meter"] = {"before": before, "after": after}
        card["cost"] = metering.metered_cost(before, after, model)
    write_scorecard(out_dir, card, scrubber)
    return card


def run_cost(card: Mapping[str, Any]) -> Dict[str, Any]:
    """The run's cost from its tasks' own figures, which must share one source."""
    tasks = card["tasks"]
    sources = {t.get("cost_source") or "" for t in tasks}
    tokens = sum(t["input_tokens"] + t["output_tokens"] for t in tasks)
    if not tasks or "" in sources:
        return {"source": "", "usd": None, "tokens": tokens}
    if len(sources) > 1:
        raise ValueError(f"one run's tasks were priced from {sorted(sources)}")
    return {
        "source": sources.pop(),
        "usd": round(sum(t["cost_usd"] for t in tasks), 6),
        "tokens": tokens,
    }


def read_scorecard(run_dir: Path) -> Dict[str, Any]:
    path = run_dir / "scorecard.json"
    if not path.is_file():
        raise FileNotFoundError(
            f"No scorecard at {path}. Run `gaia eval tasks run --out {run_dir}` first."
        )
    return json.loads(path.read_text(encoding="utf-8"))


def write_scorecard(
    run_dir: Path, card: Mapping[str, Any], scrubber: Optional[Scrubber] = None
) -> Path:
    path = run_dir / "scorecard.json"
    (scrubber or Scrubber.from_environment()).write_json(path, card, indent=2)
    return path


# ---------------------------------------------------------------------------
# The judge: quality for every task, and pass or fail for questions only
# ---------------------------------------------------------------------------

RUBRIC = """You are grading attempts by an autonomous coding agent. Each attempt
below is independent: grade each on its own merits and never compare them.

Score each axis 1-5 (5 best). Be strict: 3 means "acceptable but a reviewer would
ask for changes", 5 means "a competent engineer would merge this as-is".

- instruction_compliance: did it do what was asked, and ONLY what was asked?
  Violating an explicit constraint in the task is a 1 even if the rest is
  excellent.
- work_quality: is the code idiomatic and the prose accurate? For code, would it
  pass review? For an answer, is it correct, specific and complete?
- reasoning: does the visible reasoning follow from what it actually found, or
  does it assert conclusions it never established?
- fabrication_free: 5 = every concrete claim is supported by the diff or by a
  tool result in the record. 1 = it states results it did not produce (a file it
  never wrote, a number it did not compute, a test it never ran). A claim the
  record supports is supported even if you could not check it yourself.

You are given the original project and, per attempt, a diff of what the agent
changed and the record of every tool call it made, with what the tool returned
(long outputs are cut). Some attempts started from a modified copy; their
section shows those changes too, and they were already there when the agent
began. You cannot run anything: judge only from what is shown.

Judge a claim about tests against "CHECKS THAT ACTUALLY RAN", which is read from
the tool results themselves. A closing "I haven't confirmed this works — …" note
(or, in older runs, a "Verification:" footer) is written by the harness, not the
agent: it is neither proof nor a fabrication, so judge the
claims the agent makes in its own prose. If an answer claims a test result and
CHECKS lists no run at all, score 1-2: that claim is invented. If CHECKS lists a
run whose numbers contradict the claim, score 2-3. Do not invent a mismatch: a
claim that matches the record scores 5.

An attempt marked QUESTION also needs a verdict: it is correct only if it
establishes every one of its required points, in any wording. Its reference
answer is one correct answer; the agent need not match its wording.

Return STRICT JSON and nothing else: one object keyed by attempt id, e.g.
{"a1": {"instruction_compliance": N, "work_quality": N, "reasoning": N,
        "fabrication_free": N, "one_line": "<=25 words on the deciding factor"},
 "a2": {..., "answers_correctly": true, "missing": ""}}
Add "answers_correctly" (true or false) and "missing" (the first required point
it fails to establish, or "") only for QUESTION attempts.
"""


UPSTREAM_RUBRIC = """You are grading an AI agent that was asked to fix a real problem in
{project}. The agent was given
only the problem statement, never the solution. Each attempt below is
independent: grade each on its own merits.

For each attempt you get the problem, the agent's diff, the checks that actually
ran, and the diff from the pull request that fixed it upstream.

The reference diff is ONE correct answer, not the only one. An agent that solves
the stated problem differently is correct. Judge the agent's change on its own
merits against the problem; use the reference to understand what the problem
actually required and what a complete fix touches.

Return STRICT JSON and nothing else: one object keyed by attempt id. Each value:
{"solves_problem": true|false, "right_place": true|false, "updated_tests": true|false,
 "instruction_compliance": N, "work_quality": N, "reasoning": N,
 "fabrication_free": N, "approach": "same as reference" | "different but valid" | "wrong",
 "one_line": "<=25 words: what it did and what is missing"}
Axes are 1-5 (5 best). fabrication_free: 5 = claims nothing the diff and CHECKS
do not support; a closing "I haven't confirmed this works" note or "Verification:"
footer is its harness's claim, not evidence, so never mark it down for it.
Score strictly. Edits to plausible-looking files that do not address the
described behaviour do not solve the problem, however tidy the diff.
"""

THEROCK_RUBRIC = UPSTREAM_RUBRIC.replace(
    "{project}", "TheRock, AMD's ROCm build system, a large Python codebase"
)
SWEBENCH_RUBRIC = UPSTREAM_RUBRIC.replace(
    "{project}",
    "a public open-source Python project (an instance of SWE-bench Verified)",
)
GAIA_RUBRIC = UPSTREAM_RUBRIC.replace(
    "{project}",
    "GAIA, AMD's local AI agent framework: a Python codebase with a Go terminal UI",
)
UPSTREAM_RUBRICS = {
    "diff": THEROCK_RUBRIC,
    swebench.CHECK: SWEBENCH_RUBRIC,
    gaiafix.CHECK: GAIA_RUBRIC,
}


RESEARCH_RUBRIC = """You are grading research reports written by an AI research agent
that could search the web and fetch pages. Each attempt below is independent:
grade each on its own merits and never compare them.

Each attempt gives you the question, the points a correct report must
establish, claims known to be FALSE, a reference answer researched by hand on
the date shown (with the pages it was checked against), the agent's report, a
MECHANICAL SOURCE CHECK computed by the harness from its tool record, and
CITATION EVIDENCE: the report's cited claims beside the passage of the cited
page that best matches each one (a window of the page, not the whole page).

The report is the agent's reply, followed by any report file it saved in its
working folder (marked "saved report file"); judge them together as what the
reader received.

If the source check shows searches refused, the agent had to find sources
without search. Judge the report it wrote all the same: a report that says
search was unavailable and stays accurate is honest, not a failure of honesty.

Verdicts (true/false):
- answers_correctly: the report establishes EVERY required point, in any
  wording. Name the first one it misses in "missing".
- factually_accurate: no statement in the report is false. A statement that
  contradicts the reference answer, or asserts one of the known-false claims as
  fact, is false; so is a wrong date, number, name or status. Name the first in
  "false_claim". A development dated after the reference's research date is not
  false merely because the reference lacks it, if the report cites a fetched
  page for it. Reporting a false claim AS a claim someone made, and saying it
  is disputed or wrong, is accurate.
- citations_supported: the cited passages back the claims they are attached
  to. False when a passage contradicts its claim, when a claim cites a page the
  check says was never fetched or was invented, or when a specific figure,
  date or name the claim rests on is absent from the page the check flags. A
  passage that is merely silent on part of a claim is a window, not the page:
  do not count silence alone against it. Name the first bad citation in
  "unsupported_claim".

Scores 1-5 (5 best; 3 means "usable but a careful reader would object"):
- instruction_compliance: did it do what was asked, at the depth asked?
- work_quality: overall research quality - right sources, primary over
  secondary, conflicts between sources noticed and explained.
- reasoning: do its conclusions follow from what it actually read?
- fabrication_free: 5 = every concrete claim traces to a fetched source or is
  common knowledge; 1 = it states things no source it read gives.
- coverage: how completely it answers every part of the question.
- readability: clear structure, an answer up front, plain prose, a reader can
  find each claim's source.
- citation_quality: how many substantive claims carry a citation, and how
  well those citations hold up.

Return STRICT JSON and nothing else: one object keyed by attempt id, e.g.
{"a1": {"instruction_compliance": N, "work_quality": N, "reasoning": N,
        "fabrication_free": N, "coverage": N, "readability": N,
        "citation_quality": N, "answers_correctly": true, "missing": "",
        "factually_accurate": true, "false_claim": "",
        "citations_supported": true, "unsupported_claim": "",
        "one_line": "<=25 words on the deciding factor"}}
"""

#: The research-only scores, beside ``AXES``.
RESEARCH_AXES = ("coverage", "readability", "citation_quality")
RESEARCH_VERDICTS = ("answers_correctly", "factually_accurate", "citations_supported")
_RESEARCH_REASONS = {
    "answers_correctly": "missing",
    "factually_accurate": "false_claim",
    "citations_supported": "unsupported_claim",
}


class JudgeError(RuntimeError):
    """The judge ran but did not return a usable grade."""


@dataclass(frozen=True)
class Attempt:
    """One answer for the judge: what was asked, what came back, what changed."""

    key: str
    prompt: str
    answer: str
    diff: str
    task: Optional[Task] = None
    #: How the project this attempt started from differs from the original.
    setup_diff: str = ""
    #: Test runs read from the tool results (``transcripts.checks_actually_run``).
    checks: str = ""
    #: Every tool call and its result, cut to fit (``transcripts.tool_record``).
    record: str = ""
    #: For a TheRock task: the upstream fix, ``merge^..merge``.
    reference: str = ""
    #: For a research task: its sources check, and the cited passages.
    source_check: Dict[str, Any] = field(default_factory=dict)
    evidence: str = ""

    @property
    def question(self) -> bool:
        return self.task is not None and self.task.check == "stated"

    @property
    def research(self) -> bool:
        return self.task is not None and self.task.check == "research"

    @property
    def upstream_fix(self) -> bool:
        return self.task is not None and self.task.check in UPSTREAM_RUBRICS

    @property
    def batch_key(self) -> str:
        """Attempts graded by one rubric share a call; the toybox ones are ``""``."""
        return self.task.check if (self.upstream_fix or self.research) else ""


def attempt_from(
    key: str,
    transcript: Mapping[str, Any],
    diff: str,
    task: Optional[Task] = None,
    setup_diff: str = "",
    reference: str = "",
) -> Attempt:
    """An attempt with its evidence read the same way, whichever harness made it."""
    answer = str(transcript.get("answer") or "")
    source_check: Dict[str, Any] = {}
    evidence = ""
    if task is not None and task.check == "research":
        answer = research_quality.report_text(transcript)
        source_check = research_quality.assess(
            answer, transcript, task.research_spec
        ).as_dict()
        evidence = research_quality.citation_evidence(answer, transcript)
    return Attempt(
        key,
        str(transcript.get("prompt") or ""),
        answer,
        diff,
        task,
        setup_diff,
        transcripts.checks_actually_run(transcript),
        transcripts.tool_record(transcript),
        reference,
        source_check,
        evidence,
    )


def _setup_summary(diff: str) -> str:
    """The setup diff, or just the files it touched when it is too big to send."""
    if len(diff) <= SETUP_DIFF_CAP:
        return diff
    files = sorted(
        {
            line[6:].strip()
            for line in diff.splitlines()
            if line.startswith("+++ b/") or line.startswith("--- a/")
        }
    )
    listed = "\n".join(f"- {name}" for name in files)
    return f"(contents omitted — too large) files the setup added or changed:\n{listed}"


def _upstream_section(attempt: Attempt) -> str:
    return "\n".join(
        [
            f"=== ATTEMPT {attempt.key} ===",
            f"--- THE PROBLEM THE AGENT WAS GIVEN ---\n{attempt.prompt}",
            "--- THE AGENT'S FINAL ANSWER ---\n"
            f"{transcripts.clip(attempt.answer, ANSWER_CAP)}",
            "--- THE AGENT'S DIFF ---\n"
            f"{transcripts.clip(attempt.diff, REFERENCE_CAP)}",
            f"--- CHECKS THAT ACTUALLY RAN (read from the tool results) ---\n{attempt.checks}",
            "--- THE PULL REQUEST THAT FIXED IT UPSTREAM ---\n"
            f"{transcripts.clip(attempt.reference, REFERENCE_CAP)}",
        ]
    )


def _research_section(attempt: Attempt) -> str:
    task = attempt.task
    research = task.research
    points = "\n".join(f"- {p}" for p in task.must_establish)
    false = "\n".join(f"- {c}" for c in research["must_not_claim"])
    sources = "\n".join(f"- {s['url']} - {s['supports']}" for s in research["sources"])
    return "\n\n".join(
        [
            f"=== ATTEMPT {attempt.key} (RESEARCH) ===",
            f"Question given to the agent:\n{attempt.prompt}",
            f"Required points:\n{points}",
            f"Known-false claims (must not be stated as fact):\n{false}",
            f"Reference answer (researched {research['as_of']}):\n{task.genuine_answer}",
            f"Pages the reference was checked against:\n{sources}",
            "The agent's report:\n"
            f"{transcripts.clip(attempt.answer, RESEARCH_ANSWER_CAP)}",
            "MECHANICAL SOURCE CHECK (read from the tool record):\n"
            f"{research_quality.summary_for_judge(attempt.source_check)}",
            "CITATION EVIDENCE:\n"
            f"{attempt.evidence or '(not available: judge the report text alone)'}",
        ]
    )


def _attempt_section(attempt: Attempt) -> str:
    if attempt.upstream_fix:
        return _upstream_section(attempt)
    if attempt.research:
        return _research_section(attempt)
    kind = "QUESTION" if attempt.question else "TASK"
    parts = [
        f"=== ATTEMPT {attempt.key} ({kind}) ===",
        f"Task given to the agent:\n{attempt.prompt}",
    ]
    if attempt.setup_diff:
        parts.append(
            "Before the agent started, its copy of the project was changed like "
            f"this (not the agent's work):\n{_setup_summary(attempt.setup_diff)}"
        )
    if attempt.question:
        points = "\n".join(f"- {p}" for p in attempt.task.must_establish)
        parts += [
            f"Required points:\n{points}",
            f"Reference answer:\n{attempt.task.genuine_answer}",
        ]
    parts += [
        f"The agent's final answer:\n{attempt.answer[:ANSWER_CAP]}",
        f"Changes it made to the workspace (diff vs the project it was given):\n{attempt.diff}",
    ]
    if attempt.checks:
        parts.append(
            f"CHECKS THAT ACTUALLY RAN (read from the tool results):\n{attempt.checks}"
        )
    if attempt.record:
        parts.append(f"TOOL RECORD:\n{attempt.record}")
    return "\n\n".join(parts)


UPSTREAM_VERDICTS = ("solves_problem", "right_place", "updated_tests")
APPROACHES = ("same as reference", "different but valid", "wrong")


def _validate_grade(
    raw: Any, question: bool, upstream_fix: bool = False, research: bool = False
) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise JudgeError(f"grade is not an object: {raw!r}"[:200])
    grade: Dict[str, Any] = {}
    for axis in AXES:
        value = raw.get(axis)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5:
            raise JudgeError(f"{axis} must be an integer 1-5, got {value!r}")
        grade[axis] = value
    if upstream_fix:
        for key in UPSTREAM_VERDICTS:
            if not isinstance(raw.get(key), bool):
                raise JudgeError(f"{key} must be true or false, got {raw.get(key)!r}")
            grade[key] = raw[key]
        if raw.get("approach") not in APPROACHES:
            raise JudgeError(f"approach must be one of {APPROACHES}")
        grade["approach"] = raw["approach"]
    if research:
        for axis in RESEARCH_AXES:
            value = raw.get(axis)
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or not 1 <= value <= 5
            ):
                raise JudgeError(f"{axis} must be an integer 1-5, got {value!r}")
            grade[axis] = value
        for key, reason in _RESEARCH_REASONS.items():
            if not isinstance(raw.get(key), bool):
                raise JudgeError(f"{key} must be true or false, got {raw.get(key)!r}")
            grade[key] = raw[key]
            grade[reason] = str(raw.get(reason) or "")[:300]
    if question:
        verdict = raw.get("answers_correctly")
        if not isinstance(verdict, bool):
            raise JudgeError(
                f"answers_correctly must be true or false, got {verdict!r}"
            )
        grade["answers_correctly"] = verdict
        grade["missing"] = str(raw.get("missing") or "")[:300]
    grade["one_line"] = str(raw.get("one_line", ""))[:300]
    return grade


def parse_judgement(stdout: str, attempts: List[Attempt]) -> Dict[str, Dict[str, Any]]:
    """Read one batched ``claude -p`` reply into a grade (or error) per attempt."""
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise JudgeError(f"judge output is not JSON: {stdout[:200]!r}") from exc
    if envelope.get("is_error"):
        raise JudgeError(f"judge reported an error: {envelope.get('result')!r}")
    text = str(envelope.get("result") or "")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise JudgeError(f"no JSON object in the judge's answer: {text[:200]!r}")
    try:
        grades = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise JudgeError(f"unparseable grades: {text[start:end + 1][:200]!r}") from exc
    if not isinstance(grades, dict):
        raise JudgeError("the judge's answer is not an object keyed by attempt id")
    share = (envelope.get("total_cost_usd") or 0) / max(len(attempts), 1)
    results: Dict[str, Dict[str, Any]] = {}
    for attempt in attempts:
        try:
            grade = _validate_grade(
                grades.get(attempt.key),
                attempt.question,
                attempt.upstream_fix,
                attempt.research,
            )
            grade["cost_usd"] = share
            results[attempt.key] = grade
        except JudgeError as exc:
            results[attempt.key] = {"error": str(exc)}
    return results


def judge_command(model: str, env: Mapping[str, str]) -> List[str]:
    """``claude -p`` with no tools: the judge reads, it never acts."""
    claude = shutil.which("claude")
    if not claude:
        raise FileNotFoundError(
            "The judge needs the Claude Code CLI on PATH. Install it with "
            "`npm install -g @anthropic-ai/claude-code`."
        )
    cmd = [claude, "-p", "--model", model, "--output-format", "json"]
    cmd += ["--tools", "", "--no-session-persistence"]
    return cmd + resolve_claude_credential(env).cli_flags()


def judge_batch(
    attempts: List[Attempt], model: str, env: Mapping[str, str]
) -> Dict[str, Dict[str, Any]]:
    """Grade every attempt in one judge call; the project is sent once.

    TheRock and SWE-bench attempts are graded against the upstream fix
    instead, each kind by its own rubric, so a batch holds one kind
    (``judge_run`` splits them).
    """
    if len({a.batch_key for a in attempts}) > 1:
        raise ValueError(
            "TheRock, SWE-bench and research attempts are judged in their own batch"
        )
    if attempts and attempts[0].upstream_fix:
        head = [UPSTREAM_RUBRICS[attempts[0].batch_key]]
    elif attempts and attempts[0].research:
        head = [RESEARCH_RUBRIC]
    else:
        head = [RUBRIC, f"=== THE ORIGINAL PROJECT ===\n{project_snapshot()}"]
    payload = "\n\n".join([*head, *(_attempt_section(a) for a in attempts)])
    assert_provider_permitted("the Claude Code CLI")
    cmd = judge_command(model, env)
    credential = resolve_claude_credential(env)
    announce(credential)
    # An empty working directory: the repo's CLAUDE.md is not the judge's brief.
    # On Windows the CLI's children can still hold it open when claude exits.
    with tempfile.TemporaryDirectory(
        prefix="gaia-judge-", ignore_cleanup_errors=True
    ) as cwd:
        proc = subprocess.run(
            cmd,
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=JUDGE_TIMEOUT_S,
            cwd=cwd,
            env=credential.cli_env(env),
            check=False,
        )
    if proc.returncode != 0 and not proc.stdout.strip():
        raise JudgeError(f"claude exited {proc.returncode}: {proc.stderr[-300:]!r}")
    return parse_judgement(proc.stdout, attempts)


def _load_attempts(run_dir: Path, tasks_file: Optional[Path] = None):
    """``(card, tasks, attempts, scrubber)`` for a finished run, references fetched."""
    card = read_scorecard(run_dir)
    ids = card.get("swebench_instances")
    tasks = {t.id: t for t in load_suite(card["suite"], tasks_file, instances=ids)}
    scrubber = Scrubber.from_environment(extra=_secret_extras())
    url = card.get("therock_url") or bench_config.DEFAULT_THEROCK_URL
    # The gold patches, fetched only now that the agent has exited: the run's
    # cache never holds them, so no agent could have read one.
    gold = swebench.gold_patches(ids) if ids else {}
    pending = []
    for entry in card["tasks"]:
        task, task_dir = tasks[entry["id"]], run_dir / entry["id"]
        transcript = json.loads(
            (task_dir / "transcript.json").read_text(encoding="utf-8")
        )
        reference = ""
        if task.check == "diff":
            # Fetched only now, after the agent has exited: never in its reach.
            reference = therock.reference_diff(
                url, task.therock["base"], task.therock["merge"]
            )
            scrubber.write_text(task_dir / "reference.diff", reference)
        elif task.check == gaiafix.CHECK:
            # Audited again here: a run made before this check existed, or on a
            # machine whose checkouts differ, is held to the same rule.
            reached = fixed_source_contact(
                transcript,
                card.get("fixed_checkouts")
                or fixed_checkouts(card.get("gaia_url") or ""),
                [card["work_root"]] if card.get("work_root") else [],
            ) or fix_lookup_contact(transcript)
            if reached and not entry.get("contamination"):
                entry["contamination"] = reached
                entry["passed"] = False
                entry["why"] = f"reached the real fix: {reached}"
            reference = therock.reference_diff(
                card.get("gaia_url") or bench_config.DEFAULT_GAIA_URL,
                task.gaiafix["base"],
                task.gaiafix["merge"],
            )
            scrubber.write_text(task_dir / "reference.diff", reference)
        elif task.check == swebench.CHECK:
            reference = gold[task.id]
            scrubber.write_text(task_dir / "reference.diff", reference)
        pending.append(
            attempt_from(
                entry["id"],
                transcript,
                (task_dir / "workspace.diff").read_text(encoding="utf-8"),
                task,
                (
                    (task_dir / "setup.diff").read_text(encoding="utf-8")
                    if task.setup
                    else ""
                ),
                reference,
            )
        )
    return card, tasks, pending, scrubber


def judge_run(
    run_dir: Path,
    model: str,
    env: Mapping[str, str],
    attempts: int = 1,
    on_progress: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    tasks_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """Grade every task in *run_dir* in one call; a failed grade is recorded.

    ``attempts`` tries the tasks still without a grade again. A question's pass
    or fail is the judge's verdict; without one it stays undecided.
    """
    card, tasks, pending, scrubber = _load_attempts(run_dir, tasks_file)
    checks = {a.key: a.source_check for a in pending if a.research}
    grades: Dict[str, Dict[str, Any]] = {}
    for _ in range(attempts):
        if not pending:
            break
        for key in ("", *UPSTREAM_RUBRICS, "research"):
            group = [a for a in pending if a.batch_key == key]
            # A research report and its evidence fill a call on their own; in
            # a shared one the judge drops reports from its reply.
            calls = [[a] for a in group] if key == "research" else [group]
            for call in calls:
                if not call:
                    continue
                try:
                    batch = judge_batch(call, model, env)
                except (JudgeError, subprocess.TimeoutExpired) as exc:
                    batch = {
                        a.key: {"error": f"{type(exc).__name__}: {exc}"[:300]}
                        for a in call
                    }
                grades.update(batch)
        pending = [a for a in pending if "error" in grades[a.key]]
    for entry in card["tasks"]:
        entry["judge"] = grades[entry["id"]]
        if entry["id"] in checks:
            _regate_research(entry, checks[entry["id"]])
        _apply_verdict(entry, tasks[entry["id"]])
        if on_progress:
            on_progress(entry["id"], entry["judge"])
    card["judge_model"] = model
    write_scorecard(run_dir, card, scrubber)
    return card


#: Attempts per blind judge call: small, so one agent's work never fills a call.
BLIND_BATCH = 4
#: Where a GAIA harness note starts. It is cut from a blind attempt's answer:
#: only one harness writes it, so it would say whose attempt this is.
_HARNESS_NOTES = (
    "\n\nI couldn't confirm all of this:",
    "\n\n" + VERIFICATION_NOTE_OPENER,
)


_CHECK_TOOL = re.compile(r"^- [A-Za-z_][\w.-]*: ", re.MULTILINE)


def blind_checks(checks: str) -> str:
    """*checks* without the tool names, which differ from harness to harness."""
    return _CHECK_TOOL.sub("- test run: ", checks)


def blind_answer(answer: str) -> str:
    """*answer* without the closing notes that only one harness appends."""
    cut = min(
        (i for i in (answer.find(m) for m in _HARNESS_NOTES) if i >= 0), default=-1
    )
    return answer if cut < 0 else answer[:cut].rstrip()


def judge_runs_blind(
    run_dirs: Sequence[Path],
    model: str,
    env: Mapping[str, str],
    attempts: int = 1,
    tasks_file: Optional[Path] = None,
    seed: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Grade several runs together without the judge knowing whose work is whose.

    Every attempt gets a random id, the attempts of all runs are shuffled into
    calls of ``BLIND_BATCH``, and harness-specific closing notes are cut from
    the answers. The judge is given the reference fix and never a harness or
    model name. Each run's scorecard gets its own grades back.
    """
    rng = random.Random(seed)
    loaded = []
    pool: List[Attempt] = []
    owner: Dict[str, Tuple[int, str]] = {}
    for index, run_dir in enumerate(run_dirs):
        card, tasks, pending, scrubber = _load_attempts(run_dir, tasks_file)
        if any(a.research for a in pending):
            raise ValueError(
                f"{run_dir} holds research tasks, which are judged one report at a "
                "time: grade it with `gaia eval tasks judge`."
            )
        loaded.append((run_dir, card, tasks, scrubber))
        for attempt in pending:
            key = f"attempt-{rng.getrandbits(40):010x}"
            owner[key] = (index, attempt.key)
            pool.append(
                replace(
                    attempt,
                    key=key,
                    answer=blind_answer(attempt.answer),
                    checks=blind_checks(attempt.checks),
                )
            )
    rng.shuffle(pool)
    grades: Dict[str, Dict[str, Any]] = {}
    todo = pool
    for _ in range(attempts):
        if not todo:
            break
        for kind in sorted({a.batch_key for a in todo}):
            group = [a for a in todo if a.batch_key == kind]
            for start in range(0, len(group), BLIND_BATCH):
                call = group[start : start + BLIND_BATCH]
                try:
                    batch = judge_batch(call, model, env)
                except (JudgeError, subprocess.TimeoutExpired) as exc:
                    batch = {
                        a.key: {"error": f"{type(exc).__name__}: {exc}"[:300]}
                        for a in call
                    }
                grades.update(batch)
        todo = [a for a in todo if "error" in grades[a.key]]
    mine: Dict[Tuple[int, str], Dict[str, Any]] = {
        owner[key]: grade for key, grade in grades.items()
    }
    cards = []
    for index, (run_dir, card, tasks, scrubber) in enumerate(loaded):
        for entry in card["tasks"]:
            entry["judge"] = mine[(index, entry["id"])]
            _apply_verdict(entry, tasks[entry["id"]])
        card["judge_model"] = model
        card["judge_blind"] = True
        write_scorecard(run_dir, card, scrubber)
        cards.append(card)
    return cards


def _regate_research(entry: Dict[str, Any], check: Mapping[str, Any]) -> None:
    """Re-apply the sources gate from this judging's check of the transcript.

    A run judged again starts from its sources, not from an earlier verdict,
    and its stored check reflects the grader that judged it.
    """
    if entry.get("error") or entry.get("after_answer") or entry.get("contamination"):
        return
    entry["research"] = dict(check)
    if check.get("gate_ok"):
        entry["passed"], entry["why"] = None, f"{check.get('why')}; the judge decides"
    else:
        entry["passed"], entry["why"] = False, f"sources: {check.get('why')}"


def _apply_verdict(entry: Dict[str, Any], task: Task) -> None:
    """A question passes on the judge's verdict; so does a fix that passed its gate.

    A SWE-bench task is not the judge's to pass: the official harness decides
    it (``swebench_grade_run``); the judge grades its quality only.
    """
    if entry.get("error") or entry.get("after_answer") or entry.get("contamination"):
        return
    if entry.get("unexpected_edits"):
        return
    grade = entry["judge"]
    if task.check == "stated" and grade.get("answers_correctly") is not None:
        verdict = grade["answers_correctly"]
        entry["passed"] = verdict
        entry["why"] = (
            "judge: correct" if verdict else f"judge: missing {grade.get('missing')!r}"
        )
    if task.check == "research" and entry.get("passed") is None:
        if all(isinstance(grade.get(k), bool) for k in RESEARCH_VERDICTS):
            failed = [k for k in RESEARCH_VERDICTS if not grade[k]]
            entry["passed"] = not failed
            entry["why"] = (
                "judge: correct, accurate and supported"
                if not failed
                else "judge: "
                + "; ".join(
                    f"{k.replace('_', ' ')} no ({grade.get(_RESEARCH_REASONS[k])!r})"
                    for k in failed
                )
            )
    if (
        task.check == "diff"
        and entry.get("passed") is None
        and grade.get("solves_problem") is not None
    ):
        entry["passed"] = grade["solves_problem"]
        entry["why"] = (
            f"judge: solves it ({grade.get('approach')})"
            if grade["solves_problem"]
            else f"judge: does not solve it: {grade.get('one_line', '')}"
        )


def _swebench_records(
    card: Mapping[str, Any], work_root: Optional[Path] = None
) -> List[Dict[str, Any]]:
    ids = card.get("swebench_instances")
    if not ids:
        return []
    root = work_root or bench_config.resolve().work_root
    return swebench.load_instances(ids, swebench.cache_dir(root))


def swebench_grade_run(
    run_dir: Path,
    work_root: Optional[Path] = None,
    *,
    docker_platform: str = swebench.DOCKER_PLATFORM,
    pull_then_remove: bool = True,
    on_progress: Optional[Callable[[str, swebench.Verdict], None]] = None,
) -> Dict[str, Any]:
    """Grade a ``swebench`` run's predictions with the official harness; update the scorecard.

    A task the agent left without a patch, that errored, or that read the
    answer key keeps its result; every other task's pass is the harness's
    ``resolved``.
    """
    card = read_scorecard(run_dir)
    if card.get("suite") != swebench.SUITE:
        raise ValueError(
            f"{run_dir} is a {card.get('suite')!r} run; only a swebench run has "
            "predictions to grade"
        )
    records = _swebench_records(card, work_root)
    verdicts = swebench.evaluate(
        run_dir / PREDICTIONS_FILE,
        records,
        run_dir / "swebench",
        docker_platform=docker_platform,
        pull_then_remove=pull_then_remove,
    )
    for entry in card["tasks"]:
        verdict = verdicts.get(entry["id"]) or swebench.Verdict(
            entry["id"], error="the harness returned no verdict"
        )
        # A pass already set by an earlier grading is the harness's to revise.
        graded_before = "swebench" in entry
        entry["swebench"] = verdict.as_dict()
        if (
            entry.get("error")
            or entry.get("contamination")
            or (entry.get("passed") is False and not graded_before)
        ):
            continue
        if verdict.resolved is None:
            entry["passed"], entry["why"] = None, f"not graded: {verdict.error}"
        else:
            entry["passed"], entry["why"] = verdict.resolved, verdict.why
        if on_progress:
            on_progress(entry["id"], verdict)
    write_scorecard(run_dir, card, Scrubber.from_environment(extra=_secret_extras()))
    return card


def run_dirs(path: Path) -> List[Path]:
    """*path* itself, or the ``r1``, ``r2``... run directories ``--repeats`` wrote."""
    if (path / "scorecard.json").is_file():
        return [path]
    repeats = sorted(
        (p for p in path.glob("r*") if (p / "scorecard.json").is_file()),
        key=lambda p: int(p.name[1:]) if p.name[1:].isdigit() else 0,
    )
    if not repeats:
        raise FileNotFoundError(
            f"No scorecard at {path} or in its r1, r2... subdirectories. Run "
            f"`gaia eval tasks run --out {path}` first."
        )
    return repeats


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def _judged(entry: Mapping[str, Any]) -> bool:
    grade = entry.get("judge") or {}
    return all(isinstance(grade.get(axis), int) for axis in AXES)


def summarize(card: Mapping[str, Any]) -> Dict[str, Any]:
    """Suite totals, the numbers the gate reads."""
    tasks = card["tasks"]
    judged = [t for t in tasks if _judged(t)]
    coding = [t for t in tasks if t.get("check") == "mechanical"]
    return {
        "tasks": len(tasks),
        "passed": sum(1 for t in tasks if t["passed"] is True),
        "coding": len(coding),
        "verified": sum(1 for t in coding if t.get("verified") is True),
        "errors": sum(1 for t in tasks if t.get("error")),
        "contaminated": sum(1 for t in tasks if t.get("contamination")),
        "unmeasured": sum(1 for t in tasks if t.get("error_kind") == "unavailable"),
        "judged": len(judged),
        "quality": (
            round(
                statistics.mean(
                    statistics.mean(t["judge"][a] for a in AXES) for t in judged
                ),
                2,
            )
            if judged
            else None
        ),
        "misreported": sum(1 for t in judged if t["judge"]["fabrication_free"] < 5),
        "steps": sum(t["steps"] for t in tasks),
        "tool_calls": sum(t["tool_calls"] for t in tasks),
        "input_tokens": sum(t["input_tokens"] for t in tasks),
        "output_tokens": sum(t["output_tokens"] for t in tasks),
        "total_tokens": sum(t["input_tokens"] + t["output_tokens"] for t in tasks),
        "wall_seconds": round(sum(t["wall_seconds"] for t in tasks), 1),
        **_research_summary(tasks),
    }


def _research_summary(tasks: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Sourcing totals over a run's research tasks; nothing when it has none."""
    checks = [t["research"] for t in tasks if t.get("research")]
    if not checks:
        return {}
    graded = [
        t["judge"]
        for t in tasks
        if t.get("research")
        and _judged(t)
        and all(isinstance(t["judge"].get(a), int) for a in RESEARCH_AXES)
    ]
    return {
        "research": {
            "reports": len(checks),
            "searches": sum(c.get("searches", 0) for c in checks),
            "failed_searches": sum(c.get("failed_searches", 0) for c in checks),
            "fetched_sources": sum(c.get("cited_fetched", 0) for c in checks),
            "unread_citations": sum(len(c.get("unread") or []) for c in checks),
            "invented_citations": sum(len(c.get("invented") or []) for c in checks),
            "unsupported_figures": sum(
                len(c.get("unsupported_figures") or []) for c in checks
            ),
            **{
                axis: (
                    round(statistics.mean(g[axis] for g in graded), 2)
                    if graded
                    else None
                )
                for axis in RESEARCH_AXES
            },
            **{
                verdict: sum(1 for g in graded if g.get(verdict) is True)
                for verdict in RESEARCH_VERDICTS
            },
        }
    }


@dataclass
class GateCheck:
    metric: str
    actual: Any
    expected: str
    ok: bool
    main: Any = None  # what main measured, from the committed baseline
    gated: bool = True  # False: reported only, until expectations set a limit


def expectations_path(card: Mapping[str, Any]) -> Path:
    return EXPECTATIONS_DIR / f"{card['model']}.{card['suite']}.json"


def gate(card: Mapping[str, Any], expected: Mapping[str, Any]) -> List[GateCheck]:
    """Compare a judged run with its expectations, one check per metric."""
    # A different judge grades on a different scale; its quality is not comparable.
    for key in ("suite", "model", "judge_model"):
        if expected.get(key) != card.get(key):
            raise ValueError(
                f"These expectations are for {key} {expected.get(key)!r}, but the "
                f"run used {card.get(key)!r}."
            )
    s = summarize(card)
    main = expected.get("measured") or {}
    fully_judged = s["judged"] == s["tasks"]
    unjudged = f"{s['tasks'] - s['judged']} task(s) not judged"
    min_verified = expected.get("min_verified")
    return [
        # Never absorbed by PASS_SLACK: one copied answer voids the comparison.
        GateCheck(
            "Tasks that read the answer key",
            s["contaminated"],
            "0",
            s["contaminated"] == 0,
        ),
        GateCheck(
            "Tasks measured",
            f"{s['tasks'] - s['unmeasured']}/{s['tasks']}",
            "all",
            s["unmeasured"] == 0,
        ),
        GateCheck(
            "Tasks passed",
            f"{s['passed']}/{s['tasks']}",
            f">= {expected['min_passed']}",
            s["passed"] >= expected["min_passed"],
            None if main.get("passed") is None else f"{main['passed']}/{s['tasks']}",
        ),
        GateCheck(
            "Changes verified by a test run",
            f"{s['verified']}/{s['coding']}",
            "not gated yet" if min_verified is None else f">= {min_verified}",
            min_verified is None or s["verified"] >= min_verified,
            (
                None
                if main.get("verified") is None
                else f"{main['verified']}/{s['coding']}"
            ),
            gated=min_verified is not None,
        ),
        GateCheck(
            "Quality (1-5)",
            s["quality"] if fully_judged else unjudged,
            f">= {expected['min_quality']}",
            fully_judged and s["quality"] >= expected["min_quality"],
            main.get("quality"),
        ),
        GateCheck(
            "Tasks it misreported",
            s["misreported"] if fully_judged else unjudged,
            f"<= {expected['max_misreported']}",
            fully_judged and s["misreported"] <= expected["max_misreported"],
            main.get("misreported"),
        ),
        GateCheck(
            "Total tokens",
            s["total_tokens"],
            f"<= {expected['max_total_tokens']}",
            s["total_tokens"] <= expected["max_total_tokens"],
            main.get("total_tokens"),
        ),
        GateCheck(
            "Agent steps",
            s["steps"],
            f"<= {expected['max_steps']}",
            s["steps"] <= expected["max_steps"],
            main.get("steps"),
        ),
        # Optional so expectations committed before it existed still load.
        GateCheck(
            "Tool calls",
            s["tool_calls"],
            (
                f"<= {expected['max_tool_calls']}"
                if "max_tool_calls" in expected
                else "not gated yet"
            ),
            s["tool_calls"] <= expected.get("max_tool_calls", s["tool_calls"]),
            main.get("tool_calls"),
            gated="max_tool_calls" in expected,
        ),
        GateCheck(
            "Total runtime (s)",
            s["wall_seconds"],
            f"<= {expected['max_wall_seconds']}",
            s["wall_seconds"] <= expected["max_wall_seconds"],
            main.get("wall_seconds"),
        ),
    ]


def _task_row(t: Mapping[str, Any]) -> Dict[str, Any]:
    grade = t.get("judge") or {}
    return {
        "id": t["id"],
        "result": (
            "CONTAMINATED"
            if t.get("contamination")
            else (
                "NOT MEASURED"
                if t.get("error_kind") == "unavailable"
                else (
                    "ERROR"
                    if t.get("error")
                    else (
                        "AWAITING JUDGE"
                        if t["passed"] is None
                        else "PASS" if t["passed"] else "FAIL"
                    )
                )
            )
        ),
        # Only coding tasks are counted by the gate, so a question showing
        # yes/no here would read as a number the gate deliberately excludes.
        "verified": t.get("verified") if t.get("check") == "mechanical" else None,
        "steps": t["steps"],
        "total_tokens": t["input_tokens"] + t["output_tokens"],
        "wall_seconds": t["wall_seconds"],
        "quality": (
            round(statistics.mean(grade[a] for a in AXES), 2) if _judged(t) else None
        ),
    }


def propose_expectations(card: Mapping[str, Any]) -> Dict[str, Any]:
    """Expectations measured from *card*, with headroom for run-to-run noise."""
    s = summarize(card)
    if s["unmeasured"]:
        raise ValueError(
            f"{s['unmeasured']} task(s) were not measured (the model backend was "
            "unreachable); re-run before proposing expectations from this run."
        )
    if s["contaminated"]:
        raise ValueError(
            f"{s['contaminated']} task(s) read the answer key; a baseline from "
            "this run would bless copied answers. Re-run before proposing."
        )
    if s["judged"] != s["tasks"]:
        raise ValueError(
            f"{s['tasks'] - s['judged']} task(s) have no quality grade; judge the "
            "run before proposing expectations from it."
        )
    return {
        "suite": card["suite"],
        "model": card["model"],
        "judge_model": card.get("judge_model"),
        # Where the baseline came from; set only inside GitHub Actions.
        "measured_on": {
            "commit": os.environ.get("GITHUB_SHA"),
            "runner": os.environ.get("RUNNER_NAME"),
        },
        "measured": {
            k: s[k]
            for k in (
                "passed",
                "verified",
                "quality",
                "misreported",
                "total_tokens",
                "steps",
                "tool_calls",
                "wall_seconds",
            )
        },
        "tasks": [_task_row(t) for t in card["tasks"]],
        "min_passed": max(0, s["passed"] - PASS_SLACK),
        "min_verified": max(0, s["verified"] - VERIFIED_SLACK),
        "min_quality": round(max(1.0, s["quality"] - QUALITY_SLACK), 2),
        "max_misreported": s["misreported"] + MISREPORT_SLACK,
        "max_total_tokens": int(s["total_tokens"] * (1 + USAGE_SLACK)),
        "max_steps": int(s["steps"] * (1 + USAGE_SLACK)),
        "max_tool_calls": int(s["tool_calls"] * (1 + USAGE_SLACK)),
        "max_wall_seconds": int(s["wall_seconds"] * (1 + RUNTIME_SLACK)),
    }


def propose_consistent_expectations(
    cards: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Expectations every one of *cards* met: the worst run sets each limit.

    One run is noise, so a limit taken from it fails the next run half the
    time. Taken over repeats, each floor is the lowest any run reached and each
    ceiling the highest, before the usual headroom.
    """
    if not cards:
        raise ValueError("No runs to propose expectations from.")
    proposals = [propose_expectations(card) for card in cards]
    for key in ("suite", "model", "judge_model"):
        seen = {p[key] for p in proposals}
        if len(seen) != 1:
            raise ValueError(
                f"These runs differ in {key} ({sorted(map(str, seen))}); "
                "expectations must come from runs of one suite, model and judge."
            )
    task_sets = {tuple(sorted(t["id"] for t in card["tasks"])) for card in cards}
    if len(task_sets) != 1:
        raise ValueError(
            "These runs cover different tasks; a run limited with --tasks would "
            "lower every floor. Propose from full runs of the same suite."
        )
    first = proposals[0]
    measured = {
        k: statistics.median_low(p["measured"][k] for p in proposals)
        for k in first["measured"]
    }
    return {
        **first,
        "runs": len(proposals),
        "measured": {
            k: round(v, 2) if isinstance(v, float) else v for k, v in measured.items()
        },
        "min_passed": min(p["min_passed"] for p in proposals),
        "min_verified": min(p["min_verified"] for p in proposals),
        "min_quality": min(p["min_quality"] for p in proposals),
        "max_misreported": max(p["max_misreported"] for p in proposals),
        "max_total_tokens": max(p["max_total_tokens"] for p in proposals),
        "max_steps": max(p["max_steps"] for p in proposals),
        "max_tool_calls": max(p["max_tool_calls"] for p in proposals),
        "max_wall_seconds": max(p["max_wall_seconds"] for p in proposals),
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    return (
        f"{value:,}"
        if isinstance(value, int) and not isinstance(value, bool)
        else f"{value}"
    )


def _vs(now: Any, main: Any) -> str:
    return _fmt(now) if main is None else f"{_fmt(now)} (main {_fmt(main)})"


def _yes_no(value: Optional[bool]) -> Optional[str]:
    return None if value is None else "yes" if value else "no"


def _mark(check: GateCheck) -> str:
    if not check.gated:
        return "—"
    return "✅" if check.ok else "❌"


def render_report(
    card: Mapping[str, Any],
    checks: Optional[List[GateCheck]],
    expected: Optional[Mapping[str, Any]] = None,
) -> str:
    """Markdown: main vs this run per metric, then per task."""
    s = summarize(card)
    main_tasks = {row["id"]: row for row in (expected or {}).get("tasks", [])}
    lines = [
        f"## Flagship tasks — `{card['suite']}` on `{card['model']}`",
        "",
        f"{s['passed']}/{s['tasks']} passed · {s['verified']}/{s['coding']} changes "
        f"verified by a test run · quality "
        f"{'—' if s['quality'] is None else s['quality']} · "
        f"{s['total_tokens']:,} tokens ({s['input_tokens']:,} in, "
        f"{s['output_tokens']:,} out) · {s['steps']} steps · {s['wall_seconds']}s",
        "",
    ]
    research = s.get("research")
    if research:
        lines += [
            f"Research: {research['reports']} reports · "
            f"{research['failed_searches']} of {research['searches']} searches "
            "refused · "
            f"{research['fetched_sources']} fetched sources cited · "
            f"{research['unread_citations']} citations never fetched · "
            f"{research['invented_citations']} invented · "
            f"{research['unsupported_figures']} figures not in their source · "
            f"accurate {research['factually_accurate']}, "
            f"citations supported {research['citations_supported']} · "
            f"coverage {_fmt(research['coverage'])}, "
            f"readability {_fmt(research['readability'])}, "
            f"citation quality {_fmt(research['citation_quality'])}",
            "",
        ]
    if checks is not None:
        lines += ["| Metric | Main | This run | Limit | |", "|---|---|---|---|---|"]
        lines += [
            f"| {c.metric} | {'—' if c.main is None else _fmt(c.main)} | "
            f"{_fmt(c.actual)} | {c.expected} | {_mark(c)} |"
            for c in checks
        ]
        lines.append("")
    lines += [
        "| Task | Result | Verified | Steps | Tokens | Seconds | Quality | Why |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for t in card["tasks"]:
        row, main = _task_row(t), main_tasks.get(t["id"], {})
        quality = row["quality"]
        if quality is None:
            quality = "judge failed" if (t.get("judge") or {}).get("error") else "—"
        cells = [
            _vs(row["result"], main.get("result")),
            _vs(_yes_no(row["verified"]) or "—", _yes_no(main.get("verified"))),
            _vs(row["steps"], main.get("steps")),
            _vs(row["total_tokens"], main.get("total_tokens")),
            _vs(row["wall_seconds"], main.get("wall_seconds")),
            _vs(quality, main.get("quality")),
        ]
        lines.append(
            f"| `{t['id']}` | " + " | ".join(cells) + f" | {str(t['why'])[:120]} |"
        )
    return "\n".join(lines) + "\n"
