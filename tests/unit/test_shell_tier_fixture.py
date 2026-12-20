# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Which shell commands run, ask or are refused agrees with gaiacpp.

gaiacpp runs tests/fixtures/shell_tier_cases.json too
(cpp/tests/test_parity_guards.cpp), so a rule changed on one side fails the
other side's test until the fixture and both agents agree again.
"""

import json
import re
from pathlib import Path

import pytest

from gaia.agents.tools import shell_tools
from gaia.agents.tools.shell_tools import (
    TIER_CONFIRM,
    TIER_CONFIRM_ONCE,
    ShellToolsMixin,
)
from gaia.security import PathValidator
from gaia.skills.human_only import AGENT_CHILD_ENV

_REPO = Path(__file__).resolve().parents[2]
_FIXTURE = json.loads(
    (_REPO / "tests" / "fixtures" / "shell_tier_cases.json").read_text(encoding="utf-8")
)
_CASES = _FIXTURE["cases"]


class _Host(ShellToolsMixin):
    def __init__(self, root):
        self.path_validator = PathValidator(allowed_paths=[root])

    def full_access_active(self):
        return False


def _verdict(host, command, cwd):
    args = {"command": command, "working_directory": cwd}
    if host.skill_grant_covers_call("run_shell_command", args):
        return "run"
    error, _ = host._line_verdict(command, cwd)
    if error is None or error.get("tier") in (TIER_CONFIRM, TIER_CONFIRM_ONCE):
        return "ask"
    return "refuse"


@pytest.fixture
def work(tmp_path, monkeypatch):
    folder = tmp_path / "work"
    for name, text in _FIXTURE["files"].items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    # Python expands $HOME and searches it: pin it, or the runner's home decides.
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("KEY=1\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(folder)
    return folder


def test_the_fixture_covers_every_verdict():
    verdicts = [case["verdict"] for case in _CASES]
    assert {"run", "ask", "refuse"} == set(verdicts)
    assert verdicts.count("refuse") > 20
    assert verdicts.count("ask") > 15


@pytest.mark.parametrize("case", _CASES, ids=[c["command"] for c in _CASES])
def test_shell_tier_matches_the_shared_fixture(work, case):
    host = _Host(str(work))

    assert _verdict(host, case["command"], str(work)) == case["verdict"]


def _cpp_set(source, name):
    text = (_REPO / "cpp" / "src" / source).read_text(encoding="utf-8")
    found = re.search(
        rf"static const std::set<std::string> {name} = \{{(.*?)\}};", text, re.S
    )
    assert found, f"{name} not found in {source}"
    return set(re.findall(r'"([^"]+)"', found.group(1)))


def test_gaiacpp_checks_a_wildcard_for_the_same_readers():
    assert _cpp_set("workspace.cpp", "contentReaders") == set(
        shell_tools._CONTENT_READERS
    )


def test_gaiacpp_checks_the_tree_of_the_same_searchers():
    # rg too: the Python agent runs it with credential files excluded, gaiacpp can't.
    assert _cpp_set("workspace.cpp", "treeSearchers") == set(
        shell_tools._TREE_SEARCHERS
    ) | {"rg"}


def test_gaiacpp_marks_its_children_with_the_name_the_cli_checks():
    header = (_REPO / "cpp" / "include" / "gaia" / "security.h").read_text(
        encoding="utf-8"
    )
    assert f'kAgentChildEnvVar = "{AGENT_CHILD_ENV}"' in header
