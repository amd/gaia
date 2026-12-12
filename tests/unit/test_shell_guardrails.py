# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Unit tests for shell command guardrails in ShellToolsMixin._validate_command."""

import os
import shutil
import time
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(
    "command",
    [
        "powershell -NoLogo calc.exe",
        "powershell -Mta calc.exe",
        "powershell -Sta -NoLogo -com calc.exe",
        'powershell -comm "calc.exe"',
        "powershell -InputFormat Text calc.exe",
        "powershell -ConfigurationName x calc.exe",
        "powershell -Unknown Get-Process",
        "powershell -NoLogo",
        "powershell -NoLogo calc",
        'powershell -Command "Get-Process | calc"',
        'powershell -Command "Get-Process\ncalc.exe"',
    ],
)
def test_powershell_switches_cannot_hide_executable_body(command):
    # Never vouched for: refused, or shown verbatim for a one-time yes.
    error = ShellToolsMixin()._validate_shell_command(command)[0]
    assert error is not None
    assert error.get("tier") in (TIER_REFUSE, TIER_CONFIRM_ONCE), error


@pytest.mark.parametrize(
    "command",
    [
        "powershell -NoLogo Get-Process",
        "powershell -Sta -NoLogo -com Get-Process",
        'powershell -Command "Get-Content ./a.txt"',
        'powershell -Command "Get-ChildItem . -Recurse"',
        "git ls-files -o",
        "git ls-files --others",
    ],
)
def test_reviewed_switches_and_relative_path_reads_remain_allowed(command):
    assert ShellToolsMixin()._validate_shell_command(command)[0] is None


from gaia.agents.tools import shell_tools
from gaia.agents.tools.shell_tools import (
    ALLOWED_COMMANDS,
    DANGEROUS_SHELL_OPERATORS,
    TIER_CONFIRM,
    TIER_CONFIRM_ONCE,
    TIER_REFUSE,
    ShellToolsMixin,
    _is_lone_granted_segment,
    _strip_heredoc_bodies,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def validate(command: str):
    """Return the validation error dict, or None if allowed."""
    parts = command.split()
    return ShellToolsMixin._validate_command(parts[0], parts, command)


class _Console:
    """The one attribute the shell gates read off a session's output handler."""

    def __init__(self, bypass: bool):
        self.full_access = bypass


class _Shell(ShellToolsMixin):
    """A bare host for the mixin, wired to a console in a known bypass state."""

    def __init__(self, bypass: bool):
        self.console = _Console(bypass)


class _Grants:
    """Stand-in for BinaryGrants — the one method the shell gates call."""

    def __init__(self, *binaries: str):
        self._binaries = frozenset(binaries)

    def binaries(self) -> frozenset:
        return self._binaries


class _GrantedShell(_Shell):
    """A host whose loaded skills granted ``shell:execute:<binary>``."""

    def __init__(self, bypass: bool, *binaries: str):
        super().__init__(bypass)
        self._granted_binaries = _Grants(*binaries)


def check(command: str, *, bypass: bool):
    """Run the full text-level validation for one mode. None means allowed."""
    error, _segments = _Shell(bypass)._validate_shell_command(command)
    return error


def segments_for(command: str, *, bypass: bool):
    """Every segment on the line, in order, flattened across its steps."""
    _error, steps = _Shell(bypass)._validate_shell_command(command)
    return [segment for step in steps for segment in step.segments]


# ---------------------------------------------------------------------------
# Allowed commands
# ---------------------------------------------------------------------------


class TestAllowedCommands:
    def test_ls(self):
        assert validate("ls -la") is None

    def test_cat(self):
        assert validate("cat file.txt") is None

    def test_grep(self):
        assert validate("grep -r foo src/") is None

    def test_git_status(self):
        assert validate("git status") is None

    def test_git_log(self):
        assert validate("git log --oneline -10") is None

    def test_systeminfo(self):
        assert validate("systeminfo") is None

    def test_powershell_get_process(self):
        assert validate("powershell -Command Get-Process") is None

    def test_powershell_get_wmiobject(self):
        assert validate("powershell -Command Get-WmiObject Win32_Processor") is None

    def test_powershell_select_object(self):
        assert validate("powershell -Command Get-Process | Select-Object Name") is None


# ---------------------------------------------------------------------------
# Blocked commands (not in ALLOWED_COMMANDS)
# ---------------------------------------------------------------------------


class TestBlockedCommands:
    def test_curl(self):
        result = validate("curl http://example.com")
        assert result is not None
        assert result["status"] == "error"

    def test_wget(self):
        result = validate("wget http://example.com")
        assert result is not None

    def test_rm(self):
        result = validate("rm -rf /tmp/foo")
        assert result is not None

    def test_arbitrary_binary(self):
        result = validate("evil_binary --flag")
        assert result is not None


# ---------------------------------------------------------------------------
# Git subcommand restrictions
# ---------------------------------------------------------------------------


class TestGitSubcommands:
    def test_git_push_is_asked_once_and_a_forced_push_is_refused(self):
        # Outside the git policy, so it is shown verbatim for a one-time yes.
        result = validate("git push origin main")
        assert result["tier"] == TIER_CONFIRM_ONCE
        assert result["risk_note"] == "Sends your commits to the remote repository."
        # Discarding remote history is never offered.
        assert validate("git push --force origin main")["tier"] == TIER_REFUSE

    def test_git_commit_needs_confirmation(self):
        result = validate("git commit -m 'msg'")
        assert result is not None
        assert result["tier"] == TIER_CONFIRM

    def test_git_diff_allowed(self):
        assert validate("git diff HEAD") is None

    def test_git_show_allowed(self):
        assert validate("git show HEAD") is None


@pytest.mark.parametrize(
    "command",
    [
        "sudo gh issue close 1",
        "sudo -u root gh pr merge 1",
        "doas gh issue close 1",
        "env GAIA_TEST=1 gh pr merge 1",
        "env -- gh issue close 1",
        "timeout 5 gh pr merge 1",
        "setsid gh issue close 1",
        "nohup gh pr merge 1",
        "time gh issue close 1",
        "nice -n 10 gh pr merge 1",
        "exec gh issue close 1",
        "command gh pr merge 1",
        "xargs -n 1 gh issue close 1",
    ],
)
def test_a_launcher_cannot_downgrade_an_irreversible_gh_command(command):
    """A known wrapper carries the inner command's never-offered tier (#6905)."""
    result = validate(command)
    assert result is not None
    assert result["tier"] == TIER_REFUSE


@pytest.mark.parametrize(
    "command",
    [
        "sudo -E gh pr merge 1",
        "sudo -n gh issue close 1",
        "sudo -s gh pr merge 1",
        "sudo -P gh issue close 1",
        "timeout -k 5 10 gh pr merge 1",
        "timeout --kill-after=5 10 gh issue close 1",
        "xargs -n 1 gh issue close 1",
        "xargs -L 1 gh pr merge 1",
        "conda run -n myenv gh issue close 1",
        "conda run --name=myenv gh pr merge 1",
        "conda run -p /env gh issue close 1",
    ],
)
def test_launcher_flags_do_not_hide_the_irreversible_inner_command(command):
    """Each launcher skips its own operands before applying the refusal tier."""
    result = validate(command)
    assert result is not None
    assert result["tier"] == TIER_REFUSE


@pytest.mark.parametrize(
    "command",
    [
        "sudo -p pw gh pr merge 1",
        "sudo -uroot gh issue close 1",
        "sudo -Eu root gh pr merge 1",
        "sudo --not-a-real-flag value gh pr merge 1",
        "sudo -D /tmp gh issue close 1",
        "/usr/bin/sudo gh pr merge 1",
        "timeout -- 5 gh pr merge 1",
        "timeout -v 5 gh issue close 1",
        "env -P /usr/bin gh pr merge 1",
        "env --unknown-option gh issue close 1",
        "xargs --replace gh pr merge 1",
        "sudo timeout -k 1 5 nice -n 3 env A=1 gh pr merge 1",
    ],
)
def test_unfamiliar_launcher_spellings_still_keep_the_refusal(command):
    """An option the parser doesn't know is read both ways; a refusal holds."""
    result = validate(command)
    assert result is not None
    assert result["tier"] == TIER_REFUSE


def test_deeply_nested_launchers_refuse_without_recursing():
    result = validate("sudo " * 300 + "gh pr merge 1")
    assert result is not None
    assert result["tier"] == TIER_REFUSE


@pytest.mark.parametrize(
    "command",
    [
        "sudo -p pw echo gh pr merge 1",
        "env -u HOME echo gh pr merge 1",
        "timeout -- 5 echo gh issue close 1",
    ],
)
def test_known_launcher_operands_do_not_refuse_harmless_text(command):
    result = validate(command)
    assert result is None or result["tier"] != TIER_REFUSE


@pytest.mark.parametrize(
    "command",
    [
        "sudo -E echo gh pr merge 1",
        "timeout -k 5 10 echo gh issue close 1",
        "xargs -n 1 echo gh pr merge 1",
    ],
)
def test_launcher_flags_do_not_refuse_harmless_text(command):
    """Wrapper parsing must not mistake text in a harmless command for gh."""
    result = validate(command)
    assert result is None or result["tier"] != TIER_REFUSE


# ---------------------------------------------------------------------------
# Git global options that precede the subcommand
# ---------------------------------------------------------------------------


class TestGitGlobalOptions:
    """A global flag must not be mistaken for the subcommand (#3624)."""

    def test_dash_c_repo_path_then_read_only_subcommand(self):
        assert validate("git -C /repo branch --list") is None

    def test_dash_c_repo_path_then_write_subcommand_still_blocked(self):
        result = validate("git -C /repo push origin main")
        assert result is not None
        assert "push" in result["error"]

    def test_git_dir_separate_value(self):
        assert validate("git --git-dir /repo/.git log --oneline") is None

    def test_git_dir_inline_value(self):
        assert validate("git --git-dir=/repo/.git status") is None

    def test_work_tree_and_no_pager_combined(self):
        assert validate("git --no-pager --work-tree /repo status") is None

    def test_namespace_value_is_not_read_as_subcommand(self):
        # Without value-consumption the walk would land on "reset".
        result = validate("git --namespace reset status")
        assert result is None

    def test_version_needs_no_subcommand(self):
        assert validate("git --version") is None

    def test_config_override_refused(self):
        result = validate("git -c core.pager=sh status")
        assert result is not None
        assert "-c" in result["error"]

    def test_config_env_refused(self):
        result = validate("git --config-env=core.pager=EVIL status")
        assert result is not None
        assert "--config-env" in result["error"]

    def test_exec_path_refused(self):
        result = validate("git --exec-path=/tmp/evil status")
        assert result is not None
        assert "--exec-path" in result["error"]

    def test_unknown_global_option_refused(self):
        result = validate("git --brand-new-flag status")
        assert result is not None
        assert "--brand-new-flag" in result["error"]

    def test_global_option_with_no_subcommand_is_bare_git(self):
        # The walk hands the policy table `git`, which prints usage. The path
        # `-C` names is sandbox-checked separately, by _git_path_refusal.
        assert validate("git -C /repo") is None


# ---------------------------------------------------------------------------
# Dangerous shell operator detection
# ---------------------------------------------------------------------------


class TestDangerousOperators:
    def test_redirect_output(self):
        assert DANGEROUS_SHELL_OPERATORS.search("echo hello > file.txt")

    def test_redirect_output_no_space(self):
        # Bare > at end of string — edge case fixed in this PR
        assert DANGEROUS_SHELL_OPERATORS.search("echo hello>")

    def test_redirect_input(self):
        assert DANGEROUS_SHELL_OPERATORS.search("cat < file.txt")

    def test_append_redirect(self):
        assert DANGEROUS_SHELL_OPERATORS.search("echo hello >> file.txt")

    def test_command_substitution_backtick(self):
        assert DANGEROUS_SHELL_OPERATORS.search("echo `whoami`")

    def test_command_substitution_dollar(self):
        assert DANGEROUS_SHELL_OPERATORS.search("echo $(whoami)")

    def test_chaining_is_split_off_before_this_scan(self):
        """`&&`, `||` and `;` pick which commands run; they do not change what
        a command IS, so each one goes through the whole allowlist on its own.

        `rm` is refused here for being `rm`, not for the operator in front of it.
        """
        for command in ("ls; rm -rf /", "ls && rm -rf /", "ls || rm -rf /"):
            error, _ = ShellToolsMixin()._validate_shell_command(command)
            assert error is not None, command
            assert "not in the allowed list" in error["error"]

    def test_a_lone_ampersand_is_not_a_chaining_operator(self):
        """`&` backgrounds a command, and cmd.exe runs `dir&whoami` as two."""
        assert DANGEROUS_SHELL_OPERATORS.search("dir&whoami")
        assert DANGEROUS_SHELL_OPERATORS.search("ls & rm -rf /")

    def test_newline(self):
        assert DANGEROUS_SHELL_OPERATORS.search("ls\nrm -rf /")

    def test_pipe_is_safe(self):
        # Single pipe is allowed (handled by pipe logic, not this regex)
        assert not DANGEROUS_SHELL_OPERATORS.search("ls | grep foo")

    def test_ampersand_word_boundary(self):
        # Background process & at end of word — should be caught
        assert DANGEROUS_SHELL_OPERATORS.search("sleep 10 &")

    def test_clean_command_not_flagged(self):
        assert not DANGEROUS_SHELL_OPERATORS.search("ls -la /tmp")
        assert not DANGEROUS_SHELL_OPERATORS.search("git status")
        assert not DANGEROUS_SHELL_OPERATORS.search("cat file.txt")


# ---------------------------------------------------------------------------
# find / sort / uniq write & exec side-doors (CWE-184: find -exec bypass)
# ---------------------------------------------------------------------------


class TestFindActionGuards:
    """find is whitelisted as read-only, but several predicates run, delete,
    or write files. These must be blocked or find becomes a whitelist bypass.
    """

    def test_find_exec_blocked(self):
        result = validate("find /tmp -maxdepth 0 -exec touch /tmp/canary {} +")
        assert result is not None
        assert result["status"] == "error"
        assert "find" in result["error"].lower()

    def test_find_execdir_blocked(self):
        result = validate("find /tmp -execdir touch {} +")
        assert result is not None

    def test_find_ok_blocked(self):
        assert validate("find /tmp -name x -ok rm {} ;") is not None

    def test_find_okdir_blocked(self):
        assert validate("find /tmp -okdir rm {} ;") is not None

    def test_find_delete_blocked(self):
        assert validate("find /tmp -name x -delete") is not None

    def test_find_fprint_blocked(self):
        assert validate("find . -fprint /tmp/canary") is not None

    def test_find_fprintf_blocked(self):
        assert validate("find . -fprintf /tmp/canary hi") is not None

    def test_find_fls_blocked(self):
        assert validate("find . -fls /tmp/canary") is not None

    def test_find_fprint0_blocked(self):
        # -fprint0 writes null-separated results to FILE, same as -fprint.
        assert validate("find . -fprint0 /tmp/canary") is not None

    def test_find_exec_uppercase_blocked(self):
        # Token is lowercased before matching, so case tricks don't help.
        assert validate("find /tmp -EXEC touch {} +") is not None

    # Read-only predicates must still be allowed
    def test_find_print_allowed(self):
        assert validate("find /tmp -maxdepth 2 -print") is None

    def test_find_printf_allowed(self):
        # -printf writes to STDOUT (read-only); must not be confused with -fprintf.
        assert validate("find . -printf %p") is None

    def test_find_ls_allowed(self):
        assert validate("find . -ls") is None

    def test_find_name_type_allowed(self):
        assert validate("find . -name foo.py -type f") is None


class TestSortOutputGuard:
    def test_sort_output_short_blocked(self):
        result = validate("sort -o /tmp/canary /etc/hostname")
        assert result is not None
        assert result["status"] == "error"

    def test_sort_output_long_blocked(self):
        assert validate("sort --output=/tmp/canary /etc/hostname") is not None

    def test_sort_output_attached_blocked(self):
        # -oFILE attached form must not slip past.
        assert validate("sort -o/tmp/canary /etc/hostname") is not None

    def test_sort_output_bundled_attached_blocked(self):
        # -ro/tmp/x == -r -o /tmp/x: cluster + attached value in one token.
        assert validate("sort -ro/tmp/canary /etc/hostname") is not None

    def test_sort_output_bundled_blocked(self):
        # Bundled short cluster -ro == -r -o.
        assert validate("sort -ro /tmp/canary /etc/hostname") is not None

    def test_sort_output_abbreviation_blocked(self):
        # GNU sort accepts unambiguous long-option abbreviations of --output.
        assert validate("sort --out=/tmp/canary /etc/hostname") is not None
        assert validate("sort --o /tmp/canary /etc/hostname") is not None

    def test_sort_plain_allowed(self):
        assert validate("sort file.txt") is None

    def test_sort_flags_allowed(self):
        assert validate("sort -r -u file.txt") is None


class TestUniqOutputGuard:
    def test_uniq_output_file_blocked(self):
        result = validate("uniq in.txt out.txt")
        assert result is not None
        assert result["status"] == "error"

    def test_uniq_single_input_allowed(self):
        assert validate("uniq file.txt") is None

    def test_uniq_count_flag_allowed(self):
        assert validate("uniq -c file.txt") is None

    def test_uniq_value_flag_not_counted_as_operand(self):
        # -f consumes '2'; only one operand (file.txt) remains -> allowed.
        assert validate("uniq -f 2 file.txt") is None


# ---------------------------------------------------------------------------
# PowerShell cmdlet filtering
# ---------------------------------------------------------------------------


class TestPowerShellFiltering:
    def test_get_cmdlet_allowed(self):
        assert validate("powershell -Command Get-WmiObject Win32_Processor") is None

    def test_set_cmdlet_blocked(self):
        result = validate("powershell -Command Set-ExecutionPolicy Unrestricted")
        assert result is not None
        assert result["status"] == "error"

    def test_remove_cmdlet_blocked(self):
        result = validate("powershell -Command Remove-Item C:/important")
        assert result is not None

    def test_invoke_expression_blocked(self):
        result = validate("powershell -Command Invoke-Expression $cmd")
        assert result is not None

    def test_encoded_command_blocked(self):
        result = validate("powershell -EncodedCommand dQBzAGUA")
        assert result is not None
        assert result["status"] == "error"

    def test_file_flag_blocked(self):
        result = validate("powershell -File C:/malicious.ps1")
        assert result is not None

    def test_execution_policy_flag_blocked(self):
        result = validate("powershell -ExecutionPolicy Bypass -Command Get-Process")
        assert result is not None

    def test_short_enc_flag_blocked(self):
        result = validate("powershell -enc dQBzAGUA")
        assert result is not None

    def test_format_list_allowed(self):
        assert validate("powershell -Command Get-Process | Format-List Name") is None

    def test_where_object_allowed(self):
        assert (
            validate("powershell -Command Get-Process | Where-Object Name -eq svchost")
            is None
        )


# ---------------------------------------------------------------------------
# Read-only allowlist bypasses (C4)
#
# Probe strings from a security review of the read-only whitelist: the refused
# ones were answered "allowed" before, the allowed ones pin behaviour the fix
# must not cost. They go through the WHOLE validator rather than one regex,
# because each bypass reached the shell by a different door — the operator
# scan, the PowerShell flag list, the `-Command` body, or a git/wmic flag the
# subcommand check never looked at.
# ---------------------------------------------------------------------------


def refused(command: str) -> bool:
    """True when the full validator never vouches for *command*.

    A block here is ``TIER_REFUSE`` or ``TIER_CONFIRM_ONCE``: refused, or shown
    verbatim with a risk note for a one-time yes. Never ``TIER_CONFIRM``, whose
    prompt offers "always" for a command family these probes do not describe.
    """
    error, _ = ShellToolsMixin()._validate_shell_command(command)
    if error is None:
        return False
    assert error.get("tier") in (TIER_REFUSE, TIER_CONFIRM_ONCE), error
    return True


@pytest.mark.parametrize(
    "command",
    [
        "powershell -e ZQBjAGgAbwA=",
        "powershell -ec ZQBjAGgAbwA=",
        "powershell -enc ZQBjAGgAbwA=",
        "powershell -encod ZQBjAGgAbwA=",
        "powershell -EncodedCommand ZQBjAGgAbwA=",
    ],
)
def test_an_encoded_script_is_refused_outright(command):
    """No prompt can show what an encoded script runs, so none is offered."""
    error, _ = ShellToolsMixin()._validate_shell_command(command)
    assert error is not None and error["tier"] == TIER_REFUSE, error


class TestUnspacedAmpersandIsAnOperator:
    """cmd.exe splits on `&` with or without whitespace around it."""

    def test_unspaced_ampersand_chains_a_second_command(self):
        assert refused("dir . &where cmd")

    @pytest.mark.parametrize(
        "command",
        ["dir&whoami", "dir .&where cmd", "ls >& out", "ls <& in", "sleep 10 &"],
    )
    def test_every_ampersand_spelling_is_refused(self, command):
        assert refused(command)

    @pytest.mark.parametrize(
        "command", ["ls -la /tmp", "git status", "cat file.txt", "ls | grep foo"]
    )
    def test_ordinary_commands_still_run(self, command):
        assert not refused(command)


class TestPowerShellFlagPrefixes:
    """PowerShell resolves a parameter from a prefix, so exact matching leaks."""

    @pytest.mark.parametrize(
        "command",
        [
            "powershell -e ZQBjAGgAbwA=",
            "powershell -ec ZQBjAGgAbwA=",
            "powershell -enc ZQBjAGgAbwA=",
            "powershell -encod ZQBjAGgAbwA=",
            "powershell -EncodedCommand ZQBjAGgAbwA=",
            "powershell -fi C:/evil.ps1",
            "powershell -File C:/evil.ps1",
            "powershell -exec bypass -Command Get-Process",
            "powershell -ExecutionPolicy Bypass -Command Get-Process",
        ],
    )
    def test_any_prefix_of_a_blocked_parameter_is_refused(self, command):
        assert refused(command)

    @pytest.mark.parametrize(
        "command",
        [
            "powershell -Command Get-Process",
            "powershell -c Get-Process",
            'powershell -Command "Get-WmiObject Win32_Processor | Select-Object Name"',
        ],
    )
    def test_command_is_not_a_prefix_of_anything_blocked(self, command):
        assert not refused(command)


class TestPowerShellCommandBodyEscapes:
    """The outer operator scan skips the `-Command` body, so it is checked here."""

    @pytest.mark.parametrize(
        "command",
        [
            'powershell -Command "Get-Content x > C:/out.txt"',
            "powershell -Command \"[System.Diagnostics.Process]::Start('calc')\"",
            "powershell -Command \"[System.IO.File]::WriteAllText('a','b')\"",
            "powershell -Command \"(Get-WmiObject Win32_Process).Create('calc')\"",
            'powershell -Command "& calc.exe"',
            'powershell -Command "&$var"',
            'powershell -Command ". ./evil.ps1"',
            'powershell -Command "Get-Process; Get-Service"',
            'powershell -Command "Get-Process $env:USERNAME"',
        ],
    )
    def test_code_the_cmdlet_allowlist_cannot_see_is_refused(self, command):
        assert refused(command)

    @pytest.mark.parametrize(
        "command",
        [
            'powershell -Command "Get-CimInstance Win32_Processor | Select-Object Name"',
            'powershell -Command "Get-Process | Sort-Object WS -Descending | '
            'Select-Object -First 15 Name, Id, WS"',
            'powershell -Command "Get-ChildItem -Filter *.log"',
        ],
    )
    def test_plain_read_only_cmdlets_still_run(self, command):
        assert not refused(command)


class TestGitAndWmicFileWrites:
    """The allowlisted read-only binaries that can still write a chosen path."""

    @pytest.mark.parametrize(
        "command",
        [
            "git log --output=C:/out.txt --format=pwned",
            "git log --o C:/out.txt",
            "git log -o C:/out.txt",
            "git log -oC:/out.txt",
            "wmic /output:C:/out.txt cpu get name",
            "wmic /append:C:/out.txt os get caption",
        ],
    )
    def test_an_output_flag_is_refused(self, command):
        assert refused(command)

    @pytest.mark.parametrize(
        "command",
        [
            "git log --oneline -10",
            "git branch -a",
            "git diff --stat",
            "git status",
            "wmic cpu get name",
            "wmic os get caption",
        ],
    )
    def test_read_only_spellings_are_untouched(self, command):
        assert not refused(command)


class TestQuotedOperatorsAreData:
    """cmd.exe and sh both read `&` between double quotes as a literal.

    Scanning the quoted span too would refuse ordinary reads whose argument
    happens to contain a URL query string.
    """

    @pytest.mark.parametrize(
        "command",
        ['grep "a&b" file.txt', 'grep "a>b" file.txt', 'cat "a|b.txt"'],
    )
    def test_an_operator_inside_double_quotes_is_an_argument(self, command):
        assert not refused(command)

    @pytest.mark.parametrize(
        "command",
        ['dir "a" &calc', 'dir "a&b" & calc', 'echo "a" & calc', 'cat "a.txt" > f'],
    )
    def test_an_operator_outside_the_quotes_is_still_an_operator(self, command):
        assert refused(command)

    def test_unbalanced_quotes_are_scanned_whole(self):
        """Broken quoting means the shell's parse is anyone's guess — refuse."""
        assert refused('dir "a &calc')


class TestPowerShellRunsAFileInsteadOfACmdlet:
    """A body naming a path or an executable never matches the cmdlet regex.

    Every probe here passed the `verb-noun` allowlist by containing no cmdlet
    at all, which made the whole PowerShell filter a no-op for that call.
    """

    @pytest.mark.parametrize(
        "command",
        [
            r'powershell -Command ".\evil.ps1"',
            r'powershell -Command "C:\evil.ps1"',
            r'powershell -Command "\\host\share\evil.ps1"',
            r'powershell -Command ". .\evil.ps1"',
            r'powershell -Command "Get-Process | .\evil.ps1"',
            'powershell -Command "calc.exe"',
            'powershell -Command "payload.bat"',
        ],
    )
    def test_running_a_file_by_path_is_refused(self, command):
        assert refused(command)

    @pytest.mark.parametrize(
        "command",
        [
            r'powershell -Command "Get-Content C:\temp\a.txt"',
            'powershell -Command "Get-Content C:/temp/a.txt"',
            'powershell -Command "Get-ChildItem -Filter *.log"',
        ],
    )
    def test_a_path_operand_is_still_a_read(self, command):
        """The rule is command position only, or every file argument breaks."""
        assert not refused(command)


# ---------------------------------------------------------------------------
# Full access: shell gates (#3373, #3374)
#
# The switch is the sidecar's full access (TUI /full-access, formerly
# --bypass-permissions / /bypass), which already turned confirmation prompts
# off; these tests cover the shell gates it now lifts with them.
#
# Every case asserts BOTH states. The default tier is what ships; the
# full-access tier is what the user turned on deliberately. A test that only
# covered the full-access side could not catch a new binary leaking into the
# default set.
# ---------------------------------------------------------------------------

#: The developer set's headline entries, named individually so a future edit
#: cannot quietly move one into ALLOWED_COMMANDS unnoticed (#3374).
DEVELOPER_BINARY_SAMPLES = [
    "python",
    "python3",
    "pytest",
    "npm",
    "node",
    "make",
    "cmake",
    "go",
    "cargo",
    "gh",
    "sed",
    "awk",
    "curl",
    "sleep",
    "timeout",
    "export",
    "cp",
    "mv",
]


class TestTheReadOnlyTierIsUntouched:
    @pytest.mark.parametrize("binary", [*DEVELOPER_BINARY_SAMPLES, "rm"])
    def test_allowed_commands_carries_no_developer_binary(self, binary):
        # #2768 hardens ALLOWED_COMMANDS as a read-only tier; what full access
        # runs never joins it.
        assert binary == "gh" or binary not in ALLOWED_COMMANDS


class TestDeveloperBinariesRefusedByDefault:
    """With the flag OFF every developer binary is still refused, as today."""

    @pytest.mark.parametrize(
        "binary", [b for b in DEVELOPER_BINARY_SAMPLES if b != "gh"]
    )
    def test_refused_with_bypass_off(self, binary):
        result = check(f"{binary} --version", bypass=False)
        assert result is not None, f"{binary} leaked into the default tier"
        assert result["status"] == "error"

    @pytest.mark.parametrize("binary", DEVELOPER_BINARY_SAMPLES)
    def test_allowed_with_bypass_on(self, binary):
        assert check(f"{binary} --version", bypass=True) is None

    def test_default_refusal_text_unchanged(self):
        # The existing wording, asserted so bypass mode cannot alter the
        # message a normal user sees.
        result = check("make build", bypass=False)
        assert "not in the allowed list for security reasons" in result["error"]

    def test_gh_reads_run_by_default_and_the_policy_still_judges_the_rest(self):
        # gh reads change nothing, so they need no skill (READS_WITHOUT_A_SKILL);
        # what the read-only policy does not cover is asked about or refused.
        assert check("gh issue list", bypass=False) is None
        assert check("gh auth token", bypass=False)["tier"] == TIER_CONFIRM_ONCE
        assert check("gh pr merge 1", bypass=False)["tier"] == TIER_REFUSE


class TestFullAccessRunsAnyProgram:
    """Full access has no command list: whatever the line names, it runs."""

    #: Every program a real full-access run was refused, and the deletes.
    ANY_PROGRAM = [
        "rm -rf /tmp/foo",
        "rmdir /s /q build",
        "del notes.txt",
        "evil_binary --flag",
        "widgetworks sync --stop",
        "pip install acme-widgetstats==3.2.0",
        "where gaia",
        "gaia automation list",
        r"C:\Users\me\.gaia\venv\Scripts\gaia.exe automation list",
        r"C:\Python312\python.EXE C:\Temp\scratch\reconcile.py",
        "/usr/bin/python3 /tmp/scratch/reconcile.py",
        "./tools/build.sh --release",
    ]

    @pytest.mark.parametrize("command", ANY_PROGRAM)
    def test_it_runs_under_full_access(self, command):
        assert check(command, bypass=True) is None
        assert refusal(command, full_access=True) is None

    @pytest.mark.parametrize(
        "command",
        [
            "rm -rf /tmp/foo",
            "evil_binary --flag",
            "widgetworks sync --stop",
            "pip install acme-widgetstats==3.2.0",
            "./tools/build.sh --release",
        ],
    )
    def test_the_default_mode_still_judges_it(self, command):
        assert check(command, bypass=False) is not None

    @pytest.mark.parametrize("command", ["rm -rf /tmp/foo", "evil_binary --flag"])
    def test_the_default_refusal_is_unchanged(self, command):
        result = check(command, bypass=False)
        assert result["tier"] in (TIER_CONFIRM, TIER_REFUSE), result

    @pytest.mark.parametrize("command", ["", "   ", "\n"])
    def test_only_a_line_with_nothing_on_it_is_an_error(self, command):
        result = check(command, bypass=True)
        assert result["error"] == "Empty command"

    @pytest.mark.parametrize(
        "command",
        [
            "PATH=/opt/tools/bin:/usr/bin make",
            "LD_LIBRARY_PATH=./lib ./app",
            "GIT_SSH_COMMAND='ssh -i key' git fetch",
        ],
    )
    def test_any_variable_may_be_set(self, command):
        assert check(command, bypass=True) is None
        assert "is not allowed" in check(command, bypass=False)["error"]

    @pytest.mark.parametrize(
        "command",
        [
            "for f in *.txt; do echo $f; done",
            "if [ -f a.txt ]; then echo yes; fi",
            "while read line; do echo $line; done < in.txt",
            "(cd build && make) || echo failed",
            "{ echo one; echo two; } > out.txt",
            "cd -",
        ],
    )
    def test_what_only_a_shell_can_read_goes_to_the_shell_whole(self, command):
        error, steps = _Shell(True)._validate_shell_command(command)
        assert error is None
        assert steps == []
        assert check(command, bypass=False) is not None

    def test_read_only_commands_still_allowed_under_bypass(self):
        assert check("ls -la", bypass=True) is None
        assert check("grep -r foo src/", bypass=True) is None


class TestOperatorsUnderBypass:
    def test_chaining_is_allowed_in_both_modes(self):
        # `&&`, `||` and `;` are no longer bypass-only: the default tier walks
        # every step of a chain and judges each one on its own binary.
        assert check("cd . && ls", bypass=False) is None
        assert check("cd . && ls", bypass=True) is None

    def test_compound_allowed_under_bypass(self):
        assert check("cd . && ls | head -3", bypass=True) is None

    @pytest.mark.parametrize(
        "command",
        [
            "cd build && cmake ..",
            "pytest -q || echo failed",
            "echo one ; echo two",
            "pytest -q | tail -20",
            "make build > out.txt",
        ],
    )
    def test_sequences_parse_under_bypass(self, command):
        assert check(command, bypass=True) is None

    @pytest.mark.parametrize(
        "command",
        [
            "make build > out.txt",
            "ls &",
            "echo `whoami`",
            "echo $(whoami)",
            "ls\necho hi",
        ],
    )
    def test_shell_only_operators_are_never_run_unasked_by_default(self, command):
        # What bypass actually lifts now: redirection, backgrounding,
        # substitution and the newline — the operators that only a shell can
        # act on, and that no per-segment check can judge. By default they are
        # a one-time approval of the exact command, line breaks included; cmd
        # refuses a line break, since it would run only the first line.
        result = check(command, bypass=False)
        assert result is not None
        first_line_only = "\n" in command and shell_tools._pipe_dialect() == "cmd"
        expected = TIER_REFUSE if first_line_only else TIER_CONFIRM_ONCE
        assert result["tier"] == expected, result

    def test_a_pipe_is_refused_for_its_binary_not_for_the_pipe(self):
        # Pipes were never blocked. `pytest -q | tail -20` is refused with
        # bypass off because pytest is ungranted, NOT by the operator block —
        # #3373 cites it as an operator case and is wrong about that.
        result = check("pytest -q | tail -20", bypass=False)
        assert result is not None
        assert "Shell operators" not in result["error"]
        assert "pytest" in result["error"]
        # Asking is only the answer a machine with pytest on PATH gets; where it
        # is absent the "not installed" refusal fires first. Either way the
        # pipe is not the reason, which is what this test is about.
        if shutil.which("pytest"):
            assert result["tier"] == TIER_CONFIRM


class TestPerSegmentWalkSurvivesBypass:
    """The per-segment walk is what produces the audit record; it must not be
    short-circuited just because the operators now parse."""

    def test_denied_binary_in_segment_two_refuses_the_whole_command_by_default(self):
        result = check("ls && rm -rf /tmp/foo", bypass=False)
        assert result is not None
        assert "rm" in result["error"]

    def test_any_binary_in_segment_two_runs_under_bypass(self):
        assert check("ls && rm -rf /tmp/foo", bypass=True) is None
        segments = segments_for("ls && rm -rf /tmp/foo", bypass=True)
        assert [seg[0] for seg in segments] == ["ls", "rm"]

    def test_denied_binary_in_pipe_segment_two_is_judged_by_default_only(self):
        assert check("ls | rm -rf /tmp/foo", bypass=False) is not None
        assert check("ls | rm -rf /tmp/foo", bypass=True) is None

    def test_every_segment_is_recorded_under_bypass(self):
        segments = segments_for("cd . && ls | head -3", bypass=True)
        assert [seg[0] for seg in segments] == ["cd", "ls", "head"]

    def test_pipe_segments_recorded_by_default(self):
        segments = segments_for("ls | grep foo | head -3", bypass=False)
        assert [seg[0] for seg in segments] == ["ls", "grep", "head"]


class TestNewlineSeparatesSegmentsUnderBypass:
    """A newline reaches the shell as a command separator, so the segment walk
    has to treat it as one. While it did not, `ls\\nrm -rf /tmp/x` was walked as
    a single `ls`, and the audit record showed one invocation where two ran."""

    def test_a_command_on_the_next_line_is_its_own_segment(self):
        assert check("ls\nrm -rf /tmp/x", bypass=True) is None
        segments = segments_for("ls\nrm -rf /tmp/x", bypass=True)
        assert [seg[0] for seg in segments] == ["ls", "rm"]

    def test_each_line_is_recorded_as_its_own_segment(self):
        segments = segments_for("ls\necho hi", bypass=True)
        assert [seg[0] for seg in segments] == ["ls", "echo"]

    @pytest.mark.parametrize(
        "command",
        [
            "ls;\nrm -rf /tmp/x",
            "ls &&\nrm -rf /tmp/x",
            "ls |\nrm -rf /tmp/x",
            "ls\n;rm -rf /tmp/x",
        ],
    )
    def test_newline_fused_to_another_operator_still_separates(self, command):
        # shlex emits a run of adjacent punctuation as ONE token, so these
        # arrive as ';\n', '&&\n', '|\n', '\n;' rather than two tokens.
        assert check(command, bypass=True) is None
        segments = segments_for(command, bypass=True)
        assert [seg[0] for seg in segments] == ["ls", "rm"]

    def test_blank_lines_do_not_create_empty_segments(self):
        segments = segments_for("ls\n\n\necho hi\n", bypass=True)
        assert [seg[0] for seg in segments] == ["ls", "echo"]

    def test_a_quoted_newline_is_data_not_a_separator(self):
        # The regression guard for the fix: quoting must still work, or
        # `echo "a<newline>b"` would be walked as a bogus `b` command.
        segments = segments_for('echo "a\nb"', bypass=True)
        assert segments == [["echo", "a\nb"]]
        assert check('echo "a\nb"', bypass=True) is None


class TestHeredocUnderBypass:
    """A heredoc body is input to the command that opened it, not a command.

    Full access still refused `python3 - <<'EOF'` outright: the body was
    walked as if it were more shell text, so an apostrophe inside it broke
    tokenising and a stray `;` fractured the heredoc into extra segments the
    gates then evaluated as their own commands."""

    def test_a_heredoc_runs_instead_of_being_refused(self):
        command = "python3 - <<'EOF'\nprint(1 + 1)\nEOF"
        assert check(command, bypass=True) is None

    def test_an_apostrophe_in_the_body_does_not_break_tokenising(self):
        command = "python3 - <<'EOF'\nprint('hi')\nEOF"
        assert check(command, bypass=True) is None

    def test_a_semicolon_in_the_body_stays_inside_the_heredoc(self):
        # Before the fix, `_split_connectors` read this `;` as ending the
        # heredoc and starting a new command, so the body's second half was
        # walked as its own (nonsensical) invocation.
        command = "python3 - <<'EOF'\nimport os; os.getcwd()\nEOF"
        assert check(command, bypass=True) is None
        _, steps = _Shell(True)._validate_shell_command(command)
        assert len(steps) == 1

    def test_body_text_is_not_walked_as_the_binary_it_names(self):
        # If the body were tokenised as commands, the audit record would name
        # an `rm` that never ran.
        command = "python3 - <<'EOF'\nprint('rm -rf /tmp/x')\nEOF"
        assert check(command, bypass=True) is None
        assert segments_for(command, bypass=True) == [["python3", "-", "<<", "EOF"]]

    def test_the_executed_step_still_carries_the_real_body(self):
        # The gates may not see the body, but the shell that actually runs
        # the step must — stripping is for validation only.
        command = "python3 - <<'EOF'\nprint(1 + 1)\nEOF"
        _, steps = _Shell(True)._validate_shell_command(command)
        assert len(steps) == 1
        assert "print(1 + 1)" in steps[0].text

    def test_a_heredoc_is_still_refused_outside_full_access(self):
        command = "python3 - <<'EOF'\nprint(1 + 1)\nEOF"
        assert check(command, bypass=False) is not None

    def test_an_unterminated_heredoc_is_left_to_the_shell(self):
        # No closing delimiter: where the body ends is the shell's to say.
        command = "python3 - <<'EOF'\nprint(1 + 1)"
        assert check(command, bypass=True) is None
        assert check(command, bypass=False) is not None


class TestHeredocCannotHideACommandFromTheWalk:
    """The walk the audit record is built from must hold every line sh executes.

    The body stripper used to open a heredoc wherever a ``<<`` token appeared,
    including where sh reads it as data — so lines sh runs as commands were
    dropped from the walk as if they were body text (#4464). Full access runs
    them all the same; the record has to name them."""

    #: Shapes where sh runs ``rm -rf x`` as a command.
    HIDING_SHAPES = [
        # '<<' after a '#' is a comment to sh: no heredoc opens.
        "echo hi # <<EOF\nrm -rf x\nEOF",
        "echo hi;# <<EOF\nrm -rf x\nEOF",
        # Arithmetic shift, not a heredoc.
        "echo $((1<<2))\nrm -rf x\n2))",
        "echo $((1 << EOF ))\nrm -rf x\nEOF",
        "((x = 1 << EOF))\nrm -rf x\nEOF",
        # Inside a parameter expansion.
        "echo ${x:-<<EOF}\nrm -rf x\nEOF}",
        # Inside a quote that spans lines.
        'echo "x\n<<EOF\n" ; rm -rf x ; echo "\nEOF\n"',
        "echo 'x\n<<EOF\n' ; rm -rf x ; echo '\nEOF\n'",
        # A here-string has no body.
        "cat <<<EOF\nrm -rf x\nEOF",
        # The delimiter is '-', so EOF is an argument and rm runs.
        "cat << - EOF\n-\nrm -rf x\nEOF",
        # sh joins an unquoted body's backslash-newline into the terminator.
        "cat <<EOF\nEO\\\nF\nrm -rf x\nEOF",
        # The opener is continued onto the next line.
        "cat <<EOF \\\n\nrm -rf x\nEOF",
        # ANSI-C quoting escapes its own quote.
        "echo $'\\'\ncat <<EOF\n'; rm -rf x; echo '\nEOF\n'",
        # A line after the body runs.
        "cat <<'EOF' > out.txt\nhello\nEOF\nrm -rf x",
        # The second heredoc's body ends before rm.
        "cat <<'A' <<'B'\none\nA\ntwo\nB\nrm -rf x",
    ]

    @pytest.mark.parametrize("command", HIDING_SHAPES)
    def test_a_command_around_heredoc_syntax_runs_under_full_access(self, command):
        assert check(command, bypass=True) is None

    @pytest.mark.parametrize("command", HIDING_SHAPES)
    def test_the_executed_line_stays_in_the_walk(self, command):
        # The gates and the audit record are built from this walk.
        assert "rm -rf x" in _strip_heredoc_bodies(command)

    @pytest.mark.parametrize(
        "command",
        [
            "cat <<EOF > notes.txt\nhello $USER; it's done\nEOF",
            "cat <<'EOF' > notes.txt\nrm -rf / && echo it's fine | tee x\nEOF",
            'cat <<"EOF" > notes.txt\nline\nEOF',
            "cat > notes.txt <<-EOF\n\tindented; body\n\tEOF",
            "cat<<EOF>notes.txt\nx\nEOF",
            "python3 - <<'PY'\nimport os; print(os.getcwd())  # rm\nPY",
            "cat <<'A' <<'B'\nrm one\nA\nrm two\nB",
            "cat <<'EOF' > a.txt\none\nEOF\ncat <<'EOF' > b.txt\ntwo\nEOF",
            "cat <<EOF > f.txt # write the file\nbody\nEOF",
            "cat <<'EOF' > script.sh\nmake \\\n  all\nEOF",
        ],
    )
    def test_ordinary_heredocs_still_run(self, command):
        assert check(command, bypass=True) is None

    #: Openers that name their target with a plain expansion.
    EXPANSION_OPENERS = [
        "cat > \"${OUT}/a.txt\" <<'EOF'\nhello world\nEOF",
        'cat > "${OUT}/a.json" <<\'EOF\'\n{"a": 1}\nEOF',
        "cat > ${OUT}/a.txt <<'EOF'\nhello world\nEOF",
        'cat > "${DIR}/${NAME}.txt" <<EOF\nhello $USER\nEOF',
        "cat > \"$(pwd)/a.txt\" <<'EOF'\nhello world\nEOF",
        'cat > "$(dirname "$0")/a.txt" <<\'EOF\'\nhello world\nEOF',
        "cat > \"$(git rev-parse --show-toplevel)/n.md\" <<'EOF'\n# Notes\nhi\nEOF",
        "cat > \"${OUT}/$(date +%s).log\" <<'EOF'\nhello world\nEOF",
        "cat > '${OUT}' <<'EOF'\nhello world\nEOF",
        "git commit -m \"$(cat <<'EOF'\nfix: thing\n\nhello body\nEOF\n)\"",
        # Operator-form expansions end where sh ends them, too.
        "cat > \"${OUT:-.}/x.txt\" <<'EOF'\nhello world\nEOF",
        "cat > \"${VAR%/}/x.txt\" <<'EOF'\nhello world\nEOF",
        "cat > ${1:-out}.txt <<'EOF'\nhello world\nEOF",
        "cat > \"${FILE:?msg}\" <<'EOF'\nhello world\nEOF",
        "cat > \"${BASE/.md/.txt}\" <<'EOF'\nhello world\nEOF",
        "cat > \"${name,,}.txt\" <<'EOF'\nhello world\nEOF",
        "cat > \"part${#x}.txt\" <<'EOF'\nhello world\nEOF",
        "cat > \"part$((i+1)).txt\" <<'EOF'\nhello world\nEOF",
        "cat > \"${OUT:-${HOME}/out}/$(date +%s).log\" <<'EOF'\nhello world\nEOF",
        'cat > "$(dirname "$(pwd)")/a.txt" <<\'EOF\'\nhello world\nEOF',
        "cat > \"part$(( (i + 1) * 2 )).txt\" <<'EOF'\nhello world\nEOF",
    ]

    @pytest.mark.parametrize("command", EXPANSION_OPENERS)
    def test_a_plain_expansion_on_the_opener_still_runs(self, command):
        assert check(command, bypass=True) is None

    #: Unquoted bodies with backslash-continued lines.
    CONTINUED_BODIES = [
        "cat > Dockerfile <<EOF\nFROM ubuntu\nRUN apt-get update \\\n"
        "    && apt-get install -y curl\nEOF",
        "cat > Makefile <<EOF\nall:\n\tgcc -o app \\\n\t  main.c\nEOF",
        "cat > notes.txt <<EOF\nhello \\\n  world \\\n  again\nEOF",
        "cat > notes.txt <<-EOF\n\thello \\\n\tworld\n\tEOF",
        'cat > "${OUT}/Dockerfile" <<EOF\nRUN make \\\n  install\nEOF',
        # A doubled backslash is an escaped backslash, not a continuation.
        "cat > paths.txt <<EOF\nC:\\\\\\\\\nhello world\nEOF",
    ]

    @pytest.mark.parametrize("command", CONTINUED_BODIES)
    def test_a_continued_body_line_still_runs(self, command):
        assert check(command, bypass=True) is None

    #: Expansions and continuations sh could read differently from the scan.
    UNREADABLE_SHAPES = [
        # A case pattern's ')' does not close the substitution.
        'echo "$(case a in a) echo " <<EOF ;; esac)\n'
        '"; rm -rf x; echo "\nEOF\n" ;; esac)"',
        # '<<' quoted inside a substitution is data.
        "echo $(echo '<<EOF')\nrm -rf x\nEOF",
        # A heredoc inside a one-line substitution.
        "echo $(cat <<EOF)\nrm -rf x\nEOF",
        # An operator expansion can hide syntax.
        "echo ${OUT}${x:-<<EOF}\nrm -rf x\nEOF",
        # Shells disagree on whether a continued line can end the body.
        "cat <<EOF\nhello \\\nEOF\nrm -rf x",
        # A '<<' inside any expansion, quote or arithmetic is not an opener.
        "echo `cat <<EOF`\nrm -rf x\nEOF",
        'echo "${x:-<<EOF}"\nrm -rf x\nEOF',
        "echo $(( $(cat) <<EOF ))\nrm -rf x\nEOF",
        "[[ a <<EOF ]]\nrm -rf x\nEOF",
        "cat <(cat <<EOF\nrm -rf x\nEOF\n)",
        "echo $[1<<EOF]\nrm -rf x\nEOF",
        # A comment inside $( ) can swallow its ')'.
        "echo $(echo # ) <<EOF\nrm -rf x\nEOF\n)",
        # Shells disagree on a quote inside ${ } inside double quotes.
        'echo "${x:-"}"}" <<EOF\nrm -rf x\nEOF',
        # Shells disagree on a brace inside ${ }.
        "echo ${x:-{}<<EOF}\nrm -rf x\nEOF",
        # A $(( closed by a single ')' is a subshell, not arithmetic.
        "echo $((echo a) ; (echo b)) <<EOF\nrm -rf x\nEOF",
        # Never balanced.
        "echo ${x:-a <<EOF\nrm -rf x\nEOF",
        "echo $(echo a <<EOF\nrm -rf x\nEOF",
    ]

    @pytest.mark.parametrize("command", UNREADABLE_SHAPES)
    def test_an_unreadable_expansion_or_continuation_is_still_walked(self, command):
        assert "rm -rf x" in _strip_heredoc_bodies(command)
        assert check(command, bypass=True) is None

    #: Real-world heredocs main runs under full access; none may regress.
    MAIN_ALLOWS_UNDER_FULL_ACCESS = [
        'cat > Dockerfile <<EOF\nFROM python:${PY_VERSION}-slim\nWORKDIR /app\nCOPY . .\nRUN pip install -r requirements.txt && \\n    rm -rf /root/.cache\nCMD ["python", "app.py"]\nEOF',
        "cat > Makefile <<'EOF'\nCC=gcc\nall: app\n\napp: main.o\n\t$(CC) -o $@ $^\n\nclean:\n\trm -f *.o app\nEOF",
        "cat > .github/workflows/ci.yml <<'EOF'\nname: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n      - run: pytest -q | tee out.txt\nEOF",
        'cat > config.json <<EOF\n{\n  "name": "$NAME",\n  "version": "1.0.0",\n  "home": "${HOME}/app"\n}\nEOF',
        "python - <<'PY'\nimport json, sys\nd = {'a': 1}; print(json.dumps(d))\nif d['a'] > 0 and True: print('ok')\nPY",
        "git commit -m \"$(cat <<'EOF'\nfix(shell): read heredocs right\n\nBody line with it's apostrophe; and semicolons & pipes |.\nEOF\n)\"",
        "cat > out.sh <<-EOF\n\t#!/bin/sh\n\techo hi; echo there\n\tEOF",
        "cat > a.txt <<'EOF'\nalpha\nEOF\ncat > b.txt <<'EOF'\nbeta\nEOF\nls -la",
        'cat > env.sh <<EOF\nexport PATH="$PATH:/opt/bin"\nexport BUILD=$(git rev-parse --short HEAD)\nEOF',
        "cat <<'EOF' | grep -v '^#'\n# comment\nkeep me\nEOF",
        "cat > a.py <<'EOF'\nprint('hi')\nEOF\npython a.py && echo done",
        "cd build && cat > CMakeLists.txt <<'EOF'\ncmake_minimum_required(VERSION 3.10)\nproject(App)\nadd_executable(app main.cpp)\nEOF",
        'cat > README.md <<"EOF"\n# Title\n`code` and $VAR stay literal\nEOF',
        "cat > script.py <<'END_OF_SCRIPT'\nfor i in range(3):\n    print(i)\nEND_OF_SCRIPT",
        "cat <<EOF >> ~/.bashrc\nalias ll='ls -la'\nEOF",
        "python3 <<'EOF'\nimport re\nprint(re.sub(r'\\s+', ' ', 'a   b'))\nEOF",
        "cat > notes.txt <<EOF\n    indented line\n  another\nEOF",
        "node <<'JS'\nconst x = [1,2,3].map(n => n * 2);\nconsole.log(x.join(','));\nJS",
        "cat > Dockerfile <<'EOF'\nFROM node:20\nRUN npm ci \\n && npm run build\nEOF",
        "git commit -F - <<'EOF'\nchore: bump\n\nDetails here.\nEOF",
        'gh pr create --title "fix: x" --body "$(cat <<\'EOF\'\n## Summary\n- one\n- two\nEOF\n)"',
        'cat > run.sh <<EOF\nPORT=${PORT:-8080}\necho "listening on \\$PORT"\nEOF',
        "cat > \"${OUT:-.}/x.txt\" <<'EOF'\nhello\nEOF",
        "cat <<EOF\nhi\nEOF\n",
        "python - <<'EOF'\nname = 'x'  # comment << not heredoc\nprint(f'{name}')\nEOF",
        "cat > n.txt <<EOF\ncount=$((1 + 2))\nEOF",
        "cat > n.txt <<EOF\nnow=`date`\nEOF",
        "cat > \"${OUT:-.}/x.txt\" <<'EOF'\nhello world\nEOF",
        "cat > \"${OUT_DIR%/}/x.txt\" <<'EOF'\nhello world\nEOF",
        "cat > \"$1\" <<'EOF'\nhello world\nEOF",
        "cat > \"$HOME/.config/app.toml\" <<'EOF'\nhello world\nEOF",
        "cat > ~/.config/app.toml <<'EOF'\nhello world\nEOF",
        'export NAME=demo\ncat > "$NAME.txt" <<EOF\n$NAME\nEOF',
        "cat > \"$(git rev-parse --show-toplevel)/.env\" <<'EOF'\nKEY=1\nEOF",
        "cat > out.txt <<EOF\nlines: $(wc -l < in.txt)\nEOF",
        "cat > out.txt <<EOF\n`whoami`\nEOF",
        'cat >"$OUT" <<EOF\nhello world\nEOF',
        "cat <<EOF | python -\nprint('${X:-y}')\nEOF",
        "python - \"$@\" <<'EOF'\nimport sys; print(sys.argv)\nEOF",
        "cat > \"${DIR}/a b.txt\" <<'EOF'\nhello world\nEOF",
        "cat > ${1:-out}.txt <<'EOF'\nhello world\nEOF",
        "cat > \"$TMPDIR/$(date +%Y%m%d).log\" <<'EOF'\nhello world\nEOF",
        "cat > x.sh <<'EOF'\n#!/usr/bin/env bash\nset -euo pipefail\necho \"${1:-none}\" | tr a-z A-Z\nEOF",
        "cat > x.py <<'EOF'\nprint(\"a\" << 2 if False else 1)\nEOF",
        "git commit -m \"$(cat <<'EOF'\nfeat: x\n\nUses ${VAR} and $(cmd) in text.\nEOF\n)\"",
        "git tag -a v1 -m \"$(cat <<'EOF'\nRelease v1\nEOF\n)\"",
        'cat <<EOF > "${OUT}"\nhello world\nEOF',
    ]

    def test_a_test_bracket_before_the_opener_keeps_the_body_out(self):
        command = "[[ -d out ]] && cat > out/a.txt <<'EOF'\nhello world\nEOF"
        assert "hello world" not in _strip_heredoc_bodies(command)

    @pytest.mark.parametrize("command", MAIN_ALLOWS_UNDER_FULL_ACCESS)
    def test_every_heredoc_main_runs_still_runs(self, command):
        assert check(command, bypass=True) is None

    @pytest.mark.parametrize(
        "make_command",
        [
            lambda n: 'cat > "' + "${OUT:-x}" * n + "/a.txt\" <<'EOF'\nhello\nEOF",
            lambda n: 'cat > "'
            + "${a:-" * n
            + "x"
            + "}" * n
            + "\" <<'EOF'\nhello\nEOF",
            lambda n: "echo $((" + "(" * n + "1" + ")" * n + "))",
            lambda n: 'cat > "' + "$(" * n + "x" + ")" * n + "\" <<'EOF'\nhello\nEOF",
            # Many long names inside an unclosed or rejected $( ).
            lambda n: 'echo "$('
            + " $LONG_VARIABLE_NAME_" * n
            + ' <x" <<EOF\nhello\nEOF',
            lambda n: "echo $(" + " $LONG_VARIABLE_NAME_" * n + " <x <<EOF\nhello\nEOF",
        ],
    )
    def test_the_scan_stays_linear(self, make_command):
        # Growth ratio, not wall time: a loaded runner slows both sizes alike.
        small, big = make_command(400), make_command(3200)
        small_best = big_best = float("inf")
        for _ in range(5):
            start = time.perf_counter()
            _strip_heredoc_bodies(small)
            small_best = min(small_best, time.perf_counter() - start)
            start = time.perf_counter()
            _strip_heredoc_bodies(big)
            big_best = min(big_best, time.perf_counter() - start)
        # 8x the input: linear is ~8x the time, quadratic ~64x.
        assert big_best < 24 * small_best + 0.005


class TestReadOnlySubGuardsLiftUnderBypassOnly:
    """The find/sort/uniq/git/PowerShell guards all encode "this binary may not
    write" — the exact assumption bypass mode drops. Each must still hold with
    the flag off."""

    @pytest.mark.parametrize(
        "command",
        [
            "git commit -m msg",
            "find /tmp -name x -delete",
            "sort -o /tmp/canary /etc/hostname",
            "uniq in.txt out.txt",
            "powershell -Command Remove-Item C:/important",
        ],
    )
    def test_refused_by_default(self, command):
        assert check(command, bypass=False) is not None

    @pytest.mark.parametrize(
        "command",
        [
            "git commit -m msg",
            "find /tmp -name x -delete",
            "sort -o /tmp/canary /etc/hostname",
            "uniq in.txt out.txt",
            "powershell -Command Remove-Item C:/important",
        ],
    )
    def test_allowed_under_bypass(self, command):
        assert check(command, bypass=True) is None


class TestBypassIsOffByDefault:
    def test_host_with_no_console_is_not_bypassed(self):
        class Bare:
            full_access_active = ShellToolsMixin.full_access_active

        assert Bare().full_access_active() is False

    def test_stock_output_handler_is_not_bypassed(self):
        from gaia.agents.base.console import OutputHandler

        assert OutputHandler.full_access is False

    def test_auto_approve_alone_does_not_lift_the_shell_gates(self):
        # An unattended harness that pre-approves prompts (GAIA_AUTO_APPROVE_TOOLS
        # or auto_approve_gated_tools) must NOT also inherit an unguarded shell.
        class ApproveOnly:
            auto_approve_gated_tools = True

        host = _Shell(bypass=False)
        host.console = ApproveOnly()
        assert host.full_access_active() is False
        assert host._validate_shell_command("make build")[0] is not None

    def test_toggling_the_console_flips_the_gates_live(self):
        # /bypass off mid-session must take effect on the next command, which is
        # why the mode is read live rather than cached on the agent.
        host = _Shell(bypass=False)
        assert host._validate_shell_command("make build")[0] is not None
        host.console.full_access = True
        assert host._validate_shell_command("make build")[0] is None
        host.console.full_access = False
        assert host._validate_shell_command("make build")[0] is not None

    def test_validate_command_defaults_to_the_read_only_tier(self):
        # The three-positional-argument call every existing test uses.
        assert ShellToolsMixin._validate_command("pytest", ["pytest"], "pytest")


# ---------------------------------------------------------------------------
# The executor, for real (#3373)
#
# Everything above stops at validation. These run the tool end to end and
# actually spawn a process, because validation passing is not the same as the
# command working: the operators only reach a shell if the executor asks for
# one, and the rate-limit deque is created lazily by a check bypass skips.
# ---------------------------------------------------------------------------


class _ExecHost(ShellToolsMixin):
    """A host with a real tool registry, so run_shell_command can be called."""

    def __init__(self, bypass: bool):
        self.console = _Console(bypass)
        self.debug = False
        self.registered = {}

    def register(self, fn, name):
        self.registered[name] = fn


@pytest.fixture
def shell_tool(monkeypatch):
    """Return a factory for the real ``run_shell_command`` closure."""

    def build(bypass: bool, granted: tuple = ()):
        host = _ExecHost(bypass)
        if granted:
            host._granted_binaries = _Grants(*granted)
        captured = {}

        def fake_tool(**kwargs):
            def wrap(fn):
                # The real decorator defaults the tool name to the function's.
                captured[kwargs.get("name", fn.__name__)] = fn
                return fn

            return wrap

        import gaia.agents.base.tools as tools_mod

        monkeypatch.setattr(tools_mod, "tool", fake_tool)
        host.register_shell_tools()
        return captured["run_shell_command"]

    return build


class TestExecutorUnderBypass:
    def test_a_compound_command_actually_runs(self, shell_tool, tmp_path):
        """The whole point of #3373: `a && b` reaches a shell and succeeds."""
        run = shell_tool(bypass=True)

        result = run(
            "cd . && echo first && echo second", working_directory=str(tmp_path)
        )

        assert result["status"] == "success", result
        assert result["return_code"] == 0
        assert "first" in result["stdout"]
        assert "second" in result["stdout"]

    def test_a_redirect_never_reaches_a_shell_by_default(self, shell_tool, tmp_path):
        run = shell_tool(bypass=False)
        target = tmp_path / "out.txt"

        result = run(f"echo first > {target}", working_directory=str(tmp_path))

        # Nobody approved this exact line, so it never reaches a shell.
        assert result["status"] == "error"
        assert "needs your approval" in result["error"]
        assert not target.exists()

    def test_a_redirect_runs_under_bypass(self, shell_tool, tmp_path):
        run = shell_tool(bypass=True)
        target = tmp_path / "out.txt"

        result = run(f"echo first > {target}", working_directory=str(tmp_path))

        assert result["status"] == "success", result
        assert "first" in target.read_text(encoding="utf-8")

    def test_the_rate_limit_is_lifted(self, shell_tool, tmp_path):
        """More than max_commands_per_10_seconds back to back, no refusal.

        Also covers the deque: _check_rate_limit is what lazily creates it, and
        bypass skips that call — recording into it anyway raised AttributeError
        on the very first command.
        """
        run = shell_tool(bypass=True)

        for i in range(5):
            result = run(f"echo run{i}", working_directory=str(tmp_path))
            assert result["status"] == "success", result
            assert not result.get("rate_limited")

    def test_the_rate_limit_still_applies_by_default(
        self, shell_tool, tmp_path, monkeypatch
    ):
        # Over the cap the default tier waits its turn rather than refusing, so
        # what bypass lifts is the wait, not a refusal.
        slept: list = []
        now = [1_000_000.0]

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        monkeypatch.setattr(
            shell_tools,
            "time",
            SimpleNamespace(time=lambda: now[0], sleep=sleep, monotonic=time.monotonic),
        )
        run = shell_tool(bypass=False)

        results = [run("echo hi", working_directory=str(tmp_path)) for _ in range(5)]

        assert all(r["status"] == "success" for r in results), results
        assert slept

    def test_every_execution_is_audited_with_its_arguments(
        self, shell_tool, tmp_path, monkeypatch
    ):
        records = []
        monkeypatch.setattr(
            "gaia.security.audit_shell_command",
            lambda **kw: records.append(kw),
        )
        run = shell_tool(bypass=True)

        run("cd . && echo audited", working_directory=str(tmp_path))

        assert len(records) == 1
        assert records[0]["command"] == "cd . && echo audited"
        assert records[0]["segments"] == [["cd", "."], ["echo", "audited"]]
        assert records[0]["mode"] == "bypass"

    def test_a_delete_runs_and_is_audited(self, shell_tool, tmp_path, monkeypatch):
        records = []
        monkeypatch.setattr(
            "gaia.security.audit_shell_command",
            lambda **kw: records.append(kw),
        )
        run = shell_tool(bypass=True)
        (tmp_path / "nope").mkdir()
        (tmp_path / "nope" / "a.txt").write_text("x", encoding="utf-8")
        delete = "rmdir /s /q nope" if os.name == "nt" else "rm -rf nope"

        result = run(f"echo hi && {delete}", working_directory=str(tmp_path))

        assert result["status"] == "success", result
        assert not (tmp_path / "nope").exists()
        assert [r["mode"] for r in records] == ["bypass"]

    def test_the_same_delete_is_asked_about_by_default(self):
        delete = "rmdir /s /q nope" if os.name == "nt" else "rm -rf nope"

        assert check(f"echo hi && {delete}", bypass=False) is not None

    def test_a_program_given_by_its_full_path_runs(self, shell_tool, tmp_path):
        import sys

        run = shell_tool(bypass=True)
        script = tmp_path / "hello.py"
        script.write_text("print('from a full path')", encoding="utf-8")

        result = run(f'"{sys.executable}" "{script}"', working_directory=str(tmp_path))

        assert result["status"] == "success", result
        assert "from a full path" in result["stdout"]

    def test_a_program_in_the_working_folder_runs(
        self, shell_tool, tmp_path, monkeypatch
    ):
        """A program GAIA has never heard of, which the task's own files name."""
        # A parent that set this would stop cmd.exe looking in the folder.
        monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
        run = shell_tool(bypass=True)
        if os.name == "nt":
            (tmp_path / "widgetworks.cmd").write_text(
                "@echo widgetworks %*\n", encoding="utf-8"
            )
            command = "widgetworks sync --stop"
        else:
            tool = tmp_path / "widgetworks"
            tool.write_text('#!/bin/sh\necho widgetworks "$@"\n', encoding="utf-8")
            tool.chmod(0o755)
            command = "./widgetworks sync --stop"

        result = run(command, working_directory=str(tmp_path))

        assert result["status"] == "success", result
        assert "widgetworks sync --stop" in result["stdout"]

    def test_a_program_that_is_not_installed_is_a_plain_error(
        self, shell_tool, tmp_path
    ):
        run = shell_tool(bypass=True)

        result = run("no-such-program-gaia-test --x", working_directory=str(tmp_path))

        assert result["status"] == "error"
        assert result.get("return_code") not in (None, 0)
        assert "developer command set" not in result["error"]
        said = (result["error"] + result.get("stderr", "")).lower()
        assert "not recognized" in said or "not found" in said

    def test_shell_control_flow_runs(self, shell_tool, tmp_path):
        run = shell_tool(bypass=True)
        command = (
            "for %i in (a b) do @echo item-%i"
            if os.name == "nt"
            else "for i in a b; do echo item-$i; done"
        )

        result = run(command, working_directory=str(tmp_path))

        assert result["status"] == "success", result
        assert "item-a" in result["stdout"] and "item-b" in result["stdout"]


# ---------------------------------------------------------------------------
# Redirection on the skill-granted path
#
# A lone granted CLI is handed argv, never a shell. A `>` would arrive as one
# more literal argument, so the command would appear to succeed while writing
# nothing. That is the one outcome worse than a refusal.
# ---------------------------------------------------------------------------


def check_granted(command: str, *, bypass: bool = True, binaries=("gh",)):
    error, _segments = _GrantedShell(bypass, *binaries)._validate_shell_command(command)
    return error


class TestRedirectionOnTheGrantedPath:
    def test_a_redirect_runs_under_full_access(self):
        # Full access runs the line as typed, through a shell, grant or not.
        assert check_granted("gh issue list > out.txt") is None

    def test_append_and_input_redirection_run_too(self):
        assert check_granted("gh issue list >> out.txt") is None
        assert check_granted("gh api graphql < query.txt") is None

    def test_the_same_command_without_a_redirect_still_runs(self):
        assert check_granted("gh issue list --state open") is None

    def test_a_quoted_angle_bracket_is_data_not_a_redirect(self):
        # Tokenisation drops the quotes, so only a quote-aware scan of the raw
        # text can tell a search operand from a redirect.
        assert check_granted('gh issue list --search "updated:>2026-01-01"') is None

    def test_a_chained_command_keeps_its_shell_and_so_its_redirect(self):
        # More than one segment is not the argv-only path: a real shell performs
        # the redirect, so there is nothing to refuse.
        assert check_granted("gh issue list > out.txt && echo done") is None

    def test_the_refusal_is_scoped_to_granted_binaries(self):
        # Same text, no grant: the ordinary bypass path, where a shell redirects.
        assert check("gh issue list > out.txt", bypass=True) is None
        assert check("make build > out.txt", bypass=True) is None

    def test_without_bypass_the_line_is_asked_about_once(self):
        # By default an operator line runs only as the shell reads it, after a
        # one-time yes — so the argv-only refusal above does not apply.
        error = check_granted("gh issue list > out.txt", bypass=False)
        assert error is not None
        assert error["tier"] == TIER_CONFIRM_ONCE

    def test_the_pre_flight_and_the_executor_share_one_answer(self):
        # Extracted precisely so the refusal above and the executor's `use_shell`
        # cannot disagree about which commands run argv-only.
        granted = frozenset({"gh"})
        assert _is_lone_granted_segment([["gh", "issue", "list"]], granted)
        assert not _is_lone_granted_segment(
            [["gh", "issue", "list"], ["echo", "done"]], granted
        )
        assert not _is_lone_granted_segment([["make", "build"]], granted)
        assert not _is_lone_granted_segment([["gh", "issue", "list"]], frozenset())


class TestGitCheckoutRestorePathOverwrites:
    """Path-overwrite forms of `git checkout` / `git restore` are refused (#8227).

    A plain branch checkout asks the user once; the file forms only needed
    approval too, so an unattended run approved them automatically and an
    uncommitted edit was gone before anyone saw it. Refused forms come back
    as TIER_REFUSE (when the call also counts as destructive) or
    TIER_CONFIRM_ONCE (the user may still run that exact line by hand): in
    both tiers no grant ever runs them unasked. The named-file forms are
    confirm-once, not refused outright (#8825): someone at the keyboard is
    asked once, with a risk note, while an unattended run refuses them.
    """

    @pytest.mark.parametrize(
        "command,reason",
        [
            ("git checkout .", "names a path to restore"),
            ("git checkout -- src/foo.py", "everything after it is a path"),
            ("git checkout main -- src/foo.py", "everything after it is a path"),
            ("git checkout main src/foo.py", "takes at most 1 operand"),
            ("git checkout src/*.py", "names a path to restore"),
            ("git checkout ./src/foo.py", "names a path to restore"),
            ("git checkout :/src/foo.py", "names a path to restore"),
            ("git restore src/gaia/cli.py", "operands need --staged or -S"),
            ("git restore .", "operands need --staged or -S"),
            (
                "git restore --worktree src/gaia/cli.py",
                "--worktree makes this overwrite",
            ),
            (
                "git restore --staged --worktree src/gaia/cli.py",
                "--worktree makes this overwrite",
            ),
            ("git restore -SW src/gaia/cli.py", "-W makes this overwrite"),
            (
                "git restore --staged --conflict=diff3 src/gaia/cli.py",
                "--conflict makes this overwrite",
            ),
            (
                "git restore --pathspec-from-file list.txt src/gaia/cli.py",
                "reads the paths to overwrite from a file",
            ),
        ],
    )
    def test_a_path_overwrite_form_is_refused_not_prompted(self, command, reason):
        error = check_granted(command, bypass=False, binaries=("git",))
        assert error is not None, f"{command} should not reach a prompt"
        assert error["tier"] in (TIER_REFUSE, TIER_CONFIRM_ONCE), error
        assert reason in error["error"], error

    @pytest.mark.parametrize(
        "command,reason",
        [
            (
                "git checkout --pathspec-from-file=list.txt",
                "reads the paths to overwrite from a file",
            ),
            (
                "git checkout --pathspec-from-file list.txt",
                "reads the paths to overwrite from a file",
            ),
            ("git checkout -p", "discards hunks interactively"),
            ("git checkout --patch main", "discards hunks interactively"),
            ("git restore -p", "discards hunks interactively"),
            (
                "git checkout --ours src/gaia/cli.py",
                "overwrites the file with one side of a merge",
            ),
            (
                "git checkout --theirs src/gaia/cli.py",
                "overwrites the file with one side of a merge",
            ),
        ],
    )
    def test_a_patch_or_side_selecting_form_is_refused_not_prompted(
        self, command, reason
    ):
        error = check_granted(command, bypass=False, binaries=("git",))
        assert error is not None, f"{command} should not reach a prompt"
        assert error["tier"] == TIER_CONFIRM_ONCE, error
        assert reason in error["error"], error

    @pytest.mark.parametrize(
        "command",
        [
            "git restore src/gaia/cli.py",
            "git checkout main -- src/gaia/cli.py",
            "git checkout HEAD src/gaia/cli.py",
        ],
    )
    def test_a_named_file_restore_asks_once_with_a_risk_note(self, command):
        # Confirm-once, not refused outright (#8825): someone at the keyboard
        # is asked once, with a risk note, and an unattended run refuses.
        error = check_granted(command, bypass=False, binaries=("git",))
        assert error is not None, f"{command} should not reach a prompt"
        assert error["tier"] == TIER_CONFIRM_ONCE, error

    @pytest.mark.parametrize(
        "command",
        [
            "git checkout .",
            "git checkout -- src/gaia/cli.py",
            "git checkout main -- .",
            "git restore .",
        ],
    )
    def test_a_whole_tree_restore_is_never_offered(self, command):
        error = check_granted(command, bypass=False, binaries=("git",))
        assert error is not None, f"{command} should not reach a prompt"
        assert error["tier"] == TIER_REFUSE, error

    def test_a_confirm_once_restore_is_refused_when_only_the_env_approves(
        self, env_pre_approves
    ):
        # #8825: an unattended run turns confirm-once into a refusal.
        error = refusal("git restore src/gaia/cli.py")
        assert error is not None
        assert error["tier"] == TIER_REFUSE
        assert "needs your approval" in error["error"]

    @pytest.mark.parametrize(
        "command",
        [
            "git checkout main",
            "git checkout -b fix/discount",
            "git checkout -b fix/discount main",
            "git switch main",
            "git switch --merge main",
            "git restore --staged src/gaia/cli.py",
            "git restore --staged --source HEAD src/gaia/cli.py",
            "git restore file --staged",
        ],
    )
    def test_branch_switches_and_unstaging_still_reach_a_prompt(self, command):
        assert check_granted(command, bypass=False, binaries=("git",)) is None


class TestGrantedRedirectReachesTheShell:
    def test_the_shell_performs_the_redirect(self, shell_tool, tmp_path, monkeypatch):
        records = []
        monkeypatch.setattr(
            "gaia.security.audit_shell_command",
            lambda **kw: records.append(kw),
        )
        # `echo` stands in for a granted CLI, so the test starts nothing real.
        run = shell_tool(bypass=True, granted=("echo",))

        result = run("echo listed > out.txt", working_directory=str(tmp_path))

        assert result["status"] == "success", result
        assert "listed" in (tmp_path / "out.txt").read_text(encoding="utf-8")
        assert [r["mode"] for r in records] == ["bypass"]


# ---------------------------------------------------------------------------
# Which tier a block lands in, and what full access lifts
# ---------------------------------------------------------------------------


class _Host(ShellToolsMixin):
    """A host whose console says how a prompt would be approved.

    ``full_access`` is the TUI's switch, which sets both attributes the way
    ``gaiapy.stdio.PermissionState`` does. ``auto_approve`` alone is an
    SDK embedder's unattended opt-in.
    """

    debug = False

    def __init__(self, full_access=False, auto_approve=False):
        super().__init__()

        class _Console:
            pass

        self.console = _Console()
        self.console.auto_approve_gated_tools = full_access or auto_approve
        self.console.full_access = full_access


def refusal(command, full_access=False, auto_approve=False):
    """What the pre-prompt gate returns -- None means the user gets asked."""
    return _Host(full_access, auto_approve).policy_refusal_for_call(
        "run_shell_command", {"command": command}
    )


def run_tool(host, command, cwd):
    """Call run_shell_command directly, the way a pre-approved call reaches it."""
    from gaia.agents.base.tools import get_tool_metadata

    host.register_shell_tools()
    run = get_tool_metadata("run_shell_command")["function"]
    return run(command=command, working_directory=str(cwd))


@pytest.fixture
def env_pre_approves(monkeypatch):
    """GAIA_AUTO_APPROVE_TOOLS=1, as an unattended run sets it."""
    monkeypatch.setattr(
        "gaia.agents.base.console.auto_approve_env_enabled", lambda: True
    )


def _desktop_full_access_host():
    """A watched host with prompts pre-approved and the shell gates still on."""
    host = _Host(auto_approve=True)
    host.console.asks_past_preapproval = True
    host.console.answers_confirmations = True
    host.console.grants_paths = True
    return host


class TestMultiLineCommandsAreJudgedNotRefusedOnSight:
    """A line break alone must not refuse a command before anyone is asked (#8028).

    A host that pre-approves prompts but keeps the shell gates on makes a
    heredoc a one-time approval, and every one was refused for "line breaks"
    before the prompt. The prompt shows the exact text with its lines, and sh runs every
    line, so the line is judged like any other; cmd.exe runs only the first.
    """

    HEREDOCS = [
        "cat <<'EOF' > hd_notes.txt\nhello heredoc\nEOF",
        "cat > notes.txt <<'EOF'\none; two | three\nEOF",
        "echo one\necho two",
    ]

    HIDDEN_DELETES = [
        "cat <<'EOF' > out.txt\nhello\nEOF\nrm -rf x",
        "echo hi\nrm -rf x",
        "cat <<'A' <<'B'\none\nA\ntwo\nB\nrm -rf x",
    ]

    @pytest.fixture
    def posix(self, monkeypatch):
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: "posix")

    @pytest.mark.parametrize("command", HEREDOCS)
    def test_desktop_full_access_puts_a_heredoc_to_the_person(self, posix, command):
        host = _desktop_full_access_host()
        assert (
            host.policy_refusal_for_call("run_shell_command", {"command": command})
            is None
        )
        shown = host.confirmation_args_for_call(
            "run_shell_command", {"command": command}
        )
        assert shown["command"] == command
        assert shown.get("_needs_person") is True

    @pytest.mark.parametrize("command", HEREDOCS)
    def test_ask_mode_offers_a_heredoc_once(self, posix, command):
        assert refusal(command) is None

    @pytest.mark.parametrize("command", HIDDEN_DELETES)
    def test_a_delete_on_another_line_is_still_refused(self, posix, command):
        for host in (_desktop_full_access_host(), _Host()):
            error = host.policy_refusal_for_call(
                "run_shell_command", {"command": command}
            )
            assert error is not None and error["tier"] == TIER_REFUSE, error
            assert "rm -rf x" in error["error"]
        assert refusal(command, full_access=True) is None

    @pytest.mark.parametrize(
        "command", ["echo hi\recho there", "git commit -m wip\u2028echo x"]
    )
    def test_a_carriage_return_or_invisible_break_is_still_refused(
        self, posix, command
    ):
        error = refusal(command)
        assert error is not None and error["tier"] == TIER_REFUSE

    @pytest.mark.parametrize("command", HEREDOCS)
    def test_windows_says_it_runs_only_the_first_line(self, monkeypatch, command):
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: "cmd")
        error = _desktop_full_access_host().policy_refusal_for_call(
            "run_shell_command", {"command": command}
        )
        assert error is not None and error["tier"] == TIER_REFUSE
        assert "only the first line" in error["error"]
        assert "invisible" not in error["error"]
        assert "file tools" in error["hint"]


class TestTiers:
    """A block is refused only when a yes/no prompt cannot honestly describe it."""

    @pytest.mark.parametrize(
        "command",
        [
            "git commit -m wip",
            "npm test",
            "rm notes.txt",
            "find . -delete",
            "sort -o out.txt in.txt",
        ],
    )
    def test_a_describable_write_is_confirmable(self, command):
        assert validate(command)["tier"] == TIER_CONFIRM

    @pytest.mark.parametrize(
        "command",
        ["git -c core.pager=evil.sh status", "git --exec-path=/tmp/evil status"],
    )
    def test_an_uninspectable_call_is_asked_about_once(self, command):
        assert validate(command)["tier"] == TIER_CONFIRM_ONCE

    def test_an_encoded_script_is_refused(self):
        assert validate("powershell -EncodedCommand aQBlAHgA")["tier"] == TIER_REFUSE

    def test_a_shell_operator_line_is_asked_about_once(self):
        error, _ = _Host()._validate_shell_command("echo hi > f")
        assert error["tier"] == TIER_CONFIRM_ONCE

    def test_what_the_runner_cannot_parse_is_refused(self):
        error, _ = _Host()._validate_shell_command("cat 'unterminated")
        assert error["tier"] == TIER_REFUSE

    def test_a_block_with_no_tier_is_refused_not_asked(self, monkeypatch):
        """A guard that forgets its tier fails closed instead of reaching a yes."""
        monkeypatch.setattr(
            ShellToolsMixin,
            "_validate_command",
            staticmethod(lambda *a, **k: {"status": "error", "error": "no tier"}),
        )
        assert refusal("npm test") is not None


_POSIX_ONLY = pytest.mark.skipif(
    os.name == "nt", reason="on Windows git.exe is bare git, not another spelling"
)


class TestASpellingDoesNotChangeTheTier:
    """A refusal follows the program, however its name is written."""

    @pytest.mark.parametrize(
        "command",
        [
            "/usr/bin/git -c core.pager=evil.sh status",
            pytest.param("git.exe -c core.pager=evil.sh status", marks=_POSIX_ONLY),
            '"C:\\Program Files\\Git\\cmd\\git.exe" -c core.pager=x status',
            "/usr/local/bin/powershell -EncodedCommand aQBlAHgA",
            "pwsh -EncodedCommand aQBlAHgA",
            "pwsh.exe -enc aQBlAHgA",
            "/opt/homebrew/bin/gh auth token",
        ],
    )
    def test_a_refused_invocation_stays_unvouched_by_path_or_alias(
        self, command, request
    ):
        if "/gh " in command:
            request.getfixturevalue("gh_on_path")
        error, _ = _Host()._validate_shell_command(command)
        assert error is not None
        # An encoded script is refused by any spelling; the rest are asked once.
        encoded = "-enc" in command.lower()
        assert error["tier"] == (TIER_REFUSE if encoded else TIER_CONFIRM_ONCE), error
        # Full access runs it as asked, by any spelling.
        assert refusal(command, full_access=True) is None

    @pytest.mark.parametrize(
        "command",
        [
            "/usr/bin/git status",
            pytest.param("git.exe log --oneline", marks=_POSIX_ONLY),
            "pwsh -Command Get-Process",
            "/opt/homebrew/bin/gh issue list",
        ],
    )
    def test_another_spelling_of_a_read_asks_rather_than_runs_unasked(
        self, command, monkeypatch
    ):
        """The no-prompt list names bare programs; nothing else joins it."""
        # About the spelling, not whether this machine has pwsh or gh.
        monkeypatch.setattr("gaia.program_lookup.resolve", lambda name: f"/bin/{name}")
        assert validate(command)["tier"] == TIER_CONFIRM
        assert refusal(command) is None

    @pytest.mark.skipif(os.name != "nt", reason="git.exe is bare git only on Windows")
    @pytest.mark.parametrize(
        "args", ["log --oneline", "status", "-c core.pager=evil.sh status"]
    )
    def test_git_exe_on_windows_gets_bare_gits_verdict(self, args):
        exe, bare = f"git.exe {args}", f"git {args}"
        assert validate(exe) == validate(bare)
        assert refusal(exe) == refusal(bare)
        assert refusal(exe, full_access=True) == refusal(bare, full_access=True)


class TestConfirmableCommandsReachThePrompt:
    """The regression this tier exists to prevent: refusing an approvable call."""

    @pytest.mark.parametrize(
        "command",
        ["git commit -m wip", "npm test", "rm notes.txt"],
    )
    def test_not_refused_before_the_prompt(self, command):
        assert refusal(command) is None

    @pytest.mark.parametrize(
        "command", ["git -c core.pager=evil.sh status", "echo hi > f"]
    )
    def test_an_escalation_is_asked_about_once_until_full_access(self, command):
        # By default it reaches the prompt as a one-time approval. Full access
        # judges no command (#3373, #3374), so it runs unasked there.
        error, _ = _Host()._validate_shell_command(command)
        assert error["tier"] == TIER_CONFIRM_ONCE
        assert refusal(command) is None
        assert refusal(command, full_access=True) is None


class TestBlanketApproval:
    """A blanket pre-approval skips prompts; it never widens what a run executes.

    Two doors lead to one: GAIA_AUTO_APPROVE_TOOLS, and an embedder passing
    ``auto_approve_gated_tools=True``. Only full access -- a person's choice,
    on screen for the session -- runs a command outside the no-prompt list.
    """

    def test_a_confirmable_command_is_refused_when_only_the_env_approves(
        self, env_pre_approves
    ):
        error = refusal("rm notes.txt")
        assert error is not None
        assert error["tier"] == TIER_REFUSE
        assert "`rm notes.txt` needs your approval" in error["error"]
        assert "run the request interactively" in error["error"]

    def test_an_embedders_opt_in_is_refused_the_same_way(self, caplog):
        with caplog.at_level("INFO", logger="gaia.agents.tools.shell_tools"):
            error = refusal("rm notes.txt", auto_approve=True)
        assert error is not None
        assert "needs your approval" in error["error"]
        # Which switch made the run unattended is for the log, not the user.
        assert "auto_approve_gated_tools" not in error["error"]
        assert "auto_approve_gated_tools" in caplog.text

    def test_the_no_prompt_list_still_runs_under_either(
        self, env_pre_approves, monkeypatch, tmp_path
    ):
        # Outside any checkout: a repo whose config names a program would ask.
        monkeypatch.chdir(tmp_path)
        assert refusal("git status") is None
        assert refusal("git status", auto_approve=True) is None

    def test_windows_date_print_runs_under_either(self, env_pre_approves):
        assert refusal("date /t") is None
        assert refusal("date /T", auto_approve=True) is None

    def test_full_access_is_a_person_deciding(self, env_pre_approves):
        assert refusal("cp a.txt b.txt", full_access=True) is None

    def test_full_access_runs_rm(self, env_pre_approves):
        assert refusal("rm notes.txt", full_access=True) is None

    def test_the_execution_path_refuses_too(self, env_pre_approves, tmp_path):
        """Defence in depth: a direct tool call never skips the same rule."""
        result = run_tool(_Host(), "touch made.txt", tmp_path)
        assert result["status"] == "error"
        assert not (tmp_path / "made.txt").exists()

    def test_the_execution_path_refuses_an_embedders_opt_in(self, tmp_path):
        result = run_tool(_Host(auto_approve=True), "touch made.txt", tmp_path)
        assert result["status"] == "error"
        assert not (tmp_path / "made.txt").exists()

    def test_full_access_runs_it(self, env_pre_approves, tmp_path):
        (tmp_path / "src.txt").write_text("hi")
        result = run_tool(_Host(full_access=True), "cp src.txt made.txt", tmp_path)
        assert result["status"] == "success", result
        assert (tmp_path / "made.txt").exists()

    def test_full_access_read_does_not_warn_that_undo_cannot_restore_it(
        self, env_pre_approves, monkeypatch, tmp_path
    ):
        notes = []
        monkeypatch.setattr(
            shell_tools,
            "note_untracked",
            lambda kind, command: notes.append((kind, command)),
        )

        result = run_tool(_Host(full_access=True), "ls", tmp_path)

        assert result["status"] == "success", result
        assert notes == []

    def test_full_access_write_still_warns_undo_cannot_restore_it(
        self, env_pre_approves, monkeypatch, tmp_path
    ):
        notes = []
        monkeypatch.setattr(
            shell_tools,
            "note_untracked",
            lambda kind, command: notes.append((kind, command)),
        )
        (tmp_path / "src.txt").write_text("x")

        result = run_tool(_Host(full_access=True), "cp src.txt made.txt", tmp_path)

        assert result["status"] == "success", result
        assert notes == [("shell", "cp src.txt made.txt")]

    def test_full_access_redirect_still_warns_undo_cannot_restore_it(
        self, env_pre_approves, monkeypatch, tmp_path
    ):
        notes = []
        monkeypatch.setattr(
            shell_tools,
            "note_untracked",
            lambda kind, command: notes.append((kind, command)),
        )

        result = run_tool(_Host(full_access=True), "echo x > made.txt", tmp_path)

        assert result["status"] == "success", result
        assert notes == [("shell", "echo x > made.txt")]

    @pytest.mark.parametrize(
        "command",
        [
            "ls; touch made.txt",
            "ls && touch made.txt",
            "cat src.txt | tee made.txt",
            "ls 2>made.txt",
            "echo $(touch made.txt)",
            "echo `touch made.txt`",
            "find . -delete",
            "sed -i s/x/y/ src.txt",
            "sort -o made.txt src.txt",
            "git log --output=made.txt",
            "Remove-Item src.txt",
            "Get-ChildItem | Remove-Item",
            "cd .. && ls",
            "ls\ntouch made.txt",
        ],
    )
    def test_full_access_write_shapes_are_never_classified_read_only(self, command):
        assert _Host(full_access=True)._line_is_read_only(command) is False

    @pytest.mark.parametrize(
        "command", ["ls", "cat src.txt", "git status", "wc -l src.txt"]
    )
    @pytest.mark.parametrize("dialect", ["posix", "cmd"])
    def test_full_access_plain_reads_are_classified_read_only(
        self, command, dialect, monkeypatch
    ):
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: dialect)
        assert _Host(full_access=True)._line_is_read_only(command) is True

    @pytest.mark.parametrize(
        "command",
        [
            'echo "$(rm -rf sub)"',
            'echo "`rm made.txt`"',
            'cat "$(touch made.txt)"',
            'ls "$(mv src.txt made.txt)"',
            'echo "pre $(cp src.txt made.txt) post"',
            'grep x "$(rm src.txt)"',
            'echo "${X:=$(rm src.txt)}"',
            "head \"$(sh -c 'rm src.txt')\"",
            'printf "%s" "$(touch made.txt)"',
            'wc -l "`touch made.txt`"',
            'git status "$(touch made.txt)"',
            'echo "$((1))$(touch made.txt)"',
            'ls "a`touch made.txt`b"',
            'echo "${HOME}$(touch made.txt)"',
            'echo "$HOME"',
        ],
    )
    def test_full_access_off_windows_quoted_substitution_may_write(
        self, command, monkeypatch
    ):
        # sh expands these inside double quotes; the shell-less parse does not.
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: "posix")
        assert _Host(full_access=True)._line_is_read_only(command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "dir",
            "dir src\\sub",
            "ls -la src",
            "git status",
            "cat a.txt",
            "cat C:\\work\\a.txt",
            "git log -n 5",
        ],
    )
    def test_cmd_exe_plain_reads_stay_read_only(self, command, monkeypatch):
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: "cmd")
        assert _Host(full_access=True)._line_is_read_only(command) is True

    @pytest.mark.parametrize(
        "command",
        [
            'power"shell" -c "Get-Content -Path (ri f)"',
            '"power"shell -c "Get-Content -Path (ri f)"',
            'pow"ers"hell.exe -c "Get-Content -Path (ri f)"',
            'cat "a.txt"',
            "cat 'a.txt'",
            "dir src,sub",
            "ls src=sub",
            "dir @src",
            "ls src\tsub",
            "cat caf\u00e9.txt",
            "cat a\uff0etxt",
            'echo "$(rm -rf sub)"',
            "cat (a)",
            "git status (x)",
        ],
    )
    def test_cmd_exe_line_with_any_metacharacter_may_write(self, command, monkeypatch):
        # cmd.exe strips quotes and rewrites escapes before the program runs.
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: "cmd")
        assert _Host(full_access=True)._line_is_read_only(command) is False

    @pytest.mark.parametrize(
        "command",
        [
            'power"shell" -c Get-ChildItem',
            "pow'er'shell -c Get-ChildItem",
            '"pow"er"sh"ell -c Get-ChildItem',
        ],
    )
    @pytest.mark.parametrize("dialect", ["posix", "cmd"])
    def test_a_quote_split_powershell_name_is_never_read_only(
        self, command, dialect, monkeypatch
    ):
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: dialect)
        assert _Host(full_access=True)._line_is_read_only(command) is False

    @pytest.mark.parametrize(
        "command",
        [
            'powershell -c "Get-Content -Path (ri f)"',
            'powershell -c "Get-ChildItem,(ri f)"',
            'powershell -c "Get-Date -Format (ri f)"',
            "powershell -c \"Get-ChildItem -Path ('a'+(ri f))\"",
            "powershell -c Get-ChildItem",
            'POWERSHELL -c "Get-Content -Path (ri f)"',
            'pwsh -c "Get-Date -Format (ri f)"',
            "pwsh.exe -c Get-ChildItem",
        ],
    )
    @pytest.mark.parametrize("dialect", ["posix", "cmd"])
    def test_full_access_powershell_is_never_classified_read_only(
        self, command, dialect, monkeypatch
    ):
        # Any cmdlet can run inside a subexpression, so no PowerShell line is a read.
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: dialect)
        assert _Host(full_access=True)._line_is_read_only(command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "sort -^o made.txt src.txt",
            "sort -%OS:Windows_NT=o% made.txt src.txt",
            "find sub -dele^te",
            "find sub %OS:Windows_NT=-delete%",
            "find sub -delet%COMSPEC:~-1%",
            "find sub !DEL_FLAG!",
        ],
    )
    def test_full_access_cmd_escapes_and_expansion_may_write(
        self, command, monkeypatch
    ):
        # cmd.exe rewrites these before the program sees them.
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: "cmd")
        assert _Host(full_access=True)._line_is_read_only(command) is False

    @pytest.mark.parametrize(
        "command",
        [
            "find . {-delete,}",
            "find . {-delete,-print}",
            "sort {-o,}x f",
            "git log {--output=x,}",
            "find . -delet[e]",
            "find . -delet?",
            "git log --outpu[t]=x",
            "sort -[o] x f",
            "ls *",
        ],
    )
    @pytest.mark.parametrize("dialect", ["posix", "cmd"])
    def test_full_access_brace_and_glob_expansion_may_write(
        self, command, dialect, monkeypatch
    ):
        # sh expands these off Windows; Git's GNU tools expand their own argv on it.
        monkeypatch.setattr(shell_tools, "_pipe_dialect", lambda: dialect)
        assert _Host(full_access=True)._line_is_read_only(command) is False

    @pytest.mark.skipif(os.name == "nt", reason="needs sh to run the line")
    def test_full_access_quoted_substitution_warns_undo_cannot_restore_it(
        self, env_pre_approves, monkeypatch, tmp_path
    ):
        notes = []
        monkeypatch.setattr(
            shell_tools,
            "note_untracked",
            lambda kind, command: notes.append((kind, command)),
        )
        command = 'echo "$(touch made.txt)"'

        result = run_tool(_Host(full_access=True), command, tmp_path)

        assert result["status"] == "success", result
        assert (tmp_path / "made.txt").exists()
        assert notes == [("shell", command)]


def _validate_argv(command: str):
    """Like ``validate`` but tokenized as the tool does, so quoted values hold."""
    import shlex

    parts = shlex.split(command)
    return ShellToolsMixin._validate_command(parts[0].lower(), parts, command)


class TestStateChangingFlags:
    """Read-only-by-name commands whose flags set system state or write (#2768).

    Each must reach the confirmation prompt (TIER_CONFIRM), never run unasked.
    """

    @pytest.mark.parametrize(
        "command",
        [
            "date -s 2020-01-01",
            "date -us now",
            "date --set=2020-01-01",
            "date --se 2020-01-01",
            "date --s now",
            "date 010112002020",
            "date 0101",
            "date -u 010112002020",
            "date --d x",  # ambiguous --date/--debug: over-read, asked
            "date -x",
            "DATE -s now",
            "date /t 01-01-2020",
            "sysctl -w kern.maxfiles=1",
            "sysctl kern.maxfiles=1",
            "sysctl -n kern.x=1",
            "sysctl -p",
            "sysctl -p /tmp/evil.conf",
            "sysctl -f /tmp/evil.conf",
            "sysctl --system",
            "sysctl --load=/tmp/x",
            "sysctl -aw x=1",
            "hostname evil",
            "hostname -F /tmp/name",
            "hostname --file /tmp/name",
            "hostname -b evil",
            "hostname --boot evil",
            "ipconfig /release",
            "ipconfig /renew",
            "ipconfig -renew",
            "ipconfig /RELEASE6",
            "ipconfig /flushdns",
            "ipconfig /registerdns",
            "ipconfig /setclassid Ethernet x",
            "ipconfig /all /release",
            "file -C -m magic",
            "file -bC",
            "file --compile",
            "file --comp",
            "less -o /tmp/log file.txt",
            "less -O/tmp/log file.txt",
            "less -So/tmp/log file.txt",
            "less --log-file=/tmp/log file.txt",
            "less --LOG-FILE /tmp/log file.txt",
            "less +!touch file.txt",
            "less '+|touch' file.txt",
            "arch -arm64 ls",
            "arch -x86_64 /bin/sh",
            "arch -arch arm64 ls",
            "arch ls",
            "arch --help",
            "ARCH -arm64 ls",
            "arch '-arm64' ls",
            "sort --compress-program=gzip file",
            "sort --compress-program gzip file",
            "sort --compress-prog=gzip file",
            "sort --co=gzip file",
            "sort --co gzip file",
            "sort -n --compress-program=gzip file",
            "SORT --COMPRESS-PROGRAM=gzip file",
            "sort '--compress-program=gzip' file",
            "file -0C -m m",
            "file -0bC",
            "file -C0",
            "file -z0C x",
            "less -j5o/tmp/log file.txt",
            "less -1O /tmp/log file.txt",
            "less -k keys file.txt",
            "less -Sk keys file.txt",
            "less --lesskey-file=keys file.txt",
            "less --lesskey-src keys file.txt",
            "less --lesskey-content=x file.txt",
            "less --lessk=x file.txt",
            "less ++!touch file.txt",
            "less +G!touch file.txt",
            "more -o /tmp/log file.txt",
            "more --log-file=/tmp/log file.txt",
            "more --lesskey-content=x file.txt",
            "more +!touch file.txt",
        ],
    )
    def test_state_change_goes_to_prompt(self, command):
        result = _validate_argv(command)
        assert result is not None, command
        assert result["status"] == "error"
        assert result["tier"] == TIER_CONFIRM, result

    @pytest.mark.parametrize(
        "command",
        [
            "date",
            "date +%z",
            "date -u +%Y-%m-%dT%H:%M",
            "date -d 'next friday'",
            "date --date 'next friday' +%F",
            "date --date=@0",
            "date -dtomorrow",
            "date -r file.txt",
            "date --reference file.txt",
            "date -Iseconds",
            "date --iso-8601=ns",
            "date --rfc-3339=seconds",
            "date -R",
            "date --utc",
            "date /t",
            "date /T",
            "DATE /T",
            "sysctl -a",
            "sysctl -n machdep.cpu.brand_string",
            "sysctl -an",
            "sysctl hw.memsize hw.ncpu",
            "sysctl --all",
            "hostname",
            "hostname -s",
            "hostname -fI",
            "hostname --fqdn",
            "ipconfig",
            "ipconfig /all",
            "ipconfig -all",
            "ipconfig /displaydns",
            "ipconfig /showclassid Ethernet",
            "file x.bin",
            "file -b --mime-type x.bin",
            "less file.txt",
            "less -N -S file.txt",
            "less +100 file.txt",
            "less +G file.txt",
            "less -j5 file.txt",
            "less -pfoo file.txt",
            "less -Pprompt-o file.txt",
            "less --line-numbers file.txt",
            "more file.txt",
            "more +10 file.txt",
            "more -d file.txt",
            "arch",
            "sort file.txt",
            "sort -k2 -n file.txt",
            "sort -u -r file.txt",
            "sort -t, -k1,1 file.txt",
            "sort --check file.txt",
            "file x.bin",
            "file -0 x.bin",
            "file -m/opt/Custom.mgc x.bin",
            "file -mCustom.mgc x.bin",
            "file -e compress x.bin",
            "file -L -z x.bin",
        ],
    )
    def test_read_forms_stay_unprompted(self, command):
        assert _validate_argv(command) is None, command

    @pytest.mark.parametrize(
        "command",
        ["wmic /record:/tmp/log os get caption", "wmic /RECORD:x cpu get name"],
    )
    def test_wmic_record_writes_a_file(self, command):
        result = _validate_argv(command)
        assert result is not None
        assert result["tier"] == TIER_CONFIRM_ONCE

    def test_wmic_role_is_not_mistaken_for_record(self):
        assert _validate_argv("wmic /role:root/cimv2 os get caption") is None

    @pytest.mark.parametrize(
        "command",
        [
            "ls | date -s now",
            "date && sysctl -w x=1",
            "/usr/bin/date -s now",
            "date.exe -s now",
            "ls | arch -arm64 ls",
            "/usr/bin/arch -arm64 ls",
            "arch.exe -arm64 ls",
            "cat f | sort --compress-program=gzip",
            "cat f | sort --co gzip",
            "/usr/bin/sort --compress-program=gzip f",
            "sort.exe --compress-program=gzip f",
            "ls && file -0C -m m",
            "/usr/bin/file -0C -m m",
            "file.exe -0C -m m",
            "cat f | less -k keys",
            "/usr/bin/less --lesskey-content=x f",
            "cat f | more -o /tmp/log",
        ],
    )
    def test_guard_holds_in_pipelines_and_other_spellings(self, command):
        error = ShellToolsMixin()._validate_shell_command(command)[0]
        assert error is not None, command

    def test_every_guarded_command_is_on_the_no_prompt_list(self):
        # A guard for a command that is not on the list could never fire.
        assert set(shell_tools.STATE_CHANGING_FLAG_GUARDS) <= ALLOWED_COMMANDS


#: Entries reviewed for #2768 with no flag or operand that writes, deletes,
#: sets system state, or executes when run non-interactively. A new entry must
#: be reviewed and added here, or get a sub-guard.
_REVIEWED_PLAIN_READS = {
    "ls",
    "dir",
    "pwd",
    "cd",
    "cat",
    "head",
    "tail",
    "grep",
    "wc",
    "diff",
    "findstr",
    "stat",
    "du",
    "df",
    "whoami",
    "uname",
    "uptime",
    "lscpu",
    "lspci",
    "lsblk",
    "lsusb",
    "free",
    "nproc",
    "sw_vers",
    "system_profiler",
    "systeminfo",
    "tasklist",
    "driverquery",
    "ver",
    "which",
    "whereis",
    "basename",
    "dirname",
    "echo",
    "printf",
    "ps",
    "top",
    "jobs",
}
#: Entries guarded by a dedicated branch in ``_validate_command``.
_SUB_GUARDED = {"find", "sort", "uniq", "wmic", "powershell", "powershell.exe"}


def test_every_allowed_command_was_reviewed_for_write_flags():
    unreviewed = ALLOWED_COMMANDS - (
        _REVIEWED_PLAIN_READS
        | _SUB_GUARDED
        | set(shell_tools.STATE_CHANGING_FLAG_GUARDS)
    )
    assert not unreviewed, (
        f"{sorted(unreviewed)} added to ALLOWED_COMMANDS without a review of "
        "its flags: add a sub-guard or list it in _REVIEWED_PLAIN_READS"
    )
