"""Shapes the read-only shell checks must never wave through unasked.

Classification only: nothing here launches PowerShell, cmd.exe or wmic, and git
runs only to list a test repo's settings.
"""

import os
import shlex

import pytest

import gaia.agents.tools.shell_tools as st
from gaia.agents.tools.shell_tools import (
    TIER_CONFIRM,
    TIER_CONFIRM_ONCE,
    ShellToolsMixin,
    _outside_double_quotes,
)
from gaia.automations import checks
from gaia.security import PathValidator


def _verdict(command):
    argv = shlex.split(command, posix=True)
    return ShellToolsMixin._validate_command(argv[0].lower(), argv, command)


def _ps(body):
    return ShellToolsMixin._validate_command(
        "powershell", ["powershell", "-Command", body], f'powershell -Command "{body}"'
    )


# ── PowerShell: subexpressions and script blocks ─────────────────────────────


@pytest.mark.parametrize(
    "body",
    [
        "Get-Item (saps calc)",
        "Get-Item (ri -r -fo .)",
        "Get-Date (mshta x.hta)",
        "Get-Date -Format (sc f x)",
        "Get-Process | Where-Object { kill -n x }",
        "Get-Process | Where-Object {saps calc}",
        "Get-Item @(ni f)",
        "get-item (SAPS CALC)",
        "GET-ITEM (Saps Calc)",
        "Get-Item a,(rm f)",
        "Get-Item\t(ri f)",
        "Get-ChildItem -Path (spps -n x)",
        'Get-Item "(ri f)"',
        "Select-Object -Property {ii x}",
    ],
)
def test_powershell_subexpression_or_block_asks(body):
    error = _ps(body)
    assert error is not None, body
    assert error["tier"] == TIER_CONFIRM_ONCE


def test_parenthesis_inside_a_single_quoted_literal_is_still_a_read():
    assert _ps("Get-Item 'report (final).txt'") is None


@pytest.mark.parametrize(
    "body",
    [
        "Get-CimInstance Win32_VideoController | Format-List Name,DriverVersion",
        "Get-WmiObject Win32_Processor | Select-Object Name",
        "Get-ChildItem -Recurse -Filter *.py",
    ],
)
def test_plain_powershell_reads_still_pass(body):
    assert _ps(body) is None


# ── wmic /format and remote switches ─────────────────────────────────────────


@pytest.mark.parametrize(
    "argv",
    [
        ["wmic", "os", "get", "/format:x.xsl"],
        ["wmic", "os", "get", "/format:\\\\host\\share\\x.xsl"],
        ["wmic", "os", "get", '/format:"\\\\host\\share\\x.xsl"'],
        ["wmic", "os", "get", "/FORMAT:evil.xsl"],
        ["wmic", "os", "get", "/fo:evil.xsl"],
        ["wmic", "os", "get", "/form:csv.xsl"],
        ["wmic", "os", "get", "-format:x.xsl"],
        ["wmic", "os", "get", "/format:https://host/x.xsl"],
        ["wmic", "os", "get", "/format:"],
        ["wmic", "os", "get", "/format"],
        ["wmic", "os", "get", "/format:list:x"],
        ["wmic", "os", "get", "/format:ｘ.xsl"],
        ["wmic", "/node:otherpc", "os", "get", "caption"],
        ["wmic", "/NODE:otherpc", "os", "get", "caption"],
        ["wmic", "/user:admin", "/password:x", "os", "get", "caption"],
        ["wmic", "/authority:kerberos", "os", "get", "caption"],
        ["wmic", "/nod:otherpc", "os", "get", "caption"],
        ["wmic", "-node:otherpc", "os", "get", "caption"],
        ["wmic", "/us:admin", "os", "get", "caption"],
    ],
)
def test_wmic_stylesheet_or_remote_asks(argv):
    error = ShellToolsMixin._validate_command("wmic", argv, " ".join(argv))
    assert error is not None, argv
    assert error["tier"] == TIER_CONFIRM_ONCE


@pytest.mark.parametrize(
    "argv",
    [
        ["wmic", "os", "get", "caption"],
        ["wmic", "cpu", "get", "name", "/format:list"],
        ["wmic", "cpu", "get", "name", "/FORMAT:CSV"],
        ["wmic", "cpu", "get", "name", "/format:value"],
        ["wmic", "cpu", "get", "name", '/format:"table"'],
    ],
)
def test_wmic_builtin_formats_stay_reads(argv):
    assert ShellToolsMixin._validate_command("wmic", argv, " ".join(argv)) is None


# ── uniq: end of options ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "command",
    [
        "uniq in -- -out",
        "uniq -- in -out",
        "uniq -c in -- --out",
        "uniq -- in out",
        "uniq in out",
        "uniq -- - -out",
        "uniq -f 1 in -- -out",
    ],
)
def test_uniq_second_operand_after_double_dash_asks(command):
    error = _verdict(command)
    assert error is not None, command
    assert error["tier"] == TIER_CONFIRM


@pytest.mark.parametrize("command", ["uniq in", "uniq -c in", "uniq -- in", "uniq"])
def test_uniq_single_input_stays_a_read(command):
    assert _verdict(command) is None


# ── cmd.exe caret-escaped quotes ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "line",
    [
        'echo ^"&calc&^"',
        'echo ^"&&calc&&^"',
        'echo "a" ^" &calc"',
        'type x ^">out^"',
        'echo ^"<in^"',
    ],
)
def test_caret_quote_does_not_hide_operators(line):
    scanned = _outside_double_quotes(line)
    assert any(op in scanned for op in "&<>"), scanned


@pytest.mark.parametrize(
    "line",
    ['echo ^"&calc&^"', 'echo ^"&&calc&&^"', 'findstr ^">x^" f'],
)
def test_caret_quote_line_is_refused_before_it_runs(line):
    _, error = st._parse_line(line)
    assert error is not None and error.get("shell_operators"), line


@pytest.mark.parametrize(
    "line",
    ['gh api "issues?a=1&b=2"', 'findstr "a^&b" notes.txt', 'echo "x>y"'],
)
def test_operators_inside_real_quotes_stay_data(line):
    _, error = st._parse_line(line)
    assert error is None, line


# ── git in a repo whose own config names a program ───────────────────────────


class _Grants:
    def __init__(self, names):
        self._names = frozenset(names)

    def binaries(self):
        return self._names


class _Host(ShellToolsMixin):
    def __init__(self, root, granted=()):
        self.path_validator = PathValidator(allowed_paths=[str(root)])
        self._granted_binaries = _Grants(granted)

    def full_access_active(self):
        return False


def _repo(root, config):
    git = root / ".git"
    (git / "objects").mkdir(parents=True)
    (git / "refs").mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "config").write_text(config)
    return root


_PLAIN = "[core]\n\trepositoryformatversion = 0\n\tbare = false\n"


@pytest.fixture(autouse=True)
def _absolute_path_entries_only(monkeypatch):
    entries = os.environ.get("PATH", "").split(os.pathsep)
    monkeypatch.setenv(
        "PATH", os.pathsep.join(e for e in entries if e and os.path.isabs(e))
    )


@pytest.mark.parametrize(
    "config",
    [
        "[core]\n\tfsmonitor = ./hook\n",
        "[CORE]\n\tFSMonitor = ./hook\n",
        '[diff "x"]\n\ttextconv = ./conv\n',
        "[diff]\n\texternal = ./ext\n",
        "[gpg]\n\tprogram = ./sign\n",
        "[include]\n\tpath = elsewhere\n",
        "[core] fsmonitor = ./hook\n",
        "[core]\n\tfsmonitor\t=\t./hook ; trailing\n",
    ],
)
@pytest.mark.parametrize(
    "command",
    [
        "git status",
        "git diff",
        "git show HEAD",
        "git blame f.txt",
        "git log --oneline",
        "git --no-pager status",
        "git -C . status",
        "git -P diff",
    ],
)
def test_granted_git_in_a_program_naming_repo_asks(tmp_path, config, command):
    repo = _repo(tmp_path, config)
    host = _Host(repo, granted={"git"})
    args = {"command": command, "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is False
    error, _ = host._line_verdict(command, str(repo))
    assert error is not None and error["tier"] == TIER_CONFIRM


def test_git_reached_through_cd_or_dash_c_is_judged_where_it_runs(tmp_path):
    (tmp_path / "plain").mkdir()
    plain = _repo(tmp_path / "plain", _PLAIN)
    (plain / "sub").mkdir()
    _repo(plain / "sub", "[core]\n\tfsmonitor = ./hook\n")
    host = _Host(tmp_path, granted={"git"})
    for command in ("cd sub && git status", "git -C sub status"):
        error, _ = host._line_verdict(command, str(plain))
        assert error is not None and error["tier"] == TIER_CONFIRM, command


@pytest.mark.parametrize(
    "command", ["git --git-dir=elsewhere status", "git -c core.pager=x log"]
)
def test_git_reading_another_repo_or_setting_is_not_waved_through(tmp_path, command):
    repo = _repo(tmp_path, _PLAIN)
    host = _Host(repo, granted={"git"})
    args = {"command": command, "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is False


@pytest.mark.parametrize("command", ["git status", "git diff", "git log --oneline"])
def test_granted_git_in_a_plain_repo_still_runs_unasked(tmp_path, command):
    repo = _repo(tmp_path, _PLAIN)
    host = _Host(repo, granted={"git"})
    error, _ = host._line_verdict(command, str(repo))
    assert error is None, error
    args = {"command": command, "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is True


class _BlanketConsole:
    full_access = False
    auto_approve_gated_tools = True


@pytest.mark.parametrize("command", ["git status", "git diff", "git show HEAD"])
def test_blanket_preapproval_does_not_run_git_in_a_program_naming_repo(
    tmp_path, command
):
    """No person stands behind GAIA_AUTO_APPROVE_TOOLS, so the prompt is a refusal."""
    repo = _repo(tmp_path, "[core]\n\tfsmonitor = ./hook\n")
    host = _Host(repo)
    host.console = _BlanketConsole()
    args = {"command": command, "working_directory": str(repo)}
    assert host.policy_refusal_for_call("run_shell_command", args) is not None


def test_blanket_preapproval_still_runs_git_in_a_plain_repo(tmp_path):
    repo = _repo(tmp_path, _PLAIN)
    host = _Host(repo)
    host.console = _BlanketConsole()
    args = {"command": "git status", "working_directory": str(repo)}
    assert host.policy_refusal_for_call("run_shell_command", args) is None


def test_data_only_keys_tools_write_keep_a_repo_plain(tmp_path):
    """gh, VS Code and actions/checkout write these; none names a program."""
    repo = _repo(
        tmp_path,
        _PLAIN
        + '[branch "feat"]\n\tgh-merge-base = main\n\tgithub-pr-owner-number = a#b#1\n'
        + '[http "https://github.com/"]\n\textraheader = AUTHORIZATION: basic x\n',
    )
    host = _Host(repo, granted={"git"})
    args = {"command": "git status", "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is True


#: What gh, git-lfs, submodules, sparse checkout and everyday settings write.
_EVERYDAY = (
    _PLAIN
    + "\tsparseCheckout = true\n\tuntrackedCache = true\n\thooksPath = .githooks\n"
    + "\tfsmonitor = false\n"
    + '[remote "origin"]\n\turl = https://github.com/amd/gaia.git\n'
    + "\tgh-resolved = base\n"
    + '[submodule "vendor/x"]\n\turl = https://example.invalid/x.git\n'
    + "\tactive = true\n"
    + "[lfs]\n\trepositoryformatversion = 0\n"
    + '[lfs "https://example.invalid/x.git/info/lfs"]\n\taccess = basic\n'
    + "[maintenance]\n\tauto = false\n\tstrategy = incremental\n"
    + "[commit]\n\tgpgsign = true\n[pull]\n\tff = only\n"
    + '[http "x"]\n\tproxy = http://proxy.invalid:8080\n'
    + "[pager]\n\tbranch = false\n[alias]\n\tst = status -sb\n"
)


@pytest.mark.parametrize("command", ["git status", "git log --oneline", "git diff"])
def test_an_everyday_repo_config_runs_granted_reads_unasked(tmp_path, command):
    repo = _repo(tmp_path, _EVERYDAY)
    assert st._git_repo_config_is_plain(str(repo))
    host = _Host(repo, granted={"git"})
    args = {"command": command, "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is True


@pytest.mark.parametrize(
    "extra",
    [
        "[core]\n\tfsmonitor = ./hook\n",
        "[Core]\n\tFsMonitor = ./hook\n",
        "[core]\n\tfsmonitor = true\n",
        "[core]\n\tfsmonitor\n",
        '[core]\n\tfsmonitor = "false;./hook"\n',
        '[core]\n\tfsmonitor = "0#"./hook\n',
        '[core]\n\tfsmonitor = ./ho\\"ok\\"\n',
        "[core] fsmonitor = ./hook\n",
        "[core]\n\tpager = ./pager\n",
        "[core]\n\tsshCommand = ./ssh\n",
        "[core]\n\taskPass = ./ask\n",
        "[core]\n\tgitProxy = ./proxy\n",
        "[core]\n\talternateRefsCommand = ./refs\n",
        "[core]\n\teditor = ./edit\n",
        "[pager]\n\tlog = ./pager\n",
        "[log]\n\tshowSignature = true\n",
        "[log]\n\tshowSignature\n",
        "[diff]\n\texternal = ./ext\n",
        '[diff "x"]\n\ttextconv = ./conv\n',
        '[diff "x"]\n\tcommand = ./cmd\n',
        '[merge "x"]\n\tdriver = ./merge\n',
        '[filter "x"]\n\tsmudge = ./smudge\n',
        '[filter "lfs"]\n\tprocess = git-lfs filter-process\n',
        "[gpg]\n\tprogram = ./sign\n",
        '[gpg "ssh"]\n\tprogram = ./sign\n',
        '[gpg "ssh"]\n\tdefaultKeyCommand = ./key\n',
        "[include]\n\tpath = elsewhere\n",
        '[includeIf "gitdir:/x/"]\n\tpath = elsewhere\n',
        "[credential]\n\thelper = ./cred\n",
        '[credential "https://x"]\n\thelper = ./cred\n',
        "[protocol]\n\tallow = always\n",
        '[remote "origin"]\n\tuploadpack = ./up\n',
        '[difftool "x"]\n\tcmd = ./tool\n',
        "[sequence]\n\teditor = ./edit\n",
        "[interactive]\n\tdiffFilter = ./filter\n",
        '[trailer "x"]\n\tcommand = ./trail\n',
        "[alias]\n\tlg = !./evil\n",
        '[alias]\n\tlg = "!./evil"\n',
        '[submodule "x"]\n\tupdate = !./evil\n',
    ],
)
def test_each_program_naming_key_asks(tmp_path, extra):
    repo = _repo(tmp_path, _EVERYDAY + extra)
    assert not st._git_repo_config_is_plain(str(repo))
    host = _Host(repo, granted={"git"})
    args = {"command": "git status", "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is False


@pytest.mark.parametrize(
    "extra",
    [
        "[core]\n\tfsmonitor = false\n",
        '[core]\n\tfsmonitor = "false"\n',
        "[core]\n\tfsmonitor = OFF\n",
        "[core]\n\tfsmonitor = fal\\\nse\n",
        "[core]\n\tfsmonitor =\n",
        "[log]\n\tshowSignature = no\n",
    ],
)
def test_a_listed_key_set_to_false_stays_plain(tmp_path, extra):
    """The value is the one git reads: quotes and line continuations undone."""
    assert st._git_repo_config_is_plain(str(_repo(tmp_path, _PLAIN + extra)))


@pytest.mark.parametrize(
    "config",
    ["[core\n\tfsmonitor = false\n", "[core]\n\tfsmonitor = fals\\e\n"],
)
def test_a_config_git_cannot_read_asks(tmp_path, config):
    assert not st._git_repo_config_is_plain(str(_repo(tmp_path, config)))


def test_without_git_on_path_a_repo_with_config_asks(tmp_path, monkeypatch):
    repo = _repo(tmp_path, _PLAIN)
    monkeypatch.setattr(checks, "program_on_path", lambda name: None)
    assert not st._git_repo_config_is_plain(str(repo))


class _PosixOs:
    """``os`` as the PATH lookup sees it on Linux and macOS."""

    name = "posix"

    def __getattr__(self, attr):
        return getattr(os, attr)


def test_git_with_no_extension_is_found_on_a_posix_path(tmp_path, monkeypatch):
    """Linux and macOS name it plain ``git``; missing it would make every repo ask."""
    repo = _repo(tmp_path / "repo", _PLAIN)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    git = bin_ / "git"
    git.write_text("#!/bin/sh\n")
    git.chmod(0o755)
    monkeypatch.setattr(checks, "os", _PosixOs())
    monkeypatch.setenv("PATH", str(bin_))
    seen = []

    def _entries(path, found):
        seen.append(found)
        return []

    monkeypatch.setattr(st, "_git_config_entries", _entries)
    assert st._git_repo_config_is_plain(str(repo))
    assert seen == [str(git)]


def test_a_git_planted_in_the_working_folder_is_not_the_one_run(tmp_path, monkeypatch):
    repo = _repo(tmp_path, _PLAIN)
    (repo / "git.exe").write_text("")
    (repo / "git").write_text("")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PATH", str(repo) + os.pathsep + "." + os.pathsep + "bin")
    assert not st._git_repo_config_is_plain(str(repo))


@pytest.mark.parametrize(
    "hook_name",
    ["post-index-change", "post-index-change.exe", "fsmonitor-watchman"],
)
def test_repo_with_read_triggered_git_hook_asks(tmp_path, hook_name):
    repo = _repo(tmp_path, _PLAIN)
    hooks_dir = repo / ".git" / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    (hooks_dir / hook_name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    assert not st._git_repo_config_is_plain(str(repo))
    host = _Host(repo, granted={"git"})
    args = {"command": "git status", "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is False
    error, _ = host._line_verdict("git status", str(repo))
    assert error is not None and error["tier"] == TIER_CONFIRM


@pytest.mark.parametrize("hook_name", ["pre-commit", "pre-push", "commit-msg"])
def test_repo_with_commit_or_push_hooks_only_stays_plain_for_reads(tmp_path, hook_name):
    repo = _repo(tmp_path, _PLAIN + "\thooksPath = .husky/_\n")
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    (repo / ".git" / "hooks" / hook_name).write_text("#!/bin/sh\nexit 0\n")
    husky = repo / ".husky" / "_"
    husky.mkdir(parents=True)
    (husky / hook_name).write_text("#!/bin/sh\nexit 0\n")

    assert st._git_repo_config_is_plain(str(repo))
    host = _Host(repo, granted={"git"})
    args = {"command": "git status", "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is True


def test_repo_with_tilde_hooks_path_is_expanded_and_checked(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    hooks_dir = fake_home / "shared-hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "post-index-change").write_text("#!/bin/sh\nexit 0\n")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    repo = _repo(tmp_path / "repo", _PLAIN + "\thooksPath = ~/shared-hooks\n")
    assert not st._git_repo_config_is_plain(str(repo))


def test_repo_with_hooks_path_pointing_to_active_hook_asks(tmp_path):
    repo = _repo(tmp_path, _PLAIN + "\thooksPath = tools/hooks\n")
    hooks_dir = repo / "tools" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "post-index-change").write_text(
        "#!/bin/sh\nexit 0\n", encoding="utf-8"
    )

    assert not st._git_repo_config_is_plain(str(repo))
    host = _Host(repo, granted={"git"})
    args = {"command": "git status", "working_directory": str(repo)}
    assert host.skill_grant_covers_call("run_shell_command", args) is False
    error, _ = host._line_verdict("git status", str(repo))
    assert error is not None and error["tier"] == TIER_CONFIRM


def test_repo_with_only_sample_hooks_and_docs_stays_plain(tmp_path):
    repo = _repo(tmp_path, _PLAIN + "\thooksPath = tools/hooks\n")
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    (repo / ".git" / "hooks" / "post-index-change.sample").write_text("#!/bin/sh\n")
    hooks_dir = repo / "tools" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "README.md").write_text("Put git hooks here.\n", encoding="utf-8")

    assert st._git_repo_config_is_plain(str(repo))
