# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Two different tools may not claim one name in an agent's tool set (#3506, #4776)."""

from itertools import permutations
from unittest.mock import patch

import pytest

from gaia.agents.base.tools import (
    _TOOL_REGISTRY,
    DuplicateToolError,
    tool,
    tool_build,
)


@pytest.fixture(autouse=True)
def _clean_registry():
    saved = dict(_TOOL_REGISTRY)
    _TOOL_REGISTRY.clear()
    yield
    _TOOL_REGISTRY.clear()
    _TOOL_REGISTRY.update(saved)


class _SearchMixin:
    def register_search(self):
        @tool
        def read_file(path: str) -> dict:
            """Read a file, capped."""
            return {"from": "search", "path": path}


class _IOMixin:
    def register_io(self, **kwargs):
        @tool(**kwargs)
        def read_file(path: str) -> dict:
            """Read a file."""
            return {"from": "io", "path": path}


def test_a_second_tool_with_a_taken_name_raises_naming_both():
    host = type("Host", (_SearchMixin, _IOMixin), {})()
    with tool_build():
        host.register_search()
        with pytest.raises(DuplicateToolError) as caught:
            host.register_io()

    message = str(caught.value)
    assert "'read_file'" in message
    assert "_SearchMixin.register_search.<locals>.read_file" in message
    assert "_IOMixin.register_io.<locals>.read_file" in message
    assert "test_tool_name_collisions.py:" in message
    assert "override=True" in message
    # The first tool keeps the name; nothing was replaced.
    assert _TOOL_REGISTRY["read_file"]["function"]("x")["from"] == "search"


def test_re_registering_the_same_tool_is_allowed():
    # Each registrar call makes a new closure, as an agent rebuild does.
    host = _SearchMixin()
    with tool_build():
        host.register_search()
        first = _TOOL_REGISTRY["read_file"]["function"]
        host.register_search()

    assert _TOOL_REGISTRY["read_file"]["function"] is not first


def test_override_replaces_explicitly():
    host = type("Host", (_SearchMixin, _IOMixin), {})()
    with tool_build():
        host.register_search()
        host.register_io(override=True)

    assert _TOOL_REGISTRY["read_file"]["function"]("x")["from"] == "io"


def test_override_must_be_a_bool():
    with pytest.raises(TypeError, match="override"):

        @tool(override="yes")
        def some_tool() -> dict:
            """A tool."""
            return {}


def test_a_new_agent_build_replaces_an_earlier_builds_tool():
    # The global registry is shared across agents in one process; a tool from
    # an earlier agent's build is not a collision in the next one.
    with tool_build():
        _SearchMixin().register_search()
    with tool_build():
        _IOMixin().register_io()

    assert _TOOL_REGISTRY["read_file"]["function"]("x")["from"] == "io"


def test_an_instance_registry_rejects_a_collision():
    destination = {}

    @tool(registry=destination)
    def lookup() -> dict:
        """First."""
        return {}

    with pytest.raises(DuplicateToolError, match="'lookup'"):

        @tool(registry=destination)
        def lookup() -> dict:  # noqa: F811
            """Second."""
            return {}


def test_an_agent_whose_tools_collide_fails_to_build():
    from gaia.agents.base.agent import Agent

    class _CollidingAgent(Agent, _SearchMixin, _IOMixin):
        def _get_system_prompt(self) -> str:
            return "test"

        def _register_tools(self) -> None:
            self.register_search()
            self.register_io()

    with pytest.raises(DuplicateToolError, match="'read_file'"):
        _CollidingAgent(skip_lemonade=True, silent_mode=True)


def test_search_keeps_its_result_fields_on_refusal_and_success(tmp_path):
    from gaia.agents.tools.file_tools import FileSearchToolsMixin
    from gaia.security import PathValidator

    host = FileSearchToolsMixin()
    host.path_validator = PathValidator(allowed_paths=[str(tmp_path)])
    with tool_build():
        host.register_file_search_tools()
    write = _TOOL_REGISTRY["write_file"]["function"]
    edit = _TOOL_REGISTRY["edit_file"]["function"]
    target = tmp_path / "existing.txt"
    target.write_text("unread")
    refused = edit(str(target), "unread", "changed")
    assert refused["error_type"] == "not_read"
    assert refused["operation"] == "edit_file"
    assert target.read_text() == "unread"
    assert write(str(tmp_path / ".env"), "blocked")["operation"] == "write_file"
    written = write(str(tmp_path / "new.txt"), "résumé\n")
    assert written["bytes_written"] == len("résumé\n".encode("utf-8"))
    assert written["line_count"] == 1


def test_file_search_does_not_reuse_an_earlier_agents_file_io_tools(tmp_path):
    from gaia.agents.tools.file_io_tools import FileIOToolsMixin
    from gaia.agents.tools.file_tools import FileSearchToolsMixin
    from gaia.security import PathValidator

    first = FileIOToolsMixin()
    first.working_directory = tmp_path / "first"
    first.path_validator = PathValidator(allowed_paths=[str(first.working_directory)])
    with tool_build():
        first.register_file_io_tools()

    second = FileSearchToolsMixin()
    second.working_directory = tmp_path / "second"
    second.working_directory.mkdir()
    second._path_validator = PathValidator(
        allowed_paths=[str(second.working_directory)]
    )
    with tool_build():
        second.register_file_search_tools()

    assert _TOOL_REGISTRY["read_file"]["function"].__module__.endswith(".file_tools")
    assert (
        _TOOL_REGISTRY["write_file"]["function"]("note.txt", "blue")["status"]
        == "success"
    )
    assert (
        _TOOL_REGISTRY["edit_file"]["function"]("note.txt", "blue", "sky")["status"]
        == "success"
    )
    assert (second.working_directory / "note.txt").read_text() == "sky"
    assert not (first.working_directory / "note.txt").exists()


@pytest.mark.parametrize(
    "order", [("search",), ("io",), ("search", "io"), ("io", "search")]
)
def test_file_changes_use_one_implementation_in_every_order(tmp_path, order):
    from gaia.agents.tools.file_io_tools import FileIOToolsMixin
    from gaia.agents.tools.file_tools import FileSearchToolsMixin
    from gaia.security import PathValidator

    host = type("Host", (FileIOToolsMixin, FileSearchToolsMixin), {})()
    host.path_validator = PathValidator(allowed_paths=[str(tmp_path)])
    project = tmp_path / "project"
    project.mkdir()
    with tool_build():
        for group in order:
            getattr(host, f"register_file_{group}_tools")()

    for name in ("write_file", "edit_file"):
        info = _TOOL_REGISTRY[name]
        assert info["function"].__module__ == "gaia.agents.tools.file_io_tools"
        assert "project_dir" in info["parameters"]
        assert info["atomic"] is ("io" not in order)
    if "io" in order:
        assert _TOOL_REGISTRY["read_file"]["function"].__module__.endswith(
            ".file_io_tools"
        )
    else:
        assert "write_python_file" not in _TOOL_REGISTRY

    args = {"file_path": "note.txt", "project_dir": str(project)}
    write = _TOOL_REGISTRY["write_file"]["function"]
    edit = _TOOL_REGISTRY["edit_file"]["function"]
    assert write(**args, content="blue")["status"] == "success"
    assert edit(**args, old_content="blue", new_content="sky")["status"] == "success"
    assert (project / "note.txt").read_text() == "sky"


@pytest.mark.parametrize(
    "order", list(permutations(["file_search", "file_io", "filesystem"]))
)
def test_composed_file_tools_keep_their_owners_in_every_order(order):
    from gaia.agents.tools.file_io_tools import FileIOToolsMixin
    from gaia.agents.tools.file_tools import FileSearchToolsMixin
    from gaia.agents.tools.filesystem_tools import FileSystemToolsMixin

    class Host(FileIOToolsMixin, FileSearchToolsMixin, FileSystemToolsMixin):
        pass

    host = Host()
    with tool_build():
        for group in order:
            getattr(host, f"register_{group}_tools")()

    for name in ("read_file", "write_file", "edit_file"):
        assert (
            _TOOL_REGISTRY[name]["function"].__module__ == FileIOToolsMixin.__module__
        )
    browse = _TOOL_REGISTRY["browse_directory"]
    assert browse["function"].__module__ == FileSearchToolsMixin.__module__
    assert "directory_path" in browse["parameters"]


@pytest.fixture
def split_agent():
    from gaia.agents.base.agent import Agent
    from gaia.agents.tools.file_io_tools import FileIOToolsMixin
    from gaia.agents.tools.file_tools import FileSearchToolsMixin
    from gaia.agents.tools.filesystem_tools import FileSystemToolsMixin
    from gaia.security import PathValidator

    class SplitAgent(
        Agent, FileIOToolsMixin, FileSearchToolsMixin, FileSystemToolsMixin
    ):
        def __init__(self, folder, early, late):
            folder.mkdir()
            self.working_directory = folder
            self.path_validator = PathValidator(allowed_paths=[str(folder)])
            self.early = early
            super().__init__(silent_mode=True, skip_lemonade=True)
            self._register_groups(late)

        def _get_system_prompt(self):
            return "files"

        def _register_groups(self, groups):
            for group in groups:
                getattr(self, f"register_{group}_tools")()

        def _register_tools(self):
            self._register_groups(self.early)

    with patch("gaia.agents.base.agent.AgentSDK"):
        yield SplitAgent


@pytest.mark.parametrize(
    "early,late",
    [
        (["file_io"], ["file_search"]),
        (["file_search"], ["file_io"]),
        (["file_search", "file_io"], ["filesystem"]),
        (["filesystem"], ["file_search", "file_io"]),
    ],
)
def test_registration_after_super_keeps_this_agents_file_tools(
    split_agent, tmp_path, early, late
):
    agent = split_agent(tmp_path / "project", early, late)
    registry = agent._tools_registry
    assert "start_line" in registry["read_file"]["parameters"]
    assert "directory_path" in registry["browse_directory"]["parameters"]
    assert registry["write_file"]["draft_argument"] == "content"
    assert registry["write_file"]["atomic"] is False
    assert registry["edit_file"]["atomic"] is False
    assert registry["write_file"]["draft_target"]({"file_path": "a.txt"}) == (
        tmp_path / "project" / "a.txt"
    )


@pytest.mark.parametrize("groups", [("file_search",), ("file_io", "file_search")])
def test_refresh_rebinds_file_tools_after_another_agent(split_agent, tmp_path, groups):
    first = split_agent(tmp_path / "first", groups, ())
    second = split_agent(tmp_path / "second", ("file_search",), ())

    # A cached chat re-registers outside the constructor before its new snapshot.
    first._register_tools()
    first._snapshot_tools()
    for agent, name in ((first, "first"), (second, "second")):
        registry = agent._tools_registry
        assert (
            registry["write_file"]["function"]("note.txt", "start")["status"]
            == "success"
        )
        assert (
            registry["edit_file"]["function"]("note.txt", "start", name)["status"]
            == "success"
        )
        assert (tmp_path / name / "note.txt").read_text() == name
        assert registry["read_file"]["function"]("note.txt")["content"] == name


def test_late_search_replaces_another_agents_snapshotted_closures(
    split_agent, tmp_path
):
    first = split_agent(tmp_path / "first", ["file_io"], [])
    second = split_agent(tmp_path / "second", [], ["file_search"])
    assert "start_line" not in second._tools_registry["read_file"]["parameters"]
    assert second._tools_registry["write_file"]["atomic"] is True
    for host, text in ((first, "first"), (second, "second")):
        write = host._tools_registry["write_file"]["function"]
        edit = host._tools_registry["edit_file"]["function"]
        assert write("note.txt", "blank")["status"] == "success"
        assert edit("note.txt", "blank", text)["status"] == "success"
        assert (tmp_path / text / "note.txt").read_text() == text


@pytest.mark.parametrize(
    "group,name",
    [
        ("file_io", "read_file"),
        ("file_io", "write_file"),
        ("file_io", "edit_file"),
        ("file_search", "read_file"),
        ("file_search", "write_file"),
        ("file_search", "edit_file"),
        ("file_search", "browse_directory"),
        ("filesystem", "read_file"),
        ("filesystem", "browse_directory"),
    ],
)
def test_file_tools_do_not_displace_unrelated_tools(group, name):
    from gaia.agents.tools.file_io_tools import FileIOToolsMixin
    from gaia.agents.tools.file_tools import FileSearchToolsMixin
    from gaia.agents.tools.filesystem_tools import FileSystemToolsMixin

    class Host(FileIOToolsMixin, FileSearchToolsMixin, FileSystemToolsMixin):
        pass

    host = Host()

    def unrelated() -> dict:
        """Unrelated tool."""
        return {}

    unrelated.__name__ = name
    with tool_build():
        tool(unrelated)
        with pytest.raises(DuplicateToolError, match=name):
            getattr(host, f"register_{group}_tools")()
    assert _TOOL_REGISTRY[name]["function"] is unrelated
