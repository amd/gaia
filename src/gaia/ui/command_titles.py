# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""
A shell command as the few plain words a step row shows.

``cd ~/.gemini/antigravity/conversations; python3 -c "import sqlite3 ..."``
reads as "Running a Python script"; ``rg -n pstack ~/Projects/Gaia`` as
"Searching for 'pstack' in Gaia". The exact command stays on the step for the
opened row; this is only its title.

Each title is an English template from :data:`COMMAND_TITLES`, keyed like the
Agent UI's ``activity.cmd.*`` messages in ``webui/src/i18n/locales/en.ts``.
The UI matches a title against those templates to show it in the chosen
language, so a template here must equal its ``en.ts`` twin word for word
(``tests/unit/test_command_titles.py`` keeps them in step).

Stdlib-only, like :mod:`gaia.ui.event_narration`, which calls it.
"""

from __future__ import annotations

import re
from typing import List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

#: ``key -> English template``. A key is ``activity.cmd.<key>`` in the UI.
COMMAND_TITLES = {
    "list": "Listing files in {target}",
    "listHere": "Listing files",
    "find": "Finding files in {target}",
    "findHere": "Finding files",
    "search": "Searching for '{pattern}' in {target}",
    "searchHere": "Searching for '{pattern}'",
    "read": "Reading {target}",
    "edit": "Editing {target}",
    "count": "Counting lines in {target}",
    "countHere": "Counting lines",
    "gitHistory": "Checking git history",
    "gitStatus": "Checking git status",
    "gitChanges": "Checking git changes",
    "git": "Running git {sub}",
    "python": "Running a Python script",
    "tests": "Running tests",
    "install": "Installing packages",
    "database": "Querying the {target} database",
    "databaseHere": "Querying a database",
    "fetch": "Fetching {target}",
    "folderSizes": "Checking folder sizes",
    "diskSpace": "Checking disk space",
    "whereAmI": "Checking the current folder",
    "goTo": "Going to folder {target}",
    "makeFolder": "Making folder {target}",
    "create": "Creating {target}",
    "delete": "Deleting {target}",
    "copy": "Copying {target}",
    "move": "Moving {target}",
    "open": "Opening {target}",
    "other": "Running {program}",
    "command": "Running a command",
    "more.one": "{title} and {n} more step",
    "more.other": "{title} and {n} more steps",
}

#: Longest search pattern quoted in a title.
_PATTERN_MAX_CHARS = 30
#: Longest file or folder name in a title.
_TARGET_MAX_CHARS = 40

#: Steps that set up or decorate a line rather than do its work. Counted only
#: when the line has nothing else.
_NOISE = frozenset(
    {"echo", "printf", "true", "false", ":", "set", "export", "sleep", "clear"}
)
#: Words that run the next word as the real program.
_WRAPPERS = frozenset(
    {"sudo", "time", "nohup", "env", "command", "builtin", "exec", "nice", "xargs"}
)
#: A wrapper's flags that take the next word: ``sudo -u alice``, ``nice -n 10``.
_WRAPPER_VALUE_FLAGS = frozenset({"-u", "-g", "-n", "-C", "-I"})
#: Programs whose name says nothing about the work: they run what they are handed.
_SHELLS = frozenset({"bash", "cmd", "powershell", "pwsh", "sh", "zsh"})
_CD = frozenset({"cd", "pushd", "set-location", "sl", "chdir"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n\s*\2\s*(?=\n|$)", re.S)

#: Flags that take the next word as their value, per program.
_VALUE_FLAGS = {
    "grep": {"-e", "-f", "-A", "-B", "-C", "-m", "--include", "--exclude"},
    "rg": {"-e", "-f", "-g", "-t", "-T", "-A", "-B", "-C", "-m", "--glob", "--type"},
    "ag": {"-A", "-B", "-C", "-m", "-G"},
    "head": {"-n", "-c"},
    "tail": {"-n", "-c"},
    "find": set(),
    "git": {"-C", "-c", "--git-dir", "--work-tree"},
    "sed": {"-e", "-f"},
}

Title = Tuple[str, dict]


def _words(command: str) -> List[List[str]]:
    """The line as steps of words, split at ``&&``, ``||``, ``;``, ``&`` and newlines.

    Only each step's first pipeline stage is kept: ``find . | wc -l`` is one
    step, and its first program says what it is for. Quotes group words;
    redirections and their targets are dropped. Not a shell: a line it can't
    follow still yields words, never an error.
    """
    command = _HEREDOC.sub("", command)
    steps: List[List[str]] = []
    words: List[str] = []
    word: List[str] = []
    started = False
    in_pipe_tail = False
    skip_next = False
    quote: Optional[str] = None

    def flush() -> None:
        nonlocal started, skip_next
        if started:
            text = "".join(word)
            if skip_next:
                skip_next = False
            elif not in_pipe_tail:
                words.append(text)
        word.clear()
        started = False

    def end_step() -> None:
        nonlocal in_pipe_tail
        flush()
        if words:
            steps.append(list(words))
        words.clear()
        in_pipe_tail = False

    i = 0
    while i < len(command):
        c = command[i]
        if quote:
            if c == quote:
                quote = None
            elif c == "\\" and quote == '"' and command[i + 1 : i + 2] in ('"', "\\"):
                word.append(command[i + 1])
                i += 1
            else:
                word.append(c)
        elif c in "'\"":
            quote = c
            started = True
        elif c.isspace() and c != "\n":
            flush()
        elif command.startswith(("&&", "||"), i):
            end_step()
            i += 1
        elif c in ";&\n":
            end_step()
        elif c == "|":
            flush()
            in_pipe_tail = True
        elif c in "<>":
            # A bare file descriptor before it ("2>") is part of the redirection.
            if started and "".join(word).isdigit():
                word.clear()
                started = False
            flush()
            j = i
            while j < len(command) and command[j] in "<>&":
                j += 1
            while j < len(command) and command[j].isdigit():
                j += 1
            duplicates = "&" in command[i:j]
            i = j - 1
            skip_next = not duplicates
        else:
            word.append(c)
            started = True
        i += 1
    end_step()
    return steps


def _program(word: str) -> str:
    """``/usr/bin/git`` -> "git", ``Python.EXE`` -> "python"."""
    name = re.split(r"[\\/]", word)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _strip_wrappers(words: Sequence[str]) -> List[str]:
    out = list(words)
    while out and (_ASSIGNMENT.match(out[0]) or _program(out[0]) in _WRAPPERS):
        out.pop(0)
        # sudo -u x, env -i: the wrapper's own flags.
        while out and out[0].startswith("-"):
            flag = out.pop(0)
            if flag in _WRAPPER_VALUE_FLAGS and out:
                out.pop(0)
    return out


def _leaf(path: str) -> str:
    """The last part of a path: ``~/Projects/Gaia/`` -> "Gaia"."""
    trimmed = path.rstrip("/\\") or path
    leaf = re.split(r"[\\/]", trimmed)[-1] or trimmed
    return _short(leaf, _TARGET_MAX_CHARS)


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _positionals(program: str, args: Sequence[str]) -> List[str]:
    """Arguments that are not flags, nor a flag's value."""
    takes_value = _VALUE_FLAGS.get(program, set())
    out: List[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg.startswith("-") and len(arg) > 1:
            if arg in takes_value:
                skip = True
            continue
        out.append(arg)
    return out


def _flag_value(args: Sequence[str], *names: str) -> Optional[str]:
    for i, arg in enumerate(args):
        if arg in names and i + 1 < len(args):
            return args[i + 1]
        for name in names:
            if name.startswith("--") and arg.startswith(name + "="):
                return arg.split("=", 1)[1]
    return None


def _place(path: Optional[str], folder: Optional[str]) -> Optional[str]:
    """The folder or file a step works in, by its last part; ``.`` is the cd folder."""
    if path and path not in (".", "./"):
        return _leaf(path)
    return _leaf(folder) if folder else None


def _with_target(key: str, target: Optional[str], **params: str) -> Title:
    if target:
        return key, {**params, "target": target}
    return f"{key}Here", params


def _git(args: Sequence[str]) -> Title:
    rest = _positionals("git", args)
    sub = rest[0].lower() if rest else ""
    if sub in ("log", "shortlog", "reflog", "blame"):
        return "gitHistory", {}
    if sub == "status":
        return "gitStatus", {}
    if sub in ("diff", "show"):
        return "gitChanges", {}
    if sub:
        return "git", {"sub": _short(sub, 20)}
    return "other", {"program": "git"}


def _search(program: str, args: Sequence[str], folder: Optional[str]) -> Title:
    rest = _positionals(program, args)
    pattern = _flag_value(args, "-e")
    if pattern is None and rest:
        pattern = rest.pop(0)
    if not pattern:
        return "other", {"program": program}
    where = _place(rest[0] if rest else None, folder)
    return _with_target("search", where, pattern=_short(pattern, _PATTERN_MAX_CHARS))


def _python(args: Sequence[str]) -> Title:
    if "-c" in args:
        return "python", {}
    module = _flag_value(args, "-m")
    if module:
        if module == "pytest":
            return "tests", {}
        if module == "pip" and "install" in args:
            return "install", {}
        return "other", {"program": _short(module, 30)}
    rest = _positionals("python", args)
    if rest:
        return "other", {"program": _leaf(rest[0])}
    return "python", {}


def _fetch(args: Sequence[str]) -> Title:
    for arg in args:
        if "://" in arg:
            host = urlsplit(arg).hostname
            if host:
                return "fetch", {"target": _short(host, _TARGET_MAX_CHARS)}
    return "other", {"program": "curl"}


def _step_title(words: Sequence[str], folder: Optional[str]) -> Title:
    program = _program(words[0])
    args = list(words[1:])
    first = (_positionals(program, args) or [None])[0]

    if program in ("ls", "dir", "tree", "get-childitem", "gci", "exa", "eza"):
        return _with_target("list", _place(first, folder))
    if program in ("find", "fd", "fdfind"):
        return _with_target("find", _place(first, folder))
    if program in ("grep", "egrep", "rg", "ag", "ack", "findstr"):
        return _search(program, args, folder)
    if program in ("cat", "head", "tail", "less", "more", "bat", "type", "get-content"):
        return ("read", {"target": _leaf(first)}) if first else ("command", {})
    if program in _SHELLS:
        return "command", {}
    if program == "sed":
        rest = _positionals("sed", args)
        target = _leaf(rest[1]) if len(rest) > 1 else None
        if target and "-i" in args:
            return "edit", {"target": target}
        if target and "-n" in args:
            return "read", {"target": target}
        return "other", {"program": program}
    if program == "wc":
        return _with_target("count", _leaf(first) if first else None)
    if program == "git":
        return _git(args)
    if re.fullmatch(r"python[0-9.]*|py", program):
        return _python(args)
    if program in ("pytest", "jest", "vitest") or (
        program in ("npm", "yarn", "pnpm", "cargo", "go") and first == "test"
    ):
        return "tests", {}
    if program in ("npm", "yarn", "pnpm", "pip", "pip3", "brew", "uv") and (
        "install" in args or "add" in args
    ):
        return "install", {}
    if program in ("sqlite3", "sqlite"):
        return _with_target("database", _leaf(first) if first else None)
    if program in ("curl", "wget", "invoke-webrequest", "iwr"):
        return _fetch(args)
    if program == "du":
        return "folderSizes", {}
    if program == "df":
        return "diskSpace", {}
    if program in ("pwd", "get-location"):
        return "whereAmI", {}
    if program in ("mkdir", "md") and first:
        return "makeFolder", {"target": _leaf(first)}
    if program in ("touch", "new-item") and first:
        return "create", {"target": _leaf(first)}
    if program in ("rm", "rmdir", "del", "rd", "remove-item") and first:
        return "delete", {"target": _leaf(first)}
    if program in ("cp", "copy", "copy-item") and first:
        return "copy", {"target": _leaf(first)}
    if program in ("mv", "move", "move-item", "ren", "rename") and first:
        return "move", {"target": _leaf(first)}
    if program in ("open", "xdg-open", "start") and first:
        return "open", {"target": _leaf(first)}
    return "other", {"program": _short(program, 30)}


def render(key: str, params: dict) -> str:
    """One English title from its template."""
    return COMMAND_TITLES[key].format(**params)


def command_title(command: str) -> str:
    """The step title for *command*, e.g. "Listing files in antigravity".

    A leading ``cd`` sets the folder the next steps name rather than being a
    step itself; a line of several steps is titled by its first real one plus
    "and N more steps". Never empty: an unreadable line is "Running a command".
    """
    folder: Optional[str] = None
    titles: List[Title] = []
    noise: List[Title] = []
    for words in _words(command if isinstance(command, str) else ""):
        words = _strip_wrappers(words)
        if not words:
            continue
        program = _program(words[0])
        if program in _CD:
            rest = _positionals(program, words[1:])
            folder = rest[0] if rest else "~"
            continue
        title = _step_title(words, folder)
        (noise if program in _NOISE else titles).append(title)
    if not titles:
        titles = noise
    if not titles:
        if folder:
            return render("goTo", {"target": _leaf(folder)})
        return render("command", {})
    key, params = titles[0]
    first = render(key, params)
    extra = len(titles) - 1
    if extra:
        return render(
            "more.one" if extra == 1 else "more.other", {"title": first, "n": extra}
        )
    return first


__all__ = ["COMMAND_TITLES", "command_title", "render"]
