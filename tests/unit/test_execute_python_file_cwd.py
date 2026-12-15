# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""``execute_python_file`` must let a project's test file import the project.

It used to run every script from the script's own folder, so
``tests/test_dates.py`` doing ``from toybox import dates`` failed with
``ModuleNotFoundError`` — the project root was neither the cwd nor on the
import path — and the agent retried the identical call until the loop guard
ended the run.

Outside a project there is nothing to put on the path, and guessing costs more
than it buys: the script runs from its own folder with the environment
untouched, exactly as before.
"""

from __future__ import annotations

import os
from unittest.mock import patch

import pytest

pytest.importorskip("gaiapy")

from gaiapy.chat_agent import ChatAgent, ChatAgentConfig  # noqa: E402

from gaia.agents.base.project_map import (  # noqa: E402
    AUTO_INDEX_ENV,
    PROJECT_ROOT_ENV,
)
from gaia.agents.base.tools import _TOOL_REGISTRY  # noqa: E402
from gaia.agents.tools.python_tools import _python_script_run_context  # noqa: E402


@pytest.fixture(autouse=True)
def no_inherited_project_root(monkeypatch):
    """The developer's own ``GAIA_PROJECT_ROOT`` must not steer these tests."""
    monkeypatch.delenv(PROJECT_ROOT_ENV, raising=False)


@pytest.fixture
def project(tmp_path):
    """A tiny project: ``pkg/mod.py`` and a test file that imports it."""
    root = tmp_path / "project"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "mod.py").write_text("VALUE = 42\n", encoding="utf-8")
    # A manifest at the root is what makes this a project to resolve_project_root.
    (root / "pyproject.toml").write_text("[project]\nname = 'toy'\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_x.py").write_text(
        "import os\n"
        "from pkg import mod\n"
        "print('value', mod.VALUE)\n"
        "print('cwd', os.getcwd())\n",
        encoding="utf-8",
    )
    return root.resolve()


def _build_agent(config):
    with (
        patch("gaiapy.chat_agent.RAGSDK"),
        patch("gaiapy.chat_agent.RAGConfig"),
    ):
        return ChatAgent(config)


@pytest.fixture
def make_execute_python_file(project):
    """Build the agent from a chosen cwd and hand back its registered tool."""
    saved = dict(_TOOL_REGISTRY)

    def build(allowed_path=None):
        config = ChatAgentConfig(
            silent_mode=True, allowed_paths=[str(allowed_path or project)]
        )
        _build_agent(config)
        entry = _TOOL_REGISTRY.get("execute_python_file")
        assert entry is not None, "execute_python_file was not registered"
        return entry["function"]

    try:
        yield build
    finally:
        _TOOL_REGISTRY.clear()
        _TOOL_REGISTRY.update(saved)


class TestTheToolRunsProjectTests:
    def test_a_test_file_can_import_the_project(
        self, make_execute_python_file, project, monkeypatch
    ):
        monkeypatch.chdir(project)
        execute_python_file = make_execute_python_file()

        result = execute_python_file(file_path=str(project / "tests" / "test_x.py"))

        assert result["status"] == "success", result
        assert result["return_code"] == 0, result["stderr"]
        assert "value 42" in result["stdout"]
        assert f"cwd {project}" in result["stdout"]

    def test_it_works_when_launched_from_a_subdirectory(
        self, make_execute_python_file, project, monkeypatch
    ):
        """Launching from ``project/tests`` must still resolve to ``project``."""
        monkeypatch.chdir(project / "tests")
        execute_python_file = make_execute_python_file()

        result = execute_python_file(file_path=str(project / "tests" / "test_x.py"))

        assert result["status"] == "success", result
        assert result["return_code"] == 0, result["stderr"]
        assert "value 42" in result["stdout"]
        assert f"cwd {project}" in result["stdout"]

    def test_a_tilde_path_runs_the_file_under_home(
        self, make_execute_python_file, project, monkeypatch
    ):
        monkeypatch.setenv("HOME", str(project.parent))
        monkeypatch.setenv("USERPROFILE", str(project.parent))
        monkeypatch.chdir(project)
        execute_python_file = make_execute_python_file()

        result = execute_python_file(file_path="~/project/tests/test_x.py")

        assert result["status"] == "success", result
        assert result["return_code"] == 0, result["stderr"]
        assert "value 42" in result["stdout"]

    def test_an_unusable_project_root_is_a_tool_error_not_a_crash(
        self, make_execute_python_file, project, monkeypatch, tmp_path
    ):
        """``resolve_project_root`` rejects a non-directory — the tool reports it."""
        monkeypatch.chdir(project)
        monkeypatch.setenv(PROJECT_ROOT_ENV, str(project / "pyproject.toml"))
        execute_python_file = make_execute_python_file()

        result = execute_python_file(file_path=str(project / "tests" / "test_x.py"))

        assert result["status"] == "error"
        assert "not a directory" in result["error"]


class TestTheFlagshipFollowsItsProjectMap:
    """GaiaAgent mixes in ProjectMapMixin, whose root is resolved once per
    session. A script must run in that tree even after the process ``chdir``s,
    or the project map and the script's working directory name two projects."""

    def test_the_script_runs_in_the_mapped_project_after_a_chdir(
        self, project, tmp_path, monkeypatch
    ):
        gaiapy = pytest.importorskip("gaiapy.agent")
        monkeypatch.setenv("GAIA_MEMORY_DISABLED", "1")
        monkeypatch.setenv(AUTO_INDEX_ENV, "0")
        monkeypatch.chdir(project / "tests")
        saved = dict(_TOOL_REGISTRY)
        try:
            agent = gaiapy.GaiaAgent(
                config=gaiapy.GaiaAgentConfig(
                    silent_mode=True, allowed_paths=[str(tmp_path)]
                )
            )
            execute_python_file = _TOOL_REGISTRY["execute_python_file"]["function"]
            assert agent._project_map_root() == str(project)
            # Nothing here is a project; a fresh resolve would find none.
            monkeypatch.chdir(tmp_path)

            result = execute_python_file(file_path=str(project / "tests" / "test_x.py"))
        finally:
            _TOOL_REGISTRY.clear()
            _TOOL_REGISTRY.update(saved)

        assert result["status"] == "success", result
        assert result["return_code"] == 0, result["stderr"]
        assert f"cwd {project}" in result["stdout"]


class TestNoProject:
    """``resolve_project_root`` returning ``None`` must not change anything."""

    def test_a_script_outside_any_project_runs_from_its_own_folder(
        self, make_execute_python_file, tmp_path, monkeypatch
    ):
        loose = tmp_path / "loose"
        loose.mkdir()
        (loose / "data.txt").write_text("payload\n", encoding="utf-8")
        (loose / "script.py").write_text(
            "import os\n"
            "print('cwd', os.getcwd())\n"
            "print('data', open('data.txt').read().strip())\n"
            "print('pythonpath', os.environ.get('PYTHONPATH', '<unset>'))\n",
            encoding="utf-8",
        )
        monkeypatch.delenv("PYTHONPATH", raising=False)
        monkeypatch.chdir(tmp_path)
        execute_python_file = make_execute_python_file(allowed_path=tmp_path)

        result = execute_python_file(file_path=str(loose / "script.py"))

        assert result["status"] == "success", result
        assert result["return_code"] == 0, result["stderr"]
        # Relative reads resolve next to the script, and nothing is injected
        # onto the import path — the pre-fix behaviour, kept.
        assert f"cwd {loose.resolve()}" in result["stdout"]
        assert "data payload" in result["stdout"]
        assert "pythonpath <unset>" in result["stdout"]


class TestRunContext:
    def test_a_script_under_the_project_runs_from_the_project(self, project):
        run_dir, env = _python_script_run_context(
            project / "tests" / "test_x.py", project
        )

        assert run_dir == project
        assert env["PYTHONPATH"].split(os.pathsep)[0] == str(project)

    @pytest.mark.parametrize("inside", [True, False])
    def test_gaia_internal_credentials_stay_out_of_the_script(
        self, project, tmp_path, monkeypatch, inside
    ):
        monkeypatch.setenv("GAIA_MODEL_BROKER_TOKEN", "secret")
        monkeypatch.setenv("SOME_USER_SETTING", "kept")
        script = project / "tests" / "test_x.py" if inside else tmp_path / "s.py"

        _, env = _python_script_run_context(script, project)

        assert "GAIA_MODEL_BROKER_TOKEN" not in env
        assert env["SOME_USER_SETTING"] == "kept"

    def test_an_existing_pythonpath_is_kept(self, project, monkeypatch):
        monkeypatch.setenv("PYTHONPATH", "/somewhere/else")

        _, env = _python_script_run_context(project / "tests" / "test_x.py", project)

        assert env["PYTHONPATH"] == os.pathsep.join([str(project), "/somewhere/else"])

    def test_a_script_outside_the_project_runs_from_its_own_folder(
        self, project, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("PYTHONPATH", "/untouched")
        outside = tmp_path / "elsewhere" / "script.py"
        outside.parent.mkdir()
        outside.write_text("print('hi')\n", encoding="utf-8")

        run_dir, env = _python_script_run_context(outside, project)

        assert run_dir == outside.parent.resolve()
        assert env["PYTHONPATH"] == "/untouched"

    def test_no_project_leaves_the_environment_alone(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PYTHONPATH", "/untouched")
        script = tmp_path / "loose" / "script.py"
        script.parent.mkdir()
        script.write_text("print('hi')\n", encoding="utf-8")

        run_dir, env = _python_script_run_context(script, None)

        assert run_dir == script.parent.resolve()
        assert env["PYTHONPATH"] == "/untouched"
