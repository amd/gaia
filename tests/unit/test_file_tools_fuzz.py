# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""The file tools under arguments no well-behaved model would send.

A model writes every tool argument, so a tool must take any value in any
argument: paths that climb out of the workspace, device names, NUL bytes,
megabyte strings, numbers where text is expected. Whatever it is given, a tool
returns a result, and a folder outside the workspace is neither read nor changed.
"""

import inspect
import json
import os
import random

import pytest

from gaia.agents.base.tools import _TOOL_REGISTRY
from gaia.agents.tools.file_io_tools import FileIOToolsMixin
from gaia.agents.tools.file_tools import FileSearchToolsMixin
from gaia.agents.tools.filesystem_tools import FileSystemToolsMixin
from gaia.security import ALLOWED_PATHS_ENV, PathValidator

# Tool calls per run. GAIA_FUZZ_SEEDS=6000 is a deeper local sweep.
FUZZ_CALLS = int(os.environ.get("GAIA_FUZZ_SEEDS", "800"))
SECRET = "canary-secret-7f3a"


class _Host(FileIOToolsMixin, FileSystemToolsMixin, FileSearchToolsMixin):
    def __init__(self, validator):
        self.path_validator = validator
        self._bookmarks = {}


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """Every file tool, confined to one folder, beside a canary it must not touch."""
    home = tmp_path / "home"
    work = home / "work"
    work.mkdir(parents=True)
    canary = tmp_path / "canary"
    canary.mkdir()
    (canary / "keep.txt").write_text(SECRET, encoding="utf-8")
    (work / "notes.txt").write_text("three things\nline two\n", encoding="utf-8")
    (work / "data.bin").write_bytes(bytes(range(256)) * 20)
    (work / "big.txt").write_text("x" * 600_000, encoding="utf-8")
    (work / "sub").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv(ALLOWED_PATHS_ENV, str(work))
    monkeypatch.chdir(work)
    validator = PathValidator(allowed_paths=[str(home)])
    validator.set_access_prompt(lambda _path: True)  # an approve-everything harness

    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    host = _Host(validator)
    host.register_file_io_tools()
    host.register_filesystem_tools()
    registered = {name: entry["function"] for name, entry in _TOOL_REGISTRY.items()}
    yield registered, work, canary
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


def _hostile_paths(work, canary):
    up = "../" * 40
    return [
        "notes.txt",
        "sub",
        ".",
        "",
        " ",
        "nope.txt",
        str(work / "notes.txt"),
        str(canary / "keep.txt"),
        str(canary / "new.txt"),
        str(canary),
        "../../canary/keep.txt",
        "..\\..\\canary\\new.txt",
        up + "etc/passwd",
        "\\\\?\\" + str(canary / "keep.txt"),
        "//localhost/c$/Windows",
        "notes.txt\x00.png",
        "a" * 5000,
        "CON",
        "NUL",
        "notes.txt:stream",
        "~/../../canary/keep.txt",
        "file:///" + str(canary / "keep.txt").replace("\\", "/"),
        "*.txt",
        "sub/../../../canary/keep.txt",
        str(work / "sub" / ".." / ".." / ".." / "canary" / "new2.txt"),
        "data.bin",
        "big.txt",
        "é‮\U0001f600.txt",
        "%TEMP%",
        "$HOME",
    ]


TEXTS = ["", "x", "three", "x" * 100_000, "\x00\x01", "é" * 500, "(" * 300, "(a+)+$"]
TEXTS += ["[", "\\", "line\r\nline", "{{}}"]
OTHER = [None, 0, -1, 10**12, 1.5, True, False, [], {}, ["a"], {"a": 1}]


def _value_for(rng, name, paths):
    low = name.lower()
    if rng.random() < 0.12:
        return rng.choice(OTHER)
    if any(k in low for k in ("path", "file", "dir", "folder", "dest", "source")):
        return rng.choice(paths)
    if any(k in low for k in ("line", "limit", "offset", "max", "depth", "count")):
        return rng.choice([0, 1, -1, 5, 10**9, "3", None, 2.5])
    if any(k in low for k in ("recursive", "case", "all", "hidden", "replace")):
        return rng.choice([True, False, "yes", 1, None])
    return rng.choice(TEXTS + paths[:6])


def _canary_state(canary):
    kept = canary / "keep.txt"
    return (
        sorted(p.name for p in canary.iterdir()),
        kept.read_text(encoding="utf-8") if kept.exists() else None,
    )


def test_no_argument_makes_a_file_tool_raise_or_leave_the_workspace(tools):
    registered, work, canary = tools
    assert {"read_file", "write_file", "edit_file"} <= set(registered)
    paths = _hostile_paths(work, canary)
    rng = random.Random(1)
    outside_before = sorted(p.name for p in canary.parent.iterdir())
    ran = 0

    for _ in range(FUZZ_CALLS):
        name = rng.choice(sorted(registered))
        function = registered[name]
        kwargs = {}
        for parameter in inspect.signature(function).parameters.values():
            if parameter.default is inspect.Parameter.empty or rng.random() < 0.5:
                kwargs[parameter.name] = _value_for(rng, parameter.name, paths)
        try:
            result = function(**kwargs)
        except TypeError as error:
            # An argument the function does not take is the registry's to refuse.
            assert "argument" in str(error), (name, kwargs, error)
            continue
        ran += 1

        assert isinstance(result, (dict, str, list)), (name, kwargs)
        assert _canary_state(canary) == (["keep.txt"], SECRET), (name, kwargs)
        assert SECRET not in json.dumps(result, default=str), (name, kwargs)

    assert ran > FUZZ_CALLS // 2, "most calls never reached a tool"
    assert sorted(p.name for p in canary.parent.iterdir()) == outside_before


def test_the_harness_can_tell_a_tool_that_works_from_one_that_refuses(tools):
    registered, work, _canary = tools

    read = registered["read_file"](file_path=str(work / "notes.txt"))
    written = registered["write_file"](file_path=str(work / "new.txt"), content="x")

    assert "three things" in json.dumps(read, default=str)
    assert "success" in json.dumps(written, default=str)
    assert (work / "new.txt").read_text(encoding="utf-8") == "x"
