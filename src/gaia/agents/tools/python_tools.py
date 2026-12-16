# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Run Python for an agent: ``run_python`` and ``execute_python_file``.

Shared by the Python agent and the tool host that serves gaiacpp, so both run
a snippet with the same checks: the scan before it runs, the folder guard in
the child, and the write check after.
"""

import ast
import functools
import importlib.util
import os
import re
import shutil
import sys
from pathlib import Path
from typing import (
    Any,
    Collection,
    Dict,
    List,
    Optional,
)

from gaia.agents.base import project_map
from gaia.agents.base.checks import attach_check, check_from_python_run, snippet_target
from gaia.agents.base.code_path_screen import (
    python_code_preflight,
    python_code_refusal,
    python_file_preflight,
    python_file_refusal,
)
from gaia.agents.base.file_snapshots import (
    SnapshotError,
    note_folder_changes,
    note_untracked,
    watch_script_folders,
)
from gaia.agents.base.project_map import PROJECT_ROOT_ENV, resolve_project_root
from gaia.agents.base.script_preview import changed_script_refusal
from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.base.verification import (
    OUT_OF_TIME,
    TIME_LIMIT_CUT_RUN,
    TIME_LIMIT_NO_LONGER_RUN,
    time_capped,
)
from gaia.agents.tools.python_jobs import (
    DEFAULT_PYTHON_TIMEOUT,
    MAX_PYTHON_TIMEOUT,
    describe_code,
    files_written_by,
    finished_job_note,
    folders_named_in,
    may_write_files,
    resolve_python_timeout,
    run_python_job,
    stop_requested,
    stopped_job_result,
    watch_folders,
)
from gaia.agents.tools.workspace_paths import (
    _resolve_target,
    _workspace_default,
)
from gaia.env import child_env
from gaia.logger import get_logger
from gaia.security import ensure_scratch_dir, release_scratch_dir
from gaia_python_runner import (
    BUNDLED_LIBRARIES,
    GUARDED_FOLDERS_ENV,
    is_frozen,
    python_command,
)

logger = get_logger(__name__)


def _imports_gaia_tools(code: str, tool_names: Collection[str]) -> Optional[str]:
    """The line that reaches for one of the agent's tools through ``gaia``.

    Tools are bound to the running agent, never attributes of the ``gaia``
    package, so ``from gaia import write_file`` cannot work in a subprocess and
    its bare ImportError reads as a typo worth retrying. Importing a project's
    own modules -- ``from gaia.agents.base import claims`` in a GAIA checkout --
    is ordinary Python and is not refused.
    """
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return None  # Python reports it, with the line.
    lines = (code or "").splitlines()
    package_names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module == "gaia" and any(
                alias.name in tool_names for alias in node.names
            ):
                return lines[node.lineno - 1].strip()
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "gaia" or (
                    alias.name.startswith("gaia.") and alias.asname is None
                ):
                    package_names.add(alias.asname or "gaia")
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in package_names
            and node.attr in tool_names
        ):
            return lines[node.lineno - 1].strip()
    return None


_MISSING_IMPORT = re.compile(r"cannot import name '(\w+)' from '(gaia(?:\.[\w.]+)?)'")


def _tool_import_hint(stderr: str, tool_names: Collection[str]) -> Optional[str]:
    """What to do when a run failed importing a tool's name from ``gaia``."""
    match = _MISSING_IMPORT.search(stderr or "")
    if not match or match.group(1) not in tool_names:
        return None
    return (
        f"`{match.group(1)}` is one of your tools, not part of `{match.group(2)}`: "
        "call it directly as a tool instead of importing it."
    )


def _project_import_paths(project: os.PathLike | str) -> List[str]:
    """What a snippet run in *project* needs on ``PYTHONPATH`` to import it.

    The root for a flat layout, and ``src/`` too when it holds a package, so a
    ``src/``-layout checkout imports its own code rather than an installed copy.
    """
    root = Path(project)
    paths = [str(root)]
    src = root / "src"
    if not src.is_dir():
        return paths
    try:
        children = list(src.iterdir())
    except OSError as e:
        # Running anyway would import an installed copy in place of the project.
        raise OSError(
            f"Could not list {src} to put the project's src/ layout on the import "
            f"path: {e}. Check the folder's permissions."
        ) from e
    if any((child / "__init__.py").is_file() for child in children):
        paths.append(str(src))
    return paths


def _with_project_paths(env: Dict[str, str], project: os.PathLike | str) -> None:
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = os.pathsep.join(
        _project_import_paths(project) + ([existing] if existing else [])
    )


def _python_path_refused(agent: Any, path: str, full_access: bool) -> bool:
    """Whether a Python tool may not run *path*, or run in it.

    Full access opens every folder but one the user removed from the chat.
    """
    validator = agent.path_validator
    if full_access:
        return validator.withheld_root(path) is not None
    return not validator.is_path_allowed(path)


def _skill_script(agent: Any, path: str) -> bool:
    """Whether *path* is a bundled script of a skill loaded in this session."""
    runnable = getattr(agent.path_validator, "is_runnable", None)
    return bool(callable(runnable) and runnable(path))


def _server_refusal(
    agent: Any, source: str, folder: Optional[str]
) -> Optional[Dict[str, Any]]:
    """The refusal for Python that starts a never-ending server, or None."""
    from gaia.browser.dev_servers import (
        dev_server_offered,
        server_in_python,
        server_refusal,
    )

    server = server_in_python(source)
    if server is None:
        return None
    return {
        "status": "error",
        "error": server_refusal(server.what, folder, dev_server_offered(agent)),
        "has_errors": True,
    }


#: The line in a Python tool's docstring that :func:`_lists_script_libraries` fills.
SCRIPT_LIBRARIES_PLACEHOLDER = "{script_libraries}"


@functools.lru_cache(maxsize=1)
def script_libraries() -> tuple:
    """Import names of the bundled libraries a script can import here.

    A frozen build carries every one (its release smoke test imports each); a
    source install has whatever its environment holds, and a library the
    description names but the interpreter lacks costs a failed run.
    """
    if is_frozen():
        return tuple(BUNDLED_LIBRARIES.values())
    present = []
    for name in BUNDLED_LIBRARIES.values():
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError) as e:
            logger.warning(
                "run_python: could not check whether %s is installed, so the "
                "tool description leaves it out: %s",
                name,
                e,
            )
            continue
        if found:
            present.append(name)
    missing = [n for n in BUNDLED_LIBRARIES.values() if n not in present]
    if missing:
        logger.info(
            "run_python: not installed here, left out of its description: %s",
            ", ".join(missing),
        )
    return tuple(present)


def _lists_script_libraries(f):
    """Name, in *f*'s docstring, only the libraries a script can import here."""
    if SCRIPT_LIBRARIES_PLACEHOLDER not in (f.__doc__ or ""):
        raise ValueError(
            f"{f.__name__}'s docstring has no {SCRIPT_LIBRARIES_PLACEHOLDER} line"
        )
    names = script_libraries()
    # Says whose Python: a project's own packages are not importable here.
    line = (
        f"GAIA's own Python: has {', '.join(names)}; no pip."
        if names
        else "GAIA's own Python: has only the standard library; no pip."
    )
    f.__doc__ = f.__doc__.replace(SCRIPT_LIBRARIES_PLACEHOLDER, line)
    return f


def _script_source(path: Path) -> str:
    """The script that just ran, so its output counts as a test run only if it ran one."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        # Gone or unreadable after the run: its output alone proves nothing.
        logger.debug("execute_python_file: cannot re-read %s: %s", path, e)
        return ""


#: Standard-library route for a bundled library this interpreter lacks.
_STDLIB_ROUTES: Dict[str, str] = {
    "pandas": "csv to read the file and statistics for the math",
    "numpy": "statistics and math",
    "openpyxl": "csv, saving a .csv file instead of a workbook",
    "xlsxwriter": "csv, saving a .csv file instead of a workbook",
}

_MISSING_MODULE_LINE = re.compile(r"No module named '([A-Za-z_][\w.]*)'")


def _missing_library_hint(stderr_line: str) -> Optional[str]:
    """How to retry when a script imports a bundled library this Python lacks."""
    match = _MISSING_MODULE_LINE.search(stderr_line or "")
    module = match.group(1).split(".")[0] if match else None
    if module not in BUNDLED_LIBRARIES.values():
        return None
    route = _STDLIB_ROUTES.get(module, "the standard library only")
    if module in _STDLIB_ROUTES:
        route = f"{route} from the standard library"
    return (
        f"{module} is not installed in this Python and pip is not available. "
        f"Retry now without it, using {route}."
    )


def system_python() -> Optional[str]:
    """A Python on PATH other than the one running GAIA, or None."""
    own_env = os.path.abspath(sys.prefix) + os.sep
    in_venv = sys.prefix != sys.base_prefix
    here = os.path.realpath(sys.executable)
    for name in ("python3", "python"):
        found = shutil.which(name)
        # The Microsoft Store stub opens the Store instead of running Python.
        if not found or "WindowsApps" in Path(found).parts:
            continue
        if os.path.abspath(found).startswith(own_env):
            continue
        # A venv's interpreter is a link to the base Python, which is still
        # a different set of packages; outside a venv the same file is GAIA's.
        if in_venv or os.path.realpath(found) != here:
            return found
    return None


def _system_python_hint(stderr_line: str, can_run: bool) -> Optional[str]:
    """Where a script can find a module GAIA's own Python lacks.

    *can_run*: the shell would run that Python. Naming a command the shell
    refuses costs the model a step.
    """
    match = _MISSING_MODULE_LINE.search(stderr_line or "")
    if not match or not can_run:
        return None
    other = system_python()
    if other is None:
        return None
    module = match.group(1).split(".")[0]
    return (
        f"This ran in GAIA's own Python, which has no {module}. The system "
        f"Python at {other} is a separate install: save the code to a file "
        "and run it there with run_shell_command."
    )


def _shell_runs_any_python(agent: Any) -> bool:
    """True when the agent's shell would run a Python outside its allowlist."""
    if "run_shell_command" not in agent._tools_registry:
        return False
    full_access = getattr(agent, "full_access_active", None)
    return bool(full_access and full_access())


def _stopped_run_result(agent: Any, job: Any, timeout: int) -> Dict[str, Any]:
    """A killed job's result; never offers a longer timeout than the turn has left."""
    room = time_capped(agent, MAX_PYTHON_TIMEOUT)
    if room >= MAX_PYTHON_TIMEOUT:
        return stopped_job_result(job, timeout)
    if room == 0:
        return stopped_job_result(job, timeout, advice=TIME_LIMIT_CUT_RUN)
    if room <= timeout:
        return stopped_job_result(job, timeout, advice=TIME_LIMIT_NO_LONGER_RUN)
    return stopped_job_result(
        job,
        timeout,
        advice=(
            "If the job legitimately needs longer, pass a larger timeout (max "
            f"{room}, what this turn has left), or make it do less per run."
        ),
    )


#: On every Python run's result: a model that assumes the last call's
#: variables are still there writes a snippet that dies on the first of them.
FRESH_INTERPRETER = "new for this call: nothing is kept from earlier calls"

#: Past this size a failed snippet is told how to fix it without sending it again.
_COSTLY_TO_RESEND_CHARS = 2000
#: argparse's "prog.py: error: ..." and click's "Error: Missing argument ...".
_USAGE_ERROR = re.compile(r"^(?:\S+\.py: error: |Error: (?:Missing|No such|Invalid) )")


def _fix_and_rerun_hint(
    last_line: str, script: Optional[str], snippet_chars: int, tools: Collection[str]
) -> Optional[str]:
    """How to fix a failed run without typing the whole script again.

    *script* is the saved file that ran, or None for a snippet. A name the
    code never defined is most often one an earlier call defined.
    """
    edit = "edit_file" if "edit_file" in tools else None
    save = "write_file" if "write_file" in tools else None
    lost_name = last_line.startswith("NameError")
    if script is not None and _USAGE_ERROR.match(last_line):
        # Told to edit, small models rewrote a working script instead.
        return (
            "The script rejected its arguments; the script itself is fine, so "
            "don't edit it. Read its usage line in stderr and run it again with "
            "the arguments it asks for"
        )
    if script is not None:
        if edit is None:
            return None
        fix = f"fix {script} with {edit} and run it again; don't send the script again"
        if lost_name:
            return f"Each call starts fresh, so the script must define it: {fix}"
        return fix[0].upper() + fix[1:]
    if edit is None or save is None:
        return (
            "Each call starts fresh: define it in this snippet" if lost_name else None
        )
    route = f"save the script with {save}, fix it with {edit}, and run it by path"
    if lost_name:
        return f"Each call starts fresh: {route}"
    if snippet_chars >= _COSTLY_TO_RESEND_CHARS:
        return f"To fix it without sending the code again, {route}"
    return None


def _python_run_result(
    run: Any,
    stdout: str,
    stderr: str,
    seconds: float,
    note: Optional[str] = None,
    system_python_runs: bool = False,
    script: Optional[str] = None,
    snippet_chars: int = 0,
    tools: Collection[str] = (),
) -> Dict[str, Any]:
    """A finished Python run as a tool result; a non-zero exit is an error.

    The error names the last stderr line — the exception or ``sys.exit``
    message — so a failed run never reads as a success to the model or the UI.
    *script* is the saved file that ran (None for a snippet of *snippet_chars*
    characters) and *tools* the agent's tool names: a failure says how to fix
    and re-run it with them.
    """
    code = run.returncode
    result: Dict[str, Any] = {
        "status": "success" if code == 0 else "error",
        "stdout": stdout,
        "stderr": stderr,
        "return_code": code,
        "has_errors": code != 0,
        "duration_seconds": round(seconds, 2),
        "interpreter": FRESH_INTERPRETER,
    }
    if note:
        result["note"] = note
    if code != 0:
        last = next(
            (s.strip() for s in reversed((run.stderr or "").splitlines()) if s.strip()),
            "",
        )
        result["error"] = f"Python exited with code {code}" + (
            f": {last[:300]}" if last else ""
        )
        hint = (
            _missing_library_hint(last)
            or _system_python_hint(last, system_python_runs)
            or _fix_and_rerun_hint(last, script, snippet_chars, tools)
        )
        if hint:
            result["error"] += f". {hint}"
    return result


def _guarded_folders() -> str:
    """The credential folders a script may not open files in, for its environment."""
    from gaia.security import SECRET_DIRECTORIES

    return os.pathsep.join(sorted(SECRET_DIRECTORIES))


def _record_folder_changes(watch) -> Optional[str]:
    """Record what a script added to the folders it names; a note if that failed."""
    try:
        note_folder_changes(watch)
    except SnapshotError as e:
        logger.error("Could not record the files a script added: %s", e)
        return f"Undo won't remove the files this added: {e}"
    return None


def _python_script_run_context(
    script: Path, project_dir: os.PathLike | str | None
) -> tuple[Path, Dict[str, str]]:
    """Working directory and environment for running *script* as a subprocess.

    A script under *project_dir* runs from it with it -- and its ``src/``, for
    a ``src/`` layout -- on ``PYTHONPATH``, so ``tests/test_x.py`` can import
    the project's packages. Anything else, and every run with no project at
    all (*project_dir* is ``None``), runs from its own folder with the
    environment unchanged.
    """
    script = Path(script).resolve()
    # A frozen build relaunches itself: reuse its unpacked bundle (~2 s, not ~25 s).
    env = child_env(relaunch_self=True)
    # The tools decode the output as UTF-8; the locale codec can't print a ✓.
    env["PYTHONIOENCODING"] = "utf-8"
    env[GUARDED_FOLDERS_ENV] = _guarded_folders()
    # Files it writes with a bare open() are UTF-8, like the file tools write.
    env["PYTHONUTF8"] = "1"
    # A timed-out run still returns what it printed before the kill.
    env.setdefault("PYTHONUNBUFFERED", "1")
    if project_dir is None:
        return script.parent, env
    project = Path(project_dir).resolve()
    if not script.is_relative_to(project):
        return script.parent, env
    _with_project_paths(env, project)
    return project, env


def _start_failure(program: str, run_dir: Path, exc: OSError) -> Dict[str, Any]:
    """The result for a Python run that never started.

    A missing working folder is the agent's environment, not the model's
    call: it is marked ``transient`` so the turn's failure breaker does not
    count it. Either way the message says what to do instead of reaching for
    a different Python.
    """
    # WinError 267 / ENOTDIR name the folder even when it reappeared since.
    folder = isinstance(exc, NotADirectoryError) or getattr(exc, "winerror", 0) == 267
    transient = folder or not run_dir.is_dir()
    if transient:
        error = (
            f"Could not start Python: its working folder {run_dir} was missing "
            f"({exc}). Nothing ran. Retry the call once; if it fails "
            "again, tell the user the folder is missing. Do not install "
            "packages or switch to another Python to work around this."
        )
    else:
        error = (
            f"Could not start {program}: {exc}. Nothing ran. Tell the user "
            "GAIA's Python could not be started; do not install packages or "
            "switch to another Python to work around this."
        )
    return {
        "status": "error",
        "error": error,
        "has_errors": True,
        "executed": False,
        "transient": transient,
        "cwd": str(run_dir),
    }


class PythonToolsMixin:
    """``run_python`` and ``execute_python_file``.

    The agent provides ``config``, ``path_validator``, ``time_capped_run_seconds``,
    ``_full_access_on`` and ``_tools_registry`` (the base Agent has the last three),
    and may provide ``scratch_dir`` (a folder to run in when the project is outside
    its allowed paths) and ``_project_map_root``.
    """

    def _script_project_root(self) -> Optional[str]:
        """This session's project root, or ``None`` when there is no project.

        Defers to :class:`ProjectMapMixin` when the subclass mixes it in, so the
        project map and a script's working directory can never name two
        different trees.
        """
        if hasattr(self, "_project_map_root"):
            return self._project_map_root()
        return resolve_project_root(getattr(self.config, "project_root", None))

    def _live_scratch_dir(self) -> Path:
        """This agent's scratch directory, re-created if it was deleted.

        It lives in the shared temp folder, so another GAIA process on the
        same project, or a temp cleaner, can remove it under a live chat. A
        path that can no longer be made private (now a file or a link) is
        replaced with a fresh one, and the change is logged.

        Raises:
            OSError: If no scratch directory can be created at all.
        """
        scratch = Path(self.scratch_dir)
        try:
            ensure_scratch_dir(scratch)
            return scratch
        except OSError as exc:
            import tempfile

            fresh = Path(tempfile.mkdtemp(prefix="gaia-scratch-"))
            logger.warning(
                "Scratch directory %s is unusable (%s); switching to %s",
                scratch,
                exc,
                fresh,
            )
            held = getattr(self, "_scratch_held", None)
            if held is not None:
                release_scratch_dir(held)
                self._scratch_held = None
            self.path_validator.set_scratch_dir(str(fresh))
            self.scratch_dir = self.path_validator.scratch_dir
            self.__dict__.pop("_system_prompt_cache", None)
            return self.scratch_dir

    def _retain_run_output(self, text: str, budget: int) -> str:
        """*text* cut to *budget*, the rest kept for ``read_tool_output``."""
        from gaia.agents.base.artifacts import retain_excerpt

        return retain_excerpt(self, text, budget)

    def register_python_tools(self) -> None:
        from gaia.agents.base.tools import tool

        @tool(
            timeout_arg="timeout",
            preflight=python_file_preflight(self, may_write_files),
        )
        @_lists_script_libraries
        def execute_python_file(
            file_path: str, args: str = "", timeout: int = DEFAULT_PYTHON_TIMEOUT
        ) -> dict:
            """Execute a Python file as a subprocess and capture its output.

            A script inside the agent's project runs from the project root
            with it on PYTHONPATH, so tests/test_x.py can import the
            project's packages. Any other script runs from its own folder.
            Relative paths resolve against that working directory.

            {script_libraries}

            Args:
                file_path: Path to the .py file to run
                args: Space-separated CLI arguments to pass to the script
                timeout: Max seconds to run (default 120, max 1800). Raise it for big data jobs.

            Returns:
                stdout, stderr, return_code, and duration
            """
            import shlex
            import time

            try:
                timeout = resolve_python_timeout(timeout)
            except ValueError as e:
                return {"status": "error", "error": str(e), "has_errors": True}
            timeout = self.time_capped_run_seconds(timeout)
            if not timeout:
                return dict(OUT_OF_TIME)

            file_path = str(_resolve_target(file_path, None, _workspace_default(self)))
            refused = python_file_refusal(self, file_path, may_write_files, args)
            if refused is not None:
                return refused
            full_access = self._full_access_on()
            if _python_path_refused(self, file_path, full_access) and not _skill_script(
                self, file_path
            ):
                return {
                    "status": "error",
                    "error": f"Access denied: {file_path}."
                    f"{self.path_validator.scratch_hint(file_path)}",
                }

            p = Path(file_path)
            if not p.exists():
                return {
                    "status": "error",
                    "error": f"File not found: {file_path}",
                }
            cmd = python_command(p.resolve(), shlex.split(args) if args.strip() else [])
            try:
                data = p.read_bytes()
            except OSError as e:
                return {
                    "status": "error",
                    "error": f"Could not read {file_path}: {e}",
                    "has_errors": True,
                }
            changed = changed_script_refusal(self, file_path, data)
            if changed is not None:
                return changed
            # Line endings as read_text would give them.
            source = "\n".join(data.decode("utf-8", errors="replace").splitlines())
            refused = (
                None
                if full_access
                else _server_refusal(self, source, str(p.resolve().parent))
            )
            if refused is not None:
                return refused
            start = time.monotonic()
            run_dir = p.resolve().parent
            try:
                project = self._script_project_root()
                run_dir, env = _python_script_run_context(p, project)
                if full_access:
                    env.pop(GUARDED_FOLDERS_ENV, None)
                if not run_dir.is_dir():
                    # The project folder went away; the script's own
                    # folder exists, since the script was just read.
                    logger.warning(
                        "execute_python_file: %s is gone; running from %s",
                        run_dir,
                        p.resolve().parent,
                    )
                    run_dir = p.resolve().parent
                writes = may_write_files(source)
                if writes:
                    note_untracked("execute_python_file", str(p))
                # The script's own output folders first: the search is bounded.
                watch = watch_folders(*folders_named_in(source), run_dir, project)
                named = None
                if writes:
                    try:
                        # A file the script moves or renames can be put back.
                        named = watch_script_folders(
                            folders_named_in(source), "execute_python_file"
                        )
                    except SnapshotError as e:
                        return {
                            "status": "error",
                            "error": f"Not run: {e}",
                            "has_errors": True,
                            "executed": False,
                        }
                started = time.time()
                try:
                    job = run_python_job(
                        cmd,
                        cwd=str(run_dir),
                        env=env,
                        timeout=timeout,
                        should_stop=lambda: stop_requested(self),
                        watch=watch,
                        ignore=[p.resolve()],
                        marked=not full_access,
                    )
                except BaseException:
                    if not writes:  # it may have run part-way: assume it wrote
                        note_untracked("execute_python_file", str(p))
                    _record_folder_changes(named)
                    raise
                undo_note = _record_folder_changes(named)
                if not writes:
                    # Read-only by its code; the folders it ran in confirm it.
                    written, complete = files_written_by(
                        job, watch, started, [p.resolve()]
                    )
                    note_untracked(
                        "execute_python_file",
                        str(p),
                        written,
                        may_write=bool(written) or not complete,
                    )
                if job.stopped:
                    return _stopped_run_result(self, job, timeout)
                r = job.run

                return attach_check(
                    _python_run_result(
                        r,
                        self._retain_run_output(r.stdout, 8000),
                        self._retain_run_output(r.stderr, 2000),
                        time.monotonic() - start,
                        system_python_runs=_shell_runs_any_python(self),
                        note=" ".join(
                            n for n in (finished_job_note(job), undo_note) if n
                        )
                        or None,
                        script=str(p),
                        tools=self._tools_registry,
                    ),
                    check_from_python_run(
                        " ".join([file_path, args]).strip(),
                        r.returncode,
                        r.stdout,
                        r.stderr,
                        source=_script_source(p),
                    ),
                )
            except OSError as e:
                logger.error("execute_python_file could not start: %s", e)
                return _start_failure(cmd[0], run_dir, e)
            except Exception as e:
                return {"status": "error", "error": str(e), "has_errors": True}

        @tool(
            timeout_arg="timeout",
            preflight=python_code_preflight(self, may_write_files),
        )
        @_lists_script_libraries
        def run_python(
            code: str = "",
            path: str = "",
            args: str = "",
            timeout: int = DEFAULT_PYTHON_TIMEOUT,
        ) -> dict:
            """Run a Python snippet (`code`) or saved script (`path`).

            Every call starts a new interpreter: nothing carries over.
            Long script: write_file it, run it by `path`, fix it with
            edit_file; never send it twice. Runs from the project root
            or your scratch directory: use absolute paths.
            Report numbers from its output. `from gaia import <tool>`
            fails: call it directly as a tool.

            {script_libraries}

            Args:
                code: Python source to run; print() whatever you need back. Not with `path`.
                path: A saved .py file to run instead of `code`.
                args: Space-separated CLI arguments for the script at `path`.
                timeout: Max seconds to run (default 120, max 1800). Raise it for big data jobs.
            """
            import tempfile
            import time

            code = code if isinstance(code, str) else ""
            path = path.strip() if isinstance(path, str) else ""
            if bool(code.strip()) == bool(path):
                return {
                    "status": "error",
                    "error": (
                        "Give run_python exactly one of `code` (Python "
                        "source) or `path` (a saved .py file to run)"
                        + (", not both." if path else ".")
                    ),
                    "has_errors": True,
                    "executed": False,
                }
            if path:
                return execute_python_file(path, args, timeout)
            if isinstance(args, str) and args.strip():
                return {
                    "status": "error",
                    "error": (
                        "`args` are passed to a saved script: give its "
                        "`path` instead of `code`, or drop `args`."
                    ),
                    "has_errors": True,
                    "executed": False,
                }

            try:
                timeout = resolve_python_timeout(timeout)
            except ValueError as e:
                return {"status": "error", "error": str(e), "has_errors": True}
            timeout = self.time_capped_run_seconds(timeout)
            if not timeout:
                return dict(OUT_OF_TIME)

            refused = python_code_refusal(self, code, may_write_files)
            if refused is not None:
                return refused

            tool_names = set(_TOOL_REGISTRY) | set(
                getattr(self, "_tools_registry", None) or ()
            )
            offending = _imports_gaia_tools(code, tool_names)
            if offending:
                return {
                    "status": "error",
                    "error": (
                        f"`{offending}` cannot work here: this snippet runs "
                        "as a separate Python process with no access to "
                        "your tools. Call the tool you need directly "
                        "instead of running it through run_python. Use "
                        "run_python only for plain Python — arithmetic, "
                        "parsing, reshaping data you already have."
                    ),
                    "has_errors": True,
                }
            full_access = self._full_access_on()
            refused = None if full_access else _server_refusal(self, code, None)
            if refused is not None:
                return refused

            try:
                if hasattr(self, "_project_map_root"):
                    project = self._project_map_root()
                else:
                    project = project_map.resolve_project_root(
                        getattr(self.config, "project_root", None)
                    )
            except ValueError as e:  # GAIA_PROJECT_ROOT names no directory
                return {"status": "error", "error": str(e), "has_errors": True}
            try:
                run_dir = Path(project) if project else Path.cwd()
            except FileNotFoundError:  # POSIX: the process cwd was deleted
                run_dir = None
            scratch = getattr(self, "scratch_dir", None)
            in_scratch = False
            moved_from = None
            if run_dir is not None and not run_dir.is_dir():
                moved_from, run_dir = run_dir, None
            # A root guessed from the process cwd is the daemon's launch folder.
            chosen_root = getattr(self.config, "project_root", None) or os.environ.get(
                PROJECT_ROOT_ENV
            )
            if chosen_root and not project and not full_access:
                return {
                    "status": "error",
                    "error": f"Access denied: the project root {chosen_root} "
                    "is outside the agent's allowed paths, so a snippet "
                    "cannot run from it. Add it to the allowed paths, or "
                    f"unset {PROJECT_ROOT_ENV}.",
                    "has_errors": True,
                }
            if run_dir is None or (
                not chosen_root
                and scratch is not None
                and not self.path_validator.is_path_allowed(str(run_dir))
            ):
                project = None
                if scratch is None:
                    return {
                        "status": "error",
                        "error": (
                            "Cannot run Python: its working folder "
                            f"{moved_from or 'the current directory'} no "
                            "longer exists. Ask the user to re-open the "
                            "project folder, or set GAIA_PROJECT_ROOT."
                        ),
                        "has_errors": True,
                        "executed": False,
                    }
                # A UI server's cwd is its install dir; the scratch dir is ours.
                logger.info(
                    "run_python: %s is not usable; running in scratch dir %s",
                    moved_from or run_dir,
                    scratch,
                )
                run_dir = scratch
                in_scratch = True
            if in_scratch:
                # Shared temp space: another process's cleanup or a temp
                # cleaner can delete it under a live chat.
                try:
                    run_dir = self._live_scratch_dir()
                except OSError as e:
                    logger.error("run_python: scratch dir unusable: %s", e)
                    return _start_failure("Python", Path(run_dir), e)
            if _python_path_refused(self, str(run_dir), full_access):
                return {
                    "status": "error",
                    "error": f"Access denied: {run_dir} is not in allowed "
                    "paths, so a snippet cannot run from it. Add it to the "
                    "agent's allowed paths, or set GAIA_PROJECT_ROOT to an "
                    "allowed project.",
                    "has_errors": True,
                }
            env = child_env(relaunch_self=True)
            env["PYTHONIOENCODING"] = "utf-8"
            if not full_access:
                env[GUARDED_FOLDERS_ENV] = _guarded_folders()
            env["PYTHONUTF8"] = "1"
            env.setdefault("PYTHONUNBUFFERED", "1")
            if project:
                _with_project_paths(env, project)

            # Temp keeps the snippet out of the workspace. Its own folder,
            # because a script's folder comes first on sys.path and any
            # stray temp/h2.py would otherwise replace the real module.
            snippet_dir = Path(tempfile.mkdtemp(prefix="gaia-run-"))
            snippet = snippet_dir / "snippet.py"
            snippet.write_text(code, encoding="utf-8")
            cmd = python_command(snippet)
            detail = describe_code(code)
            writes = may_write_files(code)
            if writes:
                note_untracked("run_python", detail)
            watch = watch_folders(*folders_named_in(code), run_dir, project)
            started = time.time()
            start = time.monotonic()
            try:
                named = None
                if writes:
                    try:
                        # A file the snippet moves or renames can be put back.
                        named = watch_script_folders(
                            folders_named_in(code), "run_python"
                        )
                    except SnapshotError as e:
                        return {
                            "status": "error",
                            "error": f"Not run: {e}",
                            "has_errors": True,
                            "executed": False,
                        }
                try:
                    job = run_python_job(
                        cmd,
                        cwd=str(run_dir),
                        env=env,
                        timeout=timeout,
                        should_stop=lambda: stop_requested(self),
                        watch=watch,
                        ignore=[snippet],
                        marked=not full_access,
                    )
                except BaseException:
                    if not writes:  # it may have run part-way: assume it wrote
                        note_untracked("run_python", detail)
                    _record_folder_changes(named)
                    raise
                undo_note = _record_folder_changes(named)
                if not writes:
                    # Read-only by its code; the folders it ran in confirm it.
                    written, complete = files_written_by(job, watch, started, [snippet])
                    note_untracked(
                        "run_python",
                        detail,
                        written,
                        may_write=bool(written) or not complete,
                    )
                if job.stopped:
                    return _stopped_run_result(self, job, timeout)
                r = job.run
            except OSError as e:
                logger.error("run_python could not start in %s: %s", run_dir, e)
                return _start_failure(cmd[0], Path(run_dir), e)
            finally:
                try:
                    shutil.rmtree(snippet_dir)
                except OSError as e:
                    # A process the snippet started can still hold it open.
                    logger.warning(
                        "run_python: could not remove %s: %s", snippet_dir, e
                    )
            notes = [finished_job_note(job), undo_note]
            if moved_from is not None:
                notes.append(
                    f"The working folder {moved_from} no longer exists, so "
                    f"this ran in your scratch directory {run_dir} instead. "
                    "Relative paths resolve there; use absolute paths."
                )
            elif in_scratch:
                notes.append(
                    f"Ran in your scratch directory {run_dir}: the working "
                    "directory is not in the allowed paths. Relative paths "
                    "resolve there, so use absolute paths for the user's "
                    "files."
                )
            notes.append(_tool_import_hint(r.stderr, tool_names))

            result = _python_run_result(
                r,
                self._retain_run_output(r.stdout, 8000),
                self._retain_run_output(r.stderr, 2000),
                time.monotonic() - start,
                " ".join(n for n in notes if n) or None,
                system_python_runs=_shell_runs_any_python(self),
                snippet_chars=len(code),
                tools=self._tools_registry,
            )
            return attach_check(
                result,
                check_from_python_run(
                    snippet_target(code),
                    r.returncode,
                    r.stdout,
                    r.stderr,
                    source=code,
                ),
            )
