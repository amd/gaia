# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Edit an isolated worktree with GAIA. Tests and publication are host actions."""

from __future__ import annotations

import json
import shutil
import subprocess
import uuid
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from gaia import developer_mode
from gaia.engineering import preflight
from gaia.engineering.findings import INBOX_SKILL_SCOPE
from gaia.engineering.isolation import Revocation, isolated_profile, temporary_directory
from gaia.engineering.repository import Repository
from gaia.engineering.service import EngineeringService
from gaia.engineering.source_guide import named_sources
from gaia.env import child_env
from gaia.frozen import is_frozen
from gaia.llm.local_only import CloudDisabledError, assert_provider_permitted
from gaia.utils import process_tree
from gaia.utils.terminal import windows_hidden_popen_kwargs

GAIA = developer_mode.CODER_GAIA
CLAUDE_CODE = developer_mode.CODER_CLAUDE_CODE
CODERS = developer_mode.CODERS
DEFAULT_CLAUDE_MODEL = "claude-opus-5-5"
DEFAULT_TIME_LIMIT_S = 1800
BRANCH_PREFIX = "gaia/fix-"
NATIVE_MODEL = developer_mode.ULTRAFAST_MODEL.removeprefix("fireworks.")

Runner = Callable[..., subprocess.CompletedProcess]


class CoderError(RuntimeError):
    """A fix could not be started or run; the message says what to do."""


@dataclass
class FixResult:
    worktree: str
    branch: str
    base_commit: str
    coder: str
    model: str
    exit_code: int
    fix_id: str = ""
    duration_s: float = 0
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    peak_context_tokens: int = 0
    tool_counts: dict[str, int] = field(default_factory=dict)
    tool_seconds: dict[str, float] = field(default_factory=dict)
    llm_retries: int = 0
    rate_limited: bool = False
    failure_kind: str = ""
    attempts: int = 1
    verification: Optional[dict] = None
    timed_out: bool = False
    changed_files: List[str] = field(default_factory=list)
    answer: str = ""
    #: The coder made commits on the fix branch, against its instructions.
    committed: bool = False

    def as_dict(self) -> dict:
        return asdict(self)


def running_checkout() -> Path:
    """The git checkout this GAIA runs from."""
    if is_frozen():
        raise CoderError(
            "This GAIA is an installed build, which has no source to fix in place. "
            "Clone https://github.com/amd/gaia, then pass its folder with --repo."
        )
    source = Path(__file__).resolve().parents[3]
    if not (source / ".git").exists():
        raise CoderError(
            f"{source} is not a git checkout, so there is nothing to branch a fix "
            "from. Pass a clone of https://github.com/amd/gaia with --repo."
        )
    return source


def _git(repo: Path, *args: str) -> str:
    """Use the same Git policy for discovery, status checks and the managed cache."""
    try:
        return Repository(repo).git("-C", str(repo), *args)
    except RuntimeError as exc:
        operation = " ".join(args[:2]) if args[0] == "rev-parse" else args[0]
        raise CoderError(
            f"git {operation} failed. Check Git and the selected source directory."
        ) from exc


def create_worktree(repo: Path, worktrees_dir: Path) -> FixResult:
    """A new worktree of *repo* at its current commit, on a branch of its own."""
    repo = repo.resolve()
    top = Path(_git(repo, "rev-parse", "--show-toplevel")).resolve()
    commit = _git(top, "rev-parse", "HEAD")
    name = uuid.uuid4().hex
    path = worktrees_dir.expanduser().resolve() / name
    if top in path.parents or path == top:
        raise CoderError(
            f"{path} is inside the checkout it would branch from. Choose a "
            "--worktrees-dir outside the repository."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    branch = BRANCH_PREFIX + name
    _git(top, "worktree", "add", "--quiet", "-b", branch, str(path), commit)
    return FixResult(
        worktree=str(path),
        branch=branch,
        base_commit=commit,
        coder="",
        model="",
        exit_code=0,
    )


def brief(problem: str) -> str:
    # Tests copied from provider examples often include contact fields and
    # account paths. Give the worker an alternative before it writes a patch.
    mail = ""
    lowered = problem.casefold()
    # A native routing issue can mention the inbox. Only the task can select
    # the language here. The generic correction instructions list all three.
    request = lowered.partition("\n\n")[0]
    native_only = "c++" in request and "python" not in request
    lifetime = ""
    if any(
        word in lowered
        for word in ("process", "daemon", "helper", "shutdown", "orphan", "detach")
    ):
        lifetime = (
            "For process lifetime, check src/gaia/utils/end_with_me.py and "
            "src/gaia/utils/process_tree.py. Prefer using the existing API at the launch site. "
            "Leave shared utilities unchanged if they already support the required behavior. "
        )
    if INBOX_SKILL_SCOPE in problem:
        mail = (
            "This is a skill instruction fix. Read the Markdown and check its procedure "
            "with pathlib. Write one short test file. Normalize Markdown line breaks "
            "before checking phrases with ' '.join(text.split()). Match the actual "
            "wording including punctuation. Do not call a model or edit a connector. "
        )
    elif not native_only and ("mail" in lowered or "inbox" in lowered):
        fixture = (
            "Use httpx.Client(transport=httpx.MockTransport(handler), trust_env=False) as client. "
            "For Gmail set service._email_backend = GmailReadBackend(lambda: 'synthetic', http_client=client). "
            "For Graph use OutlookReadBackend the same way. Check caplog.text. "
            "Use short synthetic IDs like 'a1b2c3' and 'd4e5f6'. Avoid long numbers, even in tests. "
            "Do not call _get or construct URLs in tests. "
            "Use the existing GMAIL_API_BASE and GRAPH_API_BASE constants in production. "
            "Keep _get callers and route literals untouched. Fix shared error handling in _get "
            "instead of adding a flag to individual requests. "
            "Mask every Gmail request at its base, including Gmail threads. "
            "Resource restrictions apply to Graph only. "
            "The privacy check rejects literal URLs and account paths even in log filters and comments. "
            if "httpx" in lowered
            else "For mail tests, stub MailService._email_call in memory and use short IDs like m1. "
        )
        mail = (
            "For offline tests use 'from gaia.mail_service import MailService' and "
            "service = MailService(). Never build a custom registry or subclass the mixin. "
            + fixture
            + 'Use service.dispatch(method, {"turn": 1, "surface": "cli", "args": args}) on that instance. '
            "Its tools are private to the service. Do not use the global tool registry. "
            "In tests omit contact fields, headers, addresses and provider routes, even invented ones. "
            "Never include account paths. "
            "Treat message and thread IDs as private. Never echo them in diagnostics or logs. "
            "Use descriptive ID names in redaction code, e.g. 'if identifier:'. "
            "A variable named 'secret' followed by a colon looks like a credential field. "
            "Keep provider error redaction. For local empty threads and read limits, pass ID-free "
            "text directly to _fail without hide. Preserve refusal flags, counts and recovery advice. "
            "Keep the test at the tool boundary unless the defect is in a specific backend. "
        )
    return (
        "Repair the following behavior in this GAIA source worktree:\n\n"
        f"{problem.strip()}\n\n"
        "Make a focused implementation change and add a regression test. "
        "Start at the first likely source location. Read a narrow range around the suggested lines "
        "before searching. Read independent ranges in parallel. Avoid reading a whole large file. "
        "Limit changes to relevant source and paired tests. "
        "For Python and skills, add a small, new tests/unit/test_*.py with a standalone regression. "
        "It must fail on the original code, then pass with the fix. "
        "Never add imports, assertions or other code to an existing Python test file. "
        "Only if the requested behavior directly contradicts an existing Python == assertion, "
        "update just the expected literal on the right. Protected self-tests and skill-only "
        "repairs allow no such edits. Avoid relying on network access. "
        "For C++ append a new TEST to an existing cpp/tests/test_*.cpp suite. "
        "Keep C++ test and helper names under 40 characters. The privacy check blocks long "
        "unbroken tokens even in test names. For UI add a .test.tsx regression. "
        "The new regression must run on the unchanged source and fail an assertion, not fail to build or import. "
        "For a small change aim for 2 reads and 2 edits. Avoid unrelated exploration. "
        "Check assertions and literal error messages against the implementation before finishing. "
        "For invalid input tests, use marker = 'invalid-example'. Do not introduce credential-like "
        "assignments, email addresses, URLs, machine paths or tokens even in sample code. "
        f"{mail}{lifetime}"
        "Never collect other process environments or inspect unrelated user state. "
        "Never echo malformed settings, secrets, private text or local paths. "
        "Leave edits uncommitted. The host will independently run tests. Reply in at most 60 words."
    )


def gaia_command(
    model: str, time_limit_s: int, *, multi_file: bool = False
) -> List[str]:
    path = developer_mode.developer_path(model)
    if not path:
        raise CoderError(
            f"GAIA fixes its own code only on {developer_mode.REQUIRED_MODEL_LABEL}. Use --model "
            f"{developer_mode.ULTRAFAST_MODEL}, or --coder {CLAUDE_CODE}."
        )
    # The developer models are cloud models; refuse before a worktree exists.
    assert_provider_permitted("Fireworks")
    return [
        str(preflight.repair_binary()),
        "-p",
        "--repair-worktree",
        "--provider",
        "fireworks",
        "--model",
        path,
        "--output-format",
        "json",
        "--quiet",
        "--effort",
        "low",
        "--max-steps",
        # Cross-module repairs can exhaust 36 steps after writing the test.
        # Keep the time limit and the smaller budget for unscoped tasks.
        "48" if multi_file else "36",
        "--time-limit",
        str(time_limit_s),
    ]


def claude_code_installed() -> bool:
    """True when the Claude Code CLI is on PATH."""
    return shutil.which("claude") is not None


def claude_code_command(prompt: str, model: str) -> List[str]:
    # Refused under Local only, like every other path to a cloud model.
    assert_provider_permitted("the Claude Code CLI")
    claude = shutil.which("claude")
    if claude is None:
        raise CoderError(
            "The Claude Code CLI (`claude`) is not on PATH. Install it from "
            "https://claude.com/claude-code and sign in, or use --coder gaia."
        )
    return [
        claude,
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        "json",
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--tools",
        "Read,Write,Edit,Glob,Grep",
        "--permission-mode",
        "acceptEdits",
    ]


def coder_command(
    coder: str, prompt: str, model: Optional[str], time_limit_s: int
) -> tuple[List[str], str]:
    """``(argv, model)`` for *coder*; refuses a coder or model that may not run."""
    if coder == GAIA:
        try:
            chosen = model or developer_mode.saved_coder_model()
        except ValueError as exc:
            raise CoderError(str(exc)) from exc
        return (
            gaia_command(
                chosen, time_limit_s, multi_file=len(named_sources(prompt)) > 1
            ),
            chosen,
        )
    if coder == CLAUDE_CODE:
        chosen = model or DEFAULT_CLAUDE_MODEL
        return claude_code_command(prompt, chosen), chosen
    raise CoderError(f"Unknown coder. Choose one of {', '.join(CODERS)}.")


def _read_result(result: FixResult, proc: subprocess.CompletedProcess) -> None:
    result.exit_code = proc.returncode
    try:
        record = json.loads(proc.stdout)
    except ValueError:
        record = None
    if not isinstance(record, dict) or not isinstance(record.get("result"), str):
        result.exit_code = result.exit_code or 1
        result.failure_kind = "invalid_result"
        result.answer = "The coder did not return a result. Check the installed version and provider."
        return
    result.answer = record["result"]
    if result.coder == GAIA:
        expected = developer_mode.developer_path(result.model)
        if (
            record.get("is_error") is not False
            or record.get("status") != "success"
            or not expected
            or record.get("model") != expected
            or record.get("step_limit_reached")
        ):
            result.exit_code = result.exit_code or 1
        result.duration_s = float(record.get("duration_s", 0))
        result.steps = int(record.get("num_steps", 0))
        result.input_tokens = int(record.get("input_tokens", 0))
        result.output_tokens = int(record.get("output_tokens", 0))
        result.cached_tokens = int(record.get("cached_tokens", 0))
        result.peak_context_tokens = int(record.get("peak_context_tokens", 0))
        result.llm_retries = int(record.get("llm_retries", 0))
        result.rate_limited = bool(record.get("rate_limited", False))
        if result.exit_code:
            kind = record.get("error_kind")
            known = (
                "model_missing",
                "model_unreachable",
                "limit",
                "refused",
                "cancelled",
                "auth",
            )
            result.failure_kind = kind if kind in known else "task_failed"
        # Never retain model-supplied tool names, arguments or paths.
        calls = record.get("tool_calls", [])
        if isinstance(calls, list):
            for name in (
                "file_read",
                "file_search",
                "file_edit",
                "file_write",
                "list_files",
            ):
                known_calls = [
                    c for c in calls if isinstance(c, dict) and c.get("name") == name
                ]
                if known_calls:
                    result.tool_counts[name] = len(known_calls)
                    result.tool_seconds[name] = round(
                        sum(float(c.get("wall_s", 0)) for c in known_calls), 3
                    )


def changed_files(worktree: Path, base: str) -> List[str]:
    """Paths the coder added, changed or deleted since *base*, committed or not."""
    tracked = _git(worktree, "diff", "--name-only", base)
    new = _git(worktree, "ls-files", "--others", "--exclude-standard")
    return sorted({line for line in (tracked + "\n" + new).splitlines() if line})


def _run_coder(argv, *, require, **options):
    """Keep prompts off the command line and stop the owned process on opt-out."""
    with temporary_directory("gaia-coder-") as tmp:
        prompt = Path(tmp) / "request"
        prompt.write_text(options["input"], encoding="utf8")
        output = prompt.with_name("output")
        require()
        try:
            code, timed_out = process_tree.launch(
                argv,
                env=options["env"],
                cwd=Path(options["cwd"]),
                timeout_s=options["timeout"],
                stdin_path=prompt,
                stdout_path=output,
                stderr_path=prompt.with_name("error"),
                stop=Revocation(require),
                hide_window=True,
                kill_leftovers=True,
            )
        except process_tree.Stopped:
            raise CoderError(
                "Developer mode or cloud permission was revoked."
            ) from None
        if timed_out:
            raise subprocess.TimeoutExpired(argv, options["timeout"])
        if output.stat().st_size > 2 * 1024 * 1024:
            raise CoderError("The coder returned an oversized result.")
        return subprocess.CompletedProcess(
            argv, code, output.read_text(encoding="utf8"), ""
        )


def start_fix(
    problem: str,
    *,
    coder: Optional[str] = None,
    model: Optional[str] = None,
    repo: Optional[Path] = None,
    worktrees_dir: Optional[Path] = None,
    time_limit_s: int = DEFAULT_TIME_LIMIT_S,
    runner: Optional[Runner] = None,
    service: Optional[EngineeringService] = None,
    fix_id: Optional[str] = None,
    explicit: bool = False,
    previous_tree: Optional[str] = None,
    expected_base: Optional[str] = None,
    require_grant: Optional[Callable[[], None]] = None,
) -> FixResult:
    """Run a public-source task. A manual --repo run cannot be published by GAIA."""
    developer_mode.require(explicit=explicit)
    if coder is None:
        try:
            coder = developer_mode.saved_coder()
        except ValueError as exc:
            raise CoderError(str(exc)) from exc
    if not problem.strip():
        raise CoderError("Say what to fix: the problem description is empty.")
    if time_limit_s <= 0:
        raise CoderError(
            f"--time-limit must be a positive number of seconds, got {time_limit_s}."
        )
    if not repo and worktrees_dir:
        raise CoderError(
            "Use --worktrees-dir with --repo, or set --root to move the managed cache."
        )
    # Refuse invalid configurations before checking out 10,000+ files.
    try:
        argv, chosen = coder_command(coder, brief(problem), model, time_limit_s)
        key = preflight.fireworks_key() if coder == GAIA else None
    except CloudDisabledError as exc:
        raise CoderError(str(exc)) from exc
    if repo:
        result = create_worktree(repo, worktrees_dir or Path.home() / "gaia-fixes")
    else:
        repository = (service or EngineeringService(developer_mode=True)).repository
        job = fix_id or uuid.uuid4().hex
        if previous_tree:
            base = f"refs/gaia/bases/{job}"
        elif expected_base is not None:
            # Self-tests already fetched and scanned the source. A second
            # fetch can switch to a different revision before the repair.
            try:
                base = repository.tested_base(expected_base)
            except (RuntimeError, ValueError) as exc:
                raise CoderError(
                    "Cannot confirm the tested source. Rerun the self-test."
                ) from exc
        else:
            base = repository.ensure_clone()["head"]
        info = repository.create_worktree(job, base)
        result = FixResult(
            info["path"],
            info["branch"],
            info["base_commit"],
            coder,
            chosen,
            0,
            fix_id=job,
        )
        if previous_tree:
            from gaia.engineering.candidate import capture
            from gaia.engineering.source_guide import correction_guide

            # The failed test ran in a separate export. Never include its logs,
            # an ignored local file or a subsequent manual edit in a retry.
            if coder != GAIA:
                raise CoderError("Only GAIA can correct its own repair.")
            snapshot = capture(repository, job, result.base_commit)
            if snapshot.tree != previous_tree or _git(
                Path(result.worktree),
                "ls-files",
                "--others",
                "--ignored",
                "--exclude-standard",
            ):
                raise CoderError(
                    "Worktree changed after the first attempt. Start a fresh repair."
                )
            problem += correction_guide(snapshot)
        elif result.base_commit != base or _git(
            Path(result.worktree), "status", "--porcelain", "--ignored"
        ):
            raise CoderError("A repair must start from a fresh, clean worktree.")
    result.coder, result.model = coder, chosen
    worktree = Path(result.worktree)
    if not repo and coder == GAIA and not previous_tree:
        from gaia.engineering.source_guide import guide

        problem += guide(repository, result.base_commit, problem)
    try:
        with (
            isolated_profile(cloud_model=True)
            if coder == GAIA
            else nullcontext(child_env({developer_mode.ENV_VAR: "0"}))
        ) as env:
            if key is not None:
                env.update(FIREWORKS_API_KEY=key, GAIA_DEVELOPER_MODE="1")

            def permitted():
                developer_mode.require(explicit=explicit)
                assert_provider_permitted(
                    "Fireworks" if coder == GAIA else "the Claude Code CLI"
                )
                if require_grant is not None:
                    require_grant()

            permitted()
            launch = runner or _run_coder
            proc = launch(
                argv,
                cwd=str(worktree),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                input=brief(problem) if coder == GAIA else "",
                timeout=time_limit_s + 15,
                check=False,
                env=env,
                **({"require": permitted} if runner is None else {}),
                **windows_hidden_popen_kwargs(),
            )
    except subprocess.TimeoutExpired:
        result.exit_code, result.timed_out = 1, True
        result.failure_kind = "timeout"
        result.answer = f"The coder did not finish within {time_limit_s}s."
    except OSError as exc:
        raise CoderError(
            "Could not start the coder. Check the developer prerequisites."
        ) from exc
    else:
        _read_result(result, proc)
    result.changed_files = changed_files(worktree, result.base_commit)
    result.committed = _git(worktree, "rev-parse", "HEAD") != result.base_commit
    if not result.changed_files or result.committed:
        result.exit_code = result.exit_code or 1
        result.failure_kind = result.failure_kind or (
            "history_changed" if result.committed else "no_changes"
        )
    return result


def describe(result: FixResult) -> Sequence[str]:
    """What to tell the user once a fix run ends."""
    lines = [
        f"Fix branch {result.branch} is in {result.worktree}",
        f"Coder: {result.coder} on {result.model}",
    ]
    if result.timed_out or result.exit_code != 0:
        lines.append(
            "The coder did not finish cleanly"
            + (
                " (time limit reached)."
                if result.timed_out
                else f" (exit {result.exit_code})."
            )
        )
    if result.changed_files:
        lines.append(f"Changed {len(result.changed_files)} file(s):")
        lines.extend(f"  {name}" for name in result.changed_files)
    else:
        lines.append("Nothing was changed.")
    if result.committed:
        lines.append(
            f"The coder committed to {result.branch}, though it was told not to. "
            f"Review it with: git -C {result.worktree} diff {result.base_commit[:12]}"
        )
    else:
        lines.append(f"Review it with: git -C {result.worktree} diff")
    lines.append(
        "GAIA applied nothing to the copy you are running. Review the changes and run "
        "independent checks before trying or publishing a fix."
    )
    return lines
