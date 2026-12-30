# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Shell Tools Mixin for Chat Agent.

Provides shell command execution capabilities for file operations and system queries.
"""

import base64
import binascii
import contextlib
import dataclasses
import fnmatch
import functools
import ipaddress
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from gaia import package_manager_errors, program_lookup
from gaia.agents.base import workspace_sandbox
from gaia.agents.base.call_risk import (
    DESTRUCTIVE,
    NEEDS_PERSON_ARG,
    RISK_NOTE_ARG,
    shell_command_risk,
)
from gaia.agents.base.checks import (
    attach_check,
    check_from_command,
    command_check_label,
)
from gaia.agents.base.command_wrappers import command_starts, unwrap_command_argv
from gaia.agents.base.denied_effects import (
    COMPUTED_PATH,
    NETWORK,
    PATH,
    PROGRAM_NOT_FOUND,
    UNATTENDED_REFUSAL,
    creates_a_link,
    deletes_a_path,
    effects_of_shell_command,
    is_cloud_metadata_host,
)
from gaia.agents.base.errors import exit_error
from gaia.agents.base.file_snapshots import SnapshotError, before_change, note_untracked
from gaia.agents.base.live_output import LiveOutput
from gaia.agents.base.verification import (
    EXECUTED_KEY,
    NOT_EXECUTED,
    OUT_OF_TIME,
    TIME_LIMIT_CUT_RUN,
    cut_by_time_limit,
    time_capped,
)
from gaia.agents.tools.command_timeouts import (
    MAX_COMMAND_TIMEOUT,
    TIMEOUT_CLASSES,
    resolve_timeout,
    terminate_process_tree,
)
from gaia.agents.tools.desktop_terminal import DesktopTerminal, TerminalRunFailed
from gaia.agents.tools.fetcher_args import destinations as fetch_destinations
from gaia.agents.tools.package_installs import (
    install_refusal_hint,
    system_install_target,
)
from gaia.agents.tools.shell_deletes import (
    MAX_SHELL_DELETE_COPY_BYTES,
    delete_operands,
    split_exact,
)
from gaia.agents.tools.shell_session import ShellSession
from gaia.agents.tools.workspace_paths import _workspace_default, _workspace_target
from gaia.canonical_path import (
    UncheckablePathError,
    canonical_path,
    is_off_this_pc,
    join_under,
)
from gaia.env import child_env
from gaia.tool_cancellation import tool_cancelled

logger = logging.getLogger(__name__)

#: Shell control flow. Outside full access commands run directly rather than
#: through a shell, so these are not binaries that could be allowed — they
#: cannot run at all, and exec reports them as a missing file, which sends the
#: agent looking for a path problem that does not exist. Full access hands a
#: line that uses them to the shell whole.
SHELL_KEYWORDS = frozenset(
    {
        "for",
        "while",
        "until",
        "do",
        "done",
        "if",
        "then",
        "elif",
        "else",
        "fi",
        "case",
        "esac",
        "select",
        "function",
        "coproc",
        "{",
        "}",
        "[[",
    }
)

#: ``wait_for_condition`` bounds. The maximum wait is a ceiling, not a default:
#: a wait that could run unbounded is the spinning the primitive replaces.
WAIT_DEFAULT_TIMEOUT = 120
WAIT_MAX_TIMEOUT = 600
WAIT_DEFAULT_POLL_INTERVAL = 5
#: Poll floor. At 5s the probe rate stays near the 10-commands-per-minute shell
#: rate limit the wait is exempt from (it counts as one command, not one per poll).
WAIT_MIN_POLL_INTERVAL = 5
WAIT_MAX_POLL_INTERVAL = 60
#: A predicate is a quick check, not the work. Each probe is capped here, and by
#: whatever is left of the deadline.
WAIT_PROBE_TIMEOUT = 30

#: How often a running command is checked against the cancel signal. Short
#: enough that Stop feels immediate, long enough to cost nothing over 30 minutes.
CANCEL_POLL_SECONDS = 0.5

# The no-prompt list: what a blanket pre-approval may run — not the set of
# commands that exist.
#
# ``run_shell_command`` is confirmation-gated, so interactively every call is
# shown to the user. A command that is not on this list is not refused; it is
# shown the same way and runs if approved (``TIER_CONFIRM``). Membership buys
# one thing: running under ``GAIA_AUTO_APPROVE_TOOLS`` or
# ``auto_approve_gated_tools``, which refuse everything else. An allowlist used
# as a refusal list makes the agent unable to do ordinary work its user is
# sitting right there to approve.
#
# So the bar for adding an entry is "safe to run unattended, every time, with
# arguments nobody reviewed", which in practice still means read-only.
ALLOWED_COMMANDS = {
    # File listing and navigation (READ-ONLY)
    "ls",
    "dir",
    "pwd",
    "cd",
    # File content viewing (READ-ONLY)
    "cat",
    "head",
    "tail",
    "more",
    "less",
    # Text processing (READ-ONLY)
    "grep",
    "find",
    "wc",
    "sort",
    "uniq",
    "diff",
    "findstr",  # Windows grep equivalent
    # File information (READ-ONLY)
    "file",
    "stat",
    "du",
    "df",
    # System information (READ-ONLY) - cross-platform
    "whoami",
    "hostname",
    "uname",
    "date",
    "uptime",
    # Linux/macOS system information (READ-ONLY)
    "lscpu",  # CPU information
    "lspci",  # PCI devices (GPU, etc.)
    "lsblk",  # Block devices
    "lsusb",  # USB devices
    "free",  # Memory usage
    "nproc",  # Number of processors
    "arch",  # Architecture
    "sysctl",  # macOS system info
    "sw_vers",  # macOS version
    "system_profiler",  # macOS hardware info
    # Windows system information (READ-ONLY)
    "systeminfo",  # Comprehensive system/hardware info
    "wmic",  # WMI queries (subcommands checked separately)
    "powershell",  # PowerShell (cmdlets checked separately)
    "powershell.exe",  # PowerShell alias
    "tasklist",  # Process list (Windows equivalent of ps)
    "ipconfig",  # Network configuration
    "driverquery",  # Installed driver information
    "ver",  # Windows version
    # Path utilities
    "which",
    "whereis",
    "basename",
    "dirname",
    # Safe output
    "echo",
    "printf",
    # Process information (READ-ONLY)
    "ps",
    "top",
    "jobs",
    # `git` is deliberately NOT here. It has a full three-tier policy in
    # gaia.skills.binaries instead, and that policy carries its own
    # ungranted read-only floor (`BinaryPolicy.ungranted`) — the same
    # subcommands this list used to allow. One table describes the binary.
}

# Actions/predicates that turn otherwise read-only commands into a write,
# delete, or arbitrary-command-execution primitive. The whitelist only checks
# the command NAME, so these must be inspected explicitly or an allowed command
# (find/sort/uniq) becomes a bypass (CWE-184).
#
# find: -exec/-execdir/-ok/-okdir run any binary (incl. ones NOT in
# ALLOWED_COMMANDS); -delete removes files; -fprint/-fprintf/-fls write files.
# The read-only predicates (-print/-print0/-printf/-ls/-name/-type/…) are fine.
DANGEROUS_FIND_ACTIONS = {
    "-exec",
    "-execdir",
    "-ok",
    "-okdir",
    "-delete",
    "-fprint",
    "-fprint0",
    "-fprintf",
    "-fls",
}


def _long_flag_matches(token: str, full: str) -> bool:
    """True when *token* is ``--name`` or ``--name=…`` spelling *full* or a prefix of it."""
    name = token.split("=", 1)[0]
    return len(name) > 2 and full.startswith(name)


#: ``date`` flags that only choose what is printed; ``-d``/``-f``/``-r`` read
#: their value, and ``-I`` takes an optional attached one.
_DATE_VALUE_SHORT = frozenset("dfr")
_DATE_LONG_VALUE = ("--date", "--file", "--reference")
_DATE_LONG_FLAGS = (
    "--date",
    "--debug",
    "--file",
    "--iso-8601",
    "--reference",
    "--resolution",
    "--rfc-3339",
    "--rfc-email",
    "--universal",
    "--utc",
    "--help",
    "--version",
)


def _date_sets_clock(parts: list) -> Optional[str]:
    """Why ``date`` *parts* sets the clock, or None for a read."""
    skip_next = False
    for part in parts[1:]:
        if skip_next:
            skip_next = False
            continue
        if part.lower() == "/t":
            # cmd's `date /t` only prints; GNU date rejects it as an operand.
            continue
        if part.startswith("--"):
            name = part.split("=", 1)[0]
            matches = [f for f in _DATE_LONG_FLAGS if _long_flag_matches(part, f)]
            if name in matches:
                matches = [name]
            if len(matches) != 1:
                # Unknown, ambiguous, or an abbreviation of --set.
                return f"date '{part}' can set the system clock"
            if matches[0] in _DATE_LONG_VALUE and "=" not in part:
                skip_next = True
            continue
        if part.startswith("-") and part != "-":
            for i, letter in enumerate(part[1:]):
                if letter == "s":
                    return "date -s sets the system clock"
                if letter in _DATE_VALUE_SHORT:
                    skip_next = i == len(part) - 2
                    break
                if letter == "I":
                    break
                if letter not in "uR":
                    return f"date '{part}' can set the system clock"
            continue
        if not part.startswith("+"):
            # An operand that is not a +FORMAT is a new date to set.
            return f"date '{part}' sets the system clock"
    return None


#: ``sysctl`` letters that only read (Linux procps and BSD/macOS).
_SYSCTL_READ_LETTERS = frozenset("aAbdehiNnoqxX")
_SYSCTL_READ_LONG = ("--all", "--binary", "--ignore", "--names", "--values", "--quiet")


def _sysctl_writes(parts: list) -> Optional[str]:
    """Why ``sysctl`` *parts* changes kernel state, or None for a read."""
    for part in parts[1:]:
        if part.startswith("--"):
            if not any(_long_flag_matches(part, f) for f in _SYSCTL_READ_LONG):
                return f"sysctl '{part}' can write or load kernel settings"
        elif part.startswith("-") and part != "-":
            if not set(part[1:]) <= _SYSCTL_READ_LETTERS:
                return f"sysctl '{part}' can write or load kernel settings"
        elif "=" in part:
            return f"sysctl '{part}' sets a kernel setting"
    return None


_HOSTNAME_READ_LETTERS = frozenset("aAdfhiIsVy")
_HOSTNAME_READ_LONG = (
    "--alias",
    "--all-fqdns",
    "--all-ip-addresses",
    "--domain",
    "--fqdn",
    "--help",
    "--ip-address",
    "--long",
    "--short",
    "--version",
    "--yp",
    "--nis",
)


def _hostname_sets(parts: list) -> Optional[str]:
    """Why ``hostname`` *parts* renames this machine, or None for a read."""
    for part in parts[1:]:
        if part.startswith("--"):
            if not any(_long_flag_matches(part, f) for f in _HOSTNAME_READ_LONG):
                return f"hostname '{part}' can rename this machine"
        elif part.startswith("-") and part != "-":
            if not set(part[1:]) <= _HOSTNAME_READ_LETTERS:
                return f"hostname '{part}' can rename this machine"
        else:
            return f"hostname '{part}' renames this machine"
    return None


#: ``ipconfig`` switches that only display; /release, /renew, /flushdns,
#: /registerdns and /setclassid change network state.
_IPCONFIG_READ_SWITCHES = frozenset(
    {"all", "displaydns", "allcompartments", "showclassid", "showclassid6", "?"}
)


def _ipconfig_changes_network(parts: list) -> Optional[str]:
    """Why ``ipconfig`` *parts* changes network state, or None for a read."""
    for part in parts[1:]:
        if part.startswith(("/", "-")) and part.lstrip("/-").lower() not in (
            _IPCONFIG_READ_SWITCHES
        ):
            return f"ipconfig '{part}' changes network configuration"
    return None


#: ``file`` short options whose value is the rest of the cluster or the next word.
_FILE_VALUE_LETTERS = frozenset("eFfmP")


def _file_compiles_magic(parts: list) -> Optional[str]:
    """Why ``file`` *parts* writes a compiled magic file, or None for a read."""
    for part in parts[1:]:
        if part.startswith("--"):
            if len(part.split("=", 1)[0]) > 3 and _long_flag_matches(part, "--compile"):
                return "file --compile writes a compiled magic file"
        elif part.startswith("-"):
            for letter in part[1:]:
                if letter == "C":
                    return "file -C writes a compiled magic file"
                if letter in _FILE_VALUE_LETTERS:
                    break
    return None


#: ``less`` short options whose value is the rest of the cluster or the next word.
_LESS_VALUE_LETTERS = frozenset('pPtTD"')
#: ``less`` long options that write a log file or load key bindings, which can
#: set LESSOPEN and so run a program.
_LESS_LONG_WRITES_OR_RUNS = (
    "--log-file",
    "--lesskey-file",
    "--lesskey-src",
    "--lesskey-content",
)
#: ``+N``, ``+G`` and ``+Ng`` only move to a line.
_LESS_GOTO_LINE = re.compile(r"\+\d*[gG]?")


def _less_writes_or_runs(parts: list) -> Optional[str]:
    """Why ``less``/``more`` *parts* writes a log file or runs a command, or None.

    ``more`` is checked too because on macOS it is ``less``.
    """
    for part in parts[1:]:
        if part.startswith("--"):
            lowered = part.lower()
            if any(_long_flag_matches(lowered, f) for f in _LESS_LONG_WRITES_OR_RUNS):
                return f"'{part}' writes a log file or loads key bindings"
        elif part.startswith("-") and part != "-":
            for letter in part[1:]:
                if letter in "oOk":
                    return f"'{part}' writes a log file or loads key bindings"
                if letter in _LESS_VALUE_LETTERS:
                    break
        elif part.startswith("+") and not _LESS_GOTO_LINE.fullmatch(part):
            # A +command can be '!' or '|', which runs a shell command.
            return f"'{part}' runs a pager command at startup"
    return None


def _arch_runs_program(parts: list) -> Optional[str]:
    """Why ``arch`` *parts* runs another program, or None for bare ``arch``.

    On macOS ``arch -arm64 <cmd>`` runs *cmd*; only the bare read is unasked.
    """
    if len(parts) > 1:
        return f"arch '{parts[1]}' can run another program"
    return None


#: Read-only-by-name commands with flags or operands that write, set system
#: state, or run something. Each returns why, or None for a plain read.
STATE_CHANGING_FLAG_GUARDS = {
    "date": _date_sets_clock,
    "sysctl": _sysctl_writes,
    "hostname": _hostname_sets,
    "ipconfig": _ipconfig_changes_network,
    "file": _file_compiles_magic,
    "less": _less_writes_or_runs,
    "more": _less_writes_or_runs,
    "arch": _arch_runs_program,
}

# How a blocked command is blocked. Mirrors the three tiers in
# ``gaia.skills.binaries`` (ALLOW / CONFIRM / REFUSE), spelled locally so this
# module keeps its light import.
#
# REFUSE is for escalations a single yes/no prompt cannot honestly describe:
# base64-encoded PowerShell, a git option that runs a script behind a
# ``status``-looking subcommand, a granted CLI's credential-printing action.
# Asking about those trains a user to click yes on something the prompt text
# misrepresents.
#
# CONFIRM is everything else that is not a read: `git commit`, `npm test`,
# `rm file`. The user is shown the exact command and answers y / n / always.
# These MUST NOT be refused here — refusing a command that would run on
# approval is the dead end this tier exists to remove.
#
# Only an explicit TIER_CONFIRM reaches the prompt. A block with no tier is
# refused, so a guard that forgets to say which tier it is fails closed.
TIER_CONFIRM = "confirm"
TIER_REFUSE = "refuse"

# CONFIRM_ONCE is what GAIA's own checks would otherwise refuse: a command they
# cannot inspect, one that publishes, one that reaches outside the project.
# The user is shown the exact line and a risk note, may approve it once (never
# "always"), and the line then runs exactly as shown through the shell. REFUSE
# is left for what a prompt cannot show honestly — text that runs as something
# other than what it reads as — and for destructive or never-grantable targets.
TIER_CONFIRM_ONCE = "confirm_once"

#: Closes the hint of a command refused on its text. The agent relays tool
#: text, so it must rule out an approval that is never coming.
NOT_APPROVABLE = (
    "Nothing ran, and no approval can change that: GAIA will not run this "
    "command as written, so never ask the user to approve it."
)

#: The hint for an action GAIA is not permitted to take at all.
REFUSED_HINT = (
    "Tell the user GAIA is not permitted to do this, and give them the exact "
    "command so they can run it themselves if they want to. Do not reach the "
    "same result another way."
)

#: The risk notes a CONFIRM_ONCE prompt carries, chosen by what tripped it.
NOTE_UNINSPECTABLE = (
    "Can run any code with your permissions — GAIA can't inspect this command."
)
NOTE_PUSH = "Sends your commits to the remote repository."
NOTE_CREDENTIAL = "Prints your GitHub sign-in token into the conversation."

#: Told to the model whenever a search ran with credential files left out.
SKIPPED_CREDENTIALS_NOTE = (
    "Credential files (.env, secrets.json, *.pem, *.key and the like) are left "
    "out of recursive searches; their contents cannot be searched."
)


def outside_note(path: str) -> str:
    """The risk note for a command that reaches *path*, outside the project."""
    return f"Reads or changes files outside this project: {path}."


_DRIVE_PATH_RE = re.compile(r"^[a-zA-Z]:[\\/]")


def _escapes_project(token: str) -> bool:
    """True when *token* names a path that can leave the project, read lexically."""
    if token.startswith(("/", "\\")) or _DRIVE_PATH_RE.match(token):
        return True
    return ".." in re.split(r"[\\/]", token)


def _policy_note(policy: Any, argv: list) -> str:
    """The risk note for a call *policy* refuses, by what that call does."""
    words = [token.lower() for token in argv[1:] if not token.startswith("-")]
    if policy.binary == "git" and words[:1] == ["push"]:
        return NOTE_PUSH
    if policy.binary == "gh" and words[:1] == ["auth"]:
        return NOTE_CREDENTIAL
    if not policy.remote_operands:
        for token in argv[1:]:
            value = token.split("=", 1)[-1] if token.startswith("-") else token
            if value and _escapes_project(value):
                return outside_note(value)
    return NOTE_UNINSPECTABLE


#: ``git push`` spellings that overwrite or delete what is on the remote.
_GIT_PUSH_DESTROYS = frozenset(
    {"--force", "--force-with-lease", "--mirror", "--delete", "--prune"}
)


def _destroys(argv: list) -> bool:
    """True when *argv* deletes or discards work — never offered, even once."""
    if not argv:
        return False
    if shell_command_risk(shlex.join(argv)) == DESTRUCTIVE:
        return True
    program = os.path.basename(argv[0]).lower().removesuffix(".exe")
    words = [token.lower() for token in argv[1:] if not token.startswith("-")]
    flags = [token.lower() for token in argv[1:] if token.startswith("-")]
    if program == "git" and "push" in words:
        if any(flag.split("=", 1)[0] in _GIT_PUSH_DESTROYS for flag in flags):
            return True
        # A short cluster carrying -f or -d (``-fu``) forces or deletes.
        if any(
            not flag.startswith("--") and ("f" in flag[1:] or "d" in flag[1:])
            for flag in flags
        ):
            return True
        # ``+ref`` forces; ``:ref`` deletes the remote ref.
        return any(word.startswith(("+", ":")) for word in words)
    if program == "gh":
        if "delete" in words:
            return True
        joined = " ".join(token.lower() for token in argv[1:])
        return bool(re.search(r"(?:-x|--method)[ =]?delete\b", joined))
    return False


#: Characters that make text read differently from what it runs: control
#: characters, bidirectional overrides, zero-width and invisible marks, and
#: spaces or line breaks the shell does not split on.
_MISLEADING_CHARS_RE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\xa0\xad\u061c\u115f\u1160\u1680\u180e"
    "\u2000-\u200f\u2028-\u202f\u205f-\u2064\u2066-\u206f\u3000\u3164"
    "\ufeff\uffa0]"
)

#: Where one command can sit inside another's text: separators, quotes,
#: substitutions. Splitting on all of them over-reads a line, which is the
#: safe direction for finding something that must never run.
_EMBEDDED_SPLIT_RE = re.compile(r"\$\(|[;&|`()'\"\r\n]")

_ENCODED_PS_RE = re.compile(
    r"(?:^|\s)[-/](?:e|ec|ea|enc|encod\w*)(?=$|[\s:=])", re.IGNORECASE
)


def _hard_if_unofferable(error: Dict[str, Any], command: str) -> Dict[str, Any]:
    """*error* as a hard refusal when its one-time line may not be offered."""
    reason = _one_time_hard_reason(command)
    if not reason:
        return error
    hint = (
        _FIRST_LINE_ONLY_HINT
        if reason == _FIRST_LINE_ONLY
        else (
            "Tell the user the exact command and why it is blocked, so they can "
            "run it themselves if they want to."
        )
    )
    return {
        **error,
        "tier": TIER_REFUSE,
        "error": f"Not offered: `{command}` cannot be approved, because {reason}.",
        "hint": hint,
    }


#: cmd.exe stops at the first line break, so the rest of the text never runs.
_FIRST_LINE_ONLY = (
    "it has more than one line, and Windows runs only the first line of a "
    "command like this"
)
_FIRST_LINE_ONLY_HINT = (
    "Send each line as its own command, or write the file's contents with the "
    "file tools instead of a heredoc."
)


def _unreadable_reason(command: str, *, shown_whole: bool = False) -> str:
    """Why *command* would not read on a prompt the way it runs, or "".

    *shown_whole* is a prompt that shows the exact text, line breaks kept.
    """
    if "\r" in command or _MISLEADING_CHARS_RE.search(command):
        return (
            "it contains line breaks or invisible characters, so it would not "
            "read on screen the way it runs"
        )
    if "\n" in command:
        if not shown_whole:
            return (
                "it contains line breaks, so it would not read on screen the "
                "way it runs"
            )
        if _pipe_dialect() == "cmd":
            return _FIRST_LINE_ONLY
    return ""


def _one_time_hard_reason(command: str) -> str:
    """Why a line that would run as raw shell text must still be refused, or "".

    A one-time line runs exactly as shown, so what it says is what it does —
    unless its characters display as something else, or it carries a step that
    is never offered: an encoded script, or one that deletes or discards work.
    The text is over-read on purpose, quotes and substitutions included, and
    every line of it is read like the first.
    """
    unreadable = _unreadable_reason(command, shown_whole=True)
    if unreadable:
        return unreadable
    lowered = command.lower()
    if re.search(r"\b(?:powershell|pwsh)\b", lowered) and _ENCODED_PS_RE.search(
        command
    ):
        return "it runs an encoded PowerShell script, which cannot be shown"
    for piece in _EMBEDDED_SPLIT_RE.split(command):
        piece = piece.strip()
        if not piece:
            continue
        try:
            argv = _tokenize(piece)
        except ValueError:
            argv = piece.split()
        if _destroys(argv):
            return f"part of it deletes or discards work (`{piece}`)"
    return ""


#: How strict each tier is; a line takes its strictest segment's.
_TIER_RANK = {TIER_CONFIRM: 1, TIER_CONFIRM_ONCE: 2, TIER_REFUSE: 3}


def _tier_rank(error: Dict[str, Any]) -> int:
    """A block with no tier is refused, so a guard that forgets one fails closed."""
    return _TIER_RANK.get(error.get("tier"), _TIER_RANK[TIER_REFUSE])


def _outranks(verdict: Dict[str, Any], other: Dict[str, Any]) -> bool:
    """True when *verdict* should stand for the line instead of *other*.

    The stricter tier wins. Between two refusals, one about what the command
    does beats "that program is not installed", which installing would lift.
    """
    if _tier_rank(verdict) != _tier_rank(other):
        return _tier_rank(verdict) > _tier_rank(other)
    return bool(other.get(PROGRAM_NOT_FOUND)) and not verdict.get(PROGRAM_NOT_FOUND)


#: Unix text tools a model reaches for that Windows doesn't ship.
_UNIX_TEXT_TOOLS = ("tail", "head", "sed", "awk")


def windows_shell_note() -> str:
    """What run_shell_command's first line adds on Windows, else "".

    A model writing ``cmd 2>&1 | tail`` on Windows got "'tail' is not
    recognized" and counted the run as a failure. Names only the tools this
    PC really lacks: Git for Windows can put them on PATH.
    """
    if os.name != "nt":
        return ""
    missing = [name for name in _UNIX_TEXT_TOOLS if shutil.which(name) is None]
    if not missing:
        return " Windows: cmd.exe."
    return f" Windows cmd.exe: no {'/'.join(missing)}; use findstr."


def _with_windows_note(func: Callable) -> Callable:
    """*func* with :func:`windows_shell_note` at the end of its docstring's first line."""
    note = windows_shell_note()
    if note and func.__doc__:
        first, _, rest = func.__doc__.partition("\n")
        func.__doc__ = f"{first}{note}\n{rest}"
    return func


def _missing_program(binary: str, message: str, installable: bool) -> Dict[str, Any]:
    """The block for a command whose program is not installed."""
    if installable:
        fix = (
            f"GAIA can install it: call check_cli_setup('{binary}'), then "
            "install_cli with the command it returns (search_tools finds both), "
            "as a separate step. Then run this command again."
        )
    else:
        fix = (
            "Tell the user it is not installed and how to install it. Do not "
            "pick a package or download source for them."
        )
    return {
        "status": "error",
        "tier": TIER_REFUSE,
        "error": message,
        "has_errors": True,
        "hint": (
            f"{fix} If the user says they have installed it, run this command "
            "again: GAIA looks for newly installed programs each time."
        ),
        PROGRAM_NOT_FOUND: binary,
    }


#: On a block for a command outside the no-prompt list: the program it names.
_UNLISTED_PROGRAM = "unlisted_program"

#: Names a shell runs itself, so there is no executable to find on PATH.
_SHELL_BUILTINS = frozenset(
    {
        # cmd.exe
        "assoc",
        "break",
        "call",
        "cd",
        "chcp",
        "chdir",
        "cls",
        "color",
        "copy",
        "date",
        "del",
        "dpath",
        "dir",
        "echo",
        "erase",
        "ftype",
        "keys",
        "md",
        "mkdir",
        "mklink",
        "move",
        "path",
        "pause",
        "popd",
        "prompt",
        "pushd",
        "rd",
        "rem",
        "ren",
        "rename",
        "rmdir",
        "set",
        "setlocal",
        "endlocal",
        "shift",
        "start",
        "time",
        "title",
        "type",
        "verify",
        "vol",
        # sh
        ".",
        "alias",
        "bg",
        "command",
        "eval",
        "exec",
        "exit",
        "export",
        "fg",
        "hash",
        "jobs",
        "read",
        "source",
        "trap",
        "ulimit",
        "umask",
        "unalias",
        "unset",
        "wait",
    }
)


def _is_missing_program(name: str, cwd: str) -> bool:
    """True when *name* is plainly a program that is not installed.

    Only a bare program name the lookup cannot find. Anything a shell might
    still run (a built-in, a cmdlet, a script in the folder the command runs
    in) answers False, so the command is handled as it was before.
    """
    lowered = name.lower()
    if (
        not name
        or re.search(r"[\\/:]", name)
        or "-" in name
        or lowered in _SHELL_BUILTINS
        or lowered in SHELL_KEYWORDS
        or lowered in _UNIX_TO_WIN
    ):
        return False
    if program_lookup.resolve(name) is not None:
        return False
    if os.name == "nt":
        # cmd.exe looks in the folder a command runs in before PATH.
        extensions = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
        return not any(
            os.path.isfile(os.path.join(cwd, name + ext)) for ext in ["", *extensions]
        )
    return True


def _can_install_here(policy: Any) -> bool:
    """True when GAIA has a vetted install command for *policy* on this platform."""
    if getattr(policy, "setup", None) is None:
        return False
    # Imported here — gaia.skills pulls in the connector stack.
    from gaia.skills.binary_setup import install_plan

    return install_plan(policy) is not None


def _confirm_once(error: Dict[str, Any], note: str) -> Dict[str, Any]:
    """*error* re-tiered as a one-time approval carrying *note*.

    A hint the block already carries (how to write the line so it needs no
    approval) is kept; otherwise the model is told how this one may run.
    """
    return {
        **error,
        "tier": TIER_CONFIRM_ONCE,
        "risk_note": note,
        "hint": error.get("hint")
        or (
            "It runs only if the user approves this exact command once. If "
            "they decline, that command is off: do not run it through another "
            "tool or script."
        ),
    }


#: A URL anywhere on a line, a script's strings included: its scheme and host.
#: Any scheme connects (gopher, dict, ldap, smb, sftp). The match runs to the
#: URL's end, so a URL inside its query string is not read as a second one.
_URL_HOST = re.compile(
    r"(?<![a-z0-9+.-])([a-z][a-z0-9+.-]*)://(?:[^/\s'\"?#]*@)?"
    r"(\[[^\]\s'\"]*\]|[^/\s:'\"?#]+)[^\s'\";|<>()`]*",
    re.IGNORECASE,
)
_URL_SCHEME = re.compile(r"([a-z][a-z0-9+.-]*)://", re.IGNORECASE)

#: Schemes that open a file on this PC instead of a connection.
_FILE_SCHEMES = frozenset({"file"})

#: curl's URL globbing: ``{a,b}`` alternatives and ``[1-20]`` ranges.
_GLOB_SET = re.compile(r"\{([^{}]*)\}")
_GLOB_RANGE = re.compile(r"\[(\d+|[a-z])-(\d+|[a-z])(?::\d+)?\]", re.IGNORECASE)
_GLOB_LIMIT = 32


def _url_hosts(text: str) -> List[str]:
    """The host of every URL in *text* that names somewhere to connect."""
    return [
        match.group(2)
        for match in _URL_HOST.finditer(text)
        if match.group(1).lower() not in _FILE_SCHEMES
    ]


#: Programs whose bare operand is an address: ``curl 127.0.0.1:8000/x``.
_FETCHERS = frozenset(
    {"curl", "wget", "invoke-webrequest", "iwr", "invoke-restmethod", "irm"}
)

#: Name endings only a local network uses.
_LOCAL_NAME_ENDINGS = (".local", ".lan", ".internal", ".home.arpa")


#: Public names that always answer with this PC's own address.
_LOOPBACK_NAMES = ("localhost", "localtest.me", "lvh.me", "vcap.me")

#: Services whose names answer with the address written inside the name.
_ADDRESS_IN_NAME_ENDINGS = (".nip.io", ".sslip.io", ".xip.io", ".traefik.me")

_IPV4_PART = re.compile(r"0x[0-9a-f]+|0[0-7]*|[1-9][0-9]*")
_DOTTED_IN_NAME = re.compile(r"(?:^|[.-])(\d{1,3}(?:[.-]\d{1,3}){3})$")
_HEX_IN_NAME = re.compile(r"(?:^|[.-])([0-9a-f]{8})$")


def _folded(text: str) -> str:
    """*text* as a resolver reads it: full-width digits, letters and dots as ASCII."""
    return unicodedata.normalize("NFKC", text).replace("\u3002", ".")


def _numeric_ipv4(name: str) -> Optional[ipaddress.IPv4Address]:
    """*name* read as inet_aton reads it: ``127.1``, ``0177.0.0.1``, ``0x7f000001``.

    One to four parts, each decimal, octal or hex; the last fills the bytes left.
    """
    parts = name.lower().split(".")
    if len(parts) > 4 or not all(_IPV4_PART.fullmatch(part) for part in parts):
        return None
    numbers = [
        int(part, 16 if part.startswith("0x") else 8 if part[0] == "0" else 10)
        for part in parts
    ]
    value = numbers.pop()
    if any(number > 255 for number in numbers) or value >= 256 ** (4 - len(numbers)):
        return None
    for index, number in enumerate(numbers):
        value += number << (8 * (3 - index))
    return ipaddress.IPv4Address(value)


def _address_in_name(name: str) -> Optional[ipaddress._BaseAddress]:
    """The address a nip.io or sslip.io *name* answers with, read off the name."""
    for ending in _ADDRESS_IN_NAME_ENDINGS:
        if name.endswith(ending):
            label = name[: -len(ending)]
            break
    else:
        return None
    try:
        dotted = _DOTTED_IN_NAME.search(label)
        if dotted:
            return ipaddress.IPv4Address(dotted.group(1).replace("-", "."))
        packed = _HEX_IN_NAME.search(label)
        if packed:
            return ipaddress.IPv4Address(int(packed.group(1), 16))
        return ipaddress.IPv6Address(label.rsplit(".", 1)[-1].replace("-", ":"))
    except ValueError:
        return None


def private_destination(host: str) -> str:
    """Where *host* is, when it is on this PC or a local network; else "".

    Judged from the text alone: an address in any spelling a fetcher accepts,
    ``localhost``, a name that always answers with a local address, or a name
    only a local network uses. No name is looked up.
    """
    from gaia.web.client import _is_blocked_ip

    # An IPv6 zone (`%eth0`, `%25eth0`) picks the interface, not the address.
    name = _folded(host).strip("[]").split("%", 1)[0].rstrip(".").lower()
    if name in _LOOPBACK_NAMES or name.endswith(
        tuple(f".{known}" for known in _LOOPBACK_NAMES)
    ):
        return "this PC"
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        ip = _numeric_ipv4(name) or _address_in_name(name)
    if ip is None:
        return "your local network" if name.endswith(_LOCAL_NAME_ENDINGS) else ""
    carried = getattr(ip, "ipv4_mapped", None) or ip
    if carried.is_loopback or carried.is_unspecified:
        return "this PC"
    return "your local network" if _is_blocked_ip(ip) else ""


def _unglobbed(authority: str) -> List[str]:
    """*authority* with curl's URL globs written out: each alternative, a range's ends."""
    done, todo = [], [authority]
    while todo and len(done) + len(todo) <= _GLOB_LIMIT:
        text = todo.pop()
        glob = _GLOB_SET.search(text)
        picks = glob.group(1).split(",") if glob else []
        if not glob:
            glob = _GLOB_RANGE.search(text)
            picks = [glob.group(1), glob.group(2)] if glob else []
        if not glob:
            done.append(text)
            continue
        todo.extend(text[: glob.start()] + pick + text[glob.end() :] for pick in picks)
    return done + todo


def _authority_host(authority: str) -> str:
    """The host in ``user:password@host:port``; the last ``@`` ends the user part."""
    address = authority.rsplit("@", 1)[-1]
    if address.startswith("["):
        return address[: address.find("]") + 1] or address
    return address.rsplit(":", 1)[0]


def _is_operand_address(address: str, alone: bool) -> bool:
    """True when a fetcher reads *address*, written with no scheme, as a host.

    *alone* says the address was the whole word: no port, path or user part.
    """
    number = _numeric_ipv4(address)
    if number is None:
        return "." in address or ":" in address or "localhost" in address
    # A bare count such as `curl 3`: 0.0.0.3 is nowhere, and nobody means it.
    return not (alone and "." not in address and 0 < int(number) < 2**24)


def _word_hosts(word: str, globs: bool) -> List[str]:
    """The hosts a fetcher connects to for *word*, a URL with or without a scheme.

    Only the URL's own authority is read: an address in its path, query string
    or fragment is data sent to that host, not a second destination.
    """
    scheme = _URL_SCHEME.match(word)
    if scheme and scheme.group(1).lower() in _FILE_SCHEMES:
        return []
    rest = word[scheme.end() :] if scheme else word
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    hosts = []
    for written in _unglobbed(authority) if globs else [authority]:
        address = _authority_host(written)
        if address and (scheme or _is_operand_address(address, address == word)):
            hosts.append(address)
    return hosts


def _fetched_hosts(program: str, arguments: List[str]) -> List[str]:
    """The hosts a fetcher's *arguments* make it connect to."""
    hosts: List[str] = []
    for word in fetch_destinations(program, arguments):
        hosts.extend(_word_hosts(word, globs=program == "curl"))
    return hosts


#: Programs that can open a connection to an address on their line.
_NETWORK_PROGRAMS = _FETCHERS | frozenset(
    {
        "python",
        "py",
        "node",
        "perl",
        "ruby",
        "powershell",
        "cmd",
        "sh",
        "bash",
        "zsh",
        "git",
        "ssh",
        "scp",
        "sftp",
        "rsync",
        "nc",
        "ncat",
        "telnet",
        "ftp",
        "certutil",
        "bitsadmin",
    }
)


def _private_hosts(
    command: str, steps: list, whole_line: bool
) -> List[Tuple[str, str]]:
    """``(host, where)`` for each local or private address *command* reaches.

    With *whole_line*, every address on the line counts; otherwise only those
    handed to a program that can connect, so ``grep http://localhost f`` is not
    turned into a prompt it never needed. A line of fetchers alone is read
    argument by argument instead, so a header or body that holds an address
    does not count.
    """
    programs = [
        _interpreter_name(segment[0]) for step in steps for segment in step.segments
    ]
    only_fetchers = bool(programs) and all(name in _FETCHERS for name in programs)
    hosts = _url_hosts(_folded(command)) if whole_line and not only_fetchers else []
    for step in steps:
        for segment in step.segments:
            program = _interpreter_name(segment[0])
            if program not in _NETWORK_PROGRAMS:
                continue
            words = [_folded(word) for word in segment[1:]]
            if program in _FETCHERS:
                # Only the words it connects to: not a file name, body or header.
                hosts.extend(_fetched_hosts(program, words))
            else:
                hosts.extend(_url_hosts(" ".join(words)))
    found = []
    for host in dict.fromkeys(hosts):
        where = private_destination(host)
        if where:
            found.append((host, where))
    return found


#: Programs that work only over the network, or through a socket the workspace
#: sandbox hides (Docker's, Podman's): a line using one never runs fenced.
_NETWORK_ONLY = _FETCHERS | frozenset(
    {
        "ssh",
        "scp",
        "sftp",
        "mosh",
        "nc",
        "ncat",
        "netcat",
        "socat",
        "telnet",
        "ftp",
        "gh",
        "glab",
        "hub",
        "aws",
        "gcloud",
        "gsutil",
        "az",
        "kubectl",
        "helm",
        "doctl",
        "huggingface-cli",
        "hf",
        "npx",
        "pnpx",
        "bunx",
        "docker",
        "podman",
        "brew",
        "ollama",
    }
)

#: Package and source tools, by the subcommands that fetch. ``""`` is the
#: bare command: ``yarn`` alone installs.
_FETCHING_SUBCOMMANDS: Dict[str, frozenset] = {
    "git": frozenset(
        {"clone", "fetch", "pull", "push", "ls-remote", "remote", "submodule", "lfs"}
    ),
    "pip": frozenset({"install", "download", "wheel", "index", "search"}),
    "pipx": frozenset({"install", "upgrade", "reinstall", "inject", "run"}),
    "uv": frozenset({"add", "sync", "lock", "tool", "pip"}),
    "poetry": frozenset({"install", "add", "update", "lock", "self"}),
    "pipenv": frozenset({"install", "sync", "update", "lock"}),
    "pdm": frozenset({"install", "add", "update", "lock", "sync"}),
    "conda": frozenset({"install", "create", "update", "upgrade", "env", "search"}),
    "mamba": frozenset({"install", "create", "update", "upgrade", "env", "search"}),
    "micromamba": frozenset({"install", "create", "update", "env"}),
    "npm": frozenset(
        {
            "install",
            "i",
            "ci",
            "add",
            "update",
            "up",
            "upgrade",
            "publish",
            "exec",
            "x",
            "create",
            "init",
            "outdated",
            "view",
            "info",
            "show",
            "audit",
            "login",
            "search",
        }
    ),
    "yarn": frozenset(
        {"", "install", "add", "upgrade", "up", "dlx", "create", "outdated", "npm"}
    ),
    "pnpm": frozenset(
        {"install", "i", "add", "update", "up", "dlx", "create", "outdated", "fetch"}
    ),
    "bun": frozenset({"install", "i", "add", "update", "upgrade", "x", "create"}),
    "cargo": frozenset(
        {"fetch", "update", "install", "add", "search", "publish", "login"}
    ),
    "go": frozenset({"get", "install"}),
    "gem": frozenset({"install", "update", "fetch", "push", "search"}),
    "bundle": frozenset({"install", "update", "add"}),
    "bundler": frozenset({"install", "update", "add"}),
    "composer": frozenset({"install", "update", "require", "create-project"}),
    "dotnet": frozenset({"restore", "add", "tool"}),
    "rustup": frozenset({"update", "install", "toolchain", "target", "component"}),
}


def _subcommand(program: str, args: List[str]) -> str:
    """*program*'s subcommand among *args*: the first word that isn't an option."""
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if program == "git" and arg in _GIT_VALUE_OPTIONS:
            index += 1
            continue
        if not arg.startswith("-"):
            return arg.lower()
    return ""


def _network_use(steps: list) -> Optional[str]:
    """What on the line needs the network (``"pip install"``), or None.

    The workspace sandbox has none, so such a line is asked about as in Ask
    instead of failing there. A program this can't tell needs it fails in the
    sandbox, and its result says why.
    """
    for step in steps:
        for segment in step.segments:
            argv = unwrap_command_argv([str(word) for word in segment])
            if not argv:
                continue
            program, args = _interpreter_name(argv[0]), argv[1:]
            if program == "python" and len(args) >= 2 and args[0] == "-m":
                program, args = _interpreter_name(args[1]), args[2:]
            if re.fullmatch(r"pip[\d.]*", program):
                program = "pip"
            if program in _NETWORK_ONLY:
                return program
            if program == "rsync" and any(
                re.match(r"(rsync://|[^/\s]+:)", arg)
                for arg in args
                if not arg.startswith("-")
            ):
                return program
            fetching = _FETCHING_SUBCOMMANDS.get(program)
            if fetching is not None:
                sub = _subcommand(program, args)
                if sub in fetching:
                    return f"{program} {sub}".strip()
    return None


#: What a program prints when it can't reach the network.
_NO_NETWORK = re.compile(
    r"Could not resolve host|Temporary failure in name resolution|"
    r"Name or service not known|Network is unreachable|getaddrinfo|ENOTFOUND|"
    r"EAI_AGAIN|Failed to establish a new connection|nodename nor servname|"
    r"No address associated with hostname|Could not resolve hostname|"
    r"Could not resolve proxy|Failed to connect to|Couldn't connect to server",
    re.IGNORECASE,
)


def web_tools_refuse(host: str) -> bool:
    """True when GAIA's web fetcher would refuse *host*, by its own allowlist check.

    Read from the text as :func:`private_destination` reads it: a name is
    taken to answer with the address it always gives, never looked up.
    """
    from gaia.web.client import BlockedHostError, _assert_ip_allowed

    where = private_destination(host)
    if not where:
        return False
    # The fetcher matches GAIA_WEB_ALLOWED_HOSTS against the URL's hostname as written.
    hostname = _folded(host).strip("[]").lower()
    bare = hostname.split("%", 1)[0].rstrip(".")
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        ip = _numeric_ipv4(bare) or _address_in_name(bare)
    if ip is None:
        if where != "this PC":
            return True
        ip = ipaddress.IPv4Address("127.0.0.1")
    try:
        _assert_ip_allowed(str(ip), hostname)
    except BlockedHostError:
        return True
    return False


def private_fetch_note(found: List[Tuple[str, str]]) -> str:
    """The card's line for a command that reaches the addresses in *found*."""
    refused = [(host, where) for host, where in found if web_tools_refuse(host)]
    host, where = (refused or found)[0]
    if refused:
        return (
            f"Reaches {host} on {where}, an address GAIA's web tools refuse to fetch."
        )
    return f"Reaches {host} on {where}."


def _command_words(command: str) -> Optional[list]:
    """*command*'s words, its inline scripts' included; None when it won't split."""
    try:
        argv = _tokenize(command, bypass_gates=True)
    except ValueError:
        return None
    return [word for words in _command_word_lists(argv) for word in words]


def _hard_target(command: str) -> str:
    """The cloud-metadata address or protected folder *command* reaches, or "".

    No approval opens either, so a refusal must not offer one.
    """
    from gaia.security import protected_directory_of

    cwd = os.getcwd()
    paths = []
    for effect in effects_of_shell_command(command, cwd):
        if effect.kind == NETWORK and is_cloud_metadata_host(effect.target):
            return f"the cloud-metadata address {effect.target}"
        if effect.kind == PATH and effect.target != COMPUTED_PATH:
            paths.append(effect.target)
    words = _command_words(command) or []
    paths += [
        os.path.join(cwd, os.path.expanduser(path))
        for path in read_targets_in_words(words)
    ]
    for path in paths:
        try:
            folder = protected_directory_of(path)
        except (OSError, ValueError) as exc:
            logger.debug(
                "could not resolve a path to check it (%s)", type(exc).__name__
            )
            continue
        if folder:
            return f"the protected folder {folder}"
    return ""


def _final_even_unattended(command: str) -> bool:
    """True when *command* deletes, links, hides what it runs, or hits a hard block.

    A hard block is cloud metadata or a protected folder. Refused unattended,
    such a line stays off every other route that turn.
    """
    cwd = os.getcwd()
    if _one_time_hard_reason(command) or deletes_a_path(command, cwd):
        return True
    return creates_a_link(command, cwd) or bool(_hard_target(command))


_PYTHON_PROGRAMS = frozenset({"python", "python3", "py", "pythonw"})


def _runs_python_script(command: str) -> bool:
    """Whether *command* is ``python <script>.py ...``: a job for execute_python_file."""
    words = _command_words(command)
    if not words:
        return False
    program = os.path.basename(words[0]).lower().removesuffix(".exe")
    return program in _PYTHON_PROGRAMS and any(
        word.lower().endswith(".py") for word in words[1:3]
    )


def _changes_files(command: str) -> bool:
    """Whether *command* writes, creates, moves, copies or links a path."""
    # ``2>&1`` and ``2>nul`` only route errors; any other ``>`` writes a file.
    if ">" in _outside_double_quotes(_take_stderr_redirections(command)[0]):
        return True
    return any(
        effect.kind == PATH for effect in effects_of_shell_command(command, os.getcwd())
    )


def _read_paths(words: list) -> list:
    """The words in *words* that are read as files or are spelled like paths."""
    found = list(read_targets_in_words(words))
    found += [
        word
        for word in words[1:]
        if not word.startswith("-")
        and "://" not in word
        and re.search(r"[\\/]|\.[A-Za-z0-9]{1,5}$", word)
    ]
    return list(dict.fromkeys(found))


def _reads_files(command: str) -> bool:
    """Whether *command* reads or lists a path; a line that won't split may."""
    words = _command_words(command)
    return words is None or bool(_read_paths(words))


def _not_approvable(error: Dict[str, Any]) -> Dict[str, Any]:
    """*error* with :data:`NOT_APPROVABLE` closing its hint, when no prompt may run it."""
    if _reaches_the_prompt(error) or error.get(PROGRAM_NOT_FOUND):
        # A missing program is fixed by installing it, which the user may approve.
        return error
    hint = str(error.get("hint") or "").strip()
    if NOT_APPROVABLE in hint:
        return error
    return {**error, "hint": f"{hint} {NOT_APPROVABLE}".strip()}


def _reaches_the_prompt(error: Optional[Dict[str, Any]]) -> bool:
    """True when *error* is a block the user may approve at the prompt."""
    return error is not None and error.get("tier") in (
        TIER_CONFIRM,
        TIER_CONFIRM_ONCE,
    )


def _call_key(command: Any, working_directory: Any) -> Tuple[Any, Any]:
    """The identity an approval is bound to: this text, in this folder."""
    # As run: the tool expands ~ before checking, so the key must too.
    return command, _expand_home(working_directory) or None


# Global git options that sit BEFORE the subcommand. They have to be stepped
# over to find what the command actually is, and each one is classified here —
# an unlisted option is refused rather than skipped, so a future git release
# cannot slip a value-taking flag past the walk and shift the subcommand index
# (CWE-184).

# Take a value, either as `--opt=value` or as the following token.
GIT_GLOBAL_FLAGS_WITH_VALUE = {
    "-C",
    "--git-dir",
    "--work-tree",
    "--namespace",
}


# Standalone switches that change nothing about what gets run.
GIT_GLOBAL_FLAGS_NO_VALUE = {
    "-P",
    "--no-pager",
    "--bare",
    "--no-replace-objects",
    "--literal-pathspecs",
    "--glob-pathspecs",
    "--noglob-pathspecs",
    "--icase-pathspecs",
    "--no-optional-locks",
}

# Options that ARE the whole command — there is no subcommand after them.
GIT_TERMINAL_FLAGS = {
    "--version",
    "--help",
    "-h",
    "--html-path",
    "--man-path",
    "--info-path",
}

# Global options that hand git arbitrary code or configuration, so they stay
# refused no matter how read-only the subcommand behind them looks.
GIT_FORBIDDEN_GLOBAL_FLAGS = {
    "-c": "it sets arbitrary git config for the run (e.g. core.pager, alias.*), which can execute a command",
    "--config-env": "it sets arbitrary git config from the environment, which can execute a command",
    "--exec-path": "it changes where git looks for its subcommands, which can execute an arbitrary binary",
}


def _unrecognized_git_option_error(name: str) -> str:
    """Why *name* stopped the walk, phrased so the caller can act on it.

    Git lets a short option carry its value attached (``-C/tmp``), but the walk
    matches whole tokens, so the plain "not recognized" text named a flag the
    caller never wrote and left nothing to change. The attached form stays
    refused — teaching the `-C` sandbox check a second way to split a token is
    how that sandbox springs a leak.
    """
    prefix = name[:2]
    if prefix in GIT_FORBIDDEN_GLOBAL_FLAGS:
        return (
            f"Git global option '{prefix}' is not allowed: "
            f"{GIT_FORBIDDEN_GLOBAL_FLAGS[prefix]}."
        )
    if prefix in GIT_GLOBAL_FLAGS_WITH_VALUE:
        return (
            f"Git global option '{prefix}' needs its value as a separate word: "
            f"write '{prefix} {name[2:]}', not '{name}'."
        )
    return (
        f"Git global option '{name}' is not recognized, so the subcommand "
        "behind it cannot be identified."
    )


def _git_policy_argv(cmd_parts: list) -> tuple:
    """``git -C <path> branch`` as the policy table judges it: ``git branch``.

    Git's global options sit before the subcommand, so a table reading
    ``cmd_parts[1]`` sees ``-C`` and refuses a plain read. Each option is
    classified rather than skipped — an unlisted one is refused, so a future
    git release cannot slip a value-taking flag past the walk and shift the
    subcommand index (CWE-184).

    Returns:
        ``(argv, error_message)`` — exactly one is non-None. The paths those
        options name are sandbox-checked separately by ``_git_path_refusal``.
    """
    index = 1
    while index < len(cmd_parts):
        token = cmd_parts[index]
        if not token.startswith("-"):
            break

        name = token.split("=", 1)[0]
        if name in GIT_TERMINAL_FLAGS:
            break
        if name in GIT_FORBIDDEN_GLOBAL_FLAGS:
            return None, (
                f"Git global option '{name}' is not allowed: "
                f"{GIT_FORBIDDEN_GLOBAL_FLAGS[name]}."
            )
        if name in GIT_GLOBAL_FLAGS_WITH_VALUE:
            # `--opt=value` carries its value; `--opt value` consumes the next token.
            index += 1 if "=" in token else 2
            continue
        if name in GIT_GLOBAL_FLAGS_NO_VALUE:
            index += 1
            continue
        return None, _unrecognized_git_option_error(name)

    return [cmd_parts[0], *cmd_parts[index:]], None


# Safe PowerShell cmdlet prefixes (read-only operations)
SAFE_PS_CMDLET_PREFIXES = (
    "get-",
    "select-object",
    "format-list",
    "format-table",
    "format-wide",
    "where-object",
    "sort-object",
    "measure-object",
    "group-object",
    "convertto-",
    "convertfrom-",
    "out-string",
    "out-null",
    "write-output",
    "test-path",
    "join-path",
    "split-path",
    "resolve-path",
)

# Dangerous PowerShell patterns to block
DANGEROUS_PS_PATTERNS = (
    "set-",
    "remove-",
    "new-",
    "stop-",
    "start-",
    "restart-",
    "invoke-",
    "clear-",
    "disable-",
    "enable-",
    "uninstall-",
    "install-",
    "register-",
    "unregister-",
    "add-",
    "move-",
    "copy-",
    "rename-",
    "update-",
    "send-",
    "import-",
    "export-",
    "iex",
    "invoke-expression",
    "invoke-command",
    "invoke-webrequest",
    "start-process",
    "net ",  # net user, net stop, etc.
    "cmd ",
    "& {",
    "& '",
    '& "',
)

# Shell operators that change what a command IS, rather than which commands run.
# Chaining (&&, ||, ;) and pipes are split off first and validated segment by
# segment, and the two stderr redirections that write nothing are taken out
# before the scan (_take_stderr_redirections); what is left here has no such
# reading.
# - > >> are output redirection, < is input redirection
# - ` and $() are command substitution
# - & backgrounds a command, and cmd.exe runs `dir . &where cmd` as two of them
#   — every `&` counts, spaced or not, so a lone one is never read as the `&&`
#   the splitter has already taken out.
# - a newline is a command separator to cmd.exe, and to every shell
DANGEROUS_SHELL_OPERATORS = re.compile(r"(?:&|>|<|`|\$\(|[\r\n])")

#: A leading ``NAME=value`` token, the way a shell reads one. The value may be
#: empty, and may hold anything shlex produced — it is handed to the subprocess
#: as an environment entry, never to a shell, so a metacharacter in it is data.
_ENV_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)", re.DOTALL)

#: Variables that change what executes rather than how it behaves: the dynamic
#: linkers, the shells, and the hook/option variables of the binaries this tool
#: can actually run (git, gh, pytest, less, powershell). Families are denied
#: whole — a per-name list goes stale the moment one of those tools adds a hook.
DENIED_ENV_PREFIXES = (
    "LD_",  # ELF loader: LD_PRELOAD, LD_LIBRARY_PATH, LD_AUDIT
    "DYLD_",  # macOS loader: DYLD_INSERT_LIBRARIES, DYLD_LIBRARY_PATH
    "GCONV_",  # glibc loads a conversion module by path
    "BASH_",  # BASH_ENV sources a file before the shell runs
    "GIT_",  # GIT_SSH_COMMAND, GIT_EXTERNAL_DIFF, GIT_CONFIG_* inject commands
    "GH_",  # GH_PAGER, GH_EDITOR, GH_BROWSER run a command of their own
    "PYTEST_",  # PYTEST_ADDOPTS/PYTEST_PLUGINS re-inject flags and plugins
    "PERL",  # PERL5OPT/PERL5LIB, and PERL5DB
    "NODE_",  # NODE_OPTIONS carries --require
    "RUBY",  # RUBYOPT/RUBYLIB
    "LESS",  # LESSOPEN is an input filter, i.e. a command
    "JAVA",  # JAVA_TOOL_OPTIONS
    "_JAVA",  # _JAVA_OPTIONS
    "JDK_",  # JDK_JAVA_OPTIONS
    "PS",  # PSModulePath, PSExecutionPolicyPreference
)

#: The same rule for variables with no family to deny.
DENIED_ENV_NAMES = frozenset(
    {
        "PATH",
        "SHELL",
        "ENV",
        "IFS",
        "PAGER",
        "EDITOR",
        "VISUAL",
        "BROWSER",
        "PYTHONSTARTUP",
        "PYTHONHOME",
        "PYTHONEXECUTABLE",
        "PYTHONBREAKPOINT",
        "PYTHONUSERBASE",
        "PYTHONINSPECT",
        "GREP_OPTIONS",
        "LOCPATH",
        "NLSPATH",
        "TERMINFO",
        "MORE",  # macOS `more` is `less`, and reads its options from MORE
    }
)


#: ``PYTHONPATH`` is deliberately absent: it is the case this exists for, and
#: its containment is the path check every value goes through in
#: ``_path_traversal_refusal`` rather than a name rule.


def _denied_env_name(name: str) -> bool:
    """True when *name* is a loader or hook variable.

    Case-insensitive, because Windows matches environment names that way: a
    lowercase ``path=`` overrides ``PATH`` there.
    """
    upper = name.upper()
    return upper in DENIED_ENV_NAMES or upper.startswith(DENIED_ENV_PREFIXES)


def _take_env_assignments(segment: list) -> tuple:
    """A segment's leading ``NAME=value`` tokens, and the argv left after them.

    Leading only, so ``grep a=b file`` is still a pattern. What is left is what
    the allowlist sees, which is why ``PYTHONPATH=. rm -rf /`` is refused
    exactly as ``rm -rf /`` is.
    """
    env: Dict[str, str] = {}
    index = 0
    for token in segment:
        match = _ENV_ASSIGNMENT.fullmatch(token)
        if match is None:
            break
        env[match[1]] = match[2]
        index += 1
    return env, segment[index:]


#: PowerShell execution flags that bypass cmdlet filtering outright.
BLOCKED_PS_FLAGS = frozenset(
    {
        "-encodedcommand",
        "-enc",
        # powershell.exe's own switch table carries these short aliases
        # alongside the prefix rule, so neither is reachable by prefix alone.
        "-ec",
        "-ea",
        "-file",
        "-f",
        "-executionpolicy",
        "-ex",
        "-ep",
        "-noprofile",
        "-nop",
        "-windowstyle",
        "-w",
        "-noninteractive",
        "-noni",
    }
)

#: PowerShell resolves a parameter from any unambiguous prefix of its name, so
#: an exact-match blocklist leaves ``-e``, ``-ec``, ``-fi``, ``-exec`` open onto
#: the very parameters it names.
PREFIX_BLOCKED_PS_PARAMS = (
    "encodedcommand",
    "encodedarguments",
    "file",
    "executionpolicy",
)

_SAFE_PS_LEADING_SWITCHES = frozenset({"nologo", "sta", "mta"})

#: Ways a ``-Command`` body reaches code the cmdlet allowlist never sees. The
#: outer operator scan skips this body by design (``_operator_check_text``), so
#: every escape it would have caught has to be caught here instead.
_PS_BODY_ESCAPES = (
    (re.compile(r"::"), "static .NET member access ([Type]::Member)"),
    (re.compile(r"\.\s*[a-z_][a-z0-9_]*\s*\("), "method invocation (.Method(...))"),
    (re.compile(r"(?:^|\|)\s*\.\s+"), "dot-sourcing (. script.ps1)"),
    # Anywhere in the body: single-quoted text is hidden from the cmdlet check.
    (
        re.compile(r"(?<![\w'\"\\/.])\.\s*['\"({]"),
        "running a command named by a string (. 'name')",
    ),
    (
        re.compile(r"\.\s*(?:'[^']*'|\"[^\"]*\")\s*\("),
        "method invocation by a quoted name (.'Method'(...))",
    ),
    # The two below fire in command position only — start of the body or just
    # after a pipe — so a path OPERAND (Get-Content C:/log.txt) is still a read.
    (
        re.compile(r"(?:^|\|)\s*(?:[.\\/]|[a-z]:)"),
        "running a file by path instead of a cmdlet",
    ),
    (
        re.compile(r"(?:^|\|)\s*\S*\.(?:ps1|psm1|exe|bat|cmd|vbs|js)\b"),
        "running a script or executable instead of a cmdlet",
    ),
    (re.compile(r"&"), "the call operator (& command)"),
    (re.compile(r"\$"), "variables and subexpressions ($var, $(...))"),
    (re.compile(r"[<>]"), "redirection (>, >>, <)"),
    (re.compile(r"[;\r\n]"), "statement separators (; or newline)"),
)

#: Long-flag names that make a command write a file. Matched on any prefix
#: because GNU-style long options accept unambiguous abbreviations.
_FILE_WRITE_FLAG_NAMES = ("output", "append")


def _is_blocked_ps_flag(token: str) -> bool:
    """True when *token* spells a PowerShell parameter that defeats the filter."""
    if not token or token[0] not in "-/":
        return False
    name = token[1:].split(":", 1)[0].split("=", 1)[0].lower()
    if not name:
        return False
    if f"-{name}" in BLOCKED_PS_FLAGS:
        return True
    return any(param.startswith(name) for param in PREFIX_BLOCKED_PS_PARAMS)


#: PowerShell parameters whose value is the script itself, base64-encoded.
_ENCODED_PS_PARAMS = ("encodedcommand", "encodedarguments")
_ENCODED_PS_ALIASES = frozenset({"enc", "ec", "ea"})


def _is_encoded_ps_flag(token: str) -> bool:
    """True when *token* hands PowerShell an encoded script nobody can read."""
    if not token or token[0] not in "-/":
        return False
    name = token[1:].split(":", 1)[0].split("=", 1)[0].lower()
    if not name:
        return False
    return name in _ENCODED_PS_ALIASES or any(
        param.startswith(name) for param in _ENCODED_PS_PARAMS
    )


def _powershell_body_escape(ps_cmd: str) -> Optional[str]:
    """What *ps_cmd* uses to run code the cmdlet allowlist cannot see, or None."""
    for pattern, description in _PS_BODY_ESCAPES:
        if pattern.search(ps_cmd):
            return description
    return None


#: wmic's built-in /FORMAT names. Anything else names a stylesheet, whose
#: script runs when wmic applies it.
_WMIC_BUILTIN_FORMATS = frozenset(
    {
        "csv",
        "hform",
        "htable",
        "list",
        "mof",
        "rawxml",
        "table",
        "textvaluelist",
        "value",
        "xml",
    }
)

#: wmic switches that send the query to another machine or sign in to one.
_WMIC_REMOTE_SWITCHES = ("node", "user", "password", "authority")


def _wmic_unchecked_switch(token: str) -> Optional[str]:
    """What a wmic switch does that a read-only check cannot vouch for, or None."""
    if not token or token[0] not in "/-":
        return None
    name, _, value = token.lstrip("/-").partition(":")
    name = name.lower()
    if len(name) >= 2 and "format".startswith(name):
        if value.strip("'\"").lower() in _WMIC_BUILTIN_FORMATS:
            return None
        return "applies a stylesheet that can run script"
    if len(name) >= 2 and any(full.startswith(name) for full in _WMIC_REMOTE_SWITCHES):
        return "reaches another machine or signs in to one"
    return None


def _is_file_write_flag(token: str) -> bool:
    """True when *token* is a write-to-a-file flag in any of its spellings.

    Long and Windows-style names match on any prefix (``--o``, ``/out:``);
    the single-dash form matches only a cluster starting in ``o``, so
    ``git branch -a`` is not mistaken for ``--append``.
    """
    lowered = token.lower()
    head = lowered.split("=", 1)[0].split(":", 1)[0]
    if head.startswith("--") or head.startswith("/"):
        name = head.lstrip("-/")
        return bool(name) and any(
            full.startswith(name) for full in _FILE_WRITE_FLAG_NAMES
        )
    if head.startswith("-") and head != "-":
        return head[1] == "o"
    return False


#: Binaries an agent reaches for when it means "change this file". None are on
#: ALLOWED_COMMANDS, so they are refused either way — but the generic refusal
#: says "only read-only commands are allowed" and lists read-only examples,
#: which leaves no route to the thing the agent was trying to do. Naming these
#: lets the refusal point at edit_file instead of dead-ending.


FILE_REWRITE_BINARIES = frozenset(
    {"sed", "awk", "perl", "tee", "patch", "dd", "truncate", "ex", "ed"}
)

#: In-place flags for the binaries that can also be used read-only. ``sed -n
#: '10,20p' f`` prints a range and ``awk '{print $1}' f`` filters a stream;
#: neither is an edit, and answering them with "use edit_file" would push the
#: agent toward a write tool when it was trying to read.
_IN_PLACE_FLAGS = ("-i", "--in-place")

#: These write by definition — there is no read-only invocation to protect.
_ALWAYS_WRITES = frozenset({"tee", "patch", "dd", "truncate", "ed"})


def _rewrites_in_place(cmd_base: str, cmd_parts: list) -> bool:
    """Would this invocation change a file, as opposed to reading one?"""
    if cmd_base in _ALWAYS_WRITES:
        return True
    return any(
        part == flag
        or part.startswith(flag + "=")
        or (flag == "-i" and part.startswith("-i") and not part.startswith("--"))
        for part in cmd_parts[1:]
        for flag in _IN_PLACE_FLAGS
    )


#: The one tool whose executor enforces the read-only binary policy, and so the
#: only one a ``shell:execute`` grant may exempt from confirmation.
_POLICY_GATED_SHELL_TOOL = "run_shell_command"

#: Runs its predicate through ``run_shell_command``, so the same guardrails
#: apply and a refused predicate is refused before anyone is prompted. It is
#: NOT grant-exempt: consent for a binary is not consent to poll with it.
_WAIT_TOOL = "wait_for_condition"


#: Output past this many characters is cut before it reaches the model.
MAX_OUTPUT_CHARS = 10_000


# Fields of a shell result the model reads only when they say something.
_ONLY_ON_TIMEOUT = ("timeout", "timeout_class")
_ONLY_WHEN_SET = ("stderr", "has_errors", "output_truncated", "check_result")


def lean_shell_result(result: Dict[str, Any]) -> Dict[str, Any]:
    """The copy of a ``run_shell_command`` result the model reads.

    The model wrote the command, so echoing it back (twice, with ``steps``) is
    context spent on nothing; so are empty fields and the timeout it left at
    its default. A line of several steps keeps ``steps``: each has its own
    exit code.
    """
    lean = {k: v for k, v in result.items() if k not in ("command", "shell")}
    steps = lean.get("steps")
    if isinstance(steps, list) and len(steps) <= 1:
        del lean["steps"]
    if not lean.get("timed_out"):
        for key in _ONLY_ON_TIMEOUT:
            lean.pop(key, None)
    for key in _ONLY_WHEN_SET:
        if not lean.get(key):
            lean.pop(key, None)
    duration = lean.get("duration_seconds")
    if isinstance(duration, float):
        lean["duration_seconds"] = round(duration, 1)
    return lean


def _truncate(text: Optional[str], stream: str) -> str:
    """*text* capped at ``MAX_OUTPUT_CHARS``, saying so when it was cut."""
    text = text or ""
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n...output truncated ({stream})..."


def skill_granted_binaries(host: Any) -> frozenset:
    """CLIs *host*'s loaded skills granted via ``shell:execute:<binary>``.

    Read off the agent instance, never a module global: the grant belongs to one
    agent's session, so a skill loaded on one agent can never widen a sibling's
    shell. Empty for a host that has loaded no such skill — the common case,
    which leaves the whitelist behaviour byte-identical.
    """
    grants = getattr(host, "_granted_binaries", None)
    return grants.binaries() if grants is not None else frozenset()


#: CLIs whose read-only policy tier runs unasked with no skill loaded. A read
#: of ``gh``, or GAIA listing its own automations, changes nothing, so asking
#: about each one only trains a click; writes still prompt as for any granted
#: CLI. ``git`` is not here: a repository's own settings can run programs.
READS_WITHOUT_A_SKILL = frozenset({"gh", "gaia"})


def shell_granted_binaries(host: Any) -> frozenset:
    """The CLIs the shell treats as granted: *host*'s skill grants plus
    :data:`READS_WITHOUT_A_SKILL`.

    Not under full access: everything is pre-approved there already, and a
    granted CLI runs without a shell, which would break the redirects full
    access exists to allow.
    """
    granted = skill_granted_binaries(host)
    full_access = getattr(host, "full_access_active", None)
    if callable(full_access) and full_access():
        return granted
    return granted | READS_WITHOUT_A_SKILL


def _is_granted_binary(token: str, granted: frozenset) -> bool:
    """True when *token* names a CLI this agent's skills granted."""
    if not granted:
        return False
    from gaia.skills.binaries import normalize_binary

    return normalize_binary(token) in granted


#: Another name for a program the rules below already cover.
_PROGRAM_ALIASES = {"pwsh": "powershell"}


def _program_behind(token: str) -> Optional[str]:
    """The bare program *token* names when it spells one another way, else None.

    ``/usr/bin/git``, ``git.exe`` and ``pwsh`` run the programs the rules below
    call ``git`` and ``powershell``, so they earn the same refusals. They never
    earn the no-prompt pass: that list names bare programs only.
    """
    if token in ALLOWED_COMMANDS:
        return None
    name = re.split(r"[\\/]", token)[-1]
    if name.endswith(".exe"):
        name = name[: -len(".exe")]
    name = _PROGRAM_ALIASES.get(name, name)
    return name if name and name != token else None


def _is_granted_segment(segment: list, granted: frozenset) -> bool:
    """True when *segment* runs a CLI this agent's skills granted."""
    if not granted:
        return False
    from gaia.skills.binaries import normalize_binary, policy_argv

    return normalize_binary(policy_argv(segment)[0]) in granted


def _outside_double_quotes(text: str) -> str:
    """The spans of *text* the shell reads as syntax rather than as data.

    Both ``cmd.exe`` and ``sh`` honour double quotes and treat ``&``, ``|``,
    ``<`` and ``>`` between them as literals, so scanning a quoted argument for
    operators refuses reads like ``gh api "issues?a=1&b=2"``. An odd quote count
    means the quoting is broken, so nothing is stripped and the whole string is
    scanned.
    """
    if text.count('"') % 2:
        return text
    # cmd.exe reads ^" outside quotes as a literal quote that opens nothing,
    # so `^"&x&^"` leaves both & live; sh reads it as a quote. Take cmd's
    # reading: it only ever leaves more text to scan.
    spans: list = []
    current: list = []
    quoted = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == '"':
            if not quoted:
                spans.append("".join(current))
                current = []
            quoted = not quoted
        elif quoted:
            pass
        elif char == "^":
            current.append(text[index : index + 2])
            index += 2
            continue
        else:
            current.append(char)
        index += 1
    if quoted:
        return text
    spans.append("".join(current))
    return " ".join(spans)


#: The two stderr redirections that create nothing: one merges the stream into
#: stdout, the other discards it. Exact spellings only — ``2>`` to any other
#: path writes a file, and stays refused with every other redirection.
_MERGE_STDERR = "2>&1"
_DROP_STDERR = "2>/dev/null"

#: cmd.exe's null device. ``2>/dev/null`` there would write ``\dev\null``.
_WINDOWS_NULL = "2>nul"

#: A standalone token, whitespace or an end on either side, so ``2>&1x`` and
#: ``2>/dev/null.bak`` are not one of these. ``2>$null`` is PowerShell's
#: spelling of the same discard.
_STDERR_REDIRECTION = re.compile(
    r"(?<![^\s])(?:2>&1|2>/dev/null|2>[nN][uU][lL]|2>\$[nN][uU][lL][lL])(?![^\s])"
)


def _double_quoted(text: str) -> list:
    """Per character: is it inside a double-quoted span, or a quote itself?"""
    inside = False
    mask = []
    for char in text:
        if char == '"':
            inside = not inside
            mask.append(True)
        else:
            mask.append(inside)
    return mask


def _stderr_redirections(text: str) -> list:
    """Every standalone stderr redirection in *text*, in order.

    Double quotes protect an operand here exactly as they do in
    ``_outside_double_quotes``, odd-count caveat included: broken quoting
    takes nothing out, which leaves the operator scan to refuse it. Single
    quotes do not protect, for the reason ``_split_connectors`` gives — but a
    ``'2>&1'`` glued to one is not a standalone token either way.
    """
    if text.count('"') % 2:
        return []
    quoted = _double_quoted(text)
    return [m for m in _STDERR_REDIRECTION.finditer(text) if not quoted[m.start()]]


def _take_stderr_redirections(text: str) -> tuple:
    """*text* without its stderr redirections, and the one each segment asked for.

    Neither form creates, truncates, or runs anything — they only say where
    that segment's stderr goes — so they are lifted out here rather than
    refused by the operator scan. Segments are counted the way
    ``_split_shell_pipes`` cuts them, so a redirection lands on the command
    that wrote it. Only the surrounding whitespace survives a removal: a
    newline elsewhere on the line must still reach the operator scan.
    """
    matches = _stderr_redirections(text)
    if not matches:
        return text, {}
    pipes = _pipe_positions(text)
    modes: Dict[int, str] = {}
    kept = []
    end = 0
    for match in matches:
        # sh's rule: a second redirection on one segment replaces the first.
        # cmd.exe's 2>nul is the same request as 2>/dev/null.
        modes[sum(1 for pipe in pipes if pipe < match.start())] = (
            _MERGE_STDERR if match.group(0) == _MERGE_STDERR else _DROP_STDERR
        )
        kept.append(text[end : match.start()])
        end = match.end()
    kept.append(text[end:])
    return "".join(kept), modes


def _as_cmd_redirections(text: str) -> str:
    """*text* with its stderr redirections spelled the way cmd.exe spells them.

    A Windows step runs as a string through cmd.exe, which applies the
    redirection per segment itself — the one thing this process cannot do for
    a pipeline it does not own.
    """
    out = []
    end = 0
    for match in _stderr_redirections(text):
        out.append(text[end : match.start()])
        out.append(_MERGE_STDERR if match.group(0) == _MERGE_STDERR else _WINDOWS_NULL)
        end = match.end()
    out.append(text[end:])
    return "".join(out)


def _skips_path_scan(token: str, granted: frozenset) -> bool:
    """True when this segment's operands are remote ids, so there is no path.

    Narrower than :func:`_is_granted_binary` on purpose, and the difference is
    the point: granting a LOCAL cli must not switch off the path check.
    ``gh issue view 42`` names an issue; ``git diff --no-index /etc/passwd``
    and ``python ../../x.py`` name files, and both are granted CLIs.
    """
    if not _is_granted_binary(token, granted):
        return False
    from gaia.skills.binaries import BINARY_POLICIES, normalize_binary

    policy = BINARY_POLICIES.get(normalize_binary(token))
    return policy is not None and policy.remote_operands


#: Interpreters that take a script as an operand, and how that script quotes.
_SCRIPT_DIALECTS = {
    "powershell": "powershell",
    "cmd": "cmd",
    **{shell: "posix" for shell in ("sh", "bash", "zsh", "dash", "ksh")},
    **{lang: "code" for lang in ("python", "py", "node", "perl", "ruby")},
}

#: The flags whose next operand is inline code, per code interpreter.
_CODE_SCRIPT_FLAGS = {
    "python": ("-c",),
    "py": ("-c",),
    "node": ("-e", "--eval", "-p", "--print"),
    "perl": ("-e", "-E"),
    "ruby": ("-e",),
}

#: What ends a word inside a script, per dialect. Path separators never do.
_SCRIPT_BREAKS = {
    "powershell": frozenset(" \t\r\n|;&<>(){},"),
    "cmd": frozenset(" \t\r\n|&<>()"),
    "code": frozenset(" \t\r\n|;&<>(){}[],=+"),
}
_SCRIPT_QUOTES = {"powershell": "'\"", "cmd": '"', "code": "'\"`"}

#: Commands that run another command named among their operands.
_COMMAND_WRAPPERS = frozenset(
    {
        "env",
        "timeout",
        "nice",
        "nohup",
        "stdbuf",
        "time",
        "xargs",
        "command",
        "exec",
        "setsid",
        "ionice",
        "taskset",
        "chrt",
        "flock",
        "sudo",
        "doas",
    }
)

#: Marks env's ``-S`` string, which env splits into a command line of its own.
_ENV_SPLIT = "env-split"
_ENV_SPLIT_ATTACHED = "env-split-attached"

#: Suffix on a position that may not be script after all: it is checked both
#: as one path and word by word.
_MAYBE = "?"

#: Marks a ``-EncodedCommand`` operand, which is base64 of UTF-16LE PowerShell.
_PS_ENCODED = "powershell-encoded"

#: Marks an interpreter's own ``/switch``: an option on every OS, never a path.
_SWITCH = "switch"

#: Marks ``/cdir``-style operands: cmd's run switch with the script attached.
_CMD_ATTACHED = "cmd-attached"

#: cmd.exe's own switches; ``/c``, ``/k`` and ``/r`` start the script.
_CMD_RUN_SWITCH = re.compile(r"/[ckr]", re.IGNORECASE)
_CMD_OWN_SWITCH = re.compile(r"/(?:[sqdauxy?]|[tefv]:[^/\\]*)", re.IGNORECASE)

#: PowerShell's own parameters, which it also accepts as ``/Name``.
_POWERSHELL_SWITCHES = (
    "command",
    "configurationname",
    "custompipename",
    "encodedarguments",
    "encodedcommand",
    "ec",
    "executionpolicy",
    "file",
    "help",
    "inputformat",
    "interactive",
    "login",
    "mta",
    "noexit",
    "nologo",
    "noninteractive",
    "noprofile",
    "outputformat",
    "settingsfile",
    "sta",
    "version",
    "windowstyle",
    "workingdirectory",
    "?",
)


def _is_slash_switch(word: str) -> bool:
    """Whether *word* has the ``/name`` shape of a Windows switch, on any host."""
    return re.fullmatch(r"/[^/\\]+", word) is not None and ".." not in word


def _is_powershell_switch(token: str) -> bool:
    """Whether *token* is ``/Name`` for one of PowerShell's own parameters."""
    if not _is_slash_switch(token):
        return False
    name = token[1:].lower()
    return any(switch.startswith(name) for switch in _POWERSHELL_SWITCHES)


def _interpreter_name(token: str) -> str:
    """*token* as the interpreter it runs: ``C:\\...\\pwsh.exe`` -> ``powershell``."""
    name = re.split(r"[\\/]", token)[-1].lower()
    if name.endswith(".exe"):
        name = name[: -len(".exe")]
    if re.fullmatch(r"python[\d.]*w?", name):
        return "python"
    return _PROGRAM_ALIASES.get(name, name)


def _powershell_script_positions(argv: list) -> Dict[int, str]:
    """Which of PowerShell's operands are script text.

    PowerShell runs everything from ``-Command`` (any prefix of it) or from its
    first non-switch operand onward as one script, so all of those are script.
    """
    positions: Dict[int, str] = {}
    index = 1
    while index < len(argv):
        token = argv[index]
        if not token.startswith(("-", "/")):
            break
        if _is_powershell_switch(token):
            positions[index] = _SWITCH
        name = token[1:].split(":", 1)[0].lower()
        if name and "command".startswith(name):
            index += 1
            break
        if name in ("e", "ec") or (
            len(name) >= 3 and "encodedcommand".startswith(name)
        ):
            if index + 1 < len(argv):
                positions[index + 1] = _PS_ENCODED
            index += 2
            continue
        if name and "file".startswith(name):
            # A script file and its arguments: ordinary operands, not script.
            return positions
        index += 1
    for body in range(index, len(argv)):
        positions[body] = "powershell"
    return positions


def _env_split_string(argv: list, index: int) -> Optional[Tuple[int, str]]:
    """``(position, text)`` when ``argv[index]`` is env's ``-S``/``--split-string``."""
    token = argv[index]
    if token.startswith("--"):
        name, sep, value = token.partition("=")
        if len(name) < 3 or not "--split-string".startswith(name):
            return None
        if sep:
            return index, value
    elif token.startswith("-") and "S" in token[1:]:
        value = token[token.index("S") + 1 :]
        if value:
            return index, value
    else:
        return None
    return (index + 1, argv[index + 1]) if index + 1 < len(argv) else None


def _env_wrapper_assignments(argv: list) -> list:
    """``(label, entry)`` for each path entry of the values ``env`` itself sets.

    Held to the same rule as a leading ``NAME=value``: ``PYTHONPATH`` decides
    which code the wrapped command imports.
    """
    operands = []
    index = 1
    while index < len(argv):
        token = argv[index]
        index += 1
        match = _ENV_ASSIGNMENT.fullmatch(token)
        if match is not None:
            operands.extend(
                (f"'{match[1]}='", entry)
                for entry in match[2].split(os.pathsep)
                if entry
            )
        elif token.startswith("--"):
            name = token.partition("=")[0]
            if "=" not in token and any(
                len(name) > 2 and long.startswith(name)
                for long in ("--unset", "--chdir", "--split-string")
            ):
                index += 1
        elif token.startswith("-") and len(token) > 1:
            takes = next((i for i, c in enumerate(token) if c in "uCS"), None)
            if takes == len(token) - 1:
                index += 1
        elif token != "-":
            break
    return operands


def _wrapped_script_positions(argv: list) -> Dict[int, str]:
    """Script positions of the command a wrapper (``env``, ``timeout``…) runs.

    Every operand that names an interpreter is tried as the wrapped command,
    so no wrapper's option grammar has to be modelled to find it.
    """
    positions: Dict[int, str] = {}
    for start in range(1, len(argv)):
        name = _interpreter_name(argv[start])
        if name not in _SCRIPT_DIALECTS and name not in _COMMAND_WRAPPERS:
            continue
        for index, dialect in _inline_script_positions(argv[start:]).items():
            if positions.get(start + index, _SWITCH).rstrip(_MAYBE) == _SWITCH:
                positions[start + index] = dialect
    if _interpreter_name(argv[0]) == "env":
        for index in range(1, len(argv)):
            split = _env_split_string(argv, index)
            if split is not None:
                attached = split[0] == index
                positions[split[0]] = _ENV_SPLIT_ATTACHED if attached else _ENV_SPLIT
    # A guessed interpreter may be a plain operand ('timeout 5 cat cmd /root/x').
    return {index: d.rstrip(_MAYBE) + _MAYBE for index, d in positions.items()}


def _inline_script_positions(argv: list) -> Dict[int, str]:
    """``{index: dialect}`` for each operand of *argv* that is inline script.

    Only the interpreters in ``_SCRIPT_DIALECTS``, run directly or behind a
    ``_COMMAND_WRAPPERS`` command, and only the operands their script flag names.
    Any other operand stays a single path candidate, except cmd's and
    PowerShell's own ``/switch`` operands, marked ``_SWITCH``.
    """
    program = _interpreter_name(argv[0])
    if program in _COMMAND_WRAPPERS:
        return _wrapped_script_positions(argv)
    dialect = _SCRIPT_DIALECTS.get(program)
    if dialect is None:
        return {}
    if dialect == "powershell":
        return _powershell_script_positions(argv)
    if dialect == "cmd":
        positions: Dict[int, str] = {}
        for index, token in enumerate(argv[1:], start=1):
            if _CMD_RUN_SWITCH.match(token):
                # cmd runs the rest of the line; '/cdir' carries it attached.
                positions[index] = _SWITCH if len(token) == 2 else _CMD_ATTACHED
                for body in range(index + 1, len(argv)):
                    positions[body] = "cmd"
                break
            if _CMD_OWN_SWITCH.fullmatch(token):
                positions[index] = _SWITCH
        return positions
    if dialect == "posix":
        return _posix_script_positions(argv)
    positions = {}
    reads_script = False
    # Past the first operand that is not the script, a later one may be an
    # argument rather than code ('-X utf8 -c …', 'x.py -c …'): check it both ways.
    settled = False
    for index, token in enumerate(argv[1:], start=1):
        # A code interpreter: its script flag takes the next operand, or
        # carries the code attached ('-cprint(1)', '--eval=...').
        if reads_script:
            positions[index] = dialect + (_MAYBE if settled else "")
            reads_script = False
            settled = True
            continue
        if not token.startswith("-"):
            settled = True
            continue
        flags = _CODE_SCRIPT_FLAGS[program]
        if token in flags or any(
            len(flag) == 2 and re.fullmatch(rf"-[A-Za-z]+{flag[1]}", token)
            for flag in flags
        ):
            # '-Ic' ends a cluster of single-letter flags with the script flag.
            reads_script = True
        elif any(
            token.startswith(flag + "=") or (len(flag) == 2 and token.startswith(flag))
            for flag in flags
        ):
            positions[index] = dialect + (_MAYBE if settled else "")
            settled = True
    return positions


def _posix_script_positions(argv: list) -> Dict[int, str]:
    """The ``-c`` script of ``sh``/``bash``…, past option values like ``-o pipefail``.

    Only the first operand is the script; the rest are its literal ``$0``,
    ``$1``… and stay plain path candidates.
    """
    reads_script = False
    takes_value = False
    for index, token in enumerate(argv[1:], start=1):
        if takes_value:
            takes_value = False
        elif token in ("-", "--"):
            script = index + 1
            return {script: "posix"} if reads_script and script < len(argv) else {}
        elif token.startswith(("-", "+")) and len(token) > 1:
            if token.startswith("--"):
                continue
            reads_script = reads_script or (token[0] == "-" and "c" in token[1:])
            takes_value = token[-1] in "oO"
        else:
            return {index: "posix"} if reads_script else {}
    return {}


def _split_script(body: str, dialect: str) -> list:
    """The words of an inline *body*, quotes removed, never raising.

    A quote-aware split rather than a full parser: it exists to find the path
    operands a script names, so an unterminated quote keeps its text as one word.
    In ``code``, a string literal is a word of its own and escapes are kept.
    """
    breaks = _SCRIPT_BREAKS[dialect]
    quotes = _SCRIPT_QUOTES[dialect]
    words: list = []
    current: list = []
    quote: Optional[str] = None

    def flush() -> None:
        if current:
            words.append("".join(current))
            current.clear()

    index = 0
    while index < len(body):
        char = body[index]
        nxt = body[index + 1 : index + 2]
        if quote is not None:
            if char == quote:
                if dialect == "powershell" and quote == "'" and nxt == "'":
                    current.append("'")
                    index += 2
                    continue
                quote = None
                if dialect == "code":
                    flush()
            elif nxt and (
                (dialect == "code" and char == "\\")
                or (dialect == "powershell" and quote == '"' and char == "`")
            ):
                current.append(char + nxt if dialect == "code" else nxt)
                index += 2
                continue
            else:
                current.append(char)
        elif char in quotes:
            if dialect == "code":
                flush()
            quote = char
        elif char in breaks:
            flush()
        else:
            current.append(char)
        index += 1
    flush()
    return words


#: A quoted string of path separators only: '\', "/", '\\'.
_PS_SEPARATOR_STRING = r"""(?:'[\\/]+'|"[\\/]+")"""
#: String methods and operators whose arguments are only searched for, never
#: part of what they return: ``.Split('\')``, ``-split '/'``.
_PS_SEARCH_ARGUMENTS = re.compile(
    r"\.(?:Split|Trim|TrimStart|TrimEnd|IndexOf|LastIndexOf|IndexOfAny"
    r"|LastIndexOfAny|StartsWith|EndsWith|Contains)\s*\([^()]*\)"
    rf"|-[ci]?split\s+{_PS_SEPARATOR_STRING}",
    re.IGNORECASE,
)
#: A replace whose search text is a separator: ``.Replace('\','/')``,
#: ``-replace '\\','/'``. The replacement is output, so it counts as text only
#: when it swaps one separator for another.
_PS_SEPARATOR_REPLACE = re.compile(
    rf"(\.Replace\s*\(\s*|-[ci]?replace\s+){_PS_SEPARATOR_STRING}"
    rf"(\s*,\s*)({_PS_SEPARATOR_STRING})?",
    re.IGNORECASE,
)


def _without_separator_strings(body: str) -> str:
    """*body* with the separator strings that are only text emptied.

    ``'\\'`` handed to a string method was read as a path, the drive root, and
    the guard refused the whole script. A separator a method can return
    (``'x'.Replace('x','\\')``, ``-join '\\'``) stays a path.
    """

    def empty(match: re.Match) -> str:
        return re.sub(_PS_SEPARATOR_STRING, "''", match.group(0))

    def empty_swap(match: re.Match) -> str:
        replacement = "''" if match.group(3) else ""
        return f"{match.group(1)}''{match.group(2)}{replacement}"

    body = _PS_SEPARATOR_REPLACE.sub(empty_swap, body)
    return _PS_SEARCH_ARGUMENTS.sub(empty, body)


def _script_words(body: str, dialect: str) -> list:
    """The words an inline script operand names, for the path check."""
    if dialect == _PS_ENCODED:
        try:
            body = base64.b64decode(body, validate=True).decode("utf-16-le")
        except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
            logger.debug("-EncodedCommand operand is not base64 UTF-16LE: %s", exc)
            return [body]
        dialect = "powershell"
    if dialect == _CMD_ATTACHED:
        body, dialect = body[2:], "cmd"
    if dialect == "posix":
        try:
            return _tokenize(body, bypass_gates=True)
        except ValueError:
            # sh refuses an unbalanced quote too; still check every word in it.
            return _split_script(body, "code")
    if dialect == "powershell":
        body = _without_separator_strings(body)
    words = _split_script(body, dialect)
    if dialect == "powershell":
        # '-Path:C:\x' binds its value with a colon.
        words = [
            w.split(":", 1)[1] if w.startswith("-") and ":" in w else w for w in words
        ]
    if dialect == "cmd":
        # 'dir /b' inside the script: a switch whichever OS checks the line.
        words = [w for w in words if not _is_slash_switch(w)]
    return words


def _gh_remote_positions(argv: list) -> set:
    """Indexes of *argv* that ``gh`` reads as GitHub ids, never as local paths.

    The ``-R``/``--repo`` value (``amd/gaia``) and the ``gh api`` endpoint
    (``repos/amd/gaia``). Every other ``gh`` operand is still scanned:
    ``--body-file`` and ``gist create`` do read local files.
    """
    if os.path.basename(argv[0]).lower().removesuffix(".exe") != "gh":
        return set()
    remote = set()
    seen_api = False
    value_next = False
    for index, token in enumerate(argv[1:], start=1):
        if value_next:
            value_next = False
            continue
        if token in ("-R", "--repo"):
            remote.add(index + 1)
            value_next = True
        elif token.startswith(("--repo=", "-R")) and token not in ("-R",):
            # --repo=x, -R=x and pflag's attached -Rx.
            remote.add(index)
        elif token == "api" and index == 1:
            seen_api = True
        elif seen_api and token in _GH_API_VALUE_FLAGS:
            value_next = True
        elif seen_api and not token.startswith("-"):
            remote.add(index)
            seen_api = False
    return remote


#: ``gh api`` flags whose next word is their value, not the endpoint.
_GH_API_VALUE_FLAGS = frozenset(
    {
        "-X",
        "--method",
        "-H",
        "--header",
        "-f",
        "--raw-field",
        "-F",
        "--field",
        "-q",
        "--jq",
        "-t",
        "--template",
        "-p",
        "--preview",
        "--hostname",
        "--cache",
        "--input",
    }
)


def _path_operands(argv: list) -> list:
    """``(label, operand)`` for every operand of *argv* the path check reads.

    An inline script is never one path: joined onto the cwd it named a file
    that does not exist and put the script text in the access prompt. Each
    word inside it is checked instead, so ``'C:\\x\\server.log'`` still is.
    """
    positions = _inline_script_positions(argv)
    operands = []
    wrapped = _interpreter_name(argv[0]) in _COMMAND_WRAPPERS
    for start, token in enumerate(argv[:-1] if wrapped else argv[:1]):
        if _interpreter_name(token) == "env":
            operands.extend(_env_wrapper_assignments(argv[start:]))
    remote = _gh_remote_positions(argv)
    for index, token in enumerate(argv[1:], start=1):
        if index in remote:
            continue
        dialect = positions.get(index)
        if dialect is None or dialect.endswith(_MAYBE):
            operands.append(("Argument", token))
        if dialect is None:
            continue
        dialect = dialect.rstrip(_MAYBE)
        if dialect == _SWITCH:
            continue
        if dialect in (_ENV_SPLIT, _ENV_SPLIT_ATTACHED):
            if dialect == _ENV_SPLIT_ATTACHED:
                token = _env_split_string(argv, index)[1]
            operands.extend(_path_operands(["env", *_script_words(token, "posix")]))
            continue
        label = f"Path in the {_interpreter_name(argv[0])} script"
        operands.extend((label, word) for word in _script_words(token, dialect))
    return operands


def _flag_path_values(arg: str) -> list:
    """Every string in *arg* the path check reads as a possible path.

    A flag can carry its value attached — ``--out=x``, ``-ox``, ``-Path:x`` —
    and that value is checked on its own, never only as part of the flag.
    """
    if not arg.startswith("-"):
        return [arg]
    if "=" in arg:
        return [arg.split("=", 1)[1]]
    values = [arg] if os.sep in arg or "/" in arg else []
    if not arg.startswith("--") and len(arg) > 2:
        values.append(arg[2:])
    _, colon, value = arg.partition(":")
    # '-ihttps://…' is a URL, not '-ihttps' bound to the path '//…'.
    if colon and value and "://" not in arg and not re.match(r"[A-Za-z]:", arg[2:]):
        values.append(value)
    return values


def _protected_folder(resolved_path: str) -> Optional[str]:
    """The credential folder *resolved_path* sits in, whatever the allowed scope.

    Raises:
        UncheckablePathError: *resolved_path* is not a file on this PC.
    """
    from gaia import security

    canonical = Path(canonical_path(resolved_path, for_comparison=True))
    for folder in security.SECRET_DIRECTORIES:
        if security._path_is_within(canonical, Path(folder)):
            return folder
    return None


def _credential_file_name(name: str) -> bool:
    """Whether a file called *name* is one ``PathValidator.is_read_blocked`` refuses."""
    from gaia import security

    return security.is_credential_file_name(name)


def _credential_file(candidate_path: str, cwd: str) -> Optional[str]:
    """The credential file *candidate_path* reads from *cwd*, or None."""
    from gaia import security

    return security.credential_file_read(candidate_path, cwd)


#: Programs that print a file's contents, so a wildcard operand reads every match.
_CONTENT_READERS = frozenset(
    {
        "cat",
        "type",
        "more",
        "less",
        "head",
        "tail",
        "nl",
        "tac",
        "strings",
        "xxd",
        "od",
        "hexdump",
        "base64",
        "base32",
        "zcat",
        "bat",
        "batcat",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "findstr",
        "get-content",
        "gc",
        "select-string",
        "sls",
    }
)

#: grep's long options, and whether each takes a value. GNU grep also takes
#: any unique prefix of one: ``--no-f`` is ``--no-filename``.
_GREP_LONG = {
    "after-context": True,
    "before-context": True,
    "context": True,
    "binary-files": True,
    "devices": True,
    "directories": True,
    "exclude": True,
    "exclude-from": True,
    "exclude-dir": True,
    "file": True,
    "include": True,
    "label": True,
    "max-count": True,
    "regexp": True,
    "group-separator": True,
    "basic-regexp": False,
    "binary": False,
    "byte-offset": False,
    "color": False,
    "colour": False,
    "count": False,
    "dereference-recursive": False,
    "extended-regexp": False,
    "files-with-matches": False,
    "files-without-match": False,
    "fixed-strings": False,
    "help": False,
    "ignore-case": False,
    "no-ignore-case": False,
    "initial-tab": False,
    "invert-match": False,
    "line-buffered": False,
    "line-number": False,
    "line-regexp": False,
    "no-filename": False,
    "no-group-separator": False,
    "no-messages": False,
    "null": False,
    "null-data": False,
    "only-matching": False,
    "perl-regexp": False,
    "quiet": False,
    "recursive": False,
    "silent": False,
    "text": False,
    "version": False,
    "with-filename": False,
    "word-regexp": False,
}

#: ripgrep's long options. It takes no abbreviations.
_RG_LONG = {
    **{
        name: True
        for name in (
            "regexp",
            "file",
            "glob",
            "iglob",
            "type",
            "type-not",
            "type-add",
            "type-clear",
            "after-context",
            "before-context",
            "context",
            "max-count",
            "max-columns",
            "max-depth",
            "max-filesize",
            "threads",
            "replace",
            "encoding",
            "pre",
            "pre-glob",
            "sort",
            "sortr",
            "colors",
            "color",
            "context-separator",
            "field-match-separator",
            "field-context-separator",
            "path-separator",
            "ignore-file",
            "engine",
            "dfa-size-limit",
            "regex-size-limit",
        )
    },
    **{
        name: False
        for name in (
            "hidden",
            "no-hidden",
            "no-ignore",
            "no-ignore-vcs",
            "no-ignore-dot",
            "no-ignore-global",
            "no-ignore-parent",
            "no-ignore-exclude",
            "no-ignore-files",
            "no-require-git",
            "ignore-case",
            "smart-case",
            "case-sensitive",
            "fixed-strings",
            "word-regexp",
            "line-regexp",
            "invert-match",
            "count",
            "count-matches",
            "files",
            "files-with-matches",
            "files-without-match",
            "line-number",
            "no-line-number",
            "column",
            "no-column",
            "with-filename",
            "no-filename",
            "heading",
            "no-heading",
            "pretty",
            "json",
            "only-matching",
            "multiline",
            "multiline-dotall",
            "follow",
            "no-follow",
            "text",
            "binary",
            "no-binary",
            "search-zip",
            "pcre2",
            "auto-hybrid-regex",
            "crlf",
            "null",
            "null-data",
            "quiet",
            "trim",
            "no-messages",
            "no-config",
            "one-file-system",
            "unrestricted",
            "vimgrep",
            "byte-offset",
            "stats",
            "passthru",
            "no-unicode",
            "max-columns-preview",
            "line-buffered",
            "block-buffered",
            "sort-files",
        )
    },
}

#: ``git grep``'s long options; git takes a unique prefix of one too.
_GIT_GREP_LONG = {
    **{
        name: True
        for name in (
            "after-context",
            "before-context",
            "context",
            "max-depth",
            "max-count",
            "threads",
        )
    },
    **{
        name: False
        for name in (
            "cached",
            "untracked",
            "no-index",
            "exclude-standard",
            "no-exclude-standard",
            "recurse-submodules",
            "text",
            "textconv",
            "no-textconv",
            "ignore-case",
            "invert-match",
            "word-regexp",
            "full-name",
            "extended-regexp",
            "basic-regexp",
            "perl-regexp",
            "fixed-strings",
            "line-number",
            "column",
            "files-with-matches",
            "name-only",
            "files-without-match",
            "null",
            "only-matching",
            "count",
            "color",
            "no-color",
            "break",
            "heading",
            "show-function",
            "function-context",
            "and",
            "or",
            "not",
            "all-match",
            "quiet",
            "recursive",
            "no-recursive",
        )
    },
}

#: How each search tool reads its flags.
_SEARCH_FLAVORS = {
    "grep": {
        "long": _GREP_LONG,
        "prefixes": True,
        "value_short": "efmABCdD",
        "known_short": "abcdefhilmnoqrsuvwxyzABCDEFGHILPRTUVZ0123456789",
        "recursive_short": "rR",
        "recursive_long": ("recursive", "dereference-recursive"),
        "follow_short": "R",
        "follow_long": ("dereference-recursive",),
        "always_recursive": False,
    },
    "rg": {
        "long": _RG_LONG,
        "prefixes": False,
        "value_short": "efgtTABCmMjrEd",
        "known_short": "0123456789aABcCdeEfFgHhiIjlLmMnNopqrsStTuUvVwxz.",
        "recursive_short": "",
        "recursive_long": (),
        "follow_short": "L",
        "follow_long": ("follow",),
        "always_recursive": True,
    },
    "git": {
        "long": _GIT_GREP_LONG,
        "prefixes": True,
        "value_short": "efABCm",
        "known_short": "aiIvwcElLnoqHhzefABCFGPWpOm0123456789",
        "recursive_short": "",
        "recursive_long": (),
        "follow_short": "",
        "follow_long": (),
        "always_recursive": True,
    },
}

_LONG_ALIASES = {"colour": "color"}


def _long_option(name: str, table: dict, prefixes: bool) -> Optional[str]:
    """The long option *name* spells in *table*, allowing a unique prefix; else None."""
    if name in table:
        return _LONG_ALIASES.get(name, name)
    if not prefixes or not name:
        return None
    matches = {_LONG_ALIASES.get(o, o) for o in table if o.startswith(name)}
    return matches.pop() if len(matches) == 1 else None


_COMMAND_BREAKS = frozenset({"|", "||", "&&", ";", "&"})

_WILDCARD = re.compile(r"[*?\[]")

_GREP_PROGRAMS = frozenset({"grep", "egrep", "fgrep"})


def _parse_grep(args: list, flavor: str = "grep") -> dict:
    """How a grep-style command reads *args*: its pattern, files and switches.

    ``files`` holds the operands searched; the pattern operand is not one, so
    ``grep .env .gitignore`` searches ``.gitignore`` only. ``pattern_files``
    are the ``-f`` files the patterns come from. ``unknown`` is set when an
    option is one this check does not know, so what it does is unknown too.
    ``dangling`` is set when the last option still wants its value, so a word
    added after it would become that value. ``follows`` is set when the
    search follows the links it meets inside a folder.
    """
    spec = _SEARCH_FLAVORS[flavor]
    table = spec["long"]
    parsed: dict = {
        "recursive": spec["always_recursive"],
        "follows": False,
        "unknown": False,
        "dangling": False,
        "includes": [],
        "excludes": [],
        "pattern_files": [],
        "files": [],
    }
    pattern_given = False
    positional: list = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            positional.extend(args[index:])
            break
        if arg.startswith("--"):
            written, eq, value = arg[2:].partition("=")
            name = _long_option(written, table, spec["prefixes"])
            if name is None:
                parsed["unknown"] = True
                continue
            if table.get(name) and not eq:
                parsed["dangling"] = index >= len(args)
                value = args[index] if index < len(args) else ""
                index += 1
            if name in spec["recursive_long"] or (
                name == "directories" and value == "recurse"
            ):
                parsed["recursive"] = True
            if name in spec["follow_long"]:
                parsed["follows"] = True
            elif name == "no-follow":
                parsed["follows"] = False
            if name in ("regexp", "file"):
                pattern_given = True
                if name == "file":
                    parsed["pattern_files"].append(value)
            elif name in ("glob", "iglob") and value.startswith("!"):
                parsed["excludes"].append(value[1:])
            elif name in ("include", "glob", "iglob"):
                parsed["includes"].append(value)
            elif name == "exclude":
                parsed["excludes"].append(value)
            continue
        if arg.startswith("-") and len(arg) > 1:
            for offset, flag in enumerate(arg[1:], start=1):
                if flag not in spec["known_short"]:
                    parsed["unknown"] = True
                if flag in spec["recursive_short"]:
                    parsed["recursive"] = True
                if flag in spec["follow_short"]:
                    parsed["follows"] = True
                if flag in spec["value_short"]:
                    pattern_given = pattern_given or flag in "ef"
                    value = arg[offset + 1 :]
                    if not value:
                        parsed["dangling"] = index >= len(args)
                        value = args[index] if index < len(args) else ""
                        index += 1
                    if flag == "f":
                        parsed["pattern_files"].append(value)
                    elif flag == "d" and flavor == "grep" and value == "recurse":
                        parsed["recursive"] = True
                    elif flag == "g" and flavor == "rg":
                        if value.startswith("!"):
                            parsed["excludes"].append(value[1:])
                        else:
                            parsed["includes"].append(value)
                    break
            continue
        positional.append(arg)
    parsed["files"] = positional if pattern_given else positional[1:]
    return parsed


def _grep_roots(
    args: list, flavor: str = "grep", fed: bool = False
) -> Tuple[list, dict]:
    """``(roots, parsed)`` for a recursive search; no roots when not recursive.

    Each root is ``(root, includes, excludes)``; *parsed* is :func:`_parse_grep`'s.
    *fed* marks a search given its files on stdin by ``xargs``, which may be
    any file under the folder, so it counts as recursive.
    """
    parsed = _parse_grep(args, flavor)
    if not parsed["recursive"] and not fed:
        return [], parsed
    roots = [
        (root, parsed["includes"], parsed["excludes"])
        for root in parsed["files"] or ["."]
    ]
    return roots, parsed


#: git's own options that take a value, before its subcommand.
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})


def _git_grep_args(args: list) -> Optional[Tuple[str, list]]:
    """``(base, grep_args)`` for ``git [options] grep ...``; None for another subcommand."""
    base = ""
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg in _GIT_VALUE_OPTIONS:
            if arg == "-C" and index < len(args):
                base = os.path.join(base, args[index])
            index += 1
            continue
        if arg.startswith("-"):
            continue
        return (base, args[index:]) if arg == "grep" else None
    return None


def _search_roots(command: list, fed: bool = False) -> Tuple[str, list, Optional[dict]]:
    """``(flavor, roots, parsed)`` when *command* is a recursive grep, rg or git grep.

    Each root is ``(root, includes, excludes)``. *flavor* is "" and *roots*
    empty for any other command. *fed* is :func:`_grep_roots`'s.
    """
    if not command:
        return "", [], None
    program = _interpreter_name(command[0])
    if program in _GREP_PROGRAMS:
        flavor, base, args = "grep", "", command[1:]
    elif program == "rg":
        flavor, base, args = "rg", "", command[1:]
    elif program == "git":
        found = _git_grep_args(command[1:])
        if found is None:
            return "", [], None
        flavor, (base, args) = "git", found
    else:
        return "", [], None
    roots, parsed = _grep_roots(args, flavor, fed)
    if not roots:
        return "", [], None
    if base:
        roots = [(os.path.join(base, r), inc, exc) for r, inc, exc in roots]
    return flavor, roots, parsed


def _searches_in(command: list) -> list:
    """``(flavor, roots, parsed, fed)`` for each search *command* may run.

    Run directly or behind launchers (``env``, ``timeout``, ``xargs``...),
    under every reading of their options. *fed* marks one behind ``xargs``.
    """
    found = []
    for start in [0, *command_starts(command)]:
        fed = any(_interpreter_name(word) == "xargs" for word in command[:start])
        flavor, roots, parsed = _search_roots(command[start:], fed)
        if roots:
            found.append((flavor, roots, parsed, fed))
    return found


def _case_folded_glob(glob: str) -> str:
    """*glob* matching any letter case: ``.env`` -> ``.[eE][nN][vV]``."""
    return "".join(
        f"[{char.lower()}{char.upper()}]" if char.isalpha() else char for char in glob
    )


def _credential_globs() -> List[str]:
    """A glob for every credential file name and extension the read tools refuse."""
    from gaia import security

    names = sorted({name.lower() for name in security.SENSITIVE_FILE_NAMES})
    return names + [f"*{ext}" for ext in sorted(security.SENSITIVE_EXTENSIONS)]


def _grep_exclusion_patterns() -> List[str]:
    """grep's exclude patterns for every credential file, one ``--exclude`` each."""
    return [_case_folded_glob(glob) for glob in _credential_globs()]


def _credential_exclusions(flavor: str) -> List[str]:
    """The arguments that keep every credential file out of a *flavor* search.

    They go after the user's own: in grep and rg the last matching
    include/exclude wins, and an exclude pathspec only ever narrows git's.
    grep gets one ``--exclude`` per pattern, which GNU and BSD (macOS) grep
    both take; it runs as argv, so no shell expands them.
    """
    if flavor == "grep":
        return [f"--exclude={pattern}" for pattern in _grep_exclusion_patterns()]
    globs = _credential_globs()
    if flavor == "rg":
        return [f"--iglob=!{glob}" for glob in globs]
    return [f":(top,exclude,icase,glob)**/{glob}" for glob in globs]


def _rewritable_search(segment: list) -> str:
    """The flavor of the recursive search *segment* is, if exclusions can go at its end.

    "" unless *segment* is itself a grep, rg or git grep (no launcher in
    front), and the exclusions cannot be misread: no option this check does
    not know, no ``--`` that would make them operands, no last option still
    waiting for its value, and no POSIX argument order, where grep stops
    reading options at its first operand.
    """
    found = _searches_in(segment)
    flavor, roots, parsed = _search_roots(segment)
    if len(found) != 1 or not roots or parsed is None:
        return ""
    if parsed["unknown"] or parsed["dangling"]:
        return ""
    if flavor in ("grep", "rg") and "--" in segment:
        return ""
    if flavor == "grep" and (
        "POSIXLY_CORRECT" in os.environ or _greps_expand_arguments()
    ):
        return ""
    return flavor


def _greps_expand_arguments() -> bool:
    """Whether grep wildcard-expands its own arguments, quoted ones included.

    Git for Windows' grep does, so a planted file name can turn any word
    into ``--`` and the exclusions into operands. There a recursive grep is
    refused over credential files; rg and git grep do not expand.
    """
    return os.name == "nt"


#: What a POSIX shell acts on outside quotes.
_SHELL_ACTIVE = frozenset("#$`*?[]{}~<>|&;()!\n\r")


def _needs_shell(text: str) -> bool:
    """Whether *text* uses anything a shell would act on, so its words are not plain argv.

    Comments, expansions, globs, redirections and operators outside quotes,
    and ``$`` or a backtick inside double quotes, all count. On Windows a
    ``%``, a ``^`` or a backslash before a quote does too: cmd.exe and the
    Windows argument rules read those differently from the words checked here.
    """
    windows = _pipe_dialect() == "cmd"
    if windows and (re.search(r'\\"', text) or any(c in text for c in "%^")):
        return True
    quote = ""
    for char in text:
        if quote == "'":
            quote = "" if char == "'" else quote
        elif quote == '"':
            if char == '"':
                quote = ""
            elif char in "$`":
                return True
        elif char in "'\"":
            quote = char
        elif char in _SHELL_ACTIVE:
            return True
    return bool(quote)


def _search_plan(command: str, steps: list) -> Optional[Tuple[list, str]]:
    """``(argv, flavor)`` when *command* is one grep, rg or git grep to run excluded.

    None for any other line. :func:`_searched_as_argv` runs it with no shell
    and the exclusions appended, so nothing re-reads the words: a line using
    any shell feature (a pipe, ``&&``, ``;``, a redirection, a comment, an
    expansion, a glob, an assignment) or an ``@file`` word, which Git for
    Windows' grep expands into more arguments, gets None, and the path check
    refuses it when the tree it searches holds a credential file.
    """
    if len(steps) != 1 or len(steps[0].segments) != 1:
        return None
    step = steps[0]
    if any(step.envs or ()) or any(step.stderr_modes or ()) or _needs_shell(command):
        return None
    segment = step.segments[0]
    if any(word.startswith("@") for word in segment):
        return None
    flavor = _rewritable_search(segment)
    if not flavor:
        return None
    return list(segment), flavor


@contextlib.contextmanager
def _searched_as_argv(step: "_Step", plan: Optional[Tuple[list, str]], cwd: str):
    """*step* to run: as argv with the credential exclusions when *plan* says so.

    A grep that follows no links, over a tree in *cwd* with no credential
    file, gets none: the tree check does not descend linked folders.
    """
    if plan is None:
        yield step
        return
    argv, flavor = plan
    words = _credential_exclusions(flavor)
    parsed = _search_roots(argv)[2]
    if (
        flavor == "grep"
        and parsed is not None
        and not parsed["follows"]
        and _bulk_read_credential(argv, cwd) is None
    ):
        words = []
    yield dataclasses.replace(step, segments=[[*argv, *words]], argv_only=True)


#: A git object name: an abbreviated or full hash, which may name a blob.
_GIT_OBJECT_ID = re.compile(r"[0-9a-fA-F]{4,64}")


def _git_object_reads(command: list) -> Tuple[Optional[str], bool]:
    """``(operand, unknown)`` for the git objects a ``git grep`` in *command* searches.

    *operand* is a ``<rev>:<path>`` operand whose path names a credential
    file: git greps that blob whole, past any exclusion. *unknown* is set
    when an operand is an object hash or ``^{blob}``, whose content cannot
    be judged from here.
    """
    unknown = False
    for flavor, _, parsed, _ in _searches_in(command):
        if flavor != "git" or parsed is None:
            continue
        for operand in parsed["files"]:
            rev, colon, path = operand.partition(":")
            if colon and rev and not re.fullmatch(r"[A-Za-z]", rev):
                name = re.split(r"[\\/]", path.rstrip("\\/"))[-1]
                if name and _credential_file_name(name):
                    return operand, unknown
            if _GIT_OBJECT_ID.fullmatch(operand) or "^{blob}" in operand:
                unknown = True
    return None, unknown


def _findstr_parse(args: list) -> Tuple[bool, list, list]:
    """``(recursive, files, lists)`` for ``findstr``; the search string is not a file.

    *lists* are the ``/g:`` and ``/f:`` files it reads strings or names from.
    """
    recursive = pattern_given = False
    folders: list = []
    lists: list = []
    positional: list = []
    for arg in args:
        if arg[:1] in ("/", "-") and len(arg) > 1:
            head, colon, value = arg[1:].partition(":")
            if colon:
                if head.lower() in ("c", "g"):
                    pattern_given = True
                if head.lower() in ("g", "f"):
                    lists.append(value)
                elif head.lower() == "d":
                    folders.extend(f for f in value.split(";") if f)
            elif head.isalpha() and "s" in head.lower():
                recursive = True
            continue
        positional.append(arg)
    specs = positional if pattern_given else positional[1:]
    if folders:
        specs = [os.path.join(folder, spec) for folder in folders for spec in specs]
    return recursive, specs, lists


def _findstr_roots(args: list) -> list:
    """``(spec, [], [])`` for each file spec of ``findstr /s``; [] without ``/s``."""
    recursive, specs, _ = _findstr_parse(args)
    if not recursive:
        return []
    return [(spec, [], []) for spec in specs]


_SELECT_STRING = ("select-string", "sls")
_CHILD_ITEM = ("get-childitem", "gci", "ls", "dir", "childitem")
_PS_PATH_PARAMS = ("-path", "-literalpath", "-lp", "-pspath")


def _select_string_roots(words: list) -> list:
    """Roots of a PowerShell ``Select-String`` that recurses, or []."""
    lowered = [w.lower() for w in words]
    if not any(w in _SELECT_STRING for w in lowered):
        return []
    if not any(len(w) > 1 and "-recurse".startswith(w) for w in lowered):
        return []
    roots: list = []
    includes: list = []
    for index, word in enumerate(lowered[:-1]):
        value = words[index + 1]
        if word in _PS_PATH_PARAMS:
            roots.append(value)
        elif word in ("-include", "-filter"):
            includes.extend(v for v in value.split(",") if v)
        elif word in _CHILD_ITEM:
            if not value.startswith("-"):
                roots.append(value)
    return [(root, includes, []) for root in roots or ["."]]


def _split_commands(words: list) -> list:
    """``(command, piped)`` for each command in *words*; *piped* when ``|`` follows."""
    commands: list = [[]]
    piped: list = []
    for word in words:
        if word in _COMMAND_BREAKS:
            piped.append(word == "|")
            commands.append([])
        else:
            commands[-1].append(word)
    piped.append(False)
    return list(zip(commands, piped))


def _bulk_read_roots(words: list, rewritten: bool = False) -> list:
    """``(spec, includes, excludes, tree, links_only)`` for each folder-wide read in *words*.

    A recursive search reads every file under its root (*tree*); a reader
    given a wildcard reads every match in one folder. Each spec is a folder
    or a folder/glob.

    With *rewritten*, the first command is a search that skips credential
    files by name already, so only a link hiding one under another name
    counts (*links_only*): in its root folder, and through its whole tree
    when it follows links.
    """
    commands = _split_commands(words)
    roots: list = []
    searches: set = set()
    for index, (command, _) in enumerate(commands):
        if not command:
            continue
        found = _searches_in(command)
        found += [
            ("findstr", _findstr_roots(command[start + 1 :]), None, False)
            for start in [0, *command_starts(command)]
            if _interpreter_name(command[start]) == "findstr"
        ]
        found = [search for search in found if search[1]]
        if not found:
            continue
        searches.add(index)
        for _, search_roots, parsed, _ in found:
            if not (rewritten and index == 0 and parsed is not None):
                roots.extend((*root, True, False) for root in search_roots)
                continue
            roots.extend((*root, False, True) for root in search_roots)
            if parsed["follows"]:
                roots.extend((*root, True, True) for root in search_roots)
    for command, _ in commands:
        if not command:
            continue
        roots.extend(
            (spec, [], [], True, False) for spec in _other_search_roots(command)
        )
        # An @file word can add any operand, so the current folder counts too.
        if _git_object_reads(command)[1] or (
            any(word.startswith("@") for word in command) and _searches_in(command)
        ):
            roots.append((".", [], [], True, False))
    roots.extend((*root, True, False) for root in _select_string_roots(words))
    if any(_interpreter_name(w) in _CONTENT_READERS for w in words):
        roots.extend(
            (word, [], [], False, False)
            for index, (command, _) in enumerate(commands)
            if index not in searches
            for word in command
            if not word.startswith("-") and _WILDCARD.search(word)
        )
    return roots


#: Search tools that walk a folder tree themselves, with no exclusions from here.
_TREE_SEARCHERS = frozenset(
    {"rgrep", "ugrep", "ug", "ag", "ack", "ack-grep", "sift", "pt"}
)

#: find's actions that run a command on every file it finds.
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})

#: fd's options that run a command on every file it finds.
_FD_EXEC = ("-x", "-X", "--exec", "--exec-batch")


def _other_search_roots(command: list) -> list:
    """Folders a tree-walking tool *command* runs reads every file under.

    ``rgrep``, ``ugrep``, ``ag``, ``ack``, ``sift``, ``busybox grep -r``,
    ``fd -x``/``-X`` and ``find -exec`` cannot be given the exclusions, so
    their trees are checked whole. Their option grammars are not parsed:
    every operand counts as a folder, and the current folder always does.
    """
    roots: list = []
    for start in [0, *command_starts(command)]:
        program = _interpreter_name(command[start])
        args = command[start + 1 :]
        if (
            program == "busybox"
            and args
            and _interpreter_name(args[0]) in _GREP_PROGRAMS
        ):
            roots.extend(root for root, _, _ in _grep_roots(args[1:])[0])
        elif program in _TREE_SEARCHERS or (
            program in ("fd", "fdfind")
            and any(a.split("=")[0] in _FD_EXEC for a in args)
        ):
            roots.extend([".", *(a for a in args if not a.startswith("-"))])
        elif program == "find" and _FIND_EXEC & set(args):
            starts = []
            for arg in args:
                if arg.startswith("-") or arg in ("(", "!"):
                    break
                starts.append(arg)
            roots.extend(starts or ["."])
    return roots


#: Programs and cmdlets that print, search, copy or encode a file they are
#: given. Only these make a credential-file operand a read: ``rm .env``,
#: ``git add .env``, ``mv``, ``chmod`` and an editor do not put it in the output.
_CREDENTIAL_READERS = _CONTENT_READERS | frozenset(
    {
        "awk",
        "gawk",
        "mawk",
        "sed",
        "sort",
        "uniq",
        "cut",
        "diff",
        "jq",
        "yq",
        "iconv",
        "cp",
        "copy",
        "xcopy",
        "robocopy",
        "scp",
        "rsync",
        "copy-item",
        "cpi",
        "certutil",
        "openssl",
    }
)

#: Flags whose value is a file kept out of the run, never read for output.
_EXCLUDING_FLAGS = frozenset({"--exclude", "--exclude-dir", "-exclude", "/x"})

#: Uploaders that read a file named ``@file`` (curl -F x=@f, -d @f) or after -T.
_UPLOADERS = frozenset({"curl", "wget", "http", "https", "xh", "httpie"})

#: The file an upload word names after ``@`` or ``=<``; text or a URL has none.
_UPLOAD_FILE = re.compile(r"[\w.\[\]=:-]*?(?:@|=<)\"?(.+)", re.S)

#: curl options whose value is sent as written, ``@`` and all.
_SENT_AS_TYPED = frozenset({"--data-raw", "--form-string"})

#: Calls a non-Python inline script reads a file with.
_CODE_READ_CALLS = re.compile(
    r"readFileSync|readFile|createReadStream|\bopen\b|File\.read|IO\.read|slurp"
)

_COPIERS = frozenset(
    {"cp", "copy", "xcopy", "robocopy", "scp", "rsync", "copy-item", "cpi"}
)

#: Each copier's flags that take a value, which is never a file it copies.
_COPIER_VALUE_FLAGS = {
    "cp": frozenset({"-S", "--suffix"}),
    "scp": frozenset({"-i", "-F", "-P", "-o", "-c", "-l", "-S", "-J", "-D", "-X"}),
    "rsync": frozenset(
        {
            "-e",
            "--rsh",
            "-f",
            "--filter",
            "--exclude",
            "--include",
            "--exclude-from",
            "--include-from",
            "--files-from",
            "-T",
            "--temp-dir",
            "--log-file",
            "--partial-dir",
            "--backup-dir",
            "--suffix",
            "--chmod",
            "--chown",
            "-B",
            "--block-size",
            "--password-file",
            "--link-dest",
            "--compare-dest",
            "--copy-dest",
            "--timeout",
            "--port",
            "--bwlimit",
            "--max-size",
            "--min-size",
        }
    ),
}

#: Copy-Item's parameters that take a value other than a source path.
_COPY_ITEM_VALUES = (
    "-filter",
    "-include",
    "-exclude",
    "-credential",
    "-tosession",
    "-fromsession",
)

#: ``openssl`` options whose value is a file it writes.
_OPENSSL_OUTPUTS = frozenset({"-out", "-keyout"})

#: sed text that writes somewhere other than the file it edits.
_SED_TO_TERMINAL = re.compile(r"/dev/(?:stdout|stderr|fd/|tty)|/proc/self/fd")


def _copier_sources(program: str, args: list) -> list:
    """The files a copy reads: every operand but its destination."""
    if program in ("copy-item", "cpi"):
        return _copy_item_sources(args)
    value_flags = _COPIER_VALUE_FLAGS.get(program, frozenset())
    positional: list = []
    dest_named = False
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            positional.extend(args[index:])
            break
        if program == "robocopy" and arg.lower() in ("/xf", "/xd"):
            # Every word up to the next switch is a name it skips.
            while index < len(args) and not args[index].startswith("/"):
                index += 1
            continue
        if program == "cp" and arg.startswith(("-t", "--target-directory")):
            dest_named = True
            if arg in ("-t", "--target-directory"):
                index += 1
            continue
        if arg.startswith("-") and len(arg) > 1:
            if arg in value_flags:
                index += 1
            continue
        if program in ("copy", "xcopy", "robocopy") and _is_slash_switch(arg):
            continue
        positional.append(arg)
    if program == "robocopy":
        if not positional:
            return []
        source = positional[0]
        return [source] + [os.path.join(source, name) for name in positional[2:]]
    if program == "copy":
        # 'copy a+b dest' joins its sources with '+'.
        positional = [p for word in positional for p in word.split("+") if p]
    if dest_named or len(positional) < 2:
        return positional
    return positional[:-1]


def _copy_item_sources(args: list) -> list:
    """The files ``Copy-Item`` reads: its path, never its destination."""
    sources: list = []
    positional: list = []
    dest_named = False
    index = 0
    while index < len(args):
        arg = args[index]
        lowered = arg.lower()
        index += 1
        if lowered.startswith("-") and len(lowered) > 1:
            value = args[index] if index < len(args) else ""
            if len(lowered) > 2 and "-destination".startswith(lowered):
                dest_named = True
                index += 1
            elif lowered in _PS_PATH_PARAMS:
                sources.extend(v for v in value.split(",") if v)
                index += 1
            elif any(
                len(lowered) > 2 and p.startswith(lowered) for p in _COPY_ITEM_VALUES
            ):
                index += 1
            continue
        positional.append(arg)
    if sources:
        # With the path named, a positional operand is the destination.
        return sources
    if dest_named or len(positional) < 2:
        return positional
    return positional[:-1]


def _sed_in_place(args: list) -> bool:
    """Whether ``sed`` edits its files in place and prints none of them."""
    in_place = any(
        re.match(r"-[nErsuz]*i", arg) is not None or arg.startswith("--in-place")
        for arg in args
    )
    if not in_place:
        return False
    # A script read from a file, or one that writes to the terminal, may print.
    if any(arg in ("-f", "--file") or arg.startswith("--file=") for arg in args):
        return False
    return not any(_SED_TO_TERMINAL.search(arg) for arg in args)


def _sed_files(args: list) -> list:
    """The files ``sed`` reads; its script operand is not one."""
    script_given = False
    positional: list = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg in ("-e", "--expression", "-l", "--line-length"):
            script_given = script_given or arg in ("-e", "--expression")
            index += 1
            continue
        if arg in ("-f", "--file"):
            # A script file is read: its text can surface in an error.
            script_given = True
            if index < len(args):
                positional.append(args[index])
                index += 1
            continue
        if arg.startswith("-") and len(arg) > 1:
            if arg.startswith("--file="):
                positional.append(arg.split("=", 1)[1])
            script_given = script_given or arg.startswith(("--expression=", "--file="))
            continue
        positional.append(arg)
    return positional if script_given else positional[1:]


def _select_string_files(args: list) -> list:
    """The files ``Select-String`` reads; its ``-Pattern`` is not one."""
    files: list = []
    positional: list = []
    pattern_named = False
    index = 0
    while index < len(args):
        arg = args[index]
        lowered = arg.lower()
        index += 1
        if lowered.startswith("-") and len(lowered) > 1:
            value = args[index] if index < len(args) else ""
            if len(lowered) > 3 and "-pattern".startswith(lowered):
                pattern_named = True
                index += 1
            elif lowered in _PS_PATH_PARAMS:
                files.extend(v for v in value.split(",") if v)
                index += 1
            elif lowered in ("-encoding", "-context", "-include", "-exclude"):
                index += 1
            continue
        positional.append(arg)
    return files + (positional if pattern_named else positional[1:])


def _reader_operands(command: list) -> list:
    """The operands *command*'s reader program reads as files.

    A copy's destination, an ``openssl -out`` file, a search pattern and the
    files of an in-place ``sed`` edit are not reads: none of them puts the
    file's contents into the output.
    """
    start = next(
        (
            index
            for index, word in enumerate(command)
            if _interpreter_name(word) in _CREDENTIAL_READERS
        ),
        None,
    )
    if start is None:
        return []
    program = _interpreter_name(command[start])
    args = command[start + 1 :]
    if program in _COPIERS:
        return _copier_sources(program, args)
    if program in _GREP_PROGRAMS or program == "rg":
        parsed = _parse_grep(args, "rg" if program == "rg" else "grep")
        return parsed["pattern_files"] + parsed["files"]
    if program == "findstr":
        _, files, lists = _findstr_parse(args)
        return lists + files
    if program in _SELECT_STRING:
        return _select_string_files(args)
    if program == "sed":
        return [] if _sed_in_place(args) else _sed_files(args)
    operands: list = []
    previous = ""
    for word in args:
        skip = previous.lower() in _EXCLUDING_FLAGS or (
            program == "openssl" and previous in _OPENSSL_OUTPUTS
        )
        previous = word
        if skip or word.lower().startswith(tuple(f + "=" for f in _EXCLUDING_FLAGS)):
            continue
        operands.extend(_flag_path_values(word))
    return operands


def _read_targets(command: list) -> list:
    """The words of one command that it reads as files."""
    uploader = any(_interpreter_name(word) in _UPLOADERS for word in command)
    targets = []
    for index, word in enumerate(command):
        previous = command[index - 1].lower() if index else ""
        if previous == "<":
            targets.append(word)
        elif word.startswith("<") and not word.startswith("<<") and len(word) > 1:
            targets.append(word[1:])
        if uploader:
            if word.startswith("@"):
                targets.append(word[1:])
            elif "=@" in word:
                targets.append(word.split("=@", 1)[1])
            elif previous in ("-t", "--upload-file"):
                targets.append(word)
    targets.extend(_reader_operands(command))
    return targets


def _script_commands(body: str, quotes: str) -> list:
    """``(text, joiner, redirected)`` for each command of a cmd/PowerShell *body*.

    *joiner* is ``|`` when the next command reads this one's output, ``;``
    for any other separator, and ``""`` after the last. *redirected* is
    whether the command sends its output to a file with ``>``.
    """
    commands: list = []
    current: list = []
    redirected = False
    quote: Optional[str] = None
    index = 0
    while index < len(body):
        char = body[index]
        nxt = body[index + 1 : index + 2]
        if quote is not None:
            if char == quote:
                quote = None
        elif char in quotes:
            quote = char
        elif char in "|;&":
            doubled = nxt == char and char != ";"
            joiner = "|" if char == "|" and not doubled else ";"
            commands.append(("".join(current), joiner, redirected))
            current, redirected = [], False
            index += 2 if doubled else 1
            continue
        elif char == ">" and not "".join(current).rstrip().endswith("2"):
            redirected = True
        current.append(char)
        index += 1
    commands.append(("".join(current), "", redirected))
    return commands


def _check_words(body: str, dialect: str) -> list:
    """An inline script's words for the credential check.

    A cmd script keeps its ``/name`` switches: ``findstr /c:x`` and ``/s``
    decide which operand is a file and whether a search recurses. A cmd or
    PowerShell script keeps its ``|``, ``;`` and ``>``, which decide whether
    a search's lines come back with their file names on them.
    """
    if dialect == _PS_ENCODED:
        try:
            body = base64.b64decode(body, validate=True).decode("utf-16-le")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return _script_words(body, dialect)
        dialect = "powershell"
    if dialect == _CMD_ATTACHED:
        body, dialect = body[2:], "cmd"
    if dialect not in ("cmd", "powershell"):
        return _script_words(body, dialect)
    words: list = []
    for text, joiner, redirected in _script_commands(body, _SCRIPT_QUOTES[dialect]):
        if dialect == "cmd":
            words.extend(_split_script(text, "cmd"))
        else:
            words.extend(_script_words(text, dialect))
        if redirected:
            words.append(">")
        if joiner:
            words.append(joiner)
    return words


def read_targets_in_words(words: list) -> list:
    """The words of *words* that its commands read as files.

    Args:
        words: One command's words, or several joined by ``|``/``&&``/``;``.
    """
    commands: list = [[]]
    for word in words:
        if word in _COMMAND_BREAKS:
            commands.append([])
        else:
            commands[-1].append(word)
    return [target for command in commands for target in _read_targets(command)]


def credential_read_in_words(words: list, cwd: str) -> Optional[Tuple[str, str]]:
    """``(word, file)`` when a command in *words* reads a credential file.

    Args:
        words: One command's words, or several joined by ``|``/``&&``/``;``.
        cwd: The folder relative paths resolve against.
    """
    for target in read_targets_in_words(words):
        spellings = [target]
        # cmd.exe drops an unquoted '^' that shlex keeps.
        if _pipe_dialect() == "cmd" and "^" in target:
            spellings.append(re.sub(r"\^(.?)", r"\1", target))
        for spelling in spellings:
            found = _credential_file(spelling, cwd)
            if found is not None:
                return target, found
    return None


def _credential_read(argv: list, cwd: str) -> Optional[Tuple[str, str]]:
    """``(what, file)`` when *argv*, or a script it runs, reads a credential file."""
    from gaia.agents.base.credential_reads import (
        credential_in_python,
        script_credential,
    )

    found = credential_read_in_words(list(argv), cwd)
    if found is not None:
        return found
    program = _interpreter_name(argv[0])
    positions = _inline_script_positions(argv)
    if program == "python" and not positions:
        script = next((a for a in argv[1:] if not a.startswith("-")), None)
        if script and script.lower().endswith((".py", ".pyw")):
            hit = script_credential(script, [cwd])
            if hit is not None:
                return script, hit
    script_words: list = []
    for index, dialect in positions.items():
        dialect = dialect.rstrip(_MAYBE)
        if dialect in (_SWITCH, _ENV_SPLIT, _ENV_SPLIT_ATTACHED):
            continue
        body = argv[index]
        if dialect != "code":
            script_words.extend(_check_words(body, dialect))
            continue
        interpreter = next(
            (
                _interpreter_name(w)
                for w in argv[:index]
                if _interpreter_name(w) in _CODE_SCRIPT_FLAGS
            ),
            "",
        )
        if interpreter in ("python", "py"):
            hit = credential_in_python(body, [cwd])
            if hit is not None:
                return body, hit
        elif _CODE_READ_CALLS.search(body):
            for word in _script_words(body, dialect):
                hit = _credential_file(word, cwd)
                if hit is not None:
                    return word, hit
    if script_words:
        return credential_read_in_words(script_words, cwd)
    return None


def _command_word_lists(argv: list) -> list:
    """*argv*, then the words of any inline script it runs, as one list each."""
    lists = [list(argv)]
    script: list = []
    for index, dialect in _inline_script_positions(argv).items():
        dialect = dialect.rstrip(_MAYBE)
        if dialect in (_SWITCH, _ENV_SPLIT, _ENV_SPLIT_ATTACHED):
            continue
        script.extend(_check_words(argv[index], dialect))
    if script:
        lists.append(script)
    return lists


#: What can sit between words inside an inline script's strings and lists.
_SCRIPT_WORD_SPLIT = re.compile(r"[\s'\",;()\[\]{}]+")


def _human_only_command(command: str) -> str:
    """The ``gaia skill`` call *command* makes, or "": only the user runs those.

    Inline scripts are over-read, their strings included, since a string there
    may be what the script runs.
    """
    from gaia.skills.binaries import human_only_gaia_call
    from gaia.skills.human_only import AGENT_CHILD_ENV

    # Clearing the marker is the one way past the command-side refusal.
    if AGENT_CHILD_ENV.lower() in command.lower():
        return AGENT_CHILD_ENV
    try:
        argv = _tokenize(command, bypass_gates=True)
    except ValueError:
        return human_only_gaia_call(_SCRIPT_WORD_SPLIT.split(command))
    return human_only_in_argv(argv)


def human_only_in_argv(argv: list) -> str:
    """The ``gaia skill`` call *argv* makes, inline scripts included, or ""."""
    from gaia.skills.binaries import human_only_gaia_call, human_only_in_code_words

    if not argv:
        return ""
    lists = _command_word_lists(list(argv))
    script = [
        piece
        for words in lists[1:]
        for word in words
        for piece in _SCRIPT_WORD_SPLIT.split(word)
        if piece
    ]
    if script:
        found = human_only_in_code_words(script)
        if found:
            return found
    return human_only_gaia_call([*lists[0], *script])


def _human_only_refusal(command: str, spelled: str) -> Dict[str, Any]:
    """The final refusal for a line that runs a ``gaia`` command only the user may."""
    from gaia.skills.binaries import human_only_message

    return {
        "status": "error",
        "tier": TIER_REFUSE,
        "error": f"Not offered: `{command}` — {human_only_message(spelled)}.",
        "hint": (
            "Tell the user plainly what was asked for and the exact command, so "
            f"they can decide whether to run it themselves. {NOT_APPROVABLE}"
        ),
        "has_errors": True,
        **NOT_EXECUTED,
    }


#: Entries checked in a searched tree before the search is refused as too large.
_TREE_CHECK_LIMIT = 100_000

#: What :func:`_bulk_read_credential` found: a read of the file, a search over
#: a tree holding it, or a tree too large to check.
_BULK_READ, _BULK_SEARCH, _BULK_TOO_LARGE = "read", "search", "too_large"
_BULK_UNKNOWN = "unknown"

#: What a shell expands in a word that no check here can work out first.
_UNRESOLVED_EXPANSION = re.compile(r"`|\$\(|\$\{|\$[A-Za-z_]|%[^%]+%")


def _share_upload(argv: list) -> Optional[str]:
    """The file on another computer a curl-style upload in *argv* would send, or None."""
    for words in _command_word_lists(argv):
        for command, _ in _split_commands(words):
            uploading = False
            option = ""
            for word in command:
                if not uploading:
                    uploading = _interpreter_name(word) in _UPLOADERS
                    continue
                as_typed = option in _SENT_AS_TYPED and not word.startswith("-")
                option = word
                if as_typed:
                    continue
                named = _UPLOAD_FILE.match(word)
                if named and is_off_this_pc(named.group(1)):
                    return named.group(1).rstrip('"')
    return None


def _share_cwd_refusal(working_directory: Any) -> Optional[Dict[str, Any]]:
    """The final refusal for running in a folder on another computer, or None."""
    if not isinstance(working_directory, str) or not is_off_this_pc(working_directory):
        return None
    try:
        canonical_path(working_directory, for_comparison=True)
    except UncheckablePathError as exc:
        return {
            **NOT_EXECUTED,
            "status": "error",
            "tier": TIER_REFUSE,
            "error": f"Access denied: working_directory {exc}",
            "has_errors": True,
        }
    return None


def _bulk_read_credential(
    argv: list, cwd: str, rewritten: bool = False
) -> Optional[Tuple[str, str]]:
    """``(path, kind)`` for a credential file a folder-wide read in *argv* takes in, or None.

    A recursive search's whole tree is checked; a wildcard read's folder only.
    *rewritten* says *argv* itself runs as :func:`_search_plan`, which keeps
    credential files out. *kind* is one of ``_BULK_*``; for
    ``_BULK_TOO_LARGE`` and ``_BULK_UNKNOWN``, *path* is the folder that
    could not be checked.
    """
    from gaia import security

    linked = None  # listed on the first folder-wide read, not for every command
    for number, words in enumerate(_command_word_lists(argv)):
        for spec, includes, excludes, tree, links_only in _bulk_read_roots(
            words, rewritten and number == 0
        ):
            spec = os.path.expandvars(os.path.expanduser(spec))
            if tree and _UNRESOLVED_EXPANSION.search(spec):
                return spec, _BULK_UNKNOWN
            if is_off_this_pc(spec):
                continue
            try:
                base = Path(cwd).joinpath(spec)
                if base.is_dir():
                    folder, pattern = base, None
                elif _WILDCARD.search(base.name) and base.parent.is_dir():
                    folder, pattern = base.parent, base.name.lower()
                else:
                    continue
            except (OSError, ValueError) as exc:
                logger.debug("Cannot list %r for the credential check: %s", spec, exc)
                continue
            if linked is None:
                linked = security.linked_secret_files()
            if tree:
                found, complete = _tree_credential(
                    folder, pattern, includes, excludes, links_only, linked
                )
                if not complete:
                    return str(folder), _BULK_TOO_LARGE
                if found is not None:
                    return found, _BULK_READ if links_only else _BULK_SEARCH
                continue
            try:
                entries = list(os.scandir(folder))
            except OSError as exc:
                logger.debug("Cannot list %r for the credential check: %s", spec, exc)
                continue
            for entry in entries:
                if _bulk_entry_is_credential(
                    entry, pattern, includes, excludes, links_only, linked
                ):
                    return entry.path, _BULK_READ
    return None


def _tree_credential(
    folder: Path,
    pattern: Optional[str],
    includes: list,
    excludes: list,
    links_only: bool,
    linked: Optional[dict] = None,
) -> Tuple[Optional[str], bool]:
    """``(credential, complete)`` for a recursive search of *folder*.

    *pattern* is matched against file names at every depth and against the
    folders directly in *folder*, which covers both findstr's reading of a
    wildcard and grep's. Links to folders are not followed. *complete* is
    False when the tree holds more than :data:`_TREE_CHECK_LIMIT` entries.
    """
    # A path glob or an empty one is not read as narrowing the search.
    usable_includes = [g.lower() for g in includes if g and not re.search(r"[\\/]", g)]
    seen = 0
    stack = [(str(folder), pattern is None, True)]
    while stack:
        current, matched, top = stack.pop()
        try:
            with os.scandir(current) as listing:
                entries = list(listing)
        except OSError as exc:
            logger.debug("Cannot list %r for the credential check: %s", current, exc)
            continue
        seen += len(entries)
        if seen > _TREE_CHECK_LIMIT:
            return None, False
        for entry in entries:
            hit = matched or fnmatch.fnmatchcase(entry.name.lower(), pattern or "*")
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append((entry.path, hit if top else matched, False))
                    continue
            except OSError as exc:
                logger.debug("Cannot stat %r for the credential check: %s", entry, exc)
                continue
            if hit and _searched_file_is_credential(
                entry, usable_includes, excludes, links_only, linked
            ):
                return entry.path, True
    return None, True


def _searched_file_is_credential(
    entry: os.DirEntry,
    includes: list,
    excludes: list,
    links_only: bool,
    linked: Optional[dict] = None,
) -> bool:
    """Whether a search that reaches *entry* reads a credential file there.

    An exclude is matched case-sensitively, the way grep does, so it is never
    read as skipping more than the search will.
    """
    name = entry.name
    if includes and not any(fnmatch.fnmatchcase(name.lower(), g) for g in includes):
        return False
    if any(fnmatch.fnmatchcase(name, g) for g in excludes):
        return False
    target = ""
    try:
        if entry.is_symlink():
            real = os.path.realpath(entry.path)
            if os.path.isdir(real):
                return False
            target = os.path.basename(real)
    except OSError as exc:
        logger.debug("Cannot stat %r for the credential check: %s", entry.path, exc)
        return False
    disguised = (bool(target) and _credential_file_name(target)) or _shares_secret(
        entry, linked
    )
    if links_only:
        return disguised and not _credential_file_name(name)
    return disguised or _credential_file_name(name)


def _bulk_entry_is_credential(
    entry: os.DirEntry,
    pattern: Optional[str],
    includes: list,
    excludes: list,
    links_only: bool = False,
    linked: Optional[dict] = None,
) -> bool:
    """Whether a folder-wide read of *entry*'s folder reads it as a credential.

    With *links_only*, a credential file under its own name is skipped by the
    read already, so only a link to one under another name counts.
    """
    name = entry.name.lower()
    if pattern and not fnmatch.fnmatchcase(name, pattern):
        return False
    if includes and not any(fnmatch.fnmatchcase(name, g.lower()) for g in includes):
        return False
    if any(fnmatch.fnmatchcase(name, g.lower()) for g in excludes):
        return False
    try:
        if not entry.is_file():
            return False
        real = os.path.realpath(entry.path)
    except OSError as exc:
        logger.debug("Cannot stat %r for the credential check: %s", entry.path, exc)
        return False
    disguised = _credential_file_name(os.path.basename(real)) or _shares_secret(
        entry, linked
    )
    if links_only:
        return not _credential_file_name(name) and disguised
    return _credential_file_name(name) or disguised


def _shares_secret(entry: os.DirEntry, linked: Optional[dict]) -> bool:
    """Whether *entry* is a hard link to a file in a credential folder.

    *linked* is :func:`gaia.security.linked_secret_files` for this search. A
    second name has the same size, and the listing already knows the size, so
    only a file of a matching size is looked up.
    """
    if not linked:
        return False
    try:
        size = entry.stat().st_size  # a symlink's target is what gets read
    except OSError as exc:
        logger.debug("Cannot stat %r for the credential check: %s", entry.path, exc)
        return False
    if size not in {secret_size for _folder, secret_size in linked.values()}:
        return False
    from gaia import security

    identity = security.file_identity(entry.path)
    return identity is not None and identity in linked


def _credential_refusal(label: str, arg: str, credential: str) -> Dict[str, Any]:
    """The hard refusal for a shell argument that reads a credential file.

    No tier: no approval lifts it. Full access never reaches it.
    """
    return {
        **NOT_EXECUTED,
        "status": "error",
        "error": (
            f"Access denied: {label} '{arg}' reads '{credential}', which holds "
            "credentials, keys or secrets. Shell commands may not read it, even "
            "after approval."
        ),
        "has_errors": True,
        "hint": (
            "Ask the user to open the file themselves. rg and git grep (and "
            "grep -r outside Windows) skip credential files on their own; or "
            "name the files to search."
        ),
    }


def _search_refusal(command: str, path: str, kind: str) -> Dict[str, Any]:
    """The hard refusal for a recursive search that cannot leave credential files out.

    No tier: no approval lifts it. Full access never reaches it.
    """
    searchers, windows_note = "grep -r, rg or git grep", ""
    if _greps_expand_arguments():
        searchers = "rg or git grep"
        windows_note = (
            " grep on Windows expands wildcards in its own arguments, so a "
            "recursive grep cannot skip them: use rg or git grep instead."
        )
    if kind == _BULK_UNKNOWN:
        reason = (
            f"which folder '{path}' names is only known once a shell expands "
            "it, so it cannot be checked for credential files"
        )
    elif kind == _BULK_TOO_LARGE:
        reason = (
            f"'{path}' holds too many files to check for credential files "
            "(.env, *.pem, ...)"
        )
    else:
        reason = (
            f"the folder it searches holds '{path}', which holds credentials, "
            "keys or secrets"
        )
    return {
        **NOT_EXECUTED,
        "status": "error",
        "error": (
            f"Access denied: '{command}' is a recursive search that cannot skip "
            f"files holding credentials, keys or secrets, and {reason}. "
            "Credential files never take part "
            "in a search, even after approval."
        ),
        "has_errors": True,
        "hint": (
            f"Search specific files by name, or run {searchers} on its own: "
            "no pipe, chaining, redirection, '--', @file or script around it, "
            "and any wildcard or ~ quoted. Run that way, it skips credential "
            f"files by itself.{windows_note}"
        ),
    }


def _operator_check_text(command: str) -> str:
    """The part of *command* the operator blocklist applies to.

    A PowerShell ``-Command`` body is script, not outer shell, and is validated
    separately by ``_validate_command`` (DANGEROUS_PS_PATTERNS + the cmdlet
    prefix allowlist). Scanning it here would refuse legitimate cmdlets.
    """
    if not command.strip().lower().startswith(("powershell ", "powershell.exe ")):
        return _outside_double_quotes(command)
    try:
        parts = shlex.split(command)
    except ValueError:
        parts = command.split()
    outer = []
    skip_next = False
    for part in parts:
        if skip_next:
            skip_next = False
            continue
        if part.lower() in ("-command", "-c"):
            skip_next = True
            continue
        outer.append(part)
    return " ".join(outer)


#: Tokens that end one command and begin the next, under full access only.
#: The default path cuts pipes from the text (``_split_shell_pipes``), and
#: ``DANGEROUS_SHELL_OPERATORS`` refuses the rest before tokenisation.
_SEGMENT_SEPARATORS = frozenset({"|", "||", "&&", ";", "&"})

#: Characters shlex is asked to lex as punctuation under full access. A newline is
#: one of them because the shell that ultimately runs the string treats it as a
#: command separator, so the segment walk has to as well.
_BYPASS_PUNCTUATION = ";&|<>\n"


#: The delimiters the scan trusts to end a body.
_HEREDOC_WORD = re.compile(r"[A-Za-z0-9_.-]+")

#: Characters that end an unquoted word for sh.
_SHELL_METACHARS = " \t|&;()<>"

#: Bash reads these as ANSI-C quoting and arithmetic, dash as ``$`` followed
#: by a quote or a glob, so the two shells end them in different places.
_HEREDOC_SHELL_DEPENDENT = ("$'", "$[")

#: A ``case`` pattern's bare ``)`` would close an enclosing ``$(`` early.
_CASE_WORD = re.compile(r"case(?![\w-])")

#: Expansions that nest, longest first, and the context each one opens.
_HEREDOC_EXPANSIONS = (("$((", "$(("), ("$(", "$("), ("${", "${"), ("`", "`"))

#: Contexts whose text sh reads as commands.
_COMMAND_CONTEXTS = (None, "$(", "(", "[[")

#: Contexts that read as arithmetic.
_ARITHMETIC_CONTEXTS = ("$((", "((", "a(")


def _continues(line: str) -> bool:
    """Whether *line* ends in an unescaped backslash (a line continuation)."""
    return (len(line) - len(line.rstrip("\\"))) % 2 == 1


def _is_terminator(
    lines: list, first: int, last: int, word: str, strip_tabs: bool
) -> bool:
    """Whether the logical body line ``lines[first..last]`` ends the body.

    A backslash-joined line is joined the way sh does. If any reading of it —
    joined or not, tabs stripped per physical line or not — is the terminator,
    shells may disagree, so the scan gives up.
    """

    def strip(text: str) -> str:
        return text.lstrip("\t") if strip_tabs else text

    if first == last:
        return strip(lines[first]) == word
    head = [line[:-1] for line in lines[first:last]]
    tail = lines[last]
    readings = {
        strip(head[0]) + "".join(head[1:]) + tail,
        "".join(strip(piece) for piece in head) + strip(tail),
        strip(tail),
        tail,
    }
    if word in readings:
        raise _UnreadableHeredoc
    return False


class _UnreadableHeredoc(Exception):
    """The heredoc scan met shell text it cannot read the way sh does."""


def _read_heredoc_word(line: str, index: int) -> Tuple[str, bool, int]:
    """``(delimiter, quoted, end)`` for the word after ``<<`` at *index*."""
    while index < len(line) and line[index] in " \t":
        index += 1
    chars: list = []
    quoted = False
    while index < len(line) and line[index] not in _SHELL_METACHARS:
        char = line[index]
        if char in "'\"":
            close = line.find(char, index + 1)
            inner = line[index + 1 : close]
            if close < 0 or (char == '"' and any(c in inner for c in "$`\\")):
                raise _UnreadableHeredoc
            chars.append(inner)
            quoted = True
            index = close + 1
        elif char == "\\" and index + 1 < len(line):
            chars.append(line[index + 1])
            quoted = True
            index += 2
        elif char in "$`\\":
            raise _UnreadableHeredoc
        else:
            chars.append(char)
            index += 1
    word = "".join(chars)
    if not _HEREDOC_WORD.fullmatch(word):
        raise _UnreadableHeredoc
    return word, quoted, index


def _end_of_word(line: str, col: int) -> bool:
    """Whether *col* is past the end of *line* or at a character ending a word."""
    return col >= len(line) or line[col] in _SHELL_METACHARS


def _scan_heredoc_bodies(lines: list) -> list:
    """The ``(first, terminator)`` line ranges of every heredoc body in *lines*.

    A single left-to-right pass that tracks quotes and nested ``${...}``,
    ``$(...)``, ``$((...))``, backticks and ``((``/``[[`` on a stack, so each
    character is read once. A ``<<`` opens a body only outside all of them;
    one inside any of them, or text the pass cannot balance, raises
    ``_UnreadableHeredoc`` rather than guess.
    """
    spans: list = []
    pending: list = []
    stack: list = []
    # True at the start of a word, "redirect" right after < or >, else False.
    word_start: Any = True
    index = 0
    while index < len(lines):
        line = lines[index]
        continued = False
        col = 0
        while col < len(line):
            top = stack[-1] if stack else None
            if stack and line.startswith("<<", col):
                raise _UnreadableHeredoc
            char = line[col]
            if top == "'":
                if char == "'":
                    stack.pop()
                col += 1
                continue
            if top == "`":
                if char == "`":
                    stack.pop()
                col += 2 if char == "\\" else 1
                continue
            if char == "\\":
                continued = col + 1 == len(line)
                if top is None or top in _COMMAND_CONTEXTS:
                    word_start = False
                col += 2
                continue
            # Inside double quotes both shells read $' as a literal $ and quote.
            if line.startswith(_HEREDOC_SHELL_DEPENDENT[top == '"' :], col):
                raise _UnreadableHeredoc
            opened = next(
                (
                    kind
                    for token, kind in _HEREDOC_EXPANSIONS
                    if line.startswith(token, col)
                ),
                None,
            )
            if opened is not None:
                stack.append(opened)
                word_start = opened == "$("
                col += len(opened)
                continue
            if top == '"':
                if char == '"':
                    stack.pop()
                col += 1
                continue
            if top == "${":
                if char == "}":
                    stack.pop()
                elif char == "{" or (char in "'\"" and '"' in stack):
                    raise _UnreadableHeredoc
                elif char in "'\"":
                    stack.append(char)
                col += 1
                continue
            if top in _ARITHMETIC_CONTEXTS:
                if char == "(":
                    stack.append("a(")
                elif char == ")":
                    if top == "a(":
                        stack.pop()
                    elif line.startswith("))", col):
                        stack.pop()
                        col += 1
                    else:
                        raise _UnreadableHeredoc
                elif char == "'" or (char == "#" and "((" in stack):
                    raise _UnreadableHeredoc
                elif char == '"':
                    stack.append(char)
                col += 1
                continue
            # A command context: the top level, $( ), a nested ( ), or [[ ]].
            if char in "'\"":
                stack.append(char)
                word_start = False
            elif char == "#" and word_start:
                if word_start == "redirect" or stack:
                    raise _UnreadableHeredoc
                break
            elif stack and word_start is True and _CASE_WORD.match(line, col):
                raise _UnreadableHeredoc
            elif (
                top == "[["
                and word_start is True
                and line.startswith("]]", col)
                and _end_of_word(line, col + 2)
            ):
                stack.pop()
                word_start = False
                col += 2
                continue
            elif line.startswith("<<<", col):
                word_start = "redirect"
                col += 3
                continue
            elif line.startswith("<<", col):
                strip_tabs = line.startswith("<<-", col)
                word, quoted, col = _read_heredoc_word(line, col + 2 + strip_tabs)
                pending.append((word, strip_tabs, quoted))
                word_start = False
                continue
            elif line.startswith(("<(", ">("), col):
                stack.append("$(")
                word_start = True
                col += 2
                continue
            elif word_start is True and line.startswith("((", col):
                stack.append("((")
                word_start = False
                col += 2
                continue
            elif (
                word_start is True
                and line.startswith("[[", col)
                and _end_of_word(line, col + 2)
            ):
                stack.append("[[")
                col += 2
                continue
            elif char == "(" and stack:
                stack.append("(")
                word_start = True
            elif char == ")" and stack:
                if top not in ("$(", "("):
                    raise _UnreadableHeredoc
                stack.pop()
                word_start = False
            elif char in "<>" or (char == "&" and word_start == "redirect"):
                word_start = "redirect"
            else:
                word_start = char in " \t|&;()"
            col += 1
        index += 1
        if not continued and (not stack or stack[-1] in _COMMAND_CONTEXTS):
            # A newline ends a command; inside quotes it is data.
            word_start = True
        if continued or stack:
            if pending:
                raise _UnreadableHeredoc
            continue
        for word, strip_tabs, quoted in pending:
            first = index
            while True:
                last = index
                # sh joins an unquoted body's backslash-newline before matching.
                while not quoted and last < len(lines) and _continues(lines[last]):
                    last += 1
                if last >= len(lines):
                    raise _UnreadableHeredoc
                if _is_terminator(lines, index, last, word, strip_tabs):
                    break
                index = last + 1
            spans.append((first, index))
            index += 1
        pending = []
    if stack or pending:
        raise _UnreadableHeredoc
    return spans


def _heredoc_body_spans(command: str) -> list:
    """The heredoc body line ranges in *command*, or ``[]`` to strip nothing.

    ``[]`` whenever the scan cannot be sure, so every line is then walked as
    a command: the gates may over-refuse an odd heredoc, never miss a command.
    """
    if "<<" not in command:
        return []
    try:
        return _scan_heredoc_bodies(command.split("\n"))
    except _UnreadableHeredoc:
        return []


def _strip_heredoc_bodies(command: str) -> str:
    """*command* with every heredoc body removed.

    A body is input to the command that opened it, not a command, so the gates
    must not walk ``print(1+1)`` as a binary or choke on an apostrophe in it.
    Only the text used to pick out which binaries run is affected — the caller
    keeps the original for the step it actually executes. A body the scan
    cannot place is left in place, so the gates see it and refuse what they
    cannot parse.
    """
    spans = _heredoc_body_spans(command)
    if not spans:
        return command
    lines = command.split("\n")
    hidden = {i for first, last in spans for i in range(first, last + 1)}
    return "\n".join(line for i, line in enumerate(lines) if i not in hidden)


def _mask_heredoc_connectors(command: str) -> str:
    """*command* with ``;``, ``&``, ``|`` inside heredoc bodies neutralised.

    ``_split_connectors`` cannot tell a heredoc body from three chained
    commands — ``python3 - <<'EOF'\nimport os; os.getcwd()\nEOF`` would
    otherwise fracture mid-script. Masking is position-preserving (same
    length, same lines, quotes untouched) so a split point found here is
    valid on the original command too.
    """
    spans = _heredoc_body_spans(command)
    if not spans:
        return command
    lines = command.split("\n")
    for first, last in spans:
        for i in range(first, last):
            for char in ";&|":
                lines[i] = lines[i].replace(char, "x")
    return "\n".join(lines)


def _tokenize(command: str, bypass_gates: bool = False) -> list:
    """Split *command* into argv tokens.

    Default mode uses ``shlex.split``, unchanged. Bypass mode asks shlex to
    treat ``;&|<>`` and the newline as punctuation instead, so ``cd build &&
    make`` yields a standalone ``&&`` for ``_split_pipeline`` to break on.
    Parentheses stay out of the punctuation set: making them tokens would
    mangle ordinary operands like ``find . -name "(draft)*"``.

    The newline is dropped from ``whitespace`` so it survives as a token rather
    than being eaten as a space. Inside quotes it is still ordinary data, so
    ``echo "a<newline>b"`` remains one operand.
    """
    if bypass_gates:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=_BYPASS_PUNCTUATION)
        lexer.whitespace = " \t\r"
    else:
        lexer = shlex.shlex(command, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # same as shlex.split: '#' is data, not a comment
    if _pipe_dialect() == "cmd":
        # cmd.exe reads '\' as a separator; POSIX escaping hid C:\x from the path check.
        lexer.escape = ""
    return list(lexer)


def _is_segment_separator(token: str) -> bool:
    """Whether *token* ends one command and begins the next.

    shlex emits a *run* of adjacent punctuation as a single token, so a newline
    reaches here fused to whatever preceded it — ``;\\n``, ``&&\\n``, ``\\n|\\n``.
    Any all-punctuation run containing a newline therefore separates, which is
    what stops ``ls\\nrm -rf /tmp/x`` from being walked as one ``ls`` segment.
    """
    if token in _SEGMENT_SEPARATORS:
        return True
    return (
        bool(token)
        and "\n" in token
        and all(char in _BYPASS_PUNCTUATION for char in token)
    )


def _is_lone_granted_segment(segments: list, granted: frozenset) -> bool:
    """Whether the whole command is a single invocation of a skill-granted CLI.

    That is the one path that runs argv-only instead of through a shell, so the
    pre-flight and the executor have to decide it the same way or one of them
    refuses a command the other would have run differently.
    """
    return (
        len(segments) == 1
        and bool(granted)
        and _is_granted_segment(segments[0], granted)
    )


def _redirects(command: str) -> bool:
    """Whether *command* redirects, reading ``<``/``>`` the way a shell would.

    Quoting decides it: tokenisation has already dropped the quotes, so by then
    a redirect and a literal ``">"`` operand look identical.
    """
    return any(char in _outside_double_quotes(command) for char in "<>")


_ENV_ASSIGNMENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


def _split_pipeline(cmd_parts: list) -> list:
    """Split tokenised *cmd_parts* on shell separators into non-empty segments.

    Every segment is validated and audited on its own, which is what keeps a
    refused binary in ``a && b`` from riding in on an allowed one — and what
    keeps the audit record honest under bypass mode, where the separators
    actually reach a shell.
    """
    segments: list = []
    current: list = []
    for part in cmd_parts:
        if _is_segment_separator(part):
            if current:
                segments.append(current)
            current = []
        else:
            current.append(part)
    if current:
        segments.append(current)
    return segments


#: Git global options whose value is a filesystem path git will operate in.
_GIT_PATH_FLAGS = ("-C", "--git-dir", "--work-tree")


def _git_path_flag_values(cmd_parts: list, cwd: str) -> list:
    """``(flag, resolved_path)`` for every path-taking git global option.

    Resolved the way git does: ``-C`` is relative to the directory before it,
    and ``--git-dir``/``--work-tree`` are relative to the last ``-C``. Without
    this check ``-C`` would be a way around the ``working_directory`` sandbox.
    """
    values: list = []
    base = Path(cwd)
    index = 1
    while index < len(cmd_parts):
        token = cmd_parts[index]
        if not token.startswith("-"):
            break
        name, has_inline, inline = token.partition("=")
        if name not in GIT_GLOBAL_FLAGS_WITH_VALUE:
            index += 1
            continue
        if has_inline:
            value = inline
            index += 1
        elif index + 1 < len(cmd_parts):
            value = cmd_parts[index + 1]
            index += 2
        else:
            break
        if name in _GIT_PATH_FLAGS:
            try:
                resolved = Path(
                    canonical_path(join_under(base, value), for_comparison=True)
                )
            except UncheckablePathError:
                # Unchanged here: the allowed-paths check refuses it.
                resolved = base.joinpath(value)
            values.append((name, str(resolved)))
            if name == "-C":
                base = resolved
    return values


#: The connectors that chain one line's pipelines. Longest first, so ``||`` is
#: never read as a pipe.
_CONNECTORS = ("&&", "||", ";")

#: A missing executable, the way a shell reports one.
_COMMAND_NOT_FOUND = 127


def _split_connectors(command: str, scan: Optional[str] = None) -> list:
    """``a && b; c`` as ``[("a", ""), (" b", "&&"), (" c", ";")]``.

    Each connector travels with the pipeline it gates, so the first is always
    "". A double-quoted span does not split — it is data to sh and to cmd.exe
    alike. That is the quote model ``_outside_double_quotes`` uses, odd-count
    caveat included: the splitter and the operator blocklist have to agree on
    where a segment ends or one of them is scanning the wrong text.

    Single quotes deliberately do not protect an operator, because cmd.exe does
    not honour them: ``grep 'a||b' f`` splits here and dies on the unbalanced
    quote, rather than reaching cmd.exe as two commands one of them never saw.

    *scan* decides where operators and quotes fall; *command* supplies the
    text each part returns. They differ only under full access, where
    ``_mask_heredoc_connectors`` has neutralised the operator characters
    inside a heredoc body so it cannot fracture the command that opened it —
    same length, same quotes, so an offset found in one slices the other.
    """
    scan = command if scan is None else scan
    honour_quotes = scan.count('"') % 2 == 0
    parts: list = []
    start = 0
    connector = ""
    quoted = False
    index = 0
    while index < len(scan):
        if honour_quotes and scan[index] == '"':
            quoted = not quoted
        elif not quoted:
            found = next((c for c in _CONNECTORS if scan.startswith(c, index)), None)
            if found:
                parts.append((command[start:index], connector))
                connector = found
                index += len(found)
                start = index
                continue
        index += 1
    parts.append((command[start:], connector))
    return parts


@dataclass(frozen=True)
class _Step:
    """One pipeline of a command line, with the connector that gates it.

    ``text`` and ``segments`` have had the stderr redirections and the leading
    environment assignments lifted out; ``stderr_modes`` and ``envs`` hold what
    each segment asked for, and ``shell_text`` is the line cmd.exe gets, which
    keeps both — so it is only ever used for a step with no assignment.
    """

    text: str
    segments: list
    connector: str
    stderr_modes: tuple = ()
    shell_text: str = ""
    envs: tuple = ()
    #: Run as argv with no shell, whatever the platform: see ``_search_plan``.
    argv_only: bool = False

    @property
    def is_cd(self) -> bool:
        return len(self.segments) == 1 and self.segments[0][0].lower() == "cd"

    @property
    def cd_target(self) -> str:
        """The directory a ``cd`` step names.

        On Windows it is read from the raw text: ``\\`` is a path separator
        there, and the POSIX lexer would have eaten it (``C:\\a`` -> ``C:a``).
        """
        if os.name != "nt":
            return self.segments[0][1]
        target = self.text.split(None, 1)[1].strip()
        if len(target) >= 2 and target[0] == target[-1] and target[0] in "\"'":
            return target[1:-1]
        return target


def _connector_runs(connector: str, previous_code: int) -> bool:
    """sh's rule: ``&&`` needs the last status 0, ``||`` needs it non-zero.

    A skipped step leaves ``previous_code`` untouched, which is what makes
    ``false && a || b`` run ``b``.
    """
    if connector == "&&":
        return previous_code == 0
    if connector == "||":
        return previous_code != 0
    return True


#: Programs whose documented exit 1 is an answer, not a failure. Nothing is
#: guessed: each meaning is the program's own (grep(1), diff(1), findstr /?,
#: fc /?). Exit 2 and up is still a failure for every one of them.
_ANSWER_EXIT_ONE = {
    "grep": "grep exits 1 when nothing matches",
    "egrep": "egrep exits 1 when nothing matches",
    "fgrep": "fgrep exits 1 when nothing matches",
    "rg": "rg exits 1 when nothing matches",
    "findstr": "findstr exits 1 when nothing matches",
    "diff": "diff exits 1 when the inputs differ",
    "cmp": "cmp exits 1 when the inputs differ",
    "fc": "fc exits 1 when the inputs differ",
}

#: ``git diff`` flags that make exit 1 mean "there are differences".
_GIT_DIFF_EXIT_CODE_FLAGS = frozenset({"--exit-code", "--quiet", "--no-index"})


#: ``test`` / ``[`` operators that ask whether a path exists, as a file test.
_FILE_TEST_FLAGS = frozenset({"-e", "-f", "-d", "-s", "-r", "-w", "-x", "-L", "-h"})

#: ``Get-Command NAME`` (or its alias ``gcm``) as a whole PowerShell script.
_GET_COMMAND_SCRIPT = re.compile(
    r"\s*(?:get-command|gcm)\s+[^\s;|&]+[^;|&\r\n]*", re.IGNORECASE
)


def _probe_exit(segment: list) -> Optional[str]:
    """Why exit 1 from *segment* means "not there", when it is an existence probe.

    Each reading is the program's own documented status: where.exe and which
    exit 1 when nothing is found, ``command -v`` / ``type`` when the name does
    not resolve, ``test -f`` when the test is false.
    """
    name = _interpreter_name(segment[0])
    operands = [a for a in segment[1:] if not a.startswith(("-", "/"))]
    if name in ("where", "which") and operands:
        return f"not found: {', '.join(operands)} ({name} exits 1 for that)"
    if name == "command" and len(segment) >= 3 and segment[1] in ("-v", "-V"):
        return f"not found: {segment[2]} (command -v exits 1 for that)"
    # cmd.exe's `type` prints a file, so only the POSIX builtin is a lookup.
    if name == "type" and os.name != "nt" and operands:
        return f"not found: {', '.join(operands)} (type exits 1 for that)"
    # One unary test only: `test -f a -a -x b` is not a probe.
    unary = (name == "test" and len(segment) == 3) or (
        name == "[" and len(segment) == 4 and segment[3] == "]"
    )
    if unary and segment[1] in _FILE_TEST_FLAGS:
        return f"test {segment[1]} {segment[2]} is false (exit 1 is its answer)"
    if name == "powershell":
        script = [
            segment[i]
            for i, kind in sorted(_powershell_script_positions(segment).items())
            if kind == "powershell"
        ]
        text = " ".join(script)
        if _GET_COMMAND_SCRIPT.fullmatch(text):
            return f"not found: {text.split()[1]} (Get-Command exits 1 for that)"
    return None


def _answer_exit(segment: list, code: int) -> Optional[str]:
    """Why *code* from *segment* is the program's answer, or None if it failed."""
    if code != 1 or not segment:
        return None
    name = _interpreter_name(segment[0])
    if name in _ANSWER_EXIT_ONE:
        return _ANSWER_EXIT_ONE[name]
    probe = _probe_exit(segment)
    if probe:
        return probe
    if name != "git":
        return None
    argv, error = _git_policy_argv(segment)
    if error or len(argv) < 2:
        return None
    if argv[1] == "grep":
        return "git grep exits 1 when nothing matches"
    if argv[1] == "diff" and _GIT_DIFF_EXIT_CODE_FLAGS.intersection(argv[2:]):
        return "git diff --exit-code exits 1 when there are differences"
    return None


def _step_answer_exit(
    step: "_Step", result: subprocess.CompletedProcess
) -> Optional[str]:
    """Why a step's non-zero code is an answer, judged by the stage that set it.

    The code must come from the last stage: ``pytest | grep x`` exiting 1 is
    no-match only if pytest passed. Where every stage's code is known (a
    pipeline run here) that is checked; cmd.exe and sh report only the last
    stage's code, so there the last stage is the one that set it.
    """
    stage_codes = getattr(result, "stage_codes", None)
    if stage_codes and any(stage_codes[:-1]):
        return None
    return _answer_exit(step.segments[-1], result.returncode)


#: The ``/d`` of a leading ``cd /d``, for the text a step keeps beside its segments.
_CD_DRIVE_FLAG = re.compile(r"^(\s*cd)\s+/d(?=\s)", re.I)


def _without_cd_drive_flag(segment: list) -> list:
    """``cd /d <dir>`` as ``cd <dir>``.

    cmd's /d only adds a change of drive, which setting the directory does anyway.
    """
    if len(segment) == 3 and segment[0].lower() == "cd" and segment[1].lower() == "/d":
        return [segment[0], segment[2]]
    return segment


def _cd_shape_refusal(step: _Step) -> Optional[Dict[str, Any]]:
    """``cd`` may move this line's later commands, and do nothing else.

    It is the one command whose effect outlives its own process, so its form is
    pinned here: a bare ``cd <dir>``, never a pipeline stage, never a flag.
    """
    if not any(segment[0].lower() == "cd" for segment in step.segments):
        return None
    if len(step.segments) > 1:
        return {
            "status": "error",
            "error": "cd cannot be part of a pipeline; it must stand alone.",
            "has_errors": True,
            "hint": "Write 'cd <dir> && <command>' instead.",
        }
    segment = step.segments[0]
    if len(segment) != 2 or segment[1].startswith("-"):
        return {
            "status": "error",
            "error": "cd takes exactly one directory and no flags.",
            "has_errors": True,
            "hint": "Write 'cd <dir> && <command>', or pass working_directory.",
        }
    if step.envs and step.envs[0]:
        return {
            "status": "error",
            "error": "cd takes no environment assignment: it starts no process.",
            "has_errors": True,
            "hint": "Put it on the command that needs it: 'cd <dir> && VAR=x <cmd>'.",
        }
    return None


def _env_refusal(name: str) -> Dict[str, Any]:
    """Why a loader or hook variable is refused, and what is not."""
    return {
        "status": "error",
        "error": (
            f"Setting '{name}' is not allowed: it changes which binary runs, or "
            "what code one loads, so it would carry the command back outside "
            "the allowlist that just cleared it."
        ),
        "has_errors": True,
        "hint": (
            "The loader and hook variables (PATH, LD_*, DYLD_*, GIT_*, GH_*, "
            "PYTEST_*, BASH_*, SHELL, PAGER, EDITOR, ...) are the only ones "
            "refused. Any other 'NAME=value' in front of a command is fine: "
            "'PYTHONPATH=. pytest -q'."
        ),
    }


def _no_command_refusal(segment: list) -> Dict[str, Any]:
    """An assignment with nothing after it sets a variable and runs nothing."""
    return {
        "status": "error",
        "error": f"'{' '.join(segment)}' sets a variable and runs nothing.",
        "has_errors": True,
        "hint": "Put the command after it: 'PYTHONPATH=. pytest -q'.",
    }


def _take_segment_envs(segments: list, any_name: bool = False) -> tuple:
    """``(envs, segments, error)`` — each segment's assignments, split off it.

    One tuple entry per segment, so the count never changes: a segment that is
    nothing but assignments is a refusal, not a segment that disappears.
    *any_name* lets a loader or hook variable (``PATH``) through: full access.
    """
    envs: list = []
    stripped: list = []
    for segment in segments:
        env, argv = _take_env_assignments(segment)
        denied = (
            None
            if any_name
            else next((name for name in env if _denied_env_name(name)), None)
        )
        if denied is not None:
            return (), [], _env_refusal(denied)
        if not argv:
            return (), [], _no_command_refusal(segment)
        envs.append(env)
        stripped.append(argv)
    return tuple(envs), stripped, None


def _expand_home(path: Any) -> Any:
    """``~/x`` -> the user's ``x``, as a shell would; anything else unchanged."""
    if isinstance(path, str) and path.startswith("~"):
        return os.path.expanduser(path)
    return path


def _ambiguous_pipe_refusal(piece: str, exc: ValueError) -> Dict[str, Any]:
    """The shell cuts at a ``|`` the argument quoting says is data."""
    # The fix comes first: a cut-off error line still says what to do.
    return {
        "status": "error",
        "error": (
            "Not run: wrap any argument containing '|' in double quotes. The "
            "shell would cut this line at a '|' its quoting puts inside an "
            f"argument ({exc} in {piece.strip()!r})."
        ),
        "has_errors": True,
        "hint": (
            "Wrap any argument that contains '|' in double quotes, e.g. "
            'findstr "a|b" file. On Windows, cmd.exe does not treat single '
            "quotes or a backslash as quoting a '|'."
        ),
    }


def _pipeline_segments(text: str, bypass_gates: bool) -> tuple:
    """``(segments, error)``: one step's commands, cut where its shell cuts them.

    Every ``|`` the executing shell reads as a pipe ends a command, spaced or
    not, so each command the shell runs is a segment the allowlist sees. Each
    piece is tokenised on its own; when the whole step tokenises but a piece
    does not, the shell's cut and the quoting disagree, and the step is
    refused rather than guessed at.

    Default mode keeps a piece's tokens as one segment: every unquoted ``|``
    is already cut, so a ``|`` token left here was quoted and is data. Full
    access also cuts each piece on ``&``, ``;`` and newline, as before.
    """
    walk = _strip_heredoc_bodies(text) if bypass_gates else text
    try:
        _tokenize(walk, bypass_gates=bypass_gates)
    except ValueError as exc:
        return [], {
            "status": "error",
            "error": f"Invalid command syntax: {exc}",
            "has_errors": True,
        }
    pieces: list = []
    for piece in _split_shell_pipes(walk):
        try:
            tokens = _tokenize(piece, bypass_gates=bypass_gates)
        except ValueError as exc:
            return [], _ambiguous_pipe_refusal(piece, exc)
        if bypass_gates:
            pieces.append(_split_pipeline(tokens))
        else:
            pieces.append([tokens] if tokens else [])
    if not any(pieces):
        return [], None
    if not all(pieces):
        return [], {
            "status": "error",
            "error": "Empty command in a pipeline: each '|' needs a command on both sides.",
            "has_errors": True,
        }
    return [segment for piece in pieces for segment in piece], None


def _unbalanced_parentheses(text: str) -> bool:
    """Whether *text* opens or closes a ``(`` group it does not finish itself."""
    text = re.sub(r"\\.|\"[^\"]*\"|'[^']*'", "", text)
    return text.count("(") != text.count(")")


#: Each step of a chain runs on its own, so "(a || b)" would reach them as
#: "(a" and "b)".
_GROUPING_REFUSAL = {
    "status": "error",
    "error": (
        "Grouping steps with ( ) is not supported: each step of a chain runs on "
        "its own, so the parentheses would become part of the commands."
    ),
    "has_errors": True,
    "hint": (
        "Write the chain without parentheses: 'a || b || c', or "
        "'cd <dir> && a || b'. To retry a command, chain it with '||'."
    ),
}


def _groups_steps(steps: list) -> bool:
    """Whether a ( ) group spans the steps of a chain the runner splits."""
    return len(steps) > 1 and any(_unbalanced_parentheses(s.text) for s in steps)


def _parse_line(
    command: str, bypass_gates: bool = False, any_env: bool = False
) -> tuple:
    """*command* as steps, or the refusal its text alone earns.

    Shape only — operators, quoting, pipes, and ``cd``'s form. What each
    command may DO is the caller's question, so the refusal path and the
    skill-grant check share one answer to what a segment IS before they
    disagree about anything else.

    Bypass mode drops the operator blocklist — a redirect and a background ``&``
    are what it exists to allow — and lexes the rest as punctuation so the
    segment walk still sees every command on the line. Nothing else relaxes:
    each segment is still validated on its own.
    """
    steps: list = []
    scan_command = _mask_heredoc_connectors(command) if bypass_gates else command
    parts = _split_connectors(command, scan_command)
    for raw_text, connector in parts:
        text, modes = _take_stderr_redirections(raw_text)
        if not bypass_gates and DANGEROUS_SHELL_OPERATORS.search(
            _operator_check_text(text)
        ):
            return [], {
                "status": "error",
                "shell_operators": True,
                "error": (
                    "Shell operators (&, >, >>, <, `, $(), newline) are not "
                    "allowed for security reasons. The only redirections "
                    "allowed are 2>&1 and 2>/dev/null (or 2>nul), which write "
                    "nothing."
                ),
                "has_errors": True,
                "hint": (
                    "Pipes (|) and chaining (&&, ||, ;) are allowed. To keep "
                    "stderr, write '2>&1'; to drop it, write '2>/dev/null'. "
                    "To write a file, use write_file or edit_file."
                ),
            }
        # A heredoc body is stripped only for this walk; ``text`` (in the
        # ``_Step`` below) keeps it, so the step that executes still has it.
        segments, error = _pipeline_segments(text, bypass_gates)
        if error is not None:
            return [], error
        if not segments:
            missing = f"after '{connector}'" if connector else "before an operator"
            return [], {
                "status": "error",
                "error": (
                    "Empty command" if len(parts) == 1 else f"Empty command {missing}"
                ),
                "has_errors": True,
            }
        if any(index >= len(segments) for index in modes):
            return [], {
                "status": "error",
                "error": "A stderr redirection here is not attached to a command.",
                "has_errors": True,
                "hint": "Write it after the command it belongs to: 'a 2>&1 | b'.",
            }
        envs, segments, error = _take_segment_envs(segments, any_env)
        if error is not None:
            return [], error
        segments = [_without_cd_drive_flag(segment) for segment in segments]
        step = _Step(
            text=_CD_DRIVE_FLAG.sub(r"\1", text).strip(),
            segments=segments,
            connector=connector,
            stderr_modes=tuple(modes.get(i, "") for i in range(len(segments))),
            shell_text=_as_cmd_redirections(raw_text).strip(),
            envs=envs,
        )
        error = _cd_shape_refusal(step)
        if error:
            return [], error
        steps.append(step)
    return steps, None


#: What a program prints when the workspace sandbox stops a write past it, or
#: a change to a path it mounts read-only (renaming or removing one is "busy").
_FENCE_REFUSAL = re.compile(r"Read-only file system|Device or resource busy")


def _full_access_steps(command: str) -> Optional[list]:
    """*command* as steps under full access, or None when only a shell can read it.

    Nothing is refused here. Control flow, a ( ) group or a shape the step
    runner cannot split goes to the shell whole instead.
    """
    steps, error = _parse_line(command, bypass_gates=True, any_env=True)
    if error is not None or _groups_steps(steps):
        return None
    if any(
        segment[0].lower() in SHELL_KEYWORDS
        for step in steps
        for segment in step.segments
    ):
        return None
    # sh reads 'VAR=x cmd > out' itself; an argv run would pass it the '>'.
    if os.name != "nt" and any(any(step.envs or ()) for step in steps):
        return None
    return steps


def _is_folder(cwd: str, target: str) -> bool:
    """Whether ``cd <target>`` from *cwd* names a folder that exists now."""
    try:
        return Path(cwd).joinpath(_expand_home(target)).is_dir()
    except (OSError, ValueError):
        return False


#: What cmd.exe acts on outside double quotes.
_CMD_OPERATORS = frozenset("|&<>()%^")


def _cmd_lines(text: str) -> Tuple[str, bool]:
    """*text* of several lines as cmd.exe can run it: ``(text, direct)``.

    cmd.exe stops at the first line break. Lines that are separate commands
    are joined with ``&``, which runs each in turn. A line break inside a
    quoted argument (``python -c "<code>"``) can't pass through cmd.exe at
    all, so that one command is started directly: *direct* is True.

    Raises:
        ValueError: a quoted line break sits on a line only cmd.exe can run.
    """
    lines: list = []
    current = ""
    quoted = False
    for char in text.strip():
        if char == '"':
            quoted = not quoted
        if char == "\n" and not quoted:
            lines.append(current)
            current = ""
        else:
            current += char
    lines.append(current)
    joined: list = []
    for line in (line.strip() for line in lines):
        if not line:
            continue
        if joined and joined[-1].endswith("^"):
            joined[-1] = joined[-1][:-1] + line
        else:
            joined.append(line)
    if not any("\n" in line for line in joined):
        return " & ".join(joined), False
    outside = re.sub(r'"[^"]*"', "", joined[0])
    if len(joined) == 1 and not _CMD_OPERATORS.intersection(outside):
        return joined[0], True
    raise ValueError(
        "Not run: Windows' command prompt cannot pass a line break inside a "
        "quoted argument on a line that also uses its operators or holds "
        "other commands. Send that command on its own, or save the text to "
        "a file and pass the file."
    )


def _captured_stderr(mode: str, default: Any) -> Any:
    """Where *mode* sends this command's stderr; *default* when it asked for nothing.

    Both are destinations for a stream this process already captures — nothing
    is opened by name, so neither can create or truncate a file.
    """
    if mode == _MERGE_STDERR:
        return subprocess.STDOUT
    if mode == _DROP_STDERR:
        return subprocess.DEVNULL
    return default


#: Makes git fail at once instead of asking for a password on the terminal.
#: Git Credential Manager's own sign-in window is left alone: a person at the
#: desktop can answer that one.
_NO_SIGN_IN_PROMPT = {"GIT_TERMINAL_PROMPT": "0"}


_INHERITED_PYTHON_HOME = frozenset({"PYTHONHOME", "UV_INTERNAL__PYTHONHOME"})


def _segment_env(
    assignments: Dict[str, str], marked: bool = True, absolute_path_only: bool = False
) -> Dict[str, str]:
    """This process's child environment plus one segment's assignments.

    *marked* False leaves out the started-by-an-agent marker: full access.
    *absolute_path_only* drops PATH entries that mean the folder the command
    runs in (see :func:`_absolute_path_entries`).

    A copy every time: ``os.environ`` itself is never touched, so nothing a
    command sets outlives it or reaches the agent. GAIA's internal credentials
    are left out (see ``gaia.env.child_env``).

    git is told not to ask for a password on the terminal: nobody can type into
    a command run here, so that prompt would hang until the timeout. A value the user
    or the command already set wins.
    """
    from gaia.skills.human_only import agent_child_env

    env = child_env(assignments)
    # GAIA's own interpreter home (uv's launcher sets it) breaks every other Python.
    assigned = {name.upper() for name in assignments}
    for key in [k for k in env if k.upper() in _INHERITED_PYTHON_HOME]:
        if key.upper() not in assigned:
            del env[key]
    if marked:
        # Marked last, so a command's own assignment can't clear it.
        env = agent_child_env(env)
    # A killed Python child keeps what it printed only if it never buffered it.
    env.setdefault("PYTHONUNBUFFERED", "1")
    # As run_python does: a Python the command starts must not die on a
    # character the console's code page lacks.
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    for name, value in _NO_SIGN_IN_PROMPT.items():
        env.setdefault(name, value)
    if absolute_path_only:
        for key in [k for k in env if k.upper() == "PATH"]:
            kept = _absolute_path_entries(env[key])
            # With none left, an empty PATH would itself mean the current folder.
            if kept:
                env[key] = os.pathsep.join(kept)
    return env


#: Read-only git subcommands whose subprocess environment must disable repo hooks.
_GIT_READ_ONLY_SUBCOMMANDS = frozenset(
    {
        "log",
        "branch",
        "remote",
        "rev-parse",
        "shortlog",
        "rev-list",
        "status",
        "diff",
        "show",
        "describe",
        "ls-files",
        "ls-tree",
        "cat-file",
        "blame",
        "grep",
        "reflog",
    }
)


def _is_unasked_git_read_segment(segment: list) -> bool:
    """Whether *segment* is a read-only git command that must not run repo hooks."""
    if not segment or (_program_behind(segment[0]) or segment[0]).lower() != "git":
        return False
    argv, _ = _git_policy_argv(segment)
    return bool(argv and len(argv) >= 2 and argv[1] in _GIT_READ_ONLY_SUBCOMMANDS)


def _disable_git_hooks(env: Dict[str, str]) -> None:
    """Append core.hooksPath=<devnull> via GIT_CONFIG_* so git runs no hooks."""
    try:
        count = max(0, int(env.get("GIT_CONFIG_COUNT", "0")))
    except ValueError:
        count = 0
    env[f"GIT_CONFIG_KEY_{count}"] = "core.hooksPath"
    env[f"GIT_CONFIG_VALUE_{count}"] = os.devnull
    env["GIT_CONFIG_COUNT"] = str(count + 1)


class _UnrunnableLines(Exception):
    """A step of several lines cmd.exe cannot run; it was never started."""


#: How long run_shell_command waits on a command in the terminal before it
#: returns "still running" and leaves the command going.
TERMINAL_BACKGROUND_SECONDS = 30

#: The longest read_terminal waits in one call.
TERMINAL_READ_MAX_SECONDS = 120

#: The tools offered only on a turn whose window has a terminal attached.
TERMINAL_TOOLS = ("read_terminal", "send_terminal_input", "stop_terminal_command")

#: Programs that run each typed line as a command: shells, interpreters, remote and database sessions.
_TYPED_COMMAND_PROGRAMS = frozenset(
    {
        "bash", "sh", "zsh", "fish", "dash", "ksh", "csh", "tcsh", "cmd",
        "powershell", "pwsh", "wsl", "python", "python3", "py", "pythonw",
        "ipython", "node", "deno", "bun", "irb", "ruby", "perl", "php", "lua",
        "r", "julia", "ghci", "erl", "iex", "scala", "gdb", "lldb", "ssh",
        "telnet", "ftp", "sftp", "psql", "mysql", "sqlite3", "redis-cli",
        "mongo", "mongosh", "docker", "kubectl", "tsx", "ts-node", "less",
        "more", "man", "vi", "vim", "nvim", "nano", "emacs",
    }
)  # fmt: skip

#: What GAIA may type into one of those outside full access: an answer, never a word
#: that could itself be a command (``Restart-Computer`` is short too).
_SHORT_ANSWER = re.compile(r"(?i)(y|n|yes|no|\d{1,3})?")


def _hand_to_user(reveal: Callable[[], None]) -> str:
    """Open the terminal on a command waiting for the user; what GAIA may say about it."""
    try:
        reveal()
    except TerminalRunFailed as exc:
        logger.warning("Could not open the terminal for the user: %s", exc)
        return (
            f"GAIA could not open the terminal ({exc}); the command is in its GAIA tab"
        )
    return "The terminal is open for the user"


def _runs_typed_commands(command_line: str) -> bool:
    """Whether *command_line* may start a program that runs what is typed into it as commands.

    Any word counts, not only the first: a launcher (``uv run python``, ``npx
    tsx``, ``env bash``) or a quoted path with spaces puts the program further in.
    """
    for word in re.findall(r'"[^"]*"|\'[^\']*\'|\S+', command_line):
        name = re.split(r"[\\/]", word.strip("\"'"))[-1].lower()
        if name.removesuffix(".exe") in _TYPED_COMMAND_PROGRAMS:
            return True
    return False


#: A prompt GAIA must leave to the user: it asks for a secret.
_SECRET_PROMPT = re.compile(
    r"pass(word|phrase|code)|secret|\btoken\b|\botp\b|\bpin\b|"
    r"verification code|one[- ]time|2fa|two[- ]factor|api[ _-]?key",
    re.IGNORECASE,
)


class _CommandStillRunning(Exception):
    """The step is still going in the terminal after its first wait.

    Carries what it has printed so far and the line the cursor is on.
    """

    def __init__(self, stdout: str = "", last_line: str = ""):
        super().__init__("command still running")
        self.stdout = stdout
        self.last_line = last_line


class _CommandCancelled(Exception):
    """Stop landed while the step was running; it was killed part-way.

    Carries what the command had printed before the kill, so the caller can
    report the partial work rather than an empty result.
    """

    def __init__(self, stdout: str = "", stderr: str = ""):
        super().__init__("command cancelled")
        self.stdout = stdout
        self.stderr = stderr


def _wait_plain(process: "subprocess.Popen", timeout: float) -> Tuple[Any, Any, bool]:
    """Wait the whole deadline in one call, for callers with no cancel channel."""
    stdout, stderr = process.communicate(timeout=timeout)
    return stdout, stderr, False


def _run_pipeline(
    segments: list,
    modes: tuple,
    envs: tuple,
    cwd: str,
    timeout: float,
    waiter: Optional[Callable] = None,
    marked: bool = True,
    absolute_path_only: bool = False,
) -> subprocess.CompletedProcess:
    """Run validated ``a | b | c`` segments as chained processes, no shell.

    ``returncode`` is the rightmost failing stage (pipefail), so ``pytest |
    tail`` cannot turn a failing suite into a passing check. An upstream stage
    killed by SIGPIPE is not a failure: that is how ``| head`` ends a pipeline.

    *modes* is each segment's stderr redirection, if it asked for one. A merged
    segment writes stderr down its own stdout pipe, which is what puts it in
    front of the next stage's ``grep``; neither mode touches a return code.

    *envs* is each segment's own environment assignments, applied to that
    segment's process and to nothing else.
    """
    deadline = time.monotonic() + timeout
    procs: list = []
    errs: list = []
    upstream = None
    try:
        for index, argv in enumerate(segments):
            mode = modes[index] if index < len(modes) else ""
            err_target = _captured_stderr(mode, None)
            if err_target is None:
                errs.append(
                    tempfile.TemporaryFile()  # pylint: disable=consider-using-with
                )
                err_target = errs[-1]
            seg_env = _segment_env(
                envs[index] if index < len(envs) else {},
                marked,
                absolute_path_only,
            )
            if _is_unasked_git_read_segment(argv):
                _disable_git_hooks(seg_env)
            procs.append(
                subprocess.Popen(  # pylint: disable=consider-using-with
                    argv,
                    cwd=cwd,
                    stdin=subprocess.DEVNULL if upstream is None else upstream,
                    stdout=subprocess.PIPE,
                    stderr=err_target,
                    env=seg_env,
                    # Its own process group, so a kill reaches descendants and
                    # never the agent's own group.
                    start_new_session=os.name != "nt",
                )
            )
            if upstream is not None:
                # Only the child may hold the read end, or an early-exiting
                # reader never delivers SIGPIPE to the writer.
                upstream.close()
            upstream = procs[-1].stdout
        try:
            out, _, cancelled = (waiter or _wait_plain)(
                procs[-1], max(deadline - time.monotonic(), 0)
            )
            if cancelled:
                # The last stage is already dead; the handler below takes the
                # rest of the chain with it.
                raise _CommandCancelled(_as_text(out), _read_all(errs))
            for proc in procs[:-1]:
                proc.wait(timeout=max(deadline - time.monotonic(), 0))
        except subprocess.TimeoutExpired as exc:
            for proc in procs[:-1]:
                # A reaped stage's pid may already belong to someone else.
                if proc.poll() is None:
                    terminate_process_tree(proc, read_output=False)
            # The last stage's reader holds what it printed before the kill.
            out, _ = terminate_process_tree(procs[-1])
            for proc in procs:
                proc.wait()
            raise subprocess.TimeoutExpired(
                exc.cmd, timeout, output=out or exc.output, stderr=_read_all(errs)
            ) from exc
    except BaseException:
        for proc in procs:
            if proc.poll() is None:
                terminate_process_tree(proc, read_output=False)
                proc.wait()
            if proc.stdout and not proc.stdout.closed:
                proc.stdout.close()
        raise
    finally:
        stderr = _read_all(errs)
        for err in errs:
            err.close()

    sigpipe = -getattr(signal, "SIGPIPE", 0)
    codes = [
        (
            0
            if (i < len(procs) - 1 and sigpipe and proc.returncode == sigpipe)
            else proc.returncode
        )
        for i, proc in enumerate(procs)
    ]
    failed = [code for code in codes if code != 0]
    completed = subprocess.CompletedProcess(
        args=segments,
        returncode=failed[-1] if failed else 0,
        stdout=(out or b"").decode("utf-8", errors="replace"),
        stderr=stderr,
    )
    # Which stage set the code decides whether grep's exit 1 is "no match".
    completed.stage_codes = codes
    return completed


#: Unix commands cmd.exe spells differently, used only when Git-for-Windows
#: has not put the Unix one on PATH.
_UNIX_TO_WIN = {
    "ls": "dir",
    "pwd": "cd",
    "cat": "type",
    "which": "where",
    "cp": "copy",
    "mv": "move",
}


#: cmd.exe tools that Git-for-Windows shadows with a GNU tool of the same name.
_SHADOWED_WIN_TOOLS = frozenset({"find", "sort"})

#: A cmd-style switch: /c, /i, /+3, /off — one segment, so never a path.
_CMD_SWITCH_RE = re.compile(r"/[a-z+?][^/\\]*", re.IGNORECASE)


def _wants_windows_tool(segment: list) -> bool:
    """Whether *segment* is find/sort spelled with cmd-style ``/x`` switches."""
    return segment[0].lower().removesuffix(".exe") in _SHADOWED_WIN_TOOLS and any(
        _CMD_SWITCH_RE.fullmatch(arg) for arg in segment[1:]
    )


def _cmd_pipe_positions(text: str) -> list:
    """Offsets of every ``|`` cmd.exe reads as a pipe: not quoted, not ``^|``."""
    honour_quotes = text.count('"') % 2 == 0
    positions: list = []
    quoted = False
    index = 0
    while index < len(text):
        char = text[index]
        if honour_quotes and char == '"':
            quoted = not quoted
        elif not quoted and char == "^":
            index += 2
            continue
        elif not quoted and char == "|":
            positions.append(index)
        index += 1
    return positions


def _posix_pipe_positions(text: str) -> list:
    """Offsets of every ``|`` sh reads as a pipe, spaced or not.

    sh's quoting, which is also shlex's: single quotes take everything
    literally, and a backslash outside them escapes the next character.
    """
    positions: list = []
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and quote != "'":
            index += 2
            continue
        if quote:
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "|":
            positions.append(index)
        index += 1
    return positions


#: The only characters a cmd.exe line may hold and still be classified read-only.
_CMD_PLAIN_LINE = re.compile(r"[A-Za-z0-9 ._\\/:-]*")
#: The same, with double-quoted words: cmd.exe and every Windows program split
#: on them as GAIA does. Single quotes are not quotes to cmd.exe, so none here.
_CMD_QUOTED_LINE = re.compile(r'(?:[A-Za-z0-9 ._\\/:-]|"[A-Za-z0-9 ._\\/:-]*")*')

#: A PowerShell line that is one cmdlet reading paths given as single-quoted
#: literals, which PowerShell never expands. A property may follow, never a call.
_PS_LITERAL = r"'[A-Za-z0-9 ._\\/:-]+'"
_PS_READ_CALL = (
    r"(?:Get-Item|gi|Get-ChildItem|gci|Get-FileHash|Get-Content|gc|Test-Path"
    r"|Get-ItemProperty|gp)"
    r"(?:\s+(?:-(?:Literal)?Path\s+)?"
    + _PS_LITERAL
    + r"|\s+-Algorithm\s+(?:SHA1|SHA256|SHA384|SHA512|MD5)"
    r"|\s+-(?:Raw|Force))+"
)
_POWERSHELL_READ = re.compile(
    r"\s*(?:powershell|pwsh)(?:\.exe)?"
    r"(?:\s+-(?:NoProfile|NoLogo|NonInteractive))*"
    r"\s+-(?:Command|c)\s+"
    r'(?:"(?:' + _PS_READ_CALL + r"|\(" + _PS_READ_CALL + r'\)\.[A-Za-z]+)"'
    r"|" + _PS_READ_CALL + r")\s*",
    re.IGNORECASE,
)


def _ps_code_outside_literals(body: str) -> str:
    """*body* with each single-quoted PowerShell string blanked to ``''``.

    Such a string is literal text, never a command. A ``'`` inside a
    double-quoted string opens nothing. A body holding a backtick or any
    non-ASCII character (PowerShell also takes curly quotes as quotes) comes
    back unchanged, as does one whose quotes do not close.
    """
    if "`" in body or not body.isascii():
        return body
    out = []
    i, in_double = 0, False
    while i < len(body):
        char = body[i]
        if char == '"':
            in_double = not in_double
        elif char == "'" and not in_double:
            end = i + 1
            while end < len(body):
                if body[end] == "'":
                    if body[end + 1 : end + 2] != "'":
                        break
                    end += 1  # '' is one quote inside the string
                end += 1
            if end >= len(body):
                return body
            out.append("''")
            i = end + 1
            continue
        out.append(char)
        i += 1
    return body if in_double else "".join(out)


#: certutil hashes a file with this verb and nothing else on its line.
_HASHFILE_ALGORITHMS = frozenset(
    {"md2", "md4", "md5", "sha1", "sha256", "sha384", "sha512"}
)


def _windows_read_segment(segment: list) -> bool:
    """Whether *segment* is ``type <file>...`` or ``certutil -hashfile <file> [alg]``."""
    name = segment[0].lower()
    if name == "type":
        return len(segment) > 1 and not any(a.startswith("/") for a in segment[1:])
    if name not in ("certutil", "certutil.exe") or len(segment) not in (3, 4):
        return False
    if segment[1].lower() not in ("-hashfile", "/hashfile"):
        return False
    return len(segment) == 3 or segment[3].lower() in _HASHFILE_ALGORITHMS


#: What a line run with nobody asked may hold. No quote, caret, %, !, redirect
#: or bracket, so GAIA and cmd.exe or sh cannot read it two different ways;
#: no comma or semicolon either, which cmd's ``dir`` reads as a path separator.
_UNASKED_LINE = re.compile(r"[A-Za-z0-9 \t._\\/:+|&-]*")
#: A leading ``cd <folder> &&``, the folder quoted or not. Nothing cmd.exe or
#: sh would expand may sit in it, so it names the folder it reads as.
_LEADING_CD = re.compile(
    r"\s*cd(?:\s+/d)?\s+"
    r"(?:\"(?P<quoted>[^\"%^!$`]+)\"|(?P<plain>[^\s\"'%^!$`&|;<>()]+))"
    r"\s*&&\s*(?=\S)",
    re.IGNORECASE,
)
#: Hiding or merging stderr, the one redirect such a line may carry.
_DISCARDED_STDERR = re.compile(
    r"(?<!\S)2>(?:/dev/null|nul|\$null|&1)(?=$|[\s;&|])", re.I
)

#: Commands that may run with nobody asked: each only prints what it reads, and
#: none takes a flag that writes, runs a program, or reaches another machine.
_UNASKED_COMMANDS = frozenset(
    {
        "ls",
        "dir",
        "pwd",
        "cat",
        "head",
        "tail",
        "grep",
        "wc",
        "stat",
        "df",
        "whoami",
        "uname",
        "which",
        "whereis",
        "basename",
        "dirname",
        "echo",
        "git",
    }
)

#: An option with nothing attached; a value in its own word gets the path check.
_UNASKED_FLAG = re.compile(r"--?[A-Za-z0-9][A-Za-z0-9-]*")
#: A Windows switch carrying a value (``findstr /d:C:\Windows``) hides a path.
_SWITCH_WITH_VALUE = re.compile(r"/[A-Za-z?]+:")
#: Any Windows switch: ``/s`` hides in bundles like ``/si``, so none run unasked.
_WINDOWS_SWITCH = re.compile(r"/[A-Za-z?]+")
#: ``D:x`` is relative to drive D's own current folder, not to this one.
_DRIVE_RELATIVE = re.compile(r"[A-Za-z]:(?![\\/])")
#: ``dir`` switches that only change how the listing looks; ``/s`` walks.
_DIR_DISPLAY_SWITCHES = frozenset({"/b", "/w", "/l", "/n", "/q"})


#: Device names Windows opens wherever they appear, whatever the folder or suffix.
_WINDOWS_DEVICES = frozenset(
    {"con", "prn", "aux", "nul", "clock$", "conin$", "conout$"}
    | {f"com{n}" for n in range(10)}
    | {f"lpt{n}" for n in range(10)}
)


def _names_a_device(word: str) -> bool:
    """Whether *word* names a Windows device (``CON``, ``nul.txt``, ``C:/x/COM1``)."""
    last = re.split(r"[\\/]", word)[-1]
    return last.split(".", 1)[0].rstrip(": ").lower() in _WINDOWS_DEVICES


def _short_flags_hold(segment: list, letters: str) -> bool:
    """Whether a short-option word of *segment* holds any of *letters*."""
    return any(
        word.startswith("-")
        and not word.startswith("--")
        and any(letter in word for letter in letters)
        for word in segment[1:]
    )


#: Long options that walk a tree, follow a link, wait for more input, or read
#: the files a list names (``wc --files0-from``).
_ASKING_LONG_OPTIONS = frozenset(
    {
        "--recursive",
        "--dereference",
        "--dereference-recursive",
        "--directories",
        "--devices",
        "--follow",
        "--show-signature",
        "--files0-from",
    }
)


def _segment_runs_unasked(segment: list) -> bool:
    """Whether *segment* is a listed command, by bare name, with plain options.

    A walk (``-r``, ``-R``, ``/s``) reads files nobody named, so it asks, as do
    a link followed (``-L``), a read that never ends (``tail -f``), a device
    name, and ``git log --show-signature``, which starts gpg.
    """
    name = segment[0].lower()
    if name.endswith(".exe"):
        name = name[:-4]
    if name not in _UNASKED_COMMANDS:
        return False
    if _short_flags_hold(segment, "rRL"):
        return False
    if name == "grep" and _short_flags_hold(segment, "dD"):
        return False
    if name == "tail" and _short_flags_hold(segment, "fF"):
        return False
    for word in segment[1:]:
        if word.startswith("-") and not _UNASKED_FLAG.fullmatch(word):
            return False
        # GNU tools accept any unambiguous prefix (``--recurs``, ``--files0``).
        if word.startswith("--") and any(
            option.startswith(word.lower()) for option in _ASKING_LONG_OPTIONS
        ):
            return False
        if name == "dir" and word.lower() in _DIR_DISPLAY_SWITCHES:
            continue
        if _WINDOWS_SWITCH.fullmatch(word) or _SWITCH_WITH_VALUE.match(word):
            return False
        if _DRIVE_RELATIVE.match(word) or ".." in re.split(r"[\\/]", word):
            # ``link/..`` climbs from where the link lands, not from here.
            return False
        if _names_a_device(word):
            return False
    return True


#: What cmd.exe tries after a bare program name when PATHEXT is not set.
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD;.VBS;.VBE;.JS;.JSE;.WSF;.WSH;.MSC"

#: cmd.exe's own commands, which no file of the same name can replace.
_CMD_BUILTINS = frozenset({"dir", "echo", "cd", "chdir", "type"})


def _program_suffixes() -> List[str]:
    """``""`` then every extension cmd.exe tries, PATHEXT's first, lower-case."""
    listed = f"{os.environ.get('PATHEXT', '')};{_DEFAULT_PATHEXT}".split(";")
    return ["", *dict.fromkeys(ext.strip().lower() for ext in listed if ext.strip())]


def _folder_shadows(folder: str, token: str) -> bool:
    """Whether *folder* holds a file cmd.exe could run for *token* before PATH."""
    try:
        files = {
            entry.name.lower()
            for entry in os.scandir(folder)
            if not entry.is_dir(follow_symlinks=False)
        }
    except OSError:
        return True
    name = token.lower().removesuffix(".exe")
    stems = {token.lower(), name, _UNIX_TO_WIN.get(name, name)}
    return any(
        f"{stem}{suffix}" in files for stem in stems for suffix in _program_suffixes()
    )


def _absolute_path_entries(path: str) -> List[str]:
    """*path*'s entries that name a fixed folder.

    The rest mean "the folder the command runs in": an empty entry to sh, and
    on Windows any relative one, such as a ``%NVM_HOME%`` left behind after its
    variable was deleted.
    """
    return [entry for entry in path.split(os.pathsep) if entry and os.path.isabs(entry)]


def _listed_reads_only(segments: list) -> bool:
    """Whether every program in *segments* is one an unasked read may run."""

    def listed(segment: list) -> bool:
        if not segment:
            return False
        name = re.split(r"[\\/]", segment[0])[-1].lower().removesuffix(".exe")
        if name == "git":
            # Only git's own reads; an approved commit or push keeps PATH as is.
            argv, _ = _git_policy_argv(segment)
            return bool(argv) and len(argv) > 1 and argv[1] in _GIT_UNASKED_SUBCOMMANDS
        return name in _UNASKED_COMMANDS | {"where"}

    return bool(segments) and all(listed(segment) for segment in segments)


#: A program spelled with a folder or a drive (``.\gh``, ``C:gh``), not a bare name.
_PATH_SPELLING = re.compile(r"[\\/:]")


def _program_on_path(name: str, cwd: str) -> Optional[str]:
    """Where PATH alone finds program *name*: never *cwd*, never a relative entry."""
    # A drive or folder in the name would make the join below ignore PATH.
    if _PATH_SPELLING.search(name):
        return None
    here = os.path.normcase(os.path.realpath(cwd))
    # cmd.exe never runs a PATH file that has no extension.
    suffixes = _program_suffixes()[1:]
    if os.path.splitext(name)[1].lower() in suffixes:
        suffixes = ["", *suffixes]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry or not os.path.isabs(entry):
            continue
        if os.path.normcase(os.path.realpath(entry)) == here:
            continue
        for suffix in suffixes:
            candidate = os.path.join(entry, name + suffix)
            if os.path.isfile(candidate):
                return candidate
    return None


#: What Windows starts without a shell; a ``.bat`` or ``.cmd`` needs cmd.exe.
_DIRECT_PROGRAM_SUFFIXES = (".exe", ".com")


def _pin_argv_program(argv: list, cwd: str) -> list:
    """*argv* with its bare program replaced by the file PATH alone finds.

    For a Windows run with no shell, which would otherwise look in GAIA's own
    program folder and current folder before PATH. A granted command runs the
    program PATH finds, never one in the working folder.
    """
    name = argv[0]
    # A folder or drive spelling runs as typed: no grant matches it, so it was asked.
    if _PATH_SPELLING.search(name):
        return argv
    program = _program_on_path(name, cwd)
    if program is None:
        raise FileNotFoundError(
            f"'{name}' was not found on PATH. Install it, or add the folder "
            "that holds it to PATH."
        )
    if not program.lower().endswith(_DIRECT_PROGRAM_SUFFIXES):
        raise FileNotFoundError(
            f"'{name}' on PATH is {program}, which Windows starts only through "
            "cmd.exe, and this command runs without a shell. Run it from a "
            "terminal instead."
        )
    return [program, *argv[1:]]


#: The leading program word of one cmd.exe pipe piece.
_PIECE_PROGRAM = re.compile(r"^(\s*)([A-Za-z0-9_-]+(?:\.exe)?)(?=\s|$)", re.I)


def _pin_listed_programs(shell_text: str, cwd: str) -> Tuple[str, bool]:
    """*shell_text* with each listed read's program run from where PATH finds it.

    cmd.exe looks in the folder it runs in before PATH. Returns the text, and
    whether every piece is a listed read, so the child can also be told not to
    search its folder at all.
    """
    pinned, all_listed = [], True
    for piece in _split_cmd_pipes(shell_text):
        match = _PIECE_PROGRAM.match(piece)
        name = match.group(2).lower().removesuffix(".exe") if match else ""
        listed = name in _UNASKED_COMMANDS or name == "where"
        all_listed = all_listed and listed
        if listed and name not in _CMD_BUILTINS:
            found = _program_on_path(name, cwd)
            if found is not None:
                piece = f'{match.group(1)}"{found}"{piece[match.end():]}'
        pinned.append(piece)
    return "|".join(pinned), all_listed


#: git reads that never start a program a repository's own config can name.
#: ``status`` runs core.fsmonitor; anything that renders a diff can run
#: diff.external or a textconv driver, so those still ask.
_GIT_UNASKED_SUBCOMMANDS = frozenset(
    {"log", "branch", "remote", "rev-parse", "shortlog", "rev-list"}
)

#: Repository-local settings (``section.key``, lower-cased as git compares
#: them) under which a git command can start a program the repo names. An
#: include pulls in settings nobody has read, so it counts as one.
_GIT_PROGRAM_CONFIG_KEY = re.compile(
    r"^(?:core\.(?:fsmonitor|pager|editor|sshcommand|askpass|gitproxy"
    r"|alternaterefscommand)"
    r"|pager\..*|log\.showsignature|sequence\.editor|interactive\.difffilter"
    r"|diff\.external|diff\..*\.(?:textconv|command)|merge\..*\.driver"
    r"|filter\..*|include\..*|includeif\..*"
    r"|gpg\.(?:.*\.)?(?:program|defaultkeycommand)"
    r"|credential\.(?:.*\.)?helper|protocol\.(?:.*\.)?allow"
    r"|remote\..*\.(?:uploadpack|receivepack|vcs)"
    r"|(?:difftool|mergetool|browser|man)\..*\.(?:cmd|path)|web\.browser"
    r"|trailer\..*\.(?:command|cmd)|sendemail\..*)$"
)
#: The values under which a listed setting is off.
_GIT_FALSE_VALUES = frozenset({"false", "no", "off", "0", ""})
#: Settings that run a shell command only when the value starts with ``!``.
_GIT_SHELL_VALUE_KEY = re.compile(r"^(?:alias\..*|submodule\..*\.update)$")
#: How long reading one config file may take before the repo counts as odd.
_GIT_CONFIG_READ_SECONDS = 10


def _git_config_runs_program(key: str, value: Optional[str]) -> bool:
    """Whether the repo setting *key* = *value*, as git parsed it, runs a program."""
    key = key.lower()
    if _GIT_SHELL_VALUE_KEY.match(key):
        return (value or "").startswith("!")
    if not _GIT_PROGRAM_CONFIG_KEY.match(key):
        return False
    if key.startswith(("include.", "includeif.")):
        return True
    # A key with no value is git's shorthand for true.
    return value is None or value.lower() not in _GIT_FALSE_VALUES


def _git_config_entries(
    path: Path, git: str
) -> Optional[List[Tuple[str, Optional[str]]]]:
    """The settings in the config file *path* as git itself parses them, or None.

    Reading config starts no program: fsmonitor is forced off, nothing pages,
    includes are not followed and no system or global file is read.
    """
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    argv = [git, "--no-pager", "-c", "core.fsmonitor=false", "config"]
    argv += ["--file", str(path.resolve()), "--no-includes", "--list", "-z"]
    try:
        # An empty folder with a ceiling above it, so git finds no repository.
        with tempfile.TemporaryDirectory() as outside:
            env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(outside)
            done = subprocess.run(  # nosec B603 - PATH-only git, fixed argv, no shell
                argv,
                capture_output=True,
                check=False,
                timeout=_GIT_CONFIG_READ_SECONDS,
                env=env,
                cwd=outside,
                stdin=subprocess.DEVNULL,
            )
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("Could not read git config %s: %s", path, e)
        return None
    if done.returncode != 0:
        return None
    entries: List[Tuple[str, Optional[str]]] = []
    for item in done.stdout.decode("utf-8", errors="replace").split("\0"):
        if not item:
            continue
        key, newline, value = item.partition("\n")
        entries.append((key, value if newline else None))
    return entries


#: What git accepts in HEAD: a ref under refs/, or a SHA-1 or SHA-256 commit id.
_GIT_HEAD = re.compile(r"ref:\s*refs/|[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?\s*$")


def _git_head_is_valid(head: Path) -> bool:
    """Whether git would accept *head*, so it stops looking for a repository here."""
    if head.is_symlink() or not head.is_file():
        return False
    return bool(_GIT_HEAD.match(head.read_text(encoding="utf-8", errors="replace")))


def _git_dirs(start: str) -> Optional[List[Path]]:
    """The git dirs whose ``config`` a git run in *start* reads, or None if odd."""
    here = Path(start).resolve()
    for folder in (here, *here.parents):
        dot = folder / ".git"
        if dot.is_dir():
            # git skips a .git that is not a repository and keeps looking up,
            # so anything short of one git would use asks.
            if not _git_head_is_valid(dot / "HEAD"):
                return None
            # git follows commondir inside a .git folder too.
            dirs = [dot]
            common = dot / "commondir"
            if common.is_file():
                shared = common.read_text().strip()
                if is_off_this_pc(shared):
                    return None
                dirs.append((dot / shared).resolve())
            if not all(
                (d / part).is_dir() for d in dirs for part in ("objects", "refs")
            ):
                return None
            return dirs
        if os.path.lexists(folder / "HEAD"):
            # git may take this folder as the repository, config and all.
            return None
        if dot.is_file():
            text = dot.read_text(encoding="utf-8", errors="replace").strip()
            if not text.startswith("gitdir:"):
                return None
            pointer = text[len("gitdir:") :].strip()
            if is_off_this_pc(pointer):
                return None
            gitdir = (folder / pointer).resolve()
            dirs = [gitdir]
            common = gitdir / "commondir"
            if common.is_file():
                shared = common.read_text().strip()
                if is_off_this_pc(shared):
                    return None
                dirs.append((gitdir / shared).resolve())
            return dirs
    return []


def _git_repo_config_is_plain(start: str) -> bool:
    """Whether the repository around *start* configures no program for git.

    Ordinary settings (submodules, LFS, signing on commit...) keep a repo
    plain. A key in ``_GIT_PROGRAM_CONFIG_KEY`` set to anything but a false
    value, an include, or a config git can't read makes it ask.
    """
    dirs = _git_dirs(start)
    if dirs is None:
        return False
    files = [
        gitdir / name
        for gitdir in dirs
        for name in ("config", "config.worktree")
        if (gitdir / name).is_file()
    ]
    if files:
        from gaia.automations.checks import program_on_path

        git = program_on_path("git")
        if git is None:
            return False
        for path in files:
            entries = _git_config_entries(path, git)
            if entries is None or any(
                _git_config_runs_program(k, v) for k, v in entries
            ):
                return False
    return True


_GIT_DIFF_FLAG = re.compile(
    r"^(?:-p|-u|-U\d*|--remerge-diff|--binary"
    r"|-G.*|-S.*|--patch.*|--stat.*|--numstat|--shortstat|--dirstat.*"
    r"|--summary|--ext-diff|--textconv|--word-diff.*|--color-words.*|--raw"
    r"|--name-only|--name-status|--check|--follow|--cc|-c|-m|--diff-merges.*)$"
)


def _git_may_run_repo_programs(segment: list, cwd: str) -> bool:
    """Whether this git call, run in *cwd*, could start a program a repo names."""
    if (_program_behind(segment[0]) or segment[0]).lower() != "git":
        return False
    argv, _ = _git_policy_argv(segment)
    if not argv or len(argv) < 2 or argv[1] not in _GIT_UNASKED_SUBCOMMANDS:
        return True
    # `git remote show` contacts the remote; only listing stays local.
    if argv[1] == "remote" and any(w not in ("-v", "--verbose") for w in argv[2:]):
        return True
    if any(_GIT_DIFF_FLAG.match(token) for token in segment[1:]):
        return True
    # Only `-C <dir>` may sit before the subcommand; it moves the repo read.
    globals_ = segment[1 : len(segment) - len(argv) + 1]
    where = Path(cwd)
    while globals_:
        if globals_[0] != "-C" or len(globals_) < 2:
            return True
        if is_off_this_pc(globals_[1]):
            return True
        where = where / globals_[1]
        globals_ = globals_[2:]
    return not _git_repo_config_is_plain(str(where))


def _git_reads_repo_programs(segment: list, cwd: str) -> bool:
    """Whether this git call reads a repo config that may name a program.

    Unlike :func:`_git_may_run_repo_programs` the subcommand does not matter:
    a granted read is judged on the repository alone.
    """
    if not segment or (_program_behind(segment[0]) or segment[0]).lower() != "git":
        return False
    where = Path(cwd)
    rest = segment[1:]
    while rest and rest[0].startswith("-"):
        if rest[0] == "-C" and len(rest) >= 2:
            if is_off_this_pc(rest[1]):
                return True
            where = where / rest[1]
            rest = rest[2:]
        elif rest[0] in GIT_GLOBAL_FLAGS_NO_VALUE:
            rest = rest[1:]
        elif rest[0] in GIT_TERMINAL_FLAGS:
            break
        else:
            # --git-dir, --work-tree, -c ...: another repo or setting is read.
            return True
    return not _git_repo_config_is_plain(str(where))


def _pipe_dialect() -> str:
    """Whose pipe rules a step follows: cmd.exe's on Windows, sh's elsewhere."""
    return "cmd" if os.name == "nt" else "posix"


def _pipe_positions(text: str) -> list:
    """Offsets of every ``|`` that ends a command when this step runs."""
    if _pipe_dialect() == "cmd":
        return _cmd_pipe_positions(text)
    return _posix_pipe_positions(text)


def _split_at(text: str, positions: list) -> list:
    """*text* cut at each offset in *positions*, dropping the character there."""
    pieces: list = []
    start = 0
    for position in positions:
        pieces.append(text[start:position])
        start = position + 1
    pieces.append(text[start:])
    return pieces


def _split_cmd_pipes(text: str) -> list:
    """*text* split on the ``|`` cmd.exe reads as a pipe: not quoted, not ``^|``."""
    return _split_at(text, _cmd_pipe_positions(text))


def _split_shell_pipes(text: str) -> list:
    """*text* split on every ``|`` that ends a command when this step runs."""
    return _split_at(text, _pipe_positions(text))


def _system32_tool(name: str) -> str:
    """The absolute path of the Windows *name* tool in System32."""
    root = os.environ.get("SystemRoot")
    if not root:
        raise RuntimeError(
            f"SystemRoot is not set, so Windows {name}.exe cannot be located. "
            "Run the command from a normal Windows session, or use the GNU "
            f"spelling of {name} (e.g. '{name} -...')."
        )
    path = os.path.join(root, "System32", f"{name}.exe")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Windows {name} not found at {path}")
    return path


def _pin_windows_tools(shell_text: str, segments: list) -> str:
    """*shell_text* with each ``/x``-switch find/sort pinned to System32 by path.

    By path, not PATH order: Git-for-Windows' GNU find reads ``/c`` as the C:
    drive and walks all of it, and cmd.exe would also prefer a ``find.bat`` in
    the working directory.
    """
    if not any(_wants_windows_tool(segment) for segment in segments):
        return shell_text
    pieces = _split_cmd_pipes(shell_text)
    if len(pieces) != len(segments):
        raise ValueError(
            f"Cannot tell which command is find/sort in: {shell_text}. "
            "Put spaces around each '|' and run it again."
        )
    pinned = []
    for piece, segment in zip(pieces, segments):
        if _wants_windows_tool(segment):
            body = piece.lstrip()
            word = segment[0]
            rest = body[len(word) :]
            if body[: len(word)].lower() != word.lower() or (
                rest and not rest[0].isspace()
            ):
                raise ValueError(
                    f"Cannot pin '{word}' to Windows {word} in: {piece.strip()}. "
                    "Write it unquoted at the start of its pipe segment."
                )
            name = word.lower().removesuffix(".exe")
            piece = f'{piece[: len(piece) - len(body)]}"{_system32_tool(name)}"{rest}'
        pinned.append(piece)
    return "|".join(pinned)


#: Where the cmd.exe launcher below hands the command to its inner cmd.exe.
_CMD_TEXT_ENV = "GAIA_SHELL_COMMAND"

#: subprocess.CREATE_NO_WINDOW, which only exists on Windows builds of Python.
_CREATE_NO_WINDOW = 0x08000000


def _cmd_exe_command() -> Tuple[str, str]:
    """cmd.exe and what follows it on the launcher's command line (see ``_cmd_exe_launch``)."""
    root = os.environ.get("SystemRoot")
    if not root:
        raise RuntimeError(
            "SystemRoot is not set, so cmd.exe and chcp cannot be located. "
            "Run GAIA from a normal Windows session."
        )
    comspec = os.environ.get("COMSPEC") or os.path.join(root, "System32", "cmd.exe")
    # By path, so neither is looked up in the working folder.
    chcp = os.path.join(root, "System32", "chcp.com")
    return comspec, f'/v:on /c ""{chcp}" 65001>nul && "{comspec}" /c !{_CMD_TEXT_ENV}!"'


#: Pagers turned off for a command in the terminal. Git for Windows brings its own cat;
#: other Windows programs have none to call.
_NO_PAGER = ("GIT_PAGER",) if os.name == "nt" else ("GIT_PAGER", "PAGER")

#: Set on every command GAIA runs, whatever the PC's own environment holds.
_ALWAYS_SENT = frozenset(
    {"GAIA_AGENT_CHILD", "PYTHONUNBUFFERED", "PYTHONUTF8", "PYTHONIOENCODING"}
)


def _terminal_spec(
    file: str,
    args: Any,
    env: Dict[str, str],
    cwd: str,
    display: str,
    *,
    absolute_path_only: bool = False,
    own_env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """A step as GAIA desktop's terminal starts it (``desktop_terminal.DesktopTerminal``).

    GAIA desktop lays ``env`` over a fresh copy of this PC's environment, so
    only what this command adds is sent and a program installed since GAIA
    started is found. ``path_prepend`` is what GAIA put in front of PATH (its
    own ``gaia``); ``absolute_path_only`` makes GAIA desktop drop PATH entries
    that mean the command's own folder, as :func:`_segment_env` does here.

    git may ask for a sign-in here, since the user can type into the
    terminal: the hidden path's ``GIT_TERMINAL_PROMPT=0`` is left out unless
    the command (*own_env*) or the user set it.
    """
    own_env = own_env or {}
    env = {
        name: value
        for name, value in env.items()
        if not (
            name in _NO_SIGN_IN_PROMPT
            and value == _NO_SIGN_IN_PROMPT[name]
            and name not in own_env
            and name not in os.environ
        )
    }
    # A pager would wait for keys in the terminal, and runs `!command` typed into it.
    for name in _NO_PAGER:
        if name not in env and name not in os.environ:
            env[name] = "cat"
    path_name = next((name for name in env if name.upper() == "PATH"), None)
    ours = os.environ.get("PATH", "").split(os.pathsep)
    prepend: List[str] = []
    for entry in (env[path_name] if path_name else "").split(os.pathsep):
        if not entry or entry in ours:
            break
        prepend.append(entry)
    return {
        "file": file,
        "args": args,
        # GAIA desktop's environment is not this process's: what GAIA sets on
        # every command goes even when this process happens to have it too.
        "env": {
            name: value
            for name, value in env.items()
            if name != path_name
            and (os.environ.get(name) != value or name in _ALWAYS_SENT)
        },
        "path_prepend": prepend,
        "path_absolute_only": absolute_path_only,
        "cwd": cwd,
        "display": display,
    }


def _terminal_program(program: str, cwd: str, env: Dict[str, str]) -> str:
    """*program* as an absolute path: a name through the command's own PATH, a path from *cwd*."""
    if os.path.isabs(program):
        return program
    if os.sep in program or (os.altsep and os.altsep in program):
        return os.path.normpath(os.path.join(cwd, program))
    path = next((value for name, value in env.items() if name.upper() == "PATH"), "")
    # PATH's own folders only: shutil.which would try the current folder first on Windows.
    suffixes = [""]
    if os.name == "nt" and not os.path.splitext(program)[1]:
        suffixes = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").lower().split(";")
    for folder in _absolute_path_entries(path):
        for suffix in suffixes:
            candidate = os.path.join(folder, program + suffix)
            if os.path.isfile(candidate) and (
                os.name == "nt" or os.access(candidate, os.X_OK)
            ):
                return candidate
    raise FileNotFoundError(
        f"'{program}' was not found on PATH. Install it, or add the folder "
        "that holds it to PATH."
    )


def _cmd_exe_launch(text: str, env: Dict[str, str]) -> Tuple[str, Dict[str, Any]]:
    """The command line and Popen kwargs that run *text* through cmd.exe in UTF-8.

    cmd.exe writes its built-ins' output in the console code page, so ``dir``
    turns every non-ASCII file name into ``?`` before any byte reaches us.
    ``chcp`` only takes effect for a cmd.exe started after it, so an inner one
    runs *text*; it reads *text* through delayed expansion, which the outer
    cmd.exe performs after parsing, so it never acts on the operators in it.
    The child gets its own hidden console so ``chcp`` cannot change the user's.
    """
    comspec, args = _cmd_exe_command()
    command_line = f'"{comspec}" {args}'
    return command_line, {
        # Quoted the way shell=True quotes it, so cmd.exe strips the same quotes.
        "env": {**env, _CMD_TEXT_ENV: f'"{text}"'},
        "creationflags": _CREATE_NO_WINDOW,
    }


def _run_step(
    step: _Step,
    cwd: str,
    timeout: float,
    granted: frozenset,
    waiter: Optional[Callable] = None,
    bypass: bool = False,
    terminal: Optional[Callable] = None,
    terminal_background: Optional[float] = None,
) -> subprocess.CompletedProcess:
    """Run one validated pipeline in *cwd*, and return what it produced.

    Raises ``subprocess.TimeoutExpired`` with whatever it had produced by then,
    or ``_CommandCancelled`` if *waiter* reports a Stop while it was running.

    *terminal*, when given, runs a step that is one process in the desktop
    window's terminal instead: ``terminal(spec, timeout, background)`` returns
    a ``desktop_terminal.TerminalOutcome``. The step is the same program,
    arguments and folder either way; only where it runs differs. A terminal
    has one output stream, so the result's stderr is empty. With
    *terminal_background*, a step still going after that many seconds is left
    running and raises ``_CommandStillRunning``.

    On Windows a step goes through cmd.exe as its own string — never the whole
    line, whose connectors cmd.exe would act on without any of the per-segment
    validation the line has been through here.
    """
    segments = step.segments
    # A read can run with nobody asked, so nothing it starts may be found
    # through a PATH entry that means the folder it runs in.
    absolute_path_only = not bypass and _listed_reads_only(segments)

    # On Windows, many commands are shell built-ins (dir, cd, type, echo) and
    # Unix commands (ls, pwd, cat) don't exist as .exe files. Since the command
    # has already been validated against the whitelist, we use shell=True on
    # Windows so cmd.exe can resolve both built-ins and commands on PATH
    # (including those from Git for Windows which provides ls, cat, grep, etc.).
    #
    # A skill-granted CLI is the exception, and must stay one. It is a real
    # executable — it needs no built-in resolution — and it is the one path that
    # can run without a confirmation prompt, on arguments built from untrusted
    # remote text (an issue body the model just read). Handing cmd.exe the raw
    # STRING there would let that text act: `--search "x|whoami"` is one argv
    # token to every check above and two commands to cmd.exe, and `%VAR%`
    # expands into a value the approval prompt never showed. argv goes to the
    # process verbatim, so neither is possible.
    # One segment only: the `|` tokens are already dropped, so an argv run of a
    # pipeline would concatenate its commands. Off Windows, _run_pipeline
    # chains the segments.
    lone_granted_segment = _is_lone_granted_segment(segments, granted)
    # An environment assignment is scoped to its own segment, and cmd.exe owns
    # the whole string it is handed — so a step carrying one runs as argv here
    # too, and gives up cmd.exe's built-in resolution to keep that scope.
    #
    # Bypass mode needs a shell off Windows too: the operators it unblocks ARE
    # the shell. A redirect is a token to the walk above and a file write to sh,
    # so an argv run would pass '>' to the program as an operand.
    argv_only = step.argv_only
    use_shell = (
        not argv_only
        and (os.name == "nt" or bypass)
        and not lone_granted_segment
        and not any(step.envs or ())
    )

    exec_cmd = [part for segment in segments for part in segment]
    if argv_only and os.name == "nt" and not _PATH_SPELLING.search(exec_cmd[0]):
        # By PATH alone, never from cwd.
        program = _program_on_path(exec_cmd[0], cwd)
        if program is None:
            raise FileNotFoundError(
                f"'{exec_cmd[0]}' was not found on PATH. Install it, or search "
                "with findstr on named files."
            )
        exec_cmd = [program, *exec_cmd[1:]]
    elif not use_shell and os.name == "nt":
        # Every segment, so a pipeline's later programs are pinned as well. A
        # /x-switch find or sort is Windows' own, never a GNU one earlier on PATH.
        segments = [
            (
                [_system32_tool(segment[0].lower().removesuffix(".exe")), *segment[1:]]
                if _wants_windows_tool(segment)
                else _pin_argv_program(segment, cwd)
            )
            for segment in segments
        ]
        exec_cmd = [part for segment in segments for part in segment]
    listed_only = False
    direct = False
    if use_shell:
        # The step's own text, to preserve quoting (critical for PowerShell).
        # On Windows it keeps the stderr redirections, spelled cmd.exe's way:
        # cmd.exe owns the pipeline here, so only it can route a middle
        # segment's stderr. sh must not be handed that spelling — '2>NUL'
        # there creates a file called NUL — so it gets the lifted text and the
        # redirection is applied below.
        exec_cmd = (step.shell_text or step.text) if os.name == "nt" else step.text
        if os.name == "nt":
            exec_cmd = _pin_windows_tools(exec_cmd, segments)
        cmd_base = segments[0][0].lower()
        if cmd_base in _UNIX_TO_WIN:
            if not shutil.which(cmd_base):
                win_cmd = _UNIX_TO_WIN[cmd_base]
                logger.info(
                    "Mapping Unix command '%s' -> Windows '%s'", cmd_base, win_cmd
                )
                exec_cmd = win_cmd + exec_cmd[len(cmd_base) :]
        if os.name == "nt":
            exec_cmd, listed_only = _pin_listed_programs(exec_cmd, cwd)
            if bypass and "\n" in exec_cmd:
                try:
                    # Without the stderr redirection, which is applied below.
                    lifted, direct = _cmd_lines(step.text)
                except ValueError:
                    lifted = ""
                try:
                    exec_cmd, direct = (
                        (lifted, True) if direct else _cmd_lines(exec_cmd)
                    )
                except ValueError as exc:
                    raise _UnrunnableLines(str(exc)) from exc

    if len(segments) > 1 and not use_shell:
        return _run_pipeline(
            segments,
            step.stderr_modes,
            step.envs,
            cwd,
            timeout,
            waiter,
            not bypass,
            absolute_path_only,
        )

    # cmd.exe was handed the redirection in its string; sh was not, and a
    # pipeline it owns routes per-segment stderr this process cannot reach.
    shell_owns_redirection = (
        use_shell and not direct and (os.name == "nt" or len(segments) > 1)
    )
    mode = (
        "" if shell_owns_redirection or not step.stderr_modes else step.stderr_modes[0]
    )

    # encoding/errors are explicit, and load-bearing. Bare ``text=True``
    # decodes with the locale codec — cp1252 on a default Windows box — and
    # subprocess does that decode inside its pipe reader THREAD. A byte that
    # codec cannot map raises UnicodeDecodeError in that thread, which dies,
    # and subprocess.run then returns returncode 0 with EMPTY stdout. The
    # command succeeded and its output was silently discarded.
    #
    # That is not an edge case: `gh issue list` on amd/gaia returns an issue
    # title containing "⚠️", so GitHub triage got back nothing and the model
    # reported an empty backlog it had never actually read. Any tool emitting
    # UTF-8 (git, gh, npm, docker) hits it. errors="replace" keeps a stray
    # undecodable byte from costing the whole output.
    #
    # Popen rather than subprocess.run for two reasons: run() blocks for the
    # whole deadline, so a Stop during a 30-minute build would be honoured 30
    # minutes late; and on expiry it kills only the process it launched, then
    # re-enters communicate() with NO timeout, so a surviving grandchild holding
    # the pipes hangs the call for as long as it lives. terminate_process_tree
    # below kills the whole tree first, so the deadline means what it says.
    popen_args: Any = exec_cmd
    launch_env = _segment_env(
        step.envs[0] if step.envs else {}, not bypass, absolute_path_only
    )
    if any(_is_unasked_git_read_segment(seg) for seg in segments):
        _disable_git_hooks(launch_env)
    launch: Dict[str, Any] = {
        "env": launch_env,
        "shell": use_shell and not direct,
    }
    if use_shell and os.name == "nt" and not direct:
        if listed_only:
            # cmd.exe then looks a bare name up on PATH only, never in cwd.
            launch["env"]["NoDefaultCurrentDirectoryInExePath"] = "1"
        popen_args, cmd_launch = _cmd_exe_launch(exec_cmd, launch["env"])
        launch.update(cmd_launch, shell=False)
    # A terminal can't drop or split stderr, and a direct start has no cmd.exe
    # line to hand over, so those steps stay here.
    if terminal is not None and not mode and not direct:
        if not use_shell:
            program, program_args = exec_cmd[0], list(exec_cmd[1:])
            # GAIA desktop would look a relative name up from its own folder and PATH.
            program = _terminal_program(program, cwd, launch["env"])
        elif os.name == "nt":
            program, program_args = _cmd_exe_command()
        else:
            program, program_args = "/bin/sh", ["-c", exec_cmd]
        outcome = terminal(
            _terminal_spec(
                program,
                program_args,
                launch["env"],
                cwd,
                step.text,
                absolute_path_only=absolute_path_only,
                own_env=step.envs[0] if step.envs else {},
            ),
            timeout,
            terminal_background,
        )
        if outcome.running:
            raise _CommandStillRunning(outcome.output, outcome.last_line)
        if outcome.timed_out:
            raise subprocess.TimeoutExpired(step.text, timeout, output=outcome.output)
        if outcome.stopped:
            raise _CommandCancelled(outcome.output)
        return subprocess.CompletedProcess(
            args=exec_cmd,
            returncode=outcome.exit_code,
            stdout=outcome.output,
            stderr="",
        )
    process = subprocess.Popen(  # pylint: disable=consider-using-with
        popen_args,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=_captured_stderr(mode, subprocess.PIPE),
        # stdin is DEVNULL, never inherited. Capturing redirects
        # stdout/stderr but leaves stdin alone, and this process's stdin is the
        # agent transport's pipe — held open by the TUI and never written to. A
        # child that reads it (directly, or by probing whether it is
        # interactive) blocks forever on input that cannot arrive, because
        # there is no human on that pipe.
        #
        # The hang was not theoretical: `gh` spawned from the agent never
        # exited, while the identical command took 0.07s from a shell. Worse,
        # subprocess.run's own timeout does not save it — on expiry it kills
        # the cmd.exe it launched, then calls communicate() again with NO
        # timeout, which waits on pipes the surviving grandchild still holds.
        # That is the 180s tool timeout and the orphaned gh.exe left behind by
        # every attempt.
        #
        # DEVNULL gives an immediate EOF, which is the honest answer here: an
        # agent's shell command is non-interactive by construction.
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        # POSIX: its own session, so the kill reaches every descendant — and
        # never the agent's own process group. Windows gets that reach from
        # taskkill /T instead.
        start_new_session=os.name != "nt",
        **launch,  # nosec B602 - shell only for a whitelist-validated step, which needs cmd.exe built-ins/pipes
    )
    try:
        stdout, stderr, cancelled = (waiter or _wait_plain)(process, timeout)
    except subprocess.TimeoutExpired as exc:
        stdout, stderr = terminate_process_tree(process)
        raise subprocess.TimeoutExpired(
            exc.cmd, timeout, output=stdout, stderr=stderr
        ) from exc
    except BaseException:
        # Ctrl-C, or anything the waiter itself threw: the child must not
        # outlive the call that started it.
        terminate_process_tree(process)
        raise
    if cancelled:
        raise _CommandCancelled(_as_text(stdout), _as_text(stderr))
    return subprocess.CompletedProcess(
        args=exec_cmd,
        returncode=process.returncode,
        stdout=stdout,
        stderr=stderr,
    )


#: Changed files a timeout hint names before it says "and N more".
_HINT_MAX_FILES = 8


def _relative_to(path: str, cwd: str) -> str:
    """*path* relative to *cwd* when it lies under it, else as given."""
    try:
        rel = os.path.relpath(path, cwd)
    except ValueError:  # another drive on Windows
        return path
    return path if rel == os.pardir or rel.startswith(os.pardir + os.sep) else rel


def _as_text(raw: Any) -> str:
    """Partial output from a timeout, whichever way the runner captured it."""
    if not raw:
        return ""
    return raw if isinstance(raw, str) else raw.decode("utf-8", errors="replace")


def _read_all(files: list) -> str:
    """Every stage's captured stderr, in pipeline order."""
    chunks = []
    for handle in files:
        if handle.closed:
            continue
        handle.seek(0)
        chunks.append(handle.read())
    return b"".join(chunks).decode("utf-8", errors="replace")


def line_only_reads(
    command: str, granted: frozenset = frozenset(), windows_reads: bool = False
) -> bool:
    """Return whether *command* is read-only under the ordinary policy.

    Full access changes whether a command may run, not whether it can write.
    Reparse under the normal policy so redirections and other shell-only
    constructs still count as untracked changes. *granted* names the
    skill-granted CLIs to judge as granted, since their confirmable writes
    pass the whitelist. *windows_reads* also counts the ways a Windows
    line reads a file: double-quoted paths, ``type``, ``certutil
    -hashfile`` and one PowerShell read cmdlet (:data:`_POWERSHELL_READ`).
    It says only that the line reads, not that it may run unasked.
    """
    cmd = _pipe_dialect() == "cmd"
    if windows_reads and cmd and _POWERSHELL_READ.fullmatch(command):
        return True
    # Full access hands the raw line to sh, which expands $ and backticks
    # even inside double quotes; the shell-less parse sees only text.
    if _pipe_dialect() == "posix" and ("$" in command or "`" in command):
        return False
    # Braces and globs can expand into a write flag (`find . {-delete,}`):
    # sh does it off Windows, Git's GNU tools do it to their own argv on it.
    if any(char in command for char in "{*?["):
        return False
    # cmd.exe strips quotes and rewrites ^, %VAR% and !VAR! before the
    # program runs, so only a line of plain characters can be judged read-only.
    if cmd and not _CMD_PLAIN_LINE.fullmatch(command):
        # A backslash before a quote escapes it for the program, not for GAIA.
        quoted = windows_reads and '\\"' not in command
        if not (quoted and _CMD_QUOTED_LINE.fullmatch(command)):
            return False
    # A PowerShell body can run any cmdlet inside a subexpression; never a read.
    if "powershell" in command.lower() or "pwsh" in command.lower():
        return False
    steps, parse_error = _parse_line(command, bypass_gates=False)
    if parse_error is not None or not steps:
        return False
    for step in steps:
        if step.is_cd:
            return False
        for segment in step.segments:
            if windows_reads and cmd and segment and _windows_read_segment(segment):
                continue
            if (
                not segment
                or _interpreter_name(segment[0]) == "powershell"
                or ShellToolsMixin._validate_command(
                    segment[0].lower(),
                    segment,
                    shlex.join(segment),
                    granted_binaries=granted,
                )
                is not None
            ):
                return False
    return True


class ShellToolsMixin:
    """
    Mixin providing shell command execution tools with rate limiting.

    Tools provided:
    - run_shell_command: Execute terminal commands with timeout and safety checks
    - wait_for_condition: Poll a command until it succeeds, or hit a deadline

    Rate Limiting:
    - Max 10 commands per minute to prevent DOS
    - Max 3 commands per 10 seconds for burst prevention
    - A wait_for_condition call is one command; its probes are not metered again
    - A command over either limit waits for the window (up to
      ``max_rate_limit_wait_seconds``) instead of being refused
    """

    def __init__(self, *args, **kwargs):
        """Initialize shell tools with rate limiting."""
        super().__init__(*args, **kwargs)

        # Rate limiting configuration
        self.shell_command_times = deque(maxlen=100)  # Track last 100 command times
        self.max_commands_per_minute = 10
        self.max_commands_per_10_seconds = 3

        # Created on first use: an agent that never runs a command should not
        # pay for tracking a session it never needed.
        self._shell_session: Optional[ShellSession] = None

    def _session_cwd_guard(self) -> Callable[[str], bool]:
        """The predicate the session asks before checkpointing a ``cd``.

        Without it, persistence would be a way around the path policy: ``cd`` to
        a forbidden directory, then read a file by bare name, and the per-argument
        check never sees a path to reject. Reuses ``_path_allowed`` -- the same
        check ``working_directory`` and every step's own path already go
        through, so a directory the session remembers and one a fresh call
        would accept can never disagree. Full access remembers any directory.
        """
        return lambda path: self.full_access_active() or self._path_allowed(path)

    def _session_start_cwd(self) -> Optional[str]:
        """Return a permitted chat workspace, or let the session use cwd."""
        workspace = _workspace_default(self)
        if workspace and self._path_allowed(workspace, prompt_user=False):
            return workspace
        return None

    @property
    def shell_session(self) -> ShellSession:
        """This agent's shell session, created on first use."""
        session = getattr(self, "_shell_session", None)
        if session is None or session.closed:
            session = ShellSession(
                start_cwd=self._session_start_cwd(),
                cwd_guard=self._session_cwd_guard(),
            )
            self._shell_session = session
        return session

    def reset_shell_session(self) -> ShellSession:
        """Replace the session with a clean one and return it."""
        previous = getattr(self, "_shell_session", None)
        self._shell_session = ShellSession(
            start_cwd=self._session_start_cwd(),
            cwd_guard=self._session_cwd_guard(),
        )
        if previous is not None:
            previous.close()
        return self._shell_session

    def _validate_shell_command(self, command: str) -> tuple:
        """Every refusal ``command`` earns on its text alone, plus its steps.

        Each refusal is stamped ``executed: False`` — nothing here has launched
        anything, and downstream cannot tell a refused command from a failed one
        by the shape of the error alone (#3677).
        """
        error, steps = self._shell_command_refusal(command)
        if error is not None:
            error = {**_not_approvable(error), **NOT_EXECUTED}
        return error, steps

    def _shell_command_refusal(self, command: str) -> tuple:
        """Every refusal ``command`` earns on its text alone, plus its steps.

        Pure and side-effect free, so it can run twice: once as a pre-flight
        before the confirmation prompt, once on the real execution path. Sharing
        one implementation is what keeps those two from ever disagreeing.

        A chained line takes its strictest segment's tier: one REFUSE-tier
        segment anywhere means no part of it runs, and one CONFIRM_ONCE segment
        makes the whole line a one-time approval of the exact text.

        Returns:
            ``(error, steps)`` — ``error`` is None when nothing here refuses
            the command. Refusals that need runtime context (rate limit, working
            directory, path traversal) stay with the caller, so a command this
            clears may still be refused later; one it rejects never runs.
        """
        if self.full_access_active():
            return self._full_access_verdict(command)
        steps, error = _parse_line(command)
        once_note = ""
        if error is not None:
            if not error.get("shell_operators"):
                # A shape the runner cannot execute is never approvable.
                return {"tier": TIER_REFUSE, **error}, []
            # Shell operators: the line can only run as the shell reads it.
            # Read it the way full access does, so every command on it is
            # still checked for what may never run.
            steps, reread_error = _parse_line(command, bypass_gates=True)
            if reread_error is not None:
                return {"tier": TIER_REFUSE, **reread_error}, []
            error = {
                key: value for key, value in error.items() if key != "shell_operators"
            }
            once_note = NOTE_UNINSPECTABLE
        elif _groups_steps(steps):
            # Only a line approved once goes to the shell whole; this one won't.
            return {"tier": TIER_REFUSE, **_GROUPING_REFUSAL}, []

        granted = shell_granted_binaries(self)

        # A granted CLI is handed argv, never a shell, so a redirect would reach
        # it as a literal argument. Refuse instead of answering wrongly.
        segments = [seg for step in steps for seg in step.segments]
        if (
            not once_note
            and _is_lone_granted_segment(segments, granted)
            and _redirects(steps[0].text)
        ):
            return (
                {
                    "status": "error",
                    "error": (
                        f"Redirection is not supported for '{segments[0][0]}': a "
                        "skill-granted CLI receives its arguments directly rather "
                        "than through a shell, so '>' would be passed to it as text."
                    ),
                    "has_errors": True,
                    "hint": (
                        "Re-run the command without the redirect and use the output "
                        "it returns, or write that output to a file with the file "
                        "tools."
                    ),
                },
                [],
            )

        # Every segment is judged, and the strictest verdict stands — a
        # confirmable first command must not stand in for a later one.
        worst = _confirm_once(error, once_note) if once_note else None
        for step in steps:
            for segment in step.segments:
                verdict = self._validate_command(
                    segment[0].lower(),
                    segment,
                    step.text if len(step.segments) == 1 else " ".join(segment),
                    granted_binaries=granted,
                )
                if verdict and (worst is None or _outranks(verdict, worst)):
                    worst = verdict
        if worst is not None and worst.get("tier") == TIER_CONFIRM_ONCE:
            worst = _hard_if_unofferable(worst, command)
        elif worst is not None and worst.get("tier") == TIER_CONFIRM:
            # Any prompt shows the line, so it must read the way it runs.
            unreadable = _unreadable_reason(command)
            if unreadable:
                worst = {
                    **worst,
                    "tier": TIER_REFUSE,
                    "error": (
                        f"Not offered: `{command}` cannot be approved, because "
                        f"{unreadable}."
                    ),
                    "hint": "Retype the command with plain spaces and characters.",
                }
        if (
            worst is not None
            and worst.get(PROGRAM_NOT_FOUND)
            and _final_even_unattended(command)
        ):
            # The line also deletes or hides what it runs: that stays a refusal
            # on record, whatever else on it is not installed.
            worst = {k: v for k, v in worst.items() if k != PROGRAM_NOT_FOUND}
        # Steps travel with the block: a TIER_CONFIRM one still has to run once
        # approved, and it can only run what was parsed.
        return worst, steps

    @staticmethod
    def _full_access_verdict(command: str) -> tuple:
        """``(error, steps)`` under full access: any command that names one runs.

        The only error is a line with nothing on it. Empty steps mean the line
        goes to the shell whole (:func:`_full_access_steps`).
        """
        if not command.strip():
            return (
                {
                    "status": "error",
                    "tier": TIER_REFUSE,
                    "error": "Empty command",
                    "has_errors": True,
                },
                [],
            )
        return None, _full_access_steps(command) or []

    def full_access_active(self) -> bool:
        """Whether this session is running under full access (#3373).

        One source of truth, read live: the session's output handler carries
        ``full_access``, set only by a named opt-in: the sidecar's
        ``PermissionState`` from ``--full-access`` or the TUI's ``/full-access``,
        or ``gaia -p --full-access``. Every gate reads
        this — ``_validate_shell_command``, ``skill_grant_covers_call``, the
        executor — so they cannot hold different opinions about whether a
        command is legal.

        Read live rather than resolved once because full access is toggleable
        mid-session over the control channel; caching it would leave
        `/full-access off` half-applied. Each ``run_shell_command`` reads it
        once and threads
        that value through its own pre-flight and execution, so a toggle landing
        mid-call cannot split the two.

        Answers False for any host that never set it — a plain console, the
        HTTP transport, a library embedding — which is what keeps the shipped
        default byte-identical.
        """
        return bool(getattr(getattr(self, "console", None), "full_access", False))

    def workspace_fence_for(self, tool_args: Dict[str, Any]) -> Tuple[str, ...]:
        """The workspace folders this shell call runs fenced in; () when it doesn't.

        Under workspace access a line that starts inside the workspace runs in
        the OS sandbox without asking, whatever programs, redirections or code
        it holds: the sandbox, not a prompt, keeps its writes in the workspace
        and away from what runs code on its own, and gives it no network. A
        line Ask runs unasked runs as in Ask. A line Ask refuses outright, or
        finds reaching past the chat's folders (an outside path, a system
        install, a private address, a push to a remote), is asked about or
        refused as in Ask, and so is one that needs the network
        (:func:`_network_use`). So is every line when this PC has no sandbox
        (``workspace_sandbox.unavailable_reason``).

        Read by the gate, the prompt and the run alike, so they cannot disagree.
        """
        console = getattr(self, "console", None)
        if getattr(console, "workspace_access", False) is not True:
            return ()
        if self.full_access_active():
            return ()
        command = (tool_args or {}).get("command")
        if not isinstance(command, str) or not command.strip():
            return ()
        if workspace_sandbox.unavailable_reason() is not None:
            return ()
        working_directory = (tool_args or {}).get("working_directory")
        located = self._call_cwd(working_directory)
        roots = workspace_sandbox.usable_roots(
            tuple(getattr(console, "edit_roots", ()) or ())
        )
        if (
            located is None
            or workspace_sandbox.fenced_folder(located[0], roots) is None
        ):
            return ()
        reach: list = []
        error, steps = self._line_verdict(command, working_directory, reach=reach)
        if error is None:
            # A read Ask runs unasked keeps running as in Ask, cd and all.
            if self._read_only_line_runs_unasked(tool_args):
                return ()
        else:
            if reach or error.get("tier") == TIER_REFUSE:
                return ()
            note = str(error.get("risk_note") or "")
            if NOTE_PUSH in note or NOTE_CREDENTIAL in note:
                return ()
        if _network_use(steps):
            # The sandbox has no network: asked as in Ask, not run to fail.
            return ()
        return roots

    def _fenced_cd(self, command: str, cwd: str, roots: Tuple[str, ...]) -> str:
        """Where a fenced line's ``cd`` steps leave the session: a plain ``&&``
        chain moves it to its last ``cd`` inside the workspace, as a step-by-step
        run would; any other line leaves it in *cwd*."""
        steps = _full_access_steps(command) or []
        if not any(step.is_cd for step in steps) or any(
            step.connector not in ("", "&&") for step in steps
        ):
            return cwd
        walk = cwd
        for step in steps:
            if step.is_cd:
                walk, error = self._resolve_cd_target(
                    step.cd_target, walk, any_folder=True
                )
                if error is not None:
                    return cwd
        return walk if workspace_sandbox.fenced_folder(walk, roots) else cwd

    def policy_refusal_for_call(
        self, tool_name: str, tool_args: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """The refusal this call has already earned, before anyone is asked.

        Read by ``Agent._policy_refusal``, which runs *before* the confirmation
        prompt. ``TIER_REFUSE`` always stops here: text a prompt cannot show
        honestly (base64 PowerShell, a pipe the quoting hides), a destructive or
        never-grantable target, or a shape the runner cannot execute at all.

        ``TIER_CONFIRM`` (``git commit``, ``npm test``) and ``TIER_CONFIRM_ONCE``
        (``git push``, ``python -c``, a path outside the project) fall through
        to the prompt. The exception is a run where only a blanket pre-approval
        would answer it; see :meth:`_approval_is_blanket_only`. If a person is
        watching that run (:meth:`_a_person_answers`), the call is put to them.

        Duck-typed rather than an override: ``Agent`` precedes this mixin in
        ``ChatAgent``'s MRO, so a same-named method here would never be reached.
        """
        if tool_name not in (_POLICY_GATED_SHELL_TOOL, _WAIT_TOOL):
            return None
        # Every shell call starts with no approval on record; only this call's
        # own prompt can write one.
        self._approved_once = None
        self._needs_person = None
        self._person_approved = None
        command = (tool_args or {}).get("command")
        if not isinstance(command, str):
            return None
        working_directory = (tool_args or {}).get("working_directory")
        error, steps = self._line_verdict(command, working_directory)
        if error is not None and error.get(PROGRAM_NOT_FOUND):
            # It may have been installed since this process read PATH.
            if program_lookup.refresh_path():
                error, steps = self._line_verdict(command, working_directory)
        elif (
            error is not None
            and error.get(_UNLISTED_PROGRAM)
            # One command only: a `cd` earlier on the line moves where a
            # script would be found, and a pipe has other programs on it.
            and len(steps) == 1
            and len(steps[0].segments) == 1
        ):
            # Nobody is asked to approve a program that is not there.
            missing = self._unlisted_program_missing(error, command, working_directory)
            if missing is not None:
                error = missing
        else:
            # A command that needs no approval still has to find its program,
            # which the user may have installed since this process started.
            located = self._call_cwd(working_directory)
            cwd = located[0] if located else self.shell_session.cwd
            if any(
                segment and _is_missing_program(segment[0], cwd)
                for step in steps
                for segment in step.segments
            ):
                program_lookup.refresh_path()
        if error is None:
            return None
        if tool_name == _WAIT_TOOL and error.get("tier") == TIER_CONFIRM_ONCE:
            # A one-time approval covers one run, never a polling loop.
            error = {
                **error,
                "tier": TIER_REFUSE,
                "error": (
                    f"`{command}` needs a one-time approval, so it can't be "
                    "polled. Run it once with run_shell_command instead."
                ),
            }
        if _reaches_the_prompt(error):
            if not self._approval_is_blanket_only():
                return None
            if tool_name == _POLICY_GATED_SHELL_TOOL and self._a_person_answers():
                # Pre-approval stands, but this call goes to that person.
                self._needs_person = _call_key(
                    command, (tool_args or {}).get("working_directory")
                )
                return None
            error = self._blanket_approval_refusal(error, command)
        logger.info(
            "Refusing %r before the confirmation prompt: %s",
            command,
            error.get("error"),
        )
        return error

    def _unlisted_program_missing(
        self, error: Dict[str, Any], command: str, working_directory: Any
    ) -> Optional[Dict[str, Any]]:
        """The "not installed" block for an unlisted program that is not there.

        None when the program can be found, including one installed since this
        process read ``PATH``: the command then goes to the user as before. So
        does a line that deletes or hides what it runs (``rm -rf x`` on
        Windows): its refusal has to stay on record, or the delete would be
        free to arrive through another tool.
        """
        if _final_even_unattended(command):
            return None
        name = str(error[_UNLISTED_PROGRAM])
        located = self._call_cwd(working_directory)
        cwd = located[0] if located else self.shell_session.cwd
        if not _is_missing_program(name, cwd):
            return None
        if program_lookup.refresh_path() and not _is_missing_program(name, cwd):
            return None
        return {
            **_missing_program(
                name, f"'{name}' is not installed here (not on PATH).", False
            ),
            **NOT_EXECUTED,
        }

    def _approval_is_blanket_only(self) -> bool:
        """True when no prompt a person answers stands behind this call.

        ``GAIA_AUTO_APPROVE_TOOLS`` and ``auto_approve_gated_tools=True`` both
        pre-approve for unattended runs. They were granted when commands outside
        the no-prompt list could not be approved at all, so neither widens what
        such a run executes. Only the console's ``full_access`` (the TUI's
        ``/full-access``, on screen for the whole session, or ``gaia -p
        --full-access``, announced on stderr) runs them unasked.
        """
        console = getattr(self, "console", None)
        if getattr(console, "full_access", False) is True:
            return False
        if console is None:
            return False
        if getattr(console, "auto_approve_gated_tools", False):
            return True
        # Deferred: the console module imports the package root.
        from gaia.agents.base import console as console_mod

        return console_mod.auto_approve_env_enabled()

    def _a_person_answers(self) -> bool:
        """True when a pre-approving run can still put a call to a person.

        A watched host that pre-approves tools but keeps the shell gates on
        (``PermissionState(lifts_shell_gates=False)``), with someone there to
        answer. A command past the gates is asked about there instead of
        refused. ``GAIA_AUTO_APPROVE_TOOLS`` marks an unattended run, so it
        keeps refusing whatever the console says. Never full access, which
        asks nothing.
        """
        console = getattr(self, "console", None)
        if console is None or getattr(console, "full_access", False) is True:
            return False
        if not (
            getattr(console, "asks_past_preapproval", False) is True
            and getattr(console, "answers_confirmations", False) is True
            and getattr(console, "grants_paths", False) is True
            and not getattr(console, "background_mode", False)
        ):
            return False
        # Deferred: the console module imports the package root.
        from gaia.agents.base import console as console_mod

        return not console_mod.auto_approve_env_enabled()

    def _nothing_could_have_confirmed(self) -> bool:
        """True when this call reached execution without anyone approving it.

        The execution-path counterpart of :meth:`_approval_is_blanket_only`: it
        also covers a host with no console, which the pre-flight leaves alone so
        the confirmation gate can deny it itself (#2210). Reaching a direct tool
        call on such a host means that gate was never consulted.
        """
        if getattr(self, "console", None) is None:
            return True
        return self._approval_is_blanket_only()

    def _blanket_approval_refusal(
        self, error: Dict[str, Any], command: str
    ) -> Dict[str, Any]:
        """A confirmable command's block, re-explained for an unasked run.

        Fails closed: nobody can answer the prompt this command needs. When a
        safe route exists the text leads with it and says plainly that nobody
        refused the command; a run with no route falls back to offering
        approval. Which switch made the run unattended goes to the log.
        """
        note = str(error.get("risk_note") or "").rstrip(".")
        needs = f"`{command}` needs your approval" + (f" ({note})" if note else "")
        hard = _hard_target(command)
        final = _final_even_unattended(command)
        route = "" if final else self._unattended_routes(command)
        if hard:
            why = "it reaches a cloud-metadata address or a protected folder"
            plain = (
                f"Not run: `{command}` reaches {hard}, which stays off limits "
                "whatever anyone approves. Tell the user it was not done."
            )
        else:
            if getattr(self, "console", None) is None:
                why = "this run has no console to show the confirmation prompt on"
                paused = "nothing in this run can ask you"
                approve = (
                    "start the request from the GAIA terminal UI or Agent UI "
                    "to approve it there"
                )
            else:
                why = (
                    "this run pre-approves prompts (GAIA_AUTO_APPROVE_TOOLS or "
                    "auto_approve_gated_tools), which does not extend to "
                    "commands outside the no-prompt list"
                )
                paused = (
                    "this run can only approve commands that are safe to run "
                    "unattended"
                )
                approve = (
                    "run the request interactively to approve it, or turn on "
                    "full access"
                )
            if route:
                plain = (
                    f"Not run: {needs}, and {paused}. Nobody said no: this is "
                    f"not a refusal. Finish the task with {route}."
                )
            elif final:
                plain = f"Not run: {needs}, and {paused}. To run it, {approve}."
            else:
                plain = (
                    f"Not run: {needs}, and {paused}. Tell the user the exact "
                    f"command so they can run it themselves, or {approve}."
                )
        logger.info("Refused %r because %s: %s", command, why, error.get("error"))
        # A missing-grant hint assumes a prompt; a one-time line's hint says
        # how to write it so that it needs none, which still holds here.
        once = error.get("tier") == TIER_CONFIRM_ONCE
        dropped = (
            ("examples", _UNLISTED_PROGRAM)
            if once
            else ("hint", "examples", _UNLISTED_PROGRAM)
        )
        unasked = {key: value for key, value in error.items() if key not in dropped}
        if final:
            return {**unasked, "tier": TIER_REFUSE, "error": plain}
        return {
            **unasked,
            "tier": TIER_REFUSE,
            "error": plain,
            UNATTENDED_REFUSAL: True,
        }

    def _unattended_routes(self, command: str) -> str:
        """The safe route this run takes without anyone approving, if any.

        Returned as a phrase for "finish the task with": the file tools for a
        line that changes files, run_python for computation and for reads that
        stay inside the allowed folders, and a no-prompt command. Empty when
        no registered tool can do the job.
        """
        tools = getattr(self, "_tools_registry", None) or {}
        asks = getattr(self, "_tool_requires_confirmation", None)
        nobody = getattr(self, "console", None) is None

        def runs(name: str) -> bool:
            # With no console, a tool that asks can't run either.
            return name in tools and not (nobody and callable(asks) and asks(name))

        if _runs_python_script(command) and runs("execute_python_file"):
            # Small models otherwise fall back to reading the script and
            # working the answer out by hand. Named here, so it must be callable.
            loader = getattr(self, "tool_loader", None)
            if loader is not None:
                loader.admit_tools(["execute_python_file"], tools)
            return (
                "execute_python_file, passing the script's full path as "
                "file_path and the rest of the command as args"
            )
        if _changes_files(command):
            writers = [name for name in ("write_file", "edit_file") if runs(name)]
            if not writers:
                return ""
            return f"{' or '.join(writers)} to create or change files"
        readers = [name for name in ("read_file", "browse_directory") if runs(name)]
        routes = [f"{' or '.join(readers)} to read or list files"] if readers else []
        if runs("run_python") and (
            not _reads_files(command) or self._reads_stay_inside(command)
        ):
            routes.append("run_python to compute")
        shown = "`dir` or `findstr`" if os.name == "nt" else "`ls` or `grep`"
        routes.append(f"a no-prompt command such as {shown}")
        if len(routes) == 1:
            return routes[0]
        return f"{', '.join(routes[:-1])}, or {routes[-1]}"

    def _reads_stay_inside(self, command: str) -> bool:
        """Whether every path *command* reads really lies in the allowed folders.

        Links are followed. A protected or credential path, a host with no
        allowed folders, or a line that won't split counts as outside.
        """
        from gaia.security import protected_directory_of

        validator = getattr(self, "path_validator", None)
        if validator is None and not hasattr(self, "_is_path_allowed"):
            return False
        words = _command_words(command)
        if words is None:
            return False
        cwd = self._live_session_cwd()
        for word in _read_paths(words):
            if is_off_this_pc(word):
                return False
            try:
                real = os.path.realpath(os.path.join(cwd, os.path.expanduser(word)))
                if protected_directory_of(real) or _protected_folder(real):
                    return False
            except (OSError, ValueError) as exc:
                logger.debug("could not resolve %r (%s)", word, type(exc).__name__)
                return False
            if validator is not None and validator.is_read_blocked(real)[0]:
                return False
            if not self._path_allowed(real, prompt_user=False):
                return False
        return True

    def skill_grant_covers_call(
        self, tool_name: str, tool_args: Dict[str, Any]
    ) -> bool:
        """True when an active ``shell:execute:<binary>`` grant covers this call.

        Read by ``Agent._call_is_pre_authorized`` to skip the per-call
        confirmation modal. The grant *is* the consent: the user declared one
        named binary, restricted to a read-only table, in a skill they chose to
        load. Re-asking on every call is not a second safeguard — a triage runs
        five to ten ``gh`` reads, so it is five to ten modals attended and a
        100% failure rate unattended.

        Deliberately narrow. It answers False unless **every** segment of every
        pipeline on the line is a granted binary running a read-only
        subcommand, so ``gh issue list | head`` still prompts even though
        ``head`` is whitelisted: consent was given for ``gh``, not for a
        pipeline. ``gh issue list && gh issue view 1`` is covered — two reads
        of the granted CLI are what the grant is for, chained or not.

        **The ALLOW tier only.** A confirmable write (``gh issue comment``)
        answers False here on purpose: the grant declares which writes MAY be
        offered, and the user still approves each one. This is the single place
        that decides a gh call runs with nobody asked, which is why it uses
        ``validate_invocation`` — the function whose contract is exactly that
        question, and which answers no for CONFIRM as well as REFUSE.

        Duck-typed rather than an override — ``Agent`` precedes this mixin in
        ``ChatAgent``'s MRO, so a same-named method here would never be reached.
        """
        if tool_name != _POLICY_GATED_SHELL_TOOL:
            # Only the tool that actually runs _validate_command may be exempt;
            # anything else would skip the modal without enforcing the policy.
            return False

        bypass = self.full_access_active()
        if bypass:
            # Every gated tool is pre-approved under full access; saying so here
            # keeps this answer aligned with the console's, rather than leaving
            # two predicates to disagree about whether the call was consented to.
            return True

        if self.workspace_fence_for(tool_args or {}):
            logger.info(
                "Workspace access: %r runs in the sandbox unasked",
                (tool_args or {}).get("command"),
            )
            return True

        if self._read_only_line_runs_unasked(tool_args or {}):
            return True

        granted = shell_granted_binaries(self)
        if not granted:
            return False

        command = (tool_args or {}).get("command")
        if not isinstance(command, str):
            return False

        # The same parse as the refusal path, or the two tiers disagree about
        # what a segment is.
        steps, error = _parse_line(command)
        if error is not None or not steps:
            return False
        # A pipe runs through cmd.exe as one string, which expands %VAR% into
        # what nobody approved; a lone command runs as argv and cannot.
        if _pipe_dialect() == "cmd" and any(len(st.segments) > 1 for st in steps):
            return False
        # cmd.exe reads ^ and % where GAIA's quote model does not.
        if _pipe_dialect() == "cmd" and any(char in command for char in "^%"):
            return False

        from gaia.skills.binaries import (
            BINARY_POLICIES,
            normalize_binary,
            policy_argv,
            validate_invocation,
        )

        # gh and gaia reads never need PYTHONPATH, a proxy, a CA file or a
        # config folder, and each changes what they run or where (and to whom)
        # their request goes. A skill's own CLI, like pytest, may take one.
        skill_granted = skill_granted_binaries(self) - READS_WITHOUT_A_SKILL
        for step in steps:
            for raw, env in zip(step.segments, step.envs or ()):
                if env and normalize_binary(raw[0]) not in skill_granted:
                    return False

        for segment in map(policy_argv, (s for step in steps for s in step.segments)):
            binary = normalize_binary(segment[0])
            if binary not in granted:
                return False
            policy = BINARY_POLICIES.get(binary)
            if policy is None or validate_invocation(policy, segment) is not None:
                return False

        # A grant covers its reads where they are allowed to run; a path past
        # the allowed folders is asked about, whoever holds a grant.
        verdict, _ = self._line_verdict(
            command, (tool_args or {}).get("working_directory")
        )
        if verdict is not None:
            return False

        logger.info(
            "Skipping the confirmation prompt for '%s': %r is covered by an active "
            "skill grant (read-only %s).",
            tool_name,
            command,
            ", ".join(sorted(granted)),
        )
        return True

    def confirmation_args_for_call(
        self, tool_name: str, tool_args: Dict[str, Any]
    ) -> Dict[str, Any]:
        """The arguments the confirmation prompt shows for this call.

        A shell call with no ``working_directory`` runs where the session's last
        ``cd`` left it, which the arguments alone do not say. When that is not
        the folder the session was opened in, the prompt is told, so nobody
        approves a ``git commit`` believing it lands in a different repository.
        Display only — the call itself still runs with its own arguments.

        A call GAIA's checks would otherwise refuse (``TIER_CONFIRM_ONCE``)
        always names its folder and carries ``RISK_NOTE_ARG``: the prompt shows
        the line verbatim with that note, and offers no "always".

        A call the pre-flight left for a person (:meth:`_a_person_answers`)
        carries ``NEEDS_PERSON_ARG``, so pre-approval does not answer it.

        Duck-typed, like :meth:`skill_grant_covers_call`. Another tool's call
        goes on up the MRO, so a later mixin can add its own fields.
        """
        if tool_name != _POLICY_GATED_SHELL_TOOL:
            parent = getattr(super(), "confirmation_args_for_call", None)
            return parent(tool_name, tool_args) if callable(parent) else tool_args
        shown = self._shown_args(tool_name, tool_args)
        if (
            tool_name == _POLICY_GATED_SHELL_TOOL
            and isinstance(tool_args, dict)
            and getattr(self, "_needs_person", None)
            == _call_key(tool_args.get("command"), tool_args.get("working_directory"))
        ):
            return {**shown, NEEDS_PERSON_ARG: True}
        return shown

    def _shown_args(self, tool_name: str, tool_args: Dict[str, Any]) -> Dict[str, Any]:
        """:meth:`confirmation_args_for_call` before any approval marker."""
        if tool_name != _POLICY_GATED_SHELL_TOOL or not isinstance(tool_args, dict):
            return tool_args
        if self.workspace_fence_for(tool_args):
            # Nobody is asked: a risk note here would turn it into a prompt.
            return tool_args
        command = tool_args.get("command")
        if isinstance(command, str):
            verdict, _ = self._line_verdict(command, tool_args.get("working_directory"))
            if verdict is not None and verdict.get("tier") == TIER_CONFIRM_ONCE:
                located = self._call_cwd(tool_args.get("working_directory"))
                return {
                    **tool_args,
                    "working_directory": located[0] if located else "",
                    RISK_NOTE_ARG: verdict["risk_note"],
                }
        if tool_args.get("working_directory"):
            return tool_args
        session = getattr(self, "_shell_session", None)
        if session is None or session.closed:
            return tool_args
        # Resolved on both sides: the session stores a resolved path, so a
        # symlinked start folder must not read as a move.
        here = os.path.normcase(str(Path.cwd().resolve()))
        if os.path.normcase(str(Path(session.cwd).resolve())) == here:
            return tool_args
        return {**tool_args, "working_directory": session.cwd}

    def note_confirmed_call(self, tool_name: str, tool_args: Dict[str, Any]) -> None:
        """Remember the one shell call a person just approved.

        Called by ``Agent._execute_tool`` after an approval. A
        ``TIER_CONFIRM_ONCE`` line runs only against this record, and running
        consumes it — so the approval covers that exact text, once.
        """
        if tool_name != _POLICY_GATED_SHELL_TOOL or not isinstance(tool_args, dict):
            return
        key = _call_key(tool_args.get("command"), tool_args.get("working_directory"))
        self._approved_once = key
        # The marked call reached a person, so its approval was theirs.
        if key == getattr(self, "_needs_person", None):
            self._person_approved = key

    def _take_once_approval(self, command: str, working_directory: Any) -> bool:
        """Consume the approval for exactly this call; False when there is none."""
        approved = getattr(self, "_approved_once", None)
        self._approved_once = None
        return approved == _call_key(command, working_directory)

    def _take_person_approval(self, command: str, working_directory: Any) -> bool:
        """Consume a person's approval of exactly this call; False when there is none."""
        approved = getattr(self, "_person_approved", None)
        self._person_approved = None
        self._needs_person = None
        return approved is not None and approved == _call_key(
            command, working_directory
        )

    def _call_cwd(self, working_directory: Any) -> Optional[Tuple[str, bool]]:
        """``(folder, explicit)`` a call runs in, or None when it names no real one."""
        working_directory = _expand_home(working_directory)
        if working_directory:
            if not isinstance(working_directory, str):
                return None
            if is_off_this_pc(working_directory):
                return None
            working_directory = str(_workspace_target(self, working_directory))
            if not os.path.isdir(working_directory):
                return None
            return working_directory, True
        return self._live_session_cwd(), False

    def _live_session_cwd(self) -> str:
        """The session's folder, repaired if it was deleted since the last call.

        The scratch directory sits in the shared temp folder, where another
        GAIA process or a temp cleaner can remove it; it is re-created in
        place. Any other vanished folder sends the session back to where it
        started, and the next result says so (``_shell_cwd_note``).
        """
        session = self.shell_session
        cwd = session.cwd
        if os.path.isdir(cwd):
            return cwd
        validator = getattr(self, "path_validator", None)
        scratch = getattr(validator, "scratch_dir", None)
        if scratch is not None and os.path.normcase(str(scratch)) == os.path.normcase(
            cwd
        ):
            from gaia.security import ensure_scratch_dir

            try:
                ensure_scratch_dir(Path(cwd))
                return cwd
            except OSError as exc:
                logger.error("Could not re-create scratch dir %s: %s", cwd, exc)
        session.reset()
        logger.warning(
            "Shell session folder %s no longer exists; back to %s", cwd, session.cwd
        )
        self._shell_cwd_note = (
            f"The folder this session was in ({cwd}) no longer exists, so this "
            f"ran in {session.cwd} instead."
        )
        return session.cwd

    def _line_is_read_only(
        self, command: str, honour_grants: bool = True, windows_reads: bool = False
    ) -> bool:
        """:func:`line_only_reads`; *honour_grants* False judges a granted CLI as ungranted."""
        granted = shell_granted_binaries(self) if honour_grants else frozenset()
        return line_only_reads(command, granted, windows_reads)

    def _read_only_line_runs_unasked(self, tool_args: Dict[str, Any]) -> bool:
        """Whether this call only reads, inside the allowed folders, so nobody is asked.

        Asking before ``git log`` or ``ls`` teaches people to click Allow without
        reading. A line qualifies only when every command on it is one of
        :data:`_UNASKED_COMMANDS` with plain options, passes the read-only
        allowlist with nothing to confirm, ``cd`` aside, and the folders it
        reaches pass the same path checks as any run. A line holding anything
        a shell could read differently from GAIA (quotes, ``^``, ``%``, ``$``,
        redirects, globs) still asks, as does one whose program a file in its
        working folder could stand in for, or that names a protected file.
        """
        command = tool_args.get("command")
        if not isinstance(command, str) or not command.strip():
            return False
        rest = self._after_cd_to_where_it_runs(command, tool_args)
        if rest is not None:
            return self._read_only_line_runs_unasked({**tool_args, "command": rest})
        bare = _DISCARDED_STDERR.sub("", command)
        if not _UNASKED_LINE.fullmatch(bare):
            return False
        if re.search(r"[\\/]{2}", bare):
            # A network path; even checking where it leads would contact that host.
            return False
        if os.name != "nt" and "\\" in bare:
            # Off Windows a backslash is an escape, not a folder separator.
            return False
        lowered = bare.lower()
        if "powershell" in lowered or "pwsh" in lowered:
            return False
        if not _absolute_path_entries(os.environ.get("PATH", "")):
            # Nothing PATH holds can be pinned, and none of it can be dropped.
            return False
        steps, parse_error = _parse_line(command, bypass_gates=False)
        if parse_error is not None or not steps:
            return False
        located = self._call_cwd(tool_args.get("working_directory"))
        if located is None:
            return False
        cwd = located[0]
        for step in steps:
            if step.is_cd:
                target = step.segments[0][-1]
                parts = re.split(r"[\\/]", target)
                if len(step.segments[0]) != 2 or any(
                    part.startswith(".") and part != "." for part in parts
                ):
                    return False
                if is_off_this_pc(step.cd_target):
                    return False
                cwd = os.path.join(cwd, _expand_home(step.cd_target) or "")
                continue
            if (
                _pipe_dialect() == "cmd"
                and len(step.segments) > 1
                and not _CMD_PLAIN_LINE.fullmatch(
                    _take_stderr_redirections(step.text)[0]
                )
            ):
                return False
            for segment in step.segments:
                if (
                    not segment
                    or not _segment_runs_unasked(segment)
                    or _git_may_run_repo_programs(segment, cwd)
                    or self._validate_command(
                        segment[0].lower(),
                        segment,
                        shlex.join(segment),
                        granted_binaries=frozenset(),
                    )
                    is not None
                    or _folder_shadows(cwd, segment[0])
                    or not self._reaches_only_allowed(segment, cwd)
                    or self._names_protected_path(segment, cwd)
                ):
                    return False
        error, _ = self._line_verdict(command, tool_args.get("working_directory"))
        return error is None

    def _after_cd_to_where_it_runs(
        self, command: str, tool_args: Dict[str, Any]
    ) -> Optional[str]:
        """The rest of *command* when it opens with a ``cd`` into the folder it
        already runs in, else None.

        Models write ``cd "<session folder>" && git log`` out of habit. The
        ``cd`` changes nothing, but its quotes alone made every such read ask.
        """
        lead = _LEADING_CD.match(command)
        if lead is None:
            return None
        located = self._call_cwd(tool_args.get("working_directory"))
        if located is None:
            return None
        cwd = located[0]
        written = lead.group("quoted") or lead.group("plain")
        if re.search(r"[\\/]{2}", written) or any(
            part.startswith(".") and part != "." for part in re.split(r"[\\/]", written)
        ):
            # A network path (resolving it would contact the host) or a climb.
            return None
        if os.name != "nt" and "\\" in written:
            return None
        target = _expand_home(written) or ""
        here = os.path.normcase(os.path.realpath(cwd))
        there = os.path.normcase(os.path.realpath(os.path.join(cwd, target)))
        return command[lead.end() :] if here == there else None

    def _reaches_only_allowed(self, segment: list, cwd: str) -> bool:
        """Whether the folder *segment* runs in and every path it names really
        lie in the allowed folders. A link inside them can point anywhere, so
        each is followed to where it lands."""
        validator = getattr(self, "path_validator", None)
        if validator is None:
            return False

        def inside(path: str) -> bool:
            real = os.path.realpath(path)
            return bool(validator.is_path_allowed(real, prompt_user=False))

        if not inside(cwd):
            return False
        if (_program_behind(segment[0]) or segment[0]).lower() == "git":
            # A .git file can point at a repository anywhere.
            where, rest = cwd, segment[1:]
            while len(rest) >= 2 and rest[0] == "-C":
                if is_off_this_pc(rest[1]):
                    return False
                where, rest = os.path.join(where, rest[1]), rest[2:]
            dirs = _git_dirs(where)
            if dirs is None or not all(inside(str(d)) for d in dirs):
                return False
        for word in segment[1:]:
            if word.startswith("-"):
                continue
            if is_off_this_pc(word):
                return False
            path = os.path.join(cwd, word)
            if os.path.lexists(path) and not inside(path):
                return False
        return True

    def _names_protected_path(self, segment: list, cwd: str) -> bool:
        """Whether *segment* runs in, or names, a file the file tools refuse to
        read, or any dot-file (``.env.staging``, ``.git-credentials``), whose
        names no list can keep up with."""
        validator = getattr(self, "path_validator", None)
        if validator is None:
            return True
        if validator.is_read_blocked(cwd)[0]:
            return True
        for word in segment[1:]:
            if word.startswith("-"):
                continue
            parts = re.split(r"[\\/]", word)
            if any(part.startswith(".") and part != "." for part in parts):
                return True
            if validator.is_read_blocked(os.path.join(cwd, word))[0]:
                return True
        return False

    def _line_verdict(
        self, command: str, working_directory: Any = None, reach: Optional[list] = None
    ) -> tuple:
        """``(error, steps)`` for this call, path scope included.

        :meth:`_validate_shell_command` judges the text; this also judges the
        folders it reaches, before anyone is asked. A path past the allowed
        folders makes the line ``TIER_CONFIRM_ONCE`` naming that path, so the
        prompt says where it goes and the run does not refuse what was approved.
        A credential folder, or one no approval may grant, is refused outright.

        An install into an environment outside the project (the system Python,
        ``npm -g``) is a one-time approval.

        A server that never exits is refused: this tool waits for the line to
        finish, so it would hang the turn.

        Full access judges none of this: the line runs as asked.

        *reach*, when given, collects what the line reaches past the project:
        each outside path, a system install, each private address.
        """
        if self.full_access_active():
            return self._validate_shell_command(command)
        off_pc = _share_cwd_refusal(working_directory)
        if off_pc is not None:
            return off_pc, []
        human_only = _human_only_command(command)
        if human_only:
            logger.warning("Refusing %r: %s is the user's to run", command, human_only)
            return _human_only_refusal(command, human_only), []
        server = self._server_refusal(command, working_directory)
        if server is not None:
            return server, []
        error, steps = self._validate_shell_command(command)
        if error is None or _reaches_the_prompt(error):
            install = self._system_install_block(steps, working_directory)
            if install is not None:
                if reach is not None:
                    reach.append(str(install["risk_note"]))
                error = _hard_if_unofferable(
                    {
                        **_confirm_once(
                            {**(error or {}), **install}, install["risk_note"]
                        ),
                        **NOT_EXECUTED,
                    },
                    command,
                )
        if error is not None and not _reaches_the_prompt(error):
            return error, steps
        located = self._call_cwd(working_directory)
        if located is None:
            return error, steps
        cwd, explicit = located
        outside: list = []
        refusal = None
        if explicit and not self._path_allowed(cwd, prompt_user=False):
            refusal = self._outside_scope(
                cwd,
                {
                    "status": "error",
                    "error": f"Access denied: {cwd} is not in allowed paths",
                    "has_errors": True,
                },
                outside,
            )
        granted = shell_granted_binaries(self)
        searchable = _search_plan(command, steps) is not None
        walk_cwd = cwd
        for step in steps:
            if refusal is not None:
                break
            step_cwd = walk_cwd
            if step.is_cd:
                walk_cwd, refusal = self._resolve_cd_target(
                    step.cd_target, walk_cwd, outside
                )
                if refusal is not None:
                    break
            refusal = self._path_traversal_refusal(
                step, step_cwd, granted, outside, searchable, line=command
            ) or self._git_path_refusal(step.segments, step_cwd, outside)
        if refusal is not None:
            return {"tier": TIER_REFUSE, **refusal, **NOT_EXECUTED}, steps
        if reach is not None:
            reach.extend(outside)
        if outside and error is not None and error.get("tier") == TIER_CONFIRM_ONCE:
            # A prompt already asked for another reason still names the outside paths.
            unnamed = [path for path in outside if path not in error["risk_note"]]
            if unnamed:
                note = outside_note(", ".join(unnamed))
                error = {**error, "risk_note": f"{error['risk_note']} {note}"}
        elif outside:
            block = error or {
                "status": "error",
                "error": "This command reaches files outside the allowed folders.",
                "has_errors": True,
            }
            error = _hard_if_unofferable(
                {
                    **_confirm_once(block, outside_note(", ".join(outside))),
                    **NOT_EXECUTED,
                },
                command,
            )
        if error is None:
            error = self._git_repo_program_block(steps, cwd)
        # A line that already asks names every such address; one that wouldn't
        # asks only when a program on it can connect.
        private = _private_hosts(command, steps, whole_line=error is not None)
        if private:
            if reach is not None:
                reach.extend(host for host, _where in private)
            note = private_fetch_note(private)
            if error is not None and error.get("tier") == TIER_CONFIRM_ONCE:
                error = {**error, "risk_note": f"{error['risk_note']} {note}"}
            else:
                block = error or {
                    "status": "error",
                    "error": "This command reaches a local or private network address.",
                    "has_errors": True,
                }
                error = {**_confirm_once(block, note), **NOT_EXECUTED}
        if error is None or error.get("tier") != TIER_CONFIRM_ONCE:
            return error, steps
        # A one-time line runs as raw shell text, which no grant exempts from
        # the folders no approval may open.
        unscanned: list = []
        for step in steps:
            refusal = self._path_traversal_refusal(
                step, cwd, frozenset(), unscanned, searchable=False, line=command
            )
            if refusal is not None:
                return {"tier": TIER_REFUSE, **refusal, **NOT_EXECUTED}, steps
        return error, steps

    @staticmethod
    def _git_repo_program_block(steps: list, cwd: str) -> Optional[Dict[str, Any]]:
        """The prompt for a git call in a repo whose own config names a program.

        A skill grant or a blanket pre-approval would otherwise run ``git
        status`` there unasked, and the repo's ``core.fsmonitor`` or
        ``diff.external`` with it.
        """
        walk_cwd = cwd
        for step in steps:
            if step.is_cd:
                walk_cwd = os.path.join(walk_cwd, _expand_home(step.cd_target) or "")
                continue
            for segment in step.segments:
                if _git_reads_repo_programs(segment, walk_cwd):
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "tier": TIER_CONFIRM,
                        "error": (
                            "This repository's own git config names a program "
                            "git may run, so git here needs the user's approval."
                        ),
                        "has_errors": True,
                        "hint": (
                            "It runs once the user approves it at the prompt. "
                            "If they decline, do not run it another way."
                        ),
                    }
        return None

    def _server_refusal(
        self, command: str, working_directory: Any
    ) -> Optional[Dict[str, Any]]:
        """The refusal for a line that starts a never-ending server, or None."""
        from gaia.browser.dev_servers import (
            dev_server_offered,
            server_in_command,
            server_refusal,
        )

        server = server_in_command(command)
        if server is None:
            return None
        # Read-only: repairing the session folder waits until the call runs.
        located = self._call_cwd(working_directory) if working_directory else None
        cwd = located[0] if located else self.shell_session.cwd
        folder = os.path.normpath(
            os.path.join(cwd, os.path.expanduser(server.folder or "."))
        )
        return {
            **NOT_EXECUTED,
            "status": "error",
            "tier": TIER_REFUSE,
            "error": server_refusal(server.what, folder, dev_server_offered(self)),
            "has_errors": True,
        }

    def _system_install_block(
        self, steps: list, working_directory: Any
    ) -> Optional[Dict[str, Any]]:
        """The block for a step that installs outside the project, or None.

        Each step is judged in the folder it runs in, so ``cd app &&
        .venv/bin/python -m pip install x`` finds the project's own venv.
        """
        # Read-only: repairing the session folder waits until the call runs.
        located = self._call_cwd(working_directory) if working_directory else None
        cwd = located[0] if located else self.shell_session.cwd
        for step in steps:
            if step.is_cd:
                if is_off_this_pc(step.cd_target):
                    return None  # the cd is refused, and nothing after it runs
                cwd = os.path.normpath(
                    os.path.join(cwd, os.path.expanduser(step.cd_target))
                )
                continue
            for segment in step.segments:
                target = system_install_target(segment, cwd)
                if target is None:
                    continue
                return {
                    "status": "error",
                    "error": (
                        f"`{' '.join(segment)}` installs packages into {target}, "
                        "not into this project."
                    ),
                    "has_errors": True,
                    "hint": install_refusal_hint(target),
                    "risk_note": (
                        f"Changes {target}, which other programs on this "
                        "computer share."
                    ),
                    "system_install": True,
                }
        return None

    #: Slice length for the pacing wait. Short enough that a Stop lands
    #: promptly, long enough not to spin.
    _PACE_POLL_SECONDS = 0.25

    def _pace_rate_limit(self) -> tuple:
        """Wait out the rate limit rather than refuse, up to a cap.

        A refusal only makes the model send the same command again after the
        same wait, at the cost of a step. Returns ``(allowed, reason,
        wait_time, waited)``; a wait past ``max_rate_limit_wait_seconds`` is
        still refused.
        """
        cap = getattr(self, "max_rate_limit_wait_seconds", 60.0)
        waited = 0.0
        while True:
            allowed, reason, wait_time = self._check_rate_limit()
            if allowed or waited + wait_time > cap:
                return allowed, reason, wait_time, waited
            # Sliced, not one long sleep: this runs inside _call_tool_bounded's
            # window, so a wait that ignored the flag would keep the worker
            # alive past a Stop and past its own timeout.
            remaining = wait_time
            while remaining > 0:
                if tool_cancelled():
                    return False, "Rate limit wait cancelled", remaining, waited
                slice_s = min(self._PACE_POLL_SECONDS, remaining)
                time.sleep(slice_s)
                remaining -= slice_s
                waited += slice_s

    def _withheld_cwd_error(self, cwd: str) -> Optional[Dict[str, Any]]:
        """The refusal for running in a folder the user removed, or None."""
        validator = getattr(self, "path_validator", None)
        withheld_root = getattr(validator, "withheld_root", None)
        if not callable(withheld_root) or withheld_root(cwd) is None:
            return None
        return {
            **NOT_EXECUTED,
            "status": "error",
            "error": validator.access_denied_message(cwd)
            + " Pass a working_directory in a folder this chat can still use.",
            "has_errors": True,
        }

    def _snapshot_shell_deletes(self, steps: list, step_cwds: list) -> bool:
        """Copy each file a plain delete on this line names, for the turn's undo.

        Returns True only when that accounts for everything the line can
        change: every step is a ``cd`` or a delete whose operands are all
        regular files inside the allowed paths, each one copied. Anything else
        keeps the line as untracked shell work, though the files it did copy
        still show as deleted.
        """
        covered = True
        for step, step_cwd in zip(steps, step_cwds):
            if step.is_cd:
                continue
            argv = (
                split_exact(step.text)
                if len(step.segments) == 1 and not any(step.envs or ())
                else None
            )
            operands = delete_operands(argv) if argv else None
            if operands is None:
                covered = False
                continue
            for operand in operands:
                path = os.path.join(step_cwd, operand)
                if not self._restorable_delete_target(path):
                    covered = False
                    continue
                before_change(path, "run_shell_command")
        return covered

    def _restorable_delete_target(self, path: str) -> bool:
        """Whether *path* is a file a shell delete can be undone for."""
        if os.path.islink(path) or not os.path.isfile(path):
            return False
        if os.path.getsize(path) > MAX_SHELL_DELETE_COPY_BYTES:
            return False
        try:
            if _protected_folder(path):
                return False
        except UncheckablePathError:
            return False
        return self._path_allowed(path, prompt_user=False)

    def _path_allowed(self, path: str, prompt_user: bool = True) -> bool:
        """Whether *path* is inside this agent's allowed paths.

        A host with neither validator is unconstrained, which is what a bare
        mixin and every pre-validator agent already were. *prompt_user* False
        only reads the scope; the pre-flight must not raise a second prompt.
        """
        if hasattr(self, "path_validator"):
            if prompt_user:
                return bool(self.path_validator.is_path_allowed(path))
            return bool(self.path_validator.is_path_allowed(path, prompt_user=False))
        if hasattr(self, "_is_path_allowed"):
            return bool(self._is_path_allowed(path))
        return True

    def _outside_scope(
        self, path: str, refusal: Dict[str, Any], outside: Optional[list]
    ) -> Optional[Dict[str, Any]]:
        """Note *path* as one the user may approve, or keep *refusal* when none may.

        With *outside* None (the execution path) the refusal stands, as before.
        """
        if outside is None:
            return refusal
        refusal_reason = getattr(
            getattr(self, "path_validator", None), "grant_refusal_reason", None
        )
        reason = refusal_reason(path) if callable(refusal_reason) else ""
        if reason:
            scratch = getattr(self.path_validator, "scratch_hint", None)
            return {
                **refusal,
                "tier": TIER_REFUSE,
                "error": (
                    f"{refusal['error']}. No approval can grant it: {reason}."
                    f"{scratch(path) if callable(scratch) else ''}"
                ),
            }
        if path not in outside:
            outside.append(path)
        return None

    def _resolve_cd_target(
        self,
        target: str,
        cwd: str,
        outside: Optional[list] = None,
        any_folder: bool = False,
    ) -> tuple:
        """``(directory, None)`` for ``cd <target>``, or ``(cwd, refusal)``.

        Held to the same bar as ``working_directory``: it is the same thing,
        chosen mid-line instead of up front. With *outside*, a directory past
        the allowed paths is collected for the prompt instead of refused.
        *any_folder* skips the allowed-paths check: full access.
        """
        try:
            resolved = canonical_path(
                join_under(cwd, _expand_home(target)), for_comparison=True
            )
        except UncheckablePathError as exc:
            return cwd, {
                **NOT_EXECUTED,
                "status": "error",
                "tier": TIER_REFUSE,
                "error": f"Access denied: cd {exc}",
                "has_errors": True,
            }
        except (OSError, ValueError) as exc:
            return cwd, {
                **NOT_EXECUTED,
                "status": "error",
                "error": f"cd {target}: could not resolve the directory ({exc})",
                "has_errors": True,
            }
        if not os.path.isdir(resolved):
            return cwd, {
                **NOT_EXECUTED,
                "status": "error",
                "error": f"Directory not found: {target}",
                "has_errors": True,
                "hint": f"Nothing on this line ran. '{target}' is relative to {cwd}.",
            }
        if any_folder:
            # A folder the user removed from the chat stays their own no.
            withheld = self._withheld_cwd_error(resolved)
            if withheld is not None:
                return cwd, withheld
        elif not self._path_allowed(resolved, prompt_user=outside is None):
            refusal = self._outside_scope(
                resolved,
                {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": f"Access denied: {resolved} is not in allowed paths",
                    "has_errors": True,
                },
                outside,
            )
            if refusal is not None:
                return cwd, refusal
        return resolved, None

    def _path_traversal_refusal(
        self,
        step: _Step,
        cwd: str,
        granted: frozenset,
        outside: Optional[list] = None,
        searchable: Optional[bool] = None,
        line: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Refuse an argument that resolves outside the allowed paths.

        This prevents "cat ../secret.txt" even if "cat" is allowed, and
        ``bash -c "cat ../secret.txt"`` too: an interpreter's inline script is
        checked word by word, never as one path. Exempt per
        SEGMENT, never per line: a granted CLI's operands are remote ids, but
        'gh … | cat ../secret' must still be checked. And only for a CLI whose
        operands really are remote — a granted 'git'/'python' still gets
        scanned.

        A credential folder (``security.SECRET_DIRECTORIES``) is refused even
        inside the allowed paths, and so is reading a credential file
        (``PathValidator.is_read_blocked``): a reader, copy source, upload or ``<``
        given it or a link to it, or a wildcard over the folder it sits in.
        A line that is one grep, rg or git grep runs as argv with credential
        files excluded (:func:`_search_plan`); *searchable* says this step is
        that line, and when None it is judged as if it were the whole line.
        Any other recursive search is refused when the tree it searches holds
        one, and so is a ``git grep`` of a credential file's blob. ``rm``,
        ``mv``, ``git add``, a copy's destination, an ``openssl -out`` file, a
        search pattern and ``sed -i`` still run.

        An environment assignment's value is held to the same rule on EVERY
        segment, granted or not — it is never a remote id, and a value like
        ``PYTHONPATH`` decides which code the command imports.

        When the whole *line* only reads, an image GAIA generated
        (``PathValidator.is_generated_image``) may be named although GAIA's
        state folder is otherwise out of reach.
        """
        if not hasattr(self, "path_validator"):
            return None
        media_reads = line is not None and self._line_is_read_only(
            line, honour_grants=False, windows_reads=True
        )

        from gaia.skills.binaries import policy_argv

        segments = step.segments
        scanned = [
            seg
            for seg in segments
            if not _skips_path_scan(policy_argv(seg)[0], granted)
        ]
        candidates = [operand for seg in scanned for operand in _path_operands(seg)]
        candidates += [
            (f"'{name}='", entry)
            for env in step.envs or ()
            for name, value in env.items()
            for entry in value.split(os.pathsep)
            if entry
        ]
        for label, arg in candidates:
            for candidate_path in _flag_path_values(arg):
                refusal = self._path_candidate_refusal(
                    label, arg, candidate_path, cwd, outside, media_reads
                )
                if refusal:
                    return refusal
        if searchable is None:
            searchable = _search_plan(step.text, [step]) is not None
        for seg in segments:
            if not any(seg is kept for kept in scanned):
                continue
            argv = policy_argv(seg)
            read = _credential_read(argv, cwd)
            if read is not None:
                return _credential_refusal("Argument", read[0], read[1])
            upload = _share_upload(argv)
            if upload is not None:
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "tier": TIER_REFUSE,
                    "error": (
                        f"Access denied: this command would send '{upload}', a file "
                        "on a network share, which this chat may not read. No "
                        "approval can grant it."
                    ),
                    "has_errors": True,
                    "hint": "Ask the user to copy the file to a folder on this PC.",
                }
            for words in _command_word_lists(argv):
                for command, _ in _split_commands(words):
                    blob = _git_object_reads(command)[0]
                    if blob is not None:
                        return _credential_refusal("Argument", blob, blob)
            found = _bulk_read_credential(argv, cwd, searchable)
            if found is None:
                continue
            path, kind = found
            if kind == _BULK_READ:
                return _credential_refusal("Command", " ".join(argv), path)
            return _search_refusal(" ".join(argv), path, kind)
        for segment in segments:
            refusal = self._inline_code_refusal(segment, cwd, media_reads)
            if refusal:
                return refusal
        return None

    def _inline_code_refusal(
        self, segment: list, cwd: str, reads_only: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Refuse code handed to an interpreter that names a protected path.

        The word-by-word check above sees literal paths; this also reads the
        names a script builds (``os.path.join(home, '.ssh')``, ``$HOME``), the
        same screen ``run_python`` gets. *reads_only* says the whole line only
        reads, so the protections against writing do not apply.
        """
        from gaia.agents.base.code_path_screen import (
            beyond_credential_files,
            code_refusal,
            protected_paths_in_code,
        )

        program = _interpreter_name(segment[0])
        for index, dialect in _inline_script_positions(segment).items():
            dialect = dialect.rstrip(_MAYBE)
            if dialect in (_SWITCH, _ENV_SPLIT, _ENV_SPLIT_ATTACHED):
                continue
            body = segment[index]
            if dialect == _PS_ENCODED:
                body = " ".join(_script_words(body, dialect))
            elif dialect == _CMD_ATTACHED:
                body = body[2:]
            mentions = protected_paths_in_code(
                body,
                python=program == "python",
                cwd=cwd,
                validator=getattr(self, "path_validator", None),
                may_write=not reads_only,
            )
            mentions = beyond_credential_files(mentions)
            if mentions:
                return {
                    **code_refusal(f"the {program} script", mentions),
                    "tier": TIER_REFUSE,
                }
        return None

    def _path_candidate_refusal(
        self,
        label: str,
        arg: str,
        candidate_path: str,
        cwd: str,
        outside: Optional[list] = None,
        media_reads: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Refuse *candidate_path* (read from *arg*) when it leaves the allowed paths."""
        # A lone '/x' is a Windows switch there (/i, /format:list), not a path.
        if os.name == "nt" and candidate_path.startswith("/"):
            if "/" not in candidate_path[1:]:
                return None
        # cmd.exe drops an unquoted '^' that shlex keeps; check its reading too.
        if _pipe_dialect() == "cmd" and "^" in candidate_path:
            refusal = self._path_candidate_refusal(
                label,
                arg,
                re.sub(r"\^(.?)", r"\1", candidate_path),
                cwd,
                outside,
                media_reads,
            )
            if refusal:
                return refusal
        # A shell or script may expand '~' and '$HOME'; check both readings.
        expanded = os.path.expandvars(os.path.expanduser(candidate_path))
        looks_like_path = (
            os.sep in candidate_path or "/" in candidate_path or ".." in candidate_path
        )
        # Under GAIA_ALLOWED_PATHS a bare '%USERPROFILE%' or '$HOME' is a path too.
        if not looks_like_path and isinstance(
            getattr(self.path_validator, "env_scope", None), list
        ):
            looks_like_path = expanded != candidate_path and (
                os.sep in expanded or "/" in expanded
            )
        if not looks_like_path:
            return None
        if candidate_path.startswith(("http://", "https://", "git://", "ssh://")):
            return None
        for path in dict.fromkeys((candidate_path, expanded)):
            refusal = self._resolved_path_refusal(
                label, arg, path, cwd, outside, media_reads
            )
            if refusal:
                return refusal
        return None

    def _resolved_path_refusal(
        self,
        label: str,
        arg: str,
        candidate_path: str,
        cwd: str,
        outside: Optional[list] = None,
        media_reads: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Refuse *candidate_path* when it resolves outside the allowed paths."""
        try:
            resolved_path = canonical_path(
                join_under(cwd, candidate_path), for_comparison=True
            )
        except UncheckablePathError as exc:
            return {
                **NOT_EXECUTED,
                "status": "error",
                "tier": TIER_REFUSE,
                "error": f"Access denied: {label} {exc}",
                "has_errors": True,
                "hint": "Pass a plain path inside an allowed folder.",
            }
        except (OSError, ValueError) as exc:
            # Fail closed: a path nobody could resolve was never shown to be inside.
            logger.warning("Refusing unresolvable path '%s': %s", arg, exc)
            return {
                **NOT_EXECUTED,
                "status": "error",
                "error": (
                    f"Access denied: {label} '{arg}' could not be resolved to a "
                    f"real path ({exc}), so it cannot be checked against the "
                    "allowed paths."
                ),
                "has_errors": True,
                "hint": "Pass a plain path inside an allowed folder.",
            }
        protected = _protected_folder(resolved_path)
        if protected is not None:
            return {
                **NOT_EXECUTED,
                "status": "error",
                "error": (
                    f"Access denied: {label} '{arg}' resolves to '{resolved_path}', "
                    f"inside the protected folder '{protected}'. Shell commands "
                    "may not read or write it, even inside the allowed paths."
                ),
                "has_errors": True,
            }
        generated = getattr(self.path_validator, "is_generated_image", None)
        if media_reads and callable(generated) and generated(resolved_path):
            return None
        if not self._path_allowed(resolved_path, prompt_user=outside is None):
            return self._outside_scope(
                resolved_path,
                {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": f"Access denied: {label} '{arg}' resolves to forbidden path '{resolved_path}'",
                    "has_errors": True,
                },
                outside,
            )
        return None

    def _check_rate_limit(self) -> tuple:
        """
        Check if rate limit allows another command.

        Returns:
            (allowed: bool, reason: str, wait_time: float)
        """
        # Initialize if not already done (defensive programming)
        if not hasattr(self, "shell_command_times"):
            self.shell_command_times = deque(maxlen=100)
            self.max_commands_per_minute = 10
            self.max_commands_per_10_seconds = 3

        # A wait's probes are one command's worth of budget, charged once when
        # the wait starts. Metering each poll separately would trip the burst
        # limit on the second probe and turn the primitive into an error.
        if getattr(self, "_shell_polling", False):
            return True, "", 0.0

        current_time = time.time()

        # Remove old timestamps outside the window
        minute_ago = current_time - 60
        ten_sec_ago = current_time - 10

        # Count recent commands
        recent_minute = sum(1 for t in self.shell_command_times if t > minute_ago)
        recent_10_sec = sum(1 for t in self.shell_command_times if t > ten_sec_ago)

        # Check 10-second burst limit
        if recent_10_sec >= self.max_commands_per_10_seconds:
            recent_times = [t for t in self.shell_command_times if t > ten_sec_ago]
            if recent_times:
                oldest_in_window = min(recent_times)
                wait_time = 10 - (current_time - oldest_in_window)
            else:
                wait_time = 10.0
            return (
                False,
                f"Rate limit: max {self.max_commands_per_10_seconds} commands per 10 seconds. Wait {wait_time:.1f}s",
                wait_time,
            )

        # Check 1-minute limit
        if recent_minute >= self.max_commands_per_minute:
            recent_times = [t for t in self.shell_command_times if t > minute_ago]
            if recent_times:
                oldest_in_window = min(recent_times)
                wait_time = 60 - (current_time - oldest_in_window)
            else:
                wait_time = 60.0
            return (
                False,
                f"Rate limit: max {self.max_commands_per_minute} commands per minute. Wait {wait_time:.1f}s",
                wait_time,
            )

        return True, "", 0.0

    def _desktop_terminal(self) -> Tuple[Optional[DesktopTerminal], str]:
        """GAIA desktop's terminal for this chat, and why there is none (see ``DesktopTerminal.locate``)."""
        session_id = getattr(getattr(self, "config", None), "ui_session_id", None)
        return DesktopTerminal.locate(session_id)

    def _terminal_runner(self) -> Optional[Callable]:
        """Where a step runs when GAIA desktop's terminal serves this chat, else None.

        Only while this chat is the one open in the window, so the user can see
        the command. A polling loop stays hidden: it would fill the terminal
        with the same probe. Raises :class:`TerminalRunFailed` when GAIA desktop
        is there but did not answer: a command of this chat may be running in
        it, so running another out of sight could run it twice.
        """
        if getattr(self, "_shell_polling", False):
            return None
        term, problem = self._desktop_terminal()
        if problem:
            raise TerminalRunFailed(
                f"GAIA desktop's terminal did not answer, so nothing was run: "
                f"{problem} Try again in a moment; if it keeps happening, "
                "restart GAIA desktop.",
                "unreachable",
            )
        if term is None or not term.attached:
            return None

        def run(spec, timeout, background=None):
            return term.start(spec, timeout, self._cancel_requested, background)

        run.reveal = term.reveal
        return run

    def _terminal_report(self, outcome: Any, command: str) -> Dict[str, Any]:
        """A terminal tool's result: what the command printed since, and where it stands."""
        report: Dict[str, Any] = {
            "command": command,
            "stdout": _truncate(outcome.output, "stdout"),
            "stderr": "",
            "running": outcome.running,
        }
        if outcome.running:
            report["status"] = "running"
            if outcome.last_line.strip():
                report["waiting_at"] = outcome.last_line.strip()
            report["hint"] = (
                "Still running. read_terminal waits for more output, "
                "send_terminal_input answers a prompt, stop_terminal_command "
                "stops it."
            )
        elif outcome.timed_out:
            report.update(
                status="error",
                has_errors=True,
                timed_out=True,
                error=f"The command ran out of its time limit and was stopped, so "
                f"its work is incomplete: {command}",
            )
        elif outcome.stopped:
            report.update(
                status="error",
                has_errors=True,
                cancelled=True,
                error=f"The command was stopped before it finished: {command}",
            )
        else:
            report.update(
                status="success" if outcome.exit_code == 0 else "error",
                return_code=outcome.exit_code,
                has_errors=outcome.exit_code != 0,
            )
            if outcome.exit_code != 0:
                report["error"] = (
                    f"Command failed (exit {outcome.exit_code}): {command}"
                )
        return report

    def _terminal_tool(self, act: Callable) -> Dict[str, Any]:
        """Run *act* against this chat's command still running in the terminal.

        *act* gets the terminal and the running command and returns a
        TerminalOutcome, or a ready result dict to refuse.
        """
        term, problem = self._desktop_terminal()
        if problem:
            return {
                **NOT_EXECUTED,
                "status": "error",
                "has_errors": True,
                "error": "GAIA desktop's terminal did not answer, so the state of "
                f"any command running in it is unknown: {problem} Try again in "
                "a moment; don't run the command again until you know.",
            }
        if term is None:
            return {
                **NOT_EXECUTED,
                "status": "error",
                "has_errors": True,
                "error": "GAIA desktop's terminal is not serving this chat, so no "
                "command is running in it. Use run_shell_command.",
            }
        if term.live is None:
            return {
                **NOT_EXECUTED,
                "status": "error",
                "has_errors": True,
                "error": "No command is running in the terminal. It has ended "
                "or was stopped; run_shell_command starts a new one.",
            }
        try:
            outcome = act(term, term.live)
        except TerminalRunFailed as exc:
            return {"status": "error", "has_errors": True, "error": str(exc)}
        if isinstance(outcome, dict):
            return outcome
        report = self._terminal_report(outcome, term.live.display)
        if outcome.running and _SECRET_PROMPT.search(outcome.last_line):
            # It moved on to a secret (after GAIA's "y", say): the user's turn, so show them where.
            report["hint"] = (
                f"The command is waiting for a secret ({outcome.last_line.strip()!r}). "
                f"GAIA does not type passwords, codes or keys. "
                f"{_hand_to_user(term.reveal)}: tell them the command is waiting "
                "for them there, then read_terminal to follow it."
            )
        return report

    def terminal_tool_entries(self) -> Dict[str, Dict[str, Any]]:
        """Registry entries for the tools that act on a command left running
        in GAIA desktop's terminal. The agent offers them only while that
        terminal serves the chat (``Agent._sync_terminal_tools``)."""

        def read_terminal(wait_seconds: int = TERMINAL_BACKGROUND_SECONDS) -> dict:
            """Wait for the command still running in the terminal and return what it printed since the last result.

            Use after run_shell_command returns status "running". Waits up to
            wait_seconds (default 30, max 120) for it to finish; returns sooner
            if it does. status is "running" while it is still going (call again),
            otherwise the command has ended and return_code is its exit code.
            "waiting_at" is the line it stopped on, for example a question.
            """
            try:
                wait = max(0.0, min(float(wait_seconds), TERMINAL_READ_MAX_SECONDS))
            except (TypeError, ValueError):
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "has_errors": True,
                    "error": f"wait_seconds must be a number, got {wait_seconds!r}.",
                }
            return self._terminal_tool(
                lambda term, _live: term.read(wait, self._cancel_requested)
            )

        def send_terminal_input(text: str, press_enter: bool = True) -> dict:
            """Type text into the command still running in the terminal, to answer a question it asked.

            Use only when the command is waiting for input ("waiting_at" shows
            its question), for example y to "Proceed? [y/N]". press_enter
            (default true) presses Enter after the text. Never type a password,
            code or key: tell the user the command is waiting for them instead.
            Returns what the command printed next.
            """
            if not isinstance(text, str) or len(text) > 2000:
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "has_errors": True,
                    "error": "text must be a string of at most 2000 characters.",
                }
            if any(unicodedata.category(ch) in ("Cc", "Zl", "Zp") for ch in text):
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "has_errors": True,
                    "error": "text must be one line with no control characters; "
                    "press_enter adds the Enter.",
                }
            if not text and not press_enter:
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "has_errors": True,
                    "error": "Nothing to type: give text, or press_enter.",
                }
            # Text typed into a program can be a command to it. An answer such
            # as "y" names no program, and is not judged as one.
            words = text.split()
            # A program on a share is judged too, but never looked for.
            if words and (
                re.search(r"[^\\/][\\/]", words[0])
                if is_off_this_pc(words[0])
                else shutil.which(words[0])
            ):
                error, _ = self._line_verdict(text)
                if error and not _reaches_the_prompt(error):
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "has_errors": True,
                        "error": "Not typed: as a command this text is refused. "
                        + str(error.get("error", "")),
                    }

            full_access = (
                getattr(getattr(self, "console", None), "full_access", False) is True
            )

            def act(term, live):
                # In a shell, an interpreter or a remote session every line is a
                # command no rule here can read: outside full access GAIA only
                # answers its questions there.
                if (
                    not full_access
                    and _runs_typed_commands(live.display)
                    and not _SHORT_ANSWER.fullmatch(text)
                ):
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "has_errors": True,
                        "error": (
                            f"Not typed: '{live.display}' runs what is typed into it "
                            "as commands, which GAIA's checks can't read. GAIA types "
                            "only short answers there (such as y, n or 2) unless "
                            "full access is on. Run the command itself with "
                            "run_shell_command, or ask the user to type it."
                        ),
                    }
                now = term.read(0, self._cancel_requested)
                if not now.running:
                    return now
                if _SECRET_PROMPT.search(now.last_line):
                    shown = _hand_to_user(term.reveal)
                    report = self._terminal_report(now, live.display)
                    report.update(
                        status="error",
                        has_errors=True,
                        error="Not typed: the command is asking for a secret "
                        f"({now.last_line.strip()!r}). GAIA does not type "
                        f"passwords, codes or keys. {shown}; tell them the "
                        "command is waiting for them there.",
                    )
                    report[EXECUTED_KEY] = False
                    return report
                after = term.send(
                    text + ("\r" if press_enter else ""), self._cancel_requested
                )
                after.output = now.output + after.output
                return after

            return self._terminal_tool(act)

        def stop_terminal_command() -> dict:
            """Stop the command still running in the terminal and return what it had printed.

            Use when its output shows it has failed or is no longer needed.
            """
            report = self._terminal_tool(lambda term, _live: term.stop())
            if report.pop("cancelled", None):
                # Stopped as asked: the tool did its job, so this is no failure to recover from.
                report.update(status="success", has_errors=False, stopped=True)
                report.pop("error", None)
            return report

        def entry(function, parameters, gated=False, timeout=None):
            return {
                "name": function.__name__,
                "description": function.__doc__,
                "parameters": parameters,
                "function": function,
                "atomic": True,
                "display_label": None,
                "timeout": timeout,
                "requires_confirmation": gated,
            }

        return {
            "read_terminal": entry(
                read_terminal,
                {"wait_seconds": {"type": "integer", "required": False}},
                timeout=TERMINAL_READ_MAX_SECONDS + 60,
            ),
            # Asks first in Ask mode: the prompt shows the exact text.
            "send_terminal_input": entry(
                send_terminal_input,
                {
                    "text": {"type": "string", "required": True},
                    "press_enter": {"type": "boolean", "required": False},
                },
                gated=True,
            ),
            "stop_terminal_command": entry(stop_terminal_command, {}),
        }

    def _wait_interrupt_signal(self) -> threading.Event:
        """The event the shell tools sleep on while something is running.

        Waiting on the agent's cancel signal rather than sleeping blind is what
        makes Stop take effect during a wait or a long command; without it the
        user's click is honoured only once the deadline runs out — up to half an
        hour later for a build. Falls back to a never-set event for consumers
        that have no cancel channel (plain CLI runs), where the deadline is the
        only exit.
        """
        for source in (
            getattr(self, "_cancel_event", None),
            getattr(getattr(self, "console", None), "cancelled", None),
        ):
            if isinstance(source, threading.Event):
                return source
        return threading.Event()

    def _cancel_requested(self) -> bool:
        """True once either cancel channel has fired.

        Two of them: the user's Stop (``_wait_interrupt_signal``) and the agent
        loop giving up on this tool call (``tool_cancelled``). Either one
        means nobody is waiting for the output any more.
        """
        return self._wait_interrupt_signal().is_set() or tool_cancelled()

    def _sleep_unless_cancelled(self, seconds: float) -> bool:
        """Sleep up to *seconds*; True if a cancel landed instead.

        Both channels are watched, not just the user's Stop: a wait the agent
        loop has already abandoned would otherwise keep sleeping out a full
        poll interval — a minute at the top of the range — before noticing.
        """
        interrupt = self._wait_interrupt_signal()
        deadline = time.monotonic() + seconds
        while not self._cancel_requested():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            interrupt.wait(min(CANCEL_POLL_SECONDS, remaining))
        return True

    def _live_output(self) -> Optional[LiveOutput]:
        """Where a command's lines go while it runs, or None with no console."""
        console = getattr(self, "console", None)
        return LiveOutput(console) if console is not None else None

    def _communicate_or_cancel(
        self,
        process: "subprocess.Popen",
        timeout: int,
        live: Optional[LiveOutput] = None,
    ) -> Tuple[str, str, bool]:
        """Wait for *process*, checking for Stop while it runs.

        ``communicate(timeout=...)`` blocks for the whole class default, so a
        Stop during a 30-minute build would be honoured 30 minutes late. Waiting
        in short slices costs nothing (the call still blocks in select/reader
        threads) and lets the kill fire while the command is still running.
        Each slice hands *live* what the command has printed so far; on
        Windows the reader threads hold it until the end, so nothing shows.

        Returns:
            ``(stdout, stderr, cancelled)``.

        Raises:
            subprocess.TimeoutExpired: the deadline passed; the caller kills the
                tree and reports the timeout.
        """
        deadline = time.monotonic() + timeout
        if live is not None:
            # Each step of a line is a new process whose output starts empty.
            live.start_process()
        while True:
            if self._cancel_requested():
                stdout, stderr = terminate_process_tree(process)
                return stdout, stderr, True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                stdout, stderr = process.communicate(
                    timeout=min(CANCEL_POLL_SECONDS, remaining)
                )
                return stdout, stderr, False
            except subprocess.TimeoutExpired as slice_end:
                # A slice expired, not the command's own deadline.
                if live is not None:
                    live.update(slice_end.output, slice_end.stderr)
                continue

    def _timeout_hint(self, timeout_class: str, cwd: str, command: str = "") -> str:
        """The next step after a kill: scope a check to what this turn changed.

        A test or lint run is never told to "raise the timeout": a repo-wide
        check that blew its class default usually blows a larger one too. A
        script that is not a check (a data job, a build step) may just be slow,
        so it gets the background run and the longer timeout. A build or
        download is pointed at a background run.
        """
        if cut_by_time_limit(self):
            return TIME_LIMIT_CUT_RUN
        cls = TIMEOUT_CLASSES[timeout_class]
        hint = (
            f"It ran as a '{timeout_class}' command ({cls.summary}, "
            f"{cls.seconds}s by default). Whatever it printed before the kill "
            "is in 'stdout'/'stderr' above."
        )
        if timeout_class == "script" and not command_check_label(command):
            return (
                f"{hint} If it was still making progress, run it in the "
                f"background and poll it with {_WAIT_TOOL}, or re-run it with a "
                f"larger timeout, up to {MAX_COMMAND_TIMEOUT}s."
            )
        if timeout_class not in ("test", "script"):
            return (
                f"{hint} If it was still making progress, run it in the "
                f"background and poll it with {_WAIT_TOOL}, or split it into "
                "shorter steps."
            )
        written = getattr(self, "_files_written_this_turn", None)
        changed = list(dict.fromkeys(written())) if callable(written) else []
        if not changed:
            return (
                f"{hint} Narrow it to the change: one test file rather than the "
                "whole suite, the linter on the edited files rather than the "
                "whole repository."
            )
        shown = [_relative_to(path, cwd) for path in changed[:_HINT_MAX_FILES]]
        more = len(changed) - len(shown)
        listed = ", ".join(f"`{path}`" for path in shown) + (
            f" and {more} more" if more > 0 else ""
        )
        return (
            f"{hint} Files changed this turn: {listed}. Run the check on just "
            "those (the linter on these files, the test files that cover them) "
            "instead of the whole repository."
        )

    def _record_command_execution(self):
        """Record command execution timestamp for rate limiting."""
        if getattr(self, "_shell_polling", False):
            return  # already charged once, when the wait started
        if not hasattr(self, "shell_command_times"):
            self.shell_command_times = deque(maxlen=100)
        self.shell_command_times.append(time.time())

    def _git_path_refusal(
        self, segments: list, cwd: str, outside: Optional[list] = None
    ) -> Optional[Dict[str, Any]]:
        """Refuse a git ``-C``/``--git-dir``/``--work-tree`` outside allowed paths.

        The same allowed-paths check ``working_directory`` gets.
        """
        for segment in segments:
            if segment[0].lower() != "git":
                continue
            for flag, path in _git_path_flag_values(segment, cwd):
                if not hasattr(self, "path_validator") and not hasattr(
                    self, "_is_path_allowed"
                ):
                    continue
                if not self._path_allowed(path, prompt_user=outside is None):
                    refusal = self._outside_scope(
                        path,
                        {
                            **NOT_EXECUTED,
                            "status": "error",
                            "error": f"Access denied: git {flag} {path} is not in allowed paths",
                            "has_errors": True,
                        },
                        outside,
                    )
                    if refusal is not None:
                        return refusal
        return None

    @staticmethod
    def _validate_command(
        cmd_base: str,
        cmd_parts: list,
        command: str,
        granted_binaries: frozenset = frozenset(),
        _unwrapped: bool = False,
        _spelled: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Validate a command against the whitelist and subcommand rules.

        Args:
            cmd_base: The lowercased command name.
            cmd_parts: The shlex-split command.
            command: The raw command string.
            granted_binaries: Skill-granted CLIs for *this* agent instance. Passed
                in rather than read from module state so the grant can never be
                global.
            _spelled: How the program was typed, when this call judges the
                bare program behind a path or ``.exe`` spelling.

        Returns None if the command is allowed, or an error dict if blocked.

        A skill-granted CLI's *confirmable write* returns None here too. This
        method answers "is this refused?", not "may it run unasked" — the
        second question belongs to ``skill_grant_covers_call``, which is what
        decides whether the confirmation prompt is skipped. Answering yes here
        would refuse a write before anyone could approve it, which is the dead
        end this tier removes.
        """
        # A launcher (sudo, timeout, xargs, ...) keeps the refusal of the
        # command it runs; a harmless inner command gets the launcher's prompt.
        if not _unwrapped:
            for start in command_starts(cmd_parts):
                inner_parts = cmd_parts[start:]
                inner = ShellToolsMixin._validate_command(
                    inner_parts[0].lower(),
                    inner_parts,
                    command,
                    granted_binaries=granted_binaries,
                    _unwrapped=True,
                )
                if inner is not None and _tier_rank(inner) == _TIER_RANK[TIER_REFUSE]:
                    if not inner.get(PROGRAM_NOT_FOUND):
                        return inner
                    # The launcher's own refusal is about what the line does,
                    # so it stands ahead of "that program is not installed".
                    own = ShellToolsMixin._validate_command(
                        cmd_base,
                        cmd_parts,
                        command,
                        granted_binaries=granted_binaries,
                        _unwrapped=True,
                    )
                    return own if own is not None and _outranks(own, inner) else inner

        program = _program_behind(cmd_base)
        if program is not None:
            # A refusal follows the program, not its spelling; what it would
            # merely ask about still asks, as the unlisted spelling below.
            behind = ShellToolsMixin._validate_command(
                program, [program, *cmd_parts[1:]], command, _spelled=cmd_parts[0]
            )
            if behind is not None and behind.get("tier") != TIER_CONFIRM:
                return behind

        # Git's global options sit before the subcommand, so every check below
        # has to read the call with them stepped over. An option that hands git
        # arbitrary code cannot be stepped over, so the user is asked instead.
        if cmd_base == "git" and len(cmd_parts) > 1:
            cmd_parts, resolve_error = _git_policy_argv(cmd_parts)
            if resolve_error is not None:
                return _confirm_once(
                    {"status": "error", "error": resolve_error, "has_errors": True},
                    NOTE_UNINSPECTABLE,
                )

        # A read subcommand still writes a caller-chosen path when it is handed
        # an output flag, and no policy table judges the destination. Checked
        # ahead of the grant so the widest git grant cannot reopen it.
        if cmd_base == "git" and len(cmd_parts) > 1:
            for part in cmd_parts[1:]:
                if cmd_parts[1].lower() == "ls-files" and part == "-o":
                    continue
                if _is_file_write_flag(part):
                    return _confirm_once(
                        {
                            "status": "error",
                            "error": (
                                f"git '{part}' writes to a file, which GAIA's "
                                "read-only checks do not cover."
                            ),
                            "has_errors": True,
                        },
                        NOTE_UNINSPECTABLE,
                    )

        # Skill-granted CLIs are gated by their own policy table instead of
        # ALLOWED_COMMANDS; an ungranted one that only lacks the grant is
        # confirmable, and everything else here is refused outright.
        # Imported here — gaia.skills pulls in the connector stack.
        from gaia.skills.binaries import (
            BINARY_POLICIES,
            REFUSE,
            classify_invocation,
            classify_ungranted_invocation,
            normalize_binary,
            policy_argv,
        )

        policy_parts = policy_argv(cmd_parts)
        binary = normalize_binary(policy_parts[0])
        policy = BINARY_POLICIES.get(binary)
        if policy is not None:
            granted = binary in granted_binaries
            # Classified against the GRANTED policy as well, whoever is asking:
            # a refusal that survives a grant is refused on what the invocation
            # does, and no yes/no prompt can honestly describe it.
            granted_decision = classify_invocation(policy, policy_parts)
            decision = (
                granted_decision
                if granted
                else classify_ungranted_invocation(policy, policy_parts)
            )
            if decision.outcome != REFUSE:
                return None
            never_approvable = granted_decision.outcome == REFUSE and (
                _destroys(policy_parts) or granted_decision.never_offered
            )
            # `python -m pytest` starts python, so python is what must exist; a
            # path spelling is not a PATH lookup, and the launch reports it.
            runs = policy.binary
            if policy_parts[0] != cmd_parts[0]:
                runs = _spelled or cmd_parts[0]
            missing = (
                not re.search(r"[\\/]", runs) and program_lookup.resolve(runs) is None
            )
            if not granted and not never_approvable and missing:
                # Not installed is not "load the skill": reloading cannot fix it.
                if runs == policy.binary:
                    return _missing_program(
                        policy.binary,
                        f"Command '{binary}' cannot run: {policy.unavailable_note()}",
                        _can_install_here(policy),
                    )
                return _missing_program(
                    runs,
                    f"Command '{runs}' cannot run: `{runs}` is not installed "
                    "here (not on PATH). Use a Python that is, or name the "
                    "interpreter by its full path.",
                    False,
                )
            if granted_decision.outcome == REFUSE:
                # Outside what GAIA's checks cover, grant or no grant. The user
                # may still approve it once, unless it destroys or ends work.
                logger.debug("%r is outside the %s policy", command, binary)
                refusal = {
                    "status": "error",
                    "error": granted_decision.message,
                    "has_errors": True,
                }
                if never_approvable:
                    return {
                        **refusal,
                        # GAIA's own rule: the apps show it as blocked, not failed.
                        "status": "denied",
                        "denied_by": "policy",
                        "tier": TIER_REFUSE,
                        "hint": REFUSED_HINT,
                    }
                return _confirm_once(refusal, _policy_note(policy, policy_parts))
            # Only the missing grant is in the way, and a grant is only
            # pre-approval: the user at the prompt can approve it instead.
            logger.debug(
                "No skill grants shell:execute:%s, so %r goes to the "
                "confirmation prompt",
                binary,
                command,
            )
            return {
                "status": "error",
                "tier": TIER_CONFIRM,
                "error": decision.message,
                "has_errors": True,
                "hint": (
                    "It runs once the user approves it at the prompt. If they "
                    "decline, that command is off: do not run it through "
                    "another tool or script."
                ),
            }

        # Special handling for wmic - only allow read-only queries
        if cmd_base == "wmic":
            for part in cmd_parts[1:]:
                # /RECORD:<file> logs the session to a file.
                switch = part.lower().lstrip("/-").split(":", 1)[0]
                is_record = (
                    part.startswith(("/", "-"))
                    and len(switch) >= 3
                    and "record".startswith(switch)
                )
                if _is_file_write_flag(part) or is_record:
                    return _confirm_once(
                        {
                            "status": "error",
                            "error": (
                                f"wmic '{part}' writes to a file, which GAIA's "
                                "read-only checks do not cover."
                            ),
                            "has_errors": True,
                        },
                        NOTE_UNINSPECTABLE,
                    )
                unchecked = _wmic_unchecked_switch(part)
                if unchecked is not None:
                    return _confirm_once(
                        {
                            "status": "error",
                            "error": f"wmic '{part}' {unchecked}, which GAIA's read-only checks do not cover.",
                            "has_errors": True,
                        },
                        NOTE_UNINSPECTABLE,
                    )
            cmd_lower = command.lower()
            dangerous_wmic_ops = {"call", "create", "delete", "set"}
            cmd_words = set(cmd_lower.split())
            if cmd_words & dangerous_wmic_ops:
                return {
                    "status": "error",
                    "tier": TIER_CONFIRM,
                    "error": "Only read-only wmic queries are allowed (get, list). Modifying operations (call, create, delete, set) are blocked.",
                    "has_errors": True,
                    "hint": "Use 'wmic <alias> get <properties>' for safe queries",
                    "examples": "wmic cpu get name, wmic os get caption, wmic path win32_videocontroller get name",
                }
        # Special handling for powershell - only allow read-only cmdlets
        elif cmd_base in ("powershell", "powershell.exe"):
            if any(_is_encoded_ps_flag(part) for part in cmd_parts[1:]):
                # The prompt would show base64, not the script that runs.
                return {
                    "status": "error",
                    "tier": TIER_REFUSE,
                    "error": "PowerShell -EncodedCommand is not allowed: the command it runs cannot be shown to you.",
                    "has_errors": True,
                    "hint": "Use -Command to pass a readable cmdlet string",
                    "examples": 'powershell -Command "Get-WmiObject Win32_Processor | Select-Object Name"',
                }
            if any(_is_blocked_ps_flag(part) for part in cmd_parts[1:]):
                return _confirm_once(
                    {
                        "status": "error",
                        "error": "PowerShell execution flags like -File and -ExecutionPolicy are outside GAIA's read-only checks.",
                        "has_errors": True,
                    },
                    NOTE_UNINSPECTABLE,
                )
            body_start = 1
            while body_start < len(cmd_parts):
                part = cmd_parts[body_start]
                if not part.startswith(("-", "/")):
                    break
                name = part[1:].lower()
                if name and "command".startswith(name):
                    body_start += 1
                    break
                if name not in _SAFE_PS_LEADING_SWITCHES:
                    return _confirm_once(
                        {
                            "status": "error",
                            "error": f"PowerShell switch '{part}' is outside GAIA's read-only checks.",
                            "has_errors": True,
                        },
                        NOTE_UNINSPECTABLE,
                    )
                body_start += 1
            ps_cmd = " ".join(cmd_parts[body_start:]).lower()
            if not ps_cmd:
                return {
                    "status": "error",
                    "tier": TIER_REFUSE,
                    "error": "PowerShell requires an explicit read-only command.",
                    "has_errors": True,
                }

            escape = _powershell_body_escape(ps_cmd)
            if escape is not None:
                return _confirm_once(
                    {
                        "status": "error",
                        "error": (
                            f"PowerShell {escape} runs code the read-only cmdlet "
                            "allowlist cannot inspect."
                        ),
                        "has_errors": True,
                    },
                    NOTE_UNINSPECTABLE,
                )

            if any(pat in ps_cmd for pat in DANGEROUS_PS_PATTERNS):
                return {
                    "status": "error",
                    "tier": TIER_CONFIRM,
                    "error": "Only read-only PowerShell cmdlets are allowed (Get-*, Select-Object, Format-*, Where-Object, etc.).",
                    "has_errors": True,
                    "hint": "Use Get-* cmdlets for safe queries",
                    "examples": (
                        'powershell -Command "Get-WmiObject Win32_Processor | Select-Object Name", '
                        'powershell -Command "Get-CimInstance Win32_VideoController | Format-List Name,DriverVersion"'
                    ),
                }

            # A single-quoted string is literal text, never a command:
            # 'sunset_SDXL-Turbo.png' names a file, not a cmdlet.
            code = _ps_code_outside_literals(ps_cmd)
            # An alias or program inside ( ) or { } runs with no hyphen for the
            # cmdlet check below to see: Get-Item (ri x).
            if re.search(r"[({]", code):
                return _confirm_once(
                    {
                        "status": "error",
                        "error": (
                            "PowerShell subexpressions and script blocks run "
                            "commands the read-only cmdlet allowlist cannot inspect."
                        ),
                        "has_errors": True,
                    },
                    NOTE_UNINSPECTABLE,
                )
            # Verify each cmdlet is safe
            for segment in code.split("|"):
                head = re.match(r"\s*([a-z]+-[a-z]+)\b", segment)
                if not head or not head[1].startswith(SAFE_PS_CMDLET_PREFIXES):
                    block = {
                        "status": "error",
                        "tier": TIER_CONFIRM,
                        "error": "Each PowerShell pipeline command must be a read-only cmdlet.",
                        "has_errors": True,
                    }
                    # A segment that is not a cmdlet at all runs a file.
                    return block if head else _confirm_once(block, NOTE_UNINSPECTABLE)
            cmdlets = re.findall(r"[a-z]+-[a-z]+", code)
            for cmdlet in cmdlets:
                if not any(
                    cmdlet.startswith(prefix) for prefix in SAFE_PS_CMDLET_PREFIXES
                ):
                    return {
                        "status": "error",
                        "tier": TIER_CONFIRM,
                        "error": f"PowerShell cmdlet '{cmdlet}' is not allowed. Only read-only cmdlets are permitted.",
                        "has_errors": True,
                        "hint": "Allowed: Get-*, Select-Object, Format-List, Format-Table, Where-Object, Sort-Object",
                    }
        # Special handling for find - block predicates that run, delete, or
        # write files. Without this, `find ... -exec touch {} +` executes a
        # binary that is NOT in ALLOWED_COMMANDS, bypassing the whitelist.
        elif cmd_base == "find":
            for part in cmd_parts[1:]:
                if part.lower() in DANGEROUS_FIND_ACTIONS:
                    return {
                        "status": "error",
                        "tier": TIER_CONFIRM,
                        "error": (
                            f"find action '{part}' is not allowed: it can run "
                            "arbitrary commands, delete, or write files, "
                            "bypassing the read-only command whitelist."
                        ),
                        "has_errors": True,
                        "hint": "Use read-only find predicates only: -name, -type, -path, -print, -ls.",
                    }
        # Special handling for sort - -o/--output writes to a file. Cover every
        # spelling: -o FILE, -oFILE, -o=FILE, bundled short clusters (-ro), and
        # every GNU long-option abbreviation of --output (--o, --out, --output=).
        # Any short cluster containing 'o' is treated as -o; this over-blocks a
        # few exotic clusters (e.g. -to, separator 'o'), which is acceptable for
        # a read-only security guard.
        elif cmd_base == "sort":
            for part in cmd_parts[1:]:
                part_lower = part.lower()
                flag = part_lower.split("=", 1)[0]
                is_output = False
                if len(flag) > 2 and "--compress-program".startswith(flag):
                    # --compress-program=PROG runs PROG on sort's temp files.
                    return {
                        "status": "error",
                        "tier": TIER_CONFIRM,
                        "error": (
                            f"sort '{part}' runs another program, which is not "
                            "allowed under the read-only command policy."
                        ),
                        "has_errors": True,
                        "hint": "Drop --compress-program and read sort's result from stdout.",
                    }
                if len(flag) > 1 and "/output".startswith(flag):
                    # Windows sort: /o, /out, /output.
                    is_output = True
                elif flag.startswith("--"):
                    # --output and any unambiguous abbreviation (--o, --out, ...).
                    if len(flag) > 2 and "--output".startswith(flag):
                        is_output = True
                elif part_lower.startswith("-") and part_lower != "-":
                    # The leading run of letters is the short-flag cluster;
                    # anything after it is an attached value (-oFILE, -ro/tmp/x).
                    cluster = re.match(r"[a-z]*", flag[1:]).group(0)
                    if "o" in cluster:
                        is_output = True
                if is_output:
                    return {
                        "status": "error",
                        "tier": TIER_CONFIRM,
                        "error": "sort -o/--output (or /o) writes to a file, which is not allowed under the read-only command policy.",
                        "has_errors": True,
                        "hint": "Drop -o/--output and read sort's result from stdout (e.g. 'sort file').",
                    }
        # Special handling for uniq - a second file operand is an output file.
        elif cmd_base == "uniq":
            # Flags that consume the following token as their value; the operand
            # counter must skip that value so it isn't mistaken for a file.
            _uniq_value_flags = {
                "-f",
                "--skip-fields",
                "-s",
                "--skip-chars",
                "-w",
                "--check-chars",
            }
            operands = []
            skip_next = False
            options_ended = False
            for part in cmd_parts[1:]:
                if options_ended:
                    operands.append(part)
                    continue
                if skip_next:
                    skip_next = False
                    continue
                if part == "--":
                    # Every word after it is a file, `-out` included.
                    options_ended = True
                    continue
                if part in _uniq_value_flags:
                    skip_next = True
                    continue
                if part.startswith("-") and part != "-":
                    continue  # flag (incl. --flag=value and bundled short flags)
                operands.append(part)
            # operands = [input, output]; a second operand is a write target.
            if len(operands) >= 2:
                return {
                    "status": "error",
                    "tier": TIER_CONFIRM,
                    "error": "uniq with an output file is not allowed: it writes to disk, violating the read-only command policy.",
                    "has_errors": True,
                    "hint": "Use a single input (or stdin) and read stdout, e.g. 'uniq file' or 'sort file | uniq'.",
                }
        elif cmd_base in STATE_CHANGING_FLAG_GUARDS:
            reason = STATE_CHANGING_FLAG_GUARDS[cmd_base](cmd_parts)
            if reason is not None:
                return {
                    "status": "error",
                    "tier": TIER_CONFIRM,
                    "error": (
                        f"{reason}, which is not allowed under the read-only "
                        "command policy."
                    ),
                    "has_errors": True,
                    "hint": f"Run '{cmd_base}' with read-only options only.",
                }
        elif cmd_base in SHELL_KEYWORDS:
            return {
                "status": "error",
                "error": (
                    f"'{cmd_base}' is shell control flow, and commands run "
                    "directly rather than through a shell, so it cannot run."
                ),
                "has_errors": True,
                "hint": (
                    "Use run_python for a loop or a condition, or issue the "
                    "commands one per call and decide between them yourself."
                ),
            }
        elif cmd_base not in ALLOWED_COMMANDS:
            # Refusing a file rewrite with "only read-only commands are allowed"
            # is a dead end: the agent wanted to change a file and the message
            # names nothing that can. Point at the tool that does the job.
            #
            # Only when the invocation actually writes. `sed -n '10,20p' f`
            # prints a line range; answering that with "use edit_file" sends the
            # agent to a write tool when it was trying to read.
            if cmd_base in FILE_REWRITE_BINARIES and _rewrites_in_place(
                cmd_base, cmd_parts
            ):
                return {
                    "status": "error",
                    "error": (
                        f"'{cmd_base}' rewrites files and is not available. Use the "
                        f"edit tools instead — they are not blocked."
                    ),
                    "has_errors": True,
                    "hint": (
                        "Call edit_file with the exact existing text as old_content, "
                        "or edit_python_file for .py to have the edit syntax-checked. "
                        "Use write_file to create a file that does not exist yet."
                    ),
                    "examples": "edit_file(file_path=..., old_content=..., new_content=...)",
                }
            if _ENV_ASSIGNMENT_RE.match(cmd_parts[0]):
                return {
                    "status": "error",
                    "error": (
                        f"'{cmd_parts[0]}' sets an environment variable for the "
                        "command, and inline assignments (VAR=value command) "
                        "are not supported."
                    ),
                    "has_errors": True,
                    "hint": "Run the command without the assignment.",
                }
            return {
                "status": "error",
                "tier": TIER_CONFIRM,
                "error": f"Command '{cmd_base}' is not in the allowed list for security reasons",
                "has_errors": True,
                _UNLISTED_PROGRAM: cmd_parts[0],
                "hint": (
                    "Commands outside the no-prompt list run once the user "
                    "approves them; they are not refused."
                ),
                "examples": "ls, cat, grep, find, systeminfo, powershell -Command 'Get-WmiObject ...'",
            }

        return None  # Command is allowed

    def _run_approved_once(
        self,
        command: str,
        cwd: str,
        steps: list,
        timeout: float,
        timeout_class: str,
        waited: float,
        full_access: bool = False,
        fence: Tuple[str, ...] = (),
    ) -> Dict[str, Any]:
        """Run *command* exactly as approved: the whole line, to the shell, once.

        The shell gets the same string the prompt showed, byte for byte, so
        what ran is what was approved. It never moves the session's folder.
        *full_access* runs a line nobody was asked about, the same way; with
        *fence* it runs in the workspace sandbox, writing only those folders
        and nothing in them that runs code on its own. Whatever the command
        left at such a path is set aside once it exits, however it ended
        (:class:`~gaia.agents.base.workspace_sandbox.WorkspaceGuard`).
        """
        if not fence:
            return self._run_once(
                command, cwd, steps, timeout, timeout_class, waited, full_access
            )
        try:
            guard = workspace_sandbox.WorkspaceGuard(
                workspace_sandbox.usable_roots(fence)
            )
        except workspace_sandbox.FenceUnavailable as exc:
            return {
                **NOT_EXECUTED,
                "status": "error",
                "error": f"Not run: {exc}",
                "command": command,
                "has_errors": True,
                "cwd": cwd,
            }
        try:
            outcome = self._run_once(
                command,
                cwd,
                steps,
                timeout,
                timeout_class,
                waited,
                full_access,
                fence=fence,
                guard=guard,
            )
        finally:
            set_aside, where = guard.settle()
        if guard.unverified:
            outcome = {
                **outcome,
                "status": "error",
                "unverified": list(guard.unverified),
                "has_errors": True,
                "error": " ".join(
                    part
                    for part in (
                        outcome.get("error"),
                        "The command ran, but GAIA could not check or clear "
                        "everything it left in the workspace, so it may have "
                        "left a file that runs code on its own (a hidden file "
                        "or folder, git's hooks or config, an MCP server list, a "
                        "folder on PATH): "
                        f"{', '.join(guard.unverified)}. Tell the user to "
                        "check these before opening the folder in an editor "
                        "or a shell.",
                    )
                    if part
                ),
            }
        if set_aside:
            outcome = {
                **outcome,
                "set_aside": set_aside,
                "set_aside_to": where,
                "has_errors": True,
                "hint": " ".join(
                    part
                    for part in (
                        outcome.get("hint"),
                        "Not kept, because each runs code on its own (a hidden "
                        "file or folder, git's hooks or config, an MCP server list, "
                        "a folder on PATH) and Workspace mode doesn't change those "
                        "without asking: "
                        f"{', '.join(set_aside)}. Moved to {where}. To make such "
                        "a change, ask the user: the file tools ask first, and so "
                        "does a command in Ask mode.",
                    )
                    if part
                ),
            }
        return outcome

    def _run_once(
        self,
        command: str,
        cwd: str,
        steps: list,
        timeout: float,
        timeout_class: str,
        waited: float,
        full_access: bool = False,
        fence: Tuple[str, ...] = (),
        guard: Optional["workspace_sandbox.WorkspaceGuard"] = None,
    ) -> Dict[str, Any]:
        """:meth:`_run_approved_once`'s run; *guard* is what the fence mounts."""
        from gaia.security import audit_shell_command

        segments = [seg for st in steps for seg in st.segments]
        audit_shell_command(
            command=command,
            cwd=cwd,
            segments=segments,
            mode=(
                "workspace" if fence else "bypass" if full_access else "approved-once"
            ),
        )
        if self._cancel_requested():
            return {
                **NOT_EXECUTED,
                "status": "error",
                "error": f"Stopped before running, so nothing was changed: {command}",
                "command": command,
                "has_errors": True,
                "cancelled": True,
                "cwd": cwd,
            }
        start_time = time.monotonic()
        popen_args: Any = command
        launch: Dict[str, Any] = {
            "env": _segment_env({}, not full_access),
            "shell": True,
        }
        if fence:
            validator = getattr(self, "path_validator", None)
            scratch = getattr(validator, "scratch_dir", None)
            try:
                popen_args = workspace_sandbox.command_argv(
                    command,
                    cwd,
                    fence,
                    withheld=[
                        str(p) for p in getattr(validator, "withheld_paths", ()) or ()
                    ],
                    scratch=str(scratch) if scratch else None,
                    guard=guard,
                )
            except workspace_sandbox.FenceUnavailable as exc:
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": f"Not run: {exc}",
                    "command": command,
                    "has_errors": True,
                    "cwd": cwd,
                }
            # Marked as the agent's, as every command Ask runs is.
            launch = {"env": _segment_env({}), "shell": False}
        elif os.name == "nt":
            direct = False
            if full_access and "\n" in command:
                try:
                    popen_args, direct = _cmd_lines(command)
                except ValueError as exc:
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": str(exc),
                        "command": command,
                        "has_errors": True,
                    }
            if direct:
                launch["shell"] = False
            else:
                popen_args, cmd_launch = _cmd_exe_launch(popen_args, launch["env"])
                launch.update(cmd_launch, shell=False)
        process = subprocess.Popen(  # pylint: disable=consider-using-with
            popen_args,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            start_new_session=os.name != "nt",
            **launch,  # nosec B602 - the user approved this exact string
        )
        if not full_access:
            self._record_command_execution()
        try:
            stdout, stderr, cancelled = self._communicate_or_cancel(
                process, timeout, self._live_output()
            )
        except subprocess.TimeoutExpired:
            stdout, stderr = terminate_process_tree(process)
            return {
                "status": "error",
                "error": (
                    f"Command timed out after {timeout} seconds and was killed, "
                    f"so its work is incomplete: {command}"
                ),
                "command": command,
                "stdout": _truncate(_as_text(stdout), "stdout"),
                "stderr": _truncate(_as_text(stderr), "stderr"),
                "has_errors": True,
                "timed_out": True,
                "timeout": timeout,
                "timeout_class": timeout_class,
                "duration_seconds": time.monotonic() - start_time,
                "cwd": cwd,
                "steps": [{"command": command, "return_code": None}],
                "hint": self._timeout_hint(timeout_class, cwd, command),
            }
        except BaseException:
            terminate_process_tree(process)
            raise
        duration = time.monotonic() - start_time
        if cancelled:
            return {
                "status": "error",
                "error": (
                    f"Command was stopped after {duration:.1f}s and killed, so "
                    f"its work is incomplete: {command}"
                ),
                "command": command,
                "stdout": _truncate(_as_text(stdout), "stdout"),
                "stderr": _truncate(_as_text(stderr), "stderr"),
                "has_errors": True,
                "cancelled": True,
                "duration_seconds": duration,
                "cwd": cwd,
                "steps": [{"command": command, "return_code": None}],
            }

        from gaia.agents.base.artifacts import retain_excerpt

        raw_out, raw_err = _as_text(stdout), _as_text(stderr)
        code = process.returncode
        outcome = {
            "status": "success",
            "command": command,
            "stdout": retain_excerpt(self, raw_out, MAX_OUTPUT_CHARS),
            "stderr": retain_excerpt(self, raw_err, MAX_OUTPUT_CHARS),
            "return_code": code,
            "has_errors": code != 0,
            "duration_seconds": duration,
            "timeout": timeout,
            "timeout_class": timeout_class,
            "cwd": cwd,
            "output_truncated": len(raw_out) > MAX_OUTPUT_CHARS
            or len(raw_err) > MAX_OUTPUT_CHARS,
            "steps": [{"command": command, "return_code": code}],
            **({} if full_access else {"approved_once": True}),
        }
        if fence:
            outcome["sandbox"] = "workspace"
            if code != 0 and _FENCE_REFUSAL.search(raw_err):
                outcome["hint"] = (
                    "This ran in the workspace sandbox, which can change files "
                    f"only in {', '.join(fence)}, and not those that run code on "
                    "their own: hidden files and folders, git's hooks and config, "
                    "MCP server lists, folders on PATH. To change files elsewhere, "
                    "name the path in the command so the user is asked first; for those, use the "
                    "file tools, which ask."
                )
            elif code != 0 and _NO_NETWORK.search(raw_err + "\n" + raw_out):
                outcome["hint"] = (
                    "This ran in the workspace sandbox, which has no network, and "
                    "it looks like it needed it. GAIA asks before a command it "
                    "can tell needs the network (package installs, git fetches, "
                    "downloads); this one it couldn't. Tell the user, who can run "
                    "it in Ask mode, where GAIA asks first and then runs it with "
                    "the network."
                )
        if waited:
            outcome["waited_seconds"] = round(waited, 1)
        for segment in segments:
            meaning = (
                package_manager_errors.explain(segment[0], code) if segment else ""
            )
            if not meaning:
                continue
            if package_manager_errors.nothing_to_do(segment[0], code):
                # "Already installed" is not a failed step.
                outcome["expected_exit"] = meaning
                outcome["has_errors"] = False
            else:
                outcome["exit_code_meaning"] = meaning
            break
        return attach_check(
            outcome, check_from_command(command, segments, code, raw_out, raw_err)
        )

    def _audit_shell_execution(self, command: str, cwd: str, segments: list) -> None:
        """Record a command run under bypass mode, arguments and all.

        Skipping the confirmation *prompt* must not mean skipping the *record*:
        consent was granted in advance, which is exactly when the audit trail is
        the only evidence of what the agent did.
        """
        from gaia.security import audit_shell_command

        audit_shell_command(command=command, cwd=cwd, segments=segments, mode="bypass")

    def register_shell_tools(self) -> None:
        """Register shell command execution tools."""
        from gaia.agents.base.tools import tool

        @tool(
            atomic=True,
            # The agent-level guard must outlast the longest command class, or a
            # build would be abandoned by the loop while the subprocess is still
            # inside its own (correct) timeout.
            timeout=MAX_COMMAND_TIMEOUT + 60,
            model_view=lean_shell_result,
            # A reworded description is the same command run again.
            dedup_key=("command", "working_directory", "timeout"),
        )
        @_with_windows_note
        # The class table leads the docstring because the prompt renders a tool
        # by its FIRST LINE; anything below is seen only by models using native
        # tool calls. ``test_the_docstring_states_every_class`` keeps that line
        # honest when the table changes.
        def run_shell_command(
            command: str,
            working_directory: Optional[str] = None,
            # Annotated int, not Optional[int]: the registry infers the JSON
            # schema type from this annotation and renders anything it cannot
            # read as a string, so Optional[int] would tell a tool-calling model
            # to send "60". None still means "use the class default".
            timeout: int = None,
            description: str = "",
        ) -> Dict[str, Any]:
            """Run a shell command. Leave timeout unset; defaults by class: 900s tests, 1800s builds/installs, 300s git/network, 600s scripts, 30s the rest. Set description: what it's for, in plain words.

            Chain on one line: 'a && b', 'a || b', 'a; b', 'a | b'. One
            approval covers the line; each part is allowlist-checked. '2>&1'
            keeps stderr, '2>/dev/null' drops it, 'VAR=x cmd' scopes a
            variable. Other redirections and ` $() & newline are refused.
            Full access lifts these.

            Args:
                command: Shell command to execute
                working_directory: Directory to run command in
                timeout: Maximum execution time in seconds, for the whole
                    line. Omit it for the class default above. Above the 3600s
                    ceiling it is refused, not clamped.
                description: What this is for, in 3-8 plain words in the
                    user's language ("Listing files in src"). Shown as the
                    step's title; never changes what runs.

            Returns:
                status, output, last exit code; 'steps' per step; a kill at
                the limit adds 'timed_out', 'timeout', 'timeout_class'.
            """
            del description  # Only the step's title; never part of what runs.
            working_directory = _expand_home(working_directory)
            try:
                bypass = self.full_access_active()
                try:
                    timeout, timeout_class = resolve_timeout(command, timeout)
                except ValueError as exc:
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": str(exc),
                        "command": command,
                        "has_errors": True,
                    }
                # Check rate limits first to prevent DOS
                allowed, reason, wait_time, waited = (
                    (True, "", 0.0, 0.0) if bypass else self._pace_rate_limit()
                )
                if not allowed:
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": f"{reason}. Please wait {wait_time:.1f} seconds.",
                        "has_errors": True,
                        "rate_limited": True,
                        "wait_time_seconds": wait_time,
                        "hint": "Rate limiting prevents excessive command execution",
                    }
                # After the pacing wait, which is time the turn has also spent.
                timeout = time_capped(self, timeout)
                if not timeout:
                    return {**OUT_OF_TIME, "command": command}

                # Validate an explicit directory after resolving it from the
                # chat workspace; keep the original argument for approval keys.
                if working_directory:
                    off_pc = None if bypass else _share_cwd_refusal(working_directory)
                    if off_pc is not None:
                        return off_pc
                    cwd = str(_workspace_target(self, working_directory))
                    if not os.path.exists(cwd):
                        return {
                            **NOT_EXECUTED,
                            "status": "error",
                            "error": f"Working directory not found: {cwd}",
                            "has_errors": True,
                        }

                    if not os.path.isdir(cwd):
                        return {
                            **NOT_EXECUTED,
                            "status": "error",
                            "error": f"Path is not a directory: {cwd}",
                            "has_errors": True,
                        }

                    # The line's verdict judges the folder, before the
                    # prompt, so it can be approved there.
                    session_scoped = False
                else:
                    # An explicit working_directory is a one-shot override that
                    # never touches the session; with none, resume where the
                    # last call's cd left off.
                    cwd = self._live_session_cwd()
                    session_scoped = True
                    if not os.path.isdir(cwd):
                        return {
                            **NOT_EXECUTED,
                            "status": "error",
                            "error": (
                                f"Nothing ran: the shell's starting folder {cwd} "
                                "no longer exists. Pass an existing "
                                "working_directory, or ask the user to re-open "
                                "the project folder."
                            ),
                            "has_errors": True,
                        }

                # A folder the user removed from the chat is their own no: it
                # holds under full access, and as a new session's first folder.
                withheld = self._withheld_cwd_error(cwd)
                if withheld is not None:
                    return withheld

                # Operators, syntax, and the per-command whitelist, for every
                # segment of every pipeline on the line. Shared with the
                # pre-flight that runs before the confirmation prompt, so a
                # command refused there is refused here for the same reason.
                #
                # A CONFIRM-tier command has already been through
                # ``Agent._execute_tool``'s gate, so it runs here unless the
                # only approval was a blanket pre-approval.
                unconfirmed = self._nothing_could_have_confirmed()
                # Spent by every run, so an approval reaches only the call it
                # was given for and never a later one.
                approved_once = self._take_once_approval(command, working_directory)
                if self._take_person_approval(command, working_directory):
                    unconfirmed = False
                fence = self.workspace_fence_for(
                    {"command": command, "working_directory": working_directory}
                )
                if fence:
                    note_untracked("shell", command)
                    outcome = self._run_approved_once(
                        command,
                        cwd,
                        _full_access_steps(command) or [],
                        timeout,
                        timeout_class,
                        waited,
                        True,
                        fence=fence,
                    )
                    if session_scoped and outcome.get("return_code") == 0:
                        self.shell_session.set_cwd(self._fenced_cd(command, cwd, fence))
                    return outcome
                error, steps = self._line_verdict(command, working_directory)
                if error and not _reaches_the_prompt(error):
                    return error
                if bypass and not steps:
                    # Only a shell can read this line, so it gets all of it.
                    note_untracked("shell", command)
                    return self._run_approved_once(
                        command, cwd, [], timeout, timeout_class, waited, True
                    )
                # Full access permits writes; it does not make a known read
                # untrackable. Classify the line with the ordinary policy so
                # writes still get snapshots and the Undo warning.
                may_write = bool(error) or (
                    bypass and not self._line_is_read_only(command)
                )
                if error and unconfirmed:
                    return self._blanket_approval_refusal(error, command)
                if error and error.get("tier") == TIER_CONFIRM_ONCE:
                    # Runs only as the exact line a person approved, once.
                    if not approved_once:
                        return {
                            **NOT_EXECUTED,
                            "status": "error",
                            "tier": TIER_REFUSE,
                            "error": (
                                f"Not run: `{command}` needs your approval of "
                                "this exact command first."
                            ),
                            "has_errors": True,
                        }
                    note_untracked("shell", command)
                    outcome = self._run_approved_once(
                        command, cwd, steps, timeout, timeout_class, waited
                    )
                    if error.get("system_install"):
                        # What it installed is on PATH for new processes only.
                        program_lookup.refresh_path(after_install=True)
                    return outcome

                # Skill grants only: a built-in read grant is read-only by policy.
                granted = skill_granted_binaries(self)
                # A skill-granted CLI is allowed without a prompt, not read-only.
                may_write = may_write or any(
                    _is_granted_segment(seg, granted)
                    for st in steps
                    for seg in st.segments
                )

                # A `cd` step moves the steps after it, so each step's directory
                # — and what its arguments resolve against — is settled here,
                # before anything runs.
                step_cwds: list = []
                walk_cwd = cwd
                for step in steps:
                    step_cwds.append(walk_cwd)
                    if step.is_cd:
                        if bypass and not _is_folder(walk_cwd, step.cd_target):
                            # A folder an earlier step makes (`mkdir x && cd
                            # x`), or cd's own error: the shell's to say.
                            note_untracked("shell", command)
                            return self._run_approved_once(
                                command, cwd, [], timeout, timeout_class, waited, True
                            )
                        walk_cwd, error = self._resolve_cd_target(
                            step.cd_target, walk_cwd, any_folder=bypass
                        )
                        if error:
                            return error

                # Run with no shell, so the exclusions are words nothing re-reads.
                search_plan = None if bypass else _search_plan(command, steps)
                for step, step_cwd in zip(steps, step_cwds):
                    if bypass:
                        break
                    error = self._path_traversal_refusal(
                        step,
                        step_cwd,
                        granted,
                        searchable=search_plan is not None,
                        line=command,
                    )
                    if error:
                        return error
                    error = self._git_path_refusal(step.segments, step_cwd)
                    if error:
                        return error

                if bypass:
                    self._audit_shell_execution(
                        command, cwd, [seg for st in steps for seg in st.segments]
                    )

                # Log command execution (debug mode)
                if hasattr(self, "debug") and self.debug:
                    logger.info(f"Executing command: {command} in {cwd}")

                # Stop can land before anything is spawned, and a command
                # that never ran must say so rather than report an empty run.
                if self._cancel_requested():
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "error": (
                            f"Stopped before running, so nothing was changed: {command}"
                        ),
                        "command": command,
                        "has_errors": True,
                        "cancelled": True,
                        "cwd": cwd,
                    }

                if may_write:
                    try:
                        covered = self._snapshot_shell_deletes(steps, step_cwds)
                    except SnapshotError as e:
                        return {
                            **NOT_EXECUTED,
                            "status": "error",
                            "error": str(e),
                            "command": command,
                            "has_errors": True,
                        }
                    if not covered:
                        note_untracked("shell", command)

                start_time = time.monotonic()
                deadline = start_time + timeout
                stdout_parts: list = []
                stderr_parts: list = []
                ran: list = []
                last_code = 0
                last_answer: Optional[str] = None
                answer_step = ""
                # The first failure nothing on the line handles, as
                # (and-or list, step, exit code, output to quote).
                unhandled_failure: Optional[Tuple[int, str, int, str]] = None
                and_or_list = 0
                spawned = False
                ran_cwd = cwd
                try:
                    terminal_runner = self._terminal_runner()
                except TerminalRunFailed as exc:
                    return {
                        **NOT_EXECUTED,
                        "status": "error",
                        "has_errors": True,
                        "error": str(exc),
                        "command": command,
                        "cwd": cwd,
                    }

                # One tail for the whole line, so a later step adds to the earlier ones.
                live = self._live_output()
                for index, (step, step_cwd) in enumerate(zip(steps, step_cwds)):
                    if step.connector not in ("&&", "||"):
                        and_or_list += 1
                    if not _connector_runs(step.connector, last_code):
                        # `where x && x --version` did not do what it asked
                        # when x is missing: a probe that gates work is a
                        # failure. grep's `&&` stays a conditional, as before.
                        if step.connector == "&&" and last_answer and answer_step:
                            unhandled_failure = unhandled_failure or (
                                and_or_list,
                                answer_step,
                                last_code,
                                f"{last_answer}, so '{step.text}' did not run",
                            )
                        continue
                    # `||` handles a failure in its own and-or list, as in sh;
                    # one before a `;` still stands, so `pytest -q; ls` (or
                    # `make; grep x f || echo none`) is not reported as passing.
                    if (
                        step.connector == "||"
                        and unhandled_failure is not None
                        and unhandled_failure[0] == and_or_list
                    ):
                        unhandled_failure = None
                    if step.is_cd:
                        # Its whole effect is the directory the walk above
                        # already applied to the steps that follow it.
                        last_code = 0
                        last_answer = None
                        ran.append({"command": step.text, "return_code": 0})
                        # Only a cd that actually ran moves the session.
                        ran_cwd = (
                            step_cwds[index + 1]
                            if index + 1 < len(step_cwds)
                            else walk_cwd
                        )
                        continue
                    in_terminal: Dict[str, Any] = {}
                    if terminal_runner:
                        in_terminal["terminal"] = terminal_runner
                        # Only the line's last step may be left running: a step
                        # after it could not wait for it.
                        if index == len(steps) - 1:
                            in_terminal["terminal_background"] = (
                                TERMINAL_BACKGROUND_SECONDS
                            )
                    try:
                        with _searched_as_argv(step, search_plan, step_cwd) as run_step:
                            result = _run_step(
                                run_step,
                                step_cwd,
                                max(deadline - time.monotonic(), 0),
                                # A gh read runs with nobody asked, so it runs as
                                # argv like a skill grant: cmd.exe never re-reads
                                # its line. Full access runs the line as typed.
                                frozenset() if bypass else shell_granted_binaries(self),
                                # Waiting in short slices is what lets a Stop
                                # kill the command while it is still running,
                                # not when its budget expires.
                                functools.partial(
                                    self._communicate_or_cancel, live=live
                                ),
                                bypass,
                                **in_terminal,
                            )
                    except subprocess.TimeoutExpired as exc:
                        # Truncated here too: a command killed at 30 minutes has
                        # printed far more than one killed at 30 seconds, and
                        # all of it would otherwise go into the model's context.
                        stdout_parts.append(_as_text(exc.stdout))
                        stderr_parts.append(_as_text(exc.stderr))
                        stdout = _truncate("".join(stdout_parts), "stdout")
                        stderr = _truncate("".join(stderr_parts), "stderr")
                        return attach_check(
                            {
                                "status": "error",
                                "error": (
                                    f"Command timed out after {timeout} seconds and "
                                    f"was killed, so its work is incomplete: {command}"
                                ),
                                "command": command,
                                "stdout": stdout,
                                "stderr": stderr,
                                "has_errors": True,
                                "timed_out": True,
                                "timeout": timeout,
                                "timeout_class": timeout_class,
                                "duration_seconds": time.monotonic() - start_time,
                                "cwd": cwd,
                                "steps": ran,
                                "hint": self._timeout_hint(timeout_class, cwd, command),
                            },
                            check_from_command(
                                command,
                                [seg for st in steps for seg in st.segments],
                                None,
                                stdout,
                                stderr,
                            ),
                        )
                    except _UnrunnableLines as exc:
                        return {
                            **({} if ran else NOT_EXECUTED),
                            "status": "error",
                            "error": str(exc),
                            "command": command,
                            "stdout": _truncate("".join(stdout_parts), "stdout"),
                            "stderr": _truncate("".join(stderr_parts), "stderr"),
                            "has_errors": True,
                            "cwd": cwd,
                            "steps": ran,
                        }
                    except TerminalRunFailed as exc:
                        # The steps that already ran, and this one if it
                        # started, must still be reported: the model would
                        # otherwise run them again.
                        if exc.started:
                            ran = ran + [{"command": step.text, "state": "unknown"}]
                        return {
                            **({} if ran else NOT_EXECUTED),
                            "status": "error",
                            "error": (
                                f"'{step.text}': {exc}"
                                if exc.started
                                else f"'{step.text}' did not start: {exc}"
                            ),
                            "command": command,
                            "stdout": _truncate("".join(stdout_parts), "stdout"),
                            "stderr": _truncate("".join(stderr_parts), "stderr"),
                            "has_errors": True,
                            "cwd": cwd,
                            "steps": ran,
                        }
                    except _CommandStillRunning as exc:
                        stdout_parts.append(exc.stdout)
                        duration = time.monotonic() - start_time
                        self._record_command_execution()
                        still: Dict[str, Any] = {
                            "status": "running",
                            "running": True,
                            "command": command,
                            "stdout": _truncate("".join(stdout_parts), "stdout"),
                            "stderr": _truncate("".join(stderr_parts), "stderr"),
                            "duration_seconds": duration,
                            "cwd": cwd,
                            "steps": ran + [{"command": step.text, "running": True}],
                            "hint": (
                                f"'{step.text}' is still running in the terminal "
                                f"after {duration:.0f}s; this is its output so far. "
                                "Call read_terminal to wait for more, "
                                "send_terminal_input to answer a question it asks, "
                                "or stop_terminal_command to stop it. No other "
                                "command can run in the terminal until it ends."
                            ),
                        }
                        if exc.last_line.strip():
                            still["waiting_at"] = exc.last_line.strip()
                        if _SECRET_PROMPT.search(exc.last_line):
                            # The user has to type it; show them where.
                            still["hint"] = (
                                f"'{step.text}' is waiting for a secret "
                                f"({exc.last_line.strip()!r}). GAIA does not type "
                                "passwords, codes or keys. "
                                f"{_hand_to_user(terminal_runner.reveal)}: tell "
                                "them the command is waiting for them there, "
                                "then read_terminal to follow it."
                            )
                        return still
                    except _CommandCancelled as exc:
                        stdout_parts.append(exc.stdout)
                        stderr_parts.append(exc.stderr)
                        duration = time.monotonic() - start_time
                        self._record_command_execution()
                        return {
                            "status": "error",
                            "error": (
                                f"Command was stopped after {duration:.1f}s and "
                                f"killed, so its work is incomplete: {command}"
                            ),
                            "command": command,
                            "stdout": _truncate("".join(stdout_parts), "stdout"),
                            "stderr": _truncate("".join(stderr_parts), "stderr"),
                            "has_errors": True,
                            "cancelled": True,
                            "timeout": timeout,
                            "timeout_class": timeout_class,
                            "duration_seconds": duration,
                            "cwd": cwd,
                            "steps": ran,
                        }
                    except FileNotFoundError as exc:
                        # Mid-line, the outer handler's "nothing ran" answer
                        # would disown the commands that did; report it the way
                        # a shell does and let the connectors decide the rest.
                        if not spawned:
                            raise
                        logger.error("Command executable not found: %s", exc)
                        not_found = f"{step.text}: {exc.strerror or exc}\n"
                        stderr_parts.append(not_found)
                        last_code = _COMMAND_NOT_FOUND
                        last_answer = None
                        unhandled_failure = unhandled_failure or (
                            and_or_list,
                            step.text,
                            last_code,
                            not_found,
                        )
                        ran.append({"command": step.text, "return_code": last_code})
                        continue

                    spawned = True
                    stdout_parts.append(result.stdout or "")
                    stderr_parts.append(result.stderr or "")
                    last_code = result.returncode
                    last_answer = (
                        _step_answer_exit(step, result) if last_code != 0 else None
                    )
                    answer_step = (
                        step.text
                        if last_answer and _probe_exit(step.segments[-1])
                        else ""
                    )
                    if last_code != 0 and last_answer is None:
                        # Under 2>&1 the verdict is on stdout.
                        unhandled_failure = unhandled_failure or (
                            and_or_list,
                            step.text,
                            last_code,
                            (result.stderr or "").strip() or result.stdout or "",
                        )
                    entry = {"command": step.text, "return_code": last_code}
                    if last_answer:
                        entry["expected_exit"] = last_answer
                    ran.append(entry)

                duration = time.monotonic() - start_time

                # Checkpoint where the cd's that actually ran left off, so the
                # NEXT separate call starts there. The pre-flight walk applies
                # every cd on the line unconditionally, so it is not the answer
                # here: a cd that `&&`/`||` skipped, or that a timeout cut the
                # line before, never happened and must not move the session.
                # A one-shot working_directory never touches it either way.
                if session_scoped:
                    self.shell_session.set_cwd(ran_cwd)

                # One line is one model step, so it costs one slot however many
                # commands it chains. Skipped under bypass, where the limit is
                # lifted and the deque _check_rate_limit creates never existed.
                if not bypass:
                    self._record_command_execution()

                stdout = "".join(stdout_parts)
                stderr = "".join(stderr_parts)
                max_output = MAX_OUTPUT_CHARS

                from gaia.agents.base.artifacts import retain_excerpt

                truncated = len(stdout) > max_output or len(stderr) > max_output
                stdout = retain_excerpt(self, stdout, max_output)
                stderr = retain_excerpt(self, stderr, max_output)

                # Debug logging
                if hasattr(self, "debug") and self.debug:
                    logger.info(
                        f"Command completed in {duration:.2f}s with return code {last_code}"
                    )

                check = check_from_command(
                    command,
                    [seg for st in steps for seg in st.segments],
                    # `pytest -q | grep FAILED` finding nothing is a pass.
                    0 if last_answer else last_code,
                    "".join(stdout_parts),
                    "".join(stderr_parts),
                )
                if unhandled_failure is not None:
                    failure: Optional[str] = exit_error(*unhandled_failure[1:])
                elif check is not None and not check.passed:
                    # `pytest | tail` exits 0; the runner's summary is the verdict.
                    failure = f"{check.label} reported failures" + (
                        f": {check.summary}" if check.summary else ""
                    )
                else:
                    failure = None
                outcome = {
                    "status": "error" if failure else "success",
                    "command": command,
                    "stdout": stdout,
                    "stderr": stderr,
                    "return_code": last_code,
                    "has_errors": failure is not None,
                    "duration_seconds": duration,
                    "timeout": timeout,
                    "timeout_class": timeout_class,
                    "cwd": cwd,
                    "output_truncated": truncated,
                    "steps": ran,
                }
                notes = []
                moved = getattr(self, "_shell_cwd_note", None)
                if moved:
                    self._shell_cwd_note = None
                    notes.append(moved)
                if search_plan is not None:
                    notes.append(SKIPPED_CREDENTIALS_NOTE)
                if notes:
                    outcome["note"] = " ".join(notes)
                if failure:
                    outcome["error"] = failure
                elif last_answer:
                    outcome["expected_exit"] = last_answer
                if waited:
                    outcome["waited_seconds"] = round(waited, 1)
                return attach_check(outcome, check)

            except FileNotFoundError as exc:
                # The executable is not there, so nothing started. Said out loud
                # or the footer reports a missing pytest as a failing one.
                logger.error(f"Command executable not found: {exc}")
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": str(exc),
                    "has_errors": True,
                }
            except Exception as exc:
                logger.error(f"Error executing shell command: {exc}")
                return {"status": "error", "error": str(exc), "has_errors": True}

        @tool(
            atomic=True,
            # Outlast the longest wait the tool itself permits, so the agent
            # loop never abandons a wait that is still inside its deadline.
            timeout=WAIT_MAX_TIMEOUT + 60,
        )
        def wait_for_condition(
            command: str,
            working_directory: Optional[str] = None,
            timeout: int = WAIT_DEFAULT_TIMEOUT,
            poll_interval: int = WAIT_DEFAULT_POLL_INTERVAL,
        ) -> Dict[str, Any]:
            """Wait until a shell command succeeds instead of sleeping and re-checking: give it a command that exits 0 once the thing is ready, and it polls every 5s, giving up at 120s by default, 600s at most.

            One agent step covers the whole wait — don't re-poll in the loop.

            Args:
                command: The predicate — exits 0 once the condition holds,
                    non-zero until then. Same allowlist as run_shell_command.
                working_directory: Directory to run the predicate in
                timeout: Give up after this many seconds (max 600)
                poll_interval: Seconds between checks (5-60)

            Returns:
                'condition_met', the probe count, and the last probe's output.
                Deadline expiry is an error, not a quiet False.
            """
            try:
                timeout = int(timeout)
                poll_interval = int(poll_interval)
            except (TypeError, ValueError):
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": (
                        f"timeout and poll_interval must be whole seconds, got "
                        f"timeout={timeout!r}, poll_interval={poll_interval!r}."
                    ),
                    "has_errors": True,
                }

            if not 0 < timeout <= WAIT_MAX_TIMEOUT:
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": (
                        f"timeout must be between 1 and {WAIT_MAX_TIMEOUT} seconds, "
                        f"got {timeout}. A longer wait than {WAIT_MAX_TIMEOUT}s is the "
                        f"agent hanging, not waiting — report progress to the user and "
                        f"wait again if the condition is still worth waiting for."
                    ),
                    "has_errors": True,
                }
            if not WAIT_MIN_POLL_INTERVAL <= poll_interval <= WAIT_MAX_POLL_INTERVAL:
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": (
                        f"poll_interval must be between {WAIT_MIN_POLL_INTERVAL} and "
                        f"{WAIT_MAX_POLL_INTERVAL} seconds, got {poll_interval}. The "
                        f"floor keeps a wait from hammering the machine with probes."
                    ),
                    "has_errors": True,
                }

            timeout = time_capped(self, timeout)
            if not timeout:
                return dict(OUT_OF_TIME)

            # The wait is charged as one command up front; its probes are then
            # exempt (see _check_rate_limit) rather than each tripping the limit.
            allowed, reason, wait_time = (
                (True, "", 0.0)
                if self.full_access_active()
                else self._check_rate_limit()
            )
            if not allowed:
                return {
                    **NOT_EXECUTED,
                    "status": "error",
                    "error": f"{reason}. Please wait {wait_time:.1f} seconds.",
                    "has_errors": True,
                    "rate_limited": True,
                    "wait_time_seconds": wait_time,
                }
            if not self.full_access_active():
                self._record_command_execution()

            start = time.monotonic()
            deadline = start + timeout
            polls = 0
            last: Dict[str, Any] = {}

            def _cancelled(probes: int) -> Dict[str, Any]:
                """The one shape a stopped wait returns, wherever Stop landed.

                ``executed: False`` is claimed only when no probe ever reached a
                process — a Stop that landed before the first spawn. Once one
                has run, saying the predicate never executed is the same false
                statement as calling an unrun check passed (#3677). Reaching a
                second probe proves the first one ran; a single probe says so
                itself.
                """
                ran = probes > 1 or bool(last.get(EXECUTED_KEY, True))
                result = {
                    "status": "error",
                    "error": (
                        f"Wait for '{command}' was stopped after {probes} "
                        f"check(s); the condition was never met."
                    ),
                    "condition_met": False,
                    "cancelled": True,
                    "command": command,
                    "polls": probes,
                    "timeout": timeout,
                    "elapsed_seconds": time.monotonic() - start,
                    "has_errors": True,
                }
                return result if ran else {**NOT_EXECUTED, **result}

            while True:
                remaining = deadline - time.monotonic()
                probe_timeout = max(1, min(int(remaining), WAIT_PROBE_TIMEOUT))
                self._shell_polling = True
                try:
                    last = run_shell_command(command, working_directory, probe_timeout)
                finally:
                    self._shell_polling = False
                polls += 1

                # Stop landed while the probe itself was running.
                if last.get("cancelled"):
                    return _cancelled(polls)

                # No return_code means the predicate never ran — refused by the
                # guardrails, bad working directory, unparseable. Polling a
                # command that cannot run just burns the deadline, so stop now
                # and hand back the reason it was refused.
                if "return_code" not in last and not last.get("timed_out"):
                    return {
                        **last,
                        "condition_met": False,
                        "command": command,
                        "polls": polls,
                        "hint": (
                            "The predicate itself could not run, so the wait stopped "
                            "immediately. Fix the command above, then wait again."
                        ),
                    }

                if last.get("return_code") == 0:
                    elapsed = time.monotonic() - start
                    return {
                        "status": "success",
                        "condition_met": True,
                        "command": command,
                        "elapsed_seconds": elapsed,
                        "polls": polls,
                        "poll_interval_seconds": poll_interval,
                        "timeout": timeout,
                        "stdout": last.get("stdout", ""),
                        "stderr": last.get("stderr", ""),
                        "cwd": last.get("cwd"),
                        "has_errors": False,
                    }

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if self._sleep_unless_cancelled(min(poll_interval, remaining)):
                    return _cancelled(polls)

            elapsed = time.monotonic() - start
            return {
                "status": "error",
                "error": (
                    f"Condition '{command}' was still not true {elapsed:.0f}s later "
                    f"(deadline {timeout}s, checked {polls} time(s) every "
                    f"{poll_interval}s). Last exit code: {last.get('return_code')}."
                ),
                "condition_met": False,
                "timed_out": True,
                "has_errors": True,
                "command": command,
                "elapsed_seconds": elapsed,
                "polls": polls,
                "poll_interval_seconds": poll_interval,
                "timeout": timeout,
                "last_return_code": last.get("return_code"),
                "stdout": last.get("stdout", ""),
                "stderr": last.get("stderr", ""),
                "cwd": last.get("cwd"),
                "hint": (
                    "The last check's output is above — read it before waiting again. "
                    "Whatever you are waiting for is slow, stuck, or never going to "
                    f"happen; tell the user which. A single wait is capped at "
                    f"{WAIT_MAX_TIMEOUT}s."
                ),
            }

        @tool(
            atomic=True,
            display_label="Shell state",
        )
        def get_shell_state() -> Dict[str, Any]:
            """Read the shell session's state: its current working directory.

            This runs no command and reports no environment variables. Shell
            commands share one session, so a `cd` from an earlier command
            (when it was not a one-shot `working_directory` override) is still
            in effect. Call this to read that directory instead of guessing it.
            To run a command the user asked for, `pwd` included, use
            `run_shell_command`.
            """
            return {
                "status": "success",
                "cwd": self.shell_session.cwd,
                "has_errors": False,
            }

        @tool(
            atomic=True,
            display_label="Reset shell",
        )
        def reset_shell_session() -> Dict[str, Any]:
            """Return the shell session to the directory it started in.

            Use it only when the session is in the wrong directory or the user
            asks to reset the shell. It cleans up no files or folders; when a
            request like "clean it up" doesn't say what, ask the user first.
            """
            session = self.reset_shell_session()
            return {
                "status": "success",
                "message": "Shell session reset.",
                "cwd": session.cwd,
                "has_errors": False,
            }
