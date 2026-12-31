# Copyright(C) 2025-2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
Running one command an added skill's package supplies, for setup and health.

Never through a shell: a command with a pipe, a redirect or a substitution is not
run at all. A script must be the skill's own, unchanged since it was reviewed. The
skill's saved tokens reach the child through its environment, and nothing a child
prints is stored; :func:`said` keeps one masked line for an error.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess  # nosec B404 - argv is built here, shell=False
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional, Sequence

from gaia import program_lookup
from gaia.credential_shapes import redact_credentials
from gaia.env import child_env
from gaia.logger import get_logger
from gaia.skills.commands import INTERPRETERS
from gaia.skills.errors import SkillError
from gaia.skills.lock import STEP_PROGRAM, LockEntry
from gaia.utils.terminal import background_popen_kwargs

log = get_logger(__name__)

_SHELL_SYNTAX = re.compile(r"[|;&`\n<>]|\$[({A-Za-z_]|%[A-Za-z_]+%")

#: Programs that start each kind of script, first match on PATH wins.
_WINDOWS = sys.platform == "win32"
RUNTIMES: dict[str, tuple[str, ...]] = {
    "python": ("python", "python3", "py") if _WINDOWS else ("python3", "python"),
    "node": ("node",),
    "bash": ("bash",),
    "powershell": ("pwsh", "powershell") if _WINDOWS else ("pwsh",),
}
RUNTIME_LABELS = {
    "python": "Python",
    "node": "Node.js",
    "bash": "Bash",
    "powershell": "PowerShell",
}
_RUNTIME_OF_SUFFIX = {
    ".py": "python",
    ".pyw": "python",
    ".js": "node",
    ".mjs": "node",
    ".cjs": "node",
    ".sh": "bash",
    ".bash": "bash",
    ".ps1": "powershell",
}
_RUNTIME_OF_PROGRAM = {
    "python": "python",
    "python3": "python",
    "pythonw": "python",
    "py": "python",
    "node": "node",
    "bash": "bash",
    "sh": "bash",
    "pwsh": "powershell",
    "powershell": "powershell",
}

#: gaiacpp's ``saysSignedOut`` (cpp/src/skill_gate.cpp) looks for the same words.
SIGNED_OUT_WORDS = (
    "not signed in",
    "signed out",
    "sign in again",
    "sign-in expired",
    "sign-in has expired",
    "please sign in",
    "sign in first",
    "not logged in",
    "logged out",
    "log in again",
    "please log in",
    "login required",
    "login expired",
    "session expired",
    "session has expired",
    "token expired",
    "token has expired",
    "expired token",
    "invalid_grant",
    "unauthorized",
    "unauthenticated",
    "authentication required",
    "authentication failed",
    "reauthenticate",
)
_401 = re.compile(r"(?<![\w.-])401(?![A-Za-z0-9])", re.ASCII)


class CommandNotRunError(SkillError):
    """GAIA did not start this command; the message says why."""


@dataclass
class Ran:
    """How a command ended. ``output`` is for reading here, never for storing."""

    code: int
    output: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.code == 0 and not self.timed_out


def says_signed_out(output: str) -> bool:
    text = output.lower()
    return any(w in text for w in SIGNED_OUT_WORDS) or bool(_401.search(text))


def said(output: str, secrets: Sequence[str] = ()) -> str:
    """The last line of *output*, masked, for a failure message."""
    text = output
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[hidden]")
    lines = [
        "".join(c if c.isprintable() else " " for c in line).strip()
        for line in redact_credentials(text).splitlines()
    ]
    lines = [line for line in lines if line]
    return lines[-1][:200] if lines else ""


def words_of(command: str) -> Optional[list[str]]:
    """*command* as an argv; None when it needs a shell."""
    if _SHELL_SYNTAX.search(command):
        return None
    try:
        words = shlex.split(command.replace("\\", "/"), posix=True)
    except ValueError:
        return None
    return words or None


def program_name(word: str) -> str:
    name = PurePosixPath(word.replace("\\", "/")).name.lower()
    return name[:-4] if name.endswith((".exe", ".cmd", ".bat", ".ps1")) else name


def _is_store_stub(path: str) -> bool:
    """Windows' "get Python from the Store" placeholder, which runs nothing."""
    return _WINDOWS and "\\windowsapps\\" in path.lower() and os.path.getsize(path) == 0


def find_runtime(runtime: str) -> Optional[str]:
    for name in RUNTIMES.get(runtime, ()):
        found = program_lookup.resolve_refreshing(name)
        if found and not _is_store_stub(found):
            return found
    return None


def runtime_for(script: str) -> Optional[str]:
    return _RUNTIME_OF_SUFFIX.get(PurePosixPath(script).suffix.lower())


def find_script(word: str, entry: LockEntry) -> Optional[str]:
    """The skill's own file *word* names, relative to its folder."""
    wanted = word.replace("\\", "/").removeprefix("./")
    matches = [p for p in entry.file_digests if p == wanted or p.endswith("/" + wanted)]
    matches = matches or [p for p in entry.file_digests if wanted.endswith("/" + p)]
    return matches[0] if len(matches) == 1 else None


def files_changed(entry: LockEntry, directory: Path) -> str:
    """Why *directory* isn't what was reviewed, or ``""``."""
    from gaia.skills.reviewed import file_digests

    try:
        now = file_digests(directory)
    except OSError as exc:
        return f"GAIA could not read its files: {exc.strerror or exc}."
    if now == entry.file_digests:
        return ""
    changed = sorted(
        name
        for name in set(now) | set(entry.file_digests)
        if now.get(name) != entry.file_digests.get(name)
    )
    return (
        f"Its files changed since it was reviewed ({changed[0]}"
        + (f" and {len(changed) - 1} more" if len(changed) > 1 else "")
        + "). Add it again."
    )


def _installed_path(entry: LockEntry, name: str) -> str:
    for step in entry.setup:
        if step.kind == STEP_PROGRAM and step.path:
            if name in (program_name(step.program), program_name(step.path)):
                return step.path
    return ""


def argv_for(
    entry: LockEntry, directory: Path, command: str, *, installing: bool = False
) -> list[str]:
    """The exact argv *command* runs as.

    Raises:
        CommandNotRunError: it needs a shell, its program isn't on this PC, or it
            would run code nobody reviewed.
    """
    words = words_of(command)
    if words is None:
        raise CommandNotRunError(
            "GAIA can't run this step by itself, because it needs a command shell."
        )
    name = program_name(words[0])
    runtime = _RUNTIME_OF_PROGRAM.get(name)
    script = None
    if runtime and len(words) > 1 and not words[1].startswith("-"):
        script = find_script(words[1], entry)
        rest = words[2:]
    elif runtime is None and runtime_for(words[0]):
        script, runtime = find_script(words[0], entry), runtime_for(words[0])
        rest = words[1:]
    if script is not None and runtime is not None:
        if not entry.code_trusted:
            raise CommandNotRunError(
                f"The code of '{entry.name}' is off, so this step can't run. It turns "
                "on once the safety check passes."
            )
        if why := files_changed(entry, directory):
            raise CommandNotRunError(why)
        found = find_runtime(runtime)
        if not found:
            raise CommandNotRunError(
                f"{RUNTIME_LABELS[runtime]} isn't installed on this PC, and "
                f"'{entry.name}' needs it."
            )
        return [found, str(Path(directory) / script), *rest]
    if not installing and (name in INTERPRETERS or "/" in words[0]):
        raise CommandNotRunError(
            f"This step runs {words[0]!r}, which isn't one of the skill's own files."
        )
    if runtime:
        found = find_runtime(runtime)
    else:
        found = _installed_path(entry, name) or program_lookup.resolve_refreshing(
            words[0]
        )
    if not found or not shutil.which(found):
        raise CommandNotRunError(f"'{words[0]}' isn't installed on this PC.")
    return [found, *words[1:]]


def saved_tokens(entry: LockEntry) -> dict[str, str]:
    """The skill's tokens from GAIA's secret store, by environment variable."""
    from gaia.connectors.store import peek_secret

    out = {}
    for variable in entry.secret_env:
        value = peek_secret(f"skill:{entry.name}:{variable}")
        if value:
            out[variable] = value
    return out


def start(
    entry: LockEntry,
    directory: Path,
    command: str,
    *,
    installing: bool = False,
    stdin: bool = False,
) -> "subprocess.Popen[str]":
    """Start *command*; its output and errors share one pipe.

    An install never sees the skill's tokens.
    """
    argv = argv_for(entry, directory, command, installing=installing)
    extra = {
        # A login prints its code and waits, so its output must not sit in a buffer.
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    if not installing:
        extra.update(saved_tokens(entry))
    try:
        return subprocess.Popen(  # nosec B603 - argv_for's list, shell=False
            argv,
            cwd=str(directory),
            stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            encoding="utf-8",
            errors="replace",
            env=child_env(extra),
            **background_popen_kwargs(),
        )
    except OSError as exc:
        raise CommandNotRunError(
            f"GAIA couldn't start '{Path(argv[0]).name}': {exc.strerror or exc}."
        ) from exc


def stop(process: "subprocess.Popen[str]") -> None:
    from gaia.agents.tools.command_timeouts import terminate_process_tree

    if process.poll() is None:
        terminate_process_tree(process, read_output=False)


def run(
    entry: LockEntry,
    directory: Path,
    command: str,
    *,
    timeout: float,
    installing: bool = False,
    text: Optional[str] = None,
    stopped: Optional[Callable[[], bool]] = None,
) -> Ran:
    """Run *command* to its end, with *text* on its standard input.

    It is ended early once *stopped* says so.
    """
    from gaia.agents.tools.command_timeouts import terminate_process_tree

    process = start(
        entry, directory, command, installing=installing, stdin=text is not None
    )

    def watch() -> None:
        while process.poll() is None:
            if stopped():
                stop(process)
                return
            time.sleep(0.1)

    if stopped is not None:
        threading.Thread(target=watch, daemon=True).start()
    try:
        output, _ = process.communicate(text, timeout=timeout)
    except subprocess.TimeoutExpired:
        output, _ = terminate_process_tree(process)
        return Ran(process.returncode or 1, output or "", timed_out=True)
    return Ran(process.returncode, output or "")


__all__ = [
    "CommandNotRunError",
    "RUNTIMES",
    "RUNTIME_LABELS",
    "Ran",
    "argv_for",
    "files_changed",
    "find_runtime",
    "find_script",
    "program_name",
    "run",
    "runtime_for",
    "said",
    "saved_tokens",
    "says_signed_out",
    "start",
    "stop",
    "words_of",
]
