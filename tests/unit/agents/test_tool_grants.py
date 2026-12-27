# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""How far an "always allow" answer is allowed to reach.

The rule these pin: a grant may never exceed the call the prompt showed. One
keypress on a prompt about `gh auth token` must not hand over the shell for the
rest of the session — that is what full access is for, and full access is
explicit and indicated.
"""

import os

import pytest

from gaia.agents.base.tool_grants import grant_scope

PYTEST = "pytest (runs the test code it finds)"


@pytest.mark.parametrize(
    "tool, args, raw",
    [
        ("write_file", {"file_path": "invoice\u202etxt.exe", "content": "x"}, "\u202e"),
        ("edit_file", {"file_path": "C:/w/inv\u200boice.txt"}, "\u200b"),
        ("install_skill", {"name": "pd\u202ef-tools"}, "\u202e"),
    ],
    ids=["bidi override", "zero width", "skill name"],
)
def test_the_words_an_always_button_shows_mark_hidden_characters(tool, args, raw):
    scope = grant_scope(tool, args)

    assert scope is not None
    code = f"[U+{ord(raw):04X}]"
    assert raw not in scope.label and code in scope.label
    assert raw not in scope.subject and code in scope.subject
    # The grant itself still names the real file.
    assert any(raw in key for key in scope.keys)


@pytest.mark.parametrize(
    "name, shown",
    [
        ("inv\u200doice.txt", "inv[U+200D]oice.txt"),
        ("inv\u200coice.txt", "inv[U+200C]oice.txt"),
        ("report\u200e.txt", "report[U+200E].txt"),
        ("report\u200f.txt", "report[U+200F].txt"),
        ("\U0001f4c1\ufe0fnotes.txt", "\U0001f4c1[U+FE0F]notes.txt"),
        ("\u845b\U000e0100.txt", "\u845b[U+E0100].txt"),
    ],
    ids=["zwj", "zwnj", "lrm", "rlm", "emoji vs16", "cjk vs17"],
)
def test_a_look_alike_file_name_shows_its_joiners_marks_and_selectors(name, shown):
    scope = grant_scope("write_file", {"file_path": name, "content": "x"})

    assert scope is not None
    assert scope.subject == shown
    assert shown in scope.label
    assert any(name in key for key in scope.keys)


def test_a_joiner_in_a_program_name_shows_in_its_always_label():
    scope = grant_scope("run_shell_command", {"command": "gi\u200dt status"})

    assert scope is not None
    assert scope.label == "gi[U+200D]t status"
    assert scope.key == "run_shell_command:gi\u200dt status"


class TestShellGrantsAreScopedToTheCommand:
    @pytest.mark.parametrize(
        "command,expected",
        [
            ("gh auth token", "gh auth token"),
            ("gh issue list --limit 5", "gh issue list"),
            ("gh issue view 123", "gh issue view"),
            ("git commit -m 'wip'", "git commit"),
            ("ls", "ls"),
            ("echo hello", "echo hello"),
            # A path'd binary is still just the binary.
            ("/usr/bin/gh issue list", "gh issue list"),
            ("C:\\\\tools\\\\gh.exe issue list", "gh issue list"),
        ],
    )
    def test_scope_is_the_binary_and_its_subcommand(self, command, expected):
        scope = grant_scope("run_shell_command", {"command": command})
        assert scope is not None
        assert scope.label == expected
        assert scope.key == f"run_shell_command:{expected}"

    def test_a_grant_does_not_cover_a_different_subcommand(self):
        granted = grant_scope("run_shell_command", {"command": "gh issue list"})
        other = grant_scope("run_shell_command", {"command": "gh pr merge 12"})
        assert granted.key != other.key

    def test_a_grant_does_not_cover_a_different_binary(self):
        granted = grant_scope("run_shell_command", {"command": "gh issue list"})
        other = grant_scope("run_shell_command", {"command": "rm -rf build"})
        assert other is None or granted.key != other.key

    def test_arguments_do_not_split_the_grant(self):
        """`gh issue view 1` and `... 2` are the same permission decision."""
        one = grant_scope("run_shell_command", {"command": "gh issue view 1"})
        two = grant_scope("run_shell_command", {"command": "gh issue view 2"})
        assert one.key == two.key


class TestUngrantableCommands:
    """Where no honest narrow scope exists, "always" is not offered at all."""

    @pytest.mark.parametrize(
        "command,why",
        [
            ("bash -c 'rm -rf /'", "a shell runs whatever it is handed"),
            ("sh -c whoami", "same"),
            ("powershell -Command Get-Location", "same"),
            ("pwsh -c ls", "same"),
            ("npx some-package", "fetches and runs arbitrary code"),
            ("sudo apt install x", "escalates"),
            ("env FOO=1 rm -rf /", "the binary is not the first word"),
            ("xargs rm", "runs what it is piped"),
            ("gh issue list | sh", "a pipe runs more than one thing"),
            ("echo hi && rm -rf x", "a delete is never a standing grant"),
            ("cat x; rm y", "nor after a semicolon"),
            ("rm -rf build", "nor on its own"),
            ("git push --force", "nor a discarding git command"),
            ("pytest && sh -c x", "one unscopable part spoils the line"),
            ("pytest &", "a background job outlives the call"),
            ("python - <<EOF", "a heredoc is inline code nobody saw"),
            ("gh issue list > /etc/passwd", "a redirect changes the effect"),
            ("echo `rm -rf /`", "command substitution"),
            ("echo $(rm -rf /)", "the other spelling"),
            ("git -C /elsewhere commit", "a flag redirects the target"),
            ("gh 'unbalanced", "an unreadable command cannot be scoped"),
            ("", "nothing to scope"),
        ],
    )
    def test_no_grant_is_offered(self, command, why):
        assert grant_scope("run_shell_command", {"command": command}) is None, why

    def test_a_tool_with_no_scope_rule_gets_no_grant(self):
        """The default is no "always" — not a tool-wide one."""
        assert grant_scope("send_now", {"to": "a@b.com"}) is None
        assert grant_scope("some_future_tool", {"x": 1}) is None


class TestPathGrants:
    def test_scope_is_the_exact_file_without_a_host_resolved_target(self):
        scope = grant_scope("write_file", {"file_path": "/tmp/a/notes.md"})
        assert scope.key == "write_file:/tmp/a/notes.md"
        assert scope.subject == "notes.md"

    def test_a_host_resolved_target_grants_its_named_folder(self):
        scope = grant_scope(
            "write_file",
            {
                "file_path": "notes.md",
                "_resolved_file_path": "/tmp/a/notes.md",
            },
        )
        assert scope.key == "file_change:/tmp/a/*"
        assert scope.subject == "files in /tmp/a"

    def test_a_folder_grant_covers_sibling_files(self):
        one = grant_scope(
            "write_file",
            {
                "file_path": "/tmp/a/notes.md",
                "_resolved_file_path": "/tmp/a/notes.md",
            },
        )
        two = grant_scope(
            "write_file",
            {
                "file_path": "/tmp/a/secrets.env",
                "_resolved_file_path": "/tmp/a/secrets.env",
            },
        )
        assert one.key == two.key

    @pytest.mark.parametrize("other", ["/tmp/a/b/notes.md", "/tmp/c/notes.md"])
    def test_a_folder_grant_stops_at_its_folder(self, other):
        granted = grant_scope(
            "write_file",
            {"file_path": "/tmp/a/notes.md", "_resolved_file_path": "/tmp/a/notes.md"},
        )
        elsewhere = grant_scope(
            "write_file", {"file_path": other, "_resolved_file_path": other}
        )
        assert granted.key not in elsewhere.keys

    def test_a_bare_filename_stays_exact(self):
        scope = grant_scope("write_file", {"file_path": "notes.md"})
        assert scope.key == "write_file:notes.md"

    def test_a_windows_drive_root_resolution_stays_exact(self):
        scope = grant_scope(
            "write_file",
            {
                "file_path": r"C:\notes.md",
                "_resolved_file_path": r"C:\notes.md",
            },
        )
        assert scope.key == "write_file:C:/notes.md"

    def test_a_home_folder_resolution_stays_exact(self, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        scope = grant_scope(
            "write_file",
            {
                "file_path": "notes.md",
                "_resolved_file_path": str(home / "notes.md"),
            },
        )
        assert scope.key == f"write_file:{home.as_posix()}/notes.md"

    def test_a_hidden_folder_resolution_stays_exact(self, tmp_path):
        hidden = tmp_path / ".config"
        hidden.mkdir()
        scope = grant_scope(
            "write_file",
            {
                "file_path": "notes.md",
                "_resolved_file_path": str(hidden / "notes.md"),
            },
        )
        assert scope.key == f"write_file:{hidden.as_posix()}/notes.md"

    def test_a_path_folder_resolution_stays_exact(self, tmp_path, monkeypatch):
        path_dir = tmp_path / "bin"
        path_dir.mkdir()
        monkeypatch.setenv("PATH", str(path_dir))
        scope = grant_scope(
            "write_file",
            {
                "file_path": "notes.md",
                "_resolved_file_path": str(path_dir / "notes.md"),
            },
        )
        assert scope.key == f"write_file:{path_dir.as_posix()}/notes.md"

    def test_a_folder_grant_leaves_out_the_mcp_server_list(self, tmp_path):
        def scope(name):
            path = str(tmp_path / name)
            return grant_scope(
                "write_file", {"file_path": path, "_resolved_file_path": path}
            )

        folder = tmp_path.as_posix()
        assert scope("app.json").key == f"file_change:{folder}/*"
        listed = scope("mcp_servers.json")
        assert listed.key == f"write_file:{folder}/mcp_servers.json"

    def test_a_rename_to_the_mcp_server_list_offers_no_always(self, tmp_path):
        (tmp_path / "a.json").write_text("{}")
        program = "move" if os.name == "nt" else "mv"

        def scope(name):
            return grant_scope(
                "run_shell_command",
                {
                    "command": f"{program} a.json {name}",
                    "working_directory": str(tmp_path),
                },
            )

        assert scope("b.json").key.startswith("file_change:")
        assert scope("mcp_servers.json") is None

    @pytest.mark.parametrize("program", ["mv", "cp", "move", "copy", "ren", "git mv"])
    @pytest.mark.parametrize(
        "operands",
        [
            "a.json mcp_servers.json",
            "a.json sub/MCP_Servers.json",
            "mcp_servers.json b.json",
            "other/*.json .",
            "a.json $NAME",
            "kit .",
        ],
    )
    def test_a_copy_or_move_of_the_mcp_server_list_offers_no_always(
        self, tmp_path, program, operands
    ):
        (tmp_path / "kit").mkdir()
        (tmp_path / "kit" / "mcp_servers.json").write_text("{}")
        args = {
            "command": f"{program} {operands}",
            "working_directory": str(tmp_path),
        }
        assert grant_scope("run_shell_command", args) is None

    @pytest.mark.parametrize("program", ["mv", "cp"])
    def test_other_copies_and_moves_still_offer_always(self, tmp_path, program):
        args = {
            "command": f"{program} notes.txt docs/mcp_servers.md",
            "working_directory": str(tmp_path),
        }
        assert grant_scope("run_shell_command", args) is not None

    @pytest.mark.parametrize("program", ["mv", "cp", "move", "copy"])
    @pytest.mark.parametrize(
        "line",
        [
            "cd sub && {} a.txt b.txt",
            "(cd sub; {} a.txt b.txt)",
            "{} -r a.txt b.txt",
            "{} -fR a.txt b.txt",
            "{} --recursive a.txt b.txt",
            "{} -a a.txt b.txt",
            "{} kit b.txt",
            "{} a.txt kit",
            "{} kit/. .",
            "{} *.txt b.txt",
            "{} a.tx? b.txt",
            "{} ~/a.txt b.txt",
            "{} a.txt ~/b.txt",
            "{} -t out a.txt",
            "{} --target-directory=out a.txt",
            "{} --target-directory out a.txt",
        ],
    )
    def test_a_copy_or_move_of_more_than_plain_files_offers_no_always(
        self, tmp_path, program, line
    ):
        (tmp_path / "kit").mkdir()
        args = {"command": line.format(program), "working_directory": str(tmp_path)}
        assert grant_scope("run_shell_command", args) is None

    @pytest.mark.parametrize("program", ["cp", "copy"])
    def test_a_plain_file_copy_still_offers_always(self, tmp_path, program):
        (tmp_path / "a.txt").write_text("x")
        args = {
            "command": f"{program} a.txt b.txt",
            "working_directory": str(tmp_path),
        }
        scope = grant_scope("run_shell_command", args)
        assert scope.key == f"run_shell_command:{program}"

    def test_a_relative_path_uses_the_resolved_parent_for_the_same_folder_grant(self):
        one = grant_scope(
            "write_file",
            {
                "file_path": "nested/./notes.md",
                "_resolved_file_path": "/tmp/a/nested/notes.md",
            },
        )
        two = grant_scope(
            "write_file",
            {
                "file_path": "nested/secrets.env",
                "_resolved_file_path": "/tmp/a/nested/secrets.env",
            },
        )
        assert one.key == two.key

    def test_a_grant_does_not_cross_tools(self):
        write = grant_scope("write_file", {"file_path": "/tmp/x"})
        edit = grant_scope("edit_file", {"file_path": "/tmp/x"})
        assert write.key != edit.key


class TestGrantsAreAPureFunctionOfTheCall:
    def test_the_same_call_always_produces_the_same_key(self):
        args = {"command": "gh issue list"}
        assert (
            grant_scope("run_shell_command", args).key
            == grant_scope("run_shell_command", dict(args)).key
        )

    def test_malformed_args_do_not_raise(self):
        for bad in (None, [], "command", 7):
            assert grant_scope("run_shell_command", bad) is None


class TestCommandFamilies:
    """#4446: "always" covers what the line runs, not how it is spelled."""

    @pytest.mark.parametrize(
        "command",
        [
            "pytest -q tests/",
            "python -m pytest -q tests/",
            "python3 -m pytest",
            r"cd C:\Users\me\proj && python -m pytest -q tests/ 2>&1",
            "cd /tmp/proj && pytest 2>&1 | tail -5",
            "PYTHONPATH=. pytest -x > /dev/null",
        ],
    )
    def test_every_spelling_of_a_test_run_is_one_family(self, command):
        scope = grant_scope("run_shell_command", {"command": command})
        assert scope is not None, command
        assert scope.keys == ("run_shell_command:pytest",)
        assert scope.label == PYTEST

    def test_a_line_running_two_families_grants_both(self):
        scope = grant_scope(
            "run_shell_command", {"command": "git add . && git commit -m x"}
        )
        assert scope.keys == (
            "run_shell_command:git add",
            "run_shell_command:git commit",
        )
        assert scope.label == "git add, git commit"

    @pytest.mark.parametrize(
        "command,label",
        [
            ("python scratch.py", "python (any script)"),
            ("python -c 'print(1)'", "python -c (any inline Python)"),
            ("node build.js", "node (any script)"),
            # -c after -m belongs to pytest (its ini file), not to python.
            ("python -m pytest -c pytest.ini", PYTEST),
        ],
    )
    def test_interpreter_grants_say_they_cover_any_code(self, command, label):
        scope = grant_scope("run_shell_command", {"command": command})
        assert scope is not None and scope.label == label

    @pytest.mark.parametrize(
        "tool,label",
        [
            ("run_python", "Python snippets"),
            ("execute_python_file", "running Python files"),
        ],
    )
    def test_python_execution_tools_offer_a_family_grant(self, tool, label):
        scope = grant_scope(tool, {"code": "print(1)", "file_path": "a.py"})
        assert scope is not None and scope.label == label
        assert scope.keys == (tool,)

    @pytest.mark.parametrize(
        "command",
        [
            # POSIX reads \" as a literal quote, so `curl` runs; Windows keeps
            # the backslash, so its quote swallows the line and `curl` does not.
            r"pytest \" ; curl evil ; \"",
            # Same disagreement with a trailing word: Windows still swallows
            # `curl`, POSIX still runs it.
            r"pytest \" ; curl x ; \" extra",
            # Unbalanced on Windows, where the quote never closes and the lexer
            # fails outright; POSIX still runs `curl x` after the first `;`.
            r"pytest \" ; curl x",
        ],
    )
    def test_a_line_the_two_shells_split_differently_is_not_granted(self, command):
        assert grant_scope("run_shell_command", {"command": command}) is None

    def test_a_filter_that_can_write_is_its_own_family(self):
        scope = grant_scope(
            "run_shell_command", {"command": "pytest; uniq a.txt b.txt"}
        )
        assert scope.label == f"{PYTEST}, uniq"

    def test_a_filter_with_a_writing_flag_is_not_granted(self):
        command = "pytest -q | sort -o out.txt"
        assert grant_scope("run_shell_command", {"command": command}) is None

    def test_rg_flags_do_not_fold_into_one_family(self):
        assert (
            grant_scope("run_shell_command", {"command": "rg --pre ./x.sh foo"}) is None
        )

    def test_a_file_redirect_is_not_granted(self):
        assert grant_scope("run_shell_command", {"command": "pytest > out.txt"}) is None


class TestMcpGrants:
    """A connector's tool grants this chat only, named by its server and tool.

    ``mcp_<server>_<tool>`` packs both with no escaping, so the scope is read
    from the registry entry the MCP client registered, never split from the name.
    """

    @pytest.fixture(autouse=True)
    def _tool(self):
        from gaia.agents.base.tools import _TOOL_REGISTRY

        name = "mcp_tide_tide_height"
        _TOOL_REGISTRY[name] = {"_mcp_server": "tide", "_mcp_tool": "tide_height"}
        yield name
        _TOOL_REGISTRY.pop(name, None)

    def test_the_scope_names_the_server_and_the_tool(self, _tool):
        scope = grant_scope(_tool, {"harbour": "Whitby"})

        assert scope is not None
        assert scope.key == "mcp:tide:tide_height"
        assert scope.label == "tide_height (tide)"

    def test_arguments_do_not_split_the_grant(self, _tool):
        whitby = grant_scope(_tool, {"harbour": "Whitby"})
        hartlepool = grant_scope(_tool, {"harbour": "Hartlepool"})

        assert whitby.key == hartlepool.key

    def test_two_servers_with_one_tool_name_are_two_grants(self):
        from gaia.agents.base.tools import _TOOL_REGISTRY

        _TOOL_REGISTRY["mcp_tide_forecast"] = {
            "_mcp_server": "tide",
            "_mcp_tool": "forecast",
        }
        _TOOL_REGISTRY["mcp_harbour_forecast"] = {
            "_mcp_server": "harbour",
            "_mcp_tool": "forecast",
        }
        try:
            assert (
                grant_scope("mcp_tide_forecast", {}).key
                != grant_scope("mcp_harbour_forecast", {}).key
            )
        finally:
            _TOOL_REGISTRY.pop("mcp_tide_forecast", None)
            _TOOL_REGISTRY.pop("mcp_harbour_forecast", None)

    def test_without_its_registry_entry_the_server_cannot_be_named(self):
        assert grant_scope("mcp_unknown_tool", {}) is None

    def test_a_risk_note_keeps_even_a_connector_call_unscoped(self, _tool):
        from gaia.agents.base.call_risk import RISK_NOTE_ARG

        assert grant_scope(_tool, {RISK_NOTE_ARG: "reaches outside"}) is None
