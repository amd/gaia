# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``run_python`` and ``execute_python_file`` work inside the frozen agent (#5088).

A PyInstaller build has no interpreter: ``sys.executable`` is the agent binary,
so ``[sys.executable, script]`` handed the script path to the agent's own
argument parser and nothing ever ran. The TUI still showed the call as a
success, because the tool returned ``status: success`` for a non-zero exit.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from unittest.mock import patch

import pytest

pytest.importorskip("gaiapy")

from gaiapy.chat_agent import ChatAgent, ChatAgentConfig  # noqa: E402

import gaia_python_runner as python_runner  # noqa: E402
from gaia.agents.base.project_map import PROJECT_ROOT_ENV  # noqa: E402
from gaia.agents.base.tools import _TOOL_REGISTRY  # noqa: E402
from gaia.agents.tools.python_jobs import PythonJob  # noqa: E402
from gaia_python_runner import (  # noqa: E402
    RUN_PYTHON_FILE_FLAG,
    python_command,
    requests_run_python_file,
)

FAKE_BINARY = os.path.join("C:\\", "Program Files", "GAIA", "gaia-agent.exe")


@pytest.fixture(autouse=True)
def no_inherited_project_root(monkeypatch):
    monkeypatch.delenv(PROJECT_ROOT_ENV, raising=False)


@pytest.fixture
def frozen(monkeypatch):
    """This process as PyInstaller presents it: frozen, executable = the agent."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", FAKE_BINARY)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname = 'toy'\n", encoding="utf-8")
    return root.resolve()


@pytest.fixture
def tools(project, monkeypatch):
    """The agent's registered Python tools, keyed by name."""
    monkeypatch.chdir(project)
    saved = dict(_TOOL_REGISTRY)
    with (
        patch("gaiapy.chat_agent.RAGSDK"),
        patch("gaiapy.chat_agent.RAGConfig"),
    ):
        ChatAgent(ChatAgentConfig(silent_mode=True, allowed_paths=[str(project)]))
    try:
        yield {
            name: _TOOL_REGISTRY[name]["function"]
            for name in ("run_python", "execute_python_file")
        }
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


def _completed(argv, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _spawn(**finished):
    """Stand in for the child: a job that ran to completion."""
    return patch(
        "gaia.agents.tools.python_tools.run_python_job",
        return_value=PythonJob(_completed([], **finished), None, []),
    )


# ---------------------------------------------------------------------------
# The command each tool builds
# ---------------------------------------------------------------------------


def test_from_source_the_interpreter_runs_the_script_through_the_runner():
    cmd = python_command("s.py", ["a", "b"])

    assert cmd[:2] == [sys.executable, "-c"]
    assert "run_python_file" in cmd[2]
    assert cmd[3:] == ["s.py", "a", "b"]


def test_frozen_the_binary_is_asked_for_its_runner_mode(frozen):
    cmd = python_command("s.py", ["a"])

    assert cmd == [FAKE_BINARY, RUN_PYTHON_FILE_FLAG, "s.py", "a"]


def test_frozen_run_python_never_hands_the_script_to_the_agent_parser(
    frozen, tools, project
):
    with _spawn(stdout="42\n") as spawn:
        result = tools["run_python"](code="print(6 * 7)")

    argv = spawn.call_args.args[0]
    assert argv[0] == FAKE_BINARY
    assert argv[1] == RUN_PYTHON_FILE_FLAG
    assert argv[2].endswith(".py") and len(argv) == 3
    assert result["status"] == "success", result


def test_frozen_linux_run_python_reuses_the_bundle_and_its_libraries(
    frozen, tools, project, monkeypatch
):
    """The relaunch reuses this one-file bundle: no reset, which unpacks the
    whole agent again on every call, and the bundle path it loads through."""
    bundle = "/tmp/_MEIabc"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "_MEIPASS", bundle, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", f"{bundle}:/opt/rocm/lib")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/rocm/lib")
    monkeypatch.setenv("PYINSTALLER_RESET_ENVIRONMENT", "1")
    with _spawn(stdout="42\n") as spawn:
        tools["run_python"](code="print(6 * 7)")

    env = spawn.call_args.kwargs["env"]
    assert env["LD_LIBRARY_PATH"] == f"{bundle}:/opt/rocm/lib"
    assert "PYINSTALLER_RESET_ENVIRONMENT" not in env


def test_frozen_execute_python_file_passes_its_args_after_the_script(
    frozen, tools, project
):
    script = project / "job.py"
    script.write_text("print('hi')\n", encoding="utf-8")

    with _spawn() as spawn:
        tools["execute_python_file"](file_path=str(script), args="--rows 3")

    assert spawn.call_args.args[0] == [
        FAKE_BINARY,
        RUN_PYTHON_FILE_FLAG,
        str(script),
        "--rows",
        "3",
    ]


# ---------------------------------------------------------------------------
# A failed run reads as a failure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["run_python", "execute_python_file"])
def test_a_non_zero_exit_is_an_error_with_the_stderr(tool, tools, project):
    code = "import sys\nprint('partial')\nsys.exit('bom.xlsx could not be written')\n"
    if tool == "run_python":
        result = tools[tool](code=code)
    else:
        script = project / "fails.py"
        script.write_text(code, encoding="utf-8")
        result = tools[tool](file_path=str(script))

    assert result["status"] == "error", result
    assert result["has_errors"] is True
    assert result["return_code"] == 1
    assert "partial" in result["stdout"]
    assert "bom.xlsx could not be written" in result["stderr"]
    assert "exited with code 1" in result["error"]
    assert "bom.xlsx could not be written" in result["error"]


@pytest.mark.parametrize("tool", ["run_python", "execute_python_file"])
def test_the_agent_parser_rejecting_the_script_is_an_error(tool, tools, project):
    """The exact #5088 failure: exit 2, argparse's complaint on stderr."""
    stderr = "gaia-agent-gaia-stdio: error: unrecognized arguments: C:/t.py\n"
    script = project / "t.py"
    script.write_text("print(1)\n", encoding="utf-8")
    with _spawn(returncode=2, stderr=stderr):
        if tool == "run_python":
            result = tools[tool](code="print(1)")
        else:
            result = tools[tool](file_path=str(script))

    assert result["status"] == "error", result
    assert "unrecognized arguments" in result["error"]


@pytest.mark.parametrize("tool", ["run_python", "execute_python_file"])
def test_a_start_failure_is_an_error_naming_the_program(tool, frozen, tools, project):
    script = project / "t.py"
    script.write_text("print(1)\n", encoding="utf-8")
    with patch(
        "gaia.agents.tools.python_tools.run_python_job",
        side_effect=FileNotFoundError(2, "not found"),
    ):
        if tool == "run_python":
            result = tools[tool](code="print(1)")
        else:
            result = tools[tool](file_path=str(script))

    assert result["status"] == "error", result
    assert result["has_errors"] is True
    assert FAKE_BINARY in result["error"]


def test_the_ui_event_reports_the_failure(tools):
    """What the TUI trace shows: ``success`` must be False for a failed run."""
    from gaia.ui.sse_handler import SSEOutputHandler

    result = tools["run_python"](code="raise SystemExit(3)")
    handler = SSEOutputHandler()
    handler.print_tool_usage("run_python")
    handler.pretty_print_json(result, title="Tool Result")
    event = handler.event_queue.get_nowait()
    while event.get("type") != "tool_result":
        event = handler.event_queue.get_nowait()

    assert event["success"] is False
    assert "exited with code 3" in event["summary"]


# ---------------------------------------------------------------------------
# The frozen child behaves like ``python script.py``
# ---------------------------------------------------------------------------

#: Stand-in for the frozen binary's entry point: the same dispatch call.
_CHILD = (
    "import sys\n"
    "from gaia_python_runner import requests_run_python_file, "
    "run_python_file\n"
    "assert requests_run_python_file(sys.argv[1:])\n"
    "sys.exit(run_python_file(sys.argv[2:]))\n"
)


def _run_both(script, args, cwd, env):
    """``(python script args, runner script args)``, same cwd/env/stdin."""
    common = dict(
        cwd=str(cwd),
        env=env,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    real = subprocess.run([sys.executable, str(script), *args], **common)
    frozen = subprocess.run(
        [sys.executable, "-c", _CHILD, RUN_PYTHON_FILE_FLAG, str(script), *args],
        **common,
    )
    return real, frozen


@pytest.fixture
def child_env(project):
    """The project on the path, as the tools set it, plus this checkout's runner."""
    runner_root = os.path.dirname(python_runner.__file__)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(project), runner_root])
    return env


@pytest.mark.parametrize(
    "body,args,code",
    [
        ("print(__name__)", [], 0),
        ("import sys\nprint(sys.argv[1:])", ["a", "b c"], 0),
        ("import sys\nprint(sys.stdin.read() == '')", [], 0),
        ("import os\nprint(os.getcwd())", [], 0),
        ("import sys\nsys.exit(4)", [], 4),
        ("import sys\nsys.exit()", [], 0),
        ("import sys\nsys.exit('message')", [], 1),
        ("raise ValueError('boom')", [], 1),
        ("from pkg import VALUE\nprint(VALUE)", [], 0),
        ("import helper\nprint(helper.X)", [], 0),
    ],
)
def test_the_runner_matches_the_interpreter(project, child_env, body, args, code):
    (project / "pkg").mkdir(exist_ok=True)
    (project / "pkg" / "__init__.py").write_text("VALUE = 42\n", encoding="utf-8")
    scripts = project / "scripts"
    scripts.mkdir(exist_ok=True)
    (scripts / "helper.py").write_text("X = 'sibling'\n", encoding="utf-8")
    script = scripts / "main.py"
    script.write_text(textwrap.dedent(body) + "\n", encoding="utf-8")

    real, frozen = _run_both(script, args, project, child_env)

    assert real.returncode == code, real.stderr
    assert frozen.returncode == real.returncode, frozen.stderr
    assert frozen.stdout == real.stdout
    assert frozen.stderr.splitlines()[-1:] == real.stderr.splitlines()[-1:]


def test_a_traceback_shows_the_script_not_the_runner(project, child_env):
    script = project / "boom.py"
    script.write_text("def f():\n    1 / 0\n\nf()\n", encoding="utf-8")

    _, frozen = _run_both(script, [], project, child_env)

    assert "ZeroDivisionError" in frozen.stderr
    assert str(script) in frozen.stderr
    assert "runpy" not in frozen.stderr
    assert "python_runner" not in frozen.stderr


def test_a_missing_script_exits_2(project, child_env):
    _, frozen = _run_both(project / "nope.py", [], project, child_env)

    assert frozen.returncode == 2
    assert "can't open file" in frozen.stderr


def test_only_the_flag_in_first_position_selects_the_runner():
    assert requests_run_python_file([RUN_PYTHON_FILE_FLAG, "x.py"])
    assert not requests_run_python_file([])
    assert not requests_run_python_file(["--dev", RUN_PYTHON_FILE_FLAG])


def test_the_runner_module_imports_only_the_stdlib():
    """It runs before the user's script, in the same process."""
    import ast

    tree = ast.parse(open(python_runner.__file__, encoding="utf-8").read())
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}, imported


def test_frozen_the_child_keeps_pyinstallers_environment(frozen, tools, monkeypatch):
    """Without ``_PYI_*`` a one-file child unpacks the whole binary again."""
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", "/tmp/_MEI1234")
    with _spawn() as spawn:
        tools["run_python"](code="print(1)")

    env = spawn.call_args.kwargs["env"]
    assert env["_PYI_APPLICATION_HOME_DIR"] == "/tmp/_MEI1234"


def test_frozen_output_is_utf8_whatever_the_console_codec(project, child_env):
    """A frozen interpreter ignores PYTHONIOENCODING; the tools decode UTF-8."""
    script = project / "tick.py"
    script.write_text("print('done \u2713')\n", encoding="utf-8")
    child_env["PYTHONIOENCODING"] = "cp1252"
    frozen_child = "import sys\nsys.frozen = True\n" + _CHILD

    result = subprocess.run(
        [sys.executable, "-c", frozen_child, RUN_PYTHON_FILE_FLAG, str(script)],
        cwd=str(project),
        env=child_env,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.decode("utf-8").strip() == "done \u2713"


# ---------------------------------------------------------------------------
# Files a script writes are UTF-8, as the file tools write them
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["run_python", "execute_python_file"])
def test_a_script_runs_in_utf8_mode(tool, tools, project):
    script = project / "job.py"
    script.write_text("print(1)\n", encoding="utf-8")
    args = {"code": "print(1)"} if tool == "run_python" else {"file_path": str(script)}

    with _spawn() as spawn:
        tools[tool](**args)

    assert spawn.call_args.kwargs["env"]["PYTHONUTF8"] == "1"


@pytest.mark.parametrize("tool", ["run_python", "execute_python_file"])
def test_a_script_runs_unbuffered(tool, tools, project, monkeypatch):
    """So a timed-out run still returns what it printed before the kill."""
    monkeypatch.delenv("PYTHONUNBUFFERED", raising=False)
    script = project / "job.py"
    script.write_text("print(1)\n", encoding="utf-8")
    args = {"code": "print(1)"} if tool == "run_python" else {"file_path": str(script)}

    with _spawn() as spawn:
        tools[tool](**args)

    assert spawn.call_args.kwargs["env"]["PYTHONUNBUFFERED"] == "1"


@pytest.mark.parametrize("tool", ["run_python", "execute_python_file"])
def test_the_users_buffering_setting_is_kept(tool, tools, project, monkeypatch):
    monkeypatch.setenv("PYTHONUNBUFFERED", "0")
    script = project / "job.py"
    script.write_text("print(1)\n", encoding="utf-8")
    args = {"code": "print(1)"} if tool == "run_python" else {"file_path": str(script)}

    with _spawn() as spawn:
        tools[tool](**args)

    assert spawn.call_args.kwargs["env"]["PYTHONUNBUFFERED"] == "0"


_WRITES_TEXT = (
    "from pathlib import Path\n"
    "with open('opened.md', 'w') as f:\n"
    "    f.write('26.45 \\u00b0C')\n"
    "Path('pathlib.md').write_text('26.45 \\u00b0C')\n"
    "print(open('opened.md').read() == Path('pathlib.md').read_text())\n"
)


@pytest.mark.parametrize("frozen_build", [False, True])
def test_a_file_a_script_writes_without_an_encoding_is_utf8(
    frozen_build, project, child_env
):
    """``open(path, "w")`` wrote cp1252 on Windows: the degree sign became 0xB0.

    ``-X utf8=0`` stands in for a frozen interpreter, which ignores PYTHONUTF8.
    """
    script = project / "report.py"
    script.write_text(_WRITES_TEXT, encoding="utf-8")
    child_env["PYTHONUTF8"] = "1"
    # A non-UTF-8 locale codec on Linux too (Windows ignores it: cp1252 there).
    child_env["LC_ALL"] = "C"
    child = ("import sys\nsys.frozen = True\n" if frozen_build else "") + _CHILD
    argv = [sys.executable, "-X", "utf8=0"] if frozen_build else [sys.executable]

    result = subprocess.run(
        [*argv, "-c", child, RUN_PYTHON_FILE_FLAG, str(script)],
        cwd=str(project),
        env=child_env,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == b"True"
    for name in ("opened.md", "pathlib.md"):
        assert (project / name).read_bytes() == "26.45 \u00b0C".encode("utf-8")


# ---------------------------------------------------------------------------
# A script that starts sys.executable itself reaches the binary too
# ---------------------------------------------------------------------------

from gaia_python_runner import (  # noqa: E402
    BUNDLED_LIBRARIES,
    interpreter_request,
)

#: Stand-in for the frozen entry point's ``dispatch`` call; 97 = "not Python".
_DISPATCH = (
    "import sys\n"
    "from gaia_python_runner import dispatch\n"
    "code = dispatch(sys.argv[1:])\n"
    "sys.exit(97 if code is None else code)\n"
)


def _dispatch(argv, cwd, env):
    return subprocess.run(
        [sys.executable, "-c", _DISPATCH, *argv],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize(
    "argv,expected",
    [
        (["-m", "pip", "install", "x"], ("module", "pip", ["install", "x"])),
        (["-mjson.tool", "f"], ("module", "json.tool", ["f"])),
        (["-c", "print(1)", "a"], ("code", "print(1)", ["a"])),
        (["-u", "-X", "utf8", "s.py", "a"], ("file", "s.py", ["a"])),
        (["s.py"], ("file", "s.py", [])),
    ],
)
def test_python_command_lines_are_recognised(argv, expected):
    assert interpreter_request(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--json-events"],
        ["--host", "127.0.0.1", "--port", "8141"],
        ["--serve"],
        ["--dev", "--full-access"],
        ["-h"],
        ["-m"],
        ["-u"],
    ],
)
def test_the_agents_own_argv_is_left_to_the_agent(argv):
    assert interpreter_request(argv) is None


def test_pip_says_nothing_can_be_installed_and_what_is_there(project, child_env):
    result = _dispatch(["-m", "pip", "install", "pypdf"], project, child_env)

    assert result.returncode == 1
    assert "can't be installed" in result.stderr
    for name in BUNDLED_LIBRARIES:
        assert name in result.stderr
    assert "unrecognized arguments" not in result.stderr


def test_a_module_runs_as_main(project, child_env):
    data = project / "d.json"
    data.write_text('{"b": 1}', encoding="utf-8")

    result = _dispatch(["-m", "json.tool", str(data)], project, child_env)

    assert result.returncode == 0, result.stderr
    assert '"b": 1' in result.stdout


def test_a_missing_module_is_reported_like_python(project, child_env):
    result = _dispatch(["-m", "no_such_module_xyz"], project, child_env)

    assert result.returncode == 1
    assert "No module named no_such_module_xyz" in result.stderr


def test_code_runs_with_its_arguments(project, child_env):
    result = _dispatch(
        ["-c", "import sys; print(__name__, sys.argv)", "a"], project, child_env
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "__main__ ['-c', 'a']"


def test_code_traceback_names_the_code_not_the_runner(project, child_env):
    result = _dispatch(["-c", "1 / 0"], project, child_env)

    assert result.returncode == 1
    assert 'File "<string>"' in result.stderr
    assert "ZeroDivisionError" in result.stderr
    assert "python_runner" not in result.stderr


def test_a_file_with_interpreter_flags_runs(project, child_env):
    script = project / "s.py"
    script.write_text("import sys\nprint(sys.argv[1:])\n", encoding="utf-8")

    result = _dispatch(["-u", str(script), "x"], project, child_env)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "['x']"


@pytest.mark.parametrize(
    "argv,expected",
    [
        (
            ["-I", "-X", "utf8", "-m", "gaia.toolhost", "--builtin", "fence"],
            (True, True),
        ),
        (["-X", "utf8=1", "s.py"], (False, True)),
        (["-I", "s.py"], (True, False)),
        (["-X", "dev", "-m", "json.tool"], (False, False)),
        (["s.py", "-I"], (False, False)),
    ],
)
def test_isolation_and_utf8_are_read_from_the_leading_options(argv, expected):
    assert python_runner.interpreter_options(argv) == expected


def test_isolated_mode_keeps_the_working_folder_off_the_import_path(tmp_path):
    """gaiacpp starts the tool host with -I so a project's own module can't stand in for GAIA's."""
    work = tmp_path / "work"
    work.mkdir()
    (work / "shadow_mod_x.py").write_text("print('shadowed')\n", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.dirname(python_runner.__file__)

    # A frozen binary starts with no working folder on sys.path; `python -c` adds one.
    as_frozen = (
        "import os, sys\nsys.path[:] = [p for p in sys.path if p not in ('', os.getcwd())]\n"
        + _DISPATCH
    )

    def run(argv):
        return subprocess.run(
            [sys.executable, "-c", as_frozen, *argv],
            cwd=str(work),
            env=env,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
        )

    plain = run(["-m", "shadow_mod_x"])
    isolated = run(["-I", "-m", "shadow_mod_x"])

    assert plain.returncode == 0 and "shadowed" in plain.stdout, plain.stderr
    assert isolated.returncode == 1
    assert "No module named shadow_mod_x" in isolated.stderr


def test_utf8_mode_writes_text_files_as_utf8_when_frozen(tmp_path):
    out = tmp_path / "out.txt"
    code = f"open({str(out)!r}, 'w').write('caf\\u00e9')"
    frozen_dispatch = "import sys\nsys.frozen = True\n" + _DISPATCH
    env = dict(os.environ)
    env.pop("PYTHONUTF8", None)
    env["PYTHONPATH"] = os.path.dirname(python_runner.__file__)
    result = subprocess.run(
        [sys.executable, "-c", frozen_dispatch, "-X", "utf8", "-c", code],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert out.read_bytes() == "caf\u00e9".encode("utf-8")


def test_an_agent_argv_falls_through_to_the_agent(project, child_env):
    assert _dispatch(["--json-events"], project, child_env).returncode == 97


_HAS = "GAIA's own Python: has "


def _libraries_named(tool):
    description = _TOOL_REGISTRY[tool]["description"]
    line = next(s for s in description.split("\n\n") if s.startswith(_HAS))
    assert "no pip" in line
    named = line.removeprefix(_HAS).split(";")[0].replace("\n", " ")
    return [n.strip() for n in named.split(",")]


@pytest.fixture
def installed(monkeypatch):
    """Which bundled libraries this interpreter has; all of them by default."""
    from gaia.agents.tools import python_tools

    have = set(BUNDLED_LIBRARIES.values())
    real_find_spec = python_tools.importlib.util.find_spec

    def find_spec(name, *args):
        if name in BUNDLED_LIBRARIES.values():
            return real_find_spec("os") if name in have else None
        return real_find_spec(name, *args)

    monkeypatch.setattr(python_tools.importlib.util, "find_spec", find_spec)
    python_tools.script_libraries.cache_clear()
    yield have
    python_tools.script_libraries.cache_clear()


@pytest.mark.parametrize("tool", ["run_python", "execute_python_file"])
def test_the_description_names_the_bundled_libraries(tool, installed, tools):
    from gaia.agents.base.tools import MAX_TOOL_DESCRIPTION_CHARS

    assert _libraries_named(tool) == list(BUNDLED_LIBRARIES.values())
    assert len(_TOOL_REGISTRY[tool]["description"]) <= MAX_TOOL_DESCRIPTION_CHARS


@pytest.fixture
def without_pandas(installed):
    installed.discard("pandas")
    return installed


@pytest.mark.parametrize("tool", ["run_python", "execute_python_file"])
def test_a_library_this_interpreter_lacks_is_not_advertised(
    tool, without_pandas, tools
):
    named = _libraries_named(tool)

    assert "pandas" not in named
    assert named == [n for n in BUNDLED_LIBRARIES.values() if n != "pandas"]


def test_a_frozen_build_names_every_bundled_library(without_pandas, frozen, tools):
    assert _libraries_named("run_python") == list(BUNDLED_LIBRARIES.values())


def test_a_failed_check_is_logged_and_the_library_left_out(installed, monkeypatch):
    from gaia.agents.tools import python_tools

    def broken(name, *args):
        raise ValueError(f"{name}.__spec__ is None")

    monkeypatch.setattr(python_tools.importlib.util, "find_spec", broken)
    python_tools.script_libraries.cache_clear()
    with patch.object(python_tools.logger, "warning") as warning:
        assert python_tools.script_libraries() == ()

    checked = [call.args[1] for call in warning.call_args_list]
    assert checked == list(BUNDLED_LIBRARIES.values())


def _missing(module):
    from gaia.agents.tools.python_tools import _python_run_result

    stderr = (
        'Traceback (most recent call last):\n  File "snippet.py", line 1\n'
        f"ModuleNotFoundError: No module named '{module}'\n"
    )
    return _python_run_result(_completed([], 1, "", stderr), "", stderr, 0.1)


@pytest.mark.parametrize(
    "module, route",
    [("pandas", "using csv to read the file and statistics"), ("numpy", "math")],
)
def test_a_missing_bundled_library_names_the_standard_library_route(module, route):
    error = _missing(module)["error"]

    assert f"No module named '{module}'" in error
    assert f"{module} is not installed in this Python" in error
    assert "Retry now without it" in error
    assert route in error


def test_an_unbundled_missing_module_gets_no_route():
    assert _missing("requests")["error"] == (
        "Python exited with code 1: ModuleNotFoundError: No module named 'requests'"
    )


def test_the_hinted_failure_still_teaches_the_fix_once_a_retry_works(tmp_path):
    from gaia.agents.base.memory import MemoryMixin
    from gaia.agents.base.memory_store import MemoryStore
    from gaia.security import PathValidator

    class _Base:
        def process_query(self, user_input, **kwargs):
            return {"result": ""}

        def _execute_tool(self, tool_name, tool_args):
            return self.next_result

    class Session(MemoryMixin, _Base):
        def __init__(self):
            self._memory_store = MemoryStore(db_path=tmp_path / "m.db")
            self._memory_context = "global"
            self._memory_session_id = "s"
            self.path_validator = PathValidator(allowed_paths=[str(tmp_path)])

        def _embed_text(self, text):
            raise RuntimeError("no embedder in unit tests")

    s = Session()
    try:
        s.process_query("average unit_price per region")
        s.next_result = _missing("pandas")
        s._execute_tool("run_python", {"code": "import pandas as pd"})
        s.next_result = {"status": "success", "return_code": 0}
        s._execute_tool("run_python", {"code": "import csv, statistics"})
        [lesson] = s._memory_store.get_by_category("note", domain="lesson")
    finally:
        s._memory_store.close()

    assert "used `csv`, `statistics` instead" in lesson["content"]


# --- A script that needs a module GAIA's own Python lacks ---------------------
# run_python runs the interpreter GAIA ships, so a project's own packages are
# not importable there; the error points at the system Python instead.

from types import SimpleNamespace  # noqa: E402

from gaia.agents.tools import python_tools  # noqa: E402
from gaia.agents.tools.python_tools import (  # noqa: E402
    _python_run_result,
    _system_python_hint,
    system_python,
)

_MISSING = "ModuleNotFoundError: No module named 'torch.nn'"
_SYSTEM = os.path.join(os.sep, "usr", "bin", "python3")


def _which(found):
    return lambda name: found.get(name)


def _failed(stderr):
    return SimpleNamespace(returncode=1, stderr=stderr)


def test_the_system_python_is_one_on_path_that_is_not_gaias(monkeypatch):
    monkeypatch.setattr(python_tools.shutil, "which", _which({"python3": _SYSTEM}))
    assert system_python() == _SYSTEM


def test_gaias_own_interpreter_is_not_the_system_python(monkeypatch):
    monkeypatch.setattr(
        python_tools.shutil, "which", _which({"python3": sys.executable})
    )
    assert system_python() is None


def test_the_windows_store_stub_is_not_a_python(monkeypatch):
    stub = os.path.join("C:\\", "Users", "x", "WindowsApps", "python.exe")
    monkeypatch.setattr(python_tools.shutil, "which", _which({"python": stub}))
    assert system_python() is None


def test_a_venvs_base_python_is_a_different_python(monkeypatch, tmp_path):
    """The venv's interpreter links to the base one, which has other packages."""
    venv = tmp_path / "venv"
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setattr(
        python_tools.shutil, "which", _which({"python3": sys.executable})
    )
    assert system_python() == sys.executable


def test_the_venvs_own_python_is_not_the_system_python(monkeypatch, tmp_path):
    venv = tmp_path / "venv"
    own = str(venv / "bin" / "python3")
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "base"))
    monkeypatch.setattr(python_tools.shutil, "which", _which({"python3": own}))
    assert system_python() is None


@pytest.mark.parametrize(
    "has_shell, full_access, expected",
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_the_hint_needs_a_shell_that_would_run_it(has_shell, full_access, expected):
    """Outside full access the shell refuses a Python that is not on its list."""
    from gaia.agents.tools.python_tools import _shell_runs_any_python

    agent = SimpleNamespace(
        _tools_registry={"run_shell_command": {}} if has_shell else {},
        full_access_active=lambda: full_access,
    )
    assert _shell_runs_any_python(agent) is expected


def test_python_is_used_when_there_is_no_python3(monkeypatch):
    monkeypatch.setattr(python_tools.shutil, "which", _which({"python": _SYSTEM}))
    assert system_python() == _SYSTEM


def test_a_missing_module_names_the_system_python(monkeypatch):
    monkeypatch.setattr(python_tools, "system_python", lambda: _SYSTEM)
    result = _python_run_result(
        _failed(_MISSING), "", _MISSING, 0.1, system_python_runs=True
    )
    assert result["status"] == "error"
    assert "has no torch" in result["error"]
    assert _SYSTEM in result["error"]
    assert "run_shell_command" in result["error"]


@pytest.mark.parametrize(
    "stderr, shell_tool, other",
    [
        (_MISSING, False, _SYSTEM),  # no shell tool to run it with
        (_MISSING, True, None),  # no other Python on this machine
        ("ZeroDivisionError: division by zero", True, _SYSTEM),  # not an import
    ],
)
def test_no_hint_without_a_way_to_act_on_it(monkeypatch, stderr, shell_tool, other):
    monkeypatch.setattr(python_tools, "system_python", lambda: other)
    assert _system_python_hint(stderr, shell_tool) is None
    result = _python_run_result(
        _failed(stderr), "", stderr, 0.1, system_python_runs=shell_tool
    )
    assert "system Python" not in result["error"]


def test_a_bundled_library_keeps_its_own_hint(monkeypatch):
    """pandas missing from a source install is retried without it, not rerouted."""
    monkeypatch.setattr(python_tools, "system_python", lambda: _SYSTEM)
    stderr = "ModuleNotFoundError: No module named 'pandas'"
    result = _python_run_result(
        _failed(stderr), "", stderr, 0.1, system_python_runs=True
    )
    assert "pip is not available" in result["error"]
    assert "system Python" not in result["error"]


def test_the_description_says_whose_python_this_is():
    from gaia.agents.tools.python_tools import _lists_script_libraries

    def sample():
        """Run.

        {script_libraries}
        """

    assert "GAIA's own Python: has " in _lists_script_libraries(sample).__doc__
